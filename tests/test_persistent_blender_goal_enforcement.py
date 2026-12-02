import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class PersistentBlenderGoalEnforcementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name)
        (self.workspace / "Koploper.ICMm3_17460_autosave.blend").write_bytes(b"test blend")
        self.filename = "Koploper.ICMm3_17460_autosave.blend"
        self.body_object = {
            "name": "Koploper main car body",
            "type": "MESH",
            "location": [0.0, 0.0, 2.0],
            "dimensions": [18.0, 2.8, 3.8],
            "vertices": 8000,
            "polygons": 4000,
        }
        self.inspection = {
            "path": self.filename,
            "result": json.dumps({
                "scene": "Koploper",
                "object_count": 1,
                "camera": "Camera",
                "objects": [self.body_object],
            }),
        }

    def tearDown(self):
        self.temp.cleanup()

    def call_enforcer(self, action, context):
        with patch.object(kxko, "WORKSPACE", self.workspace):
            decision = {"summary": "model output"}
            result = kxko.enforce_persistent_blender_goal_action(
                action, decision, context
            )
        return result, decision

    def test_missing_inspection_forces_exact_file_inspection(self):
        result, decision = self.call_enforcer(
            {"type": "add_blender_objects_to_file"},
            {"preferred_blender_file": self.filename},
        )
        self.assertEqual(result, {
            "type": "inspect_blender_file",
            "path": self.filename,
        })
        self.assertIn("Inspect the exact", decision["summary"])

    def test_incomplete_add_action_is_recovered_from_inspected_body(self):
        result, decision = self.call_enforcer(
            {"type": "add_blender_objects_to_file"},
            {
                "preferred_blender_file": self.filename,
                "previous_blender_inspection": self.inspection,
            },
        )
        self.assertEqual(result["type"], "add_blender_objects_to_file")
        self.assertEqual(result["path"], self.filename)
        self.assertEqual(len(result["objects"]), 16)
        self.assertEqual(
            sum(item["name"].endswith("wheel 1") for item in result["objects"]),
            2,
        )
        self.assertTrue(all(item["type"] == "cylinder" for item in result["objects"]))
        self.assertIn("wheel and hub assemblies", decision["summary"])

    def test_wrong_path_is_replaced_with_exact_owner_file(self):
        action = {
            "type": "add_blender_objects_to_file",
            "path": "some-other-file.blend",
            "objects": [{
                "name": "Small detail",
                "type": "cube",
                "location": [0, 0, 0],
                "dimensions": [0.2, 0.2, 0.2],
                "color": [0.2, 0.2, 0.2, 1],
            }],
        }
        result, _ = self.call_enforcer(
            action,
            {
                "preferred_blender_file": self.filename,
                "previous_blender_inspection": self.inspection,
            },
        )
        self.assertEqual(result["path"], self.filename)
        self.assertEqual(result["objects"], action["objects"])

    def test_repeated_inspection_uses_cached_report_instead_of_looping(self):
        result, _ = self.call_enforcer(
            {"type": "inspect_blender_file", "path": self.filename},
            {
                "preferred_blender_file": self.filename,
                "previous_blender_inspection": self.inspection,
            },
        )
        self.assertEqual(result["type"], "add_blender_objects_to_file")
        self.assertEqual(result["path"], self.filename)

    def test_existing_wheels_are_not_duplicated(self):
        existing = {
            "path": self.filename,
            "result": json.dumps({
                "objects": [
                    self.body_object,
                    {
                        "name": "Existing front wheel",
                        "type": "MESH",
                        "location": [0, 0, 0],
                        "dimensions": [1, 1, 1],
                    },
                ],
            }),
        }
        result, decision = self.call_enforcer(
            {"type": "add_blender_objects_to_file"},
            {
                "preferred_blender_file": self.filename,
                "previous_blender_inspection": existing,
            },
        )
        self.assertEqual(result["type"], "diary")
        self.assertIn("No geometry was changed", result["content"])
        self.assertIn("no safe wheel placement", decision["summary"])

    def test_unrelated_task_is_unchanged(self):
        action = {"type": "observe_desktop"}
        result, _ = self.call_enforcer(action, {"instruction": "Explore another topic"})
        self.assertEqual(result, action)


if __name__ == "__main__":
    unittest.main()
