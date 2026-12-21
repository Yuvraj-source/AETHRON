"""Focused deterministic tests for Phase 9.3 Universal Windows Execution Integration."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.automation.windows_apps import (
    launch_windows_app,
    open_url_in_default_browser,
    parse_open_intent_steps,
    resolve_website_alias,
    resolve_windows_application,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.testing.live_testing import (
    MODE_ADAPTIVE_INVESTIGATION,
    STATUS_BLOCKED,
    LiveTestingSessionManager,
)


class TestPhase93WindowsExecution(unittest.TestCase):
    def test_01_resolve_known_apps_and_block_shells(self) -> None:
        self.assertTrue(resolve_windows_application("Calculator").found)
        self.assertTrue(resolve_windows_application("Notepad").found)
        self.assertTrue(resolve_windows_application("AETHRON").found)
        self.assertEqual(resolve_windows_application("powershell").kind, "blocked")
        self.assertEqual(resolve_windows_application("cmd").kind, "blocked")
        self.assertFalse(resolve_windows_application("nonexistent_app_xyz_93").found)

    def test_02_mocked_launch_and_missing_app(self) -> None:
        launched = []
        r_blk = launch_windows_app("Calculator", approved=False)
        self.assertEqual(r_blk.status, "approval_required")

        r_ok = launch_windows_app(
            "Calculator",
            approved=True,
            launcher=lambda cmd: launched.append(cmd),
            process_checker=lambda names: (True, ["CalculatorApp.exe"]),
        )
        self.assertEqual(r_ok.status, "process_started")
        self.assertTrue(r_ok.verified)
        self.assertTrue(launched)

        r_miss = launch_windows_app("nonexistent_app_xyz_93", approved=True)
        self.assertEqual(r_miss.status, "app_not_found")
        self.assertFalse(r_miss.verified)

    def test_03_website_aliases_and_browser_honest_unverified(self) -> None:
        self.assertEqual(resolve_website_alias("ChatGPT"), "https://chatgpt.com")
        self.assertEqual(resolve_website_alias("Wikipedia"), "https://www.wikipedia.org")
        r = open_url_in_default_browser("https://chatgpt.com", approved=True, opener=lambda u: True)
        self.assertEqual(r.status, "launched_unverified")
        self.assertFalse(r.verified)
        r_bad = open_url_in_default_browser("file:///C:/secret.txt", approved=True, opener=lambda u: True)
        self.assertEqual(r_bad.status, "invalid_parameters")

    def test_04_multistep_open_parsing(self) -> None:
        steps = parse_open_intent_steps("Open Calculator and then open Wikipedia in my browser.")
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0]["action_kind"], "launch_app")
        self.assertEqual(steps[0]["target"].lower(), "calculator")
        self.assertEqual(steps[1]["action_kind"], "open_browser")
        self.assertEqual(steps[1]["target"], "https://www.wikipedia.org")

    def test_05_open_calculator_in_adaptive_mode_no_budget_exhausted(self) -> None:
        mock_orch = MagicMock()
        mock_orch.provider.name = "ollama"
        mock_orch.provider.model = "llama3.2:3b"
        with tempfile.TemporaryDirectory() as tmp:
            mgr = LiveTestingSessionManager(mock_orch, records_path=Path(tmp) / "r.json")
            rec = mgr.execute_task("Open Calculator.", mode=MODE_ADAPTIVE_INVESTIGATION)
            # Must NOT return budget_exhausted / no_evidence_returned!
            self.assertEqual(rec.final_status, STATUS_BLOCKED)
            self.assertEqual(rec.verification_status, "approval_required")
            self.assertTrue(rec.approval_id)

    def test_06_orchestrator_exposes_windows_execution(self) -> None:
        orch = AethronOrchestrator()
        res = orch.execute_windows_action("open_browser", "https://www.wikipedia.org", approved=True, opener=lambda u: True)
        self.assertEqual(res.status, "launched_unverified")
        self.assertFalse(res.verified)
        self.assertTrue(any(t.get("kind") == "windows_execution" for t in orch.get_cognitive_trace()))


if __name__ == "__main__":
    unittest.main()
