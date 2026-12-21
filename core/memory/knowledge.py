"""Structured memory intelligence, ranking, deduplication, and extraction.

Builds on top of :mod:`core.memory.memory_store` without introducing heavy
external dependencies or replacing SQLite persistence. Provides:

- :class:`MemoryRecord` — canonical structured view of a stored memory.
- :class:`EmbeddingProvider` — optional adapter interface for embeddings.
- :class:`LexicalTFIDFEmbedder` — lightweight offline vector similarity
  using token + character n-gram weights (zero external downloads).
- :func:`retrieve_ranked_memories` — transparent multi-signal retrieval with
  project isolation, category normalization, recency, importance, and
  confidence weighting.
- :func:`analyze_memory_candidate` — duplicate, near-duplicate, update, and
  contradiction detection.
- :func:`store_memory_with_maintenance` — safe persistence that preserves
  historical context when superseding facts and flags ambiguous conflicts.
- :func:`extract_memories_with_provider` — provider-independent, validated
  fact extraction that never blocks conversation or persists secrets.
"""

from __future__ import annotations

import json
import math
import re
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.memory import memory_store
from core.memory.memory_store import (
    MEMORY_CATEGORIES,
    STOP_WORDS,
    contains_sensitive_secret,
    normalize_category,
)

# Minimum relevance score required for a memory to be included in retrieval.
DEFAULT_MIN_RELEVANCE = 1.0


@dataclass
class MemoryRecord:
    """Canonical structured memory representation."""

    content: str
    category: str = "general"
    importance: int = 3
    confidence: float = 0.8
    source: str = "conversation"
    project: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    supersedes_id: Optional[int] = None
    conflict_status: str = "none"
    is_active: bool = True
    id: Optional[int] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "category": normalize_category(self.category),
            "content": self.content,
            "importance": max(1, min(int(self.importance), 5)),
            "confidence": max(0.0, min(float(self.confidence), 1.0)),
            "source": self.source,
            "project": self.project,
            "tags": list(self.tags),
            "supersedes_id": self.supersedes_id,
            "conflict_status": self.conflict_status,
            "is_active": 1 if self.is_active else 0,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MemoryRecord":
        raw_tags = data.get("tags") or []
        if isinstance(raw_tags, str):
            try:
                parsed = json.loads(raw_tags)
                raw_tags = parsed if isinstance(parsed, list) else []
            except (ValueError, TypeError):
                raw_tags = []
        return cls(
            id=data.get("id"),
            category=normalize_category(data.get("category", "general")),
            content=str(data.get("content", "")).strip(),
            importance=max(1, min(int(data.get("importance", 3)), 5)),
            confidence=max(0.0, min(float(data.get("confidence", 0.8)), 1.0)),
            source=str(data.get("source", "conversation")),
            project=data.get("project"),
            tags=list(raw_tags),
            supersedes_id=data.get("supersedes_id"),
            conflict_status=str(data.get("conflict_status") or "none"),
            is_active=bool(data.get("is_active", 1)),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
        )


# ---------------------------------------------------------------------------
# Tokenization & normalization helpers
# ---------------------------------------------------------------------------

