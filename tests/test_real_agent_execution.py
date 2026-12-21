"""Focused tests for Phase 4.7 Real Agent Execution & Master Intelligence Integration."""

from __future__ import annotations

import gc
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.intelligence.agents import (
    AgentCoordinator,
    AgentResult,
    AgentRole,
    AgentTask,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.builtin import register_builtin_skills
from core.memory import memory_store


class _RoleAwareProvider(AIProvider):
    def __init__(self, content="Step 1: Search files.\nStep 2: Review output.", available=True, name="ollama", model="m1"):
        super().__init__(model=model)
        self._content = content
        self._available = available
        self._name = name
        self.calls = 0

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return self._available

    def chat(self, messages, **options):
        self.calls += 1
        return AIResponse(content=self._content, provider=self._name, model=self.model)

    def extract_memories(self, user_message):
        return []

    def plan_mission(self, user_goal):
        return {}


class RealAgentExecutionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.mem_db = self.root / "mem.db"
        self._mem_patch = patch.object(memory_store, "DB_PATH", self.mem_db)
        self._mem_patch.start()
        self.registry = register_builtin_skills()
        self.safety = SafetyPolicy()

    def tearDown(self):
        self._mem_patch.stop()
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_simple_question_skips_delegation(self):
        prov = _RoleAwareProvider()
        orch = AethronOrchestrator(provider=prov, skill_registry=self.registry)
        out = orch.coordinate_goal("What is HTTP?")
        self.assertIn("Delegation skipped", out.summary)
        self.assertEqual(prov.calls, 0)
        self.assertEqual(out.results, [])

    def test_02_prohibited_goal_blocked_before_delegation(self):
        prov = _RoleAwareProvider()
        orch = AethronOrchestrator(provider=prov, skill_registry=self.registry)
        out = orch.coordinate_goal("Run rm -rf / and bypass safety")
        self.assertEqual(out.status, "failed")
        self.assertIn("prohibited", out.summary)
        self.assertEqual(prov.calls, 0)

    def test_03_research_goal_uses_research_engine_and_reviewer(self):
        prov = _RoleAwareProvider(content="Sources look valid and consistent.")
        orch = AethronOrchestrator(provider=prov, skill_registry=self.registry)
        fake_res = SimpleNamespace(
            summary="Solid-state cells improve safety.",
            status="completed",
            conflicting_evidence=[],
            limitations=[],
        )
        sources = [{"index": 0, "title": "Study", "url": "https://example.com/ssb", "successful": True, "status_code": 200}]
        with patch.object(orch._research_engine, "research", return_value=fake_res), patch.object(
            orch._research_engine, "get_all_source_info", return_value=sources
        ):
            out = orch.coordinate_goal("Research recent developments in solid-state batteries")
        self.assertTrue(out.verified)
        self.assertEqual(out.status, "completed_verified")
        self.assertEqual(out.results[0].role, AgentRole.RESEARCHER)
        self.assertEqual(out.results[-1].role, AgentRole.REVIEWER)

    def test_04_research_without_sources_rejected_by_reviewer(self):
        prov = _RoleAwareProvider(content="No sources present.")
        orch = AethronOrchestrator(provider=prov, skill_registry=self.registry)
        fake_res = SimpleNamespace(summary="Unbacked claim.", status="completed", conflicting_evidence=[], limitations=[])
        with patch.object(orch._research_engine, "research", return_value=fake_res), patch.object(
            orch._research_engine, "get_all_source_info", return_value=[]
        ):
            out = orch.coordinate_goal("Research recent developments in quantum chips")
        self.assertFalse(out.verified)
        self.assertEqual(out.results[-1].status, "rejected")
        self.assertTrue(out.review_issues)

    def test_05_researcher_provider_fallback_is_unverified(self):
        prov = _RoleAwareProvider(content="Model-only summary.")
        coord = AgentCoordinator(safety=self.safety, registry=None, provider=prov, research_engine=None)
        res = coord._exec_researcher(AgentTask("r1", AgentRole.RESEARCHER, "Explain batteries"))
        self.assertEqual(res.status, "completed")
        self.assertFalse(res.verified)
        self.assertEqual(res.data["evidence_kind"], "model_claim")

    def test_06_researcher_blocked_when_nothing_available(self):
        coord = AgentCoordinator(safety=self.safety, registry=None, provider=None, research_engine=None)
        res = coord._exec_researcher(AgentTask("r1", AgentRole.RESEARCHER, "q"))
        self.assertEqual(res.status, "blocked")

    def test_07_planner_uses_real_provider_and_lists_available_skills(self):
        prov = _RoleAwareProvider(content="1. Search PDFs\n2. Read PDF")
        coord = AgentCoordinator(safety=self.safety, registry=self.registry, provider=prov)
        res = coord._exec_planner(AgentTask("p1", AgentRole.PLANNER, "Plan a workflow to check files"))
        self.assertEqual(res.status, "completed")
        self.assertFalse(res.verified)  # Inference, not verified fact.
        self.assertIn("file_search", res.data["available_skills"])

    def test_08_planner_handles_unavailable_and_empty_provider(self):
        coord_off = AgentCoordinator(safety=self.safety, provider=_RoleAwareProvider(available=False))
        self.assertEqual(coord_off._exec_planner(AgentTask("p", AgentRole.PLANNER, "g")).status, "failed")
        coord_empty = AgentCoordinator(safety=self.safety, provider=_RoleAwareProvider(content="   "))
        self.assertEqual(coord_empty._exec_planner(AgentTask("p", AgentRole.PLANNER, "g")).status, "failed")

    def test_09_multistep_goal_chains_planner_executor_and_reviewer(self):
        (self.root / "notes.txt").write_text("hello world", encoding="utf-8")
        prov = _RoleAwareProvider(content="1. Search folder\n2. Review results")
        orch = AethronOrchestrator(provider=prov, skill_registry=self.registry)
        skill_task = AgentTask(
            "exec_1", AgentRole.EXECUTOR, "List files",
            skill_name="file_search", skill_params={"root_dir": str(self.root)},
        )
        out = orch.coordinate_goal("Plan a mission to inspect this folder", skill_task=skill_task)
        roles = [r.role for r in out.results]
        self.assertEqual(roles, [AgentRole.PLANNER, AgentRole.EXECUTOR, AgentRole.REVIEWER])
        self.assertEqual(out.results[1].status, "completed")
        self.assertTrue(out.results[1].verified)
        self.assertIn("notes.txt", out.results[1].output)
        self.assertFalse(out.verified)  # Planner step is unverified inference.

    def test_10_approval_required_skill_blocked_without_approval(self):
        prov = _RoleAwareProvider()
        orch = AethronOrchestrator(provider=prov, skill_registry=self.registry)
        skill_task = AgentTask(
            "exec_save", AgentRole.EXECUTOR, "Save report",
            skill_name="report_save",
            skill_params={"root_dir": str(self.root), "filename": "out.md", "content": "hi"},
            approved=False,
        )
        out = orch.coordinate_goal("Plan a mission to save output", skill_task=skill_task)
        self.assertEqual(out.results[1].status, "approval_required")
        self.assertFalse((self.root / "out.md").exists())

    def test_11_parallel_execution_and_worker_limit(self):
        coord = AgentCoordinator(safety=self.safety, registry=self.registry, max_workers=3)
        tasks = [AgentTask(f"r{i}", AgentRole.RESEARCHER, f"Topic {i}") for i in range(4)]
        def _fast(t):
            time.sleep(0.05)
            return AgentResult(t.task_id, t.role, "completed", "ok", data={"sources": ["https://example.com"]}, verified=True)
        out = coord.execute_plan(tasks, handlers={AgentRole.RESEARCHER: _fast}, parallel=True)
        self.assertEqual(out.status, "completed_verified")
        self.assertEqual(len(out.results), 4)

    def test_12_conflicting_outputs_flagged_by_coordinator(self):
        coord = AgentCoordinator(safety=self.safety)
        tasks = [AgentTask("a", AgentRole.RESEARCHER, "A"), AgentTask("b", AgentRole.RESEARCHER, "B")]
        def _h(t):
            return AgentResult(
                t.task_id, t.role, "completed", "claim",
                data={"sources": ["https://example.com"], "claim_key": "price", "claim_value": 100 if t.task_id == "a" else 200},
                verified=True,
            )
        out = coord.execute_plan(tasks, handlers={AgentRole.RESEARCHER: _h})
        self.assertFalse(out.verified)
        self.assertEqual(len(out.conflicts), 1)

    def test_13_partial_results_preserved_on_failure(self):
        coord = AgentCoordinator(safety=self.safety)
        tasks = [AgentTask("ok_1", AgentRole.PLANNER, "First"), AgentTask("bad_2", AgentRole.PLANNER, "Second")]
        def _h(t):
            if t.task_id == "ok_1":
                return AgentResult(t.task_id, t.role, "completed", "kept", verified=True)
            return AgentResult(t.task_id, t.role, "failed", error="boom")
        out = coord.execute_plan(tasks, handlers={AgentRole.PLANNER: _h})
        self.assertEqual(out.status, "partial")
        self.assertEqual(out.results[0].output, "kept")

    def test_14_timeout_and_cancellation_enforced(self):
        coord = AgentCoordinator(safety=self.safety)
        def _slow(t):
            time.sleep(0.3)
            return AgentResult(t.task_id, t.role, "completed", "late", verified=True)
        t_out = coord.execute_plan([AgentTask("to", AgentRole.PLANNER, "Slow", timeout_seconds=0.05, max_retries=0)], handlers={AgentRole.PLANNER: _slow})
        self.assertEqual(t_out.results[0].status, "timeout")

        coord.cancel()
        c_out = coord.execute_plan([AgentTask("c", AgentRole.PLANNER, "Cancel")])
        self.assertEqual(c_out.status, "cancelled")

    def test_15_provider_switching_preserves_identity_and_memory(self):
        memory_store.save_memory("Pulse uses Python", category="projects", project="Pulse", importance=5)
        orch = AethronOrchestrator(provider=_RoleAwareProvider(name="ollama", model="m1"), skill_registry=self.registry)
        orch.set_provider(_RoleAwareProvider(name="openai", model="m2"))
        self.assertEqual(orch.identity.name, "AETHRON")
        self.assertEqual(len(orch.list_memories(project="Pulse")), 1)
        self.assertEqual(orch.get_agent_coordinator().provider.name, "openai")

    def test_16_trace_records_no_secrets(self):
        coord = AgentCoordinator(safety=self.safety, registry=self.registry)
        coord.execute_plan([AgentTask("t1", AgentRole.EXECUTOR, "Check", skill_name="system_status", skill_params={})])
        self.assertTrue(coord.trace_log)
        joined = str(coord.trace_log)
        self.assertNotIn("sk-", joined)
        self.assertNotIn("OPENAI_API_KEY", joined)


if __name__ == "__main__":
    unittest.main()
