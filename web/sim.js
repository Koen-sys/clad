// Simulation window (contracts 11 and 12): setup (bodies, contacts, faces, loads, material, mesh) and results (colour map, deformation,
// mode shapes, per-body table, probe). Opens at sim.html#/<project>/<study id>. Studies autosave; every Run is an immutable snapshot.
import * as THREE from 'three';
import { Nav } from './nav.js';
import { icon } from './icons.js';
import { initVib, VIB_BC } from './simvib.js';
import { createFrames } from './ondemand.js';
import { ask } from './dialog.js';

// ---------------------------------------------------------------- helpers
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = (n, d = 3) => { if (n == null || !isFinite(n)) return '-'; const t = (+n).toPrecision(d); return t.includes('.') ? t.replace(/\.?0+(e|$)/, '$1') : t; };
const kfmt = n => n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(Math.round(n));
const dark = true;   // dark-only UI
let toastT;
function toast(msg, err = true) {
  const t = $('#toast'); t.textContent = msg; t.className = err ? '' : 'ok'; t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, err ? 8000 : 3500);
}
async function api(path, opt = {}) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opt,
    body: opt.body && typeof opt.body !== 'string' ? JSON.stringify(opt.body) : opt.body });
  if (r.status === 401) { $('#login-ov').hidden = false; throw new Error('login required'); }
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') && r.status !== 204 ? await r.json() : null;
  if (!r.ok) { const e = new Error(typeof data?.detail === 'string' ? data.detail : r.statusText); e.status = r.status; throw e; }
  return data;
}
const BC_COL = { fixed: 0x16a34a, force: 0xf97316, pressure: 0xa855f7, gravity: 0x0ea5e9, ...VIB_BC };
const GRAV_DIRS = { '-Z': [0, 0, -1], '+Z': [0, 0, 1], '-X': [-1, 0, 0], '+X': [1, 0, 0], '-Y': [0, -1, 0], '+Y': [0, 1, 0] };
const LIVE = ['queued', 'meshing', 'solving', 'post'];
const LABEL = { queued: 'Queued', meshing: 'Meshing', solving: 'Solving', post: 'Post-processing', done: 'Done', failed: 'Failed', cancelled: 'Cancelled' };
const gravKey = v => Object.keys(GRAV_DIRS).find(k => GRAV_DIRS[k].join() === (v || []).join()) || '-Z';

// ---------------------------------------------------------------- state
const S = {
  ref: null, sid: null, study: null, cfg: null, mats: [], materials: {}, solver: null, versions: [], assembly: [],
  meshCache: new Map(), bodies: [], bodySig: '', mode: 'setup', active: null, hover: null, field: 'vm', vibField: 'disp', ghost: true, scalePct: 50,
  explode: 0, hidden: new Set(), hilite: [], expand: null, modeIdx: 0, playing: true,
  run: null, R: null, dirty: false, saving: false, polling: null,
};
const isModal = () => (S.study?.type || S.cfg?.type) === 'modal';
const multi = () => (S.cfg?.bodies.length || 0) > 1;
const VB = initVib({ S, $, esc, fmt, icon, api, toast, touch: () => touch(), renderTree: () => renderTree(), renderRight: () => renderRight(),
  paintSetup: () => paintSetup(), rebuildGlyphs: () => rebuildGlyphs(), setHint: () => setHint(), setMode: m => setMode(m), openRun: n => openRun(n),
  saveGoal: async goal => { await save(); await api(`/api/sims/${S.sid}`, { method: 'PATCH', body: { vib: { goal } } }); await refreshStudy(); },
  applyResultView: () => applyResultView(), bodyIndexOf: id => bodyIndexOf(id), hilite: list => { S.hilite = list; rebuildHilite(); } });

// ---------------------------------------------------------------- three.js
const canvas = $('#sc'), vp = $('#sviewport');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(Math.min(2, devicePixelRatio));
const scene = new THREE.Scene();
scene.background = new THREE.Color(dark ? 0x0b0d10 : 0xeef0f3);
THREE.Object3D.DEFAULT_UP.set(0, 0, 1);
const camera = new THREE.PerspectiveCamera(35, 1, 0.1, 100000);
camera.up.set(0, 0, 1);
scene.add(new THREE.HemisphereLight(0xffffff, 0x8a847d, 1.6));
const keyLight = new THREE.DirectionalLight(0xffffff, 1.6);
camera.add(keyLight); keyLight.position.set(1, 2, 3); scene.add(camera);
const pickables = () => S.mode === 'results' && resMesh ? [resMesh] : S.bodies.map(b => b.mesh);
const nav = new Nav(camera, canvas, vp, {
  active: () => true,
  surfacePoint: ev => { const h = rayHit(ev, pickables()); return h ? h.point : null; },
  pivotPoint: ev => { const h = rayHit(ev, pickables()); return h ? h.point : null; },
  selectedFace: () => null,
  toast: (m, err) => toast(m, err !== false),
});
const root = new THREE.Group(); scene.add(root);
let resMesh = null, ghostLines = null, probeDot = null, hiliteGroup = new THREE.Group(), glyphs = new THREE.Group();
scene.add(glyphs, hiliteGroup);
let diag = 100;
const BASE = new THREE.Color(0xcfc8bf), HOVER = new THREE.Color(0xf0e9e0);
const BODY_TINT = [0xcfc8bf, 0xc4cbbf, 0xd2c3b6, 0xbfc7cf, 0xd3cdb4, 0xc9bfd0];

function resize() {
  const w = vp.clientWidth, h = vp.clientHeight; if (!w || !h) return;
  renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(vp);

const disposeObj = o => { o.traverse?.(c => { c.geometry?.dispose(); c.material?.dispose?.(); }); };
function clearGlyphs() { for (const o of [...glyphs.children]) { glyphs.remove(o); disposeObj(o); } }
function clearHilite() { for (const o of [...hiliteGroup.children]) { hiliteGroup.remove(o); disposeObj(o); } }
function clearScene() {
  for (const b of S.bodies) { root.remove(b.group); disposeObj(b.group); }
  S.bodies = []; S.bodySig = '';
  dropResults(); clearGlyphs(); clearHilite();
}
function dropResults() {
  for (const o of [resMesh, ghostLines, probeDot]) if (o) { scene.remove(o); o.geometry?.dispose(); o.material?.dispose?.(); }
  resMesh = ghostLines = probeDot = null;
}

function matrixOf(rows) { const m = new THREE.Matrix4(); if (rows) m.set(...rows.flat()); return m; }
function buildBody(mesh, info, idx) {
  const pos = new Float32Array(mesh.positions), ind = new Uint32Array(mesh.indices);
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3)); geo.setIndex(new THREE.BufferAttribute(ind, 1));
  geo.computeVertexNormals();
  geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(pos.length), 3));
  const faceOfTri = new Int32Array(ind.length / 3);
  const vertRange = mesh.faceRanges.map(([start, count], fid) => {
    let lo = Infinity, hi = -1;
    for (let t = start; t < start + count; t++) { faceOfTri[t] = fid; for (let k = 0; k < 3; k++) { const v = ind[t * 3 + k]; if (v < lo) lo = v; if (v > hi) hi = v; } }
    return [lo, hi];
  });
  const m = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ vertexColors: true, metalness: 0.05, roughness: 0.65,
    polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
  m.userData.body = idx;
  const seg = [];
  for (const e of mesh.edges) for (let i = 0; i < e.points.length - 1; i++) seg.push(...e.points[i], ...e.points[i + 1]);
  const eg = new THREE.BufferGeometry(); eg.setAttribute('position', new THREE.Float32BufferAttribute(seg, 3));
  const edges = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({ color: dark ? 0x0b0d10 : 0x2b303a }));
  edges.raycast = () => {};
  const group = new THREE.Group(); group.matrixAutoUpdate = false; group.matrix.copy(matrixOf(info.matrix)); group.add(m, edges);
  group.updateMatrixWorld(true);
  return { idx, info, data: mesh, group, mesh: m, edges, faceOfTri, vertRange, tint: new THREE.Color(BODY_TINT[idx % BODY_TINT.length]) };
}
function frameScene() {
  const box = new THREE.Box3();
  for (const b of S.bodies) box.expandByObject(b.group);
  if (box.isEmpty()) return;
  const c = box.getCenter(new THREE.Vector3());
  diag = box.getSize(new THREE.Vector3()).length() || 100;
  nav.setBounds(c, diag); nav.fit(false);
}
async function loadBodies() {
  const infos = S.study?.body_info || [];
  const key = i => i.geom_key ?? i.version_id;
  const sig = infos.map(i => `${key(i)}:${(i.matrix || []).flat().join(',')}`).join('|');
  if (sig === S.bodySig && S.bodies.length === infos.length) return false;
  const metas = await Promise.all(infos.map(async i => {
    if (!S.meshCache.has(key(i))) S.meshCache.set(key(i), await api(i.mesh || `/api/versions/${i.version_id}/mesh`));
    return S.meshCache.get(key(i));
  }));
  const keepView = S.bodies.length > 0;
  for (const b of S.bodies) { root.remove(b.group); disposeObj(b.group); }
  S.bodies = metas.map((m, i) => buildBody(m, infos[i], i));
  for (const b of S.bodies) root.add(b.group);
  S.bodySig = sig;
  if (!keepView) frameScene(); else { const box = new THREE.Box3(); S.bodies.forEach(b => box.expandByObject(b.group)); diag = box.getSize(new THREE.Vector3()).length() || diag; nav.setBounds(box.getCenter(new THREE.Vector3()), diag); }
  return true;
}
const bodyIndexOf = id => (S.study?.body_info || []).findIndex(b => b.id === id);

// ---------------------------------------------------------------- picking
const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
function rayHit(ev, objs) {
  if (!objs.length) return null;
  const r = canvas.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  return ray.intersectObjects(objs, false)[0] || null;
}
const facesOfBc = bc => bc.face_ids || [];

