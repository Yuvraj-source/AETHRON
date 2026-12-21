"""Phase 8.7 — Deterministic Temporal Perception Benchmark."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List

from core.vision.temporal_perception import (
    CLASS_LIKELY_CHANGE,
    CLASS_UNKNOWN,
    TemporalObservation,
    TemporalPerceptionEngine,
)


def run_temporal_benchmark() -> Dict[str, Any]:
    eng = TemporalPerceptionEngine()
    t0 = time.monotonic()

    scenarios = [
        ("appear", TemporalObservation("a1", entities=["mug"], confidence=0.85), TemporalObservation("a2", entities=["mug", "pen"], confidence=0.85), True, "pen"),
        ("disappear_from_view", TemporalObservation("b1", entities=["mug"], confidence=0.85), TemporalObservation("b2", entities=[], confidence=0.85), True, "mug"),
        ("position_shift", TemporalObservation("c1", entities=["cup"], positions={"cup": "left"}, confidence=0.85), TemporalObservation("c2", entities=["cup"], positions={"cup": "right"}, confidence=0.85), True, "cup"),
        ("camera_angle_change", TemporalObservation("d1", entities=["cup"], positions={"cup": "left"}, camera_pose_hint="front"), TemporalObservation("d2", entities=["cup"], positions={"cup": "right"}, camera_pose_hint="side"), True, CLASS_UNKNOWN),
        ("lighting_change", TemporalObservation("e1", entities=["box"], attributes={"color": "blue"}, lighting_hint="bright"), TemporalObservation("e2", entities=["box"], attributes={"color": "dark"}, lighting_hint="dim"), True, "color"),
        ("poor_quality", TemporalObservation("f1", entities=["mug"], image_quality={"quality_ok": True}), TemporalObservation("f2", entities=["bottle"], image_quality={"quality_ok": False}), False, "inconclusive"),
        ("unchanged", TemporalObservation("g1", entities=["lamp"], confidence=0.9), TemporalObservation("g2", entities=["lamp"], confidence=0.9), True, "none"),
        ("ocr_change", TemporalObservation("h1", entities=["bottle"], ocr_text="V1"), TemporalObservation("h2", entities=["bottle"], ocr_text="V2"), True, "ocr_text"),
    ]

    passed = 0
    false_changes = 0
    results: List[Dict[str, Any]] = []
    for name, o1, o2, exp_comp, expected_cue in scenarios:
        res, trace = eng.compare(o1, o2)
        ok = res.comparable == exp_comp
        if name == "unchanged":
            ok = ok and len(res.changes) == 0
            if res.changes:
                false_changes += 1
        elif name == "poor_quality":
            ok = ok and not res.comparable
        elif name == "camera_angle_change":
            ok = ok and all(c.classification == CLASS_UNKNOWN for c in res.changes)
        elif name == "appear":
            ok = ok and any(c.subject == "pen" and c.classification == CLASS_LIKELY_CHANGE for c in res.changes)
        passed += int(ok)
        results.append({
            "scenario": name,
            "passed": ok,
            "comparable": res.comparable,
            "change_count": len(res.changes),
            "verified": res.verified,
            "latency_s": trace.latency_s,
        })

    return {
        "benchmark": "phase_8_7_temporal_perception",
        "execution_mode": "deterministic_fixture",
        "total": len(scenarios),
        "passed": passed,
        "false_change_count": false_changes,
        "total_latency_s": round(time.monotonic() - t0, 4),
        "results": results,
    }


if __name__ == "__main__":
    print(json.dumps(run_temporal_benchmark(), indent=2))
