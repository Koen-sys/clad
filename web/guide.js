// Assembly guides (contract 50, server/guides.py): a step player over the assembly view. Only the guide's parts are shown: what
// they are mounted on faint, earlier steps solid, this step's parts move into place along the path the server worked out.
// Loaded on the first "Show". env comes from app.js (the viewer's own objects).
import { icon } from './icons.js';

const DUR = 800, FAINT = 0.1;
// autoplay: each step stays this long after its parts have arrived (longer texts a little longer)
const hold = s => Math.min(6000, 1800 + 35 * s.text.length);
const DIRS = { iso: [1, -1.2, 0.9], front: [0, -1, 0], back: [0, 1, 0], left: [-1, 0, 0], right: [1, 0, 0], top: [0, 0, 1], bottom: [0, 0, -1] };
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export function createGuide(env) {
  const { THREE, S, recs, controls, camera } = env;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  let g = null, k = 0, saved = null, anim = null;      // g = the open guide, k = step index, anim = {t0} while parts move
  let auto = false, timer = 0;                         // autoplay: on when a guide opens, off at the end or on any step by hand
  let parts = null;                                    // of step k: {now: Map id -> move, solid: Set, faint: Set, screws: Set}
  const V = a => new THREE.Vector3(...a);

  const bar = document.createElement('div');
  bar.id = 'gbar'; bar.hidden = true;
  bar.innerHTML = `<div class="gtext"></div><div class="ginfo"></div>
    <div class="gnav"><button type="button" data-a="prev" aria-label="Previous step">${icon('left')}</button><span class="gstep" aria-live="polite"></span>
    <button type="button" data-a="next" aria-label="Next step">${icon('right')}</button><button type="button" data-a="auto"></button><span class="spacer"></span><button type="button" data-a="close">Close</button></div>`;
  document.querySelector('#viewport').appendChild(bar);
  bar.addEventListener('click', e => {
    const a = e.target.closest('[data-a]')?.dataset.a;
    if (a === 'prev') go(k - 1, true); else if (a === 'next') go(k + 1, true); else if (a === 'close') close(true);
    else if (a === 'auto') auto ? stop() : resume();
    else if (e.target.closest('.gtext')) play();
  });
  addEventListener('keydown', e => {      // capture: the view's own arrow keys (rotate) stay out of the way
    if (!g || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey || /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '')) return;
    const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!d || document.querySelector('.dlg-back, .ctxmenu:not([hidden])')) return;
    e.preventDefault(); e.stopPropagation(); go(k + d, true);
  }, true);

  function stepParts(n) {
    const added = new Set(g.steps.flatMap(s => s.add)), s = g.steps[n];
    const solid = new Set(g.instances.filter(i => !added.has(i)));
    g.steps.slice(0, n).forEach(x => x.add.forEach(i => solid.add(i)));
    const now = new Map(s.moves.map(m => [m.inst, m]));
    s.add.forEach(i => now.has(i) || now.set(i, { inst: i, offset: [0, 0, 0] }));
    for (const i of now.keys()) solid.delete(i);
    return { now, solid, faint: new Set(g.context.filter(i => !now.has(i))), screws: new Set(s.fasteners.map(f => f.inst)) };
  }

  // the matrix of a moving part when it is the fraction f of its way out
  function place(r, mv, f) {
    const m = r.group.matrix.copy(r.M);
    if (mv?.rotate && f) {
      const { axis, about, deg } = mv.rotate, c = V(about);
      m.premultiply(new THREE.Matrix4().makeTranslation(-c.x, -c.y, -c.z))
        .premultiply(new THREE.Matrix4().makeRotationAxis(V(axis).normalize(), -deg * f * Math.PI / 180))
        .premultiply(new THREE.Matrix4().makeTranslation(c.x, c.y, c.z));
    }
    if (mv && f) m.premultiply(new THREE.Matrix4().makeTranslation(mv.offset[0] * f, mv.offset[1] * f, mv.offset[2] * f));
    r.group.matrixWorldNeedsUpdate = true;
  }
  const outness = () => { if (!anim) return 0; const t = Math.min(1, (performance.now() - anim.t0) / DUR); return (1 - t) ** 3; };

  function look(r, faint) {
    for (const m of [r.mesh3.material, r.edges.material]) {
      if (m.userData.guideFaint === faint) continue;
      m.userData.guideFaint = faint;
      if (m.userData.guideWas === undefined) m.userData.guideWas = [m.transparent, m.opacity, m.depthWrite];
      [m.transparent, m.opacity, m.depthWrite] = faint ? [true, FAINT, false] : m.userData.guideWas;
      m.needsUpdate = true;
    }
  }

  // visibility, faintness and positions; app.js calls it again after it has placed the instances anew (rebuilds, polls)
  function apply() {
    if (!g) return;
    const f = outness();
    for (const r of recs) {
      const id = r.inst.id, faint = parts.faint.has(id), mv = parts.now.get(id);
      r.group.visible = faint || !!mv || parts.solid.has(id);
      look(r, faint);
      r.edges.visible = S.showEdges && !faint;
      place(r, mv, f);
    }
  }
  function paint() {
    if (!g) return;
    for (const r of recs) {
      const id = r.inst.id, mine = parts.now.has(id);
      if (id === S.selInst) continue;
      r.mesh3.material.emissive.setHex(parts.screws.has(id) ? 0xff6b3d : mine ? 0xf4a27c : 0x000000);
      r.mesh3.material.emissiveIntensity = parts.screws.has(id) ? 0.6 : 0.22;
    }
  }
  function tick() {
    if (!anim) return;
    const f = outness();
    for (const r of recs) { const mv = parts.now.get(r.inst.id); if (mv) place(r, mv, f); }
    if (performance.now() - anim.t0 >= DUR) anim = null;
  }
  function play() {
    if (!g) return;
    anim = reduce.matches ? null : { t0: performance.now() };
    apply();
  }

  // frame the step's parts where they start and where they end
  function frame() {
    const s = g.steps[k], box = new THREE.Box3(), all = new THREE.Box3();
    const of = id => { const b = env.instOf(id)?.bbox; return b && new THREE.Box3(V(b.min), V(b.max)); };
    let dir = null, far = 0;
    for (const [id, mv] of parts.now) {
      const b = of(id); if (!b) continue;
      box.union(b); box.union(b.clone().translate(V(mv.offset)));
      const len = Math.hypot(...mv.offset);
      if (len > far) { far = len; dir = V(mv.offset).divideScalar(len); }
    }
    s.camera.target.forEach(id => { const b = of(id); if (b) box.union(b); });
    for (const id of [...parts.now.keys(), ...parts.solid, ...parts.faint]) { const b = of(id); if (b) all.union(b); }
    if (all.isEmpty()) return;
    if (box.isEmpty()) box.copy(all);
    const c = box.getCenter(new THREE.Vector3());
    const R = Math.max(box.getSize(new THREE.Vector3()).length() / 2, all.getSize(new THREE.Vector3()).length() * 0.25, 5);
    const d = V(DIRS[s.camera.view || 'iso']).normalize();
    if (!s.camera.view && dir) for (const a of ['x', 'y', 'z']) if (Math.abs(dir[a]) > 0.5 && dir[a] * d[a] < 0) d[a] = -d[a];     // seen from the side it comes from
    const half = camera.fov * Math.PI / 360, fit = Math.atan(Math.tan(half) * Math.min(1, camera.aspect));
    const low = Math.min(0.4, (bar.offsetHeight + 10) / (bar.parentElement.clientHeight || 1));     // the bar covers the bottom
    const dist = R / Math.sin(fit) / (1 - low);
    const up = Math.abs(d.z) > 0.999 ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(0, 0, 1);
    const q = new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().lookAt(c.clone().add(d), c, up));
    c.addScaledVector(new THREE.Vector3(0, 1, 0).applyQuaternion(q), -low * dist * Math.tan(half));     // and the parts sit above it
    const state = { q, target: c, pos: c.clone().addScaledVector(d, dist) };
    controls.pivot = null;
    if (reduce.matches) { controls.anim = null; controls.applyState(state); } else controls.animateTo(state, 450);
  }

  function render() {
    const s = g.steps[k];
    bar.querySelector('.gtext').textContent = s.text;
    const rows = [];
    const screws = [...new Set(s.fasteners.map(f => [f.tool, f.torque].filter(Boolean).join(', ')).filter(Boolean))];
    const tools = [...new Set([...screws, ...s.tools])];
    if (tools.length) rows.push(`<span>${tools.map(esc).join(' · ')}</span>`);
    if (s.note) rows.push(`<span>${esc(s.note)}</span>`);
    if (s.missing.length) rows.push('<span class="gmiss">Part missing</span>');
    bar.querySelector('.ginfo').innerHTML = rows.join('');
    bar.querySelector('.gstep').textContent = `Step ${k + 1}/${g.steps.length}`;
    bar.querySelector('[data-a=prev]').disabled = k === 0;
    bar.querySelector('[data-a=next]').disabled = k === g.steps.length - 1;
    const b = bar.querySelector('[data-a=auto]');
    b.innerHTML = icon(auto ? 'pause' : 'play'); b.setAttribute('aria-label', auto ? 'Pause' : 'Play');
  }

  // autoplay: the next step once this one's parts have arrived and it has been on screen for a while
  function schedule() {
    clearTimeout(timer); timer = 0;
    if (!auto || !g) return;
    if (k >= g.steps.length - 1) { auto = false; render(); return; }
    timer = setTimeout(() => { timer = 0; if (auto && g) show(k + 1); }, (reduce.matches ? 0 : DUR) + hold(g.steps[k]));
  }
  function stop() { auto = false; clearTimeout(timer); timer = 0; if (g) render(); }
  function resume() {          // from the start when it had finished, else this step again and on from there
    if (!g) return;
    auto = true;
    show(k >= g.steps.length - 1 ? 0 : k);
  }

  function show(n) {
    k = Math.max(0, Math.min(g.steps.length - 1, n)); parts = stepParts(k);
    render(); anim = reduce.matches ? null : { t0: performance.now() };
    apply(); env.paint(); frame(); schedule();
  }
  // byHand: the user stepped (buttons, arrow keys): that ends autoplay
  const go = (n, byHand) => { if (byHand) stop(); if (g && n >= 0 && n < g.steps.length && n !== k) show(n); };

  function open(data, slug) {
    if (!g) saved = { slug, cam: controls.anim?.to || controls.state(), pivot: controls.pivot, selInst: S.selInst, selection: S.selection };
    const same = g?.id === data.id;
    g = data; bar.hidden = false; document.body.classList.add('guiding');
    env.enter();
    if (!same) auto = true;
    show(same ? k : 0);
  }

  // back to the normal viewer; restore = also the camera and selection of before (not when the view was left)
  function close(restore) {
    if (!g) return;
    clearTimeout(timer); timer = 0; auto = false;
    g = null; parts = null; anim = null; bar.hidden = true; document.body.classList.remove('guiding');
    for (const r of recs) { look(r, false); r.edges.visible = S.showEdges; r.mesh3.material.emissive.setHex(0); }
    if (restore && saved && S.project?.slug === saved.slug && S.view === 'asm') {
      env.leave(saved);
      controls.pivot = saved.pivot;
      if (reduce.matches) { controls.anim = null; controls.applyState(saved.cam); } else controls.animateTo(saved.cam, 450);
    }
    saved = null;
  }

  return {
    open, close, apply, paint, tick, go,
    clicked(id) { if (g && parts.now.has(id)) play(); },
    get on() { return !!g; }, get id() { return g?.id ?? null; }, get step() { return k; }, get moving() { return !!anim; }, get playing() { return auto; },
  };
}