// ---------------------------------------------------------------- setup painting
function paintSetup() {
  if (!S.bodies.length) return;
  for (const b of S.bodies) {
    const colors = b.mesh.geometry.attributes.color.array, base = multi() ? b.tint : BASE;
    for (let v = 0; v < colors.length / 3; v++) base.toArray(colors, v * 3);
    const paint = (fid, col) => { const [lo, hi] = b.vertRange[fid] || [0, -1]; for (let v = lo; v <= hi; v++) col.toArray(colors, v * 3); };
    if (S.hover && S.hover.b === b.idx) paint(S.hover.f, HOVER);
    for (const bc of S.cfg?.bcs || []) {
      if (bodyIndexOf(bc.body) !== b.idx) continue;
      const baseC = new THREE.Color(BC_COL[bc.kind]), on = bc.id === S.active;
      const col = bc.status === 'weak' ? new THREE.Color(0xd97706) : baseC;
      for (const f of facesOfBc(bc)) paint(f, on ? col.clone() : col.clone().lerp(base, 0.35));
    }
    VB.paint(b.idx, base, paint);
    b.mesh.geometry.attributes.color.needsUpdate = true;
  }
  rebuildGlyphs();
}
function arrow(from, dir, len, col) {
  const a = new THREE.ArrowHelper(dir.clone().normalize(), from, len, col, len * 0.35, len * 0.2);
  a.line.material.depthTest = false; a.cone.material.depthTest = false; a.renderOrder = 10; return a;
}
function rebuildGlyphs() {
  clearGlyphs();
  if (!S.bodies.length || !S.cfg) return;
  const L = diag * 0.12;
  if (S.mode === 'setup') VB.glyphs(o => glyphs.add(o), Math.max(diag * 0.008, 0.25));
  for (const bc of S.cfg.bcs) {
    const bi = bodyIndexOf(bc.body), b = S.bodies[bi]; if (!b) continue;
    if (isModal() && bc.kind !== 'fixed') continue;
    if (bc.kind in VIB_BC) { if (VB.isVib() && S.mode === 'setup') VB.bcGlyph(bc, b, o => glyphs.add(o), Math.max(diag * 0.008, 0.25)); continue; }
    const col = BC_COL[bc.kind], Rm = new THREE.Matrix3().setFromMatrix4(b.group.matrix);
    if (bc.kind === 'gravity') {
      const bb = new THREE.Box3().setFromObject(b.group), c = bb.getCenter(new THREE.Vector3());
      const d = new THREE.Vector3(...(bc.dir?.vec || [0, 0, -1])); if (d.lengthSq() > 1e-9) glyphs.add(arrow(c.clone().addScaledVector(d.normalize(), -L * 0.8), d, L * 0.8, col));
      continue;
    }
    for (const fid of facesOfBc(bc)) {
      const f = b.data.faces[fid]; if (!f) continue;
      const c = new THREE.Vector3(...f.center).applyMatrix4(b.group.matrix), n = (f.normal ? new THREE.Vector3(...f.normal) : new THREE.Vector3(0, 0, 1)).applyMatrix3(Rm);
      if (bc.kind === 'fixed') {
        const g = new THREE.Mesh(new THREE.OctahedronGeometry(Math.max(diag * 0.012, 0.3)), new THREE.MeshBasicMaterial({ color: col, depthTest: false }));
        g.position.copy(c); g.renderOrder = 10; glyphs.add(g); continue;
      }
      let d;
      const mode = bc.kind === 'pressure' ? 'normal_in' : bc.dir?.mode || 'normal_in';
      if (mode === 'vector') d = new THREE.Vector3(...(bc.dir.vec || [0, 0, -1])); else d = mode === 'normal_out' ? n.clone() : n.clone().negate();
      if (d.lengthSq() < 1e-9) continue;
      d.normalize();
      glyphs.add(arrow(c.clone().addScaledVector(d, -L), d, L, col));      // the tip touches the face centre
    }
  }
}
function rebuildHilite() {            // faces of a contact pair, drawn on top of everything (works in setup and results)
  clearHilite();
  for (const { b, f } of S.hilite) {
    const body = S.bodies[b]; if (!body) continue;
    const [start, count] = body.data.faceRanges[f] || [0, 0], ind = body.data.indices, pos = body.data.positions, p = [];
    for (let t = start; t < start + count; t++) for (let k = 0; k < 3; k++) { const v = ind[t * 3 + k]; p.push(pos[v * 3], pos[v * 3 + 1], pos[v * 3 + 2]); }
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(p, 3));
    const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: 0xf4a27c, transparent: true, opacity: 0.75, depthTest: false, side: THREE.DoubleSide }));
    m.matrixAutoUpdate = false; m.matrix.copy(body.group.matrix); m.renderOrder = 9; hiliteGroup.add(m);
  }
}

// ---------------------------------------------------------------- colour map
const STOPS = [[0, [44, 79, 216]], [0.25, [38, 182, 214]], [0.5, [63, 192, 96]], [0.75, [242, 208, 58]], [1, [224, 52, 43]]];
function cmap(t, out) {
  t = Math.min(1, Math.max(0, t));
  for (let i = 1; i < STOPS.length; i++) if (t <= STOPS[i][0]) {
    const [t0, a] = STOPS[i - 1], [t1, b] = STOPS[i], k = (t - t0) / (t1 - t0);
    out[0] = (a[0] + (b[0] - a[0]) * k) / 255; out[1] = (a[1] + (b[1] - a[1]) * k) / 255; out[2] = (a[2] + (b[2] - a[2]) * k) / 255; return out;
  }
  return out;
}
function drawLegend(lo, hi, unit) {
  const cv = $('#slegend canvas'), x = cv.getContext('2d'), h = cv.height, rgb = [0, 0, 0];
  for (let y = 0; y < h; y++) { cmap(1 - y / (h - 1), rgb); x.fillStyle = `rgb(${rgb.map(c => Math.round(c * 255)).join(',')})`; x.fillRect(0, y, cv.width, 1); }
  $('#slegend .lt').textContent = `${fmt(hi)}${unit ? ' ' + unit : ''}`; $('#slegend .lb').textContent = `${Math.abs(lo) < Math.abs(hi) * 1e-3 ? 0 : fmt(lo)}${unit ? ' ' + unit : ''}`;
}

// ---------------------------------------------------------------- results
async function loadResults(n) {
  const run = S.study.runs.find(r => r.n === n);
  const [res, buf] = await Promise.all([api(`/api/sims/${S.sid}/runs/${n}/results`),
    fetch(`/api/sims/${S.sid}/runs/${n}/surface`).then(r => { if (!r.ok) throw new Error('results are gone'); return r.arrayBuffer(); })]);
  const V = res.layout.vertices, T = res.layout.triangles;
  let o = 0; const take = (Ctor, count) => { const a = new Ctor(buf, o, count); o += count * Ctor.BYTES_PER_ELEMENT; return a; };
  const pos = take(Float32Array, V * 3), disp = take(Float32Array, V * 3), vm = take(Float32Array, V), um = take(Float32Array, V);
  const idx = take(Uint32Array, T * 3), face = take(Int32Array, T);
  const tb = res.layout.has_body ? take(Int32Array, T) : new Int32Array(T);
  const nb = res.layout.bodies || 1, vb = new Int32Array(V), ranges = [];
  for (let t = 0; t < T; t++) { const b = tb[t]; for (let k = 0; k < 3; k++) vb[idx[t * 3 + k]] = b; }
  for (let b = 0; b < nb; b++) ranges.push([-1, 0]);
  for (let t = 0; t < T; t++) { const r = ranges[tb[t]]; if (r[0] < 0) r[0] = t; r[1] = t - r[0] + 1; }
  const cen = new Float32Array(nb * 3), cnt = new Float32Array(nb);
  for (let v = 0; v < V; v++) { const b = vb[v]; cen[b * 3] += pos[v * 3]; cen[b * 3 + 1] += pos[v * 3 + 1]; cen[b * 3 + 2] += pos[v * 3 + 2]; cnt[b]++; }
  for (let b = 0; b < nb; b++) for (let k = 0; k < 3; k++) cen[b * 3 + k] /= Math.max(cnt[b], 1);
  const R = { n, summary: res.summary, layout: res.layout, pos, disp, vm, um, idx, face, tb, vb, V, T, nb, ranges, cen, modal: res.summary.type === 'modal', shape: disp, markVert: {} };
  if (R.modal && res.layout.modes) {
    const mb = await fetch(`/api/sims/${S.sid}/runs/${n}/modes`).then(r => { if (!r.ok) throw new Error('mode shapes are gone'); return r.arrayBuffer(); });
    R.modes = new Float32Array(mb); R.nModes = res.layout.modes;
  }
  if (res.summary.type === 'vibration') await VB.load(n, R);
  S.R = R; S.run = n; S.modeIdx = 0; S.hidden = new Set();
  selectMode(0, false);
}
function selectMode(i, render = true) {
  const R = S.R; if (!R?.modal) return;
  S.modeIdx = Math.max(0, Math.min(R.nModes - 1, i));
  R.shape = R.modes.subarray(S.modeIdx * R.V * 3, (S.modeIdx + 1) * R.V * 3);
  R.um = new Float32Array(R.V);
  for (let v = 0; v < R.V; v++) R.um[v] = Math.hypot(R.shape[v * 3], R.shape[v * 3 + 1], R.shape[v * 3 + 2]);
  if (render) { applyResultView(); renderRight(); }
}
function range(a) { let lo = Infinity, hi = -Infinity; for (const v of a) { if (v < lo) lo = v; if (v > hi) hi = v; } return [lo, hi]; }
function autoScale() {
  const R = S.R; if (R.modal) return 0.06 * diag;           // mode shapes are normalised to a maximum of 1
  if (R.vib) return VB.autoScale(R, diag);
  const md = R.summary.max_disp.value; return md > 1e-12 ? 0.08 * diag / md : 1;
}
function curScale() { return (S.scalePct / 50) * autoScale(); }
function explodeOffsets() {
  const R = S.R, out = new Float32Array(R.nb * 3); if (!S.explode || R.nb < 2) return out;
  const all = new THREE.Box3(); for (let b = 0; b < R.nb; b++) all.expandByPoint(new THREE.Vector3(R.cen[b * 3], R.cen[b * 3 + 1], R.cen[b * 3 + 2]));
  const c = all.getCenter(new THREE.Vector3()), k = S.explode / 100 * 1.5;
  for (let b = 0; b < R.nb; b++) for (let j = 0; j < 3; j++) out[b * 3 + j] = (R.cen[b * 3 + j] - c.getComponent(j)) * k;
  return out;
}
function buildResultMesh() {
  dropResults();
  const R = S.R; if (!R) return;
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(R.pos), 3));
  geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(R.V * 3), 3));
  geo.setIndex(new THREE.BufferAttribute(R.idx.slice(), 1));
  resMesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide }));
  scene.add(resMesh);
  // the undeformed part as a faint outline (its edges, in world position): never filled, so only legend colours cover the part
  const seg = [];
  for (const b of S.bodies) for (const e of b.data.edges) for (let i = 0; i < e.points.length - 1; i++) {
    const p = new THREE.Vector3(...e.points[i]).applyMatrix4(b.group.matrix), q = new THREE.Vector3(...e.points[i + 1]).applyMatrix4(b.group.matrix);
    seg.push(p.x, p.y, p.z, q.x, q.y, q.z);
  }
  const eg = new THREE.BufferGeometry(); eg.setAttribute('position', new THREE.Float32BufferAttribute(seg, 3));
  ghostLines = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({ color: dark ? 0xcfc8bf : 0x4b5563, transparent: true, opacity: 0.4, depthTest: false }));
  ghostLines.raycast = () => {}; ghostLines.renderOrder = 5; scene.add(ghostLines);
  applyResultView();
}
let exOff = null;
function writePositions(factor, phase) {
  const R = S.R, p = resMesh.geometry.attributes.position.array, d = R.shape;
  if (R.vib) VB.write(R, p, exOff, factor, phase);
  else for (let i = 0; i < R.V; i++) { const b = R.vb[i] * 3; for (let k = 0; k < 3; k++) p[i * 3 + k] = R.pos[i * 3 + k] + exOff[b + k] + factor * d[i * 3 + k]; }
  resMesh.geometry.attributes.position.needsUpdate = true; resMesh.geometry.computeBoundingSphere();
}
function applyIndex() {
  const R = S.R, parts = [];
  for (let b = 0; b < R.nb; b++) if (!S.hidden.has(b)) { const [s, c] = R.ranges[b]; if (c) parts.push(R.idx.subarray(s * 3, (s + c) * 3)); }
  const n = parts.reduce((a, x) => a + x.length, 0), out = new Uint32Array(n); let o = 0;
  for (const x of parts) { out.set(x, o); o += x.length; }
  resMesh.geometry.setIndex(new THREE.BufferAttribute(out, 1));
  frames.invalidate();          // a fresh index attribute starts at version 0 again: the frame check cannot see it
}
function applyResultView() {
  const R = S.R; if (!R || !resMesh) return;
  exOff = explodeOffsets();
  const sc = curScale(); writePositions(R.modal ? 0 : sc);
  applyIndex();
  const vc = R.vib ? VB.colours(R, S.vibField) : null;
  const arr = vc ? vc.arr : R.modal ? R.um : S.field === 'vm' ? R.vm : R.um, [lo, hi] = vc ? [vc.lo, vc.hi] : R.modal ? [0, 1] : range(arr), span = hi - lo || 1;
  const c = resMesh.geometry.attributes.color.array, rgb = [0, 0, 0];
  for (let i = 0; i < R.V; i++) { cmap((arr[i] - lo) / span, rgb); c[i * 3] = rgb[0]; c[i * 3 + 1] = rgb[1]; c[i * 3 + 2] = rgb[2]; }
  resMesh.geometry.attributes.color.needsUpdate = true;
  if (vc) { const mm = vc.unit === 'µm' && hi >= 1000; drawLegend(lo, mm ? hi / 1000 : hi, mm ? 'mm' : vc.unit); } else if (R.modal) drawLegend(0, 1, 'relative'); else drawLegend(lo, hi, S.field === 'vm' ? 'MPa' : 'mm');
  $('#sscalev').textContent = R.modal ? `${Math.round(S.scalePct * 2)}%` : sc >= 10 ? `x${Math.round(sc)}` : `x${fmt(sc, 2)}`;
  for (const b of S.bodies) b.group.visible = false;             // results show only the legend colours (plus the faint outline)
  ghostLines.visible = S.ghost;
}
function setMode(mode) {
  S.mode = mode;
  for (const b of document.querySelectorAll('#smodes button')) b.classList.toggle('on', b.dataset.mode === mode);
  if (S.hilite.length) { S.hilite = []; rebuildHilite(); }
  $('#sresctl').hidden = mode !== 'results'; $('#slegend').hidden = mode !== 'results'; $('#sprobe').hidden = true;
  if (mode === 'results') {
    if (!S.R) { toast('No results yet: press Run.', false); S.mode = 'setup'; return setMode('setup'); }
    if (!resMesh) buildResultMesh(); resMesh.visible = true; applyResultView(); S.active = null; rebuildGlyphs();
    $('#sfield').hidden = S.R.modal; $('#sfield').value = S.R.vib ? S.vibField : S.field; $('#sscalet').textContent = S.R.modal || S.R.vib ? 'Amplitude' : 'Deform';
    $('#sfield option[value=disp]').textContent = S.R.vib ? 'Vibration amplitude' : 'Displacement';
    $('#sfield option[value=vm]').textContent = S.R.vib ? 'Peak stress' : 'von Mises';
    $('#splay').hidden = !(S.R.modal || S.R.vib); $('#sexpl').hidden = S.R.nb < 2;
    $('#shint').textContent = S.R.modal ? 'Pick a mode on the right · the shape is relative (arbitrary scale) · wheel zooms · middle-drag rotates'
      : S.R.vib ? 'Motion is exaggerated and slowed down · click the part to probe · wheel zooms · middle-drag rotates'
      : 'Click the part to probe a value · wheel zooms · middle-drag rotates · Space: views';
  } else {
    if (resMesh) resMesh.visible = false; if (ghostLines) ghostLines.visible = false;
    for (const b of S.bodies) b.group.visible = true;
    setHint(); paintSetup();
  }
  VB.chartVisible(); renderRight(); renderRuns();
}

