import unittest

from kxko_runtime.resources import ResourceRecoveryGuard, ResourceSnapshot


class ResourceRecoveryGuardTests(unittest.TestCase):
    def test_wait_state_survives_multiple_dispatch_checks(self):
        guard = ResourceRecoveryGuard(healthy_samples_required=2)
        critical = ResourceSnapshot(memory_percent=99.0, available_memory_mb=120)
        healthy = ResourceSnapshot(memory_percent=80.0, available_memory_mb=2400)

        blocked = guard.check(critical)
        self.assertFalse(blocked["allow_work"])
        self.assertEqual(blocked["reason"], "critical_windows_memory_pressure")

        first_healthy = guard.check(healthy)
        self.assertFalse(first_healthy["allow_work"])
        self.assertEqual(first_healthy["reason"], "confirming_windows_memory_recovery")
        self.assertEqual(first_healthy["healthy_samples"], 1)

        # A second call represents a later persistent-runtime dispatch.
        recovered = guard.check(healthy)
        self.assertTrue(recovered["allow_work"])
        self.assertTrue(recovered["recovered"])
        self.assertFalse(guard.waiting)

    def test_new_memory_pressure_resets_recovery_confirmation(self):
        guard = ResourceRecoveryGuard(healthy_samples_required=2)
        critical = ResourceSnapshot(memory_percent=99.0, available_memory_mb=100)
        healthy = ResourceSnapshot(memory_percent=80.0, available_memory_mb=2400)

        guard.check(critical)
        self.assertFalse(guard.check(healthy)["allow_work"])
        restarted_pressure = guard.check(critical)
        self.assertFalse(restarted_pressure["allow_work"])
        self.assertEqual(restarted_pressure["reason"], "critical_windows_memory_pressure")
        self.assertEqual(guard.healthy_samples, 0)

        self.assertFalse(guard.check(healthy)["allow_work"])
        self.assertTrue(guard.check(healthy)["allow_work"])

    def test_healthy_machine_is_not_delayed(self):
        guard = ResourceRecoveryGuard()
        result = guard.check(
            ResourceSnapshot(memory_percent=45.0, available_memory_mb=8000)
        )
        self.assertTrue(result["allow_work"])
        self.assertFalse(result["recovered"])


if __name__ == "__main__":
    unittest.main()
