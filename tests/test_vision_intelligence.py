"""Deterministic tests for Phase 5.1 Real Vision Intelligence Integration."""

from __future__ import annotations

import gc
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.intelligence.orchestrator import AethronOrchestrator
from core.vision.inference import (
    RECOMMENDED_VISION_MODELS,
    capture_and_analyze,
    run_vision_inference,
    validate_image_file,
)
from core.world.world_model import WorldModel


class VisionIntelligenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.png = self.root / "desk.png"
        self.png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    def tearDown(self):
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_validate_image_file_checks_existence_ext_and_magic(self):
        self.assertIsNone(validate_image_file(self.png))
        self.assertIsNotNone(validate_image_file(self.root / "missing.png"))
        bad_ext = self.root / "notes.txt"
        bad_ext.write_text("not image", encoding="utf-8")
        self.assertIsNotNone(validate_image_file(bad_ext))
        bad_magic = self.root / "fake.png"
        bad_magic.write_bytes(b"NOT_A_PNG")
        self.assertIsNotNone(validate_image_file(bad_magic))

    def test_02_text_only_model_explicitly_rejected(self):
        res = run_vision_inference(self.png, "What is on my desk?", model="llama3.2:3b")
        self.assertEqual(res.status, "unavailable")
        self.assertFalse(res.verified)
        self.assertIn("text-only", res.error.lower())
        self.assertTrue(RECOMMENDED_VISION_MODELS)

    def test_03_no_vision_model_installed_reports_honest_unavailable(self):
        res = run_vision_inference(
            self.png,
            "Describe this plant.",
            caps_probe=lambda: {"installed_models": ["llama3.2:3b"], "vision_models": []},
        )
        self.assertEqual(res.status, "unavailable")
        self.assertIn("ollama pull moondream", res.error)

    def test_04_structured_vision_response_parsed_and_unverified(self):
        payload = json.dumps({
            "description": "A potted green plant next to a laptop on a wooden desk.",
            "detected_objects": ["plant", "laptop", "desk"],
            "attributes": {"lighting": "daylight", "setting": "indoor"},
            "uncertainty": "Exact plant species uncertain from distance.",
        })
        res = run_vision_inference(
            self.png,
            "Describe this plant.",
            model="moondream",
            transport=lambda b, q, m, u, t: payload,
        )
        self.assertEqual(res.status, "ok")
        self.assertFalse(res.verified)
        self.assertEqual(res.detected_objects, ["plant", "laptop", "desk"])
        self.assertIn("not a confirmed", " ".join(res.limitations).lower())
        self.assertEqual(res.model, "moondream")

    def test_05_unstructured_malformed_response_handled_gracefully(self):
        res = run_vision_inference(
            self.png,
            "What is on my desk?",
            model="llava:7b",
            transport=lambda b, q, m, u, t: "I see a coffee mug and a notebook.",
        )
        self.assertEqual(res.status, "ok")
        self.assertIn("coffee mug", res.description)
        self.assertTrue(any("unstructured" in l.lower() for l in res.limitations))

    def test_06_provider_timeout_and_empty_response_fail_cleanly(self):
        def _boom(b, q, m, u, t):
            raise TimeoutError("timed out")
        r_err = run_vision_inference(self.png, "Describe", model="moondream", transport=_boom)
        self.assertEqual(r_err.status, "failed")
        self.assertIn("timed out", r_err.error)

        r_empty = run_vision_inference(self.png, "Describe", model="moondream", transport=lambda b, q, m, u, t: "   ")
        self.assertEqual(r_empty.status, "failed")

    def test_07_privacy_face_identity_blocked_and_ephemeral_cleanup(self):
        temp_img = self.root / "temp.png"
        temp_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        res = run_vision_inference(temp_img, "Who is this person?", delete_after=True)
        self.assertEqual(res.status, "privacy_blocked")
        self.assertFalse(temp_img.exists())

    def test_08_capture_and_analyze_requires_permission(self):
        res = capture_and_analyze("What is on my desk?", explicit_permission=False)
        self.assertEqual(res.status, "permission_required")
        self.assertFalse(res.verified)

    def test_09_capture_and_analyze_records_world_model_observation(self):
        wm = WorldModel(self.root / "world.db")
        def _fake_capture(out, explicit_permission=False, camera_index=0, retain=False):
            Path(out).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
            return {"status": "ok", "verified": True, "path": str(out)}

        with patch("core.vision.inference.capture_frame", side_effect=_fake_capture):
            res = capture_and_analyze(
                "Describe my desk",
                explicit_permission=True,
                retain=False,
                model="moondream",
                world_model=wm,
                entity_name="Desk",
                transport=lambda b, q, m, u, t: json.dumps({"description": "Keyboard and lamp", "detected_objects": ["keyboard", "lamp"]}),
            )
        self.assertEqual(res.status, "ok")
        self.assertFalse(res.verified)
        facts = wm.get_facts("Desk")
        self.assertEqual(len(facts), 1)
        self.assertFalse(facts[0]["verified"])
        self.assertIn("vision:ollama:moondream", facts[0]["source"])

    def test_10_orchestrator_see_and_answer_integration(self):
        orch = AethronOrchestrator()
        res = orch.see_and_answer("What is this?", image_path=self.png, model="llama3.2:3b")
        self.assertEqual(res.status, "unavailable")
        self.assertFalse(res.verified)


if __name__ == "__main__":
    unittest.main()
