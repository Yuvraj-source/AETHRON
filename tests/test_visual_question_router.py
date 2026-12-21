"""Focused regression tests for Phase 8.2 Visual Question Router & OCR Integration."""

from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace

from core.vision.grounding import (
    STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE,
    STATUS_CAMERA_UNAVAILABLE,
    STATUS_STALE_FRAME,
)
from core.vision.router import (
    TASK_AMBIGUOUS,
    TASK_MIXED_VISUAL_TEXT,
    TASK_OBJECT_RECOGNITION,
    TASK_SCENE_DESCRIPTION,
    TASK_TEXT_READING,
    classify_visual_question_route,
    route_and_answer_visual_question,
)


def _tiny_png_file(tmp: Path) -> tuple[Path, bytes]:
    raw = b"".join(b"\x00" + (b"\x10\x20\x30" * 4) for _ in range(4))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", 4, 4, 8, 2, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    p = tmp / "frame.png"
    p.write_bytes(data)
    return p, data


class TestVisualQuestionRouter(unittest.TestCase):
    def test_01_classification_variants(self) -> None:
        self.assertEqual(classify_visual_question_route("Read the label."), TASK_TEXT_READING)
        self.assertEqual(classify_visual_question_route("What text can you see?"), TASK_TEXT_READING)
        self.assertEqual(classify_visual_question_route("What does this bottle say?"), TASK_TEXT_READING)
        self.assertEqual(classify_visual_question_route("Read the expiry date."), TASK_TEXT_READING)
        self.assertEqual(classify_visual_question_route("Identify this object."), TASK_OBJECT_RECOGNITION)
        self.assertEqual(classify_visual_question_route("Describe what you see."), TASK_SCENE_DESCRIPTION)
        self.assertEqual(classify_visual_question_route("Identify this object and read its label."), TASK_MIXED_VISUAL_TEXT)
        self.assertEqual(classify_visual_question_route("?"), TASK_AMBIGUOUS)

    def test_02_text_reading_routes_to_ocr_without_calling_moondream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            vis_called = {"n": 0}
            res = route_and_answer_visual_question(
                p,
                "Read the label.",
                frame_bytes=data,
                ocr_fn=lambda path: SimpleNamespace(status="ok", engine="rapidocr", extracted_text="Nycil Germ Expert", confidence=0.92, error=None),
                vision_fn=lambda *a: (vis_called.__setitem__("n", vis_called["n"] + 1), SimpleNamespace(status="ok", description="unused"))[1],
            )
            self.assertEqual(res.status, "ok")
            self.assertEqual(vis_called["n"], 0)
            self.assertEqual(res.ocr_engine, "rapidocr")
            self.assertIn("Nycil Germ Expert", res.combined_answer)
            self.assertFalse(res.verified)
            self.assertTrue(res.frame_hash)

    def test_03_mixed_query_combines_both_with_attribution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            res = route_and_answer_visual_question(
                p,
                "Identify this object and read its label.",
                frame_bytes=data,
                ocr_fn=lambda path: SimpleNamespace(status="ok", engine="rapidocr", extracted_text="ClearVita Expert", confidence=0.88, error=None),
                vision_fn=lambda *a: SimpleNamespace(status="ok", model="moondream:latest", description="A blue-and-white bottle.", error=None, limitations=[]),
            )
            self.assertEqual(res.status, "ok")
            self.assertIn("Visual observation: A blue-and-white bottle.", res.combined_answer)
            self.assertIn('OCR observation: "ClearVita Expert"', res.combined_answer)
            self.assertTrue(any("does not prove complete product identity" in l for l in res.limitations))
            self.assertFalse(res.verified)

    def test_04_mixed_ocr_ok_vision_failed_is_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            res = route_and_answer_visual_question(
                p,
                "Identify this object and read its label.",
                frame_bytes=data,
                ocr_fn=lambda path: SimpleNamespace(status="ok", engine="rapidocr", extracted_text="ABC 123", confidence=0.9, error=None),
                vision_fn=lambda *a: SimpleNamespace(status="failed", model="moondream:latest", description="", error="numeric coordinates"),
            )
            self.assertEqual(res.status, "partial")
            self.assertIn("ABC 123", res.combined_answer)
            self.assertIn("unavailable", res.combined_answer)

    def test_05_mixed_vision_ok_ocr_failed_is_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            res = route_and_answer_visual_question(
                p,
                "Identify this object and read its label.",
                frame_bytes=data,
                ocr_fn=lambda path: SimpleNamespace(status="failed", engine="rapidocr", extracted_text="", confidence=None, error="ocr crash"),
                vision_fn=lambda *a: SimpleNamespace(status="ok", model="moondream:latest", description="A bottle.", error=None, limitations=[]),
            )
            self.assertEqual(res.status, "partial")
            self.assertIn("A bottle.", res.combined_answer)
            self.assertIn("ocr crash", res.combined_answer)

    def test_06_both_engines_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            res = route_and_answer_visual_question(
                p,
                "Identify this object and read its label.",
                frame_bytes=data,
                ocr_fn=lambda path: SimpleNamespace(status="failed", engine="rapidocr", extracted_text="", confidence=None, error="ocr fail"),
                vision_fn=lambda *a: SimpleNamespace(status="failed", model="moondream:latest", description="", error="vis fail"),
            )
            self.assertEqual(res.status, "failed")

    def test_07_empty_ocr_honest_no_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            res = route_and_answer_visual_question(
                p,
                "What text can you see?",
                frame_bytes=data,
                ocr_fn=lambda path: SimpleNamespace(status="no_text", engine="rapidocr", extracted_text="", confidence=None, error=None),
            )
            self.assertEqual(res.status, "no_text")
            self.assertIn("No readable text", res.combined_answer)

    def test_08_camera_unavailable_missing_and_stale_frame(self) -> None:
        self.assertEqual(
            route_and_answer_visual_question(None, "Read the label.", camera_available=False).status,
            STATUS_CAMERA_UNAVAILABLE,
        )
        self.assertEqual(
            route_and_answer_visual_question(None, "Read the label.", frame_bytes=None).status,
            STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE,
        )
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            stale = route_and_answer_visual_question(p, "Read the label.", frame_bytes=data, frame_age_s=60.0)
            self.assertEqual(stale.status, STATUS_STALE_FRAME)
            self.assertTrue(stale.frame_stale)


if __name__ == "__main__":
    unittest.main()
