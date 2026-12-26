"""Regression tests for bounded scheduler recovery and activity de-duplication."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko
from kxko_runtime.agent import ContinuousToolAgent
from kxko_runtime.journal import TaskJournal


class ActivityLogTests(unittest.TestCase):
    def test_recent_tool_call_id_survives_bounded_logged_history(self):
        recent_id = "call_0000_recent"
        messages = [
            {
                "role": "assistant",
                "tool_calls": [{
                    "id": recent_id,
                    "function": {"name": "observe_desktop", "arguments": "{}"},
                }],
            },
            {
                "role": "tool",
                "tool_call_id": recent_id,
                "name": "observe_desktop",
                "content": '{"success": true, "summary": "desktop observed"}',
            },
        ]
        already_logged = ["call_{0:05d}".format(i) for i in range(1, 501)]
        with (
            patch.object(kxko, "queue_phone_command"),
            patch.object(kxko, "sync_phone_outbox"),
            patch.object(kxko, "_v2_queue_diary_entry"),
            patch.object(kxko, "phone_enabled", return_value=False),
        ):
            logged = kxko._v2_record_tool_activity("task-1", messages, already_logged)
            self.assertIn(recent_id, logged)
            self.assertEqual(len(logged), 500)
            # A second checkpoint with the persisted IDs must not re-log it.
            again = kxko._v2_record_tool_activity("task-1", messages, logged)
            self.assertEqual(again, logged)


class TurnLimitRecoveryTests(unittest.TestCase):
    def test_exhausted_turn_limit_parks_without_replaying_model_session(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = TaskJournal(Path(directory) / "runtime.sqlite3")
            task_id = "task-turn-limit"
            journal.create("Continue the active owner goal", task_id=task_id)
            journal.checkpoint(
                task_id,
                current_step=2048,
                attempts=7,
                state={
                    "agent_session": {
                        "status": "paused",
                        "reason": "emergency_model_turn_limit",
                        "turns": 2048,
                        "messages": [{"role": "user", "content": "go"}],
                    }
                },
            )
            journal.set_status(task_id, "paused", "emergency_model_turn_limit")
            for _ in range(2):
                with (
                    patch.dict(os.environ, {
                        "KXKO_V2_AGENT_ENABLED": "true",
                        "KXKO_AGENT_SECRET": "test-secret",
                    }),
                    patch.object(kxko, "get_goals", return_value=[]),
                    patch.object(kxko, "get_persistent_owner_commitments", return_value=[]),
                    patch.object(kxko, "phone_enabled", return_value=False),
                    patch.object(kxko, "SupabaseToolTransport", side_effect=AssertionError("model transport must not be re-entered")),
                ):
                    handled = kxko.run_kxko_v2_session(
                        {"instruction": "Continue the active owner goal", "cycle_number": 1},
                        [],
                        None,
                        None,
                        journal,
                        task_id,
                    )
                self.assertTrue(handled)
                saved = journal.get(task_id)
                self.assertEqual(saved["status"], "paused")
                self.assertTrue(saved["checkpoint"].get("owner_review_hold_reported"))
                self.assertGreater(
                    float(saved["checkpoint"].get("owner_review_retry_after") or 0),
                    time.time(),
                )
                self.assertEqual(saved["attempts"], 7)


class CompletionStallTests(unittest.TestCase):
    def test_repeated_unverified_final_answers_pause_without_tool_work(self):
        calls = {"count": 0}

        def transport(messages, tools, model=None):
            calls["count"] += 1
            return {"message": {"role": "assistant", "content": ""}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda name, arguments: {"success": True},
            verify_completion=lambda messages, content: {
                "verified": False,
                "reason": "the active goal is still open",
            },
            max_turns=10,
            repeat_failure_limit=2,
        )
        result = agent.run(
            system_prompt="system",
            task="Continue the active owner goal",
            task_id="test-completion-stall",
        )
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "completion_not_verified_no_progress")
        self.assertEqual(result.turns, 2)
        self.assertEqual(result.tool_calls, 0)
        self.assertEqual(calls["count"], 2)
        self.assertTrue(any(
            "COMPLETION CHECK STALL" in str(message.get("content") or "")
            for message in result.messages
        ))



class BlenderNoProgressResumeTests(unittest.TestCase):
    def test_blender_no_progress_nudges_are_not_repeated_after_resume(self):
        nudge = (
            "The owner requested Blender modeling, but no successful Blender geometry "
            "write is recorded. Do not claim completion or repeat inspection."
        )
        messages = [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "Model a Siemens Vectron locomotive in Blender."},
            {"role": "system", "content": nudge},
            {"role": "system", "content": nudge},
        ]
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "I could not edit the scene."}},
            tools=[],
            execute_tool=lambda *args: {"success": True},
            max_turns=5,
        )
        result = agent.run(
            system_prompt="system prompt",
            task="Model a Siemens Vectron locomotive in Blender.",
            task_id="test-blender-resume",
            resume_messages=messages,
        )
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "blender_geometry_not_changed")
        restored_nudges = [
            message for message in result.messages
            if message.get("role") == "system"
            and nudge in str(message.get("content") or "")
        ]
        self.assertEqual(len(restored_nudges), 2)


class BlenderToolPinningTests(unittest.TestCase):
    def test_blender_edit_paths_are_pinned_to_selected_owner_scene(self):
        context = {
            "preferred_blender_file": "blender/scene_siemens/scene.blend",
            "preferred_blender_project_id": "scene_siemens",
        }
        args = kxko.pin_blender_tool_arguments(
            "blender_edit",
            {"path": "blender/other/scene.blend", "operations": [{"op": "move_object"}]},
            context,
        )
        self.assertEqual(args["path"], context["preferred_blender_file"])
        self.assertEqual(args["operations"], [{"op": "move_object"}])

    def test_incremental_blender_project_id_is_pinned(self):
        context = {
            "preferred_blender_file": "blender/scene_siemens/scene.blend",
            "preferred_blender_project_id": "scene_siemens",
        }
        args = kxko.pin_blender_tool_arguments(
            "add_blender_objects",
            {"project_id": "scene_unrelated", "objects": []},
            context,
        )
        self.assertEqual(args["project_id"], "scene_siemens")


class BlenderProjectSelectionTests(unittest.TestCase):
    def test_selects_matching_siemens_vectron_scene_over_unrelated_scenes(self):
        scenes = [
            {"project_id": "scene_other", "name": "UgModelScene", "blend_file": "blender/other/scene.blend", "modified": 999},
            {"project_id": "scene_ns", "name": "ns_vectron_locomotive", "blend_file": "blender/ns/scene.blend", "modified": 998},
            {"project_id": "scene_siemens", "name": "Siemens_Vectron_NS", "blend_file": "blender/siemens/scene.blend", "modified": 100},
        ]
        selected = kxko.preferred_blender_project_for_goal(
            "Model a Siemens Vectron electric locomotive in NS colours in Blender.",
            discovered=scenes,
        )
        self.assertEqual(selected["project_id"], "scene_siemens")

    def test_does_not_guess_when_existing_scenes_are_ambiguous(self):
        scenes = [
            {"project_id": "scene_a", "name": "Vectron_NS", "blend_file": "a.blend", "modified": 100},
            {"project_id": "scene_b", "name": "NS_Vectron", "blend_file": "b.blend", "modified": 200},
        ]
        selected = kxko.preferred_blender_project_for_goal(
            "Model a Vectron locomotive in NS colours in Blender.",
            discovered=scenes,
        )
        self.assertIsNone(selected)


class OwnerStatusPrivacyTests(unittest.TestCase):
    def test_provider_failure_status_never_exposes_vendor_or_billing_details(self):
        from types import SimpleNamespace

        reply = kxko._v2_owner_status_reply(
            SimpleNamespace(
                content="",
                status="paused",
                reason="HTTP 502 OpenRouter free-models-per-day. Add 10 credits to continue.",
            ),
            "the active Vectron modelling task",
        )
        self.assertIn("AI service is unavailable", reply)
        self.assertIn("checkpoint", reply)
        self.assertNotIn("OpenRouter", reply)
        self.assertNotIn("credits", reply)
        self.assertNotIn("HTTP 502", reply)

    def test_blender_no_change_status_gives_a_useful_next_step(self):
        from types import SimpleNamespace

        reply = kxko._v2_owner_status_reply(
            SimpleNamespace(
                content="",
                status="paused",
                reason="blender_geometry_not_changed",
            ),
            "the Vectron modelling task",
        )
        self.assertIn("inspect the existing scene", reply)
        self.assertIn("different modelling action", reply)

    def test_provider_billing_advice_in_model_final_is_replaced(self):
        from types import SimpleNamespace

        reply = kxko._v2_owner_status_reply(
            SimpleNamespace(
                content="OpenRouter says free-models-per-day. Add 10 credits to continue.",
                status="paused",
                reason="provider_unavailable",
            ),
            "the active task",
        )
        self.assertIn("AI service is unavailable", reply)
        self.assertNotIn("OpenRouter", reply)
        self.assertNotIn("credits", reply)


if __name__ == "__main__":
    unittest.main()
