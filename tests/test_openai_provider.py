"""Unit tests for the OpenAI-compatible provider adapter.

All network calls are mocked; no Ollama server, OpenAI API, or paid access is
required. The API key is never printed or asserted by value.
"""

import json
import os
import unittest
from unittest.mock import MagicMock, patch

import urllib.error

from core.intelligence.providers.base import (
    AIMessage,
    AIResponse,
    AIProviderCapability,
    ProviderError,
    ProviderUnavailableError,
)
from core.intelligence.providers.openai import OpenAIProvider
from core.intelligence.providers import create_provider, get_default_provider


def _mock_response(payload, status=200):
    mock_response = MagicMock()
    mock_response.status = status
    mock_response.read = MagicMock(
        return_value=json.dumps(payload).encode("utf-8")
    )
    mock_context = MagicMock()
    mock_context.return_value = mock_context
    mock_context.__enter__.return_value = mock_response
    mock_context.__exit__.return_value = False
    return mock_context


def _http_error(code, detail=b'{"error": "detail"}'):
    error = urllib.error.HTTPError(
        "https://api.openai.com/v1/chat/completions",
        code,
        "error",
        {},
        MagicMock(),
    )
    error.read = MagicMock(return_value=detail)
    return error


class OpenAIProviderInitTests(unittest.TestCase):
    def test_defaults(self):
        provider = OpenAIProvider(api_key="test-key")
        self.assertEqual(provider.name, "openai")
        self.assertEqual(provider.model, "gpt-5-mini")
        self.assertEqual(provider.base_url, "https://api.openai.com/v1")
        self.assertEqual(provider.timeout, 60)
        self.assertTrue(provider.has_api_key)

    def test_custom_model_url_timeout(self):
        provider = OpenAIProvider(
            model="gpt-4o",
            base_url="https://custom.example.com/v1",
            api_key="test-key",
            timeout=30,
        )
        self.assertEqual(provider.model, "gpt-4o")
        self.assertEqual(provider.base_url, "https://custom.example.com/v1")
        self.assertEqual(provider.timeout, 30)

    def test_capabilities_chat_and_json_only(self):
        provider = OpenAIProvider(api_key="test-key")
        self.assertIn(AIProviderCapability.CHAT, provider.capabilities)
        self.assertIn(AIProviderCapability.JSON_OUTPUT, provider.capabilities)
        self.assertNotIn(AIProviderCapability.MEMORY_EXTRACTION, provider.capabilities)
        self.assertNotIn(AIProviderCapability.MISSION_PLANNING, provider.capabilities)
        self.assertNotIn(AIProviderCapability.STREAMING, provider.capabilities)

    def test_config_strips_secret(self):
        provider = OpenAIProvider(
            api_key="sk-secret",
            temperature=0.7,
            max_tokens=100,
        )
        cfg = provider.config
        self.assertNotIn("api_key", cfg)
        self.assertNotIn("authorization", cfg)
        self.assertEqual(cfg.get("temperature"), 0.7)
        self.assertEqual(cfg.get("max_tokens"), 100)

    def test_no_api_key_means_unavailable(self):
        provider = OpenAIProvider(api_key="")
        self.assertFalse(provider.is_available())

    def test_repr_does_not_leak_key(self):
        provider = OpenAIProvider(api_key="sk-secret-12345")
        text = repr(provider)
        self.assertIn("openai", text)
        self.assertNotIn("sk-secret-12345", text)


