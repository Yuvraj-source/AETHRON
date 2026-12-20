"""Unit tests for AETHRON identity and personality configuration."""

import unittest

from core.intelligence.identity import (
    AethronIdentity,
    DEFAULT_IDENTITY,
    EXTRACTION_PROMPT,
    build_system_prompt,
    greeting_response,
    is_greeting,
)


class IdentityTests(unittest.TestCase):
    """Identity is centralized and provider-independent."""

    def test_default_identity_fields(self):
        self.assertEqual(DEFAULT_IDENTITY.name, "AETHRON")
        self.assertEqual(DEFAULT_IDENTITY.created_by, "Yuvi")
        self.assertEqual(DEFAULT_IDENTITY.role, "personal AI companion")
        self.assertIsInstance(DEFAULT_IDENTITY.personality, list)
        self.assertGreater(len(DEFAULT_IDENTITY.personality), 0)

    def test_identity_is_dataclass(self):
        identity = AethronIdentity(name="Test", created_by="Dev")
        self.assertEqual(identity.name, "Test")
        self.assertEqual(identity.created_by, "Dev")


class SystemPromptTests(unittest.TestCase):
    """The system prompt carries AETHRON identity regardless of provider."""

    def test_build_system_prompt_contains_name(self):
        prompt = build_system_prompt(DEFAULT_IDENTITY)
        self.assertIn("AETHRON", prompt)
        self.assertIn("Yuvi", prompt)

    def test_build_system_prompt_contains_personality(self):
        prompt = build_system_prompt(DEFAULT_IDENTITY)
        self.assertIn("PERSONALITY", prompt)
        self.assertIn("composed", prompt.lower())

    def test_build_system_prompt_contains_constraints(self):
        prompt = build_system_prompt(DEFAULT_IDENTITY)
        self.assertIn("OPERATIONAL CONSTRAINTS", prompt)
        self.assertIn("personal AI companion", prompt)

    def test_custom_identity_used(self):
        custom = AethronIdentity(name="TESTBOT", created_by="Tester", role="test assistant")
        prompt = build_system_prompt(custom)
        self.assertIn("TESTBOT", prompt)
        self.assertIn("Tester", prompt)
        self.assertNotIn("AETHRON", prompt)


class GreetingTests(unittest.TestCase):
    """Greetings are handled deterministically without a model call."""

    def test_is_greeting_positive(self):
        for text in ("hi", "hello", "hey", "hi.", "hello!", "How are you?", "how are you today?"):
            self.assertTrue(is_greeting(text), f"should be greeting: {text!r}")

    def test_is_greeting_negative(self):
        for text in ("open notepad", "what time is it", "remember that I like coffee", ""):
            self.assertFalse(is_greeting(text), f"should not be greeting: {text!r}")
        self.assertFalse(is_greeting(""))

    def test_greeting_response(self):
        self.assertEqual(greeting_response(), "I'm doing well, thanks for asking. How are you?")


class ExtractionPromptTests(unittest.TestCase):
    """The extraction prompt targets durable user facts only."""

    def test_extraction_prompt_mentions_user(self):
        self.assertIn("USER", EXTRACTION_PROMPT)
        self.assertIn("assistant", EXTRACTION_PROMPT.lower())

    def test_extraction_prompt_returns_json_schema(self):
        self.assertIn('"memories"', EXTRACTION_PROMPT)
        self.assertIn("importance", EXTRACTION_PROMPT)


if __name__ == "__main__":
    unittest.main()
