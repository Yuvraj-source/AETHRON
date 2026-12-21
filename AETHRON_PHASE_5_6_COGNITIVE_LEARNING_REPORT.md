# AETHRON — Phase 5.6: Cognitive Evaluation & Experience-Based Learning Report

**Date:** 2026-12-21  
**Branch:** `master`  
**Baseline:** `dda7240` (Phase 5.5 Integrated Cognitive Loop report)  
**Implementation commit:** `e323bac`

## 1. Architecture Audit Findings
- **Existing `OutcomeLearner` (`core/intelligence/verification.py`)**: in-memory `deque(maxlen=200)` tracking compact `OutcomeSignal` aggregates (`provider_stats`, `strategy_stats`, `skill_stats`, `min_samples=5`). Retained and reused unchanged for runtime aggregates.
- **Gaps identified**: no SQLite persistence of structured task experiences, no 9-state outcome evaluator, no prediction-vs-outcome comparator, no conservative lesson generator with provenance/conflict tracking, no lexical experience retriever, and no advisory strategy hook in `IntegratedCognitiveLoop`.
- **Design decision**: add a focused, lightweight `core/intelligence/experience.py` module rather than bloating `verification.py` or creating a second orchestrator/memory system.

## 2. Files Changed
1. **`core/intelligence/experience.py`** (new):
   - **`ExperienceRecord`**: structured experience capturing `experience_id`, `goal_type`, `task_summary`, `task_context`, `initial_knowledge_state`, `selected_strategy`, `cognitive_stages`, `tools_used`, `decisions`, `knowledge_gaps`, `recovery_attempts`, `predicted_outcome`, `predicted_simulated`, `actual_outcome`, `verification_status`, `verified`, `failure_reason`, `duration_seconds`, `resource_usage`, `confidence`, `provenance`, `reusable_lesson`, `timestamp`, and `scope_tag`. Secret/credential patterns are redacted before persistence via `_sanitize_text()`.
   - **`evaluate_outcome(cycle_record)`**: classifies outcomes into 9 distinct statuses (`verified_success`, `unverified_success`, `partial_completion`, `failure`, `blocked_missing_info`, `blocked_capability`, `cancelled`, `timeout`, `ambiguous`) and evaluates `goal_achieved`, `verified`, `strategy_useful`, `recovery_helped`, `repeated_waste`, `evidence_changed_decision`, and `unsupported_claims`.
   - **`compare_prediction_outcome(...)`**: distinguishes `no_prediction`, `correct`, `incorrect`, `overconfident`, `missing_condition`, `unexpected_failure`, and `simulation_mismatch`. Never invents retrospective predictions.
   - **`LessonRecord` & `generate_lessons_from_experience(...)`**: 8 lesson categories with explicit provenance (`source_experience_ids`), scope (`narrow` for single experience), basis (`directly_observed` vs `inferred`), exceptions, and conservative confidence scaling (single verified experience `<= 0.45`, unverified `<= 0.35`).
   - **`ExperienceStore`**: additive SQLite store (`experiences`, `lessons` tables) supporting reinforcement, conflict preservation (`status='conflict'` when success and failure lessons conflict on the same `(goal_type, strategy)`), `scope_tag` isolation, `enabled=False` disabling, lexical retrieval (`retrieve_relevant`, explicitly labeled `retrieval_method='lexical_metadata'`), and non-binding strategy advice (`advise_strategy`, `override_allowed=False`).
   - **`evaluate_learning_benchmark(...)`**: compares baseline vs experience-informed strategy selection on held-out scenarios and refuses to claim improvement when `cases < min_cases`.
2. **`core/intelligence/cognitive_loop.py`** (+44/-1 lines):
   - Added optional `experience_store` parameter and `experience_advice` field on `CognitiveCycleRecord`.
   - Consults `experience_store.advise_strategy(...)` before strategy selection (advisory only; never overrides `SafetyPolicy`, explicit `strategy_selector`, unresolved contradictions, or active gaps).
   - Tracks `goal_spec.goal_type` and persists completed cycles to `experience_store.record_from_cycle(rec, goal_type=...)` when enabled.
3. **`core/intelligence/orchestrator.py`** (+3/-1 lines):
   - Threaded optional `experience_store` through `AethronOrchestrator.run_cognitive_loop(...)`.
4. **`tests/test_experience_learning.py`** (new):
   - 20 deterministic unit & integration tests on isolated temporary SQLite databases.

## 3. Verification Results
- **Syntax check (`py_compile`)**: passed on all 4 new/modified Python files.
- **Focused suite (`tests.test_experience_learning` + `tests.test_integrated_cognitive_loop`)**: **Ran 40 tests in 2.754s — OK**.
- **Full deterministic suite (43 modules)**: **Ran 604 tests in 116.385s — OK (skipped=7)** (0 failures, 0 errors; 6 gated skips in `test_live_openai` + 1 pre-existing gated skip).

## 4. Controlled Validation Experiments (Scenarios A–E)
Executed on an isolated temporary SQLite DB (with `OllamaProvider(model='llama3.2:3b')` instantiated; note that experience retrieval/lesson logic itself is deterministic and did not require live LLM token generation):
- **Scenario A (Previous success):** `selected_strategy='verified_checklist'`, `recommended='verified_checklist'`, `outcome='completed_unverified'` (executor returned `verified=False`, honestly preserved).
- **Scenario B (Previous failure):** `avoid=['bad_guess']`, `recommended='verified_checklist'`.
- **Scenario C (Irrelevant experience):** `recommended=None`, `hits=0`.
- **Scenario D (Unverified result):** lesson category `verification_failure`, `confidence=0.32`.
- **Scenario E (Novel task):** `recommended='verified_checklist'`, `hits=3`, `confidence=0.42` (single-experience conservative cap preserved).

## 5. Known Limitations & Honest Notes
- Experience retrieval uses **lexical token overlap + metadata boosts** (`lexical_metadata`), not semantic embeddings.
- The held-out benchmark confirms mechanical strategy-selection improvement on synthetic held-out cases only; it does **not** establish general intelligence improvement.
- Live LLM generation was not required or claimed as tested inside the deterministic experience-learning scenarios.
- No self-modifying code, weight updates, policy rewrites, or unrestricted autonomous learning exist.

## 6. Git Safety
- Implementation commit: `e323bac` (`feat(core): Phase 5.6 cognitive evaluation and experience learning`).
- Report committed separately and both pushed to `origin/master`.
- All 7 pre-existing unstaged files (`core/memory/*`, `core/missions/*`, `core/voice/*`) and untracked `data/` remained untouched and unstaged.
- Phase 5.7 has not been started.
