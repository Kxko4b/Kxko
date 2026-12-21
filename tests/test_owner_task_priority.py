import unittest
from unittest.mock import patch

import kxko


class OwnerTaskPriorityTests(unittest.TestCase):
    def setUp(self):
        self.messages = [(
            "message-id",
            "conversation-id",
            "message",
            (
                "Stop the Blender train project. It is no longer my active task. "
                "Research how to make a good Roblox game, then start building one "
                "in Roblox Studio. Make this the highest-priority active goal and "
                "do not resume the old Blender project."
            ),
        )]

    def test_blender_launch_is_blocked_during_active_roblox_task(self):
        decision = {}
        result = kxko.apply_owner_task_action_fallback(
            {"type": "open_application", "name": "Blender", "reason": "old train project"},
            decision,
            True,
            self.messages,
            [],
        )
        self.assertEqual(result["type"], "create_project_plan")
        self.assertIn("Roblox", result["name"])

    def test_blender_launch_yields_to_existing_roblox_project(self):
        decision = {}
        result = kxko.apply_owner_task_action_fallback(
            {"type": "open_application", "name": "Blender", "reason": "old train project"},
            decision,
            True,
            self.messages,
            [{"name": "Roblox game development", "status": "active"}],
        )
        self.assertEqual(result, {"type": "observe_desktop"})

    def test_pause_and_continue_blender_file_request_is_an_action_and_replacement(self):
        message = [(
            "koploper-message",
            "conversation-id",
            "message",
            'Hi. Could u pause what you\'re doing and try to continue modeling in this file: '
            '"C:\\Users\\halea\\Kxko\\workspace\\Koploper.ICMm3_17460_autosave.blend". '
            "Make the model better. You can research the ICMm3 to see what it looks like.",
        )]
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_continue_modeling_in_blend_file_also_replaces_the_active_task(self):
        message = [(
            "koploper-message",
            "conversation-id",
            "message",
            "Continue modeling the Koploper in Koploper.ICMm3_17460_autosave.blend.",
        )]
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_continue_modeling_is_classified_as_continuation_not_replacement(self):
        self.assertTrue(kxko.owner_instruction_is_continuation(
            "Continue modeling the BR648 in Blender."
        ))
        self.assertTrue(kxko.owner_instruction_is_continuation(
            "Please resume the train model."
        ))
        self.assertFalse(kxko.owner_instruction_is_continuation(
            "Create a new Roblox game."
        ))

    def test_continue_modeling_resumes_matching_project_without_pausing_others(self):
        import sqlite3
        from contextlib import nullcontext

        connection = sqlite3.connect(":memory:")
        connection.execute(
            "CREATE TABLE goals (id INTEGER PRIMARY KEY, description TEXT, status TEXT, updated TEXT)"
        )
        connection.execute(
            "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, description TEXT, status TEXT)"
        )
        connection.execute(
            "CREATE TABLE agent_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO goals(id, description, status, updated) VALUES(1, ?, 'paused', 'old')",
            ("Model the German BR648 train in Blender",),
        )
        connection.execute(
            "INSERT INTO projects(id, name, description, status) VALUES(1, 'BR648 Blender Model', 'Train model', 'paused')"
        )
        connection.execute(
            "INSERT INTO projects(id, name, description, status) VALUES(2, 'Roblox Plugin', 'Studio plugin', 'paused')"
        )
        message = [(
            "continue-message", "conversation-id", "message",
            "Continue modeling the BR648 in Blender.",
        )]
        with patch.object(kxko, "database_connection", side_effect=lambda: nullcontext(connection)):
            with patch.object(kxko, "now", return_value="2026-12-21T22:00:00+01:00"):
                self.assertTrue(kxko.activate_replacement_owner_task(message))

        goal = connection.execute(
            "SELECT description, status FROM goals WHERE id=1"
        ).fetchone()
        blender_status = connection.execute(
            "SELECT status FROM projects WHERE id=1"
        ).fetchone()[0]
        roblox_status = connection.execute(
            "SELECT status FROM projects WHERE id=2"
        ).fetchone()[0]
        self.assertEqual(goal[1], "active")
        self.assertIn("Owner continuation:", goal[0])
        self.assertEqual(blender_status, "active")
        self.assertEqual(roblox_status, "paused")
        connection.close()

    def test_blender_owner_task_fallback_inspects_exact_workspace_file(self):
        import tempfile
        from pathlib import Path
        message = [(
            "koploper-message",
            "conversation-id",
            "message",
            'Could u pause what you\'re doing and continue modeling in '
            '"C:\\Users\\halea\\Kxko\\workspace\\Koploper.ICMm3_17460_autosave.blend".',
        )]
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "Koploper.ICMm3_17460_autosave.blend").write_bytes(b"blend")
            with patch.object(kxko, "WORKSPACE", Path(temp)):
                self.assertEqual(
                    kxko.workspace_blend_filename_from_message(message),
                    "Koploper.ICMm3_17460_autosave.blend",
                )
                decision = {"summary": "try terminal"}
                result = kxko.apply_owner_task_action_fallback(
                    {"type": "launch_program", "name": "PowerShell", "reason": "run blender command"},
                    decision, True, message, [],
                )
        self.assertEqual(result, {
            "type": "inspect_blender_file",
            "path": "Koploper.ICMm3_17460_autosave.blend",
        })
        self.assertIn("Inspect the exact existing Blender file", decision["summary"])

    def test_unrelated_task_does_not_trigger_roblox_guard(self):
        action = {"type": "open_application", "name": "Blender"}
        result = kxko.apply_owner_task_action_fallback(
            action, {}, False, self.messages, []
        )
        self.assertEqual(result, action)


if __name__ == "__main__":
    unittest.main()
