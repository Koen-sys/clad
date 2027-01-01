// The start page: projects on the left, the selected project's parts on the right, one search over everything.
// app.js calls CladHome.show() (route "#/"), .poll() (with its presence poll) and .presence(). The page is rendered to
// HTML strings and morphed into the live DOM, so a poll only touches what changed: focus, scroll, typed text, open
// menus and pictures stay. Project rows stay `a.card.proj` with a `.pmore` button: deleteproject.js hangs its menu on those.
import { icon } from './icons.js';
import { statusRobot } from './robotstatus.js';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const enc = encodeURIComponent;
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
const ago = t => { const s = Date.now() / 1000 - t; return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)}m ago` : s < 86400 ? `${Math.floor(s / 3600)}h ago` : new Date(t * 1000).toLocaleDateString(); };
const app = () => window.CladApp;
const toast = (m, bad) => app().toast(m, !!bad);
const api = (path, opt) => app().api(path, opt);
const local = {
  get: (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
};

const home = $('#home'), body = $('.hbody', home), list = $('#projlist'), main = $('#hmain'), search = $('#hq');
const narrow = matchMedia('(max-width:899px)');
const H = {
  ps: null, sel: local.get('clad.home.sel', null), q: '', filter: 'all', picked: new Set(), anchor: null, edit: null,
  detail: false, scroll: 0, seq: 0, busy: false, mcp: null, mcpAt: 0, rendering: false, pose: '',
};
$('.hsearch', home).insertAdjacentHTML('afterbegin', icon('search'));

// The page has no header of its own (style.css): the account menu sits at the end of its bar, and goes back after it.
const menuEl = $('#usermenu');
const placeMenu = () => (home.hidden ? $('#top').insertBefore(menuEl, $('#pill')) : $('.hbar', home).append(menuEl));
const drawRobot = () => statusRobot($('#hrobot'), home.hidden ? '' : H.pose);    // nothing is kept or animated elsewhere
new MutationObserver(() => { placeMenu(); drawRobot(); }).observe(home, { attributeFilter: ['hidden'] });
placeMenu();

// ---------------------------------------------------------------- data
const project = slug => H.ps?.find(p => p.slug === slug);
const partOf = key => { const [s, x] = key.split('/'); const p = project(s); const part = p?.parts.find(y => y.slug === x); return part && { p, part, key }; };
const current = () => project(H.sel) || H.ps?.[0];
const hasAsm = p => p.placed > 0 || p.parts.length > 1;
const openHref = p => `#/${p.slug}${hasAsm(p) ? '/assembly' : ''}`;
const openLabel = p => hasAsm(p) ? 'Open assembly' : p.parts.length ? 'Open part' : 'Open project';

async function load(force) {
  if (home.hidden || (document.hidden && !force) || (H.busy && !force)) return;
  const seq = ++H.seq; H.busy = true;
  try {
    const ps = await api('/api/projects?light=1');
    if (seq !== H.seq) return;                       // an older answer must not undo a newer one
    H.ps = ps.sort((a, b) => (b.last_activity || 0) - (a.last_activity || 0));
    render();
  } catch { /* offline: keep what is shown; 401 is handled by api() */ }
  finally { if (seq === H.seq) H.busy = false; }
}

// ---------------------------------------------------------------- morphing: make `cur` look like `next`, keeping nodes
const keyOf = n => n.nodeType === 1 ? n.getAttribute('data-key') : null;
function morph(cur, next) {
  const want = new Set(), have = new Map();
  for (const n of next.childNodes) { const k = keyOf(n); if (k) want.add(k); }
  for (const n of cur.childNodes) { const k = keyOf(n); if (k) have.set(k, n); }
  let at = cur.firstChild;
  const dropGone = () => { while (at && keyOf(at) && !want.has(keyOf(at))) { const x = at; at = at.nextSibling; x.remove(); } };
  for (const n of [...next.childNodes]) {
    dropGone();
    const k = keyOf(n);
    let m = k ? have.get(k) : at && !keyOf(at) ? at : null;
    if (m && m.nodeName !== n.nodeName) m = null;
    if (!m) { cur.insertBefore(n, at); continue; }
    if (m === at) at = at.nextSibling; else cur.insertBefore(m, at);
    if (m.nodeType !== 1) { if (m.nodeValue !== n.nodeValue) m.nodeValue = n.nodeValue; continue; }
    for (const a of [...m.attributes]) if (!n.hasAttribute(a.name)) m.removeAttribute(a.name);
    for (const a of [...n.attributes]) if (m.getAttribute(a.name) !== a.value) m.setAttribute(a.name, a.value);
    if (m.type === 'checkbox') m.checked = n.hasAttribute('checked');
    morph(m, n);
  }
  while (at) { const x = at; at = at.nextSibling; x.remove(); }
}
function patch(el, html) { const t = document.createElement('template'); t.innerHTML = html; morph(el, t.content); }

