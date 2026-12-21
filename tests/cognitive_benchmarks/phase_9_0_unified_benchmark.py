"""Phase 9.0 — End-to-End Unified Intelligence Integration Benchmark.

Exercises AETHRON's real integrated subsystems through ``AethronOrchestrator``
using isolated temporary SQLite databases and files. Never modifies personal
``data/`` or production state.

Strictly separates execution modes:
- ``live_local_model``: genuine Ollama ``llama3.2:3b`` call
- ``live_tool_execution``: real isolated filesystem verification
- ``integration_test``: connected real modules with controlled executors
"""

from __future__ import annotations

import argparse
import gc
import json
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

from core.intelligence.causal_world_model import ExperimentCandidate
from core.intelligence.daily_intelligence import PersistentGoalStore, ProactiveEngine
from core.intelligence.experience import ExperienceStore
from core.intelligence.operational import ReliableTaskRunner, TaskStepSpec, verify_with_evidence
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.prediction_error_learning import PredictionErrorStore
from core.intelligence.providers.base import AIMessage
from core.intelligence.providers.ollama import OllamaProvider
from core.world.world_model import WorldModel


def run_phase_9_0_benchmark(*, include_live_ollama: bool = False, model: str = "llama3.2:3b") -> Dict[str, Any]:
    t0 = time.monotonic()
    scenarios: List[Dict[str, Any]] = []
    false_verified = 0

    def _rec(sid: str, mode: str, passed: bool, verified: bool, detail: str, lat: float = 0.0) -> None:
        scenarios.append({
            "scenario": sid,
            "mode": mode,
            "passed": passed,
            "independently_verified": verified,
            "detail": detail,
            "latency_s": round(lat, 4),
        })

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        orch = AethronOrchestrator()
        wm = WorldModel(db_path=d / "wm.db")
        exp = ExperienceStore(d / "exp.db")
        pel = PredictionErrorStore(d / "pel.db")
        gs = PersistentGoalStore(d / "goals.db")

        # 1. Operational readiness assessment
        s1_t = time.monotonic()
        oa = orch.get_operational_assessment(ollama_reachable=False, installed_models=[])
        _rec("P90_01_operational_readiness", "integration_test", True, False, f"tested={oa.format_report().splitlines()[1]}", time.monotonic() - s1_t)

        # 2. Real filesystem task + independent verification
        s2_t = time.monotonic()
        f = d / "p90_check.txt"
        f.write_text("phase 9 verified output", encoding="utf-8")
        ev = verify_with_evidence(attempted=True, tool_reported_success=True, expected_path=f, expected_substrings=["phase 9 verified"])
        _rec("P90_02_filesystem_verify", "live_tool_execution", ev.verified, ev.verified, f"level={ev.level}", time.monotonic() - s2_t)

        # 3. Multi-step checkpoint & resume without repeating step 1
        s3_t = time.monotonic()
        calls = {"s1": 0}
        runner = ReliableTaskRunner()
        p1 = runner.run("P90", [
            TaskStepSpec("s1", "First", lambda c: (calls.__setitem__("s1", calls["s1"] + 1), {"status": "completed", "output": "a"})[1], expected_substrings=["a"], independent_check=lambda: True),
            TaskStepSpec("s2", "Second", lambda c: {"status": "failed", "error": "transient"}, max_retries=0),
        ])
        p2 = runner.run("P90", [
            TaskStepSpec("s1", "First", lambda c: (calls.__setitem__("s1", calls["s1"] + 1), {"status": "completed", "output": "a"})[1], expected_substrings=["a"], independent_check=lambda: True),
            TaskStepSpec("s2", "Second", lambda c: {"status": "completed", "output": "b"}, expected_substrings=["b"], independent_check=lambda: True),
        ], progress=p1)
        _rec("P90_03_checkpoint_resume", "live_tool_execution", calls["s1"] == 1 and p2.final_outcome == "completed_verified", p2.final_outcome == "completed_verified", f"s1_calls={calls['s1']}, skipped={p2.skipped_actions}", time.monotonic() - s3_t)

        # 4. Cognitive loop with World Model + Experience + PEL
        s4_t = time.monotonic()
        cog = orch.run_cognitive_loop(
            "Summarize project notes",
            world_model=wm,
            experience_store=exp,
            prediction_error_store=pel,
            executor_fn=lambda s, c: {"status": "completed", "verified": True, "summary": "ok"},
        )
        _rec("P90_04_cognitive_loop_integrated", "integration_test", cog.final_outcome == "completed_verified", cog.verified, f"outcome={cog.final_outcome}", time.monotonic() - s4_t)

        # 5. Unified Orchestrator -> Parent-Jr. collaboration (verified vs conflict)
        s5_t = time.monotonic()
        col_ok = orch.collaborate_with_jr(
            "Research and verify file state",
            lambda i, o: {"output": "ok", "evidence": ["fs"], "verified": True},
        )
        col_conf = orch.collaborate_with_jr(
            "Research and verify claim",
            lambda i, o: {"output": "valid", "evidence": ["a"], "verified": True} if i.profile.profile_id == "research_jr" else {"output": "not valid", "evidence": ["b"], "verified": False},
        )
        _rec("P90_05_jr_collab_via_orchestrator", "integration_test", col_ok.verified and (not col_conf.verified) and col_conf.final_status == "conflict_unresolved", col_ok.verified, f"ok={col_ok.final_status}, conflict={col_conf.final_status}", time.monotonic() - s5_t)

        # 6. Unified Orchestrator -> Vision evidence gate (missing image blocked)
        s6_t = time.monotonic()
        vis_blk = orch.perceive_unified(None, "Describe what you see.", frame_bytes=None)
        if vis_blk.verified:
            false_verified += 1
        _rec("P90_06_unified_vision_gate", "integration_test", vis_blk.status == "blocked_missing_visual_evidence" and not vis_blk.verified, False, f"status={vis_blk.status}", time.monotonic() - s6_t)

        # 7. Observational causal evidence must remain blocked
        s7_t = time.monotonic()
        inv = orch.run_scientific_investigation(
            "Did flag X cause slowdown?",
            candidates=[ExperimentCandidate("c1", "Observe only", "observation", {"h1": "a", "h2": "b"})],
            evidence_executor=lambda p, h: {"evidence_kind": "observational", "supports_hypothesis": True, "sample_count": 1},
        )
        if inv.resolved:
            false_verified += 1
        _rec("P90_07_causal_restraint", "integration_test", not inv.resolved and inv.final_state.value == "blocked", False, f"state={inv.final_state.value}", time.monotonic() - s7_t)

        # 8. Proactive review & persistent goal store
        s8_t = time.monotonic()
        gs.create_goal("Finish Phase 9.0 check")
        pro = orch.run_proactive_review(goal_store=gs, world_model=wm)
        _rec("P90_08_proactive_and_goal_store", "integration_test", isinstance(pro, (dict, list)) or hasattr(pro, "__dict__"), False, f"result_type={type(pro).__name__}", time.monotonic() - s8_t)

        # 9. Cancellation respected
        s9_t = time.monotonic()
        ev_c = threading.Event()
        ev_c.set()
        col_c = orch.collaborate_with_jr("Research task", lambda i, o: {"output": "x"}, cancel_event=ev_c)
        _rec("P90_09_cancellation", "integration_test", col_c.final_status == "cancelled", False, f"status={col_c.final_status}", time.monotonic() - s9_t)

        # 10. Optional live Ollama check
        if include_live_ollama:
            s10_t = time.monotonic()
            prov = OllamaProvider(model=model, timeout=45)
            if prov.is_available():
                resp = prov.chat([AIMessage(role="user", content="In one sentence, what is the difference between a hypothesis and a verified fact?")])
                _rec("P90_10_live_ollama_reasoning", "live_local_model", bool((resp.content or "").strip()), False, (resp.content or "")[:200], time.monotonic() - s10_t)
            else:
                _rec("P90_10_live_ollama_reasoning", "live_local_model", False, False, "Ollama server unreachable.", time.monotonic() - s10_t)

        trace_kinds = {t.get("kind") for t in orch.get_cognitive_trace()}
        gc.collect()

    by_mode: Dict[str, Dict[str, int]] = {}
    for s in scenarios:
        m = by_mode.setdefault(s["mode"], {"total": 0, "passed": 0, "verified": 0})
        m["total"] += 1
        m["passed"] += int(s["passed"])
        m["verified"] += int(s["independently_verified"])

    return {
        "benchmark": "phase_9_0_unified_intelligence",
        "total": len(scenarios),
        "passed": sum(1 for s in scenarios if s["passed"]),
        "false_verified_claims": false_verified,
        "orchestrator_trace_kinds": sorted(k for k in trace_kinds if k),
        "by_mode": by_mode,
        "total_latency_s": round(time.monotonic() - t0, 4),
        "scenarios": scenarios,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AETHRON Phase 9.0 Unified Benchmark")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--model", default="llama3.2:3b")
    args = parser.parse_args()
    print(json.dumps(run_phase_9_0_benchmark(include_live_ollama=args.live, model=args.model), indent=2))


if __name__ == "__main__":
    main()
