"""Deterministic tests for AETHRON Phase 3.1 Desktop v1.

Tests the UI-independent ``DesktopController``, ``DesktopSettings``,
``desktop.theme``, and (when a display is available) a short GUI smoke test.
No live network calls, real destructive actions, microphone capture, or live
AETHRON databases are touched.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.intelligence.identity import DEFAULT_IDENTITY
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import (
    AIProvider,
    AIProviderCapability,
    AIResponse,
    ProviderUnavailableError,
)
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.base import Skill, SkillResult
from core.intelligence.skills.registry import SkillRegistry
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor
from desktop.controller import (
    DesktopController,
    STATE_ERROR,
    STATE_READY,
    STATE_UNAVAILABLE,
)
from desktop.settings import DesktopSettings, load_settings, save_settings
from desktop.theme import THEMES, get_theme, state_color


class _FakeProvider(AIProvider):
    def __init__(self, name="ollama", model="fake-model",
                 response="Hello from fake core.", available=True,
                 raise_error=False, has_api_key=True):
        super().__init__(model=model)
        self._name = name
        self._response = response
        self._available = available
        self._raise_error = raise_error
        self.has_api_key = has_api_key
        self.calls = []

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return self._available

    def chat(self, messages, **options):
        self.calls.append(list(messages))
        if self._raise_error:
            raise RuntimeError("backend boom")
        if not self._available:
            raise ProviderUnavailableError("offline")
        return AIResponse(content=self._response, provider=self._name, model=self.model)


class _FakeMemoryStore:
    def __init__(self):
        self.messages = []
        self.memories = [{"id": 1, "content": "User likes dark mode.", "category": "preferences", "importance": 4}]

    def save_message(self, role, content):
        self.messages.append({"role": role, "content": content})
        return True

    def get_recent_messages(self, limit=12):
        return list(self.messages[-limit:])

    def get_relevant_memories(self, query, limit=7):
        return list(self.memories[-limit:])

    def get_conversation_summaries(self, limit=20):
        return []


class _SimpleSkill(Skill):
    def __init__(self, name, category="read_only", output="done"):
        self._name = name
        self._category = category
        self._output = output
        self.calls = []

    @property
    def name(self):
        return self._name

    @property
    def description(self):
        return f"Simple {self._name}"

    @property
    def permission_category(self):
        return self._category

    def validate_input(self, params):
        return isinstance(params, dict)

    def execute(self, params):
        self.calls.append(dict(params))
        return SkillResult(success=True, output=self._output, verified=True)


class DesktopSettingsTests(unittest.TestCase):
    def test_defaults_and_sanitization(self):
        s = DesktopSettings(
            provider="invalid",
            voice_mode="loud",
            accent_theme="neon",
        ).sanitize()
        self.assertEqual(s.provider, "ollama")
        self.assertEqual(s.voice_mode, "standard")
        self.assertEqual(s.accent_theme, "cyan")

    def test_save_load_and_strip_unknown_secret_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "desktop_settings.json"
            s = DesktopSettings(
                provider="openai",
                voice_output_enabled=True,
                voice_mode="command",
                accent_theme="violet",
            )
            self.assertTrue(save_settings(s, path))

            # Inject an unauthorized key on disk; load_settings must drop it.
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["api_key"] = "sk-should-not-load"
            path.write_text(json.dumps(raw), encoding="utf-8")

            loaded = load_settings(path)
            self.assertEqual(loaded.provider, "openai")
            self.assertTrue(loaded.voice_output_enabled)
            self.assertEqual(loaded.voice_mode, "command")
            self.assertEqual(loaded.accent_theme, "violet")
            self.assertNotIn("api_key", loaded.to_dict())

    def test_theme_tokens_and_state_colors(self):
        for name in THEMES:
            p = get_theme(name)
            self.assertTrue(p.bg_root.startswith("#"))
            self.assertTrue(state_color(p, STATE_READY).startswith("#"))
            self.assertTrue(state_color(p, STATE_ERROR).startswith("#"))


class DesktopControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.settings_path = Path(self.tmpdir.name) / "settings.json"
        self.db_path = Path(self.tmpdir.name) / "missions.db"
        self.engine = MissionEngine(self.db_path)
        self.safety = SafetyPolicy()
        self.registry = SkillRegistry()
        self.ro_skill = _SimpleSkill("ro_check", "read_only", "OK")
        self.dest_skill = _SimpleSkill("dest_op", "destructive", "APPLIED")
        self.registry.register(self.ro_skill)
        self.registry.register(self.dest_skill)
        self.executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )
        self.mem = _FakeMemoryStore()
        self.provider = _FakeProvider(name="ollama", model="llama3.2:3b")
        self.orch = AethronOrchestrator(
            provider=self.provider,
            identity=DEFAULT_IDENTITY,
            safety=self.safety,
            mission_engine=self.engine,
            skill_registry=self.registry,
            mission_executor=self.executor,
        )
        self.orch.context.memory_store = self.mem
        self.spoken = []
        self.tts_stopped = threading.Event()
        self.stt_stopped = threading.Event()
        self.voice_modes = []
        self.ctrl = DesktopController(
            orchestrator=self.orch,
            settings_path=self.settings_path,
            tts_speak=lambda text: self.spoken.append(text) or True,
            tts_stop=lambda: self.tts_stopped.set(),
            tts_set_mode=lambda mode: self.voice_modes.append(mode),
            stt_listen_once=lambda: "Hello from mic",
            stt_stop=lambda: self.stt_stopped.set(),
            stt_reset=lambda: self.stt_stopped.clear(),
        )

    def tearDown(self):
        self.ctrl.shutdown()
        self.tmpdir.cleanup()

    def test_identity_and_voice_capabilities(self):
        ident = self.ctrl.identity_summary()
        self.assertEqual(ident["name"], "AETHRON")
        caps = self.ctrl.voice_capabilities()
        self.assertTrue(caps["stt_available"])
        self.assertTrue(caps["tts_available"])
        self.assertIn("experimental", caps["stt_note"].lower())

    def test_send_message_runs_off_thread_and_returns_response(self):
        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            t = self.ctrl.send_message("What is 2 + 2?")
            self.assertIsNotNone(t)
            t.join(timeout=5)
        events = self.ctrl.drain_events()
        msg_events = [e for e in events if e.kind == "message"]
        self.assertEqual(len(msg_events), 2)
        self.assertEqual(msg_events[0].payload["role"], "user")
        self.assertEqual(msg_events[1].payload["role"], "assistant")
        self.assertEqual(msg_events[1].payload["text"], "Hello from fake core.")
        self.assertEqual(self.ctrl.state, STATE_READY)

    def test_empty_message_ignored(self):
        self.assertIsNone(self.ctrl.send_message("   "))
        self.assertEqual(self.ctrl.drain_events(), [])

    def test_unavailable_provider_sets_unavailable_state(self):
        self.provider._available = False
        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            t = self.ctrl.send_message("Explain gravity simply.")
            t.join(timeout=5)
        self.assertEqual(self.ctrl.state, STATE_UNAVAILABLE)

    def test_provider_exception_handled_gracefully(self):
        with patch.object(self.orch, "process", side_effect=RuntimeError("boom")):
            t = self.ctrl.send_message("Hello")
            t.join(timeout=5)
        events = self.ctrl.drain_events()
        err_msgs = [e for e in events if e.kind == "message" and e.payload.get("is_error")]
        self.assertEqual(len(err_msgs), 1)
        self.assertEqual(self.ctrl.state, STATE_ERROR)

    def test_provider_switch_checks_availability_and_key(self):
        # Missing API key blocks OpenAI switch honestly.
        self.ctrl._provider_factory = lambda name: _FakeProvider(
            name=name, model="gpt-5-mini", available=False, has_api_key=False
        )
        t1 = self.ctrl.switch_provider("openai")
        t1.join(timeout=5)
        self.assertEqual(self.orch.provider.name, "ollama")
        evs = [e for e in self.ctrl.drain_events() if e.kind == "system_message"]
        self.assertTrue(any("OPENAI_API_KEY" in e.payload["text"] for e in evs))

        # Available provider switches cleanly and persists preference.
        self.ctrl._provider_factory = lambda name: _FakeProvider(
            name=name, model="gpt-5-mini", available=True, has_api_key=True
        )
        t2 = self.ctrl.switch_provider("openai")
        t2.join(timeout=5)
        self.assertEqual(self.orch.provider.name, "openai")
        self.assertEqual(load_settings(self.settings_path).provider, "openai")

    def test_clear_conversation_preserves_long_term_memories(self):
        self.orch.conversation.record_user("temp turn")
        self.ctrl.clear_conversation()
        self.assertEqual(self.orch.conversation.message_count(), 0)
        self.assertEqual(len(self.mem.memories), 1)
        events = self.ctrl.drain_events()
        self.assertTrue(any(e.kind == "clear_chat" for e in events))

    def test_mission_refresh_and_actions(self):
        m = self.engine.create(
            "Desktop Mission",
            steps=[
                {"title": "Read check", "skill_name": "ro_check", "input_params": {}},
                {"title": "Destructive op", "skill_name": "dest_op", "input_params": {}, "requires_approval": True},
            ],
            requires_approval=True,
        )
        self.ctrl.refresh_missions().join(timeout=5)
        ev = [e for e in self.ctrl.drain_events() if e.kind == "missions"][-1]
        self.assertEqual(len(ev.payload["missions"]), 1)

        # Start runs read-only step and stops at approval for step 2.
        self.ctrl.run_mission_action("start", mission_id=m["id"]).join(timeout=5)
        self.assertEqual(len(self.ro_skill.calls), 1)
        self.assertEqual(len(self.dest_skill.calls), 0)
        self.assertEqual(self.engine.get(m["id"])["status"], "waiting_for_approval")

        # Approve step 2 and resume.
        self.ctrl.run_mission_action("approve_step", mission_id=m["id"], step_position=2).join(timeout=5)
        self.ctrl.run_mission_action("resume", mission_id=m["id"]).join(timeout=5)
        self.assertEqual(len(self.dest_skill.calls), 1)
        self.assertEqual(self.engine.get(m["id"])["status"], "completed")

    def test_voice_push_to_talk_and_stop(self):
        self.ctrl.set_voice_mode("command")
        self.ctrl.set_voice_output(True)
        self.assertIn("command", self.voice_modes)

        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            t = self.ctrl.start_listening()
            t.join(timeout=5)
            # Wait briefly for spawned chat & tts threads.
            deadline = time.time() + 5
            while time.time() < deadline and not self.spoken:
                time.sleep(0.05)

        self.assertTrue(len(self.spoken) >= 1)
        self.ctrl.stop_listening()
        self.ctrl.stop_speaking()
        self.assertTrue(self.stt_stopped.is_set())
        self.assertTrue(self.tts_stopped.is_set())

    def test_tkinter_app_smoke_construction(self):
        import tkinter as tk
        from desktop.app import AethronDesktopApp, _step_icon
        from desktop.controller import (
            STATE_EXECUTING_MISSION,
            STATE_LISTENING,
            STATE_SPEAKING,
            STATE_THINKING,
            STATE_WAITING_APPROVAL,
        )

        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")

        app = AethronDesktopApp(controller=self.ctrl, root=root)
        root.update_idletasks()

        # Verify all presence-orb states render without error (compact + large).
        for st in (
            STATE_READY,
            STATE_THINKING,
            STATE_LISTENING,
            STATE_SPEAKING,
            STATE_EXECUTING_MISSION,
            STATE_WAITING_APPROVAL,
            STATE_ERROR,
            STATE_UNAVAILABLE,
        ):
            app.orb.set_state(st)
            app.orb.tick()
            app.welcome_core.set_state(st)
            app.welcome_core.tick()
            app.voice_core.set_state(st)
            app.voice_core.tick()

        # Verify soundwave modes.
        for mode in ("idle", "listening", "speaking", "idle"):
            app.soundwave.set_mode(mode)
            app.soundwave.tick()

        # Verify navigation rail switching across all 4 views.
        for view in ("missions", "voice", "settings", "chat"):
            app._select_view(view)
            self.assertEqual(app._active_view, view)

        # Verify welcome -> feed -> welcome transition.
        self.assertFalse(app._has_messages)
        app._append_message("user", "Hello AETHRON", "12:00")
        self.assertTrue(app._has_messages)
        app._clear_chat_display()
        self.assertFalse(app._has_messages)

        # Verify Mission Control Center timeline renders steps cleanly.
        app._render_missions([{
            "id": "m1",
            "title": "Demo Mission",
            "goal_text": "Verify timeline",
            "status": "partial_success",
            "outcome": "partial_success",
            "total_steps": 3,
            "completed": 1,
            "error": "",
            "steps": [
                {"position": 1, "title": "Check", "status": "completed", "verification_outcome": "verified"},
                {"position": 2, "title": "Risky", "status": "failed", "error": "boom"},
                {"position": 3, "title": "Next", "status": "blocked", "blocked_reason": "prereq failed"},
            ],
        }])
        self.assertEqual(len(app.timeline_inner.winfo_children()), 3)

        # Verify live theme switching refreshes surfaces cleanly.
        for theme in ("violet", "emerald", "cyan"):
            app._apply_theme(theme)
            self.assertEqual(app.palette.name, theme)

        # Verify voice_state event updates controls cleanly.
        app._handle_event(
            type("Ev", (), {"kind": "voice_state", "payload": {"listening": True, "speaking": False, "detail": "Listening"}})()
        )
        self.assertEqual(str(app.btn_stop_listen["state"]), "normal")
        self.assertEqual(str(app.btn_listen["state"]), "disabled")

        app._handle_event(
            type("Ev", (), {"kind": "voice_state", "payload": {"listening": False, "speaking": True, "detail": "Speaking"}})()
        )
        self.assertEqual(str(app.btn_stop_speak["state"]), "normal")

        # Verify step icon helper.
        self.assertEqual(_step_icon("completed", "verified"), "✓")
        self.assertEqual(_step_icon("failed"), "✕")
        self.assertEqual(_step_icon("blocked"), "⚠")

        app._poll_events()
        app._on_close()
        self.assertTrue(app._destroyed)

    def test_repeated_voice_cycles_and_test_tts(self):
        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            for _ in range(3):
                t = self.ctrl.start_listening()
                self.assertIsNotNone(t)
                t.join(timeout=5)
                self.assertFalse(self.ctrl.is_listening)
                # Wait for the spawned chat turn to finish before the next push-to-talk.
                deadline = time.time() + 5
                while time.time() < deadline and self.ctrl.is_thinking:
                    time.sleep(0.02)
            t_tts = self.ctrl.test_voice_output()
            self.assertIsNotNone(t_tts)
            t_tts.join(timeout=5)
            self.assertFalse(self.ctrl.is_speaking)
        self.assertTrue(any("voice output is online" in s.lower() for s in self.spoken))


if __name__ == "__main__":
    unittest.main()
