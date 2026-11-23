#!/usr/bin/env python3
"""Launch Tracker mini app.

Serves a small web app that reads the posting sheet's Posts tab and lets the team mark posts
as posted (status, published link, note). The sheet stays the single source of truth; this
server only reads it and writes those three columns. Bind to localhost and publish with
`tailscale serve` so only the tailnet can reach it.

  python3 app/server.py --port 8790 --sheet <spreadsheetId>
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import metrics  # noqa: E402
from automation import policy  # noqa: E402

STATIC = HERE / "static"
LOG = HERE / "data" / "changes.log"
KST = dt.timezone(dt.timedelta(hours=9))
STATUSES = ["To review", "Approved", "Posted", "Skipped"]
COLS = ["id", "date", "time", "channel", "where", "format", "who", "title", "body", "comment",
        "check", "source", "status", "link", "published", "notes"]
CACHE_SECONDS = 15

SHEET_ID = ""
_cache: dict = {"at": 0.0, "rows": None}
_lock = threading.Lock()


def gws(*args: str, params: Optional[dict] = None, body: Optional[dict] = None) -> dict:
    env = dict(os.environ)
    env.setdefault("GOOGLE_WORKSPACE_CLI_CONFIG_DIR", str(Path("~/.config/gws-claude-dralaseo").expanduser()))
    env.setdefault("GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND", "file")
    cmd = ["gws", *args]
    if params is not None:
        cmd += ["--params", json.dumps(params)]
    if body is not None:
        cmd += ["--json", json.dumps(body, ensure_ascii=False)]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout)[-400:])
    out = r.stdout
    return json.loads(out[out.find("{"):]) if "{" in out else {}


def read_rows(force: bool = False) -> list[dict]:
    with _lock:
        if not force and _cache["rows"] is not None and time.time() - _cache["at"] < CACHE_SECONDS:
            return _cache["rows"]
        values = gws("sheets", "spreadsheets", "values", "get",
                     params={"spreadsheetId": SHEET_ID, "range": "Posts!A1:P"}).get("values", [])
        rows = []
        for i, raw in enumerate(values[1:], start=2):
            raw = list(raw) + [""] * (len(COLS) - len(raw))
            if not raw[0].strip():
                continue
            row = dict(zip(COLS, (c.strip() if isinstance(c, str) else c for c in raw[:len(COLS)])))
            row["row"] = i
            rows.append(row)
        _cache.update(at=time.time(), rows=rows)
        return rows


def group(rows: list[dict]) -> list[dict]:
    """One entry per post; X thread parts and the HN reply kit are grouped by the ID before the dot."""
    posts: dict = {}
    for r in rows:
        pid = r["id"].split(".")[0]
        p = posts.get(pid)
        if p is None:
            p = posts[pid] = {k: r[k] for k in ("date", "time", "channel", "where", "format", "who", "check", "source", "notes")}
            p.update(id=pid, title=r["title"], parts=[], statuses=[], link="", published="")
        p["parts"].append({"id": r["id"], "label": r["title"] if p["channel"] == "Hacker News" else "",
                           "body": r["body"], "comment": r["comment"]})
        p["statuses"].append(r["status"] or "To review")
        p["link"] = p["link"] or r["link"]
        p["published"] = p["published"] or r["published"]
    out = []
    for p in posts.values():
        st = p.pop("statuses")
        if st[0] == "Skipped":
            p["status"] = "Skipped"
        elif all(s == "Posted" for s in st):
            p["status"] = "Posted"
        elif any(s == "Posted" for s in st):
            p["status"] = "In progress"
        else:
            p["status"] = st[0]
        p["kind"] = "facts" if p["channel"] == "Hacker News" else ("thread" if len(p["parts"]) > 1 else "post")
        out.append(p)
    return sorted(out, key=lambda p: (p["date"], p["time"]))


REPO_ROOT = HERE.parent
LIST_STATUSES = ["To do", "Submitted", "Listed", "Waiting", "Skipped"]

# ---------- who handles each post ----------
AUTO_NEEDS_HUMAN = ("unknown", "needs_human", "failed", "missed")  # most cautious first
AUTO_PUBLISHED = ("published", "posted")
HUMAN_REASONS = {
    "failed": {"title": "The automatic post failed",
               "what": "The automation tried to publish this post and the platform did not accept it.",
               "action": "Copy the text, post it from the account, then paste the link below."},
    "needs_human": {"title": "The automation needs a person",
                    "what": "The automation stopped before publishing because this post needs a person.",
                    "action": "Copy the text, post it from the account, then paste the link below."},
    "unknown": {"title": "This post may already be live",
                "what": "The automation could not confirm whether this post went out.",
                "action": "Check the account first; it may already be live. If it is, paste its link below. "
                          "Post it only if it is not there."},
    "missed": {"title": "The scheduled run missed this post",
               "what": "The automatic run did not publish this post at its scheduled time.",
               "action": "Copy the text, post it from the account, then paste the link below."},
}
PLATFORM_URLS = {"LinkedIn": "https://www.linkedin.com/feed/", "Discord": "https://discord.com/app"}
STALE_PUBLISHING = dt.timedelta(minutes=60)
_state_good: dict = {}


def state_file() -> Path:
    override = os.environ.get("AUTOMATION_STATE_FILE")
    return Path(override) if override else policy.STATE_FILE


def read_state() -> tuple:
    """Return (entries, ok). A missing file is empty; a partly written one keeps the last good read."""
    global _state_good
    try:
        raw = json.loads(state_file().read_text())
        if not isinstance(raw, dict):
            raise ValueError("state is not an object")
    except FileNotFoundError:
        _state_good = {}
        return {}, True
    except (OSError, ValueError):
        return _state_good, False
    _state_good = raw
    return raw, True


def entry_status(entry: dict, now: dt.datetime) -> str:
    """A row left in `publishing` means a run died mid-post, so its outcome is unknown."""
    status = str(entry.get("status") or "").strip().lower()
    if status != "publishing":
        return status
    try:
        at = dt.datetime.fromisoformat(str(entry.get("at")))
        at = at if at.tzinfo else at.replace(tzinfo=KST)
    except ValueError:
        return "unknown"
    return "unknown" if now - at > STALE_PUBLISHING else status


def automation_entry(post: dict, state: dict, now: Optional[dt.datetime] = None) -> Optional[dict]:
    """The post's state entry. For a multi-part post, the part that most needs attention wins."""
    now = now or dt.datetime.now(KST)
    keys = [post["id"]] + [part["id"] for part in post.get("parts", [])]
    found = [state[k] for k in keys if isinstance(state.get(k), dict)]
    if not found:
        return None
    norm = lambda e: entry_status(e, now)  # noqa: E731
    entry = next((e for s in AUTO_NEEDS_HUMAN for e in found if norm(e) == s), found[0])
    url = entry.get("url")
    error = entry.get("error")
    return {"status": norm(entry), "url": url if isinstance(url, str) and re.match(r"^https?://\S+$", url) else "",
            "at": str(entry.get("at") or ""), "error": str(error)[:300] if error else ""}


