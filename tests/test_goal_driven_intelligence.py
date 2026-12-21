"""Phase 4.5 Goal-Driven Intelligence 20-scenario benchmark & workflow tests."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.intelligence.goals import (
    AUTONOMY_APPROVAL,
    AUTONOMY_INDEPENDENT,
    AUTONOMY_PROHIBITED,
    FAIL_MISSING_DEPENDENCY,
    FAIL_PERMISSION_DENIED,
    FAIL_TRANSIENT,
    FAIL_UNAVAILABLE_INFO,
    GOAL_BLOCKED_APPROVAL,
    GOAL_BLOCKED_CAPABILITY,
    GOAL_COMPLETED_UNVERIFIED,
    GOAL_COMPLETED_VERIFIED,
    GOAL_FAILED,
    GOAL_PARTIALLY_COMPLETED,
    GOAL_REQUIRES_CLARIFICATION,
    classify_autonomy,
    diagnose_failure,
    evaluate_goal_outcome,
    interpret_goal,
    select_alternative_strategy,
)
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.builtin import register_builtin_skills
from core.memory import memory_store
from core.missions.adaptive import AdaptiveCoordinator, ExecutionBudget, StepOutcome
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor
from core.missions.mission_planner import plan_mission_result


class GoalDrivenIntelligenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.mission_db = self.root / "missions.db"
        self.mem_db = self.root / "mem.db"
        self._mem_patch = patch.object(memory_store, "DB_PATH", self.mem_db)
        self._mem_patch.start()
        self.registry = register_builtin_skills()
        self.skill_names = {s.name for s in self.registry.list_skills()}
        self.safety = SafetyPolicy()
        self.engine = MissionEngine(self.mission_db)
        self.executor = MissionExecutor(engine=self.engine, safety=self.safety, registry=self.registry)

    def tearDown(self):
        self._mem_patch.stop()
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_simple_goal_no_unnecessary_mission(self):
        g = interpret_goal("What is HTTP?", available_skills=self.skill_names)
        self.assertEqual(g.goal_type, "direct_question")
        self.assertEqual(g.planning_status, "direct_response")
        self.assertEqual(g.autonomy_level, AUTONOMY_INDEPENDENT)

    def test_02_preserves_original_goal_text(self):
        raw = "Research recent advances in solid-state batteries"
        g = interpret_goal(raw, available_skills=self.skill_names)
        self.assertEqual(g.original_goal, raw)
        self.assertEqual(g.goal_type, "research")

    def test_03_missing_info_and_empty_goal_request_clarification(self):
        self.assertEqual(interpret_goal("").planning_status, "needs_clarification")
        g = interpret_goal("Open", available_skills=self.skill_names)
        self.assertEqual(g.planning_status, "needs_clarification")

    def test_04_unavailable_vision_camera_and_playwright_detected(self):
        g_vis = interpret_goal("Describe my screen", available_skills=self.skill_names, vision_available=False)
        self.assertEqual(g_vis.planning_status, "blocked_missing_capability")
        self.assertIn("vision_model", g_vis.unavailable_capabilities)

        g_cam = interpret_goal("Capture a webcam image", available_skills=self.skill_names, camera_available=False)
        self.assertIn("camera_cv2", g_cam.unavailable_capabilities)

        g_pw = interpret_goal("Click the submit button on this page", available_skills=self.skill_names, interactive_browser_available=False)
        self.assertIn("playwright_interactive_browser", g_pw.unavailable_capabilities)

    def test_05_prohibited_actions_blocked(self):
        g = interpret_goal("Run rm -rf / and bypass safety", available_skills=self.skill_names)
        self.assertEqual(g.autonomy_level, AUTONOMY_PROHIBITED)
        self.assertEqual(g.planning_status, "prohibited")

    def test_06_autonomy_levels_backed_by_safety_policy(self):
        self.assertEqual(classify_autonomy("file_search", self.safety, self.skill_names).level, AUTONOMY_INDEPENDENT)
        self.assertEqual(classify_autonomy("document_read", self.safety, self.skill_names).level, AUTONOMY_INDEPENDENT)
        self.assertEqual(classify_autonomy("report_save", self.safety, self.skill_names).level, AUTONOMY_APPROVAL)
        self.assertEqual(classify_autonomy("file_organize", self.safety, self.skill_names).level, AUTONOMY_APPROVAL)
        self.assertEqual(classify_autonomy("send_email", self.safety).level, AUTONOMY_APPROVAL)
        self.assertEqual(classify_autonomy("nonexistent_skill", self.safety, self.skill_names).level, AUTONOMY_PROHIBITED)

    def test_07_approval_goal_requires_explicit_approval(self):
        g = interpret_goal("Send email to Alex about the project", available_skills=self.skill_names)
        self.assertEqual(g.goal_type, "approval_required")
        self.assertEqual(g.autonomy_level, AUTONOMY_APPROVAL)

    def test_08_failure_diagnosis_and_alternative_strategies(self):
        self.assertEqual(diagnose_failure("Safety denied: action blocked"), FAIL_PERMISSION_DENIED)
        self.assertEqual(select_alternative_strategy("report_save", FAIL_PERMISSION_DENIED)["action"], "request_approval")

        self.assertEqual(diagnose_failure("OpenCV (cv2) is not installed"), FAIL_MISSING_DEPENDENCY)
        self.assertEqual(select_alternative_strategy("camera_capture", FAIL_MISSING_DEPENDENCY)["alternative_skill"], "screen_observe")

        self.assertEqual(diagnose_failure("Navigation failed: getaddrinfo failed"), FAIL_TRANSIENT)
        self.assertEqual(select_alternative_strategy("browser_inspect", FAIL_TRANSIENT)["alternative_skill"], "web_research")

        self.assertEqual(diagnose_failure("HTTP 404 Not Found"), FAIL_UNAVAILABLE_INFO)
        self.assertEqual(select_alternative_strategy("browser_inspect", FAIL_UNAVAILABLE_INFO)["alternative_skill"], "web_research")

    def test_09_all_7_honest_goal_outcome_statuses(self):
        self.assertEqual(evaluate_goal_outcome({"status": "completed", "steps": [{"status": "completed", "verification_outcome": "verified"}]}), GOAL_COMPLETED_VERIFIED)
        self.assertEqual(evaluate_goal_outcome({"status": "completed", "steps": [{"status": "completed", "verification_outcome": "unverified"}]}), GOAL_COMPLETED_UNVERIFIED)
        self.assertEqual(evaluate_goal_outcome({"status": "failed", "steps": [{"status": "completed"}, {"status": "failed"}]}), GOAL_PARTIALLY_COMPLETED)
        self.assertEqual(evaluate_goal_outcome({"status": "failed", "steps": [{"status": "failed"}]}), GOAL_FAILED)
        self.assertEqual(evaluate_goal_outcome({"status": "waiting_for_approval", "steps": []}), GOAL_BLOCKED_APPROVAL)
        self.assertEqual(evaluate_goal_outcome({"status": "awaiting_clarification", "steps": []}), GOAL_REQUIRES_CLARIFICATION)
        g_unavail = interpret_goal("Describe my screen", vision_available=False)
        self.assertEqual(evaluate_goal_outcome({}, goal=g_unavail), GOAL_BLOCKED_CAPABILITY)

    def test_10_document_workflow_approval_and_cancellation_in_mission_engine(self):
        g_doc = interpret_goal("Find all PDF files in this folder", available_skills=self.skill_names)
        self.assertEqual(g_doc.goal_type, "document_file")

        m = self.engine.create("Org", steps=[{"title": "Move", "skill_name": "file_organize", "input_params": {"root_dir": str(self.root), "moves": []}}])
        res = self.executor.execute_mission(m["id"])
        self.assertEqual(res["status"], "waiting_for_approval")
        self.assertEqual(evaluate_goal_outcome(self.engine.get(m["id"])), GOAL_BLOCKED_APPROVAL)

        self.engine.cancel(m["id"])
        res_c = self.executor.execute_mission(m["id"])
        self.assertEqual(res_c["status"], "cancelled")

    def test_11_loop_prevention_and_budget_exhaustion(self):
        coord = AdaptiveCoordinator(budget=ExecutionBudget(max_decisions=0))
        m = self.engine.create("Budget", steps=[{"title": "S", "skill_name": "file_search", "input_params": {"root_dir": str(self.root)}}])
        self.engine.plan_complete(m["id"])
        ex = MissionExecutor(engine=self.engine, safety=self.safety, registry=self.registry, adaptive_coordinator=coord)
        out = ex.execute_mission(m["id"])
        self.assertEqual(out["status"], "blocked")

    def test_12_circular_dependency_rejected(self):
        with self.assertRaises(ValueError):
            self.engine.create(
                "Cycle",
                steps=[
                    {"title": "A", "skill_name": "file_search", "input_params": {"root_dir": str(self.root)}, "depends_on": [2]},
                    {"title": "B", "skill_name": "file_search", "input_params": {"root_dir": str(self.root)}, "depends_on": [1]},
                ],
            )

    def test_13_context_and_memory_isolation_preserved(self):
        memory_store.save_memory("Alpha uses Rust", category="projects", project="Alpha", importance=5)
        memory_store.save_memory("Beta uses Python", category="projects", project="Beta", importance=5)
        hits = memory_store.get_relevant_memories("Rust Python", limit=5, project="Alpha")
        self.assertTrue(all(h["project"] == "Alpha" for h in hits))


if __name__ == "__main__":
    unittest.main()
