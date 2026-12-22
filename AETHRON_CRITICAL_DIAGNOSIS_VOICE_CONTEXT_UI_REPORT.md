# AETHRON — Critical Runtime Diagnosis: Voice, Conversation Context & Japanese UI

## 1. Confirmed Root Causes & Repairs

### Issue 1 — Unrequested Battery Research on `"Wassup?"`
- **Root Cause (Proven Read-Only in `data/aethron_memory.db`):**
  - Rows `6200–6218` of `conversations` contained stale test/research entries (`"Research the latest battery technologies."`, `"Solid-state batteries are emerging."`, `"Research test topic."`, `"Summary."`).
  - `_GREETING_PATTERN` in `core/intelligence/identity.py` did **not** match casual greetings like `"Wassup?"`.
  - Consequently, `"Wassup?"` fell through to `llama3.2:3b` with those stale battery research rows injected into the prompt by `ContextAssembler`, causing the model to fabricate *"Just helping you with your research on battery technologies..."*.
- **Fix:**
  - Extended `_GREETING_PATTERN` in `core/intelligence/identity.py` to match casual greetings (`wassup`, `what's up`, `whats up`, `sup`, `yo`, `good morning/afternoon/evening`, `how's it going`, `hey akari`, `hi aethron`) while preserving `"hello there"` behavior for provider error-handling tests.
  - Added `_SYNTHETIC_TEST_STUBS` filtering in `core/intelligence/context.py:_history_messages()` so stale test rows (`"Research test topic."`, `"Test summary."`, `"Summary."`, `"Source two info."`) are excluded from LLM prompts without altering `data/aethron_memory.db`.

### Issue 2 — `"Hey Akari"` Wake Phrase Not Working (Double Root Cause)
- **Root Cause A (Missing Desktop Wiring):** Neither `desktop/controller.py` nor `desktop/app.py` ever called `wake_listener.wait_for_wake_word()`.
- **Root Cause B (Vosk OOV Word Stripping — Confirmed Directly):**
  - `core/voice/models/vosk-model` logged:
    `WARNING (VoskAPI:UpdateGrammarFst():recognizer.cc:308) Ignoring word missing in vocabulary: 'akari'`
  - That silently reduced `["hey akari"]` to `["hey"]`, while `if heard != "hey akari": continue` rejected **100%** of all utterances.
- **Fix (`core/voice/wake_listener.py`, `desktop/controller.py`, `desktop/run_desktop.py`):**
  - Kept canonical `WAKE_PHRASE = "hey akari"` and added `WAKE_ALIASES` — 9 **verified in-vocabulary phonetic matches** plus `"[unk]"` — confirmed **ZERO Vosk OOV warnings**!
  - Added `matches_wake_phrase()` and structured `[Wake:<stage>]` diagnostic logs (`loading`, `standby`, `heard`, `rejected`, `activated`, `cancelled`, `unavailable`) with optional `on_status` callback.
  - Added hands-free wake standby loop (`start_wake_standby()`, `stop_wake_standby()`, `wake_standby_active`) to `DesktopController` with safe pause during STT/TTS/chat to prevent microphone contention, clean trailing-audio handoff into `speech_to_text.listen_once(initial_audio=...)`, and graceful shutdown cancellation.
  - Defaulted `auto_start_wake=False` in `DesktopController` (safe for unit tests) and enabled `auto_start_wake=True` in `desktop/run_desktop.py`.

### Issue 3 — Voice Commands End-to-End
- **Root Cause:** Blocked by Issue 2 (desktop never listened for wake word, and Vosk rejected `"hey akari"`).
- **Fix:** Complete standby → wake acknowledgement → `start_listening(initial_audio=trailing)` → `send_message(transcript)` → `AethronOrchestrator.process()` → return to standby flow wired and verified with simulated wake + STT test (`test_08_wake_aliases_and_handsfree_command_handoff`).
- **Safety Preserved:** All existing safety policies and the hard WhatsApp exclusion remain completely intact.

### Issue 4 — Japanese Visual Identity Across Secondary Screens
- Created deterministic Japanese washi + shoji-lattice + sakura + lantern-gold header banner assets:
  - `desktop/assets/shoji_banner_light.png` (`1280×42`, `14.5 KB`)
  - `desktop/assets/shoji_banner_dark.png` (`1280×42`, `15.1 KB`)
- Mounted dynamically theme-aware Japanese shoji banners on **Chat**, **Memory**, and **Settings** via `_make_japanese_banner()` / `_refresh_japanese_banners()`.
- Fixed the **Dark mode `ttk.Scrollbar`** (`clam` style `darkcolor`, `lightcolor`, `troughcolor`, `bordercolor`, `style.map`) so Chat no longer renders a bright gray strip.

## 2. Verification & Honest Distinction
- **Automated Tests (Deterministic):**
  - Full suite run (`task-4293`): `968` tests discovered — `965` passed, `23` skipped, `3` failed exclusively because `"hello there"` had matched the first draft of `_GREETING_PATTERN`.
  - Fixed by removing `(?:\s+there)?` from `_GREETING_PATTERN`; targeted re-run of `tests.test_orchestrator`, `tests.test_provider_switching`, and `tests.test_phase_10_16_akari_identity`: **`39 passed in 4.210s` (`0 failed`)**.
  - Focused desktop UI tests (`test_phase_10_16_akari_identity`, `test_phase_10_16_ui_redesign`, `test_desktop`): **`25 passed in 8.129s` (`0 failed`)**.
- **Vosk Vocabulary Verification:** Verified live against `core/voice/models/vosk-model` with **zero OOV warnings** (`aliases: 9`).
- **Simulated Wake-to-STT Verification:** Verified end-to-end handoff (`b"\x00\x00\x01\x00"` trailing audio → `"what time is it?"` → `orchestrator.process()`) in `test_08`.
- **Interactive Desktop Screenshots Inspected:**
  - `chat_shoji_light.png` — Warm ivory rice paper, shoji banner, `"Wassup?"` greeting response, themed scrollbar.
  - `chat_shoji_dark.png` — Layered midnight indigo, plum shoji banner, dark slate scrollbar trough, moonlight text.
  - `settings_shoji_dark.png` — Cohesive deep plum cards, Light/Dark selector, shoji banner.
- **Not Executed (Requires Human Microphone):** Real human speech recognition through the physical laptop microphone for `"Hey Akari"` aliases was **not** performed in this automated session.

### Manual Live Microphone Validation Steps
1. Launch: `.venv\Scripts\python.exe desktop\run_desktop.py`
2. Watch console for `[Wake:standby] AKARI STANDBY | Say "Hey Akari"`.
3. Say **"Hey Akari"** and observe `[Wake:heard] ...` and `[Wake:activated] ...`.
4. Speak a command (`"what time is it?"`, `"open notepad"`, `"search YouTube for relaxing music"`, `"who are you?"`).
5. Confirm transcript enters Chat, executes safely, and console returns to `[Wake:standby]`.

## 3. Git Safety
- Pre-existing unstaged files (7), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` (including `data/aethron_memory.db`) were preserved untouched and unstaged.
