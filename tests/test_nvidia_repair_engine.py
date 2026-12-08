import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from kxko_repair_engine import (
    RepairRejected,
    _changed_paths,
    _extract_diff,
    _generate_apply_and_test_repair,
    _validate_patch_test_coverage,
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
        payload = {"text": '{"unified_diff":"diff --git a/kxko.py b/kxko.py\\n"}'}
        self.assertTrue(_extract_diff(payload).startswith("diff --git "))
        with self.assertRaises(RepairRejected):
            _extract_diff({"text": "I recommend changing kxko.py"})

    def test_requires_matching_regression_test_before_patch_application(self):
        with self.assertRaisesRegex(RepairRejected, "Python source changes require"):
            _validate_patch_test_coverage(["kxko.py"])
        _validate_patch_test_coverage(["kxko.py", "tests/test_kxko.py"])

    def test_requires_same_language_regression_test(self):
        with self.assertRaisesRegex(RepairRejected, "TypeScript source changes require"):
            _validate_patch_test_coverage([
                "supabase/functions/kxko-agent-v2/index.ts",
                "tests/test_agent.py",
            ])
        _validate_patch_test_coverage([
            "supabase/functions/kxko-agent-v2/index.ts",
            "tests/test_agent.ts",
        ])

    def test_retries_when_applied_patch_fails_its_regression_test(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
            (repo / "sample.py").write_text("VALUE = 1\\n", encoding="utf-8")
            subprocess.run(["git", "add", "sample.py"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)

            def patch_for(expected):
                test_source = [
                    "import unittest",
                    "import sample",
                    "class SampleTests(unittest.TestCase):",
                    "    def test_value(self):",
                    f"        self.assertEqual(sample.VALUE, {expected})",
                    "if __name__ == '__main__':",
                    "    unittest.main()",
                ]
                patch = (
                    "diff --git a/sample.py b/sample.py\\n"
                    "--- a/sample.py\\n+++ b/sample.py\\n"
                    "@@ -1 +1 @@\\n-VALUE = 1\\n+VALUE = 2\\n"
                    "diff --git a/tests/test_sample.py b/tests/test_sample.py\\n"
                    "new file mode 100644\\n--- /dev/null\\n+++ b/tests/test_sample.py\\n"
                    "@@ -0,0 +1,7 @@\\n" +
                    "".join("+" + line + "\\n" for line in test_source)
                )
                return {"text": json.dumps({"unified_diff": patch})}

            attempts = []
            def request_patch(diagnosis):
                attempts.append(dict(diagnosis))
                return patch_for(999 if len(attempts) == 1 else 2)

            _, paths, verification = _generate_apply_and_test_repair(
                repo, {"analysis": {"root_cause": "test"}}, request_patch
            )
            self.assertEqual(len(attempts), 2)
            self.assertIn("AssertionError", attempts[1]["repair_feedback"])
            self.assertEqual(paths, ["sample.py", "tests/test_sample.py"])
            self.assertIn("focused regression tests", verification)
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
