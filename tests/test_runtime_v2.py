import builtins
import tempfile
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

from kxko_runtime.agent import ContinuousToolAgent
from kxko_runtime.journal import TaskJournal
from kxko_runtime.orchestrator import ExecutionOrchestrator, StepResult
from kxko_runtime.resources import ResourcePolicy, ResourceSnapshot
from kxko_runtime.router import provider_order_for, route_profile_for


class RouterTests(unittest.TestCase):
    def test_owner_decisions_skip_paid_hosted_reasoner_by_default(self):
        profile = route_profile_for('owner', {'message': 'please continue'}, ('goal', 'summary', 'action'))
        order = provider_order_for(profile=profile, configured_primary='ollama', configured_order=['ollama'], complex_order=['openrouter_assist', 'ollama'], has_anthropic_key=True)
        self.assertEqual(order[0], 'openrouter_assist')
        self.assertNotIn('anthropic_fast', order)
        self.assertNotIn('anthropic_reasoning', order)
        self.assertNotIn('nvidia_escalation', order)

    def test_owner_decisions_never_opt_into_disabled_anthropic_reasoner(self):
        profile = route_profile_for('owner', {'message': 'please continue'}, ('goal', 'summary', 'action'))
        order = provider_order_for(profile=profile, configured_primary='ollama', configured_order=['ollama'], complex_order=['openrouter_assist', 'ollama'], has_anthropic_key=True, allow_paid=True)
        self.assertEqual(order[0], 'openrouter_assist')
        self.assertNotIn('anthropic', order)
        self.assertNotIn('anthropic_fast', order)
        self.assertNotIn('anthropic_reasoning', order)
        self.assertNotIn('nvidia_escalation', order)

    def test_engineering_uses_coding_specialist_after_hosted(self):
        profile = route_profile_for('', 'debug this Python function', ('goal', 'summary', 'action'))
        order = provider_order_for(profile=profile, configured_primary='ollama', configured_order=['ollama'], complex_order=['openrouter_assist', 'ollama'], has_anthropic_key=False)
        self.assertEqual(profile, 'engineering')
        reasoning = provider_order_for(profile=profile, configured_primary='ollama', configured_order=['ollama'], complex_order=[], has_anthropic_key=True)
        self.assertEqual(reasoning[0], 'openrouter_assist')
        self.assertNotIn('anthropic_reasoning', reasoning)
        paid_reasoning = provider_order_for(profile=profile, configured_primary='ollama', configured_order=['ollama'], complex_order=[], has_anthropic_key=True, allow_paid=True)
        self.assertEqual(paid_reasoning[0], 'openrouter_assist')
        self.assertNotIn('anthropic', paid_reasoning)
        self.assertNotIn('anthropic_fast', paid_reasoning)
        self.assertNotIn('anthropic_reasoning', paid_reasoning)
        self.assertEqual(order[:2], ['openrouter_assist', 'ollama_coder'])

    def test_fast_tasks_use_local_decision_before_gateway_without_haiku_key(self):
        order = provider_order_for(profile='fast', configured_primary='ollama', configured_order=['ollama'], complex_order=[], has_anthropic_key=False)
        self.assertEqual(order[:2], ['ollama_decision', 'ollama'])

    def test_paid_providers_excluded_from_configured_orders_by_default(self):
        order = provider_order_for(
            profile='engineering', configured_primary='openai', configured_order=['anthropic', 'openai', 'ollama'],
            complex_order=['anthropic_fast', 'openrouter_assist'], has_anthropic_key=True,
        )
        self.assertNotIn('openai', order)
        self.assertNotIn('anthropic', order)
        self.assertNotIn('anthropic_fast', order)
        self.assertIn('openrouter_assist', order)

    def test_evaluation_stays_local(self):
        profile = route_profile_for('', '', ('assessment', 'usefulness', 'next_direction'))
        order = provider_order_for(profile=profile, configured_primary='ollama', configured_order=['ollama'], complex_order=[], has_anthropic_key=True)
        self.assertEqual(order, ['ollama_decision', 'ollama'])

    def test_3d_modelling_routes_to_engineering(self):
        for task in (
            "model a detailed steam locomotive in Blender",
            "improve the 3D mesh and UVs on this asset",
            "build a believable Roblox train station scene",
        ):
            with self.subTest(task=task):
                self.assertEqual(
                    route_profile_for('', task, ('goal', 'summary', 'action')),
                    'engineering',
                )


