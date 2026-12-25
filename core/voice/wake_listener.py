import json
import queue
import re
import threading
from pathlib import Path

try:
    from vosk import Model, KaldiRecognizer
    _VOSK_AVAILABLE = True
except Exception:  # pragma: no cover - environment-dependent
    Model = None
    KaldiRecognizer = None
    _VOSK_AVAILABLE = False

from core.audio.audio_manager import open_input_stream

BASE_DIR = Path(__file__).resolve().parents[2]
MODEL_PATH = BASE_DIR / "core" / "voice" / "models" / "vosk-model"

SAMPLE_RATE = 16000
BLOCK_SIZE = 4000
WAKE_PHRASE = "hey akari"
# Strict complete wake phrases ONLY (in exact word order).
# Never allow standalone "akira"/"akari", "hey", or fuzzy/unrelated words.
WAKE_ALIASES = (
    "hey akira",
    "hey akari",
)
# Verified in-vocabulary Vosk grammar entries for vosk-model-small-en-us-0.15.
# 'akari' is OOV in small-en-us-0.15 and would otherwise be stripped to bare 'hey'.
VOSK_WAKE_GRAMMAR = (
    "hey akira",
)
MIN_CONFIDENCE = 0.72
MIN_WORD_CONFIDENCE = 0.55

_PUNCT_RE = re.compile(r"[^a-z\s]")

_model = None
_stop_event = threading.Event()


def _emit_status(on_status, stage: str, detail: str) -> None:
    print(f"[Wake:{stage}] {detail}")
    if on_status is not None:
        try:
            on_status(stage, detail)
        except Exception:
            pass


def strip_unk_tokens(text: str) -> str:
    """Remove Vosk ``[unk]`` tokens, strip punctuation, and normalize whitespace/case."""
    normalized = _PUNCT_RE.sub(" ", (text or "").lower().replace("[unk]", " "))
    return " ".join(normalized.split())


def matches_wake_phrase(text: str) -> bool:
    """Return True ONLY if ``text`` is an exact complete wake phrase in order.

    Accepts: ``"hey akira"`` and ``"hey akari"``.
    Rejects: single words (``"akira"``, ``"akari"``, ``"hey"``), partial matches,
    mid-sentence matches, similar-sounding unrelated words, ordinary speech,
    and silence / ``"[unk]"``.
    """
    cleaned = strip_unk_tokens(text)
    if not cleaned:
        return False
    return cleaned in WAKE_ALIASES


def is_confident_wake_result(result: dict) -> bool:
    """Validate Vosk JSON result against strict phrase, word order, and confidence rules."""
    raw_text = (result or {}).get("text", "")
    # Reject any utterance containing [unk] mixed with a wake phrase if extra words exist.
    cleaned = strip_unk_tokens(raw_text)
    if cleaned not in WAKE_ALIASES:
        return False
    words = [w for w in (result or {}).get("result", []) if w.get("word") != "[unk]"]
    expected_words = cleaned.split()
    if len(words) != len(expected_words):
        return False
    if [str(w.get("word", "")).lower() for w in words] != expected_words:
        return False
    confs = [float(w.get("conf", 0.0)) for w in words]
    if any(c < MIN_WORD_CONFIDENCE for c in confs):
        return False
    avg_conf = sum(confs) / len(confs)
    return avg_conf >= MIN_CONFIDENCE


def stop() -> None:
    """Cooperatively cancel an active wake-word wait."""
    _stop_event.set()


def reset() -> None:
    """Clear cancellation state before starting standby listening."""
    _stop_event.clear()


def wait_for_wake_word(*, return_trailing_audio: bool = False, on_status=None):
    global _model
    reset()

    if not _VOSK_AVAILABLE or Model is None or KaldiRecognizer is None:
        _emit_status(on_status, "unavailable", "vosk is not installed; wake-word detection is unavailable.")
        return b"" if return_trailing_audio else None

    if not MODEL_PATH.exists():
        _emit_status(on_status, "unavailable", f"Vosk model not found at {MODEL_PATH}")
        return b"" if return_trailing_audio else None

    if _model is None:
        _emit_status(on_status, "loading", f"Loading wake detection model from {MODEL_PATH.name}...")
        _model = Model(str(MODEL_PATH))

    # Strict verified in-vocabulary wake phrase plus [unk] so unrelated speech
    # is discarded and no OOV word can collapse to bare "hey".
    grammar = list(VOSK_WAKE_GRAMMAR) + ["[unk]"]
    recognizer = KaldiRecognizer(
        _model,
        SAMPLE_RATE,
        json.dumps(grammar),
    )
    recognizer.SetWords(True)

    audio_queue = queue.Queue(maxsize=10)

    def audio_callback(indata, frames, time_info, status):
        try:
            audio_queue.put_nowait(bytes(indata))
        except queue.Full:
            try:
                audio_queue.get_nowait()
                audio_queue.put_nowait(bytes(indata))
            except queue.Empty:
                pass

    _emit_status(on_status, "standby", 'AKIRA STANDBY | Say "Hey Akira"')

    with open_input_stream(
        samplerate=SAMPLE_RATE,
        blocksize=BLOCK_SIZE,
        dtype="int16",
        channels=1,
        callback=audio_callback,
    ):
        while not _stop_event.is_set():
            try:
                audio = audio_queue.get(timeout=0.25)
            except queue.Empty:
                continue

            if not recognizer.AcceptWaveform(audio):
                continue

            result = json.loads(recognizer.Result())
            heard = strip_unk_tokens(result.get("text", ""))
            if not heard:
                continue

            words = [w for w in result.get("result", []) if w.get("word") != "[unk]"]
            confidence = (
                sum(float(word.get("conf", 0.0)) for word in words) / len(words)
                if words else 0.0
            )
            _emit_status(on_status, "heard", f"heard={heard!r} conf={confidence:.2f}")

            if not matches_wake_phrase(heard):
                continue

            if not is_confident_wake_result(result):
                _emit_status(on_status, "rejected", f"low confidence/incomplete ({confidence:.2f} < {MIN_CONFIDENCE:.2f})")
                continue

            _emit_status(on_status, "activated", f">>> AKIRA ACTIVATED (matched {heard!r}, conf={confidence:.2f}) <<<")
            if return_trailing_audio:
                trailing = []
                while True:
                    try:
                        trailing.append(audio_queue.get_nowait())
                    except queue.Empty:
                        break
                return b"".join(trailing)
            return

    _emit_status(on_status, "cancelled", "Standby cancelled.")
    return b"" if return_trailing_audio else None


if __name__ == "__main__":
    try:
        while True:
            wait_for_wake_word()
    except KeyboardInterrupt:
        print("\nAETHRON standby stopped.")
