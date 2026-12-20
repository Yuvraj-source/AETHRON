"""Clarification and ambiguity handling for AETHRON Core.

Determines when a request lacks sufficient information to act on safely,
generates concise clarification questions, and preserves existing safety and
approval requirements for destructive or external actions.

Clarification is requested only when:
- A reference cannot be resolved with sufficient confidence.
- A destructive or external action targets something ambiguous.
- Multiple materially different interpretations exist.

Clarification is NOT requested for:
- Obvious conversational references ("it" with one clear candidate).
- Casual conversation or general questions.
- Read-only operations with clear targets.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from core.intelligence.references import ReferenceResolution
from core.intelligence.intent import (
    IntentClassification,
    TOOL_SKILL_REQUEST,
    TASK_MISSION_REQUEST,
    RESEARCH_REQUEST,
    ADVICE_DECISION_SUPPORT,
)


# Actions that are destructive or externally visible.
_DESTRUCTIVE_OR_EXTERNAL = {
    "app_close", "app_force_close", "memory_delete", "memory_update",
    "mission_cancel", "mission_fail", "screenshot", "volume_change",
    "send_email", "send_message", "publish", "purchase", "payment",
    "transfer_money",
}


@dataclass
class ClarificationResult:
    """Outcome of ambiguity evaluation."""
    needs_clarification: bool
    question: Optional[str]
    """The clarification question to ask the user, if any."""
    reason: str
    """Why clarification is (or is not) needed."""
    safe_to_proceed: bool
    """True when the request can proceed without clarification."""
    blocked_by_safety: bool
    """True when a destructive/external action is blocked pending approval."""
    suggested_action: Optional[str] = None
    """Action that would proceed once clarified/approved."""
    candidates: List[str] = field(default_factory=list)
    """Candidate interpretations or targets."""


class ClarificationHandler:
    """Evaluates whether a request needs clarification and generates questions."""

    def __init__(self, safety: Optional[Any] = None) -> None:
        self.safety = safety

    # -- public API ----------------------------------------------------------

    def evaluate(
        self,
        intent: IntentClassification,
        reference: Optional[ReferenceResolution] = None,
        action: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
        recent_context: Optional[Sequence[str]] = None,
        safety: Optional[Any] = None,
    ) -> ClarificationResult:
        """Decide whether clarification is needed before acting.

        Parameters
        ----------
        intent : IntentClassification
            Classified intent of the user message.
        reference : ReferenceResolution, optional
            Reference resolution result, if references were present.
        action : str, optional
            Tool/skill action being considered.
        params : dict, optional
            Parameters for the action.
        recent_context : sequence of str, optional
            Recent conversation messages for disambiguation.
        safety : SafetyPolicy, optional
            Safety policy override. Uses ``self.safety`` when not provided.
        """
        effective_safety = safety if safety is not None else self.safety
        # 1. Reference ambiguity.
        if reference is not None:
            if reference.clarification:
                return ClarificationResult(
                    needs_clarification=True,
                    question=reference.clarification,
                    reason="Unresolved reference in user request.",
                    safe_to_proceed=False,
                    blocked_by_safety=False,
                    candidates=[c.text for c in reference.candidates],
                )
            if reference.resolved and reference.confidence >= 0.7:
                # Clear reference: no clarification needed.
                pass

        # 2. Intent requires clarification.
        if intent.requires_clarification:
            return ClarificationResult(
                needs_clarification=True,
                question=self._clarification_for_intent(intent, recent_context),
                reason=f"Intent '{intent.intent}' lacks sufficient detail.",
                safe_to_proceed=False,
                blocked_by_safety=False,
            )

        # 3. Destructive or external action without approval.
        if action:
            safety_blocked = self._check_safety_block(action, params, effective_safety)
            if safety_blocked:
                return ClarificationResult(
                    needs_clarification=False,
                    question=None,
                    reason=f"Action '{action}' requires explicit user approval.",
                    safe_to_proceed=False,
                    blocked_by_safety=True,
                    suggested_action=action,
                )

        # 4. Action with ambiguous target (no clear referent).
        if action and intent.is_action:
            # Only require clarification for ambiguous targets on
            # destructive/external actions. Read-only actions can proceed
            # and ask the model to disambiguate.
            if action in _DESTRUCTIVE_OR_EXTERNAL:
                if not self._has_clear_target(action, params, reference, recent_context):
                    return ClarificationResult(
                        needs_clarification=True,
                        question=self._action_target_question(action, params, reference),
                        reason=f"Action '{action}' target is ambiguous.",
                        safe_to_proceed=False,
                        blocked_by_safety=False,
                        suggested_action=action,
                        candidates=[c.text for c in (reference.candidates if reference else [])],
                    )

        # 5. No clarification needed.
        return ClarificationResult(
            needs_clarification=False,
            question=None,
            reason="Request is clear enough to proceed.",
            safe_to_proceed=True,
            blocked_by_safety=False,
            suggested_action=action,
        )

    # -- helpers -------------------------------------------------------------

    def _check_safety_block(
        self, action: str, params: Optional[Dict[str, Any]],
        effective_safety: Optional[Any] = None,
    ) -> bool:
        """Return True when a destructive/external action lacks approval."""
        safety = effective_safety or self.safety
        if not safety:
            # No safety policy available: be conservative.
            return action in _DESTRUCTIVE_OR_EXTERNAL
        try:
            result = safety.validate_tool_execution(
                action, user_approved=False, params=params or {},
            )
            return not result.get("allowed", False)
        except Exception:
            return True

    def _has_clear_target(
        self,
        action: str,
        params: Optional[Dict[str, Any]],
        reference: Optional[ReferenceResolution],
        recent_context: Optional[Sequence[str]],
    ) -> bool:
        """Return True when the action target is unambiguous."""
        if params:
            # Check common target keys.
            for key in ("target", "folder", "recipient", "email", "message"):
                if key in params and params[key]:
                    return True
        if reference and reference.resolved and reference.confidence >= 0.7:
            return True
        if recent_context:
            # A single clear recent topic may serve as target.
            topics = [m for m in recent_context if m and len(m.split()) <= 6]
            if len(topics) == 1:
                return True
        return False

    def _clarification_for_intent(
        self,
        intent: IntentClassification,
        recent_context: Optional[Sequence[str]],
    ) -> str:
        if intent.intent == TOOL_SKILL_REQUEST:
            return (
                "I'm not sure what you'd like me to do. "
                "Could you specify the action and its target?"
            )
        if intent.intent == TASK_MISSION_REQUEST:
            return (
                "I'd be happy to help plan that. "
                "Could you describe the goal and any specific steps?"
            )
        if intent.intent == RESEARCH_REQUEST:
            return (
                "What would you like me to look into? "
                "Please share the topic or question."
            )
        if intent.intent == ADVICE_DECISION_SUPPORT:
            return (
                "What are you deciding between? "
                "Tell me the options and I can help you compare them."
            )
        return "Could you clarify what you'd like me to do?"

    def _action_target_question(
        self,
        action: str,
        params: Optional[Dict[str, Any]],
        reference: Optional[ReferenceResolution],
    ) -> str:
        if reference and reference.candidates:
            options = ", ".join(reference.candidates[:5])
            return (
                f"I'm not sure which {action} target you mean: {options}. "
                "Could you specify?"
            )
        return f"Could you specify what you'd like me to {action}?"


def needs_clarification(
    intent: IntentClassification,
    reference: Optional[ReferenceResolution] = None,
    safety: Optional[Any] = None,
    action: Optional[str] = None,
    params: Optional[Dict[str, Any]] = None,
) -> ClarificationResult:
    """Convenience function: evaluate whether clarification is needed."""
    handler = ClarificationHandler(safety=safety)
    return handler.evaluate(
        intent=intent, reference=reference, action=action, params=params,
    )
