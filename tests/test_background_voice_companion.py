"""Tests for Always-On Background Akari Voice Companion & Windows Startup Manager."""

from __future__ import annotations

import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.voice.companion_client import CompanionClient
from core.voice.companion_service import (
    STATE_MUTED,
    STATE_STANDBY,
    VoiceCompanionService,
)
from core.voice.windows_startup import (
    disable_startup,
    enable_startup,
    is_startup_enabled,
    startup_status,
)
from desktop.settings import DesktopSettings, load_settings, save_settings


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestWindowsStartupManager(unittest.TestCase):
    def test_enable_status_and_disable_in_temp_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp) / "Startup"
            repo = Path(tmp) / "repo"
            pyw = repo / ".venv" / "Scripts" / "pythonw.exe"
            pyw.parent.mkdir(parents=True, exist_ok=True)
            pyw.write_bytes(b"")

            self.assertFalse(is_startup_enabled(sdir))
            en = enable_startup(startup_dir=sdir, repo_root=repo)
            self.assertTrue(en["ok"])
            self.assertTrue(is_startup_enabled(sdir))

            vbs = Path(en["path"]).read_text(encoding="utf-8")
            self.assertIn("core.voice.companion_service", vbs)
            self.assertIn("pythonw.exe", vbs)

            st = startup_status(startup_dir=sdir, repo_root=repo)
            self.assertTrue(st["enabled"])
            self.assertTrue(st["pythonw_exists"])

            dis = disable_startup(startup_dir=sdir)
            self.assertTrue(dis["ok"])
            self.assertFalse(is_startup_enabled(sdir))


