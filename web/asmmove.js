// Moving components in the assembly view, SolidWorks style: left-drag an instance (screen plane, Shift = 1 mm snap),
// a triad on T / right-click "Move with triad" (arrows move, rings rotate, Shift = 15 deg), Ctrl+Z undoes.
// Changes are saved with one PATCH when the drag ends. Instances positioned by mates (set by the agent, never shown in the UI)
// move only along their free directions: the preview is constrained to the free axes the server reports (GET mates/free), the
// whole moving chain follows, and the release commits through POST mates/drive (which clamps at the travel limits). Fully
// constrained instances show "Fixed by mates". Unmated instances and the grounded root keep the free PATCH behaviour.
import * as THREE from 'three';
import { TransformControls } from 'three/addons/TransformControls.js';

const V = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
const RAD = Math.PI / 180;
const KEYS = ['tx', 'ty', 'tz', 'rx', 'ry', 'rz'];
const rotOf = i => new THREE.Matrix4().makeRotationFromEuler(new THREE.Euler(i.rx * RAD, i.ry * RAD, i.rz * RAD, 'ZYX'));   // rotate X, then Y, then Z

export function createAsmMove(ctx) {
  const { scene, camera, canvas, viewport } = ctx;
  const undo = [];
  let pending = null, dragging = null, triadOn = false, shift = false, tdrag = null;
  const proxy = new THREE.Object3D(); scene.add(proxy);
  let info = null, infoId = null, fixedTriad = false;       // mate info of the selected / grabbed instance
  async function loadInfo(id) {
    if (id == null || !ctx.hasMates()) { info = null; infoId = id; return null; }
    infoId = id;
    try { const r = await ctx.freeInfo(id); if (infoId === id) info = r; } catch { if (infoId === id) info = null; }
    return info;
  }
  const infoOf = id => (infoId === id && info && info.mated ? info : null);
  const axisV = a => V(...a).normalize();
  const aboutAxis = (axis, ang, pt) => new THREE.Matrix4().makeTranslation(pt.x, pt.y, pt.z)
    .multiply(new THREE.Matrix4().makeRotationAxis(axis, ang)).multiply(new THREE.Matrix4().makeTranslation(-pt.x, -pt.y, -pt.z));
  // Project a requested world delta D (rotation about `pivot` + translation) onto the free directions of the instance.
  // Returns the allowed delta matrix, or null when the instance is fixed by mates.
  function constrain(D, id, pivot, grab) {
    const inf = infoOf(id); if (!inf || inf.root) return D;
    if (inf.fixed || !inf.free?.length) return null;
    const q = new THREE.Quaternion(), pos = new THREE.Vector3(); D.decompose(pos, q, new THREE.Vector3());
    const ang = 2 * Math.acos(Math.min(1, Math.abs(q.w))), tr = V().copy(pivot).applyMatrix4(D).sub(pivot);
    const tAx = inf.free.filter(f => f.kind === 'trans'), rAx = inf.free.filter(f => f.kind === 'rot');
    const clampTo = (f, v) => { const l = f.limits; if (!l) return v; const lo = l[0] == null ? -Infinity : l[0] - f.value, hi = l[1] == null ? Infinity : l[1] - f.value; return Math.min(hi, Math.max(lo, v)); };
    if (ang > 1e-6 && ang > tr.length() / 1000) {                       // a rotation was requested
      if (!rAx.length) return null;
      if (inf.type === 'ball') return aboutAxis(V(q.x, q.y, q.z).normalize(), ang * (q.w < 0 ? -1 : 1), V(...rAx[0].point));
      const f = rAx[0], a = axisV(f.axis), rv = V(q.x, q.y, q.z).normalize().multiplyScalar(ang * (q.w < 0 ? -1 : 1));
      const th = clampTo(f, rv.dot(a) / RAD) * RAD; return aboutAxis(a, th, V(...f.point));
    }
    if (tAx.length) {                                                   // translation: project onto the free translation axes
      const out = V();
      for (const f of tAx) { const a = axisV(f.axis); out.addScaledVector(a, tAx.length === 1 ? clampTo(f, tr.dot(a)) : tr.dot(a)); }
      return new THREE.Matrix4().makeTranslation(out.x, out.y, out.z);
    }
    if (rAx.length && grab) {                                           // hinge dragged with the mouse: tangential motion -> angle
      const f = rAx[0], a = axisV(f.axis), pt = V(...f.point), r = V().copy(grab).sub(pt); r.addScaledVector(a, -r.dot(a));
      const tang = V().crossVectors(a, r), l2 = tang.lengthSq(); if (l2 < 1e-9) return null;
      return aboutAxis(a, clampTo(f, tr.dot(tang) / l2 / RAD) * RAD, pt);
    }
    return null;
  }
  // the body (tx..rz) that moves the instance by D
  function bodyFromD(from, D) {
    const ofs = V(), p = V(from[0], from[1], from[2]).add(ofs).applyMatrix4(D).sub(ofs);
    const q = new THREE.Quaternion(); D.decompose(V(), q, V());
    const Rn = new THREE.Matrix4().makeRotationFromQuaternion(q).multiply(rotOf({ rx: from[3], ry: from[4], rz: from[5] }));
    const e = new THREE.Euler().setFromRotationMatrix(Rn, 'ZYX');
    const body = { tx: p.x, ty: p.y, tz: p.z, rx: e.x / RAD, ry: e.y / RAD, rz: e.z / RAD };
    for (const k in body) body[k] = +body[k].toFixed(4);
    return body;
  }
  const chainOf = id => { const inf = infoOf(id); return inf && inf.chain ? inf.chain.filter(i => i !== id) : []; };

  const mk = mode => {
    const tc = new TransformControls(camera, canvas); tc.setMode(mode); tc.setSpace('world'); tc.size = 0.9;
    if (mode === 'rotate') tc.showXYZE = false;
    tc.attach(proxy); tc.enabled = false; const helper = tc.getHelper(); helper.visible = false; scene.add(helper);
    tc.addEventListener('dragging-changed', e => {
      ctx.nav.enabled = !e.value;
      if (e.value) startTriad(); else endTriad();
    });
    tc.addEventListener('objectChange', previewTriad);
    return { tc, helper };
  };
  const tcs = [mk('translate'), mk('rotate')];

  // ---- screen-plane drag
  function ray(ev) {
    const r = canvas.getBoundingClientRect(), n = new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
    const rc = new THREE.Raycaster(); rc.setFromCamera(n, camera); return rc.ray;
  }
  canvas.addEventListener('pointerdown', ev => {
    if (!ctx.active() || ev.button !== 0 || ctx.measuring() || tcs.some(t => t.tc.axis !== null) || ctx.sectionBusy()) return;
    const h = ctx.hitInstance(ev); if (!h) return;
    const inst = ctx.instOf(h.inst); if (!inst) return;
    pending = { ev0: [ev.clientX, ev.clientY], id: h.inst, p0: h.point.clone(), inst, from: KEYS.map(k => inst[k]), pid: ev.pointerId };
    if (infoId !== h.inst) { info = null; infoId = h.inst; } loadInfo(h.inst);
  }, true);
  canvas.addEventListener('pointermove', ev => {
    if (!pending && !dragging) return;
    if (pending && !dragging) {
      if (Math.hypot(ev.clientX - pending.ev0[0], ev.clientY - pending.ev0[1]) < 5) return;
      const inf0 = infoOf(pending.id);
      if (inf0 && inf0.fixed) { pending = null; ctx.toast('Fixed by mates', false); return; }
      dragging = pending; pending = null; ctx.nav.enabled = false;
      try { canvas.setPointerCapture(dragging.pid); } catch {}
      ctx.selectInst(dragging.id, false);
      const n = V(0, 0, -1).applyQuaternion(camera.quaternion);
      dragging.plane = new THREE.Plane().setFromNormalAndCoplanarPoint(n, dragging.p0);
    }
    const hit = ray(ev).intersectPlane(dragging.plane, V()); if (!hit) return;
    const d = hit.sub(dragging.p0), f = dragging.from;
    let t = [f[0] + d.x, f[1] + d.y, f[2] + d.z];
    if (ev.shiftKey) t = t.map(v => Math.round(v));
    let D = new THREE.Matrix4().makeTranslation(t[0] - f[0], t[1] - f[1], t[2] - f[2]);
    D = constrain(D, dragging.id, dragging.p0, dragging.p0); if (!D) return;
    dragging.D = D; dragging.to = true;
    ctx.preview(dragging.id, D, chainOf(dragging.id));
  }, true);
  const finish = ev => {
    pending = null;
    if (!dragging) return;
    const d = dragging; dragging = null; ctx.nav.enabled = true;
    try { canvas.releasePointerCapture(d.pid); } catch {}
    const body = d.to && d.D ? bodyFromD(d.from, d.D) : null;
    if (!body || KEYS.every((k, i) => Math.abs(body[k] - d.from[i]) < 1e-5)) { ctx.preview(d.id, null, chainOf(d.id)); return; }
    commit(d.id, d.from, body);
  };
  canvas.addEventListener('pointerup', finish, true);
  canvas.addEventListener('pointercancel', finish, true);
  addEventListener('keydown', e => { if (e.key === 'Shift') shift = true; });
  addEventListener('keyup', e => { if (e.key === 'Shift') shift = false; });

  async function commit(id, prevArr, body) {
    const inf = infoOf(id);
    if (inf && !inf.root) {                                       // positioned by mates: the server projects onto the free directions
      const r = await ctx.drive(id, body);
      if (r && r.prev && Object.keys(r.prev).length) { undo.push({ values: r.prev, now: r.values }); if (undo.length > 50) undo.shift(); }
      await loadInfo(id); placeTriad(); return;
    }
    undo.push({ id, prev: Object.fromEntries(KEYS.map((k, i) => [k, prevArr[i]])) }); if (undo.length > 50) undo.shift();
    await ctx.patch(id, body);
    await loadInfo(id); placeTriad();
  }
  async function undoLast() {
    const u = undo.pop(); if (!u) return ctx.toast('Nothing to undo');
    if (u.values) await ctx.driveValues(u.values);
    else { if (!ctx.instOf(u.id)) return; await ctx.patch(u.id, u.prev); }
    await loadInfo(ctx.selected()); placeTriad(); ctx.toast('Move undone', false);
  }

  // ---- triad
  function center() {
    const r = ctx.rec(ctx.selected()); if (!r) return null;
    const b = r.inst.bbox; const c = b ? V(...b.min.map((v, k) => (v + b.max[k]) / 2)) : V(r.inst.tx, r.inst.ty, r.inst.tz);
    return c.add(r.ofs);
  }
  function placeTriad() {
    if (ctx.selected() != null && infoId !== ctx.selected()) loadInfo(ctx.selected());
    if (!triadOn) return;
    const c = center(); if (!c || !ctx.active()) return setTriad(false);
    proxy.position.copy(c); proxy.quaternion.identity(); proxy.updateMatrixWorld(true);
  }
  function setTriad(on) {
    triadOn = on && !!ctx.selected() && ctx.active();
    for (const t of tcs) { t.helper.visible = triadOn; t.tc.enabled = triadOn; }
    if (triadOn) { loadInfo(ctx.selected()); placeTriad(); }
    if (on && !triadOn) ctx.toast('Select an instance first (click it), then press T');
  }
  let t0 = null;
  function startTriad() {
    const i = ctx.instOf(ctx.selected()); if (!i) return;
    const inf = infoOf(i.id);
    if (inf && inf.fixed) { fixedTriad = true; ctx.toast('Fixed by mates', false); return; }
    t0 = { id: ctx.selected(), from: KEYS.map(k => i[k]), p: proxy.position.clone() };
  }
  function delta(t = t0) {
    const D = new THREE.Matrix4().makeTranslation(-t.p.x, -t.p.y, -t.p.z);
    D.premultiply(new THREE.Matrix4().makeRotationFromQuaternion(proxy.quaternion));
    return D.premultiply(new THREE.Matrix4().makeTranslation(proxy.position.x, proxy.position.y, proxy.position.z));
  }
  function previewTriad() {
    if (!t0) return;
    const sn = shift; for (const t of tcs) { t.tc.translationSnap = sn ? 1 : null; t.tc.rotationSnap = sn ? 15 * RAD : null; }
    const D = constrain(delta(), t0.id, t0.p, t0.p); if (!D) return;
    ctx.preview(t0.id, D, chainOf(t0.id));
  }
  function endTriad() {
    if (fixedTriad) { fixedTriad = false; placeTriad(); return; }
    if (!t0) return; const s = t0; t0 = null;
    const inst = ctx.instOf(s.id); if (!inst) return;
    const D = constrain(delta(s), s.id, s.p, s.p);
    if (!D) { ctx.preview(s.id, null, chainOf(s.id)); placeTriad(); return; }
    // translation: the instance origin moves with D; rotation: R_new = Rdelta * R_old
    const body = bodyFromD(s.from, D);
    if (KEYS.every((k, i) => Math.abs(body[k] - s.from[i]) < 1e-4)) { ctx.preview(s.id, null, chainOf(s.id)); placeTriad(); return; }
    commit(s.id, s.from, body);
  }

  // ---- keys and context menu
  addEventListener('keydown', e => {
    if (!ctx.active() || /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '')) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey) { e.preventDefault(); undoLast(); }
    else if (!e.ctrlKey && !e.metaKey && !e.altKey && e.key.toLowerCase() === 't') setTriad(!triadOn);
    else if (e.key === 'Escape') { if (!menu.hidden) menu.hidden = true; else if (triadOn) setTriad(false); }
  });
  const menu = document.createElement('div'); menu.className = 'ctxmenu'; menu.hidden = true; viewport.appendChild(menu);
  let rdown = null;
  canvas.addEventListener('pointerdown', e => { if (e.button === 2) rdown = [e.clientX, e.clientY]; });
  canvas.addEventListener('contextmenu', ev => {
    ev.preventDefault();
    if (document.body.classList.contains('printlist')) return;      // right-click marks (printlist.js)
    if (!ctx.active() || (rdown && Math.hypot(ev.clientX - rdown[0], ev.clientY - rdown[1]) > 4)) return;
    const h = ctx.hitInstance(ev); if (!h) { menu.hidden = true; return; }
    ctx.selectInst(h.inst, false);
    const r = canvas.getBoundingClientRect();
    menu.innerHTML = '<button data-a="triad">Move with triad</button><button data-a="open">Open part</button><button data-a="del">Remove from assembly</button>';
    menu.style.left = ev.clientX - r.left + 'px'; menu.style.top = ev.clientY - r.top + 'px'; menu.hidden = false;
    menu.onclick = e => { const a = e.target.dataset.a; menu.hidden = true; if (a === 'triad') setTriad(true); else if (a === 'open') ctx.open(h.inst); else if (a === 'del') ctx.remove(h.inst); };
  });
  addEventListener('pointerdown', e => { if (!menu.hidden && !e.target.closest('.ctxmenu')) menu.hidden = true; });

  return {
    busy: () => !!dragging || tcs.some(t => t.tc.axis !== null),
    dragging: () => !!dragging || tcs.some(t => t.tc.dragging),
    placeTriad, setTriad, undoLast, get triad() { return triadOn; },
    _undo: undo, _proxy: proxy, _tcs: tcs,
  };
}
