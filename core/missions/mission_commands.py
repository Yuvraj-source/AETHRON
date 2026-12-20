"""Text/voice commands for creating and managing AETHRON missions.

Delegates execution, approvals, recovery, and reporting to the existing
:class:`MissionExecutor` and :func:`plan_mission_result` so there is a single
mission lifecycle implementation.
"""

from __future__ import annotations

import re
from typing import Optional

from core.intelligence.providers.base import AIProvider
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor
from core.missions.mission_planner import plan_mission, plan_mission_result


engine: Optional[MissionEngine] = None
executor: Optional[MissionExecutor] = None


def _get_default_executor() -> MissionExecutor:
    global engine, executor
    if engine is None:
        engine = MissionEngine()
    if executor is None:
        executor = MissionExecutor(engine=engine)
    return executor


def _format_mission(mission, warnings=None):
    lines = [
        "Mission created successfully.",
        f"Title: {mission['title']}",
        f"ID: {mission['id']}",
        f"Status: {mission['status']}",
        "",
        "Planned steps:"
    ]

    for step in mission["steps"]:
        approval = " [APPROVAL REQUIRED]" if step["requires_approval"] else ""
        deps = step.get("depends_on") or []
        dep_text = f" (depends on: {deps})" if deps else ""
        opt_text = " [optional]" if step.get("is_optional") else ""
        lines.append(
            f"{step['position']}. {step['title']}{dep_text}{opt_text}{approval}"
        )

    if warnings:
        lines.extend(["", "Planner validation notes:"])
        for warning in warnings[:5]:
            lines.append(f"- {warning}")

    if mission["requires_approval"]:
        lines.extend([
            "",
            "Some steps require your explicit approval before execution."
        ])

    lines.extend([
        "",
        "The plan is saved. No tasks have been executed yet."
    ])

    return "\n".join(lines)


def _format_mission_list(target_engine: MissionEngine, status: Optional[str] = None):
    missions = target_engine.list(status=status, limit=10)

    if not missions:
        if status:
            return f"You don't have any missions with status '{status}'."
        return "You don't have any saved missions yet."

    heading = f"Your {status} missions:" if status else "Your recent missions:"
    lines = [heading]

    for mission in missions:
        outcome = mission.get("outcome") or ""
        outcome_part = f" ({outcome})" if outcome and outcome != mission["status"] else ""
        lines.append(
            f"- {mission['title']} | {mission['status']}{outcome_part} | ID: {mission['id']}"
        )

    return "\n".join(lines)


def _resolve_mission_id(token: str, target_engine: MissionEngine) -> Optional[str]:
    token = (token or "").strip()
    if not token:
        return None
    if target_engine.get(token):
        return token
    # Allow short ID prefix match or title substring match.
    lower = token.lower()
    missions = target_engine.list(limit=50)
    prefix_matches = [m["id"] for m in missions if m["id"].lower().startswith(lower)]
    if len(prefix_matches) == 1:
        return prefix_matches[0]
    title_matches = [m["id"] for m in missions if lower in m["title"].lower()]
    if len(title_matches) == 1:
        return title_matches[0]
    return None


