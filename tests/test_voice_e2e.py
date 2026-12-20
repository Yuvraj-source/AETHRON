"""Deterministic Phase 3.3 voice interaction & desktop E2E tests.

Covers cancellation, empty/failed transcription, mic errors, TTS errors,
overlapping speak/listen turn-taking, shared Core identity/memory/safety
between voice and text, provider switching, and UI state recovery.

No real microphone capture or speaker output is performed here.
"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.intelligence.identity import DEFAULT_IDENTITY
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse
from core.intelligence.safety import SafetyPolicy
from desktop.controller import (
    DesktopController,
    STATE_READY,
    STATE_UNAVAILABLE,
)


class _FakeProvider(AIProvider):
    def __init__(self, name="ollama", model="fake", response="Reply from Core.", available=True):
        super().__init__(model=model)
        self._name = name
        self._response = response
        self._available = available
        self.calls = []

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return self._available

    def chat(self, messages, **options):
        self.calls.append(list(messages))
        return AIResponse(content=self._response, provider=self._name, model=self.model)


class _FakeMemoryStore:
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


class DesktopVoiceE2ETests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.settings_path = Path(self.tmpdir.name) / "settings.json"
        self.mem = _FakeMemoryStore()
        self.provider = _FakeProvider()
        self.orch = AethronOrchestrator(
            provider=self.provider,
            identity=DEFAULT_IDENTITY,
            safety=SafetyPolicy(),
        )
        self.orch.context.memory_store = self.mem
        self.spoken = []
        self.tts_stop_count = 0
        self.stt_stop_count = 0

    def tearDown(self):
        self.tmpdir.cleanup()

    def _make_controller(self, listen_fn=None, speak_fn=None):
        def _default_listen():
            return "What is my role?"

        def _default_speak(text):
            self.spoken.append(text)
            return True

        def _tts_stop():
            self.tts_stop_count += 1

        def _stt_stop():
            self.stt_stop_count += 1

        ctrl = DesktopController(
            orchestrator=self.orch,
            settings_path=self.settings_path,
            stt_listen_once=listen_fn or _default_listen,
            stt_stop=_stt_stop,
            stt_reset=lambda: None,
            tts_speak=speak_fn or _default_speak,
            tts_stop=_tts_stop,
            tts_set_mode=lambda _m: None,
        )
        return ctrl

    def test_empty_transcript_does_not_call_provider_and_recovers(self):
        ctrl = self._make_controller(listen_fn=lambda: "")
        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            t = ctrl.start_listening()
            t.join(timeout=5)
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(ctrl.state, STATE_READY)
        ctrl.shutdown()

    def test_microphone_error_recovers_gracefully(self):
        def _boom():
            raise RuntimeError("No microphone device found")

        ctrl = self._make_controller(listen_fn=_boom)
        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            t = ctrl.start_listening()
            t.join(timeout=5)
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(ctrl.state, STATE_READY)
        errs = [e for e in ctrl.drain_events() if e.kind == "system_message" and e.payload.get("level") == "error"]
        self.assertEqual(len(errs), 1)
        ctrl.shutdown()

    def test_cancelled_listen_never_sends_transcript_to_core(self):
        started = threading.Event()
        release = threading.Event()

        def _slow_listen():
            started.set()
            release.wait(timeout=2)
            return "stray cancelled transcript"

        ctrl = self._make_controller(listen_fn=_slow_listen)
        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            t = ctrl.start_listening()
            self.assertTrue(started.wait(timeout=2))
            ctrl.stop_listening()
            release.set()
            t.join(timeout=5)
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(ctrl.state, STATE_READY)
        self.assertGreaterEqual(self.stt_stop_count, 1)
        ctrl.shutdown()

    def test_listen_while_speaking_stops_tts_first(self):
        speaking = threading.Event()
        release_tts = threading.Event()

        def _slow_speak(text):
            speaking.set()
            release_tts.wait(timeout=2)
            self.spoken.append(text)
            return False

        ctrl = self._make_controller(listen_fn=lambda: "", speak_fn=_slow_speak)
        t_tts = ctrl.speak_text("Long response")
        self.assertTrue(speaking.wait(timeout=2))
        t_stt = ctrl.start_listening()
        self.assertGreaterEqual(self.tts_stop_count, 1)
        release_tts.set()
        t_tts.join(timeout=5)
        t_stt.join(timeout=5)
        self.assertEqual(ctrl.state, STATE_READY)
        ctrl.shutdown()

    def test_listen_blocked_while_thinking_prevents_duplicate_requests(self):
        ctrl = self._make_controller()
        ctrl._busy_chat = True
        self.assertIsNone(ctrl.start_listening())
        evs = [e for e in ctrl.drain_events() if e.kind == "system_message"]
        self.assertTrue(any("wait" in e.payload["text"].lower() for e in evs))
        ctrl._busy_chat = False
        ctrl.shutdown()

    def test_tts_returning_false_recovers_to_ready(self):
        ctrl = self._make_controller(speak_fn=lambda _t: False)
        t = ctrl.speak_text("Hello")
        t.join(timeout=5)
        self.assertEqual(ctrl.state, STATE_READY)
        self.assertFalse(ctrl.is_speaking)
        ctrl.shutdown()

    def test_voice_and_text_share_context_and_respect_tts_toggle(self):
        ctrl = self._make_controller(listen_fn=lambda: "Voice turn question")
        ctrl.set_voice_output(False)
        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            t1 = ctrl.send_message("Text turn message")
            t1.join(timeout=5)
            self.assertEqual(self.spoken, [])  # TTS disabled

            ctrl.set_voice_output(True)
            t2 = ctrl.start_listening()
            t2.join(timeout=5)
            deadline = time.time() + 5
            while time.time() < deadline and not self.spoken:
                time.sleep(0.05)

        self.assertEqual(len(self.mem.messages), 4)
        self.assertEqual(self.mem.messages[0]["content"], "Text turn message")
        self.assertEqual(self.mem.messages[2]["content"], "Voice turn question")
        self.assertEqual(self.spoken, ["Reply from Core."])
        ctrl.shutdown()

    def test_provider_unavailable_during_voice_reports_unavailable(self):
        self.provider._available = False
        ctrl = self._make_controller(listen_fn=lambda: "Explain gravity simply.")
        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            t = ctrl.start_listening()
            t.join(timeout=5)
            deadline = time.time() + 5
            while time.time() < deadline and ctrl.state != STATE_UNAVAILABLE:
                time.sleep(0.05)
        self.assertEqual(ctrl.state, STATE_UNAVAILABLE)
        self.assertEqual(self.provider.calls, [])
        ctrl.shutdown()

    def test_stt_respects_stop_event_after_transcribe(self):
        from core.voice import speech_to_text as stt

        fake_np = MagicMock()
        fake_np.int16 = "int16"
        fake_np.float32 = "float32"
        fake_arr = MagicMock()
        fake_arr.size = 4000
        fake_arr.__truediv__.return_value = fake_arr
        fake_np.frombuffer.return_value.astype.return_value = fake_arr
        fake_np.mean.return_value = 0.05
        fake_np.sqrt.return_value = 0.05
        fake_np.concatenate.return_value = fake_arr

        class _StreamCtx:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def _fake_open_stream(blocksize, callback):
            callback(b"\x01\x00" * 100, 100, None, None)
            return _StreamCtx()

        fake_seg = MagicMock()
        fake_seg.text = "should be dropped"
        fake_model = MagicMock()

        def _transcribe(*a, **kw):
            stt._stop_event.set()
            return ([fake_seg], None)

        fake_model.transcribe.side_effect = _transcribe

        with (
            patch.object(stt, "_STT_DEPS_AVAILABLE", True),
            patch.object(stt, "np", fake_np),
            patch.object(stt, "_get_model", return_value=fake_model),
            patch.object(stt, "open_input_stream", side_effect=_fake_open_stream),
            patch.object(stt, "SILENCE_DURATION", 0.0),
        ):
            # Trigger silence branch after one block so transcribe runs.
            fake_np.sqrt.side_effect = [0.05, 0.001, 0.001]
            result = stt.listen_once(timeout=1.0)
        self.assertEqual(result, "")
        stt.reset()


if __name__ == "__main__":
    unittest.main()
