import json
import unittest
from unittest.mock import patch

from kxko_runtime.agent_gateway import SupabaseToolTransport


class FakeResponse:
    status = 200

    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.value).encode("utf-8")

    def __iter__(self):
        # Ollama's streaming endpoint yields newline-delimited JSON chunks.
        # Keep the fake response compatible with both streaming and non-streaming tests.
        yield (json.dumps(self.value) + "\n").encode("utf-8")


class ToolGatewayClientTests(unittest.TestCase):
    def test_disabled_phone_tools_are_never_advertised_to_desktop_models(self):
        response = {
            "model": "test-model",
            "message": {"role": "assistant", "content": "Ready."},
        }
        tools = [
            {"type": "function", "function": {"name": "phone_reply", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "browser_search", "parameters": {"type": "object"}}},
        ]
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2", agent_secret="secret",
            )
            client([
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "old-phone-call",
                        "type": "function",
                        "function": {"name": "phone_reply", "arguments": "{}"},
                    }],
                },
                {"role": "tool", "tool_call_id": "old-phone-call", "content": "phone reply failed"},
                {"role": "user", "content": "Search the web for a reference."},
            ], tools)
        sent = json.loads(send.call_args.args[0].data.decode("utf-8"))
        names = [item["function"]["name"] for item in sent["tools"]]
        self.assertEqual(names, ["browser_search"])
        self.assertEqual(sent["messages"], [
            {"role": "user", "content": "Search the web for a reference."}
        ])
    def test_sends_same_conversation_native_tools_and_model(self):
        response = {
            "model": "qwen/model:free",
            "message": {"role": "assistant", "content": None, "tool_calls": []},
        }
        with patch("kxko_runtime.agent_gateway.urllib.request.urlopen", return_value=FakeResponse(response)) as open_url:
            client = SupabaseToolTransport(
                url="https://example.invalid/agent",
                agent_secret="test-secret",
                model="openrouter/free",
                profile="engineering",
            )
            result = client(
                [{"role": "user", "content": "build"}],
                [{"type": "function", "function": {"name": "build", "parameters": {"type": "object"}}}],
                "qwen/model:free",
            )
        self.assertEqual(result["message"]["role"], "assistant")
        request = open_url.call_args.args[0]
        self.assertEqual(request.get_header("X-kxko-agent-key"), "test-secret")
        sent = json.loads(request.data.decode("utf-8"))
        self.assertEqual(sent["messages"][0]["content"], "build")
        self.assertEqual(sent["tools"][0]["function"]["name"], "build")
        self.assertEqual(sent["model"], "qwen/model:free")
        self.assertTrue(sent["parallel_tool_calls"])
        self.assertEqual(sent["profile"], "engineering")
        self.assertTrue(sent["prompt_cache"])
        self.assertEqual(len(sent["prompt_cache_key"]), 40)

    def test_prompt_cache_key_is_stable_for_the_same_prefix(self):
        response = {
            "model": "qwen/model:free",
            "message": {"role": "assistant", "content": None, "tool_calls": []},
        }
        messages = [
            {"role": "system", "content": "stable system prompt"},
            {"role": "user", "content": "build"},
        ]
        tools = [{"type": "function", "function": {"name": "build", "parameters": {"type": "object"}}}]
        keys = []
        with patch("kxko_runtime.agent_gateway.urllib.request.urlopen", return_value=FakeResponse(response)) as open_url:
            client = SupabaseToolTransport(
                url="https://example.invalid/agent",
                agent_secret="test-secret",
            )
            client(messages, tools)
            client(messages, tools)
        for call in open_url.call_args_list:
            sent = json.loads(call.args[0].data.decode("utf-8"))
            keys.append(sent["prompt_cache_key"])
        self.assertEqual(keys[0], keys[1])


    def test_429_uses_next_configured_model_without_losing_tool_context(self):
        import io
        import urllib.error

        error = urllib.error.HTTPError(
            "https://gateway.invalid", 429, "quota exhausted", {},
            io.BytesIO(b'{"error":"RPD limit"}')
        )
        messages = [{"role": "user", "content": "finish the task"}]
        tools = [{"type": "function", "function": {"name": "write_file"}}]
        with patch.dict("os.environ", {"KXKO_AGENT_MODEL_FALLBACKS": "backup-model,third-model"}), \
             patch("kxko_runtime.agent_gateway.urllib.request.urlopen",
                   side_effect=[error, FakeResponse({
                       "message": {"role": "assistant", "content": "continue"}
                   })]) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="test-secret",
                model="primary-model",
            )
            result = client(messages, tools)

        self.assertEqual(send.call_count, 2)
        first = json.loads(send.call_args_list[0].args[0].data.decode("utf-8"))
        second = json.loads(send.call_args_list[1].args[0].data.decode("utf-8"))
        self.assertEqual(first["model"], "primary-model")
        self.assertEqual(second["model"], "backup-model")
        self.assertEqual(second["messages"], messages)
        self.assertEqual(second["tools"], tools)
        self.assertEqual(result["quota_fallback_from"], "primary-model")
        self.assertEqual(result["quota_fallback_to"], "backup-model")

    def test_does_not_fallback_on_authentication_errors(self):
        import io
        import urllib.error

        error = urllib.error.HTTPError(
            "https://gateway.invalid", 401, "unauthorized", {},
            io.BytesIO(b'{"error":"bad key"}')
        )
        with patch.dict("os.environ", {"KXKO_AGENT_MODEL_FALLBACKS": "backup-model"}), \
             patch("kxko_runtime.agent_gateway.urllib.request.urlopen", side_effect=error) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="test-secret",
                model="primary-model",
            )
            with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
                client([{"role": "user", "content": "task"}], [])
        self.assertEqual(send.call_count, 1)


    def test_502_uses_multi_provider_tool_decision_fallback(self):
        import io
        import urllib.error

        primary_error = urllib.error.HTTPError(
            "https://gateway.invalid", 502, "upstream models failed", {},
            io.BytesIO(b'{"error":"All selected free tool-capable OpenRouter models failed."}')
        )
        tools = [{
            "type": "function",
            "function": {
                "name": "roblox_studio",
                "description": "Operate Studio",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "operation": {"type": "string"},
                        "arguments": {"type": "object"},
                    },
                    "required": ["operation", "arguments"],
                },
            },
        }]
        assist_response = FakeResponse({
            "provider": "groq",
            "model": "llama-tool-model",
            "text": json.dumps({
                "kind": "tool_call",
                "name": "roblox_studio",
                "arguments": {
                    "operation": "status",
                    "arguments": {},
                },
            }),
            "attempts": [
                {"provider": "cohere", "model": "command-a", "status": 429, "elapsed_ms": 40},
                {"provider": "groq", "model": "llama-tool-model", "status": 200, "elapsed_ms": 450},
            ],
        })

        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[primary_error, assist_response],
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                fallback_url="https://gateway.invalid/ai-assist",
                agent_secret="test-secret",
                model="openrouter/free",
            )
            result = client(
                [{"role": "user", "content": "Check the live Studio place."}],
                tools,
            )

        self.assertEqual(send.call_count, 2)
        fallback_request = send.call_args_list[1].args[0]
        self.assertEqual(fallback_request.full_url, "https://gateway.invalid/ai-assist")
        self.assertEqual(fallback_request.get_header("X-kxko-agent-key"), "test-secret")
        sent = json.loads(fallback_request.data.decode("utf-8"))
        self.assertEqual(sent["task"], "agent_tool_decision")
        self.assertIn("available_tools", sent["prompt"])
        self.assertTrue(result["multi_provider_fallback"])
        self.assertEqual(result["provider"], "groq")
        self.assertEqual(result["message"]["tool_calls"][0]["function"]["name"], "roblox_studio")
        arguments = json.loads(result["message"]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(arguments["operation"], "status")


    def test_task_policy_403_uses_local_ollama_fallback(self):
        import io
        import urllib.error

        primary_error = urllib.error.HTTPError(
            "https://gateway.invalid/agent-v2", 502, "upstream failed", {},
            io.BytesIO(b'{"error":"OpenRouter unavailable"}')
        )
        task_policy_error = urllib.error.HTTPError(
            "https://gateway.invalid/ai-assist", 403, "task not allowed", {},
            io.BytesIO(b'{"error":"task not allowed"}')
        )
        local_result = {
            "message": {
                "role": "assistant",
                "content": "Continuing locally.",
                "tool_calls": [],
            }
        }

        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[primary_error, task_policy_error],
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                fallback_url="https://gateway.invalid/ai-assist",
                agent_secret="test-secret",
                model="openrouter/free",
            )
            with patch.object(
                client, "_local_ollama_decision", return_value=local_result
            ) as local:
                result = client([{"role": "user", "content": "Build the Vectron."}], [])

        self.assertEqual(send.call_count, 2)
        local.assert_called_once()
        self.assertTrue(result["local_fallback"])
        self.assertEqual(result["fallback_from"], "hosted_ai_assist")
        self.assertEqual(result["message"]["content"], "Continuing locally.")

    def test_following_turn_stays_on_assist_route_after_native_gateway_failure(self):
        import io
        import urllib.error

        primary_error = urllib.error.HTTPError(
            "https://gateway.invalid", 502, "upstream failed", {},
            io.BytesIO(b'{"error":"OpenRouter unavailable"}')
        )
        assist_response = FakeResponse({
            "provider": "groq",
            "model": "llama-tool-model",
            "text": json.dumps({"kind": "final", "content": "Still working."}),
        })
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[primary_error, assist_response, assist_response],
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                fallback_url="https://gateway.invalid/ai-assist",
                agent_secret="test-secret",
                model="openrouter/free",
            )
            first = client([{"role": "user", "content": "Start."}], [])
            second = client(
                [{"role": "user", "content": "Continue."}],
                [],
                model=first["model"],
            )

        self.assertEqual(send.call_count, 3)
        self.assertEqual(send.call_args_list[1].args[0].full_url, "https://gateway.invalid/ai-assist")
        self.assertEqual(send.call_args_list[2].args[0].full_url, "https://gateway.invalid/ai-assist")
        self.assertTrue(second["multi_provider_fallback"])

    def test_exhausted_hosted_providers_stay_local_for_the_active_session(self):
        client = SupabaseToolTransport(
            url="https://gateway.invalid",
            agent_secret="secret",
            local_url="http://ollama.invalid",
            local_model="qwen3:0.6b",
        )
        client._local_only_session = True
        local_result = {"message": {"role": "assistant", "content": "Continue."}}
        with patch.object(client, "_local_ollama_decision", return_value=local_result) as local, patch.object(
            client,
            "_multi_provider_fallback",
            side_effect=AssertionError("hosted providers must not be retried in local-only session"),
        ):
            result = client._call_provider(
                [{"role": "user", "content": "Continue the existing Vectron Blender project."}],
                [],
            )
        local.assert_called_once()
        self.assertTrue(result["local_fallback"])
        self.assertEqual(
            result["fallback_reason"],
            "hosted providers exhausted for this transport session",
        )

    def test_multi_provider_fallback_can_return_final_assistant_message(self):
        import io
        import urllib.error

        primary_error = urllib.error.HTTPError(
            "https://gateway.invalid", 502, "upstream failed", {},
            io.BytesIO(b'{"error":"OpenRouter unavailable"}')
        )
        assist_response = FakeResponse({
            "provider": "cohere",
            "model": "command-a",
            "text": json.dumps({
                "kind": "final",
                "content": "The task is already complete.",
            }),
        })

        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[primary_error, assist_response],
        ):
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                fallback_url="https://gateway.invalid/ai-assist",
                agent_secret="test-secret",
            )
            result = client(
                [{"role": "user", "content": "Check whether the task is done."}],
                [],
            )

        self.assertEqual(result["message"]["content"], "The task is already complete.")
        self.assertNotIn("tool_calls", result["message"])
        self.assertEqual(result["provider"], "cohere")

    def test_multi_provider_fallback_rejects_unregistered_tool(self):
        import io
        import urllib.error

        primary_error = urllib.error.HTTPError(
            "https://gateway.invalid", 502, "upstream failed", {},
            io.BytesIO(b'{"error":"OpenRouter unavailable"}')
        )
        assist_response = FakeResponse({
            "provider": "groq",
            "model": "tool-model",
            "text": json.dumps({
                "kind": "tool_call",
                "name": "arbitrary_shell",
                "arguments": {"command": "echo unsafe"},
            }),
        })

        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[primary_error, assist_response],
        ):
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                fallback_url="https://gateway.invalid/ai-assist",
                agent_secret="test-secret",
            )
            with self.assertRaisesRegex(RuntimeError, "unregistered tool"):
                client(
                    [{"role": "user", "content": "Do something."}],
                    [{"type": "function", "function": {"name": "roblox_studio"}}],
                )

    def test_ollama_fallback_converts_tool_arguments_to_objects_and_drops_truncated_calls(self):
        messages = [
            {"role": "user", "content": "Continue the Studio task."},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_valid",
                        "type": "function",
                        "function": {
                            "name": "roblox_studio",
                            "arguments": "{\"operation\":\"status\",\"arguments\":{}}",
                        },
                    },
                    {
                        "id": "call_broken",
                        "type": "function",
                        "function": {
                            "name": "roblox_studio",
                            "arguments": "{\"operation\":\"edit\",",
                        },
                    },
                ],
            },
            {"role": "tool", "tool_call_id": "call_valid", "content": "{\"ok\":true}"},
            {"role": "tool", "tool_call_id": "call_broken", "content": "bad result"},
        ]
        response = {"model": "qwen3:1.7b", "message": {"role": "assistant", "content": "Continue."}}
        tool = {
            "type": "function",
            "function": {
                "name": "roblox_studio",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid",
                agent_secret="secret",
                local_url="http://ollama.invalid",
                local_model="qwen3:1.7b",
            )
            result = client._local_ollama_decision(messages, [tool])

        sent = json.loads(send.call_args.args[0].data.decode("utf-8"))
        self.assertIsInstance(
            sent["messages"][1]["tool_calls"][0]["function"]["arguments"], dict
        )
        self.assertEqual(
            sent["messages"][1]["tool_calls"][0]["function"]["arguments"],
            {"operation": "status", "arguments": {}},
        )
        self.assertEqual(len(sent["messages"][1]["tool_calls"]), 1)
        self.assertEqual(len([m for m in sent["messages"] if m.get("role") == "tool"]), 1)
        self.assertEqual(result["provider"], "ollama_local")
        self.assertEqual(send.call_args.kwargs.get("timeout"), 300)
        self.assertEqual(client.local_timeout_seconds, 300)

    def test_local_ollama_timeout_is_configurable_and_bounded(self):
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {"KXKO_LOCAL_OLLAMA_TIMEOUT_SECONDS": "420"}):
            configured = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
            )
        self.assertEqual(configured.local_timeout_seconds, 420)

        too_large = SupabaseToolTransport(
            url="https://gateway.invalid", agent_secret="secret",
            local_timeout_seconds=9000,
        )
        too_small = SupabaseToolTransport(
            url="https://gateway.invalid", agent_secret="secret",
            local_timeout_seconds=1,
        )
        self.assertEqual(too_large.local_timeout_seconds, 1800)
        self.assertEqual(too_small.local_timeout_seconds, 10)

    def test_local_ollama_timeout_is_reported_as_a_timeout(self):
        client = SupabaseToolTransport(
            url="https://gateway.invalid", agent_secret="secret",
            local_timeout_seconds=45,
        )
        tool = {
            "type": "function",
            "function": {
                "name": "list_files",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=TimeoutError("timed out"),
        ) as send:
            with self.assertRaisesRegex(RuntimeError, "45-second timeout"):
                client._local_ollama_decision(
                    [{"role": "user", "content": "List the project files."}],
                    [tool],
                )
        self.assertEqual(send.call_args.kwargs.get("timeout"), 45)

    def test_multi_provider_fallback_returns_a_batch_of_registered_tool_calls(self):
        import io
        import urllib.error

        primary_error = urllib.error.HTTPError(
            "https://gateway.invalid", 502, "upstream failed", {},
            io.BytesIO(b'{"error":"OpenRouter unavailable"}')
        )
        tools = [
            {"type": "function", "function": {"name": "read_file"}},
            {"type": "function", "function": {"name": "list_files"}},
        ]
        decision = {
            "kind": "tool_calls",
            "calls": [
                {"name": "read_file", "arguments": {"path": "README.md"}},
                {"name": "list_files", "arguments": {"path": "."}},
            ],
        }
        assist_response = FakeResponse({
            "provider": "requesty",
            "model": "rpd-model",
            "text": json.dumps(decision),
        })
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[primary_error, assist_response],
        ):
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                fallback_url="https://gateway.invalid/ai-assist",
                agent_secret="test-secret",
                model="openrouter/free",
            )
            result = client([{"role": "user", "content": "Inspect the project."}], tools)

        calls = result["message"]["tool_calls"]
        self.assertEqual(len(calls), 2)
        self.assertEqual([call["function"]["name"] for call in calls], ["read_file", "list_files"])
        self.assertTrue(all(call["id"].startswith("call_") for call in calls))
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"path": "README.md"})

    def test_context_overflow_compacts_and_retries_before_fallback(self):
        import io
        import urllib.error

        overflow = urllib.error.HTTPError(
            "https://gateway.invalid", 502, "upstream models failed", {},
            io.BytesIO(json.dumps({
                "error": "All selected free tool-capable OpenRouter models failed.",
                "attempts": [{
                    "model": "small-context-model",
                    "status": 400,
                    "detail": "context_length_exceeded: maximum context window",
                }],
            }).encode("utf-8"))
        )
        messages = [
            {"role": "system", "content": "System rules."},
            {"role": "user", "content": "OWNER TASK: finish the project and preserve this instruction."},
        ]
        for index in range(14):
            messages.extend([
                {"role": "assistant", "content": "Intermediate work " + str(index)},
                {"role": "tool", "tool_call_id": "call_" + str(index), "content": "Large observation " + ("x" * 500)},
            ])
        response = FakeResponse({
            "message": {"role": "assistant", "content": "Recovered with compact context."},
            "model": "compact-model",
        })
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[overflow, response],
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                agent_secret="test-secret",
                model="primary-model",
            )
            result = client(messages, [])

        self.assertEqual(send.call_count, 2)
        compacted = json.loads(send.call_args_list[1].args[0].data.decode("utf-8"))
        self.assertTrue(any(
            item.get("role") == "user" and "OWNER TASK:" in str(item.get("content"))
            for item in compacted["messages"]
        ))
        self.assertEqual(result["message"]["content"], "Recovered with compact context.")

    def test_local_fallback_preserves_the_complete_owner_instruction(self):
        instruction = (
            "Model a Siemens Vectron in NS colours.\\n"
            + "Detailed topology and modelling requirements.\\n" * 180
            + "### 3. Model the running gear and exterior: bogies, wheelsets, "
              "suspension, brake equipment, cab details and roof equipment."
        )
        owner_payload = {
            "owner_instruction": instruction,
            "owner_messages": [{"content": instruction}],
            "current_goal": "Build a coherent Vectron locomotive in Blender.",
        }
        response = {
            "model": "qwen3:1.7b",
            "message": {"role": "assistant", "content": "Continue modelling."},
        }
        tool = {
            "type": "function",
            "function": {"name": "blender_edit", "parameters": {"type": "object"}},
        }
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:1.7b",
            )
            client._local_ollama_decision(
                [
                    {"role": "system", "content": "System rules."},
                    {"role": "user", "content": json.dumps(owner_payload)},
                ],
                [tool],
            )

        sent = json.loads(send.call_args.args[0].data.decode("utf-8"))
        owner_message = next(item for item in sent["messages"] if item.get("role") == "user")
        preserved = json.loads(owner_message["content"])
        self.assertEqual(preserved["owner_instruction"], instruction)
        self.assertTrue(preserved["owner_instruction"].endswith(
            "cab details and roof equipment."
        ))

    def test_local_fallback_starts_ollama_after_connection_refused(self):
        import urllib.error
        from unittest.mock import Mock

        response = {
            "model": "qwen3:1.7b",
            "message": {"role": "assistant", "content": "Recovered."},
        }
        refused = urllib.error.URLError(
            ConnectionRefusedError(10061, "No connection could be made")
        )
        process = Mock()
        process.poll.return_value = None
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[refused, FakeResponse({"models": []}), FakeResponse(response)],
        ) as send, patch(
            "kxko_runtime.agent_gateway.local_fallback.shutil.which",
            return_value="/usr/bin/ollama",
        ), patch(
            "kxko_runtime.agent_gateway.local_fallback.subprocess.Popen",
            return_value=process,
        ) as start:
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://127.0.0.1:11434", local_model="qwen3:1.7b",
            )
            result = client._local_ollama_decision(
                [{"role": "user", "content": "Continue the Blender task."}],
                [{
                    "type": "function",
                    "function": {"name": "blender_edit", "parameters": {"type": "object"}},
                }],
            )

        self.assertEqual(start.call_count, 1)
        self.assertEqual(start.call_args.args[0], ["/usr/bin/ollama", "serve"])
        self.assertEqual(send.call_count, 3)
        self.assertEqual(result["provider"], "ollama_local")
        self.assertEqual(result["message"]["content"], "Recovered.")

    def test_local_fallback_never_starts_ollama_for_a_remote_endpoint(self):
        import urllib.error

        client = SupabaseToolTransport(
            url="https://gateway.invalid", agent_secret="secret",
            local_url="https://ollama.example.invalid", local_model="qwen3:1.7b",
        )
        refused = urllib.error.URLError(
            ConnectionRefusedError(10061, "No connection could be made")
        )
        with patch(
            "kxko_runtime.agent_gateway.local_fallback.subprocess.Popen"
        ) as start:
            with self.assertRaisesRegex(RuntimeError, "not loopback"):
                client._start_ollama_server(refused)
        start.assert_not_called()

    def test_local_fallback_does_not_mutate_registered_tool_schema(self):
        import copy
        tool = {
            "type": "function",
            "function": {
                "name": "blender_edit",
                "description": "Long description " * 30,
                "parameters": {"type": "object", "properties": {
                    "path": {"type": "string", "default": "scene.blend"}
                }},
            },
        }
        original = copy.deepcopy(tool)
        response = {"model": "test", "message": {"role": "assistant", "content": "OK"}}
        with patch("kxko_runtime.agent_gateway.urllib.request.urlopen",
                   return_value=FakeResponse(response)):
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="test",
            )
            client._local_ollama_decision(
                [{"role": "user", "content": "Edit the Blender model."}], [tool]
            )
        self.assertEqual(tool, original)

    def test_context_compaction_does_not_mutate_input(self):
        import copy
        messages = [
            {"role": "system", "content": "System rules"},
            {"role": "user", "content": "Original owner task"},
        ]
        for index in range(14):
            messages.extend([
                {"role": "assistant", "tool_calls": [{
                    "id": str(index), "type": "function",
                    "function": {"name": "list_files", "arguments": "{}"},
                }]},
                {"role": "tool", "tool_call_id": str(index), "content": "x" * 1000},
            ])
        original = copy.deepcopy(messages)
        SupabaseToolTransport._compact_messages_for_context(messages, 4000)
        self.assertEqual(messages, original)

    def test_requires_agent_secret(self):
        client = SupabaseToolTransport(url="https://example.invalid", agent_secret="")
        with self.assertRaisesRegex(RuntimeError, "KXKO_AGENT_SECRET"):
            client([], [])

    def test_rejects_non_object_gateway_response(self):
        with patch("kxko_runtime.agent_gateway.urllib.request.urlopen", return_value=FakeResponse([])):
            client = SupabaseToolTransport(
                url="https://example.invalid/agent", agent_secret="secret"
            )
            with self.assertRaisesRegex(RuntimeError, "non-object"):
                client([], [])


    def test_local_ollama_converts_structured_text_into_registered_native_tool_call(self):
        response = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "list_blender_projects",
                    "arguments": {},
                    "handover": "Checking existing Blender projects.",
                }),
            },
        }
        tool = {
            "type": "function",
            "function": {
                "name": "list_blender_projects",
                "parameters": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            },
        }
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ):
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:0.6b",
            )
            result = client._local_ollama_decision(
                [{"role": "user", "content": "Inspect existing Blender projects."}],
                [tool],
            )

        call = result["message"]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "list_blender_projects")
        self.assertEqual(json.loads(call["function"]["arguments"]), {})
        self.assertTrue(call["id"].startswith("call_"))
        self.assertEqual(result["message"]["content"], "Checking existing Blender projects.")

    def test_local_ollama_rejects_unregistered_structured_tool(self):
        response = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "run_arbitrary_command",
                    "arguments": {"command": "echo unsafe"},
                }),
            },
        }
        tool = {
            "type": "function",
            "function": {
                "name": "list_blender_projects",
                "parameters": {"type": "object"},
            },
        }
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ):
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:0.6b",
            )
            with self.assertRaisesRegex(RuntimeError, "unregistered tool"):
                client._local_ollama_decision(
                    [{"role": "user", "content": "Inspect Blender."}],
                    [tool],
                )

    def test_local_ollama_rejects_invalid_structured_tool_arguments(self):
        response = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "blender_edit",
                    "arguments": {"operations": []},
                }),
            },
        }
        tool = {
            "type": "function",
            "function": {
                "name": "blender_edit",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "operations": {"type": "array", "items": {"type": "object"}},
                    },
                    "required": ["path", "operations"],
                    "additionalProperties": False,
                },
            },
        }
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ):
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:0.6b",
            )
            with self.assertRaisesRegex(RuntimeError, "missing required field"):
                client._local_ollama_decision(
                    [{"role": "user", "content": "Edit the Blender model."}],
                    [tool],
                )

    def test_local_ollama_converts_structured_final_text(self):
        response = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "final",
                    "content": "The project inspection is complete.",
                }),
            },
        }
        tool = {
            "type": "function",
            "function": {"name": "list_blender_projects", "parameters": {"type": "object"}},
        }
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ):
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:0.6b",
            )
            result = client._local_ollama_decision(
                [{"role": "user", "content": "Inspect Blender."}],
                [tool],
            )
        self.assertEqual(result["message"]["content"], "The project inspection is complete.")
        self.assertNotIn("tool_calls", result["message"])


    def test_local_ollama_defaults_to_bounded_non_thinking_generation(self):
        response = {"model": "qwen3:0.6b", "message": {"role": "assistant", "content": "OK"}}
        tool = {"type": "function", "function": {"name": "list_blender_projects", "parameters": {"type": "object"}}}
        with patch.dict("os.environ", {}, clear=False), patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ) as open_url:
            import os
            os.environ.pop("KXKO_LOCAL_OLLAMA_THINK", None)
            os.environ.pop("KXKO_LOCAL_OLLAMA_NUM_PREDICT", None)
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:0.6b",
            )
            client._local_ollama_decision(
                [{"role": "user", "content": "Inspect existing Blender projects."}], [tool]
            )
        sent = json.loads(open_url.call_args.args[0].data.decode("utf-8"))
        self.assertFalse(sent["think"])
        self.assertEqual(sent["options"]["num_predict"], 768)

    def test_local_fallback_bounds_large_handover_and_uses_blender_only_guidance(self):
        response = {"model": "qwen3:0.6b", "message": {"role": "assistant", "content": "Continue."}}
        tool = {"type": "function", "function": {"name": "blender_edit", "parameters": {"type": "object"}}}
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:0.6b",
            )
            client._handover_note = "Large stale transcript. " * 3000
            client._local_ollama_decision(
                [
                    {"role": "system", "content": "System rules."},
                    {"role": "user", "content": "Continue the existing Vectron Blender project."},
                ],
                [tool],
            )

        sent = json.loads(send.call_args.args[0].data.decode("utf-8"))
        rendered = json.dumps(sent["messages"], ensure_ascii=False)
        self.assertLess(len(rendered), 7000)
        self.assertIn("registered native Blender tools", rendered)
        self.assertNotIn("create_tool", rendered)
        self.assertNotIn("self_edit_source", rendered)
        self.assertEqual(sent["options"]["num_ctx"], 8192)

    def test_local_fallback_supplies_only_unambiguous_pinned_blender_project_id(self):
        project_id = "scene_f0c765308065"
        messages = [
            {
                "role": "tool",
                "name": "list_blender_projects",
                "content": json.dumps({
                    "projects": [{
                        "project_id": project_id,
                        "name": "NS Vectron MS 193 759 - local",
                        "blend_file": "blender/" + project_id + "/scene.blend",
                    }]
                }),
            }
        ]
        tools = [{
            "type": "function",
            "function": {
                "name": "save_blender_project",
                "parameters": {
                    "type": "object",
                    "properties": {"blender_project_id": {"type": "string"}},
                    "required": ["blender_project_id"],
                },
            },
        }]
        pinned = SupabaseToolTransport._pinned_blender_project_id(messages)
        adapted = SupabaseToolTransport._adapt_local_structured_message(
            {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "save_blender_project",
                    "arguments": {},
                }),
            },
            tools,
            pinned,
        )
        arguments = json.loads(adapted["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(arguments["blender_project_id"], project_id)

    def test_local_fallback_does_not_guess_between_multiple_blender_projects(self):
        messages = [{
            "role": "tool",
            "name": "list_blender_projects",
            "content": json.dumps({
                "projects": [
                    {"project_id": "scene_f0c765308065", "name": "NS Vectron A"},
                    {"project_id": "scene_0123456789ab", "name": "NS Vectron B"},
                ]
            }),
        }]
        self.assertIsNone(SupabaseToolTransport._pinned_blender_project_id(messages))

    def test_local_ollama_stream_discards_private_thinking_but_keeps_tool_calls(self):
        import io
        import contextlib
        chunks = [
            {"message": {"role": "assistant", "thinking": "private reasoning must not surface"}},
            {"message": {"role": "assistant", "content": "Working."}},
            {"message": {"role": "assistant", "tool_calls": [{"id": "call_1", "type": "function",
                "function": {"name": "list_blender_projects", "arguments": {}}}]}},
            {"done": True, "done_reason": "stop"},
        ]
        class Stream:
            def __iter__(self):
                for chunk in chunks:
                    yield (json.dumps(chunk) + "\n").encode("utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = SupabaseToolTransport._read_ollama_stream(Stream())
        self.assertNotIn("private reasoning", output.getvalue())
        self.assertEqual(result["message"]["content"], "Working.")
        self.assertEqual(result["message"]["tool_calls"][0]["id"], "call_1")


    def test_local_blender_task_scopes_tools_and_requests_structured_decision(self):
        response = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "list_blender_projects",
                    "arguments": {},
                    "handover": "Checking the existing Vectron project.",
                }),
            },
        }
        def tool(name):
            return {
                "type": "function",
                "function": {
                    "name": name,
                    "description": "Test tool",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        tools = [
            tool("list_blender_projects"),
            tool("blender_edit"),
            tool("browser_search"),
            tool("roblox_studio"),
            tool("phone_reply"),
            tool("write_file"),
            tool("custom_file_grep"),
            tool("custom_mesh_audit"),
            tool("self_edit_source"),
        ]
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:0.6b",
            )
            result = client._local_ollama_decision(
                [{
                    "role": "user",
                    "content": "Build the Siemens Vectron locomotive in Blender.",
                }],
                tools,
            )

        sent = json.loads(send.call_args.args[0].data.decode("utf-8"))
        sent_names = [item["function"]["name"] for item in sent["tools"]]
        self.assertIn("list_blender_projects", sent_names)
        self.assertIn("blender_edit", sent_names)
        self.assertIn("browser_search", sent_names)
        self.assertNotIn("roblox_studio", sent_names)
        self.assertNotIn("phone_reply", sent_names)
        self.assertNotIn("write_file", sent_names)
        self.assertNotIn("custom_file_grep", sent_names)
        self.assertNotIn("custom_mesh_audit", sent_names)
        self.assertNotIn("self_edit_source", sent_names)
        self.assertEqual(sent["format"]["properties"]["kind"]["enum"],
                         ["tool_call", "tool_calls", "final"])
        self.assertEqual(
            result["message"]["tool_calls"][0]["function"]["name"],
            "list_blender_projects",
        )

    def test_local_blender_falls_back_when_older_ollama_rejects_schema_format(self):
        import io
        import urllib.error

        unsupported = urllib.error.HTTPError(
            "http://ollama.invalid/api/chat", 400, "bad request", {},
            io.BytesIO(b'{"error":"unsupported field format"}'),
        )
        response = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "list_blender_projects",
                    "arguments": {},
                }),
            },
        }
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[unsupported, FakeResponse(response)],
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:0.6b",
            )
            result = client._local_ollama_decision(
                [{"role": "user", "content": "Build a Vectron in Blender."}],
                [{
                    "type": "function",
                    "function": {
                        "name": "list_blender_projects",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }],
            )

        self.assertEqual(send.call_count, 2)
        retried = json.loads(send.call_args_list[1].args[0].data.decode("utf-8"))
        self.assertNotIn("format", retried)
        self.assertEqual(
            result["message"]["tool_calls"][0]["function"]["name"],
            "list_blender_projects",
        )


    def test_blender_task_scopes_hosted_tools_and_pins_existing_project(self):
        messages = [
            {"role": "user", "content": "Continue modelling the NS Vectron in Blender."},
            {"role": "tool", "name": "list_blender_projects",
             "content": '[{"project_id":"scene_b863e2cc28b2","name":"ns_vectron_locomotive","blend_file":"blender\\\\scene_b863e2cc28b2\\\\scene.blend"},{"project_id":"scene_f0c765308065","name":"NS Vectron MS 193 759 - local","blend_file":"blender\\scene_f0c765308065\\scene.blend"}]'},
            {"role": "tool", "name": "inspect_blender_file",
             "content": "Inspected blender\\\\scene_b863e2cc28b2\\\\scene.blend"},
        ]
        names = [
            "phone_reply", "roblox_studio", "list_files", "list_blender_projects",
            "create_blender_scene", "blender_edit", "add_blender_objects_to_file",
            "inspect_blender_file", "save_blender_project", "browser_search",
        ]
        tools = [
            {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
            for name in names
        ]
        scoped, pinned = SupabaseToolTransport._scope_tools_for_task(messages, tools)
        scoped_names = {item["function"]["name"] for item in scoped}
        self.assertEqual(
            scoped_names,
            {"blender_edit", "add_blender_objects_to_file",
             "inspect_blender_file", "save_blender_project", "browser_search"},
        )
        self.assertEqual(pinned, "blender\\scene_f0c765308065\\scene.blend")

    def test_blender_task_without_project_evidence_keeps_discovery_available(self):
        tools = [
            {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
            for name in ("phone_reply", "list_blender_projects", "create_blender_scene", "blender_edit")
        ]
        scoped, pinned = SupabaseToolTransport._scope_tools_for_task(
            [{"role": "user", "content": "Build a Vectron locomotive in Blender."}], tools
        )
        self.assertIsNone(pinned)
        self.assertEqual(
            {item["function"]["name"] for item in scoped},
            {"list_blender_projects", "create_blender_scene", "blender_edit"},
        )
 
    def test_blender_scope_hides_custom_tool_forge_and_self_edit(self):
        tools = [
            {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
            for name in (
                "browser_search", "create_tool", "list_custom_tools",
                "delete_custom_tool", "self_edit_source", "custom_mesh_audit",
                "phone_reply", "roblox_studio",
            )
        ]
        scoped, pinned = SupabaseToolTransport._scope_tools_for_task(
            [{"role": "user", "content": "Continue modelling the NS Vectron in Blender."}],
            tools,
        )
        self.assertIsNone(pinned)
        names = {item["function"]["name"] for item in scoped}
        self.assertEqual(names, {"browser_search"})
        self.assertNotIn("phone_reply", names)
        self.assertNotIn("roblox_studio", names)

    def test_blender_scope_filters_unrelated_custom_tools_but_keeps_repair_helpers(self):
        names = [
            "blender_edit", "create_tool", "custom_mesh_audit",
            "custom_html_game_audit", "custom_roblox_scenery_builder",
            "custom_timer_audit", "custom_custom_fn_extract",
            "custom_custom_repo_insert_before", "custom_py_compile_check",
            "custom_run_unittests",
        ]
        tools = [
            {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
            for name in names
        ]
        scoped, _ = SupabaseToolTransport._scope_tools_for_task(
            [{"role": "user", "content": "Continue modelling the Vectron in Blender."}],
            tools,
        )
        scoped_names = {item["function"]["name"] for item in scoped}
        self.assertEqual(scoped_names, {"blender_edit"})
        self.assertNotIn("custom_html_game_audit", scoped_names)
        self.assertNotIn("custom_roblox_scenery_builder", scoped_names)
        self.assertNotIn("custom_timer_audit", scoped_names)

    def test_old_blender_history_does_not_override_new_active_task(self):
        tools = [{
            "type": "function",
            "function": {"name": "custom_mesh_audit", "parameters": {"type": "object"}},
        }]
        scoped, pinned = SupabaseToolTransport._scope_tools_for_task(
            [
                {"role": "user", "content": "Build the Vectron in Blender."},
                {"role": "tool", "name": "inspect_blender_file",
                 "content": "blender\\\\scene_123456789abc\\\\scene.blend"},
                {"role": "system", "content": "TASK MEMORY\\nPrevious goal: build the Vectron in Blender."},
                {"role": "user", "content": "Write a short email to my teacher."},
            ],
            tools,
        )
        self.assertIsNone(pinned)
        self.assertIs(scoped, tools)

    def test_blender_research_and_recovery_guidance_reaches_provider(self):
        response = {
            "message": {"role": "assistant", "content": "Continuing the model."},
            "model": "test-model",
        }
        tools = [
            {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
            for name in ("browser_search", "create_tool", "list_custom_tools", "self_edit_source")
        ]
        messages = [
            {"role": "system", "content": "Base agent instructions."},
            {"role": "user", "content": "Research and model a Siemens Vectron in NS livery in Blender."},
        ]
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                agent_secret="test-secret",
                model="test-model",
            )
            client(messages, tools)
        payload = json.loads(send.call_args.args[0].data.decode("utf-8"))
        guidance = payload["messages"][0]["content"]
        self.assertIn("Never submit abstract searches", guidance)
        self.assertIn("Siemens Vectron MS 193 759 Nederlandse Spoorwegen side view", guidance)
        self.assertIn("Do not use custom tools", guidance)
        self.assertNotIn("call create_tool", guidance)
        self.assertNotIn("self_edit_source", guidance)
        self.assertIn("RECOVERY", guidance)
        self.assertIn("fresh inspection", guidance)
        names = {item["function"]["name"] for item in payload["tools"]}
        self.assertEqual(names, {"browser_search"})

    def test_local_ollama_retries_once_when_it_invents_an_unregistered_tool(self):
        invalid = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "custom_file_grep",
                    "arguments": {"pattern": "Vectron"},
                }),
            },
        }
        corrected = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "list_blender_projects",
                    "arguments": {},
                    "handover": "Using the registered Blender discovery tool.",
                }),
            },
        }
        tool = {
            "type": "function",
            "function": {
                "name": "list_blender_projects",
                "description": "List existing Blender projects.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        }
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[FakeResponse(invalid), FakeResponse(corrected)],
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2", agent_secret="secret",
                local_url="http://ollama.invalid", local_model="qwen3:0.6b",
            )
            result = client._local_ollama_decision(
                [{"role": "user", "content": "Build the Siemens Vectron in Blender."}],
                [tool],
            )
        self.assertEqual(send.call_count, 2)
        self.assertEqual(
            result["message"]["tool_calls"][0]["function"]["name"],
            "list_blender_projects",
        )
        retry_payload = json.loads(send.call_args_list[1].args[0].data.decode("utf-8"))
        self.assertIn("custom_file_grep", retry_payload["messages"][-1]["content"])
        self.assertIn("list_blender_projects", retry_payload["messages"][-1]["content"])
    def test_local_blender_actions_use_host_pinned_path_not_model_path(self):
        from kxko_runtime.agent_gateway.local_fallback import LocalFallbackMixin

        pinned_id = "scene_f0c765308065"
        expected_path = "blender\\scene_f0c765308065\\scene.blend"
        for name in (
            "inspect_blender_file",
            "add_blender_objects_to_file",
            "blender_edit",
        ):
            with self.subTest(tool=name):
                tool = {
                    "type": "function",
                    "function": {
                        "name": name,
                        "parameters": {
                            "type": "object",
                            "properties": {"path": {"type": "string"}},
                            "required": ["path"],
                        },
                    },
                }
                message = {
                    "role": "assistant",
                    "content": json.dumps({
                        "kind": "tool_call",
                        "name": name,
                        "arguments": {"path": "scene_871bcf7902f3"},
                    }),
                }
                adapted = LocalFallbackMixin._adapt_local_structured_message(
                    message, [tool], pinned_id
                )
                actual = json.loads(
                    adapted["tool_calls"][0]["function"]["arguments"]
                )
                self.assertEqual(actual["path"], expected_path)

    def test_local_ollama_uses_authoritative_pin_to_correct_model_path(self):
        response = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "inspect_blender_file",
                    "arguments": {"path": "scene_871bcf7902f3"},
                }),
            },
        }
        inspect_tool = {
            "type": "function",
            "function": {
                "name": "inspect_blender_file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }
        messages = [
            {"role": "user", "content": "Continue modelling the NS Vectron in Blender."},
            {
                "role": "system",
                "content": (
                    "PINNED BLENDER PROJECT: "
                    "blender\\scene_f0c765308065\\scene.blend. "
                    "Continue editing this exact project."
                ),
            },
        ]
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(response),
        ):
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                agent_secret="secret",
                local_url="http://ollama.invalid",
                local_model="qwen3:0.6b",
            )
            result = client._local_ollama_decision(messages, [inspect_tool])

        self.assertEqual(
            json.loads(result["message"]["tool_calls"][0]["function"]["arguments"]),
            {"path": "blender\\scene_f0c765308065\\scene.blend"},
        )

    def test_invalid_corrected_blender_decision_recovers_with_one_pinned_inspection(self):
        invalid_first = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "custom_file_grep",
                    "arguments": {"pattern": "Vectron"},
                }),
            },
        }
        invalid_corrected = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "arguments": {},
                }),
            },
        }
        inspect_tool = {
            "type": "function",
            "function": {
                "name": "inspect_blender_file",
                "description": "Inspect the exact saved Blender project.",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }
        messages = [
            {"role": "user", "content": "Continue modelling the NS Vectron in Blender."},
            {
                "role": "tool",
                "name": "inspect_blender_file",
                "content": "Stale path from an earlier inspection: blender\\scene_12379bcde009\\scene.blend",
            },
            {
                "role": "system",
                "content": "PINNED BLENDER PROJECT: blender\\scene_f0c765308065\\scene.blend. Continue editing this exact project.",
            },
        ]
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[FakeResponse(invalid_first), FakeResponse(invalid_corrected)],
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                agent_secret="secret",
                local_url="http://ollama.invalid",
                local_model="qwen3:0.6b",
            )
            result = client._local_ollama_decision(messages, [inspect_tool])

        self.assertEqual(send.call_count, 2)
        call = result["message"]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "inspect_blender_file")
        self.assertEqual(
            json.loads(call["function"]["arguments"]),
            {"path": "blender\\scene_f0c765308065\\scene.blend"},
        )

    def test_empty_initial_blender_response_recovers_with_one_pinned_inspection(self):
        empty_initial = {"model": "qwen3:0.6b", "message": None}
        inspect_tool = {
            "type": "function",
            "function": {
                "name": "inspect_blender_file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }
        messages = [
            {"role": "user", "content": "Continue modelling the NS Vectron in Blender."},
            {
                "role": "tool",
                "name": "list_blender_projects",
                "content": json.dumps([{
                    "project_id": "scene_f0c765308065",
                    "name": "NS Vectron MS 193 759 - local",
                    "blend_file": "blender\\scene_f0c765308065\\scene.blend",
                }]),
            },
        ]
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            return_value=FakeResponse(empty_initial),
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                agent_secret="secret",
                local_url="http://ollama.invalid",
                local_model="qwen3:0.6b",
            )
            result = client._local_ollama_decision(messages, [inspect_tool])

        self.assertEqual(send.call_count, 1)
        call = result["message"]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "inspect_blender_file")
        self.assertEqual(
            json.loads(call["function"]["arguments"]),
            {"path": "blender\\scene_f0c765308065\\scene.blend"},
        )

    def test_empty_corrected_blender_response_recovers_with_one_pinned_inspection(self):
        invalid_first = {
            "model": "qwen3:0.6b",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "kind": "tool_call",
                    "name": "custom_file_grep",
                    "arguments": {"pattern": "Vectron"},
                }),
            },
        }
        empty_corrected = {"model": "qwen3:0.6b", "message": None}
        inspect_tool = {
            "type": "function",
            "function": {
                "name": "inspect_blender_file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }
        messages = [
            {"role": "user", "content": "Continue modelling the NS Vectron in Blender."},
            {
                "role": "tool",
                "name": "list_blender_projects",
                "content": json.dumps([{
                    "project_id": "scene_f0c765308065",
                    "name": "NS Vectron MS 193 759 - local",
                    "blend_file": "blender\\scene_f0c765308065\\scene.blend",
                }]),
            },
        ]
        with patch(
            "kxko_runtime.agent_gateway.urllib.request.urlopen",
            side_effect=[FakeResponse(invalid_first), FakeResponse(empty_corrected)],
        ) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid/agent-v2",
                agent_secret="secret",
                local_url="http://ollama.invalid",
                local_model="qwen3:0.6b",
            )
            result = client._local_ollama_decision(messages, [inspect_tool])

        self.assertEqual(send.call_count, 2)
        call = result["message"]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "inspect_blender_file")
        self.assertEqual(
            json.loads(call["function"]["arguments"]),
            {"path": "blender\\scene_f0c765308065\\scene.blend"},
        )

    def test_invalid_local_blender_decision_can_inspect_only_the_pinned_project(self):
        from kxko_runtime.agent_gateway.local_fallback import LocalFallbackMixin

        tools = [{
            "type": "function",
            "function": {
                "name": "inspect_blender_file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }]
        result = LocalFallbackMixin._pinned_blender_inspection_call(
            [],
            tools,
            "scene_f0c765308065",
        )
        self.assertIsNotNone(result)
        call = result["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "inspect_blender_file")
        self.assertEqual(
            json.loads(call["function"]["arguments"]),
            {"path": "blender\\scene_f0c765308065\\scene.blend"},
        )

    def test_blender_transport_passes_host_pin_to_local_fallback_context(self):
        messages = [
            {"role": "user", "content": "Continue modelling the NS Vectron in Blender."},
            {
                "role": "tool",
                "name": "list_blender_projects",
                "content": json.dumps([{
                    "project_id": "scene_f0c765308065",
                    "name": "NS Vectron MS 193 759 - local",
                    "blend_file": "blender/scene_f0c765308065/scene.blend",
                }]),
            },
        ]
        tools = [{
            "type": "function",
            "function": {
                "name": "inspect_blender_file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }]
        client = SupabaseToolTransport(
            url="https://gateway.invalid/agent-v2",
            agent_secret="secret",
            local_url="http://ollama.invalid",
            local_model="qwen3:0.6b",
        )
        with patch.object(
            client,
            "_call_provider",
            return_value={
                "provider": "ollama_local",
                "model": "qwen3:0.6b",
                "message": {"role": "assistant", "content": "ok"},
            },
        ) as send:
            client(messages, tools)

        routed_messages = send.call_args.args[0]
        system_content = "\n".join(
            str(item.get("content") or "")
            for item in routed_messages
            if item.get("role") == "system"
        )
        self.assertIn(
            "PINNED BLENDER PROJECT: blender/scene_f0c765308065/scene.blend",
            system_content,
        )

    def test_pinned_blender_project_id_prefers_authoritative_system_pin(self):
        from kxko_runtime.agent_gateway.local_fallback import LocalFallbackMixin

        messages = [
            {
                "role": "system",
                "content": (
                    "BLENDER GUIDANCE\\nPINNED BLENDER PROJECT: "
                    "blender\\\\scene_f0c765308065\\\\scene.blend. "
                    "Continue editing this exact project."
                ),
            },
            {
                "role": "tool",
                "name": "inspect_blender_file",
                "content": "Previous unrelated inspection: blender\\\\scene_12379bcde009\\\\scene.blend",
            },
        ]
        # The host marker lives in the leading system handover. Ensure it is
        # still found when the transcript grows beyond the old 30-message scan.
        messages.extend(
            {"role": "user", "content": "status update " + str(index)}
            for index in range(35)
        )
        self.assertEqual(
            LocalFallbackMixin._pinned_blender_project_id(messages),
            "scene_f0c765308065",
        )

        malformed_host_pin = [
            {
                "role": "tool",
                "name": "inspect_blender_file",
                "content": "blender\\\\scene_12379bcde009\\\\scene.blend",
            },
            {
                "role": "system",
                "content": "PINNED BLENDER PROJECT: not-a-blend-path",
            },
        ]
        self.assertIsNone(
            LocalFallbackMixin._pinned_blender_project_id(malformed_host_pin)
        )

    def test_pinned_blender_inspection_fallback_does_not_repeat(self):
        from kxko_runtime.agent_gateway.local_fallback import LocalFallbackMixin

        messages = [{
            "role": "assistant",
            "tool_calls": [{
                "type": "function",
                "function": {
                    "name": "inspect_blender_file",
                    "arguments": {"path": "blender\\scene_f0c765308065\\scene.blend"},
                },
            }],
        }]
        tools = [{
            "type": "function",
            "function": {"name": "inspect_blender_file", "parameters": {"type": "object"}},
        }]
        self.assertIsNone(LocalFallbackMixin._pinned_blender_inspection_call(
            messages, tools, "scene_f0c765308065"
        ))

    def test_pinned_blender_inspection_fallback_refuses_ambiguous_or_missing_pin(self):
        from kxko_runtime.agent_gateway.local_fallback import LocalFallbackMixin

        tools = [{
            "type": "function",
            "function": {"name": "inspect_blender_file", "parameters": {"type": "object"}},
        }]
        self.assertIsNone(LocalFallbackMixin._pinned_blender_inspection_call([], tools, None))
        self.assertIsNone(LocalFallbackMixin._pinned_blender_inspection_call([], tools, "scene_bad"))

if __name__ == "__main__":
    unittest.main()
