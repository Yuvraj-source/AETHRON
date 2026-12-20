
import sounddevice as sd
import numpy as np

DURATION = 5
SAMPLE_RATE = 44100
MICROPHONE_ID = 1

print("AETHRON microphone test starting...")
print("Speak something for 5 seconds!")

recording = sd.rec(
    int(DURATION * SAMPLE_RATE),
    samplerate=SAMPLE_RATE,
    channels=1,
    dtype="float32",
    device=MICROPHONE_ID
)

sd.wait()

volume = np.max(np.abs(recording))

print(f"\nRecording complete.")
print(f"Voice signal level: {volume:.4f}")

if volume > 0.01:
    print("Microphone is working!")
else:
    print("Very low input detected. Check microphone settings.")

print("Playing your recording...")
sd.play(recording, SAMPLE_RATE)
sd.wait()

print("Microphone test finished.")
