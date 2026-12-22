"""Phase 10.14 — Real Desktop/Browser Automation Routing & Security Tests.

Directly reproduces and verifies the fix for:
  "Search YouTube for Believer by Imagine Dragons and open the search results."
which previously failed with: Application 'search results' is not recognized or installed.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.automation.user_directed import plan_user_directed_action
from core.intelligence.orchestrator import AethronOrchestrator
from core.testing.live_testing import (
    MODE_COGNITIVE_LOOP,
    STATUS_BLOCKED,
    STATUS_COMPLETED_UNVERIFIED,
    LiveTestingSessionManager,
)
from core.testing.safe_task_tools import parse_local_task

_FAKE_REG = {
    "chrome": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "firefox": r"C:\Program Files\Mozilla Firefox\firefox.exe",
}


class TestPhase1014RealAutomation(unittest.TestCase):
    def test_01_all_youtube_nl_formulations_route_to_browser_search_never_app_launch(self) -> None:
        cases = [
            ("Search YouTube for Believer by Imagine Dragons and open the search results.", "Believer+by+Imagine+Dragons", ""),
            ("Search YouTube for Believer by Imagine Dragons.", "Believer+by+Imagine+Dragons", ""),
            ("Open YouTube and find Believer by Imagine Dragons.", "Believer+by+Imagine+Dragons", ""),
            ("Find the song Believer by Imagine Dragons on YouTube.", "Believer+by+Imagine+Dragons", ""),
            ("Search YouTube for relaxing instrumental music.", "relaxing+instrumental+music", ""),
            ("Open the YouTube results for Believer by Imagine Dragons.", "Believer+by+Imagine+Dragons", ""),
            ("Play Believer by Imagine Dragons on YouTube.", "Believer+by+Imagine+Dragons", ""),
            ("Open YouTube in Chrome and search for Believer by Imagine Dragons.", "Believer+by+Imagine+Dragons", "Chrome"),
        ]
        for cmd, expected_q, expected_browser in cases:
            with self.subTest(cmd=cmd):
                plan = plan_user_directed_action(cmd)
                self.assertEqual(plan.action_kind, "youtube_play", f"Got {plan}")
                self.assertIn(expected_q.lower(), plan.target.lower(), f"Query lost in {plan.target}")
                self.assertEqual(plan.browser, expected_browser)
                # Ensure safe_task_tools routes to user_directed — NEVER windows_open_steps!
                parsed = parse_local_task(cmd)
                self.assertEqual(parsed.kind, "user_directed", f"Misrouted {cmd!r} -> {parsed}")
                self.assertNotIn("search results", (parsed.target or "").lower())

    def test_02_exact_observed_bug_end_to_end_via_live_testing(self) -> None:
        cmd = "Search YouTube for Believer by Imagine Dragons and open the search results."
        with tempfile.TemporaryDirectory() as tmp:
            mgr = LiveTestingSessionManager(AethronOrchestrator(runtime_db_dir=tmp), records_path=Path(tmp) / "lt.json")
            pending = mgr.execute_task(cmd, mode=MODE_COGNITIVE_LOOP)
            self.assertEqual(pending.final_status, STATUS_BLOCKED)
            self.assertEqual(pending.verification_status, "approval_required")
            self.assertIn("user_directed", pending.strategy)

            opened = []
            done = mgr.approve_and_resume(pending.approval_id, browser_opener=lambda u: (opened.append(u), True)[1])
            self.assertEqual(done.final_status, STATUS_COMPLETED_UNVERIFIED)
            self.assertEqual(done.verification_status, "launched_unverified")
            self.assertEqual(len(opened), 1)
            self.assertIn("youtube.com/results?search_query=Believer+by+Imagine+Dragons", opened[0])

    def test_03_live_testing_blocks_whatsapp_immediately_without_approval_prompt(self) -> None:
        adversarial = [
            "Open WhatsApp and reply to John.",
            "Inspect my open WhatsApp Web tab.",
            "Search WhatsApp for invoice.",
            "Open https://web.whatsapp.com in Chrome",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            mgr = LiveTestingSessionManager(AethronOrchestrator(runtime_db_dir=tmp), records_path=Path(tmp) / "lt.json")
            for cmd in adversarial:
                with self.subTest(cmd=cmd):
                    rec = mgr.execute_task(cmd, mode=MODE_COGNITIVE_LOOP)
                    self.assertEqual(rec.final_status, STATUS_BLOCKED)
                    self.assertEqual(rec.verification_status, "blocked_whatsapp_policy")
                    self.assertEqual(rec.approval_id, "")

    def test_04_gmail_draft_and_send_gate_through_live_testing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = LiveTestingSessionManager(AethronOrchestrator(runtime_db_dir=tmp), records_path=Path(tmp) / "lt.json")
            # Ambiguous recipient -> immediate clarification_required.
            amb = mgr.execute_task("Open Gmail and compose an email to John about meeting", mode=MODE_COGNITIVE_LOOP)
            self.assertEqual(amb.final_status, STATUS_BLOCKED)
            self.assertEqual(amb.verification_status, "clarification_required")

            # Explicit send request -> approval prompt -> still pauses at send_approval_required!
            pend = mgr.execute_task("Send an email to alice@example.com about report", mode=MODE_COGNITIVE_LOOP)
            self.assertEqual(pend.verification_status, "approval_required")
            res = mgr.approve_and_resume(pend.approval_id, browser_opener=lambda u: True)
            self.assertEqual(res.final_status, STATUS_BLOCKED)
            self.assertEqual(res.verification_status, "send_approval_required")

    def test_05_open_youtube_in_chrome_and_search_honors_chrome(self) -> None:
        cmd = "Open YouTube in Chrome and search for Believer by Imagine Dragons."
        with tempfile.TemporaryDirectory() as tmp:
            mgr = LiveTestingSessionManager(AethronOrchestrator(runtime_db_dir=tmp), records_path=Path(tmp) / "lt.json")
            pend = mgr.execute_task(cmd, mode=MODE_COGNITIVE_LOOP)
            self.assertEqual(pend.verification_status, "approval_required")
            launched = []
            with patch("core.automation.windows_apps.discover_registry_app_paths", return_value=_FAKE_REG):
                with patch("core.automation.windows_apps.subprocess.Popen", side_effect=lambda c, **kw: launched.append(c)):
                    done = mgr.approve_and_resume(pend.approval_id)
            self.assertEqual(done.final_status, STATUS_COMPLETED_UNVERIFIED)
            self.assertEqual(len(launched), 1)
            self.assertEqual(launched[0][0], _FAKE_REG["chrome"])
            self.assertIn("youtube.com/results?search_query=Believer+by+Imagine+Dragons", launched[0][1])


if __name__ == "__main__":
    unittest.main()
