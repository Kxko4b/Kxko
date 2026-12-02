import unittest

import kxko


class ApplicationResolutionTests(unittest.TestCase):
    def setUp(self):
        self.blender = {
            "name": "Blender 5.1",
            "path": r"C:\\Start Menu\\Programs\\Blender 5.1.lnk",
        }

    def test_exact_name_still_wins(self):
        exact = {"name": "Blender", "path": "blender.lnk"}
        self.assertIs(
            kxko.resolve_application({"blender": exact, "blender 5.1": self.blender}, "Blender"),
            exact,
        )

    def test_unversioned_request_resolves_single_versioned_install(self):
        result = kxko.resolve_application({"blender 5.1": self.blender}, "Blender")
        self.assertIs(result, self.blender)

    def test_partial_version_resolves_single_matching_install(self):
        result = kxko.resolve_application({"blender 5.1": self.blender}, "Blender 5")
        self.assertIs(result, self.blender)

    def test_ambiguous_versions_are_not_guessed(self):
        blender_51 = dict(self.blender)
        blender_60 = {"name": "Blender 6.0", "path": "blender-6.lnk"}
        self.assertIsNone(
            kxko.resolve_application(
                {"blender 5.1": blender_51, "blender 6.0": blender_60},
                "Blender",
            )
        )

    def test_empty_or_unknown_name_returns_none(self):
        self.assertIsNone(kxko.resolve_application({}, ""))
        self.assertIsNone(kxko.resolve_application({"blender 5.1": self.blender}, "Paint.NET"))


if __name__ == "__main__":
    unittest.main()
