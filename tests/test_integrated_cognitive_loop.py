"""Deterministic tests for Phase 5.5 Integrated Cognitive Loop.

Covers all 20 required scenarios using isolated temporary WorldModel SQLite
databases. Never touches personal ``data/`` databases or live hardware.
"""

from __future__ import annotations

import gc
import os
import tempfile
import unittest
from pathlib import Path

from core.intelligence.agents import AgentCoordinator, AgentResult, CoordinationOutcome
from core.intelligence.cognitive_loop import (
    CognitiveCycleLimits,
    IntegratedCognitiveLoop,
    OUTCOME_APPROVAL_REQUIRED,
    OUTCOME_BLOCKED_CAPABILITY,
    OUTCOME_BLOCKED_MISSING_INFO,
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETED_UNVERIFIED,
    OUTCOME_COMPLETED_VERIFIED,
    OUTCOME_FAILED,
    OUTCOME_LIMIT_EXHAUSTED,
    OUTCOME_PARTIALLY_COMPLETED,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.world.world_model import WorldModel


class _FakeCoordinator:
    def __init__(self, outcome: CoordinationOutcome):
        self.outcome = outcome
        self.calls = 0
        self.cancelled = False

    def coordinate_goal(self, user_goal, *, parallel=False, skill_task=None, simulate=False):
        self.calls += 1
        return self.outcome

    def cancel(self):
        self.cancelled = True

    def reset_cancellation(self):
        self.cancelled = False


class TestIntegratedCognitiveLoop(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "world_test.db"
        self.wm = WorldModel(db_path=self.db_path)

    def tearDown(self) -> None:
        self.wm = None
        gc.collect()
        self._tmpdir.cleanup()

    # 1. Simple goal completed without observation
    def test_01_simple_goal_completes_without_observation(self) -> None:
        loop = IntegratedCognitiveLoop(world_model=self.wm)
        rec = loop.run(
            "Summarize my notes",
            executor_fn=lambda spec, ctx: {
                "status": "completed",
                "verified": True,
                "summary": "Notes summarized.",
            },
        )
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_VERIFIED)
        self.assertTrue(rec.verified)
        self.assertEqual(rec.observation_attempts, 0)
        self.assertIsNone(rec.observation_plan)

    # 2. Goal blocked by missing information
    def test_02_goal_blocked_by_missing_information(self) -> None:
        self.wm.upsert_entity("bottle", entity_type="object")
        loop = IntegratedCognitiveLoop(world_model=self.wm)
        rec = loop.run(
            "Check the bottle label",
            goal_entities=["bottle"],
            expected_attributes={"bottle": ["label_text"]},
        )
        self.assertEqual(rec.final_outcome, OUTCOME_BLOCKED_MISSING_INFO)
        self.assertFalse(rec.verified)
        self.assertEqual(len(rec.knowledge_gaps), 1)

    # 3. Knowledge gap detected correctly
    def test_03_knowledge_gap_detected_correctly(self) -> None:
        self.wm.upsert_entity("router", entity_type="device")
        loop = IntegratedCognitiveLoop(world_model=self.wm)
        rec = loop.run(
            "Inspect router status",
            goal_entities=["router"],
            expected_attributes={"router": ["state"]},
        )
        self.assertTrue(rec.knowledge_gaps)
        self.assertEqual(rec.knowledge_gaps[0]["entity_name"], "router")
        self.assertEqual(rec.knowledge_gaps[0]["related_key"], "state")

    # 4. Observation plan selected
    def test_04_observation_plan_selected(self) -> None:
        self.wm.upsert_entity("package", entity_type="object")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "ocr_available": True},
        )
        rec = loop.run(
            "Read the package label",
            goal_entities=["package"],
            expected_attributes={"package": ["label_text"]},
            permission_granted=True,
        )
        self.assertIsNotNone(rec.observation_plan)
        self.assertEqual(rec.observation_plan["method"], "ocr_read")
        self.assertTrue(rec.observation_plan["requires_permission"])

    # 5. Required capability unavailable
    def test_05_required_capability_unavailable(self) -> None:
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"vision_available": False, "camera_available": False},
        )
        rec = loop.run("Describe my screen")
        self.assertEqual(rec.final_outcome, OUTCOME_BLOCKED_CAPABILITY)
        self.assertFalse(rec.verified)

    # 6. Invalid observation rejected
    def test_06_invalid_observation_rejected(self) -> None:
        self.wm.upsert_entity("desk", entity_type="object")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "vision_available": True},
            limits=CognitiveCycleLimits(max_cycles=2, max_observations=2, max_repeated_actions=1),
        )
        rec = loop.run(
            "Check desk state",
            goal_entities=["desk"],
            expected_attributes={"desk": ["state"]},
            permission_granted=True,
            evidence_provider=lambda g, p: {"status": "error", "value": None},
        )
        self.assertEqual(rec.evidence_evaluation[0]["outcome"], "ambiguous_or_invalid")
        self.assertEqual(len(rec.world_model_updates), 0)
        self.assertFalse(rec.verified)

    # 7. Supporting evidence updates knowledge
    def test_07_supporting_evidence_updates_knowledge(self) -> None:
        self.wm.upsert_entity("mug", entity_type="object")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "vision_available": True},
        )
        rec = loop.run(
            "Check mug color",
            goal_entities=["mug"],
            expected_attributes={"mug": ["color"]},
            permission_granted=True,
            evidence_provider=lambda g, p: {
                "status": "ok",
                "value": "blue",
                "expected_value": "blue",
                "confidence": 0.9,
                "verified": True,
                "source": "user_confirmation",
            },
            executor_fn=lambda spec, ctx: {
                "status": "completed",
                "verified": True,
                "summary": "Confirmed mug color is blue.",
            },
        )
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_VERIFIED)
        self.assertEqual(rec.evidence_evaluation[0]["outcome"], "supports")
        self.assertEqual(len(rec.world_model_updates), 1)
        facts = self.wm.get_facts(entity_name="mug", key="color")
        self.assertEqual(facts[0]["value"], "blue")
        self.assertTrue(facts[0]["verified"])

    # 8. Contradictory evidence triggers reassessment
    def test_08_contradictory_evidence_triggers_reassessment(self) -> None:
        self.wm.upsert_entity("box", entity_type="object")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "vision_available": True},
        )
        rec = loop.run(
            "Check box state",
            goal_entities=["box"],
            expected_attributes={"box": ["state"]},
            permission_granted=True,
            evidence_provider=lambda g, p: {
                "status": "ok",
                "value": "open",
                "expected_value": "closed",
                "confidence": 0.85,
                "verified": False,
                "source": "camera_vision",
            },
        )
        self.assertEqual(rec.evidence_evaluation[0]["outcome"], "contradicts")
        self.assertEqual(rec.selected_strategy, "reassess_with_conflict")
        stages = [t["stage"] for t in rec.transitions]
        self.assertIn("goal_reassessment", stages)
        self.assertFalse(rec.verified)

    # 9. Ambiguous evidence remains unresolved
    def test_09_ambiguous_evidence_remains_unresolved(self) -> None:
        self.wm.upsert_entity("label", entity_type="object")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "ocr_available": True},
        )
        rec = loop.run(
            "Read label text",
            goal_entities=["label"],
            expected_attributes={"label": ["label_text"]},
            permission_granted=True,
            evidence_provider=lambda g, p: {
                "status": "ok",
                "value": "m?lk",
                "confidence": 0.25,
                "verified": False,
            },
        )
        self.assertEqual(rec.evidence_evaluation[0]["outcome"], "unresolved")
        self.assertFalse(rec.evidence_evaluation[0]["resolved"])
        self.assertFalse(rec.verified)

    # 10. New evidence changes selected strategy
    def test_10_new_evidence_changes_selected_strategy(self) -> None:
        self.wm.upsert_entity("lamp", entity_type="device")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "vision_available": True},
        )
        seen_strategies = []

        def selector(spec, gaps, history):
            s = "use_verified_state" if history and history[-1]["outcome"] == "new_info" else "fallback_strategy"
            seen_strategies.append(s)
            return s

        rec = loop.run(
            "Check lamp state",
            goal_entities=["lamp"],
            expected_attributes={"lamp": ["state"]},
            permission_granted=True,
            evidence_provider=lambda g, p: {
                "status": "ok",
                "value": "on",
                "confidence": 0.9,
                "verified": True,
            },
            strategy_selector=selector,
            executor_fn=lambda spec, ctx: {
                "status": "completed",
                "verified": True,
                "summary": f"Completed via {ctx['strategy']}",
            },
        )
        self.assertEqual(rec.selected_strategy, "use_verified_state")
        self.assertIn("use_verified_state", seen_strategies)
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_VERIFIED)

    # 11. Goal completes after gap is resolved
    def test_11_goal_completes_after_gap_resolved(self) -> None:
        self.wm.upsert_entity("sensor", entity_type="device")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "vision_available": True},
        )
        rec = loop.run(
            "Verify sensor state",
            goal_entities=["sensor"],
            expected_attributes={"sensor": ["state"]},
            permission_granted=True,
            evidence_provider=lambda g, p: {
                "status": "ok",
                "value": "active",
                "confidence": 0.95,
                "verified": True,
            },
            executor_fn=lambda spec, ctx: {
                "status": "completed",
                "verified": True,
                "summary": "Sensor verified active.",
            },
        )
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_VERIFIED)
        self.assertTrue(rec.verified)
        self.assertEqual(rec.cycle_count, 2)

    # 12. Goal remains blocked when uncertainty persists
    def test_12_goal_remains_blocked_when_uncertainty_persists(self) -> None:
        self.wm.upsert_entity("door", entity_type="object")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "vision_available": True},
            limits=CognitiveCycleLimits(max_cycles=3, max_observations=2, max_repeated_actions=1),
        )
        rec = loop.run(
            "Check door state",
            goal_entities=["door"],
            expected_attributes={"door": ["state"]},
            permission_granted=True,
            evidence_provider=lambda g, p: {
                "status": "ok",
                "value": "unclear",
                "confidence": 0.2,
                "verified": False,
            },
        )
        self.assertEqual(rec.final_outcome, OUTCOME_BLOCKED_MISSING_INFO)
        self.assertFalse(rec.verified)

    # 13. Tool failure triggers bounded recovery
    def test_13_tool_failure_triggers_bounded_recovery(self) -> None:
        calls = {"n": 0}

        def flaky(spec, ctx):
            calls["n"] += 1
            if calls["n"] < 2:
                return {"status": "failed", "transient": True, "error": "timeout"}
            return {"status": "completed", "verified": True, "summary": "Recovered on retry."}

        loop = IntegratedCognitiveLoop(limits=CognitiveCycleLimits(max_recoveries=2))
        rec = loop.run("Summarize the project status report", executor_fn=flaky)
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_VERIFIED)
        self.assertEqual(rec.recovery_attempts, 1)
        self.assertEqual(calls["n"], 2)

    # 14. Repeated observation is prevented
    def test_14_repeated_observation_prevented(self) -> None:
        self.wm.upsert_entity("desk", entity_type="object")
        obs_calls = {"n": 0}

        def ev_fn(g, p):
            obs_calls["n"] += 1
            return {"status": "error", "value": None}

        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "vision_available": True},
            limits=CognitiveCycleLimits(max_cycles=4, max_observations=4, max_repeated_actions=1),
        )
        rec = loop.run(
            "Check desk state",
            goal_entities=["desk"],
            expected_attributes={"desk": ["state"]},
            permission_granted=True,
            evidence_provider=ev_fn,
        )
        self.assertEqual(obs_calls["n"], 1)
        self.assertIn("repeat_prevented", [t["stage"] for t in rec.transitions])

    # 15. Cognitive iteration limit is enforced
    def test_15_cognitive_iteration_limit_enforced(self) -> None:
        self.wm.upsert_entity("plant", entity_type="object")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "vision_available": True},
            limits=CognitiveCycleLimits(max_cycles=1, max_observations=3, max_repeated_actions=2),
        )
        rec = loop.run(
            "Check plant state",
            goal_entities=["plant"],
            expected_attributes={"plant": ["state"]},
            permission_granted=True,
            evidence_provider=lambda g, p: {
                "status": "ok",
                "value": "healthy",
                "confidence": 0.9,
                "verified": True,
            },
        )
        self.assertEqual(rec.final_outcome, OUTCOME_LIMIT_EXHAUSTED)
        self.assertEqual(rec.cycle_count, 1)

    # 16. User cancellation stops execution safely
    def test_16_user_cancellation_stops_execution_safely(self) -> None:
        loop = IntegratedCognitiveLoop(world_model=self.wm)
        loop.cancel()
        rec = loop.run(
            "Perform task",
            executor_fn=lambda spec, ctx: {"status": "completed", "verified": True},
        )
        self.assertEqual(rec.final_outcome, OUTCOME_CANCELLED)
        self.assertFalse(rec.verified)

    # 17. Master Agent integration works
    def test_17_master_agent_integration_works(self) -> None:
        fake_coord = _FakeCoordinator(
            CoordinationOutcome(
                status="completed_verified",
                summary="Coordinated specialists succeeded.",
                verified=True,
                results=[],
            )
        )
        loop = IntegratedCognitiveLoop(world_model=self.wm, agent_coordinator=fake_coord)
        rec = loop.run(
            "Research and summarize battery tech",
            use_agent_coordinator=True,
        )
        self.assertEqual(fake_coord.calls, 1)
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_VERIFIED)
        self.assertTrue(rec.verified)
        self.assertIsNotNone(rec.agent_outcome)

    # 18. Shadow World simulation remains labeled
    def test_18_shadow_world_simulation_remains_labeled(self) -> None:
        self.wm.upsert_entity("cup", entity_type="object")
        loop = IntegratedCognitiveLoop(
            world_model=self.wm,
            capabilities={"camera_available": True, "vision_available": True},
        )
        rec = loop.run(
            "Check cup color",
            goal_entities=["cup"],
            expected_attributes={"cup": ["color"]},
            use_shadow_world=True,
            permission_granted=True,
        )
        self.assertIsNotNone(rec.simulation)
        self.assertTrue(rec.simulation["simulated"])
        self.assertFalse(rec.simulation["verified"])
        # Real WorldModel was not mutated by simulation.
        self.assertEqual(len(self.wm.get_facts(entity_name="cup")), 0)

    # 19. Verification failure prevents false completion
    def test_19_verification_failure_prevents_false_completion(self) -> None:
        loop = IntegratedCognitiveLoop(world_model=self.wm)
        rec = loop.run(
            "Generate a draft summary",
            executor_fn=lambda spec, ctx: {
                "status": "completed",
                "verified": False,
                "summary": "Fluent answer without independent verification.",
            },
        )
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_UNVERIFIED)
        self.assertFalse(rec.verified)

    # 20. Cognitive trace accurately records each transition
    def test_20_cognitive_trace_records_transitions(self) -> None:
        orch = AethronOrchestrator()
        rec = orch.run_cognitive_loop(
            "Organize my notes",
            world_model=self.wm,
            executor_fn=lambda spec, ctx: {
                "status": "completed",
                "verified": True,
                "summary": "Done.",
            },
        )
        data = rec.to_dict()
        self.assertTrue(data["cycle_id"].startswith("cog_"))
        self.assertTrue(data["goal_id"].startswith("goal_"))
        stages = [t["stage"] for t in data["transitions"]]
        # Approval-gated "Organize" pauses honestly without side effects.
        self.assertEqual(rec.final_outcome, OUTCOME_APPROVAL_REQUIRED)
        self.assertFalse(rec.verified)
        self.assertIn("goal_intake", stages)
        self.assertIn("goal_interpretation", stages)
        self.assertIn("final_outcome", stages)

        # Normal goal records full cycle transitions including snapshot & gap detection.
        rec2 = orch.run_cognitive_loop(
            "Summarize my notes",
            world_model=self.wm,
            executor_fn=lambda spec, ctx: {
                "status": "completed",
                "verified": True,
                "summary": "Done.",
            },
        )
        stages2 = [t["stage"] for t in rec2.to_dict()["transitions"]]
        self.assertIn("world_snapshot", stages2)
        self.assertIn("gap_detection", stages2)
        self.assertIn("strategy_selection", stages2)
        self.assertIn("verification", stages2)
        self.assertIn("final_outcome", stages2)
        self.assertEqual(rec2.final_outcome, OUTCOME_COMPLETED_VERIFIED)


if __name__ == "__main__":
    unittest.main()
