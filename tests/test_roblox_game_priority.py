import contextlib
import json
import sqlite3
from types import SimpleNamespace
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko
from roblox_studio_bridge import RobloxStudioBridge


GAME_SWITCH = (
    "CORRECTION — the active task is Roblox GAME DEVELOPMENT, not GitHub sync, "
    "repository commits, Rail Builder repair, or updating the Studio bridge. "
    "Do not commit or push anything. Continue in the already-open Studio session "
    "and existing Place1. Focus on building the Roblox game."
)


class RobloxGamePriorityTests(unittest.TestCase):
    def test_rail_builder_feature_work_keeps_full_tool_surface(self):
        names = [
            "read_file", "edit_file", "write_file", "run_shell",
            "roblox_studio", "browser_search", "git_diff",
        ]
        tools = [SimpleNamespace(name=name) for name in names]
        self.assertEqual(
            kxko.filter_rail_builder_feature_agent_tools(tools),
            tools,
        )

    def test_resumed_rail_builder_task_replaces_legacy_narrow_directive(self):
        old = (
            "base system rules\n\n"
            "ACTIVE OWNER TASK — IMPLEMENT RAIL BUILDER FEATURES\n"
            "Old rule: only use read_file and edit_file."
        )
        current = (
            "\n\nACTIVE OWNER TASK — DELIVER A COMPLETE, PRODUCTION-QUALITY RAIL BUILDER"
            "\nUse the full registered toolset and deliver one integrated implementation."
        )
        refreshed = kxko.refresh_rail_builder_feature_directive(old, current)
        self.assertNotIn("ACTIVE OWNER TASK — IMPLEMENT RAIL BUILDER FEATURES", refreshed)
        self.assertIn("Use the full registered toolset", refreshed)
        self.assertEqual(
            kxko.refresh_rail_builder_feature_directive(refreshed, current),
            refreshed,
        )

    def test_owner_message_with_kxko_should_instructions_is_actionable(self):
        message = self.owner_message(
            "Kxko should only make one result file, improve that file substantially, "
            "and concentrate on my task in messages instead of hardcoded Roblox priorities."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_owner_message_identity_overrides_an_older_active_goal(self):
        message = self.owner_message(
            "Kxko should improve the existing dashboard file."
        )
        self.assertEqual(
            kxko.owner_task_runtime_identity(
                message,
                active_goal=(99, "New task created from the owner message", "active"),
                project_task_focus={
                    "project_id": 7,
                    "task": {"id": 13},
                },
            ),
            "owner-goal:99",
        )
        self.assertEqual(
            kxko.owner_task_runtime_identity(message),
            "owner-message:owner-message",
        )
        self.assertEqual(
            kxko.owner_task_runtime_identity(
                [],
                active_goal=(99, "New task created from the owner message", "active"),
            ),
            "owner-goal:99",
        )

    def test_owner_behavior_request_about_reading_and_following_messages_is_actionable(self):
        message = self.owner_message(
            "Kxko should see my task in messages, understand it, and concentrate on it "
            "instead of following hardcoded Roblox priorities."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

        ability_message = self.owner_message(
            "Kxko should be able to get the task from my messages and focus on it."
        )
        self.assertTrue(kxko.owner_message_requires_action(ability_message))
        self.assertTrue(kxko.owner_task_replaces_active_work(ability_message))

    def test_quality_over_quantity_instruction_is_in_the_task_system_prompt(self):
        self.assertIn("QUALITY OVER QUANTITY", kxko.KXKO_V2_SYSTEM_PROMPT)
        self.assertIn("versioned duplicates", kxko.KXKO_V2_SYSTEM_PROMPT)
        self.assertIn("make substantive", kxko.KXKO_V2_SYSTEM_PROMPT)

    def test_complete_goal_uses_owner_acceptance_not_a_global_roblox_gate(self):
        with tempfile.TemporaryDirectory() as temp:
            connection = sqlite3.connect(Path(temp) / "memory.db")
            connection.execute(
                "CREATE TABLE goals (id INTEGER PRIMARY KEY, created TEXT, updated TEXT, description TEXT, status TEXT)"
            )
            connection.execute(
                "INSERT INTO goals(created, updated, description, status) "
                "VALUES (?, ?, ?, 'active')",
                ("old", "old", "Improve the local Roblox plugin source as requested",),
            )
            connection.commit()

            @contextlib.contextmanager
            def fake_database_connection():
                try:
                    yield connection
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise

            with patch.object(kxko, "database_connection", fake_database_connection), \
                 patch.object(kxko, "now", return_value="new"), \
                 patch.object(kxko.ROBLOX_BRIDGE, "has_verified_integration", return_value=False) as bridge_check, \
                 patch.object(kxko.application_manager, "close_owned_applications", return_value=[]):
                result = kxko.execute_action({"type": "complete_goal", "id": 1})

            status = connection.execute(
                "SELECT status FROM goals WHERE id=1"
            ).fetchone()[0]
            connection.close()

        self.assertIn("Goal completed.", result)
        self.assertEqual(status, "completed")
        bridge_check.assert_not_called()

    def test_bridge_reports_only_the_missing_current_place_verification_checks(self):
        with tempfile.TemporaryDirectory() as temp:
            bridge = RobloxStudioBridge(Path(temp) / "bridge.token")
            now = __import__("time").time()
            bridge.evidence_path.write_text(json.dumps({
                "place_id": 123,
                "operations": {
                    "status": {"place_id": 123, "at": now},
                    "explorer": {"place_id": 123, "at": now},
                },
            }), encoding="utf-8")
            self.assertEqual(
                bridge.missing_verification_operations(),
                ["create_instance", "playtest"],
            )
            self.assertFalse(bridge.has_verified_integration())

    def test_bridge_treats_other_place_and_stale_checks_as_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            bridge = RobloxStudioBridge(Path(temp) / "bridge.token")
            old = __import__("time").time() - 90000
            bridge.evidence_path.write_text(json.dumps({
                "place_id": 123,
                "operations": {
                    "status": {"place_id": 999, "at": old},
                    "explorer": {"place_id": 123, "at": old},
                    "create_instance": {"place_id": 123, "at": old},
                    "playtest": {"place_id": 123, "at": old},
                },
            }), encoding="utf-8")
            self.assertEqual(
                bridge.missing_verification_operations(),
                ["status", "explorer", "create_instance", "playtest"],
            )

    def owner_message(self, body=GAME_SWITCH):
        return [("owner-message", "conversation", "message", body)]

    def stale_recovery_goal(self):
        return [(
            41,
            "UPDATE: pull GitHub main and continue the Roblox Rail Builder plugin recovery task",
            "active",
        )]

    def test_owner_correction_replaces_stale_recovery_goal(self):
        messages = self.owner_message()
        self.assertTrue(kxko.owner_message_requires_action(messages))
        self.assertTrue(kxko.owner_task_replaces_active_work(messages))
        self.assertTrue(kxko.roblox_game_development_requested(messages, self.stale_recovery_goal()))
        self.assertFalse(kxko.roblox_plugin_repair_requested(messages, self.stale_recovery_goal()))

    def test_explicit_stop_rail_builder_and_resume_game_is_game_development(self):
        messages = self.owner_message(
            "Stop the GitHub synchronisation and Rail Builder recovery task for now. "
            "Resume the Roblox game project in the existing Roblox Studio session. "
            "Treat building the Roblox game as the highest-priority active goal."
        )
        self.assertTrue(kxko.owner_task_replaces_active_work(messages))
        self.assertTrue(kxko.roblox_game_development_requested(messages, []))
        self.assertFalse(kxko.roblox_plugin_repair_requested(messages, self.stale_recovery_goal()))

    def test_rail_builder_visibility_issue_overrides_persistent_game_goal(self):
        messages = self.owner_message(
            "I restarted Roblox Studio, but the Rail Builder plugin isn't showing anymore."
        )
        active_game_goal = [
            (92, "Roblox game development in existing Place1", "active")
        ]

        self.assertTrue(kxko.owner_message_requires_action(messages))
        self.assertTrue(kxko.rail_builder_plugin_visibility_issue(messages))
        self.assertFalse(kxko.roblox_game_development_requested(messages, active_game_goal))
        self.assertTrue(kxko.roblox_plugin_repair_requested(messages, active_game_goal))

    def test_explicit_game_development_correction_still_beats_old_plugin_repair(self):
        messages = self.owner_message(
            "Stop Rail Builder plugin repair for now. Resume Roblox game development "
            "in the existing Place1 and focus on building the game."
        )
        self.assertFalse(kxko.rail_builder_plugin_visibility_issue(messages))
        self.assertTrue(kxko.roblox_game_development_requested(messages, []))
        self.assertFalse(kxko.roblox_plugin_repair_requested(messages, []))

    def test_previously_dismissed_rail_builder_report_is_recovered_once(self):
        message_body = (
            "I restarted Roblox Studio, but the Rail Builder plugin isn't showing anymore."
        )
        with tempfile.TemporaryDirectory() as temp:
            connection = sqlite3.connect(Path(temp) / "memory.db")
            connection.execute(
                "CREATE TABLE phone_inbox (id TEXT, conversation_id TEXT, message_type TEXT, "
                "body TEXT, processed_at TEXT, created_at TEXT)"
            )
            connection.execute(
                "CREATE TABLE agent_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE goals (id INTEGER PRIMARY KEY, created TEXT, updated TEXT, description TEXT, status TEXT)"
            )
            connection.execute(
                "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, description TEXT, status TEXT)"
            )
            connection.execute(
                "INSERT INTO phone_inbox VALUES (?, ?, ?, ?, ?, ?)",
                ("rail-msg", "conversation", "message", message_body, "already-processed", "2026-12-06"),
            )
            connection.commit()

            @contextlib.contextmanager
            def fake_database_connection():
                try:
                    yield connection
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise

            with patch.object(kxko, "database_connection", fake_database_connection), \
                 patch.object(kxko, "now", return_value="now"):
                first = kxko.recover_unactivated_replacement_task()
                self.assertTrue(kxko.activate_replacement_owner_task(first))
                second = kxko.recover_unactivated_replacement_task()

            marker = connection.execute(
                "SELECT value FROM agent_state WHERE key='replacement_owner_task:rail-msg'"
            ).fetchone()
            connection.close()

        self.assertEqual(first[0][0], "rail-msg")
        self.assertEqual(first[0][3], message_body)
        self.assertEqual(second, [])
        self.assertIsNotNone(marker)

    def test_saved_wrong_updater_attempt_keeps_rail_builder_repair_active(self):
        messages = [
            {"role": "system", "content": "Rail Builder is separate from KxkoBridge."},
            {
                "role": "assistant",
                "tool_calls": [{
                    "id": "wrong-updater",
                    "type": "function",
                    "function": {
                        "name": "update_roblox_studio_plugin",
                        "arguments": "{}",
                    },
                }],
            },
            {
                "role": "tool",
                "tool_call_id": "wrong-updater",
                "content": "Kxko Roblox Studio plugin is already up to date.",
            },
        ]
        self.assertTrue(kxko.rail_builder_repair_evident_in_saved_session(messages))

    def test_updater_name_in_prompt_alone_does_not_activate_rail_builder_repair(self):
        messages = [{
            "role": "system",
            "content": (
                "Rail Builder is separate from KxkoBridge. "
                "Do not call update_roblox_studio_plugin for Rail Builder."
            ),
        }]
        self.assertFalse(kxko.rail_builder_repair_evident_in_saved_session(messages))

    def test_direct_rail_builder_repair_is_still_classified_as_plugin_repair(self):
        messages = self.owner_message(
            "Fix the duplicate Rail Builder toolbar button in the installed Roblox Studio plugin."
        )
        self.assertFalse(kxko.roblox_game_development_requested(messages, []))
        self.assertTrue(kxko.roblox_plugin_repair_requested(messages, []))

    def test_paused_plugin_mention_does_not_activate_plugin_repair(self):
        messages = self.owner_message(
            "Stop the Rail Builder plugin repair for now. Resume Roblox game development in Place1."
        )
        self.assertFalse(kxko.roblox_plugin_repair_requested(messages, self.stale_recovery_goal()))
        self.assertTrue(kxko.roblox_game_development_requested(messages, self.stale_recovery_goal()))

    def test_deterministic_fallback_chooses_live_studio_explorer(self):
        action = kxko.roblox_game_development_action(
            self.owner_message(),
            self.stale_recovery_goal(),
            {"recent_actions": [], "recently_failed_actions": []},
        )
        self.assertEqual(action["type"], "roblox_studio")
        self.assertEqual(action["operation"], "explorer")
        arguments = json.loads(action["arguments"])
        self.assertEqual(arguments["root_path"], "game.ServerScriptService")

    def test_deterministic_fallback_reads_script_from_previous_explorer(self):
        previous_explorer = {
            "result": json.dumps({
                "success": True,
                "tree": {
                    "path": "ServerScriptService",
                    "class_name": "Folder",
                    "children": [{
                        "path": "ServerScriptService.PointController",
                        "class_name": "Script",
                        "children": [],
                    }],
                },
            }),
        }
        action = kxko.roblox_game_development_action(
            self.owner_message(),
            self.stale_recovery_goal(),
            {
                "recent_actions": [],
                "recently_failed_actions": [],
                "previous_roblox_explorer": previous_explorer,
            },
        )
        self.assertEqual(action["operation"], "read_script")
        self.assertEqual(
            json.loads(action["arguments"])["path"],
            "game.ServerScriptService.PointController",
        )

    def test_repeated_fallback_explorer_uses_a_different_container(self):
        first = {
            "type": "roblox_studio",
            "operation": "explorer",
            "arguments": json.dumps({"root_path": "game.ServerScriptService", "max_depth": 5}, separators=(",", ":")),
        }
        action = kxko.roblox_game_development_action(
            self.owner_message(),
            self.stale_recovery_goal(),
            {
                "recent_actions": [json.dumps(first, sort_keys=True, ensure_ascii=False)],
                "recently_failed_actions": [],
            },
        )
        self.assertEqual(action["operation"], "explorer")
        self.assertEqual(json.loads(action["arguments"])["root_path"], "game.ReplicatedStorage")

    def test_proceed_scenery_message_is_classified_as_work_not_acknowledged(self):
        messages = self.owner_message(
            "I want you to proceed on developing the game by adding scenerie. "
            "You should not use your vision models, and instead model trees or farms "
            "or whatever, and then place them around the map. Use texture instead of blue wheat."
        )
        self.assertTrue(kxko.owner_message_requires_action(messages))
        focus = kxko.roblox_scenery_focus_from_message(
            messages, [(92, "Roblox game development in existing Place1", "active")]
        )
        self.assertIsNotNone(focus)
        self.assertTrue(focus["disable_vision"])
        self.assertIn("scenerie", focus["message_excerpt"].casefold())
    def test_proceed_scenery_instruction_is_not_treated_as_small_talk(self):
        messages = self.owner_message(
            "I want you to proceed on developing the game by adding scenerie. "
            "You should not use your vision models, and instead model trees or farms "
            "or whatever, and then place them around the map. Use texture instead of blue wheat."
        )
        self.assertTrue(kxko.owner_message_requires_action(messages))
        focus = kxko.roblox_scenery_focus_from_message(
            messages, [(93, "Roblox game development in existing Place1", "active")]
        )
        self.assertIsNotNone(focus)
        self.assertTrue(focus["disable_vision"])
        self.assertEqual(focus["kind"], "scenery")
    def test_scenery_request_is_persisted_and_builds_without_vision_models(self):
        request = self.owner_message(
            "I want you to proceed on developing the game by adding scenerie. "
            "You should not use your vision models; model trees or farms and place them around the map. "
            "Use textured materials, not blue wheat."
        )
        goal = [(90, "Roblox game development in existing Place1", "active")]
        focus = kxko.roblox_scenery_focus_from_message(request, goal)
        self.assertIsNotNone(focus)
        self.assertEqual(focus["kind"], "scenery")
        self.assertTrue(focus["disable_vision"])

        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "memory.db"
            connection = sqlite3.connect(db_path)
            connection.execute("CREATE TABLE agent_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.commit()

            @contextlib.contextmanager
            def fake_database_connection():
                try:
                    yield connection
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise

            with patch.object(kxko, "database_connection", fake_database_connection):
                self.assertTrue(kxko.save_roblox_scenery_focus(focus))
                loaded = kxko.load_roblox_scenery_focus()
                self.assertEqual(loaded["message_excerpt"], focus["message_excerpt"])
                self.assertFalse(kxko.roblox_visual_qa_enabled())

                decision = kxko.owner_task_model_failure_fallback(
                    request, goal, {"roblox_scenery_focus": loaded, "recent_actions": [], "recently_failed_actions": []}
                )
                self.assertEqual(decision["action"]["operation"], "scenery_batch")
                kxko.validate_action(decision["action"])
                arguments = json.loads(decision["action"]["arguments"])
                self.assertEqual(arguments["name"], "Kxko_Scenery")
                materials = {
                    part["properties"]["Material"]
                    for group in arguments["groups"]
                    for part in group["parts"]
                }
                self.assertIn("LeafyGrass", materials)
                self.assertIn("Ground", materials)
                self.assertTrue(kxko.complete_roblox_scenery_focus({
                    "path": "Workspace.Kxko_Scenery", "created_groups": 23, "created_parts": 319
                }))
                self.assertIsNone(kxko.load_roblox_scenery_focus())
                self.assertTrue(kxko.roblox_visual_qa_enabled())
            connection.close()

    def test_blocked_scenery_task_does_not_fall_back_to_script_inspection(self):
        decision = kxko.owner_task_model_failure_fallback(
            self.owner_message(),
            [(91, "Roblox game development in existing Place1", "active")],
            {"roblox_scenery_focus": {"status": "blocked", "blocker": "Studio plugin offline"}},
        )
        self.assertIsNone(decision)
    def test_activation_uses_latest_owner_message_instead_of_roblox_goal_templates(self):
        with tempfile.TemporaryDirectory() as temp:
            connection = sqlite3.connect(Path(temp) / "memory.db")
            connection.execute(
                "CREATE TABLE goals (id INTEGER PRIMARY KEY, created TEXT, updated TEXT, description TEXT, status TEXT)"
            )
            connection.execute(
                "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, description TEXT, status TEXT)"
            )
            connection.execute(
                "CREATE TABLE agent_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO goals(created, updated, description, status) VALUES (?, ?, ?, 'active')",
                ("old", "old", "Old Roblox game-development task",),
            )
            connection.execute(
                "INSERT INTO projects(name, description, status) VALUES (?, ?, 'active')",
                ("Old project", "Old project description"),
            )
            connection.execute(
                "INSERT INTO agent_state(key, value) VALUES ('roblox_task_mode', 'game_development')"
            )
            connection.commit()

            @contextlib.contextmanager
            def fake_database_connection():
                try:
                    yield connection
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise

            body = "New task: improve the existing dashboard file and deliver one result file only."
            messages = [("owner-message-1", "conversation", "message", body)]
            with patch.object(kxko, "database_connection", fake_database_connection), \
                 patch.object(kxko, "now", return_value="new"), \
                 patch.object(kxko.application_manager, "close_owned_applications") as close_apps:
                self.assertTrue(kxko.activate_replacement_owner_task(messages))
                self.assertFalse(kxko.activate_replacement_owner_task(messages))

            goals = connection.execute(
                "SELECT description, status FROM goals ORDER BY id"
            ).fetchall()
            projects = connection.execute(
                "SELECT name, status FROM projects"
            ).fetchall()
            mode = connection.execute(
                "SELECT value FROM agent_state WHERE key='roblox_task_mode'"
            ).fetchone()
            connection.close()

        self.assertEqual(goals, [
            ("Old Roblox game-development task", "superseded"),
            (body, "active"),
        ])
        self.assertEqual(projects, [("Old project", "paused")])
        self.assertIsNone(mode)
        close_apps.assert_not_called()

    def test_malformed_read_model_action_recovers_to_valid_read_only_explorer(self):
        malformed = {
            "type": "roblox_studio",
            "operation": "read_model",
        }
        fallback = kxko.recover_invalid_roblox_game_action(
            malformed,
            self.owner_message(),
            [(52, "Roblox game development in existing Place1", "active")],
            {"recent_actions": [], "recently_failed_actions": []},
        )

        self.assertIsNotNone(fallback)
        self.assertEqual(fallback["type"], "roblox_studio")
        self.assertEqual(fallback["operation"], "explorer")
        arguments = json.loads(fallback["arguments"])
        self.assertIn("root_path", arguments)
        self.assertEqual(kxko.validate_action(fallback), None)

    def test_malformed_roblox_action_does_not_trigger_fallback_for_other_goals(self):
        malformed = {"type": "roblox_studio", "operation": "read_model"}
        fallback = kxko.recover_invalid_roblox_game_action(
            malformed,
            [("owner-message", "conversation", "message", "Work on the unrelated website project.")],
            [(53, "Website development", "active")],
            {"recent_actions": [], "recently_failed_actions": []},
        )
        self.assertIsNone(fallback)

    def test_invalid_action_recovery_reads_script_from_verified_explorer_path(self):
        explorer = {
            "result": json.dumps({
                "success": True,
                "tree": {
                    "path": "ServerScriptService",
                    "class_name": "Folder",
                    "children": [{
                        "path": "ServerScriptService.GameController",
                        "class_name": "Script",
                        "children": [],
                    }],
                },
            }),
        }
        fallback = kxko.recover_invalid_roblox_game_action(
            {"type": "roblox_studio", "operation": "read_model"},
            self.owner_message(),
            [(54, "Roblox game development in existing Place1", "active")],
            {
                "recent_actions": [],
                "recently_failed_actions": [],
                "previous_roblox_explorer": explorer,
            },
        )

        self.assertEqual(fallback["operation"], "read_script")
        self.assertEqual(
            json.loads(fallback["arguments"])["path"],
            "game.ServerScriptService.GameController",
        )
        self.assertEqual(kxko.validate_action(fallback), None)

    def test_owner_history_falls_back_when_runtime_task_id_is_not_phone_conversation_id(self):
        with tempfile.TemporaryDirectory() as temp:
            connection = sqlite3.connect(Path(temp) / "memory.db")
            connection.execute(
                "CREATE TABLE phone_inbox (id TEXT, conversation_id TEXT, body TEXT, "
                "created_at TEXT, processed_at TEXT)"
            )
            connection.executemany(
                "INSERT INTO phone_inbox VALUES (?, ?, ?, ?, ?)",
                [
                    ("m1", "actual-phone-conversation", "Rail Builder toolbar disappeared after Studio restarted.", "2026-12-06T10:01:00", "processed"),
                    ("m2", "actual-phone-conversation", "I still need the plugin restored.", "2026-12-06T10:02:00", "processed"),
                ],
            )
            connection.commit()

            @contextlib.contextmanager
            def fake_database_connection():
                yield connection

            with patch.object(kxko, "database_connection", fake_database_connection):
                bodies = kxko.recent_owner_message_bodies("runtime-task-uuid")
            self.assertEqual(
                bodies,
                [
                    "Rail Builder toolbar disappeared after Studio restarted.",
                    "I still need the plugin restored.",
                ],
            )
            connection.close()

    def test_owner_history_reads_processed_inbox_rows_chronologically(self):
        with tempfile.TemporaryDirectory() as temp:
            connection = sqlite3.connect(Path(temp) / "memory.db")
            connection.execute(
                "CREATE TABLE phone_inbox (id TEXT, conversation_id TEXT, body TEXT, "
                "created_at TEXT, processed_at TEXT)"
            )
            connection.executemany(
                "INSERT INTO phone_inbox VALUES (?, ?, ?, ?, ?)",
                [
                    ("m2", "conversation-1", "Newer owner message.", "2026-12-06T10:02:00", "processed"),
                    ("m1", "conversation-1", "Rail Builder is no longer showing.", "2026-12-06T10:01:00", "processed"),
                    ("other", "conversation-2", "Unrelated conversation.", "2026-12-06T10:03:00", "processed"),
                ],
            )
            connection.commit()

            @contextlib.contextmanager
            def fake_database_connection():
                yield connection

            with patch.object(kxko, "database_connection", fake_database_connection):
                bodies = kxko.recent_owner_message_bodies("conversation-1")
            self.assertEqual(
                bodies,
                ["Rail Builder is no longer showing.", "Newer owner message."],
            )
            connection.close()

    def test_legacy_task_filter_keeps_the_full_registered_toolset(self):
        names = [
            "roblox_studio", "list_external_files", "read_file",
            "get_active_window", "discover_capabilities", "invoke_capability",
            "run_shell", "list_files", "write_file", "edit_file",
            "update_roblox_studio_plugin", "complete_goal", "phone_reply",
            "browser_search", "git_diff",
        ]
        tools = [type("Tool", (), {"name": name})() for name in names]
        filtered = kxko.filter_rail_builder_agent_tools(tools, has_owner_messages=False)
        self.assertEqual(filtered, tools)

    def test_owner_review_retry_is_not_tied_to_a_specific_project(self):
        paused_task = {
            "status": "paused",
            "checkpoint": {
                "owner_review_hold_reported": True,
                "owner_review_retry_after": 100,
            },
        }
        active_website_goal = (12, "Improve the existing website", "active")
        paused_goal = (13, "Improve the existing website", "paused")
        self.assertTrue(kxko._v2_owner_review_retry_due(
            paused_task, active_website_goal, current_time=100
        ))
        self.assertFalse(kxko._v2_owner_review_retry_due(
            paused_task, paused_goal, current_time=100
        ))
        self.assertFalse(kxko._v2_owner_review_retry_due(
            paused_task, active_website_goal, current_time=99
        ))

    def test_saved_session_recovers_missing_rail_builder_report_without_inbox_history(self):
        saved_messages = [
            {"role": "user", "content": "{\"owner_messages\":[{\"text\":\"I restarted Studio but the Rail Builder plugin wasn't showing anymore.\"}]}"},
        ]
        self.assertTrue(kxko.rail_builder_repair_evident_in_saved_session(saved_messages))

    def test_saved_wrong_updater_loop_recovers_rail_builder_subtask(self):
        saved_messages = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "update_roblox_studio_plugin"}}],
            },
            {"role": "tool", "content": "The Rail Builder plugin is now installed and active in Roblox Studio. The previous conflicting Track-Builder plugin has been removed."},
        ]
        self.assertTrue(kxko.rail_builder_repair_evident_in_saved_session(saved_messages))

    def test_saved_session_without_rail_builder_evidence_does_not_trigger_repair(self):
        saved_messages = [
            {"role": "assistant", "content": "Continue modelling the existing Place1 game."},
            {"role": "tool", "content": "Roblox Studio bridge is connected."},
        ]
        self.assertFalse(kxko.rail_builder_repair_evident_in_saved_session(saved_messages))

    def test_recent_history_restores_rail_builder_subtask_after_inbox_ack(self):
        state = kxko.rail_builder_plugin_issue_from_message_history([
            "I restarted Roblox Studio, but the Rail Builder plugin isn't showing anymore."
        ])
        self.assertIs(state, True)

    def test_recent_history_clears_rail_builder_subtask_after_explicit_cancel(self):
        state = kxko.rail_builder_plugin_issue_from_message_history([
            "I restarted Roblox Studio, but the Rail Builder plugin isn't showing anymore.",
            "Stop the Rail Builder repair for now and focus on Place1 game development instead.",
        ])
        self.assertIs(state, False)

    def test_recent_history_keeps_unknown_state_when_no_relevant_messages_exist(self):
        self.assertIsNone(kxko.rail_builder_plugin_issue_from_message_history([
            "Thanks for the update."
        ]))

    def test_rail_builder_subtask_persists_without_a_new_owner_message(self):
        message = self.owner_message(
            "I restarted Roblox Studio, but the Rail Builder plugin isn't showing anymore."
        )
        self.assertTrue(kxko.roblox_plugin_repair_requested(message, []))
        self.assertFalse(kxko.roblox_plugin_repair_explicitly_paused(message))
        # Once the message has been processed, an empty owner inbox must not
        # itself be interpreted as a cancellation of the saved subtask.
        self.assertFalse(kxko.roblox_plugin_repair_explicitly_paused([]))

    def test_plugin_stopped_showing_is_not_a_cancellation_instruction(self):
        message = self.owner_message(
            "The Rail Builder plugin stopped showing after I restarted Roblox Studio."
        )
        self.assertFalse(kxko.roblox_plugin_repair_explicitly_paused(message))
        self.assertTrue(kxko.roblox_plugin_repair_requested(message, []))

    def test_explicit_stop_pause_and_cancel_repair_instructions_are_detected(self):
        for body in (
            "Stop the Rail Builder repair for now.",
            "Please pause the plugin repair.",
            "Cancel the Rail Builder work and focus on Place1.",
            "Do not resume the Rail Builder repair.",
        ):
            with self.subTest(body=body):
                self.assertTrue(
                    kxko.roblox_plugin_repair_explicitly_paused(self.owner_message(body))
                )

    def test_explicit_new_owner_instruction_cancels_rail_builder_subtask(self):
        message = self.owner_message(
            "Stop the Rail Builder repair for now and focus on Place1 game development instead."
        )
        self.assertTrue(kxko.roblox_plugin_repair_explicitly_paused(message))
        self.assertFalse(kxko.roblox_plugin_repair_requested(message, []))

    def test_ordinary_followup_does_not_cancel_rail_builder_subtask(self):
        message = self.owner_message(
            "The plugin is still missing after restarting Studio."
        )
        self.assertFalse(kxko.roblox_plugin_repair_explicitly_paused(message))

    def test_rail_builder_phone_reply_requires_exact_owner_message_id(self):
        owner_rows = [(
            "owner-msg-17", "owner-conversation-4", "message",
            "I restarted Studio, but the Rail Builder plugin isn't showing anymore.",
        )]
        reason = kxko.rail_builder_phone_reply_block_reason(
            owner_rows, "owner-conversation-4", [], "I am checking the plugin."
        )
        self.assertIn("exact latest owner message ID", reason)

    def test_rail_builder_phone_reply_blocks_unverified_success_claims(self):
        owner_rows = [(
            "owner-msg-17", "owner-conversation-4", "message",
            "I restarted Studio, but the Rail Builder plugin isn't showing anymore.",
        )]
        reason = kxko.rail_builder_phone_reply_block_reason(
            owner_rows,
            "owner-conversation-4",
            ["owner-msg-17"],
            "The Kxko Rail Builder plugin is now installed and active in Roblox Studio.",
        )
        self.assertIn("no live confirmation", reason)

    def test_rail_builder_phone_reply_allows_owner_confirmed_visibility(self):
        owner_rows = [(
            "owner-msg-18", "owner-conversation-4", "message",
            "I can see the Rail Builder toolbar now.",
        )]
        reason = kxko.rail_builder_phone_reply_block_reason(
            owner_rows,
            "owner-conversation-4",
            ["owner-msg-18"],
            "The Rail Builder toolbar is visible in Studio now.",
        )
        self.assertIsNone(reason)

    def test_rail_builder_phone_reply_does_not_infer_plugin_removal(self):
        owner_rows = [(
            "owner-msg-18", "owner-conversation-4", "message",
            "I can see the Rail Builder toolbar now.",
        )]
        reason = kxko.rail_builder_phone_reply_block_reason(
            owner_rows,
            "owner-conversation-4",
            ["owner-msg-18"],
            "The previous conflicting Track-Builder plugin has been removed.",
        )
        self.assertIn("no owner confirmation", reason)


if __name__ == "__main__":
    unittest.main()
