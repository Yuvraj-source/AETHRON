"""Local OCR pipeline & capability probing for AETHRON (Phase 5.2.1).

Supports lightweight offline engines in priority order (no cloud OCR):
1. ``rapidocr_onnxruntime`` (recommended — reuses already-installed ``onnxruntime``).
2. ``pytesseract`` (when ``tesseract.exe`` is also installed).
3. ``easyocr`` (when installed).

Design rules:
- Lazy singleton engine loading: never reloads OCR models per call.
- Distinguishes ``no_text`` from ``failed`` and ``unavailable``.
- Never fabricates confidence scores when an engine does not report them.
- Never treats OCR output as guaranteed ground truth.
- Reuses :func:`core.vision.inference.validate_image_file` and honors ephemeral cleanup.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_TEXT_LABEL_RE = re.compile(
    r"\b(?:read|text|label|brand|product|name|logo|writing|printed|written|"
    r"pack(?:age|aging)|bottle|box|number|price|date|expir\w*|ingredient\w*|"
    r"what\s+does\s+it\s+say|says?\s+on)\b",
    re.IGNORECASE,
)

RECOMMENDED_OCR_ENGINES: List[Dict[str, str]] = [
    {
        "engine": "rapidocr_onnxruntime",
        "command": "pip install rapidocr-onnxruntime",
        "notes": "Recommended: lightweight offline ONNX OCR reusing already-installed onnxruntime & numpy.",
    },
    {
        "engine": "pytesseract",
        "command": "pip install pytesseract  # plus install Tesseract-OCR binary for Windows",
        "notes": "Fast CPU OCR on clean large text; requires separate Tesseract system binary.",
    },
    {
        "engine": "easyocr",
        "command": "pip install easyocr",
        "notes": "Strong multilingual OCR, but pulls PyTorch (~2 GB+) and is heavier on CPU.",
    },
]

_ENGINE_LOCK = threading.Lock()
_CACHED_RAPIDOCR: Any = None
_CACHED_EASYOCR: Any = None


def _find_tesseract_binary() -> Optional[str]:
    candidates = (
        shutil.which("tesseract"),
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    )
    return next((p for p in candidates if p and os.path.exists(p)), None)


def check_ocr_capabilities() -> Dict[str, Any]:
    """Inspect installed local OCR engines and supporting libraries honestly."""
    rapid_ok = importlib.util.find_spec("rapidocr_onnxruntime") is not None
    tess_py = importlib.util.find_spec("pytesseract") is not None
    tess_bin = _find_tesseract_binary()
    tess_ok = bool(tess_py and tess_bin)
    easy_ok = importlib.util.find_spec("easyocr") is not None
    paddle_ok = importlib.util.find_spec("paddleocr") is not None
    onnx_ok = importlib.util.find_spec("onnxruntime") is not None

    preferred = (
        "rapidocr_onnxruntime" if rapid_ok
        else ("pytesseract" if tess_ok else ("easyocr" if easy_ok else None))
    )
    return {
        "ocr_available": preferred is not None,
        "preferred_engine": preferred,
        "rapidocr_installed": rapid_ok,
        "pytesseract_installed": tess_py,
        "tesseract_binary": tess_bin,
        "easyocr_installed": easy_ok,
        "paddleocr_installed": paddle_ok,
        "onnxruntime_installed": onnx_ok,
    }


def is_text_or_label_question(question: str) -> bool:
    """Return True when ``question`` asks about printed text, brands, or labels."""
    if not isinstance(question, str) or not question.strip():
        return False
    return bool(_TEXT_LABEL_RE.search(question))


@dataclass
class OCRTextRegion:
    """Single detected text region with optional bounding box and confidence."""

    text: str
    bbox: Optional[List[List[float]]] = None
    confidence: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "bbox": self.bbox,
            "confidence": round(self.confidence, 3) if self.confidence is not None else None,
        }


@dataclass
class OCRResult:
    """Structured result from local OCR extraction."""

    status: str  # ok | no_text | unavailable | invalid_input | failed
    extracted_text: str = ""
    text_regions: List[OCRTextRegion] = field(default_factory=list)
    confidence: Optional[float] = None
    processing_latency: float = 0.0
    engine: Optional[str] = None
    error: Optional[str] = None
    retained: bool = False
    verified: bool = False  # OCR output is unverified machine reading.

    def to_prompt_context(self) -> str:
        """Format OCR output honestly as unverified supplementary context."""
        if self.status != "ok" or not self.extracted_text.strip():
            return ""
        conf_note = (
            f"mean_confidence={self.confidence:.2f}"
            if self.confidence is not None
            else "confidence=not_reported"
        )
        uncertain = " (LOW CONFIDENCE — treat carefully, do not invent missing letters)" if (
            self.confidence is not None and self.confidence < 0.65
        ) else ""
        return (
            f"Supplementary OCR reading [{self.engine or 'unknown'}, {conf_note}]{uncertain}:\n"
            f"{self.extracted_text[:1200]}"
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "extracted_text": self.extracted_text,
            "text_regions": [r.to_dict() for r in self.text_regions],
            "confidence": round(self.confidence, 3) if self.confidence is not None else None,
            "processing_latency": round(self.processing_latency, 3),
            "engine": self.engine,
            "error": self.error,
            "retained": self.retained,
            "verified": False,
        }


def _run_rapidocr(image_path: Path) -> List[OCRTextRegion]:
    global _CACHED_RAPIDOCR
    with _ENGINE_LOCK:
        if _CACHED_RAPIDOCR is None:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            _CACHED_RAPIDOCR = RapidOCR()
        engine = _CACHED_RAPIDOCR
    raw, _ = engine(str(image_path))
    regions: List[OCRTextRegion] = []
    for item in (raw or []):
        if len(item) >= 3 and str(item[1]).strip():
            conf = float(item[2]) if item[2] is not None else None
            regions.append(OCRTextRegion(text=str(item[1]).strip(), bbox=item[0], confidence=conf))
    return regions


def _run_pytesseract(image_path: Path, tess_bin: str) -> List[OCRTextRegion]:
    import pytesseract  # type: ignore
    from PIL import Image  # type: ignore

    pytesseract.pytesseract.tesseract_cmd = tess_bin
    with Image.open(image_path) as img:
        text = (pytesseract.image_to_string(img) or "").strip()
    if not text:
        return []
    return [OCRTextRegion(text=line.strip(), bbox=None, confidence=None) for line in text.splitlines() if line.strip()]


def _run_easyocr(image_path: Path) -> List[OCRTextRegion]:
    global _CACHED_EASYOCR
    with _ENGINE_LOCK:
        if _CACHED_EASYOCR is None:
            import easyocr  # type: ignore

            _CACHED_EASYOCR = easyocr.Reader(["en"], gpu=False)
        reader = _CACHED_EASYOCR
    raw = reader.readtext(str(image_path))
    regions: List[OCRTextRegion] = []
    for bbox, text, conf in (raw or []):
        cleaned = str(text or "").strip()
        if cleaned:
            regions.append(OCRTextRegion(text=cleaned, bbox=bbox, confidence=float(conf) if conf is not None else None))
    return regions


def deduplicate_ocr_regions(regions: List[OCRTextRegion]) -> List[OCRTextRegion]:
    """Deduplicate OCR text regions across multiple orientation passes.

    Normalizes whitespace/case for comparison and keeps the highest-confidence
    instance of each unique string without modifying its original text.
    """
    best: Dict[str, OCRTextRegion] = {}
    order: List[str] = []
    for reg in regions:
        key = " ".join((reg.text or "").lower().split())
        if not key:
            continue
        if key not in best:
            best[key] = reg
            order.append(key)
        else:
            prev_c = best[key].confidence if best[key].confidence is not None else -1.0
            curr_c = reg.confidence if reg.confidence is not None else -1.0
            if curr_c > prev_c:
                best[key] = reg
    return [best[k] for k in order]


def extract_text_from_image(
    image_path: str | Path,
    *,
    delete_after: bool = False,
    runner: Optional[Callable[[Path], List[OCRTextRegion]]] = None,
    engine_name: Optional[str] = None,
    caps_probe: Optional[Callable[[], Dict[str, Any]]] = None,
    try_rotated: bool = False,
) -> OCRResult:
    """Run local OCR on a validated image file without cloud uploads."""
    from core.vision.inference import validate_image_file

    t0 = time.monotonic()
    path = Path(image_path)
    try:
        err = validate_image_file(path)
        if err:
            return OCRResult(
                status="invalid_input",
                processing_latency=round(time.monotonic() - t0, 3),
                error=err,
            )

        if runner is not None:
            chosen = engine_name or "custom_ocr"
            try:
                regions = list(runner(path) or [])
            except Exception as exc:
                return OCRResult(
                    status="failed",
                    engine=chosen,
                    processing_latency=round(time.monotonic() - t0, 3),
                    error=f"OCR execution failed: {exc}",
                )
        else:
            caps = (caps_probe or check_ocr_capabilities)()
            chosen = caps.get("preferred_engine")
            if not chosen:
                return OCRResult(
                    status="unavailable",
                    processing_latency=round(time.monotonic() - t0, 3),
                    error=(
                        "No local OCR engine is installed. "
                        "Recommended (reuses installed onnxruntime): pip install rapidocr-onnxruntime"
                    ),
                )
            try:
                if chosen == "rapidocr_onnxruntime":
                    regions = _run_rapidocr(path)
                elif chosen == "pytesseract":
                    regions = _run_pytesseract(path, caps["tesseract_binary"])
                elif chosen == "easyocr":
                    regions = _run_easyocr(path)
                else:
                    return OCRResult(
                        status="unavailable",
                        processing_latency=round(time.monotonic() - t0, 3),
                        error=f"Unsupported OCR engine: {chosen}",
                    )
            except Exception as exc:
                return OCRResult(
                    status="failed",
                    engine=chosen,
                    processing_latency=round(time.monotonic() - t0, 3),
                    error=f"OCR engine '{chosen}' failed: {exc}",
                )

        if not regions:
            return OCRResult(
                status="no_text",
                extracted_text="",
                text_regions=[],
                confidence=None,
                processing_latency=round(time.monotonic() - t0, 3),
                engine=chosen,
            )

        confs = [r.confidence for r in regions if r.confidence is not None]
        mean_conf = (sum(confs) / len(confs)) if confs else None
        full_text = "\n".join(r.text for r in regions)
        return OCRResult(
            status="ok",
            extracted_text=full_text,
            text_regions=regions,
            confidence=mean_conf,
            processing_latency=round(time.monotonic() - t0, 3),
            engine=chosen,
            verified=False,
        )
    finally:
        if delete_after and path.is_file():
            try:
                path.unlink()
            except Exception:
                pass
