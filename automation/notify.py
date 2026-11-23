"""Launch automation cards for the Trina AX room.

The room's inbound "Other" app reads JSON {title, text, link, thread}. Good to know (server/src/rooms/apps):
- A card never mentions anyone: "@" is escaped and messages are stored with mentions '[]'. Owners are written by name.
- The card shows the title and the first 3 lines; the full text (max 4000 characters) stays in the message.
- Blank lines are dropped and Slack-style <...> tokens are rewritten, so exact copy text lives in the sheet.
- Without `thread`, identical text within 60 minutes becomes a reply to the first card, so each text names its item.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Callable, Optional

from automation.policy import CONFIG, ROOT, base_id, route

ENV_FILE = Path("~/.config/trina-launch/env").expanduser()
ENV_KEY = "TRINA_ROOM_WEBHOOK_URL"
NOTIFIED_FILE = ROOT / "app" / "data" / "automation" / "notified.json"
SHEET_ID = CONFIG["sheet_id"]
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"
KST = dt.timezone(dt.timedelta(hours=9))

TITLE_MAX = 200
LINE_MAX = 300
TEXT_MAX = 4000
TIMEOUT = 15
RETRY_DELAY = 2.0
REPEAT_DAYS = 3

POSTED = {"posted", "published"}
QUIET = {"skipped", "retired", "disabled", "dry_run", "dry-run", "not_due", "pending", "already_posted"}
DONE_ROW = {"Posted", "Skipped", "Draft"}
OPEN_LIST = {"", "To do"}
TOKEN_RE = re.compile(r"tax_in_[A-Za-z0-9_-]+")
SLACK_TOKEN_RE = re.compile(r"<[^<>|\s]+(?:\|[^<>]*)?>")

Sender = Callable[[str, bytes, dict, int], int]

ALERTS = {
    "failed": ("did not go out", "Post it by hand from the sheet, then save the link and mark it Posted."),
    "needs_human": ("needs a person before it can go out", "Open it in the sheet, sort it out, post it, then save the link."),
    "unknown": ("may or may not have gone out",
                "Check the account first. If it is live, save the link. Post it only if it is not there."),
    "missed": ("missed its scheduled time", "Check it is still right to post, then post it and save the link."),
}


class NotifyError(RuntimeError):
    """A failure whose message is safe to print: it never holds the webhook address."""


def _units(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def clip(s: str, limit: int) -> str:
    """At most `limit` UTF-16 units (what the server counts), cut at a word where possible, ending in an ellipsis."""
    if _units(s) <= limit:
        return s
    room, used, out = limit - 1, 0, []
    for ch in s:
        width = 2 if ord(ch) > 0xFFFF else 1
        if used + width > room:
            break
        out.append(ch)
        used += width
    cut = "".join(out)
    space = max(cut.rfind(" "), cut.rfind("\n"))
    if space > len(cut) * 0.6:
        cut = cut[:space]
    return cut.rstrip() + "…"


def _one_line(s: object, limit: int = LINE_MAX) -> str:
    return clip(" ".join(str(s or "").split()), limit)


def webhook_url() -> str:
    try:
        lines = ENV_FILE.read_text().splitlines()
    except OSError:
        raise NotifyError(f"Cannot read {ENV_FILE}.") from None
    for raw in lines:
        entry = raw.strip()
        if entry.startswith("export "):
            entry = entry[7:].strip()
        if entry.startswith(f"{ENV_KEY}="):
            url = entry.split("=", 1)[1].strip().strip("'\"")
            if url.startswith("https://"):
                return url
            raise NotifyError(f"{ENV_KEY} is not an https address.")
    raise NotifyError(f"{ENV_KEY} is not set in {ENV_FILE}.")


def _scrub(s: str, url: str = "") -> str:
    if url:
        s = s.replace(url, "[webhook]")
    return TOKEN_RE.sub("[webhook]", s)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirected POST would turn into a GET and look delivered
        return None


def http_sender(url: str, data: bytes, headers: dict, timeout: int) -> int:
    """POST and return the HTTP status. No proxy, no redirects. Network errors raise; send_card drops their detail."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as e:
        code = e.code
        e.close()
        return code


