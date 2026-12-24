# AETHRON — Phase 10.18B: Voice State Verification, Multi-Step Execution & Approval Policy Simplification

## 1. Root Causes Identified
1. **Compound Command `"Open Chrome and play a Justin Bieber song on YouTube."` Stopped Early:**
   - `user_directed.py` set `requires_approval=True` for ordinary non-destructive actions (`youtube_play`, `calculator`), so `orchestrator._try_direct_user_action()` stopped and returned `[awaiting_approval]`.
   - `explicit_browser` regex in `user_directed.py` only checked `"in Chrome"` / `"using Chrome"` and missed leading `"Open Chrome and ..."` compound phrasing.
2. **WhatsApp Approval Prompt Not Explicit:**
   - `orchestrator._try_direct_user_action()` immediately returned `[blocked_policy]` without asking the user for explicit per-action approval using the required wording.
3. **Orb State Verification Needed Timestamps & Explicit Unknown/Completed States:**
   - `VoiceCompanionService.status()` did not include `state_updated_at` or monotonic `telemetry_seq`, and `desktop/akari_orb.py` lacked explicit `completed` and `unknown` states.

## 2. Repairs Implemented
- **`core/automation/user_directed.py`:**
  - Removed unnecessary `requires_approval=True` from `youtube_play` and `calculator` so normal user-directed browsing/app launches execute directly.
  - Extended `explicit_browser` regex to extract leading `"open|launch <browser> and ..."` commands (e.g. `"Open Chrome and play a Justin Bieber song on YouTube."` → `browser="Chrome"`, `action_kind="youtube_play"`, `requires_approval=False`, `target="https://www.youtube.com/results?search_query=a+Justin+Bieber+song"`).
  - Preserved email send approval gating (`gmail_compose`) and destructive/credential policy blocks.
- **`core/intelligence/orchestrator.py`:**
  - Added single-use explicit WhatsApp approval gate returning:
    `"[awaiting_approval] Master Yuvi, this action requires your approval because it involves WhatsApp. Do you approve?"`
  - Tracks `_pending_whatsapp_command` strictly for that one action (never blanket approval). Declining/cancelling executes nothing (`[blocked_policy]`). Even after explicit `"yes"`, automated WhatsApp interaction remains safely disabled by the existing hard exclusion (no WhatsApp content read or sent).
- **`core/voice/companion_service.py`:**
  - Added `state_updated_at` timestamp and monotonic `telemetry_seq` to `status()` and each event entry.
- **`desktop/akari_orb.py`:**
  - Added explicit `ORB_COMPLETED = "completed"` and `ORB_UNKNOWN = "unknown"` states. Unrecognized/malformed states now report `unknown` instead of silently collapsing to `service_unavailable`.
- **`tests/test_phase_10_17_runtime_recovery.py`:**
  - Updated `test_03` to verify the exact WhatsApp approval prompt and cancel-blocks-execution flow.

## 3. Verification Results
- **Compound command plan check:**
  `kind: youtube_play`, `browser: Chrome`, `req_approval: False`, `status: planned`, `target: https://www.youtube.com/results?search_query=a+Justin+Bieber+song`
- **Focused automated tests:** **`15/15` passed** (`test_phase_10_17_runtime_recovery`, `test_akari_orb`, `test_background_voice_companion`).
- **Not executed automatically (requires live browser/human voice):** Visual Chrome navigation and playback verification on YouTube (Playwright not installed, so playback remains honestly reported as `completed_unverified`), and live spoken orb state observation.

## 4. Git Safety
- Pre-existing unrelated unstaged files (6), untracked Phase 10.5 `JR_AETHRON_*.md` documents (6), and `data/` were preserved untouched and unstaged.
