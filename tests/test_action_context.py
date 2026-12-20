import unittest

from core.intelligence.action_context import (
    remember_successful_open,
    resolve_follow_up,
    reset_context,
)


class ActionContextTests(unittest.TestCase):

    def setUp(self):
        reset_context()

    def test_remembers_successful_open(self):
        result = remember_successful_open(
            "open notepad",
            "Opening notepad."
        )
        self.assertTrue(result)
        self.assertEqual(
            resolve_follow_up("open it again"),
            ("open notepad", None)
        )

    def test_does_not_remember_failed_open(self):
        result = remember_successful_open(
            "open calculator",
            "I could not open calculator."
        )
        self.assertFalse(result)
        self.assertIsNotNone(resolve_follow_up("open it")[1])

    def test_close_follow_up_resolves(self):
        remember_successful_open("open paint", "Opening paint.")
        self.assertEqual(
            resolve_follow_up("close that"),
            ("close paint", None)
        )

    def test_ambiguous_follow_up_requests_clarification(self):
        resolved, clarification = resolve_follow_up("open it again")
        self.assertIsNone(resolved)
        self.assertIsNotNone(clarification)

    def test_unrelated_command_is_unchanged(self):
        self.assertEqual(
            resolve_follow_up("what time is it"),
            (None, None)
        )

    def test_unapproved_target_is_not_remembered(self):
        result = remember_successful_open(
            "open command prompt",
            "Opening command prompt."
        )
        self.assertFalse(result)


if __name__ == "__main__":
    unittest.main()
