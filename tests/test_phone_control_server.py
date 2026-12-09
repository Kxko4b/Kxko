import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import phone_control_server as server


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
