from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import traceback
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from automation import notify  # noqa: E402

SECRET = "https://example.invalid/in/tax_in_" + "A" * 43
DAY = dt.date(2026, 11, 23)
POST_HEAD = ["ID", "Date (KST)", "Time (KST)", "Channel", "Where", "Format", "Who posts", "Title (paste)", "Body (paste)",
             "Comment under the post (paste)", "Rule check before posting", "Source", "Status", "Published link",
             "Published date", "Notes"]
LIST_HEAD = ["ID", "Type", "Name", "Link", "Where to submit", "Decision", "Rule (with source)", "Submit: title",
             "Submit: text", "In agency list?", "Status", "Submitted link", "Notes"]


def post(pid, date, channel="Reddit", who="Raka (karma)", status="To review", check=""):
    return [pid, date, "10:00", channel, "", "", who, "", "", "", check, "", status, "", "", ""]


def listing(i, decision="Ready", status="To do"):
    return [f"d{i}", "AI directory", f"Directory {i}", "", "", decision, "", "", "", "", status, "", ""]


class Fake:
    def __init__(self, *statuses):
        self.statuses, self.calls = list(statuses), []

    def __call__(self, url, data, headers, timeout):
        self.calls.append({"url": url, "body": json.loads(data), "headers": headers, "timeout": timeout})
        next_status = self.statuses.pop(0) if self.statuses else 200
        if isinstance(next_status, Exception):
            raise next_status
        return next_status

    @property
    def cards(self):
        return [c["body"] for c in self.calls]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = Path(tmp.name) / "env"
        env.write_text(f"{notify.ENV_KEY}={SECRET}\n")
        self.state = Path(tmp.name) / "automation" / "notified.json"
        for patcher in (mock.patch.object(notify, "ENV_FILE", env), mock.patch.object(notify, "NOTIFIED_FILE", self.state),
                        mock.patch.object(notify, "RETRY_DELAY", 0), mock.patch.object(notify, "http_sender", self._no_network)):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _no_network(*_args):
        raise AssertionError("a test tried to use the network")


