"""Convert natural-language goals into structured, validated AETHRON missions.

Planning uses AETHRON's :class:`AIProvider` abstraction when a provider is
supplied (falling back to ``brain.chat_with_model`` only for backward
compatibility when ``provider=None``). All model output is treated as
untrusted: skill names, parameters, dependencies, and permission flags are
validated against :class:`SkillRegistry` and :class:`SafetyPolicy` before
anything is persisted.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from core.intelligence.providers.base import (
    AIMessage,
    AIProvider,
    AIProviderCapability,
    ProviderError,
    ProviderUnavailableError,
)
from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy
from core.intelligence.skills.builtin import register_builtin_skills
from core.intelligence.skills.registry import SkillRegistry
from core.missions.mission_engine import MissionEngine
from core.missions.mission_store import validate_dependencies

PLANNER_PROMPT = """
You are the mission planning engine for AETHRON.

Convert the user's goal into a practical, ordered, dependency-aware plan.
Return ONLY valid JSON in this exact structure:
{
  "needs_clarification": false,
  "clarifying_questions": [],
  "title": "Short mission title",
  "description": "What the mission aims to achieve",
  "steps": [
    {
      "title": "Short actionable step",
      "description": "What this step involves",
      "skill_name": null,
      "input_params": null,
      "depends_on": [],
      "is_optional": false,
      "requires_approval": false
    }
  ]
}

Rules:
- If the user's goal is too vague or missing essential details to plan safely
  and usefully, set "needs_clarification": true and provide 1 to 3 concise
  questions in "clarifying_questions" (and leave "steps": []).
- Otherwise create 1 to 8 useful, specific, realistic steps.
- Only assign "skill_name" from the AVAILABLE SKILLS list provided below.
  If no registered skill fits a step, use null — note that steps with null
  skill_name cannot be auto-executed by AETHRON and must be completed manually.
  Do NOT pretend AETHRON has web-search, email, or external portal skills if
  they are not listed in AVAILABLE SKILLS.
- When assigning "skill_name", "input_params" must match that skill's schema.
- Use "depends_on" as 1-based step position integers (e.g. [1] means step
  depends on step 1). Never create self-dependencies or cycles.
- For web research goals, create a focused "web_research" step with a clean
  "question" parameter. Do NOT add "memory_recall" steps to analyze,
  summarize, or cite results from a "web_research" step — AETHRON already
  preserves and reports retrieved research evidence and citations automatically.
- Do not claim that research, communication, or other actions have already
  happened.
- Do not create steps that execute arbitrary code or shell commands.
- Flag steps requiring external communication, financial transactions,
  purchases, job applications, account changes, or destructive/side-effect
  actions with "requires_approval": true.
