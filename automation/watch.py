"""AI watch: keeps an eye on Trina AX's AI visibility and community threads, like a person checking a few times a day.

  python3 -m automation.watch tick                       (launchd, every 15 minutes: decides by itself whether to look)
  python3 -m automation.watch look --dry-run [--force]   (look now, print the cards, send and append nothing)
  python3 -m automation.watch status

A look is small: up to 2 Google searches (stalest prompts first), collect finished ChatGPT/Gemini snapshots, trigger
one 4-prompt batch when none is pending, read the newest Claude answers file. When something is worth acting on it
logs a row in the sheet's Actions tab and sends a recommendation card to the Trina AX room.

The questions come from config/prompts.json or, with "questions_source": "sheet", the Questions tab
(automation/questions.py). Each look also keeps new phrasing people use (signals) and, when enough has come in,
lets automation.questions swap a few questions.

It never posts, comments, votes or replies in communities. The one thing it sends outside is the outreach email
(automation/outreach.py): after a Get listed card, one short email to that site, asking it to include Trina AX.
Cards have no owner.
Keys stay on main-server: every call runs there over `ssh -o BatchMode=yes`, reading the key on the server.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import datetime as dt
import fcntl
import hashlib
import json
import os
import random
import re
import shlex
import subprocess
import sys
import traceback
import urllib.parse
from pathlib import Path
from typing import Callable, Iterator, Optional

from automation import state as atomic
from automation.notify import KST, SHEET_ID, SHEET_URL, NotifyError, _one_line, send_card
from automation.outreach import http_fetch, resend_mail
from automation.reply_drafts import run_voice
from automation.policy import ROOT

CFG = json.loads((ROOT / "config" / "watch.json").read_text())
PROMPTS_FILE = ROOT / "config" / "prompts.json"
BRIEF_FILE = ROOT / "config" / "brief.md"
MENTIONS = ROOT / "app" / "data" / "ai-mentions"
DATA = ROOT / "app" / "data" / "watch"
STATE_FILE = DATA / "state.json"

HEADER = ["ID", "Found", "Type", "Recommendation", "Why", "Link", "Status", "Done link", "Notes"]
STATUSES = ["New", "Doing", "Done", "Skipped"]
AI_ENGINES = ("chatgpt", "gemini", "claude")
ENGINES = ("google",) + AI_ENGINES
ENGINE_NAME = {"google": "Google", "chatgpt": "ChatGPT", "gemini": "Gemini", "claude": "Claude"}
DATASETS = {"chatgpt": ("gd_chatgpt_visibility_v1", "https://chatgpt.com/"),
            "gemini": ("gd_gemini_visibility_v1", "https://gemini.google.com/app")}
REC_TYPES = {"thread": "Reply in a thread", "listed": "Get listed", "page": "Write a page"}
# lower sorts first: bot problems and hot threads go out before anything else
PRIORITY = {"problem": 0, "hot": 1, "win": 2, "lost": 3, "thread": 4, "remind": 5, "listed": 6, "page": 7,
            "surge": 8, "score": 9, "questions": 10}
TRINA = re.compile(r"trina", re.I)
SNAPSHOT_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
DISCLOSURE = 'Suggested: a helpful reply that starts with "I work on Trina AX".'
SEARCH_NOTE = "Link is a search for this title; the exact thread link was hidden by Google."
PAGE_SEARCH_NOTE = "Link is a search for this page; Google hid its exact address."

GOOGLE_SH = ('K=$(grep ^API_KEY= ~/google-search-api/.env | cut -d= -f2-); '
             'curl -s -m 240 -w "\\n%{http_code}" -X POST -H "Authorization: Bearer $K" '
             '-H "Content-Type: application/json" --data @- http://127.0.0.1:8012/v1/search')

Remote = Callable[[str, str], tuple]   # (shell script run on main-server, stdin) -> (http_status, body)
Gws = Callable[..., dict]
Claude = Callable[[str, str, dict], dict]


class RemoteError(RuntimeError):
    """main-server could not be reached. The message never holds a key."""


# ---------------------------------------------------------------- outside world (all replaceable in tests)

def aiv_sh(method: str, path: str) -> str:
    data = '-H "Content-Type: application/json" --data @- ' if method == "POST" else ""
    return ('K=$(grep ^API_KEY= ~/ai-visibility-automation/.env | cut -d= -f2-); '
            f'curl -s -m 60 -w "\\n%{{http_code}}" -X {method} -H "Authorization: Bearer $K" {data}'
            f'"http://127.0.0.1:8010{path}"')


def ssh_remote(script: str, stdin: str = "") -> tuple:
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", CFG["ssh_host"], script],
                           input=stdin, capture_output=True, text=True, timeout=330)
    except subprocess.TimeoutExpired:
        raise RemoteError("ssh to main-server timed out") from None
    if r.returncode == 255:
        raise RemoteError(f"ssh to main-server failed: {r.stderr.strip()[-160:]}")
    body, _, code = r.stdout.rpartition("\n")
    try:
        return int(code.strip()), body
    except ValueError:
        return 0, r.stdout[-300:]


def gws_call(*args: str, params: Optional[dict] = None, body: Optional[dict] = None) -> dict:
    from automation.sheets import gws as _gws  # noqa: PLC0415
    return _gws(*args, params=params, body=body)


def claude_json(system: str, prompt: str, schema: dict, timeout: Optional[int] = None) -> dict:
    cmd = [*shlex.split(os.environ.get("CLAUDE_CMD", "claude")), "-p", prompt, "--system-prompt", system,
           "--tools", "", "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
           "--json-schema", json.dumps(schema)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout or CFG["claude_timeout_s"], cwd=str(ROOT),
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(f"claude exited {r.returncode}: {(r.stderr or r.stdout)[-300:]}")
    out = json.loads(r.stdout)
    if out.get("is_error") or not isinstance(out.get("structured_output"), dict):
        raise RuntimeError(f"claude returned no structured output: {str(out.get('result'))[:200]}")
    return out["structured_output"]


# ---------------------------------------------------------------- small helpers

def iso(t: dt.datetime) -> str:
    return t.astimezone(KST).isoformat(timespec="seconds")


def parse(s: Optional[str]) -> Optional[dt.datetime]:
    try:
        return dt.datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def kst_day(t: dt.datetime) -> str:
    return t.astimezone(KST).date().isoformat()


def host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def on(domain: str, suffixes) -> bool:
    d = (domain or "").lower().removeprefix("www.")
    return any(d == s or d.endswith("." + s) for s in suffixes)


def norm_url(url: str) -> str:
    p = urllib.parse.urlparse(url.strip())
    return f"{(p.hostname or '').lower().removeprefix('www.')}{p.path.rstrip('/')}"


def norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def is_ours(url: str) -> bool:
    d, path = host(url), urllib.parse.urlparse(url).path.lower()
    return on(d, ["trina.app"]) or (d == "github.com" and path.startswith("/trina-app/"))


def _pattern(term: str) -> str:
    tail = r"(?!\s+(?:of|that|is|was)\b)" if term == "notion" else ""
    return r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])" + tail


COMPETITOR_RE = {name: re.compile("|".join(_pattern(t) for t in terms), re.I) for name, terms in CFG["competitors"].items()}


def competitors_in(text: str) -> list:
    return [name for name, rx in COMPETITOR_RE.items() if rx.search(text or "")]


def age_days(age: str, today: dt.date) -> Optional[float]:
    """Google's "2 hours ago" / "3 days ago" / "Nov 20, 2026" as days, or None."""
    age = (age or "").strip()
    m = re.match(r"(\d+)\+?\s+(minute|min|hour|hr|day|week|month|year)s?\s+ago", age, re.I)
    if m:
        unit = {"minute": 1 / 1440, "min": 1 / 1440, "hour": 1 / 24, "hr": 1 / 24, "day": 1, "week": 7, "month": 30,
                "year": 365}[m.group(2).lower()]
        return int(m.group(1)) * unit
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return float((today - dt.datetime.strptime(age.replace(".", ""), fmt).date()).days)
        except ValueError:
            continue
    return None


def idem(key: str) -> str:
    return hashlib.sha256(f"ai-watch\0{key}".encode()).hexdigest()


def outreach_thread(key: str) -> str:
    from automation.outreach import thread_key  # noqa: PLC0415
    return thread_key(key)


def short_hash(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:10]


def google_search_url(query: str) -> str:
    return "https://www.google.com/search?q=" + urllib.parse.quote(query)


# ---------------------------------------------------------------- state

def empty_state() -> dict:
    return {"looks": [], "history": {}, "pending": [], "batches": {}, "engines": {}, "triggered": {}, "fit": {},
            "actions": {}, "queue": [], "expired": {}, "sent": [], "problems": {}, "score": None,
            "claude_file": "", "next_id": 1, "signals": []}


def load_state(path: Path = None) -> dict:
    p = Path(path or STATE_FILE)
    try:
        data = json.loads(p.read_text())
    except FileNotFoundError:
        return empty_state()
    except (OSError, ValueError):  # starting empty would re-send every recommendation
        raise RuntimeError(f"{p} is unreadable. Fix or remove it, then run again.") from None
    if not isinstance(data, dict):
        raise RuntimeError(f"{p} is not a JSON object. Fix or remove it, then run again.")
    return {**empty_state(), **data}


@contextlib.contextmanager
def run_lock(path: Path = None) -> Iterator[bool]:
    """Non-blocking: a second tick while a look is still running just skips."""
    p = Path(path or STATE_FILE).with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def latest_ok(hist: list) -> Optional[dict]:
    return next((o for o in reversed(hist or []) if not o.get("error")), None)


def as_of(hist: list, when: dt.datetime) -> Optional[dict]:
    """The newest good observation made at or before `when`."""
    return next((o for o in reversed(hist or []) if not o.get("error") and parse(o["at"]) <= when), None)


# ---------------------------------------------------------------- observations

