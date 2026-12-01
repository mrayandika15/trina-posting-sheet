"""Builds the Marketing Board's JSON from the Content Plan sheet and the AI watch. Read only: nothing here writes anywhere."""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
SHEET_ID = json.loads((ROOT / "config" / "automation.json").read_text())["sheet_id"]
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"
WATCH_STATE = ROOT / "app" / "data" / "watch" / "state.json"
QUESTIONS = ROOT / "app" / "data" / "questions" / "active.json"
KST = dt.timezone(dt.timedelta(hours=9))
ENGINES = (("claude", "Claude"), ("chatgpt", "ChatGPT"), ("gemini", "Gemini"), ("google", "Google"))
TABS = ("Content Plan", "Actions", "List tracker")

Fetch = Callable[[str], list]  # tab name -> rows of cell values


def table(values: list, key: str) -> list:
    """Rows under the first row that contains `key`, as dicts by header. Blank rows are skipped."""
    for i, row in enumerate(values):
        if key in row:
            head = [h.strip() for h in row]
            out = []
            for r in values[i + 1:]:
                if any(str(c).strip() for c in r):
                    out.append({h: (r[j].strip() if j < len(r) else "") for j, h in enumerate(head) if h})
            return out
    return []


def https(url: str) -> str:
    return url if re.match(r"^https?://", url or "", re.I) else ""


def posts(values: list) -> list:
    out = []
    for r in table(values, "Topic"):
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", r.get("Date", "")):
            continue
        out.append({
            "id": r.get("ID") or f"{r['Date']}-{r.get('Channel', '')}-{r.get('Time (KST)', '')}",
            "date": r["Date"], "time": r.get("Time (KST)", ""), "channel": r.get("Channel", ""),
            "where": r.get("Where", ""), "pillar": r.get("Pillar", ""),
            "topic": r.get("Topic", ""), "title": r.get("Title", ""), "status": r.get("Status") or "Draft",
            "live_link": https(r.get("Live link", "")),
        })
    return sorted(out, key=lambda p: (p["date"], p["time"]))


def actions(values: list) -> list:
    return [{
        "id": r.get("ID", ""), "found": r.get("Found", ""), "type": r.get("Type", ""),
        "recommendation": r.get("Recommendation", ""), "why": r.get("Why", ""), "link": https(r.get("Link", "")),
        "status": r.get("Status") or "New", "done_link": https(r.get("Done link", "")),
    } for r in table(values, "Recommendation") if r.get("ID")]


def lists(values: list) -> list:
    out = []
    for r in table(values, "Status"):
        if not re.fullmatch(r"\d+", r.get("#", "")):
            continue
        out.append({"num": int(r["#"]), "name": r.get("Name", ""), "type": re.sub(r"\s*\(.*", "", r.get("Type", "")),
                    "link": https(r.get("Link", "")), "status": r.get("Status") or "Not started",
                    "size": r.get("List size", "")})
    return out


def week_start(now: dt.datetime) -> dt.datetime:
    """The AI watch's check week starts Monday 09:00 KST."""
    d = now - dt.timedelta(days=now.weekday())
    start = d.replace(hour=9, minute=0, second=0, microsecond=0)
    return start - dt.timedelta(days=7) if start > now else start


def _at(s: Optional[str]) -> Optional[dt.datetime]:
    try:
        return dt.datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def _domain(url: str) -> str:
    m = re.match(r"^https?://(?:www\.)?([^/:?#]+)", url or "", re.I)
    return m.group(1).lower() if m else ""


def _latest(hist: dict, key: str, start: dt.datetime, end: Optional[dt.datetime] = None) -> Optional[dict]:
    """The newest answer without an error for one question and engine, inside [start, end)."""
    for o in reversed(hist.get(key) or []):
        at = _at(o.get("at"))
        if o.get("error") or not at or at < start or (end and at >= end):
            continue
        return o
    return None


def _hit(key: str, o: dict) -> bool:
    return o.get("rank") is not None if key == "google" else bool(o.get("mentioned"))


