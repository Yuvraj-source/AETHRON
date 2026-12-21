"""Persistent SQLite memory store for AETHRON Core.

Uses additive SQLite migrations so existing memory and conversation records
are always preserved. All new Phase 3.7 metadata fields (confidence, project,
tags, supersedes_id, conflict_status) have safe defaults.
"""

import json
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timezone


BASE_DIR = Path(__file__).resolve().parents[2]
MEMORY_DIR = BASE_DIR / "data"
DB_PATH = MEMORY_DIR / "aethron_memory.db"

MEMORY_CATEGORIES = {
    "general", "personal", "preferences", "career",
    "finance", "health", "projects", "goals",
    "decisions", "workflows", "lessons", "summaries",
    "aethron", "business", "technical",
}

CATEGORY_ALIASES = {
    "project": "projects",
    "preference": "preferences",
    "goal": "goals",
    "decision": "decisions",
    "workflow": "workflows",
    "routine": "workflows",
    "lesson": "lessons",
    "lessons_learned": "lessons",
    "summary": "summaries",
    "conversation_summary": "summaries",
    "knowledge": "technical",
    "professional": "career",
    "user_fact": "personal",
    "fact": "general",
}

CONFLICT_STATUSES = {"none", "superseded", "conflict"}

STOP_WORDS = {
    "about", "what", "when", "where", "which", "would",
    "could", "should", "there", "their", "this", "that",
    "with", "from", "have", "your", "tell", "please",
    "does", "will", "into", "then", "than", "them",
    "they", "were", "been", "being", "some", "more",
    "remember", "the", "and", "for", "you", "are",
    "was", "how", "why", "can", "did", "has", "had",
}

# Deterministic patterns blocking credentials and secrets from memory storage.
_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(
        r"\b(?:api[_\s-]?key|secret[_\s-]?key|access[_\s-]?token|password|passwd|auth[_\s-]?token)\s*[:=]\s*['\"]?[A-Za-z0-9\-._~+/!@#$%^&*]{6,}",
        re.IGNORECASE,
    ),
)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _normalise(text):
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _tokens(text):
    return {
        word for word in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(word) > 2 and word not in STOP_WORDS
    }


def normalize_category(category):
    """Normalize category names and legacy singular aliases."""
    if not isinstance(category, str) or not category.strip():
        return "general"
    cleaned = category.strip().lower()
    cleaned = CATEGORY_ALIASES.get(cleaned, cleaned)
    return cleaned if cleaned in MEMORY_CATEGORIES else "general"


def contains_sensitive_secret(text):
    """Return True if ``text`` appears to contain an API key, token, or password."""
    if not isinstance(text, str) or not text.strip():
        return False
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


def _normalize_tags(tags):
    if not tags:
        return []
    if isinstance(tags, str):
        try:
            parsed = json.loads(tags)
            if isinstance(parsed, list):
                tags = parsed
            else:
                tags = [tags]
        except (ValueError, TypeError):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
    if not isinstance(tags, (list, tuple, set)):
        return []
    cleaned = []
    seen = set()
    for tag in tags:
        if not isinstance(tag, str):
            continue
        t = re.sub(r"\s+", "-", tag.strip().lower())[:40]
        if t and t not in seen:
            seen.add(t)
            cleaned.append(t)
    return cleaned[:12]


def _normalize_project(project):
    if not isinstance(project, str):
        return None
    cleaned = project.strip()
    return cleaned[:80] if cleaned else None


def _row_to_memory(row):
    item = dict(row)
    raw_tags = item.get("tags")
    if isinstance(raw_tags, str) and raw_tags.strip():
        try:
            parsed = json.loads(raw_tags)
            item["tags"] = parsed if isinstance(parsed, list) else []
        except (ValueError, TypeError):
            item["tags"] = []
    else:
        item["tags"] = []
    if item.get("confidence") is None:
        item["confidence"] = 0.8
    if item.get("conflict_status") is None:
        item["conflict_status"] = "none"
    return item


