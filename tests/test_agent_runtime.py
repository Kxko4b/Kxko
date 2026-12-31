import copy
import json
import threading
import time
import unittest
from unittest import mock

from kxko_runtime.agent import ActionToolAdapter, ContinuousToolAgent, ToolSpec, tool_specs_from_action_fields, filter_action_tools_for_task_scope


def tool(name, *, parallel_safe=False):
    return ToolSpec(
        name=name,
        description="Test " + name,
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        parallel_safe=parallel_safe,
    )



class TaskScopeToolFilteringTests(unittest.TestCase):
    def test_roblox_goal_keeps_full_capability_surface_available(self):
        fields = {
            "roblox_studio": {"operation", "arguments"},
            "inspect_blender_file": {"path"},
            "add_blender_objects_to_file": {"path", "objects"},
            "list_blender_projects": set(),
            "read_file": {"path"},
            "list_files": set(),
            "write_file": {"path", "content"},
        }
        filtered = filter_action_tools_for_task_scope(fields, active_scope="roblox")
        self.assertEqual(set(filtered), set(fields))

    def test_explicit_blender_switch_keeps_blender_tools_available(self):
        fields = {
            "roblox_studio": {"operation", "arguments"},
            "inspect_blender_file": {"path"},
            "list_blender_projects": set(),
        }
        filtered = filter_action_tools_for_task_scope(
            fields, active_scope="roblox", explicit_scope_request=True
        )
        self.assertEqual(set(filtered), set(fields))

    def test_other_scopes_are_not_changed(self):
        fields = {"inspect_blender_file": {"path"}, "read_file": {"path"}}
        self.assertEqual(
            filter_action_tools_for_task_scope(fields, active_scope=None),
            fields,
        )


class RobloxToolContractTests(unittest.TestCase):
    def make_adapter(self, captured):
        return ActionToolAdapter(
            action_fields={"roblox_studio": {"operation", "arguments"}},
            validate_action=lambda action: None,
            execute_action=lambda action: captured.append(action) or {"success": True},
        )

    def test_canonical_arguments_keep_outer_operation_authoritative(self):
        canonical = ContinuousToolAgent._canonical_roblox_arguments(
            {"operation": "scenery_batch", "arguments": {"operation": "complete_status"}},
            "scenery_batch",
        )
        self.assertEqual(canonical.get("operation"), "scenery_batch")
        self.assertEqual(canonical.get("arguments"), {
            "name": "Kxko_Scenery", "parent_path": "game.Workspace"
        })

    def test_nested_operation_is_rejected_instead_of_overriding_top_level(self):
        captured = []
        result = self.make_adapter(captured).execute("roblox_studio", {
            "operation": "scenery_batch",
            "arguments": {"operation": "complete_status"},
        })
        self.assertIs(result.get("success"), False)
        self.assertEqual(result.get("error_type"), "roblox_argument_contract")
        self.assertEqual(captured, [])

    def test_read_script_rejects_explorer_arguments_with_correction(self):
        captured = []
        result = self.make_adapter(captured).execute("roblox_studio", {
            "operation": "read_script",
            "arguments": {"root_path": "game.ServerScriptService", "max_depth": 5},
        })
        self.assertIs(result.get("success"), False)
        self.assertIn("operation='explorer'", result.get("error", ""))
        self.assertEqual(captured, [])

    def test_status_accepts_only_the_legacy_complete_status_alias(self):
        captured = []
        result = self.make_adapter(captured).execute("roblox_studio", {
            "operation": "status",
            "arguments": {"operation": "complete_status"},
        })
        self.assertIs(result.get("success"), True)
        self.assertEqual(json.loads(captured[0]["arguments"]), {})

    def test_playtest_accepts_the_legacy_running_playtest_alias(self):
        captured = []
        result = self.make_adapter(captured).execute("roblox_studio", {
            "operation": "playtest",
            "arguments": {"operation": "running_playtest"},
        })
        self.assertIs(result.get("success"), True)
        self.assertEqual(json.loads(captured[0]["arguments"]), {})

    def test_status_rejects_instance_creation_alias(self):
        captured = []
        result = self.make_adapter(captured).execute("roblox_studio", {
            "operation": "status",
            "arguments": {"operation": "instance_creation"},
        })
        self.assertIs(result.get("success"), False)
        self.assertEqual(captured, [])

    def test_after_execute_hook_receives_claimed_permission_and_real_result(self):
        calls = []
        decision = {
            "proceed": True,
            "automatic_permission_claimed": True,
            "permission_request_id": "permission-row-1",
        }
        adapter = ActionToolAdapter(
            action_fields={"read_file": {"path"}},
            validate_action=lambda action: None,
            execute_action=lambda action: {"success": True, "content": "actual file result"},
            preflight=lambda action: decision,
            after_execute=lambda metadata, action, result: calls.append((metadata, action, result)),
        )

        result = adapter.execute("read_file", {"path": "notes.txt"})

        self.assertEqual(result, {"success": True, "content": "actual file result"})
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][0]["automatic_permission_claimed"])
        self.assertEqual(calls[0][0]["permission_request_id"], "permission-row-1")
        self.assertEqual(calls[0][1]["path"], "notes.txt")
        self.assertEqual(calls[0][2], result)

    def test_after_execute_hook_is_not_called_when_preflight_blocks(self):
        calls = []
        adapter = ActionToolAdapter(
            action_fields={"read_file": {"path"}},
            validate_action=lambda action: None,
            execute_action=lambda action: self.fail("blocked action must not execute"),
            preflight=lambda action: {"proceed": False, "reason": "blocked"},
            after_execute=lambda *args: calls.append(args),
        )

        result = adapter.execute("read_file", {"path": "notes.txt"})

        self.assertFalse(result["success"])
        self.assertEqual(calls, [])


