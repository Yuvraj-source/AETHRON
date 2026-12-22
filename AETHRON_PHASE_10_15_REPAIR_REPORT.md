# AETHRON Phase 10.15 — Repair Report

**Date:** 2026-12-22

## Files Modified / Added
- `core/automation/browser.py`: Added hard WhatsApp domain/URL check inside `validate_url()`.
- `core/research/web_retrieval.py`: Added hard WhatsApp domain/URL check inside `fetch_page()` before opening any HTTP connection.
- `core/automation/user_directed.py`: Broadened `_WHATSAPP_RE` to cover `whatsapp.com` and `whatsapp.net`.
- `core/automation/windows_apps.py`: Broadened `_EXCLUDED_APP_RE` to cover `whatsapp.com` and `whatsapp.net`, and added `_REGISTRY_CACHE_LOCK = threading.Lock()` around `_REGISTRY_CACHE`.
- `tests/test_phase_10_15_security_and_integration.py`: 4 regression tests verifying zero bypass across `browser.py`, `web_retrieval.py`, and `windows_apps.py`, plus `_REGISTRY_CACHE_LOCK`.

## Scope Control
Zero new features, zero unrelated refactoring, zero Jr. AETHRON changes, zero mutations to `data/`.
