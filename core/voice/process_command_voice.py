
from pathlib import Path
import numpy as np
import soundfile as sf
from pedalboard import (
    Pedalboard,
    Compressor,
    LowpassFilter,
    HighpassFilter,
    Distortion,
    Reverb,
)

INPUT_FILE = Path("aethron_command.wav")
OUTPUT_FILE = Path("aethron_command_processed.wav")

print("AETHRON: Initialising COMMAND audio processor...")

if not INPUT_FILE.exists():
    raise FileNotFoundError(
        f"Audio file not found: {INPUT_FILE.resolve()}"
    )

audio, sample_rate = sf.read(INPUT_FILE, dtype="float32")

if audio.ndim == 1:
    audio = audio.reshape(-1, 1)

board = Pedalboard([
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
])

processed = board(
    audio.T,
    sample_rate
).T

processed = np.clip(processed, -1.0, 1.0)

sf.write(
    OUTPUT_FILE,
    processed,
    sample_rate
)

print("COMMAND voice processing complete!")
print(f"Output: {OUTPUT_FILE.resolve()}")
