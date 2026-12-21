"""Causal Reasoning & Evidence-Based Hypothesis Testing for AETHRON (Phase 7.3).

Conservative, deterministic prototype for constructing candidate causal
explanations, separating correlation from causation, testing hypotheses safely,
representing model-based counterfactuals honestly, and persisting findings.

Design invariants:
- Hypotheses are NEVER automatically written as verified World Model facts.
- Temporal ordering or correlation alone NEVER establishes causality.
- Simulation evidence is strictly labeled ``simulated=True`` and cannot
  independently prove real-world causation.
- Counterfactuals are explicitly ``is_historical_fact=False``.
- No unsafe interventions, source self-modification, or unbounded loops.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

_SECRET_RE = re.compile(
    r"(?:\bsk-[A-Za-z0-9_\-]{12,}\b|\bBearer\s+[A-Za-z0-9_\-\.]{12,}\b|\b(?:api[_\-]?key|password|secret|token)\s*[:=]\s*[^\s,;\"']+)",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize(text: Any, limit: int = 300) -> str:
    return _SECRET_RE.sub("[REDACTED]", str(text or "")).strip()[:limit]


class CausalEvidenceKind(str, Enum):
    OBSERVATIONAL = "observational"
    TEMPORAL_ASSOCIATION = "temporal_association"
    SIMULATED = "simulated"
    INTERVENTION = "intervention"


class CausalStatus(str, Enum):
    UNRESOLVED = "unresolved"
    CORRELATION_ONLY = "correlation_only"
    TENTATIVE = "tentative"
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"


@dataclass
class CausalVariable:
    name: str
    value: Any = None
    role: str = "context"  # cause | effect | confounder | context


@dataclass
class CausalObservation:
    observation_id: str
    variables: Dict[str, Any]
    outcome: str
    evidence_kind: CausalEvidenceKind = CausalEvidenceKind.OBSERVATIONAL
    provenance: str = "runtime"
    timestamp: str = field(default_factory=_now_iso)


@dataclass
class CausalEvidence:
    evidence_id: str
    supports: bool
    summary: str
    evidence_kind: CausalEvidenceKind
    provenance: str = "runtime"
    sample_count: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "supports": self.supports,
            "summary": _sanitize(self.summary, 240),
            "evidence_kind": self.evidence_kind.value,
            "provenance": self.provenance,
            "sample_count": self.sample_count,
        }


@dataclass
class CausalHypothesis:
    """Structured candidate causal explanation (never auto-promoted to fact)."""

    hypothesis_id: str
    cause: str
    effect: str
    mechanism: str
    falsifiable_prediction: str
    context: Dict[str, Any] = field(default_factory=dict)
    supporting_evidence: List[CausalEvidence] = field(default_factory=list)
    contradicting_evidence: List[CausalEvidence] = field(default_factory=list)
    alternative_explanations: List[str] = field(default_factory=list)
    confounders: List[str] = field(default_factory=list)
    exclusions: List[str] = field(default_factory=list)
    confidence: float = 0.25
    provenance: str = "heuristic_candidate"
    evidence_kind: CausalEvidenceKind = CausalEvidenceKind.OBSERVATIONAL
    status: CausalStatus = CausalStatus.UNRESOLVED
    scope_tag: str = "default"
    is_fact: bool = False  # Hard invariant: causal hypotheses are not facts.
    created_at: str = field(default_factory=_now_iso)

    def validate(self) -> Optional[str]:
        if not (self.hypothesis_id or "").strip():
            return "hypothesis_id must be non-empty."
        if not (self.cause or "").strip():
            return "cause must be non-empty."
        if not (self.effect or "").strip():
            return "effect must be non-empty."
        if not (self.falsifiable_prediction or "").strip():
            return "falsifiable_prediction must be non-empty."
        if not (0.0 <= self.confidence <= 1.0):
            return "confidence must be in [0.0, 1.0]."
        if self.is_fact:
            return "CausalHypothesis cannot be marked is_fact=True."
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "cause": _sanitize(self.cause, 200),
            "effect": _sanitize(self.effect, 200),
            "mechanism": _sanitize(self.mechanism, 260),
            "falsifiable_prediction": _sanitize(self.falsifiable_prediction, 260),
            "context": dict(self.context),
            "supporting_evidence": [e.to_dict() for e in self.supporting_evidence],
            "contradicting_evidence": [e.to_dict() for e in self.contradicting_evidence],
            "alternative_explanations": list(self.alternative_explanations),
            "confounders": list(self.confounders),
            "exclusions": list(self.exclusions),
            "confidence": round(self.confidence, 3),
            "provenance": self.provenance,
            "evidence_kind": self.evidence_kind.value,
            "status": self.status.value,
            "scope_tag": self.scope_tag,
            "is_fact": False,
            "created_at": self.created_at,
        }


@dataclass
class CausalTest:
    test_id: str
    hypothesis_id: str
    expected_if_supported: str
    expected_if_contradicted: str
    required_observations: List[str] = field(default_factory=list)
    safety_class: str = "read_only"  # read_only | bounded_intervention | unsafe
    approved: bool = False
    confounders_noted: List[str] = field(default_factory=list)


@dataclass
class CausalTestResult:
    test_id: str
    hypothesis_id: str
    executed: bool
    evidence_kind: CausalEvidenceKind
    supports_hypothesis: Optional[bool]
    observed_summary: str
    provenance: str = "causal_test"
    error: str = ""
    created_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "test_id": self.test_id,
            "hypothesis_id": self.hypothesis_id,
            "executed": self.executed,
            "evidence_kind": self.evidence_kind.value,
            "supports_hypothesis": self.supports_hypothesis,
            "observed_summary": _sanitize(self.observed_summary, 240),
            "provenance": self.provenance,
            "error": _sanitize(self.error, 200),
            "created_at": self.created_at,
        }


@dataclass
class CounterfactualResult:
    """Explicitly model-based counterfactual (never a verified historical fact)."""

    actual_conditions: Dict[str, Any]
    actual_outcome: str
    changed_condition: Dict[str, Any]
    predicted_outcome: str
    assumptions: List[str]
    confidence: float
    simulated: bool = True
    is_historical_fact: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "actual_conditions": dict(self.actual_conditions),
            "actual_outcome": self.actual_outcome,
            "changed_condition": dict(self.changed_condition),
            "predicted_outcome": self.predicted_outcome,
            "assumptions": list(self.assumptions),
            "confidence": round(self.confidence, 3),
            "simulated": self.simulated,
            "is_historical_fact": False,
        }


@dataclass
class CausalAssessment:
    hypothesis_id: str
    status: CausalStatus
    confidence: float
    rationale: str
    limitations: List[str] = field(default_factory=list)


def assess_causal_relationship(
    hypothesis: CausalHypothesis,
    *,
    min_samples: int = 2,
) -> CausalAssessment:
    """Conservatively distinguish correlation, simulation, and causal evidence."""
    err = hypothesis.validate()
    if err:
        raise ValueError(f"Invalid CausalHypothesis: {err}")

    sup = hypothesis.supporting_evidence
    con = hypothesis.contradicting_evidence
    sup_n = sum(e.sample_count for e in sup)
    con_n = sum(e.sample_count for e in con)
    has_intervention_sup = any(e.evidence_kind == CausalEvidenceKind.INTERVENTION for e in sup)
    has_intervention_con = any(e.evidence_kind == CausalEvidenceKind.INTERVENTION for e in con)
    only_simulated = bool(sup) and all(e.evidence_kind == CausalEvidenceKind.SIMULATED for e in sup)
    only_observational = bool(sup) and all(
        e.evidence_kind in (CausalEvidenceKind.OBSERVATIONAL, CausalEvidenceKind.TEMPORAL_ASSOCIATION)
        for e in sup
    )
    lims: List[str] = []

    if hypothesis.confounders:
        lims.append(f"Uncontrolled confounder(s): {', '.join(hypothesis.confounders)}.")

    if not sup and not con:
        hypothesis.status = CausalStatus.UNRESOLVED
        hypothesis.confidence = 0.20
        return CausalAssessment(hypothesis.hypothesis_id, CausalStatus.UNRESOLVED, 0.20, "No evidence available.", ["Insufficient evidence."])

    if has_intervention_con and con_n >= sup_n:
        hypothesis.status = CausalStatus.CONTRADICTED
        hypothesis.confidence = 0.15
        return CausalAssessment(hypothesis.hypothesis_id, CausalStatus.CONTRADICTED, 0.15, "Contradicted by intervention evidence.", lims)

    if con_n > 0 and sup_n > 0:
        hypothesis.status = CausalStatus.UNRESOLVED
        hypothesis.confidence = 0.35
        lims.append("Conflicting supporting and contradicting evidence present.")
        return CausalAssessment(hypothesis.hypothesis_id, CausalStatus.UNRESOLVED, 0.35, "Evidence is contradictory; remains unresolved.", lims)

    if has_intervention_sup and sup_n >= min_samples and not hypothesis.confounders:
        hypothesis.status = CausalStatus.SUPPORTED
        hypothesis.confidence = round(min(0.85, 0.55 + 0.08 * sup_n), 3)
        hypothesis.evidence_kind = CausalEvidenceKind.INTERVENTION
        return CausalAssessment(hypothesis.hypothesis_id, CausalStatus.SUPPORTED, hypothesis.confidence, "Supported by controlled intervention evidence without identified confounders.", lims)

    if only_simulated:
        hypothesis.status = CausalStatus.TENTATIVE
        hypothesis.confidence = 0.35
        hypothesis.evidence_kind = CausalEvidenceKind.SIMULATED
        lims.append("Simulation evidence only; cannot prove real-world causality.")
        return CausalAssessment(hypothesis.hypothesis_id, CausalStatus.TENTATIVE, 0.35, "Model-consistent in simulation only (tentative).", lims)

    if only_observational:
        hypothesis.status = CausalStatus.CORRELATION_ONLY
        hypothesis.confidence = 0.30
        lims.append("Observational/temporal association does not establish causation.")
        return CausalAssessment(hypothesis.hypothesis_id, CausalStatus.CORRELATION_ONLY, 0.30, "Correlation or temporal association only; causality not established.", lims)

    hypothesis.status = CausalStatus.TENTATIVE
    hypothesis.confidence = 0.40
    if sup_n < min_samples:
        lims.append(f"Sample count ({sup_n}) below minimum ({min_samples}).")
    return CausalAssessment(hypothesis.hypothesis_id, CausalStatus.TENTATIVE, 0.40, "Tentative support; requires controlled intervention or more samples.", lims)


def generate_alternative_hypotheses(
    effect_description: str,
    *,
    context_kind: str = "general",
    scope_tag: str = "default",
) -> List[CausalHypothesis]:
    """Generate multiple conservative, testable candidate explanations."""
    eff = (effect_description or "unexpected outcome").strip()
    templates: Dict[str, List[Tuple[str, str, str]]] = {
        "file": [
            ("missing_file", "Required source file did not exist at the expected path.", "Checking path existence before running confirms absence."),
            ("permission_denied", "File existed but access permissions blocked reading.", "Read permission check distinguishes access denial from absence."),
            ("unsupported_format", "File format or invalid content prevented parsing.", "Inspecting file header/schema triggers parser failure."),
        ],
        "tool": [
            ("tool_unavailable", "Required tool or dependency was unavailable.", "Capability probe shows tool missing or offline."),
            ("transient_timeout", "Tool timed out due to load or external latency.", "Bounded retry succeeds without changing inputs."),
            ("invalid_input", "Malformed input caused tool rejection.", "Schema validation flags input mismatch."),
        ],
        "verification": [
            ("missing_verifier", "No independent verifier was attached to confirm outcome.", "Attaching a filesystem or check predicate resolves status."),
            ("incomplete_execution", "Execution produced partial output without meeting criteria.", "Output inspection reveals missing required fields."),
        ],
    }
    chosen = templates.get(context_kind, templates["tool"])
    hyps: List[CausalHypothesis] = []
    for cause, mech, pred in chosen:
        others = [c for c, _, _ in chosen if c != cause]
        hyps.append(CausalHypothesis(
            hypothesis_id=f"chyp_{uuid.uuid4().hex[:8]}",
            cause=cause,
            effect=eff,
            mechanism=mech,
            falsifiable_prediction=pred,
            alternative_explanations=others,
            provenance="heuristic_candidate",
            evidence_kind=CausalEvidenceKind.OBSERVATIONAL,
            status=CausalStatus.UNRESOLVED,
            confidence=0.25,
            scope_tag=scope_tag,
        ))
    return hyps


def run_causal_test(
    test: CausalTest,
    hypothesis: CausalHypothesis,
    test_fn: Callable[[], Dict[str, Any]],
) -> CausalTestResult:
    """Execute a safe, bounded causal test and update hypothesis conservatively."""
    if test.safety_class == "unsafe":
        return CausalTestResult(test.test_id, hypothesis.hypothesis_id, False, CausalEvidenceKind.OBSERVATIONAL, None, "Blocked: unsafe intervention denied.", error="safety_blocked")
    if test.safety_class == "bounded_intervention" and not test.approved:
        return CausalTestResult(test.test_id, hypothesis.hypothesis_id, False, CausalEvidenceKind.INTERVENTION, None, "Blocked: approval required for intervention.", error="approval_required")

    try:
        out = test_fn() or {}
    except Exception as exc:
        return CausalTestResult(test.test_id, hypothesis.hypothesis_id, True, CausalEvidenceKind.OBSERVATIONAL, None, "Test raised exception.", error=str(exc))

    kind = CausalEvidenceKind(out.get("evidence_kind", CausalEvidenceKind.OBSERVATIONAL.value))
    supports = out.get("supports_hypothesis")
    summary = str(out.get("observed_summary") or "")
    if supports is True:
        hypothesis.supporting_evidence.append(CausalEvidence(f"cev_{uuid.uuid4().hex[:8]}", True, summary or "Supported.", kind, sample_count=int(out.get("sample_count", 1))))
    elif supports is False:
        hypothesis.contradicting_evidence.append(CausalEvidence(f"cev_{uuid.uuid4().hex[:8]}", False, summary or "Contradicted.", kind, sample_count=int(out.get("sample_count", 1))))
    assess_causal_relationship(hypothesis)
    return CausalTestResult(test.test_id, hypothesis.hypothesis_id, True, kind, supports, summary)


def evaluate_counterfactual(
    *,
    actual_conditions: Dict[str, Any],
    actual_outcome: str,
    changed_condition: Dict[str, Any],
    predicted_outcome: str,
    assumptions: Optional[Sequence[str]] = None,
    confidence: float = 0.45,
) -> CounterfactualResult:
    """Construct a model-based counterfactual (explicitly NOT a historical fact)."""
    return CounterfactualResult(
        actual_conditions=dict(actual_conditions),
        actual_outcome=actual_outcome,
        changed_condition=dict(changed_condition),
        predicted_outcome=predicted_outcome,
        assumptions=list(assumptions or ["Other environmental conditions held constant."]),
        confidence=max(0.0, min(float(confidence), 0.70)),
        simulated=True,
        is_historical_fact=False,
    )


class CausalKnowledgeStore:
    """Optional additive SQLite store for causal hypotheses & test results."""

    def __init__(self, db_path: Optional[Path | str] = None, *, enabled: bool = True) -> None:
        self.db_path = Path(db_path) if db_path is not None else None
        self.enabled = bool(enabled and self.db_path is not None)
        if self.enabled:
            try:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                self._init_schema()
            except Exception:
                self.enabled = False

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS causal_hypotheses (
                    hypothesis_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    scope_tag TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS causal_test_results (
                    test_id TEXT PRIMARY KEY,
                    hypothesis_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def save_hypothesis(self, hyp: CausalHypothesis) -> bool:
        if not self.enabled or hyp.validate():
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO causal_hypotheses (hypothesis_id, status, scope_tag, created_at, payload_json) VALUES (?, ?, ?, ?, ?)",
                (hyp.hypothesis_id, hyp.status.value, hyp.scope_tag, hyp.created_at, json.dumps(hyp.to_dict(), sort_keys=True)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def save_test_result(self, res: CausalTestResult) -> bool:
        if not self.enabled:
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO causal_test_results (test_id, hypothesis_id, created_at, payload_json) VALUES (?, ?, ?, ?)",
                (res.test_id, res.hypothesis_id, res.created_at, json.dumps(res.to_dict(), sort_keys=True)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def list_hypotheses(self, *, scope_tag: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        conn = self._connect()
        try:
            if scope_tag:
                rows = conn.execute(
                    "SELECT payload_json FROM causal_hypotheses WHERE scope_tag = ? ORDER BY created_at DESC LIMIT ?",
                    (scope_tag, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT payload_json FROM causal_hypotheses ORDER BY created_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]
        except Exception:
            return []
        finally:
            conn.close()

    def get_summary(self) -> Dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "hypotheses": 0, "supported": 0, "unresolved": 0, "tests": 0}
        conn = self._connect()
        try:
            tot = conn.execute("SELECT COUNT(*) FROM causal_hypotheses").fetchone()[0]
            sup = conn.execute("SELECT COUNT(*) FROM causal_hypotheses WHERE status = 'supported'").fetchone()[0]
            unr = conn.execute("SELECT COUNT(*) FROM causal_hypotheses WHERE status IN ('unresolved', 'correlation_only')").fetchone()[0]
            tst = conn.execute("SELECT COUNT(*) FROM causal_test_results").fetchone()[0]
            return {"enabled": True, "hypotheses": int(tot), "supported": int(sup), "unresolved": int(unr), "tests": int(tst)}
        except Exception:
            return {"enabled": False, "hypotheses": 0, "supported": 0, "unresolved": 0, "tests": 0}
        finally:
            conn.close()
