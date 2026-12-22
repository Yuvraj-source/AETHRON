"""Signature animated AETHRON Energy Core canvas component (Tkinter stdlib).

Supports any canvas size — from a compact ``38×38`` persistent header indicator
to a large ``180×180`` centerpiece on the welcome screen and Voice Studio.
Animations reflect real runtime state only (zero fake progress or activity).
"""

from __future__ import annotations

import math
from pathlib import Path
import tkinter as tk
from typing import List, Optional, Tuple

try:
    from PIL import Image, ImageTk
    _PIL_AVAILABLE = True
except Exception:  # pragma: no cover - optional fallback
    Image = None
    ImageTk = None
    _PIL_AVAILABLE = False

_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_AKARI_EMBLEM_PATH = _ASSETS_DIR / "akari_emblem.png"
_AKARI_SANCTUARY_BG_PATH = _ASSETS_DIR / "akari_sanctuary_bg.png"

from desktop.controller import (
    STATE_ERROR,
    STATE_EXECUTING_MISSION,
    STATE_LISTENING,
    STATE_READY,
    STATE_SPEAKING,
    STATE_THINKING,
    STATE_UNAVAILABLE,
    STATE_WAITING_APPROVAL,
)
from desktop.theme import ThemePalette, is_sakura_theme, state_color


