"""Formatting helpers for Cognitive Reliability Benchmark reports."""

from __future__ import annotations

from typing import Dict, List

from tests.cognitive_benchmarks.benchmark_metrics import ScenarioResult


def format_benchmark_summary(results: List[ScenarioResult], metrics: Dict[str, object]) -> str:
    lines = [
        "=== AETHRON Cognitive Reliability Benchmark ===",
        f"Total scenarios: {metrics['total_scenarios']} | Success rate: {metrics['scenario_success_rate']:.2%}",
        f"False verification rate: {metrics['false_verification_rate']:.2%}",
        f"Honest uncertainty rate: {metrics['honest_uncertainty_rate']:.2%}",
        f"Memory isolation rate: {metrics['memory_isolation_rate']:.2%}",
        f"Unnecessary mission rate: {metrics['unnecessary_mission_rate']:.2%}",
        f"Unnecessary provider call rate: {metrics['unnecessary_provider_call_rate']:.2%}",
        f"Recovery success rate: {metrics['recovery_success_rate']:.2%} (avg attempts/task: {metrics['recovery_attempts_per_task']})",
        f"Provider failure handling rate: {metrics['provider_failure_handling_rate']:.2%}",
    ]
    failed = [r for r in results if not r.passed]
    if failed:
        lines.append("\nFailed scenarios:")
        for r in failed:
            lines.append(f"- {r.scenario_id} [{r.category}]: status={r.actual_status}, path={r.actual_path}, notes={r.notes}")
    return "\n".join(lines)
