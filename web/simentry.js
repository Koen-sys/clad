// Entry points to the simulation window (contract 11): a "Simulate" section in Part view and a "Simulations" list in the
// project's left panel. Self-contained: it reads the route from location.hash and talks to /api/projects/{ref}/sims.
import { openWindow } from './appwindow.js';

const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const route = () => { const s = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean); return { proj: s[0], part: s[1] === 'part' ? s[2] : null }; };
const open = (proj, id) => openWindow(`/sim.html#/${encodeURIComponent(proj)}/${id}`, `clad-sim-${proj}-${id}`);
let seq = 0;

async function api(path, opt = {}) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opt, body: opt.body ? JSON.stringify(opt.body) : undefined });
  const d = r.headers.get('content-type')?.includes('json') ? await r.json() : null;
  if (!r.ok) throw new Error(d?.detail || r.statusText);
  return d;
}
function ensure(host, id) {
  let el = document.getElementById(id);
  if (!el) { el = document.createElement('section'); el.id = id; host.appendChild(el); }
  return el;
}
// one short line per study: what it says now; bodies, run number and part stay in the tooltip
const stat = s => { const r = s.last_run; return !r ? 'not run' : r.status !== 'done' ? r.status
  : [r.safety_factor != null && `SF ${(+r.safety_factor).toPrecision(3)}`, r.freq1 != null && `${(+r.freq1).toPrecision(4)} Hz`].filter(Boolean).join(', ') || 'done'; };
const detail = s => `${s.bodies.length > 1 ? s.bodies.length + ' bodies' : s.part.name} · ${s.type}${s.last_run ? ` · run ${s.last_run.n} ${s.last_run.status}` : ''}`;
const SHOWN = 3;                     // the rest wait behind "+N more"
let allShown = null;                 // the project whose whole list was asked for
function list(studies, partSlug) {
  const rows = studies.filter(s => !partSlug || s.part.slug === partSlug), all = allShown === route().proj;
  const html = (all ? rows : rows.slice(0, SHOWN)).map(s => `<div class="simrow" data-id="${s.id}" role="button" tabindex="0" title="${esc(detail(s))}"><b>${esc(s.name)}</b>
    <span class="mute">${esc(stat(s))}${s.part_changed ? ' &middot; part changed' : ''}</span></div>`).join('');
  return html + (rows.length > SHOWN ? `<button type="button" class="simmore">${all ? 'Show fewer' : `+${rows.length - SHOWN} more`}</button>` : '');
}
// A new study of `type` (on the part `slug`, or with every assembly instance as a body), opened in the sim window.
export async function simulate(proj, { asm = false, slug = null, type = 'static' } = {}) {
  try {
    let body = { part: slug || undefined };
    if (asm) {                        // the assembly view: every instance is a body (the sim window lets the user drop small parts)
      const inst = (await api(`/api/projects/${encodeURIComponent(proj)}/assembly`)).instances || [];
      if (inst.length) body = { name: 'Assembly study', config: { bodies: inst.slice(0, 60).map(i => ({ instance: i.id, part: i.part, version: 'latest', material: { key: 'PLA', knockdown: 0.5 } })) } };
    }
    const s = await api(`/api/projects/${encodeURIComponent(proj)}/sims`, { method: 'POST', body: { ...body, type } }); open(proj, s.id); refresh();
  }
  catch (e) { window.CladApp?.toast(e.message, true); }
}
async function refresh() {
  const { proj, part } = route(); const my = ++seq;
  if (!proj || proj === 'login' || proj === 'signup' || proj === 'settings' || proj === 'library') return;
  const pv = $('#lp-part'), av = $('#lp-asm');
  if (!pv && !av) return;
  let studies = [];
  try { studies = await api(`/api/projects/${encodeURIComponent(proj)}/sims`); } catch { return; }
  if (my !== seq) return;
  for (const [host, id, slug] of [[pv, 'simsec-part', part], [av, 'simsec-asm', null]]) {
    if (!host) continue;
    const el = ensure(host, id);
    if (id === 'simsec-asm') { const ck = $('#checksec'); if (ck && el.nextElementSibling !== ck) el.after(ck); }   // Check sits under Simulations
    el.innerHTML = `<div class="row"><h3 class="grow">Simulations</h3><button class="simnew" title="${slug || id === 'simsec-part' ? 'Stress, deflection and vibration of this part' : 'Stress, deflection and vibration of the whole assembly (bonded parts)'}">Simulate${slug || id === 'simsec-part' ? '' : ' assembly'}</button></div><div class="simlist">${list(studies, slug)}</div>`;
    el.querySelector('.simmore')?.addEventListener('click', () => { allShown = allShown === proj ? null : proj; refresh(); });
    el.querySelector('.simnew')?.addEventListener('click', () => simulate(proj, { asm: id === 'simsec-asm', slug }));
    el.querySelectorAll('.simrow').forEach(r => { r.onclick = () => open(proj, +r.dataset.id); r.onkeydown = e => { if (e.key === 'Enter') r.click(); }; });
  }
}
const st = document.createElement('style');
st.textContent = '.simrow{padding:5px 8px;border:1px solid var(--line);border-radius:8px;margin-top:6px;cursor:pointer;font-size:12px;display:flex;flex-direction:column}.simrow:hover{border-color:var(--acc)}.simmore{margin-top:6px;font-size:12px;padding:2px 8px}';
document.head.appendChild(st);
addEventListener('hashchange', () => setTimeout(refresh, 400));
addEventListener('focus', refresh);
setTimeout(refresh, 800);
setInterval(() => { if (!document.hidden && !document.getElementById('simsec-part') && !document.getElementById('simsec-asm')) refresh(); }, 3000);
