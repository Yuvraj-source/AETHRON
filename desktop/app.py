"""AETHRON Desktop — Phase 3.4 Premium Cinematic UI.

Presentation layer only. All intelligence, provider switching, mission
orchestration, safety gating, and voice execution stay inside
:class:`desktop.controller.DesktopController` and the existing AETHRON Core.
"""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import simpledialog, ttk
from typing import Any, Dict, List, Optional

from desktop.akari_greetings import COMPANION_NAME, AkariGreetingManager
from desktop.camera_panel import CameraVisionPanel
from desktop.intelligence_panel import IntelligencePanel
from desktop.live_testing_panel import LiveTestingPanel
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
from desktop.energy_core import EnergyCoreCanvas, SoundwaveCanvas, _AKARI_SANCTUARY_BG_PATH, _PIL_AVAILABLE
from desktop.settings import VALID_PROVIDERS, VALID_THEMES, VALID_VOICE_MODES
from desktop.theme import ThemePalette, get_theme, is_light_theme, is_sakura_theme, state_color, state_label

FONT_FAMILY = "Segoe UI"
POLL_INTERVAL_MS = 60
CORE_ACTIVE_MS = 45
CORE_IDLE_MS = 68
CORE_MINIMIZED_MS = 350
MISSION_POLL_MS = 15000

