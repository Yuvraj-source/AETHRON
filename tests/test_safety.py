"""Unit tests for the AETHRON safety / permission policy."""

import unittest

from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy


class SafetyPolicyTests(unittest.TestCase):
    """Read-only actions proceed; destructive and external actions need approval."""

    def test_read_only_actions_permitted(self):
        for action in ("system_status", "date_time", "memory_recall", "mission_list"):
            result = DEFAULT_SAFETY_POLICY.validate_tool_execution(action)
            self.assertTrue(result["allowed"], action)
            self.assertIn("Read-only", result["reason"])

    def test_destructive_actions_require_approval(self):
        for action in ("app_close", "memory_delete", "mission_cancel", "screenshot"):
            result = DEFAULT_SAFETY_POLICY.validate_tool_execution(action, user_approved=False)
            self.assertFalse(result["allowed"], action)
            self.assertIn("confirmation", result["reason"].lower())
            # Approved version is permitted.
            result_approved = DEFAULT_SAFETY_POLICY.validate_tool_execution(action, user_approved=True)
            self.assertTrue(result_approved["allowed"], action)

    def test_external_communication_always_requires_approval(self):
        for action in ("send_email", "purchase", "payment"):
            result = DEFAULT_SAFETY_POLICY.validate_tool_execution(action, user_approved=False)
            self.assertFalse(result["allowed"], action)
            self.assertTrue(DEFAULT_SAFETY_POLICY.requires_approval(action))

    def test_unknown_action_denied(self):
        result = DEFAULT_SAFETY_POLICY.validate_tool_execution("launch_missiles")
        self.assertFalse(result["allowed"])
        self.assertIn("not a recognized", result["reason"].lower())

    def test_declared_read_only_unknown_action_permitted(self):
        result = DEFAULT_SAFETY_POLICY.validate_tool_execution(
            "custom_memory_query",
            declared_category="read_only",
        )
        self.assertTrue(result["allowed"])
        self.assertFalse(result["approval_required"])

    def test_declared_destructive_requires_approval_even_for_known_read_only(self):
        # A registry cannot widen a hardcoded read-only action to bypass
        # destructive requirements; escalation goes the other way only.
        result = DEFAULT_SAFETY_POLICY.validate_tool_execution(
            "system_status",
            declared_category="destructive",
        )
        self.assertFalse(result["allowed"])
        self.assertTrue(result["approval_required"])
        self.assertEqual(result["category"], "destructive")

    def test_declared_read_only_cannot_narrow_hardcoded_destructive(self):
        result = DEFAULT_SAFETY_POLICY.validate_tool_execution(
            "app_open",
            declared_category="read_only",
        )
        self.assertFalse(result["allowed"])
        self.assertTrue(result["approval_required"])
        self.assertEqual(result["category"], "destructive")

    def test_step_scoped_approval_binding(self):
        policy = SafetyPolicy(approval_ttl_seconds=600)
        mission_id, step_id = "mission-1", "step-1"
        policy.grant_step_approval(
            mission_id, step_id, "app_open", {"target": "notepad"}
        )
        self.assertTrue(
            policy.is_step_approval_valid(
                mission_id, step_id, "app_open", {"target": "notepad"}
            )
        )
        # Different params for the same step/mission: invalid.
        self.assertFalse(
            policy.is_step_approval_valid(
                mission_id, step_id, "app_open", {"target": "calculator"}
            )
        )
        # Same action/params but different step/mission: invalid.
        self.assertFalse(
            policy.is_step_approval_valid(
                "mission-2", step_id, "app_open", {"target": "notepad"}
            )
        )
        self.assertFalse(
            policy.is_step_approval_valid(
                mission_id, "step-2", "app_open", {"target": "notepad"}
            )
        )
        # Invalidation removes the step approval.
        self.assertTrue(policy.invalidate_step_approval(mission_id, step_id))
        self.assertFalse(
            policy.is_step_approval_valid(
                mission_id, step_id, "app_open", {"target": "notepad"}
            )
        )
        self.assertFalse(policy.invalidate_step_approval(mission_id, step_id))

    def test_categorize_uses_declared_category_for_unknown_actions(self):
        self.assertEqual(
            DEFAULT_SAFETY_POLICY.categorize("custom_memory_query"),
            "unknown",
        )
        self.assertEqual(
            DEFAULT_SAFETY_POLICY.categorize(
                "custom_memory_query", declared_category="read_only"
            ),
            "read_only",
        )
        self.assertEqual(
            DEFAULT_SAFETY_POLICY.categorize(
                "app_open", declared_category="read_only"
            ),
            "destructive",
        )

    def test_categorize(self):
        self.assertEqual(DEFAULT_SAFETY_POLICY.categorize("system_status"), "read_only")
        self.assertEqual(DEFAULT_SAFETY_POLICY.categorize("app_close"), "destructive")
        self.assertEqual(DEFAULT_SAFETY_POLICY.categorize("send_email"), "external_communication")
        self.assertEqual(DEFAULT_SAFETY_POLICY.categorize("weird_action"), "unknown")

    def test_custom_approval_set(self):
        policy = SafetyPolicy(require_approval_for={"custom_action"})
        self.assertTrue(policy.requires_approval("custom_action"))
        self.assertFalse(policy.requires_approval("system_status"))


if __name__ == "__main__":
    unittest.main()
