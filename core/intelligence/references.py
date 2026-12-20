"""Reference resolution for conversational follow-ups.

Resolves pronouns, demonstratives, and ordinals ("it", "that", "the second
one", "the other", "compare it with the first") against recent conversation
context. Does not assume every pronoun refers to the most recent object, does
not invent referents, and returns a confidence score so callers can ask for
clarification when resolution is uncertain.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

from core.intelligence.conversation_state import ConversationState


# Words that can act as references, but ONLY in referential contexts.
_REFERENCE_WORDS = {
    "it", "its", "that", "this", "those", "these", "one", "ones",
}

# Ordinal position indicators.
_ORDINAL_MAP = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
}

# Verbs that strongly indicate a reference target when followed by a pronoun.
_REFERENCE_VERBS = {
    "open", "close", "delete", "send", "compare", "buy", "order",
    "launch", "start", "stop", "remove", "update", "change", "set",
    "run", "execute", "install", "uninstall",
}


@dataclass
class ReferenceCandidate:
    """A possible referent for a reference."""
    text: str
    source: str  # "assistant_list", "recent_entity", "recent_message"
    confidence: float


@dataclass
class ReferenceResolution:
    """Outcome of resolving a reference."""
    resolved: Optional[str]
    confidence: float
    clarification: Optional[str]
    candidates: List[ReferenceCandidate] = field(default_factory=list)


class ReferenceResolver:
    """Resolves references in user messages against conversation context."""

    def __init__(self, conversation_state: ConversationState) -> None:
        self.state = conversation_state

    # -- public API ----------------------------------------------------------

    def resolve(
        self,
        user_input: str,
        context_entities: Optional[Sequence[str]] = None,
    ) -> ReferenceResolution:
        """Attempt to resolve references in ``user_input``.

        Returns a Resolution with the best referent, confidence, and any
        clarification question needed. When no reference is detected, returns
        resolved=None with confidence 0.0 and no clarification.
        """
        if not isinstance(user_input, str) or not user_input.strip():
            return ReferenceResolution(None, 0.0, None, [])

        normalized = re.sub(r"\s+", " ", user_input.strip().lower())

        # Detect reference triggers — only in genuine referential contexts.
        ref_info = self._detect_reference(normalized)
        if ref_info is None:
            return ReferenceResolution(None, 0.0, None, [])

        reference_word, is_strong = ref_info

        # Gather candidate referents from recent conversation.
        candidates = self._gather_candidates(normalized, context_entities)
        if not candidates:
            # No candidates to resolve against: not a resolvable reference.
            return ReferenceResolution(None, 0.0, None, [])

        # Boost confidence for possessive references ("its", "their", "his", "her")
        # when a clear entity candidate exists.
        if reference_word in ("its", "their", "his", "her"):
            for c in candidates:
                if c.source in ("recent_entity", "recent_message"):
                    c.confidence = min(c.confidence + 0.25, 1.0)

        # Ordinal / selective references pick a specific candidate.
        ordinal = self._detect_ordinal(normalized)
        if ordinal is not None:
            return self._resolve_ordinal(ordinal, candidates, normalized)

        # "the other" / "another" picks an alternative to the most recent.
        if reference_word in ("other", "another"):
            return self._resolve_other(candidates, normalized)

        # "which one" asks about a candidate from the recent list.
        if reference_word == "which":
            best = max(candidates, key=lambda c: c.confidence)
            if len(candidates) == 1:
                return ReferenceResolution(
                    best.text, best.confidence, None, candidates,
                )
            # "Which one" asks the model to pick from the options. Resolve
            # to the best candidate without requiring a gap — the model
            # can select the specific item.
            return ReferenceResolution(
                best.text, best.confidence, None, candidates,
            )

        # Plain pronoun / demonstrative: pick the highest-confidence candidate.
        best = max(candidates, key=lambda c: c.confidence)
        if len(candidates) == 1:
            return ReferenceResolution(
                best.text, best.confidence, None, candidates,
            )

        # Multiple candidates: only resolve confidently if one stands out.
        # For possessive references ("its", "their"), a confident best
        # candidate is sufficient — the model can select the referent.
        gap_required = 0.3
        if reference_word in ("its", "their", "his", "her"):
            gap_required = 0.0
        if best.confidence >= 0.7 and len(candidates) > 1:
            runner_up = sorted(
                candidates, key=lambda c: c.confidence, reverse=True
            )[1]
            if best.confidence - runner_up.confidence >= gap_required:
                return ReferenceResolution(
                    best.text, best.confidence, None, candidates,
                )

        # Ambiguous: ask for clarification.
        options = ", ".join(c.text for c in candidates[:5])
        return ReferenceResolution(
            None, best.confidence,
            f"I'm not sure which one you mean: {options}. Could you clarify?",
            candidates,
        )

    # -- detection -----------------------------------------------------------

    def _detect_reference(self, text: str) -> Optional[tuple]:
        """Return (reference_word, is_strong) or None.

        is_strong indicates a clear referential pattern (verb + pronoun,
        possessive, ordinal). Weak matches (bare pronouns at sentence start)
        are ignored.
        """
        # Ordinal references: "the second one", "the first one", etc.
        for word in _ORDINAL_MAP:
            if re.search(rf"\bthe\s+{word}\b", text):
                return (word, True)

        # "which ... one" references: "which one", "which one has..."
        if re.search(r"\bwhich\s+(?:one|ones)\b", text):
            return ("which", True)

        # "the other" / "another"
        if re.search(r"\bthe\s+other\b", text) or re.search(r"\banother\b", text):
            return ("other", True)

        # Possessive reference: "its price", "its battery", "that one's"
        for word in ("its", "their", "his", "her"):
            if re.search(rf"\b{word}\b", text):
                return (word, True)

        # Verb + pronoun: "open it", "close that", "delete it", "send it"
        for verb in _REFERENCE_VERBS:
            for ref_word in ("it", "that", "this", "one", "ones"):
                if re.search(rf"\b{verb}\s+{ref_word}\b", text):
                    return (ref_word, True)

        # "what about it/that", "tell me about it/that"
        for ref_word in ("it", "that", "this", "one", "ones"):
            if re.search(r"\babout\s+" + ref_word + r"\b", text):
                return (ref_word, True)

        # "compare it with", "compare that with"
        for ref_word in ("it", "that", "this", "one", "ones"):
            if re.search(r"\bcompare\s+" + ref_word + r"\b", text):
                return (ref_word, True)

        # "do it again", "do that again", "redo it"
        for ref_word in ("it", "that", "this", "one", "ones"):
            if re.search(r"\b(?:do|redo)\s+" + ref_word + r"\b", text):
                return (ref_word, True)

        return None

    def _detect_ordinal(self, text: str) -> Optional[int]:
        """Return an ordinal position if detected, else None."""
        for word, pos in _ORDINAL_MAP.items():
            if re.search(rf"\b{word}\b", text):
                return pos
        return None

    # -- candidate gathering -------------------------------------------------

    def _gather_candidates(
        self,
        normalized: str,
        context_entities: Optional[Sequence[str]],
    ) -> List[ReferenceCandidate]:
        candidates: List[ReferenceCandidate] = []

        # Candidates from assistant messages that look like lists/options.
        assistant_msgs = self.state.recent_assistant_messages(limit=5)
        for msg in assistant_msgs:
            list_items = self._extract_list_items(msg)
            for item in list_items:
                candidates.append(ReferenceCandidate(
                    text=item, source="assistant_list", confidence=0.8,
                ))

        # Candidates from recent entities.
        entities = list(context_entities or [])
        entities.extend(self.state.get_recent_entities(limit=10))
        for entity in entities:
            if len(entity) > 2:
                candidates.append(ReferenceCandidate(
                    text=entity, source="recent_entity", confidence=0.5,
                ))

        # Candidates from recent user messages (noun-like tokens).
        user_msgs = self.state.recent_user_messages(limit=3)
        for msg in user_msgs:
            for token in _extract_noun_tokens(msg):
                candidates.append(ReferenceCandidate(
                    text=token, source="recent_message", confidence=0.4,
                ))

        # Deduplicate by text, keeping highest confidence.
        seen: dict = {}
        for c in candidates:
            if c.text not in seen or c.confidence > seen[c.text].confidence:
                seen[c.text] = c
        return list(seen.values())

    def _extract_list_items(self, text: str) -> List[str]:
        """Extract candidate list items from an assistant message.

        Looks for numbered lists (1., 2.) and quoted items.
        """
        items: List[str] = []
        # Numbered list: "1. Laptop A" or "1) Laptop A"
        for match in re.finditer(
            r"(?:^|\n)\s*\d+[\.\)]\s*([^\n]+)", text, re.MULTILINE
        ):
            item = match.group(1).strip()
            item = re.sub(r"\s+", " ", item)
            if len(item) > 2:
                items.append(item)
        # Bullet list: "- Laptop A" or "• Laptop A"
        for match in re.finditer(
            r"(?:^|\n)\s*[-•]\s*([^\n]+)", text, re.MULTILINE
        ):
            item = match.group(1).strip()
            item = re.sub(r"\s+", " ", item)
            if len(item) > 2:
                items.append(item)
        # Quoted items: "Laptop A"
        for match in re.finditer(r'"([^"]+)"', text):
            item = match.group(1).strip()
            if len(item) > 2:
                items.append(item)
        return items

    # -- resolution strategies ----------------------------------------------

    def _resolve_ordinal(
        self,
        position: int,
        candidates: List[ReferenceCandidate],
        normalized: str,
    ) -> ReferenceResolution:
        # Sort list-source candidates first (they have inherent order from
        # the assistant message), then by confidence.
        list_candidates = [c for c in candidates if c.source == "assistant_list"]
        pool = list_candidates if list_candidates else candidates

        if position <= 0 or position > len(pool):
            return ReferenceResolution(
                None, 0.0,
                f"I only found {len(pool)} recent option(s), so there is no "
                f"{self._ordinal_word(position)} one.",
                candidates,
            )

        selected = pool[position - 1]
        return ReferenceResolution(
            selected.text, min(selected.confidence + 0.1, 1.0), None, candidates,
        )

    def _resolve_other(
        self,
        candidates: List[ReferenceCandidate],
        normalized: str,
    ) -> ReferenceResolution:
        list_candidates = [c for c in candidates if c.source == "assistant_list"]
        pool = list_candidates if list_candidates else candidates
        if len(pool) < 2:
            return ReferenceResolution(
                None, 0.0,
                "I need at least two options to identify 'the other'. "
                "Could you specify which one you mean?",
                candidates,
            )
        selected = pool[-2] if len(pool) >= 2 else pool[0]
        return ReferenceResolution(
            selected.text, 0.6, None, candidates,
        )

    @staticmethod
    def _ordinal_word(position: int) -> str:
        words = {
            1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth",
        }
        return words.get(position, f"{position}th")


def _extract_noun_tokens(text: str) -> List[str]:
    """Extract potential noun/entity tokens from text."""
    tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    stop = {
        "about", "what", "when", "where", "which", "would", "could", "should",
        "there", "their", "this", "that", "with", "from", "have", "your", "tell",
        "please", "does", "will", "into", "then", "than", "them", "they", "were",
        "been", "being", "some", "more", "remember", "the", "and", "for", "you",
        "are", "was", "how", "why", "can", "did", "has", "had", "it", "its",
        "i", "me", "my", "mine", "we", "us", "our", "ours", "he", "him", "his",
        "she", "her", "hers", "a", "an", "is", "am", "be", "to", "of", "in",
        "on", "at", "by", "or", "but", "not", "do", "does", "done", "going",
        "go", "went", "come", "came", "like", "just", "really", "very",
    }
    return [t for t in tokens if len(t) > 2 and t not in stop]
