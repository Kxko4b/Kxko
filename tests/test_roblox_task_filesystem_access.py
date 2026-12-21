"""Regression tests for task-independent read-only workspace access."""
import ast
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "kxko.py").read_text(encoding="utf-8")
ROBLOX_DOMAIN_SOURCE = (ROOT / "kxko_domains" / "roblox.py").read_text(encoding="utf-8")


class RobloxTaskFilesystemAccessTests(unittest.TestCase):
    def test_legacy_studio_only_filesystem_errors_are_removed(self):
        self.assertNotIn("The active Roblox development task is Studio-only", SOURCE)
        self.assertNotIn("Do not inventory workspace files", SOURCE)

    def test_read_only_workspace_inventory_is_not_skipped_for_roblox(self):
        self.assertIn(
            'files = execute_action({"type": "list_files"}, budget=budget)',
            SOURCE,
        )
        self.assertNotIn(
            'print("WORKSPACE INVENTORY SKIPPED: active Roblox task is Studio-only.")',
            SOURCE,
        )

    def test_discovered_capabilities_must_use_native_invocation_wrapper(self):
        self.assertIn('"native_tool": "invoke_capability"', SOURCE)
        self.assertIn(
            "Do not call a capability identifier such as workspace.directory_tree directly.",
            SOURCE,
        )
        self.assertIn(
            "Never call a returned name directly as a tool.",
            SOURCE,
        )

    def test_workspace_root_is_supported_for_read_only_directory_listing(self):
        self.assertIn(
            "if resolved_listing_path == WORKSPACE.resolve():",
            SOURCE,
        )
        self.assertIn(
            "path = resolved_listing_path",
            SOURCE,
        )

    def test_feature_development_goal_is_not_classified_as_visibility_repair(self):
        tree = ast.parse(ROBLOX_DOMAIN_SOURCE)
        function = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "rail_builder_feature_development_goal"
        )
        namespace = {}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<kxko-source>", "exec"), namespace)
        is_feature_work = namespace["rail_builder_feature_development_goal"]

        goal = (
            1,
            "The Rail Builder is a Roblox Studio plugin. Things to add: snap highlight, "
            "parallel track, settings panel, signal snapping, numeric input for ramp, "
            "S-curve connector and automatic grass clearing.",
            "active",
        )
        self.assertTrue(is_feature_work([goal]))
        self.assertFalse(is_feature_work([(1, "Roblox game development in Place1", "active")]))

    def test_feature_work_exposes_source_editing_and_hides_unrelated_tools(self):
        tree = ast.parse(ROBLOX_DOMAIN_SOURCE)
        function = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "filter_rail_builder_feature_agent_tools"
        )
        namespace = {}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<kxko-source>", "exec"), namespace)

        class Tool:
            def __init__(self, name):
                self.name = name

        tools = [
            Tool("read_file"), Tool("edit_file"), Tool("write_file"),
            Tool("permission_request"), Tool("list_files"),
            Tool("list_blender_projects"), Tool("browser_search"),
            Tool("roblox_studio"), Tool("phone_reply"),
        ]
        names = {
            tool.name
            for tool in namespace["filter_rail_builder_feature_agent_tools"](tools)
        }
        self.assertTrue({"read_file", "edit_file", "write_file", "permission_request"} <= names)
        self.assertFalse({
            "list_files", "list_blender_projects", "browser_search",
            "roblox_studio", "phone_reply",
        } & names)

    def test_feature_work_prompt_targets_existing_plugin_source(self):
        self.assertIn("ACTIVE OWNER TASK — IMPLEMENT RAIL BUILDER FEATURES", SOURCE)
        self.assertIn("roblox_studio/KxkoRailBuilder.plugin.lua", SOURCE)
        self.assertIn("Do NOT investigate plugin visibility", SOURCE)
        self.assertIn("rail_builder_feature_work_directive", SOURCE)

    def test_owner_can_cancel_studio_integration_without_cancelling_plugin_development(self):
        tree = ast.parse(ROBLOX_DOMAIN_SOURCE)
        function = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "roblox_plugin_repair_explicitly_paused"
        )
        isolated = ast.Module(body=[function], type_ignores=[])
        namespace = {"re": re}
        exec(compile(isolated, "<kxko-source>", "exec"), namespace)
        should_pause = namespace["roblox_plugin_repair_explicitly_paused"]

        owner_request = (
            "DO NOT CONTINUE ON THE ROBLOX STUDIO INTEGRATION, THAT IS ALREADY DONE. "
            "YOU NOW HAVE TO MAKE THESE CHANGES TO THE RAIL BUILDER PLUGIN."
        )
        self.assertTrue(should_pause([(1, 1, "owner", owner_request)]))
        self.assertFalse(should_pause([
            (1, 1, "owner", "The Rail Builder plugin stopped showing. Please fix it.")
        ]))


if __name__ == "__main__":
    unittest.main()
