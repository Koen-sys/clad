// Component library (contract 13): #/library (grid) and #/library/<slug> (viewer with picking + measuring, no comments).
// app.js calls CladLibrary.handleRoute() / partExtras() (small hooks). Standalone viewer built from the same pieces as the project
// viewer (nav.js, selection.js, mesh.json format).
import * as THREE from 'three';
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js';
import { Nav } from './nav.js';
import { Overlay, STYLE, lineMaterial, setLineResolution, segGeometry, screenDot } from './selection.js';
import { icon } from './icons.js';
import { addThreads, threadText } from './threads.js';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = (n, d = 2) => (+n).toFixed(d).replace(/\.?0+$/, '');
const ago = t => { const s = Date.now() / 1000 - t; return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)}m ago` : s < 86400 ? `${Math.floor(s / 3600)}h ago` : new Date(t * 1000).toLocaleDateString(); };
const dark = true;   // dark-only UI

async function api(path, opt = {}) {
  const form = opt.body instanceof FormData;
  const r = await fetch(path, { ...opt, headers: form ? {} : { 'Content-Type': 'application/json' },
    body: opt.body && !form && typeof opt.body !== 'string' ? JSON.stringify(opt.body) : opt.body });
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') && r.status !== 204 ? await r.json().catch(() => null) : null;
  if (!r.ok) { if (r.status === 401) window.CladAccount?.onUnauth(); throw new Error(typeof data?.detail === 'string' ? data.detail : r.statusText); }
  return data;
}
const toast = (m, err = true) => window.CladApp?.toast ? window.CladApp.toast(m, err) : alert(m);
const busy = m => window.CladApp?.busy?.(m);

const L = { q: '', folder: null, everywhere: false, items: [], folders: [], counts: null, sel: new Set(), selMode: false, dragFolder: null, seeding: false, slug: null, item: null, rev: null, mesh: null, picks: [], mode: 'face', measure: false, edges: true };
let root = null, viewer = null, active = false;

function ensureRoot() {
  if (root) return root;
  root = document.createElement('main'); root.id = 'lib'; root.hidden = true; document.body.appendChild(root);
  return root;
}
const isAdmin = () => !!window.CladAccount?.user?.is_admin;

// ------------------------------------------------------------------ route
function handleRoute() {
  const seg = location.hash.replace(/^#\/?/, '').split('?')[0].split('/').filter(Boolean);
  if (seg[0] !== 'library') { leave(); return false; }
  ensureRoot();
  for (const id of ['#home', '#proj', '#acct']) { const el = $(id); if (el) el.hidden = true; }
  root.hidden = false; active = true;
  $('#buildinfo').textContent = '';
  $('#crumb').innerHTML = seg[1] ? '/ <a href="#/library">Library</a> › <b id="libcrumb"></b>' : '/ <b>Library</b>';
  if (seg[1]) showDetail(decodeURIComponent(seg[1])); else showGrid();
  return true;
}
function leave() { if (root) root.hidden = true; active = false; }
addEventListener('hashchange', () => { if (!/^#\/?library(\/|$|\?)/.test(location.hash)) leave(); });

// ------------------------------------------------------------------ grid + folder tree (contract 15)
const store = { get: k => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } }, set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } } };
const collapsed = new Set(store.get('clad.lib.collapsed') || []);
const kidsOf = pid => L.folders.filter(f => (f.parent_id ?? null) === pid);
const folderById = id => L.folders.find(f => f.id === id);
function flatTree(pid = null, depth = 0, out = []) { for (const f of kidsOf(pid)) { out.push({ f, depth }); flatTree(f.id, depth + 1, out); } return out; }
function folderSelect(name, value, opts = {}) {
  const bad = new Set(opts.exclude || []);
  return `<select name="${name}"><option value="">Unsorted${opts.top ? ' (top level)' : ''}</option>${flatTree().filter(x => !bad.has(x.f.id)).map(({ f, depth }) =>
    `<option value="${f.id}"${f.id === value ? ' selected' : ''}>${'\u00a0\u00a0\u00a0'.repeat(depth)}${esc(f.name)}</option>`).join('')}</select>`;
}
const folderVal = v => v === '' || v == null ? null : +v;
async function loadFolders() {
  const d = await api('/api/library/folders');
  L.folders = d.folders; L.counts = { all: d.all, unsorted: d.unsorted, deleted: d.deleted };
  if (typeof L.folder === 'number' && !folderById(L.folder)) L.folder = null;
}
async function ensureFolders() { if (!L.folders.length || !L.counts) { try { await loadFolders(); } catch { /* ignore */ } } }
async function loadList() {
  const p = new URLSearchParams(); if (L.q) p.set('q', L.q);
  const scoped = L.folder != null && L.folder !== 'deleted' && !(L.q && L.everywhere);
  if (scoped) p.set('folder', String(L.folder));
  if (L.folder === 'deleted') p.set('deleted', '1');
  const d = await api('/api/library?' + p);
  L.items = d.items; L.seeding = d.seeding;
  const keep = new Set(L.items.map(i => i.slug)); for (const s of [...L.sel]) if (!keep.has(s)) L.sel.delete(s);
}
const folderLeaf = p => (p || '').split(' / ').pop();
// "removed in 12 min": deleted components are purged for good 30 minutes after deletion (unless a project still uses them)
function purgeText(it) {
  if (it.purge_in_s == null) return '';
  if (it.purge_in_s <= 0) return 'removal pending (kept while a project uses it)';
  const m = Math.ceil(it.purge_in_s / 60);
  return `removed in ${m} min`;
}
function cardHtml(it) {
  const del = L.folder === 'deleted', specs = it.specs.slice(0, 3).map(s => `<span>${esc(s.key)} ${esc(s.value)}${s.unit ? ' ' + esc(s.unit) : ''}</span>`).join('');
  const on = L.sel.has(it.slug);
  return `<a class="card libcard${on ? ' picked' : ''}" ${del ? '' : `href="#/library/${esc(it.slug)}"`} data-slug="${esc(it.slug)}" draggable="${it.can_edit && !del}">
    <div class="lth">${it.thumbnail ? `<img src="${esc(it.thumbnail)}" alt="" loading="lazy" draggable="false">` : `<i>${icon('box')}</i>`}
      <input type="checkbox" class="lchk" data-chk title="Select" aria-label="Select ${esc(it.name)}"${on ? ' checked' : ''}>
      ${it.can_edit || del ? `<button type="button" class="lmore" data-more title="More" aria-label="More">${icon('more')}</button>` : ''}</div>
    <div class="lbd"><b title="${esc(it.name)}">${esc(it.name)}</b>
      <div class="lmeta">${it.folder_path ? `<span class="badge lib-cat" title="${esc(it.folder_path)}">${esc(folderLeaf(it.folder_path))}</span>` : ''}${it.generic ? '<span class="badge" title="Approximate generic model">generic</span>' : '<span class="badge ok" title="Exact manufacturer model">exact</span>'}${it.solids > 1 ? `<span class="badge">${it.solids} solids</span>` : ''}</div>
      <div class="lsize mute">${it.size ? it.size.map(v => fmt(v, 1)).join(' × ') + ' mm' : ''}</div>
      <div class="lspecs mute">${specs}</div>${del ? `<div class="lpurge mute">${purgeText(it)}</div>` : ''}</div></a>`;
}
async function showGrid() {
  const r = root;
  if (!$('#libgrid', r) || r.dataset.view !== 'grid') {
    r.dataset.view = 'grid';
    r.innerHTML = `<div class="libwrap"><div class="libbar"><h1>Component library</h1><span class="grow"></span>
      <input id="libq" type="search" placeholder="Search name, tags, specs…" value="${esc(L.q)}">
      <label class="chk libev" id="libevw" hidden title="Search all folders, not just the selected one"><input type="checkbox" id="libev"${L.everywhere ? ' checked' : ''}> Search everywhere</label>
      <button id="libexport">Export</button>
      <button id="libimport">Import</button><input type="file" id="libfile" accept=".cladlib" hidden>
      <button id="libselbtn" title="Select several components">Select</button>
      <button id="libreseed" class="hide-unless-admin" hidden title="Add the starter components that are missing">Re-seed starter set</button>
      <button id="libadd" class="primary">+ Add component</button></div>
      <div class="mute libsub">Read-only components (motors, bearings, screws, rails …) you can place in a project or reference from part code with <code>library("slug")</code>. The Designer can search and measure them, never edit them.</div>
      <div class="libmain"><aside class="libtree"><div class="treehead"><b>Folders</b><button id="newfolder" title="New folder (inside the selected one)">+ Folder</button></div><div id="libtree" class="treebody"></div></aside>
        <section class="libright"><div class="libcrumbs" id="libcrumbs"></div><div class="libbulk" id="libbulk" hidden></div><div id="libgrid" class="cards libcards"></div></section></div></div>`;
    $('#libq', r).oninput = e => { L.q = e.target.value; clearTimeout(showGrid.t); showGrid.t = setTimeout(refreshGrid, 180); };
    $('#libev', r).onchange = e => { L.everywhere = e.target.checked; refreshGrid(); };
    $('#libadd', r).onclick = () => addDialog();
    $('#libexport', r).onclick = () => download('');
    $('#libimport', r).onclick = () => $('#libfile', r).click();
    $('#libfile', r).onchange = e => { const f = e.target.files[0]; e.target.value = ''; if (f) importLibrary(f); };
    $('#libselbtn', r).onclick = () => { L.selMode = !L.selMode; if (!L.selMode) L.sel.clear(); renderChrome(); };
    $('#newfolder', r).onclick = () => folderDialog(null, typeof L.folder === 'number' ? L.folder : null);
    $('#libreseed', r).onclick = async () => { try { const d = await api('/api/library/reseed', { method: 'POST' }); toast(d.missing.length ? `Seeding ${d.missing.length} component(s)…` : 'The starter set is complete', false); setTimeout(refreshGrid, 4000); } catch (e) { toast(e.message); } };
    bindTree(); bindGrid();
  }
  await refreshGrid();
}
async function refreshGrid() {
  const r = root; if (r.dataset.view !== 'grid') return;
  try { await Promise.all([loadFolders(), loadList()]); } catch (e) { $('#libgrid', r).innerHTML = `<p class="mute">${esc(e.message)}</p>`; return; }
  $('#libreseed', r).hidden = !isAdmin();
  renderChrome();
  if (L.seeding) { clearTimeout(refreshGrid.t); refreshGrid.t = setTimeout(() => { if (active && root.dataset.view === 'grid') refreshGrid(); }, 4000); }
}
function renderChrome() {
  const r = root; if (!r || r.dataset.view !== 'grid') return;
  renderTree(); renderCrumbs();
  $('#libgrid', r).innerHTML = L.items.length ? L.items.map(cardHtml).join('')
    : `<p class="mute">${L.seeding ? 'Building the starter set… this takes a minute.' : L.q ? 'No components match.' : 'This folder is empty.'}</p>`;
  $('#libgrid', r).classList.toggle('selecting', L.selMode || L.sel.size > 0);
  $('#libselbtn', r).classList.toggle('on', L.selMode);
  $('#libevw', r).hidden = !(L.folder != null && L.folder !== 'deleted');
  renderBulk();
}
function renderCrumbs() {
  const parts = [`<a href="#/library" data-crumb="all">All components</a>`];
  if (L.folder === 'none') parts.push('<b>Unsorted</b>');
  else if (L.folder === 'deleted') parts.push('<b>Deleted</b>');
  else if (typeof L.folder === 'number') {
    const chain = []; for (let f = folderById(L.folder); f; f = f.parent_id != null ? folderById(f.parent_id) : null) chain.unshift(f);
    chain.forEach((f, i) => parts.push(i === chain.length - 1 ? `<b>${esc(f.name)}</b>` : `<a href="#/library" data-crumb="${f.id}">${esc(f.name)}</a>`));
  } else parts[0] = '<b>All components</b>';
  const scoped = L.q && L.folder != null && L.folder !== 'deleted' ? (L.everywhere ? ' · searching everywhere' : ' · searching in this folder') : '';
  $('#libcrumbs', root).innerHTML = parts.join(' <span class="mute">›</span> ') + `<span class="mute libcount">${L.items.length} component${L.items.length === 1 ? '' : 's'}${scoped}</span>`;
}
function renderBulk() {
  const bar = $('#libbulk', root), n = L.sel.size;
  bar.hidden = !(n || L.selMode);
  if (bar.hidden) return;
  const del = L.folder === 'deleted';
  bar.innerHTML = `<b>${n} selected</b><button data-bulk="all">Select all (${L.items.length})</button>` + (n ? (del
    ? `<button data-bulk="restore">Restore ${n}</button><button class="danger" data-bulk="purge">Delete ${n} permanently</button>`
    : `<button data-bulk="move">Move ${n} to…</button><button data-bulk="export">Export ${n}</button><button class="danger" data-bulk="delete">Delete ${n}</button>`) + '<button data-bulk="clear">Clear</button>' : '<span class="mute">Click components to select them, or drag them onto a folder.</span>');
}

function renderTree() {
  const row = (key, label, count, depth, f) => {
    const kids = f ? kidsOf(f.id) : [], open = !collapsed.has(f?.id);
    return `<div class="trow${String(L.folder ?? 'all') === String(key) ? ' on' : ''}" data-f="${key}" style="padding-left:${6 + depth * 14}px"${f && f.can_edit ? ' draggable="true"' : ''}>
      <span class="tcar${kids.length ? '' : ' none'}" data-car>${kids.length ? icon(open ? 'down' : 'right') : ''}</span><span class="tname" title="${esc(f ? f.path : label)}">${esc(label)}</span><span class="tcnt">${count}</span>
      ${f ? `<button type="button" class="tmore" data-more title="Folder menu" aria-label="Folder menu">${icon('more')}</button>` : ''}</div>`;
  };
  const walk = (pid, depth) => kidsOf(pid).map(f => row(f.id, f.name, f.total, depth, f) + (collapsed.has(f.id) ? '' : walk(f.id, depth + 1))).join('');
  $('#libtree', root).innerHTML = row('all', 'All components', L.counts.all, 0) + walk(null, 1) + row('none', 'Unsorted', L.counts.unsorted, 0)
    + (isAdmin() ? row('deleted', 'Deleted', L.counts.deleted, 0) : '');
}
function selectFolder(key) {
  L.folder = key === 'all' ? null : key === 'none' || key === 'deleted' ? key : +key;
  if (typeof L.folder === 'number') for (let f = folderById(L.folder); f && f.parent_id != null; f = folderById(f.parent_id)) collapsed.delete(f.parent_id);
  L.sel.clear(); L.selMode = false; refreshGrid();
}

// export / import as a .cladlib file (contract 51). The browser streams the download to disk itself.
function download(query) {
  const a = document.createElement('a'); a.href = '/api/library/export' + query; a.download = ''; document.body.appendChild(a); a.click(); a.remove();
}
// all of them selected: the plain address, so a large selection does not become a very long one
function exportItems(slugs) { download(slugs.length === L.counts?.all ? '' : `?items=${slugs.map(encodeURIComponent).join(',')}`); }
let importing = false;
async function importLibrary(file) {
  if (importing) return;
  importing = true; busy(`Uploading ${file.name}… 0%`);
  try {
    const d = await window.CladApp.xhrPost('/api/library/import', file, (pct, _l, _t, done) => busy(done ? `Importing ${file.name}…` : `Uploading ${file.name}… ${pct}%`));
    toast(`Imported ${d.imported}, updated ${d.updated}, skipped ${d.skipped}`, false);
  } catch (e) { if (e.status === 401) window.CladAccount?.onUnauth(); toast('Import failed: ' + e.message); }
  finally { importing = false; busy(false); }
  if (active && root.dataset.view === 'grid') await refreshGrid();
}
// files dropped on a library page (app.js owns the page-wide drop)
function dropFiles(files) {
  const f = [...files].find(x => /\.cladlib$/i.test(x.name));
  if (f) importLibrary(f); else toast('Only .cladlib files can be imported here');
}

// small popup menu next to a button
let openMenu = null;
function closeMenu() { openMenu?.remove(); openMenu = null; }
function popMenu(anchor, entries) {
  closeMenu();
  const m = document.createElement('div'); m.className = 'libmenu';
  m.innerHTML = entries.map((e, i) => e.sep ? '<hr>' : `<button type="button" data-i="${i}" class="${e.danger ? 'danger' : ''}">${esc(e.label)}</button>`).join('');
  document.body.appendChild(m); openMenu = m;
  const a = anchor.getBoundingClientRect(), w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(4, Math.min(innerWidth - w - 4, a.right - w)) + 'px';
  m.style.top = (a.bottom + h + 8 > innerHeight ? Math.max(4, a.top - h - 4) : a.bottom + 4) + 'px';
  m.onclick = ev => { const b = ev.target.closest('button[data-i]'); if (!b) return; closeMenu(); entries[+b.dataset.i].fn(); };
  setTimeout(() => addEventListener('mousedown', function off(ev) { if (!m.contains(ev.target)) { closeMenu(); removeEventListener('mousedown', off); } if (!openMenu) removeEventListener('mousedown', off); }), 0);
}
addEventListener('keydown', e => { if (e.key === 'Escape') closeMenu(); });

async function runAction(fn, okMsg) {
  try { const d = await fn(); if (d?.denied?.length) toast(`Not allowed for ${d.denied.length}: only the creator or an admin can change a component.`); else if (okMsg) toast(okMsg, false); }
  catch (e) { toast(e.message); }
  await refreshGrid();
}
function folderMenu(btn, f) {
  popMenu(btn, [{ label: 'New subfolder…', fn: () => folderDialog(null, f.id) }, { label: 'Export folder', fn: () => download(`?folder=${f.id}`) },
    ...(f.can_edit ? [{ label: 'Rename…', fn: () => folderDialog(f) }, { sep: true }, { label: 'Delete folder…', danger: true, fn: () => deleteFolderDialog(f) }] : [])]);
}
function cardMenu(btn, it) {
  if (L.folder === 'deleted') return popMenu(btn, [{ label: 'Restore', fn: () => restore([it.slug]) }, { sep: true }, { label: 'Delete permanently…', danger: true, fn: () => purge([it.slug]) }]);
  popMenu(btn, [{ label: 'Move to folder…', fn: () => moveDialog([it.slug]) }, { sep: true }, { label: 'Delete…', danger: true, fn: () => deleteItems([it.slug]) }]);
}
function nameOf(slugs) { return slugs.length === 1 ? (L.items.find(i => i.slug === slugs[0])?.name || slugs[0]) : `${slugs.length} components`; }

function modal(html, onClose) {
  const d = dialog(html), close = d.close; let done = false;
  d.close = v => { if (done) return; done = true; close(); onClose?.(v); };
  d.el.parentElement.addEventListener('mousedown', e => { if (e.target === d.el.parentElement) d.close(null); });
  return d;
}
function confirmDlg(title, body, ok, danger) {
  return new Promise(res => {
    const d = modal(`<h2>${esc(title)}</h2><div class="libconfirm">${body}</div><div class="row"><span class="grow"></span><button type="button" data-no>Cancel</button><button type="button" class="${danger ? 'danger' : 'primary'}" data-ok>${esc(ok)}</button></div>`, v => res(!!v));
    $('[data-no]', d.el).onclick = () => d.close(false); $('[data-ok]', d.el).onclick = () => d.close(true); $('[data-ok]', d.el).focus();
  });
}
async function deleteItems(slugs) {
  const ok = await confirmDlg(`Delete ${nameOf(slugs)}?`, `<p>${slugs.length === 1 ? 'It disappears' : 'They disappear'} from the library. <b>Projects that use ${slugs.length === 1 ? 'it' : 'them'} keep working</b>, and an admin can restore ${slugs.length === 1 ? 'it' : 'them'} from the Deleted view within 30 minutes, after which ${slugs.length === 1 ? 'it is' : 'they are'} removed for good (unless a project uses ${slugs.length === 1 ? 'it' : 'them'}).</p>`, `Delete ${slugs.length > 1 ? slugs.length : ''}`.trim(), true);
  if (ok) await runAction(() => api('/api/library/bulk-delete', { method: 'POST', body: { slugs } }), `Deleted ${nameOf(slugs)}`);
}
async function restore(slugs) { await runAction(async () => { for (const s of slugs) await api(`/api/library/${s}/restore`, { method: 'POST' }); }, `Restored ${nameOf(slugs)}`); }
async function purge(slugs) {
  const ok = await confirmDlg(`Delete ${nameOf(slugs)} permanently?`, '<p>This removes the component and all its revisions for good (deleted components are removed automatically after 30 minutes anyway). It is refused while a project still uses it, and then tells you which one.</p>', 'Delete permanently', true);
  if (!ok) return;
  try {
    const d = await api('/api/library/bulk-delete', { method: 'POST', body: { slugs, permanent: true } });
    if (d.blocked.length) await confirmDlg('Still in use', `<p>${d.done.length ? `${d.done.length} deleted. ` : ''}These could not be deleted permanently:</p><ul>${d.blocked.map(b => `<li><b>${esc(b.name)}</b>: ${esc(b.reason)}</li>`).join('')}</ul><p class="mute">Remove the component from those projects first.</p>`, 'OK', false);
    else toast(`Deleted ${d.done.length} permanently`, false);
  } catch (e) { toast(e.message); }
  await refreshGrid();
}
function moveDialog(slugs) {
  const cur = typeof L.folder === 'number' ? L.folder : null;
  const d = modal(`<h2>Move ${esc(nameOf(slugs))}</h2><form class="libform"><label>To folder${folderSelect('folder_id', cur)}</label>
    <div class="row"><span class="grow"></span><button type="button" data-no>Cancel</button><button class="primary">Move</button></div></form>`);
  $('[data-no]', d.el).onclick = () => d.close();
  $('form', d.el).onsubmit = async e => { e.preventDefault(); const fid = folderVal(e.target.folder_id.value); d.close(); await moveTo(slugs, fid); };
}
async function moveTo(slugs, fid) {
  const f = fid == null ? null : folderById(fid);
  await runAction(() => api('/api/library/move', { method: 'POST', body: { slugs, folder_id: fid } }), `Moved ${nameOf(slugs)} to ${f ? f.name : 'Unsorted'}`);
}
function folderDialog(f, parentId = null) {
  const d = modal(`<h2>${f ? 'Rename folder' : 'New folder'}</h2><form class="libform"><label>Name<input name="name" maxlength="60" required value="${esc(f?.name || '')}"></label>
    ${f ? '' : `<label>Inside${folderSelect('parent_id', parentId, { top: true })}</label>`}<div class="acct-err" data-err hidden></div>
    <div class="row"><span class="grow"></span><button type="button" data-no>Cancel</button><button class="primary">${f ? 'Rename' : 'Create'}</button></div></form>`);
  $('[data-no]', d.el).onclick = () => d.close(); $('input', d.el).focus(); $('input', d.el).select();
  $('form', d.el).onsubmit = async e => {
    e.preventDefault();
    try {
      if (f) await api(`/api/library/folders/${f.id}`, { method: 'PATCH', body: { name: e.target.name.value } });
      else { const nf = await api('/api/library/folders', { method: 'POST', body: { name: e.target.name.value, parent_id: folderVal(e.target.parent_id.value) } }); if (nf.parent_id != null) collapsed.delete(nf.parent_id); L.folder = nf.id; }
      store.set('clad.lib.collapsed', [...collapsed]); d.close(); await refreshGrid();
    } catch (ex) { const er = $('[data-err]', d.el); er.textContent = ex.message; er.hidden = false; }
  };
}
function deleteFolderDialog(f) {
  const par = f.parent_id != null ? folderById(f.parent_id) : null;
  const d = modal(`<h2>Delete folder “${esc(f.name)}”?</h2><form class="libform"><p>Components are never deleted with a folder. What should happen to its contents (${f.total} component${f.total === 1 ? '' : 's'}, subfolders)?</p>
    <label class="chk"><input type="radio" name="to" value="parent" checked> Move them to ${par ? '“' + esc(par.name) + '”' : 'the top level'}</label>
    <label class="chk"><input type="radio" name="to" value="unsorted"> Move the components to Unsorted (subfolders go to the top level)</label>
    <div class="row"><span class="grow"></span><button type="button" data-no>Cancel</button><button class="danger">Delete folder</button></div></form>`);
  $('[data-no]', d.el).onclick = () => d.close();
  $('form', d.el).onsubmit = async e => {
    e.preventDefault(); const to = e.target.to.value; d.close();
    if (L.folder === f.id) L.folder = f.parent_id ?? null;
    await runAction(() => api(`/api/library/folders/${f.id}?contents=${to}`, { method: 'DELETE' }), `Deleted folder ${f.name}`);
  };
}

function bindTree() {
  const tree = $('#libtree', root);
  tree.addEventListener('click', e => {
    const rowEl = e.target.closest('.trow'); if (!rowEl) return;
    const key = rowEl.dataset.f, f = /^\d+$/.test(key) ? folderById(+key) : null;
    if (e.target.closest('[data-more]') && f) return folderMenu(e.target.closest('[data-more]'), f);
    if (e.target.closest('[data-car]') && f && kidsOf(f.id).length) { collapsed.has(f.id) ? collapsed.delete(f.id) : collapsed.add(f.id); store.set('clad.lib.collapsed', [...collapsed]); return renderTree(); }
    selectFolder(key);
  });
  tree.addEventListener('contextmenu', e => { const rowEl = e.target.closest('.trow'); const f = rowEl && /^\d+$/.test(rowEl.dataset.f) ? folderById(+rowEl.dataset.f) : null; if (f) { e.preventDefault(); folderMenu(rowEl.querySelector('[data-more]'), f); } });
  // drag: folders (nest) and components (move)
  const kind = e => { const t = [...(e.dataTransfer?.types || [])]; return t.includes('application/x-clad-items') ? 'items' : t.includes('application/x-clad-folder') ? 'folder' : null; };
  tree.addEventListener('dragstart', e => {
    const rowEl = e.target.closest?.('.trow'); if (!rowEl || !/^\d+$/.test(rowEl.dataset.f)) return;
    e.dataTransfer.setData('application/x-clad-folder', rowEl.dataset.f); e.dataTransfer.effectAllowed = 'move'; L.dragFolder = +rowEl.dataset.f;
  });
  tree.addEventListener('dragend', () => { L.dragFolder = null; $$('.trow.dropover', tree).forEach(x => x.classList.remove('dropover')); });
  const target = e => { const rowEl = e.target.closest('.trow'); return rowEl && kind(e) ? rowEl : null; };
  tree.addEventListener('dragover', e => {
    const rowEl = target(e); $$('.trow.dropover', tree).forEach(x => x !== rowEl && x.classList.remove('dropover'));
    if (!rowEl) return; const k = kind(e), key = rowEl.dataset.f;
    const ok = k === 'items' ? key !== 'all' && key !== 'deleted' : (key !== 'none' && key !== 'deleted' && String(L.dragFolder) !== key);
    if (!ok) return; e.preventDefault(); e.stopPropagation(); e.dataTransfer.dropEffect = 'move'; rowEl.classList.add('dropover');
  });
  tree.addEventListener('dragleave', e => { if (!tree.contains(e.relatedTarget)) $$('.trow.dropover', tree).forEach(x => x.classList.remove('dropover')); });
  tree.addEventListener('drop', async e => {
    const rowEl = target(e); if (!rowEl) return; e.preventDefault(); e.stopPropagation(); rowEl.classList.remove('dropover');
    const key = rowEl.dataset.f, fid = /^\d+$/.test(key) ? +key : null;
    if (kind(e) === 'items') { const slugs = JSON.parse(e.dataTransfer.getData('application/x-clad-items') || '[]'); if (slugs.length) await moveTo(slugs, fid); }
    else {
      const id = +e.dataTransfer.getData('application/x-clad-folder'); if (!id || id === fid) return;
      if (fid != null) collapsed.delete(fid);
      await runAction(() => api(`/api/library/folders/${id}`, { method: 'PATCH', body: { parent_id: fid } }), `Moved folder to ${fid == null ? 'the top level' : folderById(fid).name}`);
    }
  });
}
function bindGrid() {
  const grid = $('#libgrid', root);
  const toggle = slug => { L.sel.has(slug) ? L.sel.delete(slug) : L.sel.add(slug); renderChrome(); };
  grid.addEventListener('click', e => {
    const card = e.target.closest('.libcard'); if (!card) return; const slug = card.dataset.slug, it = L.items.find(i => i.slug === slug);
    if (e.target.closest('[data-more]')) { e.preventDefault(); return cardMenu(e.target.closest('[data-more]'), it); }
    if (e.target.closest('[data-chk]')) { e.preventDefault(); toggle(slug); return; }
    if (L.selMode || L.sel.size || L.folder === 'deleted') { e.preventDefault(); toggle(slug); }
  });
  grid.addEventListener('dragstart', e => {
    const card = e.target.closest?.('.libcard'); if (!card) return; const slug = card.dataset.slug;
    const mine = L.items.filter(i => L.sel.has(i.slug) && i.can_edit).map(i => i.slug);
    const slugs = L.sel.has(slug) && mine.length ? mine : [slug];
    e.dataTransfer.setData('application/x-clad-items', JSON.stringify(slugs)); e.dataTransfer.effectAllowed = 'move';
    const g = document.createElement('div'); g.className = 'libghost'; g.textContent = slugs.length === 1 ? nameOf(slugs) : `${slugs.length} components`; document.body.appendChild(g);
    e.dataTransfer.setDragImage(g, 10, 10); setTimeout(() => g.remove(), 0);
  });
  $('#libbulk', root).addEventListener('click', e => {
    const b = e.target.closest('[data-bulk]'); if (!b) return; const slugs = [...L.sel];
    ({ all: () => { L.items.forEach(i => L.sel.add(i.slug)); renderChrome(); }, clear: () => { L.sel.clear(); renderChrome(); },
       move: () => moveDialog(slugs), export: () => exportItems(slugs), delete: () => deleteItems(slugs), restore: () => restore(slugs), purge: () => purge(slugs) })[b.dataset.bulk]();
  });
  $('.libcrumbs', root).addEventListener('click', e => { const a = e.target.closest('[data-crumb]'); if (a) { e.preventDefault(); selectFolder(a.dataset.crumb); } });
}

// ------------------------------------------------------------------ dialogs
function dialog(html) {
  const back = document.createElement('div'); back.className = 'dlg-back';
  back.innerHTML = `<div class="dlg libdlg">${html}</div>`; document.body.appendChild(back);
  const close = () => back.remove();
  back.addEventListener('mousedown', e => { if (e.target === back) close(); });
  return { el: $('.dlg', back), close };
}
const specRow = (s = {}) => `<div class="specrow"><input data-k="key" placeholder="key (shaft_d)" value="${esc(s.key || '')}"><input data-k="value" placeholder="value" value="${esc(s.value || '')}"><input data-k="unit" placeholder="unit" value="${esc(s.unit || '')}" size="4"><button type="button" class="ib" data-rm title="Remove">&times;</button></div>`;
function readSpecs(el) { return $$('.specrow', el).map(r => Object.fromEntries($$('input', r).map(i => [i.dataset.k, i.value.trim()]))).filter(s => s.key && s.value); }
function bindSpecs(el, specs) {
  const box = $('.specs', el); box.innerHTML = specs.map(specRow).join('');
  box.onclick = e => { if (e.target.dataset.rm !== undefined) e.target.closest('.specrow').remove(); };
  $('[data-addspec]', el).onclick = () => box.insertAdjacentHTML('beforeend', specRow());
}

function metaFields(it) {
  return `<label>Name<input name="name" required maxlength="80" value="${esc(it?.name || '')}"></label>
    <label>Folder${folderSelect('folder_id', it ? it.folder_id : (typeof L.folder === 'number' ? L.folder : null))}</label>
    <label>Description<textarea name="description" rows="2">${esc(it?.description || '')}</textarea></label>
    <label>Tags (comma separated)<input name="tags" value="${esc((it?.tags || []).join(', '))}"></label>
    <div class="lbl">Key specs</div><div class="specs"></div><button type="button" data-addspec>+ Spec</button>
    <label class="chk"><input type="checkbox" name="generic"${it ? (it.generic ? ' checked' : '') : ' checked'}> Approximate generic model (not an exact manufacturer model)</label>`;
}

async function addDialog() {
  await ensureFolders();
  const d = dialog(`<h2>Add component</h2><form id="addform" class="libform">
    <div class="dropzone" id="adrop"><div id="afname">Drop a STEP file here or <button type="button" id="apick">choose a file</button></div>
      <input type="file" id="afile" accept=".step,.stp,.STEP,.STP" hidden></div>
    ${metaFields(null)}
    <div class="acct-err" id="aerr" hidden></div>
    <div class="row"><span class="grow"></span><button type="button" id="acancel">Cancel</button><button class="primary" id="asave">Add to library</button></div></form>`);
  const el = d.el; let file = null; bindSpecs(el, []);
  const setFile = f => { if (!f) return; file = f; $('#afname', el).textContent = f.name + ` (${fmt(f.size / 1024, 0)} kB)`;
    const n = $('[name=name]', el); if (!n.value) n.value = f.name.replace(/\.(step|stp)$/i, '').replace(/[_]+/g, ' '); };
  $('#apick', el).onclick = () => $('#afile', el).click(); $('#afile', el).onchange = e => setFile(e.target.files[0]);
  const dz = $('#adrop', el);
  dz.ondragover = e => { e.preventDefault(); dz.classList.add('over'); }; dz.ondragleave = () => dz.classList.remove('over');
  dz.ondrop = e => { e.preventDefault(); e.stopPropagation(); dz.classList.remove('over'); setFile(e.dataTransfer.files[0]); };
  $('#acancel', el).onclick = d.close;
  $('#addform', el).onsubmit = async e => {
    e.preventDefault(); const err = $('#aerr', el); err.hidden = true;
    if (!file) { err.textContent = 'Choose a STEP file first.'; err.hidden = false; return; }
    const f = e.target, fd = new FormData();
    fd.append('file', file); fd.append('name', f.name.value); fd.append('folder_id', f.folder_id.value); fd.append('description', f.description.value);
    fd.append('tags', f.tags.value); fd.append('specs', JSON.stringify(readSpecs(el))); fd.append('generic', f.generic.checked ? 'true' : 'false');
    $('#asave', el).disabled = true; busy('Reading and building the STEP file…');
    try { const it = await api('/api/library', { method: 'POST', body: fd }); d.close(); busy(''); location.hash = `#/library/${it.slug}`; }
    catch (ex) { busy(''); err.textContent = ex.message; err.hidden = false; $('#asave', el).disabled = false; }
  };
}

