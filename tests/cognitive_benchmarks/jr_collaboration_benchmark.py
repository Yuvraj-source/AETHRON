"""Phase 8.9 — Comparative Parent vs Jr. Collaboration Benchmark."""

from __future__ import annotations

import json
import time
from typing import Any, Dict

from core.intelligence.jr_collaboration import ParentJrCollaborator


def run_jr_collaboration_benchmark() -> Dict[str, Any]:
    t0 = time.monotonic()
    collab = ParentJrCollaborator(max_specialists=3)

    cmp_verified = collab.compare_approaches(
        "Research and verify local config",
        parent_baseline_fn=lambda o: {"status": "completed_unverified", "verified": False},
        specialist_executor_fn=lambda i, o: {"output": "verified ok", "evidence": ["fs"], "verified": True},
    )
    conflict = collab.collaborate(
        "Research and verify ambiguous report",
        lambda i, o: (
            {"output": "Supported", "evidence": ["s1"], "verified": True}
            if i.profile.profile_id == "research_jr"
            else {"output": "Contradicted by log", "evidence": ["s2"], "verified": False}
        ),
    )

    return {
        "benchmark": "phase_8_9_jr_collaboration",
        "execution_mode": "deterministic_fixture",
        "comparison": cmp_verified,
        "conflict_case": {
            "final_status": conflict.final_status,
            "verified": conflict.verified,
            "disagreement_count": len(conflict.disagreements),
            "pending_proposals": len(conflict.proposals),
        },
        "total_lessons_recorded": len(collab.list_lessons()),
        "total_proposals_recorded": len(collab.list_proposals()),
        "total_latency_s": round(time.monotonic() - t0, 4),
    }


if __name__ == "__main__":
    print(json.dumps(run_jr_collaboration_benchmark(), indent=2))