def google_obs(data: dict, at: str) -> dict:
    results = []
    for r in (data.get("organic") or [])[:10]:
        results.append({k: str(r.get(k) or "")[:300] for k in ("title", "domain", "site", "url", "age", "snippet", "shown_url")}
                       | {"position": int(r.get("position") or len(results) + 1)})
    # Only the 10 organic results count. Google's AI Overview / AI Mode is left out on purpose (CTO, 2026-11-26):
    # the AI side of Google is measured through Gemini itself.
    rank = next((r["position"] for r in results
                 if TRINA.search(" ".join([r["title"], r["domain"], r["url"], r["shown_url"], r["snippet"]]))), None)
    blob = " ".join(f"{r['title']} {r['snippet']}" for r in results)
    return {"at": at, "rank": rank, "mentioned": rank is not None,
            "cited": any(is_ours(r["url"]) or on(r["domain"], ["trina.app"]) for r in results),
            "competitors": competitors_in(blob), "results": results}


def answer_obs(at: str, answer: str, sources: list, mentioned: Optional[bool] = None,
               cited: Optional[bool] = None, extra_competitors=()) -> dict:
    sources = [{"title": str(s.get("title") or "")[:200], "url": str(s.get("url") or "")} for s in sources or []][:25]
    blob = " ".join([answer or ""] + [f"{s['title']} {s['url']}" for s in sources])
    found = competitors_in(blob)
    names = [n for n in CFG["competitors"] if n in found or n in extra_competitors]
    return {"at": at, "mentioned": bool(TRINA.search(blob)) if mentioned is None else bool(mentioned),
            "cited": any(is_ours(s["url"]) for s in sources) if cited is None else bool(cited),
            "competitors": names, "sources": sources}


