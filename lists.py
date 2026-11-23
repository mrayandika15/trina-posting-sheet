#!/usr/bin/env python3
"""Find awesome-lists and directories where Trina AX could be listed, check each one's CURRENT
submission rules, and write the exact text to submit into the "Lists" tab of the posting sheet.
A person opens the link and pastes. Nothing here opens a PR, an issue or posts a form.

  python3 lists.py research [--model NAME] [--new 20] [--workers 6] [--only ID,ID]
  python3 lists.py push [--sheet-id ID]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from postsheet import BANNED, ROOT, TODAY, ask_claude, gws

OUT = ROOT / "config" / "lists.json"
SHEET_ID = json.loads((Path(__file__).resolve().parent / "config" / "automation.json").read_text())["sheet_id"]
TAB = "Lists"
AGENCY_SHEET = "1zqW1zaoE3HJoFChCKZdYQJxpRgG_IyAtqljzM5S9BDA"
AGENCY_RANGE = "'For launch - 30 list'!A1:N80"
README = Path("~/potenlab/trina-ax/README.md").expanduser()

HEADER = ["ID", "Type", "Name", "Link", "Where to submit", "Decision", "Rule (with source)",
          "Submit: title", "Submit: text", "In agency list?", "Status", "Submitted link", "Notes"]
STATUSES = ["To do", "Waiting", "Submitted", "Listed", "Rejected", "Skipped"]
DEFAULT_STATUS = {"ready": "To do", "wait": "Waiting", "skip": "Skipped"}
KEEP = {"Status": 10, "Submitted link": 11, "Notes": 12}  # columns a person fills; never overwritten
AGENCY_DONE = re.compile(r"^(pr open|issue open|merged|listed)$", re.I)
# Agency rows marked "not eligible" whose blocker may have changed (stars, age, unreadable pages).
RECHECK = ["awesome-selfhosted", "open-saas-directory", "goodfirstissue", "Agent-Analytics",
           "travisvn", "jamesmurdza", "LibHunt", "StackShare"]
ALREADY_DONE_BY_TRINA = ["alternativeto.net", "saashub.com", "devhunt.org", "opensourcealternative.to"]

PROJECT = f"""# PROJECT FACTS (checked {TODAY})
- GitHub: https://github.com/trina-app/trina-ax (public, AGPL-3.0, TypeScript). Website https://ax.trina.app
- Stars: 216, forks: 18, contributors: 4. Repo created 2026-04-01; first public release v0.2.2 on
  2026-10-28; latest release v0.5.15 on 2026-11-18; commits daily.
- Built with heavy use of AI coding agents: 6,885 of 8,948 commits are co-authored by Claude.
- It is a self-hosted team server/workspace that runs Claude Code and Codex underneath. It is NOT an
  MCP server, NOT a single Claude skill, NOT a CLI coding agent itself. Has desktop/mobile apps,
  a browser UI, Slack, MCP client support, team skills (SKILL.md), per-person file permissions.
- Topics: agent-skills, ai-workspace, claude-code, codex, mcp, self-hosted, team-collaboration.
- Paid option exists (Trina hosting, 14-day trial then $50/$100/$200 per month); self-host is free.
"""

SYSTEM_DISCOVER = """You find places where an open-source project can be listed: GitHub awesome-lists and
web directories. Nothing you return is submitted; a person reads it in a planning sheet.
Use WebSearch (and WebFetch to confirm a repo is real and active). Prefer lists that are maintained
(commits in 2026), take outside submissions, and have a section that fits the project. Return only
real URLs you have seen. Never return anything from the exclusion list."""

SYSTEM_RULES = """You check the CURRENT submission rules of one awesome-list or directory for one project,
and write the exact text a person will paste. Nothing you write is submitted automatically.

