# AETHRON Phase 10.7 — Latency Analysis

**Date:** 2026-12-22

## Ranked Bottlenecks (Evidence-Based)
1. **Cold Ollama Model Reloading (`~5.2s` vs `~0.24s–0.45s` warm):** Biggest single user-facing latency cliff. On a 16 GB CPU-only laptop (`size_vram: 0`), unloading `llama3.2:3b` after 5 min idle forces a `5+ second` reload on the next turn.
2. **Uncached Windows Registry `App Paths` Scanning (`8.4–131.1 ms`):** Every `resolve_windows_application()` and multi-step `parse_local_task()` re-enumerated `HKCU`/`HKLM` + `WOW6432Node` and called `os.path.isfile()`.
3. **Missing `model` Forwarding in `_ollama_chat()`:** `OllamaProvider(model=...)` silently ignored its own `self.model` and always sent global `MODEL` (`llama3.2:3b`).
4. **Circular Import Defect (Caught During Profiling):** `core/automation/windows_apps.py` imported `core.intelligence.error_handling` (unused) at module top level, failing whenever `windows_apps` was imported before `core.intelligence`.
5. **Already Negligible (`<0.2 ms`):** `classify_intent()` and single-site `parse_local_task()` are already sub-millisecond and were intentionally left untouched.
