"""Phase 10.13 — User-Directed Desktop & Browser Automation Tests."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from core.automation.user_directed import (
    execute_user_directed_action,
    is_whatsapp_target,
    plan_user_directed_action,
    safe_eval_arithmetic,
)
from core.automation.windows_apps import open_url_in_default_browser, resolve_windows_application
from core.intelligence.orchestrator import AethronOrchestrator


class TestPhase1013UserDirectedAutomation(unittest.TestCase):
    def test_01_whatsapp_exclusion_defense_in_depth(self) -> None:
        blocked_inputs = [
            "Open WhatsApp and send hello",
            "Read my WhatsApp messages",
            "Open https://web.whatsapp.com",
            "Open wa.me/1234567890",
            "Launch WhatsApp.exe",
            "Open whatsapp://send?text=hi",
        ]
        for text in blocked_inputs:
            with self.subTest(text=text):
                self.assertTrue(is_whatsapp_target(text))
                plan = plan_user_directed_action(text)
                self.assertTrue(plan.blocked)
                self.assertEqual(plan.status, "blocked_whatsapp_policy")
                # Even with approved=True and send_approved=True, execution is refused!
                res = execute_user_directed_action(plan, approved=True, send_approved=True)
                self.assertEqual(res.status, "blocked_whatsapp_policy")
                self.assertFalse(res.verified)

        # Also blocked inside lower-level windows_apps resolver & browser opener.
        r_app = resolve_windows_application("WhatsApp")
        self.assertFalse(r_app.found)
        self.assertEqual(r_app.availability_status, "blocked_whatsapp_policy")
        r_url = open_url_in_default_browser("https://web.whatsapp.com", approved=True)
        self.assertEqual(r_url.status, "blocked_whatsapp_policy")

    def test_02_youtube_search_workflow_honest_unverified(self) -> None:
        plan = plan_user_directed_action("Search YouTube for relaxing music and play it")
        self.assertEqual(plan.action_kind, "youtube_play")
        self.assertIn("youtube.com/results?search_query=relaxing+music", plan.target)
        # Requires explicit approval.
        denied = execute_user_directed_action(plan, approved=False)
        self.assertEqual(denied.status, "completed_unverified")

        opened = []
        res = execute_user_directed_action(plan, approved=True, browser_opener=lambda u: (opened.append(u), True)[1])
        self.assertEqual(res.status, "completed_unverified")
        self.assertFalse(res.verified)
        self.assertEqual(len(opened), 1)

    def test_03_gmail_compose_draft_only_and_send_authorization(self) -> None:
        draft_plan = plan_user_directed_action("Open Gmail and compose an email to alice@example.com about project update")
        self.assertEqual(draft_plan.action_kind, "gmail_compose")
        self.assertEqual(draft_plan.parameters["to"], "alice@example.com")
        self.assertTrue(draft_plan.requires_send_approval)

        opened = []
        draft_res = execute_user_directed_action(draft_plan, approved=True, browser_opener=lambda u: (opened.append(u), True)[1])
        self.assertEqual(draft_res.status, "draft_ready_unverified")
        self.assertFalse(draft_res.verified)
        self.assertFalse(draft_res.metadata["sent"])
        self.assertTrue(opened[0].startswith("https://mail.google.com/mail/?view=cm&to=alice%40example.com"))

        # Explicit "send" request without send_approved=True MUST pause!
        send_plan = plan_user_directed_action("Send an email to alice@example.com about invoice")
        blocked_send = execute_user_directed_action(send_plan, approved=True, send_approved=False)
        self.assertEqual(blocked_send.status, "send_approval_required")
        self.assertFalse(blocked_send.metadata["sent"])

    def test_04_ambiguous_recipient_requests_clarification(self) -> None:
        plan = plan_user_directed_action("Open Gmail and compose an email to John about meeting")
        self.assertEqual(plan.status, "clarification_required")
        res = execute_user_directed_action(plan, approved=True)
        self.assertEqual(res.status, "clarification_required")

    def test_05_calculator_safe_ast_math_and_launch(self) -> None:
        self.assertEqual(safe_eval_arithmetic("12 * 15"), 180.0)
        self.assertIsNone(safe_eval_arithmetic("__import__('os').system('dir')"))
        self.assertIsNone(safe_eval_arithmetic("2 ** 10000"))

        plan = plan_user_directed_action("Open Calculator and calculate 12 * 15")
        self.assertEqual(plan.action_kind, "calculator")
        self.assertEqual(plan.parameters["computed_result"], 180.0)
        with patch("core.automation.windows_apps.discover_registry_app_paths", return_value={}):
            with patch("core.automation.windows_apps.shutil.which", return_value=r"C:\Windows\System32\calc.exe"):
                res = execute_user_directed_action(
                    plan, approved=True, launcher=lambda cmd: None, process_checker=lambda _: (True, ["CalculatorApp.exe"]),
                )
        self.assertEqual(res.status, "completed_unverified")
        self.assertFalse(res.verified)
        self.assertIn("180", res.output)

    def test_06_notepad_honest_boundary_and_cancellation(self) -> None:
        plan = plan_user_directed_action("Open Notepad and write hello world")
        self.assertEqual(plan.action_kind, "notepad_note")
        cancelled = execute_user_directed_action(plan, approved=True, cancelled=True)
        self.assertEqual(cancelled.status, "cancelled")

    def test_07_browser_search_and_credential_policy_block(self) -> None:
        p_search = plan_user_directed_action("Open browser and search for Python dataclasses in Chrome")
        self.assertEqual(p_search.action_kind, "browser_search")
        self.assertEqual(p_search.browser, "Chrome")
        self.assertIn("Python+dataclasses", p_search.target)

        p_cred = plan_user_directed_action("Open Gmail and enter my password")
        self.assertEqual(p_cred.status, "blocked_policy")

    def test_08_orchestrator_exposes_user_directed_automation(self) -> None:
        orch = AethronOrchestrator()
        res = orch.run_user_directed_automation("Open WhatsApp", approved=True)
        self.assertEqual(res.status, "blocked_whatsapp_policy")
        self.assertFalse(res.verified)


if __name__ == "__main__":
    unittest.main()
