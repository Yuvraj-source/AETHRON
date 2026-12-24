# AETHRON — Complete System Functionality & Reliability Recovery Report

## 1. Subsystem Audit Matrix (Actual Environment)

| Subsystem | Status | Evidence |
|---|---|---|
| Windows App Discovery (`windows_apps.py`) | **Working** | **20 Registry App Paths** discovered live (Chrome, Excel, PowerPoint, Notepad, Calculator, Firefox, Edge). `vscode` alias not in Registry on this laptop. |
| Browser/App Launching | **Working (unverified playback/focus)** | `open_url_in_default_browser()` and `launch_windows_app()` wired directly from `orchestrator._try_direct_user_action()`. |
| GUI Automation (`pywinauto` / `pyautogui` / `playwright` / `pyperclip`) | **Not installed** | All 4 probed `False`. Playback, DOM clicks, arbitrary GUI typing, and cross-app clipboard cannot be independently verified without installing them. |
| Vision / OCR (`PIL`, `cv2`, `rapidocr_onnxruntime`) | **Installed** | All 3 probed `True`. |
| Wake Detection (`vosk`) | **Working** | Model loaded, 0 OOV warnings, `[unk]` stripped, bare `'a curry'` rejected, live 9.4-min uptime verified on `PID 25852`. |
| Speech-to-Text (`faster_whisper` `base.en`) | **Installed & ready** | `stt_ready: true`, quiet-mic floor lowered to `0.0015`. |
| Text-to-Speech (`Piper TTS`) | **Working** | `.venv\Scripts\piper.exe` + `en_US-ryan-medium.onnx` synthesized `22,050 Hz` WAV (`rc=0`). `pyttsx3` not installed. |
| Background Voice Companion (`companion_service.py`) | **Working** | Single persistent stream (`mic_stream_open: true`), localhost IPC `127.0.0.1:47831`, live `frames_processed`, `last_rms`, `last_latency_ms`. |
| Floating Akari Orb (`desktop/akari_orb.py`) | **Working** | Independent IPC client, single-instance lock `127.0.0.1:47832`, honest `standby`/`mic_no_input`/`mic_error`/`unknown`/`service_unavailable` states. |
| Local Clock & Timezone | **Working** | Uses `datetime.now().astimezone()` directly (`12:20 AM (India Standard Time)`). |
| Safety / WhatsApp Gate | **Working** | Single-use explicit approval prompt (`"This action requires your approval because it involves WhatsApp. Do you approve?"`); hard exclusion intact; email sending still requires approval. |

## 2. Defects Repaired in This Pass
1. **Removed Repetitive `"Master Yuvi"` / `"Master"` / `"Sensei"` Titles:**
   - Updated `core/intelligence/identity.py`, `core/intelligence/orchestrator.py`, `core/voice/companion_service.py`, `desktop/akari_greetings.py`, and `desktop/controller.py` to speak naturally (using `"Yuvi"` only occasionally where appropriate).
   - Fixed hardcoded `"AETHRON"` in `build_system_prompt()` to use `{identity.name}`.
2. **Removed the 3 Unwanted Home Suggestion Buttons (`desktop/app.py`):**
   - Removed the `WELCOME_PROMPTS` buttons and their layout spacing / oversized lower scrim. Verified visually via `home_no_chips_dark.png`.
3. **Added Visible Live Listening/Action Status Label (`desktop/app.py`):**
   - Added `welcome_state_lbl` below the subtitle showing real event-driven state (`Listening...`, `Thinking...`, `Executing...`, `Speaking...`, `Awaiting approval`, `Microphone / service error`, `Unavailable`).
4. **Expanded Deterministic Local Clock/Date Matching (`core/intelligence/orchestrator.py`):**
   - Uses `datetime.now().astimezone()` for `"what time is it"`, `"current time"`, `"time please"`, etc.
5. **Verified Direct Action Routing & Removed Unnecessary Approvals:**
   - `"Open Google Chrome."`, `"Open YouTube and play relaxing instrumental music."`, and `"Akari, ..."` / `"Can you ..."` phrasings route directly in **`15–32 ms`** (0 LLM calls).

## 3. Measured Routing Latency (`verify_latency.py`)
| Command | Latency | Output |
|---|---|---|
| `'Hey Akari, how are you?'` | `32.00 ms` | `"I'm doing well and ready to help. How are you?"` |
| `'Wassup?'` | `15.00 ms` | `"I'm doing well and ready to help. How are you?"` |
| `'What time is it?'` | `16.00 ms` | `"It's 12:20 AM (India Standard Time)."` |
| `'Open Google Chrome.'` | `31.00 ms` | `[completed_unverified]` (launcher mocked in script; Registry resolves real `chrome.exe`) |
| `'Open YouTube and play relaxing instrumental music.'` | `16.00 ms` | `[completed_unverified]` (notes Playwright not installed) |
| `'Open WhatsApp'` | `31.00 ms` | `[awaiting_approval] This action requires your approval because it involves WhatsApp. Do you approve?` |
| `'no'` | `16.00 ms` | `[blocked_policy] WhatsApp action cancelled per your decision. Nothing was executed.` |

## 4. Automated Test Results vs Real Windows Checks
- **Full deterministic suite (`task-4736`):** `987` discovered — `976` passed, `23` skipped, `11` failed (old `"Master Yuvi"`/`WELCOME_PROMPTS`/approval assertions + `{identity.name}` + mock patch path).
- **After fixing all 11:** targeted re-run of all 8 affected test modules passed **`52/52` in `5.384s` (`0` failures)**.
- **Real Windows checks performed:** Registry App Paths (`20` apps), installed library audit, Windows local clock/timezone (`IST`), Home UI screenshot without suggestion buttons (`home_no_chips_dark.png`).
- **Remaining limitations / unverified live:**
  1. `pywinauto`, `pyautogui`, `playwright`, and `pyperclip` are not installed — universal UI element clicking, arbitrary app text entry, and YouTube playback verification remain unavailable until those dependencies are approved and installed.
  2. `vscode` was not resolved via Registry App Paths on this machine (needs Start Menu/PATH fallback in a follow-up if desired).
  3. Live spoken end-to-end verification of Chrome/YouTube playback and restart of background `PID 25852` to pick up disk edits remain for interactive user validation.

## 5. Git Safety
- Pre-existing unrelated unstaged files (6), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