async function editDialog(it) {
  await ensureFolders();
  const d = dialog(`<h2>Edit ${esc(it.name)}</h2><form class="libform" id="editform">${metaFields(it)}
    <div class="mute">Name, folder, tags and specs change without a new revision. To change the geometry use <b>Replace STEP</b>.</div>
    <div class="acct-err" id="eerr" hidden></div>
    <div class="row"><span class="grow"></span><button type="button" id="ecancel">Cancel</button><button class="primary">Save</button></div></form>`);
  bindSpecs(d.el, it.specs); $('#ecancel', d.el).onclick = d.close;
  $('#editform', d.el).onsubmit = async e => {
    e.preventDefault(); const f = e.target;
    try {
      await api(`/api/library/${it.slug}`, { method: 'PATCH', body: { name: f.name.value, folder_id: folderVal(f.folder_id.value), description: f.description.value,
        tags: f.tags.value, specs: readSpecs(d.el), generic: f.generic.checked } });
      d.close(); showDetail(it.slug, true);
    } catch (ex) { const err = $('#eerr', d.el); err.textContent = ex.message; err.hidden = false; }
  };
}

function replaceDialog(it) {
  const d = dialog(`<h2>Replace STEP</h2><p class="mute">Creates revision ${it.rev + 1} of ${esc(it.name)}. Older revisions stay; projects keep the revision they use until you update them.</p>
    <form id="repform" class="libform"><input type="file" name="file" accept=".step,.stp,.STEP,.STP" required>
    <label>Note<input name="note" maxlength="200" placeholder="What changed?"></label><div class="acct-err" id="rerr" hidden></div>
    <div class="row"><span class="grow"></span><button type="button" id="rcancel">Cancel</button><button class="primary">Upload</button></div></form>`);
  $('#rcancel', d.el).onclick = d.close;
  $('#repform', d.el).onsubmit = async e => {
    e.preventDefault(); const f = e.target, fd = new FormData(); fd.append('file', f.file.files[0]); fd.append('note', f.note.value);
    busy('Building the new revision…');
    try { await api(`/api/library/${it.slug}/revisions`, { method: 'POST', body: fd }); busy(''); d.close(); showDetail(it.slug, true); }
    catch (ex) { busy(''); const err = $('#rerr', d.el); err.textContent = ex.message; err.hidden = false; }
  };
}

