import os
import unittest
from unittest.mock import patch

import kxko


class AIProviderRoutingTests(unittest.TestCase):
    def config(self):
        return {
            "provider": "ollama",
            "model": "qwen2.5:3b",
            "endpoint": "http://localhost:11434",
            "temperature": 0.3,
            "max_tokens": 500,
            "ai_fallback": {
                "enabled": True,
                "provider_order": ["ollama"],
                "complex_task_provider_order": ["openrouter_assist", "ollama"],
                "timeout_seconds": 10,
                "local_timeout_seconds": 20,
                "openrouter_assist_model": "openrouter/free",
                "openrouter_assist_url": "https://example.supabase.co/functions/v1/kxko-ai-assist",
            },
            "execution_limits": dict(kxko.DEFAULT_EXECUTION_LIMITS),
        }

    def test_complex_coding_task_prefers_openrouter_assist(self):
        provider = kxko.AIProvider(self.config())
        expected = {"goal": "debug code", "summary": "fixed"}
        with patch.object(provider, "_call_openrouter_assist", return_value=expected) as cloud_call, \
             patch.object(provider, "_call_ollama") as local_call, \
             patch.object(kxko, "remember"), patch("builtins.print"):
            result = provider.generate_json(
                "system", {"task": "Debug this Python code"},
                required_fields=("goal", "summary")
            )
        self.assertEqual(result, expected)
        cloud_call.assert_called_once()
        local_call.assert_not_called()

    def test_complex_task_falls_back_to_ollama_when_cloud_fails(self):
        provider = kxko.AIProvider(self.config())
        expected = {"goal": "3D model", "summary": "planned locally"}
        with patch.object(provider, "_call_openrouter_assist", side_effect=TimeoutError("cloud timeout")), \
             patch.object(provider, "_call_ollama", return_value=expected) as local_call, \
             patch.object(kxko, "remember"), patch("builtins.print"):
            result = provider.generate_json(
                "system", {"instruction": "Create a Blender 3D model"},
                required_fields=("goal", "summary")
            )
        self.assertEqual(result, expected)
        local_call.assert_called_once()

    def test_routine_task_stays_local(self):
        provider = kxko.AIProvider(self.config())
        expected = {"goal": "routine", "summary": "done"}
        with patch.object(provider, "_call_ollama", return_value=expected) as local_call, \
             patch.object(provider, "_call_openrouter_assist") as cloud_call, \
             patch.object(kxko, "remember"), patch("builtins.print"):
            result = provider.generate_json(
                "system", {"task": "Check the next scheduled cycle"},
                required_fields=("goal", "summary")
            )
        self.assertEqual(result, expected)
        local_call.assert_called_once()
        cloud_call.assert_not_called()

    def test_openrouter_assist_uses_agent_secret_and_parses_json(self):
        provider = kxko.AIProvider(self.config())
        expected = {"goal": "build website", "summary": "planned"}
        with patch.dict(os.environ, {"KXKO_AGENT_SECRET": "test-agent-secret"}), \
             patch.object(provider, "_request_json", return_value={
                 "task": "complex_work",
                 "model": "some-free-model",
                 "text": '{"goal":"build website","summary":"planned"}',
             }) as request, \
             patch.object(kxko, "execution_limits", return_value={
                 "model_call_timeout_seconds": 60
             }):
            result = provider._call_openrouter_assist(
                "system rules", {"task": "Build a website"}, None,
                ("goal", "summary")
            )
        self.assertEqual(result, expected)
        args, kwargs = request.call_args
        self.assertEqual(args[0], self.config()["ai_fallback"]["openrouter_assist_url"])
        self.assertEqual(args[1]["task"], "complex_work")
        self.assertIn("REQUIRED JSON SCHEMA", args[1]["prompt"])
        self.assertEqual(args[2]["x-kxko-agent-key"], "test-agent-secret")

    def test_openrouter_assist_requires_agent_secret(self):
        provider = kxko.AIProvider(self.config())
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "KXKO_AGENT_SECRET"):
                provider._call_openrouter_assist(
                    "system", {}, None, ("goal", "summary")
                )

    def test_reports_all_provider_failures_without_claiming_success(self):
        provider = kxko.AIProvider(self.config())
        with patch.object(provider, "_call_openrouter_assist", side_effect=TimeoutError("cloud timeout")), \
             patch.object(provider, "_call_ollama", side_effect=TimeoutError("local timeout")), \
             patch.object(kxko, "remember"), patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "All configured AI providers failed"):
                provider.generate_json(
                    "system", {"task": "Implement a complex feature"},
                    required_fields=("goal", "summary")
                )

    def test_disabled_fallback_uses_only_primary_provider(self):
        config = self.config()
        config["ai_fallback"]["enabled"] = False
        provider = kxko.AIProvider(config)
        expected = {"goal": "local", "summary": "ok"}
        with patch.object(provider, "_call_ollama", return_value=expected) as local_call, \
             patch.object(provider, "_call_openrouter_assist") as cloud_call, \
             patch.object(kxko, "remember"), patch("builtins.print"):
            result = provider.generate_json(
                "system", {}, required_fields=("goal", "summary")
            )
        self.assertEqual(result, expected)
        local_call.assert_called_once()
        cloud_call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
