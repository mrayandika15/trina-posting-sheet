"""Marketing Board server: the built React app plus GET /api/board. Read only.

    python3 -m board.server            # 127.0.0.1:8791, exposed on the tailnet by `tailscale serve`

The sheet is read with gws at most once every 5 minutes (?refresh=1 forces a read, at most once a minute).
"""
from __future__ import annotations

import json
import mimetypes
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from automation.sheets import gws
from board import data

DIST = Path(__file__).resolve().parent / "dist"
HOST, PORT = "127.0.0.1", int(os.environ.get("BOARD_PORT", "8791"))
TTL, MIN_REFRESH = 300, 60

_lock = threading.Lock()
_cache = {"at": 0.0, "body": b""}


def fetch(tab: str) -> list:
    r = gws("sheets", "spreadsheets", "values", "get",
            params={"spreadsheetId": data.SHEET_ID, "range": f"'{tab}'!A1:Z400"})
    return r.get("values", [])


def board(force: bool = False) -> bytes:
    with _lock:
        age = time.time() - _cache["at"]
        if _cache["body"] and (age < TTL and not (force and age >= MIN_REFRESH)):
            return _cache["body"]
        state, questions = data.read_local()
        body = json.dumps(data.build(fetch, state, questions), ensure_ascii=False).encode()
        _cache.update(at=time.time(), body=body)
        return body


class Handler(BaseHTTPRequestHandler):
    server_version = "MarketingBoard"

    def log_message(self, fmt, *args):  # one line per request on stderr, no query strings
        sys.stderr.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {self.command} {urlparse(self.path).path} {args[1] if len(args) > 1 else ''}\n")

    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/board":
            try:
                body = board(force=parse_qs(url.query).get("refresh") == ["1"])
                return self._send(200, body, "application/json; charset=utf-8")
            except Exception as e:  # noqa: BLE001
                return self._send(500, json.dumps({"error": str(e)[:200]}).encode(), "application/json")
        if url.path == "/healthz":
            return self._send(200, b"ok", "text/plain")
        rel = url.path.lstrip("/") or "index.html"
        f = (DIST / rel).resolve()
        if not str(f).startswith(str(DIST.resolve())) or not f.is_file():
            f = DIST / "index.html"  # single page app
        if not f.is_file():
            return self._send(503, b"Board not built yet: run npm run build in board/web", "text/plain")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        cache = "public, max-age=31536000, immutable" if "/assets/" in str(f) else "no-cache"
        self._send(200, f.read_bytes(), ctype, cache)

    do_HEAD = do_GET


def main() -> None:
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Marketing Board on http://{HOST}:{PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
