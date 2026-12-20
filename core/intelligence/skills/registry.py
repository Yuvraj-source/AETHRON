"""Skill registry for AETHRON Core.

Discovers, validates, describes, and executes registered skills with structured
results, availability checks, and optional per-skill timeouts. Safety and
approval gating remain enforced by :class:`SafetyPolicy` and
:class:`MissionExecutor`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import re
from typing import Any, Dict, List, Optional, Tuple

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
)


class SkillRegistry:
    """Registry of available AETHRON skills.

    Manages skill registration, capability discovery, parameter validation,
    and guarded execution (availability, timeout, exception capture, and
    verification status preservation).
    """

    def __init__(self) -> None:
        self._skills: Dict[str, Skill] = {}

    # -- registration ----------------------------------------------------

    def register(self, skill: Skill, allow_overwrite: bool = False) -> None:
        """Register a skill instance.

        Raises ``TypeError`` if ``skill`` is not a :class:`Skill`, or
        ``ValueError`` if ``skill.name`` is empty or already registered (unless
        ``allow_overwrite=True``).
        """
        if not isinstance(skill, Skill):
            raise TypeError("skill must be an instance of Skill.")
        name = (skill.name or "").strip()
        if not name:
            raise ValueError("Skill name cannot be empty.")
        if name in self._skills and not allow_overwrite:
            raise ValueError(
                f"Skill {name!r} is already registered. "
                "Pass allow_overwrite=True to replace it."
            )
        self._skills[name] = skill

    def unregister(self, name: str) -> bool:
        """Remove a skill by name. Returns True if removed."""
        if name in self._skills:
            del self._skills[name]
            return True
        return False

    # -- discovery & inspection ------------------------------------------

    def get(self, name: str) -> Optional[Skill]:
        """Return the skill with ``name``, or None if not registered."""
        return self._skills.get(name)

    def has(self, name: str) -> bool:
        """Return True when ``name`` is registered."""
        return name in self._skills

    def list_skills(self) -> List[Skill]:
        """Return all registered skills."""
        return list(self._skills.values())

    def list_by_category(self, category: str) -> List[Skill]:
        """Return skills matching a permission category."""
        return [
            skill for skill in self._skills.values()
            if skill.permission_category == category
        ]

    def is_available(self, name: str) -> bool:
        """Return True when ``name`` is registered and reports available."""
        skill = self.get(name)
        if skill is None:
            return False
        try:
            return bool(skill.is_available())
        except Exception:
            return False

    def describe_skill(self, name: str) -> Optional[Dict[str, Any]]:
        """Return structured capability metadata for ``name``, or None."""
        skill = self.get(name)
        if skill is None:
            return None
        return skill.describe()

    def list_capabilities(
        self,
        category: Optional[str] = None,
        available_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return structured capability metadata for registered skills."""
        results: List[Dict[str, Any]] = []
        for skill in self._skills.values():
            if category is not None and skill.permission_category != category:
                continue
            info = skill.describe()
            if available_only and not info["available"]:
                continue
            results.append(info)
        return results

    def find_skills(
        self,
        query: str,
        available_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """Match registered skills against a natural-language query.

        Uses word-boundary token overlap across skill names and descriptions,
        returning capability dicts ordered by relevance score (highest first).
        """
        if not isinstance(query, str) or not query.strip():
            return []
        tokens = {
            tok for tok in re.findall(r"[a-z0-9]+", query.lower())
            if len(tok) > 1
        }
        if not tokens:
            return []

        scored: List[Tuple[int, Dict[str, Any]]] = []
        for skill in self._skills.values():
            info = skill.describe()
            if available_only and not info["available"]:
                continue
            haystack = f"{skill.name.replace('_', ' ')} {skill.description}".lower()
            score = sum(
                2 if re.search(rf"\b{re.escape(tok)}\b", skill.name.replace("_", " ").lower())
                else (1 if re.search(rf"\b{re.escape(tok)}\b", haystack) else 0)
                for tok in tokens
            )
            if score > 0:
                scored.append((score, info))

        scored.sort(key=lambda item: (-item[0], item[1]["name"]))
        return [info for _, info in scored]

    # -- validation ------------------------------------------------------

    def validate_input(self, name: str, params: Dict[str, Any]) -> bool:
        """Return True when ``params`` are valid for registered skill ``name``."""
        ok, _, _ = self.validate_params(name, params)
        return ok

    def validate_params(
        self,
        name: str,
        params: Any,
    ) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """Validate ``params`` and apply explicit defaults for ``name``.

        Returns ``(is_valid, normalized_params, error_message)``.
        """
        skill = self.get(name)
        if skill is None:
            return False, {}, f"Skill {name!r} is not registered."
        return skill.validate_params(params)

    # -- execution -------------------------------------------------------

    def _run_with_timeout(
        self,
        skill: Skill,
        params: Dict[str, Any],
        timeout: Optional[float],
    ) -> SkillResult:
        if timeout is None or timeout <= 0:
            return skill.execute(params)

        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(skill.execute, params)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            future.cancel()
            return SkillResult(
                success=False,
                output="",
                error=f"Skill {skill.name!r} timed out after {timeout:.2f}s.",
                verified=False,
                skill_name=skill.name,
                status=SKILL_STATUS_TIMEOUT,
                error_category=ERROR_TIMEOUT,
            )
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def execute(
        self,
        name: str,
        params: Dict[str, Any],
        verify: bool = True,
        timeout: Optional[float] = None,
    ) -> SkillResult:
        """Execute a registered skill by name with structured error handling."""
        skill = self.get(name)
        if skill is None:
            return SkillResult(
                success=False,
                output="",
                error=f"Skill {name!r} is not registered.",
                verified=False,
                skill_name=name or "",
                status=SKILL_STATUS_UNAVAILABLE,
                error_category=ERROR_UNAVAILABLE,
            )

        # Availability check before validation or execution.
        try:
            available = bool(skill.is_available())
            reason = None if available else skill.unavailability_reason()
        except Exception as exc:
            available = False
            reason = f"{type(exc).__name__}: {exc}"
        if not available:
            return SkillResult(
                success=False,
                output="",
                error=reason or f"Skill {name!r} is currently unavailable.",
                verified=False,
                skill_name=name,
                status=SKILL_STATUS_UNAVAILABLE,
                error_category=ERROR_UNAVAILABLE,
            )

        # Strict schema + default + domain validation.
        valid, normalized_params, val_error = skill.validate_params(params)
        if not valid:
            detail = val_error or "schema validation failed."
            message = (
                detail
                if detail.lower().startswith("invalid input")
                else f"Invalid input for skill {name!r}: {detail}"
            )
            return SkillResult(
                success=False,
                output="",
                error=message,
                verified=False,
                skill_name=name,
                status=SKILL_STATUS_INVALID_INPUT,
                error_category=ERROR_INVALID_INPUT,
            )

        effective_timeout = (
            timeout if timeout is not None else skill.timeout_seconds
        )
        try:
            result = self._run_with_timeout(skill, normalized_params, effective_timeout)
        except Exception as error:  # defensive: skills must not leak exceptions
            result = skill.on_failure(normalized_params, error)

        if not isinstance(result, SkillResult):
            return SkillResult(
                success=False,
                output="",
                error=(
                    f"Skill {name!r} returned invalid result type "
                    f"{type(result).__name__}."
                ),
                verified=False,
                skill_name=name,
                status=SKILL_STATUS_FAILED,
                error_category=ERROR_EXECUTION,
            )

        # Ensure consistent identity and structured status fields.
        if not result.skill_name:
            result.skill_name = name

        if result.success:
            if verify:
                try:
                    result.verified = bool(skill.verify(normalized_params, result))
                except Exception as exc:
                    result.verified = False
                    result.verification_details = (
                        f"Verification error: {type(exc).__name__}: {exc}"
                    )
            if result.verified:
                result.status = SKILL_STATUS_OK
                result.error_category = None
            else:
                result.status = SKILL_STATUS_UNVERIFIED
                if result.error_category is None:
                    result.error_category = ERROR_VERIFICATION
        else:
            if result.error_category is None:
                result.error_category = ERROR_EXECUTION
            if result.status in ("", SKILL_STATUS_OK, SKILL_STATUS_UNVERIFIED):
                if result.error_category == ERROR_TIMEOUT:
                    result.status = SKILL_STATUS_TIMEOUT
                elif result.error_category == ERROR_UNAVAILABLE:
                    result.status = SKILL_STATUS_UNAVAILABLE
                elif result.error_category == ERROR_INVALID_INPUT:
                    result.status = SKILL_STATUS_INVALID_INPUT
                else:
                    result.status = SKILL_STATUS_FAILED

        return result

    def __repr__(self) -> str:
        return f"SkillRegistry(skills={[s.name for s in self._skills.values()]})"
