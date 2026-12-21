"""Adaptive Cognitive Strategies, Versioning & Experiments (Phase 5.7).

Structured, inspectable, reversible strategy layer integrated with AETHRON's
existing ``IntegratedCognitiveLoop``, ``ExperienceStore``, ``SafetyPolicy``,
and ``VerificationEngine``.

Design invariants:
- No self-modifying source code, model weights, identity, or safety policies.
- Unavailable tools are never reported as executable capabilities.
- Never promotes a strategy from a single experience.
- Never counts unverified completion as verified success.
- Strategy switching is strictly bounded and never bypasses approvals/safety.
- Never claims optimality without comparative held-out evidence.
"""

from __future__ import annotations

import copy
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from core.intelligence.goals import GoalSpec

# Canonical switch trigger reasons.
SWITCH_REPEATED_FAILURE = "repeated_failure"
SWITCH_MISSING_CAPABILITY = "missing_capability"
SWITCH_CONTRADICTION = "contradiction"
SWITCH_UNRESOLVED_GAP = "unresolved_gap"
SWITCH_NO_PROGRESS = "no_progress"
SWITCH_TOOL_FAILURE = "tool_failure"
SWITCH_TIMEOUT = "timeout"
SWITCH_VERIFICATION_FAILURE = "verification_failure"
SWITCH_ENV_CHANGE = "unexpected_environment_change"


@dataclass
class CognitiveStrategy:
    """Structured, inspectable contract for a cognitive problem-solving strategy."""

    strategy_id: str
    name: str
    problem_category: str
    version: int = 1
    description: str = ""
    applicability_conditions: List[str] = field(default_factory=list)
    required_capabilities: List[str] = field(default_factory=list)
    expected_benefits: List[str] = field(default_factory=list)
    known_risks: List[str] = field(default_factory=list)
    execution_steps: List[str] = field(default_factory=list)
    evidence_requirements: List[str] = field(default_factory=list)
    verification_requirements: List[str] = field(default_factory=list)
    recovery_approach: str = "bounded_retry_then_report"
    max_retries: int = 1
    timeout_seconds: float = 30.0
    requires_approval: bool = False
    status: str = "active"  # active | deprecated | rolled_back
    provenance: str = "builtin"
    rejection_reason: str = ""

    def validate(self) -> Optional[str]:
        if not (self.strategy_id or "").strip():
            return "strategy_id must be non-empty."
        if not (self.name or "").strip():
            return "name must be non-empty."
        if not (self.problem_category or "").strip():
            return "problem_category must be non-empty."
        if self.version < 1:
            return "version must be >= 1."
        if self.max_retries < 0:
            return "max_retries must be >= 0."
        if self.timeout_seconds <= 0:
            return "timeout_seconds must be > 0."
        return None

    def missing_capabilities(self, capabilities: Optional[Dict[str, Any]] = None) -> List[str]:
        caps = capabilities or {}
        missing: List[str] = []
        for req in self.required_capabilities:
            if not bool(caps.get(req, False)):
                missing.append(req)
        return missing

    def is_feasible(self, capabilities: Optional[Dict[str, Any]] = None) -> bool:
        return self.status == "active" and len(self.missing_capabilities(capabilities)) == 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "name": self.name,
            "problem_category": self.problem_category,
            "version": self.version,
            "description": self.description,
            "applicability_conditions": list(self.applicability_conditions),
            "required_capabilities": list(self.required_capabilities),
            "expected_benefits": list(self.expected_benefits),
            "known_risks": list(self.known_risks),
            "execution_steps": list(self.execution_steps),
            "evidence_requirements": list(self.evidence_requirements),
            "verification_requirements": list(self.verification_requirements),
            "recovery_approach": self.recovery_approach,
            "max_retries": self.max_retries,
            "timeout_seconds": self.timeout_seconds,
            "requires_approval": self.requires_approval,
            "status": self.status,
            "provenance": self.provenance,
            "rejection_reason": self.rejection_reason,
        }


