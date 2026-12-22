# AETHRON Phase 10.4 — Test Coverage Gaps Analysis

**Date:** 2026-12-22  
**Branch:** `master` at `6fd47d6`

---

## 1. Quantitative Snapshot of Current Suite

- **Test files:** `85` (`tests/test_*.py`)
- **`def test_*` methods:** `914` (`915` passed, `23` skipped in latest run)
- **`core/` lines vs. `tests/` lines:** `36,942` : `17,803`
- **Files using `unittest.mock` / `patch`:** `37 / 85` (**43.5%**)
- **Files using parameterized `subTest()`:** `1 / 85` (**1.2%** — `test_phase_10_3_universal_reliability.py`)
- **Files with `@skipIf` / `@skipUnless` live gates:** `4`

---

## 2. Why Passing Tests Still Miss Real-World Failures

1. **Isolated Unit Tests Hide Unwired Defaults:** Modules like `experience.py`, `diagnostic_reasoning.py`, `self_evaluation_cycle.py`, `improvement_adoption.py`, `mechanism_discovery.py`, `image_quality.py`, `temporal_perception.py`, and `visual_evaluation.py` pass their own unit tests even though they have **0 importers in `core/` or `desktop/`**.
2. **Mock-Heavy Orchestration Tests:** Because `43.5%` of test files mock collaborators, wiring mismatches (like `execute_windows_action()` dropping `browser=` or `LiveTestingSessionManager` passing `available_tools=set()`) stayed invisible until manual desktop use.
3. **Minimal Parameterization (`1.2%` `subTest()`):** Commands were tested as single canonical strings (e.g. `"Open Chrome"`) instead of variation matrices (spacing, vendor prefixes, abbreviations, punctuation, bare domains, category phrases).
4. **Stub/No-Op Modes Not Asserted Against Real Capability:** No regression test verified that `MODE_ADAPTIVE_INVESTIGATION` or `MODE_RESEARCH_INVESTIGATION` in `live_testing.py` actually attaches a non-empty tool/evidence executor.
5. **Silent `except: pass` Masking:** Unit tests rarely inject `OSError`, `sqlite3.OperationalError`, or malformed provider payloads into the 41 silent swallow blocks to verify failures surface honestly in traces.

---

## 3. Recommended Test Additions for Phase 10.5+

- **Integration Wiring Tests:** Assert `AethronOrchestrator` and `LiveTestingSessionManager` attach real default stores/executors (using isolated temp SQLite DBs — never `data/`).
- **Parameterized NL Command Matrix:** 50–100 variations across app launch, browser navigation, filesystem CRUD, bare domains, ambiguity, missing targets, and blocked shells.
- **Fault-Injection Tests:** Inject `TimeoutError`, `PermissionError`, corrupt JSON/SQLite, empty research results, and partial multi-step failures; assert canonical `ErrorDiagnosis` and zero false `verified=True`.
- **Contract Parity Tests:** Verify `ExecutionContract` preserves user targets across `intent` → `parse` → `approval` → `execute` → `postcondition` for every task category.
- **Real-Environment Read-Only Smoke Tests:** Non-destructive Registry, `PATH`, `check_browser_capabilities()`, and temp-dir DOCX round-trip probes.
- **Headless Tkinter Lifecycle Tests:** Verify panel construction, async worker cancellation, and clean shutdown without leaking threads or touching `data/`.
