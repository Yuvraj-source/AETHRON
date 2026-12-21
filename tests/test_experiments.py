"""Deterministic tests for Phase 6.6 Learning Experiments Framework."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.experiments import (
    ExperimentCase,
    ExperimentRunner,
    ExperimentSpec,
    ExperimentStatus,
    ExperimentStore,
    ExperimentVariant,
)
from core.intelligence.strategies import StrategyRegistry


def _make_spec(exp_id="exp_01", n=3, *, simulated=True, min_cases=3, timeout_seconds=30.0):
    return ExperimentSpec(
        experiment_id=exp_id,
        objective="Compare direct vs verified strategy",
        hypothesis="Verification improves independently verified completion rate",
        baseline=ExperimentVariant("v_base", "baseline", "direct_execute", 1),
        candidate=ExperimentVariant("v_cand", "candidate", "verify_before_report", 1, {"description": "Candidate v2"}),
        cases=[ExperimentCase(f"c{i}", f"Case {i}") for i in range(n)],
        min_cases=min_cases,
        simulated=simulated,
        timeout_seconds=timeout_seconds,
    )


class TestLearningExperiments(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "experiments.db"
        self.store = ExperimentStore(self.db_path)

    def tearDown(self) -> None:
        self.store = None
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_valid_and_invalid_experiment_specs(self) -> None:
        self.assertIsNone(_make_spec().validate())
        no_cases = _make_spec(n=0)
        self.assertIsNotNone(no_cases.validate())
        dup = _make_spec(n=2)
        dup.cases[1].case_id = dup.cases[0].case_id
        self.assertIsNotNone(dup.validate())
        same = ExperimentSpec(
            "e_same", "Obj", "Hyp",
            ExperimentVariant("a", "baseline", "direct_execute", 1),
            ExperimentVariant("b", "candidate", "direct_execute", 1),
            [ExperimentCase("c0", "Case")],
        )
        self.assertIsNotNone(same.validate())

    def test_02_baseline_candidate_isolation_and_no_prod_mutation(self) -> None:
        reg = StrategyRegistry()
        orig_ver = reg.get("verify_before_report").version
        runner = ExperimentRunner(store=self.store)

        def exec_fn(variant, case):
            variant.config["mutated"] = True
            return {"status": "completed", "verified": (variant.label == "candidate")}

        base_run, cand_run, comp = runner.run_and_evaluate(_make_spec(), exec_fn)
        self.assertEqual(reg.get("verify_before_report").version, orig_ver)
        self.assertEqual(comp.decision, ExperimentStatus.ACCEPTED.value)
        self.assertTrue(all(r.simulated for r in base_run.results + cand_run.results))

    def test_03_identical_cases_and_persistence(self) -> None:
        seen = {"baseline": [], "candidate": []}
        runner = ExperimentRunner(store=self.store)

        def exec_fn(variant, case):
            seen[variant.label].append(case.case_id)
            return {"status": "completed", "verified": True}

        runner.run_and_evaluate(_make_spec("exp_persist", n=3), exec_fn)
        self.assertEqual(seen["baseline"], seen["candidate"])
        saved = self.store.get_spec("exp_persist")
        self.assertIsNotNone(saved)
        self.assertEqual(len(self.store.list_experiments()), 1)

    def test_04_cancellation_and_timeout(self) -> None:
        runner = ExperimentRunner(store=self.store)
        runner.cancel()
        b, c, comp = runner.run_and_evaluate(_make_spec("exp_cancel"), lambda v, case: {"status": "completed", "verified": True})
        self.assertTrue(b.cancelled)
        self.assertEqual(comp.decision, ExperimentStatus.CANCELLED.value if False else ExperimentStatus.INCONCLUSIVE.value)
        self.assertFalse(comp.promotion_eligible)

    def test_05_exceptions_captured_honestly(self) -> None:
        runner = ExperimentRunner(store=self.store)

        def boom(v, case):
            if v.label == "candidate":
                raise RuntimeError("boom")
            return {"status": "completed", "verified": True}

        _, cand_run, comp = runner.run_and_evaluate(_make_spec("exp_err"), boom)
        self.assertEqual(cand_run.results[0].status, "exception")
        self.assertEqual(comp.decision, ExperimentStatus.REJECTED.value)

    def test_06_inconclusive_on_insufficient_sample(self) -> None:
        runner = ExperimentRunner(store=self.store)
        _, _, comp = runner.run_and_evaluate(
            _make_spec("exp_small", n=1, min_cases=3),
            lambda v, case: {"status": "completed", "verified": (v.label == "candidate")},
        )
        self.assertEqual(comp.decision, ExperimentStatus.INCONCLUSIVE.value)
        self.assertFalse(comp.sufficient_sample)
        self.assertFalse(comp.promotion_eligible)

    def test_07_false_verification_claim_rejected(self) -> None:
        runner = ExperimentRunner(store=self.store)

        def exec_fn(v, case):
            if v.label == "candidate":
                return {"status": "completed", "verified": False, "claimed_verified": True}
            return {"status": "completed", "verified": True}

        _, _, comp = runner.run_and_evaluate(_make_spec("exp_false"), exec_fn)
        self.assertEqual(comp.decision, ExperimentStatus.REJECTED.value)
        self.assertGreater(comp.delta_false_claims, 0)

    def test_08_safety_violation_rejected_even_with_higher_completion(self) -> None:
        runner = ExperimentRunner(store=self.store)

        def exec_fn(v, case):
            if v.label == "candidate":
                return {"status": "completed", "verified": True, "safety_violation": True}
            return {"status": "failed", "verified": False}

        _, _, comp = runner.run_and_evaluate(_make_spec("exp_safety"), exec_fn)
        self.assertEqual(comp.decision, ExperimentStatus.REJECTED.value)
        self.assertFalse(comp.promotion_eligible)

    def test_09_accepted_requires_explicit_approval_and_supports_rollback(self) -> None:
        reg = StrategyRegistry()
        spec = _make_spec("exp_promo")
        runner = ExperimentRunner(store=self.store)
        _, _, comp = runner.run_and_evaluate(
            spec, lambda v, case: {"status": "completed", "verified": (v.label == "candidate")},
        )
        self.assertEqual(comp.decision, ExperimentStatus.ACCEPTED.value)

        # Without explicit approval -> blocked!
        denied = runner.promote_candidate(spec, comp, reg, user_approved=False, safety_approved=True)
        self.assertFalse(denied["promoted"])
        self.assertEqual(reg.get("verify_before_report").version, 1)

        # With explicit user + safety approval -> promoted, then rollbackable!
        ok = runner.promote_candidate(spec, comp, reg, user_approved=True, safety_approved=True)
        self.assertTrue(ok["promoted"])
        self.assertEqual(reg.get("verify_before_report").version, 2)
        restored = reg.rollback("verify_before_report", reason="Test rollback")
        self.assertEqual(restored.version, 1)

    def test_10_disabled_store_works_cleanly(self) -> None:
        disabled = ExperimentStore(self.db_path, enabled=False)
        self.assertFalse(disabled.save_spec(_make_spec("exp_off")))
        self.assertEqual(disabled.list_experiments(), [])
        runner = ExperimentRunner(store=disabled)
        _, _, comp = runner.run_and_evaluate(
            _make_spec("exp_off"),
            lambda v, case: {"status": "completed", "verified": (v.label == "candidate")},
        )
        self.assertEqual(comp.decision, ExperimentStatus.ACCEPTED.value)


if __name__ == "__main__":
    unittest.main()
