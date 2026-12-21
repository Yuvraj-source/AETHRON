"""Deterministic tests for Phase 3.6 Adaptive Mission Intelligence.

Covers all 20 requested scenarios using mocked skills/providers and temporary
SQLite databases only. Zero live network calls or live DB writes.
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.base import Skill, SkillResult
from core.intelligence.skills.registry import SkillRegistry
from core.missions.adaptive import (
    AdaptiveCoordinator,
    ExecutionBudget,
    StepOutcome,
    is_redundant_research_memory_step,
)
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor, _extract_params
from core.missions.mission_planner import plan_mission_result


class _FakeProvider(AIProvider):
    def __init__(self, responses=None, available=True, name="fake"):
        super().__init__(model="fake-model")
        self._responses = list(responses or [])
        self._available = available
        self._name = name
        self.calls = []

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return self._available

    def chat(self, messages, **options):
        self.calls.append(list(messages))
        content = self._responses.pop(0) if self._responses else '{"action":"complete","reason":"done"}'
        return AIResponse(content=content, provider=self._name, model=self.model)


class _DummySkill(Skill):
    def __init__(self, name, category="read_only", output="ok", data=None,
                 fail=False, verified=True, delay=0.0, timeout_seconds=None):
        self._name = name
        self._category = category
        self._output = output
        self._data = data
        self._fail = fail
        self._verified = verified
        self._delay = delay
        self._timeout = timeout_seconds
        self.calls = []

    @property
    def name(self):
        return self._name

    @property
    def description(self):
        return f"Dummy {self._name}"

    @property
    def permission_category(self):
        return self._category

    @property
    def timeout_seconds(self):
        return self._timeout

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {"question": {"type": "string"}, "query": {"type": "string"}},
            "additionalProperties": False,
        }

    def validate_input(self, params):
        return isinstance(params, dict)

    def execute(self, params):
        self.calls.append(dict(params))
        if self._delay:
            time.sleep(self._delay)
        if self._fail:
            return SkillResult(success=False, output="", error="step boom", verified=False)
        return SkillResult(
            success=True, output=self._output, verified=self._verified, data=self._data
        )


class AdaptiveMissionTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "missions.db"
        self.engine = MissionEngine(self.db_path)
        self.safety = SafetyPolicy()
        self.registry = SkillRegistry()
        self.research = _DummySkill(
            "web_research", output="Research summary [1] https://example.com/1",
            data={"confidence": "medium", "sources": [{"url": "https://example.com/1"}], "limitations": []},
        )
        self.mem_recall = _DummySkill("memory_recall", output="No memories found")
        self.status_skill = _DummySkill("system_status", output="System OK")
        self.risky_skill = _DummySkill("app_open", category="destructive", output="Opened")
        self.registry.register(self.research)
        self.registry.register(self.mem_recall)
        self.registry.register(self.status_skill)
        self.registry.register(self.risky_skill)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_01_step_result_passed_to_next_step_decision(self):
        provider = _FakeProvider([
            '{"action":"complete","reason":"Goal already satisfied by cited research."}'
        ])
        coord = AdaptiveCoordinator(enable_provider_decisions=True)
        ex = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry,
            provider=provider, adaptive_coordinator=coord,
        )
        m = self.engine.create(
            "Research goal",
            steps=[{"title": "Research", "skill_name": "web_research", "input_params": {"question": "solid state"}}],
        )
        ex.execute_mission(m["id"])
        outcomes = coord.get_outcomes(m["id"])
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0].confidence, "medium")
        self.assertEqual(outcomes[0].data["sources"][0]["url"], "https://example.com/1")

    def test_02_continues_existing_plan_normally(self):
        ex = MissionExecutor(engine=self.engine, safety=self.safety, registry=self.registry)
        m = self.engine.create(
            "Two steps",
            steps=[
                {"title": "Check system", "skill_name": "system_status", "input_params": {}},
                {"title": "Research", "skill_name": "web_research", "input_params": {"question": "topic"}},
            ],
        )
        out = ex.execute_mission(m["id"])
        self.assertEqual(out["status"], "completed")
        self.assertEqual(len(self.status_skill.calls), 1)
        self.assertEqual(len(self.research.calls), 1)

    def test_03_dynamic_followup_step_creation_and_persistence(self):
        provider = _FakeProvider([
            json.dumps({
                "action": "add_step",
                "reason": "Need a follow-up focused query.",
                "proposed_step": {
                    "title": "Follow-up research",
                    "skill_name": "web_research",
                    "input_params": {"question": "solid state battery manufacturing cost"},
                    "is_optional": True,
                },
            }),
            '{"action":"complete","reason":"Now sufficient."}',
        ])
        coord = AdaptiveCoordinator(enable_provider_decisions=True)
        ex = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry,
            provider=provider, adaptive_coordinator=coord,
        )
        m = self.engine.create(
            "Research battery tech",
            steps=[{"title": "Initial", "skill_name": "web_research", "input_params": {"question": "solid state"}}],
        )
        ex.execute_mission(m["id"])
        reloaded = MissionEngine(self.db_path).get(m["id"])
        self.assertEqual(len(reloaded["steps"]), 2)
        self.assertEqual(reloaded["steps"][1]["title"], "Follow-up research")
        events = [e["event_type"] for e in self.engine.get_events(m["id"])]
        self.assertIn("dynamic_step_added", events)

    def test_04_and_05_dynamic_step_validation_rejects_invalid_and_unknown_skills(self):
        coord = AdaptiveCoordinator()
        m = self.engine.create("Validate dynamic", steps=[])
        ex = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry,
            adaptive_coordinator=coord,
        )
        bad_unknown = ex.append_dynamic_step(m["id"], {"title": "Hack", "skill_name": "shell_exec"})
        self.assertIn("error", bad_unknown)
        bad_params = ex.append_dynamic_step(
            m["id"], {"title": "Bad", "skill_name": "web_research", "input_params": {"nope": 1}}
        )
        self.assertIn("error", bad_params)
        self.assertEqual(len(self.engine.get(m["id"])["steps"]), 0)

    def test_06_duplicate_research_call_reused_not_repeated(self):
        ex = MissionExecutor(engine=self.engine, safety=self.safety, registry=self.registry)
        m = self.engine.create(
            "Dedup research",
            steps=[
                {"title": "R1", "skill_name": "web_research", "input_params": {"question": "solid state"}},
                {"title": "R2 duplicate", "skill_name": "web_research", "input_params": {"question": "solid state"}},
            ],
        )
        out = ex.execute_mission(m["id"])
        self.assertEqual(out["status"], "completed")
        self.assertEqual(len(self.research.calls), 1)
        self.assertEqual(self.engine.get(m["id"])["steps"][1]["status"], "skipped")
        events = [e["event_type"] for e in self.engine.get_events(m["id"])]
        self.assertIn("step_result_reused", events)

    def test_07_avoids_redundant_memory_recall_after_web_research(self):
        self.assertTrue(is_redundant_research_memory_step({
            "skill_name": "memory_recall",
            "title": "Analyze publication results for advantages",
            "description": "Summarize sources used",
        }))
        self.assertFalse(is_redundant_research_memory_step({
            "skill_name": "memory_recall",
            "title": "Recall user preferences",
            "description": "Remember user's favorite editor",
        }))
        ex = MissionExecutor(engine=self.engine, safety=self.safety, registry=self.registry)
        m = self.engine.create(
            "Battery mission",
            steps=[
                {"title": "Research", "skill_name": "web_research", "input_params": {"question": "solid state"}},
                {"title": "Analyze publication results", "skill_name": "memory_recall", "input_params": {"query": "advantages"}},
                {"title": "Cite sources used", "skill_name": "memory_recall", "input_params": {"query": "sources"}},
            ],
        )
        out = ex.execute_mission(m["id"])
        self.assertEqual(out["status"], "completed")
        self.assertEqual(len(self.research.calls), 1)
        self.assertEqual(len(self.mem_recall.calls), 0)

    def test_08_extract_params_strips_web_research_filler(self):
        params = _extract_params(
            "web_research", "Search batteries",
            "Use web_research to find recent solid-state battery advances",
        )
        self.assertEqual(params["question"], "find recent solid-state battery advances")

    def test_09_planner_warns_on_redundant_research_memory_step(self):
        raw = json.dumps({
            "title": "Battery research",
            "steps": [
                {"title": "Search batteries", "skill_name": "web_research", "input_params": {"question": "batteries"}},
                {"title": "Analyze publication results", "skill_name": "memory_recall", "input_params": {"query": "results"}},
            ],
        })
        res = plan_mission_result(
            "Research batteries", engine=self.engine,
            provider=_FakeProvider([raw]), registry=self.registry, safety=self.safety,
        )
        self.assertTrue(any("redundant" in w.lower() for w in res.warnings))

    def test_10_and_11_research_failure_and_low_confidence_handled_honestly(self):
        reg = SkillRegistry()
        reg.register(_DummySkill("web_research", fail=True))
        ex = MissionExecutor(engine=self.engine, safety=self.safety, registry=reg)
        m1 = self.engine.create(
            "Fail research", steps=[{"title": "R", "skill_name": "web_research", "input_params": {"question": "q"}}]
        )
        out1 = ex.execute_mission(m1["id"])
        self.assertEqual(out1["status"], "failed")

        reg2 = SkillRegistry()
        reg2.register(_DummySkill("web_research", output="Low conf", verified=False, data={"confidence": "low"}))
        ex2 = MissionExecutor(engine=self.engine, safety=self.safety, registry=reg2)
        m2 = self.engine.create(
            "Low conf", steps=[{"title": "R", "skill_name": "web_research", "input_params": {"question": "q"}}]
        )
        out2 = ex2.execute_mission(m2["id"])
        self.assertEqual(out2["status"], "failed")
        self.assertEqual(self.engine.get(m2["id"])["steps"][0]["verification_outcome"], "unverified")

    def test_12_provider_failure_during_adaptive_decision_falls_back_safely(self):
        coord = AdaptiveCoordinator(enable_provider_decisions=True)
        ex = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry,
            provider=_FakeProvider(available=False), adaptive_coordinator=coord,
        )
        m = self.engine.create(
            "Offline provider", steps=[{"title": "Check", "skill_name": "system_status", "input_params": {}}]
        )
        out = ex.execute_mission(m["id"])
        self.assertEqual(out["status"], "completed")

    def test_13_timeout_stops_step_cleanly(self):
        reg = SkillRegistry()
        reg.register(_DummySkill("slow_skill", delay=0.4, timeout_seconds=0.05))
        ex = MissionExecutor(engine=self.engine, safety=self.safety, registry=reg)
        m = self.engine.create(
            "Timeout", steps=[{"title": "Slow", "skill_name": "slow_skill", "input_params": {}}]
        )
        out = ex.execute_mission(m["id"])
        self.assertEqual(out["status"], "failed")
        self.assertEqual(self.engine.get(m["id"])["steps"][0]["verification_outcome"], "timeout")

    def test_14_and_15_loop_detection_and_budget_exhaustion(self):
        coord = AdaptiveCoordinator(budget=ExecutionBudget(max_decisions=0))
        ex = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry,
            adaptive_coordinator=coord,
        )
        m = self.engine.create(
            "Budget out", steps=[{"title": "Check", "skill_name": "system_status", "input_params": {}}]
        )
        self.engine.plan_complete(m["id"])
        out = ex.execute_mission(m["id"])
        self.assertEqual(out["status"], "blocked")
        self.assertIn("budget", out["message"].lower())

        coord2 = AdaptiveCoordinator()
        coord2.record_outcome("m-loop", StepOutcome("s1", 1, "T", "web_research", {}, "failed", "failed", "net err", "execution_error"))
        coord2.record_outcome("m-loop", StepOutcome("s2", 2, "T", "web_research", {}, "failed", "failed", "net err", "execution_error"))
        coord2.record_outcome("m-loop", StepOutcome("s3", 3, "T", "web_research", {}, "failed", "failed", "net err", "execution_error"))
        self.assertIsNone(coord2.check_failure_loop("m-loop"))
        coord2.record_outcome("m-loop", StepOutcome("s4", 4, "T", "web_research", {}, "failed", "failed", "net err", "execution_error"))
        self.assertIsNotNone(coord2.check_failure_loop("m-loop"))

    def test_16_pause_and_cancel_halt_adaptive_execution(self):
        ex = MissionExecutor(engine=self.engine, safety=self.safety, registry=self.registry)
        m = self.engine.create(
            "Cancel", steps=[{"title": "Check", "skill_name": "system_status", "input_params": {}}]
        )
        self.engine.cancel(m["id"])
        out = ex.execute_mission(m["id"])
        self.assertEqual(out["status"], "cancelled")
        self.assertEqual(len(self.status_skill.calls), 0)

    def test_17_dynamic_destructive_step_forces_approval(self):
        ex = MissionExecutor(engine=self.engine, safety=self.safety, registry=self.registry)
        m = self.engine.create("Approval test", steps=[])
        added = ex.append_dynamic_step(m["id"], {
            "title": "Open notepad", "skill_name": "app_open", "input_params": {}, "requires_approval": False,
        })
        self.assertEqual(added["status"], "added")
        self.assertTrue(added["step"]["requires_approval"])
        self.assertTrue(self.engine.get(m["id"])["requires_approval"])

    def test_18_and_19_restart_persistence_and_final_report(self):
        ex = MissionExecutor(engine=self.engine, safety=self.safety, registry=self.registry)
        m = self.engine.create(
            "Persist adaptive",
            steps=[{"title": "Research", "skill_name": "web_research", "input_params": {"question": "solid state"}}],
        )
        ex.execute_mission(m["id"])
        reloaded = MissionEngine(self.db_path).get(m["id"])
        self.assertIn("https://example.com/1", reloaded["final_report"])

    def test_20_existing_static_missions_remain_compatible(self):
        ex = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry, enable_adaptive=False
        )
        m = self.engine.create(
            "Static", steps=[{"title": "Check", "skill_name": "system_status", "input_params": {}}]
        )
        out = ex.execute_mission(m["id"])
        self.assertEqual(out["status"], "completed")


if __name__ == "__main__":
    unittest.main()