def get_connection():
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row

    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 15000")

    connection.execute("""
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL DEFAULT 'general',
            content TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        )
    """)

    # Additive migration: preserve all existing memory records.
    columns = {
        row["name"]
        for row in connection.execute(
            "PRAGMA table_info(memories)"
        ).fetchall()
    }

    migrations = {
        "importance": "INTEGER NOT NULL DEFAULT 3",
        "source": "TEXT NOT NULL DEFAULT 'conversation'",
        "updated_at": "TEXT",
        "is_active": "INTEGER NOT NULL DEFAULT 1",
        # Phase 3.7 additive structured metadata columns.
        "confidence": "REAL NOT NULL DEFAULT 0.8",
        "project": "TEXT",
        "tags": "TEXT",
        "supersedes_id": "INTEGER",
        "conflict_status": "TEXT NOT NULL DEFAULT 'none'",
    }

    for column, definition in migrations.items():
        if column not in columns:
            connection.execute(
                f"ALTER TABLE memories ADD COLUMN {column} {definition}"
            )

    connection.execute("""
        UPDATE memories
        SET updated_at = created_at
        WHERE updated_at IS NULL
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS conversation_summaries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            start_message_id INTEGER,
            end_message_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_memories_category
        ON memories(category)
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_memories_active
        ON memories(is_active)
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_memories_project
        ON memories(project)
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_memories_conflict
        ON memories(conflict_status)
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_conversations_created
        ON conversations(created_at)
    """)

    connection.commit()
    return connection


def save_message(role, content):
    if not isinstance(content, str) or not content.strip():
        return False

    with get_connection() as connection:
        connection.execute(
            """INSERT INTO conversations (role, content, created_at)
               VALUES (?, ?, ?)""",
            (role.strip(), content.strip(), _now())
        )

    return True


def get_recent_messages(limit=12):
    limit = max(1, min(int(limit), 500))

    with get_connection() as connection:
        rows = connection.execute(
            """SELECT role, content FROM conversations
               ORDER BY id DESC LIMIT ?""",
            (limit,)
        ).fetchall()

    return [
        {"role": row["role"], "content": row["content"]}
        for row in reversed(rows)
    ]


def save_memory(
    content,
    category="general",
    importance=3,
    source="conversation",
    confidence=0.8,
    project=None,
    tags=None,
    supersedes_id=None,
    conflict_status="none",
):
    if not isinstance(content, str):
        return False

    content = content.strip()

    if not content or len(content) > 500:
        return False

    if contains_sensitive_secret(content):
        return False

    category = normalize_category(category)
    importance = max(1, min(int(importance), 5))
    source = (source or "conversation").strip()[:80]
    try:
        confidence = max(0.0, min(float(confidence), 1.0))
    except (ValueError, TypeError):
        confidence = 0.8

    project = _normalize_project(project)
    norm_tags = _normalize_tags(tags)
    tags_json = json.dumps(norm_tags) if norm_tags else None
    conflict_status = (conflict_status or "none").strip().lower()
    if conflict_status not in CONFLICT_STATUSES:
        conflict_status = "none"

    if supersedes_id is not None:
        try:
            supersedes_id = int(supersedes_id)
        except (ValueError, TypeError):
            supersedes_id = None

    now = _now()
    with get_connection() as connection:
        cursor = connection.execute(
            """INSERT OR IGNORE INTO memories
               (category, content, created_at, updated_at,
                importance, source, is_active, confidence,
                project, tags, supersedes_id, conflict_status)
               VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)""",
            (
                category, content, now, now,
                importance, source, confidence,
                project, tags_json, supersedes_id, conflict_status,
            )
        )

        if cursor.rowcount == 0:
            # Reactivate an identical memory if it was archived.
            connection.execute(
                """UPDATE memories
                   SET is_active = 1, updated_at = ?
                   WHERE content = ?""",
                (now, content)
            )

        return cursor.rowcount > 0


