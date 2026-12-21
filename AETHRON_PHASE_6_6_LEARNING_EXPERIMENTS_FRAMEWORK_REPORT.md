# AETHRON — Phase 6.6: Learning Experiments Framework Report

**Date:** 2026-12-21  
**Branch:** `master`  
**Baseline:** `db33bb0` (Phase 6.5 report)  
**Implementation commit:** `36e7a53`

## 1. Architecture & New Files
1. **`core/intelligence/experiments.py`** (new):
   - **`ExperimentStatus` lifecycle**: `proposed → validated → running → evaluated → accepted / rejected / inconclusive / cancelled`.
   - **Validated Contracts**: `ExperimentVariant`, `ExperimentCase`, `ExperimentSpec` (rejects empty metadata, missing/duplicate cases, invalid risk levels, non-positive limits, or identical baseline/candidate), `ExperimentResult`, `ExperimentRun`, and `ExperimentComparison`.
   - **Secret Redaction**: `_SECRET_RE` redacts API keys, bearer tokens, passwords, and secrets before persisting descriptions, objectives, hypotheses, or error strings.
   - **`ExperimentStore`**: optional additive SQLite persistence (`experiments`, `experiment_runs`, `experiment_promotions`), supports `enabled=False` and degrades gracefully on DB errors.
   - **`ExperimentRunner`**:
     - Deep-copies variants and cases per execution so experimental state never mutates the production `StrategyRegistry`.
     - Enforces identical evaluation cases, cooperative `cancel()`, and `timeout_seconds`.
     - Captures exceptions, timeouts, and partial/skipped runs honestly.
     - Labels simulated runs strictly (`simulated=True`).
     - **`evaluate()`**: automatically **rejects** candidates with any `safety_violation` or increased `false_completion_claims`, even if raw completions are higher. Marks runs below `min_cases` or cancelled runs as `inconclusive`. Detects regressions on previously verified baseline cases.
     - **`promote_candidate()`**: **never auto-promotes**. Requires `decision == 'accepted'`, `promotion_eligible == True`, `user_approved == True`, and `safety_approved == True`. Delegates versioning and rollback to the existing `StrategyRegistry`.
2. **`tests/test_experiments.py`** (new):
   - 10 deterministic tests covering spec validation, isolation, identical cases & persistence, cancellation, exception capture, inconclusive sample guard, false verification rejection, safety regression rejection, explicit approval & rollback, and disabled store mode.

## 2. Verification Results
- **Focused suite (`tests.test_experiments` + `tests.test_adaptive_strategies` + `tests.test_experience_learning` + `tests.test_integrated_cognitive_loop`)**: **Ran 64 tests in 3.712s — OK**.
- **Full deterministic suite (48 modules)**: **Ran 662 tests in 82.177s — OK (skipped=7)** (0 failures, 0 errors; 6 gated skips in `test_live_openai` + 1 pre-existing gated skip).

## 3. Safety Boundaries & Honest Limitations
- No core code rewriting, automatic model-weight updates, recursive experiment spawning, or silent promotion exists.
- All Phase 6.6 experiments are deterministic/simulated evaluations (`simulated=True`); live real-world A/B trials require explicit authorization and separate verification.
- Pre-existing external blockers (OpenAI quota, DuckDuckGo anti-bot failures, `.venv` vs system Python split, repeat human-speech voice reliability) remain unchanged.

## 4. Git Safety
- Implementation commit: `36e7a53` (`feat(core): Phase 6.6 learning experiments framework`).
- Report committed separately and both pushed to `origin/master`.
- All 7 pre-existing unstaged files (`core/memory/*`, `core/missions/*`, `core/voice/*`) and untracked `data/` remained untouched and unstaged.
- Phase 6.7 has **not** been started.
