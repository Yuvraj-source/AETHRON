# AETHRON Phase 8.2 — Integrated Visual Question Routing & OCR-Aware Perception Report

**Date:** 2026-12-21  
**Repository:** `C:\AETHRON` (`https://github.com/Yuvraj-source/AETHRON.git`)  
**Branch / Baseline Commit:** `master` at `9f39617` (Vision response regression fix complete)  
**Key New / Modified Files:**
- [router.py](file:///C:/AETHRON/core/vision/router.py)
- [camera_panel.py](file:///C:/AETHRON/desktop/camera_panel.py)
- [test_visual_question_router.py](file:///C:/AETHRON/tests/test_visual_question_router.py)

---

## 1. Objective & Architecture Trace

Previously, `desktop/camera_panel.py`'s **Ask AETHRON** action only reused OCR if the user had *manually* clicked **Read Text / OCR** first. Otherwise, text-reading prompts went straight to `moondream:latest`, which could return numeric coordinates or fail validation.

Phase 8.2 introduces a single reusable router in [router.py](file:///C:/AETHRON/core/vision/router.py) that reuses existing `core/vision/ocr.py` (`extract_text_from_image`), `core/vision/inference.py` (`run_vision_inference`), and `core/vision/grounding.py` (`compute_frame_hash`, `extract_png_dimensions`, `enforce_visual_evidence_gate`):

```text
User Question → classify_visual_question_route()
  → Grounding Check (camera_unavailable / missing / stale_frame)
  → Route Execution:
      • text_reading              → rapidocr_onnxruntime first (Moondream NOT called)
      • mixed_visual_text         → Moondream + OCR on the exact same frame hash
      • scene_description         → Moondream VQA
      • object_recognition        → Moondream VQA
      • ambiguous_visual_question → Conservative Moondream VQA + limitation note
  → Source-attributed RoutedVisualResult (verified=False always)
  → CameraSessionController._emit_result() & Grounding Debug Metadata
```

---

## 2. Implemented Capabilities

1. **Visual Question Router (`core/vision/router.py`):**
   - Deterministic, zero-cloud classification across all 5 canonical routes (`scene_description`, `object_recognition`, `text_reading`, `mixed_visual_text`, `ambiguous_visual_question`).
   - Handles natural-language variations (`"Read the label."`, `"What text can you see?"`, `"What does this bottle say?"`, `"Read the expiry date."`, `"Identify this product"`, `"Identify this object and read its label."`).
   - Shares the exact same `frame_hash` and `frame_dimensions` across OCR and Moondream on mixed queries.
   - Composes source-attributed answers (`Visual observation:` / `OCR observation:`) with explicit uncertainty notes (`"Extracted text alone does not prove complete product identity."`).
   - Honest partial/failure statuses: `ok`, `partial`, `no_text`, `failed`, `unavailable`, `stale_frame`, `blocked_missing_visual_evidence`.

2. **Desktop Camera Panel Integration (`desktop/camera_panel.py`):**
   - **Ask AETHRON** now invokes `route_and_answer_visual_question()` automatically — no manual OCR button press required for conversational text-reading questions.
   - Dedicated **Read Text / OCR** button remains intact for direct OCR checks.
   - Records `VisualEvidenceMetadata` including `frame_hash`, `inference_model`, `raw_vision_output`, and `final_answer`.

---

## 3. Focused & Regression Tests (`27 / 27 passed in 0.026s`)

- `tests/test_visual_question_router.py` (8 tests):
  1. Classification variants (including `"What does this bottle say?"` — caught & fixed an optional-noun regex gap during test run).
  2. `text_reading` routes to OCR without calling Moondream (`vis_called == 0`).
  3. `mixed_visual_text` combines both with attribution and non-identity-proof caveat.
  4. OCR ok + Moondream failed → `partial`.
  5. Moondream ok + OCR failed → `partial`.
  6. Both engines fail → `failed`.
  7. Empty OCR → honest `no_text`.
  8. Camera unavailable, missing frame, and stale frame rejection.
- `tests/test_camera_grounding.py` (10 tests): **all passed**.
- `tests/test_vision_response_regression.py` (9 tests): **all passed**.

---

## 4. Live Webcam + OCR + Moondream Validation

Captured a genuine ephemeral webcam frame (`CAPTURE: ok`, `frame_hash: 0f41b6223415599f`, `retain=False`) and ran all 4 routed queries on that exact frame:

| Question | Route (`task_type`) | Status | OCR | Vision | Latency | Answer |
| :--- | :--- | :--- | :--- | :--- | ---: | :--- |
| `"Read the label."` | `text_reading` | `no_text` | `rapidocr_onnxruntime` (`no_text`) | `not_run` | `1.828s` | *"No readable text was extracted from the current frame."* |
| `"What text can you see?"` | `text_reading` | `no_text` | `rapidocr_onnxruntime` (`no_text`) | `not_run` | `0.203s` | *"No readable text was extracted from the current frame."* |
| `"Identify this object and read its label."` | `mixed_visual_text` | `partial` | `rapidocr_onnxruntime` (`no_text`) | `ok` | `11.688s` | *"Visual observation: urn\nOCR observation: No readable text was extracted from this frame."* |
| `"Describe what you see."` | `scene_description` | `ok` | `not_run` | `ok` | `3.265s` | *"The image shows a bedroom with a bed in the center. The bed has a white headboard and a blue and white floral patterned curtain..."* |

- **Honest notes:**
  - All 4 queries used the **exact same frame hash `0f41b6223415599f`**.
  - No numeric coordinate output reached the user.
  - Zero fabricated text when no printed label was present (`no_text`).
  - On the mixed query, Moondream misread a room fixture as `"urn"` — preserved honestly as an unverified (`verified=False`) 1.7 GB model limitation.
  - **Physical printed product (e.g., ClearVita Expert bottle)** was NOT held in front of the webcam during this automated run and remains a manual test item.

---

## 5. Full Deterministic Test Suite

- **`unittest discover -s tests -p "test_*.py"`:** **`Ran 825 tests in 69.837s — OK (skipped=23)`** (+8 new Phase 8.2 tests; 0 failures, 0 errors).

---

## 6. Manual Testing Instructions

1. Launch `.venv\Scripts\python.exe desktop/run_desktop.py`.
2. Open **`◫ Camera`**, click **Start Camera**, hold a printed bottle/box clearly in front of the webcam, and click **Capture Frame**.
3. Without pressing the manual OCR button, type `"Read the label."` and click **Ask AETHRON** — confirm it routes to `rapidocr_onnxruntime`.
4. Ask `"Identify this object and read its label."` — confirm both `Visual observation:` and `OCR observation:` appear with source attribution.
5. Ask `"Describe what you see."` — confirm Moondream describes the scene cleanly.
