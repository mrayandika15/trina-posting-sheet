"""Search questions for the AI watch and the Monday Claude check, written and kept up to date by an agent.

  python3 -m automation.questions build [--dry-run]     (once: 25 questions from the brief and README into the Questions tab)
  python3 -m automation.questions refresh [--dry-run]   (swap up to 3 questions when the watcher has seen enough new phrasing)
  python3 -m automation.questions show                  (the active list and when the next refresh may run)

Sources are ours only: config/brief.md, the trina-ax README and phrasing the watcher saw (Google related searches,
ChatGPT's own search queries, titles of community threads judged to fit). Never the agency's sheets.

The Questions tab belongs to people as much as to the agent. People may edit Question, Status, Core and Notes. The agent
only appends new rows and sets Status=Retired on rows it retires, and only while that row's Status is still Active.
An edited Question is that ID's question from then on.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from automation import state as atomic
from automation import watch
from automation.notify import SHEET_ID, SHEET_URL, _one_line
from automation.policy import ROOT

CFG = watch.CFG
TAB = CFG.get("questions_tab", "Questions")
DATA = ROOT / "app" / "data" / "questions"
PROMPTS_FILE = ROOT / "config" / "prompts.json"   # the old list: only used to keep old ids and as source "file"
BRIEF_FILE = ROOT / "config" / "brief.md"

HEADER = ["ID", "Question", "Group", "Core", "Why", "Source", "Added", "Status", "Notes"]
GROUPS = ["Looking for a tool", "Comparing alternatives", "Use case", "Problem"]
STATUSES = ["Active", "Proposed", "Retired"]
CORE_VALUES = ["Yes", "No"]
TOTAL, CORE_COUNT, MIN_PER_GROUP = 25, 15, 3
WHY_MAX, QUESTION_MIN, QUESTION_MAX = 140, 12, 150
BUILD_SOURCE = "agent: brief + README"
REFRESH_SOURCE = "agent: watcher signals"
SIGNALS_SHOWN = 60
NOT_ENGLISH = re.compile(r"[^\x00-\x7F‘’“”–—]")
STOP = {"a", "an", "the", "for", "to", "of", "in", "on", "and", "or", "with", "my", "our", "your", "we", "i", "is",
        "are", "what", "which", "how", "best", "do", "does", "can", "that", "their", "its", "it", "any", "there"}

Gws = Callable[..., dict]
Claude = Callable[[str, str, dict], dict]


class QuestionsError(RuntimeError):
    """A list that must not be written, or a tab that cannot be used. The message says what to fix."""


# ---------------------------------------------------------------- text checks

def norm(text: str) -> str:
    return watch.norm_title(text or "")


def _words(text: str) -> frozenset:
    return frozenset(w for w in norm(text).split() if w not in STOP)


def near(a: str, b: str) -> bool:
    """Same normalized text, or the same content words give or take a little (Jaccard >= 0.8)."""
    if norm(a) == norm(b):
        return True
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= 0.8


def problems(q: dict) -> list:
    """What is wrong with one {question, group, why} (empty when fine)."""
    out, text, why = [], (q.get("question") or "").strip(), (q.get("why") or "").strip()
    if not QUESTION_MIN <= len(text) <= QUESTION_MAX or len(text.split()) < 3:
        out.append(f"question must be {QUESTION_MIN}-{QUESTION_MAX} characters and 3+ words")
    if watch.TRINA.search(text):
        out.append("question names Trina AX")
    if NOT_ENGLISH.search(text) or NOT_ENGLISH.search(why):
        out.append("not plain English")
    if q.get("group") not in GROUPS:
        out.append(f"unknown group {q.get('group')!r}")
    if not why or len(why) > WHY_MAX:
        out.append(f"why must be 1-{WHY_MAX} characters")
    return out


def validate_build(items: list) -> list:
    """The model's 25 questions, cleaned, or QuestionsError listing every problem. Nothing bad gets written."""
    errs, clean = [], []
    if len(items) != TOTAL:
        errs.append(f"{len(items)} questions, need exactly {TOTAL}")
    for i, q in enumerate(items, 1):
        q = {"question": " ".join(str(q.get("question") or "").split()), "group": q.get("group"),
             "why": " ".join(str(q.get("why") or "").split()), "core": q.get("core") is True}
        errs += [f"#{i} \"{_one_line(q['question'], 60)}\": {p}" for p in problems(q)]
        for j, other in enumerate(clean, 1):
            if near(q["question"], other["question"]):
                errs.append(f"#{i} duplicates #{j}: \"{_one_line(q['question'], 60)}\"")
        clean.append(q)
    core = sum(q["core"] for q in clean)
    if core != CORE_COUNT:
        errs.append(f"{core} core questions, need exactly {CORE_COUNT}")
    for g in GROUPS:
        n = sum(q["group"] == g for q in clean)
        if n < MIN_PER_GROUP:
            errs.append(f"only {n} in group \"{g}\", need at least {MIN_PER_GROUP}")
    if errs:
        raise QuestionsError("the list was not written:\n  " + "\n  ".join(errs))
    return clean


