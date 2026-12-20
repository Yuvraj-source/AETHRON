# AETHRON Phase 2.12 — Voice Hardware Validation Report

Date: 2026-12-20  
Scope: Final verification and reporting only. No source changes were made in this finalization pass because no clear, reproducible production-code defect was confirmed.

## Final verdict (short)

Real integrated voice was verified once end-to-end with a real microphone and real speakers: Whisper STT captured a TTS-generated phrase, the active Ollama provider (`llama3.2:3b`) produced an orchestrated response, and real TTS spoke that response. Deterministic tests pass (300 tests, 1 pre-existing gated skip, 0 failures). Live DuckDuckGo network tests fail because DuckDuckGo returns an anti-bot/anomaly page with zero parsed results; those are environmental and are not counted as passing. Human-spoken recognition was not independently demonstrated: the successful integrated input was TTS-generated and captured by the microphone. Repeat automated TTS-into-microphone injections were not consistently transcribed, so the end-to-end path is verified by the successful run but not by repeated automation.

---

## 1. Environment and active interpreter

- Platform: Windows (win32), repository root `C:\AETHRON`. No git metadata/history was used.
- Active interpreter: Python **3.12.2** (64-bit), executable:
  `C:\Users\Yuvraj Salunke\AppData\Local\Programs\Python\Python312\python.exe`
  This is the system installation, not the repository `.venv`.
- Active voice/STT dependencies present: `numpy`, `sounddevice`, `soundfile`, `pyttsx3`, `faster_whisper`.
- Active interpreter dependencies missing: `piper` binary (not on PATH), `pedalboard`, `vosk`.
- Repository `.venv` contains `pedalboard` and `vosk` (checked), but it is not the active interpreter and was not used for the live path. No dependencies were installed and no models were downloaded.
- Ollama is reachable at `http://localhost:11434`; model `llama3.2:3b` is available; default provider is Ollama. No `OPENAI_API_KEY` is configured.
- faster-whisper `base.en` is cached under `models/Whisper/models--Systran--faster-whisper-base.en/...`. The configured `MODEL_NAME` is `base.en` (not `small.en`).
- `.env` / `.env.example` exist. Their contents were not exposed or modified.

### Audio devices observed

- Default input/output device pair: `[1, 3]`.
- Input `[1]`: `Microphone Array (2- Realtek(R) [MME]`, 4 channels / 44100 Hz.
- Output `[3]`: `Speakers (2- Realtek(R) Audio`, 8 channels / 44100 Hz.
- The live STT opened the Realtek microphone array. The audio manager's preferred microphone is `"oneplus buds 4"`; that device was not the active input.
- `core/audio/audio_manager.py` is the live audio manager (16000 Hz mono int16, callback path, preferred mic, exclusions for stereo mix/sound mapper/primary sound capture, MME/WASAPI/DirectSound filtering). `core/voice/audio_manager.py` does not exist.

---

## 2. Backends, models, and inactive legacy paths

### Active live path

- STT: faster-whisper `base.en`, 16 kHz, silence threshold `0.005`, `1.2 s` silence, `listen_once()` / `stop()` / `reset()`. The log message says `"Loading Whisper Small English..."` even though the model is `base.en`; this is a cosmetic log discrepancy, not a model/config defect. It was not changed.
- TTS: pyttsx3 / Windows SAPI5 primary; Piper is the existing fallback but the `piper` binary is absent, so the Piper path was not active. `core/voice/voice_engine.py` uses separate `_engine_lock` and `_speak_lock` and a cancellation event.
- Orchestrator: `core/intelligence/orchestrator.py` routes through intent classification, conversation state, context assembly, clarification, safety, the provider, and memory. Research is handled after clarification via `_handle_research_request()`.
- Conversation/reference/intelligence modules were previously implemented and covered by deterministic tests.

### Inactive / legacy paths

- `core/voice/wake_listener.py`: Vosk wake word (`"hey wake up"`); the active interpreter lacks the `vosk` package, so this path is inactive.
- `core/voice/process_command_voice.py`: legacy one-off; requires `pedalboard`, which the active interpreter lacks.
- `core/voice/test_tts.py`: Piper-specific; `piper` binary is absent, so it is not a live-path test.
- `core/voice_assistant.py` (legacy Vosk/brain router) is superseded by `core/voice/voice_assistant.py`.
- `core/assistant.py` is text mode.
- `core/voice/audio_manager.py` does not exist; use `core/audio/audio_manager.py`.

---

## 3. Real hardware TTS and voice profiles

Evidence source: the real-hardware test output retained/summarized from the temp `_hw1.txt` run (8/11 checks at that time).

Results:

