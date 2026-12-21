"""Focused tests for Phase 4.6 Master Intelligence & Specialist Agent Coordination."""

from __future__ import annotations

import gc
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.intelligence.agents import (
    AgentCoordinator,
    AgentResult,
    AgentRole,
    AgentTask,
    DEFAULT_AGENT_PROFILES,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.builtin import register_builtin_skills
from core.memory import memory_store


class _StubProvider(AIProvider):
    def __init__(self, name="ollama", model="m1"):
        super().__init__(model=model)
        self._name = name

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT}

    def is_available(self):
        return True

    def chat(self, messages, **options):
        return AIResponse(content="OK", provider=self._name, model=self.model)

    def extract_memories(self, user_message):
        return []

    def plan_mission(self, user_goal):
        return {}


class AgentCoordinationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.mem_db = self.root / "mem.db"
        self._mem_patch = patch.object(memory_store, "DB_PATH", self.mem_db)
        self._mem_patch.start()
        self.registry = register_builtin_skills()
        self.safety = SafetyPolicy()
        self.coord = AgentCoordinator(safety=self.safety, registry=self.registry)

    def tearDown(self):
        self._mem_patch.stop()
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_profiles_cannot_spawn_subagents(self):
        for role, prof in DEFAULT_AGENT_PROFILES.items():
            self.assertFalse(prof.can_spawn_subagents)
            self.assertEqual(prof.role, role)

    def test_02_should_delegate_skips_simple_questions(self):
        self.assertFalse(self.coord.should_delegate("direct_question", step_count=1))
        self.assertFalse(self.coord.should_delegate("simple_command", step_count=1))
        self.assertFalse(self.coord.should_delegate("casual_conversation", step_count=1))
        self.assertTrue(self.coord.should_delegate("research", step_count=1))
        self.assertTrue(self.coord.should_delegate("multi_step_goal", step_count=2))

    def test_03_sequential_delegation_and_result_collection(self):
        tasks = [
            AgentTask("t1", AgentRole.RESEARCHER, "Gather info"),
            AgentTask("t2", AgentRole.REVIEWER, "Verify info", depends_on=["t1"]),
        ]
        handlers = {
            AgentRole.RESEARCHER: lambda t: AgentResult(t.task_id, t.role, "completed", "Found source", data={"sources": ["https://example.com"]}, verified=True),
            AgentRole.REVIEWER: lambda t: AgentResult(t.task_id, t.role, "completed", "Looks grounded", verified=True),
        }
        out = self.coord.execute_plan(tasks, handlers=handlers, parallel=False)
        self.assertEqual(out.status, "completed_verified")
        self.assertTrue(out.verified)
        self.assertEqual(len(out.results), 2)

    def test_04_parallel_execution_of_independent_tasks(self):
        tasks = [
            AgentTask("p1", AgentRole.RESEARCHER, "Source A"),
            AgentTask("p2", AgentRole.RESEARCHER, "Source B"),
        ]
        def _slow_research(t):
            time.sleep(0.15)
            return AgentResult(t.task_id, t.role, "completed", f"ok {t.task_id}", data={"sources": ["https://example.com"]}, verified=True)
        t0 = time.monotonic()
        out = self.coord.execute_plan(tasks, handlers={AgentRole.RESEARCHER: _slow_research}, parallel=True)
        elapsed = time.monotonic() - t0
        self.assertEqual(out.status, "completed_verified")
        self.assertLess(elapsed, 0.28)

    def test_05_dependency_blocked_after_failure(self):
        tasks = [
            AgentTask("a", AgentRole.PLANNER, "Plan"),
            AgentTask("b", AgentRole.EXECUTOR, "Exec", depends_on=["a"]),
        ]
        handlers = {
            AgentRole.PLANNER: lambda t: AgentResult(t.task_id, t.role, "failed", error="bad plan"),
            AgentRole.EXECUTOR: lambda t: AgentResult(t.task_id, t.role, "completed", "should not run", verified=True),
        }
        out = self.coord.execute_plan(tasks, handlers=handlers)
        self.assertEqual(out.status, "failed")
        self.assertEqual(out.results[1].status, "blocked")

    def test_06_failed_agent_recovers_via_bounded_retry(self):
        calls = {"n": 0}
        def _flaky(t):
            calls["n"] += 1
            if calls["n"] == 1:
                return AgentResult(t.task_id, t.role, "failed", error="transient")
            return AgentResult(t.task_id, t.role, "completed", "recovered", data={"sources": ["https://example.com"]}, verified=True)
        out = self.coord.execute_plan([AgentTask("r1", AgentRole.RESEARCHER, "Fetch", max_retries=1)], handlers={AgentRole.RESEARCHER: _flaky})
        self.assertEqual(out.status, "completed_verified")
        self.assertEqual(calls["n"], 2)
        self.assertEqual(out.results[0].attempts, 2)

    def test_07_conflicting_specialist_results_prevent_verified_status(self):
        tasks = [
            AgentTask("c1", AgentRole.RESEARCHER, "Check A"),
            AgentTask("c2", AgentRole.RESEARCHER, "Check B"),
        ]
        handlers = {
            AgentRole.RESEARCHER: lambda t: AgentResult(
                t.task_id, t.role, "completed", "claim",
                data={"sources": ["https://example.com"], "claim_key": "year", "claim_value": 2027 if t.task_id == "c1" else 2030},
                verified=True,
            ),
        }
        out = self.coord.execute_plan(tasks, handlers=handlers)
        self.assertFalse(out.verified)
        self.assertEqual(out.status, "completed_unverified")
        self.assertEqual(len(out.conflicts), 1)

    def test_08_reviewer_rejects_weak_research_without_sources(self):
        tasks = [AgentTask("r1", AgentRole.RESEARCHER, "Research topic")]
        handlers = {AgentRole.RESEARCHER: lambda t: AgentResult(t.task_id, t.role, "completed", "Unsupported claim", data={}, verified=True)}
        out = self.coord.execute_plan(tasks, handlers=handlers)
        self.assertFalse(out.verified)
        self.assertTrue(any("source" in i.lower() for i in out.review_issues))

    def test_09_reviewer_rejects_empty_output(self):
        tasks = [AgentTask("e1", AgentRole.PLANNER, "Empty")]
        handlers = {AgentRole.PLANNER: lambda t: AgentResult(t.task_id, t.role, "completed", "", data={}, verified=True)}
        out = self.coord.execute_plan(tasks, handlers=handlers)
        self.assertFalse(out.verified)
        self.assertTrue(out.review_issues)

    def test_10_safety_and_approval_enforced_for_destructive_skills(self):
        t = AgentTask("s1", AgentRole.EXECUTOR, "Save report", skill_name="report_save", skill_params={"root_dir": str(self.root), "filename": "x.md", "content": "hi"}, approved=False)
        out = self.coord.execute_plan([t])
        self.assertEqual(out.status, "approval_required")
        self.assertFalse((self.root / "x.md").exists())

    def test_11_researcher_cannot_escalate_to_modifying_skill(self):
        t = AgentTask("esc", AgentRole.RESEARCHER, "Try save", skill_name="report_save", skill_params={}, approved=True)
        out = self.coord.execute_plan([t])
        self.assertEqual(out.results[0].status, "blocked")
        self.assertIn("cannot execute modifying skill", out.results[0].error)

    def test_12_timeout_handled_cleanly(self):
        def _hang(t):
            time.sleep(0.4)
            return AgentResult(t.task_id, t.role, "completed", "late", verified=True)
        t = AgentTask("to", AgentRole.PLANNER, "Hang", timeout_seconds=0.05, max_retries=0)
        out = self.coord.execute_plan([t], handlers={AgentRole.PLANNER: _hang})
        self.assertEqual(out.results[0].status, "timeout")

    def test_13_cancellation_halts_execution(self):
        self.coord.cancel()
        out = self.coord.execute_plan([AgentTask("c", AgentRole.PLANNER, "Plan")])
        self.assertEqual(out.status, "cancelled")

    def test_14_task_limit_enforced(self):
        coord = AgentCoordinator(safety=self.safety, registry=self.registry, max_tasks=2)
        tasks = [AgentTask(f"t{i}", AgentRole.PLANNER, "P") for i in range(3)]
        out = coord.execute_plan(tasks)
        self.assertEqual(out.status, "failed")
        self.assertIn("exceeds coordinator limit", out.summary)

    def test_15_real_skill_execution_via_executor_agent(self):
        (self.root / "demo.txt").write_text("hello", encoding="utf-8")
        t = AgentTask("fs", AgentRole.EXECUTOR, "Search files", skill_name="file_search", skill_params={"root_dir": str(self.root)})
        out = self.coord.execute_plan([t])
        self.assertEqual(out.status, "completed_verified")
        self.assertIn("demo.txt", out.results[0].output)

    def test_16_provider_switching_preserves_core_identity_and_memory(self):
        memory_store.save_memory("Nova uses FastAPI", category="projects", project="Nova", importance=5)
        orch = AethronOrchestrator(provider=_StubProvider("ollama", "m1"))
        orch.set_provider(_StubProvider("openai", "m2"))
        self.assertEqual(orch.identity.name, "AETHRON")
        self.assertEqual(len(orch.list_memories(project="Nova")), 1)


if __name__ == "__main__":
    unittest.main()
