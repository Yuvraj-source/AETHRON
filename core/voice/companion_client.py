"""Lightweight localhost IPC client for AETHRON Akari Voice Companion Service.

Communicates exclusively over ``127.0.0.1`` using newline-delimited JSON.
Zero external dependencies; never sends audio or data over external networks.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_IPC_HOST = "127.0.0.1"
DEFAULT_IPC_PORT = 47831
REPO_ROOT = Path(__file__).resolve().parents[2]


class CompanionClient:
    """Thread-safe localhost client for the background voice service."""

    def __init__(
        self,
        host: str = DEFAULT_IPC_HOST,
        port: int = DEFAULT_IPC_PORT,
        timeout: float = 1.5,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)

    def send(self, payload: Dict[str, Any], timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """Send one JSON command and return the parsed JSON reply, or ``None`` if unreachable."""
        try:
            with socket.create_connection(
                (self.host, self.port),
                timeout=self.timeout if timeout is None else float(timeout),
            ) as sock:
                sock.settimeout(self.timeout if timeout is None else float(timeout))
                data = (json.dumps(payload) + "\n").encode("utf-8")
                sock.sendall(data)
                buf = b""
                while b"\n" not in buf and len(buf) < 1_048_576:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                if not buf:
                    return None
                line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace")
                parsed = json.loads(line)
                return parsed if isinstance(parsed, dict) else None
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def is_running(self) -> bool:
        resp = self.send({"cmd": "ping"}, timeout=0.6)
        return bool(resp and resp.get("ok"))

    def get_status(self) -> Optional[Dict[str, Any]]:
        resp = self.send({"cmd": "status"})
        if resp and resp.get("ok"):
            return resp.get("status", resp)
        return None

    def set_mic_enabled(self, enabled: bool) -> bool:
        resp = self.send({"cmd": "set_mic_enabled", "enabled": bool(enabled)})
        return bool(resp and resp.get("ok"))

    def start_standby(self) -> bool:
        resp = self.send({"cmd": "start_standby"})
        return bool(resp and resp.get("ok"))

    def stop_standby(self) -> bool:
        resp = self.send({"cmd": "stop_standby"})
        return bool(resp and resp.get("ok"))

    def mute(self) -> bool:
        return self.set_mic_enabled(False)

    def unmute(self) -> bool:
        return self.set_mic_enabled(True)

    def shutdown_service(self) -> bool:
        resp = self.send({"cmd": "shutdown"}, timeout=1.5)
        return bool(resp and resp.get("ok"))

    def spawn_service(self, *, wait_seconds: float = 3.0) -> bool:
        """Launch the background voice service windowlessly if not already running."""
        if self.is_running():
            return True
        pyw = REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
        exe = str(pyw) if pyw.is_file() else sys.executable
        creationflags = 0
        if sys.platform == "win32":
            # Avoid combining DETACHED_PROCESS with CREATE_NO_WINDOW (conflicting Win32 flags).
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            )
        try:
            log_path = REPO_ROOT / "data" / "companion_service.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_fh = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
        except OSError:
            log_fh = None
        try:
            subprocess.Popen(
                [exe, "-m", "core.voice.companion_service"],
                cwd=str(REPO_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
                stderr=log_fh if log_fh is not None else subprocess.DEVNULL,
                creationflags=creationflags,
                close_fds=True,
            )
        except OSError:
            return False
        finally:
            if log_fh is not None:
                try:
                    log_fh.close()
                except OSError:
                    pass

        deadline = time.monotonic() + max(0.2, float(wait_seconds))
        while time.monotonic() < deadline:
            if self.is_running():
                return True
            time.sleep(0.15)
        return self.is_running()
