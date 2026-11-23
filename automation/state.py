"""Durable publish state: one JSON file, written atomically under a file lock.

{post_id: {status, channel, url, at, error, attempts}}

`publishing` is written before the Post click. A row found in `publishing` later means a run died
or the result was ambiguous, so it is never retried automatically.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import tempfile
from pathlib import Path
from typing import Iterator

from automation import policy

STATUSES = ("publishing", "published", "failed", "needs_human", "unknown", "missed")
MAX_ATTEMPTS = 3
KST = dt.timezone(dt.timedelta(hours=9))


class StateError(RuntimeError):
    """The state file can't be trusted. Callers must stop rather than treat it as empty."""


def _path(path: Path | None = None) -> Path:
    return Path(path or policy.STATE_FILE)


@contextlib.contextmanager
def locked(path: Path | None = None) -> Iterator[None]:
    """Exclusive lock across processes. Not reentrant: don't nest it."""
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(str(p) + ".lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read(p: Path) -> dict:
    try:
        raw = p.read_text()
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise StateError(f"state file {p} is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise StateError(f"state file {p} is not an object")
    return data


def _write(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    dir_fd = os.open(str(p.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def load(path: Path | None = None) -> dict:
    p = _path(path)
    with locked(p):
        return _read(p)


def save(data: dict, path: Path | None = None) -> None:
    p = _path(path)
    with locked(p):
        _write(p, data)


def _now() -> str:
    return dt.datetime.now(KST).isoformat(timespec="seconds")


def set_status(post_id: str, status: str, path: Path | None = None, **fields) -> dict:
    """Update one post's entry, keeping its other fields."""
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}")
    p = _path(path)
    with locked(p):
        data = _read(p)
        entry = dict(data.get(post_id) or {"channel": "", "url": "", "error": "", "attempts": 0})
        entry.update(fields)
        entry.update(status=status, at=_now())
        data[post_id] = entry
        _write(p, data)
        return entry


def claim(post_id: str, channel: str, path: Path | None = None) -> bool:
    """Durably move a post to `publishing`. False if it isn't safe to attempt it."""
    p = _path(path)
    with locked(p):
        data = _read(p)
        cur = data.get(post_id) or {}
        attempts = int(cur.get("attempts") or 0)
        if cur:  # one attempt only; anything already recorded belongs to a person now
            return False
        data[post_id] = {"status": "publishing", "channel": channel, "url": "", "at": _now(),
                         "error": "", "attempts": attempts + 1}
        _write(p, data)
        return True
