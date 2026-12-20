"""Unified AETHRON Core orchestrator.

The orchestrator is the single intelligence entry point for AETHRON. It owns
identity, personality, context, memory, task state, safety policy, and
conversation state, and delegates only text generation to a replaceable
:class:`AIProvider`.

Switching providers does not change AETHRON's identity, memory, conversation
state, or capabilities because those live here, not in the provider.
"""

from __future__ import annotations

import re
from typing import Any, List, Optional

from core.intelligence.clarification import ClarificationHandler
from core.intelligence.context import ContextAssembler
from core.intelligence.conversation_state import ConversationState
from core.intelligence.identity import (
    AethronIdentity,
    DEFAULT_IDENTITY,
    EXTRACTION_PROMPT,
    is_greeting,
    greeting_response,
)
from core.intelligence.intent import (
    IntentClassifier,
    classify_intent,
    RESEARCH_REQUEST,
    TOOL_SKILL_REQUEST,
)
from core.intelligence.providers.base import (
    AIMessage,
    AIProvider,
    AIProviderCapability,
    ProviderCapabilityError,
    ProviderError,
    ProviderUnavailableError,
)
from core.intelligence.references import ReferenceResolver
from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy

# Memory store is the persistent SQLite layer. Imported here (not in the
# provider) so memory remains owned by AETHRON Core.
from core.memory import memory_store  # noqa: E402  (module-level import is fine)

# Research capability (Phase 2.9).
from core.research.research_engine import ResearchEngine  # noqa: E402
from core.research.search_provider import DuckDuckGoSearchProvider  # noqa: E402