class TestBackgroundVoiceCompanionService(unittest.TestCase):
    def test_single_instance_ipc_controls_and_mute(self) -> None:
        port = _free_port()
        wake_calls = {"n": 0}

        def fake_wake(return_trailing_audio=True, on_status=None):
            wake_calls["n"] += 1
            time.sleep(0.05)
            return None

        svc1 = VoiceCompanionService(
            port=port,
            orchestrator=MagicMock(),
            wake_wait_fn=fake_wake,
            wake_stop_fn=lambda: None,
            stt_listen_fn=lambda initial_audio=None: "",
            tts_speak_fn=lambda text: True,
        )
        self.assertTrue(svc1.start(block=False))
        try:
            # Second instance cannot bind the same single-instance port.
            svc2 = VoiceCompanionService(port=port, wake_wait_fn=fake_wake)
            self.assertFalse(svc2.start(block=False))

            client = CompanionClient(port=port)
            self.assertTrue(client.is_running())

            st = client.get_status()
            self.assertIsNotNone(st)
            self.assertTrue(st["running"])
            self.assertTrue(st["mic_enabled"])

            # Privacy mute immediately releases/disables microphone standby.
            self.assertTrue(client.set_mic_enabled(False))
            st_muted = client.get_status()
            self.assertFalse(st_muted["mic_enabled"])
            self.assertEqual(st_muted["state"], STATE_MUTED)

            # Re-enable returns to standby.
            self.assertTrue(client.set_mic_enabled(True))
            st_on = client.get_status()
            self.assertTrue(st_on["mic_enabled"])
            self.assertEqual(st_on["state"], STATE_STANDBY)
        finally:
            svc1.stop()

    def test_multi_turn_voice_session_without_ui(self) -> None:
        port = _free_port()
        wake_calls = {"n": 0}
        stt_seq = ["Open YouTube", "What time is it?", "", ""]
        stt_idx = {"i": 0}
        spoken = []
        processed = []

        def fake_wake(return_trailing_audio=True, on_status=None):
            wake_calls["n"] += 1
            if wake_calls["n"] == 1:
                return b"\x00\x00"
            time.sleep(0.05)
            return None

        def fake_stt(initial_audio=None):
            i = stt_idx["i"]
            stt_idx["i"] += 1
            return stt_seq[i] if i < len(stt_seq) else ""

        orch = MagicMock()
        orch.process.side_effect = lambda msg: (processed.append(msg) or f"Done: {msg}")

        svc = VoiceCompanionService(
            port=port,
            orchestrator=orch,
            wake_wait_fn=fake_wake,
            wake_stop_fn=lambda: None,
            stt_listen_fn=fake_stt,
            tts_speak_fn=lambda text: (spoken.append(text) or True),
            idle_timeout_s=10.0,
            max_empty_turns=2,
        )
        self.assertTrue(svc.start(block=False))
        try:
            deadline = time.time() + 4.0
            while time.time() < deadline and len(spoken) < 3:
                time.sleep(0.05)
            self.assertEqual(processed, ["Open YouTube", "What time is it?"])
            self.assertIn("I'm here. Listening.", spoken)
            self.assertIn("Done: Open YouTube", spoken)
            self.assertIn("Done: What time is it?", spoken)
            # Only one wake phrase required for both commands!
            self.assertEqual(wake_calls["n"], 1)
        finally:
            svc.stop()

    def test_settings_persist_background_companion_prefs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "desktop_settings.json"
            s = DesktopSettings(keep_voice_service_running=False, mic_enabled=False)
            self.assertTrue(save_settings(s, path))
            loaded = load_settings(path)
            self.assertFalse(loaded.keep_voice_service_running)
            self.assertFalse(loaded.mic_enabled)

    def test_wake_phrase_strict_complete_phrase_only(self) -> None:
        from core.voice.wake_listener import is_confident_wake_result, matches_wake_phrase

        for positive in ("hey akira", "Hey Akira", "hey akari", "Hey Akari", "hey akira!"):
            self.assertTrue(matches_wake_phrase(positive), f"Should wake on {positive!r}")
        for negative in (
            "akira", "akari", "hey", "hi akira", "akira hey",
            "hey carry", "hey curry", "hey carrie", "hey corey",
            "hey a curry", "hey a carrie", "a curry", "curry",
            "carrie", "corey", "i want a curry", "hello world",
            "so hey akira open youtube", "hey akira open youtube",
            "[unk]", "", "   ",
        ):
            self.assertFalse(matches_wake_phrase(negative), f"Must NOT wake on {negative!r}")

        # Confidence & word-order checks
        self.assertTrue(is_confident_wake_result({
            "text": "hey akira",
            "result": [{"word": "hey", "conf": 0.91}, {"word": "akira", "conf": 0.88}],
        }))
        self.assertFalse(is_confident_wake_result({
            "text": "hey akira",
            "result": [{"word": "hey", "conf": 0.60}, {"word": "akira", "conf": 0.60}],
        }))
        self.assertFalse(is_confident_wake_result({
            "text": "hey akira",
            "result": [{"word": "hey", "conf": 0.95}, {"word": "akira", "conf": 0.40}],
        }))
        self.assertFalse(is_confident_wake_result({
            "text": "akira hey",
            "result": [{"word": "akira", "conf": 0.95}, {"word": "hey", "conf": 0.95}],
        }))
        self.assertFalse(is_confident_wake_result({
            "text": "hey",
            "result": [{"word": "hey", "conf": 0.99}],
        }))

    def test_concurrent_tts_interrupt_and_stale_speech_suppression(self) -> None:
        import threading as _th
        from core.voice.companion_service import _is_likely_echo

        self.assertTrue(_is_likely_echo("stop", "Please stop and wait for me."))
        self.assertFalse(_is_likely_echo("stop talking", "Please stop talking now."))
        self.assertFalse(_is_likely_echo("cancel", "Hello there, how can I help?"))

        started = _th.Event()
        stopped = _th.Event()
        spoken = []

        def fake_tts(text: str) -> bool:
            spoken.append(text)
            started.set()
            stopped.wait(timeout=3.0)
            return not stopped.is_set()

        svc = VoiceCompanionService(
            port=_free_port(),
            orchestrator=MagicMock(),
            tts_speak_fn=fake_tts,
            tts_stop_fn=stopped.set,
        )
        tts_thread = _th.Thread(target=svc._tts_worker_loop, daemon=True)
        tts_thread.start()
        try:
            old_gen = svc._current_speech_gen()
            self.assertTrue(svc._enqueue_speech("Long response that should be interrupted.", gen=old_gen))
            self.assertTrue(started.wait(timeout=1.5), "TTS worker should start speaking")

            # Enqueue a stale follow-up with the old generation, then interrupt!
            svc._enqueue_speech("Stale queued response.", gen=old_gen)
            svc._execute_control_command("stop_speaking", source="test")
            self.assertTrue(stopped.is_set(), "tts_stop_fn must fire immediately")
            self.assertTrue(svc._tts_queue.empty(), "Pending speech queue must be cleared")
            # Stale generation must be rejected from re-enqueuing.
            self.assertFalse(svc._enqueue_speech("Late LLM reply.", gen=old_gen))
            self.assertEqual(spoken, ["Long response that should be interrupted."])

            # Cancel bumps both speech_gen and task_gen.
            t0 = svc._current_task_gen()
            s0 = svc._current_speech_gen()
            svc._execute_control_command("cancel", source="test")
            self.assertGreater(svc._current_task_gen(), t0)
            self.assertGreater(svc._current_speech_gen(), s0)
        finally:
            svc.stop()
            tts_thread.join(timeout=1.5)

    def test_unified_session_timeouts_and_akira_shutdown_phrase(self) -> None:
        from core.voice.companion_service import (
            COMMAND_WAIT_TIMEOUT_S,
            CONTROL_GRAMMAR_PHRASES,
            SESSION_IDLE_TIMEOUT_S,
            classify_control_command,
        )

        self.assertEqual(COMMAND_WAIT_TIMEOUT_S, 30.0)
        self.assertEqual(SESSION_IDLE_TIMEOUT_S, 1800.0)
        self.assertIn("akira shut down", CONTROL_GRAMMAR_PHRASES)
        self.assertEqual(classify_control_command("Akira shut down"), "shutdown")
        self.assertTrue(DesktopSettings().keep_voice_service_running)

        svc = VoiceCompanionService(port=_free_port(), orchestrator=MagicMock())
        # Before first command: waits up to 30s, then returns to standby.
        self.assertIsNone(svc.evaluate_session_timeout(100.0 + 29.9, session_started_at=100.0, last_activity_at=100.0, has_handled_command=False))
        self.assertEqual(
            svc.evaluate_session_timeout(100.0 + 30.0, session_started_at=100.0, last_activity_at=100.0, has_handled_command=False),
            "command_wait_timeout",
        )
        # After valid command: stays open for follow-up up to 30 minutes (1800s).
        self.assertIsNone(svc.evaluate_session_timeout(100.0 + 600.0, session_started_at=100.0, last_activity_at=100.0 + 500.0, has_handled_command=True))
        self.assertEqual(
            svc.evaluate_session_timeout(100.0 + 1800.0, session_started_at=100.0, last_activity_at=100.0 + 1700.0, has_handled_command=True),
            "session_timeout",
        )

    def test_false_voice_interrupt_controls_rejected(self) -> None:
        from core.voice.companion_service import (
            CONTROL_GRAMMAR_PHRASES,
            classify_control_command,
            is_confident_control_result,
        )

        # Bare generic phrases MUST NOT be in continuous Vosk interrupt grammar.
        for banned in ("mute microphone", "mute mic", "shut down", "shutdown", "turn off", "power off", "stop listening"):
            self.assertNotIn(banned, CONTROL_GRAMMAR_PHRASES)

        # Generic bare "turn off" / "power off" rejected by classifier too.
        self.assertIsNone(classify_control_command("turn off"))
        self.assertIsNone(classify_control_command("power off"))
        # Explicit STT commands still work.
        self.assertEqual(classify_control_command("mute microphone"), "mute")
        self.assertEqual(classify_control_command("Akira shut down"), "shutdown")

        # [unk]-mixed unrelated speech or TTS echo must NEVER trigger control actions.
        self.assertIsNone(is_confident_control_result({
            "text": "[unk] mute microphone [unk]",
            "result": [
                {"word": "[unk]", "conf": 0.99},
                {"word": "mute", "conf": 0.99},
                {"word": "microphone", "conf": 0.99},
                {"word": "[unk]", "conf": 0.99},
            ],
        }))
        self.assertIsNone(is_confident_control_result({
            "text": "hey akira shut down [unk]",
            "result": [
                {"word": "hey", "conf": 0.99},
                {"word": "akira", "conf": 0.99},
                {"word": "shut", "conf": 0.99},
                {"word": "down", "conf": 0.99},
                {"word": "[unk]", "conf": 0.99},
            ],
        }))

        # Partial phrases rejected.
        self.assertIsNone(is_confident_control_result({
            "text": "akira",
            "result": [{"word": "akira", "conf": 1.0}],
        }))
        self.assertIsNone(is_confident_control_result({
            "text": "hey akira",
            "result": [{"word": "hey", "conf": 1.0}, {"word": "akira", "conf": 1.0}],
        }))

        # Low-confidence detections rejected.
        self.assertIsNone(is_confident_control_result({
            "text": "akira shut down",
            "result": [
                {"word": "akira", "conf": 0.80},
                {"word": "shut", "conf": 0.78},
                {"word": "down", "conf": 0.80},
            ],
        }))
        self.assertIsNone(is_confident_control_result({
            "text": "hey akira stop talking",
            "result": [
                {"word": "hey", "conf": 0.98},
                {"word": "akira", "conf": 0.98},
                {"word": "stop", "conf": 0.60},
                {"word": "talking", "conf": 0.98},
            ],
        }))

        # Exact intended high-confidence wake-prefixed control phrases succeed.
        self.assertEqual(
            is_confident_control_result({
                "text": "akira shut down",
                "result": [
                    {"word": "akira", "conf": 0.96},
                    {"word": "shut", "conf": 0.94},
                    {"word": "down", "conf": 0.95},
                ],
            }),
            "shutdown",
        )
        self.assertEqual(
            is_confident_control_result({
                "text": "hey akira stop talking",
                "result": [
                    {"word": "hey", "conf": 0.95},
                    {"word": "akira", "conf": 0.96},
                    {"word": "stop", "conf": 0.92},
                    {"word": "talking", "conf": 0.94},
                ],
            }),
            "stop_speaking",
        )


if __name__ == "__main__":
    unittest.main()
