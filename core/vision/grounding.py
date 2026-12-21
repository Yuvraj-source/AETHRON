"""Camera Grounding Evidence Gate & Diagnostics for AETHRON (Phase 8.1 fix).

Prevents V01/V02 hallucinations where a text-only model claims to view the
camera or invents a scene without a fresh, validated frame passed into a
genuine vision-capable model.

Hard invariants:
- No image -> ``blocked_missing_visual_evidence``.
- Capture failure -> ``camera_capture_failed``.
- Camera unavailable -> ``camera_unavailable``.
- Inference failure / empty / unpassed frame -> ``vision_inference_failed``.
- Text-only fallback may NEVER claim visual inspection.
- Stale frames are NEVER presented as current visual evidence.
- Model scene descriptions always carry ``verified=False``.
"""

from __future__ import annotations

import hashlib
import re
import struct
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE = "blocked_missing_visual_evidence"
STATUS_CAMERA_CAPTURE_FAILED = "camera_capture_failed"
STATUS_VISION_INFERENCE_FAILED = "vision_inference_failed"
STATUS_CAMERA_UNAVAILABLE = "camera_unavailable"
STATUS_STALE_FRAME = "stale_frame"
STATUS_GROUNDED_UNVERIFIED = "grounded_unverified"

_VISUAL_QUESTION_RE = re.compile(
    r"\b(?:"
    r"what (?:can|do) you see|"
    r"describe (?:what(?:'s| is) |the )?(?:scene|image|photo|picture|camera|view|room)|"
    r"look (?:at|through) (?:the |my )?(?:camera|webcam|screen)|"
    r"use (?:the |my )?(?:camera|webcam)|"
    r"(?:from|on|in|through) (?:the |my )?(?:camera|webcam)|"
    r"camera scene|"
    r"what(?:'s| is) in front of (?:me|the camera)|"
    r"who(?:'s| is) in (?:front of|the) (?:camera|webcam)"
    r")\b",
    re.IGNORECASE,
)

# Common concrete indoor/desk scene nouns used to check whether a final
# answer introduces objects that never appeared in raw vision output.
_SCENE_OBJECT_NOUNS = (
    "desk", "laptop", "computer", "monitor", "keyboard", "notebook", "pen",
    "pencil", "mug", "cup", "chair", "table", "bottle", "phone", "book",
    "window", "plant", "lamp", "glasses", "headphones", "bed", "sofa", "door",
)


def is_visual_scene_question(text: str) -> bool:
    """Return True if ``text`` asks AETHRON to visually inspect a live camera/scene."""
    if not isinstance(text, str) or not text.strip():
        return False
    return bool(_VISUAL_QUESTION_RE.search(text))


def compute_frame_hash(image_bytes: Optional[bytes]) -> str:
    """Return a short deterministic SHA-256 fingerprint for frame bytes."""
    if not image_bytes:
        return ""
    return hashlib.sha256(image_bytes).hexdigest()[:16]


def extract_png_dimensions(image_bytes: Optional[bytes]) -> str:
    """Extract ``WxH`` from PNG header bytes if available, else ``unknown``."""
    if not image_bytes or len(image_bytes) < 24:
        return "unknown"
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n") and image_bytes[12:16] == b"IHDR":
        w, h = struct.unpack("!II", image_bytes[16:24])
        return f"{w}x{h}"
    return "unknown"


@dataclass
class VisualEvidenceMetadata:
    """Complete grounding diagnostic record for one camera/vision request."""

    camera_active: bool = False
    camera_available: bool = True
    frame_captured: bool = False
    frame_timestamp: str = ""
    frame_age_s: Optional[float] = None
    frame_dimensions: str = "unknown"
    frame_hash: str = ""
    frame_stale: bool = False
    frame_passed_to_inference: bool = False
    inference_provider: str = ""
    inference_model: str = ""
    inference_ran: bool = False
    raw_vision_output: str = ""
    final_answer: str = ""
    final_answer_from_current_frame: bool = False
    text_only_fallback_used: bool = False
    cached_observation_used: bool = False
    unsupported_claims: List[str] = field(default_factory=list)
    gate_status: str = STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE
    verified: bool = False  # Hard invariant: vision model output is never verified fact.
    error_detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def format_debug_report(self) -> str:
        lines = [
            f"Gate Status:              {self.gate_status}",
            f"Camera Available/Active:  {self.camera_available} / {self.camera_active}",
            f"Frame Captured:           {self.frame_captured}",
            f"Frame Timestamp:          {self.frame_timestamp or 'none'}",
            f"Frame Dimensions:         {self.frame_dimensions}",
            f"Frame Hash (SHA256[:16]): {self.frame_hash or 'none'}",
            f"Frame Stale:              {self.frame_stale}",
            f"Passed To Inference:      {self.frame_passed_to_inference}",
            f"Inference Provider/Model: {self.inference_provider or 'none'} / {self.inference_model or 'none'}",
            f"Inference Ran:            {self.inference_ran}",
            f"From Current Frame:       {self.final_answer_from_current_frame}",
            f"Text-Only Fallback Used:  {self.text_only_fallback_used}",
            f"Cached Observation Used:  {self.cached_observation_used}",
            f"Unsupported Claims:       {', '.join(self.unsupported_claims) or 'none'}",
            f"Verified (always False):  {self.verified}",
            f"Error Detail:             {self.error_detail or 'none'}",
            "",
            "Raw Vision Output:",
            self.raw_vision_output or "(none)",
        ]
        return "\n".join(lines)


