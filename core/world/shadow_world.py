"""Shadow World v1: Bounded Scenario Simulation for AETHRON (Phase 4.9).

Uses a pure deep-copied :meth:`WorldModel.snapshot` to simulate proposed
action sequences, check preconditions, estimate risks/reversibility, compare
alternative plans, and surface unknowns — strictly WITHOUT mutating real
SQLite databases, files, or executing real actions.

Hard invariants:
- ``simulated = True`` and ``verified = False`` on every simulated outcome.
- Prohibited actions (SafetyPolicy Level 4) fail simulation immediately.
- Modifying/consequential actions are flagged ``requires_approval=True``.
- Real execution ALWAYS requires going through SafetyPolicy and SkillRegistry.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set

from core.intelligence.goals import (
    AUTONOMY_APPROVAL,
    AUTONOMY_PROHIBITED,
    classify_autonomy,
)
from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy


@dataclass
class SimulatedAction:
    """Declarative action step evaluated inside the Shadow World."""

    action_id: str
    skill_name: str
    description: str = ""
    preconditions: Dict[str, Any] = field(default_factory=dict)  # "entity.key": expected_value
    effects: Dict[str, Any] = field(default_factory=dict)        # "entity.key": new_value
    required_resources: List[str] = field(default_factory=list)
    possible_failures: List[str] = field(default_factory=list)
    reversible: bool = True
    assumptions: List[str] = field(default_factory=list)
    confidence: float = 0.7


@dataclass
class SimulatedPlan:
    """Named candidate sequence of simulated actions."""

    plan_id: str
    name: str
    actions: List[SimulatedAction]


@dataclass
class StepSimulation:
    """Outcome of simulating a single action step."""

    action_id: str
    skill_name: str
    feasible: bool
    autonomy_level: int
    requires_approval: bool
    reversible: bool
    risk_score: float
    unmet_preconditions: List[str] = field(default_factory=list)
    missing_resources: List[str] = field(default_factory=list)
    possible_failures: List[str] = field(default_factory=list)
    assumptions: List[str] = field(default_factory=list)
    reason: str = ""


@dataclass
class PlanEvaluation:
    """Complete isolated evaluation of a single candidate plan."""

    plan_id: str
    name: str
    feasible: bool
    simulated: bool = True
    verified: bool = False  # Hard invariant: simulations are never real-world verified.
    total_risk: float = 0.0
    confidence: float = 0.0
    requires_approval: bool = False
    unknowns: List[str] = field(default_factory=list)
    assumptions: List[str] = field(default_factory=list)
    steps: List[StepSimulation] = field(default_factory=list)
    predicted_state: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SimulationReport:
    """Comparative report across one or more simulated plans."""

    selected_plan_id: Optional[str]
    selected_plan_name: Optional[str]
    evaluations: List[PlanEvaluation]
    rejected_reasons: Dict[str, str] = field(default_factory=dict)
    risks: List[str] = field(default_factory=list)
    unknowns: List[str] = field(default_factory=list)
    simulated: bool = True
    verified: bool = False

    def to_summary(self) -> str:
        if not self.selected_plan_id:
            return "Simulation report: no feasible plan found (all candidates blocked or prohibited)."
        lines = [
            f"Simulation report [SIMULATED / UNVERIFIED]: selected '{self.selected_plan_name}' ({self.selected_plan_id})."
        ]
        for pid, reason in self.rejected_reasons.items():
            lines.append(f"- Rejected {pid}: {reason}")
        if self.risks:
            lines.append("Risks: " + "; ".join(self.risks[:5]))
        if self.unknowns:
            lines.append("Unknowns: " + "; ".join(self.unknowns[:5]))
        return "\n".join(lines)


class ShadowWorld:
    """Isolated, provider-independent scenario simulator over a World Model snapshot."""

    def __init__(
        self,
        initial_snapshot: Optional[Dict[str, Any]] = None,
        *,
        safety: Optional[SafetyPolicy] = None,
        available_resources: Optional[Set[str]] = None,
        registered_skills: Optional[Set[str]] = None,
    ) -> None:
        self._base_snapshot = copy.deepcopy(initial_snapshot or {"entities": [], "relationships": [], "facts": []})
        self.safety = safety or DEFAULT_SAFETY_POLICY
        self.available_resources = set(available_resources or [])
        self.registered_skills = registered_skills

    @classmethod
    def from_world_model(
        cls,
        world_model: Any,
        *,
        safety: Optional[SafetyPolicy] = None,
        available_resources: Optional[Set[str]] = None,
        registered_skills: Optional[Set[str]] = None,
    ) -> "ShadowWorld":
        snap = world_model.snapshot() if world_model is not None else {}
        return cls(
            snap,
            safety=safety,
            available_resources=available_resources,
            registered_skills=registered_skills,
        )

    def _build_state_map(self, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        state: Dict[str, Any] = {}
        for fact in snapshot.get("facts", []):
            if fact.get("status") == "active":
                key = f"{fact.get('entity_name', '').lower()}.{fact.get('key', '').lower()}"
                state[key] = fact.get("value")
        return state

    def simulate_plan(self, plan: SimulatedPlan) -> PlanEvaluation:
        """Evaluate ``plan`` in complete isolation from the base snapshot."""
        working_state = self._build_state_map(copy.deepcopy(self._base_snapshot))
        steps: List[StepSimulation] = []
        unknowns: List[str] = []
        all_assumptions: List[str] = []
        total_risk = 0.0
        any_approval = False
        feasible = True
        conf_product = 1.0

        for act in plan.actions:
            autonomy = classify_autonomy(
                act.skill_name,
                safety=self.safety,
                registered_skills=self.registered_skills,
            )
            unmet: List[str] = []
            for pkey, expected in act.preconditions.items():
                norm_k = pkey.lower()
                if norm_k not in working_state:
                    unmet.append(f"{pkey} (unknown)")
                    unknowns.append(f"Precondition '{pkey}' is unknown in current World Model.")
                elif str(working_state[norm_k]) != str(expected):
                    unmet.append(f"{pkey} (expected={expected!r}, actual={working_state[norm_k]!r})")

            missing_res = [
                r for r in act.required_resources
                if self.available_resources and r not in self.available_resources
            ]
            if missing_res:
                unknowns.append(f"Missing resource(s) for '{act.action_id}': {missing_res}")

            req_approval = autonomy.level == AUTONOMY_APPROVAL
            if req_approval:
                any_approval = True

            step_risk = 0.1
            if not act.reversible:
                step_risk += 0.35
            if req_approval:
                step_risk += 0.3
            if unmet:
                step_risk += 0.25
            if missing_res:
                step_risk += 0.25
            step_risk = min(1.0, round(step_risk, 3))

            step_feasible = True
            reason = "Simulated cleanly."
            if autonomy.level == AUTONOMY_PROHIBITED:
                step_feasible = False
                step_risk = 1.0
                reason = f"Prohibited or unregistered action: {autonomy.reason}"
            elif unmet or missing_res:
                step_feasible = False
                reason = "Unmet precondition(s) or missing resource(s)."

            if not step_feasible:
                feasible = False
            else:
                for ekey, val in act.effects.items():
                    working_state[ekey.lower()] = val

            total_risk += step_risk
            conf_product *= max(0.1, min(float(act.confidence), 1.0))
            all_assumptions.extend(act.assumptions)
            steps.append(StepSimulation(
                action_id=act.action_id,
                skill_name=act.skill_name,
                feasible=step_feasible,
                autonomy_level=autonomy.level,
                requires_approval=req_approval,
                reversible=act.reversible,
                risk_score=step_risk,
                unmet_preconditions=unmet,
                missing_resources=missing_res,
                possible_failures=list(act.possible_failures),
                assumptions=list(act.assumptions),
                reason=reason,
            ))

        return PlanEvaluation(
            plan_id=plan.plan_id,
            name=plan.name,
            feasible=feasible,
            simulated=True,
            verified=False,  # Simulations are never real-world verified.
            total_risk=round(total_risk, 3),
            confidence=round(conf_product if plan.actions else 0.0, 3),
            requires_approval=any_approval,
            unknowns=unknowns,
            assumptions=all_assumptions,
            steps=steps,
            predicted_state=working_state,
        )

    def compare_plans(self, plans: Sequence[SimulatedPlan]) -> SimulationReport:
        """Simulate multiple candidate plans independently and pick the best feasible one."""
        evals = [self.simulate_plan(p) for p in plans]
        feasible_evals = [e for e in evals if e.feasible]
        rejected: Dict[str, str] = {}
        risks: List[str] = []
        unknowns: List[str] = []

        for ev in evals:
            unknowns.extend(ev.unknowns)
            if not ev.feasible:
                bad_steps = [f"{s.action_id}: {s.reason}" for s in ev.steps if not s.feasible]
                rejected[ev.plan_id] = "; ".join(bad_steps) or "Infeasible"
            if ev.total_risk >= 0.5:
                risks.append(f"Plan '{ev.plan_id}' carries elevated risk ({ev.total_risk}).")
            if ev.requires_approval:
                risks.append(f"Plan '{ev.plan_id}' requires explicit user approval.")

        selected: Optional[PlanEvaluation] = None
        if feasible_evals:
            feasible_evals.sort(key=lambda e: (e.total_risk, len(e.unknowns), -e.confidence))
            selected = feasible_evals[0]
            for other in feasible_evals[1:]:
                rejected[other.plan_id] = (
                    f"Higher risk ({other.total_risk} vs {selected.total_risk}) "
                    f"or lower confidence ({other.confidence} vs {selected.confidence})."
                )

        return SimulationReport(
            selected_plan_id=selected.plan_id if selected else None,
            selected_plan_name=selected.name if selected else None,
            evaluations=evals,
            rejected_reasons=rejected,
            risks=risks,
            unknowns=unknowns,
            simulated=True,
            verified=False,
        )
