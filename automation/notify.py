"""Cards for the Trina AX room "AX Marketing", used by the AI watch.

The room's inbound "Other" app reads JSON {title, text, link, thread}. Good to know (server/src/rooms/apps):
- A card never mentions anyone: "@" is escaped and messages are stored with mentions '[]'.
- The card shows the title and the first 3 lines; the full text (max 4000 characters) stays in the message.
- Blank lines are dropped and Slack-style <...> tokens are rewritten.
- Without `thread`, identical text within 60 minutes becomes a reply to the first card, so each text names its item.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Callable, Optional

from automation.policy import CONFIG

ENV_FILE = Path("~/.config/trina-launch/env").expanduser()
ENV_KEY = "TRINA_ROOM_WEBHOOK_URL"
SHEET_ID = CONFIG["sheet_id"]
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"
KST = dt.timezone(dt.timedelta(hours=9))

TITLE_MAX = 200
LINE_MAX = 300
TEXT_MAX = 4000
TIMEOUT = 15
RETRY_DELAY = 2.0

TOKEN_RE = re.compile(r"tax_in_[A-Za-z0-9_-]+")

Sender = Callable[[str, bytes, dict, int], int]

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
              sender: Optional[Sender] = None, idem: Optional[str] = None, priority: Optional[str] = None,
              labels: Optional[list] = None) -> int:
    """Post one card and return the HTTP status. One retry on 5xx or a network error, under the same Idempotency-Key,
    so a retry after a lost answer cannot post twice. Raises NotifyError, which never contains the address."""
    url = webhook_url()
    send = sender or http_sender
    payload: dict = {"title": _one_line(_scrub(title, url), TITLE_MAX), "text": clip(_scrub(text, url).strip(), TEXT_MAX)}
    if link and link.startswith("https://"):
        payload["link"] = link
    if thread:
        payload["thread"] = _one_line(thread, 200)
    # Trina AX shows these as a priority badge and label chips (trina-ax PR #836); an older server ignores them
    if priority in ("high", "medium", "low"):
        payload["priority"] = priority
    if labels:
        payload["labels"] = [_one_line(_scrub(str(x), url), 40) for x in labels[:3]]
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


def _idem(day: dt.date, *parts: object) -> str:
    return hashlib.sha256("\0".join([day.isoformat(), *map(str, parts)]).encode()).hexdigest()


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m automation.notify")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("test", help="send one labelled setup test card")
    parser.parse_args(argv)
    try:
        status = send_card("AI watch: test card", "Setup test from the AI watch. No action needed.", SHEET_URL)
    except NotifyError as e:
        print(f"notify failed: {e}", file=sys.stderr)
        return 1
    print(f"sent: HTTP {status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
