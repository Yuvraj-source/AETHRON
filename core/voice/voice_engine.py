"""Voice engine for AETHRON text-to-speech playback.

Renders Core-produced text to speech through the existing Piper TTS
integration when available, with a pyttsx3 (Windows SAPI5) fallback so
voice output works without the Piper binary.

Identity, personality, memory, context, safety, and provider selection
remain owned by AETHRON Core; this engine only renders text to speech.

Two voice modes are supported:

* ``STANDARD`` - natural, clear, comfortable conversational voice.
* ``COMMAND``  - deeper, slower, more powerful delivery.

Voice mode affects speech output only; it does not change AETHRON's
identity, intelligence, memory, or permissions.
"""

from __future__ import annotations

import enum
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

try:
    import sounddevice as sd
    import soundfile as sf
    import numpy as np

    from pedalboard import (
        Pedalboard,
        HighpassFilter,
        LowpassFilter,
        Distortion,
        Compressor,
        Reverb,
    )

    _AUDIO_DEPS_AVAILABLE = True
except Exception:  # pragma: no cover - environment-dependent
    sd = None
    sf = None
    np = None
    Pedalboard = HighpassFilter = LowpassFilter = Distortion = Compressor = Reverb = None
    _AUDIO_DEPS_AVAILABLE = False

try:
    import pyttsx3

    _TTS_DEPS_AVAILABLE = True
except Exception:  # pragma: no cover - environment-dependent
    pyttsx3 = None
    _TTS_DEPS_AVAILABLE = False

from core.audio.audio_manager import open_input_stream

BASE_DIR = Path(__file__).resolve().parent
VOICE_DIR = BASE_DIR / "voices"

VOICE_MODEL = VOICE_DIR / "en_US-ryan-medium.onnx"
VOICE_LENGTH_SCALE = "1.15"

# Initial interruption detection settings (Piper playback path).
INTERRUPT_RMS_THRESHOLD = 0.018
INTERRUPT_BLOCKS_REQUIRED = 2
INTERRUPT_BLOCK_SIZE = 4000


class VoiceMode(str, enum.Enum):
    STANDARD = "standard"
    COMMAND = "command"


# pyttsx3 voice configuration per mode. SAPI5 on Windows does not expose
# pitch, so mode distinction is delivered through rate + voice selection.
_VOICE_CONFIG = {
    VoiceMode.STANDARD: {
        "rate": 180,
        "voice_hint": "zira",  # clear, conversational female voice
    },
    VoiceMode.COMMAND: {
        "rate": 145,
        "voice_hint": "david",  # deeper, powerful male voice
    },
}

_current_mode = VoiceMode.STANDARD
_engine_lock = threading.Lock()   # protects _tts_engine and _active_proc
_speak_lock = threading.Lock()    # serializes utterances
_stop_event = threading.Event()
_tts_engine = None
_active_proc: Optional[subprocess.Popen] = None


def get_current_voice() -> str:
    """Return the active voice mode name (``"standard"`` or ``"command"``)."""
    return _current_mode.value


def set_voice_mode(mode) -> None:
    """Set the active voice mode.

    ``mode`` may be a :class:`VoiceMode` or a case-insensitive string.
    """
    global _current_mode
    if isinstance(mode, str):
        mode = VoiceMode(mode.lower())
    _current_mode = mode


def stop() -> None:
    """Request immediate cancellation of the current utterance.

    Safe to call from another thread. Interrupts pyttsx3, active Piper
    synthesis subprocesses, and active sounddevice playback immediately.
    """
    _stop_event.set()
    with _engine_lock:
        eng = _tts_engine
        proc = _active_proc
    if eng is not None:
        try:
            eng.stop()
        except Exception:
            pass
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass
    if _AUDIO_DEPS_AVAILABLE and sd is not None:
        try:
            sd.stop()
        except Exception:
            pass


def _get_tts_engine():
    global _tts_engine
    if not _TTS_DEPS_AVAILABLE or pyttsx3 is None:
        return None
    with _engine_lock:
        if _tts_engine is None:
            _tts_engine = pyttsx3.init()
        return _tts_engine


def _apply_mode(eng, mode: VoiceMode) -> None:
    """Apply rate and voice selection for the given mode."""
    cfg = _VOICE_CONFIG[mode]
    eng.setProperty("rate", cfg["rate"])
    try:
        voices = eng.getProperty("voices") or []
    except Exception:
        voices = []
    hint = cfg["voice_hint"]
    for v in voices:
        name = (getattr(v, "name", "") or "").lower()
        vid = (getattr(v, "id", "") or "").lower()
        if hint in name or hint in vid:
            try:
                eng.setProperty("voice", v.id)
            except Exception:
                pass
            break


def _resolve_piper_binary() -> Optional[str]:
    """Locate Piper TTS executable inside the active venv first, then PATH."""
    py_dir = Path(sys.executable).resolve().parent
    for name in ("piper.exe", "piper"):
        candidate = py_dir / name
        if candidate.is_file():
            return str(candidate)
    return shutil.which("piper")


