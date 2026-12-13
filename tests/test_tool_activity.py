import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kxko_runtime import activity


class ToolActivityTests(unittest.TestCase):
    def test_records_tool_arguments_and_result_with_secrets_redacted(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            journal = root / "activity_events.jsonl"
            with patch.object(activity, "_STATE_DIR", root), patch.object(activity, "_ACTIVITY_FILE", journal):
                activity.record_tool_activity(
                    "run_shell",
                    {"command": "Get-Location", "cwd": "C:/Kxko", "api_key": "do-not-store"},
                    {"exit_code": 0, "stdout": "C:/Kxko", "stderr": ""},
                    failed=False,
                )
            item = json.loads(journal.read_text(encoding="utf-8").strip())
            self.assertEqual(item["state"], "tool")
            self.assertEqual(item["tool_name"], "run_shell")
            self.assertEqual(item["details"]["arguments"]["command"], "Get-Location")
            self.assertEqual(item["details"]["arguments"]["cwd"], "C:/Kxko")
            self.assertEqual(item["details"]["arguments"]["api_key"], "[REDACTED]")
            self.assertEqual(item["details"]["result"]["stdout"], "C:/Kxko")

    def test_does_not_record_phone_replies(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            journal = root / "activity_events.jsonl"
            with patch.object(activity, "_STATE_DIR", root), patch.object(activity, "_ACTIVITY_FILE", journal):
                activity.record_tool_activity("send_phone_reply", {"message": "hello"}, {"ok": True}, failed=False)
            self.assertFalse(journal.exists())


if __name__ == "__main__":
    unittest.main()
