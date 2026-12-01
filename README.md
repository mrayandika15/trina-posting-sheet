# trina-posting-sheet

Watches how Trina AX shows up in AI answers and search, and recommends what to do next. It does three things:

1. **Checks AI answers.** Claude (Monday job, asked on main-server in an isolated sandbox), ChatGPT and Gemini (AI visibility API on main-server), and Google Search's 10 organic results (search API on main-server; Google's AI Overview and AI Mode are left out, Gemini covers Google's AI), for our own list of buyer questions.
2. **Finds the communities and pages that matter.** Reddit, HN, dev.to and GitHub threads that rank for those questions, and the pages AI keeps citing.
3. **Suggests detailed actions.** Recommendation cards in the Trina AX room "AX Marketing", each logged in the Actions tab of the content sheet.

Nothing here posts, comments, replies, votes or follows anywhere. People decide and act.

## Scheduled jobs (this Mac)

| Job | Plist | When | What |
|---|---|---|---|
| AI watch | `deploy/com.potenlab.ai-watch.plist` | every 15 min; the weekly check starts Monday 09:00 KST, cards go out daily | `python3 -m automation.watch tick` |
| Claude AI check | `deploy/com.potenlab.ai-mentions.plist` | Monday 07:00 WIB (09:00 KST) | `python3 app/ai_mentions.py run` |
| Marketing Board | `deploy/com.potenlab.marketing-board.plist` | always on | `python3 -m board.server` (127.0.0.1:8791) |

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
  (Google, ChatGPT, Gemini; Claude runs in its own Monday job, see "The Claude check is isolated" below). While questions are left, launchd's 15-minute `tick`
  looks every 30 minutes (09:00-21:00 KST), so the check finishes on Monday. After that, looks are random again
  (about 5 on a weekday, 2 on a weekend, 90+ minutes apart) and only send queued cards and reminders, at most 3 a day.
  `weekly_check: false` in `config/watch.json` goes back to checking on every look.
- **Daily searches**: Tuesday to Sunday, once Monday's check is done, each day re-searches `daily_google_searches` (4)
  questions on Google, stalest result first, so a fresh Reddit/HN/dev.to/GitHub thread becomes a card while it is still
  active (fresh threads go ahead of "Get listed" cards in the queue). The AI engines are still asked only on Monday.
- **Weekly report**: once per check week, one card in "AX Marketing" titled "Weekly AI report, week of …" with
  how many answers name Trina AX (and the change from the week before), results by engine, who AI recommends instead,
  the sites AI cites most, and a link to the Marketing Board. It goes out at the first look after every working engine
  has answered every question (an engine that is down is skipped), or 30 hours after Monday 09:00 at the latest.
  Suggestions that expired in the queue the week before are listed in it (the strongest 5 with links), so nothing is
  dropped silently. `weekly_report: false` in `config/watch.json` turns it off.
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

### The Claude check is isolated, on main-server

`app/ai_mentions.py` asks Claude through the Claude Code CLI. Run inside our own setup it saw our CLAUDE.md files
and memory, which name Trina AX, so its answers were biased (until 25 Nov 2026 one even said "I haven't changed
anything in this repo"). Now the Monday job (`deploy/com.potenlab.ai-mentions.plist`) asks Claude **on
main-server** over ssh:

- every question runs with `--safe-mode` (no CLAUDE.md, memory, skills, plugins, hooks or MCP; the subscription login
  still works) and `--exclude-dynamic-system-prompt-sections`, with web search as the only tool;
- from the empty sandbox `/var/tmp/ai-sandbox` (`CLAUDE_REMOTE_SANDBOX`); the run refuses to start if anything is in it;
- with main-server's own cswap accounts, in order (`CLAUDE_ACCOUNTS=7,8`, neither a Trina account; Claude can still see
  the signed-in email) and one pinned model (`CLAUDE_MODEL=claude-sonnet-5-5`), so weeks compare.

Without `CLAUDE_REMOTE` the same isolation runs on this Mac from `/Users/Shared/ai-sandbox`.
`tests/test_ai_mentions.py` fails if any of this is dropped.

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

## Outreach emails

After a **Get listed** card goes out, the watcher emails that site and asks it to add Trina AX, with an offer back
(`automation/outreach.py`, settings under `outreach` in `config/watch.json`).

1. **Address.** It reads the page, the home page and the contact/about pages (`contact_paths`). An address on the
   site's own domain wins; otherwise a company address from the site's home or contact pages (zimaspace.com lists
   icewhale.org). Never a free-mail address, a placeholder (`name@example.com`) or noreply/privacy/legal. No address:
   a "No email found" note goes to the room instead, with the contact page if there is one.
