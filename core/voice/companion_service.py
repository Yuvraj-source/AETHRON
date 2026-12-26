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
import queue
import re
import socket
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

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

# Strict wake-prefixed, in-vocabulary Vosk control phrases for active TTS/busy
# interruption ONLY. Bare "mute mic", "turn off", "power off", and "shut down"
# are intentionally excluded from continuous Vosk recognition to prevent false
# mute/shutdown triggers from ordinary speech or TTS echo; those commands route
# through full Whisper STT during listening mode.
CONTROL_GRAMMAR_PHRASES = (
    "akira shut down",
    "akira stop talking",
    "akira cancel",
    "akira stop",
    "hey akira stop",
    "hey akira cancel",
    "hey akira shut down",
    "hey akira stop talking",
)
CTRL_MIN_CONFIDENCE = 0.85
CTRL_MIN_WORD_CONFIDENCE = 0.75
ECHO_GUARD_SECONDS = 0.35
WORKER_TIMEOUT_SECONDS = 90.0

# Single source of truth for Akira voice session timeouts:
COMMAND_WAIT_TIMEOUT_S = 30.0       # Wait up to 30s for the first command after "Hey Akira"
SESSION_IDLE_TIMEOUT_S = 1800.0     # Keep follow-up session alive up to 30 minutes of inactivity/lifetime


def is_confident_control_result(result: dict) -> Optional[str]:
    """Strictly validate a Vosk control grammar result before executing any interrupt.

    Rejects:
    - Any utterance containing ``[unk]`` (mixed with unrelated speech or TTS echo).
    - Any phrase not exactly matching ``CONTROL_GRAMMAR_PHRASES``.
    - Partial matches, wrong word order, or extra words.
    - Low per-word confidence (< ``CTRL_MIN_WORD_CONFIDENCE``) or average (< ``CTRL_MIN_CONFIDENCE``).
    """
    raw_text = " ".join(str((result or {}).get("text", "")).lower().split())
    if not raw_text or "[unk]" in raw_text:
        return None
    if raw_text not in CONTROL_GRAMMAR_PHRASES:
        return None
    words = (result or {}).get("result", [])
    expected_words = raw_text.split()
    if len(words) != len(expected_words):
        return None
    if [str(w.get("word", "")).lower() for w in words] != expected_words:
        return None
    confs = [float(w.get("conf", 0.0)) for w in words]
    if any(c < CTRL_MIN_WORD_CONFIDENCE for c in confs):
        return None
    if (sum(confs) / len(confs)) < CTRL_MIN_CONFIDENCE:
        return None
    return classify_control_command(raw_text)