class SendCard(Base):
    def test_shape(self):
        fake = Fake()
        self.assertEqual(notify.send_card("T", "Body", "https://x.test/a", "th", sender=fake), 200)
        call = fake.calls[0]
        self.assertEqual(call["body"], {"title": "T", "text": "Body", "link": "https://x.test/a", "thread": "th"})
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["timeout"], 15)

    def test_limits_count_utf16(self):
        fake = Fake()
        notify.send_card("t" * 500, "😀" * 3000, sender=fake)
        self.assertLessEqual(len(fake.cards[0]["title"]), 200)
        self.assertLessEqual(len(fake.cards[0]["text"].encode("utf-16-le")) // 2, 4000)

    def test_retry_once_on_5xx_with_same_key(self):
        fake = Fake(503, 200)
        self.assertEqual(notify.send_card("T", "B", sender=fake), 200)
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(fake.calls[0]["headers"]["Idempotency-Key"], fake.calls[1]["headers"]["Idempotency-Key"])

    def test_retry_once_on_network_then_gives_up(self):
        fake = Fake(OSError("down"), OSError("down"), 200)
        with self.assertRaises(notify.NotifyError):
            notify.send_card("T", "B", sender=fake)
        self.assertEqual(len(fake.calls), 2)

    def test_no_retry_on_4xx(self):
        fake = Fake(429)
        with self.assertRaises(notify.NotifyError):
            notify.send_card("T", "B", sender=fake)
        self.assertEqual(len(fake.calls), 1)

    def test_secret_never_in_error(self):
        errors = [urllib.error.URLError(f"failed {SECRET}"), urllib.error.HTTPError(SECRET, 500, f"bad {SECRET}", {}, None)]
        for err in errors:
            fake = Fake(err, err)
            with self.assertRaises(notify.NotifyError) as caught:
                notify.send_card("T", "B", sender=fake)
            shown = "".join(traceback.format_exception(type(caught.exception), caught.exception, caught.exception.__traceback__))
            self.assertNotIn("tax_in_", shown)
            self.assertNotIn("example.invalid", shown)
            self.assertIsNone(caught.exception.__context__)

    def test_secret_scrubbed_from_card(self):
        fake = Fake()
        notify.send_card(f"T {SECRET}", f"B {SECRET}", sender=fake)
        self.assertNotIn("tax_in_", json.dumps(fake.cards[0]))

    def test_missing_key_is_clear(self):
        notify.ENV_FILE.write_text("OTHER=1\n")
        with self.assertRaises(notify.NotifyError):
            notify.send_card("T", "B", sender=Fake())


class NotifyRun(Base):
    def test_nothing_happened_sends_nothing(self):
        fake = Fake()
        self.assertEqual(notify.notify_run([], sender=fake, today=DAY)["sent"], 0)
        notify.notify_run([{"post_id": "a", "channel": "X", "status": "skipped"}], sender=fake, today=DAY)
        self.assertEqual(fake.calls, [])

    def test_one_log_and_one_alert_per_problem(self):
        results = [{"post_id": "weekly-1-x", "channel": "X", "status": "posted", "url": "https://x.com/1"},
                   {"post_id": "weekly-1-threads", "channel": "Threads", "status": "published", "url": "https://t.test/2"}]
        results += [{"post_id": f"p{i}.2", "channel": "Discord", "status": s, "error": "boom", "owner": "Raka", "text": "copy me"}
                    for i, s in enumerate(["failed", "needs_human", "unknown", "missed"])]
        fake = Fake()
        self.assertEqual(notify.notify_run(results, sender=fake, today=DAY), {"sent": 5, "failed": []})
        log, alerts = fake.cards[0], fake.cards[1:]
        self.assertIn("https://x.com/1", log["text"])
        self.assertIn("Threads", log["text"])
        self.assertEqual(len(alerts), 4)
        self.assertTrue(alerts[0]["link"].endswith("?view=posts#post-p0"))
        self.assertIn("Owner: Raka", alerts[0]["text"])
        self.assertNotIn("@", alerts[0]["text"])
        self.assertIn("copy me", alerts[0]["text"])
        self.assertNotIn("copy me", alerts[2]["text"], "text must not invite a double post when the state is unknown")

    def test_long_copy_text_cut_cleanly(self):
        card = notify.alert_card({"post_id": "p", "channel": "X", "status": "failed", "text": "word " * 2000})
        self.assertLessEqual(notify._units(card["text"]), notify.TEXT_MAX)
        self.assertTrue(card["text"].endswith("[Cut here. The full text is in the tracker.]"))

    def test_text_the_room_would_rewrite_is_left_out(self):
        card = notify.alert_card({"post_id": "p", "channel": "X", "status": "failed", "text": "see <https://a.test|here>"})
        self.assertNotIn("a.test", card["text"])

    def test_one_failed_card_does_not_stop_others(self):
        results = [{"post_id": f"p{i}", "channel": "X", "status": "failed"} for i in range(2)]
        fake = Fake(400, 200)
        out = notify.notify_run(results, sender=fake, today=DAY)
        self.assertEqual((out["sent"], len(out["failed"])), (1, 1))


class Queue(Base):
    def values(self, posts=None, lists=None):
        data = {"Posts": [POST_HEAD] + (posts if posts is not None else [post("reddit-a", "2026-11-23")]),
                "Lists": [LIST_HEAD] + (lists or [])}
        return lambda tab: data[tab.split("!")[0]]

    def run_on(self, day, fake, reader):
        return notify.notify_human_queue(sender=fake, today=day, reader=reader)

    def test_selects_only_open_human_items_due(self):
        posts = [post("hn.1", "2026-11-22", "Hacker News"), post("hn.2", "2026-11-22", "Hacker News"),
                 post("future", "2026-11-24"), post("done", "2026-11-23", status="Posted"),
                 post("gone", "2026-11-23", status="Skipped"), post("x-thread.1", "2026-11-22", "X"),
                 post("weekly-1-x", "2026-11-23", "X")]
        fake = Fake()
        self.run_on(DAY, fake, self.values(posts))
        self.assertEqual(len(fake.cards), 1)
        self.assertIn("(hn)", fake.cards[0]["title"])
        self.assertIn("2 parts open", fake.cards[0]["text"])
        self.assertTrue(fake.cards[0]["link"].endswith("#post-hn"))

    def test_lists_are_one_summary(self):
        lists = [listing(i) for i in range(24)] + [listing(90, "Wait", "Waiting"), listing(91, "Ready", "Submitted")]
        fake = Fake()
        self.run_on(DAY, fake, self.values([], lists))
        self.assertEqual(len(fake.cards), 1)
        self.assertIn("24 directories", fake.cards[0]["text"])
        self.assertTrue(fake.cards[0]["link"].endswith("?view=lists"))

    def test_once_per_kst_day(self):
        fake = Fake()
        reader = self.values()
        self.run_on(DAY, fake, reader)
        self.run_on(DAY, fake, reader)
        self.assertEqual(len(fake.calls), 1)

    def test_overdue_repeats_every_three_days(self):
        fake = Fake()
        reader = self.values([post("reddit-a", "2026-11-20")])
        sent_on = []
        for offset in range(7):
            before = len(fake.calls)
            self.run_on(DAY + dt.timedelta(days=offset), fake, reader)
            if len(fake.calls) > before:
                sent_on.append(offset)
        self.assertEqual(sent_on, [0, 3, 6])

    def test_due_today_then_overdue_is_a_change(self):
        fake = Fake()
        reader = self.values()
        self.run_on(DAY, fake, reader)
        self.run_on(DAY + dt.timedelta(days=1), fake, reader)
        self.run_on(DAY + dt.timedelta(days=2), fake, reader)
        self.assertEqual(len(fake.calls), 2)

    def test_changed_overdue_item_alerts_next_day(self):
        fake = Fake()
        self.run_on(DAY, fake, self.values([post("reddit-a", "2026-11-20")]))
        self.run_on(DAY + dt.timedelta(days=1), fake, self.values([post("reddit-a", "2026-11-20", status="Approved")]))
        self.assertEqual(len(fake.calls), 2)

    def test_failed_send_is_not_recorded(self):
        fake = Fake(400)
        reader = self.values()
        out = self.run_on(DAY, fake, reader)
        self.assertEqual(len(out["failed"]), 1)
        self.run_on(DAY, fake, reader)
        self.assertEqual(len(fake.calls), 2)

    def test_dry_run_sends_and_writes_nothing(self):
        fake = Fake()
        out = notify.notify_human_queue(sender=fake, dry_run=True, today=DAY, reader=self.values())
        self.assertEqual(len(out["cards"]), 1)
        self.assertEqual(fake.calls, [])
        self.assertFalse(self.state.exists())

    def test_corrupt_state_sends_nothing(self):
        self.state.parent.mkdir(parents=True)
        self.state.write_text("{oops")
        fake = Fake()
        with self.assertRaises(notify.NotifyError):
            self.run_on(DAY, fake, self.values())
        self.assertEqual(fake.calls, [])

    def test_state_file_is_clean_json(self):
        self.run_on(DAY, Fake(), self.values())
        self.assertEqual(json.loads(self.state.read_text())["post:reddit-a"]["day"], "2026-11-23")
        self.assertEqual([p.name for p in self.state.parent.glob(".notified-*")], [])


class Cli(Base):
    def test_error_output_has_no_secret(self):
        err = io.StringIO()
        with mock.patch.object(notify, "http_sender", side_effect=OSError(SECRET)), contextlib.redirect_stderr(err):
            self.assertEqual(notify.main(["test"]), 1)
        self.assertNotIn("tax_in_", err.getvalue())


if __name__ == "__main__":
    unittest.main()