def strip_tracking(url: str) -> str:
    """ChatGPT adds ?utm_source=chatgpt.com to every citation; links in cards should be the plain page."""
    p = urllib.parse.urlparse(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
    return urllib.parse.urlunparse(p._replace(query=urllib.parse.urlencode(query)))


def record_sources(rec: dict) -> list:
    out, seen = [], set()
    for c in list(rec.get("citations") or []) + sorted(rec.get("links_attached") or [], key=lambda x: x.get("position") or 0):
        url = strip_tracking(c.get("url") or "")
        if url and url not in seen:
            seen.add(url)
            out.append({"title": c.get("title") or c.get("text") or "", "url": url})
    return out


# ---------------------------------------------------------------- the watcher

class Watch:
    def __init__(self, remote: Remote = ssh_remote, gws: Gws = gws_call, send: Callable = send_card,
                 claude: Claude = claude_json, now: Callable[[], dt.datetime] = None, rng: random.Random = None,
                 state_file: Path = None, mentions_dir: Path = None, prompts: list = None, out=None,
                 questions_dir: Path = None, fetch: Callable = http_fetch, mail: Callable = resend_mail,
                 voice: Callable = run_voice):
        self.remote, self.gws, self.send, self.claude = remote, gws, send, claude
        self.fetch, self.mail, self.voice = fetch, mail, voice
        self._now = now or (lambda: dt.datetime.now(KST))
        self.rng = rng or random.Random()
        self.state_file = Path(state_file or STATE_FILE)
        self.mentions_dir = Path(mentions_dir or MENTIONS)
        self.questions_dir = questions_dir
        if prompts is None:
            from automation import questions  # noqa: PLC0415  (questions imports this module)
            prompts = questions.active_prompts(gws=gws, data_dir=questions_dir)
        self.prompts = prompts
        self.out = out or sys.stdout
        self.dry = False
        self.events, self.report = [], {"google": [], "snapshots": [], "triggered": [], "claude": "", "events": [], "sheet": "",
                                        "signals": []}

    def now(self) -> dt.datetime:
        return self._now().astimezone(KST)

    def say(self, line: str = "") -> None:
        print(line, file=self.out)

    def save(self, state: dict) -> None:
        if not self.dry:
            atomic._write(self.state_file, state)

    # ---- when to look

    def in_hours(self, t: dt.datetime) -> bool:
        start, end = CFG["look_hours_kst"]
        return start <= t.hour < end

    def should_look(self, state: dict, t: dt.datetime) -> tuple:
        if not self.in_hours(t):
            return False, "outside 09:00-21:00 KST"
        last = parse(state.get("last_look"))
        if self.checks_left(state, t):  # the weekly check is running: look on every tick, check_gap_minutes apart
            if last and t - last < dt.timedelta(minutes=CFG["check_gap_minutes"]):
                return False, "weekly check running; too soon since the last look"
            return True, "weekly check"
        if last and t - last < dt.timedelta(minutes=CFG["min_gap_minutes"]):
            return False, "too soon since the last look"
        chance = CFG["look_chance"]["weekend" if t.weekday() >= 5 else "weekday"]
        if self.rng.random() >= chance:
            return False, "not this time"
        return True, "looking"

    def next_eligible(self, state: dict) -> dt.datetime:
        t = self.now()
        last = parse(state.get("last_look"))
        if last:
            gap = CFG["check_gap_minutes"] if self.checks_left(state, t) else CFG["min_gap_minutes"]
            t = max(t, last + dt.timedelta(minutes=gap))
        start, end = CFG["look_hours_kst"]
        if t.hour >= end:
            t = (t + dt.timedelta(days=1)).replace(hour=start, minute=0, second=0, microsecond=0)
        elif t.hour < start:
            t = t.replace(hour=start, minute=0, second=0, microsecond=0)
        return t

    # ---- entry points

    def tick(self) -> int:
        with run_lock(self.state_file) as mine:
            if not mine:
                return 0
            state = load_state(self.state_file)
            go, _why = self.should_look(state, self.now())
            if not go:
                return 0
            return self._look(state, dry=False)

    def look(self, dry: bool = False, force: bool = False, only: Optional[str] = None) -> int:
        with run_lock(self.state_file) as mine:
            if not mine:
                self.say("another look is running; try again in a few minutes")
                return 0
            state = load_state(self.state_file)
            if not force:
                go, why = self.should_look(state, self.now())
                if not go:
                    self.say(f"no look: {why} (use --force to look anyway)")
                    return 0
            return self._look(state, dry=dry, only=only)

    def _look(self, state: dict, dry: bool, only: Optional[str] = None) -> int:
        self.dry = dry
        if dry:
            state = copy.deepcopy(state)
        t = self.now()
        self.report = {"google": [], "snapshots": [], "triggered": [], "claude": "", "events": [], "sheet": "", "signals": []}
        state["last_look"] = iso(t)
        state["looks"] = [x for x in state["looks"] if parse(x) > t - dt.timedelta(days=14)] + [iso(t)]
        self.save(state)
        sheet = None
        try:
            self.gather(state, t)
            sheet = self.read_sheet()
            self.plan(state, t, sheet)
            self.save(state)
            delivered = self.deliver(state, t, sheet, only=only)
            code = 1 if any(d["status"] == "failed" for d in delivered) else 0
        except Exception as e:  # noqa: BLE001  (a crashing look must still be reported to the room)
            traceback.print_exc()
            sheet = None  # a crashed look sends no outreach email
            self.add_problem(state, t, "crash", f"A look crashed: {type(e).__name__}: {str(e)[:160]}",
                             "Nothing was checked this time. It tries again on the next look.")
            delivered = self.deliver(state, t, None, kinds=("update",))
            code = 1
        state["sent"] = [s for s in state["sent"] if parse(s["at"]) > t - dt.timedelta(days=30)]
        self.save(state)
        try:
            note = self.weekly_report(state, t)
        except Exception as e:  # noqa: BLE001  (the weekly report must never break a look)
            note = f"weekly report skipped: {_one_line(f'{type(e).__name__}: {e}', 160)}"
        if note:
            self.report["events"].append(note)
        try:
            from automation import outreach  # noqa: PLC0415
            self.report["events"] += outreach.run(self, state, t, sheet)
        except Exception as e:  # noqa: BLE001  (outreach must never break a look)
            self.report["events"].append(f"outreach skipped: {_one_line(f'{type(e).__name__}: {e}', 160)}")
        try:
            from automation import reply_drafts  # noqa: PLC0415
            self.report["events"] += reply_drafts.run(self, state, t, sheet)
        except Exception as e:  # noqa: BLE001  (reply drafts must never break a look)
            self.report["events"].append(f"reply drafts skipped: {_one_line(f'{type(e).__name__}: {e}', 160)}")
        self.maybe_refresh(state, t)
        self.save(state)
        self.print_look(t, state, delivered, dry)
        return code

    # ---- gathering

    def gather(self, state: dict, t: dt.datetime) -> None:
        self.events = []
        self.search_google(state, t)
        self.collect_snapshots(state, t)
        self.trigger_batches(state, t)
        self.import_claude(state, t)
        for engine in AI_ENGINES[:2]:
            info = state["engines"].get(engine) or {}
            since = parse(info.get("failing_since"))
            if since and t - since > dt.timedelta(hours=CFG["engine_problem_hours"]):
                hours = int((t - since).total_seconds() // 3600)
                self.add_problem(state, t, f"engine-{engine}",
                                 f"{ENGINE_NAME[engine]} answers have failed for {hours} hours. "
                                 f"Last error: {_one_line(info.get('last_error'), 160)}",
                                 f"The watch keeps going without {ENGINE_NAME[engine]}. Check the AI Visibility API on main-server.")

    def week_start(self, t: dt.datetime) -> dt.datetime:
        """Start of this check week: the last check_weekday at check_start_hour_kst (Monday 09:00 KST)."""
        d = t - dt.timedelta(days=(t.weekday() - CFG["check_weekday"]) % 7)
        start = d.replace(hour=CFG["check_start_hour_kst"], minute=0, second=0, microsecond=0)
        return start - dt.timedelta(days=7) if start > t else start

    def unchecked(self, state: dict, engine: str, t: dt.datetime) -> list:
        """Questions without a good answer from this engine since the week started. Without weekly_check: all of them."""
        if not CFG.get("weekly_check"):
            return list(self.prompts)
        start = self.week_start(t)

        def done(p):
            ok = latest_ok(state["history"].get(f"{p['id']}|{engine}"))
            return bool(ok and parse(ok["at"]) >= start)
        return [p for p in self.prompts if not done(p)]

    def to_check(self, state: dict, engine: str, t: dt.datetime, n: int) -> list:
        left = {p["id"] for p in self.unchecked(state, engine, t)}
        return [p for p in self.stalest(state, engine, len(self.prompts)) if p["id"] in left][:n]

    def checks_left(self, state: dict, t: dt.datetime) -> bool:
        """True while the weekly check still has Google or AI questions to ask (a paused Gemini doesn't count)."""
        if not CFG.get("weekly_check") or t < self.week_start(t) or "history" not in state:
            return False
        engines = ["google"] + [e for e in CFG["ai_engines"] if not (e == "gemini" and self.gemini_paused(state, t))]
        return any(self.unchecked(state, e, t) for e in engines)

    def stalest(self, state: dict, engine: str, n: int) -> list:
        def last(p):
            hist = state["history"].get(f"{p['id']}|{engine}") or []
            return hist[-1]["at"] if hist else ""
        order = {p["id"]: i for i, p in enumerate(self.prompts)}
        return sorted(self.prompts, key=lambda p: (last(p), order[p["id"]]))[:n]

    def ingest(self, state: dict, pid: str, engine: str, obs: dict) -> None:
        key = f"{pid}|{engine}"
        hist = state["history"].setdefault(key, [])
        prev = latest_ok(hist)
        hist.append(obs)
        del hist[:-CFG["history_per_prompt"]]
        if obs.get("error") or prev is None:
            return
        name = ENGINE_NAME[engine]
        if engine == "google":
            if prev.get("rank") is None and obs.get("rank") is not None:
                self.events.append(("win", pid, engine, f"Google: Trina AX now ranks #{obs['rank']}"))
            elif prev.get("rank") is not None and obs.get("rank") is None:
                self.events.append(("lost", pid, engine, f"Google: Trina AX dropped out of the top 10 (was #{prev['rank']})"))
            return
        if obs["cited"] and not prev.get("cited"):
            self.events.append(("win", pid, engine, f"{name} now cites a Trina AX page"))
        elif obs["mentioned"] and not prev.get("mentioned"):
            self.events.append(("win", pid, engine, f"{name} now mentions Trina AX"))
        elif prev.get("mentioned") and not obs["mentioned"]:
            self.events.append(("lost", pid, engine, f"{name} no longer mentions Trina AX"))

    def google_picks(self, state: dict, t: dt.datetime) -> tuple:
        """Which questions to search on Google in this look, and why ("weekly" or "daily"). Monday's weekly check comes
        first. On the other days, once every question has this week's result, a few more searches a day
        (daily_google_searches), stalest result first, find community threads while they are still fresh."""
        n = CFG["google_searches_per_look"]
        weekly = self.to_check(state, "google", t, n)
        if weekly or not CFG.get("weekly_check") or not CFG.get("daily_google_searches"):
            return weekly, "weekly"
        if t.date() == self.week_start(t).date():
            return [], "daily"  # the check's own day already searched everything
        used = (state.get("daily_searches") or {}).get("n", 0) if (state.get("daily_searches") or {}).get("day") == kst_day(t) else 0
        left = CFG["daily_google_searches"] - used
        return (self.stalest(state, "google", min(n, left)) if left > 0 else []), "daily"

    def search_google(self, state: dict, t: dt.datetime) -> None:
        picks, why = self.google_picks(state, t)
        for p in picks:
            try:
                code, body = self.remote(GOOGLE_SH, json.dumps({"query": p["prompt"], "hl": "en", "gl": "us"}))
            except RemoteError as e:
                self.report["google"].append(f"{p['id']}: {e}")
                self.add_problem(state, t, "ssh", str(e), "No checks ran. Check that main-server is up and reachable.")
                return
            data = _json(body)
            if code == 429:
                detail = (data.get("detail") or {}) if isinstance(data.get("detail"), dict) else {}
                status = detail.get("status") or "busy"
                self.report["google"].append(f"{p['id']}: not now ({status}, retry in {detail.get('retry_after_s', '?')} s)")
                if status in ("cooldown", "blocked"):
                    self.add_problem(state, t, f"google-{status}",
                                     f"The Google search API is in {status} "
                                     f"for about {int(detail.get('retry_after_s') or 0) // 60} more minutes.",
                                     "Google checks are skipped until it clears. Nothing to do unless it repeats tomorrow.")
                return  # 429 means "not now": never retry in a loop
            if code != 200 or data.get("status") != "ok":
                self.report["google"].append(f"{p['id']}: error (HTTP {code})")
                return
            obs = google_obs(data, iso(t))
            self.ingest(state, p["id"], "google", obs)
            if why == "daily":
                d = state.get("daily_searches") or {}
                state["daily_searches"] = {"day": kst_day(t), "n": (d.get("n", 0) if d.get("day") == kst_day(t) else 0) + 1}
            for q in data.get("related") or []:
                self.add_signal(state, t, q, "google related", p["id"])
            self.report["google"].append(
                f"{'daily ' if why == 'daily' else ''}{p['id']} \"{_one_line(p['prompt'], 70)}\": {len(obs['results'])} results"
                + (" (cached)" if data.get("cached") else "")
                + f", Trina {'#' + str(obs['rank']) if obs['rank'] else 'not in top 10'}"
                + (f", competitors {', '.join(obs['competitors'])}" if obs["competitors"] else ""))

    def aiv(self, method: str, path: str, body: Optional[dict] = None) -> tuple:
        code, text = self.remote(aiv_sh(method, path), json.dumps(body) if body is not None else "")
        return code, _json(text)

    def note_batch(self, state: dict, engine: str, at: str, ok: int, failed: int, error: str) -> None:
        batches = state["batches"].setdefault(engine, [])
        batches.append({"at": at, "ok": ok, "failed": failed, "error": error[:200]})
        del batches[:-6]
        info = state["engines"].setdefault(engine, {})
        if ok:
            info.update(failing_since=None, last_ok=at)
        else:
            info["failing_since"] = info.get("failing_since") or at
            info["last_error"] = error[:200]

    def collect_snapshots(self, state: dict, t: dt.datetime) -> None:
        keep = []
        for pend in state["pending"]:
            engine, sid = pend["engine"], pend["snapshot_id"]
            old = t - parse(pend["at"]) > dt.timedelta(hours=CFG["snapshot_give_up_hours"])
            try:
                code, prog = self.aiv("GET", f"/datasets/v3/progress/{sid}")
                status = prog.get("status") if code == 200 else None
                if code == 404 and "not found" in str(prog.get("detail", "")).lower():
                    # The API keeps snapshots in memory: after a restart this one is gone for good. Drop it now (not after
                    # snapshot_give_up_hours), so the next look asks again; it is not the engine's failure.
                    self.report["snapshots"].append(f"{engine} {sid}: gone from the API (restarted?), asking again")
                    continue
                if status in ("ready", "partial", "failed"):
                    code, snap = self.aiv("GET", f"/datasets/v3/snapshot/{sid}?format=json")
                    if code == 200:
                        self.read_snapshot(state, t, pend, snap)
                        continue
            except RemoteError as e:
                self.add_problem(state, t, "ssh", str(e), "No checks ran. Check that main-server is up and reachable.")
                keep.append(pend)
                continue
            if old:
                self.note_batch(state, engine, pend["at"], 0, len(pend["prompt_ids"]), f"snapshot {sid} never finished")
                self.report["snapshots"].append(f"{engine} {sid}: gave up after {CFG['snapshot_give_up_hours']} h")
                continue
            self.report["snapshots"].append(f"{engine} {sid}: still {status or f'unreadable (HTTP {code})'}")
            keep.append(pend)
        state["pending"] = keep

    def read_snapshot(self, state: dict, t: dt.datetime, pend: dict, snap: dict) -> None:
        engine = pend["engine"]
        records = {r.get("index"): r for r in snap.get("records") or []}
        fails = {f.get("index"): f for f in snap.get("failures") or []}
        whole = (snap.get("error") or {}).get("message") or f"snapshot {snap.get('status')}"
        ok, errors = 0, []
        for i, pid in enumerate(pend["prompt_ids"]):
            rec = records.get(i)
            if rec and (rec.get("answer_text") or "").strip():
                ok += 1
                self.ingest(state, pid, engine, answer_obs(iso(t), rec.get("answer_text", ""), record_sources(rec)))
                for q in rec.get("web_search_queries") or []:
                    self.add_signal(state, t, q, f"{ENGINE_NAME[engine]} search", pid)
            else:
                f = fails.get(i) or {}
                err = f"{f.get('kind')}: {f.get('message')}" if f else (f"empty answer" if rec else f"no record: {whole}")
                errors.append(err)
                self.ingest(state, pid, engine, {"at": iso(t), "error": err[:300]})
        self.note_batch(state, engine, pend["at"], ok, len(errors), errors[0] if errors else "")
        self.report["snapshots"].append(f"{engine} {pend['snapshot_id']}: {ok} answers, {len(errors)} failed"
                                        + (f" ({_one_line(errors[0], 90)})" if errors else ""))

    def gemini_paused(self, state: dict, t: dt.datetime) -> bool:
        last = (state["batches"].get("gemini") or [])[-CFG["gemini_skip_after_failed_batches"]:]
        if len(last) < CFG["gemini_skip_after_failed_batches"] or any(b["ok"] for b in last):
            return False
        tried = parse(state["triggered"].get("gemini"))
        return bool(tried and kst_day(tried) == kst_day(t))  # retry a failing Gemini at most once a day

    def trigger_batches(self, state: dict, t: dt.datetime) -> None:
        if state["pending"]:
            return
        for engine in CFG["ai_engines"]:
            if engine == "gemini" and self.gemini_paused(state, t):
                self.report["triggered"].append("gemini: paused (failed every answer in the last 2 batches; retries once a day)")
                continue
            dataset, url = DATASETS[engine]
            chosen = self.to_check(state, engine, t, CFG["ai_batch_size"])
            if not chosen:
                self.report["triggered"].append(f"{engine}: every question already checked this week")
                continue
            if len(chosen) < CFG["ai_batch_size"]:  # the API takes batches of at least 4: top up with the stalest others
                ids = {p["id"] for p in chosen}
                chosen += [p for p in self.stalest(state, engine, len(self.prompts))
                           if p["id"] not in ids][:CFG["ai_batch_size"] - len(chosen)]
            ids = [p["id"] for p in chosen]
            if self.dry:
                self.report["triggered"].append(f"{engine}: would trigger {', '.join(ids)} (dry run)")
                continue
            body = {"input": [{"url": url, "prompt": p["prompt"], "hl": "en", "country": "US"} for p in chosen]}
            state["triggered"][engine] = iso(t)
            try:
                code, out = self.aiv("POST", f"/datasets/v3/trigger?dataset_id={dataset}&mode=batch", body)
            except RemoteError as e:
                self.add_problem(state, t, "ssh", str(e), "No checks ran. Check that main-server is up and reachable.")
                return
            sid = str(out.get("snapshot_id") or "")
            if 200 <= code < 300 and SNAPSHOT_ID.match(sid):
                state["pending"].append({"engine": engine, "snapshot_id": sid, "prompt_ids": ids, "at": iso(t)})
                self.report["triggered"].append(f"{engine}: {sid} for {', '.join(ids)}")
            else:
                err = f"trigger HTTP {code}: {_one_line(json.dumps(out.get('detail', out)), 150)}"
                self.note_batch(state, engine, iso(t), 0, len(ids), err)
                self.report["triggered"].append(f"{engine}: {err}")

    def import_claude(self, state: dict, t: dt.datetime) -> None:
        files = sorted(self.mentions_dir.glob("20??-??-??.json")) if self.mentions_dir.exists() else []
        if not files:
            self.report["claude"] = "no Claude answers file yet"
            return
        newest = files[-1]
        if newest.stem <= state.get("claude_file", ""):
            self.report["claude"] = f"{newest.name} already read"
            return
        data = json.loads(newest.read_text())
        at = f"{data.get('date') or newest.stem}T09:00:00+09:00"
        n = 0
        aliases = CFG["competitor_aliases"]
        for r in data.get("results") or []:
            if r.get("engine", "claude") != "claude" or not r.get("prompt_id"):
                continue
            if r.get("error"):
                self.ingest(state, r["prompt_id"], "claude", {"at": at, "error": str(r["error"])[:300]})
                continue
            names = [aliases.get(c, c) for c in r.get("competitors") or []]
            self.ingest(state, r["prompt_id"], "claude",
                        answer_obs(at, r.get("answer_excerpt", ""), r.get("sources") or [], r.get("mentioned"),
                                   r.get("cited"), names))
            n += 1
        state["claude_file"] = newest.stem
        self.report["claude"] = f"read {newest.name}: {n} answers"

    # ---- the sheet

    def read_sheet(self) -> Optional[dict]:
        """{id: row dict} from the Actions tab ({} if the tab does not exist yet), or None if it could not be read."""
        try:
            meta = self.gws("sheets", "spreadsheets", "get",
                            params={"spreadsheetId": SHEET_ID, "fields": "sheets(properties(sheetId,title,index))"})
            titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
            if CFG["tab"] not in titles:
                self.report["sheet"] = "Actions tab not created yet"
                return {}
            values = self.gws("sheets", "spreadsheets", "values", "get",
                              params={"spreadsheetId": SHEET_ID, "range": f"'{CFG['tab']}'!A:I"}).get("values", [])
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            self.report["sheet"] = f"could not read the Actions tab: {_one_line(str(e), 160)}"
            return None
        rows = {}
        for raw in values[1:]:
            row = dict(zip(HEADER, [str(c).strip() for c in raw] + [""] * (len(HEADER) - len(raw))))
            if re.match(r"^A-\d+$", row["ID"]):
                rows[row["ID"]] = row
        self.report["sheet"] = f"Actions tab: {len(rows)} rows"
        return rows

    def ensure_tab(self) -> None:
        meta = self.gws("sheets", "spreadsheets", "get",
                        params={"spreadsheetId": SHEET_ID, "fields": "sheets(properties(sheetId,title,index))"})
        sheets = [s["properties"] for s in meta.get("sheets", [])]
        if any(s["title"] == CFG["tab"] for s in sheets):
            return
        sid = max(s["sheetId"] for s in sheets) + 1 if sheets else 1
        self.gws("sheets", "spreadsheets", "batchUpdate", params={"spreadsheetId": SHEET_ID},
                 body={"requests": tab_requests(sid, len(sheets))})
        self.gws("sheets", "spreadsheets", "values", "update",
                 params={"spreadsheetId": SHEET_ID, "range": f"'{CFG['tab']}'!A1:I1", "valueInputOption": "RAW"},
                 body={"values": [HEADER]})

    def append_row(self, row: list) -> None:
        self.gws("sheets", "spreadsheets", "values", "append",
                 # OVERWRITE fills the next empty pre-formatted row; INSERT_ROWS would add a row styled like the header
                 params={"spreadsheetId": SHEET_ID, "range": f"'{CFG['tab']}'!A:I", "valueInputOption": "RAW",
                         "insertDataOption": "OVERWRITE"},
                 body={"values": [row]})

    # ---- deciding what is worth a card

    def latest(self, state: dict, pid: str, engine: str) -> Optional[dict]:
        return latest_ok(state["history"].get(f"{pid}|{engine}"))

    def threads(self, state: dict) -> dict:
        """Community threads in the latest Google top 10, best rank per thread."""
        out = {}
        for p in self.prompts:
            g = self.latest(state, p["id"], "google")
            for r in (g or {}).get("results", []):
                where = thread_where(r)
                if not where:
                    continue
                key = "thread:" + (norm_url(r["url"]) if r["url"] else f"{r['domain']}:{norm_title(clean_title(r['title']))}")
                if key not in out or r["position"] < out[key]["position"]:
                    out[key] = {**r, "where": where, "pid": p["id"], "prompt": p["prompt"], "checked": g["at"]}
        return out

    def listable(self, domain: str) -> bool:
        return bool(domain) and not on(domain, CFG["community_domains"] + CFG["competitor_domains"] + CFG["not_listable_domains"])

    def pages(self, state: dict) -> dict:
        """Non-community pages cited by AI answers or ranking in Google's top 3, and whether any of it mentions Trina."""
        out = {}
        for p in self.prompts:
            for engine in AI_ENGINES:
                o = self.latest(state, p["id"], engine)
                for s in (o or {}).get("sources", []):
                    if not s["url"].startswith("http") or not self.listable(host(s["url"])):
                        continue
                    pg = out.setdefault("listed:" + norm_url(s["url"]), _page(s["url"], s["title"], host(s["url"])))
                    pg["ai"].setdefault(p["id"], []).append(engine)
                    pg["trina"] |= o["mentioned"]
            g = self.latest(state, p["id"], "google")
            for r in (g or {}).get("results", [])[:CFG["listed_google_top"]]:
                if not self.listable(r["domain"]):
                    continue
                key = "listed:" + (norm_url(r["url"]) if r["url"] else f"{r['domain']}:{norm_title(r['title'])}")
                pg = out.setdefault(key, _page(r["url"], r["title"], r["domain"]))
                pg["google"][p["id"]] = r["position"]
                pg["trina"] |= bool(TRINA.search(f"{r['title']} {r['snippet']}"))
        # a Google result whose address was hidden: borrow it from an AI citation on the same site with the same title
        known = {k: v for k, v in out.items() if v["url"]}
        for v in out.values():
            if not v["url"]:
                twin = next((k for k in known.values() if k["domain"] == v["domain"]
                             and norm_title(k["title"])[:30] and norm_title(k["title"])[:30] in norm_title(v["title"])), None)
                if twin:
                    v["url"] = twin["url"]
        return {k: v for k, v in out.items() if not v["trina"] and (v["google"] or ai_worth_listing(v))}

    def gaps(self, state: dict) -> dict:
        """Prompts where every engine with data names competitors but not Trina, and Google's top 5 has no neutral page."""
        out = {}
        for p in self.prompts:
            latest = {e: self.latest(state, p["id"], e) for e in ENGINES}
            have = {e: o for e, o in latest.items() if o}
            if "google" not in have or len(have) < 2:
                continue
            if not all(o["competitors"] and not o["mentioned"] for o in have.values()):
                continue
            top = have["google"]["results"][:CFG["page_google_top"]]
            if any(self.listable(r["domain"]) for r in top):
                continue
            names = [n for n in CFG["competitors"] if any(n in o["competitors"] for o in have.values())]
            out["page:" + p["id"]] = {"pid": p["id"], "prompt": p["prompt"], "engines": list(have), "names": names,
                                      "top": [r["domain"] for r in top]}
        return out

    def plan(self, state: dict, t: dt.datetime, sheet: Optional[dict]) -> None:
        queued = {c["key"] for c in state["queue"]}
        fresh = []

        def known(key: str, window_days: Optional[int] = None) -> bool:
            if key in queued:
                return True
            for store in (state["actions"], state["expired"]):
                hit = store.get(key)
                if hit:
                    when = parse(hit["found"] if isinstance(hit, dict) else hit)
                    if window_days is None or (when and t - when < dt.timedelta(days=window_days)):
                        return True
            return False

        links_in_sheet = {(r["Type"], r["Link"]) for r in (sheet or {}).values()}

        # 1. reply in a thread
        threads = self.threads(state)
        todo = {}
        for k, v in threads.items():
            days = age_days(v.get("age", ""), t.date())
            if days is not None and days > CFG["thread_max_age_days"]:
                continue  # Reddit archives threads after about 6 months; an old thread is not worth a reply
            if not known(k) and (REC_TYPES["thread"], thread_link(v)[0]) not in links_in_sheet:
                todo[k] = (v, days is not None and days <= CFG["hot_max_age_days"])
        verdicts = self.judge(state, {k: v for k, (v, _) in todo.items() if k not in state["fit"] and cheap_fit(v)})
        for key, (th, hot) in todo.items():
            verdict = verdicts.get(key) or state["fit"].get(key)
            if verdict and verdict.get("fit"):
                fresh.append(thread_card(key, th, verdict, hot, t))
                if key in verdicts:
                    self.add_signal(state, t, clean_title(th["title"]), "thread", th["pid"])

        # 2. get listed
        for key, pg in self.pages(state).items():
            if not known(key) and (REC_TYPES["listed"], page_link(pg)[0]) not in links_in_sheet:
                fresh.append(listed_card(key, pg, self.prompts, t))

        # 3. write a page
        for key, gap in self.gaps(state).items():
            if known(key, CFG["write_page_repeat_days"]):
                continue
            last = state["actions"].get(key)
            if last and (sheet or {}).get(last.get("id"), {}).get("Status", "New") != "New":
                continue  # Doing, Done or Skipped: someone has dealt with it
            fresh.append(page_card(key, gap, t))

        # 4. reminders: still New after 2 days and still relevant, once
        pages, gaps = self.pages(state), self.gaps(state)
        for key, act in state["actions"].items():
            if not act.get("sent_at") or act.get("reminded") or sheet is None:
                continue
            row = sheet.get(act["id"])
            if not row or row["Status"] != "New" or f"remind:{key}" in queued:
                continue
            if t - parse(act["sent_at"]) < dt.timedelta(days=CFG["reminder_after_days"]):
                continue
            still = (threads.get(key) and f"still ranks #{threads[key]['position']} on Google") \
                or (key in pages and "still cited or ranking, still without Trina AX") \
                or (key in gaps and "competitors are still named and Trina AX is not")
            if still:
                fresh.append(reminder_card(key, act, still, t))

        # 5-6. wins and losses from this look
        score = self.score(state)
        for kind, label in (("win", "Win"), ("lost", "Lost")):
            evs = [e for e in self.events if e[0] == kind]
            if evs:
                fresh.append(change_card(kind, label, evs, self.prompts, score, t))
                self.report["events"] += [f"{label}: {e[3]} ({e[1]})" for e in evs]

        # 7. competitor surge
        for name, pids in self.surges(state, t).items():
            key = f"surge:{name}"
            last = parse((state["actions"].get(key) or {}).get("found") or state["problems"].get(key))
            if key in queued or (last and t - last < dt.timedelta(days=CFG["surge_lookback_days"])):
                continue
            state["problems"][key] = iso(t)
            fresh.append(surge_card(key, name, pids, self.prompts, t))

        # 8. score changed (only when the numbers moved and no win/lost card already says so)
        before = state.get("score")
        if before is None:
            state["score"] = score
        elif _score_key(before) != _score_key(score):
            if not self.events:
                fresh.append(score_card(score, before, t))
            state["score"] = score

        state["queue"] += fresh

    def judge(self, state: dict, cands: dict) -> dict:
        """One Claude call for all new candidate threads. On failure nothing is judged (and nothing is sent unjudged)."""
        if not cands:
            return {}
        keys = list(cands)
        items = [{"n": i + 1, "title": clean_title(c["title"]), "where": c["where"], "snippet": c["snippet"][:300],
                  "found_by_searching": c["prompt"]} for i, c in enumerate(cands.values())]
        prompt = ("Decide for each thread whether someone from the Trina AX team should leave one genuinely helpful "
                  "reply in it.\n\n# THREADS\n" + json.dumps(items, ensure_ascii=False, indent=1))
        try:
            out = self.claude(fit_system(), prompt, FIT_SCHEMA)
        except Exception as e:  # noqa: BLE001
            self.report["events"].append(f"fit check failed, {len(keys)} thread(s) skipped this time: {_one_line(str(e), 120)}")
            return {}
        verdicts = {}
        for item in out.get("items") or []:
            try:
                key = keys[int(item["n"]) - 1]
            except (KeyError, ValueError, IndexError, TypeError):
                continue
            verdicts[key] = {"fit": bool(item.get("fit")), "why": _one_line(item.get("why"), 140),
                             "angle": _one_line(item.get("angle"), 160), "at": iso(self.now())}
        state["fit"].update(verdicts)
        return verdicts

    def score(self, state: dict) -> dict:
        per = {}
        for e in AI_ENGINES:
            obs = [o for o in (self.latest(state, p["id"], e) for p in self.prompts) if o]
            per[e] = [sum(o["mentioned"] for o in obs), len(obs)]
        google = sorted(p["id"] for p in self.prompts if (self.latest(state, p["id"], "google") or {}).get("rank"))
        cited = sum(1 for p in self.prompts for e in AI_ENGINES if (self.latest(state, p["id"], e) or {}).get("cited"))
        return {"mentioned": sum(v[0] for v in per.values()), "answers": sum(v[1] for v in per.values()),
                "cited": cited, "google_top10": google, "engines": per}

    def surges(self, state: dict, t: dt.datetime) -> dict:
        ago = t - dt.timedelta(days=CFG["surge_lookback_days"])
        out = {}
        for name in CFG["competitors"]:
            pids = []
            for p in self.prompts:
                hists = [state["history"].get(f"{p['id']}|{e}") for e in AI_ENGINES]
                then = [as_of(h, ago) for h in hists if h]
                then = [o for o in then if o]
                if not then or any(name in o["competitors"] for o in then):
                    continue
                if any(name in (latest_ok(h) or {}).get("competitors", []) for h in hists if h):
                    pids.append(p["id"])
            if len(pids) >= CFG["surge_min_prompts"]:
                out[name] = pids
        return out

    def add_problem(self, state: dict, t: dt.datetime, kind: str, what: str, effect: str) -> None:
        key = f"problem:{kind}:{kst_day(t)}"
        if key in state["problems"]:
            return  # once per problem per day
        state["problems"][key] = iso(t)
        state["problems"] = {k: v for k, v in state["problems"].items() if parse(v) > t - dt.timedelta(days=30)}
        state["queue"].append({"key": key, "kind": "update", "prio": PRIORITY["problem"], "created": iso(t),
                               "title": f"Bot problem: {what.split('. ')[0].rstrip('.')}",
                               "lines": [f"What: {what}", f"Effect: {effect}"], "link": SHEET_URL})

    # ---- signals: new phrasing people use, for automation.questions

    def add_signal(self, state: dict, t: dt.datetime, text: object, kind: str, pid: str) -> None:
        """Keep a phrasing once (normalized), skip our own questions and anything naming Trina; keep the newest 200."""
        text = _one_line(text, 200) if isinstance(text, str) else ""
        key = norm_title(text)
        if len(key) < 8 or len(key.split()) < 2 or TRINA.search(text):
            return
        known = {norm_title(s["text"]) for s in state["signals"]} | {norm_title(p["prompt"]) for p in self.prompts}
        if key in known:
            return
        state["signals"].append({"text": text, "kind": kind, "pid": pid, "at": iso(t), "used": None})
        del state["signals"][:-CFG["signals_keep"]]
        self.report["signals"].append(f"{kind}: \"{_one_line(text, 80)}\"")

    def maybe_refresh(self, state: dict, t: dt.datetime) -> None:
        """At the end of a look: let automation.questions swap a few questions when it is due. Never crashes a look."""
        try:
            from automation import questions  # noqa: PLC0415
            due, why = questions.refresh_due(state, questions.load_qstate(self.questions_dir), t)
            if not due:
                return
            if self.dry:
                self.report["events"].append("questions refresh due (dry run: skipped)")
                return
            q = questions.Questions(gws=self.gws, claude=self.claude, now=self.now, data_dir=self.questions_dir,
                                    watch_state=self.state_file, out=self.out)
            card = q.refresh(state)
            if card:
                state["queue"].append(card)
                self.report["events"].append(f"questions refreshed: {card['title']}")
        except Exception as e:  # noqa: BLE001  (a refresh problem must never break the watcher)
            self.report["events"].append(f"questions refresh skipped: {_one_line(f'{type(e).__name__}: {e}', 160)}")

    # ---- sending

    def deliver(self, state: dict, t: dt.datetime, sheet: Optional[dict], only: Optional[str] = None,
                kinds=("rec", "update")) -> list:
        """Send what pacing allows, oldest-priority first. Each step is saved, so a crash cannot send twice."""
        done, keep = [], []
        for c in state["queue"]:
            if t - parse(c["created"]) > dt.timedelta(days=CFG["queue_max_days"]):
                if c["kind"] == "rec":
                    state["expired"][c["key"]] = iso(t)
                    if c.get("action"):
                        state.setdefault("missed", []).append({
                            "at": iso(t), "key": c["key"], "type": c["action"]["type"], "line": c["lines"][0],
                            "link": c["link"], "strength": c.get("strength", 0),
                            "level": card_meta(c)[0], "found_on": card_meta(c)[1]})
                done.append({"status": "dropped (older than 3 days)", "card": c})
            else:
                keep.append(c)
        state["queue"] = keep
        state["missed"] = [m for m in state.get("missed", []) if parse(m["at"]) > t - dt.timedelta(days=21)]
        today = [s for s in state["sent"] if kst_day(parse(s["at"])) == kst_day(t)]
        recs = [s for s in today if s["kind"] == "rec"]
        updates = [s for s in today if s["kind"] == "update"]
        last_rec = max((parse(s["at"]) for s in state["sent"] if s["kind"] == "rec"), default=None)
        for c in sorted(state["queue"], key=queue_order):
            why = ""
            if c["kind"] not in kinds:
                why = "waiting"
            elif only and c["key"] != only:
                why = "not chosen (--only)"
            elif not self.in_hours(t):
                why = "night: waits for the next look after 09:00 KST"
            elif c["kind"] == "rec" and len(recs) >= CFG["rec_cards_per_day"]:
                why = f"daily cap of {CFG['rec_cards_per_day']} recommendations reached"
            elif c["kind"] == "rec" and last_rec and t - last_rec < dt.timedelta(minutes=CFG["rec_gap_minutes"]) \
                    and not c.get("hot"):
                why = "less than 2 h since the last recommendation"
            elif c["kind"] == "update" and len(updates) >= CFG["update_cards_per_day"]:
                why = f"daily cap of {CFG['update_cards_per_day']} updates reached"
            elif c["kind"] == "rec" and sheet is None:
                why = "Actions tab unreadable, so it cannot be logged yet"
            if why:
                done.append({"status": f"queued: {why}", "card": c})
                continue
            status = self.send_one(state, t, c, sheet)
            done.append({"status": status, "card": c})
            if status.startswith(("sent", "would send")):
                entry = {"at": iso(t), "kind": c["kind"], "key": c["key"]}
                state["sent"].append(entry)
                (recs if c["kind"] == "rec" else updates).append(entry)
                if c["kind"] == "rec":
                    last_rec = t
        return done

    def send_one(self, state: dict, t: dt.datetime, c: dict, sheet: dict) -> str:
        """Log the row first (so the card can name it), then send. The row id is saved before the append, and the
        append is skipped when the tab already has that id, so a crash or a failed card never adds a second row."""
        if c.get("action") and self.dry:
            c.setdefault("id", next_id(state, sheet, peek=True))
        elif c.get("action"):
            new_row = not c.get("id")
            try:
                if new_row:
                    c["id"] = next_id(state, sheet)
                    self.save_queue_id(state, c)
                if c["id"] not in sheet:
                    self.ensure_tab()
                    self.append_row([c["id"], t.strftime("%Y-%m-%d %H:%M"), c["action"]["type"],
                                     c["action"]["recommendation"], c["action"]["why"], c["link"], "New", "", ""])
                    sheet[c["id"]] = {"ID": c["id"], "Status": "New", "Type": c["action"]["type"], "Link": c["link"]}
            except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
                self.save(state)
                return f"failed: could not log the row ({_one_line(str(e), 120)})"
            act = state["actions"].get(c["key"])
            if not act or act.get("id") != c["id"]:
                level, found = card_meta(c)
                state["actions"][c["key"]] = {"id": c["id"], "type": c["action"]["type"], "found": c["created"],
                                              "line": c["lines"][0], "link": c["link"], "sent_at": None,
                                              "level": level, "found_on": found,
                                              **({"angle": c["angle"]} if c.get("angle") else {})}
            self.save(state)
        title, text, link = render(c)
        if self.dry:
            return "would send"
        try:
            level, found = card_meta(c)
            # an action's card opens its own thread, so the outreach email can be reported under it
            thread = {"thread": outreach_thread(c["key"])} if c.get("action") else {}
            status = self.send(title, text, link, idem=idem(f"{c['key']}|{c.get('id', '')}"), **thread,
                               **({"priority": level.lower(), "labels": found} if level and CFG.get("room_badges") else {}))
        except NotifyError as e:
            self.save(state)
            return f"failed: {e} (kept in the queue, retried on the next allowed look)"
        state["queue"] = [q for q in state["queue"] if q["key"] != c["key"]]
        if c["key"] in state["actions"]:
            state["actions"][c["key"]]["sent_at"] = iso(t)
        if c["key"].startswith("remind:"):
            state["actions"][c["key"][7:]]["reminded"] = iso(t)
        self.save(state)
        return f"sent (HTTP {status})"

    def save_queue_id(self, state: dict, c: dict) -> None:
        """Remember the row id before appending, so a crash after the append re-uses it instead of adding a duplicate."""
        for q in state["queue"]:
            if q["key"] == c["key"]:
                q["id"] = c["id"]
        state["next_id"] = int(c["id"][2:]) + 1
        self.save(state)

    # ---- weekly report

    def weekly_report(self, state: dict, t: dt.datetime) -> str:
        """Once per check week, one card with the week's AI numbers and a link to the Marketing Board. It goes out at the
        first look after every working engine has answered every question, or weekly_report_after_hours after the week
        started if something is still missing (a stuck engine must not hold the report back)."""
        if not (CFG.get("weekly_report") and CFG.get("weekly_check")) or not self.in_hours(t):
            return ""
        start = self.week_start(t)
        week = start.date().isoformat()
        if state.get("weekly_report") == week:
            return ""
        from board import data as board  # noqa: PLC0415  (the board reads the same state; only needed here)
        ai = board.ai(state, self.prompts, t)
        engines = ai["engines"]
        if not any(e["checked"] for e in engines):
            return ""
        done = all(e["checked"] >= e["questions"] or e["failing_since"] for e in engines)
        if not done and t - start < dt.timedelta(hours=CFG.get("weekly_report_after_hours", 30)):
            return ""
        since = start - dt.timedelta(days=7)
        missed = sorted((m for m in state.get("missed", []) if since <= parse(m["at"]) < start + dt.timedelta(days=1)
                         and m["key"] not in state["actions"]), key=lambda m: (-m["strength"], m["at"]))
        title, text = weekly_card(ai, start, CFG["board_url"], missed)
        if self.dry:
            return f"would send the weekly report: {title}"
        try:
            self.send(title, text, CFG["board_url"], idem=idem(f"weekly:{week}"))
        except NotifyError as e:
            return f"weekly report not sent, tries again on the next look: {e}"
        state["weekly_report"] = week
        self.save(state)
        return f"weekly report sent: {title}"

    # ---- output

    def print_look(self, t: dt.datetime, state: dict, delivered: list, dry: bool) -> None:
        r = self.report
        self.say(f"{t.strftime('%Y-%m-%d %H:%M')} KST look{' (dry run: nothing sent, appended or saved)' if dry else ''}")
        for line in r["google"] or ["no Google search"]:
            self.say(f"  google    {line}")
        for line in r["snapshots"]:
            self.say(f"  snapshot  {line}")
        for line in r["triggered"]:
            self.say(f"  trigger   {line}")
        self.say(f"  claude    {r['claude']}")
        self.say(f"  sheet     {r['sheet']}")
        for line in r["signals"]:
            self.say(f"  signal    {line}")
        for line in r["events"]:
            self.say(f"  note      {line}")
        s = self.score(state)
        self.say(f"  score     Trina AX in {s['mentioned']} of {s['answers']} latest AI answers, "
                 f"{len(s['google_top10'])} prompt(s) in Google's top 10")
        for d in delivered:
            c = d["card"]
            title, text, link = render(c)
            self.say(f"--- [{d['status']}] key={c['key']}")
            self.say(title)
            self.say(text)
            self.say(f"(link) {link}")
        if not delivered:
            self.say("no cards")

    def status(self) -> int:
        state = load_state(self.state_file)
        t = self.now()
        today = [s for s in state["sent"] if kst_day(parse(s["at"])) == kst_day(t)]
        looks = [x for x in state["looks"] if kst_day(parse(x)) == kst_day(t)]
        self.say(f"now          {t.strftime('%Y-%m-%d %H:%M')} KST")
        self.say(f"last look    {state.get('last_look') or 'never'} ({len(looks)} today)")
        nxt = self.next_eligible(state)
        chance = CFG["look_chance"]["weekend" if nxt.weekday() >= 5 else "weekday"]
        if self.checks_left(state, t):
            self.say(f"next look    {nxt.strftime('%Y-%m-%d %H:%M')} KST (weekly check running: every {CFG['check_gap_minutes']} minutes)")
        else:
            self.say(f"next look    eligible from {nxt.strftime('%Y-%m-%d %H:%M')} KST, then a {chance:.0%} chance per 15-minute tick")
        self.say(f"cards today  {sum(s['kind'] == 'rec' for s in today)}/{CFG['rec_cards_per_day']} recommendations, "
                 f"{sum(s['kind'] == 'update' for s in today)}/{CFG['update_cards_per_day']} updates")
        for p in state["pending"]:
            self.say(f"pending      {p['engine']} {p['snapshot_id']} ({', '.join(p['prompt_ids'])}) since {p['at']}")
        if not state["pending"]:
            self.say("pending      no AI snapshots")
        for e, info in sorted(state["engines"].items()):
            if info.get("failing_since"):
                self.say(f"failing      {e} since {info['failing_since']}: {_one_line(info.get('last_error'), 120)}")
        for c in sorted(state["queue"], key=queue_order):
            self.say(f"queued       {c['key']} ({c['kind']}, since {c['created']}){' row ' + c['id'] if c.get('id') else ''}: "
                     f"{_one_line(c['title'], 90)}")
        if not state["queue"]:
            self.say("queued       nothing")
        covered = {e: sum(1 for p in self.prompts if latest_ok(state["history"].get(f"{p['id']}|{e}"))) for e in ENGINES}
        self.say("coverage     " + ", ".join(f"{ENGINE_NAME[e]} {n}/{len(self.prompts)}" for e, n in covered.items()))
        if CFG.get("weekly_check"):
            n = len(self.prompts)
            week = {e: n - len(self.unchecked(state, e, t)) for e in ENGINES}
            self.say(f"this week    since {self.week_start(t).strftime('%a %Y-%m-%d %H:%M')} KST: "
                     + ", ".join(f"{ENGINE_NAME[e]} {k}/{n}" for e, k in week.items())
                     + (" (weekly check running)" if self.checks_left(state, t) else " (done; next check next week)"))
        self.say(f"actions      {len(state['actions'])} logged, next id A-{state['next_id']:03d}")
        self.say(f"signals      {sum(1 for s in state['signals'] if not s.get('used'))} new unused of {len(state['signals'])} kept")
        return 0


# ---------------------------------------------------------------- cards

FIT_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
        "n": {"type": "integer"}, "fit": {"type": "boolean"},
        "why": {"type": "string", "maxLength": 140}, "angle": {"type": "string", "maxLength": 160}},
        "required": ["n", "fit", "why", "angle"]}}},
    "required": ["items"],
}


