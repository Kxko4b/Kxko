import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko
from kxko_runtime.resources import ResourcePlan, ResourceSnapshot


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


    def test_nvidia_is_only_invoked_for_explicit_problem_escalation(self):
        provider = kxko.AIProvider(self.config())
        diagnostic = {
            "root_cause": "dependency missing",
            "diagnosis": "Import failed",
            "repair": "Install the dependency",
            "verification": "Run the import test",
        }
        failure = {
            "kind": "development_debugging_request",
            "error": "ModuleNotFoundError",
            "explicit_owner_request": True,
        }
        with patch.object(provider, "_call_openrouter_assist", return_value=diagnostic) as gateway:
            result = provider.escalate_problem(failure)
        self.assertEqual(result, diagnostic)
        args, kwargs = gateway.call_args
        self.assertEqual(args[1], failure)
        self.assertEqual(args[3], ("root_cause", "diagnosis", "repair", "verification"))
        self.assertEqual(kwargs["task"], "problem_escalation")
        self.assertNotIn("NVIDIA_RECOVERY_AVAILABLE", vars(kxko))

    def test_nvidia_escalation_rejects_automatic_failures(self):
        provider = kxko.AIProvider(self.config())
        with self.assertRaisesRegex(PermissionError, "explicit owner-authorized"):
            provider.escalate_problem({
                "kind": "tool_execution_failure",
                "error": "Studio plugin failed",
            })

    def test_critical_memory_engineering_route_uses_compact_decision_model(self):
        provider = kxko.AIProvider(self.config())
        expected = {
            "goal": "Continue Roblox development",
            "summary": "Inspect the live game hierarchy.",
            "action": {
                "type": "roblox_studio",
                "operation": "explorer",
                "arguments": "{}",
            },
        }
        critical_plan = ResourcePlan(1, False, "critical memory pressure")
        with patch.object(provider, "_call_openrouter_assist", side_effect=TimeoutError("gateway cooling down")), \
             patch.object(provider, "_call_ollama", return_value=expected) as local_call, \
             patch.object(kxko.ResourcePolicy, "plan", return_value=critical_plan), \
             patch.object(kxko.ResourceSnapshot, "capture", return_value=ResourceSnapshot(0, 98, 256, False, 0)), \
             patch.object(kxko, "remember"), patch("builtins.print"):
            result = provider.generate_json(
                "system",
                {"instruction": "Develop the Roblox game in the existing Place1"},
                required_fields=("goal", "summary", "action"),
            )
        self.assertEqual(result, expected)
        local_call.assert_called_once()
        self.assertEqual(local_call.call_args.args[4], provider.decision_model)
        self.assertNotEqual(provider.decision_model, provider.coding_model)

    def test_malformed_roblox_action_is_rejected_before_provider_success(self):
        provider = kxko.AIProvider(self.config())
        malformed = {
            "goal": "Continue Roblox development",
            "summary": "Write the script.",
            "action": {"type": "roblox_studio", "operation": "write_script"},
        }
        with self.assertRaisesRegex(ValueError, "missing fields: arguments"):
            provider._validate_result(malformed, ("goal", "summary", "action"))

    def test_existing_default_provider_orders_migrate_to_openrouter(self):
        old_fallback = {
            "provider_order": ["ollama", "openai", "anthropic"],
            "complex_task_provider_order": ["openai", "anthropic", "ollama"],
        }
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text(
                json.dumps({"ai_fallback": old_fallback}),
                encoding="utf-8"
            )
            loaded = kxko.load_config(config_path)
        self.assertEqual(loaded["ai_fallback"]["provider_order"], ["ollama"])
        self.assertEqual(
            loaded["ai_fallback"]["complex_task_provider_order"],
            ["openrouter_assist", "ollama"]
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