def send_card(title: str, text: str, link: Optional[str] = None, thread: Optional[str] = None,
              sender: Optional[Sender] = None, idem: Optional[str] = None) -> int:
    """Post one card and return the HTTP status. One retry on 5xx or a network error, under the same Idempotency-Key,
    so a retry after a lost answer cannot post twice. Raises NotifyError, which never contains the address."""
    url = webhook_url()
    send = sender or http_sender
    payload: dict = {"title": _one_line(_scrub(title, url), TITLE_MAX), "text": clip(_scrub(text, url).strip(), TEXT_MAX)}
    if link and link.startswith("https://"):
        payload["link"] = link
    if thread:
        payload["thread"] = _one_line(thread, 200)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "launch-notifier/1",
               "Idempotency-Key": idem or uuid.uuid4().hex}
    problem = ""
    for attempt in range(2):
        status = None
        try:
            status = send(url, data, headers, TIMEOUT)
        except Exception as e:  # noqa: BLE001  (only the class name is kept: messages can quote the address)
            problem = f"network error ({type(e).__name__})"
        if status is not None:
            if 200 <= status < 300:
                return status
            problem = f"HTTP {status}"
        if attempt == 0 and (status is None or status >= 500):
            time.sleep(RETRY_DELAY)
            continue
        break
    raise NotifyError(f"Card not delivered: {problem}.")


def sheet_link(post_id: str) -> str:
    return SHEET_URL


def _today() -> dt.date:
    return dt.datetime.now(KST).date()


def _idem(day: dt.date, *parts: object) -> str:
    return hashlib.sha256("\0".join([day.isoformat(), *map(str, parts)]).encode()).hexdigest()


def _owner(item: dict) -> str:
    return _one_line(item.get("owner"), 60) or CONFIG["owners"].get(item.get("channel", ""), "") or "Unassigned"


def alert_card(item: dict) -> dict:
    status = str(item.get("status") or "unknown").lower()
    what, todo = ALERTS.get(status, ALERTS["unknown"])
    pid, channel = str(item.get("post_id") or "?"), _one_line(item.get("channel"), 40) or "Unknown channel"
    happened = f"The {channel} post {what}."
    error = _one_line(_scrub(str(item.get("error") or "")), 180)
    if error:
        happened += f" Reason: {error}"
    head = [f"Owner: {_owner(item)}", _one_line(f"What happened: {happened}"), f"What to do: {todo}", f"Post: {pid}"]
    if item.get("url"):
        head.append(_one_line(f"Link: {item['url']}"))
    body = "\n".join(head)
    copy = str(item.get("text") or "").strip()
    # never offer ready-to-paste text while it may already be live, or when the room would rewrite it
    if copy and status != "unknown" and not SLACK_TOKEN_RE.search(copy):
        label = "\nText to copy (the sheet has the exact formatting):\n"
        marker = "\n[Cut here. The full text is in the sheet.]"
        room = TEXT_MAX - _units(body) - _units(label)
        if room > 200:
            if _units(copy) > room:
                copy = clip(copy, room - _units(marker)) + marker
            body += label + copy
    return {"title": f"Action needed: {channel} post {what} ({base_id(pid)})", "text": body, "link": sheet_link(pid)}


def log_card(items: list, day: dt.date) -> dict:
    lines = [f"{_one_line(i.get('channel'), 40)}: {_one_line(i.get('url'), 240) or 'link not captured'} ({i.get('post_id')})"
             for i in items]
    count = len(items)
    return {"title": f"Launch automation: {count} post{'s' if count != 1 else ''} went out",
            "text": clip(f"Published {day.isoformat()} KST\n" + "\n".join(lines), TEXT_MAX), "link": f"{SHEET_URL}?view=posts"}


def notify_run(results: list, sender: Optional[Sender] = None, today: Optional[dt.date] = None) -> dict:
    """One log card for what went out and one alert per problem. A card that fails never stops the others or the caller."""
    day = today or _today()
    out, alerts = [], []
    for item in results or []:
        status = str(item.get("status") or "unknown").lower()
        if status in POSTED:
            out.append(item)
        elif status not in QUIET:
            alerts.append(item)
    cards = ([log_card(out, day)] if out else []) + [alert_card(i) for i in alerts]
    return _deliver(cards, sender, day)


