"""Deterministic tests for Phase 7.5 Autonomous Scientific Investigation Loop."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.causal_reasoning import CausalHypothesis, CausalKnowledgeStore, CausalStatus
from core.intelligence.causal_world_model import CausalWorldModel, ExperimentCandidate
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.scientific_investigation import (
    InvestigationGoal,
    InvestigationLimits,
    InvestigationState,
    ScientificInvestigationLoop,
)
from desktop.intelligence_panel import IntelligenceViewController


class TestScientificInvestigation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "sci.db"
        self.store = CausalKnowledgeStore(self.db_path)
        self.cwm = CausalWorldModel(self.store)

    def tearDown(self) -> None:
        self.cwm = None
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    def _goal(self, q="Why did file read fail?", kind="file"):
        return InvestigationGoal("inv_test", q, context_kind=kind)

    def test_01_discriminative_test_resolves_hypothesis(self) -> None:
        cands = [
            ExperimentCandidate("same", "No split", "observation", {"h1": "a", "h2": "a"}),
            ExperimentCandidate("split", "Checks file", "observation", {"h1": "missing", "h2": "exists"}),
        ]
        loop = ScientificInvestigationLoop(causal_world_model=self.cwm)
        res = loop.run(
            self._goal(),
            candidates=cands,
            evidence_executor=lambda plan, h: {
                "evidence_kind": "intervention",
                "supports_hypothesis": True,
                "sample_count": 2,
                "observed_summary": "Confirmed via controlled check.",
            },
        )
        self.assertEqual(res.final_state, InvestigationState.RESOLVED)
        self.assertTrue(res.resolved)
        self.assertEqual(res.steps[0].candidate_id, "split")

    def test_02_ambiguous_evidence_stays_inconclusive(self) -> None:
        loop = ScientificInvestigationLoop(causal_world_model=self.cwm)
        res = loop.run(
            self._goal(),
            candidates=[ExperimentCandidate("c1", "Check", "observation", {"h1": "a", "h2": "b"})],
            evidence_executor=lambda p, h: {"evidence_kind": "observational", "supports_hypothesis": None, "observed_summary": "Ambiguous."},
        )
        self.assertFalse(res.resolved)
        self.assertIn(res.final_state, (InvestigationState.BLOCKED, InvestigationState.INCONCLUSIVE))

    def test_03_contradiction_updates_assessment(self) -> None:
        h1 = CausalHypothesis("h1", "missing_file", "read_error", "m", "p")
        h2 = CausalHypothesis("h2", "permission_denied", "read_error", "m", "p")
        loop = ScientificInvestigationLoop(causal_world_model=self.cwm)
        res = loop.run(
            self._goal(),
            hypotheses=[h1, h2],
            candidates=[
                ExperimentCandidate("c1", "Check exists", "observation", {"h1": "no", "h2": "yes"}),
                ExperimentCandidate("c2", "Check perms", "observation", {"h1": "ok", "h2": "denied"}),
            ],
            evidence_executor=lambda p, h: (
                {"evidence_kind": "intervention", "supports_hypothesis": False, "sample_count": 2, "target_hypothesis_id": "h1"}
                if p.hypothesis_id == "h1"
                else {"evidence_kind": "intervention", "supports_hypothesis": True, "sample_count": 2, "target_hypothesis_id": "h2"}
            ),
        )
        self.assertEqual(res.final_state, InvestigationState.RESOLVED)
        self.assertEqual(res.supported_hypothesis_id, "h2")

    def test_04_no_safe_experiment_reports_blocked(self) -> None:
        loop = ScientificInvestigationLoop(causal_world_model=self.cwm)
        res = loop.run(
            self._goal(),
            candidates=[ExperimentCandidate("bad", "Wipe dir", "bounded_intervention", {"h1": "a", "h2": "b"}, safety_class="unsafe")],
            evidence_executor=lambda p, h: {"supports_hypothesis": True},
        )
        self.assertEqual(res.final_state, InvestigationState.BLOCKED)
        self.assertFalse(res.resolved)

    def test_05_simulation_only_never_marks_resolved(self) -> None:
        loop = ScientificInvestigationLoop(causal_world_model=self.cwm)
        res = loop.run(
            self._goal(),
            candidates=[ExperimentCandidate("sim1", "Simulate", "simulation", {"h1": "a", "h2": "b"})],
            evidence_executor=lambda p, h: {"evidence_kind": "simulated", "supports_hypothesis": True, "sample_count": 5},
        )
        self.assertEqual(res.final_state, InvestigationState.SIMULATION_ONLY)
        self.assertTrue(res.simulated_only)
        self.assertFalse(res.resolved)

    def test_06_step_limit_terminates_honestly(self) -> None:
        cands = [ExperimentCandidate(f"c{i}", f"Check {i}", "observation", {"h1": "a", "h2": "b"}) for i in range(5)]
        loop = ScientificInvestigationLoop(limits=InvestigationLimits(max_steps=2))
        res = loop.run(
            self._goal(),
            candidates=cands,
            evidence_executor=lambda p, h: {"evidence_kind": "observational", "supports_hypothesis": True, "sample_count": 1},
        )
        self.assertEqual(res.final_state, InvestigationState.INCONCLUSIVE)
        self.assertEqual(len(res.steps), 2)

    def test_07_cancellation_and_resume_skips_completed(self) -> None:
        loop = ScientificInvestigationLoop()
        loop.cancel()
        c = loop.run(self._goal(), candidates=[ExperimentCandidate("c1", "Check", "observation", {"h1": "a", "h2": "b"})], evidence_executor=lambda p, h: {})
        self.assertEqual(c.final_state, InvestigationState.CANCELLED)

        loop.reset_cancel()
        seen = []
        r = loop.run(
            self._goal(),
            candidates=[
                ExperimentCandidate("c1", "Done", "observation", {"h1": "a", "h2": "b"}),
                ExperimentCandidate("c2", "Next", "observation", {"h1": "a", "h2": "b"}),
            ],
            completed_candidate_ids={"c1"},
            evidence_executor=lambda p, h: (seen.append(p.question), {"evidence_kind": "intervention", "supports_hypothesis": True, "sample_count": 2})[1],
        )
        self.assertEqual(seen, ["Next"])
        self.assertEqual(r.final_state, InvestigationState.RESOLVED)

    def test_08_unapproved_intervention_waits_for_approval(self) -> None:
        loop = ScientificInvestigationLoop()
        res = loop.run(
            self._goal(),
            candidates=[ExperimentCandidate("i1", "Modify test", "bounded_intervention", {"h1": "a", "h2": "b"}, requires_approval=True)],
            approved=False,
            evidence_executor=lambda p, h: {},
        )
        self.assertEqual(res.final_state, InvestigationState.AWAITING_APPROVAL)

    def test_09_confounder_blocks_resolution(self) -> None:
        loop = ScientificInvestigationLoop(causal_world_model=self.cwm)
        res = loop.run(
            self._goal(),
            candidates=[ExperimentCandidate("c1", "Check", "observation", {"h1": "a", "h2": "b"})],
            evidence_executor=lambda p, h: {"evidence_kind": "intervention", "supports_hypothesis": True, "sample_count": 3, "confounder_found": "disk_full"},
        )
        self.assertFalse(res.resolved)
        self.assertEqual(self.cwm.get_summary()["confounded"], 1)

    def test_10_orchestrator_and_ui_summary(self) -> None:
        orch = AethronOrchestrator()
        res = orch.run_scientific_investigation(
            "Why did tool fail?",
            candidates=[ExperimentCandidate("c1", "Probe tool", "observation", {"h1": "a", "h2": "b"})],
            evidence_executor=lambda p, h: {"evidence_kind": "intervention", "supports_hypothesis": True, "sample_count": 2},
            causal_world_model=self.cwm,
        )
        self.assertTrue(res.resolved)
        ctrl = IntelligenceViewController()
        summary = ctrl.get_investigation_summary([res])
        self.assertEqual(summary["resolved"], 1)


if __name__ == "__main__":
    unittest.main()
