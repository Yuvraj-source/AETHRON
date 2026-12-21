"""Cognitive Evaluation & Experience-Based Learning for AETHRON (Phase 5.6).

Structured, persistent, conservative learning layer built on top of
``CognitiveCycleRecord`` and ``OutcomeLearner``.

Design invariants:
- Never modifies source code, model weights, prompts, or SafetyPolicy.
- Never collapses distinct outcomes into a simple bool.
- Single-experience lessons stay low confidence (<= 0.45) and narrow scope.
- Unverified completions never produce authoritative verified-success lessons.
- Conflicting lessons are preserved and flagged ``status='conflict'``.
- Retrieval is explicitly lexical (token overlap + metadata); no fake semantic claims.
- Secrets / credential patterns are redacted before persistence.
- Experience advises strategy selection; it never overrides SafetyPolicy,
  permissions, current evidence, or explicit user instructions.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

# Distinct outcome evaluation statuses (9 categories).
EVAL_VERIFIED_SUCCESS = "verified_success"
EVAL_UNVERIFIED_SUCCESS = "unverified_success"
EVAL_PARTIAL = "partial_completion"
EVAL_FAILURE = "failure"
EVAL_BLOCKED_INFO = "blocked_missing_info"
EVAL_BLOCKED_CAPABILITY = "blocked_capability"
EVAL_CANCELLED = "cancelled"
EVAL_TIMEOUT = "timeout"
EVAL_AMBIGUOUS = "ambiguous"

# Lesson categories.
LESSON_SUCCESS_STRATEGY = "successful_strategy"
LESSON_FAILURE_PATTERN = "failure_pattern"
LESSON_TOOL_LIMITATION = "tool_limitation"
LESSON_RECOVERY_EFFECTIVENESS = "recovery_effectiveness"
LESSON_MISSING_INFO = "missing_info_pattern"
LESSON_VERIFICATION_FAILURE = "verification_failure"
LESSON_REPEATED_ACTION = "repeated_action_problem"
LESSON_RESOURCE_TIMEOUT = "resource_timeout"

# Prediction vs outcome categories.
PRED_NONE = "no_prediction"
PRED_CORRECT = "correct"
PRED_INCORRECT = "incorrect"
PRED_OVERCONFIDENT = "overconfident"
PRED_MISSING_CONDITION = "missing_condition"
PRED_UNEXPECTED_FAILURE = "unexpected_failure"
PRED_SIM_MISMATCH = "simulation_mismatch"

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9_\-\.]{12,}\b", re.IGNORECASE),
    re.compile(r"(?i)\b(?:api[_\-]?key|password|secret|token)\s*[:=]\s*[^\s,;\"']+"),
)
_WORD_RE = re.compile(r"[a-z0-9_]{3,}")
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was",
    "were", "have", "has", "had", "not", "but", "what", "when", "where",
    "how", "why", "who", "can", "will", "into", "about", "your", "our",
})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_text(text: str, max_len: int = 400) -> str:
    """Redact obvious secret/credential patterns and bound text length."""
    cleaned = str(text or "")
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned.strip()[:max_len]


def _tokenize(text: str) -> Set[str]:
    return {
        tok for tok in _WORD_RE.findall((text or "").lower())
        if tok not in _STOPWORDS
    }


def _lexical_overlap(query_tokens: Set[str], text: str) -> float:
    if not query_tokens:
        return 0.0
    doc_tokens = _tokenize(text)
    if not doc_tokens:
        return 0.0
    return len(query_tokens & doc_tokens) / len(query_tokens)


def _confidence_for_support(base: float, support_count: int, verified: bool) -> float:
    """Conservative confidence scaling: single experience is always <= 0.45."""
    n = max(1, int(support_count))
    if n == 1:
        cap = 0.45 if verified else 0.35
        return round(min(base, cap), 3)
    bonus = min(0.45, 0.12 * (n - 1))
    max_cap = 0.90 if verified else 0.60
    return round(min(base + bonus, max_cap), 3)


@dataclass
class ExperienceRecord:
    """Structured record of one completed/failed/blocked task experience."""

    experience_id: str
    goal_type: str
    task_summary: str
    selected_strategy: str
    actual_outcome: str
    verification_status: str
    verified: bool = False
    task_context: Dict[str, Any] = field(default_factory=dict)
    initial_knowledge_state: Dict[str, Any] = field(default_factory=dict)
    cognitive_stages: List[str] = field(default_factory=list)
    tools_used: List[str] = field(default_factory=list)
    decisions: List[str] = field(default_factory=list)
    knowledge_gaps: List[Dict[str, Any]] = field(default_factory=list)
    recovery_attempts: int = 0
    predicted_outcome: Optional[str] = None
    predicted_simulated: bool = False
    failure_reason: str = ""
    duration_seconds: float = 0.0
    resource_usage: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.35
    provenance: str = "cognitive_loop"
    reusable_lesson: Optional[str] = None
    timestamp: str = field(default_factory=_now_iso)
    scope_tag: str = "default"

    def validate(self) -> Optional[str]:
        if not (self.experience_id or "").strip():
            return "experience_id must be non-empty."
        if not (self.task_summary or "").strip():
            return "task_summary must be non-empty."
        if not (self.selected_strategy or "").strip():
            return "selected_strategy must be non-empty."
        if not (self.actual_outcome or "").strip():
            return "actual_outcome must be non-empty."
        return None

    def sanitize(self) -> "ExperienceRecord":
        self.task_summary = _sanitize_text(self.task_summary, 300)
        self.failure_reason = _sanitize_text(self.failure_reason, 300)
        self.decisions = [_sanitize_text(d, 160) for d in self.decisions[:12]]
        self.tools_used = [_sanitize_text(t, 80) for t in self.tools_used[:12]]
        if self.reusable_lesson:
            self.reusable_lesson = _sanitize_text(self.reusable_lesson, 300)
        self.confidence = max(0.0, min(float(self.confidence), 1.0))
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {
            "experience_id": self.experience_id,
            "goal_type": self.goal_type,
            "task_summary": self.task_summary,
            "task_context": dict(self.task_context),
            "initial_knowledge_state": dict(self.initial_knowledge_state),
            "selected_strategy": self.selected_strategy,
            "cognitive_stages": list(self.cognitive_stages),
            "tools_used": list(self.tools_used),
            "decisions": list(self.decisions),
            "knowledge_gaps": list(self.knowledge_gaps),
            "recovery_attempts": self.recovery_attempts,
            "predicted_outcome": self.predicted_outcome,
            "predicted_simulated": self.predicted_simulated,
            "actual_outcome": self.actual_outcome,
            "verification_status": self.verification_status,
            "verified": self.verified,
            "failure_reason": self.failure_reason,
            "duration_seconds": round(self.duration_seconds, 4),
            "resource_usage": dict(self.resource_usage),
            "confidence": round(self.confidence, 3),
            "provenance": self.provenance,
            "reusable_lesson": self.reusable_lesson,
            "timestamp": self.timestamp,
            "scope_tag": self.scope_tag,
        }


@dataclass
class OutcomeEvaluation:
    """Rich non-binary evaluation of a cognitive cycle or task outcome."""

    status: str
    goal_achieved: bool
    verified: bool
    strategy_useful: bool
    recovery_helped: bool
    repeated_waste: bool
    evidence_changed_decision: bool
    unsupported_claims: bool
    reasons: List[str] = field(default_factory=list)
    confidence: float = 0.5


@dataclass
class PredictionComparison:
    """Comparison between a recorded prediction/simulation and actual outcome."""

    has_prediction: bool
    category: str
    predicted_outcome: Optional[str]
    actual_outcome: str
    predicted_simulated: bool
    actual_verified: bool
    notes: List[str] = field(default_factory=list)


@dataclass
class LessonRecord:
    """Conservative, provenance-linked lesson derived from experiences."""

    lesson_id: str
    category: str
    statement: str
    conditions: str
    evidence_summary: str
    confidence: float
    scope: str  # narrow | moderate
    basis: str  # directly_observed | inferred
    exceptions: List[str] = field(default_factory=list)
    source_experience_ids: List[str] = field(default_factory=list)
    status: str = "active"  # active | conflict
    strategy: str = ""
    goal_type: str = "general"
    support_count: int = 1
    timestamp: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "lesson_id": self.lesson_id,
            "category": self.category,
            "statement": self.statement,
            "conditions": self.conditions,
            "evidence_summary": self.evidence_summary,
            "confidence": round(self.confidence, 3),
            "scope": self.scope,
            "basis": self.basis,
            "exceptions": list(self.exceptions),
            "source_experience_ids": list(self.source_experience_ids),
            "status": self.status,
            "strategy": self.strategy,
            "goal_type": self.goal_type,
            "support_count": self.support_count,
            "timestamp": self.timestamp,
        }


@dataclass
class StrategyAdvice:
    """Advisory recommendation from prior experience (never overrides safety)."""

    recommended_strategy: Optional[str]
    avoid_strategies: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    relevant_lessons: List[Dict[str, Any]] = field(default_factory=list)
    relevant_experiences: List[Dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.0
    rationale: str = ""
    override_allowed: bool = False  # Experience advises; never overrides SafetyPolicy or context.


def evaluate_outcome(cycle_record: Any) -> OutcomeEvaluation:
    """Evaluate a :class:`CognitiveCycleRecord` without collapsing statuses."""
    final = str(getattr(cycle_record, "final_outcome", "") or "").lower()
    verified = bool(getattr(cycle_record, "verified", False))
    v_status = str(getattr(cycle_record, "verification_status", "") or "").lower()
    rec_attempts = int(getattr(cycle_record, "recovery_attempts", 0) or 0)
    obs_attempts = int(getattr(cycle_record, "observation_attempts", 0) or 0)
    transitions = list(getattr(cycle_record, "transitions", []) or [])
    ev_evals = list(getattr(cycle_record, "evidence_evaluation", []) or [])
    stages = [str(t.get("stage", "")) for t in transitions]

    repeated_waste = ("repeat_prevented" in stages) or (obs_attempts >= 2 and not verified)
    evidence_changed = any(
        e.get("outcome") in ("contradicts", "new_info", "supports") for e in ev_evals
    ) or ("goal_reassessment" in stages)
    unsupported = (final == "completed_unverified") or (v_status in ("unverified", "model_claim") and not verified)
    reasons: List[str] = []

    if v_status == "timeout":
        reasons.append("Cycle stopped due to timeout.")
        return OutcomeEvaluation(
            status=EVAL_TIMEOUT, goal_achieved=False, verified=False,
            strategy_useful=False, recovery_helped=False,
            repeated_waste=repeated_waste, evidence_changed_decision=evidence_changed,
            unsupported_claims=False, reasons=reasons, confidence=0.85,
        )
    if final == "cancelled":
        reasons.append("User cancelled execution.")
        return OutcomeEvaluation(
            status=EVAL_CANCELLED, goal_achieved=False, verified=False,
            strategy_useful=False, recovery_helped=False,
            repeated_waste=False, evidence_changed_decision=evidence_changed,
            unsupported_claims=False, reasons=reasons, confidence=0.95,
        )
    if final == "completed_verified" and verified:
        recovery_helped = rec_attempts > 0
        reasons.append("Completed with independent verification.")
        if recovery_helped:
            reasons.append(f"Recovery succeeded after {rec_attempts} attempt(s).")
        return OutcomeEvaluation(
            status=EVAL_VERIFIED_SUCCESS, goal_achieved=True, verified=True,
            strategy_useful=True, recovery_helped=recovery_helped,
            repeated_waste=repeated_waste, evidence_changed_decision=evidence_changed,
            unsupported_claims=False, reasons=reasons, confidence=0.90,
        )
    if final == "completed_unverified":
        reasons.append("Executed without independent verification; cannot treat as verified success.")
        return OutcomeEvaluation(
            status=EVAL_UNVERIFIED_SUCCESS, goal_achieved=False, verified=False,
            strategy_useful=False, recovery_helped=(rec_attempts > 0),
            repeated_waste=repeated_waste, evidence_changed_decision=evidence_changed,
            unsupported_claims=True, reasons=reasons, confidence=0.55,
        )
    if final == "partially_completed":
        reasons.append("Goal partially completed or unresolved conflict remained.")
        return OutcomeEvaluation(
            status=EVAL_PARTIAL, goal_achieved=False, verified=False,
            strategy_useful=True, recovery_helped=(rec_attempts > 0),
            repeated_waste=repeated_waste, evidence_changed_decision=evidence_changed,
            unsupported_claims=False, reasons=reasons, confidence=0.70,
        )
    if final == "blocked_missing_info":
        reasons.append("Blocked waiting for missing information or unresolved uncertainty.")
        return OutcomeEvaluation(
            status=EVAL_BLOCKED_INFO, goal_achieved=False, verified=False,
            strategy_useful=False, recovery_helped=False,
            repeated_waste=repeated_waste, evidence_changed_decision=evidence_changed,
            unsupported_claims=False, reasons=reasons, confidence=0.80,
        )
    if final == "blocked_capability":
        reasons.append("Blocked because a required capability is unavailable or prohibited.")
        return OutcomeEvaluation(
            status=EVAL_BLOCKED_CAPABILITY, goal_achieved=False, verified=False,
            strategy_useful=False, recovery_helped=False,
            repeated_waste=False, evidence_changed_decision=False,
            unsupported_claims=False, reasons=reasons, confidence=0.90,
        )
    if final in ("failed", "limit_exhausted"):
        reasons.append(f"Task ended with '{final}'.")
        return OutcomeEvaluation(
            status=EVAL_FAILURE, goal_achieved=False, verified=False,
            strategy_useful=False, recovery_helped=False,
            repeated_waste=repeated_waste or (final == "limit_exhausted"),
            evidence_changed_decision=evidence_changed,
            unsupported_claims=False, reasons=reasons, confidence=0.80,
        )
    reasons.append(f"Ambiguous outcome status='{final}'.")
    return OutcomeEvaluation(
        status=EVAL_AMBIGUOUS, goal_achieved=False, verified=False,
        strategy_useful=False, recovery_helped=False,
        repeated_waste=repeated_waste, evidence_changed_decision=evidence_changed,
        unsupported_claims=unsupported, reasons=reasons, confidence=0.40,
    )


def compare_prediction_outcome(
    predicted_outcome: Optional[str],
    actual_outcome: str,
    *,
    predicted_simulated: bool = False,
    actual_verified: bool = False,
    missing_conditions: Optional[Sequence[str]] = None,
) -> PredictionComparison:
    """Compare a recorded prediction/simulation against the actual outcome."""
    if not predicted_outcome:
        return PredictionComparison(
            has_prediction=False,
            category=PRED_NONE,
            predicted_outcome=None,
            actual_outcome=actual_outcome,
            predicted_simulated=predicted_simulated,
            actual_verified=actual_verified,
            notes=["No prior prediction recorded; retrospective prediction not invented."],
        )

    pred = predicted_outcome.strip().lower()
    act = (actual_outcome or "").strip().lower()
    miss = list(missing_conditions or [])

    if miss and pred in ("completed_verified", "verified_success", "success"):
        return PredictionComparison(
            has_prediction=True,
            category=PRED_MISSING_CONDITION,
            predicted_outcome=predicted_outcome,
            actual_outcome=actual_outcome,
            predicted_simulated=predicted_simulated,
            actual_verified=actual_verified,
            notes=[f"Missing predicted condition(s): {', '.join(miss[:3])}"],
        )

    if predicted_simulated and pred != act:
        return PredictionComparison(
            has_prediction=True,
            category=PRED_SIM_MISMATCH,
            predicted_outcome=predicted_outcome,
            actual_outcome=actual_outcome,
            predicted_simulated=True,
            actual_verified=actual_verified,
            notes=["Shadow World simulation differed from real outcome."],
        )

    if pred in ("completed_verified", "verified_success", "success"):
        if act in ("completed_verified", "verified_success") and actual_verified:
            return PredictionComparison(
                has_prediction=True, category=PRED_CORRECT,
                predicted_outcome=predicted_outcome, actual_outcome=actual_outcome,
                predicted_simulated=predicted_simulated, actual_verified=True,
                notes=["Predicted success matched verified real outcome."],
            )
        if act in ("completed_unverified", "unverified_success"):
            return PredictionComparison(
                has_prediction=True, category=PRED_OVERCONFIDENT,
                predicted_outcome=predicted_outcome, actual_outcome=actual_outcome,
                predicted_simulated=predicted_simulated, actual_verified=False,
                notes=["Predicted verified success, but actual result lacked verification."],
            )
        return PredictionComparison(
            has_prediction=True, category=PRED_UNEXPECTED_FAILURE,
            predicted_outcome=predicted_outcome, actual_outcome=actual_outcome,
            predicted_simulated=predicted_simulated, actual_verified=actual_verified,
            notes=["Expected success but task failed or remained blocked."],
        )

    if pred == act:
        return PredictionComparison(
            has_prediction=True, category=PRED_CORRECT,
            predicted_outcome=predicted_outcome, actual_outcome=actual_outcome,
            predicted_simulated=predicted_simulated, actual_verified=actual_verified,
            notes=["Prediction matched actual outcome."],
        )
    return PredictionComparison(
        has_prediction=True, category=PRED_INCORRECT,
        predicted_outcome=predicted_outcome, actual_outcome=actual_outcome,
        predicted_simulated=predicted_simulated, actual_verified=actual_verified,
        notes=["Prediction differed from actual outcome."],
    )


def experience_from_cycle(
    cycle_record: Any,
    *,
    goal_type: str = "general",
    tools_used: Optional[Sequence[str]] = None,
    predicted_outcome: Optional[str] = None,
    predicted_simulated: bool = False,
    duration_seconds: float = 0.0,
    scope_tag: str = "default",
) -> ExperienceRecord:
    """Build a sanitized :class:`ExperienceRecord` from a ``CognitiveCycleRecord``."""
    transitions = list(getattr(cycle_record, "transitions", []) or [])
    stages = [str(t.get("stage", "")) for t in transitions]
    decisions = [f"{t.get('stage')}: {t.get('reason')}" for t in transitions[:10]]
    sim = getattr(cycle_record, "simulation", None)
    if predicted_outcome is None and isinstance(sim, dict) and sim.get("simulated"):
        predicted_simulated = True

    eval_res = evaluate_outcome(cycle_record)
    lims = list(getattr(cycle_record, "limitations", []) or [])
    reason = "; ".join(lims[:2]) if lims else ""
    if eval_res.status != EVAL_VERIFIED_SUCCESS and not reason:
        reason = str(getattr(cycle_record, "summary", "") or "")[:200]

    exp = ExperienceRecord(
        experience_id=f"exp_{uuid.uuid4().hex[:10]}",
        goal_type=(goal_type or "general").strip().lower(),
        task_summary=str(getattr(cycle_record, "original_goal", "") or "unspecified goal"),
        task_context={
            "cycle_count": int(getattr(cycle_record, "cycle_count", 0) or 0),
            "observation_attempts": int(getattr(cycle_record, "observation_attempts", 0) or 0),
        },
        initial_knowledge_state={
            "entities": int(getattr(cycle_record, "snapshot_entity_count", 0) or 0),
            "facts": int(getattr(cycle_record, "snapshot_fact_count", 0) or 0),
        },
        selected_strategy=str(getattr(cycle_record, "selected_strategy", "direct") or "direct"),
        cognitive_stages=stages,
        tools_used=list(tools_used or []),
        decisions=decisions,
        knowledge_gaps=list(getattr(cycle_record, "knowledge_gaps", []) or [])[:5],
        recovery_attempts=int(getattr(cycle_record, "recovery_attempts", 0) or 0),
        predicted_outcome=predicted_outcome,
        predicted_simulated=predicted_simulated,
        actual_outcome=eval_res.status,
        verification_status=str(getattr(cycle_record, "verification_status", "unverified") or "unverified"),
        verified=bool(getattr(cycle_record, "verified", False)),
        failure_reason=reason,
        duration_seconds=max(0.0, float(duration_seconds)),
        resource_usage={
            "cycles": int(getattr(cycle_record, "cycle_count", 0) or 0),
            "observations": int(getattr(cycle_record, "observation_attempts", 0) or 0),
            "recoveries": int(getattr(cycle_record, "recovery_attempts", 0) or 0),
        },
        confidence=0.45 if eval_res.verified else 0.30,
        provenance=f"cognitive_cycle:{getattr(cycle_record, 'cycle_id', 'unknown')}",
        scope_tag=scope_tag,
    )
    return exp.sanitize()


def generate_lessons_from_experience(
    exp: ExperienceRecord,
    eval_res: OutcomeEvaluation,
) -> List[LessonRecord]:
    """Conservatively derive scoped lessons from one evaluated experience."""
    lessons: List[LessonRecord] = []
    cond = f"goal_type={exp.goal_type}; strategy={exp.selected_strategy}"

    if eval_res.status == EVAL_VERIFIED_SUCCESS:
        lessons.append(LessonRecord(
            lesson_id=f"les_{uuid.uuid4().hex[:8]}",
            category=LESSON_SUCCESS_STRATEGY,
            statement=f"Strategy '{exp.selected_strategy}' achieved verified completion for '{exp.goal_type}' tasks.",
            conditions=cond,
            evidence_summary=f"Verified outcome in {exp.experience_id}.",
            confidence=_confidence_for_support(0.42, 1, verified=True),
            scope="narrow",
            basis="directly_observed",
            exceptions=["May not apply if context, permissions, or capabilities differ."],
            source_experience_ids=[exp.experience_id],
            strategy=exp.selected_strategy,
            goal_type=exp.goal_type,
        ))
        if eval_res.recovery_helped:
            lessons.append(LessonRecord(
                lesson_id=f"les_{uuid.uuid4().hex[:8]}",
                category=LESSON_RECOVERY_EFFECTIVENESS,
                statement=f"Bounded retry recovery resolved transient failure after {exp.recovery_attempts} attempt(s).",
                conditions=cond,
                evidence_summary=f"Recovered to verified completion in {exp.experience_id}.",
                confidence=_confidence_for_support(0.40, 1, verified=True),
                scope="narrow",
                basis="directly_observed",
                exceptions=["Only applies to transient failures, never destructive actions."],
                source_experience_ids=[exp.experience_id],
                strategy=exp.selected_strategy,
                goal_type=exp.goal_type,
            ))
    elif eval_res.status == EVAL_UNVERIFIED_SUCCESS:
        lessons.append(LessonRecord(
            lesson_id=f"les_{uuid.uuid4().hex[:8]}",
            category=LESSON_VERIFICATION_FAILURE,
            statement=f"Strategy '{exp.selected_strategy}' completed without independent verification.",
            conditions=cond,
            evidence_summary=f"Unverified completion in {exp.experience_id}.",
            confidence=_confidence_for_support(0.32, 1, verified=False),
            scope="narrow",
            basis="directly_observed",
            exceptions=["Not a verified success; add verification before relying on it."],
            source_experience_ids=[exp.experience_id],
            strategy=exp.selected_strategy,
            goal_type=exp.goal_type,
        ))
    elif eval_res.status == EVAL_FAILURE:
        lessons.append(LessonRecord(
            lesson_id=f"les_{uuid.uuid4().hex[:8]}",
            category=LESSON_FAILURE_PATTERN,
            statement=f"Strategy '{exp.selected_strategy}' failed for '{exp.goal_type}' ({exp.failure_reason or 'no detail'}).",
            conditions=cond,
            evidence_summary=f"Failure recorded in {exp.experience_id}.",
            confidence=_confidence_for_support(0.38, 1, verified=False),
            scope="narrow",
            basis="directly_observed",
            exceptions=["Single failure may be transient."],
            source_experience_ids=[exp.experience_id],
            strategy=exp.selected_strategy,
            goal_type=exp.goal_type,
        ))
    elif eval_res.status == EVAL_BLOCKED_CAPABILITY:
        lessons.append(LessonRecord(
            lesson_id=f"les_{uuid.uuid4().hex[:8]}",
            category=LESSON_TOOL_LIMITATION,
            statement=f"Required capability unavailable for '{exp.goal_type}' ({exp.failure_reason or 'unavailable'}).",
            conditions=cond,
            evidence_summary=f"Blocked capability in {exp.experience_id}.",
            confidence=_confidence_for_support(0.42, 1, verified=True),
            scope="narrow",
            basis="directly_observed",
            exceptions=["Re-check if capability is installed or enabled later."],
            source_experience_ids=[exp.experience_id],
            strategy=exp.selected_strategy,
            goal_type=exp.goal_type,
        ))
    elif eval_res.status == EVAL_BLOCKED_INFO:
        lessons.append(LessonRecord(
            lesson_id=f"les_{uuid.uuid4().hex[:8]}",
            category=LESSON_MISSING_INFO,
            statement=f"Task '{exp.goal_type}' required additional evidence before execution.",
            conditions=cond,
            evidence_summary=f"Blocked missing info in {exp.experience_id}.",
            confidence=_confidence_for_support(0.35, 1, verified=False),
            scope="narrow",
            basis="directly_observed",
            exceptions=["Context may already contain the info in future runs."],
            source_experience_ids=[exp.experience_id],
            strategy=exp.selected_strategy,
            goal_type=exp.goal_type,
        ))
    elif eval_res.status == EVAL_TIMEOUT:
        lessons.append(LessonRecord(
            lesson_id=f"les_{uuid.uuid4().hex[:8]}",
            category=LESSON_RESOURCE_TIMEOUT,
            statement=f"Strategy '{exp.selected_strategy}' timed out on '{exp.goal_type}'.",
            conditions=cond,
            evidence_summary=f"Timeout in {exp.experience_id}.",
            confidence=_confidence_for_support(0.35, 1, verified=False),
            scope="narrow",
            basis="directly_observed",
            exceptions=["Hardware load or external latency may vary."],
            source_experience_ids=[exp.experience_id],
            strategy=exp.selected_strategy,
            goal_type=exp.goal_type,
        ))

    if eval_res.repeated_waste:
        lessons.append(LessonRecord(
            lesson_id=f"les_{uuid.uuid4().hex[:8]}",
            category=LESSON_REPEATED_ACTION,
            statement=f"Repeated attempts wasted effort without verified progress in '{exp.goal_type}'.",
            conditions=cond,
            evidence_summary=f"Repeated waste detected in {exp.experience_id}.",
            confidence=_confidence_for_support(0.35, 1, verified=False),
            scope="narrow",
            basis="inferred",
            exceptions=["Legitimate multi-step retries can differ."],
            source_experience_ids=[exp.experience_id],
            strategy=exp.selected_strategy,
            goal_type=exp.goal_type,
        ))

    return lessons


class ExperienceStore:
    """SQLite-backed, additive, isolated store for experiences and lessons."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        enabled: bool = True,
        outcome_learner: Optional[Any] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.enabled = bool(enabled)
        self.outcome_learner = outcome_learner
        if self.enabled:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS experiences (
                    experience_id TEXT PRIMARY KEY,
                    goal_type TEXT NOT NULL,
                    task_summary TEXT NOT NULL,
                    selected_strategy TEXT NOT NULL,
                    actual_outcome TEXT NOT NULL,
                    verification_status TEXT NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 0,
                    confidence REAL NOT NULL DEFAULT 0.35,
                    scope_tag TEXT NOT NULL DEFAULT 'default',
                    timestamp TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lessons (
                    lesson_id TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    goal_type TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    statement TEXT NOT NULL,
                    conditions TEXT NOT NULL,
                    evidence_summary TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.35,
                    scope TEXT NOT NULL DEFAULT 'narrow',
                    basis TEXT NOT NULL DEFAULT 'directly_observed',
                    exceptions_json TEXT NOT NULL,
                    source_experience_ids_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    support_count INTEGER NOT NULL DEFAULT 1,
                    timestamp TEXT NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def record_experience(self, exp: ExperienceRecord) -> Dict[str, Any]:
        """Validate, sanitize, and persist an experience record."""
        if not self.enabled:
            return {"stored": False, "reason": "learning_disabled"}
        err = exp.validate()
        if err:
            return {"stored": False, "reason": err}
        exp.sanitize()
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO experiences
                (experience_id, goal_type, task_summary, selected_strategy,
                 actual_outcome, verification_status, verified, confidence,
                 scope_tag, timestamp, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exp.experience_id, exp.goal_type, exp.task_summary,
                    exp.selected_strategy, exp.actual_outcome,
                    exp.verification_status, 1 if exp.verified else 0,
                    exp.confidence, exp.scope_tag, exp.timestamp,
                    json.dumps(exp.to_dict(), sort_keys=True),
                ),
            )
            conn.commit()
            return {"stored": True, "experience_id": exp.experience_id}
        finally:
            conn.close()

    def get_experience(self, experience_id: str) -> Optional[Dict[str, Any]]:
        if not self.enabled:
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT payload_json FROM experiences WHERE experience_id = ?",
                (experience_id,),
            ).fetchone()
            return json.loads(row["payload_json"]) if row else None
        finally:
            conn.close()

    def list_experiences(
        self,
        *,
        limit: int = 50,
        scope_tag: Optional[str] = None,
        goal_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        clauses: List[str] = []
        params: List[Any] = []
        if scope_tag:
            clauses.append("scope_tag = ?")
            params.append(scope_tag)
        if goal_type:
            clauses.append("goal_type = ?")
            params.append(goal_type.strip().lower())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT payload_json FROM experiences {where} ORDER BY timestamp DESC LIMIT ?",
                params,
            ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]
        finally:
            conn.close()

    def record_lesson(self, lesson: LessonRecord) -> Dict[str, Any]:
        """Persist a lesson with reinforcement & conflict preservation."""
        if not self.enabled:
            return {"stored": False, "reason": "learning_disabled"}
        conn = self._connect()
        try:
            existing_rows = conn.execute(
                "SELECT * FROM lessons WHERE goal_type = ? AND strategy = ?",
                (lesson.goal_type, lesson.strategy),
            ).fetchall()

            # Check for exact category match -> reinforce conservatively.
            for row in existing_rows:
                if row["category"] == lesson.category and row["status"] != "conflict":
                    sources = json.loads(row["source_experience_ids_json"])
                    for sid in lesson.source_experience_ids:
                        if sid not in sources:
                            sources.append(sid)
                    new_support = int(row["support_count"]) + 1
                    is_ver = lesson.category == LESSON_SUCCESS_STRATEGY
                    new_conf = _confidence_for_support(max(float(row["confidence"]), lesson.confidence), new_support, is_ver)
                    new_scope = "moderate" if new_support >= 3 and is_ver else row["scope"]
                    conn.execute(
                        """
                        UPDATE lessons
                        SET support_count = ?, confidence = ?, scope = ?,
                            source_experience_ids_json = ?, timestamp = ?
                        WHERE lesson_id = ?
                        """,
                        (new_support, new_conf, new_scope, json.dumps(sources), _now_iso(), row["lesson_id"]),
                    )
                    conn.commit()
                    return {
                        "stored": True,
                        "action": "reinforced",
                        "lesson_id": row["lesson_id"],
                        "support_count": new_support,
                        "confidence": new_conf,
                    }

            # Detect conflict between success and failure lessons on same (goal_type, strategy).
            conflict_found = False
            for row in existing_rows:
                is_opposite = (
                    (lesson.category == LESSON_SUCCESS_STRATEGY and row["category"] == LESSON_FAILURE_PATTERN)
                    or (lesson.category == LESSON_FAILURE_PATTERN and row["category"] == LESSON_SUCCESS_STRATEGY)
                )
                if is_opposite:
                    conflict_found = True
                    conn.execute(
                        "UPDATE lessons SET status = 'conflict' WHERE lesson_id = ?",
                        (row["lesson_id"],),
                    )

            status = "conflict" if conflict_found else "active"
            conn.execute(
                """
                INSERT INTO lessons
                (lesson_id, category, goal_type, strategy, statement, conditions,
                 evidence_summary, confidence, scope, basis, exceptions_json,
                 source_experience_ids_json, status, support_count, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lesson.lesson_id, lesson.category, lesson.goal_type,
                    lesson.strategy, _sanitize_text(lesson.statement, 300),
                    _sanitize_text(lesson.conditions, 200),
                    _sanitize_text(lesson.evidence_summary, 240),
                    max(0.0, min(lesson.confidence, 1.0)),
                    lesson.scope, lesson.basis,
                    json.dumps(lesson.exceptions),
                    json.dumps(lesson.source_experience_ids),
                    status, lesson.support_count, lesson.timestamp,
                ),
            )
            conn.commit()
            return {"stored": True, "action": "conflict" if conflict_found else "inserted", "lesson_id": lesson.lesson_id}
        finally:
            conn.close()

    def list_lessons(
        self,
        *,
        goal_type: Optional[str] = None,
        strategy: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        clauses: List[str] = []
        params: List[Any] = []
        if goal_type:
            clauses.append("goal_type = ?")
            params.append(goal_type.strip().lower())
        if strategy:
            clauses.append("strategy = ?")
            params.append(strategy)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM lessons {where} ORDER BY confidence DESC, timestamp DESC LIMIT ?",
                params,
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                out.append({
                    "lesson_id": r["lesson_id"],
                    "category": r["category"],
                    "goal_type": r["goal_type"],
                    "strategy": r["strategy"],
                    "statement": r["statement"],
                    "conditions": r["conditions"],
                    "evidence_summary": r["evidence_summary"],
                    "confidence": r["confidence"],
                    "scope": r["scope"],
                    "basis": r["basis"],
                    "exceptions": json.loads(r["exceptions_json"]),
                    "source_experience_ids": json.loads(r["source_experience_ids_json"]),
                    "status": r["status"],
                    "support_count": r["support_count"],
                    "timestamp": r["timestamp"],
                })
            return out
        finally:
            conn.close()

    def record_from_cycle(
        self,
        cycle_record: Any,
        *,
        goal_type: str = "general",
        tools_used: Optional[Sequence[str]] = None,
        predicted_outcome: Optional[str] = None,
        predicted_simulated: bool = False,
        duration_seconds: float = 0.0,
        scope_tag: str = "default",
    ) -> Dict[str, Any]:
        """Evaluate, compare prediction, store experience, and generate lessons."""
        if not self.enabled:
            return {"stored": False, "reason": "learning_disabled"}
        exp = experience_from_cycle(
            cycle_record,
            goal_type=goal_type,
            tools_used=tools_used,
            predicted_outcome=predicted_outcome,
            predicted_simulated=predicted_simulated,
            duration_seconds=duration_seconds,
            scope_tag=scope_tag,
        )
        eval_res = evaluate_outcome(cycle_record)
        pred_cmp = compare_prediction_outcome(
            predicted_outcome,
            eval_res.status,
            predicted_simulated=predicted_simulated,
            actual_verified=eval_res.verified,
        )
        lessons = generate_lessons_from_experience(exp, eval_res)
        if lessons:
            exp.reusable_lesson = lessons[0].statement
        store_res = self.record_experience(exp)
        lesson_results = [self.record_lesson(l) for l in lessons] if store_res.get("stored") else []
        return {
            "stored": store_res.get("stored", False),
            "experience_id": exp.experience_id,
            "evaluation": eval_res,
            "prediction_comparison": pred_cmp,
            "lessons": lesson_results,
        }

    def retrieve_relevant(
        self,
        query: str,
        *,
        goal_type: Optional[str] = None,
        tools: Optional[Sequence[str]] = None,
        gap_types: Optional[Sequence[str]] = None,
        scope_tag: str = "default",
        limit: int = 5,
    ) -> List[Dict[str, Any]]:
        """Lexically retrieve a small relevant set of prior experiences.

        Uses token overlap + metadata boosts (never claimed as semantic embeddings).
        """
        if not self.enabled:
            return []
        q_tokens = _tokenize(query)
        tool_set = {t.lower() for t in (tools or []) if t}
        gap_set = {g.lower() for g in (gap_types or []) if g}
        exps = self.list_experiences(limit=100, scope_tag=scope_tag)

        scored: List[Tuple[float, Dict[str, Any]]] = []
        for e in exps:
            score = 0.0
            lex = _lexical_overlap(q_tokens, f"{e.get('task_summary', '')} {e.get('failure_reason', '')}")
            score += lex * 0.50
            if goal_type and e.get("goal_type") == goal_type.strip().lower():
                score += 0.25
            e_tools = {str(t).lower() for t in (e.get("tools_used") or [])}
            if tool_set and e_tools:
                score += 0.15 * (len(tool_set & e_tools) / len(tool_set))
            e_gaps = {str(g.get("gap_type", "")).lower() for g in (e.get("knowledge_gaps") or []) if isinstance(g, dict)}
            if gap_set and e_gaps:
                score += 0.10 * (len(gap_set & e_gaps) / len(gap_set))
            if e.get("verified"):
                score += 0.08
            if score >= 0.18:
                item = dict(e)
                item["retrieval_score"] = round(score, 3)
                item["retrieval_method"] = "lexical_metadata"
                scored.append((score, item))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:max(1, int(limit))]]

    def advise_strategy(
        self,
        query: str,
        *,
        goal_type: Optional[str] = None,
        candidate_strategies: Optional[Sequence[str]] = None,
        tools: Optional[Sequence[str]] = None,
        gap_types: Optional[Sequence[str]] = None,
        scope_tag: str = "default",
    ) -> StrategyAdvice:
        """Advise strategy selection using validated prior lessons (non-binding)."""
        if not self.enabled:
            return StrategyAdvice(
                recommended_strategy=None,
                rationale="Experience learning disabled.",
                override_allowed=False,
            )

        relevant_exps = self.retrieve_relevant(
            query, goal_type=goal_type, tools=tools, gap_types=gap_types,
            scope_tag=scope_tag, limit=5,
        )
        if not relevant_exps:
            return StrategyAdvice(
                recommended_strategy=None,
                rationale="No relevant prior experiences found.",
                override_allowed=False,
            )

        lessons = self.list_lessons(goal_type=goal_type, limit=30) if goal_type else self.list_lessons(limit=30)
        exp_ids = {e["experience_id"] for e in relevant_exps}
        matched_lessons = [
            l for l in lessons
            if any(sid in exp_ids for sid in l.get("source_experience_ids", []))
        ]

        candidates = set(candidate_strategies) if candidate_strategies else None
        best_strat: Optional[str] = None
        best_score = -1.0
        avoid: List[str] = []
        warnings: List[str] = []

        for l in matched_lessons:
            strat = l.get("strategy") or ""
            if not strat:
                continue
            if candidates is not None and strat not in candidates:
                continue
            if l.get("status") == "conflict":
                warnings.append(f"Conflicting evidence for strategy '{strat}'; verify current context.")
                continue
            if l.get("category") == LESSON_SUCCESS_STRATEGY and float(l.get("confidence", 0)) > best_score:
                best_score = float(l.get("confidence", 0))
                best_strat = strat
            elif l.get("category") == LESSON_FAILURE_PATTERN:
                if strat not in avoid:
                    avoid.append(strat)
                warnings.append(f"Prior failure pattern recorded for '{strat}'.")
            elif l.get("category") == LESSON_VERIFICATION_FAILURE:
                warnings.append(f"Strategy '{strat}' previously lacked independent verification.")

        if best_strat in avoid:
            best_strat = None

        return StrategyAdvice(
            recommended_strategy=best_strat,
            avoid_strategies=avoid,
            warnings=warnings,
            relevant_lessons=matched_lessons[:5],
            relevant_experiences=relevant_exps,
            confidence=round(max(0.0, best_score), 3) if best_strat else 0.0,
            rationale=(
                f"Informed by {len(relevant_exps)} prior experience(s) and {len(matched_lessons)} lesson(s) (advisory only)."
            ),
            override_allowed=False,
        )


def evaluate_learning_benchmark(
    held_out_cases: Sequence[Dict[str, Any]],
    *,
    experience_store: ExperienceStore,
    baseline_strategy: str = "default",
    min_cases: int = 5,
) -> Dict[str, Any]:
    """Compare baseline vs experience-informed strategy choice on held-out cases."""
    cases = list(held_out_cases or [])
    if not cases:
        return {
            "cases": 0,
            "baseline_verified_rate": None,
            "informed_verified_rate": None,
            "improvement_established": False,
            "note": "No held-out cases provided.",
        }

    base_ok = 0
    inf_ok = 0
    for c in cases:
        expected_good = str(c.get("best_strategy") or "")
        if baseline_strategy == expected_good:
            base_ok += 1
        advice = experience_store.advise_strategy(
            str(c.get("query") or ""),
            goal_type=c.get("goal_type"),
            candidate_strategies=c.get("candidates"),
            scope_tag=str(c.get("scope_tag") or "default"),
        )
        chosen = advice.recommended_strategy or baseline_strategy
        if chosen == expected_good:
            inf_ok += 1

    base_rate = round(base_ok / len(cases), 3)
    inf_rate = round(inf_ok / len(cases), 3)
    sufficient = len(cases) >= min_cases
    return {
        "cases": len(cases),
        "baseline_verified_rate": base_rate,
        "informed_verified_rate": inf_rate,
        "delta": round(inf_rate - base_rate, 3),
        "sufficient_sample": sufficient,
        "improvement_established": bool(sufficient and inf_rate > base_rate),
        "note": (
            "Held-out comparison complete."
            if sufficient
            else f"Insufficient held-out cases ({len(cases)} < {min_cases}) to establish improvement."
        ),
    }
