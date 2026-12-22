"""Phase 10.16 — Akari Voice Identity, Time-Aware Greetings & Sakura Theme Tests."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from core.voice import wake_listener
from desktop.akari_greetings import (
    COMPANION_NAME,
    WAKE_ACKNOWLEDGEMENTS,
    WAKE_PHRASE,
    AkariGreetingManager,
    get_time_period,
)
from desktop.settings import VALID_THEMES
from desktop.theme import get_theme


class TestPhase1016AkariIdentity(unittest.TestCase):
    def test_01_akari_wake_phrase_and_theme_available(self) -> None:
        self.assertEqual(COMPANION_NAME, "Akari")
        self.assertEqual(WAKE_PHRASE, "hey akari")
        self.assertEqual(wake_listener.WAKE_PHRASE, "hey akari")
        self.assertIn("sakura", VALID_THEMES)
        self.assertIn("sakura_light", VALID_THEMES)
        self.assertIn("sakura_dark", VALID_THEMES)
        pal_dark = get_theme("sakura_dark")
        self.assertEqual(pal_dark.name, "sakura_dark")
        self.assertEqual(pal_dark.bg_root, "#17182B")
        self.assertEqual(pal_dark.accent, "#E99BC1")
        pal_light = get_theme("sakura_light")
        self.assertEqual(pal_light.name, "sakura_light")
        self.assertEqual(pal_light.bg_root, "#F5F0E6")
        self.assertEqual(pal_light.text_primary, "#28263A")

    def test_02_wake_acknowledgements_vary_without_immediate_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = AkariGreetingManager(state_path=Path(tmp) / "g.json")
            first = mgr.next_wake_acknowledgement()
            second = mgr.next_wake_acknowledgement()
            third = mgr.next_wake_acknowledgement()
            self.assertIn(first, WAKE_ACKNOWLEDGEMENTS)
            self.assertIn(second, WAKE_ACKNOWLEDGEMENTS)
            self.assertNotEqual(first, second)
            self.assertNotEqual(second, third)

    def test_03_time_aware_greetings_persist_and_do_not_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "greet.json"
            afternoon = datetime(2026, 12, 22, 14, 30)
            evening = datetime(2026, 12, 22, 18, 30)
            night = datetime(2026, 12, 22, 22, 15)
            morning_next = datetime(2026, 12, 23, 8, 0)

            self.assertEqual(get_time_period(afternoon), "afternoon")
            self.assertEqual(get_time_period(evening), "evening")
            self.assertEqual(get_time_period(night), "night")
            self.assertEqual(get_time_period(morning_next), "morning")

            m1 = AkariGreetingManager(state_path=sp)
            # First launch in afternoon -> afternoon greeting (NOT morning!).
            self.assertEqual(m1.get_due_greeting(now=afternoon), "Good afternoon, Master.")
            # Same period across restart -> None (no duplicate greeting!).
            m2 = AkariGreetingManager(state_path=sp)
            self.assertIsNone(m2.get_due_greeting(now=afternoon))
            # Suppressed when busy.
            self.assertIsNone(m2.get_due_greeting(now=evening, is_busy=True))
            # Delivered once idle in evening.
            self.assertEqual(m2.get_due_greeting(now=evening, is_busy=False), "Good evening, Master.")
            # Night transition.
            self.assertEqual(m2.get_due_greeting(now=night), "Good night, Master.")
            # Next morning transition.
            self.assertEqual(m2.get_due_greeting(now=morning_next), "Good morning, Master.")


    def test_04_sakura_visual_assets_and_rotating_core(self) -> None:
        from desktop.energy_core import _AKARI_EMBLEM_PATH, _AKARI_SANCTUARY_BG_PATH, EnergyCoreCanvas
        import tkinter as tk

        self.assertTrue(_AKARI_SANCTUARY_BG_PATH.is_file(), "Missing akari_sanctuary_bg.png")
        self.assertTrue(_AKARI_EMBLEM_PATH.is_file(), "Missing akari_emblem.png")
        root = tk.Tk()
        root.withdraw()
        try:
            pal = get_theme("sakura")
            core = EnergyCoreCanvas(root, pal, size=176, bg=pal.bg_root)
            start_angle = core._angle
            core.tick()
            self.assertNotEqual(core._angle, start_angle)
            self.assertGreater(len(core.find_all()), 0)
        finally:
            root.destroy()

    def test_05_sakura_home_akari_katakana_and_no_lantern_flame(self) -> None:
        import tkinter as tk
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from desktop.app import AethronDesktopApp
        from desktop.settings import DesktopSettings

        root = tk.Tk()
        root.withdraw()
        ctrl = MagicMock()
        ctrl.settings = DesktopSettings(accent_theme="sakura")
        ctrl.orchestrator = SimpleNamespace(_mission_engine=None, _mission_executor=None)
        ctrl.goal_store = None
        ctrl.proactive_scheduler = None
        ctrl.goal_store_status = "unconfigured"
        ctrl.goal_store_error = ""
        ctrl.poll_event.return_value = None
        ctrl.state = "ready"
        app = AethronDesktopApp(controller=ctrl, root=root)
        try:
            app._update_sanctuary_backdrop(force=True)
            # Central heading is AKARI (never AKIRA)
            self.assertEqual(app.welcome_title.cget("text"), "AKARI")
            text_items = [
                app._sanctuary_canvas.itemcget(i, "text")
                for i in app._sanctuary_canvas.find_withtag("welcome_text")
            ]
            self.assertIn("AKARI", text_items)
            self.assertNotIn("AKIRA", text_items)

            # Vertical katakana ユブラジ appears in the left shoji strip (no English letters)
            katakana_items = [
                app._sanctuary_canvas.itemcget(i, "text")
                for i in app._sanctuary_canvas.find_withtag("yuvraj_label")
            ]
            self.assertGreaterEqual(len(katakana_items), 4)
            for ch in "ユブラジ":
                self.assertIn(ch, katakana_items)
            for ch in "YUVRAJ":
                self.assertNotIn(ch, katakana_items)

            # Custom lantern flame animation is completely removed
            self.assertEqual(len(app._sanctuary_canvas.find_withtag("lantern_flame")), 0)
            self.assertFalse(hasattr(app, "_draw_lantern_flame"))

            # Default theme clears Sakura-only overlays cleanly
            app._apply_theme("cyan")
            self.assertEqual(len(app._sanctuary_canvas.find_withtag("yuvraj_label")), 0)
            self.assertEqual(len(app._sanctuary_canvas.find_withtag("welcome_text")), 0)

            # Switching back to Sakura restores AKARI and ユブラジ (still no flame)
            app._apply_theme("sakura")
            self.assertEqual(app.welcome_title.cget("text"), "AKARI")
            self.assertGreaterEqual(len(app._sanctuary_canvas.find_withtag("yuvraj_label")), 4)
            self.assertEqual(len(app._sanctuary_canvas.find_withtag("lantern_flame")), 0)
        finally:
            app._destroyed = True
            root.destroy()

    def test_06_light_and_dark_theme_switch_updates_entire_app(self) -> None:
        import tkinter as tk
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from desktop.app import AethronDesktopApp
        from desktop.settings import DesktopSettings

        # New installation defaults to Light Japanese Sanctuary theme
        defaults = DesktopSettings()
        self.assertEqual(defaults.accent_theme, "sakura_light")

        root = tk.Tk()
        root.withdraw()
        ctrl = MagicMock()
        ctrl.settings = DesktopSettings(accent_theme="sakura_light")
        ctrl.orchestrator = SimpleNamespace(_mission_engine=None, _mission_executor=None)
        ctrl.goal_store = None
        ctrl.proactive_scheduler = None
        ctrl.goal_store_status = "unconfigured"
        ctrl.goal_store_error = ""
        ctrl.poll_event.return_value = None
        ctrl.state = "ready"
        app = AethronDesktopApp(controller=ctrl, root=root)
        try:
            # Verify Light theme applied across shell, chat, and sub-panels
            self.assertEqual(root.cget("bg"), "#F5F0E6")
            self.assertEqual(app.rail.cget("bg"), "#EAE0CF")
            self.assertEqual(app.header.cget("bg"), "#EFE7D9")
            self.assertEqual(app.chat_text.cget("bg"), "#F5F0E6")
            self.assertEqual(app.intelligence_panel.cget("bg"), "#F5F0E6")

            # Live switch to Dark Japanese Moonlit Sanctuary theme
            app._apply_theme("sakura_dark")
            self.assertEqual(root.cget("bg"), "#17182B")
            self.assertEqual(app.rail.cget("bg"), "#1B192E")
            self.assertEqual(app.header.cget("bg"), "#1E1B31")
            self.assertEqual(app.chat_text.cget("bg"), "#17182B")
            self.assertEqual(app.intelligence_panel.cget("bg"), "#17182B")
            self.assertEqual(app.intelligence_panel.palette.name, "sakura_dark")
            self.assertEqual(app.theme_var.get(), "sakura_dark")

            # Live switch back to Light theme
            app._apply_theme("sakura_light")
            self.assertEqual(root.cget("bg"), "#F5F0E6")
            self.assertEqual(app.rail.cget("bg"), "#EAE0CF")
            self.assertEqual(app.chat_text.cget("bg"), "#F5F0E6")
            self.assertEqual(app.intelligence_panel.cget("bg"), "#F5F0E6")
            self.assertEqual(app.intelligence_panel.palette.name, "sakura_light")
            self.assertEqual(app.theme_var.get(), "sakura_light")
        finally:
            app._destroyed = True
            root.destroy()


if __name__ == "__main__":
    unittest.main()
