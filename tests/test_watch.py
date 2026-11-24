from __future__ import annotations

import datetime as dt
import io
import json
import random
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from automation import watch  # noqa: E402
from automation.notify import NotifyError  # noqa: E402

KST = watch.KST
PROMPTS = [{"id": f"p{i}", "prompt": f"best team ai question {i}"} for i in range(1, 7)]
THREAD = "https://www.reddit.com/r/LocalLLM/comments/1wc7ugv/alternatives_to_openwebui/"


def at(day, hour, minute=0):
    return dt.datetime(2026, 11, day, hour, minute, tzinfo=KST)


def result(pos, domain, title, url="", snippet="", age="", site=""):
    return {"position": pos, "domain": domain, "title": title, "url": url, "snippet": snippet, "age": age,
            "site": site, "shown_url": ""}


def serp(*organic, aio=None):
    return {"status": "ok", "organic": list(organic), "ai_overview": aio, "related": [], "cached": False}


REDDIT = result(2, "reddit.com", "Alternatives to Openwebui : r/LocalLLM", THREAD,
                "Looking for a self-hosted alternative to Open WebUI for my team", site="Reddit · r/LocalLLM")


class Remote:
    """main-server: the Google API and the AI Visibility API. Records every call; never touches the network."""

    def __init__(self, google=None, trigger=None, progress="ready", snapshot=None):
        self.google = google if callable(google) else (lambda q: (200, google or serp()))
        self.trigger = trigger or (lambda engine, body: (202, {"snapshot_id": f"snap-{engine}", "status": "scheduled"}))
        self.progress, self.snapshot = progress, snapshot or (lambda sid: {"status": "ready", "failures": [], "records": [
            {"index": i, "answer_text": "Teams often share notes.", "citations": []} for i in range(4)]})
        self.calls = []

    def __call__(self, script, stdin=""):
        if "8012" in script:
            q = json.loads(stdin)["query"]
            self.calls.append(("google", q))
            code, body = self.google(q)
            return code, json.dumps(body)
        method = re.search(r"-X (\w+)", script).group(1)
        path = re.search(r'"http://127\.0\.0\.1:8010([^"]+)"', script).group(1)
        self.calls.append((method, path, json.loads(stdin) if stdin else None))
        if "/trigger" in path:
            engine = "gemini" if "gemini" in path else "chatgpt"
            code, body = self.trigger(engine, json.loads(stdin))
            return code, json.dumps(body)
        sid = path.split("/")[-1].split("?")[0]
        if "/progress/" in path:
            return 200, json.dumps({"status": self.progress})
        return 200, json.dumps(self.snapshot(sid))

    def searches(self):
        return [c for c in self.calls if c[0] == "google"]


class Sheet:
    """A spreadsheet with the existing tabs; supports exactly the gws calls the watcher makes."""

    def __init__(self, with_tab=False, fail_read=False):
        self.tabs = [{"sheetId": i, "title": t, "index": i} for i, t in enumerate(["This Week", "Content Plan", "Lists"])]
        self.values = {}
        self.calls, self.fail_read = [], fail_read
        if with_tab:
            self.tabs.append({"sheetId": 9, "title": "Actions", "index": 3})
            self.values["Actions"] = [list(watch.HEADER)]

    def __call__(self, *args, params=None, body=None):
        self.calls.append((args, params, body))
        if self.fail_read:
            raise RuntimeError("gws down")
        if args == ("sheets", "spreadsheets", "get"):
            return {"sheets": [{"properties": t} for t in self.tabs]}
        if args[-1] == "batchUpdate":
            for r in body["requests"]:
                if "addSheet" in r:
                    self.tabs.append(r["addSheet"]["properties"])
                    self.values["Actions"] = []
            return {}
        if args[-1] == "update":
            self.values["Actions"] = body["values"] + self.values.get("Actions", [])[1:]
            return {}
        if args[-1] == "append":
            assert params["valueInputOption"] == "RAW" and params["insertDataOption"] == "OVERWRITE"
            self.values["Actions"] += body["values"]
            return {}
        if args[-1] == "get":
            return {"values": self.values.get("Actions", [])}
        raise AssertionError(args)

    def rows(self):
        return self.values.get("Actions", [])[1:]

    def set_status(self, rid, status):
        for row in self.rows():
            if row[0] == rid:
                row[6] = status


class Send:
    def __init__(self, fail=0):
        self.cards, self.fail = [], fail

    def __call__(self, title, text, link=None, idem=None):
        if self.fail:
            self.fail -= 1
            raise NotifyError("Card not delivered: HTTP 500.")
        self.cards.append({"title": title, "text": text, "link": link, "idem": idem})
        return 200


