from __future__ import annotations

import datetime as dt
import io
import json
import random
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from automation import questions as Q  # noqa: E402
from automation import watch  # noqa: E402

KST = watch.KST
OLD = Q.old_prompts()


def at(day, hour=10):
    return dt.datetime(2026, 11, day, hour, tzinfo=KST)


def good_items(n=25, core=15):
    """25 distinct questions, every group used, the first one equal to an old prompt (case and punctuation aside)."""
    topics = ["shared ai workspace", "claude code rollout", "company file permissions", "self hosted chat server",
              "token limits per person", "slack ai assistant", "team prompt library", "codex for engineers",
              "ai onboarding for new hires", "notion and linear in chat", "one api key for staff", "mcp servers for staff",
              "mobile ai app for staff", "skills for support teams", "finance files privacy", "docker ai server",
              "office mac server", "agpl ai tools", "ai seat costs", "shared context across chats", "open webui swap",
              "librechat swap", "glean replacement", "chatgpt business swap", "claude team swap", "extra topic one",
              "extra topic two"]
    items = []
    for i in range(n):
        items.append({"question": f"how do we set up {topics[i]} for a small company", "group": Q.GROUPS[i % 4],
                      "why": "Ops leads ask this when each person sets up AI alone.", "core": i < core})
    items[0]["question"] = OLD[6]["prompt"].lower() + "?"   # same as p7 once normalized
    return items


class Sheet:
    """The spreadsheet: other tabs plus (maybe) Questions. Supports exactly the gws calls automation.questions makes."""

    def __init__(self, rows=None, fail=False):
        self.tabs = [{"sheetId": i, "title": t, "index": i} for i, t in enumerate(["This Week", "Content Plan", "Actions"])]
        self.values, self.calls, self.fail = {}, [], fail
        if rows is not None:
            self.tabs.append({"sheetId": 77, "title": "Questions", "index": 3})
            self.values["Questions"] = [list(Q.HEADER)] + [list(r) for r in rows]

    def __call__(self, *args, params=None, body=None):
        self.calls.append((args, params, body))
        if self.fail:
            raise RuntimeError("gws down")
        if args == ("sheets", "spreadsheets", "get"):
            return {"sheets": [{"properties": t} for t in self.tabs]}
        assert "Questions" in json.dumps(params) or args[-1] == "batchUpdate", "touched another tab"
        if args[-1] == "batchUpdate":
            for r in body["requests"]:
                if "addSheet" in r:
                    self.tabs.append(r["addSheet"]["properties"])
                    self.values["Questions"] = []
            return {}
        if args[-1] == "update":
            assert params["valueInputOption"] == "RAW"
            rng = params["range"].split("!")[1]
            if rng == "A1:I1":
                self.values["Questions"] = body["values"] + self.values["Questions"][1:]
            else:  # a single Status cell, e.g. H5
                assert rng.startswith("H") and rng[1:].isdigit(), rng
                self.values["Questions"][int(rng[1:]) - 1][7] = body["values"][0][0]
            return {}
        if args[-1] == "append":
            assert params["valueInputOption"] == "RAW" and params["insertDataOption"] == "OVERWRITE"
            self.values["Questions"] += [list(r) for r in body["values"]]
            return {}
        if args[-1] == "get":
            return {"values": self.values.get("Questions", [])}
        raise AssertionError(args)

    def rows(self):
        return self.values.get("Questions", [])[1:]

    def writes(self):
        return [c for c in self.calls if c[0][-1] in ("append", "update", "batchUpdate")]


def row(qid, text, core="No", status="Active", group="Use case"):
    return [qid, text, group, core, "why", Q.BUILD_SOURCE, "2026-11-24", status, ""]


ACTIVE = [row("p7", "best ways to use claude code as a team", core="Yes"),
          row("q01", "self hosted ai chat for a small company"),
          row("q02", "ai assistant that respects file permissions", core="Yes"),
          row("q03", "slack bot that answers from company docs")]


class Claude:
    def __init__(self, answer=None, fail=False):
        self.answer, self.fail, self.calls = answer, fail, []

    def __call__(self, system, prompt, schema):
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        if self.fail:
            raise RuntimeError("claude down")
        return self.answer() if callable(self.answer) else self.answer


def signals(n, used=None, pid="q01"):
    return [{"text": f"new phrasing number {i} people use", "kind": "google related", "pid": pid,
             "at": watch.iso(at(20)), "used": used} for i in range(n)]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.clock = [at(24)]
        self.wstate_file = self.dir / "watch" / "state.json"

    def q(self, sheet, claude=None, readme=lambda: "<h1>Trina AX</h1> The AI your whole team shares."):
        self.out = io.StringIO()
        return Q.Questions(gws=sheet, claude=claude or Claude(), now=lambda: self.clock[0], data_dir=self.dir / "q",
                           watch_state=self.wstate_file, readme=readme, out=self.out)

    def qstate(self, **kw):
        (self.dir / "q").mkdir(exist_ok=True)
        (self.dir / "q" / "state.json").write_text(json.dumps({"next_q": 4, "changes": [
            {"at": watch.iso(at(10)), "kind": "build", "added": [], "retired": [], "swaps": 0}], **kw}))


