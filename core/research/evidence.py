"""Evidence and source management for AETHRON research.

Tracks which source supports each finding, evaluates source quality, and
handles conflicting or weak evidence. Avoids inventing sources, quotations,
or citations.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, List, Optional


@dataclass
class Source:
    """A single research source with metadata."""
    url: str
    title: str
    domain: str
    retrieved_at: str
    status_code: int
    snippet: str = ""
    full_text: str = ""
    truncated: bool = False
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "domain": self.domain,
            "retrieved_at": self.retrieved_at,
            "status_code": self.status_code,
            "snippet": self.snippet,
            "truncated": self.truncated,
            "error": self.error,
        }

    def is_successful(self) -> bool:
        return self.status_code == 200 and bool(self.full_text or self.snippet) and not self.error

    def relevance_score(self, query_terms: set) -> float:
        """Simple relevance score based on query term overlap in title + text."""
        if not query_terms:
            return 0.0
        text = f"{self.title} {self.snippet} {self.full_text}".lower()
        tokens = set(re.findall(r"[a-z0-9]+", text))
        if not tokens:
            return 0.0
        overlap = len(query_terms & tokens)
        return overlap / max(len(query_terms), 1)


@dataclass
class EvidenceItem:
    """A piece of evidence linked to a supporting source."""
    claim: str
    """The factual claim or finding."""
    source_index: int
    """Index into the sources list (0-based)."""
    confidence: str
    """Qualitative confidence: high, medium, low, uncertain."""
    supports: str = ""
    """What this evidence supports (e.g. 'finding_1')."""
    quoted_text: str = ""
    """Verbatim excerpt from the source (not invented)."""


@dataclass
class ResearchResult:
    """Structured result of a research workflow."""
    question: str
    summary: str = ""
    """Synthesized answer based on evidence."""
    findings: List[str] = field(default_factory=list)
    """Key findings, each optionally tagged with source indices."""
    evidence: List[EvidenceItem] = field(default_factory=list)
    """Evidence items linked to sources."""
    sources: List[Source] = field(default_factory=list)
    """All sources consulted."""
    conflicting_evidence: List[str] = field(default_factory=list)
    """Descriptions of conflicting findings."""
    missing_information: List[str] = field(default_factory=list)
    """Information that could not be established."""
    limitations: List[str] = field(default_factory=list)
    """Research limitations (e.g. stale sources, paywalls)."""
    confidence: str = "uncertain"
    """Overall evidence quality: high, medium, low, uncertain."""
    status: str = "completed"
    """completed, partial, failed, empty."""
    error: Optional[str] = None
    model_used: Optional[str] = None
    """Provider used for synthesis, if any."""

    def source_citation(self, index: int) -> str:
        """Return a citation string for a source index."""
        if 0 <= index < len(self.sources):
            src = self.sources[index]
            return f"[{index + 1}] {src.title} ({src.url})"
        return f"[{index + 1}] Unknown source"

    def citations_section(self) -> str:
        """Return a formatted sources section."""
        if not self.sources:
            return ""
        lines = ["\nSources:"]
        for i, src in enumerate(self.sources):
            status = "OK" if src.is_successful() else f"error ({src.error})"
            lines.append(
                f"[{i + 1}] {src.title} — {src.url} [{status}]"
            )
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "summary": self.summary,
            "findings": self.findings,
            "evidence": [
                {
                    "claim": e.claim,
                    "source_index": e.source_index,
                    "confidence": e.confidence,
                    "supports": e.supports,
                    "quoted_text": e.quoted_text,
                }
                for e in self.evidence
            ],
            "sources": [s.to_dict() for s in self.sources],
            "conflicting_evidence": self.conflicting_evidence,
            "missing_information": self.missing_information,
            "limitations": self.limitations,
            "confidence": self.confidence,
            "status": self.status,
            "error": self.error,
            "model_used": self.model_used,
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def evaluate_source_quality(
    source: Source,
    query: str,
    is_primary: bool = False,
    is_recent: bool = False,
) -> str:
    """Evaluate source quality qualitatively.

    Returns one of: "high", "medium", "low", "unreliable".
    """
    if not source.is_successful():
        return "unreliable"

    score = 0.0
    # Success base.
    score += 1.0
    # Primary source bonus.
    if is_primary:
        score += 1.0
    # Recency bonus.
    if is_recent:
        score += 1.0
    # Relevance.
    query_terms = set(re.findall(r"[a-z0-9]+", query.lower()))
    relevance = source.relevance_score(query_terms)
    score += relevance

    if score >= 3.5:
        return "high"
    if score >= 2.5:
        return "medium"
    if score >= 1.5:
        return "low"
    return "unreliable"


def find_conflicts(evidence_items: List[EvidenceItem], sources: List[Source]) -> List[str]:
    """Detect potential conflicts between evidence items.

    This is a heuristic check: evidence items with opposing keywords about
    the same topic are flagged. Word variations (e.g. increasing/increase)
    are handled by checking word stems.
    """
    conflicts: List[str] = []
    # Opposing word pairs with their common variations.
    opposing_pairs = [
        ({"increase", "increasing", "increased", "rise", "rising", "higher"},
         {"decrease", "decreasing", "decreased", "fall", "falling", "lower"}),
        ({"better", "best", "improved", "effective", "effective"},
         {"worse", "worst", "declined", "ineffective", "ineffective"}),
        ({"safe", "safety", "secured"},
         {"unsafe", "dangerous", "risky", "unsecure"}),
        ({"yes", "confirmed", "true", "valid"},
         {"no", "unconfirmed", "false", "invalid"}),
    ]

    def _has_word(text: str, word_set: set) -> bool:
        text_lower = text.lower()
        return any(w in text_lower for w in word_set)

    for i in range(len(evidence_items)):
        for j in range(i + 1, len(evidence_items)):
            e1 = evidence_items[i]
            e2 = evidence_items[j]
            c1 = e1.claim.lower()
            c2 = e2.claim.lower()
            for pos_set, neg_set in opposing_pairs:
                if _has_word(c1, pos_set) and _has_word(c2, neg_set):
                    conflicts.append(
                        f"Source {e1.source_index + 1} suggests a positive trend while "
                        f"source {e2.source_index + 1} suggests a negative trend."
                    )
                    break
                if _has_word(c1, neg_set) and _has_word(c2, pos_set):
                    conflicts.append(
                        f"Source {e1.source_index + 1} suggests a negative trend while "
                        f"source {e2.source_index + 1} suggests a positive trend."
                    )
                    break
    return conflicts