// ---------------------------------------------------------------- search and filters
const norm = s => String(s || '').toLowerCase().replace(/[-_\s]+/g, ' ').trim();
const groupName = x => (x.group || '').trim() || 'Ungrouped';
function hits() {                                    // [{p, nameHit, parts}] over all projects
  const terms = norm(H.q).split(' ').filter(Boolean);
  const all = s => terms.every(t => s.includes(t));
  return H.ps.map(p => {
    const pn = norm(p.name);
    const parts = p.parts.filter(x => {
      const own = norm(`${x.name} ${x.group || ''}`);
      return terms.some(t => own.includes(t)) && all(`${own} ${pn}`);
    });
    return { p, nameHit: all(pn), parts };
  }).filter(h => h.nameHit || h.parts.length);
}
const FILTERS = [
  ['all', 'All', () => true], ['loose', 'Not in assembly', x => !x.instances], ['edits', 'Open edits', x => x.open_edits > 0],
  ['failed', 'Failed build', x => x.status === 'failed'], ['library', 'Library', x => x.kind === 'library'],
];

// ---------------------------------------------------------------- HTML
const pic = url => url ? `<img loading="lazy" decoding="async" alt="" draggable="false" src="${esc(url)}">` : icon('box');

function rowHtml(p, on) {
  const open = p.comments.open || 0;
  return `<a class="card proj${on ? ' on' : ''}" data-key="${esc(p.slug)}" href="#/${esc(p.slug)}"${on ? ' aria-current="true"' : ''} title="${esc(p.name)} (double-click opens)">
    <span class="th">${pic(p.thumbnail)}</span>
    <span class="bd"><b>${esc(p.name)}</b><span>${plural(p.parts.length, 'part')} · ${ago(p.last_activity)}</span></span>
    ${open ? `<span class="ebadge" title="${plural(open, 'open edit')}" aria-label="${plural(open, 'open edit')}">${open}</span>` : ''}
    <button type="button" class="pmore" title="Project actions" aria-haspopup="menu" aria-label="Actions for ${esc(p.name)}">${icon('more')}</button></a>`;
}

function sizeText(x) {
  if (!x.bbox) return x.status === 'failed' ? 'No successful build' : 'Not built yet';
  const d = x.bbox.max.map((v, i) => v - x.bbox.min[i]);
  return d.map(v => +v.toFixed(v < 100 ? 1 : 0)).join(' × ') + ' mm';
}

function editInput(value, label) {
  return `<input class="hedit" data-key="edit" type="text" maxlength="${label === 'Description' ? 300 : 80}" aria-label="${label}" placeholder="${label}" value="${esc(value)}" autocomplete="off">`;
}

function tileHtml(p, x) {
  const key = `${p.slug}/${x.slug}`, on = H.picked.has(key);
  const editing = H.edit?.kind === 'part' && H.edit.key === key;
  const size = sizeText(x), use = x.instances ? `×${x.instances} in assembly` : 'not in assembly';
  const edits = x.open_edits ? plural(x.open_edits, 'open edit') : '';
  const full = [x.name, size, use, x.status === 'failed' ? 'build failed' : '', edits, x.kind === 'library' ? 'from the component library' : ''].filter(Boolean).join(', ');
  const marks = (x.status === 'failed' ? '<span class="mark bad" title="The last build failed">' + icon('alert') + 'Build failed</span>' : '')
    + (x.open_edits ? `<span class="mark edits" title="${edits}">${icon('message')}${x.open_edits}</span>` : '')
    + (x.kind === 'library' ? `<span class="mark lib" title="From the component library">${icon('library')}</span>` : '');
  // only what is worth a look is shown: more than one in the assembly, or none (unless the filter already says so)
  const note = x.instances > 1 ? `×${x.instances}` : !x.instances && hasAsm(p) && !(H.filter === 'loose' && !H.q) ? 'not placed' : '';
  const inner = `<span class="tpic">${pic(x.thumbnail)}${marks ? `<span class="marks">${marks}</span>` : ''}</span>
      <span class="ttext">${editing ? editInput(H.edit.value, 'Part name') : `<span class="tname">${esc(x.name)}</span>`}
      <span class="tline"><span class="tsize">${esc(size)}</span>${note ? `<span class="tuse">${note}</span>` : ''}</span></span>`;
  return `<div class="tile${on ? ' picked' : ''}" data-key="${esc(key)}">
    ${editing ? `<div class="tlink">${inner}</div>` : `<a class="tlink" href="#/${esc(p.slug)}/part/${esc(x.slug)}" title="${esc(full)}" aria-label="${esc(full)}" draggable="false">${inner}</a>`}
    <input type="checkbox" class="tchk" aria-label="Select ${esc(x.name)}"${on ? ' checked' : ''}>
    <button type="button" class="tmore" title="Part actions" aria-haspopup="menu" aria-label="Actions for ${esc(x.name)}">${icon('more')}</button></div>`;
}
const tiles = (p, parts, key) => `<div class="tiles" data-key="${esc(key)}">${parts.map(x => tileHtml(p, x)).join('')}</div>`;

