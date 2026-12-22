import json
import queue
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
# Verified in-vocabulary phonetic aliases for vosk-model (since 'akari' is OOV in
# vosk-model-small-en-us-0.15 and gets silently stripped from the grammar FST).
WAKE_ALIASES = (
    "hey akira",
    "hey a carrie",
    "hey a carry",
    "hey a curry",
    "hey a corey",
    "hey are carry",
    "hey ah carry",
    "hey carrie",
    "hey carry",
    "hey carey",
    "hey curry",
    "hey corey",
    "hey kari",
    "a carrie",
    "a carry",
    "a curry",
    "a corey",
)
# Single-word aliases matched ONLY when the utterance is standalone (no other words).
SINGLE_WAKE_ALIASES = (
    "akira",
    "akari",
    "curry",
    "carrie",
    "corey",
)
MIN_CONFIDENCE = 0.50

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
    """Remove Vosk ``[unk]`` tokens and normalize whitespace/case."""
    tokens = [tok for tok in (text or "").lower().split() if tok and tok != "[unk]"]
    return " ".join(tokens)


def matches_wake_phrase(text: str) -> bool:
    """Return True if ``text`` matches the canonical wake phrase or a verified alias.

    Strips ``[unk]`` tokens so utterances like ``"hey a curry [unk]"``
    (e.g. ``"Hey Akari, open YouTube"``) still wake reliably, while rejecting
    unrelated speech (``"[unk]"`` -> empty string).
    """
    cleaned = strip_unk_tokens(text)
    if not cleaned:
        return False
    if cleaned == WAKE_PHRASE or cleaned in WAKE_ALIASES:
        return True
    if cleaned in SINGLE_WAKE_ALIASES:
        return True
    padded = f" {cleaned} "
    return any(f" {alias} " in padded for alias in (WAKE_PHRASE,) + WAKE_ALIASES)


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

    # Include verified in-vocabulary phonetic aliases plus [unk] so unrelated
    # speech does not force-match the wake phrase and zero OOV warnings occur.
    grammar = list(WAKE_ALIASES) + ["[unk]"]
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

    _emit_status(on_status, "standby", 'AKARI STANDBY | Say "Hey Akari"')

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
            heard = " ".join(result.get("text", "").lower().split())
            if not heard or heard == "[unk]":
                continue

            words = result.get("result", [])
            confidence = (
                sum(word.get("conf", 0) for word in words) / len(words)
                if words else 0
            )
            _emit_status(on_status, "heard", f"heard={heard!r} conf={confidence:.2f}")

            if not matches_wake_phrase(heard):
                continue

            if confidence < MIN_CONFIDENCE:
                _emit_status(on_status, "rejected", f"low confidence ({confidence:.2f} < {MIN_CONFIDENCE:.2f})")
                continue

            _emit_status(on_status, "activated", f">>> AKARI ACTIVATED (matched {heard!r}, conf={confidence:.2f}) <<<")
            if return_trailing_audio:
                # Drain any audio buffered immediately after the wake phrase.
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
