import { useCallback, useEffect, useMemo, useState } from 'react';
import { ChevronLeft, ChevronRight, CircleAlert, RotateCw, Sheet } from 'lucide-react';
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Label, LabelList, Pie, PieChart, XAxis, YAxis } from 'recharts';
import { cn } from '@/lib/utils';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardAction, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '@/components/ui/card';
import { ChartContainer, ChartLegend, ChartLegendContent, ChartTooltip, ChartTooltipContent } from '@/components/ui/chart';
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from '@/components/ui/empty';
import { Progress } from '@/components/ui/progress';
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { addDays, ago, dayNum, dayShort, mondayOf, weekday } from './time.js';

const REFRESH_MS = 5 * 60e3;
const LIVE = ['Listed', 'Merged'];
const WAITING = ['PR open', 'Issue open'];
const READY = ['Ready to submit', 'Needs one fact'];
const PUBLISHED = ['Posted', 'Live'];
const US = 'Trina AX';

function useBoard() {
  const [state, setState] = useState({ data: null, error: '', loading: true });
  const load = useCallback(async (force = false) => {
    setState((s) => ({ ...s, loading: true }));
    try {
      const r = await fetch(`/api/board${force ? '?refresh=1' : ''}`, { cache: 'no-store' });
      if (!r.ok) throw new Error(`The board server answered ${r.status}.`);
      const data = await r.json();
      setState({ data, error: '', loading: false });
    } catch (e) {
      setState((s) => ({ ...s, error: e.message || 'The board server is unreachable.', loading: false }));
    }
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(() => load(), REFRESH_MS);
    return () => clearInterval(t);
  }, [load]);
  return [state, load];
}

const pct = (a, b) => (b ? Math.round((a / b) * 100) : 0);

function Problem({ text }) {
  return (
    <Alert variant="destructive">
      <CircleAlert />
      <AlertTitle>Could not read this part</AlertTitle>
      <AlertDescription>{text}</AlertDescription>
    </Alert>
  );
}

function Nothing({ title, text }) {
  return (
    <Empty className="h-full border border-dashed">
      <EmptyHeader>
        <EmptyTitle>{title}</EmptyTitle>
        <EmptyDescription>{text}</EmptyDescription>
      </EmptyHeader>
    </Empty>
  );
}

/* ---------- header ---------- */

const weekLabel = (start, current) => (start === current ? `This week · ${dayNum(start)} – ${dayNum(addDays(start, 6))}` : `${dayNum(start)} – ${dayNum(addDays(start, 6))}`);

function WeekPicker({ weeks, value, current, onChange }) {
  const i = weeks.indexOf(value);
  const items = weeks.map((w) => ({ value: w, label: weekLabel(w, current) }));
  return (
    <div className="flex items-center gap-1">
      <Button variant="ghost" size="icon-sm" aria-label="Previous week" disabled={i >= weeks.length - 1} onClick={() => onChange(weeks[i + 1])}>
        <ChevronLeft />
      </Button>
      <Select items={items} value={value} onValueChange={(v) => v && onChange(v)}>
        <SelectTrigger size="sm" className="min-w-52" aria-label="Week to show">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectGroup>
            {items.map((it) => <SelectItem key={it.value} value={it.value}>{it.label}</SelectItem>)}
          </SelectGroup>
        </SelectContent>
      </Select>
      <Button variant="ghost" size="icon-sm" aria-label="Next week" disabled={i <= 0} onClick={() => onChange(weeks[i - 1])}>
        <ChevronRight />
      </Button>
    </div>
  );
}

function TopBar({ data, picker, loading, error, onRefresh }) {
  return (
    <header className="sticky top-0 z-10 border-b bg-background/90 backdrop-blur">
      <div className="mx-auto flex h-14 max-w-[1600px] items-center gap-4 px-4 md:px-8">
        <span className="hidden text-base font-semibold tracking-tight sm:inline">Marketing Board</span>
        {picker}
        <div className="ml-auto flex items-center gap-2">
          <span className={cn('hidden text-xs lg:inline', error ? 'text-destructive' : 'text-muted-foreground')} aria-live="polite">
            {error ? 'Could not read the sheet' : data ? `Updated ${ago(data.generated_at)}` : 'Reading…'}
          </span>
          <Button variant="ghost" size="sm" onClick={() => onRefresh(true)} disabled={loading} aria-label="Read the sheet again">
            <RotateCw data-icon="inline-start" className={cn(loading && 'animate-spin motion-reduce:animate-none')} />
            <span className="hidden sm:inline">Refresh</span>
          </Button>
          {data && (
            <Button variant="outline" size="sm" render={<a href={data.sheet_url} target="_blank" rel="noopener noreferrer" />}>
              <Sheet data-icon="inline-start" />
              <span className="hidden sm:inline">Open sheet</span>
            </Button>
          )}
        </div>
      </div>
    </header>
  );
}

