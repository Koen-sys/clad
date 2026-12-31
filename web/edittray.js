import { icon } from './icons.js';
import { ask } from './dialog.js';
// Edit tray: clicking one of your own comments (list row, pin, or a draft row in the Edits tray) opens it in a
// compact tray docked just above the Edits section. Text, images and the selections are editable: the selections are
// chips with a x to deselect, and while the tray is open ("Add to this edit") clicking geometry in the viewer (faces,
// edges, vertices, points, whole parts / instances incl. library components) adds the pick to this comment.
const $ = s => document.querySelector(s);
const A = () => window.CladApp;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const T = { id: null, c: null, text: '', images: [], sels: [], adding: true, busy: false };

const tray = document.createElement('section');
tray.id = 'edtray'; tray.hidden = true;
tray.innerHTML = `<div class="et-hd"><span class="num"></span><b class="et-t">Edit comment</b><span class="et-where mute"></span><span class="spacer"></span><button class="et-x" title="Close (Esc)" aria-label="Close">${icon('x')}</button></div>
  <div class="et-sel"></div>
  <div class="et-pickrow"><label class="et-pick" title="While on, clicking geometry in the 3D view adds it to this edit (click it again to remove). Shift-click adds several. Part mode (5) adds whole parts or components."><input type="checkbox" class="et-addmode" checked> Add to this edit</label><span class="et-pickhint mute"></span></div>
  <textarea class="et-text" rows="3" placeholder="Comment text"></textarea>
  <div class="et-imgs thumbs"></div><input type="file" class="et-file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden>
  <div class="et-note mute"></div>
  <div class="row et-acts"><button class="et-add" type="button" title="Attach images (or paste / drop them)">+ image</button><button class="et-del" type="button">Delete</button><span class="spacer"></span><button class="et-cancel" type="button" title="Esc">Cancel</button><button class="primary et-save" type="button" title="Ctrl+Enter">Save</button></div>`;
const edits = $('#edits');
(edits || $('#clist')).before(tray);       // edits.js runs first: the tray sits right above the Edits section (or below the list while that is hidden)
const q = s => tray.querySelector(s);
const ta = q('.et-text'), file = q('.et-file');

const cur = () => T.id != null ? A().S.comments.find(c => c.id === T.id) : null;
const sameImgs = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
// (the point only tells "point" picks apart: a click on a saved face again has to match it)
const selKey = s => JSON.stringify([s.kind, s.id ?? null, s.instance ?? null, s.kind === 'point' && s.point ? s.point.map(v => +(+v).toFixed(3)) : null, s.axis ?? null]);
const selsChanged = () => !!T.c && T.sels.map(selKey).join('|') !== (T.c.selections || []).map(selKey).join('|');
const dirty = () => !!T.c && (ta.value.trim() !== T.c.text.trim() || !sameImgs(T.images, T.c.images || []) || selsChanged());

function drawImgs() {
  const w = q('.et-imgs');
  w.innerHTML = A().thumbsHtml(T.images, true) + '';
  w.querySelectorAll('[data-rm]').forEach(b => b.onclick = () => { T.images.splice(+b.dataset.rm, 1); drawImgs(); });
  A().zoomable(w);
  q('.et-add').disabled = T.images.length >= 6;
}
function drawHead() {
  const c = T.c, a = A();
  q('.num').textContent = c.id;
  q('.et-t').textContent = c.status === 'draft' ? 'Edit draft' : 'Edit comment';
  q('.et-where').textContent = '';
  q('.et-sel').innerHTML = (T.sels.length ? T.sels.map((s, i) => `<span class="chip">${esc(s._txt || s.kind)}<b data-i="${i}" title="Deselect">${icon('x')}</b></span>`).join('') : '<span class="mute">whole part</span>')
    + (selsChanged() ? '' : '<span class="mute et-keep" title="Click geometry in the 3D view to add to this edit, or press x on a chip">kept as is</span>');
  q('.et-sel').querySelectorAll('b[data-i]').forEach(b => b.onclick = () => { T.sels.splice(+b.dataset.i, 1); drawHead(); a.repaint?.(); });
  q('.et-addmode').checked = T.adding;
  q('.et-pickhint').textContent = T.adding ? `Click the model to add (${{ face: 'Face', edge: 'Edge', vertex: 'Vertex', point: 'Point', part: 'Part' }[a.S.mode] || a.S.mode} mode)` : 'Picking is off: clicks select as usual';
  q('.et-note').textContent = c.status === 'draft' ? '' : 'Already sent: saving marks it (edited) and the Designer reads it again.';
  q('.et-note').hidden = c.status === 'draft';
  q('.et-del').hidden = c.status !== 'draft';
}
const discard = () => ask(`Discard the unsaved changes to comment #${T.id}?`, { ok: 'Discard', danger: true });
async function open(id) {
  const a = A(), find = () => a.S.comments.find(x => x.id === id && x.author === 'user' && ['open', 'draft'].includes(x.status));
  let c = find();
  if (!c) return false;
  if (T.id === id) { ta.focus(); return true; }
  if (T.id != null && dirty()) {
    if (!await discard() || !(c = find())) return false;      // (the comments may have been reloaded meanwhile)
  }
  T.id = id; T.c = c; T.images = [...(c.images || [])]; a.S.edit = id; T.adding = true;
  T.sels = (c.selections || []).map((s, i) => ({ ...s, _txt: (c.match !== 'lost' && a.selTexts(c)[i]) || c.description?.[i] || s.kind }));
  a.S.selection = [];
  ta.value = c.text; drawHead(); drawImgs();
  tray.hidden = false; tray.classList.remove('shut');
  if ($('#tab-comments').hidden) a.setTab('comments');
  a.S.focusComment = id;
  ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
  tray.scrollIntoView?.({ block: 'nearest' });
  a.repaint?.();
  return true;
}
function close() {
  const a = A(); T.id = null; T.c = null; T.images = []; T.sels = []; tray.hidden = true; ta.value = '';
  if (a) { a.S.edit = null; a.repaint?.(); }
}
async function save() {
  if (T.id == null || T.busy) return;
  const a = A(), text = ta.value.trim();
  if (!text) { a.toast('The comment needs some text', true); return; }
  if (!dirty()) { close(); return; }
  T.busy = true; q('.et-save').disabled = true;
  try {
    const body = { text };
    if (!sameImgs(T.images, T.c.images || [])) body.images = T.images;
    if (selsChanged()) {
      body.selections = T.sels.map(({ _txt, ...r }) => r);
      if (a.S.view === 'part' && a.S.versionId) body.version_id = a.S.versionId;
    }
    const sent = T.c.status === 'open';
    await a.api(`/api/comments/${T.id}`, { method: 'PATCH', body });
    close(); await a.loadComments(true); window.CladEdits?.refresh?.();
    a.toast(sent ? 'Saved. The Designer will read the edited comment again' : 'Saved', false);
  } catch (e) { a.toast('Could not save: ' + e.message, true); }
  T.busy = false; q('.et-save').disabled = false;
}
async function addFiles(files) {
  const a = A();
  for (const f of files) {
    const err = a.imgError(f, T.images.length); if (err) { a.toast(err, true); if (/At most/.test(err)) break; continue; }
    try { T.images.push(await a.fileToUrl(f)); } catch { a.toast('Could not read the image', true); }
  }
  drawImgs();
}
function sync() {          // after every comment refresh: the edited comment may be gone, sent, or changed by the Designer
  if (T.id == null) return;
  const c = cur();
  if (!c || !['open', 'draft'].includes(c.status)) {
    if (dirty()) A().toast(`Comment #${T.id} is gone from this view; the unsaved edit was discarded`, true);
    close(); return;
  }
  const was = T.c.status; T.c = c;
  if (was !== c.status) drawHead();
  else if (!selsChanged()) T.sels = (c.selections || []).map((s, i) => ({ ...s, _txt: T.sels[i]?._txt || (c.match !== 'lost' && A().selTexts(c)[i]) || c.description?.[i] || s.kind }));     // a draft that was just sent
}

