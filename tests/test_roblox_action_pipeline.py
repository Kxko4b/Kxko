import json
import unittest

import kxko


class RobloxActionPipelineTests(unittest.TestCase):
    def test_json_serialized_success_payload_is_unwrapped(self):
        result = json.dumps({
            "success": True,
            "place_id": 109680537693500,
            "tree": {"path": "Workspace", "children": []},
        })
        payload = kxko.action_result_payload(result)
        self.assertIsInstance(payload, dict)
        self.assertTrue(payload["success"])
        self.assertFalse(kxko.action_result_failed(result))

    def test_explorer_index_uses_exact_paths_and_instance_classes(self):
        snapshot = {
            "result": json.dumps({
                "success": True,
                "tree": {
                    "path": "Workspace",
                    "class_name": "Workspace",
                    "children": [{
                        "path": "Workspace.ServerScriptService",
                        "class_name": "Folder",
                        "children": [{
                            "path": "Workspace.ServerScriptService.PointController",
                            "class_name": "Script",
                            "children": [],
                        }],
                    }],
                },
            }),
        }
        index = kxko.roblox_explorer_instance_index(snapshot)
        self.assertEqual(index["game.Workspace.ServerScriptService.PointController"], "Script")
        self.assertNotIn("game.Workspace.ServerScriptService.Point", index)
        self.assertEqual(index["game.Workspace.ServerScriptService"], "Folder")

    def test_verified_script_selector_prioritises_railway_related_scripts(self):
        snapshot = {
            "result": json.dumps({
                "success": True,
                "tree": {
                    "path": "game",
                    "class_name": "DataModel",
                    "children": [{
                        "path": "Workspace",
                        "class_name": "Workspace",
                        "children": [{
                            "path": "Workspace.CustomRailLayout",
                            "class_name": "Folder",
                            "children": [{
                                "path": "Workspace.CustomRailLayout.TrackController",
                                "class_name": "Script",
                                "children": [],
                            }],
                        }],
                    }, {
                        "path": "ServerScriptService.GenericController",
                        "class_name": "Script",
                        "children": [],
                    }],
                },
            }),
        }
        paths = kxko.roblox_verified_script_paths(snapshot)
        self.assertEqual(paths[0], "game.Workspace.CustomRailLayout.TrackController")
        self.assertIn("game.ServerScriptService.GenericController", paths)

    def test_roblox_colour_names_and_rgb_strings_are_normalized(self):
        action = {
            "type": "roblox_studio",
            "operation": "create_instance",
            "arguments": json.dumps({
                "class_name": "Part",
                "name": "SignalHousing",
                "parent_path": "game.Workspace",
                "properties": {
                    "Color": "red",
                    "BackgroundColor3": "rgb(12, 34, 56)",
                },
            }),
        }
        coerced = kxko.coerce_model_action(action)
        args = json.loads(coerced["arguments"])
        self.assertEqual(args["properties"]["Color"], "#FF0000")
        self.assertEqual(args["properties"]["BackgroundColor3"], "#0C2238")

    def test_roblox_rgb_255_arrays_are_scaled_to_unit_channels(self):
        action = {
            "type": "roblox_studio",
            "operation": "update_instance",
            "arguments": json.dumps({
                "path": "game.Workspace.Signal",
                "properties": {"Color": [255, 128, 0]},
            }),
        }
        coerced = kxko.coerce_model_action(action)
        args = json.loads(coerced["arguments"])
        self.assertEqual(args["properties"]["Color"], [1.0, 128 / 255, 0.0])

    def test_explorer_index_rejects_failed_or_malformed_snapshots(self):
        self.assertEqual(kxko.roblox_explorer_instance_index(None), {})
        self.assertEqual(
            kxko.roblox_explorer_instance_index({
                "result": json.dumps({"success": False, "error": "offline"})
            }),
            {},
        )

    def test_successful_explorer_is_not_evaluated_as_a_bridge_failure(self):
        action = {"type": "roblox_studio", "operation": "explorer", "arguments": "{}"}
        result = json.dumps({
            "success": True,
            "place_id": 109680537693500,
            "tree": {"path": "Workspace", "children": []},
        })
        evaluation = kxko.roblox_action_evaluation(action, result)
        self.assertIn("Successfully inspected", evaluation["assessment"])
        self.assertNotIn("failed", evaluation["assessment"].casefold())
        self.assertIn("create_instance", evaluation["next_direction"])
        self.assertEqual(evaluation["usefulness"], "medium")

    def test_successful_instance_creation_is_recognized_as_real_progress(self):
        action = {
            "type": "roblox_studio",
            "operation": "create_instance",
            "arguments": json.dumps({
                "class_name": "Folder",
                "name": "Gameplay",
                "parent_path": "game.Workspace",
            }),
        }
        result = json.dumps({
            "success": True,
            "path": "Workspace.Gameplay",
            "class_name": "Folder",
        })
        evaluation = kxko.roblox_action_evaluation(action, result)
        self.assertIn("successfully created", evaluation["assessment"].casefold())
        self.assertEqual(evaluation["usefulness"], "high")

    def test_read_only_classifier_handles_json_string_arguments(self):
        action = {
            "type": "roblox_studio",
            "operation": "read_script",
            "arguments": json.dumps({"path": "game.ServerScriptService.Controller"}),
        }
        self.assertTrue(kxko.is_read_only_action(action))

    def test_read_only_classifier_uses_top_level_roblox_operation(self):
        explorer = {
            "type": "roblox_studio",
            "operation": "explorer",
            "arguments": '{"root_path":"game.ServerScriptService","max_depth":5}',
        }
        mutation = {
            "type": "roblox_studio",
            "operation": "write_script",
            "arguments": json.dumps({"path": "game.ServerScriptService.Controller", "source": "print('x')"}),
        }
        missing_operation = {"type": "roblox_studio", "arguments": "{}"}

        self.assertTrue(kxko.is_read_only_action(explorer))
        self.assertFalse(kxko.is_read_only_action(mutation))
        self.assertFalse(kxko.is_read_only_action(missing_operation))

    def test_read_only_classifier_handles_non_dictionary_actions(self):
        self.assertFalse(kxko.is_read_only_action("not an action"))
        self.assertTrue(kxko.is_read_only_action({"type": "read_file", "path": "notes.txt"}))


    def test_write_script_requires_complete_source_before_bridge_dispatch(self):
        action = {
            "type": "roblox_studio",
            "operation": "write_script",
            "arguments": json.dumps({"path": "game.ServerScriptService.SignalController"}),
        }
        with self.assertRaisesRegex(ValueError, "write_script requires arguments.source"):
            kxko.validate_action(action)

    def test_malformed_write_is_recovered_to_next_untried_existing_script(self):
        messages = [("owner", "conversation", "message", "Continue Roblox game development in existing Place1.")]
        goals = [(1, "Roblox game development in existing Place1", "active")]
        tree = {
            "success": True,
            "tree": {
                "path": "game",
                "class_name": "DataModel",
                "children": [{
                    "path": "game.ServerScriptService",
                    "class_name": "Folder",
                    "children": [
                        {"path": "game.ServerScriptService.SignalA", "class_name": "Script", "children": []},
                        {"path": "game.ServerScriptService.SignalB", "class_name": "Script", "children": []},
                        {"path": "game.ServerScriptService.SignalC", "class_name": "Script", "children": []},
                    ],
                }],
            },
        }
        action_a = {
            "type": "roblox_studio", "operation": "read_script",
            "arguments": json.dumps({"path": "game.ServerScriptService.SignalA"}, separators=(",", ":")),
        }
        action_b = {
            "type": "roblox_studio", "operation": "read_script",
            "arguments": json.dumps({"path": "game.ServerScriptService.SignalB"}, separators=(",", ":")),
        }
        context = {
            "previous_roblox_explorer": {"result": json.dumps(tree)},
            "recent_actions": [json.dumps(action_a, sort_keys=True, ensure_ascii=False)],
            "recently_failed_actions": [kxko.action_failure_signature(action_b)],
        }
        malformed = {"type": "roblox_studio", "operation": "write_script"}
        recovered = kxko.recover_invalid_roblox_game_action(malformed, messages, goals, context)
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered["operation"], "read_script")
        self.assertEqual(
            json.loads(recovered["arguments"])["path"],
            "game.ServerScriptService.SignalC",
        )
        self.assertTrue(kxko.is_forced_roblox_recovery_action(recovered, True))

    def test_forced_roblox_recovery_is_read_only_only(self):
        mutation = {
            "type": "roblox_studio",
            "operation": "write_script",
            "arguments": json.dumps({"path": "game.ServerScriptService.Signal", "source": "return"}),
        }
        self.assertFalse(kxko.is_forced_roblox_recovery_action(mutation, True))
        self.assertFalse(kxko.is_forced_roblox_recovery_action({
            "type": "roblox_studio", "operation": "explorer", "arguments": "{}"
        }, False))
    def test_actual_bridge_failure_remains_a_failure(self):
        action = {"type": "roblox_studio", "operation": "explorer", "arguments": "{}"}
        result = json.dumps({
            "success": False,
            "error": "Timed out waiting for the Roblox Studio plugin.",
        })
        evaluation = kxko.roblox_action_evaluation(action, result)
        self.assertIn("did not succeed", evaluation["assessment"])
        self.assertIn("exact operation error", evaluation["next_direction"])
        self.assertTrue(kxko.action_result_failed(result))

    def test_paused_rail_builder_task_does_not_override_new_roblox_game_goal(self):
        messages = [(
            "owner-message",
            "conversation",
            "message",
            "Stop the GitHub synchronisation and Rail Builder recovery task for now. "
            "Resume the Roblox game project in the existing Roblox Studio session. "
            "Do not touch unrelated repositories.",
        )]
        stale_goals = [(
            17,
            "UPDATE: inspect LocalScript.rbxmx and remove the duplicate Rail Builder toolbar button",
            "active",
        )]
        self.assertFalse(kxko.roblox_plugin_repair_requested(messages, stale_goals))

    def test_explicit_duplicate_toolbar_repair_is_still_detected(self):
        messages = [(
            "owner-message",
            "conversation",
            "message",
            "Fix the duplicate Rail Builder toolbar button in the Roblox Studio plugin.",
        )]
        self.assertTrue(kxko.roblox_plugin_repair_requested(messages, []))

    def test_generic_bridge_mention_is_not_a_plugin_repair_request(self):
        messages = [(
            "owner-message",
            "conversation",
            "message",
            "Use the Roblox Studio bridge to inspect the existing game and create an object.",
        )]
        self.assertFalse(kxko.roblox_plugin_repair_requested(messages, []))


