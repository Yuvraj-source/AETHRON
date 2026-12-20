"""Mocked unit tests for the AETHRON voice pipeline.

No microphone, speaker, Whisper model, or Piper binary is required. All
audio/TTS/STT dependencies are mocked so these tests run in any
environment.
"""

import unittest
from unittest.mock import MagicMock, patch


class VoiceEngineModeTests(unittest.TestCase):
    def setUp(self):
        from core.voice import voice_engine as ve
        self.ve = ve
        ve.set_voice_mode("standard")

    def test_get_and_set_voice_mode(self):
        self.ve.set_voice_mode("command")
        self.assertEqual(self.ve.get_current_voice(), "command")
        self.ve.set_voice_mode("STANDARD")
        self.assertEqual(self.ve.get_current_voice(), "standard")

    def test_set_voice_mode_enum(self):
        from core.voice.voice_engine import VoiceMode
        self.ve.set_voice_mode(VoiceMode.COMMAND)
        self.assertEqual(self.ve.get_current_voice(), "command")

    def test_speak_empty_text_returns_false(self):
        self.assertFalse(self.ve.speak(""))
        self.assertFalse(self.ve.speak("   "))

    def test_stop_does_not_raise(self):
        self.ve.stop()


class VoiceEnginePyTTSX3Tests(unittest.TestCase):
    def setUp(self):
        from core.voice import voice_engine as ve
        # _tts_engine is a module-level cache; clear it so each test
        # re-instantiates the mocked engine instead of reusing a stale one.
        ve._tts_engine = None
        ve._stop_event.clear()

    @patch("core.voice.voice_engine._TTS_DEPS_AVAILABLE", True)
    @patch("core.voice.voice_engine.pyttsx3")
    def test_speak_uses_pyttsx3_and_applies_command_mode(self, mock_pyttsx3):
        from core.voice import voice_engine as ve
        ve.set_voice_mode("command")
        mock_engine = MagicMock()
        mock_pyttsx3.init.return_value = mock_engine

        result = ve.speak("hello there", mode="command")

        mock_engine.setProperty.assert_any_call("rate", 145)
        mock_engine.say.assert_called_once_with("hello there")
        mock_engine.runAndWait.assert_called_once()
        self.assertTrue(result)

    @patch("core.voice.voice_engine._TTS_DEPS_AVAILABLE", True)
    @patch("core.voice.voice_engine.pyttsx3")
    def test_standard_mode_uses_zira_rate_180(self, mock_pyttsx3):
        from core.voice import voice_engine as ve
        ve.set_voice_mode("standard")
        mock_engine = MagicMock()
        mock_pyttsx3.init.return_value = mock_engine

        ve.speak("hi", mode="standard")

        mock_engine.setProperty.assert_any_call("rate", 180)
        mock_engine.say.assert_called_once_with("hi")

    @patch("core.voice.voice_engine._TTS_DEPS_AVAILABLE", True)
    @patch("core.voice.voice_engine.pyttsx3")
    def test_speak_cancelled_returns_false(self, mock_pyttsx3):
        from core.voice import voice_engine as ve
        ve.set_voice_mode("standard")
        mock_engine = MagicMock()
        mock_pyttsx3.init.return_value = mock_engine
        # Simulate cancellation arriving mid-utterance: the documented
        # behavior is that speak() starts fresh and clears a prior request,
        # so cancel during runAndWait rather than before the call.
        mock_engine.runAndWait.side_effect = lambda: ve.stop()

        result = ve.speak("hello", mode="standard")

        self.assertFalse(result)

    @patch("core.voice.voice_engine._TTS_DEPS_AVAILABLE", True)
    @patch("core.voice.voice_engine.pyttsx3")
    def test_speak_recovers_after_cancel(self, mock_pyttsx3):
        from core.voice import voice_engine as ve
        ve.set_voice_mode("standard")
        mock_engine = MagicMock()
        mock_pyttsx3.init.return_value = mock_engine

        # First utterance cancelled mid-flight (exercises stop() acquiring
        # the engine lock while speak() is not holding it).
        mock_engine.runAndWait.side_effect = lambda: ve.stop()
        self.assertFalse(ve.speak("first", mode="standard"))

        # Next clean utterance succeeds: stop event cleared and lock released.
        mock_engine.runAndWait.side_effect = None
        self.assertTrue(ve.speak("second", mode="standard"))