async function addToProjectDialog(it) {
  let projects = []; try { projects = await api('/api/projects?light=1'); } catch { /* ignore */ }
  const d = dialog(`<h2>Add ${esc(it.name)} to a project</h2><form id="atpform" class="libform">
    <label>Project<select name="project" required>${projects.map(p => `<option value="${esc(p.slug)}">${esc(p.name)}</option>`).join('')}</select></label>
    <label>Revision<select name="rev">${it.revisions.map(r => `<option value="${r.rev}">${r.rev}${r.rev === it.rev ? ' (latest)' : ''}</option>`).join('')}</select></label>
    <div class="xyz"><label>X<input name="x" type="number" step="any" placeholder="auto"></label><label>Y<input name="y" type="number" step="any" placeholder="auto"></label>
      <label>Z<input name="z" type="number" step="any" placeholder="auto"></label></div>
    <div class="xyz"><label>Rot X<input name="rx" type="number" step="any" value="0"></label><label>Rot Y<input name="ry" type="number" step="any" value="0"></label>
      <label>Rot Z<input name="rz" type="number" step="any" value="0"></label></div>
    <div class="mute">It becomes a read-only part (badge “library”) with an assembly instance. Empty position = next to the assembly.</div>
    <div class="acct-err" id="perr" hidden></div>
    <div class="row"><span class="grow"></span><button type="button" id="pcancel">Cancel</button><button class="primary"${projects.length ? '' : ' disabled'}>Add</button></div></form>`);
  $('#pcancel', d.el).onclick = d.close;
  $('#atpform', d.el).onsubmit = async e => {
    e.preventDefault(); const f = e.target, n = k => f[k].value === '' ? null : +f[k].value;
    const at = [n('x'), n('y'), n('z')], body = { slug: it.slug, rev: +f.rev.value, rot: [n('rx') ?? 0, n('ry') ?? 0, n('rz') ?? 0] };
    if (at.some(v => v != null)) body.at = at.map(v => v ?? 0);
    try { await api(`/api/projects/${f.project.value}/library`, { method: 'POST', body }); d.close(); location.hash = `#/${f.project.value}`; }
    catch (ex) { const err = $('#perr', d.el); err.textContent = ex.message; err.hidden = false; }
  };
}

