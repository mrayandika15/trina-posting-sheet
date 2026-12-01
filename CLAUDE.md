# trina-posting-sheet

Checks AI answers, finds the communities and pages that matter, and recommends actions to the Trina AX room. See README.md.

- Nothing in this repo posts, comments, replies, votes or follows in communities. It recommends; people act.
- One exception (decided by Dion, 2026-12-01): `automation/outreach.py` emails the site behind a Get listed card
  from contact@trina.app, once per site, as the Trina AX team (signed by Dion, never Treesoop), with the offer from the brief's Outreach emails section. Keep its limits
  (own-site or company address only, never free-mail; Status still New; emails_per_day; opt-out line).
- Reply drafts (`automation/reply_drafts.py`, community-humanizer) only go to the room; people post them.
- Facts come only from `config/brief.md` and the trina-ax README. Don't add claims to the brief without a source.
- Questions come from our own brief, README and the watcher's signals; never read the agency's sheets.
- Sheet writes are append-only; never overwrite cells people edit (Status, Done link, Notes, Question).
- Run `python3 -m unittest discover -s tests` before committing.
