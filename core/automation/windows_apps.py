"""Universal Windows Application & Browser Execution Adapter (Phase 9.3).

Provides typed, validated, auditable operations for resolving and launching
installed Windows applications and opening web URLs without unrestricted shell
execution.

Hard invariants:
- NO ``shell=True`` execution and NO unrestricted shell launchers (``cmd``,
  ``powershell`` excluded from app resolution).
- Process started != window verified; browser launch != webpage loaded.
- Browser navigation always stays ``verified=False`` (``launched_unverified``)
  unless an independent page-state check confirms navigation.
- Missing apps are reported honestly — never silently installed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import webbrowser
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

_URL_RE = re.compile(r"(https?://[^\s,;\"'>)]+)", re.IGNORECASE)
_OPEN_SPLIT_RE = re.compile(r"\b(?:and\s+then|then|and)\b", re.IGNORECASE)
_OPEN_VERB_RE = re.compile(r"\b(?:open|launch|start)\s+(?:my\s+|the\s+)?(.+)", re.IGNORECASE)

# Blocked unrestricted shell binaries.
_BLOCKED_SHELLS = frozenset({"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "wt", "wt.exe"})

# Reusable well-known Windows application aliases.
_APP_ALIASES: Dict[str, Tuple[List[str], List[str]]] = {
    "calculator": (["calc.exe"], ["CalculatorApp.exe", "Calculator.exe", "calc.exe"]),
    "calc": (["calc.exe"], ["CalculatorApp.exe", "Calculator.exe", "calc.exe"]),
    "notepad": (["notepad.exe"], ["notepad.exe", "Notepad.exe"]),
    "paint": (["mspaint.exe"], ["mspaint.exe"]),
    "explorer": (["explorer.exe"], ["explorer.exe"]),
    "file explorer": (["explorer.exe"], ["explorer.exe"]),
    "microsoft word": (
        [
            "WINWORD.EXE",
            r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE",
        ],
        ["WINWORD.EXE"],
    ),
    "word": (
        [
            "WINWORD.EXE",
            r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE",
        ],
        ["WINWORD.EXE"],
    ),
    "chrome": (
        [
            "chrome.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ],
        ["chrome.exe"],
    ),
    "google chrome": (
        [
            "chrome.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ],
        ["chrome.exe"],
    ),
    "edge": (
        [
            "msedge.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
        ["msedge.exe"],
    ),
    "microsoft edge": (
        [
            "msedge.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
        ["msedge.exe"],
    ),
}

_WEBSITE_ALIASES: Dict[str, str] = {
    "wikipedia": "https://www.wikipedia.org",
    "chatgpt": "https://chatgpt.com",
    "github": "https://github.com",
    "google": "https://www.google.com",
    "youtube": "https://www.youtube.com",
}


@dataclass
class AppResolution:
    app_name: str
    executable: str = ""
    args: List[str] = field(default_factory=list)
    process_names: List[str] = field(default_factory=list)
    kind: str = "unknown"  # win32 | launcher | url | blocked | unknown
    found: bool = False
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class WindowsActionResult:
    action_kind: str  # launch_app | open_browser
    target: str
    status: str  # process_started | launched_unverified | app_not_found | approval_required | blocked_shell | failed | invalid_parameters
    process_started: bool = False
    window_detected: bool = False
    verified: bool = False
    executable: str = ""
    output: str = ""
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def resolve_website_alias(text: str) -> Optional[str]:
    """Resolve an explicit http(s) URL or well-known website alias."""
    m = _URL_RE.search(text or "")
    if m:
        url = m.group(1).rstrip(".,;:")
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return url
    low = (text or "").lower()
    for alias, url in _WEBSITE_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", low):
            return url
    return None


def resolve_windows_application(name: str, *, project_root: Optional[Path] = None) -> AppResolution:
    """Resolve an application name to a validated executable path safely."""
    raw = (name or "").strip().strip(".,;:\"'")
    low = raw.lower()
    if not low:
        return AppResolution(app_name=raw, kind="unknown", found=False, reason="Empty application name.")
    if low in _BLOCKED_SHELLS:
        return AppResolution(app_name=raw, kind="blocked", found=False, reason="Unrestricted shell launch is blocked by safety policy.")

    # Special AETHRON desktop launcher resolution.
    if low == "aethron":
        root = project_root or Path(__file__).resolve().parent.parent.parent
        launcher = root / "desktop" / "run_desktop.py"
        venv_py = root / ".venv" / "Scripts" / "python.exe"
        if launcher.is_file():
            exe = str(venv_py if venv_py.is_file() else Path(os.sys.executable))
            return AppResolution(
                app_name="AETHRON",
                executable=exe,
                args=[str(launcher)],
                process_names=["python.exe", "pythonw.exe"],
                kind="launcher",
                found=True,
                reason="Resolved AETHRON desktop launcher.",
            )
        return AppResolution(app_name="AETHRON", kind="unknown", found=False, reason="AETHRON launcher not found.")

    # Known aliases.
    if low in _APP_ALIASES:
        candidates, proc_names = _APP_ALIASES[low]
        for cand in candidates:
            if os.path.isabs(cand) and os.path.isfile(cand):
                return AppResolution(raw, cand, process_names=proc_names, kind="win32", found=True, reason="Resolved via known installation path.")
            found = shutil.which(cand)
            if found:
                return AppResolution(raw, found, process_names=proc_names, kind="win32", found=True, reason="Resolved via PATH.")
        return AppResolution(raw, kind="unknown", found=False, reason=f"Application '{raw}' not found on system.")

    # Generic installed executable on PATH.
    found = shutil.which(raw) or shutil.which(f"{raw}.exe")
    if found:
        pname = Path(found).name
        if pname.lower() in _BLOCKED_SHELLS:
            return AppResolution(raw, kind="blocked", found=False, reason="Unrestricted shell launch is blocked.")
        return AppResolution(raw, found, process_names=[pname], kind="win32", found=True, reason="Resolved via PATH.")

    return AppResolution(raw, kind="unknown", found=False, reason=f"Application '{raw}' is not recognized or installed on PATH.")


def is_process_running(process_names: Sequence[str]) -> Tuple[bool, List[str]]:
    """Safely check running Windows processes via ``tasklist`` (``shell=False``)."""
    targets = {n.lower() for n in process_names if n}
    if not targets:
        return False, []
    try:
        proc = subprocess.run(
            ["tasklist", "/NH", "/FO", "CSV"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        matched: List[str] = []
        for line in (proc.stdout or "").splitlines():
            if not line.startswith('"'):
                continue
            name = line.split('"', 2)[1]
            if name.lower() in targets and name not in matched:
                matched.append(name)
        return bool(matched), matched
    except Exception:
        return False, []


def launch_windows_app(
    app_name: str,
    *,
    approved: bool = False,
    project_root: Optional[Path] = None,
    launcher: Optional[Callable[[List[str]], Any]] = None,
    process_checker: Optional[Callable[[Sequence[str]], Tuple[bool, List[str]]]] = None,
) -> WindowsActionResult:
    """Resolve and launch a Windows application safely (requires ``approved=True``)."""
    if not approved:
        return WindowsActionResult(
            action_kind="launch_app", target=app_name, status="approval_required",
            error=f"Explicit user approval required to launch '{app_name}'.",
        )
    res = resolve_windows_application(app_name, project_root=project_root)
    if res.kind == "blocked":
        return WindowsActionResult(
            action_kind="launch_app", target=app_name, status="blocked_shell",
            error=res.reason,
        )
    if not res.found:
        return WindowsActionResult(
            action_kind="launch_app", target=app_name, status="app_not_found",
            error=res.reason,
        )

    cmd = [res.executable, *res.args]
    try:
        if launcher is not None:
            launcher(cmd)
        else:
            subprocess.Popen(cmd, shell=False, close_fds=True)
    except Exception as exc:
        return WindowsActionResult(
            action_kind="launch_app", target=app_name, status="failed",
            executable=res.executable, error=f"Failed to launch '{app_name}': {exc}",
        )

    checker = process_checker or is_process_running
    running, matched = checker(res.process_names)
    if not running and launcher is None:
        time.sleep(0.5)
        running, matched = checker(res.process_names)

    if running:
        return WindowsActionResult(
            action_kind="launch_app", target=res.app_name, status="process_started",
            process_started=True, window_detected=False, verified=True,
            executable=res.executable,
            output=f"Launched '{res.app_name}' ({res.executable}). Running process confirmed: {', '.join(matched)}. (Window visibility not separately verified.)",
        )
    return WindowsActionResult(
        action_kind="launch_app", target=res.app_name, status="launched_unverified",
        process_started=True, window_detected=False, verified=False,
        executable=res.executable,
        output=f"Launch requested for '{res.app_name}' ({res.executable}), but running process was not independently confirmed.",
    )


def open_url_in_default_browser(
    url: str,
    *,
    approved: bool = False,
    opener: Optional[Callable[[str], bool]] = None,
) -> WindowsActionResult:
    """Open an http/https URL in the default browser (never claims page loaded)."""
    if not approved:
        return WindowsActionResult(
            action_kind="open_browser", target=url, status="approval_required",
            error=f"Explicit user approval required to open '{url}'.",
        )
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return WindowsActionResult(
            action_kind="open_browser", target=url, status="invalid_parameters",
            error=f"Rejected invalid or unsafe URL: {url}",
        )
    try:
        ok = bool((opener or webbrowser.open)(url))
    except Exception as exc:
        return WindowsActionResult(
            action_kind="open_browser", target=url, status="failed",
            error=f"Browser launch failed: {exc}",
        )
    if not ok:
        return WindowsActionResult(
            action_kind="open_browser", target=url, status="failed",
            error=f"OS reported browser did not launch for '{url}'.",
        )
    return WindowsActionResult(
        action_kind="open_browser", target=url, status="launched_unverified",
        process_started=True, window_detected=False, verified=False,
        output=f"Default browser launch requested for {url}. Webpage load is NOT independently verified.",
    )


def parse_open_intent_steps(task_description: str) -> List[Dict[str, str]]:
    """Parse single or multi-step 'open X [and then open Y]' requests generically."""
    text = (task_description or "").strip()
    if not text:
        return []
    steps: List[Dict[str, str]] = []
    for raw_clause in _OPEN_SPLIT_RE.split(text):
        clause = raw_clause.strip().strip(".,;:")
        m = _OPEN_VERB_RE.search(clause)
        if not m:
            continue
        target_phrase = m.group(1).strip().strip(".,;:")
        # Check website URL or alias first.
        url = resolve_website_alias(target_phrase)
        if url:
            steps.append({"action_kind": "open_browser", "target": url})
            continue
        # Strip trailing "in my browser" phrases.
        if "default browser" in target_phrase.lower() or target_phrase.lower() == "browser":
            steps.append({"action_kind": "open_browser", "target": "https://www.google.com"})
            continue
        app_clean = re.sub(r"\s+(?:app|application|program)$", "", target_phrase, flags=re.IGNORECASE).strip()
        if app_clean:
            steps.append({"action_kind": "launch_app", "target": app_clean})
    return steps
