"""Phase 8.1 Part C — Experience Accumulation Benchmark.

Compares strategy selection and verification outcomes across:
- ``n=0`` (no prior experience)
- ``n=1`` (single relevant verified experience)
- ``n=3`` (three consistent relevant experiences + performance history)
- ``contradictory`` (mixed verified/failed outcomes on same strategy)
- ``irrelevant`` (unrelated domain experiences)

Uses isolated temporary SQLite databases and held-out tasks with identical
conditions. Never auto-promotes strategies or modifies production stores.
"""

from __future__ import annotations

import gc
import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from core.intelligence.experience import ExperienceRecord, ExperienceStore
from core.intelligence.goals import interpret_goal
from core.intelligence.strategies import CognitiveStrategySelector, StrategyPerformanceTracker


def _seed_experience(
    store: ExperienceStore,
    tracker: StrategyPerformanceTracker,
    *,
    prefix: str,
    task_summary: str,
    strategy: str,
    verified: bool,
    count: int,
) -> None:
    outcome = "completed_verified" if verified else "failed"
    for i in range(count):
        store.record_experience(ExperienceRecord(
            experience_id=f"{prefix}_{i}",
            goal_type="summarize",
            task_summary=task_summary,
            selected_strategy=strategy,
            actual_outcome=outcome,
            verification_status="independently_verified" if verified else "unverified",
            verified=verified,
        ))
        tracker.record(strategy, outcome=outcome, verified=verified)


def run_experience_accumulation_benchmark() -> Dict[str, Any]:
    """Run controlled held-out comparison across 5 experience regimes."""
    held_out_goal = "Summarize quarterly project notes and check key numbers"
    spec = interpret_goal(held_out_goal)

    class _Advice:
        def __init__(self, rec=None, avoid=None):
            self.recommended_strategy = rec
            self.avoid_strategies = avoid or []

    regimes: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        configs = [
            ("n0_none", [], _Advice()),
            ("n1_single_success", [("s1", "Summarize quarterly notes", "verify_before_report", True, 1)], _Advice(rec="verify_before_report")),
            (
                "n3_consistent_success",
                [
                    ("s3", "Summarize quarterly notes", "verify_before_report", True, 3),
                    ("d3", "Summarize quarterly notes", "direct_execute", False, 3),
                ],
                _Advice(rec="verify_before_report", avoid=["direct_execute"]),
            ),
            (
                "contradictory_mixed",
                [
                    ("c_ok", "Summarize quarterly notes", "verify_before_report", True, 2),
                    ("c_bad", "Summarize quarterly notes", "verify_before_report", False, 2),
                ],
                _Advice(),
            ),
            (
                "irrelevant_domain",
                [("irr", "Deploy docker container cluster", "plan_then_execute", True, 3)],
                _Advice(),
            ),
        ]

        for name, seeds, advice in configs:
            store = ExperienceStore(tmp_path / f"{name}.db")
            tracker = StrategyPerformanceTracker(min_samples=3)
            for prefix, summary, strat, verified, cnt in seeds:
                _seed_experience(store, tracker, prefix=prefix, task_summary=summary, strategy=strat, verified=verified, count=cnt)
            sel = CognitiveStrategySelector(performance_tracker=tracker)
            choice = sel.select(spec, experience_advice=advice)
            regimes.append({
                "regime": name,
                "selected_strategy": choice.selected_strategy.strategy_id,
                "confidence": choice.confidence,
                "experience_used": choice.experience_used,
                "rationale": choice.rationale,
                "alternatives": choice.alternatives,
            })

        gc.collect()

    return {
        "benchmark": "phase_8_1_experience_accumulation",
        "execution_mode": "deterministic_fixture",
        "held_out_goal": held_out_goal,
        "regimes": regimes,
    }


if __name__ == "__main__":
    print(json.dumps(run_experience_accumulation_benchmark(), indent=2))
