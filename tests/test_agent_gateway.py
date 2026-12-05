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


class ToolGatewayClientTests(unittest.TestCase):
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


    def test_429_uses_next_configured_model_without_losing_tool_context(self):
        import io
        import urllib.error

        error = urllib.error.HTTPError(
            "https://gateway.invalid", 429, "quota exhausted", {},
            io.BytesIO(b'{"error":"RPD limit"}')
        )
        messages = [{"role": "user", "content": "finish the task"}]
        tools = [{"type": "function", "function": {"name": "write_file"}}]
        with patch.dict("os.environ", {"KXKO_AGENT_MODEL_FALLBACKS": "backup-model,third-model"}), \\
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
        with patch.dict("os.environ", {"KXKO_AGENT_MODEL_FALLBACKS": "backup-model"}), \\
             patch("kxko_runtime.agent_gateway.urllib.request.urlopen", side_effect=error) as send:
            client = SupabaseToolTransport(
                url="https://gateway.invalid", agent_secret="test-secret",
                model="primary-model",
            )
            with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
                client([{"role": "user", "content": "task"}], [])
        self.assertEqual(send.call_count, 1)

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


if __name__ == "__main__":
    unittest.main()