// ---------------------------------------------------------------- markers + probe
function projectTo(p) { const v = new THREE.Vector3(...p).project(camera); return [(v.x + 1) / 2 * vp.clientWidth, (1 - v.y) / 2 * vp.clientHeight, v.z < 1]; }
function nearestVert(point) {
  const R = S.R; let best = 0, bd = Infinity;
  for (let i = 0; i < R.V; i++) { const dx = R.pos[i * 3] - point[0], dy = R.pos[i * 3 + 1] - point[1], dz = R.pos[i * 3 + 2] - point[2], d = dx * dx + dy * dy + dz * dz; if (d < bd) { bd = d; best = i; } }
  return best;
}
function updateMarks() {
  const box = $('#smarks');
  if (S.mode !== 'results' || !S.R || S.R.modal || S.R.vib || !resMesh) { if (box.innerHTML) box.innerHTML = ''; return; }
  const R = S.R, sc = curScale(), P = resMesh.geometry.attributes.position.array;
  const items = S.field === 'vm' ? [['max', R.summary.max_vm, 'MPa', '--mk:#dc2626'], ['min', R.summary.min_vm, 'MPa', '--mk:#2563eb']]
    : [['max', R.summary.max_disp, 'mm', '--mk:#dc2626'], ['min', R.summary.min_disp, 'mm', '--mk:#2563eb']];
  if (box.children.length !== items.length) box.innerHTML = items.map(() => '<div></div>').join('');
  items.forEach(([lab, it, unit, css], i) => {
    const el = box.children[i], key = it.point.join(',');
    const vi = R.markVert[key] ?? (R.markVert[key] = nearestVert(it.point));
    const [x, y, ok] = projectTo([P[vi * 3], P[vi * 3 + 1], P[vi * 3 + 2]]);
    el.style.cssText = `left:${x}px;top:${y}px;${css};display:${ok && !S.hidden.has(R.vb[vi]) ? 'block' : 'none'}`;
    el.textContent = `${lab} ${Math.abs(it.value) < Math.abs(items[0][1].value) * 1e-3 ? 0 : fmt(it.value)} ${unit}`;
  });
}
function bodyName(i) { return S.study?.body_info?.[i]?.name || `body ${i + 1}`; }
function probe(ev) {
  const h = rayHit(ev, resMesh ? [resMesh] : []); const el = $('#sprobe');
  if (!h) { el.hidden = true; if (probeDot) probeDot.visible = false; return; }
  const R = S.R, f = h.face, tri = new THREE.Triangle(), pa = new THREE.Vector3(), pb = new THREE.Vector3(), pc = new THREE.Vector3();
  const P = resMesh.geometry.attributes.position;
  pa.fromBufferAttribute(P, f.a); pb.fromBufferAttribute(P, f.b); pc.fromBufferAttribute(P, f.c);
  const w = new THREE.Vector3(); tri.set(pa, pb, pc).getBarycoord(h.point, w);
  const mix = a => a[f.a] * w.x + a[f.b] * w.y + a[f.c] * w.z;
  const r = canvas.getBoundingClientRect(), who = R.nb > 1 ? `<br><span class="mute">${esc(bodyName(R.vb[f.a]))}</span>` : '';
  const vc = R.vib ? VB.colours(R, 'vm') : null;
  el.hidden = false; el.innerHTML = vc ? `<b>${VB.um(mix(R.um))}</b> vibration amplitude<br>${fmt(mix(vc.arr))} MPa peak stress${who}` : R.modal ? `<b>${fmt(mix(R.um), 2)}</b> relative displacement${who}`
    : `<b>${fmt(mix(R.vm))} MPa</b> von Mises<br>${fmt(mix(R.um))} mm displacement${who}`;
  el.style.left = Math.min(ev.clientX - r.left + 12, vp.clientWidth - 170) + 'px'; el.style.top = Math.max(4, ev.clientY - r.top - 40) + 'px';
  dotAt(h.point);
}
function dotAt(pt) {
  if (!probeDot) { probeDot = new THREE.Mesh(new THREE.SphereGeometry(1, 12, 8), new THREE.MeshBasicMaterial({ color: 0xffffff, depthTest: false })); probeDot.renderOrder = 20; scene.add(probeDot); }
  probeDot.visible = true; probeDot.position.copy(pt); probeDot.scale.setScalar(diag * 0.006);
}

// ---------------------------------------------------------------- canvas input
let down = null, hoverRaf = 0;
canvas.addEventListener('pointerdown', e => { if (e.button === 0) down = { x: e.clientX, y: e.clientY }; });
canvas.addEventListener('pointerup', e => {
  if (e.button !== 0 || !down) return;
  const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y) > 4; down = null; if (moved) return;
  if (S.mode === 'results') return probe(e);
  const h = rayHit(e, S.bodies.map(b => b.mesh)); if (!h) return;
  const b = S.bodies[h.object.userData.body]; pickFace(b.idx, b.faceOfTri[h.faceIndex]);
});
canvas.addEventListener('pointermove', e => {
  if (S.mode !== 'setup' || e.buttons || hoverRaf) return;
  hoverRaf = requestAnimationFrame(() => {
    hoverRaf = 0; const h = rayHit(e, S.bodies.map(b => b.mesh));
    const n = h ? { b: h.object.userData.body, f: S.bodies[h.object.userData.body].faceOfTri[h.faceIndex] } : null;
    if ((n?.b ?? -1) !== (S.hover?.b ?? -1) || (n?.f ?? -1) !== (S.hover?.f ?? -1)) { S.hover = n; paintSetup(); }
  });
});
canvas.addEventListener('pointerleave', () => { if (S.hover) { S.hover = null; if (S.mode === 'setup') paintSetup(); } });
addEventListener('keydown', e => { if (e.key === 'Escape' && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || '')) { S.active = null; renderTree(); paintSetup(); setHint(); } });
function setHint() {
  if (S.mode !== 'setup') return;
  if (VB.faceSet()) { $('#shint').textContent = 'Click faces to add or remove them · Esc stops picking'; return; }
  $('#shint').textContent = S.active ? 'Click faces to add or remove them · Esc stops picking' : 'Add a fixture or a load, then click the faces it acts on';
}

