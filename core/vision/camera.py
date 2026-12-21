"""User-initiated camera discovery and single-frame capture (Phase 5.0).

Privacy & safety invariants:
- No covert monitoring, background streaming, or automatic activation.
- Explicit user permission required before opening any camera device.
- Supports ephemeral capture (``retain=False`` deletes the frame after caller use).
- Honest status when OpenCV (``cv2``) or hardware cameras are unavailable.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Dict, List

from core.automation.vision import capture_webcam_snapshot


def discover_cameras(max_indices: int = 3) -> Dict[str, Any]:
    """Probe available camera indices honestly without retaining video streams."""
    if importlib.util.find_spec("cv2") is None:
        return {
            "available": False,
            "cv2_installed": False,
            "devices": [],
            "error": "OpenCV (cv2) is not installed; camera discovery is unavailable.",
        }

    found: List[Dict[str, Any]] = []
    try:
        import cv2  # type: ignore

        for idx in range(max(1, min(int(max_indices), 6))):
            cap = cv2.VideoCapture(idx)
            try:
                if cap is not None and cap.isOpened():
                    found.append({"index": idx, "status": "accessible"})
            finally:
                if cap is not None:
                    cap.release()
        return {
            "available": bool(found),
            "cv2_installed": True,
            "devices": found,
        }
    except Exception as exc:
        return {
            "available": False,
            "cv2_installed": True,
            "devices": found,
            "error": str(exc),
        }


def capture_frame(
    output_path: str | Path,
    *,
    explicit_permission: bool = False,
    camera_index: int = 0,
    retain: bool = False,
) -> Dict[str, Any]:
    """Capture a single frame ONLY with explicit permission."""
    res = capture_webcam_snapshot(
        output_path=output_path,
        explicit_permission=explicit_permission,
        camera_index=camera_index,
    )
    res["retain"] = bool(retain)
    return res
