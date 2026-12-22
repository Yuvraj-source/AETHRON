"""Japanese-inspired Light & Dark design system tokens for AETHRON Desktop.

Provides two primary companion themes:
- ``sakura_light`` — Japanese Sanctuary Daylight (warm ivory, parchment, soft wood, muted indigo, sakura pink, lantern gold)
- ``sakura_dark``  — Japanese Moonlit Sanctuary (midnight indigo, deep plum, slate-indigo, moonlight silver, sakura pink, lantern gold)

Legacy accent theme keys (``sakura``, ``cyan``, ``violet``, ``emerald``) are
retained for backward compatibility. Zero external dependencies.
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

_SAKURA_DARK = ThemePalette(
    name="sakura_dark",
    bg_root="#17182B",
    bg_header="#1E1B31",
    bg_sidebar="#1B192E",
    bg_card="#29213A",
    bg_elevated="#35334A",
    bg_input="#231F36",
    bg_user_msg="#2D2C49",
    bg_assistant_msg="#2A1F38",
    bg_system_msg="#232036",
    bg_hover="#413D5B",
    border="#4B4666",
    border_subtle="#2F2B47",
    text_primary="#EAEBF5",
    text_secondary="#BFC2D8",
    text_muted="#8D8FAD",
    silver="#D6D8E7",
    accent="#E99BC1",
    accent_secondary="#E3B36B",
    accent_dim="#6E3D5E",
    accent_glow="#38223C",
    glow_outer="#1D1A33",
    glow_mid="#2C2040",
    status_ready="#6EE7B7",
    status_thinking="#93C5FD",
    status_listening="#E99BC1",
    status_speaking="#A5B4FC",
    status_mission="#E3B36B",
    status_approval="#E3B36B",
    status_error="#FDA4AF",
    accent_violet="#B8A7E8",
)

_SAKURA_LIGHT = ThemePalette(
    name="sakura_light",
    bg_root="#F5F0E6",
    bg_header="#EFE7D9",
    bg_sidebar="#EAE0CF",
    bg_card="#FBF7F0",
    bg_elevated="#E6D9C5",
    bg_input="#FBF8F3",
    bg_user_msg="#E3E5EE",
    bg_assistant_msg="#F7F0F4",
    bg_system_msg="#EDE3D4",
    bg_hover="#DECDB5",
    border="#C4A484",
    border_subtle="#D9C7AE",
    text_primary="#28263A",
    text_secondary="#4B4760",
    text_muted="#756E84",
    silver="#394765",
    accent="#D98AA9",
    accent_secondary="#394765",
    accent_dim="#C58A3A",
    accent_glow="#F0DFEA",
    glow_outer="#EDE4D7",
    glow_mid="#F1D7E4",
    status_ready="#2F7D5B",
    status_thinking="#394765",
    status_listening="#C25E8A",
    status_speaking="#3E6A9E",
    status_mission="#B57424",
    status_approval="#B57424",
    status_error="#B83B4A",
    accent_violet="#685A8F",
)

THEMES: Dict[str, ThemePalette] = {
    "sakura_light": _SAKURA_LIGHT,
    "sakura_dark": _SAKURA_DARK,
    # Legacy alias maps to the refined moonlit Japanese sanctuary dark palette.
    "sakura": _SAKURA_DARK,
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


def get_theme(name: str = "sakura_light") -> ThemePalette:
    return THEMES.get((name or "sakura_light").lower(), THEMES["sakura_light"])


def is_sakura_theme(palette_or_name: ThemePalette | str) -> bool:
    """Return True when the theme belongs to the Japanese Sanctuary family."""
    name = palette_or_name.name if isinstance(palette_or_name, ThemePalette) else str(palette_or_name)
    return name.lower() in ("sakura_light", "sakura_dark", "sakura")


def is_light_theme(palette_or_name: ThemePalette | str) -> bool:
    """Return True for the Japanese Sanctuary Daylight (Light) theme."""
    name = palette_or_name.name if isinstance(palette_or_name, ThemePalette) else str(palette_or_name)
    return name.lower() == "sakura_light"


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
