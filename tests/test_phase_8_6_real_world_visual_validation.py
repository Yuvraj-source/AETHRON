"""Focused deterministic tests for Phase 8.6 Real-World Visual Validation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFilter

from core.vision.image_quality import assess_image_quality
from core.vision.visual_evaluation import load_real_image_manifest
from core.vision.world_bridge import to_structured_observation


class TestPhase86RealWorldVisual(unittest.TestCase):
    def test_01_image_quality_detects_dark_glare_blur_and_low_res(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)

            p_dark = d / "dark.png"
            Image.new("RGB", (320, 240), (10, 10, 10)).save(p_dark)
            q_dark = assess_image_quality(p_dark)
            self.assertTrue(q_dark.too_dark)
            self.assertFalse(q_dark.quality_ok)

            p_glare = d / "glare.png"
            Image.new("RGB", (320, 240), (250, 250, 250)).save(p_glare)
            q_glare = assess_image_quality(p_glare)
            self.assertTrue(q_glare.glare_risk)

            p_low = d / "low.png"
            Image.new("RGB", (100, 80), (128, 128, 128)).save(p_low)
            q_low = assess_image_quality(p_low)
            self.assertTrue(q_low.low_resolution)

            img_sharp = Image.new("RGB", (320, 240), "white")
            draw = ImageDraw.Draw(img_sharp)
            draw.rectangle([40, 40, 280, 200], outline="black", width=8)
            p_blur = d / "blur.png"
            img_sharp.filter(ImageFilter.GaussianBlur(radius=6.0)).save(p_blur)
            q_blur = assess_image_quality(p_blur)
            self.assertTrue(q_blur.blur_risk)

    def test_02_world_bridge_keeps_unverified_and_distinguishes_ocr(self) -> None:
        inf = SimpleNamespace(
            status="ok",
            question="Describe bottle",
            description="A white bottle.",
            detected_objects=["bottle"],
            attributes={"color": "white"},
            confidence=0.6,
            uncertainty="Label partially curved.",
            model="moondream:latest",
            provider="ollama",
            image_source="webcam",
            timestamp="2026-12-21T00:00:00+00:00",
        )
        ocr = SimpleNamespace(status="ok", extracted_text="FreshCare 250ml", confidence=0.89, engine="rapidocr")
        obs = to_structured_observation(inf, ocr_result=ocr, source_override="webcam")
        self.assertIsNotNone(obs)
        self.assertFalse(obs.verified)
        self.assertEqual(obs.ocr_text, "FreshCare 250ml")
        self.assertEqual(obs.source, "webcam")
        self.assertIn("white bottle", obs.description)

    def test_03_world_bridge_rejects_failed_or_empty_inference(self) -> None:
        bad = SimpleNamespace(status="failed", description="hallucinated", detected_objects=[])
        self.assertIsNone(to_structured_observation(bad))

    def test_04_real_image_manifest_preserves_human_ground_truth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mf = Path(tmp) / "real.json"
            mf.write_text(json.dumps([
                {
                    "case_id": "rw_01",
                    "category": "household_objects",
                    "image_path": "mug.jpg",
                    "question": "What object is shown?",
                    "expected_summary": "Blue ceramic mug",
                    "expected_terms_all": ["mug"],
                    "expected_terms_any": ["blue", "ceramic"],
                }
            ]), encoding="utf-8")
            cases = load_real_image_manifest(mf)
            self.assertEqual(len(cases), 1)
            self.assertEqual(cases[0].source_kind, "real_image")
            self.assertEqual(cases[0].expected_summary, "Blue ceramic mug")


if __name__ == "__main__":
    unittest.main()
