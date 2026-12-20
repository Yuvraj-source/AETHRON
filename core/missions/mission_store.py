"""Persistent mission storage for AETHRON. Standard library only."""

import json
from contextlib import contextmanager
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[2] / "data" / "aethron_missions.db"

MISSION_STATUSES = {
    "queued", "planned", "awaiting_clarification", "waiting_for_approval",
    "running", "paused", "blocked", "completed", "partial_success",
    "failed", "cancelled"
}
TERMINAL_MISSION_STATUSES = {
    "completed", "partial_success", "failed", "cancelled"
}
ACTIVE_MISSION_STATUSES = {
    "queued", "planned", "awaiting_clarification", "waiting_for_approval",
    "running", "paused", "blocked"
}
ATTENTION_MISSION_STATUSES = {
    "awaiting_clarification", "waiting_for_approval", "paused",
    "blocked", "failed"
}
STEP_STATUSES = {
    "pending", "running", "completed", "failed", "skipped", "blocked"
}
STEP_APPROVAL_STATUSES = {"pending", "approved", "denied"}


def now():
    return datetime.now(timezone.utc).isoformat()


def validate_dependencies(steps):
    """Validate per-step ``depends_on`` references (1-based positions).

    Returns a list of normalized dependency lists (one per step) or raises
    ``ValueError`` on unknown references, self-dependencies, invalid types,
    or dependency cycles.
    """
    if not isinstance(steps, list):
        raise ValueError("Steps must be a list.")

    count = len(steps)
    normalized = []

    for idx, raw_step in enumerate(steps, start=1):
        if isinstance(raw_step, str):
            deps_raw = None
        elif isinstance(raw_step, dict):
            deps_raw = raw_step.get("depends_on")
        else:
            raise ValueError(f"Step {idx} must be a dict or string.")

        if deps_raw is None or deps_raw == []:
            normalized.append([])
            continue

        if not isinstance(deps_raw, (list, tuple)):
            raise ValueError(
                f"Step {idx} depends_on must be a list of step positions."
            )

        clean = []
        seen = set()
        for dep in deps_raw:
            if isinstance(dep, bool) or not isinstance(dep, int):
                raise ValueError(
                    f"Step {idx} dependency {dep!r} must be an integer "
                    "step position."
                )
            if dep == idx:
                raise ValueError(f"Step {idx} cannot depend on itself.")
            if dep < 1 or dep > count:
                raise ValueError(
                    f"Step {idx} depends on nonexistent step {dep}."
                )
            if dep not in seen:
                seen.add(dep)
                clean.append(dep)
        normalized.append(sorted(clean))

    # Cycle detection via Kahn's algorithm.
    in_degree = {i: len(normalized[i - 1]) for i in range(1, count + 1)}
    dependents = {i: [] for i in range(1, count + 1)}
    for i in range(1, count + 1):
        for dep in normalized[i - 1]:
            dependents[dep].append(i)

    queue = [i for i in range(1, count + 1) if in_degree[i] == 0]
    visited = 0
    while queue:
        node = queue.pop(0)
        visited += 1
        for nxt in dependents[node]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if visited != count:
        raise ValueError("Mission step dependencies contain a cycle.")

    return normalized


def _parse_json_field(raw, default):
    if raw is None or raw == "":
        return default
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


