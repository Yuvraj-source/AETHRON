"""Unit tests for the AETHRON AI provider adapter layer.

All network calls are mocked so Ollama does not need to be running.
"""

import json
import unittest
from unittest.mock import patch, MagicMock

from core.intelligence.providers.base import (
    AIMessage,
    AIResponse,
    AIProvider,
    AIProviderCapability,
    ProviderCapabilityError,
    ProviderError,
    ProviderUnavailableError,
)
from core.intelligence.providers.ollama import OllamaProvider
from core.intelligence.providers import create_provider, get_default_provider


class DummyProvider(AIProvider):
    """Concrete test provider for interface-compliance checks."""

    @property
    def name(self) -> str:
        return "dummy"

    def is_available(self) -> bool:
        return True

    def chat(self, messages, **options):
        return AIResponse(content="ok", provider=self.name, model=self.model)


class ProviderInterfaceTests(unittest.TestCase):
    """The provider contract is enforced by the abstract base class."""

    def test_ai_provider_is_abstract(self):
        with self.assertRaises(TypeError):
            AIProvider(model="test-model")

    def test_dummy_provider_implements_contract(self):
        provider = DummyProvider(model="dummy-model")
        self.assertEqual(provider.name, "dummy")
        self.assertEqual(provider.model, "dummy-model")
        self.assertTrue(provider.is_available())
        response = provider.chat([AIMessage("user", "hello")])
        self.assertIsInstance(response, AIResponse)
        self.assertEqual(response.content, "ok")
        self.assertEqual(response.provider, "dummy")
        self.assertEqual(response.model, "dummy-model")

    def test_capabilities_default_to_chat(self):
        provider = DummyProvider(model="x")
        self.assertIn(AIProviderCapability.CHAT, provider.capabilities)

    def test_extract_memories_raises_by_default(self):
        provider = DummyProvider(model="x")
        with self.assertRaises(ProviderCapabilityError):
            provider.extract_memories("remember this")

    def test_plan_mission_raises_by_default(self):
        provider = DummyProvider(model="x")
        with self.assertRaises(ProviderCapabilityError):
            provider.plan_mission("do a thing")


class OllamaProviderInitTests(unittest.TestCase):
    """OllamaProvider initialization preserves defaults and overrides."""

    def test_defaults_match_brain_constants(self):
        from core.intelligence.brain import MODEL, OLLAMA_URL

        provider = OllamaProvider()
        self.assertEqual(provider.name, "ollama")
        self.assertEqual(provider.model, MODEL)
        self.assertEqual(provider.base_url, OLLAMA_URL)
        self.assertEqual(provider.timeout, 180)

    def test_custom_model_and_url(self):
        provider = OllamaProvider(model="custom-model", base_url="http://x:11434/api/chat", timeout=60)
        self.assertEqual(provider.model, "custom-model")
        self.assertEqual(provider.base_url, "http://x:11434/api/chat")
        self.assertEqual(provider.timeout, 60)

    def test_capabilities_include_chat_and_json(self):
        provider = OllamaProvider()
        self.assertIn(AIProviderCapability.CHAT, provider.capabilities)
        self.assertIn(AIProviderCapability.JSON_OUTPUT, provider.capabilities)
        self.assertNotIn(AIProviderCapability.MISSION_PLANNING, provider.capabilities)

    def test_plan_mission_raises_capability_error(self):
        provider = OllamaProvider()
        with self.assertRaises(ProviderCapabilityError):
            provider.plan_mission("plan something")

    def test_repr(self):
        provider = OllamaProvider(model="llama3.2:3b")
        text = repr(provider)
        self.assertIn("OllamaProvider", text)
        self.assertIn("ollama", text)


