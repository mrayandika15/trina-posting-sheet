"""The Content Plan tab, and its mapping to the row shape the publisher, notifier and weekly job use."""
from __future__ import annotations

import postsheet as ps

TAB = "Content Plan"
HEADER = ["Date", "Day", "Time (KST)", "Channel", "Where", "Mode", "Owner", "Pillar", "Topic", "Title", "Post copy",
          "First comment", "Check before posting", "Status", "Live link", "Posted on", "Notes", "ID"]
RANGE = f"'{TAB}'!A:R"
STATUSES = ["Draft", "To review", "Approved", "Posted", "Skipped"]
ENGINE = {"ID": "ID", "Date (KST)": "Date", "Time (KST)": "Time (KST)", "Channel": "Channel", "Where": "Where",
          "Who posts": "Owner", "Title (paste)": "Title", "Body (paste)": "Post copy",
          "Comment under the post (paste)": "First comment", "Rule check before posting": "Check before posting",
          "Status": "Status", "Published link": "Live link", "Published date": "Posted on", "Notes": "Notes"}


def col(name: str) -> str:
    return chr(65 + HEADER.index(name))


def to_engine(values: list) -> list:
    """Plan rows to [POSTS_HEADER, rows...], keeping row positions so a write lands on the right row."""
    if not values or values[0] != HEADER:
        raise RuntimeError("Content Plan header changed; refusing to run")
    out = [ps.POSTS_HEADER]
    for raw in values[1:]:
        cell = dict(zip(HEADER, list(raw) + [""] * (len(HEADER) - len(raw))))
        out.append([cell[ENGINE[h]] if h in ENGINE else ("Post" if h == "Format" and cell["ID"] else "")
                    for h in ps.POSTS_HEADER] if cell["ID"] else [])
    return out


def from_weekly(row: list, weekday: str) -> list:
    r = dict(zip(ps.POSTS_HEADER, row))
    cell = {ENGINE[h]: r[h] for h in ENGINE}
    cell.update({"Day": weekday, "Mode": "Auto", "Pillar": "What shipped", "Topic": "Weekly release update"})
    return [cell.get(h, "") for h in HEADER]