class Validate(unittest.TestCase):
    def test_good_list_passes(self):
        self.assertEqual(len(Q.validate_build(good_items())), 25)

    def test_bad_lists_fail_loudly(self):
        cases = {"24 questions": good_items(24), "14 core": good_items(core=14)}
        trina = good_items(); trina[3]["question"] = "is trina ax good for a small company"
        dup = good_items(); dup[5]["question"] = dup[4]["question"].upper() + "!"
        near = good_items(); near[5]["question"] = "how do we set up " + good_items()[4]["question"][17:] + " please"
        long_why = good_items(); long_why[2]["why"] = "x" * 141
        korean = good_items(); korean[2]["question"] = "팀 AI 워크스페이스 추천해 주세요 for teams"
        group = good_items(); group[2]["group"] = "Other"
        mix = good_items()
        for q in mix:
            q["group"] = "Use case" if q["group"] == "Problem" else q["group"]
        cases.update({"names Trina AX": trina, "duplicates": dup, "near": near, "why must": long_why,
                      "not plain English": korean, "unknown group": group, "group \"Problem\"": mix})
        for needle, items in cases.items():
            with self.subTest(needle):
                with self.assertRaises(Q.QuestionsError) as cm:
                    Q.validate_build(items)
                self.assertIn("duplicates" if needle == "near" else needle, str(cm.exception))


class Build(Base):
    def test_build_creates_the_tab_last_and_writes_25_active_rows(self):
        sheet, claude = Sheet(), Claude({"questions": good_items()})
        self.assertEqual(self.q(sheet, claude).build(), 0)
        self.assertEqual(len(claude.calls), 1)
        self.assertIn("The AI your whole team shares", claude.calls[0]["prompt"])
        self.assertNotIn("<h1>", claude.calls[0]["prompt"])
        self.assertIn("# FACTS: BRIEF", claude.calls[0]["prompt"])
        add = [c for c in sheet.calls if c[0][-1] == "batchUpdate"][0][2]["requests"]
        props = add[0]["addSheet"]["properties"]
        self.assertEqual((props["title"], props["index"], props["gridProperties"]["frozenRowCount"]), ("Questions", 3, 1))
        for r in add[1:]:  # every request touches only the new tab
            rng = next(iter(r.values())).get("range") or next(iter(r.values()))["rule"]["ranges"][0]
            self.assertEqual(rng["sheetId"], props["sheetId"])
        lists = {r["setDataValidation"]["range"]["startColumnIndex"]:
                 [v["userEnteredValue"] for v in r["setDataValidation"]["rule"]["condition"]["values"]]
                 for r in add if "setDataValidation" in r}
        self.assertEqual(lists, {7: ["Active", "Proposed", "Retired"], 3: ["Yes", "No"]})
        wrapped = {r["repeatCell"]["range"].get("startColumnIndex") for r in add
                   if "repeatCell" in r and r["repeatCell"]["fields"] == "userEnteredFormat.wrapStrategy"}
        self.assertEqual(wrapped, {1, 4})
        self.assertEqual(sheet.values["Questions"][0], Q.HEADER)
        rows = sheet.rows()
        self.assertEqual(len(rows), 25)
        self.assertEqual(rows[0][0], "p7")                     # same as an old prompt: its id (and history) continue
        self.assertEqual([r[0] for r in rows[1:4]], ["q01", "q02", "q03"])
        self.assertEqual({r[7] for r in rows}, {"Active"})
        self.assertEqual({r[5] for r in rows}, {Q.BUILD_SOURCE})
        self.assertEqual(sum(r[3] == "Yes" for r in rows), 15)
        self.assertEqual(json.loads((self.dir / "q" / "active.json").read_text())[0],
                         {"id": "p7", "prompt": rows[0][1]})
        st = Q.load_qstate(self.dir / "q")
        self.assertEqual(st["next_q"], 25)
        self.assertEqual(st["changes"][0]["kind"], "build")
        self.assertTrue((self.dir / "q" / "trina-ax-README.md").exists())

    def test_bad_list_writes_nothing(self):
        sheet = Sheet()
        with self.assertRaises(Q.QuestionsError):
            self.q(sheet, Claude({"questions": good_items(core=10)})).build()
        self.assertEqual(sheet.writes(), [])
        self.assertFalse((self.dir / "q" / "state.json").exists())

    def test_existing_questions_are_never_rebuilt(self):
        sheet, claude = Sheet(ACTIVE), Claude({"questions": good_items()})
        with self.assertRaises(Q.QuestionsError):
            self.q(sheet, claude).build()
        self.assertEqual(claude.calls, [])
        self.assertEqual(sheet.writes(), [])

    def test_dry_run_writes_nothing(self):
        sheet = Sheet()
        self.q(sheet, Claude({"questions": good_items()})).build(dry=True)
        self.assertEqual(sheet.writes(), [])
        self.assertIn("dry run", self.out.getvalue())

    def test_readme_falls_back_to_the_cache(self):
        q = self.q(Sheet())
        q.readme_text()

        def down():
            raise RuntimeError("gh: offline")
        q.readme = down
        self.assertIn("whole team", q.readme_text())
        q.dir = self.dir / "empty"
        with self.assertRaises(Q.QuestionsError):
            q.readme_text()


