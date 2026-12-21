"""Focused tests for Phase 5.0 Camera Perception & Visual Intelligence."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.vision.camera import capture_frame, discover_cameras
from core.vision.perception import (
    PerceptionDomain,
    classify_visual_question,
    is_face_identity_request,
    perceive_image,
    record_visual_observation,
)
from core.world.world_model import WorldModel


class CameraPerceptionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.img = self.root / "sample.png"
        self.img.write_bytes(b"\x89PNG\r\n\x1a\n")

    def tearDown(self):
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_camera_discovery_and_permission_guard(self):
        with patch("core.vision.camera.importlib.util.find_spec", return_value=None):
            disc = discover_cameras()
            self.assertFalse(disc["available"])
            self.assertFalse(disc["cv2_installed"])

        denied = capture_frame(self.root / "c.jpg", explicit_permission=False)
        self.assertEqual(denied["status"], "permission_required")

    def test_02_question_classification_domains(self):
        self.assertEqual(classify_visual_question("What is this plant?"), PerceptionDomain.PLANT_BOTANICAL)
        self.assertEqual(classify_visual_question("Which fruit is this?"), PerceptionDomain.PLANT_BOTANICAL)
        self.assertEqual(classify_visual_question("What is the person wearing?"), PerceptionDomain.HUMAN_OBSERVATION)
        self.assertEqual(classify_visual_question("Does this leaf have blight or disease?"), PerceptionDomain.ABNORMALITY_CHECK)
        self.assertEqual(classify_visual_question("What tool is on the table?"), PerceptionDomain.OBJECT_EQUIPMENT)
        self.assertEqual(classify_visual_question("Describe what you see."), PerceptionDomain.SCENE)

    def test_03_face_identity_recognition_blocked_for_privacy(self):
        self.assertTrue(is_face_identity_request("Who is this person?"))
        self.assertTrue(is_face_identity_request("Identify this face"))
        obs = perceive_image(self.img, "Who is this person?")
        self.assertEqual(obs.status, "privacy_blocked")
        self.assertFalse(obs.verified)

    def test_04_text_only_model_rejected_honestly(self):
        obs = perceive_image(self.img, "Describe what you see.", model="llama3.2:3b")
        self.assertEqual(obs.status, "unavailable")
        self.assertFalse(obs.verified)
        self.assertIn("text-only", obs.error.lower())

    def test_05_mocked_vision_analysis_and_ephemeral_cleanup(self):
        temp_img = self.root / "ephemeral.png"
        temp_img.write_bytes(b"\x89PNG\r\n\x1a\n")

        def _fake_analyzer(path, prompt, model=None):
            return {"status": "ok", "model": "llama3.2-vision:11b", "description": "Green broad-leaf plant with minor yellowing."}

        obs = perceive_image(
            temp_img,
            "Does this plant leaf look sick or diseased?",
            model="llama3.2-vision:11b",
            analyzer=_fake_analyzer,
            delete_after=True,
        )
        self.assertEqual(obs.status, "ok")
        self.assertFalse(obs.verified)  # Model output is never marked verified ground truth.
        self.assertIsNotNone(obs.disclaimer)
        self.assertIn("not a confirmed", obs.disclaimer.lower())
        self.assertFalse(temp_img.exists())  # Ephemeral image cleaned up!

    def test_06_world_model_integration_preserves_provenance_and_trust(self):
        wm = WorldModel(self.root / "world.db")
        wm.record_fact("LeafSample", "visual_abnormality_check", "Healthy", source="expert", confidence=0.95, verified=True)

        obs = perceive_image(
            self.img,
            "Check for leaf damage",
            model="llava:7b",
            analyzer=lambda p, prompt, model=None: {"status": "ok", "model": "llava:7b", "description": "Possible brown spots"},
        )
        res = record_visual_observation(wm, "LeafSample", obs)
        self.assertIsNotNone(res)
        self.assertEqual(res["action"], "conflict_preserved_trusted")
        self.assertFalse(res["fact"]["verified"])
        self.assertIn("vision:ollama:llava:7b", res["fact"]["source"])


if __name__ == "__main__":
    unittest.main()
