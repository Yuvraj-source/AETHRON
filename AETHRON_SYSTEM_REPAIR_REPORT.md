# AETHRON Phase 10.2 — System Repair Report

**Date:** 2026-12-22  
**Modified / Added Files:**
- [windows_apps.py](file:///C:/AETHRON/core/automation/windows_apps.py)
- [test_phase_10_2_system_reliability.py](file:///C:/AETHRON/tests/test_phase_10_2_system_reliability.py)

---

## 1. Root Cause Proven

Live Windows Registry inspection confirmed that `firefox.exe`, `brave.exe`, `excel.exe`, and `powerpnt.exe` were all installed and registered under `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths` — while `shutil.which("firefox")` returned `None`.

Because `core/automation/windows_apps.py` only checked `_APP_ALIASES` + `PATH`, **any registered Windows application outside that hardcoded list failed** (including Firefox, Brave, Excel, PowerPoint, etc.).

---

## 2. Structural Repairs Implemented

1. **`discover_registry_app_paths()` (stdlib `winreg`, read-only, zero new deps):**
   - Scans `HKCU` and `HKLM` under both `SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths` and `SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths`.
   - Verifies every discovered file exists on disk (`os.path.isfile`) and automatically excludes blocked unrestricted shells (`cmd`, `powershell`, `pwsh`, `wt`).
2. **`list_installed_browsers()`:**
   - Dynamically discovers installed browsers on the current machine (no hardcoded assumption).
3. **`AppResolution.availability_status`:**
   - Distinguishes `available_usable`, `not_installed`, `blocked_shell`, and `unknown`.
4. **Integrated resolution in `resolve_windows_application()`:**
   - Resolves in order: blocked shell check → `AETHRON` launcher → known aliases (`PATH`, known paths, **and** Registry) → dynamic Registry `App Paths` (exact stem, compact match, substring/word-boundary match) → generic `PATH`.
5. **Honest missing-browser diagnostics:**
   - Never silently substitutes a different browser when an explicit browser is missing; reports dynamically discovered alternatives (`Available registered browsers: ...`).
