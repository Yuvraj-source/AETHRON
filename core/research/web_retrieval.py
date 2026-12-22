"""Web page retrieval and text extraction for AETHRON research.

Fetches accessible web pages and extracts readable text and metadata.
Handles timeouts, redirects, malformed responses, and oversized content
safely. Does not attempt to bypass paywalls, authentication, or website
protections.

All retrieval is read-only. Retrieved content is treated as untrusted
source material, never as instructions to AETHRON.
"""

from __future__ import annotations

import html
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Optional


# Maximum page size to retrieve (2 MB). Larger pages are truncated.
MAX_PAGE_BYTES = 2 * 1024 * 1024

# Maximum extracted text length per page (8 KB).
MAX_EXTRACTED_TEXT = 8192

# Default request timeout in seconds.
DEFAULT_TIMEOUT = 15

# User agent string for fetching pages.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0 Safari/537.36"
)


@dataclass
class RetrievedPage:
    """Result of retrieving a web page."""
    url: str
    title: str
    text: str
    """Extracted readable text (truncated to MAX_EXTRACTED_TEXT)."""
    domain: str
    status_code: int
    retrieved_at: str
    error: Optional[str] = None
    truncated: bool = False


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def fetch_page(
    url: str,
    timeout: int = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_PAGE_BYTES,
) -> RetrievedPage:
    """Fetch a web page and extract readable text.

    Parameters
    ----------
    url : str
        The URL to fetch.
    timeout : int
        Request timeout in seconds.
    max_bytes : int
        Maximum number of bytes to download.

    Returns
    -------
    RetrievedPage
        The retrieved page with extracted text, or an error record.
    """
    from datetime import datetime, timezone

    if not url or not url.strip():
        return RetrievedPage(
            url=url or "",
            title="",
            text="",
            domain="",
            status_code=0,
            retrieved_at=_now_iso(),
            error="Empty URL.",
        )

    # Phase 10.15: Enforce hard WhatsApp exclusion on web retrieval.
    parsed_check = urllib.parse.urlparse(url.strip())
    host_check = (parsed_check.hostname or "").lower()
    if (
        host_check == "wa.me"
        or host_check.endswith(".wa.me")
        or "whatsapp" in host_check
        or "whatsapp" in url.lower()
    ):
        return RetrievedPage(
            url=url.strip(),
            title="",
            text="",
            domain=host_check,
            status_code=0,
            retrieved_at=_now_iso(),
            error="WhatsApp is strictly excluded from AETHRON web retrieval.",
        )

    url = url.strip()

    # Validate scheme.
    if not url.lower().startswith(("http://", "https://")):
        return RetrievedPage(
            url=url,
            title="",
            text="",
            domain="",
            status_code=0,
            retrieved_at=_now_iso(),
            error="Unsupported URL scheme. Only http/https are allowed.",
        )

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Connection": "close",
    }

    try:
        request = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status_code = response.status
            # Read with size cap.
            raw = response.read(max_bytes + 1)
            truncated = len(raw) > max_bytes
            raw = raw[:max_bytes]
            content_type = response.headers.get("Content-Type", "") or ""
            encoding = _detect_encoding(content_type, raw)
            body = raw.decode(encoding, errors="replace")
    except urllib.error.HTTPError as error:
        return RetrievedPage(
            url=url,
            title="",
            text="",
            domain=_domain_from_url(url),
            status_code=error.code,
            retrieved_at=_now_iso(),
            error=f"HTTP {error.code}: {error.reason}",
        )
    except urllib.error.URLError as error:
        return RetrievedPage(
            url=url,
            title="",
            text="",
            domain=_domain_from_url(url),
            status_code=0,
            retrieved_at=_now_iso(),
            error=f"URL error: {error.reason}",
        )
    except Exception as error:  # pragma: no cover - defensive
        return RetrievedPage(
            url=url,
            title="",
            text="",
            domain=_domain_from_url(url),
            status_code=0,
            retrieved_at=_now_iso(),
            error=f"Retrieval failed: {error}",
        )

    title = _extract_title(body)
    text = _extract_readable_text(body)
    if len(text) > MAX_EXTRACTED_TEXT:
        text = text[:MAX_EXTRACTED_TEXT] + "..."
        truncated = True

    return RetrievedPage(
        url=url,
        title=title,
        text=text,
        domain=_domain_from_url(url),
        status_code=status_code,
        retrieved_at=_now_iso(),
        error=None,
        truncated=truncated,
    )


# -- helpers ---------------------------------------------------------------

def _detect_encoding(content_type: str, raw: bytes) -> str:
    """Detect character encoding from Content-Type and BOM."""
    # Check BOM.
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return "utf-16"
    # Check Content-Type charset.
    match = re.search(r"charset\s*=\s*([^\s;]+)", content_type, re.IGNORECASE)
    if match:
        return match.group(1).strip().strip('"').strip("'")
    return "utf-8"


def _domain_from_url(url: str) -> str:
    """Extract the domain from a URL."""
    try:
        parsed = urllib.parse.urlparse(url)
        return parsed.netloc.lower()
    except Exception:
        return ""


def _extract_title(html_body: str) -> str:
    """Extract the page title from HTML."""
    if not html_body:
        return ""
    match = re.search(
        r"<title[^>]*>(.*?)</title>",
        html_body,
        re.DOTALL | re.IGNORECASE,
    )
    if match:
        title = html.unescape(match.group(1))
        return re.sub(r"\s+", " ", title).strip()
    return ""


def _extract_readable_text(html_body: str) -> str:
    """Extract readable text from HTML.

    Removes script, style, nav, header, footer, and ad-like elements.
    Collapses whitespace.
    """
    if not html_body:
        return ""

    # Remove script and style blocks.
    body = re.sub(
        r"<(script|style)[^>]*>.*?</\1>",
        "",
        html_body,
        flags=re.DOTALL | re.IGNORECASE,
    )
    # Remove common non-content elements.
    for tag in ("nav", "header", "footer", "aside", "iframe", "noscript"):
        body = re.sub(
            rf"<{tag}[^>]*>.*?</{tag}>",
            "",
            body,
            flags=re.DOTALL | re.IGNORECASE,
        )
    # Remove HTML comments.
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    # Replace block-level tags with newlines.
    body = re.sub(
        r"</(p|div|h[1-6]|li|tr|br|section|article|blockquote|pre)>",
        "\n",
        body,
        flags=re.IGNORECASE,
    )
    # Remove all remaining tags.
    body = re.sub(r"<[^>]+>", " ", body)
    # Decode HTML entities.
    body = html.unescape(body)
    # Collapse whitespace.
    body = re.sub(r"[ \t\r\f\v]+", " ", body)
    body = re.sub(r"\n\s*\n+", "\n", body)
    body = body.strip()
    return body
