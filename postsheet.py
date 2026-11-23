#!/usr/bin/env python3
"""Research each channel's rules, draft launch posts, and lay them out in a Google Sheet
in Infrasity's format (Plan, Posts, Sources, How to post). People copy and paste; nothing
here posts anything.

  python3 postsheet.py generate --launch YYYY-MM-DD [--only id,id] [--model NAME]
  python3 postsheet.py check
  python3 postsheet.py push [--sheet-id ID] [--title TITLE]
  python3 postsheet.py run --launch YYYY-MM-DD      (generate + push)
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import shlex
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out" / "posts.json"
# How to start Claude Code. Scheduled jobs set CLAUDE_CMD="cswap run --auto --or-default --" because the
# plain `claude` login can expire; cswap picks a logged-in account (the same thing the shell alias does).
CLAUDE_CMD = shlex.split(os.environ.get("CLAUDE_CMD", "claude"))
KST = dt.timezone(dt.timedelta(hours=9))
TODAY = dt.datetime.now(KST).date().isoformat()

STATUSES = ["To review", "Approved", "Posted", "Skipped"]
PLAN_HEADER = ["Date", "Day", "Phase", "Workstream", "Task", "Owner", "Why", "Source", "Done when", "Status", "Row ID"]
POSTS_HEADER = ["ID", "Date (KST)", "Time (KST)", "Channel", "Where", "Format", "Who posts", "Title (paste)",
                "Body (paste)", "Comment under the post (paste)", "Rule check before posting", "Source",
                "Status", "Published link", "Published date", "Notes"]
SOURCES_HEADER = ["Ref", "Source", "What it supports", "Strength and caveats"]
BASE_SOURCES = [
    {"title": "Trina AX README", "url": "https://github.com/trina-app/trina-ax",
     "supports": "Every product fact in the posts: features, pricing, install requirements, limits",
     "caveat": "Primary source. Re-check pricing and requirements if the README changes."},
    {"title": "Facts brief (config/brief.md in trina-posting-sheet)", "url": "config/brief.md",
     "supports": "Pricing, story, hard rules, AI authorship (6,885 of 8,948 commits co-authored by Claude), first release v0.2.2 on 2026-10-28",
     "caveat": "Written by the team from Discord decisions and git history."},
]

BANNED = [
    r"\bupvote", r"\bplease star\b", r"\bgame[- ]changer", r"\brevolution", r"\bsupercharg",
    r"\bseamless", r"\bcutting[- ]edge", r"\bunlock", r"share (one|a|your) (claude )?subscription",
    r"shared subscription",
]
DISCLOSURE = re.compile(r"(we built|i built|i'm on the team|i am on the team|i'm part of the team|our team built|we made|i work on|we're the team|disclosure)", re.I)

POST_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "parts": {"type": "array", "items": {"type": "object", "properties": {
            "label": {"type": "string"}, "text": {"type": "string"}}, "required": ["label", "text"]}},
        "first_comment": {"type": "string"},
        "link": {"type": "string"},
        "before_posting": {"type": "string"},
    },
    "required": ["title", "parts", "first_comment", "link", "before_posting"],
}
RESEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["post", "adapt", "skip"]},
        "format": {"type": "string"},
        "rule_check": {"type": "string"},
        "why": {"type": "string"},
        "verified": {"type": "boolean"},
        "sources": {"type": "array", "items": {"type": "object", "properties": {
            "title": {"type": "string"}, "url": {"type": "string"},
            "supports": {"type": "string"}, "caveat": {"type": "string"}},
            "required": ["title", "url", "supports", "caveat"]}},
    },
    "required": ["decision", "format", "rule_check", "why", "verified", "sources"],
}


# ---------- Claude ----------

def ask_claude(system: str, prompt: str, schema: dict, model: str | None, tools: str = "") -> dict:
    cmd = [*CLAUDE_CMD, "-p", prompt, "--system-prompt", system, "--tools", tools,
           "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
           "--json-schema", json.dumps(schema)]
    if tools:
        cmd += ["--allowedTools", *tools.split(",")]
    if model:
        cmd += ["--model", model]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900, cwd=ROOT)
    if r.returncode != 0:
        raise RuntimeError(f"claude exited {r.returncode}: {(r.stderr or r.stdout)[-500:]}")
    data = json.loads(r.stdout)
    if data.get("is_error") or not data.get("structured_output"):
        raise RuntimeError(f"claude returned no structured output: {str(data.get('result'))[:300]}")
    return data["structured_output"]


def load_context(readme: Path) -> str:
    brief = (ROOT / "config" / "brief.md").read_text()
    excerpt = re.sub(r"<[^>]+>", "", readme.read_text())[:14000] if readme.exists() else ""
    return f"# BRIEF\n{brief}\n\n# README EXCERPT\n{excerpt}"


# ---------- research ----------

def research(ch: dict, model: str | None) -> dict:
    spec = ch.get("research")
    if not spec:
        return {"decision": "post", "format": "Post", "verified": True, "sources": [],
                "rule_check": "No community rules beyond the platform's own. Post from your own account.",
                "why": f"Reaches people who follow us on {ch['platform']}."}
    brief = (ROOT / "config" / "brief.md").read_text()
    prompt = (f"Today is {TODAY}. Channel: {ch['platform']} / {ch['where']}.\n"
              f"Planned post: {ch['brief']}\n\nRead these first: {', '.join(spec.get('urls', []))}\n"
              f"Search for: {spec.get('query', '(no search needed)')}\n\n# PROJECT FACTS\n{brief}")
    return ask_claude((ROOT / "agent" / "research.md").read_text(), prompt, RESEARCH_SCHEMA, model,
                      tools="WebFetch,WebSearch")


# ---------- draft + lint ----------

def x_len(s: str) -> int:
    return len(re.sub(r"https?://\S+", "x" * 23, s))


def lint(ch: dict, post: dict) -> list[str]:
    """Problems a person should not have to catch by eye."""
    errs = []
    lim = ch.get("limits", {})
    title, parts = post.get("title", ""), post.get("parts", [])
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
    blob = " ".join([title, post.get("first_comment", "")] + [p["text"] for p in parts])
    for pat in BANNED:
        if re.search(pat, blob, re.I):
            errs.append(f"banned phrase: /{pat}/")
    if ch["platform"] == "Reddit" and not DISCLOSURE.search(blob):
        errs.append("Reddit post must say we built it")
    return errs


def draft(ch: dict, rules: dict, context: str, system: str, model: str | None) -> dict:
    task = (
        f"{context}\n\n# CHANNEL\nPlatform: {ch['platform']}\nWhere: {ch['where']}\n"
        f"Format: {ch['format']}\nLanguage: {ch.get('language', 'en')}\n"
        f"Limits: {json.dumps(ch.get('limits', {}))}\n"
        + (f"Number of parts: exactly {ch['count']}\n" if ch.get("count") else "")
        + f"Brief: {ch['brief']}\n\n# CURRENT RULES (researched {TODAY})\n"
        f"How to post here: {rules['format']}\nRules: {rules['rule_check']}\n"
        "Follow these rules. If they require a megathread comment, write the comment as the body and leave the title empty.\n\n"
        "Write it now."
    )
    post = ask_claude(system, task, POST_SCHEMA, model)
    errs = lint(ch, post)
    if errs:
        post = ask_claude(system, task + "\n\nYour previous draft had these problems, fix all of them:\n- "
                          + "\n- ".join(errs) + "\n\nPrevious draft:\n" + json.dumps(post, ensure_ascii=False),
                          POST_SCHEMA, model)
        errs = lint(ch, post)
    post = unescape(post)
    post["lint"] = errs
    return post


def unescape(post: dict) -> dict:
    """The model sometimes returns a literal backslash-n inside JSON strings; people would paste it as text."""
    fix = lambda s: s.replace("\\n", "\n") if isinstance(s, str) else s  # noqa: E731
    post = {k: fix(v) for k, v in post.items()}
    post["parts"] = [{k: fix(v) for k, v in p.items()} for p in post.get("parts", [])]
    return post


def work(ch: dict, context: str, system: str, model: str | None) -> dict:
    rules = research(ch, model)
    if rules["decision"] == "skip":
        return {"rules": rules, "title": "", "parts": [], "first_comment": "", "link": "", "before_posting": "", "lint": []}
    return {"rules": rules, **draft(ch, rules, context, system, model)}


def cmd_generate(a) -> None:
    channels = json.loads((ROOT / "config" / "channels.json").read_text())
    if a.only:
        keep = set(a.only.split(","))
        channels = [c for c in channels if c["id"] in keep]
    launch = dt.date.fromisoformat(a.launch)
    context = load_context(Path(a.readme).expanduser())
    system = (ROOT / "agent" / "system.md").read_text()

    results = {}
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(work, c, context, system, a.model): c for c in channels}
        for f in cf.as_completed(futs):
            c = futs[f]
            try:
                r = results[c["id"]] = f.result()
                d = r["rules"]["decision"] + ("" if r["rules"]["verified"] else " (rules NOT verified)")
                print(f"  {c['id']:<20} {d:<28} {'ok' if not r['lint'] else str(len(r['lint'])) + ' problem(s)'}", file=sys.stderr)
            except Exception as e:
                print(f"  {c['id']:<20} FAILED: {e}", file=sys.stderr)

    posts = [{"channel": c, "date": (launch + dt.timedelta(days=c["day"])).isoformat(), **results[c["id"]]}
             for c in channels if c["id"] in results]
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"launch": launch.isoformat(), "researched": TODAY, "posts": posts}, ensure_ascii=False, indent=2))
    print(f"wrote {len(posts)}/{len(channels)} channels to {OUT}", file=sys.stderr)


def cmd_check(a) -> None:
    data = json.loads(OUT.read_text())
    bad = 0
    for p in data["posts"]:
        if p["rules"]["decision"] == "skip":
            print(f"{p['channel']['id']:<20} skipped: {p['rules']['rule_check']}")
            continue
        errs = lint(p["channel"], p)
        bad += bool(errs)
        print(f"{p['channel']['id']:<20} {'ok' if not errs else '; '.join(errs)}")
    sys.exit(1 if bad else 0)


# ---------- sheet layout (Infrasity format) ----------

def assign_refs(posts: list[dict], existing: dict[str, str] | None = None) -> tuple[dict[str, str], list[list[str]]]:
    """Number sources S1, S2, ... by URL. Returns url->ref and the rows to add to Sources."""
    refs = dict(existing or {})
    nxt = max([int(r[1:]) for r in refs.values() if r[1:].isdigit()] + [0]) + 1
    new_rows = []
    for s in BASE_SOURCES + [s for p in posts for s in p["rules"]["sources"]]:
        if s["url"] in refs:
            continue
        refs[s["url"]] = f"S{nxt}"
        new_rows.append([f"S{nxt}", f"{s['title']}: {s['url']}", s["supports"], s["caveat"]])
        nxt += 1
    return refs, new_rows


def src_for(p: dict, refs: dict[str, str]) -> str:
    own = [refs[s["url"]] for s in p["rules"]["sources"] if s["url"] in refs]
    base = [refs[BASE_SOURCES[0]["url"]], refs[BASE_SOURCES[1]["url"]]] if p["rules"]["decision"] != "skip" else []
    return ", ".join(dict.fromkeys(own + base))


def phase(day: int) -> str:
    return "T0" if day == 0 else (f"T+{day}" if day > 0 else f"T{day}")


def rule_text(p: dict) -> str:
    r = p["rules"]
    t = ("" if r["verified"] else "NOT VERIFIED, check by hand: ") + r["rule_check"]
    if p.get("lint"):
        t = "FIX FIRST: " + "; ".join(p["lint"]) + " | " + t
    if p.get("before_posting"):
        t += " | " + p["before_posting"]
    return t


def post_rows(data: dict, refs: dict[str, str]) -> list[list[str]]:
    out = []
    for p in data["posts"]:
        c, r = p["channel"], p["rules"]
        if r["decision"] == "skip":
            out.append([c["id"], p["date"], c["time_kst"], c["platform"], c["where"], "Skip", c["who"], "", "", "",
                        "SKIP: " + r["rule_check"], src_for(p, refs), "Skipped", "", "", ""])
            continue
        many = len(p["parts"]) > 1
        for i, part in enumerate(p["parts"], 1):
            title = part["label"] if c["format"] == "replies" else ("" if c["format"] == "thread" or i > 1 else p["title"])
            body = part["text"] + (("\n\n" + p["link"]) if i == len(p["parts"]) and p["link"] and p["link"] not in part["text"] else "")
            out.append([
                f"{c['id']}{'.' + str(i) if many else ''}", p["date"], c["time_kst"], c["platform"], c["where"],
                r["format"] if i == 1 else ("Reply in thread" if c["format"] == "thread" else r["format"]),
                c["who"], title, body, p.get("first_comment", "") if i == 1 else "",
                rule_text(p) if i == 1 else "", src_for(p, refs) if i == 1 else "", "To review", "", "",
                "DON'T PASTE: read the facts, then answer in your own words" if c["format"] == "replies" else "",
            ])
    return out


def plan_rows(data: dict, refs: dict[str, str]) -> list[list[str]]:
    launch = dt.date.fromisoformat(data["launch"])
    rows = []
    def add(day, ws, task, owner, why, src, done, status, rid):
        d = launch + dt.timedelta(days=day)
        rows.append([d.strftime("%-d %b"), d.strftime("%a"), phase(day), ws, task, owner, why, src, done, status, rid])
    add(-1, "Review", "Review every row in the Posts tab. Set Approved, or write changes in Notes.", "Trina",
        "Nothing goes out without a person reading it first.", "", "Every row is Approved or Skipped", "To review", "plan-review")
    for p in sorted(data["posts"], key=lambda p: (p["channel"]["day"], p["channel"]["time_kst"])):
        c, r = p["channel"], p["rules"]
        if r["decision"] == "skip":
            task, done, status = f"Skip {c['where']}. {r['rule_check']}", "Nothing to do", "Skipped"
        elif c["format"] == "replies":
            task, done, status = (f"{c['time_kst']} KST: answer Show HN comments for the first 3-4 hours, using the reply kit in Posts.",
                                  "Every comment in the first 3-4 hours answered", "To review")
        else:
            how = "Post" if r["format"].strip().lower() == "post" else r["format"].rstrip(".")
            task, done, status = (f"{c['time_kst']} KST: {how} on {c['platform']} ({c['where']}). Copy it from the Posts tab or the Launch Tracker app.",
                                  "Posted; link and date filled in Posts", "To review")
        add(c["day"], c["workstream"], task, c["who"], r["why"], src_for(p, refs), done, status, c["id"])
    add(7, "Report", "Fill Published link and date for every posted row; note comments, upvotes and issues raised.",
        "Trina", "Feeds the month-end report and the next launch.", "", "No Posted row without a link", "To review", "plan-report")
    return rows


HOWTO = [
    ["How to use this sheet"],
    ["Plan: what happens each day, who owns it, why, and the source behind it (see Sources)."],
    ["Posts: the text to paste. Filter 'Who posts' to your rows."],
    ["1. Read your rows. Set Status to Approved, or write what to change in Notes."],
    ["2. On the date and time in the row, read 'Rule check before posting', then paste 'Title' and 'Body'. If there's a 'Comment under the post', post it as the first comment."],
    ["3. Fill 'Published link' and 'Published date', set Status to Posted. The row turns green."],
    ["Red 'FIX FIRST' or 'NOT VERIFIED': fix or check that before posting. 'SKIP' rows are channels whose rules don't allow this project."],
    ["Rules: post from your own real account, say you're on the team, never ask for upvotes, never use a second account."],
    ["X thread parts (x-thread.2 …) go in order as replies to the first part. Hacker News replies are a kit: use the one that matches a comment."],
]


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
    return json.loads(r.stdout[r.stdout.find("{"):]) if "{" in r.stdout else {}


def col_widths(sheet_id: int, widths: list[int]) -> list[dict]:
    return [{"updateDimensionProperties": {"range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                                           "properties": {"pixelSize": w}, "fields": "pixelSize"}} for i, w in enumerate(widths)]


def header_fmt(sheet_id: int, row: int) -> list[dict]:
    dark = {"red": .07, "green": .09, "blue": .06}
    return [
        {"repeatCell": {"range": {"sheetId": sheet_id, "startRowIndex": row, "endRowIndex": row + 1},
                        "cell": {"userEnteredFormat": {"backgroundColor": dark, "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}}}},
                        "fields": "userEnteredFormat(textFormat,backgroundColor)"}},
        {"repeatCell": {"range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "fontSize": 13}}}, "fields": "userEnteredFormat.textFormat"}},
        {"repeatCell": {"range": {"sheetId": sheet_id, "startRowIndex": row + 1},
                        "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
                        "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}},
    ]


def status_rules(sheet_id: int, header_row: int, status_col: int, check_col: int | None) -> list[dict]:
    col = chr(ord("A") + status_col)
    first = header_row + 2
    reqs = [
        {"setDataValidation": {"range": {"sheetId": sheet_id, "startRowIndex": header_row + 1, "startColumnIndex": status_col, "endColumnIndex": status_col + 1},
                               "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in STATUSES]},
                                        "strict": True, "showCustomUi": True}}},
        {"addConditionalFormatRule": {"index": 0, "rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": header_row + 1}],
                                      "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f"=${col}{first}=\"Posted\""}]},
                                                      "format": {"backgroundColor": {"red": .86, "green": .96, "blue": .88}}}}}},
        {"addConditionalFormatRule": {"index": 1, "rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": header_row + 1}],
                                      "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f"=${col}{first}=\"Skipped\""}]},
                                                      "format": {"textFormat": {"foregroundColor": {"red": .55, "green": .55, "blue": .55}}}}}}},
    ]
    if check_col is not None:
        cc = chr(ord("A") + check_col)
        reqs.append({"addConditionalFormatRule": {"index": 2, "rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": header_row + 1, "startColumnIndex": check_col, "endColumnIndex": check_col + 1}],
                                                  "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f"=REGEXMATCH(${cc}{first},\"^(FIX FIRST|NOT VERIFIED|SKIP)\")"}]},
                                                                  "format": {"backgroundColor": {"red": 1, "green": .87, "blue": .87}}}}}})
    return reqs


TRACKER_FORMULA = '=QUERY(Posts!A1:O,"select A,B,C,D,E,G,M,N,O where A is not null",1)'


def add_tracker(sid: str) -> None:
    """First tab, read by the launch tracker dashboard: a live mirror of Posts (CSV export reads the first tab only)."""
    gws("sheets", "spreadsheets", "batchUpdate", params={"spreadsheetId": sid}, body={"requests": [
        {"addSheet": {"properties": {"sheetId": 9, "title": "Tracker", "index": 0, "gridProperties": {"frozenRowCount": 1},
                                     "tabColorStyle": {"rgbColor": {"red": .22, "green": .93, "blue": .42}}}}},
    ]})
    gws("sheets", "spreadsheets", "values", "update",
        params={"spreadsheetId": sid, "range": "Tracker!A1", "valueInputOption": "USER_ENTERED"},
        body={"values": [[TRACKER_FORMULA]]})
    gws("sheets", "spreadsheets", "batchUpdate", params={"spreadsheetId": sid}, body={"requests":
        col_widths(9, [140] * 9) + [{"repeatCell": {"range": {"sheetId": 9, "startRowIndex": 0, "endRowIndex": 1},
                                                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                                                    "fields": "userEnteredFormat.textFormat"}}]})


def cmd_push(a) -> None:
    data = json.loads(OUT.read_text())
    if a.sheet_id:  # append only what is new; never touch rows people edited
        sid = a.sheet_id
        def col(rng):
            return [r[0] if r else "" for r in gws("sheets", "spreadsheets", "values", "get", params={"spreadsheetId": sid, "range": rng}).get("values", [])]
        src_vals = gws("sheets", "spreadsheets", "values", "get", params={"spreadsheetId": sid, "range": "Sources!A:B"}).get("values", [])
        existing = {r[1].split(": ", 1)[-1]: r[0] for r in src_vals if len(r) > 1 and re.match(r"^S\d+$", r[0])}
        refs, new_src = assign_refs(data["posts"], existing)
        have_posts, have_plan = set(col("Posts!A:A")), set(col("Plan!K:K"))
        new_posts = [r for r in post_rows(data, refs) if r[0] not in have_posts]
        new_plan = [r for r in plan_rows(data, refs) if r[-1] not in have_plan]
        for tab, rows in (("Posts", new_posts), ("Plan", new_plan), ("Sources", new_src)):
            if rows:
                gws("sheets", "spreadsheets", "values", "append",
                    params={"spreadsheetId": sid, "range": f"{tab}!A1", "valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                    body={"values": rows})
        print(f"added {len(new_posts)} post row(s), {len(new_plan)} plan row(s), {len(new_src)} source(s)", file=sys.stderr)
    else:
        refs, src = assign_refs(data["posts"])
        launch = dt.date.fromisoformat(data["launch"])
        title = a.title or f"Trina AX launch posts ({launch.strftime('%-d %b %Y')})"
        sheet = gws("sheets", "spreadsheets", "create", body={
            "properties": {"title": title},
            "sheets": [{"properties": {"sheetId": i, "title": t, "gridProperties": {"frozenRowCount": f}}}
                       for i, (t, f) in enumerate([("Plan", 3), ("Posts", 1), ("Sources", 3), ("How to post", 0)])],
        })
        sid = sheet["spreadsheetId"]
        skips = [p["channel"]["where"] for p in data["posts"] if p["rules"]["decision"] == "skip"]
        plan = ([[f"Trina AX launch plan: launch day {launch.strftime('%A %-d %b %Y')} (T0)"],
                 [f"All times KST. Rules researched {data['researched']}. Source refs point to the Sources tab."
                  + (f" Skipped by rule: {', '.join(skips)}." if skips else "")],
                 PLAN_HEADER] + plan_rows(data, refs))
        sources = [["Sources and evidence notes"],
                   [f"Every rule check and product fact traces to a row here. Rules were read on {data['researched']}; re-check on the day you post."],
                   SOURCES_HEADER] + src
        gws("sheets", "spreadsheets", "values", "batchUpdate", params={"spreadsheetId": sid}, body={
            "valueInputOption": "RAW",
            "data": [{"range": "Plan!A1", "values": plan},
                     {"range": "Posts!A1", "values": [POSTS_HEADER] + post_rows(data, refs)},
                     {"range": "Sources!A1", "values": sources},
                     {"range": "'How to post'!A1", "values": HOWTO}],
        })
        reqs = (col_widths(0, [70, 50, 60, 110, 420, 170, 320, 90, 220, 100, 110]) + header_fmt(0, 2) + status_rules(0, 2, 9, None)
                + col_widths(1, [120, 90, 75, 95, 160, 170, 150, 260, 520, 280, 320, 90, 100, 200, 110, 200]) + header_fmt(1, 0)
                + status_rules(1, 0, 12, 10)
                + [{"setBasicFilter": {"filter": {"range": {"sheetId": 1, "startRowIndex": 0}}}}]
                + col_widths(2, [60, 420, 380, 380]) + header_fmt(2, 2)
                + col_widths(3, [900]))
        gws("sheets", "spreadsheets", "batchUpdate", params={"spreadsheetId": sid}, body={"requests": reqs})
        add_tracker(sid)
        print(f"created sheet: {len(plan) - 3} plan rows, {len(post_rows(data, refs))} post rows, {len(src)} sources", file=sys.stderr)
    print(f"https://docs.google.com/spreadsheets/d/{sid}/edit")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("generate", "run"):
        s = sub.add_parser(name)
        s.add_argument("--launch", required=True, help="launch day = T0, YYYY-MM-DD")
        s.add_argument("--only", help="comma-separated channel ids")
        s.add_argument("--model", help="Claude model alias, e.g. opus or sonnet")
        s.add_argument("--readme", default="~/potenlab/trina-ax/README.md")
    for name in ("push", "run"):
        s = sub.choices.get(name) or sub.add_parser(name)
        s.add_argument("--sheet-id", help="append new rows to this existing sheet instead of creating one")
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
