"""Persistent Daily Intelligence & Proactive Intelligence (Phase 6.1 + 6.2).

Additive SQLite layer integrated with AETHRON's existing Orchestrator,
Cognitive Loop, World Model, Experience Store, and SafetyPolicy.

Design invariants:
- Never invents user goals, deadlines, priorities, calendar events, or facts.
- Never silently promotes a proactive action level (Levels 1-4 stay strict).
- Never auto-resumes dangerous, approval-required, or environment-changed tasks.
- No uncontrolled background loops; triggers run on demand / while app is open.
- Preserves completed actions and audit history across restarts.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

# Goal statuses (Phase 6.1).
GOAL_ACTIVE = "active"
GOAL_PAUSED = "paused"
GOAL_WAITING = "waiting"
GOAL_BLOCKED = "blocked"
GOAL_COMPLETED = "completed"
GOAL_ABANDONED = "abandoned"
GOAL_CANCELLED = "cancelled"
VALID_GOAL_STATUSES = frozenset({
    GOAL_ACTIVE, GOAL_PAUSED, GOAL_WAITING, GOAL_BLOCKED,
    GOAL_COMPLETED, GOAL_ABANDONED, GOAL_CANCELLED,
})

# Proactive action levels (Phase 6.2) — never silently promoted.
LEVEL_1_PREPARE = 1       # Internal preparation / briefing.
LEVEL_2_SUGGEST = 2       # Suggestion with evidence & uncertainty.
LEVEL_3_APPROVAL = 3      # Approval-required execution.
LEVEL_4_BOUNDED_AUTO = 4  # Explicitly authorized, low-risk, reversible automation.


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now_utc()).isoformat()


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


@dataclass
class GoalRecord:
    """Persistent user goal or task (no fabricated deadlines or priorities)."""

    goal_id: str
    title: str
    horizon: str = "short_term"  # long_term | short_term
    status: str = GOAL_ACTIVE
    priority: int = 2            # 1 (high) .. 3 (low), user-defined.
    deadline: Optional[str] = None
    dependencies: List[str] = field(default_factory=list)
    expected_outcome: str = ""
    completed_steps: List[str] = field(default_factory=list)
    next_action: str = ""
    blocker: str = ""
    requires_approval: bool = False
    context_notes: List[str] = field(default_factory=list)
    proactive_enabled: bool = True
    updated_at: str = field(default_factory=_iso)
    created_at: str = field(default_factory=_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "title": self.title,
            "horizon": self.horizon,
            "status": self.status,
            "priority": self.priority,
            "deadline": self.deadline,
            "dependencies": list(self.dependencies),
            "expected_outcome": self.expected_outcome,
            "completed_steps": list(self.completed_steps),
            "next_action": self.next_action,
            "blocker": self.blocker,
            "requires_approval": self.requires_approval,
            "context_notes": list(self.context_notes),
            "proactive_enabled": self.proactive_enabled,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class DailyBriefing:
    """Grounded, on-demand daily briefing derived strictly from stored state."""

    generated_at: str
    active_goals: List[Dict[str, Any]]
    pending_tasks: List[Dict[str, Any]]
    recently_completed: List[Dict[str, Any]]
    blocked_or_overdue: List[Dict[str, Any]]
    upcoming_deadlines: List[Dict[str, Any]]
    unresolved_questions: List[str]
    suggested_priorities: List[str]
    next_actions: List[str]
    limitations: List[str] = field(default_factory=list)

    def format_text(self) -> str:
        lines = [
            f"AETHRON Daily Briefing ({self.generated_at[:10]})",
            f"Active goals: {len(self.active_goals)} | Pending: {len(self.pending_tasks)} | Blocked/Overdue: {len(self.blocked_or_overdue)} | Completed: {len(self.recently_completed)}",
        ]
        if self.upcoming_deadlines:
            lines.append("Upcoming user-provided deadlines:")
            for d in self.upcoming_deadlines[:5]:
                lines.append(f"  - {d['title']} (due {d['deadline']})")
        if self.next_actions:
            lines.append("Suggested next actions:")
            for a in self.next_actions[:5]:
                lines.append(f"  - {a}")
        if self.unresolved_questions:
            lines.append("Unresolved questions/blockers:")
            for q in self.unresolved_questions[:5]:
                lines.append(f"  - {q}")
        return "\n".join(lines)


class PersistentGoalStore:
    """SQLite-backed store for goals, checkpoints, proactive state & audit logs."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS persistent_goals (
                    goal_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    horizon TEXT NOT NULL,
                    status TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    deadline TEXT,
                    requires_approval INTEGER NOT NULL DEFAULT 0,
                    proactive_enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS goal_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    goal_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    completed_steps_json TEXT NOT NULL,
                    pending_steps_json TEXT NOT NULL,
                    required_inputs_json TEXT NOT NULL,
                    requires_approval INTEGER NOT NULL DEFAULT 0,
                    env_fingerprint TEXT
                );

                CREATE TABLE IF NOT EXISTS proactive_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS proactive_suppressions (
                    candidate_key TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    until_utc TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS proactive_audit_log (
                    entry_id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    trigger_source TEXT NOT NULL,
                    goal_id TEXT,
                    action_level INTEGER NOT NULL,
                    outcome TEXT NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def create_goal(
        self,
        title: str,
        *,
        horizon: str = "short_term",
        priority: int = 2,
        deadline: Optional[str] = None,
        dependencies: Optional[Sequence[str]] = None,
        expected_outcome: str = "",
        next_action: str = "",
        requires_approval: bool = False,
        proactive_enabled: bool = True,
        goal_id: Optional[str] = None,
    ) -> GoalRecord:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Goal title must be non-empty.")
        now = _iso()
        rec = GoalRecord(
            goal_id=goal_id or f"pgoal_{uuid.uuid4().hex[:8]}",
            title=clean_title,
            horizon="long_term" if horizon == "long_term" else "short_term",
            status=GOAL_ACTIVE,
            priority=max(1, min(int(priority), 3)),
            deadline=deadline,
            dependencies=list(dependencies or []),
            expected_outcome=expected_outcome,
            next_action=next_action,
            requires_approval=bool(requires_approval),
            proactive_enabled=bool(proactive_enabled),
            created_at=now,
            updated_at=now,
        )
        self._save_goal(rec)
        return rec

    def _save_goal(self, rec: GoalRecord) -> None:
        rec.updated_at = _iso()
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO persistent_goals
                (goal_id, title, horizon, status, priority, deadline,
                 requires_approval, proactive_enabled, updated_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.goal_id, rec.title, rec.horizon, rec.status, rec.priority,
                    rec.deadline, 1 if rec.requires_approval else 0,
                    1 if rec.proactive_enabled else 0, rec.updated_at,
                    json.dumps(rec.to_dict(), sort_keys=True),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def get_goal(self, goal_id: str) -> Optional[GoalRecord]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT payload_json FROM persistent_goals WHERE goal_id = ?",
                (goal_id,),
            ).fetchone()
            if not row:
                return None
            return GoalRecord(**json.loads(row["payload_json"]))
        except Exception:
            return None
        finally:
            conn.close()

    def list_goals(self, *, statuses: Optional[Sequence[str]] = None) -> List[GoalRecord]:
        conn = self._connect()
        try:
            if statuses:
                placeholders = ",".join("?" for _ in statuses)
                rows = conn.execute(
                    f"SELECT payload_json FROM persistent_goals WHERE status IN ({placeholders}) ORDER BY priority ASC, updated_at DESC",
                    list(statuses),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT payload_json FROM persistent_goals ORDER BY priority ASC, updated_at DESC"
                ).fetchall()
            out: List[GoalRecord] = []
            for r in rows:
                try:
                    out.append(GoalRecord(**json.loads(r["payload_json"])))
                except Exception:
                    continue
            return out
        finally:
            conn.close()

    def update_goal_status(self, goal_id: str, status: str, *, blocker: str = "", next_action: Optional[str] = None) -> GoalRecord:
        if status not in VALID_GOAL_STATUSES:
            raise ValueError(f"Invalid goal status: {status}")
        rec = self.get_goal(goal_id)
        if rec is None:
            raise KeyError(f"Goal '{goal_id}' not found.")
        rec.status = status
        if blocker or status != GOAL_BLOCKED:
            rec.blocker = blocker
        if next_action is not None:
            rec.next_action = next_action
        self._save_goal(rec)
        return rec

    def record_step_completed(self, goal_id: str, step_id: str, *, next_action: str = "") -> GoalRecord:
        rec = self.get_goal(goal_id)
        if rec is None:
            raise KeyError(f"Goal '{goal_id}' not found.")
        if step_id not in rec.completed_steps:
            rec.completed_steps.append(step_id)
        rec.next_action = next_action
        self._save_goal(rec)
        return rec

    def save_checkpoint(
        self,
        goal_id: str,
        *,
        completed_steps: Sequence[str],
        pending_steps: Sequence[str],
        required_inputs: Optional[Sequence[str]] = None,
        requires_approval: bool = False,
        env_fingerprint: Optional[str] = None,
    ) -> str:
        cid = f"chk_{uuid.uuid4().hex[:8]}"
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO goal_checkpoints
                (checkpoint_id, goal_id, created_at, completed_steps_json,
                 pending_steps_json, required_inputs_json, requires_approval, env_fingerprint)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid, goal_id, _iso(),
                    json.dumps(list(completed_steps)),
                    json.dumps(list(pending_steps)),
                    json.dumps(list(required_inputs or [])),
                    1 if requires_approval else 0,
                    env_fingerprint,
                ),
            )
            conn.commit()
            return cid
        finally:
            conn.close()

    def load_latest_checkpoint(self, goal_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM goal_checkpoints WHERE goal_id = ? ORDER BY rowid DESC LIMIT 1",
                (goal_id,),
            ).fetchone()
            if not row:
                return None
            return {
                "checkpoint_id": row["checkpoint_id"],
                "goal_id": row["goal_id"],
                "created_at": row["created_at"],
                "completed_steps": json.loads(row["completed_steps_json"]),
                "pending_steps": json.loads(row["pending_steps_json"]),
                "required_inputs": json.loads(row["required_inputs_json"]),
                "requires_approval": bool(row["requires_approval"]),
                "env_fingerprint": row["env_fingerprint"],
            }
        except Exception:
            return None
        finally:
            conn.close()

    def can_resume_safely(
        self,
        goal_id: str,
        *,
        current_env_fingerprint: Optional[str] = None,
        approved: bool = False,
    ) -> Dict[str, Any]:
        goal = self.get_goal(goal_id)
        if goal is None:
            return {"resumable": False, "reason": "goal_not_found"}
        if goal.status in (GOAL_COMPLETED, GOAL_ABANDONED, GOAL_CANCELLED):
            return {"resumable": False, "reason": f"goal_status_{goal.status}"}
        chk = self.load_latest_checkpoint(goal_id)
        if chk is None:
            return {"resumable": False, "reason": "no_checkpoint"}
        if (goal.requires_approval or chk["requires_approval"]) and not approved:
            return {"resumable": False, "reason": "approval_required"}
        if chk["env_fingerprint"] and current_env_fingerprint and chk["env_fingerprint"] != current_env_fingerprint:
            return {"resumable": False, "reason": "environment_changed"}
        return {"resumable": True, "reason": "safe_to_resume", "checkpoint": chk}

    def get_session_continuity_snapshot(
        self,
        *,
        world_model: Optional[Any] = None,
        experience_store: Optional[Any] = None,
        current_env_fingerprint: Optional[str] = None,
    ) -> Dict[str, Any]:
        active = self.list_goals(statuses=[GOAL_ACTIVE, GOAL_PAUSED, GOAL_WAITING, GOAL_BLOCKED])
        resumable: List[Dict[str, Any]] = []
        needs_review: List[str] = []
        for g in active:
            check = self.can_resume_safely(g.goal_id, current_env_fingerprint=current_env_fingerprint)
            if check["resumable"]:
                resumable.append({"goal_id": g.goal_id, "title": g.title, "completed_steps": check["checkpoint"]["completed_steps"], "pending_steps": check["checkpoint"]["pending_steps"]})
            elif check["reason"] in ("approval_required", "environment_changed"):
                needs_review.append(f"{g.title}: {check['reason']}")
        conflicts = len(world_model.get_conflicts()) if world_model is not None else 0
        lesson_count = len(experience_store.list_lessons(limit=50)) if (experience_store and getattr(experience_store, "enabled", False)) else 0
        return {
            "active_goal_count": len(active),
            "resumable_goals": resumable,
            "needs_confirmation": needs_review,
            "world_conflicts": conflicts,
            "available_lessons": lesson_count,
        }

    def generate_daily_briefing(
        self,
        *,
        now_utc: Optional[datetime] = None,
        world_model: Optional[Any] = None,
    ) -> DailyBriefing:
        now = now_utc or _now_utc()
        goals = self.list_goals()
        active = [g.to_dict() for g in goals if g.status == GOAL_ACTIVE]
        pending = [g.to_dict() for g in goals if g.status in (GOAL_PAUSED, GOAL_WAITING)]
        completed = [g.to_dict() for g in goals if g.status == GOAL_COMPLETED]
        blocked_overdue: List[Dict[str, Any]] = []
        upcoming: List[Dict[str, Any]] = []
        unresolved: List[str] = []
        priorities: List[str] = []
        next_actions: List[str] = []

        for g in goals:
            if g.status == GOAL_BLOCKED:
                blocked_overdue.append(g.to_dict())
                unresolved.append(f"Blocked: {g.title} ({g.blocker or 'unspecified blocker'})")
            if g.deadline and g.status not in (GOAL_COMPLETED, GOAL_CANCELLED, GOAL_ABANDONED):
                dl = _parse_iso(g.deadline)
                if dl is not None:
                    if dl < now:
                        blocked_overdue.append(g.to_dict())
                    elif dl <= now + timedelta(days=7):
                        upcoming.append(g.to_dict())
            if g.status == GOAL_ACTIVE:
                if g.priority == 1:
                    priorities.append(g.title)
                if g.next_action:
                    next_actions.append(f"{g.title}: {g.next_action}")

        if world_model is not None:
            for c in world_model.get_conflicts(limit=5):
                unresolved.append(f"World conflict: {c.get('entity_name')}.{c.get('key')}")

        return DailyBriefing(
            generated_at=_iso(now),
            active_goals=active,
            pending_tasks=pending,
            recently_completed=completed[:10],
            blocked_or_overdue=blocked_overdue,
            upcoming_deadlines=upcoming,
            unresolved_questions=unresolved,
            suggested_priorities=priorities,
            next_actions=next_actions,
            limitations=[
                "Grounded strictly in locally stored goals and World Model data.",
                "No external calendar or email sources connected.",
            ],
        )

    # -- Proactive state helpers (Phase 6.2) --------------------------------

    def save_proactive_settings(self, settings: "ProactiveSettings") -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO proactive_settings (id, payload_json) VALUES (1, ?)",
                (json.dumps(settings.to_dict()),),
            )
            conn.commit()
        finally:
            conn.close()

    def load_proactive_settings(self) -> "ProactiveSettings":
        conn = self._connect()
        try:
            row = conn.execute("SELECT payload_json FROM proactive_settings WHERE id = 1").fetchone()
            if not row:
                return ProactiveSettings()
            return ProactiveSettings(**json.loads(row["payload_json"]))
        except Exception:
            return ProactiveSettings()
        finally:
            conn.close()

    def set_suppression(self, candidate_key: str, kind: str, until_utc: Optional[str] = None) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO proactive_suppressions (candidate_key, kind, until_utc, updated_at) VALUES (?, ?, ?, ?)",
                (candidate_key, kind, until_utc, _iso()),
            )
            conn.commit()
        finally:
            conn.close()

    def is_suppressed(self, candidate_key: str, now_utc: Optional[datetime] = None) -> bool:
        now = now_utc or _now_utc()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT kind, until_utc FROM proactive_suppressions WHERE candidate_key = ?",
                (candidate_key,),
            ).fetchone()
            if not row:
                return False
            if row["kind"] == "dismissed":
                return True
            if row["kind"] == "snoozed" and row["until_utc"]:
                until = _parse_iso(row["until_utc"])
                return until is not None and until > now
            return False
        finally:
            conn.close()

    def log_audit(self, entry: Dict[str, Any]) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO proactive_audit_log
                (entry_id, timestamp, trigger_source, goal_id, action_level, outcome, verified, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"aud_{uuid.uuid4().hex[:8]}",
                    _iso(),
                    str(entry.get("trigger_source", "manual")),
                    entry.get("goal_id"),
                    int(entry.get("action_level", LEVEL_2_SUGGEST)),
                    str(entry.get("outcome", "logged")),
                    1 if entry.get("verified") else 0,
                    json.dumps(entry, sort_keys=True),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def list_audit_log(self, limit: int = 30) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT payload_json FROM proactive_audit_log ORDER BY rowid DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Phase 6.2: Proactive Intelligence
# ---------------------------------------------------------------------------

@dataclass
class ProactiveSettings:
    enabled: bool = True
    max_allowed_level: int = LEVEL_2_SUGGEST
    min_cooldown_seconds: int = 300
    quiet_hours_start: Optional[int] = None  # 0..23 UTC hour
    quiet_hours_end: Optional[int] = None    # 0..23 UTC hour
    max_actions_per_run: int = 3
    authorized_routines: List[str] = field(default_factory=list)

    def in_quiet_hours(self, now_utc: Optional[datetime] = None) -> bool:
        if self.quiet_hours_start is None or self.quiet_hours_end is None:
            return False
        hour = (now_utc or _now_utc()).hour
        s, e = self.quiet_hours_start % 24, self.quiet_hours_end % 24
        if s <= e:
            return s <= hour < e
        return hour >= s or hour < e

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "max_allowed_level": self.max_allowed_level,
            "min_cooldown_seconds": self.min_cooldown_seconds,
            "quiet_hours_start": self.quiet_hours_start,
            "quiet_hours_end": self.quiet_hours_end,
            "max_actions_per_run": self.max_actions_per_run,
            "authorized_routines": list(self.authorized_routines),
        }


