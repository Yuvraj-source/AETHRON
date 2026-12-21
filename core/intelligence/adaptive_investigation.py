"""Integrated Adaptive Investigation Loop for AETHRON (Phase 7.9).

Unites Phase 7.7 (``evidence_investigation``) and Phase 7.8
(``investigation_strategy``) into a single bounded, inspectable, adaptive
investigation runner.

Design invariants:
- Actually executes the selected Phase 7.8 strategy (never fixed-path mock).
- Triggers active falsification when confirmation-bias risk is detected.
- Switches strategies on failure, unavailability, or duplicate evidence,
  recording the exact reason for every switch.
- Never promotes model interpretations or simulations to verified facts.
- Never reports ``budget_exhausted`` or unverified confidence as resolved.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from core.intelligence.evidence_investigation import (
    EvidenceItem,
    EvidenceType,
    ManagedHypothesis,
    mark_duplicate_evidence,
    revise_hypothesis_with_evidence,
    summarize_investigation_evidence,
)
from core.intelligence.investigation_strategy import (
    InvestigationBudget,
    InvestigationStrategy,
    TERM_AMBIGUOUS,
    TERM_BLOCKED_TOOL,
    TERM_BUDGET_EXHAUSTED,
    TERM_CANCELLED,
    TERM_CONTRADICTED,
    TERM_RESOLVED_VERIFIED,
    TERM_SUPPORTED_UNVERIFIED,
    TERM_TIMEOUT,
    TERM_UNRESOLVED_MISSING,
    build_falsification_plan,
    default_investigation_strategies,
    discover_evidence_gaps,
    select_investigation_strategy,
    switch_investigation_strategy,
)
from core.intelligence.strategies import StrategyPerformanceTracker


@dataclass
class AdaptiveInvestigationRequest:
    investigation_id: str
    question: str
    hypotheses: List[ManagedHypothesis]
    available_tools: Optional[Set[str]] = None
    max_steps: int = 5
    max_switches: int = 3
    timeout_seconds: float = 60.0
    execution_mode: str = "deterministic_fixture"  # deterministic_fixture | live_local_model | live_tool_execution

    def validate(self) -> Optional[str]:
        if not (self.investigation_id or "").strip():
            return "investigation_id must be non-empty."
        if not (self.question or "").strip():
            return "question must be non-empty."
        if not self.hypotheses:
            return "At least one hypothesis is required."
        if self.max_steps < 1:
            return "max_steps must be >= 1."
        return None


@dataclass
class AdaptiveStepRecord:
    step_index: int
    strategy_id: str
    rationale: str
    evidence_ids: List[str] = field(default_factory=list)
    duplicate_found: bool = False
    revisions_applied: int = 0
    falsification_checked: bool = False
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_index": self.step_index,
            "strategy_id": self.strategy_id,
            "rationale": self.rationale,
            "evidence_ids": list(self.evidence_ids),
            "duplicate_found": self.duplicate_found,
            "revisions_applied": self.revisions_applied,
            "falsification_checked": self.falsification_checked,
            "error": self.error,
        }


@dataclass
class AdaptiveInvestigationResult:
    investigation_id: str
    question: str
    termination_status: str
    resolved_verified: bool
    termination_reason: str
    evidence_summary: Dict[str, Any]
    steps: List[AdaptiveStepRecord]
    strategy_switches: List[Dict[str, Any]]
    budget: Dict[str, int]
    execution_mode: str
    latency_seconds: float
    trace: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "investigation_id": self.investigation_id,
            "question": self.question,
            "termination_status": self.termination_status,
            "resolved_verified": self.resolved_verified,
            "termination_reason": self.termination_reason,
            "evidence_summary": dict(self.evidence_summary),
            "steps": [s.to_dict() for s in self.steps],
            "strategy_switches": list(self.strategy_switches),
            "budget": dict(self.budget),
            "execution_mode": self.execution_mode,
            "latency_seconds": round(self.latency_seconds, 4),
            "trace": list(self.trace),
        }


class AdaptiveInvestigationRunner:
    """Executes bounded, adaptive evidence-grounded investigations."""

    def __init__(
        self,
        *,
        strategies: Optional[Sequence[InvestigationStrategy]] = None,
        performance_tracker: Optional[StrategyPerformanceTracker] = None,
    ) -> None:
        self.strategies = list(strategies if strategies is not None else default_investigation_strategies())
        self.performance_tracker = performance_tracker
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def reset_cancel(self) -> None:
        self._cancel.clear()

    def run(
        self,
        request: AdaptiveInvestigationRequest,
        executor_fn: Callable[[InvestigationStrategy, List[ManagedHypothesis], Dict[str, Any]], List[EvidenceItem]],
        *,
        initial_evidence: Optional[Sequence[EvidenceItem]] = None,
        adaptive: bool = True,
    ) -> AdaptiveInvestigationResult:
        err = request.validate()
        if err:
            raise ValueError(f"Invalid AdaptiveInvestigationRequest: {err}")

        t0 = time.monotonic()
        budget = InvestigationBudget(max_selections=request.max_steps, max_switches=request.max_switches)
        evidence: List[EvidenceItem] = list(initial_evidence or ())
        mark_duplicate_evidence(evidence)
        steps: List[AdaptiveStepRecord] = []
        switches: List[Dict[str, Any]] = []
        excluded: Set[str] = set()
        trace: List[Dict[str, Any]] = []
        current_choice = None

        def _finish(status: str, reason: str) -> AdaptiveInvestigationResult:
            summ = summarize_investigation_evidence(request.hypotheses, evidence)
            return AdaptiveInvestigationResult(
                investigation_id=request.investigation_id,
                question=request.question,
                termination_status=status,
                resolved_verified=(status == TERM_RESOLVED_VERIFIED),
                termination_reason=reason,
                evidence_summary=summ,
                steps=steps,
                strategy_switches=switches,
                budget={
                    "selections_used": budget.selections_used,
                    "max_selections": budget.max_selections,
                    "switches_used": budget.switches_used,
                    "max_switches": budget.max_switches,
                },
                execution_mode=request.execution_mode,
                latency_seconds=time.monotonic() - t0,
                trace=trace,
            )

        for step_idx in range(1, request.max_steps + 1):
            if self._cancel.is_set():
                trace.append({"step": step_idx, "event": "cancelled"})
                return _finish(TERM_CANCELLED, "Cancelled by user.")
            if (time.monotonic() - t0) > request.timeout_seconds:
                trace.append({"step": step_idx, "event": "timeout"})
                return _finish(TERM_TIMEOUT, f"Timeout exceeded ({request.timeout_seconds:.2f}s).")

            gaps = discover_evidence_gaps(request.hypotheses, evidence)
            falsification_note = False

            # Check active falsification on leading tentative hypothesis.
            if adaptive and request.hypotheses:
                active = [h for h in request.hypotheses if h.status != "contradicted"]
                if active:
                    leading = max(active, key=lambda h: h.confidence)
                    fplan = build_falsification_plan(leading, request.hypotheses, evidence)
                    if fplan.confirmation_bias_risk and "contradiction_search" not in excluded:
                        falsification_note = True
                        gaps = sorted(
                            gaps + [],
                            key=lambda g: g.priority,
                            reverse=True,
                        )
                        trace.append({"step": step_idx, "event": "falsification_triggered", "hypothesis": leading.hypothesis_id})

            if current_choice is None:
                if adaptive and falsification_note:
                    c_strat = next((s for s in self.strategies if s.strategy_id == "contradiction_search" and s.is_available(request.available_tools)), None)
                    if c_strat is not None and not budget.exhausted():
                        budget.selections_used += 1
                        from core.intelligence.investigation_strategy import StrategyChoice
                        current_choice = StrategyChoice(c_strat, [], "Active falsification triggered by confirmation-bias risk.")
                if current_choice is None:
                    current_choice = select_investigation_strategy(
                        gaps,
                        strategies=self.strategies,
                        available_tools=request.available_tools,
                        excluded_ids=excluded,
                        budget=budget,
                        performance_tracker=self.performance_tracker,
                    )

            if current_choice.selected is None:
                return _finish(current_choice.termination_status or TERM_BLOCKED_TOOL, current_choice.rationale)

            strat = current_choice.selected
            trace.append({"step": step_idx, "event": "execute_strategy", "strategy": strat.strategy_id})

            try:
                new_items = list(executor_fn(strat, request.hypotheses, {"gaps": [g.to_dict() for g in gaps], "falsification": falsification_note}) or [])
            except Exception as exc:
                err_msg = str(exc)
                steps.append(AdaptiveStepRecord(step_idx, strat.strategy_id, current_choice.rationale, falsification_checked=falsification_note, error=err_msg))
                if not adaptive:
                    return _finish(TERM_UNRESOLVED_MISSING, f"Strategy '{strat.strategy_id}' failed: {err_msg}")
                prev_id = strat.strategy_id
                nxt = switch_investigation_strategy(prev_id, err_msg, gaps, excluded_ids=excluded, budget=budget, available_tools=request.available_tools, strategies=self.strategies)
                if nxt.selected is None:
                    return _finish(nxt.termination_status or TERM_BUDGET_EXHAUSTED, nxt.rationale)
                switches.append({"from": prev_id, "to": nxt.selected.strategy_id, "reason": f"strategy_error:{err_msg}"})
                current_choice = nxt
                continue

            if not new_items:
                steps.append(AdaptiveStepRecord(step_idx, strat.strategy_id, current_choice.rationale, falsification_checked=falsification_note, error="no_evidence_returned"))
                if not adaptive:
                    return _finish(TERM_UNRESOLVED_MISSING, "No evidence returned.")
                prev_id = strat.strategy_id
                nxt = switch_investigation_strategy(prev_id, "no_evidence_returned", gaps, excluded_ids=excluded, budget=budget, available_tools=request.available_tools, strategies=self.strategies)
                if nxt.selected is None:
                    return _finish(nxt.termination_status or TERM_UNRESOLVED_MISSING, nxt.rationale)
                switches.append({"from": prev_id, "to": nxt.selected.strategy_id, "reason": "no_evidence_returned"})
                current_choice = nxt
                continue

            evidence.extend(new_items)
            mark_duplicate_evidence(evidence)
            dup_found = all(it.is_duplicate for it in new_items)
            rev_count = 0
            for it in new_items:
                for h in request.hypotheses:
                    if revise_hypothesis_with_evidence(h, it) is not None:
                        rev_count += 1

            steps.append(AdaptiveStepRecord(
                step_idx, strat.strategy_id, current_choice.rationale,
                evidence_ids=[it.evidence_id for it in new_items],
                duplicate_found=dup_found,
                revisions_applied=rev_count,
                falsification_checked=falsification_note,
            ))

            if dup_found and adaptive:
                prev_id = strat.strategy_id
                nxt = switch_investigation_strategy(prev_id, "duplicate_evidence", gaps, excluded_ids=excluded, budget=budget, available_tools=request.available_tools, strategies=self.strategies)
                if nxt.selected is None:
                    return _finish(TERM_UNRESOLVED_MISSING, "Only duplicate evidence returned; no alternative strategy remains.")
                switches.append({"from": prev_id, "to": nxt.selected.strategy_id, "reason": "duplicate_evidence"})
                current_choice = nxt
                continue

            # Check termination conditions honestly.
            supported = [h for h in request.hypotheses if h.status == "supported" and not h.confounders]
            contradicted = [h for h in request.hypotheses if h.status == "contradicted"]
            if supported:
                has_verified = any(e.verified and e.direct_observation and not e.is_duplicate for e in evidence)
                if has_verified:
                    return _finish(TERM_RESOLVED_VERIFIED, f"Hypothesis '{supported[0].hypothesis_id}' supported by independent verified evidence.")
                return _finish(TERM_SUPPORTED_UNVERIFIED, "Hypothesis supported but lacks independent verified evidence.")
            if len(contradicted) == len(request.hypotheses):
                return _finish(TERM_CONTRADICTED, "All candidate hypotheses were contradicted by evidence.")

            # Reset choice so next step re-evaluates gaps & falsification dynamically.
            if adaptive:
                excluded.add(strat.strategy_id)
                current_choice = None

        return _finish(TERM_BUDGET_EXHAUSTED, f"Reached max_steps ({request.max_steps}) without verified resolution.")


def format_adaptive_report(result: AdaptiveInvestigationResult) -> str:
    lines = [
        f"Adaptive Investigation: {result.investigation_id} | Mode: {result.execution_mode}",
        f"Question: {result.question}",
        f"Termination: {result.termination_status} (resolved_verified={result.resolved_verified})",
        f"Reason: {result.termination_reason}",
        f"Steps: {len(result.steps)} | Switches: {len(result.strategy_switches)} | Latency: {result.latency_seconds:.4f}s",
        f"Evidence: total={result.evidence_summary.get('evidence_total', 0)}, independent={result.evidence_summary.get('independent_external_count', 0)}, duplicates={result.evidence_summary.get('duplicate_count', 0)}",
    ]
    return "\n".join(lines)