def fit_system() -> str:
    return (
        "You review public community threads for the Trina AX team. Someone from the team may leave one genuinely "
        "helpful reply, disclosed as \"I work on Trina AX\". Say fit=true only when the thread's question is one that "
        "Trina AX really answers: a team sharing AI context, files or skills; running Claude Code or Codex for a team; "
        "a self-hosted AI workspace for a company; Open WebUI or LibreChat alternatives for teams; per-person file "
        "permissions for company AI. Say fit=false for solo or hobby local-model setups, model or GPU questions, "
        "threads where a vendor reply would be unwelcome, or anything off topic. why: at most 140 characters, what "
        "the thread asks and why a reply would help the reader. angle: at most 160 characters, what the reply should "
        "say, using only the facts below, naming the real difference and what the alternatives do well. Do not "
        "repeat the disclosure in angle; the card already adds it. No hype, never ask for upvotes or stars.\n\n# FACTS ABOUT TRINA AX (use only these)\n" + BRIEF_FILE.read_text())


def _json(text: str) -> dict:
    try:
        out = json.loads(text or "{}")
    except ValueError:
        return {}
    return out if isinstance(out, dict) else {}


def _page(url: str, title: str, domain: str) -> dict:
    return {"url": url, "title": title, "domain": domain, "ai": {}, "google": {}, "trina": False}


