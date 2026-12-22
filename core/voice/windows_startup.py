"""Transparent, user-controlled Windows Startup manager for Akari Voice Companion.

Uses the standard per-user Windows Startup folder:
    %APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\AETHRON_Akari_Voice.vbs

No hidden services, no registry persistence, and no admin elevation required.
Users can inspect, enable, or remove the startup launcher at any time.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Optional

STARTUP_SCRIPT_NAME = "AETHRON_Akari_Voice.vbs"
REPO_ROOT = Path(__file__).resolve().parents[2]


def get_startup_dir() -> Path:
    """Return the current user's Windows Startup directory."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def get_startup_script_path(startup_dir: Optional[Path] = None) -> Path:
    base = Path(startup_dir) if startup_dir is not None else get_startup_dir()
    return base / STARTUP_SCRIPT_NAME


def get_pythonw_path(repo_root: Optional[Path] = None) -> Path:
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    return root / ".venv" / "Scripts" / "pythonw.exe"


def _build_vbs_launcher(pythonw_path: Path, repo_root: Path) -> str:
    py_str = str(pythonw_path).replace('"', '""')
    root_str = str(repo_root).replace('"', '""')
    cmd = f'"{py_str}" -m core.voice.companion_service'
    return (
        "' Transparent startup launcher for AETHRON Akari Background Voice Companion.\n"
        "' Remove this file or disable it in AETHRON Settings -> Appearance / Voice Companion.\n"
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'WshShell.CurrentDirectory = "{root_str}"\n'
        f'WshShell.Run "{cmd.replace(chr(34), chr(34) * 2)}", 0, False\n'
    )


def is_startup_enabled(startup_dir: Optional[Path] = None) -> bool:
    try:
        return get_startup_script_path(startup_dir).is_file()
    except OSError:
        return False


def enable_startup(
    *,
    startup_dir: Optional[Path] = None,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Create the transparent per-user Startup folder launcher."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    pyw = get_pythonw_path(root)
    script_path = get_startup_script_path(startup_dir)
    if not pyw.is_file():
        return {
            "ok": False,
            "enabled": is_startup_enabled(startup_dir),
            "path": str(script_path),
            "error": f"pythonw.exe not found at {pyw}",
        }
    try:
        script_path.parent.mkdir(parents=True, exist_ok=True)
        content = _build_vbs_launcher(pyw, root)
        script_path.write_text(content, encoding="utf-8")
        return {
            "ok": True,
            "enabled": True,
            "path": str(script_path),
            "pythonw": str(pyw),
        }
    except OSError as exc:
        return {
            "ok": False,
            "enabled": is_startup_enabled(startup_dir),
            "path": str(script_path),
            "error": str(exc),
        }


def disable_startup(*, startup_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Remove the transparent per-user Startup folder launcher."""
    script_path = get_startup_script_path(startup_dir)
    try:
        if script_path.exists():
            script_path.unlink()
        return {"ok": True, "enabled": False, "path": str(script_path)}
    except OSError as exc:
        return {
            "ok": False,
            "enabled": script_path.is_file(),
            "path": str(script_path),
            "error": str(exc),
        }


def startup_status(
    *,
    startup_dir: Optional[Path] = None,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    pyw = get_pythonw_path(root)
    script_path = get_startup_script_path(startup_dir)
    try:
        enabled = script_path.is_file()
    except OSError:
        enabled = False
    try:
        pyw_ok = pyw.is_file()
    except OSError:
        pyw_ok = False
    return {
        "enabled": enabled,
        "path": str(script_path),
        "pythonw_exists": pyw_ok,
        "pythonw_path": str(pyw),
    }
