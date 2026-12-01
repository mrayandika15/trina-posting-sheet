from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from board import data  # noqa: E402

KST = data.KST
NOW = dt.datetime(2026, 11, 25, 14, 0, tzinfo=KST)  # a Wednesday

PLAN = [
    ["Date", "Day", "Time (KST)", "Channel", "Where", "Mode", "Owner", "Pillar", "Topic", "Title", "Post copy",
     "First comment", "Check before posting", "Status", "Live link", "Posted on", "Notes", "ID"],
    ["2026-11-26", "Thu", "20:00", "X", "@trina_ax", "You", "Dion", "Permissions", "Your AI opens only what you can",
     "", "", "", "", "Draft", "", "", "", "plan-03"],
    ["2026-11-25", "Wed", "12:00", "Threads", "trina.team.ax", "You", "Raka", "Set up once", "A new hire's AI",
     "", "", "", "", "", "javascript:alert(1)", "", "", ""],
    [],
    ["notes below the table", "", "", "", "", "", "", "", "x"],
]
ACTIONS = [["ID", "Found", "Type", "Recommendation", "Why", "Link", "Status", "Done link", "Notes"],
           ["A-001", "2026-11-24 13:54", "Get listed", "Ask TrueFoundry", "It shapes answers", "https://t.example/a", ""],
           ["", "", "", "orphan", "", "", ""]]
TRACKER = [["trina-ax: 36 lists"],
           ["#", "Type", "Name", "Link", "Where to submit", "Why", "Rule checked", "Status", "URL", "Notes", "Channel", "List size"],
           ["1", "Awesome list (54.8k stars)", "awesome-claude-code", "https://github.com/x", "", "", "", "Issue open", "", "", "", "54.8k stars"],
           ["2", "Directory", "FutureTools", "https://futuretools.io", "", "", "", "Listed"],
           ["Checked and not eligible now", "", ""],
           ["", "Name", "Status"]]


def fetcher(tabs):
    def fetch(tab):
        if isinstance(tabs[tab], Exception):
            raise tabs[tab]
        return tabs[tab]
    return fetch


def obs(at, **kw):
    return {"at": at, **kw}


class Board(unittest.TestCase):
    def test_posts_sorted_dated_rows_only_and_safe_links(self):
        out = data.posts(PLAN)
        self.assertEqual([p["date"] for p in out], ["2026-11-25", "2026-11-26"])
        self.assertEqual(out[0]["status"], "Draft")          # empty status reads as Draft
        self.assertEqual(out[0]["live_link"], "")            # only http(s) links reach the page
        self.assertTrue(out[0]["id"])                        # a row without an ID still gets a stable one
        self.assertEqual(out[1]["id"], "plan-03")

    def test_actions_and_lists(self):
        self.assertEqual([(a["id"], a["status"]) for a in data.actions(ACTIONS)], [("A-001", "New")])
        got = data.lists(TRACKER)
        self.assertEqual([(l["num"], l["type"], l["status"]) for l in got], [(1, "Awesome list", "Issue open"), (2, "Directory", "Listed")])

    def test_week_starts_monday_0900_kst(self):
        self.assertEqual(data.week_start(NOW), dt.datetime(2026, 11, 23, 9, 0, tzinfo=KST))
        self.assertEqual(data.week_start(dt.datetime(2026, 11, 23, 8, 0, tzinfo=KST)), dt.datetime(2026, 11, 16, 9, 0, tzinfo=KST))

    def test_ai_counts_this_week_only(self):
        qs = [{"id": "q1", "prompt": "one"}, {"id": "q2", "prompt": "two"}]
        state = {"history": {
            "q1|claude": [obs("2026-11-24T10:00:00+09:00", mentioned=True)],
            "q2|claude": [obs("2026-11-20T10:00:00+09:00", mentioned=True)],            # last week: not counted
            "q1|google": [obs("2026-11-24T10:00:00+09:00", rank=4)],
            "q2|google": [obs("2026-11-24T10:00:00+09:00", rank=None), obs("2026-11-24T11:00:00+09:00", error="x")],
        }, "engines": {"gemini": {"failing_since": "2026-11-24T13:54:15+09:00"}}}
        ai = data.ai(state, qs, NOW)
        by = {e["key"]: e for e in ai["engines"]}
        self.assertEqual((by["claude"]["checked"], by["claude"]["mentioned"]), (1, 1))
        self.assertEqual((by["google"]["checked"], by["google"]["mentioned"]), (2, 1))  # error ignored, older ok counts
        self.assertEqual(by["gemini"]["failing_since"], "2026-11-24T13:54:15+09:00")
        self.assertEqual(ai["named"], [{"id": "q1", "question": "one", "engines": ["Claude", "Google"]}])
        self.assertEqual(ai["trend"], [{"week": "2026-11-16", "checked": 1, "named": 1}, {"week": "2026-11-23", "checked": 1, "named": 1}])  # AI answers only, not Google
        last = ai["weeks"]["2026-11-16"]                                                   # the week filter's earlier week
        self.assertEqual({e["key"]: e["mentioned"] for e in last["engines"]}["claude"], 1)
        self.assertEqual({e["key"]: e["failing_since"] for e in last["engines"]}["gemini"], "")   # only this week shows outages

    def test_competitors_and_sources_this_week(self):
        qs = [{"id": "q1", "prompt": "one"}, {"id": "q2", "prompt": "two"}]
        state = {"history": {
            "q1|claude": [obs("2026-11-24T10:00:00+09:00", competitors=["Open WebUI", "LibreChat"],
                              sources=[{"url": "https://www.truefoundry.com/blog/x"}, {"url": "https://truefoundry.com/y"}])],
            "q2|chatgpt": [obs("2026-11-24T10:00:00+09:00", competitors=["Open WebUI"], sources=[{"url": "javascript:x"}])],
            "q1|google": [obs("2026-11-24T10:00:00+09:00", rank=None, results=[{"domain": "reddit.com"}])],
            "q2|claude": [obs("2026-11-20T10:00:00+09:00", competitors=["Glean"])],          # last week: not counted
        }}
        ai = data.ai(state, qs, NOW)
        self.assertEqual(ai["competitors"], [{"name": "Open WebUI", "answers": 2}, {"name": "LibreChat", "answers": 1}])
        self.assertEqual(ai["sources"], [{"name": "truefoundry.com", "answers": 1}])  # Google results are not AI citations

    def test_one_failing_tab_does_not_blank_the_board(self):
        out = data.build(fetcher({"Content Plan": PLAN, "Actions": RuntimeError("gws failed"), "List tracker": TRACKER}),
                         {"history": {}}, [{"id": "q1", "prompt": "one"}], NOW)
        self.assertEqual(len(out["posts"]), 2)
        self.assertEqual(out["actions"], [])
        self.assertIn("Actions tab", out["errors"]["actions"])
        self.assertEqual(out["today"], "2026-11-25")
        missing = data.build(fetcher({"Content Plan": PLAN, "Actions": ACTIONS, "List tracker": TRACKER}), None, None, NOW)
        self.assertIsNone(missing["ai"])
        self.assertIn("ai", missing["errors"])


if __name__ == "__main__":
    unittest.main()
