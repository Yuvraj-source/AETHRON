"""Unit tests for the AethronOrchestrator (AETHRON Core).

Providers and the memory store are mocked so no Ollama server or SQLite
database is required.
"""

from unittest.mock import patch

import unittest

from core.intelligence.identity import DEFAULT_IDENTITY, greeting_response
from core.intelligence.orchestrator import AethronOrchestrator, get_default_orchestrator
from core.intelligence.providers.base import (
    AIMessage,
    AIResponse,
    AIProvider,
    AIProviderCapability,
    ProviderError,
    ProviderUnavailableError,
)


class _TestProvider(AIProvider):
    """Provider that captures messages and returns a configurable response."""

    def __init__(self, model="test-model", response="provider answer", fail=False,
                 unavailable=False):
        super().__init__(model=model)
        self.calls = []
        self.response = response
        self.fail = fail
        self.unavailable = unavailable
        self.extractions = []

    @property
    def name(self) -> str:
        return "test"

    @property
    def capabilities(self):
        return {
            AIProviderCapability.CHAT,
            AIProviderCapability.MEMORY_EXTRACTION,
            AIProviderCapability.JSON_OUTPUT,
        }

    def is_available(self) -> bool:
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


class OrchestratorInitTests(unittest.TestCase):
    """Orchestrator construction and default provider resolution."""

    def test_accepts_injected_provider(self):
        provider = _TestProvider()
        orch = AethronOrchestrator(provider=provider)
        self.assertIs(orch.provider, provider)

    def test_default_orchestrator_singleton(self):
        a = get_default_orchestrator()
        b = get_default_orchestrator()
        self.assertIs(a, b)

    def test_identity_persisted(self):
        orch = AethronOrchestrator(identity=DEFAULT_IDENTITY)
        self.assertIs(orch.identity, DEFAULT_IDENTITY)


class OrchestratorProcessTests(unittest.TestCase):
    """End-to-end message processing through the Core."""

    def test_empty_input(self):
        orch = AethronOrchestrator(provider=_TestProvider())
        self.assertEqual(orch.process(""), "I didn't catch that. Could you say that again?")
        self.assertEqual(orch.process("   "), "I didn't catch that. Could you say that again?")

    def test_greeting_does_not_call_provider(self):
        provider = _TestProvider()
        orch = AethronOrchestrator(provider=provider)
        response = orch.process("hi")
        self.assertEqual(response, greeting_response())
        self.assertEqual(provider.calls, [])

    def test_returns_provider_response(self):
        provider = _TestProvider(response="Hello from Core")
        orch = AethronOrchestrator(provider=provider)
        response = orch.process("What is 2+2?")
        self.assertEqual(response, "Hello from Core")
        self.assertEqual(len(provider.calls), 1)

    def test_system_prompt_carries_identity(self):
        provider = _TestProvider()
        orch = AethronOrchestrator(provider=provider, identity=DEFAULT_IDENTITY)
        orch.process("test")
        system_message = provider.calls[0][0]
        self.assertEqual(system_message.role, "system")
        self.assertIn("AETHRON", system_message.content)
        self.assertIn("Yuvi", system_message.content)

    def test_user_message_is_last(self):
        provider = _TestProvider()
        orch = AethronOrchestrator(provider=provider)
        orch.process("my question")
        last = provider.calls[0][-1]
        self.assertEqual(last.role, "user")
        self.assertEqual(last.content, "my question")

    def test_interaction_persisted(self):
        provider = _TestProvider()
        orch = AethronOrchestrator(provider=provider)
        with patch.object(
            __import__("core.intelligence.orchestrator", fromlist=["memory_store"]).memory_store,
            "save_message",
        ) as mock_save:
            orch.process("remember this")
        self.assertEqual(mock_save.call_count, 2)
        roles = [call.args[0] for call in mock_save.call_args_list]
        self.assertEqual(roles, ["user", "assistant"])

    def test_memory_extraction_called(self):
        provider = _TestProvider()
        orch = AethronOrchestrator(provider=provider)
        orch.process("I like dark mode")
        self.assertIn("I like dark mode", provider.extractions)

    def test_provider_unavailable_returns_graceful_message(self):
        provider = _TestProvider(unavailable=True)
        orch = AethronOrchestrator(provider=provider)
        response = orch.process("hello there")
        self.assertIn("cannot connect", response.lower())

    def test_provider_error_returns_graceful_message(self):
        provider = _TestProvider(fail=True)
        orch = AethronOrchestrator(provider=provider)
        response = orch.process("hello there")
        self.assertIn("problem", response.lower())

    def test_provider_unavailable_error_mapped(self):
        provider = _TestProvider()
        provider.fail = False
        # Force chat to raise ProviderUnavailableError directly.
        original = provider.chat
        def raising(*a, **k):
            raise ProviderUnavailableError("down")
        provider.chat = raising
        orch = AethronOrchestrator(provider=provider)
        response = orch.process("x")
        self.assertIn("cannot connect", response.lower())

    def test_empty_provider_response(self):
        provider = _TestProvider(response="")
        orch = AethronOrchestrator(provider=provider)
        response = orch.process("x")
        self.assertIn("couldn't formulate", response.lower())


class OrchestratorSafetyTests(unittest.TestCase):
    """The Core gates tool execution through its safety policy."""

    def test_check_tool_execution_read_only(self):
        orch = AethronOrchestrator(provider=_TestProvider())
        result = orch.check_tool_execution("system_status")
        self.assertTrue(result["allowed"])

    def test_check_tool_execution_destructive_denied(self):
        orch = AethronOrchestrator(provider=_TestProvider())
        result = orch.check_tool_execution("app_close", user_approved=False)
        self.assertFalse(result["allowed"])

    def test_check_tool_execution_destructive_approved(self):
        orch = AethronOrchestrator(provider=_TestProvider())
        result = orch.check_tool_execution("app_close", user_approved=True)
        self.assertTrue(result["allowed"])


if __name__ == "__main__":
    unittest.main()
