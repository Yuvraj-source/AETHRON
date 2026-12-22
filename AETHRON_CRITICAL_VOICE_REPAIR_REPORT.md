# AETHRON / AKARI — Critical Voice Failure Root-Cause Diagnosis & Repair

## 1. Confirmed Hardware & Code Root Causes

Real hardware probing (`probe_voice_hw.py`) on this Windows 11 laptop proved:

1. **TTS Was Permanently Reported Unavailable in Desktop (`desktop/controller.py`):**
   - `pyttsx3` is **not** installed on this machine (`False`), while **`C:\AETHRON\.venv\Scripts\piper.exe`** AND **`core\voice\voices\en_US-ryan-medium.onnx`** **are** both installed!
   - `DesktopController` only checked `importlib.util.find_spec("pyttsx3")`, forcing `self._tts_available = False` 100% of the time and silently skipping all voice output.

2. **Piper Invoked by Bare Name & Return Value Inverted (`core/voice/voice_engine.py`):**
   - `voice_engine.py` ran `["piper", ...]` instead of resolving `Path(sys.executable).parent / "piper.exe"` (`shutil.which("piper")` returned `None`).
   - `_play_with_interruption()` returned `interrupted` (`False` when playback completed normally!), causing `speak()` to report failure for every successful utterance.
   - `_play_with_interruption()` also reopened the microphone during playback, creating echo self-interruption and `_MIC_LOCK` contention with wake/STT loops.

3. **Quiet Laptop Microphone Below Normalization Floor (`core/voice/speech_to_text.py`):**
   - Real capture on `[1] Microphone Array (2- Realtek(R) [MME]` returned valid 16 kHz mono PCM (`12,800–16,000` bytes) with ambient `rms=0.00034–0.00064`, `peak=0.00311–0.00531`.
   - `_prepare_audio_for_whisper()` skipped boosting whenever `peak <= 0.005`.

4. **Background Service Not Running:**
   - `companion_service --status` reported `"service": null` and `"startup.enabled": false`.

## 2. Repairs Implemented

- **`core/voice/voice_engine.py`:**
  - Added `_resolve_piper_binary()` (checks active `.venv\Scripts\piper.exe` first, then `PATH`), `_piper_available()`, `tts_backend_name()`, and `is_tts_available()`.
  - Fixed Piper playback to play directly via `sd.play()`/`sd.wait()` with cooperative `_stop_event` polling (no mic reopening during TTS) and return **`not _stop_event.is_set()`** (`True` on normal completion).
  - Logged explicit `[TTS error]` diagnostics instead of swallowing exceptions silently.
- **`desktop/controller.py`:**
  - Replaced `pyttsx3`-only probe with `voice_engine.is_tts_available()` / `tts_backend_name()`.
  - Added `run_voice_diagnostics(probe_mic=False)` returning real probed mic candidates, optional 0.5s RMS/peak capture, Vosk model status, Whisper availability, and real TTS backend.
  - Restored `"I'm here, Master Yuvi. AETHRON voice output is online."` in `test_voice_output()`.
- **`core/voice/speech_to_text.py`:**
  - Lowered quiet-mic normalization floor from `0.005` to `0.0015` (gain capped at `12.0×`).
- **`desktop/app.py`:**
  - Added live **Test Mic (0.5s)** and **Test TTS** buttons and honest diagnostics readout label in **Settings → Background Voice Companion**.

## 3. Verification Results

- **Live Hardware Probe (Executed on This Laptop):**
  - **Mic:** `[1] Microphone Array (2- Realtek(R) [MME]` — live capture OK (`12,800` bytes, `rms=0.00034`, `peak=0.00311`).
  - **Vosk Wake Model:** `exists: True`, `9` in-vocabulary aliases, **0 OOV warnings**.
  - **Whisper STT (`base.en`):** `deps_available: True`, cached model present (`models--Systran--faster-whisper-base.en`).
  - **Piper TTS Synthesis:** `C:\AETHRON\.venv\Scripts\piper.exe` + `en_US-ryan-medium.onnx` synthesized live **`rc=0`, `68,864` samples, `22,050 Hz`, `3.12 s` WAV**, `stderr=''`.
  - **`DesktopController.voice_capabilities()`:** `stt_available: True`, `tts_available: True`, `tts_note: 'Piper TTS (en_US-ryan-medium.onnx)'`.
- **Automated Tests:**
  - Full deterministic suite: **`977 tests in 107.611s — OK (skipped=23)`**, exit code `0`.
  - `test_desktop`: **`14/14` passed in `5.914s`**.
- **Not Executed (Requires Human Spoken Input & Listening):**
  - Live human speech recognition of `"Hey Akari"` / `"Open YouTube"` / follow-up commands with the UI open, minimized, and closed, and human confirmation of audible speaker playback were **not** executed automatically.

## 4. Remaining Steps / Manual Verification
1. Start background service: `.venv\Scripts\pythonw.exe -m core.voice.companion_service`
2. Open **Settings → Background Voice Companion** and click **Test Mic (0.5s)** while speaking, then click **Test TTS** to confirm audible Piper voice output.
3. Say **"Hey Akari"** → **"Open YouTube"** → **"What time is it?"** and confirm continuous follow-up listening and spoken replies.

## 5. Git Safety
- Pre-existing unrelated unstaged files (6), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