// ------------------------------------------------------------------ detail
async function showDetail(slug, force) {
  const r = root;
  if (L.slug !== slug || force || r.dataset.view !== 'detail') {
    try { L.item = await api(`/api/library/${slug}`); } catch (e) { r.dataset.view = ''; r.innerHTML = `<div class="libwrap"><p class="mute">${esc(e.message)} <a href="#/library">Back to the library</a></p></div>`; return; }
    L.slug = slug; L.rev = L.item.rev;
    buildDetailDom();
    await loadRevision(L.rev);
  }
  const c = $('#libcrumb'); if (c) c.textContent = L.item.name;
}
function buildDetailDom() {
  const it = L.item, r = root;
  r.dataset.view = 'detail';
  r.innerHTML = `<div class="libdetail">
    <div class="libview"><div class="libvbar" id="libtools">
      <div class="seg" id="lmodes"><button data-mode="face" class="on">Face</button><button data-mode="edge">Edge</button><button data-mode="vertex">Vertex</button></div>
      <div class="seg"><button id="lmeas" title="Measure: pick two entities for distance and angle (M)">Measure</button><button id="ledges" class="on">Edges</button></div>
      <div class="seg"><button data-view="iso">Iso</button><button data-view="top">Top</button><button data-view="front">Front</button><button data-view="right">Right</button><button data-view="fit">Fit</button></div></div>
      <div id="libvp"><canvas id="libc"></canvas><div class="libtip" id="libtip" hidden></div><div class="libmeas" id="libmeas" hidden></div>
        <div class="mute libhint">Click picks · Measure: click two entities · middle-drag rotates · wheel zooms · no comments here</div></div></div>
    <aside class="libside">
      <section><div class="row"><h2 class="grow">${esc(it.name)}</h2></div>
        <div class="lmeta"><span class="badge lib-cat" title="Folder">${esc(it.folder_path || 'Unsorted')}</span>${it.generic ? '<span class="badge" title="Approximate generic model">generic</span>' : '<span class="badge ok">exact model</span>'}${it.solids > 1 ? `<span class="badge">${it.solids} solids</span>` : ''}<span class="mute">revision ${it.rev} · by ${esc(it.creator || 'unknown')}</span></div>
        ${it.description ? `<p>${esc(it.description)}</p>` : ''}
        ${it.tags.length ? `<div class="tags">${it.tags.map(t => `<span class="chip">${esc(t)}</span>`).join('')}</div>` : ''}
        <div class="libacts"><button class="primary" id="latp">Add to project…</button><a class="btnlink" id="ldl" href="/api/library/${esc(it.slug)}/step?rev=${it.rev}" download>Download STEP</a>
          ${it.can_edit ? '<button id="ledit">Edit</button><button id="lrep">Replace STEP</button><button id="ldel">Delete</button>' : ''}</div></section>
      <section><h3>Specs</h3>${it.specs.length || it.size ? `<div class="kv">${it.size ? `<span>size</span><span>${it.size.map(v => fmt(v)).join(' × ')} mm</span>` : ''}${it.revision?.volume_mm3 ? `<span>volume</span><span>${fmt(it.revision.volume_mm3 / 1000)} cm³</span>` : ''}${it.specs.map(s => `<span>${esc(s.key)}</span><span>${esc(s.value)}${s.unit ? ' ' + esc(s.unit) : ''}</span>`).join('')}</div>` : '<span class="mute">None</span>'}</section>
      <section><h3>Revisions</h3><ol class="revs">${it.revisions.map(v => `<li data-rev="${v.rev}" class="${v.rev === L.rev ? 'on' : ''}"><b>r${v.rev}</b> <span class="mute">${ago(v.created)} · ${esc(v.creator || 'starter set')}${v.note ? ' · ' + esc(v.note) : ''}</span></li>`).join('')}</ol></section>
      <section><h3>Used in</h3>${it.used_in.length ? `<ul class="usedin">${it.used_in.map(u => `<li><a href="#/${esc(u.project)}">${esc(u.name)}</a> <span class="mute">${u.parts.map(p => `${esc(p.part)} (${p.kind === 'library' ? 'placed' : 'library() in code'}${p.rev ? ' r' + p.rev : ''})`).join(', ')}</span></li>`).join('')}</ul>` : '<span class="mute">Not used in your projects yet</span>'}</section>
    </aside></div>`;
  $('#latp').onclick = () => addToProjectDialog(it);
  if (it.can_edit) {
    $('#ledit').onclick = () => editDialog(it); $('#lrep').onclick = () => replaceDialog(it);
    $('#ldel').onclick = async () => { if (!await confirmDlg(`Delete ${it.name}?`, '<p>It disappears from the library. <b>Projects that use it keep working</b>, and an admin can restore it from the Deleted view within 30 minutes, after which it is removed for good (unless a project uses it).</p>', 'Delete', true)) return;
      try { await api(`/api/library/${it.slug}`, { method: 'DELETE' }); location.hash = '#/library'; } catch (e) { toast(e.message); } };
  }
  $$('.revs li').forEach(li => li.onclick = () => { loadRevision(+li.dataset.rev); $$('.revs li').forEach(x => x.classList.toggle('on', x === li)); $('#ldl').href = `/api/library/${it.slug}/step?rev=${li.dataset.rev}`; });
  initViewer();
}
async function loadRevision(rev) {
  L.rev = rev; clearPicks();
  const mesh = await api(`/api/library/${L.item.slug}/mesh?rev=${rev}`);
  L.mesh = mesh; viewer.setMesh(mesh);
  $('#libhint')?.remove();
  if (!L.item.thumbnail && rev === L.item.rev) maybeThumb();
}
function maybeThumb() { /* thumbnails are rendered server-side after every build */ }

