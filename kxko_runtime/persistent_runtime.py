"""Event-driven host runtime for Kxko's persistent task executor.

The runtime owns cadence, wake-ups, bounded recovery and shutdown. It does not
select goals or reset task state; durable task planning/checkpoints stay in the
existing agent and journal.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class RuntimeStep:
    """Outcome of one dispatch.

    blocked_until is an absolute value from time.monotonic(), not wall-clock
    time. A wake event may interrupt this wait when an owner message arrives.
    """
    worked: bool = False
    blocked_until: Optional[float] = None
    reason: str = ""


class PersistentRuntime:
    """Event-driven supervisor around a persistent task dispatcher.

    Dispatch must drain urgent owner/control events before advancing the active
    task. The dispatcher owns task selection and checkpointing; this class only
    decides when to call it again.
    """

    def __init__(
        self,
        dispatch: Callable[[], RuntimeStep],
        *,
        stop_event: threading.Event,
        wake_event: Optional[threading.Event] = None,
        health_interval: float = 15.0,
        idle_interval: float = 2.0,
        success_interval: float = 0.1,
        max_backoff: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        wait: Optional[Callable[[threading.Event, float], bool]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
    ) -> None:
        self.dispatch = dispatch
        self.stop_event = stop_event
        self.wake_event = wake_event or threading.Event()
        self.health_interval = max(1.0, float(health_interval))
        self.idle_interval = max(0.1, float(idle_interval))
        self.success_interval = max(0.01, float(success_interval))
        self.max_backoff = max(self.idle_interval, float(max_backoff))
        self.clock = clock
        self.wait = wait or (lambda event, timeout: event.wait(timeout))
        self.on_error = on_error
        self._failure_backoff = self.idle_interval
        self.error_count = 0
        self.last_error: Optional[Exception] = None

    def wake(self) -> None:
        """Wake the host immediately after an owner or external event."""
        self.wake_event.set()

    def run(
        self,
        *,
        max_dispatches: Optional[int] = None,
        should_stop: Optional[Callable[[], bool]] = None,
    ) -> int:
        """Run until stopped; return the number of dispatches performed."""
        if max_dispatches is not None and max_dispatches < 0:
            raise ValueError("max_dispatches cannot be negative")

        def stopping() -> bool:
            return self.stop_event.is_set() or bool(should_stop and should_stop())

        dispatches = 0
        next_health_check = self.clock() + self.health_interval
        while not stopping():
            if max_dispatches is not None and dispatches >= max_dispatches:
                break

            # Clear before dispatch. If an event arrives during dispatch it
            # remains set and interrupts the following wait. Events persisted
            # before this point are still visible to dispatch's durable inbox
            # check, so clearing cannot discard the underlying owner message.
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
                    delay = self.success_interval
                else:
                    delay = self.idle_interval
            except Exception as error:
                dispatches += 1
                self.last_error = error
                self.error_count += 1
                if self.on_error is not None:
                    try:
                        self.on_error(error)
                    except Exception:
                        logging.getLogger(__name__).exception(
                            "Persistent runtime error callback failed"
                        )
                else:
                    logging.getLogger(__name__).exception(
                        "Persistent runtime dispatch failed"
                    )
                delay = self._failure_backoff
                self._failure_backoff = min(
                    self.max_backoff,
                    max(self.idle_interval, self._failure_backoff * 2),
                )

            if max_dispatches is not None and dispatches >= max_dispatches:
                break
            if stopping():
                break

            now = self.clock()
            if now >= next_health_check:
                next_health_check = now + self.health_interval
                delay = 0.0
            else:
                delay = min(delay, max(0.0, next_health_check - now))

            if delay > 0:
                self.wait(self.wake_event, delay)

        return dispatches
