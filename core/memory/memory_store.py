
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
    "aethron", "business", "technical"
}

STOP_WORDS = {
    "about", "what", "when", "where", "which", "would",
    "could", "should", "there", "their", "this", "that",
    "with", "from", "have", "your", "tell", "please",
    "does", "will", "into", "then", "than", "them",
    "they", "were", "been", "being", "some", "more",
    "remember", "the", "and", "for", "you", "are",
    "was", "how", "why", "can", "did", "has", "had"
}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _normalise(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _tokens(text):
    return {
        word for word in re.findall(r"[a-z0-9]+", text.lower())
        if len(word) > 2 and word not in STOP_WORDS
    }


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

    # Additive migration: preserve existing memory records.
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
        "is_active": "INTEGER NOT NULL DEFAULT 1"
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
    source="conversation"
):
    if not isinstance(content, str):
        return False

    content = content.strip()

    if not content or len(content) > 500:
        return False

    category = (category or "general").strip().lower()
    if category not in MEMORY_CATEGORIES:
        category = "general"

    importance = max(1, min(int(importance), 5))
    source = (source or "conversation").strip()[:80]

    with get_connection() as connection:
        cursor = connection.execute(
            """INSERT OR IGNORE INTO memories
               (category, content, created_at, updated_at,
                importance, source, is_active)
               VALUES (?, ?, ?, ?, ?, ?, 1)""",
            (
                category, content, _now(), _now(),
                importance, source
            )
        )

        if cursor.rowcount == 0:
            # Reactivate an identical memory if it was archived.
            connection.execute(
                """UPDATE memories
                   SET is_active = 1, updated_at = ?
                   WHERE content = ?""",
                (_now(), content)
            )

        return cursor.rowcount > 0


def get_memories(limit=30, include_inactive=False):
    limit = max(1, min(int(limit), 1000))

    query = """
        SELECT id, category, content, importance, source,
               created_at, updated_at, is_active
        FROM memories
    """

    if not include_inactive:
        query += " WHERE is_active = 1"

    query += " ORDER BY importance DESC, id DESC LIMIT ?"

    with get_connection() as connection:
        rows = connection.execute(query, (limit,)).fetchall()

    return [dict(row) for row in rows]


def get_memory(memory_id):
    with get_connection() as connection:
        row = connection.execute(
            """SELECT id, category, content, importance, source,
                      created_at, updated_at, is_active
               FROM memories WHERE id = ?""",
            (int(memory_id),)
        ).fetchone()

    return dict(row) if row else None


def update_memory(
    memory_id,
    content=None,
    category=None,
    importance=None
):
    existing = get_memory(memory_id)

    if not existing:
        return False

    new_content = (
        content.strip()
        if isinstance(content, str) and content.strip()
        else existing["content"]
    )

    if len(new_content) > 500:
        return False

    new_category = (
        (category or existing["category"]).strip().lower()
    )

    if new_category not in MEMORY_CATEGORIES:
        new_category = "general"

    new_importance = (
        existing["importance"]
        if importance is None
        else max(1, min(int(importance), 5))
    )

    try:
        with get_connection() as connection:
            cursor = connection.execute(
                """UPDATE memories
                   SET content = ?, category = ?, importance = ?,
                       updated_at = ?, is_active = 1
                   WHERE id = ?""",
                (
                    new_content,
                    new_category,
                    new_importance,
                    _now(),
                    int(memory_id)
                )
            )
        return cursor.rowcount > 0

    except sqlite3.IntegrityError:
        # Avoid duplicate content when correcting a memory.
        return False


def get_relevant_memories(query, limit=5):
    if not isinstance(query, str) or not query.strip():
        return []

    limit = max(1, min(int(limit), 50))
    query_normalised = _normalise(query)
    query_words = _tokens(query)

    if not query_words:
        return []

    memories = get_memories(1000)
    scored = []

    for memory in memories:
        content = memory["content"]
        category = memory["category"]

        content_normalised = _normalise(content)
        content_words = _tokens(content)
        category_words = _tokens(category)

        overlap = len(query_words & content_words)
        category_overlap = len(query_words & category_words)

        # Weighted matching.
        score = overlap * 2.0
        score += category_overlap * 3.0

        # Exact phrase relevance.
        if query_normalised in content_normalised:
            score += 5.0

        # Importance contributes without dominating relevance.
        score += memory["importance"] * 0.25

        if score > 0:
            scored.append((score, memory["id"], memory))

    scored.sort(
        key=lambda item: (item[0], item[1]),
        reverse=True
    )

    return [item[2] for item in scored[:limit]]


def get_memories_by_category(category, limit=100):
    category = (category or "").strip().lower()

    with get_connection() as connection:
        rows = connection.execute(
            """SELECT id, category, content, importance,
                      source, created_at, updated_at
               FROM memories
               WHERE category = ? AND is_active = 1
               ORDER BY importance DESC, id DESC
               LIMIT ?""",
            (category, max(1, min(int(limit), 500)))
        ).fetchall()

    return [dict(row) for row in rows]


def forget_memory(memory_id):
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM memories WHERE id = ?",
            (int(memory_id),)
        )

    return cursor.rowcount > 0


def archive_memory(memory_id):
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