def _deliver(cards: list, sender: Optional[Sender], day: dt.date) -> dict:
    sent, failed = 0, []
    for c in cards:
        try:
            send_card(c["title"], c["text"], c.get("link"), sender=sender, idem=_idem(day, c["title"], c["text"]))
            sent += 1
        except NotifyError as e:
            failed.append({"title": c["title"], "error": str(e)})
    return {"sent": sent, "failed": failed}


def _gws_values(tab_range: str) -> list:
    env = dict(os.environ)
    env.setdefault("GOOGLE_WORKSPACE_CLI_CONFIG_DIR", str(Path("~/.config/gws-claude-dralaseo").expanduser()))
    env.setdefault("GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND", "file")
    params = json.dumps({"spreadsheetId": SHEET_ID, "range": tab_range})
    r = subprocess.run(["gws", "sheets", "spreadsheets", "values", "get", "--params", params],
                       capture_output=True, text=True, env=env, timeout=60)
    if r.returncode != 0:
        raise NotifyError(f"Could not read {tab_range}: {(r.stderr or r.stdout)[-300:]}")
    out = r.stdout
    return json.loads(out[out.find("{"):]).get("values", []) if "{" in out else []


def _table(values: list) -> list:
    if not values:
        return []
    head = [str(h).strip() for h in values[0]]
    rows = []
    for raw in values[1:]:
        row = dict(zip(head, [str(c).strip() for c in raw] + [""] * (len(head) - len(raw))))
        if row.get(head[0]):
            rows.append(row)
    return rows


