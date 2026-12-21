"""Deterministic tests for Phase 5.4 Active Perception & Uncertainty-Driven Observation."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.world.active_perception import (
    EV_AMBIGUOUS,
    EV_CONTRADICTS,
    EV_NEW_INFO,
    EV_SUPPORTS,
    EV_UNRESOLVED,
    GAP_CONFLICT,
    GAP_GOAL_EVIDENCE,
    GAP_LOW_CONFIDENCE,
    GAP_MISSING_REL,
    GAP_STALE,
    GAP_UNKNOWN_ATTR,
    detect_knowledge_gaps,
    evaluate_evidence_for_gap,
    plan_observation_for_gap,
    simulate_observation_plan,
)
from core.world.world_model import WorldModel


class ActivePerceptionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.wm = WorldModel(Path(self._tmp.name) / "ap_world.db")

    def tearDown(self):
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_no_manufactured_uncertainty_for_clean_verified_world(self):
        self.wm.record_fact("Laptop", "os", "Windows 11", source="system", confidence=0.95, verified=True)
        gaps = detect_knowledge_gaps(self.wm)
        self.assertEqual(gaps, [])

    def test_02_detects_conflict_low_conf_stale_missing_attr_and_missing_rel(self):
        self.wm.record_fact("Laptop", "os", "Windows 11", confidence=0.95, verified=True)
        self.wm.record_fact("Laptop", "os", "Linux", fact_kind="assumption", confidence=0.4, verified=False)
        self.wm.record_fact("Plant", "health", "dry", confidence=0.45, verified=False)
        self.wm.record_fact("Weather", "temp", "28C", freshness_ttl_seconds=-10, confidence=0.9, verified=True)
        self.wm.upsert_entity("Desk", "environment")

        gaps = detect_knowledge_gaps(
            self.wm,
            expected_attributes={"Desk": ["presence"], "Plant": ["color"]},
            required_relationships=[("Plant", "on", "Desk")],
            goal_entities=["Desk"],
        )
        types = {g.gap_type for g in gaps}
        self.assertIn(GAP_CONFLICT, types)
        self.assertIn(GAP_LOW_CONFIDENCE, types)
        self.assertIn(GAP_STALE, types)
        self.assertIn(GAP_GOAL_EVIDENCE, types)
        self.assertIn(GAP_UNKNOWN_ATTR, types)
        self.assertIn(GAP_MISSING_REL, types)
        # Highest priority gap should be conflict or goal-relevant missing evidence.
        self.assertGreaterEqual(gaps[0].priority, gaps[-1].priority)

    def test_03_observation_plan_selects_capability_and_prevents_repeats(self):
        self.wm.upsert_entity("Jar", "resource")
        gap = detect_knowledge_gaps(self.wm, expected_attributes={"Jar": ["brand_label"]})[0]

        p_ocr = plan_observation_for_gap(gap, capabilities={"camera_available": True, "ocr_available": True})
        self.assertEqual(p_ocr.method, "ocr_read")
        self.assertTrue(p_ocr.requires_permission)

        p_unavail = plan_observation_for_gap(gap, capabilities={"camera_available": False, "ocr_available": False})
        self.assertEqual(p_unavail.method, "user_clarification")

        sig = f"{gap.entity_name.lower()}::{gap.related_key}"
        p_repeat = plan_observation_for_gap(gap, already_attempted={sig})
        self.assertEqual(p_repeat.method, "skip_already_attempted")
        self.assertEqual(p_repeat.expected_info_value, 0.0)

    def test_04_camera_vision_plan_requires_permission_and_falls_back(self):
        self.wm.upsert_entity("Phone", "resource")
        gap = detect_knowledge_gaps(self.wm, expected_attributes={"Phone": ["desk_presence"]}, goal_entities=["Phone"])[0]

        p_cam = plan_observation_for_gap(gap, capabilities={"camera_available": True, "vision_available": True})
        self.assertEqual(p_cam.method, "camera_vision")
        self.assertTrue(p_cam.requires_permission)

        p_no_vis = plan_observation_for_gap(gap, capabilities={"camera_available": True, "vision_available": False})
        self.assertEqual(p_no_vis.method, "user_clarification")

    def test_05_evidence_evaluation_honest_outcomes(self):
        self.wm.upsert_entity("Phone", "resource")
        gap = detect_knowledge_gaps(self.wm, expected_attributes={"Phone": ["presence"]})[0]

        self.assertEqual(evaluate_evidence_for_gap(gap, status="failed").outcome, EV_AMBIGUOUS)
        self.assertEqual(evaluate_evidence_for_gap(gap, status="ok", observed_value="maybe", confidence=0.3).outcome, EV_UNRESOLVED)
        self.assertEqual(evaluate_evidence_for_gap(gap, status="ok", observed_value="yes", expected_value="yes", verified=True).outcome, EV_SUPPORTS)
        self.assertEqual(evaluate_evidence_for_gap(gap, status="ok", observed_value="no", expected_value="yes", verified=True).outcome, EV_CONTRADICTS)
        ev_new = evaluate_evidence_for_gap(gap, status="ok", observed_value="on desk", confidence=0.75, verified=False)
        self.assertEqual(ev_new.outcome, EV_NEW_INFO)
        self.assertFalse(ev_new.resolved)  # Unverified observation does not claim full resolution.

    def test_06_shadow_world_observation_simulation_labeled(self):
        self.wm.upsert_entity("Cup", "resource")
        gap = detect_knowledge_gaps(self.wm, expected_attributes={"Cup": ["color"]})[0]
        plan = plan_observation_for_gap(gap, capabilities={"camera_available": True, "vision_available": True})
        sim = simulate_observation_plan(plan)
        self.assertTrue(sim["simulated"])
        self.assertFalse(sim["verified"])
        self.assertIn("if_ambiguous", sim["outcomes"])


if __name__ == "__main__":
    unittest.main()
