"""Phase 10.15 — Security Bypass Closure & Thread-Safety Regression Tests."""

from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

from core.automation.browser import fetch_and_inspect_page, run_browser_action, validate_url
from core.automation.windows_apps import (
    _REGISTRY_CACHE_LOCK,
    open_url_in_default_browser,
    resolve_windows_application,
)
from core.research.web_retrieval import fetch_page

_WHATSAPP_URLS = (
    "https://web.whatsapp.com",
    "https://api.whatsapp.com/send?phone=1234567890",
    "https://chat.whatsapp.com/ABCDEF",
    "https://wa.me/1234567890",
    "https://media.whatsapp.net/file",
)


class TestPhase1015SecurityAndIntegration(unittest.TestCase):
    def test_01_browser_adapter_blocks_all_whatsapp_urls(self) -> None:
        for url in _WHATSAPP_URLS:
            with self.subTest(url=url):
                err = validate_url(url)
                self.assertIsNotNone(err, f"validate_url allowed WhatsApp URL: {url}")
                self.assertIn("whatsapp", err.lower())
                with patch("core.automation.browser.urllib.request.urlopen") as mock_open:
                    res = fetch_and_inspect_page(url)
                self.assertEqual(res["status"], "invalid_input")
                self.assertFalse(res["verified"])
                mock_open.assert_not_called()
                act = run_browser_action("navigate", url=url, approved=True)
                self.assertEqual(act["status"], "invalid_input")
                self.assertFalse(act["verified"])

    def test_02_web_retrieval_blocks_all_whatsapp_urls_without_network(self) -> None:
        for url in _WHATSAPP_URLS:
            with self.subTest(url=url):
                with patch("core.research.web_retrieval.urllib.request.urlopen") as mock_open:
                    page = fetch_page(url)
                self.assertEqual(page.status_code, 0)
                self.assertIn("whatsapp", (page.error or "").lower())
                mock_open.assert_not_called()

    def test_03_windows_apps_blocks_whatsapp_net_and_uses_cache_lock(self) -> None:
        self.assertIsInstance(_REGISTRY_CACHE_LOCK, type(threading.Lock()))
        self.assertEqual(
            resolve_windows_application("whatsapp.exe").availability_status,
            "blocked_whatsapp_policy",
        )
        for url in _WHATSAPP_URLS:
            with self.subTest(url=url):
                res = open_url_in_default_browser(url, approved=True)
                self.assertEqual(res.status, "blocked_whatsapp_policy")
                self.assertFalse(res.verified)

    def test_04_normal_https_urls_still_allowed(self) -> None:
        self.assertIsNone(validate_url("https://www.wikipedia.org"))
        self.assertIsNone(validate_url("https://www.youtube.com/results?search_query=believer"))


if __name__ == "__main__":
    unittest.main()
