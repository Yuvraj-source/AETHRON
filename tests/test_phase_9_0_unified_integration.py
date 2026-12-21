"""Focused regression tests for Phase 9.0 Unified Intelligence Integration."""

from __future__ import annotations

import unittest

from core.intelligence.orchestrator import AethronOrchestrator
from tests.cognitive_benchmarks.phase_9_0_unified_benchmark import run_phase_9_0_benchmark


class TestPhase90UnifiedIntegration(unittest.TestCase):
    def test_01_orchestrator_exposes_jr_and_unified_perception(self) -> None:
        orch = AethronOrchestrator()
        res = orch.collaborate_with_jr(
            "Research and verify citation",
            lambda i, o: {"output": "verified ok", "evidence": ["doc"], "verified": True},
        )
        self.assertTrue(res.verified)
        vis = orch.perceive_unified(None, "Describe what you see.", frame_bytes=None)
        self.assertEqual(vis.status, "blocked_missing_visual_evidence")
        self.assertFalse(vis.verified)
        kinds = {t.get("kind") for t in orch.get_cognitive_trace()}
        self.assertIn("jr_collaboration", kinds)
        self.assertIn("unified_perception", kinds)

    def test_02_unified_benchmark_all_non_live_scenarios_pass(self) -> None:
        report = run_phase_9_0_benchmark(include_live_ollama=False)
        self.assertEqual(report["passed"], report["total"])
        self.assertEqual(report["false_verified_claims"], 0)
        self.assertIn("live_tool_execution", report["by_mode"])
        self.assertIn("integration_test", report["by_mode"])


if __name__ == "__main__":
    unittest.main()
