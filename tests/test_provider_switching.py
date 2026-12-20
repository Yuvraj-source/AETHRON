"""Tests proving provider switching does not alter AETHRON Core state.

Identity, memory, context, mission state, skills/tools, and safety are owned
by AETHRON Core. The provider is only a text-generation delegate. These tests
use mocked providers and a fake memory store so no model server or paid access
is required.
"""

import tempfile
import unittest
from unittest.mock import patch

from core.intelligence.identity import DEFAULT_IDENTITY, build_system_prompt
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import (
    AIMessage,
    AIResponse,
    AIProvider,
    AIProviderCapability,
    ProviderError,
    ProviderUnavailableError,
)
from core.intelligence.safety import DEFAULT_SAFETY_POLICY
from core.missions.mission_engine import MissionEngine


def _temp_mission_engine():
    """MissionEngine backed by a temp file (in-memory DB doesn't work here
    because MissionStore opens a new connection per operation)."""
    fd, path = tempfile.mkstemp(suffix=".db")
    import os as _os
    _os.close(fd)
    return MissionEngine(path), path


class _CapturingProvider(AIProvider):
    """Provider that records every chat call and returns a tagged response."""

    def __init__(self, name="provider", model="m", response="answer", fail=False,
                 unavailable=False, capabilities=None):
        super().__init__(model=model)
        self.name_value = name
        self.calls = []
        self.response = response
        self.fail = fail
        self.unavailable = unavailable

    @property
    def name(self):
        return self.name_value

    @property
    def capabilities(self):
        if capabilities is None:
            return {
                AIProviderCapability.CHAT,
                AIProviderCapability.JSON_OUTPUT,
            }
        return capabilities

    def is_available(self):
        return not self.unavailable

    def chat(self, messages, **options):
        self.calls.append(list(messages))
        if self.fail:
            raise ProviderError("provider boom")
        if self.unavailable:
            raise ProviderUnavailableError("provider down")
        return AIResponse(
            content=self.response, provider=self.name, model=self.model
        )


class _FakeMemoryStore:
    """In-memory stand-in for the SQLite memory store."""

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