def old_prompts() -> list:
    try:
        return json.loads(PROMPTS_FILE.read_text())
    except (OSError, ValueError):
        return []


# ---------------------------------------------------------------- the sheet tab

def body_requests(sid: int) -> list:
    """Rows 2-500 pre-formatted like the Actions tab, so OVERWRITE appends land in styled rows (not the header style)."""
    rows = {"sheetId": sid, "startRowIndex": 1}
    reqs = [{"repeatCell": {"range": rows,
                            "cell": {"userEnteredFormat": {"backgroundColor": {"red": 1, "green": 1, "blue": 1},
                                                           "verticalAlignment": "TOP", "wrapStrategy": "CLIP",
                                                           "borders": {"top": watch.LINE, "bottom": watch.LINE},
                                                           "textFormat": {"fontFamily": "Inter", "fontSize": 10, "bold": False,
                                                                          "foregroundColor": {"red": 0, "green": 0, "blue": 0}}}},
                            "fields": "userEnteredFormat(backgroundColor,verticalAlignment,wrapStrategy,borders,textFormat)"}}]
    for col, values in ((HEADER.index("Status"), STATUSES), (HEADER.index("Core"), CORE_VALUES)):
        reqs.append({"setDataValidation": {"range": {**rows, "startColumnIndex": col, "endColumnIndex": col + 1},
                                           "rule": {"condition": {"type": "ONE_OF_LIST",
                                                                  "values": [{"userEnteredValue": v} for v in values]},
                                                    "strict": True, "showCustomUi": True}}})
    for col in (HEADER.index("Question"), HEADER.index("Why")):
        reqs.append({"repeatCell": {"range": {**rows, "startColumnIndex": col, "endColumnIndex": col + 1},
                                    "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP"}}, "fields": "userEnteredFormat.wrapStrategy"}})
    return reqs


def tab_requests(sid: int, index: int) -> list:
    """The Questions tab, styled like Actions / Content Plan: dark Inter header, hairlines, dropdowns, Status colours."""
    widths = [60, 420, 170, 60, 360, 180, 95, 90, 240]
    dark = {"red": 0.06666667, "green": 0.06666667, "blue": 0.078431375}
    status_col = HEADER.index("Status")
    colours = {"Active": ({"red": .90588236, "green": .96862745, "blue": .93333334}, {"red": .07058824, "green": .6313726, "blue": .3137255}),
               "Proposed": ({"red": .99607843, "green": .9529412, "blue": .8862745}, {"red": .7058824, "green": .3254902, "blue": .03529412}),
               "Retired": ({"red": .9529412, "green": .95686275, "blue": .9647059}, {"red": .5411765, "green": .56078434, "blue": .59607846})}
    reqs = [
        {"addSheet": {"properties": {"sheetId": sid, "title": TAB, "index": index,
                                     "gridProperties": {"rowCount": 500, "columnCount": len(HEADER), "frozenRowCount": 1,
                                                        "hideGridlines": True}}}},
        {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"backgroundColor": dark, "verticalAlignment": "MIDDLE",
                                                       "borders": {"bottom": watch.LINE},
                                                       "textFormat": {"bold": True, "fontFamily": "Inter", "fontSize": 10,
                                                                      "foregroundColor": {"red": 1, "green": 1, "blue": 1}}}},
                        "fields": "userEnteredFormat(backgroundColor,verticalAlignment,borders,textFormat)"}},
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
                                       "properties": {"pixelSize": 34}, "fields": "pixelSize"}},
    ] + body_requests(sid)
    reqs += [{"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                                            "properties": {"pixelSize": w}, "fields": "pixelSize"}} for i, w in enumerate(widths)]
    for i, (value, (bg, fg)) in enumerate(colours.items()):
        reqs.append({"addConditionalFormatRule": {"index": i, "rule": {
            "ranges": [{"sheetId": sid, "startRowIndex": 1, "startColumnIndex": status_col, "endColumnIndex": status_col + 1}],
            "booleanRule": {"condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": value}]},
                            "format": {"backgroundColor": bg, "textFormat": {"foregroundColor": fg, "bold": True}}}}}})
    return reqs


