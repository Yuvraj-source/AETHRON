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
            while time.time() < deadline and len(processed) < 2:
                time.sleep(0.05)
            self.assertEqual(processed, ["Open YouTube", "What time is it?"])
            self.assertIn("I'm here, Master Yuvi.", spoken)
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

    def test_wake_phrase_rejects_bare_a_curry_and_generic_speech(self) -> None:
        from core.voice.wake_listener import matches_wake_phrase

        for positive in ("hey akari", "hey akira", "akari", "akira", "hey a corey", "hey a curry"):
            self.assertTrue(matches_wake_phrase(positive), f"Should wake on {positive!r}")
        for negative in ("a curry", "curry", "carrie", "corey", "i want a curry", "hello world", "[unk]"):
            self.assertFalse(matches_wake_phrase(negative), f"Must NOT wake on {negative!r}")


if __name__ == "__main__":
    unittest.main()