class PromptCacheTests(unittest.TestCase):
    def _agent(self, folder):
        return ContinuousToolAgent(
            transport=lambda *args, **kwargs: {},
            tools=[],
            execute_tool=lambda *args, **kwargs: {},
            learning_memory_path=str(Path(folder) / "lessons.jsonl"),
        )

    def test_task_memory_stays_out_of_the_cached_system_prefix(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = self._agent(folder)
            agent._task_memory = ["Inspected Place1: 42 parts"]
            messages = [
                {"role": "system", "content": "STABLE SYSTEM PROMPT"},
                {"role": "user", "content": "build the model"},
            ]

            synced = agent._sync_task_memory_prompt([dict(item) for item in messages])
            self.assertEqual(synced[0]["content"], "STABLE SYSTEM PROMPT")
            self.assertEqual(synced[-1]["role"], "system")
            self.assertIn("Inspected Place1: 42 parts", synced[-1]["content"])

            # A second turn must replace the tail block, not accumulate copies,
            # and must never change the cached system prompt again.
            synced.append({"role": "assistant", "content": "working"})
            agent._task_memory.append("Created 8 wheels")
            synced = agent._sync_task_memory_prompt(synced)
            self.assertEqual(synced[0]["content"], "STABLE SYSTEM PROMPT")
            memory_messages = [
                item for item in synced
                if item.get("role") == "system"
                and item.get("content", "").startswith(agent._TASK_MEMORY_START)
            ]
            self.assertEqual(len(memory_messages), 1)
            self.assertIn("Created 8 wheels", memory_messages[0]["content"])

    def test_legacy_memory_block_is_removed_from_system_prompt(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = self._agent(folder)
            agent._task_memory = ["fact one"]
            legacy = (
                "STABLE SYSTEM PROMPT\n\n"
                + agent._TASK_MEMORY_START + "\n- old fact\n" + agent._TASK_MEMORY_END
            )
            synced = agent._sync_task_memory_prompt([{"role": "system", "content": legacy}])
            self.assertEqual(synced[0]["content"], "STABLE SYSTEM PROMPT")
            self.assertIn("fact one", synced[-1]["content"])





class ResourcePolicyTests(unittest.TestCase):
    def test_memory_pressure_serialises_work(self):
        plan = ResourcePolicy().plan(ResourceSnapshot(memory_percent=94, available_memory_mb=700))
        self.assertEqual(plan.max_parallel_tasks, 1)
        self.assertFalse(plan.allow_large_local_model)


    def test_native_meminfo_fallback_detects_pressure_without_psutil(self):
        real_import = builtins.__import__

        def import_without_psutil(name, *args, **kwargs):
            if name == "psutil":
                raise ImportError("psutil intentionally unavailable")
            return real_import(name, *args, **kwargs)

        meminfo = "MemTotal:       16000000 kB\nMemAvailable:    2000000 kB\nMemFree:          500000 kB\n"
        with (
            patch("builtins.__import__", side_effect=import_without_psutil),
            patch("builtins.open", mock_open(read_data=meminfo)),
            patch("kxko_runtime.resources.sys.platform", "linux"),
        ):
            snapshot = ResourceSnapshot.capture()

        self.assertAlmostEqual(snapshot.memory_percent, 87.5)
        self.assertEqual(snapshot.available_memory_mb, 1953)
        plan = ResourcePolicy().plan(snapshot)
        self.assertEqual(plan.max_parallel_tasks, 1)
        self.assertFalse(plan.allow_large_local_model)


    def test_missing_resource_telemetry_defaults_to_serial_execution(self):
        plan = ResourcePolicy().plan(ResourceSnapshot())
        self.assertEqual(plan.max_parallel_tasks, 1)
        self.assertFalse(plan.allow_large_local_model)
        self.assertIn("telemetry unavailable", plan.reason)

    def test_available_resources_allow_bounded_parallelism(self):
        plan = ResourcePolicy(max_parallel_tasks=4).plan(ResourceSnapshot(cpu_percent=25, memory_percent=40, available_memory_mb=12000))
        self.assertEqual(plan.max_parallel_tasks, 4)


class JournalAndOrchestratorTests(unittest.TestCase):
    def test_checkpoints_survive_and_multi_step_run_completes(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = TaskJournal(Path(folder) / 'runtime.db')
            task_id = journal.create('Build a small feature')
            calls = []
            def step(state):
                calls.append(1)
                count = int(state.get('done', 0)) + 1
                return StepResult(value=count, complete=count == 3, verified=count == 3, retryable=count < 3, state={'done': count})
            result = ExecutionOrchestrator(journal, max_steps=5).run(task_id, step)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(result['steps'], 3)
            self.assertEqual(len(calls), 3)
            stored = journal.get(task_id)
            self.assertEqual(stored['checkpoint']['done'], 3)
            self.assertEqual(stored['status'], 'completed')

    def test_blocked_step_pauses_even_when_it_returns_a_value(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = TaskJournal(Path(folder) / 'runtime.db')
            task_id = journal.create('Handle a blocked step')
            result = ExecutionOrchestrator(journal).run(
                task_id, lambda state: StepResult(value=False, retryable=False, summary='blocked')
            )
            self.assertEqual(result['status'], 'paused')
            self.assertEqual(journal.get(task_id)['status'], 'paused')
    def test_unverified_completion_is_not_marked_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = TaskJournal(Path(folder) / 'runtime.db')
            task_id = journal.create('Verify something')
            result = ExecutionOrchestrator(journal).run(task_id, lambda state: StepResult(complete=True, verified=False))
            self.assertEqual(result['status'], 'paused')
            self.assertEqual(journal.get(task_id)['status'], 'paused')


if __name__ == '__main__':
    unittest.main()
