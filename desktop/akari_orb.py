"""Persistent floating Akari desktop voice indicator (Phase 10.18A).

Lightweight, independent Tkinter process that connects strictly as an IPC
client to the existing Phase 10.18 background ``VoiceCompanionService``
(``127.0.0.1:47831``). Never opens a microphone stream, never loads Vosk or
Whisper, and never fakes healthy standby status when telemetry is stale or
the service is unreachable.

Single-instance enforcement binds ``127.0.0.1:47832`` so multiple orbs
cannot stack on top of each other.
"""

from __future__ import annotations

import math
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from typing import Any, Dict, Optional, Tuple

from core.voice.companion_client import CompanionClient, DEFAULT_IPC_PORT

DEFAULT_ORB_LOCK_PORT = 47832
DEFAULT_POLL_INTERVAL_S = 0.75
DEFAULT_STALE_TIMEOUT_S = 3.5
REPO_ROOT = Path(__file__).resolve().parents[1]

# Canonical visual indicator states
ORB_STANDBY = "standby"
ORB_WAKE_DETECTED = "wake_detected"
ORB_LISTENING = "listening"
ORB_PROCESSING = "processing"
ORB_SPEAKING = "speaking"
ORB_COMPLETED = "completed"
ORB_MUTED = "muted"
ORB_MIC_NO_INPUT = "mic_no_input"
ORB_MIC_ERROR = "mic_error"
ORB_UNKNOWN = "unknown"
ORB_SERVICE_UNAVAILABLE = "service_unavailable"

# Japanese Akari / Sakura palette per orb state
_STATE_STYLE: Dict[str, Dict[str, str]] = {
    ORB_STANDBY: {
        "outer": "#35264A", "ring": "#E99BC1", "core": "#B8A7E8", "dot": "#E99BC1",
        "label": "Standby — listening for Hey Akari / Hey Akira",
    },
    ORB_WAKE_DETECTED: {
        "outer": "#6E355E", "ring": "#FBCFE8", "core": "#F472B6", "dot": "#FEF3C7",
        "label": "Wake detected — Akari awakened",
    },
    ORB_LISTENING: {
        "outer": "#2A395C", "ring": "#93C5FD", "core": "#60A5FA", "dot": "#E0F2FE",
        "label": "Listening for command…",
    },
    ORB_PROCESSING: {
        "outer": "#3E2F4F", "ring": "#E3B36B", "core": "#C4B5FD", "dot": "#FEF3C7",
        "label": "Processing / executing command…",
    },
    ORB_SPEAKING: {
        "outer": "#5A2F49", "ring": "#F9A8D4", "core": "#E3B36B", "dot": "#FFF7ED",
        "label": "Speaking response…",
    },
    ORB_COMPLETED: {
        "outer": "#23453A", "ring": "#6EE7B7", "core": "#34D399", "dot": "#ECFDF5",
        "label": "Command completed",
    },
    ORB_UNKNOWN: {
        "outer": "#2B2638", "ring": "#9CA3AF", "core": "#4B5563", "dot": "#FCD34D",
        "label": "Voice state unknown / stale telemetry",
    },
    ORB_MUTED: {
        "outer": "#252433", "ring": "#646078", "core": "#434054", "dot": "#9490A8",
        "label": "Muted / hands-free disabled",
    },
    ORB_MIC_NO_INPUT: {
        "outer": "#3D3222", "ring": "#FBBF24", "core": "#92400E", "dot": "#FEF3C7",
        "label": "Mic open / no input signal yet",
    },
    ORB_MIC_ERROR: {
        "outer": "#4B232B", "ring": "#F59E0B", "core": "#EF4444", "dot": "#FEF08A",
        "label": "Microphone or wake detector error",
    },
    ORB_SERVICE_UNAVAILABLE: {
        "outer": "#211F2D", "ring": "#6B7280", "core": "#374151", "dot": "#F87171",
        "label": "Voice companion unavailable",
    },
}

_TRANSPARENT_KEY = "#010203"


