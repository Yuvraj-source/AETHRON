import json
import queue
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


def wait_for_wake_word():
    global _model

    if not _VOSK_AVAILABLE or Model is None or KaldiRecognizer is None:
        print(
            "[Wake word skipped] vosk is not installed. "
            "Wake-word detection is unavailable."
        )
        return

    if _model is None:
        print("AETHRON: Loading wake detection model...")
        _model = Model(str(MODEL_PATH))

    # Restrict recognition vocabulary to the wake phrase.
    recognizer = KaldiRecognizer(
        _model,
        SAMPLE_RATE,
        json.dumps([WAKE_PHRASE])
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
        while True:
            audio = audio_queue.get()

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
            return


if __name__ == "__main__":
    try:
        while True:
            wait_for_wake_word()
    except KeyboardInterrupt:
        print("\nAETHRON standby stopped.")
