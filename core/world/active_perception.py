"""Active Perception & Uncertainty-Driven Observation for AETHRON (Phase 5.4).

Detects genuine knowledge gaps in the :class:`WorldModel`, prioritizes them
with transparent deterministic scoring, plans safe capability-aware next
observations, evaluates incoming evidence honestly, and prevents repeated
low-value observation requests.

Design invariants:
- Transparent deterministic prioritization (no formal Bayesian/entropy claims).
- Never manufactures uncertainty where no evidence of a gap exists.
- Camera observation remains explicitly user-controlled (no background capture).
- Never turns low-confidence model output into verified facts.
- Shadow World simulations are strictly labeled ``simulated=True, verified=False``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

# Canonical gap types.
GAP_UNKNOWN_ATTR = "unknown_attribute"
GAP_MISSING_REL = "missing_relationship"
GAP_LOW_CONFIDENCE = "low_confidence"
GAP_CONFLICT = "conflict"
GAP_STALE = "stale_observation"
GAP_UNVERIFIED = "unverified_interpretation"
GAP_GOAL_EVIDENCE = "missing_goal_evidence"

# Evidence evaluation outcomes.
EV_SUPPORTS = "supports"
EV_CONTRADICTS = "contradicts"
EV_NEW_INFO = "new_info"
EV_UNRESOLVED = "unresolved"
EV_AMBIGUOUS = "ambiguous_or_invalid"


@dataclass
class KnowledgeGap:
    """Structured uncertainty detected in the Personal World Model."""

    gap_id: str
    entity_name: str
    gap_type: str
    known: str
    unknown: str
    why_it_matters: str
    evidence_needed: str
    priority: float  # Transparent deterministic score in [0.0, 1.0].
    confidence: Optional[float] = None
    related_key: Optional[str] = None
    goal_relevant: bool = False
    provenance: str = "world_model_audit"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gap_id": self.gap_id,
            "entity_name": self.entity_name,
            "gap_type": self.gap_type,
            "known": self.known,
            "unknown": self.unknown,
            "why_it_matters": self.why_it_matters,
            "evidence_needed": self.evidence_needed,
            "priority": round(self.priority, 3),
            "confidence": round(self.confidence, 3) if self.confidence is not None else None,
            "related_key": self.related_key,
            "goal_relevant": self.goal_relevant,
            "provenance": self.provenance,
        }


def _score_gap(gap_type: str, goal_relevant: bool, confidence: Optional[float] = None) -> float:
    base = {
        GAP_CONFLICT: 0.85,
        GAP_GOAL_EVIDENCE: 0.80,
        GAP_STALE: 0.65,
        GAP_LOW_CONFIDENCE: 0.60,
        GAP_UNKNOWN_ATTR: 0.50,
        GAP_MISSING_REL: 0.45,
        GAP_UNVERIFIED: 0.40,
    }.get(gap_type, 0.35)
    score = base + (0.15 if goal_relevant else 0.0)
    if confidence is not None and confidence < 0.5:
        score += 0.05
    return min(1.0, round(score, 3))


def detect_knowledge_gaps(
    world_model: Any,
    *,
    expected_attributes: Optional[Dict[str, Sequence[str]]] = None,
    required_relationships: Optional[Sequence[Tuple[str, str, str]]] = None,
    goal_entities: Optional[Sequence[str]] = None,
    low_conf_threshold: float = 0.65,
) -> List[KnowledgeGap]:
    """Deterministically detect real knowledge gaps in ``world_model``."""
    if world_model is None:
        return []

    goal_set = {e.strip().lower() for e in (goal_entities or []) if e and e.strip()}
    gaps: List[KnowledgeGap] = []

    entities = world_model.list_entities(limit=200)
    entity_names = {e["name"].lower(): e["name"] for e in entities}

    # 1. Inspect existing facts for conflicts, staleness, low confidence, unverified status.
    facts = world_model.get_facts(include_inactive=False, limit=500)
    seen_conflicts: Set[Tuple[str, str]] = set()
    active_keys: Dict[str, Set[str]] = {}

    for f in facts:
        ename = f["entity_name"]
        ekey = f["key"]
        active_keys.setdefault(ename.lower(), set()).add(ekey)
        is_goal = ename.lower() in goal_set

        if f["status"] == "conflict":
            sig = (ename.lower(), ekey)
            if sig not in seen_conflicts:
                seen_conflicts.add(sig)
                gaps.append(KnowledgeGap(
                    gap_id=f"gap_{uuid.uuid4().hex[:8]}",
                    entity_name=ename,
                    gap_type=GAP_CONFLICT,
                    known=f"Conflicting values recorded for '{ename}.{ekey}'.",
                    unknown=f"Which value for '{ekey}' is currently accurate.",
                    why_it_matters="Conflicting facts can lead to unreliable decisions.",
                    evidence_needed="Authoritative observation or explicit user confirmation.",
                    priority=_score_gap(GAP_CONFLICT, is_goal, f["confidence"]),
                    confidence=f["confidence"],
                    related_key=ekey,
                    goal_relevant=is_goal,
                    provenance=f["source"],
                ))
            continue

        if not world_model.is_fresh(f):
            gaps.append(KnowledgeGap(
                gap_id=f"gap_{uuid.uuid4().hex[:8]}",
                entity_name=ename,
                gap_type=GAP_STALE,
                known=f"{ename}.{ekey} was previously '{f['value']}'.",
                unknown=f"Whether '{ekey}' is still current.",
                why_it_matters="Stale observations may no longer reflect the environment.",
                evidence_needed="Fresh observation or status check.",
                priority=_score_gap(GAP_STALE, is_goal, f["confidence"]),
                confidence=f["confidence"],
                related_key=ekey,
                goal_relevant=is_goal,
                provenance=f["source"],
            ))
        elif f["confidence"] < low_conf_threshold:
            gaps.append(KnowledgeGap(
                gap_id=f"gap_{uuid.uuid4().hex[:8]}",
                entity_name=ename,
                gap_type=GAP_LOW_CONFIDENCE,
                known=f"{ename}.{ekey} = '{f['value']}' (confidence={f['confidence']:.2f}).",
                unknown=f"Higher-confidence confirmation for '{ekey}'.",
                why_it_matters="Low-confidence knowledge should not drive consequential actions.",
                evidence_needed="Clearer observation, OCR read, or user confirmation.",
                priority=_score_gap(GAP_LOW_CONFIDENCE, is_goal, f["confidence"]),
                confidence=f["confidence"],
                related_key=ekey,
                goal_relevant=is_goal,
                provenance=f["source"],
            ))
        elif not f["verified"] and is_goal:
            gaps.append(KnowledgeGap(
                gap_id=f"gap_{uuid.uuid4().hex[:8]}",
                entity_name=ename,
                gap_type=GAP_UNVERIFIED,
                known=f"{ename}.{ekey} = '{f['value']}' (unverified).",
                unknown=f"Independent verification for goal-relevant fact '{ekey}'.",
                why_it_matters="Active goal depends on this unverified fact.",
                evidence_needed="Direct tool check, observation, or user confirmation.",
                priority=_score_gap(GAP_UNVERIFIED, is_goal, f["confidence"]),
                confidence=f["confidence"],
                related_key=ekey,
                goal_relevant=is_goal,
                provenance=f["source"],
            ))

    # 2. Expected attributes that are completely missing.
    for raw_ent, req_keys in (expected_attributes or {}).items():
        ent_label = entity_names.get(raw_ent.lower(), raw_ent)
        is_goal = raw_ent.lower() in goal_set
        present = active_keys.get(raw_ent.lower(), set())
        for rk in req_keys:
            norm_rk = rk.strip().lower()
            if norm_rk not in present:
                gtype = GAP_GOAL_EVIDENCE if is_goal else GAP_UNKNOWN_ATTR
                gaps.append(KnowledgeGap(
                    gap_id=f"gap_{uuid.uuid4().hex[:8]}",
                    entity_name=ent_label,
                    gap_type=gtype,
                    known=f"Entity '{ent_label}' exists in World Model.",
                    unknown=f"Attribute '{norm_rk}' is unknown.",
                    why_it_matters="Missing attribute needed to understand or act on this entity.",
                    evidence_needed=f"Observation or source providing '{ent_label}.{norm_rk}'.",
                    priority=_score_gap(gtype, is_goal),
                    related_key=norm_rk,
                    goal_relevant=is_goal,
                ))

    # 3. Missing required relationships.
    for src, rel, tgt in (required_relationships or []):
        rels = world_model.get_relationships(src)
        found = any(
            r["relation"] == rel.strip().lower() and r["target"].lower() == tgt.strip().lower()
            for r in rels
        )
        if not found:
            is_goal = (src.lower() in goal_set or tgt.lower() in goal_set)
            gaps.append(KnowledgeGap(
                gap_id=f"gap_{uuid.uuid4().hex[:8]}",
                entity_name=src,
                gap_type=GAP_MISSING_REL,
                known=f"Relationship '{src} -[{rel}]-> {tgt}' is not recorded.",
                unknown=f"Whether '{src}' has relationship '{rel}' with '{tgt}'.",
                why_it_matters="Relationship context helps planning and scene reasoning.",
                evidence_needed="Observation or explicit user statement confirming the link.",
                priority=_score_gap(GAP_MISSING_REL, is_goal),
                related_key=f"{rel}:{tgt}",
                goal_relevant=is_goal,
            ))

    gaps.sort(key=lambda g: g.priority, reverse=True)
    return gaps


@dataclass
class ObservationPlan:
    """Explicit, inspectable plan for gathering evidence to address a gap."""

    gap_id: str
    question: str
    method: str  # camera_vision | ocr_read | web_research | document_read | user_clarification | skip_already_attempted
    available: bool
    requires_permission: bool
    expected_info_value: float
    rationale: str
    fallback_method: str = "user_clarification"
    limitations: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gap_id": self.gap_id,
            "question": self.question,
            "method": self.method,
            "available": self.available,
            "requires_permission": self.requires_permission,
            "expected_info_value": round(self.expected_info_value, 3),
            "rationale": self.rationale,
            "fallback_method": self.fallback_method,
            "limitations": list(self.limitations),
        }


def plan_observation_for_gap(
    gap: KnowledgeGap,
    *,
    capabilities: Optional[Dict[str, Any]] = None,
    already_attempted: Optional[Set[str]] = None,
) -> ObservationPlan:
    """Choose a suitable, capability-aware observation plan for ``gap``."""
    caps = capabilities or {}
    attempted = already_attempted or set()
    key = (gap.related_key or "").lower()
    attempt_sig = f"{gap.entity_name.lower()}::{gap.related_key or gap.gap_type}"

    if attempt_sig in attempted:
        return ObservationPlan(
            gap_id=gap.gap_id,
            question=f"Already attempted observation for {gap.entity_name}.{gap.related_key or gap.gap_type}.",
            method="skip_already_attempted",
            available=False,
            requires_permission=False,
            expected_info_value=0.0,
            rationale="Avoiding repeated observation unlikely to change knowledge.",
            fallback_method="user_clarification",
        )

    cam_ok = bool(caps.get("camera_available", False))
    vision_ok = bool(caps.get("vision_available", False))
    ocr_ok = bool(caps.get("ocr_available", False))

    if any(w in key for w in ("label", "text", "brand", "ocr", "printed")):
        if ocr_ok and cam_ok:
            return ObservationPlan(
                gap_id=gap.gap_id,
                question=f"Read visible text/label for {gap.entity_name} ({gap.related_key}).",
                method="ocr_read",
                available=True,
                requires_permission=True,
                expected_info_value=gap.priority,
                rationale="Local OCR is suited for extracting printed text and labels.",
                fallback_method="user_clarification",
                limitations=["Requires explicit camera permission and clear lighting."],
            )
        return ObservationPlan(
            gap_id=gap.gap_id,
            question=f"Provide text/label information for {gap.entity_name}.",
            method="user_clarification",
            available=True,
            requires_permission=False,
            expected_info_value=min(1.0, gap.priority + 0.1),
            rationale="OCR or camera is unavailable; asking the user avoids guessing.",
            limitations=["Camera/OCR unavailable."],
        )

    if any(w in key for w in ("presence", "visible", "color", "state", "visual", "desk")):
        if cam_ok and vision_ok:
            return ObservationPlan(
                gap_id=gap.gap_id,
                question=f"Check whether {gap.entity_name} ({gap.related_key}) is currently visible.",
                method="camera_vision",
                available=True,
                requires_permission=True,
                expected_info_value=gap.priority,
                rationale="User-authorized camera observation can gather direct visual evidence.",
                fallback_method="user_clarification",
                limitations=["No background capture; single authorized frame only."],
            )
        return ObservationPlan(
            gap_id=gap.gap_id,
            question=f"Confirm current {gap.related_key or 'state'} of {gap.entity_name}.",
            method="user_clarification",
            available=True,
            requires_permission=False,
            expected_info_value=gap.priority,
            rationale="Camera or vision model is unavailable.",
            limitations=["Missing camera or vision model capability."],
        )

    return ObservationPlan(
        gap_id=gap.gap_id,
        question=f"Clarify '{gap.related_key or gap.gap_type}' for {gap.entity_name}.",
        method="user_clarification",
        available=True,
        requires_permission=False,
        expected_info_value=gap.priority,
        rationale="Explicit user input is the most reliable source for non-visual facts.",
    )


@dataclass
class EvidenceEvaluation:
    """Honest evaluation of whether new evidence resolved a knowledge gap."""

    gap_id: str
    outcome: str  # supports | contradicts | new_info | unresolved | ambiguous_or_invalid
    evidence_kind: str  # observed_evidence | model_interpretation | verified_fact | unresolved_uncertainty
    uncertainty_reduced: bool
    resolved: bool
    reason: str


def evaluate_evidence_for_gap(
    gap: KnowledgeGap,
    *,
    status: str = "ok",
    observed_value: Any = None,
    expected_value: Any = None,
    confidence: Optional[float] = None,
    verified: bool = False,
) -> EvidenceEvaluation:
    """Evaluate new observation evidence strictly without false resolution claims."""
    if status != "ok" or observed_value is None or str(observed_value).strip() == "":
        return EvidenceEvaluation(
            gap_id=gap.gap_id,
            outcome=EV_AMBIGUOUS,
            evidence_kind="unresolved_uncertainty",
            uncertainty_reduced=False,
            resolved=False,
            reason=f"Observation status='{status}' produced no usable evidence.",
        )

    if confidence is not None and confidence < 0.45:
        return EvidenceEvaluation(
            gap_id=gap.gap_id,
            outcome=EV_UNRESOLVED,
            evidence_kind="model_interpretation",
            uncertainty_reduced=False,
            resolved=False,
            reason=f"Confidence ({confidence:.2f}) is too low to resolve the gap.",
        )

    kind = "verified_fact" if verified else ("observed_evidence" if confidence is None or confidence >= 0.7 else "model_interpretation")

    if expected_value is not None:
        if str(observed_value).strip().lower() == str(expected_value).strip().lower():
            return EvidenceEvaluation(
                gap_id=gap.gap_id,
                outcome=EV_SUPPORTS,
                evidence_kind=kind,
                uncertainty_reduced=True,
                resolved=bool(verified),
                reason="Observation supports the expected value.",
            )
        return EvidenceEvaluation(
            gap_id=gap.gap_id,
            outcome=EV_CONTRADICTS,
            evidence_kind=kind,
            uncertainty_reduced=False,
            resolved=False,
            reason=f"Observation ({observed_value!r}) contradicts expected value ({expected_value!r}); preserve conflict.",
        )

    return EvidenceEvaluation(
        gap_id=gap.gap_id,
        outcome=EV_NEW_INFO,
        evidence_kind=kind,
        uncertainty_reduced=True,
        resolved=bool(verified),
        reason="Added relevant new information to address the gap.",
    )


def simulate_observation_plan(plan: ObservationPlan) -> Dict[str, Any]:
    """Deterministic Shadow World simulation of possible observation outcomes."""
    return {
        "simulated": True,
        "verified": False,
        "gap_id": plan.gap_id,
        "method": plan.method,
        "outcomes": {
            "if_succeeds": "May reduce uncertainty with new observed evidence (still unverified unless confirmed).",
            "if_fails": "Knowledge gap remains unresolved; fall back to " + plan.fallback_method + ".",
            "if_ambiguous": "Decision remains blocked or uncertain; do not overwrite existing trusted facts.",
        },
    }
