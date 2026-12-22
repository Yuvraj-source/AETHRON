"""Built-in AETHRON skills wrapping existing system-control modules.

These skills expose already-implemented capabilities (app control, system
status, volume, battery, Wi-Fi, screenshots, folders, websites) through the
common :class:`~core.intelligence.skills.base.Skill` interface. No new
system capabilities are introduced here; existing handlers are reused.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from core.intelligence.skills.base import Skill, SkillResult
from core.intelligence.skills.registry import SkillRegistry

from core.system_control import (
    APPS,
    WEBSITES,
    handle_system_command as _sys_handle,
    _date_time_response as _sys_date_time,
    _system_status as _sys_system_status,
    _close_application as _sys_close_app,
)
from core.system_control_v2 import (
    _volume as _v2_volume,
    _battery as _v2_battery,
    _wifi as _v2_wifi,
    _screenshot as _v2_screenshot,
    _open_folder as _v2_open_folder,
)

from core.memory.memory_store import (
    get_memories as _mem_get_memories,
    get_relevant_memories as _mem_get_relevant,
)
from core.automation.skills import AUTOMATION_SKILLS
from core.automation.windows_apps import (
    launch_windows_app,
    open_url_in_default_browser,
    resolve_website_alias,
    resolve_windows_application,
)
from core.research.skill import WebResearchSkill


# ---------------------------------------------------------------------------
# Read-only skills
# ---------------------------------------------------------------------------

class SystemStatusSkill(Skill):
    name = "system_status"
    description = "Retrieve operating system, processor, RAM, and disk status."
    permission_category = "read_only"

    input_schema = {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict) and len(params) == 0

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        try:
            output = _sys_system_status()
            return SkillResult(
                success=True,
                output=output,
                verified=True,
                verification_details="Read-only system query via ctypes/shutil.",
            )
        except Exception as error:  # pragma: no cover - defensive
            return SkillResult(success=False, output="", error=str(error))


class DateTimeSkill(Skill):
    name = "date_time"
    description = "Retrieve current local date or time."
    permission_category = "read_only"

    input_schema = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["time", "date"], "default": "time"},
        },
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        if not isinstance(params, dict):
            return False
        if not set(params.keys()).issubset({"kind"}):
            return False
        kind = params.get("kind", "time")
        return kind in ("time", "date")

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        kind = params.get("kind", "time")
        command = "time" if kind == "time" else "date"
        output = _sys_date_time(command)
        if output is None:
            return SkillResult(
                success=False,
                output="",
                error="Could not determine date/time.",
            )
        return SkillResult(
            success=True,
            output=output,
            verified=True,
            verification_details="Read-only system query via datetime.",
        )


class MemoryRecallSkill(Skill):
    name = "memory_recall"
    description = "Recall relevant saved memories matching a query."
    permission_category = "read_only"

    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        if not isinstance(params, dict):
            return False
        if not set(params.keys()).issubset({"query", "limit"}):
            return False
        query = params.get("query")
        if not isinstance(query, str) or not query.strip():
            return False
        limit = params.get("limit", 5)
        return (
            isinstance(limit, int)
            and not isinstance(limit, bool)
            and 1 <= limit <= 20
        )

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        query = params["query"]
        limit = params.get("limit", 5)
        try:
            memories = _mem_get_relevant(query, limit=limit)
        except Exception as error:  # pragma: no cover - defensive
            return SkillResult(success=False, output="", error=str(error))

        if not memories:
            return SkillResult(
                success=True,
                output="I couldn't find any matching saved memories.",
                verified=True,
            )

        lines = ["Here is what I remember:"]
        for item in memories:
            lines.append(
                f"Memory {item.get('id')} [{item.get('category', 'general')}]: "
                f"{item.get('content', '')}"
            )
        return SkillResult(
            success=True,
            output="\n".join(lines),
            verified=True,
            metadata={"count": len(memories)},
        )


class MemoryListSkill(Skill):
    name = "memory_list"
    description = "List recent saved memories."
    permission_category = "read_only"

    input_schema = {
        "type": "object",
        "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
        },
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        if not isinstance(params, dict):
            return False
        if not set(params.keys()).issubset({"limit"}):
            return False
        limit = params.get("limit", 10)
        return (
            isinstance(limit, int)
            and not isinstance(limit, bool)
            and 1 <= limit <= 50
        )

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        limit = params.get("limit", 10)
        try:
            memories = _mem_get_memories(limit=limit)
        except Exception as error:  # pragma: no cover - defensive
            return SkillResult(success=False, output="", error=str(error))

        if not memories:
            return SkillResult(
                success=True,
                output="I don't have any saved memories.",
                verified=True,
            )

        lines = ["Your recent saved memories:"]
        for item in memories:
            lines.append(
                f"Memory {item.get('id')} [{item.get('category', 'general')}]: "
                f"{item.get('content', '')}"
            )
        return SkillResult(
            success=True,
            output="\n".join(lines),
            verified=True,
            metadata={"count": len(memories)},
        )


class BatteryStatusSkill(Skill):
    name = "battery_status"
    description = "Retrieve battery charge percentage and status."
    permission_category = "read_only"

    input_schema = {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict) and len(params) == 0

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        try:
            output = _v2_battery()
            return SkillResult(
                success=True,
                output=output,
                verified=True,
                verification_details="Read-only system query via PowerShell Win32_Battery.",
            )
        except Exception as error:  # pragma: no cover - defensive
            return SkillResult(success=False, output="", error=str(error))


class WifiStatusSkill(Skill):
    name = "wifi_status"
    description = "Retrieve Wi-Fi connection status and SSID."
    permission_category = "read_only"

    input_schema = {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict) and len(params) == 0

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        try:
            output = _v2_wifi()
            return SkillResult(
                success=True,
                output=output,
                verified=True,
                verification_details="Read-only system query via netsh.",
            )
        except Exception as error:  # pragma: no cover - defensive
            return SkillResult(success=False, output="", error=str(error))


# ---------------------------------------------------------------------------
# Destructive / side-effect skills (require approval)
# ---------------------------------------------------------------------------

class AppOpenSkill(Skill):
    name = "app_open"
    description = "Open an approved application or website via unified Windows resolver."
    permission_category = "destructive"

    input_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string"},
            "browser": {"type": "string"},
        },
        "required": ["target"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        if not isinstance(params, dict):
            return False
        target = params.get("target")
        if not isinstance(target, str) or not target.strip():
            return False
        low = target.strip().lower()
        if low in APPS or low in WEBSITES:
            return True
        if resolve_website_alias(target) is not None:
            return True
        res = resolve_windows_application(target)
        return res.found and res.kind != "blocked"

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        raw_target = params["target"].strip()
        target = raw_target.lower()
        browser = params.get("browser")

        # Legacy APPS targets preserve existing handler compatibility.
        if target in APPS:
            command = f"open {target}"
            try:
                response = _sys_handle(command)
            except Exception as error:  # pragma: no cover - defensive
                return SkillResult(success=False, output="", error=str(error))
            if response is None:
                return SkillResult(success=False, output="", error=f"Could not open {target}.")
            verified = response.lower().startswith(f"opening {target}.")
            return SkillResult(
                success=True,
                output=response,
                verified=verified,
                verification_details=(
                    f"Handler confirmed opening {target}."
                    if verified
                    else f"Handler did not confirm opening {target}: {response}"
                ),
                metadata={"target": target},
            )

        # Websites / URLs route through unified browser adapter (honest launched_unverified).
        url = WEBSITES.get(target) or resolve_website_alias(raw_target)
        if url:
            wres = open_url_in_default_browser(url, approved=True, browser=browser)
            ok = wres.status in ("launched_unverified", "process_started")
            return SkillResult(
                success=ok,
                output=wres.output,
                error=wres.error or None,
                verified=wres.verified,
                verification_details=wres.output or wres.error,
                metadata={"target": url, "browser": browser or "", "status": wres.status},
            )

        # Dynamic Registry / PATH Windows applications (Firefox, PowerPoint, Brave, Excel, etc.).
        wres = launch_windows_app(raw_target, approved=True)
        ok = wres.status in ("process_started", "launched_unverified")
        return SkillResult(
            success=ok,
            output=wres.output,
            error=wres.error or None,
            verified=wres.verified,
            verification_details=wres.output or wres.error,
            metadata={"target": raw_target, "executable": wres.executable, "status": wres.status},
        )


class AppCloseSkill(Skill):
    name = "app_close"
    description = "Close an approved application after verification."
    permission_category = "destructive"

    input_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string"},
        },
        "required": ["target"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        if not isinstance(params, dict):
            return False
        target = params.get("target")
        if not isinstance(target, str) or not target.strip():
            return False
        return target.strip().lower() in APPS

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        target = params["target"].strip().lower()
        if target == "settings":
            return SkillResult(
                success=False,
                output="",
                error="Closing Settings is not supported.",
            )

        command = f"close {target}"
        try:
            response = _sys_handle(command)
        except Exception as error:  # pragma: no cover - defensive
            return SkillResult(success=False, output="", error=str(error))

        if response is None:
            return SkillResult(
                success=False,
                output="",
                error=f"Could not close {target}.",
            )

        verified = "closed" in response.lower() or "is closed" in response.lower()
        return SkillResult(
            success=verified,
            output=response,
            verified=verified,
            verification_details=(
                f"Handler confirmed closing {target}."
                if verified
                else f"Handler could not verify closing {target}: {response}"
            ),
            metadata={"target": target},
        )


class VolumeChangeSkill(Skill):
    name = "volume_change"
    description = "Adjust system volume (up, down, or mute)."
    permission_category = "destructive"

    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["up", "down", "mute"]},
        },
        "required": ["action"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        if not isinstance(params, dict):
            return False
        action = params.get("action")
        return action in ("up", "down", "mute")

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        action = params["action"]
        try:
            output = _v2_volume(action)
            return SkillResult(
                success=True,
                output=output,
                verified=True,
                verification_details="Media key event sent via ctypes user32.",
                metadata={"action": action},
            )
        except Exception as error:  # pragma: no cover - defensive
            return SkillResult(success=False, output="", error=str(error))


class FolderOpenSkill(Skill):
    name = "folder_open"
    description = "Open a known user folder (Downloads, Documents, Desktop, Pictures)."
    permission_category = "destructive"

    input_schema = {
        "type": "object",
        "properties": {
            "folder": {"type": "string", "enum": ["downloads", "documents", "desktop", "pictures"]},
        },
        "required": ["folder"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        if not isinstance(params, dict):
            return False
        folder = params.get("folder")
        return folder in ("downloads", "documents", "desktop", "pictures")

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        folder = params["folder"]
        try:
            output = _v2_open_folder(folder)
            return SkillResult(
                success=True,
                output=output,
                verified=True,
                verification_details="Folder opened via os.startfile.",
                metadata={"folder": folder},
            )
        except Exception as error:  # pragma: no cover - defensive
            return SkillResult(success=False, output="", error=str(error))


class WebsiteOpenSkill(Skill):
    name = "website_open"
    description = "Open an approved website in an explicit or default browser."
    permission_category = "destructive"

    input_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string"},
            "browser": {"type": "string"},
        },
        "required": ["target"],
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        if not isinstance(params, dict):
            return False
        target = params.get("target")
        if not isinstance(target, str) or not target.strip():
            return False
        return target.strip().lower() in WEBSITES or resolve_website_alias(target) is not None

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        raw_target = params["target"].strip()
        target = raw_target.lower()
        browser = params.get("browser")

        if target in WEBSITES and not browser:
            command = f"open {target}"
            try:
                response = _sys_handle(command)
            except Exception as error:  # pragma: no cover - defensive
                return SkillResult(success=False, output="", error=str(error))
            if response is None:
                return SkillResult(success=False, output="", error=f"Could not open {target}.")
            verified = "browser" in response.lower()
            return SkillResult(
                success=verified,
                output=response,
                verified=verified,
                verification_details=(
                    f"Handler confirmed opening {target} in browser."
                    if verified
                    else f"Handler did not confirm browser open: {response}"
                ),
                metadata={"target": target},
            )

        url = WEBSITES.get(target) or resolve_website_alias(raw_target)
        if not url:
            return SkillResult(success=False, output="", error=f"Could not resolve website '{raw_target}'.")
        wres = open_url_in_default_browser(url, approved=True, browser=browser)
        ok = wres.status in ("launched_unverified", "process_started")
        return SkillResult(
            success=ok,
            output=wres.output,
            error=wres.error or None,
            verified=wres.verified,
            verification_details=wres.output or wres.error,
            metadata={"target": url, "browser": browser or "", "status": wres.status},
        )


class ScreenshotSkill(Skill):
    name = "screenshot"
    description = "Capture a screenshot and save it to the captures directory."
    permission_category = "destructive"

    input_schema = {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }

    def validate_input(self, params: Dict[str, Any]) -> bool:
        return isinstance(params, dict) and len(params) == 0

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        try:
            output = _v2_screenshot()
            lower_out = (output or "").lower()
            verified = (
                "saved" in lower_out
                and "failed" not in lower_out
                and "error" not in lower_out
            )
            return SkillResult(
                success=verified,
                output=output,
                verified=verified,
                verification_details=(
                    "Screenshot saved via PowerShell GDI+ capture."
                    if verified
                    else f"Screenshot handler did not confirm save: {output}"
                ),
            )
        except Exception as error:  # pragma: no cover - defensive
            return SkillResult(success=False, output="", error=str(error))


# ---------------------------------------------------------------------------
# Registry setup
# ---------------------------------------------------------------------------

BUILTIN_SKILLS: List[Skill] = [
    SystemStatusSkill(),
    DateTimeSkill(),
    MemoryRecallSkill(),
    MemoryListSkill(),
    BatteryStatusSkill(),
    WifiStatusSkill(),
    AppOpenSkill(),
    AppCloseSkill(),
    VolumeChangeSkill(),
    FolderOpenSkill(),
    WebsiteOpenSkill(),
    ScreenshotSkill(),
    WebResearchSkill(),
    *AUTOMATION_SKILLS,
]


def register_builtin_skills(registry: Optional[SkillRegistry] = None) -> SkillRegistry:
    """Register all built-in skills and return the registry."""
    if registry is None:
        registry = SkillRegistry()
    for skill in BUILTIN_SKILLS:
        registry.register(skill)
    return registry