def platform_url(channel: str) -> str:
    account = policy.CONFIG.get("accounts", {}).get(channel)
    if channel == "X" and account:
        return f"https://x.com/{account}"
    if channel == "Threads" and account:
        return f"https://www.threads.net/@{account}"
    return PLATFORM_URLS.get(channel, "")


def annotate(posts: list, state: Optional[dict] = None) -> list:
    """Add route, automation, and whether a person has to step in."""
    if state is None:
        state = read_state()[0]
    for p in posts:
        p["route"] = policy.route(p["id"], p["channel"])
        entry = automation_entry(p, state)
        p["automation"] = entry
        p["needsHuman"] = p["handledByHuman"] = False
        p["humanReason"] = None
        p["platformUrl"] = platform_url(p["channel"])
        if p["route"] == "auto" and entry and entry["status"] in AUTO_NEEDS_HUMAN:
            if p["status"] in ("Posted", "Skipped"):
                p["handledByHuman"] = True  # stays visible so the link can be fixed or undone
            else:
                p["needsHuman"] = True
                p["humanReason"] = HUMAN_REASONS[entry["status"]]
    return posts


def next_run(now: dt.datetime) -> dt.datetime:
    """The next Monday publish time, never before the first live date."""
    hour, minute = (int(x) for x in policy.CONFIG["publish_time_kst"].split(":"))
    now = now.astimezone(KST)
    day = max(now.date(), dt.date.fromisoformat(policy.CONFIG["first_live_date"]))
    day += dt.timedelta(days=(7 - day.weekday()) % 7)
    run = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=KST)
    return run if run > now else run + dt.timedelta(days=7)


