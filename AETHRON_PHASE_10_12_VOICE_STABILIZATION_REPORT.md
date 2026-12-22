# AETHRON Phase 10.12 — Voice Pipeline Stabilization Report

**Date:** 2026-12-22  
**Branch / Baseline Commit:** `master` at `6fb56f5` (Phase 10.11)  
**Scope:** Stabilization, validation, and safe Git consolidation of Phase 10.9 & Phase 10.11 voice changes. Zero new features, wake words, or voice modes added.

## Consolidated Voice Changes Reviewed
1. **`core/audio/audio_manager.py`** (55 lines changed): Module-level `_MIC_LOCK` for exclusive microphone ownership; moved `sd.RawInputStream(...)` creation inside the `try/except` fallback loop so a single failing mic device falls back cleanly to secondary candidates.
2. **`core/voice/speech_to_text.py`** (82 lines changed): `BLOCK_SIZE=1600` (100 ms chunks), 5-chunk pre-roll (0.5 s), bounded adaptive ambient noise threshold (`MIN=0.003`, `MAX=0.04`, `NOISE_MULTIPLIER=2.5`), DC-offset removal + quiet-speech normalization (capped at `8.0×`) + clipping detection (`peak >= 0.99`), segment confidence/hallucination filtering (`avg_logprob < -1.2`, `no_speech_prob > 0.85`), and `listen_once(initial_audio=...)` accepting both `bytes`/`bytearray`/`memoryview` `int16` PCM and `float32` `np.ndarray`.
3. **`core/voice/wake_listener.py`** (42 lines changed): Cooperative `stop()` / `reset()` cancellation (`queue.get(timeout=0.25)`) and optional `return_trailing_audio=True` drain on wake activation so words spoken immediately after `"hey wake up"` are preserved.
4. **Regression Tests Consolidated:** `tests/test_phase_10_9_voice_accuracy.py` (5 tests) and `tests/test_phase_10_11_runtime_integration.py` (3 tests).

*(Note: Unrelated pre-existing unstaged files — `core/voice/voice_engine.py`, `memory_*`, `mission_*`, `scripts/aethron_full_capability_audit.py` — plus Phase 10.5 `JR_AETHRON_*.md` docs and `data/` remain untouched.)*