def default_strategy_library() -> List[CognitiveStrategy]:
    """Small, genuine built-in library derived from existing AETHRON behavior."""
    return [
        CognitiveStrategy(
            strategy_id="direct_execute",
            name="Direct Execution",
            problem_category="general",
            description="Execute a simple, low-risk goal directly when no blocking gaps exist.",
            applicability_conditions=["low_risk", "no_blocking_gaps"],
            expected_benefits=["Low latency", "Minimal overhead"],
            known_risks=["May miss unstated requirements"],
            execution_steps=["execute_action", "verify_result"],
            verification_requirements=["Check explicit execution status"],
            recovery_approach="bounded_retry_then_switch",
            max_retries=1,
            timeout_seconds=30.0,
        ),
        CognitiveStrategy(
            strategy_id="verify_before_report",
            name="Verify Before Reporting",
            problem_category="general",
            description="Require independent verification before declaring completion.",
            applicability_conditions=["verification_required", "high_trust_output"],
            expected_benefits=["Reduces unsupported claims"],
            known_risks=["Slower than direct execution"],
            execution_steps=["execute_action", "independent_verify", "report_honestly"],
            evidence_requirements=["Independent check or tool output"],
            verification_requirements=["Must pass VerificationEngine check"],
            recovery_approach="switch_to_evidence_first",
            max_retries=1,
            timeout_seconds=45.0,
        ),
        CognitiveStrategy(
            strategy_id="evidence_first",
            name="Evidence-First Observation",
            problem_category="uncertainty",
            description="Observe or gather missing evidence before attempting execution.",
            applicability_conditions=["knowledge_gap_present", "conflicting_evidence"],
            expected_benefits=["Reduces guesswork and wasted retries"],
            known_risks=["May block if observation unavailable or denied"],
            execution_steps=["detect_gap", "plan_observation", "evaluate_evidence", "reassess"],
            evidence_requirements=["Fresh observation or explicit confirmation"],
            verification_requirements=["Evidence evaluated conservatively"],
            recovery_approach="clarify_missing_info",
            max_retries=1,
            timeout_seconds=30.0,
        ),
        CognitiveStrategy(
            strategy_id="clarify_missing_info",
            name="Clarify Missing Information",
            problem_category="clarification",
            description="Ask the user for missing information when sensors/sources cannot resolve a gap.",
            applicability_conditions=["ambiguous_goal", "missing_capability", "unresolved_gap"],
            expected_benefits=["Avoids hallucination and unsafe guessing"],
            known_risks=["Requires user turn"],
            execution_steps=["formulate_question", "pause_for_user"],
            verification_requirements=["Explicit user answer recorded"],
            recovery_approach="report_honest_blockage",
            max_retries=0,
            timeout_seconds=10.0,
        ),
        CognitiveStrategy(
            strategy_id="research_before_execution",
            name="Research Before Execution",
            problem_category="research",
            description="Gather cited sources and check consistency before synthesizing.",
            applicability_conditions=["research_goal", "external_facts_needed"],
            required_capabilities=["research_available"],
            expected_benefits=["Source-grounded answers with citations"],
            known_risks=["External sources may be blocked or conflicting"],
            execution_steps=["retrieve_sources", "extract_findings", "verify_citations", "synthesize"],
            evidence_requirements=["At least one usable source URL"],
            verification_requirements=["Citations preserved; conflicts flagged"],
            recovery_approach="clarify_missing_info",
            max_retries=1,
            timeout_seconds=60.0,
        ),
        CognitiveStrategy(
            strategy_id="plan_then_execute",
            name="Plan Then Execute (Coordinator)",
            problem_category="multi_step_goal",
            description="Decompose complex goals into bounded specialist tasks via Master AgentCoordinator.",
            applicability_conditions=["multi_step_goal", "complexity_high"],
            expected_benefits=["Structured decomposition and independent review"],
            known_risks=["Higher resource/time cost"],
            execution_steps=["decompose_goal", "delegate_specialists", "review_outputs", "synthesize"],
            evidence_requirements=["Per-step results collected"],
            verification_requirements=["Reviewer checks evidence and conflicts"],
            recovery_approach="bounded_retry_then_clarify",
            max_retries=1,
            timeout_seconds=90.0,
        ),
        CognitiveStrategy(
            strategy_id="retry_or_fallback_tool",
            name="Alternative Tool Fallback",
            problem_category="recovery",
            description="Switch to an alternative feasible tool or method after a primary failure.",
            applicability_conditions=["tool_failure", "repeated_failure"],
            expected_benefits=["Recovers from localized tool errors"],
            known_risks=["Alternative may have lower fidelity"],
            execution_steps=["diagnose_failure", "select_feasible_alternative", "execute", "verify"],
            verification_requirements=["Report which fallback tool was used"],
            recovery_approach="clarify_missing_info",
            max_retries=1,
            timeout_seconds=45.0,
        ),
    ]


