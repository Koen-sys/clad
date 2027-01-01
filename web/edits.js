import { icon } from './icons.js';
// Edits panel (contracts 8 + 14): drafts (collected, not sent), the batch in progress, and the history of finished
// batches. It fills the space below the composer; the old Comments list is gone (pins stay in the 3D view).
// Talks to app.js through window.CladApp; app.js calls CladEdits.render() after every comment refresh and
// CladEdits.cardHtml() for chat messages that belong to a batch. live.js calls CladEdits.live() on every state change.
const $ = s => document.querySelector(s);
const A = () => window.CladApp;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const E = { slug: null, drafts: [], batches: [], older: [], sig: '', note: '', busy: false, timer: 0, stale: false, hist: new Set(), olderOpen: false };

// ---------------------------------------------------------------- panel
const tray = document.createElement('section');
tray.id = 'edits'; tray.hidden = true;
tray.innerHTML = `<div class="ed-hd"><b>Edits</b><span class="ubadge ed-n">0</span><span class="mute ed-sub"></span></div>
  <div class="ed-scroll">
    <div class="ed-drafts"><div class="ed-sec">Drafts</div>
      <div class="ed-list"></div>
      <div class="ed-sendbox"><input class="ed-note" placeholder="Anything general?">
        <button class="primary ed-send" disabled>Send 0 edits to the Designer</button><div class="ed-why mute"></div></div></div>
    <div class="ed-inprog"></div>
    <div class="ed-hist"></div>
  </div>`;
const tab = $('[data-tab=comments]');
const badge = document.createElement('span'); badge.className = 'ubadge'; badge.hidden = true; tab.appendChild(badge);
$('#editsmount').replaceWith(tray);
const list = tray.querySelector('.ed-list'), note = tray.querySelector('.ed-note'), sendBtn = tray.querySelector('.ed-send'),
  why = tray.querySelector('.ed-why'), inprog = tray.querySelector('.ed-inprog'), hist = tray.querySelector('.ed-hist');
note.oninput = () => { E.note = note.value; };

const openBatches = () => E.batches.filter(b => b.status === 'open');
const liveSt = () => window.CladLive?.state || null;
const fmtEl = s => { s = Math.max(0, Math.floor(s)); return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : `${Math.floor(s / 3600)}h ${Math.floor(s % 3600 / 60)}m`; };

