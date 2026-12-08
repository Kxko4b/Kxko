import unittest
from pathlib import Path
from unittest.mock import patch

import kxko_repair_engine


class GitApplyNormalizationTests(unittest.TestCase):
    def test_patch_validation_recounts_hunks_and_fixes_added_line_whitespace(self):
        diff = "diff --git a/kxko.py b/kxko.py\n"
        completed = type("Completed", (), {"returncode": 0, "stdout": ""})()
        with patch.object(kxko_repair_engine.subprocess, "run", return_value=completed) as run:
            result = kxko_repair_engine._run_git_apply(Path("."), diff, check=True)
        self.assertEqual(result.returncode, 0)
        args = run.call_args.args[0]
        self.assertEqual(args[:5], ["git", "apply", "--recount", "--whitespace=fix", "--check"])
        self.assertEqual(args[-1], "-")

    def test_patch_application_uses_same_normalization_as_check(self):
        diff = "diff --git a/kxko.py b/kxko.py\n"
        completed = type("Completed", (), {"returncode": 0, "stdout": ""})()
        with patch.object(kxko_repair_engine.subprocess, "run", return_value=completed) as run:
            kxko_repair_engine._run_git_apply(Path("."), diff, check=False)
        args = run.call_args.args[0]
        self.assertEqual(args[:4], ["git", "apply", "--recount", "--whitespace=fix"])
        self.assertNotIn("--check", args)


if __name__ == "__main__":
    unittest.main()
