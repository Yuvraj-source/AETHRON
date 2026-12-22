"""AETHRON Core intelligence package.

Contains identity, context assembly, the orchestrator, safety policy, and the
replaceable AI provider adapters.
"""

from .identity import (
    AethronIdentity,
    DEFAULT_IDENTITY,
    EXTRACTION_PROMPT,
    build_system_prompt,
    greeting_response,
    is_greeting,
)
def __getattr__(name: str):
    """Lazily import orchestrator symbols to avoid package-level circular imports."""
    if name in ("AethronOrchestrator", "get_default_orchestrator"):
        from . import orchestrator as _orchestrator

        return getattr(_orchestrator, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AethronIdentity",
    "DEFAULT_IDENTITY",
    "EXTRACTION_PROMPT",
    "build_system_prompt",
    "greeting_response",
    "is_greeting",
    "AethronOrchestrator",
    "get_default_orchestrator",
]
