# AETHRON — Phase 7.8: Autonomous Investigation Strategy & Evidence Discovery Report

**Date:** 2026-12-21  
**Branch:** `master`  
**Baseline:** `e1b7d6b` (Phase 7.7 report)  
**Implementation commit:** `25f4382`

## 1. Architecture & Files Changed
1. **`core/intelligence/investigation_strategy.py`** (new):
   - **Termination states**: `resolved_verified`, `supported_unverified`, `contradicted`, `unresolved_missing_evidence`, `ambiguous`, `blocked_tool`, `blocked_safety`, `timeout`, `cancelled`, `budget_exhausted` (never reports `budget_exhausted` as resolved).
   - **Contracts**: `InvestigationStrategy` (tool-gated via `is_available()`, rejects `unsafe`), `default_investigation_strategies()` (7 built-in methods: `filesystem_verification`, `direct_inspection`, `hypothesis_discrimination`, `contradiction_search`, `cross_source_comparison`, `research_retrieval`, `missing_info_clarification`).
   - **Evidence Gap Discovery (`EvidenceGap`, `discover_evidence_gaps()`)**: detects `competing_undistinguished`, `unexplained_contradiction`, `unreliable_source_only`, and `unverified_leading_assumption`. Returns empty when hypotheses are cleanly verified (never fabricates filler gaps).
   - **Active Falsification (`FalsificationPlan`, `build_falsification_plan()`)**: detects confirmation-bias risk when all non-duplicate evidence supports the leading hypothesis with no contradiction check, recommending `contradiction_search`.
   - **Strategy Selection & Adaptive Switching (`InvestigationBudget`, `StrategyChoice`, `select_investigation_strategy()`, `switch_investigation_strategy()`)**: transparent heuristic scoring (`score_kind='heuristic'`), tool gating, duplicate-action exclusion, budget limits (`max_selections`, `max_switches`), and optional `StrategyPerformanceTracker` guidance.
   - **Trace Formatting (`format_strategy_trace()`)**: compact, secret-safe summary.
2. **`tests/test_investigation_strategy.py`** (new):
   - 8 deterministic tests covering contract validation & tool gating, no fabricated gaps, competing/contradiction gaps, heuristic selection & rationale, active falsification confirmation-bias detection, adaptive switching & duplicate prevention, budget exhaustion honesty, and `StrategyPerformanceTracker` guidance.

## 2. Verification Results
- **Syntax check (`py_compile`)**: passed on both new Python files.
- **Focused suite (`tests.test_investigation_strategy` + `tests.test_evidence_investigation` + `tests.test_live_investigation_validation` + `tests.test_scientific_investigation`)**: **Ran 28 tests in 0.249s — OK**.
- **Full deterministic suite (60 modules)**: **Ran 757 tests in 67.973s — OK (skipped=7)** (0 failures, 0 errors; 6 gated skips in `test_live_openai` + 1 pre-existing gated skip).

## 3. Honest Limitations & Git Safety
- Strategy scoring is explicitly **heuristic** (`score_kind='heuristic'`), not mathematically optimal information gain.
- No automatic source-code modification or unbounded recursive strategy generation exists.
- Implementation commit: `25f4382` (`feat(core): Phase 7.8 autonomous investigation strategy and evidence discovery`).
- Report committed separately and both pushed to `origin/master`.
- All 7 pre-existing unstaged files (`core/memory/*`, `core/missions/*`, `core/voice/*`) and untracked `data/` remained untouched and unstaged.
