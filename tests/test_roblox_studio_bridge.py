import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import kxko
from roblox_studio_bridge import RobloxStudioBridge


class RobloxStudioBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.bridge = RobloxStudioBridge(Path(self.temp.name) / "token.txt", port=0)
        self.bridge.start()
        self.port = self.bridge.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.bridge.close()
        self.temp.cleanup()

    def test_token_is_generated_and_persisted(self):
        self.assertGreaterEqual(len(self.bridge.token), 40)
        self.assertEqual(self.bridge.token_path.read_text(encoding="utf-8"), self.bridge.token)

    def test_health_is_loopback_status_only(self):
        with urllib.request.urlopen(self.base + "/health", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["plugin_connected"])

    def test_plugin_poll_requires_token(self):
        request = urllib.request.Request(self.base + "/v1/plugin/poll")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=2)
        self.assertEqual(caught.exception.code, 401)

    def test_plugin_hello_requires_token(self):
        request = urllib.request.Request(self.base + "/v1/plugin/hello")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=2)
        self.assertEqual(caught.exception.code, 401)

    def test_authenticated_plugin_hello_marks_connected(self):
        request = urllib.request.Request(
            self.base + "/v1/plugin/hello",
            headers={"X-Kxko-Token": self.bridge.token},
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(response.status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(self.bridge.health()["plugin_connected"])

    def test_existing_script_write_is_allowed_without_extra_approval(self):
        # The Studio plugin is the authenticated, loopback-only execution boundary.
        # The active Roblox development goal itself is the owner's authorisation.
        def complete(command, timeout=2):
            pending = self.bridge.pending[command["id"]]
            pending["result"] = {"success": True, "path": "game.ServerScriptService.Main"}
            pending["event"].set()
        with patch.object(self.bridge.commands, "put", side_effect=complete):
            result = self.bridge.execute("write_script", {"path": "game.ServerScriptService.Main", "source": "print('x')"})
        self.assertTrue(result["success"])

    def test_instance_edit_and_delete_are_supported(self):
        self.assertIn("update_instance", __import__("roblox_studio_bridge").ALLOWED_OPERATIONS)
        self.assertIn("delete_instance", __import__("roblox_studio_bridge").ALLOWED_OPERATIONS)

    def test_top_level_service_deletion_is_rejected(self):
        with self.assertRaises(ValueError):
            self.bridge.execute("delete_instance", {"path": "game.Workspace"})

    def test_json_encoded_bridge_failure_is_detected_by_action_result_checker(self):
        failed = json.dumps({
            "success": False,
            "error": "Timed out waiting for the Roblox Studio plugin.",
        })
        succeeded = json.dumps({"success": True, "place_id": 123})

        self.assertTrue(kxko.action_result_failed(failed))
        self.assertFalse(kxko.action_result_failed(succeeded))

    def test_invalid_operation_is_rejected(self):
        with self.assertRaises(ValueError):
            self.bridge.execute("execute_code", {})

    def test_roblox_action_accepts_object_arguments_and_normalizes_to_json(self):
        action = {
            "type": "roblox_studio",
            "operation": "create_instance",
            "arguments": {
                "class_name": "Part",
                "name": "TestPart",
                "parent_path": "game.Workspace",
            },
        }
        kxko.validate_action(action)
        self.assertIsInstance(action["arguments"], str)
        self.assertEqual(json.loads(action["arguments"])["class_name"], "Part")

    def test_roblox_script_source_is_moved_out_of_properties(self):
        action = {
            "type": "roblox_studio",
            "operation": "create_instance",
            "arguments": {
                "class_name": "Script",
                "name": "TestScript",
                "parent_path": "game.ServerScriptService",
                "properties": {"Source": "print('hello')"},
            },
        }
        kxko.validate_action(action)
        arguments = json.loads(action["arguments"])
        properties = arguments.pop("properties")
        self.assertEqual(properties, {})
        self.assertEqual(arguments["source"], "print('hello')")

    def test_common_building_classes_are_allowlisted(self):
        for class_name in (
            "Part", "MeshPart", "WedgePart", "CornerWedgePart", "TrussPart",
            "Model", "Folder", "Script", "ModuleScript", "HingeConstraint",
            "WeldConstraint", "Frame", "TextLabel", "ImageLabel",
        ):
            with self.subTest(class_name=class_name):
                # Queue a fake Studio completion to exercise the full bridge validation path.
                def complete(command, timeout=2):
                    pending = self.bridge.pending[command["id"]]
                    pending["result"] = {"success": True, "class_name": class_name}
                    pending["event"].set()
                with patch.object(self.bridge.commands, "put", side_effect=complete):
                    result = self.bridge.execute("create_instance", {"class_name": class_name})
                self.assertTrue(result["success"])

    def test_instance_class_rejection_names_the_actual_class(self):
        with self.assertRaisesRegex(ValueError, "HttpService"):
            self.bridge.execute("create_instance", {"class_name": "HttpService", "name": "Bad", "parent_path": "game"})

    def test_create_instance_accepts_model_class_field_aliases(self):
        for key in ("className", "ClassName", "instance_class", "instanceClass", "class"):
            with self.subTest(key=key):
                def complete(command, timeout=2):
                    pending = self.bridge.pending[command["id"]]
                    self.assertEqual(command["arguments"]["class_name"], "Part")
                    pending["result"] = {"success": True, "class_name": "Part"}
                    pending["event"].set()
                with patch.object(self.bridge.commands, "put", side_effect=complete):
                    result = self.bridge.execute("create_instance", {key: "Part"})
                self.assertTrue(result["success"])

    def test_create_instance_missing_class_has_actionable_error(self):
        with self.assertRaisesRegex(ValueError, "requires a class_name field"):
            self.bridge.execute("create_instance", {"name": "NewPart", "parent_path": "game.Workspace"})

    def test_authenticated_plugin_poll_returns_empty_timeout(self):
        request = urllib.request.Request(
            self.base + "/v1/plugin/poll",
            headers={"X-Kxko-Token": self.bridge.token},
        )
        with urllib.request.urlopen(request, timeout=18) as response:
            self.assertEqual(response.status, 204)


if __name__ == "__main__":
    unittest.main()