@dataclass
class StrategyPerformance:
    """Conservative multi-task performance record for one strategy."""

    strategy_id: str
    attempts: int = 0
    successes: int = 0
    verified_successes: int = 0
    unverified_completions: int = 0
    failures: int = 0
    recovery_successes: int = 0
    repeated_failures: int = 0
    uncertainty_attempts: int = 0
    total_duration_seconds: float = 0.0
    category_counts: Dict[str, int] = field(default_factory=dict)

    def record(
        self,
        *,
        outcome: str,
        verified: bool,
        category: str = "general",
        duration_seconds: float = 0.0,
        recovered: bool = False,
        repeated_failure: bool = False,
        under_uncertainty: bool = False,
    ) -> None:
        self.attempts += 1
        self.total_duration_seconds += max(0.0, float(duration_seconds))
        self.category_counts[category] = self.category_counts.get(category, 0) + 1
        if under_uncertainty:
            self.uncertainty_attempts += 1
        if repeated_failure:
            self.repeated_failures += 1

        if outcome in ("completed_verified", "verified_success") and verified:
            self.successes += 1
            self.verified_successes += 1
            if recovered:
                self.recovery_successes += 1
        elif outcome in ("completed_unverified", "unverified_success"):
            # Unverified completion is NEVER counted as verified success.
            self.unverified_completions += 1
        elif outcome in ("failed", "failure", "limit_exhausted", "timeout"):
            self.failures += 1

    @property
    def success_rate(self) -> Optional[float]:
        return round(self.successes / self.attempts, 3) if self.attempts else None

    @property
    def verified_success_rate(self) -> Optional[float]:
        return round(self.verified_successes / self.attempts, 3) if self.attempts else None

    @property
    def failure_rate(self) -> Optional[float]:
        return round(self.failures / self.attempts, 3) if self.attempts else None

    @property
    def recovery_effectiveness(self) -> Optional[float]:
        return round(self.recovery_successes / self.attempts, 3) if self.attempts else None

    @property
    def avg_duration_seconds(self) -> float:
        return round(self.total_duration_seconds / self.attempts, 4) if self.attempts else 0.0

    def sufficient_sample(self, min_samples: int = 3) -> bool:
        return self.attempts >= max(1, int(min_samples))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "attempts": self.attempts,
            "success_rate": self.success_rate,
            "verified_success_rate": self.verified_success_rate,
            "unverified_completions": self.unverified_completions,
            "failure_rate": self.failure_rate,
            "recovery_effectiveness": self.recovery_effectiveness,
            "repeated_failures": self.repeated_failures,
            "avg_duration_seconds": self.avg_duration_seconds,
            "category_counts": dict(self.category_counts),
        }


class StrategyPerformanceTracker:
    """Tracks conservative multi-task metrics across strategies."""

    def __init__(self, min_samples: int = 3) -> None:
        self.min_samples = max(1, int(min_samples))
        self._stats: Dict[str, StrategyPerformance] = {}

    def record(self, strategy_id: str, **kwargs: Any) -> StrategyPerformance:
        perf = self._stats.get(strategy_id)
        if perf is None:
            perf = StrategyPerformance(strategy_id=strategy_id)
            self._stats[strategy_id] = perf
        perf.record(**kwargs)
        return perf

    def get(self, strategy_id: str) -> StrategyPerformance:
        return self._stats.get(strategy_id, StrategyPerformance(strategy_id=strategy_id))

    def all_stats(self) -> Dict[str, Dict[str, Any]]:
        return {k: v.to_dict() for k, v in self._stats.items()}


