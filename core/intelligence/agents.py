"""Master Intelligence & Specialist Agent Coordination for AETHRON Core (Phase 4.6).

AETHRON remains the single master intelligence and final decision-maker.
Specialist roles (Researcher, Planner, Executor, Reviewer) are lightweight,
policy-bound configurations over the existing :class:`AIProvider`,
:class:`SkillRegistry`, and :class:`SafetyPolicy` — never independent
heavyweight agents with self-granted permissions.

Safety invariants:
- No recursive agent spawning.
- Agents inherit AETHRON's :class:`SafetyPolicy`; they cannot escalate permissions.
- Hard limits on task count, concurrency, retries, timeouts, and cancellation.
- Reviewer rejects weak/unsupported results; confident text is never marked verified.
- No secrets or raw sensitive memory logged in coordinator trace records.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from enum import Enum
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from core.intelligence.goals import GoalSpec, interpret_goal
from core.intelligence.providers.base import AIMessage, AIProvider
from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy
from core.intelligence.skills.registry import SkillRegistry
from core.intelligence.verification import VerificationEngine


class AgentRole(str, Enum):
    """Supported specialist roles supervised by Master AETHRON."""

    RESEARCHER = "researcher"
    PLANNER = "planner"
    EXECUTOR = "executor"
    REVIEWER = "reviewer"


@dataclass
class AgentProfile:
    """Lightweight configuration for a specialist role."""

    role: AgentRole
    description: str
    allowed_permission_categories: Set[str] = field(default_factory=lambda: {"read_only"})
    can_spawn_subagents: bool = False  # Enforced False to prevent recursive spawning.
    default_timeout_seconds: float = 30.0
    max_retries: int = 1
    system_guidance: str = ""


DEFAULT_AGENT_PROFILES: Dict[AgentRole, AgentProfile] = {
    AgentRole.RESEARCHER: AgentProfile(
        role=AgentRole.RESEARCHER,
        description="Gathers information, sources, and citations (read-only).",
        allowed_permission_categories={"read_only"},
        system_guidance="Gather evidence and preserve source URLs. Never invent citations.",
    ),
    AgentRole.PLANNER: AgentProfile(
        role=AgentRole.PLANNER,
        description="Breaks objectives into structured, validated steps.",
        allowed_permission_categories={"read_only"},
        system_guidance="Produce concise, dependency-aware plans using registered skills only.",
    ),
    AgentRole.EXECUTOR: AgentProfile(
        role=AgentRole.EXECUTOR,
        description="Executes approved tasks through registered skills under SafetyPolicy.",
        allowed_permission_categories={"read_only", "system_change"},
        system_guidance="Execute only permitted, approved skills and report real outcomes.",
    ),
    AgentRole.REVIEWER: AgentProfile(
        role=AgentRole.REVIEWER,
        description="Evaluates results for completeness, evidence, risks, and conflicts.",
        allowed_permission_categories={"read_only"},
        system_guidance="Reject unsupported claims, missing evidence, or conflicting outputs.",
    ),
}


@dataclass
class AgentTask:
    """Bounded unit of work delegated by Master AETHRON to a specialist role."""

    task_id: str
    role: AgentRole
    objective: str
    expected_output: str = ""
    constraints: List[str] = field(default_factory=list)
    skill_name: Optional[str] = None
    skill_params: Dict[str, Any] = field(default_factory=dict)
    depends_on: List[str] = field(default_factory=list)
    requires_approval: bool = False
    approved: bool = False
    timeout_seconds: float = 30.0
    max_retries: int = 1
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentResult:
    """Normalized outcome returned by a specialist task."""

    task_id: str
    role: AgentRole
    status: str  # completed | failed | blocked | timeout | cancelled | rejected | approval_required
    output: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    verified: bool = False
    error: Optional[str] = None
    attempts: int = 1
    duration_seconds: float = 0.0
    conflicts_with: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "role": self.role.value,
            "status": self.status,
            "output": self.output[:1000],
            "verified": self.verified,
            "error": self.error,
            "attempts": self.attempts,
            "duration_seconds": round(self.duration_seconds, 4),
            "conflicts_with": list(self.conflicts_with),
        }


@dataclass
class CoordinationOutcome:
    """Final synthesized outcome produced by Master AETHRON."""

    status: str  # completed_verified | completed_unverified | partial | failed | cancelled | approval_required
    summary: str
    verified: bool
    results: List[AgentResult]
    conflicts: List[str] = field(default_factory=list)
    review_issues: List[str] = field(default_factory=list)
    trace: List[Dict[str, Any]] = field(default_factory=list)


class AgentCoordinator:
    """Master coordinator supervising bounded specialist agent execution."""

    def __init__(
        self,
        *,
        safety: Optional[SafetyPolicy] = None,
        registry: Optional[SkillRegistry] = None,
        provider: Optional[AIProvider] = None,
        research_engine: Optional[Any] = None,
        world_model: Optional[Any] = None,
        profiles: Optional[Dict[AgentRole, AgentProfile]] = None,
        max_tasks: int = 8,
        max_workers: int = 3,
        max_retries: int = 2,
    ) -> None:
        self.safety = safety or DEFAULT_SAFETY_POLICY
        self.registry = registry
        self.provider = provider
        self.research_engine = research_engine
        self.world_model = world_model
        self.verifier = VerificationEngine()
        self.profiles: Dict[AgentRole, AgentProfile] = dict(DEFAULT_AGENT_PROFILES)
        if profiles:
            self.profiles.update(profiles)
        # Hard-enforce no recursive spawning across all profiles.
        for prof in self.profiles.values():
            prof.can_spawn_subagents = False
        self.max_tasks = max(1, int(max_tasks))
        self.max_workers = max(1, int(max_workers))
        self.max_retries = max(0, int(max_retries))
        self._cancel_event = threading.Event()
        self.trace_log: List[Dict[str, Any]] = []

    def cancel(self) -> None:
        """Signal cooperative cancellation for running/queued tasks."""
        self._cancel_event.set()

    def reset_cancellation(self) -> None:
        self._cancel_event.clear()

    def should_delegate(self, goal_type: str, step_count: int = 1) -> bool:
        """Decide when multi-agent delegation adds value vs direct response."""
        if goal_type in ("direct_question", "simple_command", "casual_conversation", "needs_clarification"):
            return False
        return goal_type in ("multi_step_goal", "research") or step_count >= 2

    def _check_safety(self, task: AgentTask) -> Optional[str]:
        """Return denial reason if task violates safety or approval policy."""
        profile = self.profiles.get(task.role)
        if profile is None:
            return f"Unknown agent role: {task.role}"

        if task.skill_name:
            check = self.safety.validate_tool_execution(
                task.skill_name,
                user_approved=task.approved,
                context=task.skill_params,
            )
            if not check.get("allowed", False):
                return check.get("reason") or f"Action '{task.skill_name}' denied by SafetyPolicy."
            if task.skill_name in self.safety.DESTRUCTIVE_ACTIONS or task.skill_name in self.safety.EXTERNAL_COMMUNICATION_ACTIONS:
                if "system_change" not in profile.allowed_permission_categories:
                    return f"Role '{task.role.value}' cannot execute modifying skill '{task.skill_name}'."
                if not task.approved:
                    return f"Explicit approval required for '{task.skill_name}'."

        if task.requires_approval and not task.approved:
            return f"Task '{task.task_id}' requires explicit user approval."
        return None

    def _record_trace(self, event: str, task_id: str, role: str, detail: str = "") -> None:
        self.trace_log.append({
            "event": event,
            "task_id": task_id,
            "role": role,
            "detail": (detail or "")[:200],
        })

    def _run_single(
        self,
        task: AgentTask,
        handler: Optional[Callable[[AgentTask], AgentResult]] = None,
    ) -> AgentResult:
        if self._cancel_event.is_set():
            self._record_trace("cancelled", task.task_id, task.role.value)
            return AgentResult(task_id=task.task_id, role=task.role, status="cancelled", error="Cancelled by user.")

        denial = self._check_safety(task)
        if denial is not None:
            low = denial.lower()
            status = "approval_required" if ("approval" in low or "confirm" in low) else "blocked"
            self._record_trace(status, task.task_id, task.role.value, denial)
            return AgentResult(task_id=task.task_id, role=task.role, status=status, error=denial, verified=False)

        allowed_retries = min(max(0, int(task.max_retries)), self.max_retries)
        # Never auto-retry destructive/approval-gated tasks.
        if task.requires_approval or (
            task.skill_name and task.skill_name in self.safety.DESTRUCTIVE_ACTIONS
        ):
            allowed_retries = 0

        start = time.monotonic()
        last_result: Optional[AgentResult] = None
        for attempt in range(1, allowed_retries + 2):
            if self._cancel_event.is_set():
                return AgentResult(
                    task_id=task.task_id,
                    role=task.role,
                    status="cancelled",
                    error="Cancelled before retry.",
                    attempts=attempt,
                    duration_seconds=time.monotonic() - start,
                )
            try:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(self._invoke_task, task, handler)
                    res = fut.result(timeout=max(0.05, float(task.timeout_seconds)))
                res.attempts = attempt
                res.duration_seconds = time.monotonic() - start
                last_result = res
                if res.status == "completed":
                    self._record_trace("completed", task.task_id, task.role.value, f"verified={res.verified}")
                    return res
            except FutureTimeout:
                last_result = AgentResult(
                    task_id=task.task_id,
                    role=task.role,
                    status="timeout",
                    error=f"Task timed out after {task.timeout_seconds}s.",
                    attempts=attempt,
                    duration_seconds=time.monotonic() - start,
                )
                self._record_trace("timeout", task.task_id, task.role.value)
            except Exception as exc:
                last_result = AgentResult(
                    task_id=task.task_id,
                    role=task.role,
                    status="failed",
                    error=str(exc),
                    attempts=attempt,
                    duration_seconds=time.monotonic() - start,
                )
                self._record_trace("failed", task.task_id, task.role.value, str(exc))

        return last_result or AgentResult(task_id=task.task_id, role=task.role, status="failed", error="No result.")

    def _invoke_task(
        self,
        task: AgentTask,
        handler: Optional[Callable[[AgentTask], AgentResult]],
    ) -> AgentResult:
        if handler is not None:
            return handler(task)
        if task.skill_name and self.registry is not None:
            sr = self.registry.execute(task.skill_name, task.skill_params)
            if sr.success:
                return AgentResult(
                    task_id=task.task_id,
                    role=task.role,
                    status="completed",
                    output=sr.output,
                    data=dict(sr.data or {}) if isinstance(sr.data, dict) else {"value": sr.data},
                    verified=bool(sr.verified),
                )
            return AgentResult(
                task_id=task.task_id,
                role=task.role,
                status="failed",
                output=sr.output,
                error=sr.error or "Skill execution failed.",
                verified=False,
            )
        return AgentResult(
            task_id=task.task_id,
            role=task.role,
            status="blocked",
            error="No handler or registered skill assigned to agent task.",
            verified=False,
        )

    # -- real built-in specialist execution (Phase 4.7) --------------------

    def _default_role_handler(self, role: AgentRole) -> Optional[Callable[[AgentTask], AgentResult]]:
        if role == AgentRole.RESEARCHER:
            return self._exec_researcher
        if role == AgentRole.PLANNER:
            return self._exec_planner
        if role == AgentRole.REVIEWER:
            return self._exec_reviewer
        return None  # EXECUTOR runs registered skills via _invoke_task directly.

    def _exec_researcher(self, task: AgentTask) -> AgentResult:
        if self.research_engine is not None:
            res = self.research_engine.research(task.objective)
            sources = []
            get_info = getattr(self.research_engine, "get_all_source_info", None)
            if callable(get_info):
                sources = list(get_info() or [])
            v_rep = self.verifier.verify_research(
                getattr(res, "summary", ""),
                sources=sources,
                conflicting_evidence=getattr(res, "conflicting_evidence", []),
                limitations=getattr(res, "limitations", []),
                research_status=getattr(res, "status", "completed"),
            )
            ok = getattr(res, "status", "") != "failed" and bool(getattr(res, "summary", "").strip())
            return AgentResult(
                task_id=task.task_id,
                role=task.role,
                status="completed" if ok else "failed",
                output=getattr(res, "summary", ""),
                data={
                    "sources": sources,
                    "limitations": list(getattr(res, "limitations", []) or []),
                    "conflicting_evidence": list(getattr(res, "conflicting_evidence", []) or []),
                    "verification_status": v_rep.status,
                },
                verified=v_rep.verified,
                error=None if ok else "Research returned no usable summary.",
            )
        if self.registry is not None and self.registry.get("web_research") is not None:
            sr = self.registry.execute("web_research", {"question": task.objective})
            data = dict(sr.data or {}) if isinstance(sr.data, dict) else {}
            return AgentResult(
                task_id=task.task_id,
                role=task.role,
                status="completed" if sr.success else "failed",
                output=sr.output,
                data=data,
                verified=bool(sr.verified),
                error=None if sr.success else (sr.error or "web_research failed."),
            )
        if self.provider is not None and self.provider.is_available():
            resp = self.provider.chat([
                AIMessage(role="system", content=self.profiles[AgentRole.RESEARCHER].system_guidance),
                AIMessage(role="user", content=task.objective),
            ])
            # Text-only provider claim has no external citations -> verified=False.
            return AgentResult(
                task_id=task.task_id,
                role=task.role,
                status="completed" if (resp.content or "").strip() else "failed",
                output=(resp.content or "").strip(),
                data={"sources": [], "evidence_kind": "model_claim"},
                verified=False,
            )
        return AgentResult(
            task_id=task.task_id,
            role=task.role,
            status="blocked",
            error="No research engine, web_research skill, or available provider.",
            verified=False,
        )

    def _exec_planner(self, task: AgentTask) -> AgentResult:
        if self.provider is None:
            return AgentResult(
                task_id=task.task_id,
                role=task.role,
                status="blocked",
                error="No AIProvider configured for Planner role.",
                verified=False,
            )
        if not self.provider.is_available():
            return AgentResult(
                task_id=task.task_id,
                role=task.role,
                status="failed",
                error="Planner provider is unavailable.",
                verified=False,
            )
        avail = [s.name for s in self.registry.list_skills()] if self.registry is not None else []
        world_ctx = task.metadata.get("world_context") or ""
        prompt = f"Goal: {task.objective}\n"
        if world_ctx:
            prompt += f"{world_ctx}\n"
        prompt += (
            f"Available skills: {', '.join(avail) or 'none'}\n"
            "List 2-4 concise actionable steps."
        )
        resp = self.provider.chat([
            AIMessage(role="system", content=self.profiles[AgentRole.PLANNER].system_guidance),
            AIMessage(role="user", content=prompt),
        ])
        text = (resp.content or "").strip()
        if not text:
            return AgentResult(
                task_id=task.task_id,
                role=task.role,
                status="failed",
                error="Planner provider returned empty output.",
                verified=False,
            )
        return AgentResult(
            task_id=task.task_id,
            role=task.role,
            status="completed",
            output=text,
            data={"available_skills": avail, "evidence_kind": "inference"},
            verified=False,
        )

    def _exec_reviewer(self, task: AgentTask) -> AgentResult:
        prior = task.metadata.get("prior_results") or []
        issues = self.review_results(prior)
        world_ctx = task.metadata.get("world_context") or ""
        if self.provider is not None and self.provider.is_available() and prior:
            digest = "\n".join(
                f"- {r.task_id} ({r.role.value}): status={r.status}, verified={r.verified}, out={(r.output or '')[:200]}"
                for r in prior
            )
            review_prompt = f"Goal: {task.objective}\n"
            if world_ctx:
                review_prompt += f"{world_ctx}\n"
            review_prompt += f"Results:\n{digest}\nGive a concise review."
            resp = self.provider.chat([
                AIMessage(role="system", content=self.profiles[AgentRole.REVIEWER].system_guidance),
                AIMessage(role="user", content=review_prompt),
            ])
            text = (resp.content or "").strip()
        else:
            text = "No issues detected." if not issues else "Review issues: " + "; ".join(issues)
        return AgentResult(
            task_id=task.task_id,
            role=task.role,
            status="rejected" if issues else "completed",
            output=text,
            data={"issues": issues, "reviewed_count": len(prior)},
            verified=False,  # Reviewer synthesis is an assessment, not ground truth.
            error="; ".join(issues) if issues else None,
        )

    def coordinate_goal(
        self,
        user_goal: str,
        *,
        parallel: bool = False,
        skill_task: Optional[AgentTask] = None,
        simulate: bool = False,
    ) -> CoordinationOutcome:
        """Interpret ``user_goal`` into a :class:`GoalSpec` and run specialist tasks.

        Simple questions/greetings are NOT delegated across multiple agents.
        """
        avail = [s.name for s in self.registry.list_skills()] if self.registry is not None else []
        goal = interpret_goal(user_goal, available_skills=avail)

        if goal.planning_status in ("prohibited", "blocked_missing_capability"):
            return CoordinationOutcome(
                status="failed",
                summary=f"Goal blocked ({goal.planning_status}): {goal.unavailable_capabilities}",
                verified=False,
                results=[],
                trace=list(self.trace_log),
            )

        if not self.should_delegate(goal.goal_type, step_count=2 if skill_task else 1):
            return CoordinationOutcome(
                status="completed_unverified",
                summary=f"Delegation skipped for '{goal.goal_type}' (handle directly in Core).",
                verified=False,
                results=[],
                trace=list(self.trace_log),
            )

        world_ctx = ""
        if self.world_model is not None:
            try:
                world_ctx = self.world_model.format_context_summary(goal.original_goal)
            except Exception:
                world_ctx = ""

        tasks: List[AgentTask] = []
        if goal.goal_type == "research":
            tasks.append(AgentTask("research_1", AgentRole.RESEARCHER, goal.original_goal, metadata={"world_context": world_ctx}))
        elif goal.goal_type == "multi_step_goal" or skill_task is not None:
            tasks.append(AgentTask("plan_1", AgentRole.PLANNER, goal.original_goal, metadata={"world_context": world_ctx}))
            if skill_task is not None:
                if world_ctx and "world_context" not in skill_task.metadata:
                    skill_task.metadata["world_context"] = world_ctx
                if "plan_1" not in skill_task.depends_on:
                    skill_task.depends_on = [*skill_task.depends_on, "plan_1"]
                tasks.append(skill_task)

        sim_note = ""
        if simulate and tasks:
            try:
                from core.world.shadow_world import ShadowWorld, SimulatedAction, SimulatedPlan

                sw = ShadowWorld.from_world_model(
                    self.world_model,
                    safety=self.safety,
                    registered_skills=set(avail) if avail else None,
                )
                sim_actions = [
                    SimulatedAction(
                        action_id=t.task_id,
                        skill_name=t.skill_name or "system_status",
                        description=t.objective,
                        reversible=(t.skill_name not in self.safety.DESTRUCTIVE_ACTIONS),
                    )
                    for t in tasks
                ]
                sim_rep = sw.compare_plans([SimulatedPlan("primary", "Primary Plan", sim_actions)])
                sim_note = f" | sim={'feasible' if sim_rep.selected_plan_id else 'blocked'}"
            except Exception:
                sim_note = " | sim=unavailable"

        handlers: Dict[AgentRole, Callable[[AgentTask], AgentResult]] = {
            AgentRole.RESEARCHER: self._exec_researcher,
            AgentRole.PLANNER: self._exec_planner,
            AgentRole.REVIEWER: self._exec_reviewer,
        }
        outcome = self.execute_plan(tasks, handlers=handlers, parallel=parallel)

        # Master AETHRON always runs a bounded final Reviewer pass over collected results.
        review_task = AgentTask(
            "review_final",
            AgentRole.REVIEWER,
            goal.original_goal,
            metadata={"prior_results": list(outcome.results), "world_context": world_ctx},
        )
        review_res = self._run_single(review_task, self._exec_reviewer)
        all_results = [*outcome.results, review_res]
        all_issues = list(outcome.review_issues)
        if review_res.status == "rejected" and review_res.error:
            all_issues.append(review_res.error)

        verified_final = outcome.verified and review_res.status == "completed" and not all_issues
        final_status = outcome.status
        if verified_final:
            final_status = "completed_verified"
        elif outcome.status == "completed_verified" and not verified_final:
            final_status = "completed_unverified"

        return CoordinationOutcome(
            status=final_status,
            summary=f"{outcome.summary}{sim_note} | reviewer={review_res.status}",
            verified=verified_final,
            results=all_results,
            conflicts=outcome.conflicts,
            review_issues=all_issues,
            trace=list(self.trace_log),
        )

    def detect_conflicts(self, results: Sequence[AgentResult]) -> List[str]:
        """Detect contradictory claims across specialist results using shared keys."""
        conflicts: List[str] = []
        seen_claims: Dict[str, tuple[str, Any]] = {}
        for res in results:
            if res.status != "completed" or not isinstance(res.data, dict):
                continue
            claim_key = res.data.get("claim_key")
            claim_val = res.data.get("claim_value")
            if not claim_key or claim_val is None:
                continue
            if claim_key in seen_claims:
                prev_id, prev_val = seen_claims[claim_key]
                if prev_val != claim_val:
                    msg = f"Conflict on '{claim_key}': {prev_id}={prev_val!r} vs {res.task_id}={claim_val!r}."
                    conflicts.append(msg)
                    res.conflicts_with.append(prev_id)
            else:
                seen_claims[claim_key] = (res.task_id, claim_val)
        return conflicts

    def review_results(self, results: Sequence[AgentResult]) -> List[str]:
        """Reviewer check rejecting empty, unverified-when-required, or unsupported outputs."""
        issues: List[str] = []
        for res in results:
            if res.status != "completed":
                continue
            if not (res.output or "").strip() and not res.data:
                issues.append(f"Task '{res.task_id}' ({res.role.value}) returned empty output.")
            if res.role == AgentRole.RESEARCHER and not res.data.get("sources"):
                issues.append(f"Researcher task '{res.task_id}' lacks source citations.")
        return issues

    def execute_plan(
        self,
        tasks: Sequence[AgentTask],
        *,
        handlers: Optional[Dict[AgentRole, Callable[[AgentTask], AgentResult]]] = None,
        parallel: bool = False,
    ) -> CoordinationOutcome:
        """Execute bounded specialist tasks sequentially or in parallel where safe."""
        if len(tasks) > self.max_tasks:
            return CoordinationOutcome(
                status="failed",
                summary=f"Task count ({len(tasks)}) exceeds coordinator limit ({self.max_tasks}).",
                verified=False,
                results=[],
                trace=list(self.trace_log),
            )

        hmap = handlers or {}
        results_by_id: Dict[str, AgentResult] = {}
        ordered_results: List[AgentResult] = []

        if parallel:
            # Parallel execution only for tasks with no unmet dependencies.
            ready = [t for t in tasks if not t.depends_on]
            deferred = [t for t in tasks if t.depends_on]
            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                futs = {
                    pool.submit(self._run_single, t, hmap.get(t.role)): t
                    for t in ready
                }
                for fut, task in futs.items():
                    res = fut.result()
                    results_by_id[task.task_id] = res
                    ordered_results.append(res)
            for task in deferred:
                if any(
                    results_by_id.get(dep) is None or results_by_id[dep].status != "completed"
                    for dep in task.depends_on
                ):
                    res = AgentResult(
                        task_id=task.task_id,
                        role=task.role,
                        status="blocked",
                        error=f"Prerequisite(s) incomplete: {task.depends_on}",
                        verified=False,
                    )
                else:
                    res = self._run_single(task, hmap.get(task.role))
                results_by_id[task.task_id] = res
                ordered_results.append(res)
        else:
            for task in tasks:
                if any(
                    results_by_id.get(dep) is None or results_by_id[dep].status != "completed"
                    for dep in task.depends_on
                ):
                    res = AgentResult(
                        task_id=task.task_id,
                        role=task.role,
                        status="blocked",
                        error=f"Prerequisite(s) incomplete: {task.depends_on}",
                        verified=False,
                    )
                else:
                    res = self._run_single(task, hmap.get(task.role))
                results_by_id[task.task_id] = res
                ordered_results.append(res)

        conflicts = self.detect_conflicts(ordered_results)
        review_issues = self.review_results(ordered_results)

        statuses = [r.status for r in ordered_results]
        completed = [r for r in ordered_results if r.status == "completed"]
        verified_all = bool(completed) and len(completed) == len(ordered_results) and all(r.verified for r in completed) and not conflicts and not review_issues

        if "cancelled" in statuses and not completed:
            final_status = "cancelled"
        elif "approval_required" in statuses and not completed:
            final_status = "approval_required"
        elif verified_all:
            final_status = "completed_verified"
        elif len(completed) == len(ordered_results) and ordered_results:
            final_status = "completed_unverified"
        elif completed:
            final_status = "partial"
        else:
            final_status = "failed"

        summary = (
            f"Coordinated {len(ordered_results)} specialist task(s): "
            f"{len(completed)} completed, {len(ordered_results) - len(completed)} incomplete/blocked | "
            f"status={final_status} | conflicts={len(conflicts)} | review_issues={len(review_issues)}"
        )
        return CoordinationOutcome(
            status=final_status,
            summary=summary,
            verified=verified_all,
            results=ordered_results,
            conflicts=conflicts,
            review_issues=review_issues,
            trace=list(self.trace_log),
        )
