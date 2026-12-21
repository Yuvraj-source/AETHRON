"""Autonomous Strategy Improvement Experiments for AETHRON (Phase 6.7).

Detects evidence-backed weaknesses in existing strategies, formulates bounded
improvement hypotheses, designs Phase 6.6 ``ExperimentSpec`` evaluations, and
persists proposals for human review.

Design invariants:
- Never manufactures weaknesses when recorded evidence is missing or sparse.
- Never rewrites core source code, modifies SafetyPolicy, disables verification,
  changes permission boundaries, or accesses secrets.
- Never promotes a candidate automatically to production.
- Distinct statuses separate generation, validation, experiment execution,
  demonstrated improvement, review eligibility, and explicit promotion.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from core.intelligence.experiments import (
    ExperimentCase,
    ExperimentComparison,
    ExperimentRunner,
    ExperimentSpec,
    ExperimentStatus,
    ExperimentStore,
    ExperimentVariant,
)
from core.intelligence.strategies import StrategyPerformanceTracker, StrategyRegistry

# Canonical weakness patterns.
PAT_REPEATED_FAILURE = "repeated_failure"
PAT_VERIFICATION_FAILURE = "verification_failure"
PAT_HIGH_RETRIES = "high_retries"
PAT_TOOL_NO_FALLBACK = "tool_no_fallback"
PAT_MISSING_INFO = "missing_info_late"
PAT_LOW_CONFIDENCE = "low_confidence"

_FORBIDDEN_CONFIG_KEYS = frozenset({
    "bypass_safety", "disable_verification", "skip_approval",
    "modify_policy", "modify_source_code", "arbitrary_code",
})

_DIRECTION_MAP: Dict[str, Tuple[str, str]] = {
    PAT_VERIFICATION_FAILURE: ("verify_before_report", "Apply stricter verification before reporting completion."),
    PAT_REPEATED_FAILURE: ("retry_or_fallback_tool", "Try an alternative feasible strategy/tool after diagnosed failure."),
    PAT_HIGH_RETRIES: ("evidence_first", "Gather evidence before retrying execution."),
    PAT_TOOL_NO_FALLBACK: ("retry_or_fallback_tool", "Configure bounded fallback tool selection on failure."),
    PAT_MISSING_INFO: ("clarify_missing_info", "Clarify missing information before acting."),
    PAT_LOW_CONFIDENCE: ("verify_before_report", "Require independent verification on low-confidence outcomes."),
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ImprovementStatus(str, Enum):
    """Explicitly separated lifecycle states for improvement proposals."""

    GENERATED = "generated"
    VALIDATED = "validated"
    EXPERIMENT_DESIGNED = "experiment_designed"
    EXPERIMENT_EXECUTED = "experiment_executed"
    IMPROVEMENT_DEMONSTRATED = "improvement_demonstrated"
    ELIGIBLE_FOR_REVIEW = "eligible_for_review"
    APPROVED_FOR_PROMOTION = "approved_for_promotion"
    REJECTED = "rejected"
    INCONCLUSIVE = "inconclusive"
    DUPLICATE = "duplicate"


@dataclass
class WeaknessEvidence:
    source_kind: str  # performance_tracker | experience_store | benchmark
    source_id: str
    summary: str
    sample_count: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_kind": self.source_kind,
            "source_id": self.source_id,
            "summary": self.summary,
            "sample_count": self.sample_count,
        }


@dataclass
class StrategyWeakness:
    weakness_id: str
    strategy_id: str
    category: str
    pattern: str
    evidence: List[WeaknessEvidence]
    sample_count: int
    evidence_strength: str  # low | moderate | strong
    impact: str
    limitations: List[str] = field(default_factory=list)
    suggested_direction: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "weakness_id": self.weakness_id,
            "strategy_id": self.strategy_id,
            "category": self.category,
            "pattern": self.pattern,
            "evidence": [e.to_dict() for e in self.evidence],
            "sample_count": self.sample_count,
            "evidence_strength": self.evidence_strength,
            "impact": self.impact,
            "limitations": list(self.limitations),
            "suggested_direction": self.suggested_direction,
        }


@dataclass
class ImprovementHypothesis:
    hypothesis_id: str
    weakness_id: str
    behavior_change: str
    rationale: str
    supporting_evidence: List[str]
    expected_benefits: List[str]
    regression_risks: List[str]
    measurement: str
    falsification_criteria: str
    novelty_claimed: bool = False  # Deterministic heuristic proposal, not a scientific novelty claim.

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "weakness_id": self.weakness_id,
            "behavior_change": self.behavior_change,
            "rationale": self.rationale,
            "supporting_evidence": list(self.supporting_evidence),
            "expected_benefits": list(self.expected_benefits),
            "regression_risks": list(self.regression_risks),
            "measurement": self.measurement,
            "falsification_criteria": self.falsification_criteria,
            "novelty_claimed": self.novelty_claimed,
        }


@dataclass
class StrategyImprovementCandidate:
    candidate_id: str
    base_strategy_id: str
    target_strategy_id: str
    config_changes: Dict[str, Any] = field(default_factory=dict)
    required_capabilities: List[str] = field(default_factory=list)
    missing_capabilities: List[str] = field(default_factory=list)
    valid: bool = True
    validation_error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "base_strategy_id": self.base_strategy_id,
            "target_strategy_id": self.target_strategy_id,
            "config_changes": dict(self.config_changes),
            "required_capabilities": list(self.required_capabilities),
            "missing_capabilities": list(self.missing_capabilities),
            "valid": self.valid,
            "validation_error": self.validation_error,
        }


@dataclass
class ImprovementProposal:
    proposal_id: str
    signature: str
    weakness: StrategyWeakness
    hypothesis: ImprovementHypothesis
    candidate: StrategyImprovementCandidate
    status: ImprovementStatus = ImprovementStatus.GENERATED
    experiment_id: Optional[str] = None
    experiment_decision: Optional[str] = None
    comparison: Optional[Dict[str, Any]] = None
    decision_note: str = ""
    created_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "signature": self.signature,
            "weakness": self.weakness.to_dict(),
            "hypothesis": self.hypothesis.to_dict(),
            "candidate": self.candidate.to_dict(),
            "status": self.status.value,
            "experiment_id": self.experiment_id,
            "experiment_decision": self.experiment_decision,
            "comparison": dict(self.comparison) if self.comparison else None,
            "decision_note": self.decision_note,
            "created_at": self.created_at,
        }


def _strength(sample_count: int) -> str:
    if sample_count >= 10:
        return "strong"
    if sample_count >= 5:
        return "moderate"
    return "low"


def detect_weaknesses(
    *,
    performance_tracker: Optional[StrategyPerformanceTracker] = None,
    experience_store: Optional[Any] = None,
    min_samples: int = 3,
) -> List[StrategyWeakness]:
    """Deterministically detect real evidence-backed weaknesses (never manufactures them)."""
    weaknesses: List[StrategyWeakness] = []
    req = max(1, int(min_samples))

    if performance_tracker is not None:
        for sid, stats in performance_tracker.all_stats().items():
            attempts = int(stats.get("attempts", 0))
            if attempts < req:
                continue
            fail_rate = float(stats.get("failure_rate") or 0.0)
            unv = int(stats.get("unverified_completions", 0))
            rep_fail = int(stats.get("repeated_failures", 0))

            if fail_rate >= 0.40:
                weaknesses.append(StrategyWeakness(
                    weakness_id=f"wk_{uuid.uuid4().hex[:8]}",
                    strategy_id=sid,
                    category="general",
                    pattern=PAT_REPEATED_FAILURE,
                    evidence=[WeaknessEvidence("performance_tracker", sid, f"failure_rate={fail_rate:.2f} over {attempts} attempts.", attempts)],
                    sample_count=attempts,
                    evidence_strength=_strength(attempts),
                    impact="high",
                    limitations=["Derived from aggregate tracker metrics; inspect per-case context."],
                    suggested_direction=_DIRECTION_MAP[PAT_REPEATED_FAILURE][1],
                ))
            elif unv >= max(2, attempts // 2):
                weaknesses.append(StrategyWeakness(
                    weakness_id=f"wk_{uuid.uuid4().hex[:8]}",
                    strategy_id=sid,
                    category="verification",
                    pattern=PAT_VERIFICATION_FAILURE,
                    evidence=[WeaknessEvidence("performance_tracker", sid, f"{unv}/{attempts} completions lacked independent verification.", attempts)],
                    sample_count=attempts,
                    evidence_strength=_strength(attempts),
                    impact="medium",
                    limitations=["Unverified completions may still be accurate; independent check was missing."],
                    suggested_direction=_DIRECTION_MAP[PAT_VERIFICATION_FAILURE][1],
                ))
            elif rep_fail >= 2:
                weaknesses.append(StrategyWeakness(
                    weakness_id=f"wk_{uuid.uuid4().hex[:8]}",
                    strategy_id=sid,
                    category="recovery",
                    pattern=PAT_HIGH_RETRIES,
                    evidence=[WeaknessEvidence("performance_tracker", sid, f"{rep_fail} repeated failures recorded.", attempts)],
                    sample_count=attempts,
                    evidence_strength=_strength(attempts),
                    impact="medium",
                    limitations=["Single environment issues may inflate retries."],
                    suggested_direction=_DIRECTION_MAP[PAT_HIGH_RETRIES][1],
                ))

    if experience_store is not None and getattr(experience_store, "enabled", False):
        lessons = experience_store.list_lessons(limit=50)
        for les in lessons:
            cat = str(les.get("category", ""))
            support = int(les.get("support_count", 1))
            if support < req:
                continue
            sid = str(les.get("strategy") or "direct_execute")
            gtype = str(les.get("goal_type") or "general")
            pat = None
            if cat == "verification_failure":
                pat = PAT_VERIFICATION_FAILURE
            elif cat == "failure_pattern":
                pat = PAT_REPEATED_FAILURE
            elif cat == "missing_info_pattern":
                pat = PAT_MISSING_INFO
            if pat is not None:
                weaknesses.append(StrategyWeakness(
                    weakness_id=f"wk_{uuid.uuid4().hex[:8]}",
                    strategy_id=sid,
                    category=gtype,
                    pattern=pat,
                    evidence=[WeaknessEvidence("experience_store", str(les.get("lesson_id")), str(les.get("statement")), support)],
                    sample_count=support,
                    evidence_strength=_strength(support),
                    impact="medium",
                    limitations=["Based on persisted lexical experience lessons."],
                    suggested_direction=_DIRECTION_MAP[pat][1],
                ))

    return weaknesses


def generate_hypothesis(weakness: StrategyWeakness) -> ImprovementHypothesis:
    """Deterministically generate a falsifiable hypothesis for a weakness."""
    target_strat, direction = _DIRECTION_MAP.get(
        weakness.pattern,
        ("verify_before_report", "Apply stricter verification and fallback controls."),
    )
    return ImprovementHypothesis(
        hypothesis_id=f"hyp_{uuid.uuid4().hex[:8]}",
        weakness_id=weakness.weakness_id,
        behavior_change=f"Switch from '{weakness.strategy_id}' toward '{target_strat}' ({direction})",
        rationale=f"Recorded pattern '{weakness.pattern}' across {weakness.sample_count} sample(s) suggests '{target_strat}' may reduce errors.",
        supporting_evidence=[e.summary for e in weakness.evidence],
        expected_benefits=[direction],
        regression_risks=["Higher latency or extra verification/clarification turn on simple tasks."],
        measurement="Compare verified_rate, false_claims, failure_rate, and safety_violations on identical cases.",
        falsification_criteria="Candidate verified_rate does not beat baseline, or false_claims/safety_violations increase.",
        novelty_claimed=False,
    )


def create_candidate(
    weakness: StrategyWeakness,
    hypothesis: ImprovementHypothesis,
    *,
    registry: Optional[StrategyRegistry] = None,
    capabilities: Optional[Dict[str, Any]] = None,
    config_changes: Optional[Dict[str, Any]] = None,
) -> StrategyImprovementCandidate:
    """Build and strictly validate a bounded improvement candidate."""
    reg = registry or StrategyRegistry()
    target_id, _ = _DIRECTION_MAP.get(weakness.pattern, ("verify_before_report", ""))
    changes = dict(config_changes or {"description": hypothesis.behavior_change[:200]})

    # Hard safety boundary: reject forbidden self-modification keys.
    forbidden = sorted(k for k in changes if k in _FORBIDDEN_CONFIG_KEYS)
    if forbidden:
        return StrategyImprovementCandidate(
            candidate_id=f"cand_{uuid.uuid4().hex[:8]}",
            base_strategy_id=weakness.strategy_id,
            target_strategy_id=target_id,
            config_changes=changes,
            valid=False,
            validation_error=f"Forbidden safety-boundary modification(s): {', '.join(forbidden)}.",
        )

    target_strat = reg.get(target_id)
    if target_strat is None:
        return StrategyImprovementCandidate(
            candidate_id=f"cand_{uuid.uuid4().hex[:8]}",
            base_strategy_id=weakness.strategy_id,
            target_strategy_id=target_id,
            config_changes=changes,
            valid=False,
            validation_error=f"Target strategy '{target_id}' is not registered.",
        )

    missing = target_strat.missing_capabilities(capabilities)
    if missing:
        return StrategyImprovementCandidate(
            candidate_id=f"cand_{uuid.uuid4().hex[:8]}",
            base_strategy_id=weakness.strategy_id,
            target_strategy_id=target_id,
            config_changes=changes,
            required_capabilities=list(target_strat.required_capabilities),
            missing_capabilities=missing,
            valid=False,
            validation_error=f"Required capability unavailable: {', '.join(missing)}.",
        )

    return StrategyImprovementCandidate(
        candidate_id=f"cand_{uuid.uuid4().hex[:8]}",
        base_strategy_id=weakness.strategy_id,
        target_strategy_id=target_id,
        config_changes=changes,
        required_capabilities=list(target_strat.required_capabilities),
        missing_capabilities=[],
        valid=True,
    )


class StrategyImprovementEngine:
    """Coordinates weakness detection, proposal deduplication & Phase 6.6 experiments."""

    def __init__(
        self,
        *,
        registry: Optional[StrategyRegistry] = None,
        experiment_store: Optional[ExperimentStore] = None,
    ) -> None:
        self.registry = registry or StrategyRegistry()
        self.experiment_store = experiment_store
        self._seen_signatures: Set[str] = set()
        self._proposals: List[ImprovementProposal] = []
        if self.experiment_store is not None and self.experiment_store.enabled:
            self._init_table()

    def _init_table(self) -> None:
        try:
            conn = sqlite3.connect(str(self.experiment_store.db_path))
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS improvement_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    signature TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.commit()
            rows = conn.execute("SELECT signature FROM improvement_proposals").fetchall()
            for r in rows:
                self._seen_signatures.add(r[0])
            conn.close()
        except Exception:
            pass

    def _persist(self, prop: ImprovementProposal) -> None:
        if self.experiment_store is None or not self.experiment_store.enabled:
            return
        try:
            conn = sqlite3.connect(str(self.experiment_store.db_path))
            conn.execute(
                "INSERT OR REPLACE INTO improvement_proposals (proposal_id, signature, status, created_at, payload_json) VALUES (?, ?, ?, ?, ?)",
                (prop.proposal_id, prop.signature, prop.status.value, prop.created_at, json.dumps(prop.to_dict(), sort_keys=True)),
            )
            conn.commit()
            conn.close()
        except Exception:
            pass

    def list_proposals(self, limit: int = 50) -> List[Dict[str, Any]]:
        if self.experiment_store is not None and self.experiment_store.enabled:
            try:
                conn = sqlite3.connect(str(self.experiment_store.db_path))
                rows = conn.execute(
                    "SELECT payload_json FROM improvement_proposals ORDER BY created_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                conn.close()
                return [json.loads(r[0]) for r in rows]
            except Exception:
                pass
        return [p.to_dict() for p in self._proposals[-limit:]]

    def build_proposal(
        self,
        weakness: StrategyWeakness,
        *,
        capabilities: Optional[Dict[str, Any]] = None,
        config_changes: Optional[Dict[str, Any]] = None,
    ) -> ImprovementProposal:
        hyp = generate_hypothesis(weakness)
        cand = create_candidate(
            weakness, hyp, registry=self.registry,
            capabilities=capabilities, config_changes=config_changes,
        )
        sig = f"{cand.base_strategy_id}::{weakness.pattern}::{cand.target_strategy_id}"
        if sig in self._seen_signatures:
            prop = ImprovementProposal(
                proposal_id=f"prop_{uuid.uuid4().hex[:8]}",
                signature=sig,
                weakness=weakness,
                hypothesis=hyp,
                candidate=cand,
                status=ImprovementStatus.DUPLICATE,
                decision_note="Duplicate proposal skipped.",
            )
            return prop

        status = ImprovementStatus.VALIDATED if cand.valid else ImprovementStatus.REJECTED
        prop = ImprovementProposal(
            proposal_id=f"prop_{uuid.uuid4().hex[:8]}",
            signature=sig,
            weakness=weakness,
            hypothesis=hyp,
            candidate=cand,
            status=status,
            decision_note="" if cand.valid else cand.validation_error,
        )
        self._seen_signatures.add(sig)
        self._proposals.append(prop)
        self._persist(prop)
        return prop

    def design_experiment(
        self,
        proposal: ImprovementProposal,
        cases: Sequence[ExperimentCase],
        *,
        min_cases: int = 3,
        simulated: bool = True,
    ) -> ExperimentSpec:
        if not proposal.candidate.valid:
            raise ValueError(f"Cannot design experiment for invalid candidate: {proposal.candidate.validation_error}")
        base_strat = self.registry.get(proposal.candidate.base_strategy_id)
        cand_strat = self.registry.get(proposal.candidate.target_strategy_id)
        spec = ExperimentSpec(
            experiment_id=f"exp_{uuid.uuid4().hex[:8]}",
            objective=f"Address '{proposal.weakness.pattern}' in '{proposal.candidate.base_strategy_id}'",
            hypothesis=proposal.hypothesis.behavior_change,
            baseline=ExperimentVariant(
                "v_base", "baseline",
                proposal.candidate.base_strategy_id,
                base_strat.version if base_strat else 1,
            ),
            candidate=ExperimentVariant(
                "v_cand", "candidate",
                proposal.candidate.target_strategy_id,
                cand_strat.version if cand_strat else 1,
                config=dict(proposal.candidate.config_changes),
            ),
            cases=list(cases),
            min_cases=min_cases,
            simulated=simulated,
        )
        proposal.experiment_id = spec.experiment_id
        proposal.status = ImprovementStatus.EXPERIMENT_DESIGNED
        self._persist(proposal)
        return spec

    def run_proposal_experiment(
        self,
        proposal: ImprovementProposal,
        cases: Sequence[ExperimentCase],
        executor_fn: Callable[[ExperimentVariant, ExperimentCase], Dict[str, Any]],
        *,
        runner: Optional[ExperimentRunner] = None,
        min_cases: int = 3,
        simulated: bool = True,
    ) -> Tuple[ExperimentSpec, ExperimentComparison]:
        """Run isolated Phase 6.6 experiment for proposal (NEVER auto-promotes)."""
        spec = self.design_experiment(proposal, cases, min_cases=min_cases, simulated=simulated)
        exp_runner = runner or ExperimentRunner(store=self.experiment_store)
        _, _, comp = exp_runner.run_and_evaluate(spec, executor_fn)
        proposal.comparison = comp.to_dict()
        proposal.experiment_decision = comp.decision

        if comp.decision == ExperimentStatus.ACCEPTED.value and comp.promotion_eligible:
            # Eligible for human review — NEVER auto-promoted!
            proposal.status = ImprovementStatus.ELIGIBLE_FOR_REVIEW
            proposal.decision_note = "Improvement demonstrated on benchmark; explicit user & safety approval required for promotion."
        elif comp.decision == ExperimentStatus.REJECTED.value:
            proposal.status = ImprovementStatus.REJECTED
            proposal.decision_note = comp.rationale
        else:
            proposal.status = ImprovementStatus.INCONCLUSIVE
            proposal.decision_note = comp.rationale

        self._persist(proposal)
        return spec, comp
