"""Focused tests for Phase 4.3 browser, vision, and report automation."""

from __future__ import annotations

import http.server
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from core.automation.browser import (
    check_browser_capabilities,
    fetch_and_inspect_page,
    parse_html_page,
    run_browser_action,
    validate_url,
)
from core.intelligence.skills.builtin import BUILTIN_SKILLS, register_builtin_skills


class _TestPageHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/missing":
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not Found")
            return
        body = (
            b"<html><head><title>Solid State Battery Brief</title></head>"
            b"<body><h1>Solid-State Batteries</h1>"
            b"<p>Higher energy density and improved safety.</p>"
            b"<a href='/details'>Read more</a>"
            b"<button>Subscribe</button>"
            b"<input type='text' name='q' placeholder='Search'/>"
            b"<script>var hidden = 1;</script></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


class BrowserVisionAutomationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _TestPageHandler)
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls._server.shutdown()
        cls._server.server_close()

    def test_01_all_21_builtin_skills_registered(self):
        reg = register_builtin_skills()
        names = {s.name for s in reg.list_skills()}
        for expected in ("browser_inspect", "browser_action", "report_save"):
            self.assertIn(expected, names)
        self.assertEqual(len(names), len(BUILTIN_SKILLS))

    def test_02_url_validation_blocks_unsafe_schemes(self):
        self.assertIsNone(validate_url("https://example.com"))
        self.assertIsNone(validate_url("http://127.0.0.1:8080/test"))
        self.assertIsNotNone(validate_url("file:///C:/Windows/win.ini"))
        self.assertIsNotNone(validate_url("javascript:alert(1)"))
        self.assertIsNotNone(validate_url(""))

    def test_03_parse_html_extracts_controls_and_excludes_scripts(self):
        parsed = parse_html_page(
            "<html><head><title>Demo</title></head><body>"
            "<p>Hello world</p><a href='/x'>Go</a><button>Run</button>"
            "<input name='email' type='email'/><script>secret()</script></body></html>"
        )
        self.assertEqual(parsed["title"], "Demo")
        self.assertIn("Hello world", parsed["text"])
        self.assertNotIn("secret", parsed["text"])
        self.assertEqual(parsed["links"], [{"text": "Go", "href": "/x"}])
        self.assertEqual(parsed["buttons"], ["Run"])
        self.assertEqual(parsed["inputs"][0]["name"], "email")

    def test_04_workflow_h_inspect_page_and_save_report(self):
        reg = register_builtin_skills()
        url = f"http://127.0.0.1:{self._port}/"
        insp = reg.execute("browser_inspect", {"url": url})
        self.assertTrue(insp.success)
        self.assertTrue(insp.verified)
        self.assertIn("Solid State Battery Brief", insp.output)
        self.assertIn("Links: 1", insp.output)
        self.assertIn("Buttons: 1", insp.output)
        self.assertIn("Inputs: 1", insp.output)

        with tempfile.TemporaryDirectory() as tmp:
            report_text = f"# Research Report\nSource: {url}\n\n{insp.data['text']}"
            saved = reg.execute("report_save", {
                "root_dir": tmp,
                "filename": "battery_report.md",
                "content": report_text,
            })
            self.assertTrue(saved.success)
            self.assertTrue(saved.verified)
            out_file = Path(tmp) / "battery_report.md"
            self.assertTrue(out_file.is_file())
            self.assertIn("Higher energy density", out_file.read_text(encoding="utf-8"))

            # Block path traversal and overwrite without flag.
            esc = reg.execute("report_save", {"root_dir": tmp, "filename": "../evil.md", "content": "x"})
            self.assertFalse(esc.success)
            dup = reg.execute("report_save", {"root_dir": tmp, "filename": "battery_report.md", "content": "new"})
            self.assertFalse(dup.success)

    def test_05_workflow_g_invalid_url_and_http_404_handled_honestly(self):
        bad_scheme = fetch_and_inspect_page("ftp://example.com")
        self.assertEqual(bad_scheme["status"], "invalid_input")
        self.assertFalse(bad_scheme["verified"])

        not_found = fetch_and_inspect_page(f"http://127.0.0.1:{self._port}/missing")
        self.assertEqual(not_found["status"], "http_error")
        self.assertEqual(not_found["status_code"], 404)
        self.assertFalse(not_found["verified"])

    def test_06_browser_action_approval_and_playwright_honesty(self):
        need_app = run_browser_action("click", url="https://example.com", selector="#btn", approved=False)
        self.assertEqual(need_app["status"], "approval_required")
        self.assertFalse(need_app["verified"])

        with patch("core.automation.browser.importlib.util.find_spec", return_value=None):
            unavail = run_browser_action("navigate", url="https://example.com")
            self.assertEqual(unavail["status"], "unavailable")
            self.assertFalse(unavail["verified"])
            self.assertIn("playwright", unavail["error"].lower())

    def test_07_browser_capabilities_report(self):
        caps = check_browser_capabilities()
        self.assertIn("chrome_path", caps)
        self.assertIn("edge_path", caps)
        self.assertIn("readonly_http_inspector_available", caps)
        self.assertTrue(caps["readonly_http_inspector_available"])


if __name__ == "__main__":
    unittest.main()
