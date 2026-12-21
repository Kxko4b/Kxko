import threading
import unittest

from kxko_runtime.persistent_runtime import PersistentRuntime, RuntimeStep


class PersistentRuntimeTests(unittest.TestCase):
    def test_runs_until_stop_and_counts_dispatches(self):
        stop = threading.Event()
        calls = []

        def dispatch():
            calls.append(1)
            if len(calls) == 3:
                stop.set()
            return RuntimeStep(worked=True)

        runtime = PersistentRuntime(dispatch, stop_event=stop)
        self.assertEqual(runtime.run(), 3)

    def test_wake_interrupts_idle_wait(self):
        stop = threading.Event()
        wake = threading.Event()
        calls = []

        def dispatch():
            calls.append(1)
            if len(calls) == 1:
                wake.set()
                return RuntimeStep(worked=False)
            stop.set()
            return RuntimeStep(worked=True)

        runtime = PersistentRuntime(
            dispatch,
            stop_event=stop,
            wake_event=wake,
            idle_interval=10,
        )
        self.assertEqual(runtime.run(), 2)

    def test_rejects_invalid_dispatch_result_and_recovers(self):
        stop = threading.Event()
        calls = []
        errors = []

        def dispatch():
            calls.append(1)
            if len(calls) == 1:
                return None
            stop.set()
            return RuntimeStep(worked=True)

        runtime = PersistentRuntime(
            dispatch,
            stop_event=stop,
            on_error=errors.append,
            wait=lambda event, timeout: False,
        )
        self.assertEqual(runtime.run(), 2)
        self.assertEqual(runtime.error_count, 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(runtime.last_error, TypeError)

    def test_successful_dispatch_has_a_minimum_yield(self):
        stop = threading.Event()
        calls = []
        waits = []

        def dispatch():
            calls.append(1)
            if len(calls) == 2:
                stop.set()
            return RuntimeStep(worked=True)

        def wait(event, timeout):
            waits.append(timeout)
            event.set()
            return True

        runtime = PersistentRuntime(
            dispatch,
            stop_event=stop,
            success_interval=0.08,
            wait=wait,
        )
        self.assertEqual(runtime.run(), 2)
        self.assertGreaterEqual(waits[0], 0.08)

    def test_should_stop_callback_ends_runtime(self):
        calls = []

        def dispatch():
            calls.append(1)
            return RuntimeStep(worked=True)

        runtime = PersistentRuntime(
            dispatch,
            stop_event=threading.Event(),
        )
        self.assertEqual(runtime.run(should_stop=lambda: len(calls) >= 1), 1)

    def test_dispatch_limit_does_not_wait_after_final_dispatch(self):
        calls = []
        waits = []

        def dispatch():
            calls.append(1)
            return RuntimeStep(worked=True)

        runtime = PersistentRuntime(
            dispatch,
            stop_event=threading.Event(),
            wait=lambda event, timeout: waits.append(timeout) or False,
        )
        self.assertEqual(runtime.run(max_dispatches=2), 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(waits), 1)


if __name__ == "__main__":
    unittest.main()
