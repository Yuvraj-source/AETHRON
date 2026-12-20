
import os
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

# Locate AETHRON's root directory
ROOT_DIR = Path(__file__).resolve().parents[2]

# Load API configuration
load_dotenv(ROOT_DIR / ".env")

api_key = os.getenv("OPENAI_API_KEY")
model = os.getenv("AETHRON_MODEL", "gpt-5-mini")

if not api_key:
    raise RuntimeError("API key not found. Check the root .env file.")

client = OpenAI(api_key=api_key)

print("AETHRON: Establishing AI connection...")

try:
    response = client.responses.create(
        model=model,
        input="Introduce yourself as AETHRON in one short sentence."
    )

    print("\nAETHRON:", response.output_text)
    print("\nAI connection successful!")

except Exception as error:
    print("\nConnection failed:")
    print(error)
