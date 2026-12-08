import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class PriorityOwnerTaskDetectionTests(unittest.TestCase):
    def make_message(self, body):
        return [("message-id", "conversation-id", "message", body)]

    def test_abandon_current_task_is_recognised(self):
        self.assertEqual(
            kxko.parse_owner_abandonment("Abandon the current task"),
            {"scope": "task", "target": ""},
        )

    def test_abandon_named_project_is_recognised(self):
        self.assertEqual(
            kxko.parse_owner_abandonment("Please abandon the Railway Signalling project"),
            {"scope": "project", "target": "railway signalling"},
        )

    def test_stop_working_on_named_task_is_recognised(self):
        self.assertEqual(
            kxko.parse_owner_abandonment("Stop working on the timetable editor task"),
            {"scope": "task", "target": "timetable editor"},
        )

    def test_abandon_project_updates_project_tasks_goals_and_runtime_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            original_db = kxko.DB
            kxko.DB = Path(folder) / "kxko.db"
            self.addCleanup(setattr, kxko, "DB", original_db)
            with kxko.database_connection() as con:
                con.execute("CREATE TABLE goals (id INTEGER PRIMARY KEY, created TEXT, updated TEXT, description TEXT, status TEXT)")
                con.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, created TEXT, name TEXT, description TEXT, status TEXT)")
                con.execute("CREATE TABLE project_tasks (id INTEGER PRIMARY KEY, project_id INTEGER, title TEXT, description TEXT, status TEXT, result TEXT, sequence INTEGER, created TEXT, updated TEXT, completed TEXT)")
                con.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, time TEXT, category TEXT, content TEXT)")
                con.execute("CREATE TABLE agent_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                con.execute("CREATE TABLE runtime_tasks (task_id TEXT PRIMARY KEY, goal TEXT, status TEXT, checkpoint_json TEXT, updated_at REAL)")
                con.execute("INSERT INTO projects VALUES (7, 'now', 'Railway Signal Project', 'Signal layout', 'active')")
                con.execute("INSERT INTO project_tasks VALUES (8, 7, 'Signal layout', '', 'pending', '', 0, 'now', 'now', NULL)")
                con.execute("INSERT INTO goals VALUES (9, 'now', 'now', 'Build the railway signal project', 'active')")
                con.execute("INSERT INTO runtime_tasks VALUES ('task-9', 'Build the railway signal project', 'paused', '{}', 1.0)")
            message = [("message-9", "conversation-9", "message", "Abandon the Railway Signal Project")]
            with patch.object(kxko, "queue_phone_command"), patch.object(kxko, "mark_phone_messages_processed"):
                self.assertTrue(kxko.apply_owner_abandonment(message))
            with sqlite3.connect(kxko.DB) as con:
                self.assertEqual(con.execute("SELECT status FROM projects WHERE id=7").fetchone()[0], "abandoned")
                self.assertEqual(con.execute("SELECT status FROM project_tasks WHERE id=8").fetchone()[0], "abandoned")
                self.assertEqual(con.execute("SELECT status FROM goals WHERE id=9").fetchone()[0], "abandoned")
                self.assertEqual(con.execute("SELECT status FROM runtime_tasks WHERE task_id='task-9'").fetchone()[0], "abandoned")

    def test_negated_abandonment_is_not_executed(self):
        self.assertIsNone(
            kxko.parse_owner_abandonment("Do not abandon the current project")
        )

    def test_priority_continue_instruction_is_work_and_replacement(self):
        message = self.make_message(
            "PRIORITY: continue the existing Roblox Studio repair now. "
            "Do not work on V2. Do not create another project or plan."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_priority_fix_instruction_is_work_and_replacement(self):
        message = self.make_message(
            "PRIORITY: Fix the duplicate Rail Builder toolbar button in the installed plugin."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_context_update_does_not_replace_goal(self):
        message = self.make_message(
            "For context, Roblox Studio is currently open."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertFalse(kxko.owner_task_replaces_active_work(message))



if __name__ == "__main__":
    unittest.main()
