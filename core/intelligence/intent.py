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
_TASK_FRAMES = (
    "plan a mission", "create a mission", "plan mission", "create mission",
    "plan a workflow", "create a workflow", "workflow to",
    "help me plan", "help me organize", "organize this task",
    "create a plan", "make a plan", "steps to",
    "plan", "mission", "task", "organize", "schedule",
)

# Phrases that look like task framing but are pure informational questions.
_INFORMATIONAL_HOW_TO = re.compile(
    r"^\s*how\s+(?:do\s+i|to|can\s+i)\b", re.IGNORECASE
)

# Multi-step sequential goal phrasing (e.g. "check the system, then prepare...").
_MULTI_STEP_GOAL_RE = re.compile(
    r"\b(?:first\b.*\bthen|check\b.*,\s*then|and\s+then\s+(?:prepare|plan|create|open|run|check))\b",
    re.IGNORECASE,
)

# Mission lifecycle commands (checked before follow-up detection so history
# containing "this"/"that"/"it" cannot hijack explicit mission control).
_MISSION_COMMAND_PATTERNS = (
    ("recover", re.compile(r"^(?:recover|restore)\s+(?:interrupted\s+)?missions?\b[?.!]*$", re.IGNORECASE)),
    ("list_active", re.compile(r"^(?:what|which|show|list)\s+(?:missions?\s+(?:are|is)\s+(?:running|active)|(?:running|active)\s+missions?)\b[?.!]*$", re.IGNORECASE)),
    ("list_attention", re.compile(r"^(?:what|which|show|list)\s+missions?\s+(?:need|needs|are\s+waiting|awaiting|blocked|paused)\b[?.!]*$", re.IGNORECASE)),
    ("list", re.compile(r"^(?:list|show|my)\s+missions?\b[?.!]*$", re.IGNORECASE)),
    ("why_blocked", re.compile(r"^why\s+is\s+(?:my|the|that)?\s*mission\s+(?:blocked|paused|waiting|stopped|failing|failed)\b[?.!]*$", re.IGNORECASE)),
    ("report", re.compile(r"^(?:mission\s+report|report\s+(?:on|for)\s+(?:my|the|that)?\s*mission)\b(?:\s+(.+?))?[?.!]*$", re.IGNORECASE)),
    ("status", re.compile(r"^(?:mission\s+status|(?:status|progress)\s+(?:of|for)\s+(?:my|the|that)?\s*mission|how\s+is\s+(?:my|the|that)\s*mission(?:\s+going)?)\b(?:\s+(.+?))?[?.!]*$", re.IGNORECASE)),
    ("approve_step", re.compile(r"^approve\s+step\s+(\d+)(?:\s+(?:for|of|in)\s+mission\s+(.+?))?[?.!]*$", re.IGNORECASE)),
    ("resume", re.compile(r"^(?:resume|continue)\s+(?:my\s+|the\s+|that\s+)?(?:paused\s+)?mission(?:\s+(.+?))?[?.!]*$", re.IGNORECASE)),
    ("start", re.compile(r"^(?:start|run|execute)\s+(?:my\s+|the\s+|that\s+)?mission(?:\s+(.+?))?[?.!]*$", re.IGNORECASE)),
    ("pause", re.compile(r"^pause\s+(?:my\s+|the\s+|that\s+)?mission(?:\s+(.+?))?[?.!]*$", re.IGNORECASE)),
    ("cancel", re.compile(r"^(?:cancel|abort|stop)\s+(?:my\s+|the\s+|that\s+)?mission(?:\s+(.+?))?[?.!]*$", re.IGNORECASE)),
    ("plan", re.compile(r"^(?:plan|create)\s+(?:a\s+)?mission(?:\s+to|\s+for)?\s+(.+)$", re.IGNORECASE)),
)


