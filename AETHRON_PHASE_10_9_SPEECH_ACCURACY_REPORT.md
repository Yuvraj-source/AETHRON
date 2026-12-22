# AETHRON Phase 10.9 — Speech Recognition Accuracy & Robustness Report

**Date:** 2026-12-22  
**Branch:** `master` (on top of `25235bf`)

---

## 1. Confirmed Root Causes Found
1. **Fixed RMS endpoint threshold (`SPEECH_THRESHOLD = 0.005`)** in `core/voice/speech_to_text.py`: Ambient laptop fan/AC noise > `0.005` could prevent silence detection until the 15s timeout expired, while quiet speech < `0.005` could be missed entirely.
2. **Coarse chunk size (`BLOCK_SIZE = 4000`, 250 ms)** with only 2-chunk pre-roll.
3. **No audio conditioning before Whisper:** Raw `float32` audio was sent without DC-offset removal, quiet-speech normalization, or clipping warning.
4. **No segment confidence / hallucination filtering:** Segments with low `avg_logprob` or high `no_speech_prob` were concatenated unconditionally.
5. **No wake-word → STT handoff buffer or cancellation** in `core/voice/wake_listener.py`: Opening words spoken right after `"hey wake up"` were discarded on stream close, and `audio_queue.get()` blocked indefinitely with no `stop()` hook.
6. **No exclusive microphone lock & fragile device fallback** in `core/audio/audio_manager.py`: Two threads could contend for the same mic, and `sd.RawInputStream(...)` ran outside `try/except`, aborting fallback to secondary mic devices.

*(Confirmed architecture: Vosk uses a narrow grammar **solely** for `"hey wake up"` wake-word detection; unrestricted English speech recognition uses `faster_whisper` `base.en`, which is installed alongside `numpy`, `sounddevice`, and `vosk`.)*

## 2. Targeted Repairs Implemented
- **`core/audio/audio_manager.py`:** Added module-level `_MIC_LOCK` for exclusive microphone ownership and moved `sd.RawInputStream(...)` creation inside the `try/except` fallback loop.
- **`core/voice/speech_to_text.py`:**
  - `BLOCK_SIZE = 1600` (100 ms chunks) with 5-chunk pre-roll (0.5 s) so opening syllables are preserved.
  - Bounded adaptive ambient noise-floor threshold (`_adaptive_threshold`, `MIN=0.003`, `MAX=0.04`, `NOISE_MULTIPLIER=2.5`).
  - `_prepare_audio_for_whisper()`: DC-offset removal, quiet-speech normalization (capped at `8.0×`), and clipping detection (`peak >= 0.99`).
  - `_filter_reliable_segments()`: rejects low-confidence (`avg_logprob < -1.2`) and non-speech (`no_speech_prob > 0.85`) segments so AETHRON avoids executing misheard commands.
  - Optional `initial_audio=` parameter on `listen_once()` for seamless wake-word trailing-audio handoff.
- **`core/voice/wake_listener.py`:** Added cooperative `stop()` / `reset()` cancellation (`queue.get(timeout=0.25)`) and optional `return_trailing_audio=True` drain on activation.

## 3. Honest Validation Status
- **Deterministic & synthetic signal tests (`tests/test_phase_10_9_voice_accuracy.py` + `tests/test_voice_pipeline.py`):** **20/20 passed**.
- **Full deterministic test suite:** **935 passed, 23 skipped, 0 failed** in `114.710s` (exit code `0`).
- **Live microphone WER / real-room human speech benchmark:** **NOT TESTED** in this headless session (requires live human speaker on the laptop microphone). Do not claim measured WER reduction until live human voice testing is performed.

## 4. Live Human Validation Checklist
1. Speak 5 short factual questions from normal desk distance and confirm first-attempt transcription.
2. Speak 1–2 quiet sentences and confirm normalization captures them without clipping.
3. Run with laptop fan / room noise and confirm silence endpointing stops cleanly within ~1.2s.
4. Say `"hey wake up"` immediately followed by a command and confirm opening words are not dropped.
5. Note `core/voice/speech_to_text.py` had a 1-line pre-existing BOM/line-ending diff — review `git diff` carefully before staging or committing voice files.