def _piper_available() -> bool:
    """Return True when the Piper TTS binary and voice model are available."""
    return _resolve_piper_binary() is not None and VOICE_MODEL.exists()


def tts_backend_name() -> str:
    """Return the name of the real usable TTS backend, or 'unavailable'."""
    if _TTS_DEPS_AVAILABLE:
        return "pyttsx3 (Windows SAPI5)"
    if _AUDIO_DEPS_AVAILABLE and _piper_available():
        return f"Piper TTS ({VOICE_MODEL.name})"
    return "unavailable"


def is_tts_available() -> bool:
    """Return True when either pyttsx3 or Piper TTS is genuinely usable."""
    return tts_backend_name() != "unavailable"


def _process_audio(audio, sample_rate):
    if not _AUDIO_DEPS_AVAILABLE:
        return audio

    if audio.ndim == 1:
        audio = audio.reshape(-1, 1)

    board = Pedalboard(
        [
            HighpassFilter(cutoff_frequency_hz=65),
            LowpassFilter(cutoff_frequency_hz=11000),
            Distortion(drive_db=4),
            Compressor(
                threshold_db=-20,
                ratio=3,
                attack_ms=10,
                release_ms=120,
            ),
            Reverb(
                room_size=0.25,
                damping=0.6,
                wet_level=0.10,
                dry_level=0.90,
            ),
        ]
    )

    audio = board(audio.T, sample_rate).T
    return np.clip(audio, -1.0, 1.0)


def _play_with_interruption(audio, sample_rate):
    if not _AUDIO_DEPS_AVAILABLE or sd is None:
        print(
            "AETHRON: Audio playback dependencies unavailable; skipping playback."
        )
        return False

    audio_queue = __import__("queue").Queue(maxsize=32)

    def microphone_callback(indata, frames, time_info, status):
        try:
            audio_queue.put_nowait(bytes(indata))
        except Exception:
            pass

    interrupted = False
    consecutive_speech_blocks = 0

    with open_input_stream(
        blocksize=INTERRUPT_BLOCK_SIZE,
        callback=microphone_callback,
    ):
        print("AETHRON speaking [%s]..." % _current_mode.value.upper())
        print("AETHRON: Voice interruption monitoring active.")

        sd.play(audio, sample_rate, blocking=False)
        playback_stream = sd.get_stream()

        try:
            while playback_stream is not None and playback_stream.active:
                if _stop_event.is_set():
                    interrupted = True
                    print("\nAETHRON: Playback cancelled.")
                    sd.stop()
                    break
                try:
                    block = audio_queue.get(timeout=0.1)
                except Exception:
                    continue

                samples = (
                    np.frombuffer(block, dtype=np.int16)
                    .astype(np.float32) / 32768.0
                )

                if samples.size == 0:
                    continue

                rms = float(np.sqrt(np.mean(samples ** 2)))

                if rms >= INTERRUPT_RMS_THRESHOLD:
                    consecutive_speech_blocks += 1
                else:
                    consecutive_speech_blocks = 0

                if consecutive_speech_blocks >= INTERRUPT_BLOCKS_REQUIRED:
                    interrupted = True
                    print("\nAETHRON: Voice interruption detected.")
                    sd.stop()
                    break

            if not interrupted:
                sd.wait()

        except Exception:
            sd.stop()
            raise

    return interrupted


_STATUS_TAG_RE = re.compile(
    r"\[(?:completed_unverified|completed_verified|launched_unverified|process_started|"
    r"draft_ready_unverified|failed|cancelled|awaiting_approval|"
    r"approval_required|send_approval_required|blocked_policy|"
    r"blocked_whatsapp_policy|blocked_shell|app_not_found|"
    r"invalid_parameters|clarification_required|unsupported)\]\s*",
    re.IGNORECASE,
)
_PAREN_URL_RE = re.compile(r"\s*\(\s*https?://[^\s)]+\s*\)", re.IGNORECASE)
_RAW_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_DISCLAIMER_RE = re.compile(
    r"\s*(?:Webpage load is NOT independently verified\.?|"
    r"Page load and content are not independently verified\.?|"
    r"Window focus and interaction are not independently verified\.?|"
    r"Playback start cannot be verified without Playwright\.?|"
    r"GUI input/display state is NOT independently verified\.?|"
    r"YouTube search page launch requested;\s*video playback start is NOT independently verified\s*\([^)]*\)\.?|"
    r"Browser search launch requested;\s*page load is NOT independently verified\.?|"
    r"Draft/sent state is NOT independently verified;\s*email was NOT automatically sent\.?)",
    re.IGNORECASE,
)

_FRIENDLY_HOST_NAMES = {
    "youtube.com": "YouTube",
    "youtu.be": "YouTube",
    "google.com": "Google",
    "mail.google.com": "Gmail",
    "wikipedia.org": "Wikipedia",
    "github.com": "GitHub",
    "chatgpt.com": "ChatGPT",
}


