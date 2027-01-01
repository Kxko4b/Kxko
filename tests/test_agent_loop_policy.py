import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kxko_runtime.agent import ContinuousToolAgent, ToolSpec  # noqa: E402


def _call(call_id, name, arguments):
    return {
        "message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }],
        },
        "model": "test-model",
        "finish_reason": "tool_calls",
    }


def _final(text="done"):
    return {
        "message": {"role": "assistant", "content": text},
        "model": "test-model",
        "finish_reason": "stop",
    }


def _spec(name):
    return ToolSpec(name=name, description=name, parameters={"type": "object", "properties": {}})


class AgentLoopPolicyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.lessons = str(Path(self._tmp.name) / "lessons.jsonl")

    def _agent(self, transport, execute, tools, **kwargs):
        return ContinuousToolAgent(
            transport=transport,
            tools=[_spec(name) for name in tools],
            execute_tool=execute,
            learning_memory_path=self.lessons,
            **kwargs,
        )

    def test_alternating_file_read_and_edit_tools_are_not_diverted(self):
        executed = []
        agent = self._agent(
            lambda messages, tools, model: _final(),
            lambda name, arguments: executed.append((name, arguments)) or {"success": True},
            ["read_file", "edit_file"],
        )
        operations = [
            ("read_file", {"path": "plugin.lua"}),
            ("edit_file", {"path": "plugin.lua", "content": "first complete revision"}),
            ("read_file", {"path": "plugin.lua"}),
            ("edit_file", {"path": "plugin.lua", "content": "second complete revision"}),
        ]
        for index, (name, arguments) in enumerate(operations):
            _, result = agent._execute_one({
                "id": f"file-step-{index}",
                "name": name,
                "arguments": arguments,
            })
            self.assertTrue(result["success"], msg=f"{name} was unexpectedly blocked: {result}")
        self.assertEqual([name for name, _ in executed], [
            "read_file", "edit_file", "read_file", "edit_file",
        ])

    def test_repeated_read_only_inspection_is_not_blocked_as_duplicate_mutation(self):
        executed = []
        agent = self._agent(
            lambda messages, tools, model: _final(),
            lambda name, arguments: executed.append((name, arguments)) or {"success": True},
            ["inspect_blender_file"],
        )
        agent._task_requires_concrete_action = True
        for index in range(5):
            _, result = agent._execute_one({
                "id": f"same-inspection-{index}",
                "name": "inspect_blender_file",
                "arguments": {"path": "blender/scene_f0c765308065/scene.blend"},
            })
            self.assertTrue(result["success"], msg=f"inspection {index} was blocked: {result}")
        self.assertEqual(len(executed), 5)
    def test_concrete_work_can_inspect_multiple_files_before_editing(self):
        executed = []
        agent = self._agent(
            lambda messages, tools, model: _final(),
            lambda name, arguments: executed.append((name, arguments)) or {"success": True},
            ["read_file"],
        )
        agent._task_requires_concrete_action = True
        for index in range(8):
            _, result = agent._execute_one({
                "id": f"inspect-{index}",
                "name": "read_file",
                "arguments": {"path": f"source-{index}.lua"},
            })
            self.assertTrue(result["success"], msg=f"inspection {index} was blocked: {result}")
        self.assertEqual(len(executed), 8)

    def test_stale_failure_counts_do_not_repause_a_resumed_task(self):
        script = iter([_call("c1", "ok_tool", {}), _final()])
        agent = self._agent(
            lambda messages, tools, model: next(script),
            lambda name, arguments: {"success": True},
            ["ok_tool"],
        )
        result = agent.run(
            system_prompt="system",
            task="task",
            resume_failure_counts={"old-exhausted-signature": 5},
        )
        self.assertEqual(result.status, "completed")

    def test_identical_failure_does_not_pause_active_cycle(self):
        script = iter([_call("c1", "bad_tool", {"id": 1}), _call("c2", "bad_tool", {"id": 1}), _final()])
        agent = self._agent(
            lambda messages, tools, model: next(script),
            lambda name, arguments: {"success": False, "error": "nope"},
            ["bad_tool"],
        )
        result = agent.run(system_prompt="system", task="task")
        self.assertEqual(result.status, "completed")
        self.assertIsNone(result.reason)
        self.assertTrue(any(
            "REPEATED TOOL FAILURE GUARD" in message.get("content", "")
            for message in result.messages
        ))

    def test_same_error_with_changing_arguments_warns_and_continues_cycle(self):
        counter = {"n": 0}

        def transport(messages, tools, model):
            counter["n"] += 1
            if counter["n"] > 20:
                return _final()
            return _call("c" + str(counter["n"]), "flaky", {"id": counter["n"]})

        agent = self._agent(
            transport,
            lambda name, arguments: {"success": False, "error": "goal " + str(arguments["id"]) + " not found"},
            ["flaky"],
        )
        result = agent.run(system_prompt="system", task="task")
        self.assertEqual(result.status, "completed")
        self.assertIsNone(result.reason)
        self.assertEqual(counter["n"], 21)

        tool_messages = [json.loads(m["content"]) for m in result.messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 20)
        warned = [i for i, m in enumerate(tool_messages) if "kxko_loop_warning" in m]
        self.assertEqual(warned[0], ContinuousToolAgent._FAMILY_WARNING_AT - 1)
        self.assertTrue(any(
            "REPEATED TOOL FAILURE GUARD" in message.get("content", "")
            for message in result.messages
        ))

    def test_different_errors_do_not_form_a_family(self):
        counter = {"n": 0}

        def transport(messages, tools, model):
            counter["n"] += 1
            if counter["n"] > 8:
                return _final()
            return _call("c" + str(counter["n"]), "flaky", {"id": counter["n"]})

        agent = self._agent(
            transport,
            lambda name, arguments: {"success": False, "error": "reason-" + "x" * arguments["id"]},
            ["flaky"],
        )
        result = agent.run(system_prompt="system", task="task")
        self.assertEqual(result.status, "completed")


    def test_wrapped_workspace_search_counts_as_read_only_and_blocks_after_four(self):
        calls = []
        agent = self._agent(
            lambda messages, tools, model: _final(),
            lambda name, arguments: calls.append((name, arguments)) or {"success": True},
            ["invoke_capability"],
        )
        for index in range(4):
            call = {
                "id": f"search-{index}",
                "name": "invoke_capability",
                "arguments": {
                    "name": "workspace.search_text",
                    "arguments": {"query": f"term-{index}", "extensions": [".lua"]},
                },
            }
            _, result = agent._execute_one(call)
            self.assertTrue(result["success"])
        blocked_call = {
            "id": "search-blocked",
            "name": "invoke_capability",
            "arguments": {
                "name": "workspace.search_text",
                "arguments": {"query": "another-term", "extensions": [".lua"]},
            },
        }
        _, blocked = agent._execute_one(blocked_call)
        self.assertEqual(blocked["error_type"], "read_only_no_progress_loop")
        self.assertEqual(len(calls), 4)

    def test_restored_wrapped_capability_observations_preserve_streak(self):
        messages = []
        for index in range(5):
            call_id = f"nested-{index}"
            messages.append({
                "role": "assistant",
                "tool_calls": [{
                    "id": call_id,
                    "function": {
                        "name": "invoke_capability",
                        "arguments": json.dumps({
                            "name": "workspace.search_text",
                            "arguments": {"query": f"query-{index}"},
                        }),
                    },
                }],
            })
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps({"success": True, "scanned_files": 0, "matches": []}),
            })
        agent = self._agent(
            lambda messages, tools, model: _final(),
            lambda name, arguments: {"success": True},
            ["invoke_capability"],
        )
        agent._restore_read_only_observation_streak(messages)
        self.assertEqual(agent._read_only_observation_streak, 4)

if __name__ == "__main__":
    unittest.main()
