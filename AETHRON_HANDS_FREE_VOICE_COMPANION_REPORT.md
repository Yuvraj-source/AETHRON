# AETHRON / AKARI — Always-Active Hands-Free Voice Companion Report

## Summary
Completed the live telemetry, adjustable idle timeout, and service restart controls for the persistent single-stream hands-free voice companion (`core/voice/companion_service.py`), completing the full background runtime + Vosk wake detection + Piper TTS + UI diagnostics pipeline.

## Implemented in This Pass

1. **Live Runtime Telemetry & Configurable Idle Timeout (`core/voice/companion_service.py`)**
   - Added real-time `last_rms` input level tracking on every incoming PCM frame (zero large allocations).
   - Exposed `last_wake_phrase`, `mic_device`, `output_device`, `stt_ready`, `tts_backend`, and `idle_timeout_s` in `status()`.
   - Added IPC command `{"cmd": "set_idle_timeout", "seconds": N}` (bounded `5.0–300.0s`).
   - Updated standby banner log to explicitly list both `"Hey Akari"` and `"Hey Akira"`.

2. **Restart Service Control (`desktop/controller.py`, `desktop/app.py`)**
   - Added `DesktopController.restart_companion_service()`.
   - Added **Restart Service** button and full live telemetry readout inside **Settings → Background Voice Companion**:
     - `Mic stream: OPEN / CLOSED` · `Wake detector: RUNNING / STOPPED` · `State` · `PID`
     - `Input: <real device> (rms=<live>)` · `Output: <real device>`
     - `Last wake: <time> (<phrase>)` · `Last transcript`
     - `STT: Ready/Missing` · `TTS: <backend>` · `Last error` · `Startup: Enabled/Off`

## Verification Evidence

### Live Windows Hardware Telemetry (Executed on This Laptop)
```json
{
  "state": "standby",
  "mic_stream_open": true,
  "wake_listener_running": true,
  "mic_device": "[1] Microphone Array (2- Realtek(R) (MME)",
  "output_device": "Speakers (2- Realtek(R) Audio)",
  "last_rms": 2e-05,
  "stt_ready": true,
  "tts_backend": "Piper TTS (en_US-ryan-medium.onnx)",
  "idle_timeout_s": 25.0,
  "last_mic_error": ""
}
```
- `set_idle_timeout(45)` verified over localhost IPC.
- `svc.stop()` released the hardware stream cleanly (`mic_stream_open=False`).

### Previously Verified on This Laptop (Prior Commits)
- **Vosk real synthesized speech accuracy (`d314c29`):** `'Hey Akari'` (`conf=1.00`), `'Akari'` (`conf=0.86`), `'Hey Akira'` (`conf=1.00`), `'Hey Akari, open YouTube'` (`conf=1.00`), `'What is the weather today'` (rejected), `'Hello there'` (rejected).
- **Piper TTS synthesis (`dc1e9e0`):** `rc=0`, `22,050 Hz`, `3.12 s` WAV via `.venv\Scripts\piper.exe` + `en_US-ryan-medium.onnx`.
- **Focused automated tests (this pass):** `32/32` passed in `13.085s` (`test_background_voice_companion`, `test_phase_10_17_runtime_recovery`, `test_desktop`, `test_phase_10_16_akari_identity`).

### Not Executed Automatically (Requires Human Voice & Session)
- 5-minute unattended live soak test.
- Spoken `"Hey Akira"` / `"Hey Akari"` → `"Open YouTube"` → follow-up commands with the UI open, minimized, and closed.
- Physical microphone unplug/replug recovery on real hardware.

## Git Safety
- Pre-existing unrelated unstaged files (6), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
