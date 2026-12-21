"""Structured visual perception & World Model integration (Phase 5.0).

Reuses :mod:`core.automation.vision` for capability probing and image transport.

Privacy & epistemic invariants:
- No face identity recognition: visible human description only.
- Never sends images to text-only models (e.g. ``llama3.2:3b``).
- Vision model interpretations always have ``verified=False``.
- Medical / plant-disease abnormality notes carry an explicit non-diagnostic disclaimer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import json
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Optional

from core.automation.vision import analyze_image, check_vision_capabilities, is_vision_model_name


class PerceptionDomain(str, Enum):
    """Target domain for visual analysis."""

    SCENE = "scene"
    HUMAN_OBSERVATION = "human_observation"
    PLANT_BOTANICAL = "plant_botanical"
    OBJECT_EQUIPMENT = "object_equipment"
    ABNORMALITY_CHECK = "abnormality_check"


_FACE_IDENTITY_RE = re.compile(
    r"\b(?:who\s+is\s+(?:this|that)\s+person|identify\s+(?:this|that|the)\s+(?:face|person)|"
    r"recognize\s+(?:this|that|the)\s+face|what(?:'s| is)\s+(?:his|her|their)\s+name|"
    r"face\s+recognition|facial\s+identity)\b",
    re.IGNORECASE,
)
_PLANT_RE = re.compile(r"\b(?:plant|flower|leaf|leaves|fruit|tree|crop|species|petal|stem)\b", re.IGNORECASE)
_HUMAN_RE = re.compile(r"\b(?:person|people|human|clothing|posture|wearing|doing|activity)\b", re.IGNORECASE)
_ABNORMAL_RE = re.compile(r"\b(?:disease|sick|damage[d]?|injury|rash|rot|blight|abnormal|defect|broken|mold)\b", re.IGNORECASE)
_OBJECT_RE = re.compile(r"\b(?:object|tool|appliance|device|equipment|machine|item)\b", re.IGNORECASE)

_DOMAIN_PROMPTS: Dict[PerceptionDomain, str] = {
    PerceptionDomain.SCENE: (
        "Describe what is visible in this scene concisely, including key objects and activities."
    ),
    PerceptionDomain.HUMAN_OBSERVATION: (
        "Describe only visible appearance, clothing, posture, and scene activity. "
        "Do NOT attempt to identify the person by name."
    ),
    PerceptionDomain.PLANT_BOTANICAL: (
        "Identify the likely plant, flower, leaf, fruit, or tree type with confidence and "
        "alternative matches. Mention any visible uncertainty."
    ),
    PerceptionDomain.OBJECT_EQUIPMENT: (
        "Identify visible objects, appliances, tools, or equipment and their apparent state."
    ),
    PerceptionDomain.ABNORMALITY_CHECK: (
        "Describe visible abnormalities, damage, or discoloration carefully. "
        "Do NOT give a confirmed medical or plant disease diagnosis."
    ),
}

_NON_DIAGNOSTIC_DISCLAIMER = (
    "Visual observation only — not a confirmed medical, veterinary, or plant disease diagnosis."
)


def is_face_identity_request(question: str) -> bool:
    """Return True if ``question`` asks for facial identity recognition."""
    if not isinstance(question, str) or not question.strip():
        return False
    return bool(_FACE_IDENTITY_RE.search(question))


def classify_visual_question(question: str) -> PerceptionDomain:
    """Route natural visual questions to an appropriate perception domain."""
    text = (question or "").strip()
    if _ABNORMAL_RE.search(text):
        return PerceptionDomain.ABNORMALITY_CHECK
    if _PLANT_RE.search(text):
        return PerceptionDomain.PLANT_BOTANICAL
    if _HUMAN_RE.search(text):
        return PerceptionDomain.HUMAN_OBSERVATION
    if _OBJECT_RE.search(text):
        return PerceptionDomain.OBJECT_EQUIPMENT
    return PerceptionDomain.SCENE


@dataclass
class VisualObservation:
    """Structured result of perceiving an image or camera frame."""

    status: str  # ok | unavailable | privacy_blocked | failed
    domain: PerceptionDomain
    question: str
    summary: str = ""
    observations: List[str] = field(default_factory=list)
    alternatives: List[str] = field(default_factory=list)
    abnormality_note: Optional[str] = None
    disclaimer: Optional[str] = None
    model: Optional[str] = None
    provider: str = "ollama"
    confidence: float = 0.0
    verified: bool = False  # Hard invariant: model vision output is unverified interpretation.
    error: Optional[str] = None
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "domain": self.domain.value,
            "question": self.question,
            "summary": self.summary,
            "observations": list(self.observations),
            "alternatives": list(self.alternatives),
            "abnormality_note": self.abnormality_note,
            "disclaimer": self.disclaimer,
            "model": self.model,
            "provider": self.provider,
            "confidence": round(self.confidence, 3),
            "verified": False,
            "error": self.error,
            "timestamp": self.timestamp,
        }


def perceive_image(
    image_path: str | Path,
    question: str = "Describe what you see.",
    *,
    domain: Optional[PerceptionDomain] = None,
    model: Optional[str] = None,
    analyzer: Optional[Callable[..., Dict[str, Any]]] = None,
    delete_after: bool = False,
) -> VisualObservation:
    """Analyze an image safely using a vision-capable model only."""
    chosen_domain = domain or classify_visual_question(question)

    if is_face_identity_request(question):
        return VisualObservation(
            status="privacy_blocked",
            domain=chosen_domain,
            question=question,
            error=(
                "Face identity recognition is disabled for privacy. "
                "I can describe visible appearance, clothing, posture, and scene context instead."
            ),
            verified=False,
        )

    if model is not None and not is_vision_model_name(model):
        return VisualObservation(
            status="unavailable",
            domain=chosen_domain,
            question=question,
            model=model,
            error=(
                f"Model '{model}' is text-only and cannot analyze images. "
                "Install a vision model (e.g. llama3.2-vision or llava)."
            ),
            verified=False,
        )

    path = Path(image_path)
    prompt = f"{_DOMAIN_PROMPTS[chosen_domain]}\nUser question: {question.strip()}"
    run_fn = analyzer or analyze_image
    try:
        raw = run_fn(path, prompt=prompt, model=model)
    finally:
        if delete_after and path.is_file():
            try:
                path.unlink()
            except Exception:
                pass

    disclaimer = (
        _NON_DIAGNOSTIC_DISCLAIMER
        if chosen_domain in (PerceptionDomain.ABNORMALITY_CHECK, PerceptionDomain.PLANT_BOTANICAL)
        else None
    )

    if raw.get("status") != "ok":
        return VisualObservation(
            status=str(raw.get("status") or "failed"),
            domain=chosen_domain,
            question=question,
            model=raw.get("model"),
            disclaimer=disclaimer,
            error=raw.get("error") or "Vision analysis failed.",
            verified=False,
        )

    desc = str(raw.get("description") or "").strip()
    return VisualObservation(
        status="ok",
        domain=chosen_domain,
        question=question,
        summary=desc,
        observations=[desc] if desc else [],
        disclaimer=disclaimer,
        model=raw.get("model"),
        confidence=0.6,  # Uncalibrated model perception estimate.
        verified=False,
    )


def record_visual_observation(
    world_model: Any,
    entity_name: str,
    observation: VisualObservation,
    *,
    fact_key: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Store a successful visual observation in the World Model (always ``verified=False``)."""
    if world_model is None or observation.status != "ok" or not observation.summary:
        return None
    key = fact_key or f"visual_{observation.domain.value}"
    source = f"vision:{observation.provider}:{observation.model or 'unknown'}"
    return world_model.record_fact(
        entity_name,
        key,
        observation.summary[:500],
        fact_kind="observation",
        source=source,
        confidence=observation.confidence,
        verified=False,  # Visual model interpretations never become verified ground truth.
    )
