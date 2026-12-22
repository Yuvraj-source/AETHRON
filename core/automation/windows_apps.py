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
    availability_status: str = "unknown"  # available_usable | not_installed | blocked_shell | discovery_failed | unknown
    found: bool = False
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def discover_registry_app_paths() -> Dict[str, str]:
    """Dynamically discover installed Windows executables via Registry App Paths.

    Uses read-only stdlib ``winreg`` (zero extra dependencies, safe on non-Windows).
    Returns mapping of lowercase executable stem (e.g. ``'firefox'``) to full path.
    """
    discovered: Dict[str, str] = {}
    if os.name != "nt":
        return discovered
    try:
        import winreg
    except ImportError:
        return discovered

    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for sub in (
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths",
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths",
        ):
            try:
                with winreg.OpenKey(root, sub) as k:
                    idx = 0
                    while True:
                        try:
                            key_name = winreg.EnumKey(k, idx)
                            idx += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(k, key_name) as sk:
                                val, _ = winreg.QueryValueEx(sk, None)
                            exe_path = str(val or "").strip().strip('"')
                            if not exe_path or not os.path.isfile(exe_path):
                                continue
                            stem = Path(exe_path).stem.lower()
                            pname = Path(exe_path).name.lower()
                            if pname in _BLOCKED_SHELLS or stem in _BLOCKED_SHELLS:
                                continue
                            discovered.setdefault(stem, exe_path)
                        except OSError:
                            continue
            except OSError:
                continue
    return discovered


def list_installed_browsers(*, registry_apps: Optional[Dict[str, str]] = None) -> List[str]:
    """Return sorted list of installed browser names discovered dynamically."""
    reg = registry_apps if registry_apps is not None else discover_registry_app_paths()
    known_browser_stems = ("brave", "chrome", "firefox", "msedge", "opera", "vivaldi", "arc")
    found: List[str] = []
    for stem in known_browser_stems:
        if stem in reg or shutil.which(f"{stem}.exe"):
            found.append(stem)
    return found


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


# Trailing descriptive noun suffixes that are NOT part of an executable name.
_DESCRIPTIVE_SUFFIX_RE = re.compile(
    r"(?:\s+(?:app|application|program|browser|web\s+browser|editor|viewer|client|tool|utility|software|window))+$",
    re.IGNORECASE,
)


