# AETHRON — Mission Skill Resolution Bugfix Report

Date: 2026-12-20  
Project: `C:\AETHRON`  
Branch: `master`  
Baseline commit: `af75291` (`docs: add Phase 3.4 premium UI redesign report`)  
Remote: `https://github.com/Yuvraj-source/AETHRON.git`

---

## 1. Root Cause

Read-only inspection of the live database (`data/aethron_missions.db?mode=ro`) confirmed that mission `83b1ee03-56a3-437f-acc7-9a213f093fb3` (**`Hyderabad QC Microbiology Job Opportunities`**) was created on **`2026-12-14`** under the legacy v1 schema — *before* Phase 2.4 skills existed.

- **All 7 steps** are manual / external web-research tasks (`"Search online job portals"`, `"Check company websites"`, `"Network with professionals"`, `"Check job fairs and recruitment events"`, `"Shortlist top 3 companies"`, `"Review job descriptions and requirements"`, `"Prepare application materials"`).
- **All 7 steps** have `skill_name: null` and `input_params: null`.
- **The bug was NOT in `SkillRegistry` or built-in skill registration** (all 12 built-in OS/memory skills are properly registered).
- **Two defects combined to produce the confusing error:**
  1. `MissionExecutor._evaluate_step()`, `_denied_result()`, and `_execute_step()` did not distinguish **`skill_name is None` (no executable skill assigned)** from a **non-empty unregistered skill name**, formatting `f"Skill {skill_name!r} is not registered."` → **`"Skill None is not registered."`** with `verification_outcome = "skill_not_registered"`.
  2. `MissionPlanner._parse_and_validate_plan()` silently accepted steps with missing or `null` `skill_name` (and emitted zero warning when `skill_name` was `null`/`None` vs unknown), with no strict option to reject unexecutable plans before persistence.

---

## 2. Exact Faulty Data Flow

```text
Legacy v1 mission step (skill_name=None, title="Search online job portals")
  └── MissionExecutor._prepare_step()
        ├── _match_skill("Search online job portals", ...) -> None (no web-search skill exists)
        └── prepared["skill_name"] remains None
              └── MissionExecutor._evaluate_step()
                    ├── if not skill_name or not self.registry.has(skill_name):
                    └── returned "Skill None is not registered."
                          └── MissionExecutor._denied_result()
                                └── failed step & mission with verification_outcome="skill_not_registered"
```

*(Side observation noted in read-only event log, left untouched because `core/missions/mission_store.py` holds a pre-existing unstaged BOM diff: events 4–6 showed `mission_cancelled → mission_paused → mission_resumed`, indicating `pause_mission()` should eventually guard against pausing terminal `cancelled` missions.)*

---

## 3. Files Changed

| File | Scope |
|---|---|
| `core/missions/mission_executor.py` | Added `_unassigned_skill_message()`; separated `no_skill_assigned` (`skill_name` is `None`/blank) from `skill_not_registered` (non-empty string absent from registry) in `_evaluate_step()`, `_denied_result()`, and `_execute_step()` with clear, actionable error messages. |
| `core/missions/mission_planner.py` | Added `unexecutable_steps` to `PlanResult`; always warns on missing/`null`/unknown/unavailable `skill_name`; added `require_executable_skills: bool = False` option to reject unexecutable plans *before* persistence; clarified `PLANNER_PROMPT` so models never assume web-search/external portal skills exist when absent from `AVAILABLE SKILLS`. |
| `desktop/app.py` | In Mission Control Center timeline, pending steps with no assigned skill now honestly show `manual / no skill assigned`. |
| `tests/test_mission_skill_resolution.py` *(new)* | 10 focused regression tests covering all requested scenarios using temporary SQLite DBs. |
| `AETHRON_MISSION_SKILL_RESOLUTION_BUGFIX_REPORT.md` | This report. |

No changes were made to `data/aethron_missions.db`, `data/aethron_memory.db`, `.env`, `SkillRegistry`, or the 5 pre-existing unstaged `core/` BOM/line-ending diffs.

---

## 4. Existing Failed Mission Compatibility & Recovery

- **Live DB untouched:** `Hyderabad QC Microbiology Job Opportunities` remains preserved intact (`1 mission, 7 steps`).
- **Behavior on retry/inspection:** Clicking **Start / Resume** on any unassigned step now reports honestly:
  > `Step 3 ('Network with professionals') has no assigned registered skill. No built-in skill matches this step automatically; complete it manually, assign a supported skill, or re-plan the mission.`
  with `verification_outcome = "no_skill_assigned"` (never `"Skill None is not registered."`).
- **Web research honesty:** No fake web-search or job-portal skill was registered; web research remains explicitly deferred until search reliability (DuckDuckGo anti-bot failures) is addressed.

---

## 5. Test Results

### Deterministic Tests
- **Compile check:** `python -m py_compile core/missions/mission_executor.py core/missions/mission_planner.py desktop/app.py tests/test_mission_skill_resolution.py` → **Exit 0**.
- **Focused regression suite (all 10 requested cases):** `python -m unittest tests.test_mission_skill_resolution -v` → **10/10 OK (1.701 s)**.
- **Full 20-module deterministic suite:** **`Ran 366 tests in 26.869s — OK (skipped=1)`**
  - Passed: 365 | Skipped: 1 (pre-existing gated live OpenAI skip) | Failures: 0 | Errors: 0.

### Live Local Ollama Planning Smoke Test (Temp DB)
Run via `create_provider("ollama")` (`llama3.2:3b`) against a temporary SQLite DB (`tempfile.TemporaryDirectory()`, live DB untouched):
```text
provider: ollama
error: None
needs_clarification: False
unexecutable_steps: []
warnings: []
  step 1: Check system status | skill=system_status | params={}
  step 2: Get current time | skill=date_time | params={"kind": "time"}
exec_status: completed outcome: completed
```

---

## 6. Remaining Risks & Follow-Ups

- `MissionStore.pause_mission()` currently permits transitioning a `cancelled` mission to `paused` (observed in read-only event log; recommended for a small future lifecycle hardening fix once the pre-existing BOM diff in `mission_store.py` is resolved).
- Real web-search/job-portal automation is not implemented; goals requiring web browsing or external portals cannot auto-execute until a real verified skill is added.
- Live OpenAI planning remains blocked by API credits per earlier report.

---

## 7. Git Commits & Push Status

| Commit | Message |
|---|---|
| `af75291` | `docs: add Phase 3.4 premium UI redesign report` (baseline) |
| `bba66c4` | `fix(missions): distinguish unassigned skills from unregistered skills` |

Report commit created immediately after saving this file and pushed to `origin/master`.