class SpeechToTextTests(unittest.TestCase):
    def setUp(self):
        import core.voice.speech_to_text as stt
        self.stt = stt
        self.stt.reset()

    def test_listen_once_returns_empty_when_deps_missing(self):
        with patch("core.voice.speech_to_text._STT_DEPS_AVAILABLE", False):
            self.assertEqual(self.stt.listen_once(), "")

    def test_stop_during_listen_cancels(self):
        import threading

        import core.voice.speech_to_text as stt

        class FakeStream:
            def __enter__(self):
                # Cancel mid-listen via a timer, exercising the in-progress
                # stop path without touching a real microphone.
                threading.Timer(0.2, stt.stop).start()
                return self

            def __exit__(self, *a):
                return False

        with patch.object(stt, "_STT_DEPS_AVAILABLE", True), patch.object(
            stt, "np", __import__("numpy")
        ), patch.object(
            stt, "open_input_stream", return_value=FakeStream()
        ), patch.object(
            stt, "_get_model", return_value=MagicMock()
        ):
            self.assertEqual(stt.listen_once(timeout=5), "")

    def test_no_audio_captured_returns_empty(self):
        import core.voice.speech_to_text as stt

        class FakeStream:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch.object(stt, "_STT_DEPS_AVAILABLE", True), patch.object(
            stt, "np", __import__("numpy")
        ), patch.object(
            stt, "open_input_stream", return_value=FakeStream()
        ), patch.object(
            stt, "_get_model", return_value=None
        ):
            self.assertEqual(stt.listen_once(timeout=1), "")


class VoiceAssistantTests(unittest.TestCase):
    def setUp(self):
        import core.voice.voice_assistant as va
        self.va = va

    def test_stop_phrase_detection(self):
        self.assertTrue(self.va._is_stop_phrase("stop"))
        self.assertTrue(self.va._is_stop_phrase("EXIT"))
        self.assertTrue(self.va._is_stop_phrase("  goodbye  "))
        self.assertFalse(self.va._is_stop_phrase("hello aethron"))
        self.assertFalse(self.va._is_stop_phrase("what is the weather"))

    @patch("core.voice.voice_assistant.listen_once")
    @patch("core.voice.voice_assistant.speak")
    def test_routes_utterance_through_orchestrator(self, mock_speak, mock_listen):
        mock_orch = MagicMock()
        mock_orch.process.return_value = "Hello from Core."
        mock_listen.side_effect = ["what is your name", "stop"]

        with patch(
            "core.voice.voice_assistant.AethronOrchestrator", return_value=mock_orch
        ):
            self.va.run_voice_assistant(voice_mode="standard", max_turns=5)

        mock_orch.process.assert_called_once_with("what is your name")
        mock_speak.assert_called()
        # The stop phrase should not be processed as content.
        self.assertEqual(mock_orch.process.call_count, 1)

    @patch("core.voice.voice_assistant.listen_once")
    @patch("core.voice.voice_assistant.speak")
    def test_empty_transcript_not_sent_to_core(self, mock_speak, mock_listen):
        mock_orch = MagicMock()
        mock_orch.process.return_value = "response"
        mock_listen.return_value = ""

        with patch(
            "core.voice.voice_assistant.AethronOrchestrator", return_value=mock_orch
        ):
            self.va.run_voice_assistant(voice_mode="standard", max_turns=1)

        mock_orch.process.assert_not_called()

    @patch("core.voice.voice_assistant.listen_once")
    @patch("core.voice.voice_assistant.speak")
    def test_core_error_produces_fallback_response(self, mock_speak, mock_listen):
        mock_orch = MagicMock()
        mock_orch.process.side_effect = Exception("provider down")
        mock_listen.return_value = "tell me a joke"

        with patch(
            "core.voice.voice_assistant.AethronOrchestrator", return_value=mock_orch
        ):
            self.va.run_voice_assistant(voice_mode="standard", max_turns=1)

        mock_speak.assert_called()
        spoken = mock_speak.call_args[0][0]
        self.assertIn("problem", spoken.lower())


if __name__ == "__main__":
    unittest.main()