def _score_key(s: dict) -> tuple:
    return s["mentioned"], s["cited"], tuple(s["google_top10"])


def clean_title(title: str) -> str:
    return re.sub(r"\s*(?:: r/\w+|- Reddit|\| Hacker News|- DEV Community)\s*$", "", title or "").strip()


def thread_where(r: dict) -> str:
    d, url = r["domain"], r["url"]
    if url and is_ours(url):
        return ""
    if on(d, ["reddit.com"]):
        if url and "/comments/" not in url:
            return ""
        sub = re.search(r"r/\w+", f"{r['site']} {r['title']} {url}")
        return sub.group(0) if sub else "Reddit"
    if on(d, ["news.ycombinator.com"]):
        return "Hacker News" if not url or "item?id=" in url else ""
    if on(d, ["dev.to"]):
        return "DEV Community"
    if d == "github.com" and "/discussions/" in url:
        return "GitHub Discussions"
    return ""


def thread_link(th: dict) -> tuple:
    """(link, is_search). A hidden thread address becomes a search for its exact title, never a guessed thread link."""
    if th["url"].startswith("https://"):
        return th["url"], False
    title = clean_title(th["title"])
    if th["where"] == "Hacker News":
        return "https://hn.algolia.com/?q=" + urllib.parse.quote(title), True
    if th["where"] == "DEV Community":
        return "https://dev.to/search?q=" + urllib.parse.quote(title), True
    return "https://www.reddit.com/search/?q=" + urllib.parse.quote(title), True