def handle_mission_command(
    text: str,
    target_executor: Optional[MissionExecutor] = None,
    provider: Optional[AIProvider] = None,
    source: str = "command",
):
    if not isinstance(text, str):
        return None

    active_executor = target_executor or _get_default_executor()
    active_engine = active_executor.engine

    command = text.strip()
    lowered = command.lower()

    if lowered in {
        "list missions", "show missions", "my missions",
        "mission status", "show mission status",
    }:
        return _format_mission_list(active_engine)

    if lowered in {"running missions", "active missions", "what missions are running", "what missions are running?"}:
        active = active_engine.get_active(limit=10)
        if not active:
            return "No missions are currently active."
        lines = ["Active missions:"]
        for m in active:
            lines.append(f"- {m['title']} | {m['status']} | ID: {m['id']}")
        return "\n".join(lines)

    if lowered in {"recover missions", "recover interrupted missions"}:
        recovered = active_engine.recover()
        if not recovered:
            return "No interrupted running missions needed recovery."
        return (
            f"Recovered {len(recovered)} interrupted mission(s) and paused them "
            "for safe review. Any previous step approvals were cleared."
        )

    if lowered.startswith("mission status "):
        mission_ref = command[len("mission status "):].strip()
        mission_id = _resolve_mission_id(mission_ref, active_engine)
        if not mission_id:
            return "I couldn't find that mission."
        return active_executor.format_progress_report(mission_id)

    if lowered.startswith("mission report "):
        mission_ref = command[len("mission report "):].strip()
        mission_id = _resolve_mission_id(mission_ref, active_engine)
        if not mission_id:
            return "I couldn't find that mission."
        return active_executor.format_final_report(mission_id)

    if lowered.startswith(("start mission ", "run mission ", "execute mission ")):
        prefix_len = len(command.split(" mission ")[0]) + len(" mission ")
        mission_ref = command[prefix_len:].strip()
        mission_id = _resolve_mission_id(mission_ref, active_engine)
        if not mission_id:
            return "I couldn't find that mission."
        result = active_executor.execute_mission(mission_id)
        report = active_executor.format_progress_report(mission_id)
        msg = result.get("message") or ""
        return f"{msg}\n\n{report}" if msg else report

    if lowered.startswith("resume mission "):
        mission_ref = command[len("resume mission "):].strip()
        mission_id = _resolve_mission_id(mission_ref, active_engine)
        if not mission_id:
            return "I couldn't find that mission."
        mission = active_engine.get(mission_id)
        if mission["status"] == "paused":
            try:
                active_engine.start(mission_id)
            except ValueError as error:
                return str(error)
        result = active_executor.execute_mission(mission_id)
        report = active_executor.format_progress_report(mission_id)
        msg = result.get("message") or ""
        return f"{msg}\n\n{report}" if msg else report

    if lowered.startswith("pause mission "):
        mission_ref = command[len("pause mission "):].strip()
        mission_id = _resolve_mission_id(mission_ref, active_engine)
        if not mission_id:
            return "I couldn't find that mission."
        try:
            active_engine.pause(mission_id)
            return "Mission paused."
        except ValueError as error:
            return str(error)

    if lowered.startswith("cancel mission "):
        mission_ref = command[len("cancel mission "):].strip()
        mission_id = _resolve_mission_id(mission_ref, active_engine)
        if not mission_id:
            return "I couldn't find that mission."
        try:
            active_engine.cancel(mission_id)
            return "Mission cancelled."
        except ValueError as error:
            return str(error)

    approve_match = re.fullmatch(
        r"approve\s+step\s+(\d+)\s+(?:for|of|in)\s+mission\s+(.+)",
        command,
        re.IGNORECASE,
    )
    if approve_match:
        position = int(approve_match.group(1))
        mission_id = _resolve_mission_id(approve_match.group(2), active_engine)
        if not mission_id:
            return "I couldn't find that mission."
        approval = active_executor.approve_step_by_position(mission_id, position)
        if "error" in approval:
            return approval["error"]
        return approval.get("message", f"Step {position} approved.")

    prefixes = ("plan mission ", "create mission ")
    goal = None

    for prefix in prefixes:
        if lowered.startswith(prefix):
            goal = command[len(prefix):].strip()
            break

    if goal is None:
        return None

    if not goal:
        return "Please tell me what mission you want me to plan."

    plan_result = plan_mission_result(
        goal,
        engine=active_engine,
        provider=provider,
        registry=active_executor.registry,
        safety=active_executor.safety,
        source=source,
    )
    if plan_result.needs_clarification:
        lines = ["Before I finalize that mission plan, could you clarify:"]
        for q in plan_result.clarifying_questions:
            lines.append(f"- {q}")
        return "\n".join(lines)
    if plan_result.error or plan_result.mission is None:
        return (
            "I couldn't create that mission. "
            f"{plan_result.error or 'Check that the AI engine is available and try again.'}"
        )
    return _format_mission(plan_result.mission, warnings=plan_result.warnings)
