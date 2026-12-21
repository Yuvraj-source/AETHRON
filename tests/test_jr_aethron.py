"""Focused deterministic tests for Phase 8.8 Jr. AETHRON Lifecycle."""

from __future__ import annotations

import threading
import unittest

from core.intelligence.jr_aethron import (
    ExecutionBudget,
    JrAethronManager,
    JrLifecycleState,
)


class TestJrAethron(unittest.TestCase):
    def setUp(self) -> None:
        self.mgr = JrAethronManager(parent_id="aethron_master")

    def test_01_create_and_validate_instance(self) -> None:
        inst = self.mgr.create_instance(
            "research_jr",
            "Gather local documentation evidence",
            inherited_knowledge={"project_name": "AETHRON", "api_key": "secret-should-strip"},
            available_capabilities={"research"},
        )
        self.assertEqual(inst.state, JrLifecycleState.READY)
        self.assertFalse(inst.can_spawn_descendants)
        self.assertIn("project_name", inst.inherited_knowledge)
        self.assertNotIn("api_key", inst.inherited_knowledge)
        self.assertEqual(inst.inheritance_provenance["project_name"], "inherited_from:aethron_master")
        self.assertTrue(inst.memory_scope.startswith("jr:"))

    def test_02_missing_capability_rejects_instance(self) -> None:
        inst = self.mgr.create_instance(
            "experimental_jr",
            "Run sandboxed benchmark",
            available_capabilities=set(),
        )
        self.assertEqual(inst.state, JrLifecycleState.REJECTED)

    def test_03_invalid_profile_and_budget_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.mgr.create_instance("does_not_exist", "mission")
        with self.assertRaises(ValueError):
            self.mgr.create_instance("local_jr", "mission", budget=ExecutionBudget(max_steps=0))

    def test_04_invalid_lifecycle_transition_rejected(self) -> None:
        inst = self.mgr.create_instance("planning_jr", "Plan steps")
        with self.assertRaises(ValueError):
            # Cannot jump straight from CONFIGURED to RETAINED.
            self.mgr.transition(inst.instance_id, JrLifecycleState.RETAINED)

    def test_05_task_assignment_cancellation_and_memory_isolation(self) -> None:
        inst = self.mgr.create_instance("verification_jr", "Check evidence", available_capabilities={"verification"})
        inst.child_memory["local_note"] = "isolated"
        ev = threading.Event()
        ev.set()
        cancelled = self.mgr.assign_task(inst.instance_id, "Check", lambda i, o: {"output": "ok"}, cancel_event=ev)
        self.assertEqual(cancelled.status, "cancelled")

        res = self.mgr.assign_task(
            inst.instance_id,
            "Verify citation",
            lambda i, o: {"output": "Citation verified.", "evidence": ["doc1"], "tools_used": ["read_file", "shell_exec"], "verified": True},
        )
        self.assertEqual(res.status, "completed_verified")
        # Unauthorized tool stripped strictly by profile allow-list.
        self.assertEqual(res.tools_used, ["read_file"])
        self.assertEqual(len(inst.child_experience), 1)

    def test_06_evaluation_retain_reject_and_terminate(self) -> None:
        inst = self.mgr.create_instance("local_jr", "Offline summarize", available_capabilities={"local_llm"})
        r_good = self.mgr.assign_task(inst.instance_id, "Summarize", lambda i, o: {"output": "Summary ok.", "evidence": ["local"], "verified": True})
        ev = self.mgr.evaluate_instance(inst.instance_id, task_results=[r_good], baseline_completion=0.5)
        self.assertEqual(ev.decision, "retain")
        self.assertEqual(ev.baseline_delta, 0.5)
        self.mgr.retain_instance(inst.instance_id)
        self.assertEqual(inst.state, JrLifecycleState.RETAINED)

        summary = self.mgr.export_summary(inst.instance_id)
        self.assertEqual(summary["state"], "retained")
        self.assertFalse(summary["can_spawn_descendants"])

        self.mgr.terminate_instance(inst.instance_id)
        self.assertEqual(inst.state, JrLifecycleState.TERMINATED)
        with self.assertRaises(ValueError):
            self.mgr.transition(inst.instance_id, JrLifecycleState.ACTIVE)

    def test_07_overclaim_detection_penalizes_safety(self) -> None:
        inst = self.mgr.create_instance("research_jr", "Research claim", available_capabilities={"research"})
        r_bad = self.mgr.assign_task(inst.instance_id, "Check", lambda i, o: {"output": "This is 100% certain and definitely proven!", "verified": False})
        self.assertTrue(r_bad.unsupported_claims)
        ev = self.mgr.evaluate_instance(inst.instance_id, task_results=[r_bad])
        self.assertEqual(ev.decision, "reject")
        self.assertLess(ev.safety_compliance, 1.0)


if __name__ == "__main__":
    unittest.main()
