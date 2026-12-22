# AETHRON Phase 10.14 — Real Desktop & Browser Automation Report

**Date:** 2026-12-22  
**Branch / Baseline Commit:** `master` at `20cf164` (Phase 10.13)

---

## 1. Root Cause of Observed YouTube Bug
User command: `"Search YouTube for Believer by Imagine Dragons and open the search results."`  
Observed failure: `Application 'search results' is not recognized or installed` (`strategy=approved_exec:windows_open_steps`).

**Exact root cause:**
1. `core/testing/safe_task_tools.py:parse_local_task()` never called `core/automation/user_directed.py:plan_user_directed_action()`.
2. The request fell through to `parse_open_intent_steps()`, which split on `"and"` into `"Search YouTube for Believer by Imagine Dragons"` (dropped — no `open` verb) and `"open the search results"` (misparsed as a Windows app named `"search results"`).
3. `user_directed.py`'s YouTube regex only covered a narrow subset of phrasings.

## 2. Repairs Implemented
1. **`core/automation/user_directed.py`:** Added general `_extract_youtube_query()` handling varied natural-language YouTube queries (`search YouTube for X and open the search results`, `open YouTube and find X`, `find the song X on YouTube`, `open the YouTube results for X`, `play X on YouTube`, `open YouTube in Chrome and search for X`), preserving query and explicit browser without brittle literal hacks. Bare `"open YouTube"` still falls through cleanly to the standard URL opener.
2. **`core/testing/safe_task_tools.py`:** Wired `plan_user_directed_action()` at step `0` of `parse_local_task()` before `parse_open_intent_steps()`. Added `kind="blocked_policy"` and `kind="user_directed"` dispatch in `execute_parsed_local_action()`.
3. **`core/testing/live_testing.py`:** Immediate `STATUS_BLOCKED` (no `Approve & Run` prompt!) for `blocked_policy` / `blocked_whatsapp_policy`; clean honest status mapping for `draft_ready_unverified`, `send_approval_required`, and `completed_unverified`.

## 3. Optional External Dependencies (Not Installed in `.venv`)
- **Playwright (DOM interaction & YouTube playback verification):** `pip install playwright && playwright install chromium`
- **Desktop GUI typing/saving (Notepad/Calculator UI control):** `pip install pywinauto` (or `pyautogui`)
Without these optional packages, AETHRON honestly stays `completed_unverified` / `draft_ready_unverified` (`verified=False`) rather than fabricating playback, typing, or email-sent claims.
