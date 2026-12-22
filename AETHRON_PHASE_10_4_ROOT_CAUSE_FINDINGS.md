# AETHRON Phase 10.4 — Prioritized Root-Cause Findings

**Date:** 2026-12-22  
**Branch:** `master` at `6fd47d6`  
**Classification:** P0 (Safety / Integrity / False Success) · P1 (Major Intelligence / Execution / Accuracy) · P2 (Integration / Reliability / Learning) · P3 (Maintainability / Performance / Usability)

*(Note: Zero P0 safety/shell-bypass or false-verified defects were confirmed in the current baseline. `windows_apps.py:8` regex hit for `shell=True` was verified to be inside a docstring comment, not executable code.)*

---

## P1 — Major Intelligence, Execution & Accuracy Weaknesses

| ID | Subsystem | Description & Evidence | Root Cause (Confirmed) | Proposed Repair | Risk |
|---|---|---|---|---|---|
| **F-01** | `core/testing/live_testing.py` | `MODE_ADAPTIVE_INVESTIGATION` passes `available_tools=set()` and a no-op executor `lambda st, hyps, ctx: []`. | Mode was wired as a skeleton; never connected to `ResearchEngine` or read-only local tools. | Attach safe read-only tool adapter (`ResearchEngine` + filesystem inspection) with honest evidence typing. | Medium |
| **F-02** | `core/testing/live_testing.py` | `MODE_RESEARCH_INVESTIGATION` passes a stub lambda returning `"No live external probe executed."`. | Same skeleton wiring; bypasses existing `orchestrator._research_engine`. | Route `evidence_executor` to `ResearchEngine` read-only retrieval with citation preservation. | Medium |
| **F-03** | `core/testing/live_testing.py` + `core/intelligence/orchestrator.py` | `IntegratedCognitiveLoop()` runs with **no `executor_fn`**, **no `world_model`**, **no `experience_store`**, **no `prediction_error_store`**, **no `strategy_selector_engine`**. | Default runtime factory never initializes or injects the persistent cognitive stack. | Create a single lazy `CognitiveRuntime` factory owned by `AethronOrchestrator` and shared by `LiveTestingSessionManager` and `desktop/app.py`. | Medium |
| **F-04** | `core/intelligence/skills/builtin.py` | `AppOpenSkill` still checks legacy `APPS` (7 apps) / `WEBSITES` (4 sites) instead of `windows_apps.py`. | Phase 9.3–10.3 repaired `safe_task_tools`/`windows_apps` without migrating built-in skills. | Delegate `AppOpenSkill` & `WebsiteOpenSkill` validation/resolution to `windows_apps.resolve_windows_application()` while keeping approval flags intact. | Low |
| **F-05** | `core/testing/goal_contract.py` | `ExecutionContract` is only instantiated for `create_folder_and_docx`, not app launches, browser navigation, missions, or research. | Contract added as a targeted fix in Phase 9.2.1; never promoted to all task kinds. | Construct and verify `ExecutionContract` for Windows app launches, browser opens (preserving explicit `browser=` + URL), and mission steps. | Low |

---

## P2 — Integration, Reliability, Recovery & Learning Weaknesses

| ID | Subsystem | Description & Evidence | Root Cause (Confirmed) | Proposed Repair | Risk |
|---|---|---|---|---|---|
| **F-06** | `core/intelligence/` | **5 core intelligence modules have 0 importers in `core/` or `desktop/`:** `diagnostic_reasoning`, `experience`, `improvement_adoption`, `mechanism_discovery`, `self_evaluation_cycle`. | Added as incremental research phases with unit tests only; never wired into runtime lifecycle. | Wire `experience` + `self_evaluation_cycle` into `CognitiveRuntime` (human-gated, read-only proposal mode); document research-only modules clearly. | Medium |
| **F-07** | `core/vision/` | **3 vision modules have 0 importers in `core/` or `desktop/`:** `image_quality`, `temporal_perception`, `visual_evaluation`. | Added as validation phases; `camera_panel.py` / `inference.py` do not call `image_quality` pre-flight diagnostics automatically. | Wire `image_quality` warning check into `run_unified_perception()` so blurry/dark frames trigger honest quality caveats. | Low |
| **F-08** | Error Handling | **3 competing error-diagnosis helpers:** `goals.py:diagnose_failure()`, `operational.py:diagnose_failure_category()`, `error_handling.py:classify_error()`. | Incremental phase additions without consolidating callers. | Make `error_handling.classify_error()` the single source of truth; delegate the older two functions as thin backward-compatible wrappers. | Low |
| **F-09** | Error Observability | **41 silent `except: pass` blocks** across 19 `core/` files (top: `cognitive_loop.py` 5, `mission_executor.py` 4, `research_engine.py` 4, `strategy_improvement.py` 3, `audio_manager.py` 3). | Defensive swallowing added during rapid phase development. | Replace silent swallows in critical execution/learning paths with structured warning logs or trace entries. | Low |
| **F-10** | Windows Discovery | UWP / Microsoft Store apps without Registry `App Paths` entries and Start Menu `.lnk` shortcuts are not discovered. | `windows_apps.py` scans Registry `App Paths` + known paths + `PATH` only. | Add optional cached read-only Start Menu / `Get-StartApps` fallback when Registry + `PATH` miss. | Low |

---

## P3 — Maintainability, Testing & External Limitations

| ID | Subsystem | Description & Evidence | Classification | Proposed Action |
|---|---|---|---|---|
| **F-11** | `tests/` | Only **1/85** test files (1.2%) uses `subTest()`; **37/85** (43.5%) use mocks/patches. | Confirmed gap | Expand parameterized end-to-end & contract tests (see `AETHRON_PHASE_10_4_TEST_COVERAGE_GAPS.md`). |
| **F-12** | Repo hygiene | Multiple `.backup` / `.bak` files remain inside `core/` (e.g. `brain.py.backup_*`, `speech_to_text.py.20261215_*`). | Confirmed (non-functional) | Leave untouched during audit; archive out of `core/` only with explicit user approval. |
| **F-13** | External deps | Playwright not installed; OpenAI quota exhausted; `faster_whisper`/`numpy` absent in test env. | External / hardware constraint | Keep honest capability reporting; no fake fallbacks. |
| **F-14** | Local LLM Ceiling | `llama3.2:3b` limits complex multi-step planning, subtle contradiction detection, and structured JSON reliability. | Model capability constraint | Use deterministic Python contracts/verifiers around the 3B model; consider optional larger local/cloud model when available. |
