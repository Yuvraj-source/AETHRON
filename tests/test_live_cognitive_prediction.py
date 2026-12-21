"""Deterministic tests for Phase 7.2 Live Cognitive Prediction & Learning Integration."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.cognitive_loop import (
    IntegratedCognitiveLoop,
    OUTCOME_APPROVAL_REQUIRED,
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETED_UNVERIFIED,
    OUTCOME_COMPLETED_VERIFIED,
    format_trace_summary,
)
from core.intelligence.prediction_error_learning import (
    CandidateLesson,
    ERR_AMBIGUOUS,
    ERR_MATCH,
    ERR_VERIFICATION_MISMATCH,
    PELessonStatus,
    PredictionErrorStore,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.world.world_model import WorldModel
from desktop.intelligence_panel import IntelligenceViewController


class TestLiveCognitivePrediction(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "pel.db"
        self.wm_path = Path(self._tmpdir.name) / "wm.db"
        self.pel = PredictionErrorStore(self.db_path)
        self.wm = WorldModel(db_path=self.wm_path)

    def tearDown(self) -> None:
        self.wm = None
        self.pel = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_prediction_recorded_before_execution(self) -> None:
        saw_pred = {"before": False}
        loop = IntegratedCognitiveLoop(world_model=self.wm, prediction_error_store=self.pel)

        def exec_fn(spec, ctx):
            saw_pred["before"] = (loop._active_prediction is not None)
            return {"status": "completed", "verified": True, "summary": "Verified."}

        rec = loop.run("Summarize my notes", executor_fn=exec_fn)
        self.assertTrue(saw_pred["before"])
        self.assertIsNotNone(rec.prediction_record)
        self.assertFalse(rec.prediction_record["is_fact"])
        self.assertEqual(rec.prediction_error["error_type"], ERR_MATCH)
        stages = [t["stage"] for t in rec.transitions]
        self.assertIn("pre_execution_prediction", stages)
        self.assertLess(stages.index("pre_execution_prediction"), stages.index("verification"))

    def test_02_unverified_completion_triggers_verification_mismatch_and_lesson(self) -> None:
        loop = IntegratedCognitiveLoop(world_model=self.wm, prediction_error_store=self.pel)
        rec = loop.run(
            "Summarize quarterly notes",
            executor_fn=lambda s, c: {"status": "completed", "verified": False, "summary": "Unverified draft."},
        )
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_UNVERIFIED)
        self.assertEqual(rec.prediction_error["error_type"], ERR_VERIFICATION_MISMATCH)
        self.assertIsNotNone(rec.pel_candidate_lesson)
        self.assertEqual(rec.pel_candidate_lesson["status"], PELessonStatus.CANDIDATE.value)
        summary = self.pel.get_summary()
        self.assertEqual(summary["predictions"], 1)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["candidate_lessons"], 1)

    def test_03_lesson_retrieved_and_passed_to_subsequent_execution(self) -> None:
        loop = IntegratedCognitiveLoop(world_model=self.wm, prediction_error_store=self.pel)
        loop.run(
            "Summarize quarterly notes",
            executor_fn=lambda s, c: {"status": "completed", "verified": False, "summary": "Draft."},
        )
        captured = {}

        def second_exec(spec, ctx):
            captured["pel_lessons"] = ctx.get("pel_lessons", [])
            return {"status": "completed", "verified": True, "summary": "Checked."}

        rec2 = loop.run("Summarize quarterly notes again", executor_fn=second_exec)
        self.assertTrue(rec2.pel_lessons_used)
        self.assertTrue(captured["pel_lessons"])
        self.assertIn("Prediction Error:", format_trace_summary(rec2))

    def test_04_contradictory_lessons_flagged_visibly(self) -> None:
        self.pel.save_lesson(CandidateLesson("l1", "e1", "a", "d", "avoid direct summary", ["summarize", "notes"], [], 0.35, ["e1"], "avoid", "test", polarity="avoid"))
        self.pel.save_lesson(CandidateLesson("l2", "e2", "a", "d", "prefer direct summary", ["summarize", "notes"], [], 0.35, ["e2"], "prefer", "test", polarity="prefer"))
        loop = IntegratedCognitiveLoop(world_model=self.wm, prediction_error_store=self.pel)
        rec = loop.run(
            "Summarize notes",
            executor_fn=lambda s, c: {"status": "completed", "verified": True, "summary": "Ok."},
        )
        self.assertTrue(rec.pel_contradictions)

    def test_05_simulated_vs_live_flag_preserved(self) -> None:
        loop = IntegratedCognitiveLoop(world_model=self.wm, prediction_error_store=self.pel)
        rec = loop.run(
            "Summarize notes",
            use_shadow_world=True,
            executor_fn=lambda s, c: {"status": "completed", "verified": True, "summary": "Ok."},
        )
        self.assertTrue(rec.prediction_record["simulated"])
        self.assertTrue(rec.prediction_error["simulated_prediction"])

    def test_06_safety_and_approval_preserved(self) -> None:
        loop = IntegratedCognitiveLoop(world_model=self.wm, prediction_error_store=self.pel)
        rec = loop.run("Organize my download files")
        self.assertEqual(rec.final_outcome, OUTCOME_APPROVAL_REQUIRED)
        self.assertIsNone(rec.prediction_record)

    def test_07_disabled_pel_store_does_not_block_execution(self) -> None:
        off = PredictionErrorStore(self.db_path, enabled=False)
        loop = IntegratedCognitiveLoop(world_model=self.wm, prediction_error_store=off)
        rec = loop.run(
            "Summarize notes",
            executor_fn=lambda s, c: {"status": "completed", "verified": True, "summary": "Ok."},
        )
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_VERIFIED)
        self.assertIsNone(rec.prediction_record)
        self.assertFalse(off.get_summary()["enabled"])

    def test_08_orchestrator_and_ui_visibility(self) -> None:
        orch = AethronOrchestrator()
        rec = orch.run_cognitive_loop(
            "Summarize notes",
            world_model=self.wm,
            prediction_error_store=self.pel,
            executor_fn=lambda s, c: {"status": "completed", "verified": True, "summary": "Done."},
        )
        self.assertEqual(rec.final_outcome, OUTCOME_COMPLETED_VERIFIED)
        ctrl = IntelligenceViewController(pel_store=self.pel)
        s = ctrl.get_pel_summary()
        self.assertTrue(s["enabled"])
        self.assertEqual(s["predictions"], 1)
        self.assertEqual(s["mechanism_version"], "pel_v1")


if __name__ == "__main__":
    unittest.main()
