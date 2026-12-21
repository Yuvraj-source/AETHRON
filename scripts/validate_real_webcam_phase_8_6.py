"""Phase 8.6 — Reproducible Live Webcam Validation Script.

Captures a single ephemeral webcam frame (``retain=False``), computes image
quality diagnostics + stable SHA-256 frame ID, runs AETHRON's unified
perception pipeline (Moondream + RapidOCR), and leaves human ground-truth /
scoring fields blank for honest manual evaluation.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.vision.camera import capture_frame
from core.vision.image_quality import assess_image_quality
from core.vision.router import run_unified_perception


def run_live_validation(question: str, *, model: str = "moondream:latest", camera_index: int = 0) -> dict:
    ts = datetime.now(timezone.utc).isoformat()
    with tempfile.TemporaryDirectory() as tmp:
        img_path = Path(tmp) / "phase86_live.png"
        cap = capture_frame(img_path, explicit_permission=True, camera_index=camera_index, retain=False)
        if cap.get("status") != "ok" or not img_path.is_file():
            return {
                "timestamp": ts,
                "question": question,
                "capture_status": cap.get("status", "failed"),
                "error": cap.get("error", "Webcam capture failed."),
                "verified": False,
            }

        raw = img_path.read_bytes()
        quality = assess_image_quality(img_path)
        res = run_unified_perception(
            img_path,
            question,
            frame_bytes=raw,
            camera_available=True,
            camera_active=True,
            model=model,
        )
        sm = res.source_metadata
        return {
            "timestamp": ts,
            "frame_id": sm.get("frame_hash", ""),
            "dimensions": quality.dimensions,
            "image_quality": quality.to_dict(),
            "question": question,
            "status": res.status,
            "verified": False,
            "vision_engine": sm.get("vision_engine"),
            "vision_status": sm.get("vision_status"),
            "ocr_engine": sm.get("ocr_engine"),
            "ocr_status": sm.get("ocr_status"),
            "ocr_text": res.ocr_text,
            "ocr_confidence": res.ocr_confidence,
            "moondream_output": sm.get("raw_vision_output", ""),
            "final_answer": res.combined_answer,
            "uncertainties": res.uncertainties,
            "latency_s": sm.get("latency_s"),
            "retained": False,
            # Left intentionally blank for independent human scoring.
            "human_ground_truth": None,
            "manual_score": None,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AETHRON Phase 8.6 live webcam validation")
    parser.add_argument("--question", default="Describe what you see.")
    parser.add_argument("--model", default="moondream:latest")
    parser.add_argument("--camera-index", type=int, default=0)
    args = parser.parse_args()
    print(json.dumps(run_live_validation(args.question, model=args.model, camera_index=args.camera_index), indent=2))


if __name__ == "__main__":
    main()
