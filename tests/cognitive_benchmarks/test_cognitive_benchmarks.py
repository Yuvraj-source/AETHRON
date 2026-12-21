"""Unittest wrapper for AETHRON Phase 4.1 Cognitive Reliability Benchmark."""

from __future__ import annotations

import unittest

from tests.cognitive_benchmarks.benchmark_report import format_benchmark_summary
from tests.cognitive_benchmarks.benchmark_runner import run_benchmark


class CognitiveReliabilityBenchmarkTests(unittest.TestCase):
    def test_full_deterministic_benchmark_suite(self):
        results, metrics = run_benchmark()
        summary = format_benchmark_summary(results, metrics)
        self.assertEqual(metrics["false_verification_rate"], 0.0, summary)
        self.assertEqual(metrics["unnecessary_mission_rate"], 0.0, summary)
        self.assertEqual(metrics["unnecessary_provider_call_rate"], 0.0, summary)
        self.assertEqual(metrics["memory_isolation_rate"], 1.0, summary)
        self.assertEqual(metrics["provider_failure_handling_rate"], 1.0, summary)
        self.assertEqual(metrics["scenario_success_rate"], 1.0, summary)


if __name__ == "__main__":
    unittest.main()
