# AETHRON Phase 10.7 — Performance Baseline

**Date:** 2026-12-22  
**Branch:** `master` at `7742b67`  
**Hardware:** Windows 11, Python 3.12.2, 16 GB RAM, integrated graphics, Ollama (`llama3.2:3b` = `2.57 GB`, `size_vram: 0`, `context_length: 4096`).

## Measured Before-Optimization Baseline

| Operation | Runs | Median | Max | Notes |
|---|---|---|---|---|
| `discover_registry_app_paths()` | 20 | `9.41 ms` | `131.08 ms` | Re-scanned entire Windows Registry + `os.path.isfile()` every call |
| `resolve_windows_application("power point")` | 20 | `8.41 ms` | `10.27 ms` | Triggered uncached Registry scan |
| `classify_intent("Open Wikipedia in Firefox.")` | 50 | `0.14 ms` | `2.22 ms` | Already fast regex path |
| `parse_local_task("Open Wikipedia in Firefox.")` | 20 | `0.02 ms` | `0.58 ms` | Already fast |
| `parse_local_task("Open PowerPoint and Excel")` | 20 | `24.22 ms` | `39.35 ms` | Triggered **2** uncached Registry scans |
| Live Ollama `llama3.2:3b` **cold** call | 1 | `5.200 s` | `5.200 s` | Loaded from disk (`loaded_before: []`) |
| Live Ollama `llama3.2:3b` **warm** call | 1 | `0.235 s` | `0.235 s` | **22.1× faster** than cold load |

*(Note: Ollama default `keep_alive` was 5 minutes, and `_ollama_chat()` did not pass `keep_alive` or forward `OllamaProvider.model`.)*
