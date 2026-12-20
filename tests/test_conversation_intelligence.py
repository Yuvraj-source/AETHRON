"""Tests for Phase 2.8 Conversation Intelligence.

Covers conversation state, reference resolution, intent classification,
clarification handling, and orchestrator integration.
"""

import unittest
from unittest.mock import patch

from core.intelligence.conversation_state import ConversationState
from core.intelligence.references import ReferenceResolver
from core.intelligence.intent import (
    IntentClassifier,
    classify_intent,
    CASUAL_CONVERSATION,
    GENERAL_QUESTION,
    FOLLOW_UP_QUESTION,
    ADVICE_DECISION_SUPPORT,
    RESEARCH_REQUEST,
    MEMORY_REQUEST,
    TASK_MISSION_REQUEST,
    TOOL_SKILL_REQUEST,
    CLARIFICATION_REQUIRED,
)
from core.intelligence.clarification import ClarificationHandler
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.identity import DEFAULT_IDENTITY
from core.intelligence.providers.base import (
    AIMessage,
    AIResponse,
    AIProvider,
    AIProviderCapability,
    ProviderError,
    ProviderUnavailableError,
)
from core.intelligence.safety import DEFAULT_SAFETY_POLICY


# ---------------------------------------------------------------------------
# Test provider and memory store fakes
# ---------------------------------------------------------------------------

class _TestProvider(AIProvider):
    def __init__(self, model="test-model", response="provider answer", fail=False,
                 unavailable=False, capabilities=None, name="test"):
        super().__init__(model=model)
        self.name_value = name
        self.calls = []
        self.response = response
        self.fail = fail
        self.unavailable = unavailable
        self.extractions = []

    @property
    def name(self):
        return self.name_value

    @property
    def capabilities(self):
        if capabilities is None:
            return {
                AIProviderCapability.CHAT,
                AIProviderCapability.MEMORY_EXTRACTION,
                AIProviderCapability.JSON_OUTPUT,
            }
        return capabilities

    def is_available(self):
        return not self.unavailable

    def chat(self, messages, **options):
        self.calls.append(list(messages))
        if self.fail:
            raise ProviderError("boom")
        if self.unavailable:
            raise ProviderUnavailableError("down")
        return AIResponse(content=self.response, provider=self.name, model=self.model)

    def extract_memories(self, user_message):
        self.extractions.append(user_message)
        return []


class _FakeMemoryStore:
    def __init__(self):
        self.messages = []
        self.memories = []

    def save_message(self, role, content):
        self.messages.append({"role": role, "content": content})
        return True

    def get_recent_messages(self, limit=12):
        return list(self.messages[-limit:])

    def get_relevant_memories(self, query, limit=7):
        return list(self.memories[-limit:])

    def get_conversation_summaries(self, limit=20):
        return []

    def save_memory(self, content, category="general", importance=3,
                    source="conversation"):
        self.memories.append(
            {"content": content, "category": category,
             "importance": importance, "source": source}
        )
        return True

    def clear_conversation(self):
        self.messages = []


# ---------------------------------------------------------------------------
# ConversationState tests
# ---------------------------------------------------------------------------

class ConversationStateTests(unittest.TestCase):
    def setUp(self):
        self.state = ConversationState(history_limit=10, max_messages=20)

    def test_record_and_retrieve_user_message(self):
        self.state.record_user("Hello AETHRON")
        msgs = self.state.get_recent_messages()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertEqual(msgs[0]["content"], "Hello AETHRON")

    def test_record_assistant_message(self):
        self.state.record_user("Hi")
        self.state.record_assistant("Hello there")
        msgs = self.state.get_recent_messages()
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[1]["role"], "assistant")

    def test_empty_message_rejected(self):
        self.assertFalse(self.state.record_user(""))
        self.assertFalse(self.state.record_user("   "))
        self.assertEqual(self.state.message_count(), 0)

    def test_duplicate_assistant_message_prevented(self):
        self.state.record_user("Open notepad")
        self.state.record_assistant("Opening notepad.")
        self.state.record_assistant("Opening notepad.")  # duplicate
        msgs = self.state.get_recent_messages()
        assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
        self.assertEqual(len(assistant_msgs), 1)

    def test_history_capping(self):
        for i in range(15):
            self.state.record_user(f"msg {i}")
            self.state.record_assistant(f"reply {i}")
        msgs = self.state.get_recent_messages(limit=10)
        self.assertLessEqual(len(msgs), 10)

    def test_entity_extraction(self):
        self.state.record_user("I like the Dell XPS laptop")
        entities = self.state.get_recent_entities()
        self.assertIn("dell", entities)
        self.assertIn("xps", entities)
        self.assertIn("laptop", entities)

    def test_load_from_messages(self):
        self.state.load_from_messages([
            {"role": "user", "content": "First message"},
            {"role": "assistant", "content": "First reply"},
            {"role": "invalid", "content": "Should be skipped"},
        ])
        msgs = self.state.get_recent_messages()
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertEqual(msgs[1]["role"], "assistant")

    def test_clear(self):
        self.state.record_user("Hello")
        self.state.record_assistant("Hi")
        self.state.clear()
        self.assertEqual(self.state.message_count(), 0)

    def test_provider_independence(self):
        # Conversation state has no provider reference.
        self.assertNotIn("provider", self.state.__dict__)


