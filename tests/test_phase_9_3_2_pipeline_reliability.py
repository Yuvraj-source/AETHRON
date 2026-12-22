"""Integration regression tests for Phase 9.3.2 Execution Pipeline Reliability."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.automation.windows_apps import (
    normalize_app_name,
    open_url_in_default_browser,
    parse_open_intent_steps,
    resolve_windows_application,
)
from core.testing.live_testing import (
    MODE_ADAPTIVE_INVESTIGATION,
    MODE_COGNITIVE_LOOP,
    STATUS_BLOCKED,
    LiveTestingSessionManager,
)


class TestPhase932PipelineReliability(unittest.TestCase):
    def test_01_descriptive_suffixes_normalized_before_resolution(self) -> None:
        self.assertEqual(normalize_app_name("chrome browser"), "chrome")
        self.assertEqual(normalize_app_name("the calculator app"), "calculator")
        self.assertEqual(normalize_app_name("my notepad editor"), "notepad")
        self.assertTrue(resolve_windows_application("chrome browser").found)
        self.assertTrue(resolve_windows_application("Google Chrome").found)

    def test_02_open_chrome_browser_full_pipeline_no_not_found(self) -> None:
        mock_orch = MagicMock()
        mock_orch.provider.name = "ollama"
        mock_orch.provider.model = "llama3.2:3b"
        with tempfile.TemporaryDirectory() as tmp:
            mgr = LiveTestingSessionManager(mock_orch, records_path=Path(tmp) / "r.json")
            for mode in (MODE_COGNITIVE_LOOP, MODE_ADAPTIVE_INVESTIGATION):
                rec = mgr.execute_task("open chrome browser", mode=mode)
                self.assertEqual(rec.final_status, STATUS_BLOCKED)
                self.assertEqual(rec.verification_status, "approval_required")
                self.assertIn("chrome", rec.approval_scope.lower())
                self.assertNotIn("chrome browser", rec.approval_scope.lower())

    def test_03_explicit_browser_choice_preserved_for_url(self) -> None:
        steps = parse_open_intent_steps("Open ChatGPT in Chrome.")
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["action_kind"], "open_browser")
        self.assertEqual(steps[0]["target"], "https://chatgpt.com")
        self.assertEqual(steps[0]["browser"].lower(), "chrome")

        launched = []
        res = open_url_in_default_browser(
            "https://chatgpt.com",
            approved=True,
            browser="Chrome",
            launcher=lambda cmd: launched.append(cmd),
        )
        self.assertEqual(res.status, "launched_unverified")
        self.assertFalse(res.verified)
        self.assertEqual(len(launched), 1)
        self.assertIn("chrome.exe", launched[0][0].lower())
        self.assertEqual(launched[0][1], "https://chatgpt.com")

    def test_04_missing_explicit_browser_does_not_silently_substitute(self) -> None:
        res = open_url_in_default_browser(
            "https://www.wikipedia.org",
            approved=True,
            browser="nonexistent_browser_932",
        )
        self.assertEqual(res.status, "app_not_found")
        self.assertFalse(res.verified)

    def test_05_multistep_preserves_order_and_targets(self) -> None:
        steps = parse_open_intent_steps("Open Calculator and then open Wikipedia in my browser.")
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0]["action_kind"], "launch_app")
        self.assertEqual(steps[0]["target"].lower(), "calculator")
        self.assertEqual(steps[1]["action_kind"], "open_browser")
        self.assertEqual(steps[1]["target"], "https://www.wikipedia.org")


if __name__ == "__main__":
    unittest.main()
