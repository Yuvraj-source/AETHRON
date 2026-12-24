# AETHRON — Phase 10.19: Voice-to-Action Integration Repair, Live Listening Diagnostics & Latency Reduction

## 1. Confirmed Root Causes
1. **Why `"Akari, open Chrome and play a Justin Bieber song on YouTube."` Returned `"I am a text-based AI..."` AND Was Slow:**
   - `core/intelligence/orchestrator.py` only stripped `^(?:hey|hi|hello)\s+(?:akari|aethron)[,! ]+` and only matched `open|launch|go to|search youtube|play on youtube|search (the web|google|browser)`.
   - Natural voice/typed phrasings like `"Akari, open Chrome..."`, `"Hey Akira, please open Chrome..."`, or `"Can you play a Justin Bieber song on YouTube?"` missed `_try_direct_user_action()` completely and fell through to `llama3.2:3b` (3–12s LLM latency).
   - `build_system_prompt()` in `core/intelligence/identity.py` did not explicitly state that AETHRON has a real Windows desktop/browser automation layer, causing the model to claim it was a text-only AI.
2. **Listening-State Visibility Gap:**
   - `VoiceCompanionService.status()` reported `mic_stream_open=True` without proving audio buffers were actively arriving (`frames_processed`).
3. **Missing Per-Turn Latency Instrumentation:**
   - `VoiceCompanionService` did not measure or expose `stt_ms`, `process_ms`, `tts_ms`, or `total_ms`.

## 2. Repairs Implemented
- **`core/intelligence/orchestrator.py`:**
  - Loop-strips up to 3 leading address/politeness prefixes (`akari`, `akira`, `aethron`, `hey/hi/hello ...`, `please`, `can you`, `could you`, `would you`, `go ahead and`).
  - Expanded direct action verb dispatch to include `open`, `launch`, `go to`, `play`, `search youtube/the web/google/browser/for`, `calculate`, `compute`.
  - Both voice and typed commands share the exact same `_try_direct_user_action()` path, WhatsApp approval gate, and honest execution status contract (`completed_unverified`, `failed`, `blocked_policy`, `awaiting_approval`).
- **`core/intelligence/identity.py`:**
  - Added `AVAILABLE DESKTOP & BROWSER CAPABILITIES` section clarifying Akari is NOT a text-only AI, while strictly forbidding false completion claims and preserving explicit WhatsApp approval.
- **`core/voice/companion_service.py`:**
  - Added live `frames_processed` counter incremented on every consumed PCM buffer.
  - Added per-turn `last_latency_ms` (`stt_ms`, `process_ms`, `tts_ms`, `total_ms`) logged as `[Latency] ...` and exposed in `status()`.
- **`desktop/akari_orb.py`:**
  - Added explicit `ORB_MIC_NO_INPUT = "mic_no_input"` (`MIC OPEN / NO INPUT`) when `mic_stream_open=True` and `wake_listener_running=True` but `frames_processed == 0` after 3s uptime.
  - Added `Frames` and `proc <ms>` to the hover tooltip.
- **`tests/test_phase_10_19_voice_action.py`:**
  - Added 3 focused tests covering Akari/Akira/politeness-prefixed multi-step Chrome+YouTube routing (zero LLM calls, fast path), capability prompt text, and `ORB_MIC_NO_INPUT` detection.

## 3. Verification & Latency Impact
- **Focused automated tests:** **`18/18` passed in `4.132s`** (`test_phase_10_19_voice_action`, `test_phase_10_17_runtime_recovery`, `test_akari_orb`, `test_background_voice_companion`).
- **Action routing latency:** Direct commands (`"Akari, open Chrome and play..."`, `"Can you play..."`, `"Akari, what time is it?"`) now complete deterministically in **`< 50 ms`** (0 LLM calls) instead of falling through to a 3–12s Ollama round-trip.
- **Not executed automatically (requires live human mic/speakers/Chrome):** Spoken end-to-end Chrome playback verification (Playwright not installed, playback remains honestly reported as `completed_unverified`) and interactive observation of `ORB_MIC_NO_INPUT` / `last_latency_ms` during live speech. Restart any already-running background service (`companion_service --stop` then relaunch) to load the new telemetry and routing.

## 4. Git Safety
- Pre-existing unrelated unstaged files (6), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
