"""Intelligence Interface, Persistent Goal Control & Operational Panel (Phase 6.3 + 6.4).

Reuses AETHRON's existing ``PersistentGoalStore``, ``ProactiveEngine``,
``ProactiveScheduler``, ``AethronOrchestrator``, and ``OperationalSelfAssessment``.
Never duplicates databases, bypasses ``can_resume_safely()``, or promotes
``completed_unverified`` / simulated outcomes to verified.
"""

from __future__ import annotations

import tkinter as tk
from typing import Any, Dict, List, Optional

from core.intelligence.daily_intelligence import (
    GOAL_ABANDONED,
    GOAL_ACTIVE,
    GOAL_CANCELLED,
    GOAL_COMPLETED,
    GOAL_PAUSED,
    PersistentGoalStore,
    ProactiveEngine,
    ProactiveScheduler,
)
from core.intelligence.operational import OperationalSelfAssessment, probe_operational_capabilities
from desktop.theme import ThemePalette

FONT_FAMILY = "Segoe UI"


# ---------------------------------------------------------------------------
# Pure view-model & action helpers (independently unit-testable without Tk)
# ---------------------------------------------------------------------------

def format_verification_label(final_outcome: str, verified: bool, *, simulated: bool = False) -> str:
    """Never visually promote unverified or simulated outcomes to verified."""
    if simulated:
        return "SIMULATED (not real execution)"
    if final_outcome == "completed_verified" and verified:
        return "VERIFIED"
    if final_outcome == "completed_unverified":
        return "UNVERIFIED COMPLETION"
    if final_outcome == "partially_completed":
        return "PARTIAL (unverified)"
    return (final_outcome or "unknown").upper()