// ------------------------------------------------------------------ viewer
function initViewer() {
  if (viewer) viewer.dispose();
  const canvas = $('#libc'), vp = $('#libvp');
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(Math.min(2, devicePixelRatio));
  const scene = new THREE.Scene(); scene.background = new THREE.Color(dark ? 0x0b0d10 : 0xeef0f3);
  THREE.Object3D.DEFAULT_UP.set(0, 0, 1);
  const camera = new THREE.PerspectiveCamera(35, 1, 0.1, 100000); camera.up.set(0, 0, 1);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8a847d, 1.6));
  const key = new THREE.DirectionalLight(0xffffff, 1.6); camera.add(key); key.position.set(1, 2, 3); scene.add(camera);
  const world = new THREE.Group(), markers = new THREE.Group(), meas = new THREE.Group(); scene.add(world, markers, meas);
  const overlay = new Overlay(markers, () => []);
  const V = { renderer, scene, camera, world, overlay, meas, mesh: null, geo: null, faceOfTri: null, hover: null, bbox: new THREE.Box3(), diag: 100, raf: 0, stop: false };
  const controls = new Nav(camera, canvas, vp, { active: () => active && root.dataset.view === 'detail', surfacePoint: () => null, pivotPoint: ev => { const h = rayHit(ev); return h ? h.point : null; },
    leftBusy: () => false, selectedFace: () => null, toast: (m, e) => toast(m, e !== false) });
  V.controls = controls;
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  function setNdc(ev) { const r = canvas.getBoundingClientRect(); ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1); return r; }
  function rayHit(ev) { if (!V.geo) return null; setNdc(ev); ray.setFromCamera(ndc, camera); return ray.intersectObject(V.world.children[0], false)[0] || null; }
  function toScreen(p, rect) { const v = new THREE.Vector3(...p).project(camera); return [(v.x + 1) / 2 * rect.width, (1 - v.y) / 2 * rect.height, v.z]; }
  function visible(p) {
    const P = new THREE.Vector3(...p), dir = P.clone().sub(camera.position), dist = dir.length();
    const rc = new THREE.Raycaster(camera.position, dir.normalize(), 0, dist); const h = rc.intersectObject(V.world.children[0], false)[0];
    return !h || h.distance > dist - V.diag * 0.004 - dist * 0.003;
  }
  V.pick = ev => {
    if (!V.mesh) return null;
    const rect = setNdc(ev), mx = ev.clientX - rect.left, my = ev.clientY - rect.top;
    if (L.mode === 'face') { const h = rayHit(ev); return h ? { kind: 'face', id: V.faceOfTri[h.faceIndex], point: h.point.toArray().map(v => +v.toFixed(4)) } : null; }
    let best = null, bd = L.mode === 'edge' ? 9 : 12;
    if (L.mode === 'edge') for (const e of V.mesh.edges) for (const p of e.points) { const [x, y, z] = toScreen(p, rect); if (z > 1) continue; const d = Math.hypot(x - mx, y - my); if (d < bd && visible(p)) { bd = d; best = { kind: 'edge', id: e.id, point: null }; } }
    else for (const v of V.mesh.vertices) { const [x, y, z] = toScreen(v.pos, rect); if (z > 1) continue; const d = Math.hypot(x - mx, y - my); if (d < bd && visible(v.pos)) { bd = d; best = { kind: 'vertex', id: v.id }; } }
    return best;
  };
  V.setMesh = mesh => {
    for (const o of [...world.children]) { world.remove(o); o.geometry?.dispose(); }
    overlay.clear(); clearMeas();
    const pos = new Float32Array(mesh.positions), idx = new Uint32Array(mesh.indices);
    const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.BufferAttribute(pos, 3)); geo.setIndex(new THREE.BufferAttribute(idx, 1)); geo.computeVertexNormals();
    const m = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color: 0xcfc8bf, metalness: 0.05, roughness: 0.65, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
    addThreads(geo, m.material, mesh);
    world.add(m);
    V.faceOfTri = new Int32Array(idx.length / 3); mesh.faceRanges.forEach(([s, c], f) => { for (let t = s; t < s + c; t++) V.faceOfTri[t] = f; });
    const seg = []; for (const e of mesh.edges) for (let i = 0; i < e.points.length - 1; i++) seg.push(...e.points[i], ...e.points[i + 1]);
    V.edgeLines = new LineSegments2(segGeometry(new Float32Array(seg)), lineMaterial(dark ? 0x0b0d10 : 0x2b303a, 1)); V.edgeLines.raycast = () => {}; V.edgeLines.visible = L.edges; world.add(V.edgeLines);
    geo.computeBoundingBox(); V.bbox.copy(geo.boundingBox); V.diag = V.bbox.getSize(new THREE.Vector3()).length() || 100;
    V.geo = geo; V.mesh = mesh; controls.setBounds(V.bbox.getCenter(new THREE.Vector3()), V.diag); controls.setView('iso', { animate: false });
    resize();
  };
  function paint() {
    overlay.clear(); const t = V.geo && { geo: V.geo, mesh: V.mesh };
    if (!t) return;
    if (V.hover && !L.picks.some(p => p.kind === V.hover.kind && p.id === V.hover.id)) overlay.draw(V.hover, t, STYLE.hover, null);
    L.picks.forEach(p => overlay.draw(p, t, STYLE.sel, null));
  }
  V.paint = paint;
  let tag = null;          // dimension label of a centre distance
  function clearMeas() { tag?.el.remove(); tag = null; for (const o of [...meas.children]) { meas.remove(o); o.geometry?.dispose(); o.material?.dispose(); } }
  V.clearMeas = clearMeas;
  V.drawMeasure = (a, b, text) => {
    clearMeas();
    for (const p of [a, b]) meas.add(screenDot(p, 0xf4a27c));
    const ln = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(...a), new THREE.Vector3(...b)]), new THREE.LineBasicMaterial({ color: 0xf4a27c, depthTest: false, transparent: true })); ln.renderOrder = 11; meas.add(ln);
    if (!text) return;
    const el = document.createElement('div'); el.className = 'dl3'; el.style.pointerEvents = 'none'; el.textContent = text; vp.appendChild(el);
    tag = { el, pos: a.map((v, k) => (v + b[k]) / 2) };
  };
  function resize() { const w = vp.clientWidth, h = vp.clientHeight; if (!w || !h) return; renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix(); setLineResolution(w, h); }
  const ro = new ResizeObserver(resize); ro.observe(vp);
  const loop = () => { if (V.stop) return; V.raf = requestAnimationFrame(loop); if (!active || root.hidden) return; controls.update(); renderer.render(scene, camera); if (tag) placeTag(); };
  function placeTag() { const [x, y, z] = toScreen(tag.pos, canvas.getBoundingClientRect()); tag.el.style.display = z > 1 ? 'none' : ''; tag.el.style.left = x + 'px'; tag.el.style.top = y + 'px'; }
  loop();
  canvas.addEventListener('pointermove', ev => {
    if (ev.buttons) { $('#libtip').hidden = true; return; }
    const p = V.pick(ev); const tip = $('#libtip');
    V.hover = p; paint();
    if (p) { tip.hidden = false; tip.textContent = describe(p); const r = canvas.getBoundingClientRect(); tip.style.left = ev.clientX - r.left + 14 + 'px'; tip.style.top = ev.clientY - r.top + 14 + 'px'; } else tip.hidden = true;
  });
  canvas.addEventListener('pointerleave', () => { V.hover = null; $('#libtip').hidden = true; paint(); });
  let down = null;
  canvas.addEventListener('pointerdown', ev => { down = ev.button === 0 ? [ev.clientX, ev.clientY] : null; });
  canvas.addEventListener('pointerup', ev => { if (!down || Math.hypot(ev.clientX - down[0], ev.clientY - down[1]) > 4 || ev.button !== 0) return; down = null; onPick(V.pick(ev)); });
  V.dispose = () => { V.stop = true; cancelAnimationFrame(V.raf); ro.disconnect(); renderer.dispose(); };
  viewer = V;
  // toolbar
  $$('#lmodes button').forEach(b => b.onclick = () => { L.mode = b.dataset.mode; $$('#lmodes button').forEach(x => x.classList.toggle('on', x === b)); V.hover = null; paint(); });
  $('#lmeas').onclick = () => setMeasure(!L.measure);
  $('#ledges').onclick = e => { L.edges = !L.edges; e.target.classList.toggle('on', L.edges); if (V.edgeLines) V.edgeLines.visible = L.edges; };
  $$('[data-view]', $('#libtools')).forEach(b => b.onclick = () => { controls.setBounds(V.bbox.getCenter(new THREE.Vector3()), V.diag); b.dataset.view === 'fit' ? controls.fit(true) : controls.setView(b.dataset.view, { animate: true }); });
  setMeasure(L.measure);
}
addEventListener('keydown', e => {
  if (!active || !viewer || /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) || e.ctrlKey || e.metaKey || e.altKey) return;
  const k = e.key.toLowerCase();
  if (k === 'm') $('#lmeas')?.click(); else if (k === 'escape') clearPicks(); else if (k === 'e') $('#lmodes [data-mode=edge]')?.click(); else if (k === 'v') $('#lmodes [data-mode=vertex]')?.click();
});
function setMeasure(on) { L.measure = on; $('#lmeas')?.classList.toggle('on', on); const c = $('#libc'); if (c) c.style.cursor = on ? 'crosshair' : ''; if (!on) clearPicks(); }
// Measure turns off (and clears) on a click on anything but the model: empty viewport or elsewhere in the page.
// Kept: the measure button, the readout panel, and orbit/pan drags.
{
  let md = null;
  document.addEventListener('pointerdown', ev => { md = L.measure && ev.button === 0 ? [ev.clientX, ev.clientY, ev.target] : null; }, true);
  document.addEventListener('pointerup', ev => {
    if (!md || !L.measure) { md = null; return; }
    const [x, y, tg] = md; md = null;
    if (ev.button !== 0 || Math.hypot(ev.clientX - x, ev.clientY - y) > 4) return;
    if (tg.closest?.('#lmeas, #libmeas')) return;
    if (tg.id === 'libc' && viewer && viewer.pick(ev)) return;
    setMeasure(false);
  }, true);
}
function clearPicks() { L.picks = []; viewer?.clearMeas(); viewer?.paint(); const m = $('#libmeas'); if (m) m.hidden = true; }
const pname = p => `${p.kind} #${p.id}`;
function describe(p) {
  const M = L.mesh; if (!M) return pname(p);
  if (p.kind === 'face') { const f = M.faces[p.id]; return `face #${p.id} · ${f.type.toLowerCase()} · ${fmt(f.area, 1)} mm²${f.radius != null ? ' · r ' + fmt(f.radius) : ''}${threadText(f)}`; }
  if (p.kind === 'edge') { const e = M.edges[p.id]; return `edge #${p.id} · ${e.type.toLowerCase()} · ${fmt(e.length)} mm${e.radius != null ? ' · r ' + fmt(e.radius) : ''}`; }
  return `vertex #${p.id}`;
}
function props(p) {
  const M = L.mesh, out = [];
  if (p.kind === 'face') { const f = M.faces[p.id]; if (f.thread) out.push(['Thread', f.thread.label]); out.push(['Type', f.type.toLowerCase()], ['Area', fmt(f.area, 2) + ' mm²']); if (f.radius != null) out.push(['Radius', fmt(f.radius) + ' mm'], ['Diameter', fmt(2 * f.radius) + ' mm']); if (f.normal && f.type === 'PLANE') out.push(['Normal', f.normal.map(v => fmt(v, 3)).join(', ')]); out.push(['Centre', f.center.map(v => fmt(v)).join(', ')]); }
  else if (p.kind === 'edge') { const e = M.edges[p.id]; out.push(['Type', e.type.toLowerCase()], ['Length', fmt(e.length) + ' mm']); if (e.radius != null) out.push(['Radius', fmt(e.radius) + ' mm'], ['Diameter', fmt(2 * e.radius) + ' mm']); if (e.center) out.push(['Centre', e.center.map(v => fmt(v)).join(', ')]); }
  else out.push(['Position', M.vertices[p.id].pos.map(v => fmt(v)).join(', ')]);
  return out;
}
const kvHtml = rows => `<div class="kv">${rows.map(([k, v]) => `<span>${esc(k)}</span><span>${esc(v)}</span>`).join('')}</div>`;
function showMeas(title, html) { const el = $('#libmeas'); el.hidden = false; el.innerHTML = `<b>${esc(title)}</b>${html}`; }
async function onPick(p) {
  if (!p) { if (!L.measure) clearPicks(); return; }
  if (!L.measure) { L.picks = [p]; viewer.clearMeas(); viewer.paint(); return showMeas(pname(p), kvHtml(props(p))); }
  if (L.picks.length >= 2) { L.picks = []; viewer.clearMeas(); }
  if (L.picks.length === 1 && L.picks[0].kind === p.kind && L.picks[0].id === p.id) return;
  L.picks.push(p); viewer.paint();
  if (L.picks.length === 1) return showMeas(pname(p), kvHtml(props(p)) + '<div class="mute" style="margin-top:6px">Click a second entity to measure</div>');
  const [a, b] = L.picks, picks = L.picks; showMeas('Measuring…', '');
  try {
    const sel = q => ({ kind: q.kind, id: q.id });
    const r = await api(`/api/library/${L.item.slug}/measure?rev=${L.rev}`, { method: 'POST', body: { a: sel(a), b: sel(b) } });
    if (L.picks !== picks) return;
    const cc = r.center_distance != null, delta = cc ? r.center_delta : r.delta;          // two holes: centre to centre
    viewer.drawMeasure(cc ? r.center_a : r.point_a, cc ? r.center_b : r.point_b, cc ? fmt(r.center_distance) + ' mm' : '');
    const rows = [[cc ? 'Center distance' : 'Distance', fmt(cc ? r.center_distance : r.distance, 2) + ' mm'], ['ΔX', fmt(delta[0])], ['ΔY', fmt(delta[1])], ['ΔZ', fmt(delta[2])]];
    if (cc) rows.push(['Closest distance', fmt(r.distance, 2) + ' mm']);
    if (cc && r.axis_angle_deg >= 0.1) rows.push(['Angle', fmt(r.axis_angle_deg, 1) + '°']);
    if (r.angle_deg != null) rows.push(['Angle', fmt(r.angle_deg, 1) + '°'], ['Parallel', r.parallel ? 'yes' : 'no']);
    showMeas(`${pname(a)} ↔ ${pname(b)}`, kvHtml(rows));
  } catch (e) { showMeas('Measure failed', `<div class="mute">${esc(e.message)}</div>`); }
}

