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

    def test_05_linebreaks_and_whitespace_normalized_without_hiding_wrong_digits(self) -> None:
        case = VisualEvalCase(
            "c5", "ocr", "Read label", "f5", "FRESH CARE LOTION EXP 2027-08",
            expected_text="FRESH CARE LOTION EXP 2027-08",
            critical_fields=["2027-08"],
        )
        r_nl = evaluate_visual_answer(
            case, actual_answer="FRESH CARE LOTION\nEXP  2027-08", status="ok",
            evidence_source="ocr", ocr_text="FRESH CARE LOTION\nEXP  2027-08",
        )
        self.assertEqual(r_nl.verdict, VERDICT_CORRECT)
        self.assertTrue(r_nl.normalized_ocr_match)

        r_bad_date = evaluate_visual_answer(
            case, actual_answer="FRESH CARE LOTION EXP 2027-09", status="ok",
            evidence_source="ocr", ocr_text="FRESH CARE LOTION EXP 2027-09",
        )
        self.assertEqual(r_bad_date.verdict, VERDICT_INCORRECT)
        self.assertIn("2027-08", r_bad_date.critical_fields_missing)

    def test_06_missing_critical_field_and_relationship_mismatch_fail(self) -> None:
        ocr_case = VisualEvalCase("c6", "ocr", "Read", "f6", "EXP", expected_text="BATCH 99 EXP 2026", critical_fields=["99", "2026"])
        r_miss = evaluate_visual_answer(ocr_case, actual_answer="BATCH 99", status="ok", evidence_source="ocr", ocr_text="BATCH 99")
        self.assertEqual(r_miss.verdict, VERDICT_INCORRECT)
        self.assertIn("2026", r_miss.critical_fields_missing)

        rel_case = VisualEvalCase("c7", "spatial", "Where?", "f7", "red circle on left", expected_relationships=["red circle on left"])
        r_rel = evaluate_visual_answer(rel_case, actual_answer="The red circle is on the right.", status="ok", evidence_source="moondream")
        self.assertEqual(r_rel.verdict, VERDICT_INCORRECT)
        self.assertEqual(r_rel.failure_category, "relationship_mismatch")

    def test_07_real_image_manifest_loader(self) -> None:
        import json
        import tempfile
        from pathlib import Path
        from core.vision.visual_evaluation import load_real_image_manifest

        with tempfile.TemporaryDirectory() as tmp:
            mf = Path(tmp) / "manifest.json"
            mf.write_text(json.dumps([{
                "case_id": "real_01",
                "image_path": "bottle.jpg",
                "question": "Read the expiry date",
                "expected_summary": "EXP 2027-08",
                "critical_fields": ["2027-08"],
            }]), encoding="utf-8")
            loaded = load_real_image_manifest(mf)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].source_kind, "real_image")
            self.assertEqual(loaded[0].critical_fields, ["2027-08"])


if __name__ == "__main__":
    unittest.main()
