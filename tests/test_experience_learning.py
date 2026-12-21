"""Deterministic tests for Phase 5.6 Cognitive Evaluation & Experience-Based Learning.

Uses isolated temporary SQLite databases. Never touches personal ``data/`` or
live external services.
"""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.cognitive_loop import (
    CognitiveCycleRecord,
    IntegratedCognitiveLoop,
    OUTCOME_APPROVAL_REQUIRED,
    OUTCOME_BLOCKED_CAPABILITY,
    OUTCOME_BLOCKED_MISSING_INFO,
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETED_UNVERIFIED,
    OUTCOME_COMPLETED_VERIFIED,
    OUTCOME_FAILED,
    OUTCOME_PARTIALLY_COMPLETED,
)
from core.intelligence.experience import (
    EVAL_AMBIGUOUS,
    EVAL_BLOCKED_CAPABILITY,
    EVAL_BLOCKED_INFO,
    EVAL_CANCELLED,
    EVAL_FAILURE,
    EVAL_PARTIAL,
    EVAL_TIMEOUT,
    EVAL_UNVERIFIED_SUCCESS,
    EVAL_VERIFIED_SUCCESS,
    ExperienceRecord,
    ExperienceStore,
    LESSON_FAILURE_PATTERN,
    LESSON_REPEATED_ACTION,
    LESSON_SUCCESS_STRATEGY,
    LESSON_VERIFICATION_FAILURE,
    LessonRecord,
    PRED_CORRECT,
    PRED_NONE,
    PRED_OVERCONFIDENT,
    PRED_SIM_MISMATCH,
    compare_prediction_outcome,
    evaluate_learning_benchmark,
    evaluate_outcome,
    experience_from_cycle,
    generate_lessons_from_experience,
)


def _make_cycle(
    *,
    goal="Summarize project notes",
    strategy="direct_execute",
    final_outcome=OUTCOME_COMPLETED_VERIFIED,
    verified=True,
    verification_status="verified",
    recovery_attempts=0,
    observation_attempts=0,
    transitions=None,
    limitations=None,
    simulation=None,
):
    return CognitiveCycleRecord(
        cycle_id="cog_test01",
        goal_id="goal_test01",
        original_goal=goal,
        selected_strategy=strategy,
        final_outcome=final_outcome,
        verified=verified,
        verification_status=verification_status,
        recovery_attempts=recovery_attempts,
        observation_attempts=observation_attempts,
        transitions=transitions or [{"cycle": 1, "stage": "final_outcome", "reason": final_outcome}],
        limitations=limitations or [],
        simulation=simulation,
    )


