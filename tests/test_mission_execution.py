"""Comprehensive tests for AETHRON Phase 2.4 Mission Execution Engine.

Mocked tests use in-memory fakes so no Ollama server or real system
calls are required. Real integration tests use the live Ollama provider
and actual SQLite persistence.
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from core.intelligence.safety import SafetyPolicy, DEFAULT_SAFETY_POLICY
from core.intelligence.skills.base import Skill, SkillResult
from core.intelligence.skills.registry import SkillRegistry
from core.intelligence.skills.builtin import register_builtin_skills
from core.missions.mission_engine import MissionEngine
from core.missions.mission_store import MISSION_STATUSES, STEP_STATUSES
from core.missions.mission_executor import MissionExecutor, MAX_STEP_RETRIES


# ---------------------------------------------------------------------------
# Mock skill for testing
# ---------------------------------------------------------------------------

class _MockSkill(Skill):
    """Skill that returns a configurable result."""

    def __init__(self, name="mock_skill", description="A mock skill",
                 permission_category="read_only", should_fail=False,
                 should_verify_fail=False, execution_count=None):
        self._name = name
        self._description = description
        self._permission_category = permission_category
        self._should_fail = should_fail
        self._should_verify_fail = should_verify_fail
        self._execution_count = execution_count if execution_count is not None else []
        self.last_params = None

    @property
    def name(self):
        return self._name

    @property
    def description(self):
        return self._description

    @property
    def permission_category(self):
        return self._permission_category

    def validate_input(self, params):
        return isinstance(params, dict)

    def execute(self, params):
        self.last_params = params
        self._execution_count.append(params)
        if self._should_fail:
            return SkillResult(
                success=False, output="", error="mock failure",
                verified=False,
            )
        return SkillResult(
            success=True, output=f"mock result for {self._name}",
            verified=not self._should_verify_fail,
        )

    def verify(self, params, result):
        return not self._should_verify_fail and result.success


class _FailingSkill(Skill):
    """Skill that raises an exception on execute."""

    @property
    def name(self):
        return "failing_skill"

    @property
    def description(self):
        return "A skill that raises"

    @property
    def permission_category(self):
        return "destructive"

    def validate_input(self, params):
        return True

    def execute(self, params):
        raise RuntimeError("skill exploded")


# ---------------------------------------------------------------------------
# Skill framework tests
# ---------------------------------------------------------------------------

class SkillRegistryTests(unittest.TestCase):
    """Skill registration, discovery, and execution."""

    def setUp(self):
        self.registry = SkillRegistry()

    def test_register_and_get(self):
        skill = _MockSkill(name="test_skill")
        self.registry.register(skill)
        self.assertTrue(self.registry.has("test_skill"))
        self.assertIs(self.registry.get("test_skill"), skill)

    def test_list_by_category(self):
        read_skill = _MockSkill(name="read_skill", permission_category="read_only")
        dest_skill = _MockSkill(name="dest_skill", permission_category="destructive")
        self.registry.register(read_skill)
        self.registry.register(dest_skill)
        read_only = self.registry.list_by_category("read_only")
        self.assertEqual(len(read_only), 1)
        self.assertEqual(read_only[0].name, "read_skill")

    def test_execute_unknown_skill(self):
        result = self.registry.execute("nonexistent", {})
        self.assertFalse(result.success)
        self.assertIn("not registered", result.error)

    def test_builtin_skills_registered(self):
        registry = SkillRegistry()
        register_builtin_skills(registry)
        names = [s.name for s in registry.list_skills()]
        self.assertIn("system_status", names)
        self.assertIn("app_open", names)
        self.assertIn("screenshot", names)

    def test_input_validation_rejects_bad_params(self):
        skill = _MockSkill(name="validating_skill")
        # Override validate_input to be strict
        original = skill.validate_input
        def strict_validate(params):
            return isinstance(params, dict) and "required_key" in params
        skill.validate_input = strict_validate
        self.registry.register(skill)
        result = self.registry.execute("validating_skill", {"wrong": "param"})
        self.assertFalse(result.success)
        self.assertIn("Invalid input", result.error)


# ---------------------------------------------------------------------------
# Safety and approval tests
# ---------------------------------------------------------------------------

class SafetyApprovalTests(unittest.TestCase):
    """Approval workflow: grant, validate, expire, invalidate."""

    def setUp(self):
        self.policy = SafetyPolicy(approval_ttl_seconds=600)

    def test_destructive_denied_without_approval(self):
        result = self.policy.validate_tool_execution("app_open",
                                                     params={"target": "notepad"})
        self.assertFalse(result["allowed"])
        self.assertTrue(result["approval_required"])

    def test_destructive_approved_with_user_approved_flag(self):
        result = self.policy.validate_tool_execution("app_open",
                                                     user_approved=True,
                                                     params={"target": "notepad"})
        self.assertTrue(result["allowed"])

    def test_approval_bound_to_params(self):
        self.policy.grant_approval("app_open", params={"target": "notepad"})
        # Same params: valid
        self.assertTrue(self.policy.is_approval_valid(
            "app_open", {"target": "notepad"}))
        # Different params: invalid
        self.assertFalse(self.policy.is_approval_valid(
            "app_open", {"target": "calculator"}))

    def test_approval_expires(self):
        short_policy = SafetyPolicy(approval_ttl_seconds=1)
        short_policy.grant_approval("app_open", params={"target": "notepad"})
        self.assertTrue(short_policy.is_approval_valid(
            "app_open", {"target": "notepad"}))
        time.sleep(1.1)
        self.assertFalse(short_policy.is_approval_valid(
            "app_open", {"target": "notepad"}))

    def test_invalidate_approval(self):
        self.policy.grant_approval("app_open", params={"target": "notepad"})
        self.assertTrue(self.policy.invalidate_approval("app_open"))
        self.assertFalse(self.policy.is_approval_valid(
            "app_open", {"target": "notepad"}))
        # Invalidate again returns False
        self.assertFalse(self.policy.invalidate_approval("app_open"))

    def test_read_only_no_approval_needed(self):
        result = self.policy.validate_tool_execution("system_status")
        self.assertTrue(result["allowed"])
        self.assertFalse(result["approval_required"])

    def test_unknown_action_denied(self):
        result = self.policy.validate_tool_execution("launch_missiles")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["category"], "unknown")

    def test_safety_bypass_attempt(self):
        """Provider cannot bypass safety by claiming approval internally."""
        # Simply calling validate with user_approved=False should deny
        result = self.policy.validate_tool_execution(
            "app_close", user_approved=False, params={"target": "notepad"}
        )
        self.assertFalse(result["allowed"])
        # Even with valid params but no approval, still denied
        result = self.policy.validate_tool_execution(
            "app_close", user_approved=False, params={"target": "calculator"}
        )
        self.assertFalse(result["allowed"])

    def test_clear_expired_approvals(self):
        short_policy = SafetyPolicy(approval_ttl_seconds=1)
        short_policy.grant_approval("app_open", params={"target": "notepad"})
        short_policy.grant_approval("screenshot", params={})
        time.sleep(1.1)
        count = short_policy.clear_expired_approvals()
        self.assertEqual(count, 2)
        self.assertEqual(len(short_policy.list_approvals()), 0)


# ---------------------------------------------------------------------------
# Mission execution tests (mocked)
# ---------------------------------------------------------------------------

class MissionExecutionTests(unittest.TestCase):
    """Step execution with mocked skills and safety."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_missions.db"
        self.engine = MissionEngine(self.db_path)
        self.registry = SkillRegistry()
        self.safety = SafetyPolicy()
        self.executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )

    def tearDown(self):
        import gc
        gc.collect()

    def _create_mission(self, steps, requires_approval=False):
        return self.engine.create(
            "Test mission", "A test mission",
            steps=steps, requires_approval=requires_approval
        )

    def test_execute_read_only_step(self):
        self.registry.register(_MockSkill(name="mock_read"))
        mission = self._create_mission([
            {"title": "Read something", "description": "Read data",
             "requires_approval": False}
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        # A registered read-only skill needs no approval and no hardcoded
        # safety-policy entry.
        self.engine.update_step_details(
            step_id, skill_name="mock_read", input_params={}
        )
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["skill"], "mock_read")
        self.assertEqual(
            self.engine.get_step(step_id)["approval_status"], "pending"
        )

    def test_execute_destructive_requires_approval(self):
        self.registry.register(_MockSkill(
            name="mock_destructive", permission_category="destructive"
        ))
        mission = self._create_mission([
            {"title": "Destroy something", "description": "Destroy data",
             "requires_approval": True}
        ], requires_approval=True)
        self.engine.plan_complete(mission["id"])
        # Without approval, should go to waiting_for_approval
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "waiting_for_approval")

        # Set skill and params BEFORE approval
        step = mission["steps"][0]
        self.engine.update_step_details(
            step["id"], skill_name="mock_destructive",
            input_params={"target": "notepad"}
        )
        # Grant approval and execute
        self.executor.approve_step(
            mission["id"], step["id"],
            params={"target": "notepad"}
        )
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "completed")

    def test_approval_invalidated_on_param_change(self):
        calls = []
        self.registry.register(_MockSkill(
            name="mock_destructive", permission_category="destructive",
            execution_count=calls,
        ))
        mission = self._create_mission([
            {"title": "Destroy something", "description": "Destroy data",
             "requires_approval": True}
        ], requires_approval=True)
        self.engine.plan_complete(mission["id"])
        step = mission["steps"][0]

        # Set skill and params BEFORE approval.
        self.engine.update_step_details(
            step["id"], skill_name="mock_destructive",
            input_params={"target": "notepad"}
        )
        self.executor.approve_step(
            mission["id"], step["id"],
            params={"target": "notepad"}
        )
        self.assertEqual(
            self.engine.get_step(step["id"])["approval_status"], "approved"
        )

        # Change params to calculator - approval must be invalidated and
        # the step must return to the approval-required state, not execute.
        self.engine.update_step_details(
            step["id"], skill_name="mock_destructive",
            input_params={"target": "calculator"}
        )
        self.assertEqual(
            self.engine.get_step(step["id"])["approval_status"], "pending"
        )
        self.assertEqual(
            self.engine.get_step(step["id"])["approval_params_hash"], None
        )
        self.assertEqual(
            self.engine.get(mission["id"])["status"], "waiting_for_approval"
        )

        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "waiting_for_approval")
        self.assertIn("requires explicit confirmation", result["reason"])
        # The old approval must not have executed the old or new action.
        self.assertEqual(calls, [])

        # A fresh approval for the new parameters authorizes the new action.
        self.executor.approve_step(
            mission["id"], step["id"],
            params={"target": "calculator"}
        )
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(calls, [{"target": "calculator"}])

    def test_approval_invalidated_on_skill_change(self):
        calls = []
        self.registry.register(_MockSkill(
            name="mock_destructive", permission_category="destructive",
            execution_count=calls,
        ))
        self.registry.register(_MockSkill(
            name="other_destructive", permission_category="destructive",
            execution_count=calls,
        ))
        mission = self._create_mission([
            {"title": "Destroy something", "description": "Destroy data",
             "requires_approval": True}
        ], requires_approval=True)
        self.engine.plan_complete(mission["id"])
        step = mission["steps"][0]
        self.engine.update_step_details(
            step["id"], skill_name="mock_destructive",
            input_params={"target": "notepad"}
        )
        self.executor.approve_step(mission["id"], step["id"])
        self.engine.update_step_details(
            step["id"], skill_name="other_destructive",
            input_params={"target": "notepad"}
        )
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "waiting_for_approval")
        self.assertEqual(calls, [])
        self.assertEqual(self.engine.get_step(step["id"])["status"], "pending")

    def test_approve_requires_details_set_first(self):
        self.registry.register(_MockSkill(
            name="mock_destructive", permission_category="destructive"
        ))
        mission = self._create_mission([
            {"title": "Destroy something", "description": "Destroy data",
             "requires_approval": True}
        ], requires_approval=True)
        self.engine.plan_complete(mission["id"])
        step = mission["steps"][0]

        # Approval must never be requested before skill/params exist.
        result = self.executor.approve_step(mission["id"], step["id"])
        self.assertIn("no assigned skill", result["error"].lower())
        self.assertEqual(
            self.engine.get_step(step["id"])["approval_status"], "pending"
        )

        self.engine.update_step_details(
            step["id"], skill_name="mock_destructive",
            input_params={"target": "notepad"}
        )
        result = self.executor.approve_step(mission["id"], step["id"])
        self.assertEqual(result["status"], "approved")

    def test_step_approval_is_not_shared_between_missions(self):
        calls = []
        self.registry.register(_MockSkill(
            name="mock_destructive", permission_category="destructive",
            execution_count=calls,
        ))
        mission_a = self._create_mission(
            [{"title": "A", "description": "A", "requires_approval": True}],
            requires_approval=True,
        )
        mission_b = self._create_mission(
            [{"title": "B", "description": "B", "requires_approval": True}],
            requires_approval=True,
        )
        self.engine.plan_complete(mission_a["id"])
        self.engine.plan_complete(mission_b["id"])

        step_a = mission_a["steps"][0]
        step_b = mission_b["steps"][0]
        for mission, step in (
            (mission_a, step_a), (mission_b, step_b)
        ):
            self.engine.update_step_details(
                step["id"], skill_name="mock_destructive",
                input_params={"target": "notepad"},
            )

        # Approve only mission A's exact step.
        self.executor.approve_step(mission_a["id"], step_a["id"])
        result = self.executor.execute_next_step(mission_b["id"])
        self.assertEqual(result["status"], "waiting_for_approval")
        self.assertEqual(calls, [])

        # Approve mission B's step and execute it.
        self.executor.approve_step(mission_b["id"], step_b["id"])
        result = self.executor.execute_next_step(mission_b["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], {"target": "notepad"})

    def test_approval_required_is_not_execution_failure(self):
        calls = []
        self.registry.register(_MockSkill(
            name="mock_destructive", permission_category="destructive",
            execution_count=calls,
        ))
        mission = self._create_mission([
            {"title": "Destroy something", "description": "Destroy data",
             "requires_approval": True}
        ], requires_approval=False)
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id, skill_name="mock_destructive",
            input_params={"target": "notepad"}
        )

        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "waiting_for_approval")
        self.assertNotEqual(result["status"], "failed")
        self.assertEqual(calls, [])
        self.assertEqual(self.engine.get_step(step_id)["status"], "pending")
        self.assertEqual(self.engine.get(mission["id"])["status"],
                         "waiting_for_approval")

        self.executor.approve_step(mission["id"], step_id)
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(calls), 1)

    def test_expired_step_approval_returns_to_waiting(self):
        calls = []
        self.safety.approval_ttl_seconds = 1
        self.registry.register(_MockSkill(
            name="mock_destructive", permission_category="destructive",
            execution_count=calls,
        ))
        mission = self._create_mission([
            {"title": "Destroy something", "description": "Destroy data",
             "requires_approval": True}
        ], requires_approval=True)
        self.engine.plan_complete(mission["id"])
        step = mission["steps"][0]
        self.engine.update_step_details(
            step["id"], skill_name="mock_destructive",
            input_params={"target": "notepad"}
        )
        self.executor.approve_step(mission["id"], step["id"])
        time.sleep(1.1)

        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "waiting_for_approval")
        self.assertEqual(calls, [])
        self.assertEqual(self.engine.get_step(step["id"])["status"], "pending")
        self.assertEqual(self.engine.get(mission["id"])["status"],
                         "waiting_for_approval")

    def test_step_execution_failure(self):
        # A destructive failure must fail immediately (no retry), with a
        # valid initial approval so the failure is not an approval wait.
        calls = []
        self.registry.register(_MockSkill(
            name="mock_fail", permission_category="destructive",
            should_fail=True, execution_count=calls,
        ))
        mission = self._create_mission([
            {"title": "Fail step", "description": "This will fail",
             "requires_approval": False}
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id, skill_name="mock_fail", input_params={"target": "x"}
        )
        self.executor.approve_step(mission["id"], step_id)
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "execution_failed")
        self.assertEqual(result["error"], "mock failure")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.engine.get_step(step_id)["status"], "failed")
        self.assertEqual(self.engine.get(mission["id"])["status"], "failed")

    def test_read_only_failure_exhausts_retries_and_fails(self):
        calls = []
        self.registry.register(_MockSkill(
            name="read_only_fail", should_fail=True, execution_count=calls,
        ))
        mission = self._create_mission([
            {"title": "Read-only failure", "description": "Retries then fails",
             "requires_approval": False}
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id, skill_name="read_only_fail", input_params={}
        )

        for _ in range(MAX_STEP_RETRIES):
            result = self.executor.execute_next_step(mission["id"])
            self.assertEqual(result["status"], "retry")

        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "execution_failed")
        self.assertEqual(len(calls), MAX_STEP_RETRIES + 1)
        self.assertEqual(self.engine.get_step(step_id)["status"], "failed")
        self.assertEqual(self.engine.get(mission["id"])["status"], "failed")

    def test_skill_exception_handled_gracefully(self):
        self.registry.register(_FailingSkill())
        mission = self._create_mission([
            {"title": "Failing skill", "description": "Raises exception",
             "requires_approval": False}
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id, skill_name="failing_skill", input_params={}
        )
        # failing_skill is destructive, so it requires an explicit,
        # step-bound approval before it may run.
        self.executor.approve_step(mission["id"], step_id)
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "execution_failed")
        self.assertIn("skill exploded", result.get("error", ""))
        self.assertEqual(self.engine.get_step(step_id)["status"], "failed")
        self.assertEqual(self.engine.get(mission["id"])["status"], "failed")

    def test_bounded_retry_for_read_only(self):
        call_count = []
        skill = _MockSkill(name="retry_skill", should_fail=True,
                           execution_count=call_count)
        self.registry.register(skill)
        mission = self._create_mission([
            {"title": "Retry step", "description": "Will retry",
             "requires_approval": False}
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id, skill_name="retry_skill", input_params={}
        )

        # First execution: fail, retry (step returns to pending).
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "retry")
        self.assertEqual(result["retry_count"], 1)
        self.assertEqual(self.engine.get_step(step_id)["status"], "pending")
        self.assertEqual(self.engine.get(mission["id"])["status"], "running")

        # Second execution: fail again, retry
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "retry")
        self.assertEqual(result["retry_count"], 2)

        # Third execution: fail, max retries exceeded -> failed
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "execution_failed")
        self.assertEqual(len(call_count), MAX_STEP_RETRIES + 1)
        self.assertEqual(self.engine.get_step(step_id)["status"], "failed")
        self.assertEqual(self.engine.get(mission["id"])["status"], "failed")

    def test_no_retry_for_destructive_after_failure(self):
        call_count = []
        skill = _MockSkill(
            name="destructive_fail", permission_category="destructive",
            should_fail=True, execution_count=call_count
        )
        self.registry.register(skill)
        mission = self._create_mission([
            {"title": "Destructive fail", "description": "No retry",
             "requires_approval": False}
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id,
            skill_name="destructive_fail", input_params={"target": "x"}
        )
        # Valid initial approval: the test is about retry policy, not
        # about whether the destructive action may run at all.
        self.executor.approve_step(mission["id"], step_id)
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "execution_failed")
        # Destructive actions should only be attempted once
        self.assertEqual(len(call_count), 1)
        self.assertEqual(self.engine.get_step(step_id)["status"], "failed")
        self.assertEqual(self.engine.get(mission["id"])["status"], "failed")

    def test_verification_failure_blocks_completion(self):
        calls = []
        self.registry.register(_MockSkill(
            name="unverified", should_verify_fail=True,
            execution_count=calls,
        ))
        mission = self._create_mission([
            {"title": "Unverified step", "description": "Verification fails",
             "requires_approval": False}
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            mission["steps"][0]["id"],
            skill_name="unverified", input_params={}
        )
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "verification_failed")
        # The handler did run; verification is what blocked completion.
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.engine.get_step(step_id)["status"], "failed")
        self.assertEqual(self.engine.get(mission["id"])["status"], "failed")
        summary = self.executor.mission_summary(mission["id"])
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["completed"], 0)
        self.assertEqual(summary["failed"], 1)

    def test_unknown_skill_not_available(self):
        mission = self._create_mission([
            {"title": "Unknown skill", "description": "No such skill",
             "requires_approval": False}
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        # No skill assigned, and no match found
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "failed")

    def test_mission_summary(self):
        self.registry.register(_MockSkill(name="summary_skill"))
        mission = self._create_mission([
            {"title": "Step one", "description": "First step",
             "requires_approval": False},
            {"title": "Step two", "description": "Second step",
             "requires_approval": False},
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        # Execute first step
        self.engine.update_step_details(
            mission["steps"][0]["id"],
            skill_name="summary_skill", input_params={}
        )
        self.executor.execute_next_step(mission["id"])
        summary = self.executor.mission_summary(mission["id"])
        self.assertEqual(summary["status"], "running")
        self.assertEqual(summary["completed"], 1)
        self.assertEqual(summary["pending"], 1)
        self.assertEqual(summary["total_steps"], 2)


# ---------------------------------------------------------------------------
# Mission lifecycle tests
# ---------------------------------------------------------------------------

class MissionLifecycleTests(unittest.TestCase):
    """Pause, resume, cancel, and status transitions."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_missions.db"
        self.engine = MissionEngine(self.db_path)
        self.registry = SkillRegistry()
        self.safety = SafetyPolicy()
        self.executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )

    def _create_mission(self, steps, requires_approval=False):
        return self.engine.create(
            "Test mission", "A test mission",
            steps=steps, requires_approval=requires_approval
        )

    def tearDown(self):
        import gc
        gc.collect()

    def test_recover_clears_approval_and_requires_fresh_approval(self):
        calls = []
        self.registry.register(_MockSkill(
            name="mock_destructive", permission_category="destructive",
            execution_count=calls,
        ))
        mission = self._create_mission([
            {"title": "Crash before completion",
             "description": "Interrupted destructive step",
             "requires_approval": False},
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id, skill_name="mock_destructive",
            input_params={"target": "notepad"}
        )
        self.executor.approve_step(mission["id"], step_id)
        self.engine.start_step(step_id)

        # Simulate a crash/restart while the step was RUNNING.
        recovered = self.engine.recover()
        self.assertIn(mission["id"], recovered)
        mission = self.engine.get(mission["id"])
        step = self.engine.get_step(step_id)
        self.assertEqual(mission["status"], "paused")
        self.assertEqual(step["status"], "pending")
        self.assertEqual(step["approval_status"], "pending")
        self.assertIsNone(step["approval_params_hash"])

        # Paused missions do not execute automatically.
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "paused")
        self.assertEqual(calls, [])

        # Explicit resume does not replay the old approval.
        self.engine.start(mission["id"])
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "waiting_for_approval")
        self.assertEqual(calls, [])

        # A fresh, bound approval authorizes exactly one execution.
        self.executor.approve_step(mission["id"], step_id)
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], {"target": "notepad"})

    def test_registered_readonly_cannot_widen_hardcoded_destructive(self):
        # Same action name, but the registry claims read_only. The hardcoded
        # policy is authoritative and remains destructive.
        self.registry.register(_MockSkill(
            name="app_open", permission_category="read_only",
        ))
        mission = self._create_mission([
            {"title": "Open notepad", "description": "Open notepad",
             "requires_approval": False},
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id, skill_name="app_open",
            input_params={"target": "notepad"},
        )
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "waiting_for_approval")
        self.assertEqual(
            self.engine.get_step(step_id)["status"], "pending"
        )

    def test_unregistered_action_is_not_executed(self):
        # system_status is known to the safety policy, but the skill is not
        # registered, so it must remain restricted.
        mission = self._create_mission([
            {"title": "System status", "description": "Get system status",
             "requires_approval": False},
        ])
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id, skill_name="system_status", input_params={}
        )
        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "skill_not_registered")
        self.assertEqual(self.engine.get_step(step_id)["status"], "failed")

    def test_statuses_exist(self):
        self.assertIn("queued", MISSION_STATUSES)
        self.assertIn("planned", MISSION_STATUSES)
        self.assertIn("waiting_for_approval", MISSION_STATUSES)
        self.assertIn("running", MISSION_STATUSES)
        self.assertIn("completed", MISSION_STATUSES)
        self.assertIn("failed", MISSION_STATUSES)
        self.assertIn("paused", MISSION_STATUSES)
        self.assertIn("cancelled", MISSION_STATUSES)

    def test_pause_and_resume(self):
        mission = self.engine.create(
            "Lifecycle test", steps=[
                {"title": "Step 1", "description": "First", "requires_approval": False},
            ]
        )
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        self.engine.pause(mission["id"])
        mission = self.engine.get(mission["id"])
        self.assertEqual(mission["status"], "paused")

        self.engine.start(mission["id"])
        mission = self.engine.get(mission["id"])
        self.assertEqual(mission["status"], "running")

    def test_cancel(self):
        mission = self.engine.create(
            "Cancel test", steps=[
                {"title": "Step 1", "description": "First", "requires_approval": False},
            ]
        )
        self.engine.cancel(mission["id"])
        mission = self.engine.get(mission["id"])
        self.assertEqual(mission["status"], "cancelled")

    def test_persistent_state_across_restart(self):
        """Mission state persists in SQLite across engine instances."""
        mission = self.engine.create(
            "Persistence test", steps=[
                {"title": "Step 1", "description": "First", "requires_approval": False},
            ],
            requires_approval=False
        )
        mission_id = mission["id"]
        self.engine.plan_complete(mission_id)
        self.engine.approve_mission(mission_id)

        # Create a new engine instance pointing to the same DB
        engine2 = MissionEngine(self.db_path)
        mission2 = engine2.get(mission_id)
        self.assertEqual(mission2["status"], "running")

        # A step may only be completed after it has entered RUNNING.
        step = mission2["steps"][0]
        with self.assertRaises(ValueError):
            engine2.complete_step(step["id"], "Too early")

        engine2.start_step(step["id"])
        engine2.complete_step(step["id"], "Done")
        mission3 = engine2.get(mission_id)
        self.assertEqual(mission3["status"], "completed")
        self.assertEqual(mission3["steps"][0]["result"], "Done")

    def test_resume_does_not_repeat_completed_step(self):
        calls = []
        registry = SkillRegistry()
        registry.register(_MockSkill(
            name="once_skill", execution_count=calls,
        ))
        safety = SafetyPolicy()
        executor = MissionExecutor(
            engine=self.engine, safety=safety, registry=registry
        )
        mission = self.engine.create(
            "Run once", "Once",
            steps=[{"title": "Run once", "description": "Once",
                    "requires_approval": False}],
            requires_approval=False,
        )
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])
        step_id = mission["steps"][0]["id"]
        self.engine.update_step_details(
            step_id, skill_name="once_skill", input_params={}
        )
        executor.execute_next_step(mission["id"])
        self.assertEqual(len(calls), 1)

        # New engine/executor against the same persisted state must not
        # re-execute the completed step.
        engine2 = MissionEngine(self.db_path)
        executor2 = MissionExecutor(
            engine=engine2, safety=safety, registry=registry
        )
        result = executor2.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(calls), 1)


# ---------------------------------------------------------------------------
# Real integration tests (Ollama + SQLite)
# ---------------------------------------------------------------------------

class RealMissionIntegrationTests(unittest.TestCase):
    """Real integration tests with live skills and SQLite."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_missions.db"
        self.engine = MissionEngine(self.db_path)
        self.registry = SkillRegistry()
        register_builtin_skills(self.registry)
        self.safety = SafetyPolicy()
        self.executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )

    def tearDown(self):
        import gc
        gc.collect()

    def test_real_system_status_skill(self):
        """Real system_status skill returns actual system info."""
        result = self.registry.execute("system_status", {})
        self.assertTrue(result.success)
        self.assertIn("Operating system", result.output)
        self.assertTrue(result.verified)

    def test_real_date_time_skill(self):
        """Real date_time skill returns current time/date."""
        result = self.registry.execute("date_time", {"kind": "time"})
        self.assertTrue(result.success)
        self.assertIn("time", result.output.lower())

    def test_real_end_to_end_mission(self):
        """Full mission lifecycle with real skills."""
        mission = self.engine.create(
            "Real system check", "Check system status",
            steps=[
                {"title": "Check system status",
                 "description": "Get current system status",
                 "requires_approval": False},
            ],
            requires_approval=False,
        )
        self.engine.plan_complete(mission["id"])
        self.engine.approve_mission(mission["id"])

        result = self.executor.execute_next_step(mission["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["skill"], "system_status")
        self.assertIn("Operating system", result["output"])

        summary = self.executor.mission_summary(mission["id"])
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["completed"], 1)

    def test_real_destructive_requires_approval(self):
        """Real app_open requires approval before its handler runs."""
        mission = self.engine.create(
            "Real app open", "Open notepad",
            steps=[
                {"title": "Open Notepad",
                 "description": "Open the Notepad application",
                 "requires_approval": True},
            ],
            requires_approval=True,
        )
        self.engine.plan_complete(mission["id"])

        with patch(
            "core.intelligence.skills.builtin._sys_handle",
            return_value="Opening notepad.",
        ) as handler:
            # Without approval: waiting, handler must not run.
            result = self.executor.execute_next_step(mission["id"])
            self.assertEqual(result["status"], "waiting_for_approval")
            handler.assert_not_called()

            # Set skill and params BEFORE approval.
            step = mission["steps"][0]
            self.engine.update_step_details(
                step["id"], skill_name="app_open",
                input_params={"target": "notepad"}
            )
            self.executor.approve_step(mission["id"], step["id"])
            result = self.executor.execute_next_step(mission["id"])
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["skill"], "app_open")
            handler.assert_called_once()


if __name__ == "__main__":
    unittest.main()
