"""Deterministic tests for Phase 3.8 Cognitive Control Layer."""

from __future__ import annotations

import gc
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.intelligence.cognitive import (
    COMPLEXITY_CLARIFICATION,
    COMPLEXITY_COMPLEX,
    COMPLEXITY_EXTERNAL_TOOL,
    COMPLEXITY_SIMPLE,
    ProviderProfile,
    ProviderRouter,
    ResultEvaluator,
    STRATEGY_CLARIFY,
    STRATEGY_DIRECT_CHAT,
    STRATEGY_MEMORY_LOOKUP,
    STRATEGY_MISSION,
    STRATEGY_RESEARCH,
    STRATEGY_TOOL,
    assess_task,
    refine_classification_with_provider,
)
from core.intelligence.intent import (
    CLARIFICATION_REQUIRED,
    GENERAL_QUESTION,
    IntentClassification,
    IntentClassifier,
    TASK_MISSION_REQUEST,
    TOOL_SKILL_REQUEST,
)
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import (
    AIProvider,
    AIProviderCapability,
    AIResponse,
    ProviderUnavailableError,
)
from core.intelligence.safety import SafetyPolicy
from core.memory import memory_store


class _StubProvider(AIProvider):
    def __init__(
        self,
        name="ollama",
        model="stub-model",
        available=True,
        capabilities=None,
        response="Stub answer.",
        fail=False,
    ):
        super().__init__(model=model)
        self._name = name
        self._available = available
        self._capabilities = (
            set(capabilities)
            if capabilities is not None
            else {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}
        )
        self._response = response
        self._fail = fail
        self.calls = 0

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return self._capabilities

    def is_available(self):
        return self._available

    def chat(self, messages, **options):
        self.calls += 1
        if self._fail:
            raise ProviderUnavailableError(f"{self._name} down")
        return AIResponse(content=self._response, provider=self._name, model=self.model)

    def extract_memories(self, user_message):
        return []

    def plan_mission(self, user_goal):
        return {}


class CognitiveControlTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "cog_test_memory.db"
        self._patch = patch.object(memory_store, "DB_PATH", self.db_path)
        self._patch.start()
        self.classifier = IntentClassifier()

    def tearDown(self):
        self._patch.stop()
        gc.collect()
        self._tmp.cleanup()

    def test_01_task_classification_and_assessment(self):
        a_chat = assess_task("Hey there", self.classifier.classify("Hey there"))
        self.assertEqual(a_chat.strategy, STRATEGY_DIRECT_CHAT)
        self.assertEqual(a_chat.complexity, COMPLEXITY_SIMPLE)
        self.assertFalse(a_chat.needs_memory)

        a_mem = assess_task(
            "Remember that I prefer dark mode",
            self.classifier.classify("Remember that I prefer dark mode"),
        )
        self.assertEqual(a_mem.strategy, STRATEGY_MEMORY_LOOKUP)
        self.assertTrue(a_mem.is_memory_update)

        a_mission = assess_task(
            "Plan a mission to organize my week",
            self.classifier.classify("Plan a mission to organize my week"),
        )
        self.assertEqual(a_mission.strategy, STRATEGY_MISSION)
        self.assertIn(AIProviderCapability.JSON_OUTPUT, a_mission.required_capabilities)

        a_research = assess_task(
            "Research recent developments in solar cells",
            self.classifier.classify("Research recent developments in solar cells"),
        )
        self.assertEqual(a_research.strategy, STRATEGY_RESEARCH)
        self.assertTrue(a_research.needs_verification)

        a_complex = assess_task(
            "Compare the architecture trade-offs between SQLite and PostgreSQL",
            self.classifier.classify("Compare the architecture trade-offs between SQLite and PostgreSQL"),
        )
        self.assertEqual(a_complex.complexity, COMPLEXITY_COMPLEX)
        self.assertEqual(a_complex.strategy, STRATEGY_DIRECT_CHAT)

    def test_02_low_confidence_action_downgrades_to_clarification(self):
        low = IntentClassification(
            TOOL_SKILL_REQUEST, 0.4, "weak match", is_action=True, requires_clarification=False
        )
        assessed = assess_task("do that", low)
        self.assertEqual(assessed.strategy, STRATEGY_CLARIFY)
        self.assertEqual(assessed.complexity, COMPLEXITY_CLARIFICATION)
        self.assertTrue(assessed.requires_clarification)

    def test_03_model_assisted_refinement_never_triggers_action(self):
        ambig = IntentClassification(
            GENERAL_QUESTION, 0.4, "unclear", is_action=False, requires_clarification=False
        )
        prov = _StubProvider(response=json.dumps({"intent": "tool_skill_request", "confidence": 0.9}))
        refined = refine_classification_with_provider("do something", ambig, prov)
        self.assertEqual(refined.intent, CLARIFICATION_REQUIRED)
        self.assertTrue(refined.requires_clarification)

        prov2 = _StubProvider(response=json.dumps({"intent": "task_mission_request", "confidence": 0.85}))
        refined2 = refine_classification_with_provider("help me coordinate", ambig, prov2)
        self.assertEqual(refined2.intent, TASK_MISSION_REQUEST)

    def test_04_provider_router_capability_matching_and_extensibility(self):
        router = ProviderRouter(allow_cloud_fallback=False)
        ollama = _StubProvider(name="ollama", capabilities={AIProviderCapability.CHAT})
        openai = _StubProvider(name="openai", capabilities={AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT})
        router.register_provider(ollama)
        router.register_provider(openai)

        mission_assess = assess_task("Plan a mission to test", self.classifier.classify("Plan a mission to test"))
        decision = router.select_provider(mission_assess, primary=ollama)
        # Cloud fallback is disabled by default -> must NOT silently switch to openai!
        self.assertFalse(decision.used_fallback)
        self.assertFalse(decision.available)
        self.assertTrue(decision.warnings)

        # With explicit opt-in, fallback succeeds.
        router_optin = ProviderRouter(allow_cloud_fallback=True)
        router_optin.register_provider(ollama)
        router_optin.register_provider(openai)
        d2 = router_optin.select_provider(mission_assess, primary=ollama)
        self.assertTrue(d2.used_fallback)
        self.assertEqual(d2.provider_name, "openai")

        # Extensible profile for future provider (e.g. Anthropic).
        router.register_profile(ProviderProfile(name="anthropic", is_local=False, privacy_safe=False))
        self.assertEqual(router.get_profile("anthropic").name, "anthropic")

    def test_05_local_fallback_when_primary_unavailable(self):
        router = ProviderRouter(allow_cloud_fallback=False)
        down_primary = _StubProvider(name="ollama", available=False)
        backup_local = _StubProvider(name="local-llama", available=True)
        router.register_profile(ProviderProfile(name="local-llama", is_local=True, privacy_safe=True))
        router.register_provider(backup_local)

        simple = assess_task("What is Python?", self.classifier.classify("What is Python?"))
        decision = router.select_provider(simple, primary=down_primary)
        self.assertTrue(decision.used_fallback)
        self.assertTrue(decision.available)
        self.assertEqual(decision.provider_name, "local-llama")

    def test_06_result_evaluation_honesty_and_retry_rules(self):
        ev = ResultEvaluator()
        research_a = assess_task(
            "Research recent AI papers", self.classifier.classify("Research recent AI papers")
        )
        r_unver = ev.evaluate(research_a, "Here is a confident summary.", verified_by_tool=False)
        self.assertFalse(r_unver.verified)
        self.assertTrue(r_unver.issues)

        r_fail = ev.evaluate(research_a, "", provider_failed=True, retry_count=0, max_retries=1)
        self.assertFalse(r_fail.succeeded)
        self.assertTrue(r_fail.should_retry)
        r_exhaust = ev.evaluate(research_a, "", provider_failed=True, retry_count=1, max_retries=1)
        self.assertFalse(r_exhaust.should_retry)

        # Never auto-retry sensitive/tool actions.
        tool_a = assess_task("Open notepad", self.classifier.classify("Open notepad"))
        self.assertEqual(tool_a.strategy, STRATEGY_TOOL)
        self.assertEqual(tool_a.complexity, COMPLEXITY_EXTERNAL_TOOL)
        r_tool = ev.evaluate(tool_a, "", provider_failed=True, retry_count=0, max_retries=2)
        self.assertFalse(r_tool.should_retry)
        self.assertFalse(r_tool.suggest_fallback_provider)

    def test_07_orchestrator_cognitive_cycle_and_provider_switch(self):
        memory_store.save_memory("Orion uses Rust and SQLite", category="projects", project="Orion", importance=5)
        memory_store.save_memory("Vega uses Go", category="projects", project="Vega", importance=5)
        p1 = _StubProvider(name="ollama", model="m1", response="Orion uses Rust and SQLite.")
        orch = AethronOrchestrator(provider=p1)
        out = orch.process("How is Orion built?")
        self.assertEqual(out, "Orion uses Rust and SQLite.")
        self.assertIsNotNone(orch.last_decision)
        self.assertEqual(orch.last_decision.detected_project, "Orion")
        self.assertEqual(orch.last_decision.routing.provider_name, "ollama")

        # Switching provider preserves identity, memory, and last decision.
        p2 = _StubProvider(name="openai", model="m2", response="Confirmed.")
        orch.set_provider(p2)
        self.assertEqual(orch.identity.name, "AETHRON")
        self.assertEqual(len(orch.list_memories(project="Orion")), 1)
        self.assertIn("Confirmed", orch.process("What language does Orion use?"))
        self.assertEqual(orch.last_decision.routing.provider_name, "openai")

    def test_08_provider_error_captured_honestly(self):
        p_fail = _StubProvider(name="ollama", fail=True)
        orch = AethronOrchestrator(provider=p_fail)
        out = orch.process("Explain caching strategies")
        self.assertIn("cannot connect", out.lower())
        self.assertIsNotNone(orch.last_decision)
        self.assertFalse(orch.last_decision.evaluation.succeeded)
        self.assertTrue(orch.last_decision.evaluation.incomplete)

    def test_09_safety_policy_preserved(self):
        policy = SafetyPolicy()
        check = policy.validate_tool_execution("delete_file", user_approved=False)
        self.assertFalse(check.get("allowed", True))


if __name__ == "__main__":
    unittest.main()
