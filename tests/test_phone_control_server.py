import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

import phone_control_server as server
import phone_control_media as media


class PhoneControlServerTests(unittest.TestCase):
    def test_pairing_token_is_generated_and_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            config_file = state_dir / "config.json"
            with patch.object(server, "STATE_DIR", state_dir), patch.object(server, "CONFIG_FILE", config_file):
                first = server.load_config()
                second = server.load_config()
            self.assertGreaterEqual(len(first["pairing_token"]), 32)
            self.assertEqual(first["pairing_token"], second["pairing_token"])
            self.assertTrue(config_file.exists())

    def test_invalid_config_is_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            config_file = state_dir / "config.json"
            config_file.write_text('{"pairing_token":"short"}', encoding="utf-8")
            with patch.object(server, "STATE_DIR", state_dir), patch.object(server, "CONFIG_FILE", config_file):
                config = server.load_config()
            self.assertGreaterEqual(len(config["pairing_token"]), 32)

    def test_safe_status_exposes_only_allowlisted_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            status_file = Path(directory) / "desktop_status.json"
            status_file.write_text(json.dumps({
                "agent": "running",
                "pid": 123,
                "mode": "full",
                "sync": "ready",
                "secret": "must-not-leak",
                "environment": {"TOKEN": "must-not-leak"},
            }), encoding="utf-8")
            with patch.object(server, "STATUS_FILE", status_file):
                status = server.safe_status()
            self.assertTrue(status["agent_running"])
            self.assertEqual(status["agent_pid"], 123)
            self.assertNotIn("secret", status)
            self.assertNotIn("environment", status)

    def test_local_request_requires_private_peer_and_this_pc_host(self):
        class Request:
            def __init__(self, host, peer):
                self.headers = {"Host": host}
                self.client_address = (peer, 12345)

        with patch.object(server, "local_addresses", return_value=["192.168.1.20"]):
            self.assertTrue(server.Handler.host_local(Request("192.168.1.20:8765", "192.168.1.44")))
            self.assertFalse(server.Handler.host_local(Request("192.168.1.99:8765", "192.168.1.44")))
            self.assertFalse(server.Handler.host_local(Request("192.168.1.20:8765", "8.8.8.8")))
            self.assertTrue(server.Handler.host_local(Request("localhost:8765", "127.0.0.1")))
            self.assertFalse(server.Handler.host_local(Request("localhost:8765", "192.168.1.44")))

    def test_activity_journal_records_only_status_changes_and_bounds_history(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = server.ActivityJournal(Path(directory) / "activity.json")
            status = {"agent": "running", "mode": "full", "last_action": "manager started", "updated_at": "2026-12-09T18:00:00+01:00"}
            self.assertTrue(journal.observe(status))
            self.assertFalse(journal.observe(status))
            changed = dict(status, last_action="Roblox Studio · explorer — Completed")
            self.assertTrue(journal.observe(changed))
            items = journal.recent()
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0]["summary"], changed["last_action"])
            self.assertEqual(json.loads((Path(directory) / "activity.json").read_text(encoding="utf-8")), list(reversed(items)))

    def test_activity_journal_merges_tool_and_supervisor_events_without_console_logs(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            events_file = root / "activity_events.jsonl"
            events_file.write_text(json.dumps({
                "id": "tool-1", "time": "2026-12-09T18:02:00+01:00",
                "state": "tool", "outcome": "completed",
                "summary": "Wrote a file — Completed",
            }) + "\\n", encoding="utf-8")
            incident_db = root / "recovery_incidents.sqlite3"
            with sqlite3.connect(incident_db) as con:
                con.execute(
                    "CREATE TABLE incidents (task_id TEXT, reason TEXT, status TEXT, updated_at REAL)"
                )
                con.execute(
                    "INSERT INTO incidents VALUES (?, ?, ?, ?)",
                    ("task-1", "repeated_tool_failure", "diagnosis_completed", 1796835720.0),
                )
            journal = server.ActivityJournal(root / "activity.json")
            with patch.object(server, "TOOL_ACTIVITY_FILE", events_file), patch.object(
                server, "SUPERVISOR_DB", incident_db
            ):
                journal.observe({
                    "agent": "running", "mode": "full", "last_action": "manager started",
                    "updated_at": "2026-12-09T18:01:00+01:00",
                })
                items = journal.recent()
            summaries = [item["summary"] for item in items]
            self.assertIn("Wrote a file — Completed", summaries)
            self.assertTrue(any("NVIDIA supervisor" in value for value in summaries))
            self.assertTrue(any("manager started" in value for value in summaries))
            self.assertFalse(any("powershell_console" in value for value in summaries))

    def test_tool_activity_journal_does_not_store_arguments_or_raw_results(self):
        import kxko_runtime.activity as activity
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal_file = root / "activity_events.jsonl"
            with patch.object(activity, "_STATE_DIR", root), patch.object(
                activity, "_ACTIVITY_FILE", journal_file
            ):
                activity.record_tool_activity(
                    "run_shell",
                    {"shell": "powershell", "command": "echo PRIVATE_COMMAND"},
                    {"success": False, "error_type": "tool_exception", "output": "PRIVATE_OUTPUT"},
                    failed=True,
                )
            event = json.loads(journal_file.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(event["state"], "tool")
            self.assertEqual(event["outcome"], "failed")
            self.assertIn("Ran a shell command", event["summary"])
            self.assertNotIn("PRIVATE_COMMAND", journal_file.read_text(encoding="utf-8"))
            self.assertNotIn("PRIVATE_OUTPUT", journal_file.read_text(encoding="utf-8"))

    def test_media_session_selection_only_accepts_amazon(self):
        class Session:
            def __init__(self, app_id):
                self.source_app_user_model_id = app_id

        amazon = Session("AmazonMusic.exe")
        browser = Session("Microsoft.MicrosoftEdge_8wekyb3d8bbwe")
        manager = type("Manager", (), {
            "get_sessions": lambda self: [browser, amazon],
            "get_current_session": lambda self: browser,
        })()
        self.assertIs(media.select_amazon_session(manager), amazon)

    def test_media_session_selection_returns_none_for_other_apps(self):
        class Session:
            source_app_user_model_id = "Spotify.exe"

        session = Session()
        manager = type("Manager", (), {
            "get_sessions": lambda self: [session],
            "get_current_session": lambda self: session,
        })()
        self.assertIsNone(media.select_amazon_session(manager))

    def test_repeat_five_controller_starts_idle_and_can_cancel(self):
        controller = media.RepeatFiveController()
        initial = controller.state()
        self.assertFalse(initial["active"])
        self.assertEqual(initial["target_plays"], 5)
        result = controller.cancel()
        self.assertTrue(result["ok"])
        self.assertFalse(controller.state()["active"])
        self.assertEqual(controller.state()["message"], "Repeat-five cancelled.")

    def test_discord_notifications_are_bounded_and_sanitized(self):
        clean = server.sanitize_discord_notifications([
            {"id": "42", "title": "Discord ping", "body": "Hello", "created_at": "2026-12-09T18:00:00Z", "extra": "secret"},
            {"title": "", "body": ""},
            "not-an-object",
        ])
        self.assertEqual(len(clean), 1)
        self.assertEqual(clean[0]["title"], "Discord ping")
        self.assertNotIn("extra", clean[0])
        self.assertLessEqual(len(server.sanitize_discord_notifications([{"body": "x" * 5000}])[0]["body"]), 1200)
        with self.assertRaises(ValueError):
            server.sanitize_discord_notifications([{}] * 41)

    def test_discord_feed_requires_pairing_token_and_accepts_loopback_companion(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "ACTIVITY_FILE", Path(directory) / "activity.json"):
                httpd = server.ControlServer(("127.0.0.1", 0), server.Handler, "pairing-token-" + "x" * 32)
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                url = f"http://127.0.0.1:{httpd.server_port}/api/discord/notifications"
                try:
                    payload = json.dumps({"items": [{
                        "id": "discord-1",
                        "title": "New message",
                        "body": "Hello from Discord",
                        "created_at": "2026-12-09T18:00:00Z",
                        "unexpected": "must not be stored",
                    }]}).encode("utf-8")
                    request = urllib.request.Request(
                        url, data=payload, method="POST",
                        headers={"Authorization": "Bearer " + httpd.pairing_token,
                                 "Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(request, timeout=3) as response:
                        accepted = json.loads(response.read().decode("utf-8"))
                    self.assertTrue(accepted["ok"])
                    self.assertEqual(accepted["received"], 1)

                    get_request = urllib.request.Request(
                        url, headers={"Authorization": "Bearer " + httpd.pairing_token}
                    )
                    with urllib.request.urlopen(get_request, timeout=3) as response:
                        feed = json.loads(response.read().decode("utf-8"))
                    self.assertEqual(feed["items"][0]["body"], "Hello from Discord")
                    self.assertNotIn("unexpected", feed["items"][0])
                    self.assertTrue(feed["last_sync"])

                    denied = urllib.request.Request(url)
                    with self.assertRaises(Exception):
                        urllib.request.urlopen(denied, timeout=3)
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    thread.join(timeout=3)

    def test_only_declared_actions_are_available(self):
        self.assertEqual(
            set(server.ALLOWED_ACTIONS),
            {"kxko.start", "kxko.pause", "kxko.restart"},
        )
        self.assertEqual(
            set(server.MEDIA_KEYS),
            {"media.play_pause", "media.previous", "media.next"},
        )


if __name__ == "__main__":
    unittest.main()
