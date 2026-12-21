"""Shared execution budgets for one Kxko cycle or run."""

from __future__ import annotations

import time

from .settings import BudgetExceeded

MAX_ACTIONS_PER_CYCLE = 5


class ExecutionBudget:
    """Shared run/cycle deadline and model/action budgets for one cycle."""

    def __init__(self, limits, run_deadline=None, clock=time.monotonic,
                 max_selected_actions=MAX_ACTIONS_PER_CYCLE):
        self.limits = limits
        self.clock = clock
        self.cycle_deadline = clock() + limits["max_cycle_seconds"]
        self.run_deadline = run_deadline
        self.max_selected_actions = max_selected_actions
        self.model_calls = 0
        self.action_attempts = 0
        self.selected_actions = 0

    def remaining_seconds(self):
        deadlines = [self.cycle_deadline]
        if self.run_deadline is not None:
            deadlines.append(self.run_deadline)
        return min(deadlines) - self.clock()

    def check_time(self):
        remaining = self.remaining_seconds()
        if remaining <= 0:
            raise BudgetExceeded("The cycle or run runtime limit was reached.")
        return remaining

    def begin_model_call(self):
        remaining = self.check_time()
        if self.model_calls >= self.limits["max_model_calls_per_cycle"]:
            raise BudgetExceeded("The per-cycle model-call limit was reached.")
        self.model_calls += 1
        return min(self.limits["model_call_timeout_seconds"], remaining)

    def begin_action_attempt(self):
        self.check_time()
        if self.action_attempts >= self.limits["max_action_attempts_per_cycle"]:
            raise BudgetExceeded("The per-cycle action-attempt limit was reached.")
        self.action_attempts += 1

    def begin_selected_action(self):
        self.check_time()
        if self.selected_actions >= self.max_selected_actions:
            raise BudgetExceeded("The per-cycle selected-action limit was reached.")
        self.selected_actions += 1
