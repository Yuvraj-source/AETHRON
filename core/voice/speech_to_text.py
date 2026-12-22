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
BLOCK_SIZE = 1600  # 100ms chunks for responsive endpointing (Phase 10.9)
LISTEN_TIMEOUT = 15

MODEL_NAME = "base.en"
MODEL_DIRECTORY = str(Path(__file__).resolve().parents[2] / "models" / "Whisper")

SPEECH_THRESHOLD = 0.005
MIN_SPEECH_THRESHOLD = 0.003
MAX_ADAPTIVE_THRESHOLD = 0.04
NOISE_MULTIPLIER = 2.5
SILENCE_DURATION = 1.2
MIN_SEGMENT_AVG_LOGPROB = -1.2
MAX_SEGMENT_NO_SPEECH_PROB = 0.85


def _prepare_audio_for_whisper(audio):
    """Remove DC offset and gently normalize quiet speech without amplifying clipping."""
    if np is None or audio is None or audio.size == 0:
        return audio
    centered = audio - float(np.mean(audio))
    peak = float(np.max(np.abs(centered)))
    if peak >= 0.99:
        print("[STT notice] Microphone input clipping detected; consider lowering mic gain.")
        return np.clip(centered, -1.0, 1.0)
    if 0.0015 < peak < 0.35:
        gain = min(0.75 / peak, 12.0)
        return np.clip(centered * gain, -1.0, 1.0)
    return centered


def _adaptive_threshold(noise_samples, base: float = SPEECH_THRESHOLD) -> float:
    """Compute bounded adaptive speech threshold from ambient room RMS samples."""
    if not noise_samples:
        return base
    ambient = float(sum(noise_samples) / len(noise_samples))
    return max(MIN_SPEECH_THRESHOLD, min(max(base, ambient * NOISE_MULTIPLIER), MAX_ADAPTIVE_THRESHOLD))


def _filter_reliable_segments(segments) -> str:
    """Join segments while discarding likely hallucinated/low-confidence noise."""
    kept = []
    for segment in segments:
        text = (getattr(segment, "text", "") or "").strip()
        if not text:
            continue
        avg_lp = getattr(segment, "avg_logprob", None)
        no_sp = getattr(segment, "no_speech_prob", None)
        if avg_lp is not None and avg_lp < MIN_SEGMENT_AVG_LOGPROB:
            continue
        if no_sp is not None and no_sp > MAX_SEGMENT_NO_SPEECH_PROB:
            continue
        kept.append(text)
    return " ".join(kept).strip()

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


def listen_once(timeout=LISTEN_TIMEOUT, initial_audio=None):
    """Listen for speech and return the transcript, or ``""`` on none.

    Listening stops when silence of ``SILENCE_DURATION`` seconds is
    detected, the overall ``timeout`` elapses, or :func:`stop` is called.
    Empty or unintelligible transcripts are not returned to the Core.
    ``initial_audio`` optionally prepends trailing audio captured during a
    wake-word handoff so opening words are not lost.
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

    pre_roll = deque(maxlen=5)  # 0.5s pre-roll at 100ms chunks
    noise_floor_samples = deque(maxlen=6)
    active_threshold = SPEECH_THRESHOLD
    captured_audio = []
    if initial_audio is not None:
        if isinstance(initial_audio, (bytes, bytearray, memoryview)):
            if len(initial_audio) > 0:
                init_samples = np.frombuffer(bytes(initial_audio), dtype=np.int16).astype(np.float32) / 32768.0
                if init_samples.size > 0:
                    captured_audio.append(init_samples)
                    speech_started = True
        elif getattr(initial_audio, "size", 0) > 0:
            captured_audio.append(initial_audio.astype(np.float32))
            speech_started = True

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
                    if len(noise_floor_samples) < noise_floor_samples.maxlen:
                        noise_floor_samples.append(rms)
                        active_threshold = _adaptive_threshold(list(noise_floor_samples))

                    if rms >= active_threshold:
                        speech_started = True
                        captured_audio.extend(list(pre_roll))
                        pre_roll.clear()

                        print("AETHRON: Speech detected.")

                    continue

                captured_audio.append(samples.copy())

                if rms < active_threshold:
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

    audio = _prepare_audio_for_whisper(np.concatenate(captured_audio))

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

    recognised_text = _filter_reliable_segments(segments)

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
