"""Convert natural-language instructions into structured AETHRON missions."""

import json
import re

from core.intelligence.brain import chat_with_model
from core.missions.mission_engine import MissionEngine

PLANNER_PROMPT = """
You are the mission planning engine for AETHRON.

Convert the user's goal into a practical, ordered plan.
Return ONLY valid JSON in this exact structure:
{
  "title": "Short mission title",
  "description": "What the mission aims to achieve",
  "steps": [
    {
      "title": "Short actionable step",
      "description": "What this step involves",
      "requires_approval": false
    }
  ]
}

Rules:
- Create 3 to 8 useful steps.
- Keep steps specific, sequential and realistic.
- Do not claim that research, communication or other actions
  have already happened.
- Do not create steps that execute arbitrary code or shell commands.
- Flag steps requiring external communication, financial transactions,
  purchases, job applications, account changes or destructive actions
  with requires_approval=true.
- Research and planning steps can normally use false.
- Never invent personal information about the user.
- Return JSON only. No Markdown or commentary.
"""

APPROVAL_KEYWORDS = (
    "purchase", "buy ", "payment", "pay ", "transfer money",
    "trade ", "sell shares", "place order", "submit application",
    "apply for", "send email", "send message", "delete ",
    "remove account", "change password", "publish "
)


def _requires_approval(step):
    text = (
        str(step.get("title", "")) + " " +
        str(step.get("description", ""))
    ).lower()
    return bool(step.get("requires_approval")) or any(
        keyword in text for keyword in APPROVAL_KEYWORDS
    )


def _parse_plan(raw):
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        raise ValueError("Planner did not return valid JSON.")

    data = json.loads(match.group(0))

    if not isinstance(data, dict):
        raise ValueError("Invalid mission plan.")

    title = data.get("title")
    description = data.get("description", "")
    steps = data.get("steps")

    if not isinstance(title, str) or not title.strip():
        raise ValueError("Mission title is missing.")

    if not isinstance(description, str):
        description = ""

    if not isinstance(steps, list) or not 3 <= len(steps) <= 8:
        raise ValueError("Planner must return between 3 and 8 steps.")

    clean_steps = []

    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("Invalid step in mission plan.")

        step_title = step.get("title")
        step_description = step.get("description", "")

        if not isinstance(step_title, str) or not step_title.strip():
            raise ValueError("A mission step has no title.")

        if not isinstance(step_description, str):
            step_description = ""

        clean_steps.append({
            "title": step_title.strip()[:200],
            "description": step_description.strip()[:1000],
            "requires_approval": _requires_approval(step)
        })

    return {
        "title": title.strip()[:200],
        "description": description.strip()[:2000],
        "steps": clean_steps
    }


def plan_mission(user_goal, engine=None):
    if not isinstance(user_goal, str) or not user_goal.strip():
        raise ValueError("Please describe what you want AETHRON to do.")

    goal = user_goal.strip()

    raw = chat_with_model(
        [
            {"role": "system", "content": PLANNER_PROMPT},
            {"role": "user", "content": goal}
        ],
        timeout=180
    )

    plan = _parse_plan(raw)

    mission_engine = engine or MissionEngine()

    approval_required = any(
        step["requires_approval"] for step in plan["steps"]
    )

    mission = mission_engine.create(
        title=plan["title"],
        description=plan["description"],
        steps=plan["steps"],
        requires_approval=approval_required
    )

    return mission
