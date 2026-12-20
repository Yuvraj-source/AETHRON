"""AETHRON voice conversation loop.

Push-to-talk / explicit-listening voice interface to the existing AETHRON
Core. Every recognised utterance is routed through the Orchestrator so
identity, memory, context, safety, and provider selection remain
Core-owned. Voice is an interface to Core, not a separate chatbot.

Usage::

    from core.voice.voice_assistant import run_voice_assistant
    run_voice_assistant()

Environment:
  AETHRON_PROVIDER   - provider to use (default: ollama)
  AETHRON_VOICE_MODE - "standard" or "command" (default: standard)

The loop runs until the user says a stop phrase ("stop", "exit",
"quit", "goodbye") or presses Ctrl+C.
"""

from __future__ import annotations

import sys
from typing import Optional

from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import AIProvider
from core.intelligence.safety import DEFAULT_SAFETY_POLICY
from core.voice.speech_to_text import listen_once, reset as stt_reset, stop as stt_stop
from core.voice.voice_engine import (
    VoiceMode,
    get_current_voice,
    set_voice_mode,
    speak,
    stop as tts_stop,
)

# Utterances that end the voice session.
STOP_PHRASES = {
    "stop",
    "exit",
    "quit",
    "goodbye",
    "bye",
    "shut down",
    "shutdown",
}

STANDARD_RESPONSES = {
    "stop": "Understood. Voice session ended.",
    "exit": "Goodbye.",
    "quit": "Goodbye.",
    "goodbye": "Goodbye.",
    "bye": "Goodbye.",
    "shut down": "Shutting down voice interface.",
    "shutdown": "Shutting down voice interface.",
}


def _is_stop_phrase(text: str) -> bool:
    cleaned = " ".join(text.strip().lower().split())
    return cleaned in STOP_PHRASES


def run_voice_assistant(
    provider: Optional[AIProvider] = None,
    voice_mode: str = "standard",
    max_turns: Optional[int] = None,
) -> None:
    """Run the spoken conversation loop.

    Each iteration:
      1. Listen for speech (microphone).
      2. Transcribe to text.
      3. Send the transcript to the Orchestrator (Core).
      4. Display the Core response.
      5. Speak the response (TTS).
      6. Return to listening.

    The loop ends on a stop phrase, Ctrl+C, or ``max_turns``.

    Parameters
    ----------
    provider : AIProvider | None
        Provider to use. When None, the Orchestrator's configured default
        provider is used.
    voice_mode : str
        ``"standard"`` or ``"command"``.
    max_turns : int | None
        Maximum number of conversation turns (None = unlimited). Used by
        tests and smoke scripts.
    """
    set_voice_mode(voice_mode)
    mode = VoiceMode(voice_mode)

    orch = AethronOrchestrator(provider=provider, safety=DEFAULT_SAFETY_POLICY)

    print("=" * 60)
    print("AETHRON Voice Assistant")
    print("Mode: %s | Provider: %s" % (mode.value.upper(), _provider_name(orch)))
    print("Say something to begin. Say 'stop' or 'exit' to end.")
    print("=" * 60)

    turns = 0
    try:
        while True:
            if max_turns is not None and turns >= max_turns:
                print("\nAETHRON: Turn limit reached. Ending voice session.")
                break

            # Reset cancellation flags for a fresh listening turn.
            stt_reset()

            transcript = listen_once()
            if not transcript:
                # Silence or unintelligible speech: keep listening, but
                # count the attempt so a max_turns limit still terminates
                # instead of looping forever on a silent microphone.
                turns += 1
                continue

            if _is_stop_phrase(transcript):
                farewell = STANDARD_RESPONSES.get(
                    transcript, "Goodbye."
                )
                print("AETHRON:", farewell)
                try:
                    speak(farewell, mode=mode)
                except Exception:
                    pass
                break

            # Route the utterance through the existing Core/Orchestrator.
            try:
                response = orch.process(transcript)
            except Exception as error:  # pragma: no cover - defensive
                response = (
                    "I encountered a problem processing that request."
                )
                print("[Core error] %s" % error)

            if not response:
                response = "I couldn't formulate a response. Please ask me again."

            print("AETHRON:", response)

            try:
                speak(response, mode=mode)
            except Exception as error:  # pragma: no cover - defensive
                print("[TTS error] %s" % error)

            turns += 1

    except KeyboardInterrupt:
        print("\nAETHRON: Voice session interrupted.")
    finally:
        stt_stop()
        tts_stop()
        print("\nAETHRON: Voice session ended.")


def _provider_name(orch: AethronOrchestrator) -> str:
    try:
        provider = orch.provider
    except Exception:
        return "default"
    if provider is None:
        return "default"
    return getattr(provider, "name", type(provider).__name__)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "standard"
    run_voice_assistant(voice_mode=mode)
