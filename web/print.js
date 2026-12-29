// Print window (contract 23): two steps. "What is it made of?" (printer, nozzle, material of everything, exceptions per part),
// then the print beds in 3D with the time, the filament, the quality choices and the download. Nothing can be downloaded before
// the materials were confirmed here. Opens at print.html#/<project>[/<part>], or /~<instance ids> for components selected in the assembly.
import * as THREE from 'three';
import { Nav } from './nav.js';
import { icon } from './icons.js';

// ---------------------------------------------------------------- helpers
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
let toastT;
function toast(msg, err = true) {
  const t = $('#toast'); t.textContent = msg; t.className = err ? '' : 'ok'; t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, err ? 8000 : 3500);
}
async function api(path, opt = {}) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, cache: 'no-store', ...opt,
    body: opt.body && typeof opt.body !== 'string' ? JSON.stringify(opt.body) : opt.body });
  if (r.status === 401) { $('#login-ov').hidden = false; throw new Error('login required'); }
  const data = (r.headers.get('content-type') || '').includes('json') && r.status !== 204 ? await r.json() : null;
  if (!r.ok) {
    const e = new Error(r.status === 403 ? 'You are not allowed to change this project (read only).'
      : typeof data?.detail === 'string' ? data.detail : r.statusText);
    e.status = r.status; throw e;
  }
  return data;
}
const store = {
  get: (k, s = localStorage) => { try { return JSON.parse(s.getItem(k)); } catch { return null; } },
  set: (k, v, s = localStorage) => { try { v == null ? s.removeItem(k) : s.setItem(k, JSON.stringify(v)); } catch {} },
};
function duration(s) {
  if (s == null) return '–';
  const m = Math.max(1, Math.round(s / 60)), h = Math.floor(m / 60);
  return h ? `${h} h ${m % 60} min` : `${m} min`;
}
const num = (v, d = 0) => v == null ? '–' : (+v).toFixed(d);
const grams = g => g == null ? '–' : `${num(g, g < 10 ? 1 : 0)} g`;
const short = printer => String(printer || '').replace(/^Bambu Lab /, '');
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const sizeText = s => (s || []).map(v => +(+v).toFixed(1)).join(' × ') + ' mm';

