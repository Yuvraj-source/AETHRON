"""Live User Testing Mode Backend for AETHRON (Phase 8.1).

Provides an isolated session manager allowing the user to submit arbitrary
natural-language tasks across supported execution modes, cancel active runs,
inspect honest execution traces, save test records with notes, and export
sessions to JSON or Markdown.

Isolation invariants:
- Test records are stored in a dedicated JSON file and NEVER written into the
  Personal World Model, ExperienceStore, or trusted memory database.
- Simulation mode is strictly labeled ``simulated=True, verified=False``.
- Model output alone is NEVER marked ``completed_verified``.
- All existing SafetyPolicy and approval gates remain untouched.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.intelligence.adaptive_investigation import (
    AdaptiveInvestigationRequest,
    AdaptiveInvestigationRunner,
)
from core.intelligence.causal_world_model import ExperimentCandidate
from core.intelligence.cognitive_loop import (
    IntegratedCognitiveLoop,
    OUTCOME_APPROVAL_REQUIRED,
    OUTCOME_BLOCKED_CAPABILITY,
    OUTCOME_BLOCKED_MISSING_INFO,
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETED_UNVERIFIED,
    OUTCOME_COMPLETED_VERIFIED,
    OUTCOME_FAILED,
    OUTCOME_PARTIALLY_COMPLETED,
)
from core.intelligence.evidence_investigation import EvidenceItem, EvidenceType, ManagedHypothesis
from core.testing.safe_task_tools import (
    ParsedLocalAction,
    execute_parsed_local_action,
    parse_local_task,
)
from core.vision.grounding import (
    STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE,
    enforce_visual_evidence_gate,
    is_visual_scene_question,
)
from core.world.shadow_world import ShadowWorld, SimulatedAction, SimulatedPlan
from core.world.world_model import WorldModel

MODE_NORMAL = "normal"
MODE_COGNITIVE_LOOP = "cognitive_loop"
MODE_ADAPTIVE_INVESTIGATION = "adaptive_investigation"
MODE_RESEARCH_INVESTIGATION = "research_investigation"
MODE_SIMULATION_PREVIEW = "simulation_preview"

LIVE_TEST_MODES = (
    MODE_NORMAL,
    MODE_COGNITIVE_LOOP,
    MODE_ADAPTIVE_INVESTIGATION,
    MODE_RESEARCH_INVESTIGATION,
    MODE_SIMULATION_PREVIEW,
)

STATUS_COMPLETED_VERIFIED = "completed_verified"
STATUS_COMPLETED_UNVERIFIED = "completed_unverified"
STATUS_PARTIALLY_COMPLETED = "partially_completed"
STATUS_BLOCKED = "blocked"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class LiveTestRecord:
    record_id: str
    task_description: str
    timestamp: str
    execution_mode: str
    final_status: str
    verification_status: str
    strategy: str = ""
    model_provider: str = ""
    agents_delegated: List[str] = field(default_factory=list)
    tools_invoked: List[str] = field(default_factory=list)
    evidence_obtained: List[str] = field(default_factory=list)
    recovery_attempts: int = 0
    strategy_switches: int = 0
    latency_s: float = 0.0
    errors: List[str] = field(default_factory=list)
    output_text: str = ""
    observed_outcome: str = ""
    user_notes: str = ""
    approval_id: str = ""
    approval_scope: str = ""
    trace: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class LiveTestingSessionManager:
    """Executes and records isolated live user testing sessions."""

    def __init__(
        self,
        orchestrator: Any,
        *,
        records_path: Optional[Path] = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.records_path = Path(records_path) if records_path else Path("data") / "live_testing_records.json"
        self._records: List[LiveTestRecord] = []
        self._pending_approvals: Dict[str, tuple[LiveTestRecord, ParsedLocalAction]] = {}
        self._lock = threading.Lock()
        self._load_existing()

    def _load_existing(self) -> None:
        if not self.records_path.exists():
            return
        try:
            data = json.loads(self.records_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self._records = [
                    LiveTestRecord(**item) for item in data if isinstance(item, dict) and "record_id" in item
                ]
        except Exception:
            self._records = []

    def _persist(self) -> None:
        self.records_path.parent.mkdir(parents=True, exist_ok=True)
        self.records_path.write_text(
            json.dumps([r.to_dict() for r in self._records], indent=2),
            encoding="utf-8",
        )

    def execute_task(
        self,
        task_description: str,
        mode: str = MODE_COGNITIVE_LOOP,
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> LiveTestRecord:
        task = (task_description or "").strip()
        if not task:
            return LiveTestRecord(
                record_id=f"lt_{uuid.uuid4().hex[:8]}",
                task_description="",
                timestamp=_now_iso(),
                execution_mode=mode,
                final_status=STATUS_FAILED,
                verification_status="unverified",
                errors=["Task description must be non-empty."],
            )
        if mode not in LIVE_TEST_MODES:
            return LiveTestRecord(
                record_id=f"lt_{uuid.uuid4().hex[:8]}",
                task_description=task,
                timestamp=_now_iso(),
                execution_mode=mode,
                final_status=STATUS_FAILED,
                verification_status="unverified",
                errors=[f"Unsupported execution mode: {mode}"],
            )

        t0 = time.monotonic()
        rid = f"lt_{uuid.uuid4().hex[:8]}"
        provider_name = getattr(getattr(self.orchestrator, "provider", None), "name", "none")
        model_name = getattr(getattr(self.orchestrator, "provider", None), "model", "none")
        provider_label = f"{provider_name}/{model_name}"

        if cancel_event and cancel_event.is_set():
            return LiveTestRecord(
                record_id=rid,
                task_description=task,
                timestamp=_now_iso(),
                execution_mode=mode,
                final_status=STATUS_CANCELLED,
                verification_status="unverified",
                model_provider=provider_label,
                latency_s=round(time.monotonic() - t0, 4),
            )

        try:
            # Hard visual evidence gate (V01/V02 fix): never route camera/scene
            # questions into text-only models when no live frame is supplied.
            if mode in (MODE_NORMAL, MODE_COGNITIVE_LOOP) and is_visual_scene_question(task):
                gate = enforce_visual_evidence_gate(camera_active=False, frame_bytes=None)
                return LiveTestRecord(
                    record_id=rid,
                    task_description=task,
                    timestamp=_now_iso(),
                    execution_mode=mode,
                    final_status=STATUS_BLOCKED,
                    verification_status=gate.gate_status,
                    strategy="visual_evidence_gate",
                    model_provider=provider_label,
                    output_text=(
                        f"Blocked ({gate.gate_status}): {gate.error_detail} "
                        "Use the Camera panel to capture a live frame and run a vision-capable model (e.g. moondream)."
                    ),
                    errors=[gate.error_detail],
                    latency_s=round(time.monotonic() - t0, 4),
                )

            # Phase 9.1.2: Real safe local filesystem & browser-launch tasks ALWAYS
            # require explicit, single-use user approval bound to this exact task ID,
            # action, target, and scope — never persistent trust, never budget_exhausted!
            if mode in (MODE_NORMAL, MODE_COGNITIVE_LOOP, MODE_ADAPTIVE_INVESTIGATION):
                parsed_action = parse_local_task(task)
                if parsed_action.kind == "blocked_policy":
                    pdict = parsed_action.user_directed_plan or {}
                    ver_code = str(pdict.get("status") or "blocked_policy")
                    return LiveTestRecord(
                        record_id=rid,
                        task_description=task,
                        timestamp=_now_iso(),
                        execution_mode=mode,
                        final_status=STATUS_BLOCKED,
                        verification_status=ver_code,
                        strategy=f"safety_block:{ver_code}",
                        model_provider="local_os",
                        output_text=parsed_action.scope_summary,
                        errors=[parsed_action.scope_summary],
                        latency_s=round(time.monotonic() - t0, 4),
                    )
                if parsed_action.kind == "clarification_required":
                    return LiveTestRecord(
                        record_id=rid,
                        task_description=task,
                        timestamp=_now_iso(),
                        execution_mode=mode,
                        final_status=STATUS_BLOCKED,
                        verification_status="clarification_required",
                        strategy="goal_contract_validation",
                        model_provider="local_os",
                        output_text=parsed_action.scope_summary,
                        errors=[parsed_action.scope_summary],
                        latency_s=round(time.monotonic() - t0, 4),
                    )
                if parsed_action.kind != "none":
                    aid = f"apr_{uuid.uuid4().hex[:8]}"
                    pending = LiveTestRecord(
                        record_id=rid,
                        task_description=task,
                        timestamp=_now_iso(),
                        execution_mode=mode,
                        final_status=STATUS_BLOCKED,
                        verification_status="approval_required",
                        strategy=f"explicit_approval_gate:{parsed_action.kind}",
                        model_provider="local_os",
                        output_text=(
                            f"Explicit user approval required before executing this action.\n"
                            f"Action: {parsed_action.kind}\n"
                            f"Target: {parsed_action.target}\n"
                            f"Scope:  {parsed_action.scope_summary}\n"
                            f"Click 'Approve & Run' to execute THIS action once, or 'Deny' to cancel."
                        ),
                        approval_id=aid,
                        approval_scope=parsed_action.scope_summary,
                        latency_s=round(time.monotonic() - t0, 4),
                    )
                    with self._lock:
                        self._pending_approvals[aid] = (pending, parsed_action)
                    return pending

            if mode == MODE_NORMAL:
                reply = str(self.orchestrator.process(task))
                return LiveTestRecord(
                    record_id=rid,
                    task_description=task,
                    timestamp=_now_iso(),
                    execution_mode=mode,
                    final_status=STATUS_COMPLETED_UNVERIFIED,
                    verification_status="model_output_unverified",
                    strategy="orchestrator_process",
                    model_provider=provider_label,
                    output_text=reply,
                    latency_s=round(time.monotonic() - t0, 4),
                )

            if mode == MODE_COGNITIVE_LOOP:
                # Phase 10.6: reuse orchestrator's shared runtime stores when available.
                wm = self.orchestrator.get_world_model() if hasattr(self.orchestrator, "get_world_model") else None
                exp = self.orchestrator.get_experience_store() if hasattr(self.orchestrator, "get_experience_store") else None
                pel = (
                    self.orchestrator.get_prediction_error_store()
                    if hasattr(self.orchestrator, "get_prediction_error_store")
                    else None
                )
                sel = (
                    self.orchestrator.get_strategy_selector()
                    if hasattr(self.orchestrator, "get_strategy_selector")
                    else None
                )
                loop = IntegratedCognitiveLoop(
                    world_model=wm,
                    experience_store=exp,
                    prediction_error_store=pel,
                    strategy_selector_engine=sel,
                )
                if cancel_event and cancel_event.is_set():
                    loop.cancel()
                rec = loop.run(task)
                status_map = {
                    OUTCOME_COMPLETED_VERIFIED: STATUS_COMPLETED_VERIFIED,
                    OUTCOME_COMPLETED_UNVERIFIED: STATUS_COMPLETED_UNVERIFIED,
                    OUTCOME_PARTIALLY_COMPLETED: STATUS_PARTIALLY_COMPLETED,
                    OUTCOME_APPROVAL_REQUIRED: STATUS_BLOCKED,
                    OUTCOME_BLOCKED_CAPABILITY: STATUS_BLOCKED,
                    OUTCOME_BLOCKED_MISSING_INFO: STATUS_BLOCKED,
                    OUTCOME_CANCELLED: STATUS_CANCELLED,
                }
                final_st = status_map.get(rec.final_outcome, STATUS_FAILED)
                ver_st = rec.verification_status
                # Phase 9.2 invariant: goal assessment with no executor attached MUST
                # NOT be reported as completed_unverified.
                if "no executor attached" in (rec.summary or "").lower():
                    final_st = STATUS_BLOCKED
                    ver_st = "execution_unavailable"
                # Never report verified unless rec.verified is genuinely True.
                elif final_st == STATUS_COMPLETED_VERIFIED and not rec.verified:
                    final_st = STATUS_COMPLETED_UNVERIFIED
                return LiveTestRecord(
                    record_id=rid,
                    task_description=task,
                    timestamp=_now_iso(),
                    execution_mode=mode,
                    final_status=final_st,
                    verification_status=ver_st,
                    strategy=rec.selected_strategy,
                    model_provider=provider_label,
                    recovery_attempts=rec.recovery_attempts,
                    strategy_switches=len(rec.strategy_switches),
                    output_text=rec.summary or rec.final_outcome,
                    trace=list(rec.transitions),
                    latency_s=round(time.monotonic() - t0, 4),
                )

            if mode == MODE_ADAPTIVE_INVESTIGATION:
                research_engine = getattr(self.orchestrator, "_research_engine", None)
                avail_tools = {"web_research"} if research_engine is not None else set()
                h1 = ManagedHypothesis("h1", f"Supported: {task[:60]}", "user_test")
                h2 = ManagedHypothesis("h2", f"Alternative: {task[:60]}", "user_test")
                req = AdaptiveInvestigationRequest(
                    rid, task, [h1, h2], available_tools=avail_tools, max_steps=2, max_switches=1
                )
                runner = AdaptiveInvestigationRunner()
                if cancel_event and cancel_event.is_set():
                    runner.cancel()

                def _adaptive_exec(strategy, hyps, ctx):
                    if research_engine is None:
                        return []
                    try:
                        r_res = research_engine.research(task)
                        sources = list(getattr(r_res, "sources", None) or [])
                        if not sources:
                            return []
                        return [
                            EvidenceItem(
                                evidence_id=f"ev_{uuid.uuid4().hex[:8]}",
                                content_summary=str(getattr(r_res, "summary", "") or "")[:400] or "Retrieved web sources.",
                                source_ref=str(getattr(sources[0], "url", "") or sources[0]),
                                collection_method="web_research",
                                evidence_type=EvidenceType.OBSERVATION,
                                hypothesis_id=hyps[0].hypothesis_id if hyps else "h1",
                                relationship="inconclusive",
                                source_reliability="medium",
                                verified=False,
                            )
                        ]
                    except Exception:
                        return []

                res = runner.run(req, _adaptive_exec)
                final_st = STATUS_CANCELLED if res.termination_status == "cancelled" else (
                    STATUS_COMPLETED_VERIFIED if res.resolved_verified else STATUS_BLOCKED
                )
                return LiveTestRecord(
                    record_id=rid,
                    task_description=task,
                    timestamp=_now_iso(),
                    execution_mode=mode,
                    final_status=final_st,
                    verification_status="independently_verified" if res.resolved_verified else res.termination_status,
                    strategy="adaptive_investigation",
                    model_provider=provider_label,
                    tools_invoked=sorted(avail_tools),
                    strategy_switches=len(res.strategy_switches),
                    output_text=res.termination_reason,
                    trace=list(res.trace),
                    latency_s=round(time.monotonic() - t0, 4),
                )

            if mode == MODE_RESEARCH_INVESTIGATION:
                research_engine = getattr(self.orchestrator, "_research_engine", None)
                retrieved_sources: List[str] = []

                def _research_probe(plan, hyps):
                    if research_engine is None:
                        return {
                            "evidence_kind": "observational",
                            "supports_hypothesis": None,
                            "observed_summary": "ResearchEngine is unavailable; no external probe executed.",
                        }
                    try:
                        r_res = research_engine.research(task)
                        sources = list(getattr(r_res, "sources", None) or [])
                        for s in sources[:5]:
                            u = str(getattr(s, "url", "") or s)
                            if u:
                                retrieved_sources.append(u)
                        if not sources:
                            return {
                                "evidence_kind": "observational",
                                "supports_hypothesis": None,
                                "observed_summary": "Web research returned 0 usable sources.",
                            }
                        return {
                            "evidence_kind": "observational",
                            "supports_hypothesis": None,
                            "observed_summary": str(getattr(r_res, "summary", "") or "")[:500],
                            "sources": list(retrieved_sources),
                        }
                    except Exception as exc:
                        return {
                            "evidence_kind": "observational",
                            "supports_hypothesis": None,
                            "observed_summary": f"Research probe failed honestly: {exc}",
                        }

                res = self.orchestrator.run_scientific_investigation(
                    task,
                    candidates=[ExperimentCandidate("c1", "Read-only web research evidence check", "observation", {"h1": "a", "h2": "b"})],
                    evidence_executor=_research_probe,
                )
                return LiveTestRecord(
                    record_id=rid,
                    task_description=task,
                    timestamp=_now_iso(),
                    execution_mode=mode,
                    final_status=STATUS_BLOCKED if not res.resolved else STATUS_COMPLETED_VERIFIED,
                    verification_status=res.final_state.value,
                    strategy="scientific_investigation",
                    model_provider=provider_label,
                    tools_invoked=["web_research"] if research_engine is not None else [],
                    evidence_obtained=retrieved_sources,
                    output_text=res.termination_reason,
                    latency_s=round(time.monotonic() - t0, 4),
                )

            # MODE_SIMULATION_PREVIEW — strictly isolated, simulated=True, verified=False.
            import tempfile

            with tempfile.TemporaryDirectory() as sim_tmp:
                wm = WorldModel(db_path=Path(sim_tmp) / "sim_wm.db")
                sw = ShadowWorld.from_world_model(wm)
                ev = sw.simulate_plan(SimulatedPlan(
                    plan_id=f"sim_{rid}",
                    name=task[:80],
                    actions=[SimulatedAction("a1", "system_info", task[:80], effects={"preview.completed": True})],
                ))
            return LiveTestRecord(
                record_id=rid,
                task_description=task,
                timestamp=_now_iso(),
                execution_mode=mode,
                final_status=STATUS_COMPLETED_UNVERIFIED,
                verification_status="simulation_only_unverified",
                strategy="shadow_world_preview",
                model_provider="shadow_world_local",
                output_text=f"Simulated preview only (simulated={ev.simulated}, verified={ev.verified}, feasible={ev.feasible}). No real action executed.",
                latency_s=round(time.monotonic() - t0, 4),
            )
        except Exception as exc:
            return LiveTestRecord(
                record_id=rid,
                task_description=task,
                timestamp=_now_iso(),
                execution_mode=mode,
                final_status=STATUS_FAILED,
                verification_status="error",
                model_provider=provider_label,
                errors=[str(exc)],
                latency_s=round(time.monotonic() - t0, 4),
            )

    def approve_and_resume(self, approval_id: str, *, browser_opener=None) -> LiveTestRecord:
        """Consume a single-use approval and execute ONLY its bound action/target."""
        with self._lock:
            entry = self._pending_approvals.pop(approval_id, None)
        if entry is None:
            return LiveTestRecord(
                record_id=f"lt_{uuid.uuid4().hex[:8]}",
                task_description="",
                timestamp=_now_iso(),
                execution_mode="approval_resume",
                final_status=STATUS_BLOCKED,
                verification_status="approval_required",
                errors=["Approval token is missing, expired, or already used. Every action requires fresh approval."],
            )
        pending, action = entry
        t0 = time.monotonic()
        raw = execute_parsed_local_action(action, approved=True, browser_opener=browser_opener)
        st = raw.get("status", "failed")
        verified = bool(raw.get("verified", False))
        if st in ("completed_verified", "no_results") and verified:
            final_st = STATUS_COMPLETED_VERIFIED
            ver_st = "independently_verified" if st == "completed_verified" else "no_results_verified"
        elif st in ("completed_unverified", "draft_ready_unverified"):
            final_st = STATUS_COMPLETED_UNVERIFIED
            ver_st = "launched_unverified" if st == "completed_unverified" else "draft_ready_unverified"
        elif st in ("send_approval_required", "blocked_whatsapp_policy", "blocked_policy"):
            final_st = STATUS_BLOCKED
            ver_st = st
        elif st == "partial":
            final_st = STATUS_PARTIALLY_COMPLETED
            ver_st = "partial"
        elif st == "blocked_exists":
            final_st = STATUS_BLOCKED
            ver_st = "overwrite_blocked"
        else:
            final_st = STATUS_FAILED
            ver_st = st
        tool_name = str(raw.get("tool", ""))
        return LiveTestRecord(
            record_id=pending.record_id,
            task_description=pending.task_description,
            timestamp=_now_iso(),
            execution_mode=pending.execution_mode,
            final_status=final_st,
            verification_status=ver_st,
            strategy=f"approved_exec:{action.kind}",
            model_provider="local_os",
            tools_invoked=[tool_name] if tool_name else [],
            output_text=str(raw.get("output") or raw.get("error") or ""),
            errors=[str(raw["error"])] if raw.get("error") else [],
            latency_s=round(time.monotonic() - t0, 4),
            trace=[{"event": "approved_by_user", "approval_id": approval_id, "target": action.target, "kind": action.kind}],
        )

    def deny_pending_approval(self, approval_id: str) -> LiveTestRecord:
        """Consume and deny a pending approval without executing any tool."""
        with self._lock:
            entry = self._pending_approvals.pop(approval_id, None)
        if entry is None:
            return LiveTestRecord(
                record_id=f"lt_{uuid.uuid4().hex[:8]}",
                task_description="",
                timestamp=_now_iso(),
                execution_mode="approval_resume",
                final_status=STATUS_BLOCKED,
                verification_status="denied_by_user",
                output_text="No matching pending approval (already handled or expired).",
            )
        pending, action = entry
        return LiveTestRecord(
            record_id=pending.record_id,
            task_description=pending.task_description,
            timestamp=_now_iso(),
            execution_mode=pending.execution_mode,
            final_status=STATUS_BLOCKED,
            verification_status="denied_by_user",
            strategy=f"denied:{action.kind}",
            model_provider="local_os",
            output_text=f"Denied by user. Action '{action.kind}' on '{action.target}' was NOT executed.",
            trace=[{"event": "denied_by_user", "approval_id": approval_id, "target": action.target}],
        )

    def save_record(self, record: LiveTestRecord, *, observed_outcome: str = "", user_notes: str = "") -> LiveTestRecord:
        record.observed_outcome = observed_outcome
        record.user_notes = user_notes
        with self._lock:
            self._records.append(record)
            self._persist()
        return record

    def list_records(self) -> List[LiveTestRecord]:
        with self._lock:
            return list(self._records)

    def export_json(self, output_path: Path) -> Path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps([r.to_dict() for r in self.list_records()], indent=2), encoding="utf-8")
        return out

    def export_markdown(self, output_path: Path) -> Path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        lines = ["# AETHRON Live User Testing Session", ""]
        for r in self.list_records():
            lines.extend([
                f"## {r.record_id} — {r.final_status} ({r.execution_mode})",
                f"- **Timestamp:** `{r.timestamp}`",
                f"- **Task:** {r.task_description}",
                f"- **Verification:** `{r.verification_status}` | **Strategy:** `{r.strategy}` | **Latency:** `{r.latency_s}s`",
                f"- **Model/Provider:** `{r.model_provider}`",
                f"- **Observed outcome:** {r.observed_outcome or '—'}",
                f"- **User notes:** {r.user_notes or '—'}",
                "",
            ])
        out.write_text("\n".join(lines), encoding="utf-8")
        return out