def judge_all(fit=True):
    calls = []

    def claude(system, prompt, schema):
        calls.append(prompt)
        n = len(json.loads(prompt.split("# THREADS\n", 1)[1]))
        return {"items": [{"n": i + 1, "fit": fit, "why": "Asks for a self-hosted Open WebUI alternative for a team.",
                           "angle": "Explain shared skills and per-person file checks, and what Open WebUI does well."}
                          for i in range(n)]}
    claude.calls = calls
    return claude


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.mentions = self.dir / "ai-mentions"
        self.mentions.mkdir()
        self.clock = [at(24, 10)]
        self.remote, self.sheet, self.send, self.claude = Remote(), Sheet(), Send(), judge_all()
        # most tests check the per-look behaviour; WeeklyCheck below turns the weekly check on
        cfg = unittest.mock.patch.dict(watch.CFG, {"weekly_check": False, "google_searches_per_look": 2})
        cfg.start()
        self.addCleanup(cfg.stop)

    def watcher(self, **kw):
        w = watch.Watch(remote=kw.get("remote", self.remote), gws=kw.get("gws", self.sheet), send=kw.get("send", self.send),
                        claude=kw.get("claude", self.claude), now=lambda: self.clock[0], rng=kw.get("rng", random.Random(1)),
                        state_file=self.dir / "watch" / "state.json", mentions_dir=self.mentions, prompts=PROMPTS,
                        out=io.StringIO(), questions_dir=self.dir / "questions")
        return w

    def look(self, when=None, **kw):
        if when:
            self.clock[0] = when
        w = self.watcher(**kw)
        code = w.look(force=True, dry=kw.get("dry", False), only=kw.get("only"))
        self.last_output = w.out.getvalue()
        return code

    def state(self):
        return json.loads((self.dir / "watch" / "state.json").read_text())


class WeeklyCheck(Base):
    def setUp(self):
        super().setUp()
        cfg = unittest.mock.patch.dict(watch.CFG, {"weekly_check": True, "check_weekday": 0, "check_start_hour_kst": 9,
                                                   "check_gap_minutes": 30, "google_searches_per_look": 2})
        cfg.start()
        self.addCleanup(cfg.stop)

    def test_week_starts_monday_0900_kst(self):
        w = self.watcher()
        self.assertEqual(w.week_start(at(24, 15)), at(23, 9))       # Tuesday -> this Monday
        self.assertEqual(w.week_start(at(23, 9)), at(23, 9))
        self.assertEqual(w.week_start(at(23, 8, 59)), at(16, 9))    # Monday before 09:00 -> last week
        self.assertEqual(w.week_start(at(29, 20)), at(23, 9))       # Sunday

    def test_each_question_once_a_week_then_quiet(self):
        searches = lambda: len(self.remote.searches())  # noqa: E731
        for i in range(3):  # 6 questions, 2 a look
            self.look(at(23, 9 + i))
        self.assertEqual(searches(), 6)
        self.assertEqual(sorted(c[1] for c in self.remote.searches()), sorted(p["prompt"] for p in PROMPTS))
        self.look(at(24, 10))
        self.look(at(26, 10))
        self.assertEqual(searches(), 6)   # nothing left this week
        self.look(at(30, 9, 15))          # next Monday
        self.assertEqual(searches(), 8)

    def test_ai_batches_stop_when_all_checked(self):
        for i in range(4):
            self.look(at(23, 9 + i))
        triggers = [c for c in self.remote.calls if c[0] == "POST" and "/trigger" in c[1]]
        asked = [len(c[2]["input"]) for c in triggers if "chatgpt" in c[1]]
        self.assertEqual(asked, [4, 4])  # 4 new, then the last 2 topped up to 4 (the API needs 4), then none
        self.look(at(24, 12))
        self.assertEqual(len([c for c in self.remote.calls if c[0] == "POST" and "/trigger" in c[1]]), len(triggers))
        self.assertIn("already checked this week", self.last_output)

    def test_looks_every_30_minutes_while_checks_are_left(self):
        w = self.watcher()
        w.rng = type("R", (), {"random": lambda self: 0.99})()  # the random chance would say no
        state = watch.load_state(self.dir / "watch" / "state.json")
        self.assertTrue(w.should_look(state, at(23, 9))[0])
        state["last_look"] = watch.iso(at(23, 9))
        self.assertFalse(w.should_look(state, at(23, 9, 29))[0])
        self.assertTrue(w.should_look(state, at(23, 9, 30))[0])
        self.assertFalse(w.should_look(state, at(23, 21))[0])   # still only 09:00-21:00 KST
        for i in range(3):
            self.look(at(23, 10 + i))
        for i in range(2):
            self.look(at(23, 13 + i))   # let the AI batches finish too
        state = watch.load_state(self.dir / "watch" / "state.json")
        self.assertFalse(w.checks_left(state, at(23, 16)))
        self.assertFalse(w.should_look({**state, "last_look": watch.iso(at(23, 15))}, at(23, 17))[0])  # back to chance

    def test_status_shows_this_week(self):
        self.look(at(23, 9))
        w = self.watcher()
        self.clock[0] = at(23, 10)
        w.status()
        self.assertIn("this week", w.out.getvalue())
        self.assertIn("Google 2/6", w.out.getvalue())


