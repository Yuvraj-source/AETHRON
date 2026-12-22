"""Phase 10.3 — Comprehensive Universal Reliability & Regression Suite.

Covers natural-language application identity resolution, ambiguity detection,
intent classification, explicit browser preservation, multi-step verb
inheritance, bare domain URLs, unified browser capability discovery,
canonical error classification, and approval-gated end-to-end flows.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from core.automation.browser import check_browser_capabilities
from core.automation.windows_apps import (
    open_url_in_default_browser,
    parse_open_intent_steps,
    resolve_windows_application,
)
from core.intelligence.error_handling import (
    ERR_APP_NOT_INSTALLED,
    ERR_APPROVAL_REQUIRED,
    ERR_CAPABILITY_UNAVAILABLE,
    ERR_INTERNAL_DEFECT,
    ERR_INVALID_ARGS,
    ERR_MISSING_INFO,
    ERR_NETWORK_FAILURE,
    ERR_PARTIAL_COMPLETION,
    ERR_PERMISSION_DENIED,
    ERR_PROVIDER_UNAVAILABLE,
    ERR_RECOVERY_EXHAUSTED,
    ERR_TIMEOUT,
    ERR_TOOL_RESOLUTION,
    ERR_VERIFICATION_FAILURE,
    classify_error,
)
from core.intelligence.intent import TOOL_SKILL_REQUEST, classify_intent
from core.intelligence.orchestrator import AethronOrchestrator
from core.testing.live_testing import (
    MODE_COGNITIVE_LOOP,
    STATUS_BLOCKED,
    STATUS_COMPLETED_UNVERIFIED,
    LiveTestingSessionManager,
)
from core.testing.safe_task_tools import execute_parsed_local_action, parse_local_task

_FAKE_REG = {
    "powerpnt": r"C:\Program Files\Microsoft Office\Root\Office16\POWERPNT.EXE",
    "winword": r"C:\Program Files\Microsoft Office\Root\Office16\WINWORD.EXE",
    "excel": r"C:\Program Files\Microsoft Office\Root\Office16\EXCEL.EXE",
    "onenote": r"C:\Program Files\Microsoft Office\Root\Office16\ONENOTE.EXE",
    "firefox": r"C:\Program Files\Mozilla Firefox\firefox.exe",
    "chrome": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "msedge": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "brave": r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    "acrobat": r"C:\Program Files\Adobe\Acrobat DC\Acrobat\Acrobat.exe",
    "acrobatinfo": r"C:\Program Files\Adobe\Acrobat DC\Acrobat\AcrobatInfo.exe",
    "vlc": r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
}


class TestPhase103UniversalReliability(unittest.TestCase):
    def test_01_product_identity_and_category_variations(self) -> None:
        cases = [
            ("power point", "POWERPNT.EXE"),
            ("PowerPoint", "POWERPNT.EXE"),
            ("Microsoft PowerPoint", "POWERPNT.EXE"),
            ("PPT", "POWERPNT.EXE"),
            ("presentation application", "POWERPNT.EXE"),
            ("Excel", "EXCEL.EXE"),
            ("Microsoft Excel", "EXCEL.EXE"),
            ("spreadsheet", "EXCEL.EXE"),
            ("Word", "WINWORD.EXE"),
            ("Microsoft Word", "WINWORD.EXE"),
            ("Firefox", "firefox.exe"),
            ("Mozilla Firefox", "firefox.exe"),
            ("Google Chrome", "chrome.exe"),
            ("Brave browser", "brave.exe"),
            ("Microsoft Edge", "msedge.exe"),
            ("Adobe Acrobat", "Acrobat.exe"),
            ("pdf viewer", "Acrobat.exe"),
            ("VLC", "vlc.exe"),
            ("OneNote", "ONENOTE.EXE"),
        ]
        for query, expected_exe in cases:
            with self.subTest(query=query):
                res = resolve_windows_application(query, registry_apps=_FAKE_REG)
                self.assertTrue(res.found, f"Expected {query!r} to resolve, got: {res}")
                self.assertEqual(res.availability_status, "available_usable")
                self.assertTrue(res.executable.lower().endswith(expected_exe.lower()), res.executable)

    def test_02_ambiguity_and_no_helper_binary_mismatch(self) -> None:
        amb = resolve_windows_application("browser", registry_apps=_FAKE_REG)
        self.assertFalse(amb.found)
        self.assertEqual(amb.availability_status, "ambiguous")
        self.assertGreaterEqual(len(amb.candidates), 2)

        # Loose substring "acro" must NOT silently match helper binary "acrobatinfo.exe".
        helper = resolve_windows_application("acro", registry_apps=_FAKE_REG)
        self.assertFalse(helper.found)
        self.assertEqual(helper.availability_status, "not_installed")

    def test_03_missing_app_and_blocked_shells(self) -> None:
        missing = resolve_windows_application("Opera", registry_apps=_FAKE_REG)
        self.assertFalse(missing.found)
        self.assertEqual(missing.availability_status, "not_installed")

        for shell in ("cmd", "cmd.exe", "powershell", "pwsh", "wt"):
            with self.subTest(shell=shell):
                res = resolve_windows_application(shell, registry_apps=_FAKE_REG)
                self.assertFalse(res.found)
                self.assertEqual(res.kind, "blocked")
                self.assertEqual(res.availability_status, "blocked_shell")

    def test_04_intent_classifier_recognizes_modern_apps_and_browsers(self) -> None:
        commands = [
            "Open Wikipedia in Firefox.",
            "Open power point.",
            "Launch Microsoft PowerPoint",
            "Start PPT",
            "Open my presentation application",
            "Open Excel",
            "Open Word",
            "Open Firefox",
            "Open Google Chrome",
            "Open my browser",
            "Open wikipedia.org in Firefox",
            "Open Adobe Acrobat",
            "Open VLC",
        ]
        for cmd in commands:
            with self.subTest(cmd=cmd):
                res = classify_intent(cmd)
                self.assertEqual(res.intent, TOOL_SKILL_REQUEST)
                self.assertFalse(res.requires_clarification, f"Unexpected clarification for {cmd!r}: {res.reasoning}")

    def test_05_multistep_verb_inheritance_and_bare_domains(self) -> None:
        with patch("core.automation.windows_apps.discover_registry_app_paths", return_value=_FAKE_REG):
            steps = parse_open_intent_steps("Open PowerPoint and Excel")
            self.assertEqual(len(steps), 2)
            self.assertEqual(steps[0], {"action_kind": "launch_app", "target": "PowerPoint"})
            self.assertEqual(steps[1], {"action_kind": "launch_app", "target": "Excel"})

            dom_steps = parse_open_intent_steps("Open wikipedia.org in Firefox")
            self.assertEqual(len(dom_steps), 1)
            self.assertEqual(dom_steps[0]["action_kind"], "open_browser")
            self.assertEqual(dom_steps[0]["browser"], "Firefox")
            self.assertTrue(dom_steps[0]["target"].startswith("https://"))

    def test_06_safe_task_tools_preserves_explicit_browser_on_navigate_url(self) -> None:
        act = parse_local_task("Open browser and navigate to https://example.com in Firefox")
        self.assertEqual(act.kind, "windows_open_steps")
        self.assertEqual(act.open_steps, [{"action_kind": "open_browser", "target": "https://example.com", "browser": "Firefox"}])

        # Missing explicit browser attaches canonical error_diagnosis and never substitutes.
        missing_act = parse_local_task("Open https://example.com in Opera")
        with patch("core.automation.windows_apps.discover_registry_app_paths", return_value=_FAKE_REG):
            with patch("core.automation.windows_apps.shutil.which", return_value=None):
                res = execute_parsed_local_action(missing_act, approved=True)
        self.assertEqual(res["status"], "failed")
        self.assertFalse(res["verified"])
        self.assertEqual(res["error_diagnosis"]["category"], ERR_APP_NOT_INSTALLED)
        self.assertFalse(res["error_diagnosis"]["retry_safe"])

    def test_07_orchestrator_execute_windows_action_forwards_browser(self) -> None:
        orch = AethronOrchestrator()
        launched = []
        with patch("core.automation.windows_apps.discover_registry_app_paths", return_value=_FAKE_REG):
            res = orch.execute_windows_action(
                "open_browser",
                "https://www.wikipedia.org",
                approved=True,
                browser="Firefox",
                launcher=lambda cmd: launched.append(cmd),
            )
        self.assertEqual(res.status, "launched_unverified")
        self.assertFalse(res.verified)
        self.assertEqual(launched, [[_FAKE_REG["firefox"], "https://www.wikipedia.org"]])

    def test_08_browser_capabilities_uses_registry_discovery(self) -> None:
        with patch("core.automation.windows_apps.discover_registry_app_paths", return_value=_FAKE_REG):
            with patch("core.automation.windows_apps.shutil.which", return_value=None):
                caps = check_browser_capabilities()
        self.assertEqual(caps["firefox_path"], _FAKE_REG["firefox"])
        self.assertEqual(caps["brave_path"], _FAKE_REG["brave"])
        self.assertIn("firefox", caps["installed_browsers"])
        self.assertIn("brave", caps["installed_browsers"])

    def test_09_canonical_error_classification_safety_invariants(self) -> None:
        matrix = [
            ("permission_denied", "Access denied", None, ERR_PERMISSION_DENIED, False),
            ("approval_required", "Needs approval", None, ERR_APPROVAL_REQUIRED, False),
            ("clarification_required", "Missing explicit parameter", None, ERR_MISSING_INFO, False),
            ("app_not_found", "Application not found on system", None, ERR_APP_NOT_INSTALLED, False),
            ("tool_unavailable", "No executor attached", None, ERR_CAPABILITY_UNAVAILABLE, False),
            ("skill_not_registered", "Skill X is not registered", None, ERR_TOOL_RESOLUTION, False),
            ("invalid_parameters", "Invalid or unsafe URL", None, ERR_INVALID_ARGS, False),
            ("timeout", "Request timed out", TimeoutError("timed out"), ERR_TIMEOUT, True),
            ("provider_unavailable", "Ollama unreachable", None, ERR_PROVIDER_UNAVAILABLE, True),
            ("navigation_failed", "getaddrinfo failed", None, ERR_NETWORK_FAILURE, True),
            ("partial", "Partial completion", None, ERR_PARTIAL_COMPLETION, False),
            ("budget_exhausted", "Limit exhausted", None, ERR_RECOVERY_EXHAUSTED, False),
            ("postcondition_mismatch", "Artifact name mismatch", None, ERR_VERIFICATION_FAILURE, False),
            ("", "bad type", TypeError("boom"), ERR_INTERNAL_DEFECT, False),
        ]
        for status, msg, exc, expected_cat, expected_retry in matrix:
            with self.subTest(status=status, msg=msg):
                d = classify_error(status=status, error_text=msg, exc=exc)
                self.assertEqual(d.category, expected_cat)
                self.assertEqual(d.retry_safe, expected_retry)

    def test_10_live_testing_approval_gate_for_power_point_and_firefox(self) -> None:
        mgr = LiveTestingSessionManager(orchestrator=AethronOrchestrator())
        pending = mgr.execute_task("Open power point.", mode=MODE_COGNITIVE_LOOP)
        self.assertEqual(pending.final_status, STATUS_BLOCKED)
        self.assertEqual(pending.verification_status, "approval_required")
        self.assertTrue(pending.approval_id)

        launched = []
        with patch("core.automation.windows_apps.discover_registry_app_paths", return_value=_FAKE_REG):
            with patch("core.automation.windows_apps.subprocess.Popen", side_effect=lambda cmd, **kw: launched.append(cmd)):
                with patch("core.automation.windows_apps.is_process_running", return_value=(False, [])):
                    done = mgr.approve_and_resume(pending.approval_id)
        self.assertEqual(done.final_status, STATUS_COMPLETED_UNVERIFIED)
        self.assertEqual(launched, [[_FAKE_REG["powerpnt"]]])

        # Token is single-use.
        reuse = mgr.approve_and_resume(pending.approval_id)
        self.assertEqual(reuse.final_status, STATUS_BLOCKED)
        self.assertEqual(reuse.verification_status, "approval_required")


if __name__ == "__main__":
    unittest.main()
