"""Focused regression tests for Phase 9.2 Live Cognitive Execution Repair."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.testing.live_testing import (
    MODE_COGNITIVE_LOOP,
    STATUS_BLOCKED,
    STATUS_COMPLETED_VERIFIED,
    LiveTestingSessionManager,
)
from core.testing.safe_task_tools import (
    execute_parsed_local_action,
    parse_local_task,
    verify_docx_container,
)


class TestPhase92LiveCognitiveExecution(unittest.TestCase):
    def setUp(self) -> None:
        self.mock_orch = MagicMock()
        self.mock_orch.provider.name = "ollama"
        self.mock_orch.provider.model = "llama3.2:3b"

    def test_01_no_executor_is_blocked_execution_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = LiveTestingSessionManager(self.mock_orch, records_path=Path(tmp) / "r.json")
            rec = mgr.execute_task("Summarize my project priorities", mode=MODE_COGNITIVE_LOOP)
            # Must NEVER report completed_unverified when no executor ran!
            self.assertEqual(rec.final_status, STATUS_BLOCKED)
            self.assertEqual(rec.verification_status, "execution_unavailable")

    def test_02_parse_desktop_folder_and_blank_docx(self) -> None:
        act = parse_local_task("Go to desktop and create a folder named 2027 and add a new blank Word file.")
        self.assertEqual(act.kind, "create_folder_and_docx")
        self.assertEqual(act.folder_name, "2027")
        self.assertEqual(act.filename, "AETHRON_Blank.docx")
        self.assertTrue(act.requires_approval)

    def test_03_approve_creates_verified_folder_and_docx_and_protects_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            mgr = LiveTestingSessionManager(self.mock_orch, records_path=base / "r.json")
            prompt = f"Go to {base} and create a folder named 2027 and add a new blank Word file."
            pending = mgr.execute_task(prompt, mode=MODE_COGNITIVE_LOOP)
            self.assertEqual(pending.final_status, STATUS_BLOCKED)
            self.assertEqual(pending.verification_status, "approval_required")
            self.assertTrue(pending.approval_id)

            done = mgr.approve_and_resume(pending.approval_id)
            self.assertEqual(done.final_status, STATUS_COMPLETED_VERIFIED)
            self.assertEqual(done.verification_status, "independently_verified")
            doc_path = base / "2027" / "AETHRON_Blank.docx"
            self.assertTrue((base / "2027").is_dir())
            self.assertTrue(verify_docx_container(doc_path))

            # Second attempt MUST ask approval again and refuse to overwrite existing DOCX.
            p2 = mgr.execute_task(prompt, mode=MODE_COGNITIVE_LOOP)
            self.assertEqual(p2.verification_status, "approval_required")
            res2 = mgr.approve_and_resume(p2.approval_id)
            self.assertEqual(res2.final_status, STATUS_BLOCKED)
            self.assertEqual(res2.verification_status, "overwrite_blocked")

    def test_04_deny_prevents_creation_and_missing_base_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            mgr = LiveTestingSessionManager(self.mock_orch, records_path=base / "r.json")
            p = mgr.execute_task(f"Go to {base} and create a folder named 2028 and add a new blank Word file.", mode=MODE_COGNITIVE_LOOP)
            denied = mgr.deny_pending_approval(p.approval_id)
            self.assertEqual(denied.verification_status, "denied_by_user")
            self.assertFalse((base / "2028").exists())

            missing = execute_parsed_local_action(
                parse_local_task(r"Go to C:\AETHRON_MISSING_92_DIR and create a folder named 2027 and add a new blank Word file."),
                approved=True,
            )
            self.assertEqual(missing["status"], "failed")
            self.assertFalse(missing["verified"])

    def test_05_corrupt_docx_fails_container_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.docx"
            bad.write_bytes(b"not a valid zip or docx")
            self.assertFalse(verify_docx_container(bad))


if __name__ == "__main__":
    unittest.main()
