# trina-posting-sheet

An agent researches each channel's current rules, drafts the launch posts, and lays everything
out in a Google Sheet in the same format Infrasity uses (Plan · Posts · Sources · How to post).
Human channels (Hacker News, Reddit, GeekNews, lists, issues) stay copy-and-paste. Weekly posts on the brand
accounts publish automatically; see "Automatic publishing" below.

```
channels.json ─> 1. research (WebFetch/WebSearch: live rules) ─> post / adapt / skip
                                                          │
brief.md + trina-ax README ─> 2. draft (follows the rules) ─> 3. lint (retry once)
                                                          │
                                   4. Google Sheet: Plan · Posts · Sources · How to post
```

## Use

```bash
python3 postsheet.py run --launch 2026-11-22           # research + draft + new sheet (T0 = launch day)
python3 postsheet.py generate --launch 2026-11-22 --only x-thread,threads
python3 postsheet.py check                             # re-run the checks on out/posts.json
python3 postsheet.py push --sheet-id <id>              # append rows/sources not in the sheet yet
```

Needs `claude` (logged in) and `gws` on PATH. `gws` uses `GOOGLE_WORKSPACE_CLI_CONFIG_DIR`
(default `~/.config/gws-claude-dralaseo`) with the file keyring.

## The sheet

| Tab | Columns | Like Infrasity's |
|---|---|---|
| **Plan** | Date · Day · Phase (T-1, T0, T+1…) · Workstream · Task · Owner · Why · Source · Done when · Status | "10-day plan" |
| **Posts** | ID · Date · Time · Channel · Where · Format · Who posts · Title (paste) · Body (paste) · Comment under the post (paste) · Rule check before posting · Source · Status · Published link · Published date · Notes | "OPs" + "Reddit" |
| **Sources** | Ref · Source · What it supports · Strength and caveats | "Sources" |
| **How to post** | Steps and rules for the person posting | — |
| **Tracker** (first tab) | A live mirror of Posts, read by the launch tracker dashboard. Don't edit it; edit Posts | — |

Status: To review → Approved → Posted (row turns green) or Skipped (greyed). A red rule check
means `FIX FIRST` (an automatic check failed), `NOT VERIFIED` (the agent couldn't read the rules
page, check by hand) or `SKIP` (the channel's rules don't allow this project).

## What the research step decides

- **post**: a normal post is allowed.
- **adapt**: allowed only in another form, e.g. r/selfhosted's New Project Megathread for projects
  under 3 months old, or HN, where the guidelines say "Please don't put generated text in HN
  posts", so the HN rows are fact bullets to answer from, not text to paste.
- **skip**: the rules exclude us, e.g. r/opensource bans AI-made projects since Oct 2026.

## Change what it writes

- Facts and rules: `config/brief.md` (the agent may only use facts from here and the README).
- Channels: `config/channels.json` — platform, workstream, where, who, day, time, format
  (`post`, `thread`, `replies`), limits, `research` (URLs + search query), and a brief.
- Voice: `agent/system.md`. Research behaviour: `agent/research.md`.

## Checks

Length limits per channel (X counts a URL as 23), number of parts, banned phrases (upvote
requests, hype words, "share one subscription" framing, also in the first comment), and Reddit
posts must say we built it.

```bash
python3 -m unittest discover -s tests
```

## Launch Tracker app

A small web app on top of the sheet: an overview (posted vs. planned, overdue, next up, by
person, schedule) and a Posts view where each person copies the text with one click, posts it
from their own account, then saves the status and live link back to the sheet.

- Code: `app/server.py` (Python standard library + `gws`) and `app/static/`.
- Runs under launchd (`~/Library/LaunchAgents/com.potenlab.launch-tracker.plist`) on
  `127.0.0.1:8791`, published tailnet-only with `tailscale serve --bg --https=8790 http://127.0.0.1:8791`.
- URL: https://potenlab-macbookpro.tail38376d.ts.net:8790
- It writes only Status, Published link, Published date and Notes. Every save is logged with the
  Tailscale user in `app/data/changes.log`.
- Restart: `launchctl kickstart -k gui/$(id -u)/com.potenlab.launch-tracker`.

## Scheduled jobs and logins (this Mac)

| Job | When | Plist |
|---|---|---|
| Launch Tracker app | always (KeepAlive) | `deploy/com.potenlab.launch-tracker.plist` |
| AI mention check | Monday 09:00 | `deploy/com.potenlab.ai-mentions.plist` |
| Weekly "what shipped" posts | Monday 09:30 | `deploy/com.potenlab.weekly-posts.plist` |

Install: `cp deploy/*.plist ~/Library/LaunchAgents/` then `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/<file>`.

- **Claude**: scheduled jobs use `CLAUDE_CMD="cswap run --auto --or-default --"`, because the plain `claude` login can expire.
- **Google Sheets**: gws in `~/.config/gws-claude-dralaseo` (file keyring).
- **GA4**: property 565563701 (owned by the Trina company Google account). The tracker reads it with a separate
  read-only gws login in `~/.config/gws-ga-readonly`, whose Google account is a Viewer on the property. Re-login:
  `GOOGLE_WORKSPACE_CLI_CONFIG_DIR=~/.config/gws-ga-readonly GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND=file gws auth login --scopes https://www.googleapis.com/auth/analytics.readonly`.
- **GitHub**: `gh` (stars, traffic, releases). Hacker News: public API, no login.

## Automatic publishing

`automation/` publishes only rows where `automation.policy.route()` returns `auto`: weekly posts on X (@trina_ax),
Threads (trina.team.ax) and Discord. LinkedIn stays a human item until it is added to `enabled_channels`.

- Run: `python3 -m automation.publisher run` rehearses (fills the composer, never presses Post). `--live` publishes, and only from `first_live_date` in `config/automation.json`.
- Each post gets one attempt. Failed, unknown or missed posts go to a person through a Trina AX card and the tracker's Needs You page.
- Daily card for human work: `python3 -m automation.notify queue [--dry-run]`.
- Secrets live in `~/.config/trina-launch/env`, never in this repo.
- launchd uses this Mac's clock (WIB): 07:00 AI check, 07:30 weekly drafts, 08:00 publish on Mondays = 09:00, 09:30, 10:00 KST.
