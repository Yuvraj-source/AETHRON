"""Intent classification for AETHRON Core.

Classifies user messages into broad interaction types so the Core can route
them appropriately without creating a separate agent per intent. Classification
is rule-based by default, with optional provider-assisted refinement. Intent
classification never executes tools or bypasses safety; it only informs how
the Core handles the request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence


# Intent categories.
CASUAL_CONVERSATION = "casual_conversation"
GENERAL_QUESTION = "general_question"
FOLLOW_UP_QUESTION = "follow_up_question"
ADVICE_DECISION_SUPPORT = "advice_decision_support"
RESEARCH_REQUEST = "research_request"
MEMORY_REQUEST = "memory_request"
TASK_MISSION_REQUEST = "task_mission_request"
TOOL_SKILL_REQUEST = "tool_skill_request"
CLARIFICATION_REQUIRED = "clarification_required"

ALL_INTENTS = {
    CASUAL_CONVERSATION,
    GENERAL_QUESTION,
    FOLLOW_UP_QUESTION,
    ADVICE_DECISION_SUPPORT,
    RESEARCH_REQUEST,
    MEMORY_REQUEST,
    TASK_MISSION_REQUEST,
    TOOL_SKILL_REQUEST,
    CLARIFICATION_REQUIRED,
}

# Direct action verbs that indicate the user wants something done now.
_DIRECT_ACTION_VERBS = {
    "open", "close", "launch", "start", "stop", "delete", "remove", "send",
    "create", "make", "set", "change", "update", "buy", "order", "purchase",
    "install", "uninstall", "enable", "disable", "run", "execute", "post",
    "publish", "transfer", "pay",
}

# Discussion-oriented framing (user talking about an action, not instructing).
_DISCUSSION_FRAMES = {
    "i want to", "i would like to", "i'm thinking about", "i am thinking",
    "i'm considering", "i am considering", "maybe i should", "perhaps i",
    "i wonder if", "i need help with", "can you help me",
}

# Advice / recommendation framing.
_ADVICE_FRAMES = {
    "should i", "which is better", "recommend", "suggest", "advice",
    "help me decide", "pros and cons", "what do you think", "opinion",
    "best", "worst", "compare",
}

# Research framing.
# Explicit research verbs and time-sensitive indicators only. "What is X?"
# is a general question, not research.
_RESEARCH_FRAMES = {
    "find", "research", "look up", "search for", "tell me about",
    "information about", "details about", "learn about",
    "latest development", "recent development", "current state of",
    "what's new", "what is new", "latest news about", "recent news about",
    "recent developments in", "latest advances in",
}

# Memory framing.
_MEMORY_FRAMES = {
    "remember", "recall", "what did i", "do you remember", "my preference",
    "my preferences", "i told you", "i said", "save this", "store this",
}

# Mission / task framing.
_TASK_FRAMES = {
    "plan", "mission", "task", "create a plan", "make a plan", "steps to",
    "how do i", "help me plan", "organize", "schedule",
}


@dataclass
class IntentClassification:
    """Result of intent classification."""
    intent: str
    confidence: float
    reasoning: str
    is_action: bool
    """True when the intent implies executing an action (subject to safety)."""
    requires_clarification: bool
    """True when the request is too ambiguous to act on safely."""
    keywords_matched: list = field(default_factory=list)


class IntentClassifier:
    """Classifies user messages into broad interaction types.

    Uses rule-based pattern matching by default. An optional provider can be
    used to refine classification for ambiguous cases, but the Core never
    depends on the provider for correct classification.
    """

    def __init__(self, provider: Optional[Any] = None) -> None:
        self.provider = provider

    # -- public API ----------------------------------------------------------

    def classify(
        self,
        user_input: str,
        conversation_context: Optional[Sequence[str]] = None,
    ) -> IntentClassification:
        """Classify ``user_input`` into an intent.

        ``conversation_context`` is a list of recent user/assistant message
        contents used to detect follow-ups.
        """
        if not isinstance(user_input, str) or not user_input.strip():
            return IntentClassification(
                CLARIFICATION_REQUIRED, 1.0,
                "Empty input.", is_action=False,
                requires_clarification=True,
            )

        text = user_input.strip()
        lower = text.lower()

        # 1. Casual conversation (short, social, no informational content).
        casual = self._match_casual(lower)
        if casual:
            return IntentClassification(
                CASUAL_CONVERSATION, casual[1],
                casual[0], is_action=False, requires_clarification=False,
                keywords_matched=casual[2],
            )

        # 2. Memory request.
        mem = self._match_patterns(lower, _MEMORY_FRAMES, "memory keyword")
        if mem:
            return IntentClassification(
                MEMORY_REQUEST, mem[1], mem[0],
                is_action=False, requires_clarification=False,
                keywords_matched=mem[2],
            )

        # 3. Follow-up question (references prior conversation).
        if conversation_context:
            fup = self._detect_follow_up(lower, conversation_context)
            if fup:
                return IntentClassification(
                    FOLLOW_UP_QUESTION, fup[1], fup[0],
                    is_action=False, requires_clarification=False,
                    keywords_matched=fup[2],
                )

        # 4. Advice / decision support.
        advice = self._match_patterns(lower, _ADVICE_FRAMES, "advice keyword")
        if advice:
            return IntentClassification(
                ADVICE_DECISION_SUPPORT, advice[1], advice[0],
                is_action=False, requires_clarification=False,
                keywords_matched=advice[2],
            )

        # 5. Research request.
        research = self._match_patterns(lower, _RESEARCH_FRAMES, "research keyword")
        if research:
            return IntentClassification(
                RESEARCH_REQUEST, research[1], research[0],
                is_action=False, requires_clarification=False,
                keywords_matched=research[2],
            )

        # 6. Task / mission request.
        task = self._match_patterns(lower, _TASK_FRAMES, "task keyword")
        if task:
            return IntentClassification(
                TASK_MISSION_REQUEST, task[1], task[0],
                is_action=False, requires_clarification=False,
                keywords_matched=task[2],
            )

        # 7. Direct tool / skill request (action intent).
        action = self._match_direct_action(lower)
        if action:
            reasoning, confidence, keywords, is_action, needs_clarification = action
            if not is_action:
                # Discussion- or advice-framed: not an execution request.
                if any(frame in lower for frame in _ADVICE_FRAMES):
                    return IntentClassification(
                        ADVICE_DECISION_SUPPORT, confidence, reasoning,
                        is_action=False, requires_clarification=False,
                        keywords_matched=keywords,
                    )
                return IntentClassification(
                    CASUAL_CONVERSATION, confidence, reasoning,
                    is_action=False, requires_clarification=False,
                    keywords_matched=keywords,
                )
            return IntentClassification(
                TOOL_SKILL_REQUEST, confidence, reasoning,
                is_action=True, requires_clarification=needs_clarification,
                keywords_matched=keywords,
            )

        # 8. General question (question words, informational).
        if self._is_question(lower):
            return IntentClassification(
                GENERAL_QUESTION, 0.6,
                "Question-form informational request.",
                is_action=False, requires_clarification=False,
            )

        # 9. Default: casual conversation / statement.
        return IntentClassification(
            CASUAL_CONVERSATION, 0.5,
            "No specific intent pattern matched; treating as conversation.",
            is_action=False, requires_clarification=False,
        )

    # -- rule matchers -------------------------------------------------------

    def _match_casual(self, lower: str) -> Optional[tuple]:
        """Match casual conversation. Returns (reasoning, confidence, keywords) or None."""
        casual_words = {
            "hi", "hello", "hey", "good morning", "good afternoon",
            "good evening", "thanks", "thank you", "bye", "goodbye",
            "how are you", "what's up", "sup", "yo", "hi there",
        }
        matched = []
        for w in casual_words:
            if " " in w:
                # Multi-word phrase: substring match.
                if w in lower:
                    matched.append(w)
            else:
                # Single word: word-boundary match to avoid false positives
                # (e.g. "hi" inside "which" or "this").
                if re.search(rf"\b{re.escape(w)}\b", lower):
                    matched.append(w)
        if matched:
            # Short messages with only casual words are casual conversation.
            if len(lower.split()) <= 6:
                return ("Casual social greeting or acknowledgement.", 0.9, matched)
        return None

    def _match_patterns(
        self, lower: str, frames: set, label: str
    ) -> Optional[tuple]:
        matched = [f for f in frames if f in lower]
        if not matched:
            return None
        confidence = min(0.5 + 0.1 * len(matched), 0.95)
        return (
            f"Matched {label}(s): {', '.join(matched)}.",
            confidence,
            matched,
        )

    def _match_direct_action(self, lower: str) -> Optional[tuple]:
        """Match direct action verbs.

        Returns (reasoning, confidence, keywords, is_action, needs_clarification)
        or None when no action verb is present.
        """
        matched_verbs = [v for v in _DIRECT_ACTION_VERBS if re.search(rf"\b{v}\b", lower)]
        if not matched_verbs:
            return None

        # Check for discussion framing (user talking about, not instructing).
        if any(frame in lower for frame in _DISCUSSION_FRAMES):
            return (
                "Action verb present but framed as discussion/consideration.",
                0.4, matched_verbs, False, False,
            )

        # Check for advice framing.
        if any(frame in lower for frame in _ADVICE_FRAMES):
            return (
                "Action verb present but framed as advice-seeking.",
                0.4, matched_verbs, False, False,
            )

        # Direct action: the user wants something done now.
        has_target = bool(re.search(
            r"\b(notepad|calculator|paint|file|email|message|document|laptop|phone|app)\b", lower
        ))
        needs_clarification = not has_target

        return (
            f"Direct action verb(s): {', '.join(matched_verbs)}.",
            0.8, matched_verbs, True, needs_clarification,
        )

    def _detect_follow_up(
        self, lower: str, context: Sequence[str]
    ) -> Optional[tuple]:
        """Detect follow-up references to prior conversation."""
        reference_words = {
            "it", "that", "this", "those", "these", "one", "ones",
            "the other", "another", "the first", "the second",
            "what about", "and", "but", "also", "too", "again",
        }
        matched = [w for w in reference_words if re.search(rf"\b{re.escape(w)}\b", lower)]
        if not matched:
            # Check for follow-up question patterns (question + reference to prior topic).
            question_words = {"what", "which", "who", "where", "when", "why", "how"}
            if any(w in lower for w in question_words):
                # If recent context exists and the question is short, likely a follow-up.
                if context and len(lower.split()) <= 8:
                    return (
                        "Short question with recent conversation context suggests follow-up.",
                        0.6, [],
                    )
            return None

        confidence = min(0.5 + 0.1 * len(matched), 0.9)
        return (
            f"Reference word(s) in conversation context: {', '.join(matched)}.",
            confidence,
            matched,
        )

    def _is_question(self, lower: str) -> bool:
        question_starts = {
            "what", "who", "when", "where", "why", "how", "which",
            "can", "could", "would", "should", "do", "does", "did",
            "is", "are", "was", "were", "will", "has", "have",
        }
        first_word = lower.split()[0] if lower.split() else ""
        if first_word in question_starts:
            return True
        if "?" in lower:
            return True
        return False


def classify_intent(
    user_input: str,
    provider: Optional[Any] = None,
    conversation_context: Optional[Sequence[str]] = None,
) -> IntentClassification:
    """Convenience function: classify a user message into an intent."""
    classifier = IntentClassifier(provider=provider)
    return classifier.classify(user_input, conversation_context=conversation_context)
