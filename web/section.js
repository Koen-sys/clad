// In-viewport section-plane gizmo: a translucent plane, an arrow handle along its normal (move) and two rings (tilt).
import * as THREE from 'three';
import { TransformControls } from 'three/addons/TransformControls.js';

const V = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
const RAD = Math.PI / 180, AX = ['X', 'Y', 'Z'];
const qBasis = a => a === 'X' ? new THREE.Quaternion().setFromAxisAngle(V(0, 1, 0), Math.PI / 2)
  : a === 'Y' ? new THREE.Quaternion().setFromAxisAngle(V(1, 0, 0), -Math.PI / 2) : new THREE.Quaternion();
const qRx = a => new THREE.Quaternion().setFromAxisAngle(V(1, 0, 0), a), qRy = a => new THREE.Quaternion().setFromAxisAngle(V(0, 1, 0), a);
const fx = (v, d = 2) => (+v).toFixed(d).replace(/\.?0+$/, '') || '0';

export function createSection(ctx) {
  const { scene, camera, canvas, viewport, clipPlane } = ctx;
  const st = { on: false, basis: 'Z', flipped: false, a: 0, b: 0, origin: V() };
  const proxy = new THREE.Object3D(); scene.add(proxy);

  // plane visual (resized to the model)
  const vis = new THREE.Group(); proxy.add(vis);
  const fill = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({ color: 0xf4a27c, transparent: true, opacity: 0.09, side: THREE.DoubleSide, forceSinglePass: true, depthWrite: false }));
  const frame = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints([V(-.5, -.5), V(.5, -.5), V(.5, .5), V(-.5, .5)]),
    new THREE.LineBasicMaterial({ color: 0xf4a27c, transparent: true, opacity: 0.85 }));
  fill.renderOrder = 3; frame.renderOrder = 3; fill.raycast = frame.raycast = () => {};
  vis.add(fill, frame);
  vis.visible = false;

  // Larger invisible hit areas (thicker ring tubes, fatter arrow); only the single-axis pickers that stay visible matter.
  const fatten = tc => {
    // setupGizmo bakes each handle's position/rotation into its geometry, so rebuild it with the same transform
    const bake = (g, pos, rot) => g.applyMatrix4(new THREE.Matrix4().compose(V(...pos), new THREE.Quaternion().setFromEuler(new THREE.Euler(...rot)), V(1, 1, 1)));
    const pk = tc._gizmo.picker[tc.mode], H = Math.PI / 2;
    for (const h of pk.children) {
      if (tc.mode === 'rotate' && h.name === 'X') { h.geometry.dispose(); h.geometry = bake(new THREE.TorusGeometry(0.5, 0.15, 6, 40), [0, 0, 0], [0, -H, -H]); }
      else if (tc.mode === 'rotate' && h.name === 'Y') { h.geometry.dispose(); h.geometry = bake(new THREE.TorusGeometry(0.5, 0.15, 6, 40), [0, 0, 0], [H, 0, 0]); }
      else if (tc.mode === 'translate' && h.name === 'Z') {
        h.geometry.computeBoundingBox(); const up = h.geometry.boundingBox.getCenter(V()).z > 0; h.geometry.dispose();
        h.geometry = bake(new THREE.CylinderGeometry(0.26, 0.04, 0.7, 6), [0, 0, up ? 0.35 : -0.35], [up ? H : -H, 0, 0]);
      }
    }
  };
  const mk = mode => {
    const tc = new TransformControls(camera, canvas);
    tc.setMode(mode); tc.setSpace('local'); tc.size = 1;
    if (mode === 'translate') { tc.showX = false; tc.showY = false; tc.showXY = tc.showXZ = false; if ('showYZ' in tc) tc.showYZ = false; }
    else { tc.showZ = false; tc.showXYZE = false; }
    fatten(tc);
    tc.attach(proxy); tc.enabled = false;
    const helper = tc.getHelper(); helper.visible = false; scene.add(helper);
    tc.addEventListener('dragging-changed', e => { ctx.nav.enabled = !e.value; busy = e.value; if (!e.value) normalise(); });
    tc.addEventListener('objectChange', () => { read(); apply(false); });
    return { tc, helper };
  };
  let busy = false, inited = false;
  const move = mk('translate'), rot = mk('rotate');
  const tcs = [move, rot];

  // Exactly one handle may react to the pointer. Both TransformControls listen to the same canvas, so a press near the
  // arrow/ring overlap used to start a move AND a tilt drag. Before TransformControls sees the event (capture phase) we
  // measure the pick distance to each one, keep the nearest enabled and disable the other for this press/hover.
  const ray = new THREE.Raycaster(), _pt = new THREE.Vector2();
  function pickDist(t) {
    const c = t.tc, pk = c._gizmo.picker[c.mode]; pk.updateMatrixWorld(true);
    for (const h of pk.children) h.updateMatrixWorld(true);
    for (const hit of ray.intersectObject(pk, true)) if (hit.object.visible) return hit.distance;
    return Infinity;
  }
  function arbitrate(ev) {
    if (!st.on || busy || tcs.some(t => t.tc.dragging)) return;
    const r = canvas.getBoundingClientRect();
    _pt.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(_pt, camera);
    const d = tcs.map(pickDist), best = Math.min(...d);
    tcs.forEach((t, i) => {
      const en = best === Infinity || d[i] === best;
      t.tc.enabled = en;
      if (!en) t.tc.axis = null;
    });
  }
  canvas.addEventListener('pointermove', arbitrate, true);
  canvas.addEventListener('pointerdown', ev => { if (ev.button === 0) arbitrate(ev); }, true);

  // ---- state <-> proxy
  function qFor() {
    const q = qBasis(st.basis).multiply(qRx(st.a * RAD)).multiply(qRy(st.b * RAD));
    return st.flipped ? q.multiply(qRx(Math.PI)) : q;
  }
  function normal() { return V(0, 0, 1).applyQuaternion(proxy.quaternion); }
  function read() {                  // proxy -> state (derive tilt angles from the normal, drop twist)
    st.origin.copy(proxy.position);
    const n = normal().applyQuaternion(qBasis(st.basis).invert());
    if (st.flipped) n.negate();
    st.b = Math.asin(Math.max(-1, Math.min(1, n.x))) / RAD; st.a = Math.atan2(-n.y, n.z) / RAD;
  }
  function write() { proxy.position.copy(st.origin); proxy.quaternion.copy(qFor()); proxy.updateMatrixWorld(true); }
  function normalise() { read(); write(); apply(true); }
  function setNormal(n, origin, snapBasis = true) {   // arbitrary plane (typed, comment restore, align to face)
    n = n.clone().normalize();
    if (snapBasis) {
      const ab = [Math.abs(n.x), Math.abs(n.y), Math.abs(n.z)], i = ab.indexOf(Math.max(...ab));
      st.basis = AX[i]; st.flipped = n.getComponent(i) < 0;
    }
    if (origin) st.origin.copy(origin);
    const nb = n.clone().applyQuaternion(qBasis(st.basis).invert()); if (st.flipped) nb.negate();
    st.b = Math.asin(Math.max(-1, Math.min(1, nb.x))) / RAD; st.a = Math.atan2(-nb.y, nb.z) / RAD;
    write(); apply(true);
  }
  function apply(chip) {
    const n = normal(), o = st.origin;
    clipPlane.normal.copy(n).negate(); clipPlane.constant = n.dot(o);
    ctx.apply(); if (chip) drawChip();
  }
  function size() { const b = ctx.getBBox(); const d = b.getSize(V()).length() || 100; vis.scale.set(d * 0.95, d * 0.95, 1); return d; }

  function reset(axis) {
    const b = ctx.getBBox(), c = b.getCenter(V());
    st.basis = axis; st.flipped = false; st.a = st.b = 0;
    st.origin.copy(c);
    write(); apply(true);
  }
  function flip() { st.flipped = !st.flipped; write(); apply(true); }
  function alignFace() {
    const f = ctx.faceInfo(); if (!f) return ctx.toast('Select a planar face first', true);
    setNormal(f.normal, f.center, true);
  }

  const drawChip = () => {};   // the floating value chip was removed (it served no purpose)

  // ---- public
  const api = {
    get on() { return st.on; },
    busy: () => busy || tcs.some(t => t.tc.axis !== null),
    dragging: () => tcs.some(t => t.tc.dragging),
    setOn(on) {
      st.on = on; vis.visible = on; for (const t of tcs) { t.helper.visible = on; t.tc.enabled = on; }
      if (on) { size(); if (!inited) { inited = true; reset('Z'); } else { write(); apply(true); } }
      else { ctx.apply(); busy = false; }
    },
    forget() { inited = false; },
    // restore from a comment selection {origin, normal}
    setFromSel(s) { if (!s?.origin || !s?.normal) return; if (!st.on) api.setOn(true); setNormal(V(...s.normal), V(...s.origin), true); },
    selection() {
      const i = AX.indexOf(st.basis), n = normal(), o = st.origin;
      return { kind: 'section', axis: st.basis, offset: +o.getComponent(i).toFixed(3), origin: o.toArray().map(v => +v.toFixed(3)),
        normal: n.toArray().map(v => +v.toFixed(5)), keep: 'below', tilt: [+st.a.toFixed(2), +st.b.toFixed(2)] };
    },
    describe(s) {
      const t = s.tilt && (Math.abs(s.tilt[0]) > 0.01 || Math.abs(s.tilt[1]) > 0.01) ? ` · tilt ${fx(s.tilt[0], 1)}°/${fx(s.tilt[1], 1)}°` : '';
      return `section ${s.axis} = ${fx(s.offset, 2)} mm${t}`;
    },
    clearFlip() { st.flipped = false; },
    tick() {
      if (!st.on) return;
      // plane, gizmo and snapping follow the model size / shift key
      const d = size(); void d;
      const snap = shift; for (const t of tcs) { t.tc.translationSnap = snap ? 1 : null; t.tc.rotationSnap = snap ? 15 * RAD : null; }
    },
    // for tests
    _state: st, _proxy: proxy, _tc: tcs,
  };
  let shift = false;
  addEventListener('keydown', e => { if (e.key === 'Shift') shift = true; });
  addEventListener('keyup', e => { if (e.key === 'Shift') shift = false; });
  addEventListener('blur', () => { shift = false; });
  return api;
}
