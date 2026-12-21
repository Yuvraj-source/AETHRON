"""Temporal Perception, Scene Comparison & Environmental Change Intelligence (Phase 8.7).

Compares discrete, user-triggered environmental observations over time without
continuous video monitoring, raw image retention, or parallel World Model state.

Epistemic invariants:
- Model-derived observations always carry ``verified=False``.
- Disappearing objects are reported as ``no_longer_observed`` (possible
  occlusion or camera FOV shift), never claimed physically removed.
- Position changes are downgraded to ``unknown`` when camera angle/movement
  changed or image quality is mismatched.
- Poor-quality or incomparable frames yield an honest ``inconclusive`` result.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

CLASS_OBSERVED_DIFF = "observed_difference"
CLASS_LIKELY_CHANGE = "likely_scene_change"
CLASS_CONFIRMED_CHANGE = "confirmed_change"
CLASS_UNKNOWN = "unknown"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm(s: str) -> str:
    return " ".join((s or "").strip().lower().split())


@dataclass
class TemporalObservation:
    observation_id: str
    timestamp: str = field(default_factory=_now_iso)
    source_type: str = "webcam"  # webcam | image_file | synthetic
    image_dimensions: str = "unknown"
    image_quality: Dict[str, Any] = field(default_factory=dict)
    entities: List[str] = field(default_factory=list)
    attributes: Dict[str, str] = field(default_factory=dict)
    positions: Dict[str, str] = field(default_factory=dict)
    ocr_text: str = ""
    description: str = ""
    camera_pose_hint: str = "default"
    lighting_hint: str = "normal"
    occluded_hint: bool = False
    confidence: float = 0.5
    uncertainty: str = ""
    user_context: str = ""
    verified: bool = False  # Hard invariant: perception is never verified ground truth.

    def __post_init__(self) -> None:
        self.verified = False
        self.confidence = max(0.0, min(1.0, float(self.confidence)))

    @property
    def quality_ok(self) -> bool:
        if not self.image_quality:
            return True
        return bool(self.image_quality.get("quality_ok", True))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SceneChange:
    change_id: str
    kind: str  # appeared | no_longer_observed | position | attribute | ocr | conflict | environmental
    subject: str
    classification: str  # observed_difference | likely_scene_change | confirmed_change | unknown
    before: Any = None
    after: Any = None
    confidence: float = 0.4
    reason: str = ""
    verified: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SceneComparisonResult:
    previous_id: str
    current_id: str
    comparable: bool
    inconclusive_reason: str = ""
    changes: List[SceneChange] = field(default_factory=list)
    newly_observed: List[str] = field(default_factory=list)
    no_longer_observed: List[str] = field(default_factory=list)
    position_changes: List[str] = field(default_factory=list)
    attribute_changes: List[str] = field(default_factory=list)
    ocr_changes: List[str] = field(default_factory=list)
    uncertain_differences: List[str] = field(default_factory=list)
    summary: str = ""
    verified: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TemporalPerceptionConfig:
    require_quality_ok: bool = True
    max_history: int = 20
    min_confidence_for_likely: float = 0.7


@dataclass
class TemporalPerceptionTrace:
    steps: List[str] = field(default_factory=list)
    latency_s: float = 0.0
    timestamp: str = field(default_factory=_now_iso)
    recorded_to_world_model: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TemporalPerceptionEngine:
    """Bounded, deterministic temporal scene comparison & World Model helper."""

    def __init__(self, config: Optional[TemporalPerceptionConfig] = None) -> None:
        self.config = config or TemporalPerceptionConfig()
        self._history: List[TemporalObservation] = []

    def add_observation(self, obs: TemporalObservation) -> None:
        self._history.append(obs)
        if len(self._history) > self.config.max_history:
            self._history = self._history[-self.config.max_history :]

    def list_history(self) -> List[TemporalObservation]:
        return list(self._history)

    def compare(
        self,
        previous: TemporalObservation,
        current: TemporalObservation,
        *,
        world_model: Optional[Any] = None,
        scene_entity: str = "WorkspaceScene",
    ) -> Tuple[SceneComparisonResult, TemporalPerceptionTrace]:
        t0 = time.monotonic()
        trace = TemporalPerceptionTrace()
        trace.steps.append(f"validate_comparability({previous.observation_id}->{current.observation_id})")

        # 1. Quality / comparability checks.
        if self.config.require_quality_ok and (not previous.quality_ok or not current.quality_ok):
            reason = "One or both observations have poor image quality (dark, glare, blur, or low resolution)."
            res = SceneComparisonResult(
                previous_id=previous.observation_id,
                current_id=current.observation_id,
                comparable=False,
                inconclusive_reason=reason,
                uncertain_differences=[reason],
                summary=f"Comparison inconclusive: {reason}",
            )
            trace.latency_s = round(time.monotonic() - t0, 4)
            return res, trace

        camera_moved = _norm(previous.camera_pose_hint) != _norm(current.camera_pose_hint)
        lighting_changed = _norm(previous.lighting_hint) != _norm(current.lighting_hint)
        occlusion_note = previous.occluded_hint or current.occluded_hint
        low_conf = min(previous.confidence, current.confidence) < self.config.min_confidence_for_likely

        prev_ents = {_norm(e): e for e in previous.entities if _norm(e)}
        curr_ents = {_norm(e): e for e in current.entities if _norm(e)}

        changes: List[SceneChange] = []
        newly: List[str] = []
        missing: List[str] = []
        pos_chg: List[str] = []
        attr_chg: List[str] = []
        ocr_chg: List[str] = []
        uncertain: List[str] = []

        if camera_moved:
            uncertain.append("Camera pose/angle changed between observations; position/visibility shifts may be viewpoint effects.")
        if lighting_changed:
            uncertain.append(f"Lighting changed ({previous.lighting_hint} -> {current.lighting_hint}); color/attribute shifts may be lighting effects.")
        if occlusion_note:
            uncertain.append("Possible occlusion reported; unobserved objects are not confirmed removed.")

        def _cls(strong_ok: bool) -> str:
            if camera_moved or occlusion_note:
                return CLASS_UNKNOWN
            if strong_ok and not low_conf and not lighting_changed:
                return CLASS_LIKELY_CHANGE
            return CLASS_OBSERVED_DIFF

        trace.steps.append("compare_entities")
        for key, label in curr_ents.items():
            if key not in prev_ents:
                newly.append(label)
                changes.append(SceneChange(
                    f"chg_{uuid.uuid4().hex[:8]}", "appeared", label,
                    _cls(True), before=None, after="observed",
                    confidence=round(min(current.confidence, 0.75), 3),
                    reason="Observed in current frame but not previous frame." + (" (camera angle changed)" if camera_moved else ""),
                ))

        for key, label in prev_ents.items():
            if key not in curr_ents:
                missing.append(label)
                # Never claim an object was physically removed solely from absence.
                changes.append(SceneChange(
                    f"chg_{uuid.uuid4().hex[:8]}", "no_longer_observed", label,
                    CLASS_UNKNOWN if (camera_moved or occlusion_note) else CLASS_OBSERVED_DIFF,
                    before="observed", after="not_observed",
                    confidence=round(min(previous.confidence, 0.55), 3),
                    reason="Not visible in current frame; could be moved, occluded, or outside camera field of view.",
                ))

        trace.steps.append("compare_positions_and_attributes")
        for key in set(previous.positions) | set(current.positions):
            p_val = previous.positions.get(key)
            c_val = current.positions.get(key)
            if p_val and c_val and _norm(p_val) != _norm(c_val):
                pos_chg.append(key)
                changes.append(SceneChange(
                    f"chg_{uuid.uuid4().hex[:8]}", "position", key,
                    CLASS_UNKNOWN if camera_moved else _cls(True),
                    before=p_val, after=c_val,
                    confidence=0.35 if camera_moved else round(min(previous.confidence, current.confidence), 3),
                    reason="Camera moved; cannot confirm object movement." if camera_moved else "Reported position changed between frames.",
                ))

        for key in set(previous.attributes) | set(current.attributes):
            p_val = previous.attributes.get(key)
            c_val = current.attributes.get(key)
            if p_val and c_val and _norm(p_val) != _norm(c_val):
                attr_chg.append(key)
                changes.append(SceneChange(
                    f"chg_{uuid.uuid4().hex[:8]}", "attribute", key,
                    CLASS_UNKNOWN if (camera_moved or occlusion_note) else (CLASS_OBSERVED_DIFF if lighting_changed else _cls(True)),
                    before=p_val, after=c_val,
                    confidence=0.40 if lighting_changed else round(min(previous.confidence, current.confidence), 3),
                    reason="Lighting shifted; attribute difference may be illumination." if lighting_changed else "Visible attribute differs.",
                ))

        trace.steps.append("compare_ocr")
        if _norm(previous.ocr_text) != _norm(current.ocr_text) and (previous.ocr_text or current.ocr_text):
            ocr_chg.append("ocr_text")
            changes.append(SceneChange(
                f"chg_{uuid.uuid4().hex[:8]}", "ocr", "visible_text",
                CLASS_OBSERVED_DIFF,
                before=previous.ocr_text, after=current.ocr_text,
                confidence=round(min(previous.confidence, current.confidence), 3),
                reason="Extracted OCR text differs between observations (unverified reading).",
            ))

        if not changes:
            summary = "No structured differences observed between these two frames."
        else:
            parts = []
            if newly:
                parts.append(f"newly observed: {', '.join(newly)}")
            if missing:
                parts.append(f"no longer observed (unconfirmed): {', '.join(missing)}")
            if pos_chg:
                parts.append(f"position differences: {', '.join(pos_chg)}")
            if attr_chg:
                parts.append(f"attribute differences: {', '.join(attr_chg)}")
            if ocr_chg:
                parts.append("OCR text changed")
            summary = "Temporal comparison (unverified): " + "; ".join(parts) + "."
            if uncertain:
                summary += " Uncertainty: " + " ".join(uncertain)

        res = SceneComparisonResult(
            previous_id=previous.observation_id,
            current_id=current.observation_id,
            comparable=True,
            changes=changes,
            newly_observed=newly,
            no_longer_observed=missing,
            position_changes=pos_chg,
            attribute_changes=attr_chg,
            ocr_changes=ocr_chg,
            uncertain_differences=uncertain,
            summary=summary,
            verified=False,
        )

        if world_model is not None:
            trace.steps.append("record_to_world_model")
            world_model.upsert_entity(scene_entity, "environment", summary="Temporally observed visual scene")
            world_model.record_fact(
                scene_entity,
                f"temporal_comparison_{current.observation_id}",
                res.summary[:500],
                fact_kind="observation",
                source=f"temporal:{previous.observation_id}->{current.observation_id}",
                confidence=round(min(previous.confidence, current.confidence), 3),
                verified=False,
            )
            trace.recorded_to_world_model = True

        trace.latency_s = round(time.monotonic() - t0, 4)
        return res, trace

    def previously_visible_objects(self) -> List[str]:
        seen: List[str] = []
        seen_norm = set()
        for obs in self._history[:-1] if len(self._history) > 1 else self._history:
            for e in obs.entities:
                ne = _norm(e)
                if ne and ne not in seen_norm:
                    seen_norm.add(ne)
                    seen.append(e)
        return seen

    def uncertain_environmental_info(self) -> List[str]:
        notes: List[str] = []
        for obs in self._history:
            if obs.uncertainty:
                notes.append(f"{obs.observation_id}: {obs.uncertainty}")
            if not obs.quality_ok:
                notes.append(f"{obs.observation_id}: poor image quality")
        return notes
