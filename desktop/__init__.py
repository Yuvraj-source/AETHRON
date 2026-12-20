"""AETHRON Desktop v1 package.

Thin, modular Windows desktop interface connected to the existing AETHRON Core
(``AethronOrchestrator``, ``MissionEngine``, ``MissionExecutor``, ``AIProvider``
factory, and existing voice modules). No Core logic is duplicated here.
"""

from desktop.controller import DesktopController, DesktopEvent
from desktop.settings import DesktopSettings, load_settings, save_settings

__all__ = [
    "DesktopController",
    "DesktopEvent",
    "DesktopSettings",
    "load_settings",
    "save_settings",
]
