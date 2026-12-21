"""AETHRON Camera Perception & Visual Intelligence package (Phase 5.0)."""

from core.vision.camera import capture_frame, discover_cameras
from core.vision.inference import (
    RECOMMENDED_VISION_MODELS,
    VisionInferenceResult,
    capture_and_analyze,
    run_vision_inference,
    validate_image_file,
)
from core.vision.ocr import (
    OCRResult,
    OCRTextRegion,
    RECOMMENDED_OCR_ENGINES,
    check_ocr_capabilities,
    extract_text_from_image,
    is_text_or_label_question,
)
from core.vision.perception import (
    PerceptionDomain,
    VisualObservation,
    classify_visual_question,
    is_face_identity_request,
    perceive_image,
    record_visual_observation,
)
from core.vision.world_bridge import (
    SceneDiff,
    StructuredSceneObservation,
    build_shadow_world_from_observation,
    compare_observations,
    sync_observation_to_world_model,
    to_structured_observation,
)

__all__ = [
    "discover_cameras",
    "capture_frame",
    "RECOMMENDED_VISION_MODELS",
    "VisionInferenceResult",
    "validate_image_file",
    "run_vision_inference",
    "capture_and_analyze",
    "PerceptionDomain",
    "VisualObservation",
    "classify_visual_question",
    "is_face_identity_request",
    "perceive_image",
    "record_visual_observation",
]
