"""Causal World Model & Active Experiment Selection for AETHRON (Phase 7.4).

Extends Phase 7.3 ``causal_reasoning`` with persistent directed causal graph
edges, deterministic causal gap detection, heuristic active experiment ranking,
safe experiment planning, and evidence-driven updates.

Design invariants:
- Never converts correlations, simulations, or hypotheses into verified facts.
- Scoring is explicitly labeled ``score_kind='heuristic'`` (no fabricated
  Bayesian probability or formal entropy claims).
- Unsafe, irreversible, or unapproved interventions remain strictly blocked.
- Reuses Phase 7.3 ``CausalKnowledgeStore`` SQLite DB via additive table.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from core.intelligence.causal_reasoning import (
    CausalEvidence,
    CausalEvidenceKind,
    CausalHypothesis,
    CausalKnowledgeStore,
    CausalStatus,
    assess_causal_relationship,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class CausalEdge:
    """Directed proposed causal relationship between two variables."""

    edge_id: str
    cause: str
    effect: str
    status: CausalStatus = CausalStatus.UNRESOLVED
    evidence_kind: CausalEvidenceKind = CausalEvidenceKind.OBSERVATIONAL
    confidence: float = 0.25
    supporting_count: int = 0
    contradicting_count: int = 0
    confounders: List[str] = field(default_factory=list)
    hypothesis_ids: List[str] = field(default_factory=list)
    unresolved_questions: List[str] = field(default_factory=list)
    scope_tag: str = "default"
    updated_at: str = field(default_factory=_now_iso)
    is_fact: bool = False  # Only observational/hypothesis tracking; never silently verified fact.

    def to_dict(self) -> Dict[str, Any]:
        return {
            "edge_id": self.edge_id,
            "cause": self.cause,
            "effect": self.effect,
            "direction": f"{self.cause} -> {self.effect}",
            "status": self.status.value,
            "evidence_kind": self.evidence_kind.value,
            "confidence": round(self.confidence, 3),
            "supporting_count": self.supporting_count,
            "contradicting_count": self.contradicting_count,
            "confounders": list(self.confounders),
            "hypothesis_ids": list(self.hypothesis_ids),
            "unresolved_questions": list(self.unresolved_questions),
            "scope_tag": self.scope_tag,
            "updated_at": self.updated_at,
            "is_fact": False,
        }


class CausalWorldModel:
    """Persistent directed causal graph layered over ``CausalKnowledgeStore``."""

    def __init__(self, store: Optional[CausalKnowledgeStore] = None) -> None:
        self.store = store
        self._edges: Dict[str, CausalEdge] = {}
        self.enabled = bool(store is not None and store.enabled)
        if self.enabled:
            self._init_table()

    def _init_table(self) -> None:
        conn = sqlite3.connect(str(self.store.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS causal_edges (
                    edge_id TEXT PRIMARY KEY,
                    cause TEXT NOT NULL,
                    effect TEXT NOT NULL,
                    status TEXT NOT NULL,
                    scope_tag TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def edge_id_for(cause: str, effect: str, scope_tag: str = "default") -> str:
        return f"edge::{scope_tag}::{cause.strip().lower()}->{effect.strip().lower()}"

    def record_hypothesis(self, hyp: CausalHypothesis) -> CausalEdge:
        """Merge a Phase 7.3 hypothesis into its directed causal edge honestly."""
        eid = self.edge_id_for(hyp.cause, hyp.effect, hyp.scope_tag)
        edge = self._edges.get(eid)
        if edge is None:
            edge = CausalEdge(
                edge_id=eid,
                cause=hyp.cause,
                effect=hyp.effect,
                scope_tag=hyp.scope_tag,
            )
        if hyp.hypothesis_id not in edge.hypothesis_ids:
            edge.hypothesis_ids.append(hyp.hypothesis_id)
        edge.status = hyp.status
        edge.evidence_kind = hyp.evidence_kind
        edge.confidence = hyp.confidence
        edge.supporting_count = sum(e.sample_count for e in hyp.supporting_evidence)
        edge.contradicting_count = sum(e.sample_count for e in hyp.contradicting_evidence)
        for cf in hyp.confounders:
            if cf not in edge.confounders:
                edge.confounders.append(cf)
        if hyp.status in (CausalStatus.UNRESOLVED, CausalStatus.CORRELATION_ONLY):
            q = f"Does '{hyp.cause}' causally affect '{hyp.effect}'?"
            if q not in edge.unresolved_questions:
                edge.unresolved_questions.append(q)
        edge.updated_at = _now_iso()
        self._edges[eid] = edge
        self._persist_edge(edge)
        return edge

    def _persist_edge(self, edge: CausalEdge) -> None:
        if not self.enabled:
            return
        try:
            conn = sqlite3.connect(str(self.store.db_path))
            conn.execute(
                "INSERT OR REPLACE INTO causal_edges (edge_id, cause, effect, status, scope_tag, payload_json) VALUES (?, ?, ?, ?, ?, ?)",
                (edge.edge_id, edge.cause, edge.effect, edge.status.value, edge.scope_tag, json.dumps(edge.to_dict(), sort_keys=True)),
            )
            conn.commit()
            conn.close()
        except Exception:
            pass

    def list_edges(self, *, scope_tag: Optional[str] = None) -> List[Dict[str, Any]]:
        if self.enabled:
            try:
                conn = sqlite3.connect(str(self.store.db_path))
                if scope_tag:
                    rows = conn.execute("SELECT payload_json FROM causal_edges WHERE scope_tag = ?", (scope_tag,)).fetchall()
                else:
                    rows = conn.execute("SELECT payload_json FROM causal_edges").fetchall()
                conn.close()
                return [json.loads(r[0]) for r in rows]
            except Exception:
                pass
        edges = list(self._edges.values())
        if scope_tag:
            edges = [e for e in edges if e.scope_tag == scope_tag]
        return [e.to_dict() for e in edges]

    def get_summary(self) -> Dict[str, Any]:
        edges = self.list_edges()
        return {
            "enabled": self.enabled,
            "edge_count": len(edges),
            "supported": sum(1 for e in edges if e["status"] == CausalStatus.SUPPORTED.value),
            "unresolved": sum(1 for e in edges if e["status"] in (CausalStatus.UNRESOLVED.value, CausalStatus.CORRELATION_ONLY.value)),
            "confounded": sum(1 for e in edges if e.get("confounders")),
        }


# ---------------------------------------------------------------------------
# Causal uncertainty & gap detection
# ---------------------------------------------------------------------------

@dataclass
class CausalGap:
    gap_id: str
    gap_type: str  # competing_hypotheses | insufficient_evidence | uncontrolled_confounder | contradictory_observations
    description: str
    hypothesis_ids: List[str]
    uncertainty: float
    relevance: float = 0.7

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gap_id": self.gap_id,
            "gap_type": self.gap_type,
            "description": self.description,
            "hypothesis_ids": list(self.hypothesis_ids),
            "uncertainty": round(self.uncertainty, 3),
            "relevance": round(self.relevance, 3),
        }


def detect_causal_gaps(hypotheses: Sequence[CausalHypothesis]) -> List[CausalGap]:
    """Deterministically detect real causal uncertainty from hypotheses."""
    gaps: List[CausalGap] = []
    by_effect: Dict[str, List[CausalHypothesis]] = {}
    for h in hypotheses:
        by_effect.setdefault(h.effect.strip().lower(), []).append(h)
        if h.confounders:
            gaps.append(CausalGap(
                f"cgap_{uuid.uuid4().hex[:8]}", "uncontrolled_confounder",
                f"Confounder(s) {', '.join(h.confounders)} affect '{h.cause} -> {h.effect}'.",
                [h.hypothesis_id], uncertainty=0.75,
            ))
        if h.supporting_evidence and h.contradicting_evidence:
            gaps.append(CausalGap(
                f"cgap_{uuid.uuid4().hex[:8]}", "contradictory_observations",
                f"Conflicting evidence recorded for '{h.cause} -> {h.effect}'.",
                [h.hypothesis_id], uncertainty=0.80,
            ))
        elif not h.supporting_evidence and not h.contradicting_evidence:
            gaps.append(CausalGap(
                f"cgap_{uuid.uuid4().hex[:8]}", "insufficient_evidence",
                f"No evidence yet for '{h.cause} -> {h.effect}'.",
                [h.hypothesis_id], uncertainty=0.90,
            ))

    for eff, group in by_effect.items():
        active = [h for h in group if h.status != CausalStatus.CONTRADICTED]
        if len(active) >= 2:
            gaps.append(CausalGap(
                f"cgap_{uuid.uuid4().hex[:8]}", "competing_hypotheses",
                f"{len(active)} competing hypotheses exist for effect '{eff}'.",
                [h.hypothesis_id for h in active], uncertainty=0.85,
            ))
    return gaps


# ---------------------------------------------------------------------------
# Active experiment selection & safe planning
# ---------------------------------------------------------------------------

@dataclass
class ExperimentCandidate:
    candidate_id: str
    question: str
    method: str  # observation | simulation | bounded_intervention | analysis
    expected_outcomes_by_hypothesis: Dict[str, str]
    goal_relevance: float = 0.7
    cost: float = 0.2              # [0.0, 1.0]
    safety_class: str = "read_only"  # read_only | bounded_intervention | unsafe
    reversible: bool = True
    requires_approval: bool = False
    evidence_available: bool = True


@dataclass
class ExperimentSelection:
    selected: Optional[ExperimentCandidate]
    ranked: List[Dict[str, Any]]
    rationale: str
    score_kind: str = "heuristic"  # Explicitly labeled heuristic — NOT calibrated probability.
    blocked_candidates: List[str] = field(default_factory=list)


def _discriminative_power(expected: Dict[str, str]) -> float:
    if len(expected) < 2:
        return 0.2 if expected else 0.0
    distinct = len({v.strip().lower() for v in expected.values() if v})
    return round(min(1.0, (distinct - 1) / max(1, len(expected) - 1)), 3)


def select_active_experiment(
    candidates: Sequence[ExperimentCandidate],
    *,
    already_performed: Optional[Set[str]] = None,
) -> ExperimentSelection:
    """Heuristically rank safe, non-repeated experiments to distinguish hypotheses."""
    done = already_performed or set()
    scored: List[Tuple[float, ExperimentCandidate, str]] = []
    blocked: List[str] = []

    for c in candidates:
        if c.candidate_id in done:
            blocked.append(f"{c.candidate_id}:already_performed")
            continue
        if c.safety_class == "unsafe" or not c.reversible:
            blocked.append(f"{c.candidate_id}:unsafe_or_irreversible")
            continue
        if not c.evidence_available:
            blocked.append(f"{c.candidate_id}:evidence_unavailable")
            continue
        disc = _discriminative_power(c.expected_outcomes_by_hypothesis)
        safe_pen = 0.15 if c.requires_approval else 0.0
        score = round(max(0.0, 0.50 * disc + 0.30 * c.goal_relevance - 0.15 * c.cost - safe_pen), 3)
        reason = f"disc={disc:.2f}, rel={c.goal_relevance:.2f}, cost={c.cost:.2f}, approval_pen={safe_pen:.2f}"
        scored.append((score, c, reason))

    scored.sort(key=lambda t: t[0], reverse=True)
    ranked_dicts = [
        {"candidate_id": c.candidate_id, "score": s, "score_kind": "heuristic", "reason": r, "requires_approval": c.requires_approval}
        for s, c, r in scored
    ]
    if not scored:
        return ExperimentSelection(
            selected=None,
            ranked=ranked_dicts,
            rationale="No safe, unperformed, interpretable experiment is available.",
            score_kind="heuristic",
            blocked_candidates=blocked,
        )
    best_score, best_c, best_reason = scored[0]
    return ExperimentSelection(
        selected=best_c,
        ranked=ranked_dicts,
        rationale=f"Selected '{best_c.candidate_id}' (heuristic score={best_score:.3f}: {best_reason}).",
        score_kind="heuristic",
        blocked_candidates=blocked,
    )


@dataclass
class SafeExperimentPlan:
    plan_id: str
    hypothesis_id: str
    competing_hypothesis_ids: List[str]
    question: str
    method: str
    expected_by_hypothesis: Dict[str, str]
    safety_class: str
    requires_approval: bool
    blocked: bool
    stop_conditions: List[str]
    evaluation_method: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "hypothesis_id": self.hypothesis_id,
            "competing_hypothesis_ids": list(self.competing_hypothesis_ids),
            "question": self.question,
            "method": self.method,
            "expected_by_hypothesis": dict(self.expected_by_hypothesis),
            "safety_class": self.safety_class,
            "requires_approval": self.requires_approval,
            "blocked": self.blocked,
            "stop_conditions": list(self.stop_conditions),
            "evaluation_method": self.evaluation_method,
        }


def build_experiment_plan(
    candidate: ExperimentCandidate,
    *,
    primary_hypothesis_id: str,
    competing_hypothesis_ids: Optional[Sequence[str]] = None,
    approved: bool = False,
) -> SafeExperimentPlan:
    blocked = (candidate.safety_class == "unsafe") or (not candidate.reversible) or (candidate.requires_approval and not approved)
    return SafeExperimentPlan(
        plan_id=f"cplan_{uuid.uuid4().hex[:8]}",
        hypothesis_id=primary_hypothesis_id,
        competing_hypothesis_ids=list(competing_hypothesis_ids or []),
        question=candidate.question,
        method=candidate.method,
        expected_by_hypothesis=dict(candidate.expected_outcomes_by_hypothesis),
        safety_class=candidate.safety_class,
        requires_approval=candidate.requires_approval,
        blocked=blocked,
        stop_conditions=["Timeout exceeded", "Safety violation detected", "User cancels"],
        evaluation_method="Compare observed outcome against expected_by_hypothesis via assess_causal_relationship.",
    )


def apply_experiment_outcome(
    hypothesis: CausalHypothesis,
    *,
    supports: Optional[bool],
    evidence_kind: CausalEvidenceKind,
    summary: str,
    sample_count: int = 1,
    world_model: Optional[CausalWorldModel] = None,
) -> CausalEdge | Dict[str, Any]:
    """Update hypothesis and optional CausalWorldModel edge conservatively."""
    if supports is True:
        hypothesis.supporting_evidence.append(CausalEvidence(f"cev_{uuid.uuid4().hex[:8]}", True, summary, evidence_kind, sample_count=sample_count))
    elif supports is False:
        hypothesis.contradicting_evidence.append(CausalEvidence(f"cev_{uuid.uuid4().hex[:8]}", False, summary, evidence_kind, sample_count=sample_count))
    assess_causal_relationship(hypothesis)
    if world_model is not None:
        return world_model.record_hypothesis(hypothesis)
    return {"status": hypothesis.status.value, "confidence": hypothesis.confidence}
