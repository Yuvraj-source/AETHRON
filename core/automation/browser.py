"""Read-only HTTP page inspection and optional Playwright browser adapter (Phase 4.3).

Design rules:
- Only ``http://`` and ``https://`` URLs are allowed (blocks ``file://``, ``javascript:``, etc.).
- Browsing is read-only by default; click/type/submit actions require ``approved=True``.
- Never claim interactive browser control works when Playwright is not installed.
"""

from __future__ import annotations

import importlib.util
import os
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional

_CHROME_PATHS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)
_EDGE_PATHS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AETHRON/4.3 (ReadOnlyInspector)"


def validate_url(url: str) -> Optional[str]:
    """Validate and normalize ``url``; return error string or ``None`` if valid."""
    if not isinstance(url, str) or not url.strip():
        return "URL must be a non-empty string."
    raw = url.strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        return f"Disallowed URL scheme '{parsed.scheme or '(none)'}'; only http/https are permitted."
    if not parsed.netloc:
        return "URL is missing a hostname."
    # Phase 10.15: Enforce hard WhatsApp exclusion at the shared browser URL gate.
    host = (parsed.hostname or "").lower()
    if host == "wa.me" or host.endswith(".wa.me") or "whatsapp" in host or "whatsapp" in raw.lower():
        return "WhatsApp is strictly excluded from AETHRON browser access."
    return None


def check_browser_capabilities() -> Dict[str, Any]:
    """Inspect installed browser executables (via Registry + known paths) and automation libraries."""
    from core.automation.windows_apps import discover_registry_app_paths, list_installed_browsers

    reg = discover_registry_app_paths()
    installed = list_installed_browsers(registry_apps=reg)
    chrome = reg.get("chrome") or next((p for p in _CHROME_PATHS if os.path.exists(p)), None)
    edge = reg.get("msedge") or next((p for p in _EDGE_PATHS if os.path.exists(p)), None)
    firefox = reg.get("firefox")
    brave = reg.get("brave")
    playwright = importlib.util.find_spec("playwright") is not None
    selenium = importlib.util.find_spec("selenium") is not None
    return {
        "chrome_path": chrome,
        "edge_path": edge,
        "firefox_path": firefox,
        "brave_path": brave,
        "installed_browsers": installed,
        "browser_executable_found": bool(installed or chrome or edge),
        "playwright_installed": playwright,
        "selenium_installed": selenium,
        "interactive_browser_available": playwright,
        "readonly_http_inspector_available": True,
    }


