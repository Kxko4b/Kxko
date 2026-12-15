import unittest

from roblox_studio_bridge import MAX_SCENERY_PARTS, validate_scenery_batch_arguments


def scenery_group(name, count, offset):
    parts = []
    for index in range(count):
        parts.append({
            "name": "Detail_{:03d}".format(index),
            "properties": {
                "Anchored": True,
                "CanCollide": False,
                "Material": "Wood",
                "Color": "#765035",
                "Shape": "Block",
                "Position": [offset + index, 0, 0],
                "Size": [1, 1, 1],
            },
        })
    return {"name": name, "parts": parts}


class RobloxSceneryCapacityTests(unittest.TestCase):
    def test_batch_can_exceed_old_350_part_ceiling(self):
        payload = {
            "name": "Kxko_Scenery",
            "parent_path": "game.Workspace",
            "groups": [
                scenery_group("DetailA", 200, 0),
                scenery_group("DetailB", 200, 300),
            ],
        }
        self.assertEqual(validate_scenery_batch_arguments(payload), 400)

    def test_batch_rejects_more_than_3000_parts(self):
        self.assertEqual(MAX_SCENERY_PARTS, 3000)
        payload = {
            "name": "Kxko_Scenery",
            "parent_path": "game.Workspace",
            "groups": [
                scenery_group("Detail{:02d}".format(index), 201, index * 300)
                for index in range(15)
            ],
        }
        with self.assertRaisesRegex(ValueError, "3000 parts"):
            validate_scenery_batch_arguments(payload)


if __name__ == "__main__":
    unittest.main()
