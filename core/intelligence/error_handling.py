"""Canonical Error Classification & Diagnosis Framework for AETHRON (Phase 10.3).

Unifies ad-hoc status strings and exception text from Windows execution,
browser adapters, filesystem tools, verification, and cognitive loops into
consistent, actionable failure categories.

Design rules:
- Pure and dependency-free so any module can import it without cycles.
- Never treats raw exception text as sufficient root-cause diagnosis.
- Never marks unsafe or destructive failures as ``retry_safe=True``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional

# Canonical Phase 10.3 failure categories.
ERR_GOAL_INTERPRETATION = "goal_interpretation_failure"
ERR_MISSING_INFO = "missing_information"
ERR_CAPABILITY_UNAVAILABLE = "capability_unavailable"
ERR_APP_NOT_INSTALLED = "app_not_installed"
ERR_TOOL_RESOLUTION = "tool_resolution_failure"
ERR_PERMISSION_DENIED = "permission_denied"
ERR_APPROVAL_REQUIRED = "approval_required"
ERR_INVALID_ARGS = "invalid_arguments"
ERR_EXECUTION_FAILURE = "execution_failure"
ERR_TIMEOUT = "timeout"
ERR_PROVIDER_UNAVAILABLE = "provider_unavailable"
ERR_NETWORK_FAILURE = "network_failure"
ERR_VERIFICATION_FAILURE = "verification_failure"
ERR_PARTIAL_COMPLETION = "partial_completion"
ERR_RECOVERY_EXHAUSTED = "recovery_exhausted"
ERR_INTERNAL_DEFECT = "internal_defect"
ERR_UNKNOWN = "unknown_failure"

ALL_ERROR_CATEGORIES = frozenset({
    ERR_GOAL_INTERPRETATION,
    ERR_MISSING_INFO,
    ERR_CAPABILITY_UNAVAILABLE,
    ERR_APP_NOT_INSTALLED,
    ERR_TOOL_RESOLUTION,
    ERR_PERMISSION_DENIED,
    ERR_APPROVAL_REQUIRED,
    ERR_INVALID_ARGS,
    ERR_EXECUTION_FAILURE,
    ERR_TIMEOUT,
    ERR_PROVIDER_UNAVAILABLE,
    ERR_NETWORK_FAILURE,
    ERR_VERIFICATION_FAILURE,
    ERR_PARTIAL_COMPLETION,
    ERR_RECOVERY_EXHAUSTED,
    ERR_INTERNAL_DEFECT,
    ERR_UNKNOWN,
})


@dataclass
class ErrorDiagnosis:
    """Structured diagnosis for a single failure event."""

    category: str
    message: str
    retry_safe: bool = False
    user_action_needed: bool = False
    suggested_action: str = ""
    source_status: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def classify_error(
    status: str = "",
    error_text: str = "",
    exc: Optional[BaseException] = None,
) -> ErrorDiagnosis:
    """Classify a tool/execution failure into a canonical :class:`ErrorDiagnosis`."""
    st = (status or "").strip().lower()
    msg = (error_text or (str(exc) if exc is not None else "")).strip()
    low = f"{st} {msg}".lower()

    if isinstance(exc, PermissionError) or st in ("permission_denied", "blocked_shell", "prohibited") or (
        "permission denied" in low or "safety policy" in low or "blocked by safety" in low
    ):
        return ErrorDiagnosis(
            category=ERR_PERMISSION_DENIED,
            message=msg or "Operation denied by permission or safety policy.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Do not retry automatically; review permissions or safety policy.",
            source_status=st,
        )

    if st in ("approval_required", "waiting_for_approval") or "approval required" in low:
        return ErrorDiagnosis(
            category=ERR_APPROVAL_REQUIRED,
            message=msg or "Explicit user approval is required.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Request explicit single-use user approval before executing.",
            source_status=st,
        )

    if st in ("clarification_required", "needs_clarification", "ambiguous", "needs_info") or (
        "missing explicit parameter" in low or "ambiguous" in low or "clarification required" in low
    ):
        return ErrorDiagnosis(
            category=ERR_MISSING_INFO,
            message=msg or "Missing or ambiguous required parameter.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Ask the user to clarify the target or missing parameter.",
            source_status=st,
        )

    if st in ("app_not_found", "not_installed") or (
        "not recognized or installed" in low or "not found on system" in low or "could not be resolved" in low
    ):
        return ErrorDiagnosis(
            category=ERR_APP_NOT_INSTALLED,
            message=msg or "Requested application is not installed or could not be resolved.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Report honestly that the application is missing and list installed alternatives.",
            source_status=st,
        )

    if st in ("provider_unavailable",) or (
        "ollama" in low and ("unreachable" in low or "connection refused" in low)
    ) or "insufficient quota" in low:
        return ErrorDiagnosis(
            category=ERR_PROVIDER_UNAVAILABLE,
            message=msg or "AI model provider is unavailable.",
            retry_safe=True,
            user_action_needed=True,
            suggested_action="Check provider service status or switch to another configured provider.",
            source_status=st,
        )

    if st in ("tool_unavailable", "execution_unavailable", "blocked_capability", "unavailable") or (
        "no matching safe local tool" in low
        or "no executor attached" in low
        or "playwright is not installed" in low
        or "not installed" in low
        or "tool unavailable" in low
        or "unavailable" in low
    ):
        return ErrorDiagnosis(
            category=ERR_CAPABILITY_UNAVAILABLE,
            message=msg or "Required capability or tool is unavailable.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Report the missing capability honestly without fabricating results.",
            source_status=st,
        )

    if st in ("skill_not_registered",) or "is not registered" in low:
        return ErrorDiagnosis(
            category=ERR_TOOL_RESOLUTION,
            message=msg or "Requested skill/tool is not registered.",
            retry_safe=False,
            user_action_needed=False,
            suggested_action="Check SkillRegistry registration and planner skill selection.",
            source_status=st,
        )

    if st in ("invalid_parameters", "invalid_input", "blocked_exists") or (
        "parameter integrity violation" in low or "invalid or unsafe url" in low or "refused to overwrite" in low
    ):
        return ErrorDiagnosis(
            category=ERR_INVALID_ARGS,
            message=msg or "Invalid or conflicting arguments supplied.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Correct parameters or choose a non-conflicting target path.",
            source_status=st,
        )

    if isinstance(exc, TimeoutError) or st == "timeout" or "timeout" in low or "timed out" in low:
        return ErrorDiagnosis(
            category=ERR_TIMEOUT,
            message=msg or "Operation timed out.",
            retry_safe=True,
            user_action_needed=False,
            suggested_action="Bounded retry may succeed if the operation is idempotent.",
            source_status=st,
        )

    if st in ("provider_unavailable",) or (
        "ollama" in low and ("unreachable" in low or "connection refused" in low)
    ) or "insufficient quota" in low:
        return ErrorDiagnosis(
            category=ERR_PROVIDER_UNAVAILABLE,
            message=msg or "AI model provider is unavailable.",
            retry_safe=True,
            user_action_needed=True,
            suggested_action="Check provider service status or switch to another configured provider.",
            source_status=st,
        )

    if st in ("navigation_failed", "http_error") or (
        "getaddrinfo" in low or "connection reset" in low or "network" in low
    ):
        return ErrorDiagnosis(
            category=ERR_NETWORK_FAILURE,
            message=msg or "Network or remote source failure.",
            retry_safe=True,
            user_action_needed=False,
            suggested_action="Retry once or fall back to an alternative read-only source.",
            source_status=st,
        )

    if st in ("partial", "partially_completed"):
        return ErrorDiagnosis(
            category=ERR_PARTIAL_COMPLETION,
            message=msg or "Only part of the requested task completed.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Preserve completed progress and report remaining incomplete steps.",
            source_status=st,
        )

    if st in ("limit_exhausted", "budget_exhausted", "recovery_exhausted"):
        return ErrorDiagnosis(
            category=ERR_RECOVERY_EXHAUSTED,
            message=msg or "Bounded retry/recovery limit exhausted.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Stop and report what was attempted and what remains unresolved.",
            source_status=st,
        )

    if st in ("verification_failed", "postcondition_mismatch") or "mismatch" in low:
        return ErrorDiagnosis(
            category=ERR_VERIFICATION_FAILURE,
            message=msg or "Outcome failed postcondition verification.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Report discrepancy honestly; do not claim task success.",
            source_status=st,
        )

    if isinstance(exc, (TypeError, AttributeError, KeyError, IndexError, ZeroDivisionError)):
        return ErrorDiagnosis(
            category=ERR_INTERNAL_DEFECT,
            message=msg or f"Internal defect: {type(exc).__name__}",
            retry_safe=False,
            user_action_needed=False,
            suggested_action="Investigate stack trace and add regression test.",
            source_status=st,
        )

    if st in ("failed", "error"):
        return ErrorDiagnosis(
            category=ERR_EXECUTION_FAILURE,
            message=msg or "Execution failed.",
            retry_safe=False,
            user_action_needed=True,
            suggested_action="Inspect error details before retrying.",
            source_status=st,
        )

    return ErrorDiagnosis(
        category=ERR_UNKNOWN,
        message=msg or "Unknown failure.",
        retry_safe=False,
        user_action_needed=True,
        suggested_action="Inspect trace and logs to diagnose root cause.",
        source_status=st,
    )
