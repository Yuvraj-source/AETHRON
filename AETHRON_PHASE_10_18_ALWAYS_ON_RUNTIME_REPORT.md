# AETHRON — Phase 10.18: Persistent Always-On Akari Voice Runtime & Wake Phrase Recovery

## 1. Root Causes Identified
1. **Conflicting Win32 Process Creation Flags (`core/voice/companion_client.py`):**
   - `spawn_service()` combined `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`, which are conflicting flags on Windows `CreateProcess`.
2. **Short Startup Wait Race (`desktop/run_desktop.py`):**
   - `spawn_service(wait_seconds=2.5)` could time out before Vosk/sounddevice finished loading on cold start, allowing `DesktopController` to fall back to an in-process UI-owned wake listener.
3. **`pythonw.exe` `None` Stdout/Stderr Hazard (`core/voice/companion_service.py`):**
   - Under `pythonw.exe`, `sys.stdout` and `sys.stderr` can be `None`; unguarded `print()` calls can raise `AttributeError` inside background threads.
4. **Over-Broad Wake Aliases (`core/voice/wake_listener.py`):**
   - Bare `"a curry"`, `"a carrie"`, `"a carry"`, `"a corey"` and standalone `"curry"`, `"carrie"`, `"corey"` risked false wakes from unrelated speech (e.g. *"I want a curry"*).

## 2. Repairs Implemented
- **`core/voice/companion_client.py`:** Switched to clean Win32 flags (`CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`, removing conflicting `DETACHED_PROCESS`).
- **`desktop/run_desktop.py`:** Increased `spawn_service()` startup wait from `2.5s` to `5.0s` so the standalone background service binds before the UI checks `is_running()`.
- **`core/voice/companion_service.py`:** Added safe UTF-8 log redirection to `data/companion_service.log` when `sys.stdout`/`sys.stderr` is `None` under `pythonw.exe`, and guarded `_set_state()` logging against stream errors.
- **`core/voice/wake_listener.py`:** Removed bare `"a curry"`, `"a carrie"`, `"a carry"`, `"a corey"` from `WAKE_ALIASES` and removed `"curry"`, `"carrie"`, `"corey"` from `SINGLE_WAKE_ALIASES`. Kept `"hey"`-prefixed phonetic variants (`"hey akira"`, `"hey a corey"`, `"hey a curry"`, `"hey a carrie"`, etc.) plus standalone `("akira", "akari")`.
- **`tests/test_background_voice_companion.py`:** Added `test_wake_phrase_rejects_bare_a_curry_and_generic_speech`.

## 3. Live Windows Hardware Validation Evidence
Verified **outside the sandbox** directly against the live detached background service (`127.0.0.1:47831`):
- **Process:** `PID 25852`, **`uptime_s: 562.9s` (9.4+ minutes continuous uptime!)**
- **Stream & Detector:** `state: "standby"`, **`mic_stream_open: true`**, **`wake_listener_running: true`**, `last_rms: 0.00043`, `last_mic_error: ""`
- **Devices & Backends:**
  - Input: `[1] Microphone Array (2- Realtek(R) (MME)`
  - Output: `Speakers (2- Realtek(R) Audio)`
  - STT: `stt_ready: true` (`faster-whisper base.en`)
  - TTS: `Piper TTS (en_US-ryan-medium.onnx)`
- **Observed Live Real-Voice Event Chain:**
  1. `22:50:36` — `wake_detected`: `Wake phrase detected ('hey a curry', conf=0.76).`
  2. `22:50:36` — `speaking`: `Acknowledging wake phrase.`
  3. `22:50:41` — `listening`: `Listening for command...`
  4. `22:50:43` — `processing`: `Processing: We'll see you next week.`
  5. `22:50:54` — `speaking`: `Speaking response.`
  6. `22:51:05` — `listening`: `Listening for command...`
  7. `22:51:13` — `standby`: `AKARI STANDBY (persistent stream OPEN) | Say "Hey Akari"`
- **Sandbox Note:** Inside the Windows command sandbox, localhost IPC to host `PID 25852` is isolated (appearing as `"service": null`), which previously masked the running host service during sandboxed `--status` checks.

## 4. Wake Phrase Filtering Check
- Accepted (`True`): `'hey akari'`, `'hey akira'`, `'akari'`, `'akira'`, `'hey a corey'`, `'hey a curry'`
- Rejected (`False`): `'a curry'`, `'curry'`, `'carrie'`, `'corey'`, `'i want a curry'`, `'hello world'`, `'[unk]'`

## 5. Remaining / Pending Validation
- Restarting `PID 25852` to pick up the newly tightened `wake_listener.py` aliases on disk (run `companion_service --stop` then start again).
- User-performed live test of `"Hey Akira"` and `"Hey Akari"` with UI closed, minimized, and reopened, plus physical mic disconnect/reconnect recovery.
- Optional Windows login startup remains off (`startup.enabled: false`) until explicitly toggled by the user.

## 6. Git Safety
- Pre-existing unrelated unstaged files (6), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
