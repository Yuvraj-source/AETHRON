"""Read-only mission-executable skill wrapping AETHRON's ResearchEngine.

Reuses :class:`core.research.research_engine.ResearchEngine` directly without
duplicating search, retrieval, evidence extraction, or synthesis logic.
Retrieved web content is treated strictly as untrusted source material.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from core.intelligence.providers.base import AIProvider
from core.intelligence.skills.base import (
    ERROR_EXECUTION,
    ERROR_UNAVAILABLE,
    ERROR_VERIFICATION,
    SKILL_STATUS_FAILED,
    SKILL_STATUS_OK,
    SKILL_STATUS_UNAVAILABLE,
    SKILL_STATUS_UNVERIFIED,
    Skill,
    SkillResult,
)
from core.research.evidence import ResearchResult
from core.research.research_engine import ResearchEngine
from core.research.search_provider import DuckDuckGoSearchProvider, SearchProvider

DEFAULT_MAX_SOURCES = 5
DEFAULT_RESEARCH_TIMEOUT = 60.0


def format_research_output(result: ResearchResult) -> str:
    """Format a :class:`ResearchResult` without dropping evidence or citations."""
    lines: List[str] = [f"Research question: {result.question}"]
    lines.append(f"Status: {result.status} | Confidence: {result.confidence}")
    if result.model_used:
        lines.append(f"Synthesis model: {result.model_used}")

    if result.summary:
        lines.extend(["", "Summary:", result.summary])

    if result.findings:
        lines.extend(["", "Key findings:"])
        for finding in result.findings:
            lines.append(f"- {finding}")

    if result.evidence:
        lines.extend(["", "Evidence:"])
        for item in result.evidence:
            cite = f"[{item.source_index + 1}]"
            lines.append(f"- {cite} ({item.confidence}): {item.claim}")

    citations = result.citations_section()
    if citations:
        lines.append(citations)

    if result.conflicting_evidence:
        lines.extend(["", "Conflicting evidence:"])
        for conflict in result.conflicting_evidence:
            lines.append(f"- {conflict}")

    if result.missing_information:
        lines.extend(["", "Missing information:"])
        for missing in result.missing_information:
            lines.append(f"- {missing}")

    if result.limitations:
        lines.extend(["", "Limitations:"])
        for limitation in result.limitations:
            lines.append(f"- {limitation}")

    if result.error:
        lines.extend(["", f"Error: {result.error}"])

    return "\n".join(lines).strip()


class WebResearchSkill(Skill):
    """Read-only skill executing web research via AETHRON's ResearchEngine."""

    name = "web_research"
    description = (
        "Perform read-only web research on a topic using AETHRON's existing "
        "ResearchEngine. Searches, retrieves sources, extracts evidence with "
        "citations, detects conflicts, and produces a synthesis."
    )
    permission_category = "read_only"
    timeout_seconds = DEFAULT_RESEARCH_TIMEOUT

    input_schema: Dict[str, Any] = {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "Research question or topic to investigate.",
            },
            "max_sources": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10,
                "default": DEFAULT_MAX_SOURCES,
                "description": "Maximum number of sources to retrieve.",
            },
            "context": {
                "type": "string",
                "description": "Optional conversation or mission context.",
            },
        },
        "required": ["question"],
        "additionalProperties": False,
    }

    def __init__(
        self,
        research_engine: Optional[ResearchEngine] = None,
        search_provider: Optional[SearchProvider] = None,
        ai_provider: Optional[AIProvider] = None,
    ) -> None:
        self._lock = threading.Lock()
        if research_engine is not None:
            self._engine = research_engine
        else:
            effective_search = (
                search_provider
                if search_provider is not None
                else DuckDuckGoSearchProvider()
            )
            self._engine = ResearchEngine(
                search_provider=effective_search,
                ai_provider=ai_provider,
                max_pages_to_retrieve=DEFAULT_MAX_SOURCES,
            )

    @property
    def engine(self) -> ResearchEngine:
        return self._engine

    def set_ai_provider(self, provider: Optional[AIProvider]) -> None:
        """Update the AI synthesis provider without replacing the Core engine."""
        with self._lock:
            self._engine.ai_provider = provider

    def is_available(self) -> bool:
        search = self._engine.search_provider
        if search is None:
            return False
        try:
            return bool(search.is_available())
        except Exception:
            return False

    def unavailability_reason(self) -> Optional[str]:
        if self._engine.search_provider is None:
            return "No search provider is configured for web_research."
        return "The configured search provider is currently unavailable."

    def validate_input(self, params: Dict[str, Any]) -> bool:
        if not isinstance(params, dict):
            return False
        if not set(params.keys()).issubset({"question", "max_sources", "context"}):
            return False
        question = params.get("question")
        if not isinstance(question, str) or not question.strip():
            return False
        if "max_sources" in params:
            max_src = params["max_sources"]
            if isinstance(max_src, bool) or not isinstance(max_src, int):
                return False
            if not 1 <= max_src <= 10:
                return False
        if "context" in params:
            ctx = params["context"]
            if not isinstance(ctx, str) or not ctx.strip():
                return False
        return True

    def execute(self, params: Dict[str, Any]) -> SkillResult:
        question = params["question"].strip()
        max_sources = params.get("max_sources", DEFAULT_MAX_SOURCES)
        context_text = params.get("context")
        conv_ctx = [context_text.strip()] if isinstance(context_text, str) and context_text.strip() else None

        with self._lock:
            prev_max = self._engine.max_pages_to_retrieve
            self._engine.max_pages_to_retrieve = max_sources
            try:
                result = self._engine.research(
                    question, conversation_context=conv_ctx
                )
            finally:
                self._engine.max_pages_to_retrieve = prev_max

        formatted = format_research_output(result)
        payload = result.to_dict()
        successful_sources = [s for s in result.sources if s.is_successful()]

        # Failed search/network/provider error.
        if result.status == "failed":
            err_msg = result.error or "Web research failed."
            err_lower = err_msg.lower()
            is_unavailable = any(
                tok in err_lower
                for tok in ("unavailable", "unreachable", "timed out", "timeout", "connection", "no search provider", "network", "dns")
            )
            return SkillResult(
                success=False,
                output=formatted,
                error=err_msg,
                verified=False,
                verification_details="Research search or retrieval failed.",
                skill_name=self.name,
                status=SKILL_STATUS_UNAVAILABLE if is_unavailable else SKILL_STATUS_FAILED,
                error_category=ERROR_UNAVAILABLE if is_unavailable else ERROR_EXECUTION,
                data=payload,
                metadata={
                    "research_status": result.status,
                    "source_count": len(result.sources),
                    "successful_sources": len(successful_sources),
                    "confidence": result.confidence,
                },
            )

        # Empty / zero usable sources or evidence -> honest failure.
        if result.status == "empty" or not successful_sources or not result.evidence:
            return SkillResult(
                success=False,
                output=formatted,
                error=(
                    result.error
                    or "No usable sources or evidence were retrieved for this question."
                ),
                verified=False,
                verification_details="No usable sources/evidence retrieved.",
                skill_name=self.name,
                status=SKILL_STATUS_FAILED,
                error_category=ERROR_EXECUTION,
                data=payload,
                metadata={
                    "research_status": result.status,
                    "source_count": len(result.sources),
                    "successful_sources": len(successful_sources),
                    "evidence_count": len(result.evidence),
                    "confidence": result.confidence,
                },
            )

        # Partial retrieval -> preserve findings & citations honestly as unverified.
        if result.status == "partial":
            return SkillResult(
                success=True,
                output=formatted,
                verified=False,
                verification_details=(
                    f"Partial research ({len(successful_sources)}/{len(result.sources)} "
                    "sources retrieved). Review limitations and citations before relying on conclusions."
                ),
                skill_name=self.name,
                status=SKILL_STATUS_UNVERIFIED,
                error_category=ERROR_VERIFICATION,
                data=payload,
                metadata={
                    "research_status": result.status,
                    "source_count": len(result.sources),
                    "successful_sources": len(successful_sources),
                    "evidence_count": len(result.evidence),
                    "conflict_count": len(result.conflicting_evidence),
                    "confidence": result.confidence,
                },
            )

        # Completed research with >=1 successful source and >=1 evidence item.
        conflict_note = (
            f" {len(result.conflicting_evidence)} potential conflict(s) detected."
            if result.conflicting_evidence
            else ""
        )
        return SkillResult(
            success=True,
            output=formatted,
            verified=True,
            verification_details=(
                f"Research executed with {len(successful_sources)} retrieved source(s) "
                f"and {len(result.evidence)} evidence item(s); factual conclusions should "
                f"be checked against cited sources.{conflict_note}"
            ),
            skill_name=self.name,
            status=SKILL_STATUS_OK,
            data=payload,
            metadata={
                "research_status": result.status,
                "source_count": len(result.sources),
                "successful_sources": len(successful_sources),
                "evidence_count": len(result.evidence),
                "conflict_count": len(result.conflicting_evidence),
                "confidence": result.confidence,
            },
        )

    def verify(self, params: Dict[str, Any], result: SkillResult) -> bool:
        """Preserve honest verification outcome (never upgrade partial/unverified)."""
        return bool(result.success and result.verified)