WELCOME_PROMPTS = ()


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
    """Main window for AETHRON Desktop (Phase 3.4 cinematic redesign)."""

    def __init__(
        self,
        controller: Optional[DesktopController] = None,
        root: Optional[tk.Tk] = None,
    ) -> None:
        self.controller = controller or DesktopController()
        self.root = root or tk.Tk()
        self.palette: ThemePalette = get_theme(self.controller.settings.accent_theme)
        self.greeting_manager = AkariGreetingManager()

        self._missions: List[Dict[str, Any]] = []
        self._selected_mission_id: Optional[str] = None
        self._active_view = "chat"
        self._has_messages = False
        self._destroyed = False
        self._minimized = False
        self._busy_bar_pos = 0.0
        self._last_assistant_reply = ""
        self._themed_buttons: List[tuple[tk.Button, str]] = []
        self._mission_rows: List[tuple[tk.Frame, str]] = []

        self._configure_window()
        self._configure_styles()
        self._build_shell()
        self._bind_shortcuts()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Unmap>", self._on_unmap)
        self.root.bind("<Map>", self._on_map)

        # Non-blocking startup checks (NO microphone auto-start).
        self.controller.refresh_provider_status()
        self.controller.refresh_missions()

        self._poll_events()
        self._animate_loop()
        self._schedule_mission_poll()

    # -- window & styles -------------------------------------------------

    def _on_welcome_resize(self, _event=None) -> None:
        self._update_sanctuary_backdrop(force=False)

    def _norm_to_canvas(self, nx: float, ny: float, geom: tuple[float, float, float, float]) -> tuple[float, float]:
        """Map normalized sanctuary image coordinates (0..1) into canvas pixels."""
        nw, nh, left, top = geom
        return (nx * nw - left, ny * nh - top)

    def _draw_yuvraj_watermark(self, geom: tuple[float, float, float, float], h: int) -> None:
        """Render vertical Japanese katakana 'ユブラジ' cleanly inside the left shoji pane."""
        self._sanctuary_canvas.delete("yuvraj_label")
        if not is_sakura_theme(self.palette):
            return
        light = is_light_theme(self.palette)
        shadow_col = "#F5F0E6" if light else "#120E14"
        fg_col = "#28263A" if light else "#EADEC6"
        font_sz = max(14, min(30, int(round(h * 0.036))))
        letters = "ユブラジ"
        y_start, y_end = 0.25, 0.58
        step = (y_end - y_start) / max(1, len(letters) - 1)
        for idx, ch in enumerate(letters):
            lx, ly = self._norm_to_canvas(0.066, y_start + idx * step, geom)
            self._sanctuary_canvas.create_text(
                lx + 1, ly + 2, text=ch,
                font=("Yu Gothic", font_sz, "bold"),
                fill=shadow_col, tags="yuvraj_label",
            )
            self._sanctuary_canvas.create_text(
                lx, ly, text=ch,
                font=("Yu Gothic", font_sz, "bold"),
                fill=fg_col, tags="yuvraj_label",
            )

    def _draw_welcome_overlay_text(self, cx: float, core_cy: float) -> None:
        """Draw crisp seamless 'AKARI' heading and subtitle over the sanctuary canvas."""
        c = self._sanctuary_canvas
        c.delete("welcome_text")
        if not is_sakura_theme(self.palette):
            return
        light = is_light_theme(self.palette)
        shadow_col = "#F5F0E6" if light else "#0D0A14"
        title_y = core_cy + 114
        sub_y = core_cy + 148
        title_txt = "AKARI"
        sub_txt = 'Say "Hey Akari" or type below.'
        c.create_text(
            cx + 1, title_y + 2, text=title_txt,
            font=(FONT_FAMILY, 27, "bold"),
            fill=shadow_col, tags="welcome_text",
        )
        c.create_text(
            cx, title_y, text=title_txt,
            font=(FONT_FAMILY, 27, "bold"),
            fill=self.palette.text_primary, tags="welcome_text",
        )
        c.create_text(
            cx + 1, sub_y + 1, text=sub_txt,
            font=(FONT_FAMILY, 11),
            fill=shadow_col, tags="welcome_text",
        )
        c.create_text(
            cx, sub_y, text=sub_txt,
            font=(FONT_FAMILY, 11),
            fill=self.palette.text_secondary, tags="welcome_text",
        )

    def _update_sanctuary_backdrop(self, *, force: bool = False) -> None:
        """Render and smoothly resize the Japanese samurai sanctuary backdrop in Sakura modes."""
        if self._destroyed or not hasattr(self, "_sanctuary_canvas"):
            return
        c = self._sanctuary_canvas
        p = self.palette
        w = max(self.welcome_frame.winfo_width(), 640)
        h = max(self.welcome_frame.winfo_height(), 400)
        cx = w / 2.0
        core_sz = 176
        core_cy = max(112.0, h * 0.30)

        if not is_sakura_theme(p) or not _PIL_AVAILABLE or not _AKARI_SANCTUARY_BG_PATH.is_file():
            c.delete("all")
            c.configure(bg=p.bg_root)
            self._sanctuary_photo = None
            self._sanctuary_core_photo = None
            self._sanctuary_geom = None
            self.welcome_core.set_backdrop_photo(None)
            self._welcome_inner.place(x=int(round(cx)), y=int(round(core_cy + 84)), anchor="center")
            self.welcome_core.place(x=int(round(cx)), y=int(round(core_cy)), anchor="center")
            return

        prev_w, prev_h = self._sanctuary_size
        if not force and self._sanctuary_photo is not None and abs(w - prev_w) < 12 and abs(h - prev_h) < 12:
            return
        try:
            from PIL import Image, ImageDraw, ImageFilter, ImageTk

            if self._sanctuary_pil is None:
                self._sanctuary_pil = Image.open(_AKARI_SANCTUARY_BG_PATH).convert("RGB")
            # Cover-fit without distorting aspect ratio.
            src_w, src_h = self._sanctuary_pil.size
            scale = max(w / src_w, h / src_h)
            nw, nh = max(1, int(src_w * scale)), max(1, int(src_h * scale))
            resized = self._sanctuary_pil.resize((nw, nh), Image.Resampling.LANCZOS)
            left = max(0, (nw - w) // 2)
            top = max(0, (nh - h) // 2)
            cropped = resized.crop((left, top, left + w, top + h)).convert("RGBA")

            light = is_light_theme(p)
            if light:
                # Soft warm rice-paper daylight veil so sanctuary remains bright, peaceful, and visible.
                veil = Image.new("RGBA", (w, h), (245, 240, 230, 88))
                cropped = Image.alpha_composite(cropped, veil)
            else:
                # Subtle midnight indigo/plum wash to unify moonlit sanctuary with Dark theme surfaces.
                veil = Image.new("RGBA", (w, h), (23, 24, 43, 38))
                cropped = Image.alpha_composite(cropped, veil)

            # Subtle feathered scrim ONLY behind center text/buttons (never blocking moon/sakura corners).
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            drw = ImageDraw.Draw(overlay)
            rx = min(215, int(w * 0.19))
            scrim_col = (245, 240, 230, 175) if light else (23, 24, 43, 140)
            drw.ellipse(
                (int(cx - rx), int(core_cy + 78), int(cx + rx), int(core_cy + 205)),
                fill=scrim_col,
            )
            overlay = overlay.filter(ImageFilter.GaussianBlur(radius=34))
            composited = Image.alpha_composite(cropped, overlay).convert("RGB")

            self._sanctuary_photo = ImageTk.PhotoImage(composited)
            self._sanctuary_size = (w, h)
            self._sanctuary_geom = (float(nw), float(nh), float(left), float(top))

            # Crop exact matching patch behind EnergyCoreCanvas so zero dark square corners appear.
            x0 = max(0, int(round(cx - core_sz / 2)))
            y0 = max(0, int(round(core_cy - core_sz / 2)))
            patch = composited.crop((x0, y0, x0 + core_sz, y0 + core_sz))
            self._sanctuary_core_photo = ImageTk.PhotoImage(patch)
            self.welcome_core.set_backdrop_photo(self._sanctuary_core_photo)

            c.delete("all")
            c.configure(bg=p.bg_root)
            c.create_image(0, 0, anchor="nw", image=self._sanctuary_photo, tags="bg_img")
            self._draw_yuvraj_watermark(self._sanctuary_geom, h)
            self._draw_welcome_overlay_text(cx, core_cy)

            # Hide opaque boxed frame; float core + quick-action chips cleanly over the scene.
            self._welcome_inner.place_forget()
            self.welcome_core.place(x=int(round(cx)), y=int(round(core_cy)), anchor="center")
        except Exception:
            c.delete("all")
            c.configure(bg=p.bg_root)
            self.welcome_core.set_backdrop_photo(None)

    def _configure_window(self) -> None:
        self.root.title(f"AETHRON · {COMPANION_NAME} — Personal AI Companion")
        self.root.geometry("1240x800")
        self.root.minsize(900, 600)
        self.root.configure(bg=self.palette.bg_root)

        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - 1240) // 2)
        y = max(0, (sh - 800) // 2)
        self.root.geometry(f"1240x800+{x}+{y}")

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
            "Sleek.Vertical.TScrollbar",
            background=p.bg_elevated,
            troughcolor=p.bg_root,
            bordercolor=p.bg_root,
            darkcolor=p.bg_elevated,
            lightcolor=p.bg_card,
            arrowcolor=p.text_muted,
            width=9,
            relief="flat",
        )
        style.map(
            "Sleek.Vertical.TScrollbar",
            background=[("active", p.border), ("pressed", p.accent)],
            troughcolor=[("!disabled", p.bg_root)],
            arrowcolor=[("active", p.text_primary)],
        )
        style.configure(
            "Core.Horizontal.TProgressbar",
            background=p.accent,
            troughcolor=p.bg_elevated,
            bordercolor=p.bg_elevated,
            lightcolor=p.accent,
            darkcolor=p.accent,
            thickness=5,
        )

    def _button_colors(self, kind: str) -> tuple[str, str, str]:
        p = self.palette
        light = is_light_theme(p)
        if kind == "accent":
            if light:
                return "#C58A3A", "#FBF7F0", "#B57424"
            return p.accent_dim, p.text_primary, p.accent
        if kind == "danger":
            if light:
                return "#F6E1E4", "#9F2A38", "#ECD0D5"
            return "#3B202C", "#FDA4AF", "#52293B"
        if kind == "ghost":
            return p.bg_root, p.text_secondary, p.bg_card
        return p.bg_elevated, (p.text_primary if light else p.silver), p.bg_hover

    def _make_btn(
        self,
        parent: tk.Misc,
        text: str,
        command,
        kind: str = "normal",
        padx: int = 14,
        pady: int = 7,
        font_size: int = 9,
        bold: bool = False,
    ) -> tk.Button:
        bg, fg, hbg = self._button_colors(kind)
        weight = "bold" if bold else "normal"
        btn = tk.Button(
            parent,
            text=text,
            font=(FONT_FAMILY, font_size, weight),
            bg=bg,
            fg=fg,
            activebackground=hbg,
            activeforeground=self.palette.text_primary,
            disabledforeground=self.palette.text_muted,
            bd=0,
            relief="flat",
            padx=padx,
            pady=pady,
            cursor="hand2",
            highlightthickness=0,
            command=command,
        )
        btn.bind("<Enter>", lambda _e, b=btn, k=kind: self._on_hover(b, k, True))
        btn.bind("<Leave>", lambda _e, b=btn, k=kind: self._on_hover(b, k, False))
        self._themed_buttons.append((btn, kind))
        return btn

    def _on_hover(self, btn: tk.Button, kind: str, entering: bool) -> None:
        if str(btn["state"]) == "disabled":
            return
        bg, fg, hbg = self._button_colors(kind)
        if kind == "accent" and entering:
            hover_fg = "#FBF7F0" if is_light_theme(self.palette) else self.palette.bg_root
            btn.configure(bg=hbg, fg=hover_fg)
        else:
            btn.configure(bg=hbg if entering else bg, fg=fg)

    # -- shell: rail + header + views ------------------------------------

    def _load_shoji_banner_photo(self, master: Optional[tk.Misc] = None):
        """Load the Light or Dark Japanese shoji decorative banner PNG."""
        if not _PIL_AVAILABLE:
            return None
        from pathlib import Path
        from PIL import Image, ImageTk

        if not hasattr(self, "_shoji_banner_cache"):
            self._shoji_banner_cache = {}
        key = "light" if is_light_theme(self.palette) else "dark"
        if key in self._shoji_banner_cache:
            return self._shoji_banner_cache[key]
        path = Path(__file__).resolve().parent / "assets" / f"shoji_banner_{key}.png"
        if not path.is_file():
            return None
        try:
            img = Image.open(path).convert("RGB")
            photo = ImageTk.PhotoImage(img, master=master or self.root)
            self._shoji_banner_cache[key] = photo
            return photo
        except Exception:
            return None

    def _make_japanese_banner(self, parent: tk.Misc, title: str, subtitle: str = "") -> tk.Canvas:
        """Create a subtle Japanese shoji-lattice + sakura decorative strip for secondary screens."""
        if not hasattr(self, "_japanese_banners"):
            self._japanese_banners = []
        canvas = tk.Canvas(
            parent, height=42, bg=self.palette.bg_root, bd=0, highlightthickness=0,
        )
        self._japanese_banners.append((canvas, title, subtitle))
        self._draw_japanese_banner(canvas, title, subtitle)
        canvas.bind("<Configure>", lambda _e, c=canvas, t=title, s=subtitle: self._draw_japanese_banner(c, t, s))
        return canvas

    def _draw_japanese_banner(self, canvas: tk.Canvas, title: str, subtitle: str) -> None:
        p = self.palette
        canvas.delete("all")
        canvas.configure(bg=p.bg_root)
        photo = self._load_shoji_banner_photo(master=canvas)
        if photo is not None:
            try:
                canvas.create_image(0, 0, anchor="nw", image=photo)
            except tk.TclError:
                pass
        w = max(canvas.winfo_width(), 640)
        canvas.create_line(0, 40, w, 40, fill=p.accent_dim if is_light_theme(p) else p.accent_secondary, width=2)
        canvas.create_text(
            26, 20, anchor="w", text=f"❖  {title}",
            font=(FONT_FAMILY, 11, "bold"), fill=p.text_primary,
        )
        if subtitle:
            canvas.create_text(
                w - 28, 20, anchor="e", text=subtitle,
                font=(FONT_FAMILY, 8), fill=p.text_muted,
            )

    def _refresh_japanese_banners(self) -> None:
        for canvas, title, subtitle in getattr(self, "_japanese_banners", []):
            self._draw_japanese_banner(canvas, title, subtitle)

    def _build_shell(self) -> None:
        p = self.palette

        # Slim left navigation rail
        self.rail = tk.Frame(self.root, bg=p.bg_sidebar, width=78)
        self.rail.pack(side="left", fill="y")
        self.rail.pack_propagate(False)

        self.rail_divider = tk.Frame(self.root, bg=p.border_subtle, width=1)
        self.rail_divider.pack(side="left", fill="y")

        self._nav_buttons: Dict[str, tk.Frame] = {}
        self._nav_labels: Dict[str, tuple[tk.Label, tk.Label, tk.Frame]] = {}

        tk.Frame(self.rail, bg=p.bg_sidebar, height=18).pack(fill="x")
        # Phase 10.16: Calm, minimal primary navigation (4 core destinations).
        # Technical/specialist panels (Voice Studio, Camera, Diagnostics) remain
        # mounted and accessible via Settings -> Tools & Diagnostics.
        for key, icon, caption in (
            ("chat", "◈", "Home"),
            ("missions", "◎", "Activity"),
            ("intelligence", "◇", "Memory"),
            ("settings", "⚙", "Settings"),
        ):
            self._build_nav_item(key, icon, caption)

        # Bottom rail status dot
        self.rail_status_dot = tk.Label(
            self.rail,
            text="●",
            font=(FONT_FAMILY, 11),
            fg=p.status_ready,
            bg=p.bg_sidebar,
        )
        self.rail_status_dot.pack(side="bottom", pady=16)

        # Right side: Header + View Host
        self.main_area = tk.Frame(self.root, bg=p.bg_root)
        self.main_area.pack(side="left", fill="both", expand=True)

        self._build_header()

        self.activity_canvas = tk.Canvas(
            self.main_area, height=2, bg=p.bg_root, highlightthickness=0, bd=0
        )
        self.activity_canvas.pack(fill="x")

        self.view_host = tk.Frame(self.main_area, bg=p.bg_root)
        self.view_host.pack(fill="both", expand=True)

        self._views: Dict[str, tk.Frame] = {}
        self._build_chat_view()
        self._build_missions_view()
        self._build_voice_view()
        self.camera_panel = CameraVisionPanel(
            self.view_host, self.palette, self.controller.orchestrator
        )
        self._views["camera"] = self.camera_panel
        self.intelligence_panel = IntelligencePanel(
            self.view_host,
            self.palette,
            self.controller.orchestrator,
            goal_store=self.controller.goal_store,
            proactive_scheduler=self.controller.proactive_scheduler,
            store_status=self.controller.goal_store_status,
            store_error=self.controller.goal_store_error,
        )
        self._make_japanese_banner(
            self.intelligence_panel, "Memory · Personal Knowledge", "Persistent goals, memories & insights"
        ).pack(fill="x", side="top", before=self.intelligence_panel.winfo_children()[0]) if self.intelligence_panel.winfo_children() else None
        self._views["intelligence"] = self.intelligence_panel
        self.live_testing_panel = LiveTestingPanel(
            self.view_host,
            self.palette,
            self.controller.orchestrator,
        )
        self._views["testing"] = self.live_testing_panel
        self._build_settings_view()
        self._select_view("chat")

    def _build_nav_item(self, key: str, icon: str, caption: str) -> None:
        p = self.palette
        holder = tk.Frame(self.rail, bg=p.bg_sidebar, height=68, cursor="hand2")
        holder.pack(fill="x", pady=2)
        holder.pack_propagate(False)

        indicator = tk.Frame(holder, bg=p.bg_sidebar, width=3)
        indicator.pack(side="left", fill="y", pady=12)

        inner = tk.Frame(holder, bg=p.bg_sidebar)
        inner.pack(expand=True, fill="both")

        icon_lbl = tk.Label(
            inner, text=icon, font=(FONT_FAMILY, 15),
            fg=p.text_muted, bg=p.bg_sidebar, cursor="hand2",
        )
        icon_lbl.pack(pady=(10, 0))
        cap_lbl = tk.Label(
            inner, text=caption, font=(FONT_FAMILY, 8),
            fg=p.text_muted, bg=p.bg_sidebar, cursor="hand2",
        )
        cap_lbl.pack()

        for widget in (holder, inner, icon_lbl, cap_lbl):
            widget.bind("<Button-1>", lambda _e, k=key: self._select_view(k))
        self._nav_buttons[key] = holder
        self._nav_labels[key] = (icon_lbl, cap_lbl, indicator)

    def _select_view(self, key: str) -> None:
        if self._active_view == "camera" and key != "camera" and hasattr(self, "camera_panel"):
            self.camera_panel.stop_if_active()
        self._active_view = key
        p = self.palette
        for name, frame in self._views.items():
            if name == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for name, (icon_lbl, cap_lbl, indicator) in self._nav_labels.items():
            if name == key:
                icon_lbl.configure(fg=p.accent)
                cap_lbl.configure(fg=p.text_primary)
                indicator.configure(bg=p.accent)
            else:
                icon_lbl.configure(fg=p.text_muted)
                cap_lbl.configure(fg=p.text_muted)
                indicator.configure(bg=p.bg_sidebar)

    def _build_header(self) -> None:
        p = self.palette
        self.header = tk.Frame(self.main_area, bg=p.bg_header, height=70, padx=22)
        self.header.pack(fill="x")
        self.header.pack_propagate(False)

        self.header_line = tk.Frame(self.main_area, bg=p.border_subtle, height=1)
        self.header_line.pack(fill="x")

        # Compact persistent energy core indicator
        self.orb = EnergyCoreCanvas(self.header, p, size=38, bg=p.bg_header)
        self.orb.pack(side="left", padx=(0, 12), pady=12)

        ident = self.controller.identity_summary()
        title_box = tk.Frame(self.header, bg=p.bg_header)
        title_box.pack(side="left", pady=10)
        self.brand_lbl = tk.Label(
            title_box, text=ident["name"],
            font=(FONT_FAMILY, 13, "bold"), fg=p.text_primary, bg=p.bg_header,
        )
        self.brand_lbl.pack(anchor="w")
        self.subtitle_lbl = tk.Label(
            title_box, text="Personal AI Companion",
            font=(FONT_FAMILY, 8), fg=p.text_muted, bg=p.bg_header,
        )
        self.subtitle_lbl.pack(anchor="w")

        # Right side: clean minimal provider + live state text
        right = tk.Frame(self.header, bg=p.bg_header)
        right.pack(side="right", pady=10)

        self.provider_badge = tk.Label(
            right,
            text="○ checking…",
            font=(FONT_FAMILY, 9),
            fg=p.text_secondary,
            bg=p.bg_header,
            padx=10,
        )
        self.provider_badge.pack(side="left")

        tk.Label(
            right, text="|", font=(FONT_FAMILY, 9),
            fg=p.border, bg=p.bg_header,
        ).pack(side="left", padx=2)

        self.status_badge = tk.Label(
            right,
            text="● Ready",
            font=(FONT_FAMILY, 9, "bold"),
            fg=p.status_ready,
            bg=p.bg_header,
            padx=10,
        )
        self.status_badge.pack(side="left")

    # -- Chat View (Welcome + Spacious Transcript + Composer) ------------

    def _build_chat_view(self) -> None:
        p = self.palette
        view = tk.Frame(self.view_host, bg=p.bg_root)
        self._views["chat"] = view

        # Welcome / Empty State (shown until first message is sent)
        self.welcome_frame = tk.Frame(view, bg=p.bg_root)
        self.welcome_frame.pack(fill="both", expand=True)

        self._sanctuary_pil = None
        self._sanctuary_photo = None
        self._sanctuary_core_photo = None
        self._sanctuary_size = (0, 0)
        self._sanctuary_geom = None
        self._sanctuary_canvas = tk.Canvas(
            self.welcome_frame, bd=0, highlightthickness=0, bg=p.bg_root,
        )
        self._sanctuary_canvas.place(x=0, y=0, relwidth=1, relheight=1)

        # Fallback clean container used in Default (non-Sakura) theme.
        welcome_inner = tk.Frame(self.welcome_frame, bg=p.bg_root, padx=22, pady=18)
        self._welcome_inner = welcome_inner

        # Direct child of welcome_frame so Sakura mode can float it with zero opaque dark corners.
        self.welcome_core = EnergyCoreCanvas(self.welcome_frame, p, size=176, bg=p.bg_root)

        ident = self.controller.identity_summary()
        self.welcome_title = tk.Label(
            welcome_inner,
            text="AKARI" if is_sakura_theme(p) else ident["name"],
            font=(FONT_FAMILY, 24, "bold"),
            fg=p.text_primary,
            bg=p.bg_root,
        )
        self.welcome_title.pack(pady=(194, 0))
        self.welcome_sub = tk.Label(
            welcome_inner,
            text='Say "Hey Akari" or type below.' if is_sakura_theme(p) else "Personal intelligence online. How can I help?",
            font=(FONT_FAMILY, 11),
            fg=p.text_secondary,
            bg=p.bg_root,
        )
        self.welcome_sub.pack(pady=(4, 12))

        self.welcome_state_lbl = tk.Label(
            self.welcome_frame,
            text="",
            font=(FONT_FAMILY, 9, "bold"),
            fg=p.accent,
            bg=p.bg_root,
        )
        chips = tk.Frame(self.welcome_frame, bg=p.bg_root, bd=0, highlightthickness=0)
        self._welcome_chips = chips

        self.welcome_frame.bind("<Configure>", self._on_welcome_resize)
        self._update_sanctuary_backdrop(force=True)

        # Conversation Feed (hidden until first message)
        self.feed_frame = tk.Frame(view, bg=p.bg_root)
        chat_banner = self._make_japanese_banner(
            self.feed_frame, "Akari · Sanctuary Conversation", "Say \"Hey Akari\" or type below"
        )
        chat_banner.pack(fill="x", side="top")

        feed_body = tk.Frame(self.feed_frame, bg=p.bg_root)
        feed_body.pack(fill="both", expand=True)

        self.chat_text = tk.Text(
            feed_body,
            bg=p.bg_root,
            fg=p.text_primary,
            font=(FONT_FAMILY, 10),
            wrap="word",
            bd=0,
            highlightthickness=0,
            padx=36,
            pady=18,
            spacing1=3,
            spacing2=2,
            spacing3=6,
            state="disabled",
            cursor="arrow",
        )
        scroll = ttk.Scrollbar(
            feed_body,
            orient="vertical",
            command=self.chat_text.yview,
            style="Sleek.Vertical.TScrollbar",
        )
        self.chat_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y", padx=(0, 6))
        self.chat_text.pack(side="left", fill="both", expand=True)
        self._configure_chat_tags()

        # Modern Command Composer (always anchored at bottom)
        composer_outer = tk.Frame(view, bg=p.bg_root, padx=28, pady=16)
        composer_outer.pack(fill="x", side="bottom")

        self.hint_label = tk.Label(
            composer_outer,
            text="",
            font=(FONT_FAMILY, 8),
            fg=p.text_muted,
            bg=p.bg_root,
            anchor="w",
        )
        self.hint_label.pack(fill="x", pady=(0, 5))

        self.composer_bar = tk.Frame(
            composer_outer,
            bg=p.bg_card,
            padx=14,
            pady=10,
            highlightbackground=p.border,
            highlightthickness=1,
        )
        self.composer_bar.pack(fill="x")

        self.input_box = tk.Text(
            self.composer_bar,
            height=2,
            bg=p.bg_card,
            fg=p.text_primary,
            insertbackground=p.accent,
            font=(FONT_FAMILY, 10),
            wrap="word",
            bd=0,
            padx=4,
            pady=4,
            highlightthickness=0,
        )
        self.input_box.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.input_box.bind("<Return>", self._on_enter_key)
        self.input_box.bind("<Shift-Return>", lambda _e: None)
        self.input_box.bind("<Control-Return>", lambda _e: self._on_send() or "break")
        self.input_box.bind("<FocusIn>", lambda _e: self.composer_bar.configure(highlightbackground=self.palette.accent))
        self.input_box.bind("<FocusOut>", lambda _e: self.composer_bar.configure(highlightbackground=self.palette.border))

        ctrl_box = tk.Frame(self.composer_bar, bg=p.bg_card)
        ctrl_box.pack(side="right", anchor="s")

        self.composer_mic_btn = self._make_btn(
            ctrl_box, "🎤", self._toggle_listen_from_composer,
            kind="normal", padx=10, pady=7, font_size=10,
        )
        self.composer_mic_btn.pack(side="left", padx=(0, 6))
        if not self.controller.voice_capabilities()["stt_available"]:
            self.composer_mic_btn.configure(state="disabled")

        self.send_btn = self._make_btn(
            ctrl_box, "Send  ↑", self._on_send,
            kind="accent", padx=16, pady=7, font_size=9, bold=True,
        )
        self.send_btn.pack(side="left")

        self.input_box.focus_set()

    def _show_conversation_feed(self) -> None:
        if not self._has_messages:
            self._has_messages = True
            self.welcome_frame.pack_forget()
            self.feed_frame.pack(fill="both", expand=True, before=self.composer_bar.master)

    def _send_prompt_chip(self, text: str) -> None:
        self.controller.send_message(text)

    def _toggle_listen_from_composer(self) -> None:
        if self.controller.is_listening:
            self.controller.stop_listening()
        else:
            self.controller.start_listening()

    def _configure_chat_tags(self) -> None:
        p = self.palette
        self.chat_text.tag_configure(
            "user_header",
            font=(FONT_FAMILY, 8, "bold"),
            foreground=p.accent_secondary,
            spacing1=14,
            lmargin1=24,
            lmargin2=24,
        )
        self.chat_text.tag_configure(
            "user_body",
            font=(FONT_FAMILY, 10),
            foreground=p.text_primary,
            background=p.bg_user_msg,
            lmargin1=24,
            lmargin2=24,
            rmargin=24,
            spacing1=6,
            spacing3=8,
        )
        self.chat_text.tag_configure(
            "assistant_header",
            font=(FONT_FAMILY, 8, "bold"),
            foreground=p.accent,
            spacing1=14,
            lmargin1=14,
            lmargin2=14,
        )
        self.chat_text.tag_configure(
            "assistant_body",
            font=(FONT_FAMILY, 10),
            foreground=p.text_primary,
            lmargin1=14,
            lmargin2=14,
            rmargin=24,
            spacing1=4,
            spacing3=8,
        )
        self.chat_text.tag_configure(
            "error_body",
            font=(FONT_FAMILY, 10),
            foreground=p.status_error,
            lmargin1=14,
            lmargin2=14,
            rmargin=24,
            spacing1=4,
            spacing3=8,
        )
        self.chat_text.tag_configure(
            "system_note",
            font=(FONT_FAMILY, 8, "italic"),
            foreground=p.text_muted,
            lmargin1=14,
            lmargin2=14,
            spacing1=8,
            spacing3=4,
        )
        self.chat_text.tag_configure(
            "system_error",
            font=(FONT_FAMILY, 8, "italic"),
            foreground=p.status_error,
            lmargin1=14,
            lmargin2=14,
            spacing1=8,
            spacing3=4,
        )

    # -- Missions Control Center View ------------------------------------

    def _build_missions_view(self) -> None:
        p = self.palette
        view = tk.Frame(self.view_host, bg=p.bg_root, padx=24, pady=18)
        self._views["missions"] = view

        top = tk.Frame(view, bg=p.bg_root)
        top.pack(fill="x", pady=(0, 14))
        tk.Label(
            top, text="Mission Control",
            font=(FONT_FAMILY, 16, "bold"), fg=p.text_primary, bg=p.bg_root,
        ).pack(side="left")
        self._make_btn(
            top, "Refresh", self.controller.refresh_missions, kind="normal", padx=12, pady=5
        ).pack(side="right")
        self._make_btn(
            top, "Recover Interrupted",
            lambda: self.controller.run_mission_action("recover"),
            kind="normal", padx=12, pady=5,
        ).pack(side="right", padx=(0, 8))

        cols = tk.Frame(view, bg=p.bg_root)
        cols.pack(fill="both", expand=True)

        # Left list column
        left_col = tk.Frame(cols, bg=p.bg_sidebar, width=280, padx=12, pady=12)
        left_col.pack(side="left", fill="y", padx=(0, 16))
        left_col.pack_propagate(False)

        tk.Label(
            left_col, text="MISSIONS",
            font=(FONT_FAMILY, 8, "bold"), fg=p.text_muted, bg=p.bg_sidebar,
        ).pack(anchor="w", pady=(0, 8))

        self.mission_list_host = tk.Frame(left_col, bg=p.bg_sidebar)
        self.mission_list_host.pack(fill="both", expand=True)

        # Right detail + vertical timeline column
        detail = tk.Frame(cols, bg=p.bg_card, padx=22, pady=18)
        detail.pack(side="left", fill="both", expand=True)

        self.mission_title_lbl = tk.Label(
            detail, text="No mission selected",
            font=(FONT_FAMILY, 14, "bold"), fg=p.text_primary, bg=p.bg_card,
            anchor="w", wraplength=560, justify="left",
        )
        self.mission_title_lbl.pack(fill="x")

        self.mission_status_lbl = tk.Label(
            detail, text="Ask AETHRON to plan a mission in Chat, or click Refresh.",
            font=(FONT_FAMILY, 9), fg=p.text_muted, bg=p.bg_card,
            anchor="w", wraplength=560, justify="left",
        )
        self.mission_status_lbl.pack(fill="x", pady=(4, 10))

        self.mission_progress = ttk.Progressbar(
            detail, style="Core.Horizontal.TProgressbar",
            mode="determinate", maximum=100,
        )
        self.mission_progress.pack(fill="x", pady=(0, 14))

        # Action toolbar
        bar = tk.Frame(detail, bg=p.bg_card)
        bar.pack(fill="x", pady=(0, 14))
        self.btn_mission_start = self._make_btn(
            bar, "Start", self._mission_start_or_resume, kind="accent", bold=True
        )
        self.btn_mission_start.pack(side="left", padx=(0, 6))
        self.btn_mission_pause = self._make_btn(
            bar, "Pause", lambda: self._mission_act("pause")
        )
        self.btn_mission_pause.pack(side="left", padx=(0, 6))
        self._make_btn(
            bar, "Approve Step…", self._mission_approve_step
        ).pack(side="left", padx=(0, 6))
        self._make_btn(
            bar, "Full Report", lambda: self._mission_act("report")
        ).pack(side="left", padx=(0, 6))
        self._make_btn(
            bar, "Cancel", lambda: self._mission_act("cancel"), kind="danger"
        ).pack(side="right")

        # Scrollable vertical step timeline
        timeline_wrap = tk.Frame(detail, bg=p.bg_card)
        timeline_wrap.pack(fill="both", expand=True)

        self.timeline_canvas = tk.Canvas(
            timeline_wrap, bg=p.bg_card, highlightthickness=0, bd=0
        )
        t_scroll = ttk.Scrollbar(
            timeline_wrap, orient="vertical",
            command=self.timeline_canvas.yview,
            style="Sleek.Vertical.TScrollbar",
        )
        self.timeline_canvas.configure(yscrollcommand=t_scroll.set)
        t_scroll.pack(side="right", fill="y")
        self.timeline_canvas.pack(side="left", fill="both", expand=True)

        self.timeline_inner = tk.Frame(self.timeline_canvas, bg=p.bg_card)
        self._timeline_win = self.timeline_canvas.create_window(
            (0, 0), window=self.timeline_inner, anchor="nw"
        )
        self.timeline_inner.bind(
            "<Configure>",
            lambda _e: self.timeline_canvas.configure(scrollregion=self.timeline_canvas.bbox("all")),
        )
        self.timeline_canvas.bind(
            "<Configure>",
            lambda e: self.timeline_canvas.itemconfigure(self._timeline_win, width=e.width),
        )

    # -- Voice Studio View -----------------------------------------------

    def _build_voice_view(self) -> None:
        p = self.palette
        view = tk.Frame(self.view_host, bg=p.bg_root)
        self._views["voice"] = view

        center = tk.Frame(view, bg=p.bg_root)
        center.place(relx=0.5, rely=0.49, anchor="center")

        tk.Label(
            center, text="Voice Studio",
            font=(FONT_FAMILY, 18, "bold"), fg=p.text_primary, bg=p.bg_root,
        ).pack(pady=(0, 6))

        caps = self.controller.voice_capabilities()
        self.voice_status_lbl = tk.Label(
            center,
            text="● Voice ready — push-to-talk only (mic idle)",
            font=(FONT_FAMILY, 9, "bold"),
            fg=p.status_ready if (caps["stt_available"] or caps["tts_available"]) else p.status_error,
            bg=p.bg_root,
        )
        self.voice_status_lbl.pack(pady=(0, 14))

        self.voice_core = EnergyCoreCanvas(center, p, size=168, bg=p.bg_root)
        self.voice_core.pack(pady=(0, 8))

        self.soundwave = SoundwaveCanvas(center, p, width=300, height=34)
        self.soundwave.pack(pady=(0, 18))

        primary_row = tk.Frame(center, bg=p.bg_root)
        primary_row.pack(pady=(0, 14))
        self.btn_listen = self._make_btn(
            primary_row, "  🎤  Push-to-Talk  ", self.controller.start_listening,
            kind="accent", padx=24, pady=11, font_size=10, bold=True,
        )
        self.btn_listen.pack(side="left", padx=6)
        if not caps["stt_available"]:
            self.btn_listen.configure(state="disabled")

        self.btn_stop_listen = self._make_btn(
            primary_row, "Stop Listening", self.controller.stop_listening,
            padx=16, pady=11, font_size=9,
        )
        self.btn_stop_listen.pack(side="left", padx=6)
        self.btn_stop_listen.configure(state="disabled")

        # Secondary controls card
        card = tk.Frame(center, bg=p.bg_card, padx=22, pady=16)
        card.pack(fill="x", pady=(6, 0))

        self.voice_out_var = tk.BooleanVar(
            value=self.controller.settings.voice_output_enabled
        )
        tk.Checkbutton(
            card, text="Enable spoken responses (TTS)",
            variable=self.voice_out_var,
            command=lambda: self.controller.set_voice_output(self.voice_out_var.get()),
            bg=p.bg_card, fg=p.text_primary, selectcolor=p.bg_elevated,
            activebackground=p.bg_card, activeforeground=p.text_primary,
            font=(FONT_FAMILY, 9),
        ).pack(anchor="w", pady=(0, 10))

        mode_row = tk.Frame(card, bg=p.bg_card)
        mode_row.pack(fill="x", pady=(0, 12))
        tk.Label(
            mode_row, text="Voice Mode:",
            font=(FONT_FAMILY, 9, "bold"), fg=p.text_secondary, bg=p.bg_card,
        ).pack(side="left", padx=(0, 10))
        self.voice_mode_var = tk.StringVar(value=self.controller.settings.voice_mode)
        for mode in VALID_VOICE_MODES:
            tk.Radiobutton(
                mode_row, text=mode.title(), variable=self.voice_mode_var, value=mode,
                command=lambda m=mode: self.controller.set_voice_mode(m),
                bg=p.bg_card, fg=p.silver, selectcolor=p.bg_elevated,
                activebackground=p.bg_card, activeforeground=p.text_primary,
                font=(FONT_FAMILY, 9),
            ).pack(side="left", padx=(0, 12))

        tts_row = tk.Frame(card, bg=p.bg_card)
        tts_row.pack(fill="x", pady=(0, 10))
        self.btn_test_tts = self._make_btn(
            tts_row, "Test Voice Output", self.controller.test_voice_output,
            padx=14, pady=6,
        )
        self.btn_test_tts.pack(side="left", padx=(0, 8))
        if not caps["tts_available"]:
            self.btn_test_tts.configure(state="disabled")

        self.btn_stop_speak = self._make_btn(
            tts_row, "Stop Speaking", self.controller.stop_speaking,
            padx=14, pady=6,
        )
        self.btn_stop_speak.pack(side="left")
        self.btn_stop_speak.configure(state="disabled")

        tk.Label(
            card,
            text=f"STT: {caps['stt_note']}\nTTS: {caps['tts_note']}\nMic never activates automatically on launch.",
            font=(FONT_FAMILY, 8), fg=p.text_muted, bg=p.bg_card,
            justify="left", anchor="w", wraplength=390,
        ).pack(fill="x")

    # -- Settings View ---------------------------------------------------

    def _build_settings_view(self) -> None:
        p = self.palette
        view = tk.Frame(self.view_host, bg=p.bg_root)
        self._views["settings"] = view

        self._make_japanese_banner(
            view, "Settings · Sanctuary Preferences", "Light / Dark theme, provider & tools"
        ).pack(fill="x", side="top")

        body = tk.Frame(view, bg=p.bg_root, padx=28, pady=18)
        body.pack(fill="both", expand=True)

        col = tk.Frame(body, bg=p.bg_root)
        col.pack(anchor="n", fill="x", padx=60)

        # Provider card
        pc = tk.Frame(col, bg=p.bg_card, padx=20, pady=16)
        pc.pack(fill="x", pady=(0, 12))
        tk.Label(
            pc, text="INTELLIGENCE PROVIDER",
            font=(FONT_FAMILY, 8, "bold"), fg=p.text_muted, bg=p.bg_card,
        ).pack(anchor="w", pady=(0, 6))
        self.provider_detail_lbl = tk.Label(
            pc, text="Checking provider status…",
            font=(FONT_FAMILY, 9), fg=p.text_secondary, bg=p.bg_card,
            justify="left", anchor="w",
        )
        self.provider_detail_lbl.pack(fill="x", pady=(0, 10))

        self.provider_var = tk.StringVar(value=self.controller.settings.provider)
        pr = tk.Frame(pc, bg=p.bg_card)
        pr.pack(fill="x")
        for pname in VALID_PROVIDERS:
            tk.Radiobutton(
                pr, text=pname.title(), variable=self.provider_var, value=pname,
                bg=p.bg_card, fg=p.silver, selectcolor=p.bg_elevated,
                activebackground=p.bg_card, activeforeground=p.text_primary,
                font=(FONT_FAMILY, 9),
            ).pack(side="left", padx=(0, 16))
        self._make_btn(
            pr, "Switch Provider",
            lambda: self.controller.switch_provider(self.provider_var.get()),
            kind="accent", bold=True, padx=14, pady=6,
        ).pack(side="right")
        self._make_btn(
            pr, "Check Status", self.controller.refresh_provider_status,
            padx=12, pady=6,
        ).pack(side="right", padx=(0, 8))

        tk.Label(
            pc, text="API keys are read from environment variables and are never shown or stored here.",
            font=(FONT_FAMILY, 8), fg=p.text_muted, bg=p.bg_card,
        ).pack(anchor="w", pady=(10, 0))

        # Appearance card
        ac = tk.Frame(col, bg=p.bg_card, padx=20, pady=16)
        ac.pack(fill="x", pady=(0, 12))
        tk.Label(
            ac, text="APPEARANCE",
            font=(FONT_FAMILY, 8, "bold"), fg=p.text_muted, bg=p.bg_card,
        ).pack(anchor="w", pady=(0, 8))
        current_theme = self.controller.settings.accent_theme
        if current_theme in ("sakura", "sakura_dark"):
            current_theme = "sakura_dark"
        elif current_theme != "sakura_light":
            current_theme = "sakura_light"
        self.theme_var = tk.StringVar(value=current_theme)
        tr = tk.Frame(ac, bg=p.bg_card)
        tr.pack(fill="x")
        # User-facing appearance selector: cohesive Japanese Light and Dark themes.
        for tvalue, tlabel in (("sakura_light", "Light"), ("sakura_dark", "Dark")):
            tk.Radiobutton(
                tr, text=tlabel, variable=self.theme_var, value=tvalue,
                command=lambda t=tvalue: self._apply_theme(t),
                bg=p.bg_card, fg=p.silver, selectcolor=p.bg_elevated,
                activebackground=p.bg_card, activeforeground=p.text_primary,
                font=(FONT_FAMILY, 9),
            ).pack(side="left", padx=(0, 18))

        # Conversation & shortcuts card
        cc = tk.Frame(col, bg=p.bg_card, padx=20, pady=16)
        cc.pack(fill="x")
        tk.Label(
            cc, text="CONVERSATION & SHORTCUTS",
            font=(FONT_FAMILY, 8, "bold"), fg=p.text_muted, bg=p.bg_card,
        ).pack(anchor="w", pady=(0, 8))
        cr = tk.Frame(cc, bg=p.bg_card)
        cr.pack(fill="x", pady=(0, 10))
        self._make_btn(
            cr, "Clear Conversation View", self.controller.clear_conversation, padx=14, pady=6
        ).pack(side="left", padx=(0, 8))
        self._make_btn(
            cr, "Copy Last Reply", self._copy_last_reply, padx=14, pady=6
        ).pack(side="left")
        tk.Label(
            cc,
            text="Enter: Send   ·   Shift+Enter: Newline   ·   Ctrl+L: Clear view   ·   Ctrl+R: Refresh activity\nClearing conversation does not delete saved long-term memories.",
            font=(FONT_FAMILY, 8), fg=p.text_muted, bg=p.bg_card, justify="left", anchor="w",
        ).pack(anchor="w")

        # Tools & Diagnostics card (relocated secondary/technical panels)
        tc = tk.Frame(col, bg=p.bg_card, padx=20, pady=16)
        tc.pack(fill="x", pady=(12, 0))
        tk.Label(
            tc, text="TOOLS & DIAGNOSTICS",
            font=(FONT_FAMILY, 8, "bold"), fg=p.text_muted, bg=p.bg_card,
        ).pack(anchor="w", pady=(0, 8))
        tr_tools = tk.Frame(tc, bg=p.bg_card)
        tr_tools.pack(fill="x")
        self._make_btn(
            tr_tools, "Voice Studio", lambda: self._select_view("voice"), padx=14, pady=6
        ).pack(side="left", padx=(0, 8))
        self._make_btn(
            tr_tools, "Camera & Vision", lambda: self._select_view("camera"), padx=14, pady=6
        ).pack(side="left", padx=(0, 8))
        self._make_btn(
            tr_tools, "Live Diagnostics", lambda: self._select_view("testing"), padx=14, pady=6
        ).pack(side="left")
        tk.Label(
            tc,
            text="Advanced controls are kept here so the main Home screen stays calm and voice-first.",
            font=(FONT_FAMILY, 8), fg=p.text_muted, bg=p.bg_card, justify="left", anchor="w",
        ).pack(anchor="w", pady=(8, 0))

        # Background Voice Companion card (transparent Windows startup + privacy mute)
        vc = tk.Frame(col, bg=p.bg_card, padx=20, pady=16)
        vc.pack(fill="x", pady=(12, 0))
        tk.Label(
            vc, text="BACKGROUND VOICE COMPANION",
            font=(FONT_FAMILY, 8, "bold"), fg=p.text_muted, bg=p.bg_card,
        ).pack(anchor="w", pady=(0, 6))
        self.companion_status_lbl = tk.Label(
            vc, text="Checking background voice service…",
            font=(FONT_FAMILY, 9), fg=p.text_secondary, bg=p.bg_card, anchor="w",
        )
        self.companion_status_lbl.pack(fill="x", pady=(0, 8))

        from core.voice.windows_startup import is_startup_enabled
        self.startup_var = tk.BooleanVar(value=is_startup_enabled())
        self.keep_service_var = tk.BooleanVar(
            value=bool(getattr(self.controller.settings, "keep_voice_service_running", True))
        )
        self.mic_enabled_var = tk.BooleanVar(
            value=bool(getattr(self.controller.settings, "mic_enabled", True))
        )

        tk.Checkbutton(
            vc, text="Microphone enabled (100% local wake standby — no cloud audio)",
            variable=self.mic_enabled_var,
            command=lambda: self.controller.set_mic_enabled(self.mic_enabled_var.get()),
            bg=p.bg_card, fg=p.text_primary, selectcolor=p.bg_elevated,
            activebackground=p.bg_card, activeforeground=p.text_primary,
            font=(FONT_FAMILY, 9),
        ).pack(anchor="w")
        tk.Checkbutton(
            vc, text="Keep voice companion running when UI closes",
            variable=self.keep_service_var,
            command=lambda: self.controller.set_keep_voice_service_running(self.keep_service_var.get()),
            bg=p.bg_card, fg=p.text_primary, selectcolor=p.bg_elevated,
            activebackground=p.bg_card, activeforeground=p.text_primary,
            font=(FONT_FAMILY, 9),
        ).pack(anchor="w")
        tk.Checkbutton(
            vc, text="Launch Akari voice service automatically at Windows login",
            variable=self.startup_var,
            command=self._toggle_windows_startup,
            bg=p.bg_card, fg=p.text_primary, selectcolor=p.bg_elevated,
            activebackground=p.bg_card, activeforeground=p.text_primary,
            font=(FONT_FAMILY, 9),
        ).pack(anchor="w", pady=(0, 8))

        vbtn_row = tk.Frame(vc, bg=p.bg_card)
        vbtn_row.pack(fill="x")
        self._make_btn(
            vbtn_row, "Start Service", self._start_companion_from_ui,
            kind="accent", bold=True, padx=12, pady=6,
        ).pack(side="left", padx=(0, 8))
        self._make_btn(
            vbtn_row, "Stop Service", self._stop_companion_from_ui,
            kind="danger", padx=12, pady=6,
        ).pack(side="left", padx=(0, 8))
        self._make_btn(
            vbtn_row, "Restart Service", self._restart_companion_from_ui,
            padx=12, pady=6,
        ).pack(side="left", padx=(0, 8))
        self._make_btn(
            vbtn_row, "Refresh Status", self._refresh_companion_status_ui,
            padx=12, pady=6,
        ).pack(side="left", padx=(0, 8))
        self._make_btn(
            vbtn_row, "Test Mic (0.5s)", self._test_mic_from_ui,
            padx=12, pady=6,
        ).pack(side="left", padx=(0, 8))
        self._make_btn(
            vbtn_row, "Test TTS", self.controller.test_voice_output,
            padx=12, pady=6,
        ).pack(side="left", padx=(0, 8))
        self._make_btn(
            vbtn_row, "Floating Orb", self._launch_floating_orb_ui,
            padx=12, pady=6,
        ).pack(side="left")
        self.voice_diag_lbl = tk.Label(
            vc, text="",
            font=(FONT_FAMILY, 8), fg=p.text_muted, bg=p.bg_card,
            justify="left", anchor="w", wraplength=640,
        )
        self.voice_diag_lbl.pack(fill="x", pady=(8, 0))
        self._refresh_companion_status_ui()

    def _test_mic_from_ui(self) -> None:
        if hasattr(self, "voice_diag_lbl"):
            self.voice_diag_lbl.configure(text="Probing microphone (0.5s)…")

        def _probe():
            diag = self.controller.run_voice_diagnostics(probe_mic=True)
            cands = diag.get("mic_candidates") or []
            mic_str = (
                f"[{cands[0]['id']}] {cands[0]['name']} ({cands[0]['api']})"
                if cands else "None detected"
            )
            cap = diag.get("mic_capture")
            cap_str = (
                f"captured {cap['bytes']}B, rms={cap['rms']}, peak={cap['peak']}"
                if cap else (diag.get("error") or "no audio captured")
            )
            text = (
                f"Mic: {mic_str} · {cap_str}\n"
                f"Wake: {'Ready' if diag.get('wake_model_exists') else 'Missing'} ({diag.get('wake_aliases')} aliases) · "
                f"STT: {'Ready' if diag.get('stt_available') else 'Missing'} · "
                f"TTS: {diag.get('tts_backend')}"
            )
            self.root.after(0, lambda: self.voice_diag_lbl.configure(text=text) if not self._destroyed else None)

        import threading
        threading.Thread(target=_probe, daemon=True).start()

    def _toggle_windows_startup(self) -> None:
        from core.voice.windows_startup import disable_startup, enable_startup
        res = enable_startup() if self.startup_var.get() else disable_startup()
        if not res.get("ok"):
            self.startup_var.set(bool(res.get("enabled", False)))
        self._refresh_companion_status_ui()

    def _start_companion_from_ui(self) -> None:
        self.controller.start_companion_service()
        self._refresh_companion_status_ui()

    def _stop_companion_from_ui(self) -> None:
        self.controller.stop_companion_service()
        self._refresh_companion_status_ui()

    def _restart_companion_from_ui(self) -> None:
        self.controller.restart_companion_service()
        self._refresh_companion_status_ui()

    def _launch_floating_orb_ui(self) -> None:
        from desktop.akari_orb import spawn_floating_orb
        spawn_floating_orb()

    def _refresh_companion_status_ui(self) -> None:
        if not hasattr(self, "companion_status_lbl"):
            return
        try:
            st = self.controller.companion_status()
            svc = st.get("service")
            startup_on = bool((st.get("startup") or {}).get("enabled"))
            if st.get("service_running") and isinstance(svc, dict):
                mic_open = "OPEN" if svc.get("mic_stream_open") else "CLOSED"
                wake_run = "RUNNING" if svc.get("wake_listener_running") else "STOPPED"
                last_wake = svc.get("last_wake_at") or "none"
                last_phrase = svc.get("last_wake_phrase") or "—"
                last_err = svc.get("last_mic_error") or "none"
                mic_dev = svc.get("mic_device") or "default"
                out_dev = svc.get("output_device") or "default"
                tts_b = svc.get("tts_backend") or "unknown"
                rms = svc.get("last_rms", 0.0)
                last_tx = svc.get("last_transcript") or "—"
                txt = (
                    f"● Mic stream: {mic_open} · Wake detector: {wake_run} · "
                    f"State: {str(svc.get('state', '')).upper()} · PID {svc.get('pid')}\n"
                    f"Input: {mic_dev} (rms={rms}) · Output: {out_dev}\n"
                    f"Last wake: {last_wake} ({last_phrase}) · Last transcript: {last_tx}\n"
                    f"STT: {'Ready' if svc.get('stt_ready') else 'Missing'} · TTS: {tts_b} · "
                    f"Last error: {last_err} · Startup: {'Enabled' if startup_on else 'Off'}"
                )
            else:
                txt = (
                    f"○ Background runtime: STOPPED · Mic stream: CLOSED · Wake detector: STOPPED · "
                    f"Startup: {'Enabled' if startup_on else 'Off'}"
                )
            self.companion_status_lbl.configure(text=txt)
        except Exception as exc:
            self.companion_status_lbl.configure(text=f"Status unavailable: {exc}")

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
        self._show_conversation_feed()
        stick = role == "user" or self._is_near_bottom()
        self.chat_text.configure(state="normal")
        ts = f"   {timestamp}" if timestamp else ""
        if role == "user":
            self.chat_text.insert("end", f"YOU{ts}\n", "user_header")
            self.chat_text.insert("end", f"{text}\n\n", "user_body")
        else:
            if not is_error and text:
                self._last_assistant_reply = text
            tag = "error_body" if is_error else "assistant_body"
            self.chat_text.insert("end", f"◈ AETHRON{ts}\n", "assistant_header")
            self.chat_text.insert("end", f"{text}\n\n", tag)
        if stick:
            self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def _append_system(self, text: str, level: str = "info", timestamp: str = "") -> None:
        self._show_conversation_feed()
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
        self._has_messages = False
        self.feed_frame.pack_forget()
        self.welcome_frame.pack(fill="both", expand=True, before=self.composer_bar.master)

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
        if event.state & 0x0001:
            return None
        self._on_send()
        return "break"

    def _on_send(self) -> None:
        text = self.input_box.get("1.0", "end").strip()
        if not text:
            return
        self.input_box.delete("1.0", "end")
        self.controller.send_message(text)

    def _select_mission(self, mission_id: str) -> None:
        self._selected_mission_id = mission_id
        self._render_mission_list_rows()
        mission = next((m for m in self._missions if m["id"] == mission_id), None)
        if mission:
            self._render_mission_detail(mission)

    def _mission_act(self, action: str) -> None:
        if not self._selected_mission_id:
            self._append_system("Select a mission first.", "info")
            return
        self.controller.run_mission_action(action, mission_id=self._selected_mission_id)

    def _mission_start_or_resume(self) -> None:
        if not self._selected_mission_id:
            self._append_system("Select a mission first.", "info")
            return
        selected = next(
            (m for m in self._missions if m["id"] == self._selected_mission_id),
            None,
        )
        action = "resume" if selected and selected["status"] == "paused" else "start"
        self.controller.run_mission_action(action, mission_id=self._selected_mission_id)

    def _mission_approve_step(self) -> None:
        if not self._selected_mission_id:
            self._append_system("Select a mission first.", "info")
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

    def _build_color_map(self, old_p: ThemePalette, new_p: ThemePalette) -> Dict[str, str]:
        """Build a case-insensitive hex color remap between two ThemePalettes."""
        fields = (
            "bg_root", "bg_header", "bg_sidebar", "bg_card", "bg_elevated",
            "bg_input", "bg_user_msg", "bg_assistant_msg", "bg_system_msg",
            "bg_hover", "border", "border_subtle", "text_primary",
            "text_secondary", "text_muted", "silver", "accent",
            "accent_secondary", "accent_dim", "accent_glow", "glow_outer",
            "glow_mid", "status_ready", "status_thinking", "status_listening",
            "status_speaking", "status_mission", "status_approval",
            "status_error", "accent_violet",
        )
        mapping: Dict[str, str] = {}
        for f in fields:
            ov = str(getattr(old_p, f, "")).lower()
            nv = str(getattr(new_p, f, ""))
            if ov.startswith("#") and nv.startswith("#"):
                mapping[ov] = nv
        return mapping

    def _retheme_widget_tree(self, widget: tk.Misc, color_map: Dict[str, str]) -> None:
        """Recursively remap palette colors across every Tkinter widget without restart."""
        color_opts = (
            "bg", "background", "fg", "foreground",
            "activebackground", "activeforeground",
            "highlightbackground", "highlightcolor",
            "insertbackground", "selectcolor", "selectbackground",
            "selectforeground", "disabledforeground", "readonlybackground",
            "troughcolor",
        )
        if not isinstance(widget, (EnergyCoreCanvas, SoundwaveCanvas, ttk.Widget)):
            for opt in color_opts:
                try:
                    cur = str(widget.cget(opt)).lower()
                except (tk.TclError, AttributeError):
                    continue
                if cur in color_map:
                    try:
                        widget.configure(**{opt: color_map[cur]})
                    except tk.TclError:
                        pass
        for child in widget.winfo_children():
            self._retheme_widget_tree(child, color_map)

    def _apply_theme(self, theme_name: str) -> None:
        old_p = self.palette
        self.controller.set_accent_theme(theme_name)
        self.palette = get_theme(theme_name)
        p = self.palette
        color_map = self._build_color_map(old_p, p)

        # Keep root window background + every panel/view/card/label synchronized live.
        self.root.configure(bg=p.bg_root)
        self._retheme_widget_tree(self.root, color_map)

        # Propagate updated palette reference to mounted sub-panels.
        for panel_attr in ("intelligence_panel", "camera_panel", "live_testing_panel"):
            panel = getattr(self, panel_attr, None)
            if panel is not None and hasattr(panel, "palette"):
                panel.palette = p

        self._configure_styles()
        self._refresh_japanese_banners()
        self.orb.set_palette(p, bg=p.bg_header)
        self.welcome_core.set_palette(p, bg=p.bg_root)
        self.voice_core.set_palette(p, bg=p.bg_root)
        self.soundwave.set_palette(p, bg=p.bg_root)
        self._configure_chat_tags()
        ident = self.controller.identity_summary()
        self.welcome_core.configure(bg=p.bg_root)
        if hasattr(self, "_welcome_inner"):
            self._welcome_inner.configure(bg=p.bg_root)
        if hasattr(self, "_welcome_chips"):
            self._welcome_chips.configure(bg=p.bg_root)
        self.welcome_title.configure(
            text="AKARI" if is_sakura_theme(p) else ident["name"],
            fg=p.text_primary, bg=p.bg_root,
        )
        self.welcome_sub.configure(
            text='Say "Hey Akari" or type below.' if is_sakura_theme(p) else "Personal intelligence online. How can I help?",
            fg=p.text_secondary, bg=p.bg_root,
        )
        self._update_sanctuary_backdrop(force=True)
        self._select_view(self._active_view)
        self.composer_bar.configure(highlightbackground=p.border)
        self.input_box.configure(insertbackground=p.accent, bg=p.bg_card, fg=p.text_primary)
        for btn, kind in self._themed_buttons:
            bg, fg, hbg = self._button_colors(kind)
            btn.configure(bg=bg, fg=fg, activebackground=hbg)
        self._render_mission_list_rows()
        if self._selected_mission_id:
            selected = next((m for m in self._missions if m["id"] == self._selected_mission_id), None)
            if selected:
                self._render_mission_detail(selected)
        if hasattr(self, "theme_var"):
            if p.name in ("sakura_light", "sakura_dark"):
                self.theme_var.set(p.name)
            elif p.name == "sakura":
                self.theme_var.set("sakura_dark")

    # -- mission rendering -----------------------------------------------

    def _render_missions(self, missions: List[Dict[str, Any]]) -> None:
        self._missions = missions
        if not missions:
            self._selected_mission_id = None
            self._render_mission_list_rows()
            self.mission_title_lbl.configure(text="No saved missions")
            self.mission_status_lbl.configure(
                text="Ask AETHRON to plan a mission in Chat to get started.",
                fg=self.palette.text_muted,
            )
            self.mission_progress["value"] = 0
            self.btn_mission_start.configure(text="Start", state="disabled")
            self.btn_mission_pause.configure(state="disabled")
            for w in self.timeline_inner.winfo_children():
                w.destroy()
            return
        if not any(m["id"] == self._selected_mission_id for m in missions):
            self._selected_mission_id = missions[0]["id"]
        self._render_mission_list_rows()
        selected = next((m for m in missions if m["id"] == self._selected_mission_id), missions[0])
        self._render_mission_detail(selected)

    def _render_mission_list_rows(self) -> None:
        p = self.palette
        for w in self.mission_list_host.winfo_children():
            w.destroy()
        self._mission_rows.clear()
        if not self._missions:
            tk.Label(
                self.mission_list_host,
                text="No missions yet.",
                font=(FONT_FAMILY, 9), fg=p.text_muted, bg=p.bg_sidebar,
            ).pack(anchor="w", pady=8)
            return
        for m in self._missions:
            selected = m["id"] == self._selected_mission_id
            row_bg = p.bg_elevated if selected else p.bg_sidebar
            row = tk.Frame(self.mission_list_host, bg=row_bg, padx=10, pady=9, cursor="hand2")
            row.pack(fill="x", pady=2)
            dot_col = {
                "completed": p.status_ready,
                "running": p.status_mission,
                "waiting_for_approval": p.status_approval,
                "awaiting_clarification": p.status_approval,
                "partial_success": p.status_mission,
                "blocked": p.status_error,
                "failed": p.status_error,
            }.get(m["status"], p.text_muted)
            dot = tk.Label(row, text="●", font=(FONT_FAMILY, 8), fg=dot_col, bg=row_bg, cursor="hand2")
            dot.pack(side="left", padx=(0, 8))
            title = tk.Label(
                row, text=m["title"],
                font=(FONT_FAMILY, 9, "bold" if selected else "normal"),
                fg=p.text_primary if selected else p.text_secondary,
                bg=row_bg, anchor="w", cursor="hand2",
            )
            title.pack(side="left", fill="x", expand=True)
            frac = tk.Label(
                row, text=f"{m.get('completed', 0)}/{m.get('total_steps', 0)}",
                font=(FONT_FAMILY, 8), fg=p.text_muted, bg=row_bg, cursor="hand2",
            )
            frac.pack(side="right", padx=(6, 0))
            mid = m["id"]
            for widget in (row, dot, title, frac):
                widget.bind("<Button-1>", lambda _e, m_id=mid: self._select_mission(m_id))
            self._mission_rows.append((row, mid))

    def _render_mission_detail(self, mission: Dict[str, Any]) -> None:
        p = self.palette
        total = max(1, mission.get("total_steps", 0))
        done = mission.get("completed", 0)
        pct = int((done / total) * 100) if mission.get("total_steps", 0) else 0
        self.mission_title_lbl.configure(text=mission["title"])

        status = mission["status"]
        status_text = status.replace("_", " ").title()
        if mission.get("outcome") and mission["outcome"] != status:
            status_text += f"  ({mission['outcome'].replace('_', ' ')})"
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

        goal_part = f"  ·  Goal: {mission['goal_text']}" if mission.get("goal_text") else ""
        self.mission_status_lbl.configure(
            text=f"● {status_text}  ·  {done}/{mission.get('total_steps', 0)} steps complete{goal_part}",
            fg=status_col,
        )
        self.mission_progress["value"] = pct

        can_start = status in ("queued", "planned", "paused", "waiting_for_approval", "blocked")
        self.btn_mission_start.configure(
            text="Resume" if status == "paused" else "Start",
            state="normal" if can_start else "disabled",
        )
        self.btn_mission_pause.configure(
            state="normal" if status in ("running", "waiting_for_approval", "planned", "queued") else "disabled"
        )

        # Render vertical step timeline
        for w in self.timeline_inner.winfo_children():
            w.destroy()
        steps = mission.get("steps", [])
        if not steps:
            tk.Label(
                self.timeline_inner, text="No steps in this mission.",
                font=(FONT_FAMILY, 9), fg=p.text_muted, bg=p.bg_card,
            ).pack(anchor="w", pady=8)
            return

        for idx, s in enumerate(steps):
            is_last = idx == len(steps) - 1
            st = s["status"]
            ver = s.get("verification_outcome")
            node_col = {
                "completed": p.status_ready if ver == "verified" else p.silver,
                "failed": p.status_error,
                "blocked": p.status_approval,
                "running": p.accent,
                "skipped": p.text_muted,
            }.get(st, p.text_muted)

            row = tk.Frame(self.timeline_inner, bg=p.bg_card)
            row.pack(fill="x", anchor="w")

            # Spine column
            spine = tk.Frame(row, bg=p.bg_card, width=28)
            spine.pack(side="left", fill="y", padx=(0, 10))
            spine.pack_propagate(False)

            icon = _step_icon(st, ver)
            tk.Label(
                spine, text=icon, font=(FONT_FAMILY, 10, "bold"),
                fg=node_col, bg=p.bg_card,
            ).pack(pady=(2, 0))
            if not is_last:
                tk.Frame(spine, bg=p.border, width=2, height=28).pack(fill="y", expand=True)

            # Content column
            content = tk.Frame(row, bg=p.bg_card, pady=2)
            content.pack(side="left", fill="x", expand=True, pady=(0, 10))
            tk.Label(
                content,
                text=f"{s['position']}. {s['title']}",
                font=(FONT_FAMILY, 10, "bold" if st == "running" else "normal"),
                fg=p.text_primary if st != "skipped" else p.text_muted,
                bg=p.bg_card, anchor="w", justify="left",
            ).pack(anchor="w")

            meta_bits = [st.replace("_", " ")]
            if ver:
                meta_bits.append(f"verification: {ver}")
            elif not s.get("skill") and st == "pending":
                meta_bits.append("manual / no skill assigned")
            if s.get("depends_on"):
                meta_bits.append(f"after step {s['depends_on']}")
            if s.get("is_optional"):
                meta_bits.append("optional")
            tk.Label(
                content,
                text="  ·  ".join(meta_bits),
                font=(FONT_FAMILY, 8), fg=node_col, bg=p.bg_card, anchor="w",
            ).pack(anchor="w")

            if s.get("blocked_reason"):
                tk.Label(
                    content, text=f"⚠ {s['blocked_reason']}",
                    font=(FONT_FAMILY, 8), fg=p.status_approval, bg=p.bg_card,
                    anchor="w", wraplength=500, justify="left",
                ).pack(anchor="w", pady=(2, 0))
            elif s.get("error"):
                tk.Label(
                    content, text=f"✕ {s['error']}",
                    font=(FONT_FAMILY, 8), fg=p.status_error, bg=p.bg_card,
                    anchor="w", wraplength=500, justify="left",
                ).pack(anchor="w", pady=(2, 0))

    # -- controller event dispatch ---------------------------------------

    def _handle_event(self, event: DesktopEvent) -> None:
        kind = event.kind
        pl = event.payload
        if kind == "message":
            self._append_message(
                pl["role"], pl["text"],
                timestamp=pl.get("time", ""),
                is_error=pl.get("is_error", False),
            )
        elif kind == "system_message":
            self._append_system(
                pl["text"], level=pl.get("level", "info"),
                timestamp=pl.get("time", ""),
            )
        elif kind == "clear_chat":
            self._clear_chat_display()
        elif kind == "state":
            state = pl["state"]
            detail = pl.get("detail") or state_label(state)
            col = state_color(self.palette, state)
            self.orb.set_state(state)
            self.welcome_core.set_state(state)
            self.voice_core.set_state(state)
            self.status_badge.configure(text=f"● {detail}", fg=col)
            self.rail_status_dot.configure(fg=col)
            if hasattr(self, "welcome_state_lbl"):
                p = self.palette
                _vis_map = {
                    STATE_LISTENING: ("Listening...", p.status_listening),
                    STATE_THINKING: ("Thinking...", p.status_thinking),
                    STATE_EXECUTING_MISSION: ("Executing...", p.status_mission),
                    STATE_SPEAKING: ("Speaking...", p.status_speaking),
                    STATE_WAITING_APPROVAL: ("Awaiting approval", p.status_approval),
                    STATE_ERROR: ("Microphone / service error", p.status_error),
                    STATE_UNAVAILABLE: ("Unavailable", p.status_error),
                }
                if state in _vis_map:
                    lbl_t, lbl_c = _vis_map[state]
                    self.welcome_state_lbl.configure(text=lbl_t, fg=lbl_c, bg=p.bg_root)
                    self.welcome_state_lbl.place(relx=0.5, rely=0.60, anchor="center")
                else:
                    self.welcome_state_lbl.place_forget()
            if state == STATE_LISTENING:
                self.soundwave.set_mode("listening")
                self.hint_label.configure(text="Listening for one utterance (push-to-talk)…")
            elif state == STATE_SPEAKING:
                self.soundwave.set_mode("speaking")
                self.hint_label.configure(text="Speaking response via TTS…")
            elif state == STATE_THINKING:
                self.soundwave.set_mode("idle")
                self.hint_label.configure(text="AETHRON is thinking… you can draft your next message.")
            elif state == STATE_EXECUTING_MISSION:
                self.soundwave.set_mode("idle")
                self.hint_label.configure(text="Executing mission step…")
            elif state == STATE_WAITING_APPROVAL:
                self.soundwave.set_mode("idle")
                self.hint_label.configure(text="A mission step is awaiting your explicit approval.")
            else:
                self.soundwave.set_mode("idle")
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
            self.composer_mic_btn.configure(
                text="■" if listening else "🎤"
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
        try:
            for event in self.controller.drain_events():
                try:
                    self._handle_event(event)
                except Exception as exc:
                    import sys
                    print(f"[UI:_handle_event error] {event.kind}: {exc}", file=sys.stderr, flush=True)
        finally:
            if not self._destroyed:
                self.root.after(POLL_INTERVAL_MS, self._poll_events)

    def _animate_loop(self) -> None:
        if self._destroyed:
            return
        if self._minimized:
            self.root.after(CORE_MINIMIZED_MS, self._animate_loop)
            return

        self.orb.tick()
        if self._active_view == "chat" and not self._has_messages:
            self.welcome_core.tick()
        elif self._active_view == "voice":
            self.voice_core.tick()
            self.soundwave.tick()

        self.activity_canvas.delete("all")
        state = self.controller.state
        if state in (STATE_THINKING, STATE_LISTENING, STATE_SPEAKING, STATE_EXECUTING_MISSION):
            w = max(1, self.activity_canvas.winfo_width())
            seg = max(70, w // 5)
            self._busy_bar_pos = (self._busy_bar_pos + 13) % (w + seg)
            col = state_color(self.palette, state)
            self.activity_canvas.create_rectangle(
                self._busy_bar_pos - seg, 0, self._busy_bar_pos, 2, fill=col, outline=""
            )
            delay = CORE_ACTIVE_MS
        else:
            delay = CORE_IDLE_MS
        self.root.after(delay, self._animate_loop)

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
        if hasattr(self, "camera_panel"):
            self.camera_panel.stop_if_active()
        if hasattr(self, "intelligence_panel"):
            self.intelligence_panel.shutdown()
        self.controller.shutdown()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()