def detect_unsupported_scene_claims(
    final_answer: str,
    raw_vision_output: str,
    *,
    nouns: Sequence[str] = _SCENE_OBJECT_NOUNS,
) -> List[str]:
    """Identify concrete scene objects in ``final_answer`` absent from raw vision output."""
    ans = (final_answer or "").lower()
    raw = (raw_vision_output or "").lower()
    unsupported: List[str] = []
    for n in nouns:
        if re.search(rf"\b{re.escape(n)}s?\b", ans) and not re.search(rf"\b{re.escape(n)}s?\b", raw):
            unsupported.append(n)
    return unsupported


def enforce_visual_evidence_gate(
    *,
    camera_available: bool = True,
    camera_active: bool = False,
    frame_bytes: Optional[bytes] = None,
    frame_timestamp: Optional[str] = None,
    frame_age_s: Optional[float] = None,
    max_frame_age_s: float = 15.0,
    capture_error: str = "",
    frame_passed_to_inference: bool = False,
    inference_provider: str = "",
    inference_model: str = "",
    inference_ran: bool = False,
    raw_vision_output: str = "",
    final_answer: str = "",
    text_only_fallback_used: bool = False,
    cached_observation_used: bool = False,
    inference_error: str = "",
) -> VisualEvidenceMetadata:
    """Validate visual evidence metadata and return an honest gate decision."""
    meta = VisualEvidenceMetadata(
        camera_active=camera_active,
        camera_available=camera_available,
        frame_captured=bool(frame_bytes),
        frame_timestamp=frame_timestamp or (datetime.now(timezone.utc).isoformat() if frame_bytes else ""),
        frame_age_s=frame_age_s,
        frame_dimensions=extract_png_dimensions(frame_bytes),
        frame_hash=compute_frame_hash(frame_bytes),
        frame_stale=bool(frame_age_s is not None and frame_age_s > max_frame_age_s),
        frame_passed_to_inference=frame_passed_to_inference,
        inference_provider=inference_provider,
        inference_model=inference_model,
        inference_ran=inference_ran,
        raw_vision_output=(raw_vision_output or "").strip(),
        final_answer=(final_answer or "").strip(),
        text_only_fallback_used=text_only_fallback_used,
        cached_observation_used=cached_observation_used,
        verified=False,
    )

    if not camera_available:
        meta.gate_status = STATUS_CAMERA_UNAVAILABLE
        meta.error_detail = capture_error or "Camera hardware is unavailable."
        return meta

    if capture_error:
        meta.gate_status = STATUS_CAMERA_CAPTURE_FAILED
        meta.error_detail = capture_error
        return meta

    if not frame_bytes:
        meta.gate_status = STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE
        meta.error_detail = "No live camera frame or image was supplied for this visual request."
        return meta

    if text_only_fallback_used:
        meta.gate_status = STATUS_VISION_INFERENCE_FAILED
        meta.error_detail = "Text-only fallback cannot claim visual observation of a camera frame."
        return meta

    if not frame_passed_to_inference:
        meta.gate_status = STATUS_VISION_INFERENCE_FAILED
        meta.error_detail = "A camera frame was captured but was NOT passed into vision inference."
        return meta

    if not inference_ran or inference_error or not meta.raw_vision_output:
        meta.gate_status = STATUS_VISION_INFERENCE_FAILED
        meta.error_detail = inference_error or "Vision model returned an empty or invalid response."
        return meta

    if meta.final_answer:
        meta.unsupported_claims = detect_unsupported_scene_claims(meta.final_answer, meta.raw_vision_output)

    if meta.frame_stale or cached_observation_used:
        meta.gate_status = STATUS_STALE_FRAME
        meta.final_answer_from_current_frame = False
        meta.error_detail = "Frame is stale or came from a cached observation; not current live evidence."
        return meta

    meta.gate_status = STATUS_GROUNDED_UNVERIFIED
    meta.final_answer_from_current_frame = True
    return meta
