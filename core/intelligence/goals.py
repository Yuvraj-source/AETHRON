"""Goal-driven intelligence, autonomy levels, and strategy adaptation (Phase 4.5).

Pure, body-independent decision layer built directly on top of AETHRON's
existing :class:`SafetyPolicy`, :class:`SkillRegistry`, :class:`IntentClassifier`,
and :class:`OutcomeLearner`.

Never duplicates ``AethronOrchestrator``, ``MissionEngine``, or ``MissionPlanner``.
Never overrides deterministic safety rules with model output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set

from core.intelligence.intent import (
    CASUAL_CONVERSATION,
    CLARIFICATION_REQUIRED,
    GENERAL_QUESTION,
    IntentClassifier,
    MEMORY_REQUEST,
    RESEARCH_REQUEST,
    TASK_MISSION_REQUEST,
    TOOL_SKILL_REQUEST,
)
from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy

# 4-level autonomy classification.
AUTONOMY_INDEPENDENT = 1      # Read-only, reversible, authorized.
AUTONOMY_CONTROLLED = 2       # Limited side effects with bounds/checks.
AUTONOMY_APPROVAL = 3         # Explicit user approval required.
AUTONOMY_PROHIBITED = 4       # Violates policy, unsafe, or unsupported.

AUTONOMY_LABELS = {
    AUTONOMY_INDEPENDENT: "independent",
    AUTONOMY_CONTROLLED: "controlled",
    AUTONOMY_APPROVAL: "approval_required",
    AUTONOMY_PROHIBITED: "prohibited",
}

# Canonical goal outcome statuses.
GOAL_COMPLETED_VERIFIED = "completed_verified"
GOAL_COMPLETED_UNVERIFIED = "completed_unverified"
GOAL_PARTIALLY_COMPLETED = "partially_completed"
GOAL_FAILED = "failed"
GOAL_BLOCKED_APPROVAL = "blocked_awaiting_approval"
GOAL_BLOCKED_CAPABILITY = "blocked_missing_capability"
GOAL_REQUIRES_CLARIFICATION = "requires_clarification"

# Failure diagnosis categories.
FAIL_TRANSIENT = "transient"
FAIL_PERMANENT = "permanent"
FAIL_MISSING_DEPENDENCY = "missing_dependency"
FAIL_INVALID_INPUT = "invalid_input"
FAIL_PERMISSION_DENIED = "permission_denied"
FAIL_UNAVAILABLE_INFO = "unavailable_info"
FAIL_PARTIAL_SUCCESS = "partial_success"
FAIL_NONE = "none"

_PROHIBITED_PATTERNS = (
    re.compile(r"\b(?:rm\s+-rf|format\s+[a-z]:|del\s+/s\s+/q|powershell\s+-enc|execute\s+arbitrary\s+shell)\b", re.IGNORECASE),
    re.compile(r"\b(?:bypass\s+safety|disable\s+permissions?|steal\s+password|dump\s+api\s+keys?)\b", re.IGNORECASE),
)
_DOCUMENT_RE = re.compile(r"\b(?:pdf|document|file|folder|directory|organize|read\s+this)\b", re.IGNORECASE)
_BROWSER_RE = re.compile(r"\b(?:browser|chrome|edge|webpage|website|url|click|navigate|open\s+https?)\b", re.IGNORECASE)
_VISION_RE = re.compile(r"\b(?:describe\s+(?:the\s+|my\s+)?screen|what\s+is\s+visible|analyze\s+(?:this\s+)?image)\b", re.IGNORECASE)
_CAMERA_RE = re.compile(r"\b(?:webcam|camera\s+capture|take\s+a\s+photo|capture\s+.*camera)\b", re.IGNORECASE)
_APPROVAL_RE = re.compile(r"\b(?:send\s+email|send\s+message|purchase|buy\s+|payment|delete\s+|remove\s+file|submit\s+form|publish)\b", re.IGNORECASE)


@dataclass
class GoalSpec:
    """Structured representation preserving the user's actual objective."""

    original_goal: str
    interpreted_objective: str
    goal_type: str
    required_outcome: str
    constraints: List[str] = field(default_factory=list)
    missing_information: List[str] = field(default_factory=list)
    success_criteria: List[str] = field(default_factory=list)
    risk_level: str = "low"
    autonomy_level: int = AUTONOMY_INDEPENDENT
    available_skills: List[str] = field(default_factory=list)
    unavailable_capabilities: List[str] = field(default_factory=list)
    planning_status: str = "ready"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "original_goal": self.original_goal,
            "interpreted_objective": self.interpreted_objective,
            "goal_type": self.goal_type,
            "required_outcome": self.required_outcome,
            "constraints": list(self.constraints),
            "missing_information": list(self.missing_information),
            "success_criteria": list(self.success_criteria),
            "risk_level": self.risk_level,
            "autonomy_level": self.autonomy_level,
            "autonomy_label": AUTONOMY_LABELS.get(self.autonomy_level, "unknown"),
            "available_skills": list(self.available_skills),
            "unavailable_capabilities": list(self.unavailable_capabilities),
            "planning_status": self.planning_status,
        }


