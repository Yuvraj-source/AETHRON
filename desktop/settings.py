"""Lightweight user-preference persistence for AETHRON Desktop v1.

Stores ONLY safe UI preferences under ``data/desktop_settings.json`` (which is
already excluded by ``.gitignore``). Never stores API keys, tokens, or secrets.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_SETTINGS_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "desktop_settings.json"
)

VALID_THEMES = ("sakura_light", "sakura_dark", "sakura", "cyan", "violet", "emerald")
VALID_VOICE_MODES = ("standard", "command")
VALID_PROVIDERS = ("ollama", "openai")


@dataclass
class DesktopSettings:
    """Safe, user-editable desktop preferences."""

    provider: str = "ollama"
    voice_output_enabled: bool = False
    voice_mode: str = "standard"
    accent_theme: str = "sakura_light"
    auto_refresh_missions: bool = True
    keep_voice_service_running: bool = False
    mic_enabled: bool = True

    def sanitize(self) -> "DesktopSettings":
        if self.provider not in VALID_PROVIDERS:
            self.provider = "ollama"
        if self.voice_mode not in VALID_VOICE_MODES:
            self.voice_mode = "standard"
        if self.accent_theme not in VALID_THEMES:
            self.accent_theme = "cyan"
        self.voice_output_enabled = bool(self.voice_output_enabled)
        self.auto_refresh_missions = bool(self.auto_refresh_missions)
        self.keep_voice_service_running = bool(self.keep_voice_service_running)
        self.mic_enabled = bool(self.mic_enabled)
        return self

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def load_settings(path: Optional[Path] = None) -> DesktopSettings:
    """Load desktop preferences from disk, falling back to safe defaults."""
    target = Path(path) if path is not None else DEFAULT_SETTINGS_PATH
    if not target.exists():
        return DesktopSettings()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return DesktopSettings()
        # Explicitly whitelist keys so secrets can never sneak into settings.
        settings = DesktopSettings(
            provider=str(raw.get("provider", "ollama")),
            voice_output_enabled=bool(raw.get("voice_output_enabled", False)),
            voice_mode=str(raw.get("voice_mode", "standard")),
            accent_theme=str(raw.get("accent_theme", "sakura_light")),
            auto_refresh_missions=bool(raw.get("auto_refresh_missions", True)),
            keep_voice_service_running=bool(raw.get("keep_voice_service_running", False)),
            mic_enabled=bool(raw.get("mic_enabled", True)),
        )
        return settings.sanitize()
    except Exception:
        return DesktopSettings()


def save_settings(settings: DesktopSettings, path: Optional[Path] = None) -> bool:
    """Persist safe desktop preferences atomically."""
    target = Path(path) if path is not None else DEFAULT_SETTINGS_PATH
    clean = settings.sanitize()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(target)
        return True
    except Exception:
        return False
