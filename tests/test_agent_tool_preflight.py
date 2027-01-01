import tempfile
import unittest
from pathlib import Path

from kxko_runtime.agent import ContinuousToolAgent


class ToolPreflightValidationTests(unittest.TestCase):
    def test_edit_file_rejects_missing_or_non_string_content(self):
        self.assertEqual(
            ContinuousToolAgent._preflight_tool_arguments("edit_file", {"path": "a.lua"})["error_type"],
            "file_content_must_be_string",
        )
        self.assertEqual(
            ContinuousToolAgent._preflight_tool_arguments(
                "edit_file", {"path": "a.lua", "content": None}
            )["error_type"],
            "file_content_must_be_string",
        )

    def test_valid_file_edit_is_allowed(self):
        self.assertIsNone(
            ContinuousToolAgent._preflight_tool_arguments(
                "edit_file", {"path": "a.lua", "content": "print('ok')"}
            )
        )

    def test_wrapped_file_edit_validates_nested_arguments(self):
        result = ContinuousToolAgent._preflight_tool_arguments(
            "invoke_capability",
            {"name": "workspace.edit_file", "arguments": {"path": "a.lua", "content": 7}},
        )
        self.assertEqual(result["error_type"], "file_content_must_be_string")

    def test_run_shell_allows_omitted_optional_fields_for_safe_defaults(self):
        self.assertIsNone(
            ContinuousToolAgent._preflight_tool_arguments(
                "run_shell", {"command": "Write-Output test"}
            )
        )
    def test_run_shell_rejects_ui_label_instead_of_canonical_shell(self):
        result = ContinuousToolAgent._preflight_tool_arguments(
            "run_shell", {"shell": "PowerShell Console", "command": "Write-Output test"}
        )
        self.assertEqual(result["error_type"], "unsupported_shell")

    def test_vectron_project_discovery_prefers_the_existing_193_759_model(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "list_blender_projects",
            [
                {"name": "NS Vectron MS 193 759 - local", "blend_file": "blender\\\\scene_f0c765308065\\\\scene.blend"},
                {"name": "ns_vectron_locomotive", "blend_file": "blender\\\\scene_b863e2cc28b2\\\\scene.blend"},
            ],
        )
        self.assertIn("scene_f0c765308065", guidance)
        self.assertNotIn("scene_b863e2cc28b2", guidance)
    def test_successful_file_edit_guides_model_to_verification(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "edit_file", {"success": True, "path": "cycles/task/files/a.lua"}
        )
        self.assertIn("verification step", guidance)
        self.assertIn("numbered duplicate versions", guidance)

    def test_implementation_task_intent_is_detected(self):
        self.assertTrue(ContinuousToolAgent._task_requests_concrete_work("Build the RailBuilder plugin"))
        self.assertTrue(ContinuousToolAgent._task_requests_concrete_work("Fix the file editor"))

    def test_research_only_task_is_not_forced_to_mutate(self):
        self.assertFalse(ContinuousToolAgent._task_requests_concrete_work("Research how railway signalling works"))
    def test_wrapped_capability_uses_leaf_tool_guidance(self):
        name = ContinuousToolAgent._guidance_tool_name(
            "invoke_capability", {"name": "workspace.edit_file", "arguments": {}}
        )
        self.assertEqual(name, "edit_file")

    def test_one_named_existing_file_is_treated_as_the_deliverable(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            workspace = repo / "workspace"
            workspace.mkdir()
            plugin = repo / "roblox_studio" / "KxkoRailBuilder.plugin.lua"
            plugin.parent.mkdir()
            plugin.write_text("-- plugin\n", encoding="utf-8")
            named = ContinuousToolAgent._task_names_one_existing_deliverable(
                "Fix roblox_studio/KxkoRailBuilder.plugin.lua so parallel track works.",
                workspace_root=workspace,
                repo_root=repo,
            )
            self.assertEqual(named, plugin.resolve())

    def test_duplicate_guard_guidance_sends_model_back_to_canonical_file(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "write_file",
            {
                "success": False,
                "error_type": "duplicate_deliverable",
                "canonical_path": "C:/project/KxkoRailBuilder.plugin.lua",
            },
        )
        self.assertIn("canonical file", guidance)
        self.assertIn("KxkoRailBuilder.plugin.lua", guidance)
        self.assertIn("must not be retried", guidance)


if __name__ == "__main__":
    unittest.main()