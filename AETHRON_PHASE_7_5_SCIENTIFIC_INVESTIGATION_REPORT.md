# AETHRON — Phase 7.5: Autonomous Scientific Investigation Loop Report

**Date:** 2026-12-21  
**Branch:** `master`  
**Baseline:** `0794f2d` (Phase 7.4 report)  
**Implementation commit:** `8a74e91`

## 1. Architecture & Files Changed
1. **`core/intelligence/scientific_investigation.py`** (new):
   - **`InvestigationState` state machine**: `created`, `question_assessed`, `hypotheses_generated`, `evidence_gaps_identified`, `investigation_selected`, `plan_created`, `awaiting_approval`, `evidence_gathering`, `evaluating`, `knowledge_updated`, `continuing`, `resolved`, `simulation_only`, `inconclusive`, `blocked`, `failed`, `cancelled`.
   - **Contracts**: `InvestigationLimits` (`max_steps=4`, `max_hypotheses=6`, `max_experiments=4`, `timeout_seconds=60.0`), `InvestigationGoal`, `InvestigationStep`, and `InvestigationResult` (with ordered transition `trace`, `completed_candidate_ids`, `simulated_only`, `limitations`, and `next_recommended_action`).
   - **`ScientificInvestigationLoop`**:
     - Connects Phase 7.3 `generate_alternative_hypotheses` and Phase 7.4 `detect_causal_gaps`, `select_active_experiment`, `build_experiment_plan`, and `apply_experiment_outcome`.
     - Only marks `resolved` when a hypothesis reaches `CausalStatus.SUPPORTED` via real non-confounded `INTERVENTION` evidence.
     - Explicitly labels simulation-only runs `simulation_only` (`resolved=False`).
     - Supports cooperative `cancel()`, `timeout_seconds`, step caps, and resumability via `completed_candidate_ids` (skipping already-completed experiments).
     - Blocks unsafe interventions and pauses at `awaiting_approval` when approval is missing.
2. **`core/intelligence/orchestrator.py`** (+26 lines):
   - Added `AethronOrchestrator.run_scientific_investigation(...)`.
3. **`desktop/intelligence_panel.py`** (+8 lines):
   - Added `get_investigation_summary()` on `IntelligenceViewController`.
4. **`tests/test_scientific_investigation.py`** (new):
   - 10 deterministic demonstration tests covering discriminative resolution, ambiguous evidence, contradiction flipping, blocked unsafe tests, simulation-only labeling, step limit termination, cancellation & resumption, approval gate, confounder blocking, and orchestrator/UI integration.

## 2. Verification Results
- **Syntax check (`py_compile`)**: passed on all 4 new/modified Python files.
- **Focused suite (`tests.test_scientific_investigation` + `tests.test_causal_world_model` + `tests.test_causal_reasoning`)**: **Ran 26 tests in 0.507s — OK**.
- **Full deterministic suite (57 modules)**: **Ran 739 tests in 67.199s — OK (skipped=7)** (0 failures, 0 errors; 6 gated skips in `test_live_openai` + 1 pre-existing gated skip).

## 3. Honest Limitations & Safety Boundaries
- Deterministic fixtures verify the investigation lifecycle, state machine, safety gates, and knowledge updates — **not** autonomous scientific discovery or general intelligence.
- Unsafe, irreversible, and unapproved real-world interventions remain blocked.
- Simulation-only evidence never marks an investigation `resolved`.

## 4. Git Safety & Recommended Phase 7.6
- Implementation commit: `8a74e91` (`feat(core): Phase 7.5 autonomous scientific investigation loop`).
- Report committed separately and both pushed to `origin/master`.
- All 7 pre-existing unstaged files (`core/memory/*`, `core/missions/*`, `core/voice/*`) and untracked `data/` remained untouched and unstaged.
- **Recommended Phase 7.6:** Unify the runtime around `.venv` so local OCR/voice dependencies are consistently available, run supervised live local-model/filesystem investigation benchmarks, and surface active investigation traces directly inside the Tkinter `IntelligencePanel`.
