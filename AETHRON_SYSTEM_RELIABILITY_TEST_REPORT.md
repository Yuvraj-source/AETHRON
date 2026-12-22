# AETHRON Phase 10.2 — System Reliability Test Report

**Date:** 2026-12-22  
**Branch / Baseline Commit:** `master` at `c2df82c`

---

## 1. Test Campaign Results

- **Focused Phase 10.2 + 9.3.2 + 9.3 tests (`test_phase_10_2_system_reliability`, `test_phase_9_3_2_pipeline_reliability`, `test_windows_execution`):** **15/15 passed** in `0.410s`.
- **Live Windows Registry discovery probe (read-only `winreg`):** **PASS** — `list_installed_browsers()` returned `["brave", "chrome", "firefox", "msedge"]`. `resolve_windows_application()` resolved:
  - `Firefox` → `C:\Program Files\Mozilla Firefox\firefox.exe` (`available_usable`, Windows Registry App Paths)
  - `Brave browser` → `C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe` (`available_usable`, Windows Registry App Paths)
  - `Google Chrome` → `C:\Program Files\Google\Chrome\Application\chrome.exe` (`available_usable`, Windows Registry App Paths)
  - `Microsoft Edge` → `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` (`available_usable`, Windows Registry App Paths)
  - `Microsoft Excel` → `C:\Program Files\Microsoft Office\Root\Office16\EXCEL.EXE` (`available_usable`, Windows Registry App Paths)
  - `Microsoft Word` → `C:\Program Files\Microsoft Office\Root\Office16\WINWORD.EXE` (`available_usable`, Windows Registry App Paths)
  - `Calculator` → `C:\WINDOWS\system32\calc.exe` (`available_usable`, PATH)
  - `Notepad` → `C:\WINDOWS\system32\notepad.exe` (`available_usable`, PATH)
  - *Known nuance:* `PowerPoint` returned `not_installed` because its Registry `App Paths` key is `powerpnt.exe` rather than `powerpoint.exe` (reported honestly; no ad-hoc alias added).
- **Full deterministic test suite (`unittest discover -s tests -p "test_*.py"`):** **905 passed, 23 skipped, 0 failed** in `70.435s` (exit code `0`).

---

## 2. Manual Windows Desktop Validation Checklist

Run `.venv\Scripts\python.exe desktop/run_desktop.py` and verify:
1. **`🧪 Test` → `Open Wikipedia in Firefox.` → `Approve & Run`** (confirm Firefox launches with Wikipedia).
2. **`🧪 Test` → `Open Brave browser.` → `Approve & Run`** (confirm Brave resolves dynamically & launches).
3. **`🧪 Test` → `Open Microsoft Excel.` → `Approve & Run`** (confirm Excel resolves dynamically & launches).
4. **`🧪 Test` → `Open ChatGPT in Chrome.` → `Approve & Run`** (confirm ChatGPT opens specifically in Chrome).
5. **`🧪 Test` → `Open Wikipedia in Opera.` → `Approve & Run`** (confirm honest `app_not_found` with dynamically discovered installed browsers listed, no silent substitution).
6. **`🧪 Test` → `go to desktop create a folder name it as 2027 and inside that create a word file name it as 2025` → `Approve & Run`** (confirm `Desktop\2027\2025.docx`).
7. **`◫ Camera` → Start Camera → Capture Image → Ask AETHRON** with a printed bottle/label.
8. **Voice view** — repeat 3–5 short human speech prompts to validate STT/TTS turn-taking.