def _week(state: dict, questions: list, start: dt.datetime, current: bool) -> dict:
    """AI results for one check week: the newest answer per question and engine inside [start, start + 7 days)."""
    hist = state.get("history") or {}
    end = start + dt.timedelta(days=7)
    engines, named, competitors, sources = [], {}, {}, {}
    for key, name in ENGINES:
        checked = mentioned = 0
        for q in questions:
            ok = _latest(hist, f"{q['id']}|{key}", start, end)
            if not ok:
                continue
            checked += 1
            if key == "google":  # Google's organic results are a ranking, not an AI answer: kept out of who/what AI cites
                if _hit(key, ok):
                    mentioned += 1
                    named.setdefault(q["id"], {"id": q["id"], "question": q["prompt"], "engines": []})["engines"].append(name)
                continue
            for c in set(ok.get("competitors") or []):
                competitors[c] = competitors.get(c, 0) + 1
            cited = {_domain(s.get("url", "")) for s in ok.get("sources") or []}
            for d in cited - {""}:
                sources[d] = sources.get(d, 0) + 1
            if _hit(key, ok):
                mentioned += 1
                named.setdefault(q["id"], {"id": q["id"], "question": q["prompt"], "engines": []})["engines"].append(name)
        info = (state.get("engines") or {}).get(key) or {} if current else {}
        engines.append({"key": key, "engine": name, "checked": checked, "questions": len(questions),
                        "mentioned": mentioned, "failing_since": info.get("failing_since") or ""})
    top = lambda d, n: [{"name": k, "answers": v} for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]
    return {"week_start": start.isoformat(), "engines": engines, "named": list(named.values()),
            "competitors": top(competitors, 8), "sources": top(sources, 8), "suggestions": suggestions(state, start, end)}


SOURCES = ["Google", "ChatGPT", "Gemini", "Claude"]
LEVELS = ["High", "Medium", "Low"]


def suggestions(state: dict, start: dt.datetime, end: dt.datetime) -> dict:
    """Recommendations logged that week (the Actions tab rows, so the count matches "New suggestions"), by where they were found and by priority. One found on
    Google and cited by ChatGPT counts once in each source row, and once in the totals."""
    from automation.watch import card_meta  # noqa: PLC0415  (same rules as the room cards)
    rows = {src: dict.fromkeys(LEVELS, 0) for src in SOURCES}
    total, by_level = 0, dict.fromkeys(LEVELS, 0)
    for key, act in (state.get("actions") or {}).items():
        at = _at(act.get("sent_at") or act.get("found"))  # the Actions tab's Found column is when the row was logged
        if not at or not (start <= at < end):
            continue
        card = {"key": key, "kind": "rec", "lines": [act.get("line", "")], "level": act.get("level"),
                "found_on": act.get("found_on")}
        level, found = card_meta(card)
        level = level if level in LEVELS else "Medium"
        total += 1
        by_level[level] += 1
        for src in {f.split(" #")[0] for f in found} & set(SOURCES):
            rows[src][level] += 1
    return {"total": total, "by_level": by_level,
            "by_source": [{"source": src, **rows[src]} for src in SOURCES]}


def ai(state: dict, questions: list, now: dt.datetime) -> dict:
    """This week's AI results, plus every earlier check week (up to 12) for the week filter and the trend."""
    start = week_start(now)
    hist = state.get("history") or {}
    weeks = sorted({week_start(at) for v in hist.values() for o in v if (at := _at(o.get("at")))} | {start})[-12:]
    by_week = {w.date().isoformat(): _week(state, questions, w, w == start) for w in weeks}
    trend = [{"week": k, "checked": sum(e["checked"] for e in v["engines"] if e["key"] != "google"),
              "named": sum(e["mentioned"] for e in v["engines"] if e["key"] != "google")} for k, v in by_week.items()]
    trend = [t for t in trend if t["checked"]]
    return {**by_week[start.date().isoformat()], "weeks": by_week, "trend": trend,
            "last_look": state.get("last_look") or ""}


def build(fetch: Fetch, state: Optional[dict], questions: Optional[list], now: Optional[dt.datetime] = None) -> dict:
    now = now or dt.datetime.now(KST)
    out = {"generated_at": now.isoformat(timespec="seconds"), "today": now.date().isoformat(), "sheet_url": SHEET_URL,
           "posts": [], "actions": [], "lists": [], "ai": None, "errors": {}}
    for tab, key, fn in (("Content Plan", "posts", posts), ("Actions", "actions", actions), ("List tracker", "lists", lists)):
        try:
            out[key] = fn(fetch(tab))
        except Exception as e:  # noqa: BLE001  one tab failing must not blank the board
            out["errors"][key] = f"Couldn't read the {tab} tab: {str(e)[:160]}"
    if state is None or questions is None:
        out["errors"]["ai"] = "The AI watch's data isn't readable right now."
    else:
        out["ai"] = ai(state, questions, now)
    return out


def read_local() -> tuple:
    try:
        state = json.loads(WATCH_STATE.read_text())
        questions = [q for q in json.loads(QUESTIONS.read_text()) if q.get("id") and q.get("prompt")]
        return state, questions
    except (OSError, ValueError):
        return None, None
