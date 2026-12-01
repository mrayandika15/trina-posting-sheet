# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

React (Vite), as the user asked. A small Python server in this repo serves the built app and a read-only JSON API. It runs on this Mac and is reached over Tailscale.

## Users

The Trina AX marketing team, as one team: work is not assigned to a person, so the board never splits or filters by name. They open the board about once a week, usually after the Monday AI check, to see whether AI answers are starting to name Trina AX and how the week went. It is not a daily tool: daily work happens in the AX Marketing room (suggestion cards) and the sheet.

## Product Purpose

The Marketing Board is the weekly progress view of the AI watch and the Content Plan sheet: AI visibility, who AI recommends instead, which sites AI cites, posts published and list submissions. Success: in under a minute the team can tell whether this week moved Trina AX forward, and which sites matter most.

## Positioning

It is a read-only window on the team's own sheet and watcher, live from the source. It never posts, comments, votes or follows anywhere, and it never edits the sheet.

## Operating Context

- Source of truth: the Google Sheet "Trina AX Content Plan" (tabs Content Plan, Actions, List tracker, Questions and others), read with `gws`.
- The AI watch (`automation/watch.py`) runs on the same Mac and keeps its state in `app/data/watch/state.json`. It sends suggestion cards to the "AX Marketing" room and logs them in the Actions tab.
- Times are KST. The Mac's clock is WIB.
- People change Status, Done link and Notes in the sheet itself.

## Capabilities and Constraints

- Read only. Status changes stay in the sheet (the user chose this).
- One page for the current check week (Monday 09:00 KST to Sunday). No task lists or per-item actions; those live in the room and the sheet (the user chose a weekly view).
- Facts come from the sheet, the watcher, `config/brief.md` and the trina-ax README only.
- Served on the Mac over Tailscale only. Not on the public internet.

## Evidence on Hand

Real data only: Content Plan posts, Actions rows, the 36 lists in List tracker, and this week's AI watch numbers. No invented metrics.

## Product Principles

1. What needs a person today comes first.
2. Every number links back to the sheet or the watcher it came from.
3. Read only: the sheet stays the one place people edit.
4. Say plainly when data is stale or a source failed.
