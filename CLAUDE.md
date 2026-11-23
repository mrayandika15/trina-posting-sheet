# trina-posting-sheet

Drafts launch posts into a Google Sheet for people to copy and paste. See README.md.

- Automation may publish only rows where `automation.policy.route()` returns 'auto'; never Hacker News, Reddit, GeekNews or personal accounts; no replies, likes, follows or votes.
- Facts come only from `config/brief.md` and the trina-ax README. Don't add claims to the brief without a source.
- `push --sheet-id` must stay append-only: never overwrite rows people have edited.
- Run `python3 -m unittest discover -s tests` before committing.
