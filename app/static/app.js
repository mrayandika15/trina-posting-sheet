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
  const view = () => (['posts', 'results'].includes(params().get('view')) ? params().get('view') : 'overview');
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
  const isOverdue = (p) => isOpen(p) && p.date && p.date < data.today;
  const pillClass = (p) => (isOverdue(p) ? 'overdue' : { Posted: 'posted', Approved: 'approved', 'To review': 'review', 'In progress': 'in-progress', Skipped: 'skipped' }[p.status] || '');
  const pillText = (p) => (isOverdue(p) ? `${p.status} · Overdue` : p.status);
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
      data = j;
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
    $('#view-results').hidden = v !== 'results';
    const names = { overview: 'Overview', posts: 'Posts', results: 'Results' };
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
    if (v === 'overview') renderOverview(); else if (v === 'posts') renderPosts(); else renderResults();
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
    const t0 = posts.reduce((m, p) => (p.date && (!m || p.date < m) ? p.date : m), '');
    $('#ov-sub').textContent = t0
      ? `Launch day ${longDayFmt.format(new Date(t0 + 'T00:00:00Z'))} (T0). Today is ${phase(data.today) || 'before launch'}. All times KST.`
      : 'Planned posts vs. posted, from the posting sheet.';

    const kpi = (k, v, n, extra = '', cls = '') => h('div', { class: `kpi ${cls}` }, h('div', { class: 'k', text: k }), h('div', { class: 'v' }, nf.format(v), extra ? h('small', { text: extra }) : null), h('div', { class: 'n', text: n }));
    $('#kpis').replaceChildren(
      kpi('Posted', posted, live.length ? `${Math.round((posted / live.length) * 100)}% of planned` : 'Nothing planned', `/ ${nf.format(live.length)}`),
      kpi('Approved', live.filter((p) => p.status === 'Approved').length, 'Ready to paste'),
      kpi('To review', live.filter((p) => p.status === 'To review' || p.status === 'In progress').length, 'Waiting for a person'),
      kpi('Overdue', over, over ? 'Date passed, not posted' : 'Nothing overdue', '', over ? 'bad' : ''),
      kpi('Skipped', posts.length - live.length, 'Channel rules say no'),
    );

    const open = posts.filter(isOpen);
    const next = open.find((p) => p.date >= data.today) || open[0];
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
          next.kind !== 'facts' ? h('button', { class: 'btn', type: 'button', onclick: (e) => copyText(next.parts[0].body, e.currentTarget) }, 'Copy First Part') : null),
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
    if (st && st !== 'open' && p.status !== st) return false;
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

    const list = data.posts.filter(matches);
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

  function postCard(p) {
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
      const i = data.posts.findIndex((x) => x.id === p.id);
      if (i >= 0) data.posts[i] = j.post;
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
      if (view() === 'results') renderResults();
      if (force) toast('Collected fresh numbers from GitHub and Hacker News.');
    } catch (e) {
      $('#r-kpis').replaceChildren(h('div', { class: 'error-box', role: 'alert', text: e.message }));
    } finally {
      resultsLoading = false; btn.disabled = false; btn.textContent = 'Collect Now';
    }
  }

  function renderResults() {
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
        ga == null ? kpi('Site sessions', '—', 'GA4 not connected yet', '', 'muted') : kpi('Site sessions', nf.format(ga), 'ax.trina.app, last 14 days'),
      );
      drawStars(g.starsByDay, t0);
      drawChannels(g.channels);
    } else {
      $('#r-kpis').replaceChildren(h('div', { class: 'error-box', role: 'alert', text: `GitHub numbers didn’t load: ${results.errors.github || 'unknown error'}. Check that gh is logged in on the server.` }));
    }
    drawHN(results.hn, results.errors.hn);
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
      const by = new Map();
      ga.rows.forEach((r) => by.set(r.channel, (by.get(r.channel) || 0) + r.sessions));
      const top = [...by].sort((a, b) => b[1] - a[1]).slice(0, 8);
      const max = Math.max(1, ...top.map((t) => t[1]));
      box.replaceChildren(...top.map(([ch, n]) => h('div', { class: 'chan' },
        h('div', { class: 'row' }, h('span', { class: 'name', text: ch }), h('span', { class: 'num', text: `${nf.format(n)} sessions` })),
        h('div', { class: 'bar' }, h('i', { style: `width:${(n / max) * 100}%` })))));
      return;
    }
    box.replaceChildren(h('div', { class: 'callout', style: 'margin:0' },
      h('b', { text: 'Not connected yet. ' }), (ga && ga.reason) || 'GA4 needs a Google login with access to the ax.trina.app property.'),
      h('p', { class: 'sub', style: 'margin-top:10px', text: 'Once connected, this shows sessions and new users by source (X, Threads, Reddit, Hacker News…), so you can see which post brought people to the site, not just to GitHub.' }));
  }

  $('#results-refresh').addEventListener('click', () => loadResults(true));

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
})();
