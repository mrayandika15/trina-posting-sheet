import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import postsheet as ps  # noqa: E402

REDDIT = {"id": "r", "platform": "Reddit", "workstream": "Reddit", "where": "r/x", "who": "me", "day": 1,
          "time_kst": "23:00", "format": "post", "limits": {"title": 300, "part": 4000}}
THREAD = {"id": "x", "platform": "X", "workstream": "Social", "where": "acct", "who": "me", "day": 0,
          "time_kst": "01:30", "format": "thread", "count": 2, "limits": {"title": 0, "part": 270}}
RULES = {"decision": "post", "format": "Post with Showcase flair", "rule_check": "Use the flair.", "why": "Users.",
         "verified": True, "sources": [{"title": "rules", "url": "https://reddit.com/r/x/about/rules", "supports": "s", "caveat": "c"}]}


def post(title, *texts, link="", first_comment=""):
    return {"title": title, "parts": [{"label": str(i), "text": t} for i, t in enumerate(texts, 1)],
            "link": link, "before_posting": "", "first_comment": first_comment}


class Lint(unittest.TestCase):
    def test_reddit_needs_disclosure(self):
        self.assertIn("Reddit post must say we built it", ps.lint(REDDIT, post("t", "a tool for teams")))
        self.assertEqual([], ps.lint(REDDIT, post("t", "We built a tool for teams.")))
        self.assertEqual([], ps.lint(REDDIT, post("t", "Disclosure: it's ours.")))

    def test_banned_phrases_including_first_comment(self):
        errs = ps.lint(REDDIT, post("t", "We built it.", first_comment="Please upvote!"))
        self.assertTrue(any("banned" in e for e in errs))
        errs = ps.lint(REDDIT, post("t", "We built it so teams share one Claude subscription"))
        self.assertTrue(any("banned" in e for e in errs))

    def test_x_counts_urls_as_23(self):
        self.assertEqual([], ps.lint(THREAD, post("", "see https://github.com/" + "a" * 300, "two")))
        self.assertTrue(any("limit 270" in e for e in ps.lint(THREAD, post("", "x" * 271, "two"))))

    def test_part_count_and_no_title(self):
        self.assertIn("expected 2 parts, got 1", ps.lint(THREAD, post("", "one")))
        self.assertIn("this channel takes no title", ps.lint(THREAD, post("T", "one", "two")))


def data(*posts):
    return {"launch": "2026-11-22", "researched": "2026-11-23", "posts": list(posts)}


class Layout(unittest.TestCase):
    def setUp(self):
        self.reddit = {**post("Title", "We built it.", link="https://g.h", first_comment="Happy to answer."),
                       "channel": REDDIT, "date": "2026-11-23", "rules": RULES, "lint": []}
        self.skip = {**post(""), "channel": dict(REDDIT, id="r2", where="r/opensource"), "date": "2026-11-26",
                     "rules": dict(RULES, decision="skip", rule_check="Bans AI-made projects."), "lint": []}
        self.thread = {**post("", "first", "second", link="https://x.y"), "channel": THREAD, "date": "2026-11-22",
                       "rules": dict(RULES, verified=False, sources=[]), "lint": ["part '1' is 300 chars, limit 270"]}

    def test_refs_are_numbered_and_deduped(self):
        refs, rows = ps.assign_refs([self.reddit, self.skip])
        self.assertEqual([r[0] for r in rows], ["S1", "S2", "S3"])  # README, brief, one shared rules URL
        refs2, rows2 = ps.assign_refs([self.reddit], existing=refs)
        self.assertEqual(rows2, [])

    def test_post_rows(self):
        refs, _ = ps.assign_refs([self.reddit, self.skip, self.thread])
        rows = ps.post_rows(data(self.reddit, self.skip, self.thread), refs)
        self.assertTrue(all(len(r) == len(ps.POSTS_HEADER) for r in rows))
        by_id = {r[0]: r for r in rows}
        self.assertEqual(by_id["r"][9], "Happy to answer.")          # first comment column
        self.assertTrue(by_id["r"][8].endswith("https://g.h"))       # link appended to body
        self.assertEqual(by_id["r"][11], "S3, S1, S2")
        self.assertEqual(by_id["r2"][12], "Skipped")
        self.assertTrue(by_id["r2"][10].startswith("SKIP:"))
        self.assertTrue(by_id["x.1"][10].startswith("FIX FIRST"))
        self.assertIn("NOT VERIFIED", by_id["x.1"][10])
        self.assertEqual(by_id["x.1"][7], "")                        # X has no title

    def test_plan_rows(self):
        refs, _ = ps.assign_refs([self.reddit, self.skip])
        rows = ps.plan_rows(data(self.reddit, self.skip), refs)
        self.assertTrue(all(len(r) == len(ps.PLAN_HEADER) for r in rows))
        self.assertEqual([r[2] for r in rows], ["T-1", "T+1", "T+1", "T+7"])
        self.assertEqual(rows[0][0], "21 Nov")
        self.assertTrue(any(r[9] == "Skipped" and "Bans AI-made" in r[4] for r in rows))


class Unescape(unittest.TestCase):
    def test_literal_newlines_become_real(self):
        p = ps.unescape({"title": "T", "first_comment": "a\\nb", "link": "", "before_posting": "",
                         "parts": [{"label": "1", "text": "x\\n\\ny"}]})
        self.assertEqual(p["first_comment"], "a\nb")
        self.assertEqual(p["parts"][0]["text"], "x\n\ny")


if __name__ == "__main__":
    unittest.main()
