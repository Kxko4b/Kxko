import unittest

import sync_service


class FakeProcess:
    def __init__(self, returncode=None):
        self.returncode = returncode

    def poll(self):
        return self.returncode


class ManagedAgentRestartTests(unittest.TestCase):
    def test_paused_update_reloads_supervisor_without_resuming_agent(self):
        self.assertTrue(sync_service.should_reload_recovery_supervisor_after_sync(True, True))
        self.assertFalse(sync_service.should_reload_recovery_supervisor_after_sync(True, False))
        self.assertFalse(sync_service.should_reload_recovery_supervisor_after_sync(False, True))

    def test_missing_agent_needs_start(self):
        self.assertTrue(sync_service.managed_agent_needs_start(None))

    def test_exited_agent_needs_restart(self):
        self.assertTrue(sync_service.managed_agent_needs_start(FakeProcess(1)))

    def test_running_agent_is_not_restarted(self):
        self.assertFalse(sync_service.managed_agent_needs_start(FakeProcess(None)))


if __name__ == "__main__":
    unittest.main()