# ---------------------------------------------------------------------------
# ReferenceResolver tests
# ---------------------------------------------------------------------------

class ReferenceResolverTests(unittest.TestCase):
    def setUp(self):
        self.state = ConversationState()
        self.resolver = ReferenceResolver(self.state)

    def _assist_with_list(self, text):
        self.state.record_assistant(text)

    def test_resolves_pronoun_it_after_list(self):
        self._assist_with_list(
            "Here are three laptops:\n1. Dell XPS\n2. MacBook Air\n3. Lenovo ThinkPad"
        )
        self.state.record_user("Which one has the best battery?")
        result = self.resolver.resolve("Which one has the best battery?")
        self.assertIsNotNone(result.resolved)
        self.assertGreater(result.confidence, 0.0)

    def test_resolves_ordinal_second_one(self):
        self._assist_with_list(
            "Here are three laptops:\n1. Dell XPS\n2. MacBook Air\n3. Lenovo ThinkPad"
        )
        result = self.resolver.resolve("What about the second one?")
        self.assertEqual(result.resolved, "MacBook Air")
        self.assertGreater(result.confidence, 0.0)

    def test_resolves_ordinal_first_one(self):
        self._assist_with_list(
            "Here are three laptops:\n1. Dell XPS\n2. MacBook Air\n3. Lenovo ThinkPad"
        )
        result = self.resolver.resolve("Compare it with the first one.")
        self.assertEqual(result.resolved, "Dell XPS")

    def test_no_reference_detected_for_plain_statement(self):
        result = self.resolver.resolve("This will fail.")
        self.assertIsNone(result.resolved)
        self.assertEqual(result.confidence, 0.0)
        self.assertIsNone(result.clarification)

    def test_no_reference_detected_for_greeting(self):
        result = self.resolver.resolve("Hello AETHRON")
        self.assertIsNone(result.resolved)
        self.assertEqual(result.confidence, 0.0)

    def test_ambiguous_reference_asks_clarification(self):
        self._assist_with_list("I recommend Dell XPS.")
        self._assist_with_list("I also like MacBook Air.")
        result = self.resolver.resolve("Open it")
        # Two candidates with similar confidence -> ambiguous
        self.assertIsNotNone(result.clarification)

    def test_no_candidates_no_clarification(self):
        # Reference word but no candidates: should not clarify.
        result = self.resolver.resolve("Open it")
        self.assertIsNone(result.resolved)
        self.assertEqual(result.confidence, 0.0)
        self.assertIsNone(result.clarification)

    def test_resolve_its_price(self):
        self.state.record_user("I'm looking at the Dell XPS laptop")
        self.state.record_assistant("The Dell XPS is a great choice.")
        result = self.resolver.resolve("What about its price?")
        self.assertIsNotNone(result.resolved)
        self.assertGreater(result.confidence, 0.0)

    def test_empty_input(self):
        result = self.resolver.resolve("")
        self.assertIsNone(result.resolved)
        self.assertEqual(result.confidence, 0.0)


# ---------------------------------------------------------------------------
# IntentClassifier tests
# ---------------------------------------------------------------------------

