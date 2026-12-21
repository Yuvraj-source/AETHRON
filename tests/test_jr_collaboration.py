"""Focused deterministic tests for Phase 8.9 Parent–Jr. Cognitive Collaboration."""

from __future__ import annotations

import threading
import unittest

from core.intelligence.jr_collaboration import ParentJrCollaborator


class TestJrCollaboration(unittest.TestCase):
    def setUp(self) -> None:
        self.collab = ParentJrCollaborator(max_specialists=3)

    def test_01_selects_bounded_profiles(self) -> None:
        picked = self.collab.select_profiles_for_task("Research, plan, verify, and benchmark a fix")
        self.assertLessEqual(len(picked), 3)
        self.assertIn("research_jr", picked)
        self.assertIn("planning_jr", picked)
        self.assertIn("verification_jr", picked)

    def test_02_multi_jr_verified_collaboration_and_lessons(self) -> None:
        res = self.collab.collaborate(
            "Research and verify citation",
            lambda inst, obj: {"output": f"{inst.profile.profile_id} ok", "evidence": ["doc1"], "verified": True},
        )
        self.assertEqual(res.final_status, "completed_verified")
        self.assertTrue(res.verified)
        self.assertTrue(all(l.validation_status == "candidate" for l in res.candidate_lessons))
        self.assertTrue(all(l.confidence <= 0.45 for l in res.candidate_lessons))

    def test_03_unverified_child_never_promoted_to_verified(self) -> None:
        res = self.collab.collaborate(
            "Research claim",
            lambda inst, obj: {"output": "Looks fine maybe", "evidence": [], "verified": False},
        )
        self.assertEqual(res.final_status, "completed_unverified")
        self.assertFalse(res.verified)

    def test_04_disagreement_creates_pending_review_proposal(self) -> None:
        res = self.collab.collaborate(
            "Research and verify conflicting claim",
            lambda inst, obj: (
                {"output": "Claim is valid", "evidence": ["e1"], "verified": True}
                if inst.profile.profile_id == "research_jr"
                else {"output": "Claim is not supported", "evidence": ["e2"], "verified": False}
            ),
        )
        self.assertEqual(res.final_status, "conflict_unresolved")
        self.assertFalse(res.verified)
        self.assertTrue(res.disagreements)
        self.assertEqual(len(res.proposals), 1)
        prop = res.proposals[0]
        self.assertEqual(prop.status, "pending_review")

        self.collab.approve_proposal(prop.proposal_id)
        self.assertEqual(prop.status, "approved")
        self.collab.rollback_proposal(prop.proposal_id)
        self.assertEqual(prop.status, "rolled_back")

    def test_05_cancellation_respected(self) -> None:
        ev = threading.Event()
        ev.set()
        res = self.collab.collaborate("Research topic", lambda i, o: {"output": "x"}, cancel_event=ev)
        self.assertEqual(res.final_status, "cancelled")
        self.assertFalse(res.verified)

    def test_06_compare_approaches_outputs_all_three(self) -> None:
        cmp = self.collab.compare_approaches(
            "Research and verify data",
            parent_baseline_fn=lambda o: {"status": "completed_unverified", "verified": False},
            specialist_executor_fn=lambda i, o: {"output": "checked", "evidence": ["e1"], "verified": True},
        )
        self.assertFalse(cmp["parent_baseline"]["verified"])
        self.assertTrue(cmp["single_jr"]["verified"])
        self.assertTrue(cmp["multi_jr"]["verified"])


if __name__ == "__main__":
    unittest.main()