// ---------------------------------------------------------------- state
const [slug = '', tail = ''] = location.hash.replace(/^#\/?/, '').split('/').map(decodeURIComponent);
const picked = tail.startsWith('~') ? tail.slice(1).split(',') : null;      // selected components (~ never starts a slug)
const onePart = picked ? '' : tail;
const P = `/api/projects/${encodeURIComponent(slug)}`;
const JOB_KEY = `clad-print-job:${slug}/${tail}`;       // per window: a reload stays on the result
const QTY_KEY = `${JOB_KEY}:qty`;                       // a selection's quantities are not saved with the parts
const RUNNING = ['queued', 'slicing'];
const ONE = picked ? `?inst=${encodeURIComponent(picked.join())}`
  : onePart ? `?part=${encodeURIComponent(onePart)}` : '';          // the single part keeps its own quantity
const S = {
  oneBed: true, differed: false,
  status: null, rows: [], materials: null, matKey: '', printer: '', nozzle: '0.4', main: '', open: false, sending: false,
  job: null, jobSig: '', plate: 0, sel: null, reviewed: null,
};

function step(name) {
  if (document.body.dataset.step === name) return;
  document.body.dataset.step = name;
  if (name === 'ask') $('#ask h1').focus({ preventScroll: true });
}

// ================================================================ step 1: what is it made of?
const rowsFrom = setup => {
  const rows = setup.parts.map(p => {
    const locked = p.why_excluded === 'no shape yet';               // nothing was built: it cannot be switched on
    return { ...p, locked, qty: p.qty ?? 1, include: !locked && (onePart ? true : !!p.include), own: '', isNew: false };
  });
  const saved = rows.filter(r => r.include && r.material);
  const count = new Map();
  for (const r of saved) count.set(r.material, (count.get(r.material) || 0) + (r.qty || 1));
  S.main = [...count].sort((a, b) => b[1] - a[1])[0]?.[0] || '';
  S.differed = !!picked && count.size > 1;
  for (const r of rows) {
    if (picked) continue;                               // one bed, one material: no exceptions per part
    if (r.material && r.material !== S.main) r.own = r.material;
    r.isNew = !!S.main && !r.material && r.include;
  }
  S.open = !onePart && (rows.some(r => r.include && (r.own || r.isNew)) || !rows.some(r => r.include));   // nothing picked: show why
  return rows;
};
const chosen = () => S.rows.filter(r => r.include && r.qty > 0);
const materialOf = r => r.own || S.main;
const known = id => !!S.materials?.some(m => m.id === id);
const printerInfo = () => S.status?.printers?.find(p => p.model === S.printer);

async function loadSetup() {
  const setup = await api(`${P}/prints/setup${ONE}`);
  S.rows = rowsFrom(setup);
  const qty = picked && store.get(QTY_KEY, sessionStorage);
  if (qty) for (const r of S.rows) if (!r.locked && qty[r.part] != null) { r.include = qty[r.part] > 0; r.qty = qty[r.part] || r.qty; }
}
async function loadMaterials() {
  const key = S.printer && `${S.printer}|${S.nozzle}`;
  if (key === S.matKey && S.materials) return;
  S.matKey = key; S.materials = null;
  paintAsk();
  if (!key) return;
  try {
    const list = await api(`/api/print-materials?printer=${encodeURIComponent(S.printer)}&nozzle=${encodeURIComponent(S.nozzle)}`);
    if (key !== S.matKey) return;
    S.materials = list;
  } catch (e) { if (key === S.matKey) { S.matKey = ''; toast('The materials could not be read: ' + e.message); } }
  paintAsk();
}

function materialOptions(value, first) {
  const list = S.materials || [], printed = new Set((S.status?.materials || []).filter(m => m.printed).map(m => m.key));
  const opt = m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`;
  const before = list.filter(m => printed.has(m.id)), types = new Map();
  for (const m of list) if (!printed.has(m.id)) { if (!types.has(m.type)) types.set(m.type, []); types.get(m.type).push(m); }
  return `<option value="">${esc(first)}</option>`
    + (value && !known(value) ? `<option value="${esc(value)}">${esc(value)}${S.materials ? ' (not for this printer)' : ''}</option>` : '')
    + (before.length ? `<optgroup label="Printed before">${before.map(opt).join('')}</optgroup>` : '')
    + [...types].map(([t, ms]) => `<optgroup label="${esc(t)}">${ms.map(opt).join('')}</optgroup>`).join('');
}
function setSelect(el, value, first) {
  el.innerHTML = materialOptions(value, first); el.value = value;
  el.disabled = !S.materials;
}

const qtyHtml = r => `<div class="qty"><button type="button" data-d="-1" aria-label="One less">−</button>
  <input type="number" min="0" max="99" step="1" value="${r.qty}" aria-label="Quantity of ${esc(r.name)}">
  <button type="button" data-d="1" aria-label="One more">+</button></div>`;
function rowHtml(r) {
  const info = [r.size && sizeText(r.size), r.locked && picked ? 'no shape yet, so it cannot be printed' : r.why_excluded].filter(Boolean).join(' · ');
  return `<div class="mrow${picked ? ' nomat' : ''}${r.include && r.qty > 0 ? '' : ' off'}" data-part="${esc(r.part)}">
    <input type="checkbox" class="inc" aria-label="Print ${esc(r.name)}" title="Print this part"${r.include ? ' checked' : ''}${r.locked ? ' disabled' : ''}>
    <div class="mn">${esc(r.name)}${r.isNew ? ' <span class="tag" title="Added since last time">new</span>' : ''}<small>${esc(info)}</small></div>
    ${picked ? '' : `<select class="${r.own ? 'own' : ''}" aria-label="Material of ${esc(r.name)}"></select>`}
    ${qtyHtml(r)}</div>`;
}
function paintParts() {
  const box = $('#parts'), more = $('#more'), single = $('#single');
  single.hidden = !onePart || !S.rows.length;
  more.hidden = !!(onePart || picked);
  if (picked) {                                         // the selected parts and how many of each
    box.hidden = false;
    box.innerHTML = S.rows.map(rowHtml).join('');
    return;
  }
  if (onePart) {
    box.hidden = true;
    if (S.rows[0]?.locked) { single.innerHTML = '<span class="mute">This part has not been built yet, so it cannot be printed.</span>'; return; }
    const r = S.rows[0];
    if (r) single.innerHTML = `<div class="mrow-single" data-part="${esc(r.part)}">${qtyHtml(r)}</div><span>× ${esc(r.name)}${r.size ? ` <span class="mute">${esc(sizeText(r.size))}</span>` : ''}</span>`;
    return;
  }
  const differ = chosen().filter(r => r.own && r.own !== S.main).length;
  more.innerHTML = `<span class="chev">${icon(S.open ? 'down' : 'right')}</span>Some parts use another material<small>${differ ? `${differ} differ` : ''}</small>`;
  more.setAttribute('aria-expanded', S.open);
  box.hidden = !S.open;
  if (!S.open) return;
  const normal = S.rows.filter(r => !r.why_excluded), bought = S.rows.filter(r => r.why_excluded);
  const groups = new Map();
  for (const r of normal) { const g = r.group || ''; if (!groups.has(g)) groups.set(g, []); groups.get(g).push(r); }
  const named = [...groups].sort(([a], [b]) => !a ? 1 : !b ? -1 : a.localeCompare(b, undefined, { sensitivity: 'base' }));
  const keepOpen = $('#parts details')?.open ?? !S.rows.some(r => r.include);
  const on = bought.filter(r => r.include && r.qty > 0).length;
  box.innerHTML = named.map(([g, rows]) => (named.length > 1 || g ? `<h3>${esc(g || 'Other')}</h3>` : '') + rows.map(rowHtml).join('')).join('')
    + (bought.length ? `<details${keepOpen ? ' open' : ''}><summary>${on ? `Left out by default (bought parts, springs): ${on} of ${bought.length} will be printed`
      : `${plural(bought.length, 'part')} not printed (bought parts, springs)`}</summary>${bought.map(rowHtml).join('')}</details>` : '');
  for (const el of box.querySelectorAll('.mrow')) {
    const r = S.rows.find(x => x.part === el.dataset.part);
    setSelect(el.querySelector('select'), r.own, S.main ? 'Same as the rest' : 'Choose…');
  }
}
function paintAsk() {
  const status = S.status, nothing = !S.rows.length;
  $('#slicerbox').hidden = !status || status.ok;
  if (status && !status.ok) $('#slicerbox').innerHTML = `<b>Printing is not set up on this server</b>${esc(status.message || 'The slicer is missing.')}`;
  $('#emptybox').hidden = !nothing;
  $('#emptybox').textContent = 'There is nothing to print yet. Build a part first, then open this window again.';
  $('#fields').hidden = $('#askfoot').hidden = nothing;
  if (nothing || !status) return;

  const sel = $('#printer');
  sel.innerHTML = `<option value="" disabled>Choose your printer…</option>`
    + status.printers.map(p => `<option value="${esc(p.model)}">${esc(short(p.model))} · ${esc(p.bed.slice(0, 2).join(' × '))} mm</option>`).join('');
  sel.value = S.printer;
  const nozzles = printerInfo()?.nozzles || ['0.2', '0.4', '0.6', '0.8'];
  $('#nozzle').innerHTML = nozzles.map(n => `<button type="button" data-n="${esc(n)}" class="${n === S.nozzle ? 'on' : ''}" aria-pressed="${n === S.nozzle}">${esc(n)}</button>`).join('');

  $('#matlabel').textContent = onePart ? 'Material' : 'Material of everything';
  $('#onebedrow').hidden = !picked;
  $('#onebed').checked = S.oneBed;
  $('#matdiff').hidden = !S.differed;
  setSelect($('#material'), S.main, !S.printer ? 'Choose the printer first' : !S.materials ? 'Loading…' : 'Choose a material…');
  paintParts();
  paintReady();
}
function paintReady() {
  const list = chosen(), pieces = list.reduce((a, r) => a + r.qty, 0);
  const used = [...new Set(list.map(materialOf).filter(Boolean))];
  const bad = S.materials ? used.filter(id => !known(id)) : [];
  const missing = list.filter(r => !materialOf(r)).length;
  $('#materr').hidden = !bad.length;
  $('#materr').textContent = bad.length ? `${bad.join(', ')} cannot be used on this printer with this nozzle. Choose another.` : '';
  $('#summary').textContent = !list.length ? 'Nothing is selected to print.'
    : missing || !used.length ? (S.printer ? 'Say what it is made of to continue.' : '')
      : `${list.length === 1 ? '' : `${list.length} parts, `}${plural(pieces, 'piece')} · ${used.map(id => S.materials?.find(m => m.id === id)?.name || id).join(', ')}`;
  $('#prepare').disabled = S.sending || !S.status?.ok || !S.printer || !S.materials || !list.length || !!missing || !!bad.length;
  $('#prepare').textContent = S.sending ? 'Preparing…' : 'Prepare print';
}

function choosePrinter(model, nozzle) {
  S.printer = model;
  const list = printerInfo()?.nozzles || [];
  S.nozzle = list.includes(nozzle) ? nozzle : list.includes('0.4') ? '0.4' : list[0] || '0.4';
  store.set('clad-print-printer', { model: S.printer, nozzle: S.nozzle });
  $('#askerr').hidden = true;
  loadMaterials(); paintAsk();
}
$('#printer').onchange = e => choosePrinter(e.target.value, S.nozzle);
$('#nozzle').onclick = e => { const b = e.target.closest('[data-n]'); if (b) { choosePrinter(S.printer, b.dataset.n); $(`#nozzle [data-n="${CSS.escape(b.dataset.n)}"]`)?.focus(); } };
$('#material').onchange = e => { S.main = e.target.value; $('#askerr').hidden = true; paintParts(); paintReady(); };
$('#more').onclick = () => { S.open = !S.open; paintParts(); };
$('#onebed').onchange = e => { S.oneBed = e.target.checked; };

const rowOf = el => S.rows.find(r => r.part === el.closest('[data-part]')?.dataset.part);
function rowChanged(el, r) {
  const row = el.closest('.mrow');
  row?.classList.toggle('off', !(r.include && r.qty > 0));
  paintReady();
}
function setQty(el, r, q) {
  r.qty = Math.max(0, Math.min(99, Math.round(+q) || 0));
  el.closest('.qty').querySelector('input').value = r.qty;
  rowChanged(el, r);
}
$('#fields').addEventListener('change', e => {
  const r = rowOf(e.target); if (!r) return;
  if (e.target.matches('.inc')) { r.include = e.target.checked; if (r.include && !r.qty) { r.qty = r.instances || 1; e.target.closest('.mrow').querySelector('.qty input').value = r.qty; } rowChanged(e.target, r); }
  else if (e.target.matches('select')) { r.own = e.target.value === S.main ? '' : e.target.value; r.isNew = false; paintParts(); paintReady(); $(`#parts [data-part="${CSS.escape(r.part)}"] select`)?.focus(); }
  else if (e.target.matches('.qty input')) setQty(e.target, r, e.target.value);
});
$('#fields').addEventListener('click', e => {
  const b = e.target.closest('.qty [data-d]'); if (!b) return;
  const r = rowOf(b); if (r) setQty(b, r, r.qty + +b.dataset.d);
});

$('#ask').onsubmit = async e => {
  e.preventDefault();
  if ($('#prepare').disabled) return;
  S.sending = true; $('#askerr').hidden = true; paintReady();
  try {
    await api(`${P}/prints/setup${ONE}`, { method: 'PUT', body: { parts: S.rows.map(r => ({ part: r.part, include: r.include, qty: r.qty,
      material: (r.include && r.qty > 0 ? materialOf(r) : r.own || r.material) || null })) } });
    if (picked) store.set(QTY_KEY, Object.fromEntries(S.rows.filter(r => !r.locked).map(r => [r.part, r.include ? r.qty : 0])), sessionStorage);
    await start(S.printer, S.nozzle);
  } catch (err) { $('#askerr').textContent = err.message; $('#askerr').hidden = false; }
  S.sending = false; paintReady();
};
async function start(printer, nozzle) {
  const what = picked ? { instances: picked.map(Number), one_plate: S.oneBed, quantities: store.get(QTY_KEY, sessionStorage) ?? undefined }
    : onePart ? { part: onePart } : {};
  const job = await api(`${P}/prints`, { method: 'POST', body: { ...what, printer, nozzle, materials_confirmed: true } });
  store.set(JOB_KEY, job.id, sessionStorage);
  S.plate = 0; S.sel = null; S.reviewed = null; S.jobSig = '';
  step('result');
  setJob(job);
}

// ================================================================ step 2: the result
async function backToAsk() {
  const job = S.job;
  clearTimeout(pollT); S.job = null; S.jobSig = '';
  store.set(JOB_KEY, null, sessionStorage);
  $('#rfoot').innerHTML = $('#rscroll').innerHTML = '';      // no download while the materials are open again
  if (job && RUNNING.includes(job.status)) api(`${P}/prints/${job.id}/cancel`, { method: 'POST' }).catch(() => {});
  clearBed();
  const was = S.open;
  try { await loadSetup(); S.open ||= was; } catch (e) { toast(e.message); }
  step('ask'); paintAsk(); loadMaterials();
}

let pollT = 0, fetching = false;
function schedule() {
  clearTimeout(pollT);
  const j = S.job; if (!j) return;
  if (RUNNING.includes(j.status) || j.revising) pollT = setTimeout(refresh, 1000);
  else if (j.review === 'waiting') pollT = setTimeout(refresh, 3000);
}
async function refresh() {
  const id = S.job?.id; if (id == null || fetching) return schedule();
  fetching = true;
  try {
    const job = await api(`${P}/prints/${id}`);
    fetching = false;
    if (S.job?.id === id) return setJob(job);
  } catch (e) {
    fetching = false;
    if (e.status === 404) { toast('This print is no longer there.'); return backToAsk(); }
  }
  schedule();
}
addEventListener('focus', () => { if (S.job) refresh(); });          // the parts may have changed meanwhile
document.addEventListener('visibilitychange', () => { if (!document.hidden && S.job) refresh(); });

function setJob(job) {
  const before = S.job?.id === job.id ? S.job : null;
  S.job = job;
  if (picked) S.oneBed = job.one_plate;                 // Retry and going back keep it
  const sig = JSON.stringify(job);
  if (sig !== S.jobSig) {
    S.jobSig = sig;
    if (!S.reviewed && (before?.review === 'waiting' || before?.revising)) S.reviewed = settingsSig(before);
    if (S.reviewed && job.status === 'ready' && job.review !== 'waiting' && !job.revising) {       // the review is over: say so if it changed something
      if (job.review === 'done' && settingsSig(job) !== S.reviewed) toast('The Designer changed the settings: the times are updated.', false);
      S.reviewed = null;
    }
    S.plate = Math.max(0, Math.min(S.plate, (job.plates?.length || 1) - 1));
    paintResult();
    showBed();
  }
  schedule();
}
const settingsSig = j => JSON.stringify([j.chosen, (j.plates || []).map(p => [p.settings, p.objects?.map(o => o.matrix)])]);

const matColors = ['#d8d1c6', '#F4A27C', '#7db7e8', '#6fcf97', '#c79bf2', '#f2c14e'];
const colorOf = key => matColors[Math.max(0, (S.job?.materials || []).findIndex(m => m.key === key)) % matColors.length];
const problemText = p => typeof p === 'string' ? p : p?.text || '';          // the server's sentences name the part
const warnList = (items, cls = '') => `<ul class="warns ${cls}">${items.map(t => `<li>${icon('alert')}<span>${esc(t)}</span></li>`).join('')}</ul>`;
const printerLine = j => `<div class="on-printer"><span>${esc([short(j.printer), `${j.nozzle} mm nozzle`, (j.materials || []).map(m => m.name).join(', ')].filter(Boolean).join(' · '))}</span>
  <button type="button" data-act="back">Change</button></div>`;
// how far the slicing is, in the server's words (its "first results below" is said by the window itself)
const progressLine = j => j.status === 'queued' ? 'Waiting for its turn: one print is prepared at a time'
  : String(j.progress?.text || 'Preparing').replace(/\s*-\s*first results below$/, '');
const progressPct = g => g?.total ? Math.max(4, Math.min(100, 100 * g.done / g.total)) : 4;
const isPartial = j => j.status === 'slicing' && !j.revising && !!j.plates?.length;          // beds are there, more is coming
// "Spacer ×2", one line per part on a plate
function uniqueOn(plate) {
  const by = new Map();
  for (const o of plate?.objects || []) { const x = by.get(o.part); x ? x.n++ : by.set(o.part, { ...o, n: 1 }); }
  return [...by.values()];
}

function resultHtml(j) {
  const busy = RUNNING.includes(j.status), over = j.status === 'failed' || j.status === 'cancelled';
  const partial = isPartial(j), plates = j.plates || [], t = j.totals, plate = plates[S.plate], problems = (j.problems || []).map(problemText).filter(Boolean);
  let h = '';
  if (j.parts_changed) h += `<section><div class="box warn" style="margin:0"><b>The parts have changed</b>This print shows an older version of them.</div></section>`;
  if (over) {
    h += `<section><div class="box ${j.status === 'failed' ? 'bad' : ''}" style="margin:0" role="alert"><b>${j.status === 'failed' ? 'The print could not be prepared' : 'Stopped'}</b>
      ${esc(j.status === 'failed' ? j.error || 'No reason was given.' : 'Nothing was prepared.')}</div>${printerLine(j)}</section>`;
    if (problems.length) h += `<section>${warnList(problems, 'prob')}</section>`;
    return h;
  }
  if (partial) h += `<section class="working"><b>Still working: these are first results</b>
    <p>Times, plates and the recommended quality can still change.</p><div class="bar"><i style="width:${progressPct(j.progress)}%"></i></div></section>`;
  h += `<section aria-live="polite"><div class="big${partial ? ' prov' : ''}"><div><span>Print time${partial ? ', first estimate' : ''}</span>${t && plates.length ? esc(duration(t.time_s)) : '–'}</div>
    <div><span>Filament</span>${t && plates.length ? `${esc(num(t.filament_g))}<small>g</small> <small>${esc(num(t.filament_m, 1))} m</small>` : '–'}</div></div>${printerLine(j)}`;
  if (plates.length > 1) h += `<div class="platelist"><table class="split" aria-label="Per plate">${plates.map((p, i) => `<tr data-plate="${i}" class="${i === S.plate ? 'cur' : ''}">
    <td><button type="button"><span class="sw" style="background:${colorOf(p.material?.key)}"></span> Plate ${esc(p.n)} · ${esc(p.material?.name)}</button></td>
    <td>${esc(duration(p.time_s))}</td><td>${esc(grams(p.filament_g))}</td></tr>`).join('')}</table></div>`;
  if ((t?.materials?.length || 0) > 1) h += `<table class="split" aria-label="Per material">${t.materials.map(m => `<tr>
    <td><span class="sw" style="background:${colorOf(m.key)}"></span> ${esc(m.name)}</td>
    <td>${esc(num(m.filament_m, 1))} m</td><td>${esc(grams(m.filament_g))}</td></tr>`).join('')}</table>`;
  h += `</section>`;
  if (problems.length) h += `<section><h3>Not on the plates</h3>${warnList(problems, 'prob')}</section>`;
  const warnings = [...new Set([...(j.warnings || []), ...plates.flatMap(p => p.warnings || [])])];
  if (warnings.length) h += `<section><h3>Before you print</h3>${warnList(warnings)}</section>`;
  if (j.status === 'ready' && j.error) h += `<section>${warnList([`A change could not be made, so this is the result without it. ${j.error}`])}</section>`;
  if (j.options?.length) h += `<section><h3 id="qlabel">Quality</h3><div role="radiogroup" aria-labelledby="qlabel">${j.options.map(o => `
    <button type="button" class="opt" role="radio" aria-checked="${o.key === j.chosen}" data-option="${esc(o.key)}"${busy || j.revising || j.parts_changed ? ' disabled' : ''}>
      <span class="dot"></span><span class="nm">${esc(o.key === 'standard' ? o.label.replace(/\s*\(reference\)$/, '') : o.label)}${o.recommended ? `<small>Recommended${partial ? ' so far' : ''}</small>` : ''}${o.key === 'standard' ? '<em>Unchanged Bambu preset, for comparison</em>' : ''}</span><span class="t">${esc(duration(o.time_s))}</span></button>`).join('')}</div>
    <div class="mute" style="font-size:12px">${partial ? 'More choices are on the way. ' : ''}Thinner layers look smoother and take longer.</div></section>`;
  if (j.revising) h += `<section><div class="review"><div class="spin"></div><p>The Designer is trying a change.<br><span class="mute">This is the result before it.</span></p></div></section>`;
  else if (j.review === 'waiting') h += `<section><div class="review"><div class="spin"></div><p>The Designer is checking the settings.<br><span class="mute">You can download already.</span></p></div></section>`;
  else if (j.review === 'done') h += `<section><div class="review">${icon('check')}<p><b>The Designer checked the settings.</b> ${esc(j.review_note || '')}</p></div></section>`;
  if (plate?.settings?.length) h += `<section><h3>What was chosen and why</h3><dl class="why">${plate.settings.map(s => `
    <div><dt><span>${esc(s.label)}</span><b>${esc(s.value)}</b></dt><dd>${esc(s.why)}</dd></div>`).join('')}</dl></section>`;
  if (plate?.objects?.length) h += `<section class="lies"><h3>How the parts lie${plates.length > 1 ? ` on plate ${esc(plate.n)}` : ''}</h3>${uniqueOn(plate).map(o => `
    <button type="button" data-obj="${esc(o.part)}" class="${S.sel === o.part ? 'on' : ''}"><b>${esc(o.name)}${o.n > 1 ? ` ×${o.n}` : ''}</b><span>${esc(o.reason)}</span></button>`).join('')}</section>`;
  return h;
}
function footHtml(j) {
  const again = '<button type="button" class="primary" data-act="retry">';
  if (j.status === 'failed' && j.one_plate_failed) return `<button type="button" class="primary" data-act="several">Use several beds</button>
    <button type="button" data-act="back">Back</button>`;
  if (j.status === 'failed') return `${again}Retry</button><p>Or change the printer or the material.</p>`;
  if (j.status === 'cancelled') return `${again}Prepare again</button>`;
  const file = `${P}/prints/${encodeURIComponent(j.id)}/file`;
  if (j.parts_changed) return `<button type="button" class="primary" data-act="back">Prepare again</button>`
    + (j.status === 'ready' ? `<a class="quiet" href="${file}" download>Download the old version anyway</a>` : '');
  if (j.status !== 'ready') return `<button type="button" disabled>Download for Bambu Studio</button><p>${esc(j.status === 'queued' ? `${progressLine(j)}.`
    : `${progressLine(j)}. ${isPartial(j) ? 'You can download when it is done.' : 'A large assembly can take several minutes.'}`)}</p>`;
  return `<a class="btn" id="download" href="${file}" download="${esc(j.file?.name || '')}">Download for Bambu Studio</a>
    ${j.file?.zip ? '' : '<button type="button" class="open-bambu" data-act="bambu">Open in Bambu Studio</button>'}
    <p>${j.file?.zip ? 'Unzip it, open each file, check the filament, print.' : 'Open it, check the filament, print.'}</p>`;
}
function paintResult() {
  const j = S.job; if (!j) return;
  const box = $('#rscroll'), a = document.activeElement, scroll = box.scrollTop;
  const focus = box.contains(a) || $('#rfoot').contains(a)
    ? a.dataset.option != null ? `[data-option="${CSS.escape(a.dataset.option)}"]` : a.dataset.obj != null ? `[data-obj="${CSS.escape(a.dataset.obj)}"]`
      : a.dataset.act ? `[data-act="${a.dataset.act}"]` : a.id ? '#' + a.id : null : null;
  const listAt = box.querySelector('.platelist')?.scrollTop || 0, tabsAt = $('#plates').scrollLeft;    // repainted while slicing
  box.innerHTML = resultHtml(j);
  $('#rfoot').innerHTML = footHtml(j);
  box.scrollTop = scroll;
  const list = box.querySelector('.platelist');
  if (list) list.scrollTop = listAt;
  if (focus) $('#presult ' + focus)?.focus({ preventScroll: true });

  const plates = j.plates || [];
  $('#plates').hidden = plates.length < 2;
  $('#plates').innerHTML = plates.map((p, i) => `<button type="button" role="tab" aria-selected="${i === S.plate}" data-plate="${i}">
    <span class="sw" style="background:${colorOf(p.material?.key)}"></span>Plate ${esc(p.n)} · ${esc(p.material?.name)}</button>`).join('');
  $('#plates').scrollLeft = tabsAt;
  const busy = RUNNING.includes(j.status);
  $('#progress').hidden = !busy;
  if (busy) {
    $('#progress').classList.toggle('mini', plates.length > 0);          // out of the way of the beds
    $('#ptext').textContent = progressLine(j);
    $('#pbar').style.width = `${progressPct(j.progress)}%`;
    $('#cancel').disabled = false;
  }
  $('#vmsg').hidden = busy || !!plates.length;
  $('#vmsg').textContent = plates.length ? '' : j.status === 'ready' ? 'Nothing could be put on a plate.' : 'There is nothing on the print bed.';
}
function showPlate(i) {
  if (i === S.plate) return;
  S.plate = i; S.sel = null; paintResult(); showBed();
  $(`#plates [data-plate="${i}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  const list = $('#rscroll .platelist'), row = list?.querySelector('tr.cur');
  if (row && (row.offsetTop < list.scrollTop || row.offsetTop + row.offsetHeight > list.scrollTop + list.clientHeight)) list.scrollTop = row.offsetTop - list.clientHeight / 2;
}
$('#plates').onclick = e => { const b = e.target.closest('[data-plate]'); if (b) { showPlate(+b.dataset.plate); $(`#plates [data-plate="${b.dataset.plate}"]`)?.focus(); } };
$('#cancel').onclick = async () => {
  if (!S.job) return;
  $('#cancel').disabled = true;
  try { await api(`${P}/prints/${S.job.id}/cancel`, { method: 'POST' }); } catch (e) { toast(e.message); }
  refresh();
};
// Desktop app only (contract 40). Bambu Studio has no login, so it gets a one-time link to the file.
async function openInBambu(el, j) {
  el.disabled = true;
  try {
    const { path } = await api(`${P}/prints/${j.id}/share`, { method: 'POST' });
    location.href = `bambustudio://open?file=${encodeURIComponent(location.origin + path)}`;   // the browser asks first
  } catch (e) { toast(e.message); }
  el.disabled = false;
}
$('#presult').addEventListener('click', async e => {
  const el = e.target.closest('[data-act],[data-option],[data-plate],[data-obj]'), j = S.job;
  if (!el || !j) return;
  if (el.dataset.act === 'back') return backToAsk();
  if (el.dataset.plate != null) return showPlate(+el.dataset.plate);
  if (el.dataset.act === 'bambu') return openInBambu(el, j);
  if (el.dataset.obj != null) return select(S.sel === el.dataset.obj ? null : el.dataset.obj);
  if (el.dataset.act === 'retry' || el.dataset.act === 'several') {
    el.disabled = true;
    if (el.dataset.act === 'several') S.oneBed = false;
    try { await start(j.printer, j.nozzle); } catch (err) { toast(err.message); el.disabled = false; }
    return;
  }
  if (el.dataset.option === String(j.chosen) || S.choosing) return;
  S.choosing = true; S.reviewed = null; clearTimeout(pollT);
  try { const next = await api(`${P}/prints/${j.id}/choose`, { method: 'POST', body: { option: el.dataset.option } }); if (S.job?.id === j.id) setJob(next); }
  catch (err) { toast(err.message); schedule(); }
  S.choosing = false;
});

// ================================================================ the print bed in 3D
THREE.Object3D.DEFAULT_UP.set(0, 0, 1);
const canvas = $('#bedc'), view = $('#view');
let renderer = null;
try { renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true }); renderer.setPixelRatio(Math.min(2, devicePixelRatio)); }
catch { const m = document.createElement('p'); m.className = 'mute'; m.style.padding = '20px'; m.textContent = 'This browser cannot show 3D (WebGL is not available). The numbers and the download work as usual.'; view.prepend(m); }
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(30, 1, 1, 20000); camera.up.set(0, 0, 1);
const bedGroup = new THREE.Group(), model = new THREE.Group();
scene.add(bedGroup, model, new THREE.HemisphereLight(0xfff6ea, 0x3a3f4a, 1.7));
const sun = new THREE.DirectionalLight(0xffffff, 1.6); sun.position.set(-0.5, -0.8, 1); scene.add(sun);

let queued = false;
function draw() {
  if (queued || !renderer) return;
  queued = true;
  requestAnimationFrame(() => {
    queued = false;
    nav.step();
    renderer.render(scene, camera);
    canvas.dataset.drawn = String(1 + +(canvas.dataset.drawn || 0));
    if (nav.anim) draw();
  });
}
class BedNav extends Nav {           // a plain left-drag turns (nothing to select by dragging); two fingers move and pinch
  down(e) {
    if (e.pointerType === 'touch') {
      (this.touches ||= new Map()).set(e.pointerId, [e.clientX, e.clientY]);
      try { this.canvas.setPointerCapture(e.pointerId); } catch {}
      if (this.touches.size > 1) { this.drag = null; return; }
    }
    if (e.button !== 0) return super.down(e);
    this.drag = { mode: 'left', x: e.clientX, y: e.clientY, sx: e.clientX, sy: e.clientY, moved: false, id: e.pointerId };
    this.anim = null;
    try { this.canvas.setPointerCapture(e.pointerId); } catch {}
  }
  move(e) {
    const t = this.touches;
    if (!t?.has(e.pointerId) || t.size < 2) { super.move(e); return; }
    const measure = () => { const [a, b] = [...t.values()]; return { x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2, d: Math.hypot(a[0] - b[0], a[1] - b[1]) || 1 }; };
    const from = measure(); t.set(e.pointerId, [e.clientX, e.clientY]); const to = measure();
    this.panBy(to.x - from.x, to.y - from.y, false);
    this.zoomAt(this.target, from.d / to.d, false);
    draw();
  }
  up(e) { this.touches?.delete(e.pointerId); super.up(e); }
  fit() { frame(); }
  drawMarker() {}
}
const nav = new BedNav(camera, canvas, view, {
  active: () => document.activeElement === canvas,       // view keys only when the picture has the focus
  surfacePoint: ev => pick(ev)?.point || null,
  pivotPoint: ev => pick(ev)?.point || null,
  onMove: () => draw(),
});
addEventListener('keydown', () => { if (document.activeElement === canvas) draw(); });
view.addEventListener('wheel', () => draw(), { passive: true });

const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
function pick(ev) {
  const r = canvas.getBoundingClientRect();
  ndc.set((ev.clientX - r.left) / r.width * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  camera.updateMatrixWorld(); ray.setFromCamera(ndc, camera);
  return ray.intersectObjects(model.children, false)[0] || null;
}
let press = null;
canvas.addEventListener('pointerdown', e => { canvas.focus({ preventScroll: true }); press = e.button === 0 && e.isPrimary ? [e.clientX, e.clientY] : null; });
canvas.addEventListener('pointerup', e => {
  if (!press || Math.hypot(e.clientX - press[0], e.clientY - press[1]) > 5) return;
  press = null;
  select(pick(e)?.object.userData.part || null);
});

function select(part) {
  S.sel = part;
  const plate = S.job?.plates?.[S.plate], o = part && uniqueOn(plate).find(x => x.part === part);
  if (!o) S.sel = null;
  $('#card').hidden = !o;
  if (o) $('#card').innerHTML = `<button type="button" aria-label="Close">${icon('x')}</button><b>${esc(o.name)}${o.n > 1 ? ` ×${o.n}` : ''}</b>
    <small>${o.bbox?.size ? esc(sizeText(o.bbox.size)) + ' on the bed' : ''}</small><p>${esc(o.reason)}</p>`;
  for (const m of model.children) m.material.emissive.set(m.userData.part === S.sel ? 0x7a3a1c : 0);
  for (const b of document.querySelectorAll('.lies [data-obj]')) b.classList.toggle('on', b.dataset.obj === S.sel);
  draw();
}
$('#card').onclick = e => { if (e.target.closest('button')) select(null); };

// ---- the meshes: one geometry per part, shared by all its copies on every plate; freed when another print is shown
const geoms = new Map();                 // part -> Promise<{solid, edges}>
let geomsJob = null;
function freeGeoms() {
  for (const p of geoms.values()) p.then(g => { g.solid.dispose(); g.edges.dispose(); }, () => {});
  geoms.clear();
}
function parseStl(buf) {                 // binary STL
  const v = new DataView(buf), n = buf.byteLength >= 84 ? v.getUint32(80, true) : -1;
  if (n < 0 || buf.byteLength < 84 + 50 * n) throw new Error('unreadable mesh');
  const pos = new Float32Array(9 * n);
  for (let i = 0; i < n; i++) for (let k = 0; k < 9; k++) pos[9 * i + k] = v.getFloat32(84 + 50 * i + 12 + 4 * k, true);
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.computeVertexNormals(); g.computeBoundingBox();
  return g;
}
function loadGeom(job, part) {
  if (!geoms.has(part)) {
    const p = fetch(`${P}/prints/${job}/mesh/${encodeURIComponent(part)}`, { cache: 'no-store' }).then(async r => {
      if (!r.ok) throw new Error(r.statusText);
      const solid = parseStl(await r.arrayBuffer());
      return { solid, edges: new THREE.EdgesGeometry(solid, 30) };
    });
    p.catch(() => geoms.delete(part));
    geoms.set(part, p);
  }
  return geoms.get(part);
}

const edgeMat = new THREE.LineBasicMaterial({ color: 0x14161a, transparent: true, opacity: 0.35 });
let bedSize = null, bedKey = '', shownKey = '', loadTok = 0;
function disposeTree(group) {
  for (const o of [...group.children]) {
    o.geometry?.dispose(); if (o.material) { o.material.map?.dispose(); o.material.dispose(); }
    group.remove(o);
  }
}
function buildBed(bed) {
  const key = bed.join();
  if (key === bedKey) return false;
  bedKey = key; bedSize = bed;
  disposeTree(bedGroup);
  const [w, d] = bed;                                    // plate mm: origin at the front left corner
  const slab = new THREE.Mesh(new THREE.BoxGeometry(w, d, 3), new THREE.MeshStandardMaterial({ color: 0x23272e, roughness: 0.95 }));
  slab.position.set(w / 2, d / 2, -1.6);
  const lines = (pts, color) => new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts.map(p => new THREE.Vector3(...p))), new THREE.LineBasicMaterial({ color }));
  const grid = [];
  for (let x = 20; x < w; x += 20) grid.push([x, 0, 0.02], [x, d, 0.02]);
  for (let y = 20; y < d; y += 20) grid.push([0, y, 0.02], [w, y, 0.02]);
  const edge = [[0, 0], [w, 0], [w, d], [0, d]].flatMap(([x, y], i, a) => [[x, y, 0.05], [...a[(i + 1) % 4], 0.05]]);
  const text = document.createElement('canvas'); text.width = 512; text.height = 64;
  const c = text.getContext('2d');
  c.fillStyle = '#9c968f'; c.font = '600 34px "Exo 2", system-ui, sans-serif'; c.textAlign = 'center'; c.textBaseline = 'middle';
  c.fillText(`FRONT · ${w} × ${d} mm`, 256, 32);
  const label = new THREE.Mesh(new THREE.PlaneGeometry(w * 0.6, w * 0.075), new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(text), transparent: true, depthWrite: false }));
  label.position.set(w / 2, -w * 0.05, 0);
  bedGroup.add(slab, lines(grid, 0x353b44), lines(edge, 0x6a717c), label);
  return true;
}
// the whole bed (and what stands on it) as large as the picture allows, seen from the front
function frame() {
  if (!bedSize) return;
  const [w, d] = bedSize;
  let top = 10;
  for (const m of model.children) top = Math.max(top, m.userData.top || 0);
  const center = new THREE.Vector3(w / 2, d / 2 - w * 0.03, top * 0.25);
  const dir = new THREE.Vector3(0.22, -0.85, 0.78).normalize();
  const x = new THREE.Vector3(0, 0, 1).cross(dir).normalize(), y = dir.clone().cross(x);
  const tanV = Math.tan(camera.fov * Math.PI / 360) * 0.92, tanH = tanV * camera.aspect;
  let dist = 0;
  for (const px of [0, w]) for (const py of [-w * 0.09, d]) for (const pz of [0, top]) {
    const v = new THREE.Vector3(px, py, pz).sub(center);
    if (pz && py < 0) continue;
    dist = Math.max(dist, v.dot(dir) + Math.max(Math.abs(v.dot(x)) / tanH, Math.abs(v.dot(y)) / tanV));
  }
  camera.near = dist / 100; camera.far = dist * 20; camera.updateProjectionMatrix();
  nav.setBounds(center, Math.hypot(w, d));
  nav.pivot = null;
  nav.set(center.clone().addScaledVector(dir, dist), center, y);
  draw();
}

