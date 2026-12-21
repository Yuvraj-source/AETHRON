"""AETHRON Camera Perception & Visual Intelligence package (Phase 5.0)."""

from core.vision.camera import capture_frame, discover_cameras
from core.vision.perception import (
    PerceptionDomain,
    VisualObservation,
    classify_visual_question,
    is_face_identity_request,
    perceive_image,
    record_visual_observation,
)

__all__ = [
    "discover_cameras",
    "capture_frame",
    "PerceptionDomain",
    "VisualObservation",
    "classify_visual_question",
    "is_face_identity_request",
    "perceive_image",
    "record_visual_observation",
]
