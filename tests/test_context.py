"""Unit tests for the ContextAssembler.

The memory store is faked so no SQLite database is required.
"""

import types
import unittest

from core.intelligence.context import ContextAssembler
from core.intelligence.identity import AethronIdentity, DEFAULT_IDENTITY
from core.intelligence.providers.base import AIMessage


class _FakeMemoryStore:
    """In-memory stand-in for core.memory.memory_store."""

    def __init__(self, messages=None, memories=None, summaries=None) -> None:
        self._messages = list(messages or [])
        self._memories = list(memories or [])
        self._summaries = list(summaries or [])
        self.saved = []

    def get_recent_messages(self, limit=12):
        return list(self._messages[-limit:])

    def get_relevant_memories(self, query, limit=5):
        return list(self._memories[:limit])

    def get_conversation_summaries(self, limit=20):
        return list(self._summaries[:limit])

    def save_message(self, role, content):
        self.saved.append((role, content))


class ContextAssemblerTests(unittest.TestCase):
    """Context assembly combines identity, memory, history, and user message."""

    def test_assemble_returns_user_message_last(self):
        store = _FakeMemoryStore(messages=[{"role": "user", "content": "hello"}])
        assembler = ContextAssembler(identity=DEFAULT_IDENTITY, memory_store=store)
        messages = assembler.assemble("what time is it")
        self.assertIsInstance(messages, list)
        self.assertGreaterEqual(len(messages), 1)
        self.assertIsInstance(messages[0], AIMessage)
        self.assertEqual(messages[0].role, "system")
        self.assertEqual(messages[-1].role, "user")
        self.assertEqual(messages[-1].content, "what time is it")

    def test_system_prompt_contains_identity(self):
        store = _FakeMemoryStore()
        assembler = ContextAssembler(identity=DEFAULT_IDENTITY, memory_store=store)
        messages = assembler.assemble("test")
        system = messages[0].content
        self.assertIn("AETHRON", system)
        self.assertIn("Yuvi", system)

    def test_includes_conversation_history(self):
        store = _FakeMemoryStore(messages=[
            {"role": "user", "content": "earlier user message"},
            {"role": "assistant", "content": "earlier assistant reply"},
        ])
        assembler = ContextAssembler(identity=DEFAULT_IDENTITY, memory_store=store)
        messages = assembler.assemble("current question")
        roles = [m.role for m in messages]
        self.assertIn("user", roles)
        self.assertIn("assistant", roles)

    def test_includes_relevant_memories(self):
        store = _FakeMemoryStore(memories=[
            {"category": "preferences", "content": "likes dark mode", "importance": 4},
        ])
        assembler = ContextAssembler(identity=DEFAULT_IDENTITY, memory_store=store)
        messages = assembler.assemble("display settings")
        system = messages[0].content
        self.assertIn("likes dark mode", system)
        self.assertIn("Importance 4", system)

    def test_includes_summaries(self):
        store = _FakeMemoryStore(summaries=[
            {"title": "Project chat", "summary": "Discussed the AETHRON redesign."},
        ])
        assembler = ContextAssembler(identity=DEFAULT_IDENTITY, memory_store=store)
        messages = assembler.assemble("hello")
        system = messages[0].content
        self.assertIn("Project chat", system)
        self.assertIn("AETHRON redesign", system)

    def test_handles_missing_memory_store_gracefully(self):
        assembler = ContextAssembler(identity=DEFAULT_IDENTITY, memory_store=None)
        messages = assembler.assemble("test")
        self.assertEqual(messages[0].role, "system")
        self.assertEqual(messages[-1].role, "user")
        self.assertEqual(len(messages), 2)

    def test_handles_memory_store_errors_gracefully(self):
        class BrokenStore:
            def get_recent_messages(self, limit=12):
                raise RuntimeError("db down")
            def get_relevant_memories(self, query, limit=5):
                raise RuntimeError("db down")
            def get_conversation_summaries(self, limit=20):
                raise RuntimeError("db down")

        assembler = ContextAssembler(identity=DEFAULT_IDENTITY, memory_store=BrokenStore())
        messages = assembler.assemble("test")
        self.assertEqual(messages[0].role, "system")
        self.assertEqual(messages[-1].role, "user")

    def test_history_is_capped(self):
        store = _FakeMemoryStore(messages=[
            {"role": "user", "content": f"msg {i}"} for i in range(50)
        ])
        assembler = ContextAssembler(identity=DEFAULT_IDENTITY, memory_store=store)
        messages = assembler.assemble("final", history_limit=5)
        user_msgs = [m for m in messages if m.role == "user" and m.content.startswith("msg ")]
        # at most history_limit (5) of the old user messages, plus the final one
        self.assertLessEqual(len(user_msgs), 5 + 1)

    def test_custom_identity_appears_in_prompt(self):
        custom = AethronIdentity(name="CUSTOM", created_by="Dev", role="test assistant")
        store = _FakeMemoryStore()
        assembler = ContextAssembler(identity=custom, memory_store=store)
        messages = assembler.assemble("x")
        self.assertIn("CUSTOM", messages[0].content)
        self.assertNotIn("AETHRON", messages[0].content)


if __name__ == "__main__":
    unittest.main()
