"""Regression tests for deterministic next-step guidance after tool results."""
import unittest

from kxko_runtime.agent import ContinuousToolAgent


class ToolResultGuidanceTests(unittest.TestCase):
    def test_successful_read_tells_model_to_use_contents_without_rereading(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "read_file", "-- plugin source\nlocal value = 1"
        )
        self.assertIn("read_file call succeeded", guidance)
        self.assertIn("do not read the same path again", guidance)
        self.assertIn("edit_file", guidance)

    def test_malformed_write_tells_model_to_supply_both_required_fields(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "write_file",
            {"success": False, "error": "Malformed write_file action (missing fields: content, path)."},
        )
        self.assertIn("BOTH path and content", guidance)
        self.assertIn("edit_file", guidance)

    def test_existing_file_write_error_switches_to_edit_file(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "write_file",
            {"success": False, "error": "File already exists: plugin.lua"},
        )
        self.assertIn("use edit_file", guidance)

    def test_invalid_shell_error_uses_canonical_shell_names(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "run_shell",
            {"success": False, "error": "Shell must be powershell, cmd, or python."},
        )
        self.assertIn("powershell, cmd, or python", guidance)

    def test_unrelated_tool_results_do_not_add_noise(self):
        self.assertIsNone(
            ContinuousToolAgent._tool_result_guidance(
                "list_files", {"success": True, "files": ["a.txt"]}
            )
        )


if __name__ == "__main__":
    unittest.main()
