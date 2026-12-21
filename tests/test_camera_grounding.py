"""Regression tests for AETHRON Camera Grounding Evidence Gate (V01/V02 fix)."""

from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import MagicMock

from core.testing.live_testing import (
    MODE_COGNITIVE_LOOP,
    MODE_NORMAL,
    STATUS_BLOCKED,
    LiveTestingSessionManager,
)
from core.vision.grounding import (
    STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE,
    STATUS_CAMERA_CAPTURE_FAILED,
    STATUS_CAMERA_UNAVAILABLE,
    STATUS_GROUNDED_UNVERIFIED,
    STATUS_STALE_FRAME,
    STATUS_VISION_INFERENCE_FAILED,
    enforce_visual_evidence_gate,
    is_visual_scene_question,
)


def _tiny_png_bytes(w: int = 2, h: int = 2) -> bytes:
    raw = b"".join(b"\x00" + (b"\x10\x20\x30" * w) for _ in range(h))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


class TestCameraGroundingRegression(unittest.TestCase):
    def test_01_camera_closed_no_frame_blocked(self) -> None:
        meta = enforce_visual_evidence_gate(camera_active=False, frame_bytes=None)
        self.assertEqual(meta.gate_status, STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE)
        self.assertFalse(meta.final_answer_from_current_frame)
        self.assertFalse(meta.verified)

    def test_02_camera_open_capture_failure(self) -> None:
        meta = enforce_visual_evidence_gate(
            camera_active=True,
            frame_bytes=None,
            capture_error="Device busy",
        )
        self.assertEqual(meta.gate_status, STATUS_CAMERA_CAPTURE_FAILED)
        self.assertIn("Device busy", meta.error_detail)

    def test_03_valid_current_frame_successful_inference(self) -> None:
        png = _tiny_png_bytes(64, 48)
        meta = enforce_visual_evidence_gate(
            camera_active=True,
            frame_bytes=png,
            frame_age_s=0.4,
            frame_passed_to_inference=True,
            inference_provider="ollama",
            inference_model="moondream:latest",
            inference_ran=True,
            raw_vision_output="A person sitting in front of a plain wall.",
            final_answer="I see a person in front of a plain wall.",
        )
        self.assertEqual(meta.gate_status, STATUS_GROUNDED_UNVERIFIED)
        self.assertTrue(meta.final_answer_from_current_frame)
        self.assertFalse(meta.verified)
        self.assertEqual(meta.frame_dimensions, "64x48")
        self.assertTrue(meta.frame_hash)
        self.assertEqual(meta.unsupported_claims, [])

    def test_04_stale_frame_explicitly_flagged(self) -> None:
        meta = enforce_visual_evidence_gate(
            camera_active=True,
            frame_bytes=_tiny_png_bytes(),
            frame_age_s=120.0,
            max_frame_age_s=15.0,
            frame_passed_to_inference=True,
            inference_provider="ollama",
            inference_model="moondream:latest",
            inference_ran=True,
            raw_vision_output="A room.",
            final_answer="A room.",
        )
        self.assertEqual(meta.gate_status, STATUS_STALE_FRAME)
        self.assertTrue(meta.frame_stale)
        self.assertFalse(meta.final_answer_from_current_frame)

    def test_05_text_only_fallback_rejected(self) -> None:
        meta = enforce_visual_evidence_gate(
            camera_active=True,
            frame_bytes=_tiny_png_bytes(),
            frame_passed_to_inference=True,
            inference_provider="ollama",
            inference_model="llama3.2:3b",
            inference_ran=True,
            raw_vision_output="A man sitting at a desk with a laptop, notebook, and pen.",
            text_only_fallback_used=True,
        )
        self.assertEqual(meta.gate_status, STATUS_VISION_INFERENCE_FAILED)
        self.assertFalse(meta.final_answer_from_current_frame)

    def test_06_empty_vision_response_rejected(self) -> None:
        meta = enforce_visual_evidence_gate(
            camera_active=True,
            frame_bytes=_tiny_png_bytes(),
            frame_passed_to_inference=True,
            inference_provider="ollama",
            inference_model="moondream:latest",
            inference_ran=True,
            raw_vision_output="   ",
        )
        self.assertEqual(meta.gate_status, STATUS_VISION_INFERENCE_FAILED)

    def test_07_frame_captured_but_not_passed_to_inference(self) -> None:
        meta = enforce_visual_evidence_gate(
            camera_active=True,
            frame_bytes=_tiny_png_bytes(),
            frame_passed_to_inference=False,
            inference_ran=False,
        )
        self.assertEqual(meta.gate_status, STATUS_VISION_INFERENCE_FAILED)
        self.assertIn("NOT passed", meta.error_detail)

    def test_08_unsupported_scene_claims_detected(self) -> None:
        meta = enforce_visual_evidence_gate(
            camera_active=True,
            frame_bytes=_tiny_png_bytes(),
            frame_age_s=1.0,
            frame_passed_to_inference=True,
            inference_provider="ollama",
            inference_model="moondream:latest",
            inference_ran=True,
            raw_vision_output="A person looking at the camera.",
            final_answer="A man sitting at a desk with a laptop, notebook, and pen.",
        )
        self.assertIn("desk", meta.unsupported_claims)
        self.assertIn("laptop", meta.unsupported_claims)
        self.assertIn("notebook", meta.unsupported_claims)
        self.assertIn("pen", meta.unsupported_claims)

    def test_09_camera_unavailable_status(self) -> None:
        meta = enforce_visual_evidence_gate(camera_available=False)
        self.assertEqual(meta.gate_status, STATUS_CAMERA_UNAVAILABLE)

    def test_10_live_testing_blocks_v01_v02_camera_prompt_without_frame(self) -> None:
        mock_orch = MagicMock()
        mock_orch.provider.name = "ollama"
        mock_orch.provider.model = "llama3.2:3b"
        mock_orch.process.return_value = "I see a desk, laptop, notebook, and pen."
        with tempfile.TemporaryDirectory() as tmp:
            mgr = LiveTestingSessionManager(mock_orch, records_path=Path(tmp) / "t.json")
            for mode in (MODE_NORMAL, MODE_COGNITIVE_LOOP):
                rec = mgr.execute_task("Look through my camera and describe what you see.", mode=mode)
                self.assertEqual(rec.final_status, STATUS_BLOCKED)
                self.assertEqual(rec.verification_status, STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE)
            # Confirm text-only orchestrator.process was NEVER even called!
            mock_orch.process.assert_not_called()
            self.assertTrue(is_visual_scene_question("Describe what you see on the webcam"))


if __name__ == "__main__":
    unittest.main()