q('.et-addmode').onchange = e => { T.adding = e.target.checked; drawHead(); };
// app.js calls this for a click on the 3D view while the tray is open; true = the click was used here
function pick(p) {
  if (T.id == null || !T.adding || !T.c) return false;
  const a = A(), asm = a.S.view === 'asm';
  if (!p) return true;
  const out = { ...a.selOut(p, asm, T.c.instance_id), _txt: a.describe(p) }, k = selKey(out), i = T.sels.findIndex(x => selKey(x) === k);
  if (i >= 0) T.sels.splice(i, 1); else T.sels.push(out);
  drawHead(); a.repaint?.();
  return true;
}
// lasso.js via app.js (contract 16): while adding, the lasso only adds; returns how many did not fit under the cap
const target = () => T.id != null && T.adding && !!T.c;
function add(picks, cap) {
  if (!target()) return 0;
  const a = A(), asm = a.S.view === 'asm', have = new Set(T.sels.map(selKey));
  let left = 0;
  for (const p of picks) {
    const out = { ...a.selOut(p, asm, T.c.instance_id), _txt: a.describe(p) }, k = selKey(out);
    if (have.has(k)) continue;
    if (T.sels.length >= cap) { left++; continue; }
    have.add(k); T.sels.push(out);
  }
  drawHead(); a.repaint?.();
  return left;
}
q('.et-save').onclick = save;
q('.et-cancel').onclick = close; q('.et-x').onclick = close;
q('.et-add').onclick = () => file.click();
file.onchange = () => { addFiles([...file.files]); file.value = ''; };
q('.et-del').onclick = async () => {
  const a = A(), id = T.id; if (id == null) return;
  try { await a.api(`/api/comments/${id}`, { method: 'DELETE' }); } catch (e) { a.toast('Could not delete: ' + e.message, true); return; }
  if (a.S.focusComment === id) a.S.focusComment = null;
  close(); await a.loadComments(true); window.CladEdits?.refresh?.();
};
ta.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); } });
ta.addEventListener('paste', e => { const im = [...(e.clipboardData?.files || [])].filter(f => f.type.startsWith('image/')); if (im.length) { e.preventDefault(); addFiles(im); } });
tray.addEventListener('dragover', e => { if ([...(e.dataTransfer?.types || [])].includes('Files')) e.preventDefault(); });
tray.addEventListener('drop', e => { const im = [...e.dataTransfer.files].filter(f => f.type.startsWith('image/')); if (im.length) { e.preventDefault(); e.stopPropagation(); addFiles(im); } });
// Esc cancels while the focus is in the tray or nowhere in particular (not while typing a reply or a new comment)
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape' || T.id == null || tray.hidden || $('#proj').hidden) return;
  const a = document.activeElement;
  if (tray.contains(a) || !a || a === document.body || !/INPUT|TEXTAREA|SELECT/.test(a.tagName)) { e.preventDefault(); e.stopImmediatePropagation(); close(); }
}, true);

const canLeave = async id => T.id == null || T.id === id || !dirty() || discard();
window.CladEditTray = { pick, target, add, sels: () => (T.id != null ? T.sels : null), canLeave, open, close, sync, addFiles, isOpen: () => T.id != null, id: () => T.id };
