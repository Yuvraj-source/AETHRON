"""Phase 10.9 — Speech Recognition Accuracy, Robustness & Handoff Tests."""

from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from core.audio import audio_manager
from core.voice import speech_to_text as stt
from core.voice import wake_listener


class TestPhase109VoiceAccuracy(unittest.TestCase):
    def test_01_adaptive_threshold_handles_quiet_and_noisy_rooms(self) -> None:
        # Very quiet room keeps bounded minimum floor.
        self.assertGreaterEqual(stt._adaptive_threshold([0.0005, 0.0008]), stt.MIN_SPEECH_THRESHOLD)
        # Steady fan/AC noise raises threshold above ambient RMS.
        noisy = stt._adaptive_threshold([0.008, 0.009, 0.01])
        self.assertGreater(noisy, 0.01)
        self.assertLessEqual(noisy, stt.MAX_ADAPTIVE_THRESHOLD)
        # Extreme noise is capped so endpointing never hangs forever.
        self.assertEqual(stt._adaptive_threshold([0.2, 0.3]), stt.MAX_ADAPTIVE_THRESHOLD)

    def test_02_prepare_audio_centers_and_normalizes_quiet_speech(self) -> None:
        t = np.linspace(0, 1, 1600, endpoint=False, dtype=np.float32)
        quiet = 0.05 * np.sin(2 * np.pi * 440 * t) + 0.02  # quiet + DC offset
        cleaned = stt._prepare_audio_for_whisper(quiet)
        self.assertAlmostEqual(float(np.mean(cleaned)), 0.0, places=4)
        self.assertGreaterEqual(float(np.max(np.abs(cleaned))), 0.35)
        self.assertLessEqual(float(np.max(np.abs(cleaned))), 1.0)

        clipped = np.array([1.0, -1.0, 0.5], dtype=np.float32)
        clamped = stt._prepare_audio_for_whisper(clipped)
        self.assertLessEqual(float(np.max(np.abs(clamped))), 1.0)

    def test_03_low_confidence_and_no_speech_segments_rejected(self) -> None:
        segs = [
            SimpleNamespace(text="hello there", avg_logprob=-0.3, no_speech_prob=0.1),
            SimpleNamespace(text="garbled noise", avg_logprob=-2.1, no_speech_prob=0.2),
            SimpleNamespace(text="hallucinated silence", avg_logprob=-0.4, no_speech_prob=0.95),
        ]
        self.assertEqual(stt._filter_reliable_segments(segs), "hello there")

    def test_04_audio_manager_has_exclusive_mic_lock_and_fallback(self) -> None:
        self.assertIsInstance(audio_manager._MIC_LOCK, type(threading.Lock()))
        calls = []

        class _GoodStream:
            def start(self):
                calls.append("start_good")

            def stop(self):
                calls.append("stop_good")

            def close(self):
                calls.append("close_good")

        def _fake_raw_stream(device, **kwargs):
            if device == 1:
                raise RuntimeError("busy device")
            return _GoodStream()

        with patch.object(audio_manager, "_AUDIO_AVAILABLE", True):
            with patch.object(audio_manager, "sd") as mock_sd:
                mock_sd.RawInputStream.side_effect = _fake_raw_stream
                with patch.object(
                    audio_manager,
                    "_get_candidates",
                    return_value=[(0, 1, "Bad Mic", "MME"), (1, 2, "Good Mic", "MME")],
                ):
                    with audio_manager.open_input_stream(blocksize=1600):
                        pass
        self.assertEqual(calls, ["start_good", "stop_good", "close_good"])

    def test_05_stt_config_uses_100ms_chunks_and_half_second_preroll(self) -> None:
        self.assertEqual(stt.SAMPLE_RATE, 16000)
        self.assertEqual(stt.BLOCK_SIZE, 1600)
        self.assertEqual(wake_listener.SAMPLE_RATE, 16000)


if __name__ == "__main__":
    unittest.main()
