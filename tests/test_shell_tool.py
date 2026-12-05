import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class ShellToolTests(unittest.TestCase):
    def test_validate_accepts_supported_shells_and_integer_timeout(self):
        for shell in ("powershell", "cmd", "python"):
            action = {
                "type": "run_shell",
                "command": "print('hello')" if shell == "python" else "Write-Output 'hello'",
                "shell": shell,
                "cwd": ".",
                "timeout_seconds": 30,
            }
            kxko.validate_action(action)

    def test_validate_rejects_unknown_shell(self):
        with self.assertRaisesRegex(ValueError, "Shell must be"):
            kxko.validate_action({
                "type": "run_shell",
                "command": "print('hello')",
                "shell": "bash",
                "cwd": ".",
                "timeout_seconds": 30,
            })

    def test_validate_rejects_invalid_timeout(self):
        with self.assertRaisesRegex(ValueError, "timeout"):
            kxko.validate_action({
                "type": "run_shell",
                "command": "print('hello')",
                "shell": "python",
                "cwd": ".",
                "timeout_seconds": 0,
            })

    def test_execute_python_returns_structured_stdout_and_exit_code(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(kxko, "WORKSPACE", Path(folder)):
            result = kxko.execute_action({
                "type": "run_shell",
                "command": "print('Kxko V2 shell OK')",
                "shell": "python",
                "cwd": ".",
                "timeout_seconds": 20,
            })
        self.assertTrue(result["success"])
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("Kxko V2 shell OK", result["stdout"])
        self.assertEqual(result["stderr"], "")

    def test_execute_python_reports_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(kxko, "WORKSPACE", Path(folder)):
            result = kxko.execute_action({
                "type": "run_shell",
                "command": "raise SystemExit(7)",
                "shell": "python",
                "cwd": ".",
                "timeout_seconds": 20,
            })
        self.assertFalse(result["success"])
        self.assertEqual(result["exit_code"], 7)


if __name__ == "__main__":
    unittest.main()
