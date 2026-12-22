# AETHRON UI Correction — Akari Identity, Samurai Character & Lantern Restoration

## Summary
Applied all requested visual and identity corrections to the Sakura Home screen while preserving AETHRON platform branding, existing layout, navigation (`Home`, `Activity`, `Memory`, `Settings`), rotating energy core, Appearance selector (`Sakura` / `Default`), and backend functionality.

## Implemented Corrections

1. **Naming Consistency — `AKARI` (`desktop/app.py`)**
   - Changed the Sakura Home center heading from `AKIRA` to **`AKARI`** (on both the sanctuary canvas and `self.welcome_title`).
   - Preserved `AETHRON` branding in the window title bar and header.
   - Verified zero remaining `AKIRA` / `Akira` references across `desktop/*.py`.

2. **User Name in Japanese Katakana — `ユブラジ` (`desktop/app.py`)**
   - Replaced vertical English letters `Y U V R A J` with vertical Japanese katakana **`ユブラジ`** (`ユ`, `ブ`, `ラ`, `ジ`) inside the left shoji window pane.
   - Verified installed Windows Japanese fonts (`Yu Gothic UI`, `Yu Gothic`, `MS Gothic`) and used **`Yu Gothic`** for crisp, legible glyph rendering with zero English letters alongside it.

3. **Removed Artificial Lantern Flame Animation (`desktop/app.py`)**
   - Completely removed `_draw_lantern_flame()`, `self._flame_phase`, `"lantern_flame"` canvas items, and the flame tick in `_animate_loop()`.
   - Restored the stone lantern's original artwork lighting from `desktop/assets/akari_sanctuary_bg.png`.

4. **Samurai Guardian Character (`desktop/assets/akari_sanctuary_bg.png`)**
   - Updated the `1280×720` sanctuary backdrop with a clearly visible, dignified Japanese samurai warrior in dark indigo/slate `o-yoroi` armor with antique gold crescent-crested `kabuto` helmet, standing on a misty rocky bank on the left shore — fully clear of the central energy core, heading, welcome text, and quick-action buttons.
   - Preserved the exact shoji frames, sakura branches, crescent moon, castle, bottom-left stone lantern, and bottom-right katana/folding fan/wooden lantern.

## Verification
- **Live UI Screenshot Captured & Inspected:** `sakura_home_preview.png` (`1240×800`) confirmed `AKARI`, vertical `ユブラジ`, seamless core blending over sakura/moon, samurai guardian on the left shore, and original stone lantern lighting restored.
- **Focused desktop UI tests:** `21 passed` in `5.040s` (`test_phase_10_16_akari_identity`, `test_phase_10_16_ui_redesign`, `test_desktop`), including updated `test_05_sakura_home_akari_katakana_and_no_lantern_flame`.
- **Full deterministic suite:** `964 tests in 103.723s — OK (skipped=23)`, exit code `0`.
- **Pre-existing local files preserved:** 7 unstaged files, 6 untracked Phase 10.5 `JR_AETHRON_*.md` documents, and `data/` were left untouched and unstaged.