def normalize_app_name(name: str) -> str:
    """Strip punctuation and trailing descriptive noun suffixes generically."""
    cleaned = (name or "").strip().strip(".,;:\"'")
    cleaned = re.sub(r"^(?:the|my|a|an)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = _DESCRIPTIVE_SUFFIX_RE.sub("", cleaned).strip()
    return cleaned


def resolve_windows_application(
    name: str,
    *,
    project_root: Optional[Path] = None,
    registry_apps: Optional[Dict[str, str]] = None,
) -> AppResolution:
    """Resolve an application name dynamically via launcher, aliases, Registry App Paths, and PATH."""
    raw = normalize_app_name(name)
    low = raw.lower()
    if not low:
        return AppResolution(app_name=raw, kind="unknown", availability_status="unknown", found=False, reason="Empty application name.")
    if low in _BLOCKED_SHELLS:
        return AppResolution(app_name=raw, kind="blocked", availability_status="blocked_shell", found=False, reason="Unrestricted shell launch is blocked by safety policy.")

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
                availability_status="available_usable",
                found=True,
                reason="Resolved AETHRON desktop launcher.",
            )
        return AppResolution(app_name="AETHRON", kind="unknown", availability_status="not_installed", found=False, reason="AETHRON launcher not found.")

    reg = registry_apps if registry_apps is not None else discover_registry_app_paths()

    # Known aliases (PATH, known path, then Registry App Paths).
    if low in _APP_ALIASES:
        candidates, proc_names = _APP_ALIASES[low]
        for cand in candidates:
            if os.path.isabs(cand) and os.path.isfile(cand):
                return AppResolution(raw, cand, process_names=proc_names, kind="win32", availability_status="available_usable", found=True, reason="Resolved via known installation path.")
            found = shutil.which(cand)
            if found:
                return AppResolution(raw, found, process_names=proc_names, kind="win32", availability_status="available_usable", found=True, reason="Resolved via PATH.")
            stem = Path(cand).stem.lower()
            if stem in reg:
                return AppResolution(raw, reg[stem], process_names=proc_names, kind="win32", availability_status="available_usable", found=True, reason="Resolved via Windows Registry App Paths.")
        return AppResolution(raw, kind="unknown", availability_status="not_installed", found=False, reason=f"Application '{raw}' not found on system.")

    # Dynamic Windows Registry App Paths discovery (handles Firefox, Brave, Excel, PowerPoint, etc.).
    compact = re.sub(r"[\s_\-]+", "", low)
    if low in reg:
        exe = reg[low]
        return AppResolution(raw, exe, process_names=[Path(exe).name], kind="win32", availability_status="available_usable", found=True, reason="Resolved via Windows Registry App Paths.")
    for stem, exe in reg.items():
        if re.sub(r"[\s_\-]+", "", stem) == compact or (len(low) >= 4 and low in stem):
            return AppResolution(raw, exe, process_names=[Path(exe).name], kind="win32", availability_status="available_usable", found=True, reason="Resolved via Windows Registry App Paths.")
    # Handle branded names like "Mozilla Firefox" -> stem "firefox" or "Microsoft Excel" -> "excel".
    for stem, exe in reg.items():
        if len(stem) >= 4 and re.search(rf"\b{re.escape(stem)}\b", low):
            return AppResolution(raw, exe, process_names=[Path(exe).name], kind="win32", availability_status="available_usable", found=True, reason="Resolved via Windows Registry App Paths.")

    # Generic installed executable on PATH.
    found = shutil.which(raw) or shutil.which(f"{raw}.exe")
    if found:
        pname = Path(found).name
        if pname.lower() in _BLOCKED_SHELLS:
            return AppResolution(raw, kind="blocked", availability_status="blocked_shell", found=False, reason="Unrestricted shell launch is blocked.")
        return AppResolution(raw, found, process_names=[pname], kind="win32", availability_status="available_usable", found=True, reason="Resolved via PATH.")

    return AppResolution(raw, kind="unknown", availability_status="not_installed", found=False, reason=f"Application '{raw}' is not recognized or installed (checked Registry App Paths and PATH).")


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
    browser: Optional[str] = None,
    opener: Optional[Callable[[str], bool]] = None,
    launcher: Optional[Callable[[List[str]], Any]] = None,
) -> WindowsActionResult:
    """Open an http/https URL in an explicit browser or the OS default (never claims page loaded)."""
    if not approved:
        target_label = f"{url} in {browser}" if browser else url
        return WindowsActionResult(
            action_kind="open_browser", target=target_label, status="approval_required",
            error=f"Explicit user approval required to open '{target_label}'.",
        )
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return WindowsActionResult(
            action_kind="open_browser", target=url, status="invalid_parameters",
            error=f"Rejected invalid or unsafe URL: {url}",
        )
    # Honor explicit browser choice strictly — never silently substitute another browser!
    if browser:
        norm_b = normalize_app_name(browser)
        if norm_b and norm_b.lower() not in ("default", "web", "my"):
            b_res = resolve_windows_application(norm_b)
            if not b_res.found or b_res.kind == "blocked":
                alts = list_installed_browsers()
                alt_note = f" Available registered browsers: {', '.join(alts)}." if alts else ""
                return WindowsActionResult(
                    action_kind="open_browser", target=url, status="app_not_found",
                    error=f"Requested browser '{browser}' could not be resolved: {b_res.reason}{alt_note}",
                )
            cmd = [b_res.executable, url]
            try:
                if launcher is not None:
                    launcher(cmd)
                else:
                    subprocess.Popen(cmd, shell=False, close_fds=True)
            except Exception as exc:
                return WindowsActionResult(
                    action_kind="open_browser", target=url, status="failed",
                    executable=b_res.executable,
                    error=f"Failed to launch '{b_res.app_name}' for {url}: {exc}",
                )
            return WindowsActionResult(
                action_kind="open_browser", target=url, status="launched_unverified",
                process_started=True, window_detected=False, verified=False,
                executable=b_res.executable,
                output=f"Launched '{b_res.app_name}' ({b_res.executable}) with URL {url}. Webpage load is NOT independently verified.",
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
    """Parse single or multi-step 'open X [in Y] [and then open Z]' requests generically."""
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
        # Explicit URLs and 'in <browser>' site phrases are always browser navigation.
        explicit_url = _URL_RE.search(target_phrase)
        m_in = re.search(r"\bin\s+(?:my\s+|the\s+)?([A-Za-z0-9_\- ]+)$", target_phrase, re.IGNORECASE)
        app_clean = normalize_app_name(target_phrase)

        if not explicit_url and not m_in and app_clean:
            app_res = resolve_windows_application(app_clean)
            if app_res.found or app_res.kind == "blocked":
                steps.append({"action_kind": "launch_app", "target": app_clean})
                continue

        # Check website URL or alias next, preserving any explicit 'in <browser>' target.
        url = resolve_website_alias(target_phrase)
        if url:
            step_dict: Dict[str, str] = {"action_kind": "open_browser", "target": url}
            if m_in:
                b_raw = normalize_app_name(m_in.group(1))
                if b_raw and b_raw.lower() not in ("default", "web", "browser"):
                    step_dict["browser"] = b_raw
            steps.append(step_dict)
            continue
        # Generic default browser request.
        if re.fullmatch(r"(?:my\s+|the\s+)?(?:default\s+)?(?:web\s+)?browser", target_phrase, re.IGNORECASE):
            steps.append({"action_kind": "open_browser", "target": "https://www.google.com"})
            continue
        if app_clean:
            steps.append({"action_kind": "launch_app", "target": app_clean})
    return steps
