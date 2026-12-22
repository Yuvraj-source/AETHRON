"""Integrated Cognitive Loop for AETHRON (Phase 5.5).

Connects existing AETHRON cognitive capabilities into a single bounded,
inspectable cycle without duplicating ``WorldModel``, ``AgentCoordinator``,
``ObservationPlan``, ``VerificationEngine``, or ``RecoveryController``.

Conceptual flow:
    Goal Intake -> Goal Interpretation -> World Model Snapshot
    -> Knowledge Gap Detection -> Observation / Evidence Planning
    -> Capability & Permission Check -> (Optional) Shadow World Simulation
    -> Evidence Acquisition -> Evidence Evaluation -> World Model Update
    -> Goal Reassessment -> Strategy Selection -> Execution -> Verification
    -> Bounded Recovery -> Outcome Recording -> Honest Final Status

Design invariants:
- Never forces camera or active perception when a goal has no relevant gap.
- Never treats model output or simulated outcomes as real-world verified facts.
- Shadow World results are strictly labeled ``simulated=True, verified=False``.
- Preserves conflicting facts in ``WorldModel`` rather than overwriting.
- Bounded by cycle count, observation attempts, recovery attempts, repeat
  prevention, timeout, and cooperative user cancellation.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid

_logger = logging.getLogger(__name__)
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from core.intelligence.goals import (
    AUTONOMY_APPROVAL,
    AUTONOMY_PROHIBITED,
    GoalSpec,
    interpret_goal,
)
from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy
from core.intelligence.verification import (
    EVIDENCE_UNVERIFIED,
    OutcomeLearner,
    OutcomeSignal,
    RecoveryController,
    VerificationEngine,
)
from core.world.active_perception import (
    EV_AMBIGUOUS,
    EV_CONTRADICTS,
    EV_NEW_INFO,
    EV_SUPPORTS,
    EV_UNRESOLVED,
    EvidenceEvaluation,
    KnowledgeGap,
    ObservationPlan,
    detect_knowledge_gaps,
    evaluate_evidence_for_gap,
    plan_observation_for_gap,
    simulate_observation_plan,
)

# Canonical final outcomes for the integrated cognitive loop.
OUTCOME_COMPLETED_VERIFIED = "completed_verified"
OUTCOME_COMPLETED_UNVERIFIED = "completed_unverified"
OUTCOME_PARTIALLY_COMPLETED = "partially_completed"
OUTCOME_BLOCKED_MISSING_INFO = "blocked_missing_info"
OUTCOME_BLOCKED_CAPABILITY = "blocked_capability"
OUTCOME_APPROVAL_REQUIRED = "approval_required"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_LIMIT_EXHAUSTED = "limit_exhausted"
OUTCOME_FAILED = "failed"


@dataclass
class CognitiveCycleLimits:
    """Hard bounds preventing runaway loops and repeated actions."""

    max_cycles: int = 3
    max_observations: int = 2
    max_recoveries: int = 2
    max_repeated_actions: int = 1
    timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        self.max_cycles = max(1, int(self.max_cycles))
        self.max_observations = max(0, int(self.max_observations))
        self.max_recoveries = max(0, int(self.max_recoveries))
        self.max_repeated_actions = max(1, int(self.max_repeated_actions))
        self.timeout_seconds = max(0.05, float(self.timeout_seconds))


@dataclass
class CognitiveCycleRecord:
    """Structured, inspectable trace of one integrated cognitive loop run."""

    cycle_id: str
    goal_id: str
    original_goal: str
    stage: str = "intake"
    snapshot_entity_count: int = 0
    snapshot_fact_count: int = 0
    known_facts: List[Dict[str, Any]] = field(default_factory=list)
    knowledge_gaps: List[Dict[str, Any]] = field(default_factory=list)
    selected_strategy: str = "direct"
    observation_plan: Optional[Dict[str, Any]] = None
    capability_check: Dict[str, Any] = field(default_factory=dict)
    simulation: Optional[Dict[str, Any]] = None
    evidence_acquired: List[Dict[str, Any]] = field(default_factory=list)
    evidence_evaluation: List[Dict[str, Any]] = field(default_factory=list)
    world_model_updates: List[Dict[str, Any]] = field(default_factory=list)
    verification_status: str = "unverified"
    verified: bool = False
    decision_reason: str = ""
    cycle_count: int = 0
    observation_attempts: int = 0
    recovery_attempts: int = 0
    transitions: List[Dict[str, Any]] = field(default_factory=list)
    final_outcome: str = OUTCOME_FAILED
    summary: str = ""
    limitations: List[str] = field(default_factory=list)
    agent_outcome: Optional[Dict[str, Any]] = None
    experience_advice: Optional[Dict[str, Any]] = None
    strategy_selection_detail: Optional[Dict[str, Any]] = None
    strategy_switches: List[Dict[str, Any]] = field(default_factory=list)
    prediction_record: Optional[Dict[str, Any]] = None
    prediction_error: Optional[Dict[str, Any]] = None
    pel_lessons_used: List[str] = field(default_factory=list)
    pel_contradictions: List[str] = field(default_factory=list)
    pel_candidate_lesson: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cycle_id": self.cycle_id,
            "goal_id": self.goal_id,
            "original_goal": self.original_goal,
            "stage": self.stage,
            "snapshot_entity_count": self.snapshot_entity_count,
            "snapshot_fact_count": self.snapshot_fact_count,
            "known_facts": list(self.known_facts),
            "knowledge_gaps": list(self.knowledge_gaps),
            "selected_strategy": self.selected_strategy,
            "observation_plan": dict(self.observation_plan) if self.observation_plan else None,
            "capability_check": dict(self.capability_check),
            "simulation": dict(self.simulation) if self.simulation else None,
            "evidence_acquired": list(self.evidence_acquired),
            "evidence_evaluation": list(self.evidence_evaluation),
            "world_model_updates": list(self.world_model_updates),
            "verification_status": self.verification_status,
            "verified": self.verified,
            "decision_reason": self.decision_reason,
            "cycle_count": self.cycle_count,
            "observation_attempts": self.observation_attempts,
            "recovery_attempts": self.recovery_attempts,
            "transitions": list(self.transitions),
            "final_outcome": self.final_outcome,
            "summary": self.summary,
            "limitations": list(self.limitations),
            "agent_outcome": dict(self.agent_outcome) if self.agent_outcome else None,
            "experience_advice": dict(self.experience_advice) if self.experience_advice else None,
            "strategy_selection_detail": dict(self.strategy_selection_detail) if self.strategy_selection_detail else None,
            "strategy_switches": list(self.strategy_switches),
            "prediction_record": dict(self.prediction_record) if self.prediction_record else None,
            "prediction_error": dict(self.prediction_error) if self.prediction_error else None,
            "pel_lessons_used": list(self.pel_lessons_used),
            "pel_contradictions": list(self.pel_contradictions),
            "pel_candidate_lesson": dict(self.pel_candidate_lesson) if self.pel_candidate_lesson else None,
        }


class IntegratedCognitiveLoop:
    """Bounded orchestrator uniting AETHRON's existing cognitive modules."""

    def __init__(
        self,
        *,
        world_model: Optional[Any] = None,
        safety: Optional[SafetyPolicy] = None,
        agent_coordinator: Optional[Any] = None,
        verifier: Optional[VerificationEngine] = None,
        recovery_controller: Optional[RecoveryController] = None,
        outcome_learner: Optional[OutcomeLearner] = None,
        experience_store: Optional[Any] = None,
        strategy_selector_engine: Optional[Any] = None,
        max_strategy_switches: int = 2,
        prediction_error_store: Optional[Any] = None,
        pel_include_simulated: bool = True,
        pel_min_confidence: float = 0.25,
        causal_store: Optional[Any] = None,
        capabilities: Optional[Dict[str, Any]] = None,
        limits: Optional[CognitiveCycleLimits] = None,
    ) -> None:
        self.world_model = world_model
        self.safety = safety or DEFAULT_SAFETY_POLICY
        self.agent_coordinator = agent_coordinator
        self.verifier = verifier or VerificationEngine()
        self.recovery_controller = recovery_controller or RecoveryController(max_attempts=2)
        self.outcome_learner = outcome_learner
        self.experience_store = experience_store
        self.strategy_selector_engine = strategy_selector_engine
        self.max_strategy_switches = max(0, int(max_strategy_switches))
        self.prediction_error_store = prediction_error_store
        self.pel_include_simulated = bool(pel_include_simulated)
        self.pel_min_confidence = float(pel_min_confidence)
        self.causal_store = causal_store
        self.capabilities = dict(capabilities or {})
        self.limits = limits or CognitiveCycleLimits()
        self._cancel_event = threading.Event()
        self._history: List[CognitiveCycleRecord] = []
        self._last_goal_type: str = "general"
        self._active_prediction: Optional[Any] = None

    def cancel(self) -> None:
        """Signal cooperative cancellation for the active cognitive cycle."""
        self._cancel_event.set()
        if self.agent_coordinator is not None and hasattr(self.agent_coordinator, "cancel"):
            try:
                self.agent_coordinator.cancel()
            except Exception as exc:
                _logger.debug("agent_coordinator.cancel() failed: %s", exc)

    def reset_cancellation(self) -> None:
        self._cancel_event.clear()
        if self.agent_coordinator is not None and hasattr(self.agent_coordinator, "reset_cancellation"):
            try:
                self.agent_coordinator.reset_cancellation()
            except Exception as exc:
                _logger.debug("agent_coordinator.reset_cancellation() failed: %s", exc)

    def get_history(self, limit: int = 10) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit), 50))
        return [r.to_dict() for r in self._history[-limit:]]

    @staticmethod
    def _transition(rec: CognitiveCycleRecord, stage: str, reason: str) -> None:
        rec.stage = stage
        rec.decision_reason = reason
        rec.transitions.append({
            "cycle": rec.cycle_count,
            "stage": stage,
            "reason": reason,
        })

    @staticmethod
    def _attempt_sig(gap: KnowledgeGap) -> str:
        return f"{gap.entity_name.lower()}::{gap.related_key or gap.gap_type}"

    def _record_outcome(self, strategy: str, succeeded: bool, verified: bool, note: str) -> None:
        if self.outcome_learner is None:
            return
        try:
            self.outcome_learner.record(
                OutcomeSignal(
                    strategy=strategy,
                    provider="cognitive_loop",
                    succeeded=succeeded,
                    verified=verified,
                    note=note,
                )
            )
        except Exception as exc:
            _logger.debug("OutcomeLearner.record() failed for strategy=%s: %s", strategy, exc)

    def _default_strategy(
        self,
        goal_spec: GoalSpec,
        gaps: List[KnowledgeGap],
        evidence_history: List[Dict[str, Any]],
    ) -> str:
        if any(e.get("outcome") == EV_CONTRADICTS for e in evidence_history):
            return "reassess_with_conflict"
        if gaps:
            return "gather_evidence"
        if goal_spec.goal_type in ("multi_step_goal", "research"):
            return "delegate_coordinator"
        return "direct_execute"

    def run(
        self,
        user_goal: str,
        *,
        goal_entities: Optional[Sequence[str]] = None,
        expected_attributes: Optional[Dict[str, Sequence[str]]] = None,
        required_relationships: Optional[Sequence[Tuple[str, str, str]]] = None,
        evidence_provider: Optional[Callable[[KnowledgeGap, ObservationPlan], Dict[str, Any]]] = None,
        executor_fn: Optional[Callable[[GoalSpec, Dict[str, Any]], Dict[str, Any]]] = None,
        strategy_selector: Optional[Callable[[GoalSpec, List[KnowledgeGap], List[Dict[str, Any]]], str]] = None,
        use_shadow_world: bool = False,
        use_agent_coordinator: bool = False,
        permission_granted: bool = False,
        capabilities: Optional[Dict[str, Any]] = None,
        skill_task: Optional[Any] = None,
        parallel: bool = False,
        goal_id: Optional[str] = None,
        limits: Optional[CognitiveCycleLimits] = None,
    ) -> CognitiveCycleRecord:
        """Execute one bounded, traceable integrated cognitive loop."""
        lim = limits or self.limits
        caps = dict(self.capabilities)
        if capabilities:
            caps.update(capabilities)

        cycle_id = f"cog_{uuid.uuid4().hex[:10]}"
        gid = goal_id or f"goal_{uuid.uuid4().hex[:8]}"
        self._active_prediction = None
        rec = CognitiveCycleRecord(
            cycle_id=cycle_id,
            goal_id=gid,
            original_goal=(user_goal or "").strip(),
        )
        start_time = time.monotonic()

        self._transition(rec, "goal_intake", "Received user goal for integrated cognitive processing.")

        # 1. Cooperative cancellation check before starting.
        if self._cancel_event.is_set():
            return self._finish(
                rec, OUTCOME_CANCELLED, "Cancelled before execution started.",
                verified=False, v_status="cancelled",
            )

        # 2. Goal Interpretation.
        goal_spec = interpret_goal(
            user_goal,
            available_skills=caps.get("available_skills"),
            vision_available=bool(caps.get("vision_available", False)),
            camera_available=bool(caps.get("camera_available", False)),
            interactive_browser_available=bool(caps.get("interactive_browser_available", False)),
        )
        self._last_goal_type = goal_spec.goal_type
        self._transition(
            rec,
            "goal_interpretation",
            f"Interpreted goal_type={goal_spec.goal_type}, autonomy={goal_spec.autonomy_level}, planning_status={goal_spec.planning_status}.",
        )

        if goal_spec.planning_status == "blocked_missing_capability":
            rec.limitations.extend(f"Unavailable capability: {c}" for c in goal_spec.unavailable_capabilities)
            return self._finish(
                rec, OUTCOME_BLOCKED_CAPABILITY,
                f"Blocked: missing required capability ({', '.join(goal_spec.unavailable_capabilities)}).",
                verified=False, v_status="blocked_capability",
            )
        if goal_spec.autonomy_level == AUTONOMY_PROHIBITED:
            return self._finish(
                rec, OUTCOME_BLOCKED_CAPABILITY,
                "Goal prohibited by safety policy.",
                verified=False, v_status="prohibited",
            )
        if goal_spec.autonomy_level == AUTONOMY_APPROVAL and not permission_granted:
            return self._finish(
                rec, OUTCOME_APPROVAL_REQUIRED,
                "Explicit user approval is required before executing this goal.",
                verified=False, v_status="approval_required",
            )
        if goal_spec.planning_status == "needs_clarification":
            return self._finish(
                rec, OUTCOME_BLOCKED_MISSING_INFO,
                "Goal requires clarification before planning or execution.",
                verified=False, v_status="needs_info",
            )

        attempt_counts: Dict[str, int] = {}
        already_attempted: Set[str] = set()
        evidence_history: List[Dict[str, Any]] = []
        unresolved_contradiction = False
        has_gap_requirements = bool(expected_attributes or required_relationships or goal_entities)

        # 3. Bounded cognitive cycle.
        while rec.cycle_count < lim.max_cycles:
            if self._cancel_event.is_set():
                return self._finish(
                    rec, OUTCOME_CANCELLED, "Cancelled by user during cognitive cycle.",
                    verified=False, v_status="cancelled",
                )
            if (time.monotonic() - start_time) > lim.timeout_seconds:
                rec.limitations.append(f"Timeout reached ({lim.timeout_seconds:.2f}s).")
                return self._finish(
                    rec, OUTCOME_LIMIT_EXHAUSTED, "Cognitive cycle timeout exceeded.",
                    verified=False, v_status="timeout",
                )

            rec.cycle_count += 1

            # 3a. World Model Snapshot.
            if self.world_model is not None:
                snap = self.world_model.snapshot()
                ents = snap.get("entities") or []
                facts = snap.get("facts") or []
                rec.snapshot_entity_count = len(ents)
                rec.snapshot_fact_count = len(facts)
                rec.known_facts = [
                    {
                        "entity": f.get("entity_name"),
                        "key": f.get("key"),
                        "value": f.get("value"),
                        "confidence": f.get("confidence"),
                        "verified": f.get("verified"),
                        "status": f.get("status"),
                    }
                    for f in facts[:20]
                ]
                self._transition(
                    rec, "world_snapshot",
                    f"Captured World Model snapshot ({rec.snapshot_entity_count} entities, {rec.snapshot_fact_count} facts).",
                )
            else:
                self._transition(rec, "world_snapshot", "No World Model attached; proceeding without persistent state snapshot.")

            # 3b. Knowledge Gap Detection (only if a World Model is attached).
            gaps: List[KnowledgeGap] = []
            if self.world_model is not None and (has_gap_requirements or self.world_model.get_conflicts()):
                gaps = detect_knowledge_gaps(
                    self.world_model,
                    expected_attributes=expected_attributes,
                    required_relationships=required_relationships,
                    goal_entities=goal_entities,
                )
            rec.knowledge_gaps = [g.to_dict() for g in gaps]
            self._transition(
                rec, "gap_detection",
                f"Detected {len(gaps)} knowledge gap(s)." if gaps else "No blocking knowledge gaps detected.",
            )

            # 3c. Decide whether to observe/gather evidence.
            if gaps and not unresolved_contradiction:
                top_gap = gaps[0]
                sig = self._attempt_sig(top_gap)
                obs_plan = plan_observation_for_gap(
                    top_gap,
                    capabilities=caps,
                    already_attempted=already_attempted,
                )
                rec.observation_plan = obs_plan.to_dict()
                self._transition(
                    rec, "observation_planning",
                    f"Planned observation method='{obs_plan.method}' for gap '{top_gap.entity_name}.{top_gap.related_key or top_gap.gap_type}'.",
                )

                # Optional Shadow World simulation (strictly labeled).
                if use_shadow_world:
                    sim = simulate_observation_plan(obs_plan)
                    sim["simulated"] = True
                    sim["verified"] = False
                    rec.simulation = sim
                    self._transition(
                        rec, "shadow_simulation",
                        "Simulated observation outcomes in Shadow World (simulated=True, verified=False).",
                    )

                # Repeat-action prevention.
                if obs_plan.method == "skip_already_attempted" or attempt_counts.get(sig, 0) >= lim.max_repeated_actions:
                    rec.limitations.append(f"Prevented repeated observation for '{sig}'.")
                    self._transition(
                        rec, "repeat_prevented",
                        f"Skipped repeated observation for '{sig}'.",
                    )
                    return self._finish(
                        rec, OUTCOME_BLOCKED_MISSING_INFO,
                        f"Blocked: uncertainty persists for '{top_gap.entity_name}.{top_gap.related_key or top_gap.gap_type}' and repeated observation was prevented.",
                        verified=False, v_status="unresolved",
                    )

                # Observation budget check.
                if rec.observation_attempts >= lim.max_observations:
                    rec.limitations.append(f"Observation attempt limit ({lim.max_observations}) reached.")
                    return self._finish(
                        rec, OUTCOME_LIMIT_EXHAUSTED,
                        f"Observation limit ({lim.max_observations}) reached with unresolved gaps.",
                        verified=False, v_status="limit_exhausted",
                    )

                # Capability & permission check.
                cap_ok = obs_plan.available
                perm_ok = (not obs_plan.requires_permission) or permission_granted
                rec.capability_check = {
                    "method": obs_plan.method,
                    "available": cap_ok,
                    "requires_permission": obs_plan.requires_permission,
                    "permission_granted": perm_ok,
                }
                self._transition(
                    rec, "capability_permission_check",
                    f"Capability available={cap_ok}, requires_permission={obs_plan.requires_permission}, permission_granted={perm_ok}.",
                )

                if not cap_ok:
                    return self._finish(
                        rec, OUTCOME_BLOCKED_CAPABILITY,
                        f"Required observation method '{obs_plan.method}' is unavailable.",
                        verified=False, v_status="blocked_capability",
                    )
                if not perm_ok:
                    return self._finish(
                        rec, OUTCOME_APPROVAL_REQUIRED,
                        f"Permission required before '{obs_plan.method}' observation.",
                        verified=False, v_status="approval_required",
                    )

                # If no evidence provider is wired, honestly report missing information.
                if evidence_provider is None:
                    return self._finish(
                        rec, OUTCOME_BLOCKED_MISSING_INFO,
                        f"Blocked by missing information: {obs_plan.question}",
                        verified=False, v_status="needs_info",
                    )

                # Evidence Acquisition.
                attempt_counts[sig] = attempt_counts.get(sig, 0) + 1
                if attempt_counts[sig] >= lim.max_repeated_actions:
                    already_attempted.add(sig)
                rec.observation_attempts += 1

                if self._cancel_event.is_set():
                    return self._finish(
                        rec, OUTCOME_CANCELLED, "Cancelled before evidence acquisition.",
                        verified=False, v_status="cancelled",
                    )

                try:
                    raw_ev = evidence_provider(top_gap, obs_plan) or {}
                except Exception as exc:
                    raw_ev = {"status": "error", "error": str(exc)}

                ev_status = str(raw_ev.get("status", "ok"))
                ev_value = raw_ev.get("value")
                ev_expected = raw_ev.get("expected_value")
                ev_conf = raw_ev.get("confidence")
                ev_verified = bool(raw_ev.get("verified", False))
                ev_source = str(raw_ev.get("source", obs_plan.method))

                rec.evidence_acquired.append({
                    "gap_id": top_gap.gap_id,
                    "method": obs_plan.method,
                    "status": ev_status,
                    "value": ev_value,
                    "confidence": ev_conf,
                    "verified": ev_verified,
                    "source": ev_source,
                })
                self._transition(
                    rec, "evidence_acquisition",
                    f"Acquired observation via '{obs_plan.method}' with status='{ev_status}'.",
                )

                # Evidence Evaluation.
                ev_eval: EvidenceEvaluation = evaluate_evidence_for_gap(
                    top_gap,
                    status=ev_status,
                    observed_value=ev_value,
                    expected_value=ev_expected,
                    confidence=ev_conf,
                    verified=ev_verified,
                )
                ev_eval_dict = {
                    "gap_id": ev_eval.gap_id,
                    "outcome": ev_eval.outcome,
                    "evidence_kind": ev_eval.evidence_kind,
                    "uncertainty_reduced": ev_eval.uncertainty_reduced,
                    "resolved": ev_eval.resolved,
                    "reason": ev_eval.reason,
                }
                rec.evidence_evaluation.append(ev_eval_dict)
                evidence_history.append(ev_eval_dict)
                self._transition(
                    rec, "evidence_evaluation",
                    f"Evidence outcome='{ev_eval.outcome}', resolved={ev_eval.resolved}, reason={ev_eval.reason}",
                )

                # Reject invalid/ambiguous evidence without mutating World Model.
                if ev_eval.outcome in (EV_AMBIGUOUS, EV_UNRESOLVED):
                    rec.limitations.append(ev_eval.reason)
                    continue

                # Update World Model safely (conflict-preserving, honest verified flag).
                if self.world_model is not None and top_gap.related_key:
                    fact_kind = "observation" if ev_eval.evidence_kind != "model_interpretation" else "assumption"
                    upd = self.world_model.record_fact(
                        top_gap.entity_name,
                        top_gap.related_key,
                        ev_value,
                        fact_kind=fact_kind,
                        source=ev_source,
                        confidence=0.8 if ev_conf is None else float(ev_conf),
                        verified=(ev_verified and fact_kind != "assumption"),
                    )
                    rec.world_model_updates.append({
                        "entity": top_gap.entity_name,
                        "key": top_gap.related_key,
                        "action": upd.get("action"),
                        "value": ev_value,
                        "verified": bool(upd.get("fact", {}).get("verified", False)),
                        "status": upd.get("fact", {}).get("status"),
                    })
                    self._transition(
                        rec, "world_model_update",
                        f"World Model update action='{upd.get('action')}' for {top_gap.entity_name}.{top_gap.related_key}.",
                    )

                if ev_eval.outcome == EV_CONTRADICTS or (
                    rec.world_model_updates and rec.world_model_updates[-1].get("action") == "conflict"
                ):
                    unresolved_contradiction = True
                    rec.limitations.append(
                        f"Contradictory evidence detected for {top_gap.entity_name}.{top_gap.related_key}; triggering reassessment."
                    )
                    self._transition(
                        rec, "goal_reassessment",
                        "Contradictory evidence preserved; reassessing strategy instead of assuming success.",
                    )
                    continue

                # Evidence reduced uncertainty; loop to re-snapshot & reassess.
                if ev_eval.outcome in (EV_SUPPORTS, EV_NEW_INFO):
                    self._transition(
                        rec, "goal_reassessment",
                        "New evidence incorporated; reassessing remaining gaps and strategy.",
                    )
                    continue

            # 3d. Strategy Selection (gaps cleared or contradiction requires reassessment).
            advice_obj = None
            if self.experience_store is not None and getattr(self.experience_store, "enabled", False):
                try:
                    advice_obj = self.experience_store.advise_strategy(
                        user_goal,
                        goal_type=goal_spec.goal_type,
                        gap_types=[g.gap_type for g in gaps],
                    )
                    rec.experience_advice = {
                        "recommended_strategy": advice_obj.recommended_strategy,
                        "avoid_strategies": list(advice_obj.avoid_strategies),
                        "warnings": list(advice_obj.warnings),
                        "confidence": advice_obj.confidence,
                        "rationale": advice_obj.rationale,
                        "override_allowed": False,
                    }
                    self._transition(
                        rec, "experience_consultation",
                        f"Consulted experience store: recommended={advice_obj.recommended_strategy}, avoid={advice_obj.avoid_strategies}.",
                    )
                except Exception:
                    advice_obj = None

            selector = strategy_selector or self._default_strategy
            chosen = selector(goal_spec, gaps, evidence_history)
            if strategy_selector is None and self.strategy_selector_engine is not None:
                try:
                    sel = self.strategy_selector_engine.select(
                        goal_spec,
                        has_gaps=bool(gaps),
                        has_conflict=unresolved_contradiction,
                        capabilities=caps,
                        experience_advice=advice_obj,
                    )
                    chosen = sel.selected_strategy.strategy_id
                    rec.strategy_selection_detail = sel.to_dict()
                except Exception as exc:
                    _logger.debug("Strategy selector failed; falling back to default strategy: %s", exc)
            elif strategy_selector is None and advice_obj is not None:
                if (
                    advice_obj.recommended_strategy
                    and advice_obj.recommended_strategy not in advice_obj.avoid_strategies
                    and not unresolved_contradiction
                    and not gaps
                ):
                    chosen = advice_obj.recommended_strategy
            rec.selected_strategy = chosen
            self._transition(
                rec, "strategy_selection",
                f"Selected strategy='{rec.selected_strategy}'.",
            )

            # 3d-bis. Phase 7.2: Retrieve PEL candidate lessons & record PRE-EXECUTION prediction.
            pel_lessons_ctx: List[Dict[str, Any]] = []
            if self.prediction_error_store is not None and getattr(self.prediction_error_store, "enabled", False):
                try:
                    from core.intelligence.prediction_error_learning import (
                        PredictionRecord,
                        retrieve_applicable_lessons,
                    )

                    loaded_lessons = self.prediction_error_store.load_candidate_lessons(limit=50)
                    pel_ret = retrieve_applicable_lessons(
                        user_goal,
                        loaded_lessons,
                        min_confidence=self.pel_min_confidence,
                        include_simulated=self.pel_include_simulated,
                    )
                    pel_lessons_ctx = pel_ret["lessons"]
                    rec.pel_lessons_used = list(pel_ret["lesson_ids"])
                    rec.pel_contradictions = list(pel_ret["contradictions"])

                    pred = PredictionRecord(
                        prediction_id=f"pred_{uuid.uuid4().hex[:8]}",
                        task_ref=rec.goal_id,
                        predicted_outcome="completed_verified",
                        predicted_state_changes=[],
                        predicted_risks=["unverified_output"] if not use_shadow_world else ["simulation_only"],
                        expected_evidence=["independent_verification"],
                        confidence=0.70 if not gaps else 0.45,
                        provenance=f"cognitive_loop:{rec.selected_strategy}",
                        simulated=bool(use_shadow_world or rec.simulation is not None),
                    )
                    self._active_prediction = pred
                    rec.prediction_record = pred.to_dict()
                    self.prediction_error_store.save_prediction(pred)
                    self._transition(
                        rec, "pre_execution_prediction",
                        f"Recorded prediction '{pred.prediction_id}' (simulated={pred.simulated}, conf={pred.confidence:.2f}) before execution.",
                    )
                except Exception as exc:
                    rec.limitations.append(f"PEL pre-execution hook skipped: {exc}")
                    self._active_prediction = None

            # 3e. Execution (Master Agent Coordinator or injected executor_fn).
            if self._cancel_event.is_set():
                return self._finish(
                    rec, OUTCOME_CANCELLED, "Cancelled before execution.",
                    verified=False, v_status="cancelled",
                )

            if use_agent_coordinator and self.agent_coordinator is not None:
                self._transition(rec, "execution", "Delegating goal through Master AgentCoordinator.")
                coord_out = self.agent_coordinator.coordinate_goal(
                    user_goal,
                    parallel=parallel,
                    skill_task=skill_task,
                    simulate=use_shadow_world,
                )
                rec.agent_outcome = {
                    "status": coord_out.status,
                    "verified": bool(coord_out.verified),
                    "summary": coord_out.summary,
                    "conflicts": list(coord_out.conflicts),
                    "review_issues": list(coord_out.review_issues),
                }
                if coord_out.status == "cancelled":
                    return self._finish(rec, OUTCOME_CANCELLED, coord_out.summary, verified=False, v_status="cancelled")
                if coord_out.status == "approval_required":
                    return self._finish(rec, OUTCOME_APPROVAL_REQUIRED, coord_out.summary, verified=False, v_status="approval_required")
                if coord_out.status == "completed_verified" and coord_out.verified:
                    return self._finish(rec, OUTCOME_COMPLETED_VERIFIED, coord_out.summary, verified=True, v_status="verified")
                if coord_out.status == "completed_unverified":
                    return self._finish(rec, OUTCOME_COMPLETED_UNVERIFIED, coord_out.summary, verified=False, v_status="unverified")
                if coord_out.status == "partial":
                    return self._finish(rec, OUTCOME_PARTIALLY_COMPLETED, coord_out.summary, verified=False, v_status="partial")
                return self._finish(rec, OUTCOME_FAILED, coord_out.summary, verified=False, v_status="failed")

            if executor_fn is None:
                if unresolved_contradiction:
                    return self._finish(
                        rec, OUTCOME_BLOCKED_MISSING_INFO,
                        "Reassessment halted: contradictory evidence remains unresolved.",
                        verified=False, v_status="conflict",
                    )
                if gaps:
                    return self._finish(
                        rec, OUTCOME_BLOCKED_MISSING_INFO,
                        "Goal remains blocked by unresolved knowledge gaps.",
                        verified=False, v_status="unresolved",
                    )
                return self._finish(
                    rec, OUTCOME_COMPLETED_UNVERIFIED,
                    f"Goal assessed cleanly with strategy '{rec.selected_strategy}' (no executor attached).",
                    verified=False, v_status="unverified",
                )

            # Execute with bounded recovery on transient failures and adaptive strategy switching.
            excluded_strategies: Set[str] = set()
            context = {
                "strategy": rec.selected_strategy,
                "known_facts": list(rec.known_facts),
                "evidence_evaluation": list(rec.evidence_evaluation),
                "unresolved_contradiction": unresolved_contradiction,
                "recovery_attempt": rec.recovery_attempts,
                "strategy_switches": 0,
                "pel_lessons": list(pel_lessons_ctx),
                "pel_contradictions": list(rec.pel_contradictions),
            }
            while True:
                if self._cancel_event.is_set():
                    return self._finish(rec, OUTCOME_CANCELLED, "Cancelled during execution.", verified=False, v_status="cancelled")
                try:
                    exec_res = executor_fn(goal_spec, context) or {}
                except Exception as exc:
                    exec_res = {"status": "failed", "transient": True, "error": str(exc)}

                status = str(exec_res.get("status", "completed"))
                is_verified = bool(exec_res.get("verified", False))
                summary = str(exec_res.get("summary") or exec_res.get("output") or "")
                err = exec_res.get("error")

                if status == "failed" and exec_res.get("transient", False) and rec.recovery_attempts < lim.max_recoveries:
                    rec.recovery_attempts += 1
                    context["recovery_attempt"] = rec.recovery_attempts
                    self._transition(
                        rec, "recovery",
                        f"Transient failure ({err or 'error'}); retry recovery {rec.recovery_attempts}/{lim.max_recoveries}.",
                    )
                    continue

                if status == "failed" and self.strategy_selector_engine is not None and len(rec.strategy_switches) < self.max_strategy_switches:
                    from core.intelligence.strategies import (
                        SWITCH_REPEATED_FAILURE,
                        SWITCH_TOOL_FAILURE,
                        propose_alternatives,
                    )
                    trigger = str(exec_res.get("switch_trigger") or (SWITCH_REPEATED_FAILURE if rec.recovery_attempts > 0 else SWITCH_TOOL_FAILURE))
                    excluded_strategies.add(rec.selected_strategy)
                    alts = propose_alternatives(
                        rec.selected_strategy,
                        trigger,
                        registry=self.strategy_selector_engine.registry,
                        capabilities=caps,
                        excluded=excluded_strategies,
                    )
                    if alts:
                        next_strat = alts[0].strategy_id
                        prev_strat = rec.selected_strategy
                        rec.strategy_switches.append({
                            "from": prev_strat,
                            "to": next_strat,
                            "trigger": trigger,
                            "reason": str(err or "Primary strategy failed."),
                        })
                        rec.selected_strategy = next_strat
                        context["strategy"] = next_strat
                        context["strategy_switches"] = len(rec.strategy_switches)
                        self._transition(
                            rec, "strategy_switch",
                            f"Switched strategy '{prev_strat}' -> '{next_strat}' (trigger={trigger}).",
                        )
                        continue

                if status == "failed":
                    return self._finish(
                        rec, OUTCOME_FAILED,
                        summary or f"Execution failed: {err or 'unknown error'}.",
                        verified=False, v_status="failed",
                    )

                # Verification gate: never report completed_verified unless verified=True and no unresolved contradiction.
                self._transition(
                    rec, "verification",
                    f"Verifying execution result (status='{status}', verified={is_verified}).",
                )
                if unresolved_contradiction:
                    return self._finish(
                        rec, OUTCOME_PARTIALLY_COMPLETED,
                        summary or "Executed after reassessment, but contradictory evidence remains unresolved.",
                        verified=False, v_status="conflict",
                    )
                if is_verified and status == "completed":
                    return self._finish(
                        rec, OUTCOME_COMPLETED_VERIFIED,
                        summary or f"Goal completed and verified using strategy '{rec.selected_strategy}'.",
                        verified=True, v_status="verified",
                    )
                if status == "partial":
                    return self._finish(
                        rec, OUTCOME_PARTIALLY_COMPLETED,
                        summary or "Goal partially completed; verification incomplete.",
                        verified=False, v_status="partial",
                    )
                return self._finish(
                    rec, OUTCOME_COMPLETED_UNVERIFIED,
                    summary or "Execution succeeded but outcome is unverified.",
                    verified=False, v_status=EVIDENCE_UNVERIFIED,
                )

        # Max cognitive cycles exhausted.
        rec.limitations.append(f"Reached maximum cognitive cycles ({lim.max_cycles}).")
        if gaps := rec.knowledge_gaps:
            return self._finish(
                rec, OUTCOME_LIMIT_EXHAUSTED,
                f"Reached cycle limit ({lim.max_cycles}) with {len(gaps)} unresolved knowledge gap(s).",
                verified=False, v_status="limit_exhausted",
            )
        return self._finish(
            rec, OUTCOME_LIMIT_EXHAUSTED,
            f"Reached cycle limit ({lim.max_cycles}) before completing verification.",
            verified=False, v_status="limit_exhausted",
        )

    def _finish(
        self,
        rec: CognitiveCycleRecord,
        outcome: str,
        summary: str,
        *,
        verified: bool,
        v_status: str,
    ) -> CognitiveCycleRecord:
        rec.final_outcome = outcome
        rec.summary = summary
        rec.verified = bool(verified and outcome == OUTCOME_COMPLETED_VERIFIED)
        rec.verification_status = v_status
        self._transition(rec, "final_outcome", f"Outcome='{outcome}' (verified={rec.verified}): {summary}")
        self._record_outcome(
            rec.selected_strategy,
            succeeded=(outcome in (OUTCOME_COMPLETED_VERIFIED, OUTCOME_COMPLETED_UNVERIFIED)),
            verified=rec.verified,
            note=outcome,
        )
        if self.experience_store is not None and getattr(self.experience_store, "enabled", False):
            try:
                self.experience_store.record_from_cycle(rec, goal_type=self._last_goal_type)
            except Exception as exc:
                _logger.warning("ExperienceStore.record_from_cycle() failed: %s", exc)
        if (
            self._active_prediction is not None
            and self.prediction_error_store is not None
            and getattr(self.prediction_error_store, "enabled", False)
        ):
            try:
                from core.intelligence.prediction_error_learning import (
                    evaluate_prediction_error,
                    generate_candidate_lesson,
                )

                obs_outcome = None if outcome == OUTCOME_CANCELLED else outcome
                p_err = evaluate_prediction_error(
                    self._active_prediction,
                    observed_outcome=obs_outcome,
                    observed_verified=rec.verified,
                    observed_simulated=bool(self._active_prediction.simulated),
                    evidence_available=(outcome != OUTCOME_CANCELLED),
                )
                rec.prediction_error = p_err.to_dict()
                self.prediction_error_store.save_error(p_err)
                cand_les = generate_candidate_lesson(
                    p_err,
                    context_tags=[self._last_goal_type, rec.selected_strategy] + rec.original_goal.lower().split()[:5],
                )
                if cand_les is not None:
                    rec.pel_candidate_lesson = cand_les.to_dict()
                    self.prediction_error_store.save_lesson(cand_les)
                if self.causal_store is not None and getattr(self.causal_store, "enabled", False) and p_err.error_type in ("unexpected_failure", "verification_mismatch"):
                    from core.intelligence.causal_reasoning import generate_alternative_hypotheses

                    ckind = "verification" if p_err.error_type == "verification_mismatch" else "tool"
                    for chyp in generate_alternative_hypotheses(rec.final_outcome, context_kind=ckind):
                        self.causal_store.save_hypothesis(chyp)
            except Exception as exc:
                rec.limitations.append(f"PEL post-execution evaluation skipped: {exc}")
            finally:
                self._active_prediction = None
        self._history.append(rec)
        if len(self._history) > 50:
            self._history = self._history[-50:]
        return rec


