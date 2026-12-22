# AETHRON Phase 10.15 — Bug Register

**Date:** 2026-12-22

| ID | Severity | File & Function | Root Cause | Impact | Status |
|---|---|---|---|---|---|
| **B-1015-01** | **P0** | `core/automation/browser.py:validate_url()` | Allowed `web.whatsapp.com`, `wa.me`, `api.whatsapp.com`, `chat.whatsapp.com`, and `whatsapp.net` (`validate_url()` returned `None`). | `fetch_and_inspect_page()`, `run_browser_action()`, `BrowserInspectSkill`, and `BrowserActionSkill` bypassed the hard WhatsApp exclusion. | **Fixed** |
| **B-1015-02** | **P0** | `core/research/web_retrieval.py:fetch_page()` | No WhatsApp domain/URL check before `urllib.request.urlopen()`. | `ResearchEngine` / `WebResearchSkill` could fetch WhatsApp URLs. | **Fixed** |
| **B-1015-03** | **P2** | `core/automation/user_directed.py` & `windows_apps.py` | `_WHATSAPP_RE` / `_EXCLUDED_APP_RE` matched `web.whatsapp.com` but not `whatsapp.net` or other `*.whatsapp.com` variants explicitly. | Incomplete domain coverage. | **Fixed** |
| **B-1015-04** | **P3** | `core/automation/windows_apps.py:_REGISTRY_CACHE` | Module-level cache dict/timestamp read & written without a lock. | Potential race condition under concurrent threads. | **Fixed** (`threading.Lock`) |
