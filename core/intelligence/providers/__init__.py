"""AETHRON AI provider abstractions.

Defines a common contract that all AI model providers must implement so that
AETHRON Core can swap providers (Ollama, OpenAI, Claude, Gemini, local models)
without changing identity, memory, context, tools, or voice.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from .base import (
    AIMessage,
    AIResponse,
    AIProvider,
    AIProviderCapability,
    ProviderCapabilityError,
    ProviderError,
    ProviderUnavailableError,
)
from .ollama import OllamaProvider
from .openai import OpenAIProvider

__all__ = [
    "AIMessage",
    "AIResponse",
    "AIProvider",
    "AIProviderCapability",
    "ProviderCapabilityError",
    "ProviderError",
    "ProviderUnavailableError",
    "OllamaProvider",
    "OpenAIProvider",
    "create_provider",
    "get_default_provider",
]

_PROVIDERS: Dict[str, type] = {
    "ollama": OllamaProvider,
    "openai": OpenAIProvider,
}


def create_provider(name="ollama", model=None, **kwargs):
    """Factory: create an AI provider by name.

    Parameters
    ----------
    name : str
        Provider identifier. Defaults to ``"ollama"``. Supported: ``"ollama"``,
        ``"openai"``.
    model : str | None
        Model identifier. When omitted, the provider's default model is used.
    **kwargs : dict
        Provider-specific configuration (e.g. base URL, timeout, API key,
        generation options).

    Returns
    -------
    AIProvider
        An initialized provider instance.

    Raises
    ------
    ValueError
        When the requested provider name is unknown.
    """
    name = (name or "ollama").strip().lower()

    try:
        provider_class = _PROVIDERS[name]
    except KeyError:
        raise ValueError(f"Unknown AI provider: {name!r}")

    return provider_class(model=model, **kwargs)


def get_default_provider():
    """Return AETHRON's default provider.

    The default is Ollama unless the ``AETHRON_PROVIDER`` environment variable
    selects another supported provider (e.g. ``"openai"``).
    """
    name = os.getenv("AETHRON_PROVIDER", "ollama").strip().lower()
    return create_provider(name)
