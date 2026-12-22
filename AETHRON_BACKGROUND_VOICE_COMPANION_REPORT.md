# AETHRON — Always-On Background Wake Listener & Akari Voice Companion

## Summary
Separated the always-on Akari voice companion runtime from the Tkinter desktop UI lifecycle using a zero-dependency, single-instance background service with localhost-only IPC, transparent per-user Windows login startup, privacy mute/kill controls, and multi-turn continuous wake-to-command sessions.

## Architecture & Implemented Files

1. **Background Voice Companion Service (`core/voice/companion_service.py`)**
   - Single-instance background runtime owning the sole microphone wake-word standby loop and continuous multi-turn voice session (`standby → wake_detected → listening → processing → speaking → listening → standby`).
   - Exposes a localhost-only (`127.0.0.1:47831`) JSON-line TCP IPC server with commands: `ping`, `status`, `set_mic_enabled`, `mute`, `unmute`, `start_standby`, `stop_standby`, `send_text`, `shutdown`.
   - CLI entry point: `.venv\Scripts\pythonw.exe -m core.voice.companion_service` (plus `--status`, `--stop`, `--enable-startup`, `--disable-startup`).
   - Privacy & safety: 100% local Vosk wake detection, zero continuous cloud audio, zero continuous disk recordings, immediate privacy mute switch, and full `AethronOrchestrator.process()` safety/WhatsApp exclusion.

2. **Localhost IPC Client (`core/voice/companion_client.py`)**
   - Short-timeout localhost client (`CompanionClient`) with windowless background service spawner (`spawn_service()`).
   - Never communicates outside `127.0.0.1`.

3. **Transparent Windows Startup Manager (`core/voice/windows_startup.py`)**
   - Uses the standard per-user Windows Startup folder (`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\AETHRON_Akari_Voice.vbs`).
   - No hidden services, no registry persistence, no admin elevation, and strictly opt-in via user control.
   - Graceful `PermissionError` / `OSError` handling if Startup folder is inaccessible.

4. **UI Independence & Settings Controls (`desktop/settings.py`, `desktop/controller.py`, `desktop/app.py`)**
   - Added persisted preferences `keep_voice_service_running` (default `True`) and `mic_enabled` (default `True`).
   - `DesktopController.start_wake_standby()` connects to the running background service instead of spawning a duplicate microphone listener.
   - Closing the UI leaves the background voice companion running when `keep_voice_service_running` is `True`.
   - Added **Settings → Background Voice Companion** card with live status readout, privacy microphone toggle, keep-running toggle, Windows login startup toggle, and `Start Service` / `Stop Service` / `Refresh Status` buttons.

5. **Shoji Banner Multi-Root Safety (`desktop/app.py`)**
   - Passed `master=canvas` when loading `shoji_banner_*.png` and guarded `canvas.create_image()` against `TclError` across multiple Tkinter test roots.

## Verification & Honest Limitations
- **Focused tests:** `32 passed in 8.357s` (`test_background_voice_companion`, `test_phase_10_17_runtime_recovery`, `test_desktop`, `test_phase_10_16_akari_identity`).
- **Full deterministic suite:** `977 tests in 107.992s — OK (skipped=23)`, exit code `0`.
- **Not Executed (Requires Human Hardware & Windows Login Session):**
  - Live spoken `"Hey Akari"` microphone test with the UI minimized/closed, physical speaker playback, microphone disconnect/reconnect recovery on real USB/laptop audio hardware, and an actual Windows restart/login cycle were **not** performed automatically in this session.

### Quick Start / Manual Verification
- Start background service (windowless): `.venv\Scripts\pythonw.exe -m core.voice.companion_service`
- Check status: `.venv\Scripts\python.exe -m core.voice.companion_service --status`
- Stop service: `.venv\Scripts\python.exe -m core.voice.companion_service --stop`
- Toggle Windows login startup: **Settings → Background Voice Companion** (or `--enable-startup` / `--disable-startup`).

## Git Safety
- Pre-existing unstaged files (7), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
