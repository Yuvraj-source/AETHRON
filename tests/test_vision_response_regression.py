"""Regression tests for Vision Response Regression (numeric coordinate output fix)."""

from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from core.vision.grounding import (
    STATUS_CAMERA_UNAVAILABLE,
    STATUS_STALE_FRAME,
    STATUS_VISION_INFERENCE_FAILED,
    enforce_visual_evidence_gate,
)
from core.vision.inference import (
    normalize_vqa_prompt,
    run_vision_inference,
    validate_vision_response,
)


def _tiny_png_file(tmp: Path) -> Path:
    raw = b"".join(b"\x00" + (b"\x40\x50\x60" * 2) for _ in range(2))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    p = tmp / "sample.png"
    p.write_bytes(data)
    return p


class TestVisionResponseRegression(unittest.TestCase):
    def _caps(self):
        return {"vision_models": ["moondream:latest"], "installed_models": ["moondream:latest"]}

    def test_01_numeric_coordinates_rejected_as_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = _tiny_png_file(Path(tmp))
            res = run_vision_inference(
                p,
                question="read the image",
                model="moondream:latest",
                transport=lambda *a: "[0.0, 0.13, 0.39, 0.87]",
                caps_probe=self._caps,
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.raw_output, "[0.0, 0.13, 0.39, 0.87]")
            self.assertIn("numeric coordinates", res.error or "")
            self.assertEqual(res.description, "")

    def test_02_terse_read_the_image_prompt_normalized_to_vqa(self) -> None:
        prompt = normalize_vqa_prompt("read the image")
        self.assertIn("plain English sentences", prompt)
        self.assertIn("read the image", prompt)

    def test_03_holding_object_question_preserves_valid_prose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = _tiny_png_file(Path(tmp))
            res = run_vision_inference(
                p,
                question="What object am I holding?",
                model="moondream:latest",
                transport=lambda *a: "You are holding a white body wash bottle.",
                caps_probe=self._caps,
            )
            self.assertEqual(res.status, "ok")
            self.assertFalse(res.verified)
            self.assertIn("body wash bottle", res.description)

    def test_04_describe_visible_image_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = _tiny_png_file(Path(tmp))
            res = run_vision_inference(
                p,
                question="Describe the visible image.",
                model="moondream:latest",
                transport=lambda *a: "A room with a white wall and a blue curtain.",
                caps_probe=self._caps,
            )
            self.assertEqual(res.status, "ok")
            self.assertFalse(res.verified)

    def test_05_read_the_label_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = _tiny_png_file(Path(tmp))
            res = run_vision_inference(
                p,
                question="Read the label.",
                model="moondream:latest",
                transport=lambda *a: "The visible label reads 'ClearVita Expert'.",
                caps_probe=self._caps,
            )
            self.assertEqual(res.status, "ok")
            self.assertIn("ClearVita", res.description)

    def test_06_empty_vision_response_rejected(self) -> None:
        self.assertIsNotNone(validate_vision_response("   ", question="Describe what you see."))

    def test_07_malformed_punctuation_only_rejected(self) -> None:
        self.assertIsNotNone(validate_vision_response("!!! --- ...", question="Describe what you see."))

    def test_08_coords_allowed_only_when_explicitly_requested(self) -> None:
        self.assertIsNone(validate_vision_response("[0.0, 0.13, 0.39, 0.87]", question="Return the bounding box coordinates"))

    def test_09_camera_unavailable_and_stale_frame_and_text_only_blocked(self) -> None:
        self.assertEqual(enforce_visual_evidence_gate(camera_available=False).gate_status, STATUS_CAMERA_UNAVAILABLE)
        stale = enforce_visual_evidence_gate(
            camera_active=True,
            frame_bytes=b"\x89PNG\r\n\x1a\n" + b"0" * 30,
            frame_age_s=60.0,
            frame_passed_to_inference=True,
            inference_ran=True,
            raw_vision_output="A room.",
        )
        self.assertEqual(stale.gate_status, STATUS_STALE_FRAME)
        text_fb = enforce_visual_evidence_gate(
            camera_active=True,
            frame_bytes=b"\x89PNG\r\n\x1a\n" + b"0" * 30,
            frame_passed_to_inference=True,
            inference_ran=True,
            raw_vision_output="A bottle.",
            text_only_fallback_used=True,
        )
        self.assertEqual(text_fb.gate_status, STATUS_VISION_INFERENCE_FAILED)


if __name__ == "__main__":
    unittest.main()