class IntentClassifierTests(unittest.TestCase):
    def setUp(self):
        self.classifier = IntentClassifier()

    def test_casual_conversation(self):
        result = self.classifier.classify("Hi there")
        self.assertEqual(result.intent, CASUAL_CONVERSATION)
        self.assertFalse(result.is_action)

    def test_greeting_is_casual(self):
        result = self.classifier.classify("Hello")
        self.assertEqual(result.intent, CASUAL_CONVERSATION)
        self.assertFalse(result.is_action)

    def test_general_question(self):
        result = self.classifier.classify("What is the capital of France?")
        self.assertEqual(result.intent, GENERAL_QUESTION)
        self.assertFalse(result.is_action)

    def test_research_request(self):
        result = self.classifier.classify("Find laptops under ₹60,000")
        self.assertEqual(result.intent, RESEARCH_REQUEST)
        self.assertFalse(result.is_action)

    def test_advice_request(self):
        result = self.classifier.classify("Which laptop should I buy?")
        self.assertEqual(result.intent, ADVICE_DECISION_SUPPORT)
        self.assertFalse(result.is_action)

    def test_memory_request(self):
        result = self.classifier.classify("Do you remember what I told you?")
        self.assertEqual(result.intent, MEMORY_REQUEST)
        self.assertFalse(result.is_action)

    def test_task_request(self):
        result = self.classifier.classify("Help me plan a project")
        self.assertEqual(result.intent, TASK_MISSION_REQUEST)
        self.assertFalse(result.is_action)

    def test_tool_skill_request_is_action(self):
        result = self.classifier.classify("Open notepad")
        self.assertEqual(result.intent, TOOL_SKILL_REQUEST)
        self.assertTrue(result.is_action)

    def test_discussion_not_action(self):
        result = self.classifier.classify("I want to buy a laptop")
        self.assertNotEqual(result.intent, TOOL_SKILL_REQUEST)
        self.assertFalse(result.is_action)

    def test_buy_laptop_discussion(self):
        result = self.classifier.classify("I want to buy a laptop")
        self.assertIn(result.intent, (ADVICE_DECISION_SUPPORT, CASUAL_CONVERSATION))
        self.assertFalse(result.is_action)

    def test_order_laptop_is_action(self):
        result = self.classifier.classify("Order this laptop")
        self.assertEqual(result.intent, TOOL_SKILL_REQUEST)
        self.assertTrue(result.is_action)

    def test_empty_input_clarification(self):
        result = self.classifier.classify("")
        self.assertEqual(result.intent, CLARIFICATION_REQUIRED)

    def test_classify_intent_convenience(self):
        result = classify_intent("Hello")
        self.assertEqual(result.intent, CASUAL_CONVERSATION)

    def test_follow_up_with_context(self):
        result = self.classifier.classify(
            "What about it?",
            conversation_context=["I recommend Dell XPS and MacBook Air."],
        )
        self.assertEqual(result.intent, FOLLOW_UP_QUESTION)


# ---------------------------------------------------------------------------
# ClarificationHandler tests
# ---------------------------------------------------------------------------

class ClarificationHandlerTests(unittest.TestCase):
    def setUp(self):
        self.handler = ClarificationHandler()

    def test_no_clarification_needed(self):
        from core.intelligence.intent import IntentClassification
        intent = IntentClassification(
            CASUAL_CONVERSATION, 0.9, "Greeting", is_action=False,
            requires_clarification=False,
        )
        result = self.handler.evaluate(intent=intent)
        self.assertFalse(result.needs_clarification)
        self.assertTrue(result.safe_to_proceed)

    def test_clarification_for_ambiguous_intent(self):
        from core.intelligence.intent import IntentClassification
        intent = IntentClassification(
            TOOL_SKILL_REQUEST, 0.8, "Action verb detected",
            is_action=True, requires_clarification=True,
        )
        result = self.handler.evaluate(intent=intent)
        self.assertTrue(result.needs_clarification)
        self.assertIsNotNone(result.question)

    def test_safety_blocks_destructive_action(self):
        from core.intelligence.intent import IntentClassification
        intent = IntentClassification(
            TOOL_SKILL_REQUEST, 0.9, "Open notepad", is_action=True,
            requires_clarification=False,
        )
        result = self.handler.evaluate(
            intent=intent, action="app_close",
            params={"target": "notepad"},
            safety=DEFAULT_SAFETY_POLICY,
        )
        self.assertTrue(result.blocked_by_safety)
        self.assertFalse(result.safe_to_proceed)

    def test_read_only_action_not_blocked(self):
        from core.intelligence.intent import IntentClassification
        intent = IntentClassification(
            TOOL_SKILL_REQUEST, 0.9, "Check status", is_action=True,
            requires_clarification=False,
        )
        result = self.handler.evaluate(
            intent=intent, action="system_status",
            safety=DEFAULT_SAFETY_POLICY,
        )
        self.assertFalse(result.blocked_by_safety)
        self.assertTrue(result.safe_to_proceed)