def _normalise(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _tokens(text: str) -> set[str]:
    return {
        word for word in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(word) > 2 and word not in STOP_WORDS
    }


def _ngram_features(text: str) -> Counter[str]:
    """Build lightweight token + character 3-gram features for offline similarity."""
    norm = _normalise(text)
    if not norm:
        return Counter()
    features: Counter[str] = Counter()
    for word in norm.split():
        if len(word) > 2 and word not in STOP_WORDS:
            features[f"w:{word}"] += 2.0
            if len(word) >= 4:
                for i in range(len(word) - 2):
                    features[f"c:{word[i:i+3]}"] += 0.35
    return features


def _sparse_cosine(a: Dict[str, float], b: Dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _dense_cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


# ---------------------------------------------------------------------------
# Embedding adapter interface
# ---------------------------------------------------------------------------

class EmbeddingProvider:
    """Optional embedding provider interface for semantic similarity."""

    name: str = "base"

    def is_available(self) -> bool:
        return False

    def embed(self, text: str) -> Optional[List[float]]:
        return None


class OllamaEmbeddingProvider(EmbeddingProvider):
    """Opt-in local Ollama embedding adapter.

    Gracefully returns ``None`` if Ollama or the configured embedding model
    is unavailable, allowing deterministic lexical fallback.
    """

    name: str = "ollama_embeddings"

    def __init__(
        self,
        model: str = "nomic-embed-text",
        base_url: str = "http://127.0.0.1:11434/api/embeddings",
        timeout: int = 10,
    ) -> None:
        self.model = model
        self.base_url = base_url
        self.timeout = timeout

    def is_available(self) -> bool:
        tags_url = self.base_url.rsplit("/api/embeddings", 1)[0] + "/api/tags"
        try:
            req = urllib.request.Request(tags_url, method="GET")
            with urllib.request.urlopen(req, timeout=3) as resp:
                if resp.status != 200:
                    return False
                payload = json.loads(resp.read().decode("utf-8"))
                models = [m.get("name", "") for m in payload.get("models", [])]
                return any(self.model in name for name in models)
        except Exception:
            return False

    def embed(self, text: str) -> Optional[List[float]]:
        if not text or not text.strip():
            return None
        try:
            body = json.dumps({"model": self.model, "prompt": text}).encode("utf-8")
            req = urllib.request.Request(
                self.base_url,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                vec = data.get("embedding")
                if isinstance(vec, list) and vec:
                    return [float(x) for x in vec]
        except Exception:
            return None
        return None


def _recency_bonus(timestamp: Optional[str]) -> float:
    """Return a gentle recency bonus in [0.0, 0.8]."""
    if not timestamp or not isinstance(timestamp, str):
        return 0.0
    try:
        ts = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        age_days = max(0.0, (datetime.now(timezone.utc) - ts).total_seconds() / 86400.0)
        return round(0.8 / (1.0 + age_days / 30.0), 4)
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# Transparent multi-signal memory retrieval & ranking
# ---------------------------------------------------------------------------

def retrieve_ranked_memories(
    query: str,
    memories: Sequence[Dict[str, Any]],
    limit: int = 5,
    project: Optional[str] = None,
    embedding_provider: Optional[EmbeddingProvider] = None,
    include_conflicts: bool = False,
    min_score: float = DEFAULT_MIN_RELEVANCE,
    isolate_project: bool = True,
) -> List[Dict[str, Any]]:
    """Rank and filter ``memories`` for relevance to ``query``.

    Scoring signals:
    - Lexical token overlap & exact phrase match
    - Normalized category / tag match
    - Sparse token + character n-gram cosine similarity (offline semantic proxy)
    - Optional dense vector cosine similarity when ``embedding_provider`` is available
    - Project boost (and exclusion of unrelated projects when ``project`` is set)
    - Importance (1..5), confidence (0..1), and recency bonus
    """
    if not isinstance(query, str) or not query.strip() or not memories:
        return []

    limit = max(1, min(int(limit), 50))
    query_norm = _normalise(query)
    query_tokens = _tokens(query)
    query_ngram = _ngram_features(query)
    norm_project = project.strip().lower() if isinstance(project, str) and project.strip() else None

    use_dense = False
    query_vec: Optional[List[float]] = None
    if embedding_provider is not None:
        try:
            if embedding_provider.is_available():
                query_vec = embedding_provider.embed(query)
                use_dense = query_vec is not None
        except Exception:
            query_vec = None
            use_dense = False

    retrieval_mode = "semantic+lexical" if use_dense else "lexical+ngram"
    scored: List[Tuple[float, int, Dict[str, Any]]] = []

    for raw in memories:
        if not isinstance(raw, dict):
            continue
        if not include_conflicts and not raw.get("is_active", 1):
            continue
        if raw.get("conflict_status") == "superseded" and not include_conflicts:
            continue

        mem_project = raw.get("project")
        mem_project_norm = mem_project.strip().lower() if isinstance(mem_project, str) and mem_project.strip() else None

        # Project isolation: when querying inside a project, exclude memories
        # explicitly belonging to a different project.
        if norm_project and isolate_project and mem_project_norm and mem_project_norm != norm_project:
            continue

        content = str(raw.get("content") or "")
        if not content.strip():
            continue
        category = normalize_category(raw.get("category", "general"))
        tags = raw.get("tags") or []
        if isinstance(tags, str):
            try:
                parsed = json.loads(tags)
                tags = parsed if isinstance(parsed, list) else []
            except (ValueError, TypeError):
                tags = []

        content_norm = _normalise(content)
        content_tokens = _tokens(content)
        cat_tokens = _tokens(category)
        tag_tokens = _tokens(" ".join(str(t) for t in tags))

        overlap = len(query_tokens & content_tokens)
        cat_overlap = len(query_tokens & cat_tokens)
        tag_overlap = len(query_tokens & tag_tokens)
        phrase_hit = 1.0 if (len(query_norm) >= 4 and query_norm in content_norm) else 0.0

        ngram_sim = _sparse_cosine(query_ngram, _ngram_features(content))
        dense_sim = 0.0
        if use_dense and query_vec is not None:
            try:
                mem_vec = embedding_provider.embed(content)
                if mem_vec is not None:
                    dense_sim = _dense_cosine(query_vec, mem_vec)
            except Exception:
                dense_sim = 0.0

        # Require genuine topical relevance so unrelated memories never leak in.
        has_relevance = (
            overlap > 0
            or cat_overlap > 0
            or tag_overlap > 0
            or phrase_hit > 0
            or ngram_sim >= 0.25
            or dense_sim >= 0.45
            or (norm_project and mem_project_norm == norm_project and not query_tokens)
        )
        if not has_relevance:
            continue

        importance = max(1, min(int(raw.get("importance", 3)), 5))
        confidence = max(0.0, min(float(raw.get("confidence", 0.8)), 1.0))
        recency = _recency_bonus(raw.get("updated_at") or raw.get("created_at"))
        project_boost = 2.0 if (norm_project and mem_project_norm == norm_project) else 0.0

        lexical_score = overlap * 2.0 + cat_overlap * 2.5 + tag_overlap * 2.0 + phrase_hit * 4.0
        similarity_score = ngram_sim * 3.0 + (dense_sim * 4.0 if use_dense else 0.0)
        quality_score = (importance * 0.25) + (confidence * 0.6) + recency

        total = lexical_score + similarity_score + project_boost + quality_score
        if total < min_score:
            continue

        enriched = dict(raw)
        enriched["category"] = category
        enriched["_score"] = round(total, 4)
        enriched["_retrieval_mode"] = retrieval_mode
        enriched["_score_detail"] = {
            "lexical": round(lexical_score, 3),
            "similarity": round(similarity_score, 3),
            "project": round(project_boost, 3),
            "quality": round(quality_score, 3),
        }
        scored.append((total, int(raw.get("id") or 0), enriched))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:limit]]


# ---------------------------------------------------------------------------
# Deduplication & contradiction detection
# ---------------------------------------------------------------------------

_SUBJECT_VALUE_PATTERNS = (
    re.compile(r"^(?:user(?:'s)?\s+|my\s+)?(preferred\s+[a-z][a-z0-9_\s]{1,25}?)\s+(?:is|are|=)\s+(.+)$", re.IGNORECASE),
    re.compile(r"^(?:user(?:'s)?\s+|my\s+)?(default\s+[a-z][a-z0-9_\s]{1,25}?)\s+(?:is|are|=)\s+(.+)$", re.IGNORECASE),
    re.compile(r"^(?:user\s+)?(prefers?)\s+(.+)$", re.IGNORECASE),
    re.compile(r"^(?:user\s+)?(uses?)\s+(.+)$", re.IGNORECASE),
    re.compile(r"^(?:user(?:'s)?\s+|my\s+)?(favorite\s+[a-z][a-z0-9_\s]{1,25}?)\s+(?:is|are|=)\s+(.+)$", re.IGNORECASE),
    re.compile(r"^(?:user(?:'s)?\s+|my\s+)?([a-z][a-z0-9_\s]{1,25}?)\s+(?:is|are)\s+(.+)$", re.IGNORECASE),
)

_NEGATION_WORDS = {"not", "never", "no", "dont", "doesn", "stopped", "dropped", "removed"}


def _extract_subject_value(text: str) -> Optional[Tuple[str, str]]:
    cleaned = re.sub(r"[.!?]+$", "", (text or "").strip())
    for pat in _SUBJECT_VALUE_PATTERNS:
        m = pat.match(cleaned)
        if m:
            subj = _normalise(m.group(1))
            val = _normalise(m.group(2))
            if subj and val and len(subj.split()) <= 5:
                return subj, val
    return None


def analyze_memory_candidate(
    content: str,
    existing_memories: Sequence[Dict[str, Any]],
    category: str = "general",
    project: Optional[str] = None,
    confidence: float = 0.8,
) -> Dict[str, Any]:
    """Classify a candidate memory against existing memories.

    Returns a dict with ``action`` in:
    - ``"insert"``: novel memory, safe to save.
    - ``"duplicate"``: exact duplicate already stored.
    - ``"near_duplicate"``: closely overlaps existing memory (safe to refine).
    - ``"supersede"``: clear update/correction to the same subject.
    - ``"conflict"``: ambiguous contradiction requiring review.
    """
    cand_norm = _normalise(content)
    cand_tokens = _tokens(content)
    cand_ngram = _ngram_features(content)
    cand_sv = _extract_subject_value(content)
    cand_neg = bool(set(cand_norm.split()) & _NEGATION_WORDS)
    cand_proj = (project or "").strip().lower() or None

    for mem in existing_memories:
        if not mem.get("is_active", 1):
            continue
        mem_content = str(mem.get("content") or "")
        mem_norm = _normalise(mem_content)
        mem_proj = (mem.get("project") or "").strip().lower() or None
        if cand_proj and mem_proj and cand_proj != mem_proj:
            continue

        # 1. Exact duplicate.
        if cand_norm and cand_norm == mem_norm:
            return {"action": "duplicate", "target": mem, "reason": "exact_match"}

        # 2. Subject/value comparison for updates and contradictions.
        mem_sv = _extract_subject_value(mem_content)
        if cand_sv and mem_sv and cand_sv[0] == mem_sv[0] and cand_sv[1] != mem_sv[1]:
            existing_conf = float(mem.get("confidence", 0.8))
            if confidence >= existing_conf:
                return {
                    "action": "supersede",
                    "target": mem,
                    "reason": f"subject_update:{cand_sv[0]}",
                }
            return {
                "action": "conflict",
                "target": mem,
                "reason": f"ambiguous_conflict:{cand_sv[0]}",
            }

        # 3. Lexical / n-gram similarity for near-duplicates and polarity flips.
        mem_tokens = _tokens(mem_content)
        union = cand_tokens | mem_tokens
        jaccard = (len(cand_tokens & mem_tokens) / len(union)) if union else 0.0
        cos = _sparse_cosine(cand_ngram, _ngram_features(mem_content))
        mem_neg = bool(set(mem_norm.split()) & _NEGATION_WORDS)

        if (jaccard >= 0.72 or cos >= 0.86) and cand_tokens:
            if cand_neg != mem_neg:
                return {
                    "action": "conflict",
                    "target": mem,
                    "reason": "polarity_conflict",
                }
            return {
                "action": "near_duplicate",
                "target": mem,
                "reason": f"high_similarity:{max(jaccard, cos):.2f}",
            }

    return {"action": "insert", "target": None, "reason": "novel"}


def store_memory_with_maintenance(
    content: str,
    category: str = "general",
    importance: int = 3,
    source: str = "conversation",
    confidence: float = 0.8,
    project: Optional[str] = None,
    tags: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Persist a memory with secret filtering, deduplication, and conflict handling."""
    if not isinstance(content, str) or not content.strip():
        return {"status": "rejected", "reason": "empty_content"}

    content = content.strip()
    if len(content) > 500:
        return {"status": "rejected", "reason": "too_long"}

    if contains_sensitive_secret(content):
        return {"status": "rejected", "reason": "sensitive_secret_detected"}

    norm_cat = normalize_category(category)
    existing = memory_store.get_memories(limit=500, include_inactive=False)
    analysis = analyze_memory_candidate(
        content,
        existing,
        category=norm_cat,
        project=project,
        confidence=confidence,
    )
    action = analysis["action"]
    target = analysis["target"]

    if action == "duplicate":
        return {"status": "duplicate", "memory_id": target["id"], "reason": analysis["reason"]}

    if action == "near_duplicate":
        # Refine existing record only if new content is richer or higher confidence.
        new_conf = max(0.0, min(float(confidence), 1.0))
        if len(content) > len(target["content"]) or new_conf > float(target.get("confidence", 0.8)):
            memory_store.update_memory(
                target["id"],
                content=content,
                category=norm_cat,
                importance=max(int(importance), int(target.get("importance", 3))),
                confidence=max(new_conf, float(target.get("confidence", 0.8))),
                project=project if project is not None else target.get("project"),
                tags=tags if tags is not None else target.get("tags"),
            )
            return {"status": "updated", "memory_id": target["id"], "reason": analysis["reason"]}
        return {"status": "duplicate", "memory_id": target["id"], "reason": analysis["reason"]}

    if action == "supersede":
        memory_store.archive_memory(target["id"], conflict_status="superseded")
        saved = memory_store.save_memory(
            content,
            category=norm_cat,
            importance=importance,
            source=source,
            confidence=confidence,
            project=project if project is not None else target.get("project"),
            tags=tags if tags is not None else target.get("tags"),
            supersedes_id=target["id"],
            conflict_status="none",
        )
        return {
            "status": "superseded" if saved else "rejected",
            "superseded_id": target["id"],
            "reason": analysis["reason"],
        }

    if action == "conflict":
        # Preserve both records and mark as conflicting so nothing is silently overwritten.
        memory_store.update_memory(target["id"], conflict_status="conflict")
        saved = memory_store.save_memory(
            content,
            category=norm_cat,
            importance=importance,
            source=source,
            confidence=confidence,
            project=project if project is not None else target.get("project"),
            tags=tags if tags is not None else target.get("tags"),
            supersedes_id=target["id"],
            conflict_status="conflict",
        )
        return {
            "status": "conflict" if saved else "rejected",
            "conflicting_id": target["id"],
            "reason": analysis["reason"],
        }

    saved = memory_store.save_memory(
        content,
        category=norm_cat,
        importance=importance,
        source=source,
        confidence=confidence,
        project=project,
        tags=tags,
    )
    return {"status": "saved" if saved else "duplicate", "reason": analysis["reason"]}


# ---------------------------------------------------------------------------
# Provider-independent memory extraction
# ---------------------------------------------------------------------------

def validate_extracted_memory(item: Any) -> Optional[Dict[str, Any]]:
    """Validate a single provider-extracted memory dictionary."""
    if not isinstance(item, dict):
        return None
    content = item.get("content")
    if not isinstance(content, str):
        return None
    content = content.strip()
    if not content or len(content) > 500 or len(content) < 4:
        return None
    if contains_sensitive_secret(content):
        return None

    category = normalize_category(item.get("category", "general"))
    try:
        importance = max(1, min(int(item.get("importance", 3)), 5))
    except (ValueError, TypeError):
        importance = 3

    try:
        confidence = max(0.0, min(float(item.get("confidence", 0.75)), 1.0))
    except (ValueError, TypeError):
        confidence = 0.75

    project = item.get("project")
    if not isinstance(project, str) or not project.strip():
        project = None
    else:
        project = project.strip()[:80]

    tags = item.get("tags")
    if not isinstance(tags, list):
        tags = []

    return {
        "content": content,
        "category": category,
        "importance": importance,
        "confidence": confidence,
        "project": project,
        "tags": [str(t).strip()[:40] for t in tags if isinstance(t, str) and t.strip()][:8],
    }


def extract_memories_with_provider(
    user_message: str,
    provider: Any,
    source: str = "conversation",
    default_project: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Extract, validate, and persist durable memories via any ``AIProvider``.

    Never raises — provider errors or malformed JSON return ``[]`` cleanly so
    ordinary conversation is never blocked.
    """
    if not isinstance(user_message, str) or not user_message.strip() or provider is None:
        return []

    try:
        from core.intelligence.identity import EXTRACTION_PROMPT
        from core.intelligence.providers.base import AIMessage

        if hasattr(provider, "is_available") and not provider.is_available():
            return []

        response = provider.chat([
            AIMessage(role="system", content=EXTRACTION_PROMPT),
            AIMessage(role="user", content=user_message.strip()),
        ])
        raw = (getattr(response, "content", "") or "").strip()
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            return []
        data = json.loads(match.group(0))
        items = data.get("memories", [])
        if not isinstance(items, list):
            return []
    except Exception:
        return []

    results: List[Dict[str, Any]] = []
    for raw_item in items[:3]:
        validated = validate_extracted_memory(raw_item)
        if validated is None:
            continue
        outcome = store_memory_with_maintenance(
            content=validated["content"],
            category=validated["category"],
            importance=validated["importance"],
            source=source,
            confidence=validated["confidence"],
            project=validated["project"] or default_project,
            tags=validated["tags"],
        )
        results.append({**validated, "maintenance": outcome})
    return results


# ---------------------------------------------------------------------------
# Project knowledge helpers
# ---------------------------------------------------------------------------

def get_project_knowledge(project: str, limit: int = 12) -> List[Dict[str, Any]]:
    """Return active memories scoped specifically to ``project``."""
    if not isinstance(project, str) or not project.strip():
        return []
    return memory_store.get_memories(
        limit=limit,
        include_inactive=False,
        project=project.strip(),
    )


def detect_project_from_text(text: str, known_projects: Sequence[str]) -> Optional[str]:
    """Detect whether ``text`` explicitly references a known project name."""
    if not isinstance(text, str) or not text.strip() or not known_projects:
        return None
    lower = text.lower()
    for proj in sorted(known_projects, key=len, reverse=True):
        if proj and re.search(rf"\b{re.escape(proj.lower())}\b", lower):
            return proj
    return None
