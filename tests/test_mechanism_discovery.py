"""Deterministic tests for Phase 7.0 Cognitive Mechanism Discovery & Research Engine."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.experiments import ExperimentCase
from core.intelligence.mechanism_discovery import (
    LIM_ARCHITECTURAL,
    LIM_KNOWLEDGE,
    LIM_POOR_STRATEGY,
    LIM_VERIFICATION,
    MechanismCatalog,
    MechanismStatus,
    ResearchMemoryStore,
    default_mechanism_catalog,
    design_mechanism_experiment,
    detect_cognitive_limitations,
    generate_mechanism_hypothesis,
    prioritize_hypotheses,
)
from core.intelligence.strategies import StrategyPerformanceTracker
from core.world.world_model import WorldModel
from desktop.intelligence_panel import IntelligenceViewController


class TestMechanismDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "research.db"
        self.wm_path = Path(self._tmpdir.name) / "wm.db"
        self.store = ResearchMemoryStore(self.db_path)

    def tearDown(self) -> None:
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_catalog_separates_implemented_from_proposed(self) -> None:
        cat = MechanismCatalog()
        for e in default_mechanism_catalog():
            self.assertIsNone(e.validate())
        impl = {e.mechanism_id for e in cat.list_by_status(MechanismStatus.IMPLEMENTED)}
        prop = {e.mechanism_id for e in cat.list_by_status(MechanismStatus.PROPOSED)}
        self.assertIn("world_model_persistence", impl)
        self.assertIn("causal_reasoning_graph", prop)
        self.assertTrue(impl.isdisjoint(prop))

    def test_02_sparse_evidence_does_not_manufacture_limitations(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        self.assertEqual(detect_cognitive_limitations(performance_tracker=tracker, min_samples=3), [])
        tracker.record("direct_execute", outcome="failed", verified=False)
        self.assertEqual(detect_cognitive_limitations(performance_tracker=tracker, min_samples=3), [])

    def test_03_limitation_detection_from_tracker_and_world_conflicts(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(4):
            tracker.record("direct_execute", outcome="failed", verified=False)
        wm = WorldModel(db_path=self.wm_path)
        for i in range(3):
            wm.record_fact(f"ent_{i}", "state", "on", source="s1", verified=True)
            wm.record_fact(f"ent_{i}", "state", "off", source="s2", confidence=0.9)
        lims = detect_cognitive_limitations(performance_tracker=tracker, world_model=wm, min_samples=3)
        types = {l.limitation_type for l in lims}
        self.assertIn(LIM_POOR_STRATEGY, types)
        self.assertIn(LIM_KNOWLEDGE, types)
        wm = None

    def test_04_hypothesis_falsifiability_and_novelty_honesty(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="completed_unverified", verified=False)
        lim = detect_cognitive_limitations(performance_tracker=tracker, min_samples=3)[0]
        self.assertEqual(lim.limitation_type, LIM_VERIFICATION)
        hyp = generate_mechanism_hypothesis(lim)
        self.assertEqual(hyp.novelty_status, "not_externally_researched")
        self.assertTrue(hyp.falsifiable_prediction)
        self.assertTrue(hyp.alternative_explanations)
        self.assertIn("no source self-modification", hyp.safety_implications.lower())

        hyp_lit = generate_mechanism_hypothesis(lim, research_sources=["https://example.org/paper"])
        self.assertEqual(hyp_lit.novelty_status, "related_literature_recorded")

    def test_05_research_prioritizer_bounded_with_rationale(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(4):
            tracker.record("direct_execute", outcome="failed", verified=False)
        lim = detect_cognitive_limitations(performance_tracker=tracker, min_samples=3)[0]
        hyps = [generate_mechanism_hypothesis(lim) for _ in range(6)]
        hyps[2].sources = ["https://example.org/ref"]
        top = prioritize_hypotheses(hyps, max_items=3)
        self.assertEqual(len(top), 3)
        self.assertTrue(top[0].sources)
        self.assertTrue(top[0].priority_rationale)

    def test_06_design_mechanism_experiment_produces_valid_spec(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="failed", verified=False)
        lim = detect_cognitive_limitations(performance_tracker=tracker, min_samples=3)[0]
        hyp = generate_mechanism_hypothesis(lim)
        spec = design_mechanism_experiment(hyp, [ExperimentCase(f"c{i}", f"Case {i}") for i in range(3)])
        self.assertIsNone(spec.validate())
        self.assertEqual(hyp.status, "experiment_designed")
        self.assertTrue(spec.simulated)

    def test_07_persistence_disabled_mode_and_ui_hook(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_execute", outcome="failed", verified=False)
        lim = detect_cognitive_limitations(performance_tracker=tracker, min_samples=3)[0]
        hyp = generate_mechanism_hypothesis(lim)
        self.assertTrue(self.store.save_limitation(lim))
        self.assertTrue(self.store.save_hypothesis(hyp))
        self.assertEqual(len(self.store.list_hypotheses()), 1)

        ctrl = IntelligenceViewController(research_store=self.store)
        self.assertTrue(ctrl.get_research_summary()["enabled"])
        self.assertEqual(len(ctrl.get_research_summary()["hypotheses"]), 1)

        off = ResearchMemoryStore(self.db_path, enabled=False)
        self.assertFalse(off.save_hypothesis(hyp))
        self.assertEqual(off.list_hypotheses(), [])
        ctrl_off = IntelligenceViewController(research_store=off)
        self.assertFalse(ctrl_off.get_research_summary()["enabled"])


if __name__ == "__main__":
    unittest.main()