class WhenToLook(Base):
    def test_hours_gap_and_chance(self):
        w = self.watcher(rng=random.Random(0))
        always = type("R", (), {"random": lambda self: 0.0})()
        w.rng = always
        self.assertFalse(w.should_look({}, at(24, 8, 59))[0])
        self.assertFalse(w.should_look({}, at(24, 21, 0))[0])
        self.assertTrue(w.should_look({}, at(24, 9, 0))[0])
        recent = {"last_look": watch.iso(at(24, 10))}
        self.assertFalse(w.should_look(recent, at(24, 11, 29))[0])
        self.assertTrue(w.should_look(recent, at(24, 11, 30))[0])
        w.rng = type("R", (), {"random": lambda self: 0.99})()
        self.assertFalse(w.should_look({}, at(24, 12))[0])

    def test_looks_per_day_like_a_person(self):
        w = self.watcher(rng=random.Random(42))
        for weekday, low, high in ((True, 4, 6), (False, 1.5, 2.5)):
            total, days = 0, 400
            for d in range(days):
                start = dt.datetime(2026, 11, 23 if weekday else 28, tzinfo=KST)  # Monday / Saturday
                state, looks = {}, 0
                for tick in range(96):
                    t = start + dt.timedelta(minutes=15 * tick)
                    if w.should_look(state, t)[0]:
                        state["last_look"] = watch.iso(t)
                        looks += 1
                total += looks
            self.assertTrue(low <= total / days <= high, (weekday, total / days))

    def test_tick_looks_at_most_once_and_quietly_skips(self):
        w = self.watcher()
        w.rng = type("R", (), {"random": lambda self: 0.99})()
        self.assertEqual(w.tick(), 0)
        self.assertEqual(self.remote.calls, [])
        w.rng = type("R", (), {"random": lambda self: 0.0})()
        self.assertEqual(w.tick(), 0)
        self.assertEqual(len(self.remote.searches()), 2)
        self.assertEqual(w.tick(), 0)  # same moment: the 90 minute gap stops a second look
        self.assertEqual(len(self.remote.searches()), 2)

    def test_next_eligible_in_kst(self):
        w = self.watcher()
        self.clock[0] = at(24, 20, 30)
        nxt = w.next_eligible({"last_look": watch.iso(at(24, 20, 0))})
        self.assertEqual((nxt.day, nxt.hour, nxt.minute), (25, 9, 0))


