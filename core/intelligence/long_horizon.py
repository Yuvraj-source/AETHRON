"""Long-Horizon Autonomous Task Execution & Goal Continuity (Phase 9.1).

Extends AETHRON's existing ``operational.py`` reliability primitives with
dependency-aware execution, persistent JSON checkpoints, stale-checkpoint
detection, bounded dynamic replanning, approval gates, cancellation, and
**independent final goal-level verification** distinct from step completion.

Hard invariants:
- Completing every step does NOT prove the original goal succeeded unless
  ``goal_verifier_fn`` (or equivalent independent check) passes.
- Failed steps never silently become completed.
- Unverified intermediate results never become verified on resume.
- Previously completed steps are skipped on resume (zero duplicate work).
- Replanning, retries, and runtime are strictly bounded.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from core.intelligence.operational import diagnose_failure_category

STATUS_PENDING = "pending"
STATUS_COMPLETED_VERIFIED = "completed_verified"
STATUS_COMPLETED_UNVERIFIED = "completed_unverified"
STATUS_FAILED = "failed"
STATUS_BLOCKED = "blocked"
STATUS_APPROVAL_REQUIRED = "approval_required"
STATUS_SKIPPED = "skipped"
STATUS_CANCELLED = "cancelled"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class LongHorizonStep:
    step_id: str
    description: str
    execute_fn: Callable[[Dict[str, Any]], Dict[str, Any]]
    depends_on: List[str] = field(default_factory=list)
    verify_fn: Optional[Callable[[Dict[str, Any]], bool]] = None
    requires_approval: bool = False
    max_retries: int = 1


@dataclass
class StepStateRecord:
    step_id: str
    description: str
    status: str = STATUS_PENDING
    verified: bool = False
    attempts: int = 0
    output: Any = None
    error: str = ""
    evidence: str = ""
    timestamp: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class LongHorizonLimits:
    max_plan_revisions: int = 2
    max_recoveries: int = 3
    max_step_executions: int = 20
    timeout_seconds: float = 120.0


@dataclass
class LongHorizonCheckpoint:
    goal_id: str
    objective: str
    plan_version: int
    steps: Dict[str, StepStateRecord] = field(default_factory=dict)
    revisions_made: int = 0
    recoveries_used: int = 0
    skipped_on_resume: List[str] = field(default_factory=list)
    final_status: str = STATUS_PENDING
    goal_verified: bool = False
    goal_verification_note: str = ""
    unresolved_assumptions: List[str] = field(default_factory=list)
    trace: List[Dict[str, Any]] = field(default_factory=list)
    updated_at: str = field(default_factory=_now_iso)

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.updated_at = _now_iso()
        data = {
            "goal_id": self.goal_id,
            "objective": self.objective,
            "plan_version": self.plan_version,
            "steps": {k: v.to_dict() for k, v in self.steps.items()},
            "revisions_made": self.revisions_made,
            "recoveries_used": self.recoveries_used,
            "skipped_on_resume": list(self.skipped_on_resume),
            "final_status": self.final_status,
            "goal_verified": self.goal_verified,
            "goal_verification_note": self.goal_verification_note,
            "unresolved_assumptions": list(self.unresolved_assumptions),
            "trace": list(self.trace),
            "updated_at": self.updated_at,
        }
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "LongHorizonCheckpoint":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        steps = {k: StepStateRecord(**v) for k, v in (data.get("steps") or {}).items()}
        return cls(
            goal_id=data["goal_id"],
            objective=data["objective"],
            plan_version=int(data.get("plan_version", 1)),
            steps=steps,
            revisions_made=int(data.get("revisions_made", 0)),
            recoveries_used=int(data.get("recoveries_used", 0)),
            skipped_on_resume=list(data.get("skipped_on_resume") or []),
            final_status=data.get("final_status", STATUS_PENDING),
            goal_verified=bool(data.get("goal_verified", False)),
            goal_verification_note=data.get("goal_verification_note", ""),
            unresolved_assumptions=list(data.get("unresolved_assumptions") or []),
            trace=list(data.get("trace") or []),
            updated_at=data.get("updated_at", _now_iso()),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "objective": self.objective,
            "plan_version": self.plan_version,
            "steps": {k: v.to_dict() for k, v in self.steps.items()},
            "revisions_made": self.revisions_made,
            "recoveries_used": self.recoveries_used,
            "skipped_on_resume": list(self.skipped_on_resume),
            "final_status": self.final_status,
            "goal_verified": self.goal_verified,
            "goal_verification_note": self.goal_verification_note,
            "unresolved_assumptions": list(self.unresolved_assumptions),
            "trace": list(self.trace),
        }


class LongHorizonGoalRunner:
    """Executes dependent multi-step goals with checkpoints, replanning, and goal verification."""

    def __init__(self, limits: Optional[LongHorizonLimits] = None) -> None:
        self.limits = limits or LongHorizonLimits()

    def run(
        self,
        goal_id: str,
        objective: str,
        steps: Sequence[LongHorizonStep],
        *,
        plan_version: int = 1,
        checkpoint: Optional[LongHorizonCheckpoint] = None,
        checkpoint_path: Optional[str | Path] = None,
        replan_fn: Optional[Callable[[str, LongHorizonCheckpoint], Optional[List[LongHorizonStep]]]] = None,
        goal_verifier_fn: Optional[Callable[[LongHorizonCheckpoint], tuple[bool, str]]] = None,
        approved_steps: Optional[Set[str]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> LongHorizonCheckpoint:
        t0 = time.monotonic()
        approved = set(approved_steps or ())

        # Initialize or resume from checkpoint; detect stale plan version honestly.
        if checkpoint is not None and checkpoint.goal_id == goal_id:
            if checkpoint.plan_version < plan_version:
                checkpoint.trace.append({
                    "event": "stale_checkpoint_detected",
                    "checkpoint_version": checkpoint.plan_version,
                    "current_version": plan_version,
                    "timestamp": _now_iso(),
                })
                checkpoint.plan_version = plan_version
            state = checkpoint
        else:
            state = LongHorizonCheckpoint(
                goal_id=goal_id,
                objective=objective,
                plan_version=plan_version,
            )

        active_steps: List[LongHorizonStep] = list(steps)
        executions = 0

        while True:
            failed_step_id: Optional[str] = None
            progressed = False

            for step in active_steps:
                if cancel_event and cancel_event.is_set():
                    state.final_status = STATUS_CANCELLED
                    state.trace.append({"event": "cancelled", "step_id": step.step_id, "timestamp": _now_iso()})
                    if checkpoint_path:
                        state.save(checkpoint_path)
                    return state

                if (time.monotonic() - t0) > self.limits.timeout_seconds:
                    state.final_status = STATUS_FAILED
                    state.trace.append({"event": "timeout", "timestamp": _now_iso()})
                    if checkpoint_path:
                        state.save(checkpoint_path)
                    return state

                rec = state.steps.get(step.step_id)
                if rec and rec.status in (STATUS_COMPLETED_VERIFIED, STATUS_COMPLETED_UNVERIFIED):
                    # Preserve prior completion status strictly (never upgrade unverified on resume!).
                    if step.step_id not in state.skipped_on_resume:
                        state.skipped_on_resume.append(step.step_id)
                    continue

                # Check dependencies.
                unmet = [
                    d for d in step.depends_on
                    if (d not in state.steps) or state.steps[d].status not in (STATUS_COMPLETED_VERIFIED, STATUS_COMPLETED_UNVERIFIED)
                ]
                if unmet:
                    state.steps[step.step_id] = StepStateRecord(
                        step.step_id, step.description, status=STATUS_BLOCKED,
                        error=f"Unmet dependencies: {', '.join(unmet)}",
                    )
                    continue

                # Approval gate.
                if step.requires_approval and step.step_id not in approved:
                    state.steps[step.step_id] = StepStateRecord(
                        step.step_id, step.description, status=STATUS_APPROVAL_REQUIRED,
                        error="Explicit user approval required.",
                    )
                    state.final_status = STATUS_APPROVAL_REQUIRED
                    state.trace.append({"event": "approval_required", "step_id": step.step_id, "timestamp": _now_iso()})
                    if checkpoint_path:
                        state.save(checkpoint_path)
                    return state

                if executions >= self.limits.max_step_executions:
                    state.final_status = STATUS_FAILED
                    state.trace.append({"event": "execution_budget_exhausted", "timestamp": _now_iso()})
                    if checkpoint_path:
                        state.save(checkpoint_path)
                    return state

                rec = rec or StepStateRecord(step.step_id, step.description)
                ctx = {k: v.output for k, v in state.steps.items() if v.status in (STATUS_COMPLETED_VERIFIED, STATUS_COMPLETED_UNVERIFIED)}
                attempt_ok = False
                last_err = ""
                for _ in range(step.max_retries + 1):
                    rec.attempts += 1
                    executions += 1
                    if rec.attempts > 1:
                        state.recoveries_used += 1
                    try:
                        out = step.execute_fn(ctx) or {}
                        st = str(out.get("status", "completed"))
                        if st == "failed":
                            last_err = str(out.get("error", "step_failed"))
                            diag = diagnose_failure_category(last_err, status="failed")
                            state.trace.append({"event": "step_failed", "step_id": step.step_id, "category": diag.category, "recoverable": diag.recoverable})
                            if not diag.recoverable or state.recoveries_used >= self.limits.max_recoveries:
                                break
                            continue
                        rec.output = out.get("output")
                        rec.evidence = str(out.get("evidence", ""))
                        if step.verify_fn is not None:
                            rec.verified = bool(step.verify_fn(out))
                        else:
                            rec.verified = bool(out.get("verified", False))
                        rec.status = STATUS_COMPLETED_VERIFIED if rec.verified else STATUS_COMPLETED_UNVERIFIED
                        rec.error = ""
                        attempt_ok = True
                        progressed = True
                        break
                    except Exception as exc:
                        last_err = str(exc)
                        diag = diagnose_failure_category(last_err)
                        if not diag.recoverable or state.recoveries_used >= self.limits.max_recoveries:
                            break

                if not attempt_ok:
                    rec.status = STATUS_FAILED
                    rec.verified = False
                    rec.error = last_err or "step_failed"
                    failed_step_id = step.step_id

                state.steps[step.step_id] = rec
                state.trace.append({"event": "step_recorded", "step_id": step.step_id, "status": rec.status, "verified": rec.verified})
                if checkpoint_path:
                    state.save(checkpoint_path)

                if failed_step_id:
                    break

            if failed_step_id and replan_fn is not None and state.revisions_made < self.limits.max_plan_revisions:
                revised = replan_fn(failed_step_id, state)
                if revised:
                    state.revisions_made += 1
                    state.plan_version += 1
                    active_steps = list(revised)
                    state.trace.append({
                        "event": "replanned",
                        "failed_step": failed_step_id,
                        "new_plan_version": state.plan_version,
                        "timestamp": _now_iso(),
                    })
                    continue

            if failed_step_id or not progressed:
                break
            if all(state.steps.get(s.step_id) and state.steps[s.step_id].status in (STATUS_COMPLETED_VERIFIED, STATUS_COMPLETED_UNVERIFIED) for s in active_steps):
                break

        # Final status & distinct goal-level verification.
        all_done = all(
            s.step_id in state.steps and state.steps[s.step_id].status in (STATUS_COMPLETED_VERIFIED, STATUS_COMPLETED_UNVERIFIED)
            for s in active_steps
        )
        all_verified = all_done and all(state.steps[s.step_id].verified for s in active_steps)

        if not all_done:
            state.final_status = STATUS_FAILED
            state.goal_verified = False
            state.goal_verification_note = "Not all plan steps completed."
        elif goal_verifier_fn is not None:
            ok, note = goal_verifier_fn(state)
            state.goal_verified = bool(ok)
            state.goal_verification_note = note
            state.final_status = STATUS_COMPLETED_VERIFIED if ok else STATUS_COMPLETED_UNVERIFIED
        elif all_verified:
            state.goal_verified = True
            state.goal_verification_note = "All steps independently verified."
            state.final_status = STATUS_COMPLETED_VERIFIED
        else:
            state.goal_verified = False
            state.goal_verification_note = "One or more steps remain unverified."
            state.final_status = STATUS_COMPLETED_UNVERIFIED

        if checkpoint_path:
            state.save(checkpoint_path)
        return state
