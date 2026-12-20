"""Premium dark cinematic design system tokens for AETHRON Desktop (Phase 3.4).

Restrained obsidian/midnight surfaces paired with electric cyan, refined
violet, and soft silver accents. Zero external dependencies.
"""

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
    bg_elevated: str
    bg_input: str
    bg_user_msg: str
    bg_assistant_msg: str
    bg_system_msg: str
    bg_hover: str
    border: str
    border_subtle: str
    text_primary: str
    text_secondary: str
    text_muted: str
    silver: str
    accent: str
    accent_secondary: str
    accent_dim: str
    accent_glow: str
    glow_outer: str
    glow_mid: str
    status_ready: str
    status_thinking: str
    status_listening: str
    status_speaking: str
    status_mission: str
    status_approval: str
    status_error: str
    accent_violet: str


_BASE: Dict[str, str] = {
    "bg_root": "#080B12",
    "bg_header": "#0B0F1A",
    "bg_sidebar": "#0A0E18",
    "bg_card": "#121A2A",
    "bg_elevated": "#182336",
    "bg_input": "#101827",
    "bg_user_msg": "#141E31",
    "bg_assistant_msg": "#0D1320",
    "bg_system_msg": "#131926",
    "bg_hover": "#1D2A40",
    "border": "#22314A",
    "border_subtle": "#162033",
    "text_primary": "#F0F4FA",
    "text_secondary": "#9BAAC0",
    "text_muted": "#61728C",
    "silver": "#C9D5E5",
    "status_ready": "#4ADE9A",
    "status_thinking": "#54D6F5",
    "status_listening": "#9B8CFF",
    "status_speaking": "#60A5FA",
    "status_mission": "#FBBF24",
    "status_approval": "#F59E0B",
    "status_error": "#F87171",
    "accent_violet": "#9B8CFF",
}

THEMES: Dict[str, ThemePalette] = {
    "cyan": ThemePalette(
        name="cyan",
        accent="#54D6F5",
        accent_secondary="#9B8CFF",
        accent_dim="#1C4E63",
        accent_glow="#0D2736",
        glow_outer="#0C1726",
        glow_mid="#0F2537",
        **_BASE,
    ),
    "violet": ThemePalette(
        name="violet",
        accent="#9B8CFF",
        accent_secondary="#54D6F5",
        accent_dim="#3C316E",
        accent_glow="#1D173A",
        glow_outer="#121024",
        glow_mid="#1A1736",
        **_BASE,
    ),
    "emerald": ThemePalette(
        name="emerald",
        accent="#4ADE9A",
        accent_secondary="#54D6F5",
        accent_dim="#19523D",
        accent_glow="#0D2920",
        glow_outer="#0B1917",
        glow_mid="#0F2621",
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


def state_label(state: str) -> str:
    return {
        "ready": "Ready",
        "thinking": "Thinking",
        "listening": "Listening",
        "speaking": "Speaking",
        "executing_mission": "Executing Mission",
        "waiting_for_approval": "Awaiting Approval",
        "error": "Error",
        "unavailable": "Unavailable",
    }.get(state, state.replace("_", " ").title())