Research
- Read the actual pages with WebFetch: for a GitHub list, the README (raw:
  https://raw.githubusercontent.com/<owner>/<repo>/HEAD/README.md), CONTRIBUTING.md,
  .github/PULL_REQUEST_TEMPLATE.md and .github/ISSUE_TEMPLATE/*; for a directory, its submit page and
  any guidelines/FAQ page. Look for star minimums, project-age minimums, "no AI-generated projects",
  "no self-promotion", paid-only listing, backlink/badge requirements, scope limits.
- Report only what you actually read, with the URL in `source_url`. Quote only word-for-word text.
- If the pages would not load or you could not find the rules, set `verified` false and say exactly
  what to check by hand. Still give your best decision.

Decide (apply the rules to the PROJECT FACTS)
- `ready`: we meet every stated rule today.
- `wait`: blocked only by something time or growth will fix (stars, age, contributors). Put the
  date or condition in `wait_until` (e.g. "2027-02-28 (4 months after first release 2026-10-28)").
- `skip`: the rules or scope exclude this project (wrong category, AI-made ban, paid only, dead list).

Submission (only when `ready`; otherwise leave the fields empty strings)
- Awesome-list: `kind` "pr" or "issue" (whatever the list asks for). `target_file` (e.g. README.md),
  `section` (the exact existing heading where it goes), `entry`: ONE line copied in that list's exact
  format (link style, separator, punctuation, badges if every entry has them, alphabetical place
  noted in `notes`). Also `title` (PR/issue title in the list's convention) and `body` (fill their PR
  template/issue form if one exists, answering each checklist item truthfully).
- Directory: `kind` "form" (or "email"), `title` = product name, `tagline` <= 100 characters,
  `body` = description (2-4 plain sentences), `extra` = other required fields as "Field: value" lines
  (category, pricing, tags, license, repo URL ...).
- Facts only from the PROJECT FACTS and the BRIEF/README. Plain words. Never use: revolutionary,
  game-changer, supercharge, unlock, seamless, cutting-edge. Never imply people share one personal
  Claude subscription. If the list asks contributors to disclose affiliation or AI use, disclose it:
  "Disclosure: I'm on the team that builds Trina AX." and the AI-agent commit fact.
- `rule`: one or two sentences a person reads before submitting, naming the rule that decided it.
"""

DISCOVER_SCHEMA = {
    "type": "object",
    "properties": {"candidates": {"type": "array", "items": {"type": "object", "properties": {
        "type": {"type": "string", "description": "Awesome list | Directory | AI directory | Newsletter | ..."},
        "name": {"type": "string"}, "link": {"type": "string"},
        "where_to_submit": {"type": "string"}, "why": {"type": "string"}},
        "required": ["type", "name", "link", "where_to_submit", "why"]}}},
    "required": ["candidates"],
}
RULE_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["ready", "wait", "skip"]},
        "verified": {"type": "boolean"},
        "rule": {"type": "string"},
        "source_url": {"type": "string"},
        "wait_until": {"type": "string"},
        "where_to_submit": {"type": "string"},
        "submission": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["pr", "issue", "form", "email", "none"]},
            "title": {"type": "string"}, "target_file": {"type": "string"}, "section": {"type": "string"},
            "entry": {"type": "string"}, "tagline": {"type": "string"}, "body": {"type": "string"},
            "extra": {"type": "string"}, "notes": {"type": "string"}},
            "required": ["kind", "title", "target_file", "section", "entry", "tagline", "body", "extra", "notes"]},
    },
    "required": ["decision", "verified", "rule", "source_url", "wait_until", "where_to_submit", "submission"],
}


# ---------- helpers ----------

def make_id(link: str) -> str:
    u = urlparse(link.strip() if "://" in link else "https://" + link.strip())
    host = u.netloc.lower().removeprefix("www.")
    parts = [p for p in u.path.split("/") if p]
    if host == "github.com" and len(parts) >= 2:
        return f"gh/{parts[0].lower()}/{parts[1].lower()}"
    return host


def context() -> str:
    brief = (ROOT / "config" / "brief.md").read_text()
    readme = re.sub(r"<[^>]+>", "", README.read_text())[:9000] if README.exists() else ""
    return f"{PROJECT}\n# BRIEF\n{brief}\n\n# README EXCERPT\n{readme}"


def load_agency() -> list[dict]:
    vals = gws("sheets", "spreadsheets", "values", "get",
               params={"spreadsheetId": AGENCY_SHEET, "range": AGENCY_RANGE}).get("values", [])
    rows, section = [], "main"
    for r in vals:
        r = r + [""] * (14 - len(r))
        if r[0].startswith("Checked and not eligible"):
            section = "not eligible"
            continue
        if not r[2] or r[2] == "Name" or r[1] == "Type":
            continue
        rows.append({"section": section, "type": r[1], "name": r[2], "link": r[3], "where": r[4],
                     "why": r[5], "rule": r[6], "status": r[7] or ("Not eligible" if section != "main" else ""),
                     "url": r[8], "notes": r[9]})
    return rows


def agency_note(a: dict) -> str:
    s = f"Yes: {a['status'] or 'listed'}"
    return s + (f" ({a['url']})" if a.get("url") else "")


def lint(text: str) -> list[str]:
    return [p for p in BANNED if re.search(p, text, re.I)]


def submit_text(res: dict) -> tuple[str, str]:
    s = res.get("submission") or {}
    if res["decision"] != "ready" or s.get("kind") in (None, "none"):
        return "", ""
    lines = []
    if s["kind"] in ("pr", "issue"):
        if s.get("target_file"):
            lines.append(f"File: {s['target_file']}")
        if s.get("section"):
            lines.append(f"Section: {s['section']}")
        if s.get("entry"):
            lines += ["Entry (one line):", s["entry"]]
        if s.get("body"):
            lines += ["", f"{s['kind'].upper()} body:", s["body"]]
    else:
        lines.append(f"Name: {s.get('title') or 'Trina AX'}")
        if s.get("tagline"):
            lines.append(f"Tagline: {s['tagline']}")
        if s.get("body"):
            lines += ["Description:", s["body"]]
        if s.get("extra"):
            lines += ["", s["extra"]]
    if s.get("notes"):
        lines += ["", f"Note: {s['notes']}"]
    return s.get("title", ""), "\n".join(lines).strip()


# ---------- research ----------

def discover(known: list[dict], n: int, model: str | None) -> list[dict]:
    excl = sorted({c["name"] for c in known} | {c["link"] for c in known} | set(ALREADY_DONE_BY_TRINA))
    prompt = (f"Today is {TODAY}. Find {n} NEW places to list this project, not in the exclusion list.\n"
              "Mix: GitHub awesome-lists for Claude Code, Codex, AI coding agents, AI agents/agent platforms,\n"
              "self-hosted software, MCP clients, LLM apps/UIs, team AI/ChatGPT alternatives; plus web\n"
              "directories of open-source/self-hosted alternatives and AI tools that list for free.\n"
              "Prefer ones likely to accept a new, small, AI-built project; include big ones even if they\n"
              "may have thresholds (the next step checks rules).\n\n"
              f"{PROJECT}\n# EXCLUSION LIST (already covered)\n" + "\n".join(f"- {e}" for e in excl))
    out = ask_claude(SYSTEM_DISCOVER, prompt, DISCOVER_SCHEMA, model, tools="WebFetch,WebSearch")
    have = {make_id(c["link"]) for c in known} | set(ALREADY_DONE_BY_TRINA)
    new, seen = [], set()
    for c in out["candidates"]:
        cid = make_id(c["link"])
        if cid in have or cid in seen:
            continue
        seen.add(cid)
        new.append({**c, "id": cid, "agency": ""})
    return new


def check_rules(c: dict, ctx: str, model: str | None) -> dict:
    prompt = (f"Today is {TODAY}.\nCandidate: {c['name']} ({c['type']})\nLink: {c['link']}\n"
              f"Where to submit (may be outdated): {c['where_to_submit']}\nWhy it may fit: {c['why']}\n"
              + (f"An agency checked this on 20 Nov and wrote: {c['agency_rule']}\n" if c.get("agency_rule") else "")
              + f"\n{ctx}")
    res = ask_claude(SYSTEM_RULES, prompt, RULE_SCHEMA, model, tools="WebFetch,WebSearch")
    title, text = submit_text(res)
    problems = problems_of(res)
    if problems:  # one retry with the problems named
        res = ask_claude(SYSTEM_RULES, prompt + "\n\nYour previous answer had these problems, fix them: " + "; ".join(problems),
                         RULE_SCHEMA, model, tools="WebFetch,WebSearch")
    return res


def problems_of(res: dict) -> list[str]:
    title, text = submit_text(res)
    bad = lint(f"{title}\n{text}")
    tag = (res.get("submission") or {}).get("tagline", "")
    return ([f"banned wording {', '.join(bad)}"] if bad else []) + ([f"tagline is {len(tag)} chars (max 100)"] if len(tag) > 100 else [])


def cmd_research(a) -> None:
    if a.only:  # re-check some rows of the last run; no discovery
        data = json.loads(OUT.read_text())
        keep = set(a.only.split(","))
        ctx = context()
        with cf.ThreadPoolExecutor(a.workers) as ex:
            futs = {ex.submit(check_rules, {**it, "where_to_submit": it["where_to_submit"]}, ctx, a.model): it
                    for it in data["items"] if it["id"] in keep}
            for f in cf.as_completed(futs):
                futs[f]["research"] = f.result()
                print(f"  {futs[f]['research']['decision']:5} {futs[f]['id']}", file=sys.stderr)
        OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return
    agency = load_agency()
    print(f"agency list: {len(agency)} rows", file=sys.stderr)
    cands: list[dict] = []
    for r in agency:
        if not r["link"].startswith("http"):
            continue
        if r["section"] == "main" and AGENCY_DONE.match(r["status"].strip()):
            continue  # already submitted or listed by the agency
        if r["section"] != "main" and not any(k.lower() in (r["name"] + r["link"]).lower() for k in RECHECK):
            continue
        cands.append({"id": make_id(r["link"]), "type": r["type"], "name": r["name"], "link": r["link"],
                      "where_to_submit": r["where"] or r["link"], "why": r["why"] or r["rule"],
                      "agency": agency_note(r), "agency_rule": f"{r['rule']} {r['notes']}".strip()})
    # LibHunt / StackShare are in one combined agency row; add them as their own candidates
    for name, link in (("LibHunt", "https://www.libhunt.com"), ("StackShare", "https://stackshare.io")):
        cands.append({"id": make_id(link), "type": "Directory", "name": name, "link": link, "where_to_submit": link,
                      "why": "Developer tool directory.", "agency": "Yes: page did not load (agency)", "agency_rule": ""})
    known = [{"name": r["name"], "link": r["link"]} for r in agency if r["link"]]
    new = discover(known + cands, a.new, a.model)
    print(f"seeded {len(cands)} from the agency list, discovered {len(new)} new", file=sys.stderr)
    cands += new

    ctx = context()
    results = []
    with cf.ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(check_rules, c, ctx, a.model): c for c in cands}
        for f in cf.as_completed(futs):
            c = futs[f]
            try:
                res = f.result()
            except Exception as e:  # keep the row; a person checks it by hand
                res = {"decision": "wait", "verified": False, "rule": f"Research failed: {e}"[:300], "source_url": "",
                       "wait_until": "", "where_to_submit": c["where_to_submit"], "submission": {"kind": "none"}}
            print(f"  {res['decision']:5} {'ok ' if res['verified'] else 'NV '} {c['id']}", file=sys.stderr)
            results.append({**{k: v for k, v in c.items() if k != "agency_rule"}, "research": res})

    order = {"ready": 0, "wait": 1, "skip": 2}
    results.sort(key=lambda r: (order[r["research"]["decision"]], r["type"], r["name"].lower()))
    OUT.write_text(json.dumps({"researched": TODAY, "items": results}, ensure_ascii=False, indent=2) + "\n")
    counts = {d: sum(r["research"]["decision"] == d for r in results) for d in order}
    print(f"wrote {OUT}: {len(results)} items {counts}", file=sys.stderr)


# ---------- sheet ----------

def row_for(it: dict) -> list[str]:
    res = it["research"]
    title, text = submit_text(res)
    rule = res["rule"].strip()
    if res["decision"] == "wait" and res.get("wait_until"):
        rule += f" Wait until: {res['wait_until']}."
    if res.get("source_url"):
        rule += f"\nSource: {res['source_url']} (read {TODAY})"
    if not res["verified"]:
        rule = "NOT VERIFIED: " + rule
    problems = problems_of(res)
    notes = "FIX FIRST: " + "; ".join(problems) if problems else ""
    return [it["id"], it["type"], it["name"], it["link"], res.get("where_to_submit") or it["where_to_submit"],
            res["decision"].capitalize(), rule, title, text, it.get("agency") or "No",
            DEFAULT_STATUS[res["decision"]], "", notes]


def ensure_tab(sid: str) -> int:
    meta = gws("sheets", "spreadsheets", "get", params={"spreadsheetId": sid, "fields": "sheets.properties"})
    for s in meta.get("sheets", []):
        if s["properties"]["title"] == TAB:
            return s["properties"]["sheetId"]
    rep = gws("sheets", "spreadsheets", "batchUpdate", params={"spreadsheetId": sid}, body={"requests": [
        {"addSheet": {"properties": {"title": TAB, "gridProperties": {"frozenRowCount": 1}}}}]})
    tab_id = rep["replies"][0]["addSheet"]["properties"]["sheetId"]
    dark = {"red": .07, "green": .09, "blue": .06}
    st = chr(ord("A") + KEEP["Status"])
    reqs = [{"updateDimensionProperties": {"range": {"sheetId": tab_id, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                                           "properties": {"pixelSize": w}, "fields": "pixelSize"}}
            for i, w in enumerate([190, 110, 200, 230, 230, 80, 380, 240, 520, 200, 90, 200, 220])]
    reqs += [
        {"repeatCell": {"range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"backgroundColor": dark, "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}}}},
                        "fields": "userEnteredFormat(textFormat,backgroundColor)"}},
        {"repeatCell": {"range": {"sheetId": tab_id, "startRowIndex": 1},
                        "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
                        "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}},
        {"setDataValidation": {"range": {"sheetId": tab_id, "startRowIndex": 1, "startColumnIndex": KEEP["Status"], "endColumnIndex": KEEP["Status"] + 1},
                               "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in STATUSES]},
                                        "strict": False, "showCustomUi": True}}},
        {"addConditionalFormatRule": {"index": 0, "rule": {"ranges": [{"sheetId": tab_id, "startRowIndex": 1}],
                                      "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f'=OR(${st}2="Submitted",${st}2="Listed")'}]},
                                                      "format": {"backgroundColor": {"red": .86, "green": .96, "blue": .88}}}}}},
        {"addConditionalFormatRule": {"index": 1, "rule": {"ranges": [{"sheetId": tab_id, "startRowIndex": 1}],
                                      "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f'=${st}2="Skipped"'}]},
                                                      "format": {"textFormat": {"foregroundColor": {"red": .55, "green": .55, "blue": .55}}}}}}},
        {"addConditionalFormatRule": {"index": 2, "rule": {"ranges": [{"sheetId": tab_id, "startRowIndex": 1, "startColumnIndex": 6, "endColumnIndex": 7}],
                                      "booleanRule": {"condition": {"type": "TEXT_STARTS_WITH", "values": [{"userEnteredValue": "NOT VERIFIED"}]},
                                                      "format": {"backgroundColor": {"red": 1, "green": .87, "blue": .87}}}}}},
        {"setBasicFilter": {"filter": {"range": {"sheetId": tab_id, "startRowIndex": 0, "endColumnIndex": len(HEADER)}}}},
    ]
    gws("sheets", "spreadsheets", "batchUpdate", params={"spreadsheetId": sid}, body={"requests": reqs})
    return tab_id


def merge_rows(new: list[list[str]], existing: list[list[str]]) -> list[list[str]]:
    """Keep Status / Submitted link / Notes a person filled; keep rows for IDs no longer researched."""
    old = {}
    for r in existing[1:]:
        if r and r[0]:
            old[r[0]] = r + [""] * (len(HEADER) - len(r))
    out, ids = [], set()
    for r in new:
        ids.add(r[0])
        prev = old.get(r[0])
        if prev:
            for col in KEEP.values():
                if prev[col].strip():
                    r[col] = prev[col]
        out.append(r)
    out += [r for i, r in old.items() if i not in ids]
    return out


def cmd_push(a) -> None:
    data = json.loads(OUT.read_text())
    sid = a.sheet_id
    ensure_tab(sid)
    existing = gws("sheets", "spreadsheets", "values", "get",
                   params={"spreadsheetId": sid, "range": f"{TAB}!A1:M"}).get("values", [])
    rows = merge_rows([row_for(it) for it in data["items"]], existing)
    gws("sheets", "spreadsheets", "values", "clear", params={"spreadsheetId": sid, "range": f"{TAB}!A1:M"})
    gws("sheets", "spreadsheets", "values", "update",
        params={"spreadsheetId": sid, "range": f"{TAB}!A1", "valueInputOption": "RAW"},
        body={"values": [HEADER] + rows})
    print(f"wrote {len(rows)} row(s) to {TAB} (kept Status/link/Notes on {sum(1 for r in existing[1:] if r)} existing row(s))", file=sys.stderr)
    print(f"https://docs.google.com/spreadsheets/d/{sid}/edit")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("research")
    r.add_argument("--model", help="Claude model alias, e.g. opus or sonnet")
    r.add_argument("--new", type=int, default=20, help="how many new candidates to discover")
    r.add_argument("--workers", type=int, default=6)
    r.add_argument("--only", help="re-research only these IDs from config/lists.json (no discovery)")
    p = sub.add_parser("push")
    p.add_argument("--sheet-id", default=SHEET_ID)
    a = ap.parse_args()
    {"research": cmd_research, "push": cmd_push}[a.cmd](a)


if __name__ == "__main__":
    main()
