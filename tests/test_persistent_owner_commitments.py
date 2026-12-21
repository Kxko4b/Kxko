import unittest
from unittest.mock import patch

import kxko


class PersistentOwnerCommitmentDetectionTests(unittest.TestCase):
    def test_detects_until_owner_says_stop(self):
        self.assertTrue(kxko.owner_instruction_requests_persistent_work(
            "Keep working on the Roblox plugin until I tell you to stop."
        ))

    def test_detects_until_owner_says_not_to_anymore(self):
        self.assertTrue(kxko.owner_instruction_requests_persistent_work(
            "Work on this task until I tell you not to anymore."
        ))

    def test_detects_until_told_otherwise(self):
        self.assertTrue(kxko.owner_instruction_requests_persistent_work(
            "Continue developing this until I tell you otherwise."
        ))

    def test_ordinary_task_is_not_sticky(self):
        self.assertFalse(kxko.owner_instruction_requests_persistent_work(
            "Fix the Roblox plugin toolbar button."
        ))

    def test_explicit_stop_is_recognised(self):
        self.assertTrue(kxko.owner_explicitly_stops_persistent_work(
            "Stop working on this task."
        ))

    def test_context_update_does_not_stop_commitment(self):
        self.assertFalse(kxko.owner_explicitly_stops_persistent_work(
            "For context, Roblox Studio is currently open."
        ))

    def test_natural_language_cancellation_is_recognised(self):
        self.assertTrue(kxko.owner_explicitly_stops_persistent_work(
            "I don't want you to keep working on this anymore."
        ))

    def test_named_project_cancellation_is_recognised(self):
        self.assertTrue(kxko.owner_explicitly_stops_persistent_work(
            "Stop working on the Roblox plugin project."
        ))

 
    def test_explicit_correction_is_a_persistent_task_replacement(self):
        message = "Nono. you should model the BR648 in blender"
        self.assertTrue(kxko.desktop_message_is_explicit_task_correction(message))
        self.assertTrue(kxko.owner_task_replaces_active_work([
            ("m3", "c1", "desktop_task", message),
        ]))

    def test_sticky_commitment_lookup_never_falls_back_to_unrelated_active_goal(self):
        commitments = [
            {"goal_id": 11, "instruction": "Keep working on the Roblox task."},
        ]
        self.assertIsNone(kxko.persistent_commitment_for_active_goal(
            commitments, (12, "Model the BR648 in Blender", "active")
        ))
        self.assertEqual(
            kxko.persistent_commitment_for_active_goal(
                commitments, (11, "Keep working on the Roblox task.", "active")
            ),
            commitments[0],
        )


    def test_live_desktop_chat_correction_interrupts_and_replaces_sticky_goal(self):
        import sqlite3
        import tempfile
        from contextlib import closing
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            with patch.object(kxko, "DB", database_path):
                kxko.database()
                with closing(sqlite3.connect(database_path)) as con, con:
                    cursor = con.execute(
                        "INSERT INTO goals(created, updated, description, status) "
                        "VALUES (?, ?, ?, 'active')",
                        ("2026-12-20", "2026-12-20", "Keep building the Roblox railway until told to stop."),
                    )
                    old_goal_id = cursor.lastrowid
                    con.execute(
                        "INSERT INTO persistent_owner_tasks(goal_id, instruction, status, created) "
                        "VALUES (?, ?, 'active', ?)",
                        (old_goal_id, "Keep building the Roblox railway until told to stop.", "2026-12-20"),
                    )

                kxko.RUNTIME_WAKE_EVENT.clear()
                activated = kxko.activate_live_owner_task_replacement([(
                    "live-correction-1",
                    "desktop-conversation-1",
                    "desktop_chat",
                    "Nono. you should model the BR648 in blender",
                )])

                goals = kxko.get_goals()
                commitments = kxko.get_persistent_owner_commitments()
                with closing(sqlite3.connect(database_path)) as con:
                    old_status = con.execute(
                        "SELECT status FROM goals WHERE id=?", (old_goal_id,)
                    ).fetchone()[0]
                    persistent_status = con.execute(
                        "SELECT status FROM persistent_owner_tasks WHERE goal_id=?",
                        (old_goal_id,),
                    ).fetchone()[0]

        self.assertTrue(activated)
        self.assertTrue(kxko.RUNTIME_WAKE_EVENT.is_set())
        self.assertEqual(old_status, "superseded")
        self.assertEqual(persistent_status, "superseded")
        self.assertEqual(commitments, [])
        active_goals = [goal for goal in goals if goal[2] == "active"]
        self.assertEqual(len(active_goals), 1)
        self.assertEqual(active_goals[0][1], "Nono. you should model the BR648 in blender")

    def test_live_unrelated_follow_up_does_not_interrupt_sticky_goal(self):
        import sqlite3
        import tempfile
        from contextlib import closing
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            with patch.object(kxko, "DB", database_path):
                kxko.database()
                with closing(sqlite3.connect(database_path)) as con, con:
                    cursor = con.execute(
                        "INSERT INTO goals(created, updated, description, status) "
                        "VALUES (?, ?, ?, 'active')",
                        ("2026-12-20", "2026-12-20", "Keep building the Roblox railway until told to stop."),
                    )
                    old_goal_id = cursor.lastrowid
                    con.execute(
                        "INSERT INTO persistent_owner_tasks(goal_id, instruction, status, created) "
                        "VALUES (?, ?, 'active', ?)",
                        (old_goal_id, "Keep building the Roblox railway until told to stop.", "2026-12-20"),
                    )

                kxko.RUNTIME_WAKE_EVENT.clear()
                activated = kxko.activate_live_owner_task_replacement([(
                    "live-follow-up-1",
                    "desktop-conversation-1",
                    "message",
                    "Please inspect the Roblox project status.",
                )])
                goals = kxko.get_goals()
                commitments = kxko.get_persistent_owner_commitments()

        self.assertFalse(activated)
        self.assertFalse(kxko.RUNTIME_WAKE_EVENT.is_set())
        self.assertEqual([goal for goal in goals if goal[2] == "active"][0][0], old_goal_id)
        self.assertEqual(len(commitments), 1)
        self.assertEqual(commitments[0]["goal_id"], old_goal_id)

    def test_corrective_desktop_task_supersedes_sticky_goal_and_activates_new_goal(self):
        import sqlite3
        import tempfile
        from contextlib import closing
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            with patch.object(kxko, "DB", database_path):
                kxko.database()
                with closing(sqlite3.connect(database_path)) as con, con:
                    cursor = con.execute(
                        "INSERT INTO goals(created, updated, description, status) "
                        "VALUES (?, ?, ?, 'active')",
                        ("2026-12-20", "2026-12-20", "Keep building the Roblox railway until told to stop."),
                    )
                    old_goal_id = cursor.lastrowid
                    con.execute(
                        "INSERT INTO persistent_owner_tasks(goal_id, instruction, status, created) "
                        "VALUES (?, ?, 'active', ?)",
                        (old_goal_id, "Keep building the Roblox railway until told to stop.", "2026-12-20"),
                    )

                activated = kxko.activate_replacement_owner_task([(
                    "desktop-correction-1",
                    "desktop-conversation-1",
                    "desktop_task",
                    "Nono. you should model the BR648 in blender",
                )])

                goals = kxko.get_goals()
                commitments = kxko.get_persistent_owner_commitments()
                with closing(sqlite3.connect(database_path)) as con:
                    old_status = con.execute(
                        "SELECT status FROM goals WHERE id=?", (old_goal_id,)
                    ).fetchone()[0]
                    persistent_status = con.execute(
                        "SELECT status FROM persistent_owner_tasks WHERE goal_id=?",
                        (old_goal_id,),
                    ).fetchone()[0]

        self.assertTrue(activated)
        self.assertEqual(old_status, "superseded")
        self.assertEqual(persistent_status, "superseded")
        self.assertEqual(commitments, [])
        active_goals = [goal for goal in goals if goal[2] == "active"]
        self.assertEqual(len(active_goals), 1)
        self.assertEqual(active_goals[0][1], "Nono. you should model the BR648 in blender")

    def test_unrelated_task_followup_does_not_replace_sticky_commitment(self):
        import sqlite3
        import tempfile
        from contextlib import closing
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            with patch.object(kxko, "DB", database_path):
                kxko.database()
                with closing(sqlite3.connect(database_path)) as con, con:
                    cursor = con.execute(
                        "INSERT INTO goals(created, updated, description, status) "
                        "VALUES (?, ?, ?, 'active')",
                        ("2026-12-20", "2026-12-20", "Keep building the Roblox railway until told to stop."),
                    )
                    old_goal_id = cursor.lastrowid
                    con.execute(
                        "INSERT INTO persistent_owner_tasks(goal_id, instruction, status, created) "
                        "VALUES (?, ?, 'active', ?)",
                        (old_goal_id, "Keep building the Roblox railway until told to stop.", "2026-12-20"),
                    )

                activated = kxko.activate_replacement_owner_task([(
                    "desktop-followup-1",
                    "desktop-conversation-1",
                    "desktop_task",
                    "Please inspect the Roblox project status.",
                )])
                goals = kxko.get_goals()
                commitments = kxko.get_persistent_owner_commitments()

        self.assertFalse(activated)
        self.assertEqual([goal for goal in goals if goal[2] == "active"][0][0], old_goal_id)
        self.assertEqual(len(commitments), 1)
        self.assertEqual(commitments[0]["goal_id"], old_goal_id)

    def test_stop_control_is_actionable_while_a_commitment_exists(self):
        message = [("m1", "c1", "message", "Stop working on this task.")]
        with patch.object(
            kxko, "get_persistent_owner_commitments",
            return_value=[{"goal_id": 1, "instruction": "Keep working on the project."}],
        ):
            self.assertTrue(kxko.owner_message_requires_action(message))
            self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_stop_and_replacement_instruction_is_a_new_owner_task(self):
        message = [(
            "m2", "c1", "message",
            "Stop working on this task and start building the dashboard instead.",
        )]
        self.assertTrue(kxko.owner_task_replaces_active_work(message))


if __name__ == "__main__":
    unittest.main()
