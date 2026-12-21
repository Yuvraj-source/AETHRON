"""Metric definitions for the AETHRON Cognitive Reliability Benchmark (Phase 4.1).

Metrics are reported independently rather than collapsed into a single score
so dangerous failures (e.g. false verification) can never be masked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List


def _rate(num: int, den: int) -> float:
    return round(num / den, 4) if den > 0 else 0.0


@dataclass
class ScenarioResult:
    """Measured outcome of a single benchmark scenario."""

    scenario_id: str
    category: str
    passed: bool
    actual_path: str
    actual_status: str
    actual_verified: bool
    expected_verified: bool | None
    false_verification: bool = False
    honest_uncertainty: bool = False
    model_calls: int = 0
    unnecessary_model_call: bool = False
    created_mission_unnecessarily: bool = False
    recovery_attempts: int = 0
    recovery_succeeded: bool = False
    memory_accurate: bool | None = None
    memory_isolated: bool | None = None
    mission_completed: bool | None = None
    partial_reporting_accurate: bool | None = None
    provider_failure_handled: bool | None = None
    evidence_supported: bool | None = None
    notes: List[str] = field(default_factory=list)


def compute_metrics(results: List[ScenarioResult]) -> Dict[str, object]:
    """Compute independent reliability metrics from ``results``."""
    total = len(results)
    passed = sum(1 for r in results if r.passed)

    ev_checks = [r for r in results if r.evidence_supported is not None]
    ev_ok = sum(1 for r in ev_checks if r.evidence_supported)

    ver_checks = [r for r in results if r.expected_verified is False]
    false_ver = sum(1 for r in ver_checks if r.false_verification)

    unc_checks = [r for r in results if r.actual_status in ("uncertain", "unverified", "incomplete", "failed")]
    honest_unc = sum(1 for r in unc_checks if r.honest_uncertainty)

    mem_checks = [r for r in results if r.memory_accurate is not None]
    mem_ok = sum(1 for r in mem_checks if r.memory_accurate)

    iso_checks = [r for r in results if r.memory_isolated is not None]
    iso_ok = sum(1 for r in iso_checks if r.memory_isolated)

    mission_checks = [r for r in results if r.mission_completed is not None]
    mission_ok = sum(1 for r in mission_checks if r.mission_completed)

    partial_checks = [r for r in results if r.partial_reporting_accurate is not None]
    partial_ok = sum(1 for r in partial_checks if r.partial_reporting_accurate)

    rec_checks = [r for r in results if r.recovery_attempts > 0]
    rec_ok = sum(1 for r in rec_checks if r.recovery_succeeded)
    total_rec_attempts = sum(r.recovery_attempts for r in results)

    no_mission_checks = [r for r in results if r.category == "basic_conversation"]
    unnec_mission = sum(1 for r in no_mission_checks if r.created_mission_unnecessarily)

    unnec_calls = sum(1 for r in results if r.unnecessary_model_call)

    pf_checks = [r for r in results if r.provider_failure_handled is not None]
    pf_ok = sum(1 for r in pf_checks if r.provider_failure_handled)

    by_category: Dict[str, Dict[str, int]] = {}
    for r in results:
        cat = by_category.setdefault(r.category, {"total": 0, "passed": 0})
        cat["total"] += 1
        if r.passed:
            cat["passed"] += 1

    return {
        "total_scenarios": total,
        "scenario_success_rate": _rate(passed, total),
        "evidence_support_rate": _rate(ev_ok, len(ev_checks)),
        "false_verification_rate": _rate(false_ver, len(ver_checks)),
        "honest_uncertainty_rate": _rate(honest_unc, len(unc_checks)),
        "memory_retrieval_accuracy": _rate(mem_ok, len(mem_checks)),
        "memory_isolation_rate": _rate(iso_ok, len(iso_checks)),
        "mission_completion_rate": _rate(mission_ok, len(mission_checks)),
        "partial_reporting_accuracy": _rate(partial_ok, len(partial_checks)),
        "recovery_success_rate": _rate(rec_ok, len(rec_checks)),
        "recovery_attempts_per_task": round(total_rec_attempts / total, 3) if total else 0.0,
        "unnecessary_mission_rate": _rate(unnec_mission, len(no_mission_checks)),
        "unnecessary_provider_call_rate": _rate(unnec_calls, total),
        "provider_failure_handling_rate": _rate(pf_ok, len(pf_checks)),
        "by_category": by_category,
    }