# ---------------------------------------------------------------- the agent

BUILD_SCHEMA = {
    "type": "object",
    "properties": {"questions": {"type": "array", "items": {"type": "object", "properties": {
        "question": {"type": "string", "maxLength": QUESTION_MAX}, "group": {"type": "string", "enum": GROUPS},
        "why": {"type": "string", "maxLength": WHY_MAX}, "core": {"type": "boolean"}},
        "required": ["question", "group", "why", "core"]}}},
    "required": ["questions"],
}

REFRESH_SCHEMA = {
    "type": "object",
    "properties": {"swaps": {"type": "array", "items": {"type": "object", "properties": {
        "add_question": {"type": "string", "maxLength": QUESTION_MAX},
        "add_group": {"type": "string", "enum": GROUPS + [""]},
        "add_why": {"type": "string", "maxLength": WHY_MAX},
        "retire_id": {"type": "string"},
        "reason": {"type": "string", "maxLength": 200}},
        "required": ["add_question", "add_group", "add_why", "retire_id", "reason"]}}},
    "required": ["swaps"],
}

RULES = (
    "Rules:\n"
    "- Real buyer language: what a team lead, ops manager, IT person or founder would actually type into Google or ask "
    "ChatGPT when they have the problem Trina AX solves. Plain words, the way people type; no marketing phrasing.\n"
    "- Never name Trina AX in a question. Naming competitors the way people search is fine (\"open webui alternative for "
    "a team\").\n"
    "- No brand-new claims about Trina AX: a question must fit what the FACTS say it does, and `why` may only use those facts.\n"
    "- No duplicates or near-duplicates (the same question in other words).\n"
    f"- Groups: {', '.join(GROUPS)}.\n"
    f"- English only. A question is {QUESTION_MIN}-{QUESTION_MAX} characters. `why` is at most {WHY_MAX} characters: who "
    "asks it and which fact makes it matter.\n"
)


def build_system() -> str:
    return ("You write the search questions the Trina AX team tracks to see whether Google and AI assistants mention "
            "Trina AX. Each question is asked as-is to Google, ChatGPT, Gemini and Claude.\n\n" + RULES +
            f"- Write exactly {TOTAL} questions with a real mix of all four groups (at least {MIN_PER_GROUP + 1} each).\n"
            f"- Mark exactly {CORE_COUNT} as core=true: the questions closest to what Trina AX is for.")


def refresh_system() -> str:
    return ("You maintain the search questions the Trina AX team tracks to see whether Google and AI assistants mention "
            "Trina AX. You see the active list and phrasing the watcher recently saw people use.\n\n" + RULES +
            "- Propose at most 3 swaps, and only good ones; an empty list is a fine answer.\n"
            "- A swap may add a question people really ask (taken from or close to the SIGNALS), retire a non-core "
            "question that keeps producing nothing new, or both. Never retire a core question.\n"
            "- For no add, leave add_question, add_group and add_why empty. For no retire, leave retire_id empty.\n"
            "- reason: at most 200 characters, which signals or numbers support the swap.")


# ---------------------------------------------------------------- outside world