class Refresh(Base):
    def swaps(self, *items):
        return {"swaps": [dict({"add_question": "", "add_group": "", "add_why": "", "retire_id": "", "reason": "signals"}, **i)
                          for i in items]}

    def test_when_due(self):
        qs = {"changes": [{"at": watch.iso(at(10)), "swaps": 0}]}
        self.assertEqual(Q.refresh_due({"signals": signals(20)}, {"changes": []}, at(24))[0], False)
        self.assertIn("7 of 8", Q.refresh_due({"signals": signals(7) + signals(5, used="x")}, qs, at(24))[1])
        self.assertIn("days", Q.refresh_due({"signals": signals(8)}, qs, at(16))[1])
        self.assertEqual(Q.refresh_due({"signals": signals(8)}, qs, at(17)), (True, ""))

    def test_swaps_append_retire_queue_a_card_and_use_signals(self):
        self.qstate()
        edited = [list(r) for r in ACTIVE]
        edited[3][1] = "slack bot answering from our company wiki"     # a person edited q03's text
        sheet = Sheet(edited)
        claude = Claude(self.swaps({"add_question": "team ai that knows our sales playbook", "add_group": "Use case",
                                    "add_why": "Sales leads ask for shared skills.", "retire_id": "q01"}))
        wstate = {"signals": signals(9), "history": {}}
        card = self.q(sheet, claude).refresh(wstate)
        self.assertIn("slack bot answering from our company wiki", claude.calls[0]["prompt"])
        self.assertEqual(sheet.rows()[-1][:8], ["q04", "team ai that knows our sales playbook", "Use case", "No",
                                                "Sales leads ask for shared skills.", Q.REFRESH_SOURCE, "2026-11-24", "Active"])
        self.assertEqual(sheet.rows()[1][7], "Retired")
        self.assertEqual(sheet.rows()[3][1], "slack bot answering from our company wiki")  # never overwritten
        self.assertEqual(card["title"], "Questions updated: +1 −1")
        self.assertEqual((card["kind"], card["link"]), ("update", watch.SHEET_URL + "#gid=77"))
        self.assertIn('Added q04: "team ai that knows our sales playbook"', "\n".join(card["lines"]))
        self.assertTrue(all(s["used"] for s in wstate["signals"]))
        st = Q.load_qstate(self.dir / "q")
        self.assertEqual((st["next_q"], st["changes"][-1]["added"], st["changes"][-1]["retired"]), (5, ["q04"], ["q01"]))
        self.assertEqual([p["id"] for p in json.loads((self.dir / "q" / "active.json").read_text())], ["p7", "q02", "q03", "q04"])

    def test_core_and_duplicates_are_refused_and_three_is_the_limit(self):
        self.qstate()
        sheet = Sheet(ACTIVE + [row("q04", "old retired question for teams", status="Retired")])
        claude = Claude(self.swaps({"retire_id": "q02"},                                     # core
                                   {"add_question": "Old retired question for teams?", "add_group": "Problem", "add_why": "w"},
                                   {"add_question": "is trina ax any good", "add_group": "Problem", "add_why": "w"},
                                   *[{"add_question": f"shared ai notes for {w} teams", "add_group": "Use case", "add_why": "w"}
                                     for w in ("legal", "design", "support", "finance")]))
        card = self.q(sheet, claude).refresh({"signals": signals(8), "history": {}})
        out = self.out.getvalue()
        self.assertIn("core questions are never retired", out)
        self.assertIn("same as", out)
        self.assertIn("names Trina AX", out)
        self.assertIn("over the limit", out)
        self.assertEqual(card["title"], "Questions updated: +3 −0")
        self.assertEqual(sheet.rows()[2][7], "Active")
        self.assertEqual(len(sheet.rows()), 8)

    def test_a_person_changed_the_status_meanwhile(self):
        self.qstate()
        sheet = Sheet(ACTIVE)
        claude = Claude(self.swaps({"retire_id": "q03"}))
        real = claude.answer

        def answer():
            sheet.values["Questions"][4][7] = "Proposed"   # someone edits q03 while Claude is thinking
            return real
        claude.answer = answer
        self.assertIsNone(self.q(sheet, claude).refresh({"signals": signals(8), "history": {}}))
        self.assertEqual(sheet.values["Questions"][4][7], "Proposed")
        self.assertEqual([c for c in sheet.writes() if c[0][-1] == "update"], [])

    def test_week_limit_counts_recent_changes(self):
        qs = {"changes": [{"at": watch.iso(at(10)), "swaps": 0}, {"at": watch.iso(at(12)), "swaps": 3}]}
        self.assertEqual((Q.recent_swaps(qs, at(18)), Q.recent_swaps(qs, at(19))), (3, 0))
        rows = [dict(zip(Q.HEADER, r), _row=i + 2) for i, r in enumerate(ACTIVE)]
        good, notes = Q.check_swaps(self.swaps({"retire_id": "q01"}, {"retire_id": "q03"})["swaps"], rows, 1)
        self.assertEqual((len(good), len(notes)), (1, 1))

    def test_no_swaps_marks_signals_and_writes_nothing(self):
        self.qstate()
        sheet = Sheet(ACTIVE)
        wstate = {"signals": signals(8), "history": {}}
        self.assertIsNone(self.q(sheet, Claude({"swaps": []})).refresh(wstate))
        self.assertEqual(sheet.writes(), [])
        self.assertTrue(all(s["used"] for s in wstate["signals"]))

    def test_not_due_spends_nothing_and_dry_run_writes_nothing(self):
        self.qstate()
        sheet, claude = Sheet(ACTIVE), Claude(self.swaps({"retire_id": "q01"}))
        self.assertIsNone(self.q(sheet, claude).refresh({"signals": signals(3)}))
        self.assertEqual((claude.calls, sheet.calls), ([], []))
        wstate = {"signals": signals(8), "history": {}}
        self.assertIsNone(self.q(sheet, claude).refresh(wstate, dry=True))
        self.assertEqual(sheet.writes(), [])
        self.assertFalse(any(s["used"] for s in wstate["signals"]))
        self.assertIn("retire q01", self.out.getvalue())

    def test_cli_refresh_queues_the_card_in_the_watch_state(self):
        self.qstate()
        self.wstate_file.parent.mkdir(parents=True)
        self.wstate_file.write_text(json.dumps({"signals": signals(8), "queue": []}))
        sheet = Sheet(ACTIVE)
        self.q(sheet, Claude(self.swaps({"retire_id": "q01"}))).refresh_cli()
        st = json.loads(self.wstate_file.read_text())
        self.assertEqual([c["title"] for c in st["queue"]], ["Questions updated: +0 −1"])
        self.assertTrue(all(s["used"] for s in st["signals"]))


