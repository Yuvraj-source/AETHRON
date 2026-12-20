"""Speech-to-text for AETHRON using the existing faster-whisper architecture.

Listens to the microphone until silence is detected, then transcribes the
captured audio. Returns an empty string when no intelligible speech is
heard so the Core is never fed meaningless transcripts.

Degrades gracefully when faster-whisper, numpy, sounddevice, or the
Whisper model are unavailable.
"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from pathlib import Path

try:
    import numpy as np
    from faster_whisper import WhisperModel

    _STT_DEPS_AVAILABLE = True
except Exception:  # pragma: no cover - environment-dependent
    np = None
    WhisperModel = None
    _STT_DEPS_AVAILABLE = False

from core.audio.audio_manager import open_input_stream


SAMPLE_RATE = 16000
BLOCK_SIZE = 4000
LISTEN_TIMEOUT = 15

MODEL_NAME = "base.en"
MODEL_DIRECTORY = str(Path(__file__).resolve().parents[2] / "models" / "Whisper")

SPEECH_THRESHOLD = 0.005
SILENCE_DURATION = 1.2

_model = None
_stop_event = threading.Event()


def stop() -> None:
    """Request cancellation of an in-progress listen.

    Safe to call from another thread. The next :func:`listen_once` call
    clears the request.
    """
    _stop_event.set()


def reset() -> None:
    """Clear any pending stop request before a fresh listen."""
    _stop_event.clear()


def _get_model():
    global _model

    if not _STT_DEPS_AVAILABLE or WhisperModel is None:
        return None

    if _model is None:
        try:
            print(f"AETHRON: Loading Whisper model ({MODEL_NAME})...")
            _model = WhisperModel(
                MODEL_NAME,
                device="cpu",
                compute_type="int8",
                cpu_threads=6,
                download_root=MODEL_DIRECTORY,
            )
            print("AETHRON: Whisper ready.")
        except Exception as error:  # pragma: no cover - environment-dependent
            print("[STT skipped] Could not load Whisper model: %s" % error)
            _model = None
    return _model


def listen_once(timeout=LISTEN_TIMEOUT):
    """Listen for speech and return the transcript, or ``""`` on none.

    Listening stops when silence of ``SILENCE_DURATION`` seconds is
    detected, the overall ``timeout`` elapses, or :func:`stop` is called.
    Empty or unintelligible transcripts are not returned to the Core.
    """
    reset()

    if not _STT_DEPS_AVAILABLE or np is None:
        print(
            "[STT skipped] Speech-to-text dependencies (numpy, "
            "faster_whisper) are not installed."
        )
        return ""

    model = _get_model()
    if model is None:
        return ""

    audio_queue = queue.Queue(maxsize=64)

    def audio_callback(indata, frames, time_info, status):
        try:
            audio_queue.put_nowait(bytes(indata))
        except Exception:
            pass
        if status:
            print("Audio status:", status)

    print("\nAETHRON: Listening...")

    start_time = time.monotonic()
    speech_started = False
    silence_time = 0.0

    pre_roll = deque(maxlen=2)
    captured_audio = []

    try:
        with open_input_stream(
            blocksize=BLOCK_SIZE,
            callback=audio_callback,
        ):
            while time.monotonic() - start_time < timeout:
                if _stop_event.is_set():
                    print("\nAETHRON: Listening cancelled.")
                    return ""

                try:
                    block = audio_queue.get(timeout=0.25)
                except Exception:
                    continue

                samples = np.frombuffer(
                    block,
                    dtype=np.int16,
                ).astype(np.float32) / 32768.0

                if samples.size == 0:
                    continue

                rms = float(np.sqrt(np.mean(samples ** 2)))

                if not speech_started:
                    pre_roll.append(samples.copy())

                    if rms >= SPEECH_THRESHOLD:
                        speech_started = True
                        captured_audio.extend(list(pre_roll))
                        pre_roll.clear()

                        print("AETHRON: Speech detected.")

                    continue

                captured_audio.append(samples.copy())

                if rms < SPEECH_THRESHOLD:
                    silence_time += len(samples) / SAMPLE_RATE
                else:
                    silence_time = 0.0

                if silence_time >= SILENCE_DURATION:
                    break
    except RuntimeError as error:
        # No usable microphone: surface a clear error without crashing.
        print("[STT error] %s" % error)
        return ""
    except Exception as error:  # pragma: no cover - environment-dependent
        print("[STT error] Microphone access failed: %s" % error)
        return ""

    if not captured_audio:
        print("AETHRON: No speech detected.")
        return ""

    if _stop_event.is_set():
        print("\nAETHRON: Listening cancelled.")
        return ""

    audio = np.concatenate(captured_audio)

    print("AETHRON: Transcribing...")

    try:
        segments, info = model.transcribe(
            audio,
            language="en",
            beam_size=5,
            vad_filter=True,
        )
    except Exception as error:  # pragma: no cover - environment-dependent
        print("[STT error] Transcription failed: %s" % error)
        return ""

    if _stop_event.is_set():
        print("\nAETHRON: Listening cancelled.")
        return ""

    recognised_text = " ".join(
        segment.text.strip()
        for segment in segments
        if segment.text.strip()
    ).strip()

    if recognised_text:
        print("YOU:", recognised_text)
        return recognised_text

    print("AETHRON: Speech could not be transcribed.")
    return ""


if __name__ == "__main__":
    try:
        while True:
            text = listen_once()
            if text:
                print("Recognised:", text)

    except KeyboardInterrupt:
        print("\nAETHRON: Speech recognition stopped.")
