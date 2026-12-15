import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class ExternalRobloxPluginListingTests(unittest.TestCase):
    def test_listing_is_read_only_scoped_and_recursive(self):
        with tempfile.TemporaryDirectory() as temp:
            roblox_root = Path(temp) / "Roblox"
            installed = roblox_root / "123456" / "InstalledPlugins"
            plugin_dir = installed / "10366079803"
            plugin_dir.mkdir(parents=True)
            (plugin_dir / "Plugin.rbxm").write_bytes(b"fixture")
            (plugin_dir / "notes.txt").write_text("not listed", encoding="utf-8")
            (roblox_root / "outside.lua").write_text("not a plugin", encoding="utf-8")

            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                root_action = {
                    "type": "list_external_files",
                    "path": str(roblox_root),
                    "pattern": "*.rbxm",
                }
                resolved = kxko.external_path_target(root_action)
                self.assertEqual(resolved, roblox_root.resolve())

                root_result = json.loads(
                    kxko.execute_action(root_action, approved_path=str(resolved))
                )
                self.assertEqual(len(root_result["entries"]), 1)
                self.assertEqual(
                    root_result["entries"][0]["relative_path"],
                    str(Path("123456") / "InstalledPlugins" / "10366079803" / "Plugin.rbxm"),
                )
                self.assertTrue(root_result["recursive"])

                plugin_action = {
                    "type": "list_external_files",
                    "path": str(plugin_dir),
                    "pattern": "*.rbxm",
                }
                approved_dir = kxko.external_path_target(plugin_action)
                plugin_result = json.loads(
                    kxko.execute_action(
                        plugin_action,
                        approved_path=str(approved_dir),
                    )
                )
                self.assertEqual(
                    [item["name"] for item in plugin_result["entries"]],
                    ["Plugin.rbxm"],
                )
                self.assertEqual(plugin_result["entries"][0]["relative_path"], "Plugin.rbxm")
                self.assertEqual(plugin_result["entries"][0]["size_bytes"], 7)

    def test_listing_allows_paths_outside_roblox_data_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "OtherApp"
            target.mkdir()
            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                action = {
                    "type": "list_external_files",
                    "path": str(target),
                    "pattern": "*.lua",
                }
                self.assertEqual(kxko.external_path_target(action), target.resolve())

    def test_listing_allows_any_extension(self):
        with tempfile.TemporaryDirectory() as temp:
            roblox_root = Path(temp) / "Roblox"
            roblox_root.mkdir()
            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                action = {
                    "type": "list_external_files",
                    "path": str(roblox_root),
                    "pattern": "*.txt",
                }
                self.assertEqual(kxko.external_path_target(action), roblox_root.resolve())


if __name__ == "__main__":
    unittest.main()
