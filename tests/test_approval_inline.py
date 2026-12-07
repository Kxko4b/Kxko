# Focused regression tests for the automatic-approval tool execution contract.
import unittest

from kxko_runtime.agent import ActionToolAdapter


class InlineApprovalExecutionTests(unittest.TestCase):
    def test_after_execute_hook_receives_claimed_permission_and_real_result(self):
        calls = []
        decision = {
            "proceed": True,
            "automatic_permission_claimed": True,
            "permission_request_id": "permission-row-1",
        }
        adapter = ActionToolAdapter(
            action_fields={"read_file": {"path"}},
            validate_action=lambda action: None,
            execute_action=lambda action: {"success": True, "content": "actual file result"},
            preflight=lambda action: decision,
            after_execute=lambda metadata, action, result: calls.append((metadata, action, result)),
        )

        result = adapter.execute("read_file", {"path": "notes.txt"})

        self.assertEqual(result, {"success": True, "content": "actual file result"})
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][0]["automatic_permission_claimed"])
        self.assertEqual(calls[0][0]["permission_request_id"], "permission-row-1")
        self.assertEqual(calls[0][1]["path"], "notes.txt")
        self.assertEqual(calls[0][2], result)

    def test_after_execute_hook_is_not_called_when_preflight_blocks(self):
        calls = []
        adapter = ActionToolAdapter(
            action_fields={"read_file": {"path"}},
            validate_action=lambda action: None,
            execute_action=lambda action: self.fail("blocked action must not execute"),
            preflight=lambda action: {"proceed": False, "reason": "blocked"},
            after_execute=lambda *args: calls.append(args),
        )

        result = adapter.execute("read_file", {"path": "notes.txt"})

        self.assertFalse(result["success"])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
