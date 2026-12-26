import unittest

from kxko_runtime.agent.specs import ActionToolAdapter, tool_specs_from_action_fields


class BlenderToolSchemaTests(unittest.TestCase):
    def test_create_scene_schema_exposes_nested_scene_and_mesh_geometry(self):
        spec = tool_specs_from_action_fields(
            {"create_blender_scene": {"scene"}},
            required_fields={"create_blender_scene": {"scene"}},
        )[0]
        scene = spec.parameters["properties"]["scene"]
        self.assertEqual(scene["required"], ["name", "objects"])
        mesh = scene["properties"]["objects"]["items"]
        self.assertIn("mesh", mesh["properties"]["type"]["enum"])
        self.assertIn("vertices", mesh["properties"])
        self.assertIn("faces", mesh["properties"])
        self.assertEqual(mesh["required"], ["name", "type"])

    def test_add_blender_objects_schema_exposes_custom_mesh_fields(self):
        spec = tool_specs_from_action_fields(
            {"add_blender_objects_to_file": {"path", "objects"}},
            required_fields={"add_blender_objects_to_file": {"path", "objects"}},
        )[0]
        obj = spec.parameters["properties"]["objects"]["items"]
        self.assertIn("vertices", obj["properties"])
        self.assertIn("faces", obj["properties"])

    def test_legacy_top_level_objects_are_wrapped_as_scene(self):
        executed = []
        adapter = ActionToolAdapter(
            action_fields={"create_blender_scene": {"scene"}},
            required_fields={"create_blender_scene": {"scene"}},
            validate_action=lambda action: executed.append(dict(action)),
            execute_action=lambda action: {"success": True, "scene": action["scene"]},
        )
        result = adapter.execute("create_blender_scene", {
            "objects": [{"name": "Body", "type": "mesh",
                         "vertices": [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                         "faces": [[0, 1, 2]]}],
        })
        self.assertTrue(result["success"])
        self.assertEqual(executed[0]["scene"]["name"], "Kxko Blender Scene")
        self.assertEqual(executed[0]["scene"]["objects"][0]["type"], "mesh")

    def test_unrelated_top_level_fields_are_not_silently_discarded(self):
        validated = []
        def validate(action):
            if set(action) - {"type", "scene"}:
                raise ValueError("unsupported fields")
            validated.append(dict(action))

        adapter = ActionToolAdapter(
            action_fields={"create_blender_scene": {"scene"}},
            required_fields={"create_blender_scene": {"scene"}},
            validate_action=validate,
            execute_action=lambda action: {"success": True},
        )
        with self.assertRaises(Exception):
            adapter.execute("create_blender_scene", {
                "objects": [{"name": "Body", "type": "cube"}],
                "surprise": True,
            })
        self.assertEqual(validated, [])


if __name__ == "__main__":
    unittest.main()
