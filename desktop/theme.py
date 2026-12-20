"""Dark metallic visual theme tokens for AETHRON Desktop v1."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict


@dataclass(frozen=True)
class ThemePalette:
    name: str
    bg_root: str
    bg_header: str
    bg_sidebar: str
    bg_card: str
    bg_input: str
    bg_user_msg: str
    bg_assistant_msg: str
    bg_system_msg: str
    border: str
    border_subtle: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_dim: str
    accent_glow: str
    status_ready: str
    status_thinking: str
    status_listening: str
    status_speaking: str
    status_mission: str
    status_approval: str
    status_error: str
    bg_hover: str = "#1B2840"
    accent_violet: str = "#8B5CF6"


_BASE: Dict[str, str] = {
    "bg_root": "#090D14",
    "bg_header": "#0C121E",
    "bg_sidebar": "#0D1422",
    "bg_card": "#121B2D",
    "bg_input": "#0F1726",
    "bg_user_msg": "#15233B",
    "bg_assistant_msg": "#10182A",
    "bg_system_msg": "#181C29",
    "bg_hover": "#1B2840",
    "border": "#22304A",
    "border_subtle": "#182338",
    "text_primary": "#E8EFF9",
    "text_secondary": "#A7B6CE",
    "text_muted": "#6D7E9A",
    "status_ready": "#34D399",
    "status_thinking": "#38BDF8",
    "status_listening": "#A78BFA",
    "status_speaking": "#60A5FA",
    "status_mission": "#F59E0B",
    "status_approval": "#FBBF24",
    "status_error": "#F87171",
    "accent_violet": "#8B5CF6",
}

THEMES: Dict[str, ThemePalette] = {
    "cyan": ThemePalette(
        name="cyan",
        accent="#38BDF8",
        accent_dim="#1E4B68",
        accent_glow="#0C2B40",
        **_BASE,
    ),
    "violet": ThemePalette(
        name="violet",
        accent="#A78BFA",
        accent_dim="#423370",
        accent_glow="#21183B",
        **_BASE,
    ),
    "emerald": ThemePalette(
        name="emerald",
        accent="#34D399",
        accent_dim="#1B5643",
        accent_glow="#0E2C22",
        **_BASE,
    ),
}


def get_theme(name: str = "cyan") -> ThemePalette:
    return THEMES.get((name or "cyan").lower(), THEMES["cyan"])


def state_color(palette: ThemePalette, state: str) -> str:
    return {
        "ready": palette.status_ready,
        "thinking": palette.status_thinking,
        "listening": palette.status_listening,
        "speaking": palette.status_speaking,
        "executing_mission": palette.status_mission,
        "waiting_for_approval": palette.status_approval,
        "error": palette.status_error,
        "unavailable": palette.status_error,
    }.get(state, palette.text_muted)
