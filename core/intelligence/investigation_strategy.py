"""Autonomous Investigation Strategy & Evidence Discovery for AETHRON (Phase 7.8).

Layered on top of Phase 7.7 ``evidence_investigation`` and Phase 5.7
``StrategyPerformanceTracker``. Selects feasible evidence-gathering strategies,
detects real evidence gaps, runs active falsification checks, and switches
strategies safely within explicit budgets.

Design invariants:
- Scoring is explicitly heuristic (never claims optimal information gain).
- Only exposes strategies executable with currently available tools.
- Never manufactures gaps just to generate more actions.
- Never reports ``budget_exhausted`` as successful resolution.
- No automatic source-code modification or uncontrolled loops.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from core.intelligence.evidence_investigation import EvidenceItem, EvidenceType, ManagedHypothesis
from core.intelligence.strategies import StrategyPerformanceTracker

# Explicit termination states.
TERM_RESOLVED_VERIFIED = "resolved_verified"
TERM_SUPPORTED_UNVERIFIED = "supported_unverified"
TERM_CONTRADICTED = "contradicted"
TERM_UNRESOLVED_MISSING = "unresolved_missing_evidence"
TERM_AMBIGUOUS = "ambiguous"
TERM_BLOCKED_TOOL = "blocked_tool"
TERM_BLOCKED_SAFETY = "blocked_safety"
TERM_TIMEOUT = "timeout"
TERM_CANCELLED = "cancelled"
TERM_BUDGET_EXHAUSTED = "budget_exhausted"


@dataclass
class InvestigationStrategy:
    """Validated contract for an executable investigation strategy."""

    strategy_id: str
    name: str
    problem_types: List[str]
    required_tools: List[str] = field(default_factory=list)
    expected_info_value: float = 0.7
    cost: float = 0.2
    safety_class: str = "read_only"  # read_only | bounded | unsafe
    version: int = 1
    provenance: str = "builtin"

    def validate(self) -> Optional[str]:
        if not (self.strategy_id or "").strip():
            return "strategy_id must be non-empty."
        if not (self.name or "").strip():
            return "name must be non-empty."
        if not self.problem_types:
            return "problem_types must be non-empty."
        if self.safety_class not in ("read_only", "bounded", "unsafe"):
            return "Invalid safety_class."
        return None

    def is_available(self, available_tools: Optional[Set[str]] = None) -> bool:
        if self.safety_class == "unsafe":
            return False
        if not self.required_tools:
            return True
        if available_tools is None:
            return True
        return all(t in available_tools for t in self.required_tools)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "name": self.name,
            "problem_types": list(self.problem_types),
            "required_tools": list(self.required_tools),
            "expected_info_value": round(self.expected_info_value, 3),
            "cost": round(self.cost, 3),
            "safety_class": self.safety_class,
            "version": self.version,
            "provenance": self.provenance,
        }


def default_investigation_strategies() -> List[InvestigationStrategy]:
    return [
        InvestigationStrategy("filesystem_verification", "Filesystem Verification", ["unverified_leading_assumption", "direct_check"], required_tools=["filesystem"], expected_info_value=0.85, cost=0.10),
        InvestigationStrategy("direct_inspection", "Direct Evidence Inspection", ["unverified_leading_assumption", "general"], required_tools=[], expected_info_value=0.75, cost=0.15),
        InvestigationStrategy("hypothesis_discrimination", "Hypothesis Discrimination", ["competing_undistinguished"], required_tools=[], expected_info_value=0.90, cost=0.25),
        InvestigationStrategy("contradiction_search", "Contradiction Search", ["unexplained_contradiction", "confirmation_bias"], required_tools=[], expected_info_value=0.85, cost=0.25),
        InvestigationStrategy("cross_source_comparison", "Cross-Source Comparison", ["unreliable_source_only"], required_tools=["research"], expected_info_value=0.80, cost=0.35),
        InvestigationStrategy("research_retrieval", "Research Retrieval", ["correlation_not_causation", "general"], required_tools=["research"], expected_info_value=0.70, cost=0.40),
        InvestigationStrategy("missing_info_clarification", "Missing Info Clarification", ["missing_evidence", "fallback"], required_tools=[], expected_info_value=0.75, cost=0.15),
    ]


@dataclass
class EvidenceGap:
    gap_id: str
    gap_type: str
    hypothesis_ids: List[str]
    missing_evidence: str
    why_it_matters: str
    priority: float
    status: str = "open"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gap_id": self.gap_id,
            "gap_type": self.gap_type,
            "hypothesis_ids": list(self.hypothesis_ids),
            "missing_evidence": self.missing_evidence,
            "why_it_matters": self.why_it_matters,
            "priority": round(self.priority, 3),
            "status": self.status,
        }


def discover_evidence_gaps(
    hypotheses: Sequence[ManagedHypothesis],
    evidence_items: Sequence[EvidenceItem],
) -> List[EvidenceGap]:
    """Deterministically identify real evidence gaps (never fabricates filler gaps)."""
    gaps: List[EvidenceGap] = []
    ev_by_hyp: Dict[str, List[EvidenceItem]] = {}
    for e in evidence_items:
        ev_by_hyp.setdefault(e.hypothesis_id, []).append(e)

    active = [h for h in hypotheses if h.status != "contradicted"]
    if len(active) >= 2:
        undist = [h.hypothesis_id for h in active if h.status in ("unresolved", "tentative")]
        if len(undist) >= 2:
            gaps.append(EvidenceGap(
                f"egap_{uuid.uuid4().hex[:8]}", "competing_undistinguished", undist,
                "Evidence that predicts differently across active hypotheses.",
                "Multiple explanations remain equally plausible.", 0.90,
            ))

    for h in active:
        items = [e for e in ev_by_hyp.get(h.hypothesis_id, []) if not e.is_duplicate]
        has_sup = any(e.relationship == "supports" for e in items)
        has_con = any(e.relationship == "contradicts" for e in items)
        if has_sup and has_con:
            gaps.append(EvidenceGap(
                f"egap_{uuid.uuid4().hex[:8]}", "unexplained_contradiction", [h.hypothesis_id],
                "Authoritative check resolving supporting vs contradicting evidence.",
                "Contradiction prevents confident conclusion.", 0.88,
            ))
        elif h.status in ("unresolved", "tentative") and not any(e.verified and e.direct_observation for e in items):
            if items and all(e.source_reliability == "low" for e in items):
                gaps.append(EvidenceGap(
                    f"egap_{uuid.uuid4().hex[:8]}", "unreliable_source_only", [h.hypothesis_id],
                    "Independent reliable source to corroborate low-reliability input.",
                    "Current evidence relies solely on low-reliability inputs.", 0.78,
                ))
            else:
                gaps.append(EvidenceGap(
                    f"egap_{uuid.uuid4().hex[:8]}", "unverified_leading_assumption", [h.hypothesis_id],
                    "Direct or independently verified observation.",
                    "Hypothesis lacks independent verification.", 0.72,
                ))

    gaps.sort(key=lambda g: g.priority, reverse=True)
    return gaps


@dataclass
class FalsificationPlan:
    leading_hypothesis_id: str
    contradicting_observation: str
    competing_hypothesis_ids: List[str]
    confirmation_bias_risk: bool
    recommended_strategy_id: str
    rationale: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "leading_hypothesis_id": self.leading_hypothesis_id,
            "contradicting_observation": self.contradicting_observation,
            "competing_hypothesis_ids": list(self.competing_hypothesis_ids),
            "confirmation_bias_risk": self.confirmation_bias_risk,
            "recommended_strategy_id": self.recommended_strategy_id,
            "rationale": self.rationale,
        }


def build_falsification_plan(
    leading: ManagedHypothesis,
    all_hypotheses: Sequence[ManagedHypothesis],
    evidence_items: Sequence[EvidenceItem],
) -> FalsificationPlan:
    """Explicitly check confirmation bias and plan a bounded falsification step."""
    items = [e for e in evidence_items if e.hypothesis_id == leading.hypothesis_id and not e.is_duplicate]
    has_sup = any(e.relationship == "supports" for e in items)
    has_con_check = any(e.relationship == "contradicts" for e in items)
    bias_risk = has_sup and not has_con_check
    competitors = [h.hypothesis_id for h in all_hypotheses if h.hypothesis_id != leading.hypothesis_id and h.status != "contradicted"]
    return FalsificationPlan(
        leading_hypothesis_id=leading.hypothesis_id,
        contradicting_observation=f"An independent direct observation contradicting '{leading.statement}'.",
        competing_hypothesis_ids=competitors,
        confirmation_bias_risk=bias_risk,
        recommended_strategy_id="contradiction_search" if bias_risk else "hypothesis_discrimination",
        rationale=(
            "All current evidence supports the leading hypothesis with no contradiction check."
            if bias_risk
            else "Seek evidence distinguishing remaining active hypotheses."
        ),
    )


@dataclass
class InvestigationBudget:
    max_selections: int = 5
    max_switches: int = 3
    max_repeated_actions: int = 1
    selections_used: int = 0
    switches_used: int = 0

    def exhausted(self) -> bool:
        return self.selections_used >= self.max_selections


@dataclass
class StrategyChoice:
    selected: Optional[InvestigationStrategy]
    alternatives: List[str]
    rationale: str
    termination_status: Optional[str] = None
    score_kind: str = "heuristic"  # Explicitly labeled heuristic — not optimal info gain.


def select_investigation_strategy(
    gaps: Sequence[EvidenceGap],
    *,
    strategies: Optional[Sequence[InvestigationStrategy]] = None,
    available_tools: Optional[Set[str]] = None,
    excluded_ids: Optional[Set[str]] = None,
    budget: Optional[InvestigationBudget] = None,
    performance_tracker: Optional[StrategyPerformanceTracker] = None,
) -> StrategyChoice:
    """Deterministically select a feasible investigation strategy with rationale."""
    if budget is not None and budget.exhausted():
        return StrategyChoice(None, [], "Investigation budget exhausted.", termination_status=TERM_BUDGET_EXHAUSTED)

    pool = list(strategies if strategies is not None else default_investigation_strategies())
    excl = set(excluded_ids or ())
    feasible = [s for s in pool if s.strategy_id not in excl and s.is_available(available_tools)]
    if not feasible:
        return StrategyChoice(None, [], "No feasible investigation strategy available with current tools/exclusions.", termination_status=TERM_BLOCKED_TOOL)

    top_gap_type = gaps[0].gap_type if gaps else "general"
    scored: List[Tuple[float, InvestigationStrategy, str]] = []
    for s in feasible:
        score = 0.50 * s.expected_info_value - 0.25 * s.cost
        reasons = [f"info={s.expected_info_value:.2f}", f"cost={s.cost:.2f}"]
        if top_gap_type in s.problem_types:
            score += 0.35
            reasons.append(f"matches_gap={top_gap_type}")
        if performance_tracker is not None:
            perf = performance_tracker.get(s.strategy_id)
            if perf.sufficient_sample(3):
                vr = perf.verified_success_rate or 0.0
                score += (vr - 0.5) * 0.20
                reasons.append(f"hist_vr={vr:.2f}")
        scored.append((round(score, 3), s, ", ".join(reasons)))

    scored.sort(key=lambda t: t[0], reverse=True)
    best_score, best_s, best_reason = scored[0]
    if budget is not None:
        budget.selections_used += 1
    return StrategyChoice(
        selected=best_s,
        alternatives=[s.strategy_id for _, s, _ in scored[1:4]],
        rationale=f"Heuristic score={best_score:.3f} ({best_reason}).",
        score_kind="heuristic",
    )


def switch_investigation_strategy(
    current_strategy_id: str,
    failure_reason: str,
    gaps: Sequence[EvidenceGap],
    *,
    excluded_ids: Set[str],
    budget: InvestigationBudget,
    available_tools: Optional[Set[str]] = None,
    strategies: Optional[Sequence[InvestigationStrategy]] = None,
) -> StrategyChoice:
    """Safely switch to a non-repeated alternative strategy within budget."""
    excluded_ids.add(current_strategy_id)
    if budget.switches_used >= budget.max_switches:
        return StrategyChoice(None, [], f"Switch limit reached after '{failure_reason}'.", termination_status=TERM_BUDGET_EXHAUSTED)
    budget.switches_used += 1
    return select_investigation_strategy(
        gaps, strategies=strategies, available_tools=available_tools, excluded_ids=excluded_ids, budget=budget,
    )


def format_strategy_trace(choice: StrategyChoice, budget: Optional[InvestigationBudget] = None) -> str:
    sid = choice.selected.strategy_id if choice.selected else f"NONE ({choice.termination_status})"
    lines = [
        f"Strategy: {sid} | Mode: {choice.score_kind}",
        f"Rationale: {choice.rationale}",
        f"Alternatives: {', '.join(choice.alternatives) if choice.alternatives else 'none'}",
    ]
    if budget is not None:
        lines.append(f"Budget: selections={budget.selections_used}/{budget.max_selections}, switches={budget.switches_used}/{budget.max_switches}")
    return "\n".join(lines)
