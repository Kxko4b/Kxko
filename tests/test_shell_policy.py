import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from kxko_runtime.shell_policy import references_retired_v2_path, shell_approval_reason


class ShellPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def action(self, command, *, shell="powershell", cwd="."):
        return {
            "type": "run_shell",
            "command": command,
            "shell": shell,
            "cwd": cwd,
            "timeout_seconds": 30,
        }

    def test_workspace_development_commands_can_run_without_approval(self):
        for command in (
            "python -m unittest discover -s tests -v",
            "py -m py_compile kxko.py",
            "git status --short",
            "git diff --stat",
            "npm run build",
            "deno check supabase/functions/index.ts",
            "ollama list",
            "Get-ChildItem",
        ):
            with self.subTest(command=command):
                self.assertIsNone(shell_approval_reason(self.action(command), allowed_root=self.root))

    def test_destructive_and_system_control_commands_require_approval(self):
        for command in (
            "Remove-Item .\\important.txt",
            "git reset --hard",
            "git push origin main",
            "git branch -d old-feature",
            "git branch --delete old-feature",
            "pip install package-name",
            "winget install Example.App",
            "Stop-Service Example",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(shell_approval_reason(self.action(command), allowed_root=self.root))

    def test_command_chaining_requires_approval(self):
        reason = shell_approval_reason(
            self.action("python -m unittest; Remove-Item .\\important.txt"),
            allowed_root=self.root,
        )
        self.assertIn("chaining", reason)

    def test_external_paths_require_approval(self):
        reason = shell_approval_reason(
            self.action("Get-ChildItem C:\\Users\\someone"),
            allowed_root=self.root,
        )
        self.assertIn("path outside", reason)


    def test_relative_working_directory_uses_actual_executor_base(self):
        workspace = self.root / "workspace"
        workspace.mkdir()
        # A relative '..' resolves to the installation root, which is allowed.
        self.assertIsNone(shell_approval_reason(
            self.action("python -m unittest", cwd=".."),
            allowed_root=self.root,
            base_directory=workspace,
        ))
        # Two levels up resolves outside the permitted installation root.
        reason = shell_approval_reason(
            self.action("python -m unittest", cwd="../.."),
            allowed_root=self.root,
            base_directory=workspace,
        )
        self.assertIn("outside", reason)

    def test_working_directory_outside_kxko_requires_approval(self):
        outside = self.root.parent
        reason = shell_approval_reason(
            self.action("python -m unittest", cwd=str(outside)),
            allowed_root=self.root,
        )
        self.assertIn("outside", reason)


    def test_windows_percent_environment_variable_paths_require_approval(self):
        outside = str(self.root.parent)
        with patch.dict(os.environ, {"KXKO_TEST_OUTSIDE": outside}):
            reason = shell_approval_reason(
                self.action("python -m unittest", cwd="%KXKO_TEST_OUTSIDE%"),
                allowed_root=self.root,
            )
        self.assertIn("outside", reason)

    def test_posix_environment_variable_paths_require_approval(self):
        outside = str(self.root.parent)
        with patch.dict(os.environ, {"KXKO_TEST_OUTSIDE": outside}):
            reason = shell_approval_reason(
                self.action("python -m unittest", cwd="$KXKO_TEST_OUTSIDE"),
                allowed_root=self.root,
            )
        self.assertIn("outside", reason)


    def test_powershell_ampersand_chaining_requires_approval(self):
        reason = shell_approval_reason(
            self.action("python -m unittest & echo second-command"),
            allowed_root=self.root,
        )
        self.assertIn("chaining", reason)

    def test_newline_command_chaining_requires_approval(self):
        reason = shell_approval_reason(
            self.action("python -m unittest\nRemove-Item .\\important.txt"),
            allowed_root=self.root,
        )
        self.assertIn("chaining", reason)

    def test_parent_directory_command_path_requires_approval(self):
        reason = shell_approval_reason(
            self.action("Get-ChildItem ..\\outside"),
            allowed_root=self.root,
        )
        self.assertIn("path outside", reason)


    def test_arbitrary_windows_environment_paths_require_approval(self):
        for command in (
            "Get-ChildItem %TEMP%",
            "Get-ChildItem $env:TEMP",
            "Get-ChildItem $HOME",
        ):
            with self.subTest(command=command):
                reason = shell_approval_reason(
                    self.action(command),
                    allowed_root=self.root,
                )
                self.assertIn("path outside", reason)


    def test_retired_v2_path_is_permanently_blocked_in_shell_commands(self):
        for command in (
            r"Get-ChildItem workspace\repos\V2",
            r"type C:\Users\Kxko\workspace\repos\V2\secret.txt",
            "python -c \"print('workspace/repos/V2')\"",
        ):
            with self.subTest(command=command):
                self.assertTrue(references_retired_v2_path(command))

    def test_similarly_named_non_retired_paths_are_not_blocked(self):
        self.assertFalse(references_retired_v2_path(r"Get-ChildItem workspace\repos\V2-like"))
        self.assertFalse(references_retired_v2_path(r"Get-ChildItem workspace\repos\V20"))

    def test_unknown_command_requires_approval(self):
        reason = shell_approval_reason(
            self.action("powershell -EncodedCommand SGVsbG8="),
            allowed_root=self.root,
        )
        self.assertIsNotNone(reason)


if __name__ == "__main__":
    unittest.main()
