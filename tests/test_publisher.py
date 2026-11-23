from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import postsheet as ps  # noqa: E402
from automation import channels, policy, publisher, state  # noqa: E402

KST = dt.timezone(dt.timedelta(hours=9))
LIVE_DAY = "2026-11-30"
NOW = dt.datetime(2026, 11, 30, 10, 0, tzinfo=KST)
CONFIG = {**policy.CONFIG, "first_live_date": LIVE_DAY}


def row(pid="weekly-2026w49-x", channel="X", date=LIVE_DAY, **over):
    base = dict.fromkeys(ps.POSTS_HEADER, "")
    base.update({"ID": pid, "Date (KST)": date, "Time (KST)": "10:00", "Channel": channel,
                 "Body (paste)": "We shipped a thing https://example.com/a", "Status": "To review",
                 "Rule check before posting": "Weekly update.", "_row": 5})
    base.update(over)
    return base


def ok_publish(channel, text, live, secrets):
    return {"outcome": "published" if live else "rehearsed", "url": "https://x.com/trina_ax/status/1" if live else "",
            "error": "", "clicked": live}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state.json"
        for p in (mock.patch.object(policy, "STATE_FILE", self.path), mock.patch.dict(policy.CONFIG, CONFIG)):
            p.start()
            self.addCleanup(p.stop)

    def go(self, rows, live=True, now=NOW, publish=ok_publish, only=None):
        self.published = []
        self.writes = []

        def pub(channel, text, is_live, secrets):
            self.published.append((channel, is_live))
            return publish(channel, text, is_live, secrets)
        results, _ = publisher.run(live, only, now, lambda: rows, lambda *a: self.writes.append(a), pub, {})
        return results


class Routing(Base):
    def test_only_auto_enabled_rows(self):
        rows = [row(), row("x-thread", "X"), row("weekly-2026w49-hn", "Hacker News"),
                row("weekly-2026w49-reddit", "Reddit"), row("weekly-2026w49-linkedin", "LinkedIn")]
        self.go(rows)
        self.assertEqual(self.published, [("X", True)])

    def test_multipart_is_not_automated(self):
        self.assertEqual(publisher.decide(row("weekly-2026w49-x.2"), None, NOW)[0], "needs_human")

    def test_first_comment_is_not_automated(self):
        r = row(**{"Comment under the post (paste)": "first reply"})
        self.assertEqual(publisher.decide(r, None, NOW)[0], "needs_human")

    def test_fix_first_needs_human(self):
        r = row(**{"Rule check before posting": "FIX FIRST: too long"})
        self.assertEqual(self.go([r])[0]["status"], "needs_human")
        self.assertEqual(self.published, [])

    def test_linkedin_adapter_not_enabled(self):
        self.assertEqual(channels.publish("LinkedIn", "x", True, {})["outcome"], "not_enabled")

    def test_human_channel_refused_by_adapter(self):
        self.assertEqual(channels.publish("Reddit", "x", True, {})["outcome"], "needs_human")


class Dates(Base):
    def test_same_day_catch_up(self):
        self.go([row()], now=NOW.replace(hour=19))
        self.assertEqual(len(self.published), 1)

    def test_not_before_time(self):
        self.go([row()], now=NOW.replace(hour=9))
        self.assertEqual(self.published, [])

    def test_earlier_day_is_missed(self):
        results = self.go([row()], now=NOW + dt.timedelta(days=1))
        self.assertEqual(results[0]["status"], "missed")
        self.assertEqual(self.published, [])
        self.assertEqual(state.load()["weekly-2026w49-x"]["status"], "missed")

    def test_row_before_go_live_is_ignored(self):
        self.assertEqual(self.go([row(date="2026-11-23")]), [])

    def test_first_live_gate(self):
        early = dt.datetime(2026, 11, 23, 11, 0, tzinfo=KST)
        self.go([row(date="2026-11-23")], live=True, now=early)
        self.assertEqual(self.published, [("X", False)])
        self.assertFalse(self.path.exists())

    def test_rehearsal_by_default(self):
        self.go([row()], live=False)
        self.assertEqual(self.published, [("X", False)])
        self.assertEqual(self.writes, [])
        self.assertFalse(self.path.exists())


