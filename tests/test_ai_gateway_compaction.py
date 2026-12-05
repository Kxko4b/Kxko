import json
import unittest

import kxko


class GatewayPromptCompactionTests(unittest.TestCase):
    def test_blender_context_keeps_owner_goal_and_prioritizes_train_objects(self):
        objects = [
            {
                "name": f"Generic object {index}",
                "type": "MESH",
                "location": [index, 0, 0],
                "dimensions": [1, 1, 1],
                "vertices": 8,
                "polygons": 6,
            }
            for index in range(120)
        ]
        objects.append({
            "name": "Koploper bogie assembly",
            "type": "MESH",
            "location": [0, 0, 0],
            "dimensions": [2, 1, 0.6],
            "vertices": 400,
            "polygons": 200,
        })
        user = {
            "instruction": "HIGHEST PRIORITY: improve the existing train file.",
            "preferred_blender_file": "Koploper.ICMm3_17460_autosave.blend",
            "previous_blender_inspection": {
                "path": "Koploper.ICMm3_17460_autosave.blend",
                "result": json.dumps({
                    "scene": "Scene",
                    "object_count": len(objects),
                    "camera": "Camera",
                    "render_file": "blender/scene_abc/preview.png",
                    "objects": objects,
                }),
            },
            "projects": [{"name": "Old website project", "status": "active"}],
            "workspace": [f"file_{index}.txt" for index in range(50)],
            "recent_history": ["old event " + str(index) for index in range(20)],
        }

        compact = kxko.compact_gateway_user_context(user, "complex_work")
        self.assertEqual(
            compact["preferred_blender_file"],
            "Koploper.ICMm3_17460_autosave.blend",
        )
        self.assertIn("HIGHEST PRIORITY", compact["instruction"])
        self.assertNotIn("projects", compact)
        report = json.loads(compact["previous_blender_inspection"]["result"])
        self.assertEqual(report["object_count"], len(objects))
        self.assertIn(
            "Koploper bogie assembly",
            [item["name"] for item in report["objects"]],
        )
        self.assertLessEqual(
            len(json.dumps(compact, ensure_ascii=False, separators=(",", ":"))),
            9000,
        )

    def test_decision_evaluation_caps_large_result_and_keeps_action(self):
        user = {
            "goal": "Continue modelling the Koploper train",
            "planned_action": {"type": "inspect_blender_file", "path": "train.blend"},
            "actual_result": "x" * 10000,
            "reflection": "Useful inspection",
            "previous_evaluations": ["old evaluation " + "y" * 500] * 5,
        }
        compact = kxko.compact_gateway_user_context(user, "decision_eval")
        self.assertEqual(len(compact["actual_result"]), 2200)
        self.assertEqual(compact["planned_action"]["type"], "inspect_blender_file")
        self.assertEqual(len(compact["previous_evaluations"]), 2)


    def test_problem_escalation_keeps_provider_failures_and_task_excerpt(self):
        user = {
            "kind": "ai_provider_exhaustion",
            "requested_profile": "engineering",
            "required_fields": ["root_cause", "diagnosis", "repair", "verification"],
            "provider_failures": [
                "Groq HTTP 429: token/day quota exhausted",
                "Cohere HTTP 429: trial monthly request limit",
            ],
            "task_excerpt": (
                "ACTIVE OWNER GOAL: Roblox game development in existing Place1. "
                "Malformed action: read_model had no arguments. "
                "Recent evidence: last Studio bridge call timed out."
            ),
        }

        compact = kxko.compact_gateway_user_context(user, "problem_escalation")

        self.assertEqual(compact["incident_kind"], "ai_provider_exhaustion")
        self.assertEqual(compact["requested_profile"], "engineering")
        self.assertIn("Groq HTTP 429", compact["provider_failures"][0])
        self.assertIn("Cohere HTTP 429", compact["provider_failures"][1])
        self.assertIn("existing Place1", compact["task_excerpt"])
        self.assertEqual(compact["required_fields"], user["required_fields"])


if __name__ == "__main__":
    unittest.main()
