"""Phase 10.18A — Persistent Akari Floating Desktop Voice Indicator Tests."""

from __future__ import annotations

import socket
import tkinter as tk
import unittest
from unittest.mock import MagicMock

from desktop.akari_orb import (
    AkariFloatingOrb,
    ORB_LISTENING,
    ORB_MIC_ERROR,
    ORB_MUTED,
    ORB_PROCESSING,
    ORB_SERVICE_UNAVAILABLE,
    ORB_SPEAKING,
    ORB_STANDBY,
    ORB_WAKE_DETECTED,
    acquire_orb_instance_lock,
    classify_orb_state,
    format_orb_tooltip,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestAkariOrbStateClassification(unittest.TestCase):
    def test_unavailable_and_stale_never_show_standby(self) -> None:
        self.assertEqual(classify_orb_state(None), ORB_SERVICE_UNAVAILABLE)
        self.assertEqual(classify_orb_state({"running": False, "state": "standby"}), ORB_SERVICE_UNAVAILABLE)
        healthy = {
            "running": True, "state": "standby",
            "mic_enabled": True, "mic_stream_open": True, "wake_listener_running": True,
        }
        self.assertEqual(classify_orb_state(healthy, stale=True), ORB_SERVICE_UNAVAILABLE)

    def test_muted_and_mic_error_distinguished(self) -> None:
        self.assertEqual(
            classify_orb_state({"running": True, "state": "standby", "mic_enabled": False, "mic_stream_open": False}),
            ORB_MUTED,
        )
        self.assertEqual(
            classify_orb_state({"running": True, "state": "muted", "mic_enabled": True}),
            ORB_MUTED,
        )
        # Mic closed or wake detector stopped while enabled -> MIC_ERROR (never STANDBY!)
        self.assertEqual(
            classify_orb_state({"running": True, "state": "standby", "mic_enabled": True, "mic_stream_open": False, "wake_listener_running": True}),
            ORB_MIC_ERROR,
        )
        self.assertEqual(
            classify_orb_state({"running": True, "state": "standby", "mic_enabled": True, "mic_stream_open": True, "wake_listener_running": False}),
            ORB_MIC_ERROR,
        )

    def test_active_state_transitions(self) -> None:
        base = {"running": True, "mic_enabled": True, "mic_stream_open": True, "wake_listener_running": True}
        self.assertEqual(classify_orb_state({**base, "state": "standby"}), ORB_STANDBY)
        self.assertEqual(classify_orb_state({**base, "state": "wake_detected"}), ORB_WAKE_DETECTED)
        self.assertEqual(classify_orb_state({**base, "state": "listening"}), ORB_LISTENING)
        self.assertEqual(classify_orb_state({**base, "state": "processing"}), ORB_PROCESSING)
        self.assertEqual(classify_orb_state({**base, "state": "executing"}), ORB_PROCESSING)
        self.assertEqual(classify_orb_state({**base, "state": "speaking"}), ORB_SPEAKING)

    def test_tooltip_reports_real_telemetry(self) -> None:
        st = {
            "pid": 1234, "mic_stream_open": True, "wake_listener_running": True,
            "last_rms": 0.00042, "last_wake_phrase": "hey akari",
        }
        tip = format_orb_tooltip(st, ORB_STANDBY)
        self.assertIn("PID 1234", tip)
        self.assertIn("Mic OPEN", tip)
        self.assertIn("hey akari", tip)

    def test_duplicate_orb_instance_blocked(self) -> None:
        port = _free_port()
        g1 = acquire_orb_instance_lock(port)
        self.assertIsNotNone(g1)
        try:
            g2 = acquire_orb_instance_lock(port)
            self.assertIsNone(g2)
        finally:
            g1.close()

    def test_orb_widget_polls_and_does_not_stop_companion_on_close(self) -> None:
        client = MagicMock()
        client.get_status.return_value = {
            "running": True, "state": "standby",
            "mic_enabled": True, "mic_stream_open": True, "wake_listener_running": True,
        }
        root = tk.Tk()
        root.withdraw()
        orb = AkariFloatingOrb(client=client, root=root)
        try:
            self.assertEqual(orb.poll_once(), ORB_STANDBY)
            # Service disconnects -> immediately transitions to SERVICE_UNAVAILABLE
            client.get_status.return_value = None
            self.assertEqual(orb.poll_once(), ORB_SERVICE_UNAVAILABLE)
            # Closing orb only does NOT call shutdown_service()
            orb.close_orb_only()
            client.shutdown_service.assert_not_called()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
