# AETHRON Phase 10.7 — Speed vs. Accuracy Comparison

**Date:** 2026-12-22

| Benchmark | Before | After | Speedup | Accuracy / Safety Impact |
|---|---|---|---|---|
| `discover_registry_app_paths()` (median) | `9.41 ms` | `0.001 ms` | **~9,410×** | Unchanged (60s TTL + defensive copy) |
| `resolve_windows_application("power point")` (median) | `8.41 ms` | `0.083 ms` | **101×** | Unchanged (`POWERPNT.EXE`) |
| `parse_local_task("Open PowerPoint and Excel")` (median) | `24.22 ms` | `0.179 ms` | **135×** | Unchanged (both steps preserved) |
| `classify_intent("Open Wikipedia in Firefox.")` (median) | `0.14 ms` | `0.108 ms` | ~1.3× | Unchanged (`clarify=False`) |
| Live Ollama `llama3.2:3b` cold vs warm | `5.200 s` (cold) | `0.448 s` (warm, `keep_alive=15m`) | **11.6×** vs cold | Identical reply (`OK`); expires in 15 min |
| Full deterministic test suite | `923 passed, 23 skipped` (`112.172s`) | **`927 passed, 23 skipped, 0 failed` (`95.325s`)** | **16.8s faster** | Zero safety/verification checks removed |

## Not Yet Implemented (Future Optimization Opportunities)
- Token streaming to Tkinter desktop UI (requires UI threading design).
- Parallelizing independent read-only research queries (kept conservative for 16 GB RAM).
- Adaptive multi-model routing (requires a second fast/capable local or cloud text model; OpenAI quota currently exhausted).