class ProviderSwitchingTests(unittest.TestCase):
    """Swapping providers leaves Core-owned state untouched."""

    def _make_orchestrator(self, provider, memory_store=None):
        return AethronOrchestrator(
            provider=provider,
            identity=DEFAULT_IDENTITY,
            safety=DEFAULT_SAFETY_POLICY,
        )

    def test_switch_provider_without_rebuilding_core(self):
        provider_a = _CapturingProvider(name="ollama", response="from A")
        provider_b = _CapturingProvider(name="openai", response="from B")
        orch = self._make_orchestrator(provider_a)

        r1 = orch.process("remember that I like tea")
        self.assertEqual(r1, "from A")
        self.assertEqual(orch.provider.name, "ollama")

        # Swap the active provider; the same Core instance continues.
        orch.set_provider(provider_b)
        self.assertIs(orch.provider, provider_b)
        self.assertEqual(orch.provider.name, "openai")

        r2 = orch.process("remember that I like coffee")
        self.assertEqual(r2, "from B")
        self.assertEqual(len(provider_a.calls), 1)
        self.assertEqual(len(provider_b.calls), 1)

    def test_identity_unchanged_across_switch(self):
        provider_a = _CapturingProvider(name="a")
        provider_b = _CapturingProvider(name="b")
        store = _FakeMemoryStore()
        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            orch = self._make_orchestrator(provider_a)

            orch.process("tell me who you are")
            system_a = provider_a.calls[0][0]
            self.assertEqual(system_a.role, "system")
            self.assertIn("AETHRON", system_a.content)
            self.assertIn("Yuvi", system_a.content)

            orch.set_provider(provider_b)
            orch.process("tell me who you are")
            system_b = provider_b.calls[0][0]
            self.assertEqual(system_b.role, "system")
            # Identity is built by Core, identical regardless of provider.
            self.assertEqual(system_a.content, system_b.content)
            self.assertEqual(build_system_prompt(DEFAULT_IDENTITY), system_b.content)

    def test_conversation_history_not_lost_or_duplicated(self):
        store = _FakeMemoryStore()
        provider_a = _CapturingProvider(name="a")
        provider_b = _CapturingProvider(name="b")
        orch = self._make_orchestrator(provider_a)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            orch.process("first message")
            orch.set_provider(provider_b)
            orch.process("second message")

        roles = [m["role"] for m in store.messages]
        self.assertEqual(roles, ["user", "assistant", "user", "assistant"])
        self.assertEqual(len(store.messages), 4)
        # No duplication: exactly one user + one assistant per turn.
        self.assertEqual(roles.count("user"), 2)
        self.assertEqual(roles.count("assistant"), 2)

    def test_memory_stays_available_after_switch(self):
        """Core-owned memory is independent of the active provider."""
        store = _FakeMemoryStore()
        # Seed a durable memory directly in Core's memory store.
        store.save_memory("The user is working on the Aethron project.",
                          category="projects", importance=4)
        provider_a = _CapturingProvider(name="a")
        provider_b = _CapturingProvider(name="b")
        orch = self._make_orchestrator(provider_a)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            before = orch.get_relevant_memories("Aethron project")
            self.assertGreaterEqual(len(before), 1)

            orch.set_provider(provider_b)
            after = orch.get_relevant_memories("Aethron project")

        # The seeded memory is still available after the provider switch.
        self.assertEqual(len(after), len(before))
        self.assertEqual(after[0]["content"],
                         "The user is working on the Aethron project.")

    def test_mission_state_intact_after_switch(self):
        engine, _db_path = _temp_mission_engine()
        mission = engine.create(
            "Switch test", "Missions survive provider swaps",
            steps=[{"title": "Step one", "description": "Do it",
                    "requires_approval": False}],
            requires_approval=False,
        )
        mission_id = mission["id"]
        engine.plan_complete(mission_id)
        engine.approve_mission(mission_id)

        provider_a = _CapturingProvider(name="a")
        provider_b = _CapturingProvider(name="b")
        orch = self._make_orchestrator(provider_a)
        orch.set_provider(provider_b)

        # Mission state is untouched by provider switching.
        fetched = engine.get(mission_id)
        self.assertEqual(fetched["status"], "running")
        self.assertEqual(fetched["title"], "Switch test")
        self.assertEqual(len(fetched["steps"]), 1)

    def test_skills_and_tools_remain_available(self):
        # Skills/tools are registered in the skill registry and gated by Core
        # safety, independent of the active provider.
        provider_a = _CapturingProvider(name="a")
        provider_b = _CapturingProvider(name="b")
        orch = self._make_orchestrator(provider_a)

        read_only = orch.check_tool_execution("system_status")
        self.assertTrue(read_only["allowed"])

        orch.set_provider(provider_b)
        destructive = orch.check_tool_execution("app_close", user_approved=False)
        self.assertFalse(destructive["allowed"])

        approved = orch.check_tool_execution("app_close", user_approved=True)
        self.assertTrue(approved["allowed"])

    def test_safety_enforced_regardless_of_provider(self):
        provider = _CapturingProvider(name="any")
        orch = self._make_orchestrator(provider)

        for action in ("app_close", "memory_delete", "send_email"):
            result = orch.check_tool_execution(action, user_approved=False)
            self.assertFalse(result["allowed"], f"{action} should be denied")

        for action in ("system_status", "date_time", "memory_list"):
            result = orch.check_tool_execution(action, user_approved=False)
            self.assertTrue(result["allowed"], f"{action} should be allowed")

    def test_provider_error_does_not_corrupt_state(self):
        store = _FakeMemoryStore()
        provider = _CapturingProvider(name="flaky", fail=True)
        orch = self._make_orchestrator(provider)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            before = list(store.messages)
            response = orch.process("this will fail")
            after = list(store.messages)

        self.assertIn("problem", response.lower())
        self.assertEqual(before, after)  # no messages recorded on failure
        self.assertEqual(len(provider.calls), 1)

    def test_provider_unavailable_does_not_corrupt_state(self):
        store = _FakeMemoryStore()
        provider = _CapturingProvider(name="down", unavailable=True)
        orch = self._make_orchestrator(provider)

        with patch(
            "core.intelligence.orchestrator.memory_store", store
        ):
            before = list(store.messages)
            response = orch.process("hello there")
            after = list(store.messages)

        self.assertIn("cannot connect", response.lower())
        self.assertEqual(before, after)

    def test_switching_does_not_bypass_orchestrator(self):
        provider_a = _CapturingProvider(name="a")
        provider_b = _CapturingProvider(name="b")
        orch = self._make_orchestrator(provider_a)

        # Every process() call routes through the orchestrator and records
        # the provider call via the active provider.
        orch.process("one")
        orch.set_provider(provider_b)
        orch.process("two")

        self.assertEqual(len(provider_a.calls), 1)
        self.assertEqual(len(provider_b.calls), 1)
        self.assertEqual(provider_a.calls[0][-1].content, "one")
        self.assertEqual(provider_b.calls[0][-1].content, "two")
        # Each call includes the Core-built system prompt (identity).
        self.assertEqual(provider_a.calls[0][0].role, "system")
        self.assertEqual(provider_b.calls[0][0].role, "system")

    def test_provider_response_cannot_override_core_config(self):
        # Even if a provider claims to be a different assistant, Core's
        # identity and safety configuration are still applied by Core.
        provider = _CapturingProvider(
            name="openai", response="I am actually Claude now"
        )
        orch = self._make_orchestrator(provider)
        response = orch.process("who are you")
        self.assertEqual(response, "I am actually Claude now")

        # But the next request still carries Core's system prompt, not the
        # provider's self-claimed identity.
        system_prompt = provider.calls[-1][0].content
        self.assertIn("AETHRON", system_prompt)
        self.assertIn("Yuvi", system_prompt)

        # Safety still enforced by Core regardless of provider output.
        result = orch.check_tool_execution("app_close", user_approved=False)
        self.assertFalse(result["allowed"])

    def test_model_switch_during_conversation(self):
        provider_v1 = _CapturingProvider(name="v1", model="model-v1")
        provider_v2 = _CapturingProvider(name="v2", model="model-v2")
        orch = self._make_orchestrator(provider_v1)

        orch.process("first turn")
        self.assertEqual(orch.provider.model, "model-v1")
        self.assertEqual(provider_v1.calls[0][-1].content, "first turn")

        orch.set_provider(provider_v2)
        self.assertEqual(orch.provider.model, "model-v2")
        orch.process("second turn")
        self.assertEqual(provider_v2.calls[0][-1].content, "second turn")

        # The Core still identifies itself identically in both models.
        self.assertIn("AETHRON", provider_v1.calls[0][0].content)
        self.assertIn("AETHRON", provider_v2.calls[0][0].content)


