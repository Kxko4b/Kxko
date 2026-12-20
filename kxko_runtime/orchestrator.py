"""Bounded multi-step execution with durable checkpoints and verification gates."""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class StepResult:
    """Result returned by a step function during orchestrated execution."""
    value: Any = None
    complete: bool = False
    verified: bool = False
    retryable: bool = False
    summary: str = ""
    state: dict[str, Any] = field(default_factory=dict)


class ExecutionOrchestrator:
    """Run meaningful task steps in one session rather than one action per poll.

    Executes a sequence of steps with checkpointing between each step.
    Steps can be verified before completion, and the orchestrator handles
    pausing, retrying, and completing tasks based on step results.

    The orchestrator maintains task state in a journal, allowing resumption
    after interruptions or model restarts.
    """

    def __init__(self, journal, *, max_steps: int = 8):
        self.journal = journal
        self.max_steps = max(1, min(32, int(max_steps)))

    def run(self, task_id: str, step_fn: Callable[[dict[str, Any]], StepResult],
            *, should_stop=lambda: False) -> dict[str, Any]:
        """Execute steps for a task until completion, pause, or error.

        Args:
            task_id: The unique identifier of the task to run.
            step_fn: A function that takes the current state and returns a StepResult.
            should_stop: An optional callable that returns True if the task should be paused.

        Returns:
            A dict with status, steps completed, and final state.
        """
        task = self.journal.get(task_id)
        if task is None:
            raise KeyError(task_id)
        state = dict(task["checkpoint"])
        if task["status"] != "active":
            return {"status": task["status"], "steps": 0, "state": state}
        completed_steps = 0
        for _ in range(self.max_steps):
            if should_stop():
                self.journal.set_status(task_id, "paused")
                return {"status": "paused", "steps": completed_steps, "state": state}
            result = step_fn(state)
            if not isinstance(result, StepResult):
                raise TypeError("step_fn must return StepResult")
            state.update(result.state)
            completed_steps += 1
            self.journal.checkpoint(
                task_id,
                current_step=int(task["current_step"]) + completed_steps,
                state=state,
                attempts=int(task["attempts"]) + completed_steps,
            )
            if result.complete:
                if not result.verified:
                    self.journal.set_status(task_id, "paused", "completion_not_verified")
                    return {"status": "paused", "steps": completed_steps, "state": state}
                self.journal.set_status(task_id, "completed")
                return {"status": "completed", "steps": completed_steps, "state": state}
            if not result.retryable and not result.complete:
                self.journal.set_status(task_id, "paused", "step_blocked")
                return {"status": "paused", "steps": completed_steps, "state": state}
        return {"status": "active", "steps": completed_steps, "state": state}