def _fingerprint(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def queue_items(post_values: list, list_values: list, today: dt.date) -> list:
    """What people must do today: human posts due or overdue (one per post, not per part), and one Lists summary."""
    grouped: dict = {}
    for row in _table(post_values):
        grouped.setdefault(base_id(row["ID"]), []).append(row)
    items = []
    for pid, parts in grouped.items():
        channel = parts[0].get("Channel", "")
        if route(pid, channel) != "human" or parts[0].get("Status") == "Skipped":  # human items only
            continue
        waiting = [p for p in parts if p.get("Status") not in DONE_ROW]
        dated = []
        for p in waiting:
            try:
                dated.append((dt.date.fromisoformat(p.get("Date (KST)", "")), p))
            except ValueError:
                print(f"skipping {p['ID']}: no valid date", file=sys.stderr)
        if not dated:
            continue
        due, first = min(dated, key=lambda x: x[0])
        if due > today:
            continue
        late = (today - due).days
        owner = parts[0].get("Who posts", "").split("(")[0].strip() or CONFIG["owners"].get(channel, "") or "Unassigned"
        status = first.get("Status") or "To review"
        when = f"{due.isoformat()} {first.get('Time (KST)', '')}".strip()
        size = f" ({len(waiting)} parts open)" if len(parts) > 1 else ""
        lines = [f"Owner: {owner}",
                 f"Due: {when} KST" + (f", {late} day{'s' if late != 1 else ''} overdue" if late else ", today"),
                 f"Status: {status}{size}",
                 "What to do: review it, post it from your own account, then save the link in the sheet.",
                 f"Post: {pid}"]
        check = parts[0].get("Rule check before posting", "")
        if check.startswith(("FIX FIRST", "NOT VERIFIED")):
            lines.insert(3, _one_line(f"Rule check first: {check}", 200))
        title = f"{'Overdue' if late else 'Due today'}: {channel} post for {owner} ({pid})"
        items.append({"key": f"post:{pid}", "overdue": late > 0, "late": late, "title": title, "text": "\n".join(lines),
                      "link": sheet_link(pid), "fp": _fingerprint(due, owner, sorted(p.get("Status", "") for p in parts), late > 0)})
    items.sort(key=lambda i: (-i["late"], i["key"]))
    ready = [r for r in _table(list_values) if r.get("Decision") == "Ready" and r.get("Status", "") in OPEN_LIST]
    if ready:
        names = [r.get("Name") or r.get("ID", "") for r in ready]
        shown = ", ".join(names[:10]) + (f", and {len(names) - 10} more" if len(names) > 10 else "")
        text = "\n".join(["Owner: not assigned in the Lists tab. Please pick someone.",
                          f"{len(ready)} directories are ready and not submitted yet.",
                          "What to do: open Lists, submit with the prepared text, then save the status and link.",
                          _one_line(f"Next: {shown}")])
        items.append({"key": "lists:ready", "overdue": True, "late": 0, "title": f"Lists: {len(ready)} ready to submit",
                      "text": text, "link": SHEET_URL, "fp": _fingerprint(sorted(r["ID"] for r in ready))})
    return items


def should_send(entry: Optional[dict], item: dict, today: dt.date) -> bool:
    """At most once per item per KST day; an unchanged overdue item at most once every REPEAT_DAYS."""
    if not entry:
        return True
    try:
        last = dt.date.fromisoformat(entry.get("day", ""))
    except ValueError:
        return True
    if last >= today:
        return False
    return not (item["overdue"] and entry.get("fp") == item["fp"] and (today - last).days < REPEAT_DAYS)


def _load_state() -> dict:
    try:
        state = json.loads(NOTIFIED_FILE.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):  # starting empty here would re-send every card
        raise NotifyError(f"{NOTIFIED_FILE} is unreadable. Fix or remove it, then run again.") from None
    if not isinstance(state, dict):
        raise NotifyError(f"{NOTIFIED_FILE} is not a JSON object. Fix or remove it, then run again.")
    return state


def _save_state(state: dict) -> None:
    NOTIFIED_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(NOTIFIED_FILE.parent), prefix=".notified-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, NOTIFIED_FILE)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def plan_values(read: Callable[[str], list]) -> list:
    from automation import plan
    values = read(plan.RANGE)
    return plan.to_engine(values) if values and values[0] == plan.HEADER else values


def notify_human_queue(sender: Optional[Sender] = None, dry_run: bool = False, today: Optional[dt.date] = None,
                       reader: Optional[Callable[[str], list]] = None) -> dict:
    """Send what people must do today. Each card is recorded right after it is delivered, so a crash cannot repeat it."""
    day = today or _today()
    read = reader or _gws_values
    post_values, list_values = plan_values(read), read("Lists!A1:M200")
    if dry_run:
        state = _load_state()
        cards = [i for i in queue_items(post_values, list_values, day) if should_send(state.get(i["key"]), i, day)]
        return {"sent": 0, "failed": [], "cards": cards}
    NOTIFIED_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{NOTIFIED_FILE}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _load_state()
        cards = [i for i in queue_items(post_values, list_values, day) if should_send(state.get(i["key"]), i, day)]
        sent, failed = 0, []
        for c in cards:
            try:
                send_card(c["title"], c["text"], c["link"], sender=sender, idem=_idem(day, c["key"], c["fp"]))
            except NotifyError as e:
                failed.append({"title": c["title"], "error": str(e)})
                continue
            sent += 1
            state[c["key"]] = {"day": day.isoformat(), "fp": c["fp"]}
            _save_state(state)
    return {"sent": sent, "failed": failed, "cards": cards}


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m automation.notify")
    sub = parser.add_subparsers(dest="command", required=True)
    queue = sub.add_parser("queue", help="send today's human to-do cards")
    queue.add_argument("--dry-run", action="store_true", help="print the cards, send nothing")
    sub.add_parser("test", help="send one labelled setup test card")
    args = parser.parse_args(argv)
    try:
        if args.command == "test":
            status = send_card("Launch automation: test card", "Setup test from the launch automation. No action needed.", SHEET_URL)
            print(f"sent: HTTP {status}")
            return 0
        result = notify_human_queue(dry_run=args.dry_run)
    except (NotifyError, OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"notify failed: {_scrub(str(e))}", file=sys.stderr)
        return 1
    if args.dry_run:
        for c in result["cards"]:
            print(f"--- {c['title']}\n{c['text']}\n{c['link']}\n")
        print(f"dry run: {len(result['cards'])} card(s), nothing sent")
        return 0
    stamp = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    print(f"{stamp} sent {result['sent']} card(s), {len(result['failed'])} failed")
    for f in result["failed"]:
        print(f"  {f['title']}: {f['error']}", file=sys.stderr)
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