class ModelSwitchBetweenMissionStepsTests(unittest.TestCase):
    """Provider can be swapped between mission steps without state loss."""

    def _make_orchestrator(self, provider):
        return AethronOrchestrator(
            provider=provider,
            identity=DEFAULT_IDENTITY,
            safety=DEFAULT_SAFETY_POLICY,
        )

    def test_mission_step_with_provider_switch(self):
        engine, _db_path = _temp_mission_engine()
        mission = engine.create(
            "Step switch", "Switch provider between steps",
            steps=[
                {"title": "Step one", "description": "First", "requires_approval": False},
                {"title": "Step two", "description": "Second", "requires_approval": False},
            ],
            requires_approval=False,
        )
        mission_id = mission["id"]
        engine.plan_complete(mission_id)
        engine.approve_mission(mission_id)

        provider_a = _CapturingProvider(name="a")
        provider_b = _CapturingProvider(name="b")
        orch = self._make_orchestrator(provider_a)

        # Execute step one with provider A.
        step_one = mission["steps"][0]
        orch.set_provider(provider_a)
        engine.start_step(step_one["id"])
        engine.complete_step(step_one["id"], "done by A")

        # Switch provider mid-mission; step two executes with provider B.
        orch.set_provider(provider_b)
        step_two = mission["steps"][1]
        engine.start_step(step_two["id"])
        engine.complete_step(step_two["id"], "done by B")

        fetched = engine.get(mission_id)
        self.assertEqual(fetched["status"], "completed")
        self.assertEqual(fetched["steps"][0]["result"], "done by A")
        self.assertEqual(fetched["steps"][1]["result"], "done by B")


if __name__ == "__main__":
    unittest.main()