class IntelligenceViewController:
    """Thin, safe adapter connecting UI actions to existing Core APIs."""

    def __init__(
        self,
        orchestrator: Optional[Any] = None,
        goal_store: Optional[PersistentGoalStore] = None,
        world_model: Optional[Any] = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.goal_store = goal_store
        self.world_model = world_model
        self._busy = False
        self._engine: Optional[ProactiveEngine] = None
        if self.goal_store is not None:
            self._engine = ProactiveEngine(self.goal_store)

    def _get_engine(self) -> Optional[ProactiveEngine]:
        if self.goal_store is None:
            return None
        if self._engine is None or self._engine.store is not self.goal_store:
            self._engine = ProactiveEngine(self.goal_store)
        return self._engine

    def get_briefing_data(self) -> Dict[str, Any]:
        if self.goal_store is None:
            return {
                "empty": True,
                "text": "No persistent goal store configured. Empty state — zero fabricated goals or deadlines.",
                "active_goals": [],
                "pending_tasks": [],
                "blocked_or_overdue": [],
                "recently_completed": [],
                "upcoming_deadlines": [],
                "unresolved_questions": [],
                "resumable_goals": [],
            }
        if self.orchestrator is not None and hasattr(self.orchestrator, "get_daily_briefing"):
            brief = self.orchestrator.get_daily_briefing(self.goal_store, world_model=self.world_model)
        else:
            brief = self.goal_store.generate_daily_briefing(world_model=self.world_model)
        cont = self.goal_store.get_session_continuity_snapshot(world_model=self.world_model)
        is_empty = not (brief.active_goals or brief.pending_tasks or brief.blocked_or_overdue or brief.recently_completed)
        text = (
            "No stored goals yet. Create a goal to populate your daily briefing."
            if is_empty
            else brief.format_text()
        )
        return {
            "empty": is_empty,
            "text": text,
            "active_goals": brief.active_goals,
            "pending_tasks": brief.pending_tasks,
            "blocked_or_overdue": brief.blocked_or_overdue,
            "recently_completed": brief.recently_completed,
            "upcoming_deadlines": brief.upcoming_deadlines,
            "unresolved_questions": brief.unresolved_questions,
            "resumable_goals": cont["resumable_goals"],
            "needs_confirmation": cont["needs_confirmation"],
            "world_conflicts": cont["world_conflicts"],
        }

    def run_proactive_review(self, trigger_source: str = "goal_review") -> Dict[str, Any]:
        if self._busy:
            return {"ran": False, "candidates": [], "error": "Action already in progress (duplicate prevented)."}
        if self.goal_store is None:
            return {"ran": False, "candidates": [], "error": "No persistent goal store configured."}
        self._busy = True
        try:
            eng = self._get_engine()
            sched = ProactiveScheduler(eng)
            res = sched.trigger(trigger_source, world_model=self.world_model)
            # Attach explicit display status distinguishing suggestions from executed actions.
            for c in res.get("candidates", []):
                c["display_status"] = (
                    "APPROVAL REQUIRED (not executed)"
                    if c.get("requires_approval")
                    else "SUGGESTION (not executed)"
                )
            return res
        except Exception as exc:
            return {"ran": False, "candidates": [], "error": str(exc)}
        finally:
            self._busy = False

    def dismiss_suggestion(self, candidate_key: str) -> bool:
        eng = self._get_engine()
        if eng is None:
            return False
        eng.dismiss(candidate_key)
        return True

    def snooze_suggestion(self, candidate_key: str, minutes: int = 60) -> bool:
        eng = self._get_engine()
        if eng is None:
            return False
        eng.snooze(candidate_key, minutes=minutes)
        return True

    def perform_goal_action(
        self,
        goal_id: str,
        action: str,
        *,
        approved: bool = False,
        current_env_fingerprint: Optional[str] = None,
    ) -> Dict[str, Any]:
        if self.goal_store is None:
            return {"ok": False, "error": "No goal store configured."}
        goal = self.goal_store.get_goal(goal_id)
        if goal is None:
            return {"ok": False, "error": f"Goal '{goal_id}' not found."}

        act = (action or "").strip().lower()
        if act == "resume":
            chk = self.goal_store.can_resume_safely(
                goal_id,
                current_env_fingerprint=current_env_fingerprint,
                approved=approved,
            )
            if not chk["resumable"]:
                return {"ok": False, "error": f"Cannot resume safely: {chk['reason']}"}
            updated = self.goal_store.update_goal_status(goal_id, GOAL_ACTIVE)
            return {"ok": True, "status": updated.status, "checkpoint": chk["checkpoint"], "state_label": "RESUMED"}

        status_map = {
            "pause": GOAL_PAUSED,
            "complete": GOAL_COMPLETED,
            "cancel": GOAL_CANCELLED,
            "abandon": GOAL_ABANDONED,
        }
        if act not in status_map:
            return {"ok": False, "error": f"Invalid lifecycle action: '{action}'."}
        if goal.status in (GOAL_COMPLETED, GOAL_CANCELLED, GOAL_ABANDONED) and act != "complete":
            return {"ok": False, "error": f"Cannot transition '{goal.status}' goal via '{act}'."}
        updated = self.goal_store.update_goal_status(goal_id, status_map[act])
        return {"ok": True, "status": updated.status, "state_label": updated.status.upper()}

    def revoke_routine(self, routine_id: str) -> Dict[str, Any]:
        eng = self._get_engine()
        if eng is None:
            return {"ok": False, "error": "No proactive engine configured."}
        eng.revoke_routine(routine_id)
        return {"ok": True, "authorized_routines": list(eng.settings.authorized_routines)}

    def get_operational_status(self) -> Dict[str, Any]:
        if self.orchestrator is not None and hasattr(self.orchestrator, "get_operational_assessment"):
            osa = self.orchestrator.get_operational_assessment()
        else:
            osa = OperationalSelfAssessment(capabilities=probe_operational_capabilities())
        rep = osa.generate_report()
        rep["formatted"] = osa.format_report()
        eng = self._get_engine()
        rep["authorized_routines"] = list(eng.settings.authorized_routines) if eng else []
        return rep


# ---------------------------------------------------------------------------
# Tkinter Desktop Panel
# ---------------------------------------------------------------------------

class IntelligencePanel(tk.Frame):
    """Dark cinematic Intelligence Dashboard mounted inside AETHRON Desktop."""

    def __init__(
        self,
        parent: tk.Widget,
        palette: ThemePalette,
        orchestrator: Optional[Any] = None,
        goal_store: Optional[PersistentGoalStore] = None,
        world_model: Optional[Any] = None,
    ) -> None:
        super().__init__(parent, bg=palette.bg_root)
        self.palette = palette
        self.ctrl = IntelligenceViewController(
            orchestrator=orchestrator,
            goal_store=goal_store,
            world_model=world_model,
        )
        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        p = self.palette
        header = tk.Frame(self, bg=p.bg_root)
        header.pack(fill="x", padx=22, pady=(16, 8))
        tk.Label(
            header, text="INTELLIGENCE & GOALS",
            font=(FONT_FAMILY, 13, "bold"), fg=p.text_primary, bg=p.bg_root,
        ).pack(side="left")
        tk.Button(
            header, text="Refresh", command=self.refresh_all,
            bg=p.bg_elevated, fg=p.accent, relief="flat", padx=12, pady=4,
            cursor="hand2",
        ).pack(side="right", padx=4)
        tk.Button(
            header, text="Run Proactive Review", command=self._on_proactive_review,
            bg=p.bg_elevated, fg=p.text_primary, relief="flat", padx=12, pady=4,
            cursor="hand2",
        ).pack(side="right", padx=4)

        body = tk.Frame(self, bg=p.bg_root)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 16))
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)

        self.briefing_text = self._make_card(body, "DAILY BRIEFING & CONTINUITY", 0, 0)
        self.proactive_text = self._make_card(body, "PROACTIVE SUGGESTIONS (NOT EXECUTED)", 0, 1)
        self.goals_text = self._make_card(body, "PERSISTENT GOALS & CHECKPOINTS", 1, 0)
        self.status_text = self._make_card(body, "OPERATIONAL STATUS & ROUTINES", 1, 1)

    def _make_card(self, parent: tk.Frame, title: str, row: int, col: int) -> tk.Text:
        p = self.palette
        card = tk.Frame(parent, bg=p.bg_card, highlightbackground=p.border, highlightthickness=1)
        card.grid(row=row, column=col, sticky="nsew", padx=6, pady=6)
        tk.Label(
            card, text=title, font=(FONT_FAMILY, 9, "bold"),
            fg=p.silver, bg=p.bg_card, anchor="w",
        ).pack(fill="x", padx=12, pady=(10, 4))
        txt = tk.Text(
            card, bg=p.bg_card, fg=p.text_secondary, font=(FONT_FAMILY, 9),
            relief="flat", wrap="word", state="disabled", height=8,
        )
        txt.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        return txt

    @staticmethod
    def _set_text(widget: tk.Text, content: str) -> None:
        try:
            widget.config(state="normal")
            widget.delete("1.0", "end")
            widget.insert("1.0", content)
            widget.config(state="disabled")
        except (RuntimeError, tk.TclError):
            pass

    def refresh_all(self) -> None:
        brief = self.ctrl.get_briefing_data()
        self._set_text(self.briefing_text, brief["text"])

        if self.ctrl.goal_store is None:
            self._set_text(self.goals_text, "No persistent goal store configured.")
        else:
            goals = self.ctrl.goal_store.list_goals()
            if not goals:
                self._set_text(self.goals_text, "No stored goals yet.")
            else:
                lines = [
                    f"[{g.status.upper()}] P{g.priority} {g.title}"
                    + (f" (due {g.deadline})" if g.deadline else "")
                    + (" [APPROVAL REQUIRED]" if g.requires_approval else "")
                    for g in goals
                ]
                self._set_text(self.goals_text, "\n".join(lines))

        status = self.ctrl.get_operational_status()
        lines = [status["formatted"]]
        if status.get("authorized_routines"):
            lines.append("Authorized routines: " + ", ".join(status["authorized_routines"]))
        self._set_text(self.status_text, "\n".join(lines))

    def _on_proactive_review(self) -> None:
        res = self.ctrl.run_proactive_review()
        if res.get("error"):
            self._set_text(self.proactive_text, f"Unavailable: {res['error']}")
            return
        cands = res.get("candidates") or []
        if not cands:
            self._set_text(self.proactive_text, "No proactive suggestions right now.")
            return
        lines = [
            f"[{c['display_status']}] {c['title']} (score={c['score']}, level={c['action_level']})\n  {c['rationale']}"
            for c in cands
        ]
        self._set_text(self.proactive_text, "\n\n".join(lines))
