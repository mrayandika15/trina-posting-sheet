import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import postsheet as ps  # noqa: E402

REDDIT = {"id": "r", "platform": "Reddit", "where": "r/x", "who": "me", "day": 1, "time_kst": "23:00",
          "format": "post", "limits": {"title": 300, "part": 4000}}
THREAD = {"id": "x", "platform": "X", "where": "acct", "who": "me", "day": 0, "time_kst": "01:30",
          "format": "thread", "count": 2, "limits": {"part": 270}}


def post(title, *texts, link=""):
    return {"title": title, "parts": [{"label": str(i), "text": t} for i, t in enumerate(texts, 1)],
            "link": link, "before_posting": ""}


class Lint(unittest.TestCase):
    def test_reddit_needs_disclosure(self):
        self.assertIn("Reddit post must say we built it", ps.lint(REDDIT, post("t", "a tool for teams")))
        self.assertEqual([], ps.lint(REDDIT, post("t", "We built a tool for teams.")))

    def test_banned_phrases(self):
        errs = ps.lint(REDDIT, post("t", "We built it. Please upvote!"))
        self.assertTrue(any("banned" in e for e in errs))
        errs = ps.lint(REDDIT, post("t", "We built it so teams share one Claude subscription"))
        self.assertTrue(any("banned" in e for e in errs))

    def test_x_counts_urls_as_23(self):
        long_url = "https://github.com/" + "a" * 300
        self.assertEqual([], ps.lint(THREAD, post("", "see " + long_url, "two")))
        errs = ps.lint(THREAD, post("", "x" * 271, "two"))
        self.assertTrue(any("limit 270" in e for e in errs))

    def test_part_count(self):
        self.assertIn("expected 2 parts, got 1", ps.lint(THREAD, post("", "one")))

    def test_no_title_channel(self):
        ch = dict(REDDIT, platform="Threads", limits={"title": 0, "part": 480})
        self.assertIn("this channel takes no title", ps.lint(ch, post("Title", "We built it")))


class Rows(unittest.TestCase):
    def test_one_row_per_part_and_flags(self):
        p = {**post("", "first", "second", link="https://x.y"), "channel": THREAD, "date": "2026-11-24",
             "lint": ["part '1' is 300 chars, limit 270"], "before_posting": "fill [SHOW_HN_URL]"}
        out = ps.rows({"posts": [p]})
        self.assertEqual([r[0] for r in out], ["x.1", "x.2"])
        self.assertTrue(out[0][10].startswith("FIX FIRST"))
        self.assertEqual(out[0][9], "")          # link only on the last part
        self.assertEqual(out[1][9], "https://x.y")
        self.assertTrue(all(len(r) == len(ps.HEADER) for r in out))
        self.assertTrue(all(r[11] == "To review" for r in out))


if __name__ == "__main__":
    unittest.main()
