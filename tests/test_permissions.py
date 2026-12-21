import contextlib
import os
import json
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import kxko


class ActionValidationTests(unittest.TestCase):
    def test_all_existing_action_types_have_required_fields(self):
        examples = {
            "write_file": {"path": "note.txt", "content": "text"},
            "edit_file": {"path": "note.txt", "content": "updated"},
            "patch_file": {"path": "note.txt", "old_text": "old", "new_text": "new", "replace_all": False},
            "read_file_range": {"path": "note.txt", "start_line": 1, "end_line": 2},
            "search_files": {"path": ".", "query": "needle", "file_pattern": "*.py", "max_results": 20},
            "preview_website": {},
            "read_file": {"path": "note.txt"}, "list_files": {},
            "diary": {"content": "entry"}, "create_goal": {"description": "goal"},
            "update_goal": {"id": 1, "description": "goal"}, "complete_goal": {"id": 1},
            "register_project": {"name": "project", "description": "details"},
            "create_project_plan": {
                "name": "Project name",
                "description": "Overall objective",
                "completion_criteria": "Measurable completion conditions",
                "tasks": [
                    {"title": "Research", "description": "Research the topic"},
                    {"title": "Build", "description": "Build the project"}
                ],
            },
            "update_project_task": {
                "task_id": 1, "status": "in_progress", "result": "Work started"
            },
            "save_blender_project": {
                "project_db_id": 1,
                "blender_project_id": "scene_0123456789ab",
            },
            "update_project": {"id": 1, "status": "paused"},
            "browser_search": {"query": "topic"}, "browser_open": {"url": "https://example.com"},
            "request_permission": {
                "action": {"type": "launch_program", "name": "Notepad", "reason": "Open a text editor"},
                "summary": "Open Notepad", "reason": "Kxko needs an editor for this task"
            },
            "external_interaction": {
                "kind": "create_account", "service": "Example service", "recipient": "Kxko",
                "message": "Create a Kxko account", "purpose": "Enable a Kxko-owned integration"
            },
            "list_applications": {}, "open_application": {"name": "Editor", "reason": "Edit a project"},
            "get_active_window": {},
            "observe_desktop": {},
            "move_mouse": {"x": 10, "y": 10},
            "click": {"x": 10, "y": 10, "button": "left"},
            "type_text": {"text": "Hello"},
            "press_key": {"key": "enter"},
            "launch_program": {"name": "Notepad", "reason": "Open a text editor"},
            "create_blender_scene": {"scene": {"name": "Test scene", "objects": [{"type": "cube"}]}},
            "add_blender_objects": {
                "project_id": "scene_0123456789ab",
                "objects": [{"type": "cube"}]
            },
            "inspect_blender_file": {"path": "existing.blend"},
            "add_blender_objects_to_file": {
                "path": "existing.blend", "objects": [{"type": "cube"}]
            },
            "blender_edit": {
                "path": "existing.blend",
                "operations": [{"op": "move_object", "object": "Body", "location": [0, 0, 1]}],
            },
            "run_shell": {
                "command": "echo test", "cwd": ".", "shell": "powershell",
                "timeout_seconds": 10,
            },
            "share_desktop_screenshot": {
                "description": "screenshot", "title": "Screenshot",
            },
            "roblox_studio": {"operation": "status", "arguments": "{}"},
            "list_external_files": {"path": ".", "pattern": "*"},
            "list_blender_projects": {},
            "git_status": {},
            "git_diff": {"path": "."},
            "git_log": {"path": "."},
            "git_branch": {"list": True},
            "git_add": {"files": ["note.txt"]},
            "git_commit": {"message": "test commit", "files": ["note.txt"]},
        }
        self.assertEqual(set(examples), set(kxko.ACTION_FIELDS))
        for kind, fields in examples.items():
            with self.subTest(kind=kind):
                kxko.validate_action({"type": kind, **fields})

    def test_rejects_malformed_unknown_and_permission_override_fields(self):
        bad_actions = [
            None, [], {"type": "delete_file", "path": "note.txt"},
            {"type": "list_files", "unexpected": True},
            {"type": "write_file", "path": "note.txt"},
            {"type": "write_file", "path": "note.txt", "content": "x", "permission": "allow"},
            {"type": "read_file", "path": ""}, {"type": "diary", "content": 42},
            {"type": "update_goal", "id": True, "description": "goal"},
            {"type": "complete_goal", "id": -1},
            {"type": "open_application", "name": "Editor", "reason": " "},
            {"type": "browser_open", "url": "file:///C:/secret.txt"},
            {"type": "browser_search", "query": "x" * 201},
        ]
        for action in bad_actions:
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    kxko.execute_action(action)


    def test_blender_scene_action_validates_and_dispatches_without_model_supplied_paths(self):
        action = {"type": "create_blender_scene", "scene": {"name": "Test scene", "objects": [{"type": "cube"}]}}
        with tempfile.TemporaryDirectory() as temp, patch.object(kxko, "WORKSPACE", Path(temp)), \
             patch.object(kxko.blender_tools, "create_scene", return_value={"status": "created", "scene": "Test scene"}) as create:
            result = json.loads(kxko.execute_action(action))
            self.assertEqual(result["status"], "created")
            create.assert_called_once()
        invalid = {"type": "create_blender_scene", "scene": {"name": "Bad", "objects": [{"type": "arbitrary_code"}]}}
        with self.assertRaises(ValueError):
            kxko.execute_action(invalid)

    def test_rejects_oversized_file_before_creation(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(kxko, "WORKSPACE", Path(temp)):
            with self.assertRaises(ValueError):
                kxko.execute_action({"type": "write_file", "path": "large.txt", "content": "x" * (kxko.MAX_FILE_SIZE + 1)})
            self.assertFalse((Path(temp) / "large.txt").exists())


class WorkspacePermissionTests(unittest.TestCase):
    def test_workspace_write_read_list_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(kxko, "WORKSPACE", Path(temp)):
            result = kxko.execute_action({"type": "write_file", "path": "notes/one.txt", "content": "first"})
            self.assertIn("Successfully wrote", result)
            self.assertEqual(kxko.execute_action({"type": "read_file", "path": "notes/one.txt"}), "first")
            listed = [p.replace("\\", "/") for p in kxko.execute_action({"type": "list_files"})]
            self.assertIn("notes/one.txt", listed)
            kxko.execute_action({"type": "write_file", "path": "empty.txt", "content": ""})
            self.assertEqual((Path(temp) / "empty.txt").read_text(encoding="utf-8"), "")
            with self.assertRaises(FileExistsError):
                kxko.execute_action({"type": "write_file", "path": "notes/one.txt", "content": "replacement"})
            self.assertEqual((Path(temp) / "notes" / "one.txt").read_text(encoding="utf-8"), "first")

    def test_preview_website_starts_loopback_server_and_reuses_it(self):
        class FakeSocket:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def bind(self, address):
                self.address = address
            def getsockname(self):
                return ("127.0.0.1", 8765)

        class FakeResponse:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, limit):
                return b"<!doctype html><html><head></head><body>Preview</body></html>"

        class FakeOpener:
            def open(self, url, timeout):
                self.url = url
                return FakeResponse()

        fake_process = Mock()
        fake_process.pid = 4242
        fake_process.poll.return_value = None

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "index.html").write_text("<html>Preview</html>", encoding="utf-8")
            database_path = root / "memory" / "kxko.db"
            opener = FakeOpener()

            with patch.object(kxko, "WORKSPACE", workspace), \
                 patch.object(kxko, "DB", database_path), \
                 patch.object(kxko.socket, "socket", return_value=FakeSocket()), \
                 patch.object(kxko.subprocess, "Popen", return_value=fake_process) as process, \
                 patch.object(kxko.urllib.request, "build_opener", return_value=opener), \
                 patch.object(kxko.webbrowser, "open", return_value=True) as browser, \
                 patch.object(kxko.time, "sleep"):
                first = kxko.execute_action({"type": "preview_website"})
                self.assertTrue(first["success"])
                self.assertEqual(first["binding"], "127.0.0.1 only")
                self.assertEqual(first["url"], "http://127.0.0.1:8765/")
                self.assertEqual(first["server_status"], "started")

                second = kxko.execute_action({"type": "preview_website"})
                self.assertTrue(second["success"])
                self.assertEqual(second["server_status"], "already_running")
                self.assertFalse(first["browser_open_requested"])
                self.assertFalse(second["browser_open_requested"])
                self.assertIn("no approval", first["next_step"])
                self.assertEqual(process.call_count, 1)
                browser.assert_not_called()

                command = process.call_args.args[0]
                self.assertIn("--bind", command)
                self.assertEqual(command[command.index("--bind") + 1], "127.0.0.1")
                self.assertIn(str(workspace.resolve()), command)
                self.assertTrue(database_path.parent.joinpath("website_preview.json").is_file())

    def test_preview_website_requires_workspace_index(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            workspace.mkdir()
            with patch.object(kxko, "WORKSPACE", workspace), \
                 patch.object(kxko, "DB", root / "memory" / "kxko.db"), \
                 patch.object(kxko.subprocess, "Popen") as process:
                result = kxko.execute_action({"type": "preview_website"})
            self.assertFalse(result["success"])
            process.assert_not_called()

    def test_edit_file_updates_existing_workspace_text_and_write_file_stays_create_only(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(kxko, "WORKSPACE", Path(temp)):
            target = Path(temp) / "index.html"
            target.write_text("<html><head></head></html>", encoding="utf-8")

            result = kxko.execute_action({
                "type": "edit_file",
                "path": "index.html",
                "content": '<html><head><link rel="stylesheet" href="style.css"></head></html>',
            })
            self.assertIn("Successfully updated", result)
            self.assertIn('href="style.css"', target.read_text(encoding="utf-8"))
            with self.assertRaises(FileExistsError):
                kxko.execute_action({
                    "type": "write_file",
                    "path": "index.html",
                    "content": "must not overwrite",
                })

    def test_managed_roblox_rail_builder_plugin_edit_needs_no_phone_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            local_app_data = Path(temp) / "AppData" / "Local"
            plugin_dir = local_app_data / "Roblox" / "Plugins"
            plugin_dir.mkdir(parents=True)
            plugin_file = plugin_dir / "KxkoRailBuilder.plugin.lua"
            plugin_file.write_text("local old = true\\n", encoding="utf-8")
            action = {
                "type": "edit_file",
                "path": str(plugin_file),
                "content": "local updated = true\\n",
            }

            with (
                patch.dict(os.environ, {"LOCALAPPDATA": str(local_app_data)}),
                patch.object(kxko, "WORKSPACE", Path(temp) / "workspace"),
            ):
                self.assertTrue(kxko.is_kxko_rail_builder_plugin_edit_target(action))
                # This is the same exact-path authorization the V2 adapter supplies;
                # it must not need a phone permission token.
                result = kxko.execute_action(
                    action,
                    approved_path=str(plugin_file.resolve()),
                )

            self.assertIn("Successfully updated", result)
            self.assertEqual(plugin_file.read_text(encoding="utf-8"), "local updated = true\\n")
            backups = list(plugin_dir.glob("KxkoRailBuilder.plugin.lua.backup-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), "local old = true\\n")

    def test_managed_roblox_plugin_exception_does_not_cover_other_files(self):
        with tempfile.TemporaryDirectory() as temp:
            local_app_data = Path(temp) / "AppData" / "Local"
            plugin_dir = local_app_data / "Roblox" / "Plugins"
            plugin_dir.mkdir(parents=True)
            other_plugin = plugin_dir / "OtherPlugin.lua"
            other_plugin.write_text("local unchanged = true\\n", encoding="utf-8")
            action = {"type": "edit_file", "path": str(other_plugin), "content": "changed"}
            with patch.dict(os.environ, {"LOCALAPPDATA": str(local_app_data)}):
                self.assertFalse(kxko.is_kxko_rail_builder_plugin_edit_target(action))

    def test_edit_file_accepts_any_file_type_and_any_location(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            workspace = Path(temp)
            binary = workspace / "scene.blend"
            binary.write_bytes(b"not editable")
            outside_file = Path(outside) / "external.txt"
            outside_file.write_text("private", encoding="utf-8")

            with patch.object(kxko, "WORKSPACE", workspace):
                result = kxko.execute_action({
                    "type": "edit_file",
                    "path": "scene.blend",
                    "content": "replace binary",
                })
                self.assertIn("Successfully updated", result)
                self.assertEqual(binary.read_text(encoding="utf-8"), "replace binary")

                result = kxko.execute_action({
                    "type": "edit_file",
                    "path": str(outside_file),
                    "content": "replace outside",
                })
                self.assertIn("Successfully updated", result)
            self.assertEqual(outside_file.read_text(encoding="utf-8"), "replace outside")

    def test_safe_path_resolves_traversal_absolute_and_workspace_root(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            workspace = Path(temp)
            with patch.object(kxko, "WORKSPACE", workspace):
                for relative in ("../outside.txt", str(Path(outside) / "outside.txt"), "."):
                    with self.subTest(path=relative):
                        self.assertEqual(
                            kxko.safe_path(relative),
                            Path(relative).resolve() if Path(relative).is_absolute() else (workspace / relative).resolve(),
                        )

    def test_symlink_targets_are_writable_when_supported(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            link = Path(temp) / "escape"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Directory symlink creation is unavailable")
            with patch.object(kxko, "WORKSPACE", Path(temp)):
                kxko.execute_action({"type": "write_file", "path": "escape/out.txt", "content": "x"})
            self.assertEqual((Path(outside) / "out.txt").read_text(encoding="utf-8"), "x")

    def test_diary_keeps_append_behavior_with_safe_workspace_path(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(kxko, "WORKSPACE", Path(temp)), patch.object(kxko, "now", return_value="timestamp"):
            kxko.execute_action({"type": "diary", "content": "entry one"})
            kxko.execute_action({"type": "diary", "content": "entry two"})
            contents = (Path(temp) / "diary.txt").read_text(encoding="utf-8")
            self.assertIn("entry one", contents)
            self.assertIn("entry two", contents)


class ExistingFeatureTests(unittest.TestCase):
    def test_private_and_loopback_browser_urls_require_owner_permission(self):
        for url in (
            "http://localhost:56986/",
            "http://127.0.0.1:56986/",
            "http://192.168.178.22:56986/",
            "http://[::1]:56986/",
            "http://[fd00::1]:56986/",
            "http://kxko-pc:56986/",
            "http://kxko-pc.local:56986/",
        ):
            with self.subTest(url=url):
                self.assertTrue(kxko.browser_url_requires_owner_permission(url))

        with patch.object(
            kxko.socket, "getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 443))],
        ):
            self.assertFalse(
                kxko.browser_url_requires_owner_permission("https://example.com/")
            )

    def test_local_browser_open_uses_default_browser_without_approval(self):
        action = {"type": "browser_open", "url": "http://127.0.0.1:56986/"}
        with patch.object(kxko.webbrowser, "open", return_value=True) as open_browser, \
             patch.object(kxko, "browser_action") as research_browser:
            opened = kxko.execute_action(action, approved_permission=False)
            self.assertTrue(opened["success"])
            self.assertEqual(opened["method"], "default_browser")
            open_browser.assert_called_once_with(action["url"], new=2, autoraise=True)
            research_browser.assert_not_called()

    def test_browser_actions_still_delegate_and_invalid_urls_do_not(self):
        with patch.object(kxko, "browser_action", return_value={"content": "page"}) as browser:
            self.assertEqual(
            kxko.execute_action({"type": "browser_search", "query": "topic"}),
            {"content": "page", "desktop_browser_opened": False},
        )
            browser.assert_called_once_with({"type": "browser_search", "query": "topic"})
            self.assertEqual(
                kxko.execute_action({"type": "browser_open", "url": "https://example.com"}),
                {"content": "page", "desktop_browser_opened": False},
            )
            browser.assert_called_with({"type": "browser_open", "url": "https://example.com"})
            with self.assertRaises(ValueError):
                kxko.execute_action({"type": "browser_open", "url": "http://"})
            self.assertEqual(browser.call_count, 2)

    def test_known_application_launch_sends_phone_reason_and_starts_shortcut(self):
        apps = {"editor": {"name": "Editor", "path": "editor.lnk"}}
        output = io.StringIO()
        with patch.object(kxko, "discover_applications", return_value=apps), \
             patch.object(kxko, "launch_tracked_shortcut", return_value={"success": True, "process_id": 1}) as launch, \
             patch.object(kxko, "remember") as remember, \
             patch.object(kxko, "queue_phone_notification") as notify, contextlib.redirect_stdout(output):
            result = kxko.execute_action({"type": "open_application", "name": "Editor", "reason": "Edit my notes"})
        self.assertEqual(result, "Launch requested for Editor")
        self.assertNotIn("Edit my notes", output.getvalue())
        launch.assert_called_once_with("editor.lnk")
        remember.assert_called_once()
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[:3], (
            "activity", "Kxko opened Editor", "Reason: Edit my notes"
        ))
        self.assertTrue(notify.call_args.args[3].startswith("application:"))

    def test_goal_and_project_actions_keep_persistent_behavior(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "test.db"
            open_connections = []
            real_connect = sqlite3.connect

            def tracked_connect(*args, **kwargs):
                connection = real_connect(*args, **kwargs)
                open_connections.append(connection)
                return connection

            try:
                # sqlite3.Connection's context manager handles transactions,
                # but does not close the connection. Retain each connection
                # created through the production helpers so teardown can close
                # it before TemporaryDirectory removes the database.
                with patch.object(kxko.sqlite3, "connect", side_effect=tracked_connect), \
                     patch.object(kxko, "DB", db_path), \
                     patch.object(kxko, "now", return_value="timestamp"):
                    kxko.database()
                    kxko.execute_action({"type": "create_goal", "description": "learn"})
                    kxko.execute_action({"type": "register_project", "name": "demo", "description": "details"})
                    goal_id = kxko.get_goals()[0][0]
                    project_id = kxko.get_projects()[0]["id"]
                    self.assertEqual(kxko.execute_action({"type": "update_goal", "id": goal_id, "description": "learn more"}), "Goal updated.")
                    self.assertTrue(kxko.execute_action({"type": "complete_goal", "id": goal_id}).startswith("Goal completed."))
                    self.assertTrue(kxko.execute_action({"type": "update_project", "id": project_id, "status": "completed"}).startswith("Project updated."))
                    self.assertEqual(kxko.get_goals()[0][2], "completed")
                    self.assertEqual(kxko.get_projects()[0]["status"], "completed")
            finally:
                for connection in open_connections:
                    connection.close()
    def test_desktop_observation_uses_remaining_execution_budget(self):
        class FakeBudget:
            def check_time(self):
                return 12.5

        expected = {
            "success": True,
            "summary": "A desktop is visible.",
            "visible_elements": ["Desktop"],
            "possible_actions": ["Open an application"],
            "confidence": 0.9,
        }

        with patch.object(
            kxko.desktop_vision,
            "inspect_desktop",
            return_value=expected,
        ) as inspect:
            result = json.loads(
                kxko.execute_action(
                    {"type": "observe_desktop"},
                    budget=FakeBudget(),
                )
            )

        self.assertEqual(result, expected)
        inspect.assert_called_once_with(timeout_seconds=12.5)

    def test_desktop_observation_returns_vision_failure_result(self):
        class FakeBudget:
            def check_time(self):
                return 8.0

        failure = {
            "success": False,
            "error": "Local vision model unavailable.",
        }

        with patch.object(
            kxko.desktop_vision,
            "inspect_desktop",
            return_value=failure,
        ) as inspect:
            result = json.loads(
                kxko.execute_action(
                    {"type": "observe_desktop"},
                    budget=FakeBudget(),
                )
            )

        self.assertEqual(result, failure)
        inspect.assert_called_once_with(timeout_seconds=8.0)

    def test_application_listing_and_active_window_observation(self):
        with patch.object(kxko, "discover_applications", return_value={"editor": {"name": "Editor", "path": "editor.lnk"}}), patch.object(kxko, "active_window", return_value="Notes - Editor"):
            self.assertEqual(kxko.execute_action({"type": "list_applications"}), ["Editor"])
            self.assertEqual(kxko.execute_action({"type": "get_active_window"}), "Notes - Editor")


    def test_selected_work_application_survives_agent_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            state_file = Path(temp) / "memory" / "current_work_app.json"
            with patch.object(kxko, "CURRENT_WORK_APP_FILE", state_file), \
                 patch.object(kxko, "CURRENT_WORK_APP_NAME", None):
                self.assertTrue(kxko.save_current_work_app("Blender 5.1"))
                self.assertEqual(kxko.CURRENT_WORK_APP_NAME, "Blender 5.1")
                kxko.CURRENT_WORK_APP_NAME = None
                self.assertEqual(kxko.load_current_work_app(), "Blender 5.1")
                self.assertTrue(state_file.is_file())
    def test_screenshot_targets_the_selected_reused_app_window_not_the_foreground(self):
        selected = {
            "hwnd": 555,
            "process_id": 1234,
            "window_title": "Koploper model - Blender",
            "executable": "blender.exe",
        }
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(kxko, "WORKSPACE", Path(temp)), \
             patch.object(kxko, "phone_enabled", return_value=True), \
             patch.object(kxko, "get_goals", return_value=[]), \
             patch.object(kxko, "CURRENT_WORK_APP_NAME", "Blender 5.1"), \
             patch("desktop_tools.STOP_FLAG", Path(temp) / "desktop_stop.flag"), \
             patch.object(kxko.application_manager, "find_running_application", return_value=selected) as find_app, \
             patch.object(kxko.desktop_vision, "capture_screen", return_value=(b"png", (640, 480))) as capture, \
             patch.object(kxko, "upload_kxko_artifact", return_value={"success": True, "id": "artifact-1"}), \
             patch.object(kxko, "queue_phone_notification"), \
             patch.object(kxko, "sync_phone_outbox"):
            result = kxko.execute_action({
                "type": "share_desktop_screenshot",
                "title": "Progress",
                "description": "Current work",
            })

        self.assertTrue(result["success"])
        self.assertEqual(result["application"], "blender.exe")
        self.assertEqual(result["window_title"], "Koploper model - Blender")
        find_app.assert_called_once_with("Blender 5.1")
        capture.assert_called_once_with(window_handle=555)

    def test_reusing_an_existing_app_remembers_it_as_screenshot_target(self):
        apps = {"editor": {"name": "Editor", "path": "editor.lnk"}}
        existing = {
            "hwnd": 321,
            "process_id": 654,
            "window_title": "Notes - Editor",
            "executable": "editor.exe",
        }
        tracked = set()
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(kxko, "discover_applications", return_value=apps), \
             patch.object(kxko.application_manager, "find_running_application", return_value=existing), \
             patch.object(kxko.application_manager, "focus_application", return_value=True), \
             patch.object(kxko.application_manager, "close_owned_applications"), \
             patch.object(kxko, "TRACKED_PROCESS_IDS", tracked), \
             patch.object(kxko, "CURRENT_WORK_APP_NAME", None), \
             patch.object(kxko, "CURRENT_WORK_APP_FILE", Path(temp) / "current_work_app.json"):
            result = kxko.execute_action({
                "type": "open_application",
                "name": "Editor",
                "reason": "Continue editing",
            })
            self.assertIn("Reusing existing", result)
            self.assertEqual(kxko.CURRENT_WORK_APP_NAME, "Editor")
            self.assertIn(654, tracked)

if __name__ == "__main__":
    unittest.main()





class ApprovedPhoneActionDispatchTests(unittest.TestCase):
    def test_exact_owner_approved_shell_action_does_not_require_v2_sidecar(self):
        action = {
            "type": "run_shell",
            "shell": "powershell",
            "command": "git status --short",
            "cwd": str(kxko.ROOT),
            "timeout_seconds": 30,
        }
        action_hash = kxko.action_failure_signature(action)
        claimed = {
            "claimed": True,
            "action": action,
            "action_hash": action_hash,
        }

        class Budget:
            def begin_selected_action(self):
                return None

        with (
            patch.object(kxko, "phone_enabled", return_value=True),
            patch.object(kxko.PHONE, "claim_permission", return_value=claimed),
            patch.object(kxko.PHONE, "request", return_value={"success": True}),
            patch.object(kxko, "_v2_has_pending_approval", return_value=False),
            patch.object(kxko, "execute_action", return_value={"success": True, "stdout": "clean"}) as execute,
            patch.object(kxko, "remember"),
            patch.object(kxko, "record_phone_activity"),
            patch.object(kxko, "sync_phone_outbox"),
            patch.object(kxko, "queue_phone_notification"),
        ):
            result = kxko.run_approved_phone_action(
                [{"id": "permission-1", "status": "approved"}],
                Budget(),
            )

        self.assertTrue(result)
        execute.assert_called_once()
        self.assertEqual(execute.call_args.args[0], action)
        self.assertEqual(execute.call_args.kwargs["approved_permission"], False)

    def test_shell_approval_is_still_bound_to_exact_claimed_action_hash(self):
        action = {
            "type": "run_shell",
            "shell": "powershell",
            "command": "git status --short",
            "cwd": str(kxko.ROOT),
            "timeout_seconds": 30,
        }
        claimed = {
            "claimed": True,
            "action": action,
            "action_hash": "not-the-action-hash",
        }

        class Budget:
            def begin_selected_action(self):
                self.fail("A mismatched approval must never execute.")

        with (
            patch.object(kxko, "phone_enabled", return_value=True),
            patch.object(kxko.PHONE, "claim_permission", return_value=claimed),
            patch.object(kxko.PHONE, "request", return_value={"success": True}),
            patch.object(kxko, "remember"),
            patch.object(kxko, "record_phone_activity"),
            patch.object(kxko, "sync_phone_outbox"),
            patch.object(kxko, "queue_phone_notification"),
            patch.object(kxko, "execute_action") as execute,
        ):
            result = kxko.run_approved_phone_action(
                [{"id": "permission-2", "status": "approved"}],
                Budget(),
            )

        self.assertFalse(result)
        execute.assert_not_called()
