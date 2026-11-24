# trina-posting-sheet

Watches how Trina AX shows up in AI answers and search, and recommends what to do next. It does three things:

1. **Checks AI answers.** Claude (Monday job on this Mac), ChatGPT and Gemini (AI visibility API on main-server), and Google Search with its AI Overview (search API on main-server), for our own list of buyer questions.
2. **Finds the communities and pages that matter.** Reddit, HN, dev.to and GitHub threads that rank for those questions, and the pages AI keeps citing.
3. **Suggests detailed actions.** Recommendation cards in the Trina AX room "AX Marketing", each logged in the Actions tab of the content sheet.

Nothing here posts, comments, replies, votes or follows anywhere. People decide and act.

## Scheduled jobs (this Mac)

| Job | Plist | When | What |
|---|---|---|---|
| AI watch | `deploy/com.potenlab.ai-watch.plist` | every 15 min; the weekly check starts Monday 09:00 KST, cards go out daily | `python3 -m automation.watch tick` |
| Claude AI check | `deploy/com.potenlab.ai-mentions.plist` | Monday 07:00 WIB (09:00 KST) | `python3 app/ai_mentions.py run` |

The Mac clock is WIB (UTC+7). The room webhook lives only in `~/.config/trina-launch/env` (`TRINA_ROOM_WEBHOOK_URL`), never in the repo. Google Sheets use `gws` with `GOOGLE_WORKSPACE_CLI_CONFIG_DIR=~/.config/gws-claude-dralaseo` and `GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND=file` (`automation/sheets.py`).

## Checks

```
python3 -m unittest discover -s tests
python3 -m automation.watch status
python3 -m automation.watch look --dry-run --force
python3 -m automation.questions show
```

## AI watch

`automation/watch.py` keeps an eye on Trina AX's AI visibility and community threads, the way a person would.
It only recommends: it never posts, comments, votes or replies anywhere, and cards have no owner.

- **When**: the AI visibility check is weekly. From Monday 09:00 KST each question is asked once per engine
  (Google, ChatGPT, Gemini; Claude runs in its own Monday job). While questions are left, launchd's 15-minute `tick`
  looks every 30 minutes (09:00-21:00 KST), so the check finishes on Monday. After that, looks are random again
  (about 5 on a weekday, 2 on a weekend, 90+ minutes apart) and only send queued cards and reminders, at most 3 a day.
  `weekly_check: false` in `config/watch.json` goes back to checking on every look.
- **A look**: up to 3 Google searches for questions not yet checked this week (Google Search API on main-server), collect finished
  ChatGPT/Gemini snapshots and trigger one 4-prompt `mode=batch` job when none is pending (AI Visibility API; Gemini
  is paused after 2 all-failed batches and retried once a day), and read the newest Claude file in `app/data/ai-mentions/`.
  Keys stay on main-server: every call runs there over `ssh -o BatchMode=yes`.
- **Recommendations** (logged in the sheet's **Actions** tab first, then a card in "AX Marketing"):
  Reply in a thread (Reddit/HN/dev.to/GitHub Discussions in Google's top 10, under 180 days old, fit checked by one
  Claude call; the reply must start with "I work on Trina AX"), Get listed (a page cited by AI answers for 3+ prompts or in
  Google's top 3, without Trina AX), Write a page (every engine names competitors, Google's top 5 has no neutral page),
  Reminder (still `New` after 2 days and still relevant, once).
- **Updates**: Win, Lost, Watch (a competitor in 5+ more prompts than a week ago), AI visibility (the score moved),
  Bot problem (Google API in cooldown or blocked, an engine failing over 24 h, a crashed look; once a day each).
- **Caps**: 3 recommendations a day, 2 h apart (a thread from the last day may skip the gap, not the cap); 2 updates a day;
  nothing at night. What can't go out waits in a queue and is dropped after 3 days. Each card has a stable idempotency key.
- **Actions tab**: `ID | Found | Type | Recommendation | Why | Link | Status | Done link | Notes`. The bot appends rows and
  never edits Status, Done link or Notes. Set Status to Doing, Done or Skipped; Done and Skipped stop reminders and repeats.

### Where the questions come from

The questions the watcher and the Monday Claude check ask are written and kept up to date by an agent
(`automation/questions.py`) and live in the sheet's **Questions** tab:
`ID | Question | Group | Core | Why | Source | Added | Status | Notes`. Sources are ours only: `config/brief.md`, the
trina-ax README (cached in `app/data/questions/`) and the phrasing the watcher sees. The agency's sheets are reference
only; nothing reads them.

- **build** (once): one Claude call writes 25 questions in buyer language, 15 of them core, across Looking for a tool,
  Comparing alternatives, Use case and Problem. The code checks count, core count, lengths, English, no Trina AX in a
  question and no (near-)duplicates, and writes nothing if any check fails. A question identical to an old
  `config/prompts.json` prompt keeps its old id (e.g. `p7`) so its history continues; new ones get `q01`, `q02`…, never reused.
- **Signals**: each look keeps new phrasing in `app/data/watch/state.json`: Google related searches, ChatGPT's own
  search queries, and titles of community threads judged to fit (deduped, newest 200).
- **refresh** (not on a schedule): at the end of a look, only when there are at least 8 new unused signals and at least
  7 days since the last change (`questions_refresh_min_signals`, `questions_refresh_min_days`). One Claude call proposes at
  most 3 swaps: add a question people really ask, retire a non-core question that keeps producing nothing new. Core
  questions are never retired automatically; at most 3 changes per 7 days. It queues one update card, `Questions updated: +N −M`,
  through the normal update queue and caps. A failed refresh is skipped quietly; it never breaks a look.
- **People own the tab too**: edit Question, Status (Active/Proposed/Retired), Core and Notes. The agent only appends rows
  and sets Status=Retired on rows it retires, and only while that row is still Active. An edited Question is that ID's
  question from then on.
- **The switch**: `"questions_source"` in `config/watch.json`. `"file"` uses `config/prompts.json`; `"sheet"` (now, since 2026-11-24) makes
  the watcher and `app/ai_mentions.py` use the Active rows of the Questions tab, falling back to the last good copy in
  `app/data/questions/active.json` if the tab can't be read (never an empty list).

```bash
python3 -m automation.questions build [--dry-run]      # once: write the 25 questions into a new Questions tab
python3 -m automation.questions refresh [--dry-run]    # swap up to 3 when due (the watcher also calls this)
python3 -m automation.questions show                   # the list, signals, and whether a refresh is due
```

```bash
python3 -m automation.watch look --dry-run [--force]   # look now, print the cards, send/append/save nothing
python3 -m automation.watch status                     # last look, next eligible time, cards today, pending, queue
python3 -m automation.watch tick                       # what launchd runs
```

Tunables: `config/watch.json`. State: `app/data/watch/state.json`. Log: `app/data/ai-watch.log`.
