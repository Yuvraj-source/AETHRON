"""Deterministic tests for Phase 7.3 Causal Reasoning & Evidence-Based Hypothesis Testing."""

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
    CausalTest,
    assess_causal_relationship,
    evaluate_counterfactual,
    generate_alternative_hypotheses,
    run_causal_test,
)
from core.intelligence.cognitive_loop import IntegratedCognitiveLoop
from core.intelligence.prediction_error_learning import PredictionErrorStore
from desktop.intelligence_panel import IntelligenceViewController


class TestCausalReasoning(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "causal.db"
        self.pel_path = Path(self._tmpdir.name) / "pel.db"
        self.store = CausalKnowledgeStore(self.db_path)

    def tearDown(self) -> None:
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_hypothesis_validation_and_never_fact(self) -> None:
        h = CausalHypothesis("h1", "missing_file", "task_failed", "File absent", "Checking path confirms absence")
        self.assertIsNone(h.validate())
        self.assertFalse(h.is_fact)
        bad = CausalHypothesis("h2", "a", "b", "m", "p", is_fact=True)
        self.assertIsNotNone(bad.validate())

    def test_02_correlation_and_simulation_never_prove_causality(self) -> None:
        h_obs = CausalHypothesis(
            "h_obs", "event_a", "event_b", "Co-occurred", "Intervening on A changes B",
            supporting_evidence=[CausalEvidence("e1", True, "Occurred together", CausalEvidenceKind.TEMPORAL_ASSOCIATION, sample_count=5)],
        )
        self.assertEqual(assess_causal_relationship(h_obs).status, CausalStatus.CORRELATION_ONLY)

        h_sim = CausalHypothesis(
            "h_sim", "event_a", "event_b", "Simulated", "Intervening on A changes B",
            supporting_evidence=[CausalEvidence("e2", True, "Matched sim", CausalEvidenceKind.SIMULATED, sample_count=5)],
        )
        self.assertEqual(assess_causal_relationship(h_sim).status, CausalStatus.TENTATIVE)

    def test_03_confounder_blocks_supported_status(self) -> None:
        h = CausalHypothesis(
            "h_conf", "a", "b", "m", "p",
            confounders=["hidden_load_spike"],
            supporting_evidence=[CausalEvidence("e1", True, "Intervention test", CausalEvidenceKind.INTERVENTION, sample_count=3)],
        )
        self.assertNotEqual(assess_causal_relationship(h).status, CausalStatus.SUPPORTED)

    def test_04_controlled_intervention_supports_and_contradicts(self) -> None:
        h = CausalHypothesis("h_ok", "missing_file", "read_error", "Absent file", "Creating file resolves error")
        t = CausalTest("t1", "h_ok", "Error disappears", "Error persists", safety_class="read_only")
        res = run_causal_test(t, h, lambda: {"evidence_kind": "intervention", "supports_hypothesis": True, "sample_count": 2, "observed_summary": "Confirmed."})
        self.assertTrue(res.executed)
        self.assertEqual(h.status, CausalStatus.SUPPORTED)

        h2 = CausalHypothesis("h_bad", "x", "y", "m", "p")
        t2 = CausalTest("t2", "h_bad", "y", "not y", safety_class="read_only")
        run_causal_test(t2, h2, lambda: {"evidence_kind": "intervention", "supports_hypothesis": False, "sample_count": 2, "observed_summary": "Refuted."})
        self.assertEqual(h2.status, CausalStatus.CONTRADICTED)

    def test_05_unsafe_and_unapproved_interventions_blocked(self) -> None:
        h = CausalHypothesis("h1", "a", "b", "m", "p")
        unsafe = run_causal_test(CausalTest("tu", "h1", "x", "y", safety_class="unsafe"), h, lambda: {"supports_hypothesis": True})
        self.assertFalse(unsafe.executed)
        self.assertEqual(unsafe.error, "safety_blocked")

        unapp = run_causal_test(CausalTest("ta", "h1", "x", "y", safety_class="bounded_intervention", approved=False), h, lambda: {"supports_hypothesis": True})
        self.assertFalse(unapp.executed)
        self.assertEqual(unapp.error, "approval_required")

    def test_06_alternative_hypotheses_generated(self) -> None:
        hyps = generate_alternative_hypotheses("file_read_failed", context_kind="file")
        self.assertGreaterEqual(len(hyps), 3)
        self.assertTrue(all(h.status == CausalStatus.UNRESOLVED for h in hyps))
        self.assertTrue(all(h.alternative_explanations for h in hyps))

    def test_07_counterfactual_is_model_based_never_historical_fact(self) -> None:
        cf = evaluate_counterfactual(
            actual_conditions={"file_exists": False},
            actual_outcome="failed",
            changed_condition={"file_exists": True},
            predicted_outcome="would_proceed",
        )
        self.assertTrue(cf.simulated)
        self.assertFalse(cf.is_historical_fact)

    def test_08_persistence_disabled_mode_and_ui_summary(self) -> None:
        h = CausalHypothesis("hp1", "a", "b", "m", "p")
        self.assertTrue(self.store.save_hypothesis(h))
        self.assertEqual(len(self.store.list_hypotheses()), 1)
        ctrl = IntelligenceViewController(causal_store=self.store)
        self.assertTrue(ctrl.get_causal_summary()["enabled"])
        self.assertEqual(ctrl.get_causal_summary()["hypotheses"], 1)

        off = CausalKnowledgeStore(self.db_path, enabled=False)
        self.assertFalse(off.save_hypothesis(h))
        self.assertEqual(off.list_hypotheses(), [])

    def test_09_cognitive_loop_and_pel_integration(self) -> None:
        pel = PredictionErrorStore(self.pel_path)
        loop = IntegratedCognitiveLoop(prediction_error_store=pel, causal_store=self.store)
        loop.run(
            "Summarize quarterly report",
            executor_fn=lambda s, c: {"status": "completed", "verified": False, "summary": "Unverified."},
        )
        self.assertGreaterEqual(self.store.get_summary()["hypotheses"], 2)
        pel = None


if __name__ == "__main__":
    unittest.main()