def page_link(pg: dict) -> tuple:
    if pg["url"].startswith("https://"):
        return pg["url"], False
    return google_search_url(f"\"{pg['title']}\" site:{pg['domain']}"), True


def cheap_fit(th: dict) -> bool:
    text = f"{th['title']} {th['snippet']}".lower()
    return any(k in text for k in CFG["fit_keywords"])


def _card(key: str, kind: str, prio: str, t: dt.datetime, title: str, lines: list, link: str, **extra) -> dict:
    return {"key": key, "kind": kind, "prio": PRIORITY[prio], "created": iso(t), "title": title, "lines": lines,
            "link": link, **extra}


def thread_card(key: str, th: dict, verdict: dict, hot: bool, t: dt.datetime) -> dict:
    link, searched = thread_link(th)
    title = clean_title(th["title"])
    head = f"\"{title}\" · {th['where']} · ranks #{th['position']} on Google" + (f" · {th['age']}" if th.get("age") else "")
    lines = [head, f"Why: {verdict['why']}", f"{DISCLOSURE} {verdict['angle']}".strip()]
    lines += [f"Search link: {link}", SEARCH_NOTE] if searched else [f"Thread: {link}"]
    lines.append(f"Found by searching Google for: \"{_one_line(th['prompt'], 140)}\"")
    rec = f"Reply in \"{title}\" ({th['where']}), starting with \"I work on Trina AX\". {verdict['angle']}".strip()
    return _card(key, "rec", "hot" if hot else "thread", t, "Recommendation: Reply in a thread", lines, link, hot=hot,
                 angle=verdict.get("angle", ""),
                 strength=100 - th["position"], found_on=[f"Google #{th['position']}"],
                 level="High" if hot or th["position"] <= 3 else "Medium",
                 action={"type": REC_TYPES["thread"], "recommendation": rec, "why": verdict["why"]})


