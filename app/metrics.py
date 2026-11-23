"""Results the tracker can collect without anyone typing them in.

- GitHub (gh CLI): stars per day, repo views and clones, and the sites visitors came from.
  GitHub keeps traffic for 14 days only, so each run also saves a daily snapshot.
- Hacker News (public Algolia API): any story or comment linking to the repo or the site.
- GA4 (Analytics Data API through gws): site sessions by source, once a login with access exists.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

KST = dt.timezone(dt.timedelta(hours=9))
DATA = Path(__file__).resolve().parent / "data"
REPO = os.environ.get("TRACK_REPO", "trina-app/trina-ax")
SITE = os.environ.get("TRACK_SITE", "ax.trina.app")
GA4_PROPERTY = os.environ.get("GA4_PROPERTY_ID", "")
GA_GWS_DIR = os.environ.get("GA_GWS_CONFIG_DIR", str(Path("~/.config/gws-ga-readonly").expanduser()))
REFRESH_SECONDS = 30 * 60

# referrer host -> channel name used in the posting sheet
CHANNELS = [
    (r"(^|\.)t\.co$|(^|\.)x\.com$|twitter\.com$", "X"),
    (r"threads\.(net|com)$", "Threads"),
    (r"news\.ycombinator\.com$", "Hacker News"),
    (r"reddit\.com$", "Reddit"),
    (r"linkedin", "LinkedIn"),
    (r"news\.hada\.io$", "GeekNews"),
    (r"facebook\.com$", "Facebook"),
    (r"(^|\.)google(\.|$)", "Google search"),
    (r"github\.com$", "GitHub"),
    (r"^\(direct\)$", "Direct"),
    (r"chatgpt\.com|openai", "ChatGPT"),
    (r"perplexity", "Perplexity"),
    (r"claude\.ai", "Claude"),
    (r"trendshift\.io$", "Trendshift"),
    (r"ax\.trina\.app$|trina\.app$", "Trina website"),
]

_state: dict = {"data": None, "at": 0.0, "error": None}
_lock = threading.Lock()


def channel_of(host: str) -> str:
    h = host.lower().strip()
    for pat, name in CHANNELS:
        if re.search(pat, h):
            return name
    return h


def gh(path: str, accept: Optional[str] = None) -> object:
    cmd = ["gh", "api", path]
    if accept:
        cmd += ["-H", f"Accept: {accept}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:])
    return json.loads(r.stdout)


def http_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "trina-launch-tracker/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def github() -> dict:
    repo = gh(f"repos/{REPO}")
    stars_by_day: dict = {}
    page = 1
    while page <= 30:
        batch = gh(f"repos/{REPO}/stargazers?per_page=100&page={page}", accept="application/vnd.github.star+json")
        for s in batch:
            d = (s.get("starred_at") or "")[:10]
            if d:
                stars_by_day[d] = stars_by_day.get(d, 0) + 1
        if len(batch) < 100:
            break
        page += 1
    views = gh(f"repos/{REPO}/traffic/views")
    clones = gh(f"repos/{REPO}/traffic/clones")
    refs = gh(f"repos/{REPO}/traffic/popular/referrers")
    today = dt.datetime.now(KST).date().isoformat()
    snap = DATA / "github" / f"{today}.json"
    snap.parent.mkdir(parents=True, exist_ok=True)
    snap.write_text(json.dumps({"at": time.time(), "stars": repo["stargazers_count"], "referrers": refs, "views": views}, ensure_ascii=False))
    by_channel: dict = {}
    for r in refs:
        ch = channel_of(r["referrer"])
        c = by_channel.setdefault(ch, {"channel": ch, "views": 0, "uniques": 0, "hosts": []})
        c["views"] += r["count"]
        c["uniques"] += r["uniques"]
        c["hosts"].append(r["referrer"])
    return {
        "repo": REPO, "url": repo["html_url"], "stars": repo["stargazers_count"], "forks": repo["forks_count"],
        "starsByDay": [{"date": d, "count": n} for d, n in sorted(stars_by_day.items())],
        "views": [{"date": v["timestamp"][:10], "count": v["count"], "uniques": v["uniques"]} for v in views.get("views", [])],
        "views14": {"count": views.get("count", 0), "uniques": views.get("uniques", 0)},
        "clones14": {"count": clones.get("count", 0), "uniques": clones.get("uniques", 0)},
        "channels": sorted(by_channel.values(), key=lambda c: -c["views"]),
    }


def hacker_news() -> list[dict]:
    seen: dict = {}
    queries = [f"github.com/{REPO}", SITE, REPO.split("/")[-1]]
    for q in queries:
        for tags in ("story", "comment"):
            url = "https://hn.algolia.com/api/v1/search_by_date?" + urllib.parse.urlencode(
                {"query": q, "tags": tags, "hitsPerPage": 50})
            for h in http_json(url).get("hits", []):
                text = " ".join(str(h.get(k) or "") for k in ("title", "url", "story_url", "comment_text")).lower()
                if REPO.lower() not in text and SITE.lower() not in text and "trina ax" not in text and "trina-ax" not in text:
                    continue
                oid = h["objectID"]
                seen[oid] = {
                    "id": oid, "type": tags, "author": h.get("author"), "date": (h.get("created_at") or "")[:10],
                    "title": h.get("title") or h.get("story_title") or "",
                    "excerpt": re.sub(r"<[^>]+>", " ", h.get("comment_text") or "")[:220].strip(),
                    "points": h.get("points"), "comments": h.get("num_comments"),
                    "link": f"https://news.ycombinator.com/item?id={oid}",
                }
    return sorted(seen.values(), key=lambda x: x["date"], reverse=True)


def hn_item(item_id: str) -> Optional[dict]:
    try:
        d = http_json(f"https://hn.algolia.com/api/v1/items/{item_id}")
    except Exception:  # noqa: BLE001
        return None

    def count(node) -> int:
        return sum(1 + count(c) for c in node.get("children", []) or [])
    return {"points": d.get("points"), "comments": count(d)}


def _ga_report(body: dict) -> dict:
    env = dict(os.environ, GOOGLE_WORKSPACE_CLI_CONFIG_DIR=GA_GWS_DIR, GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND="file")
    r = subprocess.run(["gws", "analyticsdata:v1beta", "properties", "runReport",
                        "--params", json.dumps({"property": f"properties/{GA4_PROPERTY}"}), "--json", json.dumps(body)],
                       capture_output=True, text=True, env=env, timeout=60)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:])
    return json.loads(r.stdout[r.stdout.find("{"):])


def ga4() -> dict:
    if not GA4_PROPERTY:
        return {"connected": False, "reason": "No GA4 property is set. Add GA4_PROPERTY_ID and a Google login with Analytics access."}
    rng = [{"startDate": "28daysAgo", "endDate": "today"}]
    try:
        by_source = _ga_report({"dateRanges": rng, "dimensions": [{"name": "date"}, {"name": "sessionSource"}],
                                "metrics": [{"name": "sessions"}, {"name": "activeUsers"}, {"name": "newUsers"}], "limit": 5000})
        events = _ga_report({"dateRanges": rng, "dimensions": [{"name": "eventName"}],
                             "metrics": [{"name": "eventCount"}, {"name": "totalUsers"}], "limit": 100})
    except Exception as e:  # noqa: BLE001
        return {"connected": False, "reason": f"GA4 refused the request. The tracker's read-only Google login (gws in {GA_GWS_DIR}) needs to be signed in, with Viewer access to property {GA4_PROPERTY}. ({str(e)[:200]})"}
    rows = []
    for row in by_source.get("rows", []):
        d, src = (x["value"] for x in row["dimensionValues"])
        s, u, n = (int(x["value"]) for x in row["metricValues"])
        rows.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "source": src, "channel": channel_of(src), "sessions": s, "users": u, "newUsers": n})
    ev = []
    for row in events.get("rows", []):
        name = row["dimensionValues"][0]["value"]
        c, u = (int(x["value"]) for x in row["metricValues"])
        ev.append({"event": name, "count": c, "users": u})
    return {"connected": True, "property": GA4_PROPERTY, "rows": rows, "events": sorted(ev, key=lambda e: -e["count"])}


def collect() -> dict:
    out: dict = {"updatedAt": int(time.time()), "errors": {}}
    for name, fn in (("github", github), ("hn", hacker_news), ("ga4", ga4)):
        try:
            out[name] = fn()
        except Exception as e:  # noqa: BLE001
            out[name] = None
            out["errors"][name] = str(e)[:300]
    return out


def get(force: bool = False) -> dict:
    with _lock:
        if force or _state["data"] is None or time.time() - _state["at"] > REFRESH_SECONDS:
            _state["data"] = collect()
            _state["at"] = time.time()
        return _state["data"]


def start_background() -> None:
    def loop():
        while True:
            try:
                get(force=True)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(REFRESH_SECONDS)
    threading.Thread(target=loop, daemon=True, name="metrics").start()
