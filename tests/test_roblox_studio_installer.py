import tempfile
import unittest
from pathlib import Path

from roblox_studio_installer import install_plugin


PLUGIN_FILENAME = "RobloxStudioBridge.plugin.lua"


class RobloxStudioInstallerTests(unittest.TestCase):
    def test_installs_missing_plugin(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / PLUGIN_FILENAME
            target_dir = root / "Plugins"
            source.write_text("-- Kxko bridge", encoding="utf-8")

            result = install_plugin(
                source_path=source,
                plugin_dir=target_dir,
                windows=True,
                studio_running=False,
            )

            target = target_dir / PLUGIN_FILENAME
            self.assertTrue(result["success"])
            self.assertEqual(result["status"], "installed")
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_text(encoding="utf-8"), "-- Kxko bridge")
            self.assertFalse(result["restart_required"])

    def test_updates_existing_plugin_and_keeps_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / PLUGIN_FILENAME
            target_dir = root / "Plugins"
            target_dir.mkdir()
            target = target_dir / PLUGIN_FILENAME
            source.write_text("-- new bridge", encoding="utf-8")
            target.write_text("-- old bridge", encoding="utf-8")

            result = install_plugin(
                source_path=source,
                plugin_dir=target_dir,
                windows=True,
                studio_running=True,
            )

            self.assertTrue(result["success"])
            self.assertEqual(result["status"], "updated")
            self.assertEqual(target.read_text(encoding="utf-8"), "-- new bridge")
            backup = Path(result["backup_path"])
            self.assertEqual(backup.read_text(encoding="utf-8"), "-- old bridge")
            self.assertTrue(result["restart_required"])

    def test_leaves_identical_plugin_untouched(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / PLUGIN_FILENAME
            target_dir = root / "Plugins"
            target_dir.mkdir()
            target = target_dir / PLUGIN_FILENAME
            source.write_text("-- same bridge", encoding="utf-8")
            target.write_text("-- same bridge", encoding="utf-8")

            result = install_plugin(
                source_path=source,
                plugin_dir=target_dir,
                windows=True,
                studio_running=False,
            )

            self.assertTrue(result["success"])
            self.assertEqual(result["status"], "already_current")
            self.assertIsNone(result.get("backup_path"))


if __name__ == "__main__":
    unittest.main()
