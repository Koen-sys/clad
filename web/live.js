import { icon } from './icons.js';
// Live activity (contract 6): work banner, presence pill, read receipts, typing indicator, "working on this",
// auto-loaded versions with a toast and a part.py diff. Talks to app.js through window.CladApp and listens to
// GET /api/projects/{ref}/events (Server-Sent Events); app.js falls back to its polling when `CladLive.ok` is false.
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const A = () => window.CladApp;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const L = { slug: null, es: null, lastEvt: 0, state: null, got: 0, steps: [], seen: new Map(), shownResult: 0, doneT: 0, dismissed: 0, open: false, err: '', since: null, work: null, gone: null, t0: 0 };
const live = window.CladLive = {
  noteSeen(list) { list.forEach(m => { if (m.seen_by_claude_at) L.seen.set(m.id, m.seen_by_claude_at); }); decorateChat(); },
  get ok() { return !!L.es && L.es.readyState === 1 && Date.now() - L.lastEvt < 45000; },
  get state() { return L.state; }, paintPill, connect: slug => connect(slug),
  get work() { return $('#cstatus')?.dataset.down ? null : L.work; },      // what the status line says is going on (robotwork.js)
  // is the Designer away (the #cwarn box)? null while that is not known (robotdead.js)
  get gone() { return $('#cstatus')?.dataset.down || L.slug !== A()?.S.project?.slug ? null : L.gone; },
};

// ---------------------------------------------------------------- DOM
const vp = $('#viewport');
const wb = document.createElement('div');
wb.id = 'workbanner'; wb.hidden = true;
wb.innerHTML = `<div class="wb-main"><i class="cdot"></i><span class="wb-text"></span><span class="wb-part"></span><span class="wb-ag" hidden></span><span class="wb-el"></span><b class="wb-x" title="Dismiss" hidden>${icon('x')}</b></div>
  <div class="wb-seg" hidden><i></i><i></i><i></i><i></i><i></i></div><div class="wb-tl" hidden></div>`;
vp.insertBefore(wb, $('#banner'));
const typing = document.createElement('div');
typing.className = 'msg typing'; typing.hidden = true;
typing.innerHTML = '<span class="dots"><i></i><i></i><i></i></span>';   // dots only: the banner and the status line say what
const toastEl = document.createElement('div');
toastEl.id = 'livetoast'; toastEl.hidden = true; document.body.appendChild(toastEl);
const diffEl = document.createElement('div');
diffEl.id = 'diffpanel'; diffEl.hidden = true; document.body.appendChild(diffEl);

// ---------------------------------------------------------------- helpers
const isWork = s => s && (s.state === 'working' || s.state === 'building');
const fmtEl = s => { s = Math.max(0, Math.floor(s)); return s < 60 ? `${s}s` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };
const elapsed = () => { const s = L.state; return s && s.elapsed != null ? s.elapsed + (Date.now() - L.got) / 1000 : 0; };
const clock = t => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

