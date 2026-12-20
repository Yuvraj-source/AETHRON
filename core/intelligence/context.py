"""Context assembly for AETHRON Core.

Builds the message list sent to the AI provider from AETHRON's identity,
persistent memories, conversation summaries, and recent conversation history.
Identity and personality are owned by AETHRON Core, not the provider.
"""

from __future__ import annotations

from typing import Any, List, Optional

from core.intelligence.identity import (
    AethronIdentity,
    DEFAULT_IDENTITY,
    build_system_prompt,
)
from core.intelligence.providers.base import AIMessage

# Memory store is imported lazily to keep this module importable in unit tests
# without a live SQLite database.


class ContextAssembler:
    """Assembles provider messages from identity, memory, and history."""

    def __init__(
        self,
        identity: Optional[AethronIdentity] = None,
        memory_store: Optional[Any] = None,
    ) -> None:
        self.identity = identity or DEFAULT_IDENTITY
        self.memory_store = memory_store

    # -- memory access -----------------------------------------------------

    def _get_recent_messages(self, limit: int) -> List[dict]:
        if self.memory_store is None:
            return []
        try:
            get_recent = getattr(self.memory_store, "get_recent_messages", None)
            if get_recent is None:
                return []
            return list(get_recent(limit=limit)) or []
        except Exception:
            return []

    def _get_relevant_memories(self, query: str, limit: int) -> List[dict]:
        if self.memory_store is None or not query.strip():
            return []
        try:
            get_relevant = getattr(self.memory_store, "get_relevant_memories", None)
            if get_relevant is None:
                return []
            return list(get_relevant(query, limit=limit)) or []
        except Exception:
            return []

    def _get_conversation_summaries(self, limit: int) -> List[dict]:
        if self.memory_store is None:
            return []
        try:
            get_summaries = getattr(self.memory_store, "get_conversation_summaries", None)
            if get_summaries is None:
                return []
            return list(get_summaries(limit=limit)) or []
        except Exception:
            return []

    # -- context assembly --------------------------------------------------

    def _history_messages(
        self, raw_history: List[dict], limit: int
    ) -> List[AIMessage]:
        messages: List[AIMessage] = []
        for item in raw_history[-limit:]:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            content = item.get("content")
            if role not in ("user", "assistant"):
                continue
            if not isinstance(content, str) or not content.strip():
                continue
            messages.append(AIMessage(role=role, content=content.strip()))
        return messages

    def assemble(
        self,
        user_message: str,
        history_limit: int = 12,
        memory_limit: int = 7,
        summary_limit: int = 3,
        extra_context: Optional[str] = None,
    ) -> List[AIMessage]:
        """Build the provider message list for ``user_message``.

        Order: system (identity + summaries + memories), conversation history,
        then the current user message. History is capped so excessive context
        is never sent to the model.
        """
        user_message = (user_message or "").strip()

        system_parts = [build_system_prompt(self.identity)]

        # Extra conversational context (e.g. resolved references).
        if extra_context:
            system_parts.append("\nConversation context:\n" + extra_context)

        # Conversation summaries (historical context, not guaranteed facts).
        summaries = self._get_conversation_summaries(summary_limit)
        if summaries:
            entries = []
            for item in reversed(summaries):
                if not isinstance(item, dict):
                    continue
                title = item.get("title", "")
                summary = item.get("summary", "")
                if title and summary:
                    entries.append(f"- {title}: {summary}")
            if entries:
                system_parts.append(
                    "\nRelevant conversation summaries:\n" + "\n".join(entries)
                )

        # Relevant persistent memories (durable user facts).
        memories = self._get_relevant_memories(user_message, memory_limit)
        if memories:
            entries = []
            for item in memories:
                if not isinstance(item, dict):
                    continue
                category = item.get("category", "general")
                content = item.get("content", "")
                importance = item.get("importance", 3)
                if isinstance(content, str) and content.strip():
                    entries.append(
                        f"- [Importance {importance}/5 | {category}] {content.strip()}"
                    )
            if entries:
                system_parts.append(
                    "\nRelevant saved memories:\n" + "\n".join(entries)
                )

        system_content = "\n".join(system_parts)

        messages: List[AIMessage] = [
            AIMessage(role="system", content=system_content)
        ]

        # Recent conversation history (short-term context).
        raw_history = self._get_recent_messages(history_limit)
        messages.extend(self._history_messages(raw_history, history_limit))

        # Current user message.
        messages.append(AIMessage(role="user", content=user_message))

        return messages