// Nothing is polled: the lists are read when something can have changed (a live event, an action here, a new chat card).
let running = null, again = false;
function refresh() {
  if (running) { again = true; return running; }     // one read at a time; a change during it reads once more
  return running = (async () => { do { again = false; await load(); } while (again); running = null; })();
}
// several signals belong to one change (an event, then app.js's own reload): read once, and not in a hidden tab
function changed(wait = 150) {
  clearTimeout(E.timer);
  E.timer = setTimeout(() => { if (document.hidden) E.stale = true; else refresh(); }, wait);
}
async function load() {
  E.stale = false;
  const a = A(); if (!a?.S.project) { tray.hidden = true; return; }
  const slug = a.S.project.slug;
  if (E.slug !== slug) { E.slug = slug; E.drafts = []; E.batches = []; E.older = []; E.sig = ''; E.note = ''; note.value = ''; E.hist.clear(); }
  let ds, bs, os;
  try {
    [ds, bs, os] = await Promise.all([a.api(`/api/projects/${slug}/comments?all=1&status=draft`), a.api(`/api/projects/${slug}/batches`),
      a.api(`/api/projects/${slug}/comments?all=1&status=open`)]);
  } catch { changed(4000); return; }
  if (E.slug !== slug) return;
  const older = os.filter(c => !c.batch_id && c.status === 'open');
  const sig = JSON.stringify([ds.map(d => [d.id, d.text, d.part, d.instance_id, d.images, d.selections.length]),
    bs.map(b => [b.id, b.status, b.done, b.asked, b.total, (b.comments || []).map(c => [c.id, c.status, c.text, c.seen_by_claude, c.edited, (c.replies || []).length, c.addressed_version, c.images, c.part, c.instance_name])]),
    older.map(c => [c.id, c.text, c.edited, c.replies.length])]);
  if (sig === E.sig) return;
  E.sig = sig; E.drafts = ds; E.batches = bs; E.older = older; draw();
}
function draw() {
  tray.hidden = !A()?.S.project;
  const n = E.drafts.length, ob = openBatches();
  badge.hidden = !(n || ob.length); badge.textContent = n + ob.length;
  tray.querySelector('.ed-n').textContent = n;
  tray.querySelector('.ed-sub').textContent = ob.length ? `batch #${ob[0].id} in progress` : '';
  drawDrafts(); drawSend(); paintProgress(); drawHist(); paintCards();
}
function drawSend() {
  const n = E.drafts.length, ob = openBatches(), b = ob[0];
  sendBtn.textContent = `Send ${n} edit${n === 1 ? '' : 's'} to the Designer`;
  sendBtn.disabled = !n || E.busy || !!ob.length;
  const reason = b ? `The Designer is working on batch #${b.id}, ${b.done + (b.asked || 0)} of ${b.total} done` : '';
  why.textContent = reason; why.hidden = !reason;
  const now = $('#cnow'); if (now) { now.disabled = !!ob.length; now.title = ob.length ? reason : 'Send only this edit to the Designer right away'; }
  tray.querySelector('.ed-sendbox').hidden = !n && !ob.length;
}
function drawDrafts() {
  if (list.querySelector('textarea:focus')) return;
  const fc = A().S.edit || A().S.focusComment;
  list.innerHTML = E.drafts.map(d => `<div class="ed-row${fc === d.id ? ' focus' : ''}" data-id="${d.id}">
    <span class="num">${d.id}</span><span class="ed-where">${esc(d.part || '')}${d.instance_name ? ' · ' + esc(d.instance_name) : ''}</span>
    <span class="ed-txt" title="Click to edit this draft">${esc(d.text)}</span>
    <button class="ed-edit" title="Edit" aria-label="Edit">${icon('pencil')}</button><button class="ed-del" title="Delete" aria-label="Delete">${icon('x')}</button>
    <div class="ed-imgs thumbs">${A().thumbsHtml(d.images || [], true)}<button type="button" class="ed-add" title="Attach images">+ image</button>
      <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden></div></div>`).join('');
  list.querySelectorAll('.ed-row').forEach(row => {
    const id = +row.dataset.id, d = E.drafts.find(x => x.id === id);
    row.onclick = ev => { if (!ev.target.closest('button,textarea')) focusDraft(d); };
    row.querySelector('.ed-edit').onclick = () => focusDraft(d);
    A().zoomable(row);
    const setImages = async urls => {
      try { await A().api(`/api/comments/${id}`, { method: 'PATCH', body: { images: urls } }); }
      catch (e) { A().toast('Could not change the images: ' + e.message, true); }
      await A().loadComments(true); E.sig = ''; await refresh();
    };
    row.querySelectorAll('[data-rm]').forEach(b => b.onclick = ev => { ev.stopPropagation(); setImages((d.images || []).filter((_, i) => i !== +b.dataset.rm)); });
    const fin = row.querySelector('.ed-imgs input'), n0 = (d.images || []).length;
    row.querySelector('.ed-add').onclick = ev => { ev.stopPropagation(); fin.click(); };
    fin.onchange = async () => {
      const urls = [...(d.images || [])];
      for (const f of fin.files) {
        const err = A().imgError(f, urls.length); if (err) { A().toast(err, true); if (/At most/.test(err)) break; continue; }
        urls.push(await A().fileToUrl(f));
      }
      fin.value = ''; if (urls.length > n0) setImages(urls);
    };
    row.querySelector('.ed-txt').ondblclick = () => focusDraft(d);
    row.querySelector('.ed-del').onclick = async () => {
      await A().api(`/api/comments/${id}`, { method: 'DELETE' });
      if (A().S.focusComment === id) A().S.focusComment = null;
      await A().loadComments(true); E.sig = ''; await refresh();
    };
  });
}