def gh_readme() -> str:
    r = subprocess.run(["gh", "api", "repos/trina-app/trina-ax/readme", "--jq", ".content"],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"gh api failed: {(r.stderr or r.stdout).strip()[-200:]}")
    return base64.b64decode(r.stdout).decode("utf-8")


class Questions:
    def __init__(self, gws: Gws = watch.gws_call, claude: Claude = None, now: Callable[[], dt.datetime] = None,
                 data_dir: Path = None, watch_state: Path = None, readme: Callable[[], str] = gh_readme, out=None):
        self.gws = gws
        self.claude = claude or (lambda s, p, sc: watch.claude_json(s, p, sc, timeout=600))
        self._now = now or (lambda: dt.datetime.now(watch.KST))
        self.dir = Path(data_dir or DATA)
        self.watch_state = Path(watch_state or watch.STATE_FILE)
        self.readme = readme
        self.out = out or sys.stdout
        self.gid = None

    def now(self) -> dt.datetime:
        return self._now().astimezone(watch.KST)

    def say(self, line: str = "") -> None:
        print(line, file=self.out)

    # ---- local files

    def load_qstate(self) -> dict:
        return load_qstate(self.dir)

    def save_qstate(self, qs: dict) -> None:
        atomic._write(self.dir / "state.json", qs)

    def readme_text(self) -> str:
        """The trina-ax README (fresh from GitHub, else the cached copy), without HTML tags."""
        cache = self.dir / "trina-ax-README.md"
        try:
            text = self.readme()
            self.dir.mkdir(parents=True, exist_ok=True)
            cache.write_text(text)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
            if not cache.exists():
                raise QuestionsError(f"cannot read the trina-ax README and there is no cached copy: {e}") from None
            text = cache.read_text()
        return re.sub(r"<[^>]+>", "", text)[:14000]

    def facts(self) -> str:
        return f"# FACTS: BRIEF\n{BRIEF_FILE.read_text()}\n\n# FACTS: TRINA AX README\n{self.readme_text()}"

    def tab_url(self) -> str:
        return f"{SHEET_URL}#gid={self.gid}" if self.gid is not None else SHEET_URL

    # ---- the tab

    def meta(self) -> list:
        meta = self.gws("sheets", "spreadsheets", "get",
                        params={"spreadsheetId": SHEET_ID, "fields": "sheets(properties(sheetId,title,index))"})
        return [s["properties"] for s in meta.get("sheets", [])]

    def read_tab(self) -> Optional[list]:
        """Rows of the Questions tab as dicts (with `_row`, the 1-based sheet row), or None if the tab does not exist."""
        tab = next((s for s in self.meta() if s["title"] == TAB), None)
        if tab is None:
            return None
        self.gid = tab["sheetId"]
        values = self.gws("sheets", "spreadsheets", "values", "get",
                          params={"spreadsheetId": SHEET_ID, "range": f"'{TAB}'!A:I"}).get("values", [])
        rows = []
        for n, raw in enumerate(values[1:], start=2):
            row = dict(zip(HEADER, [str(c).strip() for c in raw] + [""] * (len(HEADER) - len(raw))))
            if row["ID"]:
                rows.append({**row, "_row": n})
        return rows

    def ensure_tab(self) -> None:
        sheets = self.meta()
        hit = next((s for s in sheets if s["title"] == TAB), None)
        if hit:
            self.gid = hit["sheetId"]
            return
        sid = max(s["sheetId"] for s in sheets) + 1 if sheets else 1
        self.gws("sheets", "spreadsheets", "batchUpdate", params={"spreadsheetId": SHEET_ID},
                 body={"requests": tab_requests(sid, len(sheets))})
        self.gws("sheets", "spreadsheets", "values", "update",
                 params={"spreadsheetId": SHEET_ID, "range": f"'{TAB}'!A1:I1", "valueInputOption": "RAW"},
                 body={"values": [HEADER]})
        self.gid = sid

    def append_rows(self, rows: list) -> None:
        self.gws("sheets", "spreadsheets", "values", "append",
                 # OVERWRITE fills the next empty pre-formatted rows; INSERT_ROWS would copy the header style into row 2
                 params={"spreadsheetId": SHEET_ID, "range": f"'{TAB}'!A:I", "valueInputOption": "RAW",
                         "insertDataOption": "OVERWRITE"},
                 body={"values": rows})

    def set_retired(self, row: int) -> None:
        col = chr(ord("A") + HEADER.index("Status"))
        self.gws("sheets", "spreadsheets", "values", "update",
                 params={"spreadsheetId": SHEET_ID, "range": f"'{TAB}'!{col}{row}", "valueInputOption": "RAW"},
                 body={"values": [["Retired"]]})

    def cache_active(self, rows: list) -> list:
        active = active_from(rows)
        if active:
            atomic._write(self.dir / "active.json", active)
        return active

    # ---- build

    def build(self, dry: bool = False) -> int:
        signals = [s for s in load_signals(self.watch_state) if not s.get("used")][-SIGNALS_SHOWN:]
        prompt = (self.facts() + "\n\n# SIGNALS (phrasing the watcher saw people use; may be empty)\n"
                  + json.dumps([s["text"] for s in signals], ensure_ascii=False, indent=1)
                  + f"\n\nWrite the {TOTAL} questions.")
        if not dry:  # check the tab before spending a Claude call
            rows = self.read_tab()
            if rows:
                raise QuestionsError(f"the {TAB} tab already has {len(rows)} questions; use `refresh`, or clear the tab "
                                     "by hand to build from scratch")
        items = validate_build(self.claude(build_system(), prompt, BUILD_SCHEMA).get("questions") or [])
        qs = self.load_qstate()
        ids, olds, n = [], {norm(p["prompt"]): p["id"] for p in old_prompts()}, qs["next_q"]
        for q in items:
            old = olds.get(norm(q["question"]))
            if old:
                ids.append(old)
            else:
                ids.append(f"q{n:02d}")
                n += 1
        day = self.now().date().isoformat()
        rows = [[i, q["question"], q["group"], "Yes" if q["core"] else "No", q["why"], BUILD_SOURCE, day, "Active", ""]
                for i, q in zip(ids, items)]
        for r in rows:
            self.say(f"{r[0]:<4} {r[3]:<3} {r[2]:<22} {r[1]}")
        reused = [i for i in ids if not i.startswith("q")]
        self.say(f"{len(rows)} questions, {sum(q['core'] for q in items)} core"
                 + (f", old ids kept: {', '.join(reused)}" if reused else ", no old ids matched"))
        if dry:
            self.say("dry run: nothing written")
            return 0
        self.ensure_tab()
        self.append_rows(rows)
        qs["next_q"] = n
        qs["changes"].append({"at": watch.iso(self.now()), "kind": "build", "added": ids, "retired": [], "swaps": 0})
        self.save_qstate(qs)
        self.cache_active([dict(zip(HEADER, r)) for r in rows])
        self.say(f"wrote {len(rows)} rows to the {TAB} tab: {self.tab_url()}")
        return 0

    # ---- refresh

    def refresh(self, wstate: dict, dry: bool = False) -> Optional[dict]:
        """Swap up to 3 questions. Changes `wstate` (marks the signals it showed as used) and returns the update card
        to queue, or None when nothing changed. The caller saves `wstate` and queues the card."""
        t = self.now()
        qs = self.load_qstate()
        due, why = refresh_due(wstate, qs, t)
        if not due:
            self.say(f"refresh not due: {why}")
            return None
        budget = min(3, CFG["questions_max_changes"] - recent_swaps(qs, t))
        if budget <= 0:
            self.say(f"refresh not due: already {CFG['questions_max_changes']} changes in the last 7 days")
            return None
        rows = self.read_tab()
        if not rows:
            raise QuestionsError(f"the {TAB} tab has no questions yet; run `build` first")
        active = [r for r in rows if r["Status"] == "Active" and r["Question"]]
        signals = [s for s in wstate.get("signals", []) if not s.get("used")][-SIGNALS_SHOWN:]
        stats = question_stats(wstate, active)
        prompt = (self.facts() + "\n\n# ACTIVE QUESTIONS\n" + json.dumps(stats, ensure_ascii=False, indent=1)
                  + "\n\n# SIGNALS (new phrasing the watcher saw; kind = where it came from)\n"
                  + json.dumps([{"text": s["text"], "kind": s["kind"]} for s in signals], ensure_ascii=False, indent=1)
                  + f"\n\nPropose at most {budget} swaps.")
        out = self.claude(refresh_system(), prompt, REFRESH_SCHEMA)
        swaps, notes = check_swaps(out.get("swaps") or [], rows, budget)
        for note in notes:
            self.say(f"dropped: {note}")
        for s in swaps:
            self.say(("+ " + f"[{s['add']['group']}] {s['add']['question']}" if s.get("add") else "")
                     + (f"  - retire {s['retire']['ID']} \"{s['retire']['Question']}\"" if s.get("retire") else "")
                     + f"  ({s['reason']})")
        if dry:
            self.say(f"dry run: {len(swaps)} swap(s) proposed, nothing written")
            return None
        if not swaps:
            mark_used(signals, t)
            self.say("no swaps; signals marked used")
            return None
        # a person may have changed a Status while Claude was thinking: only retire rows that are still Active
        now_rows = {r["ID"]: r for r in self.read_tab() or []}
        n = max([qs["next_q"]] + [int(i[1:]) + 1 for i in now_rows if re.match(r"^q\d+$", i)])
        added, retired, new_rows, applied = [], [], [], 0
        day = t.date().isoformat()
        for s in swaps:
            r = s.get("retire") and now_rows.get(s["retire"]["ID"])
            still = bool(r and r["Status"] == "Active" and r["Core"] != "Yes")
            if s.get("retire") and not still:
                self.say(f"dropped: retire {s['retire']['ID']}: a person changed it meanwhile")
                if not s.get("add"):
                    continue
            applied += 1
            if s.get("add"):
                qid = f"q{n:02d}"
                n += 1
                new_rows.append([qid, s["add"]["question"], s["add"]["group"], "No", s["add"]["why"], REFRESH_SOURCE, day,
                                 "Active", ""])
                added.append({"id": qid, "question": s["add"]["question"], "group": s["add"]["group"], "reason": s["reason"]})
            if still:
                retired.append({"id": r["ID"], "question": r["Question"], "row": r["_row"], "reason": s["reason"]})
        if not applied:
            mark_used(signals, t)
            return None
        if new_rows:
            self.append_rows(new_rows)
        for r in retired:
            self.set_retired(r["row"])
        qs["next_q"] = n
        qs["changes"].append({"at": watch.iso(t), "kind": "refresh", "added": [a["id"] for a in added],
                              "retired": [r["id"] for r in retired], "swaps": applied})
        self.save_qstate(qs)
        mark_used(signals, t)
        self.cache_active(self.read_tab() or [])
        return update_card(added, retired, self.tab_url(), t)

    def refresh_cli(self, dry: bool = False) -> int:
        with watch.run_lock(self.watch_state) as mine:
            if not mine:
                self.say("a watcher look is running; try again in a few minutes")
                return 0
            wstate = watch.load_state(self.watch_state)
            card = self.refresh(wstate, dry=dry)
            if dry:
                return 0
            if card:
                wstate["queue"].append(card)
                self.say(f"queued update card: {card['title']}")
            atomic._write(self.watch_state, wstate)
        return 0

    # ---- show

    def show(self) -> int:
        try:
            rows = self.read_tab()
            where = f"{TAB} tab"
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            rows, where = None, f"cached copy (tab unreadable: {_one_line(str(e), 100)})"
            cached = read_cache(self.dir)
            if cached:
                rows = [{"ID": p["id"], "Question": p["prompt"], "Status": "Active", "Core": "", "Group": ""} for p in cached]
        if rows is None:
            self.say(f"no {TAB} tab yet; run `python3 -m automation.questions build`")
        else:
            active = [r for r in rows if r["Status"] == "Active"]
            self.say(f"{len(active)} active of {len(rows)} questions ({where}); "
                     f"questions_source is \"{CFG.get('questions_source', 'file')}\"")
            for r in rows:
                self.say(f"  {r['ID']:<4} {r['Status']:<8} {'core' if r['Core'] == 'Yes' else '    '} "
                         f"{r['Group']:<22} {r['Question']}")
        wstate = watch.load_state(self.watch_state)
        qs = self.load_qstate()
        unused = sum(1 for s in wstate.get("signals", []) if not s.get("used"))
        last = last_change(qs)
        due, why = refresh_due(wstate, qs, self.now())
        self.say(f"signals      {unused} new unused (of {len(wstate.get('signals', []))} kept); refresh needs "
                 f"{CFG['questions_refresh_min_signals']}")
        self.say(f"last change  {watch.iso(last) if last else 'never'}; refresh needs {CFG['questions_refresh_min_days']} days")
        self.say(f"refresh      {'due' if due else 'not due: ' + why}")
        return 0


