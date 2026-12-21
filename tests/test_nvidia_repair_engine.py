import json
import subprocess
import unittest
from pathlib import Path

from kxko_repair_engine import (
    RepairRejected,
    _changed_paths,
    _extract_diff,
    apply_nvidia_repair,
)


class NvidiaRepairEngineTests(unittest.TestCase):
    def test_allows_only_repo_source_and_tests(self):
        diff = (
            "diff --git a/kxko.py b/kxko.py\n"
            "--- a/kxko.py\n+++ b/kxko.py\n@@ -1 +1 @@\n-a\n+b\n"
            "diff --git a/tests/test_repair.py b/tests/test_repair.py\n"
            "--- a/tests/test_repair.py\n+++ b/tests/test_repair.py\n@@ -1 +1 @@\n-a\n+b\n"
        )
        self.assertEqual(
            _changed_paths(diff),
            ["kxko.py", "tests/test_repair.py"],
        )

    def test_normalizes_unprefixed_unified_diff_paths(self):
        patch = (
            "--- kxko.py\n"
            "+++ kxko.py\n"
            "@@ -1 +1 @@\n"
            "-before\n"
            "+after\n"
        )
        normalized = _extract_diff({
            "text": json.dumps({"unified_diff": patch})
        })
        self.assertIn("diff --git a/kxko.py b/kxko.py", normalized)
        self.assertIn("--- a/kxko.py", normalized)
        self.assertIn("+++ b/kxko.py", normalized)
        self.assertEqual(_changed_paths(normalized), ["kxko.py"])

    def test_rejects_mismatched_unprefixed_paths(self):
        patch = (
            "--- kxko.py\n"
            "+++ tests/test_other.py\n"
            "@@ -1 +1 @@\n"
            "-before\n"
            "+after\n"
        )
        with self.assertRaises(RepairRejected):
            _extract_diff({
                "text": __import__("json").dumps({"unified_diff": patch})
            })

    def test_allows_a_new_regular_test_file(self):
        diff = (
            "diff --git a/tests/test_new.py b/tests/test_new.py\n"
            "new file mode 100644\n"
            "index 0000000..1111111\n"
            "--- /dev/null\n"
            "+++ b/tests/test_new.py\n"
            "@@ -0,0 +1 @@\n"
            "+import unittest\n"
        )
        self.assertEqual(_changed_paths(diff), ["tests/test_new.py"])

    def test_rejects_environment_and_traversal_paths(self):
        for path in (".env", "../outside.py", "supabase/migrations/secret.py"):
            diff = (
                f"diff --git a/{path} b/{path}\n"
                f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"
            )
            with self.subTest(path=path), self.assertRaises(RepairRejected):
                _changed_paths(diff)

    def test_rejects_renames_deletions_binary_and_mode_changes(self):
        patches = (
            "diff --git a/kxko.py b/tests/test_safe.py\n"
            "--- a/kxko.py\n+++ b/tests/test_safe.py\n@@ -1 +1 @@\n-a\n+b\n",
            "diff --git a/kxko.py b/kxko.py\n"
            "--- a/kxko.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n",
            "diff --git a/kxko.py b/kxko.py\nGIT binary patch\n",
            "diff --git a/kxko.py b/kxko.py\nold mode 100644\nnew mode 100755\n",
            "diff --git a/tests/test_link.py b/tests/test_link.py\n"
            "new file mode 120000\n--- /dev/null\n+++ b/tests/test_link.py\n",
        )
        for patch in patches:
            with self.subTest(patch=patch[:60]), self.assertRaises(RepairRejected):
                _changed_paths(patch)

    def test_rejects_quoted_or_whitespace_paths(self):
        for path in ("tests/test file.py", 'tests/"test.py'):
            diff = (
                f"diff --git a/{path} b/{path}\n"
                f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"
            )
            with self.subTest(path=path), self.assertRaises(RepairRejected):
                _changed_paths(diff)

    def test_requires_json_unified_diff_from_nvidia(self):
        payload = {
            "text": json.dumps({
                "unified_diff": "diff --git a/kxko.py b/kxko.py\n",
            })
        }
        self.assertTrue(_extract_diff(payload).startswith("diff --git "))
        with self.assertRaises(RepairRejected):
            _extract_diff({"text": "I recommend changing kxko.py"})

    def test_accepts_complete_raw_unified_diff_without_json_wrapper(self):
        raw = (
            "diff --git a/kxko.py b/kxko.py\n"
            "--- a/kxko.py\n+++ b/kxko.py\n"
            "@@ -1 +1 @@\n-before\n+after\n"
        )
        self.assertEqual(_extract_diff({"text": raw}), raw)

    def test_accepts_a_single_fenced_raw_unified_diff(self):
        raw = (
            "```diff\n"
            "diff --git a/kxko.py b/kxko.py\n"
            "--- a/kxko.py\n+++ b/kxko.py\n"
            "@@ -1 +1 @@\n-before\n+after\n"
            "```"
        )
        self.assertTrue(_extract_diff({"text": raw}).startswith("diff --git "))

    def test_git_apply_uses_recount_and_whitespace_fix_for_check_and_apply(self):
        from unittest.mock import patch
        from kxko_repair_engine import _run_git_apply

        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="")
        with patch("kxko_repair_engine.subprocess.run", return_value=completed) as run:
            _run_git_apply(Path("."), "diff --git a/kxko.py b/kxko.py\n", check=True)
            check_args = run.call_args.args[0]
            self.assertEqual(
                check_args,
                ["git", "apply", "--recount", "--whitespace=fix", "--check", "-"],
            )
            _run_git_apply(Path("."), "diff --git a/kxko.py b/kxko.py\n", check=False)
            apply_args = run.call_args.args[0]
            self.assertEqual(
                apply_args,
                ["git", "apply", "--recount", "--whitespace=fix", "-"],
            )

    def test_low_confidence_diagnosis_never_requests_patch(self):
        called = []
        with self.assertRaises(RepairRejected):
            apply_nvidia_repair(
                Path("."),
                "task",
                {"analysis": {"confidence": "medium", "requires_owner_approval": False}},
                lambda _diagnosis: called.append(True),
            )
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
