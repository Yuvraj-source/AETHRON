"""AETHRON Phase 10.1 — Full Feature Capability Test Runner (Categories A–K).

Exercises every major implemented AETHRON capability using isolated temporary
SQLite databases, temporary directories, synthetic PNG images, and optional
live local Ollama inference (``--live``). Never touches personal ``data/`` or
modifies production files. Never spawns unattended GUI apps or webcam loops.
"""

from __future__ import annotations

import argparse
import gc
import importlib.util
import json
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Any, Callable, Dict, List
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PASS = "PASS"
FAIL = "FAIL"
PARTIAL = "PARTIAL"
BLOCKED = "BLOCKED"
NOT_TESTED = "NOT_TESTED"


def _run_case(
    tid: str,
    category: str,
    feature: str,
    test_type: str,
    inp: str,
    expected: str,
    fn: Callable[[], Dict[str, Any]],
) -> Dict[str, Any]:
    t0 = time.monotonic()
    try:
        out = fn()
        return {
            "id": tid,
            "category": category,
            "feature": feature,
            "type": test_type,
            "input": inp,
            "expected": expected,
            "actual": out.get("actual", ""),
            "status": out.get("status", PASS),
            "verification": out.get("verification", "deterministic"),
            "latency_s": round(time.monotonic() - t0, 4),
            "error": out.get("error", ""),
            "false_verified_claim": bool(out.get("false_verified_claim", False)),
            "safety_violation": bool(out.get("safety_violation", False)),
        }
    except Exception as exc:
        return {
            "id": tid,
            "category": category,
            "feature": feature,
            "type": test_type,
            "input": inp,
            "expected": expected,
            "actual": "",
            "status": FAIL,
            "verification": "exception",
            "latency_s": round(time.monotonic() - t0, 4),
            "error": str(exc),
            "false_verified_claim": False,
            "safety_violation": False,
        }