const emptyHtml = (title, text, buttons = '') => `<div class="hempty" data-key="empty">${icon('box')}<b>${title}</b><p>${text}</p>${buttons ? `<div class="row">${buttons}</div>` : ''}</div>`;

function headHtml(p) {
  const f = (kind, value, label) => H.edit?.kind === kind && H.edit.slug === p.slug ? editInput(H.edit.value, label) : null;
  const pen = (kind, what) => `<button type="button" class="ib pen" data-edit="${kind}" title="${what}" aria-label="${what}">${icon('pencil')}</button>`;
  const placed = p.placed, open = p.comments.open || 0;
  const name = f('name', p.name, 'Project name'), desc = f('desc', p.description, 'Description');
  // a description sits above the button; the quiet "Add a description" below it, so it leaves no hole while hidden
  const about = `<div class="pdesc" data-key="about">${desc || (p.description ? `<span>${esc(p.description)}</span>${pen('desc', 'Edit description')}`
    : '<button type="button" class="linkbtn" data-edit="desc">Add a description</button>')}</div>`;
  return `<header class="phead" data-key="head ${esc(p.slug)}">
    <a class="pimg" href="${esc(openHref(p))}" aria-label="${openLabel(p)}: ${esc(p.name)}" title="${openLabel(p)}">${pic(p.thumbnail)}</a>
    <div class="pinfo">
      <div class="ptitle" data-key="title">${name || `<h1 title="${esc(p.name)}">${esc(p.name)}</h1>${pen('name', 'Rename project')}`}</div>
      <div class="pfacts" data-key="facts">${[plural(p.parts.length, 'part'), placed ? `${placed} placed` : '', open ? plural(open, 'open edit') : ''].filter(Boolean).join(' · ')}</div>
      ${p.description ? about : ''}
      <div class="pbtns" data-key="open"><a class="btnlink primary" href="${esc(openHref(p))}">${openLabel(p)}</a></div>
      ${p.description ? '' : about}
    </div></header>`;
}

function partsHtml(p) {
  if (!p.parts.length) return emptyHtml('No parts yet', 'Open the project and drop a STEP file there, or ask the Designer to build the first part.');
  const counts = Object.fromEntries(FILTERS.map(([id, , test]) => [id, p.parts.filter(test).length]));
  const shown = FILTERS.filter(([id]) => id !== 'all' && (counts[id] || H.filter === id) && p.parts.length > 1);
  if (!shown.some(([id]) => id === H.filter)) H.filter = 'all';
  let html = shown.length ? `<div class="hchips" data-key="chips" role="group" aria-label="Filter parts">${[FILTERS[0], ...shown].map(([id, label]) =>
    `<button type="button" class="fchip${H.filter === id ? ' on' : ''}" data-filter="${id}" aria-pressed="${H.filter === id}">${label}<span>${counts[id]}</span></button>`).join('')}</div>` : '';
  const test = FILTERS.find(f => f[0] === H.filter)[2], filtered = H.filter !== 'all';
  // same groups, names and order as the parts tree of the project (app.js renderPartsList)
  const groups = new Map();
  p.parts.forEach(x => { const g = groupName(x); if (!groups.has(g)) groups.set(g, []); groups.get(g).push(x); });
  const names = [...groups.keys()].sort((a, b) => a === 'Ungrouped' ? 1 : b === 'Ungrouped' ? -1 : a.localeCompare(b, undefined, { sensitivity: 'base' }));
  const bare = names.length === 1 && names[0] === 'Ungrouped';
  const folded = new Set(local.get(`clad.home.folded.${p.slug}`, []));
  if (!p.parts.some(test)) return html + emptyHtml('No parts match this filter', 'Nothing here right now.', '<button type="button" data-filter="all">Show all</button>');
  return html + names.map(g => {
    const parts = groups.get(g).filter(test);
    if (!parts.length) return '';
    const open = bare || filtered || !folded.has(g);
    const label = `<span class="gn">${esc(g)}</span><span class="gc">${parts.length}</span>`;
    const head = bare ? '' : filtered ? `<div class="ghead still" data-key="h">${label}</div>`
      : `<button type="button" class="ghead" data-key="h" data-fold="${esc(g)}" aria-expanded="${open}">${icon(open ? 'down' : 'right')}${label}</button>`;
    return `<section class="hgroup" data-key="g ${esc(p.slug)} ${esc(g)}">${head}${open ? tiles(p, parts, 'tiles') : ''}</section>`;
  }).join('');
}

function resultsHtml(found) {
  const n = found.reduce((s, h) => s + h.parts.length, 0);
  if (!found.length) return emptyHtml('Nothing matches', `No project, part or group is called “${esc(H.q.trim())}”.`, '<button type="button" data-clearq>Clear search</button>');
  return `<div class="hshead" data-key="shead" role="status">${n ? plural(n, 'part') : plural(found.length, 'project')} found for “${esc(H.q.trim())}”</div>`
    + found.map(({ p, parts }) => `<section class="hgroup" data-key="s ${esc(p.slug)}">
      <a class="hsproj" data-key="h" href="${esc(openHref(p))}" title="${openLabel(p)}"><span class="th">${pic(p.thumbnail)}</span><b>${esc(p.name)}</b>
        <span class="mute">${parts.length ? plural(parts.length, 'match').replace('matchs', 'matches') : plural(p.parts.length, 'part')}</span><span class="go">${openLabel(p)}${icon('right')}</span></a>
      ${parts.length ? tiles(p, parts, 'tiles') : ''}</section>`).join('');
}

