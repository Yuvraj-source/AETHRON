"""Persistent Personal World Model Foundation for AETHRON (Phase 4.8).

Provides a structured, provider-independent SQLite representation of entities,
relationships, facts, observations, environmental states, goals, projects,
resources, and constraints — separate from conversational chat history.

Epistemic & Shadow-World invariants:
- Every fact carries explicit ``source`` provenance, ``confidence`` (0..1),
  ``verified`` flag, timestamps, and optional ``freshness_ttl_seconds``.
- ``assumption`` entries (e.g. model-generated guesses) can NEVER be stored
  as ``verified=True``.
- Conflicting observations never silently overwrite a higher-confidence or
  verified trusted fact; both are preserved with ``status='conflict'``.
- ``snapshot()`` returns a pure JSON-serializable state copy suitable for
  future Shadow World simulation without mutating persistent state.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_WORLD_DB = BASE_DIR / "data" / "aethron_world.db"

ENTITY_TYPES = {
    "person", "project", "goal", "resource",
    "environment", "constraint", "tool", "location", "concept",
}
FACT_KINDS = {"fact", "observation", "state", "goal", "constraint", "assumption"}
FACT_STATUSES = {"active", "superseded", "conflict", "unknown"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorldModel:
    """SQLite-backed persistent personal World Model."""

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_WORLD_DB
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS world_entities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    entity_type TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS world_relationships (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id INTEGER NOT NULL,
                    relation TEXT NOT NULL,
                    target_id INTEGER NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.8,
                    source_provenance TEXT NOT NULL DEFAULT 'user',
                    created_at TEXT NOT NULL,
                    UNIQUE(source_id, relation, target_id),
                    FOREIGN KEY(source_id) REFERENCES world_entities(id) ON DELETE CASCADE,
                    FOREIGN KEY(target_id) REFERENCES world_entities(id) ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS world_facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_id INTEGER NOT NULL,
                    fact_key TEXT NOT NULL,
                    fact_value TEXT NOT NULL,
                    fact_kind TEXT NOT NULL DEFAULT 'fact',
                    source TEXT NOT NULL DEFAULT 'observation',
                    confidence REAL NOT NULL DEFAULT 0.8,
                    verified INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    supersedes_id INTEGER,
                    freshness_ttl_seconds INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(entity_id) REFERENCES world_entities(id) ON DELETE CASCADE
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wf_entity ON world_facts(entity_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wf_key ON world_facts(fact_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wf_status ON world_facts(status)")
            conn.commit()
        finally:
            conn.close()

    # -- entities ----------------------------------------------------------

    def upsert_entity(
        self,
        name: str,
        entity_type: str = "concept",
        summary: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Entity name must be non-empty.")
        etype = (entity_type or "concept").strip().lower()
        if etype not in ENTITY_TYPES:
            etype = "concept"
        meta_json = json.dumps(metadata or {}, sort_keys=True)
        now = _now()

        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM world_entities WHERE LOWER(name) = LOWER(?)",
                (clean_name,),
            ).fetchone()
            if row is not None:
                conn.execute(
                    """UPDATE world_entities
                       SET entity_type = ?, summary = ?, metadata_json = ?, updated_at = ?
                       WHERE id = ?""",
                    (etype, summary or row["summary"], meta_json if metadata is not None else row["metadata_json"], now, row["id"]),
                )
                conn.commit()
                eid = row["id"]
            else:
                cur = conn.execute(
                    """INSERT INTO world_entities
                       (name, entity_type, summary, metadata_json, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (clean_name, etype, summary, meta_json, now, now),
                )
                conn.commit()
                eid = cur.lastrowid
            return self._row_to_entity(
                conn.execute("SELECT * FROM world_entities WHERE id = ?", (eid,)).fetchone()
            )
        finally:
            conn.close()

    def get_entity(self, name: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM world_entities WHERE LOWER(name) = LOWER(?)",
                ((name or "").strip(),),
            ).fetchone()
            return self._row_to_entity(row) if row else None
        finally:
            conn.close()

    def list_entities(self, entity_type: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            if entity_type:
                rows = conn.execute(
                    "SELECT * FROM world_entities WHERE entity_type = ? ORDER BY name LIMIT ?",
                    (entity_type.strip().lower(), max(1, min(int(limit), 500))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM world_entities ORDER BY name LIMIT ?",
                    (max(1, min(int(limit), 500)),),
                ).fetchall()
            return [self._row_to_entity(r) for r in rows]
        finally:
            conn.close()

    # -- relationships -----------------------------------------------------

    def add_relationship(
        self,
        source_name: str,
        relation: str,
        target_name: str,
        *,
        confidence: float = 0.8,
        source_provenance: str = "user",
    ) -> Dict[str, Any]:
        rel = (relation or "").strip().lower()
        if not rel:
            raise ValueError("Relationship label must be non-empty.")
        src = self.get_entity(source_name) or self.upsert_entity(source_name)
        tgt = self.get_entity(target_name) or self.upsert_entity(target_name)
        conf = max(0.0, min(float(confidence), 1.0))
        now = _now()
        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO world_relationships
                   (source_id, relation, target_id, confidence, source_provenance, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(source_id, relation, target_id)
                   DO UPDATE SET confidence = excluded.confidence, source_provenance = excluded.source_provenance""",
                (src["id"], rel, tgt["id"], conf, (source_provenance or "user")[:80], now),
            )
            conn.commit()
            return {
                "source": src["name"],
                "relation": rel,
                "target": tgt["name"],
                "confidence": conf,
                "source_provenance": source_provenance,
            }
        finally:
            conn.close()

    def get_relationships(self, entity_name: str) -> List[Dict[str, Any]]:
        ent = self.get_entity(entity_name)
        if not ent:
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT s.name AS source, r.relation, t.name AS target,
                          r.confidence, r.source_provenance, r.created_at
                   FROM world_relationships r
                   JOIN world_entities s ON r.source_id = s.id
                   JOIN world_entities t ON r.target_id = t.id
                   WHERE r.source_id = ? OR r.target_id = ?
                   ORDER BY r.id DESC""",
                (ent["id"], ent["id"]),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    # -- facts / observations / states ------------------------------------

    def record_fact(
        self,
        entity_name: str,
        key: str,
        value: Any,
        *,
        fact_kind: str = "fact",
        source: str = "observation",
        confidence: float = 0.8,
        verified: bool = False,
        freshness_ttl_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Record or safely update a world fact with conflict protection.

        - ``fact_kind='assumption'`` forces ``verified=False``.
        - A conflicting value NEVER silently overwrites a higher-confidence or
          verified active fact; both are kept and marked ``status='conflict'``.
        """
        clean_key = (key or "").strip().lower()
        if not clean_key:
            raise ValueError("Fact key must be non-empty.")
        kind = (fact_kind or "fact").strip().lower()
        if kind not in FACT_KINDS:
            kind = "fact"
        # Hard epistemic invariant: model assumptions are never verified facts.
        is_verified = False if kind == "assumption" else bool(verified)
        conf = max(0.0, min(float(confidence), 1.0))
        val_str = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
        now = _now()

        ent = self.get_entity(entity_name) or self.upsert_entity(entity_name)
        conn = self._connect()
        try:
            existing = conn.execute(
                """SELECT * FROM world_facts
                   WHERE entity_id = ? AND fact_key = ? AND status = 'active'
                   ORDER BY id DESC LIMIT 1""",
                (ent["id"], clean_key),
            ).fetchone()

            if existing is not None and existing["fact_value"] == val_str:
                new_conf = max(float(existing["confidence"]), conf)
                new_ver = 1 if (existing["verified"] or is_verified) else 0
                conn.execute(
                    """UPDATE world_facts
                       SET confidence = ?, verified = ?, updated_at = ?
                       WHERE id = ?""",
                    (new_conf, new_ver, now, existing["id"]),
                )
                conn.commit()
                updated = self._row_to_fact(
                    conn.execute("SELECT * FROM world_facts WHERE id = ?", (existing["id"],)).fetchone(),
                    entity_name=ent["name"],
                )
                return {"action": "reinforced", "fact": updated}

            status = "active"
            supersedes_id = None
            action = "inserted"

            if existing is not None and existing["fact_value"] != val_str:
                supersedes_id = existing["id"]
                existing_trusted = bool(existing["verified"]) and not is_verified
                lower_conf = conf < float(existing["confidence"])
                if existing_trusted or lower_conf or kind == "assumption":
                    # Preserve trusted fact; flag incoming claim as conflict.
                    status = "conflict"
                    action = "conflict_preserved_trusted"
                    conn.execute(
                        "UPDATE world_facts SET status = 'conflict', updated_at = ? WHERE id = ?",
                        (now, existing["id"]),
                    )
                else:
                    # Stronger or equal verified update supersedes prior fact while keeping history.
                    action = "superseded"
                    conn.execute(
                        "UPDATE world_facts SET status = 'superseded', updated_at = ? WHERE id = ?",
                        (now, existing["id"]),
                    )

            cur = conn.execute(
                """INSERT INTO world_facts
                   (entity_id, fact_key, fact_value, fact_kind, source, confidence,
                    verified, status, supersedes_id, freshness_ttl_seconds, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    ent["id"], clean_key, val_str, kind, (source or "observation")[:100],
                    conf, 1 if is_verified else 0, status, supersedes_id,
                    freshness_ttl_seconds, now, now,
                ),
            )
            conn.commit()
            created = self._row_to_fact(
                conn.execute("SELECT * FROM world_facts WHERE id = ?", (cur.lastrowid,)).fetchone(),
                entity_name=ent["name"],
            )
            return {"action": action, "fact": created}
        finally:
            conn.close()

    def get_facts(
        self,
        entity_name: Optional[str] = None,
        *,
        key: Optional[str] = None,
        include_inactive: bool = False,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if entity_name:
            clauses.append("LOWER(e.name) = LOWER(?)")
            params.append(entity_name.strip())
        if key:
            clauses.append("f.fact_key = ?")
            params.append(key.strip().lower())
        if not include_inactive:
            clauses.append("f.status IN ('active', 'conflict')")

        sql = """
            SELECT f.*, e.name AS entity_name
            FROM world_facts f
            JOIN world_entities e ON f.entity_id = e.id
        """
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY f.id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))

        conn = self._connect()
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [self._row_to_fact(r, entity_name=r["entity_name"]) for r in rows]
        finally:
            conn.close()

    def get_conflicts(self, limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT f.*, e.name AS entity_name
                   FROM world_facts f
                   JOIN world_entities e ON f.entity_id = e.id
                   WHERE f.status = 'conflict'
                   ORDER BY f.id DESC LIMIT ?""",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
            return [self._row_to_fact(r, entity_name=r["entity_name"]) for r in rows]
        finally:
            conn.close()

    def is_fresh(self, fact: Dict[str, Any], now_utc: Optional[datetime] = None) -> bool:
        """Return True if ``fact`` has no TTL or is still within its freshness TTL."""
        ttl = fact.get("freshness_ttl_seconds")
        if ttl is None:
            return True
        ts_raw = fact.get("updated_at") or fact.get("created_at")
        if not ts_raw:
            return False
        ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        now = now_utc or datetime.now(timezone.utc)
        return (now - ts).total_seconds() <= float(ttl)

    def query_context(self, query_text: str, limit: int = 8) -> List[Dict[str, Any]]:
        """Retrieve relevant active/conflicting world facts matching ``query_text``."""
        if not isinstance(query_text, str) or not query_text.strip():
            return []
        lower = query_text.lower()
        entities = self.list_entities(limit=200)
        matched_names = [e["name"] for e in entities if e["name"].lower() in lower]
        if matched_names:
            out: List[Dict[str, Any]] = []
            for name in matched_names:
                out.extend(self.get_facts(name, limit=limit))
            return out[:limit]
        # Token fallback across all active facts.
        tokens = {w for w in lower.split() if len(w) > 2}
        if not tokens:
            return []
        all_facts = self.get_facts(limit=200)
        scored = []
        for f in all_facts:
            hay = f"{f['entity_name']} {f['key']} {f['value']}".lower()
            hits = sum(1 for t in tokens if t in hay)
            if hits > 0:
                scored.append((hits, f["id"], f))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored[:limit]]

    def format_context_summary(self, query_text: str, limit: int = 6) -> str:
        facts = self.query_context(query_text, limit=limit)
        if not facts:
            return ""
        lines = ["Relevant World Model state:"]
        for f in facts:
            ver = "verified" if f["verified"] else f["fact_kind"]
            lines.append(f"- {f['entity_name']}.{f['key']} = {f['value']} [{ver}, status={f['status']}, source={f['source']}]")
        return "\n".join(lines)

    def snapshot(self) -> Dict[str, Any]:
        """Export a pure JSON-serializable snapshot for future Shadow World simulation."""
        entities = self.list_entities(limit=500)
        facts = self.get_facts(include_inactive=True, limit=1000)
        conn = self._connect()
        try:
            rels = [
                dict(r) for r in conn.execute(
                    """SELECT s.name AS source, r.relation, t.name AS target,
                              r.confidence, r.source_provenance
                       FROM world_relationships r
                       JOIN world_entities s ON r.source_id = s.id
                       JOIN world_entities t ON r.target_id = t.id"""
                ).fetchall()
            ]
        finally:
            conn.close()
        return {
            "entities": entities,
            "relationships": rels,
            "facts": facts,
        }

    # -- row mappers -------------------------------------------------------

    @staticmethod
    def _row_to_entity(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
        except (ValueError, TypeError):
            d["metadata"] = {}
        return d

    @staticmethod
    def _row_to_fact(row: sqlite3.Row, entity_name: str) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "entity_id": row["entity_id"],
            "entity_name": entity_name,
            "key": row["fact_key"],
            "value": row["fact_value"],
            "fact_kind": row["fact_kind"],
            "source": row["source"],
            "confidence": float(row["confidence"]),
            "verified": bool(row["verified"]),
            "status": row["status"],
            "supersedes_id": row["supersedes_id"],
            "freshness_ttl_seconds": row["freshness_ttl_seconds"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
