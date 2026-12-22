# AETHRON Phase 10.3 — Architecture & Integration Audit

**Date:** 2026-12-22  
**Branch / Baseline Commit:** `master` at `fbca55f` (Phase 10.2)  
**Environment:** Windows 11, Python 3.12.2 (`.venv`), Ollama, SQLite

---

## 1. Execution-Flow & Dependency Map

```mermaid
flowchart TD
    U["User Input (Desktop UI / Voice / Live Testing)"]
    U --> LT["LiveTestingSessionManager (core/testing/live_testing.py)"]
    U --> OR["AethronOrchestrator (core/intelligence/orchestrator.py)"]
    LT --> VG["Visual Evidence Gate (core/vision/grounding.py)"]
    LT --> STT["parse_local_task() (core/testing/safe_task_tools.py)"]
    STT --> GC["ExecutionContract (core/testing/goal_contract.py)"]
    STT --> WA["windows_apps.py (AppIdentity + Registry App Paths + PATH)"]
    LT --> AP["Single-Use Approval Token"]
    AP --> EXEC["execute_parsed_local_action()"]
    EXEC --> WA
    EXEC --> ERR["classify_error() (core/intelligence/error_handling.py)"]
    OR --> INT["IntentClassifier (core/intelligence/intent.py)"]
    OR --> GL["interpret_goal() (core/intelligence/goals.py)"]
    OR --> CL["IntegratedCognitiveLoop (core/intelligence/cognitive_loop.py)"]
    OR --> ME["MissionEngine / MissionExecutor (core/missions/)"]
    OR --> SR["SkillRegistry (core/intelligence/skills/builtin.py)"]
    OR --> WA
    OR --> SEC["SelfEvaluationCycle (core/intelligence/self_evaluation_cycle.py)"]
    BR["browser.py check_browser_capabilities()"] --> WA
```

---

## 2. Confirmed Systemic Defects & Root Causes

| ID | Severity | Affected Modules | Root Cause | User-Visible Impact | Status |
|---|---|---|---|---|---|
| D1 | **High** | `core/automation/windows_apps.py` | No product-identity/category metadata; Registry key `powerpnt` failed to match `"power point"`, `"PowerPoint"`, `"Microsoft PowerPoint"`, `"PPT"`, or `"presentation application"`. | `"Open power point."` returned `app_not_found`. | **Repaired (Phase 10.3)** |
| D2 | **High** | `core/automation/windows_apps.py` | Loose substring match `len(low) >= 4 and low in stem` could resolve helper executables (e.g. `"acro"` → `AcrobatInfo.exe`) instead of main apps. | Potential wrong binary launch. | **Repaired (Phase 10.3)** |
| D3 | **High** | `core/intelligence/intent.py` | `_match_direct_action()` target regex omitted modern apps, browsers, Office suite, bare domains, and categories. | All 10 tested app/browser commands returned `requires_clarification=True`. | **Repaired (Phase 10.3)** |
| D4 | **High** | `core/testing/safe_task_tools.py` | Step 1 (`browser`/`navigate to`/`open url`) dropped explicit `in <browser>` targets for raw URLs. | `"Open browser and navigate to https://example.com in Firefox"` silently used default browser. | **Repaired (Phase 10.3)** |
| D5 | **Medium** | `core/intelligence/orchestrator.py` | `execute_windows_action()` did not accept or forward `browser=` or `launcher=` to `open_url_in_default_browser()`. | Orchestrator callers lost explicit browser selection. | **Repaired (Phase 10.3)** |
| D6 | **Medium** | `core/automation/windows_apps.py` | `parse_open_intent_steps()` dropped implicit-verb targets and bare domains (`wikipedia.org`). | `"Open PowerPoint and Excel"` silently dropped `Excel`. | **Repaired (Phase 10.3)** |
| D7 | **Medium** | `core/automation/browser.py` | `check_browser_capabilities()` only checked hardcoded Chrome/Edge paths and ignored Registry discovery. | Firefox and Brave were invisible to capability probes. | **Repaired (Phase 10.3)** |
| D8 | **Medium** | System-wide | Ad-hoc status strings (`app_not_found`, `tool_unavailable`, `execution_unavailable`, `navigation_failed`, etc.) had no unified error taxonomy or `retry_safe` flag. | Inconsistent failure diagnosis across modules. | **Repaired (Phase 10.3)** |

---

## 3. Remaining Structural Gaps (Documented Honestly)

- **Legacy `core/system_control.py` (`APPS`, 7 apps) and `AppOpenSkill`:** Built-in `AppOpenSkill.validate_input()` still restricts to legacy `APPS`/`WEBSITES`; migrating it to `windows_apps.resolve_windows_application()` while preserving mission approval rules is a recommended Phase 10.4 task.
- **Start Menu `.lnk` / UWP AppX display names:** Discovery currently scans read-only Registry `App Paths` (`HKCU`/`HKLM` + `WOW6432Node`), known install paths, and `PATH`. Microsoft Store/UWP apps without `App Paths` entries are not yet indexed.
- **Playwright interactive browser control:** Not installed (`playwright_installed: false`).
- **Voice STT/TTS in headless test environment:** `faster_whisper` / `numpy` skipped in deterministic suite.
- **OpenAI cloud provider:** Blocked by insufficient API quota (local Ollama `llama3.2:3b` and `moondream:latest` are used).
