"""UI-independent controller for AETHRON Desktop v1.

Connects the desktop interface to AETHRON's existing Core APIs
(``AethronOrchestrator``, ``MissionEngine``, ``MissionExecutor``,
``core.intelligence.providers``, and voice modules) while keeping all
blocking work off the UI thread via daemon worker threads and a thread-safe
event queue.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import importlib.util
import queue
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers import create_provider, get_default_provider
from core.intelligence.providers.base import AIProvider
from desktop.settings import DesktopSettings, load_settings, save_settings

# Canonical assistant states shown in the Desktop UI.
STATE_READY = "ready"
STATE_THINKING = "thinking"
STATE_LISTENING = "listening"
STATE_SPEAKING = "speaking"
STATE_EXECUTING_MISSION = "executing_mission"
STATE_WAITING_APPROVAL = "waiting_for_approval"
STATE_ERROR = "error"
STATE_UNAVAILABLE = "unavailable"

# Persistent goal store runtime states (Phase 6.5).
STORE_NOT_CONFIGURED = "not_configured"
STORE_UNAVAILABLE = "unavailable"
STORE_CONFIGURED_EMPTY = "configured_empty"
STORE_POPULATED = "populated"
STORE_LOAD_FAILED = "load_failed"

DEFAULT_GOAL_STORE_PATH = Path("data") / "daily_intelligence.db"


def init_goal_store(goal_store_path: Optional[Path] = None):
    """Safely initialize a PersistentGoalStore without fabricating empty state."""
    if goal_store_path is None:
        return None, None, None, STORE_NOT_CONFIGURED, "No goal store path configured."
    try:
        from core.intelligence.daily_intelligence import (
            PersistentGoalStore,
            ProactiveEngine,
            ProactiveScheduler,
        )

        path = Path(goal_store_path)
        store = PersistentGoalStore(path)
        goals = store.list_goals()
        engine = ProactiveEngine(store)
        scheduler = ProactiveScheduler(engine)
        status = STORE_POPULATED if goals else STORE_CONFIGURED_EMPTY
        return store, engine, scheduler, status, ""
    except (OSError, PermissionError) as exc:
        return None, None, None, STORE_UNAVAILABLE, str(exc)
    except Exception as exc:
        return None, None, None, STORE_LOAD_FAILED, str(exc)


VOICE_SESSION_IDLE_TIMEOUT_S = 25.0
VOICE_SESSION_MAX_EMPTY_TURNS = 2
EXIT_SESSION_PHRASES = (
    "stop listening",
    "go to sleep",
    "goodbye",
    "good night akari",
    "end session",
    "sleep mode",
)


def _timestamp() -> str:
    return datetime.now().strftime("%H:%M")


@dataclass
class DesktopEvent:
    """Thread-safe event sent from background workers to the Desktop UI."""

    kind: str
    payload: Dict[str, Any] = field(default_factory=dict)


class DesktopController:
    """Manages state, background execution, and Core API calls for Desktop v1."""

    def __init__(
        self,
        orchestrator: Optional[AethronOrchestrator] = None,
        settings_path: Optional[Path] = None,
        tts_speak: Optional[Callable[..., bool]] = None,
        tts_stop: Optional[Callable[[], None]] = None,
        tts_set_mode: Optional[Callable[[str], None]] = None,
        stt_listen_once: Optional[Callable[..., str]] = None,
        stt_stop: Optional[Callable[[], None]] = None,
        stt_reset: Optional[Callable[[], None]] = None,
        wake_wait_fn: Optional[Callable[..., Any]] = None,
        wake_stop_fn: Optional[Callable[[], None]] = None,
        auto_start_wake: bool = False,
        provider_factory: Optional[Callable[..., AIProvider]] = None,
        goal_store: Optional[Any] = None,
        goal_store_path: Optional[Path] = None,
        auto_init_goal_store: bool = False,
    ) -> None:
        self.settings_path = Path(settings_path) if settings_path is not None else None
        self.settings: DesktopSettings = load_settings(self.settings_path)
        self.orchestrator: AethronOrchestrator = (
            orchestrator if orchestrator is not None else AethronOrchestrator()
        )
        self._provider_factory = provider_factory or create_provider

        # Phase 6.5: Shared persistent goal store & bounded proactive scheduler.
        self.goal_store: Optional[Any] = None
        self.proactive_engine: Optional[Any] = None
        self.proactive_scheduler: Optional[Any] = None
        self.goal_store_status: str = STORE_NOT_CONFIGURED
        self.goal_store_error: str = ""
        if goal_store is not None:
            from core.intelligence.daily_intelligence import ProactiveEngine, ProactiveScheduler

            self.goal_store = goal_store
            self.proactive_engine = ProactiveEngine(goal_store)
            self.proactive_scheduler = ProactiveScheduler(self.proactive_engine)
            try:
                self.goal_store_status = (
                    STORE_POPULATED if goal_store.list_goals() else STORE_CONFIGURED_EMPTY
                )
            except Exception as exc:
                self.goal_store_status = STORE_LOAD_FAILED
                self.goal_store_error = str(exc)
        elif goal_store_path is not None or auto_init_goal_store:
            target = Path(goal_store_path) if goal_store_path is not None else DEFAULT_GOAL_STORE_PATH
            (
                self.goal_store,
                self.proactive_engine,
                self.proactive_scheduler,
                self.goal_store_status,
                self.goal_store_error,
            ) = init_goal_store(target)

        # Voice callables (injectable for deterministic testing).
        self._tts_speak = tts_speak
        self._tts_stop = tts_stop
        self._tts_set_mode = tts_set_mode
        self._stt_listen_once = stt_listen_once
        self._stt_stop = stt_stop
        self._stt_reset = stt_reset
        self._wake_wait_fn = wake_wait_fn
        self._wake_stop_fn = wake_stop_fn
        self._wake_available = bool(
            wake_wait_fn is not None
            or (
                importlib.util.find_spec("vosk") is not None
                and importlib.util.find_spec("sounddevice") is not None
            )
        )
        self._wake_enabled = threading.Event()
        self._wake_thread: Optional[threading.Thread] = None

        self.events: "queue.Queue[DesktopEvent]" = queue.Queue()
        self._state_lock = threading.Lock()
        self._state: str = STATE_READY
        self._state_detail: str = "Ready"
        self._shutdown = threading.Event()
        self._listen_cancelled = threading.Event()
        self._speak_lock = threading.Lock()
        self._speak_gen = 0
        self._chat_lock = threading.Lock()
        self._chat_gen = 0
        self.chat_timeout_s: float = 60.0
        self._busy_chat = False
        self._busy_listen = False
        self._busy_speak = False
        self._busy_mission = False

        # Probe installed voice dependencies honestly without loading models.
        self._stt_available = bool(
            stt_listen_once is not None
            or (
                importlib.util.find_spec("faster_whisper") is not None
                and importlib.util.find_spec("numpy") is not None
                and importlib.util.find_spec("sounddevice") is not None
            )
        )
        self._tts_backend = "injected" if tts_speak is not None else "unavailable"
        if tts_speak is not None:
            self._tts_available = True
        else:
            try:
                from core.voice import voice_engine
                self._tts_backend = voice_engine.tts_backend_name()
                self._tts_available = voice_engine.is_tts_available()
            except Exception:
                self._tts_available = importlib.util.find_spec("pyttsx3") is not None
                self._tts_backend = "pyttsx3 (Windows SAPI5)" if self._tts_available else "unavailable"
        if auto_start_wake and self._wake_available and self._stt_available:
            self.start_wake_standby()

    # -- event & state helpers -------------------------------------------

    def _emit(self, kind: str, **payload: Any) -> None:
        self.events.put(DesktopEvent(kind=kind, payload=payload))

    def drain_events(self) -> List[DesktopEvent]:
        """Pop all queued events without blocking."""
        items: List[DesktopEvent] = []
        while True:
            try:
                items.append(self.events.get_nowait())
            except queue.Empty:
                break
        return items

    @property
    def state(self) -> str:
        with self._state_lock:
            return self._state

    @property
    def state_detail(self) -> str:
        with self._state_lock:
            return self._state_detail

    @property
    def is_listening(self) -> bool:
        return bool(self._busy_listen)

    @property
    def is_speaking(self) -> bool:
        return bool(self._busy_speak)

    @property
    def is_thinking(self) -> bool:
        return bool(self._busy_chat)

    @property
    def is_executing_mission(self) -> bool:
        return bool(self._busy_mission)

    def _emit_voice_state(self, status: str, detail: str = "") -> None:
        self._emit(
            "voice_state",
            status=status,
            detail=detail,
            listening=self._busy_listen,
            speaking=self._busy_speak,
        )

    def _set_state(self, state: str, detail: str = "") -> None:
        with self._state_lock:
            self._state = state
            self._state_detail = detail or state.replace("_", " ").title()
        self._emit("state", state=state, detail=self._state_detail)

    def _spawn(self, target: Callable[[], None], name: str) -> threading.Thread:
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        return thread

    # -- identity & capabilities info ------------------------------------

    def identity_summary(self) -> Dict[str, str]:
        ident = self.orchestrator.identity
        return {
            "name": ident.name,
            "role": ident.role,
            "created_by": ident.created_by,
        }

    def voice_capabilities(self) -> Dict[str, Any]:
        return {
            "stt_available": self._stt_available,
            "tts_available": self._tts_available,
            "stt_note": (
                "Experimental (single-utterance push-to-talk via faster-whisper)"
                if self._stt_available
                else "Unavailable (missing faster-whisper / numpy / sounddevice)"
            ),
            "tts_note": (
                self._tts_backend
                if self._tts_available
                else "Unavailable (missing Piper model/binary and pyttsx3)"
            ),
            "voice_output_enabled": self.settings.voice_output_enabled,
            "voice_mode": self.settings.voice_mode,
        }

    # -- provider status & switching -------------------------------------

    def get_provider_info(self) -> Dict[str, Any]:
        """Return safe, non-secret provider metadata and availability."""
        try:
            provider = self.orchestrator._resolve_provider()
        except Exception as exc:
            return {
                "name": "unknown",
                "model": "unknown",
                "available": False,
                "reason": str(exc),
            }

        available = False
        reason = ""
        try:
            available = bool(provider.is_available())
        except Exception as exc:
            reason = str(exc)

        if not available and not reason:
            if provider.name == "openai" and not getattr(provider, "has_api_key", False):
                reason = "OPENAI_API_KEY is not configured in the environment."
            elif provider.name == "ollama":
                reason = "Local Ollama server is not reachable."
            else:
                reason = "Provider backend is currently unavailable."

        return {
            "name": getattr(provider, "name", type(provider).__name__),
            "model": getattr(provider, "model", "unknown"),
            "available": available,
            "reason": reason,
        }

    def refresh_provider_status(self) -> threading.Thread:
        def _work() -> None:
            info = self.get_provider_info()
            self._emit("provider", **info)
            if not info["available"] and not (
                self._busy_chat or self._busy_listen or self._busy_mission
            ):
                self._set_state(
                    STATE_UNAVAILABLE,
                    info["reason"] or f"{info['name']} unavailable",
                )
            elif self.state in (STATE_UNAVAILABLE, STATE_ERROR) and not (
                self._busy_chat or self._busy_listen or self._busy_mission
            ):
                self._set_state(STATE_READY, "Ready")

        return self._spawn(_work, "aethron-provider-check")

    def switch_provider(self, provider_name: str) -> threading.Thread:
        """Switch provider safely using the existing factory & Orchestrator."""
        target_name = (provider_name or "").strip().lower()

        def _work() -> None:
            previous = self.orchestrator.provider
            try:
                candidate = self._provider_factory(target_name)
            except Exception as exc:
                self._emit(
                    "system_message",
                    text=f"Could not switch to provider '{target_name}': {exc}",
                    level="error",
                    time=_timestamp(),
                )
                return

            if target_name == "openai" and not getattr(candidate, "has_api_key", True):
                self._emit(
                    "system_message",
                    text=(
                        "Cannot switch to OpenAI: OPENAI_API_KEY is not configured "
                        "in your environment. Keeping the current provider."
                    ),
                    level="error",
                    time=_timestamp(),
                )
                self._emit("provider", **self.get_provider_info())
                return

            available = False
            try:
                available = bool(candidate.is_available())
            except Exception:
                available = False

            if not available:
                self._emit(
                    "system_message",
                    text=(
                        f"Provider '{target_name}' is not reachable right now. "
                        "Keeping the current provider."
                    ),
                    level="error",
                    time=_timestamp(),
                )
                if previous is not None:
                    self._emit("provider", **self.get_provider_info())
                return

            self.orchestrator.set_provider(candidate)
            self.settings.provider = target_name
            save_settings(self.settings, self.settings_path)
            info = self.get_provider_info()
            self._emit("provider", **info)
            self._emit(
                "system_message",
                text=f"Switched active provider to {info['name']} ({info['model']}).",
                level="info",
                time=_timestamp(),
            )
            if not (self._busy_chat or self._busy_listen or self._busy_mission):
                self._set_state(STATE_READY, "Ready")

        return self._spawn(_work, "aethron-provider-switch")

    # -- chat & conversation ---------------------------------------------

    def cancel_chat(self) -> None:
        """Invalidate any in-flight chat request so stale replies never overwrite the UI."""
        with self._chat_lock:
            self._chat_gen += 1
        self._busy_chat = False
        ev = getattr(self.orchestrator, "_cancel_event", None)
        if ev is not None:
            try:
                ev.set()
            except Exception:
                pass
        if not (self._busy_listen or self._busy_mission):
            self._set_state(STATE_READY, "Cancelled")

    def send_message(self, text: str, *, origin: str = "text") -> Optional[threading.Thread]:
        """Send a user message to ``AethronOrchestrator.process()`` off-thread.

        Uses a monotonic generation token and bounded timeout so a stalled or
        superseded request can never leave the UI stuck on ``Thinking...``.
        When ``origin == "voice"``, the response is ALWAYS spoken audibly (if
        TTS is available) using natural speech formatting (no raw URLs).
        """
        message = (text or "").strip()
        if not message:
            return None

        with self._chat_lock:
            self._chat_gen += 1
            my_gen = self._chat_gen

        ev = getattr(self.orchestrator, "_cancel_event", None)
        if ev is not None:
            try:
                ev.clear()
            except Exception:
                pass

        self._emit(
            "message",
            role="user",
            text=message,
            time=_timestamp(),
        )

        def _is_current() -> bool:
            with self._chat_lock:
                return self._chat_gen == my_gen

        def _work() -> None:
            self._busy_chat = True
            self._set_state(STATE_THINKING, "Thinking…")
            errored = False
            reply = ""
            result_box: Dict[str, Any] = {}
            done_ev = threading.Event()

            def _run_orch() -> None:
                try:
                    result_box["response"] = self.orchestrator.process(message)
                except Exception as exc:
                    result_box["error"] = exc
                finally:
                    done_ev.set()

            inner = threading.Thread(target=_run_orch, name=f"aethron-orch-{my_gen}", daemon=True)
            inner.start()

            try:
                finished = done_ev.wait(timeout=max(1.0, float(self.chat_timeout_s)))
                if not _is_current() or self._shutdown.is_set():
                    return
                if not finished:
                    errored = True
                    reply = (
                        f"The request timed out after {int(self.chat_timeout_s)}s. "
                        "Please try again or check that the model service is responsive."
                    )
                    self._set_state(STATE_ERROR, "Timed out")
                    self._emit(
                        "message",
                        role="assistant",
                        text=reply,
                        time=_timestamp(),
                        is_error=True,
                    )
                    return
                if "error" in result_box:
                    raise result_box["error"]
                response = result_box.get("response")
                reply = (response or "").strip() or (
                    "I couldn't formulate a response. Please try again."
                )
                self._emit(
                    "message",
                    role="assistant",
                    text=reply,
                    time=_timestamp(),
                )
            except Exception as exc:
                if not _is_current():
                    return
                errored = True
                reply = f"I encountered an error processing your request: {exc}"
                self._set_state(STATE_ERROR, "Error")
                self._emit(
                    "message",
                    role="assistant",
                    text=reply,
                    time=_timestamp(),
                    is_error=True,
                )
            finally:
                # Guarantee Thinking state ALWAYS resets for the active generation.
                if _is_current():
                    self._busy_chat = False

            if errored or not _is_current():
                return

            # Refresh mission view automatically after chat turns that may have
            # planned, started, paused, approved, or cancelled a mission.
            if self.orchestrator._mission_engine is not None or self.orchestrator._mission_executor is not None:
                self._emit_missions_snapshot()

            # Check for obvious unavailability wording so status reflects reality.
            lower = reply.lower()
            if lower.startswith("i cannot connect to my intelligence engine"):
                self._set_state(STATE_UNAVAILABLE, "Provider unavailable")
            elif "waiting_for_approval" in lower or "awaiting_approval" in lower:
                self._set_state(STATE_WAITING_APPROVAL, "Waiting for approval")
            else:
                self._set_state(STATE_READY, "Ready")

            should_speak = (origin == "voice") or self.settings.voice_output_enabled
            if should_speak and self._tts_available and not self._shutdown.is_set() and _is_current():
                spoken = reply
                try:
                    from core.voice.voice_engine import format_text_for_speech
                    spoken = format_text_for_speech(reply) or reply
                except Exception:
                    pass
                t_tts = self.speak_text(spoken)
                if origin == "voice" and t_tts is not None:
                    # Wait for TTS playback to finish before voice session reopens mic.
                    t_tts.join(timeout=30.0)

        return self._spawn(_work, "aethron-chat")

    def clear_conversation(self) -> None:
        """Clear local display and in-memory conversation state.

        Does NOT delete durable user memories stored in SQLite.
        """
        self.orchestrator.conversation.clear()
        self._emit("clear_chat")
        self._emit(
            "system_message",
            text="Display and active conversation context cleared. Saved long-term memories are preserved.",
            level="info",
            time=_timestamp(),
        )

    # -- missions --------------------------------------------------------

    def _emit_missions_snapshot(self) -> None:
        try:
            engine = self.orchestrator._get_mission_engine()
            executor = self.orchestrator._get_mission_executor()
            missions = engine.list(limit=20)
            summaries = []
            waiting_approval = False
            for m in missions:
                summary = executor.mission_summary(m["id"])
                if summary is not None:
                    summary["report"] = executor.format_progress_report(m["id"])
                    summaries.append(summary)
                    if summary["status"] == "waiting_for_approval":
                        waiting_approval = True
            self._emit("missions", missions=summaries)
            if waiting_approval and not (self._busy_chat or self._busy_mission):
                self._set_state(STATE_WAITING_APPROVAL, "Waiting for approval")
        except Exception as exc:
            self._emit(
                "system_message",
                text=f"Could not load missions: {exc}",
                level="error",
                time=_timestamp(),
            )

    def refresh_missions(self) -> threading.Thread:
        return self._spawn(self._emit_missions_snapshot, "aethron-missions-refresh")

    def run_mission_action(
        self,
        action: str,
        mission_id: Optional[str] = None,
        step_position: Optional[int] = None,
    ) -> threading.Thread:
        """Execute a real mission lifecycle action on a background thread."""

        def _work() -> None:
            self._busy_mission = True
            self._set_state(STATE_EXECUTING_MISSION, f"Mission: {action}…")
            try:
                engine = self.orchestrator._get_mission_engine()
                executor = self.orchestrator._get_mission_executor()

                if action == "recover":
                    recovered = engine.recover()
                    msg = (
                        f"Recovered {len(recovered)} interrupted mission(s) and paused them for review."
                        if recovered
                        else "No interrupted running missions needed recovery."
                    )
                elif not mission_id:
                    msg = "Please select a mission first."
                elif action == "start":
                    res = executor.execute_mission(mission_id)
                    msg = res.get("message") or executor.format_progress_report(mission_id)
                elif action == "resume":
                    m = engine.get(mission_id)
                    if m and m["status"] == "paused":
                        engine.start(mission_id)
                    res = executor.execute_mission(mission_id)
                    msg = res.get("message") or executor.format_progress_report(mission_id)
                elif action == "pause":
                    engine.pause(mission_id)
                    msg = f"Mission paused (ID: {mission_id[:8]}…)."
                elif action == "cancel":
                    engine.cancel(mission_id)
                    msg = f"Mission cancelled (ID: {mission_id[:8]}…)."
                elif action == "approve_step":
                    if step_position is None:
                        msg = "Please specify a step number to approve."
                    else:
                        res = executor.approve_step_by_position(mission_id, int(step_position))
                        msg = res.get("message") or res.get("error") or "Approval updated."
                elif action == "report":
                    msg = executor.format_final_report(mission_id)
                else:
                    msg = f"Unsupported mission action: {action}"

                self._emit(
                    "system_message",
                    text=msg,
                    level="info",
                    time=_timestamp(),
                )
            except Exception as exc:
                self._emit(
                    "system_message",
                    text=f"Mission action '{action}' failed: {exc}",
                    level="error",
                    time=_timestamp(),
                )
            finally:
                self._busy_mission = False
                self._emit_missions_snapshot()
                if not (self._busy_chat or self._busy_listen):
                    self._set_state(STATE_READY, "Ready")

        return self._spawn(_work, f"aethron-mission-{action}")

    # -- voice controls --------------------------------------------------

    def _resolve_tts(self):
        if self._tts_speak is not None:
            return self._tts_speak, self._tts_stop, self._tts_set_mode
        from core.voice import voice_engine

        return voice_engine.speak, voice_engine.stop, voice_engine.set_voice_mode

    def _resolve_stt(self):
        if self._stt_listen_once is not None:
            return self._stt_listen_once, self._stt_stop, self._stt_reset
        from core.voice import speech_to_text

        return speech_to_text.listen_once, speech_to_text.stop, speech_to_text.reset

    def _resolve_wake(self):
        if self._wake_wait_fn is not None:
            return self._wake_wait_fn, self._wake_stop_fn
        from core.voice import wake_listener

        return wake_listener.wait_for_wake_word, wake_listener.stop

    @property
    def wake_standby_active(self) -> bool:
        return bool(self._wake_enabled.is_set())

    def start_wake_standby(self) -> Optional[threading.Thread]:
        """Start background hands-free 'Hey Akari' wake-word standby loop.

        If the standalone background voice companion service is already running
        on ``127.0.0.1:47831``, connect to it instead of spawning a duplicate
        microphone listener.
        """
        if self._shutdown.is_set() or not self._wake_available or not self._stt_available:
            return None
        if not self.settings.mic_enabled:
            self._emit_voice_state("muted", "Microphone disabled by user.")
            return None
        if self._wake_wait_fn is None:
            try:
                from core.voice.companion_client import CompanionClient
                client = CompanionClient()
                if client.is_running():
                    st = client.get_status() or {}
                    self._emit_voice_state(
                        str(st.get("state", "standby")),
                        f"Connected to background voice service (PID {st.get('pid', '?')}).",
                    )
                    return None
            except Exception:
                pass
        if self._wake_enabled.is_set():
            return self._wake_thread
        self._wake_enabled.set()

        def _on_status(stage: str, detail: str) -> None:
            if stage in ("standby", "activated", "unavailable"):
                self._emit_voice_state(stage, detail)

        def _loop() -> None:
            try:
                wait_fn, _ = self._resolve_wake()
            except Exception as exc:
                self._wake_enabled.clear()
                self._emit_voice_state("unavailable", f"Wake listener unavailable: {exc}")
                return

            while self._wake_enabled.is_set() and not self._shutdown.is_set():
                # Avoid mic contention whenever STT, TTS, or chat is active.
                if self._busy_listen or self._busy_speak or self._busy_chat:
                    self._shutdown.wait(0.2)
                    continue
                try:
                    trailing = wait_fn(return_trailing_audio=True, on_status=_on_status)
                except TypeError:
                    trailing = wait_fn(return_trailing_audio=True)
                except Exception as exc:
                    self._emit_voice_state("idle", f"Wake standby error: {exc}")
                    self._shutdown.wait(1.0)
                    continue

                if not self._wake_enabled.is_set() or self._shutdown.is_set():
                    break
                if trailing is None:
                    self._shutdown.wait(0.25)
                    continue

                # Wake phrase detected -> enter continuous multi-turn voice session!
                print("[Voice:wake_detected] Wake phrase detected — starting active session.")
                self._emit_voice_state("wake_detected", 'Wake phrase detected — active session started.')
                if self._tts_available and not self._shutdown.is_set():
                    t_ack = self.speak_text("I'm here. Listening.")
                    if t_ack is not None:
                        t_ack.join(timeout=4.0)

                empty_turns = 0
                pending_audio = trailing
                session_start = datetime.now()
                while self._wake_enabled.is_set() and not self._shutdown.is_set():
                    idle_s = (datetime.now() - session_start).total_seconds()
                    if empty_turns >= VOICE_SESSION_MAX_EMPTY_TURNS or idle_s >= VOICE_SESSION_IDLE_TIMEOUT_S * 6:
                        print("[Voice:standby] Session idle timeout — returning to wake standby.")
                        self._emit_voice_state("standby", "Session idle — back in wake standby.")
                        break

                    print("[Voice:listening] Listening for voice command...")
                    transcript_holder: List[str] = []
                    t_cmd = self.start_listening(
                        initial_audio=pending_audio,
                        origin="voice",
                        transcript_out=transcript_holder,
                    )
                    pending_audio = None
                    if t_cmd is not None:
                        t_cmd.join(timeout=35.0)

                    if not self._wake_enabled.is_set() or self._shutdown.is_set():
                        break

                    transcript = (transcript_holder[0] if transcript_holder else "").strip()
                    if not transcript:
                        empty_turns += 1
                        continue

                    empty_turns = 0
                    session_start = datetime.now()
                    low_t = transcript.lower().strip(" .!?")
                    if any(phrase in low_t for phrase in EXIT_SESSION_PHRASES):
                        print("[Voice:standby] User ended voice session.")
                        if self._tts_available:
                            t_bye = self.speak_text("Standing by.")
                            if t_bye is not None:
                                t_bye.join(timeout=4.0)
                        self._emit_voice_state("standby", "Returning to wake standby.")
                        break

                    # Brief pause so mic reopens cleanly after TTS finishes.
                    self._shutdown.wait(0.2)

        self._wake_thread = self._spawn(_loop, "aethron-wake-standby")
        return self._wake_thread

    def stop_wake_standby(self) -> None:
        self._wake_enabled.clear()
        try:
            _, stop_fn = self._resolve_wake()
            if stop_fn is not None:
                stop_fn()
        except Exception:
            pass

    def set_voice_output(self, enabled: bool) -> None:
        self.settings.voice_output_enabled = bool(enabled)
        save_settings(self.settings, self.settings_path)
        self._emit("settings", **self.settings.to_dict())

    def set_voice_mode(self, mode: str) -> None:
        if mode not in ("standard", "command"):
            return
        self.settings.voice_mode = mode
        save_settings(self.settings, self.settings_path)
        try:
            _, _, set_mode = self._resolve_tts()
            if set_mode is not None:
                set_mode(mode)
        except Exception:
            pass
        self._emit("settings", **self.settings.to_dict())

    def set_accent_theme(self, theme: str) -> None:
        self.settings.accent_theme = theme
        self.settings.sanitize()
        save_settings(self.settings, self.settings_path)
        self._emit("settings", **self.settings.to_dict())

    def speak_text(self, text: str) -> Optional[threading.Thread]:
        if (
            self._shutdown.is_set()
            or not self._tts_available
            or not (text or "").strip()
        ):
            return None

        # Prevent duplicate/overlapping speech: cancel any active utterance first.
        if self._busy_speak:
            self.stop_speaking()

        with self._speak_lock:
            self._speak_gen += 1
            my_gen = self._speak_gen

        def _work() -> None:
            if self._shutdown.is_set() or my_gen != self._speak_gen:
                return
            prev_state = self.state
            self._busy_speak = True
            self._set_state(STATE_SPEAKING, "Speaking…")
            self._emit_voice_state("speaking", "Playing response via TTS…")
            delivered = False
            try:
                speak_fn, _, set_mode = self._resolve_tts()
                if set_mode is not None:
                    set_mode(self.settings.voice_mode)
                delivered = bool(speak_fn(text.strip()))
            except Exception as exc:
                self._emit(
                    "system_message",
                    text=f"Voice playback failed: {exc}",
                    level="error",
                    time=_timestamp(),
                )
            finally:
                if my_gen == self._speak_gen:
                    self._busy_speak = False
                    if delivered:
                        self._emit_voice_state("idle", "Voice ready")
                    else:
                        self._emit_voice_state("idle", "Speech stopped or unavailable")
                    if not (self._busy_chat or self._busy_listen or self._busy_mission):
                        if prev_state in (STATE_UNAVAILABLE, STATE_ERROR, STATE_WAITING_APPROVAL):
                            self._set_state(prev_state, self._state_detail)
                        else:
                            self._set_state(STATE_READY, "Ready")

        return self._spawn(_work, "aethron-tts")

    def run_voice_diagnostics(self, *, probe_mic: bool = False) -> Dict[str, Any]:
        """Return honest live status of mic, Vosk wake, Whisper STT, and TTS."""
        info: Dict[str, Any] = {
            "mic_candidates": [],
            "mic_capture": None,
            "wake_model_exists": False,
            "wake_aliases": 0,
            "stt_available": self._stt_available,
            "tts_available": self._tts_available,
            "tts_backend": self._tts_backend,
            "error": "",
        }
        try:
            from core.audio.audio_manager import _get_candidates, open_input_stream
            cands = _get_candidates()
            info["mic_candidates"] = [
                {"priority": pr, "id": idx, "name": nm, "api": api}
                for pr, idx, nm, api in cands
            ]
            if probe_mic and cands:
                import numpy as np
                chunks = []

                def _cb(indata, frames, ti, st):
                    chunks.append(bytes(indata))

                with open_input_stream(
                    samplerate=16000, blocksize=1600, dtype="int16", channels=1, callback=_cb
                ):
                    import time as _t
                    _t.sleep(0.5)
                raw = b"".join(chunks)
                if raw:
                    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                    info["mic_capture"] = {
                        "bytes": len(raw),
                        "rms": round(float(np.sqrt(np.mean(arr * arr))), 5),
                        "peak": round(float(np.max(np.abs(arr))), 5),
                    }
        except Exception as exc:
            info["error"] = f"Mic error: {exc}"
        try:
            from core.voice.wake_listener import MODEL_PATH, WAKE_ALIASES
            info["wake_model_exists"] = MODEL_PATH.exists()
            info["wake_aliases"] = len(WAKE_ALIASES)
        except Exception as exc:
            info["error"] = (info["error"] + f" | Wake error: {exc}").strip(" |")
        return info

    def test_voice_output(self) -> Optional[threading.Thread]:
        """Play a short test phrase through the real TTS backend."""
        if not self._tts_available:
            self._emit(
                "system_message",
                text="Voice output is unavailable (neither Piper TTS nor pyttsx3 is ready).",
                level="error",
                time=_timestamp(),
            )
            return None
        return self.speak_text("AETHRON voice output is online.")

    def stop_speaking(self) -> None:
        try:
            _, stop_fn, _ = self._resolve_tts()
            if stop_fn is not None:
                stop_fn()
        except Exception:
            pass
        self._emit_voice_state("stopping", "Stopping speech…")

    def start_listening(
        self,
        initial_audio=None,
        *,
        origin: str = "voice",
        transcript_out: Optional[List[str]] = None,
    ) -> Optional[threading.Thread]:
        """Single-utterance capture (push-to-talk or continuous voice session)."""
        if self._shutdown.is_set():
            return None
        if not self._stt_available:
            self._emit(
                "system_message",
                text="Voice input is unavailable in this environment (missing STT dependencies).",
                level="error",
                time=_timestamp(),
            )
            return None
        if self._busy_listen:
            return None
        if self._busy_chat:
            self._emit(
                "system_message",
                text="Please wait for the current response before speaking again.",
                level="info",
                time=_timestamp(),
            )
            return None

        # Avoid capturing AETHRON's own speaker output if TTS is playing.
        if self._busy_speak:
            self.stop_speaking()

        self._listen_cancelled.clear()

        def _work() -> None:
            self._busy_listen = True
            self._set_state(STATE_LISTENING, "Listening (push-to-talk)…")
            self._emit_voice_state("listening", "Listening for one utterance…")
            transcript = ""
            try:
                listen_fn, _, reset_fn = self._resolve_stt()
                if reset_fn is not None:
                    reset_fn()
                if initial_audio:
                    try:
                        transcript = (listen_fn(initial_audio=initial_audio) or "").strip()
                    except TypeError:
                        transcript = (listen_fn() or "").strip()
                else:
                    transcript = (listen_fn() or "").strip()
            except Exception as exc:
                self._emit(
                    "system_message",
                    text=f"Microphone listen failed: {exc}",
                    level="error",
                    time=_timestamp(),
                )
            finally:
                self._busy_listen = False
                self._emit_voice_state("idle", "Voice ready")

            if self._shutdown.is_set() or self._listen_cancelled.is_set():
                if not self._shutdown.is_set():
                    self._emit(
                        "system_message",
                        text="Listening cancelled.",
                        level="info",
                        time=_timestamp(),
                    )
                    if not (self._busy_chat or self._busy_mission):
                        self._set_state(STATE_READY, "Ready")
                return

            if transcript:
                if transcript_out is not None:
                    transcript_out.append(transcript)
                t_reply = self.send_message(transcript, origin=origin)
                if origin == "voice" and t_reply is not None:
                    # Wait for response + TTS completion before caller reopens mic.
                    t_reply.join(timeout=60.0)
            else:
                self._emit(
                    "system_message",
                    text="No speech recognized (or listening stopped).",
                    level="info",
                    time=_timestamp(),
                )
                if not (self._busy_chat or self._busy_mission):
                    self._set_state(STATE_READY, "Ready")

        return self._spawn(_work, "aethron-stt")

    def stop_listening(self) -> None:
        self._listen_cancelled.set()
        try:
            _, stop_fn, _ = self._resolve_stt()
            if stop_fn is not None:
                stop_fn()
        except Exception:
            pass
        self._emit_voice_state("stopping", "Stopping microphone…")

    # -- lifecycle -------------------------------------------------------

    def set_keep_voice_service_running(self, enabled: bool) -> None:
        self.settings.keep_voice_service_running = bool(enabled)
        save_settings(self.settings, self.settings_path)
        self._emit("settings", **self.settings.to_dict())

    def set_mic_enabled(self, enabled: bool) -> None:
        self.settings.mic_enabled = bool(enabled)
        save_settings(self.settings, self.settings_path)
        try:
            from core.voice.companion_client import CompanionClient
            client = CompanionClient()
            if client.is_running():
                client.set_mic_enabled(bool(enabled))
        except Exception:
            pass
        if not enabled:
            self.stop_wake_standby()
            self._emit_voice_state("muted", "Microphone disabled (privacy mute).")
        else:
            self._emit_voice_state("standby", "Microphone enabled.")
        self._emit("settings", **self.settings.to_dict())

    def companion_status(self) -> Dict[str, Any]:
        from core.voice.companion_client import CompanionClient
        from core.voice.windows_startup import startup_status
        st = CompanionClient().get_status()
        return {
            "service_running": st is not None,
            "service": st,
            "startup": startup_status(),
        }

    def start_companion_service(self) -> bool:
        from core.voice.companion_client import CompanionClient
        # Stop any in-process wake loop first so we never open duplicate mic streams.
        self.stop_wake_standby()
        return CompanionClient().spawn_service(wait_seconds=3.0)

    def stop_companion_service(self) -> bool:
        from core.voice.companion_client import CompanionClient
        return CompanionClient().shutdown_service()

    def restart_companion_service(self) -> bool:
        import time as _t
        self.stop_wake_standby()
        self.stop_companion_service()
        _t.sleep(0.5)
        return self.start_companion_service()

    def shutdown(self) -> None:
        """Stop active UI-owned voice operations cleanly.

        When ``keep_voice_service_running`` is True, the standalone background
        voice companion service keeps running independently of the UI.
        """
        self._shutdown.set()
        self.stop_wake_standby()
        if not self.settings.keep_voice_service_running:
            try:
                self.stop_companion_service()
            except Exception:
                pass
        if self.proactive_scheduler is not None:
            try:
                self.proactive_scheduler.stop()
            except Exception:
                pass
        if self._busy_listen:
            self.stop_listening()
        if self._busy_speak:
            self.stop_speaking()
