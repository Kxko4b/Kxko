# Includes the owner-chat image receive, analysis, persistence and acknowledgement path.
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class FakePhone:
    enabled = True

    def __init__(self):
        self.sent = []
        self.messages = []
        self.acknowledged = []
        self.claimed = []

    def request(self, command, **payload):
        self.sent.append((command, payload))
        return {"ok": True}

    def poll(self):
        return {"messages": self.messages, "permissions": []}

    def acknowledge_messages(self, ids):
        self.acknowledged.extend(ids)

    def claim_permission(self, request_id):
        self.claimed.append(request_id)
        return self.permission


class PhoneCommunicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "memory.db"
        self.phone = FakePhone()
        self.stack = unittest.TestCase.enterContext(self, patch.object(kxko, "DB", self.db_path))
        self.stack2 = unittest.TestCase.enterContext(self, patch.object(kxko, "PHONE", self.phone))
        self.stack3 = unittest.TestCase.enterContext(self, patch.object(kxko, "CONFIG", {"communication": {"enabled": True, "poll_messages": True}}))
        kxko.database()

    def tearDown(self):
        kxko.STOP_EVENT.clear()
        kxko.LAST_KXKO_APP_NAME = None
        self.temp.cleanup()

    def test_not_today_persists_pause_closes_only_tracked_app_and_queues_reply(self):
        pause_file = Path(self.temp.name) / "owner_pause.flag"
        message = {
            "id": "b95f4a7b-76d1-4203-a34a-76727f15a46d",
            "conversation_id": "402b4579-e87a-4470-8bb8-32466a7bccd4",
            "body": "Not Today",
        }
        with patch.object(kxko, "PAUSE_FILE", pause_file), \
             patch.object(kxko, "close_last_kxko_application", return_value=True) as close_app:
            self.assertTrue(kxko.request_owner_stop(message))
            self.assertTrue(pause_file.exists())
            close_app.assert_called_once_with()
            self.assertEqual(kxko.flush_phone_outbox(), 1)
        self.assertEqual(self.phone.sent[0][0], "message")
        self.assertIn("stopped autonomous work", self.phone.sent[0][1]["body"])

    def test_approved_local_browser_open_runs_exact_url_once(self):
        from types import SimpleNamespace
        action = {"type": "browser_open", "url": "http://127.0.0.1:56986/"}
        self.phone.permission = {
            "claimed": True,
            "action": action,
            "action_hash": kxko.action_failure_signature(action),
        }
        request = {"id": "local-browser-approval-1", "status": "approved"}
        budget = SimpleNamespace(begin_selected_action=lambda: None, check_time=lambda: 60)

        with patch.object(kxko.webbrowser, "open", return_value=True) as open_browser:
            result = kxko.run_approved_phone_action([request], budget)

        self.assertTrue(result)
        self.assertEqual(self.phone.claimed, ["local-browser-approval-1"])
        open_browser.assert_called_once_with(action["url"], new=2, autoraise=True)
        self.assertTrue(any(command == "activity" for command, _ in self.phone.sent))

    def test_physical_input_watcher_remains_disabled(self):
        pause_file = Path(self.temp.name) / "owner_pause.flag"
        watcher = __import__("threading").Event()
        with patch.object(kxko, "PAUSE_FILE", pause_file), \
             patch.object(kxko, "last_windows_input_tick") as input_tick:
            kxko.watch_windows_input(watcher)
        input_tick.assert_not_called()
        self.assertFalse(kxko.STOP_EVENT.is_set())
        self.assertFalse(pause_file.exists())
        self.assertEqual(kxko.flush_phone_outbox(), 0)
        self.assertEqual(self.phone.sent, [])

    def test_close_request_does_not_close_a_different_foreground_app(self):
        kxko.LAST_KXKO_APP_NAME = "Blender"
        user32 = type("User32", (), {"GetForegroundWindow": staticmethod(lambda: 7),
                                     "PostMessageW": staticmethod(lambda *_args: True)})
        with patch.object(kxko, "active_window", return_value="Browser - private page"), \
             patch.object(kxko.ctypes, "windll", type("WinDll", (), {"user32": user32})(), create=True):
            self.assertFalse(kxko.close_last_kxko_application())
        self.assertEqual(kxko.LAST_KXKO_APP_NAME, "Blender")

    def test_outbox_is_persisted_redacted_idempotent_and_cleared_after_send(self):
        kxko.queue_phone_command("activity", {"summary": "Contact person@example.com"}, event_id="activity-1")
        kxko.queue_phone_command("activity", {"summary": "Contact person@example.com"}, event_id="activity-1")

        self.assertEqual(kxko.flush_phone_outbox(limit=1), 1)
        self.assertEqual(len(self.phone.sent), 1)
        self.assertEqual(self.phone.sent[0][1]["summary"], "Contact [REDACTED_EMAIL]")
        with kxko.database_connection() as con:
            row = con.execute("SELECT sent_at, payload FROM phone_outbox WHERE id='activity-1'").fetchone()
        self.assertIsNotNone(row[0])
        self.assertEqual(json.loads(row[1]), {})

    def test_agent_owner_reply_persists_desktop_chat_without_phone_outbox(self):
        conversation_id = "7940b45e-e95e-4f84-a234-1e0d2be0b662"
        message_id = "c2c47d71-19d9-4335-87a7-29b121e6aca9"
        timestamp = kxko.now()
        with kxko.database_connection() as con:
            con.execute(
                "INSERT INTO desktop_conversations(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (conversation_id, "BR648 Blender task", timestamp, timestamp),
            )
            con.execute(
                "INSERT INTO desktop_messages(id, conversation_id, role, body, created_at) VALUES (?, ?, 'user', ?, ?)",
                (message_id, conversation_id, "Please model the BR648.", timestamp),
            )
            con.execute(
                "INSERT INTO phone_inbox(id, conversation_id, message_type, body, created_at) VALUES (?, ?, 'message', ?, ?)",
                (message_id, conversation_id, "Please model the BR648.", timestamp),
            )

        result = kxko.deliver_owner_reply(
            conversation_id, [message_id],
            "I am looking up reference pictures and data for the BR648.",
        )
        self.assertTrue(result["success"])
        self.assertTrue(result["delivered"])
        self.assertEqual(result["channel"], "desktop")
        self.assertEqual(self.phone.sent, [])
        self.assertEqual(kxko.pending_phone_messages(), [])

        with kxko.database_connection() as con:
            rows = con.execute(
                "SELECT role, body FROM desktop_messages WHERE conversation_id=? ORDER BY created_at, rowid",
                (conversation_id,),
            ).fetchall()
            outbox_count = con.execute(
                "SELECT COUNT(*) FROM phone_outbox WHERE command='message'",
            ).fetchone()[0]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], "assistant")
        self.assertEqual(rows[1][1], "I am looking up reference pictures and data for the BR648.")
        self.assertEqual(outbox_count, 0)

        # A retry for the same owner message must not duplicate the desktop reply.
        kxko.deliver_owner_reply(conversation_id, [message_id], "A different retry body.")
        with kxko.database_connection() as con:
            count = con.execute(
                "SELECT COUNT(*) FROM desktop_messages WHERE conversation_id=? AND role='assistant'",
                (conversation_id,),
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_activity_lifecycle_updates_same_source_event(self):
        action = {"type": "create_blender_scene", "scene": {"name": "Test"}}
        source_event_id = "test-activity-lifecycle-001"

        # Publish the start event.
        returned_id = kxko.record_phone_activity(
            action,
            "Action started.",
            "running",
            source_event_id=source_event_id,
        )
        self.assertEqual(returned_id, source_event_id)

        # Publish the completion event for the same activity.
        returned_id = kxko.record_phone_activity(
            action,
            "Render completed successfully.",
            "succeeded",
            source_event_id=source_event_id,
        )
        self.assertEqual(returned_id, source_event_id)

        # Both updates must be queued independently but share one activity ID.
        with kxko.database_connection() as con:
            rows = con.execute(
                "SELECT payload FROM phone_outbox "
                "WHERE command='activity' ORDER BY created_at, rowid"
            ).fetchall()

        self.assertEqual(len(rows), 2)

        payloads = [json.loads(row[0]) for row in rows]
        self.assertEqual(
            [item["outcome"] for item in payloads],
            ["running", "succeeded"],
        )
        self.assertEqual(
            [item["source_event_id"] for item in payloads],
            [source_event_id, source_event_id],
        )

        # Deliver both and verify the same IDs reach the phone bridge.
        self.assertEqual(kxko.flush_phone_outbox(limit=5), 2)
        delivered = [
            payload for command, payload in self.phone.sent
            if command == "activity"
        ]
        self.assertEqual(len(delivered), 2)
        self.assertEqual(
            [item["source_event_id"] for item in delivered],
            [source_event_id, source_event_id],
        )


    def test_inbound_chat_photo_is_analysed_and_persisted_before_ack(self):
        message_id = "58f7708d-7390-4f13-a2b8-82d0fa10adac"
        self.phone.messages = [{
            "message_id": message_id,
            "conversation_id": "402b4579-e87a-4470-8bb8-32466a7bccd4",
            "type": "message",
            "text": "Can you help me with this worksheet?",
            "attachments": [{
                "file_name": "worksheet.png",
                "mime_type": "image/png",
                "size_bytes": 2048,
                "signed_url": "https://example.supabase.co/storage/v1/object/sign/kxko-chat-attachments/owner/file.png?token=redacted",
            }],
        }]
        report = {
            "summary": "A maths worksheet containing a quadratic equation.",
            "visible_text": "Solve x² - 5x + 6 = 0",
            "likely_tasks": ["Solve the equation step by step."],
            "unclear_parts": [],
            "confidence": "high",
        }
        with (
            patch.object(kxko, "phone_enabled", return_value=True),
            patch.object(
                kxko,
                "_download_and_analyse_kxko_chat_image",
                return_value=(Path(self.temp.name) / "worksheet.png", report),
            ) as analyse,
        ):
            kxko.receive_phone_messages()

        analyse.assert_called_once()
        self.assertEqual(self.phone.acknowledged, [message_id])
        rows = kxko.pending_phone_messages(limit=5)
        self.assertEqual(len(rows), 1)
        self.assertIn("Solve x² - 5x + 6 = 0", rows[0][3])
        self.assertIn("quadratic equation", rows[0][3])
        self.assertIn("Solve the equation step by step", rows[0][3])

    def test_outbox_keeps_unsent_event_for_retry(self):
        self.phone.request = lambda command, **payload: (_ for _ in ()).throw(kxko.PhoneBridgeError("offline"))
        kxko.queue_phone_command("notification", {"kind": "problem"}, event_id="note-1")
        self.assertEqual(kxko.flush_phone_outbox(), 0)
        with kxko.database_connection() as con:
            sent_at, attempts = con.execute("SELECT sent_at, attempts FROM phone_outbox WHERE id='note-1'").fetchone()
        self.assertIsNone(sent_at)
        self.assertEqual(attempts, 1)

    def test_outbound_message_repairs_invalid_conversation_and_message_ids(self):
        kxko.queue_phone_command(
            "message",
            {"id": "not-a-uuid", "conversation_id": "not-a-uuid",
             "body": "A test reply", "message_type": "message"},
            event_id="invalid-message-1",
        )
        with kxko.database_connection() as con:
            payload = json.loads(con.execute(
                "SELECT payload FROM phone_outbox WHERE id='invalid-message-1'"
            ).fetchone()[0])
        import uuid
        self.assertEqual(str(uuid.UUID(payload["conversation_id"])), payload["conversation_id"])
        self.assertEqual(str(uuid.UUID(payload["id"])), payload["id"])
        self.assertEqual(kxko.flush_phone_outbox(), 1)
        self.assertEqual(self.phone.sent[0][1]["conversation_id"], payload["conversation_id"])
        self.assertEqual(self.phone.sent[0][1]["id"], payload["id"])

    def test_legacy_outbox_message_is_repaired_before_delivery(self):
        with kxko.database_connection() as con:
            con.execute(
                "INSERT INTO phone_outbox(id, command, payload, created_at) VALUES (?, ?, ?, ?)",
                ("legacy-invalid-message", "message",
                 json.dumps({"id": "bad-id", "conversation_id": "",
                             "body": "Recovered reply", "message_type": "message"}),
                 kxko.now()),
            )
        self.assertEqual(kxko.flush_phone_outbox(), 1)
        command, payload = self.phone.sent[0]
        self.assertEqual(command, "message")
        import uuid
        self.assertEqual(str(uuid.UUID(payload["conversation_id"])), payload["conversation_id"])
        self.assertEqual(str(uuid.UUID(payload["id"])), payload["id"])
        with kxko.database_connection() as con:
            stored = json.loads(con.execute(
                "SELECT payload FROM phone_outbox WHERE id='legacy-invalid-message'"
            ).fetchone()[0])
        # Successfully sent outbox payloads are cleared after delivery; verify
        # the repaired identifiers in the bridge request and privacy cleanup.
        self.assertEqual(stored, {})

    def test_inbound_phone_messages_are_persisted_before_ack_and_deduplicated(self):
        self.phone.messages = [{
            "id": "58f7708d-7390-4f13-a2b8-82d0fa10adac",
            "conversation_id": "402b4579-e87a-4470-8bb8-32466a7bccd4",
            "sender": "user", "message_type": "message",
            "body": "Please remember person@example.com", "created_at": kxko.now(),
        }]
        kxko.receive_phone_messages()
        kxko.receive_phone_messages()
        rows = kxko.pending_phone_messages()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("person@example.com", rows[0][3])
        self.assertEqual(len(self.phone.acknowledged), 2)
        kxko.mark_phone_messages_processed([rows[0][0]])
        self.assertEqual(kxko.pending_phone_messages(), [])

    def test_direct_calculation_does_not_steal_algebra_or_worksheet_questions(self):
        self.assertEqual(kxko.direct_calculation_reply("What is 4 + 7?"), "11")
        self.assertEqual(kxko.direct_calculation_reply("4 + 7 = ?"), "11")
        self.assertIsNone(kxko.direct_calculation_reply("Solve x^2 - 5x + 6 = 0"))
        self.assertIsNone(kxko.direct_calculation_reply("Can you explain why 4 + 7 works?"))
        self.assertIsNone(kxko.direct_calculation_reply(
            "Worksheet: exercise 1 asks 4 + 7, exercise 2 asks x^2 - 5x + 6 = 0"
        ))

    def test_photo_worksheet_context_reaches_answer_model_without_arithmetic_shortcut(self):
        message_id = "58f7708d-7390-4f13-a2b8-82d0fa10adac"
        conversation_id = "402b4579-e87a-4470-8bb8-32466a7bccd4"
        body = (
            "Please solve the equation in my photo.\\n\\n"
            "[Attached image: worksheet.jpg]\\n"
            "Visual summary: A maths worksheet with a quadratic equation.\\n"
            "Visible text and equations:\\nSolve x^2 - 5x + 6 = 0\\n"
            "Likely tasks: Solve the quadratic equation\\nVision confidence: high"
        )
        with patch.object(kxko, "get_goals", return_value=[]), \
             patch.object(kxko, "get_projects", return_value=[]), \
             patch.object(kxko, "get_memory", return_value=[]), \
             patch.object(kxko.AI, "generate_json", return_value={
                 "goal": "Explain the worksheet",
                 "summary": "Read the attached equation",
                 "phone_reply": "The equation is x² - 5x + 6 = 0. Its factors are (x - 2)(x - 3).",
             }) as generate:
            kxko.answer_owner_messages([(message_id, conversation_id, "message", body)])

        generate.assert_called_once()
        self.assertIn("Visible text and equations:", generate.call_args.args[1]["owner_message"])
        self.assertIn("Solve x^2 - 5x + 6 = 0", generate.call_args.args[1]["owner_message"])
        self.assertEqual(kxko.pending_phone_messages(), [])

    def test_owner_message_gets_direct_answer_and_is_processed(self):
        message_id = "58f7708d-7390-4f13-a2b8-82d0fa10adac"
        conversation_id = "402b4579-e87a-4470-8bb8-32466a7bccd4"
        with patch.object(kxko, "get_goals", return_value=[]), \
             patch.object(kxko, "get_projects", return_value=[]), \
             patch.object(kxko, "get_memory", return_value=[]), \
             patch.object(kxko.AI, "generate_json", return_value={
                 "goal": "Answer owner", "summary": "Answered owner", "phone_reply": "Yes, I can help with that."
             }) as generate:
            kxko.answer_owner_messages([(message_id, conversation_id, "message", "Can you help?")])

        generate.assert_called_once()
        self.assertEqual(generate.call_args.kwargs["required_fields"], ("goal", "summary", "phone_reply"))
        self.assertEqual(kxko.pending_phone_messages(), [])
        with kxko.database_connection() as con:
            row = con.execute(
                "SELECT id, command, payload FROM phone_outbox WHERE id=?",
                ("message:answer:" + message_id,)
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[1], "message")
        # Delivered payloads are removed from the local outbox after the
        # bridge accepts them. The exact wire request remains visible in FakePhone.
        self.assertEqual(json.loads(row[2]), {})
        sent_command, sent_payload = self.phone.sent[-1]
        self.assertEqual(sent_command, "message")
        self.assertEqual(sent_payload["conversation_id"], conversation_id)
        self.assertEqual(sent_payload["body"], "Yes, I can help with that.")
        self.assertEqual(sent_payload["message_type"], "message")

    def test_owner_message_retries_then_sends_honest_failure_reply(self):
        message_id = "58f7708d-7390-4f13-a2b8-82d0fa10adac"
        conversation_id = "402b4579-e87a-4470-8bb8-32466a7bccd4"
        self.phone.messages = [{
            "id": message_id,
            "conversation_id": conversation_id,
            "message_type": "message",
            "body": "Please do this.",
        }]
        kxko.receive_phone_messages()
        message = kxko.pending_phone_messages()
        self.assertEqual(len(message), 1)
        with patch.object(kxko, "get_goals", return_value=[]), \
             patch.object(kxko, "get_projects", return_value=[]), \
             patch.object(kxko, "get_memory", return_value=[]), \
             patch.object(kxko.AI, "generate_json", side_effect=ValueError("model unavailable")):
            kxko.answer_owner_messages(message)
            self.assertEqual(len(kxko.pending_phone_messages()), 1)
            kxko.answer_owner_messages(kxko.pending_phone_messages())
            self.assertEqual(len(kxko.pending_phone_messages()), 1)
            kxko.answer_owner_messages(kxko.pending_phone_messages())

        self.assertEqual(kxko.pending_phone_messages(), [])
        with kxko.database_connection() as con:
            row = con.execute(
                "SELECT payload FROM phone_outbox WHERE id=?",
                ("message:answer:" + message_id,)
            ).fetchone()
            attempts = con.execute(
                "SELECT value FROM agent_state WHERE key=?",
                ("msg_attempts:" + message_id,)
            ).fetchone()
        self.assertEqual(int(attempts[0]), 3)
        self.assertEqual(json.loads(row[0]), {})
        sent_command, sent_payload = self.phone.sent[-1]
        self.assertEqual(sent_command, "message")
        self.assertEqual(sent_payload["conversation_id"], conversation_id)
        self.assertIn("could not form an answer", sent_payload["body"].lower())

    def test_outside_workspace_access_needs_no_approval(self):
        workspace = Path(self.temp.name) / "workspace"
        workspace.mkdir()
        outside = Path(self.temp.name) / "private.txt"
        outside.write_text("approved text", encoding="utf-8")
        action = {"type": "read_file", "path": str(outside)}
        with patch.object(kxko, "WORKSPACE", workspace):
            self.assertEqual(kxko.execute_action(action), "approved text")
            self.assertEqual(kxko.safe_path(action["path"], str(outside)), outside.resolve())

    def test_approved_action_is_claimed_once_and_records_real_activity(self):
        workspace = Path(self.temp.name) / "workspace"
        workspace.mkdir()
        outside = Path(self.temp.name) / "external.txt"
        outside.write_text("real external data", encoding="utf-8")
        action = {"type": "read_file", "path": str(outside)}
        self.phone.permission = {
            "claimed": True, "action": action,
            "action_hash": kxko.action_failure_signature(action),
        }
        limits = dict(kxko.DEFAULT_EXECUTION_LIMITS)
        budget = kxko.ExecutionBudget(limits)
        with patch.object(kxko, "WORKSPACE", workspace):
            self.assertTrue(kxko.run_approved_phone_action([{"id": "permission-1", "status": "approved"}], budget))
            self.assertEqual(self.phone.claimed, ["permission-1"])
            with kxko.database_connection() as con:
                activity_count = con.execute("SELECT COUNT(*) FROM phone_outbox WHERE command='activity'").fetchone()[0]
            self.assertEqual(activity_count, 1)
            self.assertIn(
                ("ack_permissions", {"ids": ["permission-1"]}),
                self.phone.sent,
            )

    def test_existing_file_cannot_be_overwritten_even_with_approval(self):
        workspace = Path(self.temp.name) / "workspace"
        workspace.mkdir()
        target = Path(self.temp.name) / "existing.txt"
        target.write_text("keep", encoding="utf-8")
        action = {"type": "write_file", "path": str(target), "content": "replace"}
        with patch.object(kxko, "WORKSPACE", workspace):
            with self.assertRaisesRegex(FileExistsError, "use edit_file"):
                kxko.external_path_target(action)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
