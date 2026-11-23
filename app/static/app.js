/* Launch Tracker: reads /api/posts, writes status + link + note back to the sheet. */
(() => {
  'use strict';
  const $ = (s, el = document) => el.querySelector(s);
  const h = (tag, attrs = {}, ...kids) => {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : String(kid));
    return el;
  };

  const STATUSES = ['To review', 'Approved', 'Posted', 'Skipped'];
  const dayFmt = new Intl.DateTimeFormat('en-GB', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' });
  const longDayFmt = new Intl.DateTimeFormat('en-GB', { weekday: 'long', day: 'numeric', month: 'long', timeZone: 'UTC' });
  const rel = new Intl.RelativeTimeFormat('en', { numeric: 'auto' });
  const nf = new Intl.NumberFormat('en');

  let data = null;          // {posts, syncedAt, viewer, sheet, today}
  let loading = false;
  const dirty = new Set();  // post ids with unsaved edits

  // ---------- state in the URL ----------
  const params = () => new URLSearchParams(location.search);
  const VIEWS = ['posts', 'lists', 'issues', 'results', 'report'];
  const view = () => (VIEWS.includes(params().get('view')) ? params().get('view') : 'overview');
  function setParams(next, push = false) {
    const p = params();
    for (const [k, v] of Object.entries(next)) (v ? p.set(k, v) : p.delete(k));
    const url = `${location.pathname}${p.toString() ? '?' + p : ''}${location.hash}`;
    history[push ? 'pushState' : 'replaceState'](null, '', url);
    render();
  }

  // ---------- helpers ----------
  const day = (iso) => (iso ? dayFmt.format(new Date(iso + 'T00:00:00Z')) : '');
  const person = (p) => String(p.who || 'Unassigned').split(/[\s(]/)[0];
  const initials = (name) => name.slice(0, 2).toUpperCase();
  const isOpen = (p) => p.status !== 'Posted' && p.status !== 'Skipped';
  const isOverdue = (p) => isOpen(p) && !p.needsHuman && p.date && p.date < data.today;
  const isTodo = (p) => p.route === 'human' || p.needsHuman || p.handledByHuman;
  const setData = (j) => { data = { ...j, all: j.posts, posts: j.posts.filter(isTodo) }; };
  const failLabel = (p) => (p.automation && p.automation.status === 'unknown' ? 'Check First' : 'Failed');
  const pillClass = (p) => (p.needsHuman ? 'overdue' : isOverdue(p) ? 'overdue' : { Posted: 'posted', Approved: 'approved', 'To review': 'review', 'In progress': 'in-progress', Skipped: 'skipped' }[p.status] || '');
  const pillText = (p) => (p.needsHuman ? failLabel(p) : isOverdue(p) ? `${p.status} · Overdue` : p.status);
  const pill = (p) => h('span', { class: `pill ${pillClass(p)}`, text: pillText(p) });
  const safeUrl = (u) => (/^https?:\/\/\S+$/.test(u || '') ? u : null);
  const phase = (iso) => {
    const t0 = data.posts.reduce((m, p) => (p.date && (!m || p.date < m) ? p.date : m), '');
    if (!t0 || !iso) return '';
    const n = Math.round((Date.parse(iso) - Date.parse(t0)) / 864e5);
    return n === 0 ? 'T0' : n > 0 ? `T+${n}` : `T${n}`;
  };

  function toast(msg, bad = false) {
    const t = $('#toast');
    t.textContent = msg;
    t.className = `toast${bad ? ' bad' : ''}`;
    t.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { t.hidden = true; }, 3200);
  }

  async function copyText(text, btn) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = h('textarea', { class: 'sr', 'aria-hidden': 'true' });
      ta.value = text;
      document.body.append(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    if (btn) {
      const old = btn.textContent;
      btn.textContent = 'Copied';
      btn.classList.add('copied');
      setTimeout(() => { btn.textContent = old; btn.classList.remove('copied'); }, 1600);
    }
    toast('Copied. Paste it on the platform from your own account.');
  }

  // ---------- data ----------
  async function load(force = false) {
    if (loading) return;
    loading = true;
    $('#refresh').disabled = true;
    $('#sync-text').textContent = 'Syncing…';
    try {
      const r = await fetch('/api/posts' + (force ? '?t=' + Date.now() : ''), { cache: 'no-store' });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || `The server answered ${r.status}.`);
      setData(j);
      render();
    } catch (e) {
      showError(e.message || 'Couldn’t reach the tracker server. Check that you’re on the tailnet, then press Refresh.');
    } finally {
      loading = false;
      $('#refresh').disabled = false;
      syncText();
    }
  }

  function showError(msg) {
    const box = h('div', { class: 'error-box', role: 'alert', text: msg });
    const target = view() === 'posts' ? $('#post-list') : $('#kpis');
    target.replaceChildren(box);
  }

  function syncText() {
    if (!data) return;
    const s = Math.round(Date.now() / 1000 - data.syncedAt);
    $('#sync-text').textContent = `Synced ${s < 60 ? rel.format(-Math.max(s, 0), 'second') : rel.format(-Math.round(s / 60), 'minute')}`;
  }

  // ---------- render ----------
  function render() {
    const v = view();
    $('#view-overview').hidden = v !== 'overview';
    $('#view-posts').hidden = v !== 'posts';
    ['results', 'lists', 'issues', 'report'].forEach((k) => { $(`#view-${k}`).hidden = v !== k; });
    const names = { overview: 'Overview', posts: 'Needs You', results: 'Results', lists: 'Lists', issues: 'Issues', report: 'Report' };
    $('#crumb').textContent = names[v];
    document.title = `${names[v]} · Launch Tracker`;
    document.querySelectorAll('[data-nav]').forEach((a) => {
      const who = a.dataset.who;
      const cur = a.dataset.nav === v && (!who ? !(v === 'posts' && params().get('who')) : params().get('who') === who);
      if (cur) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
    $('#q').value = params().get('q') || '';
    if (!data) { skeleton(); return; }
    $('#sheet-link').href = data.sheet;
    $('#viewer').textContent = data.viewer ? `Signed in as ${data.viewer}` : '';
    $('#viewer').hidden = !data.viewer;
    $('#nav-open').textContent = nf.format(data.posts.filter(isOpen).length);
    renderPeopleNav();
    if (v === 'overview') renderOverview(); else if (v === 'posts') renderPosts(); else if (v === 'results') renderResults(); else if (v === 'lists') renderLists(); else if (v === 'issues') renderIssues(); else renderReport();
    syncText();
  }

  function skeleton() {
    $('#kpis').replaceChildren(...Array.from({ length: 5 }, () => h('div', { class: 'kpi' }, h('div', { class: 'skel', style: 'width:60%' }), h('div', { class: 'skel', style: 'width:40%;height:24px;margin-top:8px' }))));
    $('#post-list').replaceChildren(...Array.from({ length: 3 }, () => h('div', { class: 'post' }, h('div', { class: 'post-h' }, h('div', {}, h('div', { class: 'skel', style: 'width:30%' }), h('div', { class: 'skel', style: 'width:55%;height:20px;margin-top:8px' }))))));
  }

  function renderPeopleNav() {
    const people = [...new Set(data.posts.map(person))];
    $('#nav-people').replaceChildren(...people.map((name) => {
      const open = data.posts.filter((p) => person(p) === name && isOpen(p)).length;
      return h('a', { href: `?view=posts&who=${encodeURIComponent(name)}`, 'data-nav': 'posts', 'data-who': name },
        h('span', { class: 'avatar', 'aria-hidden': 'true', text: initials(name) }), name,
        h('span', { class: 'count', 'aria-label': `${open} open`, text: open ? String(open) : '' }));
    }));
  }

  function renderOverview() {
    const posts = data.posts;
    const live = posts.filter((p) => p.status !== 'Skipped');
    const posted = live.filter((p) => p.status === 'Posted').length;
    const over = live.filter(isOverdue).length;
    const failed = live.filter((p) => p.needsHuman);
    const t0 = posts.reduce((m, p) => (p.date && (!m || p.date < m) ? p.date : m), '');
    $('#ov-sub').textContent = t0
      ? `Launch day ${longDayFmt.format(new Date(t0 + 'T00:00:00Z'))} (T0). Today is ${phase(data.today) || 'before launch'}. All times KST.`
      : 'Planned posts vs. posted, from the posting sheet.';

    const kpi = (k, v, n, extra = '', cls = '') => h('div', { class: `kpi ${cls}` }, h('div', { class: 'k', text: k }), h('div', { class: 'v' }, nf.format(v), extra ? h('small', { text: extra }) : null), h('div', { class: 'n', text: n }));
    $('#kpis').replaceChildren(
      kpi('Posted', posted, live.length ? `${Math.round((posted / live.length) * 100)}% of planned` : 'Nothing planned', `/ ${nf.format(live.length)}`),
      kpi('Approved', live.filter((p) => p.status === 'Approved').length, 'Ready to paste'),
      kpi('To review', live.filter((p) => !p.needsHuman && (p.status === 'To review' || p.status === 'In progress')).length, 'Waiting for a person'),
      kpi('Overdue', over, over ? 'Date passed, not posted' : 'Nothing overdue', '', over ? 'bad' : ''),
      kpi('Failed automatic', failed.length, failed.length ? 'A person must step in' : 'Nothing failed', '', failed.length ? 'bad' : ''),
    );
    $('#ov-alert').replaceChildren(
      ...(data.automation && !data.automation.stateOk ? [h('div', { class: 'error-box', role: 'alert', text: 'The automation status file could not be read, so a failed post may be missing here. Refresh in a minute.' })] : []),
      ...(failed.length ? [h('a', { class: 'alert-link', href: '?view=posts&status=failed' },
        h('b', { text: `${failed.length} automatic post${failed.length > 1 ? 's' : ''} need${failed.length > 1 ? '' : 's'} you.` }), ' Open the steps →')] : []));

    const open = posts.filter(isOpen);
    const next = open.find((p) => p.needsHuman) || open.find((p) => p.date >= data.today) || open[0];
    if (!next) {
      $('#next').replaceChildren(h('p', { class: 'sub', text: 'Every planned post is out. Nice work.' }));
    } else {
      const earlier = open.filter((p) => p.date < data.today && p !== next).length;
      $('#next').replaceChildren(h('div', { class: 'next' },
        h('div', { class: 'when' }, h('span', { text: `${day(next.date)} · ${next.time} KST` }), h('span', { class: 'pill dark', text: phase(next.date) }), pill(next)),
        h('div', { class: 'what', text: `${next.channel} · ${next.where}` }),
        h('div', { class: 'meta' }, h('span', { class: 'avatar', 'aria-hidden': 'true', text: initials(person(next)) }), next.who,
          next.parts.length > 1 ? h('span', { text: `· ${next.parts.length} parts` }) : null),
        earlier ? h('div', { class: 'callout red', style: 'margin:0', text: `${earlier} earlier post${earlier > 1 ? 's are' : ' is'} past ${earlier > 1 ? 'their' : 'its'} date and not out yet.` }) : null,
        h('div', { class: 'actions' },
          h('a', { class: 'btn primary', href: `?view=posts#post-${next.id}` }, 'Open Post'),
          next.kind !== 'facts' && !next.needsHuman ? h('button', { class: 'btn', type: 'button', onclick: (e) => copyText(next.parts[0].body, e.currentTarget) }, 'Copy First Part') : null),
      ));
    }

    const people = [...new Set(posts.map(person))];
    $('#people').replaceChildren(...people.map((name) => {
      const mine = live.filter((p) => person(p) === name);
      const done = mine.filter((p) => p.status === 'Posted').length;
      const pct = mine.length ? (done / mine.length) * 100 : 0;
      return h('div', { class: 'person' },
        h('div', { class: 'row' }, h('span', { class: 'avatar', 'aria-hidden': 'true', text: initials(name) }), h('span', { class: 'name', text: name }), h('span', { class: 'num', text: `${done} of ${mine.length} posted` })),
        h('div', { class: 'bar', role: 'progressbar', 'aria-label': `${name} posted`, 'aria-valuemin': '0', 'aria-valuemax': String(mine.length), 'aria-valuenow': String(done) }, h('i', { style: `width:${pct}%` })),
        h('div', { class: 'chans', text: [...new Set(mine.map((p) => p.where))].join(' · ') || 'Nothing planned' }));
    }));

    const byDay = new Map();
    for (const p of posts) { if (!byDay.has(p.date)) byDay.set(p.date, []); byDay.get(p.date).push(p); }
    $('#schedule').replaceChildren(...[...byDay].map(([d, list]) => h('div', { class: 'day' },
      h('div', { class: 'day-h' }, h('span', { text: day(d) }), h('span', { class: 'pill', text: phase(d) }), d === data.today ? h('span', { class: 'pill dark', text: 'Today' }) : null),
      ...list.map((p) => h('a', { class: 'srow', href: `?view=posts#post-${p.id}` },
        h('span', { class: 't', text: p.time }), h('span', { class: 'c' }, p.channel, h('span', { class: 'cw', text: ` · ${p.where}` })), h('span', { class: 'w', text: p.where }),
        h('span', { class: 'p', text: person(p) }), pill(p))))));
  }

  function matches(p) {
    const who = params().get('who');
    const st = params().get('status');
    const q = (params().get('q') || '').trim().toLowerCase();
    if (who && person(p) !== who) return false;
    if (st === 'open' && !isOpen(p)) return false;
    if (st === 'failed' && !p.needsHuman) return false;
    if (st && st !== 'open' && st !== 'failed' && p.status !== st) return false;
    if (q) {
      const hay = [p.channel, p.where, p.who, p.title, ...p.parts.map((x) => `${x.label} ${x.body} ${x.comment}`)].join(' ').toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  }

  function renderPosts() {
    const people = ['', ...new Set(data.posts.map(person))];
    const who = params().get('who') || '';
    $('#who-seg').replaceChildren(...people.map((name) => h('button', {
      type: 'button', 'aria-pressed': String(who === name), onclick: () => setParams({ who: name }),
    }, name || 'Everyone')));
    $('#status-filter').value = params().get('status') || '';

    const list = data.posts.filter(matches).sort((a, b) => Number(b.needsHuman) - Number(a.needsHuman));
    if (!list.length) {
      $('#post-list').replaceChildren(h('div', { class: 'empty' },
        h('p', { text: 'No posts match these filters.' }),
        h('button', { class: 'btn', type: 'button', style: 'margin-top:12px', onclick: () => setParams({ who: '', status: '', q: '' }) }, 'Clear Filters')));
      return;
    }
    // keep forms people are typing in
    const existing = new Map([...document.querySelectorAll('.post')].map((el) => [el.dataset.id, el]));
    $('#post-list').replaceChildren(...list.map((p) => (dirty.has(p.id) && existing.get(p.id)) || postCard(p)));
    const target = location.hash.startsWith('#post-') && document.getElementById(location.hash.slice(1));
    if (target && !render.scrolled) {
      render.scrolled = true;
      target.classList.add('is-target');
      target.scrollIntoView({ block: 'start' });
    }
  }

  // ---------- simple "do this" post cards ----------
  const enc = encodeURIComponent;
  const firstLine = (t) => (t || '').replace(/\s+/g, ' ').trim().slice(0, 90) + ((t || '').length > 90 ? '…' : '');
  const subOf = (where) => ((where || '').match(/r\/([A-Za-z0-9_]+)/) || [])[1];

  // What one click can open, already filled in, and the copy steps that remain.
  function plan(p) {
    const parts = p.parts;
    const body = (i = 0) => parts[i] ? parts[i].body : '';
    const steps = [];
    let open = null;
    if (p.channel === 'X') {
      open = { label: 'Open X with Part 1 Filled In', href: `https://x.com/intent/post?text=${enc(body(0))}` };
      steps.push({ n: 'Post Part 1 from the window that opens.' });
      parts.slice(1).forEach((_, i) => steps.push({ n: `Reply to your last post with Part ${i + 2}.`, copy: body(i + 1), label: `Copy Part ${i + 2}` }));
    } else if (p.channel === 'Threads') {
      open = { label: 'Open Threads with the Text Filled In', href: `https://www.threads.net/intent/post?text=${enc(body(0))}` };
      steps.push({ n: 'Check it’s the Trina account, then press Post.' });
    } else if (p.channel === 'LinkedIn') {
      open = { label: 'Open LinkedIn', href: 'https://www.linkedin.com/feed/?shareActive=true' };
      steps.push({ n: 'Paste the post text and press Post.', copy: body(0), label: 'Copy Post Text' });
    } else if (p.channel === 'Reddit' && /megathread/i.test(p.format || '')) {
      const sub = subOf(p.where) || 'selfhosted';
      open = { label: `Find the Megathread in r/${sub}`, href: `https://www.reddit.com/r/${sub}/search/?q=${enc('New Project Megathread')}&restrict_sr=1&sort=new` };
      steps.push({ n: 'Open the newest “New Project Megathread” and paste this as a comment (not a new post).', copy: body(0), label: 'Copy Comment' });
    } else if (p.channel === 'Reddit') {
      const sub = subOf(p.where) || '';
      open = { label: `Open r/${sub} with the Post Filled In`, href: `https://www.reddit.com/r/${sub}/submit?title=${enc(p.title || '')}&text=${enc(body(0))}` };
      steps.push({ n: 'Pick the flair the subreddit asks for, then press Post.' });
      if (parts[0] && parts[0].comment) steps.push({ n: 'Right after posting, add this as the first comment on your post.', copy: parts[0].comment.replace(/\\n/g, '\n'), label: 'Copy First Comment' });
    } else if (p.channel === 'GeekNews') {
      open = { label: 'Open GeekNews', href: 'https://news.hada.io/write' };
      steps.push({ n: 'Choose the Show type. Paste the GitHub link as the URL.', copy: 'https://github.com/trina-app/trina-ax', label: 'Copy Link' });
      steps.push({ n: 'Paste the title.', copy: p.title, label: 'Copy Title' });
      steps.push({ n: 'Paste the text, then submit.', copy: body(0), label: 'Copy Text' });
    } else if (p.kind === 'facts') {
      steps.push({ n: 'Hacker News asks for your own words, so there is nothing to copy. When someone asks one of these questions in the Show HN thread, read the facts under Details and answer in your own words.' });
    } else {
      steps.push({ n: 'Paste the text on the platform.', copy: body(0), label: 'Copy Text' });
    }
    return { open, steps };
  }

  function failedCard(p) {
    const why = p.humanReason;
    const name = p.platformUrl ? `Open ${p.channel}` : '';
    return h('article', { class: 'post pc is-failed', id: `post-${p.id}`, 'data-id': p.id, 'aria-labelledby': `t-${p.id}` },
      h('div', { class: 'pc-h' },
        h('div', { style: 'min-width:0' },
          h('div', { class: 'meta' }, h('span', { text: `${day(p.date)} · ${p.time} KST` }), h('span', { class: 'avatar', 'aria-hidden': 'true', text: initials(person(p)) }), h('span', { text: person(p) })),
          h('h3', { id: `t-${p.id}`, text: `${p.channel} · ${p.where}` })),
        pill(p)),
      h('div', { class: 'fail-box' },
        h('b', { text: why.title }),
        h('p', {}, h('span', { class: 'fail-k', text: 'What happened: ' }), why.what),
        h('p', {}, h('span', { class: 'fail-k', text: 'What to do: ' }), why.action)),
      h('div', { class: 'fail-actions' },
        p.platformUrl ? h('a', { class: 'btn primary', href: p.platformUrl, target: '_blank', rel: 'noopener' }, `${name} ↗`) : null,
        ...p.parts.map((part, i) => h('button', { class: 'btn', type: 'button', onclick: (e) => copyText(part.body, e.currentTarget) }, p.parts.length > 1 ? `Copy Part ${i + 1}` : 'Copy Text'))),
      saveForm(p),
      h('details', { class: 'pc-more' },
        h('summary', { text: 'Details: full text and error' }),
        h('div', { class: 'pc-more-b' },
          p.automation && p.automation.error ? h('p', { class: 'pc-rule', text: p.automation.error }) : null,
          ...p.parts.map((part, i) => h('div', { class: 'field' },
            h('div', { class: 'field-h' }, h('span', { text: p.parts.length > 1 ? `Part ${i + 1}` : 'Text' })),
            h('pre', { text: part.body }))))));
  }

  function postCard(p) {
    if (p.needsHuman) return failedCard(p);
    const facts = p.kind === 'facts';
    const done = p.status === 'Posted';
    const skipped = p.status === 'Skipped';
    const { open, steps } = plan(p);
    const check = (p.check || '').replace(/^(FIX FIRST:|NOT VERIFIED, check by hand:|SKIP:)\s*/, '');
    const needsCheck = /^(FIX FIRST|NOT VERIFIED)/.test(p.check || '');

    const head = h('div', { class: 'pc-h' },
      h('div', { style: 'min-width:0' },
        h('div', { class: 'meta' }, h('span', { text: `${day(p.date)} · ${p.time} KST` }), h('span', { class: 'avatar', 'aria-hidden': 'true', text: initials(person(p)) }), h('span', { text: person(p) })),
        h('h3', { id: `t-${p.id}`, text: `${p.channel} · ${p.where}` })),
      pill(p));

    if (skipped) {
      return h('article', { class: 'post pc is-skipped', id: `post-${p.id}`, 'data-id': p.id, 'aria-labelledby': `t-${p.id}` }, head,
        h('p', { class: 'pc-note', text: `Nothing to do. ${firstLine(check)}` }));
    }

    const list = h('ol', { class: 'pc-steps' },
      open ? h('li', {}, h('a', { class: 'btn primary', href: open.href, target: '_blank', rel: 'noopener' }, `${open.label} ↗`)) : null,
      ...steps.map((s) => h('li', {},
        h('span', { class: 'pc-say', text: s.n }),
        s.copy ? h('div', { class: 'pc-copy' },
          h('button', { class: 'btn', type: 'button', onclick: (e) => copyText(s.copy, e.currentTarget) }, s.label),
          h('span', { class: 'pc-prev', text: firstLine(s.copy) })) : null)));

    const details = h('details', { class: 'pc-more' },
      h('summary', { text: facts ? 'Details: the facts to answer from' : 'Details: full text and rules' }),
      h('div', { class: 'pc-more-b' },
        check ? h('p', { class: 'pc-rule', text: check.replace(/ \| /g, '\n') }) : null,
        ...p.parts.map((part, i) => h('div', { class: 'field' },
          h('div', { class: 'field-h' }, h('span', { text: facts ? part.label : p.parts.length > 1 ? `Part ${i + 1}` : 'Text' })),
          h('pre', { text: part.body })))));

    return h('article', { class: `post pc${done ? ' is-done' : ''}`, id: `post-${p.id}`, 'data-id': p.id, 'aria-labelledby': `t-${p.id}` },
      head,
      needsCheck && !done ? h('p', { class: 'pc-warn' }, h('b', { text: 'Before you post: ' }), firstLine(check)) : null,
      done ? null : list,
      saveForm(p),
      details);
  }

  function saveForm(p) {
    const facts = p.kind === 'facts';
    const done = p.status === 'Posted';
    const ids = { l: `ln-${p.id}`, e: `er-${p.id}` };
    const err = h('p', { class: 'err', id: ids.e, 'aria-live': 'polite' });
    const link = h('input', { id: ids.l, name: 'link', type: 'url', inputmode: 'url', autocomplete: 'off', spellcheck: 'false', placeholder: 'https://…', 'aria-describedby': ids.e });
    link.value = p.link || '';
    link.addEventListener('input', () => dirty.add(p.id));

    async function send(status, href) {
      const r = await fetch(`/api/posts/${encodeURIComponent(p.id)}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status, link: href, note: p.notes || '' }) });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || 'Couldn’t save. Try again.');
      dirty.delete(p.id);
      const i = data.all.findIndex((x) => x.id === p.id);
      if (i >= 0) data.all[i] = j.post;
      data.posts = data.all.filter(isTodo);
      if (j.automation) data.automation = j.automation;
      render();
    }
    const btn = h('button', { class: 'btn primary', type: 'submit' }, done ? 'Update Link' : 'Mark as Posted');
    const undo = done ? h('button', { class: 'btn ghost sm', type: 'button', onclick: async () => {
      try { await send('To review', ''); toast('Moved back to To review.'); } catch (e) { err.textContent = e.message; }
    } }, 'Undo') : null;

    return h('form', { class: 'pc-done', novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      err.textContent = '';
      const href = link.value.trim();
      if (href && !safeUrl(href)) { err.textContent = 'Paste the full address of your post, starting with https://.'; link.focus(); return; }
      if (!href && !facts) { err.textContent = 'Paste the link to your live post first. Open your post and copy the address from the browser.'; link.focus(); return; }
      btn.disabled = true; btn.textContent = 'Saving…';
      try { await send('Posted', href); toast('Marked as posted. Thank you!'); }
      catch (e2) { err.textContent = e2.message; toast('Not saved. See the message on the post.', true); }
      finally { btn.disabled = false; btn.textContent = done ? 'Update Link' : 'Mark as Posted'; }
    } },
      h('label', { for: ids.l, text: done ? 'Your post' : (facts ? 'Done answering? Link to your reply (optional)' : 'Last step: paste the link to your post') }),
      h('div', { class: 'pc-row' }, link, btn, undo),
      done && safeUrl(p.link) ? h('a', { class: 'done-link', href: p.link, target: '_blank', rel: 'noopener' }, `Open your post ↗${p.published ? ` · posted ${day(p.published)}` : ''}`) : null,
      err);
  }

  // ---------- results ----------
  let results = null;
  let resultsLoading = false;
  const SVGNS = 'http://www.w3.org/2000/svg';
  const sv = (tag, attrs = {}, ...kids) => { const el = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v); kids.forEach((k) => el.append(k)); return el; };
  const SHEET_CHANNEL = { X: 'X', Threads: 'Threads', LinkedIn: 'LinkedIn', 'Hacker News': 'Hacker News', Reddit: 'Reddit', GeekNews: 'GeekNews' };

  async function loadResults(force = false) {
    if (resultsLoading) return;
    resultsLoading = true;
    const btn = $('#results-refresh');
    btn.disabled = true; btn.textContent = force ? 'Collecting…' : 'Loading…';
    try {
      const r = await fetch('/api/results' + (force ? '?refresh=1' : ''), { cache: 'no-store' });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || `The server answered ${r.status}.`);
      results = j;
      if (view() === 'results') renderResults(); else if (view() === 'report') renderReport();
      if (force) toast('Collected fresh numbers from GitHub and Hacker News.');
    } catch (e) {
      $('#r-kpis').replaceChildren(h('div', { class: 'error-box', role: 'alert', text: e.message }));
    } finally {
      resultsLoading = false; btn.disabled = false; btn.textContent = 'Collect Now';
    }
  }

  const kstRun = new Intl.DateTimeFormat('en-GB', { weekday: 'long', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'Asia/Seoul' });
  const autoCounts = (c) => {
    const bits = [`${nf.format(c.scheduled)} scheduled`, `${nf.format(c.published)} published`, `${nf.format(c.failed)} failed`];
    if (c.beforeLive) bits.push(`${nf.format(c.beforeLive)} before first live date`);
    return bits.join(' · ');
  };
  const autoWhen = (a) => `Next run ${kstRun.format(new Date(a.nextRun))} KST · First live ${day(a.firstLive)}`;

  function drawAuto() {
    const a = data && data.automation;
    if (!a) return;
    $('#auto-hint').textContent = 'Publishes without a person';
    $('#auto').replaceChildren(
      h('p', { class: 'auto-when', text: autoWhen(a) }),
      a.stateOk ? null : h('div', { class: 'callout red', style: 'margin:0 0 10px', text: 'The automation status file could not be read, so these counts may be out of date. Refresh in a minute.' }),
      ...a.channels.map((c) => h('div', { class: 'chan' },
        h('div', { class: 'auto-row' }, h('span', { class: 'name', text: c.channel }), h('span', { class: `num${c.failed ? ' bad' : ''}`, text: autoCounts(c) })),
        c.links.length ? h('div', { class: 'auto-links' }, ...c.links.map((l) => safeUrl(l.url) ? h('a', { href: l.url, target: '_blank', rel: 'noopener' }, `${day(l.date)} ↗`) : null)) : null)),
      a.notOnYet.length ? h('p', { class: 'hint', style: 'margin-top:8px', text: `${a.notOnYet.join(', ')} isn’t automatic yet, so its weekly posts are in Needs You.` }) : null,
      a.totals.failed ? h('a', { class: 'flag', href: '?view=posts&status=failed' }, `${a.totals.failed} failed. Open Needs You →`) : null);
  }

  function renderResults() {
    drawAuto();
    if (!results) {
      $('#r-kpis').replaceChildren(...Array.from({ length: 5 }, () => h('div', { class: 'kpi' }, h('div', { class: 'skel', style: 'width:60%' }), h('div', { class: 'skel', style: 'width:40%;height:24px;margin-top:8px' }))));
      loadResults();
      return;
    }
    const g = results.github;
    const t0 = data ? data.posts.reduce((m, p) => (p.date && (!m || p.date < m) ? p.date : m), '') : '';
    const kpi = (k, v, n, extra = '', cls = '') => h('div', { class: `kpi ${cls}` }, h('div', { class: 'k', text: k }), h('div', { class: 'v' }, v, extra ? h('small', { text: extra }) : null), h('div', { class: 'n', text: n }));
    if (g) {
      const since = t0 ? g.starsByDay.filter((d) => d.date >= t0).reduce((a, d) => a + d.count, 0) : 0;
      const wk = new Date(Date.now() - 7 * 864e5).toISOString().slice(0, 10);
      const last7 = g.starsByDay.filter((d) => d.date >= wk).reduce((a, d) => a + d.count, 0);
      const ga = results.ga4 && results.ga4.connected ? results.ga4.rows.reduce((a, r) => a + r.sessions, 0) : null;
      $('#r-kpis').replaceChildren(
        kpi('GitHub stars', nf.format(g.stars), `+${nf.format(last7)} in the last 7 days`),
        kpi('Stars since launch', `+${nf.format(since)}`, t0 ? `Since ${day(t0)} (T0)` : 'Launch day not set'),
        kpi('Repo visitors', nf.format(g.views14.uniques), `${nf.format(g.views14.count)} views, last 14 days`),
        kpi('HN mentions', nf.format((results.hn || []).length), 'Stories and comments'),
        ga == null ? kpi('Site sessions', '—', 'GA4 not connected yet', '', 'muted') : kpi('Site sessions', nf.format(ga), 'ax.trina.app, last 28 days'),
      );
      drawStars(g.starsByDay, t0);
      drawChannels(g.channels);
    } else {
      $('#r-kpis').replaceChildren(h('div', { class: 'error-box', role: 'alert', text: `GitHub numbers didn’t load: ${results.errors.github || 'unknown error'}. Check that gh is logged in on the server.` }));
    }
    drawHN(results.hn, results.errors.hn);
    if (extras) drawAI(); else loadExtras();
    drawGA(results.ga4);
    $('#sync-text').textContent = `Results ${rel.format(-Math.round((Date.now() / 1000 - results.updatedAt) / 60), 'minute')}`;
  }

  function drawStars(rows, t0) {
    const box = $('#stars-chart');
    const days = [];
    for (let i = 20; i >= 0; i--) days.push(new Date(Date.now() + 9 * 36e5 - i * 864e5).toISOString().slice(0, 10));
    const map = new Map(rows.map((r) => [r.date, r.count]));
    const vals = days.map((d) => ({ date: d, count: map.get(d) || 0 }));
    const W = Math.max(300, box.clientWidth || 520), H = 200, pl = 28, pb = 26, pt = 18;
    const max = Math.max(5, ...vals.map((v) => v.count));
    const bw = (W - pl) / vals.length;
    const y = (v) => pt + (H - pt - pb) * (1 - v / max);
    const svg = sv('svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', height: H, role: 'img', 'aria-label': `GitHub stars per day for the last 21 days, up to ${max} a day` });
    [0, Math.round(max / 2), max].forEach((t) => {
      svg.append(sv('line', { x1: pl, x2: W, y1: y(t), y2: y(t), stroke: '#EEF0F2' }));
      const lab = sv('text', { x: pl - 6, y: y(t) + 4, 'text-anchor': 'end', 'font-size': 11, fill: '#8A8F98' }); lab.textContent = t; svg.append(lab);
    });
    vals.forEach((v, i) => {
      const x = pl + i * bw + bw * 0.18, w = bw * 0.64, launch = t0 && v.date >= t0;
      const r = sv('rect', { x, y: y(v.count), width: w, height: Math.max(0, H - pb - y(v.count)), rx: 3, fill: launch ? '#111214' : '#C9CCD3' });
      const tt = sv('title'); tt.textContent = `${day(v.date)}: ${v.count} stars`; r.append(tt); svg.append(r);
      if (v.count && (v.count === Math.max(...vals.map((q) => q.count)) || i === vals.length - 1)) {
        const lab = sv('text', { x: x + w / 2, y: y(v.count) - 5, 'text-anchor': 'middle', 'font-size': 11, 'font-weight': 600, fill: '#111214' }); lab.textContent = v.count; svg.append(lab);
      }
      if ((i % Math.ceil(vals.length / 6) === 0 && i < vals.length - 3) || i === vals.length - 1) {
        const last = i === vals.length - 1; const lab = sv('text', { x: last ? W - 2 : x + w / 2, y: H - 8, 'text-anchor': last ? 'end' : 'middle', 'font-size': 11, fill: '#8A8F98' }); lab.textContent = last ? 'Today' : day(v.date).replace(/^\w+ /, ''); svg.append(lab);
      }
    });
    box.replaceChildren(svg, h('div', { class: 'legend' }, h('span', {}, h('i', { style: 'background:#111214' }), 'From launch day'), h('span', {}, h('i', { style: 'background:#C9CCD3' }), 'Before launch')));
    $('#stars-hint').textContent = 'Last 21 days, KST';
  }

  function drawChannels(chs) {
    const box = $('#channels');
    if (!chs.length) { box.replaceChildren(h('p', { class: 'sub', text: 'No referrers yet. GitHub lists a site once it sends a few visitors.' })); return; }
    const max = Math.max(...chs.map((c) => c.views));
    box.replaceChildren(...chs.map((c) => {
      const sheetCh = SHEET_CHANNEL[c.channel];
      const posts = sheetCh && data ? data.posts.filter((p) => p.channel === sheetCh && p.status !== 'Skipped') : [];
      const unmarked = c.uniques >= 3 ? posts.filter((p) => p.status !== 'Posted' && p.kind !== 'facts') : [];
      return h('div', { class: 'chan' },
        h('div', { class: 'row' }, h('span', { class: 'name', text: c.channel }), h('span', { class: 'num', text: `${nf.format(c.uniques)} ${c.uniques === 1 ? 'person' : 'people'} · ${nf.format(c.views)} views` })),
        h('div', { class: 'bar' }, h('i', { style: `width:${(c.views / max) * 100}%` })),
        unmarked.length ? h('a', { class: 'flag', href: `?view=posts#post-${unmarked[0].id}` }, `Visitors are coming from ${c.channel}, but the ${c.channel} post isn’t marked Posted. Mark it and paste the link →`) : null);
    }));
  }

  function drawHN(list, err) {
    const box = $('#hn');
    if (err) { box.replaceChildren(h('p', { class: 'error-box', text: `Hacker News didn’t answer: ${err}` })); return; }
    if (!list || !list.length) { box.replaceChildren(h('p', { class: 'sub', text: 'Nothing on Hacker News links to the repo or the site yet. When a Show HN or a comment does, it appears here with its points and comments.' })); return; }
    box.replaceChildren(...list.slice(0, 8).map((m) => h('a', { class: 'hnrow', href: m.link, target: '_blank', rel: 'noopener' },
      h('span', { class: 'pill', text: m.type === 'story' ? 'Story' : 'Comment' }),
      h('span', { class: 'hnt', text: m.title || m.excerpt || '(no text)' }),
      h('span', { class: 'num', text: m.type === 'story' ? `${m.points ?? 0} pts · ${m.comments ?? 0} comments` : `by ${m.author}` }))));
  }

  function drawGA(ga) {
    const box = $('#ga4');
    if (ga && ga.connected) {
      const total = ga.rows.reduce((a, r) => a + r.sessions, 0);
      const fresh = ga.rows.reduce((a, r) => a + r.newUsers, 0);
      const by = new Map();
      ga.rows.forEach((r) => by.set(r.channel, (by.get(r.channel) || 0) + r.sessions));
      const top = [...by].sort((a, b) => b[1] - a[1]).slice(0, 8);
      const max = Math.max(1, ...top.map((t) => t[1]));
      const KEY = { cta_click: 'Button clicks (sign up, download, GitHub…)', pricing_view: 'Pricing section seen', video_play: 'Video played', lang_switch: 'Language switched' };
      const keyEvents = (ga.events || []).filter((e) => KEY[e.event]);
      $('#ga-hint').textContent = 'ax.trina.app · last 28 days';
      box.replaceChildren(
        h('div', { class: 'kv', style: 'margin-bottom:12px' }, h('span', { class: 'k', text: 'Sessions' }), h('span', { class: 'v', text: nf.format(total) }), h('span', { class: 'k', text: 'New visitors' }), h('span', { class: 'v', text: nf.format(fresh) })),
        total ? null : h('p', { class: 'sub', style: 'margin-bottom:10px', text: 'Connected. GA4 only started collecting on Nov 23, so numbers fill in over the next hours (reports can lag up to a day).' }),
        ...top.map(([ch, n]) => h('div', { class: 'chan' },
          h('div', { class: 'row' }, h('span', { class: 'name', text: ch }), h('span', { class: 'num', text: `${nf.format(n)} sessions` })),
          h('div', { class: 'bar' }, h('i', { style: `width:${(n / max) * 100}%` })))),
        keyEvents.length ? h('p', { class: 'hint', style: 'margin-top:12px;margin-bottom:4px', text: 'Key actions on the site' }) : null,
        ...keyEvents.map((e) => h('div', { class: 'chan' }, h('div', { class: 'row' }, h('span', { class: 'name', text: KEY[e.event] }), h('span', { class: 'num', text: `${nf.format(e.count)} times · ${nf.format(e.users)} people` })))));
      return;
    }
    box.replaceChildren(h('div', { class: 'callout', style: 'margin:0' },
      h('b', { text: 'Not connected yet. ' }), (ga && ga.reason) || 'GA4 needs a Google login with access to the ax.trina.app property.'),
      h('p', { class: 'sub', style: 'margin-top:10px', text: 'Once connected, this shows sessions and new users by source (X, Threads, Reddit, Hacker News…), so you can see which post brought people to the site, not just to GitHub.' }));
  }

  $('#results-refresh').addEventListener('click', () => loadResults(true));

  // ---------- extras: AI mentions, lists, issues ----------
  let extras = null;
  let extrasLoading = false;
  const pick = (o, ...keys) => { for (const k of keys) { const hit = Object.keys(o).find((x) => x.toLowerCase().startsWith(k.toLowerCase())); if (hit && o[hit]) return o[hit]; } return ''; };
  const decisionOf = (it) => { const d = pick(it, 'Decision').toLowerCase(); return d.startsWith('ready') ? 'Ready' : d.startsWith('wait') ? 'Wait' : d.startsWith('skip') ? 'Skip' : (d || 'Ready'); };

  async function loadExtras(force = false) {
    if (extrasLoading) return;
    extrasLoading = true;
    try {
      const r = await fetch('/api/extras' + (force ? '?refresh=1' : ''), { cache: 'no-store' });
      extras = await r.json();
      const open = (extras.lists || []).filter((it) => decisionOf(it) === 'Ready' && !/submitted|listed/i.test(pick(it, 'Status'))).length;
      $('#nav-lists').textContent = open ? String(open) : '';
      $('#nav-issues').textContent = extras.issues && extras.issues.length ? String(extras.issues.length) : '';
      const v = view();
      if (v === 'lists') renderLists(); else if (v === 'issues') renderIssues(); else if (v === 'report') renderReport(); else if (v === 'results' && results) drawAI();
    } catch (e) { /* the views show their own empty states */ }
    finally { extrasLoading = false; }
  }

  function notYet(box, what) {
    box.replaceChildren(h('div', { class: 'empty' }, h('p', { text: `${what} aren’t ready yet. They appear here as soon as the agent finishes.` }),
      h('button', { class: 'btn', type: 'button', style: 'margin-top:12px', onclick: () => loadExtras(true) }, 'Check Again')));
  }

  function renderLists() {
    const box = $('#list-items');
    if (!extras) { loadExtras(); box.replaceChildren(h('div', { class: 'skel', style: 'height:120px' })); return; }
    if (!extras.lists || !extras.lists.length) { notYet(box, 'Lists'); return; }
    const want = params().get('decision') || 'Ready';
    const counts = { Ready: 0, Wait: 0, Skip: 0 };
    extras.lists.forEach((it) => { counts[decisionOf(it)] = (counts[decisionOf(it)] || 0) + 1; });
    $('#list-seg').replaceChildren(...['Ready', 'Wait', 'Skip'].map((d) => h('button', { type: 'button', 'aria-pressed': String(want === d), onclick: () => setParams({ decision: d }) }, `${d} (${counts[d] || 0})`)));
    const items = extras.lists.filter((it) => decisionOf(it) === want);
    if (!items.length) { box.replaceChildren(h('div', { class: 'empty', text: 'Nothing here.' })); return; }
    box.replaceChildren(...items.map(listCard));
  }

  function listCard(it) {
    const id = it.ID || it.Id || it.id;
    const status = pick(it, 'Status') || 'To do';
    const done = /submitted|listed/i.test(status);
    const where = safeUrl(pick(it, 'Where to submit')) || safeUrl(pick(it, 'Link'));
    const title = pick(it, 'Submit: title', 'Submit title');
    const text = pick(it, 'Submit: text', 'Submit text');
    const rule = pick(it, 'Rule');
    const steps = h('ol', { class: 'pc-steps' },
      where ? h('li', {}, h('a', { class: 'btn primary', href: where, target: '_blank', rel: 'noopener' }, 'Open Where to Submit ↗')) : null,
      title ? h('li', {}, h('span', { class: 'pc-say', text: 'Paste the title (PR title or name field).' }), h('div', { class: 'pc-copy' }, h('button', { class: 'btn', type: 'button', onclick: (e) => copyText(title, e.currentTarget) }, 'Copy Title'), h('span', { class: 'pc-prev', text: firstLine(title) }))) : null,
      text ? h('li', {}, h('span', { class: 'pc-say', text: 'Paste the entry text, then submit.' }), h('div', { class: 'pc-copy' }, h('button', { class: 'btn', type: 'button', onclick: (e) => copyText(text, e.currentTarget) }, 'Copy Text'), h('span', { class: 'pc-prev', text: firstLine(text) }))) : null);
    const err = h('p', { class: 'err', 'aria-live': 'polite' });
    const link = h('input', { type: 'url', name: 'link', inputmode: 'url', autocomplete: 'off', spellcheck: 'false', placeholder: 'https://…', 'aria-label': `Link to your submission for ${pick(it, 'Name')}` });
    link.value = pick(it, 'Submitted link');
    const btn = h('button', { class: 'btn primary', type: 'submit' }, done ? 'Update Link' : 'Mark as Submitted');
    const form = h('form', { class: 'pc-done', novalidate: true, onsubmit: async (e) => {
      e.preventDefault(); err.textContent = '';
      const href = link.value.trim();
      if (!safeUrl(href)) { err.textContent = 'Paste the link to your PR, issue or listing, starting with https://.'; link.focus(); return; }
      btn.disabled = true; btn.textContent = 'Saving…';
      try {
        const r = await fetch(`/api/lists/${encodeURIComponent(id)}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: 'Submitted', link: href }) });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || 'Couldn’t save.');
        toast('Marked as submitted.');
        await loadExtras(true);
      } catch (e2) { err.textContent = e2.message; } finally { btn.disabled = false; btn.textContent = done ? 'Update Link' : 'Mark as Submitted'; }
    } }, h('label', { text: done ? 'Your submission' : 'Last step: paste the link to your PR or listing' }), h('div', { class: 'pc-row' }, link, btn), err);
    const dec = decisionOf(it);
    return h('article', { class: `post pc${done ? ' is-done' : ''}${dec === 'Skip' ? ' is-skipped' : ''}` },
      h('div', { class: 'pc-h' },
        h('div', { style: 'min-width:0' }, h('div', { class: 'meta' }, h('span', { text: pick(it, 'Type') }), pick(it, 'In agency') && /yes|y/i.test(pick(it, 'In agency')) ? h('span', { class: 'pill', text: 'Also on Infrasity’s list' }) : null),
          h('h3', { text: pick(it, 'Name') || id })),
        h('span', { class: `pill ${done ? 'posted' : dec === 'Ready' ? 'review' : 'skipped'}`, text: done ? status : dec === 'Ready' ? 'To do' : dec === 'Wait' ? 'Waiting' : 'Skipped' })),
      dec === 'Ready' && !done ? steps : h('p', { class: 'pc-note', text: firstLine(rule) }),
      dec === 'Ready' ? form : null,
      rule ? h('details', { class: 'pc-more' }, h('summary', { text: 'Details: the rule we checked' }), h('div', { class: 'pc-more-b' }, h('p', { class: 'pc-rule', text: rule }), pick(it, 'Notes') ? h('p', { class: 'pc-rule', text: pick(it, 'Notes') }) : null)) : null);
  }

  function renderIssues() {
    const box = $('#issue-items');
    if (!extras) { loadExtras(); box.replaceChildren(h('div', { class: 'skel', style: 'height:120px' })); return; }
    if (!extras.issues || !extras.issues.length) { notYet(box, 'Issue drafts'); return; }
    box.replaceChildren(...extras.issues.map((is) => {
      const labels = (is.labels || []).join(',');
      const href = `https://github.com/trina-app/trina-ax/issues/new?title=${enc(is.title)}&body=${enc(is.body_markdown || '')}&labels=${enc(labels)}`;
      return h('article', { class: 'post pc' },
        h('div', { class: 'pc-h' }, h('div', { style: 'min-width:0' }, h('div', { class: 'meta' }, ...(is.labels || []).map((l) => h('span', { class: 'pill', text: l })), is.estimate ? h('span', { text: `· about ${is.estimate}` }) : null), h('h3', { text: is.title })), h('span', { class: 'pill review', text: 'Draft' })),
        h('ol', { class: 'pc-steps' },
          h('li', {}, h('span', { class: 'pc-say', text: 'Read the draft under Details. Change anything that’s wrong.' })),
          h('li', {}, h('a', { class: 'btn primary', href, target: '_blank', rel: 'noopener' }, 'Open on GitHub with Everything Filled In ↗')),
          h('li', {}, h('span', { class: 'pc-say', text: 'Press “Submit new issue” on GitHub.' }))),
        h('details', { class: 'pc-more' }, h('summary', { text: `Details: the issue text${is.files && is.files.length ? ` · ${is.files.length} file${is.files.length > 1 ? 's' : ''}` : ''}` }),
          h('div', { class: 'pc-more-b' }, h('div', { class: 'field' }, h('div', { class: 'field-h' }, h('span', { text: 'Issue text' }), h('button', { class: 'btn sm', type: 'button', onclick: (e) => copyText(is.body_markdown || '', e.currentTarget) }, 'Copy')), h('pre', { text: is.body_markdown || '' })))));
    }));
  }

  function drawAI() {
    const box = $('#ai');
    if (!box) return;
    const ai = extras && extras.aiMentions;
    if (!ai) {
      box.replaceChildren(h('p', { class: 'sub', text: 'No AI check has run yet. Once a week the tracker asks AI assistants the questions buyers ask (like “best shared AI workspace for teams”) and records whether they mention Trina AX or a competitor.' }));
      return;
    }
    const s = ai.summary || {};
    $('#ai-hint').textContent = `Checked ${day(ai.date)}`;
    const rates = s.engines || s.by_engine || s.mention_rate || {};
    const sov = s.share_of_voice || s.shareOfVoice || {};
    const gaps = s.gaps || [];
    const engineRows = Object.entries(rates).map(([eng, v]) => {
      const rate = typeof v === 'number' ? v : (v.mention_rate ?? v.mentionRate ?? (v.total ? v.mentioned / v.total : 0));
      const tot = typeof v === 'object' ? (v.total ?? v.answers) : null;
      const detail = tot != null ? `${v.mentioned ?? 0} of ${tot} answers` : '';
      return h('div', { class: 'chan' }, h('div', { class: 'row' }, h('span', { class: 'name', text: ({ claude: 'Claude', chatgpt: 'ChatGPT', gemini: 'Gemini', perplexity: 'Perplexity' })[eng] || eng }), h('span', { class: 'num', text: `${Math.round(rate * 100)}% mention us${detail ? ` · ${detail}` : ''}` })), h('div', { class: 'bar' }, h('i', { style: `width:${Math.max(2, rate * 100)}%` })));
    });
    const sovRows = Object.entries(sov).sort((a, b) => b[1] - a[1]);
    const maxS = Math.max(1, ...sovRows.map((r) => r[1]));
    const skipped = Object.entries(ai.skipped || {});
    box.replaceChildren(h('div', { class: 'grid2', style: 'margin:0' },
      h('div', {}, h('p', { class: 'hint', style: 'margin-bottom:8px', text: 'How often each assistant mentions Trina AX' }), ...(engineRows.length ? engineRows : [h('p', { class: 'sub', text: 'No engine results yet.' })]),
        skipped.length ? h('p', { class: 'hint', style: 'margin-top:8px', text: `Not checked yet: ${skipped.map(([e]) => e).join(', ')} (needs an API key).` }) : null),
      h('div', {}, h('p', { class: 'hint', style: 'margin-bottom:8px', text: 'Who gets mentioned (answers that name each)' }),
        ...sovRows.map(([name, n]) => h('div', { class: 'chan' }, h('div', { class: 'row' }, h('span', { class: 'name', text: name }), h('span', { class: 'num', text: `${n}` })), h('div', { class: 'bar' }, h('i', { style: `width:${(n / maxS) * 100}%;${/trina/i.test(name) ? '' : 'background:#C9CCD3'}` })))))),
      gaps.length ? h('details', { class: 'pc-more', style: 'margin-top:10px' }, h('summary', { text: `${gaps.length} question${gaps.length > 1 ? 's' : ''} where competitors are mentioned and we aren’t` }),
        h('div', { class: 'pc-more-b' }, ...gaps.slice(0, 15).map((g) => h('p', { class: 'pc-rule', text: typeof g === 'string' ? g : `${g.prompt || g.prompt_id}${g.engine ? ` (${g.engine})` : ''}${g.competitors ? ` · ${[].concat(g.competitors).join(', ')}` : ''}` })))) : null);
  }

  // ---------- report ----------
  function reportData() {
    const posts = data ? data.all.filter((p) => p.route !== 'retired') : [];
    const live = posts.filter((p) => p.route === 'human' && p.status !== 'Skipped');
    const t0 = posts.reduce((m, p) => (p.date && (!m || p.date < m) ? p.date : m), '');
    const g = results && results.github;
    return { posts, live, t0, g, ai: extras && extras.aiMentions, lists: (extras && extras.lists) || [], issues: (extras && extras.issues) || [], hn: (results && results.hn) || [], ga: results && results.ga4 };
  }

  function renderReport() {
    const box = $('#report');
    if (!data || !results || !extras) {
      if (!results) loadResults(); if (!extras) loadExtras();
      box.replaceChildren(h('div', { class: 'skel', style: 'height:200px' }));
      return;
    }
    const d = reportData();
    $('#report-sub').textContent = d.t0 ? `From launch day, ${longDayFmt.format(new Date(d.t0 + 'T00:00:00Z'))}, to today (${phase(data.today)}).` : 'Everything to date.';
    const posted = d.live.filter((p) => p.status === 'Posted');
    const since = d.g && d.t0 ? d.g.starsByDay.filter((x) => x.date >= d.t0).reduce((a, x) => a + x.count, 0) : 0;
    const ready = d.lists.filter((it) => decisionOf(it) === 'Ready');
    const submitted = d.lists.filter((it) => /submitted|listed/i.test(pick(it, 'Status')));
    const sec = (title, ...kids) => h('section', { class: 'card', style: 'margin-bottom:16px' }, h('div', { class: 'card-h' }, h('h2', { text: title })), ...kids);
    const kv = (rows) => h('div', { class: 'kv' }, ...rows.flatMap(([k, v]) => [h('span', { class: 'k', text: k }), h('span', { class: 'v', text: v })]));
    box.replaceChildren(
      sec('Summary', kv([
        ['Human posts out', `${posted.length} of ${d.live.length} planned`],
        ['Automatic posts', autoCounts(data.automation.totals)],
        ['GitHub stars', d.g ? `${nf.format(d.g.stars)} (+${nf.format(since)} since launch)` : 'Not loaded'],
        ['Repo visitors (14 days)', d.g ? `${nf.format(d.g.views14.uniques)} people, ${nf.format(d.g.views14.count)} views` : 'Not loaded'],
        ['Hacker News mentions', String(d.hn.length)],
        ['AI mentions', d.ai ? aiLine(d.ai) : 'Not checked yet'],
        ['Lists & directories', d.lists.length ? `${submitted.length} submitted, ${ready.length} ready, ${d.lists.length} researched` : 'Research not finished'],
        ['Good first issues', d.issues.length ? `${d.issues.length} drafted for review` : 'Not drafted yet'],
        ['Website traffic (GA4)', d.ga && d.ga.connected ? `${nf.format(d.ga.rows.reduce((a, r) => a + r.sessions, 0))} sessions, ${nf.format(d.ga.rows.reduce((a, r) => a + r.newUsers, 0))} new visitors (28 days)` : 'Not connected yet'],
      ])),
      sec('Posts', h('div', {}, ...d.posts.map((p) => h('div', { class: 'srow rrow', style: 'margin:0;cursor:default' }, h('span', { class: 't', text: day(p.date) }), h('span', { class: 'c', text: `${p.channel} · ${p.where}` }), h('span', { class: 'p', text: person(p) }), safeUrl(p.link) ? h('a', { href: p.link, target: '_blank', rel: 'noopener', class: 'pill posted' }, 'Posted ↗') : pill(p))))),
      sec('Automatic Posts', h('p', { class: 'auto-when', text: autoWhen(data.automation) }), kv(data.automation.channels.map((c) => [c.channel, autoCounts(c)])),
        ...data.automation.channels.flatMap((c) => c.links.filter((l) => safeUrl(l.url)).map((l) => h('a', { class: 'done-link', href: l.url, target: '_blank', rel: 'noopener' }, `${c.channel} · ${day(l.date)} ↗`)))),
      d.g ? sec('Visitors by Channel (GitHub, 14 days)', kv(d.g.channels.map((c) => [c.channel, `${nf.format(c.uniques)} ${c.uniques === 1 ? 'person' : 'people'}, ${nf.format(c.views)} views`]))) : null,
    );
  }

  function aiLine(ai) {
    const s = ai.summary || {};
    const rates = s.engines || s.by_engine || s.mention_rate || {};
    const parts = Object.entries(rates).map(([e, v]) => `${({ claude: 'Claude', chatgpt: 'ChatGPT', gemini: 'Gemini', perplexity: 'Perplexity' })[e] || e} ${Math.round((typeof v === 'number' ? v : (v.mention_rate ?? v.mentionRate ?? (v.total ? v.mentioned / v.total : 0))) * 100)}%`);
    return parts.length ? `${parts.join(', ')} of answers mention us (${day(ai.date)})` : `Checked ${day(ai.date)}`;
  }

  function reportMarkdown() {
    const d = reportData();
    const posted = d.live.filter((p) => p.status === 'Posted');
    const since = d.g && d.t0 ? d.g.starsByDay.filter((x) => x.date >= d.t0).reduce((a, x) => a + x.count, 0) : 0;
    const L = [];
    L.push(`# Trina AX launch report (${day(d.t0)} to ${day(data.today)})`, '');
    L.push(`- **Human posts out:** ${posted.length} of ${d.live.length} planned`);
    L.push(`- **Automatic posts:** ${autoCounts(data.automation.totals)}`);
    if (d.g) L.push(`- **GitHub stars:** ${d.g.stars} (+${since} since launch)`, `- **Repo visitors, last 14 days:** ${d.g.views14.uniques} people, ${d.g.views14.count} views`);
    L.push(`- **Hacker News mentions:** ${d.hn.length}`, `- **AI mentions:** ${d.ai ? aiLine(d.ai) : 'not checked yet'}`);
    if (d.lists.length) L.push(`- **Lists & directories:** ${d.lists.filter((it) => /submitted|listed/i.test(pick(it, 'Status'))).length} submitted, ${d.lists.filter((it) => decisionOf(it) === 'Ready').length} ready, ${d.lists.length} researched`);
    if (d.issues.length) L.push(`- **Good first issues:** ${d.issues.length} drafted`);
    L.push('', '## Automatic posts', '', autoWhen(data.automation), '');
    data.automation.channels.forEach((c) => L.push(`- ${c.channel}: ${autoCounts(c)}${c.links.length ? ` · ${c.links.map((l) => l.url).join(', ')}` : ''}`));
    L.push('', '## Posts', '');
    d.posts.forEach((p) => L.push(`- ${day(p.date)} · ${p.channel} (${p.where}) · ${person(p)} · ${p.status}${safeUrl(p.link) ? ` · ${p.link}` : ''}`));
    if (d.g) { L.push('', '## Visitors by channel (GitHub, 14 days)', ''); d.g.channels.forEach((c) => L.push(`- ${c.channel}: ${c.uniques} people, ${c.views} views`)); }
    return L.join('\n');
  }

  $('#report-copy').addEventListener('click', (e) => { if (data && results && extras) copyText(reportMarkdown(), e.currentTarget); else toast('The report is still loading. Try again in a moment.', true); });

  // ---------- events ----------
  document.addEventListener('click', (e) => {
    const a = e.target.closest('a[href^="?"]');
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    const u = new URL(a.href);
    history.pushState(null, '', u.pathname + u.search + u.hash);
    render.scrolled = false;
    render();
    if (!u.hash) { window.scrollTo(0, 0); $('#main').focus({ preventScroll: true }); }
  });
  window.addEventListener('popstate', () => { render.scrolled = false; render(); });
  let qTimer;
  $('#q').addEventListener('input', (e) => {
    clearTimeout(qTimer);
    qTimer = setTimeout(() => { if (view() !== 'posts') setParams({ view: 'posts', q: e.target.value }, true); else setParams({ q: e.target.value }); }, 200);
  });
  $('#status-filter').addEventListener('change', (e) => setParams({ status: e.target.value }));
  $('#refresh').addEventListener('click', () => load(true));
  window.addEventListener('beforeunload', (e) => { if (dirty.size) { e.preventDefault(); e.returnValue = ''; } });
  setInterval(syncText, 15000);
  setInterval(() => { if (!dirty.size && document.visibilityState === 'visible') load(); }, 60000);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible' && !dirty.size) load(); });

  render();
  load();
  loadExtras();
})();
