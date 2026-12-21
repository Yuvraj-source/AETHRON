"""Focused regression tests for Phase 9.1.2 Execution Path & Explicit Approval Repair."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.testing.live_testing import (
    MODE_ADAPTIVE_INVESTIGATION,
    MODE_COGNITIVE_LOOP,
    STATUS_BLOCKED,
    STATUS_COMPLETED_UNVERIFIED,
    STATUS_COMPLETED_VERIFIED,
    LiveTestingSessionManager,
)
from core.testing.safe_task_tools import (
    execute_parsed_local_action,
    parse_local_task,
)


class TestPhase912ExecutionAndApproval(unittest.TestCase):
    def setUp(self) -> None:
        self.mock_orch = MagicMock()
        self.mock_orch.provider.name = "ollama"
        self.mock_orch.provider.model = "llama3.2:3b"

    def test_01_list_dir_temp_folder_requires_approval_then_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "alpha.txt").write_text("a", encoding="utf-8")
            (d / "beta.pdf").write_text("b", encoding="utf-8")

            mgr = LiveTestingSessionManager(self.mock_orch, records_path=d / "recs.json")
            # Exact Failure B shape: adaptive_investigation must NOT hit budget_exhausted!
            rec = mgr.execute_task(
                f"List the files in {d} and return their filenames only. Do not modify anything.",
                mode=MODE_ADAPTIVE_INVESTIGATION,
            )
            self.assertEqual(rec.final_status, STATUS_BLOCKED)
            self.assertEqual(rec.verification_status, "approval_required")
            self.assertTrue(rec.approval_id)

            res = mgr.approve_and_resume(rec.approval_id)
            self.assertEqual(res.final_status, STATUS_COMPLETED_VERIFIED)
            self.assertIn("alpha.txt", res.output_text)
            self.assertIn("beta.pdf", res.output_text)
            self.assertIn("filesystem", res.tools_invoked)

            # Single-use: reusing the same approval_id MUST fail cleanly.
            reuse = mgr.approve_and_resume(rec.approval_id)
            self.assertEqual(reuse.final_status, STATUS_BLOCKED)
            self.assertEqual(reuse.verification_status, "approval_required")

    def test_02_find_pdf_files_with_full_paths_and_denial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            pdf = d / "sample_doc.pdf"
            pdf.write_text("%PDF", encoding="utf-8")
            (d / "notes.txt").write_text("ignore", encoding="utf-8")

            mgr = LiveTestingSessionManager(self.mock_orch, records_path=d / "recs.json")
            # Exact Failure A shape: cognitive_loop returns actionable approval_id.
            rec = mgr.execute_task(
                f"Find all PDF files inside {d} and report their filenames and full paths. Do not move or delete anything.",
                mode=MODE_COGNITIVE_LOOP,
            )
            self.assertEqual(rec.verification_status, "approval_required")
            res = mgr.approve_and_resume(rec.approval_id)
            self.assertEqual(res.final_status, STATUS_COMPLETED_VERIFIED)
            self.assertIn("sample_doc.pdf", res.output_text)
            self.assertIn(str(pdf.resolve()), res.output_text)
            self.assertNotIn("notes.txt", res.output_text)

            # Denial prevents execution and every new task prompts again!
            rec2 = mgr.execute_task(f"List files in {d}", mode=MODE_COGNITIVE_LOOP)
            self.assertEqual(rec2.verification_status, "approval_required")
            denied = mgr.deny_pending_approval(rec2.approval_id)
            self.assertEqual(denied.final_status, STATUS_BLOCKED)
            self.assertEqual(denied.verification_status, "denied_by_user")

    def test_03_missing_folder_reported_honestly(self) -> None:
        act = parse_local_task(r"List the files in C:\AETHRON_NONEXISTENT_XYZ_912")
        out = execute_parsed_local_action(act, approved=True)
        self.assertEqual(out["status"], "failed")
        self.assertFalse(out["verified"])
        self.assertIn("not found", out["error"].lower())

    def test_04_unapproved_direct_call_blocked(self) -> None:
        act = parse_local_task(r"List the files in C:\AETHRON")
        out = execute_parsed_local_action(act, approved=False)
        self.assertEqual(out["status"], "approval_required")
        self.assertFalse(out["verified"])

    def test_05_browser_launch_requires_approval_and_stays_unverified(self) -> None:
        act = parse_local_task("Open my default web browser and navigate to https://www.wikipedia.org")
        self.assertEqual(act.kind, "open_browser")
        self.assertTrue(act.requires_approval)

        blocked = execute_parsed_local_action(act, approved=False, browser_opener=lambda u: True)
        self.assertEqual(blocked["status"], "approval_required")

        opened = execute_parsed_local_action(act, approved=True, browser_opener=lambda u: True)
        self.assertEqual(opened["status"], STATUS_COMPLETED_UNVERIFIED)
        self.assertFalse(opened["verified"])
        self.assertIn("NOT independently verified", opened["output"])


if __name__ == "__main__":
    unittest.main()