// ---- in progress: one card per open batch
function editState(c) {
  const st = liveSt();
  if (c.status === 'addressed' || c.status === 'resolved')
    return { k: 'done', t: c.status === 'resolved' ? 'Resolved' : c.addressed_version ? `Addressed in v${c.addressed_version}` : 'Addressed' };
  const r = [...(c.replies || [])].reverse().find(x => x.author !== 'user');
  if (r && c.status === 'open') return { k: 'asked', t: 'Designer: ' + r.text };
  if (st && (st.state === 'working' || st.state === 'building') && (st.comment_ids || []).includes(c.id))
    return { k: 'work', t: st.step || 'Working on this' };
  return { k: 'wait', t: c.seen_by_claude ? 'Seen by the Designer, waiting' : 'Waiting for the Designer' };
}
function rowHtml(c, st) {
  return `<div class="ed-row st-${st.k}" data-id="${c.id}"><span class="num">${c.id}</span>
    <span class="ed-where">${esc(c.part || '')}${c.instance_name ? ' · ' + esc(c.instance_name) : ''}</span>
    <span class="ed-txt">${esc(c.text)}${c.edited ? ' <i class="edmark">(edited)</i>' : ''}</span>
    <span class="ed-st">${esc(st.k === 'work' ? '' : st.t)}</span>
    ${st.k === 'work' ? `<div class="cwork"><i class="mini"></i>The Designer is working on this · ${esc(st.t)}</div>` : ''}
    ${(c.images || []).length ? `<div class="thumbs ed-imgs">${A().thumbsHtml(c.images)}</div>` : ''}</div>`;
}
function paintProgress() {
  const ob = openBatches(), a = A();
  if (!a) return;
  if (!ob.length) { if (inprog.innerHTML) inprog.innerHTML = ''; return; }
  const live = liveSt(), hold = live?.hold;
  inprog.innerHTML = ob.map(b => {
    const settled = b.done + (b.asked || 0), pct = b.total ? Math.round(100 * settled / b.total) : 0;
    const stuck = !!hold?.stuck;
    return `<div class="ed-card${stuck ? ' stuck' : ''}" data-b="${b.id}">
      <div class="ed-ch"><b>In progress</b><span class="mute">batch #${b.id}</span><span class="spacer"></span>
        <span class="ed-el mute" data-sent="${b.sent}">${fmtEl(Date.now() / 1000 - b.sent)}</span></div>
      <div class="ed-bar"><i style="width:${pct}%"></i></div>
      <div class="ed-bs"><span>${settled} of ${b.total} done</span><span class="spacer"></span><a href="#" class="ed-stop" title="Stop waiting: the batch counts as finished and you can send again">Stop waiting</a></div>
      ${stuck ? '<div class="ed-stuck">The Designer seems stuck. Stop waiting?</div>' : ''}
      <div class="ed-rows">${(b.comments || []).map(c => rowHtml(c, editState(c))).join('')}</div></div>`;
  }).join('');
  inprog.querySelectorAll('.ed-stop').forEach(l => l.onclick = async ev => {
    ev.preventDefault();
    const id = +l.closest('.ed-card').dataset.b;
    try { await a.api(`/api/projects/${E.slug}/batches/${id}/stop`, { method: 'POST' }); } catch (e) { a.toast('Could not stop waiting: ' + e.message, true); }
    E.sig = ''; await refresh(); a.pollChat?.();
  });
  wireRows(inprog);
}
function tick() {
  inprog.querySelectorAll('.ed-el').forEach(el => { el.textContent = fmtEl(Date.now() / 1000 - +el.dataset.sent); });
}
function wireRows(root) {
  const byId = new Map();
  for (const b of E.batches) for (const c of b.comments || []) byId.set(c.id, c);
  for (const c of E.older) byId.set(c.id, c);
  A().zoomable(root);
  root.querySelectorAll('.ed-row[data-id]').forEach(row => {
    const c = byId.get(+row.dataset.id);
    row.onclick = ev => { if (c && !ev.target.closest('button,a,.thumb')) focusDraft(c); };
  });
}

