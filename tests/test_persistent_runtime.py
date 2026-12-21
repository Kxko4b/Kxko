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

        def dispatch():
            calls.append(1)
            if len(calls) == 1:
                return None
            stop.set()
            return RuntimeStep(worked=True)

        runtime = PersistentRuntime(
            dispatch,
            stop_event=stop,
            wait=lambda event, timeout: False,
        )
        self.assertEqual(runtime.run(), 2)


if __name__ == "__main__":
    unittest.main()
