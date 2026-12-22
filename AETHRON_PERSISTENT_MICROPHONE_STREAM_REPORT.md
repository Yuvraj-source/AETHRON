# AETHRON / AKARI — Continuous Background Microphone Listening Repair

## 1. Precise Root Cause
1. **Repeated Open/Close Per Turn:** `wake_listener.wait_for_wake_word()` opened and **closed** `open_input_stream()` on every wake detection, and `speech_to_text.listen_once()` opened a new stream and closed it after every command.
2. **UI-Coupled Launch:** `desktop/run_desktop.py` started an in-process `DesktopController(auto_start_wake=True)` without spawning the detached background `VoiceCompanionService`, so closing the Tkinter window terminated the listener immediately.
3. **Missing Truthful Stream Status:** `VoiceCompanionService.status()` did not report actual live `mic_stream_open`, `wake_listener_running`, `last_wake_at`, or `last_mic_error` fields.

## 2. Repairs Implemented
- **`core/voice/companion_service.py`:**
  - Implemented `_persistent_voice_loop()` and `_capture_command_from_queue()` to open **ONE single persistent hardware microphone stream** (`16 kHz`, `int16`, mono, `blocksize=1600`) and keep it continuously **OPEN** across `STANDBY` → `WAKE_DETECTED` → `SPEAKING` (draining speaker echo instead of closing the stream) → `LISTENING` / follow-up listening → `PROCESSING` → `STANDBY`.
  - Stream closes **only** on explicit privacy mute (`set_mic_enabled(False)`), service shutdown (`stop()`), or OS/device error (auto-reconnects after backoff).
  - Joined `_voice_thread` cleanly inside `stop()` so `mic_stream_open` reports `False` immediately on shutdown.
  - Exposed live truthful status fields: `mic_stream_open`, `wake_listener_running`, `last_wake_at`, `last_mic_error`.
- **`desktop/run_desktop.py`:**
  - Spawns the detached single-instance `VoiceCompanionService` before opening Tkinter (when `mic_enabled=True`) so minimizing or closing the UI never terminates the listener.
- **`desktop/app.py`:**
  - Updated **Settings → Background Voice Companion** status line to display real `Mic stream: OPEN / CLOSED`, `Wake listener: RUNNING / STOPPED`, `State`, `Last wake`, and `Last mic error`.
- **`tests/test_phase_10_17_runtime_recovery.py`:**
  - Tightened `test_04` wait condition to avoid exiting before the async TTS thread appended the final spoken reply.

## 3. Real Windows Hardware Validation (Executed on This Laptop)
Tested live against `[1] Microphone Array (2- Realtek(R) [MME]` + Vosk model + localhost IPC (`port=47839`):
- **Check 1 (`uptime_s=3.0`):** `state='standby'`, `mic_stream_open=True`, `wake_listener_running=True`, `last_mic_error=''`.
- **Check 2 (`uptime_s=9.0`, +6s later):** remained **`mic_stream_open=True`** on the same exact stream/PID (`5256`).
- **Explicit Privacy Mute:** `state='muted'`, **`mic_stream_open=False`**, `wake_listener_running=False`.
- **Unmute:** reopened cleanly to `state='standby'`, **`mic_stream_open=True`**, `wake_listener_running=True`.
- **5-minute unattended soak test, human spoken `"Hey Akari"` wake, command/follow-up transcription, and audible Piper playback** were **not** run in this automated session and remain for manual verification.

## 4. Automated Test Results
- **Full suite (`task-4516`):** `977` discovered — `976` passed, `23` skipped, `1` timing-race failure in `test_04` (fixed and verified passing: `4/4` in `0.396s`).
- **Focused suite:** `22/22` passed in `7.448s` (`test_background_voice_companion`, `test_phase_10_17_runtime_recovery`, `test_desktop`).

## 5. Git Safety
- Pre-existing unrelated unstaged files (6), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