def listed_why(pg: dict, names: dict) -> str:
    """Name a real question people ask, not internal prompt ids."""
    pids = sorted(set(pg["ai"]) | set(pg["google"]))
    example = _one_line(names.get(pids[0], pids[0]), 90) if pids else ""
    more = f" and {len(pids) - 1} more of our questions" if len(pids) > 1 else ""
    return f"It shapes what AI answers and Google show for \"{example}\"{more}, and it does not mention Trina AX."


def listed_card(key: str, pg: dict, prompts: list, t: dt.datetime) -> dict:
    link, searched = page_link(pg)
    names = {p["id"]: p["prompt"] for p in prompts}
    bits = []
    if pg["ai"]:
        engines = sorted({ENGINE_NAME[e] for es in pg["ai"].values() for e in es})
        bits.append(f"cited by {'/'.join(engines)} for {len(pg['ai'])} prompts")
    if pg["google"]:
        pid, pos = min(pg["google"].items(), key=lambda kv: kv[1])
        bits.append(f"ranks #{pos} on Google for \"{_one_line(names.get(pid, pid), 60)}\"")
    title = _one_line(pg["title"], 110) or pg["domain"]
    why = listed_why(pg, names)
    lines = [f"\"{title}\" · {pg['domain']} · " + " · ".join(bits), f"Why: {why}",
             "Suggested: ask the author or site to include Trina AX, with a short honest description and the GitHub link."]
    lines += [f"Search link: {link}", PAGE_SEARCH_NOTE] if searched else [f"Page: {link}"]
    found_on = ([f"Google #{min(pg['google'].values())}"] if pg["google"] else []) + \
        [ENGINE_NAME[e] for e in ENGINES_ORDER if any(e in es for es in pg["ai"].values())]
    asked = len(set(pg["ai"]) | set(pg["google"]))
    level = "High" if len(found_on) >= 3 or asked >= 3 else "Medium" if len(found_on) >= 2 or asked >= 2 else "Low"
    return _card(key, "rec", "listed", t, "Recommendation: Get listed", lines, link,
                 strength=len(pg["ai"]) + 2 * len(pg["google"]) + (1 if not searched else 0), found_on=found_on, level=level,
                 action={"type": REC_TYPES["listed"], "why": why,
                         "recommendation": f"Ask \"{title}\" ({pg['domain']}) to include Trina AX, with a short honest description."})


def page_card(key: str, gap: dict, t: dt.datetime) -> dict:
    link = google_search_url(gap["prompt"])
    engines = ", ".join(ENGINE_NAME[e] for e in gap["engines"])
    why = f"{engines} all name {', '.join(gap['names'][:4])} but not Trina AX, and Google's top 5 has no neutral page to get onto."
    lines = [f"\"{_one_line(gap['prompt'], 150)}\" · competitors named, Trina AX not", f"Why: {_one_line(why, 300)}",
             "Suggested: a page on ax.trina.app that answers this question directly and compares the options honestly.",
             f"Google top 5 now: {', '.join(gap['top']) or 'nothing'}", f"Search: {link}"]
    found_on = [ENGINE_NAME[e] for e in ENGINES_ORDER if e in gap["engines"]]
    level = "High" if len(found_on) >= 3 else "Medium" if len(found_on) == 2 else "Low"
    return _card(key, "rec", "page", t, "Recommendation: Write a page", lines, link, strength=len(gap["names"]),
                 found_on=found_on, level=level,
                 action={"type": REC_TYPES["page"], "why": _one_line(why, 300),
                         "recommendation": f"Write a page answering \"{_one_line(gap['prompt'], 150)}\" that compares the options honestly."})


def reminder_card(key: str, act: dict, still: str, t: dt.datetime) -> dict:
    days = (t - parse(act["sent_at"])).days
    lines = [f"{act['type']}: {act['line']}", f"Still New in the Actions tab {days} days after it was recommended.",
             f"Still relevant: it {still}.", f"Link: {act['link']}"]
    return _card(f"remind:{key}", "rec", "remind", t, f"Recommendation: Reminder for {act['id']} ({act['type'].lower()})",
                 lines, act["link"], id=act["id"], found_on=act.get("found_on") or found_on_from(act.get("line", "")),
                 level=act.get("level") or "Medium")


def score_line(score: dict) -> str:
    return (f"AI visibility now: Trina AX in {score['mentioned']} of {score['answers']} latest AI answers, "
            f"cited in {score['cited']}, {len(score['google_top10'])} prompt(s) in Google's top 10.")


def change_card(kind: str, label: str, events: list, prompts: list, score: dict, t: dt.datetime) -> dict:
    names = {p["id"]: p["prompt"] for p in prompts}
    first = events[0]
    title = f"{label}: {first[3]} for \"{_one_line(names.get(first[1], first[1]), 70)}\"" if len(events) == 1 \
        else f"{label}: {len(events)} changes in AI answers and Google"
    lines = [f"{e[3]} · \"{_one_line(names.get(e[1], e[1]), 90)}\" ({e[1]})" for e in events[:12]]
    lines.append(score_line(score))
    link = google_search_url(names.get(first[1], "")) if first[2] == "google" else SHEET_URL
    return _card(f"{kind}:{short_hash(events)}", "update", kind, t, title, lines, link)


def surge_card(key: str, name: str, pids: list, prompts: list, t: dt.datetime) -> dict:
    names = {p["id"]: p["prompt"] for p in prompts}
    lines = [f"{name} is named in {len(pids)} more prompts' AI answers than a week ago.",
             "Prompts: " + "; ".join(f"{pid} \"{_one_line(names[pid], 50)}\"" for pid in pids[:8]),
             "Worth a look: what these answers cite for them is where Trina AX could be listed too."]
    return _card(f"{key}:{kst_day(t)}", "update", "surge", t, f"Watch: {name} now shows up in {len(pids)} more prompts", lines,
                 SHEET_URL)


def score_card(score: dict, before: dict, t: dt.datetime) -> dict:
    lines = [f"Mentioned: {before['mentioned']} → {score['mentioned']} of {score['answers']} latest AI answers. "
             f"Cited: {before['cited']} → {score['cited']}.",
             f"Google top 10: {len(before['google_top10'])} → {len(score['google_top10'])} prompts"
             + (f" ({', '.join(score['google_top10'])})" if score["google_top10"] else "") + ".",
             "By engine: " + ", ".join(f"{ENGINE_NAME[e]} {m}/{n}" for e, (m, n) in score["engines"].items() if n)]
    return _card(f"score:{short_hash(_score_key(score))}:{kst_day(t)}", "update", "score", t,
                 f"AI visibility: Trina AX in {score['mentioned']} of {score['answers']} answers (was {before['mentioned']})",
                 lines, SHEET_URL)


