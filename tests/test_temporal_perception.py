"""Focused deterministic tests for Phase 8.7 Temporal Perception & Scene Comparison."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.vision.temporal_perception import (
    CLASS_LIKELY_CHANGE,
    CLASS_OBSERVED_DIFF,
    CLASS_UNKNOWN,
    TemporalObservation,
    TemporalPerceptionEngine,
)
from core.world.world_model import WorldModel


class TestTemporalPerception(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = TemporalPerceptionEngine()

    def test_01_object_appears_and_no_longer_observed(self) -> None:
        t1 = TemporalObservation("o1", entities=["mug"], confidence=0.85)
        t2 = TemporalObservation("o2", entities=["bottle"], confidence=0.85)
        res, trace = self.engine.compare(t1, t2)
        self.assertTrue(res.comparable)
        self.assertEqual(res.newly_observed, ["bottle"])
        self.assertEqual(res.no_longer_observed, ["mug"])
        # Newly appeared is likely change; absence is never claimed physically removed.
        kinds = {c.subject: c.classification for c in res.changes}
        self.assertEqual(kinds["bottle"], CLASS_LIKELY_CHANGE)
        self.assertEqual(kinds["mug"], CLASS_OBSERVED_DIFF)
        self.assertFalse(res.verified)
        self.assertTrue(trace.steps)

    def test_02_position_change_vs_camera_movement(self) -> None:
        t1 = TemporalObservation("o1", entities=["cup"], positions={"cup": "left"}, camera_pose_hint="desk_front", confidence=0.85)
        t2 = TemporalObservation("o2", entities=["cup"], positions={"cup": "right"}, camera_pose_hint="desk_front", confidence=0.85)
        res_same, _ = self.engine.compare(t1, t2)
        self.assertEqual(res_same.changes[0].classification, CLASS_LIKELY_CHANGE)

        t3 = TemporalObservation("o3", entities=["cup"], positions={"cup": "right"}, camera_pose_hint="side_angle", confidence=0.85)
        res_moved, _ = self.engine.compare(t1, t3)
        self.assertEqual(res_moved.changes[0].classification, CLASS_UNKNOWN)
        self.assertTrue(any("Camera pose/angle changed" in u for u in res_moved.uncertain_differences))

    def test_03_lighting_and_occlusion_downgrade_certainty(self) -> None:
        t1 = TemporalObservation("o1", entities=["box"], attributes={"box_color": "blue"}, lighting_hint="daylight", confidence=0.85)
        t2 = TemporalObservation("o2", entities=["box"], attributes={"box_color": "navy"}, lighting_hint="dim", occluded_hint=True, confidence=0.85)
        res, _ = self.engine.compare(t1, t2)
        self.assertTrue(any("Lighting changed" in u for u in res.uncertain_differences))
        self.assertTrue(any("occlusion" in u for u in res.uncertain_differences))
        self.assertEqual(res.changes[0].classification, CLASS_UNKNOWN)

    def test_04_poor_quality_frame_is_inconclusive(self) -> None:
        t1 = TemporalObservation("o1", entities=["mug"], image_quality={"quality_ok": True})
        t2 = TemporalObservation("o2", entities=["bottle"], image_quality={"quality_ok": False})
        res, _ = self.engine.compare(t1, t2)
        self.assertFalse(res.comparable)
        self.assertIn("inconclusive", res.summary.lower())

    def test_05_unchanged_scene_and_ocr_difference(self) -> None:
        t1 = TemporalObservation("o1", entities=["bottle"], ocr_text="Batch 101")
        t2 = TemporalObservation("o2", entities=["bottle"], ocr_text="Batch 101")
        res_eq, _ = self.engine.compare(t1, t2)
        self.assertEqual(res_eq.changes, [])

        t3 = TemporalObservation("o3", entities=["bottle"], ocr_text="Batch 202")
        res_ocr, _ = self.engine.compare(t1, t3)
        self.assertEqual(res_ocr.ocr_changes, ["ocr_text"])

    def test_06_world_model_integration_stays_unverified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wm = WorldModel(db_path=Path(tmp) / "wm.db")
            t1 = TemporalObservation("o1", entities=["mug"], confidence=0.8)
            t2 = TemporalObservation("o2", entities=["mug", "pen"], confidence=0.8)
            self.engine.add_observation(t1)
            self.engine.add_observation(t2)
            res, trace = self.engine.compare(t1, t2, world_model=wm)
            self.assertTrue(trace.recorded_to_world_model)
            self.assertEqual(self.engine.previously_visible_objects(), ["mug"])
            facts = wm.get_facts(entity_name="WorkspaceScene")
            self.assertTrue(any(f.get("key") == "temporal_comparison_o2" and not f.get("verified") for f in facts))


if __name__ == "__main__":
    unittest.main()