class StrategyRegistry:
    """Versioned, rollback-capable registry of cognitive strategies."""

    def __init__(self, initial: Optional[Sequence[CognitiveStrategy]] = None) -> None:
        self._current: Dict[str, CognitiveStrategy] = {}
        self._history: Dict[str, List[CognitiveStrategy]] = {}
        for s in (initial if initial is not None else default_strategy_library()):
            self.register(s)

    def register(self, strategy: CognitiveStrategy) -> None:
        err = strategy.validate()
        if err:
            raise ValueError(f"Invalid strategy: {err}")
        sid = strategy.strategy_id
        if sid in self._current:
            self._history.setdefault(sid, []).append(copy.deepcopy(self._current[sid]))
        self._current[sid] = copy.deepcopy(strategy)

    def get(self, strategy_id: str) -> Optional[CognitiveStrategy]:
        s = self._current.get(strategy_id)
        return copy.deepcopy(s) if s else None

    def list_active(self) -> List[CognitiveStrategy]:
        return [copy.deepcopy(s) for s in self._current.values() if s.status == "active"]

    def update_strategy(self, strategy_id: str, **updates: Any) -> CognitiveStrategy:
        cur = self._current.get(strategy_id)
        if cur is None:
            raise KeyError(f"Strategy '{strategy_id}' not found.")
        self._history.setdefault(strategy_id, []).append(copy.deepcopy(cur))
        new_strat = copy.deepcopy(cur)
        for k, v in updates.items():
            if k in ("strategy_id", "version"):
                continue
            if hasattr(new_strat, k):
                setattr(new_strat, k, v)
        new_strat.version = cur.version + 1
        new_strat.status = "active"
        err = new_strat.validate()
        if err:
            raise ValueError(f"Updated strategy invalid: {err}")
        self._current[strategy_id] = new_strat
        return copy.deepcopy(new_strat)

    def detect_regression(
        self,
        new_perf: StrategyPerformance,
        baseline_perf: StrategyPerformance,
        *,
        min_samples: int = 3,
        drop_threshold: float = 0.15,
    ) -> bool:
        """Conservatively detect regression only with sufficient samples."""
        if not (new_perf.sufficient_sample(min_samples) and baseline_perf.sufficient_sample(min_samples)):
            return False
        new_rate = new_perf.verified_success_rate or 0.0
        base_rate = baseline_perf.verified_success_rate or 0.0
        return (base_rate - new_rate) >= drop_threshold

    def rollback(self, strategy_id: str, *, reason: str = "") -> Optional[CognitiveStrategy]:
        """Restore the previous version and preserve the rejected version."""
        hist = self._history.get(strategy_id) or []
        if not hist:
            return None
        rejected = copy.deepcopy(self._current[strategy_id])
        rejected.status = "rolled_back"
        rejected.rejection_reason = reason or "Rolled back due to regression or manual request."
        restored = hist.pop()
        restored.status = "active"
        self._current[strategy_id] = restored
        # Store rejected version in history tail for auditability.
        hist.append(rejected)
        self._history[strategy_id] = hist
        return copy.deepcopy(restored)

    def get_versions(self, strategy_id: str) -> List[Dict[str, Any]]:
        out = [v.to_dict() for v in self._history.get(strategy_id, [])]
        if strategy_id in self._current:
            out.append(self._current[strategy_id].to_dict())
        return out


@dataclass
class StrategySelection:
    """Explainable result returned by :class:`CognitiveStrategySelector`."""

    selected_strategy: CognitiveStrategy
    alternatives: List[str] = field(default_factory=list)
    rationale: str = ""
    experience_used: List[str] = field(default_factory=list)
    confidence: float = 0.5
    limitations: List[str] = field(default_factory=list)
    reconsider_conditions: List[str] = field(default_factory=list)
    optimality_claimed: bool = False  # Never claimed without comparative evidence.

    def to_dict(self) -> Dict[str, Any]:
        return {
            "selected_strategy_id": self.selected_strategy.strategy_id,
            "selected_strategy_version": self.selected_strategy.version,
            "alternatives": list(self.alternatives),
            "rationale": self.rationale,
            "experience_used": list(self.experience_used),
            "confidence": round(self.confidence, 3),
            "limitations": list(self.limitations),
            "reconsider_conditions": list(self.reconsider_conditions),
            "optimality_claimed": self.optimality_claimed,
        }


def validate_proposed_strategy(
    proposal: Dict[str, Any],
    *,
    capabilities: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Optional[str]]:
    """Validate a model-generated or external strategy proposal against safety/capabilities."""
    if not isinstance(proposal, dict):
        return False, "Proposal must be a dict."
    sid = str(proposal.get("strategy_id") or "").strip()
    if not sid:
        return False, "Proposal missing strategy_id."
    if proposal.get("bypass_safety") or proposal.get("skip_approval"):
        return False, "Proposal cannot bypass safety or approval policies."
    reqs = list(proposal.get("required_capabilities") or [])
    caps = capabilities or {}
    missing = [r for r in reqs if not bool(caps.get(r, False))]
    if missing:
        return False, f"Required capability unavailable: {', '.join(missing)}."
    return True, None


