"""User-initiated camera discovery and single-frame capture (Phase 5.0 / 5.0.1).

Supports two real capture backends:
1. OpenCV (``cv2``) when installed.
2. PyAV (``av``) via Windows DirectShow (``dshow``) when ``cv2`` is not installed,
   writing a valid PNG via stdlib ``zlib`` + ``struct`` (no PIL required).

Privacy & safety invariants:
- No covert monitoring, background streaming, or automatic activation.
- Explicit user permission required before opening any camera device.
- Supports ephemeral capture (``retain=False`` deletes the frame after caller use).
- Honest status when neither OpenCV nor PyAV/camera hardware is available.
"""

from __future__ import annotations

import importlib.util
import struct
import subprocess
import time
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.automation.vision import capture_webcam_snapshot


def _write_rgb24_png(path: Path, arr: Any) -> int:
    """Write an ``(H, W, 3)`` uint8 RGB ndarray to PNG using stdlib only."""
    h, w, _ = arr.shape
    raw = b"".join(b"\x00" + arr[y].tobytes() for y in range(h))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack("!I", len(data))
            + tag
            + data
            + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack("!IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return len(png)


def _discover_windows_camera_names() -> List[str]:
    """Enumerate Windows camera friendly names via PowerShell PnP query."""
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-PnpDevice -Class Camera -Status OK -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FriendlyName",
            ],
            capture_output=True,
            text=True,
            timeout=6,
        )
        return [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    except Exception:
        return []


def discover_cameras(max_indices: int = 3) -> Dict[str, Any]:
    """Probe available camera devices honestly without retaining video streams."""
    cv2_ok = importlib.util.find_spec("cv2") is not None
    av_ok = importlib.util.find_spec("av") is not None

    if cv2_ok:
        found: List[Dict[str, Any]] = []
        try:
            import cv2  # type: ignore

            for idx in range(max(1, min(int(max_indices), 6))):
                cap = cv2.VideoCapture(idx)
                try:
                    if cap is not None and cap.isOpened():
                        found.append({"index": idx, "backend": "cv2", "status": "accessible"})
                finally:
                    if cap is not None:
                        cap.release()
            return {
                "available": bool(found),
                "cv2_installed": True,
                "av_installed": av_ok,
                "backend": "cv2",
                "devices": found,
            }
        except Exception as exc:
            return {
                "available": False,
                "cv2_installed": True,
                "av_installed": av_ok,
                "backend": "cv2",
                "devices": found,
                "error": str(exc),
            }

    if av_ok:
        names = _discover_windows_camera_names()
        devices = [
            {"index": i, "name": name, "backend": "pyav_dshow", "status": "detected"}
            for i, name in enumerate(names)
        ]
        return {
            "available": bool(devices),
            "cv2_installed": False,
            "av_installed": True,
            "backend": "pyav_dshow",
            "devices": devices,
            "error": None if devices else "No OK Windows camera devices detected.",
        }

    return {
        "available": False,
        "cv2_installed": False,
        "av_installed": False,
        "backend": "none",
        "devices": [],
        "error": "Neither OpenCV (cv2) nor PyAV (av) is installed; camera discovery is unavailable.",
    }


def _capture_via_pyav(
    output_path: Path,
    *,
    device_name: Optional[str] = None,
    camera_index: int = 0,
    video_size: str = "640x480",
) -> Dict[str, Any]:
    t0 = time.monotonic()
    container = None
    try:
        import av  # type: ignore

        chosen = device_name
        if not chosen:
            names = _discover_windows_camera_names()
            if not names:
                return {
                    "status": "unavailable",
                    "verified": False,
                    "path": None,
                    "backend": "pyav_dshow",
                    "error": "No accessible Windows camera device detected.",
                }
            if camera_index >= len(names):
                return {
                    "status": "unavailable",
                    "verified": False,
                    "path": None,
                    "backend": "pyav_dshow",
                    "error": f"Camera index {camera_index} out of range (found {len(names)} device(s)).",
                }
            chosen = names[camera_index]

        container = av.open(
            f"video={chosen}",
            format="dshow",
            options={"video_size": video_size},
        )
        frame = next(container.decode(video=0))
        arr = frame.to_ndarray(format="rgb24")
        h, w, ch = arr.shape
        nbytes = _write_rgb24_png(output_path, arr)
        elapsed = round(time.monotonic() - t0, 3)
        return {
            "status": "ok",
            "verified": output_path.is_file() and nbytes > 0,
            "path": str(output_path),
            "backend": "pyav_dshow",
            "device": chosen,
            "width": int(w),
            "height": int(h),
            "channels": int(ch),
            "format": "PNG (rgb24)",
            "size_bytes": nbytes,
            "latency_seconds": elapsed,
        }
    except Exception as exc:
        return {
            "status": "failed",
            "verified": False,
            "path": None,
            "backend": "pyav_dshow",
            "latency_seconds": round(time.monotonic() - t0, 3),
            "error": str(exc),
        }
    finally:
        if container is not None:
            try:
                container.close()
            except Exception:
                pass


def capture_frame(
    output_path: str | Path,
    *,
    explicit_permission: bool = False,
    camera_index: int = 0,
    device_name: Optional[str] = None,
    retain: bool = False,
) -> Dict[str, Any]:
    """Capture a single frame ONLY with explicit permission."""
    if not explicit_permission:
        return {
            "status": "permission_required",
            "verified": False,
            "path": None,
            "retain": bool(retain),
            "error": "Explicit user permission is required before activating the camera.",
        }

    out = Path(output_path)
    if importlib.util.find_spec("cv2") is not None:
        res = capture_webcam_snapshot(
            output_path=out,
            explicit_permission=True,
            camera_index=camera_index,
        )
        res["retain"] = bool(retain)
        return res

    if importlib.util.find_spec("av") is not None:
        res = _capture_via_pyav(out, device_name=device_name, camera_index=camera_index)
        res["retain"] = bool(retain)
        return res

    return {
        "status": "unavailable",
        "verified": False,
        "path": None,
        "retain": bool(retain),
        "error": "Neither OpenCV (cv2) nor PyAV (av) is installed; webcam capture is unavailable.",
    }
