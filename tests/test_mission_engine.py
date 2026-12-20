"""Mission Engine v1 tests. Uses a temporary database."""

import tempfile
import unittest
from pathlib import Path

from core.missions.mission_engine import MissionEngine


class MissionEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_missions.db"
        self.engine = MissionEngine(db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_create_and_retrieve(self):
        mission = self.engine.create(
            "Test mission", "Testing",
            ["First step", "Second step"]
        )
        self.assertEqual(mission["status"], "queued")
        self.assertEqual(len(mission["steps"]), 2)

    def test_complete_mission(self):
        mission = self.engine.create("Complete test", steps=["One"])
        self.engine.start(mission["id"])
        step = mission["steps"][0]
        self.engine.start_step(step["id"])
        self.engine.complete_step(step["id"], "Done")
        result = self.engine.get(mission["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["steps"][0]["result"], "Done")

    def test_failure_and_recovery(self):
        mission = self.engine.create("Recovery test", steps=["One"])
        self.engine.start(mission["id"])
        step = mission["steps"][0]
        self.engine.start_step(step["id"])
        self.engine.fail_step(step["id"], "Test error")
        self.assertEqual(self.engine.get(mission["id"])["status"], "failed")

        self.engine.start(mission["id"])
        self.engine.start_step(step["id"])
        recovered = self.engine.recover()
        self.assertIn(mission["id"], recovered)
        self.assertEqual(self.engine.get(mission["id"])["status"], "paused")
        self.assertEqual(
            self.engine.get(mission["id"])["steps"][0]["status"], "pending"
        )

    def test_cancel(self):
        mission = self.engine.create("Cancel test")
        self.engine.cancel(mission["id"])
        self.assertEqual(
            self.engine.get(mission["id"])["status"], "cancelled"
        )


if __name__ == "__main__":
    unittest.main()
