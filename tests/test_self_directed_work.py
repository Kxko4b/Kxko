import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import kxko
from kxko_runtime.journal import TaskJournal


class SelfDirectedWorkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Path(self.temp.name) / "kxko.db"
        self.patch = patch.object(kxko, "DB", self.db)
        self.patch.start()
        with sqlite3.connect(self.db) as con:
            con.execute(
                "CREATE TABLE events (id INTEGER PRIMARY KEY, time TEXT, category TEXT, "
                "content TEXT, protected INTEGER NOT NULL DEFAULT 0)"
            )
        self.journal = TaskJournal(self.db)

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_context_includes_previous_work_and_policy(self):
        self.journal.create("Finish the ramp builder", task_id="task-ramp")
        context = kxko.self_directed_work_context(
            [
                {
                    "id": 7,
                    "name": "Roblox track project",
                    "status": "active",
                    "completion_criteria": "Playable track",
                    "tasks": [
                        {"id": 1, "title": "Add signaling", "status": "pending"},
                        {"id": 2, "title": "Old task", "status": "completed"},
                    ],
                }
            ]
        )
        self.assertIn("waiting", context["policy"])
        self.assertEqual(context["recent_tasks"][0]["goal"], "Finish the ramp builder")
        self.assertEqual(context["projects"][0]["unfinished_tasks"][0]["title"], "Add signaling")
        self.assertEqual(len(context["projects"][0]["unfinished_tasks"]), 1)
        self.assertIn("real host tool call", context["minimal_action"])

    def test_identity_is_stable_while_initiative_is_active(self):
        identity = kxko.self_directed_runtime_identity(self.journal)
        self.assertEqual(identity, "self-directed:1")
        task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "kxko-runtime:" + identity))
        self.journal.create("Self-chosen work", task_id=task_id)

        # A second cycle during the same active initiative must keep its identity.
        self.assertEqual(kxko.self_directed_runtime_identity(self.journal), "self-directed:1")

    def test_identity_advances_after_initiative_ends(self):
        identity = kxko.self_directed_runtime_identity(self.journal)
        task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "kxko-runtime:" + identity))
        self.journal.create("Self-chosen work", task_id=task_id)
        self.journal.set_status(task_id, "completed")

        self.assertEqual(kxko.self_directed_runtime_identity(self.journal), "self-directed:2")

    def test_previous_work_goal_prefixes_do_not_accumulate(self):
        cleaned = kxko.clean_previous_work_goal(
            "Self-directed initiative: Self-directed initiative: Finish the boat game"
        )
        self.assertEqual(cleaned, "Finish the boat game")
        self.assertEqual(
            kxko.clean_previous_work_goal(
                "Self-directed initiative: Kxko V2 autonomous task 5457 / Add tests"
            ),
            "Add tests",
        )

    def test_independent_work_slot_is_rate_limited(self):
        self.assertTrue(kxko.claim_self_directed_work_slot())
        self.assertFalse(kxko.claim_self_directed_work_slot())

    def test_pending_owner_approval_is_not_abandoned(self):
        identity = kxko.self_directed_runtime_identity(self.journal)
        task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "kxko-runtime:" + identity))
        self.journal.create("Needs permission", task_id=task_id)
        self.journal.set_status(task_id, "paused", "owner_approval_pending")

        self.assertEqual(kxko.self_directed_runtime_identity(self.journal), "self-directed:1")


if __name__ == "__main__":
    unittest.main()