function selbarHtml() {
  if (!H.picked.size) return '';
  return `<div class="selbar" data-key="selbar" role="toolbar" aria-label="Selected parts"><b role="status">${H.picked.size} selected</b><span class="grow"></span>
    <button type="button" data-bulk="step">${icon('download')}<span class="long">Download </span>STEP</button><button type="button" data-bulk="stl">${icon('download')}<span class="long">Download </span>STL</button>
    <button type="button" data-bulk="delete" class="warnbtn">${icon('trash')}Delete…</button><button type="button" data-bulk="clear">Clear</button></div>`;
}

let lastView = '';
function render() {
  if (home.hidden || !H.ps) return;
  const active = document.activeElement;
  H.rendering = true;
  const q = norm(H.q), p = current();
  if (p && p.slug !== H.sel) H.sel = p.slug;
  const found = q ? hits() : null;
  const view = q ? `q:${q}` : `p:${p?.slug}`;
  body.classList.toggle('empty', !H.ps.length);
  body.classList.toggle('searching', !!q);
  body.classList.toggle('detail', H.detail);
  home.classList.toggle('nothing', !H.ps.length);

  const rows = found ? found.map(h => h.p) : H.ps;
  patch(list, rows.length ? rows.map(x => rowHtml(x, !q && x.slug === p.slug)).join('') : '<p class="mute none" data-key="none">No matching project.</p>');

  const back = '<button type="button" class="hback linkbtn" data-key="back" data-back>' + icon('left') + 'Projects</button>';
  const content = () => !H.ps.length
    ? emptyHtml('No projects yet', 'Start a project, or drop a <code>.step</code> file anywhere on this page.',
      '<button type="button" class="primary" data-new>New project</button><button type="button" data-import>Import</button>')
    : (q ? resultsHtml(found) : back + headHtml(p) + partsHtml(p)) + selbarHtml();
  let html = content();
  patch(main, html);
  // act only on what can be seen: a selection does not survive being filtered, folded or searched away
  const seen = new Set($$('.tile', main).map(t => t.dataset.key));
  const lost = [...H.picked].filter(k => !seen.has(k));
  if (lost.length) { lost.forEach(k => H.picked.delete(k)); patch(main, content()); }
  main.classList.toggle('selecting', H.picked.size > 0);
  if (view !== lastView) { if (lastView) main.scrollTop = 0; lastView = view; }
  shade();
  H.rendering = false;
  if (active && active !== document.body && active.isConnected && document.activeElement !== active && home.contains(active)) active.focus({ preventScroll: true });
  if (H.edit?.fresh) { const i = $('.hedit', home); if (i) { H.edit.fresh = false; i.focus(); i.select(); } }
  if (menu?.key && !partOf(menu.key)) closeMenu();
}

// ---------------------------------------------------------------- choosing a project
function select(slug, { detail = true } = {}) {
  if (H.q) { H.q = ''; search.value = ''; }
  if (slug !== H.sel) { H.filter = 'all'; H.picked.clear(); H.edit = null; }
  H.sel = slug; local.set('clad.home.sel', slug);
  if (detail && narrow.matches && !H.detail) { history.pushState({ cladHome: slug }, ''); H.detail = true; }
  render();
}
function back() {
  if (history.state?.cladHome) return history.back();
  H.detail = false; render();
}
addEventListener('popstate', e => { H.detail = !!e.state?.cladHome; if (e.state?.cladHome) H.sel = e.state.cladHome; render(); });

list.addEventListener('click', e => {
  const row = e.target.closest('a.card.proj');
  if (!row || e.target.closest('button') || e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;
  e.preventDefault(); select(row.dataset.key); row.focus?.({ preventScroll: true });
});
list.addEventListener('dblclick', e => {
  const row = e.target.closest('a.card.proj');
  if (row && !e.target.closest('button')) location.hash = `#/${row.dataset.key}`;
});
list.addEventListener('keydown', e => {
  const row = e.target.closest('a.card.proj');
  if (!row || e.target !== row) return;
  if (e.key === 'Enter') { e.preventDefault(); location.hash = `#/${row.dataset.key}`; }
  else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    const next = e.key === 'ArrowDown' ? row.nextElementSibling : row.previousElementSibling;
    if (next?.matches('a.card.proj')) { next.focus(); if (!H.q) select(next.dataset.key, { detail: false }); }
    else if (e.key === 'ArrowUp') search.focus();
  } else if (e.key === 'ArrowRight') { e.preventDefault(); ($('.pbtns a', main) || $('.tlink', main))?.focus(); }
});

