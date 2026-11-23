#!/usr/bin/env python3
"""Weekly "what shipped" posts for Trina AX.

Collects the GitHub releases (and matching CHANGELOG.md sections) published in the week before
the run week, asks Claude to pick the 1-3 changes users would notice most, drafts posts for X,
Threads, LinkedIn and Discord, and appends them to the Posts tab. Nothing here posts anything.

  python3 weekly.py run [--dry-run] [--week YYYY-MM-DD] [--model NAME]

The run week is the Monday-Sunday week (KST) containing --week (default: today). The posts are
dated that Monday and cover releases published from the Monday before (00:00 KST) up to it.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

import postsheet as ps

ROOT = ps.ROOT
KST = ps.KST
REPO = "trina-app/trina-ax"
REPO_URL = f"https://github.com/{REPO}"
RELEASES_URL = f"{REPO_URL}/releases"
CHANGELOG = Path("~/potenlab/trina-ax/CHANGELOG.md").expanduser()
SHEET_ID = "1QEUztXdCRNI19CRWGCVRcKKZ1qh6UxNRuMYsfiAIlxY"
TIME = "10:00"
RULE_CHECK = "Weekly update. Check the release notes are right before posting."
MAX_NOTES = 6000  # chars per release body / changelog section sent to Claude

CHANNELS = [
    {"id": "x", "platform": "X", "where": "Trina brand account (@trina_ax)", "who": "Dion", "format": "thread", "count": 1,
     "limits": {"title": 0, "part": 270},
     "brief": "One single post (not a thread), at most 270 characters with the link counted as 23. "
              "Name the one or two most useful changes in plain words. Put the link in the text."},
    {"id": "threads", "platform": "Threads", "where": "Trina account", "who": "Raka", "format": "post",
     "limits": {"title": 0, "part": 480},
     "brief": "One casual post, 2-4 short sentences, no hashtags, at most 480 characters. Ends with the link."},
    {"id": "linkedin", "platform": "LinkedIn", "where": "Trina company page", "who": "Dion", "format": "post",
     "limits": {"title": 0, "part": 1300},
     "brief": "For team leads and managers, not developers. What changed this week and what it means for a "
              "team using it day to day. 60-180 words, at most 1,300 characters. No title. Put the link in the text."},
    {"id": "discord", "platform": "Discord", "where": "Trina AX Discord #announcements", "who": "Raka", "format": "post",
     "limits": {"title": 0, "part": 1800},
     "brief": "An announcement for people already using Trina AX. One short opening line, then a bullet list "
              "with one bullet per change (you may use **bold** for the change's name), then the link. "
              "At most 1,800 characters. No title, no @everyone."},
]

PICK_SCHEMA = {
    "type": "object",
    "properties": {
        "changes": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "summary": {"type": "string"}, "tag": {"type": "string"}},
            "required": ["name", "summary", "tag"]}},
    },
    "required": ["changes"],
}
PICK_SYSTEM = """You pick what to tell people about in a weekly "what shipped" post for Trina AX, an
open-source server that gives a whole team one shared AI workspace.

You get this week's release notes. Pick the 1 to 3 changes that people using Trina AX would notice
most in their day-to-day work. Skip internal fixes, security hardening details, build or release
plumbing, refactors, and anything only server operators would see, unless it is the only thing that
shipped. Prefer one bigger change over several small ones.

For each change return:
- name: 2-6 words naming the change.
- summary: one line in plain English (at most 25 words) saying what a person can now do. Only facts
  from the notes; no hype words, no exclamation marks.
