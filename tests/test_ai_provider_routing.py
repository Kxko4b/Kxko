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
                "provider_order": ["ollama", "openai", "anthropic"],
                "timeout_seconds": 10,
                "openai_model": "gpt-6.2-sol",
                "anthropic_model": "claude-sonnet-4-6",
            },
            "execution_limits": dict(kxko.DEFAULT_EXECUTION_LIMITS),
        }

    def test_routes_to_openai_when_local_provider_fails(self):
        provider = kxko.AIProvider(self.config())
        expected = {"goal": "test", "summary": "ok"}
        with patch.object(provider, "_call_ollama", side_effect=TimeoutError("local timeout")), \
             patch.object(provider, "_call_openai", return_value=expected) as openai_call, \
             patch.object(provider, "_call_anthropic") as anthropic_call, \
             patch.object(kxko, "remember"), \
             patch("builtins.print"):
            result = provider.generate_json("system", {}, required_fields=("goal", "summary"))
        self.assertEqual(result, expected)
        openai_call.assert_called_once()
        anthropic_call.assert_not_called()

    def test_routes_to_claude_when_ollama_and_openai_fail(self):
        provider = kxko.AIProvider(self.config())
        expected = {"goal": "test", "summary": "from claude"}
        with patch.object(provider, "_call_ollama", side_effect=TimeoutError("local timeout")), \
             patch.object(provider, "_call_openai", side_effect=TimeoutError("openai timeout")), \
             patch.object(provider, "_call_anthropic", return_value=expected) as claude_call, \
             patch.object(kxko, "remember"), \
             patch("builtins.print"):
            result = provider.generate_json("system", {}, required_fields=("goal", "summary"))
        self.assertEqual(result, expected)
        claude_call.assert_called_once()

    def test_complex_coding_task_prefers_cloud_reasoning_provider(self):
        provider = kxko.AIProvider(self.config())
        expected = {"goal": "debug code", "summary": "fixed"}
        with patch.object(provider, "_call_openai", return_value=expected) as openai_call, patch.object(provider, "_call_anthropic") as claude_call, patch.object(provider, "_call_ollama") as local_call, patch.object(kxko, "remember"), patch("builtins.print"):
            result = provider.generate_json("system", {"task": "Debug this Python code"}, required_fields=("goal", "summary"))
        self.assertEqual(result, expected)
        openai_call.assert_called_once()
        claude_call.assert_not_called()
        local_call.assert_not_called()

    def test_complex_modeling_task_tries_claude_after_openai_failure(self):
        provider = kxko.AIProvider(self.config())
        expected = {"goal": "3D model", "summary": "planned"}
        with patch.object(provider, "_call_openai", side_effect=TimeoutError("timeout")), patch.object(provider, "_call_anthropic", return_value=expected) as claude_call, patch.object(provider, "_call_ollama") as local_call, patch.object(kxko, "remember"), patch("builtins.print"):
            result = provider.generate_json("system", {"instruction": "Create a Blender 3D model"}, required_fields=("goal", "summary"))
        self.assertEqual(result, expected)
        claude_call.assert_called_once()
        local_call.assert_not_called()

    def test_routine_task_stays_local_first(self):
        provider = kxko.AIProvider(self.config())
        expected = {"goal": "routine", "summary": "done"}
        with patch.object(provider, "_call_ollama", return_value=expected) as local_call, patch.object(provider, "_call_openai") as openai_call, patch.object(kxko, "remember"), patch("builtins.print"):
            result = provider.generate_json("system", {"task": "Check the next scheduled cycle"}, required_fields=("goal", "summary"))
        self.assertEqual(result, expected)
        local_call.assert_called_once()
        openai_call.assert_not_called()

    def test_reports_all_provider_failures_without_claiming_success(self):
        provider = kxko.AIProvider(self.config())
        with patch.object(provider, "_call_ollama", side_effect=TimeoutError("local timeout")), \
             patch.object(provider, "_call_openai", side_effect=TimeoutError("openai timeout")), \
             patch.object(provider, "_call_anthropic", side_effect=TimeoutError("claude timeout")), \
             patch.object(kxko, "remember"), \
             patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "All configured AI providers failed"):
                provider.generate_json("system", {}, required_fields=("goal", "summary"))

    def test_disabled_fallback_uses_only_primary_provider(self):
        config = self.config()
        config["ai_fallback"]["enabled"] = False
        provider = kxko.AIProvider(config)
        expected = {"goal": "local", "summary": "ok"}
        with patch.object(provider, "_call_ollama", return_value=expected) as local_call, \
             patch.object(provider, "_call_openai") as openai_call, \
             patch.object(kxko, "remember"), \
             patch("builtins.print"):
            result = provider.generate_json("system", {}, required_fields=("goal", "summary"))
        self.assertEqual(result, expected)
        local_call.assert_called_once()
        openai_call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
