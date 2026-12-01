# Design

The Marketing Board (`board/web`) is a one-page weekly report built with shadcn/ui: a sticky top bar, then cards of numbers and charts on a light gray page. It uses the shadcn `base-nova` style (neutral grays, Geist font, Base UI primitives). The only color is blue for data, plus green, amber and red dots for status. It follows the device's light or dark setting.

## Color

All colors are shadcn tokens in `board/web/src/index.css`; components use the semantic names (`bg-card`, `text-muted-foreground`, `bg-destructive`), never raw values.

| Token | Use |
|---|---|
| `--chart-1` (strong blue) | Posts per day, "Named Trina AX", live lists, the focused data |
| `--chart-2` / `--chart-3` (soft blues) | "Answers checked", waiting and ready lists |
| `--chart-4` (gray) | Not-eligible lists |
| `--success` / `--warning` / `--destructive` | Status dots: done or live / waiting on someone else / needs a person or down |
| `--primary` (near black) | Primary buttons |

## Type

Geist Variable (installed with the app), tabular figures for every number. Page title `text-3xl` semibold, card titles `text-base` medium, KPI values `text-3xl`/`text-4xl`, body `text-sm`.

## Components (all from `src/components/ui`)

- **Top bar**: "Marketing Board" (text only, no logo), the week filter (previous/next arrows around a shadcn `Select` of every week with data, newest first, never a future week), "Updated …", Refresh and Open sheet. The chosen week sits in the URL hash (`#2026-11-16`), so a link opens the same week; this week has no hash.
- **KPI**: `Card` with label, big number ("/total" where it helps), a destructive `Badge` only for a problem, and a footer line or `Progress`.
- **Charts** (shadcn `Chart` / Recharts, no animation):
  - Who AI recommends: horizontal bars of answers naming each product, with Trina AX in strong blue and competitors in soft blue.
  - By engine: answers checked vs answers naming Trina AX.
  - Posts this week: Monday to Sunday, published stacked on planned.
  - Lists: donut with the live count in the middle.
  - Week by week: area line of the share of answers naming Trina AX (shows a single number until there are two weeks).
- **Bar list**: sites AI cites most, as soft fills with counts.
- **States**: `Skeleton` while loading, `Alert variant="destructive"` when a sheet tab fails, and `Empty` when there is nothing to show.
- **No people, no tasks**: nothing is split by person, and nothing on the page is a to-do.

## Layout

The page fills the screen, up to 1600px. KPIs are 4 across on wide screens, 2 on medium and 1 on phones. Below them is a 3-column grid: Who AI recommends (2 columns) and By engine, then Posts this week (2) and Lists, then Sites (2) and Where Trina AX shows up, then Week by week across the full width.