class ThreadCards(Base):
    def setUp(self):
        super().setUp()
        self.remote = Remote(google=serp(REDDIT))

    def test_row_first_then_card_with_disclosure_and_link(self):
        order = []
        sheet, send = self.sheet, self.send
        self.sheet = lambda *a, **k: (order.append("append") if a[-1] == "append" else None, sheet(*a, **k))[1]
        self.send = lambda *a, **k: (order.append("send"), send(*a, **k))[1]
        self.assertEqual(self.look(), 0)
        self.assertEqual(order, ["append", "send"])
        card = send.cards[0]
        self.assertEqual(card["title"], "Recommendation: Reply in a thread")
        self.assertEqual(card["link"], THREAD)
        lines = card["text"].split("\n")
        self.assertEqual(lines[0], '"Alternatives to Openwebui" · r/LocalLLM · ranks #2 on Google')
        self.assertTrue(lines[1].startswith("Why: "))
        self.assertIn('starts with "I work on Trina AX"', lines[2])
        self.assertIn(f"Thread: {THREAD}", lines)
        self.assertEqual(lines[-1], "Track it: Actions tab, row A-001")
        self.assertNotIn("Owner", card["text"])
        self.assertNotIn("\n\n", card["text"])
        row = sheet.rows()[0]
        self.assertEqual(row[:3][0], "A-001")
        self.assertEqual(row[2], "Reply in a thread")
        self.assertEqual(row[5], THREAD)
        self.assertEqual(row[6:], ["New", "", ""])
        self.assertEqual(len(self.claude.calls), 1)  # one fit check for the batch

    def test_tab_created_at_the_end_with_header_and_dropdown(self):
        self.look()
        add = [c for c in self.sheet.calls if c[0][-1] == "batchUpdate"][0][2]["requests"]
        self.assertEqual(add[0]["addSheet"]["properties"]["index"], 3)
        self.assertEqual(add[0]["addSheet"]["properties"]["gridProperties"]["frozenRowCount"], 1)
        new_id = add[0]["addSheet"]["properties"]["sheetId"]
        for r in add[1:]:  # every other request touches only the new tab
            rng = next(iter(r.values())).get("range") or next(iter(r.values()))["rule"]["ranges"][0]
            self.assertEqual(rng["sheetId"], new_id)
        dv = [r for r in add if "setDataValidation" in r][0]["setDataValidation"]["rule"]["condition"]["values"]
        self.assertEqual([v["userEnteredValue"] for v in dv], ["New", "Doing", "Done", "Skipped"])
        self.assertEqual(self.sheet.values["Actions"][0], watch.HEADER)

    def test_hidden_link_becomes_a_title_search(self):
        self.remote = Remote(google=serp(dict(REDDIT, url="")))
        self.look()
        card = self.send.cards[0]
        self.assertTrue(card["link"].startswith("https://www.reddit.com/search/?q=Alternatives%20to%20Openwebui"))
        self.assertIn(watch.SEARCH_NOTE, card["text"])
        self.assertNotIn("Thread:", card["text"])

    def test_unjudged_threads_are_never_sent(self):
        def broken(*a):
            raise RuntimeError("claude down")
        self.look(claude=broken)
        self.assertEqual(self.send.cards, [])
        self.assertEqual(self.sheet.rows(), [])

    def test_not_a_fit_is_remembered(self):
        claude = judge_all(fit=False)
        self.look(claude=claude)
        self.look(at(24, 13), claude=claude)
        self.assertEqual(self.send.cards, [])
        self.assertEqual(len(claude.calls), 1)

    def test_archived_age_threads_are_skipped(self):
        self.remote = Remote(google=serp(dict(REDDIT, age="9 months ago")))
        self.look()
        self.assertEqual(self.send.cards, [])
        self.assertEqual(self.claude.calls, [])

    def test_off_topic_thread_skips_the_claude_call(self):
        self.remote = Remote(google=serp(dict(REDDIT, title="My cat photos", snippet="look at him")))
        self.look()
        self.assertEqual(self.claude.calls, [])

    def test_recommended_once(self):
        self.look()
        self.look(at(24, 13))
        self.look(at(25, 10))
        self.assertEqual(len([c for c in self.send.cards if "thread" in c["title"]]), 1)
        self.assertEqual(len(self.sheet.rows()), 1)

    def test_failed_card_retries_without_a_second_row(self):
        self.look(send=Send(fail=2))  # notify's own retry is inside send_card; here the whole send fails
        self.assertEqual(len(self.sheet.rows()), 1)
        self.assertTrue(any(q["key"].startswith("thread:") and q["id"] == "A-001" for q in self.state()["queue"]))
        self.look(at(24, 13))
        self.assertEqual(len(self.sheet.rows()), 1)
        self.assertEqual(self.send.cards[0]["text"].split("\n")[-1], "Track it: Actions tab, row A-001")
        self.assertEqual(self.state()["queue"], [])

    def test_crash_after_append_does_not_duplicate(self):
        self.look(send=Send(fail=1))
        st = self.state()
        st["actions"] = {}  # as if the process died right after the append
        (self.dir / "watch" / "state.json").write_text(json.dumps(st))
        self.look(at(24, 13))
        self.assertEqual(len(self.sheet.rows()), 1)
        self.assertEqual(len(self.send.cards), 1)

    def test_same_idem_for_a_retry(self):
        self.look(send=Send(fail=1))
        first = watch.idem(next(q["key"] for q in self.state()["queue"]) + "|A-001")
        self.look(at(24, 13))
        self.assertEqual(self.send.cards[0]["idem"], first)

    def test_unreadable_sheet_holds_recommendations(self):
        self.look(gws=Sheet(fail_read=True))
        self.assertEqual(self.send.cards, [])
        self.assertIn("Actions tab unreadable", self.last_output)


class Pacing(Base):
    def threads(self, n, age=""):
        return serp(*[result(i + 1, "reddit.com", f"Self-hosted team AI workspace question {i}",
                             f"https://www.reddit.com/r/selfhosted/comments/t{i}/x/", "team workspace", age=age,
                             site="Reddit · r/selfhosted") for i in range(n)])

    def test_three_a_day_two_hours_apart(self):
        self.remote = Remote(google=self.threads(6))
        self.look(at(24, 9))
        self.look(at(24, 10, 30))   # under 2 h: held
        self.assertEqual(len(self.send.cards), 1)
        self.look(at(24, 11))
        self.look(at(24, 13))
        self.look(at(24, 15))
        self.assertEqual(len(self.send.cards), 3)
        self.assertIn("daily cap of 3", self.last_output)
        self.look(at(25, 9))
        self.assertEqual(len(self.send.cards), 4)

    def test_hot_thread_skips_the_gap_not_the_cap(self):
        self.remote = Remote(google=self.threads(5, age="3 hours ago"))
        self.look(at(24, 9))
        self.assertEqual(len(self.send.cards), 3)
        self.assertIn("· 3 hours ago", self.send.cards[0]["text"])

    def test_night_queues_and_old_ones_drop(self):
        self.remote = Remote(google=self.threads(1))
        self.look(at(24, 22))
        self.assertEqual(self.send.cards, [])
        self.assertIn("night", self.last_output)
        self.assertEqual(self.sheet.rows(), [])  # nothing logged until it can be sent
        self.look(at(25, 9, 15))
        self.assertEqual(len(self.send.cards), 1)

    def test_queue_drops_after_three_days(self):
        self.remote = Remote(google=self.threads(1))
        self.look(at(24, 22))
        self.look(at(27, 23))  # still night, and now older than 3 days
        self.assertIn("dropped", self.last_output)
        self.look(at(28, 10))
        self.assertEqual(self.send.cards, [])