2. **Email.** Claude writes it from `config/brief.md` (the Treesoop section holds the offers, the Gemini evidence and
   Treesoop's Search Console numbers). It has to read as written to that one site, not as marketing: it opens with a
   specific thing from their page, asks in one sentence, gives a ready-to-paste entry for Trina AX in the same shape
   as their other entries (list item, table row), and offers one named post about them on the Treesoop blog (or the
   Trina AX blog for AI workspace companies, or an introduction to Treesoop's clients). First person, signed by
   `sender_name`. No PDF unless `attach` is true (a PDF from a stranger reads like an ad; the one-pagers in
   `docs/outreach/` stay for replies). Korean pages get Korean. A second pass humanizes it. Korean emails use Potenlab's own **korean-humanizer** skill in full (its
   rewrite rules, `ai-tells.md`, the official-writing guide, and `humanize_lint.mjs --compare`, which also catches a
   dropped number or date); it is read from the installed skill, so updates to it apply at once. English emails use
   the rules in the module (korean-humanizer is Korean-only). One more pass runs if the checker still finds tells. The opt-out line and
   the signature are added by code.
3. **Send.** From `Trina AX <contact@trina.app>` through Resend (trina.app is verified there), replies to
   contact@trina.app. Key: `RESEND_API_KEY` in `~/.config/trina-launch/env`.
4. **Report.** A reply in the card's thread in AX Marketing (every action card now opens its own thread), and an
   append-only row in the sheet's **Outreach** tab.

Limits: one email per site, ever (by registrable domain); only while the action's Status is still New (Doing means a
person is on it); `emails_per_day` (3) and `sites_per_look` (2); 09:00-21:00 KST.

**Dry run.** With `"send": false` (the default until the key is in), everything runs except the email: the draft goes
to the card's thread as "Email draft ... not sent yet". Switching `send` to true later sends those same drafts (if under
`draft_reuse_days` old), so what people read is what goes out.

```
python3 -m automation.outreach preview A-017   # find the address and write the email for one action; sends nothing
python3 -m automation.outreach status          # what was emailed, drafted, or had no address
```

## Reply drafts (community-humanizer)

After a **Reply in a thread** card goes out (Reddit or Clien link, row still New), the watcher runs
[community-humanizer](https://github.com/trina-app/community-humanizer) on that thread
(`automation/reply_drafts.py`, settings under `reply_drafts`). It reads real comments from other threads of the same
subreddit or board, writes three drafts in that community's voice, and picks the one that reads most human. The pick
and the other two go to the card's thread in AX Marketing **as is** (polishing them afterwards makes them read like AI
again), with that community's self-promotion rules. **Nothing is posted**: a person reads it, fixes anything that
isn't true for them, and posts it.

- It tells the tool to mention Trina AX only when it really answers the question, and then to say we built it. A
  draft that names Trina AX without that is flagged "Fix before posting".
- It refuses political threads and communities that ban AI-written content; that refusal goes to the thread, so
  nobody pastes an AI reply there.
- One draft a look, at most 4 a day, newest threads first; a failed run is retried once.
- Needs the full repo at `~/potenlab/community-humanizer` (`git clone https://github.com/trina-app/community-humanizer`):
  the `npx skills` install leaves out `communities/`, and without it the tool crashes.

```
python3 -m automation.reply_drafts preview A-011   # write the draft for one thread card; posts nothing
```

## Marketing Board

A read-only weekly report of the AI watch and the Content Plan sheet, for the AX Marketing team:
**https://potenlab-macbookpro.tail38376d.ts.net:8790** (tailnet only).

One page for the current check week (Monday 09:00 KST to Sunday): how many AI answers name Trina AX, who AI
recommends instead, results by engine, the sites AI cites most, posts published vs planned, list submissions, and a
week-by-week trend. The week filter in the top bar shows any earlier week with data (lists always show where they stand now). It is not a daily work tool: daily work happens in the AX Marketing room and the sheet, and the
board never writes to the sheet.

- `board/server.py` serves `board/dist` and `GET /api/board`. It reads the sheet with `gws` at most every 5 minutes
  (the Refresh button forces a read, at most once a minute) and the watcher's `app/data/watch/state.json`.
- `board/data.py` builds the JSON; one tab failing shows an error in that section only.
- `board/web` is the React (Vite) app built with shadcn/ui (Tailwind v4, Base UI, Recharts). Components live in `board/web/src/components/ui`; add more with `npx shadcn@latest add <name>` from `board/web`. Rebuild after changing it: `cd board/web && npm install && npm run build`.
- Tailscale: `tailscale serve --bg --https=8790 http://127.0.0.1:8791` (already set; `--https=8790 off` removes it).
- Log: `app/data/marketing-board.log`. Design rules: `DESIGN.md`.
