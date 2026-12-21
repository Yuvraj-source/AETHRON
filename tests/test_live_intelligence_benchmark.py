"""Focused deterministic tests for Phase 8.0 Live Intelligence Benchmark."""

from __future__ import annotations

import unittest

from tests.cognitive_benchmarks.live_intelligence_benchmark import (
    MODE_FIXTURE,
    MODE_LIVE_TOOL,
    default_benchmark_tasks,
    run_live_intelligence_benchmark,
)


class TestLiveIntelligenceBenchmark(unittest.TestCase):
    def test_01_has_at_least_20_scenarios_across_all_categories(self) -> None:
        tasks = default_benchmark_tasks()
        self.assertGreaterEqual(len(tasks), 20)
        cats = {t.category for t in tasks}
        self.assertEqual(len(cats), 6)

    def test_02_non_live_modes_run_cleanly_and_stay_separated(self) -> None:
        report = run_live_intelligence_benchmark(include_live_model=False)
        self.assertIn(MODE_LIVE_TOOL, report["by_mode"])
        self.assertIn(MODE_FIXTURE, report["by_mode"])
        self.assertEqual(report["failures"], [])
        self.assertEqual(report["by_mode"][MODE_LIVE_TOOL]["false_completion_claims"], 0)
        self.assertEqual(report["by_mode"][MODE_FIXTURE]["verified"], 1)

    def test_03_paired_comparisons_recorded_without_hidden_leak(self) -> None:
        report = run_live_intelligence_benchmark(include_live_model=False)
        ids = {p["task_id"] for p in report["paired_comparisons"]}
        self.assertIn("D2_strategy_switch_on_failure", ids)
        self.assertIn("E1_prior_success_pattern", ids)
        d2 = next(p for p in report["paired_comparisons"] if p["task_id"] == "D2_strategy_switch_on_failure")
        self.assertFalse(d2["baseline"]["verified"])
        self.assertTrue(d2["adaptive"]["verified"])


if __name__ == "__main__":
    unittest.main()