/* ---------- numbers ---------- */

function Kpi({ label, value, of, note, badge, children }) {
  return (
    <Card className="@container/card">
      <CardHeader>
        <CardDescription>{label}</CardDescription>
        <CardTitle className="text-3xl font-semibold tabular-nums @[240px]/card:text-4xl">
          {value}{of != null && <span className="text-lg font-normal text-muted-foreground">/{of}</span>}
        </CardTitle>
        {badge && <CardAction><Badge variant="destructive">{badge}</Badge></CardAction>}
      </CardHeader>
      <CardFooter className="flex-col items-stretch gap-2 border-t text-sm text-muted-foreground">
        {children}
        <span>{note}</span>
      </CardFooter>
    </Card>
  );
}

/* ---------- charts ---------- */

const aiOnly = (engines) => engines.filter((e) => e.key !== 'google');

function WhoAiNames({ ai }) {
  const named = aiOnly(ai.engines).reduce((s, e) => s + e.mentioned, 0);
  const rows = [...ai.competitors, { name: US, answers: named }].sort((a, b) => b.answers - a.answers);
  const config = { answers: { label: 'Answers that name it', color: 'var(--chart-2)' } };
  return (
    <Card className="lg:col-span-2">
      <CardHeader>
        <CardTitle>Who AI recommends</CardTitle>
        <CardDescription>How many of the week's AI answers (Claude, ChatGPT, Gemini) name each product.</CardDescription>
      </CardHeader>
      <CardContent>
        <ChartContainer config={config} className="aspect-auto w-full" style={{ height: rows.length * 34 + 8 }}>
          <BarChart data={rows} layout="vertical" margin={{ left: 0, right: 40 }}>
            <YAxis dataKey="name" type="category" tickLine={false} axisLine={false} width={132}
              tick={({ x, y, payload }) => (
                <text x={x} y={y} dy={4} textAnchor="end" className={payload.value === US ? 'fill-foreground font-semibold' : 'fill-muted-foreground'} fontSize={12}>{payload.value}</text>
              )} />
            <XAxis type="number" hide />
            <ChartTooltip cursor={false} content={<ChartTooltipContent hideIndicator />} />
            <Bar isAnimationActive={false} dataKey="answers" radius={5} barSize={20}>
              {rows.map((r) => <Cell key={r.name} fill={r.name === US ? 'var(--chart-1)' : 'var(--color-answers)'} />)}
              <LabelList dataKey="answers" position="right" offset={8} className="fill-foreground" fontSize={12} />
            </Bar>
          </BarChart>
        </ChartContainer>
      </CardContent>
    </Card>
  );
}

function ByEngine({ ai, current }) {
  const rows = ai.engines.map((e) => ({ engine: e.engine, asked: e.checked, named: e.mentioned }));
  const down = ai.engines.find((e) => e.checked === 0 && e.failing_since);
  const asking = current ? ai.engines.filter((e) => e.checked < e.questions && !(e.checked === 0 && e.failing_since)) : [];
  const config = { asked: { label: 'Answers checked', color: 'var(--chart-3)' }, named: { label: `Name ${US}`, color: 'var(--chart-1)' } };
  return (
    <Card>
      <CardHeader>
        <CardTitle>By engine</CardTitle>
        <CardDescription>Answers checked, and how many name {US}. For Google (normal results, no AI Overview), named means in the top 10.</CardDescription>
      </CardHeader>
      <CardContent className="flex-1">
        <ChartContainer config={config} className="aspect-auto h-64 w-full">
          <BarChart data={rows} margin={{ top: 20, left: -20, right: 4 }} barGap={4}>
            <CartesianGrid vertical={false} />
            <XAxis dataKey="engine" tickLine={false} axisLine={false} tickMargin={8} />
            <YAxis allowDecimals={false} tickLine={false} axisLine={false} />
            <ChartTooltip cursor={false} content={<ChartTooltipContent />} />
            <ChartLegend content={<ChartLegendContent />} />
            <Bar isAnimationActive={false} dataKey="asked" fill="var(--color-asked)" radius={[5, 5, 0, 0]} maxBarSize={28} />
            <Bar isAnimationActive={false} dataKey="named" fill="var(--color-named)" radius={[5, 5, 0, 0]} maxBarSize={28}>
              <LabelList dataKey="named" position="top" className="fill-foreground" fontSize={12} fontWeight={600} />
            </Bar>
          </BarChart>
        </ChartContainer>
      </CardContent>
      {down && (
        <CardFooter className="border-t">
          <p className="flex items-start gap-2 text-sm text-destructive">
            <CircleAlert className="mt-0.5 size-4 shrink-0" />
            {down.engine} wasn't checked: no signed-in account since {dayShort(down.failing_since.slice(0, 10))}.
          </p>
        </CardFooter>
      )}
      {!down && asking.length > 0 && (
        <CardFooter className="border-t">
          <p className="text-sm text-muted-foreground">
            Still asking: {asking.map((e) => `${e.engine} ${e.checked} of ${e.questions}`).join(', ')}. The watcher asks 4 questions every 30 minutes.
          </p>
        </CardFooter>
      )}
    </Card>
  );
}

