"""Deterministic tests for Phase 7.9 Integrated Adaptive Investigation Loop."""

from __future__ import annotations

import unittest

from core.intelligence.adaptive_investigation import (
    AdaptiveInvestigationRequest,
    AdaptiveInvestigationRunner,
    format_adaptive_report,
)
from core.intelligence.evidence_investigation import EvidenceItem, EvidenceType, ManagedHypothesis
from core.intelligence.investigation_strategy import (
    TERM_BLOCKED_TOOL,
    TERM_BUDGET_EXHAUSTED,
    TERM_CANCELLED,
    TERM_CONTRADICTED,
    TERM_RESOLVED_VERIFIED,
    TERM_UNRESOLVED_MISSING,
)
from core.intelligence.orchestrator import AethronOrchestrator


class TestAdaptiveInvestigation(unittest.TestCase):
    def test_01_direct_verified_resolution(self) -> None:
        h = ManagedHypothesis("h1", "File exists", "fs")
        req = AdaptiveInvestigationRequest("inv1", "Does file exist?", [h], available_tools={"filesystem"})
        res = AdaptiveInvestigationRunner().run(
            req,
            lambda strat, hyps, ctx: [
                EvidenceItem("e1", "exists=True", "f.txt", "stat", EvidenceType.INDEPENDENTLY_VERIFIED, "h1", verified=True)
            ],
        )
        self.assertEqual(res.termination_status, TERM_RESOLVED_VERIFIED)
        self.assertTrue(res.resolved_verified)
        self.assertIn("resolved_verified", format_adaptive_report(res))

    def test_02_strategy_switch_on_tool_failure(self) -> None:
        h = ManagedHypothesis("h1", "Config valid", "fs")
        req = AdaptiveInvestigationRequest("inv2", "Is config valid?", [h], available_tools={"filesystem"})

        def exec_fn(strat, hyps, ctx):
            if strat.strategy_id == "filesystem_verification":
                raise RuntimeError("fs_busy")
            return [EvidenceItem("e1", "verified ok", "backup", "inspect", EvidenceType.INDEPENDENTLY_VERIFIED, "h1", verified=True)]

        res = AdaptiveInvestigationRunner().run(req, exec_fn, adaptive=True)
        self.assertEqual(res.termination_status, TERM_RESOLVED_VERIFIED)
        self.assertEqual(len(res.strategy_switches), 1)
        self.assertEqual(res.strategy_switches[0]["from"], "filesystem_verification")

    def test_03_strategy_switch_on_duplicate_evidence(self) -> None:
        h = ManagedHypothesis("h1", "Claim", "m")
        e_dup = EvidenceItem("e0", "same line", "src", "fetch", EvidenceType.RETRIEVED_DOCUMENT, "h1")
        req = AdaptiveInvestigationRequest("inv3", "Verify claim", [h], available_tools={"filesystem"})
        calls = {"n": 0}

        def exec_fn(strat, hyps, ctx):
            calls["n"] += 1
            if calls["n"] == 1:
                return [EvidenceItem("e1", "same line", "src", "fetch", EvidenceType.RETRIEVED_DOCUMENT, "h1")]
            return [EvidenceItem("e2", "direct verified", "disk", "stat", EvidenceType.INDEPENDENTLY_VERIFIED, "h1", verified=True)]

        res = AdaptiveInvestigationRunner().run(req, exec_fn, initial_evidence=[e_dup], adaptive=True)
        self.assertEqual(res.termination_status, TERM_RESOLVED_VERIFIED)
        self.assertEqual(res.strategy_switches[0]["reason"], "duplicate_evidence")

    def test_04_active_falsification_triggered_on_confirmation_bias(self) -> None:
        h1 = ManagedHypothesis("h1", "File valid", "fs", status="tentative", confidence=0.45)
        h2 = ManagedHypothesis("h2", "File corrupt", "fs", status="unresolved")
        e_sup = EvidenceItem("e0", "weak support", "doc", "read", EvidenceType.RETRIEVED_DOCUMENT, "h1", relationship="supports")
        req = AdaptiveInvestigationRequest("inv4", "Check file", [h1, h2], available_tools={"filesystem"})
        used = []

        def exec_fn(strat, hyps, ctx):
            used.append(strat.strategy_id)
            return [EvidenceItem("e1", "verified ok", "disk", "stat", EvidenceType.INDEPENDENTLY_VERIFIED, "h1", verified=True)]

        res = AdaptiveInvestigationRunner().run(req, exec_fn, initial_evidence=[e_sup], adaptive=True)
        self.assertEqual(used[0], "contradiction_search")
        self.assertTrue(res.steps[0].falsification_checked)

    def test_05_model_only_evidence_never_resolves_verified(self) -> None:
        h = ManagedHypothesis("h1", "Claim", "m")
        req = AdaptiveInvestigationRequest("inv5", "Verify claim", [h], max_steps=1)
        res = AdaptiveInvestigationRunner().run(
            req,
            lambda s, hyps, ctx: [EvidenceItem("e1", "Model thinks yes", "ollama", "llm", EvidenceType.LIVE_MODEL_INTERPRETATION, "h1", verified=True)],
        )
        self.assertFalse(res.resolved_verified)
        self.assertEqual(res.termination_status, TERM_BUDGET_EXHAUSTED)

    def test_06_all_hypotheses_contradicted(self) -> None:
        h = ManagedHypothesis("h1", "Bad hypothesis", "m")
        req = AdaptiveInvestigationRequest("inv6", "Check bad", [h])
        res = AdaptiveInvestigationRunner().run(
            req,
            lambda s, hyps, ctx: [EvidenceItem("e1", "refuted", "disk", "stat", EvidenceType.INDEPENDENTLY_VERIFIED, "h1", relationship="contradicts", verified=True)],
        )
        self.assertEqual(res.termination_status, TERM_CONTRADICTED)
        self.assertFalse(res.resolved_verified)

    def test_07_cancellation_and_no_tools_blocked(self) -> None:
        runner = AdaptiveInvestigationRunner()
        runner.cancel()
        h = ManagedHypothesis("h1", "A", "m")
        res = runner.run(AdaptiveInvestigationRequest("inv7", "Q", [h]), lambda s, hyps, ctx: [])
        self.assertEqual(res.termination_status, TERM_CANCELLED)

        runner.reset_cancel()
        res_empty = runner.run(
            AdaptiveInvestigationRequest("inv8", "Q", [h]),
            lambda s, hyps, ctx: [],
            adaptive=False,
        )
        self.assertEqual(res_empty.termination_status, TERM_UNRESOLVED_MISSING)

    def test_08_orchestrator_integration_and_baseline_vs_adaptive(self) -> None:
        orch = AethronOrchestrator()
        h_base = ManagedHypothesis("h1", "Check", "fs")
        h_adap = ManagedHypothesis("h1", "Check", "fs")

        def flaky(strat, hyps, ctx):
            if strat.strategy_id == "filesystem_verification":
                raise RuntimeError("transient_down")
            return [EvidenceItem("e1", "ok", "disk", "stat", EvidenceType.INDEPENDENTLY_VERIFIED, "h1", verified=True)]

        r_base = orch.run_adaptive_investigation("Check file", hypotheses=[h_base], executor_fn=flaky, available_tools={"filesystem"}, adaptive=False)
        r_adap = orch.run_adaptive_investigation("Check file", hypotheses=[h_adap], executor_fn=flaky, available_tools={"filesystem"}, adaptive=True)
        self.assertFalse(r_base.resolved_verified)
        self.assertTrue(r_adap.resolved_verified)
        self.assertEqual(len(r_adap.strategy_switches), 1)


if __name__ == "__main__":
    unittest.main()
