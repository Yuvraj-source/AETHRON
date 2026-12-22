"""Ollama AI provider adapter for AETHRON.

Wraps AETHRON's existing Ollama integration (``core.intelligence.brain``)
through the common :class:`AIProvider` contract. No HTTP implementation is
duplicated; the adapter reuses ``brain._ollama_chat`` and ``brain.OLLAMA_URL``
/ ``brain.MODEL`` so the existing local model integration keeps working
unchanged.
"""

from __future__ import annotations

import socket
import urllib.error
from typing import Any, Dict, List, Optional

from core.intelligence.brain import MODEL, OLLAMA_URL, _ollama_chat
from core.intelligence.providers.base import (
    AIMessage,
    AIResponse,
    AIProvider,
    AIProviderCapability,
    ProviderCapabilityError,
    ProviderError,
    ProviderUnavailableError,
)


class OllamaProvider(AIProvider):
    """Ollama-backed AI provider.

    Connects to a locally running Ollama server (default
    ``http://127.0.0.1:11434/api/chat``) using AETHRON's existing model
    (default ``llama3.2:3b``).
    """

    def __init__(
        self,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: int = 180,
        keep_alive: Optional[str] = None,
        **options: Any,
    ) -> None:
        super().__init__(model=model or MODEL)
        self._base_url = base_url or OLLAMA_URL
        self._timeout = timeout
        self._keep_alive = keep_alive
        self._options = dict(options)

    @property
    def name(self) -> str:
        return "ollama"

    @property
    def capabilities(self) -> set:
        return {
            AIProviderCapability.CHAT,
            AIProviderCapability.MEMORY_EXTRACTION,
            AIProviderCapability.JSON_OUTPUT,
        }

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def timeout(self) -> int:
        return self._timeout

    def is_available(self) -> bool:
        """Return True when the Ollama server is reachable.

        Uses a short timeout so the check fails fast when Ollama is down.
        Network calls are made through ``urllib`` and are mockable in tests.
        """
        import urllib.request

        tags_url = self._base_url.rsplit("/api/chat", 1)[0] + "/api/tags"
        try:
            request = urllib.request.Request(tags_url, method="GET")
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status == 200
        except Exception:
            return False

    def chat(self, messages: List[AIMessage], **options: Any) -> AIResponse:
        """Generate a chat completion via the existing Ollama integration.

        Reuses ``brain._ollama_chat`` so no HTTP code is duplicated.
        """
        merged_options = dict(self._options)
        merged_options.update(options)

        chat_messages = [
            {"role": message.role, "content": message.content}
            for message in messages
        ]

        try:
            content = _ollama_chat(
                chat_messages,
                timeout=self._timeout,
                model=self.model,
                keep_alive=self._keep_alive,
            )
        except urllib.error.URLError as error:
            raise ProviderUnavailableError(
                f"Ollama server unreachable at {self._base_url}: {error}"
            ) from error
        except socket.timeout as error:
            raise ProviderUnavailableError(
                f"Ollama request timed out after {self._timeout}s: {error}"
            ) from error
        except (ValueError, KeyError) as error:
            raise ProviderError(f"Invalid Ollama response: {error}") from error
        except Exception as error:  # pragma: no cover - defensive
            raise ProviderError(f"Ollama chat failed: {error}") from error

        if not content:
            content = ""

        return AIResponse(
            content=content.strip(),
            provider=self.name,
            model=self.model,
            raw=None,
        )

    def extract_memories(self, user_message: str) -> List[Dict[str, Any]]:
        """Extract durable facts via AETHRON's existing Ollama extraction.

        Reuses ``brain._extract_memories`` (which persists to
        ``memory_store`` directly) so memory extraction remains owned by
        AETHRON Core and is not duplicated here.
        """
        from core.intelligence.brain import _extract_memories  # noqa: WPS433

        try:
            _extract_memories(user_message)
        except Exception:
            # Memory extraction must never break the main conversation.
            pass
        return []


    def warm_up(self, keep_alive: Optional[str] = None) -> bool:
        """Optionally keep this single model warm in Ollama (non-fatal if unreachable)."""
        try:
            _ollama_chat(
                [{"role": "user", "content": "ping"}],
                timeout=min(self._timeout, 30),
                model=self.model,
                keep_alive=keep_alive or self._keep_alive,
            )
            return True
        except Exception:
            return False

    def plan_mission(self, user_goal: str) -> Dict[str, Any]:
        """Not implemented at the adapter level.

        Mission planning remains orchestrated by ``brain.chat_with_model``
        with ``PLANNER_PROMPT`` in ``core.missions.mission_planner``.
        """
        raise ProviderCapabilityError(
            "OllamaProvider does not expose mission planning through the "
            "provider interface; use core.missions.mission_planner.plan_mission."
        )