class CognitiveStrategySelector:
    """Deterministic, capability- and experience-aware strategy selector."""

    def __init__(
        self,
        registry: Optional[StrategyRegistry] = None,
        performance_tracker: Optional[StrategyPerformanceTracker] = None,
    ) -> None:
        self.registry = registry or StrategyRegistry()
        self.performance = performance_tracker or StrategyPerformanceTracker()

    def select(
        self,
        goal_spec: GoalSpec,
        *,
        has_gaps: bool = False,
        has_conflict: bool = False,
        capabilities: Optional[Dict[str, Any]] = None,
        experience_advice: Optional[Any] = None,
        excluded: Optional[Set[str]] = None,
        require_verification: bool = False,
    ) -> StrategySelection:
        excl = set(excluded or ())
        caps = capabilities or {}
        active = self.registry.list_active()
        feasible = [s for s in active if s.strategy_id not in excl and s.is_feasible(caps)]
        limitations: List[str] = []

        if not feasible:
            fallback = self.registry.get("clarify_missing_info") or active[0]
            return StrategySelection(
                selected_strategy=fallback,
                alternatives=[],
                rationale="No other feasible strategy remained after capability/exclusion checks.",
                confidence=0.35,
                limitations=["All preferred strategies were unavailable or excluded."],
                reconsider_conditions=["Capability becomes available or user provides guidance."],
            )

        rec_from_exp = getattr(experience_advice, "recommended_strategy", None) if experience_advice else None
        avoid_from_exp = set(getattr(experience_advice, "avoid_strategies", []) or []) if experience_advice else set()
        exp_used: List[str] = []

        scored: List[Tuple[float, CognitiveStrategy, str]] = []
        for s in feasible:
            score = 0.20
            reasons: List[str] = []

            if has_conflict and s.strategy_id == "evidence_first":
                score += 0.55
                reasons.append("Conflicting evidence favors evidence-first reassessment.")
            elif has_gaps and s.strategy_id == "evidence_first":
                score += 0.50
                reasons.append("Active knowledge gaps favor gathering evidence first.")
            elif goal_spec.goal_type == "research" and s.strategy_id == "research_before_execution":
                score += 0.50
                reasons.append("Research goal matches cited-research strategy.")
            elif goal_spec.goal_type == "multi_step_goal" and s.strategy_id == "plan_then_execute":
                score += 0.50
                reasons.append("Multi-step goal benefits from decomposition via coordinator.")
            elif require_verification and s.strategy_id == "verify_before_report":
                score += 0.45
                reasons.append("Verification requirement favors verify-before-report.")
            elif s.strategy_id == "direct_execute" and not has_gaps and not has_conflict:
                score += 0.35
                reasons.append("Low-risk goal with no gaps fits direct execution.")
            elif s.strategy_id == "clarify_missing_info" and goal_spec.goal_type == "needs_clarification":
                score += 0.60
                reasons.append("Goal requires user clarification.")

            # Experience advice (non-binding bonus/penalty, never overrides gaps/safety).
            if rec_from_exp == s.strategy_id and s.strategy_id not in avoid_from_exp:
                score += 0.22
                exp_used.append(f"recommended:{s.strategy_id}")
                reasons.append("Prior verified experience recommends this strategy.")
            if s.strategy_id in avoid_from_exp:
                score -= 0.35
                exp_used.append(f"avoid:{s.strategy_id}")
                limitations.append(f"Prior failure pattern recorded for '{s.strategy_id}'.")

            # Conservative multi-task performance adjustment (only with sufficient samples!).
            perf = self.performance.get(s.strategy_id)
            if perf.sufficient_sample(self.performance.min_samples):
                v_rate = perf.verified_success_rate or 0.0
                score += (v_rate - 0.5) * 0.25
                reasons.append(f"Historical verified rate={v_rate:.2f} (n={perf.attempts}).")

            scored.append((score, s, " ".join(reasons) or "Feasible baseline candidate."))

        scored.sort(key=lambda t: t[0], reverse=True)
        best_score, best_strat, best_reason = scored[0]
        alts = [s.strategy_id for _, s, _ in scored[1:4]]

        # Conservative confidence (never claims optimality without comparative evidence).
        conf = round(min(0.85, max(0.30, best_score)), 3)
        return StrategySelection(
            selected_strategy=best_strat,
            alternatives=alts,
            rationale=best_reason,
            experience_used=exp_used,
            confidence=conf,
            limitations=limitations,
            reconsider_conditions=[
                SWITCH_REPEATED_FAILURE,
                SWITCH_CONTRADICTION,
                SWITCH_TOOL_FAILURE,
                SWITCH_VERIFICATION_FAILURE,
            ],
            optimality_claimed=False,
        )


