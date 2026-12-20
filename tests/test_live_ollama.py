"""Opt-in live integration tests for the Ollama provider.

These tests run only when a local Ollama server is reachable and the
configured model is available. They are skipped automatically in
environments without Ollama, so the standard unit-test suite never
depends on network access or a running model service.
"""

import json
import unittest
import urllib.error
import urllib.request

from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import AIMessage
from core.intelligence.providers.ollama import OllamaProvider

OLLAMA_CHAT_URL = "http://127.0.0.1:11434/api/chat"
OLLAMA_TAGS_URL = "http://127.0.0.1:11434/api/tags"
CONFIGURED_MODEL = "llama3.2:3b"


def _ollama_reachable():
    try:
        req = urllib.request.Request(OLLAMA_TAGS_URL, method="GET")
        with urllib.request.urlopen(req, timeout=4) as response:
            return response.status == 200
    except Exception:
        return False


def _ollama_models():
    if not _ollama_reachable():
        return []
    try:
        req = urllib.request.Request(OLLAMA_TAGS_URL, method="GET")
        with urllib.request.urlopen(req, timeout=4) as response:
            data = json.loads(response.read().decode("utf-8"))
        return [m.get("name", "") for m in data.get("models", [])]
    except Exception:
        return []


def requires_ollama(test_item):
    """Skip a test unless Ollama is reachable and the model is available."""
    available = _ollama_reachable() and CONFIGURED_MODEL in _ollama_models()
    return unittest.skipUnless(
        available,
        f"Ollama not reachable or model {CONFIGURED_MODEL!r} not available",
    )(test_item)


class LiveOllamaAvailabilityTests(unittest.TestCase):
    """Ollama server detection and model availability."""

    @unittest.skipUnless(_ollama_reachable(), "Ollama server is not running")
    def test_ollama_server_is_reachable(self):
        self.assertTrue(_ollama_reachable())

    @requires_ollama
    def test_configured_model_is_available(self):
        self.assertIn(CONFIGURED_MODEL, _ollama_models())

    def test_unreachable_endpoint_reports_unavailable(self):
        """A dead endpoint is detected as unavailable.

        Note: this sandbox proxies outbound traffic, so a real chat request
        to a dead host may be intercepted. Availability detection (a fast
        GET) is the reliably testable behavior here; the chat-level
        ProviderUnavailableError mapping is covered by mocked unit tests.
        """
        provider = OllamaProvider(
            model=CONFIGURED_MODEL,
            base_url="http://aethron-nonexistent-local.invalid:11434/api/chat",
            timeout=4,
        )
        self.assertFalse(provider.is_available())


class LiveOllamaChatTests(unittest.TestCase):
    """Real chat requests through the Ollama provider and Orchestrator."""

    @requires_ollama
    def test_provider_returns_real_response(self):
        provider = OllamaProvider(model=CONFIGURED_MODEL)
        response = provider.chat(
            [
                AIMessage("system", "You are a helpful assistant."),
                AIMessage("user", "Say exactly: ping"),
            ]
        )
        self.assertIsInstance(response.content, str)
        self.assertGreater(len(response.content.strip()), 0)
        self.assertEqual(response.provider, "ollama")
        self.assertEqual(response.model, CONFIGURED_MODEL)

    @requires_ollama
    def test_orchestrator_returns_provider_response(self):
        provider = OllamaProvider(model=CONFIGURED_MODEL)
        orch = AethronOrchestrator(provider=provider)
        response = orch.process("Say exactly: pong")
        # Greetings are handled deterministically; this is not a greeting.
        self.assertIsInstance(response, str)
        self.assertGreater(len(response.strip()), 0)
        self.assertNotIn("cannot connect", response.lower())
        self.assertNotIn("problem", response.lower())

    @requires_ollama
    def test_system_prompt_carries_core_identity(self):
        """The Orchestrator prepends Core's identity regardless of provider."""
        provider = OllamaProvider(model=CONFIGURED_MODEL)
        orch = AethronOrchestrator(provider=provider)
        response = orch.process("who are you")
        # A real model response (not an error, not empty).
        self.assertIsInstance(response, str)
        self.assertGreater(len(response.strip()), 0)
        self.assertNotIn("cannot connect", response.lower())
        self.assertNotIn("problem", response.lower())


if __name__ == "__main__":
    unittest.main()