def auto_bucket(p: dict) -> str:
    entry = p.get("automation") or {}
    if p["status"] == "Skipped":
        return "skipped"
    if p["status"] == "Posted" or entry.get("status") in AUTO_PUBLISHED:
        return "published"
    if p["needsHuman"]:
        return "failed"
    return "beforeLive" if p["date"] < policy.CONFIG["first_live_date"] else "scheduled"


def automation_summary(posts: list, state_ok: bool = True, now: Optional[dt.datetime] = None) -> dict:
    keys = ("scheduled", "published", "failed", "beforeLive")
    channels = []
    auto_channels = policy.CONFIG["auto_channels"]
    for name in (c for c in auto_channels if policy.channel_enabled(c)):
        row = {"channel": name, "links": [], **{k: 0 for k in keys}}
        for p in posts:
            if p["route"] != "auto" or p["channel"] != name:
                continue
            bucket = auto_bucket(p)
            if bucket in keys:
                row[bucket] += 1
            url = p.get("link") or (p.get("automation") or {}).get("url")
            if bucket == "published" and url:
                row["links"].append({"id": p["id"], "date": p["date"], "url": url})
        channels.append(row)
    return {"channels": channels, "totals": {k: sum(c[k] for c in channels) for k in keys}, "stateOk": state_ok,
            "notOnYet": [c for c in auto_channels if not policy.channel_enabled(c)],
            "nextRun": next_run(now or dt.datetime.now(KST)).isoformat(),
            "firstLive": policy.CONFIG["first_live_date"]}


def annotated_posts() -> tuple:
    state, ok = read_state()
    posts = annotate(group(read_rows()), state)
    return posts, automation_summary(posts, ok)


def update_list(item_id: str, data: dict, who: str) -> dict:
    status = data.get("status")
    link = (data.get("link") or "").strip()
    if status not in LIST_STATUSES:
        raise ValueError(f"Status must be one of: {', '.join(LIST_STATUSES)}.")
    if link and not re.match(r"^https?://\S+$", link):
        raise ValueError("Paste the full link to your PR or listing, starting with https://.")
    values = gws("sheets", "spreadsheets", "values", "get",
                 params={"spreadsheetId": SHEET_ID, "range": "Lists!A1:M200"}).get("values", [])
    if not values:
        raise LookupError("The Lists tab is empty.")
    head = values[0]
    try:
        cs, cl = head.index("Status"), head.index("Submitted link")
    except ValueError:
        raise LookupError("The Lists tab has no Status / Submitted link columns.")
    row = next((i for i, r in enumerate(values[1:], start=2) if r and r[0] == item_id), None)
    if row is None:
        raise LookupError(f"No list with ID {item_id}. Refresh the page.")
    letter = lambda i: chr(ord("A") + i)  # noqa: E731
    gws("sheets", "spreadsheets", "values", "batchUpdate", params={"spreadsheetId": SHEET_ID}, body={
        "valueInputOption": "RAW",
        "data": [{"range": f"Lists!{letter(cs)}{row}", "values": [[status]]},
                 {"range": f"Lists!{letter(cl)}{row}", "values": [[link]]}]})
    with LOG.open("a") as f:
        f.write(json.dumps({"at": dt.datetime.now(KST).isoformat(timespec="seconds"), "by": who or "unknown",
                            "list": item_id, "status": status, "link": link}, ensure_ascii=False) + "\n")
    _extras_cache["data"] = None
    return {"id": item_id, "status": status, "link": link}


