# AETHRON — Phase 10.18A: Persistent Akari Desktop Voice Indicator Report

## 1. Architecture & Process Ownership
- Added **`desktop/akari_orb.py`**, a lightweight, independent floating desktop indicator backed strictly by localhost IPC (`CompanionClient` → `127.0.0.1:47831`).
- **Zero duplicate microphone ownership:** The orb never opens a microphone stream, never loads Vosk/Whisper, and never runs a competing listener.
- **Single-instance enforcement:** Binds a localhost guard socket (`127.0.0.1:47832`) so duplicate orbs cannot stack.
- **Independent lifecycle:**
  - Survives main AETHRON UI closure.
  - Closing the orb (`Hide Orb (Keep Companion Running)`) does **not** stop the background `VoiceCompanionService`.
  - No automatic Windows startup persistence added.

## 2. Genuine State Classification (`classify_orb_state()`)
- **`service_unavailable`**: Service unreachable, stopped, or telemetry stale (`> 3.5s`). Never fakes standby.
- **`muted`**: `mic_enabled=False` or `state == "muted"`. Dimmed slate orb with mute cross-line.
- **`mic_error`**: `state == "error"`, `mic_stream_open=False`, or `wake_listener_running=False` while enabled. Amber/red warning orb.
- **`standby`**: Shown **only** when `running`, `mic_enabled`, `mic_stream_open`, and `wake_listener_running` are all genuinely `True`. Soft sakura/violet breathing aura.
- **`wake_detected`**, **`listening`**, **`processing`** (for `processing`/`executing`), and **`speaking`**: Distinct Sakura/moonlight animations reflecting real companion states.

## 3. Interaction & Telemetry
- Draggable anywhere on the Windows desktop, borderless circular `-transparentcolor` window, `-topmost`.
- Hover tooltip (`format_orb_tooltip()`) shows real `PID`, `Mic OPEN/CLOSED`, `Wake ON/OFF`, live `RMS`, and `Last wake`.
- Right-click context menu:
  - `Enable Hands-Free`
  - `Disable / Mute Microphone`
  - `Open AETHRON`
  - `Restart Voice Companion`
  - `Hide Orb (Keep Companion Running)`
  - `Exit Companion`
- Added optional **Floating Orb** launch button inside **Settings → Background Voice Companion** (`desktop/app.py`).

## 4. Verification Results
- **Automated Tests (`test_akari_orb`, `test_background_voice_companion`, `test_desktop`):** all passing (see command output).
  - Covers `service_unavailable`, stale telemetry, `muted`, `mic_error` (mic closed / wake stopped), all active transitions, tooltip telemetry, duplicate orb lock, and orb close leaving companion running.
- **Not Executed Automatically (Requires Interactive Windows Session + Human Voice):**
  - Visual drag/hover/right-click inspection on the live Windows desktop, spoken `"Hey Akari"` state transitions, and physical microphone disconnect/reconnect error state remain for manual user validation.
  - Launch orb: `.venv\Scripts\pythonw.exe -m desktop.akari_orb` (or click **Floating Orb** in Settings).

## 5. Git Safety
- Pre-existing unrelated unstaged files (6), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