// ---- history: finished batches (collapsed) and older comments
function histRow(c) {
  const st = editState(c), reps = (c.replies || []).filter(r => r.author !== 'user' || true);
  return `<div class="ed-hrow"><div class="ed-row st-${st.k}" data-id="${c.id}"><span class="num">${c.id}</span>
      <span class="ed-where">${esc(c.part || '')}${c.instance_name ? ' · ' + esc(c.instance_name) : ''}</span>
      <span class="ed-txt">${esc(c.text)}</span><span class="ed-st">${esc(c.status === 'open' ? 'open' : st.t)}</span></div>
    ${reps.map(r => `<div class="ed-rep"><b class="${esc(r.author)}">${r.author === 'claude' ? 'Designer' : esc(r.author)}</b> ${esc(r.text)}</div>`).join('')}
    <div class="ed-acts">${c.status !== 'resolved' ? `<button data-st="resolved" data-c="${c.id}">${icon('check')} Resolve</button>` : ''}
      ${c.status !== 'open' ? `<button data-st="open" data-c="${c.id}">Reopen</button>` : ''}</div></div>`;
}
function drawHist() {
  const done = E.batches.filter(b => b.status !== 'open').sort((x, y) => y.id - x.id);
  const ago = t => A().ago(t);
  const html = done.map(b => `<details class="ed-h" data-b="${b.id}"${E.hist.has(b.id) ? ' open' : ''}>
      <summary><b>Batch #${b.id}</b> <span class="mute">${b.total} edit${b.total === 1 ? '' : 's'} · ${b.status === 'stopped' ? 'stopped waiting' : 'done'} · ${ago(b.sent)}</span></summary>
      ${b.note ? `<div class="ed-bnote mute">${esc(b.note)}</div>` : ''}${(b.comments || []).map(histRow).join('')}</details>`).join('')
    + (E.older.length ? `<details class="ed-h ed-older"${E.olderOpen ? ' open' : ''}><summary><b>Older comments</b> <span class="mute">${E.older.length} open, not part of a batch</span></summary>
      ${E.older.map(histRow).join('')}</details>` : '');
  hist.innerHTML = (done.length || E.older.length ? '<div class="ed-sec">History</div>' : '') + html;
  hist.querySelectorAll('details').forEach(d => d.ontoggle = () => {
    if (d.classList.contains('ed-older')) E.olderOpen = d.open;
    else d.open ? E.hist.add(+d.dataset.b) : E.hist.delete(+d.dataset.b);
  });
  hist.querySelectorAll('[data-st]').forEach(btn => btn.onclick = async () => {
    try { await A().api(`/api/comments/${btn.dataset.c}`, { method: 'PATCH', body: { status: btn.dataset.st } }); }
    catch (e) { A().toast('Could not change the comment: ' + e.message, true); }
    await A().loadComments(true); E.sig = ''; await refresh();
  });
  wireRows(hist);
}