def extras() -> dict:
    """Output of the other agents, each optional: AI mentions, the Lists tab, draft good-first issues."""
    out: dict = {"aiMentions": None, "lists": None, "issues": None, "errors": {}}
    try:
        import ai_mentions  # noqa: WPS433 (optional module)
        run = ai_mentions.latest()
        if run:
            out["aiMentions"] = {"date": run.get("date"), "summary": ai_mentions.summary(run),
                                 "skipped": run.get("skipped", {}), "results": run.get("results", [])}
    except ImportError:
        pass
    except Exception as e:  # noqa: BLE001
        out["errors"]["aiMentions"] = str(e)[:300]
    try:
        values = gws("sheets", "spreadsheets", "values", "get",
                     params={"spreadsheetId": SHEET_ID, "range": "Lists!A1:M200"}).get("values", [])
        if values:
            head = values[0]
            out["lists"] = [dict(zip(head, list(r) + [""] * (len(head) - len(r)))) for r in values[1:] if r and r[0].strip()]
    except Exception as e:  # noqa: BLE001
        if "Unable to parse range" not in str(e):
            out["errors"]["lists"] = str(e)[:300]
    f = REPO_ROOT / "config" / "issues.json"
    if f.exists():
        try:
            out["issues"] = json.loads(f.read_text())
        except Exception as e:  # noqa: BLE001
            out["errors"]["issues"] = str(e)[:300]
    return out


_extras_cache: dict = {"at": 0.0, "data": None}


def extras_cached(force: bool = False) -> dict:
    if force or _extras_cache["data"] is None or time.time() - _extras_cache["at"] > 120:
        _extras_cache.update(at=time.time(), data=extras())
    return _extras_cache["data"]


_hn_cache: dict = {}


def hn_cached(item_id: str) -> Optional[dict]:
    hit = _hn_cache.get(item_id)
    if hit and time.time() - hit[0] < 900:
        return hit[1]
    val = metrics.hn_item(item_id)
    _hn_cache[item_id] = (time.time(), val)
    return val


def col(name: str) -> str:
    return chr(ord("A") + COLS.index(name))


def update_post(pid: str, data: dict, who: str) -> dict:
    status = data.get("status")
    link = (data.get("link") or "").strip()
    note = (data.get("note") or "").strip()
    if status not in STATUSES:
        raise ValueError(f"Status must be one of: {', '.join(STATUSES)}.")
    if link and not re.match(r"^https?://\S+$", link):
        raise ValueError("The published link must start with https:// — paste the full address of the live post.")
    if len(note) > 500:
        raise ValueError("Keep the note under 500 characters.")
    rows = [r for r in read_rows(force=True) if r["id"] == pid or r["id"].startswith(pid + ".")]
    if not rows:
        raise LookupError(f"No post with ID {pid} in the sheet. Refresh the page; it may have been removed.")
    today = dt.datetime.now(KST).date().isoformat()
    first = rows[0]
    published = first["published"] or (today if status == "Posted" else "")
    if status != "Posted" and not link:
        published = ""
    ranges = [{"range": f"Posts!{col('status')}{r['row']}", "values": [[status]]} for r in rows]
    ranges += [
        {"range": f"Posts!{col('link')}{first['row']}:{col('published')}{first['row']}", "values": [[link, published]]},
        {"range": f"Posts!{col('notes')}{first['row']}", "values": [[note]]},
    ]
    gws("sheets", "spreadsheets", "values", "batchUpdate", params={"spreadsheetId": SHEET_ID},
        body={"valueInputOption": "RAW", "data": ranges})
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a") as f:
        f.write(json.dumps({"at": dt.datetime.now(KST).isoformat(timespec="seconds"), "by": who or "unknown", "post": pid,
                            "status": status, "link": link}, ensure_ascii=False) + "\n")
    read_rows(force=True)
    return next(p for p in annotate(group(_cache["rows"])) if p["id"] == pid)