// ---------------------------------------------------------------- connection
function connect(slug) {
  if (L.es) { L.es.close(); L.es = null; }
  Object.assign(L, { slug, state: null, steps: [], seen: new Map(), lastEvt: 0, shownResult: 0, dismissed: 0, open: false, since: null, t0: Date.now() });
  render();
  if (!slug) return;
  const es = new EventSource(`/api/projects/${encodeURIComponent(slug)}/events`);
  L.es = es;
  const on = (t, f) => es.addEventListener(t, e => { L.lastEvt = Date.now(); try { f(JSON.parse(e.data)); } catch (x) { console.warn('live', t, x); } });
  es.onopen = () => { L.lastEvt = Date.now(); };
  on('hello', d => { setState(d.state, true); L.steps = d.steps || []; fetchSeen(); editsChanged(); render(); });
  on('ping', () => {});
  on('activity', d => {
    if (d.step) {
      if (d.step.active) L.steps.forEach(x => { x.active = false; });
      const i = L.steps.findIndex(x => x.id === d.step.id);
      if (i < 0) L.steps.push(d.step); else L.steps[i] = d.step;
      L.steps = L.steps.slice(-60);
    }
    if (d.state) { setState(d.state); if (d.state.state === 'idle' || d.state.state === 'listening') L.steps.forEach(x => { x.active = false; }); }
    render();
  });
  on('presence', d => { if (d.state) setState(d.state); render(); });
  on('message', () => { A().pollChat().then(fetchSeen); });
  on('receipt', () => { fetchSeen(); editsChanged(); });
  on('comments', () => { A().pollProject(); editsChanged(); });
  on('assembly', () => { A().pollProject(); editsChanged(); });      // names shown with the edits
  on('project', () => { A().pollProject(); editsChanged(); });
  on('guides', d => A().guideEvent(d));
  on('version', onVersion);
}
const editsChanged = () => window.CladEdits?.changed();
function setState(s, first) {
  const prev = L.state;
  L.state = s; L.got = Date.now();
  if (isWork(s)) L.since = s.request?.started_at || s.started_at;     // the steps shown are those of this request
  // a build that failed during the current work is not used up here: it is shown when the work ends without a fix
  if (s?.result && s.result.ts > L.shownResult && !(isWork(s) && s.request && !s.result.ok)) {
    const age = s.now - s.result.ts;
    if (first ? age < (s.result.ok ? 4 : 300) : true) { L.shownResult = s.result.ts; L.showResult = s.result; L.showAt = Date.now() - (first ? age * 1000 : 0); L.dismissed = 0; }
    else L.shownResult = s.result.ts;
  }
  if (isWork(s)) { L.showResult = null; }
  if (prev && prev.state !== s.state) setTimeout(updateChat, 0);
  setTimeout(() => window.CladEdits?.live?.(), 0);          // the Edits panel shows per-edit working tags and the stuck notice
}
async function fetchSeen() {
  const first = A().C.slug === L.slug && A().C.first;      // only what the chat shows; before that, addMsgs reports it
  if (!L.slug || !first) return;
  try { live.noteSeen(await A().api(`/api/projects/${L.slug}/messages?after=${first - 1}`)); } catch {}
}

// watch navigation: follow the open project
setInterval(() => {
  const slug = A()?.S.project?.slug || null;
  if (slug !== L.slug) connect(slug);
  else if (!slug && L.es) connect(null);
}, 400);

// ---------------------------------------------------------------- banner
function render() {
  paintPill(); paintBanner(); decorateAll(); updateChat();
}
setInterval(() => { if (L.state) { paintBannerTick(); } }, 250);

