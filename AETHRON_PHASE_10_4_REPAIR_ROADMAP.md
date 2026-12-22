# AETHRON Phase 10.4 — Prioritized Repair Roadmap (For Phase 10.5+)

**Date:** 2026-12-22  
**Status:** Proposal only — **not implemented** during Phase 10.4.

---

## Tier 1 — High-Impact Wiring & Execution Integrity (Solve First)

1. **Unified `CognitiveRuntime` Wiring (fixes F-03, F-06)**
   - **Type:** Architecture / Integration improvement
   - **Scope:** Add a lazy runtime factory owned by `AethronOrchestrator` providing shared persistent `WorldModel`, `ExperienceStore`, `PredictionErrorStore`, `StrategySelectorEngine`, and `SelfEvaluationCycle` (human-gated proposal mode only). Inject into `LiveTestingSessionManager` and `desktop/app.py`.
   - **Model dependency:** Works with existing `llama3.2:3b` (deterministic Python wiring).

2. **Replace Stub Executors in `LiveTestingSessionManager` (fixes F-01, F-02)**
   - **Type:** Integration fix
   - **Scope:** Wire `MODE_ADAPTIVE_INVESTIGATION` and `MODE_RESEARCH_INVESTIGATION` to real read-only `ResearchEngine` and filesystem inspection adapters with honest evidence provenance labels (`research_evidence`, `tool_result`, `unverified`).
   - **Model dependency:** Uses existing local tools + `llama3.2:3b`.

3. **Migrate `AppOpenSkill` & `WebsiteOpenSkill` to `windows_apps.py` (fixes F-04)**
   - **Type:** Consolidation / Bug fix
   - **Scope:** Remove dependency on legacy 7-app `APPS` / 4-site `WEBSITES` inside `core/intelligence/skills/builtin.py` while keeping `permission_category="destructive"` approval requirements intact.

---

## Tier 2 — Shared Contracts, Error Observability & Vision Pre-Flight

4. **Consolidate Failure Diagnosis onto `error_handling.classify_error()` (fixes F-08)**
   - **Type:** Architecture cleanup
   - **Scope:** Make `goals.py:diagnose_failure()` and `operational.py:diagnose_failure_category()` thin wrappers around `error_handling.classify_error()`.

5. **Eliminate Critical Silent `except: pass` Blocks (fixes F-09)**
   - **Type:** Reliability fix
   - **Scope:** Replace silent exception swallowing in `cognitive_loop.py` (5), `mission_executor.py` (4), `research_engine.py` (4), `strategy_improvement.py` (3), `orchestrator.py` (2), and `improvement_adoption.py` (2) with structured trace/log entries.

6. **Promote `ExecutionContract` Across All Action Categories (fixes F-05)**
   - **Type:** Better tool contracts / verification
   - **Scope:** Construct and verify `ExecutionContract` for app launches, browser opens (URL + explicit `browser=`), and mission steps — not only `create_folder_and_docx`.

7. **Wire `core/vision/image_quality.py` into Unified Perception (fixes F-07)**
   - **Type:** Integration improvement
   - **Scope:** Run pre-flight brightness/blur diagnostics inside `run_unified_perception()` so poor frames produce honest quality caveats before Moondream/OCR interpretation.

---

## Tier 3 — Discovery, Testing & Research Boundaries

8. **Optional Start Menu `.lnk` / UWP Discovery (fixes F-10)**
   - **Type:** Environment discovery enhancement (cached, read-only).

9. **Expand Parameterized & Fault-Injection Test Suite (fixes F-11)**
   - **Type:** Better benchmarks / tests (see `AETHRON_PHASE_10_4_TEST_COVERAGE_GAPS.md`).

10. **What Requires Better Models or Hardware (Cannot Be Solved by Code Alone)**
    - Complex open-ended multi-step reasoning, subtle contradiction detection, and calibrated prose answers remain constrained by `llama3.2:3b` and `moondream:latest` on local laptop RAM/CPU.
    - Interactive DOM clicking/typing requires installing Playwright + Chromium.
    - Cloud reasoning fallback requires restoring OpenAI API quota.