class ContinuousAgentTests(unittest.TestCase):

    def test_blender_edit_validation_error_explains_real_operation_schema(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "blender_edit",
            {"success": False, "error": "operations[0] has an unsupported operation."},
        )
        self.assertIn("operation OBJECTS", guidance)
        self.assertIn("'op'", guidance)
        self.assertIn("placeholder operation names", guidance)

    def test_blender_workspace_escape_reuses_exact_discovered_relative_path(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "inspect_blender_file",
            {"success": False, "error": "Blender file path escapes the approved workspace."},
        )
        self.assertIn("character-for-character", guidance)
        self.assertIn("ns_vectron_locomotive", guidance)
        self.assertIn("Do not use an absolute path", guidance)

    def test_create_scene_empty_payload_gets_nonempty_scene_contract(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "create_blender_scene",
            {"success": False, "error": "Scene name must be a non-empty string of at most 80 characters."},
        )
        self.assertIn("at least one valid object", guidance)
        self.assertIn("vertices and faces", guidance)

    def test_add_blender_objects_requires_exact_string_project_id(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "add_blender_objects",
            {"success": False, "error": "Field 'project_id' must be a string."},
        )
        self.assertIn("exact string identifier", guidance)
        self.assertIn("scene_b863e2cc28b2", guidance)


    def test_blender_project_inventory_guides_directly_to_matching_ns_vectron(self):
        projects = [
            {"name": "UgModelScene", "blend_file": "blender\\\\scene_ug\\\\scene.blend"},
            {"name": "ns_vectron_locomotive", "blend_file": "blender\\\\scene_ns\\\\scene.blend"},
            {"name": "Siemens_Vectron_NS", "blend_file": "blender\\\\scene_si\\\\scene.blend"},
            {"name": "BR648", "blend_file": "blender\\\\scene_br\\\\scene.blend"},
        ]
        guidance = ContinuousToolAgent._tool_result_guidance(
            "list_blender_projects", json.dumps(projects)
        )
        self.assertIn("ns_vectron_locomotive", guidance)
        self.assertIn("blender\\\\scene_ns\\\\scene.blend", guidance)
        self.assertIn("inspect_blender_file", guidance)
        self.assertIn("Do NOT call list_blender_projects", guidance)

    def test_blender_file_inventory_is_not_repeated_for_model_task(self):
        guidance = ContinuousToolAgent._tool_result_guidance(
            "list_files", ["_seg_play2048.txt", "_tet2.txt"]
        )
        self.assertIn("irrelevant", guidance)
        self.assertIn("Do not call list_files again", guidance)


    def test_repeated_roblox_observation_reuses_the_successful_result(self):
        calls = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "Done."}},
            tools=[tool("roblox_studio")],
            execute_tool=lambda name, args: calls.append((name, args)) or {
                "success": True,
                "tree": {"name": "game", "children": [{"name": "Workspace"}]},
            },
        )
        call = {
            "id": "explorer-1",
            "name": "roblox_studio",
            "arguments": {"operation": "explorer", "root_path": "game"},
        }

        _, first = agent._execute_one(call)
        _, second = agent._execute_one({**call, "id": "explorer-2"})

        self.assertEqual(len(calls), 1)
        self.assertEqual(first["tree"], second["tree"])
        self.assertTrue(second["success"])
        self.assertTrue(second["cached_observation"])
        self.assertTrue(second["duplicate_suppressed"])
        self.assertIn("successful result", second["note"])

    def test_duplicate_call_guard_is_recovery_signal_not_tool_failure(self):
        calls = []
        escalations = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "Done."}},
            tools=[tool("inspect_blender_file")],
            execute_tool=lambda name, args: calls.append((name, args)) or {
                "success": True, "scene": "Scene", "object_count": 189,
            },
            escalate_problem=lambda problem: escalations.append(problem),
        )
        call = {
            "id": "inspect",
            "name": "inspect_blender_file",
            "arguments": {"path": "Koploper.ICMm3.REAL.blend"},
        }

        agent._execute_one(call)
        agent._execute_one({**call, "id": "inspect-again"})
        _, blocked = agent._execute_one({**call, "id": "inspect-third"})

        self.assertEqual(len(calls), 2)
        self.assertEqual(blocked.get("error_type"), "repeated_tool_call_no_progress")
        self.assertEqual(agent._failure_counts, {})
        self.assertEqual(escalations, [])
        guidance = agent._tool_result_guidance("inspect_blender_file", blocked)
        self.assertIn("underlying Blender", guidance)
        self.assertIn("earlier successful inspection result", guidance)

    def test_default_session_has_no_arbitrary_call_turn_or_wall_clock_ceiling(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "Done."}},
            tools=[],
            execute_tool=lambda *args: None,
        )
        self.assertIsNone(agent.max_tool_calls)
        self.assertIsNone(agent.max_turns)
        self.assertIsNone(agent.max_elapsed_seconds)

    def test_malformed_tool_arguments_escalate_to_nvidia_then_recover(self):
        requests = []
        escalations = []
        executed = []
        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if len(requests) == 1:
                return {"message": {"role": "assistant", "content": "Inspecting.", "tool_calls": [{
                    "id": "bad-call",
                    "function": {"name": "read", "arguments": "{\"path\":"},
                }]}}
            if len(requests) == 2:
                self.assertIn("NVIDIA diagnosis", messages[-1]["content"])
                return {"message": {"role": "assistant", "tool_calls": [{
                    "id": "fixed-call",
                    "function": {"name": "read", "arguments": "{\"path\":\"project.txt\"}"},
                }]}}
            self.assertEqual(messages[-1]["role"], "tool")
            self.assertEqual(messages[-1]["tool_call_id"], "fixed-call")
            return {"message": {"role": "assistant", "content": "Read completed."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("read")],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
            escalate_problem=lambda problem: escalations.append(problem) or {"repair": "Return valid JSON arguments."},
        )
        result = agent.run(system_prompt="s", task="Read the project file.")
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(escalations), 1)
        self.assertEqual(escalations[0]["kind"], "invalid_model_tool_call")
        self.assertEqual(executed, [("read", {"path": "project.txt"})])
        self.assertNotIn("tool_calls", next(
            message for message in result.messages
            if message.get("role") == "assistant" and message.get("content") == "Inspecting."
        ))

    def test_repeated_identical_malformed_tool_call_pauses_after_nvidia_escalation(self):
        checkpoints = []
        escalations = []
        raw_call = {
            "id": "bad-call",
            "function": {"name": "read", "arguments": "{\"path\":"},
        }
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {
                "role": "assistant",
                "content": "Trying to inspect.",
                "tool_calls": [raw_call],
            }},
            tools=[tool("read")],
            execute_tool=lambda *args: self.fail("malformed call must never execute"),
            escalate_problem=lambda problem: escalations.append(problem) or {"repair": "Fix JSON"},
            checkpoint=checkpoints.append,
            repeat_failure_limit=2,
        )
        result = agent.run(system_prompt="s", task="read")
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "repeated_identical_invalid_tool_call")
        self.assertEqual(len(escalations), 2)
        self.assertEqual(checkpoints[-1]["failure_counts"][escalations[-1]["failure_signature"]], 2)


    def test_output_token_limit_continues_same_task_conversation(self):
        requests = []
        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if len(requests) == 1:
                return {
                    "model": "provider/model-a",
                    "finish_reason": "length",
                    "message": {"role": "assistant", "content": "The answer is incomplete"},
                }
            self.assertIn("output-token limit", requests[-1][-1]["content"])
            return {
                "model": "provider/model-a",
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "The completed result is ready."},
            }

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda *args: None,
        )
        result = agent.run(system_prompt="s", task="Complete a long task.")
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.turns, 2)
        self.assertEqual(len(requests), 2)
        self.assertEqual(result.content, "The completed result is ready.")

    def test_provider_claiming_tool_calls_without_calls_escalates_to_nvidia(self):
        requests = []
        escalations = []
        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if len(requests) == 1:
                return {
                    "model": "provider/model-a",
                    "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "content": "I will call a tool."},
                }
            self.assertIn("NVIDIA diagnosis", requests[-1][-1]["content"])
            return {"message": {"role": "assistant", "content": "I can now continue safely."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda *args: None,
            escalate_problem=lambda problem: escalations.append(problem) or {"repair": "Return native tool calls."},
        )
        result = agent.run(system_prompt="s", task="Do work.")
        self.assertEqual(result.status, "completed")
        self.assertEqual(escalations[0]["kind"], "invalid_model_tool_call")
        self.assertEqual(len(requests), 2)

    def test_content_filter_finish_reason_pauses_instead_of_claiming_success(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {
                "model": "provider/model-a",
                "finish_reason": "content_filter",
                "message": {"role": "assistant", "content": ""},
            },
            tools=[],
            execute_tool=lambda *args: None,
        )
        result = agent.run(system_prompt="s", task="Do work.")
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "model_finish_reason_content_filter")


    def test_missing_native_tool_call_id_is_escalated_and_never_dispatched(self):
        escalations = []
        calls = 0
        def transport(messages, tools, model):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {
                    "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "tool_calls": [{
                        "function": {"name": "read", "arguments": "{}"},
                    }]},
                }
            self.assertIn("NVIDIA diagnosis", messages[-1]["content"])
            return {"message": {"role": "assistant", "content": "Recovered."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("read")],
            execute_tool=lambda *args: self.fail("A tool call without an ID must never execute."),
            escalate_problem=lambda problem: escalations.append(problem) or {"repair": "Return a valid tool-call ID."},
        )
        result = agent.run(system_prompt="s", task="read")
        self.assertEqual(result.status, "completed")
        self.assertEqual(escalations[0]["kind"], "invalid_model_tool_call")
        self.assertEqual(calls, 2)


    def test_resource_pressure_serializes_parallel_safe_tools(self):
        active = 0
        maximum_active = 0
        lock = threading.Lock()
        def execute(name, args):
            nonlocal active, maximum_active
            with lock:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.02)
            with lock:
                active -= 1
            return {"success": True, "tool": name}

        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {
                "role": "assistant",
                "tool_calls": [
                    {"id": "read-a", "function": {"name": "read_a", "arguments": "{}"}},
                    {"id": "read-b", "function": {"name": "read_b", "arguments": "{}"}},
                ],
            }} if not args[0][-1].get("role") == "tool" else {
                "message": {"role": "assistant", "content": "Done."}
            },
            tools=[tool("read_a", parallel_safe=True), tool("read_b", parallel_safe=True)],
            execute_tool=execute,
            resource_check=lambda: {
                "allow_work": True,
                "max_parallel_tools": 1,
                "reason": "high memory pressure",
            },
            max_parallel_tools=4,
        )
        result = agent.run(system_prompt="s", task="read two files")
        self.assertEqual(result.status, "completed")
        self.assertEqual(maximum_active, 1)
        self.assertEqual(result.tool_calls, 2)

    def test_owner_messages_are_polled_during_resource_recovery_wait(self):
        resource_states = iter([
            {"allow_work": False, "wait_for_recovery": True, "reason": "critical memory"},
            {"allow_work": False, "wait_for_recovery": True, "reason": "critical memory"},
            {"allow_work": True, "max_parallel_tools": 1},
        ])
        owner_message_delivered = False
        observed_requests = []
        checkpoints = []

        def resource_check():
            return next(resource_states)

        def poll_owner_messages():
            nonlocal owner_message_delivered
            if owner_message_delivered:
                return []
            owner_message_delivered = True
            return [{
                "message_id": "owner-during-memory-wait",
                "conversation_id": "conversation-1",
                "type": "message",
                "text": "Please prioritise the house modelling task.",
            }]

        def transport(messages, tools, model):
            observed_requests.append(copy.deepcopy(messages))
            return {"message": {"role": "assistant", "content": "I received the updated priority."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda *args: None,
            checkpoint=lambda value: checkpoints.append(copy.deepcopy(value)),
            resource_check=resource_check,
            poll_owner_messages=poll_owner_messages,
            owner_poll_interval_seconds=0.25,
        )
        with mock.patch("kxko_runtime.agent.time.sleep", return_value=None):
            result = agent.run(system_prompt="s", task="continue the active task")

        self.assertEqual(result.status, "completed")
        self.assertEqual(len(observed_requests), 1)
        self.assertTrue(any(
            "owner-during-memory-wait" in str(message.get("content", ""))
            for message in observed_requests[0]
        ))
        self.assertTrue(any(
            item.get("status") == "active"
            for item in checkpoints
        ))

    def test_same_conversation_continues_until_final_answer(self):
        requests = []
        executed = []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if len(requests) == 1:
                return {
                    "model": "provider/model-a",
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": "I will inspect, then edit.",
                            "tool_calls": [{
                                "id": "call-1",
                                "type": "function",
                                "function": {"name": "read", "arguments": "{\"path\":\"a.txt\"}"},
                            }],
                        }
                    }],
                }
            self.assertEqual(messages[-1]["role"], "tool")
            self.assertEqual(messages[-1]["tool_call_id"], "call-1")
            return {"model": "provider/model-a", "message": {"role": "assistant", "content": "Done."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("read")],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True, "text": "contents"},
        )
        result = agent.run(system_prompt="Be useful.", task="Read a file.")
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.content, "Done.")
        self.assertEqual(result.turns, 2)
        self.assertEqual(result.tool_calls, 1)
        self.assertEqual(len(requests), 2)
        self.assertEqual(executed[0][0], "read")
        self.assertEqual(requests[1][-1]["role"], "tool")

    def test_multiple_independent_safe_tools_execute_concurrently(self):
        executed = []
        def transport(messages, tools, model):
            return {"message": {
                "role": "assistant",
                "tool_calls": [
                    {"id": "a", "function": {"name": "read_a", "arguments": "{}"}},
                    {"id": "b", "function": {"name": "read_b", "arguments": "{}"}},
                ],
            }}
        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("read_a", parallel_safe=True), tool("read_b", parallel_safe=True)],
            execute_tool=lambda name, args: executed.append(name) or {"success": True},
            max_turns=1,
        )
        # The second transport-free turn limit is an emergency guard. Both tools
        # must have completed before the session reaches it.
        result = agent.run(system_prompt="s", task="read both")
        self.assertEqual(set(executed), {"read_a", "read_b"})
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.tool_calls, 2)

    def test_state_changing_tools_preserve_model_order(self):
        executed = []
        def transport(messages, tools, model):
            return {"message": {
                "role": "assistant",
                "tool_calls": [
                    {"id": "first", "function": {"name": "write_a", "arguments": "{}"}},
                    {"id": "second", "function": {"name": "write_b", "arguments": "{}"}},
                ],
            }}
        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("write_a"), tool("write_b")],
            execute_tool=lambda name, args: executed.append(name) or {"success": True},
            max_turns=1,
        )
        agent.run(system_prompt="s", task="write both")
        self.assertEqual(executed, ["write_a", "write_b"])

    def test_failed_tool_is_sent_to_nvidia_and_primary_model_continues(self):
        calls = []
        turns = 0
        def transport(messages, tools, model):
            nonlocal turns
            turns += 1
            if turns == 1:
                return {"message": {"role": "assistant", "tool_calls": [{
                    "id": "fail-1",
                    "function": {"name": "build", "arguments": "{}"},
                }]}}
            self.assertIn("nvidia_diagnosis", messages[-1]["content"])
            return {"message": {"role": "assistant", "content": "Recovered and verified."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("build")],
            execute_tool=lambda name, args: {"success": False, "error": "build failed"},
            escalate_problem=lambda problem: calls.append(problem) or {"repair": "Fix missing dependency"},
        )
        result = agent.run(system_prompt="s", task="build it")
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(calls), 1)
        tool_result = json.loads(next(m["content"] for m in result.messages if m.get("role") == "tool"))
        self.assertIn("nvidia_diagnosis", tool_result)


    def test_legacy_failure_classifier_triggers_nvidia(self):
        escalations = []
        agent = ContinuousToolAgent(
            transport=lambda messages, tools, model: {"message": {"role": "assistant", "tool_calls": [{
                "id": "missing", "function": {"name": "read_file", "arguments": "{\"path\":\"missing.txt\"}"},
            }]}},
            tools=[tool("read_file")],
            execute_tool=lambda name, args: "File does not exist.",
            is_tool_failure=lambda result: result == "File does not exist.",
            escalate_problem=lambda problem: escalations.append(problem) or {"diagnosis": "Check path"},
            max_turns=1,
        )
        agent.run(system_prompt="s", task="read")
        self.assertEqual(len(escalations), 1)
        self.assertEqual(escalations[0]["tool"], "read_file")

    def test_repeated_identical_failure_trips_recovery_guard(self):
        counter = 0
        def transport(messages, tools, model):
            nonlocal counter
            counter += 1
            return {"message": {"role": "assistant", "tool_calls": [{
                "id": "same-" + str(counter),
                "function": {"name": "broken", "arguments": "{}"},
            }]}}
        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("broken")],
            execute_tool=lambda name, args: {"success": False, "error": "same error"},
            escalate_problem=lambda problem: {"diagnosis": "known"},
            repeat_failure_limit=2,
            max_turns=3,
        )
        result = agent.run(system_prompt="s", task="try")
        # Repeated tool failures are a strategy-change signal, not a pause:
        # the guard resets the exhausted count and keeps the cycle active.
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "emergency_model_turn_limit")
        self.assertEqual(result.tool_calls, 3)
        self.assertTrue(any(
            "REPEATED TOOL FAILURE GUARD" in str(message.get("content") or "")
            for message in result.messages
        ))

    def test_approval_request_pauses_session(self):
        agent = ContinuousToolAgent(
            transport=lambda messages, tools, model: {"message": {"role": "assistant", "tool_calls": [{
                "id": "approval",
                "function": {"name": "install", "arguments": "{}"},
            }]}},
            tools=[tool("install")],
            execute_tool=lambda name, args: {"status": "approval_required", "approval_id": "p1"},
        )
        result = agent.run(system_prompt="s", task="install")
        self.assertEqual(result.status, "approval_required")
        self.assertEqual(result.reason, "owner_approval_required")

    def test_cancellation_prevents_model_or_tool_work(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: self.fail("transport must not run"),
            tools=[tool("x")],
            execute_tool=lambda *args: executed.append(args),
            should_stop=lambda: True,
        )
        result = agent.run(system_prompt="s", task="t")
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(executed, [])

    def test_checkpoint_keeps_tool_transcript_and_pinned_model(self):
        checkpoints = []
        def transport(messages, tools, model):
            if model is None:
                return {"model": "provider/model-z", "message": {"role": "assistant", "content": "done"}}
            return {"model": model, "message": {"role": "assistant", "content": "done"}}
        agent = ContinuousToolAgent(
            transport=transport, tools=[], execute_tool=lambda name, args: None,
            checkpoint=checkpoints.append,
        )
        result = agent.run(system_prompt="s", task="t", task_id="task-1")
        self.assertEqual(result.model, "provider/model-z")
        self.assertEqual(checkpoints[-1]["status"], "completed")
        self.assertEqual(checkpoints[-1]["task_id"], "task-1")




    def test_resume_preserves_cumulative_turns_tools_and_failure_counts(self):
        checkpoints = []
        agent = ContinuousToolAgent(
            transport=lambda messages, tools, model: {
                "message": {"role": "assistant", "content": "Continuing from the saved transcript."}
            },
            tools=[],
            execute_tool=lambda name, args: None,
            checkpoint=checkpoints.append,
        )
        saved = [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "continue task"},
            {"role": "assistant", "content": "prior action", "tool_calls": [{
                "id": "prior-call",
                "function": {"name": "work", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "prior-call", "name": "work", "content": "{\"success\":true}"},
        ]
        result = agent.run(
            system_prompt="unused",
            task="unused",
            resume_messages=saved,
            resume_turns=7,
            resume_tool_calls=15,
            resume_failure_counts={"failure-hash": 2},
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.turns, 8)
        self.assertEqual(result.tool_calls, 15)
        self.assertEqual(checkpoints[-1]["failure_counts"], {"failure-hash": 2})

    def test_identical_tool_failure_guard_survives_task_resume(self):
        checkpoints = []
        def fail_transport(messages, tools, model):
            return {"message": {"role": "assistant", "tool_calls": [{
                "id": "repeat",
                "function": {"name": "compile", "arguments": "{\"project\":\"train\"}"},
            }]}}
        first = ContinuousToolAgent(
            transport=fail_transport,
            tools=[tool("compile")],
            execute_tool=lambda name, args: {"success": False, "error": "same compiler error"},
            escalate_problem=lambda problem: {"repair": "check compiler"},
            checkpoint=checkpoints.append,
            max_turns=1,
            repeat_failure_limit=2,
        )
        first_result = first.run(system_prompt="s", task="compile")
        self.assertEqual(first_result.status, "paused")
        self.assertEqual(first_result.reason, "emergency_model_turn_limit")
        saved = checkpoints[-1]

        resumed_checkpoints = []
        second = ContinuousToolAgent(
            transport=fail_transport,
            tools=[tool("compile")],
            execute_tool=lambda name, args: {"success": False, "error": "same compiler error"},
            escalate_problem=lambda problem: {"repair": "try alternate compiler"},
            checkpoint=resumed_checkpoints.append,
            max_turns=4,
            repeat_failure_limit=2,
        )
        second_result = second.run(
            system_prompt="unused",
            task="unused",
            resume_messages=saved["messages"],
            resume_turns=saved["turns"],
            resume_tool_calls=saved["tool_calls"],
            resume_failure_counts=saved["failure_counts"],
        )
        # The restored failure count makes the first resumed attempt hit the
        # reset threshold, but the failure guard keeps the cycle running rather
        # than pausing. The model then keeps reissuing the identical call, so
        # the duplicate-call guard stops the unproductive spin on the next turns.
        self.assertEqual(second_result.status, "paused")
        self.assertEqual(second_result.reason, "repeated_identical_tool_failure")
        self.assertEqual(second_result.tool_calls, 4)
        self.assertTrue(any(
            "REPEATED TOOL FAILURE GUARD" in str(message.get("content") or "")
            for message in second_result.messages
        ))


    def test_interrupted_tool_call_is_not_replayed_and_nvidia_diagnoses_it(self):
        escalations = []
        executed = []
        saved_messages = [
            {"role": "system", "content": "permanent rules"},
            {"role": "user", "content": "Create the requested file exactly once."},
            {"role": "assistant", "content": "I will create it.", "tool_calls": [{
                "id": "write-1",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": "{\"path\":\"result.txt\",\"content\":\"hello\"}",
                },
            }]},
        ]

        def transport(messages, tools, model):
            tool_result = next(
                json.loads(item["content"])
                for item in messages
                if item.get("role") == "tool" and item.get("tool_call_id") == "write-1"
            )
            self.assertEqual(tool_result["status"], "uncertain")
            self.assertIn("nvidia_diagnosis", tool_result)
            self.assertTrue(any(
                item.get("role") == "system" and "RECOVERY AFTER HOST RESTART" in item.get("content", "")
                for item in messages
            ))
            return {"message": {"role": "assistant", "content": "I inspected the state and can safely continue."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("write_file")],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
            escalate_problem=lambda problem: escalations.append(problem) or {
                "root_cause": "The host restarted during tool execution.",
                "repair": "Inspect the destination before retrying.",
                "verification": "Check the file contents and timestamps.",
            },
            max_turns=10,
        )
        result = agent.run(
            system_prompt="unused",
            task="unused",
            resume_messages=saved_messages,
            resume_turns=1,
            resume_tool_calls=1,
            resume_in_flight_calls=[{
                "id": "write-1",
                "name": "write_file",
                "arguments": {"path": "result.txt", "content": "hello"},
                "started_at": 123.0,
            }],
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(executed, [])
        self.assertEqual(len(escalations), 1)
        self.assertEqual(escalations[0]["kind"], "interrupted_tool_execution")

    def test_tool_call_that_had_not_started_is_reported_without_nvidia_or_replay(self):
        executed = []
        saved_messages = [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "Run the inspection."},
            {"role": "assistant", "content": "Inspecting.", "tool_calls": [{
                "id": "inspect-1",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{\"path\":\"notes.txt\"}"},
            }]},
        ]

        def transport(messages, tools, model):
            value = json.loads(next(
                item["content"] for item in messages
                if item.get("role") == "tool" and item.get("tool_call_id") == "inspect-1"
            ))
            self.assertEqual(value["status"], "not_started")
            self.assertEqual(value["error_type"], "tool_not_started")
            return {"message": {"role": "assistant", "content": "I will continue from the known state."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[tool("read_file")],
            execute_tool=lambda name, args: executed.append((name, args)),
            escalate_problem=lambda problem: self.fail("A not-started call is not a failure."),
        )
        result = agent.run(
            system_prompt="unused",
            task="unused",
            resume_messages=saved_messages,
            resume_turns=1,
            resume_tool_calls=1,
            resume_in_flight_calls=[],
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(executed, [])

    def test_checkpoint_records_pending_call_before_side_effect_begins(self):
        checkpoints = []
        execution_order = []

        def execute(name, args):
            execution_order.append("execute")
            return {"success": True}

        def checkpoint(snapshot):
            checkpoints.append(snapshot)
            if snapshot["status"] == "executing_tool":
                execution_order.append("checkpoint")
                self.assertEqual(snapshot["in_flight_calls"][0]["id"], "write-1")

        agent = ContinuousToolAgent(
            transport=lambda messages, tools, model: {"message": {
                "role": "assistant",
                "tool_calls": [{
                    "id": "write-1",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps({
                            "path": "output.txt",
                            "content": "complete test payload",
                        }),
                    },
                }],
            }} if not any(item.get("role") == "tool" for item in messages) else {
                "message": {"role": "assistant", "content": "Done."}
            },
            tools=[tool("write_file")],
            execute_tool=execute,
            checkpoint=checkpoint,
        )
        result = agent.run(system_prompt="s", task="write")
        self.assertEqual(result.status, "completed")
        self.assertLess(execution_order.index("checkpoint"), execution_order.index("execute"))
        self.assertTrue(any(item["status"] == "tool_calls_ready" for item in checkpoints))
        self.assertEqual(checkpoints[-1]["in_flight_calls"], [])

    def test_long_task_compacts_history_without_losing_initial_instruction(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {},
            tools=[],
            execute_tool=lambda *args: None,
            max_conversation_messages=20,
            keep_recent_messages=10,
        )
        messages = [
            {"role": "system", "content": "system rules"},
            {"role": "user", "content": "Build the complete train."},
        ]
        for index in range(15):
            messages.append({
                "role": "assistant",
                "tool_calls": [{
                    "id": "call-" + str(index),
                    "function": {"name": "build_part", "arguments": json.dumps({"part": index})},
                }],
            })
            messages.append({
                "role": "tool",
                "tool_call_id": "call-" + str(index),
                "content": json.dumps({"success": True, "part": index}),
            })
        compacted = agent._compact_messages(messages)
        self.assertLessEqual(len(compacted), 20)
        self.assertEqual(compacted[0]["role"], "system")
        self.assertIn("Build the complete train", compacted[2]["content"])
        self.assertIn("build_part", compacted[1]["content"])
        self.assertNotEqual(compacted[3]["role"], "tool")


    def test_compaction_respects_actual_character_budget(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {},
            tools=[],
            execute_tool=lambda *args: None,
            max_conversation_messages=80,
            keep_recent_messages=60,
            max_conversation_chars=20000,
        )
        messages = [
            {"role": "system", "content": "system rules " * 20},
            {"role": "user", "content": "Complete the project " * 20},
        ]
        for index in range(25):
            call_id = "large-" + str(index)
            messages.append({
                "role": "assistant",
                "tool_calls": [{
                    "id": call_id,
                    "function": {"name": "inspect", "arguments": json.dumps({"index": index})},
                }],
            })
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "name": "inspect",
                "content": "result " * 1200,
            })
        compacted = agent._compact_messages(messages)
        size = sum(len(json.dumps(item, ensure_ascii=False)) + 1 for item in compacted)
        self.assertLessEqual(size, 20000)
        self.assertEqual(compacted[0]["role"], "system")
        self.assertIn("Complete the project", compacted[2]["content"])
        self.assertIn("COMPACTED TASK HISTORY", compacted[1]["content"])


    def test_repeated_compaction_preserves_the_original_user_instruction(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {},
            tools=[],
            execute_tool=lambda *args: None,
            max_conversation_messages=20,
            keep_recent_messages=10,
            max_conversation_chars=20000,
        )
        messages = [
            {"role": "system", "content": "Permanent system rules."},
            {"role": "user", "content": "Build the complete railway and verify the result."},
        ]
        for index in range(18):
            call_id = "first-" + str(index)
            result = (
                "ORIGINAL_INSPECTION_RESULT: discovered the exact existing railcar cab and preserved its dimensions."
                if index == 0 else
                json.dumps({"success": True})
            )
            messages.extend([
                {"role": "assistant", "tool_calls": [{
                    "id": call_id,
                    "function": {"name": "build_part", "arguments": json.dumps({"part": index})},
                }]},
                {"role": "tool", "tool_call_id": call_id, "content": result},
            ])
        first = agent._compact_messages(messages)
        self.assertIn("Build the complete railway", first[2]["content"])
        self.assertTrue(first[1]["content"].startswith("COMPACTED TASK HISTORY:"))

        for index in range(18, 38):
            call_id = "second-" + str(index)
            first.extend([
                {"role": "assistant", "tool_calls": [{
                    "id": call_id,
                    "function": {"name": "build_part", "arguments": json.dumps({"part": index})},
                }]},
                {"role": "tool", "tool_call_id": call_id, "content": json.dumps({"success": True})},
            ])

        second = agent._compact_messages(first)
        self.assertIn("Build the complete railway", second[2]["content"])
        self.assertEqual(second[0]["content"], "Permanent system rules.")
        self.assertTrue(second[1]["content"].startswith("COMPACTED TASK HISTORY:"))
        self.assertIn("ORIGINAL_INSPECTION_RESULT", second[1]["content"])
        self.assertNotIn("COMPACTED TASK HISTORY:", second[2]["content"])

    def test_repeated_compaction_does_not_nest_summary_headers(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {},
            tools=[],
            execute_tool=lambda *args: None,
            max_conversation_messages=20,
            keep_recent_messages=10,
            max_conversation_chars=40000,
        )
        messages = [
            {"role": "system", "content": "Permanent system rules."},
            {"role": "user", "content": "Write the requested story."},
        ]
        for index in range(70):
            call_id = "story-" + str(index)
            messages.extend([
                {"role": "assistant", "tool_calls": [{
                    "id": call_id,
                    "function": {"name": "write_file", "arguments": json.dumps({"index": index})},
                }]},
                {"role": "tool", "tool_call_id": call_id, "content": json.dumps({"success": True})},
            ])
            messages = agent._compact_messages(messages)
        summary = messages[1]["content"]
        self.assertEqual(summary.count("COMPACTED TASK HISTORY:"), 1)
        self.assertNotIn("Earlier compacted history:", summary)
        self.assertEqual(summary.count("Older turns were summarised"), 1)
        self.assertIn("Write the requested story.", messages[2]["content"])

    def test_empty_turns_while_reply_pending_pause_instead_of_looping(self):
        calls = []

        def transport(messages, tools, model):
            calls.append(copy.deepcopy(messages))
            return {"message": {"role": "assistant", "content": ""}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[
                ToolSpec("phone_reply", "Reply to owner", {"type": "object"}),
                ToolSpec("step", "Project action", {"type": "object"}),
            ],
            execute_tool=lambda name, args: {"success": True},
            max_turns=50,
        )
        task = json.dumps({
            "owner_messages": [{
                "message_id": "owner-story-1",
                "conversation_id": "chat-story",
                "text": "Write a story and do not touch trains.",
            }],
        })
        result = agent.run(system_prompt="rules", task=task)
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "owner_reply_not_delivered")
        self.assertEqual(len(calls), 2)
        self.assertTrue(any(
            "chat-story" in str(message.get("content"))
            and "owner_reply_required" not in str(message.get("content"))
            for message in result.messages
        ))

    def test_repeated_project_actions_deferred_for_owner_reply_pause(self):
        calls = []
        executed = []

        def transport(messages, tools, model):
            calls.append(copy.deepcopy(messages))
            return {"message": {"role": "assistant", "tool_calls": [{
                "id": "step-" + str(len(calls)),
                "function": {"name": "step", "arguments": "{}"},
            }]}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[
                ToolSpec("phone_reply", "Reply to owner", {"type": "object"}),
                ToolSpec("step", "Project action", {"type": "object"}),
            ],
            execute_tool=lambda name, args: executed.append(name) or {"success": True},
            max_turns=50,
        )
        task = json.dumps({
            "owner_messages": [{
                "message_id": "owner-story-2",
                "conversation_id": "chat-story",
                "text": "Stop the old project and write my story.",
            }],
        })
        result = agent.run(system_prompt="rules", task=task)
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "owner_reply_not_delivered")
        self.assertEqual(executed, [])
        self.assertEqual(len(calls), 2)

    def test_latest_large_tool_observation_is_summarized_when_over_context(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {},
            tools=[],
            execute_tool=lambda *args: None,
            max_conversation_messages=20,
            keep_recent_messages=16,
            max_conversation_chars=20000,
        )
        messages = [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "Inspect the large file and explain the result."},
        ]
        for index in range(10):
            call_id = "last-large-" + str(index)
            messages.extend([
                {"role": "assistant", "tool_calls": [{
                    "id": call_id,
                    "function": {"name": "read_file", "arguments": json.dumps({"path": str(index)})},
                }]},
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": ("old result " * 1000) if index < 9 else ("NEWEST OBSERVATION " * 3000),
                },
            ])
        compacted = agent._compact_messages(messages)
        size = sum(len(json.dumps(item, ensure_ascii=False)) + 1 for item in compacted)
        self.assertLessEqual(size, 20000)
        compacted_history = compacted[1]["content"]
        self.assertIn("COMPACTED TASK HISTORY", compacted_history)
        self.assertIn("NEWEST OBSERVATION", compacted_history)
        self.assertLess(len(compacted_history), 24000)

    def test_completion_must_pass_host_verification(self):
        turn = 0
        verified = []
        def transport(messages, tools, model):
            nonlocal turn
            turn += 1
            if turn == 1:
                return {"message": {"role": "assistant", "content": "The project is complete."}}
            self.assertIn("did not verify", messages[-1]["content"])
            return {"message": {"role": "assistant", "content": "I corrected the missing component."}}
        def verify(messages, content):
            verified.append(content)
            return {"verified": len(verified) > 1, "reason": "The first check found a missing component."}
        agent = ContinuousToolAgent(
            transport=transport, tools=[], execute_tool=lambda name, args: None,
            verify_completion=verify,
        )
        result = agent.run(system_prompt="s", task="make it complete")
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.turns, 2)
        self.assertEqual(len(verified), 2)

    def test_repeated_completion_rejections_keep_same_session_recovering(self):
        requests = []
        checks = []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if len(requests) < 6:
                return {"message": {"role": "assistant", "content": "Still working."}}
            self.assertIn("MUST take a relevant tool action", messages[-1]["content"])
            return {"message": {"role": "assistant", "content": "Verified outcome."}}

        def verify(messages, content):
            checks.append(content)
            return {
                "verified": len(checks) >= 6,
                "reason": "The required application state has not yet been observed.",
            }

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda name, args: None,
            verify_completion=verify,
        )
        result = agent.run(system_prompt="s", task="Continue the existing project task.")

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.turns, 6)
        self.assertEqual(len(checks), 6)
        recovery_messages = [
            item for item in result.messages
            if item.get("role") == "system"
            and "HOST VERIFICATION FAILED" in str(item.get("content", ""))
        ]
        self.assertEqual(len(recovery_messages), 5)
    def test_implementation_task_cannot_finish_without_a_real_change(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {
                "message": {"role": "assistant", "content": "Implemented. Feature list attached."}
            },
            tools=[],
            execute_tool=lambda name, args: None,
        )
        result = agent.run(
            system_prompt="s",
            task="Fix kxko_runtime/agent/session.py so the task completes correctly.",
        )
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "concrete_implementation_missing")
        self.assertEqual(result.turns, 2)
        self.assertTrue(
            any(
                "concrete implementation" in str(message.get("content", "")).casefold()
                for message in result.messages
            )
        )

    def test_action_adapter_runs_host_preflight_before_dispatch(self):
        order = []
        adapter = ActionToolAdapter(
            action_fields={"read_file": {"path"}},
            validate_action=lambda action: order.append(("validate", action["type"])),
            execute_action=lambda action: order.append(("execute", action["path"])) or "contents",
            preflight=lambda action: order.append(("preflight", action["path"])) or {"proceed": True},
        )
        result = adapter.execute("read_file", {"path": "notes.txt"})
        self.assertEqual(result, "contents")
        self.assertEqual(order, [
            ("preflight", "notes.txt"),
            ("validate", "read_file"),
            ("execute", "notes.txt"),
        ])

    def test_action_adapter_honours_owner_approval_pause(self):
        executed = []
        adapter = ActionToolAdapter(
            action_fields={"install": {"name"}},
            validate_action=lambda action: None,
            execute_action=lambda action: executed.append(action),
            preflight=lambda action: {"status": "approval_required", "approval_id": "approval-1"},
        )
        result = adapter.execute("install", {"name": "Example"})
        self.assertEqual(result["status"], "approval_required")
        self.assertEqual(executed, [])

    def test_unknown_tool_failure_is_also_escalated(self):
        escalations = []
        agent = ContinuousToolAgent(
            transport=lambda messages, tools, model: {"message": {"role": "assistant", "tool_calls": [{
                "id": "unknown", "function": {"name": "not_registered", "arguments": "{}"},
            }]}},
            tools=[], execute_tool=lambda name, args: self.fail("unknown tool must not dispatch"),
            escalate_problem=lambda problem: escalations.append(problem) or {"diagnosis": "Tool missing"},
            max_turns=1,
        )
        agent.run(system_prompt="s", task="try unknown")
        self.assertEqual(len(escalations), 1)
        self.assertEqual(escalations[0]["tool"], "not_registered")



    def test_default_parallel_registry_excludes_permission_gated_file_reads(self):
        self.assertNotIn("read_file", ActionToolAdapter.DEFAULT_PARALLEL_SAFE)
        self.assertIn("list_files", ActionToolAdapter.DEFAULT_PARALLEL_SAFE)

    def test_action_field_schema_builder_uses_integer_shell_timeout(self):
        specs = tool_specs_from_action_fields({
            "run_shell": {"command", "shell", "cwd", "timeout_seconds"}
        })
        shell = specs[0]
        self.assertEqual(shell.parameters["properties"]["timeout_seconds"]["type"], "integer")
        self.assertEqual(shell.parameters["properties"]["command"]["type"], "string")

    def test_action_field_schema_builder_preserves_required_arguments(self):
        specs = tool_specs_from_action_fields(
            {"read_file": {"path"}, "write_file": {"path", "content"}},
            descriptions={"read_file": "Read a local file."},
            parallel_safe={"read_file"},
        )
        read = next(item for item in specs if item.name == "read_file")
        write = next(item for item in specs if item.name == "write_file")
        self.assertTrue(read.parallel_safe)
        self.assertEqual(read.parameters["required"], ["path"])
        self.assertEqual(write.parameters["required"], ["content", "path"])
        self.assertEqual(read.description, "Read a local file.")


    def test_single_file_output_constraint_is_derived_from_owner_message(self):
        task = json.dumps({
            "owner_instruction": (
                "Only make one file for the result; other files are excluded. "
                "Improve the existing target rather than making a duplicate."
            ),
            "owner_messages": [{
                "message_id": "owner-1",
                "text": "Only make one file for the result.",
            }],
        })
        self.assertTrue(ContinuousToolAgent._task_requests_single_file_output(task))
        self.assertTrue(ContinuousToolAgent._task_requests_single_file_output(
            json.dumps({"owner_instruction": "Make exactly one file for the result."})
        ))
        self.assertTrue(ContinuousToolAgent._task_requests_single_file_output(
            json.dumps({"owner_instruction": "Only one project file; all other files are excluded."})
        ))
        self.assertTrue(ContinuousToolAgent._task_requests_single_file_output(
            json.dumps({"owner_instruction": "Make only one file for the result (other files excluded)."})
        ))
        self.assertFalse(ContinuousToolAgent._task_requests_single_file_output(
            json.dumps({"owner_instruction": "Improve the existing plugin."})
        ))

    def test_creative_deliverable_detection_does_not_hijack_coding_tasks(self):
        detect = ContinuousToolAgent._task_requests_single_creative_deliverable
        self.assertTrue(detect(json.dumps({
            "owner_instruction": "Write me a german story about two boys in school.",
        })))
        self.assertTrue(detect(json.dumps({
            "owner_instruction": "Write a short story about a magical tool.",
        })))
        self.assertFalse(detect(json.dumps({
            "owner_instruction": "Create a Python script that generates a story.",
        })))
        self.assertFalse(detect(json.dumps({
            "owner_instruction": "Build a small HTML game based on the story.",
        })))

    def test_action_schema_uses_canonical_required_fields_and_real_types(self):
        specs = tool_specs_from_action_fields(
            {
                "git_status": {"path"},
                "git_diff": {"path", "cached"},
                "git_branch": {"list", "name"},
                "git_add": {"files"},
            },
            required_fields={
                "git_status": set(),
                "git_diff": {"path"},
                "git_branch": set(),
                "git_add": {"files"},
            },
        )
        by_name = {item.name: item for item in specs}
        self.assertEqual(by_name["git_status"].parameters["required"], [])
        self.assertEqual(by_name["git_diff"].parameters["required"], ["path"])
        self.assertEqual(by_name["git_diff"].parameters["properties"]["cached"]["type"], "boolean")
        self.assertEqual(by_name["git_branch"].parameters["required"], [])
        self.assertEqual(by_name["git_branch"].parameters["properties"]["list"]["type"], "boolean")
        self.assertEqual(by_name["git_add"].parameters["properties"]["files"]["type"], "array")
        self.assertEqual(
            by_name["git_add"].parameters["properties"]["files"]["items"]["type"],
            "string",
        )

    def test_live_owner_message_is_injected_before_next_model_turn(self):
        requests = []
        acknowledged = []
        polled = [{"message_id": "phone-42", "conversation_id": "chat-1",
                   "type": "message", "text": "Correction: build a small village, not a town."}]

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            self.assertEqual(messages[-1]["role"], "user")
            payload = json.loads(messages[-1]["content"])
            self.assertEqual(payload["owner_messages"][0]["message_id"], "phone-42")
            self.assertIn("small village", payload["owner_messages"][0]["text"])
            return {"message": {"role": "assistant", "content": "Understood; I will build a small village."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda *args: None,
            poll_owner_messages=lambda: polled,
            acknowledge_owner_messages=lambda ids: acknowledged.extend(ids),
        )
        result = agent.run(system_prompt="s", task="Build the railway scene.")
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(requests), 1)
        self.assertEqual(acknowledged, [], "Injection must not mark the owner message processed before a reply is sent.")
        self.assertTrue(any(
            message.get("role") == "user" and "phone-42" in message.get("content", "")
            for message in result.messages
        ))

    def test_live_rail_builder_visibility_update_is_promoted_to_priority(self):
        requests = []
        owner_message = {
            "message_id": "rail-builder-missing",
            "conversation_id": "chat-1",
            "type": "message",
            "text": "I restarted Roblox Studio, but the Rail Builder plugin isn't shwoing anymore.",
        }

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            return {"message": {"role": "assistant", "content": "I will investigate Rail Builder visibility."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda *args: None,
            poll_owner_messages=lambda: [owner_message],
        )
        result = agent.run(system_prompt="s", task="Continue the active Roblox task.")

        self.assertEqual(result.status, "completed")
        injected = next(
            message for message in requests[0]
            if message.get("role") == "user" and "rail-builder-missing" in message.get("content", "")
        )
        payload = json.loads(injected["content"])
        self.assertIn("PRIORITY", payload["instruction"])
        self.assertIn("Pause Place1 modelling", payload["instruction"])
        self.assertIn("not KxkoBridge", payload["instruction"])

    def test_live_owner_message_poll_deduplicates_already_injected_ids(self):
        calls = []
        def transport(messages, tools, model):
            calls.append(copy.deepcopy(messages))
            return {"message": {"role": "assistant", "content": "Done."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda *args: None,
            poll_owner_messages=lambda: [
                {"message_id": "already-seen", "text": "Do not duplicate this."}
            ],
        )
        result = agent.run(
            system_prompt="s",
            task=json.dumps({"owner_messages": [{"message_id": "already-seen", "text": "Original."}]}),
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(calls[0]), 2)
        self.assertEqual(calls[0][-1]["role"], "user")
        self.assertNotIn("Do not duplicate", calls[0][-1]["content"])

    def test_duplicate_roblox_observation_reuses_cached_successful_result(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[ToolSpec("roblox_studio", "Roblox", {
                "type": "object",
                "properties": {"operation": {"type": "string"}},
            })],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
        )
        first_call = {
            "id": "status-1",
            "name": "roblox_studio",
            "arguments": {"operation": "status"},
        }
        first = agent._execute_one(first_call)[1]
        duplicate = agent._execute_one({**first_call, "id": "status-2"})[1]

        self.assertTrue(first["success"])
        self.assertTrue(duplicate["success"])
        self.assertTrue(duplicate["cached_observation"])
        self.assertTrue(duplicate["duplicate_suppressed"])
        self.assertFalse(agent.is_tool_failure(duplicate))
        self.assertEqual(len(executed), 1)

    def test_repeated_duplicate_roblox_observations_pause_the_agent(self):
        requests = []
        executed = []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            call_number = len(requests)
            return {"message": {
                "role": "assistant",
                "tool_calls": [{
                    "id": "status-" + str(call_number),
                    "function": {
                        "name": "roblox_studio",
                        "arguments": json.dumps({"operation": "status"}),
                    },
                }],
            }}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[ToolSpec("roblox_studio", "Roblox", {
                "type": "object",
                "properties": {"operation": {"type": "string"}},
            })],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True},
        )
        result = agent.run(system_prompt="s", task="inspect the Roblox connection")

        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "repeated_identical_tool_failure")
        self.assertEqual(len(executed), 1)
        self.assertEqual(result.tool_calls, 4)

    def test_duplicate_diary_write_is_suppressed_within_agent_run(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[ToolSpec("diary", "Save diary", {"type": "object"})],
            execute_tool=lambda name, args: executed.append((name, args)) or {"success": True, "saved": True},
        )
        call = {"id": "d1", "name": "diary", "arguments": {"content": "same entry"}}
        first = agent._execute_one(call)[1]
        second = agent._execute_one({**call, "id": "d2"})[1]
        self.assertEqual(len(executed), 1)
        self.assertTrue(first["saved"])
        self.assertTrue(second["duplicate_suppressed"])

    def test_distinct_scenery_batches_are_allowed_but_exact_duplicates_are_blocked(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[ToolSpec("roblox_studio", "Roblox", {"type": "object"})],
            execute_tool=lambda name, args: executed.append(dict(args)) or {
                "success": True, "created_groups": 1, "created_parts": 30
            },
        )
        first_call = {
            "id": "s1", "name": "roblox_studio",
            "arguments": {"operation": "scenery_batch", "groups": [{"name": "House01"}]},
        }
        second_call = {
            "id": "s2", "name": "roblox_studio",
            "arguments": {"operation": "scenery_batch", "groups": [{"name": "House02"}]},
        }
        first = agent._execute_one(first_call)[1]
        second = agent._execute_one(second_call)[1]
        duplicate = agent._execute_one({**first_call, "id": "s3"})[1]
        self.assertEqual(len(executed), 2)
        self.assertTrue(first["success"])
        self.assertTrue(second["success"])
        self.assertFalse(duplicate["success"])
        self.assertEqual(duplicate["error_type"], "duplicate_scenery_batch")

    def test_scenery_batch_guard_detects_stringified_nested_operation(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[ToolSpec("roblox_studio", "Roblox", {"type": "object"})],
            execute_tool=lambda name, args: executed.append(dict(args)) or {"success": True},
            max_scenery_batches=1,
        )
        first = agent._execute_one({
            "id": "wrapped-1", "name": "roblox_studio",
            "arguments": {"arguments": json.dumps({
                "operation": "scenery_batch",
                "groups": [{"name": "House01", "parts": []}],
            })},
        })[1]
        blocked = agent._execute_one({
            "id": "wrapped-2", "name": "roblox_studio",
            "arguments": {"arguments": json.dumps({
                "operation": "scenery_batch",
                "groups": [{"name": "House02", "parts": []}],
            })},
        })[1]
        self.assertEqual(len(executed), 1)
        self.assertTrue(first["success"])
        self.assertEqual(blocked["error_type"], "scenery_batch_limit")

    def test_resumed_task_restores_scenery_batch_budget(self):
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[ToolSpec("roblox_studio", "Roblox", {"type": "object"})],
            execute_tool=lambda *args: {"success": True},
            max_scenery_batches=1,
        )
        arguments = {"operation": "scenery_batch", "groups": [{"name": "House01"}]}
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "batch-1",
                "type": "function",
                "function": {"name": "roblox_studio", "arguments": json.dumps(arguments)},
            }]},
            {"role": "tool", "tool_call_id": "batch-1", "name": "roblox_studio",
             "content": json.dumps({"success": True, "created_groups": 1, "created_parts": 30})},
        ]
        agent._restore_scenery_batch_state(messages)
        blocked = agent._execute_one({
            "id": "batch-2", "name": "roblox_studio",
            "arguments": {"operation": "scenery_batch", "groups": [{"name": "House02"}]},
        })[1]
        self.assertEqual(agent._scenery_batch_count, 1)
        self.assertEqual(blocked["error_type"], "scenery_batch_limit")

    def test_owner_message_arriving_between_tool_calls_defers_remaining_actions(self):
        requests = []
        executed = []
        poll_count = {"value": 0}
        incoming = {"message_id": "during-cycle-1", "conversation_id": "chat-1",
                    "type": "message", "text": "Stop building fences; prioritise the houses."}

        def poll():
            poll_count["value"] += 1
            return [incoming] if poll_count["value"] == 4 else []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if len(requests) == 1:
                return {"message": {"role": "assistant", "tool_calls": [
                    {"id": "t1", "type": "function", "function": {"name": "step", "arguments": "{}"}},
                    {"id": "t2", "type": "function", "function": {"name": "step", "arguments": "{}"}},
                ]}}
            return {"message": {"role": "assistant", "content": "I will prioritise the houses."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[ToolSpec("step", "Step", {"type": "object"}, parallel_safe=False)],
            execute_tool=lambda name, args: executed.append("step") or {"success": True},
            poll_owner_messages=poll,
            owner_poll_interval_seconds=15.0,
        )
        result = agent.run(system_prompt="rules", task="Build the village.")
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(executed), 1)
        self.assertTrue(any("during-cycle-1" in str(message.get("content")) for message in result.messages))
        deferred = [message for message in result.messages if message.get("role") == "tool" and "deferred" in str(message.get("content"))]
        self.assertGreaterEqual(len(deferred), 1)

    def test_roblox_observations_collapse_nested_path_aliases(self):
        executed = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[ToolSpec("roblox_studio", "Roblox", {"type": "object"})],
            execute_tool=lambda name, args: executed.append(dict(args)) or {"success": True},
        )
        first = agent._execute_one({
            "id": "x1", "name": "roblox_studio",
            "arguments": {"operation": "explorer", "arguments": {"path": "game.Workspace.Kxko_Scenery"}},
        })[1]
        second = agent._execute_one({
            "id": "x2", "name": "roblox_studio",
            "arguments": {"operation": "explorer", "arguments": {"root_path": "game.Workspace.Kxko_Scenery", "max_depth": 4}},
        })[1]
        self.assertEqual(len(executed), 1)
        self.assertTrue(first["success"])
        self.assertTrue(second["duplicate_suppressed"])

    def test_owner_message_received_while_tool_is_running_is_buffered(self):
        poll_count = {"value": 0}
        incoming = {"message_id": "during-tool-1", "conversation_id": "chat-1",
                    "type": "message", "text": "Stop the current plan and prioritise the houses."}

        def poll():
            poll_count["value"] += 1
            return [incoming] if poll_count["value"] >= 2 else []

        def execute(name, args):
            time.sleep(0.12)
            return {"success": True}

        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[ToolSpec("step", "Step", {"type": "object"})],
            execute_tool=execute,
            poll_owner_messages=poll,
            owner_poll_interval_seconds=0.02,
        )
        call = {"id": "long-tool", "name": "step", "arguments": {}}
        executed_call, result = agent._execute_one_with_owner_poll(call)
        self.assertEqual(executed_call["id"], "long-tool")
        self.assertTrue(result["success"])
        self.assertTrue(agent._has_unseen_buffered_owner_messages([]))

    def test_project_actions_are_deferred_until_owner_reply_is_delivered(self):
        requests = []
        executed = []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if len(requests) == 1:
                return {"message": {"role": "assistant", "tool_calls": [
                    {"id": "early-step", "type": "function",
                     "function": {"name": "step", "arguments": "{}"}},
                ]}}
            if len(requests) == 2:
                return {"message": {"role": "assistant", "tool_calls": [
                    {"id": "reply-first", "type": "function", "function": {
                        "name": "phone_reply",
                        "arguments": json.dumps({
                            "conversation_id": "chat-1",
                            "message_ids": ["owner-1"],
                            "body": "Understood. I will prioritise the houses and stop adding fence fragments.",
                        }),
                    }},
                    {"id": "after-reply", "type": "function",
                     "function": {"name": "step", "arguments": "{}"}},
                ]}}
            return {"message": {"role": "assistant", "content": "The owner's correction has been applied."}}

        def execute(name, args):
            executed.append(name)
            if name == "phone_reply":
                return {"success": True, "delivered": True,
                        "message_ids_processed": args["message_ids"]}
            return {"success": True}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[
                ToolSpec("phone_reply", "Reply to owner", {"type": "object"}),
                ToolSpec("step", "Project action", {"type": "object"}),
            ],
            execute_tool=execute,
        )
        task = json.dumps({
            "owner_messages": [{
                "message_id": "owner-1",
                "conversation_id": "chat-1",
                "text": "Stop building fence fragments and prioritise the houses.",
            }],
        })
        result = agent.run(system_prompt="rules", task=task)
        self.assertEqual(result.status, "completed")
        self.assertEqual(executed, ["phone_reply", "step"])
        self.assertTrue(any(
            "owner_reply_required" in str(message.get("content"))
            for message in result.messages
        ))

    def test_owner_task_replacement_during_provider_call_cancels_before_tool_execution(self):
        requests = []
        executed = []
        stop_event = threading.Event()
        incoming = {
            "message_id": "replacement-during-provider-1",
            "conversation_id": "chat-1",
            "type": "desktop_task",
            "text": "No, I mean build the BR648 in Blender.",
        }
        poll_count = {"value": 0}

        def poll():
            poll_count["value"] += 1
            if poll_count["value"] >= 2:
                stop_event.set()
                return [incoming]
            return []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            time.sleep(0.4)
            return {"message": {"role": "assistant", "tool_calls": [
                {"id": "stale-tool-call", "type": "function",
                 "function": {"name": "step", "arguments": "{}"}},
            ]}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[ToolSpec("step", "Step", {"type": "object"}, parallel_safe=False)],
            execute_tool=lambda name, args: executed.append(name) or {"success": True},
            should_stop=stop_event.is_set,
            stop_reason=lambda: "owner_task_replaced",
            poll_owner_messages=poll,
            owner_poll_interval_seconds=0.25,
        )
        result = agent.run(system_prompt="rules", task="Continue the previous project.")

        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.reason, "owner_task_replaced")
        self.assertEqual(executed, [])
        self.assertTrue(any(
            "replacement-during-provider-1" in str(message.get("content"))
            for message in result.messages
        ))

    def test_owner_message_received_during_provider_call_defers_its_tool_calls(self):
        requests = []
        executed = []
        incoming = {"message_id": "during-provider-1", "conversation_id": "chat-1",
                    "type": "message", "text": "Pause the current plan and work on the houses."}
        poll_count = {"value": 0}

        def poll():
            poll_count["value"] += 1
            return [incoming] if poll_count["value"] >= 2 else []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if len(requests) == 1:
                time.sleep(0.4)
                return {"message": {"role": "assistant", "tool_calls": [
                    {"id": "provider-tool-1", "type": "function",
                     "function": {"name": "step", "arguments": "{}"}},
                ]}}
            return {"message": {"role": "assistant", "content": "I will work on the houses."}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[ToolSpec("step", "Step", {"type": "object"}, parallel_safe=False)],
            execute_tool=lambda name, args: executed.append(name) or {"success": True},
            poll_owner_messages=poll,
            owner_poll_interval_seconds=0.25,
        )
        result = agent.run(system_prompt="rules", task="Build the village.")
        self.assertEqual(result.status, "completed")
        self.assertEqual(executed, [])
        self.assertTrue(any("during-provider-1" in str(message.get("content")) for message in result.messages))

    def test_duplicate_roblox_observation_is_cached_and_invalidated_after_edit(self):
        executed = []
        def execute(name, args):
            executed.append(dict(args))
            if args["operation"] == "explorer":
                return {"success": True, "tree_version": len(executed)}
            return {"success": True}
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "done"}},
            tools=[ToolSpec("roblox_studio", "Roblox", {"type": "object"})],
            execute_tool=execute,
        )
        explorer = {"id": "e1", "name": "roblox_studio", "arguments": {"operation": "explorer"}}
        first = agent._execute_one(explorer)[1]
        cached = agent._execute_one({**explorer, "id": "e2"})[1]
        self.assertEqual(len(executed), 1)
        self.assertTrue(cached["duplicate_suppressed"])
        agent._execute_one({"id": "w1", "name": "roblox_studio",
                            "arguments": {"operation": "create_instance"}})
        refreshed = agent._execute_one({**explorer, "id": "e3"})[1]
        self.assertEqual(len(executed), 3)
        self.assertNotIn("duplicate_suppressed", refreshed)