class ExactlyOnce(Base):
    def test_publishing_is_never_retried(self):
        state.set_status("weekly-2026w49-x", "publishing", channel="X")
        results = self.go([row()])
        self.assertEqual(self.published, [])
        self.assertEqual(results[0]["status"], "unknown")
        self.assertEqual(state.load()["weekly-2026w49-x"]["status"], "unknown")
        self.assertEqual(self.go([row()]), [])
        self.assertEqual(self.published, [])

    def test_publishing_written_before_click(self):
        seen = []

        def spy(channel, text, live, secrets):
            seen.append(state.load()["weekly-2026w49-x"]["status"])
            return ok_publish(channel, text, live, secrets)
        self.go([row()], publish=spy)
        self.assertEqual(seen, ["publishing"])
        self.assertEqual(state.load()["weekly-2026w49-x"]["status"], "published")
        self.assertEqual(self.writes, [("weekly-2026w49-x", "https://x.com/trina_ax/status/1", LIVE_DAY)])

    def test_crash_during_publish_is_unknown(self):
        def boom(*a):
            raise RuntimeError("died")
        self.assertEqual(self.go([row()], publish=boom)[0]["status"], "unknown")
        self.go([row()])
        self.assertEqual(self.published, [])

    def test_no_permalink_is_unknown(self):
        def nolink(*a):
            return {"outcome": "unknown", "url": "", "error": "no link", "clicked": True}
        self.assertEqual(self.go([row()], publish=nolink)[0]["status"], "unknown")
        self.assertEqual(self.writes, [])

    def test_already_published_skipped(self):
        state.set_status("weekly-2026w49-x", "published", channel="X", url="https://x.com/trina_ax/status/1")
        self.go([row(Status="Posted")])
        self.assertEqual(self.published, [])

    def test_sheet_posted_or_link_skipped(self):
        self.go([row(Status="Posted"), row("weekly-2026w49-threads", "Threads", **{"Published link": "https://t/1"})])
        self.assertEqual(self.published, [])

    def test_sheet_write_failure_keeps_published(self):
        def bad(*a):
            raise RuntimeError("sheet down")
        publisher.run(True, None, NOW, lambda: [row()], bad, ok_publish, {})
        self.assertEqual(state.load()["weekly-2026w49-x"]["status"], "published")
        self.go([row()])
        self.assertEqual(self.published, [])
        self.assertEqual(len(self.writes), 1)

    def test_corrupt_state_stops_the_run(self):
        self.path.write_text("{broken")
        with self.assertRaises(state.StateError):
            self.go([row()])
        self.assertEqual(self.published, [])

    def test_failed_post_is_never_retried(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "state.json"
            self.assertTrue(state.claim("p", "X", f))
            state.set_status("p", "failed", error="selector", path=f)
            self.assertFalse(state.claim("p", "X", f))

class Content(Base):
    def test_placeholder_blocks(self):
        for text in ("Try [PLACEHOLDER] now", "See [INSERT LINK]", "Hello {{name}}", "a [todo: fix] b"):
            r = row(**{"Body (paste)": text})
            self.assertEqual(publisher.decide(r, None, NOW)[0], "needs_human", text)

    def test_lint_blocks_too_long(self):
        r = row(**{"Body (paste)": "x" * 400})
        self.assertEqual(publisher.decide(r, None, NOW)[0], "needs_human")


class Browser(Base):
    def proc(self, line):
        return mock.Mock(stdout=line + "\n", stderr="")

    def test_wrong_account_blocks(self):
        out = '@@RESULT {"clicked":false,"outcome":"needs_human","error":"wrong account signed in"}'
        res = channels.publish_browser("X", "hi", True, {"ASIDE_PROFILE": "p"}, lambda s, p: self.proc(out))
        self.assertEqual((res["outcome"], res["clicked"]), ("needs_human", False))

    def test_account_check_precedes_click(self):
        script = channels.build_script("X", "hi", "trina_ax", True)
        self.assertLess(script.index("handle !== CFG.account"), script.index("await button.click()"))

    def test_rehearsal_script_cannot_click_post(self):
        for ch in ("X", "Threads"):
            script = channels.build_script(ch, "hi", "acct", False)
            self.assertNotIn("button.click", script)
            self.assertNotIn("tweetButton", script)

    def test_unparseable_live_output_is_unknown(self):
        res = channels.publish_browser("X", "hi", True, {"ASIDE_PROFILE": "p"}, lambda s, p: self.proc("garbage"))
        self.assertEqual((res["outcome"], res["clicked"]), ("unknown", True))

    def test_permalink_must_be_our_account(self):
        out = '@@RESULT {"clicked":true,"outcome":"published","url":"https://x.com/someone/status/9"}'
        res = channels.publish_browser("X", "hi", True, {"ASIDE_PROFILE": "p"}, lambda s, p: self.proc(out))
        self.assertEqual(res["outcome"], "unknown")

    def test_text_cannot_break_out_of_script(self):
        script = channels.build_script("X", 'a"; evil(); //\n ', "acct", False)
        self.assertNotIn('a"; evil', script)


class Discord(Base):
    HOOK = "https://discord.com/api/webhooks/123/abc-DEF"

    def test_missing_webhook(self):
        self.assertEqual(channels.publish_discord("x", True, {})["outcome"], "needs_human")

    def test_rehearsal_never_posts(self):
        calls = []

        def req(url, method="GET", payload=None):
            calls.append(method)
            return {"guild_id": "1"}
        self.assertEqual(channels.publish_discord("x", False, {"DISCORD_WEBHOOK_URL": self.HOOK}, req)["outcome"], "rehearsed")
        self.assertEqual(calls, ["GET"])

    def test_live_url_and_no_mentions(self):
        sent = {}

        def req(url, method="GET", payload=None):
            if method == "POST":
                sent.update(url=url, payload=payload)
                return {"id": "9", "channel_id": "8"}
            return {"guild_id": "7"}
        res = channels.publish_discord("x", True, {"DISCORD_WEBHOOK_URL": self.HOOK}, req)
        self.assertEqual(res["url"], "https://discord.com/channels/7/8/9")
        self.assertTrue(sent["url"].endswith("?wait=true"))
        self.assertEqual(sent["payload"]["allowed_mentions"], {"parse": []})

    def test_lost_response_is_unknown(self):
        def req(url, method="GET", payload=None):
            if method == "POST":
                raise urllib.error.URLError("timeout")
            return {"guild_id": "7"}
        res = channels.publish_discord("x", True, {"DISCORD_WEBHOOK_URL": self.HOOK}, req)
        self.assertEqual((res["outcome"], res["clicked"]), ("unknown", True))

    def test_redact_hides_webhook(self):
        self.assertNotIn("abc-DEF", channels.redact(f"failed {self.HOOK}"))


class Notify(Base):
    def test_notify_failure_is_contained(self):
        fake = mock.Mock(notify_run=mock.Mock(side_effect=RuntimeError("down")))
        with mock.patch.dict(sys.modules, {"automation.notify": fake}):
            publisher.notify([{"post_id": "p"}])
        fake.notify_run.assert_called_once()


class Secrets(unittest.TestCase):
    def test_comments_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "env"
            p.write_text("# DISCORD_WEBHOOK_URL=nope\nASIDE_PROFILE='abc'\nOTHER=1\n")
            self.assertEqual(channels.load_secrets(p), {"ASIDE_PROFILE": "abc"})


if __name__ == "__main__":
    unittest.main()
