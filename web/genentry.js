// Entry point to the generative design window (contract 19): a "Generative design" section in Part view, under Simulations.
// Self-contained: it reads the route from location.hash and talks to /api/projects/{ref}/gens. Not shown for library parts.
import { openWindow } from './appwindow.js';

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const route = () => { const s = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean); return { proj: s[0], part: s[1] === 'part' ? s[2] : null }; };
const open = (proj, id) => openWindow(`/gen.html#/${encodeURIComponent(proj)}/${id}`, `clad-gen-${proj}-${id}`);
let seq = 0, none = null;      // the address for which there is no such section: do not ask again and again

async function api(path, opt = {}) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opt, body: opt.body ? JSON.stringify(opt.body) : undefined });
  const d = r.headers.get('content-type')?.includes('json') ? await r.json() : null;
  if (!r.ok) throw new Error(typeof d?.detail === 'string' ? d.detail : r.statusText);
  return d;
}
const stat = s => { const r = s.last_run; return !r ? 'never run' : `run ${r.n} ${r.status}` + (r.safety_factor != null ? `, SF ${(+r.safety_factor).toPrecision(3)}` : ''); };
function list(studies) {
  return studies.map(s => `<div class="simrow" data-id="${s.id}" role="button" tabindex="0"><b>${esc(s.name)}</b>
    <span class="mute">${esc(s.design_info?.name || s.config.design.part)} &middot; ${esc(stat(s))}${s.part_changed ? ' &middot; part changed' : ''}</span></div>`).join('') || '<div class="mute">No studies yet</div>';
}
function place(host, el) {                 // under Simulations, whichever of the two sections was added first
  const sim = document.getElementById('simsec-part');
  if (sim && sim.nextElementSibling !== el) sim.after(el); else if (!el.parentElement) host.appendChild(el);
}
async function refresh() {
  const { proj, part } = route(); const my = ++seq;
  const host = document.getElementById('lp-part');
  if (!host || !proj || ['login', 'signup', 'settings', 'library'].includes(proj)) return;
  let studies, info;
  try {
    const p = encodeURIComponent(proj);
    const parts = await api(`/api/projects/${p}/parts`);
    info = part ? parts.find(x => x.slug === part) : parts.length === 1 ? parts[0] : null;
    if (info && info.kind !== 'library' && !info.library) studies = await api(`/api/projects/${p}/gens`);
  } catch { return; }
  if (my !== seq) return;
  let el = document.getElementById('gensec-part');
  none = studies ? null : location.hash;
  if (!studies) { el?.remove(); return; }
  if (!el) { el = document.createElement('section'); el.id = 'gensec-part'; }
  place(host, el);
  el.innerHTML = `<div class="row"><h3 class="grow">Generative design</h3><button class="simnew" title="Let Clad shape this part from its supports and loads">New</button></div>
    <div class="simlist">${list(studies.filter(s => s.config.design.part === info.slug))}</div>`;
  el.querySelector('.simnew').onclick = async () => {
    try { const s = await api(`/api/projects/${encodeURIComponent(proj)}/gens`, { method: 'POST', body: { part: info.slug } }); open(proj, s.id); refresh(); }
    catch (e) { window.CladApp?.toast(e.message, true); }
  };
  el.querySelectorAll('.simrow').forEach(r => { r.onclick = () => open(proj, +r.dataset.id); r.onkeydown = e => { if (e.key === 'Enter') r.click(); }; });
}
const st = document.createElement('style');       // same row look as the Simulations list
st.textContent = '#gensec-part .simrow{padding:5px 8px;border:1px solid var(--line);border-radius:8px;margin-top:6px;cursor:pointer;font-size:12px;display:flex;flex-direction:column}#gensec-part .simrow:hover{border-color:var(--acc)}';
document.head.appendChild(st);
addEventListener('hashchange', () => { document.getElementById('gensec-part')?.remove(); setTimeout(refresh, 450); });
addEventListener('focus', refresh);
setTimeout(refresh, 900);
setInterval(() => {
  if (document.hidden) return;
  const sim = document.getElementById('simsec-part'), gen = document.getElementById('gensec-part');
  if (sim && gen) place(sim.parentElement, gen); else if (sim && !gen && !sim.parentElement.hidden && none !== location.hash) refresh();   // hidden: the assembly view
}, 3000);
