"""Real-World Evidence-Grounded Investigation & Adaptive Hypothesis Revision (Phase 7.7).

Extends Phases 7.3-7.6 with strict evidence typing, duplicate-source detection,
conservative confidence updates, and full hypothesis revision histories.

Design invariants:
- Model-generated content is NEVER treated as external evidence.
- Duplicate copies of the same source NEVER count as independent support.
- Contradictory evidence is preserved and downgrades confidence honestly.
- Confounders cap confidence and prevent premature causal certainty.
- Secret/credential patterns are redacted from stored summaries.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

_SECRET_RE = re.compile(
    r"(?:\bsk-[A-Za-z0-9_\-]{12,}\b|\bBearer\s+[A-Za-z0-9_\-\.]{12,}\b|\b(?:api[_\-]?key|password|secret|token)\s*[:=]\s*[^\s,;\"']+)",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize(text: Any, limit: int = 300) -> str:
    return _SECRET_RE.sub("[REDACTED]", str(text or "")).strip()[:limit]


class EvidenceType(str, Enum):
    FILESYSTEM_OBSERVATION = "filesystem_observation"
    RETRIEVED_DOCUMENT = "retrieved_document"
    TOOL_EXECUTION = "tool_execution"
    LIVE_MODEL_INTERPRETATION = "live_model_interpretation"
    USER_PROVIDED = "user_provided"
    DETERMINISTIC_SIMULATION = "deterministic_simulation"
    INDEPENDENTLY_VERIFIED = "independently_verified"


@dataclass
class EvidenceItem:
    """Validated, provenance-linked evidence record with duplicate hashing."""

    evidence_id: str
    content_summary: str
    source_ref: str
    collection_method: str
    evidence_type: EvidenceType
    hypothesis_id: str
    relationship: str = "supports"  # supports | contradicts | weak_info | nondistinguishing
    source_reliability: str = "medium"  # low | medium | high
    relevance: float = 0.7
    confounders: List[str] = field(default_factory=list)
    verified: bool = False
    is_duplicate: bool = False
    timestamp: str = field(default_factory=_now_iso)

    def __post_init__(self) -> None:
        self.content_summary = _sanitize(self.content_summary, 300)
        # Hard epistemic invariant: model output is never direct external verified evidence.
        if self.evidence_type == EvidenceType.LIVE_MODEL_INTERPRETATION:
            self.verified = False
            self.source_reliability = "low"
        elif self.evidence_type == EvidenceType.DETERMINISTIC_SIMULATION:
            self.verified = False

    @property
    def direct_observation(self) -> bool:
        return self.evidence_type in (
            EvidenceType.FILESYSTEM_OBSERVATION,
            EvidenceType.TOOL_EXECUTION,
            EvidenceType.INDEPENDENTLY_VERIFIED,
        )

    @property
    def provenance_complete(self) -> bool:
        return bool((self.source_ref or "").strip() and (self.collection_method or "").strip())

    @property
    def content_hash(self) -> str:
        norm = f"{self.source_ref.strip().lower()}||{self.content_summary.strip().lower()}"
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "content_summary": self.content_summary,
            "source_ref": self.source_ref,
            "collection_method": self.collection_method,
            "evidence_type": self.evidence_type.value,
            "hypothesis_id": self.hypothesis_id,
            "relationship": self.relationship,
            "direct_observation": self.direct_observation,
            "source_reliability": self.source_reliability,
            "relevance": round(self.relevance, 3),
            "confounders": list(self.confounders),
            "verified": self.verified,
            "is_duplicate": self.is_duplicate,
            "provenance_complete": self.provenance_complete,
            "content_hash": self.content_hash,
            "timestamp": self.timestamp,
        }


def mark_duplicate_evidence(items: Sequence[EvidenceItem]) -> List[EvidenceItem]:
    """Flag duplicate source+content records so they never inflate confidence."""
    seen: Set[str] = set()
    for it in items:
        h = it.content_hash
        if h in seen:
            it.is_duplicate = True
        else:
            seen.add(h)
    return list(items)


@dataclass
class RevisionEntry:
    prior_status: str
    new_status: str
    prior_confidence: float
    new_confidence: float
    evidence_id: str
    reason: str
    timestamp: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "prior_status": self.prior_status,
            "new_status": self.new_status,
            "prior_confidence": round(self.prior_confidence, 3),
            "new_confidence": round(self.new_confidence, 3),
            "evidence_id": self.evidence_id,
            "reason": self.reason,
            "timestamp": self.timestamp,
        }


@dataclass
class ManagedHypothesis:
    """Hypothesis contract tracking evidence, confounders, and revision history."""

    hypothesis_id: str
    statement: str
    mechanism: str
    predicted_observations: List[str] = field(default_factory=list)
    confounders: List[str] = field(default_factory=list)
    status: str = "unresolved"  # unresolved | tentative | supported | contradicted
    confidence: float = 0.25
    evidence_refs: List[str] = field(default_factory=list)
    revision_history: List[RevisionEntry] = field(default_factory=list)
    is_fact: bool = False  # Hard invariant: hypotheses remain distinct from verified facts.

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "statement": self.statement,
            "mechanism": self.mechanism,
            "predicted_observations": list(self.predicted_observations),
            "confounders": list(self.confounders),
            "status": self.status,
            "confidence": round(self.confidence, 3),
            "evidence_refs": list(self.evidence_refs),
            "revision_history": [r.to_dict() for r in self.revision_history],
            "is_fact": False,
        }


def revise_hypothesis_with_evidence(
    hyp: ManagedHypothesis,
    item: EvidenceItem,
) -> Optional[RevisionEntry]:
    """Conservatively revise a hypothesis using one provenance-checked EvidenceItem."""
    if item.hypothesis_id != hyp.hypothesis_id:
        return None
    if item.evidence_id not in hyp.evidence_refs:
        hyp.evidence_refs.append(item.evidence_id)

    for cf in item.confounders:
        if cf not in hyp.confounders:
            hyp.confounders.append(cf)

    prior_s, prior_c = hyp.status, hyp.confidence

    # Duplicate, weak, or non-distinguishing evidence cannot inflate confidence.
    if item.is_duplicate:
        entry = RevisionEntry(prior_s, prior_s, prior_c, prior_c, item.evidence_id, "Ignored duplicate source; no independent evidence added.")
        hyp.revision_history.append(entry)
        return entry
    if item.relationship in ("weak_info", "nondistinguishing"):
        entry = RevisionEntry(prior_s, prior_s, prior_c, prior_c, item.evidence_id, f"Evidence relationship '{item.relationship}' did not change assessment.")
        hyp.revision_history.append(entry)
        return entry

    # Model interpretation alone cannot push confidence above 0.40 or establish support,
    # and does not overwrite higher confidence already earned from stronger evidence.
    if item.evidence_type == EvidenceType.LIVE_MODEL_INTERPRETATION:
        if prior_c >= 0.40 and item.relationship == "supports":
            new_c = prior_c
        else:
            new_c = min(0.40, prior_c + (0.05 if item.relationship == "supports" else -0.05))
            new_c = max(0.10, round(new_c, 3))
        hyp.confidence = new_c
        entry = RevisionEntry(prior_s, hyp.status, prior_c, new_c, item.evidence_id, "Model interpretation only; cannot independently exceed 0.40 or establish support.")
        hyp.revision_history.append(entry)
        return entry

    # Simulation cannot move status to 'supported'.
    if item.evidence_type == EvidenceType.DETERMINISTIC_SIMULATION:
        new_s = "tentative" if (item.relationship == "supports" and prior_s == "unresolved") else prior_s
        new_c = min(0.45, round(prior_c + (0.10 if item.relationship == "supports" else -0.10), 3))
        new_c = max(0.10, new_c)
        hyp.status, hyp.confidence = new_s, new_c
        entry = RevisionEntry(prior_s, new_s, prior_c, new_c, item.evidence_id, "Simulation evidence only; cannot establish real-world support.")
        hyp.revision_history.append(entry)
        return entry

    # Real external / direct observation evidence.
    if item.relationship == "contradicts":
        new_c = max(0.05, round(prior_c - 0.20, 3))
        new_s = "contradicted" if (item.direct_observation and item.verified) else "unresolved"
        hyp.status, hyp.confidence = new_s, new_c
        entry = RevisionEntry(prior_s, new_s, prior_c, new_c, item.evidence_id, f"Contradicted by {item.evidence_type.value} from '{item.source_ref}'.")
        hyp.revision_history.append(entry)
        return entry

    # Supports via direct/real evidence.
    boost = 0.30 if (item.direct_observation and item.verified) else 0.15
    cap = 0.50 if hyp.confounders else 0.85
    new_c = min(cap, round(prior_c + boost, 3))
    new_s = (
        "supported"
        if (item.direct_observation and item.verified and not hyp.confounders and new_c >= 0.50)
        else "tentative"
    )
    hyp.status, hyp.confidence = new_s, new_c
    reason = (
        f"Revised to '{new_s}' from {item.evidence_type.value} ({item.source_ref})."
        + (" Confounder limits confidence." if hyp.confounders else "")
    )
    entry = RevisionEntry(prior_s, new_s, prior_c, new_c, item.evidence_id, reason)
    hyp.revision_history.append(entry)
    return entry


def summarize_investigation_evidence(
    hypotheses: Sequence[ManagedHypothesis],
    evidence_items: Sequence[EvidenceItem],
) -> Dict[str, Any]:
    """Produce a compact, honest summary of hypotheses, revisions & evidence quality."""
    mark_duplicate_evidence(evidence_items)
    indep = [e for e in evidence_items if not e.is_duplicate and e.evidence_type != EvidenceType.LIVE_MODEL_INTERPRETATION]
    dups = [e for e in evidence_items if e.is_duplicate]
    model_only = [e for e in evidence_items if e.evidence_type == EvidenceType.LIVE_MODEL_INTERPRETATION]
    revisions = sum(len(h.revision_history) for h in hypotheses)
    supported = [h.hypothesis_id for h in hypotheses if h.status == "supported"]
    contradicted = [h.hypothesis_id for h in hypotheses if h.status == "contradicted"]
    unresolved = [h.hypothesis_id for h in hypotheses if h.status in ("unresolved", "tentative")]
    return {
        "hypothesis_count": len(hypotheses),
        "supported_ids": supported,
        "contradicted_ids": contradicted,
        "unresolved_ids": unresolved,
        "evidence_total": len(evidence_items),
        "independent_external_count": len(indep),
        "duplicate_count": len(dups),
        "model_interpretation_count": len(model_only),
        "total_revisions": revisions,
        "hypotheses": [h.to_dict() for h in hypotheses],
    }
