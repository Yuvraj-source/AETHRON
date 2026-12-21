"""Result-aware adaptive decision engine for AETHRON missions (Phase 3.6).

Decides what should happen after each executed step using actual structured
``SkillResult`` data, remaining plan state, execution budgets, loop detection,
and safety constraints.

The coordinator NEVER writes to the database directly and NEVER authorizes
unsafe actions. ``MissionExecutor`` validates and applies every decision.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from core.intelligence.providers.base import AIMessage, AIProvider, AIProviderCapability
from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy
from core.intelligence.skills.registry import SkillRegistry

DECISION_ACTIONS = {
    "continue",
    "add_step",
    "skip_redundant",
    "replan",
    "retry",
    "clarify",
    "request_approval",
    "stop_blocked",
    "complete",
}

_RESEARCH_FOLLOWUP_MEMORY_RE = re.compile(
    r"\b(?:analyz|summariz|synthesiz|cite|citation|publication\s+results|"
    r"research\s+results|sources\s+used|findings\s+from)\w*",
    re.IGNORECASE,
)


def _canonical_call_key(skill_name: Optional[str], params: Any) -> str:
    """Stable deduplication key for a ``(skill_name, params)`` call."""
    if not skill_name:
        return ""
    if isinstance(params, str):
        try:
            params_obj = json.loads(params)
        except Exception:
            params_obj = params
    else:
        params_obj = params
    return f"{skill_name}::{json.dumps(params_obj or {}, sort_keys=True, default=str)}"


def is_redundant_research_memory_step(step: Dict[str, Any]) -> bool:
    """Return True when a ``memory_recall`` step tries to re-read research output.

    Prevents small local models from generating useless ``memory_recall`` steps
    to "analyze/summarize/cite" results that ``web_research`` already returned.
    Genuine personal-memory queries are left completely untouched.
    """
    if step.get("skill_name") != "memory_recall":
        return False
    text = f"{step.get('title', '')} {step.get('description', '')}"
    return bool(_RESEARCH_FOLLOWUP_MEMORY_RE.search(text))


@dataclass
class ExecutionBudget:
    """Hard execution limits preventing runaway adaptive missions."""

    max_decisions: int = 10
    max_dynamic_steps: int = 3
    max_retries: int = 2
    max_duration_seconds: Optional[float] = 180.0
    max_duplicate_calls: int = 1


@dataclass
class StepOutcome:
    """Structured snapshot of a completed or failed mission step."""

    step_id: str
    position: int
    title: str
    skill_name: Optional[str]
    params: Dict[str, Any] = field(default_factory=dict)
    status: str = ""
    verification_outcome: str = ""
    error: Optional[str] = None
    error_category: Optional[str] = None
    output: str = ""
    data: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    confidence: Optional[str] = None
    limitations: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "position": self.position,
            "title": self.title,
            "skill_name": self.skill_name,
            "params": self.params,
            "status": self.status,
            "verification_outcome": self.verification_outcome,
            "error": self.error,
            "error_category": self.error_category,
            "output_preview": (self.output or "")[:600],
            "metadata": dict(self.metadata),
            "confidence": self.confidence,
            "limitations": list(self.limitations),
        }


@dataclass
class NextStepDecision:
    """Validated decision returned by :class:`AdaptiveCoordinator`."""

    action: str
    reason: str
    proposed_step: Optional[Dict[str, Any]] = None
    target_step_id: Optional[str] = None
    source: str = "deterministic"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "reason": self.reason,
            "proposed_step": self.proposed_step,
            "target_step_id": self.target_step_id,
            "source": self.source,
        }


class AdaptiveCoordinator:
    """Evaluates step outcomes and proposes safe, bounded next actions."""

    def __init__(
        self,
        budget: Optional[ExecutionBudget] = None,
        enable_provider_decisions: bool = False,
    ) -> None:
        self.budget = budget or ExecutionBudget()
        self.enable_provider_decisions = enable_provider_decisions
        self._decisions_made: Dict[str, int] = {}
        self._dynamic_steps_added: Dict[str, int] = {}
        self._start_times: Dict[str, float] = {}
        self._completed_calls: Dict[str, Set[str]] = {}
        self._failure_counts: Dict[str, Dict[str, int]] = {}
        self._outcomes: Dict[str, List[StepOutcome]] = {}

    def start_tracking(self, mission_id: str) -> None:
        self._start_times.setdefault(mission_id, time.monotonic())
        self._decisions_made.setdefault(mission_id, 0)
        self._dynamic_steps_added.setdefault(mission_id, 0)
        self._completed_calls.setdefault(mission_id, set())
        self._failure_counts.setdefault(mission_id, {})
        self._outcomes.setdefault(mission_id, [])

    def get_outcomes(self, mission_id: str) -> List[StepOutcome]:
        return list(self._outcomes.get(mission_id, []))

    def record_outcome(self, mission_id: str, outcome: StepOutcome) -> None:
        self.start_tracking(mission_id)
        self._outcomes[mission_id].append(outcome)
        call_key = _canonical_call_key(outcome.skill_name, outcome.params)
        if call_key and outcome.status == "completed":
            self._completed_calls[mission_id].add(call_key)
        if outcome.status in ("failed", "optional_failed", "verification_failed"):
            fail_key = f"{outcome.skill_name or 'none'}::{outcome.error_category or 'err'}::{(outcome.error or '')[:80]}"
            counts = self._failure_counts[mission_id]
            counts[fail_key] = counts.get(fail_key, 0) + 1

    def record_dynamic_step(self, mission_id: str) -> None:
        self.start_tracking(mission_id)
        self._dynamic_steps_added[mission_id] += 1

    def has_completed_call(self, mission_id: str, skill_name: Optional[str], params: Any) -> bool:
        key = _canonical_call_key(skill_name, params)
        return bool(key and key in self._completed_calls.get(mission_id, set()))

    def remaining_dynamic_steps(self, mission_id: str) -> int:
        used = self._dynamic_steps_added.get(mission_id, 0)
        return max(0, self.budget.max_dynamic_steps - used)

    def check_budget_exhausted(self, mission_id: str) -> Optional[str]:
        self.start_tracking(mission_id)
        if self._decisions_made[mission_id] >= self.budget.max_decisions:
            return f"Adaptive decision budget exhausted ({self.budget.max_decisions})."
        max_dur = self.budget.max_duration_seconds
        if max_dur is not None and max_dur > 0:
            elapsed = time.monotonic() - self._start_times[mission_id]
            if elapsed >= max_dur:
                return f"Mission duration budget exhausted ({elapsed:.1f}s >= {max_dur:.1f}s)."
        return None

    def check_failure_loop(self, mission_id: str) -> Optional[str]:
        counts = self._failure_counts.get(mission_id, {})
        for fail_key, count in counts.items():
            # Allow normal bounded retries (up to MAX_STEP_RETRIES=2 => 3 attempts)
            # before classifying as a runaway failure loop.
            if count >= 4:
                return f"Repeated identical failure detected ({count}x): {fail_key}"
        return None

    def validate_proposed_step(
        self,
        raw_step: Any,
        registry: SkillRegistry,
        safety: Optional[SafetyPolicy] = None,
        mission_id: Optional[str] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Strictly validate a dynamically proposed step before persistence."""
        if not isinstance(raw_step, dict):
            return None, "Proposed step must be a dictionary."
        title = str(raw_step.get("title") or "").strip()
        if not title:
            return None, "Proposed step is missing a title."
        raw_skill = raw_step.get("skill_name")
        skill_name = str(raw_skill).strip() if isinstance(raw_skill, str) else ""
        if not skill_name or not registry.has(skill_name):
            return None, f"Proposed skill {skill_name!r} is not registered."
        if not registry.is_available(skill_name):
            return None, f"Proposed skill {skill_name!r} is not available."

        raw_params = raw_step.get("input_params") or {}
        ok, normalized, err = registry.validate_params(skill_name, raw_params)
        if not ok:
            return None, f"Invalid parameters for proposed skill {skill_name!r}: {err}"

        if mission_id and self.has_completed_call(mission_id, skill_name, normalized):
            return None, (
                f"Duplicate call blocked: {skill_name!r} with identical "
                "parameters already completed in this mission."
            )

        effective_safety = safety or DEFAULT_SAFETY_POLICY
        skill = registry.get(skill_name)
        declared = skill.permission_category if skill else None
        category = effective_safety.categorize(skill_name, declared_category=declared)
        requires_approval = bool(raw_step.get("requires_approval")) or category in (
            "destructive",
            "external_communication",
            "requires_approval",
        )

        return {
            "title": title[:200],
            "description": str(raw_step.get("description") or "").strip()[:1000],
            "skill_name": skill_name,
            "input_params": normalized,
            "depends_on": raw_step.get("depends_on") or [],
            "is_optional": bool(raw_step.get("is_optional", True)),
            "requires_approval": requires_approval,
        }, None

    def decide_next(
        self,
        mission: Dict[str, Any],
        last_outcome: Optional[StepOutcome],
        ready_steps: List[Dict[str, Any]],
        registry: SkillRegistry,
        safety: Optional[SafetyPolicy] = None,
        provider: Optional[AIProvider] = None,
    ) -> NextStepDecision:
        """Choose the next safe, result-aware action for ``mission``."""
        mission_id = mission["id"]
        self.start_tracking(mission_id)

        # Respect user control strictly.
        if mission.get("status") in ("cancelled", "paused"):
            return NextStepDecision(
                action="stop_blocked",
                reason=f"Mission is {mission.get('status')}; adaptive execution halted.",
            )

        budget_err = self.check_budget_exhausted(mission_id)
        if budget_err:
            return NextStepDecision(action="stop_blocked", reason=budget_err)

        loop_err = self.check_failure_loop(mission_id)
        if loop_err:
            return NextStepDecision(action="stop_blocked", reason=loop_err)

        self._decisions_made[mission_id] += 1

        # 1. Check if the next ready step duplicates an already completed call
        #    or is a redundant memory_recall after a web_research step.
        has_completed_research = any(
            o.skill_name == "web_research" and o.status == "completed"
            for o in self._outcomes.get(mission_id, [])
        )
        if ready_steps:
            nxt = ready_steps[0]
            skill_name = nxt.get("skill_name")
            params = nxt.get("input_params")
            if self.has_completed_call(mission_id, skill_name, params):
                return NextStepDecision(
                    action="skip_redundant",
                    target_step_id=nxt["id"],
                    reason=(
                        f"Step {nxt['position']} duplicates an already completed "
                        f"{skill_name!r} call; reusing prior result."
                    ),
                )
            if has_completed_research and is_redundant_research_memory_step(nxt):
                return NextStepDecision(
                    action="skip_redundant",
                    target_step_id=nxt["id"],
                    reason=(
                        f"Step {nxt['position']} ({nxt['title']!r}) would search "
                        "long-term memory for research results already retrieved "
                        "in this mission; skipping to avoid redundant work."
                    ),
                )

        # 2. Optional provider-assisted follow-up decision (strictly validated).
        if (
            self.enable_provider_decisions
            and provider is not None
            and last_outcome is not None
            and AIProviderCapability.CHAT in provider.capabilities
            and self.remaining_dynamic_steps(mission_id) > 0
            and not ready_steps
        ):
            decision = self._ask_provider_decision(
                mission, last_outcome, registry, safety, provider
            )
            if decision is not None:
                return decision

        # 3. Default deterministic behavior: continue or complete.
        if ready_steps:
            return NextStepDecision(
                action="continue",
                reason="Proceeding to the next ready step.",
            )
        return NextStepDecision(
            action="complete",
            reason="No remaining ready steps.",
        )

    def _ask_provider_decision(
        self,
        mission: Dict[str, Any],
        last_outcome: StepOutcome,
        registry: SkillRegistry,
        safety: Optional[SafetyPolicy],
        provider: AIProvider,
    ) -> Optional[NextStepDecision]:
        """Ask the active provider for one bounded, JSON-validated follow-up."""
        if not provider.is_available():
            return None

        caps = [
            f"- {c['name']} [{c['permission_category']}]: {c['description']}"
            for c in registry.list_capabilities(available_only=True)
        ]
        prompt = (
            "You are AETHRON's adaptive mission controller. "
            "Inspect the goal and the last step's ACTUAL result. "
            "Return ONLY valid JSON:\n"
            '{"action": "complete" | "add_step" | "stop_blocked", '
            '"reason": "short explanation", '
            '"proposed_step": null | {"title": "...", "description": "...", '
            '"skill_name": "...", "input_params": {...}, "is_optional": true}}\n'
            "Rules:\n"
            "- Only propose a skill listed in AVAILABLE SKILLS.\n"
            "- Never repeat an identical search or call that already ran.\n"
            "- Prefer 'complete' if the goal already has usable cited output.\n"
            "- Never invent facts or bypass safety.\n\n"
            "AVAILABLE SKILLS:\n" + "\n".join(caps)
        )
        user_msg = (
            f"Goal: {mission.get('goal_text') or mission.get('title')}\n"
            f"Last step outcome:\n{json.dumps(last_outcome.to_dict(), indent=2)}"
        )
        try:
            resp = provider.chat([
                AIMessage(role="system", content=prompt),
                AIMessage(role="user", content=user_msg),
            ])
            raw = (resp.content or "").strip()
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if not match:
                return None
            data = json.loads(match.group(0))
        except Exception:
            return None

        if not isinstance(data, dict):
            return None
        action = str(data.get("action") or "").strip().lower()
        reason = str(data.get("reason") or "Provider adaptive decision.").strip()[:300]
        if action == "complete":
            return NextStepDecision(action="complete", reason=reason, source="provider")
        if action == "stop_blocked":
            return NextStepDecision(action="stop_blocked", reason=reason, source="provider")
        if action == "add_step":
            validated, err = self.validate_proposed_step(
                data.get("proposed_step"), registry, safety=safety,
                mission_id=mission["id"],
            )
            if validated is None:
                return NextStepDecision(
                    action="complete",
                    reason=f"Rejected invalid dynamic step ({err}); finalizing honestly.",
                    source="deterministic",
                )
            return NextStepDecision(
                action="add_step",
                reason=reason,
                proposed_step=validated,
                source="provider",
            )
        return None
