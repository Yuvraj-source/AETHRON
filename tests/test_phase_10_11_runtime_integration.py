"""Phase 10.11 — Deep Runtime Integration & Observability Regression Tests."""

from __future__ import annotations

import logging
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from core.intelligence.providers.base import AIProviderCapability
from core.research.research_engine import ResearchEngine
from core.voice import speech_to_text as stt


class TestPhase1011RuntimeIntegration(unittest.TestCase):
    def test_01_research_engine_logs_provider_fallback_instead_of_swallowing(self) -> None:
        bad_provider = MagicMock()
        bad_provider.capabilities = {AIProviderCapability.JSON_OUTPUT}
        bad_provider.chat.side_effect = RuntimeError("provider boom")
        eng = ResearchEngine(search_provider=MagicMock(search=lambda q, max_results=5: []), ai_provider=bad_provider)
        with self.assertLogs("core.research.research_engine", level=logging.DEBUG) as cm:
            queries = eng._plan_queries("What is Python?", [])
        self.assertTrue(queries)
        self.assertTrue(any("falling back" in line or "fell back" in line for line in cm.output))

    def test_02_research_engine_logs_malformed_query_json(self) -> None:
        prov = MagicMock()
        prov.chat.return_value = SimpleNamespace(content="{not valid json")
        eng = ResearchEngine(search_provider=MagicMock(), ai_provider=prov)
        with self.assertLogs("core.research.research_engine", level=logging.DEBUG) as cm:
            out = eng._plan_queries_with_provider("What is Python?", [])
        self.assertIsNone(out)
        self.assertTrue(any("Malformed query-plan JSON" in line for line in cm.output))

    def test_03_stt_accepts_raw_pcm_bytes_from_wake_word_handoff(self) -> None:
        # Simulate trailing int16 PCM bytes returned by wake_listener.wait_for_wake_word(return_trailing_audio=True).
        pcm = (np.zeros(1600, dtype=np.int16)).tobytes()
        fake_model = MagicMock()
        fake_model.transcribe.return_value = ([SimpleNamespace(text="open calculator", avg_logprob=-0.2, no_speech_prob=0.05)], None)

        class _FakeStream:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch.object(stt, "_STT_DEPS_AVAILABLE", True):
            with patch.object(stt, "_get_model", return_value=fake_model):
                with patch.object(stt, "open_input_stream", return_value=_FakeStream()):
                    with patch.object(stt, "LISTEN_TIMEOUT", 0.05):
                        transcript = stt.listen_once(timeout=0.05, initial_audio=pcm)

        self.assertEqual(transcript, "open calculator")
        self.assertTrue(fake_model.transcribe.called)


if __name__ == "__main__":
    unittest.main()
