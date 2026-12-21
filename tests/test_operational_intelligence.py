"""Deterministic tests for Phase 5.9 + 6.0 Real-World Reliability & Operational Intelligence."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.cognitive_loop import CognitiveCycleRecord
from core.intelligence.experience import ExperienceStore
from core.intelligence.operational import (
    CAP_API_RESTRICTED,
    CAP_AVAILABLE_TESTED,
    CAP_MISSING_OPTIONAL,
    CAP_REQUIRES_APPROVAL,
    CAP_SIMULATED_ONLY,
    FAIL_ENV_DEPENDENCY,
    FAIL_PERMISSION_DENIED,
    FAIL_SAFETY_RESTRICTION,
    FAIL_TIMEOUT,
    FAIL_TOOL_UNAVAILABLE,
    FAIL_VERIFICATION,
    OperationalSelfAssessment,
    ReliableTaskRunner,
    TaskStepSpec,
    VER_INDEPENDENTLY_VERIFIED,
    VER_MEETS_REQUIREMENTS,
    VER_TOOL_REPORTED,
    VER_UNVERIFIED,
    diagnose_failure_category,
    probe_operational_capabilities,
    verify_with_evidence,
)
from core.intelligence.orchestrator import AethronOrchestrator


class TestOperationalIntelligence(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_failure_diagnosis_categories_and_recoverability(self) -> None:
        self.assertFalse(diagnose_failure_category("blocked by safety policy", safety_blocked=True).recoverable)
        self.assertEqual(diagnose_failure_category("blocked by safety policy", safety_blocked=True).category, FAIL_SAFETY_RESTRICTION)
        self.assertFalse(diagnose_failure_category("approval required", permission_denied=True).recoverable)
        self.assertEqual(diagnose_failure_category("approval required", permission_denied=True).category, FAIL_PERMISSION_DENIED)
        self.assertFalse(diagnose_failure_category("No module named playwright").recoverable)
        self.assertEqual(diagnose_failure_category("No module named playwright").category, FAIL_ENV_DEPENDENCY)
        self.assertTrue(diagnose_failure_category("request timeout").recoverable)
        self.assertEqual(diagnose_failure_category("request timeout").category, FAIL_TIMEOUT)
        self.assertEqual(diagnose_failure_category("tool unavailable").category, FAIL_TOOL_UNAVAILABLE)
        self.assertEqual(diagnose_failure_category("verification failed").category, FAIL_VERIFICATION)

    def test_02_evidence_verification_hierarchy_and_real_file(self) -> None:
        self.assertEqual(verify_with_evidence(attempted=False).level, VER_UNVERIFIED)
        tool_only = verify_with_evidence(attempted=True, tool_reported_success=True)
        self.assertEqual(tool_only.level, VER_TOOL_REPORTED)
        self.assertFalse(tool_only.verified)

        meets_no_indep = verify_with_evidence(
            attempted=True, tool_reported_success=True,
            output="report ready", expected_substrings=["report"],
        )
        self.assertEqual(meets_no_indep.level, VER_MEETS_REQUIREMENTS)
        self.assertFalse(meets_no_indep.verified)

        # Real filesystem write + independent verification!
        out_file = self.tmp / "summary.txt"
        out_file.write_text("AETHRON verified report content", encoding="utf-8")
        indep = verify_with_evidence(
            attempted=True,
            tool_reported_success=True,
            expected_path=out_file,
            expected_substrings=["verified report"],
        )
        self.assertEqual(indep.level, VER_INDEPENDENTLY_VERIFIED)
        self.assertTrue(indep.verified)
        self.assertTrue(indep.independently_verified)

    def test_03_reliable_runner_preserves_progress_and_skips_completed(self) -> None:
        calls = {"s1": 0, "s2": 0}
        target = self.tmp / "step1.txt"

        def s1(ctx):
            calls["s1"] += 1
            target.write_text("step1_ok", encoding="utf-8")
            return {"status": "completed", "output": "done"}

        def s2_fail(ctx):
            calls["s2"] += 1
            return {"status": "failed", "error": "timeout"}

        runner = ReliableTaskRunner()
        prog = runner.run(
            "Two-step file task",
            [
                TaskStepSpec("s1", "Write file", s1, expected_path=target, expected_substrings=["step1_ok"]),
                TaskStepSpec("s2", "Second step", s2_fail, max_retries=0),
            ],
        )
        self.assertEqual(prog.final_outcome, "partially_completed")
        self.assertIn("s1", prog.completed_actions)
        self.assertFalse(prog.verified)
        self.assertEqual(calls["s1"], 1)

        # Resume with s2 fixed -> s1 MUST be skipped (no duplicate execution!).
        prog2 = runner.run(
            "Two-step file task",
            [
                TaskStepSpec("s1", "Write file", s1, expected_path=target, expected_substrings=["step1_ok"]),
                TaskStepSpec(
                    "s2", "Second step",
                    lambda ctx: {"status": "completed", "output": "s2_ok"},
                    expected_substrings=["s2_ok"],
                    independent_check=lambda: True,
                ),
            ],
            progress=prog,
        )
        self.assertEqual(calls["s1"], 1)
        self.assertIn("s1", prog2.skipped_actions)
        self.assertEqual(prog2.final_outcome, "completed_verified")
        self.assertTrue(prog2.verified)

    def test_04_reliable_runner_fallback_recovers(self) -> None:
        runner = ReliableTaskRunner()
        prog = runner.run(
            "Fallback test",
            [
                TaskStepSpec(
                    "fetch",
                    "Fetch data",
                    lambda ctx: {"status": "failed", "error": "tool unavailable"},
                    fallback_fn=lambda ctx: {"status": "completed", "output": "cached_data"},
                    expected_substrings=["cached_data"],
                    independent_check=lambda: True,
                    max_retries=0,
                )
            ],
        )
        self.assertEqual(prog.final_outcome, "completed_verified")
        self.assertTrue(prog.verified)
        self.assertGreaterEqual(prog.recovery_attempts, 1)

    def test_05_reliable_runner_stops_on_approval_required(self) -> None:
        runner = ReliableTaskRunner()
        prog = runner.run(
            "Sensitive file move",
            [
                TaskStepSpec(
                    "move", "Move file",
                    lambda ctx: {"status": "completed"},
                    requires_approval=True, approved=False,
                )
            ],
        )
        self.assertEqual(prog.final_outcome, "approval_required")
        self.assertTrue(prog.approval_required)
        self.assertFalse(prog.approval_obtained)
        self.assertFalse(prog.verified)

    def test_06_capability_probe_is_honest(self) -> None:
        caps = probe_operational_capabilities(ollama_reachable=True, installed_models=["llama3.2:3b", "moondream:latest"])
        cmap = {c.name: c.status for c in caps}
        self.assertEqual(cmap["core_orchestrator"], CAP_AVAILABLE_TESTED)
        self.assertEqual(cmap["shadow_world"], CAP_SIMULATED_ONLY)
        self.assertEqual(cmap["file_and_report_ops"], CAP_REQUIRES_APPROVAL)
        self.assertEqual(cmap["openai_cloud_api"], CAP_API_RESTRICTED)
        self.assertEqual(cmap["ollama_local_text"], CAP_AVAILABLE_TESTED)
        self.assertEqual(cmap["ollama_local_vision"], CAP_AVAILABLE_TESTED)

    def test_07_operational_self_assessment_and_report(self) -> None:
        es = ExperienceStore(self.tmp / "exp.db")
        es.record_from_cycle(
            CognitiveCycleRecord(
                cycle_id="c1", goal_id="g1", original_goal="Check battery report",
                selected_strategy="direct_execute", final_outcome="failed",
                verified=False, verification_status="failed",
            ),
            goal_type="research",
        )
        orch = AethronOrchestrator()
        osa = orch.get_operational_assessment(
            experience_store=es,
            recent_cycles=[
                CognitiveCycleRecord(cycle_id="c1", goal_id="g1", original_goal="A", final_outcome="completed_verified", verified=True),
                CognitiveCycleRecord(cycle_id="c2", goal_id="g2", original_goal="B", final_outcome="completed_unverified", verified=False),
            ],
            ollama_reachable=True,
            installed_models=["llama3.2:3b"],
        )
        self.assertIn("core_orchestrator", osa.tested_capabilities())
        self.assertIn("file_and_report_ops", osa.supervision_required())
        self.assertTrue(osa.blockers_for_task("Use OpenAI to summarize"))
        self.assertEqual(len(osa.relevant_failures("Check battery report")), 1)
        rep = osa.generate_report()
        self.assertEqual(rep["recent_cycles"], 2)
        self.assertEqual(rep["verified_count"], 1)
        self.assertEqual(rep["unverified_count"], 1)
        txt = osa.format_report()
        self.assertIn("AETHRON Operational Self-Assessment", txt)
        es = None


if __name__ == "__main__":
    unittest.main()
