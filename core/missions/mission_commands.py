"""Voice commands for creating and managing AETHRON missions."""

import re

from core.missions.mission_engine import MissionEngine
from core.missions.mission_planner import plan_mission


engine = MissionEngine()


def _format_mission(mission):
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
        lines.append(
            f"{step['position']}. {step['title']}{approval}"
        )

    if mission["requires_approval"]:
        lines.extend([
            "",
            "Some steps require your approval before execution."
        ])

    lines.extend([
        "",
        "The plan is saved. No tasks have been executed yet."
    ])

    return "\n".join(lines)


def _format_mission_list():
    missions = engine.list(limit=10)

    if not missions:
        return "You don't have any saved missions yet."

    lines = ["Your recent missions:"]

    for mission in missions:
        lines.append(
            f"- {mission['title']} | {mission['status']} | ID: {mission['id']}"
        )

    return "\n".join(lines)


def handle_mission_command(text):
    if not isinstance(text, str):
        return None

    command = text.strip()
    lowered = command.lower()

    if lowered in {"list missions", "show missions", "my missions"}:
        return _format_mission_list()

    if lowered in {"mission status", "show mission status"}:
        return _format_mission_list()

    if lowered.startswith("mission status "):
        mission_id = command[len("mission status "):].strip()
        mission = engine.get(mission_id)

        if not mission:
            return "I couldn't find that mission."

        lines = [
            f"Mission: {mission['title']}",
            f"Status: {mission['status']}",
            f"ID: {mission['id']}",
            ""
        ]

        for step in mission["steps"]:
            lines.append(
                f"{step['position']}. {step['title']} — {step['status']}"
            )

        return "\n".join(lines)

    if lowered.startswith("start mission "):
        mission_id = command[len("start mission "):].strip()

        try:
            engine.start(mission_id)
            return (
                "Mission marked as running. "
                "Its steps have not been executed automatically."
            )
        except ValueError as error:
            return str(error)

    if lowered.startswith("pause mission "):
        mission_id = command[len("pause mission "):].strip()

        try:
            engine.pause(mission_id)
            return "Mission paused."
        except ValueError as error:
            return str(error)

    if lowered.startswith("cancel mission "):
        mission_id = command[len("cancel mission "):].strip()

        try:
            engine.cancel(mission_id)
            return "Mission cancelled."
        except ValueError as error:
            return str(error)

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

    try:
        mission = plan_mission(goal, engine=engine)
        return _format_mission(mission)

    except Exception as error:
        print(f"[Mission planning error: {error}]")
        return (
            "I couldn't create that mission. "
            "Check that the local AI engine is running and try again."
        )
