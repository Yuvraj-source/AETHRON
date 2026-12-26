"""Regression tests for Core Recovery: chat timeout/cancel, website routing, and natural TTS URL formatting."""

from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from core.automation.windows_apps import WindowsActionResult
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.ollama import OllamaProvider
from core.voice.voice_engine import format_text_for_speech
from desktop.controller import DesktopController, STATE_ERROR, STATE_READY


class TestCoreRecoveryRegression(unittest.TestCase):
    def test_ollama_default_timeout_is_bounded(self) -> None:
        p = OllamaProvider()
        self.assertLessEqual(p.timeout, 60)

    def test_format_text_for_speech_removes_raw_urls_and_tags(self) -> None:
        raw_yt = (
            "[completed_unverified] Requested the browser to open YouTube "
            "(https://www.youtube.com). Page load and content are not independently verified."
        )
        spoken_yt = format_text_for_speech(raw_yt)
        self.assertNotIn("http", spoken_yt.lower())
        self.assertNotIn("completed_unverified", spoken_yt)
        self.assertIn("YouTube", spoken_yt)

        raw_search = (
            "[completed_unverified] Default browser launch requested for "
            "https://www.youtube.com/results?search_query=relaxing+music. "
            "Webpage load is NOT independently verified."
        )
        spoken_search = format_text_for_speech(raw_search)
        self.assertNotIn("http", spoken_search.lower())
        self.assertNotIn("search_query", spoken_search)
        self.assertIn("YouTube", spoken_search)

        raw_generic = "[completed_unverified] Opening https://example.com/some/path?a=1&b=2."
        spoken_generic = format_text_for_speech(raw_generic)
        self.assertNotIn("http", spoken_generic.lower())
        self.assertNotIn("?", spoken_generic)
        self.assertIn("example.com", spoken_generic)

    def test_direct_action_routes_websites_domains_and_urls_to_browser(self) -> None:
        orch = AethronOrchestrator(provider=MagicMock())
        ok_res = WindowsActionResult(
            action_kind="open_browser",
            target="https://wikipedia.org",
            status="launched_unverified",
            process_started=True,
            verified=False,
            output="Launched",
        )
        with patch("core.automation.windows_apps.open_url_in_default_browser", return_value=ok_res) as mock_open:
            r1 = orch._try_direct_user_action("open wikipedia.org")
            self.assertIn("wikipedia.org", r1)
            self.assertIn("https://wikipedia.org", r1)
            mock_open.assert_called_with("https://wikipedia.org", approved=True, browser=None)

            r2 = orch._try_direct_user_action("go to https://github.com")
            self.assertIn("https://github.com", r2)
            mock_open.assert_called_with("https://github.com", approved=True, browser=None)

            r3 = orch._try_direct_user_action("open wikipedia in chrome")
            self.assertIn("chrome", r3.lower())
            mock_open.assert_called_with("https://www.wikipedia.org", approved=True, browser="chrome")

    def test_direct_action_reports_verified_only_when_adapter_verifies(self) -> None:
        orch = AethronOrchestrator(provider=MagicMock())
        verified_res = WindowsActionResult(
            action_kind="launch_app", target="google chrome", status="completed_verified",
            process_started=True, window_detected=True, verified=True, output="Opened",
        )
        unverified_res = WindowsActionResult(
            action_kind="launch_app", target="google chrome", status="launched_unverified",
            process_started=True, window_detected=False, verified=False, output="Launched",
        )
        with patch("core.automation.windows_apps.launch_windows_app", return_value=verified_res):
            self.assertTrue(orch._try_direct_user_action("open google chrome").startswith("[completed_verified]"))
        with patch("core.automation.windows_apps.launch_windows_app", return_value=unverified_res):
            self.assertTrue(orch._try_direct_user_action("open google chrome").startswith("[completed_unverified]"))

    def test_controller_chat_resets_busy_on_timeout_and_allows_retry(self) -> None:
        gate = threading.Event()
        calls = {"n": 0}

        def fake_process(msg: str) -> str:
            calls["n"] += 1
            if calls["n"] == 1:
                gate.wait(timeout=3.0)
                return "stale late response"
            return "Fresh reply"

        orch = MagicMock()
        orch.process.side_effect = fake_process
        orch._mission_engine = None
        orch._mission_executor = None

        ctrl = DesktopController(orchestrator=orch, tts_speak=lambda text: True)
        ctrl.chat_timeout_s = 1.0
        try:
            t1 = ctrl.send_message("slow question")
            t1.join(timeout=3.0)
            self.assertFalse(ctrl._busy_chat)
            events1 = ctrl.drain_events()
            self.assertTrue(any(e.kind == "message" and "timed out" in e.payload.get("text", "").lower() for e in events1))
            self.assertEqual(ctrl.state, STATE_ERROR)

            # Retry works normally after timeout!
            t2 = ctrl.send_message("retry question")
            t2.join(timeout=3.0)
            self.assertFalse(ctrl._busy_chat)
            events2 = ctrl.drain_events()
            self.assertTrue(any(e.kind == "message" and e.payload.get("text") == "Fresh reply" for e in events2))
            self.assertEqual(ctrl.state, STATE_READY)
        finally:
            gate.set()

    def test_controller_voice_reply_speaks_natural_text_without_raw_url(self) -> None:
        spoken = []
        orch = MagicMock()
        orch.process.return_value = (
            "[completed_unverified] Requested the browser to open YouTube "
            "(https://www.youtube.com). Page load and content are not independently verified."
        )
        orch._mission_engine = None
        orch._mission_executor = None

        ctrl = DesktopController(orchestrator=orch, tts_speak=lambda text: (spoken.append(text) or True))
        t = ctrl.send_message("open youtube", origin="voice")
        t.join(timeout=3.0)
        events = ctrl.drain_events()
        # UI keeps full URL for transparency.
        ui_replies = [e.payload["text"] for e in events if e.kind == "message" and e.payload.get("role") == "assistant"]
        self.assertTrue(any("https://www.youtube.com" in r for r in ui_replies))
        # TTS speaks natural text only (zero raw URLs or status tags).
        self.assertEqual(len(spoken), 1)
        self.assertNotIn("http", spoken[0].lower())
        self.assertNotIn("completed_unverified", spoken[0])
        self.assertIn("YouTube", spoken[0])

    def test_desktop_app_handle_event_all_states_no_nameerror(self) -> None:
        import tkinter as tk
        from desktop.app import AethronDesktopApp
        from desktop.controller import (
            DesktopEvent,
            STATE_ERROR,
            STATE_EXECUTING_MISSION,
            STATE_LISTENING,
            STATE_READY,
            STATE_SPEAKING,
            STATE_THINKING,
            STATE_UNAVAILABLE,
            STATE_WAITING_APPROVAL,
        )

        root = tk.Tk()
        root.withdraw()
        mock_prov = MagicMock()
        mock_prov.name = "mock"
        mock_prov.model = "mock"
        mock_prov.is_available.return_value = True
        ctrl = DesktopController(orchestrator=AethronOrchestrator(provider=mock_prov), tts_speak=lambda text: True)
        app = AethronDesktopApp(controller=ctrl, root=root)
        try:
            for st in (
                STATE_READY,
                STATE_LISTENING,
                STATE_THINKING,
                STATE_EXECUTING_MISSION,
                STATE_SPEAKING,
                STATE_WAITING_APPROVAL,
                STATE_ERROR,
                STATE_UNAVAILABLE,
            ):
                app._handle_event(DesktopEvent(kind="state", payload={"state": st, "detail": f"Test {st}"}))
        finally:
            app._destroyed = True
            root.destroy()

    def test_clock_and_date_fast_path_matches_local_windows_clock(self) -> None:
        from datetime import datetime as _dt

        orch = AethronOrchestrator(provider=MagicMock())
        now = _dt.now().astimezone()
        expected_hour = now.strftime("%I:%M %p").lstrip("0")
        expected_date = now.strftime("%A, %B %d, %Y").replace(" 0", " ")

        t_resp = orch.process("What time is it right now?")
        self.assertIn(expected_hour, t_resp)

        d_resp = orch.process("What is today's date?")
        self.assertIn(expected_date, d_resp)

        dt_resp = orch.process("What is the current time and date?")
        self.assertIn(expected_hour, dt_resp)
        self.assertIn(expected_date, dt_resp)

    def test_start_launch_open_and_comma_prefix_reach_executor_without_llm(self) -> None:
        prov = MagicMock()
        orch = AethronOrchestrator(provider=prov)
        ok_res = WindowsActionResult(
            action_kind="launch_app", target="chrome", status="launched_unverified",
            process_started=True, verified=False, output="Launched",
        )
        with patch("core.automation.windows_apps.launch_windows_app", return_value=ok_res) as mock_launch:
            for cmd in (
                "Hey Akira, open Google Chrome.",
                "Hey, Akira, open Google Chrome.",
                "Launch Chrome",
                "Start Chrome",
                "Open Microsoft Word",
            ):
                resp = orch.process(cmd)
                self.assertIn("completed_unverified", resp, f"Failed for {cmd!r}: {resp!r}")
            self.assertEqual(mock_launch.call_count, 5)
            prov.chat.assert_not_called()

    def test_chrome_search_executes_directly_without_blocking_approval(self) -> None:
        from core.automation.user_directed import plan_user_directed_action

        plan = plan_user_directed_action("Open Chrome and search for python")
        self.assertEqual(plan.action_kind, "browser_search")
        self.assertFalse(plan.requires_approval)
        self.assertEqual(plan.browser.lower(), "chrome")
        self.assertIn("search?q=python", plan.target)

    def test_open_local_desktop_files_single_multiple_missing_and_whatsapp_block(self) -> None:
        import tempfile
        from pathlib import Path
        from core.automation.windows_apps import open_local_file_or_folder

        opened = []
        with tempfile.TemporaryDirectory() as tmp:
            desk = Path(tmp) / "Desktop"
            desk.mkdir()
            # 1) Missing Word file -> truthful not_found
            r_none = open_local_file_or_folder("a word file on my desktop", base_dirs={"desktop": desk}, opener=opened.append)
            self.assertEqual(r_none.status, "not_found")
            self.assertEqual(opened, [])

            # 2) Ignore unsafe .exe files
            (desk / "installer.exe").write_bytes(b"")
            r_exe = open_local_file_or_folder("a file on my desktop", base_dirs={"desktop": desk}, opener=opened.append)
            self.assertEqual(r_exe.status, "not_found")
            self.assertEqual(opened, [])

            # 3) Single matching Word file -> opens it
            doc1 = desk / "Resume.docx"
            doc1.write_bytes(b"docx")
            r_one = open_local_file_or_folder("a word file on my desktop", base_dirs={"desktop": desk}, opener=opened.append)
            self.assertEqual(r_one.status, "launched_unverified")
            self.assertEqual(opened, [str(doc1)])

            # 4) Multiple matching Word files -> asks clarification, never picks arbitrarily
            doc2 = desk / "Report.docx"
            doc2.write_bytes(b"docx")
            opened.clear()
            r_multi = open_local_file_or_folder("my word document on the desktop", base_dirs={"desktop": desk}, opener=opened.append)
            self.assertEqual(r_multi.status, "clarification_required")
            self.assertIn("Resume.docx", r_multi.output)
            self.assertIn("Report.docx", r_multi.output)
            self.assertEqual(opened, [])

            # 5) WhatsApp remains blocked
            r_wa = open_local_file_or_folder("whatsapp.txt on my desktop", base_dirs={"desktop": desk}, opener=opened.append)
            self.assertEqual(r_wa.status, "blocked_whatsapp_policy")
            self.assertEqual(opened, [])

            # 6) Bare app launch is NOT hijacked (returns None)
            self.assertIsNone(open_local_file_or_folder("microsoft word", base_dirs={"desktop": desk}, opener=opened.append))
            self.assertIsNone(open_local_file_or_folder("google chrome", base_dirs={"desktop": desk}, opener=opened.append))

            # 7) "the word file on my desktop named cover letter" strips "named" stop word!
            cov = desk / "Yuvraj Cover Letter.docx"
            cov.write_bytes(b"docx")
            opened.clear()
            r_named = open_local_file_or_folder("the word file on my desktop named cover letter", base_dirs={"desktop": desk}, opener=opened.append)
            self.assertEqual(r_named.status, "launched_unverified")
            self.assertEqual(opened, [str(cov)])

    def test_exact_live_youtube_and_chrome_voice_commands_execute_without_llm(self) -> None:
        prov = MagicMock()
        orch = AethronOrchestrator(provider=prov)
        ok_res = WindowsActionResult(
            action_kind="open_browser", target="https://www.youtube.com",
            status="launched_unverified", process_started=True, verified=False,
            output="Launched Chrome with URL https://www.youtube.com.",
        )
        with patch("core.automation.windows_apps.open_url_in_default_browser", return_value=ok_res) as mock_open, \
             patch("core.automation.user_directed.open_url_in_default_browser", return_value=ok_res) as mock_ud_open:
            # 1) Exact live command #1: Chrome + YouTube
            r1 = orch.process("Hey Akira, open Google Chrome and open YouTube.")
            self.assertIn("completed_unverified", r1)
            self.assertIn("YouTube", r1)
            mock_open.assert_called_with("https://www.youtube.com", approved=True, browser="google chrome")

            # 2) Exact live command #2: conversational "I want to look for ... on YouTube"
            mock_ud_open.reset_mock()
            r2 = orch.process("I want to look for natural processing languages on YouTube.")
            self.assertIn("completed_unverified", r2)
            self.assertTrue(mock_ud_open.called)
            called_url = mock_ud_open.call_args[0][0]
            self.assertIn("youtube.com/results?search_query=natural+processing+languages", called_url)

            # 3) Explicit "Search YouTube for ..."
            mock_ud_open.reset_mock()
            r3 = orch.process("Search YouTube for natural language processing.")
            self.assertIn("completed_unverified", r3)
            self.assertTrue(mock_ud_open.called)
            self.assertIn("natural+language+processing", mock_ud_open.call_args[0][0])

            # 4) Never fell through to LLM for any of the 3 action commands!
            prov.chat.assert_not_called()

        # Normal informational question about YouTube still routes to LLM.
        prov.is_available.return_value = True
        prov.chat.return_value = MagicMock(content="YouTube is a video-sharing platform.", model="mock")
        r_chat = orch.process("What is YouTube?")
        self.assertTrue(prov.chat.called)
        self.assertIn("video-sharing", r_chat)

    def test_false_success_prevented_and_popen_failure_reported(self) -> None:
        from core.automation.windows_apps import launch_windows_app, open_url_in_default_browser

        # Unverified speech must explicitly state what was NOT verified (no confident claim).
        spoken = format_text_for_speech(
            "[completed_unverified] Requested the browser to open YouTube (https://www.youtube.com). "
            "Page load and content are not independently verified."
        )
        self.assertNotIn("http", spoken.lower())
        self.assertIn("not verified", spoken.lower())

        # [process_started] preserves specific verified-process status without generic uncertainty.
        sp_proc = format_text_for_speech(
            "[process_started] Launched Google Chrome with YouTube. Chrome is running, though page load is not verified."
        )
        self.assertNotIn("process_started", sp_proc)
        self.assertIn("Chrome is running", sp_proc)
        self.assertNotIn("cannot confirm it succeeded", sp_proc.lower())

        # launch_windows_app must NOT set process_started=True if process check returns False.
        res_unconf = launch_windows_app(
            "google chrome",
            approved=True,
            launcher=lambda cmd: None,
            process_checker=lambda names: (False, []),
        )
        self.assertEqual(res_unconf.status, "launched_unverified")
        self.assertFalse(res_unconf.process_started)
        self.assertFalse(res_unconf.verified)

        # Browser launch exception must return status='failed' with real error.
        def boom(cmd):
            raise OSError("Access denied")

        res_fail = open_url_in_default_browser(
            "https://www.youtube.com",
            approved=True,
            browser="google chrome",
            launcher=boom,
        )
        self.assertEqual(res_fail.status, "failed")
        self.assertFalse(res_fail.verified)
        self.assertIn("Access denied", res_fail.error)

    def test_all_eight_live_commands_route_and_docx_creation_verifies(self) -> None:
        import tempfile
        from pathlib import Path
        from core.testing.safe_task_tools import verify_docx_container

        prov = MagicMock()
        orch = AethronOrchestrator(provider=prov)
        ok_browser = WindowsActionResult(
            action_kind="open_browser", target="https://www.youtube.com",
            status="process_started", process_started=True, verified=False,
            output="Launched Chrome with URL https://www.youtube.com.",
        )

        with tempfile.TemporaryDirectory() as tmp:
            desk = Path(tmp) / "Desktop"
            desk.mkdir()
            opened = []
            with patch("core.automation.windows_apps._resolve_user_folder", return_value=desk), \
                 patch("core.automation.windows_apps.resolve_windows_application", return_value=MagicMock(found=False, executable="")), \
                 patch("core.automation.user_directed.open_url_in_default_browser", return_value=ok_browser) as mock_ud, \
                 patch("core.automation.windows_apps.open_url_in_default_browser", return_value=ok_browser) as mock_wa, \
                 patch("core.automation.windows_apps.launch_windows_app", return_value=ok_browser) as mock_app, \
                 patch("os.startfile", side_effect=opened.append):
                # 1) "Can you open Google Chrome?"
                r1 = orch.process("Can you open Google Chrome?")
                self.assertIn("completed", r1)
                self.assertTrue(mock_app.called)

                # 2) "I want you to open Google Chrome, then open YouTube and play Justin Bieber's baby song."
                mock_ud.reset_mock()
                r2 = orch.process("I want you to open Google Chrome, then open YouTube and play Justin Bieber's baby song.")
                self.assertTrue(mock_ud.called, f"Expected browser open, got: {r2!r}")
                self.assertEqual((mock_ud.call_args[1].get("browser") or "").lower(), "google chrome")
                self.assertIn("Justin+Bieber", mock_ud.call_args[0][0])

                # 3) "Any open Google Chrome and go to YouTube and play baby song by Justin Bieber"
                mock_ud.reset_mock()
                r3 = orch.process("Any open Google Chrome and go to YouTube and play baby song by Justin Bieber")
                self.assertTrue(mock_ud.called, f"Expected browser open, got: {r3!r}")
                self.assertEqual((mock_ud.call_args[1].get("browser") or "").lower(), "google chrome")
                self.assertIn("baby+song", mock_ud.call_args[0][0])

                # 4) "Go to desktop, open a blank, create a blank word file and rename it as 2027 goals."
                # Default now opens visibly (via mocked startfile here); file creation verified!
                r4 = orch.process("Go to desktop, open a blank, create a blank word file and rename it as 2027 goals.")
                self.assertIn("2027 goals.docx", r4)
                created = desk / "2027 goals.docx"
                self.assertTrue(created.is_file())
                self.assertTrue(verify_docx_container(created))
                self.assertEqual(opened[-1], str(created))

                # 5) "Please open it!" opens the just-created .docx
                opened.clear()
                r5 = orch.process("Please open it!")
                self.assertEqual(opened, [str(created)])
                self.assertIn("cannot confirm", r5.lower())

                # 6) "No, I want you to create a word file without opening."
                opened.clear()
                r6 = orch.process("No, I want you to create a word file without opening.")
                self.assertTrue(r6.startswith("[completed_verified]"), f"Unexpected: {r6!r}")
                self.assertTrue((desk / "New Document.docx").is_file())
                self.assertEqual(opened, [])

                # 7) "open Gmail in Google Chrome" routes to mail.google.com, NOT gmail_compose!
                mock_wa.reset_mock()
                r7 = orch.process("Hey Akari, open Gmail in Google Chrome.")
                self.assertIn("mail.google.com", r7)
                mock_wa.assert_called_with("https://mail.google.com", approved=True, browser="google chrome")

                # None of these action commands should have fallen back to the LLM!
                prov.chat.assert_not_called()

    def test_docx_text_write_read_and_orchestrator_create_and_type(self) -> None:
        import tempfile
        from pathlib import Path
        from core.testing.safe_task_tools import read_docx_text, verify_docx_container, write_docx_text

        with tempfile.TemporaryDirectory() as tmp:
            desk = Path(tmp) / "Desktop"
            desk.mkdir()
            # 1) Direct write/read with multi-line & XML-escaped characters.
            sample = desk / "Test.docx"
            write_docx_text(sample, "Hello World\nA < B & C > D")
            self.assertTrue(verify_docx_container(sample))
            self.assertEqual(read_docx_text(sample), "Hello World\nA < B & C > D")

            # 2) Full orchestrator command: create, type Hello World, verify saved content.
            prov = MagicMock()
            orch = AethronOrchestrator(provider=prov)
            with patch("core.automation.windows_apps._resolve_user_folder", return_value=desk), \
                 patch("core.automation.windows_apps.resolve_windows_application", return_value=MagicMock(found=False, executable="")), \
                 patch("os.startfile") as mock_sf:
                resp = orch.process(
                    "Hey Akari, create a blank Word document on my Desktop, open it, and type Hello World in that document."
                )
            self.assertIn("Hello World", resp)
            created = desk / "New Document.docx"
            self.assertTrue(created.is_file())
            self.assertTrue(verify_docx_container(created))
            self.assertIn("Hello World", read_docx_text(created))
            self.assertTrue(mock_sf.called)
            prov.chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
