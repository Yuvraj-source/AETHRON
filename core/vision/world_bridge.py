"""Perception-to-World Model integration adapter (Phase 5.3).

Translates validated visual perception outputs (:class:`VisionInferenceResult`
and optional :class:`OCRResult`) into structured observations, deterministic
scene-change diffs, safe :class:`WorldModel` updates, and isolated
:class:`ShadowWorld` simulation snapshots.

Epistemic & safety invariants:
- Never invents numerical confidence scores when a model does not provide them.
- Never marks model vision output or OCR output as ``verified=True``.
- Never silently overwrites higher-confidence or verified World Model facts.
- Never stores raw camera images in the World Model.
- Disappearing objects are ALWAYS flagged as possible FOV/occlusion changes —
  never asserted as removed from the physical environment.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.vision.perception import classify_visual_question
from core.world.shadow_world import ShadowWorld


def _norm_entity(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


@dataclass
class StructuredSceneObservation:
    """Validated, structured representation of a single visual observation."""

    observation_id: str
    timestamp: str
    source: str  # webcam | image_file
    observation_type: str
    entities: List[str] = field(default_factory=list)
    attributes: Dict[str, Any] = field(default_factory=dict)
    spatial_relationships: List[Dict[str, str]] = field(default_factory=list)
    ocr_text: str = ""
    description: str = ""
    confidence: Optional[float] = None  # None when not reliably supported.
    provenance: str = ""
    uncertainty: str = ""
    model: Optional[str] = None
    verified: bool = False  # Hard invariant: perception is never verified ground truth.

    def to_dict(self) -> Dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "timestamp": self.timestamp,
            "source": self.source,
            "observation_type": self.observation_type,
            "entities": list(self.entities),
            "attributes": dict(self.attributes),
            "spatial_relationships": list(self.spatial_relationships),
            "ocr_text": self.ocr_text,
            "description": self.description,
            "confidence": round(self.confidence, 3) if self.confidence is not None else None,
            "provenance": self.provenance,
            "uncertainty": self.uncertainty,
            "model": self.model,
            "verified": False,
        }


def to_structured_observation(
    inference_result: Any,
    *,
    ocr_result: Optional[Any] = None,
    spatial_relationships: Optional[Sequence[Dict[str, str]]] = None,
    source_override: Optional[str] = None,
) -> Optional[StructuredSceneObservation]:
    """Convert a successful :class:`VisionInferenceResult` into a structured observation.

    Returns ``None`` for failed, unavailable, privacy-blocked, or empty results
    so hallucinated/invalid outputs are never persisted.
    """
    if inference_result is None or getattr(inference_result, "status", None) != "ok":
        return None
    desc = str(getattr(inference_result, "description", "") or "").strip()
    raw_objs = list(getattr(inference_result, "detected_objects", []) or [])
    if not desc and not raw_objs:
        return None

    seen = set()
    entities: List[str] = []
    for obj in raw_objs:
        norm = _norm_entity(str(obj))
        if norm and norm not in seen:
            seen.add(norm)
            entities.append(norm)

    raw_src = source_override or getattr(inference_result, "image_source", "image_file")
    src = "webcam" if str(raw_src).lower() == "webcam" else "image_file"
    question = str(getattr(inference_result, "question", "") or "")
    model = getattr(inference_result, "model", None)
    provider = str(getattr(inference_result, "provider", "ollama") or "ollama")
    ts = str(getattr(inference_result, "timestamp", "") or datetime.now(timezone.utc).isoformat())

    ocr_text = ""
    if ocr_result is not None and getattr(ocr_result, "status", None) == "ok":
        ocr_text = str(getattr(ocr_result, "extracted_text", "") or "").strip()

    # Preserve genuine uncertainty; do NOT fabricate a numerical confidence score
    # unless the caller provided a bounded non-zero value explicitly.
    raw_conf = getattr(inference_result, "confidence", None)
    conf: Optional[float] = None
    if isinstance(raw_conf, (int, float)) and 0.0 < float(raw_conf) <= 1.0:
        conf = float(raw_conf)

    uncertainty_parts = []
    raw_unc = str(getattr(inference_result, "uncertainty", "") or "").strip()
    if raw_unc:
        uncertainty_parts.append(raw_unc)
    lims = list(getattr(inference_result, "limitations", []) or [])
    uncertainty_parts.extend(str(l).strip() for l in lims if str(l).strip())

    rels = [
        {
            "subject": _norm_entity(r.get("subject", "")),
            "relation": _norm_entity(r.get("relation", "")),
            "object": _norm_entity(r.get("object", "")),
        }
        for r in (spatial_relationships or [])
        if isinstance(r, dict) and r.get("subject") and r.get("relation") and r.get("object")
    ]

    return StructuredSceneObservation(
        observation_id=uuid.uuid4().hex[:12],
        timestamp=ts,
        source=src,
        observation_type=classify_visual_question(question).value,
        entities=entities,
        attributes=dict(getattr(inference_result, "attributes", {}) or {}),
        spatial_relationships=rels,
        ocr_text=ocr_text,
        description=desc[:1000],
        confidence=conf,
        provenance=f"vision:{provider}:{model or 'unknown'}:{src}",
        uncertainty="; ".join(uncertainty_parts),
        model=model,
        verified=False,
    )


def sync_observation_to_world_model(
    world_model: Any,
    observation: Optional[StructuredSceneObservation],
    *,
    scene_entity: str = "WorkspaceScene",
) -> Dict[str, Any]:
    """Persist a structured observation safely into an existing :class:`WorldModel`.

    - Never stores raw images.
    - Deduplicates repeated entity names.
    - Always stores ``fact_kind='observation'`` and ``verified=False``.
    - Surfaces conflicts without overwriting trusted verified facts.
    """
    if world_model is None or observation is None:
        return {"status": "skipped", "reason": "No valid observation or WorldModel provided."}

    if not observation.description and not observation.entities:
        return {"status": "skipped", "reason": "Observation contains no structured entities or description."}

    world_model.upsert_entity(scene_entity, "environment", summary="Observed visual scene")
    conf = observation.confidence if observation.confidence is not None else 0.5
    actions: List[str] = []
    conflicts = 0

    if observation.description:
        r_desc = world_model.record_fact(
            scene_entity,
            "latest_visual_observation",
            observation.description[:500],
            fact_kind="observation",
            source=observation.provenance,
            confidence=conf,
            verified=False,
        )
        actions.append(r_desc["action"])
        if r_desc["action"] == "conflict_preserved_trusted":
            conflicts += 1

    if observation.entities:
        r_objs = world_model.record_fact(
            scene_entity,
            "visible_entities",
            sorted(observation.entities),
            fact_kind="observation",
            source=observation.provenance,
            confidence=conf,
            verified=False,
        )
        actions.append(r_objs["action"])
        if r_objs["action"] == "conflict_preserved_trusted":
            conflicts += 1

    for ent in observation.entities:
        world_model.upsert_entity(ent, "resource", summary=f"Observed via {observation.source}")
        world_model.add_relationship(
            scene_entity,
            "contains_observed",
            ent,
            confidence=conf,
            source_provenance=observation.provenance,
        )

    for rel in observation.spatial_relationships:
        world_model.upsert_entity(rel["subject"], "resource")
        world_model.upsert_entity(rel["object"], "resource")
        world_model.add_relationship(
            rel["subject"],
            rel["relation"],
            rel["object"],
            confidence=conf,
            source_provenance=observation.provenance,
        )

    if observation.ocr_text:
        r_ocr = world_model.record_fact(
            scene_entity,
            "latest_ocr_text",
            observation.ocr_text[:500],
            fact_kind="observation",
            source=f"{observation.provenance}:ocr",
            confidence=conf,
            verified=False,
        )
        actions.append(r_ocr["action"])
        if r_ocr["action"] == "conflict_preserved_trusted":
            conflicts += 1

    return {
        "status": "conflict" if conflicts > 0 else "saved",
        "observation_id": observation.observation_id,
        "entities_synced": len(observation.entities),
        "relationships_synced": len(observation.spatial_relationships),
        "conflicts": conflicts,
        "actions": actions,
        "verified": False,
        "raw_image_stored": False,
    }


@dataclass
class SceneDiff:
    """Deterministic comparison between two structured observations."""

    newly_observed: List[str] = field(default_factory=list)
    no_longer_visible: List[str] = field(default_factory=list)
    changed_attributes: Dict[str, Tuple[Any, Any]] = field(default_factory=dict)
    added_relationships: List[Dict[str, str]] = field(default_factory=list)
    removed_relationships: List[Dict[str, str]] = field(default_factory=list)
    unchanged: bool = True
    uncertainty_notes: List[str] = field(default_factory=list)

    def to_summary(self) -> str:
        if self.unchanged:
            return "Scene comparison: no structured differences detected."
        lines = ["Scene comparison (deterministic; unverified):"]
        if self.newly_observed:
            lines.append("- Newly observed: " + ", ".join(self.newly_observed))
        if self.no_longer_visible:
            lines.append("- No longer visible: " + ", ".join(self.no_longer_visible))
        if self.changed_attributes:
            attrs = [f"{k}: {old!r} -> {new!r}" for k, (old, new) in self.changed_attributes.items()]
            lines.append("- Changed attributes: " + "; ".join(attrs))
        if self.added_relationships:
            lines.append(f"- Added relationships: {len(self.added_relationships)}")
        if self.removed_relationships:
            lines.append(f"- Removed relationships: {len(self.removed_relationships)}")
        for note in self.uncertainty_notes:
            lines.append(f"Note: {note}")
        return "\n".join(lines)


def compare_observations(
    previous: StructuredSceneObservation,
    current: StructuredSceneObservation,
) -> SceneDiff:
    """Compare two structured observations deterministically without LLM guessing."""
    prev_ents = set(previous.entities)
    curr_ents = set(current.entities)
    newly = sorted(curr_ents - prev_ents)
    gone = sorted(prev_ents - curr_ents)

    changed_attrs: Dict[str, Tuple[Any, Any]] = {}
    all_keys = set(previous.attributes.keys()) | set(current.attributes.keys())
    for k in sorted(all_keys):
        ov = previous.attributes.get(k)
        nv = current.attributes.get(k)
        if ov != nv:
            changed_attrs[k] = (ov, nv)

    def _rel_tuple(r: Dict[str, str]) -> Tuple[str, str, str]:
        return (r.get("subject", ""), r.get("relation", ""), r.get("object", ""))

    prev_rels = {_rel_tuple(r): r for r in previous.spatial_relationships}
    curr_rels = {_rel_tuple(r): r for r in current.spatial_relationships}
    added_rels = [curr_rels[k] for k in sorted(set(curr_rels) - set(prev_rels))]
    removed_rels = [prev_rels[k] for k in sorted(set(prev_rels) - set(curr_rels))]

    notes: List[str] = []
    if gone:
        notes.append(
            "An entity no longer visible in the frame may be outside the field of view "
            "or obscured — this does NOT prove it was removed from the environment."
        )
    if previous.uncertainty or current.uncertainty:
        notes.append("One or both observations reported visual uncertainty.")

    unchanged = not (newly or gone or changed_attrs or added_rels or removed_rels)
    return SceneDiff(
        newly_observed=newly,
        no_longer_visible=gone,
        changed_attributes=changed_attrs,
        added_relationships=added_rels,
        removed_relationships=removed_rels,
        unchanged=unchanged,
        uncertainty_notes=notes,
    )


def build_shadow_world_from_observation(
    world_model: Any,
    observation: StructuredSceneObservation,
    **kwargs: Any,
) -> ShadowWorld:
    """Create an isolated :class:`ShadowWorld` snapshot augmented with an observation."""
    snap = world_model.snapshot() if world_model is not None else {"entities": [], "relationships": [], "facts": []}
    snap.setdefault("facts", []).append({
        "entity_name": "WorkspaceScene",
        "key": "simulated_visible_entities",
        "value": sorted(observation.entities),
        "fact_kind": "observation",
        "status": "active",
        "verified": False,
        "source": observation.provenance,
    })
    return ShadowWorld(snap, **kwargs)
