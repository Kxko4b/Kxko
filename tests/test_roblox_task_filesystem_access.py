"""Regression tests for task-independent read-only workspace access."""
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "kxko.py").read_text(encoding="utf-8")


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


if __name__ == "__main__":
    unittest.main()
