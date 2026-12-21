"""Live Camera & Visual Interaction panel for AETHRON Desktop (Phase 5.1.2).

Reuses existing :mod:`core.vision.camera`, :mod:`core.vision.inference`, and
:meth:`core.intelligence.orchestrator.AethronOrchestrator.see_and_answer`.

Zero extra dependencies: displays PyAV DirectShow frames in Tkinter via
stdlib RGB24→PNG bytes passed straight to ``tk.PhotoImage(data=...)``.

Privacy & safety invariants:
- Explicit user action required to start the camera (never auto-starts).
- Immediately releases the camera on Stop Camera, view switch, or app close.
- No continuous video recording or permanent image retention.
- Ephemeral temp image files are deleted after every inference call.
- Never sends images to text-only models (e.g. ``llama3.2:3b``).
"""

from __future__ import annotations

import base64
import struct
import tempfile
import threading
import time
import tkinter as tk
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from core.automation.vision import check_vision_capabilities
from core.vision.camera import _discover_windows_camera_names, discover_cameras
from core.vision.grounding import enforce_visual_evidence_gate
from core.vision.inference import run_vision_inference
from core.vision.ocr import extract_text_from_image, is_text_or_label_question
from core.vision.router import route_and_answer_visual_question, run_unified_perception
from core.vision.world_bridge import (
    compare_observations,
    sync_observation_to_world_model,
    to_structured_observation,
)

FONT_FAMILY = "Segoe UI"

SAMPLE_QUESTIONS = (
    "What objects are visible?",
    "Describe what you see.",
    "What color is the object in front of me?",
    "Is there a mobile phone on the table?",
    "Read the text visible in this image.",
)


def encode_rgb24_to_png_bytes(arr: Any) -> bytes:
    """Encode an ``(H, W, 3)`` uint8 RGB ndarray to PNG bytes (stdlib only)."""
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
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw, level=1)) + _chunk(b"IEND", b"")