class MissionStore:
    def __init__(self, db_path=None):
        self.db_path = str(db_path or DEFAULT_DB)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS missions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    requires_approval INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS mission_steps (
                    id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    requires_approval INTEGER NOT NULL DEFAULT 0,
                    result TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(mission_id) REFERENCES missions(id)
                        ON DELETE CASCADE,
                    UNIQUE(mission_id, position)
                );

                CREATE INDEX IF NOT EXISTS idx_mission_status
                ON missions(status);

                CREATE INDEX IF NOT EXISTS idx_step_mission
                ON mission_steps(mission_id, position);

                CREATE TABLE IF NOT EXISTS mission_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mission_id TEXT NOT NULL,
                    step_id TEXT,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL DEFAULT 'core',
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(mission_id) REFERENCES missions(id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_mission_events_mission
                ON mission_events(mission_id, id);
            """)

            # Additive migration: preserve existing step records.
            step_columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(mission_steps)"
                ).fetchall()
            }

            step_migrations = {
                "skill_name": "TEXT",
                "input_params": "TEXT",
                "verification_outcome": "TEXT",
                "retry_count": "INTEGER NOT NULL DEFAULT 0",
                "approval_status": "TEXT NOT NULL DEFAULT 'pending'",
                "approval_params_hash": "TEXT",
                "approved_at": "TEXT",
                "depends_on": "TEXT",
                "blocked_reason": "TEXT NOT NULL DEFAULT ''",
                "is_optional": "INTEGER NOT NULL DEFAULT 0",
            }

            for column, definition in step_migrations.items():
                if column not in step_columns:
                    db.execute(
                        f"ALTER TABLE mission_steps ADD COLUMN {column} {definition}"
                    )

            # Additive migration: preserve existing mission records.
            mission_columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(missions)"
                ).fetchall()
            }

            mission_migrations = {
                "planned_at": "TEXT",
                "started_at": "TEXT",
                "completed_at": "TEXT",
                "goal_text": "TEXT NOT NULL DEFAULT ''",
                "clarification_state": "TEXT",
                "final_report": "TEXT NOT NULL DEFAULT ''",
                "outcome": "TEXT NOT NULL DEFAULT ''",
                "source": "TEXT NOT NULL DEFAULT 'manual'",
            }

            for column, definition in mission_migrations.items():
                if column not in mission_columns:
                    db.execute(
                        f"ALTER TABLE missions ADD COLUMN {column} {definition}"
                    )

    def _record_event_tx(self, db, mission_id, event_type, step_id=None,
                         actor="core", detail=""):
        if isinstance(detail, (dict, list)):
            detail_str = json.dumps(detail, sort_keys=True, default=str)
        else:
            detail_str = str(detail or "")
        db.execute("""
            INSERT INTO mission_events
            (mission_id, step_id, event_type, actor, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (mission_id, step_id, str(event_type), str(actor),
              detail_str[:4000], now()))

    def record_event(self, mission_id, event_type, step_id=None,
                     actor="core", detail=""):
        """Append an audit event to ``mission_events``."""
        with self.connect() as db:
            self._record_event_tx(
                db, mission_id, event_type, step_id=step_id,
                actor=actor, detail=detail,
            )

    def get_mission_events(self, mission_id, limit=100):
        """Return audit events for ``mission_id``, oldest first."""
        limit = max(1, min(int(limit), 500))
        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM mission_events
                WHERE mission_id = ?
                ORDER BY id ASC
                LIMIT ?
            """, (mission_id, limit)).fetchall()
            return [dict(row) for row in rows]

    def create_mission(self, title, description="", steps=None,
                       requires_approval=False, goal_text="",
                       source="manual", clarification_state=None,
                       status="queued"):
        title = str(title).strip()
        if not title:
            raise ValueError("Mission title cannot be empty.")

        if status not in MISSION_STATUSES:
            raise ValueError(f"Invalid mission status: {status}")

        steps = steps or []
        if not isinstance(steps, list):
            raise ValueError("Steps must be a list.")

        dep_lists = validate_dependencies(steps)

        mission_id = str(uuid.uuid4())
        timestamp = now()
        clarification_json = (
            json.dumps(clarification_state)
            if clarification_state is not None
            else None
        )

        with self.connect() as db:
            db.execute("""
                INSERT INTO missions
                (id, title, description, status, requires_approval,
                 goal_text, source, clarification_state,
                 created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (mission_id, title, str(description), status,
                  int(bool(requires_approval)), str(goal_text or ""),
                  str(source or "manual"), clarification_json,
                  timestamp, timestamp))

            for position, step in enumerate(steps, start=1):
                if isinstance(step, str):
                    step = {"title": step}
                if not isinstance(step, dict) or not str(
                    step.get("title", "")
                ).strip():
                    raise ValueError("Every step needs a title.")

                deps = dep_lists[position - 1]
                deps_json = json.dumps(deps) if deps else None
                input_params = step.get("input_params")
                params_json = (
                    json.dumps(input_params)
                    if input_params is not None
                    else None
                )
                skill_name = step.get("skill_name")
                is_optional = int(bool(step.get("is_optional", False)))

                db.execute("""
                    INSERT INTO mission_steps
                    (id, mission_id, position, title, description,
                     status, requires_approval, skill_name, input_params,
                     depends_on, is_optional, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)
                """, (
                    str(uuid.uuid4()), mission_id, position,
                    str(step["title"]).strip(),
                    str(step.get("description", "")),
                    int(bool(step.get("requires_approval", False))),
                    skill_name,
                    params_json,
                    deps_json,
                    is_optional,
                    timestamp
                ))

            self._record_event_tx(
                db, mission_id, "mission_created", actor="core",
                detail={"title": title, "step_count": len(steps),
                        "requires_approval": bool(requires_approval),
                        "source": str(source or "manual")},
            )
            if status == "awaiting_clarification":
                self._record_event_tx(
                    db, mission_id, "clarification_requested", actor="core",
                    detail=clarification_state or {},
                )

        return self.get_mission(mission_id)

    def _hydrate_step(self, row):
        step = dict(row)
        step["requires_approval"] = bool(step.get("requires_approval"))
        step["is_optional"] = bool(step.get("is_optional", 0))
        step["depends_on"] = _parse_json_field(step.get("depends_on"), [])
        if "blocked_reason" not in step or step["blocked_reason"] is None:
            step["blocked_reason"] = ""
        return step

    def _hydrate_mission(self, row):
        mission = dict(row)
        mission["requires_approval"] = bool(mission.get("requires_approval"))
        mission["clarification_state"] = _parse_json_field(
            mission.get("clarification_state"), None
        )
        return mission

    def get_mission(self, mission_id):
        with self.connect() as db:
            mission = db.execute(
                "SELECT * FROM missions WHERE id = ?", (mission_id,)
            ).fetchone()
            if not mission:
                return None

            result = self._hydrate_mission(mission)
            result["steps"] = [
                self._hydrate_step(row) for row in db.execute("""
                    SELECT * FROM mission_steps
                    WHERE mission_id = ? ORDER BY position
                """, (mission_id,)).fetchall()
            ]
            return result

    def list_missions(self, status=None, limit=50):
        with self.connect() as db:
            if status:
                rows = db.execute("""
                    SELECT * FROM missions WHERE status = ?
                    ORDER BY created_at DESC LIMIT ?
                """, (status, limit)).fetchall()
            else:
                rows = db.execute("""
                    SELECT * FROM missions
                    ORDER BY created_at DESC LIMIT ?
                """, (limit,)).fetchall()
            return [self._hydrate_mission(row) for row in rows]

    def get_active_missions(self, limit=20):
        """Return missions that are not yet in a terminal state."""
        placeholders = ",".join("?" for _ in ACTIVE_MISSION_STATUSES)
        with self.connect() as db:
            rows = db.execute(f"""
                SELECT * FROM missions
                WHERE status IN ({placeholders})
                ORDER BY updated_at DESC LIMIT ?
            """, (*sorted(ACTIVE_MISSION_STATUSES), limit)).fetchall()
            return [self._hydrate_mission(row) for row in rows]

    def list_missions_needing_attention(self, limit=20):
        """Return missions awaiting clarification, approval, or recovery."""
        placeholders = ",".join("?" for _ in ATTENTION_MISSION_STATUSES)
        with self.connect() as db:
            rows = db.execute(f"""
                SELECT * FROM missions
                WHERE status IN ({placeholders})
                ORDER BY updated_at DESC LIMIT ?
            """, (*sorted(ATTENTION_MISSION_STATUSES), limit)).fetchall()
            return [self._hydrate_mission(row) for row in rows]

    def _set_mission_status(self, db, mission_id, status, error=""):
        if status not in MISSION_STATUSES:
            raise ValueError("Invalid mission status.")
        cursor = db.execute("""
            UPDATE missions SET status = ?, error = ?, updated_at = ?
            WHERE id = ?
        """, (status, error, now(), mission_id))
        if cursor.rowcount == 0:
            raise ValueError("Mission not found.")

    def start_mission(self, mission_id):
        with self.connect() as db:
            mission = db.execute(
                "SELECT status, requires_approval FROM missions WHERE id = ?",
                (mission_id,),
            ).fetchone()
            if not mission:
                raise ValueError("Mission not found.")
            status = mission["status"]
            requires_approval = bool(mission["requires_approval"])

            if requires_approval:
                if status not in {"waiting_for_approval", "paused"}:
                    raise ValueError(
                        "Mission requires approval; wait for approval "
                        "before starting."
                    )
                unapproved = db.execute("""
                    SELECT position FROM mission_steps
                    WHERE mission_id = ?
                      AND status IN ('pending', 'failed')
                      AND requires_approval = 1
                      AND approval_status != 'approved'
                    ORDER BY position LIMIT 1
                """, (mission_id,)).fetchone()
                if unapproved:
                    raise ValueError(
                        f"Step {unapproved['position']} requires explicit "
                        "approval before starting."
                    )
            else:
                if status not in {
                    "queued",
                    "planned",
                    "paused",
                    "failed",
                }:
                    raise ValueError(
                        "Mission cannot be started from this status."
                    )
            event_type = "mission_resumed" if status == "paused" else "mission_started"
            self._set_mission_status(db, mission_id, "running")
            self._record_event_tx(
                db, mission_id, event_type, actor="core",
                detail={"from_status": status},
            )

    def pause_mission(self, mission_id):
        with self.connect() as db:
            self._set_mission_status(db, mission_id, "paused")
            self._record_event_tx(
                db, mission_id, "mission_paused", actor="user"
            )

    def cancel_mission(self, mission_id):
        with self.connect() as db:
            self._set_mission_status(db, mission_id, "cancelled")
            self._record_event_tx(
                db, mission_id, "mission_cancelled", actor="user"
            )

    def start_step(self, step_id):
        with self.connect() as db:
            step = db.execute("""
                SELECT s.*, m.status AS mission_status
                FROM mission_steps s
                JOIN missions m ON m.id = s.mission_id
                WHERE s.id = ?
            """, (step_id,)).fetchone()

            if not step:
                raise ValueError("Step not found.")
            if step["mission_status"] != "running":
                raise ValueError("Mission must be running first.")
            if step["status"] not in {"pending", "failed"}:
                raise ValueError("Step cannot be started from this status.")

            db.execute("""
                UPDATE mission_steps
                SET status = 'running', error = '', blocked_reason = '',
                    updated_at = ?
                WHERE id = ?
            """, (now(), step_id))
            self._record_event_tx(
                db, step["mission_id"], "step_started", step_id=step_id,
                actor="executor", detail={"position": step["position"]},
            )

    def finish_step(self, step_id, result="", verification_outcome=None):
        with self.connect() as db:
            step = db.execute("""
                SELECT * FROM mission_steps WHERE id = ?
            """, (step_id,)).fetchone()
            if not step:
                raise ValueError("Step not found.")
            if step["status"] != "running":
                raise ValueError("Only a running step can be completed.")

            mission = db.execute(
                "SELECT status FROM missions WHERE id = ?",
                (step["mission_id"],),
            ).fetchone()
            if not mission or mission["status"] != "running":
                raise ValueError("Mission must be running to complete a step.")

            now_ts = now()
            db.execute("""
                UPDATE mission_steps
                SET status = 'completed', result = ?, error = '',
                    blocked_reason = '', verification_outcome = ?,
                    updated_at = ?
                WHERE id = ?
            """, (
                str(result),
                verification_outcome,
                now_ts,
                step_id,
            ))

            self._record_event_tx(
                db, step["mission_id"],
                "step_verified" if verification_outcome == "verified" else "step_executed",
                step_id=step_id, actor="executor",
                detail={"position": step["position"],
                        "verification_outcome": verification_outcome},
            )

            remaining = db.execute("""
                SELECT COUNT(*) FROM mission_steps
                WHERE mission_id = ? AND status NOT IN ('completed', 'skipped')
            """, (step["mission_id"],)).fetchone()[0]

            if remaining == 0:
                db.execute("""
                    UPDATE missions
                    SET status = 'completed', outcome = 'completed',
                        error = '', completed_at = ?, updated_at = ?
                    WHERE id = ?
                """, (now_ts, now_ts, step["mission_id"]))
                self._record_event_tx(
                    db, step["mission_id"], "mission_completed",
                    actor="executor",
                )

    def fail_step(self, step_id, error, verification_outcome=None,
                  fail_mission=True):
        with self.connect() as db:
            step = db.execute("""
                SELECT mission_id, position FROM mission_steps WHERE id = ?
            """, (step_id,)).fetchone()
            if not step:
                raise ValueError("Step not found.")

            mission = db.execute(
                "SELECT status FROM missions WHERE id = ?",
                (step["mission_id"],),
            ).fetchone()
            if not mission or mission["status"] not in {
                "running",
                "waiting_for_approval",
                "planned",
                "paused",
            }:
                raise ValueError(
                    "Mission must be running or waiting for approval "
                    "to fail a step."
                )

            db.execute("""
                UPDATE mission_steps
                SET status = 'failed', error = ?,
                    verification_outcome = ?,
                    updated_at = ?
                WHERE id = ?
            """, (str(error), verification_outcome, now(), step_id))

            event_type = (
                "step_verification_failed"
                if verification_outcome == "unverified"
                else "step_failed"
            )
            self._record_event_tx(
                db, step["mission_id"], event_type, step_id=step_id,
                actor="executor",
                detail={"position": step["position"], "error": str(error),
                        "verification_outcome": verification_outcome},
            )

            if fail_mission:
                self._set_mission_status(
                    db, step["mission_id"], "failed", str(error)
                )
                self._record_event_tx(
                    db, step["mission_id"], "mission_failed",
                    step_id=step_id, actor="executor",
                    detail={"error": str(error)},
                )

    def skip_step(self, step_id, reason=""):
        """Mark a pending or blocked step as skipped with an explicit reason."""
        with self.connect() as db:
            step = db.execute(
                "SELECT mission_id, position, status FROM mission_steps WHERE id = ?",
                (step_id,),
            ).fetchone()
            if not step:
                raise ValueError("Step not found.")
            if step["status"] not in {"pending", "blocked", "failed"}:
                raise ValueError(
                    f"Step cannot be skipped from status {step['status']!r}."
                )
            db.execute("""
                UPDATE mission_steps
                SET status = 'skipped', blocked_reason = ?, updated_at = ?
                WHERE id = ?
            """, (str(reason or "Skipped."), now(), step_id))
            self._record_event_tx(
                db, step["mission_id"], "step_skipped", step_id=step_id,
                actor="core",
                detail={"position": step["position"], "reason": str(reason or "Skipped.")},
            )

    def block_step(self, step_id, reason=""):
        """Mark a pending step as blocked with an explicit reason."""
        with self.connect() as db:
            step = db.execute(
                "SELECT mission_id, position, status FROM mission_steps WHERE id = ?",
                (step_id,),
            ).fetchone()
            if not step:
                raise ValueError("Step not found.")
            if step["status"] not in {"pending", "blocked"}:
                raise ValueError(
                    f"Step cannot be blocked from status {step['status']!r}."
                )
            db.execute("""
                UPDATE mission_steps
                SET status = 'blocked', blocked_reason = ?, updated_at = ?
                WHERE id = ?
            """, (str(reason or "Blocked by prerequisite."), now(), step_id))
            self._record_event_tx(
                db, step["mission_id"], "step_blocked", step_id=step_id,
                actor="executor",
                detail={"position": step["position"], "reason": str(reason or "")},
            )

    def recover_interrupted(self):
        """Reset interrupted running work for safe manual resumption.

        Any approval that existed for an interrupted step is cleared so a
        non-idempotent action cannot be silently re-executed after a crash.
        The mission is paused and requires an explicit start; read-only
        steps may then retry, while destructive steps require fresh
        approval.
        """
        recovered = []
        with self.connect() as db:
            rows = db.execute("""
                SELECT id FROM missions WHERE status = 'running'
            """).fetchall()

            for row in rows:
                mission_id = row["id"]
                running_steps = db.execute("""
                    SELECT id, approval_status FROM mission_steps
                    WHERE mission_id = ? AND status = 'running'
                """, (mission_id,)).fetchall()
                cleared_approvals = 0
                for st in running_steps:
                    had_approval = st["approval_status"] == "approved"
                    if had_approval:
                        cleared_approvals += 1
                    reason = (
                        "Re-approval required after interruption/restart."
                        if had_approval
                        else "Interrupted; awaiting review/resume."
                    )
                    db.execute("""
                        UPDATE mission_steps
                        SET status = 'pending',
                            approval_status = 'pending',
                            approval_params_hash = NULL,
                            approved_at = NULL,
                            blocked_reason = ?,
                            error = 'Interrupted; awaiting review/resume.',
                            updated_at = ?
                        WHERE id = ?
                    """, (reason, now(), st["id"]))
                self._set_mission_status(db, mission_id, "paused")
                self._record_event_tx(
                    db, mission_id, "mission_recovered", actor="core",
                    detail={"interrupted_steps": len(running_steps),
                            "approvals_cleared": cleared_approvals},
                )
                recovered.append(mission_id)

        return recovered

    def next_pending_step(self, mission_id):
        with self.connect() as db:
            row = db.execute("""
                SELECT * FROM mission_steps
                WHERE mission_id = ? AND status = 'pending'
                ORDER BY position LIMIT 1
            """, (mission_id,)).fetchone()
            return self._hydrate_step(row) if row else None

    def get_ready_steps(self, mission_id):
        """Return pending steps whose dependencies are all completed/skipped.

        Ordered by ``position`` so workflows without dependencies remain
        strictly sequential.
        """
        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM mission_steps
                WHERE mission_id = ?
                ORDER BY position
            """, (mission_id,)).fetchall()
        steps = [self._hydrate_step(r) for r in rows]
        status_by_pos = {s["position"]: s["status"] for s in steps}
        ready = []
        for s in steps:
            if s["status"] != "pending":
                continue
            deps = s.get("depends_on") or []
            if all(status_by_pos.get(d) in ("completed", "skipped") for d in deps):
                ready.append(s)
        return ready

    def next_ready_step(self, mission_id):
        """Return the next runnable step honoring ``depends_on`` constraints."""
        ready = self.get_ready_steps(mission_id)
        return ready[0] if ready else None

    def get_blocked_by_failure_steps(self, mission_id):
        """Return pending steps directly or transitively blocked by failures."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM mission_steps
                WHERE mission_id = ?
                ORDER BY position
            """, (mission_id,)).fetchall()
        steps = [self._hydrate_step(r) for r in rows]
        bad_positions = {
            s["position"] for s in steps
            if s["status"] in ("failed", "blocked")
        }
        blocked = []
        changed = True
        while changed:
            changed = False
            for s in steps:
                if s["status"] != "pending":
                    continue
                if s["position"] in bad_positions:
                    continue
                deps = s.get("depends_on") or []
                if any(d in bad_positions for d in deps):
                    blocked.append(s)
                    bad_positions.add(s["position"])
                    changed = True
        return blocked

    # -- mission status transitions --------------------------------------

    def set_mission_status(self, mission_id, status, error=""):
        """Public wrapper for transitioning a mission between statuses."""
        with self.connect() as db:
            self._set_mission_status(db, mission_id, status, error)

    def plan_complete(self, mission_id):
        """Mark a mission as planned (ready for execution)."""
        with self.connect() as db:
            mission = db.execute(
                "SELECT status FROM missions WHERE id = ?", (mission_id,)
            ).fetchone()
            if not mission:
                raise ValueError("Mission not found.")
            if mission["status"] != "queued":
                raise ValueError("Only queued missions can be planned.")
            now_ts = now()
            db.execute(
                """
                UPDATE missions
                SET status = 'planned', planned_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now_ts, now_ts, mission_id),
            )
            self._record_event_tx(db, mission_id, "mission_planned", actor="core")

    def request_approval(self, mission_id):
        """Mark a mission as waiting for approval before execution."""
        with self.connect() as db:
            mission = db.execute(
                "SELECT status, requires_approval FROM missions WHERE id = ?",
                (mission_id,),
            ).fetchone()
            if not mission:
                raise ValueError("Mission not found.")
            if not bool(mission["requires_approval"]):
                raise ValueError("Only missions requiring approval can request it.")
            if mission["status"] != "planned":
                raise ValueError("Only planned missions can request approval.")
            self._set_mission_status(db, mission_id, "waiting_for_approval")
            self._record_event_tx(
                db, mission_id, "approval_requested", actor="safety"
            )

    def approve_mission(self, mission_id):
        """Transition a mission from waiting_for_approval or planned to running."""
        with self.connect() as db:
            mission = db.execute(
                "SELECT status, requires_approval FROM missions WHERE id = ?",
                (mission_id,),
            ).fetchone()
            if not mission:
                raise ValueError("Mission not found.")
            status = mission["status"]
            requires_approval = bool(mission["requires_approval"])

            if requires_approval and status != "waiting_for_approval":
                raise ValueError(
                    "Only missions waiting for approval can start."
                )
            if not requires_approval and status != "planned":
                raise ValueError(
                    "Only planned missions can start without approval."
                )

            now_ts = now()
            db.execute(
                """
                UPDATE missions
                SET status = 'running', started_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now_ts, now_ts, mission_id),
            )
            self._record_event_tx(db, mission_id, "mission_started", actor="core")

    def finalize_mission(self, mission_id, status, outcome="", report="",
                         error=""):
        """Set a final/summary mission status with timestamp and audit event."""
        if status not in MISSION_STATUSES:
            raise ValueError(f"Invalid mission status: {status}")
        now_ts = now()
        with self.connect() as db:
            mission = db.execute(
                "SELECT status FROM missions WHERE id = ?", (mission_id,)
            ).fetchone()
            if not mission:
                raise ValueError("Mission not found.")
            completed_at = (
                now_ts if status in TERMINAL_MISSION_STATUSES else None
            )
            if completed_at:
                db.execute(
                    """
                    UPDATE missions
                    SET status = ?, outcome = ?, final_report = ?, error = ?,
                        completed_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, str(outcome or status), str(report or ""),
                     str(error or ""), completed_at, now_ts, mission_id),
                )
            else:
                db.execute(
                    """
                    UPDATE missions
                    SET status = ?, outcome = ?, final_report = ?, error = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (status, str(outcome or status), str(report or ""),
                     str(error or ""), now_ts, mission_id),
                )
            self._record_event_tx(
                db, mission_id, f"mission_{status}", actor="executor",
                detail={"outcome": outcome or status, "error": str(error or "")},
            )

    def update_mission_report(self, mission_id, report, outcome=""):
        """Persist a formatted progress/final report on a mission."""
        with self.connect() as db:
            if outcome:
                db.execute(
                    """
                    UPDATE missions
                    SET final_report = ?, outcome = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (str(report), str(outcome), now(), mission_id),
                )
            else:
                db.execute(
                    """
                    UPDATE missions
                    SET final_report = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (str(report), now(), mission_id),
                )

    def set_clarification_state(self, mission_id, state):
        """Persist clarification prompt/answers JSON on a mission."""
        raw = json.dumps(state) if state is not None else None
        with self.connect() as db:
            db.execute(
                """
                UPDATE missions
                SET clarification_state = ?, updated_at = ?
                WHERE id = ?
                """,
                (raw, now(), mission_id),
            )

    def complete_mission(self, mission_id):
        """Mark a mission as completed.

        A mission can only be completed when every step is in a terminal
        successful state (``completed`` or ``skipped``). This prevents a
        failed, running, or pending step from being hidden by a mission
        completion.
        """
        with self.connect() as db:
            mission = db.execute(
                "SELECT status FROM missions WHERE id = ?", (mission_id,)
            ).fetchone()
            if not mission:
                raise ValueError("Mission not found.")
            incomplete = db.execute(
                """
                SELECT COUNT(*) FROM mission_steps
                WHERE mission_id = ? AND status NOT IN ('completed', 'skipped')
                """,
                (mission_id,),
            ).fetchone()[0]
            if incomplete:
                raise ValueError(
                    "Cannot complete mission: one or more steps are not "
                    "completed or skipped."
                )
            now_ts = now()
            db.execute(
                """
                UPDATE missions
                SET status = 'completed', outcome = 'completed',
                    completed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now_ts, now_ts, mission_id),
            )
            self._record_event_tx(db, mission_id, "mission_completed", actor="executor")

    # -- step execution detail tracking ----------------------------------

    def update_step_details(self, step_id, skill_name=None, input_params=None):
        """Set the skill and input parameters for a step before execution.

        Changing the skill or parameters invalidates any approval bound to
        the previous action. If the step was approved and the mission is
        running, the mission returns to WAITING_FOR_APPROVAL so a stale
        action cannot continue silently.
        """
        import json

        with self.connect() as db:
            step = db.execute(
                "SELECT * FROM mission_steps WHERE id = ?", (step_id,)
            ).fetchone()
            if not step:
                raise ValueError("Step not found.")

            updates = []
            values = []
            changed = False

            if skill_name is not None:
                if skill_name != step["skill_name"]:
                    changed = True
                updates.append("skill_name = ?")
                values.append(skill_name)
            if input_params is not None:
                try:
                    old_params = (
                        json.loads(step["input_params"])
                        if step["input_params"]
                        else None
                    )
                except (json.JSONDecodeError, TypeError):
                    old_params = None
                if input_params != old_params:
                    changed = True
                updates.append("input_params = ?")
                values.append(json.dumps(input_params))

            if not updates:
                return

            if changed and step["approval_status"] == "approved":
                # Bound approval no longer describes this step.
                updates.append("approval_status = 'pending'")
                updates.append("approval_params_hash = NULL")
                updates.append("approved_at = NULL")
                mission = db.execute(
                    "SELECT status FROM missions WHERE id = ?",
                    (step["mission_id"],),
                ).fetchone()
                if mission and mission["status"] == "running":
                    db.execute(
                        """
                        UPDATE missions
                        SET status = 'waiting_for_approval', updated_at = ?
                        WHERE id = ?
                        """,
                        (now(), step["mission_id"]),
                    )

            updates.append("updated_at = ?")
            values.append(now())
            values.append(step_id)

            db.execute(
                f"""
                UPDATE mission_steps
                SET {', '.join(updates)}
                WHERE id = ?
                """,
                tuple(values),
            )
            if changed and step["approval_status"] == "approved":
                self._record_event_tx(
                    db, step["mission_id"], "approval_invalidated",
                    step_id=step_id, actor="safety",
                    detail={"reason": "skill_or_params_changed"},
                )

    def update_step_approval(self, step_id, approval_status, params_hash=None):
        """Record the approval decision for a step."""
        if approval_status not in STEP_APPROVAL_STATUSES:
            raise ValueError(f"Invalid approval status: {approval_status}")

        with self.connect() as db:
            step = db.execute(
                "SELECT id, mission_id, approval_status FROM mission_steps WHERE id = ?",
                (step_id,),
            ).fetchone()
            if not step:
                raise ValueError("Step not found.")

            prev_status = step["approval_status"]
            now_ts = now()
            db.execute(
                """
                UPDATE mission_steps
                SET approval_status = ?,
                    approval_params_hash = ?,
                    approved_at = ?,
                    blocked_reason = CASE WHEN ? = 'approved' THEN '' ELSE blocked_reason END,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    approval_status,
                    params_hash,
                    now_ts if approval_status == "approved" else None,
                    approval_status,
                    now_ts,
                    step_id,
                ),
            )
            if approval_status == "approved":
                self._record_event_tx(
                    db, step["mission_id"], "approval_granted",
                    step_id=step_id, actor="user",
                    detail={"params_hash": params_hash or ""},
                )
            elif approval_status == "denied":
                self._record_event_tx(
                    db, step["mission_id"], "approval_denied",
                    step_id=step_id, actor="user",
                )
            elif prev_status == "approved" and approval_status == "pending":
                self._record_event_tx(
                    db, step["mission_id"], "approval_invalidated",
                    step_id=step_id, actor="safety",
                    detail={"reason": "reset_to_pending"},
                )

    def increment_step_retry(self, step_id):
        """Increment the retry count and return the step to the pending queue.

        A retried step must be selectable again by ``next_pending_step``;
        leaving it in ``running`` would make the executor treat the mission
        as complete and skip the retry.
        """
        with self.connect() as db:
            step = db.execute(
                "SELECT mission_id, retry_count FROM mission_steps WHERE id = ?",
                (step_id,),
            ).fetchone()
            db.execute(
                """
                UPDATE mission_steps
                SET retry_count = retry_count + 1,
                    status = 'pending',
                    error = '',
                    updated_at = ?
                WHERE id = ? AND status IN ('running', 'pending')
                """,
                (now(), step_id),
            )
            if step:
                self._record_event_tx(
                    db, step["mission_id"], "step_retry", step_id=step_id,
                    actor="executor",
                    detail={"retry_count": (step["retry_count"] or 0) + 1},
                )

    def get_step(self, step_id):
        """Return a single step by ID."""
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM mission_steps WHERE id = ?", (step_id,)
            ).fetchone()
            return self._hydrate_step(row) if row else None

    def get_pending_steps(self, mission_id):
        """Return all pending steps for a mission, ordered by position."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM mission_steps
                WHERE mission_id = ? AND status = 'pending'
                ORDER BY position
            """, (mission_id,)).fetchall()
            return [self._hydrate_step(row) for row in rows]

    def get_steps_by_status(self, mission_id, status):
        """Return all steps for a mission with a given status."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM mission_steps
                WHERE mission_id = ? AND status = ?
                ORDER BY position
            """, (mission_id, status)).fetchall()
            return [self._hydrate_step(row) for row in rows]
