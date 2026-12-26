import copy
import json
import unittest

from kxko_runtime.agent import ContinuousToolAgent, ToolSpec


def tool(name):
    return ToolSpec(
        name=name,
        description="Test " + name,
        parameters={"type": "object", "properties": {}},
    )


class NoProgressGuardTests(unittest.TestCase):
    def test_new_blender_model_request_is_detected_from_latest_owner_message(self):
        task = json.dumps({
            "owner_instruction": "continue the old Roblox project",
            "owner_messages": [
                {"text": "What are you currently doing?"},
                {"text": "Nono. you should model the BR648 in Blender"},
            ],
        })
        self.assertTrue(ContinuousToolAgent._task_requests_new_blender_model(task))
        self.assertFalse(ContinuousToolAgent._task_requests_new_blender_model(
            "How do I model the BR648 in Blender?"
        ))
        self.assertFalse(ContinuousToolAgent._task_requests_new_blender_model(
            "Improve my existing Blender model at train.blend"
        ))

    def test_durable_blender_goal_is_not_overridden_by_later_status_chat(self):
        task = json.dumps({
            "current_goal": "Model the BR648 in Blender",
            "owner_messages": [],
            "current_context": {
                "recent_phone_conversation": [
                    {"speaker": "owner", "text": "What are you currently doing?"},
                ],
            },
        })
        self.assertTrue(ContinuousToolAgent._task_requests_new_blender_model(task))

    def test_direct_blender_listing_and_inspection_are_read_only_observations(self):
        self.assertTrue(ContinuousToolAgent._is_read_only_action("list_blender_projects", {}))
        self.assertTrue(ContinuousToolAgent._is_read_only_action(
            "inspect_blender_file", {"path": "blender/scene_a/scene.blend"}
        ))
        self.assertTrue(ContinuousToolAgent._is_read_only_action(
            "invoke_capability", {"name": "blender.list_projects", "arguments": {}}
        ))

    def test_new_blender_model_blocks_inventory_until_first_geometry_write(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[tool("list_blender_projects"), tool("inspect_blender_file"),
                   tool("create_blender_scene")],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
        )
        agent._task_is_new_blender_model = True

        listed = agent._execute_one({
            "id": "list-1", "name": "list_blender_projects", "arguments": {},
        })[1]
        inspected = agent._execute_one({
            "id": "inspect-1", "name": "inspect_blender_file",
            "arguments": {"path": "blender/old_project/scene.blend"},
        })[1]

        self.assertEqual(listed.get("error_type"), "new_blender_asset_requires_creation")
        self.assertEqual(inspected.get("error_type"), "new_blender_asset_requires_creation")
        self.assertEqual(executed, [])
        self.assertEqual(agent._repeat_guard_streak, 0)
        self.assertEqual(agent._failure_counts, {})

        created = agent._execute_one({
            "id": "create-1", "name": "create_blender_scene",
            "arguments": {"scene": {"name": "BR648"}},
        })[1]
        self.assertTrue(created["success"])
        self.assertEqual(agent._successful_blender_mutation_count, 1)

        inspected_after_build = agent._execute_one({
            "id": "inspect-2", "name": "inspect_blender_file",
            "arguments": {"path": "blender/BR648/scene.blend"},
        })[1]
        self.assertTrue(inspected_after_build["success"])
        self.assertEqual([item[0] for item in executed], [
            "create_blender_scene", "inspect_blender_file",
        ])

    def test_successful_blender_geometry_write_is_restored_from_transcript(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[tool("add_blender_objects_to_file"), tool("blender_edit")],
            execute_tool=lambda *args: {"success": True},
        )
        messages = [
            {"role": "assistant", "tool_calls": [
                {"id": "add-ok", "function": {
                    "name": "add_blender_objects_to_file",
                    "arguments": json.dumps({"path": "blender/a/scene.blend", "objects": []}),
                }},
                {"id": "edit-failed", "function": {
                    "name": "blender_edit",
                    "arguments": json.dumps({"path": "blender/a/scene.blend", "operations": []}),
                }},
            ]},
            {"role": "tool", "tool_call_id": "add-ok",
             "content": json.dumps({"success": True, "saved": True})},
            {"role": "tool", "tool_call_id": "edit-failed",
             "content": json.dumps({"success": False, "error": "failed"})},
        ]
        self.assertEqual(agent._restore_successful_blender_mutation_count(messages), 1)

    def test_third_identical_successful_call_is_blocked(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[tool("read_file")],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
        )
        call = {"id": "read-1", "name": "read_file", "arguments": {"path": "same.txt"}}

        first = agent._execute_one(call)[1]
        second = agent._execute_one({**call, "id": "read-2"})[1]
        third = agent._execute_one({**call, "id": "read-3"})[1]

        self.assertTrue(first["success"])
        self.assertTrue(second["success"])
        self.assertFalse(third["success"])
        self.assertEqual(third["status"], "blocked")
        self.assertEqual(third["error_type"], "repeated_tool_call_no_progress")
        self.assertEqual(len(executed), 2)

    def test_repeated_successful_calls_trigger_recovery(self):
        requests = []
        executed = []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if any("MANDATORY DUPLICATE-CALL RECOVERY" in str(m.get("content", ""))
                   for m in messages) or len(requests) >= 10:
                return {"message": {"role": "assistant", "content": "Finished."}}
            return {"message": {"role": "assistant", "tool_calls": [{
                "id": "read-" + str(len(requests)),
                "function": {
                    "name": "read_file",
                    "arguments": json.dumps({"path": "same.txt"}),
                },
            }]}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("read_file")],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
        )
        result = agent.run(system_prompt="s", task="read the same file")

        self.assertEqual(result.status, "completed")
        self.assertTrue(any(
            "MANDATORY DUPLICATE-CALL RECOVERY" in str(m.get("content", ""))
            for request in requests for m in request
        ))
        self.assertEqual(len(executed), 2)
        self.assertLess(len(requests), 10)

    def test_successful_mutation_resets_read_only_history(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[tool("roblox_studio")],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
        )
        status = {"name": "roblox_studio", "arguments": {"operation": "status"}}
        write = {"name": "roblox_studio", "arguments": {
            "operation": "write_script", "arguments": {"path": "game.Workspace.S", "source": "x"},
        }}

        self.assertTrue(agent._execute_one({**status, "id": "s1"})[1]["success"])
        self.assertTrue(agent._execute_one({**status, "id": "s2"})[1]["success"])
        self.assertTrue(agent._execute_one({**write, "id": "w1"})[1]["success"])
        self.assertTrue(agent._execute_one({**status, "id": "s3"})[1]["success"])
        self.assertTrue(agent._execute_one({**status, "id": "s4"})[1]["success"])

    def test_alternating_observations_are_bounded(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[tool("roblox_studio")],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
        )
        status = {"name": "roblox_studio", "arguments": {"operation": "status"}}
        explorer = {"name": "roblox_studio", "arguments": {"operation": "explorer"}}

        results = [
            agent._execute_one({**status, "id": "s1"})[1],
            agent._execute_one({**explorer, "id": "e1"})[1],
            agent._execute_one({**status, "id": "s2"})[1],
            agent._execute_one({**explorer, "id": "e2"})[1],
            agent._execute_one({**status, "id": "s3"})[1],
        ]

        self.assertTrue(all(result["success"] for result in results[:4]))
        self.assertFalse(results[4]["success"])
        self.assertEqual(results[4]["error_type"], "repeated_tool_call_no_progress")

    def test_resumed_transcript_restores_no_progress_window(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[tool("read_file")],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
        )
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u"},
            {"role": "assistant", "tool_calls": [
                {"id": "read-1", "function": {"name": "read_file", "arguments": "{\"path\": \"same.txt\"}"}},
                {"id": "read-2", "function": {"name": "read_file", "arguments": "{\"path\": \"same.txt\"}"}},
            ]},
        ]
        agent._restore_recent_call_signatures(messages)
        call = {"id": "read-3", "name": "read_file", "arguments": {"path": "same.txt"}}

        result = agent._execute_one(call)[1]

        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "repeated_tool_call_no_progress")
        self.assertEqual(executed, [])


if __name__ == "__main__":
    unittest.main()