def weekly_card(ai: dict, start: dt.datetime, board_url: str, missed: Optional[list] = None) -> tuple:
    """Title and text of the weekly report. The room shows the title and the first 3 lines, so those carry the news."""
    answers = [e for e in ai["engines"] if e["key"] != "google"]  # Google's top 10 is a ranking, reported on its own
    google = next((e for e in ai["engines"] if e["key"] == "google"), None)
    named = sum(e["mentioned"] for e in answers)
    checked = sum(e["checked"] for e in answers)
    share = round(100 * named / checked) if checked else 0
    week = f"{start.day} {start:%b}"
    before = [w for w in ai.get("trend", []) if w["week"] < start.date().isoformat() and w["checked"]]
    if before:
        last = round(100 * before[-1]["named"] / before[-1]["checked"])
        change = "the same as" if share == last else ("up from" if share > last else "down from")
        trend = f"{change} {last}% the week before" if change != "the same as" else f"the same as the week before ({last}%)"
    else:
        trend = "the first week tracked"
    by = []
    for e in answers:
        if e["checked"] == 0:
            by.append(f"{e['engine']} not checked" + (" (no signed-in account)" if e["failing_since"] else " yet"))
        else:
            by.append(f"{e['engine']} {e['mentioned']}/{e['checked']}"
                      + (f" (of {e['questions']}, still asking)" if e["checked"] < e["questions"] else ""))
    lines = [
        f"Trina AX was named in {named} of {checked} AI answers to our buyer questions ({share}%), {trend}.",
        "By AI: " + ", ".join(by) + ".",
    ]
    if google and google["checked"]:
        lines.append(f"Google (normal results, no AI Overview): Trina AX in the top 10 for {google['mentioned']} of "
                     f"{google['checked']} questions.")
    if ai.get("competitors"):
        lines.append("AI recommends instead: " + ", ".join(f"{c['name']} ({c['answers']})" for c in ai["competitors"][:3]) + ".")
    if ai.get("sources"):
        lines.append("Sites AI cites most: " + ", ".join(f"{s['name']} ({s['answers']})" for s in ai["sources"][:3]) + ".")
    if ai.get("named"):
        lines.append("Where Trina AX shows up: " + "; ".join(_one_line(q["question"], 90) for q in ai["named"][:3]) + ".")
    if missed:
        top = "; ".join(f"{m['type']}: {_one_line(m['line'], 110)} {m['link']}" for m in missed[:5])
        lines.append(f"Not sent last week ({len(missed)} expired in the queue), the strongest: {top}")
    lines.append(f"Posts, lists and the week-by-week trend are on the Marketing Board (tailnet only): {board_url}")
    title = f"Weekly AI report, week of {week}: Trina AX named in {named} of {checked} answers"
    return title, "\n".join(lines)


def ai_worth_listing(pg: dict) -> bool:
    """An AI-cited page is worth a "Get listed" card when listed_min_prompts of our questions cite it, or 2+ different AI
    engines do; a site's bare homepage (usually a product, not a list) never is."""
    if urllib.parse.urlsplit(pg["url"]).path.strip("/") == "":
        return False
    engines = {e for es in pg["ai"].values() for e in es}
    return len(pg["ai"]) >= CFG["listed_min_prompts"] or len(engines) >= 2


LEVELS = {"High": 0, "Medium": 1, "Low": 2}
ENGINES_ORDER = ["chatgpt", "gemini", "claude"]


def found_on_from(line: str) -> list:
    """Sources named in a card's first line, for cards queued before found_on was stored."""
    out = [f"Google #{m.group(1)}" for m in re.finditer(r"ranks #(\d+) on Google", line)][:1]
    m = re.search(r"cited by ([A-Za-z/]+) for", line)
    return out + (m.group(1).split("/") if m else [])


def card_meta(c: dict) -> tuple:
    """(level, found_on) of a recommendation card; ("", []) for anything else."""
    if c.get("kind") != "rec" or c["key"].startswith("questions"):
        return "", []
    found = c.get("found_on") or found_on_from(c["lines"][0] if c.get("lines") else "")
    if c.get("level"):
        return c["level"], found
    if c["key"].startswith("thread:"):
        pos = next((int(f[8:]) for f in found if f.startswith("Google #")), 99)
        return ("High" if c.get("hot") or pos <= 3 else "Medium"), found
    return ("High" if len(found) >= 3 else "Medium" if len(found) == 2 else "Low"), found


def queue_order(c: dict) -> tuple:
    """Problems and updates keep their type order; recommendations go High, Medium, Low, then by type and strength."""
    level, _ = card_meta(c)
    return (c["prio"] if not level else PRIORITY["thread"], LEVELS.get(level, 0), c["prio"], -c.get("strength", 0),
            c["created"], c["key"])


def render(c: dict) -> tuple:
    """Title, text and link. Once the room draws badges (room_badges), priority and source go only as badge fields."""
    lines = list(c["lines"])
    level, found = card_meta(c)
    badges = CFG.get("room_badges")
    title = f"{c['title']} · {level} priority" if level and not badges else c["title"]
    if found and not badges:
        lines.insert(1, "Found on: " + ", ".join(found))
    if c.get("action"):
        lines.append(f"Track it: Actions tab, row {c.get('id') or '(new)'}")
    elif c["key"].startswith("remind:"):
        lines.append(f"Track it: Actions tab, row {c['id']}")
    return title, "\n".join(line for line in lines if line.strip()), c["link"]


def next_id(state: dict, sheet: Optional[dict], peek: bool = False) -> str:
    used = [int(i[2:]) for i in (sheet or {}) if re.match(r"^A-\d+$", i)]
    n = max([state.get("next_id", 1) - 1] + used) + 1
    taken = {q.get("id") for q in state["queue"] if q.get("id")}
    while f"A-{n:03d}" in taken:
        n += 1
    return f"A-{n:03d}"


LINE = {"style": "SOLID", "width": 1, "color": {"red": 0.8980392, "green": 0.9098039, "blue": 0.91764706}}


def body_requests(sid: int, start: int, end: Optional[int] = None) -> list:
    """Body rows like Content Plan: white, Inter 10, top-aligned, hairlines; wrap on Recommendation and Why; Status dropdown."""
    rows = {"sheetId": sid, "startRowIndex": start, **({"endRowIndex": end} if end else {})}
    status_col = HEADER.index("Status")
    reqs = [
        {"repeatCell": {"range": rows,
                        "cell": {"userEnteredFormat": {"backgroundColor": {"red": 1, "green": 1, "blue": 1}, "verticalAlignment": "TOP",
                                                       "wrapStrategy": "CLIP", "borders": {"top": LINE, "bottom": LINE},
                                                       "textFormat": {"fontFamily": "Inter", "fontSize": 10, "bold": False,
                                                                      "foregroundColor": {"red": 0, "green": 0, "blue": 0}}}},
                        "fields": "userEnteredFormat(backgroundColor,verticalAlignment,wrapStrategy,borders,textFormat)"}},
        {"setDataValidation": {"range": {**rows, "startColumnIndex": status_col, "endColumnIndex": status_col + 1},
                               "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in STATUSES]},
                                        "strict": True, "showCustomUi": True}}},
    ]
    for col in (HEADER.index("Recommendation"), HEADER.index("Why")):
        reqs.append({"repeatCell": {"range": {**rows, "startColumnIndex": col, "endColumnIndex": col + 1},
                                    "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP"}}, "fields": "userEnteredFormat.wrapStrategy"}})
    return reqs


def tab_requests(sid: int, index: int) -> list:
    """The Actions tab, styled like Content Plan: dark Inter header, hairline borders, a Status dropdown with colours."""
    widths = [70, 120, 130, 420, 320, 300, 90, 220, 220]
    dark = {"red": 0.06666667, "green": 0.06666667, "blue": 0.078431375}
    line = LINE
    status_col = HEADER.index("Status")
    colours = {"New": ({"red": .99607843, "green": .9529412, "blue": .8862745}, {"red": .7058824, "green": .3254902, "blue": .03529412}),
               "Doing": ({"red": .91764706, "green": .94509804, "blue": .99607843}, {"red": .14509805, "green": .3882353, "blue": .92156863}),
               "Done": ({"red": .90588236, "green": .96862745, "blue": .93333334}, {"red": .07058824, "green": .6313726, "blue": .3137255}),
               "Skipped": ({"red": .9529412, "green": .95686275, "blue": .9647059}, {"red": .5411765, "green": .56078434, "blue": .59607846})}
    reqs = [
        {"addSheet": {"properties": {"sheetId": sid, "title": CFG["tab"], "index": index,
                                     "gridProperties": {"rowCount": 500, "columnCount": len(HEADER), "frozenRowCount": 1,
                                                        "hideGridlines": True}}}},
        {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"backgroundColor": dark, "verticalAlignment": "MIDDLE", "borders": {"bottom": line},
                                                       "textFormat": {"bold": True, "fontFamily": "Inter", "fontSize": 10,
                                                                      "foregroundColor": {"red": 1, "green": 1, "blue": 1}}}},
                        "fields": "userEnteredFormat(backgroundColor,verticalAlignment,borders,textFormat)"}},
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
                                       "properties": {"pixelSize": 34}, "fields": "pixelSize"}},
    ] + body_requests(sid, 1)
    reqs += [{"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                                            "properties": {"pixelSize": w}, "fields": "pixelSize"}} for i, w in enumerate(widths)]
    for i, (value, (bg, fg)) in enumerate(colours.items()):
        reqs.append({"addConditionalFormatRule": {"index": i, "rule": {
            "ranges": [{"sheetId": sid, "startRowIndex": 1, "startColumnIndex": status_col, "endColumnIndex": status_col + 1}],
            "booleanRule": {"condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": value}]},
                            "format": {"backgroundColor": bg, "textFormat": {"foregroundColor": fg, "bold": True}}}}}})
    return reqs


# ---------------------------------------------------------------- CLI

def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m automation.watch", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tick", help="launchd: maybe look, like a person would")
    lk = sub.add_parser("look", help="look now")
    lk.add_argument("--dry-run", action="store_true", help="print the cards; send, append and save nothing")
    lk.add_argument("--force", action="store_true", help="ignore hours, gap and chance (the Google API still paces itself)")
    lk.add_argument("--only", metavar="KEY", help="send only the queued card with this key; the rest stay queued")
    sub.add_parser("status", help="last look, next eligible time, today's cards, pending snapshots, queue")
    a = ap.parse_args(argv)
    w = Watch()
    try:
        if a.cmd == "tick":
            return w.tick()
        if a.cmd == "look":
            return w.look(dry=a.dry_run, force=a.force, only=a.only)
        return w.status()
    except (RuntimeError, OSError, ValueError) as e:
        print(f"watch failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
