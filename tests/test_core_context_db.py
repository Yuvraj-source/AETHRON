import gc
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.intelligence.brain import record_interaction
from core.memory import memory_store


class RealDatabaseContextTests(unittest.TestCase):

    def test_interaction_is_saved_and_retrieved_from_sqlite(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            test_db = Path(temp_dir) / "aethron_test_memory.db"

            with patch.object(memory_store, "DB_PATH", test_db):
                saved = record_interaction(
                    "Open Notepad",
                    "Opening Notepad."
                )

                self.assertTrue(saved)

                history = memory_store.get_recent_messages(limit=2)

                self.assertEqual(len(history), 2)
                self.assertEqual(
                    history[0],
                    {"role": "user", "content": "Open Notepad"}
                )
                self.assertEqual(
                    history[1],
                    {"role": "assistant", "content": "Opening Notepad."}
                )

                print("SQLite write: PASS")
                print("SQLite retrieval: PASS")
                print("Conversation order: PASS")

            gc.collect()


if __name__ == "__main__":
    unittest.main()
