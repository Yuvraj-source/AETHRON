"""Deterministic tests for Phase 7.8 Autonomous Investigation Strategy & Evidence Discovery."""

from __future__ import annotations

import unittest

from core.intelligence.evidence_investigation import EvidenceItem, EvidenceType, ManagedHypothesis
from core.intelligence.investigation_strategy import (
    InvestigationBudget,
    TERM_BLOCKED_TOOL,
    TERM_BUDGET_EXHAUSTED,
    build_falsification_plan,
    default_investigation_strategies,
    discover_evidence_gaps,
    format_strategy_trace,
    select_investigation_strategy,
    switch_investigation_strategy,
)
from core.intelligence.strategies import StrategyPerformanceTracker


class TestInvestigationStrategy(unittest.TestCase):
    def test_01_strategy_contracts_valid_and_tool_gating(self) -> None:
        strats = default_investigation_strategies()
        for s in strats:
            self.assertIsNone(s.validate())
        fs_strat = next(s for s in strats if s.strategy_id == "filesystem_verification")
        self.assertFalse(fs_strat.is_available(available_tools=set()))
        self.assertTrue(fs_strat.is_available(available_tools={"filesystem"}))

    def test_02_gap_discovery_no_fabricated_gaps(self) -> None:
        h = ManagedHypothesis("h1", "File exists", "fs", status="supported", confidence=0.8)
        ev = EvidenceItem("e1", "exists=True", "f.txt", "stat", EvidenceType.INDEPENDENTLY_VERIFIED, "h1", verified=True)
        self.assertEqual(discover_evidence_gaps([h], [ev]), [])

    def test_03_gap_discovery_competing_and_contradiction(self) -> None:
        h1 = ManagedHypothesis("h1", "A", "m", status="unresolved")
        h2 = ManagedHypothesis("h2", "B", "m", status="unresolved")
        e_sup = EvidenceItem("e1", "yes", "s1", "m", EvidenceType.RETRIEVED_DOCUMENT, "h1", relationship="supports")
        e_con = EvidenceItem("e2", "no", "s2", "m", EvidenceType.RETRIEVED_DOCUMENT, "h1", relationship="contradicts")
        gaps = discover_evidence_gaps([h1, h2], [e_sup, e_con])
        types = {g.gap_type for g in gaps}
        self.assertIn("competing_undistinguished", types)
        self.assertIn("unexplained_contradiction", types)

    def test_04_strategy_selection_and_heuristic_label(self) -> None:
        h1 = ManagedHypothesis("h1", "A", "m", status="unresolved")
        h2 = ManagedHypothesis("h2", "B", "m", status="unresolved")
        gaps = discover_evidence_gaps([h1, h2], [])
        choice = select_investigation_strategy(gaps, available_tools={"filesystem"})
        self.assertEqual(choice.score_kind, "heuristic")
        self.assertEqual(choice.selected.strategy_id, "hypothesis_discrimination")
        self.assertIn("matches_gap=competing_undistinguished", choice.rationale)

    def test_05_active_falsification_detects_confirmation_bias(self) -> None:
        h1 = ManagedHypothesis("h1", "File is valid", "fs", status="tentative", confidence=0.45)
        h2 = ManagedHypothesis("h2", "File is corrupt", "fs", status="unresolved")
        e_sup = EvidenceItem("e1", "looks ok", "s1", "m", EvidenceType.RETRIEVED_DOCUMENT, "h1", relationship="supports")
        plan = build_falsification_plan(h1, [h1, h2], [e_sup])
        self.assertTrue(plan.confirmation_bias_risk)
        self.assertEqual(plan.recommended_strategy_id, "contradiction_search")

    def test_06_adaptive_switching_and_duplicate_prevention(self) -> None:
        budget = InvestigationBudget(max_selections=4, max_switches=2)
        excl = set()
        h1 = ManagedHypothesis("h1", "A", "m", status="unresolved")
        gaps = discover_evidence_gaps([h1], [])
        c1 = select_investigation_strategy(gaps, available_tools={"filesystem"}, excluded_ids=excl, budget=budget)
        c2 = switch_investigation_strategy(c1.selected.strategy_id, "tool_error", gaps, excluded_ids=excl, budget=budget, available_tools={"filesystem"})
        self.assertIsNotNone(c2.selected)
        self.assertNotEqual(c1.selected.strategy_id, c2.selected.strategy_id)
        self.assertIn("Budget:", format_strategy_trace(c2, budget))

    def test_07_budget_exhaustion_never_reports_resolved(self) -> None:
        budget = InvestigationBudget(max_selections=0, max_switches=0)
        choice = select_investigation_strategy([], budget=budget)
        self.assertIsNone(choice.selected)
        self.assertEqual(choice.termination_status, TERM_BUDGET_EXHAUSTED)

    def test_08_performance_tracker_advises_selection(self) -> None:
        tracker = StrategyPerformanceTracker(min_samples=3)
        for _ in range(3):
            tracker.record("direct_inspection", outcome="failed", verified=False)
            tracker.record("filesystem_verification", outcome="completed_verified", verified=True)
        h1 = ManagedHypothesis("h1", "Check", "fs", status="unresolved")
        gaps = discover_evidence_gaps([h1], [])
        choice = select_investigation_strategy(gaps, available_tools={"filesystem"}, performance_tracker=tracker)
        self.assertEqual(choice.selected.strategy_id, "filesystem_verification")


if __name__ == "__main__":
    unittest.main()
