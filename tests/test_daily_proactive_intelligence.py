"""Deterministic tests for Phase 6.1 + 6.2 Persistent Daily & Proactive Intelligence."""

from __future__ import annotations

import gc
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.intelligence.daily_intelligence import (
    GOAL_ACTIVE,
    GOAL_BLOCKED,
    GOAL_CANCELLED,
    GOAL_COMPLETED,
    GOAL_PAUSED,
    GOAL_WAITING,
    LEVEL_1_PREPARE,
    LEVEL_2_SUGGEST,
    LEVEL_3_APPROVAL,
    LEVEL_4_BOUNDED_AUTO,
    PersistentGoalStore,
    ProactiveCandidate,
    ProactiveEngine,
    ProactiveScheduler,
    ProactiveSettings,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.world.world_model import WorldModel


class TestDailyProactiveIntelligence(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "goals.db"
        self.wm_path = Path(self._tmpdir.name) / "world.db"
        self.store = PersistentGoalStore(self.db_path)

    def tearDown(self) -> None:
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_goal_persistence_across_restarts(self) -> None:
        g = self.store.create_goal("Finish lab report", horizon="short_term", priority=1, next_action="Draft intro")
        self.store.record_step_completed(g.goal_id, "collect_data", next_action="Draft intro")
        reopened = PersistentGoalStore(self.db_path)
        loaded = reopened.get_goal(g.goal_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.title, "Finish lab report")
        self.assertEqual(loaded.completed_steps, ["collect_data"])
        self.assertEqual(loaded.priority, 1)

    def test_02_goal_state_transitions_and_validation(self) -> None:
        g = self.store.create_goal("Prepare presentation")
        self.store.update_goal_status(g.goal_id, GOAL_PAUSED)
        self.assertEqual(self.store.get_goal(g.goal_id).status, GOAL_PAUSED)
        self.store.update_goal_status(g.goal_id, GOAL_BLOCKED, blocker="Missing slides")
        self.assertEqual(self.store.get_goal(g.goal_id).blocker, "Missing slides")
        with self.assertRaises(ValueError):
            self.store.update_goal_status(g.goal_id, "invented_status")

    def test_03_checkpoint_resume_and_env_change_guard(self) -> None:
        g = self.store.create_goal("Backup project notes")
        self.store.save_checkpoint(
            g.goal_id,
            completed_steps=["scan"],
            pending_steps=["copy"],
            env_fingerprint="env_v1",
        )
        ok = self.store.can_resume_safely(g.goal_id, current_env_fingerprint="env_v1")
        self.assertTrue(ok["resumable"])
        self.assertEqual(ok["checkpoint"]["completed_steps"], ["scan"])

        changed = self.store.can_resume_safely(g.goal_id, current_env_fingerprint="env_v2")
        self.assertFalse(changed["resumable"])
        self.assertEqual(changed["reason"], "environment_changed")

    def test_04_approval_gated_and_cancelled_goals_never_auto_resume(self) -> None:
        g_app = self.store.create_goal("Organize downloads", requires_approval=True)
        self.store.save_checkpoint(g_app.goal_id, completed_steps=["preview"], pending_steps=["move"], requires_approval=True)
        self.assertFalse(self.store.can_resume_safely(g_app.goal_id, approved=False)["resumable"])
        self.assertTrue(self.store.can_resume_safely(g_app.goal_id, approved=True)["resumable"])

        g_can = self.store.create_goal("Old task")
        self.store.save_checkpoint(g_can.goal_id, completed_steps=[], pending_steps=["run"])
        self.store.update_goal_status(g_can.goal_id, GOAL_CANCELLED)
        self.assertFalse(self.store.can_resume_safely(g_can.goal_id)["resumable"])

    def test_05_session_continuity_snapshot(self) -> None:
        wm = WorldModel(db_path=self.wm_path)
        wm.record_fact("router", "state", "on", source="obs", verified=True)
        wm.record_fact("router", "state", "off", source="obs2", confidence=0.9)
        g = self.store.create_goal("Fix router config")
        self.store.save_checkpoint(g.goal_id, completed_steps=["inspect"], pending_steps=["patch"])
        snap = self.store.get_session_continuity_snapshot(world_model=wm)
        self.assertEqual(snap["active_goal_count"], 1)
        self.assertEqual(len(snap["resumable_goals"]), 1)
        self.assertGreaterEqual(snap["world_conflicts"], 1)
        wm = None

    def test_06_daily_briefing_grounded_no_fabrication(self) -> None:
        now = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
        self.store.create_goal("Submit thesis", priority=1, deadline=(now + timedelta(days=2)).isoformat(), next_action="Proofread")
        g_done = self.store.create_goal("Buy USB cable")
        self.store.update_goal_status(g_done.goal_id, GOAL_COMPLETED)
        g_blk = self.store.create_goal("Deploy build")
        self.store.update_goal_status(g_blk.goal_id, GOAL_BLOCKED, blocker="No API quota")
        brief = self.store.generate_daily_briefing(now_utc=now)
        self.assertEqual(len(brief.active_goals), 1)
        self.assertEqual(len(brief.recently_completed), 1)
        self.assertEqual(len(brief.blocked_or_overdue), 1)
        self.assertEqual(len(brief.upcoming_deadlines), 1)
        self.assertIn("Submit thesis", brief.format_text())
        # Empty store produces zero fabricated goals/deadlines.
        empty = PersistentGoalStore(Path(self._tmpdir.name) / "empty.db").generate_daily_briefing(now_utc=now)
        self.assertEqual(empty.active_goals, [])
        self.assertEqual(empty.upcoming_deadlines, [])

    def test_07_proactive_detection_scoring_and_dismiss_snooze(self) -> None:
        now = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
        g1 = self.store.create_goal("Review safety doc", priority=1, deadline=(now + timedelta(hours=12)).isoformat(), next_action="Check §2")
        g2 = self.store.create_goal("Clean desktop", priority=3)
        eng = ProactiveEngine(self.store)
        cands = eng.detect_candidates(now_utc=now)
        self.assertGreaterEqual(len(cands), 2)
        self.assertEqual(cands[0].goal_id, g1.goal_id)

        eng.dismiss(f"next::{g2.goal_id}")
        eng.snooze(f"next::{g1.goal_id}", minutes=60, now_utc=now)
        kept = eng.filter_and_throttle(cands, now_utc=now)
        self.assertEqual(kept, [])
        # After snooze expires, g1 reappears; g2 stays dismissed.
        later = now + timedelta(minutes=90)
        kept_later = eng.filter_and_throttle(cands, now_utc=later)
        self.assertEqual([c.goal_id for c in kept_later], [g1.goal_id])

    def test_08_quiet_hours_and_cooldown_throttling(self) -> None:
        now = datetime(2026, 12, 21, 23, 0, tzinfo=timezone.utc)
        settings = ProactiveSettings(quiet_hours_start=22, quiet_hours_end=6, min_cooldown_seconds=600)
        self.store.create_goal("Morning check", next_action="Open report")
        eng = ProactiveEngine(self.store, settings=settings)
        cands = eng.detect_candidates(now_utc=now)
        self.assertEqual(eng.filter_and_throttle(cands, now_utc=now), [])

        day = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
        self.assertEqual(len(eng.filter_and_throttle(cands, now_utc=day)), 1)
        # Immediate repeat blocked by cooldown.
        self.assertEqual(eng.filter_and_throttle(cands, now_utc=day + timedelta(seconds=60)), [])

    def test_09_action_levels_approval_and_revocation(self) -> None:
        settings = ProactiveSettings(max_allowed_level=LEVEL_4_BOUNDED_AUTO, authorized_routines=["nightly_index"])
        self.store.save_proactive_settings(settings)
        eng = ProactiveEngine(self.store, settings=settings)

        c3 = ProactiveCandidate("k3", None, "Move files", "Needs approval", "review", LEVEL_3_APPROVAL, 0.8, 0.8, 0.8, 0.5, requires_approval=True)
        self.assertEqual(eng.execute_candidate(c3, approved=False)["status"], "approval_required")
        self.assertEqual(eng.execute_candidate(c3, approved=True, executor_fn=lambda c: {"status": "completed", "verified": True})["status"], "completed")

        c4 = ProactiveCandidate("k4", None, "Index notes", "Authorized routine", "routine", LEVEL_4_BOUNDED_AUTO, 0.8, 0.8, 0.8, 0.5, reversible=True)
        self.assertEqual(eng.execute_candidate(c4, routine_id="nightly_index", executor_fn=lambda c: {"status": "completed", "verified": True})["status"], "completed")
        eng.revoke_routine("nightly_index")
        self.assertEqual(eng.execute_candidate(c4, routine_id="nightly_index")["status"], "unauthorized")
        self.assertGreaterEqual(len(self.store.list_audit_log()), 3)

    def test_10_scheduler_shutdown_and_orchestrator_integration(self) -> None:
        self.store.create_goal("Verify backups", next_action="Check folder")
        orch = AethronOrchestrator()
        brief = orch.get_daily_briefing(self.store)
        self.assertEqual(len(brief.active_goals), 1)
        rev = orch.run_proactive_review(self.store, trigger_source="startup_review")
        self.assertTrue(rev["ran"])
        self.assertFalse(rev["background_daemon"])

        sched = ProactiveScheduler(ProactiveEngine(self.store))
        sched.stop()
        self.assertFalse(sched.trigger("goal_review")["ran"])


if __name__ == "__main__":
    unittest.main()
