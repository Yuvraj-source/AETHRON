"""AETHRON Desktop — Live User Testing Panel (Phase 8.1).

Allows the user to interactively submit natural-language tasks, choose an
execution mode, run/cancel, inspect honest verification status & trace,
save test notes (isolated from World Model/memory), and export sessions.
"""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Optional

from core.testing.live_testing import (
    LIVE_TEST_MODES,
    LiveTestRecord,
    LiveTestingSessionManager,
)
from desktop.theme import ThemePalette

FONT_FAMILY = "Segoe UI"


class LiveTestingPanel(tk.Frame):
    """Compact presentation panel wired to :class:`LiveTestingSessionManager`."""

    def __init__(
        self,
        master: tk.Widget,
        palette: ThemePalette,
        orchestrator: Any,
        *,
        manager: Optional[LiveTestingSessionManager] = None,
    ) -> None:
        super().__init__(master, bg=palette.bg_root)
        self.palette = palette
        self.manager = manager or LiveTestingSessionManager(orchestrator)
        self._cancel_event: Optional[threading.Event] = None
        self._last_record: Optional[LiveTestRecord] = None
        self._build_ui()

    def _build_ui(self) -> None:
        p = self.palette
        header = tk.Frame(self, bg=p.bg_root, padx=20, pady=12)
        header.pack(fill="x")
        tk.Label(
            header, text="Live User Testing", font=(FONT_FAMILY, 15, "bold"),
            fg=p.text_primary, bg=p.bg_root,
        ).pack(side="left")
        self.status_lbl = tk.Label(
            header, text="● Ready (isolated from World Model)",
            font=(FONT_FAMILY, 9), fg=p.text_secondary, bg=p.bg_root,
        )
        self.status_lbl.pack(side="right")

        form = tk.Frame(self, bg=p.bg_card, padx=16, pady=12)
        form.pack(fill="x", padx=20, pady=(0, 8))

        tk.Label(form, text="Task description:", font=(FONT_FAMILY, 9), fg=p.text_secondary, bg=p.bg_card).pack(anchor="w")
        self.task_entry = tk.Entry(form, font=(FONT_FAMILY, 10), bg=p.bg_input, fg=p.text_primary, insertbackground=p.text_primary)
        self.task_entry.pack(fill="x", pady=(4, 8))

        controls = tk.Frame(form, bg=p.bg_card)
        controls.pack(fill="x")
        tk.Label(controls, text="Mode:", font=(FONT_FAMILY, 9), fg=p.text_secondary, bg=p.bg_card).pack(side="left")
        self.mode_var = tk.StringVar(value=LIVE_TEST_MODES[1])
        self.mode_combo = ttk.Combobox(controls, textvariable=self.mode_var, values=list(LIVE_TEST_MODES), state="readonly", width=24)
        self.mode_combo.pack(side="left", padx=(6, 12))

        self.run_btn = tk.Button(controls, text="Run Task", command=self._on_run, bg=p.accent, fg="#000000", relief="flat", padx=12, pady=4)
        self.run_btn.pack(side="left", padx=4)
        self.cancel_btn = tk.Button(controls, text="Cancel", command=self._on_cancel, bg=p.bg_root, fg=p.text_primary, relief="flat", padx=10, pady=4, state="disabled")
        self.cancel_btn.pack(side="left", padx=4)
        self.approve_btn = tk.Button(controls, text="Approve & Run", command=self._on_approve, bg=p.accent, fg="#000000", relief="flat", padx=10, pady=4, state="disabled")
        self.approve_btn.pack(side="left", padx=(12, 4))
        self.deny_btn = tk.Button(controls, text="Deny", command=self._on_deny, bg=p.bg_root, fg=p.text_secondary, relief="flat", padx=10, pady=4, state="disabled")
        self.deny_btn.pack(side="left", padx=2)

        self.export_md_btn = tk.Button(controls, text="Export MD", command=lambda: self._on_export("md"), bg=p.bg_root, fg=p.text_secondary, relief="flat", padx=10, pady=4)
        self.export_md_btn.pack(side="right", padx=2)
        self.export_json_btn = tk.Button(controls, text="Export JSON", command=lambda: self._on_export("json"), bg=p.bg_root, fg=p.text_secondary, relief="flat", padx=10, pady=4)
        self.export_json_btn.pack(side="right", padx=2)

        out_frame = tk.Frame(self, bg=p.bg_root, padx=20, pady=4)
        out_frame.pack(fill="both", expand=True)
        tk.Label(out_frame, text="Result & Execution Trace (honest verification status):", font=(FONT_FAMILY, 9), fg=p.text_secondary, bg=p.bg_root).pack(anchor="w")
        self.trace_text = tk.Text(out_frame, height=14, font=("Consolas", 9), bg=p.bg_card, fg=p.text_primary, relief="flat", wrap="word")
        self.trace_text.pack(fill="both", expand=True, pady=(4, 8))

        notes_frame = tk.Frame(self, bg=p.bg_card, padx=16, pady=10)
        notes_frame.pack(fill="x", padx=20, pady=(0, 14))
        tk.Label(notes_frame, text="User notes (saved to isolated test log only):", font=(FONT_FAMILY, 9), fg=p.text_secondary, bg=p.bg_card).pack(side="left")
        self.notes_entry = tk.Entry(notes_frame, font=(FONT_FAMILY, 9), bg=p.bg_input, fg=p.text_primary, insertbackground=p.text_primary)
        self.notes_entry.pack(side="left", fill="x", expand=True, padx=8)
        self.save_btn = tk.Button(notes_frame, text="Save Record", command=self._on_save, bg=p.bg_root, fg=p.text_primary, relief="flat", padx=10, pady=4, state="disabled")
        self.save_btn.pack(side="right")

    def _on_run(self) -> None:
        task = self.task_entry.get().strip()
        if not task:
            self.status_lbl.configure(text="⚠ Enter a task first")
            return
        mode = self.mode_var.get()
        self._cancel_event = threading.Event()
        self.run_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.save_btn.configure(state="disabled")
        self.status_lbl.configure(text=f"↻ Running ({mode})…")

        def _worker() -> None:
            rec = self.manager.execute_task(task, mode=mode, cancel_event=self._cancel_event)
            self.after(0, lambda: self._display_record(rec))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_cancel(self) -> None:
        if self._cancel_event:
            self._cancel_event.set()
            self.status_lbl.configure(text="⚠ Cancelling…")

    def _on_approve(self) -> None:
        if not self._last_record or not self._last_record.approval_id:
            return
        aid = self._last_record.approval_id
        self.approve_btn.configure(state="disabled")
        self.deny_btn.configure(state="disabled")
        self.status_lbl.configure(text="↻ Executing approved action…")

        def _worker() -> None:
            rec = self.manager.approve_and_resume(aid)
            self.after(0, lambda: self._display_record(rec))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_deny(self) -> None:
        if not self._last_record or not self._last_record.approval_id:
            return
        rec = self.manager.deny_pending_approval(self._last_record.approval_id)
        self._display_record(rec)

    def _display_record(self, rec: LiveTestRecord) -> None:
        self._last_record = rec
        self.run_btn.configure(state="normal")
        self.cancel_btn.configure(state="disabled")
        self.save_btn.configure(state="normal")
        has_apr = bool(rec.approval_id)
        self.approve_btn.configure(state="normal" if has_apr else "disabled")
        self.deny_btn.configure(state="normal" if has_apr else "disabled")
        self.status_lbl.configure(text=f"● {rec.final_status} | {rec.verification_status}")
        self.trace_text.delete("1.0", "end")
        lines = [
            f"Record ID:    {rec.record_id}",
            f"Timestamp:    {rec.timestamp}",
            f"Mode:         {rec.execution_mode}",
            f"Status:       {rec.final_status}",
            f"Verification: {rec.verification_status}",
            f"Strategy:     {rec.strategy}",
            f"Provider:     {rec.model_provider}",
            f"Switches:     {rec.strategy_switches} | Recoveries: {rec.recovery_attempts} | Latency: {rec.latency_s}s",
            f"Errors:       {rec.errors or 'none'}",
            "",
            "Output:",
            rec.output_text or "(no output)",
        ]
        self.trace_text.insert("1.0", "\n".join(lines))

    def _on_save(self) -> None:
        if not self._last_record:
            return
        self.manager.save_record(
            self._last_record,
            observed_outcome=self._last_record.final_status,
            user_notes=self.notes_entry.get().strip(),
        )
        self.status_lbl.configure(text=f"✓ Saved {self._last_record.record_id} ({len(self.manager.list_records())} total)")
        self.notes_entry.delete(0, "end")

    def _on_export(self, fmt: str) -> None:
        ext = ".json" if fmt == "json" else ".md"
        path = filedialog.asksaveasfilename(defaultextension=ext, filetypes=[(fmt.upper(), f"*{ext}")])
        if not path:
            return
        if fmt == "json":
            self.manager.export_json(Path(path))
        else:
            self.manager.export_markdown(Path(path))
        self.status_lbl.configure(text=f"✓ Exported {fmt.upper()}")