def get_memories(limit=30, include_inactive=False, project=None, category=None):
    limit = max(1, min(int(limit), 1000))

    conditions = []
    params = []

    if not include_inactive:
        conditions.append("is_active = 1")

    if project is not None:
        norm_proj = _normalize_project(project)
        if norm_proj:
            conditions.append("LOWER(project) = LOWER(?)")
            params.append(norm_proj)

    if category is not None:
        norm_cat = normalize_category(category)
        # Match both canonical plural and legacy singular aliases read-only.
        alias_set = {norm_cat}
        for alias, target in CATEGORY_ALIASES.items():
            if target == norm_cat:
                alias_set.add(alias)
        placeholders = ",".join("?" for _ in alias_set)
        conditions.append(f"LOWER(category) IN ({placeholders})")
        params.extend(sorted(alias_set))

    query = """
        SELECT id, category, content, importance, source,
               created_at, updated_at, is_active,
               confidence, project, tags, supersedes_id, conflict_status
        FROM memories
    """
    if conditions:
        query += " WHERE " + " AND ".join(conditions)

    query += " ORDER BY importance DESC, id DESC LIMIT ?"
    params.append(limit)

    with get_connection() as connection:
        rows = connection.execute(query, tuple(params)).fetchall()

    return [_row_to_memory(row) for row in rows]


def get_memory(memory_id):
    with get_connection() as connection:
        row = connection.execute(
            """SELECT id, category, content, importance, source,
                      created_at, updated_at, is_active,
                      confidence, project, tags, supersedes_id, conflict_status
               FROM memories WHERE id = ?""",
            (int(memory_id),)
        ).fetchone()

    return _row_to_memory(row) if row else None


def update_memory(
    memory_id,
    content=None,
    category=None,
    importance=None,
    confidence=None,
    project=...,
    tags=...,
    conflict_status=None,
    supersedes_id=...,
    is_active=None,
):
    existing = get_memory(memory_id)

    if not existing:
        return False

    new_content = (
        content.strip()
        if isinstance(content, str) and content.strip()
        else existing["content"]
    )

    if len(new_content) > 500 or contains_sensitive_secret(new_content):
        return False

    new_category = (
        normalize_category(category)
        if category is not None
        else existing["category"]
    )

    new_importance = (
        existing["importance"]
        if importance is None
        else max(1, min(int(importance), 5))
    )

    if confidence is None:
        new_confidence = existing.get("confidence", 0.8)
    else:
        try:
            new_confidence = max(0.0, min(float(confidence), 1.0))
        except (ValueError, TypeError):
            new_confidence = existing.get("confidence", 0.8)

    new_project = existing.get("project") if project is ... else _normalize_project(project)
    if tags is ...:
        new_tags_json = json.dumps(existing.get("tags") or []) if existing.get("tags") else None
    else:
        norm_tags = _normalize_tags(tags)
        new_tags_json = json.dumps(norm_tags) if norm_tags else None

    if conflict_status is None:
        new_conflict = existing.get("conflict_status", "none")
    else:
        cs = str(conflict_status).strip().lower()
        new_conflict = cs if cs in CONFLICT_STATUSES else existing.get("conflict_status", "none")

    new_supersedes = existing.get("supersedes_id") if supersedes_id is ... else supersedes_id
    new_active = existing.get("is_active", 1) if is_active is None else (1 if is_active else 0)

    try:
        with get_connection() as connection:
            cursor = connection.execute(
                """UPDATE memories
                   SET content = ?, category = ?, importance = ?,
                       updated_at = ?, is_active = ?,
                       confidence = ?, project = ?, tags = ?,
                       supersedes_id = ?, conflict_status = ?
                   WHERE id = ?""",
                (
                    new_content,
                    new_category,
                    new_importance,
                    _now(),
                    new_active,
                    new_confidence,
                    new_project,
                    new_tags_json,
                    new_supersedes,
                    new_conflict,
                    int(memory_id),
                )
            )
        return cursor.rowcount > 0

    except sqlite3.IntegrityError:
        # Avoid duplicate content when correcting a memory.
        return False


