import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import kxko
from kxko_runtime.journal import TaskJournal


class OwnerTaskIsolationTests(unittest.TestCase):
    def test_new_owner_task_supersedes_previous_active_runtime_tasks(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "kxko.db"
            journal = TaskJournal(db)
            with closing(sqlite3.connect(db)) as con, con:
                con.execute(
                    "CREATE TABLE goals (id INTEGER PRIMARY KEY, created TEXT, updated TEXT, "
                    "description TEXT, status TEXT)"
                )
                con.execute(
                    "CREATE TABLE projects (id INTEGER PRIMARY KEY, created TEXT, name TEXT, "
                    "description TEXT, status TEXT)"
                )
                con.execute(
                    "CREATE TABLE persistent_owner_tasks (goal_id INTEGER PRIMARY KEY, "
                    "instruction TEXT NOT NULL, status TEXT NOT NULL, created TEXT, "
                    "stopped_at TEXT, stop_reason TEXT)"
                )
                con.execute(
                    "INSERT INTO goals(created, updated, description, status) VALUES "
                    "('old', 'old', 'Build the Blender train', 'active')"
                )
                con.execute(
                    "INSERT INTO projects(created, name, status) VALUES "
                    "('old', 'Blender train', 'active')"
                )
            old_id = journal.create(
                "Build the Blender train", task_id="old-train-task"
            )
            message = [(
                "new-story-message",
                "conversation-story",
                "message",
                "Write me a german story about two boys in school. "
                "Stop the Blender train project; it is no longer my active task. "
                "It shouldn't have to do anything with trains.",
            )]
            with patch.object(kxko, "DB", db):
                self.assertTrue(kxko.activate_replacement_owner_task(message))
                old = journal.get(old_id)
                with closing(sqlite3.connect(db)) as con, con:
                    active_goals = con.execute(
                        "SELECT description FROM goals WHERE status='active'"
                    ).fetchall()
                    paused_projects = con.execute(
                        "SELECT status FROM projects WHERE name='Blender train'"
                    ).fetchone()[0]
            self.assertEqual(old["status"], "paused")
            self.assertEqual(old["failure_signature"], "owner_task_replaced")
            self.assertEqual(len(active_goals), 1)
            self.assertIn("german story", active_goals[0][0])
            self.assertEqual(paused_projects, "paused")

    def test_pause_other_active_runtime_tasks_keeps_current_task_active(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "kxko.db"
            journal = TaskJournal(db)
            keep = journal.create("Current owner story", task_id="current")
            old_a = journal.create("Old Blender train", task_id="old-a")
            old_b = journal.create("Old Roblox plugin", task_id="old-b")
            with patch.object(kxko, "DB", db):
                changed = kxko._pause_other_active_runtime_tasks("current")
            self.assertEqual(changed, 2)
            self.assertEqual(journal.get(keep)["status"], "active")
            self.assertEqual(journal.get(old_a)["status"], "paused")
            self.assertEqual(journal.get(old_b)["status"], "paused")

    def test_story_payload_strips_stale_project_and_old_phone_context(self):
        story_message = (
            "Write me a german story about two boys in school. "
            "It shouldn't have to do anything with trains."
        )
        context = {
            "instruction": "Previous stale instruction",
            "workspace": ["Kxko-brief/gradle.properties"],
            "projects": [{"name": "Blender train"}],
            "recent_history": ["old train work"],
            "recent_actions": [{"type": "open_application", "name": "Blender"}],
            "previous_evaluations": ["train evaluation"],
            "previous_roblox_explorer": "Workspace.Train",
            "previous_roblox_script_read": "local train = true",
            "previous_roblox_action": {"operation": "explorer"},
            "previous_blender_inspection": {"file": "Koploper.blend"},
            "recent_phone_conversation": [
                {"speaker": "owner", "time": "1", "text": "Continue the Blender train."},
                {"speaker": "kxko", "time": "2", "text": "I will open Blender."},
                {"speaker": "owner", "time": "3", "text": story_message},
            ],
        }
        owner_messages = [(
            "story-message", "conversation-story", "message", story_message,
        )]
        payload = kxko._v2_build_task_payload(
            context, owner_messages, story_message, "Write a german story"
        )
        current = payload["current_context"]
        for stale_key in (
            "previous_roblox_explorer", "previous_roblox_script_read",
            "previous_roblox_action", "previous_blender_inspection",
            "workspace", "projects", "recent_history", "recent_actions",
            "previous_evaluations",
        ):
            self.assertNotIn(stale_key, current)
        serialized_conversation = json.dumps(current.get("recent_phone_conversation", []))
        self.assertIn("german story", serialized_conversation)
        self.assertNotIn("Blender train", serialized_conversation)
        self.assertNotIn("open Blender", serialized_conversation)
        self.assertNotIn("Koploper", json.dumps(payload))

    def test_roblox_payload_keeps_roblox_work_evidence(self):
        message = "Fix the Roblox Studio toolbar plugin."
        context = {
            "instruction": "Continue Roblox work",
            "previous_roblox_explorer": "Workspace.Train",
            "previous_roblox_script_read": "local toolbar = true",
            "recent_phone_conversation": [
                {"speaker": "owner", "time": "1", "text": message},
            ],
        }
        payload = kxko._v2_build_task_payload(
            context,
            [("roblox-message", "conversation-roblox", "message", message)],
            message,
            "Fix the Roblox toolbar",
        )
        current = payload["current_context"]
        self.assertEqual(current["previous_roblox_explorer"], "Workspace.Train")
        self.assertIn("toolbar", current["previous_roblox_script_read"])

    def test_redaction_preserves_valid_json_in_tool_arguments(self):
        arguments = json.dumps({
            "url": "https://example.com/callback?token=super-secret-value",
            "path": "C:\\Users\\halea\\notes.txt",
            "content": 'Use password: "super-secret-value" only on this machine.',
        })
        messages = [{
            "role": "assistant",
            "tool_calls": [{
                "id": "call-1",
                "type": "function",
                "function": {"name": "browser_open", "arguments": arguments},
            }],
        }]
        safe = kxko._v2_sanitise_messages(messages)
        raw_arguments = safe[0]["tool_calls"][0]["function"]["arguments"]
        parsed = json.loads(raw_arguments)
        self.assertEqual(parsed["path"], "C:\\Users\\halea\\notes.txt")
        self.assertIn("[REDACTED]", parsed["content"])
        self.assertIn("only on this machine", parsed["content"])
        self.assertNotIn("super-secret-value", raw_arguments)
        self.assertIn("[REDACTED]", parsed["url"])

    def test_redaction_preserves_serialized_task_payload_with_epoch_timestamp(self):
        payload = json.dumps({
            "current_time": {
                "local_datetime": "2026-12-21T18:01:43+01:00",
                "unix_timestamp": 1797872503,
            },
            "projects": [{"modified": 1797872000.123456}],
            "owner_messages": [{
                "message_id": "4da9ce50-33a1-4018-9236-c08a65174460",
                "text": "Call me on +1 (206) 555-0100",
            }],
        })
        messages = [{"role": "user", "content": payload}]
        safe = kxko._v2_sanitise_messages(messages)
        parsed = json.loads(safe[0]["content"])
        self.assertEqual(parsed["current_time"]["unix_timestamp"], 1797872503)
        self.assertEqual(parsed["projects"][0]["modified"], 1797872000.123456)
        self.assertEqual(
            parsed["owner_messages"][0]["message_id"],
            "4da9ce50-33a1-4018-9236-c08a65174460",
        )
        self.assertIn("[REDACTED_PHONE]", parsed["owner_messages"][0]["text"])
        self.assertNotIn("555-0100", safe[0]["content"])


if __name__ == "__main__":
    unittest.main()