if __name__ == "__main__":
    unittest.main()


class ReadOnlyProgressResumeTests(unittest.TestCase):
    def make_agent(self):
        return ContinuousToolAgent(
            transport=lambda messages, tools: {"role": "assistant", "content": "done"},
            tools=[tool("read_file"), tool("write_file")],
            execute_tool=lambda name, arguments: {"success": True, "content": "source"},
            max_turns=2,
        )

    def test_restores_consecutive_successful_reads_from_transcript(self):
        agent = self.make_agent()
        messages = []
        for index in range(4):
            call_id = f"read-{index}"
            messages.extend([
                {
                    "role": "assistant",
                    "tool_calls": [{
                        "id": call_id,
                        "function": {"name": "read_file", "arguments": json.dumps({"path": f"file-{index}.lua"})},
                    }],
                },
                {"role": "tool", "tool_call_id": call_id, "content": json.dumps({"success": True, "content": "source"})},
            ])
        agent._restore_read_only_observation_streak(messages)
        self.assertEqual(agent._read_only_observation_streak, 4)

    def test_mutation_resets_restored_observation_streak(self):
        agent = self.make_agent()
        messages = [
            {"role": "assistant", "tool_calls": [
                {"id": "r1", "function": {"name": "read_file", "arguments": '{"path":"a"}'}},
            ]},
            {"role": "tool", "tool_call_id": "r1", "content": '{"success":true,"content":"a"}'},
            {"role": "assistant", "tool_calls": [
                {"id": "w1", "function": {"name": "write_file", "arguments": '{"path":"b","content":"x"}'}},
            ]},
            {"role": "tool", "tool_call_id": "w1", "content": '{"success":true}'},
            {"role": "assistant", "tool_calls": [
                {"id": "r2", "function": {"name": "read_file", "arguments": '{"path":"c"}'}},
            ]},
            {"role": "tool", "tool_call_id": "r2", "content": '{"success":true,"content":"c"}'},
        ]
        agent._restore_read_only_observation_streak(messages)
        self.assertEqual(agent._read_only_observation_streak, 1)

    def test_failed_reads_do_not_increment_observation_streak(self):
        agent = self.make_agent()
        messages = [
            {"role": "assistant", "tool_calls": [
                {"id": "r1", "function": {"name": "read_file", "arguments": '{"path":"missing"}'}},
            ]},
            {"role": "tool", "tool_call_id": "r1", "content": '{"success":false,"error":"not found"}'},
        ]
        agent._restore_read_only_observation_streak(messages)
        self.assertEqual(agent._read_only_observation_streak, 0)

