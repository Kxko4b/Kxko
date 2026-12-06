import contextlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


@contextlib.contextmanager
def memory_agent_state(initial=None):
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE agent_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    for key, value in (initial or {}).items():
        connection.execute(
            "INSERT INTO agent_state(key,value) VALUES(?,?)",
            (key, json.dumps(value)),
        )
    try:
        yield connection
    finally:
        connection.close()


class RobloxPluginFallbackTests(unittest.TestCase):
    def setUp(self):
        self.goals = [
            (17, "Resume the Roblox Studio integration and plugin repair", "active")
        ]

    def test_cached_approved_rail_builder_read_goes_directly_to_safe_edit(self):
        script = """-- Kxko Rail Builder v3
local toolbar = plugin:CreateToolbar("Kxko Rail Builder")
local openButton = toolbar:CreateButton("Rail Builder", "desc", "")
"""
        xml = (
            '<roblox><Item><Properties>'
            '<ProtectedString name="Source"><![CDATA['
            + script + script
            + ']]></ProtectedString><string name="Name">Rail Builder</string>'
            '</Properties></Item></roblox>'
        )
        context = {
            "previous_file_read": {
                "path": r"%LOCALAPPDATA%\Roblox\Plugins\LocalScript.rbxmx",
                "content": xml,
                "truncated": False,
            }
        }
        with patch.object(kxko, "database_connection", memory_agent_state):
            decision = kxko.owner_task_model_failure_fallback([], self.goals, context)

        self.assertEqual(decision["action"]["type"], "edit_file")
        self.assertTrue(decision["action"]["path"].endswith(r"Plugins\LocalScript.rbxmx"))
        self.assertEqual(decision["action"]["content"].count("-- Kxko Rail Builder v3"), 1)
        self.assertEqual(decision["action"]["content"].count('plugin:CreateToolbar("Kxko Rail Builder")'), 1)
        self.assertIn('<string name="Name">Rail Builder</string>', decision["action"]["content"])

    def test_duplicate_helper_refuses_nonidentical_script_copies(self):
        first = """-- Kxko Rail Builder v3
print('first')
"""
        second = """-- Kxko Rail Builder v3
print('different')
"""
        xml = (
            '<roblox><Item><Properties>'
            '<ProtectedString name="Source"><![CDATA['
            + first + second
            + ']]></ProtectedString></Properties></Item></roblox>'
        )
        with self.assertRaises(ValueError):
            kxko.deduplicate_rail_builder_plugin_xml(xml)

    def test_visibility_report_under_active_game_goal_enters_plugin_repair(self):
        message = [(
            "message-id",
            "conversation",
            "message",
            "I restarted Roblox Studio, but the Rail Builder plugin isn't showing anymore.",
        )]
        active_game_goal = [
            (21, "Roblox game development in existing Place1", "active")
        ]
        with patch.object(kxko, "database_connection", memory_agent_state):
            decision = kxko.owner_task_model_failure_fallback(
                message, active_game_goal, {}
            )

        self.assertEqual(decision["goal"], "Inspect the installed Roblox Studio plugin")
        self.assertEqual(decision["action"]["type"], "list_external_files")
        self.assertEqual(decision["action"]["path"], "%LOCALAPPDATA%\\Roblox")

    def test_model_failure_requests_filename_only_listing(self):
        with patch.object(kxko, "database_connection", memory_agent_state):
            decision = kxko.owner_task_model_failure_fallback([], self.goals)

        self.assertEqual(
            decision["action"],
            {
                "type": "list_external_files",
                "path": "%LOCALAPPDATA%\\Roblox",
                "pattern": "*.rbxm*",
            },
        )

    def test_model_failure_reads_only_the_reported_plugin_path(self):
        listing = {
            "entries": [
                {"relative_path": "999999/Plugin.rbxm", "name": "Plugin.rbxm"},
                {
                    "relative_path": "10366079803/Plugin.rbxmx",
                    "name": "Plugin.rbxmx",
                },
            ]
        }
        with patch.object(
            kxko,
            "database_connection",
            lambda: memory_agent_state({"roblox_plugin_listing:*.rbxm*": listing}),
        ):
            decision = kxko.owner_task_model_failure_fallback([], self.goals)

        self.assertEqual(decision["action"]["type"], "read_file")
        self.assertTrue(decision["action"]["path"].endswith(
            "10366079803\\Plugin.rbxmx"
        ))

    def test_model_failure_prefers_the_exact_localscript_source(self):
        listing = {
            "entries": [
                {
                    "relative_path": "1580927855/InstalledPlugins/10366079803/21798391040/Plugin.rbxm",
                    "name": "Plugin.rbxm",
                },
                {
                    "relative_path": "Plugins/LocalScript.rbxmx",
                    "name": "LocalScript.rbxmx",
                },
            ]
        }
        with patch.object(
            kxko,
            "database_connection",
            lambda: memory_agent_state({"roblox_plugin_listing:*.rbxm*": listing}),
        ):
            decision = kxko.owner_task_model_failure_fallback([], self.goals)

        self.assertEqual(decision["action"]["type"], "read_file")
        self.assertTrue(decision["action"]["path"].endswith(
            "Plugins\\LocalScript.rbxmx"
        ))

    def test_external_read_scope_allows_only_the_reported_local_plugin_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            roblox_root = Path(temp_dir) / "Roblox"
            exact_file = roblox_root / "Plugins" / "LocalScript.rbxmx"
            unrelated_file = roblox_root / "Plugins" / "Track-Builder.rbxmx"
            outside_file = Path(temp_dir) / "outside.rbxmx"
            exact_file.parent.mkdir(parents=True)
            exact_file.write_text("<roblox/>", encoding="utf-8")
            unrelated_file.write_text("<roblox/>", encoding="utf-8")
            outside_file.write_text("<roblox/>", encoding="utf-8")

            with patch.dict(kxko.os.environ, {"LOCALAPPDATA": temp_dir}):
                self.assertTrue(kxko.is_roblox_plugin_read_target({
                    "type": "read_file", "path": str(exact_file)
                }))
                self.assertFalse(kxko.is_roblox_plugin_read_target({
                    "type": "read_file", "path": str(unrelated_file)
                }))
                self.assertFalse(kxko.is_roblox_plugin_read_target({
                    "type": "read_file", "path": str(outside_file)
                }))

    def test_model_failure_does_not_read_an_unrelated_plugin(self):
        listing = {
            "entries": [
                {"relative_path": "999999/Plugin.rbxm", "name": "Plugin.rbxm"},
            ]
        }
        with patch.object(
            kxko,
            "database_connection",
            lambda: memory_agent_state({"roblox_plugin_listing:*.rbxm*": listing}),
        ):
            decision = kxko.owner_task_model_failure_fallback([], self.goals)

        self.assertEqual(decision["action"]["type"], "list_external_files")
        self.assertEqual(decision["action"]["pattern"], "*.lua")


if __name__ == "__main__":
    unittest.main()