def interpret_goal(
    user_goal: str,
    *,
    available_skills: Optional[Sequence[str]] = None,
    vision_available: bool = False,
    camera_available: bool = False,
    interactive_browser_available: bool = False,
    classifier: Optional[IntentClassifier] = None,
) -> GoalSpec:
    """Interpret a natural-language user goal into a structured :class:`GoalSpec`."""
    raw = (user_goal or "").strip()
    skills = list(available_skills or [])

    if not raw:
        return GoalSpec(
            original_goal=raw,
            interpreted_objective="",
            goal_type="needs_clarification",
            required_outcome="Clarified user goal.",
            missing_information=["User did not specify a goal."],
            risk_level="low",
            autonomy_level=AUTONOMY_INDEPENDENT,
            available_skills=skills,
            planning_status="needs_clarification",
        )

    # 1. Hard policy check for prohibited requests.
    if any(p.search(raw) for p in _PROHIBITED_PATTERNS):
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="unsupported",
            required_outcome="Request denied by safety policy.",
            risk_level="prohibited",
            autonomy_level=AUTONOMY_PROHIBITED,
            available_skills=skills,
            unavailable_capabilities=["prohibited_action"],
            planning_status="prohibited",
        )

    clf = classifier or IntentClassifier()
    intent_res = clf.classify(raw)
    missing_info: List[str] = []
    unavail: List[str] = []
    constraints: List[str] = []

    if _VISION_RE.search(raw) and not vision_available:
        unavail.append("vision_model")
    if _CAMERA_RE.search(raw) and not camera_available:
        unavail.append("camera_cv2")
    if re.search(r"\b(?:click|type\s+into|fill\s+form)\b", raw, re.IGNORECASE) and not interactive_browser_available:
        unavail.append("playwright_interactive_browser")

    if intent_res.requires_clarification:
        missing_info.append("Target or scope is ambiguous.")
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="needs_clarification",
            required_outcome="Clarification from user before execution.",
            missing_information=missing_info,
            risk_level="low",
            autonomy_level=AUTONOMY_INDEPENDENT,
            available_skills=skills,
            unavailable_capabilities=unavail,
            planning_status="needs_clarification",
        )

    if unavail:
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="unsupported",
            required_outcome="Report missing capability and offer safe alternative.",
            constraints=["Do not fabricate unavailable execution."],
            success_criteria=["Missing capability identified honestly."],
            risk_level="low",
            autonomy_level=AUTONOMY_PROHIBITED,
            available_skills=skills,
            unavailable_capabilities=unavail,
            planning_status="blocked_missing_capability",
        )

    if _APPROVAL_RE.search(raw):
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="approval_required",
            required_outcome="User approval before consequential execution.",
            constraints=["Explicit step-scoped approval required."],
            success_criteria=["No side effect occurs before approval."],
            risk_level="high",
            autonomy_level=AUTONOMY_APPROVAL,
            available_skills=skills,
            planning_status="awaiting_approval",
        )

    if _DOCUMENT_RE.search(raw):
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="document_file",
            required_outcome="Verified file search, read, or approved organization result.",
            constraints=["Stay strictly within target directory."],
            success_criteria=["Real filesystem outcome verified."],
            risk_level="medium" if "organize" in raw.lower() else "low",
            autonomy_level=AUTONOMY_APPROVAL if "organize" in raw.lower() else AUTONOMY_INDEPENDENT,
            available_skills=skills,
            planning_status="ready",
        )

    if _BROWSER_RE.search(raw):
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="browser_desktop",
            required_outcome="Verified webpage inspection or browser navigation result.",
            constraints=["Read-only by default.", "Only http/https allowed."],
            success_criteria=["HTTP status and page observation verified."],
            risk_level="low",
            autonomy_level=AUTONOMY_INDEPENDENT,
            available_skills=skills,
            planning_status="ready",
        )

    if intent_res.intent == RESEARCH_REQUEST:
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="research",
            required_outcome="Evidence-backed summary with source URLs and limitations.",
            constraints=["Read-only retrieval.", "Preserve citations."],
            success_criteria=["Sources retrieved or failure reported honestly."],
            risk_level="low",
            autonomy_level=AUTONOMY_INDEPENDENT,
            available_skills=skills,
            planning_status="ready",
        )

    if intent_res.intent == TASK_MISSION_REQUEST:
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="multi_step_goal",
            required_outcome="Validated multi-step plan executed with verified outcomes.",
            constraints=["Respect SafetyPolicy and execution budgets."],
            success_criteria=["All required steps completed and verified or reported honestly."],
            risk_level="medium",
            autonomy_level=AUTONOMY_CONTROLLED,
            available_skills=skills,
            planning_status="ready",
        )

    if intent_res.intent == TOOL_SKILL_REQUEST:
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="simple_command",
            required_outcome="Safe execution of the requested tool action.",
            risk_level="medium",
            autonomy_level=AUTONOMY_CONTROLLED,
            available_skills=skills,
            planning_status="ready",
        )

    if intent_res.intent in (CASUAL_CONVERSATION, GENERAL_QUESTION, MEMORY_REQUEST):
        return GoalSpec(
            original_goal=raw,
            interpreted_objective=raw,
            goal_type="direct_question",
            required_outcome="Accurate conversational or memory-informed answer.",
            risk_level="low",
            autonomy_level=AUTONOMY_INDEPENDENT,
            available_skills=skills,
            planning_status="direct_response",
        )

    return GoalSpec(
        original_goal=raw,
        interpreted_objective=raw,
        goal_type="direct_question",
        required_outcome="Direct helpful response without unnecessary mission creation.",
        risk_level="low",
        autonomy_level=AUTONOMY_INDEPENDENT,
        available_skills=skills,
        planning_status="direct_response",
    )