# ---------------------------------------------------------------- shared helpers (the watcher uses these too)

def load_qstate(data_dir: Path = None) -> dict:
    p = Path(data_dir or DATA) / "state.json"
    try:
        data = json.loads(p.read_text())
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        raise RuntimeError(f"{p} is unreadable. Fix or remove it, then run again.") from None
    return {"next_q": 1, "changes": [], **data}


def load_signals(watch_state: Path) -> list:
    try:
        return json.loads(Path(watch_state).read_text()).get("signals") or []
    except (OSError, ValueError):
        return []


def mark_used(signals: list, t: dt.datetime) -> None:
    for s in signals:
        s["used"] = watch.iso(t)


def last_change(qs: dict) -> Optional[dt.datetime]:
    return max((watch.parse(c["at"]) for c in qs.get("changes", [])), default=None)


def recent_swaps(qs: dict, t: dt.datetime) -> int:
    week = t - dt.timedelta(days=7)
    return sum(c.get("swaps", 0) for c in qs.get("changes", []) if watch.parse(c["at"]) > week)


def refresh_due(wstate: dict, qs: dict, t: dt.datetime) -> tuple:
    """(due, why not). Needs a built list, N new unused signals and D days since the last change (config/watch.json)."""
    last = last_change(qs)
    if last is None:
        return False, "no questions built yet"
    unused = sum(1 for s in wstate.get("signals", []) if not s.get("used"))
    if unused < CFG["questions_refresh_min_signals"]:
        return False, f"{unused} of {CFG['questions_refresh_min_signals']} new signals"
    if t - last < dt.timedelta(days=CFG["questions_refresh_min_days"]):
        return False, f"last change {(t - last).days} of {CFG['questions_refresh_min_days']} days ago"
    return True, ""