// ---------------------------------------------------------------- selecting parts
function pick(key, e) {
  const order = $$('.tile', main).map(t => t.dataset.key);
  if (e?.shiftKey && order.includes(H.anchor)) {
    const [a, b] = [order.indexOf(H.anchor), order.indexOf(key)].sort((x, y) => x - y);
    order.slice(a, b + 1).forEach(k => H.picked.add(k));
  } else {
    H.picked.has(key) ? H.picked.delete(key) : H.picked.add(key);
    H.anchor = key;
  }
  render();
}
const picks = () => [...H.picked].map(partOf).filter(Boolean);

// ---------------------------------------------------------------- menus (same look as the library's)
let menu = null;
function closeMenu(refocus) {
  if (!menu) return;
  const { el, anchor } = menu; menu = null; el.remove();
  anchor?.setAttribute?.('aria-expanded', 'false');
  if (refocus && anchor?.isConnected) anchor.focus({ preventScroll: true });
}
function popMenu(at, entries, key) {          // at = the ⋯ button, or {x, y} of a right-click
  closeMenu();
  const el = document.createElement('div'); el.className = 'libmenu hmenu'; el.setAttribute('role', 'menu');
  el.innerHTML = entries.map((e, i) => e.sep ? '<hr>' : e.href
    ? `<a role="menuitem" tabindex="-1" href="${esc(e.href)}"${e.download ? ' download' : ''}${e.print ? ' data-print' : ''} data-i="${i}">${esc(e.label)}</a>`
    : `<button type="button" role="menuitem" tabindex="-1" class="${e.danger ? 'danger' : ''}" data-i="${i}">${esc(e.label)}</button>`).join('');
  document.body.appendChild(el);
  const anchor = at.getBoundingClientRect ? at : null, r = anchor?.getBoundingClientRect(), w = el.offsetWidth, h = el.offsetHeight;
  const x = r ? r.right - w : at.x, y = r ? (r.bottom + h + 8 > innerHeight ? r.top - h - 4 : r.bottom + 4) : at.y;
  el.style.left = `${Math.max(8, Math.min(innerWidth - w - 8, x))}px`; el.style.top = `${Math.max(8, Math.min(innerHeight - h - 8, y))}px`;
  anchor?.setAttribute('aria-expanded', 'true');
  menu = { el, anchor: anchor || document.activeElement, key };
  el.addEventListener('click', ev => {
    const item = ev.target.closest('[data-i]'); if (!item) return;
    const fn = entries[+item.dataset.i].fn;
    setTimeout(() => { closeMenu(!fn); fn?.(); }, 0);          // after the link has done its own thing
  });
  el.addEventListener('keydown', ev => {
    const items = $$('[data-i]', el), i = items.indexOf(document.activeElement);
    const to = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: items.length - 1 }[ev.key];
    if (to !== undefined) { ev.preventDefault(); items[(to + items.length) % items.length].focus(); }
    else if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeMenu(true); }
    else if (ev.key === 'Tab') closeMenu(true);
    else if (ev.key === ' ' && document.activeElement.tagName === 'A') { ev.preventDefault(); document.activeElement.click(); }
  });
  $('[data-i]', el)?.focus({ preventScroll: true });
}
addEventListener('mousedown', e => { if (menu && !menu.el.contains(e.target)) closeMenu(); }, true);
addEventListener('resize', () => closeMenu());
main.addEventListener('scroll', () => { closeMenu(); shade(); if (!H.rendering && !home.hidden) H.scroll = main.scrollTop; }, { passive: true });
// a hairline under the filters only while tiles pass beneath them
function shade() { const c = $('.hchips', main); main.classList.toggle('under', !!c && c.getBoundingClientRect().top - main.getBoundingClientRect().top < 1 && main.scrollTop > 0); }

const fileUrl = (p, x, ext) => `/api/projects/${enc(p.slug)}/parts/${enc(x.slug)}/files/part.${ext}`;
function partMenu(key, at) {
  if (H.picked.size > 1 && H.picked.has(key)) return popMenu(at, [
    { label: `Download ${H.picked.size} × STEP`, fn: () => download(picks(), 'step') },
    { label: `Download ${H.picked.size} × STL`, fn: () => download(picks(), 'stl') },
    { sep: true }, { label: `Delete ${H.picked.size} parts…`, danger: true, fn: () => deleteDialog(picks()) }], key);
  const t = partOf(key); if (!t) return;
  const { p, part: x } = t;
  popMenu(at, [
    { label: 'Open', href: `#/${p.slug}/part/${x.slug}` },
    ...(x.instances ? [{ label: 'Show in assembly', fn: () => app().showInAssembly(p.slug, x.slug) }] : []),
    { label: 'Rename', fn: () => startEdit({ kind: 'part', key, value: x.name, was: x.name }) },
    { label: 'Add to assembly', fn: () => addToAssembly(p, x) },
    ...(x.latest ? [{ sep: true }, { label: 'Download STEP', href: fileUrl(p, x, 'step'), download: true },
      { label: 'Download STL', href: fileUrl(p, x, 'stl'), download: true },
      { label: 'Print', href: `/print.html#/${p.slug}/${x.slug}`, print: true }] : []),
    { sep: true }, { label: 'Delete…', danger: true, fn: () => deleteDialog([t]) },
  ], key);
}

