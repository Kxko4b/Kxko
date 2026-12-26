import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import io
import contextlib

import kxko


class UsefulnessFixesTests(unittest.TestCase):
    def test_roblox_owner_task_replaces_invalid_or_stale_model_actions(self):
        message = [(7, "conversation", "message",
                    "Stop the Blender project. It is no longer my active task. Research how to make a good Roblox game, then start building one in Roblox Studio. Make this the highest-priority active goal.")]
        decision = {"summary": "retry"}
        action = kxko.apply_owner_task_action_fallback(
            {"type": "create_robx_game", "details": {"train_model": "stale"}},
            decision, True, message, [],
        )
        self.assertEqual(action["type"], "create_project_plan")
        self.assertEqual(action["name"], "Roblox game development")
        self.assertEqual(len(action["tasks"]), 4)

    def test_roblox_owner_task_launches_studio_instead_of_listing_apps(self):
        message = [(7, "conversation", "message",
                    "Stop the Blender project. It is no longer my active task. Research how to make a good Roblox game, then start building one in Roblox Studio. Make this the highest-priority active goal.")]
        decision = {"summary": "retry"}
        action = kxko.apply_owner_task_action_fallback(
            {"type": "list_applications"},
            decision, True, message, [],
        )
        self.assertEqual(action["type"], "open_application")
        self.assertEqual(action["name"], "Roblox Studio")

    def test_roblox_owner_task_moves_to_desktop_observation_after_plan_exists(self):
        message = [(7, "conversation", "message",
                    "Stop the Blender project. It is no longer my active task. Research how to make a good Roblox game, then start building one in Roblox Studio. Make this the highest-priority active goal.")]
        decision = {"summary": "retry"}
        action = kxko.apply_owner_task_action_fallback(
            {"type": "browser_search", "query": "Roblox games"},
            decision, True, message,
            [{"name": "Roblox game development", "status": "active"}],
        )
        self.assertEqual(action, {"type": "observe_desktop"})
        self.assertIn("Inspect Roblox Studio", decision["summary"])

    def test_roblox_fallback_does_not_override_unrelated_tasks(self):
        message = [(7, "conversation", "message", "What do you think about Roblox?")]
        original = {"type": "browser_search", "query": "Roblox games"}
        decision = {"summary": "answer"}
        action = kxko.apply_owner_task_action_fallback(
            original, decision, True, message, [],
        )
        self.assertEqual(action, original)

    def test_strips_harmless_extra_fields_and_coerces_ids(self):
        action = kxko.coerce_model_action({
            "type": "list_files",
            "params": {"recursive": True},
            "path": "projects",
        })
        self.assertEqual(action, {"type": "list_files"})
        kxko.validate_action(action)

        task = kxko.coerce_model_action({
            "type": "update_project_task",
            "task_id": "2",
            "status": "in_progress",
            "result": "Started modelling",
        })
        self.assertEqual(task["task_id"], 2)
        kxko.validate_action(task)

    def test_does_not_strip_permission_override_fields(self):
        action = {
            "type": "write_file",
            "path": "note.txt",
            "content": "x",
            "permission": "allow",
        }
        self.assertEqual(kxko.coerce_model_action(action), action)
        with self.assertRaises(ValueError):
            kxko.validate_action(action)

    def test_workspace_summary_hides_blender_clutter(self):
        summary = kxko.summarize_workspace([
            "diary.txt",
            "blender\\scene_abc123\\scene.json",
            "blender\\scene_abc123\\render.png",
            "notes\\idea.txt",
        ])
        self.assertEqual(summary["file_count"], 4)
        self.assertIn("diary.txt", summary["notable_files"])
        self.assertIn("notes/idea.txt", summary["notable_files"])
        self.assertEqual(summary["blender_scene_ids"], ["scene_abc123"])

    def test_project_instruction_avoids_bookkeeping_and_train_hardcode(self):
        text = kxko.project_work_instruction([{
            "project_name": "Boat study",
            "project_description": "Build a boat in Blender",
            "blender_project_id": None,
            "task": {"title": "Create Blender foundation"},
        }])
        self.assertNotIn("train project", text.lower())
        self.assertIn("create_blender_scene", text)
        self.assertIn("update_project_task", text)
        self.assertIn("edit_file", text)

        continued = kxko.project_work_instruction([{
            "project_name": "Boat study",
            "project_description": "Build a boat in Blender",
            "blender_project_id": "scene_0123456789ab",
            "task": {"title": "Add running gear"},
        }])
        self.assertIn("add_blender_objects", continued)
        self.assertIn("scene_0123456789ab", continued)

    def test_system_prompt_does_not_example_list_files(self):
        self.assertNotIn('"action": {"type": "list_files"}', kxko.SYSTEM)
        self.assertIn("move_mouse", kxko.SYSTEM)

    def test_system_prompt_exposes_existing_blender_file_workflow(self):
        self.assertIn('"type":"inspect_blender_file"', kxko.SYSTEM)
        self.assertIn('"type":"add_blender_objects_to_file"', kxko.SYSTEM)
        self.assertIn("Do not create a replacement scene", kxko.SYSTEM)

    def test_system_prompt_exposes_local_preview_action(self):
        self.assertIn('"type":"preview_website"', kxko.SYSTEM)
        self.assertIn("127.0.0.1", kxko.SYSTEM)
        self.assertIn("no shell command is executed", kxko.SYSTEM)

    def test_system_prompt_exposes_existing_file_edit_action(self):
        self.assertIn('"type":"edit_file"', kxko.SYSTEM)
        self.assertIn("Use write_file only for a new file", kxko.SYSTEM)
        self.assertIn("previous_file_read", kxko.SYSTEM)

    def test_json_retry_mentions_actual_required_fields(self):
        class InventoryResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"models": []}).encode("utf-8")

        class ChatResponse:
            status = 200

            def read(self):
                return json.dumps({"message": {"content": "not json"}}).encode("utf-8")

        class FakeConnection:
            requests = []

            def __init__(self, host, port, timeout=None):
                self.host = host
                self.port = port

            def request(self, method, path, body=None, headers=None):
                self.requests.append(json.loads(body.decode("utf-8")))

            def getresponse(self):
                return ChatResponse()

            def close(self):
                pass

        provider = kxko.AIProvider({
            "provider": "ollama", "model": "local", "endpoint": "http://localhost:11434",
        })
        FakeConnection.requests = []
        with (
            patch("kxko.urllib.request.urlopen", return_value=InventoryResponse()),
            patch("kxko.http.client.HTTPConnection", FakeConnection),
            patch.object(kxko, "remember"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with self.assertRaises(ValueError):
                provider.generate_json(
                    "sys",
                    {},
                    required_fields=("assessment", "reason"),
                )

        self.assertGreaterEqual(len(FakeConnection.requests), 2)
        retry_text = FakeConnection.requests[1]["messages"][-1]["content"]
        self.assertIn("assessment", retry_text)
        self.assertIn("reason", retry_text)
        self.assertNotIn("goal and summary", retry_text)


    def test_active_project_cycle_does_not_force_exploration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            workspace.mkdir()
            captured = {}

            def fake_generate(system, user, budget=None, required_fields=()):
                if isinstance(user, dict) and "instruction" in user:
                    captured["instruction"] = user["instruction"]
                if "action" in required_fields:
                    return {
                        "goal": "model",
                        "summary": "add geometry",
                        "action": {
                            "type": "create_blender_scene",
                            "scene": {"name": "Test", "objects": [{"type": "cube"}]},
                        },
                    }
                return {
                    "assessment": "Created a cube scene.",
                    "usefulness": "medium",
                    "next_direction": "Add more train parts with add_blender_objects.",
                }

            with patch.object(kxko, "WORKSPACE", workspace), \
                 patch.object(kxko, "DB", root / "memory.db"), \
                 patch.object(kxko, "CONFIG", {"execution_limits": dict(kxko.DEFAULT_EXECUTION_LIMITS)}), \
                 patch.object(kxko, "AI") as ai, \
                 patch.object(kxko, "execute_action", return_value="ok"), \
                 patch.object(kxko, "get_projects", return_value=[{
                     "id": 1,
                     "name": "Boat study",
                     "description": "Build a boat in Blender",
                     "status": "active",
                     "completion_criteria": "A recognisable boat",
                     "blender_project_id": None,
                     "tasks": [{"id": 1, "title": "Create Blender foundation", "status": "in_progress"}],
                 }]), \
                 patch.object(kxko, "get_goals", return_value=[]), \
                 patch.object(kxko, "get_memory", return_value=[]), \
                 patch.object(kxko, "pending_phone_messages", return_value=[]), \
                 patch.object(kxko, "receive_phone_messages", return_value=[]), \
                 patch.object(kxko, "phone_enabled", return_value=False), \
                 patch.object(kxko, "continuous_agent_enabled", return_value=False), \
                 contextlib.redirect_stdout(io.StringIO()):
                kxko.database()
                ai.generate_json.side_effect = fake_generate
                self.assertTrue(kxko.autonomous_cycle())

            self.assertNotIn("train project", captured["instruction"].lower())
            self.assertNotIn("EXPLORATION CYCLE", captured["instruction"])
            self.assertIn("create_blender_scene", captured["instruction"])


    def test_wait_before_that_pauses_previous_owner_task(self):
        message = [(9, "conversation", "message",
                    "Wait. Before you do that. I want you to make a website showing what you're doing, with your own diary and a history of what you did.")]
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_website_diary_task_gets_deterministic_plan_after_model_failure(self):
        message = [(9, "conversation", "message",
                    "Wait. Before you do that. I want you to make a website where you show what you're doing and have your own diary. Also show what you did.")]
        fallback = kxko.owner_task_model_failure_fallback(message)
        self.assertIsNotNone(fallback)
        self.assertEqual(fallback["action"]["type"], "create_project_plan")
        self.assertEqual(fallback["action"]["name"], "Kxko activity and diary website")
        self.assertEqual(len(fallback["action"]["tasks"]), 4)
        kxko.validate_action(fallback["action"])

    def test_model_failure_fallback_ignores_unrelated_owner_tasks(self):
        message = [(9, "conversation", "message", "Please research how to make a good Roblox game.")]
        self.assertIsNone(kxko.owner_task_model_failure_fallback(message))

if __name__ == "__main__":
    unittest.main()
