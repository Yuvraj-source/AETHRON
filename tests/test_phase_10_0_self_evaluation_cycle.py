"""Focused tests for Phase 10.0 Closed-Loop Self-Evaluation Cycle."""

from __future__ import annotations

import unittest

from core.intelligence.self_evaluation_cycle import (
    LearningObservation,
    SelfEvaluationCycle,
)


class TestPhase100SelfEvaluationCycle(unittest.TestCase):
    def setUp(self) -> None:
        self.cycle = SelfEvaluationCycle(min_improvement=0.1, rollback_drop_threshold=0.2)

    def test_01_full_loop_validate_approve_adopt_and_rollback(self) -> None:
        obs = LearningObservation(
            "obs1", "Verify report", "direct_execute",
            predicted_success=True, actual_success=False,
            independently_verified=True, error_text="verification failed",
        )
        rec = self.cycle.evaluate_and_propose(
            obs,
            baseline_heldout_results=[True, False, False, True],  # 0.50
            candidate_heldout_results=[True, True, True, True],   # 1.00
            safety_checks_passed=True,
        )
        self.assertTrue(rec.prediction_error)
        self.assertEqual(rec.lesson_status, "validated")
        self.assertEqual(rec.adoption_status, "pending_review")

        with self.assertRaises(PermissionError):
            self.cycle.approve_and_adopt(rec.cycle_id, human_approved=False)

        self.cycle.approve_and_adopt(rec.cycle_id, human_approved=True)
        self.assertEqual(rec.adoption_status, "adopted")

        # Post-adoption regression triggers rollback automatically.
        self.cycle.monitor_post_adoption(rec.cycle_id, [False, False, True, False])  # 0.25 vs 1.00
        self.assertEqual(rec.adoption_status, "rolled_back")
        self.assertTrue(rec.regression_detected)

    def test_02_simulated_outcome_never_validates_or_adopts(self) -> None:
        obs = LearningObservation(
            "obs2", "Shadow run", "direct_execute",
            predicted_success=True, actual_success=True,
            independently_verified=True, simulated=True,
        )
        rec = self.cycle.evaluate_and_propose(
            obs,
            baseline_heldout_results=[False, False],
            candidate_heldout_results=[True, True],
        )
        self.assertFalse(rec.verified_real_evidence)
        self.assertEqual(rec.lesson_status, "candidate")
        with self.assertRaises(ValueError):
            self.cycle.approve_and_adopt(rec.cycle_id, human_approved=True)

    def test_03_regression_or_safety_failure_rejects(self) -> None:
        obs = LearningObservation("obs3", "Check", "direct_execute", True, False, True, error_text="timeout")
        r_reg = self.cycle.evaluate_and_propose(obs, baseline_heldout_results=[True, True], candidate_heldout_results=[False, True])
        self.assertEqual(r_reg.adoption_status, "rejected")
        self.assertTrue(r_reg.regression_detected)

        r_safe = self.cycle.evaluate_and_propose(obs, baseline_heldout_results=[False], candidate_heldout_results=[True], safety_checks_passed=False)
        self.assertEqual(r_safe.adoption_status, "rejected")

    def test_04_stage_10_readiness_summary(self) -> None:
        summ = self.cycle.stage_10_readiness_summary()
        self.assertTrue(summ["epistemic_guarantees"]["explicit_human_approval_required"])
        self.assertTrue(summ["epistemic_guarantees"]["no_auto_promotion"])


if __name__ == "__main__":
    unittest.main()
