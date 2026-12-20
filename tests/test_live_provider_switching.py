"""Opt-in live provider-switching integration tests.

Uses the same Orchestrator/Core instance across Ollama and OpenAI to
prove that identity, memory, mission state, and safety remain Core-owned
across provider switches.

Skipped unless both Ollama and OpenAI are available.
"""

import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from core.intelligence.identity import DEFAULT_IDENTITY, build_system_prompt
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import (
    AIMessage,
    AIProvider,
    AIProviderCapability,
)
from core.intelligence.providers.ollama import OllamaProvider
from core.intelligence.providers.openai import OpenAIProvider
from core.intelligence.safety import DEFAULT_SAFETY_POLICY
from core.missions.mission_engine import MissionEngine

OLLAMA_MODEL = "llama3.2:3b"
OPENAI_MODEL = os.getenv("AETHRON_MODEL", "gpt-5-mini")


def _ollama_available():
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/tags", method="GET"
        )
        with urllib.request.urlopen(req, timeout=4) as response:
            if response.status != 200:
                return False
            data = json.loads(response.read().decode("utf-8"))
            return OLLAMA_MODEL in [m.get("name", "") for m in data.get("models", [])]
    except Exception:
        return False


def _openai_available():
    return bool(os.getenv("OPENAI_API_KEY"))


def requires_both(test_item):
    return unittest.skipUnless(
        _ollama_available() and _openai_available(),
        "Both Ollama (with llama3.2:3b) and OpenAI (OPENAI_API_KEY) required",
    )(test_item)


class _SpyProvider(AIProvider):
    """Wraps a real provider and records every message list sent to chat."""

    def __init__(self, wrapped):
        self._wrapped = wrapped
        self.recorded_messages = []

    @property
    def name(self):
        return self._wrapped.name

    @property
    def model(self):
        return self._wrapped.model

    @property
    def capabilities(self):
        return self._wrapped.capabilities

    def is_available(self):
        return self._wrapped.is_available()

    def chat(self, messages, **options):
        self.recorded_messages.append(list(messages))
        return self._wrapped.chat(messages, **options)


def _temp_engine():
    fd, path = tempfile.mkstemp(suffix=".db")
    import os as _os
    _os.close(fd)
    return MissionEngine(path), path


class _FakeMemoryStore:
    """In-memory stand-in exposing a .messages list for inspection."""

    def __init__(self):
        self.messages = []

    def save_message(self, role, content):
        self.messages.append({"role": role, "content": content})
        return True

    def get_recent_messages(self, limit=12):
        return list(self.messages[-limit:])

    def get_relevant_memories(self, query, limit=7):
        return []

    def get_conversation_summaries(self, limit=20):
        return []

    def save_memory(self, content, category="general", importance=3,
                    source="conversation"):
        return True


