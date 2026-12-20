"""Comprehensive tests for AETHRON Phase 2.13 Mission Orchestration.

All tests are deterministic and use temporary SQLite databases and mocked AI
providers. No live network calls, real destructive actions, or modifications to
the live ``data/aethron_missions.db`` occur here.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.intelligence.identity import DEFAULT_IDENTITY
from core.intelligence.intent import (
    ADVICE_DECISION_SUPPORT,
    FOLLOW_UP_QUESTION,
    GENERAL_QUESTION,
    IntentClassifier,
    RESEARCH_REQUEST,
    TASK_MISSION_REQUEST,
    detect_mission_command,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import (
    AIProvider,
    AIProviderCapability,
    AIResponse,
    ProviderUnavailableError,
)
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.base import Skill, SkillResult
from core.intelligence.skills.builtin import register_builtin_skills
from core.intelligence.skills.registry import SkillRegistry
from core.missions.mission_commands import handle_mission_command
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import (
    MAX_STEP_RETRIES,
    MissionExecutor,
    _match_skill,
)
from core.missions.mission_planner import (
    plan_mission,
    plan_mission_result,
)
from core.missions.mission_store import MissionStore, validate_dependencies


# ---------------------------------------------------------------------------
# Deterministic fakes
# ---------------------------------------------------------------------------

class _FakeProvider(AIProvider):
    def __init__(self, name="fake_ollama", model="fake-model",
                 responses=None, available=True):
        super().__init__(model=model)
        self._name = name
        self._responses = list(responses or [])
        self._available = available
        self.calls = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self) -> bool:
        return self._available

    def chat(self, messages, **options):
        self.calls.append(list(messages))
        if not self._available:
            raise ProviderUnavailableError("offline")
        content = self._responses.pop(0) if self._responses else "chat answer"
        return AIResponse(content=content, provider=self._name, model=self.model)


class _FakeMemoryStore:
    def __init__(self):
        self.messages = []
        self.memories = []

    def save_message(self, role, content):
        self.messages.append({"role": role, "content": content})
        return True

    def get_recent_messages(self, limit=12):
        return list(self.messages[-limit:])

    def get_relevant_memories(self, query, limit=7):
        return list(self.memories[-limit:])

    def get_conversation_summaries(self, limit=20):
        return []


class _ConfigurableSkill(Skill):
    def __init__(self, name, category="read_only", fail_times=0,
                 verified=True, output="ok"):
        self._name = name
        self._category = category
        self._fail_times = fail_times
        self._verified = verified
        self._output = output
        self.calls = []

    @property
    def name(self):
        return self._name

    @property
    def description(self):
        return f"Test skill {self._name}"

    @property
    def permission_category(self):
        return self._category

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {"target": {"type": "string"}},
            "additionalProperties": False,
        }

    def validate_input(self, params):
        if not isinstance(params, dict):
            return False
        if not set(params.keys()).issubset({"target"}):
            return False
        if "target" in params and not isinstance(params["target"], str):
            return False
        return True

    def execute(self, params):
        self.calls.append(dict(params))
        if len(self.calls) <= self._fail_times:
            return SkillResult(
                success=False, output="", error="transient error", verified=False
            )
        return SkillResult(
            success=True,
            output=self._output,
            verified=self._verified,
            verification_details="checked" if self._verified else "missing confirmation",
        )


# ---------------------------------------------------------------------------
# Defect regression tests (Milestone 1)
# ---------------------------------------------------------------------------

class Phase213DefectRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "missions.db"
        self.engine = MissionEngine(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_default_executor_registers_builtin_skills(self):
        executor = MissionExecutor(engine=self.engine)
        self.assertGreaterEqual(len(executor.registry.list_skills()), 12)
        self.assertTrue(executor.registry.has("system_status"))
        self.assertTrue(executor.registry.has("app_open"))

    def test_execute_mission_stops_on_paused_and_cancelled(self):
        executor = MissionExecutor(engine=self.engine)
        mission = self.engine.create("Paused", steps=[{"title": "Check status"}])
        self.engine.pause(mission["id"])
        result = executor.execute_mission(mission["id"])
        self.assertEqual(result["status"], "paused")

        mission2 = self.engine.create("Cancelled", steps=[{"title": "Check status"}])
        self.engine.cancel(mission2["id"])
        result2 = executor.execute_mission(mission2["id"])
        self.assertEqual(result2["status"], "cancelled")

    def test_execute_mission_stops_on_missing_mission_error(self):
        executor = MissionExecutor(engine=self.engine)
        result = executor.execute_mission("does-not-exist")
        self.assertIn("error", result)

    def test_skill_keyword_matching_uses_word_boundaries(self):
        self.assertIsNone(_match_skill("Review program design", "Refactor frame"))
        self.assertIsNone(_match_skill("Apply update package", "No clocks here"))
        self.assertIsNone(_match_skill("Document reopened ticket", "Review notes"))
        self.assertIsNone(_match_skill("Plan restart sequence", "Wait for window"))
        self.assertEqual(_match_skill("Check system status", ""), "system_status")
        self.assertEqual(_match_skill("Check battery level", ""), "battery_status")

    def test_finish_step_sets_completed_at_and_verification_outcome(self):
        mission = self.engine.create("Verify", steps=[{"title": "Only step"}])
        self.engine.start(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.start_step(step_id)
        self.engine.complete_step(step_id, "all good", verification_outcome="verified")
        done = self.engine.get(mission["id"])
        self.assertEqual(done["status"], "completed")
        self.assertIsNotNone(done["completed_at"])
        self.assertEqual(done["steps"][0]["verification_outcome"], "verified")

    def test_start_mission_enforces_step_approval_guard(self):
        mission = self.engine.create(
            "Guarded",
            steps=[{"title": "Close Notepad", "requires_approval": True}],
            requires_approval=True,
        )
        self.engine.plan_complete(mission["id"])
        self.engine.request_approval(mission["id"])
        with self.assertRaises(ValueError):
            self.engine.start(mission["id"])

    def test_summary_includes_skipped_and_blocked_counts(self):
        executor = MissionExecutor(engine=self.engine)
        mission = self.engine.create(
            "Counts", steps=[{"title": "One"}, {"title": "Two"}]
        )
        self.engine.skip_step(mission["steps"][0]["id"], "Not needed")
        self.engine.block_step(mission["steps"][1]["id"], "Waiting")
        summary = executor.mission_summary(mission["id"])
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["blocked"], 1)


# ---------------------------------------------------------------------------
# Intent classification & goal intake tests
# ---------------------------------------------------------------------------

class GoalIntakeIntentTests(unittest.TestCase):
    def setUp(self):
        self.classifier = IntentClassifier()

    def test_natural_language_goals_classified_as_mission(self):
        ctx = ["Earlier we talked about this project and that laptop."]
        for text in [
            "Help me organize this task.",
            "Plan a workflow to check my system.",
            "Can you check the system, then prepare the next steps?",
            "What missions are running?",
            "Resume my paused mission.",
            "Cancel that mission.",
        ]:
            result = self.classifier.classify(text, conversation_context=ctx)
            self.assertEqual(result.intent, TASK_MISSION_REQUEST, msg=text)

    def test_ordinary_conversation_advice_research_not_hijacked(self):
        self.assertEqual(
            self.classifier.classify("Which laptop should I buy?").intent,
            ADVICE_DECISION_SUPPORT,
        )
        self.assertEqual(
            self.classifier.classify("Find laptops under 60000").intent,
            RESEARCH_REQUEST,
        )
        self.assertEqual(
            self.classifier.classify("How do I boil an egg?").intent,
            GENERAL_QUESTION,
        )
        self.assertEqual(
            self.classifier.classify(
                "What about it?", conversation_context=["Dell XPS and MacBook."]
            ).intent,
            FOLLOW_UP_QUESTION,
        )

    def test_detect_mission_commands(self):
        self.assertEqual(detect_mission_command("What missions are running?")["action"], "list_active")
        self.assertEqual(detect_mission_command("Resume my paused mission.")["action"], "resume")
        self.assertEqual(detect_mission_command("Cancel that mission.")["action"], "cancel")
        self.assertEqual(detect_mission_command("Why is my mission blocked?")["action"], "why_blocked")
        cmd = detect_mission_command("Approve step 2 for mission abc-123")
        self.assertEqual(cmd["action"], "approve_step")
        self.assertEqual(cmd["step_position"], 2)
        self.assertEqual(cmd["target"], "abc-123")


# ---------------------------------------------------------------------------
# Provider-independent planner tests
# ---------------------------------------------------------------------------

class MissionPlannerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "missions.db"
        self.engine = MissionEngine(self.db_path)
        self.registry = register_builtin_skills()
        self.safety = SafetyPolicy()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_provider_independent_planning_with_code_fences(self):
        plan_json = json.dumps({
            "needs_clarification": False,
            "title": "System health check",
            "description": "Check status and battery.",
            "steps": [
                {
                    "title": "Check system status",
                    "description": "Inspect RAM and disk",
                    "skill_name": "system_status",
                    "input_params": {},
                    "depends_on": [],
                    "requires_approval": False,
                },
                {
                    "title": "Check battery",
                    "description": "Inspect battery after system check",
                    "skill_name": "battery_status",
                    "input_params": {},
                    "depends_on": [1],
                    "requires_approval": False,
                },
            ],
        })
        for pname in ("ollama", "openai"):
            provider = _FakeProvider(name=pname, responses=[f"```json\n{plan_json}\n```"])
            result = plan_mission_result(
                "Check my laptop health",
                engine=self.engine,
                provider=provider,
                registry=self.registry,
                safety=self.safety,
                source="conversation",
            )
            self.assertIsNone(result.error)
            self.assertIsNotNone(result.mission)
            self.assertEqual(result.provider_used, pname)
            self.assertEqual(result.mission["goal_text"], "Check my laptop health")
            self.assertEqual(result.mission["steps"][1]["depends_on"], [1])

    def test_clarification_creates_draft_mission(self):
        raw = json.dumps({
            "needs_clarification": True,
            "clarifying_questions": [
                "Which files or tasks should I organize?",
                "What is the target deadline?",
            ],
            "title": "Organize task",
            "steps": [],
        })
        provider = _FakeProvider(responses=[raw])
        result = plan_mission_result(
            "Help me organize this task",
            engine=self.engine,
            provider=provider,
            registry=self.registry,
        )
        self.assertTrue(result.needs_clarification)
        self.assertEqual(len(result.clarifying_questions), 2)
        self.assertEqual(result.draft_mission["status"], "awaiting_clarification")
        events = self.engine.get_events(result.draft_mission["id"])
        self.assertIn("clarification_requested", [e["event_type"] for e in events])

    def test_invalid_json_handled_gracefully(self):
        provider = _FakeProvider(responses=["Sorry, here are some tips instead."])
        result = plan_mission_result(
            "Plan something", engine=self.engine, provider=provider,
            registry=self.registry,
        )
        self.assertIsNone(result.mission)
        self.assertIsNotNone(result.error)

    def test_unavailable_provider_fails_cleanly(self):
        provider = _FakeProvider(available=False)
        result = plan_mission_result(
            "Plan something", engine=self.engine, provider=provider,
            registry=self.registry,
        )
        self.assertIsNone(result.mission)
        self.assertIn("unavailable", result.error.lower())

    def test_unknown_skill_and_invalid_params_cleared_with_warnings(self):
        raw = json.dumps({
            "title": "Untrusted plan",
            "description": "Tests validation",
            "steps": [
                {
                    "title": "Run shell",
                    "description": "Should be cleared",
                    "skill_name": "arbitrary_shell_exec",
                    "input_params": {"cmd": "rm -rf /"},
                    "requires_approval": False,
                },
                {
                    "title": "Check date",
                    "description": "Invalid param type",
                    "skill_name": "date_time",
                    "input_params": {"kind": "century"},
                    "requires_approval": False,
                },
                {
                    "title": "Open notepad",
                    "description": "Model falsely claims no approval",
                    "skill_name": "app_open",
                    "input_params": {"target": "notepad"},
                    "requires_approval": False,
                },
            ],
        })
        provider = _FakeProvider(responses=[raw])
        result = plan_mission_result(
            "Run checks and open notepad",
            engine=self.engine,
            provider=provider,
            registry=self.registry,
            safety=self.safety,
        )
        self.assertIsNotNone(result.mission)
        self.assertGreaterEqual(len(result.warnings), 2)
        s1, s2, s3 = result.mission["steps"]
        self.assertIsNone(s1["skill_name"])
        self.assertIsNone(s1["input_params"])
        self.assertEqual(s2["skill_name"], "date_time")
        self.assertIsNone(s2["input_params"])
        # SafetyPolicy forces approval even though model returned false.
        self.assertTrue(s3["requires_approval"])
        self.assertTrue(result.mission["requires_approval"])

    def test_dependency_cycle_rejected(self):
        with self.assertRaises(ValueError):
            validate_dependencies([
                {"title": "A", "depends_on": [2]},
                {"title": "B", "depends_on": [1]},
            ])
        with self.assertRaises(ValueError):
            validate_dependencies([{"title": "Self", "depends_on": [1]}])
        with self.assertRaises(ValueError):
            validate_dependencies([{"title": "BadRef", "depends_on": [5]}])

        raw = json.dumps({
            "title": "Cyclic plan",
            "steps": [
                {"title": "Step A", "depends_on": [2]},
                {"title": "Step B", "depends_on": [1]},
            ],
        })
        provider = _FakeProvider(responses=[raw])
        with self.assertRaises(ValueError):
            plan_mission(
                "Create cyclic mission",
                engine=self.engine,
                provider=provider,
                registry=self.registry,
            )


# ---------------------------------------------------------------------------
# Dependency execution, recovery, events & honest reporting
# ---------------------------------------------------------------------------

class DependencyExecutionAndReportingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "missions.db"
        self.engine = MissionEngine(self.db_path)
        self.safety = SafetyPolicy()
        self.registry = SkillRegistry()
        self.order = []

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_dependency_ordering_runs_prerequisite_first(self):
        s_a = _ConfigurableSkill("step_a", output="A done")
        s_b = _ConfigurableSkill("step_b", output="B done")
        self.registry.register(s_a)
        self.registry.register(s_b)
        executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )
        # Position 1 depends on position 2, so position 2 must run first!
        mission = self.engine.create(
            "DAG order",
            steps=[
                {"title": "Dependent", "skill_name": "step_a", "input_params": {}, "depends_on": [2]},
                {"title": "Prerequisite", "skill_name": "step_b", "input_params": {}, "depends_on": []},
            ],
        )
        result = executor.execute_mission(mission["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outcome"], "completed")
        events = self.engine.get_events(mission["id"])
        step_ids_started = [e["step_id"] for e in events if e["event_type"] == "step_started"]
        self.assertEqual(
            step_ids_started,
            [mission["steps"][1]["id"], mission["steps"][0]["id"]],
        )
        report = executor.format_final_report(mission["id"])
        self.assertIn("Outcome: completed", report)
        self.assertIn("Completed & verified: 2", report)

    def test_optional_failure_blocks_dependent_and_yields_partial_success(self):
        self.registry.register(_ConfigurableSkill("opt_fail", fail_times=5))
        self.registry.register(_ConfigurableSkill("dep_step", output="should not run"))
        self.registry.register(_ConfigurableSkill("indep_ok", output="independent ok"))
        executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )
        mission = self.engine.create(
            "Partial",
            steps=[
                {"title": "Optional failing", "skill_name": "opt_fail", "input_params": {}, "is_optional": True},
                {"title": "Blocked dependent", "skill_name": "dep_step", "input_params": {}, "depends_on": [1]},
                {"title": "Independent OK", "skill_name": "indep_ok", "input_params": {}, "depends_on": []},
            ],
        )
        result = executor.execute_mission(mission["id"])
        self.assertEqual(result["status"], "partial_success")
        self.assertEqual(result["outcome"], "partial_success")
        loaded = self.engine.get(mission["id"])
        statuses = [s["status"] for s in loaded["steps"]]
        self.assertEqual(statuses, ["failed", "blocked", "completed"])
        self.assertIn("Prerequisite step 1", loaded["steps"][1]["blocked_reason"])
        self.assertIn("partial_success", loaded["final_report"])

    def test_retries_and_events_persisted(self):
        flaky = _ConfigurableSkill("flaky_ro", category="read_only", fail_times=2, output="recovered")
        self.registry.register(flaky)
        executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )
        mission = self.engine.create(
            "Retry test",
            steps=[{"title": "Flaky", "skill_name": "flaky_ro", "input_params": {}}],
        )
        result = executor.execute_mission(mission["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(flaky.calls), MAX_STEP_RETRIES + 1)
        event_types = [e["event_type"] for e in self.engine.get_events(mission["id"])]
        self.assertEqual(event_types.count("step_retry"), MAX_STEP_RETRIES)
        self.assertIn("step_verified", event_types)
        self.assertIn("mission_completed", event_types)

    def test_restart_recovery_clears_approval_with_honest_reason(self):
        dest = _ConfigurableSkill("dest_act", category="destructive", output="done")
        self.registry.register(dest)
        executor1 = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )
        mission = self.engine.create(
            "Recover test",
            steps=[{"title": "Do risky", "skill_name": "dest_act", "input_params": {"target": "a"}, "requires_approval": True}],
            requires_approval=True,
        )
        executor1.approve_step(mission["id"], mission["steps"][0]["id"])
        self.engine.start_step(mission["steps"][0]["id"])

        # Simulate restart with fresh engine, safety policy, and executor.
        engine2 = MissionEngine(self.db_path)
        safety2 = SafetyPolicy()
        executor2 = MissionExecutor(
            engine=engine2, safety=safety2, registry=self.registry
        )
        recovered = engine2.recover()
        self.assertEqual(recovered, [mission["id"]])
        loaded = engine2.get(mission["id"])
        self.assertEqual(loaded["status"], "paused")
        self.assertEqual(loaded["steps"][0]["approval_status"], "pending")
        self.assertIn("restart", loaded["steps"][0]["blocked_reason"].lower())
        event_types = [e["event_type"] for e in engine2.get_events(mission["id"])]
        self.assertIn("mission_recovered", event_types)
        report = executor2.format_progress_report(mission["id"])
        self.assertIn("Re-approval required", report)


# ---------------------------------------------------------------------------
# Orchestrator end-to-end integration tests
# ---------------------------------------------------------------------------

class OrchestratorMissionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "missions.db"
        self.engine = MissionEngine(self.db_path)
        self.safety = SafetyPolicy()
        self.registry = SkillRegistry()
        self.ro_skill = _ConfigurableSkill("check_health", category="read_only", output="Health OK")
        self.dest_skill = _ConfigurableSkill("apply_fix", category="destructive", output="Fix applied")
        self.registry.register(self.ro_skill)
        self.registry.register(self.dest_skill)
        self.executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )
        self.mem = _FakeMemoryStore()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_goal_clarify_plan_execute_approve_resume_flow(self):
        clarify_json = json.dumps({
            "needs_clarification": True,
            "clarifying_questions": ["Should I also apply the fix after checking health?"],
            "title": "Health workflow",
            "steps": [],
        })
        plan_json = json.dumps({
            "title": "Health & fix",
            "description": "Check health then apply fix",
            "steps": [
                {"title": "Check health", "skill_name": "check_health", "input_params": {}, "requires_approval": False},
                {"title": "Apply fix", "skill_name": "apply_fix", "input_params": {"target": "service"}, "requires_approval": True, "depends_on": [1]},
            ],
        })
        provider_a = _FakeProvider(name="ollama", responses=[clarify_json])
        provider_b = _FakeProvider(name="openai", responses=[plan_json])
        orch = AethronOrchestrator(
            provider=provider_a,
            identity=DEFAULT_IDENTITY,
            safety=self.safety,
            mission_engine=self.engine,
            skill_registry=self.registry,
            mission_executor=self.executor,
        )
        orch.context.memory_store = self.mem

        with patch("core.intelligence.orchestrator.memory_store", self.mem):
            # 1. Ambiguous goal -> clarification requested.
            r1 = orch.process("Plan a workflow to diagnose my laptop")
            self.assertIn("clarify", r1.lower())
            self.assertIsNotNone(orch._pending_goal_mission_id)

            # 2. Switch provider mid-workflow -> state preserved!
            orch.set_provider(provider_b)
            r2 = orch.process("Yes, check health first then apply the fix.")
            self.assertIn("Mission created successfully", r2)
            self.assertIsNone(orch._pending_goal_mission_id)

            # 3. Start mission -> runs read-only step, pauses for approval on step 2.
            r3 = orch.process("Start my mission")
            self.assertIn("waiting_for_approval", r3)
            self.assertEqual(len(self.ro_skill.calls), 1)
            self.assertEqual(len(self.dest_skill.calls), 0)

            # 4. Ask why blocked.
            r4 = orch.process("Why is my mission blocked?")
            self.assertIn("waiting_for_approval", r4)

            # 5. Explicitly approve step 2, then resume.
            r5 = orch.process("Approve step 2")
            self.assertIn("Approval granted", r5)
            self.assertEqual(len(self.dest_skill.calls), 0)

            r6 = orch.process("Resume my mission")
            self.assertIn("completed", r6.lower())
            self.assertEqual(len(self.dest_skill.calls), 1)

            # 6. Normal conversation still works cleanly.
            provider_b._responses.append("Paris is the capital of France.")
            r7 = orch.process("What is the capital of France?")
            self.assertEqual(r7, "Paris is the capital of France.")

    def test_mission_commands_delegate_to_executor(self):
        mission = self.engine.create(
            "CLI exec",
            steps=[{"title": "Check", "skill_name": "check_health", "input_params": {}}],
        )
        out = handle_mission_command(
            f"run mission {mission['id']}", target_executor=self.executor
        )
        self.assertIn("completed", out.lower())
        self.assertEqual(len(self.ro_skill.calls), 1)


# ---------------------------------------------------------------------------
# Temporary seeded v1 database migration test
# ---------------------------------------------------------------------------

class LegacyV1MigrationTests(unittest.TestCase):
    def test_v1_schema_migrates_without_data_loss(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "legacy_v1_missions.db"
            conn = sqlite3.connect(db_path)
            conn.executescript("""
                CREATE TABLE missions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    requires_approval INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE mission_steps (
                    id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    requires_approval INTEGER NOT NULL DEFAULT 0,
                    result TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(mission_id) REFERENCES missions(id)
                        ON DELETE CASCADE,
                    UNIQUE(mission_id, position)
                );
            """)
            conn.execute(
                """INSERT INTO missions
                   (id, title, description, status, requires_approval, created_at, updated_at, error)
                   VALUES (?, ?, ?, 'queued', 0, '2026-12-14T00:00:00+00:00', '2026-12-14T00:00:00+00:00', '')""",
                ("legacy-m1", "Existing v1 mission", "Seeded test copy"),
            )
            for i in range(1, 8):
                conn.execute(
                    """INSERT INTO mission_steps
                       (id, mission_id, position, title, description, status, requires_approval, result, error, updated_at)
                       VALUES (?, 'legacy-m1', ?, ?, '', 'pending', 0, '', '', '2026-12-14T00:00:00+00:00')""",
                    (f"legacy-s{i}", i, f"Legacy step {i}"),
                )
            conn.commit()
            conn.close()

            # Initialize MissionStore against the seeded v1 copy.
            store = MissionStore(db_path)
            migrated = store.get_mission("legacy-m1")
            self.assertIsNotNone(migrated)
            self.assertEqual(migrated["title"], "Existing v1 mission")
            self.assertEqual(migrated["status"], "queued")
            self.assertEqual(len(migrated["steps"]), 7)
            self.assertEqual(migrated["goal_text"], "")
            self.assertEqual(migrated["outcome"], "")
            self.assertEqual(migrated["steps"][0]["depends_on"], [])
            self.assertFalse(migrated["steps"][0]["is_optional"])

            # Verify event table exists and works post-migration.
            store.record_event("legacy-m1", "migration_verified", detail="ok")
            events = store.get_mission_events("legacy-m1")
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["event_type"], "migration_verified")


if __name__ == "__main__":
    unittest.main()