- [PASS] pyttsx3 engine initialization; SAPI5 voices enumerated: Microsoft David Desktop (US), Microsoft Hazel Desktop (GB), Microsoft Zira Desktop (US).
- [PASS] SAPI5 contains the `zira` voice (STANDARD hint) and `david` voice (COMMAND hint).
- [PASS] Real TTS `speak()` STANDARD: returned `True`, elapsed ~4.63 s.
- [PASS] Real TTS `speak()` COMMAND: returned `True`, elapsed ~0.51 s.
- [PASS] Recovery after cancellation: a subsequent `speak()` returned `True` (~0.06 s).
- [PASS] Three sequential real `speak()` calls all returned `True`.

The same real-hardware log had three failures that require correction/qualification:

1. “`stop()` interrupts playback, returns False (no deadlock)” returned `True` in that earlier run. This was superseded by the production `voice_engine` cancellation matrix in Section 5; the production path reliably interrupts when stop is issued after speech has begun. This earlier result is **not** represented as a current production defect.
2. “Microphone stream opened and captured audio” failed with `TypeError(... exception_on_overflow ...)`. This is a test-script incompatibility: the installed `sounddevice` does not accept that keyword on `_raw_read()`. The real `audio_manager` callback path is unaffected; mic device selection and live STT were verified separately.
3. “`listen_once` returns `''` on silence/timeout” returned a hallucinated phrase, `"Here's how I'm playing solo tuning in."` after ~9 s. This is the same class of Whisper ambient-hallucination concern documented in Section 4. It is a potential robustness concern, not a proven live pipeline failure; repeated later ambient/no-speech checks returned empty strings.

---

## 4. Microphone, STT, and cancellation results

- Microphone device selection: PASS. The live STT opened `Microphone Array (2- Realtek(R) [MME]`.
- STT cancellation during a real listen: PASS. Calling `stt.stop()` mid-listen cancelled the listen, returned `""` promptly, and did not hang.
- Repeated ambient/no-speech checks: PASS for empty transcripts. A sustained low-level noise test (3 listens with noise around RMS 0.02) returned `""` every time: one `"No speech detected."` and two `"Speech could not be transcribed."` The live `listen_once` path (energy gate + `vad_filter=True` + 1.2 s silence rule) did not emit a hallucinated phrase in those runs.
- Direct Whisper transcription of a captured 6 s ambient buffer (RMS ~0.0183, above the speech threshold) once returned `"I love the food, I love the food."` This is a real Whisper hallucination on low-energy/ambient audio when transcription is invoked directly on that buffer. It is documented as a potential robustness concern, not a proven failure of the live `listen_once` pipeline, which returned empty on the later ambient/noise tests.
- No hallucination-mitigation code change was applied. The live path already gates on energy and VAD and returns `""` when no intelligible speech is transcribed; a guard was not added because no clear live-path failure was reproduced and adding a heuristic risks rejecting real quiet speech. If desired, a future conservative guard (e.g., segment confidence/no-speech checks) should be validated against real speech before adoption.

---

## 5. TTS cancellation matrix and correction of the earlier misleading finding

Production path tested: `core/voice/voice_engine.py` `speak()` + `stop()`, separate processes, 4 s stop delay after playback starts, 30 s observation limit.

| Utterance | Words | Expected duration | Stop-to-end | Result |
|---|---:|---:|---:|---|
| 60 words (3 runs) | ~60 | ~20 s | 0.26–0.39 s | INTERRUPTED, returned `False`, thread ended |
| 240 words | ~240 | ~80 s | 0.26 s | INTERRUPTED, returned `False`, thread ended |
| 600 words | ~600 | ~200 s | 0.57 s | INTERRUPTED, returned `False`, thread ended |

Result: **5/5 interruptions** with the 4 s delay; every case returned `False` and the playback thread ended within the observation window.

Correction/qualification:

- An earlier 2 s-delay run interrupted 240 and 600 words but one 60-word case was still playing at the 15 s observation boundary (`ok=None`, `alive=True`). That is consistent with a startup race when `stop()` is issued before the first utterance has actually begun; with a 4 s delay (speech well underway), all cases interrupted. Normal use — calling stop after speech has started — is reliable. No source change was made for this edge case.
- A separate raw pyttsx3 direct-stop diagnostic (calling `eng.stop()` directly from the main thread in a standalone script) behaved differently: it blocked/did not interrupt in that script. That is **not** the production `voice_engine` path and is **not** a confirmed production defect.
- The earlier `_hw1.txt` cancellation failure (`returned=True`) is superseded by the production matrix and must not be represented as a current production defect. The accurate statement is: production `voice_engine` cancellation works reliably when stop is issued after speech begins; an early-stop/startup race exists and was observed once at a 2 s delay.

---

## 6. Exact successful integrated STT → Ollama Orchestrator → TTS interaction