function clearModel() {
  for (const o of [...model.children]) { o.material.dispose(); model.remove(o); }    // the geometries are shared: freeGeoms
}
function clearBed() {
  loadTok++; shownKey = ''; S.sel = null; $('#card').hidden = true;
  clearModel(); freeGeoms(); geomsJob = null; draw();
}
async function showBed() {
  const j = S.job; if (!j) return;
  if (geomsJob !== j.id) { clearBed(); geomsJob = j.id; }
  const plate = j.plates?.[S.plate], bed = j.bed || printerInfo()?.bed;
  const fresh = bed ? buildBed(bed) : false;
  const key = JSON.stringify([j.id, S.plate, plate?.objects?.map(o => [o.part, o.matrix]), (j.materials || []).map(m => m.key), plate?.material?.key]);
  if (key === shownKey) { if (fresh) frame(); draw(); return; }
  shownKey = key;
  const tok = ++loadTok, objects = plate?.objects || [];
  let meshes;
  try { meshes = await Promise.all(objects.map(o => loadGeom(j.id, o.part))); }
  catch (e) { if (tok === loadTok) { shownKey = ''; toast('A part could not be shown: ' + e.message); clearModel(); draw(); } return; }
  if (tok !== loadTok) return;
  clearModel();
  objects.forEach((o, i) => {
    const { solid, edges } = meshes[i];
    const mesh = new THREE.Mesh(solid, new THREE.MeshStandardMaterial({ color: colorOf(plate.material?.key), roughness: 0.72, metalness: 0.02, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
    mesh.matrixAutoUpdate = false;
    mesh.matrix.set(...o.matrix.flat()); mesh.matrixWorldNeedsUpdate = true;
    mesh.userData = { part: o.part, top: o.bbox?.max?.[2] || 0 };
    const lines = new THREE.LineSegments(edges, edgeMat); lines.raycast = () => {};
    mesh.add(lines);
    model.add(mesh);
  });
  canvas.dataset.objects = String(objects.length);
  const used = new Set((j.plates || []).flatMap(p => (p.objects || []).map(o => o.part)));
  for (const [part, p] of geoms) if (!used.has(part)) { geoms.delete(part); p.then(g => { g.solid.dispose(); g.edges.dispose(); }, () => {}); }
  if (fresh || !S.framed) { S.framed = true; frame(); }
  select(S.sel);
}
new ResizeObserver(() => {
  const w = view.clientWidth, h = view.clientHeight;
  if (!w || !h || !renderer) return;
  renderer.setSize(w, h, false);
  camera.aspect = w / h; camera.updateProjectionMatrix();
  frame(); draw();
}).observe(view);

// ================================================================ start
addEventListener('hashchange', () => location.reload());
async function init() {
  let name = slug;
  try {
    const [project, status] = await Promise.all([api(P), api('/api/print-status'), loadSetup()]);
    S.status = status;
    name = project.name || slug;
    const part = onePart && (project.parts || []).find(p => p.slug === onePart);
    const what = part ? part.name : picked ? plural(new Set(picked).size, 'component') : '';
    $('#crumb').innerHTML = `<a href="/#/${esc(encodeURIComponent(slug))}">${esc(name)}</a>${what ? ` / <b>${esc(what)}</b>` : ''} / Print`;
    document.title = `Print ${what || name} · Clad`;
  } catch (e) {
    $('#loading').textContent = e.status === 404 ? `This project or ${picked ? 'one of these components' : 'part'} does not exist, or it is not yours.` : 'The print window could not be opened: ' + e.message;
    return;
  }
  const last = store.get('clad-print-printer');
  if (last && S.status.printers.some(p => p.model === last.model)) choosePrinter(last.model, last.nozzle);
  const id = store.get(JOB_KEY, sessionStorage);
  if (id != null) {
    try { const job = await api(`${P}/prints/${id}`); step('result'); setJob(job); return; }
    catch { store.set(JOB_KEY, null, sessionStorage); }
  }
  step('ask'); paintAsk();
}
init();
