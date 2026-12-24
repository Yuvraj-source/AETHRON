"""Phase 10.17 — Comprehensive Runtime Recovery, Context Integrity, Verified Execution & Continuous Voice Tests."""

from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.intelligence.context import ContextAssembler
from core.intelligence.identity import is_greeting, greeting_response
from core.intelligence.orchestrator import AethronOrchestrator
from desktop.controller import DesktopController
from desktop.settings import DesktopSettings


class TestPhase1017RuntimeRecovery(unittest.TestCase):
    def test_01_hey_akari_how_are_you_deterministic_no_battery(self) -> None:
        self.assertTrue(is_greeting("Hey Akari, how are you?"))
        self.assertTrue(is_greeting("hey akari, wassup?"))
        self.assertTrue(is_greeting("Wassup?"))
        self.assertEqual(
            greeting_response(),
            "I'm doing well, thanks for asking. How are you?",
        )

        mock_provider = MagicMock()
        orch = AethronOrchestrator(provider=mock_provider)
        reply = orch.process("Hey Akari, how are you?")
        self.assertEqual(
            reply,
            "I'm doing well, Master Yuvi. I'm here and ready to help. How are you?",
        )
        self.assertNotIn("batter", reply.lower())
        mock_provider.chat.assert_not_called()

    def test_02_context_filters_stale_battery_research_only_when_unrelated(self) -> None:
        class _BatteryMem:
            def get_recent_messages(self, limit=12):
                return [
                    {"role": "user", "content": "Research the latest battery technologies."},
                    {"role": "assistant", "content": "Solid-state batteries, lithium-air batteries, and sodium-ion batteries."},
                    {"role": "user", "content": "Remember my favorite color is indigo."},
                ]

        ca = ContextAssembler(memory_store=_BatteryMem())
        unrelated = [m.content for m in ca.assemble("Tell me a joke")]
        self.assertFalse(any("solid-state" in c.lower() for c in unrelated))
        self.assertIn("Remember my favorite color is indigo.", unrelated)

        related = [m.content for m in ca.assemble("Compare solid-state batteries")]
        self.assertTrue(any("solid-state" in c.lower() for c in related))

    def test_03_open_youtube_routes_honestly_and_blocks_whatsapp(self) -> None:
        mock_provider = MagicMock()
        orch = AethronOrchestrator(provider=mock_provider)

        fake_ok = SimpleNamespace(status="completed_unverified", output="Launched YouTube", error="")
        with patch("core.automation.windows_apps.open_url_in_default_browser", return_value=fake_ok) as mock_open:
            reply = orch.process("Open YouTube")
            mock_open.assert_called_once()
            self.assertIn("[completed_unverified]", reply)
            self.assertNotIn("homepage is now displayed", reply.lower())
            mock_provider.chat.assert_not_called()

        blocked = orch.process("Open WhatsApp")
        self.assertIn("[awaiting_approval]", blocked)
        self.assertIn("Master Yuvi, this action requires your approval because it involves WhatsApp. Do you approve?", blocked)
        cancelled = orch.process("no")
        self.assertIn("[blocked_policy]", cancelled)
        self.assertIn("Nothing was executed", cancelled)

        time_reply = orch.process("What time is it?")
        self.assertIn("Master Yuvi", time_reply)
        self.assertTrue(any(tag in time_reply for tag in ("AM", "PM")))

    def test_04_continuous_voice_session_multi_turn_and_auto_tts(self) -> None:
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
            idx = stt_idx["i"]
            stt_idx["i"] += 1
            return stt_seq[idx] if idx < len(stt_seq) else ""

        def fake_tts(text):
            spoken.append(text)
            return True

        fake_orch = MagicMock()
        fake_orch.identity = SimpleNamespace(name="AETHRON", role="companion", created_by="Yuvi")
        fake_orch._mission_engine = None
        fake_orch._mission_executor = None
        fake_orch.process.side_effect = lambda msg: (processed.append(msg) or f"Reply to: {msg}")

        ctrl = DesktopController(
            orchestrator=fake_orch,
            wake_wait_fn=fake_wake,
            wake_stop_fn=lambda: None,
            stt_listen_once=fake_stt,
            tts_speak=fake_tts,
            auto_start_wake=True,
        )
        # Explicitly keep global voice_output_enabled=False to prove voice-originated turns STILL speak!
        ctrl.settings = DesktopSettings(voice_output_enabled=False)
        try:
            deadline = time.time() + 4.0
            while time.time() < deadline and (len(processed) < 2 or len(spoken) < 3):
                time.sleep(0.05)
            # Both turns processed after ONLY ONE wake call!
            self.assertEqual(wake_calls["n"], 1)
            self.assertEqual(processed, ["Open YouTube", "What time is it?"])
            # Both voice replies were spoken audibly even though global voice_output_enabled=False!
            self.assertIn("I'm here, Master Yuvi.", spoken)
            self.assertIn("Reply to: Open YouTube", spoken)
            self.assertIn("Reply to: What time is it?", spoken)
        finally:
            ctrl.shutdown()


if __name__ == "__main__":
    unittest.main()
