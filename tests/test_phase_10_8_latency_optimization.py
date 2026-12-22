"""Phase 10.8 — Latency Optimization Regression Tests."""

from __future__ import annotations

import tempfile
import unittest

from core.intelligence.orchestrator import AethronOrchestrator, _should_extract_memories
from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse


class _CountingProvider(AIProvider):
    def __init__(self) -> None:
        super().__init__(model="counting-mock")
        self.calls = []

    @property
    def name(self) -> str:
        return "counting"

    @property
    def capabilities(self) -> set:
        return {AIProviderCapability.CHAT, AIProviderCapability.MEMORY_EXTRACTION}

    def is_available(self) -> bool:
        return True

    def chat(self, messages, **options):
        self.calls.append("chat")
        return AIResponse(content="Short reply.", provider=self.name, model=self.model)

    def extract_memories(self, user_message: str):
        self.calls.append("extract_memories")
        return []


class TestPhase108LatencyOptimization(unittest.TestCase):
    def test_01_should_extract_memories_gates_factual_questions_only(self) -> None:
        self.assertFalse(_should_extract_memories("What is 2+2? Reply briefly."))
        self.assertFalse(_should_extract_memories("What is photosynthesis in one sentence?"))
        self.assertTrue(_should_extract_memories("I prefer concise bullet summaries."))
        self.assertTrue(_should_extract_memories("Remember that my project is AETHRON."))
        self.assertTrue(_should_extract_memories("I am working on Python 3.12."))
        self.assertTrue(_should_extract_memories("Save this preference.", intent="memory_request"))

    def test_02_orchestrator_skips_redundant_extraction_on_pure_factual_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prov = _CountingProvider()
            orch = AethronOrchestrator(provider=prov, runtime_db_dir=tmp)
            orch.process("What is 2+2? Reply briefly.")
            self.assertEqual(prov.calls, ["chat"])

    def test_03_orchestrator_keeps_extraction_on_personal_preference_statement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prov = _CountingProvider()
            orch = AethronOrchestrator(provider=prov, runtime_db_dir=tmp)
            orch.process("I prefer concise bullet summaries for my notes.")
            self.assertEqual(prov.calls, ["chat", "extract_memories"])


if __name__ == "__main__":
    unittest.main()
