import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import postsheet as ps  # noqa: E402
from automation import plan  # noqa: E402


class Plan(unittest.TestCase):
    def test_weekly_row_round_trip_keeps_row_position(self):
        row = ["weekly-2026w49-x", "2026-11-30", "10:00", "X", "@trina_ax", "Post", "Dion", "", "text", "", "check",
               "https://l", "To review", "", "", ""]
        cells = plan.from_weekly(row, "Mon")
        self.assertEqual(len(cells), len(plan.HEADER))
        out = plan.to_engine([plan.HEADER, [], cells])
        self.assertEqual(out[1], [])
        got = dict(zip(ps.POSTS_HEADER, out[2]))
        self.assertEqual((got["ID"], got["Date (KST)"], got["Body (paste)"], got["Status"]),
                         ("weekly-2026w49-x", "2026-11-30", "text", "To review"))

    def test_changed_header_refuses(self):
        with self.assertRaises(RuntimeError):
            plan.to_engine([["Date"], ["x"]])


if __name__ == "__main__":
    unittest.main()
