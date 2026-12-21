"""Integrated Visual Question Router & OCR-Aware Perception (Phase 8.2).

Routes natural-language camera/image questions deterministically across:
- ``scene_description``          -> Moondream vision inference
- ``object_recognition``         -> Moondream vision inference
- ``text_reading``               -> Existing local OCR engine first (no Moondream transcription)
- ``mixed_visual_text``          -> Both Moondream + OCR on the exact same frame
- ``ambiguous_visual_question``  -> Conservative Moondream scene description with uncertainty note

Hard invariants:
- Never substitutes stale frames or cached OCR results silently.
- Never fabricates missing text or claims OCR alone proves product identity.
- Never exposes raw numeric bounding-box coordinates as successful answers.
- Always marks model/OCR outputs ``verified=False``.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.vision.grounding import (
    STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE,
    STATUS_CAMERA_UNAVAILABLE,
    STATUS_STALE_FRAME,
    compute_frame_hash,
    extract_png_dimensions,
)
from core.vision.inference import run_vision_inference
from core.vision.ocr import extract_text_from_image

TASK_SCENE_DESCRIPTION = "scene_description"
TASK_OBJECT_RECOGNITION = "object_recognition"
TASK_TEXT_READING = "text_reading"
TASK_MIXED_VISUAL_TEXT = "mixed_visual_text"
TASK_AMBIGUOUS = "ambiguous_visual_question"

_TEXT_INTENT_RE = re.compile(
    r"\b(?:"
    r"read(?:ing)?|transcrib\w*|text|words?|printed|written|handwrit\w*|"
    r"label|packaging|sign|screen|caption|title|"
    r"expiry|expir\w*|batch|price|ingredients?|brand\s+name|"
    r"what\s+does\s+(?:it|(?:this|that|the)(?:\s+\w+)?)\s+say|"
    r"says?\s+on|written\s+on|printed\s+on"
    r")\b",
    re.IGNORECASE,
)
_OBJECT_INTENT_RE = re.compile(
    r"\b(?:"
    r"identify|what\s+object|what\s+is\s+this|what\s+am\s+i\s+holding|"
    r"product|holding|colou?r|shape|appliance|tool|device|plant|flower|fruit|bottle|box|container"
    r")\b",
    re.IGNORECASE,
)
_SCENE_INTENT_RE = re.compile(
    r"\b(?:"
    r"describe|scene|room|background|surroundings|what\s+(?:can|do)\s+you\s+see|"
    r"what(?:'s| is)\s+in\s+(?:the|this)\s+(?:image|photo|picture|frame|room|scene)"
    r")\b",
    re.IGNORECASE,
)
_BOTH_CONNECTOR_RE = re.compile(r"\band\b|\bplus\b|\balso\b", re.IGNORECASE)


def classify_visual_question_route(question: str) -> str:
    """Deterministically classify a visual question into a Phase 8.2 route."""
    q = (question or "").strip()
    if len(q) < 4:
        return TASK_AMBIGUOUS

    has_text = bool(_TEXT_INTENT_RE.search(q))
    has_obj = bool(_OBJECT_INTENT_RE.search(q))
    has_scene = bool(_SCENE_INTENT_RE.search(q))
    explicit_both = has_text and (has_obj or has_scene) and (
        bool(_BOTH_CONNECTOR_RE.search(q))
        or re.search(r"\bidentify\b.*\b(?:label|text|brand|read)\b", q, re.IGNORECASE) is not None
        or re.search(r"\bdescribe\b.*\b(?:label|text|brand|read)\b", q, re.IGNORECASE) is not None
    )

    if explicit_both:
        return TASK_MIXED_VISUAL_TEXT
    if has_text and re.search(r"\b(?:read|text|words?|expiry|expir\w*|ingredients?|say|printed|written|handwrit\w*)\b", q, re.IGNORECASE):
        return TASK_TEXT_READING
    if re.search(r"\bidentify\s+(?:this|the)\s+product\b", q, re.IGNORECASE):
        return TASK_MIXED_VISUAL_TEXT
    if has_text:
        return TASK_TEXT_READING
    if has_obj:
        return TASK_OBJECT_RECOGNITION
    if has_scene:
        return TASK_SCENE_DESCRIPTION
    return TASK_AMBIGUOUS


@dataclass
class RoutedVisualResult:
    """Structured combined outcome of routed OCR and/or vision inference."""

    task_type: str
    status: str  # ok | partial | no_text | failed | unavailable | stale_frame | blocked_missing_visual_evidence
    question: str
    frame_hash: str = ""
    frame_dimensions: str = "unknown"
    frame_stale: bool = False
    vision_engine: Optional[str] = None
    vision_status: str = "not_run"
    vision_text: str = ""
    vision_error: Optional[str] = None
    ocr_engine: Optional[str] = None
    ocr_status: str = "not_run"
    ocr_text: str = ""
    ocr_confidence: Optional[float] = None
    ocr_error: Optional[str] = None
    combined_answer: str = ""
    limitations: List[str] = field(default_factory=list)
    verified: bool = False  # Hard invariant: never verified ground truth.
    latency_s: float = 0.0

    def to_ui_payload(self) -> Dict[str, Any]:
        primary_model = self.vision_engine or (f"OCR:{self.ocr_engine}" if self.ocr_engine else None)
        return {
            "status": self.status,
            "task_type": self.task_type,
            "model": primary_model,
            "vision_engine": self.vision_engine,
            "vision_status": self.vision_status,
            "ocr_engine": self.ocr_engine,
            "ocr_status": self.ocr_status,
            "ocr_text": self.ocr_text,
            "ocr_confidence": self.ocr_confidence,
            "frame_hash": self.frame_hash,
            "frame_dimensions": self.frame_dimensions,
            "frame_stale": self.frame_stale,
            "description": self.combined_answer,
            "detected_objects": [],
            "limitations": list(self.limitations),
            "error": self.vision_error or self.ocr_error,
            "latency_seconds": round(self.latency_s, 3),
            "retained": False,
            "verified": False,
        }

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class UnifiedPerceptionResult:
    """Phase 8.3 structured perception contract distinguishing evidence layers."""

    visual_observations: List[str] = field(default_factory=list)
    recognized_objects: List[str] = field(default_factory=list)
    ocr_text: str = ""
    ocr_confidence: Optional[float] = None
    spatial_relationships: List[str] = field(default_factory=list)
    inferences: List[str] = field(default_factory=list)
    uncertainties: List[str] = field(default_factory=list)
    source_metadata: Dict[str, Any] = field(default_factory=dict)
    combined_answer: str = ""
    status: str = "failed"
    verified: bool = False  # Hard invariant: never independently verified ground truth.

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def compose_unified_answer(
    *,
    vision_ok: bool,
    vision_text: str,
    ocr_status: str,
    ocr_text: str,
    ocr_conf: Optional[float],
    vision_err: Optional[str] = None,
    ocr_err: Optional[str] = None,
    task_type: str = TASK_SCENE_DESCRIPTION,
) -> UnifiedPerceptionResult:
    """Compose one natural, coherent, evidence-grounded perception answer.

    Avoids raw concatenation, preserves OCR confidence and source attribution,
    marks low-confidence text uncertain, and never fabricates missing details.
    """
    res = UnifiedPerceptionResult(verified=False)
    sentences: List[str] = []

    if vision_ok and vision_text:
        clean_v = vision_text.strip()
        if not clean_v.endswith((".", "!", "?")):
            clean_v += "."
        res.visual_observations.append(clean_v)
        sentences.append(clean_v)
    elif vision_err:
        res.uncertainties.append(f"Visual inference unavailable: {vision_err}")

    if ocr_status == "ok" and ocr_text:
        res.ocr_text = ocr_text.strip()
        res.ocr_confidence = ocr_conf
        if ocr_conf is not None and ocr_conf < 0.65:
            sentences.append(
                f"OCR detected possible text reading '{res.ocr_text}' "
                f"(low confidence {ocr_conf:.2f}; unverified)."
            )
            res.uncertainties.append(
                f"Low-confidence OCR reading ({ocr_conf:.2f}); text may be blurry, rotated, or incomplete."
            )
        elif ocr_conf is not None:
            sentences.append(
                f"OCR detected the text '{res.ocr_text}' (confidence {ocr_conf:.2f}, unverified)."
            )
        else:
            sentences.append(f"OCR detected the text '{res.ocr_text}' (unverified).")
    elif ocr_status == "no_text" and task_type in (TASK_TEXT_READING, TASK_MIXED_VISUAL_TEXT):
        sentences.append("No readable text was detected in this frame.")
        res.uncertainties.append("Text may be absent, blurry, rotated, or too small to read.")
    elif ocr_status == "failed" and ocr_err:
        res.uncertainties.append(f"OCR failed: {ocr_err}")

    if task_type == TASK_AMBIGUOUS:
        res.uncertainties.append("Question was ambiguous; routed conservatively to general perception.")

    if vision_ok and ocr_status == "ok" and res.ocr_text:
        res.status = "ok"
    elif vision_ok and task_type == TASK_SCENE_DESCRIPTION and ocr_status in ("no_text", "not_run"):
        res.status = "ok"
    elif vision_ok and ocr_status in ("no_text", "failed"):
        res.status = "partial" if task_type == TASK_MIXED_VISUAL_TEXT else "ok"
    elif ocr_status == "ok" and res.ocr_text:
        res.status = "ok" if task_type == TASK_TEXT_READING else "partial"
    elif ocr_status == "no_text" and task_type == TASK_TEXT_READING:
        res.status = "no_text"
    else:
        res.status = "failed"

    res.combined_answer = " ".join(sentences).strip() or (
        f"Unable to produce a grounded visual answer ({vision_err or ocr_err or res.status})."
    )
    return res


def run_unified_perception(
    image_path: Optional[str | Path],
    question: str,
    *,
    frame_bytes: Optional[bytes] = None,
    frame_age_s: float = 0.0,
    max_frame_age_s: float = 15.0,
    camera_available: bool = True,
    camera_active: bool = True,
    model: Optional[str] = None,
    ocr_fn: Optional[Callable[..., Any]] = None,
    vision_fn: Optional[Callable[..., Any]] = None,
    on_stage: Optional[Callable[[str], None]] = None,
) -> UnifiedPerceptionResult:
    """Phase 8.3 unified perception entry point used by Ask AETHRON.

    Runs visual perception and OCR automatically on the exact same frame hash
    whenever appropriate, returning one coherent grounded response.
    """
    t0 = time.monotonic()
    q = (question or "").strip()
    task_type = classify_visual_question_route(q)

    def _stage(label: str) -> None:
        if on_stage:
            on_stage(label)

    _stage("Analyzing image")
    if not camera_available:
        return UnifiedPerceptionResult(
            status=STATUS_CAMERA_UNAVAILABLE,
            uncertainties=["Camera hardware is unavailable."],
            combined_answer="Camera is unavailable. Cannot inspect visual content.",
            source_metadata={"task_type": task_type, "grounding_status": STATUS_CAMERA_UNAVAILABLE},
        )

    raw_bytes = frame_bytes
    path_obj = Path(image_path) if image_path else None
    if raw_bytes is None and path_obj is not None and path_obj.is_file():
        raw_bytes = path_obj.read_bytes()

    if not raw_bytes or path_obj is None:
        return UnifiedPerceptionResult(
            status=STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE,
            uncertainties=["No live camera frame or image supplied."],
            combined_answer="No live camera frame or image is available for this visual request.",
            source_metadata={"task_type": task_type, "grounding_status": STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE},
        )

    fhash = compute_frame_hash(raw_bytes)
    fdims = extract_png_dimensions(raw_bytes)
    if frame_age_s > max_frame_age_s:
        return UnifiedPerceptionResult(
            status=STATUS_STALE_FRAME,
            uncertainties=["Supplied frame exceeded freshness threshold."],
            combined_answer="The supplied frame is stale and cannot be treated as current live evidence. Capture a fresh frame first.",
            source_metadata={
                "task_type": task_type,
                "frame_hash": fhash,
                "frame_dimensions": fdims,
                "frame_stale": True,
                "grounding_status": STATUS_STALE_FRAME,
            },
        )

    call_ocr = ocr_fn or (lambda p: extract_text_from_image(p, delete_after=False))
    call_vision = vision_fn or (
        lambda p, prompt, mdl: run_vision_inference(
            p, question=prompt, model=mdl, image_source="webcam", retained=False, delete_after=False
        )
    )

    vis_status = "not_run"
    vis_engine: Optional[str] = None
    vis_text = ""
    vis_err: Optional[str] = None
    vis_objs: List[str] = []

    if task_type != TASK_TEXT_READING:
        _stage("Analyzing image → Recognizing objects")
        vis_res = call_vision(path_obj, q, model)
        vis_status = str(getattr(vis_res, "status", "failed") or "failed")
        vis_engine = getattr(vis_res, "model", model)
        vis_text = str(getattr(vis_res, "description", "") or "").strip()
        vis_err = getattr(vis_res, "error", None)
        vis_objs = list(getattr(vis_res, "detected_objects", []) or [])

    _stage("Analyzing image → Recognizing objects → Extracting text")
    ocr_res = call_ocr(path_obj)
    ocr_status = str(getattr(ocr_res, "status", "failed") or "failed")
    ocr_engine = getattr(ocr_res, "engine", None)
    ocr_text = str(getattr(ocr_res, "extracted_text", "") or "").strip()
    ocr_conf = getattr(ocr_res, "confidence", None)
    ocr_err = getattr(ocr_res, "error", None)

    _stage("Analyzing image → Recognizing objects → Extracting text → Composing answer")
    unified = compose_unified_answer(
        vision_ok=(vis_status == "ok" and bool(vis_text)),
        vision_text=vis_text,
        ocr_status=ocr_status,
        ocr_text=ocr_text,
        ocr_conf=ocr_conf,
        vision_err=vis_err if vis_status not in ("ok", "not_run") else None,
        ocr_err=ocr_err if ocr_status not in ("ok", "no_text", "not_run") else None,
        task_type=task_type,
    )
    unified.recognized_objects = vis_objs
    unified.source_metadata = {
        "task_type": task_type,
        "frame_hash": fhash,
        "frame_dimensions": fdims,
        "frame_stale": False,
        "vision_engine": vis_engine,
        "vision_status": vis_status,
        "ocr_engine": ocr_engine,
        "ocr_status": ocr_status,
        "ocr_confidence": ocr_conf,
        "raw_vision_output": vis_text,
        "raw_ocr_output": ocr_text,
        "text_only_fallback_used": False,
        "latency_s": round(time.monotonic() - t0, 3),
        "grounding_status": "grounded_unverified" if unified.status in ("ok", "partial") else unified.status,
    }
    return unified


def _compose_mixed_answer(
    *,
    vision_ok: bool,
    vision_text: str,
    vision_err: Optional[str],
    ocr_status: str,
    ocr_text: str,
    ocr_conf: Optional[float],
    ocr_err: Optional[str],
) -> tuple[str, List[str]]:
    parts: List[str] = []
    lims: List[str] = []

    if vision_ok and vision_text:
        parts.append(f"Visual observation: {vision_text}")
    elif vision_err:
        parts.append(f"Visual observation unavailable: {vision_err}")
        lims.append(f"Vision inference failed: {vision_err}")

    if ocr_status == "ok" and ocr_text:
        conf_note = f" (OCR confidence: {ocr_conf:.2f}, unverified)" if ocr_conf is not None else " (unverified)"
        parts.append(f"OCR observation: \"{ocr_text}\"{conf_note}")
        lims.append("Extracted text alone does not prove complete product identity.")
    elif ocr_status == "no_text":
        parts.append("OCR observation: No readable text was extracted from this frame.")
        lims.append("Text may be blurry, rotated, too small, or absent.")
    elif ocr_err:
        parts.append(f"OCR observation unavailable: {ocr_err}")
        lims.append(f"OCR failed: {ocr_err}")

    return "\n".join(parts), lims


def route_and_answer_visual_question(
    image_path: Optional[str | Path],
    question: str,
    *,
    frame_bytes: Optional[bytes] = None,
    frame_age_s: float = 0.0,
    max_frame_age_s: float = 15.0,
    camera_available: bool = True,
    camera_active: bool = True,
    model: Optional[str] = None,
    ocr_fn: Optional[Callable[..., Any]] = None,
    vision_fn: Optional[Callable[..., Any]] = None,
) -> RoutedVisualResult:
    """Route a visual question to OCR, Moondream, or both on the exact current frame."""
    t0 = time.monotonic()
    q = (question or "").strip()
    task_type = classify_visual_question_route(q)

    if not camera_available:
        return RoutedVisualResult(
            task_type=task_type,
            status=STATUS_CAMERA_UNAVAILABLE,
            question=q,
            combined_answer="Camera is unavailable. Cannot inspect visual content.",
            vision_error="Camera unavailable.",
            latency_s=round(time.monotonic() - t0, 4),
        )

    raw_bytes = frame_bytes
    path_obj = Path(image_path) if image_path else None
    if raw_bytes is None and path_obj is not None and path_obj.is_file():
        raw_bytes = path_obj.read_bytes()

    if not raw_bytes or path_obj is None:
        return RoutedVisualResult(
            task_type=task_type,
            status=STATUS_BLOCKED_MISSING_VISUAL_EVIDENCE,
            question=q,
            combined_answer="No live camera frame or image is available for this visual request.",
            vision_error="Missing visual evidence.",
            latency_s=round(time.monotonic() - t0, 4),
        )

    fhash = compute_frame_hash(raw_bytes)
    fdims = extract_png_dimensions(raw_bytes)
    if frame_age_s > max_frame_age_s:
        return RoutedVisualResult(
            task_type=task_type,
            status=STATUS_STALE_FRAME,
            question=q,
            frame_hash=fhash,
            frame_dimensions=fdims,
            frame_stale=True,
            combined_answer="The supplied frame is stale and cannot be treated as current live evidence. Capture a fresh frame first.",
            vision_error="Frame age exceeded freshness threshold.",
            latency_s=round(time.monotonic() - t0, 4),
        )

    call_ocr = ocr_fn or (lambda p: extract_text_from_image(p, delete_after=False))
    call_vision = vision_fn or (
        lambda p, prompt, mdl: run_vision_inference(
            p, question=prompt, model=mdl, image_source="webcam", retained=False, delete_after=False
        )
    )

    out = RoutedVisualResult(
        task_type=task_type,
        status="failed",
        question=q,
        frame_hash=fhash,
        frame_dimensions=fdims,
        frame_stale=False,
    )

    # 1. Text-reading questions -> OCR first (do NOT rely on Moondream to transcribe text).
    if task_type == TASK_TEXT_READING:
        ocr_res = call_ocr(path_obj)
        out.ocr_status = str(getattr(ocr_res, "status", "failed") or "failed")
        out.ocr_engine = getattr(ocr_res, "engine", None)
        out.ocr_text = str(getattr(ocr_res, "extracted_text", "") or "").strip()
        out.ocr_confidence = getattr(ocr_res, "confidence", None)
        out.ocr_error = getattr(ocr_res, "error", None)

        if out.ocr_status == "ok" and out.ocr_text:
            conf_note = (
                f" (OCR confidence: {out.ocr_confidence:.2f}, unverified)"
                if out.ocr_confidence is not None
                else " (unverified OCR extraction)"
            )
            out.status = "ok"
            out.combined_answer = f"OCR observation: \"{out.ocr_text}\"{conf_note}"
            out.limitations.append("OCR text is an unverified reading and may miss blurred, rotated, or low-resolution words.")
        elif out.ocr_status == "no_text":
            out.status = "no_text"
            out.combined_answer = "No readable text was extracted from the current frame."
            out.limitations.append("Try moving the label closer, improving lighting, or holding it straight.")
        else:
            out.status = "failed"
            out.combined_answer = f"OCR failed to read text from the current frame: {out.ocr_error or out.ocr_status}"
        out.latency_s = round(time.monotonic() - t0, 4)
        return out

    # 2. Mixed visual + text -> run both on the EXACT SAME frame.
    if task_type == TASK_MIXED_VISUAL_TEXT:
        vis_res = call_vision(path_obj, q, model)
        out.vision_status = str(getattr(vis_res, "status", "failed") or "failed")
        out.vision_engine = getattr(vis_res, "model", model)
        out.vision_text = str(getattr(vis_res, "description", "") or "").strip()
        out.vision_error = getattr(vis_res, "error", None)

        ocr_res = call_ocr(path_obj)
        out.ocr_status = str(getattr(ocr_res, "status", "failed") or "failed")
        out.ocr_engine = getattr(ocr_res, "engine", None)
        out.ocr_text = str(getattr(ocr_res, "extracted_text", "") or "").strip()
        out.ocr_confidence = getattr(ocr_res, "confidence", None)
        out.ocr_error = getattr(ocr_res, "error", None)

        vis_ok = out.vision_status == "ok" and bool(out.vision_text)
        ocr_ok = out.ocr_status == "ok" and bool(out.ocr_text)
        out.combined_answer, out.limitations = _compose_mixed_answer(
            vision_ok=vis_ok,
            vision_text=out.vision_text,
            vision_err=out.vision_error if not vis_ok else None,
            ocr_status=out.ocr_status,
            ocr_text=out.ocr_text,
            ocr_conf=out.ocr_confidence,
            ocr_err=out.ocr_error if not ocr_ok else None,
        )
        if vis_ok and ocr_ok:
            out.status = "ok"
        elif vis_ok or ocr_ok or out.ocr_status == "no_text":
            out.status = "partial"
        else:
            out.status = "failed"
        out.latency_s = round(time.monotonic() - t0, 4)
        return out

    # 3. Scene / object / ambiguous -> Moondream visual inference.
    vis_res = call_vision(path_obj, q, model)
    out.vision_status = str(getattr(vis_res, "status", "failed") or "failed")
    out.vision_engine = getattr(vis_res, "model", model)
    out.vision_text = str(getattr(vis_res, "description", "") or "").strip()
    out.vision_error = getattr(vis_res, "error", None)
    out.limitations.extend(list(getattr(vis_res, "limitations", []) or []))
    if task_type == TASK_AMBIGUOUS:
        out.limitations.append("Question was ambiguous; routed conservatively to general visual description.")

    if out.vision_status == "ok" and out.vision_text:
        out.status = "ok"
        out.combined_answer = out.vision_text
    else:
        out.status = "failed" if out.vision_status != "unavailable" else "unavailable"
        out.combined_answer = f"Vision inference did not produce a usable description: {out.vision_error or out.vision_status}"

    out.latency_s = round(time.monotonic() - t0, 4)
    return out
