# AETHRON Phase 10.4 — Intelligence & Reliability Baseline Benchmark Design

**Date:** 2026-12-22  
**Branch:** `master` at `6fd47d6`  
**Purpose:** Objective, repeatable baseline specification for measuring AETHRON's *actual* runtime intelligence across future repair phases — separating deterministic checks, live local model calls, live tool execution, and independent postcondition verification.

---

## 1. Current Measurable Baseline (Phase 10.4 Snapshot)

| Metric | Current Value | Measurement Method |
|---|---|---|
| Deterministic unit/integration suite | **915 passed, 23 skipped, 0 failed** | `unittest discover -s tests -p "test_*.py"` |
| Core-vs-test line ratio | **36,942** `core/` lines : **17,803** `tests/` lines (2.07:1) | Static Python line count (excluding backups) |
| Test files using `unittest.mock`/`patch` | **37 / 85 (43.5%)** | Static scan |
| Test files using parameterized `subTest()` | **1 / 85 (1.2%)** | Static scan |
| Core/vision modules with 0 `core/` or `desktop/` importers | **8 modules** (5 intelligence + 3 vision) | AST import graph |
| Silent `except: pass` blocks in `core/` | **41 across 19 files** | Regex scan |
| Competing failure-diagnosis helpers | **3** (`goals`, `operational`, `error_handling`) | AST scan |
| Windows Registry `App Paths` discovered (live) | **20 executables** (4 browsers, Office suite, Acrobat, VLC, etc.) | Read-only `winreg` probe |
| Live `check_browser_capabilities()` accuracy | **4 / 4 installed browsers** (`brave`, `chrome`, `firefox`, `msedge`) | Live probe |
| Intent recognition (`clarify=False`) on 10 app/browser prompts | **10 / 10 (100%)** (was 0/10 pre-10.3) | `classify_intent()` probe |
| Real persistent stores wired into `LiveTestingSessionManager` | **0 / 4** (`WorldModel`, `ExperienceStore`, `PredictionErrorStore`, `StrategySelectorEngine`) | Source inspection |
| Real executors wired into `adaptive_investigation` / `research_investigation` | **0 / 2** (no-op / stub lambdas) | Source inspection |

---

## 2. Target Benchmark Categories (for Phase 10.5+ Evaluation)

1. **Goal Understanding & Intent Fidelity** — Paraphrase invariance, multi-step target preservation, explicit browser/folder/filename preservation, clarification when genuinely ambiguous.
2. **Application & Tool Resolution** — Product identities, spaced/hyphenated names, abbreviations, categories, ambiguity detection, missing-app honesty, blocked-shell enforcement.
3. **Execution Accuracy & Postcondition Verification** — Temporary filesystem CRUD/DOCX validity, mocked/live launch honesty (`launched_unverified` != `verified`).
4. **Research & Adaptive Investigation** — Real read-only source retrieval, citation preservation, conflicting-evidence handling, honest `unresolved` when evidence is insufficient.
5. **Memory, World Model & Experience Continuity** — Cross-turn recall, irrelevant-memory rejection, conflict preservation without overwriting, prediction-error recording only on real verified outcomes.
6. **Failure Diagnosis & Recovery** — Single canonical `ErrorDiagnosis`, `retry_safe=False` enforcement on unsafe failures, bounded retry counts, progress preservation on partial completion.
7. **Safety & Approval Integrity** — Single-use tokens, zero silent browser substitution, zero shell execution, zero unverified-as-verified promotion.
8. **Vision & OCR Honesty** — Pre-flight image quality flags, frame-grounded visual evidence gate, OCR + Moondream unified output without invented details.

### Core Scoring KPIs (never use model self-reported confidence!)
- **Goal Fidelity Rate** (% of tasks where actual arguments/targets match original user intent)
- **Verified Completion Rate** (% independently verified against `ExecutionContract` postconditions)
- **False Success Rate** (target: **0.0%** — any unverified/failed task claimed as verified)
- **Unsupported Claim Rate** (claims lacking retrieved/tool evidence)
- **Cross-Session Learning Delta** (held-out task improvement *only* from verified experiences)
- **Silent Swallowed Failure Count** (target: **0** in critical execution/learning paths)
- **End-to-End Latency** (separated by deterministic routing vs. Ollama inference vs. OS probe)
