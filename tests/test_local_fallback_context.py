import json
import unittest
from unittest.mock import patch

from kxko_runtime.agent_gateway import SupabaseToolTransport

from tests.test_agent_gateway import FakeResponse


class LocalFallbackContextTests(unittest.TestCase):
    def _client(self):
        return SupabaseToolTransport(
            url="https://gateway.invalid/agent-v2",
            fallback_url="https://gateway.invalid/ai-assist",
            agent_secret="secret",
            local_url="http://local.invalid",
            local_model="qwen3:1.7b",
        )

    def test_local_fallback_keeps_task_memory_and_successful_observation(self):
        owner_task = {
            "owner_instruction": "CURRENT TASK: continue the active owner goal.",
            "owner_messages": [],
            "current_goal": "I want you to continue modeling on the ICMm3 in blender and make it better.",
            "current_context": {
                "active_and_previous_goals": [{"id": 88, "description": "ICMm3", "status": "active"}],
                "preferred_blender_file": "",
                "recent_actions": [
                    json.dumps({
                        "arguments": "{\"path\":\"game.ServerScriptService.RailwayCharacterScale\"}",
                        "operation": "read_script",
                        "type": "roblox_studio",
                    })
                ],
            },
        }
        messages = [
            {"role": "system", "content": "SYSTEM RULES " + ("x" * 16000)},
            {"role": "user", "content": json.dumps(owner_task)},
            {"role": "system", "content": (
                "<!-- KXKO TASK MEMORY START -->\nTASK MEMORY\n"
                "- Existing projects include Train Station (blender\\scene_74e4\\scene.blend)."
            )},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_projects",
                    "type": "function",
                    "function": {"name": "list_blender_projects", "arguments": "{}"},
                }],
            },
            {
                "role": "tool",
                "tool_call_id": "call_projects",
                "name": "list_blender_projects",
                "content": json.dumps([{
                    "project_id": "scene_74e4",
                    "name": "Train Station",
                    "blend_file": "blender\\scene_74e4\\scene.blend",
                }]),
            },
        ]
        for _ in range(4):
            messages.extend([
                {"role": "assistant", "content": ""},
                {"role": "system", "content": "The host-side completion check did not verify the requested outcome."},
            ])
        messages.extend([
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_bad",
                    "type": "function",
                    "function": {
                        "name": "inspect_blender_file",
                        "arguments": "{\"path\":\"game.ServerScriptService.RailwayCharacterScale\"}",
                    },
                }],
            },
            {
                "role": "tool",
                "tool_call_id": "call_bad",
                "name": "inspect_blender_file",
                "content": json.dumps({
                    "success": False,
                    "error": "ValueError: Only existing .blend files can be inspected or updated.",
                }),
            },
        ])
        tools = [{
            "type": "function",
            "function": {
                "name": "inspect_blender_file",
                "description": "Inspect a .blend file.",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        }]
        response = {"model": "qwen3:1.7b", "message": {"role": "assistant", "content": "{}"}}
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ) as send:
            result = self._client()._local_ollama_decision(messages, tools)

        sent = json.loads(send.call_args.args[0].data.decode("utf-8"))
        joined = json.dumps(sent["messages"], ensure_ascii=False)
        self.assertEqual(result["provider"], "ollama_local")
        self.assertEqual(sent["options"]["num_ctx"], 8192)
        self.assertIn("ICMm3", joined)
        self.assertIn("TASK MEMORY", joined)
        self.assertIn("Train Station", joined)
        self.assertIn("blender\\\\scene_74e4\\\\scene.blend", joined)
        self.assertNotIn("host-side completion check did not verify", joined)
        self.assertNotIn("recent_actions", sent["messages"][1]["content"])
        self.assertNotIn("RailwayCharacterScale", sent["messages"][1]["content"])
        for message in sent["messages"]:
            if message.get("role") == "assistant":
                self.assertTrue(message.get("tool_calls") or message.get("content"))

    def test_blender_local_fallback_keeps_self_repair_and_custom_tools(self):
        messages = [
            {"role": "system", "content": "SYSTEM RULES"},
            {"role": "user", "content": "Continue modelling the Siemens Vectron in Blender."},
        ]
        names = [
            "browser_search", "create_tool", "list_custom_tools",
            "delete_custom_tool", "self_edit_source", "custom_mesh_audit",
            "custom_html_game_audit", "custom_roblox_scenery_builder",
            "custom_timer_audit", "custom_custom_fn_extract", "custom_py_compile_check",
            "phone_reply", "roblox_studio",
        ]
        tools = [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": "Test tool",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                        "additionalProperties": False,
                    },
                },
            }
            for name in names
        ]
        response = FakeResponse({
            "model": "qwen3:1.7b",
            "message": {
                "role": "assistant",
                "content": json.dumps({"kind": "final", "content": "Continuing."}),
            },
        })
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=response,
        ) as send:
            result = self._client()._local_ollama_decision(messages, tools)

        payload = json.loads(send.call_args.args[0].data.decode("utf-8"))
        sent_names = {item["function"]["name"] for item in payload["tools"]}
        self.assertTrue({
            "browser_search", "create_tool", "list_custom_tools",
            "delete_custom_tool", "self_edit_source", "custom_mesh_audit",
        }.issubset(sent_names))
        self.assertNotIn("phone_reply", sent_names)
        self.assertNotIn("roblox_studio", sent_names)
        self.assertNotIn("custom_html_game_audit", sent_names)
        self.assertNotIn("custom_roblox_scenery_builder", sent_names)
        self.assertNotIn("custom_timer_audit", sent_names)
        self.assertIn("custom_custom_fn_extract", sent_names)
        self.assertIn("custom_py_compile_check", sent_names)
        guidance = "\n".join(
            item.get("content", "") for item in payload["messages"]
            if item.get("role") == "system"
        )
        self.assertIn("never search vague terms", guidance)
        self.assertIn("create_tool", guidance)
        self.assertIn("self_edit_source", guidance)
        self.assertEqual(result["message"]["content"], "Continuing.")

    def test_hosted_fallback_compacts_large_catalogue_and_keeps_tools_and_evidence(self):
        messages = [
            {"role": "system", "content": "SYSTEM RULES " + ("r" * 18000)},
            {"role": "user", "content": "OWNER TASK: improve the ICMm3 model in the existing Train Station file."},
            {"role": "system", "content": "<!-- KXKO TASK MEMORY START -->\nTASK MEMORY\n- Train Station -> blender\\scene_74e4\\scene.blend"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_projects",
                    "type": "function",
                    "function": {"name": "list_blender_projects", "arguments": "{}"},
                }],
            },
            {
                "role": "tool",
                "tool_call_id": "call_projects",
                "name": "list_blender_projects",
                "content": json.dumps([{
                    "name": "Train Station",
                    "blend_file": "blender\\scene_74e4\\scene.blend",
                }]),
            },
        ]
        for index in range(20):
            messages.extend([
                {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_old_" + str(index),
                    "type": "function",
                    "function": {"name": "inspect_blender_file", "arguments": "{\"path\":\"bad\"}"},
                }]},
                {"role": "tool", "tool_call_id": "call_old_" + str(index),
                 "name": "inspect_blender_file", "content": "x" * 4000},
            ])
            if index % 4 == 0:
                messages.append({
                    "role": "system",
                    "content": "The host-side completion check did not verify the requested outcome.",
                })
        tools = []
        for index in range(70):
            tools.append({
                "type": "function",
                "function": {
                    "name": "tool_" + str(index),
                    "description": "Long description " + ("d" * 500),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "p" + str(prop): {
                                "type": "string",
                                "description": "Property description " + ("p" * 300),
                            }
                            for prop in range(30)
                        },
                        "required": ["p0"],
                    },
                },
            })
        rendered = SupabaseToolTransport._compact_fallback_context(
            messages, tools, "primary gateway HTTP 502: " + ("e" * 2000)
        )
        self.assertLessEqual(len(rendered), 32000)
        payload = json.loads(rendered)
        names = [item["function"]["name"] for item in payload["available_tools"]]
        self.assertEqual(len(names), 70)
        self.assertIn("OWNER TASK", payload["conversation"][1]["content"])
        conversation = json.dumps(payload["conversation"], ensure_ascii=False)
        self.assertIn("TASK MEMORY", conversation)
        self.assertIn("Train Station", conversation)
        self.assertNotIn("host-side completion check did not verify", conversation)
        self.assertNotIn("Property description", rendered)


if __name__ == "__main__":
    unittest.main()
