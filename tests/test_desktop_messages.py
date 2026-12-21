import unittest

from kxko_runtime.desktop_messages import (
    classify_desktop_message_intent,
    desktop_message_requests_execution,
    split_desktop_request_body,
)


class DesktopMessageRoutingTests(unittest.TestCase):
    def test_new_wrapper_separates_settings_from_owner_message(self):
        raw = (
            "[Desktop request settings]\nMode: chat.\n"
            "These settings apply to this request only.\n\n"
            "[Attached images — inspect these files]\nC:/workspace/image.png\n\n"
            "[OWNER MESSAGE]\nPlease inspect this website and test the buttons."
        )
        owner, metadata = split_desktop_request_body(raw)
        self.assertEqual(owner, "Please inspect this website and test the buttons.")
        self.assertIn("Mode: chat", metadata)
        self.assertIn("image.png", metadata)

    def test_legacy_wrapper_separates_settings_and_attachment_paths(self):
        raw = (
            "[Desktop request settings]\nMode: chat.\n"
            "These settings apply to this request only.\n\n"
            "[Attached images — inspect these files]\nC:/workspace/image.png\n\n"
            "What is shown in this picture?"
        )
        owner, metadata = split_desktop_request_body(raw)
        self.assertEqual(owner, "What is shown in this picture?")
        self.assertIn("image.png", metadata)

    def test_plain_phone_message_is_unchanged(self):
        owner, metadata = split_desktop_request_body("Please fix the website.")
        self.assertEqual(owner, "Please fix the website.")
        self.assertEqual(metadata, "")

    def test_semantic_classifier_is_used_for_unfamiliar_subjects_and_phrasing(self):
        calls = []

        def fake_generate(system, context, required_fields):
            calls.append((system, context, required_fields))
            return {
                "intent": "execute",
                "confidence": 0.96,
                "reason": "The owner is asking Kxko to create a concrete deliverable.",
            }

        message = "I'd love to see a miniature railway station in that project."
        history = [{"role": "user", "body": "Let's use Blender for the scene."}]
        result = classify_desktop_message_intent(message, history, fake_generate)

        self.assertEqual(result["intent"], "execute")
        self.assertEqual(result["confidence"], 0.96)
        self.assertEqual(calls[0][1]["latest_owner_message"], message)
        self.assertEqual(calls[0][1]["recent_conversation"], history)
        self.assertIn("NO fixed list", calls[0][0])
        self.assertEqual(calls[0][2], ("intent", "confidence", "reason"))

    def test_semantic_classifier_distinguishes_creation_from_how_to(self):
        responses = iter((
            {"intent": "execute", "confidence": 0.99, "reason": "Direct creation request."},
            {"intent": "answer", "confidence": 0.98, "reason": "The owner asks for instructions."},
        ))

        def fake_generate(system, context, required_fields):
            return next(responses)

        creation = classify_desktop_message_intent(
            "Can you model a train in Blender?", [], fake_generate
        )
        how_to = classify_desktop_message_intent(
            "Can you explain how to model a train in Blender?", [], fake_generate
        )
        self.assertEqual(creation["intent"], "execute")
        self.assertEqual(how_to["intent"], "answer")


    def test_direct_task_correction_overrides_a_wrong_semantic_answer_route(self):
        message = "Nono. you should model the BR648 in blender"

        result = classify_desktop_message_intent(
            message,
            [
                {"role": "assistant", "body": "I am working on Roblox Studio."},
                {"role": "user", "body": message},
            ],
            lambda *args, **kwargs: {
                "intent": "answer",
                "confidence": 0.99,
                "reason": "The owner is continuing a conversation.",
            },
        )

        self.assertEqual(result["intent"], "execute")
        self.assertIn("direct owner instruction", result["reason"].lower())
        from kxko_runtime.desktop_messages import (
            desktop_message_has_explicit_action_request,
            desktop_message_is_explicit_task_correction,
        )
        self.assertTrue(desktop_message_has_explicit_action_request(message))
        self.assertTrue(desktop_message_is_explicit_task_correction(message))

    def test_direct_requests_are_execute_but_how_to_questions_remain_answers(self):
        def answer_classifier(*args, **kwargs):
            return {"intent": "answer", "confidence": 0.99, "reason": "Model said answer."}

        direct = classify_desktop_message_intent(
            "You should model the BR648 in Blender.", [], answer_classifier
        )
        how_to = classify_desktop_message_intent(
            "How do I model the BR648 in Blender?", [], answer_classifier
        )
        status = classify_desktop_message_intent(
            "What are you currently doing?", [], answer_classifier
        )

        self.assertEqual(direct["intent"], "execute")
        self.assertEqual(how_to["intent"], "answer")
        self.assertEqual(status["intent"], "answer")

    def test_correction_detector_requires_a_new_action(self):
        from kxko_runtime.desktop_messages import desktop_message_is_explicit_task_correction

        self.assertTrue(desktop_message_is_explicit_task_correction(
            "No, I mean, model the BR648 in Blender."
        ))
        self.assertTrue(desktop_message_is_explicit_task_correction(
            "Actually, you should create the station in Blender."
        ))
        self.assertFalse(desktop_message_is_explicit_task_correction(
            "No, what are you currently doing?"
        ))
        self.assertFalse(desktop_message_is_explicit_task_correction(
            "No, how do I model a train?"
        ))

    def test_semantic_classifier_accepts_only_supported_routes(self):
        for result in (
            {"intent": "maybe", "confidence": 0.8, "reason": "unclear"},
            {"intent": "execute", "confidence": 1.5, "reason": "invalid score"},
            {"intent": "answer", "confidence": 0.8, "reason": ""},
        ):
            with self.subTest(result=result):
                with self.assertRaises(ValueError):
                    classify_desktop_message_intent(
                        "Do the task", [], lambda *args, **kwargs: result
                    )

    def test_lexical_fallback_still_catches_known_requests(self):
        self.assertTrue(desktop_message_requests_execution("Can you model a train in Blender?"))
        self.assertTrue(desktop_message_requests_execution("The settings don't show."))
        self.assertFalse(desktop_message_requests_execution("How do I model a train in Blender?"))


if __name__ == "__main__":
    unittest.main()