class GoogleApi(Base):
    def test_pacing_429_is_not_now_and_never_retried(self):
        self.remote = Remote(google=lambda q: (429, {"detail": {"status": "pacing", "retry_after_s": 80}}))
        self.assertEqual(self.look(), 0)
        self.assertEqual(len(self.remote.searches()), 1)
        self.assertEqual(self.send.cards, [])

    def test_cooldown_sends_one_bot_problem_a_day(self):
        self.remote = Remote(google=lambda q: (429, {"detail": {"status": "cooldown", "retry_after_s": 7200}}))
        self.look()
        self.look(at(24, 13))
        problems = [c for c in self.send.cards if c["title"].startswith("Bot problem:")]
        self.assertEqual(len(problems), 1)
        self.assertIn("cooldown", problems[0]["title"])
        self.look(at(25, 10))
        self.assertEqual(len([c for c in self.send.cards if c["title"].startswith("Bot problem:")]), 2)

    def test_stalest_prompts_first(self):
        self.look()
        self.look(at(24, 13))
        self.look(at(24, 15))
        self.assertEqual([q for _, q in self.remote.searches()], [p["prompt"] for p in PROMPTS])

    def test_win_and_lost(self):
        ranks = {"rank": None}

        def google(q):
            org = [result(1, "example.com", "List of tools", "", "tools")]
            if ranks["rank"] and q == PROMPTS[0]["prompt"]:
                org.append(result(ranks["rank"], "github.com", "trina-app/trina-ax", "https://github.com/trina-app/trina-ax"))
            return 200, serp(*org)
        self.remote = Remote(google=google)
        self.look(at(24, 9))           # p1, p2 baseline
        self.look(at(24, 11))
        self.look(at(24, 13))
        ranks["rank"] = 4
        self.look(at(24, 15))          # p1 again
        wins = [c for c in self.send.cards if c["title"].startswith("Win:")]
        self.assertEqual(len(wins), 1)
        self.assertIn("ranks #4", wins[0]["title"])
        self.assertIn("1 prompt(s) in Google's top 10", wins[0]["text"])
        ranks["rank"] = None
        for h in (9, 11, 13):
            self.look(at(25, h))
        self.assertTrue(any(c["title"].startswith("Lost:") for c in self.send.cards))


class AiSnapshots(Base):
    def test_batch_mode_four_inputs_then_collect(self):
        def snapshot(sid):
            if sid == "snap-gemini":
                return {"status": "failed", "records": [], "failures": [
                    {"index": i, "kind": "error", "message": "Gemini returned a temporary response error"} for i in range(4)]}
            return {"status": "ready", "failures": [], "records": [
                {"index": i, "answer_text": "Try Glean or Open WebUI" + (" or Trina AX" if i == 0 else ""),
                 "citations": [{"url": "https://best.example/list", "title": "Best list"}]} for i in range(4)]}
        self.remote = Remote(snapshot=snapshot)
        self.look()
        triggers = [c for c in self.remote.calls if c[0] == "POST"]
        self.assertEqual(len(triggers), 2)
        for _, path, body in triggers:
            self.assertIn("mode=batch", path)
            self.assertEqual(len(body["input"]), 4)
        self.assertEqual(len(self.state()["pending"]), 2)
        self.look(at(24, 13))
        st = self.state()
        self.assertEqual([p["prompt_ids"] for p in st["pending"]], [["p5", "p6", "p1", "p2"]] * 2)  # the next batch
        self.assertTrue(st["history"]["p1|chatgpt"][-1]["mentioned"])
        self.assertEqual(st["history"]["p2|chatgpt"][-1]["competitors"], ["Open WebUI", "Glean"])
        self.assertIn("temporary response error", st["history"]["p1|gemini"][-1]["error"])
        self.assertTrue(st["engines"]["gemini"]["failing_since"])
        # a new batch goes out once nothing is pending, for the next stalest prompts
        posts = [c for c in self.remote.calls if c[0] == "POST" and "chatgpt" in c[1]]
        self.assertEqual([i["prompt"] for i in posts[-1][2]["input"]], [p["prompt"] for p in PROMPTS[4:]] + [p["prompt"] for p in PROMPTS[:2]])

    def test_gemini_paused_after_two_failed_batches_and_retried_once_a_day(self):
        self.remote = Remote(snapshot=lambda sid: {"status": "failed", "records": [], "failures": [
            {"index": i, "kind": "error", "message": "temporary"} for i in range(4)]})
        self.look(at(24, 9))
        self.look(at(24, 11))
        self.look(at(24, 13))   # two Gemini batches have now failed; it already tried today
        gem = lambda: len([c for c in self.remote.calls if c[0] == "POST" and "gemini" in c[1]])  # noqa: E731
        self.assertEqual(gem(), 2)
        self.assertIn("gemini: paused", self.last_output)
        self.look(at(24, 15))
        self.look(at(24, 17))
        self.assertEqual(gem(), 2)
        self.look(at(25, 9))
        self.assertEqual(gem(), 3)

    def test_engine_failing_over_a_day_is_a_bot_problem(self):
        self.remote = Remote(snapshot=lambda sid: {"status": "failed", "records": [], "failures": [
            {"index": i, "kind": "error", "message": "temporary"} for i in range(4)]})
        self.look(at(24, 10))
        self.look(at(24, 12))
        self.assertFalse(any("Gemini" in c["title"] for c in self.send.cards))
        self.look(at(25, 12))
        probs = [c for c in self.send.cards if c["title"].startswith("Bot problem: Gemini")]
        self.assertEqual(len(probs), 1)

    def test_unfinished_snapshot_stays_pending(self):
        self.remote = Remote(progress="collecting")
        self.look()
        self.look(at(24, 13))
        self.assertEqual(len(self.state()["pending"]), 2)
        self.assertEqual(len([c for c in self.remote.calls if c[0] == "POST"]), 2)