function pickFace(bi, fid) {
  if (VB.faceSet()) return VB.pickFace(bi, fid);
  let bc = S.cfg.bcs.find(b => b.id === S.active);
  if (!bc) { toast('Select a fixture or load in the left panel first (or add one), then click faces.', false); return; }
  if (bc.kind === 'gravity') { toast('Gravity acts on a whole part: choose the part in its card.', false); return; }
  const body = S.bodies[bi], info = body.info;
  if (bc.body !== info.id) {
    if (!bc.face_ids.length) { bc.body = info.id; bc.version_id = info.version_id; bc._edited = true; }
    else {                      // one fixture or load acts on one body: continue on a copy for the body that was clicked
      const nb = { ...bc, id: 'bc' + Date.now().toString(36), body: info.id, face_ids: [], face_ids_now: [], version_id: info.version_id, status: 'empty', area: 0, _edited: true };
      S.cfg.bcs.push(nb); bc = nb; S.active = nb.id;
    }
  }
  if (bc._edited !== true) { bc.face_ids = [...(bc.face_ids_now || bc.face_ids || [])]; bc._edited = true; }
  bc.face_ids = bc.face_ids.includes(fid) ? bc.face_ids.filter(x => x !== fid) : [...bc.face_ids, fid].sort((a, b) => a - b);
  bc.version_id = info.version_id; bc.status = 'exact';
  touch(); renderTree(); paintSetup(); renderRight();
}

// ---------------------------------------------------------------- study <-> cfg, saving
function cfgFromStudy(st) {
  return { name: st.name, type: st.type, bodies: JSON.parse(JSON.stringify(st.bodies)), gravity: JSON.parse(JSON.stringify(st.gravity)), mesh: { ...st.mesh },
    contacts: { ...(st.contacts_cfg || { tol: 0.05, fragment: true, off: [], allow_interference: false }) }, modal: { ...(st.modal || { modes: 6 }) }, mates: { ...(st.mates_cfg || {}) }, vib: VB.cfgFrom(st),
    bcs: st.bcs.map(b => ({ ...b, face_ids: [...(b.face_ids_now || b.face_ids || [])], version_id: (st.body_info?.find(x => x.id === b.body)?.version_id) ?? b.version_id,
      _edited: false, _stored: b.face_ids })) };
}
function payload() {
  const vib = VB.payload();
  return { ...(vib ? { vib } : {}), name: S.cfg.name, type: S.cfg.type, bodies: S.cfg.bodies, gravity: S.cfg.gravity, mesh: S.cfg.mesh, contacts: S.cfg.contacts, modal: S.cfg.modal, mates: S.cfg.mates,
    bcs: S.cfg.bcs.map(b => { const o = { id: b.id, kind: b.kind, name: b.name, body: b.body, magnitude: b.magnitude, dir: b.dir };
      for (const k of ['phase', 'stiffness', 'damping', 'basis', 'cog', 'axis']) if (b[k] != null && b[k] !== '') o[k] = b[k];
      if (b._edited) { o.face_ids = b.face_ids; o.version_id = b.version_id; } return o; }) };
}
let saveT = null;
function setSave(t) { $('#savestate').textContent = t; }
function touch() { S.dirty = true; setSave('Unsaved changes'); clearTimeout(saveT); saveT = setTimeout(save, 700); }
async function save() {
  clearTimeout(saveT);
  if (!S.dirty || S.saving) { if (!S.dirty) setSave('Saved'); return; }
  S.saving = true; S.dirty = false; setSave('Saving…');
  try {
    const st = await api(`/api/sims/${S.sid}`, { method: 'PATCH', body: payload() });
    if (S.dirty) { S.study.updated = st.updated; saveT = setTimeout(save, 200); }
    else { await absorb(st); setSave('Saved'); }
  } catch (e) { S.dirty = true; setSave('Not saved'); toast(e.message); return false; }
  finally { S.saving = false; }
}
window.cladLeave = async () => {          // the desktop app, before a header link leaves (appwindow.js): save, or stay
  while (S.dirty || S.saving) {
    if (S.saving) await new Promise(r => setTimeout(r, 50));
    else if (await save() === false) { toast(`Not saved, so this page stays open. ${$('#toast').textContent}`); return false; }
  }
  return true;
};
async function absorb(st) {      // adopt the server's canonical study (statuses, areas, contacts) without disturbing a focused input
  const keepActive = S.active;
  S.study = st; S.cfg = cfgFromStudy(st); S.active = S.cfg.bcs.some(b => b.id === keepActive) || VB.faceSet(keepActive) ? keepActive : null;
  const changed = await loadBodies().catch(() => false);
  const typing = document.activeElement && document.activeElement.closest?.('#stree') && /INPUT|SELECT/.test(document.activeElement.tagName);
  if (!typing) renderTree(); else VB.renderSources();
  renderCrumb(); renderRight(); renderRuns();
  if (S.mode === 'setup') paintSetup(); else if (changed) { dropResults(); S.R = null; setMode('setup'); }
}