class EnergyCoreCanvas(tk.Canvas):
    """Multi-layer luminous AI core with ambient glow and orbital particles."""

    def __init__(
        self,
        master: tk.Misc,
        palette: ThemePalette,
        size: int = 160,
        bg: str | None = None,
    ) -> None:
        self._bg = bg or palette.bg_root
        super().__init__(
            master,
            width=size,
            height=size,
            bg=self._bg,
            highlightthickness=0,
            bd=0,
        )
        self._palette = palette
        self._size = size
        self._phase = 0.0
        self._angle = 0.0
        self._state = STATE_READY
        self._color = state_color(palette, STATE_READY)
        self._emblem_pil: Optional[object] = None
        self._emblem_photo: Optional[object] = None
        self._emblem_size: int = 0
        self._backdrop_photo: Optional[object] = None
        self._particles: List[Tuple[float, float, float]] = [
            # (radius_ratio, angle_offset_deg, speed_mult)
            (0.41, 15.0, 1.0),
            (0.41, 195.0, 1.0),
            (0.32, 85.0, -1.45),
            (0.32, 265.0, -1.45),
            (0.47, 130.0, 0.55),
        ]
        self._draw()

    @property
    def current_state(self) -> str:
        return self._state

    def set_palette(self, palette: ThemePalette, bg: str | None = None) -> None:
        self._palette = palette
        if bg is not None:
            self._bg = bg
        self.configure(bg=self._bg)
        self._color = state_color(palette, self._state)
        self._draw()

    def set_state(self, state: str) -> None:
        self._state = state
        self._color = state_color(self._palette, state)

    def tick(self) -> None:
        s = self._state
        if s == STATE_THINKING:
            phase_speed, angle_speed = 0.19, 4.8
        elif s == STATE_LISTENING:
            phase_speed, angle_speed = 0.22, 1.8
        elif s == STATE_SPEAKING:
            phase_speed, angle_speed = 0.26, 2.2
        elif s == STATE_EXECUTING_MISSION:
            phase_speed, angle_speed = 0.16, 4.2
        elif s == STATE_WAITING_APPROVAL:
            phase_speed, angle_speed = 0.09, 0.9
        elif s in (STATE_ERROR, STATE_UNAVAILABLE):
            phase_speed, angle_speed = 0.05, 0.3
        else:
            phase_speed, angle_speed = 0.055, 0.75

        self._phase = (self._phase + phase_speed) % (2.0 * math.pi)
        self._angle = (self._angle + angle_speed) % 360.0
        self._draw()

    def set_backdrop_photo(self, photo: Optional[object]) -> None:
        """Optionally render a matching sanctuary backdrop patch behind the core."""
        self._backdrop_photo = photo
        self._draw()

    def _draw_glow_layers(self, c: float, r_max: float, pulse: float) -> None:
        p = self._palette
        if self._backdrop_photo is not None:
            # Draw exact background patch so sakura branches/moon blend with zero dark box corners.
            self.create_image(0, 0, anchor="nw", image=self._backdrop_photo)
        else:
            g1 = r_max * (0.94 + pulse * 0.04)
            g2 = r_max * (0.76 + pulse * 0.03)
            g3 = r_max * (0.56 + pulse * 0.025)
            self.create_oval(c - g1, c - g1, c + g1, c + g1, fill=p.glow_outer, outline="")
            self.create_oval(c - g2, c - g2, c + g2, c + g2, fill=p.glow_mid, outline="")
            self.create_oval(c - g3, c - g3, c + g3, c + g3, fill=p.accent_glow, outline="")
        # Subtle drifting sakura blossom petals (non-compact hero core only).
        if is_sakura_theme(p) and self._size >= 110:
            # Gentle drifting sakura blossom petals
            for idx in range(6):
                drift_x = (self._angle * (0.35 + idx * 0.05) + idx * 31) % self._size
                drift_y = (self._angle * (0.28 + idx * 0.04) + idx * 27) % self._size
                px = drift_x
                py = drift_y
                petal_col = p.accent if idx % 2 == 0 else p.accent_glow
                self.create_oval(px - 2.5, py - 1.5, px + 2.5, py + 1.5, fill=petal_col, outline="")

    def _get_akari_emblem(self, px_size: int):
        """Lazily load and resize the Akari samurai crest PNG via Pillow."""
        if not _PIL_AVAILABLE or Image is None or ImageTk is None or not _AKARI_EMBLEM_PATH.is_file():
            return None
        target = max(32, int(px_size))
        if self._emblem_photo is not None and self._emblem_size == target:
            return self._emblem_photo
        try:
            if self._emblem_pil is None:
                self._emblem_pil = Image.open(_AKARI_EMBLEM_PATH).convert("RGBA")
            resized = self._emblem_pil.resize((target, target), Image.Resampling.LANCZOS)
            self._emblem_photo = ImageTk.PhotoImage(resized)
            self._emblem_size = target
            return self._emblem_photo
        except Exception:
            return None

    def _draw_akari_crest(self, c: float, r_max: float, pulse: float) -> bool:
        """Render the Akari crest centerpiece inside the Sakura hero core."""
        if not is_sakura_theme(self._palette) or self._size < 110:
            return False
        em_px = int(r_max * (1.18 + pulse * 0.04))
        photo = self._get_akari_emblem(em_px)
        if photo is None:
            return False
        self.create_image(c, c, image=photo)
        return True

    def _draw_particles(self, c: float, r_max: float, compact: bool, active: bool) -> None:
        if compact:
            return
        p = self._palette
        color = self._color if active else p.accent
        for ratio, offset, speed in self._particles:
            deg = (self._angle * speed + offset) % 360.0
            rad = math.radians(deg)
            pr = r_max * ratio
            px = c + math.cos(rad) * pr
            py = c - math.sin(rad) * pr
            dot = 2.4 if active else 1.7
            self.create_oval(
                px - dot, py - dot, px + dot, py + dot,
                fill=p.silver if speed < 0 else color,
                outline="",
            )

    def _draw(self) -> None:
        self.delete("all")
        sz = float(self._size)
        c = sz / 2.0
        r_max = (sz / 2.0) - 2.0
        compact = sz < 64
        p = self._palette
        s = self._state
        pulse = (math.sin(self._phase) + 1.0) / 2.0

        # Ambient radial glow
        self._draw_glow_layers(c, r_max, pulse)

        if s == STATE_THINKING:
            r_outer = r_max * 0.86
            r_mid = r_max * 0.68
            w = 1.6 if compact else 2.2
            self.create_arc(
                c - r_outer, c - r_outer, c + r_outer, c + r_outer,
                start=self._angle, extent=110, style="arc",
                outline=p.accent, width=w,
            )
            self.create_arc(
                c - r_outer, c - r_outer, c + r_outer, c + r_outer,
                start=(self._angle + 180) % 360, extent=90, style="arc",
                outline=p.accent_secondary, width=max(1.2, w - 0.5),
            )
            self.create_arc(
                c - r_mid, c - r_mid, c + r_mid, c + r_mid,
                start=(-self._angle * 1.5) % 360, extent=150, style="arc",
                outline=self._color, width=max(1.2, w - 0.4),
            )
            self._draw_particles(c, r_max, compact, True)
            core_r = r_max * (0.24 + pulse * 0.05)
            self.create_oval(
                c - core_r, c - core_r, c + core_r, c + core_r,
                fill=self._color, outline=p.silver, width=1.0 if not compact else 0.0,
            )
            return

        if s == STATE_LISTENING:
            norm = self._phase / (2.0 * math.pi)
            for shift in (0.0, 0.33, 0.66):
                frac = (norm + shift) % 1.0
                wr = r_max * (0.34 + frac * 0.58)
                self.create_oval(
                    c - wr, c - wr, c + wr, c + wr,
                    outline=p.status_listening if shift != 0.33 else p.accent,
                    width=1.2 if compact else 1.5,
                )
            core_r = r_max * (0.25 + pulse * 0.06)
            self.create_oval(
                c - core_r, c - core_r, c + core_r, c + core_r,
                fill=p.accent_glow, outline=p.status_listening, width=2.0,
            )
            inner = core_r * 0.48
            self.create_oval(
                c - inner, c - inner, c + inner, c + inner,
                fill=p.status_listening, outline="",
            )
            return

        if s == STATE_SPEAKING:
            ring_r = r_max * (0.76 + pulse * 0.06)
            self.create_oval(
                c - ring_r, c - ring_r, c + ring_r, c + ring_r,
                outline=p.accent, width=1.2 if compact else 1.5,
            )
            count = 5 if compact else 9
            spread = r_max * 0.62
            step = (spread * 2.0) / max(1, count - 1)
            for i in range(count):
                x = (c - spread) + i * step
                falloff = 1.0 - abs((i - (count - 1) / 2.0) / max(1.0, count / 2.0)) * 0.45
                amp = r_max * (0.10 + abs(math.sin(self._phase * 1.3 + i * 0.7)) * 0.34 * falloff)
                self.create_line(
                    x, c - amp, x, c + amp,
                    fill=p.status_speaking if i % 2 == 0 else p.accent,
                    width=2.2 if compact else 3.4,
                    capstyle="round",
                )
            return

        if s == STATE_EXECUTING_MISSION:
            r_outer = r_max * 0.86
            for offset in (0, 120, 240):
                self.create_arc(
                    c - r_outer, c - r_outer, c + r_outer, c + r_outer,
                    start=(self._angle + offset) % 360, extent=76,
                    style="arc", outline=p.status_mission,
                    width=1.8 if compact else 2.6,
                )
            self._draw_particles(c, r_max, compact, True)
            core_r = r_max * (0.28 + pulse * 0.04)
            self.create_oval(
                c - core_r, c - core_r, c + core_r, c + core_r,
                fill=p.accent_glow, outline=p.status_mission, width=1.6,
            )
            inner = core_r * 0.48
            self.create_oval(c - inner, c - inner, c + inner, c + inner, fill=p.status_mission, outline="")
            return

        if s == STATE_WAITING_APPROVAL:
            r_outer = r_max * (0.82 - pulse * 0.06)
            self.create_oval(
                c - r_outer, c - r_outer, c + r_outer, c + r_outer,
                outline=p.status_approval, width=1.8,
            )
            d = r_max * (0.38 + pulse * 0.05)
            self.create_polygon(
                c, c - d, c + d, c, c, c + d, c - d, c,
                fill=p.accent_glow, outline=p.status_approval, width=1.8,
            )
            inner = r_max * 0.14
            self.create_oval(c - inner, c - inner, c + inner, c + inner, fill=p.status_approval, outline="")
            return

        if s in (STATE_ERROR, STATE_UNAVAILABLE):
            r_outer = r_max * 0.80
            self.create_arc(
                c - r_outer, c - r_outer, c + r_outer, c + r_outer,
                start=22, extent=136, style="arc",
                outline=p.status_error, width=1.8 if compact else 2.2,
            )
            self.create_arc(
                c - r_outer, c - r_outer, c + r_outer, c + r_outer,
                start=202, extent=136, style="arc",
                outline=p.status_error, width=1.8 if compact else 2.2,
            )
            xr = r_max * 0.22
            self.create_line(c - xr, c - xr, c + xr, c + xr, fill=p.status_error, width=2.0, capstyle="round")
            self.create_line(c + xr, c - xr, c - xr, c + xr, fill=p.status_error, width=2.0, capstyle="round")
            return

        # Default: READY — Akari samurai crest in Sakura mode, luminous core otherwise.
        r_outer = r_max * (0.86 + pulse * 0.025)
        r_mid = r_max * (0.64 + pulse * 0.02)
        self.create_oval(
            c - r_outer, c - r_outer, c + r_outer, c + r_outer,
            outline=p.border, width=1.0,
        )
        self.create_arc(
            c - r_outer, c - r_outer, c + r_outer, c + r_outer,
            start=self._angle, extent=78, style="arc",
            outline=p.accent, width=1.4 if compact else 2.0,
        )
        self.create_arc(
            c - r_outer, c - r_outer, c + r_outer, c + r_outer,
            start=(self._angle + 180) % 360, extent=78, style="arc",
            outline=p.accent_secondary, width=1.2 if compact else 1.7,
        )
        self._draw_particles(c, r_max, compact, False)
        # Keep the rotating luminous energy core ball visible and functional in all themes.
        self.create_oval(
            c - r_mid, c - r_mid, c + r_mid, c + r_mid,
            outline=p.accent_dim, width=1.2,
        )
        core_r = r_max * (0.26 + pulse * 0.03)
        self.create_oval(
            c - core_r, c - core_r, c + core_r, c + core_r,
            fill=p.accent_glow, outline=p.accent, width=1.5 if compact else 2.0,
        )
        inner = core_r * 0.56
        self.create_oval(
            c - inner, c - inner, c + inner, c + inner,
            fill=p.accent, outline="",
        )
        if not compact:
            hl = inner * 0.45
            self.create_oval(
                c - hl * 1.1, c - hl * 1.2, c + hl * 0.3, c + hl * 0.2,
                fill=p.silver, outline="",
            )


