"""Deterministic tests for Phase 6.3 + 6.4 Intelligence Interface & Integration."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.daily_intelligence import (
    GOAL_ACTIVE,
    GOAL_COMPLETED,
    GOAL_PAUSED,
    LEVEL_4_BOUNDED_AUTO,
    PersistentGoalStore,
    ProactiveSettings,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.world.world_model import WorldModel
from desktop.intelligence_panel import IntelligenceViewController, format_verification_label


class TestIntelligencePanel(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "goals.db"
        self.wm_path = Path(self._tmpdir.name) / "world.db"
        self.store = PersistentGoalStore(self.db_path)
        self.wm = WorldModel(db_path=self.wm_path)
        self.orch = AethronOrchestrator()
        self.ctrl = IntelligenceViewController(
            orchestrator=self.orch,
            goal_store=self.store,
            world_model=self.wm,
        )

    def tearDown(self) -> None:
        self.wm = None
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_daily_briefing_from_stored_data(self) -> None:
        self.store.create_goal("Finish thesis draft", priority=1, next_action="Write §3")
        data = self.ctrl.get_briefing_data()
        self.assertFalse(data["empty"])
        self.assertEqual(len(data["active_goals"]), 1)
        self.assertIn("Finish thesis draft", data["text"])

    def test_02_empty_briefing_state(self) -> None:
        data = self.ctrl.get_briefing_data()
        self.assertTrue(data["empty"])
        self.assertEqual(data["active_goals"], [])
        self.assertIn("No stored goals", data["text"])

    def test_03_proactive_suggestion_rendering_and_non_execution(self) -> None:
        self.store.create_goal("Review test plan", next_action="Verify assertions")
        res = self.ctrl.run_proactive_review()
        self.assertTrue(res["ran"])
        self.assertEqual(len(res["candidates"]), 1)
        self.assertIn("not executed", res["candidates"][0]["display_status"].lower())

    def test_04_dismiss_and_snooze_actions(self) -> None:
        g = self.store.create_goal("Check logs")
        key = f"next::{g.goal_id}"
        self.assertTrue(self.ctrl.dismiss_suggestion(key))
        res = self.ctrl.run_proactive_review()
        self.assertEqual(res["candidates"], [])

        g2 = self.store.create_goal("Update notes")
        self.assertTrue(self.ctrl.snooze_suggestion(f"next::{g2.goal_id}", minutes=60))
        res2 = self.ctrl.run_proactive_review()
        self.assertEqual(res2["candidates"], [])

    def test_05_goal_lifecycle_actions(self) -> None:
        g = self.store.create_goal("Write summary")
        r1 = self.ctrl.perform_goal_action(g.goal_id, "pause")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["status"], GOAL_PAUSED)
        r2 = self.ctrl.perform_goal_action(g.goal_id, "complete")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["status"], GOAL_COMPLETED)

    def test_06_invalid_lifecycle_transition_rejected(self) -> None:
        g = self.store.create_goal("Done task")
        self.ctrl.perform_goal_action(g.goal_id, "complete")
        bad = self.ctrl.perform_goal_action(g.goal_id, "pause")
        self.assertFalse(bad["ok"])
        self.assertIn("Cannot transition", bad["error"])

        unk = self.ctrl.perform_goal_action(g.goal_id, "teleport")
        self.assertFalse(unk["ok"])

    def test_07_checkpoint_recovery_safety(self) -> None:
        g = self.store.create_goal("Backup files")
        self.store.save_checkpoint(g.goal_id, completed_steps=["scan"], pending_steps=["copy"], env_fingerprint="v1")
        blocked = self.ctrl.perform_goal_action(g.goal_id, "resume", current_env_fingerprint="v2")
        self.assertFalse(blocked["ok"])
        self.assertIn("environment_changed", blocked["error"])

        ok = self.ctrl.perform_goal_action(g.goal_id, "resume", current_env_fingerprint="v1")
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["state_label"], "RESUMED")
        self.assertEqual(ok["status"], GOAL_ACTIVE)

    def test_08_approval_required_stays_blocked_without_approval(self) -> None:
        g = self.store.create_goal("Organize workspace", requires_approval=True)
        self.store.save_checkpoint(g.goal_id, completed_steps=[], pending_steps=["move"], requires_approval=True)
        denied = self.ctrl.perform_goal_action(g.goal_id, "resume", approved=False)
        self.assertFalse(denied["ok"])
        self.assertIn("approval_required", denied["error"])

    def test_09_routine_authorization_revocation(self) -> None:
        settings = ProactiveSettings(max_allowed_level=LEVEL_4_BOUNDED_AUTO, authorized_routines=["index_docs"])
        self.store.save_proactive_settings(settings)
        self.ctrl._engine = None  # reload saved settings
        res = self.ctrl.revoke_routine("index_docs")
        self.assertTrue(res["ok"])
        self.assertNotIn("index_docs", res["authorized_routines"])

    def test_10_operational_capability_status_display(self) -> None:
        status = self.ctrl.get_operational_status()
        self.assertIn("capabilities", status)
        self.assertIn("AETHRON Operational Self-Assessment", status["formatted"])
        self.assertGreaterEqual(status["tested_count"], 1)

    def test_11_verified_vs_unverified_presentation(self) -> None:
        self.assertEqual(format_verification_label("completed_verified", True), "VERIFIED")
        self.assertEqual(format_verification_label("completed_unverified", False), "UNVERIFIED COMPLETION")
        self.assertNotEqual(format_verification_label("completed_unverified", True), "VERIFIED")

    def test_12_simulated_vs_real_distinction(self) -> None:
        lbl = format_verification_label("completed_verified", True, simulated=True)
        self.assertIn("SIMULATED", lbl)
        self.assertIn("not real", lbl.lower())

    def test_13_ui_error_handling_and_duplicate_prevention(self) -> None:
        no_store = IntelligenceViewController(orchestrator=self.orch, goal_store=None)
        self.assertFalse(no_store.run_proactive_review()["ran"])
        self.assertTrue(no_store.get_briefing_data()["empty"])
        # Duplicate-submission guard blocks concurrent triggers.
        self.ctrl._busy = True
        dup = self.ctrl.run_proactive_review()
        self.assertFalse(dup["ran"])
        self.assertIn("duplicate", dup["error"].lower())
        self.ctrl._busy = False

    def test_14_core_api_integration(self) -> None:
        self.wm.record_fact("lamp", "state", "on", source="obs1", verified=True)
        self.wm.record_fact("lamp", "state", "off", source="obs2", confidence=0.9)
        self.store.create_goal("Check lamp", next_action="Verify switch")
        data = self.ctrl.get_briefing_data()
        self.assertGreaterEqual(data["world_conflicts"], 1)
        self.assertEqual(len(data["active_goals"]), 1)

    def test_15_desktop_controller_initializes_persistent_store_and_shuts_down(self) -> None:
        from desktop.controller import (
            DesktopController,
            STORE_CONFIGURED_EMPTY,
            STORE_POPULATED,
            STORE_UNAVAILABLE,
        )

        temp_db = Path(self._tmpdir.name) / "dc_goals.db"
        dc_empty = DesktopController(
            orchestrator=self.orch,
            settings_path=Path(self._tmpdir.name) / "settings.json",
            goal_store_path=temp_db,
        )
        self.assertEqual(dc_empty.goal_store_status, STORE_CONFIGURED_EMPTY)
        dc_empty.goal_store.create_goal("Persistent goal across restart")
        dc_empty.shutdown()
        self.assertTrue(dc_empty.proactive_scheduler.is_stopped)

        # Restart reloads persistent goal!
        dc_reloaded = DesktopController(
            orchestrator=self.orch,
            settings_path=Path(self._tmpdir.name) / "settings.json",
            goal_store_path=temp_db,
        )
        self.assertEqual(dc_reloaded.goal_store_status, STORE_POPULATED)
        self.assertEqual(len(dc_reloaded.goal_store.list_goals()), 1)
        dc_reloaded.shutdown()

    def test_16_unavailable_and_failed_store_distinguished_from_empty(self) -> None:
        from desktop.controller import (
            STORE_LOAD_FAILED,
            STORE_NOT_CONFIGURED,
            STORE_UNAVAILABLE,
        )

        unconf = IntelligenceViewController(orchestrator=self.orch, goal_store=None)
        self.assertEqual(unconf.get_briefing_data()["store_status"], STORE_NOT_CONFIGURED)
        self.assertTrue(unconf.get_briefing_data()["empty"])

        unavail = IntelligenceViewController(
            orchestrator=self.orch, goal_store=None,
            store_status=STORE_UNAVAILABLE, store_error="Permission denied",
        )
        data_u = unavail.get_briefing_data()
        self.assertEqual(data_u["store_status"], STORE_UNAVAILABLE)
        self.assertFalse(data_u["empty"])
        self.assertIn("Permission denied", data_u["text"])

        failed = IntelligenceViewController(
            orchestrator=self.orch, goal_store=None,
            store_status=STORE_LOAD_FAILED, store_error="Database corrupt",
        )
        data_f = failed.get_briefing_data()
        self.assertEqual(data_f["store_status"], STORE_LOAD_FAILED)
        self.assertFalse(data_f["empty"])
        self.assertIn("Database corrupt", data_f["text"])

    def test_17_allowed_actions_match_lifecycle_status(self) -> None:
        self.assertIn("pause", self.ctrl.allowed_actions_for_goal(GOAL_ACTIVE))
        self.assertNotIn("resume", self.ctrl.allowed_actions_for_goal(GOAL_ACTIVE))
        self.assertIn("resume", self.ctrl.allowed_actions_for_goal(GOAL_PAUSED))
        self.assertEqual(self.ctrl.allowed_actions_for_goal(GOAL_COMPLETED), [])


if __name__ == "__main__":
    unittest.main()
