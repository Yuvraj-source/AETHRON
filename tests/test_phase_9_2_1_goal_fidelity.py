"""Regression tests for Phase 9.2.1 Goal Fidelity & Execution Integrity."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.testing.goal_contract import (
    ExecutionContract,
    validate_contract_before_execution,
    verify_postconditions,
)
from core.testing.live_testing import (
    MODE_COGNITIVE_LOOP,
    STATUS_BLOCKED,
    STATUS_COMPLETED_VERIFIED,
    LiveTestingSessionManager,
)
from core.testing.safe_task_tools import (
    create_valid_blank_docx,
    parse_local_task,
    verify_docx_container,
)


class TestPhase921GoalFidelity(unittest.TestCase):
    def setUp(self) -> None:
        self.mock_orch = MagicMock()
        self.mock_orch.provider.name = "ollama"
        self.mock_orch.provider.model = "llama3.2:3b"

    def test_01_original_bug_regression_preserves_2027_and_2025_docx(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            mgr = LiveTestingSessionManager(self.mock_orch, records_path=base / "r.json")
            # Exact reported phrasing shape (redirected to isolated temp Desktop).
            prompt = f"go to {base} create a folder name it as 2027 and inside that create a word file name it as 2025"
            pending = mgr.execute_task(prompt, mode=MODE_COGNITIVE_LOOP)
            self.assertEqual(pending.final_status, STATUS_BLOCKED)
            self.assertEqual(pending.verification_status, "approval_required")

            done = mgr.approve_and_resume(pending.approval_id)
            self.assertEqual(done.final_status, STATUS_COMPLETED_VERIFIED)
            self.assertTrue((base / "2027").is_dir())
            self.assertTrue(verify_docx_container(base / "2027" / "2025.docx"))
            self.assertFalse((base / "NewFolder").exists())
            self.assertFalse((base / "2027" / "AETHRON_Blank.docx").exists())

    def test_02_multiple_natural_language_formulations_match(self) -> None:
        variants = (
            "Go to desktop and create a folder named 2027 and add a word file called 2025.",
            "go to desktop create a folder name it as 2027 and inside that create a word file name it as 2025",
            "On desktop create a folder with name 2027 and inside create a docx file name it 2025.docx",
        )
        for v in variants:
            act = parse_local_task(v)
            self.assertEqual(act.folder_name, "2027", msg=v)
            self.assertEqual(act.filename, "2025.docx", msg=v)
            self.assertEqual(act.contract.explicit_parameters["folder_name"], "2027")
            self.assertEqual(act.contract.explicit_parameters["filename"], "2025.docx")
            self.assertEqual(act.contract.defaults_used, {})

    def test_03_defaults_used_only_when_user_omits_name(self) -> None:
        act = parse_local_task("Go to desktop and create a folder named 2027 and add a new blank Word file.")
        self.assertEqual(act.folder_name, "2027")
        self.assertEqual(act.filename, "AETHRON_Blank.docx")
        self.assertEqual(act.contract.defaults_used.get("filename"), "AETHRON_Blank.docx")
        self.assertNotIn("folder_name", act.contract.defaults_used)

    def test_04_missing_parameter_after_naming_cue_triggers_clarification(self) -> None:
        act = parse_local_task("Go to desktop and create a folder name it as and add a blank word file")
        self.assertEqual(act.kind, "clarification_required")
        self.assertIn("folder_name", act.contract.missing_parameters)
        self.assertIsNotNone(validate_contract_before_execution(act.contract))

    def test_05_parameter_override_blocked_by_contract_validation(self) -> None:
        c = ExecutionContract(
            original_goal="create folder 2027 with 2025.docx",
            action_kind="create_folder_and_docx",
            explicit_parameters={"folder_name": "2027", "filename": "2025.docx"},
            actual_arguments={"folder_name": "NewFolder", "filename": "AETHRON_Blank.docx"},
        )
        err = validate_contract_before_execution(c)
        self.assertIsNotNone(err)
        self.assertIn("Parameter integrity violation", err or "")

    def test_06_wrong_artifact_path_fails_goal_postconditions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # Simulate the exact Phase 9.2 bug: executor created NewFolder/AETHRON_Blank.docx
            (base / "NewFolder").mkdir()
            create_valid_blank_docx(base / "NewFolder" / "AETHRON_Blank.docx")
            # Contract demands 2027/2025.docx.
            c = ExecutionContract(
                original_goal="create folder 2027 and word file 2025",
                action_kind="create_folder_and_docx",
                expected_postconditions=[
                    {"type": "dir_exists", "path": str(base / "2027")},
                    {"type": "docx_valid", "path": str(base / "2027" / "2025.docx")},
                ],
            )
            ok, mismatches = verify_postconditions(c, docx_validator=verify_docx_container)
            self.assertFalse(ok)
            self.assertEqual(len(mismatches), 2)


if __name__ == "__main__":
    unittest.main()
