"""Base skill contract for AETHRON Core.

A skill is a self-contained, executable capability owned by AETHRON Core.
Skills wrap existing system-control and contextual-action modules; they are
not AI providers and do not generate text. The Core controls skill selection,
input validation, execution, verification, timeouts, and safety gating.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# Canonical skill execution statuses.
SKILL_STATUS_OK = "ok"
SKILL_STATUS_UNVERIFIED = "unverified"
SKILL_STATUS_FAILED = "failed"
SKILL_STATUS_UNAVAILABLE = "unavailable"
SKILL_STATUS_INVALID_INPUT = "invalid_input"
SKILL_STATUS_TIMEOUT = "timeout"

SKILL_STATUSES = {
    SKILL_STATUS_OK,
    SKILL_STATUS_UNVERIFIED,
    SKILL_STATUS_FAILED,
    SKILL_STATUS_UNAVAILABLE,
    SKILL_STATUS_INVALID_INPUT,
    SKILL_STATUS_TIMEOUT,
}

# Canonical error categories.
ERROR_UNAVAILABLE = "unavailable"
ERROR_INVALID_INPUT = "invalid_input"
ERROR_TIMEOUT = "timeout"
ERROR_EXECUTION = "execution_error"
ERROR_VERIFICATION = "verification_failed"

# Supported permission categories declared by skills.
VALID_PERMISSION_CATEGORIES = {
    "read_only",
    "destructive",
    "external_communication",
}


def validate_against_schema(
    params: Any,
    schema: Optional[Dict[str, Any]],
) -> Tuple[bool, Dict[str, Any], Optional[str]]:
    """Validate ``params`` against a lightweight JSON Schema object.

    Applies explicit ``default`` values from ``schema["properties"]`` when a
    parameter is omitted. Rejects non-dict inputs, missing required parameters,
    unknown keys when ``additionalProperties`` is ``False``, wrong types
    (including rejecting ``bool`` where ``integer`` is required), invalid
    ``enum`` values, and numeric bounds (``minimum`` / ``maximum``).

    Returns ``(is_valid, normalized_params, error_message)``.
    """
    if not isinstance(params, dict):
        return False, {}, "Parameters must be a dictionary/object."

    schema = schema or {}
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    additional = schema.get("additionalProperties", True)

    normalized: Dict[str, Any] = dict(params)

    # Apply explicit defaults only for omitted keys.
    for key, prop in properties.items():
        if key not in normalized and isinstance(prop, dict) and "default" in prop:
            normalized[key] = prop["default"]

    # Check required parameters.
    missing = [key for key in required if key not in normalized]
    if missing:
        return (
            False,
            {},
            f"Missing required parameter(s): {', '.join(missing)}.",
        )

    # Reject unknown parameters when schema disallows them.
    if additional is False:
        unknown = [key for key in normalized if key not in properties]
        if unknown:
            return (
                False,
                {},
                f"Unknown parameter(s): {', '.join(sorted(unknown))}.",
            )

    # Validate individual property constraints.
    for key, value in normalized.items():
        prop = properties.get(key)
        if not isinstance(prop, dict):
            continue

        expected_type = prop.get("type")
        if expected_type == "string":
            if not isinstance(value, str):
                return False, {}, f"Parameter {key!r} must be a string."
        elif expected_type == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                return False, {}, f"Parameter {key!r} must be an integer."
        elif expected_type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return False, {}, f"Parameter {key!r} must be a number."
        elif expected_type == "boolean":
            if not isinstance(value, bool):
                return False, {}, f"Parameter {key!r} must be a boolean."
        elif expected_type == "array":
            if not isinstance(value, list):
                return False, {}, f"Parameter {key!r} must be a list."
        elif expected_type == "object":
            if not isinstance(value, dict):
                return False, {}, f"Parameter {key!r} must be an object."

        if "enum" in prop and value not in prop["enum"]:
            allowed = ", ".join(repr(v) for v in prop["enum"])
            return (
                False,
                {},
                f"Parameter {key!r} must be one of: {allowed}.",
            )

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in prop and value < prop["minimum"]:
                return (
                    False,
                    {},
                    f"Parameter {key!r} must be >= {prop['minimum']}.",
                )
            if "maximum" in prop and value > prop["maximum"]:
                return (
                    False,
                    {},
                    f"Parameter {key!r} must be <= {prop['maximum']}.",
                )

    return True, normalized, None


@dataclass
class SkillResult:
    """Structured outcome of executing a skill operation."""

    success: bool
    """Whether the skill reported success."""

    output: str
    """Human-readable result message."""

    error: Optional[str] = None
    """Error message if execution failed."""

    verified: bool = False
    """Whether the result was independently verified."""

    verification_details: Optional[str] = None
    """Details about how verification was performed."""

    metadata: Dict[str, Any] = field(default_factory=dict)
    """Optional structured metadata (e.g. app opened, volume level)."""

    skill_name: str = ""
    """Identifier of the skill that produced this result."""

    status: str = ""
    """Canonical outcome: ok, unverified, failed, unavailable, invalid_input, timeout."""

    error_category: Optional[str] = None
    """Canonical error category when status is not ``ok``."""

    data: Any = None
    """Optional structured payload returned by the skill."""

    def __post_init__(self) -> None:
        if not self.status:
            if self.success and self.verified:
                self.status = SKILL_STATUS_OK
            elif self.success and not self.verified:
                self.status = SKILL_STATUS_UNVERIFIED
            elif self.error_category == ERROR_UNAVAILABLE:
                self.status = SKILL_STATUS_UNAVAILABLE
            elif self.error_category == ERROR_INVALID_INPUT:
                self.status = SKILL_STATUS_INVALID_INPUT
            elif self.error_category == ERROR_TIMEOUT:
                self.status = SKILL_STATUS_TIMEOUT
            else:
                self.status = SKILL_STATUS_FAILED
        if not self.success and self.error_category is None:
            self.error_category = ERROR_EXECUTION

    def to_dict(self) -> Dict[str, Any]:
        """Serialize this result to a plain dictionary."""
        return {
            "success": self.success,
            "status": self.status,
            "skill_name": self.skill_name,
            "output": self.output,
            "data": self.data,
            "error": self.error,
            "error_category": self.error_category,
            "verified": self.verified,
            "verification_details": self.verification_details,
            "metadata": dict(self.metadata),
        }


class Skill(ABC):
    """Abstract base class for AETHRON skills.

    Each skill defines a single supported operation with input validation,
    execution, optional verification, availability checks, and failure handling.
    The Core treats all skills through this common interface.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique skill identifier (e.g. ``"system_status"``)."""

    @property
    @abstractmethod
    def description(self) -> str:
        """Human-readable description of what the skill does."""

    @property
    @abstractmethod
    def permission_category(self) -> str:
        """Safety category: ``read_only``, ``destructive``, or ``external_communication``."""

    @property
    def input_schema(self) -> Dict[str, Any]:
        """JSON Schema describing valid input parameters. Defaults to empty object."""
        return {"type": "object", "properties": {}, "additionalProperties": False}

    @property
    def timeout_seconds(self) -> Optional[float]:
        """Optional execution timeout in seconds (``None`` means no enforced limit)."""
        return None

    @property
    def defaults(self) -> Dict[str, Any]:
        """Explicit default parameter values derived from ``input_schema``."""
        props = (self.input_schema or {}).get("properties") or {}
        return {
            key: prop["default"]
            for key, prop in props.items()
            if isinstance(prop, dict) and "default" in prop
        }

    def is_available(self) -> bool:
        """Return True when this skill is currently usable in the environment."""
        return True

    def unavailability_reason(self) -> Optional[str]:
        """Optional explanation when :meth:`is_available` returns False."""
        return None

    @abstractmethod
    def validate_input(self, params: Dict[str, Any]) -> bool:
        """Return True when ``params`` conform to the input schema and domain rules."""

    def validate_params(
        self, params: Any
    ) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """Validate ``params`` against schema + defaults + custom domain rules.

        Returns ``(is_valid, normalized_params, error_message)``.
        """
        if not isinstance(params, dict):
            return False, {}, "Parameters must be a dictionary/object."

        # Backward compatibility: if a subclass keeps the default empty
        # ``input_schema`` verbatim (rather than declaring its own schema),
        # rely on its custom ``validate_input()`` instead of rejecting keys.
        schema = self.input_schema or {}
        uses_default_empty_schema = (
            type(self).input_schema is Skill.input_schema
            and not isinstance(self.__dict__.get("input_schema"), dict)
            and not schema.get("properties")
        )
        if uses_default_empty_schema:
            normalized = dict(params)
        else:
            schema_ok, normalized, schema_error = validate_against_schema(
                params, schema
            )
            if not schema_ok:
                return False, {}, schema_error

        try:
            domain_ok = bool(self.validate_input(normalized))
        except Exception as exc:
            return False, {}, f"Validation error: {type(exc).__name__}: {exc}"
        if not domain_ok:
            return (
                False,
                {},
                f"Invalid parameter value(s) for skill {self.name!r}.",
            )
        return True, normalized, None

    @abstractmethod
    def execute(self, params: Dict[str, Any]) -> SkillResult:
        """Execute the skill operation with ``params``.

        Returns a :class:`SkillResult`. Must not raise for expected failures;
        return ``SkillResult(success=False, error=...)`` instead.
        """

    def verify(self, params: Dict[str, Any], result: SkillResult) -> bool:
        """Optionally verify that the action actually succeeded.

        Default implementation preserves ``result.verified`` rather than
        silently upgrading an unverified result to verified. Subclasses
        should override for independent verification.
        """
        return bool(result.success and result.verified)

    def on_failure(self, params: Dict[str, Any], error: Exception) -> SkillResult:
        """Handle an unexpected exception during execution."""
        return SkillResult(
            success=False,
            output="",
            error=f"{type(error).__name__}: {error}",
            verified=False,
            skill_name=self.name,
            status=SKILL_STATUS_FAILED,
            error_category=ERROR_EXECUTION,
        )

    def describe(self) -> Dict[str, Any]:
        """Return structured capability metadata for discovery and planning."""
        schema = self.input_schema or {}
        properties = schema.get("properties") or {}
        required = list(schema.get("required") or [])
        optional = [key for key in properties if key not in required]
        available = True
        reason = None
        try:
            available = bool(self.is_available())
            if not available:
                reason = self.unavailability_reason()
        except Exception as exc:
            available = False
            reason = f"{type(exc).__name__}: {exc}"

        return {
            "name": self.name,
            "description": self.description,
            "permission_category": self.permission_category,
            "input_schema": schema,
            "required_params": required,
            "optional_params": optional,
            "defaults": self.defaults,
            "available": available,
            "unavailability_reason": reason,
            "timeout_seconds": self.timeout_seconds,
        }

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}"
            f"(name={self.name!r}, category={self.permission_category!r})"
        )