class AethronOrchestrator:
    """Central intelligence orchestrator for AETHRON Core."""

    def __init__(
        self,
        provider: Optional[AIProvider] = None,
        identity: Optional[AethronIdentity] = None,
        safety: Optional[SafetyPolicy] = None,
    ) -> None:
        self.provider = provider
        self.identity = identity or DEFAULT_IDENTITY
        self.safety = safety or DEFAULT_SAFETY_POLICY
        self.context = ContextAssembler(identity=self.identity, memory_store=memory_store)
        self.conversation = ConversationState()
        self._intent_classifier = IntentClassifier()
        self._reference_resolver = ReferenceResolver(self.conversation)
        self._clarification_handler = ClarificationHandler(safety=self.safety)
        self._last_response: Optional[str] = None
        self._search_provider = DuckDuckGoSearchProvider()
        self._research_engine = ResearchEngine(
            search_provider=self._search_provider,
            ai_provider=None,  # Set lazily when provider is resolved.
        )
        self._last_research_sources: List[dict] = []

    # -- provider resolution ---------------------------------------------

    def _resolve_provider(self) -> AIProvider:
        if self.provider is not None:
            return self.provider
        # Lazy import keeps core importable without a live Ollama server and
        # avoids a module-load cycle with providers.ollama -> brain.
        from core.intelligence.providers import get_default_provider

        return get_default_provider()

    def set_provider(self, provider: AIProvider) -> None:
        """Swap the active provider without rebuilding the Core.

        Identity, memory, conversation state, context, safety policy, and
        mission state are untouched; only the text-generation delegate
        changes. Passing ``None`` restores lazy resolution of the configured
        default provider.
        """
        if provider is not None and not isinstance(provider, AIProvider):
            raise TypeError("provider must be an instance of AIProvider.")
        self.provider = provider

    # -- public API ------------------------------------------------------

    def process(self, user_message: str) -> str:
        """Process a user message end-to-end and return AETHRON's response.

        Steps:
          1. Validate input.
          2. Handle greetings deterministically (no model call).
          3. Check provider availability.
          4. Hydrate conversation state from recent history.
          5. Classify intent and resolve references.
          6. Request clarification when the request is ambiguous.
          7. Assemble context (identity + summaries + memories + history +
             resolved references).
          8. Ask the provider for a completion.
          9. Persist the interaction.
          10. Extract durable memories if the provider supports it.
        """
        if not isinstance(user_message, str) or not user_message.strip():
            return "I didn't catch that. Could you say that again?"

        user_message = user_message.strip()

        # Simple greetings are answered without involving the model so
        # identity and personality stay deterministic and cheap.
        if is_greeting(user_message):
            response = greeting_response()
            self._record_interaction(user_message, response)
            self.conversation.record_assistant(response)
            return response

        provider = self._resolve_provider()

        if not provider.is_available():
            return (
                "I cannot connect to my intelligence engine. "
                "Please check that the local model service is running."
            )

        # Hydrate conversation state from recent persistent history so that
        # intent classification and reference resolution can see prior turns.
        recent = self.get_recent_messages(limit=self.conversation.history_limit)
        self.conversation.load_from_messages(recent)

        # Classify intent using recent conversation context.
        recent_contents = [m["content"] for m in recent]
        intent = self._intent_classifier.classify(
            user_message, conversation_context=recent_contents
        )

        # Resolve references against conversation context.
        reference = self._reference_resolver.resolve(user_message)

        # Evaluate whether clarification is needed before proceeding.
        clarification = self._clarification_handler.evaluate(
            intent=intent,
            reference=reference,
        )
        if clarification.needs_clarification:
            return clarification.question

        # Research requests (Phase 2.9): route through the research engine
        # instead of the normal chat flow. Research is read-only and
        # provider-independent; the AI provider is used only for synthesis.
        if intent.intent == RESEARCH_REQUEST:
            return self._handle_research_request(
                user_message, recent_contents, provider
            )

        # Build extra conversational context from resolved references.
        extra_context = None
        if reference and reference.resolved:
            extra_context = (
                f"The user's reference was resolved to '{reference.resolved}' "
                f"(confidence {reference.confidence:.0%}). "
                "Use this to understand what the user is referring to."
            )

        # Assemble context: identity (system prompt), summaries, memories,
        # recent conversation history, and resolved reference context.
        messages = self.context.assemble(
            user_message, extra_context=extra_context
        )

        try:
            ai_response = provider.chat(messages)
        except ProviderUnavailableError as error:
            return f"I cannot connect to my intelligence engine: {error}"
        except ProviderError as error:
            return f"I encountered a problem with my intelligence engine: {error}"
        except Exception as error:  # pragma: no cover - defensive
            return f"I encountered a problem processing that request: {error}"

        content = (ai_response.content or "").strip()
        if not content:
            return "I couldn't formulate a response. Please ask me again."

        # Persist the interaction in AETHRON's own memory (not the provider's).
        self._record_interaction(user_message, content)

        # Keep in-memory conversation state in sync for subsequent turns.
        self.conversation.record_user(user_message)
        self.conversation.record_assistant(content)

        # Extract durable user-stated facts if the provider supports it.
        try:
            if AIProviderCapability.MEMORY_EXTRACTION in provider.capabilities:
                provider.extract_memories(user_message)
        except ProviderCapabilityError:
            # Provider cannot extract memories; conversation continues.
            pass
        except Exception:
            # Memory extraction must never break the main conversation.
            pass

        self._last_response = content
        return content

    # -- research handling (Phase 2.9) ------------------------------------

    def _handle_research_request(
        self,
        user_message: str,
        recent_contents: List[str],
        provider: AIProvider,
    ) -> str:
        """Handle a research request through the research engine.

        Research is read-only. The AI provider is used only for synthesis
        and interpretation — never for search. Retrieved web content is
        treated as untrusted source material.
        """
        # Wire the active provider into the research engine for synthesis.
        self._research_engine.ai_provider = provider

        # Detect source references in follow-up questions (e.g. "the second source").
        source_ref_idx = self._resolve_source_reference(user_message)
        source_context = self._source_reference_context()

        # Build conversation context that includes source references when relevant.
        research_context = list(recent_contents)
        if source_context:
            research_context.append(source_context)
        if source_ref_idx is not None:
            info = self._last_research_sources[source_ref_idx]
            research_context.append(
                f"User is asking about source [{source_ref_idx + 1}]: "
                f"{info['title']} ({info['url']})"
            )

        try:
            result = self._research_engine.research(
                user_message, conversation_context=research_context
            )
        except Exception as error:  # pragma: no cover - defensive
            return (
                "I encountered a problem while researching that topic. "
                f"Error: {error}"
            )

        # Store research source metadata for follow-up conversation support.
        self._last_research_sources = self._research_engine.get_all_source_info()

        # Persist the interaction.
        try:
            memory_store.save_message("user", user_message.strip())
            memory_store.save_message(
                "assistant", result.summary[:2000]
            )
        except Exception:
            pass

        # Update conversation state.
        self.conversation.record_user(user_message)
        self.conversation.record_assistant(result.summary)

        # Format the response with sources and limitations.
        response_parts: List[str] = [result.summary]

        if result.findings:
            response_parts.append("\nKey findings:")
            for finding in result.findings[:5]:
                response_parts.append(f"- {finding}")

        if result.citations_section():
            response_parts.append(result.citations_section())

        if result.conflicting_evidence:
            response_parts.append(
                "\nConflicting evidence:\n- "
                + "\n- ".join(result.conflicting_evidence[:3])
            )

        if result.missing_information:
            response_parts.append(
                "\nMissing information:\n- "
                + "\n- ".join(result.missing_information[:3])
            )

        if result.limitations:
            response_parts.append(
                "\nLimitations:\n- " + "\n- ".join(result.limitations[:3])
            )

        if result.status != "completed":
            response_parts.append(
                f"\nResearch status: {result.status}."
            )

        self._last_response = "\n".join(response_parts)
        return self._last_response

    # -- research follow-up support ---------------------------------------

    def _source_reference_context(self) -> Optional[str]:
        """Build a source reference context string for follow-up questions.

        Returns a short description of the last research sources, or None
        if no research has been performed yet. This helps the model
        understand references like "the second source" or "source 3".
        """
        if not self._last_research_sources:
            return None
        lines = ["Previous research sources:"]
        for info in self._last_research_sources:
            status = "retrieved" if info["successful"] else f"failed ({info['status_code']})"
            lines.append(
                f"[{info['index'] + 1}] {info['title']} — {info['url']} [{status}]"
            )
        return "\n".join(lines)

    def _resolve_source_reference(self, user_input: str) -> Optional[int]:
        """Resolve a source reference like 'the second source' to an index.

        Returns the 0-based source index, or None if no source reference
        is detected or it cannot be resolved.
        """
        if not self._last_research_sources:
            return None

        lower = user_input.lower()

        # Ordinal references: "the second source", "source 3", etc.
        ordinal_map = {
            "first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4,
            "sixth": 5, "seventh": 6, "eighth": 7, "ninth": 8, "tenth": 9,
        }
        for word, idx in ordinal_map.items():
            if idx < len(self._last_research_sources) and re.search(
                rf"\bthe\s+{word}\s+(?:source|one)\b", lower
            ):
                return idx

        # Explicit number: "source 3", "source #2"
        match = re.search(r"\bsource\s+(?:#)?(\d+)\b", lower)
        if match:
            idx = int(match.group(1)) - 1
            if 0 <= idx < len(self._last_research_sources):
                return idx

        return None

    # -- safety / tool gating -------------------------------------------

    def check_tool_execution(
        self,
        action: str,
        user_approved: bool = False,
        context: Optional[dict] = None,
    ) -> dict:
        """Ask the safety policy whether ``action`` may be executed."""
        return self.safety.validate_tool_execution(action, user_approved, context)

    # -- persistence helpers ---------------------------------------------

    def _record_interaction(self, user_message: str, assistant_response: str) -> None:
        try:
            memory_store.save_message("user", user_message.strip())
            memory_store.save_message(
                "assistant", assistant_response.strip()
            )
        except Exception:
            # Persistence failure must not block a response.
            pass

    def get_recent_messages(self, limit: int = 12) -> List[dict]:
        try:
            return list(memory_store.get_recent_messages(limit=limit) or [])
        except Exception:
            return []

    def get_relevant_memories(self, query: str, limit: int = 7) -> List[dict]:
        try:
            return list(memory_store.get_relevant_memories(query, limit=limit) or [])
        except Exception:
            return []

    def __repr__(self) -> str:
        provider_name = self.provider.name if self.provider else "default"
        return f"AethronOrchestrator(provider={provider_name!r})"


# Module-level default orchestrator used by the backward-compatible
# ``ask_aethron()`` shim and by interfaces that do not inject a provider.
_DEFAULT_ORCHESTRATOR: Optional[AethronOrchestrator] = None


def get_default_orchestrator() -> AethronOrchestrator:
    """Return the module-level default orchestrator (Ollama by default)."""
    global _DEFAULT_ORCHESTRATOR
    if _DEFAULT_ORCHESTRATOR is None:
        _DEFAULT_ORCHESTRATOR = AethronOrchestrator()
    return _DEFAULT_ORCHESTRATOR