def detect_mission_command(user_input: str) -> Optional[dict]:
    """Detect an explicit mission lifecycle command.

    Returns ``{"action": ..., "target": ..., "step_position": ...}`` or
    ``None`` when the input is not a mission lifecycle command.
    """
    if not isinstance(user_input, str) or not user_input.strip():
        return None
    text = user_input.strip()
    for action, pattern in _MISSION_COMMAND_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        if action == "approve_step":
            return {
                "action": action,
                "step_position": int(match.group(1)),
                "target": (match.group(2) or "").strip() or None,
            }
        target = None
        if match.lastindex and match.lastindex >= 1:
            raw_target = (match.group(1) or "").strip()
            target = raw_target or None
        return {"action": action, "target": target, "step_position": None}
    return None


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

        # 3. Explicit mission lifecycle commands or strong goal/task framing
        # must not be hijacked by follow-up detection when context exists.
        if detect_mission_command(text) is not None:
            return IntentClassification(
                TASK_MISSION_REQUEST, 0.92,
                "Matched explicit mission lifecycle command.",
                is_action=False, requires_clarification=False,
                keywords_matched=["mission_command"],
            )

        strong_task = self._match_strong_task(lower)
        if strong_task:
            return IntentClassification(
                TASK_MISSION_REQUEST, strong_task[1], strong_task[0],
                is_action=False, requires_clarification=False,
                keywords_matched=strong_task[2],
            )

        # 4. Follow-up question (references prior conversation).
        if conversation_context:
            fup = self._detect_follow_up(lower, conversation_context)
            if fup:
                return IntentClassification(
                    FOLLOW_UP_QUESTION, fup[1], fup[0],
                    is_action=False, requires_clarification=False,
                    keywords_matched=fup[2],
                )

        # 5. Advice / decision support.
        advice = self._match_patterns(lower, _ADVICE_FRAMES, "advice keyword")
        if advice:
            return IntentClassification(
                ADVICE_DECISION_SUPPORT, advice[1], advice[0],
                is_action=False, requires_clarification=False,
                keywords_matched=advice[2],
            )

        # 6. Research request.
        research = self._match_patterns(lower, _RESEARCH_FRAMES, "research keyword")
        if research:
            return IntentClassification(
                RESEARCH_REQUEST, research[1], research[0],
                is_action=False, requires_clarification=False,
                keywords_matched=research[2],
            )

        # 7. Task / mission request (softer framing; skip pure "how do i" Qs).
        if not _INFORMATIONAL_HOW_TO.match(lower):
            task = self._match_patterns_word_boundary(
                lower, _TASK_FRAMES, "task keyword"
            )
            if task:
                return IntentClassification(
                    TASK_MISSION_REQUEST, task[1], task[0],
                    is_action=False, requires_clarification=False,
                    keywords_matched=task[2],
                )

        # 8. Direct tool / skill request (action intent).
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
        self, lower: str, frames: Sequence[str], label: str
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

    def _match_patterns_word_boundary(
        self, lower: str, frames: Sequence[str], label: str
    ) -> Optional[tuple]:
        matched = [
            f for f in frames
            if re.search(rf"\b{re.escape(f)}\b", lower)
        ]
        if not matched:
            return None
        confidence = min(0.5 + 0.1 * len(matched), 0.95)
        return (
            f"Matched {label}(s): {', '.join(matched)}.",
            confidence,
            matched,
        )

    def _match_strong_task(self, lower: str) -> Optional[tuple]:
        """Match unmistakable mission/workflow planning requests."""
        if _INFORMATIONAL_HOW_TO.match(lower):
            return None
        strong_phrases = (
            "plan a mission", "create a mission", "plan mission",
            "create mission", "plan a workflow", "create a workflow",
            "help me plan", "help me organize", "organize this task",
            "create a plan", "make a plan", "prepare the next steps",
        )
        matched = [p for p in strong_phrases if p in lower]
        if matched:
            return (
                f"Matched strong mission/goal phrase(s): {', '.join(matched)}.",
                0.88,
                matched,
            )
        if _MULTI_STEP_GOAL_RE.search(lower):
            return (
                "Matched multi-step goal phrasing.",
                0.82,
                ["multi_step_goal"],
            )
        return None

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
            r"\b(notepad|calculator|calc|paint|file|email|message|document|laptop|"
            r"phone|app|application|program|battery|wifi|volume|screenshot|screen|folder|"
            r"downloads|documents|desktop|pictures|youtube|github|google|wikipedia|chatgpt|"
            r"website|url|browser|chrome|firefox|edge|brave|opera|safari|"
            r"word|excel|powerpoint|power\s+point|ppt|pptx|onenote|outlook|acrobat|pdf|vlc|"
            r"presentation|spreadsheet|slideshow|video|media|"
            r"explorer|settings|task\s+manager|aethron|"
            r"system|status|time|date|memory|memories|mission)\b|"
            r"https?://|\b[a-z0-9\-]+\.(?:com|org|net|edu|gov|io|ai)\b",
            lower,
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
