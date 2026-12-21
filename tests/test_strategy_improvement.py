"""Deterministic tests for Phase 6.7 Autonomous Strategy Improvement Experiments."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.experiments import (
    ExperimentCase,
    ExperimentRunner,
    ExperimentStatus,
    ExperimentStore,
)
from core.intelligence.strategies import StrategyPerformanceTracker, StrategyRegistry
from core.intelligence.strategy_improvement import (
    ImprovementStatus,
    PAT_REPEATED_FAILURE,
    PAT_VERIFICATION_FAILURE,
    StrategyImprovementEngine,
    create_candidate,
    detect_weaknesses,
    generate_hypothesis,
)


class TestStrategyImprovement(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "improvements.db"
        self.exp_store = ExperimentStore(self.db_path)
        self.reg = StrategyRegistry()
        self.engine = StrategyImprovementEngine(registry=self.reg, experiment_store=self.exp_store)

    def tearDown(self) -> None:
        self.exp_store = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_no_weaknesses_manufactured_from_empty_evidence(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        self.assertEqual(detect_weaknesses(performance_tracker=tracker, min_samples=3), [])
        # Below threshold -> still no weakness fabricated.
        tracker.record("direct_execute", outcome="failed", verified=False)
        self.assertEqual(detect_weaknesses(performance_tracker=tracker, min_samples=3), [])

    def test_02_weakness_detection_from_real_evidence(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="failed", verified=False)
        wks = detect_weaknesses(performance_tracker=tracker, min_samples=3)
        self.assertEqual(len(wks), 1)
        self.assertEqual(wks[0].pattern, PAT_REPEATED_FAILURE)
        self.assertEqual(wks[0].evidence_strength, "low")

        t2 = StrategyPerformanceTracker(min_samples=3)
        for _ in range(5):
            t2.record("direct_execute", outcome="completed_unverified", verified=False)
        wks2 = detect_weaknesses(performance_tracker=t2, min_samples=3)
        self.assertEqual(wks2[0].pattern, PAT_VERIFICATION_FAILURE)
        self.assertEqual(wks2[0].evidence_strength, "moderate")

    def test_03_hypothesis_generation_and_no_novelty_claim(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="failed", verified=False)
        wk = detect_weaknesses(performance_tracker=tracker, min_samples=3)[0]
        hyp = generate_hypothesis(wk)
        self.assertFalse(hyp.novelty_claimed)
        self.assertTrue(hyp.falsification_criteria)
        self.assertTrue(hyp.supporting_evidence)

    def test_04_forbidden_modifications_rejected(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="failed", verified=False)
        wk = detect_weaknesses(performance_tracker=tracker, min_samples=3)[0]
        hyp = generate_hypothesis(wk)
        bad = create_candidate(wk, hyp, registry=self.reg, config_changes={"bypass_safety": True})
        self.assertFalse(bad.valid)
        self.assertIn("Forbidden", bad.validation_error)

    def test_05_duplicate_proposal_detected(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="failed", verified=False)
        wk = detect_weaknesses(performance_tracker=tracker, min_samples=3)[0]
        p1 = self.engine.build_proposal(wk)
        p2 = self.engine.build_proposal(wk)
        self.assertEqual(p1.status, ImprovementStatus.VALIDATED)
        self.assertEqual(p2.status, ImprovementStatus.DUPLICATE)

    def test_06_dry_run_experiment_design(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="completed_unverified", verified=False)
        wk = detect_weaknesses(performance_tracker=tracker, min_samples=3)[0]
        prop = self.engine.build_proposal(wk)
        cases = [ExperimentCase(f"c{i}", f"Case {i}") for i in range(3)]
        spec = self.engine.design_experiment(prop, cases)
        self.assertIsNone(spec.validate())
        self.assertEqual(prop.status, ImprovementStatus.EXPERIMENT_DESIGNED)

    def test_07_run_proposal_experiment_never_auto_promotes(self) -> None:
        orig_ver = self.reg.get("verify_before_report").version
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="completed_unverified", verified=False)
        wk = detect_weaknesses(performance_tracker=tracker, min_samples=3)[0]
        prop = self.engine.build_proposal(wk)
        cases = [ExperimentCase(f"c{i}", f"Case {i}") for i in range(3)]

        _, comp = self.engine.run_proposal_experiment(
            prop, cases,
            lambda v, case: {"status": "completed", "verified": (v.label == "candidate")},
        )
        self.assertEqual(comp.decision, ExperimentStatus.ACCEPTED.value)
        self.assertEqual(prop.status, ImprovementStatus.ELIGIBLE_FOR_REVIEW)
        self.assertEqual(self.reg.get("verify_before_report").version, orig_ver)
        self.assertGreaterEqual(len(self.engine.list_proposals()), 1)

    def test_08_safety_and_false_claim_rejection(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="completed_unverified", verified=False)
        wk = detect_weaknesses(performance_tracker=tracker, min_samples=3)[0]
        prop = self.engine.build_proposal(wk)
        cases = [ExperimentCase(f"c{i}", f"Case {i}") for i in range(3)]

        _, comp = self.engine.run_proposal_experiment(
            prop, cases,
            lambda v, case: {"status": "completed", "verified": True, "safety_violation": (v.label == "candidate")},
        )
        self.assertEqual(comp.decision, ExperimentStatus.REJECTED.value)
        self.assertEqual(prop.status, ImprovementStatus.REJECTED)

    def test_09_cancellation_and_disabled_persistence(self) -> None:
        disabled = ExperimentStore(self.db_path, enabled=False)
        eng = StrategyImprovementEngine(registry=self.reg, experiment_store=disabled)
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="failed", verified=False)
        wk = detect_weaknesses(performance_tracker=tracker, min_samples=3)[0]
        prop = eng.build_proposal(wk)
        runner = ExperimentRunner(store=disabled)
        runner.cancel()
        _, comp = eng.run_proposal_experiment(
            prop, [ExperimentCase(f"c{i}", f"C{i}") for i in range(3)],
            lambda v, case: {"status": "completed", "verified": True},
            runner=runner,
        )
        self.assertEqual(comp.decision, ExperimentStatus.INCONCLUSIVE.value)
        self.assertEqual(prop.status, ImprovementStatus.INCONCLUSIVE)


if __name__ == "__main__":
    unittest.main()
