"""Event-driven runtime primitives for Kxko's persistent agent.

This module deliberately does not own task planning. It provides a small,
testable supervisor loop that wakes for owner events, stop requests, or a
bounded health-check interval instead of forcing work into fixed cycles.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class RuntimeStep:
    """Outcome of one supervisor dispatch."""
    worked: bool = False
    blocked_until: Optional[float] = None
    reason: str = ""


class PersistentRuntime:
    """Event-driven host loop around an existing persistent task executor.

    `dispatch` should drain urgent owner/control events first, then advance
    the current persistent task by one meaningful unit. It must return quickly
    when waiting on an external approval/provider. The runtime itself never
    chooses or rewrites the task.
    """

    def __init__(
        self,
        dispatch: Callable[[], RuntimeStep],
        *,
        stop_event: threading.Event,
        wake_event: Optional[threading.Event] = None,
        health_interval: float = 15.0,
        idle_interval: float = 2.0,
        max_backoff: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        wait: Optional[Callable[[threading.Event, float], bool]] = None,
    ) -> None:
        self.dispatch = dispatch
        self.stop_event = stop_event
        self.wake_event = wake_event or threading.Event()
        self.health_interval = max(1.0, float(health_interval))
        self.idle_interval = max(0.1, float(idle_interval))
        self.max_backoff = max(self.idle_interval, float(max_backoff))
        self.clock = clock
        self.wait = wait or (lambda event, timeout: event.wait(timeout))
        self._failure_backoff = self.idle_interval

    def wake(self) -> None:
        """Wake the host immediately after an owner message or external event."""
        self.wake_event.set()

    def run(self, *, max_dispatches: Optional[int] = None) -> int:
        """Run until stopped; return the number of dispatches performed."""
        dispatches = 0
        next_health_check = self.clock() + self.health_interval
        while not self.stop_event.is_set():
            if max_dispatches is not None and dispatches >= max_dispatches:
                break
            self.wake_event.clear()
            try:
                outcome = self.dispatch()
                dispatches += 1
                if not isinstance(outcome, RuntimeStep):
                    raise TypeError("dispatch must return RuntimeStep")
                self._failure_backoff = self.idle_interval
                now = self.clock()
                if outcome.blocked_until is not None:
                    delay = max(0.0, outcome.blocked_until - now)
                elif outcome.worked:
                    delay = 0.0
                else:
                    delay = min(self.idle_interval, max(0.0, next_health_check - now))
                if now >= next_health_check:
                    next_health_check = now + self.health_interval
                    delay = 0.0
            except Exception:
                # A dispatch failure must not kill the host supervisor. Keep
                # backoff bounded and allow wake()/stop to interrupt the wait.
                delay = self._failure_backoff
                self._failure_backoff = min(
                    self.max_backoff, max(self.idle_interval, self._failure_backoff * 2)
                )
            if delay > 0 and not self.stop_event.is_set():
                self.wait(self.wake_event, delay)
        return dispatches
