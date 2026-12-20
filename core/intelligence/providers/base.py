"""Common AI provider contract for AETHRON.

Every AI model provider (Ollama, OpenAI, Claude, Gemini, local) implements
:class:`AIProvider` so AETHRON Core can treat them interchangeably. Identity,
personality, memory, context, tools, voice, and task state remain owned by
AETHRON Core; the provider only generates text from a supplied message list.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set


@dataclass
class AIMessage:
    """A single message in a chat conversation."""

    role: str
    """Message role: ``"system"``, ``"user"``, or ``"assistant"``."""

    content: str
    """Message text content."""


@dataclass
class AIResponse:
    """Standardized response from any AI provider."""

    content: str
    """Generated text."""

    provider: str
    """Provider name that produced the response."""

    model: str
    """Model identifier used for the response."""

    usage: Optional[Dict[str, Any]] = None
    """Optional provider-reported token/usage statistics."""

    raw: Optional[Dict[str, Any]] = None
    """Optional raw provider response for debugging."""


class AIProviderCapability:
    """Capability flags advertised by providers."""

    CHAT = "chat"
    """Can generate chat completions."""

    MEMORY_EXTRACTION = "memory_extraction"
    """Can extract durable facts from user messages."""

    MISSION_PLANNING = "mission_planning"
    """Can convert goals into structured mission plans."""

    JSON_OUTPUT = "json_output"
    """Can produce constrained JSON output."""

    STREAMING = "streaming"
    """Can stream response tokens."""


class ProviderError(Exception):
    """Base error for all provider failures."""


class ProviderUnavailableError(ProviderError):
    """The provider backend is unreachable (e.g. Ollama not running)."""


class ProviderCapabilityError(ProviderError):
    """The provider does not support a requested capability."""


class AIProvider(ABC):
    """Abstract base class for AETHRON AI model providers."""

    def __init__(self, model: str, config: Optional[Dict[str, Any]] = None) -> None:
        self._model = model
        self._config = dict(config or {})

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable provider identifier (e.g. ``"ollama"``)."""

    @property
    def model(self) -> str:
        """Model identifier in use by this provider."""
        return self._model

    @property
    def config(self) -> Dict[str, Any]:
        """Provider-specific configuration."""
        return dict(self._config)

    @property
    def capabilities(self) -> Set[str]:
        """Set of :class:`AIProviderCapability` values this provider supports."""
        return {AIProviderCapability.CHAT}

    @abstractmethod
    def is_available(self) -> bool:
        """Return True when the provider backend is reachable and usable."""

    @abstractmethod
    def chat(self, messages: List[AIMessage], **options: Any) -> AIResponse:
        """Generate a chat completion from a list of messages.

        Parameters
        ----------
        messages : list of AIMessage
            Conversation history, starting with an optional system message.
        **options : dict
            Provider-specific generation options (temperature, top_p, etc.).

        Returns
        -------
        AIResponse
            Standardized response.

        Raises
        ------
        ProviderUnavailableError
            If the backend cannot be reached.
        ProviderError
            For any other provider failure.
        """

    def extract_memories(self, user_message: str) -> List[Dict[str, Any]]:
        """Extract durable facts from a user message.

        Default implementation raises :class:`ProviderCapabilityError`.
        Providers that support memory extraction should override this.

        Returns
        -------
        list of dict
            Each dict has ``category``, ``content``, and ``importance`` keys.
        """
        raise ProviderCapabilityError(
            f"Provider {self.name!r} does not support memory extraction."
        )

    def plan_mission(self, user_goal: str) -> Dict[str, Any]:
        """Convert a natural-language goal into a structured mission plan.

        Default implementation raises :class:`ProviderCapabilityError`.
        """
        raise ProviderCapabilityError(
            f"Provider {self.name!r} does not support mission planning."
        )

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(name={self.name!r}, model={self.model!r})"