// ---------------------------------------------------------------- left panel
const matKey = b => b.material?.key || 'PLA';
function matFull(b) {
  const m = b.material || {}, base = S.materials[m.key] || {};
  return { ...base, ...Object.fromEntries(Object.entries(m).filter(([, v]) => v != null)) };
}
function matEditor(b) {
  const mf = matFull(b);
  return `<div class="fld" data-body="${esc(b.id)}"><span>Material</span><select data-m="key">${S.mats.map(m => `<option value="${m.key}" ${m.key === matKey(b) ? 'selected' : ''}>${esc(m.name)}</option>`).join('')}</select>
    <span>E (MPa)</span><input data-m="E" type="number" step="any" value="${mf.E ?? ''}">
    <span>Poisson</span><input data-m="nu" type="number" step="0.01" value="${mf.nu ?? ''}">
    <span>Density (g/cm3)</span><input data-m="density" type="number" step="any" value="${mf.density ?? ''}">
    <span>${mf.printed ? 'Tensile strength' : 'Yield strength'} (MPa)</span><input data-m="strength" type="number" step="any" value="${mf.strength ?? ''}">
    ${mf.printed ? `<span title="Printed parts are weaker than the datasheet: strength is multiplied by this factor">Print knock-down</span><input data-m="knockdown" type="number" step="0.05" min="0.05" max="1" value="${mf.knockdown ?? 0.5}">` : ''}</div>`;
}
function bindMat(root) {
  for (const box of root.querySelectorAll('[data-body]')) {
    const b = S.cfg.bodies.find(x => x.id === box.dataset.body); if (!b) continue;
    box.querySelector('[data-m=key]').onchange = e => { const m = S.materials[e.target.value]; b.material = { key: e.target.value, ...(m.printed ? { knockdown: m.knockdown } : {}) }; touch(); renderTree(); renderRight(); };
    for (const inp of box.querySelectorAll('input[data-m]')) inp.oninput = e => { const v = parseFloat(e.target.value); if (isFinite(v)) { b.material[inp.dataset.m] = v; touch(); } };
  }
}
const instById = id => S.assembly.find(i => i.id === id);
const nextBodyId = () => { let n = S.cfg.bodies.length + 1; const ids = new Set(S.cfg.bodies.map(b => b.id)); while (ids.has('b' + n)) n++; return 'b' + n; };
async function setBodies(list) {
  const keep = new Set(list.map(b => b.id)), lost = S.cfg.bcs.filter(b => !keep.has(b.body));
  if (lost.length && !await ask(`${lost.length} fixture/load${lost.length > 1 ? 's' : ''} on removed bodies will be deleted. Continue?`, { ok: 'Delete', danger: true })) return renderTree();
  S.cfg.bodies = list; S.cfg.bcs = S.cfg.bcs.filter(b => keep.has(b.body)); VB.dropBodies(keep); if (!S.cfg.bcs.some(b => b.id === S.active) && !VB.faceSet()) S.active = null;
  touch(); renderTree();
}
function renderBodies() {
  const cfg = S.cfg, st = S.study, bi = st.body_info || [];
  const hasAsm = S.assembly.length > 0, single = cfg.bodies.length === 1 && cfg.bodies[0].instance == null;
  $('#bodybtns').innerHTML = hasAsm ? `<button id="ball" title="Use every instance of the assembly as a body">Whole assembly</button>${single ? '' : '<button id="bone" title="Only the first part, as modelled">One part</button>'}` : '';
  const sharedSel = S.mats.map(m => `<option value="${m.key}">${esc(m.name)}</option>`).join('');
  if (single) {
    const b0 = cfg.bodies[0];
    $('#bodybox').innerHTML = `<div><b>${esc(st.part.name)}</b> <span class="mute">${st.version ? 'now v' + st.version.num : ''}</span></div>
      <div class="fld"><span>Version</span><select id="bver"><option value="latest">Latest (follows rebuilds)</option>
      ${S.versions.map(v => `<option value="${v.id}">v${v.num} only</option>`).join('')}</select></div>${matEditor(b0)}`;
    $('#bver').value = String(b0.version ?? 'latest');
    $('#bver').onchange = e => { b0.version = e.target.value === 'latest' ? 'latest' : +e.target.value; touch(); reloadVersion(); };
    bindMat($('#bodybox'));
  } else {
    const on = new Map(cfg.bodies.map(b => [b.instance, b]));
    const rows = S.assembly.map(i => {
      const b = on.get(i.id), info = b && bi.find(x => x.id === b.id), est = info?.est;
      return `<div class="brow ${b ? '' : 'off'} ${b && S.expand === b.id ? 'on' : ''}" data-inst="${i.id}">
        <input type="checkbox" ${b ? 'checked' : ''} title="Include in the study"><span class="nm" title="${esc(i.name)} (${esc(i.part_name)})">${esc(i.name)}</span>
        ${b ? `<span class="est" title="Estimated elements">${est ? kfmt(est.elements) : ''}</span><select data-bm title="Material">${S.mats.map(m => `<option value="${m.key}" ${m.key === matKey(b) ? 'selected' : ''}>${esc(m.key)}</option>`).join('')}</select>` : ''}</div>
        ${b && S.expand === b.id ? `<div class="bitem" style="margin-top:3px">${matEditor(b)}</div>` : ''}`;
    }).join('');
    const est = st.estimate;
    $('#bodybox').innerHTML = `<div class="row mini" style="margin:2px 0 4px"><span class="mute grow">Same material for all</span><select id="bmall"><option value="">...</option>${sharedSel}</select></div>
      <div class="bodylist">${rows}</div>
      ${est ? `<div class="mini mute" style="margin-top:6px">${cfg.bodies.length} bodies · about ${kfmt(est.elements)} elements, ${kfmt(est.dof)} DOF, ~${est.mem_mb} MB. Drop small parts (bolts, screws) to save memory.</div>` : ''}`;
    $('#bmall').onchange = e => { if (!e.target.value) return; const m = S.materials[e.target.value]; for (const b of cfg.bodies) b.material = { key: m.key, ...(m.printed ? { knockdown: m.knockdown } : {}) }; touch(); renderTree(); renderRight(); };
    for (const row of $('#bodybox').querySelectorAll('.brow')) {
      const inst = instById(+row.dataset.inst);
      row.querySelector('input').onchange = e => {
        if (e.target.checked) {
          const first = cfg.bodies[0], mat = first ? JSON.parse(JSON.stringify(first.material)) : { key: 'PLA', knockdown: 0.5 };
          setBodies([...cfg.bodies, { id: nextBodyId(), part: inst.part, version: 'latest', instance: inst.id, material: mat }]);
        } else {
          if (cfg.bodies.length === 1) { toast('A study needs at least one body.', false); e.target.checked = true; return; }
          setBodies(cfg.bodies.filter(b => b.instance !== inst.id));
        }
      };
      const sel = row.querySelector('[data-bm]');
      if (sel) sel.onchange = e => { const b = on.get(inst.id), m = S.materials[e.target.value]; b.material = { key: m.key, ...(m.printed ? { knockdown: m.knockdown } : {}) }; touch(); renderTree(); renderRight(); };
      row.querySelector('.nm').onclick = () => { const b = on.get(inst.id); if (b) { S.expand = S.expand === b.id ? null : b.id; renderTree(); } };
    }
    bindMat($('#bodybox'));
  }
  const ball = $('#ball'), bone = $('#bone');
  if (ball) ball.onclick = () => {
    const first = cfg.bodies[0], mat = JSON.parse(JSON.stringify(first.material)), ids = new Map(cfg.bodies.map(b => [b.instance, b.id]));
    const keepPart = cfg.bodies.length === 1 && first.instance == null ? first.part : null;
    let used = new Set(), list = S.assembly.map(i => {
      let id = ids.get(i.id); if (!id && keepPart && i.part === keepPart && !used.has('b1')) id = first.id;
      if (id) used.add(id); return { id, part: i.part, version: 'latest', instance: i.id, material: mat };
    });
    let n = 1; const taken = new Set(list.map(b => b.id).filter(Boolean));
    for (const b of list) if (!b.id) { while (taken.has('b' + n)) n++; b.id = 'b' + n; taken.add(b.id); }
    setBodies(list);
  };
  if (bone) bone.onclick = () => { const first = cfg.bodies[0]; setBodies([{ id: first.id, part: first.part, version: 'latest', instance: null, material: first.material }]); };
}
function renderContacts() {
  const st = S.study, cfg = S.cfg, show = multi();
  $('#s-contacts').hidden = !show; if (!show) return;
  const lab = Object.fromEntries((st.body_info || []).map(b => [b.id, b.name])), cs = st.contacts || [];
  const nj = cs.filter(c => c.enabled && c.mate?.joint).length;
  $('#contactnote').textContent = cs.length ? `${cs.filter(c => c.enabled).length - nj}/${cs.length} bonded${nj ? `, ${nj} joint${nj > 1 ? 's' : ''}` : ''}` : '';
  const mateOf = id => (st.mates || []).find(m => m.id === id);
  const mateSel = c => {
    if (!c.mate || c.mate.types.every(t => t === 'fastened')) return '';
    const m = mateOf(c.mate.ids.find(i => mateOf(i)?.type !== 'fastened') ?? c.mate.ids[0]); if (!m) return '';
    const vib = cfg.type === 'vibration', cur = cfg.mates[m.id] || (!vib ? 'free' : cfg.vib.joints[m.id] ? 'spring' : 'locked');
    return `<select class="mt" data-mate="${m.id}" title="${esc(m.type)} mate: free keeps it free to ${esc(m.free)} (a joint); locked or at limit bonds the faces like a fastened mate${m.note ? '. ' + esc(m.note) : ''}">
      <option value="free" ${cur === 'free' ? 'selected' : ''}>${esc(m.type)}: free</option><option value="locked" ${cur === 'locked' ? 'selected' : ''}>locked</option>
      <option value="at_limit" ${cur === 'at_limit' ? 'selected' : ''} ${m.has_limits ? '' : 'disabled'}>at limit</option>${vib ? `<option value="spring" ${cur === 'spring' ? 'selected' : ''}>spring</option>` : ''}</select>`;
  };
  // a vibration study's checks also hold what is missing in the setup; that is listed on the right, not under the contacts
  const flags = (st.checks || []).filter(t => cfg.type !== 'vibration' || !/^Add a (point|load|fixture)|pick (its|the) faces|vibration settings/i.test(t)).map(t => `<div class="flag ${/overlap|rigid|connection/.test(t) ? 'bad' : ''}">${esc(t)}</div>`).join('');
  $('#contactbox').innerHTML = `${cs.map(c => `<div class="crow ${c.enabled ? '' : 'off'}" data-id="${esc(c.id)}" data-a="${esc(c.a)}" data-fa="${c.fa}" data-b="${esc(c.b)}" data-fb="${c.fb}">
      <input type="checkbox" ${c.enabled ? 'checked' : ''} title="Bonded: the faces move together. Off: they do not touch in this study."><span class="t" title="${esc(lab[c.a])} face ${c.fa} and ${esc(lab[c.b])} face ${c.fb}">${esc(lab[c.a])} f${c.fa} &harr; ${esc(lab[c.b])} f${c.fb}</span><span class="mute">${fmt(c.area, 3)} mm&sup2;</span>${mateSel(c)}</div>`).join('')
      || '<div class="mute mini">Nothing touches: every body needs a contact to a fixed body (or add a fixture on it).</div>'}
    ${flags}
    <div class="fld" style="margin-top:8px"><span title="Faces closer than this and overlapping count as touching">Tolerance (mm)</span><input id="ctol" type="number" step="0.01" min="0.001" value="${cfg.contacts.tol}">
    <span title="Fuse the bodies into ONE conforming mesh (robust and exact for bonded contact). Off: mesh them separately and tie the faces with equations">One fused mesh</span><input id="cfrag" type="checkbox" ${cfg.contacts.fragment ? 'checked' : ''}>
    ${(st.interference || []).length ? `<span title="Overlapping volumes are treated as bonded and belong to the first body">Allow overlap</span><input id="cover" type="checkbox" ${cfg.contacts.allow_interference ? 'checked' : ''}>` : ''}</div>`;
  for (const row of $('#contactbox').querySelectorAll('.crow')) {
    row.querySelector('input').onchange = e => {
      const off = new Set(cfg.contacts.off); e.target.checked ? off.delete(row.dataset.id) : off.add(row.dataset.id);
      cfg.contacts.off = [...off]; touch();
    };
    const sel = row.querySelector('select.mt');
    if (sel) sel.onchange = e => { if (e.target.value === 'free' && cfg.type !== 'vibration') delete cfg.mates[sel.dataset.mate]; else cfg.mates[sel.dataset.mate] = e.target.value; touch(); VB.renderSetup(); };
    row.onmouseenter = () => { S.hilite = [{ b: bodyIndexOf(row.dataset.a), f: +row.dataset.fa }, { b: bodyIndexOf(row.dataset.b), f: +row.dataset.fb }]; rebuildHilite(); };
    row.onmouseleave = () => { S.hilite = []; rebuildHilite(); };
  }
  $('#ctol').oninput = e => { const v = parseFloat(e.target.value); if (isFinite(v) && v > 0) { cfg.contacts.tol = v; touch(); } };
  $('#cfrag').onchange = e => { cfg.contacts.fragment = e.target.checked; touch(); };
  if ($('#cover')) $('#cover').onchange = e => { cfg.contacts.allow_interference = e.target.checked; touch(); };
}
function bodySel(bc) {
  if (!multi()) return '';
  return `<span>Body</span><select data-f="body">${(S.study.body_info || []).map(b => `<option value="${esc(b.id)}" ${b.id === bc.body ? 'selected' : ''}>${esc(b.name)}</option>`).join('')}</select>`;
}
function bcHtml(bc) {
  const on = bc.id === S.active, n = bc.face_ids.length, gr = bc.kind === 'gravity';
  const badge = bc.status === 'weak' ? '<span class="badge weak" title="The geometry changed: pick the faces again">changed</span>' : bc.status === 'lost' ? '<span class="badge lost">gone</span>' : bc.status === 'moved' ? '<span class="badge moved" title="Followed the rebuilt geometry">moved</span>' : '';
  let body = '';
  if (on || gr) {
    body = `<div class="bd"><span>Name</span><input data-f="name" value="${esc(bc.name)}" maxlength="60">${bodySel(bc)}`;
    const own = VB.bcBody(bc);
    if (bc.kind === 'force') {
      const d = bc.dir?.mode || 'normal_in';
      body += `${own ?? `<span>Force (N)</span><input data-f="magnitude" type="number" step="any" min="0" value="${bc.magnitude ?? 10}">`}
        <span>Direction</span><select data-f="dirmode"><option value="normal_in" ${d === 'normal_in' ? 'selected' : ''}>Into the face (push)</option><option value="normal_out" ${d === 'normal_out' ? 'selected' : ''}>Out of the face (pull)</option><option value="vector" ${d === 'vector' ? 'selected' : ''}>Vector</option></select>`;
      if (d === 'vector') body += `<span>x y z</span><span class="row" style="gap:3px">${[0, 1, 2].map(i => `<input data-f="vec${i}" type="number" step="any" value="${(bc.dir.vec || [0, 0, -1])[i]}">`).join('')}</span>`;
    } else if (bc.kind === 'pressure') {
      body += `<span>Pressure (MPa)</span><input data-f="magnitude" type="number" step="any" min="0" value="${bc.magnitude ?? 1}">
        <span class="full mute">Pushes into the faces (positive = compression)</span>`;
    } else if (gr) {
      body += `<span>Direction</span><select data-f="gdir">${Object.keys(GRAV_DIRS).map(k => `<option ${k === gravKey(bc.dir?.vec) ? 'selected' : ''}>${k}</option>`).join('')}</select>
        <span>Factor (x g)</span><input data-f="magnitude" type="number" step="any" min="0" value="${bc.magnitude ?? 1}"><span class="full mute">The weight of this whole part only.</span>`;
    } else if (own) body += own;
    if (!gr) body += `<div class="full pickrow"><span class="mute">${n} face${n === 1 ? '' : 's'} (${fmt(bc.area, 4)} mm2)</span><span class="grow"></span><button data-act="clear">Clear faces</button></div>
      ${bc.status === 'weak' || bc.status === 'lost' ? '<div class="full warn">Its geometry changed since you picked it. Click the faces again.</div>' : ''}`;
    body += '</div>';
  }
  const who = multi() ? ` <span class="mute mini">${esc((S.study.body_info || []).find(b => b.id === bc.body)?.name || '')}</span>` : '';
  return `<div class="bitem ${on ? 'on' : ''}" data-id="${esc(bc.id)}"><div class="hd"><i class="sw ${bc.kind === 'gravity' ? 'pressure' : bc.kind}" style="${gr ? 'background:#0ea5e9' : ''}"></i><span class="nm">${esc(bc.name)}</span>${who}
    <span class="mute mini">${gr ? '' : n ? n + ' face' + (n === 1 ? '' : 's') : '<span class="bad">no faces</span>'}</span>${badge}<button class="x" data-act="del" title="Remove" aria-label="Remove">${icon('x')}</button></div>${body}</div>`;
}
function renderTree() {
  const st = S.study, cfg = S.cfg; if (!st || !cfg) return;
  $('#sname').value = cfg.name;
  for (const b of document.querySelectorAll('#stype button')) b.classList.toggle('on', b.dataset.type === cfg.type);
  renderBodies(); renderContacts();
  const list = kinds => cfg.bcs.filter(b => kinds.includes(b.kind)).map(bcHtml).join('') || '<div class="mute mini">None yet</div>';
  const vib = cfg.type === 'vibration';       // vibration-only items stay visible in other types, so that they can be removed
  $('#fixlist').innerHTML = list(['fixed']); $('#loadlist').innerHTML = list(['force', 'pressure', 'unbalance', 'torque', ...(vib ? [] : ['gravity', 'mass'])]);
  $('#masslist').innerHTML = vib ? list(['mass']) : '';
  const modal = cfg.type === 'modal';
  $('#s-load').classList.toggle('dim', modal); $('#loadnote').hidden = !modal;
  $('#freenote').hidden = !(modal && !cfg.bcs.some(b => b.kind === 'fixed'));
  $('#freenote').textContent = 'No fixture: free-free modes. The 6 rigid-body modes near 0 Hz are skipped and labelled.';
  $('#addforce').disabled = $('#addpress').disabled = modal;
  $('#gravbox').innerHTML = `<label class="row mini" style="margin-top:8px"><input type="checkbox" id="gon" ${cfg.gravity.on ? 'checked' : ''} ${modal ? 'disabled' : ''}> Gravity on all
    <select id="gdir" ${cfg.gravity.on && !modal ? '' : 'disabled'}>${Object.keys(GRAV_DIRS).map(k => `<option>${k}</option>`).join('')}</select></label>
    ${multi() ? `<div class="row mini" style="margin-top:6px"><button id="addgrav" ${modal ? 'disabled' : ''} title="The weight of one whole part only">+ Weight of a part</button></div>` : ''}`;
  $('#gdir').value = gravKey(cfg.gravity.dir);
  $('#gon').onchange = e => { cfg.gravity.on = e.target.checked; $('#gdir').disabled = !e.target.checked; touch(); renderRight(); };
  $('#gdir').onchange = e => { cfg.gravity.dir = GRAV_DIRS[e.target.value]; touch(); };
  if ($('#addgrav')) $('#addgrav').onclick = () => addBc('gravity');
  $('#meshbox').innerHTML = `<div class="fld"><span>Detail</span><select id="mlevel"><option value="coarse">Coarse (fast)</option><option value="medium">Medium</option><option value="fine">Fine (slow)</option></select>
    <span title="Overrides the automatic element size">Element size (mm)</span><input id="msize" type="number" step="any" min="0" placeholder="auto" value="${cfg.mesh.size ?? ''}"></div>
    <div class="mute mini" style="margin-top:4px">Quadratic tetrahedra. Smaller elements are more accurate and slower.</div>`;
  $('#mlevel').value = cfg.mesh.level;
  $('#mlevel').onchange = e => { cfg.mesh.level = e.target.value; touch(); };
  $('#msize').oninput = e => { const v = parseFloat(e.target.value); cfg.mesh.size = isFinite(v) && v > 0 ? v : null; touch(); };
  VB.renderSetup(); VB.renderRounds(); $('#sim').classList.toggle('vib', vib || !!(S.mode === 'results' && S.R?.vib));
  $('#s-modal').hidden = !modal;
  $('#modalbox').innerHTML = `<div class="fld"><span>Number of modes</span><input id="mmodes" type="number" min="1" max="20" step="1" value="${cfg.modal.modes ?? 6}">
    <span title="Optional frequency window">From (Hz)</span><input id="mfmin" type="number" min="0" step="any" placeholder="0" value="${cfg.modal.fmin ?? ''}">
    <span>To (Hz)</span><input id="mfmax" type="number" min="0" step="any" placeholder="no limit" value="${cfg.modal.fmax ?? ''}"></div>`;
  $('#mmodes').oninput = e => { const v = parseInt(e.target.value); if (v >= 1 && v <= 20) { cfg.modal.modes = v; touch(); } };
  $('#mfmin').oninput = e => { const v = parseFloat(e.target.value); cfg.modal.fmin = isFinite(v) && v > 0 ? v : null; touch(); };
  $('#mfmax').oninput = e => { const v = parseFloat(e.target.value); cfg.modal.fmax = isFinite(v) && v > 0 ? v : null; touch(); };
  renderRuns();
}
function bcEvents(root) {
  root.onclick = e => {
    const it = e.target.closest('.bitem'); if (!it) return;
    const bc = S.cfg.bcs.find(b => b.id === it.dataset.id); if (!bc) return;
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'del') { S.cfg.bcs = S.cfg.bcs.filter(b => b !== bc); if (S.active === bc.id) S.active = null; touch(); renderTree(); paintSetup(); renderRight(); return; }
    if (act === 'clear') { bc.face_ids = []; bc._edited = true; bc.version_id = bodyInfo(bc.body)?.version_id ?? bc.version_id; touch(); renderTree(); paintSetup(); renderRight(); return; }
    if (e.target.closest('.hd')) { S.active = S.active === bc.id ? null : bc.id; if (S.mode !== 'setup') setMode('setup'); renderTree(); paintSetup(); setHint(); }
  };
  root.onchange = root.oninput = e => {
    const it = e.target.closest('.bitem'), f = e.target.dataset.f; if (!it || !f) return;
    const bc = S.cfg.bcs.find(b => b.id === it.dataset.id);
    if (VB.bcInput(bc, f, e)) return;
    if (f === 'name') { bc.name = e.target.value; it.querySelector('.nm').textContent = bc.name; }
    else if (f === 'magnitude') { const v = parseFloat(e.target.value); if (isFinite(v) && v > 0) bc.magnitude = v; else return; }
    else if (f === 'body') { bc.body = e.target.value; bc.face_ids = []; bc._edited = true; bc.version_id = bodyInfo(bc.body)?.version_id ?? bc.version_id; touch(); renderTree(); paintSetup(); renderRight(); return; }
    else if (f === 'gdir') { bc.dir = { mode: 'vector', vec: GRAV_DIRS[e.target.value] }; touch(); rebuildGlyphs(); return; }
    else if (f === 'dirmode') { bc.dir = { mode: e.target.value, ...(e.target.value === 'vector' ? { vec: bc.dir?.vec || [0, 0, -1] } : {}) }; touch(); renderTree(); rebuildGlyphs(); return; }
    else if (f.startsWith('vec')) { bc.dir = { mode: 'vector', vec: bc.dir?.vec || [0, 0, -1] }; const v = parseFloat(e.target.value); if (isFinite(v)) bc.dir.vec[+f[3]] = v; rebuildGlyphs(); }
    touch();
  };
}
const bodyInfo = id => (S.study.body_info || []).find(b => b.id === id);
bcEvents($('#fixlist')); bcEvents($('#loadlist')); bcEvents($('#masslist'));
function addBc(kind) {
  const names = { fixed: 'Fixture', force: 'Force', pressure: 'Pressure', gravity: 'Weight', mass: 'Mass', unbalance: 'Unbalance', torque: 'Torque' };
  const n = S.cfg.bcs.filter(b => b.kind === kind).length + 1, body = S.cfg.bodies[0].id, bi = bodyInfo(body);
  const bc = { id: 'bc' + Date.now().toString(36), kind, name: `${names[kind]} ${n}`, body, face_ids: [], face_ids_now: [], version_id: bi?.version_id, status: kind === 'gravity' ? 'exact' : 'empty', area: 0, _edited: true };
  if (kind === 'force') { bc.magnitude = 10; bc.dir = { mode: 'normal_in' }; } if (kind === 'pressure') bc.magnitude = 1;
  if (kind === 'gravity') { bc.magnitude = 1; bc.dir = { mode: 'vector', vec: [0, 0, -1] }; }
  if (kind in VIB_BC) VB.newBc(bc, kind);
  S.cfg.bcs.push(bc); S.active = bc.id; if (S.mode !== 'setup') setMode('setup');
  touch(); renderTree(); paintSetup(); setHint(); renderRight();
}
$('#addfix').onclick = () => addBc('fixed'); $('#addforce').onclick = () => addBc('force'); $('#addpress').onclick = () => addBc('pressure');
$('#addunb').onclick = () => addBc('unbalance'); $('#addtorque').onclick = () => addBc('torque'); $('#addmass').onclick = () => addBc('mass');
$('#sname').oninput = e => { S.cfg.name = e.target.value; touch(); renderCrumb(); };
for (const b of document.querySelectorAll('#stype button')) b.onclick = () => {
  if (S.cfg.type === b.dataset.type) return;
  S.cfg.type = b.dataset.type; S.study.type = S.cfg.type; S.active = null; touch(); renderTree(); renderRight(); if (S.mode === 'setup') { paintSetup(); setHint(); }
  if (VB.isVib()) VB.loadRounds();
};

