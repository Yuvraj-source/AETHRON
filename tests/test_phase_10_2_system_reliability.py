"""Regression tests for Phase 10.2 System-Wide Reliability & Dynamic App Discovery."""

from __future__ import annotations

import os
import unittest

from core.automation.windows_apps import (
    discover_registry_app_paths,
    list_installed_browsers,
    open_url_in_default_browser,
    parse_open_intent_steps,
    resolve_windows_application,
)


class TestPhase102SystemReliability(unittest.TestCase):
    def test_01_registry_discovery_resolves_firefox_brave_and_office(self) -> None:
        fake_reg = {
            "firefox": r"C:\Program Files\Mozilla Firefox\firefox.exe",
            "brave": r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            "excel": r"C:\Program Files\Microsoft Office\Root\Office16\EXCEL.EXE",
            "powerpnt": r"C:\Program Files\Microsoft Office\Root\Office16\POWERPNT.EXE",
        }
        ff = resolve_windows_application("Firefox", registry_apps=fake_reg)
        self.assertTrue(ff.found)
        self.assertEqual(ff.availability_status, "available_usable")
        self.assertIn("firefox.exe", ff.executable.lower())

        mff = resolve_windows_application("Mozilla Firefox", registry_apps=fake_reg)
        self.assertTrue(mff.found)

        br = resolve_windows_application("Brave browser", registry_apps=fake_reg)
        self.assertTrue(br.found)

        ex = resolve_windows_application("Microsoft Excel", registry_apps=fake_reg)
        self.assertTrue(ex.found)

    def test_02_open_wikipedia_in_firefox_end_to_end_mocked(self) -> None:
        steps = parse_open_intent_steps("Open Wikipedia in Firefox")
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["action_kind"], "open_browser")
        self.assertEqual(steps[0]["target"], "https://www.wikipedia.org")
        self.assertEqual(steps[0]["browser"].lower(), "firefox")

        # Live resolution on Windows machine if Firefox is installed.
        if os.name == "nt":
            reg = discover_registry_app_paths()
            if "firefox" in reg:
                launched = []
                res = open_url_in_default_browser(
                    "https://www.wikipedia.org",
                    approved=True,
                    browser="Firefox",
                    launcher=lambda cmd: launched.append(cmd),
                )
                self.assertEqual(res.status, "launched_unverified")
                self.assertFalse(res.verified)
                self.assertIn("firefox.exe", launched[0][0].lower())
                self.assertEqual(launched[0][1], "https://www.wikipedia.org")

    def test_03_missing_browser_reports_available_alternatives_without_substituting(self) -> None:
        res = open_url_in_default_browser(
            "https://www.wikipedia.org",
            approved=True,
            browser="nonexistent_browser_102",
        )
        self.assertEqual(res.status, "app_not_found")
        self.assertFalse(res.verified)
        if os.name == "nt" and list_installed_browsers():
            self.assertIn("Available registered browsers:", res.error)

    def test_04_registry_discovery_excludes_blocked_shells(self) -> None:
        res = resolve_windows_application("powershell", registry_apps={"powershell": r"C:\Windows\System32\powershell.exe"})
        self.assertEqual(res.availability_status, "blocked_shell")
        self.assertFalse(res.found)


if __name__ == "__main__":
    unittest.main()
