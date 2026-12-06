import os
import tempfile
import unittest

import sync_service


class FakeProcess:
    def __init__(self, returncode=None):
        self.returncode = returncode

    def poll(self):
        return self.returncode


class ManagedAgentRestartTests(unittest.TestCase):
    def test_live_supervisor_with_stale_log_is_detected(self):
        with tempfile.NamedTemporaryFile() as log:
            os.utime(log.name, (1000, 1000))
            self.assertTrue(sync_service.recovery_supervisor_is_stale(
                FakeProcess(None), sync_service.Path(log.name), 0,
                now_monotonic=1000, now_wall=2000, stale_after=900,
            ))

    def test_live_supervisor_with_recent_log_is_not_stale(self):
        with tempfile.NamedTemporaryFile() as log:
            os.utime(log.name, (1950, 1950))
            self.assertFalse(sync_service.recovery_supervisor_is_stale(
                FakeProcess(None), sync_service.Path(log.name), 0,
                now_monotonic=1000, now_wall=2000, stale_after=900,
            ))

    def test_exited_supervisor_is_not_reported_as_stale(self):
        self.assertFalse(sync_service.recovery_supervisor_is_stale(
            FakeProcess(1), sync_service.Path("missing-supervisor.log"), 0,
            now_monotonic=1000, now_wall=2000, stale_after=900,
        ))

    def test_any_successful_update_reloads_supervisor_without_changing_agent_pause_state(self):
        self.assertTrue(sync_service.should_reload_recovery_supervisor_after_sync(True, True))
        self.assertTrue(sync_service.should_reload_recovery_supervisor_after_sync(True, False))
        self.assertFalse(sync_service.should_reload_recovery_supervisor_after_sync(False, True))

    def test_missing_agent_needs_start(self):
        self.assertTrue(sync_service.managed_agent_needs_start(None))

    def test_exited_agent_needs_restart(self):
        self.assertTrue(sync_service.managed_agent_needs_start(FakeProcess(1)))

    def test_running_agent_is_not_restarted(self):
        self.assertFalse(sync_service.managed_agent_needs_start(FakeProcess(None)))


if __name__ == "__main__":
    unittest.main()
