import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import kxko
from roblox_studio_bridge import PLUGIN_PROTOCOL_VERSION, RobloxStudioBridge, normalize_scenery_batch_arguments, validate_scenery_batch_arguments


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

    def test_default_bridge_port_is_separate_from_phone_control_server(self):
        bridge = RobloxStudioBridge(Path(self.temp.name) / "default-token.txt")
        self.assertEqual(bridge.port, 8766)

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

    def test_authenticated_plugin_hello_reports_compatible_plugin_version(self):
        request = urllib.request.Request(
            self.base + "/v1/plugin/hello",
            headers={
                "X-Kxko-Token": self.bridge.token,
                "X-Kxko-Plugin-Version": PLUGIN_PROTOCOL_VERSION,
            },
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertTrue(payload["plugin_compatible"])
        self.assertEqual(self.bridge.health()["plugin_version"], PLUGIN_PROTOCOL_VERSION)

    def test_connected_legacy_plugin_is_rejected_before_commands_are_queued(self):
        self.bridge.plugin_last_seen = __import__("time").time()
        self.bridge.plugin_version = None
        with self.assertRaisesRegex(RuntimeError, "plugin is outdated or unverified"):
            self.bridge.execute("status", {})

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

    def test_explorer_path_is_translated_to_plugin_root_path(self):
        captured = {}
        def complete(command, timeout=2):
            captured.update(command)
            pending = self.bridge.pending[command["id"]]
            pending["result"] = {"success": True, "tree": {"path": "Workspace.Kxko_Scenery"}}
            pending["event"].set()
        with patch.object(self.bridge.commands, "put", side_effect=complete):
            result = self.bridge.execute(
                "explorer", {"path": "Workspace.Kxko_Scenery"}
            )
        self.assertTrue(result["success"])
        self.assertEqual(
            captured["arguments"],
            {"root_path": "game.Workspace.Kxko_Scenery"},
        )

    def test_instance_edit_and_delete_are_supported(self):
        self.assertIn("update_instance", __import__("roblox_studio_bridge").ALLOWED_OPERATIONS)
        self.assertIn("delete_instance", __import__("roblox_studio_bridge").ALLOWED_OPERATIONS)

    def test_top_level_service_deletion_is_rejected(self):
        with self.assertRaises(ValueError):
            self.bridge.execute("delete_instance", {"path": "game.Workspace"})

    def test_success_shaped_scenery_blocker_is_still_a_failure(self):
        blocked = json.dumps({
            "success": True,
            "duplicate_suppressed": True,
            "scenery_batch_blocked": True,
            "note": "The scenery batch was not executed.",
        })
        self.assertTrue(kxko.action_result_failed(blocked))

    def test_json_encoded_bridge_failure_is_detected_by_action_result_checker(self):
        failed = json.dumps({
            "success": False,
            "error": "Timed out waiting for the Roblox Studio plugin.",
        })
        succeeded = json.dumps({"success": True, "place_id": 123})

        self.assertTrue(kxko.action_result_failed(failed))
        self.assertFalse(kxko.action_result_failed(succeeded))

    def test_scenery_batch_is_bounded_geometry_only_and_uses_textured_materials(self):
        action = kxko.roblox_scenery_batch_action()
        kxko.validate_action(action)
        arguments = json.loads(action["arguments"])
        total = validate_scenery_batch_arguments(arguments)
        self.assertEqual(action["operation"], "scenery_batch")
        self.assertEqual(arguments["parent_path"], "game.Workspace")
        self.assertGreater(total, 200)
        self.assertLessEqual(total, 10000)
        materials = {
            part["properties"]["Material"]
            for group in arguments["groups"]
            for part in group["parts"]
        }
        self.assertTrue({"Ground", "Grass", "LeafyGrass", "Wood", "WoodPlanks"}.issubset(materials))
        self.assertNotIn("Source", json.dumps(arguments))

    def test_scenery_batch_accepts_more_than_350_parts_but_keeps_a_10000_part_hard_ceiling(self):
        def group(name, count, offset):
            return {
                "name": name,
                "parts": [
                    kxko._scenery_part(
                        "Detail_{:03d}".format(index),
                        (offset + index, 0, 0),
                        (1, 1, 1),
                        "Wood",
                        "#765035",
                    )
                    for index in range(count)
                ],
            }

        payload = {
            "name": "Kxko_Scenery",
            "parent_path": "game.Workspace",
            "groups": [group("DetailA", 200, 0), group("DetailB", 200, 300)],
        }
        self.assertEqual(validate_scenery_batch_arguments(payload), 400)

        too_large = {
            "name": "Kxko_Scenery",
            "parent_path": "game.Workspace",
            "groups": [group("Detail{:02d}".format(i), 201, i * 120) for i in range(15)],
        }
        # 15 x 201 = 3015 parts is now allowed; the documented ceiling is the
        # 40 groups x 250 parts = 10 000 part maximum, so exceed that instead.
        self.assertEqual(validate_scenery_batch_arguments(too_large), 3015)
        way_too_large = {
            "name": "Kxko_Scenery",
            "parent_path": "game.Workspace",
            "groups": [
                group("Huge{:02d}".format(i), 250, i * 300) for i in range(41)
            ],
        }
        with self.assertRaisesRegex(ValueError, "between 1 and 40"):
            validate_scenery_batch_arguments(way_too_large)

    def test_scenery_batch_accepts_static_face_decals(self):
        payload = {
            "name": "Kxko_Scenery",
            "parent_path": "game.Workspace",
            "groups": [{
                "name": "House01",
                "parts": [{
                    "name": "FrontFacade",
                    "properties": {
                        "Anchored": True, "CanCollide": True, "Material": "Brick",
                        "Color": "#B9A58A", "Shape": "Block",
                        "Position": [10, 5, 0], "Size": [12, 10, 1],
                    },
                    "decals": [{"face": "Front", "image_id": "rbxassetid://123456", "transparency": 0}],
                }],
            }],
        }
        self.assertEqual(validate_scenery_batch_arguments(payload), 1)
        payload["groups"][0]["parts"][0]["decals"][0]["image_id"] = "https://example.com/house.jpg"
        with self.assertRaisesRegex(ValueError, "external URLs are not supported"):
            validate_scenery_batch_arguments(payload)

    def test_tiny_fence_batches_and_origin_placeholder_props_are_rejected(self):
        fence_parts = []
        for index in range(8):
            fence_parts.append({
                "name": "FieldFencePost_{}".format(index),
                "properties": {
                    "Anchored": True, "CanCollide": True, "Material": "Wood",
                    "Color": "#6B3A2A", "Shape": "Block",
                    "Position": [index * 2, 0.5, 0], "Size": [0.2, 1, 0.2],
                },
            })
        payload = {"name": "Kxko_Scenery", "parent_path": "game.Workspace",
                   "groups": [{"name": "VillageDetails144", "parts": fence_parts}]}
        with self.assertRaisesRegex(ValueError, "tiny fence-only batch"):
            validate_scenery_batch_arguments(payload)

        payload["groups"] = [{
            "name": "VillageProps",
            "parts": [{
                "name": name,
                "properties": {
                    "Anchored": True, "CanCollide": False, "Material": "Wood",
                    "Color": "#6B513A", "Shape": "Block",
                    "Position": [0, 0, 0], "Size": [1, 1, 1],
                },
            } for name in ("VillageWell", "VillageSign", "VillageBench", "VillageBarrel", "VillageLampPost")],
        }]
        with self.assertRaisesRegex(ValueError, "same position"):
            validate_scenery_batch_arguments(payload)

    def test_reserved_scenery_root_cannot_be_reused_as_a_child_group(self):
        payload = {
            "name": "Kxko_Scenery", "parent_path": "game.Workspace",
            "groups": [{
                "name": "Kxko_Scenery",
                "parts": [{
                    "name": "Wall",
                    "properties": {
                        "Anchored": True, "CanCollide": True, "Material": "Brick",
                        "Color": "#C4A882", "Shape": "Block",
                        "Position": [0, 5, 0], "Size": [8, 10, 1],
                    },
                }],
            }],
        }
        with self.assertRaisesRegex(ValueError, "fixed root model"):
            validate_scenery_batch_arguments(payload)

    def test_scenery_batch_fills_fixed_root_for_incomplete_model_payload(self):
        normalized = normalize_scenery_batch_arguments({
            "arguments": {
                "operation": "scenery_batch",
                "groups": [{"name": "Village", "parts": [{
                    "name": "Wall",
                    "properties": {
                        "Anchored": True, "CanCollide": True, "Material": "Brick",
                        "Color": "#C4A882", "Position": [0, 5, 0], "Size": [8, 10, 6]
                    },
                }]}],
            }
        })
        self.assertEqual(normalized["name"], "Kxko_Scenery")
        self.assertEqual(normalized["parent_path"], "game.Workspace")
        self.assertEqual(validate_scenery_batch_arguments(normalized), 1)

    def test_scenery_batch_unwraps_payload_envelope_and_canonicalizes_root_alias(self):
        normalized = normalize_scenery_batch_arguments({
            "operation": "scenery_batch",
            "payload": {
                "name": "VillageScenery",
                "parent_path": "game.Workspace.Kxko_Scenery",
                "groups": [{"name": "Village", "parts": [{
                    "name": "Wall",
                    "properties": {
                        "Anchored": True, "CanCollide": True, "Material": "Brick",
                        "Color": "#C4A882", "Position": [0, 5, 0], "Size": [8, 10, 6]
                    },
                }]}],
            },
        })
        self.assertEqual(normalized["name"], "Kxko_Scenery")
        self.assertEqual(normalized["parent_path"], "game.Workspace")
        self.assertEqual(validate_scenery_batch_arguments(normalized), 1)

    def test_delete_instance_accepts_parent_and_child_alias(self):
        captured = {}
        def complete(command, timeout=2):
            captured.update(command)
            pending = self.bridge.pending[command["id"]]
            pending["result"] = {"success": True, "deleted_path": "game.Workspace.Kxko_Scenery.Village"}
            pending["event"].set()
        with patch.object(self.bridge.commands, "put", side_effect=complete):
            result = self.bridge.execute(
                "delete_instance",
                {"parent_path": "Workspace.Kxko_Scenery", "name": "Village"},
            )
        self.assertTrue(result["success"])
        self.assertEqual(captured["arguments"]["path"], "game.Workspace.Kxko_Scenery.Village")

    def test_scenery_batch_normalizes_nested_tool_payload_and_wedge_shapes(self):
        payload = json.loads(kxko.roblox_scenery_batch_action()["arguments"])
        payload["groups"] = [{
            "name": "Village",
            "parts": [
                {"name": "Wall", "properties": {
                    "Anchored": True, "CanCollide": True, "Material": "Brick",
                    "Color": "#C4A882", "Position": [0, 5, 0], "Size": [8, 10, 6]
                }},
                {"name": "Roof", "properties": {
                    "Anchored": True, "CanCollide": True, "Material": "WoodPlanks",
                    "Color": "#8B4513", "Shape": "Wedge",
                    "Position": [0, 13, 0], "Size": [9, 3, 7]
                }},
            ],
        }]
        wrapped = {"arguments": {"operation": "scenery_batch", **payload}}
        normalized = normalize_scenery_batch_arguments(wrapped)
        self.assertEqual(normalized["name"], "Kxko_Scenery")
        self.assertEqual(normalized["groups"][0]["parts"][0]["properties"]["Shape"], "Block")
        roof = normalized["groups"][0]["parts"][1]
        self.assertEqual(roof["class_name"], "WedgePart")
        self.assertNotIn("Shape", roof["properties"])
        self.assertEqual(validate_scenery_batch_arguments(normalized), 2)

    def test_scenery_batch_unwraps_fixed_root_nested_inside_groups(self):
        payload = {
            "groups": [{
                "name": "Kxko_Scenery",
                "parent_path": "game.Workspace",
                "groups": [{
                    "name": "Village",
                    "parts": [{
                        "name": "HouseWall",
                        "properties": {
                            "Anchored": True, "CanCollide": True, "Material": "Brick",
                            "Color": "#C4A882", "Position": [0, 5, 0], "Size": [8, 10, 6],
                        },
                    }],
                }],
            }],
        }
        normalized = normalize_scenery_batch_arguments(payload)
        self.assertEqual(normalized["name"], "Kxko_Scenery")
        self.assertEqual(normalized["parent_path"], "game.Workspace")
        self.assertEqual([group["name"] for group in normalized["groups"]], ["Village"])
        self.assertEqual(validate_scenery_batch_arguments(normalized), 1)

    def test_scenery_batch_flattens_nested_category_wrappers_to_leaf_models(self):
        payload = {
            "groups": [{
                "name": "Village",
                "parent_path": "game.Workspace",
                "groups": [{
                    "name": "Kxko_Scenery",
                    "parent_path": "game.Workspace",
                    "groups": [{
                        "name": "House01",
                        "parts": [{
                            "name": "Wall",
                            "properties": {
                                "Anchored": True, "CanCollide": True, "Material": "Brick",
                                "Color": "#C4A882", "Position": [0, 5, 0], "Size": [8, 10, 6],
                            },
                        }],
                    }],
                }],
            }],
        }
        normalized = normalize_scenery_batch_arguments(payload)
        self.assertEqual([group["name"] for group in normalized["groups"]], ["House01"])
        self.assertEqual(validate_scenery_batch_arguments(normalized), 1)

    def test_scenery_batch_recovers_class_name_misplaced_in_material(self):
        for class_name in ("WedgePart", "CornerWedgePart"):
            payload = {
                "name": "Kxko_Scenery",
                "parent_path": "game.Workspace",
                "groups": [{
                    "name": "HouseRoof",
                    "parts": [{
                        "name": "RoofSlope",
                        "class_name": "Part",
                        "properties": {
                            "Anchored": True, "CanCollide": True,
                            "Material": class_name, "Color": "#654321",
                            "Shape": "Block", "Position": [0, 8, 0],
                            "Size": [12, 4, 10],
                        },
                    }],
                }],
            }
            normalized = normalize_scenery_batch_arguments(payload)
            roof = normalized["groups"][0]["parts"][0]
            self.assertEqual(roof["class_name"], class_name)
            self.assertEqual(roof["properties"]["Material"], "SmoothPlastic")
            self.assertNotIn("Shape", roof["properties"])
            self.assertEqual(validate_scenery_batch_arguments(normalized), 1)

    def test_scenery_batch_supports_wedge_roof_geometry(self):
        arguments = {
            "name": "Kxko_Scenery",
            "parent_path": "game.Workspace",
            "groups": [{
                "name": "Cottage",
                "parts": [{
                    "name": "RoofSlope",
                    "class_name": "WedgePart",
                    "properties": {
                        "Anchored": True, "CanCollide": False,
                        "Material": "Slate", "Color": "#5A3E2B",
                        "Position": [0, 8, 0], "Size": [12, 4, 10],
                    },
                }],
            }],
        }
        self.assertEqual(validate_scenery_batch_arguments(arguments), 1)
        arguments["groups"][0]["parts"][0]["properties"]["Shape"] = "Block"
        with self.assertRaisesRegex(ValueError, "do not support the Shape"):
            validate_scenery_batch_arguments(arguments)

    def test_scenery_batch_rejects_non_workspace_parent_and_validates_texture_assets(self):
        arguments = json.loads(kxko.roblox_scenery_batch_action()["arguments"])
        invalid_parent = dict(arguments, parent_path="game.ServerScriptService")
        with self.assertRaisesRegex(ValueError, "restricted to the Kxko_Scenery model"):
            validate_scenery_batch_arguments(invalid_parent)
        neon_material = json.loads(json.dumps(arguments))
        neon_material["groups"][0]["parts"][0]["properties"]["Material"] = "Neon"
        self.assertGreater(validate_scenery_batch_arguments(neon_material), 0)

        all_materials = json.loads(json.dumps(arguments))
        all_materials["groups"][0]["parts"][0]["properties"]["Material"] = "ForceField"
        self.assertGreater(validate_scenery_batch_arguments(all_materials), 0)

        textured = json.loads(json.dumps(arguments))
        textured["groups"][0]["parts"][0]["textures"] = [{
            "face": "Front", "texture_id": "rbxassetid://123456789",
            "studs_per_tile_u": 4, "studs_per_tile_v": 4,
        }]
        self.assertGreater(validate_scenery_batch_arguments(textured), 0)

        invalid_texture = json.loads(json.dumps(textured))
        invalid_texture["groups"][0]["parts"][0]["textures"][0]["texture_id"] = "https://example.com/texture.png"
        with self.assertRaisesRegex(ValueError, "rbxassetid"):
            validate_scenery_batch_arguments(invalid_texture)

    def test_scenery_batch_is_dispatched_through_authenticated_plugin_queue(self):
        arguments = json.loads(kxko.roblox_scenery_batch_action()["arguments"])
        def complete(command, timeout=2):
            self.assertEqual(command["operation"], "scenery_batch")
            self.assertEqual(command["arguments"]["name"], "Kxko_Scenery")
            pending = self.bridge.pending[command["id"]]
            pending["result"] = {"success": True, "created_groups": 23, "created_parts": 300}
            pending["event"].set()
        with patch.object(self.bridge.commands, "put", side_effect=complete):
            result = self.bridge.execute("scenery_batch", arguments)
        self.assertTrue(result["success"])
        self.assertGreater(result["created_parts"], 200)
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
                    arguments = {"class_name": class_name}
                    if class_name in {"Script", "ModuleScript"}:
                        arguments["source"] = "return true"
                    result = self.bridge.execute("create_instance", arguments)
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

    def test_create_instance_gives_spatial_parts_anchored_geometry_defaults(self):
        captured = {}

        def complete(command, timeout=2):
            captured.update(command["arguments"])
            pending = self.bridge.pending[command["id"]]
            pending["result"] = {"success": True, "class_name": "Part"}
            pending["event"].set()

        with patch.object(self.bridge.commands, "put", side_effect=complete):
            self.bridge.execute("create_instance", {"class_name": "Part"})

        properties = captured["properties"]
        self.assertTrue(properties["Anchored"])
        self.assertEqual(properties["Size"], [4, 1, 2])
        self.assertEqual(properties["Shape"], "Block")

    def test_create_instance_keeps_explicit_geometry_values(self):
        captured = {}

        def complete(command, timeout=2):
            captured.update(command["arguments"])
            pending = self.bridge.pending[command["id"]]
            pending["result"] = {"success": True, "class_name": "Part"}
            pending["event"].set()

        with patch.object(self.bridge.commands, "put", side_effect=complete):
            self.bridge.execute("create_instance", {
                "class_name": "Part",
                "properties": {"Size": [2, 8, 2], "Anchored": False},
            })

        properties = captured["properties"]
        self.assertEqual(properties["Size"], [2, 8, 2])
        self.assertFalse(properties["Anchored"])

    def test_create_instance_missing_class_has_actionable_error(self):
        with self.assertRaisesRegex(ValueError, "requires a class_name field"):
            self.bridge.execute("create_instance", {"name": "NewPart", "parent_path": "game.Workspace"})

    def test_truncated_lua_is_rejected_before_reaching_studio(self):
        with patch.object(self.bridge, "start", lambda: None), \
             patch.object(self.bridge.commands, "put") as put:
            with self.assertRaisesRegex(ValueError, "Lua syntax validation"):
                self.bridge.execute(
                    "write_script",
                    {
                        "path": "game.ServerScriptService.Main",
                        "source": "local function broken()\n  if true then\n",
                    },
                )
            put.assert_not_called()
            with self.assertRaisesRegex(ValueError, "Lua syntax validation"):
                self.bridge.execute(
                    "create_instance",
                    {
                        "class_name": "Script",
                        "name": "Main",
                        "parent_path": "game.ServerScriptService",
                        "source": "local x = {1, 2, 3",
                    },
                )
            put.assert_not_called()

    def test_valid_lua_script_still_reaches_studio(self):
        def complete(command, timeout=2):
            pending = self.bridge.pending[command["id"]]
            pending["result"] = {"success": True, "path": "game.ServerScriptService.Main"}
            pending["event"].set()
        with patch.object(self.bridge.commands, "put", side_effect=complete):
            result = self.bridge.execute(
                "write_script",
                {
                    "path": "game.ServerScriptService.Main",
                    "source": "local function f(x: number): number\n  if x > 0 then\n    return x\n  end\n  return 0\nend\nprint(f(1))",
                },
            )
        self.assertTrue(result["success"])

    def test_authenticated_plugin_poll_returns_empty_timeout(self):
        request = urllib.request.Request(
            self.base + "/v1/plugin/poll",
            headers={"X-Kxko-Token": self.bridge.token},
        )
        with urllib.request.urlopen(request, timeout=18) as response:
            self.assertEqual(response.status, 204)


if __name__ == "__main__":
    unittest.main()
