"""Deterministic tests for Phase 7.4 Causal World Model & Active Experiment Selection."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.causal_reasoning import (
    CausalEvidence,
    CausalEvidenceKind,
    CausalHypothesis,
    CausalKnowledgeStore,
    CausalStatus,
)
from core.intelligence.causal_world_model import (
    CausalWorldModel,
    ExperimentCandidate,
    apply_experiment_outcome,
    build_experiment_plan,
    detect_causal_gaps,
    select_active_experiment,
)


class TestCausalWorldModel(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "cwm.db"
        self.store = CausalKnowledgeStore(self.db_path)
        self.cwm = CausalWorldModel(self.store)

    def tearDown(self) -> None:
        self.cwm = None
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_causal_edge_persistence_and_scope_isolation(self) -> None:
        h = CausalHypothesis("h1", "missing_file", "read_error", "Absent", "Check path", scope_tag="proj_a")
        edge = self.cwm.record_hypothesis(h)
        self.assertFalse(edge.is_fact)
        self.assertEqual(len(self.cwm.list_edges(scope_tag="proj_a")), 1)
        self.assertEqual(len(self.cwm.list_edges(scope_tag="proj_b")), 0)
        self.assertEqual(self.cwm.get_summary()["edge_count"], 1)

    def test_02_gap_detection_competing_confounder_and_contradiction(self) -> None:
        h1 = CausalHypothesis("h1", "c1", "eff", "m", "p", confounders=["hidden_z"])
        h2 = CausalHypothesis(
            "h2", "c2", "eff", "m", "p",
            supporting_evidence=[CausalEvidence("e1", True, "yes", CausalEvidenceKind.OBSERVATIONAL)],
            contradicting_evidence=[CausalEvidence("e2", False, "no", CausalEvidenceKind.OBSERVATIONAL)],
        )
        gaps = detect_causal_gaps([h1, h2])
        types = {g.gap_type for g in gaps}
        self.assertIn("uncontrolled_confounder", types)
        self.assertIn("contradictory_observations", types)
        self.assertIn("competing_hypotheses", types)

    def test_03_active_selection_prefers_discriminative_test_and_labels_heuristic(self) -> None:
        c_same = ExperimentCandidate("same", "No split", "observation", {"h1": "ok", "h2": "ok"})
        c_diff = ExperimentCandidate("diff", "Splits hypotheses", "observation", {"h1": "ok", "h2": "fail"})
        sel = select_active_experiment([c_same, c_diff])
        self.assertEqual(sel.score_kind, "heuristic")
        self.assertEqual(sel.selected.candidate_id, "diff")

    def test_04_repeated_and_unsafe_candidates_blocked(self) -> None:
        c_done = ExperimentCandidate("done", "Repeat", "observation", {"h1": "a", "h2": "b"})
        c_unsafe = ExperimentCandidate("bad", "Delete files", "bounded_intervention", {"h1": "a", "h2": "b"}, safety_class="unsafe")
        sel = select_active_experiment([c_done, c_unsafe], already_performed={"done"})
        self.assertIsNone(sel.selected)
        self.assertEqual(len(sel.blocked_candidates), 2)

    def test_05_safe_experiment_plan_blocks_unapproved_intervention(self) -> None:
        cand = ExperimentCandidate("int1", "Write test file", "bounded_intervention", {"h1": "a", "h2": "b"}, requires_approval=True)
        p_blocked = build_experiment_plan(cand, primary_hypothesis_id="h1", competing_hypothesis_ids=["h2"], approved=False)
        self.assertTrue(p_blocked.blocked)
        p_ok = build_experiment_plan(cand, primary_hypothesis_id="h1", competing_hypothesis_ids=["h2"], approved=True)
        self.assertFalse(p_ok.blocked)

    def test_06_apply_experiment_outcome_preserves_simulation_limits(self) -> None:
        h = CausalHypothesis("h1", "a", "b", "m", "p")
        apply_experiment_outcome(h, supports=True, evidence_kind=CausalEvidenceKind.SIMULATED, summary="Sim ok", sample_count=3, world_model=self.cwm)
        self.assertEqual(h.status, CausalStatus.TENTATIVE)
        self.assertNotEqual(h.status, CausalStatus.SUPPORTED)

        # Real controlled intervention (2 samples, no confounders) -> SUPPORTED.
        h2 = CausalHypothesis("h2", "missing_file", "read_error", "m", "p")
        apply_experiment_outcome(h2, supports=True, evidence_kind=CausalEvidenceKind.INTERVENTION, summary="Confirmed", sample_count=2, world_model=self.cwm)
        self.assertEqual(h2.status, CausalStatus.SUPPORTED)

    def test_07_disabled_store_graceful_fallback(self) -> None:
        off = CausalKnowledgeStore(self.db_path, enabled=False)
        cwm_off = CausalWorldModel(off)
        self.assertFalse(cwm_off.enabled)
        h = CausalHypothesis("h1", "a", "b", "m", "p")
        cwm_off.record_hypothesis(h)
        self.assertEqual(len(cwm_off.list_edges()), 1)


if __name__ == "__main__":
    unittest.main()
