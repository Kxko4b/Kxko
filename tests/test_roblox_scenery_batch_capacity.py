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
                "Position": [
                    (offset % 1900) - 950,
                    (offset // 1900) * 40,
                    index,
                ],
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

    def test_batch_accepts_the_full_group_and_part_budget(self):
        # 40 groups x 250 parts is the documented maximum; the total cap must
        # not reject a valid maximum-size batch.
        self.assertEqual(MAX_SCENERY_PARTS, 10000)
        payload = {
            "name": "Kxko_Scenery",
            "parent_path": "game.Workspace",
            "groups": [
                scenery_group("Detail{:02d}".format(index), 250, index * 300)
                for index in range(40)
            ],
        }
        self.assertEqual(validate_scenery_batch_arguments(payload), 10000)


if __name__ == "__main__":
    unittest.main()
