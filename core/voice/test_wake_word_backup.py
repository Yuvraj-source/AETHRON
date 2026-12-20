
import json
import queue
import sounddevice as sd

from vosk import Model, KaldiRecognizer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
MODEL_PATH = BASE_DIR / "core" / "voice" / "models" / "vosk-model"

SAMPLE_RATE = 16000
MICROPHONE_ID = 1
BLOCK_SIZE = 4000

print("Loading AETHRON wake-word test...")
model = Model(str(MODEL_PATH))

# Bias recognition toward these phrases
grammar = json.dumps([
    "hey aethron",
    "aethron",
    "hey",
    "[unk]"
])

recognizer = KaldiRecognizer(model, SAMPLE_RATE, grammar)
audio_queue = queue.Queue()

def audio_callback(indata, frames, time_info, status):
    audio_queue.put(bytes(indata))

print("\nSay: Hey Aethron")
print("Press Ctrl+C to stop.\n")

try:
    with sd.RawInputStream(
        samplerate=SAMPLE_RATE,
        blocksize=BLOCK_SIZE,
        device=MICROPHONE_ID,
        dtype="int16",
        channels=1,
        callback=audio_callback,
    ):
        while True:
            audio = audio_queue.get()

            if recognizer.AcceptWaveform(audio):
                result = json.loads(recognizer.Result())
                text = result.get("text", "").strip()

                if text:
                    print("Recognised:", text)

except KeyboardInterrupt:
    print("\nWake-word test stopped.")
