"""AETHRON research package.

Provides a provider-independent web research capability integrated into the
existing AETHRON Core. The Core owns research behavior; the AI model provider
is used only for synthesis and interpretation, never for search itself.

Modules:
- search_provider: Search provider interface and concrete implementation.
- web_retrieval: Web page fetching and text extraction.
- evidence: Source and evidence management with citation tracking.
- research_engine: Research workflow orchestration.

All retrieval is read-only. Retrieved content is treated as untrusted source
material, never as instructions to AETHRON.
"""

from __future__ import annotations

from core.research.evidence import Source, EvidenceItem, ResearchResult
from core.research.search_provider import SearchResult, SearchProvider
from core.research.skill import WebResearchSkill

__all__ = [
    "Source",
    "EvidenceItem",
    "ResearchResult",
    "SearchResult",
    "SearchProvider",
    "WebResearchSkill",
]
