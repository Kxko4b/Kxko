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

    def test_repeated_successful_calls_pause_the_agent(self):
        requests = []
        executed = []

        def transport(messages, tools, model):
            requests.append(copy.deepcopy(messages))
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

        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "repeated_identical_tool_failure")
        self.assertEqual(result.tool_calls, 4)
        self.assertEqual(len(executed), 2)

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
