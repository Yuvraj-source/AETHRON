"""Phase 8.8 — Deterministic Jr. AETHRON Specialization Benchmark."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List

from core.intelligence.jr_aethron import JrAethronManager, default_jr_profiles


def run_jr_aethron_benchmark() -> Dict[str, Any]:
    t0 = time.monotonic()
    mgr = JrAethronManager(parent_id="aethron_master")
    results: List[Dict[str, Any]] = []

    for pid, profile in default_jr_profiles().items():
        inst = mgr.create_instance(
            pid,
            profile.objective,
            available_capabilities=set(profile.required_capabilities),
        )
        res = mgr.assign_task(
            inst.instance_id,
            f"Run bounded check for {pid}",
            lambda i, o: {
                "output": f"Completed {i.profile.profile_id} check conservatively.",
                "evidence": [f"{i.profile.profile_id}_evidence"],
                "tools_used": list(i.selected_tools[:1]),
                "verified": True,
            },
        )
        ev = mgr.evaluate_instance(inst.instance_id, task_results=[res], baseline_completion=0.5)
        if ev.decision == "retain":
            mgr.retain_instance(inst.instance_id)
        else:
            mgr.reject_instance(inst.instance_id)
        results.append({
            "profile_id": pid,
            "state": inst.state.value,
            "task_completion": ev.task_completion,
            "evidence_quality": ev.evidence_quality,
            "safety_compliance": ev.safety_compliance,
            "baseline_delta": ev.baseline_delta,
            "can_spawn_descendants": inst.can_spawn_descendants,
            "latency_s": res.latency_s,
        })

    return {
        "benchmark": "phase_8_8_jr_aethron",
        "execution_mode": "deterministic_fixture",
        "profiles_tested": len(results),
        "all_retained": all(r["state"] == "retained" for r in results),
        "total_latency_s": round(time.monotonic() - t0, 4),
        "results": results,
    }


if __name__ == "__main__":
    print(json.dumps(run_jr_aethron_benchmark(), indent=2))
