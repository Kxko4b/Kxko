import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import application_manager


class ApplicationManagerTests(unittest.TestCase):
    @patch("application_manager._windows")
    def test_existing_process_is_found_by_executable_name(self, windows):
        windows.return_value = [{
            "hwnd": 123,
            "process_id": 456,
            "window_title": "Koploper model - Blender",
            "executable": "blender.exe",
        }]
        found = application_manager.find_running_application("Blender")
        self.assertIsNotNone(found)
        self.assertEqual(found["process_id"], 456)

    @patch("application_manager._windows")
    def test_existing_process_can_be_found_by_window_title(self, windows):
        windows.return_value = [{
            "hwnd": 321,
            "process_id": 654,
            "window_title": "Untitled - Roblox Studio",
            "executable": "RobloxStudioBeta.exe",
        }]
        found = application_manager.find_running_application("Roblox Studio")
        self.assertIsNotNone(found)
        self.assertEqual(found["process_id"], 654)

    def test_only_explicitly_launched_instances_are_registered_as_owned(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = Path(directory) / "owned.json"
            with patch.object(application_manager, "REGISTRY", registry):
                application_manager.register_owned_application(456, "Blender")
                saved = application_manager._read_registry()
        self.assertEqual(saved, {"456": {"name": "Blender"}})

    def test_name_matching_ignores_spaces_and_punctuation(self):
        self.assertEqual(application_manager._compact("Roblox Studio 2"), "robloxstudio2")


if __name__ == "__main__":
    unittest.main()