function resultVisible() {
  const r = L.showResult;
  if (!r || L.dismissed === r.ts) return null;
  if (r.ok) return Date.now() - L.showAt < 4000 ? r : null;
  return r;
}
// A STEP import is started by the user: it has its own banner style and never counts as the Designer working.
function importVisible() {
  const im = L.state?.import;
  if (!im) return null;
  if (im.active) return im;
  if (L.impDismissed === im.ts) return null;
  if (im.ok) return (L.state.now - im.ts) * 1000 + (Date.now() - L.got) < 4000 ? im : null;
  return im;
}
function paintBanner() {
  const s = L.state, r0 = resultVisible();
  const showWork = isWork(s);
  const imp = showWork ? null : importVisible();
  const showImp = !!imp && (imp.active || !r0);
  const r = showImp ? null : r0;
  const inProj = !!A()?.S.project && !$('#proj').hidden;
  const show = inProj && (showWork || showImp || r);
  wb.hidden = !show;
  const Sx = A().S;
  A().setWork(inProj && showWork && partMatches(s) ? (s.part || (Sx.view === 'part' ? Sx.part?.slug : null)) : null);
  if (!show) { wb.classList.remove('open'); return; }
  wb.querySelector('.wb-ag').hidden = true;
  wb.className = (showWork ? (s.state === 'building' ? 'building' : 'working') : showImp ? (imp.active ? 'import' : imp.ok ? 'done' : 'failed') : r.ok ? 'done' : 'failed') + (L.open ? ' open' : '');
  const txt = wb.querySelector('.wb-text'), part = wb.querySelector('.wb-part'), seg = wb.querySelector('.wb-seg'), x = wb.querySelector('.wb-x');
  if (showImp) {
    txt.textContent = imp.active ? `Importing ${imp.file}${imp.n ? ` · part ${imp.i} of ${imp.n}` : ''}` : imp.text;
    part.textContent = imp.active ? `· ${imp.detail || imp.text.replace(/^Building part \d+ of \d+: /, '')}` : '';
    seg.hidden = true; x.hidden = imp.active; L.curImp = imp;
  } else if (showWork) {
    txt.textContent = s.step || (s.state === 'building' ? 'Building…' : 'Working…');
    part.textContent = s.part_name ? `· ${s.part_name}` : '';
    const n = s.agents?.length || 0, ag = wb.querySelector('.wb-ag');
    ag.hidden = !n; ag.textContent = `· ${n} agent${n === 1 ? '' : 's'}`;
    seg.hidden = s.state !== 'building';
    if (s.state === 'building') seg.querySelectorAll('i').forEach((e, i) => { e.className = i < s.stage_idx ? 'on' : i === s.stage_idx ? 'cur' : ''; });
    x.hidden = true;
  } else {
    txt.textContent = r.ok ? `Done · ${r.text}` : r.text;
    part.textContent = r.part_name ? `· ${r.part_name}` : '';
    seg.hidden = true; x.hidden = r.ok;
  }
  paintBannerTick(); paintTimeline();
}
function paintBannerTick() {
  const s = L.state;
  if (wb.hidden && !resultVisible() && !importVisible()) return;
  const el = wb.querySelector('.wb-el'), im = s?.import;
  if (!isWork(s) && im && wb.classList.contains('import')) el.textContent = fmtEl(im.elapsed + (Date.now() - L.got) / 1000);
  else if (!isWork(s) && im && !im.active && im.ok && !wb.hidden && !importVisible()) paintBanner();
  else if (isWork(s)) {
    el.textContent = fmtEl(elapsed());
    wb.querySelectorAll('.wb-tl [data-el]').forEach(e => { e.textContent = fmtEl(+e.dataset.el + (Date.now() - L.got) / 1000); });
  }
  else { const r = L.showResult; el.textContent = r?.seconds != null ? `${r.seconds}s` : ''; if (r?.ok && Date.now() - L.showAt >= 4000) paintBanner(); }
}
function partMatches(s) {
  const S = A().S;
  if (S.view === 'asm') return true;
  return !s.part || !S.part || s.part === S.part.slug;
}
function paintTimeline() {
  const tl = wb.querySelector('.wb-tl'); tl.hidden = !L.open;
  if (!L.open) return;
  const s = L.state, working = isWork(s), q = working ? s.request : null;
  const r = working ? (s.result && !s.result.ok ? s.result : null) : L.showResult;
  const err = r && !r.ok ? `<pre class="err">${esc((!working && L.err) || r.error)}</pre>` : '';
  const req = q?.title ? `<div class="wb-req">${q.kind === 'edits' ? 'Your edits' : 'Your message'}: “${esc(q.title)}”</div>` : '';
  const agents = (working && s.agents || []).map(a => `<div class="wb-agent"><span class="d">${esc(a.description)}</span><span class="s">${esc(a.action || '')}</span><span class="t" data-el="${+a.elapsed}">${fmtEl(a.elapsed + (Date.now() - L.got) / 1000)}</span></div>`).join('');
  const rows = requestSteps().map(x => `<div class="${working && x.active ? 'act' : ''}"><span class="t">${clock(x.ts)}</span><span class="s">${esc(x.text)}</span><span class="c">${working && x.active ? '<i class="mini"></i>' : icon('check')}</span></div>`).join('');
  tl.innerHTML = req + agents + err + (rows || (req || agents || err ? '' : '<div class="mute">No steps yet</div>'));
}
// the last 5 steps of the current request, newest first: no build stages, no "Done"/"Answered", equal neighbours merged
function requestSteps() {
  const out = [];
  for (const x of L.steps) {
    if (x.ts < (L.since || 0) || x.kind === 'done' || (x.kind === 'build' && x.ref?.startsWith('stage:')) || x.kind.startsWith('import')) continue;
    if (out.length && out[out.length - 1].text === x.text) out[out.length - 1] = x; else out.push(x);
  }
  return out.slice(-5).reverse();
}
wb.querySelector('.wb-main').onclick = async e => {
  if (e.target.classList.contains('wb-x') && L.curImp && wb.classList.contains('failed') && L.state?.import === L.curImp) { L.impDismissed = L.curImp.ts; return paintBanner(); }
  if (e.target.classList.contains('wb-x')) { L.dismissed = L.showResult?.ts || 0; return paintBanner(); }
  L.open = !L.open;
  const r = L.showResult;
  if (L.open && r && !r.ok && !L.err) {
    try { const f = await A().api(`/api/projects/${L.slug}/parts/${r.part}/last_failed`); L.err = (f.error || f.log || '').trim().split('\n').slice(-12).join('\n'); } catch {}
  }
  paintBanner();
};

