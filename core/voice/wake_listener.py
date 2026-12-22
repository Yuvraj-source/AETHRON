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
WAKE_PHRASE = "hey wake up"
MIN_CONFIDENCE = 0.65

_model = None
_stop_event = threading.Event()


def stop() -> None:
    """Cooperatively cancel an active wake-word wait."""
    _stop_event.set()


def reset() -> None:
    """Clear cancellation state before starting standby listening."""
    _stop_event.clear()


def wait_for_wake_word(*, return_trailing_audio: bool = False):
    global _model
    reset()

    if not _VOSK_AVAILABLE or Model is None or KaldiRecognizer is None:
        print(
            "[Wake word skipped] vosk is not installed. "
            "Wake-word detection is unavailable."
        )
        return b"" if return_trailing_audio else None

    if _model is None:
        print("AETHRON: Loading wake detection model...")
        _model = Model(str(MODEL_PATH))

    # Restrict recognition vocabulary to the wake phrase ONLY.
    # Unrestricted general speech is handled by faster-whisper in speech_to_text.py.
    recognizer = KaldiRecognizer(
        _model,
        SAMPLE_RATE,
        json.dumps([WAKE_PHRASE]),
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

    print('\nAETHRON STANDBY | Say "Hey, wake up"')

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

            if heard != WAKE_PHRASE:
                continue

            words = result.get("result", [])
            confidence = (
                sum(word.get("conf", 0) for word in words) / len(words)
                if words else 0
            )

            if confidence < MIN_CONFIDENCE:
                continue

            print("\n>>> AETHRON ACTIVATED <<<")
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

    return b"" if return_trailing_audio else None


if __name__ == "__main__":
    try:
        while True:
            wait_for_wake_word()
    except KeyboardInterrupt:
        print("\nAETHRON standby stopped.")