function runBrief(r) {
  if (r.type === 'modal') return r.freq1 != null ? `<span title="First natural frequency">${fmt(r.freq1, 4)} Hz</span>` : '';
  if (r.type === 'vibration') return VB.brief(r);
  return r.safety_factor != null ? `<span title="Safety factor">SF ${fmt(r.safety_factor, 3)}</span>` : '';
}
function renderRuns() {
  const runs = S.study.runs || [];
  $('#runlist').innerHTML = runs.map(r => `<div class="runitem ${S.run === r.n && S.mode === 'results' ? 'on' : ''}" data-n="${r.n}">
    <b>#${r.n}</b><span class="st ${r.status}">${LABEL[r.status] || r.status}</span><span class="mute">${r.type === 'modal' ? 'modal ' : r.type === 'vibration' ? 'vibration ' : ''}v${r.version_num}${r.bodies > 1 && r.type !== 'vibration' ? ' · ' + r.bodies + ' bodies' : ''}</span>
    <span class="grow"></span>${runBrief(r)}<button class="del" title="Delete this run and its results" ${LIVE.includes(r.status) ? 'disabled' : ''}>${icon('x')}</button></div>`).join('') || '<div class="mute mini">No runs yet</div>';
  for (const el of $('#runlist').children) if (el.dataset?.n) {
    el.onclick = e => { if (e.target.closest('.del')) return; openRun(+el.dataset.n); };
    el.querySelector('.del').onclick = () => deleteRun(+el.dataset.n);
  }
}
async function deleteRun(n) {
  if (!await ask(`Delete run #${n} and its results?`, { ok: 'Delete', danger: true })) return;
  try {
    await api(`/api/sims/${S.sid}/runs/${n}`, { method: 'DELETE' });
    if (S.run === n) { S.R = null; S.run = null; dropResults(); if (S.mode === 'results') setMode('setup'); $('#r-log').hidden = true; }
    await refreshStudy(); toast(`Run #${n} deleted`, false);
  } catch (e) { toast(e.message); }
}
async function openRun(n) {
  const r = S.study.runs.find(x => x.n === n); if (!r) return;
  if (r.status !== 'done') { S.run = n; renderRight(); renderRuns(); showLog(n); return; }
  try {
    await loadResults(n); buildResultMesh(); setMode('results'); renderRuns(); nav.fit(false);
  } catch (e) { toast(e.message); }
}

