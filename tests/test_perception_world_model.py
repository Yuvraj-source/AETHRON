"""Deterministic tests for Phase 5.3 Perception-to-World Model Integration."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.vision.inference import VisionInferenceResult
from core.vision.ocr import OCRResult
from core.vision.world_bridge import (
    build_shadow_world_from_observation,
    compare_observations,
    sync_observation_to_world_model,
    to_structured_observation,
)
from core.world.world_model import WorldModel


class PerceptionWorldModelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.wm = WorldModel(Path(self._tmp.name) / "wm_53.db")

    def tearDown(self):
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def _make_res(self, desc="Desk with cup", objs=None, attrs=None, status="ok", conf=0.0):
        return VisionInferenceResult(
            status=status,
            question="Describe the desk",
            description=desc,
            detected_objects=objs if objs is not None else ["cup", "laptop"],
            attributes=attrs if attrs is not None else {"lighting": "bright"},
            confidence=conf,
            model="moondream:latest",
            provider="ollama",
            image_source="webcam",
        )

    def test_01_conversion_rejects_failed_and_preserves_unverified(self):
        self.assertIsNone(to_structured_observation(self._make_res(status="failed")))
        obs = to_structured_observation(self._make_res(conf=0.0))
        self.assertIsNotNone(obs)
        self.assertFalse(obs.verified)
        # Zero/unprovided confidence must remain None (never fabricated).
        self.assertIsNone(obs.confidence)
        self.assertEqual(obs.entities, ["cup", "laptop"])

    def test_02_sync_deduplicates_entities_and_never_stores_images(self):
        obs = to_structured_observation(
            self._make_res(objs=["Cup", "cup", "Laptop"]),
            ocr_result=OCRResult(status="ok", extracted_text="ZANDU BALM", engine="rapidocr_onnxruntime"),
            spatial_relationships=[{"subject": "cup", "relation": "next_to", "object": "laptop"}],
        )
        r1 = sync_observation_to_world_model(self.wm, obs)
        r2 = sync_observation_to_world_model(self.wm, obs)
        self.assertEqual(r1["status"], "saved")
        self.assertEqual(r1["entities_synced"], 2)  # Deduplicated Cup/cup!
        self.assertFalse(r1["raw_image_stored"])
        self.assertFalse(r1["verified"])
        self.assertEqual(r2["status"], "saved")
        self.assertEqual(len(self.wm.list_entities()), 3)  # WorkspaceScene + cup + laptop
        self.assertTrue(any(f["key"] == "latest_ocr_text" for f in self.wm.get_facts("WorkspaceScene")))

    def test_03_conflict_preserves_trusted_verified_world_fact(self):
        self.wm.record_fact(
            "WorkspaceScene", "latest_visual_observation", "Empty desk",
            fact_kind="observation", source="manual_user", confidence=0.95, verified=True,
        )
        obs = to_structured_observation(self._make_res(desc="Desk with phone and keys", conf=0.6))
        res = sync_observation_to_world_model(self.wm, obs)
        self.assertEqual(res["status"], "conflict")
        self.assertEqual(res["conflicts"], 1)
        conflicts = self.wm.get_conflicts()
        self.assertTrue(any(c["value"] == "Empty desk" and c["verified"] for c in conflicts))

    def test_04_scene_diff_new_disappeared_and_occlusion_uncertainty(self):
        prev = to_structured_observation(
            self._make_res(objs=["laptop", "cup"], attrs={"lighting": "bright"}),
            spatial_relationships=[{"subject": "cup", "relation": "left_of", "object": "laptop"}],
        )
        curr = to_structured_observation(
            self._make_res(objs=["laptop", "phone"], attrs={"lighting": "dim"}),
            spatial_relationships=[{"subject": "phone", "relation": "right_of", "object": "laptop"}],
        )
        diff = compare_observations(prev, curr)
        self.assertFalse(diff.unchanged)
        self.assertEqual(diff.newly_observed, ["phone"])
        self.assertEqual(diff.no_longer_visible, ["cup"])
        self.assertIn("lighting", diff.changed_attributes)
        self.assertEqual(len(diff.added_relationships), 1)
        self.assertEqual(len(diff.removed_relationships), 1)
        summary = diff.to_summary()
        self.assertIn("field of view", summary.lower())
        self.assertIn("obscured", summary.lower())

    def test_05_unchanged_scene_detected(self):
        obs = to_structured_observation(self._make_res(objs=["cup"], attrs={"lighting": "bright"}))
        diff = compare_observations(obs, obs)
        self.assertTrue(diff.unchanged)

    def test_06_shadow_world_integration_stays_isolated(self):
        obs = to_structured_observation(self._make_res(objs=["mug", "keyboard"]))
        sw = build_shadow_world_from_observation(self.wm, obs)
        # Real WorldModel was never mutated.
        self.assertEqual(len(self.wm.get_facts("WorkspaceScene")), 0)
        self.assertIsNotNone(sw)


if __name__ == "__main__":
    unittest.main()
