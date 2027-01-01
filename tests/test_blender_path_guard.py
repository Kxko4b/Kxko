import tempfile
import unittest
from pathlib import Path

import blender_tools
from kxko_runtime.agent import ContinuousToolAgent


class BlenderPathGuardTests(unittest.TestCase):
    def test_invalid_roblox_path_error_lists_real_blend_files(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            blend = workspace / "blender" / "scene_74e4" / "scene.blend"
            blend.parent.mkdir(parents=True)
            blend.write_bytes(b"blend")
            with self.assertRaises(ValueError) as raised:
                blender_tools.inspect_existing_file(
                    "game.ServerScriptService.RailwayCharacterScale",
                    workspace,
                )
            message = str(raised.exception)
            self.assertIn("Only existing .blend files", message)
            self.assertIn("RailwayCharacterScale", message)
            self.assertIn("list_blender_projects", message)
            self.assertIn("scene_74e4", message)

    def test_preflight_rejects_non_blend_paths_before_execution(self):
        blocked = ContinuousToolAgent._preflight_tool_arguments(
            "inspect_blender_file",
            {"path": "game.ServerScriptService.RailwayCharacterScale"},
        )
        self.assertIsInstance(blocked, dict)
        self.assertFalse(blocked["success"])
        self.assertEqual(blocked["error_type"], "blend_path_required")
        self.assertIn("list_blender_projects", blocked["error"])
        self.assertIsNone(ContinuousToolAgent._preflight_tool_arguments(
            "inspect_blender_file",
            {"path": "blender\\scene_74e4\\scene.blend"},
        ))

    def test_missing_blender_path_selects_only_a_unique_task_match(self):
        projects = [
            {"name": "Siemens_Vectron_NS", "blend_file": "blender\\scene_a\\scene.blend"},
            {"name": "BR648", "blend_file": "blender\\scene_b\\scene.blend"},
        ]
        selected = ContinuousToolAgent._select_blender_project_path(
            projects, "Edit the Siemens Vectron NS locomotive model"
        )
        self.assertEqual(selected["blend_file"], projects[0]["blend_file"])

    def test_missing_blender_path_does_not_guess_between_similar_projects(self):
        projects = [
            {"name": "ns_vectron_locomotive", "blend_file": "blender\\scene_a\\scene.blend"},
            {"name": "Siemens_Vectron_NS", "blend_file": "blender\\scene_b\\scene.blend"},
        ]
        selected = ContinuousToolAgent._select_blender_project_path(
            projects, "Continue the NS Vectron model"
        )
        self.assertIsNone(selected)

    def test_pinned_project_redirects_inspection_and_edit_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            project_id = "scene_f0c765308065"
            target = workspace / "blender" / project_id / "scene.blend"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"blend")
            redirected = blender_tools.pin_action_to_existing_project(
                {
                    "type": "inspect_blender_file",
                    "path": "blender/scene_12379bcde009/scene.blend",
                },
                project_id,
                workspace,
            )
            self.assertEqual(
                redirected["path"],
                "blender" + chr(92) + project_id + chr(92) + "scene.blend",
            )

    def test_pinned_project_overwrites_wrong_save_id(self):
        action = blender_tools.pin_action_to_existing_project(
            {
                "type": "save_blender_project",
                "project_db_id": 7,
                "blender_project_id": "scene_12379bcde009",
            },
            "scene_f0c765308065",
            Path("."),
        )
        self.assertEqual(action["blender_project_id"], "scene_f0c765308065")

    def test_pinned_project_blocks_replacement_scene_creation(self):
        with self.assertRaisesRegex(ValueError, "already pinned"):
            blender_tools.pin_action_to_existing_project(
                {"type": "create_blender_scene", "scene": {}},
                "scene_f0c765308065",
                Path("."),
            )

    def test_blender_edit_tool_guidance_requires_discovery_and_exact_path(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "blender_edit",
            {"success": False, "error": "blender_edit requires path to an existing workspace-relative .blend file."},
        )
        self.assertIn("list_blender_projects", guidance)
        self.assertIn("exact", guidance)

    def test_guidance_redirects_model_to_discover_actual_blend_file(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "inspect_blender_file",
            {
                "success": False,
                "error": "ValueError: Only existing .blend files can be inspected or updated.",
            },
        )
        self.assertIn("list_blender_projects", guidance)
        self.assertIn("Do not retry", guidance)


class FreeProviderDefaultTests(unittest.TestCase):
    def test_ai_assist_keeps_paid_openai_opt_in_only(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "supabase" / "functions" / "kxko-ai-assist" / "index.ts"
        ).read_text(encoding="utf-8")
        self.assertIn("KXKO_ALLOW_PAID_PROVIDERS", source)
        self.assertIn('...(PAID_PROVIDERS_ENABLED ? { "KXKO_API#11": "openai" } : {})', source)
        self.assertNotIn('\n  "KXKO_API#11": "openai",', source)


if __name__ == "__main__":
    unittest.main()