def format_trace_summary(record: CognitiveCycleRecord) -> str:
    """Render a compact, safe, human-readable cognitive trace summary."""
    lines = [
        f"Cycle: {record.cycle_id} | Goal: {record.original_goal}",
        f"Outcome: {record.final_outcome} (verified={record.verified}, status={record.verification_status})",
        f"Strategy: {record.selected_strategy} | Cycles: {record.cycle_count} | Recoveries: {record.recovery_attempts} | Switches: {len(record.strategy_switches)}",
    ]
    if record.strategy_selection_detail:
        alts = record.strategy_selection_detail.get("alternatives") or []
        lines.append(f"Alternatives considered: {', '.join(alts) if alts else 'none'}")
    if record.knowledge_gaps:
        lines.append(f"Knowledge gaps: {len(record.knowledge_gaps)}")
    if record.simulation:
        lines.append(f"Shadow World: simulated={record.simulation.get('simulated')}, verified={record.simulation.get('verified')}")
    if record.prediction_error:
        lines.append(f"Prediction Error: {record.prediction_error.get('error_type')} (lessons_used={len(record.pel_lessons_used)})")
    if record.strategy_switches:
        for sw in record.strategy_switches:
            lines.append(f"Switch: {sw['from']} -> {sw['to']} ({sw['trigger']})")
    if record.limitations:
        lines.append(f"Limitations: {'; '.join(record.limitations[:3])}")
    return "\n".join(lines)
