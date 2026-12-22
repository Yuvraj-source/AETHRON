# AETHRON Phase 9.3.2 — Execution Pipeline Integration & Live Reliability Report

**Date:** 2026-12-22  
**Repository:** `C:\AETHRON` (`https://github.com/Yuvraj-source/AETHRON.git`)  
**Branch / Baseline Commit:** `master` at `395ca6e` (Phase 9.3 complete)  
**Files Changed / Added:**
- [windows_apps.py](file:///C:/AETHRON/core/automation/windows_apps.py)
- [safe_task_tools.py](file:///C:/AETHRON/core/testing/safe_task_tools.py)
- [test_phase_9_3_2_pipeline_reliability.py](file:///C:/AETHRON/tests/test_phase_9_3_2_pipeline_reliability.py)

---

## 1. Proven Root Causes (3 Real Defects)

1. **Descriptive suffix leak (`"open chrome browser"`):**
   - `parse_open_intent_steps()` stripped only `app|application|program`, leaving `"chrome browser"` verbatim and causing `resolve_windows_application("chrome browser")` to fail with `not recognized or installed on PATH`.
2. **Dropped explicit browser choice (`"Open ChatGPT in Chrome."`):**
   - `parse_open_intent_steps()` matched `"chatgpt"` and discarded `"in Chrome"`, silently dropping the user's explicit browser preference.
3. **Website-alias shadowing (`"Launch Google Chrome."`):**
   - Caught during our live A–F probe: `"google"` website alias matched *before* `resolve_windows_application("Google Chrome")`, routing `"Launch Google Chrome."` to `open_browser:https://www.google.com` instead of `launch_app:Google Chrome`.

---

## 2. General Architectural Repairs (No Hardcoded Command Patches)

- **`normalize_app_name()` (`core/automation/windows_apps.py`):** Generically strips leading articles and trailing descriptive noun suffixes (`app`, `application`, `program`, `browser`, `web browser`, `editor`, `viewer`, `client`, `tool`, `utility`, `software`, `window`) in **both** `parse_open_intent_steps()` and `resolve_windows_application()`.
- **App-first resolution order:** In `parse_open_intent_steps()`, when no explicit URL and no `"in <browser>"` clause are present, check `resolve_windows_application(app_clean)` **before** website aliases so `"Launch Google Chrome."` resolves to `launch_app:Google Chrome`.
- **Explicit browser preservation:** `open_url_in_default_browser(..., browser=...)` resolves the requested browser strictly via `resolve_windows_application()`, launches `[exe, url]` (`shell=False`), and returns `app_not_found` if missing (never silently substituting another browser!). Still keeps `verified=False` (`launched_unverified`).

---

## 3. Verified Tasks A–F (Read-Only Pipeline Probe)

All 6 tasks parse and resolve cleanly on this Windows 11 laptop:

| Task | Request | Action Kind | Target | Browser | Found |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **A** | `"Open Chrome browser."` | `launch_app` | `Chrome` | — | `True` |
| **B** | `"Launch Google Chrome."` | `launch_app` | `Google Chrome` | — | `True` |
| **C** | `"Open Calculator."` | `launch_app` | `Calculator` | — | `True` |
| **D** | `"Open ChatGPT in Chrome."` | `open_browser` | `https://chatgpt.com` | `Chrome` | `True` |
| **E** | `"Open Wikipedia in my default browser."` | `open_browser` | `https://www.wikipedia.org` | — | `True` |
| **F** | `"Open Calculator and then open Wikipedia in my browser."` | `launch_app` → `open_browser` | `Calculator` → `https://www.wikipedia.org` | — | `True / True` |

- **Live GUI launch note:** GUI windows were not spawned automatically from the sandboxed terminal; run A–F live via **`🧪 Test` → `Approve & Run`** in your normal Windows Desktop session.

---

## 4. Test Results

- **Focused Phase 9.3.2 + 9.3 tests:** **11 / 11 passed** (after fixing `"Launch Google Chrome."` alias shadowing).
- **Focused execution suites (9.3.2 + 9.3 + 9.2.1 + 9.2 + 9.1.2 + 9.0):** **29 / 29 passed (`0.295s`)**.
- **Full deterministic test suite (`unittest discover -s tests -p "test_*.py"`):** **`Ran 897 tests in 71.129s — OK (skipped=23)`** (+5 new Phase 9.3.2 tests; 0 failures, 0 errors).