def question_stats(wstate: dict, active: list) -> list:
    """What each active question has produced, so the model can tell which ones keep producing nothing new."""
    out = []
    for r in active:
        hist = {e: [o for o in wstate.get("history", {}).get(f"{r['ID']}|{e}", []) if not o.get("error")]
                for e in watch.ENGINES}
        out.append({"id": r["ID"], "question": r["Question"], "group": r["Group"], "core": r["Core"] == "Yes",
                    "signals_from_it": sum(1 for s in wstate.get("signals", []) if s.get("pid") == r["ID"]),
                    "google_checks": len(hist["google"]),
                    "ai_answers": sum(len(hist[e]) for e in watch.AI_ENGINES),
                    "trina_seen": any(o.get("mentioned") or o.get("rank") for h in hist.values() for o in h)})
    return out


def check_swaps(swaps: list, rows: list, budget: int) -> tuple:
    """(valid swaps, notes on dropped ones). Core questions are never retired; adds must be new and well formed."""
    by_id = {r["ID"]: r for r in rows}
    taken = [r["Question"] for r in rows]
    good, notes, retiring = [], [], set()
    for s in swaps:
        add = {"question": " ".join(str(s.get("add_question") or "").split()), "group": s.get("add_group") or "",
               "why": " ".join(str(s.get("add_why") or "").split())}
        rid = (s.get("retire_id") or "").strip()
        reason = _one_line(s.get("reason"), 200)
        item = {"reason": reason}
        if add["question"]:
            bad = problems(add)
            dup = next((q for q in taken if near(add["question"], q)), None)
            if bad or dup:
                notes.append(f"add \"{_one_line(add['question'], 70)}\": " + ("; ".join(bad) if bad else f"same as \"{dup}\""))
                continue
            item["add"] = add
        if rid:
            r = by_id.get(rid)
            if not r or r["Status"] != "Active":
                notes.append(f"retire {rid}: not an active question")
                continue
            if r["Core"] == "Yes":
                notes.append(f"retire {rid}: core questions are never retired automatically")
                continue
            if rid in retiring:
                notes.append(f"retire {rid}: already retiring it")
                continue
            item["retire"] = r
        if "add" not in item and "retire" not in item:
            continue
        if len(good) >= budget:
            notes.append(f"over the limit of {CFG['questions_max_changes']} changes per 7 days")
            break
        if "add" in item:
            taken.append(item["add"]["question"])
        if "retire" in item:
            retiring.add(rid)
        good.append(item)
    return good, notes


