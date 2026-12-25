"""Always-on background Akari Voice Companion Service.

Owns the single microphone wake-word standby loop and multi-turn voice session
independently of the Tkinter desktop UI. Exposes a localhost-only JSON-line
TCP IPC server (default ``127.0.0.1:47831``) so the UI can connect, inspect
status, mute/disable the microphone, and reconnect without ever spawning a
duplicate listener.

Privacy guarantees:
- Wake detection runs 100% locally (Vosk). No continuous audio leaves the PC.
- No continuous recordings are saved to disk.
- Global ``mic_enabled`` kill switch immediately releases the microphone.
- All commands execute through ``AethronOrchestrator.process()`` with full
  safety policy and hard WhatsApp exclusion intact.
"""

from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime
import json
import os
import re
import socket
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional

from core.voice.companion_client import (
    CompanionClient,
    DEFAULT_IPC_HOST,
    DEFAULT_IPC_PORT,
)
from core.voice.windows_startup import disable_startup, enable_startup, startup_status

STATE_STANDBY = "standby"
STATE_WAKE_DETECTED = "wake_detected"
STATE_LISTENING = "listening"
STATE_PROCESSING = "processing"
STATE_EXECUTING = "executing"
STATE_SPEAKING = "speaking"
STATE_MUTED = "muted"
STATE_STOPPED = "stopped"
STATE_ERROR = "error"

EXIT_SESSION_PHRASES = (
    "stop listening",
    "go to sleep",
    "goodbye",
    "good night akari",
    "end session",
    "sleep mode",
)

_CTRL_PREFIX_RE = re.compile(
    r"^(?:(?:hey|hi|hello)\s+)?(?:akari|akira|aethron)[,!.\s]+|"
    r"^(?:please|can\s+you|could\s+you|just)\s+",
    re.IGNORECASE,
)


def classify_control_command(text: str) -> Optional[str]:
    """Deterministically classify urgent voice/text control commands BEFORE any LLM call.

    Returns one of: ``'shutdown'``, ``'mute'``, ``'stop_speaking'``, ``'cancel'``, or ``None``.
    """
    raw = (text or "").strip().lower()
    if not raw:
        return None
    cleaned = raw
    for _ in range(3):
        stripped = _CTRL_PREFIX_RE.sub("", cleaned).strip(" ,.!?;:")
        if stripped == cleaned:
            break
        cleaned = stripped
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return None

    # Handle explicit shutdown/exit phrases + confirmed Whisper homophones of "shut down" with wake word.
    if cleaned in (
        "shut down", "shutdown", "shutdown service", "shut down service",
        "shut down now", "shutdown now", "exit akari", "exit akira",
        "exit aethron", "quit akari", "quit aethron", "turn off akari",
        "turn off aethron", "power off",
    ) or (("akari" in raw or "akira" in raw) and any(h in raw for h in ("shaddam", "shot down", "shut town", "shut down", "shutdown"))):
        return "shutdown"

    if cleaned in (
        "turn off hands-free listening", "turn off hands free listening",
        "turn off listening", "stop listening", "mute microphone",
        "disable microphone", "mute mic",
    ):
        return "mute"

    if cleaned in (
        "stop speaking", "stop talking", "be quiet", "quiet",
        "silence", "hush", "shut up", "mute speech",
    ):
        return "stop_speaking"

    if cleaned in (
        "stop", "stop now", "cancel", "cancel that", "interrupt",
        "stop the current task", "stop task", "abort", "never mind",
    ):
        return "cancel"

    return None


