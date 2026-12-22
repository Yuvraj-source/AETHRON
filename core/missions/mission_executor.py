"""Mission execution engine for AETHRON Core.

Executes mission steps one at a time with safety gating, approval tracking,
result verification, bounded retries, and error recovery. The Core controls
all execution; AI providers only interpret intent and suggest plans.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

_logger = logging.getLogger(__name__)

from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy, _params_hash
from core.intelligence.skills.base import (
    ERROR_EXECUTION,
    ERROR_INVALID_INPUT,
    ERROR_TIMEOUT,
    ERROR_UNAVAILABLE,
    SkillResult,
)
from core.intelligence.skills.builtin import register_builtin_skills
from core.intelligence.skills.registry import SkillRegistry
from core.missions.adaptive import AdaptiveCoordinator, StepOutcome
from core.missions.mission_engine import MissionEngine
from core.missions.mission_store import (
    MISSION_STATUSES,
    STEP_APPROVAL_STATUSES,
    STEP_STATUSES,
)

# Maximum retries for a single step. Only safe (read-only or idempotent)
# actions are retried; destructive actions are never retried after failure.
MAX_STEP_RETRIES = 2

# Keywords used to match step titles/descriptions to registered skills.
_SKILL_KEYWORD_MAP: Dict[str, List[str]] = {
    "system_status": ["system", "status", "computer", "ram", "disk", "processor"],
    "date_time": ["time", "date", "clock", "today"],
    "memory_recall": ["remember", "recall", "memory"],
    "memory_list": ["list memories", "my memories"],
    "battery_status": ["battery", "charge", "power"],
    "wifi_status": ["wifi", "wireless", "network"],
    "app_open": ["open", "launch", "start"],
    "app_close": ["close", "exit"],
    "volume_change": ["volume", "mute", "unmute"],
    "folder_open": ["folder", "downloads", "documents", "desktop", "pictures"],
    "website_open": ["website", "browser", "google", "youtube", "github"],
    "screenshot": ["screenshot", "capture", "capture screen"],
    "web_research": ["research", "investigate", "look up", "web search"],
}


def _extract_target(text: str) -> Optional[str]:
    """Extract an app/website/folder target from step text."""
    text_lower = text.lower()

    from core.system_control import APPS, WEBSITES

    # Check apps
    for name in APPS:
        if name in text_lower:
            return name
    for name in WEBSITES:
        if name in text_lower:
            return name

    # Check folders
    for folder in ("downloads", "documents", "desktop", "pictures"):
        if folder in text_lower:
            return folder

    return None


def _extract_volume_action(text: str) -> Optional[str]:
    """Extract a volume action from step text."""
    text_lower = text.lower()
    if "mute" in text_lower or "unmute" in text_lower:
        return "mute"
    if any(w in text_lower for w in ("up", "increase", "raise", "turn it up")):
        return "up"
    if any(w in text_lower for w in ("down", "decrease", "lower", "turn it down")):
        return "down"
    return None


def _match_skill(step_title: str, step_description: str) -> Optional[str]:
    """Match a step to a registered skill using word-boundary keywords."""
    text = f"{step_title} {step_description}".lower()
    best_skill = None
    best_score = 0

    for skill_name, keywords in _SKILL_KEYWORD_MAP.items():
        score = sum(
            1 for kw in keywords
            if re.search(rf"\b{re.escape(kw)}\b", text)
        )
        if score > best_score:
            best_score = score
            best_skill = skill_name

    return best_skill if best_score > 0 else None


def _extract_params(skill_name: str, step_title: str,
                    step_description: str) -> Dict[str, Any]:
    """Extract input parameters for a skill from step text."""
    text = f"{step_title} {step_description}"
    params: Dict[str, Any] = {}

    if skill_name == "system_status":
        return {}
    if skill_name == "date_time":
        if any(w in text.lower() for w in ("date", "today", "day")):
            return {"kind": "date"}
        return {"kind": "time"}
    if skill_name in ("memory_recall", "memory_list"):
        if skill_name == "memory_recall":
            query = step_description or step_title
            return {"query": query, "limit": 5}
        return {"limit": 10}
    if skill_name == "battery_status":
        return {}
    if skill_name == "wifi_status":
        return {}
    if skill_name == "app_open":
        target = _extract_target(text)
        if target:
            return {"target": target}
        return {}
    if skill_name == "app_close":
        target = _extract_target(text)
        if target:
            return {"target": target}
        return {}
    if skill_name == "volume_change":
        action = _extract_volume_action(text)
        if action:
            return {"action": action}
        return {}
    if skill_name == "folder_open":
        target = _extract_target(text)
        if target:
            return {"folder": target}
        return {}
    if skill_name == "website_open":
        target = _extract_target(text)
        if target:
            return {"target": target}
        return {}
    if skill_name == "screenshot":
        return {}
    if skill_name == "web_research":
        question = (step_description or step_title or "").strip()
        question = re.sub(
            r"^\s*use\s+(?:the\s+)?web_research(?:\s+skill)?\s+to\s+",
            "",
            question,
            flags=re.IGNORECASE,
        ).strip()
        if question:
            return {"question": question}
        return {}

    return {}


class MissionExecutor:
    """Executes mission steps one at a time under Core control.

    The executor owns execution, safety, approval, verification, and state
    transitions. Providers are used only for intent interpretation, never
    for direct tool execution.
    """

    def __init__(
        self,
        engine: Optional[MissionEngine] = None,
        safety: Optional[SafetyPolicy] = None,
        registry: Optional[SkillRegistry] = None,
        provider: Optional[Any] = None,
        adaptive_coordinator: Optional[AdaptiveCoordinator] = None,
        enable_adaptive: bool = True,
    ) -> None:
        self.engine = engine or MissionEngine()
        self.safety = safety or DEFAULT_SAFETY_POLICY
        self.registry = (
            registry if registry is not None else register_builtin_skills()
        )
        self.provider = provider
        self.adaptive = adaptive_coordinator or AdaptiveCoordinator()
        self.enable_adaptive = bool(enable_adaptive)
        self._last_outcome: Dict[str, StepOutcome] = {}

    # -- public execution API ---------------------------------------------

    def _prepare_step(self, mission_id: str, step: Dict[str, Any]):
        """Ensure a step has a skill and concrete parameters before approval.

        Parameters are resolved from the step text when they have not been
        persisted yet. The step and its parameters are written back so an
        approval later refers to the exact same action.
        """
        step_id = step["id"]
        skill_name = step.get("skill_name")

        if not skill_name:
            matched = _match_skill(
                step.get("title", ""), step.get("description", "")
            )
            if matched:
                self.engine.update_step_details(step_id, skill_name=matched)
                step = self.engine.get_step(step_id)
                skill_name = matched

        params_raw = step.get("input_params")
        if params_raw is None:
            if skill_name:
                params = _extract_params(
                    skill_name,
                    step.get("title", ""),
                    step.get("description", ""),
                )
                self.engine.update_step_details(step_id, input_params=params)
                step = self.engine.get_step(step_id)
                params_raw = step.get("input_params")

        if params_raw is None:
            params = {}
        elif isinstance(params_raw, str):
            try:
                params = json.loads(params_raw)
            except (json.JSONDecodeError, TypeError):
                return step, None, (
                    f"Invalid JSON in input_params for step {step_id}."
                )
        elif isinstance(params_raw, dict):
            params = params_raw
        else:
            return step, None, (
                f"Invalid input_params type for step {step_id}."
            )

        if not isinstance(params, dict):
            return step, None, (
                f"Input parameters for step {step_id} must be a JSON object."
            )

        return step, params, None

    def _declared_category(self, skill_name: Optional[str]) -> Optional[str]:
        if not skill_name:
            return None
        skill = self.registry.get(skill_name)
        return skill.permission_category if skill else None

    def _unassigned_skill_message(self, step: Dict[str, Any]) -> str:
        position = step.get("position", "?")
        title = step.get("title", "Untitled step")
        return (
            f"Step {position} ({title!r}) has no assigned registered skill. "
            "No built-in skill matches this step automatically; complete it "
            "manually, assign a supported skill, or re-plan the mission."
        )

    def _evaluate_step(
        self,
        mission_id: str,
        step: Dict[str, Any],
        params: Dict[str, Any],
    ):
        """Validate a step using its registry-declared permission category."""
        raw_skill = step.get("skill_name")
        skill_name = raw_skill.strip() if isinstance(raw_skill, str) else ""
        if not skill_name:
            return {
                "allowed": False,
                "approval_required": False,
                "category": "unassigned",
                "error_code": "no_skill_assigned",
                "reason": self._unassigned_skill_message(step),
            }, params
        if not self.registry.has(skill_name):
            return {
                "allowed": False,
                "approval_required": False,
                "category": "unknown",
                "error_code": "skill_not_registered",
                "reason": (
                    f"Skill {skill_name!r} is not registered in the active "
                    "skill registry."
                ),
            }, params

        declared = self._declared_category(skill_name)
        result = self.safety.validate_tool_execution(
            skill_name,
            user_approved=False,
            params=params,
            declared_category=declared,
        )

        if result.get("approval_required"):
            recorded_ok = (
                step.get("approval_status") == "approved"
                and step.get("approval_params_hash") == _params_hash(params)
            )
            safety_ok = self.safety.is_step_approval_valid(
                mission_id, step["id"], skill_name, params
            )
            if recorded_ok and safety_ok:
                return dict(
                    result,
                    allowed=True,
                    reason=(
                        "Approval is valid for this step and exact parameters."
                    ),
                ), params

            had_recorded_approval = step.get("approval_status") == "approved"
            # Expired, revoked, or bound to a different action/parameter set.
            self.safety.invalidate_step_approval(
                mission_id, step["id"], skill_name
            )
            self.engine.update_step_approval(step["id"], "pending")
            if had_recorded_approval:
                return dict(
                    result,
                    allowed=False,
                    reason=(
                        "Previous approval expired, was revoked, or cleared "
                        "after restart; re-approval is required."
                    ),
                ), params
            return dict(result, allowed=False), params

        return result, params

    def _enter_waiting_for_approval(
        self,
        mission_id: str,
        step: Dict[str, Any],
        reason: str,
    ) -> Dict[str, Any]:
        """Return a step/mission to the approval-required state."""
        self.engine.update_step_approval(step["id"], "pending")
        mission = self.engine.get(mission_id)
        if mission and mission["status"] in {
            "queued",
            "planned",
            "running",
        }:
            self.engine.set_mission_status(
                mission_id, "waiting_for_approval"
            )
        self.engine.record_event(
            mission_id,
            "approval_requested",
            step_id=step["id"],
            actor="safety",
            detail={
                "position": step["position"],
                "skill": step.get("skill_name"),
                "reason": reason,
            },
        )
        return {
            "status": "waiting_for_approval",
            "step_id": step["id"],
            "position": step["position"],
            "skill": step.get("skill_name"),
            "reason": reason,
            "message": (
                f"Step {step['position']} ({step.get('skill_name')}) "
                f"requires approval: {reason}"
            ),
        }

    def _failure_result(
        self,
        step: Dict[str, Any],
        reason: str,
        message: str,
        error: Optional[str] = None,
        skill: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {
            "status": "failed",
            "step_id": step["id"],
            "position": step["position"],
            "skill": skill if skill is not None else step.get("skill_name"),
            "reason": reason,
            "error": error,
            "message": message,
        }

    def _denied_result(
        self,
        step: Dict[str, Any],
        evaluation: Dict[str, Any],
    ) -> Dict[str, Any]:
        raw_skill = step.get("skill_name")
        skill_name = raw_skill.strip() if isinstance(raw_skill, str) else ""
        mission = self.engine.get(step.get("mission_id")) if step.get("mission_id") else None
        if not skill_name:
            message = self._unassigned_skill_message(step)
            if mission and mission["status"] not in {"completed", "cancelled"}:
                self.engine.fail_step(
                    step["id"], message,
                    verification_outcome="no_skill_assigned",
                )
            return self._failure_result(
                step,
                "no_skill_assigned",
                message,
                evaluation.get("reason", message),
                skill=None,
            )
        if not self.registry.has(skill_name):
            message = (
                f"Skill {skill_name!r} is not registered in the active "
                "skill registry."
            )
            if mission and mission["status"] not in {"completed", "cancelled"}:
                self.engine.fail_step(
                    step["id"], message,
                    verification_outcome="skill_not_registered",
                )
            return self._failure_result(
                step,
                "skill_not_registered",
                message,
                evaluation.get("reason", message),
                skill=skill_name,
            )
        message = f"Safety denied: {evaluation['reason']}"
        if mission and mission["status"] not in {"completed", "cancelled"}:
            self.engine.fail_step(
                step["id"], message, verification_outcome="safety_denied"
            )
        return self._failure_result(
            step,
            "safety_denied",
            message,
            evaluation["reason"],
            skill=skill_name,
        )

    def _block_downstream_steps(self, mission_id: str, failed_step: Dict[str, Any],
                                reason: str) -> List[int]:
        """Mark pending steps dependent on ``failed_step`` as blocked."""
        blocked_positions: List[int] = []
        dependents = self.engine.get_blocked_by_failure_steps(mission_id)
        for dep_step in dependents:
            dep_reason = reason or (
                f"Blocked because prerequisite step {failed_step['position']} "
                "did not succeed."
            )
            try:
                self.engine.block_step(dep_step["id"], reason=dep_reason)
                blocked_positions.append(dep_step["position"])
            except ValueError as exc:
                _logger.debug("Skipped blocking step %s: %s", dep_step["id"], exc)
        return blocked_positions

    def _finalize_when_no_ready_steps(self, mission_id: str,
                                      mission: Dict[str, Any]) -> Dict[str, Any]:
        """Compute honest mission outcome when no runnable steps remain."""
        running = self.engine.get_steps_by_status(mission_id, "running")
        if running:
            return {
                "status": "error",
                "message": (
                    "Mission has running steps and cannot be finalized."
                ),
            }

        # Block any pending steps whose dependencies have failed/blocked.
        blocked_by_dep = self.engine.get_blocked_by_failure_steps(mission_id)
        for dep_step in blocked_by_dep:
            try:
                self.engine.block_step(
                    dep_step["id"],
                    reason="Blocked by failed prerequisite step.",
                )
            except ValueError:
                pass

        refreshed = self.engine.get(mission_id) or mission
        steps = refreshed.get("steps", [])
        completed = [s for s in steps if s["status"] == "completed"]
        failed = [s for s in steps if s["status"] == "failed"]
        blocked = [s for s in steps if s["status"] == "blocked"]
        pending = [s for s in steps if s["status"] == "pending"]
        skipped = [s for s in steps if s["status"] == "skipped"]

        if pending:
            # Unresolvable remaining pending steps (should not happen after validation).
            for st in pending:
                try:
                    self.engine.block_step(
                        st["id"],
                        reason="Blocked: unmet step dependencies.",
                    )
                except ValueError as exc:
                    _logger.debug("Skipped blocking dependent/unmet step: %s", exc)
            refreshed = self.engine.get(mission_id) or refreshed
            blocked = [s for s in refreshed.get("steps", []) if s["status"] == "blocked"]

        if not failed and not blocked:
            unverified = [
                s for s in completed
                if s.get("verification_outcome") not in ("verified", None)
            ]
            outcome = "completed_unverified" if unverified else "completed"
            report = self.format_final_report(mission_id, override_status="completed", override_outcome=outcome)
            self.engine.finalize_mission(
                mission_id, status="completed", outcome=outcome, report=report
            )
            return {
                "status": "completed",
                "outcome": outcome,
                "message": f"Mission {refreshed['title']} completed.",
                "report": report,
            }

        if completed and (failed or blocked):
            report = self.format_final_report(
                mission_id,
                override_status="partial_success",
                override_outcome="partial_success",
            )
            self.engine.finalize_mission(
                mission_id,
                status="partial_success",
                outcome="partial_success",
                report=report,
                error=f"{len(failed)} failed, {len(blocked)} blocked.",
            )
            return {
                "status": "partial_success",
                "outcome": "partial_success",
                "message": (
                    f"Mission {refreshed['title']} partially completed "
                    f"({len(completed)} completed, {len(failed)} failed, "
                    f"{len(blocked)} blocked, {len(skipped)} skipped)."
                ),
                "report": report,
            }

        if failed:
            err = failed[0].get("error") or "One or more steps failed."
            report = self.format_final_report(
                mission_id, override_status="failed", override_outcome="failed"
            )
            self.engine.finalize_mission(
                mission_id, status="failed", outcome="failed",
                report=report, error=err,
            )
            return {
                "status": "failed",
                "outcome": "failed",
                "message": f"Mission {refreshed['title']} failed: {err}",
                "report": report,
            }

        report = self.format_final_report(
            mission_id, override_status="blocked", override_outcome="blocked"
        )
        self.engine.finalize_mission(
            mission_id, status="blocked", outcome="blocked",
            report=report, error="Mission steps are blocked.",
        )
        return {
            "status": "blocked",
            "outcome": "blocked",
            "message": f"Mission {refreshed['title']} is blocked.",
            "report": report,
        }

    def execute_next_step(self, mission_id: str) -> Dict[str, Any]:
        """Execute the next ready step for ``mission_id``.

        Returns a dict with the step result and mission status. When a step
        needs approval, the mission is returned to WAITING_FOR_APPROVAL and
        nothing is executed; this is not an execution failure.
        """
        mission = self.engine.get(mission_id)
        if not mission:
            return {"error": f"Mission {mission_id} not found."}

        status = mission["status"]
        if status in {"completed", "partial_success", "failed", "cancelled"}:
            return {
                "status": status,
                "message": f"Mission {mission_id} is already {status}.",
            }
        if status == "awaiting_clarification":
            return {
                "status": "awaiting_clarification",
                "message": (
                    f"Mission {mission_id} is awaiting clarification before "
                    f"planning can finish."
                ),
            }
        if status == "paused":
            return {
                "status": "paused",
                "message": (
                    f"Mission {mission_id} is paused; start it explicitly "
                    f"to resume."
                ),
            }
        if status == "blocked":
            return {
                "status": "blocked",
                "message": (
                    f"Mission {mission_id} is blocked: "
                    f"{mission.get('error') or 'resolve blocked steps before resuming.'}"
                ),
            }

        if status == "queued":
            self.engine.plan_complete(mission_id)
            mission = self.engine.get(mission_id)
            status = mission["status"]

        if status == "planned":
            step = self.engine.next_step(mission_id)
            if step is not None and not step.get("requires_approval"):
                prepared, params, error = self._prepare_step(mission_id, step)
                if error:
                    self.engine.fail_step(step["id"], error)
                    return self._failure_result(
                        step, "execution_error", error, error
                    )
                evaluation, params = self._evaluate_step(
                    mission_id, prepared, params
                )
                if evaluation["allowed"]:
                    # Safe ready step can proceed; mission still stays gated
                    # per-step whenever any later step requires approval.
                    self.engine.set_mission_status(mission_id, "running")
                    mission = self.engine.get(mission_id)
                    status = mission["status"]
                    return self._execute_step(mission_id, prepared)
                if evaluation.get("approval_required"):
                    return self._enter_waiting_for_approval(
                        mission_id, prepared, evaluation["reason"]
                    )
                return self._denied_result(prepared, evaluation)
            if mission["requires_approval"]:
                return self._wait_for_mission_approval(mission_id)
            self.engine.approve_mission(mission_id)
            mission = self.engine.get(mission_id)
            status = mission["status"]

        if status == "waiting_for_approval":
            step = self.engine.next_step(mission_id)
            if step is None:
                return {
                    "error": (
                        f"Mission {mission_id} is waiting for approval "
                        f"but has no ready pending steps."
                    )
                }
            prepared, params, error = self._prepare_step(mission_id, step)
            if error:
                self.engine.fail_step(step["id"], error)
                return self._failure_result(
                    step, "execution_error", error, error
                )
            evaluation, params = self._evaluate_step(
                mission_id, prepared, params
            )
            if not evaluation["allowed"]:
                if evaluation.get("approval_required"):
                    return self._enter_waiting_for_approval(
                        mission_id, prepared, evaluation["reason"]
                    )
                return self._denied_result(prepared, evaluation)
            if mission["requires_approval"]:
                self.engine.approve_mission(mission_id)
            else:
                self.engine.set_mission_status(mission_id, "running")
            mission = self.engine.get(mission_id)
            status = mission["status"]

        if status == "running":
            step = self.engine.next_step(mission_id)
            if step is None:
                return self._finalize_when_no_ready_steps(mission_id, mission)

            prepared, params, error = self._prepare_step(mission_id, step)
            if error:
                self.engine.fail_step(step["id"], error)
                return self._failure_result(
                    step, "execution_error", error, error
                )
            evaluation, params = self._evaluate_step(
                mission_id, prepared, params
            )
            if not evaluation["allowed"]:
                if evaluation.get("approval_required"):
                    return self._enter_waiting_for_approval(
                        mission_id, prepared, evaluation["reason"]
                    )
                return self._denied_result(prepared, evaluation)
        else:
            return {
                "error": (
                    f"Mission {mission_id} is not executable "
                    f"(status: {status})."
                )
            }

        return self._execute_step(mission_id, prepared)

    def _wait_for_mission_approval(self, mission_id: str) -> Dict[str, Any]:
        """Put a planned mission into the approval-required state."""
        mission = self.engine.get(mission_id)
        step = self.engine.next_step(mission_id) if mission else None
        if step is None:
            return {
                "status": "waiting_for_approval",
                "message": (
                    f"Mission {mission_id} requires approval but has no "
                    f"pending steps."
                ),
            }
        prepared, _params, error = self._prepare_step(mission_id, step)
        if error:
            return self._failure_result(
                step, "execution_error", error, error
            )
        return self._enter_waiting_for_approval(
            mission_id,
            prepared,
            "Mission requires approval before execution.",
        )

    def append_dynamic_step(
        self,
        mission_id: str,
        raw_step: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Validate and persist a dynamically proposed step into ``mission_steps``."""
        import uuid as _uuid
        from core.missions.mission_store import now as _store_now

        mission = self.engine.get(mission_id)
        if not mission:
            return {"error": f"Mission {mission_id} not found."}
        if mission["status"] in ("cancelled", "paused"):
            return {"error": f"Cannot add step to {mission['status']} mission."}
        if self.adaptive.remaining_dynamic_steps(mission_id) <= 0:
            return {"error": "Dynamic step budget exhausted."}

        validated, err = self.adaptive.validate_proposed_step(
            raw_step, self.registry, safety=self.safety, mission_id=mission_id
        )
        if validated is None:
            self.engine.record_event(
                mission_id, "dynamic_step_rejected", actor="core",
                detail={"reason": err},
            )
            return {"error": err}

        existing = mission.get("steps", [])
        next_pos = max((s["position"] for s in existing), default=0) + 1
        step_id = str(_uuid.uuid4())
        deps = validated.get("depends_on") or []
        valid_deps = [d for d in deps if isinstance(d, int) and 1 <= d < next_pos]
        ts = _store_now()

        with self.engine.store.connect() as db:
            db.execute(
                """
                INSERT INTO mission_steps
                (id, mission_id, position, title, description, status,
                 requires_approval, skill_name, input_params, depends_on,
                 is_optional, updated_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)
                """,
                (
                    step_id, mission_id, next_pos,
                    validated["title"], validated["description"],
                    int(bool(validated["requires_approval"])),
                    validated["skill_name"],
                    json.dumps(validated["input_params"]),
                    json.dumps(valid_deps) if valid_deps else None,
                    int(bool(validated["is_optional"])),
                    ts,
                ),
            )
            if validated["requires_approval"]:
                db.execute(
                    "UPDATE missions SET requires_approval = 1, updated_at = ? WHERE id = ?",
                    (ts, mission_id),
                )

        self.adaptive.record_dynamic_step(mission_id)
        self.engine.record_event(
            mission_id, "dynamic_step_added", step_id=step_id, actor="core",
            detail={
                "position": next_pos,
                "title": validated["title"],
                "skill_name": validated["skill_name"],
                "requires_approval": validated["requires_approval"],
            },
        )
        return {"status": "added", "step_id": step_id, "position": next_pos, "step": validated}

    def execute_mission(self, mission_id: str,
                        max_steps: Optional[int] = None) -> Dict[str, Any]:
        """Execute ready steps for ``mission_id`` with adaptive orchestration.

        Stops when all steps are complete, approval is required, the mission
        is paused/cancelled/blocked/failed, budget/loop limits are reached, an
        error occurs, or ``max_steps`` is reached.
        """
        stop_statuses = {
            "error",
            "waiting_for_approval",
            "awaiting_clarification",
            "completed",
            "partial_success",
            "blocked",
            "paused",
            "cancelled",
            "failed",
        }
        self.adaptive.start_tracking(mission_id)
        mission = self.engine.get(mission_id)
        total_steps = len(mission.get("steps", [])) if mission else 0
        safety_cap = max(
            20,
            (total_steps + self.adaptive.budget.max_dynamic_steps)
            * (MAX_STEP_RETRIES + 3)
            + 5,
        )

        steps_executed = 0
        iterations = 0
        while True:
            if max_steps is not None and steps_executed >= max_steps:
                return {
                    "status": "paused",
                    "message": f"Max steps ({max_steps}) reached.",
                    "steps_executed": steps_executed,
                }
            if iterations >= safety_cap:
                return {
                    "status": "error",
                    "message": (
                        f"Execution stopped: reached safety iteration limit "
                        f"({safety_cap}) without completing mission."
                    ),
                    "steps_executed": steps_executed,
                }

            # Adaptive check before picking the next step (never runs on
            # cancelled/paused missions; deduplicates redundant calls & checks
            # execution budgets / failure loops).
            if self.enable_adaptive:
                cur_mission = self.engine.get(mission_id)
                if cur_mission and cur_mission["status"] in ("running", "planned"):
                    ready = self.engine.get_ready_steps(mission_id)
                    last_out = self._last_outcome.get(mission_id)
                    decision = self.adaptive.decide_next(
                        cur_mission,
                        last_out,
                        ready,
                        self.registry,
                        safety=self.safety,
                        provider=self.provider,
                    )
                    if decision.action != "continue":
                        self.engine.record_event(
                            mission_id, "adaptive_decision", actor="core",
                            detail=decision.to_dict(),
                        )
                    if decision.action == "skip_redundant" and decision.target_step_id:
                        self.engine.skip_step(decision.target_step_id, reason=decision.reason)
                        self.engine.record_event(
                            mission_id, "step_result_reused",
                            step_id=decision.target_step_id, actor="core",
                            detail={"reason": decision.reason},
                        )
                        iterations += 1
                        continue
                    if decision.action == "add_step" and decision.proposed_step:
                        added = self.append_dynamic_step(mission_id, decision.proposed_step)
                        if "error" not in added:
                            iterations += 1
                            continue
                    if decision.action == "stop_blocked":
                        completed_cnt = len(
                            self.engine.get_steps_by_status(mission_id, "completed")
                        )
                        final_st = "partial_success" if completed_cnt else "blocked"
                        report = self.format_final_report(
                            mission_id,
                            override_status=final_st,
                            override_outcome=final_st,
                        )
                        self.engine.finalize_mission(
                            mission_id, status=final_st, outcome=final_st,
                            report=report, error=decision.reason,
                        )
                        self.engine.record_event(
                            mission_id,
                            "loop_detected" if "loop" in decision.reason.lower() or "repeated" in decision.reason.lower() else "adaptive_budget_exhausted",
                            actor="core",
                            detail={"reason": decision.reason},
                        )
                        return {
                            "status": final_st,
                            "outcome": final_st,
                            "reason": "adaptive_stopped",
                            "message": decision.reason,
                            "report": report,
                            "steps_executed": steps_executed,
                        }

            result = self.execute_next_step(mission_id)
            iterations += 1
            status = result.get("status")

            # A step-level result includes "step_id". When a single step
            # completes, only stop the mission loop once the mission itself
            # has reached a terminal state (otherwise keep executing remaining
            # ready steps / finalize partial outcomes).
            is_step_result = result.get("step_id") is not None
            if is_step_result and status == "completed":
                steps_executed += 1
                mission_state = result.get("mission_status")
                if mission_state in {
                    "completed", "partial_success", "failed", "blocked", "cancelled"
                }:
                    # Before finalizing a completed mission, give the adaptive
                    # coordinator one bounded chance to inspect the last actual
                    # result and append a validated follow-up step if needed.
                    if (
                        mission_state == "completed"
                        and self.enable_adaptive
                        and self.adaptive.enable_provider_decisions
                        and self.provider is not None
                        and self.adaptive.remaining_dynamic_steps(mission_id) > 0
                    ):
                        cur_m = self.engine.get(mission_id)
                        last_out = self._last_outcome.get(mission_id)
                        if cur_m and last_out is not None:
                            follow = self.adaptive.decide_next(
                                cur_m, last_out, [], self.registry,
                                safety=self.safety, provider=self.provider,
                            )
                            self.engine.record_event(
                                mission_id, "adaptive_decision", actor="core",
                                detail=follow.to_dict(),
                            )
                            if follow.action == "add_step" and follow.proposed_step:
                                self.engine.set_mission_status(mission_id, "running")
                                added = self.append_dynamic_step(mission_id, follow.proposed_step)
                                if "error" not in added:
                                    continue
                                self.engine.set_mission_status(mission_id, "completed")
                    report = self.format_final_report(mission_id)
                    outcome = (
                        self.engine.get(mission_id) or {}
                    ).get("outcome") or mission_state
                    self.engine.update_mission_report(
                        mission_id, report, outcome=outcome
                    )
                    return {
                        "status": mission_state,
                        "outcome": outcome,
                        "message": result.get("message", f"Mission {mission_state}."),
                        "report": report,
                        "steps_executed": steps_executed,
                    }
                continue

            if status in stop_statuses or (status is None and "error" in result):
                result["steps_executed"] = steps_executed
                return result

            steps_executed += 1

    def approve_step(self, mission_id: str, step_id: str,
                     params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Grant approval for a specific step's action and parameters.

        The step must already have a registered skill and concrete
        parameters. The approval is bound to ``(mission_id, step_id,
        skill_name, params_hash)`` and expires with the safety policy TTL.
        Changing the skill or parameters afterwards invalidates it.
        """
        step = self.engine.get_step(step_id)
        if not step:
            return {"error": f"Step {step_id} not found."}

        if step["mission_id"] != mission_id:
            return {"error": "Step does not belong to this mission."}

        skill_name = step.get("skill_name")
        if not skill_name:
            return {
                "error": (
                    "Step has no assigned skill. Set the skill before "
                    "requesting approval."
                )
            }

        params_raw = step.get("input_params")
        if params_raw is None:
            return {
                "error": (
                    "Step has no parameters. Set the skill parameters "
                    "before requesting approval."
                )
            }
        try:
            step_params = json.loads(params_raw)
        except (json.JSONDecodeError, TypeError):
            return {"error": "Step parameters are not valid JSON."}
        if step_params is None:
            step_params = {}
        if not isinstance(step_params, dict):
            return {"error": "Step parameters must be a JSON object."}

        if params is not None:
            if not isinstance(params, dict):
                return {"error": "Approval parameters must be a JSON object."}
            if params != step_params:
                # Persist the exact action being approved. This clears the
                # old step approval and moves a running mission back to
                # WAITING_FOR_APPROVAL.
                self.engine.update_step_details(
                    step_id, input_params=params
                )
                step_params = params
                self.safety.invalidate_step_approval(
                    mission_id, step_id, skill_name
                )

        if not self.registry.has(skill_name):
            return {
                "error": (
                    f"Skill {skill_name!r} is not registered and cannot "
                    f"be approved."
                )
            }
        if not self.registry.validate_input(skill_name, step_params):
            return {
                "error": (
                    f"Invalid parameters for skill {skill_name!r}; "
                    f"approval not granted."
                )
            }

        declared = self._declared_category(skill_name)
        safety_result = self.safety.validate_tool_execution(
            skill_name,
            user_approved=False,
            params=step_params,
            declared_category=declared,
        )

        if safety_result["allowed"]:
            return {"error": "Step does not require approval."}
        if not safety_result.get("approval_required"):
            return {
                "error": (
                    f"Step cannot be approved: {safety_result['reason']}"
                )
            }

        params_hash = _params_hash(step_params)
        self.safety.grant_step_approval(
            mission_id,
            step_id,
            skill_name,
            step_params,
            ttl_seconds=self.safety.approval_ttl_seconds,
        )
        self.engine.update_step_approval(
            step_id, "approved", params_hash=params_hash
        )

        # Transition the mission when this explicit approval starts it.
        mission = self.engine.get(mission_id)
        if mission["status"] == "queued":
            self.engine.plan_complete(mission_id)
            mission = self.engine.get(mission_id)
        if mission["status"] == "planned":
            if mission["requires_approval"]:
                self.engine.request_approval(mission_id)
            self.engine.approve_mission(mission_id)
        elif mission["status"] == "waiting_for_approval":
            # Explicit approval of this step is sufficient to start the
            # mission, even when the mission-level flag is false but this
            # particular step requires approval.
            self.engine.set_mission_status(mission_id, "running")
        # paused/failed/completed remain in their state; execution requires
        # an explicit transition and the approval above is still bound here.

        return {
            "status": "approved",
            "step_id": step_id,
            "mission_id": mission_id,
            "params_hash": params_hash,
            "message": (
                f"Approval granted for step {step['position']} ({skill_name})."
            ),
        }

    # -- internal execution ------------------------------------------------

    def _execute_step(self, mission_id: str,
                      step: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a single step with safety, verification, and retries."""
        prepared, params, error = self._prepare_step(mission_id, step)
        if error:
            self.engine.fail_step(step["id"], error)
            return self._failure_result(
                step, "execution_error", error, error
            )

        step_id = prepared["id"]
        raw_skill = prepared.get("skill_name")
        skill_name = raw_skill.strip() if isinstance(raw_skill, str) else ""
        position = prepared["position"]

        if not skill_name:
            message = self._unassigned_skill_message(prepared)
            self.engine.fail_step(
                step_id, message, verification_outcome="no_skill_assigned"
            )
            return self._failure_result(
                prepared,
                "no_skill_assigned",
                message,
                message,
                skill=None,
            )

        if not self.registry.has(skill_name):
            message = (
                f"Skill {skill_name!r} is not registered in the active "
                "skill registry."
            )
            self.engine.fail_step(
                step_id, message, verification_outcome="skill_not_registered"
            )
            return self._failure_result(
                prepared,
                "skill_not_registered",
                message,
                message,
                skill=skill_name,
            )

        evaluation, params = self._evaluate_step(
            mission_id, prepared, params
        )
        if not evaluation["allowed"]:
            if evaluation.get("approval_required"):
                return self._enter_waiting_for_approval(
                    mission_id, prepared, evaluation["reason"]
                )
            return self._denied_result(prepared, evaluation)

        # Final re-check immediately before the side effect: an approval can
        # expire or be revoked between evaluation and execution.
        if evaluation.get("approval_required"):
            if not self.safety.is_step_approval_valid(
                mission_id, step_id, skill_name, params
            ):
                return self._enter_waiting_for_approval(
                    mission_id, prepared, "Approval is no longer valid."
                )

        try:
            self.engine.start_step(step_id)
        except ValueError as exc:
            return self._failure_result(
                prepared,
                "lifecycle_error",
                str(exc),
                str(exc),
                skill=skill_name,
            )

        # Execute the skill.
        result = self._run_skill(skill_name, params)

        # Record structured outcome for result-aware adaptive decisions.
        data_dict = result.data if isinstance(result.data, dict) else {}
        outcome_record = StepOutcome(
            step_id=step_id,
            position=position,
            title=prepared.get("title", ""),
            skill_name=skill_name,
            params=dict(params),
            status=(
                "completed"
                if (result.success and result.verified)
                else ("verification_failed" if result.success else "failed")
            ),
            verification_outcome=(
                "verified"
                if (result.success and result.verified)
                else ("unverified" if result.success else (result.error_category or "failed"))
            ),
            error=result.error,
            error_category=result.error_category,
            output=result.output or "",
            data=result.data,
            metadata=dict(result.metadata or {}),
            confidence=data_dict.get("confidence") or (result.metadata or {}).get("confidence"),
            limitations=list(data_dict.get("limitations") or []),
        )
        self._last_outcome[mission_id] = outcome_record
        self.adaptive.record_outcome(mission_id, outcome_record)

        # Successful execution and successful verification are distinct:
        # a step is only completed when both are true.
        if result.success and result.verified:
            self.engine.complete_step(
                step_id, result.output, verification_outcome="verified"
            )
            mission = self.engine.get(mission_id)
            return {
                "status": "completed",
                "step_id": step_id,
                "position": position,
                "skill": skill_name,
                "output": result.output,
                "verification_outcome": "verified",
                "message": (
                    f"Step {position} ({skill_name}) completed: "
                    f"{result.output}"
                ),
                "mission_status": mission["status"] if mission else None,
            }

        if result.success and not result.verified:
            detail = result.verification_details or "verification did not pass"
            message = (
                f"Step {position} ({skill_name}) executed but verification "
                f"failed: {detail}"
            )
            is_optional = bool(prepared.get("is_optional"))
            self.engine.fail_step(
                step_id, message,
                verification_outcome="unverified",
                fail_mission=not is_optional,
            )
            # Preserve partial/unverified output (e.g. partial research with
            # real sources & citations) instead of silently discarding it.
            if result.output:
                try:
                    with self.engine.store.connect() as db:
                        db.execute(
                            "UPDATE mission_steps SET result = ? WHERE id = ?",
                            (str(result.output), step_id),
                        )
                except Exception as exc:
                    _logger.warning("Failed to persist step result for step_id=%s: %s", step_id, exc)
            self._block_downstream_steps(
                mission_id, prepared,
                f"Prerequisite step {position} failed verification.",
            )
            if is_optional:
                return {
                    "status": "optional_failed",
                    "step_id": step_id,
                    "position": position,
                    "skill": skill_name,
                    "reason": "verification_failed",
                    "output": result.output,
                    "error": detail,
                    "message": message,
                }
            return self._failure_result(
                prepared,
                "verification_failed",
                message,
                detail,
                skill=skill_name,
            )

        # Execution failure. Only safe, idempotent read-only actions are
        # retried on transient execution errors — never on invalid input,
        # unavailability, or destructive/external actions.
        err_category = result.error_category or ERROR_EXECUTION
        if err_category == ERROR_TIMEOUT:
            v_outcome = "timeout"
        elif err_category == ERROR_UNAVAILABLE:
            v_outcome = "unavailable"
        elif err_category == ERROR_INVALID_INPUT:
            v_outcome = "invalid_input"
        else:
            v_outcome = "failed"

        retry_count = prepared.get("retry_count", 0) or 0
        category = evaluation.get(
            "category"
        ) or self.safety.categorize(
            skill_name, self._declared_category(skill_name)
        )
        can_retry = (
            category == "read_only"
            and err_category not in (ERROR_INVALID_INPUT, ERROR_UNAVAILABLE)
            and retry_count < MAX_STEP_RETRIES
        )

        if can_retry:
            self.engine.increment_step_retry(step_id)
            return {
                "status": "retry",
                "step_id": step_id,
                "position": position,
                "skill": skill_name,
                "error": result.error,
                "error_category": err_category,
                "retry_count": retry_count + 1,
                "message": (
                    f"Step {position} ({skill_name}) failed, retrying "
                    f"({retry_count + 1}/{MAX_STEP_RETRIES}): {result.error}"
                ),
            }

        message = (
            f"Step {position} ({skill_name}) failed: "
            f"{result.error or 'unknown error'}"
        )
        is_optional = bool(prepared.get("is_optional"))
        self.engine.fail_step(
            step_id,
            result.error or "Execution failed.",
            verification_outcome=v_outcome,
            fail_mission=not is_optional,
        )
        self._block_downstream_steps(
            mission_id, prepared,
            f"Prerequisite step {position} failed.",
        )
        if is_optional:
            return {
                "status": "optional_failed",
                "step_id": step_id,
                "position": position,
                "skill": skill_name,
                "reason": v_outcome,
                "error_category": err_category,
                "error": result.error,
                "message": message,
            }
        # If prior steps already succeeded on a hard failure, mark outcome honestly.
        if not is_optional:
            completed_before = self.engine.get_steps_by_status(mission_id, "completed")
            outcome = "partial_success" if completed_before else "failed"
            report = self.format_final_report(
                mission_id, override_status="failed", override_outcome=outcome
            )
            self.engine.update_mission_report(mission_id, report, outcome=outcome)
        failure_payload = self._failure_result(
            prepared,
            v_outcome if v_outcome in ("timeout", "unavailable", "invalid_input") else "execution_failed",
            message,
            result.error,
            skill=skill_name,
        )
        failure_payload["error_category"] = err_category
        return failure_payload

    def _run_skill(self, skill_name: Optional[str],
                   params: Dict[str, Any]) -> SkillResult:
        """Run a skill through the registry, capturing exceptions."""
        if not skill_name or not self.registry.has(skill_name):
            return SkillResult(
                success=False,
                output="",
                error=f"Skill {skill_name!r} is not registered.",
                verified=False,
            )

        skill = self.registry.get(skill_name)
        set_ai_provider = getattr(skill, "set_ai_provider", None)
        prev_provider = None
        if callable(set_ai_provider) and self.provider is not None:
            engine = getattr(skill, "engine", None)
            prev_provider = getattr(engine, "ai_provider", None)
            set_ai_provider(self.provider)

        try:
            return self.registry.execute(
                skill_name, params, verify=True
            )
        except Exception as error:
            return SkillResult(
                success=False,
                output="",
                error=(
                    f"Skill execution error: "
                    f"{type(error).__name__}: {error}"
                ),
                verified=False,
            )
        finally:
            if callable(set_ai_provider) and self.provider is not None:
                set_ai_provider(prev_provider)

    def approve_step_by_position(
        self,
        mission_id: str,
        position: int,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Approve a mission step identified by its 1-based position."""
        mission = self.engine.get(mission_id)
        if not mission:
            return {"error": f"Mission {mission_id} not found."}
        for step in mission.get("steps", []):
            if step["position"] == position:
                return self.approve_step(mission_id, step["id"], params=params)
        return {
            "error": f"Step {position} not found in mission {mission_id}."
        }

    # -- inspection & honest reporting ------------------------------------

    def mission_summary(self, mission_id: str) -> Optional[Dict[str, Any]]:
        """Return a human-readable summary of a mission's execution state."""
        mission = self.engine.get(mission_id)
        if not mission:
            return None

        steps = mission.get("steps", [])
        completed = [s for s in steps if s["status"] == "completed"]
        failed = [s for s in steps if s["status"] == "failed"]
        pending = [s for s in steps if s["status"] == "pending"]
        running = [s for s in steps if s["status"] == "running"]
        skipped = [s for s in steps if s["status"] == "skipped"]
        blocked = [s for s in steps if s["status"] == "blocked"]

        return {
            "id": mission["id"],
            "title": mission["title"],
            "goal_text": mission.get("goal_text", ""),
            "status": mission["status"],
            "outcome": mission.get("outcome", ""),
            "requires_approval": bool(mission.get("requires_approval")),
            "error": mission.get("error", ""),
            "total_steps": len(steps),
            "completed": len(completed),
            "failed": len(failed),
            "pending": len(pending),
            "running": len(running),
            "skipped": len(skipped),
            "blocked": len(blocked),
            "final_report": mission.get("final_report", ""),
            "steps": [
                {
                    "position": s["position"],
                    "title": s["title"],
                    "status": s["status"],
                    "skill": s.get("skill_name"),
                    "depends_on": s.get("depends_on") or [],
                    "is_optional": bool(s.get("is_optional", False)),
                    "result": s.get("result", ""),
                    "error": s.get("error", ""),
                    "blocked_reason": s.get("blocked_reason", ""),
                    "retry_count": s.get("retry_count", 0),
                    "approval_status": s.get("approval_status", "pending"),
                    "verification_outcome": s.get("verification_outcome"),
                }
                for s in steps
            ],
        }

    def format_progress_report(self, mission_id: str) -> str:
        """Return an honest, human-readable progress report for a mission."""
        summary = self.mission_summary(mission_id)
        if not summary:
            return f"Mission {mission_id} not found."

        lines = [
            f"Mission: {summary['title']} (ID: {summary['id']})",
        ]
        if summary["goal_text"]:
            lines.append(f"Goal: {summary['goal_text']}")
        status_label = summary["status"]
        if summary["outcome"] and summary["outcome"] != status_label:
            status_label = f"{status_label} (outcome: {summary['outcome']})"
        lines.append(f"Status: {status_label}")
        lines.append(
            f"Progress: {summary['completed']}/{summary['total_steps']} completed"
            f" | {summary['failed']} failed"
            f" | {summary['blocked']} blocked"
            f" | {summary['skipped']} skipped"
            f" | {summary['pending']} pending"
        )

        if summary["steps"]:
            lines.append("Steps:")
            for s in summary["steps"]:
                tags = [s["status"]]
                if s["verification_outcome"]:
                    tags.append(f"verification={s['verification_outcome']}")
                if s["depends_on"]:
                    tags.append(f"depends_on={s['depends_on']}")
                if s["is_optional"]:
                    tags.append("optional")
                if s["retry_count"]:
                    tags.append(f"retries={s['retry_count']}")
                lines.append(
                    f"  {s['position']}. {s['title']} [{', '.join(tags)}]"
                )
                if s["result"]:
                    lines.append(f"     Result: {s['result'][:200]}")
                if s["error"]:
                    lines.append(f"     Error: {s['error'][:200]}")
                if s["blocked_reason"]:
                    lines.append(f"     Blocked reason: {s['blocked_reason'][:200]}")

        if summary["status"] == "waiting_for_approval":
            lines.append(
                "Action required: Review and explicitly approve the pending step to continue."
            )
        elif summary["status"] == "awaiting_clarification":
            lines.append(
                "Action required: Answer the clarifying questions so planning can finish."
            )
        elif summary["status"] == "paused":
            lines.append(
                "Action required: Resume this mission explicitly when ready."
            )
        elif summary["error"]:
            lines.append(f"Note: {summary['error']}")

        return "\n".join(lines)

    def format_final_report(
        self,
        mission_id: str,
        override_status: Optional[str] = None,
        override_outcome: Optional[str] = None,
    ) -> str:
        """Build an honest final execution report for a mission."""
        summary = self.mission_summary(mission_id)
        if not summary:
            return f"Mission {mission_id} not found."

        status = override_status or summary["status"]
        outcome = override_outcome or summary["outcome"] or status
        lines = [
            f"Final Report — {summary['title']} (ID: {summary['id']})",
        ]
        if summary["goal_text"]:
            lines.append(f"Goal: {summary['goal_text']}")
        lines.append(f"Outcome: {outcome} (status: {status})")

        verified_count = sum(
            1 for s in summary["steps"]
            if s["status"] == "completed" and s["verification_outcome"] == "verified"
        )
        unverified_count = sum(
            1 for s in summary["steps"]
            if s["status"] == "completed" and s["verification_outcome"] != "verified"
        )
        lines.append(
            f"Completed & verified: {verified_count} | "
            f"Completed (unverified): {unverified_count} | "
            f"Failed: {summary['failed']} | "
            f"Blocked: {summary['blocked']} | "
            f"Skipped: {summary['skipped']} | "
            f"Remaining pending: {summary['pending']}"
        )

        approval_pending = [
            s for s in summary["steps"]
            if s["status"] == "pending" and s["approval_status"] != "approved"
        ]
        if status == "waiting_for_approval" and approval_pending:
            lines.append(
                f"Awaiting approval for step(s): "
                f"{', '.join(str(s['position']) for s in approval_pending)}."
            )

        for s in summary["steps"]:
            v_label = s["verification_outcome"] or "none"
            lines.append(
                f"- Step {s['position']}: {s['title']} — "
                f"{s['status']} (verification: {v_label})"
            )
            if s["result"]:
                lines.append(f"  Result:\n{s['result']}")
            if s["error"]:
                lines.append(f"  Error: {s['error'][:300]}")
            if s["blocked_reason"]:
                lines.append(f"  Blocked: {s['blocked_reason'][:300]}")

        remaining = summary["pending"] + summary["blocked"] + summary["running"]
        if remaining:
            lines.append(f"Remaining work: {remaining} step(s) incomplete.")
        else:
            lines.append("Remaining work: none.")

        return "\n".join(lines)
