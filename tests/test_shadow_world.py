"""Focused tests for Phase 4.9 Shadow World v1: Bounded Scenario Simulation."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.agents import AgentCoordinator, AgentRole, AgentTask
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.builtin import register_builtin_skills
from core.world.shadow_world import (
    ShadowWorld,
    SimulatedAction,
    SimulatedPlan,
)
from core.world.world_model import WorldModel


class ShadowWorldTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "world_shadow.db"
        self.wm = WorldModel(self.db_path)
        self.wm.record_fact("Laptop", "os", "Windows 11", source="obs", verified=True)
        self.wm.record_fact("Helios", "status", "ready", source="obs", verified=True)
        self.safety = SafetyPolicy()
        self.reg = register_builtin_skills()
        self.skills = {s.name for s in self.reg.list_skills()}

    def tearDown(self):
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_isolated_mutation_never_alters_real_world_model(self):
        sw = ShadowWorld.from_world_model(self.wm, safety=self.safety, registered_skills=self.skills)
        plan = SimulatedPlan(
            "p1", "Update status",
            [SimulatedAction("a1", "file_search", effects={"helios.status": "updated"})],
        )
        ev = sw.simulate_plan(plan)
        self.assertTrue(ev.feasible)
        self.assertTrue(ev.simulated)
        self.assertFalse(ev.verified)  # Hard invariant.
        self.assertEqual(ev.predicted_state["helios.status"], "updated")
        # Real World Model remains completely untouched!
        self.assertEqual(self.wm.get_facts("Helios", key="status")[0]["value"], "ready")

    def test_02_preconditions_and_missing_resources_block_feasibility(self):
        sw = ShadowWorld.from_world_model(
            self.wm, safety=self.safety, registered_skills=self.skills,
            available_resources={"disk"},
        )
        plan = SimulatedPlan(
            "p_bad", "Needs missing state & resource",
            [
                SimulatedAction(
                    "a1", "document_read",
                    preconditions={"helios.status": "archived", "helios.owner": "Yuvi"},
                    required_resources=["gpu"],
                )
            ],
        )
        ev = sw.simulate_plan(plan)
        self.assertFalse(ev.feasible)
        self.assertEqual(len(ev.steps[0].unmet_preconditions), 2)
        self.assertEqual(ev.steps[0].missing_resources, ["gpu"])
        self.assertTrue(ev.unknowns)

    def test_03_prohibited_and_unregistered_actions_fail_simulation(self):
        sw = ShadowWorld.from_world_model(self.wm, safety=self.safety, registered_skills=self.skills)
        plan = SimulatedPlan(
            "p_prohibited", "Illegal skill",
            [SimulatedAction("bad", "delete_entire_os")],
        )
        ev = sw.simulate_plan(plan)
        self.assertFalse(ev.feasible)
        self.assertEqual(ev.steps[0].risk_score, 1.0)

    def test_04_alternative_plan_comparison_selects_safer_plan(self):
        sw = ShadowWorld.from_world_model(self.wm, safety=self.safety, registered_skills=self.skills)
        safe_plan = SimulatedPlan(
            "safe", "Read-only search",
            [SimulatedAction("s1", "file_search", reversible=True, confidence=0.95)],
        )
        risky_plan = SimulatedPlan(
            "risky", "Organize files",
            [SimulatedAction("r1", "file_organize", reversible=False, confidence=0.7)],
        )
        report = sw.compare_plans([risky_plan, safe_plan])
        self.assertEqual(report.selected_plan_id, "safe")
        self.assertIn("risky", report.rejected_reasons)
        self.assertTrue(report.simulated)
        self.assertFalse(report.verified)
        self.assertIn("SIMULATED / UNVERIFIED", report.to_summary())

    def test_05_coordinate_goal_optional_simulation_before_execution(self):
        coord = AgentCoordinator(
            safety=self.safety, registry=self.reg, world_model=self.wm
        )
        task = AgentTask(
            "exec_fs", AgentRole.EXECUTOR, "Search files",
            skill_name="file_search", skill_params={"root_dir": self._tmp.name},
        )
        out = coord.coordinate_goal("Plan a mission to inspect Helios", skill_task=task, simulate=True)
        self.assertIn("sim=", out.summary)
        # Verify real World Model was not altered by simulation.
        self.assertEqual(self.wm.get_facts("Helios", key="status")[0]["value"], "ready")


if __name__ == "__main__":
    unittest.main()
