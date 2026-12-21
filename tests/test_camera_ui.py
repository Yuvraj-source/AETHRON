"""Deterministic tests for Phase 5.1.2 Live Camera & Visual Interaction UI."""

from __future__ import annotations

import threading
import time
import unittest
from types import SimpleNamespace

import numpy as np

from desktop.camera_panel import CameraSessionController, encode_rgb24_to_png_bytes


class CameraUITests(unittest.TestCase):
    def _sample_png(self) -> bytes:
        arr = np.zeros((16, 16, 3), dtype=np.uint8)
        arr[:, :, 0] = 200
        return encode_rgb24_to_png_bytes(arr)

    def test_01_encode_rgb24_to_png_bytes_valid(self):
        png = self._sample_png()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(png), 40)

    def test_02_camera_start_capture_stop(self):
        sample = self._sample_png()
        frames = []
        ctrl = CameraSessionController(
            frame_source=lambda: sample,
            on_frame=lambda b: frames.append(b),
            caps_fn=lambda: {"vision_models": ["moondream:latest"]},
        )
        self.assertTrue(ctrl.start_camera())
        time.sleep(0.25)
        captured = ctrl.capture_current_frame()
        self.assertEqual(captured, sample)
        ctrl.stop_camera()
        self.assertFalse(ctrl.camera_running)
        self.assertTrue(frames)

    def test_03_ask_without_image_returns_honest_error(self):
        results = []
        ctrl = CameraSessionController(on_result=lambda r: results.append(r))
        self.assertFalse(ctrl.ask_about_image("What do you see?"))
        self.assertEqual(results[0]["status"], "no_image")

    def test_04_ask_empty_question_rejected(self):
        results = []
        ctrl = CameraSessionController(on_result=lambda r: results.append(r))
        self.assertFalse(ctrl.ask_about_image("   "))
        self.assertEqual(results[0]["status"], "invalid_input")

    def test_05_vision_unavailable_reported_honestly(self):
        sample = self._sample_png()
        done = threading.Event()
        out = {}
        ctrl = CameraSessionController(
            frame_source=lambda: sample,
            caps_fn=lambda: {"vision_models": []},
            on_result=lambda r: (out.update(r), done.set()),
        )
        ctrl.start_camera()
        time.sleep(0.2)
        ctrl.capture_current_frame()
        self.assertTrue(ctrl.ask_about_image("Describe this"))
        self.assertTrue(done.wait(3.0))
        ctrl.stop_camera()
        self.assertEqual(out["status"], "unavailable")
        self.assertIn("moondream", out["error"])

    def test_06_successful_async_inference_and_temp_cleanup(self):
        sample = self._sample_png()
        seen_paths = []
        done = threading.Event()
        out = {}

        def _fake_infer(path, question, model):
            seen_paths.append(path)
            self.assertTrue(path.is_file())
            self.assertEqual(model, "moondream:latest")
            return SimpleNamespace(
                status="ok",
                model=model,
                description="Red test square",
                detected_objects=["square"],
                limitations=[],
                error=None,
            )

        ctrl = CameraSessionController(
            frame_source=lambda: sample,
            caps_fn=lambda: {"vision_models": ["moondream:latest"]},
            inference_fn=_fake_infer,
            on_result=lambda r: (out.update(r), done.set()),
        )
        ctrl.start_camera()
        time.sleep(0.2)
        ctrl.capture_current_frame()
        self.assertTrue(ctrl.ask_about_image("What color is this?"))
        self.assertTrue(done.wait(3.0))
        ctrl.stop_camera()
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["description"], "Red test square")
        self.assertFalse(out["retained"])
        self.assertFalse(out["verified"])
        self.assertFalse(seen_paths[0].exists())  # Temp file cleaned up!

    def test_07_inference_exception_handled_without_crash(self):
        sample = self._sample_png()
        done = threading.Event()
        out = {}

        def _boom(path, question, model):
            raise TimeoutError("inference timeout")

        ctrl = CameraSessionController(
            frame_source=lambda: sample,
            caps_fn=lambda: {"vision_models": ["moondream:latest"]},
            inference_fn=_boom,
            on_result=lambda r: (out.update(r), done.set()),
        )
        ctrl.start_camera()
        time.sleep(0.2)
        ctrl.capture_current_frame()
        self.assertTrue(ctrl.ask_about_image("What is here?"))
        self.assertTrue(done.wait(3.0))
        ctrl.stop_camera()
        self.assertEqual(out["status"], "failed")
        self.assertIn("timeout", out["error"])


if __name__ == "__main__":
    unittest.main()
