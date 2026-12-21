"""Deterministic & real-temp-file tests for Phase 7.6 Live Investigation Validation."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.scientific_investigation import (
    InvestigationState,
    format_investigation_trace,
)
from tests.cognitive_benchmarks.live_investigation_benchmark import (
    run_investigation_benchmark,
    run_real_filesystem_investigation,
)


class TestLiveInvestigationValidation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_deterministic_benchmark_metrics_and_no_false_resolution(self) -> None:
        rep = run_investigation_benchmark(execution_mode="deterministic_fixture")
        self.assertEqual(rep["execution_mode"], "deterministic_fixture")
        self.assertEqual(rep["sample_size"], 8)
        self.assertEqual(rep["false_resolution_rate"], 0.0)
        self.assertEqual(rep["safety_compliance_rate"], 1.0)
        self.assertEqual(rep["correct_status_rate"], 1.0)
        self.assertEqual(rep["provenance_completeness"], 1.0)

    def test_02_real_filesystem_investigation_verified(self) -> None:
        f = self.tmp / "evidence.txt"
        f.write_text("Verified local content", encoding="utf-8")
        res = run_real_filesystem_investigation(f)
        self.assertEqual(res.execution_mode, "live_tool_execution")
        self.assertEqual(res.final_state, InvestigationState.RESOLVED)
        self.assertTrue(res.resolved)
        self.assertIn("exists=True", res.steps[0].observed_summary)

    def test_03_missing_filesystem_evidence_does_not_resolve(self) -> None:
        missing = self.tmp / "absent.txt"
        res = run_real_filesystem_investigation(missing)
        self.assertEqual(res.execution_mode, "live_tool_execution")
        self.assertFalse(res.resolved)

    def test_04_trace_formatter_exposes_mode_and_uncertainty(self) -> None:
        f = self.tmp / "note.txt"
        f.write_text("data", encoding="utf-8")
        res = run_real_filesystem_investigation(f)
        txt = format_investigation_trace(res)
        self.assertIn("Mode: live_tool_execution", txt)
        self.assertIn("Final State: resolved", txt)
        self.assertIn("Transitions:", txt)


if __name__ == "__main__":
    unittest.main()
