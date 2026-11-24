# trina-posting-sheet

Checks AI answers, finds the communities and pages that matter, and recommends actions to the Trina AX room. See README.md.

- Nothing in this repo posts, comments, replies, votes or follows anywhere. It only recommends; people act.
- Facts come only from `config/brief.md` and the trina-ax README. Don't add claims to the brief without a source.
- Questions come from our own brief, README and the watcher's signals; never read the agency's sheets.
- Sheet writes are append-only; never overwrite cells people edit (Status, Done link, Notes, Question).
- Run `python3 -m unittest discover -s tests` before committing.
