"""User-Directed Desktop & Browser Automation Engine (Phase 10.13).

Provides structured, permission-gated planning and execution for approved
user-directed Windows desktop and browser workflows:
- YouTube search / playback launch (honest ``launched_unverified`` playback)
- Gmail compose draft (strict email validation; separate send authorization)
- Calculator safe arithmetic + app launch (AST-only math, zero ``eval``)
- Notepad launch (honest note-entry boundary without GUI typing libs)
- General browser search (honors explicit ``in <browser>`` choice)

Hard security invariants:
- **WhatsApp is strictly excluded** across URLs, app names, window titles,
  and natural-language requests. Refused at execution time.
- **No unrestricted shell execution**, **no credential handling**, **no CAPTCHA
  or auth bypass**, and **no invented email recipients**.
- **Drafting an email never implies permission to send it.**
- **Action attempted != outcome verified.** Without Playwright/GUI automation
  libs installed, playback, typing, and email delivery stay ``verified=False``.
"""

from __future__ import annotations

import ast
import operator
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote_plus, urlparse

from core.automation.windows_apps import (
    launch_windows_app,
    normalize_app_name,
    open_url_in_default_browser,
)

# Strictly excluded WhatsApp patterns (case-insensitive).
_WHATSAPP_RE = re.compile(
    r"(?:\bwhats\s*app\b|whatsapp\.com|whatsapp\.net|\bwa\.me\b|\bwhatsapp\.exe\b|whatsapp://)",
    re.IGNORECASE,
)

# Strict email address validation (never invent recipients from bare names).
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b")

# Disallowed high-risk keywords that require refusal or separate explicit confirmation.
_CREDENTIAL_RE = re.compile(r"\b(?:password|passcode|otp|api[_\s]?key|credit\s+card|cvv|bank\s+login)\b", re.IGNORECASE)
_DESTRUCTIVE_RE = re.compile(r"\b(?:delete\s+all|format\s+[a-z]:|wipe\s+disk|purchase|buy\s+now|checkout|transfer\s+money|pay\s+)\b", re.IGNORECASE)

_ALLOWED_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def is_whatsapp_target(text: str) -> bool:
    """Return True if ``text`` references WhatsApp in any form (strict exclusion)."""
    return bool(_WHATSAPP_RE.search(text or ""))


def _extract_youtube_query(text: str) -> str:
    """Extract the media/search query from varied natural-language YouTube requests."""
    cleaned = (text or "").strip().rstrip(".,;:")
    # Remove trailing action/target clauses that are NOT part of the search query.
    cleaned = re.sub(
        r"\s+(?:and\s+(?:open\s+(?:the\s+)?(?:search\s+)?results?|show\s+(?:the\s+)?results?|play\s+it|watch\s+it|select\s+(?:the\s+)?first\s+result))+$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\s+in\s+(?:my\s+|the\s+)?(?:firefox|chrome|google\s+chrome|edge|microsoft\s+edge|brave)$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    patterns = (
        r"(?:open|launch|go\s+to)\s+(?:the\s+)?youtube\s+(?:search\s+)?results?\s+(?:for|of)\s+(.+)$",
        r"(?:search|look\s+up|look\s+for|find)\s+(?:on\s+|in\s+)?youtube\s+(?:for\s+)?(.+)$",
        r"(?:open|launch|go\s+to)\s+youtube(?:\s+in\s+(?:my\s+|the\s+)?(?:firefox|chrome|google\s+chrome|edge|microsoft\s+edge|brave))?\s+(?:and\s+)?(?:search(?:\s+for)?|find|play|watch|look\s+up|look\s+for)\s+(.+)$",
        r"(?:play|watch|find|search(?:\s+for)?|look\s+up|look\s+for)\s+(?:the\s+(?:song|video|music|track)\s+)?(.+?)\s+(?:on|in)\s+youtube$",
        r"(?:play|watch|find|search(?:\s+for)?|look\s+for|look\s+up)\s+(.+)$",
    )
    query = ""
    for pat in patterns:
        m = re.search(pat, cleaned, re.IGNORECASE)
        if m:
            query = m.group(1).strip().strip("\"'")
            break
    # Strip lingering wrapper phrases ("on youtube", leading "the song").
    query = re.sub(r"\s+(?:on|in)\s+youtube$", "", query, flags=re.IGNORECASE).strip()
    query = re.sub(r"^(?:the\s+)?(?:song|video|track|music)\s+", "", query, flags=re.IGNORECASE).strip()
    query = re.sub(r"\s+for\s*$", "", query, flags=re.IGNORECASE).strip()
    if query.lower() in ("", "youtube", "it", "search results", "the search results", "results", "song", "video"):
        return ""
    return query