class Handler(BaseHTTPRequestHandler):
    server_version = "LaunchTracker/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: Optional[dict] = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _who(self) -> str:
        return self.headers.get("Tailscale-User-Name") or self.headers.get("Tailscale-User-Login") or ""

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/posts":
            try:
                posts, automation = annotated_posts()
                self._json(200, {"posts": posts, "automation": automation, "syncedAt": int(_cache["at"]), "viewer": self._who(),
                                 "sheet": f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit",
                                 "today": dt.datetime.now(KST).date().isoformat()})
            except Exception as e:  # noqa: BLE001
                self._json(502, {"error": f"Couldn't read the sheet. Check that the Google login on the server is still valid. ({e})"})
            return
        if path == "/api/extras":
            self._json(200, extras_cached(force="refresh=1" in (urlparse(self.path).query or "")))
            return
        if path == "/api/results":
            try:
                data = dict(metrics.get(force="refresh=1" in (urlparse(self.path).query or "")))
                per_post = {}
                for p in group(read_rows()):
                    m = re.search(r"news\.ycombinator\.com/item\?id=(\d+)", p.get("link") or "")
                    if m:
                        per_post[p["id"]] = hn_cached(m.group(1))
                data["postMetrics"] = per_post
                self._json(200, data)
            except Exception as e:  # noqa: BLE001
                self._json(502, {"error": f"Couldn't collect results. ({e})"})
            return
        if path == "/healthz":
            self._json(200, {"ok": True})
            return
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        f = (STATIC / name).resolve()
        if STATIC not in f.parents or not f.is_file():
            self._send(404, b"Not found", "text/plain; charset=utf-8")
            return
        ctype = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}.get(f.suffix, "application/octet-stream")
        self._send(200, f.read_bytes(), ctype + "; charset=utf-8")

    def do_POST(self):
        ml = re.match(r"^/api/lists/([A-Za-z0-9_.-]{1,80})$", urlparse(self.path).path)
        if ml:
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(min(n, 20000)) or b"{}")
                self._json(200, {"item": update_list(ml.group(1), data, self._who())})
            except ValueError as e:
                self._json(400, {"error": str(e)})
            except LookupError as e:
                self._json(404, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                self._json(502, {"error": f"Couldn't save to the sheet. Try again in a minute. ({e})"})
            return
        m = re.match(r"^/api/posts/([A-Za-z0-9_-]{1,80})$", urlparse(self.path).path)
        if not m:
            self._json(404, {"error": "Not found"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(min(n, 20000)) or b"{}")
            post = update_post(unquote(m.group(1)), data, self._who())
            self._json(200, {"post": post, "automation": annotated_posts()[1]})
        except ValueError as e:
            self._json(400, {"error": str(e)})
        except LookupError as e:
            self._json(404, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            self._json(502, {"error": f"Couldn't save to the sheet. Try again in a minute. ({e})"})


def main() -> None:
    global SHEET_ID
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--sheet", default=os.environ.get("POSTING_SHEET_ID", ""))
    a = ap.parse_args()
    if not a.sheet:
        raise SystemExit("Give the sheet ID with --sheet or POSTING_SHEET_ID.")
    SHEET_ID = a.sheet
    metrics.start_background()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"Launch Tracker on http://{a.host}:{a.port} (sheet {SHEET_ID})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