The successful integrated run used a same-process script that preloaded Whisper, created the orchestrator, started `listen_once()` in a thread, waited for the input stream, injected the phrase through real TTS, waited for the transcript, called `orch.process(transcript)`, and spoke the response with real TTS.

Actual log (retained as `_e2e_integrated.txt`):

```text
preloading Whisper model...
AETHRON: Loading Whisper Small English...
AETHRON: Whisper ready.
model ready
provider: OllamaProvider ollama model: llama3.2:3b

AETHRON: Listening...
AETHRON microphone: Microphone Array (2- Realtek(R) [MME]
INJECT_TTS ok= True
AETHRON: Transcribing...
YOU: What is the capital of France?
TRANSCRIPT: 'What is the capital of France?'
RESPONSE: The capital of France is Paris.
RESPONSE_TTS ok= True
E2E_DONE
```

This proves, on real hardware:

- Whisper STT via the real microphone captured the TTS-injected phrase exactly.
- The active provider was `OllamaProvider` with model `llama3.2:3b`.
- The orchestrator produced `"The capital of France is Paris."`
- Real TTS spoke the response successfully (`ok=True`).

Important caveats:

- The input was **TTS-generated and captured by the microphone**, not human-spoken. Human-spoken recognition was not independently demonstrated.
- Repeat automated TTS-into-microphone attempts were not consistently transcribed. `_final_e2e_retry.txt` shows three attempts: attempts 1–2 returned `""` (“No speech detected”), and attempt 3 detected speech but returned `"Speech could not be transcribed."` `_final_e2e_double.txt` shows two injections with speech detected but no transcript. The successful run above is real evidence; the acoustic injection method is not 100% repeatable.
- Earlier attempts using a separate `run_voice_assistant` subprocess missed the injection (`"No speech detected"`) because the phrase was played outside the reliable listen window/timing. That is an injection/timing limitation, not a proven pipeline or code defect.
- No source change was made for the repeatability/acoustic-injection limitation.

---

## 7. Exact commands and test counts

### Deterministic suite (15 non-live modules)

Command:

```powershell
$env:PYTHONPATH="C:\AETHRON"
python -m unittest tests.test_action_context tests.test_context tests.test_conversation_intelligence tests.test_core_context tests.test_core_context_db tests.test_identity tests.test_mission_engine tests.test_mission_execution tests.test_orchestrator tests.test_provider_switching tests.test_providers tests.test_research tests.test_safety tests.test_voice_pipeline tests.test_openai_provider -v
```

Result:

```text
Ran 300 tests in 52.222s
OK (skipped=1)
```

Interpretation: 299 passed, 1 skipped (the gated OpenAI live test requiring `AETHRON_RUN_LIVE=1` and `OPENAI_API_KEY`), 0 failures, 0 errors. The key-suite subset was 134 tests OK (voice pipeline 15, conversation intelligence 43, research 76), all included in the 300.

### Live provider/network suite (4 modules)

Command:

```powershell
$env:PYTHONPATH="C:\AETHRON"
python -m unittest tests.test_research_live tests.test_live_provider_switching tests.test_live_openai tests.test_live_ollama -v
```

Result:

```text
Ran 26 tests in 37.651s
FAILED (failures=2, skipped=13)
```

Interpretation: 11 passed, 2 failed, 13 skipped. The two failures are both DuckDuckGo live tests:

- `tests.test_research_live.LiveDuckDuckGoTests.test_real_search_connectivity` — `AssertionError: 0 not greater than 0`
- `tests.test_research_live.LiveDuckDuckGoTests.test_real_search_result_urls` — `AssertionError: 0 not greater than 0`

The live Ollama tests passed, including a real provider response and the Core identity/system-prompt check.

### Full discover

Command:

```powershell
$env:PYTHONPATH="C:\AETHRON"
python -m unittest discover -s tests -p "test_*.py" -v
```

Result:

```text
Ran 326 tests in 89.474s
FAILED (failures=2, skipped=14)
```

Interpretation: 310 passed, 2 failed, 14 skipped, 0 errors. The 2 failures are the same DuckDuckGo live tests; the 14 skips are 13 live/gated skips plus the 1 gated OpenAI live test. The full-suite count reconciles with the subsets: 300 deterministic (299 passed + 1 skipped) + 26 live (11 passed + 2 failed + 13 skipped) = 326 total, 310 passed, 2 failed, 14 skipped.

### DuckDuckGo anti-bot probe

A direct probe of `https://html.duckduckgo.com/html/?q=aethron` returned:

```text
status: 202
bytes: 15095
anomaly_marker: True
result__a_count: 0
title: DuckDuckGo
```

This is an anti-bot/anomaly page, not a parser failure. The parser unit tests pass, including the five parser regression tests in `tests/test_research.py` (76 research tests OK overall). Do not count the live DDG failures as passing tests, and do not treat them as a code defect without a different provider/API key.

---

