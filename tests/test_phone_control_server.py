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

    def test_activity_journal_ignores_status_timeline(self):
        with tempfile.TemporaryDirectory() as directory:
            status_path = Path(directory) / "activity.json"
            journal = server.ActivityJournal(status_path)
            status = {"agent": "running", "mode": "full", "last_action": "manager started", "updated_at": "2026-12-09T18:00:00+01:00"}
            self.assertTrue(journal.observe(status))
            self.assertFalse(journal.observe(status))
            self.assertEqual(journal.recent(), [])
            self.assertTrue(status_path.exists())

    def test_activity_journal_returns_only_tool_events_and_excludes_phone_replies(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            events_file = root / "activity_events.jsonl"
            events_file.write_text("\n".join([
                json.dumps({
                    "id": "tool-1", "time": "2026-12-09T18:02:00+01:00",
                    "state": "tool", "outcome": "completed", "tool_name": "write_file",
                    "summary": "Wrote a file — Completed",
                    "details": {"arguments": {"path": "result.txt"}, "result": {"success": True}},
                }),
                json.dumps({
                    "id": "reply-1", "time": "2026-12-09T18:03:00+01:00",
                    "state": "tool", "tool_name": "send_phone_reply", "summary": "Phone reply",
                }),
                json.dumps({
                    "id": "status-1", "time": "2026-12-09T18:04:00+01:00",
                    "state": "running", "summary": "Kxko started",
                }),
            ]) + "\n", encoding="utf-8")
            journal = server.ActivityJournal(root / "activity.json")
            with patch.object(server, "TOOL_ACTIVITY_FILE", events_file):
                items = journal.recent()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["tool_name"], "write_file")
            self.assertEqual(items[0]["details"]["arguments"]["path"], "result.txt")

    def test_tool_activity_journal_stores_arguments_and_results_safely(self):
        import kxko_runtime.activity as activity
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal_file = root / "activity_events.jsonl"
            with patch.object(activity, "_STATE_DIR", root), patch.object(
                activity, "_ACTIVITY_FILE", journal_file
            ):
                activity.record_tool_activity(
                    "run_shell",
                    {"shell": "powershell", "command": "Get-Location", "api_key": "do-not-store"},
                    {"exit_code": 0, "output": "C:/Kxko"},
                    failed=False,
                )
            raw = journal_file.read_text(encoding="utf-8")
            event = json.loads(raw.splitlines()[0])
            self.assertEqual(event["state"], "tool")
            self.assertEqual(event["outcome"], "completed")
            self.assertEqual(event["tool_name"], "run_shell")
            self.assertEqual(event["details"]["arguments"]["command"], "Get-Location")
            self.assertEqual(event["details"]["arguments"]["api_key"], "[REDACTED]")
            self.assertEqual(event["details"]["result"]["output"], "C:/Kxko")
            self.assertNotIn("do-not-store", raw)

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

                    # A browser gets an HttpOnly session cookie from the local page;
                    # it never needs to read or type the server secret.
                    page_url = f"http://127.0.0.1:{httpd.server_port}/"
                    with urllib.request.urlopen(page_url, timeout=3) as page:
                        cookie = page.headers.get("Set-Cookie")
                        self.assertIn("HttpOnly", cookie)
                        self.assertIn("SameSite=Strict", cookie)
                    cookie_value = cookie.split(";", 1)[0]
                    cookie_request = urllib.request.Request(url, headers={"Cookie": cookie_value})
                    with urllib.request.urlopen(cookie_request, timeout=3) as response:
                        self.assertEqual(json.loads(response.read().decode("utf-8"))["items"][0]["body"], "Hello from Discord")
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
