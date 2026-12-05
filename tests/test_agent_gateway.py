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
