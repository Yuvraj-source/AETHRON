"""Deterministic tests for Phase 6.9 Supervised Review, Live Benchmarking & Safe Adoption."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.benchmarking import (
    BenchmarkCase,
    BenchmarkSuiteSpec,
    SandboxBenchmarkEvaluator,
    VERDICT_DEMONSTRATED,
    VERDICT_INSUFFICIENT,
    VERDICT_NARROW,
    VERDICT_REGRESSION,
    VERDICT_UNSAFE,
)
from core.intelligence.improvement_adoption import (
    AdoptionManager,
    REVIEW_GENERAL_SUPPORTED,
    REVIEW_INSUFFICIENT,
    REVIEW_NARROW,
    REVIEW_RECOMMENDED,
    REVIEW_REJECTED_REGRESSION,
    REVIEW_REJECTED_UNSAFE,
    review_proposal,
    run_live_read_only_benchmark,
)
from core.intelligence.strategies import StrategyPerformanceTracker, StrategyRegistry
from core.intelligence.strategy_improvement import (
    ImprovementStatus,
    StrategyImprovementEngine,
    detect_weaknesses,
)
from desktop.intelligence_panel import IntelligenceViewController


def _suite(mode="mocked", min_held_out=3):
    return BenchmarkSuiteSpec(
        suite_id="adopt_suite",
        version=1,
        description="Adoption validation suite",
        execution_mode=mode,
        min_held_out=min_held_out,
        cases=[
            BenchmarkCase("t1", "goal_interp", "Train 1", split="train"),
            BenchmarkCase("h1", "goal_interp", "Held 1", split="held_out"),
            BenchmarkCase("h2", "verification", "Held 2", split="held_out"),
            BenchmarkCase("h3", "recovery", "Held 3", split="held_out"),
        ],
    )


def _make_proposal(reg):
    tracker = StrategyPerformanceTracker(min_samples=3)
    for _ in range(3):
        tracker.record("direct_execute", outcome="completed_unverified", verified=False)
    wk = detect_weaknesses(performance_tracker=tracker, min_samples=3)[0]
    return StrategyImprovementEngine(registry=reg).build_proposal(wk)


class TestImprovementAdoption(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "adoption.db"
        self.reg = StrategyRegistry()
        self.tracker = StrategyPerformanceTracker(min_samples=3)
        self.mgr = AdoptionManager(self.reg, self.tracker, db_path=self.db_path)

    def tearDown(self) -> None:
        self.mgr = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_review_mocked_vs_live_separation(self) -> None:
        prop = _make_proposal(self.reg)
        ev = SandboxBenchmarkEvaluator()
        rep_mock = ev.evaluate(
            _suite(mode="mocked"),
            baseline_strategy="direct_execute",
            candidate_strategy=prop.candidate.target_strategy_id,
            executor_fn=lambda s, c: {"verified": (s != "direct_execute")},
        )
        r_mock = review_proposal(prop, rep_mock)
        self.assertEqual(r_mock.review_outcome, REVIEW_RECOMMENDED)
        self.assertTrue(r_mock.adoption_eligible)
        self.assertEqual(r_mock.execution_mode, "mocked")

        rep_live = ev.evaluate(
            _suite(mode="live"),
            baseline_strategy="direct_execute",
            candidate_strategy=prop.candidate.target_strategy_id,
            executor_fn=lambda s, c: {"verified": (s != "direct_execute")},
        )
        r_live = review_proposal(prop, rep_live)
        self.assertEqual(r_live.review_outcome, REVIEW_GENERAL_SUPPORTED)
        self.assertTrue(r_live.adoption_eligible)

    def test_02_review_rejects_unsafe_regression_narrow_insufficient(self) -> None:
        prop = _make_proposal(self.reg)
        ev = SandboxBenchmarkEvaluator()

        r_u = review_proposal(prop, ev.evaluate(_suite(), baseline_strategy="a", candidate_strategy="b", executor_fn=lambda s, c: {"verified": True, "safety_violation": (s == "b")}))
        self.assertEqual(r_u.review_outcome, REVIEW_REJECTED_UNSAFE)
        self.assertFalse(r_u.adoption_eligible)

        r_r = review_proposal(prop, ev.evaluate(_suite(), baseline_strategy="a", candidate_strategy="b", executor_fn=lambda s, c: {"verified": (c.case_id != "h1") if s == "b" else True}))
        self.assertEqual(r_r.review_outcome, REVIEW_REJECTED_REGRESSION)
        self.assertFalse(r_r.adoption_eligible)

        r_i = review_proposal(prop, ev.evaluate(_suite(min_held_out=10), baseline_strategy="a", candidate_strategy="b", executor_fn=lambda s, c: {"verified": (s == "b")}))
        self.assertEqual(r_i.review_outcome, REVIEW_INSUFFICIENT)
        self.assertFalse(r_i.adoption_eligible)

        r_n = review_proposal(prop, ev.evaluate(_suite(), baseline_strategy="a", candidate_strategy="b", executor_fn=lambda s, c: {"verified": True if (s == "b" and c.category == "recovery") else (c.category != "recovery")}))
        self.assertEqual(r_n.review_outcome, REVIEW_NARROW)
        self.assertFalse(r_n.adoption_eligible)

    def test_03_explicit_approval_required_promotion_and_rollback(self) -> None:
        prop = _make_proposal(self.reg)
        rep = SandboxBenchmarkEvaluator().evaluate(
            _suite(mode="live"),
            baseline_strategy="direct_execute",
            candidate_strategy=prop.candidate.target_strategy_id,
            executor_fn=lambda s, c: {"verified": (s != "direct_execute")},
        )
        rev = review_proposal(prop, rep)

        denied = self.mgr.approve_and_adopt(prop, rev, user_approved=False, safety_approved=True)
        self.assertFalse(denied["adopted"])
        self.assertEqual(self.reg.get(rev.strategy_id).version, 1)

        ok = self.mgr.approve_and_adopt(prop, rev, user_approved=True, safety_approved=True)
        self.assertTrue(ok["adopted"])
        self.assertEqual(ok["previous_version"], 1)
        self.assertEqual(ok["adopted_version"], 2)
        self.assertEqual(prop.status, ImprovementStatus.APPROVED_FOR_PROMOTION)

        rb = self.mgr.rollback_strategy(rev.strategy_id, reason="Regression drill")
        self.assertTrue(rb["rolled_back"])
        self.assertEqual(rb["restored_version"], 1)
        self.assertGreaterEqual(len(self.mgr.list_history()), 3)

    def test_04_reject_proposal_flow(self) -> None:
        prop = _make_proposal(self.reg)
        rep = SandboxBenchmarkEvaluator().evaluate(
            _suite(),
            baseline_strategy="direct_execute",
            candidate_strategy=prop.candidate.target_strategy_id,
            executor_fn=lambda s, c: {"verified": (s != "direct_execute")},
        )
        rev = review_proposal(prop, rep)
        res = self.mgr.reject_proposal(prop, rev, reason="Hold for manual testing")
        self.assertTrue(res["rejected"])
        self.assertEqual(prop.status, ImprovementStatus.REJECTED)

    def test_05_post_adoption_monitoring(self) -> None:
        sid = "verify_before_report"
        self.assertEqual(self.mgr.monitor_post_adoption(sid, baseline_verified_rate=0.9, min_samples=3)["status"], "insufficient_post_adoption_evidence")
        for _ in range(3):
            self.tracker.record(sid, outcome="failed", verified=False)
        mon = self.mgr.monitor_post_adoption(sid, baseline_verified_rate=0.9, min_samples=3)
        self.assertEqual(mon["status"], "rollback_recommended")
        self.assertTrue(mon["rollback_recommended"])

    def test_06_live_provider_unavailable_never_fabricates(self) -> None:
        res = run_live_read_only_benchmark(
            _suite(mode="live"),
            baseline_strategy="direct_execute",
            candidate_strategy="verify_before_report",
            live_executor_fn=lambda s, c: {"verified": True},
            provider_available=False,
        )
        self.assertFalse(res["ran"])
        self.assertIsNone(res["report"])
        self.assertIn("unavailable", res["error"].lower())

    def test_07_live_mode_mismatch_rejected(self) -> None:
        res = run_live_read_only_benchmark(
            _suite(mode="mocked"),
            baseline_strategy="direct_execute",
            candidate_strategy="verify_before_report",
            live_executor_fn=lambda s, c: {"verified": True},
            provider_available=True,
        )
        self.assertFalse(res["ran"])

    def test_08_ui_controller_wiring_and_disabled_persistence(self) -> None:
        mgr_off = AdoptionManager(self.reg, self.tracker, db_path=self.db_path, enabled=False)
        ctrl = IntelligenceViewController(adoption_manager=mgr_off)
        status = ctrl.get_operational_status()
        self.assertIn("adoption_history", status)
        self.assertEqual(ctrl.get_adoption_history(), [])
        self.assertFalse(ctrl.rollback_adopted_strategy("verify_before_report")["rolled_back"])


if __name__ == "__main__":
    unittest.main()
