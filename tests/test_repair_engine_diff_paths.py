import json
import unittest

from kxko_repair_engine import _changed_paths, _extract_diff


class GitDiffPathNormalizationTests(unittest.TestCase):
    def _payload(self, diff):
        return {"text": json.dumps({"unified_diff": diff})}

    def test_normalizes_unprefixed_git_header_and_file_markers(self):
        diff = (
            "diff --git kxko.py kxko.py\n"
            "--- kxko.py\n"
            "+++ kxko.py\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
        )
        normalized = _extract_diff(self._payload(diff))
        self.assertIn("diff --git a/kxko.py b/kxko.py", normalized)
        self.assertIn("--- a/kxko.py", normalized)
        self.assertIn("+++ b/kxko.py", normalized)
        self.assertEqual(_changed_paths(normalized), ["kxko.py"])

    def test_normalizes_unprefixed_markers_when_git_header_is_prefixed(self):
        diff = (
            "diff --git a/kxko.py b/kxko.py\n"
            "--- kxko.py\n"
            "+++ kxko.py\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
        )
        normalized = _extract_diff(self._payload(diff))
        self.assertIn("--- a/kxko.py", normalized)
        self.assertIn("+++ b/kxko.py", normalized)
        self.assertEqual(_changed_paths(normalized), ["kxko.py"])

    def test_rejects_mismatched_paths(self):
        diff = (
            "diff --git kxko.py sync_service.py\n"
            "--- kxko.py\n"
            "+++ sync_service.py\n"
            "@@ -1 +1 @@\n-old\n+new\n"
        )
        normalized = _extract_diff(self._payload(diff))
        with self.assertRaises(Exception):
            _changed_paths(normalized)


if __name__ == "__main__":
    unittest.main()
