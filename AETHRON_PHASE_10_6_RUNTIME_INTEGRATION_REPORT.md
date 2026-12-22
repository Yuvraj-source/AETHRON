# AETHRON Phase 10.6 — Runtime Integration Report

**Date:** 2026-12-22  
**Branch / Baseline Commit:** `master` at `a9b57ab` (Phase 10.4)

---

## 1. Shared `CognitiveRuntime` Wiring (`core/intelligence/orchestrator.py`)
Added explicit, configurable `runtime_db_dir: Optional[str | Path] = None` plus lazy shared getters on `AethronOrchestrator`:
- `get_world_model()` → shared `WorldModel`
- `get_experience_store()` → shared `ExperienceStore` (wired to `self.outcome_learner`)
- `get_prediction_error_store()` → shared `PredictionErrorStore`
- `get_strategy_selector()` → shared `CognitiveStrategySelector` (`StrategyRegistry` + `StrategyPerformanceTracker`)
- `get_self_evaluation_cycle()` → shared human-gated `SelfEvaluationCycle`
- `get_cognitive_runtime()` → returns all 5 shared instances

`run_cognitive_loop()` now auto-wires these shared instances by default (`use_runtime_stores=True`) with graceful warning-logged fallback when optional SQLite stores cannot initialize. Tests pass `runtime_db_dir=tmp` so personal `data/` databases are **never** mutated.

## 2. Stubbed Live Testing Modes Repaired (`core/testing/live_testing.py`)
- **`MODE_COGNITIVE_LOOP`:** Reuses orchestrator's shared `world_model`, `experience_store`, `prediction_error_store`, and `strategy_selector_engine` while preserving honest `execution_unavailable` when no executor is attached.
- **`MODE_ADAPTIVE_INVESTIGATION`:** Replaced `available_tools=set()` and no-op lambda with real `ResearchEngine` probe returning typed `EvidenceItem` (`EvidenceType.OBSERVATION`, `verified=False`).
- **`MODE_RESEARCH_INVESTIGATION`:** Replaced stub lambda with real `ResearchEngine.research()` observational probe, fixed two pre-existing latent bugs caught by integration testing (`InvestigationResult.termination_reason` instead of nonexistent `.summary`, and valid `CausalEvidenceKind="observational"` instead of `"unverified"`).

## 3. Legacy Skills Migrated (`core/intelligence/skills/builtin.py`)
- `AppOpenSkill` and `WebsiteOpenSkill` now validate and route via unified `windows_apps.py` (`resolve_windows_application`, `resolve_website_alias`, `launch_windows_app`, `open_url_in_default_browser`), supporting optional `browser=` while keeping legacy `APPS`/`WEBSITES` compatibility and `permission_category="destructive"`.