// ---------------------------------------------------------------- right panel
function problems() {
  if (VB.isVib()) return VB.problems();
  const out = [], bcs = S.cfg.bcs, modal = S.cfg.type === 'modal';
  if (!modal) {
    if (!bcs.some(b => b.kind === 'fixed')) out.push('Add a fixture (a support).');
    if (!bcs.some(b => b.kind !== 'fixed') && !S.cfg.gravity.on) out.push('Add a load or turn on gravity.');
    const fx = new Set(bcs.filter(b => b.kind === 'fixed').map(b => b.body + ':' + b.face_ids.join(',')));
    for (const b of bcs) if (b.kind !== 'fixed' && b.kind !== 'gravity' && b.face_ids.some(f => bcs.some(x => x.kind === 'fixed' && x.body === b.body && x.face_ids.includes(f)))) out.push(`${b.name}: acts on a face that is also fixed.`);
  }
  for (const b of bcs) {
    if (b.kind === 'gravity' || (modal && b.kind !== 'fixed')) continue;
    if (!b.face_ids.length) out.push(`${b.name}: pick its faces.`); else if (b.status === 'weak' || b.status === 'lost') out.push(`${b.name}: pick its faces again (the geometry changed).`);
  }
  for (const c of S.study.checks || []) out.push(c);
  return out;
}
function singularityHtml(s) { const q = s.quality; return q ? `<div class="hint ${q.singular ? 'sing' : ''}">${esc(q.hint.charAt(0).toUpperCase() + q.hint.slice(1))}.</div>` : ''; }
function bodyTable(s) {
  if ((s.bodies || []).length < 2) return '';
  const R = S.R, weakest = s.weakest?.body;
  return `<h4>Bodies</h4><table class="btab"><tr><th></th><th>Body</th><th>Max vM</th><th>Disp</th><th>SF</th></tr>${s.bodies.map((b, i) => `<tr class="${b.id === weakest ? 'weak' : ''}" data-i="${i}">
    <td><button class="eye ${S.hidden.has(i) ? '' : 'on'}" data-eye="${i}" title="Show or hide this body (double-click: show only this one)">${icon(S.hidden.has(i) ? 'eye-off' : 'eye')}</button></td>
    <td title="${esc(b.part)} · ${esc(b.material)}${b.id === weakest ? ' · weakest' : ''}">${esc(b.name)}</td><td>${fmt(b.max_vm.value, 3)}</td><td>${fmt(b.max_disp.value, 3)}</td><td>${b.safety_factor == null ? '-' : fmt(b.safety_factor, 3)}</td></tr>`).join('')}</table>
    <div class="mini mute" style="margin-top:4px">Stress at the interface of two different materials is averaged.</div>`;
}
function renderRight() {
  const st = S.study, card = $('#r-card'); if (!st) return;
  const live = (st.runs || []).find(r => LIVE.includes(r.status));
  $('#runbtn').disabled = !!live || (S.solver && !S.solver.solver_available);
  $('#cancelbtn').hidden = !live; $('#runbtn').hidden = !!live;
  let h = '';
  const changed = st.part_changed ? `<div class="changed">A part changed since the last run. <button id="rerun" class="primary" style="margin-left:6px">Re-run</button></div>` : '';
  const viewing = S.mode === 'results' && S.R && S.run === S.R.n ? S.R : null;
  if (live) {
    h = `<h3>Running</h3><div><b>Run #${live.n}</b> <span class="st ${live.status}">${LABEL[live.status]}</span></div><div class="mute mini" style="margin-top:6px">${live.status === 'queued' ? 'Waiting for another simulation to finish.' : 'This can take a minute for fine meshes.'}</div>`;
  } else if (viewing && viewing.vib) {
    const s = viewing.summary;
    h = VB.card(viewing, `<div class="kv"><span>Mesh</span><span>${s.mesh.elements} elements${s.mesh.mode === 'tie' ? ' (tied contacts)' : ''}</span><span>Solve time</span><span>${fmt(s.timings?.solve_s, 3)} s (total ${fmt(s.timings?.total_s, 3)} s)</span></div>${bodyList(s)}${changed}`);
  } else if (viewing && viewing.modal) {
    const s = viewing.summary;
    h = `<h3>Modes of run #${viewing.n}</h3>
      <div class="note mini">${s.free_free ? esc(s.rigid_note) + '.' : 'Fixtures are rigid.'} The colour shows the relative displacement of the mode; its scale is arbitrary.</div>
      <div class="mlist">${s.modes.map((m, i) => `<div class="mrow ${i === S.modeIdx ? 'on' : ''}" data-mode="${i}"><b>${m.n}</b><span class="hz">${fmt(m.freq, 5)} Hz</span><span class="grow"></span>
        <span class="mute" title="Effective mass fraction in x / y / z">${m.eff_mass_frac ? m.eff_mass_frac.map(x => Math.round(x * 100)).join(' / ') + ' %' : ''}</span></div>`).join('')}</div>
      <div class="kv"><span>Mesh</span><span>${s.mesh.elements} elements${s.mesh.mode === 'tie' ? ' (tied contacts)' : ''}</span><span>Solve time</span><span>${fmt(s.timings?.solve_s, 3)} s (total ${fmt(s.timings?.total_s, 3)} s)</span></div>
      <div class="note">${esc(s.caveat)}</div>${bodyList(s)}${changed}`;
  } else if (viewing) {
    const s = viewing.summary, sf = s.safety_factor, cls = sf == null ? '' : sf >= 2 ? 'ok' : sf >= 1 ? 'warn' : 'bad';
    const wk = s.weakest && (s.bodies || []).length > 1 ? ` (weakest body: ${esc(s.weakest.name)})` : '';
    h = `<h3>Results of run #${viewing.n}</h3>
      <div class="sf ${cls}" title="Safety factor = strength x knock-down / max von Mises">${sf == null ? 'n/a' : fmt(sf, 3)}</div>
      <div class="note">safety factor${wk} against ${s.printed ? `tensile strength ${fmt(s.material_strength_mpa)} MPa x ${s.knockdown} knock-down` : `yield ${fmt(s.material_strength_mpa)} MPa`}. ${esc(s.safety_note.charAt(0).toUpperCase() + s.safety_note.slice(1))}.</div>
      <div class="kv"><span>Max von Mises</span><span>${fmt(s.max_vm.value)} MPa</span><span>Max displacement</span><span>${fmt(s.max_disp.value)} mm</span>
      <span>Reaction check</span><span>${s.reaction ? `${fmt(Math.hypot(...s.reaction.sum))} N vs applied ${fmt(Math.hypot(...s.reaction.applied))} N (${s.reaction.error_pct ?? 0}% off)` : 'n/a'}</span>
      <span>Mesh</span><span>${s.mesh.elements} elements, ${s.mesh.nodes} nodes${s.mesh.element_size ? `, ${fmt(s.mesh.element_size, 2)} mm` : ''}${s.mesh.mode === 'tie' ? ', tied contacts' : ''}</span>
      <span>Solve time</span><span>${fmt(s.timings?.solve_s, 3)} s (total ${fmt(s.timings?.total_s, 3)} s)</span></div>
      ${singularityHtml(s)}${jointHtml(s)}${bodyTable(s)}
      ${(s.hotspots || []).length ? `<h4>Stress hotspots</h4>${s.hotspots.map((x, i) => `<div class="hs" data-hs="${i}" title="Click to mark it in the viewer"><b>${fmt(x.value, 3)} MPa</b><span>face ${x.face} on ${esc(x.name)}</span><span class="mute">${esc(x.where)}</span></div>`).join('')}` : ''}
      <div class="note">${esc(s.caveat)}</div>${changed}`;
  } else {
    const p = problems(), lastFail = (st.runs || [])[0]?.status === 'failed' ? st.runs[0] : null, est = st.estimate;
    h = `<h3>${S.mode === 'results' ? 'Results' : 'Ready to run?'}</h3>` + (p.length ? `<ul class="mini" style="padding-left:18px;margin:6px 0">${p.map(x => `<li>${esc(x)}</li>`).join('')}</ul>`
      : '<div class="mini">Everything is set. Press <b>Run</b>.</div>')
      + VB.warnings()
      + (est ? `<div class="mini mute" style="margin-top:6px">Estimate: about ${kfmt(est.elements)} elements, ${kfmt(est.dof)} DOF, ~${est.mem_mb} MB.</div>` : '')
      + (lastFail ? `<div class="mini bad" style="margin-top:8px"><b>Run #${lastFail.n} failed:</b> ${esc(lastFail.error)}</div>` : '')
      + (S.solver && !S.solver.solver_available ? `<div class="mini bad" style="margin-top:8px">The solver is not installed on the server: ${esc(S.solver.message)}</div>` : '')
      + (st.problem ? `<div class="mini bad" style="margin-top:8px">${esc(st.problem)}</div>` : '') + changed;
  }
  const keep = viewing?.vib && card.dataset.run === String(viewing.n) ? { top: $('#sright').scrollTop } : null;
  card.innerHTML = h; card.dataset.run = viewing?.vib && !live ? viewing.n : '';
  if (keep) $('#sright').scrollTop = keep.top;
  if (viewing?.vib && !live) VB.bindCard(card, viewing);
  const rr = $('#rerun'); if (rr) rr.onclick = runIt;
  for (const el of card.querySelectorAll('[data-mode]')) el.onclick = () => selectMode(+el.dataset.mode);
  for (const el of card.querySelectorAll('[data-eye]')) {
    el.onclick = () => { const i = +el.dataset.eye; S.hidden.has(i) ? S.hidden.delete(i) : S.hidden.add(i); applyIndex(); renderRight(); };
    el.ondblclick = () => { const i = +el.dataset.eye; S.hidden = new Set([...Array(S.R.nb).keys()].filter(k => k !== i)); applyIndex(); renderRight(); };
  }
  for (const el of card.querySelectorAll('tr[data-i]')) el.onclick = e => { if (e.target.closest('.eye')) return; const b = S.R.summary.bodies[+el.dataset.i]; if (b) { dotAt(new THREE.Vector3(...b.max_vm.point)); toast(`${b.name}: max ${fmt(b.max_vm.value)} MPa at face ${b.max_vm.face ?? '?'}`, false); } };
  for (const el of card.querySelectorAll('[data-hs]')) el.onclick = () => { const x = S.R.summary.hotspots[+el.dataset.hs]; dotAt(new THREE.Vector3(...x.point)); };
}
function jointHtml(s) {
  const j = s.joints || {}, ms = (j.mates || []).filter(m => m.type !== 'fastened' && m.effect);
  if (!ms.length) return '';
  const names = { slider: 'slider', revolute: 'hinge', cylindrical: 'cylindrical joint', planar: 'planar joint', ball: 'ball joint' }, cnt = {};
  for (const m of ms) { const k = `${names[m.type] || m.type} ${m.effect === 'joint' ? 'free' : m.treatment === 'at_limit' ? 'at its limit' : 'locked'}`; cnt[k] = (cnt[k] || 0) + 1; }
  return `<div class="note mini">Joints: ${Object.entries(cnt).map(([k, n]) => `${n} ${k}`).join(', ')}${j.pinned ? `. ${j.pinned} unloaded free motion pinned in the solve (results unaffected)` : ''}.</div>`;
}
function bodyList(s) {
  if ((s.bodies || []).length < 2) return '';
  return `<h4>Bodies</h4><table class="btab">${s.bodies.map((b, i) => `<tr data-i="${i}"><td><button class="eye ${S.hidden.has(i) ? '' : 'on'}" data-eye="${i}" title="Show or hide this body (double-click: show only this one)">${icon(S.hidden.has(i) ? 'eye-off' : 'eye')}</button></td><td>${esc(b.name)}</td><td class="mute">${esc(b.material)}</td></tr>`).join('')}</table>`;
}
async function showLog(n) {
  try { const r = await api(`/api/sims/${S.sid}/runs/${n}`); $('#r-log').hidden = false; $('#logbox').textContent = (r.log || '') + (r.error ? `\n${r.error}` : ''); $('#logbox').scrollTop = 1e9; } catch {}
}

