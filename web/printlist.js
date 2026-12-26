// Printlist (contract 33): a colour filter over the assembly. Grey = to print, green = printed, black = not a printed
// part. Click marks one instance, right-click switches the whole part between printed and not printed. The marks are on
// the server; the filter itself is per tab and only changes what is drawn (app.js hands it paint, hover and clicks).
import * as THREE from 'three';
import { threadsOn } from './threads.js';

const LOOK = { todo: new THREE.Color(0x767b84), done: new THREE.Color(0x5cf08a), off: new THREE.Color(0x121316) };
const CAP = 0.7;                       // the cut face: the same colour, a bit darker
const CAP_RED = 0xe0564a, EDGE = 0x0b0d10, EDGE_OFF = 0x767d89, HOVER = 0xffffff;
const HINT = 'Click: printed · Right-click: not a printed part';
const SUFFIX = / · (printed|not a printed part)$/;

// ctx: S, api, recs, instOf, hit(ev), toast(msg, err), paint(), overlay, hint (normal hint text), checkBox(), enter()
const css = document.createElement('style');
css.textContent = '#plseg[hidden],body.printlist #pins{display:none}';
document.head.appendChild(css);

export function createPrintlist(ctx) {
  const { S } = ctx, btn = document.querySelector('#plbtn'), hintEl = document.querySelector('#hint'), tip = document.querySelector('#tip');
  let on = false, hashOk = null;

  // ---- marks: what is being sent wins over the project data; what was confirmed wins over a project fetched before it
  const sending = new Map(), confirmed = new Map(), inFlight = new Set(), chain = new Map();
  let seq = 0;
  const printed = i => sending.get('i' + i.id)?.v ?? !!i.printed;
  const excluded = i => sending.get(`p${S.project.slug}/${i.part}`)?.v ?? !!i.not_printed;
  function apply(p, c) {
    if (p.slug !== c.slug) return;
    for (const i of p.assembly.instances) if (c.id != null ? i.id === c.id : i.part === c.part) Object.assign(i, c.id != null ? { printed: c.v ? i.printed || Date.now() / 1000 : null } : { not_printed: c.v });
    if (c.part) for (const x of p.parts) if (x.slug === c.part) x.not_printed = c.v;
  }
  async function keep(fetchProject) {      // every GET of the project goes through here: it must not undo a newer click
    const t = ++seq; inFlight.add(t);
    try {
      const p = await fetchProject();
      for (const c of confirmed.values()) if (c.at > t) apply(p, c);
      return p;
    } finally {
      inFlight.delete(t);
      const oldest = Math.min(...inFlight);
      for (const [k, c] of confirmed) if (c.at <= oldest) confirmed.delete(k);
    }
  }
  function send(key, what, v, path, body) {
    const e = { v }, slug = S.project.slug;
    sending.set(key, e); ctx.paint();
    chain.set(key, (chain.get(key) || Promise.resolve()).then(async () => {      // in the order of the clicks
      try {
        await ctx.api(`/api/projects/${slug}/printlist/${path}`, { method: 'PUT', body });
        const c = { ...what, slug, v, at: ++seq };
        confirmed.set(key, c); if (S.project) apply(S.project, c);
      } catch (x) { ctx.toast('Could not save: ' + x.message, true); }
      if (sending.get(key) === e) sending.delete(key);
      ctx.paint();
    }));
  }

  // ---- clicks
  function click(ev) {
    const h = (ev.button === 0 || ev.button === 2) && ctx.hit(ev), i = h && ctx.instOf(h.inst);
    if (!i) return;
    if (ev.button === 2) {
      const print = excluded(i), n = S.project.assembly.instances.filter(x => x.part === i.part).length;
      ctx.toast(`${i.part_name}: ${print ? 'to be printed' : 'not a printed part'}${n > 1 ? ` (all ${n})` : ''}`, false);
      send(`p${S.project.slug}/${i.part}`, { part: i.part }, !print, `parts/${encodeURIComponent(i.part)}`, { print });
    } else if (excluded(i)) ctx.toast('Not a printed part. Right-click to change that.', false);
    else { const v = !printed(i); send('i' + i.id, { id: i.id }, v, `instances/${i.id}`, { printed: v }); }
  }
  const suffix = i => excluded(i) ? ' · not a printed part' : printed(i) ? ' · printed' : '';

  // ---- drawing (app.js paintAsm)
  function paint() {
    const hover = S.hover?.inst;
    for (const r of ctx.recs) {
      const i = ctx.instOf(r.inst.id) || r.inst, col = excluded(i) ? LOOK.off : printed(i) ? LOOK.done : LOOK.todo, key = col.getHex();
      if (r.paintKey !== key) {
        const attr = r.geo.attributes.color, a = attr.array;
        for (let k = 0; k < a.length; k += 3) col.toArray(a, k);
        attr.needsUpdate = true; r.paintKey = key;
      }
      r.mesh3.material.emissive.setHex(i.id === hover ? HOVER : 0); r.mesh3.material.emissiveIntensity = 0.07;
      r.cap.material.color.copy(col).multiplyScalar(CAP);
      r.edges.material.color.setHex(col === LOOK.off ? EDGE_OFF : EDGE);
      for (const o of r.group.children) if (o.userData.hl) o.visible = false;      // the "Designer is working" glow
    }
    threadsOn.value = 0;
    const box = ctx.checkBox(); if (box) box.visible = false;
    ctx.overlay.clear();
    const todo = S.project.assembly.instances.filter(i => !excluded(i)), text = `${HINT} · ${todo.filter(printed).length} of ${todo.length} printed`;
    if (hintEl.textContent !== text) hintEl.textContent = text;
    const i = hover && ctx.instOf(hover);
    if (i && !tip.hidden) tip.textContent = tip.textContent.replace(SUFFIX, '') + suffix(i);
  }
  function undress() {
    for (const r of ctx.recs) {
      r.cap.material.color.setHex(CAP_RED); r.edges.material.color.setHex(EDGE);
      for (const o of r.group.children) if (o.userData.hl) o.visible = true;
    }
    threadsOn.value = 1;
    const box = ctx.checkBox(); if (box) box.visible = true;
  }

  function set(v) {
    if (v === on || (v && S.view !== 'asm')) return;
    if (v) ctx.enter();                   // ends measuring, lasso, triad and the selection (before `on`: they repaint)
    on = v; btn.classList.toggle('on', v); btn.setAttribute('aria-pressed', v); document.body.classList.toggle('printlist', v);
    S.hover = null; tip.hidden = true;
    hashOk = v ? [`#/${S.project.slug}`, `#/${S.project.slug}/assembly`] : null;
    if (!v) { undress(); if (S.view === 'asm') hintEl.textContent = ctx.hint; }
    ctx.paint();
  }
  btn.onclick = () => set(!on);
  addEventListener('hashchange', () => { if (on && !hashOk.includes(location.hash.replace(/\/$/, ''))) set(false); });

  return window.CladPrintlist = { get on() { return on; }, off: () => set(false), paint, click, suffix, keep };      // .on: for other modules
}
