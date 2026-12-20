"""Search provider interface and concrete implementation for AETHRON research.

Defines a provider-independent search contract so web search is an actual
tool, not an imagined model capability. Supports future search providers
without redesigning Core.
"""

from __future__ import annotations

import html
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, List, Optional


@dataclass
class SearchResult:
    """A single normalized search result."""
    title: str
    url: str
    snippet: str
    source: str = ""
    """Publisher/domain when available."""


@dataclass
class SearchResponse:
    """Response from a search provider."""
    query: str
    results: List[SearchResult] = field(default_factory=list)
    total_results: int = 0
    error: Optional[str] = None
    provider: str = ""


class SearchProvider(ABC):
    """Abstract search provider contract.

    Implementations must normalize results into :class:`SearchResult`
    objects and handle timeouts, errors, empty results, and rate limits
    gracefully.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable provider identifier."""

    @abstractmethod
    def search(self, query: str, max_results: int = 10) -> SearchResponse:
        """Search the web for ``query``.

        Returns a :class:`SearchResponse` with normalized results. Never
        raises for expected failures; returns an error flag instead.
        """

    def is_available(self) -> bool:
        """Return True when the search backend is reachable."""
        return True


class DuckDuckGoSearchProvider(SearchProvider):
    """DuckDuckGo HTML search provider.

    Uses DuckDuckGo's HTML endpoint (no API key required). Results are
    parsed from the HTML response using only the standard library.
    """

    BASE_URL = "https://html.duckduckgo.com/html/"
    DEFAULT_TIMEOUT = 15

    def __init__(self, timeout: int = DEFAULT_TIMEOUT) -> None:
        self._timeout = timeout

    @property
    def name(self) -> str:
        return "duckduckgo"

    def search(self, query: str, max_results: int = 10) -> SearchResponse:
        """Search DuckDuckGo HTML for ``query``."""
        if not query or not query.strip():
            return SearchResponse(
                query=query or "",
                results=[],
                error="Empty search query.",
                provider=self.name,
            )

        params = urllib.parse.urlencode({"q": query.strip()})
        url = f"{self.BASE_URL}?{params}"
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml",
        }

        try:
            request = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as error:
            return SearchResponse(
                query=query,
                results=[],
                error=f"Search HTTP error {error.code}: {error.reason}",
                provider=self.name,
            )
        except urllib.error.URLError as error:
            return SearchResponse(
                query=query,
                results=[],
                error=f"Search endpoint unreachable: {error.reason}",
                provider=self.name,
            )
        except socket.timeout as error:
            return SearchResponse(
                query=query,
                results=[],
                error=f"Search timed out after {self._timeout}s: {error}",
                provider=self.name,
            )
        except Exception as error:  # pragma: no cover - defensive
            return SearchResponse(
                query=query,
                results=[],
                error=f"Search failed: {error}",
                provider=self.name,
            )

        results = self._parse_results(body, max_results)
        return SearchResponse(
            query=query,
            results=results,
            total_results=len(results),
            provider=self.name,
        )

    # -- parsing -----------------------------------------------------------

    @staticmethod
    def _parse_results(html_body: str, max_results: int) -> List[SearchResult]:
        """Parse DuckDuckGo HTML results.

        Results are anchored on the ``result__a`` links, whose ``href``
        carries the (possibly ``uddg=``-redirected) target URL. Matching the
        full anchor keeps the URL available regardless of how deeply the
        result is nested in the surrounding markup, and the snippet is read
        from the ``result__snippet`` element that follows each title.
        """
        results: List[SearchResult] = []
        if not html_body:
            return results

        anchor_re = re.compile(
            r'<a\b[^>]*class="[^"]*result__a[^"]*"[^>]*>.*?</a>',
            re.DOTALL | re.IGNORECASE,
        )
        href_re = re.compile(r'href="([^"]+)"', re.IGNORECASE)
        snippet_re = re.compile(
            r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div)>',
            re.DOTALL | re.IGNORECASE,
        )

        anchors = list(anchor_re.finditer(html_body))
        for index, anchor in enumerate(anchors[:max_results]):
            tag = anchor.group(0)
            href_match = href_re.search(tag)
            if href_match is None:
                continue
            url = _decode_duckduckgo_url(href_match.group(1))
            title = _extract_text(tag)
            if not url or not title:
                continue

            end = (
                anchors[index + 1].start()
                if index + 1 < len(anchors)
                else len(html_body)
            )
            segment = html_body[anchor.end():end]
            snippet_match = snippet_re.search(segment)
            snippet = _extract_text(snippet_match.group(1)) if snippet_match else ""

            results.append(
                SearchResult(
                    title=title.strip(),
                    url=url,
                    snippet=snippet.strip()[:300],
                    source=_domain_from_url(url),
                )
            )

        return results


def _extract_text(fragment: str) -> str:
    """Extract readable text from an HTML fragment."""
    if not fragment:
        return ""
    # Remove script/style content.
    fragment = re.sub(r"<script[^>]*>.*?</script>", "", fragment, flags=re.DOTALL | re.IGNORECASE)
    fragment = re.sub(r"<style[^>]*>.*?</style>", "", fragment, flags=re.DOTALL | re.IGNORECASE)
    # Remove HTML tags.
    text = re.sub(r"<[^>]+>", " ", fragment)
    # Decode HTML entities.
    text = html.unescape(text)
    # Collapse whitespace.
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _decode_duckduckgo_url(url: str) -> str:
    """Decode DuckDuckGo redirect URLs (uddg= parameter)."""
    if not url:
        return url
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    if "uddg" in qs:
        return qs["uddg"][0]
    return url


def _domain_from_url(url: str) -> str:
    """Extract the domain from a URL."""
    try:
        parsed = urllib.parse.urlparse(url)
        return parsed.netloc.lower()
    except Exception:
        return ""
