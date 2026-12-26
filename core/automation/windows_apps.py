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
import threading
import time
import webbrowser
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

_URL_RE = re.compile(r"(https?://[^\s,;\"'>)]+)", re.IGNORECASE)
_BARE_DOMAIN_RE = re.compile(
    r"\b([a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.(?:com|org|net|edu|gov|io|ai|co|in|dev)(?:/[^\s,;\"'>)]*)?)\b",
    re.IGNORECASE,
)
_OPEN_SPLIT_RE = re.compile(r"\b(?:and\s+then|then|and)\b", re.IGNORECASE)
_OPEN_VERB_RE = re.compile(r"\b(?:open|launch|start)\s+(?:my\s+|the\s+)?(.+)", re.IGNORECASE)
_LEADING_VERB_RE = re.compile(r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+)?(open|launch|start)\b", re.IGNORECASE)

# Blocked unrestricted shell binaries.
_BLOCKED_SHELLS = frozenset({"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "wt", "wt.exe"})

# Strictly excluded applications/domains (Phase 10.13: WhatsApp hard exclusion).
_EXCLUDED_APP_RE = re.compile(
    r"(?:\bwhats\s*app\b|whatsapp\.com|whatsapp\.net|\bwa\.me\b|\bwhatsapp\.exe\b|whatsapp://)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AppIdentity:
    """Product-identity metadata mapping natural-language names to Windows binaries."""

    canonical_name: str
    exe_stems: Tuple[str, ...]
    aliases: Tuple[str, ...]
    categories: Tuple[str, ...] = ()
    vendor_tokens: Tuple[str, ...] = ()
    process_names: Tuple[str, ...] = ()
    known_paths: Tuple[str, ...] = ()
    is_browser: bool = False


# Generalized product-identity catalog (identity metadata, NOT phrase-specific hacks).
_APP_IDENTITIES: Tuple[AppIdentity, ...] = (
    AppIdentity(
        canonical_name="Microsoft PowerPoint",
        exe_stems=("powerpnt",),
        aliases=("powerpoint", "mspowerpoint", "ppt", "pptx", "officepowerpoint"),
        categories=("presentation", "presentations", "slides", "slideshow", "deck"),
        vendor_tokens=("microsoft", "ms", "office"),
        process_names=("POWERPNT.EXE",),
        known_paths=(
            r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\POWERPNT.EXE",
        ),
    ),
    AppIdentity(
        canonical_name="Microsoft Word",
        exe_stems=("winword",),
        aliases=("word", "msword", "doc", "docx", "officeword"),
        categories=("wordprocessor", "documenteditor"),
        vendor_tokens=("microsoft", "ms", "office"),
        process_names=("WINWORD.EXE",),
        known_paths=(
            r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE",
        ),
    ),
    AppIdentity(
        canonical_name="Microsoft Excel",
        exe_stems=("excel",),
        aliases=("excel", "msexcel", "xls", "xlsx", "officeexcel"),
        categories=("spreadsheet", "spreadsheets", "sheet", "workbook"),
        vendor_tokens=("microsoft", "ms", "office"),
        process_names=("EXCEL.EXE",),
        known_paths=(
            r"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\EXCEL.EXE",
        ),
    ),
    AppIdentity(
        canonical_name="Microsoft OneNote",
        exe_stems=("onenote",),
        aliases=("onenote", "msonenote"),
        categories=("notes", "notebook", "notetaking"),
        vendor_tokens=("microsoft", "ms", "office"),
        process_names=("ONENOTE.EXE",),
    ),
    AppIdentity(
        canonical_name="Firefox",
        exe_stems=("firefox",),
        aliases=("firefox", "mozillafirefox", "ff"),
        categories=("browser", "webbrowser"),
        vendor_tokens=("mozilla",),
        process_names=("firefox.exe",),
        is_browser=True,
    ),
    AppIdentity(
        canonical_name="Google Chrome",
        exe_stems=("chrome",),
        aliases=("chrome", "googlechrome"),
        categories=("browser", "webbrowser"),
        vendor_tokens=("google",),
        process_names=("chrome.exe",),
        known_paths=(
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ),
        is_browser=True,
    ),
    AppIdentity(
        canonical_name="Microsoft Edge",
        exe_stems=("msedge",),
        aliases=("edge", "msedge", "microsoftedge"),
        categories=("browser", "webbrowser"),
        vendor_tokens=("microsoft", "ms"),
        process_names=("msedge.exe",),
        known_paths=(
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ),
        is_browser=True,
    ),
    AppIdentity(
        canonical_name="Brave",
        exe_stems=("brave",),
        aliases=("brave", "bravebrowser"),
        categories=("browser", "webbrowser"),
        vendor_tokens=("bravesoftware",),
        process_names=("brave.exe",),
        is_browser=True,
    ),
    AppIdentity(
        canonical_name="Opera",
        exe_stems=("opera",),
        aliases=("opera", "operabrowser"),
        categories=("browser", "webbrowser"),
        process_names=("opera.exe",),
        is_browser=True,
    ),
    AppIdentity(
        canonical_name="Vivaldi",
        exe_stems=("vivaldi",),
        aliases=("vivaldi",),
        categories=("browser", "webbrowser"),
        process_names=("vivaldi.exe",),
        is_browser=True,
    ),
    AppIdentity(
        canonical_name="Calculator",
        exe_stems=("calc",),
        aliases=("calculator", "calc"),
        vendor_tokens=("microsoft", "windows"),
        process_names=("CalculatorApp.exe", "Calculator.exe", "calc.exe"),
    ),
    AppIdentity(
        canonical_name="Notepad",
        exe_stems=("notepad",),
        aliases=("notepad",),
        categories=("texteditor",),
        vendor_tokens=("microsoft", "windows"),
        process_names=("notepad.exe", "Notepad.exe"),
    ),
    AppIdentity(
        canonical_name="Paint",
        exe_stems=("mspaint", "paintdotnet"),
        aliases=("paint", "mspaint", "paintdotnet", "paintnet"),
        categories=("imageeditor", "drawing"),
        vendor_tokens=("microsoft", "windows"),
        process_names=("mspaint.exe", "paintdotnet.exe"),
    ),
    AppIdentity(
        canonical_name="File Explorer",
        exe_stems=("explorer",),
        aliases=("explorer", "fileexplorer", "windowsfileexplorer"),
        categories=("filemanager",),
        vendor_tokens=("microsoft", "windows"),
        process_names=("explorer.exe",),
    ),
    AppIdentity(
        canonical_name="Adobe Acrobat",
        exe_stems=("acrobat", "acrord32"),
        aliases=("acrobat", "adobeacrobat", "acrobatreader", "adobereader"),
        categories=("pdf", "pdfviewer", "pdfreader"),
        vendor_tokens=("adobe",),
        process_names=("Acrobat.exe", "AcroRd32.exe"),
    ),
    AppIdentity(
        canonical_name="VLC Media Player",
        exe_stems=("vlc",),
        aliases=("vlc", "vlcmediaplayer", "videolan"),
        categories=("mediaplayer", "videoplayer"),
        vendor_tokens=("videolan",),
        process_names=("vlc.exe",),
    ),
)


def _compact_key(text: str) -> str:
    """Normalize text for identity comparison by removing spaces/punctuation/separators."""
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _resolve_identity_binary(
    ident: AppIdentity,
    reg: Dict[str, str],
) -> Optional[Tuple[str, str, List[str]]]:
    """Return ``(executable_path, source_reason, process_names)`` if ``ident`` is installed."""
    for stem in ident.exe_stems:
        if stem in reg:
            exe = reg[stem]
            pnames = list(ident.process_names) or [Path(exe).name]
            return exe, "Resolved via Windows Registry App Paths.", pnames
    for kp in ident.known_paths:
        if os.path.isfile(kp):
            pnames = list(ident.process_names) or [Path(kp).name]
            return kp, "Resolved via known installation path.", pnames
    for stem in ident.exe_stems:
        found = shutil.which(f"{stem}.exe") or shutil.which(stem)
        if found:
            pnames = list(ident.process_names) or [Path(found).name]
            return found, "Resolved via PATH.", pnames
    return None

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
    "gmail": "https://mail.google.com",
}


@dataclass
class AppResolution:
    app_name: str
    executable: str = ""
    args: List[str] = field(default_factory=list)
    process_names: List[str] = field(default_factory=list)
    kind: str = "unknown"  # win32 | launcher | url | blocked | unknown
    availability_status: str = "unknown"  # available_usable | not_installed | ambiguous | blocked_shell | discovery_failed | unknown
    found: bool = False
    reason: str = ""
    canonical_name: str = ""
    matched_by: str = ""
    candidates: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


_REGISTRY_CACHE_LOCK_PATH_TTL = 60.0
_REGISTRY_CACHE_LOCK = threading.Lock()
_REGISTRY_CACHE: Optional[Dict[str, str]] = None
_REGISTRY_CACHE_TS: float = 0.0


def clear_registry_app_cache() -> None:
    """Clear the cached Windows Registry App Paths discovery map."""
    global _REGISTRY_CACHE, _REGISTRY_CACHE_TS
    with _REGISTRY_CACHE_LOCK:
        _REGISTRY_CACHE = None
        _REGISTRY_CACHE_TS = 0.0


def discover_registry_app_paths(*, use_cache: bool = True, ttl_seconds: float = _REGISTRY_CACHE_LOCK_PATH_TTL) -> Dict[str, str]:
    """Dynamically discover installed Windows executables via Registry App Paths.

    Uses read-only stdlib ``winreg`` (zero extra dependencies, safe on non-Windows).
    Returns mapping of lowercase executable stem (e.g. ``'firefox'``) to full path.
    Results are cached briefly (default 60s) to avoid repeated Registry scans per command.
    """
    global _REGISTRY_CACHE, _REGISTRY_CACHE_TS
    now = time.monotonic()
    with _REGISTRY_CACHE_LOCK:
        if use_cache and _REGISTRY_CACHE is not None and (now - _REGISTRY_CACHE_TS) < ttl_seconds:
            return dict(_REGISTRY_CACHE)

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
    if use_cache:
        with _REGISTRY_CACHE_LOCK:
            _REGISTRY_CACHE = dict(discovered)
            _REGISTRY_CACHE_TS = now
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
    """Resolve an explicit http(s) URL, well-known website alias, or bare domain."""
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
    dm = _BARE_DOMAIN_RE.search(low)
    if dm:
        dom = dm.group(1).rstrip(".,;:")
        candidate = f"https://{dom}"
        parsed = urlparse(candidate)
        if parsed.scheme == "https" and parsed.netloc:
            return candidate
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
    if _EXCLUDED_APP_RE.search(name or "") or _EXCLUDED_APP_RE.search(raw):
        return AppResolution(app_name=raw, kind="blocked", availability_status="blocked_whatsapp_policy", found=False, reason="WhatsApp is strictly excluded from AETHRON automation.")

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
    compact = _compact_key(raw)

    # 1. Exact/compact product-identity match (handles "power point" -> POWERPNT.EXE,
    #    "Microsoft PowerPoint", "PPT", "Mozilla Firefox", "Adobe Acrobat", etc.).
    alias_hits: List[Tuple[AppIdentity, Tuple[str, str, List[str]]]] = []
    alias_known_missing: Optional[AppIdentity] = None
    for ident in _APP_IDENTITIES:
        alias_keys = {_compact_key(ident.canonical_name)} | {_compact_key(a) for a in ident.aliases}
        # Also allow vendor-stripped match like "microsoft power point" -> "powerpoint".
        stripped = compact
        for vt in ident.vendor_tokens:
            if stripped.startswith(vt) and len(stripped) > len(vt):
                stripped = stripped[len(vt):]
        if compact in alias_keys or stripped in alias_keys:
            resolved = _resolve_identity_binary(ident, reg)
            if resolved is not None:
                alias_hits.append((ident, resolved))
            elif alias_known_missing is None:
                alias_known_missing = ident

    if len(alias_hits) == 1:
        ident, (exe, reason, proc_names) = alias_hits[0]
        return AppResolution(
            ident.canonical_name, exe, process_names=proc_names, kind="win32",
            availability_status="available_usable", found=True, reason=reason,
            canonical_name=ident.canonical_name, matched_by="product_identity",
        )
    if len(alias_hits) > 1:
        return AppResolution(
            raw, kind="unknown", availability_status="ambiguous", found=False,
            reason=f"Ambiguous application '{raw}'. Matching installed apps: {', '.join(i.canonical_name for i, _ in alias_hits)}.",
            candidates=[i.canonical_name for i, _ in alias_hits],
        )

    # 2. Category/role match (e.g. "presentation application", "spreadsheet", "pdf viewer").
    category_hits: List[Tuple[AppIdentity, Tuple[str, str, List[str]]]] = []
    for ident in _APP_IDENTITIES:
        cat_keys = {_compact_key(c) for c in ident.categories}
        if compact in cat_keys:
            resolved = _resolve_identity_binary(ident, reg)
            if resolved is not None:
                category_hits.append((ident, resolved))
    if len(category_hits) == 1:
        ident, (exe, reason, proc_names) = category_hits[0]
        return AppResolution(
            ident.canonical_name, exe, process_names=proc_names, kind="win32",
            availability_status="available_usable", found=True,
            reason=f"{reason} (matched category '{raw}')",
            canonical_name=ident.canonical_name, matched_by="category_identity",
        )
    if len(category_hits) > 1:
        names = [i.canonical_name for i, _ in category_hits]
        return AppResolution(
            raw, kind="unknown", availability_status="ambiguous", found=False,
            reason=f"Multiple installed applications match '{raw}': {', '.join(names)}. Please specify which one.",
            candidates=names,
        )

    if alias_known_missing is not None:
        return AppResolution(
            alias_known_missing.canonical_name, kind="unknown", availability_status="not_installed",
            found=False,
            reason=f"Application '{alias_known_missing.canonical_name}' is not installed or registered (checked Registry App Paths and PATH).",
            canonical_name=alias_known_missing.canonical_name,
        )

    # 3. Legacy known aliases (for backward compatibility with tests mocking PATH).
    if low in _APP_ALIASES:
        candidates, proc_names = _APP_ALIASES[low]
        for cand in candidates:
            if os.path.isabs(cand) and os.path.isfile(cand):
                return AppResolution(raw, cand, process_names=proc_names, kind="win32", availability_status="available_usable", found=True, reason="Resolved via known installation path.", matched_by="legacy_alias")
            found = shutil.which(cand)
            if found:
                return AppResolution(raw, found, process_names=proc_names, kind="win32", availability_status="available_usable", found=True, reason="Resolved via PATH.", matched_by="legacy_alias")
            stem = Path(cand).stem.lower()
            if stem in reg:
                return AppResolution(raw, reg[stem], process_names=proc_names, kind="win32", availability_status="available_usable", found=True, reason="Resolved via Windows Registry App Paths.", matched_by="legacy_alias")
        return AppResolution(raw, kind="unknown", availability_status="not_installed", found=False, reason=f"Application '{raw}' not found on system.")

    # 4. Dynamic Windows Registry App Paths discovery (exact, compact, or word-boundary stem).
    if low in reg:
        exe = reg[low]
        return AppResolution(raw, exe, process_names=[Path(exe).name], kind="win32", availability_status="available_usable", found=True, reason="Resolved via Windows Registry App Paths.", matched_by="registry_exact")
    for stem, exe in reg.items():
        if _compact_key(stem) == compact:
            return AppResolution(raw, exe, process_names=[Path(exe).name], kind="win32", availability_status="available_usable", found=True, reason="Resolved via Windows Registry App Paths.", matched_by="registry_compact")
    for stem, exe in reg.items():
        if len(stem) >= 4 and re.search(rf"\b{re.escape(stem)}\b", low):
            return AppResolution(raw, exe, process_names=[Path(exe).name], kind="win32", availability_status="available_usable", found=True, reason="Resolved via Windows Registry App Paths.", matched_by="registry_stem_boundary")

    # 5. Generic installed executable on PATH.
    found = shutil.which(raw) or shutil.which(f"{raw}.exe")
    if found:
        pname = Path(found).name
        if pname.lower() in _BLOCKED_SHELLS:
            return AppResolution(raw, kind="blocked", availability_status="blocked_shell", found=False, reason="Unrestricted shell launch is blocked.")
        return AppResolution(raw, found, process_names=[pname], kind="win32", availability_status="available_usable", found=True, reason="Resolved via PATH.", matched_by="path")

    # 6. Common per-user Windows install paths (e.g. VS Code under %LOCALAPPDATA%\Programs).
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        user_candidates = (
            (("vscode", "vs code", "visual studio code", "code"), "Microsoft VS Code", "Code.exe"),
        )
        for keys, folder, exe_name in user_candidates:
            if compact in {_compact_key(k) for k in keys}:
                exe_path = Path(local_app) / "Programs" / folder / exe_name
                if exe_path.is_file():
                    return AppResolution(
                        raw, str(exe_path), process_names=[exe_name],
                        kind="win32", availability_status="available_usable",
                        found=True, reason="Resolved via per-user Programs directory.",
                        canonical_name=folder, matched_by="localappdata_programs",
                    )

    return AppResolution(raw, kind="unknown", availability_status="not_installed", found=False, reason=f"Application '{raw}' is not recognized or installed (checked Registry App Paths, PATH, and LocalAppData).")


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
        win_ok = False
        win_title = ""
        if launcher is None:
            win_ok, win_title = _try_focus_window_for_process(res.process_names, res.app_name)
        if win_ok:
            return WindowsActionResult(
                action_kind="launch_app", target=res.app_name, status="completed_verified",
                process_started=True, window_detected=True, verified=True,
                executable=res.executable,
                output=f"Opened '{res.app_name}' ({res.executable}) — visible window confirmed: {win_title}.",
            )
        return WindowsActionResult(
            action_kind="launch_app", target=res.app_name, status="process_started",
            process_started=True, window_detected=False, verified=True,
            executable=res.executable,
            output=f"Launched '{res.app_name}' ({res.executable}). Running process confirmed: {', '.join(matched)}. (Window visibility not separately verified.)",
        )
    return WindowsActionResult(
        action_kind="launch_app", target=res.app_name, status="launched_unverified",
        process_started=False, window_detected=False, verified=False,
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
    if _EXCLUDED_APP_RE.search(url or "") or (browser and _EXCLUDED_APP_RE.search(browser)):
        return WindowsActionResult(
            action_kind="open_browser", target=url, status="blocked_whatsapp_policy",
            error="WhatsApp is strictly excluded from AETHRON automation.",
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
            proc = None
            try:
                if launcher is not None:
                    proc = launcher(cmd)
                else:
                    proc = subprocess.Popen(cmd, shell=False, close_fds=True)
            except Exception as exc:
                return WindowsActionResult(
                    action_kind="open_browser", target=url, status="failed",
                    executable=b_res.executable,
                    error=f"Failed to launch '{b_res.app_name}' for {url}: {exc}",
                )
            running, matched = (False, [])
            if launcher is None and hasattr(proc, "poll"):
                running, matched = is_process_running(b_res.process_names)
                if not running:
                    time.sleep(0.5)
                    running, matched = is_process_running(b_res.process_names)
            if running:
                win_ok, win_title = _try_focus_window_for_process(b_res.process_names)
                if win_ok:
                    return WindowsActionResult(
                        action_kind="open_browser", target=url, status="process_started",
                        process_started=True, window_detected=True, verified=False,
                        executable=b_res.executable,
                        output=f"Opened '{b_res.app_name}' (visible window confirmed: {win_title}) with URL {url}. Webpage load is NOT independently verified.",
                    )
                return WindowsActionResult(
                    action_kind="open_browser", target=url, status="process_started",
                    process_started=True, window_detected=False, verified=False,
                    executable=b_res.executable,
                    output=f"Launched '{b_res.app_name}' ({b_res.executable}) — process confirmed ({', '.join(matched)}) — with URL {url}. Webpage load is NOT independently verified.",
                )
            return WindowsActionResult(
                action_kind="open_browser", target=url, status="launched_unverified",
                process_started=False, window_detected=False, verified=False,
                executable=b_res.executable,
                output=f"Launch requested for '{b_res.app_name}' ({b_res.executable}) with URL {url}, but running process and webpage load were NOT independently verified.",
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


_SAFE_DOC_EXTS = {
    ".docx", ".doc", ".rtf", ".pdf", ".txt", ".md",
    ".xlsx", ".xls", ".csv", ".pptx", ".ppt",
}
_DOC_CATEGORY_EXTS: List[Tuple[Tuple[str, ...], Tuple[str, ...]]] = [
    (("word", "docx", "doc"), (".docx", ".doc", ".rtf")),
    (("pdf",), (".pdf",)),
    (("excel", "spreadsheet", "xlsx", "xls", "csv"), (".xlsx", ".xls", ".csv")),
    (("powerpoint", "presentation", "pptx", "ppt"), (".pptx", ".ppt")),
    (("text", "txt", "note", "markdown", "md"), (".txt", ".md")),
]
_USER_FOLDER_NAMES = ("desktop", "documents", "downloads", "pictures", "music", "videos")


def _try_focus_window_for_process(
    process_names: Sequence[str],
    title_hint: str = "",
) -> Tuple[bool, str]:
    """Find a visible top-level Windows window for ``process_names``, restore if minimized,
    and attempt to bring it to the foreground. Returns ``(found_visible, title)``."""
    import sys
    if sys.platform != "win32" or not process_names:
        return False, ""
    pids = set()
    for name in process_names:
        try:
            proc = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=5, shell=False,
            )
            for line in (proc.stdout or "").splitlines():
                parts = [p.strip('"') for p in line.split('","')]
                if len(parts) >= 2 and parts[1].isdigit():
                    pids.add(int(parts[1]))
        except Exception:
            continue
    if not pids:
        return False, ""

    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found: List[Tuple[int, str]] = []
        hint = (title_hint or "").strip().lower()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value not in pids:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if title:
                found.append((int(hwnd), title))
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not found:
            return False, ""
        # Prefer the window matching the document title hint if present.
        chosen_hwnd, chosen_title = found[0]
        if hint:
            for h, t in found:
                if hint in t.lower():
                    chosen_hwnd, chosen_title = h, t
                    break
        SW_RESTORE = 9
        user32.ShowWindow(chosen_hwnd, SW_RESTORE)
        user32.SetForegroundWindow(chosen_hwnd)
        return True, chosen_title
    except Exception:
        return False, ""


def _resolve_user_folder(name: str, base_dirs: Optional[Dict[str, Path]] = None) -> Optional[Path]:
    key = name.strip().lower()
    if base_dirs and key in base_dirs:
        p = Path(base_dirs[key])
        return p if p.is_dir() else None
    home = Path.home()
    direct = home / key.title()
    onedrive = home / "OneDrive" / key.title()
    if direct.is_dir():
        try:
            if any(direct.iterdir()) or not onedrive.is_dir():
                return direct
        except OSError:
            return direct
    if onedrive.is_dir():
        return onedrive
    return direct if direct.is_dir() else None


def open_local_file_or_folder(
    target_phrase: str,
    *,
    base_dirs: Optional[Dict[str, Path]] = None,
    opener: Optional[Callable[[str], None]] = None,
) -> Optional[WindowsActionResult]:
    """Safely open an explicit Windows folder or matching document file.

    Returns ``None`` when ``target_phrase`` is NOT a file/folder request so
    normal application launches proceed to :func:`resolve_windows_application`.
    Never opens executable/script files and never picks arbitrarily when
    multiple documents match (returns ``status="clarification_required"``).
    """
    raw = (target_phrase or "").strip().strip("\"'.,!?")
    if not raw:
        return None
    if _EXCLUDED_APP_RE.search(raw):
        return WindowsActionResult(
            action_kind="open_file", target=raw, status="blocked_whatsapp_policy",
            error="WhatsApp is strictly excluded from AETHRON automation.",
        )

    low = raw.lower()
    # 1) Direct folder request: "desktop", "my desktop", "desktop folder", "downloads", etc.
    m_folder = re.fullmatch(
        r"(?:my\s+|the\s+)?(desktop|documents|downloads|pictures|music|videos)(?:\s+folder)?",
        low,
    )
    if m_folder:
        fname = m_folder.group(1)
        fpath = _resolve_user_folder(fname, base_dirs=base_dirs)
        if fpath is None:
            return WindowsActionResult(
                action_kind="open_folder", target=fname, status="not_found",
                error=f"Could not locate your {fname.title()} folder.",
            )
        try:
            if opener is not None:
                opener(str(fpath))
            else:
                os.startfile(str(fpath))  # type: ignore[attr-defined]
        except Exception as exc:
            return WindowsActionResult(
                action_kind="open_folder", target=str(fpath), status="failed",
                error=f"Failed to open {fname.title()} folder: {exc}",
            )
        return WindowsActionResult(
            action_kind="open_folder", target=str(fpath), status="launched_unverified",
            process_started=True, verified=False,
            output=f"Opened your {fname.title()} folder.",
        )

    # 2) File / document request targeting a known folder ("a word file on my desktop",
    #    "my document on the desktop", "report.docx on downloads", etc.).
    m_loc = re.search(
        r"\b(?:on|in|from)\s+(?:my\s+|the\s+)?(desktop|documents|downloads|pictures|music|videos)(?:\s+folder)?\b",
        low,
    )
    has_file_word = bool(re.search(r"\b(?:file|document|doc|docx|pdf|spreadsheet|excel|powerpoint|pptx|presentation|txt|text|note)\b", low))
    has_doc_ext = bool(re.search(r"\.(?:docx?|rtf|pdf|txt|md|xlsx?|csv|pptx?)\b", low))
    if not m_loc and not (has_file_word or has_doc_ext):
        return None
    # Guard against hijacking bare app launches like "microsoft word" or "excel".
    if not m_loc and low in ("word", "microsoft word", "excel", "microsoft excel", "powerpoint", "microsoft powerpoint", "notepad"):
        return None

    folder_key = m_loc.group(1) if m_loc else "desktop"
    folder_path = _resolve_user_folder(folder_key, base_dirs=base_dirs)
    if folder_path is None:
        return WindowsActionResult(
            action_kind="open_file", target=raw, status="not_found",
            error=f"Could not locate your {folder_key.title()} folder.",
        )

    # Strip the location clause and generic filler words to extract category/filename filter.
    desc = (low[:m_loc.start()] + " " + low[m_loc.end():]).strip() if m_loc else low
    allowed_exts = tuple(_SAFE_DOC_EXTS)
    for keywords, exts in _DOC_CATEGORY_EXTS:
        if any(re.search(rf"\b{kw}\b", desc) for kw in keywords):
            allowed_exts = exts
            break

    # Extract explicit filename (supporting spaces in filenames like "Yuvraj Cover Letter.docx").
    m_named_ext = re.search(
        r"\b(?:named|called|titled)\s+([a-z0-9 _\-.]+\.(?:docx?|rtf|pdf|txt|md|xlsx?|csv|pptx?))",
        desc,
    )
    m_ext = m_named_ext or re.search(r"([a-z0-9_\-.]+\.(?:docx?|rtf|pdf|txt|md|xlsx?|csv|pptx?))", desc)
    name_filter = ""
    if m_ext:
        name_filter = " ".join(m_ext.group(1).strip().lower().split())
    else:
        stop_words = {
            "a", "an", "the", "my", "this", "that", "file", "files", "document",
            "documents", "doc", "word", "pdf", "excel", "spreadsheet", "powerpoint",
            "presentation", "text", "txt", "note", "notes", "docx", "xlsx", "pptx",
            "folder", "on", "in", "from", "please", "open", "launch", "start",
            "named", "name", "called", "titled", "with", "as", "for", "of",
        }
        tokens = [t for t in re.findall(r"[a-z0-9_\-]+", desc) if t not in stop_words and len(t) >= 2]
        name_filter = " ".join(tokens)

    try:
        entries = [
            p for p in folder_path.iterdir()
            if p.is_file()
            and not p.name.startswith("~$")  # ignore Office temp lock files
            and p.suffix.lower() in allowed_exts
            and p.suffix.lower() in _SAFE_DOC_EXTS
        ]
    except OSError as exc:
        return WindowsActionResult(
            action_kind="open_file", target=raw, status="failed",
            error=f"Could not read your {folder_key.title()} folder: {exc}",
        )

    if name_filter:
        if "." in name_filter:
            exact = [p for p in entries if p.name.lower() == name_filter]
            matches = exact if exact else [p for p in entries if name_filter in p.name.lower()]
        else:
            ftoks = name_filter.split()
            matches = [p for p in entries if all(t in p.stem.lower() for t in ftoks)]
    else:
        matches = entries

    matches.sort(key=lambda p: p.name.lower())
    if not matches:
        kind_desc = f"matching '{name_filter}'" if name_filter else f"matching ({', '.join(allowed_exts[:4])})"
        return WindowsActionResult(
            action_kind="open_file", target=raw, status="not_found",
            error=f"No {kind_desc} file was found on your {folder_key.title()}.",
        )
    if len(matches) > 1:
        names = ", ".join(p.name for p in matches[:5])
        extra = f" (and {len(matches) - 5} more)" if len(matches) > 5 else ""
        return WindowsActionResult(
            action_kind="open_file", target=raw, status="clarification_required",
            output=f"I found {len(matches)} matching files on your {folder_key.title()}: {names}{extra}. Which one would you like me to open?",
        )

    chosen = matches[0]
    if opener is not None:
        try:
            opener(str(chosen))
        except Exception as exc:
            return WindowsActionResult(
                action_kind="open_file", target=str(chosen), status="failed",
                error=f"Failed to open '{chosen.name}': {exc}",
            )
        return WindowsActionResult(
            action_kind="open_file", target=str(chosen), status="launched_unverified",
            process_started=False, window_detected=False, verified=False,
            output=f"Requested Windows to open '{chosen.name}' from your {folder_key.title()}, but I cannot confirm the window opened.",
        )

    # Launch Word documents explicitly via resolved WINWORD.EXE so we can confirm
    # both the running process and visible foreground window honestly.
    if chosen.suffix.lower() in (".docx", ".doc", ".rtf"):
        w_res = resolve_windows_application("microsoft word")
        if w_res.found and w_res.executable:
            try:
                subprocess.Popen([w_res.executable, str(chosen)], shell=False, close_fds=True)
            except Exception as exc:
                return WindowsActionResult(
                    action_kind="open_file", target=str(chosen), status="failed",
                    executable=w_res.executable,
                    error=f"Failed to launch Microsoft Word for '{chosen.name}': {exc}",
                )
            running = False
            matched: List[str] = []
            win_ok = False
            win_title = ""
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                running, matched = is_process_running(w_res.process_names)
                if running:
                    win_ok, win_title = _try_focus_window_for_process(w_res.process_names, chosen.stem)
                    if win_ok:
                        break
                time.sleep(0.4)
            if win_ok:
                return WindowsActionResult(
                    action_kind="open_file", target=str(chosen), status="completed_verified",
                    process_started=True, window_detected=True, verified=True,
                    executable=w_res.executable,
                    output=f"Opened '{chosen.name}' in Microsoft Word (visible window confirmed: {win_title}).",
                )
            if running:
                return WindowsActionResult(
                    action_kind="open_file", target=str(chosen), status="process_started",
                    process_started=True, window_detected=False, verified=False,
                    executable=w_res.executable,
                    output=f"Launched Microsoft Word for '{chosen.name}' (process confirmed: {', '.join(matched)}), but I cannot confirm the window is visible.",
                )
            return WindowsActionResult(
                action_kind="open_file", target=str(chosen), status="launched_unverified",
                process_started=False, window_detected=False, verified=False,
                executable=w_res.executable,
                output=f"Launch requested for Microsoft Word with '{chosen.name}', but running process and window were NOT confirmed.",
            )

    try:
        os.startfile(str(chosen))  # type: ignore[attr-defined]
    except Exception as exc:
        return WindowsActionResult(
            action_kind="open_file", target=str(chosen), status="failed",
            error=f"Failed to open '{chosen.name}': {exc}",
        )
    return WindowsActionResult(
        action_kind="open_file", target=str(chosen), status="launched_unverified",
        process_started=False, window_detected=False, verified=False,
        output=f"Requested Windows to open '{chosen.name}' from your {folder_key.title()}, but I cannot confirm the window opened.",
    )


def parse_open_intent_steps(task_description: str) -> List[Dict[str, str]]:
    """Parse single or multi-step 'open X [in Y] [and [then] [open] Z]' requests generically."""
    text = (task_description or "").strip()
    if not text:
        return []
    steps: List[Dict[str, str]] = []
    inherited_verb = False
    for raw_clause in _OPEN_SPLIT_RE.split(text):
        clause = raw_clause.strip().strip(".,;:")
        if not clause:
            continue
        m = _OPEN_VERB_RE.search(clause)
        if m:
            target_phrase = m.group(1).strip().strip(".,;:")
            inherited_verb = True
        elif inherited_verb and _LEADING_VERB_RE.match(text):
            # Preserve implicit-verb targets like "Open PowerPoint and Excel".
            target_phrase = re.sub(r"^(?:my|the)\s+", "", clause, flags=re.IGNORECASE).strip()
        else:
            continue
        if not target_phrase:
            continue
        # Explicit URLs and 'in <browser>' site phrases are always browser navigation.
        explicit_url = _URL_RE.search(target_phrase)
        m_in = re.search(r"\bin\s+(?:my\s+|the\s+)?([A-Za-z0-9_\- ]+)$", target_phrase, re.IGNORECASE)
        app_clean = normalize_app_name(target_phrase)

        if not explicit_url and not m_in and app_clean:
            app_res = resolve_windows_application(app_clean)
            if app_res.found or app_res.kind == "blocked":
                steps.append({"action_kind": "launch_app", "target": app_clean})
                continue

        # Check website URL, alias, or bare domain next, preserving explicit 'in <browser>'.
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