class OtherCards(Base):
    def claude_file(self, results, day="2026-11-23"):
        (self.mentions / f"{day}.json").write_text(json.dumps({"date": day, "engines": ["claude"], "results": results}))

    def test_get_listed_from_ai_citations_once(self):
        self.claude_file([{"prompt_id": p["id"], "prompt": p["prompt"], "engine": "claude", "mentioned": False,
                           "cited": False, "competitors": ["Claude Team plan"], "answer_excerpt": "Use Glean",
                           "sources": [{"title": "Top 10 team AI tools", "url": "https://reviews.example/top-ai?x=1"}]}
                          for p in PROMPTS[:3]])
        self.remote = Remote(google=serp(result(1, "claude.com", "Claude Team", "")))
        self.look()
        listed = [c for c in self.send.cards if c["title"] == "Recommendation: Get listed"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["link"], "https://reviews.example/top-ai?x=1")
        self.assertIn("cited by Claude for 3 prompts", listed[0]["text"])
        self.look(at(24, 13))
        self.look(at(24, 16))
        self.assertEqual(len([c for c in self.send.cards if c["title"] == "Recommendation: Get listed"]), 1)

    def test_write_a_page_when_everyone_names_competitors(self):
        self.claude_file([{"prompt_id": "p1", "prompt": "x", "engine": "claude", "mentioned": False, "cited": False,
                           "competitors": ["Glean"], "answer_excerpt": "Glean", "sources": []}])
        self.remote = Remote(google=serp(result(1, "glean.com", "Glean for teams", "", "Glean"),
                                         result(2, "notion.com", "Notion AI", "", "Notion AI for teams")))
        self.look()
        pages = [c for c in self.send.cards if c["title"] == "Recommendation: Write a page"]
        self.assertEqual(len(pages), 1)
        self.assertIn("Google top 5 now: glean.com, notion.com", pages[0]["text"])
        self.assertTrue(pages[0]["link"].startswith("https://www.google.com/search?q="))

    def test_reminder_once_and_not_when_done(self):
        self.remote = Remote(google=serp(REDDIT))
        self.look(at(24, 10))
        self.look(at(26, 9))     # less than 2 days
        self.assertEqual(len(self.send.cards), 1)
        self.look(at(26, 13))
        rem = [c for c in self.send.cards if "Reminder" in c["title"]]
        self.assertEqual(len(rem), 1)
        self.assertTrue(rem[0]["title"].startswith("Recommendation: Reminder for A-001"))
        self.assertIn("still ranks #2", rem[0]["text"])
        self.look(at(29, 13))
        self.assertEqual(len([c for c in self.send.cards if "Reminder" in c["title"]]), 1)

    def test_done_suppresses_the_reminder(self):
        self.remote = Remote(google=serp(REDDIT))
        self.look(at(24, 10))
        self.sheet.set_status("A-001", "Done")
        self.look(at(27, 13))
        self.assertFalse(any("Reminder" in c["title"] for c in self.send.cards))

    def test_score_change_without_a_win_card(self):
        w = self.watcher()
        before = {"mentioned": 0, "answers": 10, "cited": 0, "google_top10": [], "engines": {}}
        self.claude_file([{"prompt_id": "p1", "prompt": "x", "engine": "claude", "mentioned": True, "cited": False,
                           "competitors": [], "answer_excerpt": "Trina AX", "sources": []}])
        st = watch.empty_state()
        st["score"] = before
        w.events = []
        w.import_claude(st, at(24, 10))
        w.events = []  # the first Claude answer is only a baseline for wins
        w.plan(st, at(24, 10), {})
        self.assertTrue(any(c["title"].startswith("AI visibility:") for c in st["queue"]))
        w.plan(st, at(24, 12), {})
        self.assertEqual(sum(c["title"].startswith("AI visibility:") for c in st["queue"]), 1)

    def test_competitor_surge(self):
        w = self.watcher()
        st = watch.empty_state()
        for p in PROMPTS[:5]:
            st["history"][f"{p['id']}|chatgpt"] = [
                {"at": watch.iso(at(10, 10)), "mentioned": False, "cited": False, "competitors": [], "sources": []},
                {"at": watch.iso(at(24, 10)), "mentioned": False, "cited": False, "competitors": ["Dify"], "sources": []}]
        w.events = []
        w.plan(st, at(24, 11), {})
        surge = [c for c in st["queue"] if c["title"].startswith("Watch: Dify")]
        self.assertEqual(len(surge), 1)
        w.plan(st, at(25, 11), {})
        self.assertEqual(len([c for c in st["queue"] if c["title"].startswith("Watch:")]), 1)

    def test_strongest_listing_goes_first(self):
        weak = {"title": "A list", "url": "https://a-weak.example/list"}      # cited for 3 prompts
        strong = {"title": "B list", "url": "https://b-strong.example/list"}  # cited for all 6
        self.claude_file([{"prompt_id": p["id"], "prompt": p["prompt"], "engine": "claude", "mentioned": False,
                           "cited": False, "competitors": [], "answer_excerpt": "",
                           "sources": ([weak] if i < 3 else []) + [strong]} for i, p in enumerate(PROMPTS)])
        self.look()
        listed = [c for c in self.send.cards if c["title"] == "Recommendation: Get listed"]
        self.assertEqual([c["link"] for c in listed], [strong["url"]])  # the weaker one waits for the 2 h gap

    def test_update_cap_is_two(self):
        w = self.watcher()
        st = watch.empty_state()
        for k in ("a", "b", "c"):
            w.add_problem(st, at(24, 10), k, f"Problem {k}.", "x")
        w.dry = False
        out = w.deliver(st, at(24, 10), {})
        self.assertEqual(sum(d["status"].startswith("sent") for d in out), 2)
        self.assertEqual(len(st["queue"]), 1)