// ---------------------------------------------------------------- presence pill and chat status line
// The project's live state says what the owner's Claude (MCP) does; the global presence (app.js, S.pres) is the session on
// this server and only counts on host projects, never on another user's.
// `state.ready` is set while the dispatcher reports on this project's own session: it counts instead of the server-wide one.
const hostPres = () => {
  if (!A()?.S.project?.host) return null;
  const ready = L.state?.ready;
  return ready == null ? A().S.pres : { ...A().S.pres, connected: ready, waiting: ready };
};
const connected = () => !!(L.state?.mcp || hostPres()?.connected);
function paintPill() {
  const S = A()?.S, pill = $('#pill'), cs = $('#cstatus'); if (!S?.project || !pill) return;
  const s = L.state, p = hostPres(), on = connected();
  let cls, label, status;
  if (isWork(s) && s.state === 'building') {
    cls = 'build'; label = `Designer: building${s.stage_idx >= 0 ? ` ${Math.min(s.stage_idx + 1, 5)}/5` : ''}`; status = `${label}: ${s.step || '…'}`;
  } else if (isWork(s)) {
    cls = 'work'; label = 'Designer: working'; status = `The Designer is working: ${s.step || '…'}`;
  } else if (s?.state === 'listening' || p?.waiting) {
    cls = 'on'; label = 'Designer: listening'; status = '';
  } else if (on) {
    cls = 'on'; label = 'Designer connected';
    status = p?.activity && p.activity_project === S.project.slug ? `The Designer is working: ${p.activity}` : '';
  } else { cls = 'off'; label = 'Designer: not connected'; status = ''; }   // the #cwarn box says it
  if (!isWork(s) && document.querySelector('#msgs .qcard.open')) status = 'The Designer asked a question';
  pill.className = `pill ${cls}`; pill.title = status || label;
  if (pill.lastElementChild.textContent !== label) pill.lastElementChild.textContent = label;
  if (cs && !cs.dataset.down) { cs.dataset.st = cls; if (cs.textContent !== status) cs.textContent = status; }
  const work = cls === 'build' ? { slug: S.project.slug, building: true, stage: s.stage }
    : status.startsWith('The Designer is working') ? { slug: S.project.slug } : null;
  // not said before the live state and, on a host project, the presence poll have answered (or 6 s without them)
  const known = !cs?.dataset.down && L.slug === S.project.slug && (Date.now() - L.t0 > 6000 || (!!s && (!S.project.host || !!S.pres)));
  const gone = known ? !on && !isWork(s) : null;
  const warn = $('#cwarn');
  if (warn) {
    const admin = window.CladAccount?.user?.is_admin && S.project.host;
    const html = `The Designer isn't connected. Your message will wait until it is. <a href="#/settings">Connect it in Settings</a>${admin ? ', or open Claude Code on this server (<code>clad wait</code>)' : ''}.`;
    if (warn.dataset.h !== html) { warn.dataset.h = html; warn.innerHTML = html; }
    warn.hidden = gone !== true;
  }
  if (JSON.stringify([work, gone]) !== JSON.stringify([L.work, L.gone])) { L.work = work; L.gone = gone; dispatchEvent(new Event('clad-work')); }
}
live.connected = connected;

// ---------------------------------------------------------------- chat: receipts, typing indicator
function decorateChat() {
  $$('#msgs .msg.user[data-id]').forEach(m => {
    const id = +m.dataset.id, seen = L.seen.get(id);
    let r = m.querySelector('.rcpt');
    if (!r) { r = document.createElement('span'); r.className = 'rcpt'; m.appendChild(r); }
    const t = seen ? 'Seen by the Designer ✓' : 'Sent';
    if (r.textContent !== t) { r.textContent = t; r.classList.toggle('seen', !!seen); r.title = seen ? `Seen ${clock(seen)}` : 'Not read by the Designer yet'; }
  });
}
function updateChat() {
  const box = $('#msgs'); if (!box) return;
  const s = L.state, on = isWork(s) && !!A()?.S.project;
  if (on) {
    typing.title = `The Designer is ${s.state === 'building' ? 'building' : 'working'}…`; typing.setAttribute('aria-label', typing.title);
    const near = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
    if (typing.parentNode !== box || box.lastElementChild !== typing) box.appendChild(typing);
    const was = typing.hidden; typing.hidden = false;
    if (was && near) box.scrollTop = box.scrollHeight;
  } else typing.hidden = true;
  decorateChat();
}
new MutationObserver(() => { const box = $('#msgs'); decorateChat(); if (!typing.hidden && box.lastElementChild !== typing) box.appendChild(typing); })
  .observe($('#msgs'), { childList: true });