class OpenAIProviderChatTests(unittest.TestCase):
    def _patch_urlopen(self, mock):
        return patch("core.intelligence.providers.openai.urllib.request.urlopen", mock)

    def test_chat_returns_standardized_response(self):
        with self._patch_urlopen(_mock_response({
            "choices": [{"message": {"content": "Hello from OpenAI"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 8},
        })):
            provider = OpenAIProvider(model="gpt-4o", api_key="test-key")
            messages = [
                AIMessage("system", "You are AETHRON."),
                AIMessage("user", "hi"),
            ]
            response = provider.chat(messages, temperature=0.5)

        self.assertIsInstance(response, AIResponse)
        self.assertEqual(response.content, "Hello from OpenAI")
        self.assertEqual(response.provider, "openai")
        self.assertEqual(response.model, "gpt-4o")
        self.assertEqual(response.usage, {"prompt_tokens": 5, "completion_tokens": 8})

    def test_chat_empty_content_normalized(self):
        with self._patch_urlopen(_mock_response({
            "choices": [{"message": {"content": ""}}],
        })):
            provider = OpenAIProvider(api_key="test-key")
            response = provider.chat([AIMessage("user", "hi")])
        self.assertEqual(response.content, "")

    def test_json_output_option_passed_through(self):
        with self._patch_urlopen(_mock_response({
            "choices": [{"message": {"content": "{}"}}],
        })) as mock:
            provider = OpenAIProvider(api_key="test-key")
            provider.chat(
                [AIMessage("user", "give json")],
                response_format={"type": "json_object"},
            )
        request = mock.call_args[0][0]
        payload = json.loads(request.data)
        self.assertEqual(payload["response_format"], {"type": "json_object"})

    def test_auth_failure_raises_provider_error(self):
        mock = MagicMock(side_effect=_http_error(401))
        with self._patch_urlopen(mock):
            provider = OpenAIProvider(api_key="bad-key")
            with self.assertRaises(ProviderError):
                provider.chat([AIMessage("user", "hi")])

    def test_not_found_raises_provider_error(self):
        mock = MagicMock(side_effect=_http_error(404))
        with self._patch_urlopen(mock):
            provider = OpenAIProvider(api_key="test-key")
            with self.assertRaises(ProviderError):
                provider.chat([AIMessage("user", "hi")])

    def test_rate_limit_raises_unavailable(self):
        mock = MagicMock(side_effect=_http_error(429))
        with self._patch_urlopen(mock):
            provider = OpenAIProvider(api_key="test-key")
            with self.assertRaises(ProviderUnavailableError):
                provider.chat([AIMessage("user", "hi")])

    def test_server_error_raises_unavailable(self):
        mock = MagicMock(side_effect=_http_error(500))
        with self._patch_urlopen(mock):
            provider = OpenAIProvider(api_key="test-key")
            with self.assertRaises(ProviderUnavailableError):
                provider.chat([AIMessage("user", "hi")])

    def test_connection_error_raises_unavailable(self):
        with self._patch_urlopen(MagicMock(side_effect=urllib.error.URLError("refused"))):
            provider = OpenAIProvider(api_key="test-key")
            with self.assertRaises(ProviderUnavailableError):
                provider.chat([AIMessage("user", "hi")])

    def test_timeout_raises_unavailable(self):
        with self._patch_urlopen(MagicMock(side_effect=TimeoutError("timed out"))):
            provider = OpenAIProvider(api_key="test-key", timeout=1)
            with self.assertRaises(ProviderUnavailableError):
                provider.chat([AIMessage("user", "hi")])

    def test_invalid_json_raises_provider_error(self):
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read = MagicMock(return_value=b"not json")
        mock_context = MagicMock()
        mock_context.return_value = mock_context
        mock_context.__enter__.return_value = mock_response
        mock_context.__exit__.return_value = False
        with self._patch_urlopen(mock_context):
            provider = OpenAIProvider(api_key="test-key")
            with self.assertRaises(ProviderError):
                provider.chat([AIMessage("user", "hi")])

    def test_invalid_structure_raises_provider_error(self):
        with self._patch_urlopen(_mock_response({"no": "choices"})):
            provider = OpenAIProvider(api_key="test-key")
            with self.assertRaises(ProviderError):
                provider.chat([AIMessage("user", "hi")])

    def test_no_api_key_raises_provider_error(self):
        provider = OpenAIProvider(api_key="")
        with self.assertRaises(ProviderError):
            provider.chat([AIMessage("user", "hi")])


class OpenAIProviderAvailabilityTests(unittest.TestCase):
    @patch("core.intelligence.providers.openai.urllib.request.urlopen")
    def test_available_when_reachable(self, mock_urlopen):
        mock_urlopen.return_value = _mock_response({}, status=200)
        provider = OpenAIProvider(api_key="test-key")
        self.assertTrue(provider.is_available())

    @patch("core.intelligence.providers.openai.urllib.request.urlopen")
    def test_unavailable_when_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("refused")
        provider = OpenAIProvider(api_key="test-key")
        self.assertFalse(provider.is_available())

    @patch("core.intelligence.providers.openai.urllib.request.urlopen")
    def test_unavailable_on_auth_error(self, mock_urlopen):
        mock_urlopen.side_effect = _http_error(401)
        provider = OpenAIProvider(api_key="bad-key")
        self.assertFalse(provider.is_available())


class OpenAIProviderFactoryTests(unittest.TestCase):
    def test_create_provider_openai(self):
        provider = create_provider("openai", model="gpt-4o", api_key="test-key")
        self.assertIsInstance(provider, OpenAIProvider)
        self.assertEqual(provider.name, "openai")
        self.assertEqual(provider.model, "gpt-4o")

    def test_create_provider_openai_case_insensitive(self):
        provider = create_provider("OpenAI", api_key="test-key")
        self.assertIsInstance(provider, OpenAIProvider)

    def test_create_provider_unknown_raises(self):
        with self.assertRaises(ValueError):
            create_provider("nonexistent-provider")

    def test_create_provider_ollama_still_works(self):
        from core.intelligence.providers.ollama import OllamaProvider
        provider = create_provider("ollama", model="llama3.2:3b")
        self.assertIsInstance(provider, OllamaProvider)

    def test_get_default_provider_is_ollama_without_env(self):
        provider = get_default_provider()
        from core.intelligence.providers.ollama import OllamaProvider
        self.assertIsInstance(provider, OllamaProvider)
        self.assertEqual(provider.name, "ollama")


@unittest.skipUnless(
    os.getenv("AETHRON_RUN_LIVE") == "1" and bool(os.getenv("OPENAI_API_KEY")),
    "Optional live OpenAI integration test. Set AETHRON_RUN_LIVE=1 and "
    "provide OPENAI_API_KEY to enable. Never run by default; may incur cost.",
)
class OpenAIProviderLiveIntegrationTests(unittest.TestCase):
    """Optional live integration test against a real OpenAI-compatible endpoint.

    GATED: only runs when AETHRON_RUN_LIVE=1 AND OPENAI_API_KEY are set in the
    environment. Neither is set in the standard suite, so this never runs
    automatically and never requires paid API access. The API key is never
    printed or logged.
    """

    def test_live_is_available_and_chat(self):
        provider = OpenAIProvider()
        self.assertTrue(provider.has_api_key)
        self.assertTrue(provider.is_available())

        response = provider.chat(
            [AIMessage("user", "Say exactly: ping")],
            max_tokens=4,
            temperature=0,
        )
        self.assertIsInstance(response, AIResponse)
        self.assertEqual(response.provider, "openai")
        self.assertIsInstance(response.content, str)


if __name__ == "__main__":
    unittest.main()

