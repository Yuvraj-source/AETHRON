# AETHRON UI Visual Refinement — AKIRA, Samurai & YUVRAJ

## Summary
Refined the Sakura Home screen in `desktop/app.py` and `desktop/energy_core.py` based on the annotated live screenshot, preserving all existing navigation, quick-action buttons, rotating energy core, Appearance options (`Sakura` / `Default`), and backend functionality.

## Implemented Changes

1. **Central Identity — `AKIRA` (`desktop/app.py`)**
   - Updated the Sakura Home heading from `AETHRON · Akari` to `AKIRA` (rendered directly on the sanctuary canvas with subtle shadow, and mirrored on `self.welcome_title`).
   - Preserved the rotating energy core above the heading, the `Say "Hey Akari" or type below.` welcome text, and the 3 quick-action buttons below.

2. **Removed Harsh Dark Corner Boxes & Blended Center Panel (`desktop/app.py`, `desktop/energy_core.py`)**
   - Replaced the opaque `welcome_inner` frame and `Label` backdrop with a unified `tk.Canvas` (`self._sanctuary_canvas`).
   - Added `EnergyCoreCanvas.set_backdrop_photo()` so the exact cropped sanctuary patch renders behind the rotating core rings and particles — eliminating the dark rectangular corners blocking the sakura branches and crescent moon.
   - Added a soft, Gaussian-blurred elliptical scrim behind only the lower heading/subtitle/buttons region for legibility.
   - Removed the two small stray orange lantern-glow circles flanking the core in `EnergyCoreCanvas._draw_glow_layers()`.

3. **Vertical `YUVRAJ` Label (`desktop/app.py`)**
   - Rendered English letters only (`Y` `U` `V` `R` `A` `J`), arranged vertically inside the left shoji window pane (`x_norm = 0.066`, `y_norm = 0.21..0.62`), styled in crisp serif ivory (`#EADEC6`) with subtle shadow and cover-fit scaling on resize.
   - All 4 primary sidebar destinations (`Home`, `Activity`, `Memory`, `Settings`) remain unchanged.

4. **Animated Stone Lantern Flame (`desktop/app.py`)**
   - Added `_draw_lantern_flame()` mapped to the measured bottom-left stone lantern opening (`x_norm = 0.1543`, `y_norm = 0.8612`) with soft breathing amber glow, warm golden/orange teardrop layers, and gentle irregular harmonic flicker updated in `_animate_loop()`.
   - Paused automatically when minimized; cleared cleanly when switching to Default (`cyan`) mode.

## Blocked Item (Honest Status)
- **Samurai Character Background Edit:** Invoking `image-generator` to add a traditional Japanese samurai warrior standing on the left misty shore of `desktop/assets/akari_sanctuary_bg.png` failed with a transient service capacity error (`HTTP 503 UNAVAILABLE: No capacity available for model gemini-nano-banana-3 on the server`). No crude placeholder drawing was inserted; the existing `akari_sanctuary_bg.png` was preserved untouched. Retry when image-generation capacity is available.

## Verification
- **Focused desktop UI tests:** `21 passed` in `2.460s` (`test_phase_10_16_akari_identity`, `test_phase_10_16_ui_redesign`, `test_desktop`), including new `test_05_sakura_home_akira_yuvraj_and_lantern_flame`.
- **Full deterministic suite:** `964 tests in 76.004s — OK (skipped=23)`, exit code `0`.
- **Pre-existing local files preserved:** 7 unstaged files, 6 untracked Phase 10.5 `JR_AETHRON_*.md` documents, and `data/` were left untouched and unstaged.
