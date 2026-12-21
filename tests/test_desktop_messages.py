import unittest

from kxko_runtime.desktop_messages import (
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

    def test_questions_stay_in_chat(self):
        for message in (
            "What is photosynthesis?",
            "What is code?",
            "How does a database index work?",
            "How do I build a website?",
            "How do I fix a broken Python script?",
            "Can you tell me how to model a train in Blender?",
            "Show me how to model a train in Blender.",
            "I want to learn how to model in Blender.",
            "Explain the difference between mitosis and meiosis.",
            "Why does rain form?",
        ):
            with self.subTest(message=message):
                self.assertFalse(desktop_message_requests_execution(message))

    def test_explicit_work_requests_are_sent_to_the_agent(self):
        for message in (
            "Please fix the website.",
            "Build a dashboard for this project.",
            "Research the latest API documentation.",
            "Open the website and test the buttons.",
            "The app won't let me scroll to the bottom.",
            "The settings don't show.",
            "The assistant isn't answering my requests.",
            "The browser should be docked beside chat.",
            "Can you model a train in Blender?",
            "model in blender",
            "Please model a detailed British steam locomotive in Blender.",
            "Sculpt a wheel assembly in Blender.",
            "Render the finished locomotive.",
        ):
            with self.subTest(message=message):
                self.assertTrue(desktop_message_requests_execution(message))


if __name__ == "__main__":
    unittest.main()
