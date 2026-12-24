"""Phase 10.19 — Voice-to-Action Integration, Telemetry & Latency Tests."""

from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.intelligence.identity import DEFAULT_IDENTITY, build_system_prompt
from core.intelligence.orchestrator import AethronOrchestrator
from desktop.akari_orb import ORB_MIC_NO_INPUT, ORB_STANDBY, classify_orb_state


class TestPhase1019VoiceAction(unittest.TestCase):
    def test_01_akari_prefixed_commands_bypass_llm_and_execute_fast(self) -> None:
        mock_provider = MagicMock()
        orch = AethronOrchestrator(provider=mock_provider)
        fake_ok = SimpleNamespace(status="completed_unverified", output="Launched Chrome", error="")

        phrases = [
            "Akari, open Chrome and play a Justin Bieber song on YouTube.",
            "Hey Akira, please open Chrome and play a Justin Bieber song on YouTube.",
            "Can you play a Justin Bieber song on YouTube?",
        ]
        with patch("core.automation.user_directed.open_url_in_default_browser", return_value=fake_ok) as mock_open:
            t0 = time.monotonic()
            for phrase in phrases:
                reply = orch.process(phrase)
                self.assertIn("[completed_unverified]", reply)
                self.assertNotIn("text-based ai", reply.lower())
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            self.assertEqual(mock_open.call_count, len(phrases))
            mock_provider.chat.assert_not_called()
            self.assertLess(elapsed_ms, 500.0)

        t1 = time.monotonic()
        clock_reply = orch.process("Akari, what time is it?")
        clock_ms = (time.monotonic() - t1) * 1000.0
        self.assertTrue(any(tag in clock_reply for tag in ("AM", "PM")))
        self.assertLess(clock_ms, 200.0)
        mock_provider.chat.assert_not_called()

    def test_02_system_prompt_declares_real_desktop_capabilities(self) -> None:
        prompt = build_system_prompt(DEFAULT_IDENTITY)
        self.assertIn("NOT a text-only AI", prompt)
        self.assertIn("WhatsApp actions always require explicit user approval", prompt)

    def test_03_orb_detects_mic_open_with_no_audio_frames(self) -> None:
        base = {
            "running": True, "state": "standby",
            "mic_enabled": True, "mic_stream_open": True, "wake_listener_running": True,
        }
        self.assertEqual(classify_orb_state({**base, "frames_processed": 0, "uptime_s": 5.0}), ORB_MIC_NO_INPUT)
        self.assertEqual(classify_orb_state({**base, "frames_processed": 42, "uptime_s": 5.0}), ORB_STANDBY)


if __name__ == "__main__":
    unittest.main()
