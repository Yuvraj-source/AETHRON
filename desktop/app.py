"""AETHRON Desktop v1 — dark metallic tkinter assistant interface.

UI presentation layer only. All intelligence, provider switching, mission
management, safety enforcement, and voice execution are delegated to
:class:`desktop.controller.DesktopController`, which runs blocking work off
the UI thread and publishes events consumed via ``root.after()``.
"""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import simpledialog, ttk
from typing import Any, Dict, List, Optional

from desktop.controller import (
    DesktopController,
    DesktopEvent,
    STATE_READY,
)
from desktop.settings import VALID_PROVIDERS, VALID_THEMES, VALID_VOICE_MODES
from desktop.theme import ThemePalette, get_theme, state_color

FONT_FAMILY = "Segoe UI"
POLL_INTERVAL_MS = 60
MISSION_POLL_MS = 15000


class _OrbCanvas(tk.Canvas):
    """Minimal code-drawn AETHRON pulse emblem reflecting real assistant state."""

    def __init__(self, master: tk.Misc, palette: ThemePalette, size: int = 44) -> None:
        super().__init__(
            master,
            width=size,
            height=size,
            bg=palette.bg_header,
            highlightthickness=0,
            bd=0,
        )
        self._palette = palette
        self._size = size
        self._phase = 0.0
        self._state = STATE_READY
        self._color = state_color(palette, STATE_READY)
        self._draw()

    def set_palette(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.configure(bg=palette.bg_header)
        self._color = state_color(palette, self._state)
        self._draw()

    def set_state(self, state: str) -> None:
        self._state = state
        self._color = state_color(self._palette, state)

    def tick(self) -> None:
        speed = 0.09 if self._state == STATE_READY else 0.22
        self._phase = (self._phase + speed) % (2.0 * math.pi)
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        c = self._size / 2.0
        pulse = (math.sin(self._phase) + 1.0) / 2.0
        outer_r = 15.0 + pulse * (2.5 if self._state != STATE_READY else 1.2)
        mid_r = 10.5 + pulse * 0.8
        core_r = 5.5

        self.create_oval(
            c - outer_r, c - outer_r, c + outer_r, c + outer_r,
            outline=self._palette.accent_dim if self._state == STATE_READY else self._color,
            width=1.5,
        )
        self.create_oval(
            c - mid_r, c - mid_r, c + mid_r, c + mid_r,
            fill=self._palette.accent_glow,
            outline=self._color,
            width=1.5,
        )
        self.create_oval(
            c - core_r, c - core_r, c + core_r, c + core_r,
            fill=self._color,
            outline="",
        )


class AethronDesktopApp:
    """Main window for AETHRON Desktop v1."""

    def __init__(
        self,
        controller: Optional[DesktopController] = None,
        root: Optional[tk.Tk] = None,
    ) -> None:
        self.controller = controller or DesktopController()
        self.root = root or tk.Tk()
        self.palette: ThemePalette = get_theme(self.controller.settings.accent_theme)

        self._missions: List[Dict[str, Any]] = []
        self._selected_mission_id: Optional[str] = None
        self._active_tab = "missions"
        self._destroyed = False
        self._busy_bar_pos = 0.0

        self._configure_window()
        self._configure_styles()
        self._build_layout()
        self._seed_welcome_message()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # Kick off non-blocking status probes on startup (NO mic auto-start).
        self.controller.refresh_provider_status()
        self.controller.refresh_missions()

        self._poll_events()
        self._animate_orb()
        self._schedule_mission_poll()

    # -- window & styles -------------------------------------------------

    def _configure_window(self) -> None:
        self.root.title("AETHRON — Personal AI Companion")
        self.root.geometry("1220x780")
        self.root.minsize(980, 640)
        self.root.configure(bg=self.palette.bg_root)

        # Center window on screen when possible.
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - 1220) // 2)
        y = max(0, (sh - 780) // 2)
        self.root.geometry(f"1220x780+{x}+{y}")

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        p = self.palette
        style.configure(
            "Dark.Vertical.TScrollbar",
            background=p.bg_card,
            troughcolor=p.bg_root,
            bordercolor=p.bg_root,
            arrowcolor=p.text_muted,
            relief="flat",
        )
        style.configure(
            "Accent.Horizontal.TProgressbar",
            background=p.accent,
            troughcolor=p.bg_root,
            bordercolor=p.border_subtle,
            lightcolor=p.accent,
            darkcolor=p.accent,
        )

    # -- layout ----------------------------------------------------------

    def _build_layout(self) -> None:
        p = self.palette

        # Header
        self.header = tk.Frame(self.root, bg=p.bg_header, height=64, padx=18, pady=10)
        self.header.pack(fill="x", side="top")
        self.header.pack_propagate(False)

        self.header_border = tk.Frame(self.root, bg=p.border_subtle, height=1)
        self.header_border.pack(fill="x", side="top")

        self.orb = _OrbCanvas(self.header, p, size=42)
        self.orb.pack(side="left", padx=(0, 12))

        ident = self.controller.identity_summary()
        title_box = tk.Frame(self.header, bg=p.bg_header)
        title_box.pack(side="left")
        self.brand_label = tk.Label(
            title_box,
            text=ident["name"],
            font=(FONT_FAMILY, 14, "bold"),
            fg=p.text_primary,
            bg=p.bg_header,
        )
        self.brand_label.pack(anchor="w")
        self.role_label = tk.Label(
            title_box,
            text=f"{ident['role'].title()}  •  Created by {ident['created_by']}",
            font=(FONT_FAMILY, 9),
            fg=p.text_muted,
            bg=p.bg_header,
        )
        self.role_label.pack(anchor="w")

        # Right-side header pills
        self.header_right = tk.Frame(self.header, bg=p.bg_header)
        self.header_right.pack(side="right")

        self.provider_badge = tk.Label(
            self.header_right,
            text="Provider: checking…",
            font=(FONT_FAMILY, 9),
            fg=p.text_secondary,
            bg=p.bg_card,
            padx=10,
            pady=4,
            highlightbackground=p.border,
            highlightthickness=1,
        )
        self.provider_badge.pack(side="left", padx=(0, 8))

        self.status_badge = tk.Label(
            self.header_right,
            text="● Ready",
            font=(FONT_FAMILY, 9, "bold"),
            fg=p.status_ready,
            bg=p.bg_card,
            padx=10,
            pady=4,
            highlightbackground=p.border,
            highlightthickness=1,
        )
        self.status_badge.pack(side="left")

        # Main body: Sidebar + Chat Workspace
        self.body = tk.Frame(self.root, bg=p.bg_root)
        self.body.pack(fill="both", expand=True)

        self.sidebar = tk.Frame(self.body, bg=p.bg_sidebar, width=320)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)

        self.sidebar_border = tk.Frame(self.body, bg=p.border_subtle, width=1)
        self.sidebar_border.pack(side="left", fill="y")

        self._build_sidebar()

        self.chat_container = tk.Frame(self.body, bg=p.bg_root)
        self.chat_container.pack(side="left", fill="both", expand=True)
        self._build_chat_area()

    def _build_sidebar(self) -> None:
        p = self.palette

        # Tab bar
        self.tab_bar = tk.Frame(self.sidebar, bg=p.bg_sidebar, padx=12, pady=12)
        self.tab_bar.pack(fill="x")

        self._tab_buttons: Dict[str, tk.Button] = {}
        for key, label in (
            ("missions", "Missions"),
            ("voice", "Voice"),
            ("settings", "Settings"),
        ):
            btn = tk.Button(
                self.tab_bar,
                text=label,
                font=(FONT_FAMILY, 9, "bold"),
                bd=0,
                padx=10,
                pady=6,
                cursor="hand2",
                command=lambda k=key: self._select_tab(k),
            )
            btn.pack(side="left", expand=True, fill="x", padx=2)
            self._tab_buttons[key] = btn

        self._panel_host = tk.Frame(self.sidebar, bg=p.bg_sidebar, padx=12, pady=4)
        self._panel_host.pack(fill="both", expand=True)

        self._panels: Dict[str, tk.Frame] = {}
        self._build_missions_panel()
        self._build_voice_panel()
        self._build_settings_panel()
        self._select_tab("missions")

    def _select_tab(self, key: str) -> None:
        self._active_tab = key
        p = self.palette
        for name, frame in self._panels.items():
            if name == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for name, btn in self._tab_buttons.items():
            if name == key:
                btn.configure(
                    bg=p.accent_glow,
                    fg=p.accent,
                    activebackground=p.accent_glow,
                    activeforeground=p.accent,
                )
            else:
                btn.configure(
                    bg=p.bg_card,
                    fg=p.text_secondary,
                    activebackground=p.border,
                    activeforeground=p.text_primary,
                )

    def _make_button(
        self,
        parent: tk.Misc,
        text: str,
        command,
        accent: bool = False,
        danger: bool = False,
    ) -> tk.Button:
        p = self.palette
        if accent:
            bg, fg, abg = p.accent_dim, p.text_primary, p.accent
        elif danger:
            bg, fg, abg = "#3A1F24", "#FCA5A5", "#522931"
        else:
            bg, fg, abg = p.bg_card, p.text_secondary, p.border
        return tk.Button(
            parent,
            text=text,
            font=(FONT_FAMILY, 9),
            bg=bg,
            fg=fg,
            activebackground=abg,
            activeforeground=p.text_primary,
            disabledforeground=p.text_muted,
            bd=0,
            padx=10,
            pady=6,
            cursor="hand2",
            highlightbackground=p.border,
            highlightthickness=1,
            command=command,
        )

    # -- missions panel --------------------------------------------------

    def _build_missions_panel(self) -> None:
        p = self.palette
        frame = tk.Frame(self._panel_host, bg=p.bg_sidebar)
        self._panels["missions"] = frame

        header = tk.Frame(frame, bg=p.bg_sidebar)
        header.pack(fill="x", pady=(0, 6))
        tk.Label(
            header,
            text="MISSIONS & TASKS",
            font=(FONT_FAMILY, 8, "bold"),
            fg=p.text_muted,
            bg=p.bg_sidebar,
        ).pack(side="left")
        self._make_button(
            header, "Refresh", self.controller.refresh_missions
        ).pack(side="right")

        self.mission_listbox = tk.Listbox(
            frame,
            height=6,
            bg=p.bg_card,
            fg=p.text_primary,
            selectbackground=p.accent_glow,
            selectforeground=p.accent,
            bd=0,
            highlightbackground=p.border,
            highlightthickness=1,
            font=(FONT_FAMILY, 9),
            activestyle="none",
        )
        self.mission_listbox.pack(fill="x", pady=(0, 8))
        self.mission_listbox.bind("<<ListboxSelect>>", self._on_mission_selected)

        self.mission_detail_card = tk.Frame(
            frame,
            bg=p.bg_card,
            padx=10,
            pady=10,
            highlightbackground=p.border,
            highlightthickness=1,
        )
        self.mission_detail_card.pack(fill="both", expand=True, pady=(0, 8))

        self.mission_title_lbl = tk.Label(
            self.mission_detail_card,
            text="No mission selected",
            font=(FONT_FAMILY, 10, "bold"),
            fg=p.text_primary,
            bg=p.bg_card,
            wraplength=260,
            justify="left",
            anchor="w",
        )
        self.mission_title_lbl.pack(fill="x")

        self.mission_status_lbl = tk.Label(
            self.mission_detail_card,
            text="Ask AETHRON to plan a mission or click Refresh.",
            font=(FONT_FAMILY, 8),
            fg=p.text_muted,
            bg=p.bg_card,
            wraplength=260,
            justify="left",
            anchor="w",
        )
        self.mission_status_lbl.pack(fill="x", pady=(2, 6))

        self.mission_progress = ttk.Progressbar(
            self.mission_detail_card,
            style="Accent.Horizontal.TProgressbar",
            mode="determinate",
            maximum=100,
        )
        self.mission_progress.pack(fill="x", pady=(0, 6))

        self.mission_steps_text = tk.Text(
            self.mission_detail_card,
            bg=p.bg_card,
            fg=p.text_secondary,
            font=(FONT_FAMILY, 8),
            bd=0,
            wrap="word",
            height=10,
            highlightthickness=0,
            state="disabled",
        )
        self.mission_steps_text.pack(fill="both", expand=True)

        # Real mission controls
        row1 = tk.Frame(frame, bg=p.bg_sidebar)
        row1.pack(fill="x", pady=(0, 4))
        self._make_button(
            row1, "Start / Resume", self._mission_start_or_resume, accent=True
        ).pack(side="left", expand=True, fill="x", padx=(0, 3))
        self._make_button(
            row1, "Pause", lambda: self._mission_act("pause")
        ).pack(side="left", expand=True, fill="x", padx=(3, 0))

        row2 = tk.Frame(frame, bg=p.bg_sidebar)
        row2.pack(fill="x", pady=(0, 4))
        self._make_button(
            row2, "Approve Step…", self._mission_approve_step
        ).pack(side="left", expand=True, fill="x", padx=(0, 3))
        self._make_button(
            row2, "Cancel", lambda: self._mission_act("cancel"), danger=True
        ).pack(side="left", expand=True, fill="x", padx=(3, 0))

        row3 = tk.Frame(frame, bg=p.bg_sidebar)
        row3.pack(fill="x", pady=(0, 6))
        self._make_button(
            row3, "Full Report", lambda: self._mission_act("report")
        ).pack(side="left", expand=True, fill="x", padx=(0, 3))
        self._make_button(
            row3, "Recover", lambda: self.controller.run_mission_action("recover")
        ).pack(side="left", expand=True, fill="x", padx=(3, 0))

    # -- voice panel -----------------------------------------------------

    def _build_voice_panel(self) -> None:
        p = self.palette
        frame = tk.Frame(self._panel_host, bg=p.bg_sidebar)
        self._panels["voice"] = frame

        tk.Label(
            frame,
            text="VOICE CONTROLS",
            font=(FONT_FAMILY, 8, "bold"),
            fg=p.text_muted,
            bg=p.bg_sidebar,
        ).pack(anchor="w", pady=(0, 6))

        caps = self.controller.voice_capabilities()
        info_card = tk.Frame(
            frame,
            bg=p.bg_card,
            padx=10,
            pady=10,
            highlightbackground=p.border,
            highlightthickness=1,
        )
        info_card.pack(fill="x", pady=(0, 10))
        tk.Label(
            info_card,
            text=f"STT: {caps['stt_note']}",
            font=(FONT_FAMILY, 8),
            fg=p.status_approval if caps["stt_available"] else p.status_error,
            bg=p.bg_card,
            wraplength=260,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        tk.Label(
            info_card,
            text=f"TTS: {caps['tts_note']}",
            font=(FONT_FAMILY, 8),
            fg=p.status_ready if caps["tts_available"] else p.status_error,
            bg=p.bg_card,
            wraplength=260,
            justify="left",
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            info_card,
            text="Note: Mic never starts automatically on launch. Repeat human-speech accuracy is still experimental (Phase 2.12).",
            font=(FONT_FAMILY, 8),
            fg=p.text_muted,
            bg=p.bg_card,
            wraplength=260,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(6, 0))

        self.btn_listen = self._make_button(
            frame, "Push-to-Talk (Listen)", self.controller.start_listening, accent=True
        )
        self.btn_listen.pack(fill="x", pady=(0, 6))
        if not caps["stt_available"]:
            self.btn_listen.configure(state="disabled")

        self.btn_stop_listen = self._make_button(
            frame, "Stop Listening", self.controller.stop_listening
        )
        self.btn_stop_listen.pack(fill="x", pady=(0, 10))

        self.voice_out_var = tk.BooleanVar(
            value=self.controller.settings.voice_output_enabled
        )
        self.chk_voice_out = tk.Checkbutton(
            frame,
            text="Enable spoken responses (TTS)",
            variable=self.voice_out_var,
            command=lambda: self.controller.set_voice_output(self.voice_out_var.get()),
            bg=p.bg_sidebar,
            fg=p.text_primary,
            selectcolor=p.bg_card,
            activebackground=p.bg_sidebar,
            activeforeground=p.text_primary,
            font=(FONT_FAMILY, 9),
        )
        self.chk_voice_out.pack(anchor="w", pady=(0, 8))

        tk.Label(
            frame,
            text="Voice Mode",
            font=(FONT_FAMILY, 8, "bold"),
            fg=p.text_muted,
            bg=p.bg_sidebar,
        ).pack(anchor="w", pady=(0, 4))

        self.voice_mode_var = tk.StringVar(value=self.controller.settings.voice_mode)
        mode_row = tk.Frame(frame, bg=p.bg_sidebar)
        mode_row.pack(fill="x", pady=(0, 10))
        for mode in VALID_VOICE_MODES:
            rb = tk.Radiobutton(
                mode_row,
                text=mode.title(),
                variable=self.voice_mode_var,
                value=mode,
                command=lambda m=mode: self.controller.set_voice_mode(m),
                bg=p.bg_sidebar,
                fg=p.text_secondary,
                selectcolor=p.bg_card,
                activebackground=p.bg_sidebar,
                activeforeground=p.text_primary,
                font=(FONT_FAMILY, 9),
            )
            rb.pack(side="left", padx=(0, 12))

        self._make_button(
            frame, "Stop Speaking", self.controller.stop_speaking
        ).pack(fill="x")

    # -- settings panel --------------------------------------------------

    def _build_settings_panel(self) -> None:
        p = self.palette
        frame = tk.Frame(self._panel_host, bg=p.bg_sidebar)
        self._panels["settings"] = frame

        tk.Label(
            frame,
            text="INTELLIGENCE PROVIDER",
            font=(FONT_FAMILY, 8, "bold"),
            fg=p.text_muted,
            bg=p.bg_sidebar,
        ).pack(anchor="w", pady=(0, 6))

        self.provider_card = tk.Frame(
            frame,
            bg=p.bg_card,
            padx=10,
            pady=10,
            highlightbackground=p.border,
            highlightthickness=1,
        )
        self.provider_card.pack(fill="x", pady=(0, 8))

        self.provider_detail_lbl = tk.Label(
            self.provider_card,
            text="Checking provider status…",
            font=(FONT_FAMILY, 9),
            fg=p.text_secondary,
            bg=p.bg_card,
            wraplength=260,
            justify="left",
            anchor="w",
        )
        self.provider_detail_lbl.pack(fill="x")

        self.provider_var = tk.StringVar(value=self.controller.settings.provider)
        prov_row = tk.Frame(frame, bg=p.bg_sidebar)
        prov_row.pack(fill="x", pady=(0, 6))
        for pname in VALID_PROVIDERS:
            tk.Radiobutton(
                prov_row,
                text=pname.title(),
                variable=self.provider_var,
                value=pname,
                bg=p.bg_sidebar,
                fg=p.text_secondary,
                selectcolor=p.bg_card,
                activebackground=p.bg_sidebar,
                activeforeground=p.text_primary,
                font=(FONT_FAMILY, 9),
            ).pack(side="left", padx=(0, 12))

        pbtn_row = tk.Frame(frame, bg=p.bg_sidebar)
        pbtn_row.pack(fill="x", pady=(0, 14))
        self._make_button(
            pbtn_row,
            "Switch Provider",
            lambda: self.controller.switch_provider(self.provider_var.get()),
            accent=True,
        ).pack(side="left", expand=True, fill="x", padx=(0, 3))
        self._make_button(
            pbtn_row, "Check", self.controller.refresh_provider_status
        ).pack(side="left", padx=(3, 0))

        tk.Label(
            frame,
            text="ACCENT THEME",
            font=(FONT_FAMILY, 8, "bold"),
            fg=p.text_muted,
            bg=p.bg_sidebar,
        ).pack(anchor="w", pady=(0, 6))

        self.theme_var = tk.StringVar(value=self.controller.settings.accent_theme)
        theme_row = tk.Frame(frame, bg=p.bg_sidebar)
        theme_row.pack(fill="x", pady=(0, 16))
        for tname in VALID_THEMES:
            tk.Radiobutton(
                theme_row,
                text=tname.title(),
                variable=self.theme_var,
                value=tname,
                command=lambda t=tname: self._apply_theme(t),
                bg=p.bg_sidebar,
                fg=p.text_secondary,
                selectcolor=p.bg_card,
                activebackground=p.bg_sidebar,
                activeforeground=p.text_primary,
                font=(FONT_FAMILY, 9),
            ).pack(side="left", padx=(0, 8))

        tk.Label(
            frame,
            text="CONVERSATION",
            font=(FONT_FAMILY, 8, "bold"),
            fg=p.text_muted,
            bg=p.bg_sidebar,
        ).pack(anchor="w", pady=(0, 6))

        self._make_button(
            frame, "Clear Conversation View", self.controller.clear_conversation
        ).pack(fill="x", pady=(0, 6))

        tk.Label(
            frame,
            text="API keys are never stored in UI settings; configure OPENAI_API_KEY in your environment if using OpenAI.",
            font=(FONT_FAMILY, 8),
            fg=p.text_muted,
            bg=p.bg_sidebar,
            wraplength=260,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(6, 0))

    # -- chat area -------------------------------------------------------

    def _build_chat_area(self) -> None:
        p = self.palette

        # Thin activity bar
        self.activity_canvas = tk.Canvas(
            self.chat_container,
            height=3,
            bg=p.bg_root,
            highlightthickness=0,
            bd=0,
        )
        self.activity_canvas.pack(fill="x", side="top")

        # Message transcript + scrollbar
        feed_frame = tk.Frame(self.chat_container, bg=p.bg_root)
        feed_frame.pack(fill="both", expand=True, padx=18, pady=(12, 8))

        self.chat_text = tk.Text(
            feed_frame,
            bg=p.bg_root,
            fg=p.text_primary,
            font=(FONT_FAMILY, 10),
            wrap="word",
            bd=0,
            highlightthickness=0,
            padx=8,
            pady=8,
            spacing1=3,
            spacing3=6,
            state="disabled",
            cursor="arrow",
        )
        scroll = ttk.Scrollbar(
            feed_frame,
            orient="vertical",
            command=self.chat_text.yview,
            style="Dark.Vertical.TScrollbar",
        )
        self.chat_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.chat_text.pack(side="left", fill="both", expand=True)

        self._configure_chat_tags()

        # Input dock
        dock = tk.Frame(
            self.chat_container,
            bg=p.bg_header,
            padx=18,
            pady=12,
            highlightbackground=p.border_subtle,
            highlightthickness=1,
        )
        dock.pack(fill="x", side="bottom")

        self.input_box = tk.Text(
            dock,
            height=2,
            bg=p.bg_input,
            fg=p.text_primary,
            insertbackground=p.accent,
            font=(FONT_FAMILY, 10),
            wrap="word",
            bd=0,
            padx=10,
            pady=8,
            highlightbackground=p.border,
            highlightthickness=1,
        )
        self.input_box.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.input_box.bind("<Return>", self._on_enter_key)
        self.input_box.bind("<Shift-Return>", lambda e: None)

        self.send_btn = tk.Button(
            dock,
            text="Send",
            font=(FONT_FAMILY, 10, "bold"),
            bg=p.accent_dim,
            fg=p.text_primary,
            activebackground=p.accent,
            activeforeground=p.bg_root,
            bd=0,
            padx=20,
            pady=10,
            cursor="hand2",
            highlightbackground=p.accent,
            highlightthickness=1,
            command=self._on_send,
        )
        self.send_btn.pack(side="right")

        self.input_box.focus_set()

    def _configure_chat_tags(self) -> None:
        p = self.palette
        self.chat_text.tag_configure(
            "user_header",
            font=(FONT_FAMILY, 9, "bold"),
            foreground=p.accent,
            spacing1=10,
            lmargin1=10,
            lmargin2=10,
        )
        self.chat_text.tag_configure(
            "user_body",
            font=(FONT_FAMILY, 10),
            foreground=p.text_primary,
            background=p.bg_user_msg,
            lmargin1=14,
            lmargin2=14,
            rmargin=14,
            spacing1=4,
            spacing3=8,
        )
        self.chat_text.tag_configure(
            "assistant_header",
            font=(FONT_FAMILY, 9, "bold"),
            foreground=p.status_ready,
            spacing1=10,
            lmargin1=10,
            lmargin2=10,
        )
        self.chat_text.tag_configure(
            "assistant_body",
            font=(FONT_FAMILY, 10),
            foreground=p.text_primary,
            background=p.bg_assistant_msg,
            lmargin1=14,
            lmargin2=14,
            rmargin=14,
            spacing1=4,
            spacing3=8,
        )
        self.chat_text.tag_configure(
            "error_body",
            font=(FONT_FAMILY, 10),
            foreground=p.status_error,
            background="#22151B",
            lmargin1=14,
            lmargin2=14,
            rmargin=14,
            spacing1=4,
            spacing3=8,
        )
        self.chat_text.tag_configure(
            "system_note",
            font=(FONT_FAMILY, 9, "italic"),
            foreground=p.text_muted,
            lmargin1=14,
            lmargin2=14,
            spacing1=6,
            spacing3=4,
        )
        self.chat_text.tag_configure(
            "system_error",
            font=(FONT_FAMILY, 9, "italic"),
            foreground=p.status_error,
            lmargin1=14,
            lmargin2=14,
            spacing1=6,
            spacing3=4,
        )

    def _seed_welcome_message(self) -> None:
        ident = self.controller.identity_summary()
        self._append_message(
            "assistant",
            (
                f"{ident['name']} online. I'm your {ident['role']}.\n"
                "Ask a question, plan a mission, or check system controls from the sidebar."
            ),
            timestamp="",
        )

    # -- message rendering -----------------------------------------------

    def _append_message(
        self, role: str, text: str, timestamp: str = "", is_error: bool = False
    ) -> None:
        self.chat_text.configure(state="normal")
        ts = f"  {timestamp}" if timestamp else ""
        if role == "user":
            self.chat_text.insert("end", f"YOU{ts}\n", "user_header")
            self.chat_text.insert("end", f"{text}\n\n", "user_body")
        else:
            tag = "error_body" if is_error else "assistant_body"
            self.chat_text.insert("end", f"AETHRON{ts}\n", "assistant_header")
            self.chat_text.insert("end", f"{text}\n\n", tag)
        self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def _append_system(self, text: str, level: str = "info", timestamp: str = "") -> None:
        self.chat_text.configure(state="normal")
        prefix = f"[{timestamp}] " if timestamp else ""
        tag = "system_error" if level == "error" else "system_note"
        self.chat_text.insert("end", f"{prefix}{text}\n", tag)
        self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def _clear_chat_display(self) -> None:
        self.chat_text.configure(state="normal")
        self.chat_text.delete("1.0", "end")
        self.chat_text.configure(state="disabled")

    # -- user actions ----------------------------------------------------

    def _on_enter_key(self, event):
        if event.state & 0x0001:  # Shift held -> allow newline
            return None
        self._on_send()
        return "break"

    def _on_send(self) -> None:
        text = self.input_box.get("1.0", "end").strip()
        if not text:
            return
        self.input_box.delete("1.0", "end")
        self.controller.send_message(text)

    def _on_mission_selected(self, _event=None) -> None:
        sel = self.mission_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        if 0 <= idx < len(self._missions):
            mission = self._missions[idx]
            self._selected_mission_id = mission["id"]
            self._render_mission_detail(mission)

    def _mission_act(self, action: str) -> None:
        if not self._selected_mission_id:
            self._append_system("Select a mission from the list first.", "info")
            return
        self.controller.run_mission_action(action, mission_id=self._selected_mission_id)

    def _mission_start_or_resume(self) -> None:
        if not self._selected_mission_id:
            self._append_system("Select a mission from the list first.", "info")
            return
        selected = next(
            (m for m in self._missions if m["id"] == self._selected_mission_id),
            None,
        )
        action = "resume" if selected and selected["status"] == "paused" else "start"
        self.controller.run_mission_action(action, mission_id=self._selected_mission_id)

    def _mission_approve_step(self) -> None:
        if not self._selected_mission_id:
            self._append_system("Select a mission from the list first.", "info")
            return
        pos = simpledialog.askinteger(
            "Approve Mission Step",
            "Enter the 1-based step number to explicitly approve:",
            parent=self.root,
            minvalue=1,
            maxvalue=50,
        )
        if pos is None:
            return
        self.controller.run_mission_action(
            "approve_step",
            mission_id=self._selected_mission_id,
            step_position=pos,
        )

    def _apply_theme(self, theme_name: str) -> None:
        self.controller.set_accent_theme(theme_name)
        self.palette = get_theme(theme_name)
        self._configure_styles()
        self.orb.set_palette(self.palette)
        self._configure_chat_tags()
        self._select_tab(self._active_tab)
        self.send_btn.configure(
            bg=self.palette.accent_dim,
            activebackground=self.palette.accent,
            highlightbackground=self.palette.accent,
        )
        self.input_box.configure(insertbackground=self.palette.accent)

    # -- rendering updates from controller -------------------------------

    def _render_missions(self, missions: List[Dict[str, Any]]) -> None:
        self._missions = missions
        self.mission_listbox.delete(0, "end")
        selected_idx: Optional[int] = None
        for idx, m in enumerate(missions):
            label = f"[{m['status']}] {m['title']}"
            self.mission_listbox.insert("end", label)
            if m["id"] == self._selected_mission_id:
                selected_idx = idx
        if not missions:
            self._selected_mission_id = None
            self.mission_title_lbl.configure(text="No saved missions")
            self.mission_status_lbl.configure(
                text="Ask AETHRON to plan a mission to get started."
            )
            self.mission_progress["value"] = 0
            self.mission_steps_text.configure(state="normal")
            self.mission_steps_text.delete("1.0", "end")
            self.mission_steps_text.configure(state="disabled")
            return
        if selected_idx is None:
            selected_idx = 0
            self._selected_mission_id = missions[0]["id"]
        self.mission_listbox.selection_set(selected_idx)
        self._render_mission_detail(missions[selected_idx])

    def _render_mission_detail(self, mission: Dict[str, Any]) -> None:
        total = max(1, mission.get("total_steps", 0))
        done = mission.get("completed", 0)
        pct = int((done / total) * 100) if mission.get("total_steps", 0) else 0
        self.mission_title_lbl.configure(text=mission["title"])
        status_text = mission["status"]
        if mission.get("outcome") and mission["outcome"] != status_text:
            status_text += f" ({mission['outcome']})"
        self.mission_status_lbl.configure(
            text=f"Status: {status_text}  •  {done}/{mission.get('total_steps', 0)} completed"
        )
        self.mission_progress["value"] = pct

        lines: List[str] = []
        if mission.get("goal_text"):
            lines.append(f"Goal: {mission['goal_text']}\n")
        for s in mission.get("steps", []):
            v = f" [{s['verification_outcome']}]" if s.get("verification_outcome") else ""
            lines.append(f"{s['position']}. {s['title']} — {s['status']}{v}")
            if s.get("blocked_reason"):
                lines.append(f"   ⚠ {s['blocked_reason']}")
            elif s.get("error"):
                lines.append(f"   ✕ {s['error']}")
        if mission.get("error"):
            lines.append(f"\nNote: {mission['error']}")

        self.mission_steps_text.configure(state="normal")
        self.mission_steps_text.delete("1.0", "end")
        self.mission_steps_text.insert("1.0", "\n".join(lines) if lines else "No steps.")
        self.mission_steps_text.configure(state="disabled")

    def _handle_event(self, event: DesktopEvent) -> None:
        kind = event.kind
        pl = event.payload
        if kind == "message":
            self._append_message(
                pl["role"],
                pl["text"],
                timestamp=pl.get("time", ""),
                is_error=pl.get("is_error", False),
            )
        elif kind == "system_message":
            self._append_system(
                pl["text"],
                level=pl.get("level", "info"),
                timestamp=pl.get("time", ""),
            )
        elif kind == "clear_chat":
            self._clear_chat_display()
        elif kind == "state":
            state = pl["state"]
            detail = pl.get("detail", state)
            col = state_color(self.palette, state)
            self.orb.set_state(state)
            self.status_badge.configure(text=f"● {detail}", fg=col)
        elif kind == "provider":
            name = pl.get("name", "unknown")
            model = pl.get("model", "unknown")
            avail = bool(pl.get("available"))
            reason = pl.get("reason", "")
            dot = "●" if avail else "○"
            col = self.palette.status_ready if avail else self.palette.status_error
            self.provider_badge.configure(text=f"{dot} {name} · {model}", fg=col)
            detail_lines = [
                f"Active: {name}",
                f"Model: {model}",
                f"Status: {'Available' if avail else 'Unavailable'}",
            ]
            if reason:
                detail_lines.append(f"Reason: {reason}")
            self.provider_detail_lbl.configure(
                text="\n".join(detail_lines),
                fg=self.palette.text_secondary if avail else self.palette.status_error,
            )
        elif kind == "missions":
            self._render_missions(pl.get("missions", []))

    # -- event & animation loops -----------------------------------------

    def _poll_events(self) -> None:
        if self._destroyed:
            return
        for event in self.controller.drain_events():
            self._handle_event(event)
        self.root.after(POLL_INTERVAL_MS, self._poll_events)

    def _animate_orb(self) -> None:
        if self._destroyed:
            return
        self.orb.tick()
        self.activity_canvas.delete("all")
        state = self.controller.state
        if state in ("thinking", "listening", "speaking", "executing_mission"):
            w = max(1, self.activity_canvas.winfo_width())
            seg = max(60, w // 5)
            self._busy_bar_pos = (self._busy_bar_pos + 12) % (w + seg)
            x1 = self._busy_bar_pos - seg
            x2 = self._busy_bar_pos
            col = state_color(self.palette, state)
            self.activity_canvas.create_rectangle(x1, 0, x2, 3, fill=col, outline="")
        self.root.after(50, self._animate_orb)

    def _schedule_mission_poll(self) -> None:
        if self._destroyed:
            return
        if self.controller.settings.auto_refresh_missions and (
            self.controller.orchestrator._mission_engine is not None
            or self.controller.orchestrator._mission_executor is not None
        ):
            self.controller.refresh_missions()
        self.root.after(MISSION_POLL_MS, self._schedule_mission_poll)

    # -- lifecycle -------------------------------------------------------

    def _on_close(self) -> None:
        self._destroyed = True
        self.controller.shutdown()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()
