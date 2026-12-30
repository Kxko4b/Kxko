import json
import unittest
from collections import Counter

import blender_tools
from blender_loft import EXAMPLE, loft_sections


class LoftTests(unittest.TestCase):
    def test_shell_is_closed_and_consistently_wound(self):
        vertices, faces = loft_sections(json.loads(EXAMPLE)["sections"])
        edges = Counter((f[i], f[(i + 1) % len(f)]) for f in faces for i in range(len(f)))
        self.assertEqual(len(vertices), 32)
        self.assertTrue(all(n == 1 and edges[(b, a)] == 1 for (a, b), n in edges.items()))

    def test_scene_validation_expands_sections(self):
        scene = blender_tools.validate_scene({"name": "t", "objects": [json.loads(EXAMPLE)]})
        obj = scene["objects"][0]
        self.assertEqual((len(obj["vertices"]), len(obj["faces"])), (32, 26))
        self.assertNotIn("sections", obj)

    def test_unordered_sections_are_rejected_with_reason(self):
        with self.assertRaisesRegex(ValueError, "increasing x"):
            loft_sections([[1, 1, 0, 2], [0, 1, 0, 2]])


if __name__ == "__main__":
    unittest.main()