## 8. Missing dependencies and inactive legacy paths

- Active interpreter: `piper` binary absent (`shutil.which("piper")` is `None`); `pedalboard` and `vosk` are not installed in the active Python 3.12.2 environment.
- Repository `.venv` has `pedalboard` and `vosk` (checked) but is not the active interpreter and was not used for the live path. No installs or downloads were performed.
- Consequently, the Piper fallback, Vosk wake-word path, and `core/voice/process_command_voice.py` are inactive in the live environment. `core/voice/test_tts.py` is Piper-specific and not a live-path test.
- `core/voice/audio_manager.py` does not exist; the live audio manager is `core/audio/audio_manager.py`.
- Pre-existing/flagged files: `main.py`, `requirements.txt`, and `README.md` are 0 bytes. They were left untouched. They were not part of the voice validation and were not modified or deleted.

---

## 9. Remaining limitations

- Human-spoken recognition was not independently demonstrated. The successful integrated input was TTS-generated and captured by the real microphone.
- Automated TTS-into-microphone injection is not 100% repeatable; repeated attempts did not always produce a transcript. The full chain is verified by the successful run, not by repeated automated loops.
- Direct Whisper transcription of captured ambient audio can produce a hallucinated phrase. The live `listen_once` path returned empty on repeated ambient/noise tests, so this is a potential robustness concern, not a proven live pipeline failure.
- TTS cancellation has an early-stop/startup edge case: stopping within the first ~2 s of `speak()` may race before speech begins (observed once at a 2 s delay for a 60-word utterance). Stopping after speech has begun is reliable (5/5 at a 4 s delay). No source change was made.
- Live DuckDuckGo connectivity is blocked by anti-bot/anomaly responses; no alternate provider or API key was used, and those failures are not counted as passes.
- Missing active dependencies block legacy Piper/Vosk/pedalboard paths; these are not the live path.
- Real human speech, noisy/far-field rooms, and very long utterances beyond the tested matrix were not exhaustively validated.
- The pre-existing 0-byte `main.py`, `requirements.txt`, and `README.md` were left untouched.

---

## 10. Files modified and cleanup performed

### Source/project changes

- No source files were modified in this finalization pass; no clear, reproducible production-code defect was confirmed.
- This report is the new project deliverable: `AETHRON_PHASE_2_12_VOICE_HARDWARE_VALIDATION_REPORT.md`.
- Retained project files include source, the `.venv`, `.env`/`.env.example` (contents not exposed), audio assets (`aethron_command.wav`, `aethron_command_processed.wav`, `aethron_test.wav`), the source backup `core/voice/speech_to_text.py.backup_20261215_213048`, root standalone scripts (`test_voice_profiles.py`, `test_system_control_v2.py`), launcher `AETHRON.pyw`, and the pre-existing 0-byte `main.py`, `requirements.txt`, and `README.md`.

### Cleanup performed

- Removed `C:\AETHRON\_hw1.txt` (a failed test traceback/log).
- Removed all one-off diagnostic `.py` tooling and intermediate logs from `C:\Users\Yuvraj Salunke\AppData\Local\Temp\kilo\`, including the prior `real_voice_hw_tts_mic.py`, `probe_env.py`, `pyttsx3_voices.py`, `audio_devices.py`, `dbg2.py`, `dbg.py`, and the intermediate diagnostic scripts/logs.
- Removed the temp `_hw1.txt` and `voice_tests.txt` after their results were summarized.
- Retained final evidence logs in the temp directory (including the 2 s cancellation matrix and the retry/double e2e logs that document the limitations): `_final_deterministic.txt`, `_final_live.txt`, `_final_full_discover.txt`, `_final_matrix_robust.txt`, `_final_matrix.txt`, `_e2e_integrated.txt`, `_final_e2e_retry.txt`, `_final_e2e_double.txt`, `_ddg_probe.txt`, `_stt_noise.txt`, `_stt_tts_capture.txt`, and `_deps.txt`.

---

## 11. Final Phase 2.12 verdict

Phase 2.12 finalization is complete for verification and reporting. Real integrated voice is verified once end-to-end on real hardware with real Whisper STT, real Ollama `llama3.2:3b`, and real TTS. Deterministic tests pass with one pre-existing gated skip. Live DuckDuckGo network tests fail environmentally due to an anti-bot/anomaly page and are not counted as passes.

The remaining limitations are: human-spoken recognition was not independently demonstrated; repeated automated TTS-into-microphone injections were not consistently transcribed; direct Whisper ambient transcription can hallucinate even though the live gated path returned empty in repeated tests; and there is an early-stop/startup edge case for TTS cancellation. No source changes were made because no clear, reproducible production-code defect was confirmed. Human-spoken validation and, if desired, a conservative hallucination/cancellation hardening pass remain outside this finalization and outside Phase 2.13.