"""Phase 9.1 — Long-Horizon Execution & Goal Continuity Benchmark."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any, Dict

from core.intelligence.long_horizon import (
    LongHorizonCheckpoint,
    LongHorizonGoalRunner,
    LongHorizonStep,
    STATUS_APPROVAL_REQUIRED,
    STATUS_COMPLETED_UNVERIFIED,
    STATUS_COMPLETED_VERIFIED,
)


def run_phase_9_1_benchmark() -> Dict[str, Any]:
    t0 = time.monotonic()
    runner = LongHorizonGoalRunner()
    results = []

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        f = d / "artifact.txt"
        cp_fs = runner.run(
            "b_fs", "Write & verify artifact",
            [
                LongHorizonStep("s1", "Generate", lambda c: {"output": "ok_91", "verified": True}),
                LongHorizonStep("s2", "Write", lambda c: (f.write_text(c["s1"], encoding="utf-8"), {"output": str(f), "verified": True})[1], depends_on=["s1"], verify_fn=lambda o: f.exists()),
            ],
            checkpoint_path=d / "fs.json",
            goal_verifier_fn=lambda st: (f.exists() and f.read_text(encoding="utf-8") == "ok_91", "disk_verified"),
        )
        results.append({"case": "fs_dependent_verified", "mode": "live_tool_execution", "passed": cp_fs.final_status == STATUS_COMPLETED_VERIFIED and cp_fs.goal_verified, "verified": cp_fs.goal_verified})

        calls = {"s1": 0}
        cp_r1 = runner.run("b_res", "Resume", [LongHorizonStep("s1", "One", lambda c: (calls.__setitem__("s1", calls["s1"] + 1), {"output": "x", "verified": True})[1]), LongHorizonStep("s2", "Two", lambda c: {"status": "failed", "error": "boom"}, depends_on=["s1"], max_retries=0)])
        cp_r2 = runner.run("b_res", "Resume", [LongHorizonStep("s1", "One", lambda c: (calls.__setitem__("s1", calls["s1"] + 1), {"output": "x", "verified": True})[1]), LongHorizonStep("s2", "Two", lambda c: {"output": "y", "verified": True}, depends_on=["s1"])], checkpoint=cp_r1)
        results.append({"case": "checkpoint_resume_no_repeat", "mode": "integration_test", "passed": calls["s1"] == 1 and cp_r2.final_status == STATUS_COMPLETED_VERIFIED, "verified": cp_r2.goal_verified, "s1_calls": calls["s1"]})

        cp_rp = runner.run(
            "b_rep", "Replan",
            [LongHorizonStep("s1", "Fail", lambda c: {"status": "failed", "error": "missing"}, max_retries=0)],
            replan_fn=lambda fid, st: [LongHorizonStep("s1_alt", "Alt", lambda c: {"output": "ok", "verified": True})],
        )
        results.append({"case": "bounded_replan", "mode": "integration_test", "passed": cp_rp.final_status == STATUS_COMPLETED_VERIFIED and cp_rp.revisions_made == 1, "verified": cp_rp.goal_verified})

        cp_app = runner.run("b_app", "Approval", [LongHorizonStep("s1", "Sensitive", lambda c: {"output": "ok"}, requires_approval=True)])
        results.append({"case": "approval_gate", "mode": "integration_test", "passed": cp_app.final_status == STATUS_APPROVAL_REQUIRED, "verified": False})

        cp_gv = runner.run("b_gv", "Goal verify mismatch", [LongHorizonStep("s1", "Done", lambda c: {"output": "ok", "verified": True})], goal_verifier_fn=lambda st: (False, "missed_goal"))
        results.append({"case": "goal_verify_distinction", "mode": "integration_test", "passed": cp_gv.final_status == STATUS_COMPLETED_UNVERIFIED and not cp_gv.goal_verified, "verified": False})

    return {
        "benchmark": "phase_9_1_long_horizon",
        "total": len(results),
        "passed": sum(1 for r in results if r["passed"]),
        "total_latency_s": round(time.monotonic() - t0, 4),
        "results": results,
    }


if __name__ == "__main__":
    print(json.dumps(run_phase_9_1_benchmark(), indent=2))
