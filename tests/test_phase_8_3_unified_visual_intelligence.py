"""Focused tests for Phase 8.3 Unified Visual Intelligence & Automatic OCR."""

from __future__ import annotations

import struct
import tempfile
import tkinter as tk
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace

from core.vision.grounding import (
    STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE,
    STATUS_CAMERA_UNAVAILABLE,
    STATUS_STALE_FRAME,
)
from core.vision.ocr import OCRTextRegion, deduplicate_ocr_regions
from core.vision.router import compose_unified_answer, run_unified_perception
from desktop.camera_panel import CameraVisionPanel
from desktop.theme import get_theme


def _tiny_png_file(tmp: Path) -> tuple[Path, bytes]:
    raw = b"".join(b"\x00" + (b"\x10\x20\x30" * 4) for _ in range(4))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", 4, 4, 8, 2, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    p = tmp / "frame.png"
    p.write_bytes(data)
    return p, data


class TestUnifiedVisualIntelligence(unittest.TestCase):
    def test_01_unified_scene_with_visible_text(self) -> None:
        stages = []
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            res = run_unified_perception(
                p,
                "Describe what you see.",
                frame_bytes=data,
                vision_fn=lambda *a: SimpleNamespace(status="ok", model="moondream:latest", description="A hand holding a blue bottle", detected_objects=["bottle"], error=None),
                ocr_fn=lambda path: SimpleNamespace(status="ok", engine="rapidocr", extracted_text="FreshCare", confidence=0.91, error=None),
                on_stage=stages.append,
            )
            self.assertEqual(res.status, "ok")
            self.assertFalse(res.verified)
            self.assertIn("blue bottle", res.combined_answer)
            self.assertIn("FreshCare", res.combined_answer)
            self.assertIn("0.91", res.combined_answer)
            self.assertTrue(any("Composing answer" in s for s in stages))
            self.assertTrue(res.source_metadata["frame_hash"])

    def test_02_text_reading_avoids_moondream_hallucination(self) -> None:
        vis_called = {"n": 0}
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            res = run_unified_perception(
                p,
                "Read the label.",
                frame_bytes=data,
                vision_fn=lambda *a: (vis_called.__setitem__("n", vis_called["n"] + 1), SimpleNamespace(status="ok", description="fake room"))[1],
                ocr_fn=lambda path: SimpleNamespace(status="ok", engine="rapidocr", extracted_text="ABC 250ml", confidence=0.85, error=None),
            )
            self.assertEqual(vis_called["n"], 0)
            self.assertEqual(res.status, "ok")
            self.assertIn("ABC 250ml", res.combined_answer)
            self.assertNotIn("fake room", res.combined_answer)

    def test_03_low_confidence_ocr_flagged_uncertain(self) -> None:
        res = compose_unified_answer(
            vision_ok=True,
            vision_text="A container",
            ocr_status="ok",
            ocr_text="ClrVta",
            ocr_conf=0.42,
        )
        self.assertIn("low confidence 0.42", res.combined_answer)
        self.assertTrue(any("Low-confidence OCR" in u for u in res.uncertainties))
        self.assertFalse(res.verified)

    def test_04_ocr_failure_with_vision_success_and_vice_versa(self) -> None:
        r1 = compose_unified_answer(vision_ok=True, vision_text="A room", ocr_status="failed", ocr_text="", ocr_conf=None, ocr_err="err", task_type="mixed_visual_text")
        self.assertEqual(r1.status, "partial")
        r2 = compose_unified_answer(vision_ok=False, vision_text="", ocr_status="ok", ocr_text="HELLO", ocr_conf=0.9, vision_err="timeout", task_type="mixed_visual_text")
        self.assertEqual(r2.status, "partial")
        r3 = compose_unified_answer(vision_ok=False, vision_text="", ocr_status="failed", ocr_text="", ocr_conf=None, vision_err="v", ocr_err="o")
        self.assertEqual(r3.status, "failed")

    def test_05_deduplicate_ocr_regions_keeps_highest_confidence(self) -> None:
        deduped = deduplicate_ocr_regions([
            OCRTextRegion("ClearVita  Expert", confidence=0.62),
            OCRTextRegion("clearvita expert", confidence=0.91),
            OCRTextRegion("Body Wash", confidence=0.80),
        ])
        self.assertEqual(len(deduped), 2)
        self.assertAlmostEqual(deduped[0].confidence, 0.91)

    def test_06_grounding_gates_camera_unavailable_missing_and_stale(self) -> None:
        self.assertEqual(run_unified_perception(None, "Describe", camera_available=False).status, STATUS_CAMERA_UNAVAILABLE)
        self.assertEqual(run_unified_perception(None, "Describe", frame_bytes=None).status, STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE)
        with tempfile.TemporaryDirectory() as tmp:
            p, data = _tiny_png_file(Path(tmp))
            self.assertEqual(run_unified_perception(p, "Describe", frame_bytes=data, frame_age_s=90.0).status, STATUS_STALE_FRAME)

    def test_07_unified_camera_ui_has_single_ask_action_and_no_separate_ocr_btn(self) -> None:
        from unittest.mock import MagicMock

        root = tk.Tk()
        root.withdraw()
        try:
            panel = CameraVisionPanel(root, get_theme("cyan"), MagicMock())
            panel.update_idletasks()
            self.assertTrue(hasattr(panel, "btn_ask"))
            self.assertFalse(hasattr(panel, "btn_ocr"))
            self.assertTrue(hasattr(panel, "btn_save_wm"))
            self.assertTrue(hasattr(panel, "btn_compare"))
            panel.stop_if_active()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
