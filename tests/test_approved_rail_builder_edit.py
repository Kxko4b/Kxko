import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class ApprovedRailBuilderEditTests(unittest.TestCase):
    def test_exact_approved_plugin_source_can_be_edited(self):
        with tempfile.TemporaryDirectory() as temp:
            plugin_dir = Path(temp) / "Roblox" / "Plugins"
            plugin_dir.mkdir(parents=True)
            source = plugin_dir / "LocalScript.rbxmx"
            source.write_text("<roblox>before</roblox>", encoding="utf-8")

            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                action = {
                    "type": "edit_file",
                    "path": str(source),
                    "content": "<roblox>after</roblox>",
                }
                approved = kxko.external_path_target(action)
                result = kxko.execute_action(action, approved_path=str(approved))

            self.assertEqual(result, "Successfully updated " + str(source))
            self.assertEqual(source.read_text(encoding="utf-8"), "<roblox>after</roblox>")

    def test_unrelated_external_xml_edit_remains_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            roblox_root = Path(temp) / "Roblox"
            plugin_dir = roblox_root / "Plugins"
            plugin_dir.mkdir(parents=True)
            unrelated = plugin_dir / "OtherPlugin.rbxmx"
            unrelated.write_text("<roblox />", encoding="utf-8")

            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                action = {
                    "type": "edit_file",
                    "path": str(unrelated),
                    "content": "<roblox>changed</roblox>",
                }
                with self.assertRaises(PermissionError):
                    kxko.external_path_target(action)


if __name__ == "__main__":
    unittest.main()
