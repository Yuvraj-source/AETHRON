"""Autonomous Scientific Investigation Loop for AETHRON (Phase 7.5).

Bounded, inspectable, resumable multi-step state machine connecting Phase 7.3
(``causal_reasoning``) and Phase 7.4 (``causal_world_model``) for structured
evidence-gathering investigations.

Design invariants:
- Never claims scientific discovery or general intelligence.
- Never treats hypotheses, predictions, or simulations as real-world facts.
- Only real controlled ``INTERVENTION`` evidence without confounders can mark
  an investigation ``resolved``.
- Simulation-only completion is explicitly labeled ``simulation_only``.
- Unsafe or unapproved interventions remain strictly gated.
- Bounded by max_steps, max_hypotheses, max_experiments, timeout, and cancel().
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from core.intelligence.causal_reasoning import (
    CausalEvidenceKind,
    CausalHypothesis,
    CausalStatus,
    generate_alternative_hypotheses,
)
from core.intelligence.causal_world_model import (
    CausalWorldModel,
    ExperimentCandidate,
    SafeExperimentPlan,
    apply_experiment_outcome,
    build_experiment_plan,
    detect_causal_gaps,
    select_active_experiment,
)


class InvestigationState(str, Enum):
    CREATED = "created"
    QUESTION_ASSESSED = "question_assessed"
    HYPOTHESES_GENERATED = "hypotheses_generated"
    EVIDENCE_GAPS_IDENTIFIED = "evidence_gaps_identified"
    INVESTIGATION_SELECTED = "investigation_selected"
    PLAN_CREATED = "plan_created"
    AWAITING_APPROVAL = "awaiting_approval"
    EVIDENCE_GATHERING = "evidence_gathering"
    EVALUATING = "evaluating"
    KNOWLEDGE_UPDATED = "knowledge_updated"
    CONTINUING = "continuing"
    RESOLVED = "resolved"
    SIMULATION_ONLY = "simulation_only"
    INCONCLUSIVE = "inconclusive"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class InvestigationLimits:
    max_steps: int = 4
    max_hypotheses: int = 6
    max_experiments: int = 4
    timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        self.max_steps = max(1, int(self.max_steps))
        self.max_hypotheses = max(1, int(self.max_hypotheses))
        self.max_experiments = max(1, int(self.max_experiments))
        self.timeout_seconds = max(0.05, float(self.timeout_seconds))


@dataclass
class InvestigationGoal:
    investigation_id: str
    question: str
    context_kind: str = "tool"  # file | tool | verification | general
    scope_tag: str = "default"

    def validate(self) -> Optional[str]:
        if not (self.investigation_id or "").strip():
            return "investigation_id must be non-empty."
        if not (self.question or "").strip():
            return "question must be non-empty."
        return None


@dataclass
class InvestigationStep:
    step_index: int
    candidate_id: str
    plan: Dict[str, Any]
    evidence_kind: str
    observed_summary: str
    supports: Optional[bool]
    target_hypothesis_id: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_index": self.step_index,
            "candidate_id": self.candidate_id,
            "plan": dict(self.plan),
            "evidence_kind": self.evidence_kind,
            "observed_summary": self.observed_summary,
            "supports": self.supports,
            "target_hypothesis_id": self.target_hypothesis_id,
        }


@dataclass
class InvestigationResult:
    investigation_id: str
    question: str
    final_state: InvestigationState
    resolved: bool
    supported_hypothesis_id: Optional[str]
    hypotheses: List[Dict[str, Any]]
    steps: List[InvestigationStep]
    completed_candidate_ids: List[str]
    gaps_count: int
    termination_reason: str
    confidence: float
    simulated_only: bool
    limitations: List[str] = field(default_factory=list)
    next_recommended_action: str = ""
    trace: List[Dict[str, Any]] = field(default_factory=list)
    execution_mode: str = "deterministic_fixture"  # deterministic_fixture | live_local_model | live_tool_execution
    model_used: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "investigation_id": self.investigation_id,
            "question": self.question,
            "final_state": self.final_state.value,
            "resolved": self.resolved,
            "supported_hypothesis_id": self.supported_hypothesis_id,
            "hypotheses": list(self.hypotheses),
            "steps": [s.to_dict() for s in self.steps],
            "completed_candidate_ids": list(self.completed_candidate_ids),
            "gaps_count": self.gaps_count,
            "termination_reason": self.termination_reason,
            "confidence": round(self.confidence, 3),
            "simulated_only": self.simulated_only,
            "limitations": list(self.limitations),
            "next_recommended_action": self.next_recommended_action,
            "execution_mode": self.execution_mode,
            "model_used": self.model_used,
            "trace": list(self.trace),
        }


class ScientificInvestigationLoop:
    """Bounded, resumable multi-step scientific investigation engine."""

    def __init__(
        self,
        *,
        causal_world_model: Optional[CausalWorldModel] = None,
        limits: Optional[InvestigationLimits] = None,
    ) -> None:
        self.causal_world_model = causal_world_model
        self.limits = limits or InvestigationLimits()
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def reset_cancel(self) -> None:
        self._cancel.clear()

    @staticmethod
    def _record_trace(trace: List[Dict[str, Any]], step: int, state: InvestigationState, reason: str) -> None:
        trace.append({"step": step, "state": state.value, "reason": reason})

    def run(
        self,
        goal: InvestigationGoal,
        *,
        hypotheses: Optional[Sequence[CausalHypothesis]] = None,
        candidates: Sequence[ExperimentCandidate],
        evidence_executor: Callable[[SafeExperimentPlan, CausalHypothesis], Dict[str, Any]],
        approved: bool = False,
        completed_candidate_ids: Optional[Set[str]] = None,
        execution_mode: str = "deterministic_fixture",
        model_used: Optional[str] = None,
    ) -> InvestigationResult:
        err = goal.validate()
        if err:
            raise ValueError(f"Invalid InvestigationGoal: {err}")
        self._exec_mode = execution_mode
        self._model_used = model_used

        t0 = time.monotonic()
        trace: List[Dict[str, Any]] = []
        steps: List[InvestigationStep] = []
        done_ids: Set[str] = set(completed_candidate_ids or ())
        limitations: List[str] = []
        saw_simulated = False
        saw_real = False

        self._record_trace(trace, 0, InvestigationState.CREATED, "Investigation initialized.")
        if self._cancel.is_set():
            self._record_trace(trace, 0, InvestigationState.CANCELLED, "Cancelled before start.")
            return self._build(goal, InvestigationState.CANCELLED, [], steps, done_ids, 0, "Cancelled by user.", 0.0, False, limitations, "User cancelled.", trace)

        self._record_trace(trace, 0, InvestigationState.QUESTION_ASSESSED, f"Question scope='{goal.context_kind}'.")

        hyps: List[CausalHypothesis] = list(
            hypotheses if hypotheses is not None else generate_alternative_hypotheses(goal.question, context_kind=goal.context_kind, scope_tag=goal.scope_tag)
        )[: self.limits.max_hypotheses]
        self._record_trace(trace, 0, InvestigationState.HYPOTHESES_GENERATED, f"Tracking {len(hyps)} competing hypothesis/hypotheses.")

        step_num = 0
        while step_num < self.limits.max_steps and len(steps) < self.limits.max_experiments:
            if self._cancel.is_set():
                self._record_trace(trace, step_num, InvestigationState.CANCELLED, "Cancelled during investigation.")
                return self._build(goal, InvestigationState.CANCELLED, hyps, steps, done_ids, 0, "Cancelled by user.", 0.0, False, limitations, "Resume when ready.", trace)
            if (time.monotonic() - t0) > self.limits.timeout_seconds:
                limitations.append(f"Timeout reached ({self.limits.timeout_seconds:.2f}s).")
                return self._build(goal, InvestigationState.INCONCLUSIVE, hyps, steps, done_ids, 0, "Timeout exceeded.", 0.3, (saw_simulated and not saw_real), limitations, "Retry with higher timeout or fewer steps.", trace)

            gaps = detect_causal_gaps(hyps)
            self._record_trace(trace, step_num + 1, InvestigationState.EVIDENCE_GAPS_IDENTIFIED, f"Detected {len(gaps)} causal gap(s).")

            sel = select_active_experiment(candidates, already_performed=done_ids)
            if sel.selected is None:
                self._record_trace(trace, step_num + 1, InvestigationState.BLOCKED, sel.rationale)
                limitations.extend(sel.blocked_candidates)
                state = InvestigationState.SIMULATION_ONLY if (saw_simulated and not saw_real) else InvestigationState.BLOCKED
                return self._build(goal, state, hyps, steps, done_ids, len(gaps), sel.rationale, 0.3 if saw_simulated else 0.0, (saw_simulated and not saw_real), limitations, "Provide safe, unperformed evidence source or user input.", trace)

            cand = sel.selected
            step_num += 1
            self._record_trace(trace, step_num, InvestigationState.INVESTIGATION_SELECTED, sel.rationale)

            primary = hyps[0]
            for h in hyps:
                if h.status != CausalStatus.CONTRADICTED:
                    primary = h
                    break
            competing_ids = [h.hypothesis_id for h in hyps if h.hypothesis_id != primary.hypothesis_id]
            plan = build_experiment_plan(cand, primary_hypothesis_id=primary.hypothesis_id, competing_hypothesis_ids=competing_ids, approved=approved)
            self._record_trace(trace, step_num, InvestigationState.PLAN_CREATED, f"Plan '{plan.plan_id}' created (blocked={plan.blocked}).")

            if plan.blocked:
                if cand.requires_approval and not approved:
                    self._record_trace(trace, step_num, InvestigationState.AWAITING_APPROVAL, "Explicit approval required before executing intervention.")
                    return self._build(goal, InvestigationState.AWAITING_APPROVAL, hyps, steps, done_ids, len(gaps), "Awaiting explicit user approval.", 0.0, False, limitations, "Approve or replace the selected experiment.", trace)
                self._record_trace(trace, step_num, InvestigationState.BLOCKED, "Selected plan is unsafe or irreversible.")
                return self._build(goal, InvestigationState.BLOCKED, hyps, steps, done_ids, len(gaps), "Plan blocked by safety constraints.", 0.0, False, limitations, "Select a safe read-only alternative.", trace)

            self._record_trace(trace, step_num, InvestigationState.EVIDENCE_GATHERING, f"Executing '{cand.candidate_id}'.")
            try:
                raw = evidence_executor(plan, primary) or {}
            except Exception as exc:
                self._record_trace(trace, step_num, InvestigationState.FAILED, f"Executor error: {exc}")
                return self._build(goal, InvestigationState.FAILED, hyps, steps, done_ids, len(gaps), f"Evidence gathering failed: {exc}", 0.0, False, limitations, "Diagnose executor error before retrying.", trace)

            done_ids.add(cand.candidate_id)
            kind = CausalEvidenceKind(raw.get("evidence_kind", CausalEvidenceKind.OBSERVATIONAL.value))
            supports = raw.get("supports_hypothesis")
            summary = str(raw.get("observed_summary") or "")
            sample_n = int(raw.get("sample_count", 1) or 1)
            target_hid = str(raw.get("target_hypothesis_id") or primary.hypothesis_id)
            target_h = next((h for h in hyps if h.hypothesis_id == target_hid), primary)

            if kind == CausalEvidenceKind.SIMULATED:
                saw_simulated = True
                limitations.append("Simulated evidence cannot independently establish real-world causality.")
            else:
                saw_real = True

            if raw.get("confounder_found"):
                cf = str(raw["confounder_found"])
                if cf not in target_h.confounders:
                    target_h.confounders.append(cf)
                limitations.append(f"Confounder revealed during investigation: {cf}.")

            self._record_trace(trace, step_num, InvestigationState.EVALUATING, f"Evaluated evidence kind='{kind.value}', supports={supports}.")
            apply_experiment_outcome(target_h, supports=supports, evidence_kind=kind, summary=summary, sample_count=sample_n, world_model=self.causal_world_model)
            steps.append(InvestigationStep(step_num, cand.candidate_id, plan.to_dict(), kind.value, summary, supports, target_h.hypothesis_id))
            self._record_trace(trace, step_num, InvestigationState.KNOWLEDGE_UPDATED, f"Hypothesis '{target_h.hypothesis_id}' -> status='{target_h.status.value}'.")

            # Check if a hypothesis is genuinely SUPPORTED by real non-confounded intervention.
            supported = [h for h in hyps if h.status == CausalStatus.SUPPORTED and not h.confounders]
            if supported and saw_real:
                winner = supported[0]
                self._record_trace(trace, step_num, InvestigationState.RESOLVED, f"Resolved via intervention evidence supporting '{winner.cause}'.")
                return self._build(goal, InvestigationState.RESOLVED, hyps, steps, done_ids, len(detect_causal_gaps(hyps)), f"Supported by controlled intervention evidence: '{winner.cause}'.", winner.confidence, False, limitations, "Review and decide whether to adopt related lesson.", trace, supported_id=winner.hypothesis_id)

            self._record_trace(trace, step_num, InvestigationState.CONTINUING, "Evidence insufficient to resolve; checking next step.")

        if saw_simulated and not saw_real:
            return self._build(goal, InvestigationState.SIMULATION_ONLY, hyps, steps, done_ids, len(detect_causal_gaps(hyps)), "Completed using simulated evidence only; real-world causation not established.", 0.35, True, limitations, "Gather real observational or controlled intervention evidence.", trace)
        return self._build(goal, InvestigationState.INCONCLUSIVE, hyps, steps, done_ids, len(detect_causal_gaps(hyps)), f"Reached step limit ({self.limits.max_steps}) without conclusive causal resolution.", 0.30, False, limitations, "Gather additional discriminative evidence or refine hypotheses.", trace)

    @staticmethod
    def _build(
        goal: InvestigationGoal,
        state: InvestigationState,
        hyps: Sequence[CausalHypothesis],
        steps: Sequence[InvestigationStep],
        done_ids: Set[str],
        gaps_count: int,
        reason: str,
        conf: float,
        sim_only: bool,
        lims: List[str],
        next_action: str,
        trace: List[Dict[str, Any]],
        *,
        supported_id: Optional[str] = None,
    ) -> InvestigationResult:
        return InvestigationResult(
            investigation_id=goal.investigation_id,
            question=goal.question,
            final_state=state,
            resolved=(state == InvestigationState.RESOLVED),
            supported_hypothesis_id=supported_id,
            hypotheses=[h.to_dict() for h in hyps],
            steps=list(steps),
            completed_candidate_ids=sorted(done_ids),
            gaps_count=gaps_count,
            termination_reason=reason,
            confidence=conf,
            simulated_only=sim_only,
            limitations=lims,
            next_recommended_action=next_action,
            trace=trace,
        )


def format_investigation_trace(result: InvestigationResult) -> str:
    """Compact, secret-safe, human-readable trace summary of an investigation."""
    lines = [
        f"Investigation: {result.investigation_id} | Mode: {result.execution_mode}"
        + (f" | Model: {result.model_used}" if result.model_used else ""),
        f"Question: {result.question}",
        f"Final State: {result.final_state.value} (resolved={result.resolved}, simulated_only={result.simulated_only}, confidence={result.confidence:.2f})",
        f"Reason: {result.termination_reason}",
        f"Steps: {len(result.steps)} | Gaps remaining: {result.gaps_count}",
    ]
    if result.limitations:
        lines.append(f"Limitations: {'; '.join(result.limitations[:3])}")
    if result.next_recommended_action:
        lines.append(f"Next: {result.next_recommended_action}")
    lines.append(f"Transitions: {len(result.trace)}")
    return "\n".join(lines)
