import unittest

from desktop_browser_bridge import validate_browser_action


class VisibleBrowserBridgeValidationTests(unittest.TestCase):
    def test_inspection_needs_no_target(self):
        self.assertEqual(validate_browser_action("inspect"), ("inspect", ""))

    def test_click_requires_a_target(self):
        with self.assertRaises(ValueError):
            validate_browser_action("click")

    def test_unknown_action_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_browser_action("submit", "Continue")

    def test_control_characters_and_long_targets_are_rejected(self):
        with self.assertRaises(ValueError):
            validate_browser_action("click", "Continue\nSubmit")
        with self.assertRaises(ValueError):
            validate_browser_action("click", "x" * 161)

    def test_safe_target_is_trimmed(self):
        self.assertEqual(validate_browser_action("click", "  Next  "), ("click", "Next"))


if __name__ == "__main__":
    unittest.main()