def update_card(added: list, retired: list, link: str, t: dt.datetime) -> dict:
    lines = [f"Added {a['id']}: \"{_one_line(a['question'], 140)}\" ({a['group']}). {_one_line(a['reason'], 120)}" for a in added]
    lines += [f"Retired {r['id']}: \"{_one_line(r['question'], 140)}\". {_one_line(r['reason'], 120)}" for r in retired]
    lines.append("Edit Question, Status, Core or Notes in the Questions tab to change or undo it.")
    return watch._card(f"questions:{watch.short_hash([a['id'] for a in added], [r['id'] for r in retired], watch.iso(t))}",
                       "update", "questions", t, f"Questions updated: +{len(added)} −{len(retired)}", lines, link)


def active_from(rows: list) -> list:
    return [{"id": r["ID"], "prompt": r["Question"]} for r in rows if r.get("Status") == "Active" and r.get("Question")]


def read_cache(data_dir: Path = None) -> list:
    try:
        data = json.loads((Path(data_dir or DATA) / "active.json").read_text())
        return [p for p in data if p.get("id") and p.get("prompt")] if isinstance(data, list) else []
    except (OSError, ValueError, AttributeError):
        return []


def active_prompts(gws: Gws = None, data_dir: Path = None, source: str = None) -> list:
    """[{id, prompt}] the watcher and the Monday Claude check ask. "file": config/prompts.json. "sheet": the Active rows
    of the Questions tab, else the last good copy in app/data/questions/active.json. Never an empty list."""
    source = source or CFG.get("questions_source", "file")
    if source != "sheet":
        return [{"id": p["id"], "prompt": p["prompt"]} for p in old_prompts()]
    q = Questions(gws=gws or watch.gws_call, data_dir=data_dir)
    try:
        active = q.cache_active(q.read_tab() or [])
        if active:
            return active
        why = f"the {TAB} tab has no Active questions"
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        why = f"the {TAB} tab is unreadable ({_one_line(str(e), 120)})"
    cached = read_cache(data_dir)
    if not cached:
        raise RuntimeError(f"{why} and there is no cached copy in {Path(data_dir or DATA) / 'active.json'}")
    print(f"questions: {why}; using the cached copy ({len(cached)} questions)", file=sys.stderr)
    return cached


# ---------------------------------------------------------------- CLI

def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m automation.questions", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write 25 questions from the brief and README into a new Questions tab")
    b.add_argument("--dry-run", action="store_true", help="ask Claude and print the list; write nothing")
    r = sub.add_parser("refresh", help="swap up to 3 questions when enough new signals came in")
    r.add_argument("--dry-run", action="store_true", help="print what would change; write, mark and queue nothing")
    sub.add_parser("show", help="the questions and when the next refresh may run")
    a = ap.parse_args(argv)
    q = Questions()
    try:
        if a.cmd == "build":
            return q.build(dry=a.dry_run)
        if a.cmd == "refresh":
            return q.refresh_cli(dry=a.dry_run)
        return q.show()
    except (RuntimeError, OSError, ValueError) as e:
        print(f"questions failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
