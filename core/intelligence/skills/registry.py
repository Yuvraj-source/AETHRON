"""Skill registry for AETHRON Core.

Discolds and manages registered skills so the Core can select the right
skill for a mission step without knowing implementation details.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.intelligence.skills.base import Skill, SkillResult


class SkillRegistry:
    """Registry of available AETHRON skills.

    Skills are registered by name and can be discovered by name or by
    permission category. The registry does not execute skills; it only
    provides discovery and validation.
    """

    def __init__(self) -> None:
        self._skills: Dict[str, Skill] = {}

    def register(self, skill: Skill) -> None:
        """Register a skill instance. Overwrites any existing skill with the same name."""
        self._skills[skill.name] = skill

    def unregister(self, name: str) -> bool:
        """Remove a skill by name. Returns True if removed."""
        if name in self._skills:
            del self._skills[name]
            return True
        return False

    def get(self, name: str) -> Optional[Skill]:
        """Return the skill with ``name``, or None if not registered."""
        return self._skills.get(name)

    def list_skills(self) -> List[Skill]:
        """Return all registered skills."""
        return list(self._skills.values())

    def list_by_category(self, category: str) -> List[Skill]:
        """Return skills matching a permission category."""
        return [
            skill for skill in self._skills.values()
            if skill.permission_category == category
        ]

    def has(self, name: str) -> bool:
        """Return True when ``name`` is registered."""
        return name in self._skills

    def validate_input(self, name: str, params: Dict[str, Any]) -> bool:
        """Validate ``params`` against the skill's input schema."""
        skill = self.get(name)
        if skill is None:
            return False
        return skill.validate_input(params)

    def execute(
        self,
        name: str,
        params: Dict[str, Any],
        verify: bool = True,
    ) -> SkillResult:
        """Execute a registered skill by name.

        Parameters
        ----------
        name : str
            Skill name.
        params : dict
            Input parameters.
        verify : bool
            Whether to run the skill's verification after execution.

        Returns
        -------
        SkillResult
        """
        skill = self.get(name)
        if skill is None:
            return SkillResult(
                success=False,
                output="",
                error=f"Skill {name!r} is not registered.",
                verified=False,
            )

        if not skill.validate_input(params):
            return SkillResult(
                success=False,
                output="",
                error=f"Invalid input for skill {name!r}.",
                verified=False,
            )

        try:
            result = skill.execute(params)
        except Exception as error:  # defensive: skills must not leak exceptions
            result = skill.on_failure(params, error)

        if verify and result.success:
            result.verified = skill.verify(params, result)

        return result

    def __repr__(self) -> str:
        return f"SkillRegistry(skills={[s.name for s in self._skills.values()]})"
