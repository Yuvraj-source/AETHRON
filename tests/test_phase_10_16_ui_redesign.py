"""Phase 10.16 — Minimal Voice-First Desktop UI Redesign Tests."""

from __future__ import annotations

import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from desktop.app import AethronDesktopApp, WELCOME_PROMPTS
from desktop.settings import DesktopSettings


class TestPhase1016UIRedesign(unittest.TestCase):
    def _make_app(self):
        root = tk.Tk()
        root.withdraw()
        ctrl = MagicMock()
        ctrl.settings = DesktopSettings()
        ctrl.orchestrator = SimpleNamespace(_mission_engine=None, _mission_executor=None)
        ctrl.goal_store = None
        ctrl.proactive_scheduler = None
        ctrl.goal_store_status = "unconfigured"
        ctrl.goal_store_error = ""
        ctrl.poll_event.return_value = None
        ctrl.state = "ready"
        app = AethronDesktopApp(controller=ctrl, root=root)
        return app, root

    def test_01_primary_nav_is_minimal_four_destinations(self) -> None:
        app, root = self._make_app()
        try:
            self.assertEqual(list(app._nav_buttons.keys()), ["chat", "missions", "intelligence", "settings"])
            captions = [cap.cget("text") for _, cap, _ in app._nav_labels.values()]
            self.assertEqual(captions, ["Home", "Activity", "Memory", "Settings"])
            # Secondary/technical views remain mounted and reachable via Settings -> Tools & Diagnostics.
            for hidden_key in ("voice", "camera", "testing"):
                self.assertIn(hidden_key, app._views)
                app._select_view(hidden_key)
                self.assertEqual(app._active_view, hidden_key)
        finally:
            app._destroyed = True
            root.destroy()

    def test_02_welcome_prompts_are_companion_friendly(self) -> None:
        self.assertGreaterEqual(len(WELCOME_PROMPTS), 3)
        for prompt in WELCOME_PROMPTS:
            self.assertNotIn("workflow to check my system", prompt.lower())


if __name__ == "__main__":
    unittest.main()
