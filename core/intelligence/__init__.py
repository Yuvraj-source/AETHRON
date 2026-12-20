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
from .orchestrator import AethronOrchestrator, get_default_orchestrator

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
