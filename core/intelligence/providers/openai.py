"""OpenAI-compatible AI provider adapter for AETHRON.

Implements the :class:`AIProvider` contract against any OpenAI-compatible
chat-completions endpoint (OpenAI, OpenRouter, local OpenAI-compatible proxies,
etc.) using only the Python standard library (``urllib``). No third-party SDK
is required and no new dependency is introduced.

Identity, personality, memory, context, safety, and mission state remain owned
by AETHRON Core; this adapter only generates text from a supplied message list.
The API key is read from the ``api_key`` argument or the ``OPENAI_API_KEY``
environment variable and is never logged or included in :attr:`config`.
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from core.intelligence.providers.base import (
    AIMessage,
    AIResponse,
    AIProvider,
    AIProviderCapability,
    ProviderError,
    ProviderUnavailableError,
)

DEFAULT_MODEL = "gpt-5-mini"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_TIMEOUT = 60


class OpenAIProvider(AIProvider):
    """OpenAI-compatible chat-completions provider.

    Connects to ``{base_url}/chat/completions`` with a Bearer token. Supports
    model selection, generation options, and JSON output mode.
    """

    def __init__(
        self,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
        **options: Any,
    ) -> None:
        super().__init__(model=model or DEFAULT_MODEL, config=dict(options))
        self._base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        # API key is stored separately and never placed in ``_config`` so it
        # cannot leak through :attr:`config` or :meth:`__repr__`.
        self._api_key = api_key or os.getenv("OPENAI_API_KEY", "")
        self._timeout = timeout

    @property
    def name(self) -> str:
        return "openai"

    @property
    def capabilities(self) -> set:
        """OpenAI chat completions support chat and JSON output mode.

        Memory extraction and mission planning are not claimed through the
        provider interface; those remain orchestrated by AETHRON Core.
        """
        return {
            AIProviderCapability.CHAT,
            AIProviderCapability.JSON_OUTPUT,
        }

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def timeout(self) -> int:
        return self._timeout

    @property
    def config(self) -> Dict[str, Any]:
        """Provider configuration with secrets stripped."""
        cfg = dict(self._config)
        cfg.pop("api_key", None)
        cfg.pop("authorization", None)
        return cfg

    @property
    def has_api_key(self) -> bool:
        """True when an API key is configured (does not reveal the key)."""
        return bool(self._api_key)

    def _auth_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    def is_available(self) -> bool:
        """Return True when the endpoint is reachable and configured.

        A lightweight ``GET /models`` call with a short timeout fails fast when
        the service is down or unconfigured. Network calls go through
        ``urllib`` and are mockable in tests.
        """
        if not self._api_key:
            return False

        url = self._base_url + "/models"
        try:
            request = urllib.request.Request(
                url, headers=self._auth_headers(), method="GET"
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status == 200
        except Exception:
            return False

    def chat(self, messages: List[AIMessage], **options: Any) -> AIResponse:
        """Generate a chat completion via the OpenAI-compatible endpoint."""
        if not self._api_key:
            raise ProviderError(
                "OpenAI provider is not configured: OPENAI_API_KEY is not set."
            )

        merged_options = dict(self._config)
        merged_options.update(options)

        payload: Dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in messages
            ],
            "stream": False,
        }

        temperature = merged_options.get("temperature")
        if temperature is not None:
            payload["temperature"] = temperature
        top_p = merged_options.get("top_p")
        if top_p is not None:
            payload["top_p"] = top_p
        max_tokens = merged_options.get("max_tokens")
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        response_format = merged_options.get("response_format")
        if response_format is not None:
            payload["response_format"] = response_format

        data = json.dumps(payload).encode("utf-8")
        url = self._base_url + "/chat/completions"
        request = urllib.request.Request(
            url, data=data, headers=self._auth_headers(), method="POST"
        )

        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            try:
                detail = error.read().decode("utf-8", errors="replace")
            except Exception:
                detail = ""
            status = error.code
            if status in (401, 403):
                raise ProviderError(
                    "OpenAI authentication failed: invalid or missing API key."
                ) from error
            if status == 404:
                raise ProviderError(
                    f"OpenAI model or endpoint not found: {detail or error}"
                ) from error
            if status == 429:
                raise ProviderUnavailableError(
                    f"OpenAI rate limit reached: {detail or error}"
                ) from error
            if status >= 500:
                raise ProviderUnavailableError(
                    f"OpenAI service unavailable (HTTP {status}): {detail or error}"
                ) from error
            raise ProviderError(
                f"OpenAI request failed (HTTP {status}): {detail or error}"
            ) from error
        except socket.timeout as error:
            raise ProviderUnavailableError(
                f"OpenAI request timed out after {self._timeout}s: {error}"
            ) from error
        except urllib.error.URLError as error:
            raise ProviderUnavailableError(
                f"OpenAI endpoint unreachable at {self._base_url}: {error}"
            ) from error
        except Exception as error:  # pragma: no cover - defensive
            raise ProviderError(f"OpenAI chat failed: {error}") from error

        try:
            result = json.loads(body)
        except (json.JSONDecodeError, ValueError) as error:
            raise ProviderError(f"Invalid OpenAI response: {error}") from error

        try:
            choice = result["choices"][0]
            content = choice.get("message", {}).get("content", "") or ""
        except (KeyError, IndexError, TypeError) as error:
            raise ProviderError(
                f"Invalid OpenAI response structure: {error}"
            ) from error

        usage = result.get("usage")
        if not isinstance(usage, dict):
            usage = None

        return AIResponse(
            content=content.strip(),
            provider=self.name,
            model=self.model,
            usage=usage,
            raw=result,
        )

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}(name={self.name!r}, "
            f"model={self.model!r}, base_url={self._base_url!r})"
        )
