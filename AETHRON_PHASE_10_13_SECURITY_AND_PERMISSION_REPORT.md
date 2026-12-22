# AETHRON Phase 10.13 — Security & Permission Report

**Date:** 2026-12-22

---

## Hard WhatsApp Exclusion (Defense in Depth)
- Blocks `whatsapp`, `whats app`, `web.whatsapp.com`, `wa.me`, `whatsapp.exe`, and `whatsapp://` (case-insensitive) at **3 independent layers**:
  1. `plan_user_directed_action()` → `status="blocked_whatsapp_policy"`, `blocked=True`.
  2. `execute_user_directed_action()` → refuses even if `approved=True` and `send_approved=True`.
  3. `core/automation/windows_apps.py` (`resolve_windows_application()`, `open_url_in_default_browser()`) → refuses even direct low-level callers.

## Other Enforced Boundaries
- **Explicit approval required** for every desktop/browser action (`approved=False` → `approval_required`).
- **Drafting email ≠ permission to send:** `"Send an email ..."` without `send_approved=True` returns `send_approval_required` (`sent=False`).
- **No invented recipients:** bare names (e.g., `"John"`) return `clarification_required`.
- **Credential & secret handling blocked** (`password`, `passcode`, `otp`, `api key`, `credit card`, `cvv`, `bank login` → `blocked_policy`).
- **Destructive/financial keywords blocked** (`delete all`, `format c:`, `purchase`, `checkout`, `transfer money`, `pay` → `blocked_policy`).
- **Safe AST arithmetic only:** zero `eval()` / `exec()`; rejects `__import__` and huge exponents.
- **No unrestricted shell execution** (`shell=True` absent; `cmd`/`powershell`/`pwsh`/`wt` remain blocked).
