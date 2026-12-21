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
    GOAL_BLOCKED,
    GOAL_CANCELLED,
    GOAL_COMPLETED,
    GOAL_PAUSED,
    GOAL_WAITING,
    PersistentGoalStore,
    ProactiveEngine,
    ProactiveScheduler,
)
from core.intelligence.operational import OperationalSelfAssessment, probe_operational_capabilities
from desktop.controller import (
    STORE_CONFIGURED_EMPTY,
    STORE_LOAD_FAILED,
    STORE_NOT_CONFIGURED,
    STORE_POPULATED,
    STORE_UNAVAILABLE,
)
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
        proactive_scheduler: Optional[ProactiveScheduler] = None,
        store_status: Optional[str] = None,
        store_error: str = "",
        adoption_manager: Optional[Any] = None,
        research_store: Optional[Any] = None,
        pel_store: Optional[Any] = None,
        causal_store: Optional[Any] = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.goal_store = goal_store
        self.world_model = world_model
        self.adoption_manager = adoption_manager
        self.research_store = research_store
        self.pel_store = pel_store
        self.causal_store = causal_store
        self._busy = False
        self._engine: Optional[ProactiveEngine] = None
        self.proactive_scheduler: Optional[ProactiveScheduler] = proactive_scheduler
        self.store_error = store_error
        if self.goal_store is not None:
            self._engine = (
                proactive_scheduler.engine
                if proactive_scheduler is not None
                else ProactiveEngine(self.goal_store)
            )
            if self.proactive_scheduler is None:
                self.proactive_scheduler = ProactiveScheduler(self._engine)
            self.store_status = store_status or self._compute_store_status()
        else:
            self.store_status = store_status or STORE_NOT_CONFIGURED

    def _compute_store_status(self) -> str:
        if self.goal_store is None:
            return self.store_status if self.store_status in (STORE_UNAVAILABLE, STORE_LOAD_FAILED) else STORE_NOT_CONFIGURED
        try:
            return STORE_POPULATED if self.goal_store.list_goals() else STORE_CONFIGURED_EMPTY
        except (OSError, PermissionError) as exc:
            self.store_error = str(exc)
            return STORE_UNAVAILABLE
        except Exception as exc:
            self.store_error = str(exc)
            return STORE_LOAD_FAILED

    def shutdown(self) -> None:
        if self.proactive_scheduler is not None:
            try:
                self.proactive_scheduler.stop()
            except Exception:
                pass

    def allowed_actions_for_goal(self, status: str) -> List[str]:
        if status == GOAL_ACTIVE:
            return ["pause", "complete", "cancel", "abandon"]
        if status in (GOAL_PAUSED, GOAL_WAITING, GOAL_BLOCKED):
            return ["resume", "complete", "cancel", "abandon"]
        return []

    def _get_engine(self) -> Optional[ProactiveEngine]:
        if self.goal_store is None:
            return None
        if self._engine is None or self._engine.store is not self.goal_store:
            self._engine = ProactiveEngine(self.goal_store)
        return self._engine

    def get_briefing_data(self) -> Dict[str, Any]:
        if self.goal_store is None:
            state = self.store_status
            if state == STORE_UNAVAILABLE:
                msg = f"Goal store unavailable: {self.store_error or 'access denied or missing'}."
            elif state == STORE_LOAD_FAILED:
                msg = f"Goal store failed to load: {self.store_error or 'corrupt or incompatible database'}."
            else:
                msg = "No persistent goal store configured. Empty state — zero fabricated goals or deadlines."
            return {
                "empty": (state == STORE_NOT_CONFIGURED),
                "store_status": state,
                "error": self.store_error,
                "text": msg,
                "active_goals": [],
                "pending_tasks": [],
                "blocked_or_overdue": [],
                "recently_completed": [],
                "upcoming_deadlines": [],
                "unresolved_questions": [],
                "resumable_goals": [],
            }
        self.store_status = self._compute_store_status()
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
        rep["adoption_history"] = self.adoption_manager.list_history(limit=10) if self.adoption_manager else []
        return rep

    def get_adoption_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        if self.adoption_manager is None:
            return []
        return self.adoption_manager.list_history(limit=limit)

    def rollback_adopted_strategy(self, strategy_id: str, *, reason: str = "") -> Dict[str, Any]:
        if self.adoption_manager is None:
            return {"rolled_back": False, "reason": "No adoption manager configured."}
        return self.adoption_manager.rollback_strategy(strategy_id, reason=reason)

    def get_research_summary(self, limit: int = 20) -> Dict[str, Any]:
        if self.research_store is None or not getattr(self.research_store, "enabled", False):
            return {"enabled": False, "hypotheses": []}
        return {"enabled": True, "hypotheses": self.research_store.list_hypotheses(limit=limit)}

    def get_pel_summary(self) -> Dict[str, Any]:
        if self.pel_store is None or not hasattr(self.pel_store, "get_summary"):
            return {"enabled": False, "predictions": 0, "errors": 0, "candidate_lessons": 0}
        return self.pel_store.get_summary()

    def get_causal_summary(self) -> Dict[str, Any]:
        if self.causal_store is None or not hasattr(self.causal_store, "get_summary"):
            return {"enabled": False, "hypotheses": 0, "supported": 0, "unresolved": 0, "tests": 0}
        return self.causal_store.get_summary()

    def get_investigation_summary(self, results: Optional[List[Any]] = None) -> Dict[str, Any]:
        items = list(results or [])
        return {
            "count": len(items),
            "resolved": sum(1 for r in items if getattr(r, "resolved", False)),
            "simulation_only": sum(1 for r in items if getattr(r, "simulated_only", False)),
        }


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
        proactive_scheduler: Optional[ProactiveScheduler] = None,
        store_status: Optional[str] = None,
        store_error: str = "",
    ) -> None:
        super().__init__(parent, bg=palette.bg_root)
        self.palette = palette
        self.ctrl = IntelligenceViewController(
            orchestrator=orchestrator,
            goal_store=goal_store,
            world_model=world_model,
            proactive_scheduler=proactive_scheduler,
            store_status=store_status,
            store_error=store_error,
        )
        self._last_candidates: List[Dict[str, Any]] = []
        self._build_ui()
        self.refresh_all()

    def shutdown(self) -> None:
        self.ctrl.shutdown()

    def _build_ui(self) -> None:
        p = self.palette
        header = tk.Frame(self, bg=p.bg_root)
        header.pack(fill="x", padx=22, pady=(16, 8))
        tk.Label(
            header, text="INTELLIGENCE & GOALS",
            font=(FONT_FAMILY, 13, "bold"), fg=p.text_primary, bg=p.bg_root,
        ).pack(side="left")
        self.store_badge = tk.Label(
            header, text="STORE: --",
            font=(FONT_FAMILY, 9), fg=p.text_muted, bg=p.bg_root,
        )
        self.store_badge.pack(side="left", padx=12)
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
        self.feedback_label = tk.Label(
            self, text="", font=(FONT_FAMILY, 9), fg=p.status_ready,
            bg=p.bg_root, anchor="w",
        )
        self.feedback_label.pack(fill="x", padx=24, pady=(0, 4))

        body = tk.Frame(self, bg=p.bg_root)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 16))
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)

        self.briefing_text = self._make_card(body, "DAILY BRIEFING & CONTINUITY", 0, 0)
        self.proactive_frame = self._make_scroll_card(body, "PROACTIVE SUGGESTIONS (NOT EXECUTED)", 0, 1)
        self.goals_frame = self._make_scroll_card(body, "PERSISTENT GOALS & CHECKPOINTS", 1, 0)
        self.status_text = self._make_card(body, "OPERATIONAL STATUS & ROUTINES", 1, 1)

    def _make_scroll_card(self, parent: tk.Frame, title: str, row: int, col: int) -> tk.Frame:
        p = self.palette
        card = tk.Frame(parent, bg=p.bg_card, highlightbackground=p.border, highlightthickness=1)
        card.grid(row=row, column=col, sticky="nsew", padx=6, pady=6)
        tk.Label(
            card, text=title, font=(FONT_FAMILY, 9, "bold"),
            fg=p.silver, bg=p.bg_card, anchor="w",
        ).pack(fill="x", padx=12, pady=(10, 4))
        inner = tk.Frame(card, bg=p.bg_card)
        inner.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        return inner

    def _set_feedback(self, msg: str, *, is_error: bool = False) -> None:
        try:
            self.feedback_label.config(
                text=msg,
                fg=self.palette.status_error if is_error else self.palette.status_ready,
            )
        except (RuntimeError, tk.TclError):
            pass

    def _clear_frame(self, frame: tk.Frame) -> None:
        for child in frame.winfo_children():
            child.destroy()

    def _render_goals(self) -> None:
        p = self.palette
        self._clear_frame(self.goals_frame)
        if self.ctrl.goal_store is None:
            tk.Label(
                self.goals_frame,
                text=f"Store {self.ctrl.store_status}: {self.ctrl.store_error or 'not configured.'}",
                fg=p.text_muted, bg=p.bg_card, anchor="w", justify="left",
            ).pack(fill="x", pady=2)
            return
        try:
            goals = self.ctrl.goal_store.list_goals()
        except Exception as exc:
            tk.Label(
                self.goals_frame, text=f"Failed to load goals: {exc}",
                fg=p.status_error, bg=p.bg_card, anchor="w",
            ).pack(fill="x", pady=2)
            return
        if not goals:
            tk.Label(
                self.goals_frame, text="Store configured (empty) — no stored goals yet.",
                fg=p.text_muted, bg=p.bg_card, anchor="w",
            ).pack(fill="x", pady=2)
            return
        for g in goals[:8]:
            row = tk.Frame(self.goals_frame, bg=p.bg_elevated, pady=4, padx=6)
            row.pack(fill="x", pady=2)
            lbl = f"[{g.status.upper()}] P{g.priority} {g.title}"
            if g.requires_approval:
                lbl += " [APPROVAL]"
            tk.Label(row, text=lbl, fg=p.text_primary, bg=p.bg_elevated, font=(FONT_FAMILY, 9), anchor="w").pack(side="left", fill="x", expand=True)
            for act in self.ctrl.allowed_actions_for_goal(g.status)[:3]:
                tk.Button(
                    row, text=act.title(),
                    command=lambda gid=g.goal_id, a=act: self._on_goal_action(gid, a),
                    bg=p.bg_card, fg=p.accent, relief="flat", padx=6, pady=1,
                    font=(FONT_FAMILY, 8), cursor="hand2",
                ).pack(side="right", padx=2)

    def _on_goal_action(self, goal_id: str, action: str) -> None:
        res = self.ctrl.perform_goal_action(goal_id, action)
        if res.get("ok"):
            self._set_feedback(f"Goal updated: {res.get('state_label', action.upper())}")
        else:
            self._set_feedback(res.get("error", "Action rejected."), is_error=True)
        self.refresh_all()

    def _render_suggestions(self, candidates: List[Dict[str, Any]], error: str = "") -> None:
        p = self.palette
        self._clear_frame(self.proactive_frame)
        if error:
            tk.Label(self.proactive_frame, text=f"Unavailable: {error}", fg=p.status_error, bg=p.bg_card, anchor="w").pack(fill="x")
            return
        if not candidates:
            tk.Label(self.proactive_frame, text="No proactive suggestions right now.", fg=p.text_muted, bg=p.bg_card, anchor="w").pack(fill="x")
            return
        for c in candidates[:6]:
            row = tk.Frame(self.proactive_frame, bg=p.bg_elevated, pady=4, padx=6)
            row.pack(fill="x", pady=2)
            tk.Label(
                row,
                text=f"[L{c['action_level']}] {c['title']} ({c['score']})",
                fg=p.text_primary, bg=p.bg_elevated, font=(FONT_FAMILY, 9), anchor="w",
            ).pack(side="left", fill="x", expand=True)
            key = c["candidate_key"]
            tk.Button(
                row, text="Dismiss", command=lambda k=key: self._on_dismiss(k),
                bg=p.bg_card, fg=p.text_secondary, relief="flat", padx=6, pady=1, font=(FONT_FAMILY, 8),
            ).pack(side="right", padx=2)
            tk.Button(
                row, text="Snooze 1h", command=lambda k=key: self._on_snooze(k),
                bg=p.bg_card, fg=p.accent, relief="flat", padx=6, pady=1, font=(FONT_FAMILY, 8),
            ).pack(side="right", padx=2)

    def _on_dismiss(self, key: str) -> None:
        self.ctrl.dismiss_suggestion(key)
        self._set_feedback("Suggestion dismissed.")
        self._on_proactive_review()

    def _on_snooze(self, key: str) -> None:
        self.ctrl.snooze_suggestion(key, minutes=60)
        self._set_feedback("Suggestion snoozed for 1 hour.")
        self._on_proactive_review()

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
        try:
            self.store_badge.config(text=f"STORE: {self.ctrl.store_status.upper()}")
        except (RuntimeError, tk.TclError):
            pass
        self._set_text(self.briefing_text, brief["text"])
        self._render_goals()

        status = self.ctrl.get_operational_status()
        lines = [status["formatted"]]
        if status.get("authorized_routines"):
            lines.append("Authorized routines: " + ", ".join(status["authorized_routines"]))
        self._set_text(self.status_text, "\n".join(lines))

    def _on_proactive_review(self) -> None:
        res = self.ctrl.run_proactive_review()
        self._last_candidates = list(res.get("candidates") or [])
        self._render_suggestions(self._last_candidates, error=str(res.get("error") or ""))