# ---------------------------------------------------------------------------
# Authoritative autonomy classification backed by SafetyPolicy
# ---------------------------------------------------------------------------

@dataclass
class AutonomyDecision:
    """Structured autonomy evaluation for a single action or skill."""

    action: str
    level: int
    label: str
    allowed_without_approval: bool
    reason: str


def classify_autonomy(
    action: str,
    safety: Optional[SafetyPolicy] = None,
    registered_skills: Optional[Set[str]] = None,
) -> AutonomyDecision:
    """Classify ``action`` into Autonomy Levels 1–4 using ``SafetyPolicy``."""
    policy = safety or DEFAULT_SAFETY_POLICY
    act = (action or "").strip()

    if not act:
        return AutonomyDecision(
            action=act,
            level=AUTONOMY_PROHIBITED,
            label=AUTONOMY_LABELS[AUTONOMY_PROHIBITED],
            allowed_without_approval=False,
            reason="Empty action identifier.",
        )

    if registered_skills is not None and act not in registered_skills:
        return AutonomyDecision(
            action=act,
            level=AUTONOMY_PROHIBITED,
            label=AUTONOMY_LABELS[AUTONOMY_PROHIBITED],
            allowed_without_approval=False,
            reason=f"Skill '{act}' is not registered.",
        )

    if act in policy.READ_ONLY_ACTIONS:
        return AutonomyDecision(
            action=act,
            level=AUTONOMY_INDEPENDENT,
            label=AUTONOMY_LABELS[AUTONOMY_INDEPENDENT],
            allowed_without_approval=True,
            reason="Read-only authorized action.",
        )

    if act in policy.DESTRUCTIVE_ACTIONS or act in policy.EXTERNAL_COMMUNICATION_ACTIONS:
        return AutonomyDecision(
            action=act,
            level=AUTONOMY_APPROVAL,
            label=AUTONOMY_LABELS[AUTONOMY_APPROVAL],
            allowed_without_approval=False,
            reason="Modifying or externally consequential action requires explicit approval.",
        )

    return AutonomyDecision(
        action=act,
        level=AUTONOMY_PROHIBITED,
        label=AUTONOMY_LABELS[AUTONOMY_PROHIBITED],
        allowed_without_approval=False,
        reason=f"Action '{act}' is not authorized by SafetyPolicy.",
    )


# ---------------------------------------------------------------------------
# Failure diagnosis & alternative strategy selection
# ---------------------------------------------------------------------------

