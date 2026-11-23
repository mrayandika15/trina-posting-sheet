# trina-posting-sheet

An agent drafts Trina AX launch posts for each channel and writes them into a Google Sheet.
People review the rows, then copy and paste them into the platform themselves. **Nothing here
posts anything.** Hacker News, Reddit and community posts come from real people on their own
accounts.

```
config/brief.md ─┐
config/channels.json ─┼─> Claude (one call per channel) ─> lint ─> out/posts.json ─> Google Sheet
trina-ax/README.md ─┘                                    (retry once on problems)
```

## Use

```bash
python3 postsheet.py run --start 2026-11-24          # draft every channel, create a new sheet
python3 postsheet.py generate --only x-thread,threads # redraft some channels
python3 postsheet.py check                           # re-run the checks on out/posts.json
python3 postsheet.py push --sheet-id <id>            # add rows whose ID isn't in the sheet yet
```

- `--start` is day 0. Each channel's `day` and `time_kst` set the row's date and time.
- `push --sheet-id` only appends new IDs, so people's Status, Notes and edits are kept.
- Needs `claude` (logged in) and `gws` on PATH. `gws` uses
  `GOOGLE_WORKSPACE_CLI_CONFIG_DIR` (default `~/.config/gws-claude-dralaseo`) with the file keyring.

## The sheet

One row per paste-block (an X thread is five rows: `x-thread.1` … `x-thread.5`).

| Column | Meaning |
|---|---|
| Date / Time (KST) | When to post |
| Who posts | Whose own account |
| Title (paste), Text (paste) | Copy these as they are |
| Before posting | One thing to check first. `FIX FIRST` (red) means an automatic check failed |
| Status | To review → Approved → Posted (row turns green), or Skipped |
| Posted URL, Notes | Filled by the person |

## Change what it writes

- **Facts and rules**: `config/brief.md`. The agent may only use facts from here and the README.
- **Channels**: `config/channels.json` — platform, where, who, day, time, format
  (`post`, `thread`, `replies`), limits, and a one-paragraph brief.
- **Voice**: `agent/system.md`.

## Checks (before anything reaches the sheet)

Length limits per channel (X counts a URL as 23), number of parts, banned phrases (upvote
requests, hype words, "share one subscription" framing), and Reddit posts must say we built it.
A failing draft is retried once with the problems listed; anything still failing is marked
`FIX FIRST` in the sheet.

```bash
python3 -m unittest discover -s tests
```
