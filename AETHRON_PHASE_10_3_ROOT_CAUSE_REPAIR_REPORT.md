# AETHRON Phase 10.3 — Root-Cause Repair Report

**Date:** 2026-12-22  
**Branch:** `master` (on top of `fbca55f`)

---

## 1. Generalized Repairs Implemented

### 1.1 Canonical Failure-Handling Framework — `core/intelligence/error_handling.py` (New)
- Introduced `ErrorDiagnosis` and `classify_error(status, error_text, exc)` mapping ad-hoc statuses and exceptions into the 17 canonical Phase 10.3 failure categories (`goal_interpretation_failure`, `missing_information`, `capability_unavailable`, `app_not_installed`, `tool_resolution_failure`, `permission_denied`, `approval_required`, `invalid_arguments`, `execution_failure`, `timeout`, `provider_unavailable`, `network_failure`, `verification_failure`, `partial_completion`, `recovery_exhausted`, `internal_defect`, `unknown_failure`).
- Enforces `retry_safe=False` for permission, approval, missing-app, invalid-argument, overwrite-blocked, verification-failure, and internal-defect failures.

### 1.2 Product-Identity & Multi-Source App Resolution — `core/automation/windows_apps.py`
- Added `AppIdentity` metadata table with `canonical_name`, `exe_stems`, `aliases`, `categories`, `vendor_tokens`, `process_names`, `known_paths`, and `is_browser`.
- Added `_compact_key()` normalization (removes spaces/punctuation/hyphens/underscores) and vendor-prefix stripping so `"power point"`, `"PowerPoint"`, `"Microsoft PowerPoint"`, and `"PPT"` all resolve deterministically to `POWERPNT.EXE` when present in Registry `App Paths`.
- Added `category_identity` resolution (`"presentation application"` → `POWERPNT.EXE`, `"spreadsheet"` → `EXCEL.EXE`, `"pdf viewer"` → `Acrobat.exe`) with **ambiguity detection** (`availability_status="ambiguous"` + `candidates` when multiple installed apps match, e.g., `"browser"` with 4 installed browsers).
- Removed loose `low in stem` substring matching that could hit helper executables (`acrobatinfo.exe`).
- Added bare-domain URL support (`wikipedia.org` → `https://wikipedia.org`) and leading-verb inheritance in `parse_open_intent_steps()` (`"Open PowerPoint and Excel"` → 2 steps).

### 1.3 Intent Preservation & Shared Pipeline Wiring
- **`core/testing/safe_task_tools.py`:** Preserves explicit `in <browser>` targets on `browser`/`navigate to`/`open url` commands and attaches canonical `error_diagnosis` to failed Windows execution results.
- **`core/intelligence/orchestrator.py`:** Extended `execute_windows_action()` to accept and forward `browser=` and `launcher=` to `open_url_in_default_browser()`.
- **`core/automation/browser.py`:** Unified `check_browser_capabilities()` onto `discover_registry_app_paths()` and `list_installed_browsers()`.
- **`core/intelligence/intent.py`:** Expanded `_match_direct_action()` target recognition to cover browsers, Office suite, bare domains, URLs, and app categories so valid commands are no longer forced to `requires_clarification=True`.

---

## 2. Before vs. After Evidence (Live Environment Probes)

| Probe | Before Phase 10.3 | After Phase 10.3 |
|---|---|---|
| `resolve_windows_application("power point")` | `found=False, not_installed` | `found=True, product_identity, POWERPNT.EXE` |
| `resolve_windows_application("PPT")` | `found=False, not_installed` | `found=True, product_identity, POWERPNT.EXE` |
| `resolve_windows_application("presentation")` | `found=False, not_installed` | `found=True, category_identity, POWERPNT.EXE` |
| `resolve_windows_application("spreadsheet")` | `found=False, not_installed` | `found=True, category_identity, EXCEL.EXE` |
| `resolve_windows_application("browser")` | `found=False, not_installed` | `found=False, ambiguous` (4 browsers installed) |
| `classify_intent(...)` on 10 app/browser commands | **0/10** `clarify=False` (all forced clarification) | **10/10** `clarify=False` |
| `parse_open_intent_steps("Open PowerPoint and Excel")` | 1 step (`Excel` silently dropped) | 2 steps (`PowerPoint`, `Excel`) |
| `parse_local_task("Open browser and navigate to https://example.com in Firefox")` | `browser` dropped (`kind=open_browser`) | `browser='Firefox'` preserved (`kind=windows_open_steps`) |
| `check_browser_capabilities()` | Chrome + Edge only | Brave, Chrome, Firefox, Edge (all 4) |

---

## 3. Files Modified / Added
- Added: `core/intelligence/error_handling.py`
- Modified: `core/automation/windows_apps.py`
- Modified: `core/automation/browser.py`
- Modified: `core/intelligence/intent.py`
- Modified: `core/intelligence/orchestrator.py`
- Modified: `core/testing/safe_task_tools.py`
- Added: `tests/test_phase_10_3_universal_reliability.py`