def _url_to_spoken_name(url: str) -> str:
    """Convert a raw http/https URL into a concise, natural spoken site name."""
    try:
        host = (urlparse(url).netloc or "").lower()
    except Exception:
        return "the website"
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return "the website"
    if host in _FRIENDLY_HOST_NAMES:
        return _FRIENDLY_HOST_NAMES[host]
    for domain, friendly in _FRIENDLY_HOST_NAMES.items():
        if host.endswith("." + domain):
            return friendly
    return host


def format_text_for_speech(text: str) -> str:
    """Prepare core text for natural, honest TTS playback.

    - Strips structured bracketed execution status tags (e.g. ``[completed_unverified]``).
    - Removes redundant parenthetical URLs and replaces remaining raw HTTP/HTTPS
      URLs with short natural site names so TTS never reads URL punctuation or
      query parameters character-by-character.
    - Preserves honesty for unverified actions instead of turning them into
      confident success claims.
    """
    if not text:
        return ""
    is_unverified = bool(
        re.search(r"\[(?:completed_unverified|launched_unverified|draft_ready_unverified)\]", text, re.IGNORECASE)
    )
    cleaned = _STATUS_TAG_RE.sub("", text)
    cleaned = _PAREN_URL_RE.sub("", cleaned)
    cleaned = _RAW_URL_RE.sub(lambda m: _url_to_spoken_name(m.group(0)), cleaned)
    cleaned = _DISCLAIMER_RE.sub("", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    cleaned = re.sub(r"\s+([.,!?;:])", r"\1", cleaned)
    if is_unverified and cleaned and not any(
        k in cleaned.lower() for k in ("cannot confirm", "not verified", "not independently", "process confirmed")
    ):
        if not cleaned.endswith((".", "!", "?")):
            cleaned += "."
        cleaned += " Page load or window visibility was not verified."
    return cleaned


def speak(text, mode=None) -> bool:
    """Speak ``text`` using the active (or supplied) voice mode.

    Returns True when the utterance was delivered, False when TTS could
    not run (no backend, missing model, empty text, or cancelled).

    The pyttsx3 (Windows SAPI5) backend is used first because it needs no
    external binary; the existing Piper integration is kept as a fallback
    to preserve the original architecture.
    """
    if not text or not text.strip():
        return False

    spoken_text = format_text_for_speech(text)
    if not spoken_text:
        return False

    mode = VoiceMode(mode) if mode is not None else _current_mode

    with _speak_lock:
        _stop_event.clear()
        # --- Primary backend: pyttsx3 (Windows SAPI5, no external binary) ---
        if _TTS_DEPS_AVAILABLE:
            eng = _get_tts_engine()
            if eng is not None:
                try:
                    _apply_mode(eng, mode)
                    eng.say(spoken_text)
                    eng.runAndWait()
                    return not _stop_event.is_set()
                except Exception:
                    # Fall through to Piper.
                    pass

        # --- Fallback backend: existing Piper TTS integration ---
        piper_bin = _resolve_piper_binary()
        if (
            _AUDIO_DEPS_AVAILABLE
            and VOICE_MODEL.exists()
            and piper_bin is not None
        ):
            global _active_proc
            try:
                with tempfile.TemporaryDirectory() as temp_dir:
                    raw_file = Path(temp_dir) / "speech.wav"

                    proc = subprocess.Popen(
                        [
                            piper_bin,
                            "--model", str(VOICE_MODEL),
                            "--length_scale", VOICE_LENGTH_SCALE,
                            "--output_file", str(raw_file),
                        ],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        text=True,
                    )
                    with _engine_lock:
                        _active_proc = proc
                    try:
                        if proc.stdin is not None:
                            proc.stdin.write(spoken_text)
                            proc.stdin.close()
                        synth_deadline = time.monotonic() + 30.0
                        while proc.poll() is None:
                            if _stop_event.is_set() or time.monotonic() > synth_deadline:
                                try:
                                    proc.terminate()
                                    proc.wait(timeout=1.0)
                                except Exception:
                                    try:
                                        proc.kill()
                                    except Exception:
                                        pass
                                return False
                            time.sleep(0.04)
                        if _stop_event.is_set() or proc.returncode != 0 or not raw_file.exists():
                            return False
                    finally:
                        with _engine_lock:
                            if _active_proc is proc:
                                _active_proc = None

                    audio, sample_rate = sf.read(
                        raw_file,
                        dtype="float32",
                    )

                    try:
                        audio = _process_audio(audio, sample_rate)
                    except Exception:
                        pass

                    if _stop_event.is_set():
                        return False

                    # Play directly without opening the microphone during TTS
                    # to avoid echo self-interruption and _MIC_LOCK deadlocks.
                    sd.play(audio, sample_rate, blocking=False)
                    stream = sd.get_stream()
                    while stream is not None and stream.active:
                        if _stop_event.is_set():
                            sd.stop()
                            return False
                        time.sleep(0.04)
                    if not _stop_event.is_set():
                        sd.wait()
                    return not _stop_event.is_set()
            except Exception as exc:
                print(f"[TTS error] Piper playback failed: {exc}")

        print(
            "[TTS skipped] No TTS backend available "
            "(pyttsx3/Piper)."
        )
        return False


if __name__ == "__main__":
    speak("I am AETHRON. Core systems online.")
