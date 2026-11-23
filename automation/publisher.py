"""Publish due weekly posts on the brand accounts. Rehearsal unless --live and past first_live_date.

  python3 -m automation.publisher run [--live] [--post ID]

Rehearsal fills each composer, checks the text, clears it and leaves. It writes no state and no
sheet cells, and sends no notification.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Callable

import postsheet as ps
import weekly
from automation import channels, policy, state

KST = dt.timezone(dt.timedelta(hours=9))
SHEET_ID = weekly.SHEET_ID
H_ID, H_DATE, H_TIME, H_CHANNEL = "ID", "Date (KST)", "Time (KST)", "Channel"
H_TITLE, H_BODY, H_COMMENT = "Title (paste)", "Body (paste)", "Comment under the post (paste)"
H_RULE, H_STATUS, H_LINK = "Rule check before posting", "Status", "Published link"
DONE_STATUSES = {"posted", "skipped"}
BLOCK_RULES = ("FIX FIRST", "NOT VERIFIED", "SKIP")
UPPER_PLACEHOLDER = re.compile(r"\[[A-Z0-9][A-Z0-9 _/-]+\]|\{\{.*?\}\}")
WORD_PLACEHOLDER = re.compile(r"\[[^\]]*(?:placeholder|todo|tbd|insert|fill in)[^\]]*\]", re.I)
LINT_CHANNELS = {c["platform"]: c for c in weekly.CHANNELS}


def log(msg: str) -> None:
    print(f"[{dt.datetime.now(KST):%Y-%m-%d %H:%M:%S}] {channels.redact(msg)}", file=sys.stderr, flush=True)


def is_live(flag: bool, today: dt.date) -> bool:
    return bool(flag) and today >= dt.date.fromisoformat(policy.CONFIG["first_live_date"])


def has_placeholder(text: str) -> bool:
    return bool(UPPER_PLACEHOLDER.search(text) or WORD_PLACEHOLDER.search(text))


def content_problems(row: dict) -> list[str]:
    pid, channel, body = row.get(H_ID, ""), row.get(H_CHANNEL, ""), row.get(H_BODY, "")
    rule = row.get(H_RULE, "").lstrip()
    errs = []
    if "." in pid:
        errs.append("multi-part post: replies are not automated")
    if rule.startswith(BLOCK_RULES):
        errs.append(f"rule check says {rule[:40]}")
    if not body.strip():
        errs.append("empty body")
    if row.get(H_TITLE, "").strip():
        errs.append("row has a title; only the body can be automated")
    if row.get(H_COMMENT, "").strip():
        errs.append("row has a first comment; replies are not automated")
    if has_placeholder(" ".join([body, row.get(H_TITLE, ""), row.get(H_COMMENT, "")])):
        errs.append("unfilled placeholder")
    ch = LINT_CHANNELS.get(channel)
    if ch and body.strip():
        errs += weekly.check(ch, body)
    return errs


def decide(row: dict, entry: dict | None, now: dt.datetime) -> tuple[str, str]:
    """(action, reason). action: publish | skip | missed | needs_human | unknown."""
    pid, channel = row.get(H_ID, ""), row.get(H_CHANNEL, "")
    if policy.route(pid, channel) != "auto":
        return "skip", "not an automatic row"
    if not policy.channel_enabled(channel):
        return "skip", "channel disabled"
    if row.get(H_STATUS, "").strip().lower() in DONE_STATUSES or row.get(H_LINK, "").strip():
        return "skip", "already done in the sheet"

    status = (entry or {}).get("status")
    if status == "publishing":
        return "unknown", "a previous run stopped mid-publish; check the account by hand"
    # A failed post is never retried: the alert tells a person to post it by hand, so a retry could double-post.
    if status in ("published", "unknown", "missed", "needs_human", "failed"):
        return "skip", f"state is {status}"

    try:
        day = dt.date.fromisoformat(row.get(H_DATE, "").strip())
        hour, minute = map(int, row.get(H_TIME, "").strip().split(":"))
        due = dt.datetime.combine(day, dt.time(hour, minute), KST)
    except ValueError:
        return "needs_human", "bad date or time in the sheet"
    today = now.astimezone(KST).date()
    if day > today:
        return "skip", "future date"
    if day < today:
        if day < dt.date.fromisoformat(policy.CONFIG["first_live_date"]):
            return "skip", "before first live date"
        return "missed", f"was due {day.isoformat()}, not posted"
    if now < due:
        return "skip", "not due yet"

    errs = content_problems(row)
    if errs:
        return "needs_human", "; ".join(errs)
    return "publish", ""


# ---------- sheet ----------

def read_rows() -> list[dict]:
    values = ps.gws("sheets", "spreadsheets", "values", "get",
                    params={"spreadsheetId": SHEET_ID, "range": "Posts!A:P"}).get("values", [])
    if not values or values[0] != ps.POSTS_HEADER:
        raise RuntimeError("Posts header does not match postsheet.POSTS_HEADER; refusing to run")
    rows = []
    for n, raw in enumerate(values[1:], 2):
        if raw and raw[0]:
            cells = list(raw) + [""] * (len(ps.POSTS_HEADER) - len(raw))
            rows.append({**dict(zip(ps.POSTS_HEADER, cells)), "_row": n})
    return rows


def write_back(post_id: str, url: str, day: str) -> None:
    """Set Status, Published link and Published date on this one row, located fresh by ID."""
    matches = [r for r in read_rows() if r[H_ID] == post_id]
    if len(matches) != 1:
        raise RuntimeError(f"{post_id}: found {len(matches)} rows, not writing")
    n = matches[0]["_row"]
    first, last = ps.POSTS_HEADER.index(H_STATUS), ps.POSTS_HEADER.index("Published date")
    rng = f"Posts!{chr(65 + first)}{n}:{chr(65 + last)}{n}"
    ps.gws("sheets", "spreadsheets", "values", "update",
           params={"spreadsheetId": SHEET_ID, "range": rng, "valueInputOption": "RAW"},
           body={"values": [["Posted", url, day]]})


# ---------- run ----------

def _result(row: dict, status: str, url: str = "", error: str = "") -> dict:
    channel = row.get(H_CHANNEL, "")
    return {"post_id": row.get(H_ID, ""), "channel": channel, "status": status, "url": url,
            "error": channels.redact(error) if error else "", "owner": policy.CONFIG["owners"].get(channel, ""),
            "text": row.get(H_BODY, "")}


def _sync_published(rows: list[dict], st: dict, write: Callable) -> None:
    """A post that went out but whose sheet write failed gets its cells filled on a later run."""
    for row in rows:
        entry = st.get(row[H_ID]) or {}
        if entry.get("status") != "published" or not entry.get("url"):
            continue
        if row.get(H_STATUS, "").strip().lower() in DONE_STATUSES or row.get(H_LINK, "").strip():
            continue
        try:
            write(row[H_ID], entry["url"], str(entry.get("at", ""))[:10])
        except Exception as e:
            log(f"{row[H_ID]}: sheet write still failing: {e}")


def _publish_live(row: dict, now: dt.datetime, read: Callable, write: Callable, publish: Callable,
                  secrets: dict) -> dict | None:
    pid, channel = row[H_ID], row[H_CHANNEL]
    try:  # the sheet may have changed since the run started
        fresh = [r for r in read() if r[H_ID] == pid]
    except Exception as e:
        return _result(row, "failed", error=f"could not re-read the sheet: {e}")
    if len(fresh) != 1:
        state.set_status(pid, "needs_human", channel=channel, error="row is missing or duplicated")
        return _result(row, "needs_human", error="row is missing or duplicated")
    row = fresh[0]
    action, reason = decide(row, state.load().get(pid), now)
    if action != "publish":
        if action == "skip":
            return None
        state.set_status(pid, action, channel=channel, error=reason)
        return _result(row, action, error=reason)

    if not state.claim(pid, channel):
        return None
    try:
        res = publish(channel, row[H_BODY], True, secrets)
    except Exception as e:  # after the claim we can't prove nothing was sent
        res = {"outcome": "unknown", "url": "", "error": str(e), "clicked": True}

    outcome, url, error = res.get("outcome"), res.get("url") or "", channels.redact(res.get("error") or "")
    if outcome == "published" and url:
        state.set_status(pid, "published", channel=channel, url=url, error="")
        try:
            write(pid, url, now.astimezone(KST).date().isoformat())
        except Exception as e:
            log(f"{pid}: published but the sheet write failed, will retry: {e}")
        return _result(row, "published", url=url)
    if res.get("clicked") is False and outcome in ("needs_human", "failed"):
        state.set_status(pid, outcome, channel=channel, error=error)
        return _result(row, outcome, error=error)
    if res.get("clicked") is False and outcome == "not_enabled":
        state.set_status(pid, "needs_human", channel=channel, error=error)
        return _result(row, "needs_human", error=error)
    state.set_status(pid, "unknown", channel=channel, url=url, error=error or "ambiguous result")
    return _result(row, "unknown", url=url, error=error or "ambiguous result")


def run(live_flag: bool = False, only: str | None = None, now: dt.datetime | None = None,
        read: Callable = read_rows, write: Callable = write_back, publish: Callable = channels.publish,
        secrets: dict | None = None) -> tuple[list[dict], bool]:
    now = now or dt.datetime.now(KST)
    live = is_live(live_flag, now.astimezone(KST).date())
    if live_flag and not live:
        log(f"--live ignored: first live date is {policy.CONFIG['first_live_date']}. Rehearsing.")
    secrets = channels.load_secrets() if secrets is None else secrets
    rows = read()
    st = state.load()  # a corrupt state file raises here, before anything is posted
    if live:
        _sync_published(rows, st, write)
    counts = Counter(r[H_ID] for r in rows)
    results: list[dict] = []
    for row in rows:
        pid, channel = row[H_ID], row[H_CHANNEL]
        if only and pid != only:
            continue
        action, reason = decide(row, st.get(pid), now)
        if action == "publish" and counts[pid] > 1:
            action, reason = "needs_human", "duplicate ID in the sheet"
        if action == "publish" and not channels.implemented(channel):
            log(f"{pid}: {channel} not implemented")
            continue
        if action == "skip":
            if only:
                log(f"{pid}: skipped ({reason})")
            continue
        if action != "publish":
            if live:
                state.set_status(pid, action, channel=channel, error=reason)
            results.append(_result(row, action, error=reason))
        elif live:
            res = _publish_live(row, now, read, write, publish, secrets)
            if res:
                results.append(res)
        else:
            try:
                res = publish(channel, row[H_BODY], False, secrets)
            except Exception as e:
                res = {"outcome": "failed", "error": str(e)}
            results.append(_result(row, res.get("outcome", "failed"), error=res.get("error") or ""))
    return results, live


def notify(results: list[dict]) -> None:
    """A notification problem must never affect post state."""
    if not results:
        return
    try:
        from automation.notify import notify_run
    except ImportError:
        return
    try:
        notify_run(results)
    except Exception as e:
        log(f"notify failed: {e}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--live", action="store_true", help="really post (also needs today >= first_live_date)")
    r.add_argument("--post", help="only this post ID")
    a = ap.parse_args(argv)

    lock_path = Path(str(policy.STATE_FILE) + ".run.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log("another publisher run is active; exiting")
            return 0
        results, live = run(a.live, a.post)
        log(f"{'LIVE' if live else 'rehearsal'}: {len(results)} result(s)")
        for x in results:
            log(f"  {x['post_id']} [{x['channel']}] {x['status']} {x['url']} {x['error']}".rstrip())
        if live:
            notify(results)
    return 1 if any(x["status"] in ("failed", "unknown", "needs_human", "missed") for x in results) else 0


if __name__ == "__main__":
    sys.exit(main())