class VoiceCompanionService:
    """Single-instance background voice runtime with localhost JSON-line IPC."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_IPC_HOST,
        port: int = DEFAULT_IPC_PORT,
        orchestrator: Optional[Any] = None,
        wake_wait_fn: Optional[Callable[..., Any]] = None,
        wake_stop_fn: Optional[Callable[[], None]] = None,
        stt_listen_fn: Optional[Callable[..., str]] = None,
        stt_stop_fn: Optional[Callable[[], None]] = None,
        tts_speak_fn: Optional[Callable[..., bool]] = None,
        tts_stop_fn: Optional[Callable[[], None]] = None,
        idle_timeout_s: float = 25.0,
        max_empty_turns: int = 2,
        mic_enabled: bool = True,
    ) -> None:
        self.host = host
        self.port = int(port)
        self._orchestrator = orchestrator
        self._wake_wait_fn = wake_wait_fn
        self._wake_stop_fn = wake_stop_fn
        self._stt_listen_fn = stt_listen_fn
        self._stt_stop_fn = stt_stop_fn
        self._tts_speak_fn = tts_speak_fn
        self._tts_stop_fn = tts_stop_fn
        self.idle_timeout_s = float(idle_timeout_s)
        self.max_empty_turns = max(1, int(max_empty_turns))

        self._lock = threading.Lock()
        self._shutdown = threading.Event()
        self._mic_enabled = threading.Event()
        if mic_enabled:
            self._mic_enabled.set()

        self._state: str = STATE_STOPPED
        self._state_updated_at: str = ""
        self._telemetry_seq: int = 0
        self._detail: str = "Service initialized"
        self._last_transcript: str = ""
        self._last_reply: str = ""
        self._last_error: str = ""
        self._last_mic_error: str = ""
        self._last_wake_at: str = ""
        self._last_wake_phrase: str = ""
        self._last_rms: float = 0.0
        self._frames_processed: int = 0
        self._last_latency_ms: Dict[str, float] = {}
        self._mic_device: str = ""
        self._output_device: str = ""
        self._tts_backend: str = ""
        self._stt_ready: bool = False
        self._mic_stream_open: bool = False
        self._wake_listener_running: bool = False
        self._session_active: bool = False
        self._started_at: float = time.time()
        self._speech_gen: int = 0
        self._events: Deque[Dict[str, Any]] = deque(maxlen=40)

        # Probe real initial device/backend info once (never fake healthy status).
        try:
            from core.voice import voice_engine
            self._tts_backend = voice_engine.tts_backend_name()
        except Exception:
            self._tts_backend = "unavailable"
        try:
            import importlib.util
            self._stt_ready = bool(
                importlib.util.find_spec("faster_whisper") is not None
                and importlib.util.find_spec("numpy") is not None
            )
        except Exception:
            self._stt_ready = False
        try:
            import sounddevice as sd
            out_idx = sd.default.device[1]
            if out_idx is not None and out_idx >= 0:
                self._output_device = str(sd.query_devices(out_idx)["name"])
        except Exception:
            self._output_device = ""

        self._server_sock: Optional[socket.socket] = None
        self._ipc_thread: Optional[threading.Thread] = None
        self._voice_thread: Optional[threading.Thread] = None

    # -- internal state --------------------------------------------------

    def _set_state(self, state: str, detail: str = "") -> None:
        with self._lock:
            now_str = datetime.now().strftime("%H:%M:%S")
            self._state = state
            self._state_updated_at = now_str
            self._telemetry_seq += 1
            self._detail = detail or state
            if state == STATE_ERROR and detail:
                self._last_error = detail
            self._events.append({
                "time": now_str,
                "state": state,
                "detail": self._detail,
                "seq": self._telemetry_seq,
            })
        try:
            print(f"[Companion:{state}] {self._detail}", flush=True)
        except Exception:
            pass

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": not self._shutdown.is_set(),
                "pid": os.getpid(),
                "host": self.host,
                "port": self.port,
                "state": self._state,
                "state_updated_at": self._state_updated_at,
                "telemetry_seq": self._telemetry_seq,
                "detail": self._detail,
                "mic_enabled": self._mic_enabled.is_set(),
                "mic_stream_open": self._mic_stream_open,
                "wake_listener_running": self._wake_listener_running,
                "wake_active": self._mic_enabled.is_set() and not self._shutdown.is_set(),
                "session_active": self._session_active,
                "last_wake_at": self._last_wake_at,
                "last_wake_phrase": self._last_wake_phrase,
                "last_rms": round(self._last_rms, 5),
                "frames_processed": self._frames_processed,
                "last_latency_ms": dict(self._last_latency_ms),
                "mic_device": self._mic_device,
                "output_device": self._output_device,
                "stt_ready": self._stt_ready,
                "tts_backend": self._tts_backend,
                "idle_timeout_s": self.idle_timeout_s,
                "last_transcript": self._last_transcript,
                "last_reply": self._last_reply,
                "last_error": self._last_error,
                "last_mic_error": self._last_mic_error,
                "uptime_s": round(max(0.0, time.time() - self._started_at), 1),
                "recent_events": list(self._events)[-10:],
            }

    # -- lazy subsystem resolution ---------------------------------------

    def _get_orchestrator(self):
        if self._orchestrator is None:
            from core.intelligence.orchestrator import AethronOrchestrator
            self._orchestrator = AethronOrchestrator()
        return self._orchestrator

    def _wake_wait(self, *, return_trailing_audio: bool = True, on_status=None):
        if self._wake_wait_fn is not None:
            try:
                return self._wake_wait_fn(return_trailing_audio=return_trailing_audio, on_status=on_status)
            except TypeError:
                return self._wake_wait_fn(return_trailing_audio=return_trailing_audio)
        from core.voice import wake_listener
        return wake_listener.wait_for_wake_word(
            return_trailing_audio=return_trailing_audio,
            on_status=on_status,
        )

    def _wake_stop(self) -> None:
        if self._wake_stop_fn is not None:
            self._wake_stop_fn()
            return
        try:
            from core.voice import wake_listener
            wake_listener.stop()
        except Exception:
            pass

    def _stt_listen(self, *, initial_audio=None) -> str:
        if self._stt_listen_fn is not None:
            try:
                return (self._stt_listen_fn(initial_audio=initial_audio) or "").strip()
            except TypeError:
                return (self._stt_listen_fn() or "").strip()
        from core.voice import speech_to_text
        speech_to_text.reset()
        return (speech_to_text.listen_once(initial_audio=initial_audio) or "").strip()

    def _stt_stop(self) -> None:
        if self._stt_stop_fn is not None:
            self._stt_stop_fn()
            return
        try:
            from core.voice import speech_to_text
            speech_to_text.stop()
        except Exception:
            pass

    def _tts_speak(self, text: str) -> bool:
        if not (text or "").strip():
            return False
        if self._tts_speak_fn is not None:
            return bool(self._tts_speak_fn(text))
        try:
            from core.voice import voice_engine
            return bool(voice_engine.speak(text))
        except Exception as exc:
            self._set_state(STATE_ERROR, f"TTS error: {exc}")
            return False

    def _cancel_speech_and_bump_gen(self) -> int:
        with self._lock:
            self._speech_gen += 1
            gen = self._speech_gen
        self._tts_stop()
        return gen

    def _current_speech_gen(self) -> int:
        with self._lock:
            return self._speech_gen

    def _speak_if_current(self, text: str, gen: int) -> bool:
        """Speak ONLY if no newer cancel/interrupt/shutdown bumped ``_speech_gen``."""
        if self._shutdown.is_set() or not self._mic_enabled.is_set():
            return False
        if self._current_speech_gen() != gen:
            return False
        return self._tts_speak(text)

    def _tts_stop(self) -> None:
        if self._tts_stop_fn is not None:
            self._tts_stop_fn()
            return
        try:
            from core.voice import voice_engine
            voice_engine.stop()
        except Exception:
            pass

    # -- controls --------------------------------------------------------

    def set_mic_enabled(self, enabled: bool) -> None:
        if enabled:
            self._mic_enabled.set()
            self._set_state(STATE_STANDBY, "Microphone enabled — entering standby.")
        else:
            self._mic_enabled.clear()
            with self._lock:
                self._session_active = False
            self._wake_stop()
            self._stt_stop()
            self._tts_stop()
            self._set_state(STATE_MUTED, "Microphone disabled by user (privacy mute).")

    def handle_command(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(payload.get("cmd", "")).strip().lower()
        if cmd == "ping":
            return {"ok": True, "pong": True, "pid": os.getpid()}
        if cmd == "status":
            return {"ok": True, "status": self.status()}
        if cmd == "set_mic_enabled":
            self.set_mic_enabled(bool(payload.get("enabled", True)))
            return {"ok": True, "status": self.status()}
        if cmd == "set_idle_timeout":
            try:
                val = float(payload.get("seconds", self.idle_timeout_s))
                self.idle_timeout_s = max(5.0, min(300.0, val))
                return {"ok": True, "status": self.status()}
            except (TypeError, ValueError):
                return {"ok": False, "error": "Invalid idle timeout value"}
        if cmd in ("mute", "stop_standby"):
            self.set_mic_enabled(False)
            return {"ok": True, "status": self.status()}
        if cmd in ("unmute", "start_standby"):
            self.set_mic_enabled(True)
            return {"ok": True, "status": self.status()}
        if cmd == "send_text":
            text = str(payload.get("text", "")).strip()
            if not text:
                return {"ok": False, "error": "Empty text"}
            reply = str(self._get_orchestrator().process(text) or "")
            with self._lock:
                self._last_transcript = text
                self._last_reply = reply
            return {"ok": True, "reply": reply, "status": self.status()}
        if cmd == "stop_speaking":
            self._cancel_speech_and_bump_gen()
            return {"ok": True, "status": self.status()}
        if cmd == "cancel":
            self._cancel_speech_and_bump_gen()
            with self._lock:
                self._session_active = False
            self._set_state(STATE_STANDBY, "Cancelled active speech/task via IPC.")
            return {"ok": True, "status": self.status()}
        if cmd == "shutdown":
            self._cancel_speech_and_bump_gen()
            self._set_state(STATE_STOPPED, "Shutdown requested via IPC.")
            threading.Thread(target=self.stop, daemon=True).start()
            return {"ok": True, "shutting_down": True}
        return {"ok": False, "error": f"Unknown command: {cmd}"}

    # -- IPC server ------------------------------------------------------

    def _serve_ipc(self) -> None:
        sock = self._server_sock
        if sock is None:
            return
        while not self._shutdown.is_set():
            try:
                conn, _ = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(2.0)
            try:
                buf = b""
                while b"\n" not in buf and len(buf) < 65_536:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                if not buf:
                    return
                req = json.loads(buf.split(b"\n", 1)[0].decode("utf-8", errors="replace"))
                resp = self.handle_command(req if isinstance(req, dict) else {})
            except Exception as exc:
                resp = {"ok": False, "error": str(exc)}
            try:
                conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
            except OSError:
                pass

    # -- persistent single-stream wake + voice session loop --------------

    def _capture_command_from_queue(self, audio_q, pending_audio: bytes = b"") -> str:
        """Capture one spoken command directly from the ALREADY-OPEN persistent mic queue.

        Never closes or reopens the hardware microphone stream.
        """
        import numpy as np
        from core.voice import speech_to_text

        model = speech_to_text._get_model()
        if model is None:
            return ""

        captured: List[Any] = []
        pre_roll: Deque[Any] = deque(maxlen=5)  # 0.5s pre-roll at 100ms chunks
        noise_samples: Deque[float] = deque(maxlen=8)
        speech_started = False
        silence_start: Optional[float] = None
        start_time = time.monotonic()

        if pending_audio:
            init = np.frombuffer(bytes(pending_audio), dtype=np.int16).astype(np.float32) / 32768.0
            if init.size > 0:
                captured.append(init)
                speech_started = True

        while not self._shutdown.is_set() and self._mic_enabled.is_set():
            if (time.monotonic() - start_time) > speech_to_text.LISTEN_TIMEOUT:
                break
            try:
                raw = audio_q.get(timeout=0.25)
            except Exception:
                continue
            chunk = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            if chunk.size == 0:
                continue
            rms = float(np.sqrt(np.mean(chunk * chunk)))
            if not speech_started:
                threshold = speech_to_text._adaptive_threshold(noise_samples)
                if rms >= threshold:
                    speech_started = True
                    captured.extend(pre_roll)
                    captured.append(chunk)
                    silence_start = None
                else:
                    noise_samples.append(rms)
                    pre_roll.append(chunk)
            else:
                captured.append(chunk)
                threshold = speech_to_text._adaptive_threshold(noise_samples)
                if rms < threshold:
                    if silence_start is None:
                        silence_start = time.monotonic()
                    elif (time.monotonic() - silence_start) >= speech_to_text.SILENCE_DURATION:
                        break
                else:
                    silence_start = None

        if not speech_started or not captured:
            return ""
        audio = speech_to_text._prepare_audio_for_whisper(np.concatenate(captured))
        segments, _ = model.transcribe(audio, language="en", vad_filter=True, beam_size=5)
        return speech_to_text._filter_reliable_segments(segments)

    def _persistent_voice_loop(self) -> None:
        """Open ONE persistent microphone stream and keep it OPEN across standby,
        wake, command capture, execution, TTS (frames paused), and follow-ups."""
        import queue as _queue
        from vosk import KaldiRecognizer, Model
        from core.audio.audio_manager import open_input_stream
        from core.voice.wake_listener import (
            MIN_CONFIDENCE,
            MODEL_PATH,
            SAMPLE_RATE,
            WAKE_ALIASES,
            matches_wake_phrase,
            strip_unk_tokens,
        )

        if not MODEL_PATH.exists():
            msg = f"Vosk wake model not found at {MODEL_PATH}"
            with self._lock:
                self._last_mic_error = msg
            self._set_state(STATE_ERROR, msg)
            return

        vosk_model = Model(str(MODEL_PATH))
        grammar = json.dumps(list(WAKE_ALIASES) + ["[unk]"])

        while not self._shutdown.is_set():
            if not self._mic_enabled.is_set():
                with self._lock:
                    self._mic_stream_open = False
                    self._wake_listener_running = False
                if self._state != STATE_MUTED:
                    self._set_state(STATE_MUTED, "Microphone disabled by user.")
                self._shutdown.wait(0.25)
                continue

            audio_q: "_queue.Queue[bytes]" = _queue.Queue(maxsize=40)

            def _cb(indata, frames, time_info, status):
                if self._shutdown.is_set() or not self._mic_enabled.is_set():
                    return
                try:
                    audio_q.put_nowait(bytes(indata))
                except _queue.Full:
                    try:
                        audio_q.get_nowait()
                        audio_q.put_nowait(bytes(indata))
                    except _queue.Empty:
                        pass

            try:
                from core.audio.audio_manager import _get_candidates
                cands = _get_candidates()
                mic_label = f"[{cands[0][1]}] {cands[0][2]} ({cands[0][3]})" if cands else ""
            except Exception:
                mic_label = ""

            try:
                with open_input_stream(
                    samplerate=SAMPLE_RATE,
                    blocksize=1600,
                    dtype="int16",
                    channels=1,
                    callback=_cb,
                ):
                    with self._lock:
                        self._mic_stream_open = True
                        self._wake_listener_running = True
                        self._mic_device = mic_label
                        self._last_mic_error = ""
                    recognizer = KaldiRecognizer(vosk_model, SAMPLE_RATE, grammar)
                    recognizer.SetWords(True)
                    self._set_state(STATE_STANDBY, 'AKARI STANDBY (persistent stream OPEN) | Say "Hey Akari" / "Hey Akira"')

                    while not self._shutdown.is_set() and self._mic_enabled.is_set():
                        try:
                            raw = audio_q.get(timeout=0.25)
                        except _queue.Empty:
                            continue

                        # Track lightweight live RMS level without allocating large buffers.
                        try:
                            import array as _arr
                            samples = _arr.array("h")
                            samples.frombytes(raw)
                            if samples:
                                mean_sq = sum(s * s for s in samples) / len(samples)
                                rms_val = (mean_sq ** 0.5) / 32768.0
                                with self._lock:
                                    self._last_rms = rms_val
                                    self._frames_processed += 1
                        except Exception:
                            pass

                        if not recognizer.AcceptWaveform(raw):
                            continue
                        res = json.loads(recognizer.Result())
                        raw_heard = " ".join(res.get("text", "").lower().split())
                        cleaned = strip_unk_tokens(raw_heard)
                        if not cleaned:
                            continue
                        words = [w for w in res.get("result", []) if w.get("word") != "[unk]"]
                        conf = sum(w.get("conf", 0) for w in words) / len(words) if words else 0
                        print(f"[Wake:heard] raw={raw_heard!r} cleaned={cleaned!r} conf={conf:.2f}")
                        if not matches_wake_phrase(raw_heard):
                            continue
                        if conf < MIN_CONFIDENCE:
                            print(f"[Wake:rejected] low confidence ({conf:.2f} < {MIN_CONFIDENCE:.2f})")
                            continue

                        # Wake detected! Stream STAYS OPEN continuously!
                        with self._lock:
                            self._session_active = True
                            self._last_wake_at = datetime.now().strftime("%H:%M:%S")
                            self._last_wake_phrase = cleaned
                        self._set_state(STATE_WAKE_DETECTED, f'Wake phrase detected ({cleaned!r}, conf={conf:.2f}).')

                        # Speak wake ack (drain mic queue after playback so Akari never hears herself).
                        self._set_state(STATE_SPEAKING, "Acknowledging wake phrase.")
                        self._tts_speak("I'm here. Listening.")
                        while not audio_q.empty():
                            try:
                                audio_q.get_nowait()
                            except _queue.Empty:
                                break

                        empty_turns = 0
                        last_activity = time.monotonic()
                        while (
                            not self._shutdown.is_set()
                            and self._mic_enabled.is_set()
                            and empty_turns < self.max_empty_turns
                            and (time.monotonic() - last_activity) < self.idle_timeout_s
                        ):
                            t_turn_start = time.monotonic()
                            self._set_state(STATE_LISTENING, "Listening for command...")
                            t_stt0 = time.monotonic()
                            transcript = self._capture_command_from_queue(audio_q)
                            stt_ms = round((time.monotonic() - t_stt0) * 1000.0, 1)
                            if self._shutdown.is_set() or not self._mic_enabled.is_set():
                                break
                            if not transcript:
                                empty_turns += 1
                                continue

                            empty_turns = 0
                            last_activity = time.monotonic()
                            with self._lock:
                                self._last_transcript = transcript
                            low_t = transcript.lower().strip(" .!?")
                            ctrl_cmd = classify_control_command(transcript)
                            if ctrl_cmd == "shutdown":
                                self._cancel_speech_and_bump_gen()
                                self._set_state(STATE_STOPPED, "Voice shutdown requested.")
                                threading.Thread(target=self.stop, daemon=True).start()
                                break
                            if ctrl_cmd == "mute":
                                self._cancel_speech_and_bump_gen()
                                self.set_mic_enabled(False)
                                break
                            if ctrl_cmd == "stop_speaking":
                                self._cancel_speech_and_bump_gen()
                                continue
                            if ctrl_cmd == "cancel":
                                self._cancel_speech_and_bump_gen()
                                self._set_state(STATE_STANDBY, "Active command cancelled by user.")
                                break
                            if any(phrase in low_t for phrase in EXIT_SESSION_PHRASES):
                                self._set_state(STATE_SPEAKING, "Closing active voice session.")
                                self._tts_speak("Standing by.")
                                break

                            my_gen = self._current_speech_gen()
                            self._set_state(STATE_PROCESSING, f"Processing: {transcript}")
                            t_proc0 = time.monotonic()
                            try:
                                reply = str(self._get_orchestrator().process(transcript) or "").strip()
                            except Exception as exc:
                                reply = f"I encountered an error: {exc}"
                                self._set_state(STATE_ERROR, reply)
                            proc_ms = round((time.monotonic() - t_proc0) * 1000.0, 1)
                            if self._shutdown.is_set() or self._current_speech_gen() != my_gen:
                                # Superseded by cancel / stop / shutdown while processing!
                                continue
                            if not reply:
                                reply = "I didn't have a response for that."
                            with self._lock:
                                self._last_reply = reply

                            self._set_state(STATE_SPEAKING, "Speaking response.")
                            t_tts0 = time.monotonic()
                            self._speak_if_current(reply, my_gen)
                            tts_ms = round((time.monotonic() - t_tts0) * 1000.0, 1)
                            total_ms = round((time.monotonic() - t_turn_start) * 1000.0, 1)
                            with self._lock:
                                self._last_latency_ms = {
                                    "stt_ms": stt_ms,
                                    "process_ms": proc_ms,
                                    "tts_ms": tts_ms,
                                    "total_ms": total_ms,
                                }
                            try:
                                print(
                                    f"[Latency] stt={stt_ms}ms process={proc_ms}ms tts={tts_ms}ms total={total_ms}ms",
                                    flush=True,
                                )
                            except Exception:
                                pass
                            # Drain speaker echo captured while TTS was playing.
                            while not audio_q.empty():
                                try:
                                    audio_q.get_nowait()
                                except _queue.Empty:
                                    break

                        with self._lock:
                            self._session_active = False
                        recognizer.Reset()
                        self._set_state(STATE_STANDBY, 'AKARI STANDBY (persistent stream OPEN) | Say "Hey Akari"')
            except Exception as exc:
                with self._lock:
                    self._mic_stream_open = False
                    self._wake_listener_running = False
                    self._last_mic_error = str(exc)
                self._set_state(STATE_ERROR, f"Microphone stream error (reconnecting): {exc}")
                self._shutdown.wait(1.5)

        with self._lock:
            self._mic_stream_open = False
            self._wake_listener_running = False

    def _voice_loop(self) -> None:
        # Production mode: use ONE persistent open microphone stream!
        if self._wake_wait_fn is None and self._stt_listen_fn is None:
            self._persistent_voice_loop()
            return

        # Injectable-hook mode (used by deterministic unit tests).
        while not self._shutdown.is_set():
            if not self._mic_enabled.is_set():
                if self._state != STATE_MUTED:
                    self._set_state(STATE_MUTED, "Microphone disabled by user.")
                self._shutdown.wait(0.25)
                continue

            self._set_state(STATE_STANDBY, 'AKARI STANDBY | Say "Hey Akari"')

            def _on_wake_status(stage: str, detail: str) -> None:
                if stage in ("unavailable", "error"):
                    self._set_state(STATE_ERROR, detail)

            try:
                trailing = self._wake_wait(return_trailing_audio=True, on_status=_on_wake_status)
            except Exception as exc:
                self._set_state(STATE_ERROR, f"Microphone/wake error (retrying): {exc}")
                self._shutdown.wait(1.5)
                continue

            if self._shutdown.is_set() or not self._mic_enabled.is_set():
                continue
            if trailing is None:
                self._shutdown.wait(0.2)
                continue

            # Wake detected -> enter attentive multi-turn session.
            with self._lock:
                self._session_active = True
            self._set_state(STATE_WAKE_DETECTED, 'Wake phrase detected ("Hey Akari").')
            self._set_state(STATE_SPEAKING, "Acknowledging wake phrase.")
            self._tts_speak("I'm here. Listening.")

            empty_turns = 0
            pending_audio = trailing
            last_activity = time.monotonic()

            while (
                not self._shutdown.is_set()
                and self._mic_enabled.is_set()
                and empty_turns < self.max_empty_turns
                and (time.monotonic() - last_activity) < self.idle_timeout_s
            ):
                self._set_state(STATE_LISTENING, "Listening for command...")
                try:
                    transcript = self._stt_listen(initial_audio=pending_audio)
                except Exception as exc:
                    self._set_state(STATE_ERROR, f"STT error: {exc}")
                    break
                pending_audio = None

                if self._shutdown.is_set() or not self._mic_enabled.is_set():
                    break
                if not transcript:
                    empty_turns += 1
                    continue

                empty_turns = 0
                last_activity = time.monotonic()
                with self._lock:
                    self._last_transcript = transcript

                low_t = transcript.lower().strip(" .!?")
                if any(phrase in low_t for phrase in EXIT_SESSION_PHRASES):
                    self._set_state(STATE_SPEAKING, "Closing active voice session.")
                    self._tts_speak("Standing by.")
                    break

                self._set_state(STATE_PROCESSING, f"Processing: {transcript}")
                try:
                    reply = str(self._get_orchestrator().process(transcript) or "").strip()
                except Exception as exc:
                    reply = f"I encountered an error: {exc}"
                    self._set_state(STATE_ERROR, reply)

                if not reply:
                    reply = "I didn't have a response for that."
                with self._lock:
                    self._last_reply = reply

                self._set_state(STATE_SPEAKING, "Speaking response.")
                self._tts_speak(reply)
                # Brief guard before reopening microphone after playback completes.
                self._shutdown.wait(0.2)

            with self._lock:
                self._session_active = False

    # -- lifecycle -------------------------------------------------------

    def start(self, *, block: bool = False) -> bool:
        """Bind single-instance localhost IPC socket and start background threads."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        try:
            sock.bind((self.host, self.port))
            sock.listen(16)
            sock.settimeout(0.4)
        except OSError:
            sock.close()
            # Another instance already holds the single-instance IPC port.
            return False

        self._server_sock = sock
        self._shutdown.clear()
        self._started_at = time.time()
        self._ipc_thread = threading.Thread(target=self._serve_ipc, name="akari-ipc", daemon=True)
        self._ipc_thread.start()
        self._voice_thread = threading.Thread(target=self._voice_loop, name="akari-voice", daemon=True)
        self._voice_thread.start()

        if block:
            try:
                while not self._shutdown.is_set():
                    self._shutdown.wait(0.5)
            except KeyboardInterrupt:
                self.stop()
        return True

    def stop(self) -> None:
        self._shutdown.set()
        self._cancel_speech_and_bump_gen()
        self._wake_stop()
        self._stt_stop()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None
        if self._voice_thread is not None and self._voice_thread is not threading.current_thread():
            self._voice_thread.join(timeout=1.5)
        with self._lock:
            self._mic_stream_open = False
            self._wake_listener_running = False
        self._set_state(STATE_STOPPED, "Background voice companion stopped.")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AETHRON Akari Background Voice Companion")
    parser.add_argument("--status", action="store_true", help="Print running service status")
    parser.add_argument("--stop", action="store_true", help="Stop running background service")
    parser.add_argument("--enable-startup", action="store_true", help="Enable Windows login startup")
    parser.add_argument("--disable-startup", action="store_true", help="Disable Windows login startup")
    parser.add_argument("--test-mic", action="store_true", help="Run live 10s microphone level meter & wake-phrase diagnostic")
    parser.add_argument("--port", type=int, default=DEFAULT_IPC_PORT, help="Localhost IPC port")
    args = parser.parse_args(argv)

    if args.test_mic:
        import queue as _q
        import numpy as np
        from vosk import KaldiRecognizer, Model
        from core.audio.audio_manager import open_input_stream
        from core.voice.wake_listener import (
            MIN_CONFIDENCE, MODEL_PATH, SAMPLE_RATE, WAKE_ALIASES, matches_wake_phrase, strip_unk_tokens,
        )
        print("Loading Vosk wake model...")
        m = Model(str(MODEL_PATH))
        rec = KaldiRecognizer(m, SAMPLE_RATE, json.dumps(list(WAKE_ALIASES) + ["[unk]"]))
        rec.SetWords(True)
        aq: "_q.Queue[bytes]" = _q.Queue(maxsize=40)
        def _cb(indata, frames, ti, st):
            try:
                aq.put_nowait(bytes(indata))
            except _q.Full:
                pass
        print('Live mic & wake test (10 seconds) — say "Hey Akari" or "Akari"...')
        t0 = time.monotonic()
        with open_input_stream(samplerate=SAMPLE_RATE, blocksize=1600, dtype="int16", channels=1, callback=_cb):
            while time.monotonic() - t0 < 10.0:
                try:
                    raw = aq.get(timeout=0.25)
                except _q.Empty:
                    continue
                arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0
                bars = "#" * min(30, int(rms * 600))
                if bars:
                    print(f"  LEVEL rms={rms:.5f} |{bars:<30}|")
                if rec.AcceptWaveform(raw):
                    res = json.loads(rec.Result())
                    raw_h = " ".join(res.get("text", "").lower().split())
                    cl = strip_unk_tokens(raw_h)
                    if cl:
                        ws = [w for w in res.get("result", []) if w.get("word") != "[unk]"]
                        cf = sum(w.get("conf", 0) for w in ws) / len(ws) if ws else 0
                        hit = matches_wake_phrase(raw_h) and cf >= MIN_CONFIDENCE
                        print(f"  [FINAL] raw={raw_h!r} cleaned={cl!r} conf={cf:.2f} WAKE={hit}")
        print("Live mic & wake test complete.")
        return 0

    client = CompanionClient(port=args.port)
    if args.enable_startup:
        print(json.dumps(enable_startup(), indent=2))
        return 0
    if args.disable_startup:
        print(json.dumps(disable_startup(), indent=2))
        return 0
    if args.status:
        st = client.get_status()
        print(json.dumps({"service": st, "startup": startup_status()}, indent=2))
        return 0 if st is not None else 1
    if args.stop:
        ok = client.shutdown_service()
        print(json.dumps({"stopped": ok}))
        return 0 if ok else 1

    svc = VoiceCompanionService(port=args.port)
    # Under pythonw.exe on Windows, stdout/stderr may be None; redirect to UTF-8 log safely.
    import sys as _sys
    from pathlib import Path as _Path
    log_path = _Path(__file__).resolve().parents[2] / "data" / "companion_service.log"
    if _sys.stdout is None or _sys.stderr is None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_fh = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
            if _sys.stdout is None:
                _sys.stdout = log_fh
            if _sys.stderr is None:
                _sys.stderr = log_fh
        except OSError:
            pass
    if not svc.start(block=True):
        try:
            print(f"AETHRON Akari Voice Companion is already running on 127.0.0.1:{args.port}.", flush=True)
        except Exception:
            pass
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
