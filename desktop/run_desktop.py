"""Launch AETHRON Desktop v1.

Usage::

    python desktop/run_desktop.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from desktop.app import AethronDesktopApp  # noqa: E402
from desktop.controller import DesktopController  # noqa: E402


def main() -> None:
    # Ensure the single-instance background voice companion service is running
    # independently of Tkinter so closing/minimizing the UI never kills listening.
    try:
        from core.voice.companion_client import CompanionClient
        from desktop.settings import load_settings
        settings = load_settings()
        if settings.mic_enabled:
            CompanionClient().spawn_service(wait_seconds=5.0)
    except Exception:
        pass
    controller = DesktopController(auto_start_wake=True)
    app = AethronDesktopApp(controller=controller)
    app.run()


if __name__ == "__main__":
    main()
