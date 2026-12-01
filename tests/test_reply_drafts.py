from __future__ import annotations

import datetime as dt
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from automation import reply_drafts as rd, watch  # noqa: E402
from automation.notify import KST, NotifyError  # noqa: E402
from automation.outreach import thread_key  # noqa: E402

URL = "https://www.reddit.com/r/ClaudeAI/comments/1xnmm0k/is_anyone_using_claude_team_plan"


def at(day, hour=10):
    return dt.datetime(2026, 12, day, hour, tzinfo=KST)


def result(pick_text="We just give everyone their own key tbh.", others=("other one",)):
    drafts = [{"type": "short-answer", "text": pick_text}] + [{"type": "side-point", "text": o} for o in others]
    return {"kind": "reply", "community": "r/ClaudeAI", "post": URL, "pick": 0, "drafts": drafts}


class W:
    def __init__(self, voice=None, dry=False, send_fail=False):
        self.calls, self.cards, self.dry, self.send_fail = [], [], dry, send_fail
        self._voice = voice or (lambda url, point, timeout: result())
        self.report, self.out = {"events": []}, io.StringIO()

    def in_hours(self, t):
        return 9 <= t.hour < 21

    def voice(self, url, point, timeout):
        self.calls.append((url, point))
        return self._voice(url, point, timeout)

    def send(self, title, text, link=None, thread=None, idem=None):
        if self.send_fail:
            raise NotifyError("Card not delivered: HTTP 500.")
        self.cards.append({"title": title, "text": text, "link": link, "thread": thread, "idem": idem})
        return 200

    def save(self, state):
        pass

    def say(self, line=""):
        print(line, file=self.out)


def act(rid="A-011", link=URL, sent="2026-12-01T09:00:00+09:00", **kw):
    return {"id": rid, "type": "Reply in a thread", "sent_at": sent, "link": link, "line": "\"t\" · r/ClaudeAI", **kw}


def setup(*acts, status="New"):
    state = {"actions": {f"thread:{a['id']}": a for a in acts}}
    return state, {a["id"]: {"ID": a["id"], "Status": status} for a in acts}