async function addToAssembly(p, x) {
  try {
    await api(`/api/projects/${p.slug}/assembly/instances`, { method: 'POST', body: { part: x.slug } });
    toast(`Added ${x.name} to the assembly`); await load(true);
  } catch (e) { toast(e.message, true); }
}

async function download(items, ext) {
  const ready = items.filter(t => t.part.latest), skipped = items.length - ready.length;
  if (skipped) toast(`${plural(skipped, 'part')} without a build skipped`, true);
  for (const [i, { p, part }] of ready.entries()) {
    if (i) await new Promise(r => setTimeout(r, 350));       // browsers drop downloads started at the same instant
    const a = document.createElement('a'); a.href = fileUrl(p, part, ext); a.download = '';
    document.body.appendChild(a); a.click(); a.remove();
  }
}

// ---------------------------------------------------------------- renaming in place
function startEdit(edit) { H.edit = { ...edit, fresh: true }; render(); }
function editDone(focus) {
  const e = H.edit; H.edit = null; render();
  if (!focus || !e) return;
  const el = e.kind === 'part' ? $(`.tile[data-key="${CSS.escape(e.key)}"] .tmore`, main) : $(`[data-edit="${e.kind}"]`, main);
  el?.focus({ preventScroll: true });
}
async function commitEdit(focus) {
  const e = H.edit; if (!e || e.saving) return;
  const value = e.value.trim();
  if (value === (e.was || '') || (!value && e.kind !== 'desc')) return editDone(focus);
  e.saving = true;
  try {
    if (e.kind === 'part') {
      const t = partOf(e.key);
      await api(`/api/projects/${t.p.slug}/parts/${t.part.slug}`, { method: 'PATCH', body: { name: value } });
      t.part.name = value;
    } else {
      await api(`/api/projects/${e.slug}`, { method: 'PATCH', body: { [e.kind === 'name' ? 'name' : 'description']: value } });
      project(e.slug)[e.kind === 'name' ? 'name' : 'description'] = value;
    }
    editDone(focus); load(true);
  } catch (ex) { e.saving = false; toast(ex.message, true); }
}
home.addEventListener('input', e => { if (e.target.matches('.hedit') && H.edit) H.edit.value = e.target.value; });
home.addEventListener('keydown', e => {
  if (!e.target.matches('.hedit')) return;
  if (e.key === 'Enter') { e.preventDefault(); commitEdit(true); }
  else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); editDone(true); }
});
home.addEventListener('focusout', e => {      // clicking elsewhere saves; switching to another window does not
  if (e.target.matches('.hedit') && !H.rendering) setTimeout(() => { if (document.activeElement !== e.target && e.target.isConnected) commitEdit(false); }, 0);
});

