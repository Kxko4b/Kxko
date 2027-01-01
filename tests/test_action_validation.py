"""Regression tests for action validation and Rail Builder file recovery."""
import unittest

import kxko


class ActionValidationTests(unittest.TestCase):
    def test_run_shell_normalizes_common_display_names(self):
        for supplied, expected in (
            ("PowerShell", "powershell"),
            ("PowerShell console", "powershell"),
            ("Windows PowerShell", "powershell"),
            ("pwsh.exe", "powershell"),
            ("CMD", "cmd"),
            ("Command Prompt", "cmd"),
            ("python3", "python"),
        ):
            action = {
                "type": "run_shell",
                "command": "print('ok')",
                "shell": supplied,
                "cwd": ".",
                "timeout_seconds": 30,
            }
            with self.subTest(shell=supplied):
                kxko.validate_action(action)
                self.assertEqual(action["shell"], expected)

    def test_run_shell_supplies_safe_defaults_for_omitted_optional_fields(self):
        action = {"type": "run_shell", "command": "Write-Output test"}
        kxko.validate_action(action)
        self.assertEqual(action["shell"], "powershell")
        self.assertEqual(action["cwd"], str(kxko.WORKSPACE))
        self.assertEqual(action["timeout_seconds"], 60)
    def test_run_shell_still_rejects_unapproved_shells(self):
        action = {
            "type": "run_shell",
            "command": "echo no",
            "shell": "bash",
            "cwd": ".",
            "timeout_seconds": 30,
        }
        with self.assertRaisesRegex(ValueError, "Shell must be"):
            kxko.validate_action(action)

    def test_cached_rail_builder_write_is_normalized_to_edit(self):
        target = "roblox_studio/KxkoRailBuilder.plugin.lua"
        cached = {
            "previous_file_read": {
                "path": target,
                "content": "-- existing source",
                "truncated": False,
            }
        }
        action = {"type": "write_file", "path": target, "content": "-- updated source"}
        self.assertEqual(
            kxko.recover_rail_builder_file_action(action, True, cached),
            {"type": "edit_file", "path": target, "content": "-- updated source"},
        )

    def test_incomplete_cached_write_does_not_trigger_another_read(self):
        target = "roblox_studio/KxkoRailBuilder.plugin.lua"
        cached = {
            "previous_file_read": {
                "path": target,
                "content": "-- existing source",
                "truncated": False,
            }
        }
        action = {"type": "write_file", "path": target}
        self.assertEqual(
            kxko.recover_rail_builder_file_action(action, True, cached),
            action,
        )

    def test_first_malformed_file_action_is_redirected_to_exact_source_read(self):
        target = "roblox_studio/KxkoRailBuilder.plugin.lua"
        self.assertEqual(
            kxko.recover_rail_builder_file_action(
                {"type": "write_file"}, True, {}
            ),
            {"type": "read_file", "path": target},
        )

    def test_cached_source_rejects_an_unrelated_file_target_without_rereading(self):
        target = "roblox_studio/KxkoRailBuilder.plugin.lua"
        cached = {
            "previous_file_read": {
                "path": target,
                "content": "-- existing source",
                "truncated": False,
            }
        }
        result = kxko.recover_rail_builder_file_action(
            {"type": "write_file", "path": "other.lua", "content": "-- other"},
            True,
            cached,
        )
        self.assertEqual(result, {"type": "invalid_rail_builder_target"})

    def test_cached_source_is_not_truncated_to_1500_characters(self):
        source = "x" * 8000
        compact = kxko.compact_gateway_user_context({
            "goal": "Update Rail Builder",
            "previous_file_read": {
                "path": "roblox_studio/KxkoRailBuilder.plugin.lua",
                "content": source,
                "truncated": False,
            },
        })
        self.assertEqual(compact["previous_file_read"]["content"], source)


if __name__ == "__main__":
    unittest.main()
