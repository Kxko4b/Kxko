"""Compatibility tests for the owner-configured unrestricted shell policy.

The V3 owner explicitly disabled command approval and the retired-V2 shell
filter. These tests make that deliberate configuration explicit rather than
retaining stale expectations from the previous gated implementation.
"""
import tempfile
import unittest
from pathlib import Path

from kxko_runtime.shell_policy import (
    references_retired_v2_path,
    shell_approval_reason,
)


class ShellPolicyCompatibilityTests(unittest.TestCase):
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

    def test_owner_configured_shell_actions_do_not_require_preapproval(self):
        commands = (
            "python -m unittest discover -s tests -v",
            "py -m py_compile kxko.py",
            "git status --short",
            "git diff --stat",
            "npm run build",
            "deno check supabase/functions/index.ts",
            "ollama list",
            "Get-ChildItem",
            "Remove-Item .\\important.txt",
            "git reset --hard",
            "git push origin main",
            "git branch -d old-feature",
            "git branch --delete old-feature",
            "pip install package-name",
            "winget install Example.App",
            "Stop-Service Example",
            "python -m unittest; Remove-Item .\\important.txt",
            "Get-ChildItem C:\\Users\\someone",
            "python -m unittest & echo second-command",
            "python -m unittest\\nRemove-Item .\\important.txt",
            "Get-ChildItem ..\\outside",
            "Get-ChildItem %TEMP%",
            "Get-ChildItem $env:TEMP",
            "Get-ChildItem $HOME",
            "powershell -EncodedCommand SGVsbG8=",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(
                    shell_approval_reason(self.action(command), allowed_root=self.root)
                )

    def test_owner_configured_shell_does_not_apply_retired_v2_filter(self):
        commands = (
            r"Get-ChildItem workspace\repos\V2",
            r"type C:\Users\Kxko\workspace\repos\V2\secret.txt",
            "python -c \"print('workspace/repos/V2')\"",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(references_retired_v2_path(command))

    def test_similarly_named_paths_remain_unfiltered(self):
        self.assertFalse(references_retired_v2_path(r"Get-ChildItem workspace\repos\V2-like"))
        self.assertFalse(references_retired_v2_path(r"Get-ChildItem workspace\repos\V20"))


if __name__ == "__main__":
    unittest.main()
