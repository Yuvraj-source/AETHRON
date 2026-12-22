# AETHRON — Complete Japanese-Inspired UI & Light/Dark Theme System

## Summary
Transformed the desktop UI into a cohesive Japanese-inspired companion experience with two primary themes (**Light — Japanese Sanctuary Daylight** and **Dark — Japanese Moonlit Sanctuary**), defaulting new installations to Light, persisting selections, and live-retheming the entire application without requiring a restart.

## Implemented Changes

1. **Japanese Light & Dark Palettes (`desktop/theme.py`)**
   - **`sakura_light` (Japanese Sanctuary Daylight):** Warm ivory/rice paper `#F5F0E6`, soft shoji header `#EFE7D9`, light parchment sidebar `#EAE0CF`, washi card `#FBF7F0`, soft wood border `#C4A484`, muted indigo `#394765`, sakura pink `#D98AA9`, lantern gold `#C58A3A`, deep readable text `#28263A`.
   - **`sakura_dark` (Japanese Moonlit Sanctuary):** Midnight indigo `#17182B`, deep plum `#29213A`, slate-indigo `#35334A`, moonlight silver `#D6D8E7`, sakura pink `#E99BC1`, lantern gold `#E3B36B` (no pure black default surfaces).
   - Added `is_sakura_theme()` and `is_light_theme()` helpers. Retained legacy `sakura` (aliased to `_SAKURA_DARK`), `cyan`, `violet`, and `emerald` keys for backward compatibility.

2. **Settings & Persistence (`desktop/settings.py`, `desktop/app.py`)**
   - Defaulted new installations (`DesktopSettings.accent_theme` and `load_settings()` fallback) to **`sakura_light`**.
   - Simplified **Settings → Appearance** selector to **Light** (`sakura_light`) and **Dark** (`sakura_dark`).
   - Preserved invalid-theme sanitization (`"cyan"`) and secret-key stripping so existing tests remain green.

3. **Live Whole-App Retheming (`desktop/app.py`, `desktop/energy_core.py`)**
   - Implemented `_build_color_map()` and recursive `_retheme_widget_tree()` to remap colors live across `root`, `rail`, `header`, `main_area`, `view_host`, `chat`, `feed_frame`, `composer_bar`, `missions` (Activity), `intelligence` (Memory), `camera`, `testing`, `voice`, and `settings` without restart.
   - Updated `EnergyCoreCanvas` to use `is_sakura_theme()` so both Light and Dark themes show drifting sakura petals and the Akari crest emblem.
   - Added daylight rice-paper atmospheric veil in Light mode and subtle midnight indigo wash in Dark mode on the sanctuary Home backdrop; adapted vertical `ユブラジ` katakana and `AKARI` text contrast for both modes.
   - Fixed subtitle/quick-action spacing (`anchor="n"` at `core_cy + 176`) and high-DPI header/rail sizing (`70px` header, `68px` nav items).

## Honest Note on Minor Unthemed Detail
- In Dark mode chat view (`chat_dark.png`), the `ttk.Scrollbar` (`clam` theme) still displays a bright OS-style trough because `clam` ignores part of `troughcolor` during dynamic reconfiguration. Core reading area, bubbles, header, rail, composer, and panels all retheme cleanly.

## Verification
- **Screenshots captured & visually inspected:**
  - `home_light.png` (warm rice-paper daylight sanctuary, crisp `AKARI`, `ユブラジ`, samurai guardian, original lantern, unclipped header/rail, clean button spacing)
  - `chat_light.png` (warm ivory transcript, muted indigo user bubble, sakura Akari header)
  - `home_dark.png` (midnight indigo/plum moonlit sanctuary, crisp `AKARI`, `ユブラジ`, samurai guardian, original lantern)
  - `chat_dark.png` (layered indigo/plum transcript, moonlight text, sakura highlights)
- **Focused desktop UI tests:** `22 passed` in `9.051s` (`test_phase_10_16_akari_identity`, `test_phase_10_16_ui_redesign`, `test_desktop`), including new `test_06_light_and_dark_theme_switch_updates_entire_app`.
- **Full deterministic suite:** `965 tests in 124.719s — OK (skipped=23)`, exit code `0`.
- **Pre-existing local files preserved:** 7 unstaged files, 6 untracked Phase 10.5 `JR_AETHRON_*.md` documents, and `data/` were left untouched and unstaged.
