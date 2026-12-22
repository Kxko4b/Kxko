import tempfile
import unittest
from pathlib import Path

from kxko_learning import LearningStore, execution_reward


class LearningStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = LearningStore(Path(self.temp.name) / "learning.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_tool_success_is_small_execution_reward_not_quality_claim(self):
        self.assertEqual(execution_reward({"success": True}), (1.0, "tool_execution"))
        self.assertEqual(execution_reward({"success": False}), (-2.0, "tool_execution"))
        self.assertEqual(execution_reward({"status": "pending"}), (0.0, "tool_execution_uncertain"))

    def test_records_tool_outcome_without_storing_action_arguments(self):
        item_id = self.store.record_tool_result(
            {"type": "blender_edit", "arguments": {"secret": "private-value"}},
            {"success": True, "message": "mesh updated"},
            task_id="goal-123",
        )
        row = self.store.recent()[0]
        self.assertEqual(item_id, row["id"])
        self.assertEqual(row["tool_name"], "blender_edit")
        self.assertEqual(row["reward"], 1.0)
        self.assertEqual(row["task_id"], "goal-123")
        self.assertNotIn("private-value", str(row))

    def test_explicit_feedback_is_separate_and_exportable(self):
        item_id = self.store.record_tool_result(
            {"type": "create_mesh"}, {"success": True}
        )
        self.store.record_feedback(item_id, -1, "The result was visually wrong.")
        candidates = self.store.export_preference_candidates()
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["reward"], -10.0)
        self.assertEqual(candidates[0]["reward_source"], "explicit_feedback") if "reward_source" in candidates[0] else None

    def test_quality_assessment_is_separate_and_confidence_gated(self):
        weak = self.store.record_quality_assessment("blender", {
            "status": "analysed",
            "report": {"overall_score": 2, "verdict": "fail", "confidence": "low",
                       "summary": "Insufficient view."},
        })
        strong = self.store.record_quality_assessment("blender", {
            "status": "analysed",
            "report": {"overall_score": 2, "verdict": "fail", "confidence": "high",
                       "summary": "Cab geometry is incorrect.",
                       "critical_issues": ["Cab is missing."],
                       "next_actions": ["Rebuild cab."]},
        })
        self.assertIsNotNone(weak)
        self.assertIsNotNone(strong)
        rows = self.store.recent()
        self.assertEqual(rows[0]["reward_source"], "vision_critic")
        self.assertEqual(rows[0]["reward"], -6.0)
        self.assertEqual(rows[1]["reward"], 0.0)

    def test_quality_assessment_ignores_unavailable_or_invalid_scores(self):
        self.assertIsNone(self.store.record_quality_assessment("blender", {
            "status": "unavailable", "reason": "Ollama offline"
        }))
        self.assertIsNone(self.store.record_quality_assessment("blender", {
            "status": "analysed",
            "report": {"overall_score": "bad", "confidence": "high"},
        }))

    def test_feedback_requires_existing_id_and_valid_rating(self):
        with self.assertRaises(ValueError):
            self.store.record_feedback(999, 1)
        item_id = self.store.record_tool_result({"type": "inspect"}, {})
        with self.assertRaises(ValueError):
            self.store.record_feedback(item_id, 5)


if __name__ == "__main__":
    unittest.main()