async function focusDraft(d) {
  if (!['open', 'draft'].includes(d.status)) return;
  const a = A(), S = a.S, slug = S.project.slug;
  const wantAsm = !!d.instance_id, ready = () => wantAsm ? S.view === 'asm' : S.view === 'part' && S.part?.slug === d.part;
  if (!ready()) {
    if (window.CladEditTray && !await window.CladEditTray.canLeave(d.id)) return;      // unsaved text in the open edit tray
    location.hash = wantAsm ? `#/${slug}/assembly` : `#/${slug}/part/${d.part}`;
    for (let i = 0; i < 40 && !ready(); i++) await new Promise(r => setTimeout(r, 150));
    await new Promise(r => setTimeout(r, 400));          // let the route reset and reload its comments
  }
  for (let i = 0; i < 40 && !S.comments.some(c => c.id === d.id); i++) await new Promise(r => setTimeout(r, 150));
  if (S.comments.some(c => c.id === d.id)) { if (S.focusComment !== d.id) a.focusComment(d.id); window.CladEditTray?.open(d.id); }
  drawDrafts();
}
sendBtn.onclick = async () => {
  if (!E.drafts.length || E.busy || openBatches().length) return;
  E.busy = true; drawSend();
  try {
    await A().api(`/api/projects/${E.slug}/batches/send`, { method: 'POST', body: { note: note.value.trim() || null } });
    note.value = ''; E.note = ''; E.sig = '';
    await A().loadComments(true); await refresh(); A().pollChat();
  } catch (e) { window.CladApp?.toast('Could not send the edits: ' + e.message, true); }
  E.busy = false; drawSend();
};

// ---------------------------------------------------------------- batch card in the chat
function cardHtml(m, clock) {
  const [title, ...rest] = String(m.text || '').split('\n');
  return `<div class="msg ${esc(m.author)} batchcard" data-id="${m.id}" data-batch="${m.batch_id}">
    <div class="bc-t">${esc(title)}</div>${rest.length ? `<div class="bc-note">${esc(rest.join('\n'))}</div>` : ''}
    <div class="bc-list"></div><div class="bc-prog"><i></i></div><div class="bc-s mute"></div>
    <span class="tm">${esc(m.author)} · ${clock}</span></div>`;
}
function paintCards() {
  if (!document.querySelector('#msgs .batchcard') || E.slug !== A()?.S.project?.slug) return;
  for (const b of E.batches) {
    const el = document.querySelector(`#msgs .batchcard[data-batch="${b.id}"]`); if (!el) continue;
    el.classList.toggle('done', b.status !== 'open');
    el.querySelector('.bc-list').innerHTML = b.comments.map(c => `<div class="bc-row ${esc(c.status)}"><span class="num">${c.id}</span>
      <span class="bc-w">${esc(c.part || '')}${c.instance_name ? ' · ' + esc(c.instance_name) : ''}</span><span class="bc-x">${esc(c.text)}</span>
      <span class="bc-st">${c.status === 'open' ? (c.seen_by_claude ? 'seen' : 'sent') : esc(c.status)}</span>
      ${(c.images || []).length ? `<div class="thumbs bc-imgs">${A().thumbsHtml(c.images)}</div>` : ''}</div>`).join('');
    A().zoomable(el);
    el.querySelector('.bc-prog i').style.width = (b.total ? 100 * (b.done + (b.asked || 0)) / b.total : 0) + '%';
    el.querySelector('.bc-s').textContent = b.status === 'done' ? `All ${b.total} addressed` : b.status === 'stopped' ? `Stopped waiting · ${b.done} of ${b.total} addressed` : `${b.done} of ${b.total} addressed`;
  }
  const box = $('#msgs'); if (box && box.scrollHeight - box.scrollTop - box.clientHeight < 120) box.scrollTop = box.scrollHeight;
}
new MutationObserver(ms => {
  const cards = ms.flatMap(m => [...m.addedNodes]).filter(n => n.classList?.contains('batchcard'));
  if (!cards.length) return;
  paintCards();
  if (cards.some(n => !E.batches.some(b => b.id === +n.dataset.batch))) changed();
}).observe($('#msgs'), { childList: true });
// without the live stream (down, or not yet up) ask every few seconds, as before
setInterval(() => { if (!document.hidden && !window.CladLive?.ok) refresh(); }, 4000);
document.addEventListener('visibilitychange', () => { if (!document.hidden && E.stale) refresh(); });
setInterval(tick, 1000);

window.CladEdits = { render: () => changed(), changed, cardHtml, refresh, live: () => paintProgress(), blocked: () => !!openBatches().length };
