import unittest
from unittest.mock import patch

from core.intelligence.brain import (
    _build_conversation_history,
    record_interaction,
)


class CoreContextTests(unittest.TestCase):

    @patch("core.intelligence.brain.get_recent_messages")
    def test_history_filters_invalid_messages(self, mock_history):
        mock_history.return_value = [
            {"role": "user", "content": "  Hello  "},
            {"role": "system", "content": "Invalid role"},
            {"role": "assistant", "content": "  Hi there  "},
            {"role": "user", "content": "   "},
            {"role": "invalid", "content": "Invalid"},
        ]

        result = _build_conversation_history(12)

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0], {
            "role": "user", "content": "Hello"
        })
        self.assertEqual(result[1], {
            "role": "assistant", "content": "Hi there"
        })

    @patch("core.intelligence.brain.save_message")
    def test_record_interaction_saves_both_sides(self, mock_save):
        mock_save.return_value = True

        result = record_interaction("Open Notepad", "Opening Notepad.")

        self.assertTrue(result)
        self.assertEqual(mock_save.call_count, 2)
        self.assertEqual(
            mock_save.call_args_list[0].args,
            ("user", "Open Notepad")
        )
        self.assertEqual(
            mock_save.call_args_list[1].args,
            ("assistant", "Opening Notepad.")
        )

    @patch("core.intelligence.brain.save_message")
    def test_empty_interaction_is_rejected(self, mock_save):
        result = record_interaction(" ", "Opening Notepad.")

        self.assertFalse(result)
        mock_save.assert_not_called()

    @patch("core.intelligence.brain.save_message")
    def test_logging_failure_is_safe(self, mock_save):
        mock_save.side_effect = RuntimeError("Database unavailable")

        result = record_interaction("Open Notepad", "Opening Notepad.")

        self.assertFalse(result)


if __name__ == "__main__":
    unittest.main()
