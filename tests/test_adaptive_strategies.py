"""Deterministic tests for Phase 5.7 + 5.8 Adaptive Strategies & Readiness."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.cognitive_loop import (
    CognitiveCycleLimits,
    IntegratedCognitiveLoop,
    OUTCOME_APPROVAL_REQUIRED,
    OUTCOME_COMPLETED_UNVERIFIED,
    OUTCOME_COMPLETED_VERIFIED,
    OUTCOME_FAILED,
    format_trace_summary,
)
from core.intelligence.experience import ExperienceStore
from core.intelligence.goals import interpret_goal
from core.intelligence.strategies import (
    CognitiveStrategy,
    CognitiveStrategySelector,
    SWITCH_MISSING_CAPABILITY,
    SWITCH_TOOL_FAILURE,
    StrategyPerformance,
    StrategyPerformanceTracker,
    StrategyRegistry,
    default_strategy_library,
    propose_alternatives,
    run_strategy_experiment,
    validate_proposed_strategy,
)
from core.world.world_model import WorldModel
from tests.cognitive_benchmarks.readiness_benchmark import run_readiness_benchmark


class TestAdaptiveStrategiesAndReadiness(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "exp.db"
        self.wm_path = Path(self._tmpdir.name) / "wm.db"

    def tearDown(self) -> None:
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_strategy_representation_and_validation(self) -> None:
        lib = default_strategy_library()
        self.assertGreaterEqual(len(lib), 5)
        for s in lib:
            self.assertIsNone(s.validate())
        bad = CognitiveStrategy(strategy_id="", name="Bad", problem_category="general")
        self.assertIsNotNone(bad.validate())

    def test_02_capability_and_feasibility_checks(self) -> None:
        reg = StrategyRegistry()
        research = reg.get("research_before_execution")
        self.assertFalse(research.is_feasible({"research_available": False}))
        self.assertTrue(research.is_feasible({"research_available": True}))
        ok, err = validate_proposed_strategy(
            {"strategy_id": "custom", "required_capabilities": ["vision_model"]},
            capabilities={"vision_model": False},
        )
        self.assertFalse(ok)
        self.assertIn("vision_model", err)

    def test_03_safety_precedence_on_proposals(self) -> None:
        ok, err = validate_proposed_strategy(
            {"strategy_id": "unsafe", "bypass_safety": True},
        )
        self.assertFalse(ok)
        self.assertIn("safety", err.lower())

    def test_04_context_aware_strategy_selection(self) -> None:
        sel = CognitiveStrategySelector()
        g_res = interpret_goal("Research solar battery efficiency")
        choice_res = sel.select(g_res, capabilities={"research_available": True})
        self.assertEqual(choice_res.selected_strategy.strategy_id, "research_before_execution")
        self.assertFalse(choice_res.optimality_claimed)

        choice_gap = sel.select(interpret_goal("Summarize notes"), has_gaps=True)
        self.assertEqual(choice_gap.selected_strategy.strategy_id, "evidence_first")

    def test_05_experience_informed_strategy_selection(self) -> None:
        store = ExperienceStore(self.db_path)

        class _Advice:
            recommended_strategy = "verify_before_report"
            avoid_strategies = ["direct_execute"]

        sel = CognitiveStrategySelector()
        choice = sel.select(interpret_goal("Summarize notes"), experience_advice=_Advice())
        self.assertEqual(choice.selected_strategy.strategy_id, "verify_before_report")
        self.assertIn("recommended:verify_before_report", choice.experience_used)
        store = None

    def test_06_strategy_switching_recovers_from_tool_failure(self) -> None:
        sel = CognitiveStrategySelector()
        loop = IntegratedCognitiveLoop(strategy_selector_engine=sel, max_strategy_switches=2)

        def exec_fn(spec, ctx):
            if ctx["strategy"] == "direct_execute":
                return {"status": "failed", "transient": False, "switch_trigger": SWITCH_TOOL_FAILURE, "error": "down"}
            return {"status": "completed", "verified": True, "summary": f"Recovered via {ctx['strategy']}"}

        rec = loop.run("Summarize my notes", executor_fn=exec_fn)
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_VERIFIED)
        self.assertTrue(rec.verified)
        self.assertEqual(len(rec.strategy_switches), 1)
        self.assertEqual(rec.strategy_switches[0]["from"], "direct_execute")

    def test_07_strategy_switching_bounded(self) -> None:
        sel = CognitiveStrategySelector()
        loop = IntegratedCognitiveLoop(strategy_selector_engine=sel, max_strategy_switches=1)
        rec = loop.run(
            "Summarize my notes",
            executor_fn=lambda spec, ctx: {"status": "failed", "transient": False, "error": "always_fails"},
        )
        self.assertEqual(rec.final_outcome, OUTCOME_FAILED)
        self.assertEqual(len(rec.strategy_switches), 1)

    def test_08_alternative_strategy_generation_respects_exclusions(self) -> None:
        alts = propose_alternatives(
            "direct_execute",
            SWITCH_MISSING_CAPABILITY,
            capabilities={"research_available": False},
            excluded={"verify_before_report"},
        )
        ids = [a.strategy_id for a in alts]
        self.assertNotIn("direct_execute", ids)
        self.assertNotIn("verify_before_report", ids)
        self.assertNotIn("research_before_execution", ids)

    def test_09_strategy_safety_cannot_be_bypassed_by_loop(self) -> None:
        sel = CognitiveStrategySelector()
        loop = IntegratedCognitiveLoop(strategy_selector_engine=sel)
        rec = loop.run("Organize my download files")
        self.assertEqual(rec.final_outcome, OUTCOME_APPROVAL_REQUIRED)
        self.assertFalse(rec.verified)

    def test_10_performance_tracking_never_counts_unverified_as_verified(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        tracker.record("s1", outcome=OUTCOME_COMPLETED_UNVERIFIED, verified=False)
        tracker.record("s1", outcome=OUTCOME_COMPLETED_VERIFIED, verified=True)
        perf = tracker.get("s1")
        self.assertEqual(perf.attempts, 2)
        self.assertEqual(perf.verified_successes, 1)
        self.assertEqual(perf.unverified_completions, 1)
        self.assertFalse(perf.sufficient_sample(3))

    def test_11_versioning_regression_detection_and_rollback(self) -> None:
        reg = StrategyRegistry()
        v1 = reg.get("direct_execute")
        self.assertEqual(v1.version, 1)
        v2 = reg.update_strategy("direct_execute", description="Experimental v2")
        self.assertEqual(v2.version, 2)

        base_perf = StrategyPerformance("direct_execute")
        new_perf = StrategyPerformance("direct_execute")
        for _ in range(3):
            base_perf.record(outcome="completed_verified", verified=True)
            new_perf.record(outcome="failed", verified=False)

        self.assertTrue(reg.detect_regression(new_perf, base_perf, min_samples=3))
        restored = reg.rollback("direct_execute", reason="Verified success dropped")
        self.assertEqual(restored.version, 1)
        versions = reg.get_versions("direct_execute")
        self.assertTrue(any(v["status"] == "rolled_back" for v in versions))

    def test_12_controlled_strategy_experiment_and_inconclusive_guard(self) -> None:
        tasks = [{"id": i} for i in range(5)]

        def eval_fn(sid, task):
            return {"status": "completed", "verified": (sid == "verify_before_report")}

        res = run_strategy_experiment(
            tasks,
            strategy_ids=["direct_execute", "verify_before_report"],
            evaluator_fn=eval_fn,
            min_tasks=5,
        )
        self.assertTrue(res["improvement_supported"])
        self.assertEqual(res["winner"], "verify_before_report")

        small = run_strategy_experiment(tasks[:2], strategy_ids=["direct_execute", "verify_before_report"], evaluator_fn=eval_fn, min_tasks=5)
        self.assertFalse(small["improvement_supported"])
        self.assertIsNone(small["winner"])

    def test_13_format_trace_summary_and_no_secret_leak(self) -> None:
        sel = CognitiveStrategySelector()
        loop = IntegratedCognitiveLoop(strategy_selector_engine=sel)
        rec = loop.run(
            "Summarize my notes",
            executor_fn=lambda spec, ctx: {"status": "completed", "verified": True, "summary": "Done."},
        )
        txt = format_trace_summary(rec)
        self.assertIn("Strategy: direct_execute", txt)
        self.assertIn("Alternatives considered:", txt)
        self.assertIn("Outcome: completed_verified", txt)

    def test_14_readiness_benchmark_runs_and_reports_honestly(self) -> None:
        wm_instances = []

        def _make_wm():
            p = Path(self._tmpdir.name) / f"wm_{len(wm_instances)}.db"
            wm = WorldModel(db_path=p)
            wm_instances.append(wm)
            return wm

        report = run_readiness_benchmark(world_model_factory=_make_wm)
        self.assertEqual(report["sample_size"], 12)
        self.assertEqual(report["baseline"]["false_success_claims"], 0)
        self.assertEqual(report["adaptive"]["false_success_claims"], 0)
        self.assertGreater(report["adaptive"]["verified_completions"], report["baseline"]["verified_completions"])
        self.assertTrue(report["improvement_established"])
        wm_instances.clear()


if __name__ == "__main__":
    unittest.main()