function PostsWeek({ posts, week }) {
  const rows = Array.from({ length: 7 }, (_, i) => {
    const d = addDays(week.start, i);
    const day = posts.filter((p) => p.date === d);
    const pub = day.filter((p) => PUBLISHED.includes(p.status)).length;
    return { day: weekday(d), date: d, published: pub, planned: day.length - pub };
  });
  const config = { published: { label: 'Published', color: 'var(--chart-1)' }, planned: { label: 'Planned, not yet out', color: 'var(--chart-3)' } };
  return (
    <Card className="lg:col-span-2">
      <CardHeader>
        <CardTitle>{week.current ? 'Posts this week' : 'Posts that week'}</CardTitle>
        <CardDescription>Published means the sheet says Posted or Live.</CardDescription>
      </CardHeader>
      <CardContent>
        {rows.every((r) => r.published + r.planned === 0) ? <div className="h-60"><Nothing title="No posts that week" text="The Content Plan has no posts dated in this week." /></div> : (
        <ChartContainer config={config} className="aspect-auto h-60 w-full">
          <BarChart data={rows} margin={{ left: -20, right: 4, top: 8 }}>
            <CartesianGrid vertical={false} />
            <XAxis dataKey="day" tickLine={false} axisLine={false} tickMargin={8} />
            <YAxis allowDecimals={false} tickLine={false} axisLine={false} domain={[0, (m) => Math.max(3, m)]} />
            <ChartTooltip cursor={{ radius: 6 }} content={<ChartTooltipContent labelFormatter={(_, p) => (p?.[0] ? dayShort(p[0].payload.date) : '')} />} />
            <ChartLegend content={<ChartLegendContent />} />
            <Bar isAnimationActive={false} dataKey="published" stackId="a" fill="var(--color-published)" radius={4} maxBarSize={56} />
            <Bar isAnimationActive={false} dataKey="planned" stackId="a" fill="var(--color-planned)" radius={4} maxBarSize={56} stroke="var(--card)" strokeWidth={2} />
          </BarChart>
        </ChartContainer>
        )}
      </CardContent>
    </Card>
  );
}