// ------------------------------------------------------------------ hooks for app.js and the menus
function partExtras(part, project) {
  const tb = $('#tolibbtn');
  if (tb) { tb.hidden = !part || part.kind === 'library' || !!part.library; tb.onclick = () => saveToLibraryDialog(part, project); }
  let el = $('#libpart');
  const host = $('#stats'); if (!host) return;
  if (!part?.library) { el?.remove(); return; }
  if (!el) { el = document.createElement('div'); el.id = 'libpart'; host.parentElement.insertBefore(el, host); }
  const l = part.library;
  el.innerHTML = `<div class="libnote"><b>Library part</b> (read-only): ${l.slug ? `<a href="#/library/${esc(l.slug)}">${esc(l.name)}</a>` : 'component removed'}, revision ${l.rev}${l.deleted ? ' · removed from the library' : ''}
    ${l.outdated ? `<div><button id="libupd" class="primary">Update to revision ${l.latest_rev}</button></div>` : ''}</div>`;
  const b = $('#libupd', el);
  if (b) b.onclick = async () => { b.disabled = true; try { await api(`/api/projects/${project.slug}/parts/${part.slug}/library/update`, { method: 'POST' }); toast('Updated', false); location.reload(); } catch (e) { toast(e.message); b.disabled = false; } };
}

