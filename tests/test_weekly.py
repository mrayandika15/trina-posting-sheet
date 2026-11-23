import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import postsheet as ps  # noqa: E402
import weekly as wk  # noqa: E402


def rel(tag, when):
    return {"tagName": tag, "name": tag, "publishedAt": when, "isDraft": False}


class Week(unittest.TestCase):
    def test_window_is_previous_monday_to_monday_kst(self):
        for day in ("2026-11-23", "2026-11-25", "2026-11-29"):
            monday, start, end = wk.week_window(dt.date.fromisoformat(day))
            self.assertEqual(dt.date(2026, 11, 23), monday)
            self.assertEqual(dt.datetime(2026, 11, 16, tzinfo=wk.KST), start)
            self.assertEqual(dt.datetime(2026, 11, 23, tzinfo=wk.KST), end)
        self.assertEqual("2026w48", wk.week_key(dt.date(2026, 11, 23)))
        self.assertEqual("2026w01", wk.week_key(dt.date(2025, 12, 29)))  # ISO year

    def test_in_window_uses_kst_and_skips_drafts(self):
        _, start, end = wk.week_window(dt.date(2026, 11, 23))
        rels = [
            rel("v0.14.0", "2026-11-22T23:20:28Z"),   # Mon 08:20 KST: next week
            rel("v0.13.1", "2026-11-22T14:59:59Z"),   # Sun 23:59 KST: in
            rel("v0.5.14", "2026-11-15T15:00:00Z"),   # Mon 00:00 KST: in (start inclusive)
            rel("v0.5.13", "2026-11-15T14:59:59Z"),   # Sun 23:59 KST the week before: out
            {**rel("v0.13.2", "2026-11-20T00:00:00Z"), "isDraft": True},
        ]
        self.assertEqual(["v0.5.14", "v0.13.1"], [r["tagName"] for r in wk.in_window(rels, start, end)])

    def test_group_by_week(self):
        g = wk.group_by_week([rel("a", "2026-11-22T23:20:28Z"), rel("b", "2026-11-20T10:00:00Z"),
                              rel("c", "2026-11-16T01:00:00Z")])
        self.assertEqual({"2026w48": ["c", "b"], "2026w49": ["a"]},
                         {k: [r["tagName"] for r in v] for k, v in g.items()})

    def test_changelog_sections(self):
        text = "# Changelog\n\n## Unreleased\n\n## 0.5.21 — 2026-11-20\n\n- one\n- two\n\n## 0.5.20 — x\n\n- three\n"
        self.assertEqual({"0.5.21": "- one\n- two"}, wk.changelog_sections(text, {wk.tag_version("v0.5.21")}))
        self.assertEqual("android-v1.0.9", wk.tag_version("android-v1.0.9"))


class Rows(unittest.TestCase):
    def test_link(self):
        self.assertEqual(wk.RELEASES_URL + "/tag/v1", wk.link_for([{"tag": "v1"}, {"tag": "v1"}], {"v1", "v2"}))
        self.assertEqual(wk.RELEASES_URL, wk.link_for([{"tag": "v1"}, {"tag": "v2"}], {"v1", "v2"}))

    def test_final_body_adds_link_once(self):
        post = {"parts": [{"label": "Body", "text": "New this week."}]}
        self.assertEqual("New this week.\n\nhttps://x.y", wk.final_body(post, "https://x.y"))
        post = {"parts": [{"label": "Body", "text": "See https://x.y"}]}
        self.assertEqual("See https://x.y", wk.final_body(post, "https://x.y"))

    def test_check_reuses_postsheet_lint(self):
        x = wk.CHANNELS[0]
        self.assertEqual([], wk.check(x, "a" * 240 + " " + wk.RELEASES_URL + "/tag/v0.13.1-and-more-long-path"))
        self.assertTrue(any("limit 270" in e for e in wk.check(x, "a" * 271)))
        self.assertTrue(any("banned" in e for e in wk.check(wk.CHANNELS[3], "A seamless update")))

    def test_build_rows(self):
        monday = dt.date(2026, 11, 23)
        drafts = {"x": {"body": "x text", "lint": []}, "threads": {"body": "t", "lint": ["too long"]},
                  "linkedin": {"body": "l", "lint": []}, "discord": {"body": "d", "lint": []}}
        rows = wk.build_rows(monday, drafts, "https://l", existing={"weekly-2026w48-linkedin"})
        self.assertEqual(["weekly-2026w48-x", "weekly-2026w48-threads", "weekly-2026w48-discord"], [r[0] for r in rows])
        byid = {r[0]: dict(zip(ps.POSTS_HEADER, r)) for r in rows}
        x = byid["weekly-2026w48-x"]
        self.assertEqual(("2026-11-23", "10:00", "X", "Dion", "Post", "To review", "x text", "https://l", ""),
                         (x["Date (KST)"], x["Time (KST)"], x["Channel"], x["Who posts"], x["Format"],
                          x["Status"], x["Body (paste)"], x["Source"], x["Title (paste)"]))
        self.assertEqual(wk.RULE_CHECK, x["Rule check before posting"])
        self.assertEqual("Raka", byid["weekly-2026w48-discord"]["Who posts"])
        self.assertTrue(byid["weekly-2026w48-threads"]["Rule check before posting"].startswith("FIX FIRST: too long | Weekly"))
        self.assertTrue(all(len(r) == len(ps.POSTS_HEADER) for r in rows))

    def test_missing_draft_is_not_a_row(self):
        self.assertEqual([], wk.build_rows(dt.date(2026, 11, 23), {}, "https://l"))


if __name__ == "__main__":
    unittest.main()
