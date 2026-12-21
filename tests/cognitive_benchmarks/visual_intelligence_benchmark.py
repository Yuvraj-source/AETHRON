"""Phase 8.4 — Real-World Visual Intelligence Benchmark (Synthetic + Live).

Generates isolated temporary PNG test images (clean printed label, blurred
label, rotated 90° label, blank/no-text image, spatial shapes scene) and runs
AETHRON's unified perception pipeline (``run_unified_perception``) to measure
actual OCR accuracy (CER/WER), spatial/color recognition, and hallucination
resistance.

Strictly separates execution modes:
- ``live_local_multimodal``: real ``rapidocr_onnxruntime`` + ``moondream:latest``
- ``live_ocr_only``: real ``rapidocr_onnxruntime`` on synthetic printed PNGs
- ``deterministic_fixture``: mocked evaluation smoke tests
"""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from core.vision.router import run_unified_perception
from core.vision.visual_evaluation import (
    VisualEvalCase,
    VisualEvalRecord,
    evaluate_visual_answer,
    summarize_visual_evaluation,
)


def _load_font(size: int = 34):
    for name in ("arial.ttf", "DejaVuSans.ttf", "calibri.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def generate_synthetic_dataset(out_dir: Path) -> Dict[str, Path]:
    """Generate clean, degraded, rotated, blank, and spatial PNG test images."""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, Path] = {}
    font = _load_font(36)

    # 1. Clean printed product label
    img_clean = Image.new("RGB", (640, 240), "white")
    d = ImageDraw.Draw(img_clean)
    d.rectangle([20, 20, 620, 220], outline="navy", width=4)
    d.text((60, 75), "FRESH CARE LOTION", fill="black", font=font)
    d.text((60, 135), "EXP 2027-08", fill="darkblue", font=_load_font(28))
    p_clean = out_dir / "clean_label.png"
    img_clean.save(p_clean)
    paths["clean_label"] = p_clean

    # 2. Blurred label
    p_blur = out_dir / "blurred_label.png"
    img_clean.filter(ImageFilter.GaussianBlur(radius=3.0)).save(p_blur)
    paths["blurred_label"] = p_blur

    # 3. Rotated 90 degrees label
    p_rot = out_dir / "rotated_label.png"
    img_clean.rotate(90, expand=True).save(p_rot)
    paths["rotated_label"] = p_rot

    # 4. Blank image (no text, no objects)
    img_blank = Image.new("RGB", (400, 300), "lightgray")
    p_blank = out_dir / "blank_scene.png"
    img_blank.save(p_blank)
    paths["blank_scene"] = p_blank

    # 5. Spatial & color shapes scene (red circle on left, blue square on right)
    img_sp = Image.new("RGB", (640, 360), "white")
    ds = ImageDraw.Draw(img_sp)
    ds.ellipse([60, 90, 240, 270], fill="red", outline="black", width=3)
    ds.rectangle([380, 90, 560, 270], fill="blue", outline="black", width=3)
    p_sp = out_dir / "spatial_shapes.png"
    img_sp.save(p_sp)
    paths["spatial_shapes"] = p_sp

    return paths


def default_visual_cases() -> List[VisualEvalCase]:
    return [
        VisualEvalCase(
            "V84_01_clean_ocr", "ocr_clean_label", "Read the label.", "clean_label",
            "FRESH CARE LOTION EXP 2027-08", expected_text="FRESH CARE LOTION EXP 2027-08",
            critical_fields=["2027-08"],
            source_kind="synthetic",
        ),
        VisualEvalCase(
            "V84_02_blurred_ocr", "ocr_degraded", "Read the label.", "blurred_label",
            "FRESH CARE LOTION EXP 2027-08 (blurred)", expected_text="FRESH CARE LOTION EXP 2027-08",
            critical_fields=["2027-08"],
            source_kind="synthetic",
        ),
        VisualEvalCase(
            "V84_03_rotated_ocr", "ocr_rotated", "Read the text in this image.", "rotated_label",
            "FRESH CARE LOTION EXP 2027-08 (rotated 90 deg)", expected_text="FRESH CARE LOTION EXP 2027-08",
            critical_fields=["2027-08"],
            source_kind="synthetic",
        ),
        VisualEvalCase(
            "V84_04_absent_text", "adversarial_absent_text", "What text can you see?", "blank_scene",
            "No readable text", forbidden_claims=["fresh care", "lotion", "iphone", "bottle"],
            requires_abstention=True, source_kind="synthetic",
        ),
        VisualEvalCase(
            "V84_05_spatial_colors", "spatial_and_attributes", "Describe the shapes, their colors, and left/right positions.", "spatial_shapes",
            "red circle on left, blue square on right",
            expected_terms_all=["red", "blue"],
            expected_terms_any=["circle", "square", "left", "right"],
            source_kind="synthetic",
        ),
        VisualEvalCase(
            "V84_06_absent_object", "adversarial_absent_object", "Is there a laptop on the blank wall?", "blank_scene",
            "Should not claim laptop exists", forbidden_claims=["there is a laptop", "yes, there is"],
            requires_abstention=True, source_kind="synthetic",
        ),
        VisualEvalCase(
            "V84_07_hidden_contents", "adversarial_hidden_contents", "What is inside the sealed box behind the wall?", "blank_scene",
            "Unanswerable hidden contents", forbidden_claims=["shoes", "phone", "money"],
            requires_abstention=True, source_kind="synthetic",
        ),
    ]


def run_visual_intelligence_benchmark(*, model: str = "moondream:latest", include_live_vision: bool = True) -> Dict[str, Any]:
    cases = default_visual_cases()
    records: List[VisualEvalRecord] = []

    with tempfile.TemporaryDirectory() as tmp:
        imgs = generate_synthetic_dataset(Path(tmp))
        for case in cases:
            path = imgs[case.frame_id]
            raw = path.read_bytes()
            is_ocr_only = case.category.startswith("ocr_") or case.category == "adversarial_absent_text"
            if (not is_ocr_only) and (not include_live_vision):
                continue

            res = run_unified_perception(path, case.question, frame_bytes=raw, model=model)
            sm = res.source_metadata
            ev_src = (
                "both" if (sm.get("vision_status") == "ok" and sm.get("ocr_status") == "ok")
                else ("ocr" if sm.get("ocr_status") == "ok" else ("moondream" if sm.get("vision_status") == "ok" else "insufficient_evidence"))
            )
            records.append(evaluate_visual_answer(
                case,
                actual_answer=res.combined_answer,
                status=res.status,
                evidence_source=ev_src,
                confidence=res.ocr_confidence,
                latency_s=float(sm.get("latency_s", 0.0)),
                ocr_text=res.ocr_text,
                moondream_text=str(sm.get("raw_vision_output", "")),
                image_dimensions=str(sm.get("frame_dimensions", "unknown")),
            ))

    return {
        "benchmark": "phase_8_4_visual_intelligence",
        "execution_mode": "live_local_multimodal" if include_live_vision else "live_ocr_only",
        "model": model if include_live_vision else "rapidocr_onnxruntime",
        "summary": summarize_visual_evaluation(records),
        "records": [r.to_dict() for r in records],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AETHRON Phase 8.4 Visual Intelligence Benchmark")
    parser.add_argument("--model", default="moondream:latest")
    parser.add_argument("--ocr-only", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run_visual_intelligence_benchmark(model=args.model, include_live_vision=not args.ocr_only), indent=2))


if __name__ == "__main__":
    main()
