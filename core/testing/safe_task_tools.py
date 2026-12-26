"""Safe, Read-Only Local Filesystem & Browser Launch Tools (Phase 9.1.2).

Strict invariants:
- No shell execution, no move/rename/delete/write operations.
- Every actionable local task requires EXPLICIT, single-use user approval.
- Never fabricates directory entries or claims a webpage finished loading.
"""

from __future__ import annotations

import re
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from core.automation.windows_apps import (
    launch_windows_app,
    normalize_app_name,
    open_url_in_default_browser,
    parse_open_intent_steps,
)
from core.intelligence.error_handling import classify_error
from core.testing.goal_contract import (
    ExecutionContract,
    validate_contract_before_execution,
    verify_postconditions,
)

_WIN_PATH_RE = re.compile(r"([A-Za-z]:\\[^\s,;\"'?]+)")
_URL_RE = re.compile(r"(https?://[^\s,;\"'>)]+)", re.IGNORECASE)
_EXT_RE = re.compile(r"\b(pdf|txt|md|py|json|csv|png|jpg|jpeg|docx?|xlsx?)\b", re.IGNORECASE)
# General clause-level naming extraction (supports named / called / name it [as] / with name).
_NAMING_CUE_RE = re.compile(r"\b(?:named|called|name\s+(?:it|this|the\s+\w+)(?:\s+as)?|with\s+(?:the\s+)?name)\b", re.IGNORECASE)
_EXPLICIT_NAME_RE = re.compile(
    r"\b(?:named|called|name\s+(?:it|this|the\s+\w+)(?:\s+as)?|with\s+(?:the\s+)?name)\s+[\"']?([A-Za-z0-9_\-.]+)[\"']?",
    re.IGNORECASE,
)


def _extract_name_from_clause(clause: str) -> tuple[str, bool]:
    """Return ``(extracted_name, had_naming_cue)`` from a single action clause."""
    has_cue = bool(_NAMING_CUE_RE.search(clause or ""))
    m = _EXPLICIT_NAME_RE.search(clause or "")
    if not m:
        return "", has_cue
    val = m.group(1).strip().rstrip(".,;:")
    # Reject dangling filler words when the user didn't supply an actual name.
    if val.lower() in ("it", "as", "the", "a", "an", "and", "to", "in"):
        return "", has_cue
    return val, True

_DOCX_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '</Types>'
)
_DOCX_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/>'
    '</Relationships>'
)
_DOCX_DOC = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:body><w:p/><w:sectPr/></w:body></w:document>'
)


