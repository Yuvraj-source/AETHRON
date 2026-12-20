"""AETHRON Core skills package.

Built-in skills wrap existing system-control and contextual-action modules.
The Core owns skill selection, execution, and safety gating.
"""

from core.intelligence.skills.base import (
    ERROR_EXECUTION,
    ERROR_INVALID_INPUT,
    ERROR_TIMEOUT,
    ERROR_UNAVAILABLE,
    ERROR_VERIFICATION,
    SKILL_STATUS_FAILED,
    SKILL_STATUS_INVALID_INPUT,
    SKILL_STATUS_OK,
    SKILL_STATUS_TIMEOUT,
    SKILL_STATUS_UNAVAILABLE,
    SKILL_STATUS_UNVERIFIED,
    Skill,
    SkillResult,
    validate_against_schema,
)
from core.intelligence.skills.registry import SkillRegistry

__all__ = [
    "Skill",
    "SkillResult",
    "SkillRegistry",
    "validate_against_schema",
    "SKILL_STATUS_OK",
    "SKILL_STATUS_UNVERIFIED",
    "SKILL_STATUS_FAILED",
    "SKILL_STATUS_UNAVAILABLE",
    "SKILL_STATUS_INVALID_INPUT",
    "SKILL_STATUS_TIMEOUT",
    "ERROR_UNAVAILABLE",
    "ERROR_INVALID_INPUT",
    "ERROR_TIMEOUT",
    "ERROR_EXECUTION",
    "ERROR_VERIFICATION",
]