// ---------------------------------------------------------------- running
async function runIt() {
  await save();
  try {
    const r = await api(`/api/sims/${S.sid}/run`, { method: 'POST' });
    $('#sbanner').hidden = true; await refreshStudy(); S.run = r.n; startPolling();
  } catch (e) { banner(e.message, true); toast(e.message.split('\n')[0]); }
}
function banner(msg, err) { const b = $('#sbanner'); b.hidden = !msg; b.textContent = msg || ''; b.className = err ? 'err' : ''; b.style.whiteSpace = 'pre-line'; if (err) setTimeout(() => { if (b.textContent === msg) b.hidden = true; }, 9000); }
$('#runbtn').onclick = runIt;
$('#cancelbtn').onclick = async () => { const live = S.study.runs.find(r => LIVE.includes(r.status)); if (live) try { await api(`/api/sims/${S.sid}/runs/${live.n}/cancel`, { method: 'POST' }); } catch (e) { toast(e.message); } };
function startPolling() { if (S.polling) return; S.polling = setTimeout(tick, 700); }
async function tick() {
  S.polling = null;
  try {
    const before = S.study.runs.find(r => LIVE.includes(r.status));
    await refreshStudy();
    const live = S.study.runs.find(r => LIVE.includes(r.status));
    if (live) { banner(`Run #${live.n}: ${LABEL[live.status].toLowerCase()}…`); showLog(live.n); S.polling = setTimeout(tick, 900); return; }
    $('#sbanner').hidden = true;
    if (before) {
      const fin = S.study.runs.find(r => r.n === before.n); showLog(before.n);
      if (fin?.status === 'done') { await openRun(fin.n); toast(`Run #${fin.n} finished`, false); }
      else if (fin) { banner(fin.status === 'failed' ? `Run #${fin.n} failed: ${fin.error}` : `Run #${fin.n} cancelled`, fin.status === 'failed'); renderRight(); }
    }
  } catch (e) { S.polling = setTimeout(tick, 2500); }
}

// ---------------------------------------------------------------- study-level buttons
$('#savebtn').onclick = async () => { S.dirty = true; await save(); toast('Saved', false); };
$('#sdup').onclick = async () => { await save(); const d = await api(`/api/sims/${S.sid}/duplicate`, { method: 'POST' }); location.hash = `#/${S.ref}/${d.id}`; };
$('#sdel').onclick = async () => {
  if (!await ask(`Delete the study "${S.study.name}" and all its results?`, { ok: 'Delete', danger: true })) return;
  await api(`/api/sims/${S.sid}`, { method: 'DELETE' }).catch(e => toast(e.message));
  if (opener && !opener.closed) window.close(); else location.href = `/#/${S.ref}`;
};
for (const b of document.querySelectorAll('#smodes button')) b.onclick = () => { if (S.study) setMode(b.dataset.mode); };      // not before the study is there
for (const b of document.querySelectorAll('[data-view]')) b.onclick = () => b.dataset.view === 'fit' ? nav.fit() : nav.setView(b.dataset.view);
$('#sfield').onchange = e => { S[S.R?.vib ? 'vibField' : 'field'] = e.target.value; applyResultView(); };
$('#sscale').oninput = e => { S.scalePct = +e.target.value; applyResultView(); };
$('#sexplode').oninput = e => { S.explode = +e.target.value; applyResultView(); };
$('#sghost').onclick = e => { S.ghost = !S.ghost; e.target.classList.toggle('on', S.ghost); applyResultView(); };
$('#splay').onclick = e => { S.playing = !S.playing; e.target.textContent = S.playing ? 'Pause' : 'Play'; if (!S.playing) { S.frozen = 0.6; if (S.R?.modal) writePositions(curScale() * S.frozen); else if (S.R?.vib) writePositions(curScale()); } };

// ---------------------------------------------------------------- load
function renderCrumb() { $('#crumb').innerHTML = `/ <a href="/#/${esc(S.ref)}" title="Open the project">${esc(S.study?.project || S.ref)}</a> &rsaquo; <b>${esc(S.cfg?.name || S.study?.name || '')}</b> <span class="mute">simulation</span>`; document.title = `${S.cfg?.name || 'Simulation'} - Clad`; }
async function refreshStudy() {
  const st = await api(`/api/sims/${S.sid}`);
  if (S.dirty) { S.study.runs = st.runs; S.study.last_run = st.last_run; S.study.part_changed = st.part_changed; renderRuns(); renderRight(); return st; }
  await absorb(st);
  if (VB.isVib()) await VB.loadRounds();
  return st;
}
async function reloadVersion() { await save(); try { const st = await api(`/api/sims/${S.sid}`); await absorb(st); } catch (e) { toast(e.message); } }

async function init() {
  const m = location.hash.match(/^#\/([^/]+)\/(\d+)/);
  if (!m) { $('#sbanner').hidden = false; $('#sbanner').textContent = 'Open a simulation from Clad (Simulate button in a part, or the Simulations list).'; $('#sbanner').className = 'err'; return; }
  S.ref = decodeURIComponent(m[1]); S.sid = +m[2];
  try {
    const [st, mats, solver] = await Promise.all([api(`/api/sims/${S.sid}`), api('/api/sim-materials'), api('/api/sim-status')]);
    S.mats = mats.materials; S.materials = Object.fromEntries(mats.materials.map(x => [x.key, x])); S.solver = solver;
    try { S.assembly = (await api(`/api/projects/${encodeURIComponent(S.ref)}/assembly`)).instances || []; } catch { S.assembly = []; }
    S.study = st; S.cfg = cfgFromStudy(st); renderCrumb();
    try { S.versions = (await api(`/api/projects/${S.ref}/parts/${st.part.slug}/versions`)).reverse(); } catch { S.versions = []; }
    const sp = $('#solverpill'); sp.hidden = solver.solver_available; if (!solver.solver_available) { sp.classList.add('off'); sp.lastElementChild.textContent = 'Solver missing'; sp.title = solver.message; }
    renderTree(); renderRight(); setSave('Saved');
    if (VB.isVib()) VB.loadRounds();
    if (st.version) { await loadBodies(); } else banner(st.problem || 'This part has no successful build yet.', true);
    const done = st.runs.find(r => r.status === 'done');
    if (st.runs.some(r => LIVE.includes(r.status))) startPolling();
    if (done) await openRun(done.n); else { setMode('setup'); }
  } catch (e) { if (e.message !== 'login required') { banner(e.status === 404 ? 'This simulation does not exist (any more).' : e.message, true); } }
}
addEventListener('hashchange', () => location.reload());
addEventListener('focus', () => { if (S.study && !S.dirty && !S.saving) refreshStudy().catch(() => {}); });
// leaving with unsaved work: it is sent along without asking, and the request outlives the page
addEventListener('pagehide', () => {
  if (!(S.dirty || S.saving)) return;
  const body = JSON.stringify(payload());      // (a browser takes at most 64 KB along)
  fetch(`/api/sims/${S.sid}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body, keepalive: body.length < 60000 }).catch(() => {});
});

const clock = new THREE.Clock();
const frames = createFrames({ renderer, scene, camera, canvas, twoPass: true,   // ondemand.js: draw only when something changed
  state: () => [S.mode, S.field, S.run, S.modeIdx, [...S.hidden || []]].join() });
function loop() {
  requestAnimationFrame(loop);
  nav.update();
  if (S.mode === 'results' && S.R?.modal && S.playing && resMesh && resMesh.visible && !document.hidden) writePositions(curScale() * Math.sin(clock.getElapsedTime() * 2 * Math.PI * 0.7));
  if (S.mode === 'results' && S.R?.vib && S.playing && resMesh && resMesh.visible && !document.hidden) writePositions(curScale(), clock.getElapsedTime() * 2 * Math.PI * 0.7);
  if (frames.due()) { renderer.render(scene, camera); updateMarks(); frames.done(); }
}
loop(); init();
// for tests / debugging
window.__sim = { S, nav, camera, scene, renderer,
  pixelOfFace(fid, bodyIdx = 0) {        // a screen pixel where `fid` of body `bodyIdx` is the visible face (scans a grid), or null
    const r = canvas.getBoundingClientRect(), meshes = S.bodies.map(b => b.mesh);
    for (let j = 1; j < 80; j++) for (let i = 1; i < 80; i++) {
      const ev = { clientX: r.left + r.width * i / 80, clientY: r.top + r.height * j / 80 }, h = rayHit(ev, meshes);
      if (h && h.object.userData.body === bodyIdx && S.bodies[bodyIdx].faceOfTri[h.faceIndex] === fid) return [ev.clientX, ev.clientY];
    }
    return null;
  } };
