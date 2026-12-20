
import subprocess
from pathlib import Path

MODEL = Path("core/voice/voices/en_US-ryan-medium.onnx")

print("AETHRON COMMAND voice initialising...")

subprocess.run(
    [
        "piper",
        "--model", str(MODEL),
        "--length_scale", "0.90",
        "--output_file", "aethron_command.wav"
    ],
    input="I am AETHRON. My systems are operational. State your command.",
    text=True,
    check=True
)

print("COMMAND voice generated.")