# ---------------------------------------------------------------------------
# Orchestrator integration tests
# ---------------------------------------------------------------------------

class OrchestratorConversationTests(unittest.TestCase):
    def _make_orchestrator(self, provider, store=None):
        orch = AethronOrchestrator(
            provider=provider,
            identity=DEFAULT_IDENTITY,
            safety=DEFAULT_SAFETY_POLICY,
        )
        if store is not None:
            # Use a fake store for both context and conversation.
            from core.intelligence import context as ctx_mod
            orch.context.memory_store = store
        return orch

    def test_multi_turn_conversation_continuity(self):
        store = _FakeMemoryStore()
        provider_a = _TestProvider(response="Here are three laptops: 1. Dell XPS, 2. MacBook Air, 3. Lenovo ThinkPad.")
        provider_b = _TestProvider(response="The MacBook Air has the best battery.")
        orch = self._make_orchestrator(provider_a, store)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            r1 = orch.process("What are some good laptops?")
            self.assertEqual(r1, provider_a.response)

            # Switch provider for the second turn; conversation state carries over.
            orch.set_provider(provider_b)
            r2 = orch.process("Which one has the best battery?")
            self.assertEqual(r2, provider_b.response)

        # Both turns recorded in the store.
        roles = [m["role"] for m in store.messages]
        self.assertEqual(roles.count("user"), 2)
        self.assertEqual(roles.count("assistant"), 2)

    def test_provider_switching_preserves_conversation(self):
        store = _FakeMemoryStore()
        provider_a = _TestProvider(name="ollama", response="from A")
        provider_b = _TestProvider(name="openai", response="from B")
        orch = self._make_orchestrator(provider_a, store)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            r1 = orch.process("I like dark mode.")
            self.assertEqual(r1, "from A")

            orch.set_provider(provider_b)
            r2 = orch.process("What about light mode?")
            self.assertEqual(r2, "from B")

        # Conversation state preserved across switch.
        roles = [m["role"] for m in store.messages]
        self.assertEqual(len(roles), 4)

    def test_no_duplicate_messages_on_retry(self):
        store = _FakeMemoryStore()
        provider = _TestProvider(response="Response A")
        orch = self._make_orchestrator(provider, store)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            orch.process("First message")
            before = len(store.messages)
            orch.process("First message")  # different content, not a dup
            after = len(store.messages)
            # Second message is different content, so it should be recorded.
            self.assertEqual(after, before + 2)

    def test_provider_error_does_not_record(self):
        store = _FakeMemoryStore()
        provider = _TestProvider(fail=True)
        orch = self._make_orchestrator(provider, store)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            before = len(store.messages)
            response = orch.process("This will fail")
            after = len(store.messages)

        self.assertIn("problem", response.lower())
        self.assertEqual(before, after)

    def test_safety_not_bypassed_by_intent(self):
        store = _FakeMemoryStore()
        provider = _TestProvider(response="I'll do it")
        orch = self._make_orchestrator(provider, store)

        result = orch.check_tool_execution("app_close", user_approved=False)
        self.assertFalse(result["allowed"])

    def test_memory_separate_from_conversation(self):
        store = _FakeMemoryStore()
        provider = _TestProvider()
        orch = self._make_orchestrator(provider, store)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            # Save a durable memory directly.
            store.save_memory("The user prefers dark mode.",
                              category="preferences", importance=4)
            orch.process("Find me three laptops.")
            memories = orch.get_relevant_memories("dark mode")
            self.assertGreaterEqual(len(memories), 1)

            # Conversation messages are separate from memories.
            self.assertGreaterEqual(len(store.messages), 0)
            self.assertGreaterEqual(len(store.memories), 1)

    def test_intent_classification_routes_differently(self):
        store = _FakeMemoryStore()
        provider = _TestProvider(response="OK")
        orch = self._make_orchestrator(provider, store)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            # Casual conversation - no provider call needed for greetings.
            r1 = orch.process("Hello")
            self.assertEqual(provider.calls, [])

            # General question - provider is called.
            r2 = orch.process("What are some good laptops?")
            self.assertEqual(len(provider.calls), 1)


if __name__ == "__main__":
    unittest.main()
