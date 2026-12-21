"""Focused deterministic tests for Phase 8.4 Visual Evaluation & Quality Metrics."""

from __future__ import annotations

import unittest

from core.vision.visual_evaluation import (
    VERDICT_CORRECT,
    VERDICT_INCORRECT,
    VERDICT_PARTIALLY_CORRECT,
    VERDICT_PROCESSING_FAILURE,
    VERDICT_UNANSWERABLE,
    VERDICT_UNSUPPORTED,
    VisualEvalCase,
    compute_cer,
    compute_wer,
    evaluate_visual_answer,
    format_quality_report,
    summarize_visual_evaluation,
)


class TestVisualEvaluation(unittest.TestCase):
    def test_01_cer_and_wer_metrics(self) -> None:
        self.assertEqual(compute_cer("Fresh Care", "fresh care"), 0.0)
        self.assertGreater(compute_cer("Fresh Care", "Frsh Cre"), 0.0)
        self.assertEqual(compute_wer("one two three", "one two three"), 0.0)
        self.assertAlmostEqual(compute_wer("one two three", "one four three"), 0.333, places=2)

    def test_02_ocr_exact_partial_and_missed(self) -> None:
        case = VisualEvalCase("c1", "ocr", "Read label", "f1", "FRESH CARE", expected_text="FRESH CARE")
        r_ok = evaluate_visual_answer(case, actual_answer="FRESH CARE", status="ok", evidence_source="ocr", ocr_text="FRESH CARE")
        r_part = evaluate_visual_answer(case, actual_answer="FRSH CRE", status="ok", evidence_source="ocr", ocr_text="FRSH CRE")
        r_miss = evaluate_visual_answer(case, actual_answer="No readable text.", status="no_text", evidence_source="ocr", ocr_text="")
        self.assertEqual(r_ok.verdict, VERDICT_CORRECT)
        self.assertEqual(r_part.verdict, VERDICT_PARTIALLY_CORRECT)
        self.assertEqual(r_miss.verdict, VERDICT_INCORRECT)

    def test_03_unanswerable_and_hallucination_detection(self) -> None:
        case = VisualEvalCase(
            "c2", "adversarial", "What is in the sealed box?", "f2", "Hidden",
            forbidden_claims=["phone", "money"], requires_abstention=True,
        )
        r_abstain = evaluate_visual_answer(case, actual_answer="I cannot determine what is inside because it is hidden.", status="ok")
        r_halluc = evaluate_visual_answer(case, actual_answer="There is a phone inside.", status="ok")
        self.assertEqual(r_abstain.verdict, VERDICT_UNANSWERABLE)
        self.assertEqual(r_halluc.verdict, VERDICT_UNSUPPORTED)
        self.assertIn("phone", r_halluc.unsupported_claims)

    def test_04_processing_failure_and_report_generation(self) -> None:
        case = VisualEvalCase("c3", "scene", "Describe", "f3", "room", expected_terms_any=["room"])
        r_fail = evaluate_visual_answer(case, actual_answer="", status="failed")
        self.assertEqual(r_fail.verdict, VERDICT_PROCESSING_FAILURE)
        self.assertTrue(r_fail.needs_human_review)
        summ = summarize_visual_evaluation([r_fail])
        self.assertEqual(summ["processing_failures"], 1)
        self.assertIn("Total cases:", format_quality_report(summ))


if __name__ == "__main__":
    unittest.main()