class TaskMemoryTests(unittest.TestCase):
    def make_agent(self, execute_tool=None, transport=None):
        return ContinuousToolAgent(
            transport=transport or (lambda *args: {"message": {"role": "assistant", "content": "Done."}}),
            tools=[tool("roblox_studio")],
            execute_tool=execute_tool or (lambda name, args: {"success": True}),
        )

    def test_successful_result_is_recorded_and_injected_into_system_prompt(self):
        agent = self.make_agent(
            execute_tool=lambda name, args: {
                "success": True,
                "message": "Created 3 houses",
                "created": [{"name": "House1"}, {"name": "House2"}],
            }
        )
        agent._execute_one({
            "id": "batch-1",
            "name": "roblox_studio",
            "arguments": {"operation": "scenery_batch"},
        })
        self.assertTrue(any("Created 3 houses" in fact for fact in agent._task_memory))
        messages = [
            {"role": "system", "content": "base prompt"},
            {"role": "user", "content": "build"},
        ]
        agent._sync_task_memory_prompt(messages)
        # The cached system prefix stays byte-identical; memory lives in a short
        # tail system message so provider prompt caching is not invalidated.
        self.assertEqual(messages[0]["content"], "base prompt")
        self.assertIn("KXKO TASK MEMORY START", messages[-1]["content"])
        self.assertIn("Created 3 houses", messages[-1]["content"])
        # A second sync replaces the block instead of duplicating it.
        agent._sync_task_memory_prompt(messages)
        memory_message = messages[-1]
        self.assertEqual(memory_message["content"].count("KXKO TASK MEMORY START"), 1)
        self.assertEqual(
            sum(
                1 for item in messages
                if item.get("role") == "system"
                and item.get("content", "").startswith(agent._TASK_MEMORY_START)
            ),
            1,
        )

    def test_failure_is_remembered_so_it_is_not_retried(self):
        agent = self.make_agent(
            execute_tool=lambda name, args: {
                "success": False,
                "error_type": "unsupported_operation",
                "error": "execute is not supported",
            }
        )
        agent._execute_one({
            "id": "bad-1",
            "name": "roblox_studio",
            "arguments": {"operation": "execute"},
        })
        joined = " ".join(agent._task_memory)
        self.assertIn("unsupported_operation", joined)
        self.assertIn("execute is not supported", joined)

    def test_resumed_memory_survives_into_the_first_model_request(self):
        seen = []

        def transport(messages, tools, model):
            seen.append(
                "\n".join(str(message.get("content") or "") for message in messages)
            )
            return {"message": {"role": "assistant", "content": "Done."}}

        agent = self.make_agent(transport=transport)
        result = agent.run(
            system_prompt="base prompt",
            task="continue",
            resume_messages=[
                {"role": "system", "content": "base prompt"},
                {"role": "user", "content": "continue"},
            ],
            resume_task_memory=["Already built the town centre at game.Workspace.Town"],
        )
        self.assertEqual(result.status, "completed")
        self.assertIn("Already built the town centre", seen[0])

    def test_checkpoint_contains_task_memory(self):
        checkpoints = []
        agent = ContinuousToolAgent(
            transport=lambda *args: {"message": {"role": "assistant", "content": "Done."}},
            tools=[],
            execute_tool=lambda *args: None,
            checkpoint=checkpoints.append,
        )
        agent._remember_task_fact("Built the station")
        agent._checkpoint(
            task_id="task-1",
            messages=[{"role": "system", "content": "s"}],
            model="m",
            turns=1,
            tool_calls=0,
            status="active",
        )
        self.assertEqual(checkpoints[-1]["task_memory"], ["Built the station"])


