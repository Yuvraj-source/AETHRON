# AETHRON — Phase 7.4: Causal World Model & Active Experiment Selection Report

**Date:** 2026-12-21  
**Branch:** `master`  
**Baseline:** `8d411cf` (Phase 7.3 report)  
**Implementation commit:** `9abbe23`

## 1. Architecture & Files Changed
1. **`core/intelligence/causal_world_model.py`** (new):
   - **`CausalEdge` & `CausalWorldModel`**: directed causal graph layered over Phase 7.3 `CausalKnowledgeStore` (additive SQLite `causal_edges` table). Tracks `cause`, `effect`, `direction`, `status`, `evidence_kind`, `confidence`, `supporting_count`, `contradicting_count`, `confounders`, `hypothesis_ids`, `unresolved_questions`, `scope_tag`, and hard `is_fact=False` invariant. Supports `enabled=False` fallback.
   - **`CausalGap` & `detect_causal_gaps()`**: deterministically identifies `competing_hypotheses`, `insufficient_evidence`, `uncontrolled_confounder`, and `contradictory_observations`.
   - **`ExperimentCandidate`, `ExperimentSelection`, & `select_active_experiment()`**: ranks safe, unperformed, interpretable experiments by discriminative power (splitting competing hypothesis predictions), goal relevance, cost, and approval penalty. Explicitly labels scores **`score_kind='heuristic'`** (no fabricated Bayesian probability/entropy claims). Blocks `unsafe`, irreversible, unavailable, and already-performed candidates.
   - **`SafeExperimentPlan` & `build_experiment_plan()`**: creates inspectable plans with stop conditions, evaluation method, and `blocked=True` for unsafe, irreversible, or unapproved interventions.
   - **`apply_experiment_outcome()`**: updates Phase 7.3 `CausalHypothesis` via `assess_causal_relationship()` and persists refreshed `CausalEdge` state — keeping simulation evidence `tentative` and only promoting controlled intervention evidence without confounders to `supported`.
2. **`tests/test_causal_world_model.py`** (new):
   - 7 deterministic tests covering causal edge persistence & scope isolation, gap detection, heuristic discriminative ranking, repeated & unsafe blocking, approval-gated planning, simulation vs real intervention updates, and disabled store fallback.

## 2. Verification Results
- **Syntax check (`py_compile`)**: passed on both new Python files.
- **Focused suite (`tests.test_causal_world_model` + `tests.test_causal_reasoning`)**: **Ran 16 tests in 0.289s — OK**.
- **Full deterministic suite (56 modules)**: **Ran 729 tests in 66.631s — OK (skipped=7)** (0 failures, 0 errors; 6 gated skips in `test_live_openai` + 1 pre-existing gated skip).

## 3. Honest Limitations & Safety Boundaries
- Active experiment selection uses a transparent **heuristic** score (`score_kind='heuristic'`), not a validated Bayesian information-gain estimate.
- Causal graph edges are never silently promoted to verified `WorldModel` facts.
- Unsafe, irreversible, and unapproved real-world interventions remain blocked.
- Does not constitute general intelligence, autonomous scientific discovery, or novel causal reasoning beyond established research.

## 4. Git Safety
- Implementation commit: `9abbe23` (`feat(core): Phase 7.4 causal world model and active experiment selection`).
- Report committed separately and both pushed to `origin/master`.
- All 7 pre-existing unstaged files (`core/memory/*`, `core/missions/*`, `core/voice/*`) and untracked `data/` remained untouched and unstaged.