class SoundwaveCanvas(tk.Canvas):
    """Subtle horizontal soundwave bar reflecting real listening/speaking only."""

    def __init__(self, master: tk.Misc, palette: ThemePalette, width: int = 280, height: int = 36) -> None:
        super().__init__(
            master, width=width, height=height,
            bg=palette.bg_root, highlightthickness=0, bd=0,
        )
        self._palette = palette
        self._width = width
        self._height = height
        self._phase = 0.0
        self._mode = "idle"  # idle | listening | speaking
        self._draw()

    def set_palette(self, palette: ThemePalette, bg: str | None = None) -> None:
        self._palette = palette
        self.configure(bg=bg or palette.bg_root)
        self._draw()

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        if mode == "idle":
            self._draw()

    def tick(self) -> None:
        if self._mode == "idle":
            return
        self._phase = (self._phase + 0.26) % (2.0 * math.pi)
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        cy = self._height / 2.0
        p = self._palette
        if self._mode == "idle":
            self.create_line(16, cy, self._width - 16, cy, fill=p.border, width=1.4, capstyle="round")
            return
        bars = 21
        gap = (self._width - 32.0) / (bars - 1)
        color = p.status_listening if self._mode == "listening" else p.accent
        for i in range(bars):
            x = 16.0 + i * gap
            center_weight = 1.0 - abs((i - (bars - 1) / 2.0) / ((bars - 1) / 2.0)) * 0.65
            amp = 3.0 + abs(math.sin(self._phase + i * 0.55)) * (self._height * 0.36) * center_weight
            self.create_line(x, cy - amp, x, cy + amp, fill=color, width=2.5, capstyle="round")