class Source(Base):
    def test_file_source_is_prompts_json(self):
        self.assertEqual(Q.active_prompts(source="file"), [{"id": p["id"], "prompt": p["prompt"]} for p in OLD])

    def test_sheet_source_reads_active_rows_and_falls_back_to_the_cache(self):
        rows = ACTIVE + [row("q04", "a retired one for teams", status="Retired")]
        got = Q.active_prompts(gws=Sheet(rows), data_dir=self.dir / "q", source="sheet")
        self.assertEqual([p["id"] for p in got], ["p7", "q01", "q02", "q03"])
        with unittest.mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(Q.active_prompts(gws=Sheet(fail=True), data_dir=self.dir / "q", source="sheet"), got)
            no_active = [row("q01", "x y z question", status="Retired")]
            self.assertEqual(Q.active_prompts(gws=Sheet(no_active), data_dir=self.dir / "q", source="sheet"), got)
        with self.assertRaises(RuntimeError):
            Q.active_prompts(gws=Sheet(fail=True), data_dir=self.dir / "nothing", source="sheet")

    def test_ai_mentions_unchanged_with_file(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
        import ai_mentions  # noqa: PLC0415
        file_cfg = self.dir / "watch-file.json"
        file_cfg.write_text(json.dumps({"questions_source": "file"}))
        with unittest.mock.patch.object(ai_mentions, "WATCH_CONFIG", file_cfg):
            self.assertEqual(ai_mentions.load_prompts(), OLD)
        cfg = self.dir / "watch.json"
        cfg.write_text(json.dumps({"questions_source": "sheet"}))
        with unittest.mock.patch.object(ai_mentions, "WATCH_CONFIG", cfg), \
                unittest.mock.patch.object(Q, "active_prompts", return_value=[{"id": "q01", "prompt": "x"}]) as ap:
            self.assertEqual(ai_mentions.load_prompts(), [{"id": "q01", "prompt": "x"}])
            ap.assert_called_once_with(source="sheet")


if __name__ == "__main__":
    unittest.main()
