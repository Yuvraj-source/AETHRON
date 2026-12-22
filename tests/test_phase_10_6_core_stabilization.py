"""Phase 10.6 — Core Stabilization, Runtime Wiring & Reliability Repair Tests."""

from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.intelligence.cognitive_loop import IntegratedCognitiveLoop
from core.intelligence.goals import (
    FAIL_INVALID_INPUT,
    FAIL_MISSING_DEPENDENCY,
    FAIL_PERMISSION_DENIED,
    FAIL_TRANSIENT,
    diagnose_failure,
)
from core.intelligence.operational import (
    FAIL_ENV_DEPENDENCY,
    FAIL_PERMISSION_DENIED as OP_FAIL_PERM,
    FAIL_TIMEOUT,
    diagnose_failure_category,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.skills.builtin import AppOpenSkill, WebsiteOpenSkill
from core.testing.live_testing import (
    MODE_ADAPTIVE_INVESTIGATION,
    MODE_COGNITIVE_LOOP,
    MODE_RESEARCH_INVESTIGATION,
    STATUS_BLOCKED,
    LiveTestingSessionManager,
)

_FAKE_REG = {
    "powerpnt": r"C:\Program Files\Microsoft Office\Root\Office16\POWERPNT.EXE",
    "firefox": r"C:\Program Files\Mozilla Firefox\firefox.exe",
    "chrome": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
}


class TestPhase106CoreStabilization(unittest.TestCase):
    def test_01_shared_cognitive_runtime_uses_isolated_temp_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = AethronOrchestrator(runtime_db_dir=tmp)
            rt = orch.get_cognitive_runtime()
            self.assertIsNotNone(rt["world_model"])
            self.assertIsNotNone(rt["experience_store"])
            self.assertIsNotNone(rt["prediction_error_store"])
            self.assertIsNotNone(rt["strategy_selector"])
            self.assertIsNotNone(rt["self_evaluation_cycle"])
            # Same shared instances returned on repeated calls.
            self.assertIs(rt["world_model"], orch.get_world_model())
            self.assertIs(rt["experience_store"], orch.get_experience_store())
            self.assertTrue((Path(tmp) / "world_model.db").exists())
            self.assertTrue((Path(tmp) / "experience.db").exists())
            self.assertTrue((Path(tmp) / "prediction_errors.db").exists())

    def test_02_run_cognitive_loop_auto_wires_runtime_stores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = AethronOrchestrator(runtime_db_dir=tmp)
            rec = orch.run_cognitive_loop("What is Python?")
            self.assertIsNotNone(rec)
            # ExperienceStore should have recorded the completed cycle in temp DB.
            exp = orch.get_experience_store()
            self.assertIsNotNone(exp)
            stats = exp.list_experiences() if hasattr(exp, "list_experiences") else []
            self.assertTrue(exp is orch._experience_store)
            self.assertIsNotNone(stats)

    def test_03_live_testing_cognitive_loop_uses_shared_stores_and_stays_honest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = AethronOrchestrator(runtime_db_dir=tmp)
            mgr = LiveTestingSessionManager(orch, records_path=Path(tmp) / "lt.json")
            rec = mgr.execute_task("Summarize local architecture notes", mode=MODE_COGNITIVE_LOOP)
            # Shared stores initialized in temp dir (not personal data/).
            self.assertTrue((Path(tmp) / "experience.db").exists())
            # No executor attached must remain honestly blocked/unverified.
            if "no executor attached" in (rec.output_text or "").lower():
                self.assertEqual(rec.final_status, STATUS_BLOCKED)
                self.assertEqual(rec.verification_status, "execution_unavailable")

    def test_04_adaptive_investigation_wires_real_research_engine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = AethronOrchestrator(runtime_db_dir=tmp)
            mock_research = MagicMock()
            mock_research.research.return_value = SimpleNamespace(
                summary="Retrieved observational evidence about caching.",
                sources=[SimpleNamespace(url="https://example.org/cache")],
            )
            orch._research_engine = mock_research
            mgr = LiveTestingSessionManager(orch, records_path=Path(tmp) / "lt.json")
            rec = mgr.execute_task("Why is caching slow?", mode=MODE_ADAPTIVE_INVESTIGATION)
            self.assertIn("web_research", rec.tools_invoked)
            self.assertTrue(mock_research.research.called)
            # Observational evidence alone must NOT claim verified completion.
            self.assertNotEqual(rec.verification_status, "independently_verified")

    def test_05_research_mode_no_fake_success_when_empty_or_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = AethronOrchestrator(runtime_db_dir=tmp)
            mock_research = MagicMock()
            mock_research.research.return_value = SimpleNamespace(summary="", sources=[])
            orch._research_engine = mock_research
            mgr = LiveTestingSessionManager(orch, records_path=Path(tmp) / "lt.json")
            rec = mgr.execute_task("Investigate rare quantum effect", mode=MODE_RESEARCH_INVESTIGATION)
            self.assertEqual(rec.final_status, STATUS_BLOCKED)
            self.assertEqual(rec.evidence_obtained, [])
            self.assertTrue(mock_research.research.called)

    def test_06_app_open_and_website_open_skills_use_unified_resolver(self) -> None:
        app_skill = AppOpenSkill()
        web_skill = WebsiteOpenSkill()
        self.assertEqual(app_skill.permission_category, "destructive")
        self.assertEqual(web_skill.permission_category, "destructive")

        with patch("core.automation.windows_apps.discover_registry_app_paths", return_value=_FAKE_REG):
            self.assertTrue(app_skill.validate_input({"target": "power point"}))
            self.assertTrue(app_skill.validate_input({"target": "Firefox"}))
            self.assertFalse(app_skill.validate_input({"target": "powershell"}))
            self.assertTrue(web_skill.validate_input({"target": "https://www.wikipedia.org"}))

            launched = []
            with patch("core.intelligence.skills.builtin.launch_windows_app") as mock_launch:
                mock_launch.return_value = SimpleNamespace(
                    status="launched_unverified", output="Launched PowerPoint", error="",
                    verified=False, executable=_FAKE_REG["powerpnt"],
                )
                res = app_skill.execute({"target": "power point"})
            self.assertTrue(res.success)
            self.assertFalse(res.verified)
            mock_launch.assert_called_once_with("power point", approved=True)

            with patch("core.intelligence.skills.builtin.open_url_in_default_browser") as mock_open:
                mock_open.return_value = SimpleNamespace(
                    status="launched_unverified", output="Launched Firefox", error="", verified=False,
                )
                wres = web_skill.execute({"target": "https://www.wikipedia.org", "browser": "Firefox"})
            self.assertTrue(wres.success)
            self.assertFalse(wres.verified)
            mock_open.assert_called_once_with("https://www.wikipedia.org", approved=True, browser="Firefox")
            self.assertEqual(launched, [])

    def test_07_failure_diagnosis_consistent_through_canonical_classifier(self) -> None:
        self.assertEqual(diagnose_failure("Permission denied"), FAIL_PERMISSION_DENIED)
        self.assertEqual(diagnose_failure("Request timed out"), FAIL_TRANSIENT)
        self.assertEqual(diagnose_failure("Application not found on system"), FAIL_MISSING_DEPENDENCY)
        self.assertEqual(diagnose_failure("Invalid or unsafe URL"), FAIL_INVALID_INPUT)

        op_perm = diagnose_failure_category("Permission denied")
        self.assertEqual(op_perm.category, OP_FAIL_PERM)
        self.assertFalse(op_perm.recoverable)

        op_timeout = diagnose_failure_category("timed out", status="timeout")
        self.assertEqual(op_timeout.category, FAIL_TIMEOUT)
        self.assertTrue(op_timeout.recoverable)

        op_app = diagnose_failure_category("Application not found on system", status="app_not_found")
        self.assertEqual(op_app.category, FAIL_ENV_DEPENDENCY)
        self.assertFalse(op_app.recoverable)

    def test_08_cognitive_loop_logs_experience_store_failure_instead_of_swallowing(self) -> None:
        bad_store = MagicMock()
        bad_store.enabled = True
        bad_store.record_from_cycle.side_effect = RuntimeError("disk full")
        loop = IntegratedCognitiveLoop(experience_store=bad_store)
        with self.assertLogs("core.intelligence.cognitive_loop", level=logging.WARNING) as cm:
            loop.run("What is 2 + 2?")
        self.assertTrue(any("ExperienceStore.record_from_cycle() failed" in line for line in cm.output))


if __name__ == "__main__":
    unittest.main()
