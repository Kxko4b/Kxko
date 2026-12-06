import unittest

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

    def test_rejects_environment_and_traversal_paths(self):
        for path in (".env", "../outside.py", "supabase/migrations/secret.py"):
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

    def test_low_confidence_diagnosis_never_requests_patch(self):
        called = []
        with self.assertRaises(RepairRejected):
            apply_nvidia_repair(
                __import__("pathlib").Path("."),
                "task",
                {"analysis": {"confidence": "medium", "requires_owner_approval": False}},
                lambda _diagnosis: called.append(True),
            )
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
