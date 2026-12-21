"""Safe, Read-Only Local Filesystem & Browser Launch Tools (Phase 9.1.2).

Strict invariants:
- No shell execution, no move/rename/delete/write operations.
- Every actionable local task requires EXPLICIT, single-use user approval.
- Never fabricates directory entries or claims a webpage finished loading.
"""

from __future__ import annotations

import re
import webbrowser
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

_WIN_PATH_RE = re.compile(r"([A-Za-z]:\\[^\s,;\"'?]+)")
_URL_RE = re.compile(r"(https?://[^\s,;\"'>)]+)", re.IGNORECASE)
_EXT_RE = re.compile(r"\b(pdf|txt|md|py|json|csv|png|jpg|jpeg|docx?|xlsx?)\b", re.IGNORECASE)


@dataclass
class ParsedLocalAction:
    kind: str  # list_dir | find_files | open_browser | none
    target: str = ""
    extension: str = ""
    filenames_only: bool = False
    requires_approval: bool = True
    scope_summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def parse_local_task(task_description: str) -> ParsedLocalAction:
    """Conservatively parse natural-language local filesystem or browser requests."""
    text = (task_description or "").strip()
    low = text.lower()

    # 1. Browser launch request (http/https only).
    if any(k in low for k in ("browser", "navigate to", "open website", "open url")):
        m_url = _URL_RE.search(text)
        if m_url:
            url = m_url.group(1).rstrip(".")
            return ParsedLocalAction(
                kind="open_browser",
                target=url,
                requires_approval=True,
                scope_summary=f"Open default web browser to {url} (no background scraping).",
            )

    # 2. Identify target directory (explicit Windows path or Downloads folder).
    target_dir = ""
    m_path = _WIN_PATH_RE.search(text)
    if m_path:
        target_dir = m_path.group(1).rstrip(".")
    elif "downloads" in low:
        target_dir = str(Path.home() / "Downloads")

    if not target_dir:
        return ParsedLocalAction(kind="none", requires_approval=False)

    # 3. Search by extension vs list files.
    if any(k in low for k in ("find", "search", "locate")) and _EXT_RE.search(text):
        ext = "." + _EXT_RE.search(text).group(1).lower()  # type: ignore[union-attr]
        return ParsedLocalAction(
            kind="find_files",
            target=target_dir,
            extension=ext,
            filenames_only=("filename only" in low or "filenames only" in low),
            requires_approval=True,
            scope_summary=f"Read-only search for *{ext} files inside {target_dir}. No move/delete.",
        )

    if any(k in low for k in ("list", "show", "files in", "contents of")):
        return ParsedLocalAction(
            kind="list_dir",
            target=target_dir,
            filenames_only=("filename only" in low or "filenames only" in low),
            requires_approval=True,
            scope_summary=f"Read-only listing of files inside {target_dir}. No modifications.",
        )

    return ParsedLocalAction(kind="none", requires_approval=False)


def execute_parsed_local_action(
    action: ParsedLocalAction,
    *,
    approved: bool = False,
    browser_opener: Optional[Callable[[str], bool]] = None,
) -> Dict[str, Any]:
    """Execute a parsed safe action ONLY when ``approved=True``."""
    if action.kind == "none":
        return {"status": "tool_unavailable", "verified": False, "error": "No matching safe local tool for this request."}

    if action.requires_approval and not approved:
        return {
            "status": "approval_required",
            "verified": False,
            "error": f"Explicit user approval required: {action.scope_summary}",
        }

    if action.kind == "open_browser":
        parsed = urlparse(action.target)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return {"status": "failed", "verified": False, "error": f"Rejected invalid or unsafe URL: {action.target}"}
        opener = browser_opener or webbrowser.open
        try:
            launched = bool(opener(action.target))
        except Exception as exc:
            return {"status": "failed", "verified": False, "error": f"Browser launch failed: {exc}"}
        if not launched:
            return {"status": "failed", "verified": False, "error": f"OS reported browser did not launch for {action.target}."}
        # Honest invariant: launching the browser does NOT prove the remote page loaded.
        return {
            "status": "completed_unverified",
            "verified": False,
            "tool": "browser_open",
            "output": f"Default web browser launch requested for {action.target}. Page load is NOT independently verified.",
        }

    folder = Path(action.target)
    if not folder.exists():
        return {"status": "failed", "verified": False, "tool": "filesystem", "error": f"Folder not found: {folder}"}
    if not folder.is_dir():
        return {"status": "failed", "verified": False, "tool": "filesystem", "error": f"Path is not a directory: {folder}"}

    try:
        if action.kind == "list_dir":
            entries = sorted(p for p in folder.iterdir())
            if action.filenames_only:
                lines = [p.name for p in entries]
            else:
                lines = [f"{p.name} — {p.resolve()}" for p in entries]
            return {
                "status": "completed_verified" if entries else "no_results",
                "verified": True,
                "tool": "filesystem",
                "count": len(entries),
                "entries": lines,
                "output": (
                    f"Listed {len(entries)} item(s) in {folder}:\n" + "\n".join(lines[:200])
                    if entries else f"Folder {folder} is accessible and empty (0 items)."
                ),
            }

        # find_files
        ext_low = action.extension.lower()
        matches = sorted(
            p for p in folder.iterdir()
            if p.is_file() and (not ext_low or p.suffix.lower() == ext_low)
        )
        lines = [p.name if action.filenames_only else f"{p.name} — {p.resolve()}" for p in matches]
        return {
            "status": "completed_verified" if matches else "no_results",
            "verified": True,
            "tool": "filesystem",
            "count": len(matches),
            "entries": lines,
            "output": (
                f"Found {len(matches)} matching file(s) (*{ext_low.lstrip('.')}) in {folder}:\n" + "\n".join(lines[:200])
                if matches else f"No matching *{ext_low.lstrip('.')} files found in {folder} (folder access verified)."
            ),
        }
    except PermissionError as exc:
        return {"status": "permission_denied", "verified": False, "tool": "filesystem", "error": f"Permission denied accessing {folder}: {exc}"}
    except Exception as exc:
        return {"status": "failed", "verified": False, "tool": "filesystem", "error": f"Filesystem error: {exc}"}
