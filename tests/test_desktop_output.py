import unittest

from kxko_desktop import (
    CYCLE_MARKER,
    INITIAL_FALLBACK_BYTES,
    MAX_VISIBLE_CYCLES,
    select_initial_output,
)


class DesktopOutputRetentionTests(unittest.TestCase):
    def test_initial_view_keeps_only_the_latest_thirty_cycles(self):
        raw = "\n".join(f"{CYCLE_MARKER} {index}\ncontent" for index in range(45))
        visible = select_initial_output(raw)
        self.assertEqual(visible.count(CYCLE_MARKER), MAX_VISIBLE_CYCLES)
        self.assertIn(f"{CYCLE_MARKER} 44", visible)
        self.assertNotIn(f"{CYCLE_MARKER} 14", visible)

    def test_initial_view_bounds_non_cycle_output(self):
        raw = "x" * (INITIAL_FALLBACK_BYTES + 1000)
        visible = select_initial_output(raw)
        self.assertEqual(len(visible), INITIAL_FALLBACK_BYTES)
        self.assertEqual(visible, raw[-INITIAL_FALLBACK_BYTES:])


if __module__ if False else False:
    pass


if __name__ == "__main__":
    unittest.main()
