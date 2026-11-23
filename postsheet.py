#!/usr/bin/env python3
"""Draft launch posts with Claude and put them in a Google Sheet, ready to copy and paste.

The agent never posts anything. A person reviews each row, pastes it into the platform,
and marks it Posted.

  python3 postsheet.py generate [--start YYYY-MM-DD] [--only id,id] [--model NAME]
  python3 postsheet.py check
  python3 postsheet.py push [--sheet-id ID] [--title TITLE]
  python3 postsheet.py run   (generate + push)
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out" / "posts.json"
KST = dt.timezone(dt.timedelta(hours=9))

STATUSES = ["To review", "Approved", "Posted", "Skipped"]
HEADER = ["ID", "Day", "Date (KST)", "Time (KST)", "Platform", "Where to post", "Who posts",
          "Title (paste)", "Text (paste)", "Link", "Before posting", "Status", "Posted URL", "Notes"]

BANNED = [
    r"\bupvote", r"\bplease star\b", r"\bgame[- ]changer", r"\brevolution", r"\bsupercharg",
    r"\bseamless", r"\bcutting[- ]edge", r"\bunlock", r"share (one|a|your) (claude )?subscription",
    r"shared subscription",
]
DISCLOSURE = re.compile(r"(we built|i built|i'm on the team|i am on the team|our team built|we made|i work on|we're the team)", re.I)

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "parts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"label": {"type": "string"}, "text": {"type": "string"}},
                "required": ["label", "text"],
            },
        },
        "link": {"type": "string"},
        "before_posting": {"type": "string"},
    },
    "required": ["title", "parts", "link", "before_posting"],
}


# ---------- generate ----------

def load_context(readme: Path) -> str:
    brief = (ROOT / "config" / "brief.md").read_text()
    excerpt = ""
    if readme.exists():
        text = re.sub(r"<[^>]+>", "", readme.read_text())  # drop HTML image markup
        excerpt = text[:14000]
    return f"# BRIEF\n{brief}\n\n# README EXCERPT\n{excerpt}"


def x_len(s: str) -> int:
    return len(re.sub(r"https?://\S+", "x" * 23, s))


def lint(ch: dict, post: dict) -> list[str]:
    """Return problems a person should not have to catch by eye."""
    errs = []
    lim = ch.get("limits", {})
    title = post.get("title", "")
    parts = post.get("parts", [])
    if not parts:
        errs.append("no text parts")
    if lim.get("title") == 0 and title:
        errs.append("this channel takes no title")
    if lim.get("title") and len(title) > lim["title"]:
        errs.append(f"title is {len(title)} chars, limit {lim['title']}")
    for p in parts:
        n = x_len(p["text"]) if ch["format"] == "thread" else len(p["text"])
        if lim.get("part") and n > lim["part"]:
            errs.append(f"part '{p['label']}' is {n} chars, limit {lim['part']}")
    if ch.get("count") and len(parts) != ch["count"]:
        errs.append(f"expected {ch['count']} parts, got {len(parts)}")
    blob = " ".join([title] + [p["text"] for p in parts])
    for pat in BANNED:
        if re.search(pat, blob, re.I):
            errs.append(f"banned phrase: /{pat}/")
    if ch["platform"] == "Reddit" and not DISCLOSURE.search(blob):
        errs.append("Reddit post must say we built it")
    return errs


def ask_claude(system: str, prompt: str, model: str | None) -> dict:
    cmd = ["claude", "-p", prompt, "--system-prompt", system, "--tools", "",
           "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
           "--json-schema", json.dumps(SCHEMA)]
    if model:
        cmd += ["--model", model]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=ROOT)
    if r.returncode != 0:
        raise RuntimeError(f"claude exited {r.returncode}: {r.stderr[-500:]}")
    data = json.loads(r.stdout)
    if data.get("is_error") or not data.get("structured_output"):
        raise RuntimeError(f"claude returned no structured output: {str(data.get('result'))[:300]}")
    return data["structured_output"]


def draft(ch: dict, context: str, system: str, model: str | None) -> dict:
    task = (
        f"{context}\n\n# CHANNEL\nPlatform: {ch['platform']}\nWhere: {ch['where']}\n"
        f"Format: {ch['format']}\nLanguage: {ch.get('language', 'en')}\n"
        f"Limits: {json.dumps(ch.get('limits', {}))}\n"
        + (f"Number of parts: exactly {ch['count']}\n" if ch.get("count") else "")
        + f"Brief: {ch['brief']}\n\nWrite it now."
    )
    post = ask_claude(system, task, model)
    errs = lint(ch, post)
    if errs:  # one retry with the problems spelled out
        post = ask_claude(system, task + "\n\nYour previous draft had these problems, fix all of them:\n- "
                          + "\n- ".join(errs) + "\n\nPrevious draft:\n" + json.dumps(post, ensure_ascii=False), model)
        errs = lint(ch, post)
    post["lint"] = errs
    return post


def cmd_generate(a) -> None:
    channels = json.loads((ROOT / "config" / "channels.json").read_text())
    if a.only:
        keep = set(a.only.split(","))
        channels = [c for c in channels if c["id"] in keep]
    start = dt.date.fromisoformat(a.start) if a.start else (dt.datetime.now(KST).date() + dt.timedelta(days=1))
    context = load_context(Path(a.readme).expanduser())
    system = (ROOT / "agent" / "system.md").read_text()

    results = {}
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(draft, c, context, system, a.model): c for c in channels}
        for f in cf.as_completed(futs):
            c = futs[f]
            try:
                results[c["id"]] = f.result()
                flag = "ok" if not results[c["id"]]["lint"] else f"{len(results[c['id']]['lint'])} problem(s)"
                print(f"  {c['id']:<20} {flag}", file=sys.stderr)
            except Exception as e:  # keep the other channels
                print(f"  {c['id']:<20} FAILED: {e}", file=sys.stderr)

    posts = []
    for c in channels:
        if c["id"] not in results:
            continue
        p = results[c["id"]]
        posts.append({"channel": c, "date": (start + dt.timedelta(days=c["day"])).isoformat(), **p})
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"start": start.isoformat(), "posts": posts}, ensure_ascii=False, indent=2))
    print(f"wrote {len(posts)}/{len(channels)} channels to {OUT}", file=sys.stderr)


def cmd_check(a) -> None:
    data = json.loads(OUT.read_text())
    bad = 0
    for p in data["posts"]:
        errs = lint(p["channel"], p)
        bad += bool(errs)
        print(f"{p['channel']['id']:<20} {'ok' if not errs else '; '.join(errs)}")
    sys.exit(1 if bad else 0)


# ---------- sheet ----------

def gws(*args: str, body: dict | None = None, params: dict | None = None) -> dict:
    env = dict(os.environ)
    env.setdefault("GOOGLE_WORKSPACE_CLI_CONFIG_DIR", str(Path("~/.config/gws-claude-dralaseo").expanduser()))
    env.setdefault("GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND", "file")
    cmd = ["gws", *args]
    if params is not None:
        cmd += ["--params", json.dumps(params)]
    if body is not None:
        cmd += ["--json", json.dumps(body, ensure_ascii=False)]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"gws {' '.join(args)} failed: {(r.stderr or r.stdout)[-600:]}")
    out = r.stdout[r.stdout.find("{"):] if "{" in r.stdout else "{}"
    return json.loads(out)


def rows(data: dict) -> list[list[str]]:
    out = []
    for p in data["posts"]:
        c = p["channel"]
        check = p.get("before_posting", "")
        if p.get("lint"):
            check = "FIX FIRST: " + "; ".join(p["lint"]) + (" | " + check if check else "")
        many = len(p["parts"]) > 1
        for i, part in enumerate(p["parts"], 1):
            out.append([
                f"{c['id']}{'.' + str(i) if many else ''}", str(c["day"]), p["date"], c["time_kst"],
                c["platform"], c["where"], c["who"],
                part["label"] if c["format"] == "replies" else ("" if c["format"] == "thread" or i > 1 else p["title"]),
                part["text"], p["link"] if i == len(p["parts"]) else "",
                check if i == 1 else "", "To review", "", "" if c["format"] != "replies" else "Reply when this question comes up",
            ])
    return out


HOWTO = [
    ["How to use this sheet"],
    ["1. Read your rows (filter 'Who posts'). Change Status to Approved, or write what to change in Notes."],
    ["2. On the day and time in the row, copy 'Title (paste)' and 'Text (paste)' into the platform yourself."],
    ["3. Paste the Posted URL and set Status to Posted."],
    ["Rows starting with 'FIX FIRST' failed an automatic check. Fix the text before posting."],
    ["Rules: post from your own real account, say you're on the team, never ask for upvotes, never use a second account."],
    ["Threads/X parts (e.g. x-thread.2) go in order as replies to the first part."],
    ["Hacker News replies are a kit: use the one that matches a question, edit it to fit, never paste all of them."],
]


def cmd_push(a) -> None:
    data = json.loads(OUT.read_text())
    new = rows(data)
    if a.sheet_id:  # add only rows whose ID is not there yet, keep people's edits
        sid = a.sheet_id
        have = gws("sheets", "spreadsheets", "values", "get", params={"spreadsheetId": sid, "range": "Posts!A:A"})
        ids = {r[0] for r in have.get("values", []) if r}
        new = [r for r in new if r[0] not in ids]
        if new:
            gws("sheets", "spreadsheets", "values", "append",
                params={"spreadsheetId": sid, "range": "Posts!A1", "valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                body={"values": new})
        print(f"added {len(new)} new row(s)", file=sys.stderr)
    else:
        title = a.title or f"Trina AX launch posts ({data['start']})"
        sheet = gws("sheets", "spreadsheets", "create", body={
            "properties": {"title": title},
            "sheets": [{"properties": {"sheetId": 0, "title": "Posts", "gridProperties": {"frozenRowCount": 1}}},
                       {"properties": {"sheetId": 1, "title": "How to post"}}],
        })
        sid = sheet["spreadsheetId"]
        gws("sheets", "spreadsheets", "values", "batchUpdate", params={"spreadsheetId": sid}, body={
            "valueInputOption": "RAW",
            "data": [{"range": "Posts!A1", "values": [HEADER] + new}, {"range": "'How to post'!A1", "values": HOWTO}],
        })
        widths = [110, 45, 95, 80, 100, 170, 170, 260, 520, 220, 260, 105, 200, 200]
        reqs = [{"updateDimensionProperties": {"range": {"sheetId": 0, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                                               "properties": {"pixelSize": w}, "fields": "pixelSize"}} for i, w in enumerate(widths)]
        reqs += [
            {"repeatCell": {"range": {"sheetId": 0, "startRowIndex": 0, "endRowIndex": 1},
                            "cell": {"userEnteredFormat": {"backgroundColor": {"red": .07, "green": .09, "blue": .06},
                                                           "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}}}},
                            "fields": "userEnteredFormat(textFormat,backgroundColor)"}},
            {"repeatCell": {"range": {"sheetId": 0, "startRowIndex": 1},
                            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
                            "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}},
            {"setDataValidation": {"range": {"sheetId": 0, "startRowIndex": 1, "startColumnIndex": 11, "endColumnIndex": 12},
                                   "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in STATUSES]},
                                            "strict": True, "showCustomUi": True}}},
            {"addConditionalFormatRule": {"index": 0, "rule": {"ranges": [{"sheetId": 0, "startRowIndex": 1, "startColumnIndex": 10, "endColumnIndex": 11}],
                                          "booleanRule": {"condition": {"type": "TEXT_STARTS_WITH", "values": [{"userEnteredValue": "FIX FIRST"}]},
                                                          "format": {"backgroundColor": {"red": 1, "green": .85, "blue": .85}}}}}},
            {"addConditionalFormatRule": {"index": 1, "rule": {"ranges": [{"sheetId": 0, "startRowIndex": 1}],
                                          "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": "=$L2=\"Posted\""}]},
                                                          "format": {"backgroundColor": {"red": .86, "green": .96, "blue": .88}}}}}},
            {"setBasicFilter": {"filter": {"range": {"sheetId": 0, "startRowIndex": 0}}}},
            {"updateDimensionProperties": {"range": {"sheetId": 1, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
                                           "properties": {"pixelSize": 820}, "fields": "pixelSize"}},
        ]
        gws("sheets", "spreadsheets", "batchUpdate", params={"spreadsheetId": sid}, body={"requests": reqs})
        print(f"created sheet with {len(new)} row(s)", file=sys.stderr)
    print(f"https://docs.google.com/spreadsheets/d/{sid}/edit")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("generate", "run"):
        s = sub.add_parser(name)
        s.add_argument("--start", help="day 0 of the plan, YYYY-MM-DD (default: tomorrow KST)")
        s.add_argument("--only", help="comma-separated channel ids")
        s.add_argument("--model", help="Claude model alias, e.g. opus or sonnet")
        s.add_argument("--readme", default="~/potenlab/trina-ax/README.md")
    for name in ("push", "run"):
        s = sub.choices.get(name) or sub.add_parser(name)
        s.add_argument("--sheet-id", help="add new rows to this existing sheet instead of creating one")
        s.add_argument("--title")
    sub.add_parser("check")
    a = ap.parse_args()
    if a.cmd in ("generate", "run"):
        cmd_generate(a)
    if a.cmd == "check":
        cmd_check(a)
    if a.cmd in ("push", "run"):
        cmd_push(a)


if __name__ == "__main__":
    main()
