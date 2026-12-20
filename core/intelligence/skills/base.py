"""Base skill contract for AETHRON Core.

A skill is a self-contained, executable capability owned by AETHRON Core.
Skills wrap existing system-control and contextual-action modules; they are
not AI providers and do not generate text. The Core controls skill selection,
input validation, execution, verification, and safety gating.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class SkillResult:
    """Outcome of executing a skill operation."""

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


class Skill(ABC):
    """Abstract base class for AETHRON skills.

    Each skill defines a single supported operation with input validation,
    execution, optional verification, and failure handling. The Core treats
    all skills through this common interface.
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

    @abstractmethod
    def validate_input(self, params: Dict[str, Any]) -> bool:
        """Return True when ``params`` conform to the input schema."""

    @abstractmethod
    def execute(self, params: Dict[str, Any]) -> SkillResult:
        """Execute the skill operation with ``params``.

        Returns a :class:`SkillResult`. Must not raise for expected failures;
        return ``SkillResult(success=False, error=...)`` instead.
        """

    def verify(self, params: Dict[str, Any], result: SkillResult) -> bool:
        """Optionally verify that the action actually succeeded.

        Default implementation trusts the skill's own ``success`` flag.
        Subclasses should override for critical operations.
        """
        return result.success

    def on_failure(self, params: Dict[str, Any], error: Exception) -> SkillResult:
        """Handle an unexpected exception during execution."""
        return SkillResult(
            success=False,
            output="",
            error=f"{type(error).__name__}: {error}",
            verified=False,
        )

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(name={self.name!r}, category={self.permission_category!r})"
