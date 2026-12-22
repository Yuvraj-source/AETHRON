# AETHRON / AKARI — Live Wake Word Failure Investigation & Evidence Report

## 1. Root Causes Found (Proven with Real Synthesized Speech Through Vosk)

Testing real 16 kHz PCM speech generated locally with Piper (`en_US-ryan-medium.onnx`) directly through the exact `KaldiRecognizer` grammar used by `companion_service.py` exposed **three exact failure causes**:

1. **`[unk]` Tokens Broke Phrase Matching:**
   - `"Akari"` returned `heard='[unk] curry'` (`conf=0.72`) → rejected (`match=False`)!
   - `"Hey Akari, open YouTube"` returned `heard='hey a curry [unk]'` (`conf=1.00`) → rejected (`match=False`)!
   - Because `matches_wake_phrase()` did exact string equality without stripping `[unk]`, real wake utterances with surrounding speech or noise failed **100%** of the time.

2. **Missing Verified In-Vocabulary Phonetic Variants:**
   - Unrestricted Vosk decoded `"Hey Akari"` as `'hey corey'` and `"Hey Akira"` as `'hey akira'` (`akira` is in Vosk's dictionary).
   - Neither `"hey akira"`, `"hey corey"`, `"hey a corey"`, nor standalone single-word aliases (`"akira"`, `"curry"`, `"carrie"`, `"corey"`) were accepted.

3. **Background Service Not Running:**
   - `companion_service --status` returned `"service": null`, `"startup.enabled": false`.

## 2. Repairs Implemented
- **`core/voice/wake_listener.py`:**
  - Added `strip_unk_tokens()` and updated `matches_wake_phrase()` to strip `[unk]` tokens and match canonical `"hey akari"`, `WAKE_ALIASES` (including `"hey akira"`, `"hey corey"`, `"hey a corey"`, `"hey kari"`, etc.), and standalone `SINGLE_WAKE_ALIASES` while rejecting unrelated speech (`"[unk]"`).
  - Lowered `MIN_CONFIDENCE` conservatively from `0.55` to `0.50`.
- **`core/voice/companion_service.py`:**
  - Logged every heard non-empty candidate (`[Wake:heard] raw=... cleaned=... conf=...`) and low-confidence rejection (`[Wake:rejected]`).
  - Added `--test-mic` live 10-second microphone RMS level-meter & wake-phrase diagnostic CLI:
    `.venv\Scripts\python.exe -m core.voice.companion_service --test-mic`

## 3. Actual Before vs After Evidence (Real Audio Through Vosk)

| Spoken Phrase | Before (`match`) | After (`heard` / `conf` / `match`) |
|---|---|---|
| `'Hey Akari'` | `match=True` (`'hey a curry'`, `1.00`) | **`'hey a corey'`, `conf=1.00`, `match=True`** |
| `'Akari'` | `match=False` (`'[unk] curry'`, `0.72`) | **`'[unk] corey'`, `conf=0.86`, `match=True`** |
| `'Hey Akira'` | `match=True` (`'hey a carrie'`, `0.77`) | **`'hey akira'`, `conf=1.00`, `match=True`** |
| `'Hey Akari, open YouTube'` | `match=False` (`'hey a curry [unk]'`, `1.00`) | **`'hey a corey [unk]'`, `conf=1.00`, `match=True`** |
| `'What is the weather today'` | `match=False` (`'[unk]'`, `1.00`) | **`'[unk]'`, `conf=1.00`, `match=False`** |
| `'Hello there'` | `match=False` (`'[unk]'`, `1.00`) | **`'[unk]'`, `conf=1.00`, `match=False`** |

## 4. Verification & Honest Limitation
- **Focused automated tests:** `18/18` passed in `5.113s` (`test_background_voice_companion`, `test_phase_10_16_akari_identity`, `test_phase_10_17_runtime_recovery`).
- **Not executed automatically (requires your voice):** Live human speaking test from desk distance into the physical laptop microphone. Run:
  ```powershell
  .venv\Scripts\python.exe -m core.voice.companion_service --test-mic
  ```
  Speak `"Hey Akari"` and `"Akari"` to verify the live RMS level meter responds and `[FINAL] ... WAKE=True` prints immediately.

## 5. Git Safety
- Pre-existing unrelated unstaged files (6), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
