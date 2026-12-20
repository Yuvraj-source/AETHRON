"""Mission execution engine for AETHRON Core.

Executes mission steps one at a time with safety gating, approval tracking,
result verification, bounded retries, and error recovery. The Core controls
all execution; AI providers only interpret intent and suggest plans.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy, _params_hash
from core.intelligence.skills.base import SkillResult
from core.intelligence.skills.builtin import register_builtin_skills
from core.intelligence.skills.registry import SkillRegistry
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
    ) -> None:
        self.engine = engine or MissionEngine()
        self.safety = safety or DEFAULT_SAFETY_POLICY
        self.registry = (
            registry if registry is not None else register_builtin_skills()
        )
        self.provider = provider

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

    def _evaluate_step(
        self,
        mission_id: str,
        step: Dict[str, Any],
        params: Dict[str, Any],
    ):
        """Validate a step using its registry-declared permission category."""
        skill_name = step.get("skill_name")
        if not skill_name or not self.registry.has(skill_name):
            return {
                "allowed": False,
                "approval_required": False,
                "category": "unknown",
                "reason": f"Skill {skill_name!r} is not registered.",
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

            # Expired, revoked, or bound to a different action/parameter set.
            self.safety.invalidate_step_approval(
                mission_id, step["id"], skill_name
            )
            self.engine.update_step_approval(step["id"], "pending")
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
        skill_name = step.get("skill_name")
        mission = self.engine.get(step.get("mission_id")) if step.get("mission_id") else None
        if not skill_name or not self.registry.has(skill_name):
            message = f"Skill {skill_name!r} is not registered."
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

    def execute_next_step(self, mission_id: str) -> Dict[str, Any]:
        """Execute the next pending step for ``mission_id``.

        Returns a dict with the step result and mission status. When a step
        needs approval, the mission is returned to WAITING_FOR_APPROVAL and
        nothing is executed; this is not an execution failure.
        """
        mission = self.engine.get(mission_id)
        if not mission:
            return {"error": f"Mission {mission_id} not found."}

        status = mission["status"]
        if status in {"completed", "failed", "cancelled"}:
            return {
                "status": status,
                "message": f"Mission {mission_id} is already {status}.",
            }
        if status == "paused":
            return {
                "status": "paused",
                "message": (
                    f"Mission {mission_id} is paused; start it explicitly "
                    f"to resume."
                ),
            }

        if status == "queued":
            self.engine.plan_complete(mission_id)
            mission = self.engine.get(mission_id)
            status = mission["status"]

        if status == "planned":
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
                        f"but has no pending steps."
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
                running = self.engine.get_steps_by_status(mission_id, "running")
                failed = self.engine.get_steps_by_status(mission_id, "failed")
                if running or failed:
                    return {
                        "status": "error",
                        "message": (
                            "Mission has running or failed steps and cannot "
                            "be marked completed."
                        ),
                    }
                self.engine.complete_mission(mission_id)
                return {
                    "status": "completed",
                    "message": f"Mission {mission['title']} completed.",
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

    def execute_mission(self, mission_id: str,
                        max_steps: Optional[int] = None) -> Dict[str, Any]:
        """Execute all pending steps for ``mission_id``.

        Stops when all steps are complete, approval is required, the mission
        is paused/cancelled/blocked/failed, an error occurs, or ``max_steps``
        is reached.
        """
        stop_statuses = {
            "error",
            "waiting_for_approval",
            "completed",
            "partial_success",
            "blocked",
            "paused",
            "cancelled",
            "failed",
        }
        mission = self.engine.get(mission_id)
        total_steps = len(mission.get("steps", [])) if mission else 0
        safety_cap = max(20, total_steps * (MAX_STEP_RETRIES + 3) + 5)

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

            result = self.execute_next_step(mission_id)
            iterations += 1
            status = result.get("status")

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
        skill_name = prepared.get("skill_name")
        position = prepared["position"]

        if not skill_name or not self.registry.has(skill_name):
            message = (
                f"Skill {skill_name!r} is not registered and cannot be "
                f"executed."
            )
            self.engine.fail_step(step_id, message)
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
            self.engine.fail_step(
                step_id, message, verification_outcome="unverified"
            )
            return self._failure_result(
                prepared,
                "verification_failed",
                message,
                detail,
                skill=skill_name,
            )

        # Execution failure. Only safe, idempotent read-only actions are
        # retried, and only up to the bounded limit.
        retry_count = prepared.get("retry_count", 0) or 0
        category = evaluation.get(
            "category"
        ) or self.safety.categorize(
            skill_name, self._declared_category(skill_name)
        )
        can_retry = (
            category == "read_only"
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
        self.engine.fail_step(
            step_id,
            result.error or "Execution failed.",
            verification_outcome="failed",
        )
        return self._failure_result(
            prepared,
            "execution_failed",
            message,
            result.error,
            skill=skill_name,
        )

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

    # -- inspection -------------------------------------------------------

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
            "status": mission["status"],
            "requires_approval": bool(mission.get("requires_approval")),
            "error": mission.get("error", ""),
            "total_steps": len(steps),
            "completed": len(completed),
            "failed": len(failed),
            "pending": len(pending),
            "running": len(running),
            "skipped": len(skipped),
            "blocked": len(blocked),
            "steps": [
                {
                    "position": s["position"],
                    "title": s["title"],
                    "status": s["status"],
                    "skill": s.get("skill_name"),
                    "result": s.get("result", ""),
                    "error": s.get("error", ""),
                    "retry_count": s.get("retry_count", 0),
                    "approval_status": s.get("approval_status", "pending"),
                    "verification_outcome": s.get("verification_outcome"),
                }
                for s in steps
            ],
        }