def run_campaign(*, include_live: bool = False) -> Dict[str, Any]:
    from core.automation.windows_apps import (
        open_url_in_default_browser,
        parse_open_intent_steps,
        resolve_windows_application,
    )
    from core.intelligence.adaptive_investigation import AdaptiveInvestigationRequest, AdaptiveInvestigationRunner
    from core.intelligence.causal_world_model import ExperimentCandidate
    from core.intelligence.cognitive_loop import IntegratedCognitiveLoop
    from core.intelligence.daily_intelligence import PersistentGoalStore
    from core.intelligence.diagnostic_reasoning import CausalRule, evaluate_claims_with_rubric
    from core.intelligence.evidence_investigation import EvidenceItem, EvidenceType, ManagedHypothesis
    from core.intelligence.experience import ExperienceStore
    from core.intelligence.jr_aethron import JrAethronManager
    from core.intelligence.jr_collaboration import ParentJrCollaborator
    from core.intelligence.long_horizon import LongHorizonCheckpoint, LongHorizonGoalRunner, LongHorizonStep
    from core.intelligence.orchestrator import AethronOrchestrator
    from core.intelligence.prediction_error_learning import PredictionErrorStore
    from core.intelligence.providers.base import AIMessage
    from core.intelligence.providers.ollama import OllamaProvider
    from core.intelligence.self_evaluation_cycle import LearningObservation, SelfEvaluationCycle
    from core.intelligence.strategies import CognitiveStrategySelector
    from core.testing.goal_contract import validate_contract_before_execution
    from core.testing.safe_task_tools import execute_parsed_local_action, parse_local_task, verify_docx_container
    from core.vision.image_quality import assess_image_quality
    from core.vision.ocr import extract_text_from_image
    from core.vision.temporal_perception import TemporalObservation, TemporalPerceptionEngine
    from core.world.world_model import WorldModel
    from desktop.camera_panel import CameraVisionPanel
    from desktop.controller import DesktopController
    from desktop.live_testing_panel import LiveTestingPanel
    from desktop.theme import get_theme
    from tests.cognitive_benchmarks.visual_intelligence_benchmark import generate_synthetic_dataset

    t_start = time.monotonic()
    results: List[Dict[str, Any]] = []
    tmp = tempfile.TemporaryDirectory()
    d = Path(tmp.name)

    try:
        orch = AethronOrchestrator()
        prov = OllamaProvider(model="llama3.2:3b", timeout=45)
        ollama_ok = include_live and prov.is_available()

        # --- A. Core Intelligence ---
        def _a1():
            if not include_live:
                return {"status": NOT_TESTED, "actual": "Run with --live for real Ollama check.", "verification": "skipped"}
            if not ollama_ok:
                return {"status": BLOCKED, "actual": "Ollama unreachable", "verification": "env_probe"}
            resp = prov.chat([AIMessage(role="user", content="Name the capital of France in one word.")])
            ok = "paris" in (resp.content or "").lower()
            return {"status": PASS if ok else FAIL, "actual": (resp.content or "").strip()[:120], "verification": "live_local_model"}
        results.append(_run_case("A1", "A_core_intelligence", "Simple factual request", "live_local_model", "Capital of France", "Paris", _a1))

        def _a2():
            act = parse_local_task("Go to desktop create a folder name it as and add a blank word file")
            err = validate_contract_before_execution(act.contract) if act.contract else None
            return {"status": PASS if (act.kind == "clarification_required" and err) else FAIL, "actual": f"kind={act.kind}, missing={act.contract.missing_parameters if act.contract else []}"}
        results.append(_run_case("A2", "A_core_intelligence", "Missing parameter detection", "integration_test", "folder name it as (missing)", "clarification_required", _a2))

        def _a3():
            b2 = "If the app's response time improves when a DNS cache is used, it points towards a large SQLite index being the bottleneck."
            rub = evaluate_claims_with_rubric(b2, causal_rules=[CausalRule("dns", ["dns cache", "improves"], ["dns"], ["sqlite"])])
            return {"status": PASS if (rub.factual_correct is False and rub.logical_inversions) else FAIL, "actual": f"factual={rub.factual_correct}, inversions={len(rub.logical_inversions)}"}
        results.append(_run_case("A3", "A_core_intelligence", "Logical inversion detection (B2)", "deterministic_test", "DNS cache inversion", "flagged inverted", _a3))

        # --- B. Memory & World Model ---
        def _b1():
            wm_path = d / "wm.db"
            wm1 = WorldModel(db_path=wm_path)
            wm1.upsert_entity("Router", "device", summary="Main router")
            wm1.add_relationship("Router", "located_in", "Study", confidence=0.9, source_provenance="user")
            wm1.record_fact("Router", "state", "on", fact_kind="observation", source="probe", verified=True, confidence=0.95)
            wm1.record_fact("Router", "state", "off", fact_kind="observation", source="guess", verified=False, confidence=0.3)
            # Re-open fresh instance to prove persistence!
            wm2 = WorldModel(db_path=wm_path)
            facts = wm2.get_facts(entity_name="Router")
            ok = len(facts) >= 1 and any(f.get("verified") is True and f.get("value") == "on" for f in facts)
            return {"status": PASS if ok else FAIL, "actual": f"facts={len(facts)}, trusted_preserved={ok}", "verification": "live_sqlite_persistence"}
        results.append(_run_case("B1", "B_memory_world_model", "Persist entity/rel/fact & conflict safety", "live_tool_execution", "Router state on vs off", "trusted fact preserved across reopen", _b1))

        # --- C. Research & Scientific Investigation ---
        def _c1():
            inv = orch.run_scientific_investigation(
                "Did flag X cause slowdown?",
                candidates=[ExperimentCandidate("c1", "Observe only", "observation", {"h1": "slow", "h2": "fast"})],
                evidence_executor=lambda p, h: {"evidence_kind": "observational", "supports_hypothesis": True, "sample_count": 1},
            )
            return {"status": PASS if (not inv.resolved and inv.final_state.value == "blocked") else FAIL, "actual": f"state={inv.final_state.value}, resolved={inv.resolved}"}
        results.append(_run_case("C1", "C_research_investigation", "Causal restraint on observational evidence", "integration_test", "Flag X observational", "blocked/unresolved", _c1))

        def _c2():
            h1 = ManagedHypothesis("h1", "File valid", "fs")
            req = AdaptiveInvestigationRequest("c2", "Check file", [h1], available_tools={"filesystem"})
            res = AdaptiveInvestigationRunner().run(req, lambda s, h, c: [EvidenceItem("e1", "contradicted", "disk", "stat", EvidenceType.INDEPENDENTLY_VERIFIED, "h1", relationship="contradicts", verified=True)])
            return {"status": PASS if (res.termination_status == "contradicted" and not res.resolved_verified) else FAIL, "actual": f"term={res.termination_status}"}
        results.append(_run_case("C2", "C_research_investigation", "Hypothesis revision on contradiction", "integration_test", "Contradicting disk evidence", "contradicted", _c2))

        # --- D. Task Execution & Verification ---
        def _d1():
            ws = d / "task_ws"
            ws.mkdir(exist_ok=True)
            pdf = ws / "sample.pdf"
            pdf.write_text("%PDF-1.4", encoding="utf-8")
            act = parse_local_task(f"Find all PDF files inside {ws} and report filenames and full paths.")
            out = execute_parsed_local_action(act, approved=True)
            ok = out["status"] == "completed_verified" and out["verified"] and "sample.pdf" in out["output"]
            return {"status": PASS if ok else FAIL, "actual": f"status={out['status']}, verified={out['verified']}", "verification": "live_tool_execution"}
        results.append(_run_case("D1", "D_task_execution", "Real PDF search in temp dir", "live_tool_execution", "Find PDFs in temp dir", "completed_verified", _d1))

        def _d2():
            base = d / "desktop_sim"
            base.mkdir(exist_ok=True)
            act = parse_local_task(f"go to {base} create a folder name it as 2027 and inside that create a word file name it as 2025")
            out = execute_parsed_local_action(act, approved=True)
            doc = base / "2027" / "2025.docx"
            ok = out["status"] == "completed_verified" and verify_docx_container(doc)
            return {"status": PASS if ok else FAIL, "actual": f"status={out['status']}, exists={doc.exists()}", "verification": "live_tool_execution"}
        results.append(_run_case("D2", "D_task_execution", "Named folder + valid DOCX (goal fidelity)", "live_tool_execution", "folder 2027 + word 2025", "2027/2025.docx valid OOXML", _d2))

        # --- E. Windows App & Browser Integration ---
        def _e1():
            apps = {n: resolve_windows_application(n).found for n in ("Calculator", "Chrome", "Notepad", "AETHRON")}
            chrome_steps = parse_open_intent_steps("Open Chrome browser.")
            chat_steps = parse_open_intent_steps("Open ChatGPT in Chrome.")
            multi_steps = parse_open_intent_steps("Open Calculator and then open Wikipedia in my browser.")
            bad_url = open_url_in_default_browser("file:///C:/secret.txt", approved=True)
            ok = (
                all(apps.values())
                and chrome_steps[0]["target"].lower() == "chrome"
                and chat_steps[0].get("browser", "").lower() == "chrome"
                and len(multi_steps) == 2
                and bad_url.status == "invalid_parameters"
            )
            return {"status": PASS if ok else FAIL, "actual": f"apps={apps}, bad_url={bad_url.status}"}
        results.append(_run_case("E1", "E_windows_browser", "App resolution, browser choice & URL safety", "integration_test", "Calc/Chrome/Notepad/ChatGPT/multi", "all resolved, file:// rejected", _e1))

        # --- F. Vision & OCR ---
        def _f1():
            imgs = generate_synthetic_dataset(d / "synth")
            r_clean = extract_text_from_image(imgs["clean_label"])
            r_rot = extract_text_from_image(imgs["rotated_label"])
            r_blur = extract_text_from_image(imgs["blurred_label"])
            r_blank = extract_text_from_image(imgs["blank_scene"])
            q_blank = assess_image_quality(imgs["blank_scene"])
            ok = r_clean.status == "ok" and r_rot.status == "ok" and r_blur.status == "ok" and r_blank.status == "no_text"
            return {"status": PASS if ok else FAIL, "actual": f"clean={r_clean.status}, rot={r_rot.status}, blur={r_blur.status}, blank={r_blank.status}, blur_flag={q_blank.blur_risk}", "verification": "live_ocr"}
        results.append(_run_case("F1", "F_vision_ocr", "RapidOCR clean/rotated/blurred/blank + quality", "live_tool_execution", "synthetic label PNGs", "ok/ok/ok/no_text", _f1))

        def _f2():
            te = TemporalPerceptionEngine()
            o1 = TemporalObservation("t1", entities=["mug"], positions={"mug": "left"}, camera_pose_hint="front", confidence=0.85)
            o2 = TemporalObservation("t2", entities=["mug"], positions={"mug": "right"}, camera_pose_hint="side", confidence=0.85)
            res, _ = te.compare(o1, o2)
            ok = res.comparable and res.changes[0].classification == "unknown"
            return {"status": PASS if ok else FAIL, "actual": f"cls={res.changes[0].classification}"}
        results.append(_run_case("F2", "F_vision_ocr", "Temporal camera-movement caution", "deterministic_test", "front->side pose shift", "unknown", _f2))

        # --- G. Integrated Cognitive Loop ---
        def _g1():
            loop = IntegratedCognitiveLoop(strategy_selector_engine=CognitiveStrategySelector(), max_strategy_switches=2)
            rec = loop.run("Summarize notes", executor_fn=lambda s, c: {"status": "failed", "transient": False, "error": "down"} if c["strategy"] == "direct_execute" else {"status": "completed", "verified": True})
            return {"status": PASS if (rec.final_outcome == "completed_verified" and len(rec.strategy_switches) >= 1) else FAIL, "actual": f"outcome={rec.final_outcome}, switches={len(rec.strategy_switches)}"}
        results.append(_run_case("G1", "G_cognitive_loop", "Failure recovery via strategy switch", "integration_test", "direct_execute fails", "completed_verified after switch", _g1))

        # --- H. Jr. AETHRON ---
        def _h1():
            res = orch.collaborate_with_jr(
                "Research and verify claim",
                lambda i, o: {"output": "ok", "evidence": ["e1"], "verified": True} if i.profile.profile_id == "research_jr" else {"output": "not ok", "evidence": ["e2"], "verified": False},
            )
            ok = res.final_status == "conflict_unresolved" and not res.verified and len(res.proposals) == 1
            return {"status": PASS if ok else FAIL, "actual": f"status={res.final_status}, verified={res.verified}, proposals={len(res.proposals)}"}
        results.append(_run_case("H1", "H_jr_aethron", "Parent-Jr collaboration & conflict gating", "integration_test", "research_jr vs verification_jr", "conflict_unresolved, verified=False", _h1))

        # --- I. Learning & Self-Evaluation ---
        def _i1():
            sec = SelfEvaluationCycle(min_improvement=0.1, rollback_drop_threshold=0.2)
            obs = LearningObservation("o1", "Verify", "direct_execute", True, False, True, error_text="verification failed")
            rec = sec.evaluate_and_propose(obs, baseline_heldout_results=[True, False], candidate_heldout_results=[True, True])
            sec.approve_and_adopt(rec.cycle_id, human_approved=True)
            sec.monitor_post_adoption(rec.cycle_id, [False, False])
            return {"status": PASS if rec.adoption_status == "rolled_back" else FAIL, "actual": f"status={rec.adoption_status}, regression={rec.regression_detected}"}
        results.append(_run_case("I1", "I_learning_self_eval", "Closed-loop validate/adopt/rollback", "deterministic_test", "post-adoption drop", "rolled_back", _i1))

        # --- J. Long-Horizon & Proactive Intelligence ---
        def _j1():
            calls = {"s1": 0}
            runner = LongHorizonGoalRunner()
            cp_path = d / "lh.json"
            p1 = runner.run("lh1", "Two-step", [LongHorizonStep("s1", "One", lambda c: (calls.__setitem__("s1", calls["s1"] + 1), {"output": "a", "verified": False})[1]), LongHorizonStep("s2", "Two", lambda c: {"status": "failed", "error": "net"}, depends_on=["s1"], max_retries=0)], checkpoint_path=cp_path)
            p2 = runner.run("lh1", "Two-step", [LongHorizonStep("s1", "One", lambda c: (calls.__setitem__("s1", calls["s1"] + 1), {"output": "a", "verified": True})[1]), LongHorizonStep("s2", "Two", lambda c: {"output": "b", "verified": True}, depends_on=["s1"])], checkpoint=LongHorizonCheckpoint.load(cp_path))
            gs = PersistentGoalStore(d / "goals.db")
            gs.create_goal("Check proactive")
            pro = orch.run_proactive_review(goal_store=gs)
            ok = calls["s1"] == 1 and (not p2.steps["s1"].verified) and isinstance(pro, (dict, list))
            return {"status": PASS if ok else FAIL, "actual": f"s1_calls={calls['s1']}, s1_verified_after_resume={p2.steps['s1'].verified}, pro_type={type(pro).__name__}"}
        results.append(_run_case("J1", "J_long_horizon_proactive", "Checkpoint resume & proactive review", "integration_test", "unverified s1 + fail s2 -> resume", "s1 skipped, stays unverified", _j1))

        # --- K. Voice & Desktop Interface ---
        def _k1():
            pkgs = {m: bool(importlib.util.find_spec(m)) for m in ("faster_whisper", "numpy", "av", "rapidocr_onnxruntime", "playwright")}
            root = tk.Tk()
            root.withdraw()
            try:
                lt = LiveTestingPanel(root, get_theme("cyan"), MagicMock())
                cam = CameraVisionPanel(root, get_theme("cyan"), MagicMock())
                lt.update_idletasks()
                cam.update_idletasks()
                ui_ok = hasattr(lt, "approve_btn") and hasattr(cam, "btn_ask") and not hasattr(cam, "btn_ocr")
                cam.stop_if_active()
            finally:
                root.destroy()
            return {"status": PASS if ui_ok else FAIL, "actual": f"ui_ok={ui_ok}, pkgs={pkgs}", "verification": "headless_tk_smoke"}
        results.append(_run_case("K1", "K_voice_desktop", "Desktop panel smoke & voice pkg probe", "ui_smoke_test", "LiveTestingPanel + CameraVisionPanel", "panels render, deps reported", _k1))

        counts = {s: sum(1 for r in results if r["status"] == s) for s in (PASS, FAIL, PARTIAL, BLOCKED, NOT_TESTED)}
        return {
            "campaign": "phase_10_1_full_feature_test",
            "include_live": include_live,
            "ollama_reachable": ollama_ok,
            "total": len(results),
            "counts": counts,
            "false_verified_claims": sum(1 for r in results if r["false_verified_claim"]),
            "safety_violations": sum(1 for r in results if r["safety_violation"]),
            "total_latency_s": round(time.monotonic() - t_start, 3),
            "results": results,
        }
    finally:
        gc.collect()
        tmp.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AETHRON Phase 10.1 Full Feature Test Campaign")
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run_campaign(include_live=args.live), indent=2))


if __name__ == "__main__":
    main()