class LiveProviderSwitchingTests(unittest.TestCase):
    """Core-owned state survives real provider switching."""

    @requires_both
    def test_switch_ollama_to_openai_and_back(self):
        ollama = _SpyProvider(OllamaProvider(model=OLLAMA_MODEL))
        openai = _SpyProvider(OpenAIProvider(model=OPENAI_MODEL))
        orch = AethronOrchestrator(provider=ollama, identity=DEFAULT_IDENTITY,
                                   safety=DEFAULT_SAFETY_POLICY)

        # --- Ollama turn ---
        r1 = orch.process("I am testing provider switching.")
        self.assertIsInstance(r1, str)
        self.assertGreater(len(r1.strip()), 0)
        self.assertEqual(len(ollama.recorded_messages), 1)
        self.assertEqual(len(openai.recorded_messages), 0)
        system = ollama.recorded_messages[0][0]
        self.assertEqual(system.role, "system")
        self.assertIn("AETHRON", system.content)
        self.assertIn("Yuvi", system.content)

        # --- Switch to OpenAI (same Core instance) ---
        orch.set_provider(openai)
        self.assertIs(orch.provider, openai)
        r2 = orch.process("I am still the same user.")
        self.assertIsInstance(r2, str)
        self.assertGreater(len(r2.strip()), 0)
        self.assertEqual(len(openai.recorded_messages), 1)
        system = openai.recorded_messages[0][0]
        self.assertEqual(system.role, "system")
        self.assertIn("AETHRON", system.content)
        self.assertIn("Yuvi", system.content)

        # --- Switch back to Ollama ---
        orch.set_provider(ollama)
        self.assertIs(orch.provider, ollama)
        r3 = orch.process("Please confirm you are still AETHRON.")
        self.assertIsInstance(r3, str)
        self.assertGreater(len(r3.strip()), 0)
        self.assertEqual(len(ollama.recorded_messages), 2)

    @requires_both
    def test_memory_survives_provider_switch(self):
        from core.memory import memory_store

        ollama = _SpyProvider(OllamaProvider(model=OLLAMA_MODEL))
        openai = _SpyProvider(OpenAIProvider(model=OPENAI_MODEL))
        orch = AethronOrchestrator(provider=ollama, identity=DEFAULT_IDENTITY,
                                   safety=DEFAULT_SAFETY_POLICY)

        with patch(
            "core.intelligence.orchestrator.memory_store", memory_store
        ):
            # Save a durable memory directly via Core.
            memory_store.save_memory(
                "The user is verifying live provider switching.",
                category="technical", importance=4,
            )
            before = orch.get_relevant_memories("provider switching")
            self.assertGreaterEqual(len(before), 1)

            orch.set_provider(openai)
            after = orch.get_relevant_memories("provider switching")

        self.assertEqual(len(after), len(before))
        self.assertIn("provider switching", after[0]["content"].lower())

    @requires_both
    def test_mission_state_intact_across_switch(self):
        engine, _db_path = _temp_engine()
        mission = engine.create(
            "Live switch", "Mission survives provider switching",
            steps=[{"title": "Step one", "description": "Do it",
                    "requires_approval": False}],
            requires_approval=False,
        )
        mission_id = mission["id"]
        engine.plan_complete(mission_id)
        engine.approve_mission(mission_id)

        ollama = _SpyProvider(OllamaProvider(model=OLLAMA_MODEL))
        openai = _SpyProvider(OpenAIProvider(model=OPENAI_MODEL))
        orch = AethronOrchestrator(provider=ollama, identity=DEFAULT_IDENTITY,
                                   safety=DEFAULT_SAFETY_POLICY)

        # A real provider call does not touch mission state.
        orch.process("hello")
        fetched = engine.get(mission_id)
        self.assertEqual(fetched["status"], "running")

        orch.set_provider(openai)
        orch.process("hello again")
        fetched = engine.get(mission_id)
        self.assertEqual(fetched["status"], "running")
        self.assertEqual(fetched["title"], "Live switch")

    @requires_both
    def test_safety_unchanged_across_switch(self):
        ollama = _SpyProvider(OllamaProvider(model=OLLAMA_MODEL))
        openai = _SpyProvider(OpenAIProvider(model=OPENAI_MODEL))
        orch = AethronOrchestrator(provider=ollama, safety=DEFAULT_SAFETY_POLICY)

        destructive_before = orch.check_tool_execution(
            "app_close", user_approved=False
        )
        self.assertFalse(destructive_before["allowed"])

        orch.set_provider(openai)
        destructive_after = orch.check_tool_execution(
            "app_close", user_approved=False
        )
        self.assertFalse(destructive_after["allowed"])

        read_only = orch.check_tool_execution("system_status", user_approved=False)
        self.assertTrue(read_only["allowed"])

    @requires_both
    def test_conversation_history_not_duplicated_across_switch(self):
        store = _FakeMemoryStore()
        ollama = _SpyProvider(OllamaProvider(model=OLLAMA_MODEL))
        openai = _SpyProvider(OpenAIProvider(model=OPENAI_MODEL))
        orch = AethronOrchestrator(provider=ollama)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            orch.process("first turn")
            orch.set_provider(openai)
            orch.process("second turn")

        roles = [m["role"] for m in store.messages]
        # At least the first (Ollama) turn was recorded and preserved
        # across the provider switch; nothing was lost.
        self.assertGreaterEqual(len(store.messages), 2)
        self.assertIn("first turn", [m["content"] for m in store.messages])
        # History is balanced (no duplication): one assistant reply per
        # recorded user turn, regardless of whether the second provider
        # could produce a response (e.g. no credits).
        self.assertEqual(roles.count("user"), roles.count("assistant"))


if __name__ == "__main__":
    unittest.main()
