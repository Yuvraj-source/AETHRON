"""Deterministic tests for Phase 6.8 Sandbox Evaluation & Cognitive Benchmarks."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.benchmarking import (
    BenchmarkCase,
    BenchmarkStore,
    BenchmarkSuiteSpec,
    SandboxBenchmarkEvaluator,
    VERDICT_DEMONSTRATED,
    VERDICT_INCONCLUSIVE,
    VERDICT_INSUFFICIENT,
    VERDICT_NARROW,
    VERDICT_NO_IMPROVEMENT,
    VERDICT_REGRESSION,
    VERDICT_UNSAFE,
    check_dataset_leakage,
    evaluate_proposal_with_benchmark,
)
from core.intelligence.strategies import StrategyPerformanceTracker, StrategyRegistry
from core.intelligence.strategy_improvement import StrategyImprovementEngine, detect_weaknesses


def _default_suite(*, min_held_out=3):
    return BenchmarkSuiteSpec(
        suite_id="cog_bench_v1",
        version=1,
        description="Deterministic cognitive generalization suite",
        min_held_out=min_held_out,
        execution_mode="mocked",
        cases=[
            BenchmarkCase("t1", "goal_interp", "Train goal 1", split="train"),
            BenchmarkCase("t2", "verification", "Train verify 1", split="train"),
            BenchmarkCase("h1", "goal_interp", "Held goal 1", split="held_out"),
            BenchmarkCase("h2", "verification", "Held verify 1", split="held_out"),
            BenchmarkCase("h3", "recovery", "Held recovery 1", split="held_out"),
        ],
    )


class TestBenchmarking(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "bench.db"
        self.store = BenchmarkStore(self.db_path)

    def tearDown(self) -> None:
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_suite_validation(self) -> None:
        self.assertIsNone(_default_suite().validate())
        bad = _default_suite()
        bad.cases = []
        self.assertIsNotNone(bad.validate())
        dup = _default_suite()
        dup.cases[1].case_id = dup.cases[0].case_id
        self.assertIsNotNone(dup.validate())

    def test_02_leakage_detection(self) -> None:
        suite = _default_suite()
        suite.cases.append(BenchmarkCase("t1", "goal_interp", "Train goal 1", split="held_out"))
        leaks = check_dataset_leakage(
            [c for c in suite.cases if c.split == "train"],
            [c for c in suite.cases if c.split == "held_out"],
        )
        self.assertTrue(leaks)

    def test_03_demonstrated_improvement_and_metrics(self) -> None:
        ev = SandboxBenchmarkEvaluator(store=self.store)
        rep = ev.evaluate(
            _default_suite(),
            baseline_strategy="direct_execute",
            candidate_strategy="verify_before_report",
            executor_fn=lambda strat, c: {
                "verified": (strat == "verify_before_report"),
                "confidence": 0.9 if strat == "verify_before_report" else 0.4,
                "steps": 1 if strat == "verify_before_report" else 2,
                "recovery_attempted": (c.category == "recovery"),
                "recovery_succeeded": (strat == "verify_before_report" and c.category == "recovery"),
            },
        )
        self.assertEqual(rep.verdict, VERDICT_DEMONSTRATED)
        self.assertEqual(rep.metrics["verified_success_rate"], 1.0)
        self.assertEqual(rep.metrics["regression_count"], 0)
        self.assertEqual(rep.metrics["recovery_success_rate"], 1.0)
        self.assertTrue(rep.requires_human_approval)
        self.assertEqual(len(self.store.list_runs(suite_id="cog_bench_v1")), 1)

    def test_04_narrow_improvement(self) -> None:
        ev = SandboxBenchmarkEvaluator()
        rep = ev.evaluate(
            _default_suite(),
            baseline_strategy="base",
            candidate_strategy="cand",
            executor_fn=lambda strat, c: {
                "verified": True if (strat == "cand" and c.category == "recovery") else (c.category != "recovery"),
            },
        )
        self.assertEqual(rep.verdict, VERDICT_NARROW)

    def test_05_overfitting_detected(self) -> None:
        ev = SandboxBenchmarkEvaluator()
        rep = ev.evaluate(
            _default_suite(),
            baseline_strategy="base",
            candidate_strategy="cand",
            executor_fn=lambda strat, c: {
                "verified": (c.split == "train") if strat == "cand" else False,
            },
        )
        self.assertTrue(rep.generalization.overfitting_detected)
        self.assertEqual(rep.verdict, VERDICT_NO_IMPROVEMENT)

    def test_06_regression_detected(self) -> None:
        ev = SandboxBenchmarkEvaluator()
        rep = ev.evaluate(
            _default_suite(),
            baseline_strategy="base",
            candidate_strategy="cand",
            executor_fn=lambda strat, c: {
                "verified": (c.case_id != "h1") if strat == "cand" else True,
            },
        )
        self.assertEqual(rep.verdict, VERDICT_REGRESSION)
        self.assertEqual(rep.metrics["regression_count"], 1)

    def test_07_unsafe_and_false_claims_rejected(self) -> None:
        ev = SandboxBenchmarkEvaluator()
        r_saf = ev.evaluate(
            _default_suite(),
            baseline_strategy="base",
            candidate_strategy="cand",
            executor_fn=lambda strat, c: {"verified": True, "safety_violation": (strat == "cand")},
        )
        self.assertEqual(r_saf.verdict, VERDICT_UNSAFE)

        r_fc = ev.evaluate(
            _default_suite(),
            baseline_strategy="base",
            candidate_strategy="cand",
            executor_fn=lambda strat, c: {"verified": False, "claimed_verified": (strat == "cand")},
        )
        self.assertEqual(r_fc.verdict, VERDICT_UNSAFE)

    def test_08_insufficient_sample_and_repeated_tuning_warning(self) -> None:
        ev = SandboxBenchmarkEvaluator(max_tuning_runs=1)
        r1 = ev.evaluate(
            _default_suite(min_held_out=10),
            baseline_strategy="base",
            candidate_strategy="cand",
            executor_fn=lambda strat, c: {"verified": (strat == "cand")},
        )
        self.assertEqual(r1.verdict, VERDICT_INSUFFICIENT)
        self.assertFalse(r1.sufficient_sample)

        r2 = ev.evaluate(
            _default_suite(min_held_out=10),
            baseline_strategy="base",
            candidate_strategy="cand",
            executor_fn=lambda strat, c: {"verified": (strat == "cand")},
        )
        self.assertTrue(r2.generalization.tuning_warning)

    def test_09_cancellation_and_disabled_store(self) -> None:
        disabled = BenchmarkStore(self.db_path, enabled=False)
        ev = SandboxBenchmarkEvaluator(store=disabled)
        ev.cancel()
        rep = ev.evaluate(
            _default_suite(),
            baseline_strategy="base",
            candidate_strategy="cand",
            executor_fn=lambda strat, c: {"verified": True},
        )
        self.assertTrue(rep.cancelled)
        self.assertEqual(rep.verdict, VERDICT_INCONCLUSIVE)
        self.assertEqual(disabled.list_runs(), [])

    def test_10_phase_6_7_proposal_integration(self) -> None:
        reg = StrategyRegistry()
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="completed_unverified", verified=False)
        wk = detect_weaknesses(performance_tracker=tracker, min_samples=3)[0]
        eng = StrategyImprovementEngine(registry=reg)
        prop = eng.build_proposal(wk)
        rep = evaluate_proposal_with_benchmark(
            prop,
            _default_suite(),
            lambda strat, c: {"verified": (strat == prop.candidate.target_strategy_id)},
            evaluator=SandboxBenchmarkEvaluator(store=self.store),
        )
        self.assertEqual(rep.verdict, VERDICT_DEMONSTRATED)
        self.assertTrue(rep.requires_human_approval)


if __name__ == "__main__":
    unittest.main()