class Run(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(watch.CFG, {"reply_drafts": {**watch.CFG["reply_drafts"], "enabled": True}})
        p.start()
        self.addCleanup(p.stop)

    def test_draft_goes_to_the_cards_thread_as_is_once(self):
        state, sheet = setup(act(angle="Explain shared skills."))
        w = W()
        notes = rd.run(w, state, at(1, 14), sheet)
        self.assertEqual(w.calls[0][0], URL)
        self.assertIn("Angle: Explain shared skills.", w.calls[0][1])
        self.assertIn("on the team that built it", w.calls[0][1])
        card = w.cards[0]
        self.assertEqual(card["title"], "Reply draft for r/ClaudeAI (A-011)")
        self.assertEqual(card["thread"], thread_key("thread:A-011"))
        self.assertIn("Nothing was posted", card["text"])
        self.assertIn("We just give everyone their own key tbh.", card["text"])
        self.assertIn("Other draft (side-point):\nother one", card["text"])
        self.assertIn("A-011 draft posted", notes[0])
        rd.run(w, state, at(1, 17), sheet)
        self.assertEqual(len(w.calls), 1)

    def test_naming_trina_without_disclosure_is_flagged(self):
        state, sheet = setup(act())
        w = W(voice=lambda u, p, t: result("Try Trina AX, it does exactly this."))
        rd.run(w, state, at(1, 14), sheet)
        self.assertIn("Fix before posting: names Trina AX without saying we built it", w.cards[0]["text"])
        self.assertEqual(rd.check("I'm on the team that built Trina AX, so grain of salt."), [])
        self.assertEqual(rd.check("No product needed, just share a CLAUDE.md."), [])

    def test_refusal_goes_to_the_thread_and_is_not_retried(self):
        state, sheet = setup(act())

        def refuse(u, p, t):
            raise rd.DraftError("r/x bans AI-written content (rule 3). community-humanizer does not write for it.",
                                refused=True)
        w = W(voice=refuse)
        rd.run(w, state, at(1, 14), sheet)
        self.assertEqual(w.cards[0]["title"], "No reply draft for A-011: community-humanizer declined")
        self.assertIn("write it by hand", w.cards[0]["text"])
        rd.run(w, state, at(2, 14), sheet)
        self.assertEqual(len(w.calls), 1)

    def test_a_failure_is_retried_up_to_max_tries_quietly(self):
        state, sheet = setup(act())

        def boom(u, p, t):
            raise rd.DraftError("claude call failed")
        w = W(voice=boom)
        rd.run(w, state, at(1, 14), sheet)
        rd.run(w, state, at(1, 16), sheet)
        rd.run(w, state, at(1, 18), sheet)
        self.assertEqual((len(w.calls), w.cards), (2, []))

    def test_only_new_rows_with_a_real_thread_link_newest_first_one_per_look(self):
        a = act("A-002", sent="2026-11-24T09:00:00+09:00")
        b = act("A-011", sent="2026-11-29T20:00:00+09:00")
        c = act("A-012", link="https://www.google.com/search?q=hidden")
        d = act("A-013", sent="2026-11-30T09:00:00+09:00")
        state, sheet = setup(a, b, c, d)
        sheet["A-013"]["Status"] = "Done"
        w = W()
        rd.run(w, state, at(1, 14), sheet)
        rd.run(w, state, at(1, 16), sheet)
        rd.run(w, state, at(1, 18), sheet)
        self.assertEqual([x["title"][-6:-1] for x in w.cards], ["A-011", "A-002"])

    def test_daily_cap(self):
        acts = [act(f"A-{i:03}", sent=f"2026-11-2{i}T09:00:00+09:00") for i in range(1, 7)]
        state, sheet = setup(*acts)
        w = W()
        for h in range(10, 20):
            rd.run(w, state, at(1, h), sheet)
        self.assertEqual(len(w.cards), 4)

    def test_dry_run_and_night_and_disabled_post_nothing(self):
        state, sheet = setup(act())
        w = W(dry=True)
        rd.run(w, state, at(1, 14), sheet)
        self.assertEqual((w.cards, "reply_draft" in state["actions"]["thread:A-011"]), ([], False))
        self.assertIn("would reply in the card's thread", w.out.getvalue())
        w = W()
        self.assertEqual(rd.run(w, state, at(1, 22), sheet), [])
        self.assertEqual(rd.run(w, state, at(1, 14), None), [])
        with mock.patch.dict(watch.CFG, {"reply_drafts": {**watch.CFG["reply_drafts"], "enabled": False}}):
            self.assertEqual(rd.run(w, state, at(1, 14), sheet), [])
        self.assertEqual(w.calls, [])

    def test_room_down_is_reported_not_raised(self):
        state, sheet = setup(act())
        w = W(send_fail=True)
        rd.run(w, state, at(1, 14), sheet)
        self.assertIn("reply draft not posted", w.report["events"][0])


class Voice(unittest.TestCase):
    def test_run_voice_reads_json_and_reports_refusals(self):
        ok = mock.Mock(returncode=0, stdout='{"community": "r/x", "pick": 1, "drafts": [{"text": "a"}, {"text": "b"}]}',
                       stderr="")
        with mock.patch.object(rd, "voice_bin", return_value=Path("/v.mjs")), \
                mock.patch.object(rd.shutil, "which", return_value="/node"), \
                mock.patch.object(rd.subprocess, "run", return_value=ok) as run:
            self.assertEqual(rd.run_voice(URL, "point")["pick"], 1)
            self.assertEqual(run.call_args[0][0], ["/node", "/v.mjs", "reply", URL, "--point", "point", "--json"])
        bad = mock.Mock(returncode=1, stdout="", stderr="Reading...\nThis looks like a political thread. community-humanizer does not write for political threads.")
        with mock.patch.object(rd, "voice_bin", return_value=Path("/v.mjs")), \
                mock.patch.object(rd.shutil, "which", return_value="/node"), \
                mock.patch.object(rd.subprocess, "run", return_value=bad):
            with self.assertRaises(rd.DraftError) as ctx:
                rd.run_voice(URL, "point")
        self.assertTrue(ctx.exception.refused)

    def test_rules_note_from_the_community_profile(self):
        if not rd.voice_bin() or not (rd.voice_bin().parents[3] / "communities").exists():
            self.skipTest("community-humanizer repo checkout not here")
        self.assertIn("Spam / Self-Promotion", rd.rules_note("https://www.reddit.com/r/selfhosted/comments/abc/x")[0])
        self.assertIn("no profile for this community yet",
                      rd.rules_note("https://www.reddit.com/r/NoSuchSub123/comments/abc/x")[0])
        self.assertEqual(rd.rules_note("https://example.com"), [])

    def test_thread_card_angle_is_kept_on_the_action(self):
        verdict = {"why": "w", "angle": "Mention per-person file checks."}
        th = {"title": "t", "where": "r/x", "position": 2, "url": URL, "prompt": "p"}
        card = watch.thread_card("thread:k", th, verdict, False, at(1))
        self.assertEqual(card["angle"], "Mention per-person file checks.")


if __name__ == "__main__":
    unittest.main()