- Never invent personal information about the user.
- Return JSON only. No Markdown or commentary.
""".strip()

APPROVAL_KEYWORDS = (
    "purchase", "buy ", "payment", "pay ", "transfer money",
    "trade ", "sell shares", "place order", "submit application",
    "apply for", "send email", "send message", "delete ",
    "remove account", "change password", "publish ",
)

MAX_PLAN_STEPS = 10


@dataclass
class PlanResult:
    """Structured outcome of attempting to plan a mission from a goal."""

    mission: Optional[Dict[str, Any]] = None
    needs_clarification: bool = False
    clarifying_questions: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    error: Optional[str] = None
    provider_used: str = ""
    draft_mission: Optional[Dict[str, Any]] = None
    unexecutable_steps: List[int] = field(default_factory=list)


def _build_skills_summary(registry: SkillRegistry) -> str:
    capabilities = registry.list_capabilities(available_only=True)
    if not capabilities:
        return "AVAILABLE SKILLS: (none registered)"
    lines = ["AVAILABLE SKILLS:"]
    for info in capabilities:
        schema = json.dumps(info["input_schema"], sort_keys=True)
        req = ", ".join(info["required_params"]) or "none"
        lines.append(
            f"- {info['name']} [{info['permission_category']}]: "
            f"{info['description']} | required={req} | schema={schema}"
        )
    return "\n".join(lines)


def _strip_code_fences(raw: str) -> str:
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return text


def _extract_json_object(raw: str) -> Dict[str, Any]:
    cleaned = _strip_code_fences(raw)
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except (json.JSONDecodeError, TypeError):
        pass

    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not match:
        raise ValueError("Planner did not return valid JSON.")
    try:
        data = json.loads(match.group(0))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"Planner returned malformed JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Invalid mission plan: root value must be a JSON object.")
    return data


def _requires_approval(
    step: Dict[str, Any],
    skill_name: Optional[str],
    registry: SkillRegistry,
    safety: SafetyPolicy,
) -> bool:
    if bool(step.get("requires_approval")):
        return True

    text = (
        str(step.get("title", "")) + " " + str(step.get("description", ""))
    ).lower()
    if any(keyword in text for keyword in APPROVAL_KEYWORDS):
        return True

    if skill_name:
        skill = registry.get(skill_name)
        declared = skill.permission_category if skill else None
        category = safety.categorize(skill_name, declared_category=declared)
        if category in (
            "destructive",
            "external_communication",
            "requires_approval",
        ):
            return True

    return False


def _parse_and_validate_plan(
    raw: str,
    registry: Optional[SkillRegistry] = None,
    safety: Optional[SafetyPolicy] = None,
    allow_single_step: bool = True,
) -> Dict[str, Any]:
    """Parse and strictly validate untrusted planner JSON output."""
    effective_registry = registry if registry is not None else register_builtin_skills()
    effective_safety = safety if safety is not None else DEFAULT_SAFETY_POLICY

    data = _extract_json_object(raw)
    warnings: List[str] = []

    if data.get("needs_clarification"):
        raw_questions = data.get("clarifying_questions") or []
        if not isinstance(raw_questions, list):
            raw_questions = [str(raw_questions)]
        questions = [
            str(q).strip()[:400]
            for q in raw_questions
            if isinstance(q, str) and q.strip()
        ][:3]
        if not questions:
            questions = [
                "Could you clarify the exact goal, target, and any constraints?"
            ]
        return {
            "needs_clarification": True,
            "clarifying_questions": questions,
            "title": str(data.get("title") or "Pending goal").strip()[:200],
            "description": str(data.get("description") or "").strip()[:2000],
            "steps": [],
            "warnings": warnings,
        }

    title = data.get("title")
    description = data.get("description", "")
    steps = data.get("steps")

    if not isinstance(title, str) or not title.strip():
        raise ValueError("Mission title is missing.")

    if not isinstance(description, str):
        description = ""

    min_steps = 1 if allow_single_step else 3
    if not isinstance(steps, list) or not min_steps <= len(steps) <= MAX_PLAN_STEPS:
        raise ValueError(
            f"Planner must return between {min_steps} and {MAX_PLAN_STEPS} steps."
        )

    clean_steps: List[Dict[str, Any]] = []
    for idx, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f"Invalid step at position {idx} in mission plan.")

        step_title = step.get("title")
        step_description = step.get("description", "")

        if not isinstance(step_title, str) or not step_title.strip():
            raise ValueError(f"Mission step {idx} has no title.")

        if not isinstance(step_description, str):
            step_description = ""

        # Validate skill_name against registry (never trust unknown/unavailable skills).
        raw_skill = step.get("skill_name")
        skill_name: Optional[str] = None
        if raw_skill is not None and str(raw_skill).strip():
            candidate = str(raw_skill).strip()
            if not effective_registry.has(candidate):
                warnings.append(
                    f"Step {idx} referenced unregistered skill {candidate!r}; cleared "
                    "(cannot be auto-executed)."
                )
            elif not effective_registry.is_available(candidate):
                warnings.append(
                    f"Step {idx} referenced unavailable skill {candidate!r}; cleared "
                    "(cannot be auto-executed)."
                )
            else:
                skill_name = candidate
        else:
            warnings.append(
                f"Step {idx} ({step_title.strip()!r}) has no assigned registered "
                "skill and cannot be auto-executed."
            )

        # Validate input_params strictly against the registered skill schema.
        raw_params = step.get("input_params")
        input_params: Optional[Dict[str, Any]] = None
        if skill_name is not None:
            if raw_params is None:
                ok, normalized, _ = effective_registry.validate_params(skill_name, {})
                if ok:
                    input_params = normalized
            elif isinstance(raw_params, dict):
                ok, normalized, val_err = effective_registry.validate_params(
                    skill_name, raw_params
                )
                if ok:
                    input_params = normalized
                else:
                    warnings.append(
                        f"Step {idx} provided invalid parameters for skill "
                        f"{skill_name!r} ({val_err}); cleared."
                    )
            else:
                warnings.append(
                    f"Step {idx} input_params was not an object; cleared."
                )

        raw_deps = step.get("depends_on")
        deps = raw_deps if raw_deps is not None else []

        clean_steps.append({
            "title": step_title.strip()[:200],
            "description": step_description.strip()[:1000],
            "skill_name": skill_name,
            "input_params": input_params,
            "depends_on": deps,
            "is_optional": bool(step.get("is_optional", False)),
            "requires_approval": _requires_approval(
                step, skill_name, effective_registry, effective_safety
            ),
        })

    # Validate dependency references and reject cycles.
    normalized_deps = validate_dependencies(clean_steps)
    for idx, deps in enumerate(normalized_deps):
        clean_steps[idx]["depends_on"] = deps

    # Flag redundant memory_recall steps that try to re-read web_research output.
    from core.missions.adaptive import is_redundant_research_memory_step

    has_research = any(s.get("skill_name") == "web_research" for s in clean_steps)
    if has_research:
        for idx, s in enumerate(clean_steps, start=1):
            if is_redundant_research_memory_step(s):
                warnings.append(
                    f"Step {idx} ({s['title']!r}) uses memory_recall to analyze "
                    "or cite research output; executor will skip redundant work "
                    "and preserve web_research results directly."
                )

    return {
        "needs_clarification": False,
        "clarifying_questions": [],
        "title": title.strip()[:200],
        "description": description.strip()[:2000],
        "steps": clean_steps,
        "warnings": warnings,
    }


def _parse_plan(raw: str) -> Dict[str, Any]:
    """Backward-compatible helper for parsing simple mission plan JSON."""
    return _parse_and_validate_plan(raw, allow_single_step=False)


def _generate_plan_text(
    goal: str,
    provider: Optional[AIProvider],
    registry: SkillRegistry,
    context: Optional[Sequence[str]] = None,
) -> tuple[str, str]:
    """Request raw plan JSON from the active provider (or legacy brain fallback)."""
    system_parts = [PLANNER_PROMPT, "", _build_skills_summary(registry)]
    if context:
        ctx_lines = [str(c).strip() for c in list(context)[-6:] if str(c).strip()]
        if ctx_lines:
            system_parts.extend([
                "",
                "RECENT CONVERSATION CONTEXT:",
                *[f"- {line}" for line in ctx_lines],
            ])
    system_prompt = "\n".join(system_parts)

    if provider is not None:
        if AIProviderCapability.CHAT not in provider.capabilities:
            raise ValueError(
                f"Provider {provider.name!r} does not support chat-based planning."
            )
        if not provider.is_available():
            raise ProviderUnavailableError(
                f"Provider {provider.name!r} is currently unavailable."
            )
        messages = [
            AIMessage(role="system", content=system_prompt),
            AIMessage(role="user", content=goal),
        ]
        response = provider.chat(messages)
        return (response.content or "").strip(), provider.name

    # Backward-compatible fallback when no provider is injected.
    from core.intelligence.brain import chat_with_model

    raw = chat_with_model(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": goal},
        ],
        timeout=180,
    )
    return (raw or "").strip(), "ollama_legacy"


def plan_mission_result(
    user_goal: str,
    engine: Optional[MissionEngine] = None,
    provider: Optional[AIProvider] = None,
    registry: Optional[SkillRegistry] = None,
    safety: Optional[SafetyPolicy] = None,
    context: Optional[Sequence[str]] = None,
    source: str = "manual",
    require_executable_skills: bool = False,
) -> PlanResult:
    """Plan a mission from ``user_goal`` and return a structured :class:`PlanResult`.

    Persists either a ``queued`` mission (when ready) or an
    ``awaiting_clarification`` draft mission (when ``engine`` is provided and
    the planner reports missing information).
    """
    if not isinstance(user_goal, str) or not user_goal.strip():
        return PlanResult(
            needs_clarification=True,
            clarifying_questions=[
                "Please describe the goal you want AETHRON to plan."
            ],
            error="Empty goal.",
        )

    goal = user_goal.strip()
    effective_registry = registry if registry is not None else register_builtin_skills()
    effective_safety = safety if safety is not None else DEFAULT_SAFETY_POLICY
    mission_engine = engine or MissionEngine()

    try:
        raw, provider_used = _generate_plan_text(
            goal, provider=provider, registry=effective_registry, context=context
        )
    except (ProviderUnavailableError, ProviderError, ValueError) as exc:
        return PlanResult(error=str(exc), provider_used=provider.name if provider else "ollama_legacy")
    except Exception as exc:
        return PlanResult(
            error=f"Planning failed: {type(exc).__name__}: {exc}",
            provider_used=provider.name if provider else "ollama_legacy",
        )

    try:
        plan = _parse_and_validate_plan(
            raw,
            registry=effective_registry,
            safety=effective_safety,
            allow_single_step=True,
        )
    except ValueError as exc:
        return PlanResult(error=str(exc), provider_used=provider_used)

    if plan["needs_clarification"]:
        clarification_state = {
            "original_goal": goal,
            "questions": plan["clarifying_questions"],
        }
        draft = mission_engine.create(
            title=plan["title"] or f"Draft: {goal[:60]}",
            description=plan["description"] or goal,
            steps=[],
            requires_approval=False,
            goal_text=goal,
            source=source,
            clarification_state=clarification_state,
            status="awaiting_clarification",
        )
        return PlanResult(
            needs_clarification=True,
            clarifying_questions=plan["clarifying_questions"],
            warnings=plan["warnings"],
            provider_used=provider_used,
            draft_mission=draft,
        )

    unexecutable_steps = [
        idx for idx, step in enumerate(plan["steps"], start=1)
        if not step.get("skill_name")
    ]
    if require_executable_skills and unexecutable_steps:
        return PlanResult(
            warnings=plan["warnings"],
            unexecutable_steps=unexecutable_steps,
            error=(
                "Plan rejected before execution: step(s) "
                f"{', '.join(str(i) for i in unexecutable_steps)} have no valid "
                "registered skill."
            ),
            provider_used=provider_used,
        )

    approval_required = any(
        step["requires_approval"] for step in plan["steps"]
    )
    mission = mission_engine.create(
        title=plan["title"],
        description=plan["description"],
        steps=plan["steps"],
        requires_approval=approval_required,
        goal_text=goal,
        source=source,
    )
    if plan["warnings"]:
        mission_engine.record_event(
            mission["id"],
            "planner_validation_warnings",
            actor="core",
            detail={
                "warnings": plan["warnings"],
                "unexecutable_steps": unexecutable_steps,
                "provider": provider_used,
            },
        )
    else:
        mission_engine.record_event(
            mission["id"],
            "planner_completed",
            actor="core",
            detail={"provider": provider_used, "step_count": len(plan["steps"])},
        )

    return PlanResult(
        mission=mission,
        warnings=plan["warnings"],
        provider_used=provider_used,
        unexecutable_steps=unexecutable_steps,
    )


def plan_mission(
    user_goal: str,
    engine: Optional[MissionEngine] = None,
    provider: Optional[AIProvider] = None,
    registry: Optional[SkillRegistry] = None,
    safety: Optional[SafetyPolicy] = None,
    context: Optional[Sequence[str]] = None,
    source: str = "manual",
    require_executable_skills: bool = False,
) -> Dict[str, Any]:
    """Backward-compatible wrapper returning the created mission dictionary.

    Raises ``ValueError`` if planning fails or requires clarification.
    """
    result = plan_mission_result(
        user_goal,
        engine=engine,
        provider=provider,
        registry=registry,
        safety=safety,
        context=context,
        source=source,
        require_executable_skills=require_executable_skills,
    )
    if result.needs_clarification:
        raise ValueError(
            "Goal requires clarification: " + " ".join(result.clarifying_questions)
        )
    if result.error or result.mission is None:
        raise ValueError(result.error or "Could not plan mission.")
    return result.mission
