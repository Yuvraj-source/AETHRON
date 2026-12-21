"""Focused tests for Phase 4.8 Persistent Personal World Model Foundation."""

from __future__ import annotations

import gc
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.intelligence.agents import AgentCoordinator, AgentRole, AgentTask
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.builtin import register_builtin_skills
from core.world.world_model import WorldModel


class _CaptureProvider(AIProvider):
    def __init__(self):
        super().__init__(model="m1")
        self.last_messages = []

    @property
    def name(self):
        return "ollama"

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT}

    def is_available(self):
        return True

    def chat(self, messages, **options):
        self.last_messages = list(messages)
        return AIResponse(content="1. Check constraints\n2. Proceed", provider=self.name, model=self.model)

    def extract_memories(self, user_message):
        return []

    def plan_mission(self, user_goal):
        return {}


class WorldModelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "world_test.db"
        self.wm = WorldModel(self.db_path)

    def tearDown(self):
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_entities_relationships_and_persistence(self):
        self.wm.upsert_entity("AETHRON", "project", summary="Personal AI assistant")
        self.wm.upsert_entity("SQLite", "resource", summary="Local DB engine")
        rel = self.wm.add_relationship("AETHRON", "uses", "SQLite", confidence=0.95, source_provenance="codebase")
        self.assertEqual(rel["relation"], "uses")

        # Reload from SQLite to confirm persistence.
        reloaded = WorldModel(self.db_path)
        ent = reloaded.get_entity("AETHRON")
        self.assertIsNotNone(ent)
        self.assertEqual(ent["entity_type"], "project")
        rels = reloaded.get_relationships("AETHRON")
        self.assertEqual(len(rels), 1)
        self.assertEqual(rels[0]["target"], "SQLite")

    def test_02_assumption_never_stored_as_verified(self):
        res = self.wm.record_fact(
            "SolarGrid", "deployment_year", "2028",
            fact_kind="assumption", source="llm", confidence=0.9, verified=True,
        )
        self.assertFalse(res["fact"]["verified"])
        self.assertEqual(res["fact"]["fact_kind"], "assumption")

    def test_03_conflict_does_not_overwrite_trusted_verified_fact(self):
        r1 = self.wm.record_fact(
            "Laptop", "os", "Windows 11",
            fact_kind="observation", source="system_status", confidence=0.95, verified=True,
        )
        self.assertEqual(r1["action"], "inserted")

        # Unverified conflicting claim must NOT overwrite the verified fact.
        r2 = self.wm.record_fact(
            "Laptop", "os", "Linux",
            fact_kind="assumption", source="llm_guess", confidence=0.99, verified=False,
        )
        self.assertEqual(r2["action"], "conflict_preserved_trusted")
        conflicts = self.wm.get_conflicts()
        self.assertEqual(len(conflicts), 2)
        vals = {c["value"] for c in conflicts}
        self.assertEqual(vals, {"Windows 11", "Linux"})

    def test_04_stronger_verified_update_supersedes_old_fact(self):
        self.wm.record_fact("Laptop", "ram_gb", "16", source="observation", confidence=0.8, verified=True)
        r2 = self.wm.record_fact("Laptop", "ram_gb", "32", source="observation", confidence=0.95, verified=True)
        self.assertEqual(r2["action"], "superseded")
        active = self.wm.get_facts("Laptop", key="ram_gb")
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["value"], "32")
        all_rows = self.wm.get_facts("Laptop", key="ram_gb", include_inactive=True)
        self.assertEqual(len(all_rows), 2)

    def test_05_reinforcement_preserves_single_row(self):
        self.wm.record_fact("AETHRON", "lang", "Python", source="obs1", confidence=0.7, verified=False)
        r2 = self.wm.record_fact("AETHRON", "lang", "Python", source="obs2", confidence=0.95, verified=True)
        self.assertEqual(r2["action"], "reinforced")
        self.assertTrue(r2["fact"]["verified"])
        self.assertAlmostEqual(r2["fact"]["confidence"], 0.95)

    def test_06_freshness_ttl_check(self):
        res = self.wm.record_fact("Weather", "temp", "28C", freshness_ttl_seconds=60)
        fact = res["fact"]
        self.assertTrue(self.wm.is_fresh(fact))
        future = datetime.now(timezone.utc) + timedelta(seconds=120)
        self.assertFalse(self.wm.is_fresh(fact, now_utc=future))

    def test_07_shadow_world_snapshot_export(self):
        self.wm.upsert_entity("Alpha", "project")
        self.wm.record_fact("Alpha", "status", "active", verified=True)
        snap = self.wm.snapshot()
        self.assertIn("entities", snap)
        self.assertIn("relationships", snap)
        self.assertIn("facts", snap)
        self.assertEqual(len(snap["entities"]), 1)

    def test_08_world_context_reaches_specialist_agents(self):
        self.wm.upsert_entity("Helios", "project")
        self.wm.record_fact("Helios", "constraint", "Must remain offline-only", fact_kind="constraint", source="user", verified=True)
        prov = _CaptureProvider()
        coord = AgentCoordinator(
            safety=SafetyPolicy(),
            registry=register_builtin_skills(),
            provider=prov,
            world_model=self.wm,
        )
        out = coord.coordinate_goal("Plan a mission to update Helios")
        self.assertTrue(out.results)
        sent_text = " ".join(m.content for m in prov.last_messages)
        self.assertIn("Must remain offline-only", sent_text)

    def test_09_orchestrator_coordinate_goal_passes_world_model(self):
        self.wm.record_fact("Atlas", "owner", "Yuvi", source="user", verified=True)
        prov = _CaptureProvider()
        orch = AethronOrchestrator(provider=prov, skill_registry=register_builtin_skills())
        out = orch.coordinate_goal("Plan a mission for Atlas", world_model=self.wm)
        self.assertTrue(out.results)
        self.assertIn("Yuvi", " ".join(m.content for m in prov.last_messages))


if __name__ == "__main__":
    unittest.main()
