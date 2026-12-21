"""Real multimodal vision inference layer for AETHRON (Phase 5.1).

Sends validated image bytes (from a user-selected file or an explicitly
authorized webcam frame) to a genuine vision-capable model through Ollama's
multimodal ``/api/chat`` endpoint.

Hard invariants:
- NEVER sends images to text-only models (such as ``llama3.2:3b``).
- NEVER simulates visual understanding from filenames or metadata.
- NEVER permanently retains webcam frames by default (``retain=False``).
- Vision outputs always carry ``verified=False`` (model interpretation).
- No face identity recognition; no medical diagnosis.
"""

from __future__ import annotations

import base64
import json
import re
import tempfile
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.automation.vision import check_vision_capabilities, is_vision_model_name
from core.vision.camera import capture_frame
from core.vision.perception import (
    PerceptionDomain,
    VisualObservation,
    classify_visual_question,
    is_face_identity_request,
    record_visual_observation,
)

SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

RECOMMENDED_VISION_MODELS: List[Dict[str, str]] = [
    {
        "model": "moondream",
        "approx_size_gb": "1.7",
        "est_ram_gb": "2-3",
        "command": "ollama pull moondream",
        "notes": "Lightest CPU-friendly local option for a 16 GB RAM Windows laptop.",
    },
    {
        "model": "llava:7b",
        "approx_size_gb": "4.7",
        "est_ram_gb": "6-8",
        "command": "ollama pull llava:7b",
        "notes": "Balanced multimodal quality and memory footprint on 16 GB RAM.",
    },
    {
        "model": "llama3.2-vision",
        "approx_size_gb": "7.9",
        "est_ram_gb": "10-12",
        "command": "ollama pull llama3.2-vision",
        "notes": "Highest quality; heavy on CPU-only 16 GB RAM systems.",
    },
]

_STRUCTURED_VISION_PROMPT = """Analyze the provided image and answer the user's actual question concisely.
Describe ONLY visible evidence. Do NOT invent activities, emotions, intentions, brand letters, or context.
Distinguish observation from inference. If a label, text, or object is unclear, state uncertainty explicitly.
Do NOT identify specific people by name. Do NOT give medical diagnoses.
Return JSON only:
{
  "description": "Concise grounded answer based only on visible evidence",
  "detected_objects": ["object1", "object2"],
  "attributes": {"lighting": "...", "setting": "..."},
  "uncertainty": "Describe anything unclear, blurry, or not visible"
}
"""


def _has_valid_image_magic(data: bytes) -> bool:
    if len(data) < 4:
        return False
    return (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith(b"\xff\xd8\xff")
        or data.startswith(b"BM")
        or (data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP")
    )


def validate_image_file(image_path: str | Path) -> Optional[str]:
    """Validate that ``image_path`` is a real, non-empty supported image file."""
    path = Path(image_path)
    if not path.is_file():
        return f"Image file not found: {path}"
    if path.suffix.lower() not in SUPPORTED_IMAGE_EXTENSIONS:
        return f"Unsupported image format '{path.suffix or '(none)'}'. Supported: {sorted(SUPPORTED_IMAGE_EXTENSIONS)}"
    try:
        data = path.read_bytes()
    except Exception as exc:
        return f"Could not read image file: {exc}"
    if not data:
        return "Image file is empty."
    if not _has_valid_image_magic(data):
        return "File does not contain valid image header bytes."
    return None


@dataclass
class VisionInferenceResult:
    """Structured outcome from a real vision-capable model."""

    status: str  # ok | unavailable | privacy_blocked | invalid_input | permission_required | failed
    question: str
    description: str = ""
    detected_objects: List[str] = field(default_factory=list)
    attributes: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    uncertainty: str = ""
    limitations: List[str] = field(default_factory=list)
    provider: str = "ollama"
    model: Optional[str] = None
    image_source: str = "file"  # file | webcam
    retained: bool = False
    verified: bool = False  # Hard invariant: vision interpretation is never verified ground truth.
    error: Optional[str] = None
    raw_output: str = ""
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_visual_observation(self) -> VisualObservation:
        return VisualObservation(
            status=self.status,
            domain=classify_visual_question(self.question),
            question=self.question,
            summary=self.description,
            observations=list(self.detected_objects) or ([self.description] if self.description else []),
            disclaimer="; ".join(self.limitations) if self.limitations else None,
            model=self.model,
            provider=self.provider,
            confidence=self.confidence,
            verified=False,
            error=self.error,
            timestamp=self.timestamp,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "question": self.question,
            "description": self.description,
            "detected_objects": list(self.detected_objects),
            "attributes": dict(self.attributes),
            "confidence": round(self.confidence, 3),
            "uncertainty": self.uncertainty,
            "limitations": list(self.limitations),
            "provider": self.provider,
            "model": self.model,
            "image_source": self.image_source,
            "retained": self.retained,
            "verified": False,
            "error": self.error,
            "raw_output": self.raw_output,
            "timestamp": self.timestamp,
        }


_COORDS_REQUEST_RE = re.compile(r"\b(?:bounding\s*box|bbox|coordinates?|coords|locate\s+exact)\b", re.IGNORECASE)
_NUMERIC_ONLY_RE = re.compile(
    r"^[\s\[\]\(\)\{\},;:+\-0-9.eE]+$"
)
_TERSE_READ_RE = re.compile(r"^\s*(?:read|check|scan|show|analyze|see)(?:\s+(?:the|this|my))?\s*(?:image|picture|photo|frame|camera|view)?\s*[.?!]*\s*$", re.IGNORECASE)


def normalize_vqa_prompt(question: str) -> str:
    """Wrap terse imperatives so compact vision models stay in natural-language VQA mode."""
    q = (question or "").strip()
    if not q:
        return "Describe what is clearly visible in this image in plain English sentences."
    if _COORDS_REQUEST_RE.search(q):
        return q
    if _TERSE_READ_RE.match(q):
        return (
            "Describe what is clearly visible in this image in plain English sentences, "
            f"naming any objects and readable text. User request: {q}"
        )
    return q


def validate_vision_response(raw_text: str, *, question: str = "") -> Optional[str]:
    """Validate that a vision response is usable natural language for the task.

    Returns an error string if invalid, else ``None``.
    """
    text = (raw_text or "").strip()
    if not text:
        return "Vision model returned an empty response."
    allow_coords = bool(_COORDS_REQUEST_RE.search(question or ""))
    # Try JSON array of numbers (e.g. [0.0, 0.13, 0.39, 0.87]).
    if not allow_coords:
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list) and parsed and all(isinstance(x, (int, float)) for x in parsed):
                    return (
                        f"Vision model returned numeric coordinates ({text}) instead of a "
                        "natural-language description."
                    )
            except ValueError:
                pass
        if _NUMERIC_ONLY_RE.match(text):
            return (
                f"Vision model returned numeric-only output ({text}) instead of a "
                "natural-language description."
            )
    if not re.search(r"[A-Za-z0-9]", text):
        return "Vision model returned a malformed non-alphanumeric response."
    return None


