import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "app")]
import server  # noqa: E402

KST = server.KST


def post(pid, channel, status="To review", date="2026-11-30", parts=None):
    return {"id": pid, "channel": channel, "status": status, "date": date, "link": "",
            "parts": [{"id": x} for x in (parts or [pid])]}


class Routes(unittest.TestCase):
    def test_route_annotation(self):
        posts = server.annotate([post("weekly-2026w49-x", "X"), post("geeknews", "GeekNews"),
                                 post("x-thread", "X", parts=["x-thread.1", "x-thread.2"])], {})
        self.assertEqual(["auto", "human", "retired"], [p["route"] for p in posts])
        self.assertFalse(any(p["needsHuman"] for p in posts))

    def test_every_failed_status_becomes_human(self):
        for status in ("failed", "needs_human", "unknown", "missed"):
            p = server.annotate([post("weekly-2026w49-x", "X")], {"weekly-2026w49-x": {"status": status, "error": "boom"}})[0]
            self.assertTrue(p["needsHuman"], status)
            self.assertTrue(p["humanReason"]["action"])
            self.assertEqual("boom", p["automation"]["error"])

    def test_unknown_warns_against_double_posting(self):
        p = server.annotate([post("weekly-2026w49-x", "X")], {"weekly-2026w49-x": {"status": "unknown"}})[0]
        self.assertIn("Check the account first; it may already be live", p["humanReason"]["action"])

    def test_failed_part_wins_on_a_thread(self):
        p = post("weekly-2026w49-x", "X", parts=["weekly-2026w49-x.1", "weekly-2026w49-x.2"])
        state = {"weekly-2026w49-x.1": {"status": "published"}, "weekly-2026w49-x.2": {"status": "failed"}}
        self.assertTrue(server.annotate([p], state)[0]["needsHuman"])

    def test_marked_posted_by_a_person_clears_the_failure(self):
        p = server.annotate([post("weekly-2026w49-x", "X", status="Posted")], {"weekly-2026w49-x": {"status": "failed"}})[0]
        self.assertFalse(p["needsHuman"])
        self.assertTrue(p["handledByHuman"])

    def test_stale_publishing_is_unknown(self):
        now = dt.datetime(2026, 11, 30, 12, tzinfo=KST)
        p = post("weekly-2026w49-x", "X")
        old = {"weekly-2026w49-x": {"status": "publishing", "at": "2026-11-30T10:00:00+09:00"}}
        fresh = {"weekly-2026w49-x": {"status": "publishing", "at": "2026-11-30T11:50:00+09:00"}}
        self.assertEqual("unknown", server.automation_entry(p, old, now)["status"])
        self.assertEqual("publishing", server.automation_entry(p, fresh, now)["status"])

    def test_retired_never_needs_a_human(self):
        p = server.annotate([post("threads", "Threads", date="2026-11-01")], {"threads": {"status": "failed"}})[0]
        self.assertEqual("retired", p["route"])
        self.assertFalse(p["needsHuman"])

    def test_summary_excludes_retired_and_human(self):
        posts = server.annotate([
            post("weekly-2026w49-x", "X"),
            post("weekly-2026w50-x", "X", date="2026-12-07"),
            post("weekly-2026w48-x", "X", date="2026-11-23"),
            post("weekly-2026w49-linkedin", "LinkedIn"),
            post("x-thread", "X"), post("geeknews", "GeekNews"),
        ], {"weekly-2026w49-x": {"status": "published", "url": "https://x.com/a/status/1"},
            "weekly-2026w50-x": {"status": "failed"}})
        s = server.automation_summary(posts, now=dt.datetime(2026, 11, 23, 12, tzinfo=KST))
        x = next(c for c in s["channels"] if c["channel"] == "X")
        self.assertEqual((1, 1, 1, 0), (x["published"], x["failed"], x["beforeLive"], x["scheduled"]))
        self.assertEqual("https://x.com/a/status/1", x["links"][0]["url"])
        self.assertEqual(["X", "Threads", "Discord"], [c["channel"] for c in s["channels"]])
        self.assertEqual(["LinkedIn"], s["notOnYet"])

    def test_weekly_post_on_a_channel_not_on_yet_is_a_normal_human_item(self):
        p = server.annotate([post("weekly-2026w49-linkedin", "LinkedIn")], {"weekly-2026w49-linkedin": {"status": "failed"}})[0]
        self.assertEqual("human", p["route"])
        self.assertFalse(p["needsHuman"])
        self.assertIsNone(p["humanReason"])

    def test_next_run_is_monday_ten_from_first_live(self):
        for now, want in ((dt.datetime(2026, 11, 23, 17, tzinfo=KST), "2026-11-30T10:00:00+09:00"),
                          (dt.datetime(2026, 11, 30, 9, 59, tzinfo=KST), "2026-11-30T10:00:00+09:00"),
                          (dt.datetime(2026, 11, 30, 10, 0, tzinfo=KST), "2026-12-07T10:00:00+09:00")):
            self.assertEqual(want, server.next_run(now).isoformat())


class StateFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.file = Path(self.dir.name) / "state.json"
        os.environ["AUTOMATION_STATE_FILE"] = str(self.file)
        server._state_good = {}

    def tearDown(self):
        del os.environ["AUTOMATION_STATE_FILE"]
        server._state_good = {}
        self.dir.cleanup()

    def test_missing_file_is_empty(self):
        self.assertEqual(({}, True), server.read_state())

    def test_partial_write_keeps_last_good_read(self):
        good = {"weekly-2026w49-x": {"status": "failed"}}
        self.file.write_text(json.dumps(good))
        self.assertEqual((good, True), server.read_state())
        self.file.write_text('{"weekly-2026w49-x": {"sta')
        self.assertEqual((good, False), server.read_state())

    def test_bad_entries_are_ignored(self):
        self.file.write_text(json.dumps({"weekly-2026w49-x": "oops"}))
        p = server.annotate([post("weekly-2026w49-x", "X")])[0]
        self.assertIsNone(p["automation"])
        self.assertFalse(p["needsHuman"])


if __name__ == "__main__":
    unittest.main()
