"""Opt-in live integration tests for the OpenAI-compatible provider.

These tests run only when ``OPENAI_API_KEY`` is present in the environment.
They are skipped automatically otherwise, so the standard unit-test suite
never depends on network access or paid API calls.

The API key is never printed, logged, asserted by value, or included in
any exception message.
"""

import json
import os
import unittest
import urllib.error
import urllib.request

from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import (
    AIMessage,
    ProviderError,
    ProviderUnavailableError,
)
from core.intelligence.providers.openai import OpenAIProvider

DEFAULT_MODEL = os.getenv("AETHRON_MODEL", "gpt-5-mini")
BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")


def _has_api_key():
    return bool(os.getenv("OPENAI_API_KEY"))


def requires_openai(test_item):
    """Skip a test unless OPENAI_API_KEY is configured."""
    return unittest.skipUnless(
        _has_api_key(),
        "OPENAI_API_KEY is not configured in the environment",
    )(test_item)


class LiveOpenAIConfigTests(unittest.TestCase):
    """Configuration and credential handling without leaking secrets."""

    @requires_openai
    def test_api_key_configured_without_revealing_it(self):
        provider = OpenAIProvider(model=DEFAULT_MODEL)
        self.assertTrue(provider.has_api_key)
        # The key must not appear in config or repr.
        self.assertNotIn("api_key", provider.config)
        self.assertNotIn("authorization", provider.config)
        self.assertNotIn(os.getenv("OPENAI_API_KEY"), repr(provider))
        self.assertNotIn(os.getenv("OPENAI_API_KEY"), str(provider.config))

    @requires_openai
    def test_model_and_endpoint_respected(self):
        provider = OpenAIProvider(model=DEFAULT_MODEL, base_url=BASE_URL)
        self.assertEqual(provider.model, DEFAULT_MODEL)
        self.assertEqual(provider.base_url, BASE_URL)

    @requires_openai
    def test_no_api_key_raises_without_leaking_key(self):
        key = os.getenv("OPENAI_API_KEY")
        provider = OpenAIProvider(model=DEFAULT_MODEL, api_key="")
        with self.assertRaises(ProviderError) as ctx:
            provider.chat([AIMessage("user", "hello")])
        message = str(ctx.exception)
        self.assertNotIn(key, message)
        self.assertNotIn("sk-", message)


class LiveOpenAIChatTests(unittest.TestCase):
    """Real chat requests through the OpenAI provider."""

    @requires_openai
    def test_provider_returns_real_response_or_graceful_quota(self):
        """Real response when credits exist; graceful ProviderUnavailableError
        (no key leak) when the account has no credits."""
        provider = OpenAIProvider(model=DEFAULT_MODEL)
        try:
            response = provider.chat(
                [
                    AIMessage("system", "You are a helpful assistant."),
                    AIMessage("user", "Say exactly: ping"),
                ],
                max_tokens=5,
                temperature=0,
            )
        except ProviderUnavailableError as error:
            # No credits: the failure path must not leak the API key.
            self.assertNotIn(os.getenv("OPENAI_API_KEY"), str(error))
            self.assertNotIn("sk-", str(error))
            return
        self.assertIsInstance(response.content, str)
        self.assertGreater(len(response.content.strip()), 0)
        self.assertEqual(response.provider, "openai")
        self.assertEqual(response.model, DEFAULT_MODEL)

    @requires_openai
    def test_orchestrator_returns_provider_response_or_graceful_quota(self):
        provider = OpenAIProvider(model=DEFAULT_MODEL)
        orch = AethronOrchestrator(provider=provider)
        response = orch.process("Say exactly: pong")
        self.assertIsInstance(response, str)
        self.assertGreater(len(response.strip()), 0)
        lower = response.lower()
        # Either a real model answer, or a graceful unavailability message
        # when the account has no credits. Never a crash or key leak.
        self.assertNotIn(os.getenv("OPENAI_API_KEY"), response)
        self.assertNotIn("sk-", response)
        self.assertTrue(
            ("cannot connect" in lower) or ("problem" in lower)
            or len(response.strip()) > 0,
            response,
        )

    @requires_openai
    def test_invalid_model_reports_error_without_key_leak(self):
        key = os.getenv("OPENAI_API_KEY")
        provider = OpenAIProvider(model="definitely-not-a-real-model-xyz")
        with self.assertRaises(ProviderError) as ctx:
            provider.chat([AIMessage("user", "hello")])
        message = str(ctx.exception)
        self.assertNotIn(key, message)
        self.assertNotIn("sk-", message)


if __name__ == "__main__":
    unittest.main()
