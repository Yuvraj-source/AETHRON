# AETHRON Vision Response Regression Investigation Report

**Date:** 2026-12-21  
**Repository:** `C:\AETHRON` (`https://github.com/Yuvraj-source/AETHRON.git`)  
**Branch / Baseline Commit:** `master` at `04f57d1` (Camera Grounding V01/V02 fix complete)  
**Modified / Added Files:**
- [inference.py](file:///C:/AETHRON/core/vision/inference.py)
- [test_vision_response_regression.py](file:///C:/AETHRON/tests/test_vision_response_regression.py)

---

## 1. Observed Regression

During manual testing after the Camera Grounding fix:
- Camera active, captured still image visible in UI.
- Model: `moondream:latest`
- Prompt: `"read the image"`
- Reported status: `ok` (`2.3s`)
- Output shown: `[0.0, 0.13, 0.39, 0.87]` (instead of describing the ClearVita Expert body wash bottle held in front of the camera).

---

## 2. Root Cause

Two combined defects caused this regression:

1. **Model/prompt mode drift (`moondream:latest`):** Compact vision model `moondream:latest` natively supports bounding-box grounding and **intermittently emits normalized `[x1, y1, x2, y2]` coordinate arrays** when given terse imperatives like `"read the image"` (especially after the strict JSON system prompt in `_default_ollama_vision_call` falls back to the raw prompt).
2. **Missing output validation (`core/vision/inference.py`):** `run_vision_inference()` previously only checked `if not (raw_text or "").strip()`. Any non-empty string — including numeric coordinate arrays like `[0.0, 0.13, 0.39, 0.87]` — was accepted as `status="ok"` and displayed verbatim as the scene description.

---

## 3. Implemented Fixes (`core/vision/inference.py`)

1. **`validate_vision_response(raw_text, *, question="")`:**
   - Rejects empty/whitespace-only responses.
   - Rejects JSON numeric arrays (e.g. `[0.0, 0.13, 0.39, 0.87]`) and numeric-only outputs as **`status="failed"`** unless the user explicitly requested `bounding box` / `bbox` / `coordinates`.
   - Rejects malformed non-alphanumeric junk.
   - Never fabricates a description when validation fails.
2. **`normalize_vqa_prompt(question)`:**
   - Gently wraps terse imperatives (`"read the image"`, `"scan"`, `"check"`, etc.) into an explicit plain-English VQA instruction while preserving the user's original wording.
3. **`VisionInferenceResult.raw_output`:**
   - Always preserves the exact unmodified raw model output for diagnostics (never hides coordinates or silently converts them into prose).
4. All existing visual evidence grounding (`core/vision/grounding.py`), frame hashing, ephemeral `retain=False` cleanup, and `verified=False` invariants are preserved.

---

## 4. Regression Tests (`tests/test_vision_response_regression.py`)

**9 / 9 passed (`0.067s`)**:
1. Numeric coordinates `[0.0, 0.13, 0.39, 0.87]` rejected as `status="failed"` with `raw_output` preserved and `description=""`.
2. Terse `"read the image"` normalized to explicit plain-English VQA prompt.
3. `"What object am I holding?"` preserves valid prose (`verified=False`).
4. `"Describe the visible image."` valid prose (`verified=False`).
5. `"Read the label."` valid prose (`verified=False`).
6. Empty response rejected.
7. Malformed punctuation-only response rejected.
8. Explicit bounding-box / coordinates request still allowed.
9. Camera unavailable, stale frame, and text-only fallback remain blocked by `enforce_visual_evidence_gate()`.

---

## 5. Live Webcam + Moondream Validation

Captured a genuine ephemeral webcam frame (`CAPTURE: ok`, `retain=False`, temp PNG deleted after test) and sent 3 prompts directly to live Ollama `moondream:latest`:

| Prompt Mode | Latency | Raw `moondream:latest` Output |
| :--- | ---: | :--- |
| Raw `"read the image"` | `26.86s` | *"The image shows a man lying on a bed, holding a cell phone in his hand. He appears to be looking at the screen of the phone..."* |
| Normalized plain-English VQA | **`5.56s`** | *"The image shows a person lying on a bed, holding a cell phone in their hand. The bed is covered with a white and blue floral comforter. The room has a green wall and a window with blue curtains."* |
| Object query (`"What object is most prominent..."`) | `0.97s` | *"iphone"* |

- Note on the **bottle and cream container** live checks: those physical objects were not held in front of the webcam during this automated run, so they remain **manual verification items** rather than fabricated claims.

---

## 6. Test Suite Status & Limitations

- **Focused regression tests (`tests/test_vision_response_regression.py`):** **9 / 9 passed (`0.067s`)**.
- **Full deterministic test suite (`unittest discover -s tests -p "test_*.py"`):** **`Ran 817 tests in 106.472s — OK (skipped=23)`** (+9 new regression tests; 0 failures, 0 errors).
- **Limitations:**
  - `moondream:latest` (1.7 GB) can still produce short answers or misread small label text; for label reading (`"Read the label"`), the existing local OCR path (`rapidocr-onnxruntime`) remains more reliable than Moondream alone.
  - Physical bottle (ClearVita Expert) and cream container manual UI checks should be re-run by the user in **`◫ Camera`**.
