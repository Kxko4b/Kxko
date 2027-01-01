import unittest

from kxko_runtime.agent.execution import AgentExecutionMixin


class VectronGeometryQualityGateTests(unittest.TestCase):
    def test_rejects_three_sphere_placeholder(self):
        inspection = {
            "objects": [
                {"type": "MESH", "location": [0, 0, z], "dimensions": [2, 2, 2]}
                for z in (0, 2.2, 4.4)
            ],
            "geometry_quality": {
                "total_vertices": 192,
                "total_faces": 180,
                "primitive_like_ratio": 1.0,
            },
        }
        result = AgentExecutionMixin._assess_vectron_geometry(inspection)
        self.assertFalse(result["passed"])
        self.assertTrue(any("Only 3 mesh objects" in item for item in result["reasons"]))
        self.assertTrue(any("Insufficient mesh topology" in item for item in result["reasons"]))

    def test_accepts_structurally_complete_locomotive_inventory(self):
        objects = [
            {
                "type": "MESH",
                "location": [float(i % 2), 0.0, 1.5],
                "dimensions": [18.3 if i == 0 else 1.0, 3.0 if i == 0 else 0.5, 3.0 if i == 0 else 0.5],
            }
            for i in range(24)
        ]
        result = AgentExecutionMixin._assess_vectron_geometry({
            "objects": objects,
            "geometry_quality": {
                "total_vertices": 18000,
                "total_faces": 12000,
                "primitive_like_ratio": 0.4,
            },
        })
        self.assertTrue(result["passed"], result["reasons"])
        self.assertEqual(result["overall_dimensions"], [19.3, 3.0, 3.0])


if __name__ == "__main__":
    unittest.main()
