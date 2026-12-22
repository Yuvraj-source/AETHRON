# AETHRON Phase 10.3 — Regression Test Report

**Date:** 2026-12-22  
**Branch:** `master`

---

## 1. Test Results

| Suite | Result | Duration | Notes |
|---|---|---|---|
| **Focused Phase 10.3 + 10.2 + 9.3.2 + 9.3** (`test_phase_10_3_universal_reliability`, `test_phase_10_2_system_reliability`, `test_phase_9_3_2_pipeline_reliability`, `test_windows_execution`) | **25/25 passed** | `1.712s` | Covers identity normalization, ambiguity, helper exclusion, blocked shells, intent, verb inheritance, bare domains, `browser=` forwarding, Registry browser discovery, canonical error classification, and single-use approval gate. |
| **Full deterministic test suite** (`unittest discover -s tests -p "test_*.py"`) | **915 passed, 23 skipped, 0 failed** | `110.219s` | Exit code `0`. Pre-existing skips unchanged (`faster_whisper`/`numpy`/live-gated tests). |
| **Live Windows Registry `App Paths` probe** | **PASS** | `<1s` | Resolved `powerpnt`, `winword`, `excel`, `onenote`, `firefox`, `chrome`, `msedge`, `brave`, `acrobat`, `vlc`. |
| **Live `check_browser_capabilities()` probe** | **PASS** | `<1s` | Found `brave`, `chrome`, `firefox`, `msedge`; honestly reports `playwright_installed: false`. |

---

## 2. Separation of Deterministic vs. Live Results
- **Deterministic / Mocked:** All 915 unit & integration tests (zero real GUI windows launched during automated runs; subprocess launches mocked).
- **Live Read-Only Probes:** Windows Registry `App Paths` discovery, `resolve_windows_application()` across 21 queries, `check_browser_capabilities()`.
- **Not Automated (requires visible desktop session):** Physical GUI window focus/rendering, webpage DOM load inside Firefox/Chrome, live microphone STT turn-taking.

---

## 3. Manual Desktop Validation Checklist
Run `.venv\Scripts\python.exe desktop/run_desktop.py` and test:
1. `🧪 Test` → `Open power point.` → `Approve & Run` (verify PowerPoint launches via `POWERPNT.EXE`).
2. `🧪 Test` → `Open Wikipedia in Firefox.` → `Approve & Run` (verify Firefox launches with Wikipedia).
3. `🧪 Test` → `Open browser and navigate to https://example.com in Firefox` → `Approve & Run` (verify Firefox is honored, not default browser).
4. `🧪 Test` → `Open PowerPoint and Excel` → `Approve & Run` (verify both launch).
5. `🧪 Test` → `Open Wikipedia in Opera.` → `Approve & Run` (verify honest `app_not_found` listing `brave, chrome, firefox, msedge`).
6. `🧪 Test` → `go to desktop create a folder name it as 2027 and inside that create a word file name it as 2025` → `Approve & Run` (verify `Desktop\2027\2025.docx`).