@dataclass
class ProactiveCandidate:
    candidate_key: str
    goal_id: Optional[str]
    title: str
    rationale: str
    trigger_source: str
    action_level: int
    relevance: float
    usefulness: float
    confidence: float
    urgency: float
    risk: str = "low"
    reversible: bool = True
    requires_approval: bool = False
    evidence: List[str] = field(default_factory=list)
    uncertainty: str = ""
    score: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "candidate_key": self.candidate_key,
            "goal_id": self.goal_id,
            "title": self.title,
            "rationale": self.rationale,
            "trigger_source": self.trigger_source,
            "action_level": self.action_level,
            "relevance": round(self.relevance, 3),
            "usefulness": round(self.usefulness, 3),
            "confidence": round(self.confidence, 3),
            "urgency": round(self.urgency, 3),
            "risk": self.risk,
            "reversible": self.reversible,
            "requires_approval": self.requires_approval,
            "evidence": list(self.evidence),
            "uncertainty": self.uncertainty,
            "score": round(self.score, 3),
        }


class ProactiveEngine:
    """Bounded, user-controlled proactive opportunity detector & dispatcher."""

    def __init__(self, store: PersistentGoalStore, *, settings: Optional[ProactiveSettings] = None) -> None:
        self.store = store
        self.settings = settings or store.load_proactive_settings()
        self._last_emitted: Dict[str, datetime] = {}

    def _score_candidate(self, c: ProactiveCandidate) -> float:
        risk_penalty = {"low": 0.0, "medium": 0.12, "high": 0.25}.get(c.risk, 0.10)
        return round(
            max(0.0, min(1.0, 0.35 * c.relevance + 0.25 * c.usefulness + 0.20 * c.confidence + 0.20 * c.urgency - risk_penalty)),
            3,
        )

    def detect_candidates(
        self,
        *,
        trigger_source: str = "goal_review",
        now_utc: Optional[datetime] = None,
        world_model: Optional[Any] = None,
    ) -> List[ProactiveCandidate]:
        now = now_utc or _now_utc()
        if not self.settings.enabled:
            return []
        out: List[ProactiveCandidate] = []
        for g in self.store.list_goals(statuses=[GOAL_ACTIVE, GOAL_WAITING, GOAL_BLOCKED]):
            if not g.proactive_enabled:
                continue
            urgency = 0.4
            if g.deadline:
                dl = _parse_iso(g.deadline)
                if dl is not None:
                    urgency = 0.95 if dl <= now else (0.75 if dl <= now + timedelta(days=3) else 0.45)

            if g.status == GOAL_BLOCKED:
                c = ProactiveCandidate(
                    candidate_key=f"blocked::{g.goal_id}",
                    goal_id=g.goal_id,
                    title=f"Review blocker for '{g.title}'",
                    rationale=f"Goal is blocked ({g.blocker or 'unspecified'}).",
                    trigger_source=trigger_source,
                    action_level=LEVEL_2_SUGGEST,
                    relevance=0.85, usefulness=0.75, confidence=0.80, urgency=urgency,
                    evidence=[f"goal_status={g.status}"],
                )
            elif g.requires_approval:
                c = ProactiveCandidate(
                    candidate_key=f"approval::{g.goal_id}",
                    goal_id=g.goal_id,
                    title=f"Approval needed for '{g.title}'",
                    rationale="Goal requires explicit user approval before execution.",
                    trigger_source=trigger_source,
                    action_level=LEVEL_3_APPROVAL,
                    relevance=0.85, usefulness=0.80, confidence=0.85, urgency=urgency,
                    risk="medium", requires_approval=True,
                    evidence=["requires_approval=True"],
                )
            else:
                c = ProactiveCandidate(
                    candidate_key=f"next::{g.goal_id}",
                    goal_id=g.goal_id,
                    title=f"Next step for '{g.title}'",
                    rationale=g.next_action or "Active goal has no completed final step.",
                    trigger_source=trigger_source,
                    action_level=LEVEL_2_SUGGEST if g.status == GOAL_WAITING else LEVEL_1_PREPARE,
                    relevance=0.80 if g.priority == 1 else 0.65,
                    usefulness=0.70, confidence=0.75, urgency=urgency,
                    evidence=[f"goal_status={g.status}", f"priority={g.priority}"],
                )
            c.score = self._score_candidate(c)
            out.append(c)

        if world_model is not None and world_model.get_conflicts(limit=3):
            c = ProactiveCandidate(
                candidate_key="world::conflicts",
                goal_id=None,
                title="Review World Model conflicts",
                rationale="Conflicting facts are preserved and require review.",
                trigger_source=trigger_source,
                action_level=LEVEL_2_SUGGEST,
                relevance=0.75, usefulness=0.80, confidence=0.85, urgency=0.60,
                evidence=["world_model_conflicts_present"],
            )
            c.score = self._score_candidate(c)
            out.append(c)

        out.sort(key=lambda x: x.score, reverse=True)
        return out

    def filter_and_throttle(
        self,
        candidates: Sequence[ProactiveCandidate],
        *,
        now_utc: Optional[datetime] = None,
    ) -> List[ProactiveCandidate]:
        now = now_utc or _now_utc()
        if not self.settings.enabled or self.settings.in_quiet_hours(now):
            return []
        accepted: List[ProactiveCandidate] = []
        for c in candidates:
            if c.action_level > self.settings.max_allowed_level and c.action_level != LEVEL_3_APPROVAL:
                continue
            if self.store.is_suppressed(c.candidate_key, now_utc=now):
                continue
            last = self._last_emitted.get(c.candidate_key)
            if last and (now - last).total_seconds() < self.settings.min_cooldown_seconds:
                continue
            self._last_emitted[c.candidate_key] = now
            accepted.append(c)
            if len(accepted) >= self.settings.max_actions_per_run:
                break
        return accepted

    def dismiss(self, candidate_key: str) -> None:
        self.store.set_suppression(candidate_key, "dismissed")

    def snooze(self, candidate_key: str, *, minutes: int = 60, now_utc: Optional[datetime] = None) -> None:
        until = (now_utc or _now_utc()) + timedelta(minutes=max(1, int(minutes)))
        self.store.set_suppression(candidate_key, "snoozed", until_utc=_iso(until))

    def revoke_routine(self, routine_id: str) -> None:
        if routine_id in self.settings.authorized_routines:
            self.settings.authorized_routines.remove(routine_id)
            self.store.save_proactive_settings(self.settings)

    def execute_candidate(
        self,
        candidate: ProactiveCandidate,
        *,
        approved: bool = False,
        routine_id: Optional[str] = None,
        executor_fn: Optional[Callable[[ProactiveCandidate], Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Strictly enforce action levels (no silent promotion)."""
        if candidate.action_level == LEVEL_3_APPROVAL and not approved:
            res = {"status": "approval_required", "verified": False, "level": candidate.action_level}
        elif candidate.action_level == LEVEL_4_BOUNDED_AUTO and (
            not routine_id or routine_id not in self.settings.authorized_routines or not candidate.reversible
        ):
            res = {"status": "unauthorized", "verified": False, "level": candidate.action_level}
        elif candidate.action_level == LEVEL_2_SUGGEST:
            res = {"status": "suggested", "verified": False, "level": candidate.action_level, "message": candidate.rationale}
        elif executor_fn is None:
            res = {"status": "prepared", "verified": False, "level": candidate.action_level}
        else:
            out = executor_fn(candidate) or {}
            res = {
                "status": str(out.get("status", "completed")),
                "verified": bool(out.get("verified", False)),
                "level": candidate.action_level,
            }
        self.store.log_audit({
            "trigger_source": candidate.trigger_source,
            "goal_id": candidate.goal_id,
            "candidate_key": candidate.candidate_key,
            "action_level": candidate.action_level,
            "outcome": res["status"],
            "verified": res["verified"],
            "rationale": candidate.rationale,
        })
        return res


class ProactiveScheduler:
    """Lightweight trigger runner (active only while the application is running)."""

    def __init__(self, engine: ProactiveEngine) -> None:
        self.engine = engine
        self._stopped = threading.Event()
        self.runs: List[Dict[str, Any]] = []

    def stop(self) -> None:
        self._stopped.set()

    @property
    def is_stopped(self) -> bool:
        return self._stopped.is_set()

    def trigger(
        self,
        trigger_source: str,
        *,
        world_model: Optional[Any] = None,
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Run one bounded trigger pass (startup_review | daily_briefing | goal_review | event_trigger)."""
        if self._stopped.is_set() or not self.engine.settings.enabled:
            return {"trigger": trigger_source, "ran": False, "candidates": [], "note": "Stopped or disabled."}
        raw = self.engine.detect_candidates(trigger_source=trigger_source, now_utc=now_utc, world_model=world_model)
        kept = self.engine.filter_and_throttle(raw, now_utc=now_utc)
        rec = {
            "trigger": trigger_source,
            "ran": True,
            "candidate_count": len(kept),
            "candidates": [c.to_dict() for c in kept],
            "background_daemon": False,
        }
        self.runs.append(rec)
        return rec