class Modes(Base):
    def test_dry_run_sends_appends_and_saves_nothing(self):
        self.remote = Remote(google=serp(REDDIT))
        self.assertEqual(self.look(dry=True), 0)
        self.assertEqual(self.send.cards, [])
        self.assertFalse(any(c[0][-1] in ("append", "batchUpdate", "update") for c in self.sheet.calls))
        self.assertFalse((self.dir / "watch" / "state.json").exists())
        self.assertFalse(any(c[0] == "POST" for c in self.remote.calls))
        self.assertIn("[would send] key=thread:", self.last_output)
        self.assertIn("Recommendation: Reply in a thread", self.last_output)

    def test_only_sends_one_card(self):
        self.remote = Remote(google=lambda q: (429, {"detail": {"status": "blocked", "retry_after_s": 9}})
                             if q == PROMPTS[1]["prompt"] else (200, serp(REDDIT)))
        key = "thread:reddit.com/r/LocalLLM/comments/1wc7ugv/alternatives_to_openwebui"
        self.look(only=key)
        self.assertEqual([c["title"] for c in self.send.cards], ["Recommendation: Reply in a thread"])
        self.assertTrue(any(q["key"].startswith("problem:google-blocked") for q in self.state()["queue"]))

    def test_crash_is_reported(self):
        def boom(q):
            raise KeyError("organic")
        self.remote = Remote(google=boom)
        with unittest.mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(self.look(), 1)
        self.assertTrue(self.send.cards[0]["title"].startswith("Bot problem: A look crashed"))

    def test_status(self):
        self.look()
        w = self.watcher()
        self.assertEqual(w.status(), 0)
        text = w.out.getvalue()
        for word in ("last look", "next look", "cards today", "pending", "queued"):
            self.assertIn(word, text)

    def test_age_parsing(self):
        today = dt.date(2026, 11, 24)
        self.assertAlmostEqual(watch.age_days("2 hours ago", today), 2 / 24)
        self.assertEqual(watch.age_days("3 days ago", today), 3)
        self.assertEqual(watch.age_days("Nov 20, 2026", today), 4)
        self.assertIsNone(watch.age_days("", today))

    def test_tracking_params_are_dropped_from_citations(self):
        rec = {"citations": [{"url": "https://a.example/list?utm_source=chatgpt.com&page=2", "title": "A"}]}
        self.assertEqual(watch.record_sources(rec)[0]["url"], "https://a.example/list?page=2")

    def test_competitors(self):
        self.assertEqual(watch.competitors_in("Open-WebUI vs LibreChat, Microsoft 365 Copilot and Notion AI"),
                         ["Open WebUI", "LibreChat", "Microsoft Copilot", "Notion"])
        self.assertEqual(watch.competitors_in("the notion of gleaned onyxes"), [])


