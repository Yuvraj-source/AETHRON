"""Standard Skill wrappers for Phase 4.2 practical automation capabilities."""

from __future__ import annotations

from typing import Any, Dict, List

from core.automation.browser import fetch_and_inspect_page, run_browser_action
from core.automation.files import (
    _is_within_root,
    execute_organize_files,
    preview_organize_files,
    read_document,
    search_files,
)
from pathlib import Path
from core.automation.vision import (
    analyze_image,
    capture_webcam_snapshot,
    observe_active_window,
)
from core.intelligence.skills.base import Skill, SkillResult
from core.system_control_v2 import _screenshot as _v2_screenshot


class FileSearchSkill(Skill):
    name = "file_search"
    description = "Search for files and folders inside a specified directory."
    permission_category = "read_only"
    input_schema = {
        "type": "object",
        "properties": {
            "root_dir": {"type": "string"},
            "pattern": {"type": "string", "default": "*"},
            "extension": {"type": "string"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
            "include_dirs": {"type": "boolean", "default": False},
        },
        "required": ["root_dir"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict) and isinstance(params.get("root_dir"), str) and bool(params["root_dir"].strip())

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        res = search_files(
            root_dir=params["root_dir"],
            pattern=params.get("pattern", "*"),
            extension=params.get("extension"),
            max_results=params.get("max_results", 100),
            include_dirs=bool(params.get("include_dirs", False)),
        )
        if res["status"] != "ok":
            return SkillResult(success=False, output="", error=res.get("error", "Search failed."), data=res, verified=False)
        names = [m["name"] for m in res["matches"][:30]]
        summary = f"Found {res['count']} match(es) in {res['root']}."
        if names:
            summary += "\n" + "\n".join(f"- {n}" for n in names)
        if res["count"] > 30:
            summary += f"\n... and {res['count'] - 30} more."
        return SkillResult(
            success=True,
            output=summary,
            data=res,
            verified=True,
            verification_details="Filesystem listing verified via Path.rglob.",
        )


class DocumentReadSkill(Skill):
    name = "document_read"
    description = "Read supported text or text-based PDF documents and extract content."
    permission_category = "read_only"
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string"},
            "max_chars": {"type": "integer", "minimum": 100, "maximum": 100000, "default": 20000},
        },
        "required": ["file_path"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict) and isinstance(params.get("file_path"), str) and bool(params["file_path"].strip())

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        res = read_document(params["file_path"], max_chars=params.get("max_chars", 20000))
        if res["status"] != "ok":
            return SkillResult(success=False, output="", error=res.get("error", "Read failed."), data=res, verified=False)
        preview = res["content"][:500]
        output = f"Read {res['char_count']} char(s) via {res['method']}:\n{preview}"
        return SkillResult(
            success=True,
            output=output,
            data=res,
            verified=True,
            verification_details=f"Extracted text directly via {res['method']}.",
        )


class FileOrganizeSkill(Skill):
    name = "file_organize"
    description = "Preview or execute approved file moves strictly within a target directory."
    permission_category = "system_change"
    input_schema = {
        "type": "object",
        "properties": {
            "root_dir": {"type": "string"},
            "moves": {"type": "array"},
            "approved": {"type": "boolean", "default": False},
        },
        "required": ["root_dir", "moves"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return (
            isinstance(params, dict)
            and isinstance(params.get("root_dir"), str)
            and bool(params["root_dir"].strip())
            and isinstance(params.get("moves"), list)
        )

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        approved = bool(params.get("approved", False))
        if not approved:
            res = preview_organize_files(params["root_dir"], params["moves"])
            if res["status"] == "failed":
                return SkillResult(success=False, output="", error=res.get("error", "Preview failed."), data=res, verified=False)
            return SkillResult(
                success=True,
                output=f"Preview: {len(res['planned'])} move(s) valid, {len(res['rejected'])} rejected. Explicit approval required to execute.",
                data=res,
                verified=False,
                verification_details="Preview only; no files modified.",
            )
        res = execute_organize_files(params["root_dir"], params["moves"], approved=True)
        ok = res["status"] in ("ok", "partial")
        return SkillResult(
            success=ok,
            output=f"Moved {len(res.get('moved', []))} file(s); rejected={len(res.get('rejected', []))}, errors={len(res.get('errors', []))}.",
            error=None if ok else "No files moved.",
            data=res,
            verified=bool(res.get("verified", False)),
            verification_details="Verified destination file existence after move." if res.get("verified") else "Move incomplete or failed.",
        )


class ScreenObserveSkill(Skill):
    name = "screen_observe"
    description = "Observe active Windows foreground window and optionally capture/analyze a screenshot."
    permission_category = "read_only"
    input_schema = {
        "type": "object",
        "properties": {
            "capture_screenshot": {"type": "boolean", "default": False},
            "prompt": {"type": "string", "default": "Describe what is visible on this screen."},
        },
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict)

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        win = observe_active_window()
        data: Dict[str, Any] = {"window": win}
        parts: List[str] = []
        if win.get("available"):
            parts.append(f"Active window: {win.get('title') or '(untitled)'}")
            if win.get("dialog_detected"):
                parts.append("Warning: possible dialog/error window detected.")
        else:
            parts.append(f"Window observation unavailable: {win.get('error', 'unknown')}")

        verified = bool(win.get("available"))
        if params.get("capture_screenshot"):
            shot_out = _v2_screenshot()
            data["screenshot"] = shot_out
            parts.append(f"Screenshot: {shot_out}")
            # Honestly check vision availability without claiming llama3.2:3b supports vision.
            analysis = analyze_image(
                params.get("image_path", ""),
                prompt=params.get("prompt", "Describe what is visible on this screen."),
            )
            data["vision"] = analysis
            if analysis["status"] == "unavailable":
                parts.append(f"Vision analysis unavailable: {analysis['error']}")
            elif analysis["status"] == "ok":
                parts.append(f"Vision ({analysis.get('model')}): {analysis['description']}")

        return SkillResult(
            success=verified,
            output="\n".join(parts),
            data=data,
            verified=verified,
            verification_details="Active foreground window read via win32gui." if verified else "Observation unavailable.",
        )


class CameraCaptureSkill(Skill):
    name = "camera_capture"
    description = "Capture a single webcam snapshot ONLY with explicit user permission."
    permission_category = "system_change"
    input_schema = {
        "type": "object",
        "properties": {
            "output_path": {"type": "string"},
            "explicit_permission": {"type": "boolean", "default": False},
            "camera_index": {"type": "integer", "minimum": 0, "maximum": 5, "default": 0},
        },
        "required": ["output_path"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict) and isinstance(params.get("output_path"), str) and bool(params["output_path"].strip())

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        res = capture_webcam_snapshot(
            output_path=params["output_path"],
            explicit_permission=bool(params.get("explicit_permission", False)),
            camera_index=int(params.get("camera_index", 0)),
        )
        ok = res["status"] == "ok"
        return SkillResult(
            success=ok,
            output=f"Webcam snapshot saved to {res['path']}." if ok else "",
            error=None if ok else res.get("error", f"Camera status: {res['status']}"),
            data=res,
            verified=bool(res.get("verified", False)),
            verification_details="Single webcam frame written to disk." if ok else f"Status={res['status']}",
        )


class BrowserInspectSkill(Skill):
    name = "browser_inspect"
    description = "Fetch a webpage read-only and extract title, text, links, buttons, and inputs."
    permission_category = "read_only"
    input_schema = {
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "timeout": {"type": "integer", "minimum": 2, "maximum": 30, "default": 12},
        },
        "required": ["url"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict) and isinstance(params.get("url"), str) and bool(params["url"].strip())

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        res = fetch_and_inspect_page(params["url"], timeout=int(params.get("timeout", 12)))
        ok = res["status"] == "ok"
        if not ok:
            return SkillResult(
                success=False,
                output="",
                error=res.get("error", f"Browser inspection failed: {res['status']}"),
                data=res,
                verified=False,
            )
        summary = (
            f"Title: {res.get('title') or '(untitled)'}\n"
            f"URL: {res.get('url')} (HTTP {res.get('status_code')})\n"
            f"Links: {len(res.get('links', []))} | Buttons: {len(res.get('buttons', []))} | Inputs: {len(res.get('inputs', []))}\n"
            f"Preview: {(res.get('text') or '')[:400]}"
        )
        return SkillResult(
            success=True,
            output=summary,
            data=res,
            verified=bool(res.get("verified", False)),
            verification_details="Fetched and parsed HTML read-only via urllib + html.parser.",
        )


class BrowserActionSkill(Skill):
    name = "browser_action"
    description = "Perform a controlled browser action (navigate/click/type) via Playwright when installed."
    permission_category = "system_change"
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["navigate", "click", "type"]},
            "url": {"type": "string"},
            "selector": {"type": "string"},
            "text": {"type": "string"},
            "approved": {"type": "boolean", "default": False},
        },
        "required": ["action"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict) and params.get("action") in ("navigate", "click", "type")

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        res = run_browser_action(
            action=params["action"],
            url=params.get("url"),
            selector=params.get("selector"),
            text=params.get("text"),
            approved=bool(params.get("approved", False)),
        )
        ok = res["status"] == "ok"
        return SkillResult(
            success=ok,
            output=f"Browser action '{params['action']}' succeeded at {res.get('url')}." if ok else "",
            error=None if ok else res.get("error", f"Status={res['status']}"),
            data=res,
            verified=bool(res.get("verified", False)),
            verification_details="Verified post-action page state via Playwright." if ok else f"Status={res['status']}",
        )


class ReportSaveSkill(Skill):
    name = "report_save"
    description = "Save a text or markdown report safely inside a specified directory."
    permission_category = "system_change"
    input_schema = {
        "type": "object",
        "properties": {
            "root_dir": {"type": "string"},
            "filename": {"type": "string"},
            "content": {"type": "string"},
            "overwrite": {"type": "boolean", "default": False},
        },
        "required": ["root_dir", "filename", "content"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return (
            isinstance(params, dict)
            and isinstance(params.get("root_dir"), str) and bool(params["root_dir"].strip())
            and isinstance(params.get("filename"), str) and bool(params["filename"].strip())
            and isinstance(params.get("content"), str)
        )

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        root = Path(params["root_dir"]).resolve()
        target = (root / params["filename"]).resolve()
        if not _is_within_root(root, target):
            return SkillResult(success=False, output="", error="Target filename escapes root_dir.", verified=False)
        if target.exists() and not bool(params.get("overwrite", False)):
            return SkillResult(success=False, output="", error="Target file already exists and overwrite=False.", verified=False)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(params["content"], encoding="utf-8", newline="\n")
            verified = target.is_file() and target.stat().st_size == len(params["content"].encode("utf-8"))
            return SkillResult(
                success=verified,
                output=f"Saved report to {target} ({target.stat().st_size} bytes).",
                data={"path": str(target), "size_bytes": target.stat().st_size},
                verified=verified,
                verification_details="Verified file written and byte size matched on disk.",
            )
        except Exception as exc:
            return SkillResult(success=False, output="", error=str(exc), verified=False)


AUTOMATION_SKILLS: List[Skill] = [
    FileSearchSkill(),
    DocumentReadSkill(),
    FileOrganizeSkill(),
    ScreenObserveSkill(),
    CameraCaptureSkill(),
    BrowserInspectSkill(),
    BrowserActionSkill(),
    ReportSaveSkill(),
]
