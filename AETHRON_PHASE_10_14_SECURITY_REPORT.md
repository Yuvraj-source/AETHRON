# AETHRON Phase 10.14 — Security & WhatsApp Exclusion Report

**Date:** 2026-12-22

---

## Defense-in-Depth WhatsApp Exclusion
Enforced across **4 layers** (now including the real desktop Live Testing panel path!):
1. `core/automation/user_directed.py:plan_user_directed_action()` → `blocked_whatsapp_policy`
2. `core/automation/user_directed.py:execute_user_directed_action()` → refuses even with `approved=True, send_approved=True`
3. `core/automation/windows_apps.py` (`resolve_windows_application`, `open_url_in_default_browser`) → refuses direct low-level callers
4. `core/testing/safe_task_tools.py` + `core/testing/live_testing.py` → returns immediate `STATUS_BLOCKED` / `blocked_whatsapp_policy` with **empty `approval_id`** (never even prompts `Approve & Run`).

## Preserved Safety Controls
- Single-use approval tokens for all allowed desktop/browser actions.
- Drafting Gmail never implies permission to send (`send_approval_required`, `sent=False`).
- Bare recipient names (`"John"`) return `clarification_required`.
- Credential/secret handling and destructive/financial keywords stay blocked.
- Zero `eval()`, zero `shell=True`, zero Jr. AETHRON expansion.