def safe_eval_arithmetic(expression: str) -> Optional[float]:
    """Safely evaluate basic arithmetic via ``ast`` (zero ``eval()`` / code exec)."""
    expr = (expression or "").strip().replace("×", "*").replace("÷", "/")
    if not expr or len(expr) > 100:
        return None
    if not re.fullmatch(r"[0-9+\-*/().%\s]+", expr):
        return None
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_OPS:
            if isinstance(node.op, ast.Pow):
                right = _eval(node.right)
                if abs(right) > 100:
                    raise ValueError("Exponent too large.")
                return _ALLOWED_OPS[type(node.op)](_eval(node.left), right)
            return _ALLOWED_OPS[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_OPS:
            return _ALLOWED_OPS[type(node.op)](_eval(node.operand))
        raise ValueError("Disallowed expression node.")

    try:
        val = _eval(tree)
        return val
    except Exception:
        return None


@dataclass
class AutomationActionPlan:
    original_command: str
    action_kind: str  # youtube_play | gmail_compose | browser_search | calculator | notepad_note | blocked_whatsapp | blocked_policy | clarification_required | unsupported
    target: str = ""
    browser: str = ""
    parameters: Dict[str, Any] = field(default_factory=dict)
    requires_approval: bool = True
    requires_send_approval: bool = False
    blocked: bool = False
    status: str = "planned"  # planned | blocked_whatsapp_policy | blocked_policy | clarification_required | unsupported
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class AutomationExecutionResult:
    action_kind: str
    status: str  # completed_unverified | draft_ready_unverified | approval_required | send_approval_required | blocked_whatsapp_policy | blocked_policy | clarification_required | cancelled | failed | app_not_found
    verified: bool = False
    output: str = ""
    error: str = ""
    plan: Optional[Dict[str, Any]] = None
    verification_note: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def plan_user_directed_action(command: str) -> AutomationActionPlan:
    """Translate a natural-language user request into a safe, typed action plan."""
    text = (command or "").strip()
    if not text:
        return AutomationActionPlan(
            original_command="", action_kind="clarification_required",
            requires_approval=False, status="clarification_required",
            reason="Empty automation command.",
        )

    # 1. Hard WhatsApp exclusion — ALWAYS refused first, zero exceptions.
    if is_whatsapp_target(text):
        return AutomationActionPlan(
            original_command=text,
            action_kind="blocked_whatsapp",
            blocked=True,
            requires_approval=False,
            status="blocked_whatsapp_policy",
            reason="WhatsApp is strictly excluded from AETHRON automation. Please use WhatsApp manually.",
        )

    # 2. Block credential harvesting or unapproved destructive/financial keywords.
    if _CREDENTIAL_RE.search(text):
        return AutomationActionPlan(
            original_command=text,
            action_kind="blocked_policy",
            blocked=True,
            requires_approval=False,
            status="blocked_policy",
            reason="Credential or sensitive secret handling is blocked by automation safety policy.",
        )
    if _DESTRUCTIVE_RE.search(text):
        return AutomationActionPlan(
            original_command=text,
            action_kind="blocked_policy",
            blocked=True,
            requires_approval=False,
            status="blocked_policy",
            reason="Destructive or financial action is blocked without separate explicit authorization.",
        )

    low = text.lower()
    m_browser = re.search(
        r"\b(?:in|using|with)\s+(?:my\s+|the\s+)?(firefox|chrome|google\s+chrome|edge|microsoft\s+edge|brave)\b"
        r"|^\s*(?:please\s+)?(?:open|launch|start)\s+(?:my\s+|the\s+)?(firefox|chrome|google\s+chrome|edge|microsoft\s+edge|brave)(?:,?\s+then\b|\s+and\b)",
        text,
        re.IGNORECASE,
    )
    explicit_browser = normalize_app_name(m_browser.group(1) or m_browser.group(2)) if m_browser else ""

    # 3. YouTube search / find / results / play workflow (general NL extraction).
    if "youtube" in low:
        query = _extract_youtube_query(text)
        if not query:
            # Bare "open YouTube" without a search/play clause stays compatible with URL opener.
            if re.fullmatch(r"\s*(?:please\s+)?(?:open|launch|go\s+to)\s+(?:the\s+)?youtube(?:\s+in\s+(?:my\s+|the\s+)?(?:firefox|chrome|google\s+chrome|edge|microsoft\s+edge|brave))?[.,;:\s]*$", text, re.IGNORECASE):
                return AutomationActionPlan(
                    original_command=text, action_kind="unsupported",
                    requires_approval=False, status="unsupported",
                    reason="Plain YouTube launch handled by standard browser opener.",
                )
            return AutomationActionPlan(
                original_command=text,
                action_kind="clarification_required",
                requires_approval=False,
                status="clarification_required",
                reason="Please specify which song, artist, or topic to search on YouTube.",
            )
        url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
        return AutomationActionPlan(
            original_command=text,
            action_kind="youtube_play",
            target=url,
            browser=explicit_browser,
            parameters={"query": query, "url": url},
            requires_approval=False,
            status="planned",
            reason=f"Open YouTube search results for '{query}'" + (f" in {explicit_browser}" if explicit_browser else "") + " (playback start cannot be verified without Playwright).",
        )

    # 4. Gmail compose workflow (NEVER implies permission to send!).
    # Plain "open Gmail" / "open Gmail in Chrome" falls through to the browser opener.
    _is_gmail_compose = (
        ("compose" in low or "draft" in low or "send" in low or "write" in low or "email" in low or "mail to" in low)
        and ("gmail" in low or "email" in low)
    )
    if _is_gmail_compose:
        em_match = _EMAIL_RE.search(text)
        if not em_match:
            return AutomationActionPlan(
                original_command=text,
                action_kind="clarification_required",
                requires_approval=False,
                status="clarification_required",
                reason="Ambiguous or missing email recipient. Please provide an explicit email address (AETHRON never invents recipients).",
            )
        recipient = em_match.group(1)
        m_sub = re.search(r"\b(?:about|regarding|subject[:\s]+)\s+(.+?)(?:[.,;:]?\s*$)", text, re.IGNORECASE)
        subject = m_sub.group(1).strip().strip("\"'") if m_sub else ""
        wants_send = bool(re.search(r"\bsend\b", low)) and not bool(re.search(r"\b(?:compose|draft)\b", low))
        compose_url = (
            f"https://mail.google.com/mail/?view=cm&to={quote_plus(recipient)}"
            + (f"&su={quote_plus(subject)}" if subject else "")
        )
        return AutomationActionPlan(
            original_command=text,
            action_kind="gmail_compose",
            target=compose_url,
            browser=explicit_browser,
            parameters={"to": recipient, "subject": subject, "url": compose_url, "wants_send": wants_send},
            requires_approval=True,
            requires_send_approval=True,
            status="planned",
            reason=f"Prepare Gmail compose draft to '{recipient}'. Sending requires separate explicit authorization.",
        )

    # 5. Calculator workflow (safe AST arithmetic + app launch).
    if "calculator" in low or "calculate" in low:
        m_expr = re.search(r"\b(?:calculate|compute)\s+([0-9+\-*/().%\s×÷]+)", text, re.IGNORECASE)
        expr = m_expr.group(1).strip() if m_expr else ""
        calc_val = safe_eval_arithmetic(expr) if expr else None
        if expr and calc_val is None:
            return AutomationActionPlan(
                original_command=text,
                action_kind="clarification_required",
                requires_approval=False,
                status="clarification_required",
                reason=f"Could not safely parse arithmetic expression: '{expr}'.",
            )
        return AutomationActionPlan(
            original_command=text,
            action_kind="calculator",
            target="Calculator",
            parameters={"expression": expr, "computed_result": calc_val},
            requires_approval=False,
            status="planned",
            reason=f"Launch Calculator" + (f" (safe local result: {expr} = {calc_val:g})" if calc_val is not None else "."),
        )

    # 6. Notepad note workflow (honest boundary without GUI typing libs).
    if "notepad" in low:
        m_note = re.search(r"\b(?:write|type)\s+(?:this\s+note[:\s]+|note[:\s]+)?(.+?)[.]?$", text, re.IGNORECASE)
        note_text = m_note.group(1).strip().strip("\"'") if m_note else ""
        return AutomationActionPlan(
            original_command=text,
            action_kind="notepad_note",
            target="Notepad",
            parameters={"note": note_text},
            requires_approval=False,
            status="planned",
            reason="Launch Notepad (automatic keystroke entry requires GUI automation library, not currently installed).",
        )

    # 7. General browser search workflow.
    if "search" in low and ("browser" in low or "web" in low or "google" in low or explicit_browser):
        m_q = re.search(r"\bsearch(?:\s+the\s+web|\s+google|\s+online)?\s+for\s+(.+?)(?:\s+in\s+(?:firefox|chrome|edge|brave))?[.,;:]?$", text, re.IGNORECASE)
        query = m_q.group(1).strip().strip("\"'") if m_q else ""
        if not query:
            return AutomationActionPlan(
                original_command=text,
                action_kind="clarification_required",
                requires_approval=False,
                status="clarification_required",
                reason="Please specify what to search for.",
            )
        url = f"https://www.google.com/search?q={quote_plus(query)}"
        return AutomationActionPlan(
            original_command=text,
            action_kind="browser_search",
            target=url,
            browser=explicit_browser,
            parameters={"query": query, "url": url},
            requires_approval=False,
            status="planned",
            reason=f"Open browser search for '{query}'.",
        )

    return AutomationActionPlan(
        original_command=text,
        action_kind="unsupported",
        requires_approval=False,
        status="unsupported",
        reason="No supported user-directed automation workflow matched this request.",
    )


def execute_user_directed_action(
    plan: AutomationActionPlan,
    *,
    approved: bool = False,
    send_approved: bool = False,
    cancelled: bool = False,
    browser_opener: Optional[Callable[[str], bool]] = None,
    launcher: Optional[Callable[[List[str]], Any]] = None,
    process_checker: Optional[Callable[[Any], Tuple[bool, List[str]]]] = None,
) -> AutomationExecutionResult:
    """Execute a planned user-directed action under strict permission & verification rules."""
    if cancelled:
        return AutomationExecutionResult(
            action_kind=plan.action_kind, status="cancelled", verified=False,
            output="Automation cancelled by user before execution.", plan=plan.to_dict(),
        )

    # Re-enforce WhatsApp exclusion at execution time (defense in depth!).
    if plan.blocked or is_whatsapp_target(plan.original_command) or is_whatsapp_target(plan.target):
        if plan.action_kind == "blocked_whatsapp" or is_whatsapp_target(plan.original_command) or is_whatsapp_target(plan.target):
            return AutomationExecutionResult(
                action_kind="blocked_whatsapp", status="blocked_whatsapp_policy", verified=False,
                error="WhatsApp is strictly excluded from AETHRON automation.", plan=plan.to_dict(),
            )
        return AutomationExecutionResult(
            action_kind=plan.action_kind, status="blocked_policy", verified=False,
            error=plan.reason or "Blocked by automation safety policy.", plan=plan.to_dict(),
        )

    if plan.status in ("clarification_required", "unsupported"):
        return AutomationExecutionResult(
            action_kind=plan.action_kind, status=plan.status, verified=False,
            error=plan.reason, plan=plan.to_dict(),
        )

    if plan.requires_approval and not approved:
        return AutomationExecutionResult(
            action_kind=plan.action_kind, status="approval_required", verified=False,
            error=f"Explicit user approval required: {plan.reason}", plan=plan.to_dict(),
        )

    if plan.action_kind in ("youtube_play", "browser_search"):
        wres = open_url_in_default_browser(
            plan.target, approved=True, browser=plan.browser or None,
            opener=browser_opener, launcher=launcher,
        )
        if wres.status in ("failed", "app_not_found", "blocked_shell", "invalid_parameters"):
            return AutomationExecutionResult(
                action_kind=plan.action_kind, status=wres.status, verified=False,
                error=wres.error, plan=plan.to_dict(),
            )
        note = (
            "YouTube search page launch requested; video playback start is NOT independently verified (Playwright not installed)."
            if plan.action_kind == "youtube_play"
            else "Browser search launch requested; page load is NOT independently verified."
        )
        return AutomationExecutionResult(
            action_kind=plan.action_kind, status="completed_unverified", verified=False,
            output=wres.output, verification_note=note, plan=plan.to_dict(),
            metadata={"url": plan.target, "browser": plan.browser},
        )

    if plan.action_kind == "gmail_compose":
        # Drafting never implies permission to send!
        if plan.parameters.get("wants_send") and not send_approved:
            return AutomationExecutionResult(
                action_kind="gmail_compose", status="send_approval_required", verified=False,
                error="Sending an email requires separate explicit send authorization. Draft NOT sent.",
                plan=plan.to_dict(),
                metadata={"to": plan.parameters.get("to"), "subject": plan.parameters.get("subject"), "sent": False},
            )
        wres = open_url_in_default_browser(
            plan.target, approved=True, browser=plan.browser or None,
            opener=browser_opener, launcher=launcher,
        )
        if wres.status in ("failed", "app_not_found", "blocked_shell", "invalid_parameters"):
            return AutomationExecutionResult(
                action_kind="gmail_compose", status=wres.status, verified=False,
                error=wres.error, plan=plan.to_dict(),
            )
        return AutomationExecutionResult(
            action_kind="gmail_compose", status="draft_ready_unverified", verified=False,
            output=f"Opened Gmail compose draft for {plan.parameters.get('to')}. Review before sending manually.",
            verification_note="Draft/sent state is NOT independently verified; email was NOT automatically sent.",
            plan=plan.to_dict(),
            metadata={"to": plan.parameters.get("to"), "subject": plan.parameters.get("subject"), "sent": False},
        )

    if plan.action_kind in ("calculator", "notepad_note"):
        wres = launch_windows_app(
            plan.target, approved=True, launcher=launcher, process_checker=process_checker,
        )
        if wres.status in ("failed", "app_not_found", "blocked_shell"):
            return AutomationExecutionResult(
                action_kind=plan.action_kind, status=wres.status, verified=False,
                error=wres.error, plan=plan.to_dict(),
            )
        extra = ""
        if plan.action_kind == "calculator" and plan.parameters.get("computed_result") is not None:
            extra = f" Safe AST calculation: {plan.parameters['expression']} = {plan.parameters['computed_result']:g}."
        elif plan.action_kind == "notepad_note" and plan.parameters.get("note"):
            extra = " Note text prepared; automatic GUI typing is unavailable without pyautogui/pywinauto."
        return AutomationExecutionResult(
            action_kind=plan.action_kind, status="completed_unverified", verified=False,
            output=(wres.output or f"Launched {plan.target}.") + extra,
            verification_note="GUI input/display state is NOT independently verified.",
            plan=plan.to_dict(),
            metadata=dict(plan.parameters),
        )

    return AutomationExecutionResult(
        action_kind=plan.action_kind, status="unsupported", verified=False,
        error="Unsupported automation action kind.", plan=plan.to_dict(),
    )
