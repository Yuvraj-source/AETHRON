"""AETHRON Desktop v1.1 — refined dark metallic tkinter assistant interface.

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
    STATE_ERROR,
    STATE_EXECUTING_MISSION,
    STATE_LISTENING,
    STATE_READY,
    STATE_SPEAKING,
    STATE_THINKING,
    STATE_UNAVAILABLE,
    STATE_WAITING_APPROVAL,
)
from desktop.settings import VALID_PROVIDERS, VALID_THEMES, VALID_VOICE_MODES
from desktop.theme import ThemePalette, get_theme, state_color

FONT_FAMILY = "Segoe UI"
POLL_INTERVAL_MS = 60
ORB_ACTIVE_MS = 50
ORB_IDLE_MS = 70
ORB_MINIMIZED_MS = 350
MISSION_POLL_MS = 15000


class _OrbCanvas(tk.Canvas):
    """Distinct code-drawn AETHRON presence emblem reflecting real state.

    Geometry per state (restrained, metallic, non-cluttered):
      * ready                — calm breathing halo + precision outer arc ticks
      * thinking             — counter-rotating dual orbital arcs + moving nodes
      * listening            — expanding concentric audio-wave rings
      * speaking             — symmetric rhythmic harmonic bars around core
      * executing_mission    — stepped rotating progress arcs
      * waiting_for_approval — steady breathing double-halo pulse
      * error / unavailable  — restrained split alert ring + dim core
    """

    def __init__(self, master: tk.Misc, palette: ThemePalette, size: int = 52) -> None:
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
        self._angle = 0.0
        self._intensity = 0.0
        self._state = STATE_READY
        self._color = state_color(palette, STATE_READY)
        self._draw()

    @property
    def current_state(self) -> str:
        return self._state

    def set_palette(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.configure(bg=palette.bg_header)
        self._color = state_color(palette, self._state)
        self._draw()

    def set_state(self, state: str) -> None:
        self._state = state
        self._color = state_color(self._palette, state)

    def tick(self) -> None:
        active = self._state != STATE_READY
        target_intensity = 1.0 if active else 0.0
        self._intensity += (target_intensity - self._intensity) * 0.14
        phase_speed = 0.24 if active else 0.07
        angle_speed = 6.0 if self._state in (STATE_THINKING, STATE_EXECUTING_MISSION) else 1.2
        self._phase = (self._phase + phase_speed) % (2.0 * math.pi)
        self._angle = (self._angle + angle_speed) % 360.0
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        c = self._size / 2.0
        p = self._palette
        pulse = (math.sin(self._phase) + 1.0) / 2.0
        s = self._state

        # Subtle metallic base disc
        base_r = c - 3.0
        self.create_oval(
            c - base_r, c - base_r, c + base_r, c + base_r,
            fill=p.bg_card,
            outline=p.border,
            width=1.0,
        )

        if s == STATE_THINKING:
            r1 = c - 5.5
            r2 = c - 10.0
            self.create_arc(
                c - r1, c - r1, c + r1, c + r1,
                start=self._angle, extent=105, style="arc",
                outline=self._color, width=2.0,
            )
            self.create_arc(
                c - r1, c - r1, c + r1, c + r1,
                start=(self._angle + 180) % 360, extent=80, style="arc",
                outline=p.accent_violet, width=1.6,
            )
            self.create_arc(
                c - r2, c - r2, c + r2, c + r2,
                start=(-self._angle * 1.4) % 360, extent=140, style="arc",
                outline=self._color, width=1.5,
            )
            # Orbiting precision node
            rad = math.radians(self._angle)
            nx = c + math.cos(rad) * r1
            ny = c - math.sin(rad) * r1
            self.create_oval(nx - 2.2, ny - 2.2, nx + 2.2, ny + 2.2, fill=p.text_primary, outline="")
            core_r = 5.0 + pulse * 1.6
            self.create_oval(
                c - core_r, c - core_r, c + core_r, c + core_r,
                fill=self._color, outline="",
            )
            return

        if s == STATE_LISTENING:
            wave1 = 10.0 + ((self._phase / (2.0 * math.pi)) * 12.0)
            wave2 = 10.0 + ((((self._phase / (2.0 * math.pi)) + 0.5) % 1.0) * 12.0)
            for wr in (wave1, wave2):
                if wr <= base_r - 0.5:
                    self.create_oval(
                        c - wr, c - wr, c + wr, c + wr,
                        outline=self._color, width=1.4,
                    )
            core_r = 6.5 + pulse * 1.2
            self.create_oval(
                c - core_r, c - core_r, c + core_r, c + core_r,
                fill=p.accent_glow, outline=self._color, width=2.0,
            )
            self.create_oval(c - 3.0, c - 3.0, c + 3.0, c + 3.0, fill=self._color, outline="")
            return

        if s == STATE_SPEAKING:
            bars = (-10, -5, 0, 5, 10)
            for idx, dx in enumerate(bars):
                amp = 4.0 + abs(math.sin(self._phase * 1.4 + idx * 0.9)) * 9.0
                self.create_line(
                    c + dx, c - amp, c + dx, c + amp,
                    fill=self._color if idx % 2 == 0 else p.accent,
                    width=2.6,
                    capstyle="round",
                )
            return

        if s == STATE_EXECUTING_MISSION:
            r1 = c - 6.0
            for offset in (0, 120, 240):
                self.create_arc(
                    c - r1, c - r1, c + r1, c + r1,
                    start=(self._angle + offset) % 360, extent=75,
                    style="arc", outline=self._color, width=2.2,
                )
            self.create_oval(c - 7.5, c - 7.5, c + 7.5, c + 7.5, fill=p.accent_glow, outline=self._color, width=1.2)
            self.create_oval(c - 3.2, c - 3.2, c + 3.2, c + 3.2, fill=self._color, outline="")
            return

        if s == STATE_WAITING_APPROVAL:
            r1 = c - 6.0 - pulse * 1.4
            self.create_oval(
                c - r1, c - r1, c + r1, c + r1,
                outline=self._color, width=2.0,
            )
            d = 7.5 + pulse * 1.0
            self.create_polygon(
                c, c - d, c + d, c, c, c + d, c - d, c,
                fill=p.accent_glow, outline=self._color, width=1.6,
            )
            self.create_oval(c - 2.4, c - 2.4, c + 2.4, c + 2.4, fill=self._color, outline="")
            return

        if s in (STATE_ERROR, STATE_UNAVAILABLE):
            r1 = c - 6.0
            self.create_arc(
                c - r1, c - r1, c + r1, c + r1,
                start=20, extent=140, style="arc",
                outline=self._color, width=2.0,
            )
            self.create_arc(
                c - r1, c - r1, c + r1, c + r1,
                start=200, extent=140, style="arc",
                outline=self._color, width=2.0,
            )
            self.create_line(c - 5.0, c - 5.0, c + 5.0, c + 5.0, fill=self._color, width=2.0, capstyle="round")
            self.create_line(c + 5.0, c - 5.0, c - 5.0, c + 5.0, fill=self._color, width=2.0, capstyle="round")
            return

        # Default: READY — calm metallic breathing core with precision arcs
        outer_r = c - 5.5 + pulse * 0.9
        self.create_arc(
            c - outer_r, c - outer_r, c + outer_r, c + outer_r,
            start=self._angle, extent=90, style="arc",
            outline=p.accent_dim, width=1.5,
        )
        self.create_arc(
            c - outer_r, c - outer_r, c + outer_r, c + outer_r,
            start=(self._angle + 180) % 360, extent=90, style="arc",
            outline=p.accent_dim, width=1.5,
        )
        mid_r = 10.5 + pulse * 1.1
        self.create_oval(
            c - mid_r, c - mid_r, c + mid_r, c + mid_r,
            fill=p.accent_glow, outline=self._color, width=1.6,
        )
        core_r = 4.6 + pulse * 0.6
        self.create_oval(
            c - core_r, c - core_r, c + core_r, c + core_r,
            fill=self._color, outline="",
        )


def _step_icon(status: str, verification: Optional[str] = None) -> str:
    if status == "completed" and verification == "verified":
        return "✓"
    if status == "completed":
        return "○"
    if status == "failed":
        return "✕"
    if status == "blocked":
        return "⚠"
    if status == "running":
        return "↻"
    if status == "skipped":
        return "–"
    return "•"


class AethronDesktopApp:
    """Main window for AETHRON Desktop v1.1."""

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
        self._minimized = False
        self._busy_bar_pos = 0.0
        self._last_assistant_reply = ""
        self._themed_buttons: List[tuple[tk.Button, str]] = []

        self._configure_window()
        self._configure_styles()
        self._build_layout()
        self._bind_shortcuts()
        self._seed_welcome_message()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Unmap>", self._on_unmap)
        self.root.bind("<Map>", self._on_map)

        # Non-blocking startup status checks (NO mic auto-start).
        self.controller.refresh_provider_status()
        self.controller.refresh_missions()

        self._poll_events()
        self._animate_orb()
        self._schedule_mission_poll()

    # -- window & styles -------------------------------------------------

    def _configure_window(self) -> None:
        self.root.title("AETHRON — Personal AI Companion")
        self.root.geometry("1220x780")
        self.root.minsize(880, 580)
        self.root.configure(bg=self.palette.bg_root)

        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - 1220) // 2)
        y = max(0, (sh - 780) // 2)
        self.root.geometry(f"1220x780+{x}+{y}")

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Control-l>", lambda _e: self.controller.clear_conversation())
        self.root.bind("<Control-r>", lambda _e: self.controller.refresh_missions())

    def _on_unmap(self, _event=None) -> None:
        try:
            if self.root.state() == "iconic":
                self._minimized = True
        except tk.TclError:
            pass

    def _on_map(self, _event=None) -> None:
        self._minimized = False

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
        self.header = tk.Frame(self.root, bg=p.bg_header, height=70, padx=18, pady=10)
        self.header.pack(fill="x", side="top")
        self.header.pack_propagate(False)

        self.header_border = tk.Frame(self.root, bg=p.border_subtle, height=1)
        self.header_border.pack(fill="x", side="top")

        self.orb = _OrbCanvas(self.header, p, size=50)
        self.orb.pack(side="left", padx=(0, 14))

        ident = self.controller.identity_summary()
        title_box = tk.Frame(self.header, bg=p.bg_header)
        title_box.pack(side="left")
        self.brand_label = tk.Label(
            title_box,
            text=ident["name"],
            font=(FONT_FAMILY, 15, "bold"),
            fg=p.text_primary,
            bg=p.bg_header,
        )
        self.brand_label.pack(anchor="w")
        self.role_label = tk.Label(
            title_box,
            text=f"{ident['role'].title()}  •  Core Intelligence",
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
            text="○ checking provider…",
            font=(FONT_FAMILY, 9),
            fg=p.text_secondary,
            bg=p.bg_card,
            padx=11,
            pady=5,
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
            padx=11,
            pady=5,
            highlightbackground=p.border,
            highlightthickness=1,
        )
        self.status_badge.pack(side="left")

        # Main body: Sidebar + Chat Workspace
        self.body = tk.Frame(self.root, bg=p.bg_root)
        self.body.pack(fill="both", expand=True)

        self.sidebar = tk.Frame(self.body, bg=p.bg_sidebar, width=304)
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
                padx=8,
                pady=7,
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
                    highlightbackground=p.accent_dim,
                    highlightthickness=1,
                )
            else:
                btn.configure(
                    bg=p.bg_card,
                    fg=p.text_secondary,
                    activebackground=p.bg_hover,
                    activeforeground=p.text_primary,
                    highlightbackground=p.border_subtle,
                    highlightthickness=1,
                )

    def _button_colors(self, kind: str) -> tuple[str, str, str, str]:
        p = self.palette
        if kind == "accent":
            return p.accent_dim, p.text_primary, p.accent, p.accent
        if kind == "danger":
            return "#3A1F24", "#FCA5A5", "#522931", "#6B303A"
        return p.bg_card, p.text_secondary, p.bg_hover, p.border

    def _make_button(
        self,
        parent: tk.Misc,
        text: str,
        command,
        accent: bool = False,
        danger: bool = False,
    ) -> tk.Button:
        kind = "accent" if accent else ("danger" if danger else "normal")
        bg, fg, abg, border = self._button_colors(kind)
        btn = tk.Button(
            parent,
            text=text,
            font=(FONT_FAMILY, 9),
            bg=bg,
            fg=fg,
            activebackground=abg,
            activeforeground=self.palette.text_primary,
            disabledforeground=self.palette.text_muted,
            bd=0,
            padx=10,
            pady=6,
            cursor="hand2",
            highlightbackground=border,
            highlightthickness=1,
            command=command,
        )
        btn.bind("<Enter>", lambda _e, b=btn, k=kind: self._on_btn_hover(b, k, True))
        btn.bind("<Leave>", lambda _e, b=btn, k=kind: self._on_btn_hover(b, k, False))
        self._themed_buttons.append((btn, kind))
        return btn

    def _on_btn_hover(self, btn: tk.Button, kind: str, entering: bool) -> None:
        if str(btn["state"]) == "disabled":
            return
        bg, _fg, abg, _border = self._button_colors(kind)
        btn.configure(bg=abg if entering else bg)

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
            wraplength=250,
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
            wraplength=250,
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
            height=9,
            highlightthickness=0,
            state="disabled",
        )
        self.mission_steps_text.pack(fill="both", expand=True)

        row1 = tk.Frame(frame, bg=p.bg_sidebar)
        row1.pack(fill="x", pady=(0, 4))
        self.btn_mission_start = self._make_button(
            row1, "Start / Resume", self._mission_start_or_resume, accent=True
        )
        self.btn_mission_start.pack(side="left", expand=True, fill="x", padx=(0, 3))
        self.btn_mission_pause = self._make_button(
            row1, "Pause", lambda: self._mission_act("pause")
        )
        self.btn_mission_pause.pack(side="left", expand=True, fill="x", padx=(3, 0))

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

        self.voice_status_lbl = tk.Label(
            info_card,
            text="● Voice ready (push-to-talk only)",
            font=(FONT_FAMILY, 8, "bold"),
            fg=p.status_ready if (caps["stt_available"] or caps["tts_available"]) else p.status_error,
            bg=p.bg_card,
            anchor="w",
        )
        self.voice_status_lbl.pack(fill="x", pady=(0, 4))

        tk.Label(
            info_card,
            text=f"STT: {caps['stt_note']}",
            font=(FONT_FAMILY, 8),
            fg=p.status_approval if caps["stt_available"] else p.status_error,
            bg=p.bg_card,
            wraplength=250,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(0, 3))
        tk.Label(
            info_card,
            text=f"TTS: {caps['tts_note']}",
            font=(FONT_FAMILY, 8),
            fg=p.status_ready if caps["tts_available"] else p.status_error,
            bg=p.bg_card,
            wraplength=250,
            justify="left",
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            info_card,
            text="Mic never activates on launch. Repeat human-speech recognition remains experimental (Phase 2.12).",
            font=(FONT_FAMILY, 8),
            fg=p.text_muted,
            bg=p.bg_card,
            wraplength=250,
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
        self.btn_stop_listen.configure(state="disabled")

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
            tk.Radiobutton(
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
            ).pack(side="left", padx=(0, 12))

        self.btn_test_tts = self._make_button(
            frame, "Test Voice Output (TTS)", self.controller.test_voice_output
        )
        self.btn_test_tts.pack(fill="x", pady=(0, 6))
        if not caps["tts_available"]:
            self.btn_test_tts.configure(state="disabled")

        self.btn_stop_speak = self._make_button(
            frame, "Stop Speaking", self.controller.stop_speaking
        )
        self.btn_stop_speak.pack(fill="x")
        self.btn_stop_speak.configure(state="disabled")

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
            wraplength=250,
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
        ).pack(fill="x", pady=(0, 4))
        self._make_button(
            frame, "Copy Last Reply", self._copy_last_reply
        ).pack(fill="x", pady=(0, 8))

        tk.Label(
            frame,
            text="Shortcuts: Enter to send · Shift+Enter newline · Ctrl+L clear view · Ctrl+R refresh missions.\nAPI keys are never stored in UI settings.",
            font=(FONT_FAMILY, 8),
            fg=p.text_muted,
            bg=p.bg_sidebar,
            wraplength=250,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

    # -- chat area -------------------------------------------------------

    def _build_chat_area(self) -> None:
        p = self.palette

        self.activity_canvas = tk.Canvas(
            self.chat_container,
            height=3,
            bg=p.bg_root,
            highlightthickness=0,
            bd=0,
        )
        self.activity_canvas.pack(fill="x", side="top")

        feed_frame = tk.Frame(self.chat_container, bg=p.bg_root)
        feed_frame.pack(fill="both", expand=True, padx=20, pady=(12, 8))

        self.chat_text = tk.Text(
            feed_frame,
            bg=p.bg_root,
            fg=p.text_primary,
            font=(FONT_FAMILY, 10),
            wrap="word",
            bd=0,
            highlightthickness=0,
            padx=10,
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
        self.dock = tk.Frame(
            self.chat_container,
            bg=p.bg_header,
            padx=20,
            pady=12,
            highlightbackground=p.border_subtle,
            highlightthickness=1,
        )
        self.dock.pack(fill="x", side="bottom")

        self.hint_label = tk.Label(
            self.dock,
            text="",
            font=(FONT_FAMILY, 8, "italic"),
            fg=p.text_muted,
            bg=p.bg_header,
            anchor="w",
        )
        self.hint_label.pack(fill="x", pady=(0, 4))

        input_row = tk.Frame(self.dock, bg=p.bg_header)
        input_row.pack(fill="x")

        self.input_box = tk.Text(
            input_row,
            height=2,
            bg=p.bg_input,
            fg=p.text_primary,
            insertbackground=p.accent,
            font=(FONT_FAMILY, 10),
            wrap="word",
            bd=0,
            padx=12,
            pady=9,
            highlightbackground=p.border,
            highlightthickness=1,
        )
        self.input_box.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.input_box.bind("<Return>", self._on_enter_key)
        self.input_box.bind("<Shift-Return>", lambda e: None)
        self.input_box.bind("<Control-Return>", lambda _e: self._on_send() or "break")

        self.send_btn = tk.Button(
            input_row,
            text="Send",
            font=(FONT_FAMILY, 10, "bold"),
            bg=p.accent_dim,
            fg=p.text_primary,
            activebackground=p.accent,
            activeforeground=p.bg_root,
            bd=0,
            padx=22,
            pady=12,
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
            spacing1=12,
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
            spacing1=5,
            spacing3=8,
        )
        self.chat_text.tag_configure(
            "assistant_header",
            font=(FONT_FAMILY, 9, "bold"),
            foreground=p.status_ready,
            spacing1=12,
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
            spacing1=5,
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
            spacing1=5,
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
                "Ask a question, plan a mission, or explore Voice and Settings in the sidebar."
            ),
            timestamp="",
        )

    # -- message rendering -----------------------------------------------

    def _is_near_bottom(self) -> bool:
        try:
            _, end = self.chat_text.yview()
            return end >= 0.92
        except Exception:
            return True

    def _append_message(
        self, role: str, text: str, timestamp: str = "", is_error: bool = False
    ) -> None:
        stick = role == "user" or self._is_near_bottom()
        self.chat_text.configure(state="normal")
        ts = f"  ·  {timestamp}" if timestamp else ""
        if role == "user":
            self.chat_text.insert("end", f"YOU{ts}\n", "user_header")
            self.chat_text.insert("end", f"{text}\n\n", "user_body")
        else:
            if not is_error and text:
                self._last_assistant_reply = text
            tag = "error_body" if is_error else "assistant_body"
            self.chat_text.insert("end", f"AETHRON{ts}\n", "assistant_header")
            self.chat_text.insert("end", f"{text}\n\n", tag)
        if stick:
            self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def _append_system(self, text: str, level: str = "info", timestamp: str = "") -> None:
        stick = self._is_near_bottom()
        self.chat_text.configure(state="normal")
        prefix = f"[{timestamp}] " if timestamp else ""
        tag = "system_error" if level == "error" else "system_note"
        self.chat_text.insert("end", f"{prefix}{text}\n", tag)
        if stick:
            self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def _clear_chat_display(self) -> None:
        self._last_assistant_reply = ""
        self.chat_text.configure(state="normal")
        self.chat_text.delete("1.0", "end")
        self.chat_text.configure(state="disabled")

    def _copy_last_reply(self) -> None:
        if not self._last_assistant_reply:
            self._append_system("No assistant reply to copy yet.", "info")
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self._last_assistant_reply)
            self._append_system("Last reply copied to clipboard.", "info")
        except Exception as exc:
            self._append_system(f"Could not copy to clipboard: {exc}", "error")

    # -- user actions ----------------------------------------------------

    def _on_enter_key(self, event):
        if event.state & 0x0001:  # Shift held -> newline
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
        p = self.palette
        self._configure_styles()
        self.orb.set_palette(p)
        self._configure_chat_tags()
        self._select_tab(self._active_tab)
        self.send_btn.configure(
            bg=p.accent_dim,
            activebackground=p.accent,
            highlightbackground=p.accent,
        )
        self.input_box.configure(insertbackground=p.accent)
        self.mission_listbox.configure(
            selectbackground=p.accent_glow,
            selectforeground=p.accent,
        )
        self.dock.configure(highlightbackground=p.border_subtle)
        self.header_border.configure(bg=p.border_subtle)
        self.sidebar_border.configure(bg=p.border_subtle)
        for btn, kind in self._themed_buttons:
            bg, fg, abg, border = self._button_colors(kind)
            btn.configure(
                bg=bg,
                fg=fg,
                activebackground=abg,
                highlightbackground=border,
            )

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
                text="Ask AETHRON to plan a mission to get started.",
                fg=self.palette.text_muted,
            )
            self.mission_progress["value"] = 0
            self.btn_mission_start.configure(text="Start / Resume")
            self.btn_mission_pause.configure(state="disabled")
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
        p = self.palette
        total = max(1, mission.get("total_steps", 0))
        done = mission.get("completed", 0)
        pct = int((done / total) * 100) if mission.get("total_steps", 0) else 0
        self.mission_title_lbl.configure(text=mission["title"])

        status = mission["status"]
        status_text = status
        if mission.get("outcome") and mission["outcome"] != status:
            status_text += f" ({mission['outcome']})"

        status_col = {
            "completed": p.status_ready,
            "running": p.status_mission,
            "waiting_for_approval": p.status_approval,
            "awaiting_clarification": p.status_approval,
            "partial_success": p.status_mission,
            "blocked": p.status_error,
            "failed": p.status_error,
            "paused": p.text_secondary,
            "cancelled": p.text_muted,
        }.get(status, p.text_muted)

        self.mission_status_lbl.configure(
            text=f"Status: {status_text}  •  {done}/{mission.get('total_steps', 0)} completed",
            fg=status_col,
        )
        self.mission_progress["value"] = pct

        self.btn_mission_start.configure(
            text="Resume" if status == "paused" else "Start"
        )
        self.btn_mission_pause.configure(
            state="normal" if status in ("running", "waiting_for_approval", "planned", "queued") else "disabled"
        )

        lines: List[str] = []
        if mission.get("goal_text"):
            lines.append(f"Goal: {mission['goal_text']}\n")
        for s in mission.get("steps", []):
            icon = _step_icon(s["status"], s.get("verification_outcome"))
            v = f" [{s['verification_outcome']}]" if s.get("verification_outcome") else ""
            lines.append(f"{icon} {s['position']}. {s['title']} — {s['status']}{v}")
            if s.get("blocked_reason"):
                lines.append(f"    ⚠ {s['blocked_reason']}")
            elif s.get("error"):
                lines.append(f"    ✕ {s['error']}")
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
            if state == STATE_THINKING:
                self.hint_label.configure(text="AETHRON is thinking… you can draft your next message.")
            elif state == STATE_LISTENING:
                self.hint_label.configure(text="Listening for one utterance (push-to-talk)…")
            elif state == STATE_SPEAKING:
                self.hint_label.configure(text="Speaking response via TTS…")
            elif state == STATE_EXECUTING_MISSION:
                self.hint_label.configure(text="Executing mission action…")
            elif state == STATE_WAITING_APPROVAL:
                self.hint_label.configure(text="Mission step waiting for your explicit approval.")
            else:
                self.hint_label.configure(text="")
        elif kind == "voice_state":
            listening = bool(pl.get("listening"))
            speaking = bool(pl.get("speaking"))
            detail = pl.get("detail", "Voice ready")
            caps = self.controller.voice_capabilities()
            self.btn_listen.configure(
                state="normal" if (caps["stt_available"] and not listening) else "disabled"
            )
            self.btn_stop_listen.configure(
                state="normal" if listening else "disabled"
            )
            self.btn_stop_speak.configure(
                state="normal" if speaking else "disabled"
            )
            col = (
                self.palette.status_listening if listening
                else (self.palette.status_speaking if speaking else self.palette.status_ready)
            )
            self.voice_status_lbl.configure(text=f"● {detail}", fg=col)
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
        if self._minimized:
            self.root.after(ORB_MINIMIZED_MS, self._animate_orb)
            return

        self.orb.tick()
        self.activity_canvas.delete("all")
        state = self.controller.state
        if state in (STATE_THINKING, STATE_LISTENING, STATE_SPEAKING, STATE_EXECUTING_MISSION):
            w = max(1, self.activity_canvas.winfo_width())
            seg = max(60, w // 5)
            self._busy_bar_pos = (self._busy_bar_pos + 12) % (w + seg)
            x1 = self._busy_bar_pos - seg
            x2 = self._busy_bar_pos
            col = state_color(self.palette, state)
            self.activity_canvas.create_rectangle(x1, 0, x2, 3, fill=col, outline="")
            delay = ORB_ACTIVE_MS
        else:
            delay = ORB_IDLE_MS
        self.root.after(delay, self._animate_orb)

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
