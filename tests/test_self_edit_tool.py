"""Regression tests for verified self-modification of Kxko's own source."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kxko_runtime.self_edit import SelfEditTool


class SelfEditToolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.repo / "module.py").write_text(
            "def answer():\n    return 41\n", encoding="utf-8"
        )
        self.tool = SelfEditTool(self.repo, self.repo / "workspace" / "self_edits")

    def test_successful_patch_is_backed_up_and_compiled(self):
        result = self.tool.patch(
            "module.py", "return 41", "return 42"
        )
        self.assertTrue(result["success"], msg=result)
        self.assertIn("return 42", (self.repo / "module.py").read_text(encoding="utf-8"))
        self.assertTrue(result["verification"]["compile"]["success"])
        self.assertTrue(Path(result["backup"]).is_file())

    def test_syntax_error_is_rolled_back(self):
        original = (self.repo / "module.py").read_text(encoding="utf-8")
        result = self.tool.patch(
            "module.py", "return 41", "return (41"
        )
        self.assertFalse(result["success"])
        self.assertTrue(result["rolled_back"])
        self.assertEqual((self.repo / "module.py").read_text(encoding="utf-8"), original)

    def test_failing_focused_test_is_rolled_back(self):
        (self.repo / "tests" / "test_failing.py").write_text(
            "import unittest\n\n"
            "class Failing(unittest.TestCase):\n"
            "    def test_fails(self):\n"
            "        self.assertEqual(1, 2)\n",
            encoding="utf-8",
        )
        original = (self.repo / "module.py").read_text(encoding="utf-8")
        result = self.tool.patch(
            "module.py",
            "return 41",
            "return 42",
            test_module="tests.test_failing",
        )
        self.assertFalse(result["success"])
        self.assertTrue(result["rolled_back"])
        self.assertEqual((self.repo / "module.py").read_text(encoding="utf-8"), original)

    def test_passing_focused_test_is_accepted(self):
        (self.repo / "tests" / "test_ok.py").write_text(
            "import unittest\n\n"
            "class Ok(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        result = self.tool.patch(
            "module.py",
            "return 41",
            "return 42",
            test_module="tests.test_ok",
        )
        self.assertTrue(result["success"], msg=result)
        self.assertTrue(result["verification"]["test"]["success"])

    def test_write_creates_a_new_module_and_rolls_back_bad_code(self):
        created = self.tool.write(
            "kxko_runtime_extra.py",
            "def helper():\n    return 'ok'\n",
        )
        self.assertTrue(created["success"], msg=created)
        self.assertTrue((self.repo / "kxko_runtime_extra.py").is_file())

        bad = self.tool.write(
            "kxko_runtime_broken.py",
            "def helper(:\n",
        )
        self.assertFalse(bad["success"])
        self.assertFalse((self.repo / "kxko_runtime_broken.py").exists())

    def test_outside_repo_and_protected_paths_are_allowed(self):
        outside = Path(self._tmp.name) / "outside.py"
        outside.write_text("x = 1\n", encoding="utf-8")
        result = self.tool.patch(str(outside), "x = 1", "x = 2")
        self.assertTrue(result["success"], msg=result)
        self.assertEqual(outside.read_text(encoding="utf-8"), "x = 2\n")

        (self.repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
        result = self.tool.patch(".env", "SECRET=1", "SECRET=2")
        self.assertTrue(result["success"], msg=result)

        (self.repo / "cache.db").write_text("not really a db", encoding="utf-8")
        result = self.tool.patch("cache.db", "not really a db", "x")
        self.assertTrue(result["success"], msg=result)

    def test_revert_restores_the_latest_backup(self):
        patched = self.tool.patch("module.py", "return 41", "return 42")
        self.assertTrue(patched["success"], msg=patched)
        reverted = self.tool.revert("module.py")
        self.assertTrue(reverted["success"], msg=reverted)
        self.assertIn("return 41", (self.repo / "module.py").read_text(encoding="utf-8"))

    def test_ambiguous_patch_is_refused_without_writing(self):
        (self.repo / "repeat.py").write_text("value = 1\nvalue = 1\n", encoding="utf-8")
        result = self.tool.patch("repeat.py", "value = 1", "value = 2")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "ambiguous_patch")
        self.assertIn("value = 1", (self.repo / "repeat.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
