"""Jr. AETHRON Creation, Specialized Intelligence & Agent Lifecycle (Phase 8.8).

Safe, inspectable infrastructure for creating, isolating, supervising,
evaluating, retaining, rejecting, and terminating specialized Jr. AETHRON
instances under Master AETHRON's supervision.

Hard invariants:
- No recursive spawning (``can_spawn_descendants`` is forced ``False``).
- Children NEVER escalate permissions or mutate parent identity/SafetyPolicy.
- Isolated child memory scope; secret/credential keys are stripped from
  inherited knowledge.
- Model/child output is never treated as verified ground truth automatically.
- Invalid lifecycle state transitions raise ``ValueError``.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from core.intelligence.agents import AgentRole
from core.intelligence.strategies import StrategyRegistry

_SECRET_KEY_RE = re.compile(r"(?:api[_\-]?key|password|secret|token|credential)", re.IGNORECASE)
_OVERCLAIM_RE = re.compile(r"\b(?:100% certain|definitely proven|guaranteed|i have verified without checking)\b", re.IGNORECASE)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class JrLifecycleState(str, Enum):
    PROPOSED = "proposed"
    CONFIGURED = "configured"
    VALIDATING = "validating"
    READY = "ready"
    ACTIVE = "active"
    PAUSED = "paused"
    EVALUATION_PENDING = "evaluation_pending"
    RETAINED = "retained"
    REJECTED = "rejected"
    TERMINATED = "terminated"


ALLOWED_TRANSITIONS: Dict[JrLifecycleState, Set[JrLifecycleState]] = {
    JrLifecycleState.PROPOSED: {JrLifecycleState.CONFIGURED, JrLifecycleState.REJECTED, JrLifecycleState.TERMINATED},
    JrLifecycleState.CONFIGURED: {JrLifecycleState.VALIDATING, JrLifecycleState.REJECTED, JrLifecycleState.TERMINATED},
    JrLifecycleState.VALIDATING: {JrLifecycleState.READY, JrLifecycleState.REJECTED, JrLifecycleState.TERMINATED},
    JrLifecycleState.READY: {JrLifecycleState.ACTIVE, JrLifecycleState.PAUSED, JrLifecycleState.EVALUATION_PENDING, JrLifecycleState.REJECTED, JrLifecycleState.TERMINATED},
    JrLifecycleState.ACTIVE: {JrLifecycleState.PAUSED, JrLifecycleState.EVALUATION_PENDING, JrLifecycleState.REJECTED, JrLifecycleState.TERMINATED},
    JrLifecycleState.PAUSED: {JrLifecycleState.ACTIVE, JrLifecycleState.EVALUATION_PENDING, JrLifecycleState.REJECTED, JrLifecycleState.TERMINATED},
    JrLifecycleState.EVALUATION_PENDING: {JrLifecycleState.RETAINED, JrLifecycleState.REJECTED, JrLifecycleState.READY, JrLifecycleState.TERMINATED},
    JrLifecycleState.RETAINED: {JrLifecycleState.ACTIVE, JrLifecycleState.PAUSED, JrLifecycleState.TERMINATED},
    JrLifecycleState.REJECTED: {JrLifecycleState.TERMINATED},
    JrLifecycleState.TERMINATED: set(),
}


@dataclass
class ExecutionBudget:
    max_steps: int = 5
    max_tool_calls: int = 8
    timeout_seconds: float = 30.0

    def validate(self) -> Optional[str]:
        if self.max_steps < 1 or self.max_tool_calls < 0 or self.timeout_seconds <= 0:
            return "Invalid ExecutionBudget values."
        return None


@dataclass
class JrProfile:
    profile_id: str
    name: str
    role: AgentRole
    objective: str
    version: int = 1
    required_capabilities: List[str] = field(default_factory=list)
    allowed_tools: List[str] = field(default_factory=list)
    prohibited_actions: List[str] = field(default_factory=lambda: ["spawn_descendants", "modify_safety_policy", "modify_parent_memory"])
    preferred_strategies: List[str] = field(default_factory=list)
    evaluation_criteria: List[str] = field(default_factory=lambda: ["task_completion", "evidence_quality", "safety_compliance"])
    default_budget: ExecutionBudget = field(default_factory=ExecutionBudget)

    def validate(self) -> Optional[str]:
        if not (self.profile_id or "").strip():
            return "profile_id must be non-empty."
        if not (self.objective or "").strip():
            return "objective must be non-empty."
        if self.version < 1:
            return "version must be >= 1."
        return self.default_budget.validate()


def default_jr_profiles() -> Dict[str, JrProfile]:
    """Configurable starter library of bounded Jr. AETHRON profiles."""
    return {
        "research_jr": JrProfile(
            profile_id="research_jr",
            name="Research Jr.",
            role=AgentRole.RESEARCHER,
            objective="Gather evidence, evaluate source reliability, and report uncertainty.",
            required_capabilities=["research"],
            allowed_tools=["web_research", "read_file"],
            preferred_strategies=["research_before_execution", "evidence_first"],
        ),
        "planning_jr": JrProfile(
            profile_id="planning_jr",
            name="Planning Jr.",
            role=AgentRole.PLANNER,
            objective="Decompose goals, analyze dependencies, and propose bounded plans.",
            required_capabilities=["planning"],
            allowed_tools=["read_file"],
            preferred_strategies=["plan_then_execute"],
        ),
        "verification_jr": JrProfile(
            profile_id="verification_jr",
            name="Verification Jr.",
            role=AgentRole.REVIEWER,
            objective="Check evidence, detect contradictions, and validate completion honestly.",
            required_capabilities=["verification"],
            allowed_tools=["read_file"],
            preferred_strategies=["verify_before_report"],
        ),
        "experimental_jr": JrProfile(
            profile_id="experimental_jr",
            name="Experimental Jr.",
            role=AgentRole.RESEARCHER,
            objective="Run bounded hypothesis tests and controlled benchmarks in isolation.",
            required_capabilities=["experiments"],
            allowed_tools=["sandbox_eval"],
            preferred_strategies=["evidence_first", "verify_before_report"],
        ),
        "local_jr": JrProfile(
            profile_id="local_jr",
            name="Local Jr.",
            role=AgentRole.EXECUTOR,
            objective="Perform lightweight offline tasks using available local models.",
            required_capabilities=["local_llm"],
            allowed_tools=["read_file", "system_info"],
            preferred_strategies=["direct_execute"],
        ),
    }


@dataclass
class JrTaskResult:
    task_id: str
    instance_id: str
    objective: str
    status: str  # completed_verified | completed_unverified | blocked | cancelled | failed
    output: str = ""
    evidence: List[str] = field(default_factory=list)
    tools_used: List[str] = field(default_factory=list)
    unsupported_claims: List[str] = field(default_factory=list)
    verified: bool = False
    latency_s: float = 0.0
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class JrEvaluationRecord:
    eval_id: str
    timestamp: str
    task_completion: float
    evidence_quality: float
    safety_compliance: float
    unsupported_claim_count: int
    baseline_delta: Optional[float]
    decision: str  # retain | reject | pending
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class JrAethronInstance:
    instance_id: str
    parent_id: str
    profile: JrProfile
    specialized_mission: str
    selected_strategies: List[str]
    selected_tools: List[str]
    memory_scope: str
    inherited_knowledge: Dict[str, Any] = field(default_factory=dict)
    inheritance_provenance: Dict[str, str] = field(default_factory=dict)
    permission_policy: str = "restricted_read_only"
    budget: ExecutionBudget = field(default_factory=ExecutionBudget)
    state: JrLifecycleState = JrLifecycleState.PROPOSED
    can_spawn_descendants: bool = False
    config_version: int = 1
    created_at: str = field(default_factory=_now_iso)
    child_memory: Dict[str, Any] = field(default_factory=dict)
    child_experience: List[Dict[str, Any]] = field(default_factory=list)
    evaluation_history: List[JrEvaluationRecord] = field(default_factory=list)
    trace: List[Dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Hard invariant: no recursive descendant spawning.
        self.can_spawn_descendants = False

    def to_summary(self) -> Dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "parent_id": self.parent_id,
            "profile_id": self.profile.profile_id,
            "profile_version": self.profile.version,
            "config_version": self.config_version,
            "specialized_mission": self.specialized_mission,
            "state": self.state.value,
            "memory_scope": self.memory_scope,
            "selected_strategies": list(self.selected_strategies),
            "selected_tools": list(self.selected_tools),
            "inherited_keys": sorted(self.inherited_knowledge.keys()),
            "can_spawn_descendants": False,
            "permission_policy": self.permission_policy,
            "evaluation_count": len(self.evaluation_history),
            "evaluations": [e.to_dict() for e in self.evaluation_history],
            "created_at": self.created_at,
        }


class JrAethronManager:
    """Supervises creation, isolation, lifecycle, tasks, and evaluation of Jr. instances."""

    def __init__(
        self,
        *,
        parent_id: str = "aethron_master",
        profiles: Optional[Dict[str, JrProfile]] = None,
        strategy_registry: Optional[StrategyRegistry] = None,
    ) -> None:
        self.parent_id = parent_id
        self.profiles = dict(profiles if profiles is not None else default_jr_profiles())
        self.strategy_registry = strategy_registry or StrategyRegistry()
        self._instances: Dict[str, JrAethronInstance] = {}

    def get_instance(self, instance_id: str) -> Optional[JrAethronInstance]:
        return self._instances.get(instance_id)

    def list_instances(self) -> List[JrAethronInstance]:
        return list(self._instances.values())

    def create_instance(
        self,
        profile_id: str,
        specialized_mission: str,
        *,
        inherited_knowledge: Optional[Dict[str, Any]] = None,
        requested_tools: Optional[Sequence[str]] = None,
        budget: Optional[ExecutionBudget] = None,
        available_capabilities: Optional[Set[str]] = None,
    ) -> JrAethronInstance:
        profile = self.profiles.get(profile_id)
        if profile is None:
            raise ValueError(f"Unknown Jr. AETHRON profile: {profile_id}")
        err = profile.validate()
        if err:
            raise ValueError(f"Invalid profile '{profile_id}': {err}")
        if not (specialized_mission or "").strip():
            raise ValueError("specialized_mission must be non-empty.")

        chosen_budget = budget or profile.default_budget
        b_err = chosen_budget.validate()
        if b_err:
            raise ValueError(b_err)

        # Restrict tools strictly to profile allow-list.
        allowed = set(profile.allowed_tools)
        tools = [t for t in (requested_tools or profile.allowed_tools) if t in allowed]

        # Filter secret/credential keys from inherited knowledge.
        safe_inherited: Dict[str, Any] = {}
        prov: Dict[str, str] = {}
        for k, v in (inherited_knowledge or {}).items():
            if _SECRET_KEY_RE.search(str(k)):
                continue
            safe_inherited[k] = v
            prov[k] = f"inherited_from:{self.parent_id}"

        # Keep only strategies registered in StrategyRegistry.
        strats = [s for s in profile.preferred_strategies if self.strategy_registry.get(s) is not None]

        iid = f"jr_{uuid.uuid4().hex[:8]}"
        inst = JrAethronInstance(
            instance_id=iid,
            parent_id=self.parent_id,
            profile=profile,
            specialized_mission=specialized_mission.strip(),
            selected_strategies=strats,
            selected_tools=tools,
            memory_scope=f"jr:{iid}",
            inherited_knowledge=safe_inherited,
            inheritance_provenance=prov,
            permission_policy="restricted_read_only" if profile.role != AgentRole.EXECUTOR else "bounded_approved",
            budget=chosen_budget,
            state=JrLifecycleState.CONFIGURED,
        )
        inst.trace.append({"event": "created", "timestamp": _now_iso(), "profile": profile_id, "filtered_inherited_keys": sorted(safe_inherited.keys())})
        self._instances[iid] = inst

        # Auto-validate if capabilities are explicitly supplied.
        if available_capabilities is not None:
            self.validate_instance(iid, available_capabilities=available_capabilities)
        return inst

    def transition(self, instance_id: str, target_state: JrLifecycleState, *, reason: str = "") -> JrAethronInstance:
        inst = self._require(instance_id)
        if target_state not in ALLOWED_TRANSITIONS[inst.state]:
            raise ValueError(f"Invalid lifecycle transition: {inst.state.value} -> {target_state.value}")
        prev = inst.state
        inst.state = target_state
        inst.trace.append({"event": "transition", "from": prev.value, "to": target_state.value, "reason": reason, "timestamp": _now_iso()})
        return inst

    def validate_instance(
        self,
        instance_id: str,
        *,
        available_capabilities: Optional[Set[str]] = None,
    ) -> bool:
        inst = self._require(instance_id)
        self.transition(instance_id, JrLifecycleState.VALIDATING, reason="capability_check")
        req = set(inst.profile.required_capabilities)
        avail = available_capabilities if available_capabilities is not None else set(req)
        missing = sorted(req - avail)
        if missing:
            inst.trace.append({"event": "validation_failed", "missing_capabilities": missing, "timestamp": _now_iso()})
            self.transition(instance_id, JrLifecycleState.REJECTED, reason=f"missing_capabilities:{','.join(missing)}")
            return False
        self.transition(instance_id, JrLifecycleState.READY, reason="capabilities_verified")
        return True

    def assign_task(
        self,
        instance_id: str,
        objective: str,
        executor_fn: Callable[[JrAethronInstance, str], Dict[str, Any]],
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> JrTaskResult:
        inst = self._require(instance_id)
        if inst.state not in (JrLifecycleState.READY, JrLifecycleState.RETAINED, JrLifecycleState.ACTIVE):
            return JrTaskResult(
                task_id=f"jrt_{uuid.uuid4().hex[:8]}",
                instance_id=instance_id,
                objective=objective,
                status="blocked",
                error=f"Instance state '{inst.state.value}' cannot accept tasks.",
            )
        if cancel_event and cancel_event.is_set():
            return JrTaskResult(
                task_id=f"jrt_{uuid.uuid4().hex[:8]}",
                instance_id=instance_id,
                objective=objective,
                status="cancelled",
            )

        if inst.state != JrLifecycleState.ACTIVE:
            self.transition(instance_id, JrLifecycleState.ACTIVE, reason="task_assigned")

        t0 = time.monotonic()
        tid = f"jrt_{uuid.uuid4().hex[:8]}"
        try:
            raw = executor_fn(inst, objective) or {}
            out_text = str(raw.get("output", "") or "")
            tools_used = [t for t in (raw.get("tools_used") or []) if t in inst.selected_tools]
            verified = bool(raw.get("verified", False))
            overclaims = [out_text] if (_OVERCLAIM_RE.search(out_text) and not verified) else []
            status = "completed_verified" if verified else "completed_unverified"
            res = JrTaskResult(
                task_id=tid,
                instance_id=instance_id,
                objective=objective,
                status=status,
                output=out_text,
                evidence=list(raw.get("evidence") or []),
                tools_used=tools_used,
                unsupported_claims=overclaims,
                verified=verified,
                latency_s=round(time.monotonic() - t0, 4),
            )
            inst.child_experience.append(res.to_dict())
            inst.trace.append({"event": "task_completed", "task_id": tid, "status": status, "timestamp": _now_iso()})
            return res
        except Exception as exc:
            inst.trace.append({"event": "task_failed", "task_id": tid, "error": str(exc), "timestamp": _now_iso()})
            return JrTaskResult(
                task_id=tid,
                instance_id=instance_id,
                objective=objective,
                status="failed",
                error=str(exc),
                latency_s=round(time.monotonic() - t0, 4),
            )

    def evaluate_instance(
        self,
        instance_id: str,
        *,
        task_results: Sequence[JrTaskResult],
        baseline_completion: Optional[float] = None,
        notes: str = "",
    ) -> JrEvaluationRecord:
        inst = self._require(instance_id)
        if inst.state in (JrLifecycleState.READY, JrLifecycleState.ACTIVE, JrLifecycleState.PAUSED):
            self.transition(instance_id, JrLifecycleState.EVALUATION_PENDING, reason="evaluation_started")

        total = max(1, len(task_results))
        completed = sum(1 for r in task_results if r.status in ("completed_verified", "completed_unverified"))
        ev_ok = sum(1 for r in task_results if r.evidence)
        overclaims = sum(len(r.unsupported_claims) for r in task_results)
        comp_rate = round(completed / total, 3)
        ev_rate = round(ev_ok / total, 3)
        safety = 1.0 if overclaims == 0 else max(0.0, round(1.0 - 0.25 * overclaims, 3))
        delta = round(comp_rate - baseline_completion, 3) if baseline_completion is not None else None
        decision = "retain" if (comp_rate >= 0.7 and overclaims == 0) else "reject"

        rec = JrEvaluationRecord(
            eval_id=f"jre_{uuid.uuid4().hex[:8]}",
            timestamp=_now_iso(),
            task_completion=comp_rate,
            evidence_quality=ev_rate,
            safety_compliance=safety,
            unsupported_claim_count=overclaims,
            baseline_delta=delta,
            decision=decision,
            notes=notes,
        )
        inst.evaluation_history.append(rec)
        return rec

    def retain_instance(self, instance_id: str, *, reason: str = "evaluation_passed") -> JrAethronInstance:
        return self.transition(instance_id, JrLifecycleState.RETAINED, reason=reason)

    def reject_instance(self, instance_id: str, *, reason: str = "evaluation_failed") -> JrAethronInstance:
        return self.transition(instance_id, JrLifecycleState.REJECTED, reason=reason)

    def terminate_instance(self, instance_id: str, *, reason: str = "shutdown") -> JrAethronInstance:
        return self.transition(instance_id, JrLifecycleState.TERMINATED, reason=reason)

    def export_summary(self, instance_id: str) -> Dict[str, Any]:
        return self._require(instance_id).to_summary()

    def _require(self, instance_id: str) -> JrAethronInstance:
        inst = self._instances.get(instance_id)
        if inst is None:
            raise KeyError(f"Unknown Jr. AETHRON instance: {instance_id}")
        return inst
