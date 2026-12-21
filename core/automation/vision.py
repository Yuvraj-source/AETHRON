"""Visual observation, screen inspection, and explicit-permission camera helpers.

Design rules:
- Never claim a non-vision model (such as ``llama3.2:3b``) can analyze images.
- Never stream continuously or activate the webcam automatically.
- Always report unavailable dependencies/models honestly.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

# Known vision-capable Ollama model family prefixes.
_VISION_MODEL_TOKENS = (
    "llava",
    "llama3.2-vision",
    "llama-3.2-vision",
    "gemma3",
    "qwen2.5vl",
    "qwen2-vl",
    "minicpm-v",
    "moondream",
    "bakllava",
    "pixtral",
)

_DIALOG_KEYWORDS = (
    "error", "not found", "cannot find", "warning", "failed",
    "permission", "confirm", "access denied", "crash",
)


def is_vision_model_name(model_name: str) -> bool:
    """Return True if ``model_name`` belongs to a known vision-capable family."""
    lower = (model_name or "").strip().lower()
    if not lower:
        return False
    # Explicit guard: llama3.2:3b / llama3.2:1b are text-only models.
    if lower.startswith("llama3.2:") and "vision" not in lower:
        return False
    return any(tok in lower for tok in _VISION_MODEL_TOKENS)


def check_vision_capabilities(
    ollama_base_url: str = "http://127.0.0.1:11434",
    timeout: float = 4.0,
) -> Dict[str, Any]:
    """Inspect installed Ollama models and camera libraries honestly."""
    cv2_installed = importlib.util.find_spec("cv2") is not None
    win32_installed = importlib.util.find_spec("win32gui") is not None
    pil_installed = importlib.util.find_spec("PIL") is not None

    installed_models: List[str] = []
    ollama_reachable = False
    try:
        req = urllib.request.Request(ollama_base_url.rstrip("/") + "/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                ollama_reachable = True
                payload = json.loads(resp.read().decode("utf-8"))
                installed_models = [
                    str(m.get("name", "")) for m in payload.get("models", []) if m.get("name")
                ]
    except Exception:
        ollama_reachable = False

    vision_models = [m for m in installed_models if is_vision_model_name(m)]
    return {
        "ollama_reachable": ollama_reachable,
        "installed_models": installed_models,
        "vision_models": vision_models,
        "vision_available": bool(vision_models),
        "cv2_installed": cv2_installed,
        "camera_available": cv2_installed,
        "win32gui_installed": win32_installed,
        "pil_installed": pil_installed,
    }


def observe_active_window() -> Dict[str, Any]:
    """Observe the current Windows foreground window via ``win32gui``."""
    if importlib.util.find_spec("win32gui") is None:
        return {
            "available": False,
            "title": "",
            "class_name": "",
            "dialog_detected": False,
            "error": "win32gui is not installed.",
        }
    try:
        import win32gui  # type: ignore

        hwnd = win32gui.GetForegroundWindow()
        title = (win32gui.GetWindowText(hwnd) or "").strip() if hwnd else ""
        cls = (win32gui.GetClassName(hwnd) or "").strip() if hwnd else ""
        lower_title = title.lower()
        dialog = any(k in lower_title for k in _DIALOG_KEYWORDS)
        return {
            "available": True,
            "hwnd": int(hwnd) if hwnd else 0,
            "title": title,
            "class_name": cls,
            "dialog_detected": dialog,
        }
    except Exception as exc:
        return {
            "available": False,
            "title": "",
            "class_name": "",
            "dialog_detected": False,
            "error": str(exc),
        }


def compare_window_observations(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """Compare foreground window observations before and after an action."""
    b_title = str((before or {}).get("title") or "")
    a_title = str((after or {}).get("title") or "")
    changed = (b_title != a_title)
    return {
        "before_title": b_title,
        "after_title": a_title,
        "window_changed": changed,
        "dialog_detected": bool((after or {}).get("dialog_detected", False)),
    }


def analyze_image(
    image_path: str | Path,
    prompt: str = "Describe what is visible in this image concisely.",
    model: Optional[str] = None,
    ollama_base_url: str = "http://127.0.0.1:11434",
    timeout: int = 60,
) -> Dict[str, Any]:
    """Analyze an image using an available vision-capable Ollama model.

    Returns ``status='unavailable'`` honestly when no vision model is available
    or when the requested model does not support vision.
    """
    path = Path(image_path)
    if not path.is_file():
        return {
            "status": "failed",
            "verified": False,
            "description": "",
            "error": f"Image file not found: {path}",
        }

    caps = check_vision_capabilities(ollama_base_url=ollama_base_url)
    chosen_model = model
    if chosen_model is not None and not is_vision_model_name(chosen_model):
        return {
            "status": "unavailable",
            "verified": False,
            "description": "",
            "model": chosen_model,
            "error": (
                f"Model '{chosen_model}' is not a vision-capable model. "
                "Install a vision model (e.g. llama3.2-vision or llava) to analyze images."
            ),
        }
    if chosen_model is None:
        if not caps["vision_models"]:
            return {
                "status": "unavailable",
                "verified": False,
                "description": "",
                "installed_models": caps["installed_models"],
                "error": (
                    "No vision-capable model is currently installed in Ollama "
                    f"(found: {caps['installed_models']}). Image capture succeeded "
                    "but visual analysis is unavailable."
                ),
            }
        chosen_model = caps["vision_models"][0]

    try:
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        payload = {
            "model": chosen_model,
            "stream": False,
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                    "images": [encoded],
                }
            ],
        }
        req = urllib.request.Request(
            ollama_base_url.rstrip("/") + "/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = str(data.get("message", {}).get("content", "")).strip()
        if not text:
            return {
                "status": "failed",
                "verified": False,
                "description": "",
                "model": chosen_model,
                "error": "Vision model returned an empty description.",
            }
        return {
            "status": "ok",
            "verified": False,  # Model interpretation, not independent ground truth.
            "model": chosen_model,
            "description": text,
        }
    except Exception as exc:
        return {
            "status": "failed",
            "verified": False,
            "description": "",
            "model": chosen_model,
            "error": str(exc),
        }


def capture_webcam_snapshot(
    output_path: str | Path,
    explicit_permission: bool = False,
    camera_index: int = 0,
) -> Dict[str, Any]:
    """Capture a single webcam frame ONLY when ``explicit_permission=True``.

    Never streams continuously or activates automatically.
    """
    if not explicit_permission:
        return {
            "status": "permission_required",
            "verified": False,
            "path": None,
            "error": "Explicit user permission is required before activating the camera.",
        }

    if importlib.util.find_spec("cv2") is None:
        return {
            "status": "unavailable",
            "verified": False,
            "path": None,
            "error": "OpenCV (cv2) is not installed; webcam capture is unavailable.",
        }

    cap = None
    try:
        import cv2  # type: ignore

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        cap = cv2.VideoCapture(int(camera_index))
        if not cap or not cap.isOpened():
            return {
                "status": "unavailable",
                "verified": False,
                "path": None,
                "error": f"No accessible webcam found at index {camera_index}.",
            }
        ok, frame = cap.read()
        if not ok or frame is None:
            return {
                "status": "failed",
                "verified": False,
                "path": None,
                "error": "Failed to capture a frame from the webcam.",
            }
        saved = bool(cv2.imwrite(str(out), frame))
        if not saved or not out.is_file():
            return {
                "status": "failed",
                "verified": False,
                "path": None,
                "error": f"Could not save webcam image to {out}.",
            }
        return {
            "status": "ok",
            "verified": True,
            "path": str(out),
        }
    except Exception as exc:
        return {
            "status": "failed",
            "verified": False,
            "path": None,
            "error": str(exc),
        }
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