// ---------------------------------------------------------------- comments, parts list, instance tree
function workingParts() {
  const s = L.state; if (!isWork(s)) return new Set();
  return new Set(s.part ? [s.part] : []);
}
function decorateAll() {
  decorateLists(); decorateChat();
}
function decorateLists() {
  const wp = workingParts(), S = A().S;
  $$('#partslist .prow[data-slug]').forEach(el => {
    const has = el.querySelector('.pwork'), want = wp.has(el.dataset.slug);
    if (want && !has) { const i = document.createElement('i'); i.className = 'mini pwork'; i.title = 'The Designer is working on this part'; el.querySelector('.pn')?.prepend(i); }
    else if (!want && has) has.remove();
  });
}
for (const sel of ['#partslist']) new MutationObserver(() => decorateAll()).observe($(sel), { childList: true });

// ---------------------------------------------------------------- new version: auto-load, toast, diff
async function onVersion(d) {
  editsChanged();
  const S = A().S;
  const partNow = S.part?.slug === d.part;
  try { await A().pollProject(); } catch {}
  showToast(d, partNow);
}
let toastT = 0;
function showToast(d, inPart) {
  const here = inPart || A().S.view === 'asm';
  toastEl.innerHTML = `<span>${here ? `v${d.num} loaded` : `${esc(d.part_name || d.part)} v${d.num} built`}${d.message ? `: ${esc(d.message)}` : ''}</span>` +
    (d.num > 1 ? '<button class="wc">What changed</button>' : '') + `<b class="tx">${icon('x')}</b>`;
  toastEl.hidden = false;
  toastEl.querySelector('.wc')?.addEventListener('click', () => { openDiff(d); });
  toastEl.querySelector('.tx').onclick = () => { toastEl.hidden = true; };
  clearTimeout(toastT); toastT = setTimeout(() => { toastEl.hidden = true; }, 14000);
}
async function openDiff(d) {
  diffEl.hidden = false; diffEl.innerHTML = '<div class="dh"><b>Loading…</b></div>';
  try {
    const r = await A().api(`/api/projects/${L.slug}/parts/${d.part}/versions/${d.num}/diff?against=${d.num - 1}`);
    const params = r.params.length ? `<div class="dp"><h4>Parameters</h4>${r.params.map(p =>
      `<div><code>${esc(p.name)}</code> ${p.old == null ? '<span class="add">added</span>' : `<span class="del">${esc(p.old)}</span>`} → ${p.new == null ? '<span class="del">removed</span>' : `<span class="add">${esc(p.new)}</span>`}</div>`).join('')}</div>` : '';
    const lines = (r.diff || '').split('\n').map(l => `<div class="${l.startsWith('+++') || l.startsWith('---') ? 'hd' : l.startsWith('@@') ? 'hk' : l.startsWith('+') ? 'add' : l.startsWith('-') ? 'del' : ''}">${esc(l) || '&nbsp;'}</div>`).join('');
    const note = d.message ? `<div class="dp">${esc(d.message)}</div>` : '';      // what changed in words; the code is a click away
    diffEl.innerHTML = `<div class="dh"><b>${esc(d.part_name || r.part)}: v${r.from} → v${r.to}</b><span class="grow"></span><button class="dx" aria-label="Close">${icon('x')}</button></div>
      ${note}${params}${r.diff ? `<details class="dcode"><summary>Code <span class="mute">+${r.added} −${r.removed}</span></summary><div class="dd">${lines}</div></details>` : '<div class="dp mute">The design did not change</div>'}`;
  } catch (e) { diffEl.innerHTML = `<div class="dh"><b>Could not load the diff</b><span class="grow"></span><button class="dx" aria-label="Close">${icon('x')}</button></div><p class="mute">${esc(e.message)}</p>`; }
  diffEl.querySelector('.dx').onclick = () => { diffEl.hidden = true; };
}
addEventListener('keydown', e => { if (e.key === 'Escape' && !diffEl.hidden) diffEl.hidden = true; });
live.openDiff = openDiff;