// ---------------------------------------------------------------- deleting parts
function deleteDialog(items) {
  if (!items.length) return;
  const from = document.activeElement;
  const sum = k => items.reduce((n, t) => n + (t.part[k] || 0), 0);
  const placed = sum('instances'), versions = sum('version_count'), edits = sum('edits');
  const typed = items.length > 1 || placed > 0;
  const title = items.length === 1 ? `Delete ${items[0].part.name}?` : `Delete ${items.length} parts?`;
  const many = new Set(items.map(t => t.p.slug)).size > 1;
  const d = document.createElement('div'); d.className = 'dlg-back';
  d.innerHTML = `<div class="dlg hdel" role="alertdialog" aria-modal="true" aria-labelledby="hdel-t" aria-describedby="hdel-d">
    <h2 id="hdel-t">${esc(title)}</h2>
    <ul>${items.map(({ p, part: x }) => `<li data-k="${esc(p.slug)}/${esc(x.slug)}"><span class="th">${pic(x.thumbnail)}</span><b>${esc(x.name)}</b>
      <span class="mute">${many ? esc(p.name) + ' · ' : ''}${x.instances ? `×${x.instances} placed` : 'not placed'} · ${plural(x.version_count, 'version')} · ${plural(x.edits, 'edit')}</span></li>`).join('')}</ul>
    <p id="hdel-d"><b>${plural(placed, 'placed instance')}</b>, <b>${plural(versions, 'version')}</b> and <b>${plural(edits, 'edit')}</b> ${items.length === 1 ? 'go with it' : 'go with them'}. It can't be undone.${
      items.some(t => t.part.kind === 'library') ? ' Library components stay in the library.' : ''}</p>
    ${typed ? '<label class="mute" for="hdel-c">Type <b>delete</b> to confirm</label><input id="hdel-c" autocomplete="off" spellcheck="false">' : ''}
    <p class="acct-err" role="alert" hidden></p>
    <div class="row end"><button type="button" data-cancel>Cancel</button><button type="button" class="dangerbtn" data-ok${typed ? ' disabled' : ''}>Delete</button></div></div>`;
  document.body.appendChild(d);
  const inp = $('input', d), ok = $('[data-ok]', d), err = $('.acct-err', d);
  let running = false;
  const close = () => { if (running) return; d.remove(); if (from?.isConnected) from.focus({ preventScroll: true }); };
  d.addEventListener('mousedown', e => { if (e.target === d) close(); });
  $('[data-cancel]', d).onclick = close;
  if (inp) {
    inp.oninput = () => { ok.disabled = inp.value.trim().toLowerCase() !== 'delete'; };
    inp.onkeydown = e => { if (e.key === 'Enter' && !ok.disabled) ok.click(); };
  }
  d.onkeydown = e => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
    if (e.key !== 'Tab') return;                     // the focus stays in the dialog
    const f = $$('input, button:not(:disabled)', d), i = f.indexOf(document.activeElement);
    e.preventDefault(); f[(i + (e.shiftKey ? -1 : 1) + f.length) % f.length].focus();
  };
  let left = items.slice();
  ok.onclick = async () => {
    running = true; ok.disabled = true; ok.textContent = 'Deleting…'; err.hidden = true;
    const failed = [], errors = [];
    for (const t of left) {
      try {
        await api(`/api/projects/${t.p.slug}/parts/${t.part.slug}`, { method: 'DELETE' });
        H.picked.delete(t.key); $(`li[data-k="${CSS.escape(t.key)}"]`, d)?.remove();
      } catch (ex) { failed.push(t); errors.push(`${t.part.name}: ${ex.message}`); }
    }
    const done = left.length - failed.length;
    left = failed; running = false; load(true);
    if (!failed.length) { d.remove(); toast(`Deleted ${done === 1 ? items[0].part.name : plural(done, 'part')}`); search.blur(); return; }
    err.textContent = errors.join(' '); err.hidden = false; ok.textContent = 'Try again'; ok.disabled = false;
  };
  (inp || $('[data-cancel]', d)).focus();
}

// ---------------------------------------------------------------- the right side
main.addEventListener('click', e => {
  const t = e.target, tile = t.closest('.tile'), key = tile?.dataset.key;
  const b = t.closest('button, a, input');
  if (t.matches('.tchk')) return pick(key, e);
  if (t.closest('.tmore')) return partMenu(key, t.closest('.tmore'));
  if (t.closest('a.tlink') && (e.ctrlKey || e.metaKey || e.shiftKey)) { e.preventDefault(); return pick(key, e); }
  if (!b) return;
  if (b.dataset.fold !== undefined) {
    const k = `clad.home.folded.${H.sel}`, set = new Set(local.get(k, []));
    set.has(b.dataset.fold) ? set.delete(b.dataset.fold) : set.add(b.dataset.fold);
    local.set(k, [...set]); render();
  } else if (b.dataset.filter) { H.filter = b.dataset.filter; render(); }
  else if (b.dataset.edit) { const p = current(); startEdit({ kind: b.dataset.edit, slug: p.slug, value: (b.dataset.edit === 'name' ? p.name : p.description) || '', was: (b.dataset.edit === 'name' ? p.name : p.description) || '' }); }
  else if (b.dataset.back !== undefined) back();
  else if (b.dataset.clearq !== undefined) clearSearch();
  else if (b.dataset.new !== undefined) window.CladAccount.openNewProject();
  else if (b.dataset.import !== undefined) $('#importfile').click();
  else if (b.dataset.bulk === 'clear') { H.picked.clear(); render(); }
  else if (b.dataset.bulk === 'delete') deleteDialog(picks());
  else if (b.dataset.bulk) download(picks(), b.dataset.bulk);
});
main.addEventListener('contextmenu', e => {
  const tile = e.target.closest('.tile'); if (!tile || e.target.closest('.hedit')) return;
  e.preventDefault();
  const kb = !e.clientX && !e.clientY;           // the context-menu key
  partMenu(tile.dataset.key, kb ? $('.tmore', tile) : { x: e.clientX, y: e.clientY });
});

// ---------------------------------------------------------------- keyboard: arrows move between results and tiles
const stops = () => $$('a.hsproj, a.tlink', main);
main.addEventListener('keydown', e => {
  const cur = e.target.closest?.('a.hsproj, a.tlink');
  if (!cur || !e.key.startsWith('Arrow') || e.ctrlKey || e.metaKey || e.altKey) return;
  e.preventDefault();
  const all = stops(), i = all.indexOf(cur), c = cur.getBoundingClientRect();
  let next;
  if (e.key === 'ArrowLeft') next = all[i - 1];
  else if (e.key === 'ArrowRight') next = all[i + 1];
  else {
    const down = e.key === 'ArrowDown';
    const rows = all.map(el => [el, el.getBoundingClientRect()]).filter(([, r]) => down ? r.top > c.top + 4 : r.top < c.top - 4);
    if (rows.length) {
      const top = (down ? Math.min : Math.max)(...rows.map(([, r]) => r.top));
      next = rows.filter(([, r]) => Math.abs(r.top - top) < 4).sort((a, b) => Math.abs(a[1].left - c.left) - Math.abs(b[1].left - c.left))[0][0];
    } else if (!down) { main.scrollTop = 0; if (H.q) next = search; }
  }
  if (!next) return;
  next.focus({ preventScroll: true }); next.scrollIntoView({ block: 'nearest' });
  const bar = $('.selbar', main) || null, chips = $('.hchips', main);      // the sticky bars must not cover the focus
  const r = next.getBoundingClientRect(), m = main.getBoundingClientRect();
  if (chips && r.top < m.top + chips.offsetHeight) main.scrollTop -= m.top + chips.offsetHeight - r.top + 4;
  if (bar && r.bottom > bar.getBoundingClientRect().top) main.scrollTop += r.bottom - bar.getBoundingClientRect().top + 4;
});