def classify_orb_state(
    status: Optional[Dict[str, Any]],
    *,
    stale: bool = False,
) -> str:
    """Map genuine companion IPC telemetry to an honest orb visual state.

    Never returns ``standby`` unless the service is running, telemetry is fresh,
    hands-free mic is enabled, the mic stream is OPEN, and the wake detector is
    actively RUNNING.
    """
    if stale or not isinstance(status, dict) or not status.get("running"):
        return ORB_SERVICE_UNAVAILABLE

    raw_state = str(status.get("state", "")).strip().lower()
    mic_enabled = bool(status.get("mic_enabled"))
    if not mic_enabled or raw_state == "muted":
        return ORB_MUTED

    mic_open = bool(status.get("mic_stream_open"))
    wake_run = bool(status.get("wake_listener_running"))
    if raw_state == "error" or not mic_open or not wake_run:
        return ORB_MIC_ERROR

    if raw_state == "speaking":
        return ORB_SPEAKING
    if raw_state == "completed":
        return ORB_COMPLETED
    if raw_state in ("processing", "executing"):
        return ORB_PROCESSING
    if raw_state == "listening":
        return ORB_LISTENING
    if raw_state == "wake_detected":
        return ORB_WAKE_DETECTED
    if raw_state == "standby":
        # Only report healthy green/sakura standby when live audio buffers are actually flowing.
        if "frames_processed" in status and int(status.get("frames_processed", 0)) == 0 and float(status.get("uptime_s", 0.0)) >= 3.0:
            return ORB_MIC_NO_INPUT
        return ORB_STANDBY

    return ORB_UNKNOWN


def format_orb_tooltip(status: Optional[Dict[str, Any]], orb_state: str) -> str:
    """Return concise human-readable telemetry tooltip text."""
    base = _STATE_STYLE.get(orb_state, _STATE_STYLE[ORB_SERVICE_UNAVAILABLE])["label"]
    if not isinstance(status, dict):
        return base
    pid = status.get("pid", "?")
    mic_open = "OPEN" if status.get("mic_stream_open") else "CLOSED"
    wake_run = "ON" if status.get("wake_listener_running") else "OFF"
    rms = status.get("last_rms", 0.0)
    frames = status.get("frames_processed", 0)
    lat = status.get("last_latency_ms") or {}
    lat_str = f" · proc {lat.get('process_ms')}ms" if "process_ms" in lat else ""
    last_wake = status.get("last_wake_phrase") or "—"
    return f"Akari · {base}\nPID {pid} · Mic {mic_open} · Wake {wake_run} · Frames {frames} · RMS {rms}{lat_str}\nLast wake: {last_wake}"