class CameraSessionController:
    """Thread-safe controller managing live preview, frame capture, and async inference."""

    def __init__(
        self,
        *,
        orchestrator: Any = None,
        on_frame: Optional[Callable[[bytes], None]] = None,
        on_status: Optional[Callable[[str, str], None]] = None,
        on_result: Optional[Callable[[Dict[str, Any]], None]] = None,
        frame_source: Optional[Callable[[], Any]] = None,
        inference_fn: Optional[Callable[..., Any]] = None,
        caps_fn: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.on_frame = on_frame
        self.on_status = on_status
        self.on_result = on_result
        self._frame_source = frame_source
        self._inference_fn = inference_fn
        self._caps_fn = caps_fn or check_vision_capabilities

        self._stop_event = threading.Event()
        self._cam_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._latest_png: Optional[bytes] = None
        self._captured_png: Optional[bytes] = None
        self._cached_ocr: Any = None
        self._last_observation: Any = None
        self._prev_observation: Any = None
        self._last_grounding_meta: Optional[Any] = None
        self._request_seq = 0
        self.camera_running = False
        self.inferencing = False
        self._selected_model: Optional[str] = None

    def _emit_status(self, state: str, text: str) -> None:
        if self.on_status:
            self.on_status(state, text)

    def _emit_result(self, payload: Dict[str, Any]) -> None:
        if self.on_result:
            self.on_result(payload)

    def check_vision_model(self) -> Optional[str]:
        caps = self._caps_fn()
        models = caps.get("vision_models") or []
        self._selected_model = models[0] if models else None
        return self._selected_model

    def start_camera(self, device_name: Optional[str] = None) -> bool:
        if self.camera_running:
            return True
        self._stop_event.clear()
        self.camera_running = True
        self._emit_status("starting", "Starting camera…")
        self._cam_thread = threading.Thread(
            target=self._camera_loop,
            args=(device_name,),
            daemon=True,
        )
        self._cam_thread.start()
        return True

    def stop_camera(self) -> None:
        self._stop_event.set()
        self.camera_running = False
        t = self._cam_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self._cam_thread = None
        self._emit_status("idle", "Camera stopped")

    def _camera_loop(self, device_name: Optional[str]) -> None:
        if self._frame_source is not None:
            try:
                while not self._stop_event.is_set():
                    png = self._frame_source()
                    if png:
                        with self._lock:
                            self._latest_png = png
                        if self.on_frame:
                            self.on_frame(png)
                    time.sleep(0.12)
            except Exception as exc:
                self._emit_status("error", f"Camera error: {exc}")
            finally:
                self.camera_running = False
            return

        container = None
        try:
            import av  # type: ignore

            chosen = device_name
            if not chosen:
                names = _discover_windows_camera_names()
                if not names:
                    self._emit_status("unavailable", "No Windows camera device detected.")
                    self.camera_running = False
                    return
                chosen = names[0]

            container = av.open(
                f"video={chosen}",
                format="dshow",
                options={"video_size": "640x480"},
            )
            self._emit_status("live", f"Live preview: {chosen}")
            last_push = 0.0
            for frame in container.decode(video=0):
                if self._stop_event.is_set():
                    break
                now = time.monotonic()
                if now - last_push < 0.14:  # ~7 FPS preview keeps CPU light
                    continue
                last_push = now
                arr = frame.to_ndarray(format="rgb24")
                png = encode_rgb24_to_png_bytes(arr)
                with self._lock:
                    self._latest_png = png
                if self.on_frame:
                    self.on_frame(png)
        except Exception as exc:
            self._emit_status("error", f"Camera error: {exc}")
        finally:
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass
            self.camera_running = False
            if not self._stop_event.is_set():
                self._emit_status("idle", "Camera stopped")

    def capture_current_frame(self) -> Optional[bytes]:
        with self._lock:
            if self._latest_png is None:
                return None
            self._captured_png = self._latest_png
            return self._captured_png

    def save_last_observation(self, world_model: Any) -> Dict[str, Any]:
        with self._lock:
            obs = self._last_observation
        return sync_observation_to_world_model(world_model, obs)

    def compare_last_observations(self) -> str:
        with self._lock:
            prev, curr = self._prev_observation, self._last_observation
        if prev is None or curr is None:
            return "Need at least two observations in this session to compare."
        return compare_observations(prev, curr).to_summary()

    def clear_captured(self) -> None:
        with self._lock:
            self._captured_png = None
            self._cached_ocr = None

    def read_text_ocr(self) -> bool:
        """Run on-demand local OCR asynchronously on the current frame."""
        if self.inferencing:
            return False
        with self._lock:
            png_bytes = self._captured_png or self._latest_png
        if not png_bytes:
            self._emit_result({
                "status": "no_image",
                "error": "No image captured yet. Start the camera and capture a frame first.",
                "latency_seconds": 0.0,
            })
            return False
        self.inferencing = True
        self._emit_status("thinking", "Running local OCR…")
        threading.Thread(target=self._ocr_worker, args=(png_bytes,), daemon=True).start()
        return True

    def _ocr_worker(self, png_bytes: bytes) -> None:
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
                f.write(png_bytes)
                tmp_path = Path(f.name)
            ocr_res = extract_text_from_image(tmp_path, delete_after=True)
            with self._lock:
                self._cached_ocr = ocr_res if ocr_res.status == "ok" else None
            self._emit_result({
                "status": ocr_res.status,
                "model": f"OCR:{ocr_res.engine or 'none'}",
                "description": ocr_res.extracted_text or ("(No readable text detected.)" if ocr_res.status == "no_text" else ""),
                "detected_objects": [],
                "limitations": (
                    [f"OCR confidence: {ocr_res.confidence:.2f} (unverified reading)"]
                    if ocr_res.confidence is not None
                    else []
                ),
                "error": ocr_res.error,
                "latency_seconds": ocr_res.processing_latency,
                "retained": False,
                "verified": False,
            })
        finally:
            if tmp_path is not None and tmp_path.is_file():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
            self.inferencing = False
            self._emit_status("live" if self.camera_running else "idle", "Live preview active" if self.camera_running else "Camera stopped")

    def get_captured_png(self) -> Optional[bytes]:
        with self._lock:
            return self._captured_png

    def get_grounding_debug_report(self) -> str:
        """Return a human-readable Camera Grounding Debug report."""
        with self._lock:
            meta = self._last_grounding_meta
            has_frame = bool(self._captured_png or self._latest_png)
            frame_bytes = self._captured_png or self._latest_png
        if meta is None:
            meta = enforce_visual_evidence_gate(
                camera_active=self.camera_running,
                frame_bytes=frame_bytes if has_frame else None,
            )
        return meta.format_debug_report()

    def ask_about_image(self, question: str) -> bool:
        """Run genuine vision inference asynchronously on the captured (or live) frame."""
        q = (question or "").strip()
        if not q:
            self._emit_result({"status": "invalid_input", "error": "Please enter a question.", "latency_seconds": 0.0})
            return False
        if self.inferencing:
            return False

        with self._lock:
            png_bytes = self._captured_png or self._latest_png

        if not png_bytes:
            self._emit_result({
                "status": "no_image",
                "error": "No image captured yet. Start the camera and capture a frame first.",
                "latency_seconds": 0.0,
            })
            return False

        self.inferencing = True
        with self._lock:
            self._request_seq += 1
            req_id = self._request_seq
        self._emit_status("thinking", "Analyzing image")
        threading.Thread(
            target=self._inference_worker,
            args=(png_bytes, q, req_id),
            daemon=True,
        ).start()
        return True

    def _inference_worker(self, png_bytes: bytes, question: str, req_id: int = 0) -> None:
        t0 = time.monotonic()
        tmp_path: Optional[Path] = None
        try:
            chosen_model = self._selected_model or self.check_vision_model()
            if not chosen_model:
                self._emit_result({
                    "status": "unavailable",
                    "model": None,
                    "description": "",
                    "error": "No vision-capable model installed in Ollama. Run: ollama pull moondream",
                    "latency_seconds": round(time.monotonic() - t0, 2),
                    "retained": False,
                    "verified": False,
                })
                return

            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
                f.write(png_bytes)
                tmp_path = Path(f.name)

            with self._lock:
                cached_ocr = self._cached_ocr if is_text_or_label_question(question) else None

            if self._inference_fn is not None:
                res = self._inference_fn(tmp_path, question=question, model=chosen_model)
            else:
                def _vision_call(p: Path, prompt: str, mdl: Optional[str]) -> Any:
                    if self.orchestrator is not None and hasattr(self.orchestrator, "see_and_answer"):
                        return self.orchestrator.see_and_answer(prompt, image_path=p, model=mdl)
                    return run_vision_inference(
                        p, question=prompt, model=mdl, image_source="webcam", retained=False, delete_after=False
                    )

                unified = run_unified_perception(
                    tmp_path,
                    question,
                    frame_bytes=png_bytes,
                    frame_age_s=0.0,
                    camera_available=True,
                    camera_active=self.camera_running,
                    model=chosen_model,
                    vision_fn=_vision_call,
                    on_stage=lambda label: self._emit_status("thinking", label),
                )
                with self._lock:
                    stale_req = req_id != 0 and req_id != self._request_seq
                if stale_req:
                    return
                sm = unified.source_metadata
                self._emit_result({
                    "status": unified.status,
                    "task_type": sm.get("task_type"),
                    "model": sm.get("vision_engine") or (f"OCR:{sm.get('ocr_engine')}" if sm.get("ocr_engine") else None),
                    "description": unified.combined_answer,
                    "detected_objects": list(unified.recognized_objects),
                    "limitations": list(unified.uncertainties),
                    "ocr_text": unified.ocr_text,
                    "ocr_confidence": unified.ocr_confidence,
                    "frame_hash": sm.get("frame_hash", ""),
                    "frame_dimensions": sm.get("frame_dimensions", "unknown"),
                    "error": None if unified.status in ("ok", "partial", "no_text") else unified.combined_answer,
                    "latency_seconds": sm.get("latency_s", round(time.monotonic() - t0, 2)),
                    "retained": False,
                    "verified": False,
                })
                meta = enforce_visual_evidence_gate(
                    camera_available=True,
                    camera_active=self.camera_running,
                    frame_bytes=png_bytes,
                    frame_age_s=0.0,
                    frame_passed_to_inference=True,
                    inference_provider="ollama" if sm.get("vision_engine") else (sm.get("ocr_engine") or "local"),
                    inference_model=sm.get("vision_engine") or (f"OCR:{sm.get('ocr_engine')}" if sm.get("ocr_engine") else ""),
                    inference_ran=(unified.status in ("ok", "partial", "no_text")),
                    raw_vision_output=sm.get("raw_vision_output") or sm.get("raw_ocr_output") or "",
                    final_answer=unified.combined_answer,
                    text_only_fallback_used=False,
                    cached_observation_used=False,
                    inference_error="" if unified.status in ("ok", "partial", "no_text") else unified.combined_answer,
                )
                with self._lock:
                    self._last_grounding_meta = meta
                return

            if getattr(res, "status", None) == "ok":
                obs = to_structured_observation(res, ocr_result=cached_ocr, source_override="webcam")
                if obs is not None:
                    with self._lock:
                        self._prev_observation = self._last_observation
                        self._last_observation = obs

            raw_desc = str(getattr(res, "description", "") or "")
            res_status = str(getattr(res, "status", "failed") or "failed")
            meta = enforce_visual_evidence_gate(
                camera_available=True,
                camera_active=self.camera_running,
                frame_bytes=png_bytes,
                frame_age_s=0.0,
                frame_passed_to_inference=True,
                inference_provider=str(getattr(res, "provider", "ollama") or "ollama"),
                inference_model=str(getattr(res, "model", chosen_model) or ""),
                inference_ran=(res_status == "ok"),
                raw_vision_output=raw_desc,
                final_answer=raw_desc,
                text_only_fallback_used=False,
                cached_observation_used=False,
                inference_error=str(getattr(res, "error", "") or "") if res_status != "ok" else "",
            )
            with self._lock:
                self._last_grounding_meta = meta

            elapsed = round(time.monotonic() - t0, 2)
            self._emit_result({
                "status": res_status,
                "model": getattr(res, "model", chosen_model),
                "description": raw_desc,
                "detected_objects": list(getattr(res, "detected_objects", []) or []),
                "limitations": list(getattr(res, "limitations", []) or []),
                "error": getattr(res, "error", None),
                "latency_seconds": elapsed,
                "retained": False,
                "verified": False,
                "grounding": meta.to_dict(),
            })
        except Exception as exc:
            self._emit_result({
                "status": "failed",
                "model": self._selected_model,
                "description": "",
                "error": str(exc),
                "latency_seconds": round(time.monotonic() - t0, 2),
                "retained": False,
                "verified": False,
            })
        finally:
            if tmp_path is not None and tmp_path.is_file():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
            self.inferencing = False
            if self.camera_running:
                self._emit_status("live", "Live preview active")
            else:
                self._emit_status("idle", "Camera stopped")


class CameraVisionPanel(tk.Frame):
    """Embedded desktop UI view for live webcam preview and Moondream Q&A."""

    def __init__(self, parent: tk.Widget, palette: Any, orchestrator: Any) -> None:
        super().__init__(parent, bg=palette.bg_root)
        self.palette = palette
        self._live_photo: Optional[tk.PhotoImage] = None
        self._captured_photo: Optional[tk.PhotoImage] = None

        self.cam_ctrl = CameraSessionController(
            orchestrator=orchestrator,
            on_frame=lambda png: self.after(0, self._update_live_frame, png),
            on_status=lambda st, txt: self.after(0, self._update_status, st, txt),
            on_result=lambda res: self.after(0, self._update_result, res),
        )
        self._build_ui()

    def _build_ui(self) -> None:
        p = self.palette
        body = tk.Frame(self, bg=p.bg_root)
        body.pack(fill="both", expand=True, padx=24, pady=18)

        # Left column: Live preview + Captured still + controls
        left = tk.Frame(body, bg=p.bg_card, bd=0, highlightthickness=1, highlightbackground=p.border_subtle)
        left.pack(side="left", fill="both", expand=True, padx=(0, 14))

        hdr = tk.Frame(left, bg=p.bg_card)
        hdr.pack(fill="x", padx=16, pady=(14, 8))
        tk.Label(hdr, text="Camera & Visual Perception", font=(FONT_FAMILY, 13, "bold"), fg=p.text_primary, bg=p.bg_card).pack(side="left")
        self.status_lbl = tk.Label(hdr, text="● Camera stopped", font=(FONT_FAMILY, 9), fg=p.text_muted, bg=p.bg_card)
        self.status_lbl.pack(side="right")

        self.preview_lbl = tk.Label(
            left,
            text="Camera is off.\nClick 'Start Camera' to begin live preview.",
            font=(FONT_FAMILY, 10),
            fg=p.text_muted,
            bg=p.bg_sidebar,
            width=60,
            height=16,
        )
        self.preview_lbl.pack(fill="both", expand=True, padx=16, pady=8)

        ctrl_row = tk.Frame(left, bg=p.bg_card)
        ctrl_row.pack(fill="x", padx=16, pady=(6, 12))
        self.btn_start = tk.Button(ctrl_row, text="Start Camera", bg=p.accent, fg=p.bg_root, bd=0, padx=14, pady=7, cursor="hand2", font=(FONT_FAMILY, 9, "bold"), command=self._on_start)
        self.btn_start.pack(side="left", padx=(0, 8))
        self.btn_stop = tk.Button(ctrl_row, text="Stop Camera", bg=p.bg_elevated, fg=p.text_primary, bd=0, padx=14, pady=7, cursor="hand2", font=(FONT_FAMILY, 9), state="disabled", command=self._on_stop)
        self.btn_stop.pack(side="left", padx=(0, 8))
        self.btn_capture = tk.Button(ctrl_row, text="Capture Image", bg=p.bg_elevated, fg=p.text_primary, bd=0, padx=14, pady=7, cursor="hand2", font=(FONT_FAMILY, 9), state="disabled", command=self._on_capture)
        self.btn_capture.pack(side="left", padx=(0, 8))
        self.btn_retake = tk.Button(ctrl_row, text="Retake / Clear", bg=p.bg_elevated, fg=p.text_secondary, bd=0, padx=12, pady=7, cursor="hand2", font=(FONT_FAMILY, 9), command=self._on_retake)
        self.btn_retake.pack(side="left")

        self.mode_badge = tk.Label(left, text="LIVE PREVIEW: OFF  ·  No images retained", font=(FONT_FAMILY, 8), fg=p.text_muted, bg=p.bg_card)
        self.mode_badge.pack(anchor="w", padx=16, pady=(0, 12))

        # Right column: Question input + Vision result
        right = tk.Frame(body, bg=p.bg_card, width=370, highlightthickness=1, highlightbackground=p.border_subtle)
        right.pack(side="right", fill="y")
        right.pack_propagate(False)

        tk.Label(right, text="Ask AETHRON About the Image", font=(FONT_FAMILY, 11, "bold"), fg=p.text_primary, bg=p.bg_card).pack(anchor="w", padx=16, pady=(16, 6))
        tk.Label(right, text="Uses genuine local vision model (moondream:latest). Ephemeral frames only.", font=(FONT_FAMILY, 8), fg=p.text_muted, bg=p.bg_card, wraplength=330, justify="left").pack(anchor="w", padx=16, pady=(0, 10))

        self.question_entry = tk.Entry(right, font=(FONT_FAMILY, 10), bg=p.bg_elevated, fg=p.text_primary, insertbackground=p.text_primary, bd=0)
        self.question_entry.pack(fill="x", padx=16, pady=(0, 8), ipady=7)
        self.question_entry.insert(0, "Describe what you see.")
        self.question_entry.bind("<Return>", lambda _e: self._on_ask())

        self.btn_ask = tk.Button(right, text="Ask AETHRON", bg=p.accent, fg=p.bg_root, bd=0, padx=14, pady=8, cursor="hand2", font=(FONT_FAMILY, 9, "bold"), command=self._on_ask)
        self.btn_ask.pack(fill="x", padx=16, pady=(0, 8))

        wm_row = tk.Frame(right, bg=p.bg_card)
        wm_row.pack(fill="x", padx=16, pady=(0, 10))
        self.btn_save_wm = tk.Button(wm_row, text="Save to World Model", bg=p.bg_elevated, fg=p.text_secondary, bd=0, padx=8, pady=5, cursor="hand2", font=(FONT_FAMILY, 8), command=self._on_save_world)
        self.btn_save_wm.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.btn_compare = tk.Button(wm_row, text="Compare Previous", bg=p.bg_elevated, fg=p.text_secondary, bd=0, padx=8, pady=5, cursor="hand2", font=(FONT_FAMILY, 8), command=self._on_compare)
        self.btn_compare.pack(side="left", fill="x", expand=True, padx=(4, 0))

        for sample in SAMPLE_QUESTIONS[:4]:
            tk.Button(
                right,
                text=sample,
                bg=p.bg_elevated,
                fg=p.text_secondary,
                bd=0,
                anchor="w",
                padx=10,
                pady=4,
                cursor="hand2",
                font=(FONT_FAMILY, 8),
                command=lambda q=sample: self._set_question_and_ask(q),
            ).pack(fill="x", padx=16, pady=2)

        self.meta_lbl = tk.Label(right, text="Status: Ready  ·  Model: checking…", font=(FONT_FAMILY, 8), fg=p.text_muted, bg=p.bg_card, anchor="w")
        self.meta_lbl.pack(fill="x", padx=16, pady=(14, 4))

        self.result_box = tk.Text(right, font=(FONT_FAMILY, 9), bg=p.bg_sidebar, fg=p.text_primary, bd=0, wrap="word", padx=10, pady=10, height=12, state="disabled")
        self.result_box.pack(fill="both", expand=True, padx=16, pady=(0, 16))

        threading.Thread(target=self._refresh_model_label, daemon=True).start()

    def _refresh_model_label(self) -> None:
        m = self.cam_ctrl.check_vision_model()
        txt = f"Model: {m}" if m else "Model: Unavailable (ollama pull moondream)"
        try:
            self.after(0, lambda: self.meta_lbl.configure(text=f"Status: Ready  ·  {txt}"))
        except (RuntimeError, tk.TclError):
            pass

    def _set_question_and_ask(self, q: str) -> None:
        self.question_entry.delete(0, "end")
        self.question_entry.insert(0, q)
        self._on_ask()

    def _on_start(self) -> None:
        self.cam_ctrl.clear_captured()
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.btn_capture.configure(state="normal")
        self.mode_badge.configure(text="LIVE PREVIEW: ACTIVE  ·  Click Capture Image or Ask AETHRON")
        self.cam_ctrl.start_camera()

    def _on_stop(self) -> None:
        self.cam_ctrl.stop_camera()
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        self.btn_capture.configure(state="disabled")
        self.mode_badge.configure(text="LIVE PREVIEW: OFF  ·  Camera released")

    def _on_capture(self) -> None:
        png = self.cam_ctrl.capture_current_frame()
        if not png:
            self._write_result("No frame available yet. Wait a moment for the camera preview to appear.")
            return
        try:
            self._captured_photo = tk.PhotoImage(data=base64.b64encode(png))
            self.preview_lbl.configure(image=self._captured_photo, text="")
        except Exception:
            pass
        self.mode_badge.configure(text="CAPTURED STILL IMAGE  ·  Ready for Ask AETHRON (ephemeral)")

    def _on_retake(self) -> None:
        self.cam_ctrl.clear_captured()
        self._captured_photo = None
        if self.cam_ctrl.camera_running:
            self.mode_badge.configure(text="LIVE PREVIEW: ACTIVE  ·  Click Capture Image or Ask AETHRON")
        else:
            self.preview_lbl.configure(image="", text="Camera is off.\nClick 'Start Camera' to begin live preview.")
            self.mode_badge.configure(text="LIVE PREVIEW: OFF  ·  No images retained")
        self._write_result("")

    def _on_ask(self) -> None:
        q = self.question_entry.get().strip()
        self.btn_ask.configure(state="disabled", text="Analyzing…")
        self.meta_lbl.configure(text="Status: Analyzing image…")
        self.cam_ctrl.ask_about_image(q)

    def _on_save_world(self) -> None:
        from core.world.world_model import WorldModel

        try:
            res = self.cam_ctrl.save_last_observation(WorldModel())
            self._write_result(f"World Model update: {res}")
        except Exception as exc:
            self._write_result(f"World Model update failed: {exc}")

    def _on_compare(self) -> None:
        self._write_result(self.cam_ctrl.compare_last_observations())

    def _update_live_frame(self, png_bytes: bytes) -> None:
        if self.cam_ctrl.get_captured_png() is not None:
            return  # Keep captured still frozen until Retake.
        try:
            self._live_photo = tk.PhotoImage(data=base64.b64encode(png_bytes))
            self.preview_lbl.configure(image=self._live_photo, text="")
        except Exception:
            pass

    def _update_status(self, state: str, text: str) -> None:
        col = (
            self.palette.status_ready if state == "live"
            else (self.palette.status_error if state in ("error", "unavailable") else self.palette.text_muted)
        )
        self.status_lbl.configure(text=f"● {text}", fg=col)
        if state in ("error", "unavailable"):
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.btn_capture.configure(state="disabled")

    def _update_result(self, payload: Dict[str, Any]) -> None:
        self.btn_ask.configure(state="normal", text="Ask AETHRON")
        status = payload.get("status", "failed")
        model = payload.get("model") or "none"
        lat = payload.get("latency_seconds", 0.0)
        self.meta_lbl.configure(text=f"Status: {status}  ·  Model: {model}  ·  {lat}s  ·  retained=False")
        if status in ("ok", "partial", "no_text"):
            lines = [payload.get("description", "")]
            objs = payload.get("detected_objects") or []
            if objs:
                lines.append("\nObjects: " + ", ".join(objs))
            lims = payload.get("limitations") or []
            if lims:
                lines.append("\nUncertainty: " + "; ".join(lims))
            self._write_result("\n".join(lines))
        else:
            self._write_result(f"[{status}] {payload.get('error') or payload.get('description') or 'Vision inference failed.'}")

    def _write_result(self, text: str) -> None:
        self.result_box.configure(state="normal")
        self.result_box.delete("1.0", "end")
        self.result_box.insert("1.0", text)
        self.result_box.configure(state="disabled")

    def stop_if_active(self) -> None:
        if self.cam_ctrl.camera_running:
            self._on_stop()