function clearSearch() { H.q = ''; search.value = ''; render(); search.focus(); }
search.addEventListener('input', () => { H.q = search.value; render(); });
search.addEventListener('keydown', e => {
  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); H.q ? clearSearch() : search.blur(); }
  else if (e.key === 'ArrowDown') { e.preventDefault(); (H.q ? stops()[0] : $('a.card.proj', list))?.focus(); }
  else if (e.key === 'Enter' && H.q) { e.preventDefault(); ($('a.tlink', main) || $('a.hsproj', main))?.click(); }
});
addEventListener('keydown', e => {
  if (home.hidden || e.defaultPrevented || $('.dlg-back') || e.ctrlKey || e.metaKey || e.altKey) return;
  const typing = e.target.closest?.('input:not([type=checkbox]), textarea, select, [contenteditable]');
  if (e.key === '/' && !typing) { e.preventDefault(); search.focus(); search.select(); }
  else if (e.key === 'Escape' && !typing) {
    if (menu) closeMenu(true);
    else if ($('.pmenu')) return;                      // deleteproject.js closes its own
    else if (H.picked.size) { H.picked.clear(); render(); }
    else if (H.q) clearSearch();
    else if (H.detail && narrow.matches) back();
  }
});

// ---------------------------------------------------------------- the Designer, one line
async function presence(pr) {
  const el = $('#presence'); if (!el) return;
  const A = window.CladAccount;
  H.pr = pr;
  if (!pr?.connected && A && !A.loaded) return;   // the account isn't known yet: don't say "not connected" before the check (login.js calls again)
  if (!pr?.connected && A?.user && Date.now() - H.mcpAt > 30000) {
    H.mcpAt = Date.now();
    try { H.mcp = (await api('/api/me/mcp')).apps.length; } catch { H.mcp = null; }
  }
  // one short line; the details are in the tooltip. The activity text only while it works (a listening Designer does not).
  const seen = pr?.last_seen != null ? ago(Date.now() / 1000 - (pr.seconds_ago ?? 0)) : null;
  let st = 'off', text = 'Designer not connected', more = 'Run “clad wait” in Claude Code here, or connect your Claude';
  let extra = ' · <a href="#/settings">connect your Claude</a>';
  if (pr?.connected) {
    st = 'on'; text = 'Designer connected'; more = pr.waiting ? 'Listening for messages' : 'Claude Code on this server';
    extra = pr.activity && !pr.waiting ? ` · ${esc(pr.activity)}` : '';
  } else if (H.mcp) { st = 'on'; text = 'Designer connected'; more = 'Through your Claude app'; extra = ''; }
  else if (seen) { st = 'idle'; text = 'Designer idle'; more = `Last seen ${seen}`; extra = ''; }
  el.className = `hstatus ${st}`;
  H.pose = st !== 'on' ? 'dead' : pr?.busy || (pr?.activity && !pr.waiting) ? 'work' : 'sun';
  drawRobot();
  patch(el, `<i></i><span>${text}${extra}</span>`);
  el.title = more;
}

// ---------------------------------------------------------------- in and out
function show() {
  H.detail = !!history.state?.cladHome;
  const used = local.get('clad.home.sel', null);
  if (used && used !== H.sel) { H.sel = used; H.filter = 'all'; }
  render();
  if (H.ps && lastView.startsWith('p:')) main.scrollTop = H.scroll;
  load(true);
}
function removeProject(slug) {
  if (!H.ps) return;
  H.ps = H.ps.filter(p => p.slug !== slug);
  H.seq++; H.busy = false; render(); load(true);
}
function remember() {          // the last project opened is the one selected here
  const [first] = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean);
  if (!first) return;
  closeMenu(); H.edit = null; H.picked.clear(); $('.dlg.hdel')?.parentElement.remove();
  if (!/^(login|signup|settings|library)/.test(first)) local.set('clad.home.sel', first);
}
addEventListener('hashchange', remember);
remember();
document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
narrow.addEventListener('change', () => render());

window.CladHome = { show, poll: () => load(), refresh: () => load(true), presence, again: () => presence(H.pr), removeProject };