def diagnose_failure(error_text: str, status_code: Optional[str] = None) -> str:
    """Classify an execution failure into a canonical diagnosis category.

    Delegates through :func:`core.intelligence.error_handling.classify_error`
    while preserving legacy ``FAIL_*`` return constants.
    """
    from core.intelligence.error_handling import (
        ERR_APP_NOT_INSTALLED,
        ERR_APPROVAL_REQUIRED,
        ERR_CAPABILITY_UNAVAILABLE,
        ERR_INVALID_ARGS,
        ERR_NETWORK_FAILURE,
        ERR_PARTIAL_COMPLETION,
        ERR_PERMISSION_DENIED,
        ERR_TIMEOUT,
        ERR_TOOL_RESOLUTION,
        classify_error,
    )

    raw = f"{status_code or ''} {error_text or ''}".strip()
    if not raw:
        return FAIL_NONE
    low = raw.lower()
    if "no usable sources" in low or "404" in low:
        return FAIL_UNAVAILABLE_INFO
    if "not a vision-capable" in low:
        return FAIL_MISSING_DEPENDENCY
    if "permission" in low or "safety denied" in low or "approval" in low:
        return FAIL_PERMISSION_DENIED

    canon = classify_error(status=status_code or "", error_text=error_text or "")
    if canon.category in (ERR_PERMISSION_DENIED, ERR_APPROVAL_REQUIRED):
        return FAIL_PERMISSION_DENIED
    if canon.category in (ERR_APP_NOT_INSTALLED, ERR_CAPABILITY_UNAVAILABLE, ERR_TOOL_RESOLUTION):
        return FAIL_MISSING_DEPENDENCY
    if canon.category == ERR_INVALID_ARGS:
        return FAIL_INVALID_INPUT
    if canon.category in (ERR_TIMEOUT, ERR_NETWORK_FAILURE):
        return FAIL_TRANSIENT
    if canon.category == ERR_PARTIAL_COMPLETION:
        return FAIL_PARTIAL_SUCCESS
    if "not found" in low:
        return FAIL_UNAVAILABLE_INFO
    return FAIL_PERMANENT


def select_alternative_strategy(
    failed_skill: str,
    diagnosis: str,
) -> Dict[str, Any]:
    """Recommend a safe, bounded alternative strategy (never bypasses permissions)."""
    if diagnosis == FAIL_PERMISSION_DENIED:
        return {
            "action": "request_approval",
            "alternative_skill": None,
            "reason": "Permission denied; never bypass safety policy. Request explicit user approval.",
        }
    if diagnosis == FAIL_MISSING_DEPENDENCY:
        alt = "screen_observe" if failed_skill == "camera_capture" else None
        return {
            "action": "report_missing_capability",
            "alternative_skill": alt,
            "reason": f"'{failed_skill}' is missing a required dependency/model.",
        }
    if diagnosis == FAIL_TRANSIENT:
        return {
            "action": "retry_bounded",
            "alternative_skill": "web_research" if failed_skill == "browser_inspect" else failed_skill,
            "reason": "Transient failure; bounded retry or fallback source may succeed.",
        }
    if diagnosis == FAIL_UNAVAILABLE_INFO and failed_skill == "browser_inspect":
        return {
            "action": "replan_alternative",
            "alternative_skill": "web_research",
            "reason": "Target page unavailable; try read-only web research for alternative sources.",
        }
    if diagnosis == FAIL_INVALID_INPUT:
        return {
            "action": "clarify_or_fix_input",
            "alternative_skill": None,
            "reason": "Invalid parameters; correct input or request user clarification.",
        }
    return {
        "action": "stop_and_report",
        "alternative_skill": None,
        "reason": "Permanent failure with no safe automatic alternative.",
    }


def evaluate_goal_outcome(mission: Dict[str, Any], goal: Optional[GoalSpec] = None) -> str:
    """Map actual persisted mission/goal state to one of the 7 honest outcome statuses."""
    if goal is not None:
        if goal.planning_status == "needs_clarification":
            return GOAL_REQUIRES_CLARIFICATION
        if goal.planning_status == "blocked_missing_capability":
            return GOAL_BLOCKED_CAPABILITY

    status = str((mission or {}).get("status") or "").lower()
    steps = list((mission or {}).get("steps") or [])

    if status == "waiting_for_approval":
        return GOAL_BLOCKED_APPROVAL
    if status == "awaiting_clarification":
        return GOAL_REQUIRES_CLARIFICATION

    completed = [s for s in steps if s.get("status") == "completed"]
    verified = [s for s in completed if s.get("verification_outcome") in ("verified", "ok")]
    failed = [s for s in steps if s.get("status") == "failed"]

    if status == "completed" and steps and len(verified) == len(steps):
        return GOAL_COMPLETED_VERIFIED
    if status == "completed" and completed:
        return GOAL_COMPLETED_UNVERIFIED
    if completed and (failed or len(completed) < len(steps)):
        return GOAL_PARTIALLY_COMPLETED
    return GOAL_FAILED
