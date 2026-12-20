"""Core-owned conversation state for AETHRON.

Manages short-term conversational context across turns: recent user and
assistant messages, referenced entities, and topic tracking. Conversation
state is temporary context, not permanent memory. It is owned by AETHRON
Core and is independent of the active AI provider.

The orchestrator is responsible for syncing this state with the persistent
SQLite store (``core.memory.memory_store``). Long-term user memories live in
``memory_store.memories`` and are managed separately.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, List, Optional


# Maximum number of recent turns kept in active conversation state.
DEFAULT_HISTORY_LIMIT = 12

# Maximum total messages retained before summarization is encouraged.
DEFAULT_MAX_MESSAGES = 50

# Stop words excluded from entity/topic extraction.
_STOP_WORDS = {
    "about", "what", "when", "where", "which", "would", "could", "should",
    "there", "their", "this", "that", "with", "from", "have", "your", "tell",
    "please", "does", "will", "into", "then", "than", "them", "they", "were",
    "been", "being", "some", "more", "remember", "the", "and", "for", "you",
    "are", "was", "how", "why", "can", "did", "has", "had", "it", "its",
    "i", "me", "my", "mine", "we", "us", "our", "ours", "he", "him", "his",
    "she", "her", "hers", "they", "them", "their", "theirs", "a", "an",
    "is", "am", "be", "to", "of", "in", "on", "at", "by", "or", "but", "not",
    "do", "does", "done", "going", "go", "went", "come", "came", "like",
    "just", "really", "very", "quite", "pretty", "well", "good", "bad",
}


def _tokens(text: str) -> set:
    """Return meaningful tokens from text, excluding stop words."""
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) > 2 and w not in _STOP_WORDS}


@dataclass
class ConversationTurn:
    """A single message in the conversation."""
    role: str
    content: str
    entities: List[str] = field(default_factory=list)
    topics: List[str] = field(default_factory=list)


@dataclass
class ReferenceResolution:
    """Result of resolving a reference in a user message."""
    resolved: Optional[str]
    confidence: float
    clarification: Optional[str]
    candidates: List[str] = field(default_factory=list)


class ConversationState:
    """Owns short-term conversational context for AETHRON Core.

    The orchestrator feeds messages into this state via :meth:`record_user`
    and :meth:`record_assistant`. State is kept in memory and is independent
    of the AI provider; switching providers does not reset it.
    """

    def __init__(
        self,
        history_limit: int = DEFAULT_HISTORY_LIMIT,
        max_messages: int = DEFAULT_MAX_MESSAGES,
    ) -> None:
        self.history_limit = max(1, min(int(history_limit), 200))
        self.max_messages = max(10, int(max_messages))
        self._turns: List[ConversationTurn] = []
        self._pending_duplicate: Optional[str] = None

    # -- recording -----------------------------------------------------------

    def record_user(self, content: str) -> bool:
        """Record a user message. Returns False on empty input."""
        return self._add("user", content)

    def record_assistant(self, content: str) -> bool:
        """Record an assistant response.

        Returns False when the content is a duplicate of the immediately
        preceding assistant message (retry protection).
        """
        return self._add("assistant", content)

    def _add(self, role: str, content: str) -> bool:
        if not isinstance(content, str) or not content.strip():
            return False
        content = content.strip()
        if role not in ("user", "assistant"):
            return False

        # Duplicate prevention: never record the same assistant response
        # twice in a row (e.g. after a failed retry).
        if role == "assistant" and self._pending_duplicate == content:
            self._pending_duplicate = None
            return False

        self._turns.append(
            ConversationTurn(
                role=role,
                content=content,
                entities=sorted(_tokens(content)),
                topics=sorted(_tokens(content)),
            )
        )

        # Cap growth: drop oldest turns when we exceed max_messages.
        if len(self._turns) > self.max_messages:
            self._turns = self._turns[-self.history_limit:]

        if role == "assistant":
            self._pending_duplicate = content
        return True

    # -- retrieval -----------------------------------------------------------

    def get_recent_messages(self, limit: Optional[int] = None) -> List[dict]:
        """Return recent conversation messages, oldest first."""
        limit = self.history_limit if limit is None else max(1, min(int(limit), 200))
        recent = self._turns[-limit:]
        return [
            {"role": t.role, "content": t.content} for t in recent
        ]

    def get_recent_turns(self, limit: Optional[int] = None) -> List[ConversationTurn]:
        """Return recent turns with extracted entities and topics."""
        limit = self.history_limit if limit is None else max(1, min(int(limit), 200))
        return list(self._turns[-limit:])

    def get_recent_entities(self, limit: int = 10) -> List[str]:
        """Return recently mentioned entity-like tokens across recent turns."""
        seen: List[str] = []
        seen_set: set = set()
        for turn in self.get_recent_turns(limit=limit):
            for entity in turn.entities:
                if entity not in seen_set:
                    seen_set.add(entity)
                    seen.append(entity)
        return seen[:limit]

    def get_recent_topics(self, limit: int = 10) -> List[str]:
        """Return recent topic tokens."""
        return self.get_recent_entities(limit=limit)

    def message_count(self) -> int:
        """Return the number of turns in active conversation state."""
        return len(self._turns)

    def load_from_messages(self, messages: List[dict]) -> None:
        """Load recent messages from the persistent store into this state.

        Used by the orchestrator to hydrate conversation state from SQLite
        without creating a duplicate persistence path.
        """
        self._turns = []
        for item in messages:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            content = item.get("content")
            if role not in ("user", "assistant"):
                continue
            if not isinstance(content, str) or not content.strip():
                continue
            self._add(role, content)

    def clear(self) -> None:
        """Clear all conversation state (temporary context only)."""
        self._turns = []
        self._pending_duplicate = None

    # -- context for assembly ------------------------------------------------

    def context_summary(self) -> str:
        """Return a short textual summary of current conversation state."""
        turns = self.get_recent_turns(limit=self.history_limit)
        if not turns:
            return "No recent conversation context."
        lines = []
        for turn in turns:
            prefix = "User" if turn.role == "user" else "AETHRON"
            lines.append(f"{prefix}: {turn.content}")
        return "\n".join(lines)

    def recent_user_messages(self, limit: int = 5) -> List[str]:
        """Return recent user message contents."""
        return [
            t.content for t in self.get_recent_turns(limit=limit * 2)
            if t.role == "user"
        ][:limit]

    def recent_assistant_messages(self, limit: int = 5) -> List[str]:
        """Return recent assistant message contents."""
        return [
            t.content for t in self.get_recent_turns(limit=limit * 2)
            if t.role == "assistant"
        ][:limit]