class DesktopOwnerReplyGateTests(unittest.TestCase):
    def make_agent(self, transport, execute_tool, owner_message_pending=None):
        return ContinuousToolAgent(
            transport=transport,
            tools=[tool("phone_reply"), tool("step")],
            execute_tool=execute_tool,
            owner_message_pending=owner_message_pending,
        )

    def test_desktop_owner_message_does_not_block_project_tools_or_completion(self):
        requests = []
        executed = []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
            if len(requests) == 1:
                return {"message": {"role": "assistant", "tool_calls": [{
                    "id": "desktop-step",
                    "type": "function",
                    "function": {"name": "step", "arguments": "{}"},
                }]}}
            return {"message": {"role": "assistant", "content": "The project step is complete."}}

        agent = self.make_agent(
            transport,
            lambda name, args: executed.append(name) or {"success": True},
            owner_message_pending=lambda message_id: True,
        )
        task = json.dumps({"owner_messages": [{
            "message_id": "desktop-owner-1",
            "conversation_id": "desktop-chat-1",
            "type": "desktop_task",
            "text": "Inspect and improve the Vectron project.",
        }]})
        result = agent.run(system_prompt="rules", task=task)

        self.assertEqual(result.status, "completed")
        self.assertEqual(executed, ["step"])
        self.assertEqual(result.content, "The project step is complete.")

    def test_phone_owner_message_still_requires_a_confirmed_reply(self):
        agent = self.make_agent(
            lambda *args: {"message": {"role": "assistant", "content": "continue"}},
            lambda name, args: {"success": True},
            owner_message_pending=lambda message_id: True,
        )
        task = json.dumps({"owner_messages": [{
            "message_id": "phone-owner-1",
            "conversation_id": "phone-chat-1",
            "type": "message",
            "text": "Please continue the project.",
        }]})
        pending = agent._unreplied_owner_messages([
            {"role": "user", "content": task},
        ])
        self.assertEqual([row["message_id"] for row in pending], ["phone-owner-1"])
