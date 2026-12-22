# AETHRON Phase 10.8 — Latency Root-Cause Report

**Date:** 2026-12-22

## Confirmed Bottleneck Found & Repaired
- **Root Cause:** `AethronOrchestrator.process()` (`core/intelligence/orchestrator.py:754–763`) unconditionally invoked `provider.extract_memories(user_message)` **synchronously on the user's critical response path** after every chat completion — even for pure factual/math questions (`"What is 2+2? Reply briefly."`).
- **Measured Impact:** On live `ollama/llama3.2:3b` (warm, `keep_alive=15m`), this redundant second LLM call added **`~15.6 seconds`** on top of a `1.6s` chat response (`1.61s → 17.28s`).
- **Minimal Repair:** Added `_should_extract_memories(user_message, intent)` inside `core/intelligence/orchestrator.py` (no new module/feature). Skips `extract_memories()` on pure factual questions lacking personal/project/preference/memory cues, while keeping memory extraction **100% active** on first-person/preference/goal/project statements and `memory_request` intents. Also replaced the silent `except Exception: pass` with `_logger.debug(...)`.
