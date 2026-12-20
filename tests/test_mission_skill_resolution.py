"""Regression tests for mission skill resolution bugfix.

Reproduces the legacy ``Skill None is not registered.`` defect seen on
``Hyderabad QC Microbiology Job Opportunities`` using temporary SQLite DBs
only. Never touches the live ``data/aethron_missions.db``.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.builtin import BUILTIN_SKILLS, register_builtin_skills
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor
from core.missions.mission_planner import plan_mission, plan_mission_result


class _FakeProvider(AIProvider):
    def __init__(self, name="ollama", response=""):
        super().__init__(model="fake-model")
        self._name = name
        self._response = response

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return True

    def chat(self, messages, **options):
        return AIResponse(content=self._response, provider=self._name, model=self.model)


class MissionSkillResolutionTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "missions.db"
        self.engine = MissionEngine(self.db_path)
        self.registry = register_builtin_skills()
        self.safety = SafetyPolicy()
        self.executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_1_planner_missing_skill_field_flagged(self):
        raw = json.dumps({
            "title": "Job search",
            "steps": [{"title": "Search online job portals", "description": "Browse Indeed"}],
        })
        res = plan_mission_result(
            "Find jobs", engine=self.engine, provider=_FakeProvider(response=raw),
            registry=self.registry, safety=self.safety,
        )
        self.assertIsNotNone(res.mission)
        self.assertEqual(res.unexecutable_steps, [1])
        self.assertTrue(any("no assigned registered skill" in w for w in res.warnings))
        self.assertIsNone(res.mission["steps"][0]["skill_name"])

    def test_2_planner_null_skill_flagged(self):
        raw = json.dumps({
            "title": "Null skill plan",
            "steps": [{"title": "Check company websites", "skill_name": None}],
        })
        res = plan_mission_result(
            "Check websites", engine=self.engine, provider=_FakeProvider(response=raw),
            registry=self.registry, safety=self.safety,
        )
        self.assertIsNotNone(res.mission)
        self.assertEqual(res.unexecutable_steps, [1])
        self.assertTrue(any("no assigned registered skill" in w for w in res.warnings))

    def test_3_planner_unknown_skill_cleared_and_flagged(self):
        raw = json.dumps({
            "title": "Unknown skill plan",
            "steps": [{"title": "Scrape portal", "skill_name": "job_portal_scraper"}],
        })
        res = plan_mission_result(
            "Scrape jobs", engine=self.engine, provider=_FakeProvider(response=raw),
            registry=self.registry, safety=self.safety,
        )
        self.assertIsNotNone(res.mission)
        self.assertEqual(res.unexecutable_steps, [1])
        self.assertIsNone(res.mission["steps"][0]["skill_name"])
        self.assertTrue(any("unregistered skill" in w for w in res.warnings))

    def test_4_valid_skill_resolves_and_executes(self):
        raw = json.dumps({
            "title": "Check clock",
            "steps": [{"title": "Read current time", "skill_name": "date_time", "input_params": {"kind": "time"}}],
        })
        res = plan_mission_result(
            "Check the time", engine=self.engine, provider=_FakeProvider(response=raw),
            registry=self.registry, safety=self.safety,
        )
        self.assertEqual(res.unexecutable_steps, [])
        exec_res = self.executor.execute_mission(res.mission["id"])
        self.assertEqual(exec_res["status"], "completed")
        self.assertEqual(self.engine.get(res.mission["id"])["steps"][0]["verification_outcome"], "verified")

    def test_5_default_executor_has_all_builtin_skills(self):
        default_exec = MissionExecutor(engine=self.engine)
        self.assertEqual(len(default_exec.registry.list_skills()), len(BUILTIN_SKILLS))
        self.assertTrue(default_exec.registry.has("system_status"))
        self.assertTrue(default_exec.registry.has("date_time"))

    def test_6_persisted_step_deserializes_skill_and_params(self):
        mission = self.engine.create(
            "Persist test",
            steps=[{
                "title": "Check date",
                "skill_name": "date_time",
                "input_params": {"kind": "date"},
            }],
        )
        reloaded = MissionEngine(self.db_path).get(mission["id"])
        step = reloaded["steps"][0]
        self.assertEqual(step["skill_name"], "date_time")
        self.assertEqual(json.loads(step["input_params"]), {"kind": "date"})

    def test_7_strict_mode_rejects_unexecutable_plan_before_persistence(self):
        raw = json.dumps({
            "title": "Invalid executable plan",
            "steps": [{"title": "Search online job portals", "skill_name": None}],
        })
        before_count = len(self.engine.list())
        res = plan_mission_result(
            "Find jobs", engine=self.engine, provider=_FakeProvider(response=raw),
            registry=self.registry, safety=self.safety,
            require_executable_skills=True,
        )
        self.assertIsNone(res.mission)
        self.assertIn("rejected before execution", res.error.lower())
        self.assertEqual(res.unexecutable_steps, [1])
        self.assertEqual(len(self.engine.list()), before_count)

    def test_8_executor_gives_actionable_error_instead_of_skill_none(self):
        mission = self.engine.create(
            "Hyderabad QC Microbiology Job Opportunities",
            steps=[
                {"title": "Search online job portals", "description": "Indeed and LinkedIn"},
                {"title": "Check company websites", "description": "Pharma websites"},
            ],
        )
        res = self.executor.execute_mission(mission["id"])
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["reason"], "no_skill_assigned")
        self.assertNotIn("Skill None", res["message"])
        self.assertIn("no assigned registered skill", res["message"])
        step1 = self.engine.get(mission["id"])["steps"][0]
        self.assertEqual(step1["verification_outcome"], "no_skill_assigned")

    def test_9_legacy_malformed_mission_recovery_is_safe(self):
        mission = self.engine.create(
            "Legacy Job Search",
            steps=[{"title": "Network with professionals"}],
        )
        self.engine.start(mission["id"])
        self.engine.start_step(mission["steps"][0]["id"])
        recovered = self.engine.recover()
        self.assertEqual(recovered, [mission["id"]])
        reloaded = self.engine.get(mission["id"])
        self.assertEqual(reloaded["status"], "paused")
        self.assertEqual(reloaded["steps"][0]["status"], "pending")

    def test_10_provider_independent_planning_works_across_providers(self):
        raw = json.dumps({
            "title": "System check",
            "steps": [{"title": "Check system status", "skill_name": "system_status", "input_params": {}}],
        })
        for pname in ("ollama", "openai"):
            mission = plan_mission(
                "Check my computer", engine=self.engine,
                provider=_FakeProvider(name=pname, response=raw),
                registry=self.registry, safety=self.safety,
                require_executable_skills=True,
            )
            self.assertEqual(mission["steps"][0]["skill_name"], "system_status")


if __name__ == "__main__":
    unittest.main()