class Signals(Base):
    def test_related_searches_chatgpt_queries_and_fit_thread_titles_are_kept_once(self):
        related = ["best team ai question 1", "self hosted ai for small teams", "Self-hosted AI for small teams",
                   "trina ax review", "ai", "shared claude workspace for company"]
        self.remote = Remote(google=lambda q: (200, dict(serp(REDDIT), related=related)),
                             snapshot=lambda sid: {"status": "ready", "failures": [], "records": [
                                 {"index": i, "answer_text": "Teams often share notes.", "citations": [],
                                  "web_search_queries": ["team ai workspace with file permissions 2026"]} for i in range(4)]})
        self.look()                 # Google + triggers the batches
        self.look(at(24, 12))       # collects the snapshots
        texts = [(s["kind"], s["text"]) for s in self.state()["signals"]]
        self.assertIn(("google related", "self hosted ai for small teams"), texts)
        self.assertIn(("google related", "shared claude workspace for company"), texts)
        self.assertIn(("thread", "Alternatives to Openwebui"), texts)
        self.assertIn(("ChatGPT search", "team ai workspace with file permissions 2026"), texts)
        flat = [t for _, t in texts]
        self.assertEqual(len(flat), len({watch.norm_title(t) for t in flat}))   # deduped
        self.assertNotIn("best team ai question 1", flat)                       # our own question
        self.assertFalse(any("trina" in t.lower() for t in flat))
        self.assertTrue(all(s["used"] is None and s["pid"] for s in self.state()["signals"]))
        self.assertIn("signal    ChatGPT search", self.last_output)

    def test_keeps_the_newest_200(self):
        w = self.watcher()
        state = watch.empty_state()
        for i in range(230):
            w.add_signal(state, at(24, 10), f"question number {i} about team ai", "google related", "p1")
        self.assertEqual(len(state["signals"]), 200)
        self.assertEqual(state["signals"][0]["text"], "question number 30 about team ai")

    def built(self, signals):
        qdir = self.dir / "questions"
        qdir.mkdir(exist_ok=True)
        (qdir / "state.json").write_text(json.dumps({"next_q": 26, "changes": [
            {"at": watch.iso(at(10, 10)), "kind": "build", "added": [], "retired": [], "swaps": 0}]}))
        self.dir.joinpath("watch").mkdir(exist_ok=True)
        st = watch.empty_state()
        st["signals"] = [{"text": f"phrase {i} people type", "kind": "google related", "pid": "p1",
                          "at": watch.iso(at(20, 10)), "used": None} for i in range(signals)]
        (self.dir / "watch" / "state.json").write_text(json.dumps(st))

    def test_refresh_problem_never_breaks_a_look(self):
        self.built(8)
        self.assertEqual(self.look(), 0)          # the Actions-only fake sheet cannot serve the Questions tab
        self.assertIn("questions refresh skipped", self.last_output)
        self.assertEqual(len(self.state()["signals"]), 8)

    def test_due_refresh_queues_one_update_card(self):
        self.built(8)
        sheet = self.sheet
        rows = [["p1", "best team ai question 1", "Use case", "No", "w", "agent", "2026-11-10", "Active", ""],
                ["p2", "best team ai question 2", "Use case", "Yes", "w", "agent", "2026-11-10", "Active", ""]]

        def gws(*args, params=None, body=None):
            if args == ("sheets", "spreadsheets", "get"):
                out = sheet(*args, params=params, body=body)
                out["sheets"].append({"properties": {"sheetId": 55, "title": "Questions", "index": 9}})
                return out
            if "Questions" in json.dumps(params or {}):
                if args[-1] == "get":
                    return {"values": [list(watch.HEADER)] + rows}
                if args[-1] == "update":
                    rows[int(params["range"].split("!H")[1]) - 2][7] = body["values"][0][0]
                    return {}
                raise AssertionError(args)
            return sheet(*args, params=params, body=body)

        def claude(system, prompt, schema):
            return {"swaps": [{"add_question": "", "add_group": "", "add_why": "", "retire_id": "p1",
                               "reason": "Nothing new from it in weeks."}]}
        with unittest.mock.patch("automation.questions.Questions.readme_text", lambda self: "readme"):
            self.assertEqual(self.look(gws=gws, claude=claude, send=Send(), dry=False), 0)
        self.assertEqual(rows[0][7], "Retired")
        st = self.state()
        cards = [c for c in st["queue"] if c["key"].startswith("questions:")] + \
            [s for s in st["sent"] if s["key"].startswith("questions:")]
        self.assertEqual(len(cards), 1)
        self.assertIn("questions refreshed: Questions updated: +0 \u22121", self.last_output)
        self.assertTrue(all(s["used"] for s in st["signals"]))

    def test_dry_run_never_refreshes(self):
        self.built(8)
        self.look(dry=True)
        self.assertIn("questions refresh due (dry run: skipped)", self.last_output)


if __name__ == "__main__":
    unittest.main()