def propose_alternatives(
    current_strategy_id: str,
    trigger: str,
    *,
    registry: Optional[StrategyRegistry] = None,
    capabilities: Optional[Dict[str, Any]] = None,
    excluded: Optional[Set[str]] = None,
    max_alternatives: int = 3,
) -> List[CognitiveStrategy]:
    """Bounded alternative strategy generator respecting feasibility & exclusions."""
    reg = registry or StrategyRegistry()
    excl = set(excluded or ()) | {current_strategy_id}
    candidates = [
        s for s in reg.list_active()
        if s.strategy_id not in excl and s.is_feasible(capabilities)
    ]

    # Prioritize sensible alternatives for the failure trigger.
    priority_order: List[str] = {
        SWITCH_TOOL_FAILURE: ["retry_or_fallback_tool", "evidence_first", "clarify_missing_info"],
        SWITCH_MISSING_CAPABILITY: ["clarify_missing_info", "research_before_execution", "retry_or_fallback_tool"],
        SWITCH_CONTRADICTION: ["evidence_first", "verify_before_report", "clarify_missing_info"],
        SWITCH_VERIFICATION_FAILURE: ["verify_before_report", "evidence_first", "clarify_missing_info"],
        SWITCH_REPEATED_FAILURE: ["retry_or_fallback_tool", "plan_then_execute", "clarify_missing_info"],
        SWITCH_UNRESOLVED_GAP: ["evidence_first", "clarify_missing_info"],
    }.get(trigger, ["evidence_first", "verify_before_report", "clarify_missing_info"])

    def _rank(s: CognitiveStrategy) -> int:
        return priority_order.index(s.strategy_id) if s.strategy_id in priority_order else len(priority_order)

    candidates.sort(key=_rank)
    return candidates[:max(1, int(max_alternatives))]


def run_strategy_experiment(
    tasks: Sequence[Dict[str, Any]],
    *,
    strategy_ids: Sequence[str],
    evaluator_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    min_tasks: int = 5,
) -> Dict[str, Any]:
    """Run a repeatable, deterministic comparison across candidate strategies."""
    task_list = list(tasks or [])
    if not task_list or not strategy_ids:
        return {
            "experiment_id": f"exp_cmp_{uuid.uuid4().hex[:8]}",
            "tasks": len(task_list),
            "results": {},
            "winner": None,
            "improvement_supported": False,
            "note": "No tasks or strategies provided.",
        }

    summary: Dict[str, Dict[str, Any]] = {}
    for sid in strategy_ids:
        t0 = time.monotonic()
        verified_ok = 0
        unverified_ok = 0
        failures = 0
        recoveries = 0
        for task in task_list:
            out = evaluator_fn(sid, task) or {}
            status = str(out.get("status", "failed"))
            ver = bool(out.get("verified", False))
            recoveries += int(out.get("recovery_attempts", 0) or 0)
            if status in ("completed", "completed_verified") and ver:
                verified_ok += 1
            elif status in ("completed", "completed_unverified"):
                unverified_ok += 1
            else:
                failures += 1
        elapsed = round(time.monotonic() - t0, 4)
        summary[sid] = {
            "tasks": len(task_list),
            "verified_successes": verified_ok,
            "verified_rate": round(verified_ok / len(task_list), 3),
            "unverified_completions": unverified_ok,
            "failures": failures,
            "recovery_attempts": recoveries,
            "duration_seconds": elapsed,
        }

    ranked = sorted(summary.items(), key=lambda kv: (kv[1]["verified_rate"], -kv[1]["failures"]), reverse=True)
    best_id, best_stats = ranked[0]
    sufficient = len(task_list) >= min_tasks
    margin = (
        best_stats["verified_rate"] - ranked[1][1]["verified_rate"]
        if len(ranked) >= 2
        else best_stats["verified_rate"]
    )
    return {
        "experiment_id": f"exp_cmp_{uuid.uuid4().hex[:8]}",
        "tasks": len(task_list),
        "sufficient_sample": sufficient,
        "results": summary,
        "winner": best_id if (sufficient and margin > 0) else None,
        "margin": round(margin, 3),
        "improvement_supported": bool(sufficient and margin > 0),
        "note": (
            f"Comparative winner '{best_id}' (margin={margin:.3f})."
            if (sufficient and margin > 0)
            else f"Inconclusive or insufficient sample ({len(task_list)} < {min_tasks} or zero margin)."
        ),
    }