- tag: the release tag it shipped in (as given in the notes).
"""


def log(msg: str) -> None:
    print(f"[{dt.datetime.now(KST).strftime('%Y-%m-%d %H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


# ---------- week ----------

def run_monday(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def week_window(day: dt.date) -> tuple[dt.date, dt.datetime, dt.datetime]:
    """(Monday of the run week, start, end) where [start, end) is the previous Monday-Monday in KST."""
    monday = run_monday(day)
    end = dt.datetime.combine(monday, dt.time(0, 0), KST)
    return monday, end - dt.timedelta(days=7), end


def week_key(monday: dt.date) -> str:
    y, w, _ = monday.isocalendar()
    return f"{y}w{w:02d}"


def published_kst(rel: dict) -> dt.datetime:
    return dt.datetime.fromisoformat(rel["publishedAt"].replace("Z", "+00:00")).astimezone(KST)


def in_window(releases: list[dict], start: dt.datetime, end: dt.datetime) -> list[dict]:
    """Releases published in [start, end), oldest first. Drafts are left out."""
    keep = [r for r in releases if r.get("publishedAt") and not r.get("isDraft") and start <= published_kst(r) < end]
    return sorted(keep, key=published_kst)


def group_by_week(releases: list[dict]) -> dict[str, list[dict]]:
    """Releases keyed by the week key of the run Monday that reports them (the Monday after they ship)."""
    out: dict[str, list[dict]] = {}
    for r in sorted(releases, key=published_kst):
        monday = run_monday(published_kst(r).date()) + dt.timedelta(days=7)
        out.setdefault(week_key(monday), []).append(r)
    return out


def tag_version(tag: str) -> str:
    return tag[1:] if re.match(r"^v\d", tag) else tag


def changelog_sections(text: str, versions: set[str]) -> dict[str, str]:
    """'## 0.5.21 — 2026-11-20' sections whose version is in `versions`."""
    out, cur, buf = {}, None, []
    for line in text.splitlines():
        m = re.match(r"^## (\S+)", line)
        if m:
            if cur:
                out[cur] = "\n".join(buf).strip()
            cur, buf = (m.group(1) if m.group(1) in versions else None), []
            continue
        if cur:
            buf.append(line)
    if cur:
        out[cur] = "\n".join(buf).strip()
    return out


# ---------- collect ----------

def gh(*args: str) -> object:
    r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {(r.stderr or r.stdout)[-400:]}")
    return json.loads(r.stdout)


def collect(start: dt.datetime, end: dt.datetime) -> list[dict]:
    rels = gh("release", "list", "-R", REPO, "--limit", "30", "--json", "tagName,name,publishedAt,isDraft")
    week = in_window(rels, start, end)
    if len(rels) >= 30 and rels and published_kst(min(rels, key=published_kst)) >= start:
        log("warning: the 30 newest releases all fall in or after this week; older ones this week were not read")
    cl = CHANGELOG.read_text() if CHANGELOG.exists() else ""
    sections = changelog_sections(cl, {tag_version(r["tagName"]) for r in week})
    for r in week:
        r["body"] = gh("release", "view", r["tagName"], "-R", REPO, "--json", "body").get("body", "")
        r["changelog"] = sections.get(tag_version(r["tagName"]), "")
    return week


def notes_text(week: list[dict]) -> str:
    blocks = []
    for r in week:
        b = f"## {r['tagName']} ({r.get('name') or r['tagName']}), published {published_kst(r).strftime('%Y-%m-%d')}\n"
        b += (r.get("body") or "")[:MAX_NOTES]
        if r.get("changelog"):
            b += "\n\n### CHANGELOG.md\n" + r["changelog"][:MAX_NOTES]
        blocks.append(b)
    return "\n\n".join(blocks)


# ---------- draft ----------

def link_for(changes: list[dict], tags: set[str]) -> str:
    picked = {c["tag"] for c in changes if c["tag"] in tags}
    return f"{RELEASES_URL}/tag/{picked.pop()}" if len(picked) == 1 else RELEASES_URL


def final_body(post: dict, link: str) -> str:
    text = "\n\n".join(p["text"].strip() for p in post.get("parts", []))
    return text if link in text else (text + "\n\n" + link).strip()


def check(ch: dict, body: str) -> list[str]:
    """postsheet.lint on the text exactly as it goes in the sheet (link included)."""
    return ps.lint(ch, {"title": "", "parts": [{"label": "Body", "text": body}], "first_comment": ""})


def draft_all(changes: list[dict], link: str, model: str | None) -> dict[str, dict]:
    brief = (ROOT / "config" / "brief.md").read_text()
    shipped = "\n".join(f"- {c['name']}: {c['summary']} ({c['tag']})" for c in changes)
    context = (f"# BRIEF\n{brief}\n\n# WHAT SHIPPED THIS WEEK\n{shipped}\n\n"
               f"# LINK\nUse exactly this link, once: {link}")
    system = ((ROOT / "agent" / "system.md").read_text()
              + "\n\nWeekly updates\n- This is a weekly \"what shipped\" update, not a launch post. Readers may "
                "already know Trina AX; say in a few words what it is only where it helps.\n"
                "- The WHAT SHIPPED section is a fact source too. Describe only those changes, no others.\n")
    rules = {"format": "Post", "rule_check": "Weekly update from your own account. No community rules beyond the platform's own."}
    out = {}
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(ps.draft, ch, rules, context, system, model): ch for ch in CHANNELS}
        for f in cf.as_completed(futs):
            ch = futs[f]
            try:
                post = f.result()
                body = final_body(post, link)
                out[ch["id"]] = {"body": body, "lint": check(ch, body)}
            except Exception as e:  # one channel failing should not lose the others
                log(f"{ch['id']}: draft FAILED: {e}")
    return out


# ---------- rows ----------

def build_rows(monday: dt.date, drafts: dict[str, dict], link: str, existing: set[str] = frozenset()) -> list[list[str]]:
    rows = []
    for ch in CHANNELS:
        d = drafts.get(ch["id"])
        rid = f"weekly-{week_key(monday)}-{ch['id']}"
        if not d or rid in existing:
            continue
        rule = (("FIX FIRST: " + "; ".join(d["lint"]) + " | ") if d["lint"] else "") + RULE_CHECK
        row = [rid, monday.isoformat(), TIME, ch["platform"], ch["where"], "Post", ch["who"], "",
               d["body"], "", rule, link, "To review", "", "", ""]
        assert len(row) == len(ps.POSTS_HEADER)
        rows.append(row)
    return rows


def sheet_ids(sid: str) -> set[str]:
    vals = ps.gws("sheets", "spreadsheets", "values", "get", params={"spreadsheetId": sid, "range": "Posts!A:A"}).get("values", [])
    return {r[0] for r in vals if r}


# ---------- run ----------

def cmd_run(a) -> int:
    day = dt.date.fromisoformat(a.week) if a.week else dt.datetime.now(KST).date()
    monday, start, end = week_window(day)
    ids = {f"weekly-{week_key(monday)}-{c['id']}" for c in CHANNELS}
    log(f"week {week_key(monday)}: releases from {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} KST"
        + (" (dry run)" if a.dry_run else ""))

    try:
        existing = sheet_ids(a.sheet_id)
    except Exception as e:
        if not a.dry_run:
            raise
        log(f"could not read the sheet ({e}); assuming no rows exist")
        existing = set()
    if ids <= existing:
        log("all weekly rows for this week are already in the sheet; nothing to do")
        return 0

    week = collect(start, end)
    if not week:
        log("no releases in this window; nothing to post")
        return 0
    log(f"{len(week)} release(s): {', '.join(r['tagName'] for r in week)}")

    picked = ps.ask_claude(PICK_SYSTEM, f"# RELEASE NOTES\n\n{notes_text(week)}", PICK_SCHEMA, a.model)["changes"][:3]
    tags = {r["tagName"] for r in week}
    link = link_for(picked, tags)
    print("\n=== Picked changes ===")
    for c in picked:
        print(f"- {c['name']} ({c['tag']}): {c['summary']}")
    print(f"link: {link}")

    drafts = draft_all(picked, link, a.model)
    for ch in CHANNELS:
        d = drafts.get(ch["id"])
        if not d:
            continue
        n = ps.x_len(d["body"]) if ch["format"] == "thread" else len(d["body"])
        print(f"\n=== {ch['platform']} ({n}/{ch['limits']['part']} chars) "
              f"{'ok' if not d['lint'] else 'LINT: ' + '; '.join(d['lint'])} ===\n{d['body']}")

    rows = build_rows(monday, drafts, link, existing)
    skipped = sorted(ids & existing)
    if skipped:
        log(f"already in the sheet, skipped: {', '.join(skipped)}")
    if a.dry_run:
        print(f"\n=== Would append {len(rows)} row(s) to Posts in {a.sheet_id} ===")
        for r in rows:
            print(json.dumps(dict(zip(ps.POSTS_HEADER, r)), ensure_ascii=False))
        return 0
    if rows:
        ps.gws("sheets", "spreadsheets", "values", "append",
               params={"spreadsheetId": a.sheet_id, "range": "Posts!A1", "valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
               body={"values": rows})
    log(f"appended {len(rows)} row(s): {', '.join(r[0] for r in rows) or '-'}")
    print(f"https://docs.google.com/spreadsheets/d/{a.sheet_id}/edit")
    return 1 if any(d["lint"] for d in drafts.values()) or len(drafts) < len(CHANNELS) else 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("run")
    s.add_argument("--dry-run", action="store_true", help="print drafts and rows; write nothing")
    s.add_argument("--week", help="any day in the run week, YYYY-MM-DD (default: today, KST)")
    s.add_argument("--model", help="Claude model alias, e.g. opus or sonnet")
    s.add_argument("--sheet-id", default=SHEET_ID)
    a = ap.parse_args()
    sys.exit(cmd_run(a))


if __name__ == "__main__":
    main()
