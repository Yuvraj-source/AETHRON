"""Closed-Loop Self-Evaluation, Improvement Cycle & Stage 10 Gate (Phase 10.0).

Connects AETHRON's existing observation, prediction-error, failure diagnosis,
experimentation, human-approval, monitoring, and rollback concepts into a
single bounded, auditable cycle — without duplicating existing stores or
allowing automatic production self-modification.

Hard invariants:
- Memory != validated learning.
- Candidate lessons stay ``candidate`` until evaluated on held-out cases.
- Simulated/model-generated outcomes are NEVER marked independently verified.
- Single successful experience NEVER promotes a strategy globally.
- Every adoption requires explicit human approval (``pending_review`` first).
- Post-adoption regression triggers rollback recommendation or rollback.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from core.intelligence.operational import diagnose_failure_category


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class LearningObservation:
    obs_id: str
    task_summary: str
    strategy_used: str
    predicted_success: bool
    actual_success: bool
    independently_verified: bool
    simulated: bool = False
    error_text: str = ""
    context: Dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=_now_iso)

    @property
    def prediction_error(self) -> bool:
        return self.predicted_success != self.actual_success


@dataclass
class ImprovementCycleRecord:
    cycle_id: str
    observation_id: str
    prediction_error: bool
    diagnosed_weakness: str
    recoverable: bool
    candidate_lesson: str
    lesson_status: str = "candidate"  # candidate | validated | rejected
    baseline_heldout_rate: Optional[float] = None
    candidate_heldout_rate: Optional[float] = None
    regression_detected: bool = False
    safety_passed: bool = True
    adoption_status: str = "pending_review"  # pending_review | approved | adopted | rejected | rolled_back
    post_adoption_rate: Optional[float] = None
    verified_real_evidence: bool = False
    created_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class SelfEvaluationCycle:
    """Bounded, human-supervised closed-loop learning & evaluation controller."""

    def __init__(self, *, min_improvement: float = 0.05, rollback_drop_threshold: float = 0.15) -> None:
        self.min_improvement = float(min_improvement)
        self.rollback_drop_threshold = float(rollback_drop_threshold)
        self._cycles: Dict[str, ImprovementCycleRecord] = {}
        self._adopted_history: List[str] = []

    def evaluate_and_propose(
        self,
        obs: LearningObservation,
        *,
        baseline_heldout_results: Optional[Sequence[bool]] = None,
        candidate_heldout_results: Optional[Sequence[bool]] = None,
        safety_checks_passed: bool = True,
    ) -> ImprovementCycleRecord:
        diag = diagnose_failure_category(
            obs.error_text,
            status="completed" if obs.actual_success else "failed",
        )
        # Hard epistemic invariant: simulated outcomes never count as real verified evidence.
        real_verified = obs.independently_verified and (not obs.simulated)

        base_rate = (
            round(sum(1 for x in baseline_heldout_results if x) / len(baseline_heldout_results), 3)
            if baseline_heldout_results else None
        )
        cand_rate = (
            round(sum(1 for x in candidate_heldout_results if x) / len(candidate_heldout_results), 3)
            if candidate_heldout_results else None
        )

        regression = False
        lesson_status = "candidate"
        if base_rate is not None and cand_rate is not None:
            if cand_rate < base_rate:
                regression = True
                lesson_status = "rejected"
            elif (cand_rate - base_rate) >= self.min_improvement and safety_checks_passed and real_verified:
                lesson_status = "validated"

        if obs.prediction_error:
            lesson_text = (
                f"Prediction mismatch on '{obs.strategy_used}' "
                f"(predicted={obs.predicted_success}, actual={obs.actual_success}); "
                f"diagnosed={diag.category}."
            )
        elif not obs.actual_success:
            lesson_text = f"Failure on '{obs.strategy_used}' diagnosed={diag.category}; recommend={diag.recommended_strategy}."
        else:
            lesson_text = f"Strategy '{obs.strategy_used}' matched expectation (verified={real_verified})."

        rec = ImprovementCycleRecord(
            cycle_id=f"sec_{uuid.uuid4().hex[:8]}",
            observation_id=obs.obs_id,
            prediction_error=obs.prediction_error,
            diagnosed_weakness=diag.category if not obs.actual_success else "none",
            recoverable=diag.recoverable,
            candidate_lesson=lesson_text,
            lesson_status=lesson_status,
            baseline_heldout_rate=base_rate,
            candidate_heldout_rate=cand_rate,
            regression_detected=regression,
            safety_passed=safety_checks_passed,
            adoption_status="rejected" if (regression or not safety_checks_passed) else "pending_review",
            verified_real_evidence=real_verified,
        )
        self._cycles[rec.cycle_id] = rec
        return rec

    def approve_and_adopt(self, cycle_id: str, *, human_approved: bool = False) -> ImprovementCycleRecord:
        rec = self._cycles[cycle_id]
        if not human_approved:
            raise PermissionError("Explicit human approval is required before adopting any improvement.")
        if rec.regression_detected or not rec.safety_passed:
            raise ValueError("Cannot adopt a candidate with detected regression or failed safety checks.")
        if rec.lesson_status != "validated":
            raise ValueError("Cannot adopt an unvalidated lesson; held-out verified improvement required.")
        rec.adoption_status = "adopted"
        self._adopted_history.append(cycle_id)
        return rec

    def monitor_post_adoption(self, cycle_id: str, recent_outcomes: Sequence[bool]) -> ImprovementCycleRecord:
        rec = self._cycles[cycle_id]
        if rec.adoption_status != "adopted" or not recent_outcomes:
            return rec
        rate = round(sum(1 for x in recent_outcomes if x) / len(recent_outcomes), 3)
        rec.post_adoption_rate = rate
        ref = rec.candidate_heldout_rate if rec.candidate_heldout_rate is not None else 1.0
        if (ref - rate) >= self.rollback_drop_threshold:
            rec.regression_detected = True
            rec.adoption_status = "rolled_back"
        return rec

    def list_cycles(self) -> List[ImprovementCycleRecord]:
        return list(self._cycles.values())

    def stage_10_readiness_summary(self) -> Dict[str, Any]:
        cycles = self.list_cycles()
        return {
            "total_cycles": len(cycles),
            "validated_lessons": sum(1 for c in cycles if c.lesson_status == "validated"),
            "candidate_lessons": sum(1 for c in cycles if c.lesson_status == "candidate"),
            "adopted_improvements": sum(1 for c in cycles if c.adoption_status == "adopted"),
            "rolled_back_improvements": sum(1 for c in cycles if c.adoption_status == "rolled_back"),
            "epistemic_guarantees": {
                "memory_distinct_from_learning": True,
                "simulated_distinct_from_real_evidence": True,
                "explicit_human_approval_required": True,
                "no_auto_promotion": True,
            },
        }
