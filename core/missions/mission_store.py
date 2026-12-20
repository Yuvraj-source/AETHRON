"""Persistent mission storage for AETHRON. Standard library only."""

import json
from contextlib import contextmanager
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[2] / "data" / "aethron_missions.db"

MISSION_STATUSES = {
    "queued", "planned", "waiting_for_approval", "running", "paused",
    "completed", "failed", "cancelled"
}
STEP_STATUSES = {"pending", "running", "completed", "failed", "skipped"}
STEP_APPROVAL_STATUSES = {"pending", "approved", "denied"}


def now():
    return datetime.now(timezone.utc).isoformat()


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
            }

            for column, definition in mission_migrations.items():
                if column not in mission_columns:
                    db.execute(
                        f"ALTER TABLE missions ADD COLUMN {column} {definition}"
                    )

    def create_mission(self, title, description="", steps=None,
                       requires_approval=False):
        title = str(title).strip()
        if not title:
            raise ValueError("Mission title cannot be empty.")

        steps = steps or []
        if not isinstance(steps, list):
            raise ValueError("Steps must be a list.")

        mission_id = str(uuid.uuid4())
        timestamp = now()

        with self.connect() as db:
            db.execute("""
                INSERT INTO missions
                (id, title, description, status, requires_approval,
                 created_at, updated_at)
                VALUES (?, ?, ?, 'queued', ?, ?, ?)
            """, (mission_id, title, str(description),
                  int(bool(requires_approval)), timestamp, timestamp))

            for position, step in enumerate(steps, start=1):
                if isinstance(step, str):
                    step = {"title": step}
                if not isinstance(step, dict) or not str(
                    step.get("title", "")
                ).strip():
                    raise ValueError("Every step needs a title.")

                db.execute("""
                    INSERT INTO mission_steps
                    (id, mission_id, position, title, description,
                     status, requires_approval, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                """, (
                    str(uuid.uuid4()), mission_id, position,
                    str(step["title"]).strip(),
                    str(step.get("description", "")),
                    int(bool(step.get("requires_approval", False))),
                    timestamp
                ))

        return self.get_mission(mission_id)

    def get_mission(self, mission_id):
        with self.connect() as db:
            mission = db.execute(
                "SELECT * FROM missions WHERE id = ?", (mission_id,)
            ).fetchone()
            if not mission:
                return None

            result = dict(mission)
            result["requires_approval"] = bool(result["requires_approval"])
            result["steps"] = [
                dict(row) for row in db.execute("""
                    SELECT * FROM mission_steps
                    WHERE mission_id = ? ORDER BY position
                """, (mission_id,)).fetchall()
            ]
            for step in result["steps"]:
                step["requires_approval"] = bool(step["requires_approval"])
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
            return [dict(row) for row in rows]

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
            self._set_mission_status(db, mission_id, "running")

    def pause_mission(self, mission_id):
        with self.connect() as db:
            self._set_mission_status(db, mission_id, "paused")

    def cancel_mission(self, mission_id):
        with self.connect() as db:
            self._set_mission_status(db, mission_id, "cancelled")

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
                SET status = 'running', error = '', updated_at = ?
                WHERE id = ?
            """, (now(), step_id))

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
                    verification_outcome = ?,
                    updated_at = ?
                WHERE id = ?
            """, (
                str(result),
                verification_outcome,
                now_ts,
                step_id,
            ))

            remaining = db.execute("""
                SELECT COUNT(*) FROM mission_steps
                WHERE mission_id = ? AND status NOT IN ('completed', 'skipped')
            """, (step["mission_id"],)).fetchone()[0]

            if remaining == 0:
                db.execute("""
                    UPDATE missions
                    SET status = 'completed', error = '',
                        completed_at = ?, updated_at = ?
                    WHERE id = ?
                """, (now_ts, now_ts, step["mission_id"]))

    def fail_step(self, step_id, error, verification_outcome=None):
        with self.connect() as db:
            step = db.execute("""
                SELECT mission_id FROM mission_steps WHERE id = ?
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
            self._set_mission_status(
                db, step["mission_id"], "failed", str(error)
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
                db.execute("""
                    UPDATE mission_steps
                    SET status = 'pending',
                        approval_status = 'pending',
                        approval_params_hash = NULL,
                        approved_at = NULL,
                        error = 'Interrupted; awaiting review/resume.',
                        updated_at = ?
                    WHERE mission_id = ? AND status = 'running'
                """, (now(), mission_id))
                self._set_mission_status(db, mission_id, "paused")
                recovered.append(mission_id)

        return recovered

    def next_pending_step(self, mission_id):
        with self.connect() as db:
            row = db.execute("""
                SELECT * FROM mission_steps
                WHERE mission_id = ? AND status = 'pending'
                ORDER BY position LIMIT 1
            """, (mission_id,)).fetchone()
            return dict(row) if row else None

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
                SET status = 'completed', completed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now_ts, now_ts, mission_id),
            )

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

    def update_step_approval(self, step_id, approval_status, params_hash=None):
        """Record the approval decision for a step."""
        if approval_status not in STEP_APPROVAL_STATUSES:
            raise ValueError(f"Invalid approval status: {approval_status}")

        with self.connect() as db:
            step = db.execute(
                "SELECT id FROM mission_steps WHERE id = ?", (step_id,)
            ).fetchone()
            if not step:
                raise ValueError("Step not found.")

            now_ts = now()
            db.execute(
                """
                UPDATE mission_steps
                SET approval_status = ?,
                    approval_params_hash = ?,
                    approved_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    approval_status,
                    params_hash,
                    now_ts if approval_status == "approved" else None,
                    now_ts,
                    step_id,
                ),
            )

    def increment_step_retry(self, step_id):
        """Increment the retry count and return the step to the pending queue.

        A retried step must be selectable again by ``next_pending_step``;
        leaving it in ``running`` would make the executor treat the mission
        as complete and skip the retry.
        """
        with self.connect() as db:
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

    def get_step(self, step_id):
        """Return a single step by ID."""
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM mission_steps WHERE id = ?", (step_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_pending_steps(self, mission_id):
        """Return all pending steps for a mission, ordered by position."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM mission_steps
                WHERE mission_id = ? AND status = 'pending'
                ORDER BY position
            """, (mission_id,)).fetchall()
            return [dict(row) for row in rows]

    def get_steps_by_status(self, mission_id, status):
        """Return all steps for a mission with a given status."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM mission_steps
                WHERE mission_id = ? AND status = ?
                ORDER BY position
            """, (mission_id, status)).fetchall()
            return [dict(row) for row in rows]
