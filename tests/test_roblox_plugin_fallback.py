import contextlib
import json
import sqlite3
import unittest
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
