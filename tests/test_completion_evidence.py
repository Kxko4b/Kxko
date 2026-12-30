import json
import unittest

from kxko_domains.completion import has_work_evidence


def tool(name, content):
    return {"role": "tool", "name": name, "content": content}


class CompletionEvidenceTests(unittest.TestCase):
    def test_marking_the_goal_complete_is_not_evidence(self):
        self.assertFalse(has_work_evidence([tool("complete_goal", "Goal completed.")]))

    def test_failed_or_deferred_work_is_not_evidence(self):
        self.assertFalse(has_work_evidence([
            tool("roblox_studio", json.dumps({"success": False})),
            tool("write_file", json.dumps({"status": "deferred"})),
            tool("read_file", "File does not exist."),
        ]))

    def test_successful_work_is_evidence(self):
        self.assertTrue(has_work_evidence([
            tool("write_file", json.dumps({"success": True})),
            tool("complete_goal", "Goal completed."),
        ]))


if __name__ == "__main__":
    unittest.main()