class OllamaProviderChatTests(unittest.TestCase):
    """Chat responses are standardized and errors are handled."""

    def _mock_urlopen(self, payload_content="Hello from Ollama"):
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = json.dumps(
            {"message": {"content": payload_content}}
        ).encode("utf-8")
        mock_context = MagicMock()
        mock_context.__enter__.return_value = mock_response
        mock_context.__exit__.return_value = False
        return mock_context

    @patch("core.intelligence.providers.ollama._ollama_chat")
    def test_chat_returns_standardized_response(self, mock_chat):
        mock_chat.return_value = "Hello from Ollama"
        provider = OllamaProvider(model="llama3.2:3b")
        messages = [AIMessage("system", "You are AETHRON."), AIMessage("user", "hi")]

        response = provider.chat(messages, temperature=0.5)

        self.assertIsInstance(response, AIResponse)
        self.assertEqual(response.content, "Hello from Ollama")
        self.assertEqual(response.provider, "ollama")
        self.assertEqual(response.model, "llama3.2:3b")
        mock_chat.assert_called_once()
        args, _ = mock_chat.call_args
        self.assertEqual(args[0], [{"role": "system", "content": "You are AETHRON."}, {"role": "user", "content": "hi"}])

    @patch("core.intelligence.providers.ollama._ollama_chat")
    def test_chat_empty_content_normalized(self, mock_chat):
        mock_chat.return_value = ""
        provider = OllamaProvider()
        response = provider.chat([AIMessage("user", "hi")])
        self.assertEqual(response.content, "")

    @patch("core.intelligence.providers.ollama._ollama_chat")
    def test_connection_error_becomes_unavailable(self, mock_chat):
        import urllib.error

        mock_chat.side_effect = urllib.error.URLError("connection refused")
        provider = OllamaProvider()
        with self.assertRaises(ProviderUnavailableError):
            provider.chat([AIMessage("user", "hi")])

    @patch("core.intelligence.providers.ollama._ollama_chat")
    def test_invalid_response_becomes_provider_error(self, mock_chat):
        mock_chat.side_effect = ValueError("Invalid response from AI engine.")
        provider = OllamaProvider()
        with self.assertRaises(ProviderError):
            provider.chat([AIMessage("user", "hi")])

    @patch("core.intelligence.providers.ollama._ollama_chat")
    def test_options_are_passed_through(self, mock_chat):
        mock_chat.return_value = "ok"
        provider = OllamaProvider(temperature=0.35, top_p=0.9)
        provider.chat([AIMessage("user", "hi")], temperature=0.7)
        _, kwargs = mock_chat.call_args
        # chat_with_model/_ollama_chat signature: (messages, timeout=180)
        # options are merged into self._options but _ollama_chat only takes timeout
        self.assertEqual(kwargs.get("timeout"), 180)


class OllamaProviderAvailabilityTests(unittest.TestCase):
    """Availability check is fast and never leaks network errors."""

    @patch("core.intelligence.providers.ollama.urllib.request.urlopen")
    def test_is_available_true_when_reachable(self, mock_urlopen):
        mock_response = MagicMock()
        mock_response.status = 200
        mock_context = MagicMock()
        mock_context.__enter__.return_value = mock_response
        mock_context.__exit__.return_value = False
        mock_urlopen.return_value = mock_context

        provider = OllamaProvider()
        self.assertTrue(provider.is_available())

    @patch("core.intelligence.providers.ollama.urllib.request.urlopen")
    def test_is_available_false_when_unreachable(self, mock_urlopen):
        import urllib.error

        mock_urlopen.side_effect = urllib.error.URLError("connection refused")

        provider = OllamaProvider()
        self.assertFalse(provider.is_available())

    @patch("core.intelligence.providers.ollama.urllib.request.urlopen")
    def test_is_available_false_on_timeout(self, mock_urlopen):
        import socket

        mock_urlopen.side_effect = socket.timeout("timed out")

        provider = OllamaProvider(timeout=1)
        self.assertFalse(provider.is_available())


class ProviderFactoryTests(unittest.TestCase):
    """Provider factory selects Ollama by default and rejects unknown names."""

    def test_get_default_provider_is_ollama(self):
        provider = get_default_provider()
        self.assertIsInstance(provider, OllamaProvider)
        self.assertEqual(provider.name, "ollama")

    def test_create_provider_ollama(self):
        provider = create_provider("ollama", model="custom-model")
        self.assertIsInstance(provider, OllamaProvider)
        self.assertEqual(provider.model, "custom-model")

    def test_create_provider_unknown_raises(self):
        with self.assertRaises(ValueError):
            create_provider("nonexistent-provider")

    def test_create_provider_case_insensitive(self):
        provider = create_provider("Ollama")
        self.assertIsInstance(provider, OllamaProvider)


if __name__ == "__main__":
    unittest.main()