class TestExperienceLearning(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "experience_test.db"
        self.store = ExperienceStore(self.db_path)

    def tearDown(self) -> None:
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    # 1. Structured experience creation
    def test_01_structured_experience_creation(self) -> None:
        cyc = _make_cycle(goal="Check deployment notes", strategy="direct_execute")
        exp = experience_from_cycle(cyc, goal_type="research", tools_used=["web_research"], duration_seconds=1.25)
        self.assertTrue(exp.experience_id.startswith("exp_"))
        self.assertEqual(exp.goal_type, "research")
        self.assertEqual(exp.tools_used, ["web_research"])
        self.assertEqual(exp.actual_outcome, EVAL_VERIFIED_SUCCESS)
        self.assertTrue(exp.verified)
        self.assertIn("cognitive_cycle:", exp.provenance)

    # 2. Outcome status classification
    def test_02_outcome_status_classification(self) -> None:
        cases = [
            (_make_cycle(final_outcome=OUTCOME_COMPLETED_VERIFIED, verified=True), EVAL_VERIFIED_SUCCESS),
            (_make_cycle(final_outcome=OUTCOME_COMPLETED_UNVERIFIED, verified=False), EVAL_UNVERIFIED_SUCCESS),
            (_make_cycle(final_outcome=OUTCOME_PARTIALLY_COMPLETED, verified=False), EVAL_PARTIAL),
            (_make_cycle(final_outcome=OUTCOME_FAILED, verified=False), EVAL_FAILURE),
            (_make_cycle(final_outcome=OUTCOME_BLOCKED_MISSING_INFO, verified=False), EVAL_BLOCKED_INFO),
            (_make_cycle(final_outcome=OUTCOME_BLOCKED_CAPABILITY, verified=False), EVAL_BLOCKED_CAPABILITY),
            (_make_cycle(final_outcome=OUTCOME_CANCELLED, verified=False), EVAL_CANCELLED),
            (_make_cycle(final_outcome="limit_exhausted", verified=False, verification_status="timeout"), EVAL_TIMEOUT),
            (_make_cycle(final_outcome="mystery_state", verified=False), EVAL_AMBIGUOUS),
        ]
        for cyc, expected in cases:
            self.assertEqual(evaluate_outcome(cyc).status, expected)

    # 3. Verified vs unverified success
    def test_03_verified_vs_unverified_success(self) -> None:
        ev_ver = evaluate_outcome(_make_cycle(final_outcome=OUTCOME_COMPLETED_VERIFIED, verified=True))
        ev_unv = evaluate_outcome(_make_cycle(final_outcome=OUTCOME_COMPLETED_UNVERIFIED, verified=False, verification_status="unverified"))
        self.assertTrue(ev_ver.goal_achieved)
        self.assertFalse(ev_ver.unsupported_claims)
        self.assertFalse(ev_unv.goal_achieved)
        self.assertTrue(ev_unv.unsupported_claims)

    # 4. Partial completion
    def test_04_partial_completion(self) -> None:
        ev = evaluate_outcome(_make_cycle(final_outcome=OUTCOME_PARTIALLY_COMPLETED, verified=False))
        self.assertEqual(ev.status, EVAL_PARTIAL)
        self.assertFalse(ev.goal_achieved)
        self.assertTrue(ev.strategy_useful)

    # 5. Failure and blockage
    def test_05_failure_and_blockage(self) -> None:
        ev_fail = evaluate_outcome(_make_cycle(final_outcome=OUTCOME_FAILED, verified=False))
        ev_info = evaluate_outcome(_make_cycle(final_outcome=OUTCOME_BLOCKED_MISSING_INFO, verified=False))
        ev_cap = evaluate_outcome(_make_cycle(final_outcome=OUTCOME_BLOCKED_CAPABILITY, verified=False))
        self.assertEqual(ev_fail.status, EVAL_FAILURE)
        self.assertEqual(ev_info.status, EVAL_BLOCKED_INFO)
        self.assertEqual(ev_cap.status, EVAL_BLOCKED_CAPABILITY)

    # 6. Prediction/outcome comparison
    def test_06_prediction_outcome_comparison(self) -> None:
        self.assertEqual(compare_prediction_outcome(None, EVAL_VERIFIED_SUCCESS).category, PRED_NONE)
        self.assertEqual(compare_prediction_outcome("completed_verified", "completed_verified", actual_verified=True).category, PRED_CORRECT)
        self.assertEqual(compare_prediction_outcome("completed_verified", "completed_unverified", actual_verified=False).category, PRED_OVERCONFIDENT)
        self.assertEqual(compare_prediction_outcome("completed_verified", "failed", predicted_simulated=True).category, PRED_SIM_MISMATCH)

    # 7. Lesson generation
    def test_07_lesson_generation(self) -> None:
        cyc_ok = _make_cycle(final_outcome=OUTCOME_COMPLETED_VERIFIED, verified=True, strategy="verify_first")
        res_ok = self.store.record_from_cycle(cyc_ok, goal_type="research")
        self.assertTrue(res_ok["stored"])
        lessons = self.store.list_lessons(goal_type="research")
        self.assertEqual(lessons[0]["category"], LESSON_SUCCESS_STRATEGY)

        cyc_unv = _make_cycle(final_outcome=OUTCOME_COMPLETED_UNVERIFIED, verified=False, strategy="guess_fast")
        self.store.record_from_cycle(cyc_unv, goal_type="draft")
        unv_lessons = self.store.list_lessons(goal_type="draft")
        self.assertEqual(unv_lessons[0]["category"], LESSON_VERIFICATION_FAILURE)

    # 8. Single-experience confidence limits
    def test_08_single_experience_confidence_limits(self) -> None:
        cyc = _make_cycle(final_outcome=OUTCOME_COMPLETED_VERIFIED, verified=True)
        exp = experience_from_cycle(cyc, goal_type="notes")
        lessons = generate_lessons_from_experience(exp, evaluate_outcome(cyc))
        self.assertLessEqual(lessons[0].confidence, 0.45)
        self.assertEqual(lessons[0].scope, "narrow")

        cyc_u = _make_cycle(final_outcome=OUTCOME_COMPLETED_UNVERIFIED, verified=False)
        exp_u = experience_from_cycle(cyc_u, goal_type="notes")
        lessons_u = generate_lessons_from_experience(exp_u, evaluate_outcome(cyc_u))
        self.assertLessEqual(lessons_u[0].confidence, 0.35)

    # 9. Provenance preservation
    def test_09_provenance_preservation(self) -> None:
        cyc = _make_cycle(goal="Inspect config file", strategy="read_verify")
        res = self.store.record_from_cycle(cyc, goal_type="document_file")
        exp = self.store.get_experience(res["experience_id"])
        lessons = self.store.list_lessons(goal_type="document_file")
        self.assertIn(exp["experience_id"], lessons[0]["source_experience_ids"])
        self.assertEqual(lessons[0]["basis"], "directly_observed")

    # 10. Conflicting lessons
    def test_10_conflicting_lessons(self) -> None:
        ok_cyc = _make_cycle(strategy="hybrid_plan", final_outcome=OUTCOME_COMPLETED_VERIFIED, verified=True)
        fail_cyc = _make_cycle(strategy="hybrid_plan", final_outcome=OUTCOME_FAILED, verified=False)
        self.store.record_from_cycle(ok_cyc, goal_type="research")
        self.store.record_from_cycle(fail_cyc, goal_type="research")
        lessons = self.store.list_lessons(goal_type="research", strategy="hybrid_plan")
        self.assertEqual(len(lessons), 2)
        self.assertTrue(all(l["status"] == "conflict" for l in lessons))

    # 11. Experience retrieval relevance
    def test_11_experience_retrieval_relevance(self) -> None:
        self.store.record_from_cycle(_make_cycle(goal="Read battery datasheet pdf"), goal_type="document_file", tools_used=["file_read"])
        self.store.record_from_cycle(_make_cycle(goal="Check kitchen plant leaves"), goal_type="vision")
        hits = self.store.retrieve_relevant("Read datasheet pdf", goal_type="document_file", tools=["file_read"], limit=3)
        self.assertEqual(len(hits), 1)
        self.assertIn("datasheet", hits[0]["task_summary"].lower())
        self.assertEqual(hits[0]["retrieval_method"], "lexical_metadata")

    # 12. Strategy selection with prior experience
    def test_12_strategy_selection_with_prior_experience(self) -> None:
        from core.intelligence.goals import interpret_goal

        gtype = interpret_goal("Summarize quarterly project report").goal_type
        self.store.record_from_cycle(
            _make_cycle(goal="Summarize quarterly project report", strategy="verified_summary_strategy"),
            goal_type=gtype,
        )
        loop = IntegratedCognitiveLoop(experience_store=self.store)
        rec = loop.run(
            "Summarize quarterly project report",
            executor_fn=lambda spec, ctx: {"status": "completed", "verified": True, "summary": "Done."},
        )
        self.assertIsNotNone(rec.experience_advice)
        self.assertEqual(rec.experience_advice["recommended_strategy"], "verified_summary_strategy")
        self.assertEqual(rec.selected_strategy, "verified_summary_strategy")
        self.assertFalse(rec.experience_advice["override_allowed"])

    # 13. Current context overriding irrelevant old lessons
    def test_13_current_context_overrides_irrelevant_lessons(self) -> None:
        self.store.record_from_cycle(
            _make_cycle(goal="Water indoor tomato plant", strategy="old_plant_strategy"),
            goal_type="vision",
        )
        advice = self.store.advise_strategy("Compile Python unit test suite", goal_type="code")
        self.assertIsNone(advice.recommended_strategy)
        self.assertEqual(len(advice.relevant_lessons), 0)

    # 14. Safety policy overriding learned strategies
    def test_14_safety_policy_overrides_learned_strategies(self) -> None:
        self.store.record_from_cycle(
            _make_cycle(goal="Organize my download files", strategy="auto_organize"),
            goal_type="approval_required",
        )
        loop = IntegratedCognitiveLoop(experience_store=self.store)
        rec = loop.run("Organize my download files")
        self.assertEqual(rec.final_outcome, OUTCOME_APPROVAL_REQUIRED)
        self.assertFalse(rec.verified)

    # 15. Experience isolation and privacy
    def test_15_experience_isolation_and_privacy(self) -> None:
        cyc = _make_cycle(goal="Call API with api_key=sk-1234567890abcdef1234")
        res = self.store.record_from_cycle(cyc, scope_tag="private_ns")
        saved = self.store.get_experience(res["experience_id"])
        self.assertNotIn("sk-1234567890abcdef1234", saved["task_summary"])
        self.assertIn("[REDACTED]", saved["task_summary"])
        # Default scope cannot retrieve private_ns record.
        self.assertEqual(self.store.retrieve_relevant("Call API", scope_tag="default"), [])
        # Disabled store refuses persistence.
        disabled = ExperienceStore(self.db_path, enabled=False)
        self.assertFalse(disabled.record_from_cycle(cyc)["stored"])

    # 16. Persistence and retrieval
    def test_16_persistence_and_retrieval(self) -> None:
        res = self.store.record_from_cycle(_make_cycle(goal="Check solar inverter status"), goal_type="research")
        reopened = ExperienceStore(self.db_path)
        fetched = reopened.get_experience(res["experience_id"])
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["task_summary"], "Check solar inverter status")

    # 17. Invalid experience rejection
    def test_17_invalid_experience_rejection(self) -> None:
        bad = ExperienceRecord(
            experience_id="",
            goal_type="general",
            task_summary="",
            selected_strategy="",
            actual_outcome="",
            verification_status="unverified",
        )
        res = self.store.record_experience(bad)
        self.assertFalse(res["stored"])

    # 18. Repeated failures / waste detection
    def test_18_repeated_failures_detected(self) -> None:
        cyc = _make_cycle(
            final_outcome=OUTCOME_FAILED,
            verified=False,
            observation_attempts=2,
            transitions=[{"cycle": 1, "stage": "repeat_prevented", "reason": "duplicate"}],
        )
        ev = evaluate_outcome(cyc)
        self.assertTrue(ev.repeated_waste)
        exp = experience_from_cycle(cyc, goal_type="research")
        cats = [l.category for l in generate_lessons_from_experience(exp, ev)]
        self.assertIn(LESSON_FAILURE_PATTERN, cats)
        self.assertIn(LESSON_REPEATED_ACTION, cats)

    # 19. Held-out learning evaluation
    def test_19_held_out_learning_evaluation(self) -> None:
        for i in range(2):
            self.store.record_from_cycle(
                _make_cycle(goal=f"Verify research claim {i}", strategy="cited_research"),
                goal_type="research",
            )
        held_out = [
            {"query": f"Verify research claim topic {i}", "goal_type": "research", "candidates": ["default", "cited_research"], "best_strategy": "cited_research"}
            for i in range(5)
        ]
        bench = evaluate_learning_benchmark(held_out, experience_store=self.store, baseline_strategy="default", min_cases=5)
        self.assertTrue(bench["sufficient_sample"])
        self.assertGreater(bench["informed_verified_rate"], bench["baseline_verified_rate"])
        self.assertTrue(bench["improvement_established"])

    # 20. No false improvement claims when sample is insufficient
    def test_20_no_false_improvement_claims(self) -> None:
        held_out = [
            {"query": "Verify research claim", "goal_type": "research", "best_strategy": "cited_research"}
        ]
        bench = evaluate_learning_benchmark(held_out, experience_store=self.store, baseline_strategy="default", min_cases=5)
        self.assertFalse(bench["sufficient_sample"])
        self.assertFalse(bench["improvement_established"])
        self.assertIn("Insufficient", bench["note"])


if __name__ == "__main__":
    unittest.main()