class ActionValidationAndRailBuilderRecoveryTests(unittest.TestCase):
    def test_run_shell_normalizes_common_display_names(self):
        for supplied, expected in (
            ("PowerShell", "powershell"),
            ("PowerShell console", "powershell"),
            ("Windows PowerShell", "powershell"),
            ("pwsh.exe", "powershell"),
            ("CMD", "cmd"),
            ("Command Prompt", "cmd"),
            ("python3", "python"),
        ):
            action = {
                "type": "run_shell",
                "command": "print('ok')",
                "shell": supplied,
                "cwd": ".",
                "timeout_seconds": 30,
            }
            with self.subTest(shell=supplied):
                kxko.validate_action(action)
                self.assertEqual(action["shell"], expected)

    def test_run_shell_still_rejects_unapproved_shells(self):
        action = {
            "type": "run_shell", "command": "echo no", "shell": "bash",
            "cwd": ".", "timeout_seconds": 30,
        }
        with self.assertRaisesRegex(ValueError, "Shell must be"):
            kxko.validate_action(action)

    def test_cached_rail_builder_write_is_normalized_to_edit(self):
        target = "roblox_studio/KxkoRailBuilder.plugin.lua"
        cached = {"previous_file_read": {
            "path": target, "content": "-- existing source", "truncated": False,
        }}
        action = {"type": "write_file", "path": target, "content": "-- updated source"}
        self.assertEqual(
            kxko.recover_rail_builder_file_action(action, True, cached),
            {"type": "edit_file", "path": target, "content": "-- updated source"},
        )

    def test_incomplete_cached_write_does_not_trigger_another_read(self):
        target = "roblox_studio/KxkoRailBuilder.plugin.lua"
        cached = {"previous_file_read": {
            "path": target, "content": "-- existing source", "truncated": False,
        }}
        action = {"type": "write_file", "path": target}
        self.assertEqual(kxko.recover_rail_builder_file_action(action, True, cached), action)

    def test_first_malformed_file_action_is_redirected_to_exact_source_read(self):
        target = "roblox_studio/KxkoRailBuilder.plugin.lua"
        self.assertEqual(
            kxko.recover_rail_builder_file_action({"type": "write_file"}, True, {}),
            {"type": "read_file", "path": target},
        )

    def test_cached_source_rejects_unrelated_target_without_rereading(self):
        target = "roblox_studio/KxkoRailBuilder.plugin.lua"
        cached = {"previous_file_read": {
            "path": target, "content": "-- existing source", "truncated": False,
        }}
        result = kxko.recover_rail_builder_file_action(
            {"type": "write_file", "path": "other.lua", "content": "-- other"},
            True, cached,
        )
        self.assertEqual(result, {"type": "invalid_rail_builder_target"})

    def test_cached_source_is_not_truncated_to_1500_characters(self):
        source = "x" * 8000
        compact = kxko.compact_gateway_user_context({
            "goal": "Update Rail Builder",
            "previous_file_read": {
                "path": "roblox_studio/KxkoRailBuilder.plugin.lua",
                "content": source,
                "truncated": False,
            },
        })
        self.assertEqual(compact["previous_file_read"]["content"], source)


if __name__ == "__main__":
    unittest.main()
