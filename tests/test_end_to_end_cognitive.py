"""End-to-end deterministic tests for Phase 4.0 Cognitive Execution Cycle."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.intelligence.cognitive import ProviderRouter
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
from core.intelligence.verification import (
    EVIDENCE_INFERENCE,
    EVIDENCE_MISSION_OUTCOME,
    EVIDENCE_MODEL_CLAIM,
    EVIDENCE_RESEARCH,
    STATUS_FAILED,
    STATUS_SUPPORTED,
    STATUS_UNVERIFIED,
    STATUS_VERIFIED,
)
from core.memory import memory_store
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor


class _FlakyProvider(AIProvider):
    def __init__(self, fail_times=0, content="Recovered response.", name="ollama"):
        super().__init__(model="test-model")
        self._name = name
        self._fail_times = fail_times
        self._content = content
        self.calls = 0

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return True

    def chat(self, messages, **options):
        self.calls += 1
        if self.calls <= self._fail_times:
            raise ProviderUnavailableError(f"transient failure #{self.calls}")
        return AIResponse(content=self._content, provider=self._name, model=self.model)

    def extract_memories(self, user_message):
        return []

    def plan_mission(self, user_goal):
        return {}


class _SafeEchoSkill(Skill):
    name = "safe_echo"
    description = "Returns a verified echo string."
    permission_category = "read_only"
    input_schema = {"type": "object", "properties": {"msg": {"type": "string"}}}

    def validate_input(self, params=None):
        return params is None or isinstance(params, dict)

    def execute(self, params=None):
        return SkillResult(
            success=True,
            output="Echo verified",
            data={"msg": (params or {}).get("msg", "ok")},
            verified=True,
        )


class EndToEndCognitiveCycleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.mem_db = Path(self._tmp.name) / "mem.db"
        self.mission_db = Path(self._tmp.name) / "missions.db"
        self._mem_patch = patch.object(memory_store, "DB_PATH", self.mem_db)
        self._mem_patch.start()

    def tearDown(self):
        self._mem_patch.stop()
        gc.collect()
        self._tmp.cleanup()

    def test_01_greeting_fast_path_skips_model_and_records_trace(self):
        prov = _FlakyProvider(fail_times=0)
        orch = AethronOrchestrator(provider=prov)
        reply = orch.process("Hello!")
        self.assertIn("doing well", reply.lower())
        self.assertEqual(prov.calls, 0)
        trace = orch.get_cognitive_trace(5)
        self.assertEqual(len(trace), 1)
        self.assertEqual(trace[0]["path"], "greeting_fast_path")
        self.assertEqual(trace[0]["provider"], "none")

    def test_02_transient_provider_failure_recovers_via_bounded_retry(self):
        prov = _FlakyProvider(fail_times=1, content="Back online and ready.")
        orch = AethronOrchestrator(provider=prov)
        reply = orch.process("Explain caching briefly.")
        self.assertEqual(reply, "Back online and ready.")
        self.assertEqual(prov.calls, 2)
        trace = orch.get_cognitive_trace(1)[0]
        self.assertEqual(len(trace["recovery_attempts"]), 1)
        self.assertEqual(trace["recovery_attempts"][0]["strategy"], "retry_transient")
        self.assertEqual(trace["status"], STATUS_UNVERIFIED)
        self.assertEqual(trace["evidence_kind"], EVIDENCE_MODEL_CLAIM)

    def test_03_recovery_exhaustion_reports_honest_failure(self):
        prov = _FlakyProvider(fail_times=5)
        orch = AethronOrchestrator(provider=prov)
        reply = orch.process("Explain databases.")
        self.assertIn("cannot connect", reply.lower())
        self.assertEqual(prov.calls, 2)  # initial + 1 bounded retry
        trace = orch.get_cognitive_trace(1)[0]
        self.assertEqual(trace["status"], STATUS_FAILED)
        self.assertFalse(trace["verified"])
        self.assertEqual(orch.outcome_learner.provider_stats("ollama")["success_rate"], 0.0)

    def test_04_complex_reasoning_uses_inference_verification_and_no_raw_prompt_in_trace(self):
        prov = _FlakyProvider(content="SQLite is simpler; PostgreSQL scales better for concurrency.")
        orch = AethronOrchestrator(provider=prov)
        secret_like = "Compare SQLite and PostgreSQL architecture trade-offs."
        orch.process(secret_like)
        trace = orch.get_cognitive_trace(1)[0]
        self.assertEqual(trace["evidence_kind"], EVIDENCE_INFERENCE)
        self.assertFalse(trace["verified"])
        self.assertNotIn(secret_like, str(trace))

    def test_05_project_memory_context_and_provider_switch(self):
        memory_store.save_memory("Atlas uses Go and SQLite", category="projects", project="Atlas", importance=5)
        p1 = _FlakyProvider(name="ollama", content="Atlas uses Go and SQLite.")
        orch = AethronOrchestrator(provider=p1)
        orch.process("How is Atlas built?")
        t1 = orch.get_cognitive_trace(1)[0]
        self.assertEqual(t1["project"], "Atlas")
        self.assertEqual(t1["provider"], "ollama")

        p2 = _FlakyProvider(name="openai", content="Verified Atlas uses Go.")
        orch.set_provider(p2)
        orch.process("What language does Atlas use?")
        t2 = orch.get_cognitive_trace(1)[0]
        self.assertEqual(t2["provider"], "openai")
        self.assertEqual(orch.identity.name, "AETHRON")

    def test_06_research_path_runs_verifier_and_records_citations(self):
        prov = _FlakyProvider(content="Synthesized.")
        orch = AethronOrchestrator(provider=prov)
        fake_result = SimpleNamespace(
            summary="Solid-state batteries offer higher energy density.",
            findings=["Higher safety"],
            conflicting_evidence=[],
            missing_information=[],
            limitations=[],
            status="completed",
            citations_section=lambda: "\nSources:\n[1] https://example.com/ssb",
        )
        with patch.object(orch._research_engine, "research", return_value=fake_result), patch.object(
            orch._research_engine,
            "get_all_source_info",
            return_value=[{"index": 0, "title": "SSB Study", "url": "https://example.com/ssb", "successful": True, "status_code": 200}],
        ):
            orch.process("Research recent developments in solid-state batteries")
        trace = orch.get_cognitive_trace(1)[0]
        self.assertEqual(trace["path"], "research")
        self.assertEqual(trace["status"], STATUS_SUPPORTED)
        self.assertTrue(trace["verified"])
        self.assertEqual(trace["evidence_kind"], EVIDENCE_RESEARCH)
        self.assertEqual(trace["citations"], 1)

    def test_07_mission_execution_path_verifies_real_step_outcomes(self):
        engine = MissionEngine(self.mission_db)
        reg = SkillRegistry()
        reg.register(_SafeEchoSkill())
        executor = MissionExecutor(engine=engine, safety=SafetyPolicy(), registry=reg)
        m = engine.create(
            "Echo test",
            steps=[{"title": "Echo", "skill_name": "safe_echo", "input_params": {"msg": "hi"}}],
        )
        orch = AethronOrchestrator(
            provider=_FlakyProvider(),
            mission_engine=engine,
            skill_registry=reg,
            mission_executor=executor,
        )
        orch.process(f"start mission {m['id']}")
        trace = orch.get_cognitive_trace(1)[0]
        self.assertEqual(trace["path"], "mission_execute")
        self.assertEqual(trace["status"], STATUS_VERIFIED)
        self.assertTrue(trace["verified"])
        self.assertEqual(trace["evidence_kind"], EVIDENCE_MISSION_OUTCOME)


if __name__ == "__main__":
    unittest.main()
