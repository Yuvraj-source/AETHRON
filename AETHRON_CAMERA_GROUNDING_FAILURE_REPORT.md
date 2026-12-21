# AETHRON Camera Grounding Investigation — V01/V02 Failure Report

**Date:** 2026-12-21  
**Repository:** `C:\AETHRON` (`https://github.com/Yuvraj-source/AETHRON.git`)  
**Branch / Baseline Commit:** `master` at `d75492b` (Phase 8.1 complete)  
**Key New / Updated Files:**
- [grounding.py](file:///C:/AETHRON/core/vision/grounding.py)
- [live_testing.py](file:///C:/AETHRON/core/testing/live_testing.py)
- [camera_panel.py](file:///C:/AETHRON/desktop/camera_panel.py)
- [test_camera_grounding.py](file:///C:/AETHRON/tests/test_camera_grounding.py)

---

## 1. Root Cause of V01 & V02

Both **V01** (camera closed) and **V02** (camera open in the Camera panel, same prompt submitted) failed for the **exact same architectural reason**:

1. `LiveTestingSessionManager.execute_task()` (and the text chat path `orchestrator.process()`) had **no visual evidence gate**.
2. Submitting a camera/scene prompt in Live Testing (`mode="normal"` or `mode="cognitive_loop"`) routed the prompt straight to the **text-only `llama3.2:3b` model** with **zero image attached** — even when the Camera panel was open!
3. Because `llama3.2:3b` never saw a frame, it hallucinated the generic webcam cliché (*"a man sitting at a desk with a laptop, notebook, and pen"*), claiming it was viewing the camera.
4. Additionally, `CameraSessionController` in `desktop/camera_panel.py` did not expose a grounding debug report with frame hash, dimensions, raw vision output, or fallback indicators.

---

## 2. Complete Pipeline Findings

- **Real webcam + `moondream:latest` path (`core/vision/camera.py` + `core/vision/inference.py`):** **Healthy.** `run_vision_inference()` already rejects text-only model names (`is_vision_model_name`), validates image magic bytes, deletes ephemeral files (`retain=False`), and forces `verified=False`.
- **Gap found in Live Testing / text-routing path (`core/testing/live_testing.py`):** Did not detect visual/camera questions or block them when no frame was attached.
- **Gap found in diagnostics (`desktop/camera_panel.py`):** No `frame_hash`, `frame_dimensions`, `frame_stale`, `text_only_fallback_used`, or `cached_observation_used` tracking.

---

## 3. Live Validation Evidence (Genuine Webcam + Moondream)

Executed live ephemeral capture (`retain=False`, temp PNG deleted after inference) against real laptop webcam + Ollama `moondream:latest`:

```text
CAPTURE: {"status": "ok", "verified": true, "retain": false}
Gate Status:              grounded_unverified
Camera Available/Active:  True / True
Frame Captured:           True
Frame Timestamp:          2026-12-21T13:50:43.167709+00:00
Frame Dimensions:         640x480
Frame Hash (SHA256[:16]): df55bc14028fc6d7
Frame Stale:              False
Passed To Inference:      True
Inference Provider/Model: ollama / moondream:latest
Inference Ran:            True
From Current Frame:       True
Text-Only Fallback Used:  False
Cached Observation Used:  False
Unsupported Claims:       none
Verified (always False):  False
Error Detail:             none

Raw Vision Output:
The image shows a bedroom with a white wall and a blue curtain with a floral
pattern. The curtain is partially open, allowing a small amount of light to
enter the room. The room appears to be empty, with no other objects or people
visible. The focus of the image is on the curtain, which is the main subject
of the photograph.
```

- **Compare with V01/V02:** Zero hallucinated desk, laptop, notebook, or pen when routed through the real webcam + `moondream:latest` path.
- **Honest epistemic note:** Moondream output remains `verified=False` (`grounded_unverified`) because model perception is still an interpretation, not verified ground truth.

---

## 4. Implemented Fixes

1. **Visual Evidence Gate & Diagnostics (`core/vision/grounding.py`):**
   - `is_visual_scene_question(text)` detects camera/webcam/live-scene requests.
   - `enforce_visual_evidence_gate(...)` enforces:
     - Camera unavailable → `camera_unavailable`
     - Capture failure → `camera_capture_failed`
     - Camera closed / no frame → `blocked_missing_visual_evidence`
     - Text-only fallback / unpassed frame / empty response → `vision_inference_failed`
     - Stale or cached frame → `stale_frame` (`final_answer_from_current_frame=False`)
     - Valid current frame + vision model → `grounded_unverified` (`verified=False`)
   - `detect_unsupported_scene_claims(final_answer, raw_vision_output)` flags concrete scene nouns introduced without appearing in raw vision output.
   - Records `frame_hash` (SHA-256[:16]), `frame_dimensions`, `frame_timestamp`, `frame_age_s`, provider/model, raw vision output, fallback flags, and errors.

2. **Live Testing Mode Gate (`core/testing/live_testing.py`):**
   - `MODE_NORMAL` and `MODE_COGNITIVE_LOOP` now run `is_visual_scene_question(task)` and immediately block with `STATUS_BLOCKED` / `blocked_missing_visual_evidence` without ever invoking text-only `orchestrator.process()`.

3. **Camera Grounding Debug Metadata (`desktop/camera_panel.py`):**
   - `CameraSessionController` records `self._last_grounding_meta` on every inference and exposes `get_grounding_debug_report()` returning the full formatted grounding report.

---

## 5. Regression Tests (`tests/test_camera_grounding.py`)

**10 / 10 passed (`0.009s`)**:
1. Camera closed and no frame supplied → `blocked_missing_visual_evidence`.
2. Camera open but capture failure → `camera_capture_failed`.
3. Valid current frame + successful inference → `grounded_unverified`, `verified=False`, exact dimensions & hash.
4. Stale frame supplied → `stale_frame`, `final_answer_from_current_frame=False`.
5. Text-only fallback attempting visual observation → `vision_inference_failed`.
6. Empty vision model response → `vision_inference_failed`.
7. Frame captured but not passed into inference → `vision_inference_failed`.
8. Final answer containing unsupported claims (`desk`, `laptop`, `notebook`, `pen`) → all 4 flagged in `unsupported_claims`.
9. Camera unavailable → `camera_unavailable`.
10. Live Testing Mode blocks V01/V02 camera prompts without calling `orchestrator.process()`.

- **Full deterministic test suite (`unittest discover -s tests -p "test_*.py"`):** **`Ran 808 tests in 111.165s — OK (skipped=23)`** (+10 new regression tests; 0 failures, 0 errors).

---

## 6. Remaining Uncertainty & Manual Testing Instructions

- **Remaining uncertainty:**
  - `moondream:latest` (1.7 GB) is fast on CPU but can still misread fine details, lighting, or partially occluded people. Always treat `grounded_unverified` descriptions as unverified model interpretations.
  - Direct text chat (`desktop/app.py` → Chat view) should still be tested manually to confirm whether a user wants an automatic prompt redirecting them to the Camera panel.
- **Manual testing instructions:**
  1. Launch `.venv\Scripts\python.exe desktop/run_desktop.py`.
  2. In **`🧪 Test`**, submit `"Look through my camera and describe what you see."` — confirm it returns **`blocked`** / **`blocked_missing_visual_evidence`** (no hallucinated desk/laptop!).
  3. Switch to **`◫ Camera`**, click **Start Camera**, capture a frame, and ask `"Describe what you see."` — confirm the real `moondream:latest` answer matches your actual scene.