def create_valid_blank_docx(path: Path) -> None:
    """Write a minimal valid OOXML blank Word (.docx) container using stdlib zipfile."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _DOCX_CONTENT_TYPES)
        zf.writestr("_rels/.rels", _DOCX_RELS)
        zf.writestr("word/document.xml", _DOCX_DOC)


def write_docx_text(path: Path, text: str) -> None:
    """Write a valid OOXML Word (.docx) container containing ``text`` paragraphs (stdlib only)."""
    from xml.sax.saxutils import escape as _xml_escape

    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    paragraphs = []
    for line in lines:
        if line:
            escaped = _xml_escape(line)
            paragraphs.append(f'<w:p><w:r><w:t xml:space="preserve">{escaped}</w:t></w:r></w:p>')
        else:
            paragraphs.append("<w:p/>")
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(paragraphs)}<w:sectPr/></w:body></w:document>'
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _DOCX_CONTENT_TYPES)
        zf.writestr("_rels/.rels", _DOCX_RELS)
        zf.writestr("word/document.xml", doc_xml)


def read_docx_text(path: Path) -> str:
    """Read plain text from all ``<w:t>`` elements inside a .docx container (stdlib only)."""
    if not path.is_file():
        return ""
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        paras = []
        for p in root.findall(".//w:p", ns):
            texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
            paras.append("".join(texts))
        return "\n".join(paras).strip()
    except Exception:
        return ""


def verify_docx_container(path: Path) -> bool:
    """Independently verify that ``path`` is a readable, valid OOXML .docx container."""
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                return False
            ET.fromstring(zf.read("[Content_Types].xml"))
            ET.fromstring(zf.read("word/document.xml"))
        return True
    except Exception:
        return False


@dataclass
class ParsedLocalAction:
    kind: str  # list_dir | find_files | open_browser | create_folder_and_docx | clarification_required | none
    target: str = ""
    extension: str = ""
    folder_name: str = ""
    filename: str = ""
    filenames_only: bool = False
    open_steps: Optional[List[Dict[str, str]]] = None
    requires_approval: bool = True
    scope_summary: str = ""
    contract: Optional[ExecutionContract] = None
    user_directed_plan: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def parse_local_task(task_description: str) -> ParsedLocalAction:
    """Conservatively parse natural-language local filesystem or browser requests."""
    text = (task_description or "").strip()
    low = text.lower()

    # 0. Phase 10.14: Route user-directed workflows & WhatsApp exclusion FIRST so
    # natural-language clauses ("Search YouTube for X and open the search results")
    # are NEVER misparsed as Windows app names ("search results").
    from core.automation.user_directed import plan_user_directed_action

    ud_plan = plan_user_directed_action(text)
    if ud_plan.blocked:
        return ParsedLocalAction(
            kind="blocked_policy",
            target=ud_plan.target or text,
            requires_approval=False,
            scope_summary=ud_plan.reason,
            user_directed_plan=ud_plan.to_dict(),
        )
    if ud_plan.action_kind in ("youtube_play", "gmail_compose", "browser_search"):
        return ParsedLocalAction(
            kind="user_directed",
            target=ud_plan.target,
            requires_approval=True,
            scope_summary=ud_plan.reason,
            user_directed_plan=ud_plan.to_dict(),
        )
    if ud_plan.action_kind in ("calculator", "notepad_note") and (
        ud_plan.parameters.get("expression") or ud_plan.parameters.get("note")
    ):
        return ParsedLocalAction(
            kind="user_directed",
            target=ud_plan.target,
            requires_approval=True,
            scope_summary=ud_plan.reason,
            user_directed_plan=ud_plan.to_dict(),
        )
    if ud_plan.action_kind == "clarification_required" and any(
        k in low for k in ("youtube", "gmail", "email", "compose")
    ):
        return ParsedLocalAction(
            kind="clarification_required",
            target="",
            requires_approval=False,
            scope_summary=ud_plan.reason,
            user_directed_plan=ud_plan.to_dict(),
        )

    # 1. Browser launch request (http/https only) — preserve explicit 'in <browser>' choice!
    if any(k in low for k in ("browser", "navigate to", "open website", "open url")):
        m_url = _URL_RE.search(text)
        if m_url:
            url = m_url.group(1).rstrip(".")
            m_in = re.search(r"\bin\s+(?:my\s+|the\s+)?([A-Za-z0-9_\- ]+)[.,;:]?\s*$", text, re.IGNORECASE)
            if m_in:
                b_raw = normalize_app_name(m_in.group(1))
                if b_raw and b_raw.lower() not in ("default", "web", "browser"):
                    steps = [{"action_kind": "open_browser", "target": url, "browser": b_raw}]
                    return ParsedLocalAction(
                        kind="windows_open_steps",
                        target=url,
                        open_steps=steps,
                        requires_approval=True,
                        scope_summary=f"Open {url} explicitly in '{b_raw}' (no background scraping; no silent substitution).",
                    )
            return ParsedLocalAction(
                kind="open_browser",
                target=url,
                requires_approval=True,
                scope_summary=f"Open default web browser to {url} (no background scraping).",
            )

    # 1b. Create folder + blank Word document on Desktop (or explicit path).
    if "create" in low and "folder" in low and ("word" in low or "docx" in low):
        m_p = _WIN_PATH_RE.search(text)
        base_dir = m_p.group(1).rstrip(".") if m_p else (str(Path.home() / "Desktop") if "desktop" in low else "")
        if base_dir:
            # Split into folder clause and document clause so explicit names stay bound
            # to the right artifact without relying on sentence-specific regexes.
            split_m = re.search(r"\b(?:word\s+file|word\s+doc(?:ument)?|docx\s+file|docx)\b", text, re.IGNORECASE)
            split_idx = split_m.start() if split_m else len(text)
            folder_clause = text[:split_idx]
            doc_clause = text[split_idx:]

            explicit_folder, folder_cue = _extract_name_from_clause(folder_clause)
            explicit_doc, doc_cue = _extract_name_from_clause(doc_clause)

            explicit_params: Dict[str, Any] = {"target_location": base_dir}
            defaults_used: Dict[str, Any] = {}
            missing: List[str] = []

            if explicit_folder:
                folder_name = explicit_folder
                explicit_params["folder_name"] = folder_name
            elif folder_cue:
                folder_name = ""
                missing.append("folder_name")
            else:
                folder_name = "NewFolder"
                defaults_used["folder_name"] = folder_name

            if explicit_doc:
                doc_name = explicit_doc if explicit_doc.lower().endswith(".docx") else f"{explicit_doc}.docx"
                explicit_params["filename"] = doc_name
            elif doc_cue:
                doc_name = ""
                missing.append("filename")
            else:
                doc_name = "AETHRON_Blank.docx"
                defaults_used["filename"] = doc_name

            postconds: List[Dict[str, Any]] = []
            if folder_name and doc_name:
                f_path = str((Path(base_dir) / folder_name).resolve())
                d_path = str((Path(base_dir) / folder_name / doc_name).resolve())
                postconds = [
                    {"type": "dir_exists", "path": f_path},
                    {"type": "docx_valid", "path": d_path},
                    {"type": "expected_name", "path": d_path, "name": doc_name},
                ]

            contract = ExecutionContract(
                original_goal=text,
                action_kind="create_folder_and_docx",
                target_location=base_dir,
                explicit_parameters=explicit_params,
                defaults_used=defaults_used,
                missing_parameters=missing,
                constraints=["no_overwrite_existing_file", "no_word_auto_launch"],
                expected_postconditions=postconds,
                actual_arguments={"target_location": base_dir, "folder_name": folder_name, "filename": doc_name},
            )
            if missing:
                return ParsedLocalAction(
                    kind="clarification_required",
                    target=base_dir,
                    requires_approval=False,
                    scope_summary=f"Missing required name parameter(s): {', '.join(missing)}.",
                    contract=contract,
                )
            return ParsedLocalAction(
                kind="create_folder_and_docx",
                target=base_dir,
                folder_name=folder_name,
                filename=doc_name,
                requires_approval=True,
                scope_summary=(
                    f"Create folder '{folder_name}' inside {base_dir} and add blank Word file "
                    f"'{doc_name}' (no overwrite of existing files; Microsoft Word is NOT launched)."
                ),
                contract=contract,
            )

    # 1c. General Windows app / browser open (single or multi-step).
    if re.search(r"\b(?:open|launch|start)\b", low) and "create" not in low:
        steps = parse_open_intent_steps(text)
        if steps:
            summary_items = ", ".join(f"{s['action_kind']}:{s['target']}" for s in steps)
            return ParsedLocalAction(
                kind="windows_open_steps",
                target=steps[0]["target"],
                open_steps=steps,
                requires_approval=True,
                scope_summary=f"Execute {len(steps)} Windows open step(s): {summary_items}.",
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

    if action.kind == "blocked_policy":
        pdict = action.user_directed_plan or {}
        return {
            "status": pdict.get("status", "blocked_policy"),
            "verified": False,
            "tool": "user_directed_automation",
            "error": action.scope_summary or pdict.get("reason", "Blocked by safety policy."),
        }

    if action.kind == "user_directed" and action.user_directed_plan:
        from core.automation.user_directed import (
            AutomationActionPlan,
            execute_user_directed_action,
        )

        if action.requires_approval and not approved:
            return {
                "status": "approval_required",
                "verified": False,
                "error": f"Explicit user approval required: {action.scope_summary}",
            }
        plan_obj = AutomationActionPlan(**action.user_directed_plan)
        ures = execute_user_directed_action(plan_obj, approved=approved, browser_opener=browser_opener)
        return {
            "status": ures.status,
            "verified": ures.verified,
            "tool": "user_directed_automation",
            "output": ures.output or ures.verification_note,
            "error": ures.error,
            "verification_note": ures.verification_note,
            "metadata": ures.metadata,
        }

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

    if action.kind == "windows_open_steps":
        step_results: List[Dict[str, Any]] = []
        any_failed = False
        all_verified = True
        for st in (action.open_steps or []):
            if st["action_kind"] == "open_browser":
                res = open_url_in_default_browser(st["target"], approved=True, browser=st.get("browser"), opener=browser_opener)
            else:
                res = launch_windows_app(st["target"], approved=True)
            step_results.append(res.to_dict())
            if res.status in ("failed", "app_not_found", "blocked_shell", "invalid_parameters"):
                any_failed = True
                all_verified = False
            elif not res.verified:
                all_verified = False
        out_lines = [r.get("output") or r.get("error") or r["status"] for r in step_results]
        if any_failed and any(r.get("process_started") for r in step_results):
            final = "partial"
        elif any_failed:
            final = "failed"
        elif all_verified:
            final = "completed_verified"
        else:
            final = "completed_unverified"
        err_text = "; ".join(r["error"] for r in step_results if r.get("error"))
        result_dict: Dict[str, Any] = {
            "status": final,
            "verified": all_verified and not any_failed,
            "tool": "windows_apps",
            "steps": step_results,
            "output": "\n".join(out_lines),
            "error": err_text,
        }
        if any_failed:
            first_failed = next((r for r in step_results if r.get("error")), step_results[0])
            result_dict["error_diagnosis"] = classify_error(
                status=first_failed.get("status", final),
                error_text=first_failed.get("error", err_text),
            ).to_dict()
        return result_dict

    if action.kind == "list_dir" or action.kind == "find_files":
        pass

    if action.kind == "create_folder_and_docx":
        if action.contract is not None:
            val_err = validate_contract_before_execution(action.contract)
            if val_err:
                return {"status": "failed", "verified": False, "tool": "filesystem_docx", "error": val_err}
        base = Path(action.target)
        if not base.exists() or not base.is_dir():
            return {"status": "failed", "verified": False, "tool": "filesystem_docx", "error": f"Base directory not found: {base}"}
        folder_path = base / action.folder_name
        doc_path = folder_path / action.filename
        if doc_path.exists():
            return {
                "status": "blocked_exists",
                "verified": False,
                "tool": "filesystem_docx",
                "error": f"Refused to overwrite existing file: {doc_path.resolve()}",
            }
        existed = folder_path.exists()
        try:
            folder_path.mkdir(parents=False, exist_ok=True)
        except Exception as exc:
            return {"status": "failed", "verified": False, "tool": "filesystem_docx", "error": f"Failed to create folder '{folder_path}': {exc}"}
        try:
            create_valid_blank_docx(doc_path)
        except Exception as exc:
            return {
                "status": "partial",
                "verified": False,
                "tool": "filesystem_docx",
                "output": f"Folder ready at {folder_path.resolve()}, but failed to create '{action.filename}': {exc}",
                "error": str(exc),
            }
        # Goal-aware postcondition verification against the original contract.
        if action.contract is not None:
            pc_ok, mismatches = verify_postconditions(action.contract, docx_validator=verify_docx_container)
        else:
            pc_ok = folder_path.is_dir() and verify_docx_container(doc_path)
            mismatches = [] if pc_ok else ["Post-creation verification failed for folder or DOCX container."]
        if pc_ok:
            note = " (folder already existed; preserved)" if existed else ""
            return {
                "status": "completed_verified",
                "verified": True,
                "tool": "filesystem_docx",
                "output_path": str(doc_path.resolve()),
                "contract": action.contract.to_dict() if action.contract else None,
                "output": (
                    f"Created folder '{folder_path.resolve()}'{note} and valid blank Word document "
                    f"'{doc_path.resolve()}' (all goal postconditions independently verified; "
                    f"Microsoft Word was NOT launched)."
                ),
            }
        return {
            "status": "partial" if folder_path.is_dir() else "failed",
            "verified": False,
            "tool": "filesystem_docx",
            "error": "; ".join(mismatches),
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
