import os
﻿import json
import unittest
from unittest.mock import patch, MagicMock

import desktop_vision


class DesktopVisionTests(unittest.TestCase):

    def test_local_urls_are_allowed(self):
        for url in [
            "http://127.0.0.1:11434/api/chat",
            "http://localhost:11434/api/chat",
            "http://[::1]:11434/api/chat",
        ]:
            self.assertTrue(desktop_vision.validate_ollama_url(url))

    def test_remote_urls_are_rejected(self):
        for url in [
            "https://127.0.0.1:11434/api/chat",
            "http://example.com:11434/api/chat",
            "http://192.168.1.10:11434/api/chat",
            "http://localhost:8080/api/chat",
        ]:
            with self.assertRaises(ValueError):
                desktop_vision.validate_ollama_url(url)

    def test_valid_response(self):
        content = json.dumps({
            "summary": "PowerShell is open.",
            "visible_elements": ["Terminal"],
            "possible_actions": ["Inspect output"],
            "confidence": 0.9,
        })

        result = desktop_vision.parse_vision_response(content)

        self.assertEqual(result["summary"], "PowerShell is open.")
        self.assertEqual(result["confidence"], 0.9)

    def test_confidence_is_clamped(self):
        for value, expected in [(-2, 0), (2, 1)]:
            content = json.dumps({
                "summary": "Test",
                "visible_elements": [],
                "possible_actions": [],
                "confidence": value,
            })

            result = desktop_vision.parse_vision_response(content)
            self.assertEqual(result["confidence"], expected)

    def test_invalid_responses_are_rejected(self):
        for content in ["not json", "{}", None]:
            with self.assertRaises((ValueError, TypeError)):
                desktop_vision.parse_vision_response(content)

    @unittest.skipUnless(os.name == "nt", "Application-window screenshots are only available on Windows.")
    @patch("desktop_vision.ImageGrab.grab")
    def test_screenshot_capture(self, mock_grab):
        from PIL import Image

        # Capture rejects nearly-uniform/blank frames, so use a visibly
        # non-uniform fixture rather than a solid-white placeholder.
        from PIL import ImageDraw
        sample = Image.new("RGB", (800, 600), "white")
        ImageDraw.Draw(sample).rectangle((80, 80, 360, 360), fill="black")
        mock_grab.return_value = sample

        image_bytes, size = desktop_vision.capture_screen()

        self.assertTrue(image_bytes.startswith(b"\x89PNG"))
        self.assertEqual(size, (800, 600))

    @patch("desktop_vision.get_foreground_application")
    @patch("desktop_vision.capture_screen")
    @patch("desktop_vision.urllib.request.urlopen")
    def test_desktop_inspection(
        self, mock_urlopen, mock_capture, mock_foreground
    ):
        mock_foreground.return_value = {
            "success": True,
            "application": "WindowsTerminal.exe",
            "process_id": 1234,
        }

        mock_capture.return_value = (b"fake-image", (1280, 720))

        response = MagicMock()
        response.read.return_value = json.dumps({
            "message": {
                "content": json.dumps({
                    "summary": "A terminal is open.",
                    "visible_elements": ["Terminal"],
                    "possible_actions": ["Inspect output"],
                    "confidence": 0.95,
                })
            }
        }).encode("utf-8")

        mock_urlopen.return_value.__enter__.return_value = response

        result = desktop_vision.inspect_desktop()

        self.assertTrue(result["success"])
        self.assertEqual(
            result["foreground_application"]["application"],
            "WindowsTerminal.exe",
        )
        self.assertEqual(result["image_size"], [1280, 720])

    @patch("desktop_vision.capture_screen")
    def test_capture_failure(self, mock_capture):
        mock_capture.side_effect = RuntimeError("Capture failed")

        result = desktop_vision.inspect_desktop()

        self.assertFalse(result["success"])
        self.assertIn("Capture failed", result["error"])


if __name__ == "__main__":
    unittest.main()
