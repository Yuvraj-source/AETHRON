"""Deterministic tests for Phase 7.1 Prediction Error Learning Prototype."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.benchmarking import BenchmarkCase, BenchmarkSuiteSpec, VERDICT_DEMONSTRATED
from core.intelligence.prediction_error_learning import (
    CandidateLesson,
    ERR_AMBIGUOUS,
    ERR_CONFIDENCE_MISMATCH,
    ERR_MATCH,
    ERR_MISSING_STATE,
    ERR_UNEXPECTED_FAILURE,
    ERR_UNEXPECTED_SUCCESS,
    ERR_VERIFICATION_MISMATCH,
    PELessonStatus,
    PredictionErrorStore,
    PredictionRecord,
    evaluate_prediction_error,
    generate_candidate_lesson,
    retrieve_applicable_lessons,
    run_pel_benchmark_comparison,
)


class TestPredictionErrorLearning(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "pel.db"
        self.store = PredictionErrorStore(self.db_path)

    def tearDown(self) -> None:
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_prediction_validation_and_never_fact(self) -> None:
        p = PredictionRecord("p1", "file_save_task", "completed_verified", confidence=0.8)
        self.assertIsNone(p.validate())
        self.assertFalse(p.is_fact)

        bad_fact = PredictionRecord("p2", "t", "ok", is_fact=True)
        self.assertIsNotNone(bad_fact.validate())
        bad_conf = PredictionRecord("p3", "t", "ok", confidence=1.5)
        self.assertIsNotNone(bad_conf.validate())

    def test_02_match_unexpected_success_and_failure(self) -> None:
        p_ok = PredictionRecord("p1", "task_a", "completed_verified", confidence=0.8)
        self.assertEqual(evaluate_prediction_error(p_ok, observed_outcome="completed_verified", observed_verified=True).error_type, ERR_MATCH)
        self.assertEqual(evaluate_prediction_error(p_ok, observed_outcome="failed", observed_verified=False).error_type, ERR_UNEXPECTED_FAILURE)

        p_fail = PredictionRecord("p2", "task_b", "failed", confidence=0.7)
        self.assertEqual(evaluate_prediction_error(p_fail, observed_outcome="completed_verified", observed_verified=True).error_type, ERR_UNEXPECTED_SUCCESS)

    def test_03_missing_state_verification_and_confidence_mismatch(self) -> None:
        p_state = PredictionRecord("p1", "write_file", "completed_verified", predicted_state_changes=["file_exists"])
        self.assertEqual(evaluate_prediction_error(p_state, observed_outcome="completed_verified", observed_verified=True, observed_state_changes=[]).error_type, ERR_MISSING_STATE)

        p_ver = PredictionRecord("p2", "draft_report", "completed_verified", confidence=0.9)
        self.assertEqual(evaluate_prediction_error(p_ver, observed_outcome="completed_unverified", observed_verified=False).error_type, ERR_VERIFICATION_MISMATCH)
        self.assertEqual(evaluate_prediction_error(p_ver, observed_outcome="completed", observed_verified=False).error_type, ERR_CONFIDENCE_MISMATCH)

    def test_04_ambiguous_or_invalid_observation_never_fabricates_error(self) -> None:
        p = PredictionRecord("p1", "task_x", "completed_verified")
        e1 = evaluate_prediction_error(p, observed_outcome=None, evidence_available=False)
        self.assertEqual(e1.error_type, ERR_AMBIGUOUS)
        self.assertIsNone(generate_candidate_lesson(e1))

    def test_05_candidate_lesson_generation_is_conservative(self) -> None:
        p = PredictionRecord("p1", "file_read_check", "completed_verified", simulated=True)
        err = evaluate_prediction_error(p, observed_outcome="failed", observed_simulated=True)
        les = generate_candidate_lesson(err, context_tags=["file_read_check"])
        self.assertIsNotNone(les)
        self.assertEqual(les.status, PELessonStatus.CANDIDATE)
        self.assertLessEqual(les.confidence, 0.40)
        self.assertTrue(les.simulated_source)
        self.assertIn(p.prediction_id, les.evidence_refs)

    def test_06_contextual_retrieval_and_contradictions(self) -> None:
        l1 = CandidateLesson("l1", "e1", "a", "d", "verify file exists before read", ["file", "read"], [], 0.35, ["e1"], "verify", "test", polarity="avoid")
        l2 = CandidateLesson("l2", "e2", "a", "d", "prefer direct file read", ["file", "read"], [], 0.35, ["e2"], "prefer", "test", polarity="prefer")
        res = retrieve_applicable_lessons("read local file safely", [l1, l2])
        self.assertEqual(res["retrieval_method"], "lexical_context")
        self.assertEqual(len(res["lessons"]), 2)
        self.assertTrue(res["contradictions"])

        # Irrelevant query retrieves nothing.
        self.assertEqual(retrieve_applicable_lessons("water kitchen plant", [l1])["lessons"], [])

    def test_07_simulated_excluded_when_live_only(self) -> None:
        l_sim = CandidateLesson("ls", "es", "a", "d", "verify file read", ["file", "read"], [], 0.35, ["es"], "verify", "test", simulated_source=True)
        res = retrieve_applicable_lessons("read file", [l_sim], include_simulated=False)
        self.assertEqual(res["lessons"], [])

    def test_08_persistence_and_disabled_mode(self) -> None:
        p = PredictionRecord("p1", "save_doc", "completed_verified")
        e = evaluate_prediction_error(p, observed_outcome="failed")
        l = generate_candidate_lesson(e, context_tags=["save_doc"])
        self.assertTrue(self.store.save_prediction(p))
        self.assertTrue(self.store.save_error(e))
        self.assertTrue(self.store.save_lesson(l))
        self.assertEqual(len(self.store.list_lessons()), 1)

        off = PredictionErrorStore(self.db_path, enabled=False)
        self.assertFalse(off.save_prediction(p))
        self.assertEqual(off.list_lessons(), [])

    def test_09_benchmark_comparison_with_held_out_cases(self) -> None:
        p = PredictionRecord("p1", "file_verify", "completed_verified")
        e = evaluate_prediction_error(p, observed_outcome="completed_unverified")
        les = generate_candidate_lesson(e, context_tags=["verify", "file", "report"])
        suite = BenchmarkSuiteSpec(
            suite_id="pel_bench_v1",
            version=1,
            description="PEL comparison",
            execution_mode="mocked",
            min_held_out=3,
            cases=[
                BenchmarkCase("h1", "verification", "verify file report alpha", split="held_out"),
                BenchmarkCase("h2", "efficiency", "verify file report beta", split="held_out"),
                BenchmarkCase("h3", "recovery", "verify file report gamma", split="held_out"),
            ],
        )
        rep = run_pel_benchmark_comparison(
            suite,
            lessons=[les],
            executor_fn=lambda strat, case, ctx: {
                "verified": bool(ctx["lesson_ids"]) if strat == "pel_experimental" else False,
            },
        )
        self.assertEqual(rep.verdict, VERDICT_DEMONSTRATED)
        self.assertTrue(rep.requires_human_approval)


if __name__ == "__main__":
    unittest.main()
