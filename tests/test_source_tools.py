import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class RepositorySourceToolsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.source = self.root / "src" / "app.py"
        self.source.parent.mkdir()
        self.source.write_text(
            "\n".join(f"line {number}" for number in range(1, 101)) + "\n",
            encoding="utf-8",
        )
        self.patches = [
            patch.object(kxko, "ROOT", self.root),
            patch.object(kxko, "WORKSPACE", self.workspace),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()

    def test_ranged_read_handles_large_source_without_loading_whole_file(self):
        result = kxko.execute_action({
            "type": "read_file_range",
            "path": str(self.source),
            "start_line": 10,
            "end_line": 12,
        })
        self.assertTrue(result["success"])
        self.assertIn("line 10", result["content"])
        self.assertIn("line 12", result["content"])
        self.assertEqual(result["start_line"], 10)
        self.assertEqual(result["end_line"], 12)

    def test_patch_file_replaces_exact_text_and_creates_verified_backup(self):
        result = kxko.execute_action({
            "type": "patch_file",
            "path": str(self.source),
            "old_text": "line 50",
            "new_text": "patched line 50",
            "replace_all": False,
        })
        self.assertTrue(result["success"])
        self.assertIn("patched line 50", self.source.read_text(encoding="utf-8"))
        backup = Path(result["backup"])
        self.assertTrue(backup.is_file())
        self.assertIn("line 50", backup.read_text(encoding="utf-8"))

    def test_patch_file_rejects_a_no_op_patch(self):
        original = self.source.read_text(encoding="utf-8")
        result = kxko.execute_action({
            "type": "patch_file",
            "path": str(self.source),
            "old_text": "line 50",
            "new_text": "line 50",
            "replace_all": False,
        })
        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "unchanged_file_edit")
        self.assertEqual(self.source.read_text(encoding="utf-8"), original)

    def test_edit_file_rejects_unchanged_complete_rewrite(self):
        original = self.source.read_text(encoding="utf-8")
        result = kxko.execute_action({
            "type": "edit_file",
            "path": str(self.source),
            "content": original,
        })
        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "unchanged_file_edit")
        self.assertEqual(self.source.read_text(encoding="utf-8"), original)

    def test_patch_file_refuses_ambiguous_replacement(self):
        self.source.write_text("same\nsame\n", encoding="utf-8")
        result = kxko.execute_action({
            "type": "patch_file",
            "path": str(self.source),
            "old_text": "same",
            "new_text": "different",
            "replace_all": False,
        })
        self.assertFalse(result["success"])
        self.assertIn("occurs 2 times", result["error"])
        self.assertEqual(self.source.read_text(encoding="utf-8"), "same\nsame\n")

    def test_search_files_finds_matches_and_respects_pattern(self):
        result = kxko.execute_action({
            "type": "search_files",
            "path": str(self.root),
            "query": r"line 7\d",
            "file_pattern": "*.py",
            "max_results": 5,
        })
        self.assertTrue(result["success"])
        self.assertTrue(result["matches"])
        self.assertTrue(all(match["path"].endswith("app.py") for match in result["matches"]))

    def test_credential_files_remain_denied(self):
        secret = self.root / ".env"
        secret.write_text("TOKEN=not-for-kxko\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            kxko.execute_action({"type": "read_file", "path": str(secret)})

    def test_credential_store_paths_remain_denied(self):
        protected_paths = (
            self.root / ".env",
            self.root / ".env.production.local",
            self.root / "credentials.json",
            self.root / "oauth_token.txt",
            self.root / "id_ed25519",
            self.root / "private.pem",
            self.root / ".ssh" / "config",
        )
        for path in protected_paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("NOT A REAL SECRET\n", encoding="utf-8")
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    kxko.execute_action({"type": "read_file", "path": str(path)})

    def test_symlink_to_credential_file_is_denied(self):
        secret = self.root / ".env"
        secret.write_text("NOT A REAL SECRET\n", encoding="utf-8")
        alias = self.root / "ordinary.txt"
        try:
            alias.symlink_to(secret)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks are unavailable on this runner.")
        with self.assertRaises(ValueError):
            kxko.execute_action({"type": "read_file", "path": str(alias)})

    def test_safe_environment_examples_remain_readable(self):
        sample = self.root / ".env.example"
        sample.write_text("PUBLIC_SETTING=example\n", encoding="utf-8")
        result = kxko.execute_action({"type": "read_file", "path": str(sample)})
        self.assertIn("PUBLIC_SETTING=example", result)

    def test_write_file_can_create_repository_source_file(self):
        target = self.root / "src" / "new_module.py"
        result = kxko.execute_action({
            "type": "write_file",
            "path": str(target),
            "content": "VALUE = 1\n",
        })
        self.assertIn("Successfully wrote", result)
        self.assertEqual(target.read_text(encoding="utf-8"), "VALUE = 1\n")


    def test_file_operation_limit_is_100_mib(self):
        self.assertEqual(kxko.MAX_FILE_SIZE, 100 * 1024 * 1024)

    def test_write_file_accepts_content_larger_than_old_50kb_limit(self):
        target = self.root / "src" / "large_module.py"
        payload = "x" * 60_000
        result = kxko.execute_action({
            "type": "write_file",
            "path": str(target),
            "content": payload,
        })
        self.assertIn("Successfully wrote", result)
        self.assertEqual(target.stat().st_size, 60_000)

    def test_ranged_read_and_patch_accept_files_larger_than_old_5mb_limit(self):
        target = self.root / "src" / "large_source.py"
        target.write_text("before\n" + ("padding\n" * 800_000), encoding="utf-8")
        self.assertGreater(target.stat().st_size, 5_000_000)

        ranged = kxko.execute_action({
            "type": "read_file_range",
            "path": str(target),
            "start_line": 1,
            "end_line": 2,
        })
        self.assertTrue(ranged["success"])
        self.assertIn("before", ranged["content"])

        patched = kxko.execute_action({
            "type": "patch_file",
            "path": str(target),
            "old_text": "before",
            "new_text": "after",
            "replace_all": False,
        })
        self.assertTrue(patched["success"])
        self.assertTrue(target.read_text(encoding="utf-8").startswith("after"))

if __name__ == "__main__":
    unittest.main()
