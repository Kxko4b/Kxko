import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class ApprovedRailBuilderEditTests(unittest.TestCase):
    def test_exact_approved_plugin_source_is_backed_up_before_narrow_edit(self):
        script = """-- Kxko Rail Builder v3
local toolbar = plugin:CreateToolbar("Kxko Rail Builder")
local openButton = toolbar:CreateButton("Rail Builder", "desc", "")
"""
        original_xml = (
            '<roblox><Item><Properties>'
            '<ProtectedString name="Source"><![CDATA['
            + script + script
            + ']]></ProtectedString><string name="Name">Rail Builder</string>'
            '</Properties></Item></roblox>'
        )
        expected_xml = kxko.deduplicate_rail_builder_plugin_xml(original_xml)
        with tempfile.TemporaryDirectory() as temp:
            plugin_dir = Path(temp) / "Roblox" / "Plugins"
            plugin_dir.mkdir(parents=True)
            source = plugin_dir / "LocalScript.rbxmx"
            original_bytes = original_xml.encode("utf-8")
            source.write_bytes(original_bytes)

            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                action = {
                    "type": "edit_file",
                    "path": str(source),
                    "content": expected_xml,
                }
                approved = kxko.external_path_target(action)
                result = kxko.execute_action(action, approved_path=str(approved))

            backups = list(plugin_dir.glob("LocalScript.rbxmx.backup-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original_bytes)
            self.assertIn(str(backups[0]), result)
            self.assertEqual(source.read_text(encoding="utf-8"), expected_xml)
            self.assertEqual(expected_xml.count("-- Kxko Rail Builder v3"), 1)
            self.assertEqual(expected_xml.count('plugin:CreateToolbar("Kxko Rail Builder")'), 1)
            self.assertEqual(expected_xml.count("toolbar:CreateButton("), 1)

    def test_approved_edit_rejects_changes_beyond_duplicate_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            plugin_dir = Path(temp) / "Roblox" / "Plugins"
            plugin_dir.mkdir(parents=True)
            source = plugin_dir / "LocalScript.rbxmx"
            source.write_text("<roblox />", encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                action = {
                    "type": "edit_file",
                    "path": str(source),
                    "content": "<roblox>changed</roblox>",
                }
                approved = kxko.external_path_target(action)
                with self.assertRaises(ValueError):
                    kxko.execute_action(action, approved_path=str(approved))
            self.assertEqual(source.read_text(encoding="utf-8"), "<roblox />")
            self.assertEqual(list(plugin_dir.glob("LocalScript.rbxmx.backup-*")), [])


    def test_owner_task_fallback_uses_cached_source_and_selects_edit(self):
        script = """-- Kxko Rail Builder v3
local toolbar = plugin:CreateToolbar("Kxko Rail Builder")
local openButton = toolbar:CreateButton("Rail Builder", "desc", "")
"""
        duplicated_xml = (
            '<roblox><Item><Properties>'
            '<ProtectedString name="Source"><![CDATA['
            + script + script
            + ']]></ProtectedString></Properties></Item></roblox>'
        )
        messages = [("owner-message", "conversation", "message",
                     "The installed Roblox Rail Builder plugin has a duplicate toolbar button in LocalScript.rbxmx.")]
        context = {
            "previous_file_read": {
                "path": "C:\\\\Users\\\\halea\\\\AppData\\\\Local\\\\Roblox\\\\Plugins\\\\LocalScript.rbxmx",
                "content": duplicated_xml,
                "truncated": False,
            }
        }

        decision = kxko.owner_task_model_failure_fallback(messages, [], context)

        self.assertEqual(decision["action"]["type"], "edit_file")
        self.assertEqual(
            decision["action"]["path"],
            "%LOCALAPPDATA%\\Roblox\\Plugins\\LocalScript.rbxmx",
        )
        self.assertEqual(decision["action"]["content"].count("-- Kxko Rail Builder v3"), 1)
        self.assertEqual(
            decision["action"]["content"].count('plugin:CreateToolbar("Kxko Rail Builder")'),
            1,
        )
        self.assertEqual(decision["action"]["content"].count("toolbar:CreateButton("), 1)

    def test_unrelated_external_xml_edit_remains_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            plugin_dir = Path(temp) / "Roblox" / "Plugins"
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
