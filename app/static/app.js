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
  const view = () => (params().get('view') === 'posts' ? 'posts' : 'overview');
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
    $('#crumb').textContent = v === 'posts' ? 'Posts' : 'Overview';
    document.title = `${v === 'posts' ? 'Posts' : 'Overview'} · Launch Tracker`;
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
    if (v === 'overview') renderOverview(); else renderPosts();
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

  function field(label, text, copyable) {
    return h('div', { class: 'field' },
      h('div', { class: 'field-h' }, h('span', { text: label }),
        copyable ? h('button', { class: 'btn sm', type: 'button', 'aria-label': `Copy ${label.toLowerCase()}`, onclick: (e) => copyText(text, e.currentTarget) }, 'Copy') : h('span', { text: 'Read only' })),
      h('pre', { text }));
  }

  function postCard(p) {
    const facts = p.kind === 'facts';
    const check = p.check || '';
    const calloutCls = /^FIX FIRST/.test(check) ? 'red' : /^SKIP/.test(check) ? 'grey' : /^NOT VERIFIED/.test(check) ? '' : 'grey';
    const calloutLead = /^FIX FIRST/.test(check) ? 'Fix first. ' : /^NOT VERIFIED/.test(check) ? 'Check the rules by hand. ' : /^SKIP/.test(check) ? 'Skipped. ' : 'Before posting. ';
    const cleanCheck = check.replace(/^(FIX FIRST:|NOT VERIFIED, check by hand:|SKIP:)\s*/, '');

    const parts = p.parts.map((part, i) => {
      const label = facts ? part.label : p.parts.length > 1 ? `Part ${i + 1} of ${p.parts.length}` : 'Post';
      const blocks = [];
      if (i === 0 && p.title && !facts) blocks.push(field('Title', p.title, true));
      if (part.body) blocks.push(field(facts ? 'Facts to answer from' : 'Body', part.body, !facts));
      if (part.comment) blocks.push(field('First comment', part.comment.replace(/\\n/g, '\n'), true));
      return h('details', { class: 'part', open: (!facts && i === 0 && p.status !== 'Posted') || null },
        h('summary', {},
          h('span', { class: 'chev', 'aria-hidden': 'true', text: '›' }),
          h('span', { class: 'lbl', text: label }),
          h('span', { class: 'len', text: facts ? '' : `${nf.format([...part.body].length)} chars` })),
        h('div', { class: 'block' }, blocks));
    });
    const card = h('article', { class: 'post', id: `post-${p.id}`, 'data-id': p.id, 'aria-labelledby': `t-${p.id}` },
      h('div', { class: 'post-h' },
        h('div', { style: 'min-width:0' },
          h('div', { class: 'meta' }, h('span', { text: `${day(p.date)} · ${p.time} KST` }), h('span', { class: 'pill', text: phase(p.date) }),
            h('span', { class: 'avatar', 'aria-hidden': 'true', text: initials(person(p)) }), h('span', { text: p.who })),
          h('h3', { id: `t-${p.id}`, text: `${p.channel} · ${p.where}` }),
          h('p', { class: 'fmt', text: facts ? 'Fact sheet. Write each answer yourself; HN asks for no generated text.' : p.format })),
        pill(p)),
      check ? h('div', { class: `callout ${calloutCls}` }, h('b', { text: calloutLead }), ...cleanCheck.split(' | ').map((line, i) => i ? h('span', { class: 'cline', text: line }) : line)) : null,
      p.parts.length && p.parts[0].body ? h('div', { class: 'parts' }, parts) : null,
      p.status === 'Skipped' ? null : saveForm(p));
    return card;
  }

  function saveForm(p) {
    const needsLink = p.kind !== 'facts';
    const ids = { s: `st-${p.id}`, l: `ln-${p.id}`, n: `nt-${p.id}`, e: `er-${p.id}` };
    const err = h('p', { class: 'err', id: ids.e, 'aria-live': 'polite' });
    const sel = h('select', { id: ids.s, name: 'status' }, ...STATUSES.map((s) => { const o = new Option(s, s); o.selected = s === (p.status === 'In progress' ? 'To review' : p.status); return o; }));
    const link = h('input', { id: ids.l, name: 'link', type: 'url', inputmode: 'url', autocomplete: 'off', spellcheck: 'false', placeholder: 'https://…', 'aria-describedby': ids.e });
    link.value = p.link || '';
    const note = h('input', { id: ids.n, name: 'note', type: 'text', autocomplete: 'off', placeholder: 'Note for the team…', maxlength: '500' });
    note.value = p.notes || '';
    const save = h('button', { class: 'btn primary', type: 'submit' }, 'Save to Sheet');
    const markDirty = () => dirty.add(p.id);
    [sel, link, note].forEach((el) => el.addEventListener('input', markDirty));

    const form = h('form', { class: 'post-f', novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      err.textContent = '';
      const status = sel.value;
      const href = link.value.trim();
      if (href && !safeUrl(href)) { err.textContent = 'Paste the full address of the live post, starting with https://.'; link.focus(); return; }
      if (status === 'Posted' && needsLink && !href) { err.textContent = 'Paste the live post’s link before marking it Posted, so the report can count it.'; link.focus(); return; }
      save.disabled = true;
      save.textContent = 'Saving…';
      try {
        const r = await fetch(`/api/posts/${encodeURIComponent(p.id)}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status, link: href, note: note.value }) });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || 'Couldn’t save. Try again.');
        dirty.delete(p.id);
        const i = data.posts.findIndex((x) => x.id === p.id);
        if (i >= 0) data.posts[i] = j.post;
        toast(status === 'Posted' ? 'Marked Posted and saved to the sheet.' : 'Saved to the sheet.');
        render();
      } catch (e2) {
        err.textContent = e2.message;
        toast('Not saved. See the message on the post.', true);
      } finally {
        save.disabled = false;
        save.textContent = 'Save to Sheet';
      }
    } },
      h('label', { for: ids.s }, 'Status', sel),
      h('label', { class: 'grow', for: ids.l }, needsLink ? 'Published Link' : 'Link to Your Reply (Optional)', link),
      h('label', { class: 'note', for: ids.n }, 'Note', note),
      save,
      safeUrl(p.link) ? h('a', { class: 'done-link', href: p.link, target: '_blank', rel: 'noopener' }, `Open Live Post ↗${p.published ? ` · Posted ${day(p.published)}` : ''}`) : null,
      err);
    return form;
  }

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
