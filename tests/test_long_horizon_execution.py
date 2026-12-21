"""Focused regression tests for Phase 9.1 Long-Horizon Autonomous Execution."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from core.intelligence.long_horizon import (
    LongHorizonCheckpoint,
    LongHorizonGoalRunner,
    LongHorizonLimits,
    LongHorizonStep,
    STATUS_APPROVAL_REQUIRED,
    STATUS_CANCELLED,
    STATUS_COMPLETED_UNVERIFIED,
    STATUS_COMPLETED_VERIFIED,
    STATUS_FAILED,
)


class TestLongHorizonExecution(unittest.TestCase):
    def test_01_multistep_filesystem_with_independent_goal_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.txt"
            runner = LongHorizonGoalRunner()
            cp = runner.run(
                "g1", "Create verified report",
                [
                    LongHorizonStep("s1", "Prepare", lambda ctx: {"output": "payload", "verified": True}),
                    LongHorizonStep(
                        "s2", "Write",
                        lambda ctx: (target.write_text(ctx["s1"], encoding="utf-8"), {"output": str(target), "verified": True})[1],
                        depends_on=["s1"],
                        verify_fn=lambda out: target.is_file() and target.read_text(encoding="utf-8") == "payload",
                    ),
                ],
                checkpoint_path=Path(tmp) / "cp.json",
                goal_verifier_fn=lambda st: (target.exists(), "file_exists_on_disk"),
            )
            self.assertEqual(cp.final_status, STATUS_COMPLETED_VERIFIED)
            self.assertTrue(cp.goal_verified)
            loaded = LongHorizonCheckpoint.load(Path(tmp) / "cp.json")
            self.assertEqual(loaded.goal_id, "g1")

    def test_02_resume_skips_completed_and_preserves_unverified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = {"s1": 0}
            cp_path = Path(tmp) / "cp.json"
            runner = LongHorizonGoalRunner()
            p1 = runner.run(
                "g2", "Resume test",
                [
                    LongHorizonStep("s1", "Unverified step", lambda c: (calls.__setitem__("s1", calls["s1"] + 1), {"output": "a", "verified": False})[1]),
                    LongHorizonStep("s2", "Fail once", lambda c: {"status": "failed", "error": "timeout"}, depends_on=["s1"], max_retries=0),
                ],
                checkpoint_path=cp_path,
            )
            self.assertEqual(p1.final_status, STATUS_FAILED)
            p2 = runner.run(
                "g2", "Resume test",
                [
                    LongHorizonStep("s1", "Unverified step", lambda c: (calls.__setitem__("s1", calls["s1"] + 1), {"output": "a", "verified": True})[1]),
                    LongHorizonStep("s2", "Now succeeds", lambda c: {"output": "b", "verified": True}, depends_on=["s1"]),
                ],
                checkpoint=LongHorizonCheckpoint.load(cp_path),
            )
            self.assertEqual(calls["s1"], 1)
            self.assertIn("s1", p2.skipped_on_resume)
            # s1 must remain unverified across resume — never silently upgraded!
            self.assertFalse(p2.steps["s1"].verified)
            self.assertEqual(p2.final_status, STATUS_COMPLETED_UNVERIFIED)

    def test_03_dynamic_replanning_recovers_failed_step(self) -> None:
        runner = LongHorizonGoalRunner(LongHorizonLimits(max_plan_revisions=1))

        def replan(failed_id, state):
            return [
                LongHorizonStep("s1", "Primary", lambda c: {"output": "ok", "verified": True}),
                LongHorizonStep("s2_alt", "Fallback", lambda c: {"output": "alt_ok", "verified": True}, depends_on=["s1"]),
            ]

        cp = runner.run(
            "g3", "Replan test",
            [
                LongHorizonStep("s1", "Primary", lambda c: {"output": "ok", "verified": True}),
                LongHorizonStep("s2", "Broken", lambda c: {"status": "failed", "error": "tool missing"}, depends_on=["s1"], max_retries=0),
            ],
            replan_fn=replan,
        )
        self.assertEqual(cp.final_status, STATUS_COMPLETED_VERIFIED)
        self.assertEqual(cp.revisions_made, 1)
        self.assertEqual(cp.plan_version, 2)

    def test_04_approval_gate_and_cancellation(self) -> None:
        runner = LongHorizonGoalRunner()
        p_app = runner.run("g4", "Modify system", [LongHorizonStep("s1", "Delete", lambda c: {"output": "ok"}, requires_approval=True)])
        self.assertEqual(p_app.final_status, STATUS_APPROVAL_REQUIRED)

        ev = threading.Event()
        ev.set()
        p_can = runner.run("g5", "Cancel test", [LongHorizonStep("s1", "Work", lambda c: {"output": "ok"})], cancel_event=ev)
        self.assertEqual(p_can.final_status, STATUS_CANCELLED)

    def test_05_steps_complete_but_goal_verification_fails(self) -> None:
        runner = LongHorizonGoalRunner()
        cp = runner.run(
            "g6", "Goal verify distinction",
            [LongHorizonStep("s1", "Step ok", lambda c: {"output": "partial", "verified": True})],
            goal_verifier_fn=lambda st: (False, "original_requirement_not_met"),
        )
        self.assertEqual(cp.final_status, STATUS_COMPLETED_UNVERIFIED)
        self.assertFalse(cp.goal_verified)

    def test_06_stale_checkpoint_detected(self) -> None:
        old = LongHorizonCheckpoint("g7", "Stale test", plan_version=1)
        runner = LongHorizonGoalRunner()
        cp = runner.run(
            "g7", "Stale test",
            [LongHorizonStep("s1", "Run", lambda c: {"output": "ok", "verified": True})],
            plan_version=3,
            checkpoint=old,
        )
        self.assertEqual(cp.plan_version, 3)
        self.assertTrue(any(e.get("event") == "stale_checkpoint_detected" for e in cp.trace))


if __name__ == "__main__":
    unittest.main()