async function saveToLibraryDialog(part, project) {
  await ensureFolders();
  const d = dialog(`<h2>Save to library</h2><p class="mute">Saves the current version of this part as a new component in the library. Later changes to the part do not change the component.</p>
    <form class="libform" id="tlform"><label>Name<input name="name" required maxlength="80" value="${esc(part.name)}"></label>
    <label>Folder${folderSelect('folder_id', typeof L.folder === 'number' ? L.folder : null)}</label>
    <label>Description<textarea name="description" rows="2"></textarea></label>
    <div class="acct-err" id="tlerr" hidden></div><div class="mute" id="tlok" hidden></div>
    <div class="row"><span class="grow"></span><button type="button" id="tlcancel">Cancel</button><button class="primary" id="tlsave">Save to library</button></div></form>`);
  const el = d.el; $('#tlcancel', el).onclick = d.close;
  $('#tlform', el).onsubmit = async e => {
    e.preventDefault(); const f = e.target, err = $('#tlerr', el), save = $('#tlsave', el); err.hidden = true;
    save.disabled = true; save.textContent = 'Saving…'; busy('Saving to the library…');
    try {
      const it = await api(`/api/projects/${project.slug}/parts/${part.slug}/to-library`, { method: 'POST',
        body: { name: f.name.value, folder_id: folderVal(f.folder_id.value), description: f.description.value } });
      busy(''); d.close();
      toast(`Saved to the library as "${it.name}"`, false);
      const t = document.getElementById('toast');
      if (t) { t.append(' '); const a = document.createElement('a'); a.href = `#/library/${it.slug}`; a.textContent = 'Open component'; a.onclick = () => { t.hidden = true; }; t.append(a); }
    } catch (ex) { busy(''); err.textContent = ex.message; err.hidden = false; save.disabled = false; save.textContent = 'Save to library'; }
  };
}

window.CladLibrary = { handleRoute, partExtras, dropFiles, get active() { return active; } };
if (/^#\/?library/.test(location.hash)) setTimeout(() => dispatchEvent(new HashChangeEvent('hashchange')), 0);