def acquire_orb_instance_lock(port: int = DEFAULT_ORB_LOCK_PORT) -> Optional[socket.socket]:
    """Bind a localhost guard socket so only one floating orb runs at a time."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    try:
        sock.bind(("127.0.0.1", int(port)))
        sock.listen(1)
        return sock
    except OSError:
        sock.close()
        return None


def spawn_floating_orb() -> bool:
    """Launch the floating Akari orb detached and windowlessly."""
    pyw = REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw) if pyw.is_file() else sys.executable
    creationflags = 0
    if sys.platform == "win32":
        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    try:
        subprocess.Popen(
            [exe, "-m", "desktop.akari_orb"],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            close_fds=True,
        )
        return True
    except OSError:
        return False


class AkariFloatingOrb:
    """Floating Sakura/Akari desktop voice indicator backed strictly by IPC."""

    def __init__(
        self,
        *,
        client: Optional[CompanionClient] = None,
        root: Optional[tk.Tk] = None,
        size: int = 84,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        stale_timeout_s: float = DEFAULT_STALE_TIMEOUT_S,
        ipc_port: int = DEFAULT_IPC_PORT,
    ) -> None:
        self.client = client or CompanionClient(port=ipc_port)
        self.size = max(56, int(size))
        self.poll_interval_s = float(poll_interval_s)
        self.stale_timeout_s = float(stale_timeout_s)

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._latest_status: Optional[Dict[str, Any]] = None
        self._last_ok_mono: float = 0.0
        self._orb_state: str = ORB_SERVICE_UNAVAILABLE
        self._phase: float = 0.0
        self._angle: float = 0.0
        self._drag_origin: Tuple[int, int] = (0, 0)
        self._tooltip_win: Optional[tk.Toplevel] = None
        self._poll_thread: Optional[threading.Thread] = None

        self._owns_root = root is None
        self.root = root if root is not None else tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=_TRANSPARENT_KEY)
        try:
            self.root.attributes("-transparentcolor", _TRANSPARENT_KEY)
        except tk.TclError:
            pass

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x0 = max(20, sw - self.size - 32)
        y0 = max(20, sh - self.size - 86)
        self.root.geometry(f"{self.size}x{self.size}+{x0}+{y0}")

        self.canvas = tk.Canvas(
            self.root,
            width=self.size,
            height=self.size,
            bg=_TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
            cursor="fleur",
        )
        self.canvas.pack(fill="both", expand=True)

        # Drag support
        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_motion)
        # Hover tooltip
        self.canvas.bind("<Enter>", self._show_tooltip)
        self.canvas.bind("<Leave>", self._hide_tooltip)
        # Context menu
        self.menu = tk.Menu(self.root, tearoff=0, bg="#1E1B31", fg="#EAEBF5", activebackground="#6E3D5E", activeforeground="#FFFFFF")
        self.menu.add_command(label="Enable Hands-Free", command=self._cmd_enable_handsfree)
        self.menu.add_command(label="Disable / Mute Microphone", command=self._cmd_mute)
        self.menu.add_separator()
        self.menu.add_command(label="Open AETHRON", command=self._cmd_open_ui)
        self.menu.add_command(label="Restart Voice Companion", command=self._cmd_restart_service)
        self.menu.add_separator()
        self.menu.add_command(label="Hide Orb (Keep Companion Running)", command=self.close_orb_only)
        self.menu.add_command(label="Exit Companion", command=self._cmd_exit_companion)
        self.canvas.bind("<Button-3>", self._show_menu)

        self._draw()

    @property
    def orb_state(self) -> str:
        with self._lock:
            return self._orb_state

    # -- telemetry polling -----------------------------------------------

    def poll_once(self) -> str:
        """Fetch one live IPC snapshot and update ``orb_state`` honestly."""
        st = self.client.get_status()
        now = time.monotonic()
        with self._lock:
            if st is not None:
                self._latest_status = st
                self._last_ok_mono = now
                stale = False
            else:
                self._latest_status = None
                stale = True
            self._orb_state = classify_orb_state(self._latest_status, stale=stale)
            return self._orb_state

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            self.poll_once()
            self._stop_event.wait(self.poll_interval_s)

    # -- rendering -------------------------------------------------------

    def _draw(self) -> None:
        c = self.canvas
        c.delete("all")
        sz = float(self.size)
        mid = sz / 2.0
        state = self.orb_state
        st = _STATE_STYLE.get(state, _STATE_STYLE[ORB_SERVICE_UNAVAILABLE])
        pulse = (math.sin(self._phase) + 1.0) / 2.0

        # Outer aura halo
        r_outer = sz * (0.43 + (pulse * 0.04 if state in (ORB_STANDBY, ORB_WAKE_DETECTED, ORB_LISTENING, ORB_SPEAKING) else 0.0))
        c.create_oval(mid - r_outer, mid - r_outer, mid + r_outer, mid + r_outer, fill=st["outer"], outline=st["ring"], width=2)

        # Processing rotating energy arc
        if state == ORB_PROCESSING:
            ra = sz * 0.36
            c.create_arc(
                mid - ra, mid - ra, mid + ra, mid + ra,
                start=self._angle, extent=130, style="arc", outline=st["ring"], width=3,
            )
        elif state in (ORB_LISTENING, ORB_WAKE_DETECTED):
            rr = sz * (0.30 + pulse * 0.09)
            c.create_oval(mid - rr, mid - rr, mid + rr, mid + rr, outline=st["ring"], width=2)
        elif state == ORB_SPEAKING:
            rw = sz * (0.28 + pulse * 0.07)
            c.create_oval(mid - rw, mid - rw, mid + rw, mid + rw, outline=st["dot"], width=2)

        # Inner Akari orb core
        rc = sz * (0.21 + (pulse * 0.03 if state not in (ORB_MUTED, ORB_SERVICE_UNAVAILABLE) else 0.0))
        c.create_oval(mid - rc, mid - rc, mid + rc, mid + rc, fill=st["core"], outline="")
        rd = rc * 0.42
        c.create_oval(mid - rd, mid - rd, mid + rd, mid + rd, fill=st["dot"], outline="")

        # Clear mute / error / unavailable glyph
        if state == ORB_MUTED:
            c.create_line(mid - 10, mid + 10, mid + 10, mid - 10, fill="#EAEBF5", width=2)
        elif state in (ORB_MIC_ERROR, ORB_SERVICE_UNAVAILABLE):
            c.create_text(mid, mid, text="!" if state == ORB_MIC_ERROR else "×", fill="#FFFFFF", font=("Segoe UI", 14, "bold"))

    def _tick(self) -> None:
        if self._stop_event.is_set():
            return
        state = self.orb_state
        speed = 0.24 if state in (ORB_WAKE_DETECTED, ORB_LISTENING, ORB_SPEAKING) else 0.08
        self._phase = (self._phase + speed) % (2.0 * math.pi)
        self._angle = (self._angle + (6.0 if state == ORB_PROCESSING else 1.5)) % 360.0
        self._draw()
        delay = 55 if state in (ORB_WAKE_DETECTED, ORB_LISTENING, ORB_PROCESSING, ORB_SPEAKING) else 140
        self.root.after(delay, self._tick)

    # -- interactions ----------------------------------------------------

    def _on_drag_start(self, event) -> None:
        self._drag_origin = (event.x, event.y)

    def _on_drag_motion(self, event) -> None:
        dx = event.x - self._drag_origin[0]
        dy = event.y - self._drag_origin[1]
        x = self.root.winfo_x() + dx
        y = self.root.winfo_y() + dy
        self.root.geometry(f"+{x}+{y}")

    def _show_menu(self, event) -> None:
        self._hide_tooltip()
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _show_tooltip(self, _event=None) -> None:
        if self._tooltip_win is not None:
            return
        with self._lock:
            st = dict(self._latest_status) if isinstance(self._latest_status, dict) else None
            os_state = self._orb_state
        text = format_orb_tooltip(st, os_state)
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg="#1E1B31")
        tk.Label(
            win, text=text, bg="#1E1B31", fg="#EAEBF5",
            font=("Segoe UI", 8), padx=8, pady=5, justify="left",
            highlightbackground="#E99BC1", highlightthickness=1,
        ).pack()
        x = max(10, self.root.winfo_x() - 180)
        y = max(10, self.root.winfo_y() - 56)
        win.geometry(f"+{x}+{y}")
        self._tooltip_win = win

    def _hide_tooltip(self, _event=None) -> None:
        if self._tooltip_win is not None:
            try:
                self._tooltip_win.destroy()
            except tk.TclError:
                pass
            self._tooltip_win = None

    def _cmd_enable_handsfree(self) -> None:
        threading.Thread(target=lambda: self.client.set_mic_enabled(True), daemon=True).start()

    def _cmd_mute(self) -> None:
        threading.Thread(target=lambda: self.client.set_mic_enabled(False), daemon=True).start()

    def _cmd_open_ui(self) -> None:
        pyw = REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
        exe = str(pyw) if pyw.is_file() else sys.executable
        try:
            subprocess.Popen(
                [exe, str(REPO_ROOT / "desktop" / "run_desktop.py")],
                cwd=str(REPO_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError:
            pass

    def _cmd_restart_service(self) -> None:
        def _restart():
            self.client.shutdown_service()
            time.sleep(0.6)
            self.client.spawn_service(wait_seconds=5.0)
            self.poll_once()
        threading.Thread(target=_restart, daemon=True).start()

    def _cmd_exit_companion(self) -> None:
        self.client.shutdown_service()
        self.close_orb_only()

    def close_orb_only(self) -> None:
        """Close the floating orb WITHOUT stopping the background companion."""
        self._stop_event.set()
        self._hide_tooltip()
        if self._owns_root:
            try:
                self.root.destroy()
            except tk.TclError:
                pass

    def run(self) -> None:
        self._poll_thread = threading.Thread(target=self._poll_loop, name="akari-orb-poll", daemon=True)
        self._poll_thread.start()
        self._tick()
        self.root.mainloop()


def main() -> int:
    guard = acquire_orb_instance_lock()
    if guard is None:
        return 0
    try:
        orb = AkariFloatingOrb()
        orb.run()
    finally:
        try:
            guard.close()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
