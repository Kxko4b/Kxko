"""Regression tests for owner-requested work durations."""

import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kxko_runtime.agent import ContinuousToolAgent
from kxko_runtime.work_budget import (
    WorkBudget,
    parse_work_budget,
    resume_or_create_work_budget,
)


class WorkBudgetParsingTests(unittest.TestCase):
    def test_explicit_hours_are_parsed(self):
        budget = parse_work_budget("Work on the train station for 3 hours.")
        self.assertIsNotNone(budget)
        self.assertAlmostEqual(budget.requested_seconds, 3 * 3600, delta=1)

    def test_minutes_and_word_numbers_are_parsed(self):
        budget = parse_work_budget("Spend ninety minutes? No: spend 90 minutes on the UI.")
        self.assertIsNotNone(budget)
        self.assertAlmostEqual(budget.requested_seconds, 90 * 60, delta=1)

        spelled = parse_work_budget("Please keep building the game for two hours.")
        self.assertIsNotNone(spelled)
        self.assertAlmostEqual(spelled.requested_seconds, 2 * 3600, delta=1)

    def test_end_time_is_parsed_as_today_or_tomorrow(self):
        now = time.mktime((2026, 12, 15, 9, 0, 0, 0, 0, -1))
        budget = parse_work_budget(
            "Keep improving the level until 18:00.", now=now
        )
        self.assertIsNotNone(budget)
        self.assertGreater(budget.ends_at, now)
        self.assertAlmostEqual(budget.ends_at - now, 9 * 3600, delta=5)

    def test_passing_mentions_are_not_work_instructions(self):
        for text in (
            "The video is 3 hours long, can you summarise it?",
            "Remind me in 2 hours.",
            "Sleep for 8 hours.",
            "Wait 10 minutes before retrying.",
            "No duration here at all.",
        ):
            self.assertIsNone(parse_work_budget(text), msg=text)

    def test_duration_and_end_time_use_the_later_boundary(self):
        now = time.mktime((2026, 12, 15, 9, 0, 0, 0, 0, -1))
        budget = parse_work_budget(
            "Work on the model for 3 hours, until 18:00.", now=now
        )
        self.assertIsNotNone(budget)
        self.assertAlmostEqual(budget.ends_at - now, 9 * 3600, delta=5)

    def test_saved_budget_survives_resume_and_new_duration_replaces_it(self):
        now = time.time()
        first = parse_work_budget("Work on the model for 3 hours.", now=now)
        saved = first.to_state()
        resumed = resume_or_create_work_budget(
            "Work on the model for 3 hours.", saved, now=now + 600
        )
        self.assertEqual(resumed.ends_at, first.ends_at)
        self.assertEqual(resumed.started_at, first.started_at)

        replaced = resume_or_create_work_budget(
            "Actually work on the model for 5 hours.", saved, now=now + 600
        )
        self.assertAlmostEqual(replaced.requested_seconds, 5 * 3600, delta=1)
        self.assertGreater(replaced.ends_at, resumed.ends_at)

    def test_invalid_saved_state_is_ignored(self):
        budget = resume_or_create_work_budget(
            "Work on it for 1 hour.",
            {"started_at": "bad", "ends_at": None, "instruction": "x"},
        )
        self.assertIsNotNone(budget)


def _final(text="done"):
    return {
        "message": {"role": "assistant", "content": text},
        "model": "test-model",
        "finish_reason": "stop",
    }


def _tool_call(call_id="call-1"):
    return {
        "message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'},
            }],
        },
        "model": "test-model",
        "finish_reason": "tool_calls",
    }


class AgentWorkBudgetTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.lessons = str(Path(self._tmp.name) / "lessons.jsonl")

    def _budget(self, seconds_from_now):
        now = time.time()
        return WorkBudget(
            instruction="work on it for a while",
            started_at=now - 60,
            ends_at=now + seconds_from_now,
            requested_seconds=3600,
            source="for an hour",
        )

    def _agent(self, transport, **kwargs):
        return ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda name, arguments: {"success": True},
            learning_memory_path=self.lessons,
            **kwargs,
        )

    def test_premature_completion_is_refused_until_the_window_elapses(self):
        requests = []

        def transport(messages, tools, model):
            requests.append(list(messages))
            return _final("All done.")

        agent = self._agent(
            transport,
            work_budget=self._budget(3600),
            work_budget_nudge_limit=2,
        )
        result = agent.run(system_prompt="s", task="Work on the model for an hour.")
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "owner_work_duration_unmet_no_progress")
        self.assertEqual(len(requests), 3)
        self.assertIn(
            "OWNER WORK DURATION NOT MET",
            requests[1][-1]["content"],
        )
        self.assertIn("OWNER WORK DURATION:", requests[0][0]["content"])

    def test_completion_is_allowed_once_the_window_has_elapsed(self):
        agent = self._agent(
            lambda messages, tools, model: _final("Finished."),
            work_budget=self._budget(-5),
        )
        result = agent.run(system_prompt="s", task="Work on the model for an hour.")
        self.assertEqual(result.status, "completed")

    def test_tool_work_resets_the_premature_completion_counter(self):
        calls = {"count": 0}

        def transport(messages, tools, model):
            calls["count"] += 1
            if calls["count"] == 1:
                return _tool_call()
            return _final("Done.")

        agent = self._agent(
            transport,
            work_budget=self._budget(3600),
            work_budget_nudge_limit=1,
        )
        result = agent.run(system_prompt="s", task="Work on the model for an hour.")
        # Call 1 does real work; call 2 is refused once; call 3 hits the limit.
        self.assertEqual(calls["count"], 3)
        self.assertEqual(result.status, "paused")

    def test_task_without_a_duration_is_unchanged(self):
        agent = self._agent(lambda messages, tools, model: _final("Done."))
        result = agent.run(system_prompt="s", task="Fix the typo in the README.")
        self.assertEqual(result.status, "completed")


if __name__ == "__main__":
    unittest.main()
