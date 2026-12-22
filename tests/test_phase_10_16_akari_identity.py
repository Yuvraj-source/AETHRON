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
        pal = get_theme("sakura")
        self.assertEqual(pal.name, "sakura")
        self.assertEqual(pal.accent, "#F472B6")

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

    def test_05_sakura_home_akira_yuvraj_and_lantern_flame(self) -> None:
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
            # Central heading is simply AKIRA
            self.assertEqual(app.welcome_title.cget("text"), "AKIRA")
            text_items = [
                app._sanctuary_canvas.itemcget(i, "text")
                for i in app._sanctuary_canvas.find_withtag("welcome_text")
            ]
            self.assertIn("AKIRA", text_items)

            # Vertical YUVRAJ letters (English only) appear in the left shoji strip
            yuvraj_items = [
                app._sanctuary_canvas.itemcget(i, "text")
                for i in app._sanctuary_canvas.find_withtag("yuvraj_label")
            ]
            self.assertGreaterEqual(len(yuvraj_items), 6)
            for ch in "YUVRAJ":
                self.assertIn(ch, yuvraj_items)

            # Bottom-left stone lantern flame renders and animates
            flame_items = app._sanctuary_canvas.find_withtag("lantern_flame")
            self.assertGreaterEqual(len(flame_items), 4)
            coords_before = app._sanctuary_canvas.coords(flame_items[1])
            app._flame_phase += 1.7
            app._draw_lantern_flame()
            flame_items_after = app._sanctuary_canvas.find_withtag("lantern_flame")
            coords_after = app._sanctuary_canvas.coords(flame_items_after[1])
            self.assertNotEqual(coords_before, coords_after)

            # Default theme clears Sakura-only overlays cleanly
            app._apply_theme("cyan")
            self.assertEqual(len(app._sanctuary_canvas.find_withtag("yuvraj_label")), 0)
            self.assertEqual(len(app._sanctuary_canvas.find_withtag("lantern_flame")), 0)
            self.assertEqual(len(app._sanctuary_canvas.find_withtag("welcome_text")), 0)

            # Switching back to Sakura restores everything
            app._apply_theme("sakura")
            self.assertEqual(app.welcome_title.cget("text"), "AKIRA")
            self.assertGreaterEqual(len(app._sanctuary_canvas.find_withtag("yuvraj_label")), 6)
            self.assertGreaterEqual(len(app._sanctuary_canvas.find_withtag("lantern_flame")), 4)
        finally:
            app._destroyed = True
            root.destroy()


if __name__ == "__main__":
    unittest.main()