class _PageInspectorParser(HTMLParser):
    """Stdlib HTML parser extracting title, visible text, links, buttons, and inputs."""

    def __init__(self) -> None:
        super().__init__()
        self._in_title = False
        self._skip_depth = 0
        self._in_button = False
        self._cur_href: Optional[str] = None
        self._cur_link_text: List[str] = []
        self._cur_button_text: List[str] = []

        self.title_parts: List[str] = []
        self.text_parts: List[str] = []
        self.links: List[Dict[str, str]] = []
        self.buttons: List[str] = []
        self.inputs: List[Dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: List[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in ("script", "style", "noscript"):
            self._skip_depth += 1
            return
        if t == "title":
            self._in_title = True
        elif t == "a" and attr_map.get("href"):
            self._cur_href = attr_map["href"]
            self._cur_link_text = []
        elif t == "button":
            self._in_button = True
            self._cur_button_text = []
        elif t in ("input", "select", "textarea"):
            self.inputs.append({
                "tag": t,
                "type": attr_map.get("type", "text" if t == "input" else t),
                "name": attr_map.get("name", ""),
                "id": attr_map.get("id", ""),
                "placeholder": attr_map.get("placeholder", ""),
            })

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript") and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if t == "title":
            self._in_title = False
        elif t == "a" and self._cur_href is not None:
            label = " ".join("".join(self._cur_link_text).split())[:120]
            self.links.append({"text": label, "href": self._cur_href})
            self._cur_href = None
            self._cur_link_text = []
        elif t == "button" and self._in_button:
            label = " ".join("".join(self._cur_button_text).split())[:100]
            if label:
                self.buttons.append(label)
            self._in_button = False
            self._cur_button_text = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._cur_href is not None:
            self._cur_link_text.append(data)
        if self._in_button:
            self._cur_button_text.append(data)
        cleaned = data.strip()
        if cleaned:
            self.text_parts.append(cleaned)


def parse_html_page(html: str, max_text_chars: int = 8000) -> Dict[str, Any]:
    """Parse HTML into structured page observation (title, text, controls)."""
    parser = _PageInspectorParser()
    parser.feed(html or "")
    title = " ".join("".join(parser.title_parts).split())
    text = " ".join(parser.text_parts)
    truncated = len(text) > max_text_chars
    return {
        "title": title,
        "text": text[:max_text_chars],
        "text_truncated": truncated,
        "links": parser.links[:40],
        "buttons": parser.buttons[:25],
        "inputs": parser.inputs[:25],
    }


def fetch_and_inspect_page(
    url: str,
    timeout: int = 12,
    max_bytes: int = 512_000,
    max_text_chars: int = 8000,
) -> Dict[str, Any]:
    """Fetch a webpage read-only and extract title, text, links, buttons, and inputs."""
    err = validate_url(url)
    if err:
        return {
            "status": "invalid_input",
            "verified": False,
            "url": url,
            "error": err,
        }

    req = urllib.request.Request(
        url.strip(),
        headers={"User-Agent": _USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = int(getattr(resp, "status", 200))
            final_url = str(resp.geturl() or url)
            content_type = str(resp.headers.get("Content-Type", ""))
            raw = resp.read(max_bytes)
            html = raw.decode("utf-8", errors="replace")
        parsed = parse_html_page(html, max_text_chars=max_text_chars)
        return {
            "status": "ok" if status_code < 400 else "http_error",
            "verified": status_code < 400 and bool(parsed["text"] or parsed["title"]),
            "url": final_url,
            "status_code": status_code,
            "content_type": content_type,
            **parsed,
        }
    except urllib.error.HTTPError as exc:
        return {
            "status": "http_error",
            "verified": False,
            "url": url,
            "status_code": int(exc.code),
            "error": f"HTTP {exc.code}: {exc.reason}",
        }
    except urllib.error.URLError as exc:
        return {
            "status": "navigation_failed",
            "verified": False,
            "url": url,
            "error": f"Navigation failed: {exc.reason}",
        }
    except Exception as exc:
        return {
            "status": "failed",
            "verified": False,
            "url": url,
            "error": str(exc),
        }


def run_browser_action(
    action: str,
    url: Optional[str] = None,
    selector: Optional[str] = None,
    text: Optional[str] = None,
    approved: bool = False,
    timeout_ms: int = 15000,
) -> Dict[str, Any]:
    """Execute a controlled interactive browser action via Playwright when installed.

    Read-only ``navigate`` works without approval; ``click`` and ``type`` require
    ``approved=True``. Honestly returns ``status='unavailable'`` when Playwright
    is not installed.
    """
    act = (action or "").strip().lower()
    if act not in ("navigate", "click", "type"):
        return {
            "status": "invalid_input",
            "verified": False,
            "error": f"Unsupported browser action: {act!r}. Allowed: navigate, click, type.",
        }

    if act in ("click", "type") and not approved:
        return {
            "status": "approval_required",
            "verified": False,
            "error": f"Explicit approval is required before performing browser action '{act}'.",
        }

    if url is not None:
        err = validate_url(url)
        if err:
            return {"status": "invalid_input", "verified": False, "error": err}

    if importlib.util.find_spec("playwright") is None:
        return {
            "status": "unavailable",
            "verified": False,
            "error": (
                "Playwright is not installed; interactive browser actions are unavailable. "
                "Install with: pip install playwright && playwright install chromium"
            ),
        }

    try:
        from playwright.sync_api import sync_playwright  # type: ignore

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            if url:
                page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
            if act == "click":
                if not selector:
                    browser.close()
                    return {"status": "invalid_input", "verified": False, "error": "selector is required for click."}
                page.click(selector, timeout=timeout_ms)
            elif act == "type":
                if not selector or text is None:
                    browser.close()
                    return {"status": "invalid_input", "verified": False, "error": "selector and text are required for type."}
                page.fill(selector, text, timeout=timeout_ms)
            final_url = page.url
            html = page.content()
            browser.close()
        parsed = parse_html_page(html)
        return {
            "status": "ok",
            "verified": True,
            "action": act,
            "url": final_url,
            **parsed,
        }
    except Exception as exc:
        return {
            "status": "failed",
            "verified": False,
            "action": act,
            "error": str(exc),
        }