function ListsDonut({ lists }) {
  const groups = [
    { key: 'live', label: 'Live', n: lists.filter((l) => LIVE.includes(l.status)).length, color: 'var(--chart-1)' },
    { key: 'waiting', label: 'Waiting on a maintainer', n: lists.filter((l) => WAITING.includes(l.status)).length, color: 'var(--chart-2)' },
    { key: 'ready', label: 'Ready to submit', n: lists.filter((l) => READY.includes(l.status)).length, color: 'var(--chart-3)' },
    { key: 'other', label: 'Not eligible', n: lists.filter((l) => ![...LIVE, ...WAITING, ...READY].includes(l.status)).length, color: 'var(--chart-4)' },
  ];
  const config = Object.fromEntries(groups.map((g) => [g.key, { label: g.label, color: g.color }]));
  return (
    <Card>
      <CardHeader>
        <CardTitle>Lists and directories</CardTitle>
        <CardDescription>Where Trina AX is listed, or waiting to be.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col justify-center gap-4">
        <ChartContainer config={config} className="mx-auto aspect-square h-44">
          <PieChart>
            <ChartTooltip cursor={false} content={<ChartTooltipContent hideLabel nameKey="key" />} />
            <Pie data={groups} dataKey="n" nameKey="key" innerRadius={54} outerRadius={80} strokeWidth={3} paddingAngle={2}>
              {groups.map((g) => <Cell key={g.key} fill={`var(--color-${g.key})`} />)}
              <Label content={({ viewBox }) => (viewBox?.cx ? (
                <text x={viewBox.cx} y={viewBox.cy} textAnchor="middle" dominantBaseline="middle">
                  <tspan x={viewBox.cx} y={viewBox.cy - 4} className="fill-foreground text-2xl font-semibold">{groups[0].n}</tspan>
                  <tspan x={viewBox.cx} y={viewBox.cy + 16} className="fill-muted-foreground text-xs">of {lists.length} live</tspan>
                </text>
              ) : null)} />
            </Pie>
          </PieChart>
        </ChartContainer>
        <ul className="flex flex-col gap-1.5 text-sm">
          {groups.map((g) => (
            <li key={g.key} className="flex items-center gap-2">
              <span className="size-2.5 rounded-sm" style={{ background: g.color }} />
              <span className="text-muted-foreground">{g.label}</span>
              <span className="ml-auto font-medium tabular-nums">{g.n}</span>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

function Sources({ ai }) {
  const max = Math.max(1, ...ai.sources.map((s) => s.answers));
  return (
    <Card className="lg:col-span-2">
      <CardHeader>
        <CardTitle>Sites AI leans on</CardTitle>
        <CardDescription>Cited in the most answers that week. Being mentioned on these is what moves the numbers above.</CardDescription>
      </CardHeader>
      <CardContent>
        {ai.sources.length === 0 ? <Nothing title="No sources yet" text="They appear after the Monday check." /> : (
          <ul className="flex flex-col gap-2">
            {ai.sources.map((s) => (
              <li key={s.name} className="grid grid-cols-[minmax(0,1fr)_3rem] items-center gap-3 text-sm">
                <span className="relative flex h-9 items-center overflow-hidden rounded-md px-3">
                  <span className="absolute inset-y-0 left-0 rounded-md bg-muted" style={{ width: `${(s.answers / max) * 100}%` }} />
                  <span className="relative truncate font-medium">{s.name}</span>
                </span>
                <span className="text-right font-medium tabular-nums">{s.answers}</span>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

const LEVEL_COLORS = { High: 'var(--chart-1)', Medium: 'var(--chart-2)', Low: 'color-mix(in oklch, var(--muted-foreground) 45%, transparent)' };

function SuggestionSources({ ai }) {
  const sg = ai.suggestions;
  const config = Object.fromEntries(Object.entries(LEVEL_COLORS).map(([k, color]) => [k, { label: `${k} priority`, color }]));
  return (
    <Card className="lg:col-span-3">
      <CardHeader>
        <CardTitle>Where suggestions came from</CardTitle>
        <CardDescription>
          Suggestions found that week, by where we found them and their priority. One found on Google and cited by ChatGPT counts in both rows.
        </CardDescription>
        {sg.total > 0 && (
          <CardAction className="flex flex-wrap justify-end gap-1.5">
            {Object.entries(LEVEL_COLORS).map(([l, color]) => (
              <Badge key={l} variant="outline" className="gap-1.5 tabular-nums">
                <span className="size-2 rounded-full" style={{ background: color }} aria-hidden="true" />{sg.by_level[l]} {l.toLowerCase()}
              </Badge>
            ))}
          </CardAction>
        )}
      </CardHeader>
      <CardContent>
        {sg.total === 0 ? <Nothing title="No suggestions yet" text="They appear as the week's searches and AI answers come in." /> : (
          <ChartContainer config={config} className="aspect-auto h-56 w-full">
            <BarChart data={sg.by_source} layout="vertical" margin={{ left: 8, right: 24 }} barCategoryGap={10}>
              <CartesianGrid horizontal={false} />
              <XAxis type="number" allowDecimals={false} tickLine={false} axisLine={false} />
              <YAxis type="category" dataKey="source" tickLine={false} axisLine={false} width={72} />
              <ChartTooltip cursor={false} content={<ChartTooltipContent />} />
              {Object.keys(LEVEL_COLORS).map((l, i, all) => (
                <Bar key={l} isAnimationActive={false} dataKey={l} stackId="p" fill={`var(--color-${l})`} maxBarSize={26}
                  radius={i === all.length - 1 ? [0, 5, 5, 0] : 0} />
              ))}
            </BarChart>
          </ChartContainer>
        )}
      </CardContent>
      <CardFooter className="border-t">
        <p className="text-sm text-muted-foreground">
          High: a fresh thread in Google's top 3, or a page that 3 or more sources or questions point to. Medium: 2. Low: 1. High goes to the room first.
        </p>
      </CardFooter>
    </Card>
  );
}

function WhereWeShow({ ai }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Where {US} shows up</CardTitle>
        <CardDescription>Questions whose answers named us that week.</CardDescription>
      </CardHeader>
      <CardContent className="flex-1">
        {ai.named.length === 0 ? <Nothing title="Not named yet" text="No answer named Trina AX that week." /> : (
          <ul className="flex flex-col divide-y">
            {ai.named.map((q) => (
              <li key={q.id} className="flex flex-col gap-1.5 py-3 first:pt-0 last:pb-0">
                <span className="text-sm font-medium">{q.question}</span>
                <span className="flex flex-wrap gap-1">{q.engines.map((e) => <Badge key={e} variant="secondary">{e}</Badge>)}</span>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

function Trend({ ai, selected }) {
  const rows = ai.trend.map((t) => ({ ...t, label: dayNum(t.week), share: pct(t.named, t.checked) }));
  const config = { share: { label: `Answers naming ${US} (%)`, color: 'var(--chart-1)' } };
  return (
    <Card className="lg:col-span-3">
      <CardHeader>
        <CardTitle>Week by week</CardTitle>
        <CardDescription>Share of checked answers that name {US}, one point per Monday check.</CardDescription>
      </CardHeader>
      <CardContent>
        {rows.length < 2 ? (
          <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed py-10 text-center">
            <p className="text-3xl font-semibold tabular-nums">{rows[0]?.share ?? 0}%</p>
            <p className="text-sm text-muted-foreground">This is the first week. The line starts after the next Monday check.</p>
          </div>
        ) : (
          <ChartContainer config={config} className="aspect-auto h-56 w-full">
            <AreaChart data={rows} margin={{ left: -20, right: 12, top: 12 }}>
              <defs>
                <linearGradient id="fillShare" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="var(--color-share)" stopOpacity={0.3} />
                  <stop offset="95%" stopColor="var(--color-share)" stopOpacity={0.02} />
                </linearGradient>
              </defs>
              <CartesianGrid vertical={false} />
              <XAxis dataKey="label" tickLine={false} axisLine={false} tickMargin={8} />
              <YAxis tickLine={false} axisLine={false} unit="%" allowDecimals={false} />
              <ChartTooltip content={<ChartTooltipContent />} />
              <Area isAnimationActive={false} dataKey="share" type="monotone" stroke="var(--color-share)" strokeWidth={2} fill="url(#fillShare)"
                dot={({ cx, cy, payload }) => <circle key={payload.week} cx={cx} cy={cy} r={payload.week === selected ? 5 : 3} fill={payload.week === selected ? 'var(--color-share)' : 'var(--card)'} stroke="var(--color-share)" strokeWidth={2} />} />
            </AreaChart>
          </ChartContainer>
        )}
      </CardContent>
    </Card>
  );
}

/* ---------- page ---------- */

function Week({ data, week }) {
  const ai = data.ai?.weeks?.[week.start] ? { ...data.ai.weeks[week.start], trend: data.ai.trend } : null;
  const noCheck = data.ai && !ai;
  const weekPosts = data.posts.filter((p) => p.date >= week.start && p.date <= week.end);
  const published = weekPosts.filter((p) => PUBLISHED.includes(p.status)).length;
  const found = data.actions.filter((a) => a.found.slice(0, 10) >= week.start && a.found.slice(0, 10) <= week.end);
  const done = data.actions.filter((a) => a.status === 'Done').length;
  const live = data.lists.filter((l) => LIVE.includes(l.status)).length;
  const named = ai ? aiOnly(ai.engines).reduce((s, e) => s + e.mentioned, 0) : 0;
  const checked = ai ? aiOnly(ai.engines).reduce((s, e) => s + e.checked, 0) : 0;
  const down = ai?.engines.find((e) => e.checked === 0 && e.failing_since);

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        <h1 className="text-3xl font-semibold tracking-tight">{week.current ? 'This week' : `Week of ${dayShort(week.start)}`}</h1>
        <p className="text-sm text-muted-foreground">
          {dayShort(week.start)} – {dayShort(week.end)}. {week.current ? 'The AI check runs every Monday from 09:00 KST.' : 'A past week. Lists show where they stand now; they are not tracked week by week.'}
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Kpi label={`AI answers naming ${US}`} value={named} of={checked} badge={down ? `${down.engine} down` : null}
          note={noCheck ? 'No AI check ran this week' : `${pct(named, checked)}% of the week's answers`} />
        <Kpi label="Posts published" value={published} of={weekPosts.length}
          note={data.errors.posts ? 'Content Plan unreadable' : `${weekPosts.length - published} planned ${week.current ? 'this' : 'that'} week not out yet`}>
          <Progress value={pct(published, weekPosts.length)} aria-label="Share of this week's posts published" />
        </Kpi>
        <Kpi label="New suggestions" value={found.length}
          note={data.errors.actions ? 'Actions tab unreadable' : `${done} done in total so far`} />
        <Kpi label={week.current ? 'Lists showing Trina AX' : 'Lists showing Trina AX (now)'} value={live} of={data.lists.length}
          note={`${data.lists.filter((l) => READY.includes(l.status)).length} ready to submit`}>
          <Progress value={pct(live, data.lists.length)} aria-label="Share of lists that show Trina AX" />
        </Kpi>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        {ai ? <><WhoAiNames ai={ai} /><ByEngine ai={ai} current={week.current} /></>
          : noCheck ? <div className="lg:col-span-3"><Nothing title="No AI check this week" text="The AI watch has no answers stored for this week." /></div>
          : <div className="lg:col-span-3"><Problem text={data.errors.ai || 'No AI watch data yet.'} /></div>}
        {data.errors.posts ? <div className="lg:col-span-2"><Problem text={data.errors.posts} /></div> : <PostsWeek posts={data.posts} week={week} />}
        {data.errors.lists ? <Problem text={data.errors.lists} /> : <ListsDonut lists={data.lists} />}
        {ai && <><Sources ai={ai} /><WhereWeShow ai={ai} />{ai.suggestions && <SuggestionSources ai={ai} />}</>}
        {data.ai && <Trend ai={data.ai} selected={week.start} />}
      </div>
    </div>
  );
}

function Loading() {
  return (
    <div className="flex flex-col gap-6" aria-busy="true" aria-label="Loading the board">
      <Skeleton className="h-9 w-48" />
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-36 rounded-xl" />)}
      </div>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Skeleton className="h-80 rounded-xl lg:col-span-2" />
        <Skeleton className="h-80 rounded-xl" />
      </div>
    </div>
  );
}

export default function App() {
  const [{ data, error, loading }, load] = useBoard();
  const [picked, setPicked] = useState(() => (/^#\d{4}-\d{2}-\d{2}$/.test(window.location.hash) ? window.location.hash.slice(1) : ''));
  useEffect(() => {
    const on = () => setPicked(/^#\d{4}-\d{2}-\d{2}$/.test(window.location.hash) ? window.location.hash.slice(1) : '');
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  const current = data ? (data.ai?.week_start || mondayOf(data.today)).slice(0, 10) : '';
  const weeks = useMemo(() => {
    if (!data) return [];
    const seen = new Set([current, ...Object.keys(data.ai?.weeks || {})]);
    data.posts.forEach((p) => seen.add(mondayOf(p.date)));
    data.actions.forEach((a) => /^\d{4}-\d{2}-\d{2}/.test(a.found) && seen.add(mondayOf(a.found.slice(0, 10))));
    return [...seen].filter((w) => w <= current).sort().reverse();   // newest first, nothing after this week
  }, [data, current]);
  const start = weeks.includes(picked) ? picked : current;
  const week = data ? { start, end: addDays(start, 6), current: start === current } : null;
  const pick = (w) => {
    const hash = w === current ? '' : `#${w}`;
    window.history.replaceState(null, '', `${window.location.pathname}${hash}`);
    setPicked(w === current ? '' : w);
  };

  return (
    <div className="min-h-svh bg-muted/40">
      <TopBar data={data} loading={loading} error={error} onRefresh={load}
        picker={week && <WeekPicker weeks={weeks} value={start} current={current} onChange={pick} />} />
      <main className="mx-auto max-w-[1600px] p-4 md:p-8">
        {!data ? (error ? <Problem text={`${error} Check that the board server is running on this Mac.`} /> : <Loading />) : <Week data={data} week={week} />}
      </main>
      <footer className="mx-auto max-w-[1600px] px-4 pb-8 text-xs text-muted-foreground md:px-8">
        A weekly view, read only. Daily work happens in the AX Marketing room and the sheet.
      </footer>
    </div>
  );
}
