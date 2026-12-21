"""Focused tests for Phase 5.2.1 Local OCR & Grounded Visual Perception."""

from __future__ import annotations

import gc
import json
import tempfile
import unittest
from pathlib import Path

from core.vision.inference import run_vision_inference
from core.vision.ocr import (
    OCRResult,
    OCRTextRegion,
    RECOMMENDED_OCR_ENGINES,
    check_ocr_capabilities,
    extract_text_from_image,
    is_text_or_label_question,
)


class OCRVisionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.img = self.root / "label.png"
        self.img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    def tearDown(self):
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_capabilities_and_recommendations(self):
        caps = check_ocr_capabilities()
        self.assertIn("ocr_available", caps)
        self.assertIn("preferred_engine", caps)
        self.assertTrue(RECOMMENDED_OCR_ENGINES)

    def test_02_invalid_input_rejected(self):
        res = extract_text_from_image(self.root / "missing.png")
        self.assertEqual(res.status, "invalid_input")
        self.assertFalse(res.verified)

    def test_03_unavailable_engine_reported_honestly(self):
        res = extract_text_from_image(
            self.img,
            caps_probe=lambda: {"preferred_engine": None},
        )
        self.assertEqual(res.status, "unavailable")
        self.assertIn("rapidocr-onnxruntime", res.error)

    def test_04_no_text_distinguished_from_failure(self):
        empty = extract_text_from_image(self.img, runner=lambda p: [], engine_name="mock_ocr")
        self.assertEqual(empty.status, "no_text")
        self.assertEqual(empty.extracted_text, "")
        self.assertIsNone(empty.confidence)

        def _boom(p):
            raise RuntimeError("corrupt image")
        failed = extract_text_from_image(self.img, runner=_boom, engine_name="mock_ocr")
        self.assertEqual(failed.status, "failed")
        self.assertIn("corrupt image", failed.error)

    def test_05_multiple_regions_bbox_and_confidence(self):
        regions = [
            OCRTextRegion("ZANDU BALM", bbox=[[0, 0], [100, 0], [100, 20], [0, 20]], confidence=0.92),
            OCRTextRegion("Pain Relief", bbox=[[0, 25], [100, 25], [100, 45], [0, 45]], confidence=0.84),
        ]
        res = extract_text_from_image(self.img, runner=lambda p: regions, engine_name="rapidocr_onnxruntime")
        self.assertEqual(res.status, "ok")
        self.assertFalse(res.verified)
        self.assertIn("ZANDU BALM", res.extracted_text)
        self.assertEqual(len(res.text_regions), 2)
        self.assertAlmostEqual(res.confidence, 0.88, places=2)

    def test_06_low_confidence_warning_in_prompt_context(self):
        res = OCRResult(status="ok", extracted_text="Z?NDU B?LM", confidence=0.45, engine="mock")
        ctx = res.to_prompt_context()
        self.assertIn("LOW CONFIDENCE", ctx)
        self.assertIn("do not invent missing letters", ctx.lower())

    def test_07_text_or_label_question_detection(self):
        self.assertTrue(is_text_or_label_question("Read the label on this bottle"))
        self.assertTrue(is_text_or_label_question("What brand name is printed here?"))
        self.assertFalse(is_text_or_label_question("What color is the sky?"))

    def test_08_ocr_assisted_vqa_prompt_integration(self):
        seen_prompts = []
        ocr = OCRResult(status="ok", extracted_text="ZANDU BALM", confidence=0.91, engine="mock")

        def _fake_transport(b, prompt, model, url, timeout):
            seen_prompts.append(prompt)
            return json.dumps({
                "description": "A jar labeled ZANDU BALM.",
                "detected_objects": ["jar"],
                "uncertainty": "",
            })

        res = run_vision_inference(
            self.img,
            "What brand is on this jar?",
            model="moondream:latest",
            ocr_result=ocr,
            transport=_fake_transport,
        )
        self.assertEqual(res.status, "ok")
        self.assertIn("ZANDU BALM", seen_prompts[0])
        self.assertIn("Supplementary OCR reading", seen_prompts[0])
        self.assertFalse(res.verified)

    def test_09_ephemeral_image_cleanup_on_ocr(self):
        temp = self.root / "temp.png"
        temp.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        res = extract_text_from_image(temp, delete_after=True, runner=lambda p: [])
        self.assertEqual(res.status, "no_text")
        self.assertFalse(temp.exists())


if __name__ == "__main__":
    unittest.main()