def _parse_model_output(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict) and data.get("description"):
                objs = data.get("detected_objects")
                attrs = data.get("attributes")
                return {
                    "description": str(data.get("description", "")).strip(),
                    "detected_objects": [str(x) for x in objs] if isinstance(objs, list) else [],
                    "attributes": dict(attrs) if isinstance(attrs, dict) else {},
                    "uncertainty": str(data.get("uncertainty", "")).strip(),
                    "structured": True,
                }
        except (ValueError, TypeError):
            pass
    return {
        "description": text,
        "detected_objects": [],
        "attributes": {},
        "uncertainty": "Model returned unstructured prose rather than JSON.",
        "structured": False,
    }


def _default_ollama_vision_call(
    image_bytes: bytes,
    prompt: str,
    model: str,
    base_url: str,
    timeout: int,
) -> str:
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def _post(messages: List[Dict[str, Any]]) -> str:
        payload = {"model": model, "stream": False, "messages": messages}
        req = urllib.request.Request(
            base_url.rstrip("/") + "/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return str(data.get("message", {}).get("content", "")).strip()

    text = _post([
        {"role": "system", "content": _STRUCTURED_VISION_PROMPT},
        {"role": "user", "content": prompt, "images": [encoded]},
    ])
    if text:
        return text
    # Fallback for compact vision models (e.g. moondream) that return empty on strict JSON system prompts.
    return _post([
        {"role": "user", "content": prompt, "images": [encoded]},
    ])


def run_vision_inference(
    image_path: str | Path,
    question: str = "Describe what you see.",
    *,
    model: Optional[str] = None,
    image_source: str = "file",
    retained: bool = False,
    delete_after: bool = False,
    ollama_base_url: str = "http://127.0.0.1:11434",
    timeout: int = 90,
    transport: Optional[Callable[[bytes, str, str, str, int], str]] = None,
    caps_probe: Optional[Callable[[], Dict[str, Any]]] = None,
    ocr_result: Optional[Any] = None,
) -> VisionInferenceResult:
    """Run real multimodal inference on a validated image file."""
    path = Path(image_path)
    try:
        if is_face_identity_request(question):
            return VisionInferenceResult(
                status="privacy_blocked",
                question=question,
                image_source=image_source,
                retained=retained,
                error="Face identity recognition is disabled for privacy.",
            )

        err = validate_image_file(path)
        if err:
            return VisionInferenceResult(
                status="invalid_input",
                question=question,
                image_source=image_source,
                retained=retained,
                error=err,
            )

        if model is not None and not is_vision_model_name(model):
            return VisionInferenceResult(
                status="unavailable",
                question=question,
                model=model,
                image_source=image_source,
                retained=retained,
                error=(
                    f"Model '{model}' is text-only and cannot interpret images. "
                    "Recommended for 16 GB RAM: 'ollama pull moondream' (~1.7 GB) or 'ollama pull llava:7b' (~4.7 GB)."
                ),
            )

        caps = (caps_probe or (lambda: check_vision_capabilities(ollama_base_url=ollama_base_url)))()
        chosen_model = model
        if chosen_model is None:
            if not caps.get("vision_models"):
                return VisionInferenceResult(
                    status="unavailable",
                    question=question,
                    image_source=image_source,
                    retained=retained,
                    limitations=["No vision-capable model installed locally."],
                    error=(
                        f"No vision-capable model available (installed: {caps.get('installed_models', [])}). "
                        "Install one with: ollama pull moondream (~1.7 GB) or ollama pull llava:7b (~4.7 GB)."
                    ),
                )
            chosen_model = caps["vision_models"][0]

        img_bytes = path.read_bytes()
        call_fn = transport or _default_ollama_vision_call
        effective_prompt = normalize_vqa_prompt(question)
        ocr_ctx = ""
        if ocr_result is not None and hasattr(ocr_result, "to_prompt_context"):
            ocr_ctx = ocr_result.to_prompt_context()
            if ocr_ctx:
                effective_prompt = f"{effective_prompt}\n\n{ocr_ctx}"
        try:
            raw_text = call_fn(img_bytes, effective_prompt, chosen_model, ollama_base_url, timeout)
        except Exception as exc:
            return VisionInferenceResult(
                status="failed",
                question=question,
                model=chosen_model,
                image_source=image_source,
                retained=retained,
                error=f"Vision model request failed: {exc}",
            )

        validation_err = validate_vision_response(raw_text, question=question)
        if validation_err:
            return VisionInferenceResult(
                status="failed",
                question=question,
                model=chosen_model,
                image_source=image_source,
                retained=retained,
                raw_output=raw_text or "",
                error=validation_err,
            )

        parsed = _parse_model_output(raw_text)
        domain = classify_visual_question(question)
        limitations: List[str] = []
        if domain in (PerceptionDomain.ABNORMALITY_CHECK, PerceptionDomain.PLANT_BOTANICAL):
            limitations.append("Visual observation only — not a confirmed medical or plant disease diagnosis.")
        if not parsed["structured"]:
            limitations.append("Response was unstructured text; object list may be incomplete.")

        return VisionInferenceResult(
            status="ok",
            question=question,
            description=parsed["description"],
            detected_objects=parsed["detected_objects"],
            attributes=parsed["attributes"],
            confidence=0.6 if parsed["structured"] else 0.45,
            uncertainty=parsed["uncertainty"],
            limitations=limitations,
            provider="ollama",
            model=chosen_model,
            image_source=image_source,
            retained=retained,
            verified=False,
            raw_output=raw_text,
        )
    finally:
        if delete_after and path.is_file():
            try:
                path.unlink()
            except Exception:
                pass


def capture_and_analyze(
    question: str = "Describe what you see.",
    *,
    explicit_permission: bool = False,
    camera_index: int = 0,
    model: Optional[str] = None,
    retain: bool = False,
    world_model: Optional[Any] = None,
    entity_name: str = "Workspace",
    transport: Optional[Callable[[bytes, str, str, str, int], str]] = None,
    caps_probe: Optional[Callable[[], Dict[str, Any]]] = None,
) -> VisionInferenceResult:
    """Capture a single webcam frame (if authorized) and run vision inference."""
    if not explicit_permission:
        return VisionInferenceResult(
            status="permission_required",
            question=question,
            image_source="webcam",
            retained=False,
            error="Explicit user permission is required before capturing a webcam image.",
        )

    tmp_dir = Path(tempfile.gettempdir())
    img_path = tmp_dir / f"aethron_vision_{int(datetime.now(timezone.utc).timestamp() * 1000)}.png"
    cap = capture_frame(img_path, explicit_permission=True, camera_index=camera_index, retain=retain)
    if cap.get("status") != "ok":
        return VisionInferenceResult(
            status=str(cap.get("status") or "failed"),
            question=question,
            image_source="webcam",
            retained=False,
            error=cap.get("error") or "Webcam capture failed.",
        )

    result = run_vision_inference(
        img_path,
        question=question,
        model=model,
        image_source="webcam",
        retained=retain,
        delete_after=(not retain),
        transport=transport,
        caps_probe=caps_probe,
    )
    if world_model is not None and result.status == "ok":
        record_visual_observation(world_model, entity_name, result.to_visual_observation())
    return result
