import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class VectronProjectResolutionTests(unittest.TestCase):
    def test_prefers_unique_193_759_saved_project_when_other_vectrons_exist(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            target = workspace / "blender" / "scene_f0c765308065" / "scene.blend"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"blend")
            projects = [
                {
                    "project_id": "scene_f0c765308065",
                    "name": "NS Vectron MS 193 759 - local",
                    "blend_file": "blender/scene_f0c765308065/scene.blend",
                },
                {
                    "project_id": "scene_b8565ae4b0f9",
                    "name": "Vectron test scene",
                    "blend_file": "blender/scene_b8565ae4b0f9/scene.blend",
                },
            ]
            with patch.object(kxko, "discover_blender_projects", return_value=projects):
                resolved = kxko.resolve_task_pinned_blender_project(
                    "Continue the Vectron modelling task", workspace
                )
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved["project_id"], "scene_f0c765308065")
            self.assertEqual(
                Path(resolved["path"]),
                Path("blender") / "scene_f0c765308065" / "scene.blend",
            )


if __name__ == "__main__":
    unittest.main()