def _is_likely_echo(heard_text: str, speaking_text: str) -> bool:
    """Reject bare single-word control matches that appear in Akari's own active speech."""
    heard = " ".join((heard_text or "").lower().split())
    if not heard or " " in heard:
        return False
    if not speaking_text:
        return False
    speaking_low = f" {' '.join(speaking_text.lower().split())} "
    return f" {heard} " in speaking_low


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

    # Exact explicit shutdown/exit phrases only (no bare "turn off" / "power off" / fuzzy homophones).
    if cleaned in (
        "shut down", "shutdown", "shutdown service", "shut down service",
        "shut down now", "shutdown now", "exit akari", "exit akira",
        "exit aethron", "quit akari", "quit akira", "quit aethron",
        "turn off akari", "turn off akira", "turn off aethron",
    ):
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
        idle_timeout_s: float = SESSION_IDLE_TIMEOUT_S,
        command_wait_timeout_s: float = COMMAND_WAIT_TIMEOUT_S,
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
        self.command_wait_timeout_s = float(command_wait_timeout_s)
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
        self._task_gen: int = 0
        self._speaking_text: str = ""
        self._echo_guard_until: float = 0.0
        self._mode: str = "standby"
        self._last_command_handled: bool = False
        self._tts_active = threading.Event()
        self._worker_active = threading.Event()
        self._tts_queue: "queue.Queue[Tuple[int, str, Optional[Dict[str, float]]]]" = queue.Queue(maxsize=4)
        self._cmd_queue: "queue.Queue[Tuple[int, Any, float]]" = queue.Queue(maxsize=2)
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
        self._tts_thread: Optional[threading.Thread] = None
        self._worker_thread: Optional[threading.Thread] = None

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
                "mode": self._mode,
                "tts_active": self._tts_active.is_set(),
                "worker_active": self._worker_active.is_set(),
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
                "command_wait_timeout_s": self.command_wait_timeout_s,
                "session_timeout_s": self.idle_timeout_s,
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
            self._speaking_text = ""
        self._tts_active.clear()
        while True:
            try:
                self._tts_queue.get_nowait()
            except queue.Empty:
                break
        self._tts_stop()
        return gen

    def _cancel_all_and_bump_gens(self) -> Tuple[int, int]:
        """Cancel active TTS, clear pending speech, cancel active orchestrator task, and bump both gens."""
        with self._lock:
            self._speech_gen += 1
            self._task_gen += 1
            s_gen = self._speech_gen
            t_gen = self._task_gen
            self._speaking_text = ""
        self._tts_active.clear()
        while True:
            try:
                self._tts_queue.get_nowait()
            except queue.Empty:
                break
        while True:
            try:
                self._cmd_queue.get_nowait()
            except queue.Empty:
                break
        if self._orchestrator is not None:
            ev = getattr(self._orchestrator, "_cancel_event", None)
            if ev is not None:
                try:
                    ev.set()
                except Exception:
                    pass
        self._tts_stop()
        self._stt_stop()
        return s_gen, t_gen

    def _current_speech_gen(self) -> int:
        with self._lock:
            return self._speech_gen

    def _current_task_gen(self) -> int:
        with self._lock:
            return self._task_gen

    def evaluate_session_timeout(
        self,
        now: float,
        *,
        session_started_at: float,
        last_activity_at: float,
        has_handled_command: bool,
    ) -> Optional[str]:
        """Single-source-of-truth timeout evaluator for active voice sessions.

        - Before the first valid command is handled: expire after ``command_wait_timeout_s`` (default 30s).
        - After a valid command is handled: keep follow-up session alive up to ``idle_timeout_s`` (default 30m)
          of inactivity or total session lifetime.
        """
        if not has_handled_command:
            if (now - last_activity_at) >= self.command_wait_timeout_s:
                return "command_wait_timeout"
            return None
        if (now - last_activity_at) >= self.idle_timeout_s or (now - session_started_at) >= self.idle_timeout_s:
            return "session_timeout"
        return None

    def _enqueue_speech(self, text: str, *, gen: Optional[int] = None, latency_info: Optional[Dict[str, float]] = None) -> bool:
        """Queue TTS playback on the dedicated ``akari-tts`` thread without blocking mic monitoring."""
        clean = (text or "").strip()
        if not clean or self._shutdown.is_set() or not self._mic_enabled.is_set():
            return False
        use_gen = self._current_speech_gen() if gen is None else gen
        if use_gen != self._current_speech_gen():
            return False
        try:
            self._tts_queue.put_nowait((use_gen, clean, latency_info))
            return True
        except queue.Full:
            return False

    def _speak_if_current(self, text: str, gen: int) -> bool:
        """Speak ONLY if no newer cancel/interrupt/shutdown bumped ``_speech_gen``."""
        if self._shutdown.is_set() or not self._mic_enabled.is_set():
            return False
        if self._current_speech_gen() != gen:
            return False
        return self._tts_speak(text)

    def _tts_worker_loop(self) -> None:
        """Dedicated TTS playback thread so ``akari-voice`` never stops monitoring audio."""
        while not self._shutdown.is_set():
            try:
                gen, text, latency_info = self._tts_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if self._shutdown.is_set() or not self._mic_enabled.is_set():
                continue
            if gen != self._current_speech_gen():
                continue
            self._tts_active.set()
            with self._lock:
                self._speaking_text = text
            self._set_state(STATE_SPEAKING, "Speaking response.")
            t0 = time.monotonic()
            try:
                if gen == self._current_speech_gen() and not self._shutdown.is_set():
                    self._tts_speak(text)
            finally:
                tts_ms = round((time.monotonic() - t0) * 1000.0, 1)
                with self._lock:
                    self._speaking_text = ""
                    self._echo_guard_until = time.monotonic() + ECHO_GUARD_SECONDS
                    if latency_info is not None:
                        info = dict(latency_info)
                        info["tts_ms"] = tts_ms
                        info["total_ms"] = round(
                            info.get("stt_ms", 0.0) + info.get("process_ms", 0.0) + tts_ms,
                            1,
                        )
                        self._last_latency_ms = info
                        try:
                            print(
                                f"[Latency] stt={info.get('stt_ms', 0)}ms process={info.get('process_ms', 0)}ms "
                                f"tts={tts_ms}ms total={info['total_ms']}ms",
                                flush=True,
                            )
                        except Exception:
                            pass
                self._tts_active.clear()

    def _cmd_worker_loop(self) -> None:
        """Dedicated STT + Orchestrator worker thread so mic capture/control never blocks."""
        from core.voice import speech_to_text

        while not self._shutdown.is_set():
            try:
                task_gen, audio_np, t_turn_start = self._cmd_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if self._shutdown.is_set() or not self._mic_enabled.is_set():
                continue
            if task_gen != self._current_task_gen():
                continue

            self._worker_active.set()
            try:
                t_stt0 = time.monotonic()
                model = speech_to_text._get_model()
                if model is None or self._shutdown.is_set() or task_gen != self._current_task_gen():
                    continue
                audio = speech_to_text._prepare_audio_for_whisper(audio_np)
                segments, _ = model.transcribe(audio, language="en", vad_filter=True, beam_size=5)
                transcript = speech_to_text._filter_reliable_segments(segments)
                stt_ms = round((time.monotonic() - t_stt0) * 1000.0, 1)

                if self._shutdown.is_set() or not self._mic_enabled.is_set() or task_gen != self._current_task_gen():
                    continue
                if not transcript:
                    continue

                with self._lock:
                    self._last_transcript = transcript
                    self._last_command_handled = True

                ctrl_cmd = classify_control_command(transcript)
                if ctrl_cmd is not None:
                    self._execute_control_command(ctrl_cmd, source="stt")
                    continue

                low_t = transcript.lower().strip(" .!?")
                if any(phrase in low_t for phrase in EXIT_SESSION_PHRASES):
                    with self._lock:
                        self._session_active = False
                    self._enqueue_speech("Standing by.", gen=self._current_speech_gen())
                    continue

                my_speech_gen = self._current_speech_gen()
                # Clear stale cancel flag on orchestrator before starting a fresh turn.
                orch = self._get_orchestrator()
                ev = getattr(orch, "_cancel_event", None)
                if ev is not None:
                    try:
                        ev.clear()
                    except Exception:
                        pass

                self._set_state(STATE_PROCESSING, f"Processing: {transcript}")
                t_proc0 = time.monotonic()
                try:
                    reply = str(orch.process(transcript) or "").strip()
                except Exception as exc:
                    reply = f"I encountered an error: {exc}"
                    self._set_state(STATE_ERROR, reply)
                proc_ms = round((time.monotonic() - t_proc0) * 1000.0, 1)

                # Guard against stale responses returning after a newer cancel/stop/shutdown!
                if (
                    self._shutdown.is_set()
                    or not self._mic_enabled.is_set()
                    or task_gen != self._current_task_gen()
                    or my_speech_gen != self._current_speech_gen()
                ):
                    continue
                if not reply:
                    reply = "I didn't have a response for that."
                with self._lock:
                    self._last_reply = reply

                self._enqueue_speech(
                    reply,
                    gen=my_speech_gen,
                    latency_info={"stt_ms": stt_ms, "process_ms": proc_ms},
                )
            except Exception as exc:
                self._set_state(STATE_ERROR, f"Worker error: {exc}")
            finally:
                self._worker_active.clear()

    def _execute_control_command(self, ctrl_cmd: str, *, source: str = "voice") -> None:
        """Execute a deterministic urgent control command immediately with zero LLM delay."""
        print(f"[Control:{source}] {ctrl_cmd}", flush=True)
        if ctrl_cmd == "shutdown":
            self._cancel_all_and_bump_gens()
            with self._lock:
                self._session_active = False
            self._set_state(STATE_STOPPED, f"Shutdown requested via {source}.")
            threading.Thread(target=self.stop, daemon=True).start()
            return
        if ctrl_cmd == "mute":
            self._cancel_all_and_bump_gens()
            self.set_mic_enabled(False)
            return
        if ctrl_cmd == "stop_speaking":
            self._cancel_speech_and_bump_gen()
            self._set_state(
                STATE_LISTENING if self._session_active else STATE_STANDBY,
                f"Speech stopped via {source}.",
            )
            return
        if ctrl_cmd == "cancel":
            self._cancel_all_and_bump_gens()
            with self._lock:
                self._session_active = False
            self._set_state(STATE_STANDBY, f"Active response/task cancelled via {source}.")
            return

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
            self._cancel_all_and_bump_gens()
            with self._lock:
                self._session_active = False
            self._set_state(STATE_STANDBY, "Cancelled active speech/task via IPC.")
            return {"ok": True, "status": self.status()}
        if cmd == "shutdown":
            self._cancel_all_and_bump_gens()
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
        """Open ONE persistent microphone stream and continuously monitor wake/control
        phrases without ever blocking on TTS playback, Whisper STT, or LLM processing."""
        import queue as _queue
        import numpy as np
        from vosk import KaldiRecognizer, Model
        from core.audio.audio_manager import open_input_stream
        from core.voice import speech_to_text
        from core.voice.wake_listener import (
            MIN_CONFIDENCE,
            MODEL_PATH,
            SAMPLE_RATE,
            VOSK_WAKE_GRAMMAR,
            is_confident_wake_result,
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
        # Strict verified in-vocabulary wake grammar ONLY (never bare single words
        # or OOV words that collapse to "hey").
        wake_grammar = json.dumps(list(VOSK_WAKE_GRAMMAR) + ["[unk]"])
        ctrl_grammar = json.dumps(list(CONTROL_GRAMMAR_PHRASES) + ["[unk]"])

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

                    wake_rec = KaldiRecognizer(vosk_model, SAMPLE_RATE, wake_grammar)
                    wake_rec.SetWords(True)
                    ctrl_rec = KaldiRecognizer(vosk_model, SAMPLE_RATE, ctrl_grammar)
                    ctrl_rec.SetWords(True)

                    # Unified non-blocking session state machine:
                    # "standby" | "ack" | "listening" | "busy"
                    # - 30s wait for first command after wake (command_wait_timeout_s)
                    # - 30m follow-up inactivity/session lifetime after a valid command (idle_timeout_s)
                    mode = "standby"
                    busy_since = time.monotonic()
                    session_started_at = time.monotonic()
                    last_activity_at = time.monotonic()
                    has_handled_command = False
                    was_active = False

                    def _set_mode(new_mode: str) -> None:
                        nonlocal mode
                        mode = new_mode
                        with self._lock:
                            self._mode = new_mode

                    # Chunk-by-chunk VAD endpointing buffers for "listening" mode
                    captured: List[Any] = []
                    pre_roll: Deque[Any] = deque(maxlen=5)
                    noise_samples: Deque[float] = deque(maxlen=8)
                    speech_started = False
                    silence_start: Optional[float] = None
                    listen_start = time.monotonic()

                    def _reset_vad() -> None:
                        nonlocal speech_started, silence_start, listen_start
                        captured.clear()
                        pre_roll.clear()
                        noise_samples.clear()
                        speech_started = False
                        silence_start = None
                        listen_start = time.monotonic()

                    def _enter_standby(detail: str = 'AKIRA STANDBY (dormant) | Say "Hey Akira"') -> None:
                        nonlocal was_active, has_handled_command
                        was_active = False
                        has_handled_command = False
                        _reset_vad()
                        wake_rec.Reset()
                        ctrl_rec.Reset()
                        with self._lock:
                            self._session_active = False
                            self._last_command_handled = False
                        _set_mode("standby")
                        self._set_state(STATE_STANDBY, detail)

                    def _check_control(raw_bytes: bytes) -> Optional[str]:
                        if not ctrl_rec.AcceptWaveform(raw_bytes):
                            return None
                        res = json.loads(ctrl_rec.Result())
                        ctrl_kind = is_confident_control_result(res)
                        raw_heard = " ".join(str(res.get("text", "")).lower().split())
                        if not ctrl_kind:
                            if raw_heard and raw_heard != "[unk]":
                                print(f"[Control:rejected] {raw_heard!r}", flush=True)
                            return None
                        if self._tts_active.is_set() and _is_likely_echo(raw_heard, self._speaking_text):
                            print(f"[Control:echo_ignored] {raw_heard!r} appears in active TTS text", flush=True)
                            return None
                        words = res.get("result", [])
                        conf = sum(float(w.get("conf", 0.0)) for w in words) / len(words) if words else 0.0
                        print(f"[Control:heard] {raw_heard!r} -> {ctrl_kind} (conf={conf:.2f})", flush=True)
                        return ctrl_kind

                    _enter_standby()

                    while not self._shutdown.is_set() and self._mic_enabled.is_set():
                        now = time.monotonic()
                        in_echo_guard = self._tts_active.is_set() or (now < self._echo_guard_until)

                        # Transition ack -> listening once wake ack finishes AND echo tail drains.
                        if mode == "ack":
                            ack_busy = self._tts_active.is_set() or not self._tts_queue.empty()
                            if ack_busy:
                                was_active = True
                            elif not in_echo_guard:
                                was_active = False
                                session_started_at = now
                                last_activity_at = now
                                has_handled_command = False
                                ctrl_rec.Reset()
                                _reset_vad()
                                _set_mode("listening")
                                self._set_state(
                                    STATE_LISTENING,
                                    f"Listening for command (up to {int(self.command_wait_timeout_s)}s)...",
                                )

                        # Transition busy -> follow-up listening (if valid command handled & within 30m)
                        # or back to dormant standby once worker & TTS finish AND echo tail drains.
                        elif mode == "busy":
                            is_busy = (
                                self._worker_active.is_set()
                                or self._tts_active.is_set()
                                or not self._tts_queue.empty()
                                or not self._cmd_queue.empty()
                            )
                            if is_busy:
                                was_active = True
                                if (
                                    not self._tts_active.is_set()
                                    and (now - busy_since) > WORKER_TIMEOUT_SECONDS
                                ):
                                    print(f"[Companion:watchdog] Worker exceeded {WORKER_TIMEOUT_SECONDS}s — resetting to standby.", flush=True)
                                    self._cancel_all_and_bump_gens()
                                    _enter_standby("Worker timed out — returned to standby.")
                            elif was_active and not in_echo_guard:
                                with self._lock:
                                    cmd_ok = self._last_command_handled
                                    self._last_command_handled = False
                                if cmd_ok:
                                    has_handled_command = True
                                    last_activity_at = now
                                timeout_reason = self.evaluate_session_timeout(
                                    now,
                                    session_started_at=session_started_at,
                                    last_activity_at=last_activity_at,
                                    has_handled_command=has_handled_command,
                                )
                                if timeout_reason is not None or not self._session_active:
                                    _enter_standby(f"Session ended ({timeout_reason or 'closed'}) — returned to standby.")
                                else:
                                    was_active = False
                                    ctrl_rec.Reset()
                                    _reset_vad()
                                    _set_mode("listening")
                                    self._set_state(
                                        STATE_LISTENING,
                                        "Ready for follow-up command..."
                                        if has_handled_command
                                        else f"Listening for command (up to {int(self.command_wait_timeout_s)}s)...",
                                    )

                        # Unified timeout check while actively waiting for a command or follow-up.
                        elif mode == "listening":
                            timeout_reason = self.evaluate_session_timeout(
                                now,
                                session_started_at=session_started_at,
                                last_activity_at=last_activity_at,
                                has_handled_command=has_handled_command,
                            )
                            if timeout_reason is not None:
                                _enter_standby(
                                    f"Session timed out ({timeout_reason}) — returned to silent standby."
                                )

                        try:
                            raw = audio_q.get(timeout=0.1)
                        except _queue.Empty:
                            continue

                        # Track lightweight live RMS level continuously.
                        chunk = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                        if chunk.size == 0:
                            continue
                        rms_val = float(np.sqrt(np.mean(chunk * chunk)))
                        with self._lock:
                            self._last_rms = rms_val
                            self._frames_processed += 1

                        # 1) DORMANT STANDBY: strict wake-word check ONLY.
                        # Never run ctrl_rec, VAD, STT, LLM, or TTS while dormant.
                        if mode == "standby":
                            if in_echo_guard:
                                continue
                            if not wake_rec.AcceptWaveform(raw):
                                continue
                            res = json.loads(wake_rec.Result())
                            cleaned = strip_unk_tokens(res.get("text", ""))
                            if not cleaned:
                                continue
                            words = [w for w in res.get("result", []) if w.get("word") != "[unk]"]
                            conf = sum(float(w.get("conf", 0.0)) for w in words) / len(words) if words else 0.0
                            print(f"[Wake:heard] cleaned={cleaned!r} conf={conf:.2f}", flush=True)
                            if not matches_wake_phrase(cleaned) or not is_confident_wake_result(res):
                                print(f"[Wake:rejected] strict check failed ({cleaned!r}, conf={conf:.2f})", flush=True)
                                continue

                            # Strict wake phrase accepted -> one-command session!
                            with self._lock:
                                self._session_active = True
                                self._last_wake_at = datetime.now().strftime("%H:%M:%S")
                                self._last_wake_phrase = cleaned
                            self._set_state(STATE_WAKE_DETECTED, f'Wake phrase detected ({cleaned!r}, conf={conf:.2f}).')
                            ctrl_rec.Reset()
                            wake_rec.Reset()
                            was_active = True
                            _set_mode("ack")
                            self._enqueue_speech("Listening.", gen=self._current_speech_gen())
                            continue

                        # 2) ACTIVE TTS/BUSY INTERRUPT:
                        # - Check strict wake-prefixed control phrases (stop/cancel/shutdown).
                        # - Also allow strict "Hey Akira" barge-in while TTS is actively speaking/reading
                        #   so the user can immediately interrupt speech and issue a new command.
                        if mode in ("ack", "busy"):
                            ctrl_cmd = _check_control(raw)
                            if ctrl_cmd is not None:
                                self._execute_control_command(ctrl_cmd, source="voice_interrupt")
                                if ctrl_cmd in ("shutdown", "mute"):
                                    break
                                _enter_standby("Returned to standby after control command.")
                                continue
                            if mode == "busy" and self._tts_active.is_set():
                                if wake_rec.AcceptWaveform(raw):
                                    w_res = json.loads(wake_rec.Result())
                                    w_clean = strip_unk_tokens(w_res.get("text", ""))
                                    if w_clean and matches_wake_phrase(w_clean) and is_confident_wake_result(w_res):
                                        print(f"[BargeIn:wake] {w_clean!r} interrupted active TTS!", flush=True)
                                        self._cancel_all_and_bump_gens()
                                        with self._lock:
                                            self._session_active = True
                                            self._last_wake_at = datetime.now().strftime("%H:%M:%S")
                                            self._last_wake_phrase = w_clean
                                            self._echo_guard_until = time.monotonic() + ECHO_GUARD_SECONDS
                                        session_started_at = time.monotonic()
                                        last_activity_at = session_started_at
                                        has_handled_command = False
                                        was_active = False
                                        wake_rec.Reset()
                                        ctrl_rec.Reset()
                                        _reset_vad()
                                        _set_mode("listening")
                                        self._set_state(
                                            STATE_LISTENING,
                                            f"Interrupted — listening for command (up to {int(self.command_wait_timeout_s)}s)...",
                                        )
                            continue

                        # During echo tail, NEVER run VAD command capture.
                        if mode != "listening" or in_echo_guard:
                            continue

                        # 3) LISTENING: capture one spoken command via adaptive VAD.
                        if not speech_started:
                            threshold = speech_to_text._adaptive_threshold(noise_samples)
                            if rms_val >= threshold:
                                speech_started = True
                                captured.extend(pre_roll)
                                captured.append(chunk)
                                silence_start = None
                            else:
                                noise_samples.append(rms_val)
                                pre_roll.append(chunk)
                        else:
                            captured.append(chunk)
                            threshold = speech_to_text._adaptive_threshold(noise_samples)
                            if rms_val < threshold:
                                if silence_start is None:
                                    silence_start = time.monotonic()
                                elif (time.monotonic() - silence_start) >= speech_to_text.SILENCE_DURATION:
                                    audio_np = np.concatenate(captured)
                                    _reset_vad()
                                    t_gen = self._current_task_gen()
                                    try:
                                        self._cmd_queue.put_nowait((t_gen, audio_np, time.monotonic()))
                                        was_active = True
                                        busy_since = time.monotonic()
                                        with self._lock:
                                            self._last_command_handled = False
                                        _set_mode("busy")
                                        self._set_state(STATE_PROCESSING, "Transcribing spoken command...")
                                    except _queue.Full:
                                        _enter_standby("Command queue busy — returned to standby.")
                                    continue
                            else:
                                silence_start = None

                        timeout_reason = self.evaluate_session_timeout(
                            time.monotonic(),
                            session_started_at=session_started_at,
                            last_activity_at=last_activity_at,
                            has_handled_command=has_handled_command,
                        )
                        if timeout_reason is not None:
                            _enter_standby(f"Session timed out ({timeout_reason}) — returned to silent standby.")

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
        if self._wake_wait_fn is None and self._stt_listen_fn is None:
            self._tts_thread = threading.Thread(target=self._tts_worker_loop, name="akari-tts", daemon=True)
            self._tts_thread.start()
            self._worker_thread = threading.Thread(target=self._cmd_worker_loop, name="akari-worker", daemon=True)
            self._worker_thread.start()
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
        self._cancel_all_and_bump_gens()
        self._wake_stop()
        self._stt_stop()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None
        cur = threading.current_thread()
        for t, t_out in (
            (self._voice_thread, 1.5),
            (self._tts_thread, 1.5),
            (self._worker_thread, 1.0),
        ):
            if t is not None and t is not cur:
                t.join(timeout=t_out)
        with self._lock:
            self._mic_stream_open = False
            self._wake_listener_running = False
            self._session_active = False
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
    try:
        print(
            f"[Companion:start] pid={os.getpid()} port={args.port} "
            f"cmd_wait={COMMAND_WAIT_TIMEOUT_S:.0f}s session_timeout={SESSION_IDLE_TIMEOUT_S:.0f}s "
            f"at={datetime.now().isoformat(timespec='seconds')}",
            flush=True,
        )
    except Exception:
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