def get_relevant_memories(query, limit=5, project=None, include_conflicts=False):
    """Retrieve ranked memories relevant to ``query``.

    Delegates to :func:`core.memory.knowledge.retrieve_ranked_memories` when
    available so retrieval benefits from lexical + n-gram cosine similarity,
    category normalization, recency, confidence, and project isolation.
    """
    if not isinstance(query, str) or not query.strip():
        return []

    limit = max(1, min(int(limit), 50))
    memories = get_memories(1000, include_inactive=False)

    try:
        from core.memory.knowledge import retrieve_ranked_memories

        return retrieve_ranked_memories(
            query,
            memories,
            limit=limit,
            project=project,
            include_conflicts=include_conflicts,
        )
    except Exception:
        # Pure lexical fallback if knowledge module cannot be imported.
        query_normalised = _normalise(query)
        query_words = _tokens(query)
        if not query_words:
            return []

        scored = []
        for memory in memories:
            if project is not None and memory.get("project"):
                if memory["project"].lower() != project.strip().lower():
                    continue
            content = memory["content"]
            category = normalize_category(memory["category"])

            content_normalised = _normalise(content)
            content_words = _tokens(content)
            category_words = _tokens(category)

            overlap = len(query_words & content_words)
            category_overlap = len(query_words & category_words)
            if overlap == 0 and category_overlap == 0 and query_normalised not in content_normalised:
                continue

            score = overlap * 2.0 + category_overlap * 3.0
            if query_normalised in content_normalised:
                score += 5.0
            score += memory["importance"] * 0.25

            scored.append((score, memory["id"], memory))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored[:limit]]


def get_memories_by_category(category, limit=100):
    return get_memories(limit=limit, include_inactive=False, category=category)


def get_conflicting_memories(limit=50):
    limit = max(1, min(int(limit), 500))
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT id, category, content, importance, source,
                      created_at, updated_at, is_active,
                      confidence, project, tags, supersedes_id, conflict_status
               FROM memories
               WHERE conflict_status = 'conflict'
               ORDER BY updated_at DESC, id DESC
               LIMIT ?""",
            (limit,)
        ).fetchall()
    return [_row_to_memory(row) for row in rows]


def forget_memory(memory_id):
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM memories WHERE id = ?",
            (int(memory_id),)
        )

    return cursor.rowcount > 0


def archive_memory(memory_id, conflict_status=None):
    if conflict_status is not None:
        cs = str(conflict_status).strip().lower()
        if cs not in CONFLICT_STATUSES:
            cs = "none"
        with get_connection() as connection:
            cursor = connection.execute(
                """UPDATE memories
                   SET is_active = 0, conflict_status = ?, updated_at = ?
                   WHERE id = ?""",
                (cs, _now(), int(memory_id))
            )
        return cursor.rowcount > 0

    with get_connection() as connection:
        cursor = connection.execute(
            """UPDATE memories
               SET is_active = 0, updated_at = ?
               WHERE id = ?""",
            (_now(), int(memory_id))
        )

    return cursor.rowcount > 0


def save_conversation_summary(
    title,
    summary,
    start_message_id=None,
    end_message_id=None
):
    title = (title or "").strip()
    summary = (summary or "").strip()

    if not title or not summary:
        return False

    if len(title) > 150 or len(summary) > 10000:
        return False

    with get_connection() as connection:
        connection.execute(
            """INSERT INTO conversation_summaries
               (title, summary, start_message_id,
                end_message_id, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                title, summary, start_message_id,
                end_message_id, _now(), _now()
            )
        )

    return True


def get_conversation_summaries(limit=20):
    limit = max(1, min(int(limit), 200))

    with get_connection() as connection:
        rows = connection.execute(
            """SELECT id, title, summary, start_message_id,
                      end_message_id, created_at, updated_at
               FROM conversation_summaries
               ORDER BY id DESC LIMIT ?""",
            (limit,)
        ).fetchall()

    return [dict(row) for row in rows]


def clear_conversation():
    with get_connection() as connection:
        connection.execute("DELETE FROM conversations")
