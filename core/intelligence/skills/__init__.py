"""AETHRON Core skills package.

Built-in skills wrap existing system-control and contextual-action modules.
The Core owns skill selection, execution, and safety gating.
"""

from core.intelligence.skills.base import Skill, SkillResult
from core.intelligence.skills.registry import SkillRegistry

__all__ = [
    "Skill",
    "SkillResult",
    "SkillRegistry",
]
