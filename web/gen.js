// Generative design window (contract 19, section 8): setup (design space, regions, supports, load cases, settings), the live shape while a
// run computes, and the result (colour map, deformation, probe, result card). Opens at gen.html#/<project>/<study id>. Studies autosave;
// every Run is an immutable snapshot. Units mm, N, MPa, N·m for torque, kg for point masses; everything in the design part's own frame.
import * as THREE from 'three';
import { Nav } from './nav.js';
import { icon } from './icons.js';
import { createFrames } from './ondemand.js';
import { ask } from './dialog.js';

// ---------------------------------------------------------------- helpers
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = (n, d = 3) => { if (n == null || !isFinite(n)) return '-'; if (Math.abs(n) >= 10 ** d) return String(Math.round(n)); const t = (+n).toPrecision(d); return t.includes('.') ? t.replace(/\.?0+(e|$)/, '$1') : t; };
const kfmt = n => n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(Math.round(n));
const clone = o => JSON.parse(JSON.stringify(o));
const newId = p => p + Date.now().toString(36) + Math.floor(Math.random() * 36).toString(36);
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
async function bin(path) {
  const r = await fetch(path, { cache: 'no-store' });
  if (r.status === 401) { $('#login-ov').hidden = false; throw new Error('login required'); }
  if (!r.ok) throw new Error('results are gone');
  return r.arrayBuffer();
}
const COL = { support: 0x16a34a, force: 0xf97316, pressure: 0xa855f7, torque: 0xec4899, mass: 0xeab308, weight: 0x0ea5e9, keep: 0x2dd4bf, keepout: 0xef4444 };
const DIRS = { '-Z': [0, 0, -1], '+Z': [0, 0, 1], '-X': [-1, 0, 0], '+X': [1, 0, 0], '-Y': [0, -1, 0], '+Y': [0, 1, 0] };
const dirKey = v => Object.keys(DIRS).find(k => DIRS[k].join() === (v || []).join()) || '-Z';
const FINAL = ['done', 'failed', 'cancelled'];
const LABEL = { queued: 'Queued', preparing: 'Preparing', optimizing: 'Optimising', smoothing: 'Smoothing', checking: 'Checking', done: 'Done', failed: 'Failed', cancelled: 'Cancelled' };
const isLive = r => !!r && !FINAL.includes(r.status);
// runs are of kind "design" or "verify" (a re-modelled part checked with this study's supports and loads)
const isVerify = r => r?.kind === 'verify';
const statusLabel = r => isVerify(r) && isLive(r) && r.status !== 'queued' ? LABEL.checking : LABEL[r.status] || r.status;
const designRuns = () => (S.study?.runs || []).filter(r => !isVerify(r));

// ---------------------------------------------------------------- state
const S = {
  ref: null, sid: null, study: null, cfg: null, mats: [], materials: {}, engine: null, parts: [], versions: [], regionVersions: {},
  meshCache: new Map(), design: null, mode: 'setup', active: null, hover: null, caseIdx: 0,
  live: null, R: null, run: null, view: null, field: 'vm', resCase: 0, ghost: true, scalePct: 0,
  dirty: false, saving: null, polling: null, rev: 0,
};

// ---------------------------------------------------------------- three.js
const canvas = $('#sc'), vp = $('#sviewport');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(Math.min(2, devicePixelRatio));
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x0b0d10);
THREE.Object3D.DEFAULT_UP.set(0, 0, 1);
const camera = new THREE.PerspectiveCamera(35, 1, 0.1, 100000);
camera.up.set(0, 0, 1);
scene.add(new THREE.HemisphereLight(0xffffff, 0x8a847d, 1.6));
const keyLight = new THREE.DirectionalLight(0xffffff, 1.6);
camera.add(keyLight); keyLight.position.set(1, 2, 3); scene.add(camera);
const designGroup = new THREE.Group(), regionGroup = new THREE.Group(), glyphs = new THREE.Group(), shapeGroup = new THREE.Group(), ghostGroup = new THREE.Group();
scene.add(designGroup, regionGroup, glyphs, shapeGroup, ghostGroup);
let probeDot = null, diag = 100;
const BASE = new THREE.Color(0xcfc8bf), HOVER = new THREE.Color(0xf0e9e0), SHAPE = 0xcfc8bf;
const pickables = () => S.mode === 'setup' ? (S.design ? [S.design.mesh] : []) : shapeGroup.children.slice(0, 1);
const nav = new Nav(camera, canvas, vp, {
  active: () => true,
  surfacePoint: ev => rayHit(ev, pickables())?.point || null,
  pivotPoint: ev => rayHit(ev, pickables())?.point || null,
  selectedFace: () => null,
  toast: (m, err) => toast(m, err !== false),
});
function resize() {
  const w = vp.clientWidth, h = vp.clientHeight; if (!w || !h) return;
  renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(vp);
const disposeObj = o => o.traverse(c => { c.geometry?.dispose(); c.material?.dispose?.(); });
function empty(group) { for (const o of [...group.children]) { group.remove(o); disposeObj(o); } }

const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
function rayHit(ev, objs) {
  if (!objs.length) return null;
  const r = canvas.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  return ray.intersectObjects(objs, false)[0] || null;
}

// ---------------------------------------------------------------- design space
async function meshOf(vid) {
  if (!S.meshCache.has(vid)) S.meshCache.set(vid, await api(`/api/versions/${vid}/mesh`));
  return S.meshCache.get(vid);
}
function buildDesign(data) {
  const pos = new Float32Array(data.positions), ind = new Uint32Array(data.indices);
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3)); geo.setIndex(new THREE.BufferAttribute(ind, 1));
  geo.computeVertexNormals();
  geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(pos.length), 3));
  const faceOfTri = new Int32Array(ind.length / 3);
  const vertRange = data.faceRanges.map(([start, count], fid) => {
    let lo = Infinity, hi = -1;
    for (let t = start; t < start + count; t++) { faceOfTri[t] = fid; for (let k = 0; k < 3; k++) { const v = ind[t * 3 + k]; if (v < lo) lo = v; if (v > hi) hi = v; } }
    return [lo, hi];
  });
  const mesh = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ vertexColors: true, metalness: 0.05, roughness: 0.65,
    polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
  const seg = [];
  for (const e of data.edges) for (let i = 0; i < e.points.length - 1; i++) seg.push(...e.points[i], ...e.points[i + 1]);
  const eg = new THREE.BufferGeometry(); eg.setAttribute('position', new THREE.Float32BufferAttribute(seg, 3));
  const edges = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({ color: 0x0b0d10 }));
  edges.raycast = () => {};
  return { data, mesh, edges, faceOfTri, vertRange };
}
const designBox = () => new THREE.Box3().setFromObject(designGroup);
async function loadDesign() {
  const vid = S.study.design_info?.version_id;
  if (vid === S.design?.vid) return;
  if (vid == null) { empty(designGroup); empty(ghostGroup); S.design = null; return; }
  const data = await meshOf(vid);
  if (S.study.design_info?.version_id !== vid) return;
  const first = !S.design;
  empty(designGroup); empty(ghostGroup);
  S.design = buildDesign(data); S.design.vid = vid;
  designGroup.add(S.design.mesh, S.design.edges);
  const ghost = new THREE.LineSegments(S.design.edges.geometry.clone(), new THREE.LineBasicMaterial({ color: 0xcfc8bf, transparent: true, opacity: 0.35, depthWrite: false }));
  ghost.raycast = () => {}; ghostGroup.add(ghost);
  const box = designBox();
  diag = box.getSize(new THREE.Vector3()).length() || 100;
  nav.setBounds(box.getCenter(new THREE.Vector3()), diag);
  if (first) { nav.setView('iso', { animate: false }); nav.fit(false); }
  applyVisibility();
}

// ---------------------------------------------------------------- config items
const faceRegions = () => S.cfg.regions.filter(r => r.source === 'faces');
const allLoads = () => S.cfg.cases.flatMap(c => c.loads);
function faceItem(id) { return faceRegions().find(x => x.id === id) || S.cfg.supports.find(x => x.id === id) || allLoads().find(x => x.id === id && x.kind !== 'weight') || null; }
const itemKind = it => S.cfg.supports.includes(it) ? 'support' : it.kind;

// ---------------------------------------------------------------- setup painting, glyphs, regions
function paintSetup() {
  const d = S.design; if (!d || !S.cfg) return;
  const colors = d.mesh.geometry.attributes.color.array;
  for (let v = 0; v < colors.length / 3; v++) BASE.toArray(colors, v * 3);
  const paint = (fid, col) => { const [lo, hi] = d.vertRange[fid] || [0, -1]; for (let v = lo; v <= hi; v++) col.toArray(colors, v * 3); };
  if (S.hover != null && S.active) paint(S.hover, HOVER);
  const items = [...faceRegions(), ...S.cfg.supports, ...(S.cfg.cases[S.caseIdx]?.loads || []).filter(l => l.kind !== 'weight')];
  items.sort((a, b) => (a.id === S.active) - (b.id === S.active));       // the item being picked wins a shared face
  for (const it of items) {
    const on = it.id === S.active;
    const col = new THREE.Color(it.status === 'weak' ? 0xd97706 : COL[itemKind(it)]);
    if (!on) col.lerp(BASE, 0.3);
    for (const f of it.face_ids || []) paint(f, col);
  }
  d.mesh.geometry.attributes.color.needsUpdate = true;
  rebuildGlyphs();
}
const vec = a => new THREE.Vector3(...a);
const onTop = m => { m.material.depthTest = false; m.material.transparent = true; m.renderOrder = 10; return m; };
function arrow(from, dir, len, col) {
  const a = new THREE.ArrowHelper(dir.clone().normalize(), from, len, col, len * 0.35, len * 0.2);
  onTop(a.line); onTop(a.cone); return a;
}
const dot = (p, r, col, Geo = THREE.OctahedronGeometry) => {
  const g = onTop(new THREE.Mesh(new Geo(r, ...(Geo === THREE.SphereGeometry ? [20, 14] : [])), new THREE.MeshBasicMaterial({ color: col })));
  g.position.copy(p); return g;
};
function circularArrow(centre, axis, radius, col) {
  const g = new THREE.Group(), mat = () => new THREE.MeshBasicMaterial({ color: col });
  g.add(onTop(new THREE.Mesh(new THREE.TorusGeometry(radius, radius * 0.06, 8, 64, Math.PI * 1.5), mat())));
  const tip = onTop(new THREE.Mesh(new THREE.ConeGeometry(radius * 0.2, radius * 0.45, 16), mat()));
  tip.position.set(0, -radius, 0); tip.rotation.z = -Math.PI / 2; g.add(tip);       // the arc runs counter-clockwise about +Z
  g.add(arrow(new THREE.Vector3(0, 0, -radius * 0.5), new THREE.Vector3(0, 0, 1), radius * 1.1, col));
  g.position.copy(centre); g.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), axis.clone().normalize());
  return g;
}
function torqueAxis(ld, faces) {
  const centre = new THREE.Vector3(); let area = 0;
  for (const f of faces) { centre.addScaledVector(vec(f.center), f.area || 1); area += f.area || 1; }
  centre.divideScalar(area || 1);
  if (ld.axis?.mode === 'vector') return { c: ld.axis.point ? vec(ld.axis.point) : centre, d: vec(ld.axis.vec || [0, 0, 1]), r: 0 };
  const cyl = faces.find(f => f.axis && f.type !== 'PLANE');
  if (cyl) {
    const o = vec(cyl.axis.origin), d = vec(cyl.axis.dir).normalize();
    return { c: o.addScaledVector(d, centre.clone().sub(o).dot(d)), d, r: cyl.radius || 0 };
  }
  const n = new THREE.Vector3(); for (const f of faces) if (f.normal) n.addScaledVector(vec(f.normal), f.area || 1);
  return { c: centre, d: n.lengthSq() > 1e-9 ? n : new THREE.Vector3(0, 0, 1), r: 0 };
}
function rebuildGlyphs() {
  empty(glyphs);
  const d = S.design; if (!d || !S.cfg) return;
  const L = diag * 0.12, small = Math.max(diag * 0.012, 0.3);
  const facesOf = it => (it.face_ids || []).map(i => d.data.faces[i]).filter(Boolean);
  for (const s of S.cfg.supports) for (const f of facesOf(s).slice(0, 40)) glyphs.add(dot(vec(f.center), small, COL.support));
  for (const ld of S.cfg.cases[S.caseIdx]?.loads || []) {
    const col = COL[ld.kind];
    if (ld.kind === 'weight') {
      const dir = vec(ld.dir || [0, 0, -1]).normalize();
      glyphs.add(arrow(designBox().getCenter(new THREE.Vector3()).addScaledVector(dir, -L * 0.8), dir, L * 0.8, col));
      continue;
    }
    const faces = facesOf(ld);
    if (ld.kind === 'mass') {
      const p = vec(ld.point || [0, 0, 0]);
      glyphs.add(dot(p, small * 1.8, col, THREE.SphereGeometry));
      glyphs.add(arrow(p, vec(ld.dir || [0, 0, -1]), L * 0.7, col));
      for (const f of faces.slice(0, 40)) {
        const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints([p, vec(f.center)]), new THREE.LineBasicMaterial({ color: col }));
        glyphs.add(onTop(line));
      }
      continue;
    }
    if (!faces.length) continue;
    if (ld.kind === 'torque') {
      const a = torqueAxis(ld, faces); if (a.d.lengthSq() < 1e-9) continue;
      glyphs.add(circularArrow(a.c, a.d.normalize().multiplyScalar(ld.magnitude < 0 ? -1 : 1), Math.max(diag * 0.07, a.r * 1.5), col));
      continue;
    }
    for (const f of faces.slice(0, 40)) {
      const c = vec(f.center), n = vec(f.normal || [0, 0, 1]);
      const mode = ld.kind === 'pressure' ? (ld.magnitude < 0 ? 'normal_out' : 'normal_in') : ld.dir?.mode || 'normal_in';
      const dir = mode === 'vector' ? vec(ld.dir.vec || [0, 0, -1]) : mode === 'normal_out' ? n.clone() : n.clone().negate();
      if (dir.lengthSq() < 1e-9) continue;
      dir.normalize();
      // the tip touches the face when the arrow pushes into it; a pull starts on the face
      glyphs.add(arrow(dir.dot(n) > 0.5 ? c : c.clone().addScaledVector(dir, -L), dir, L, col));
    }
  }
}

// keep-out and keep regions as translucent solids (a picture of what the server builds; the run computes the exact ones)
const ghostMat = col => new THREE.MeshBasicMaterial({ color: col, transparent: true, opacity: 0.22, depthWrite: false, side: THREE.DoubleSide });
function triGeo(positions, indices) {
  const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  if (indices) g.setIndex(new THREE.BufferAttribute(indices, 1));
  return g;
}
function solidObj(geo, col) {
  const g = new THREE.Group();
  const fill = new THREE.Mesh(geo, ghostMat(col)); fill.raycast = () => {};
  const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geo, 30), new THREE.LineBasicMaterial({ color: col, transparent: true, opacity: 0.6 })); edges.raycast = () => {};
  g.add(fill, edges); return g;
}
function layerGeo(fid, offset) {            // the face, a copy moved by `offset` along the vertex normals, and the walls between them
  const d = S.design, data = d.data, [start, count] = data.faceRanges[fid] || [0, 0], P = data.positions, I = data.indices;
  const nrm = d.mesh.geometry.attributes.normal.array, out = [], edges = new Map();
  const at = (v, k) => [P[v * 3] + nrm[v * 3] * k, P[v * 3 + 1] + nrm[v * 3 + 1] * k, P[v * 3 + 2] + nrm[v * 3 + 2] * k];
  for (let t = start; t < start + count; t++) {
    const tri = [I[t * 3], I[t * 3 + 1], I[t * 3 + 2]];
    out.push(...at(tri[0], 0), ...at(tri[1], 0), ...at(tri[2], 0), ...at(tri[0], offset), ...at(tri[1], offset), ...at(tri[2], offset));
    for (let k = 0; k < 3; k++) {
      const a = tri[k], b = tri[(k + 1) % 3], key = a < b ? a + ':' + b : b + ':' + a;
      edges.set(key, edges.has(key) ? null : [a, b]);
    }
  }
  for (const e of edges.values()) if (e) { const [a, b] = e; out.push(...at(a, 0), ...at(b, 0), ...at(b, offset), ...at(a, 0), ...at(b, offset), ...at(a, offset)); }
  return triGeo(out);
}
function holeGeo(fid, clearance, length) {      // coaxial cylinder over a hole, extended at both ends
  const data = S.design.data, f = data.faces[fid], [start, count] = data.faceRanges[fid], P = data.positions, I = data.indices;
  const o = vec(f.axis.origin), a = vec(f.axis.dir).normalize(), p = new THREE.Vector3();
  let lo = Infinity, hi = -Infinity, rad = 0;
  for (let i = start * 3; i < (start + count) * 3; i++) {
    p.set(P[I[i] * 3], P[I[i] * 3 + 1], P[I[i] * 3 + 2]).sub(o);
    const t = p.dot(a); lo = Math.min(lo, t); hi = Math.max(hi, t); rad = Math.max(rad, p.addScaledVector(a, -t).length());
  }
  const r = (f.radius || rad) + clearance, len = hi - lo + 2 * length;
  const g = new THREE.CylinderGeometry(r, r, len, 48);
  g.applyQuaternion(new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 1, 0), a));
  const c = o.addScaledVector(a, (lo + hi) / 2); g.translate(c.x, c.y, c.z);
  return g;
}
async function regionVersion(r) {          // version id of a region's part
  const part = S.parts.find(p => p.slug === r.part); if (!part) return null;
  if (r.version != null && r.version !== 'latest') return +r.version;
  return part.latest?.id ?? null;
}
let regionSeq = 0;
async function rebuildRegions() {
  const my = ++regionSeq, out = [];
  if (S.design && S.cfg) for (const r of S.cfg.regions) {
    const col = COL[r.kind];
    try {
      if (r.source === 'part') {
        const vid = await regionVersion(r); if (vid == null) continue;
        const m = await meshOf(vid);
        out.push(solidObj(triGeo(m.positions, new Uint32Array(m.indices)), col));
      } else for (const fid of r.face_ids || []) {
        const f = S.design.data.faces[fid]; if (!f) continue;
        if (r.kind === 'keep') out.push(solidObj(layerGeo(fid, -(r.thickness || 3)), col));
        else if (f.type === 'CYLINDER' && f.axis && f.concave !== false) out.push(solidObj(holeGeo(fid, r.clearance || 0, r.length || 0), col));
        else if (f.type === 'PLANE' && r.length > 0) out.push(solidObj(layerGeo(fid, r.length), col));
      }
    } catch { /* a part that cannot be read shows up in the problems list */ }
  }
  if (my !== regionSeq) { out.forEach(disposeObj); return; }
  empty(regionGroup); if (out.length) regionGroup.add(...out);
}

// ---------------------------------------------------------------- picking
function pickFace(fid) {
  const it = faceItem(S.active);
  if (!it) { toast('Choose a region, support or load on the left first, then click faces.', false); return; }
  if (it._edited !== true) { it.face_ids = [...(it.face_ids_now || it.face_ids || [])]; it._edited = true; }
  it.face_ids = it.face_ids.includes(fid) ? it.face_ids.filter(x => x !== fid) : [...it.face_ids, fid].sort((a, b) => a - b);
  it.version_id = S.design.vid; it.status = it.face_ids.length ? 'exact' : 'empty';
  it.area = it.face_ids.reduce((a, i) => a + (S.design.data.faces[i]?.area || 0), 0);
  touch(); renderTree(); paintSetup(); if (S.cfg.regions.includes(it)) rebuildRegions();
}

// ---------------------------------------------------------------- study <-> cfg, saving
function cfgFromStudy(st) {
  const c = clone(st.config);
  const items = [...c.regions.filter(r => r.source === 'faces'), ...c.supports, ...c.cases.flatMap(x => x.loads)];
  for (const it of items) { it.face_ids = [...(it.face_ids_now || it.face_ids || [])]; it.version_id = st.design_info?.version_id ?? it.version_id; it._edited = false; }
  c.name = st.name;
  return c;
}
function payloadItem(it) {
  const { face_ids, face_ids_now, version_id, status, area, _edited, ...o } = it;
  if (_edited) { o.face_ids = face_ids; o.version_id = version_id; }
  return o;
}
function payload() {
  const c = S.cfg;
  return { name: c.name, design: c.design, regions: c.regions.map(r => r.source === 'faces' ? payloadItem(r) : r), supports: c.supports.map(payloadItem),
    cases: c.cases.map(x => ({ ...x, loads: x.loads.map(payloadItem) })), settings: c.settings };
}
let saveT = null;
const setSave = t => { $('#savestate').textContent = t; };
function touch() { S.dirty = true; S.rev++; setSave('Unsaved changes'); clearTimeout(saveT); saveT = setTimeout(save, 700); renderRunButton(); }
async function save() {                    // resolves when the newest edit is stored (or saving failed)
  clearTimeout(saveT);
  while (S.saving) await S.saving;
  if (!S.dirty) return true;
  let ok = true;
  S.saving = (async () => {
    const rev = S.rev; setSave('Saving…');
    try {
      const st = await api(`/api/gens/${S.sid}`, { method: 'PATCH', body: payload() });
      if (rev === S.rev) { S.dirty = false; await absorb(st); setSave('Saved'); }
      else saveT = setTimeout(save, 200);
    } catch (e) { ok = false; setSave('Not saved'); toast(e.message); }
  })();
  await S.saving; S.saving = null; renderRunButton();
  return ok;
}
window.cladLeave = async () => {          // the desktop app, before a header link leaves (appwindow.js): save, or stay
  while (S.dirty || S.saving) if (!await save()) { toast(`Not saved, so this page stays open. ${$('#toast').textContent}`); return false; }
  return true;
};
const typing = () => { const a = document.activeElement; return !!a && a.matches?.('#stree input') && a.type !== 'checkbox'; };
let treeStale = false;
async function absorb(st) {                // adopt the server's canonical study (statuses, problems) without disturbing a focused input
  S.study = st; S.cfg = cfgFromStudy(st);
  if (!faceItem(S.active)) S.active = null;
  S.caseIdx = Math.min(S.caseIdx, S.cfg.cases.length - 1);
  await loadDesign().catch(e => banner(e.message, true));
  if (typing()) treeStale = true; else renderTree();
  renderCrumb(); renderRight(); renderRuns(); renderRunButton(); paintSetup(); rebuildRegions();
}
$('#stree').addEventListener('focusout', () => setTimeout(() => { if (treeStale && !typing()) renderTree(); }, 0));

// ---------------------------------------------------------------- left panel
const opts = (list, cur) => list.map(([v, t]) => `<option value="${esc(v)}" ${String(v) === String(cur) ? 'selected' : ''}>${esc(t)}</option>`).join('');
const num = (f, value, extra = '') => `<input data-f="${f}" type="number" step="any" value="${value ?? ''}" ${extra}>`;
const xyz = (f, v) => `<span class="xyz">${[0, 1, 2].map(i => `<input data-f="${f}${i}" type="number" step="any" value="${v[i]}" aria-label="${'xyz'[i]}">`).join('')}</span>`;
const sourceParts = () => S.parts.filter(p => p.slug !== S.cfg.design.part && p.latest);

function renderDesign() {
  const cfg = S.cfg, m = cfg.settings.material, base = S.materials[m.key] || {};
  const mf = { ...base, ...Object.fromEntries(Object.entries(m).filter(([, v]) => v != null)) };
  const parts = S.parts.filter(p => p.kind !== 'library' && !p.library);
  $('#designbox').innerHTML = `<div class="fld"><span>Part</span><select data-d="part">${parts.some(p => p.slug === cfg.design.part) ? '' : `<option value="${esc(cfg.design.part)}">${esc(cfg.design.part)} (gone)</option>`}${opts(parts.map(p => [p.slug, p.name]), cfg.design.part)}</select>
    <span>Version</span><select data-d="version">${opts([['latest', 'Latest (follows rebuilds)'], ...S.versions.map(v => [v.id, `v${v.num} only`])], cfg.design.version)}</select>
    <span>Material</span><select data-d="key">${opts(S.mats.map(x => [x.key, x.name]), m.key)}</select>
    ${[['E', 'E (MPa)'], ['nu', 'Poisson'], ['density', 'Density (g/cm3)'], ['strength', mf.printed ? 'Tensile strength (MPa)' : 'Yield strength (MPa)']]
      .map(([k, t]) => `<span>${t}</span><input data-d="${k}" type="number" step="any" value="${mf[k] ?? ''}">`).join('')}
    ${mf.printed ? `<span title="Printed parts are weaker than the datasheet: strength is multiplied by this factor">Print knock-down</span><input data-d="knockdown" type="number" step="0.05" min="0.05" max="1" value="${mf.knockdown ?? 0.5}">` : ''}</div>`;
}
$('#designbox').addEventListener('change', async e => {
  const k = e.target.dataset.d; let cfg = S.cfg; if (!k) return;
  if (k === 'part') {
    const picked = [...faceRegions(), ...cfg.supports, ...allLoads()].some(x => x.face_ids?.length);
    if (picked && !await ask('Another part has other faces: all picked faces will be cleared. Continue?', { ok: 'Clear', danger: true })) { e.target.value = S.cfg.design.part; return; }
    cfg = S.cfg;      // (a save may have replaced it meanwhile)
    cfg.design = { part: e.target.value, version: 'latest' };
    for (const it of [...faceRegions(), ...cfg.supports, ...allLoads().filter(l => l.kind !== 'weight')]) { it.face_ids = []; delete it.face_ids_now; it._edited = false; }
    cfg.regions = cfg.regions.filter(r => !(r.source === 'part' && r.part === e.target.value));
    S.active = null; touch(); if (await save()) { await loadVersions(); renderDesign(); nav.fit(); }
  } else if (k === 'version') { cfg.design.version = e.target.value === 'latest' ? 'latest' : +e.target.value; touch(); save(); }
  else if (k === 'key') { const m = S.materials[e.target.value]; cfg.settings.material = { key: e.target.value, ...(m.printed ? { knockdown: m.knockdown } : {}) }; touch(); renderDesign(); }
});
$('#designbox').addEventListener('input', e => {
  const k = e.target.dataset.d; if (!k || e.target.type !== 'number') return;
  const v = parseFloat(e.target.value);
  if (isFinite(v) && (k === 'nu' ? v >= 0 && v < 0.5 : v > 0) && (k !== 'knockdown' || v <= 1)) { S.cfg.settings.material[k] = v; touch(); }
});

const statusBadge = it => it.status === 'weak' ? '<span class="badge weak" title="The geometry changed: pick the faces again">changed</span>'
  : it.status === 'lost' ? '<span class="badge lost">gone</span>' : it.status === 'moved' ? '<span class="badge moved" title="Followed the rebuilt geometry">moved</span>' : '';
function pickRow(it) {
  const n = it.face_ids.length;
  return `<div class="full pickrow"><span class="mute">${n} face${n === 1 ? '' : 's'}${n ? ` (${fmt(it.area, 4)} mm2)` : ''}</span><span class="grow"></span><button data-act="clear" ${n ? '' : 'disabled'}>Clear faces</button></div>
    ${it.status === 'weak' || it.status === 'lost' ? '<div class="full warn">Pick again: its geometry changed since you picked it.</div>' : ''}`;
}
function itemHtml(it, sw, body, picks, open) {
  const on = it.id === S.active, n = picks ? it.face_ids.length : 0;
  return `<div class="bitem ${on ? 'on' : ''}" data-id="${esc(it.id)}"><div class="hd"><i class="sw ${sw}"></i><span class="nm" title="${esc(it.name)}">${esc(it.name)}</span>
    <span class="mute mini">${!picks ? '' : n ? n + ' face' + (n === 1 ? '' : 's') : '<span class="bad">no faces</span>'}</span>${picks ? statusBadge(it) : ''}<button class="x" data-act="del" title="Remove" aria-label="Remove">${icon('x')}</button></div>
    ${on || open ? `<div class="bd"><span>Name</span><input data-f="name" value="${esc(it.name)}" maxlength="60">${body}${picks ? pickRow(it) : ''}</div>` : ''}</div>`;
}
function regionHtml(r) {
  const others = sourceParts();
  let body = `<span>From</span><select data-f="source">${opts([['faces', 'Picked faces'], ...(others.length ? [['part', 'A part']] : [])], r.source)}</select>`;
  if (r.source === 'part') {
    const vers = S.regionVersions[r.part] || [];
    body += `<span>Part</span><select data-f="part">${opts(others.map(p => [p.slug, p.name]), r.part)}</select>
      <span>Version</span><select data-f="version">${opts([['latest', 'Latest'], ...vers.map(v => [v.id, `v${v.num} only`])], r.version ?? 'latest')}</select>`;
  } else if (r.kind === 'keep') body += `<span title="Depth of the solid layer behind the faces">Thickness (mm)</span>${num('thickness', r.thickness)}`;
  else body += `<span title="Added to a hole's radius">Clearance (mm)</span>${num('clearance', r.clearance)}<span title="How far the space reaches beyond the face or hole">Length (mm)</span>${num('length', r.length)}`;
  return itemHtml(r, r.kind, body, r.source === 'faces', r.source === 'part');
}
function loadHtml(l) {
  let b = '';
  if (l.kind === 'force') {
    const d = l.dir?.mode || 'normal_in';
    b = `<span>Force (N)</span>${num('magnitude', l.magnitude, 'min="0"')}<span>Direction</span><select data-f="dirmode">${opts([['normal_in', 'Into the face (push)'], ['normal_out', 'Out of the face (pull)'], ['vector', 'Vector']], d)}</select>`
      + (d === 'vector' ? `<span>x y z</span>${xyz('vec', l.dir.vec || [0, 0, -1])}` : '');
  } else if (l.kind === 'pressure') b = `<span title="Positive pushes into the part">Pressure (MPa)</span>${num('magnitude', l.magnitude)}`;
  else if (l.kind === 'torque') {
    const m = l.axis?.mode || 'auto';
    b = `<span title="Right-handed about the axis; negative turns the other way">Torque (N·m)</span>${num('magnitude', l.magnitude)}
      <span>Axis</span><select data-f="axismode">${opts([['auto', 'From the face'], ['vector', 'Vector']], m)}</select>` + (m === 'vector' ? `<span>x y z</span>${xyz('axis', l.axis.vec || [0, 0, 1])}` : '');
  } else if (l.kind === 'mass') {
    b = `<span>Mass (kg)</span>${num('kg', l.kg, 'min="0"')}<span title="Centre of gravity of the mass, in the part's coordinates (mm)">Centre x y z</span>${xyz('point', l.point)}
      <span>Gravity</span><select data-f="gdir">${opts(Object.keys(DIRS).map(k => [k, k]), dirKey(l.dir))}</select><span>Factor (x g)</span>${num('g', l.g, 'min="0"')}`;
  }
  return itemHtml(l, l.kind, b, true);
}
function renderCases() {
  const cfg = S.cfg, c = cfg.cases[S.caseIdx];
  $('#casetabs').innerHTML = cfg.cases.map((x, i) => `<button data-i="${i}" class="${i === S.caseIdx ? 'on' : ''}" title="${esc(x.name)}">${esc(x.name)}</button>`).join('')
    + (cfg.cases.length < 8 ? `<button class="add" data-add title="Add a load case" aria-label="Add a load case">${icon('plus')}</button>` : '');
  const w = c.loads.find(l => l.kind === 'weight'), loads = c.loads.filter(l => l.kind !== 'weight');
  $('#casebox').innerHTML = `<div class="fld"><span>Name</span><input data-c="name" value="${esc(c.name)}" maxlength="60">
      ${cfg.cases.length > 1 ? `<span title="How much this case counts when the shape is optimised">Weight</span><input data-c="weight" type="number" step="any" min="0" max="100" value="${c.weight}">` : ''}</div>
    <div class="addrow">${[['force', 'Force'], ['pressure', 'Pressure'], ['torque', 'Torque'], ['mass', 'Mass']].map(([k, t]) => `<button data-load="${k}">+ ${t}</button>`).join('')}
      ${cfg.cases.length > 1 ? '<span class="grow"></span><button data-delcase title="Delete this load case and its loads">Delete case</button>' : ''}</div>
    <div class="blist" id="loadlist">${loads.map(loadHtml).join('') || '<div class="mute mini">No loads yet</div>'}</div>
    <label class="weightrow"><input type="checkbox" data-own ${w ? 'checked' : ''}> Own weight
      ${w ? `<select data-own-dir>${opts(Object.keys(DIRS).map(k => [k, k]), dirKey(w.dir))}</select> x <input data-own-g type="number" step="any" min="0" value="${w.g ?? 1}" aria-label="g factor"> g` : ''}</label>`;
}
function renderSettings() {
  const st = S.cfg.settings, t = st.target, est = S.study.estimate;
  $('#setbox').innerHTML = `<div class="fld"><span title="How much material the shape may use">Target</span><select data-s="mode">${opts([['fraction', 'Share of the space'], ['mass', 'Mass']], t.mode)}</select>
    ${t.mode === 'mass' ? `<span>Mass (g)</span><input data-s="mass_g" type="number" step="any" min="0" value="${t.mass_g ?? ''}">`
      : `<span>Volume (%)</span><input data-s="fraction" type="number" step="1" min="5" max="90" value="${+(t.fraction * 100).toFixed(2)}">`}
    <span>Safety factor</span><input data-s="safety_factor" type="number" step="any" min="0.1" value="${st.safety_factor}">
    <span title="When the safety factor is below the target, run again with more material (at most 3 laps)">Add material if weak</span><input data-s="auto_adjust" type="checkbox" ${st.auto_adjust ? 'checked' : ''}>
    <span title="Thinnest strut or wall of the shape">Smallest member (mm)</span><input data-s="min_member" type="number" step="any" min="0" placeholder="auto${est ? ' ' + fmt(est.min_member_mm, 2) : ''}" value="${st.min_member ?? ''}">
    <span title="Build direction: keeps overhangs within 45 degrees">Print direction</span><select data-s="print_dir">${opts([['', 'None'], ...['+Z', '-Z', '+X', '-X', '+Y', '-Y'].map(k => [k, k])], st.print_dir || '')}</select>
    <span>Quality</span><select data-s="quality">${opts([['draft', 'Draft (fast)'], ['normal', 'Normal'], ['fine', 'Fine (slow)']], st.quality)}</select></div>
    ${est ? `<div class="mute mini" style="margin-top:6px">About ${kfmt(est.cells)} cells of ${fmt(est.cell_mm, 2)} mm, ~${est.memory_mb} MB</div>` : ''}`;
}
$('#setbox').addEventListener('input', e => {
  const k = e.target.dataset.s, st = S.cfg.settings; if (!k || e.target.type !== 'number') return;
  const v = parseFloat(e.target.value), ok = isFinite(v);
  if (k === 'fraction') { if (!(ok && v >= 5 && v <= 90)) return; st.target.fraction = v / 100; }
  else if (k === 'mass_g') { if (!(ok && v >= 0.01)) return; st.target.mass_g = v; }
  else if (k === 'safety_factor') { if (!(ok && v >= 0.1 && v <= 100)) return; st.safety_factor = v; }
  else if (k === 'min_member') { if (e.target.value === '') st.min_member = null; else if (ok && v >= 0.1 && v <= 500) st.min_member = v; else return; }
  touch();
});
$('#setbox').addEventListener('change', e => {
  const k = e.target.dataset.s, st = S.cfg.settings; if (!k || e.target.type === 'number') return;
  if (k === 'mode') {
    st.target.mode = e.target.value;
    if (st.target.mode === 'mass' && !st.target.mass_g) {
      const dens = st.material.density ?? S.materials[st.material.key]?.density ?? 1.2;
      st.target.mass_g = +(((S.study.design_info?.volume_mm3 || 10000) * dens / 1000) * st.target.fraction).toPrecision(3);
    }
  } else if (k === 'auto_adjust') st.auto_adjust = e.target.checked;
  else if (k === 'print_dir') st.print_dir = e.target.value || null;
  else if (k === 'quality') st.quality = e.target.value;
  touch(); if (k === 'mode') renderSettings();
});

function renderTree() {
  if (!S.cfg) return;
  treeStale = false;
  $('#sname').value = S.cfg.name;
  renderDesign();
  $('#regionlist').innerHTML = S.cfg.regions.map(regionHtml).join('') || '<div class="mute mini">None</div>';
  $('#suplist').innerHTML = S.cfg.supports.map(s => itemHtml(s, 'support', '', true)).join('') || '<div class="mute mini">None yet</div>';
  renderCases(); renderSettings();
}
function select(id) {
  S.active = id; if (id && S.mode !== 'setup') setMode('setup');
  renderTree(); paintSetup(); setHint();
}
function removeItem(id) {
  const c = S.cfg;
  c.regions = c.regions.filter(x => x.id !== id); c.supports = c.supports.filter(x => x.id !== id);
  for (const k of c.cases) k.loads = k.loads.filter(x => x.id !== id);
  if (S.active === id) S.active = null;
  touch(); renderTree(); paintSetup(); rebuildRegions(); setHint();
}
const anyItem = id => S.cfg.regions.find(x => x.id === id) || S.cfg.supports.find(x => x.id === id) || allLoads().find(x => x.id === id);
function editItem(e) {
  const box = e.target.closest('.bitem'), f = e.target.dataset.f; if (!box || !f) return;
  const it = anyItem(box.dataset.id); if (!it) return;
  const t = e.target, v = parseFloat(t.value), isNum = t.type === 'number';
  if (e.type === 'change' && (isNum || f === 'name')) return;       // those are handled while typing
  if (e.type === 'input' && t.tagName === 'SELECT') return;
  if (isNum && !isFinite(v)) return;
  let redraw = false;
  if (f === 'name') { if (!t.value.trim()) return; it.name = t.value; box.querySelector('.nm').textContent = it.name; }
  else if (f === 'magnitude') { if (it.kind === 'force' ? !(v > 0) : v === 0) return; it.magnitude = v; }
  else if (f === 'kg' || f === 'g') { if (!(v > 0)) return; it[f] = v; }
  else if (f === 'thickness') { if (!(v >= 0.05 && v <= 1000)) return; it.thickness = v; }
  else if (f === 'clearance') { if (!(v >= 0 && v <= 1000)) return; it.clearance = v; }
  else if (f === 'length') { if (!(v >= 0 && v <= 10000)) return; it.length = v; }
  else if (f === 'dirmode') { it.dir = { mode: t.value, ...(t.value === 'vector' ? { vec: it.dir?.vec || [0, 0, -1] } : {}) }; redraw = true; }
  else if (f === 'axismode') { it.axis = { mode: t.value, ...(t.value === 'vector' ? { vec: it.axis?.vec || [0, 0, 1], point: it.axis?.point ?? null } : {}) }; redraw = true; }
  else if (f === 'gdir') it.dir = [...DIRS[t.value]];
  else if (/^(vec|axis|point)[012]$/.test(f)) {
    const i = +f.slice(-1), key = f.slice(0, -1);
    const arr = key === 'vec' ? (it.dir.vec = [...(it.dir.vec || [0, 0, -1])]) : key === 'axis' ? (it.axis.vec = [...(it.axis.vec || [0, 0, 1])]) : (it.point = [...it.point]);
    arr[i] = v;
    if (key !== 'point' && !arr.some(x => x)) return;       // a zero vector is no direction: wait for the next digit
  } else if (f === 'source') {
    it.source = t.value;
    if (t.value === 'part') { it.part = sourceParts()[0]?.slug; it.version = 'latest'; for (const k of ['face_ids', 'face_ids_now', 'version_id', 'thickness', 'clearance', 'length', 'status', 'area', '_edited']) delete it[k]; loadRegionVersions(it.part); }
    else { delete it.part; delete it.version; Object.assign(it, { face_ids: [], version_id: S.design?.vid, status: 'empty', _edited: true }, it.kind === 'keep' ? { thickness: 3 } : { clearance: 0, length: 10 }); S.active = it.id; }
    redraw = true;
  } else if (f === 'part') { it.part = t.value; it.version = 'latest'; loadRegionVersions(it.part); redraw = true; }
  else if (f === 'version') it.version = t.value === 'latest' ? 'latest' : +t.value;
  touch();
  if (redraw) renderTree();
  if (f !== 'name') { rebuildGlyphs(); if (S.cfg.regions.includes(it)) rebuildRegions(); }
}
for (const root of [$('#regionlist'), $('#suplist'), $('#casebox')]) {
  root.addEventListener('input', editItem); root.addEventListener('change', editItem);
  root.addEventListener('click', e => {
    const box = e.target.closest('.bitem'); if (!box) return;
    const it = anyItem(box.dataset.id); if (!it) return;
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'del') return removeItem(it.id);
    if (act === 'clear') { it.face_ids = []; it._edited = true; it.version_id = S.design?.vid; it.status = 'empty'; touch(); renderTree(); paintSetup(); rebuildRegions(); return; }
    if (e.target.closest('.hd')) select(S.active === it.id ? null : it.id);
  });
}
const nextName = (base, list) => { let n = 1; while (list.some(x => x.name === `${base} ${n}`)) n++; return `${base} ${n}`; };
const newFaceItem = o => ({ ...o, face_ids: [], version_id: S.design?.vid, status: 'empty', area: 0, _edited: true });
function addItem(it, list) { list.push(it); touch(); select(it.id); rebuildRegions(); }
$('#addkeep').onclick = () => addItem(newFaceItem({ id: newId('r'), kind: 'keep', source: 'faces', name: nextName('Keep', S.cfg.regions), thickness: 3 }), S.cfg.regions);
$('#addkeepout').onclick = () => addItem(newFaceItem({ id: newId('r'), kind: 'keepout', source: 'faces', name: nextName('Keep-out', S.cfg.regions), clearance: 0, length: 10 }), S.cfg.regions);
$('#addsup').onclick = () => addItem(newFaceItem({ id: newId('s'), name: nextName('Support', S.cfg.supports) }), S.cfg.supports);
function addLoad(kind) {
  const c = S.cfg.cases[S.caseIdx], names = { force: 'Force', pressure: 'Pressure', torque: 'Torque', mass: 'Mass' };
  const l = newFaceItem({ id: newId('l'), kind, name: nextName(names[kind], allLoads()) });
  if (kind === 'force') Object.assign(l, { magnitude: 10, dir: { mode: 'normal_in' } });
  if (kind === 'pressure') l.magnitude = 0.1;
  if (kind === 'torque') Object.assign(l, { magnitude: 1, axis: { mode: 'auto' } });
  if (kind === 'mass') {
    const p = S.design ? designBox().getCenter(new THREE.Vector3()) : new THREE.Vector3();
    Object.assign(l, { kg: 0.5, point: p.toArray().map(x => +x.toFixed(1)), dir: [0, 0, -1], g: 1 });
  }
  addItem(l, c.loads);
}
function showCase(i) { S.caseIdx = i; if (allLoads().some(l => l.id === S.active)) S.active = null; renderCases(); paintSetup(); setHint(); }
$('#casetabs').onclick = e => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.dataset.add !== undefined) {
    S.cfg.cases.push({ id: newId('c'), name: nextName('Load case', S.cfg.cases), weight: 1, loads: [] }); touch(); return showCase(S.cfg.cases.length - 1);
  }
  if (S.mode !== 'setup') setMode('setup');
  showCase(+b.dataset.i);
};
$('#casebox').addEventListener('click', async e => {
  const k = e.target.dataset.load; if (k) return addLoad(k);
  if (e.target.closest('[data-delcase]')) {
    const c = S.cfg.cases[S.caseIdx];
    if (c.loads.length && !await ask(`Delete "${c.name}" and its ${c.loads.length} load${c.loads.length > 1 ? 's' : ''}?`, { ok: 'Delete', danger: true })) return;
    S.cfg.cases.splice(S.caseIdx, 1); S.active = null; touch(); showCase(Math.max(0, S.caseIdx - 1));
  }
});
$('#casebox').addEventListener('input', e => {
  const c = S.cfg.cases[S.caseIdx], k = e.target.dataset.c;
  if (k === 'name' && e.target.value.trim()) { c.name = e.target.value; const b = $(`#casetabs [data-i="${S.caseIdx}"]`); b.textContent = b.title = c.name; touch(); }
  if (k === 'weight') { const v = parseFloat(e.target.value); if (v >= 0 && v <= 100) { c.weight = v; touch(); } }
  if (e.target.dataset.ownG !== undefined) { const v = parseFloat(e.target.value), w = c.loads.find(l => l.kind === 'weight'); if (v > 0 && w) { w.g = v; touch(); } }
});
$('#casebox').addEventListener('change', e => {
  const c = S.cfg.cases[S.caseIdx];
  if (e.target.dataset.own !== undefined) {
    if (e.target.checked) c.loads.push({ id: newId('l'), kind: 'weight', name: nextName('Own weight', allLoads()), dir: [0, 0, -1], g: 1 });
    else c.loads = c.loads.filter(l => l.kind !== 'weight');
    touch(); renderCases(); rebuildGlyphs();
  }
  if (e.target.dataset.ownDir !== undefined) { c.loads.find(l => l.kind === 'weight').dir = [...DIRS[e.target.value]]; touch(); rebuildGlyphs(); }
});
$('#sname').oninput = e => { if (!e.target.value.trim()) return; S.cfg.name = e.target.value; touch(); renderCrumb(); };

async function loadVersions() {
  try { S.versions = (await api(`/api/projects/${encodeURIComponent(S.ref)}/parts/${S.cfg.design.part}/versions`)).reverse(); } catch { S.versions = []; }
}
async function loadRegionVersions(slug) {
  if (!slug || S.regionVersions[slug]) return;
  try { S.regionVersions[slug] = (await api(`/api/projects/${encodeURIComponent(S.ref)}/parts/${slug}/versions`)).reverse(); if (!typing()) renderTree(); } catch {}
}

// ---------------------------------------------------------------- runs
function renderRuns() {
  const runs = S.study.runs || [];
  $('#runlist').innerHTML = runs.map(r => `<div class="runitem ${S.run === r.n && S.mode !== 'setup' ? 'on' : ''}" data-n="${r.n}">
    <b>#${r.n}</b><span class="st ${r.status}">${statusLabel(r)}</span>${isVerify(r)
      ? `<span class="mute part" title="Check of ${esc(r.verify?.part_name)} v${r.verify?.version_num}">verify · ${esc(r.verify?.part_name)}</span>`
      : `<span class="mute">v${r.version_num} ${esc(r.quality)}</span>`}
    <span class="grow"></span>${r.safety_factor != null ? `<span title="Safety factor">SF ${fmt(r.safety_factor)}</span>` : ''}<button class="del" title="Delete this run and its results" ${isLive(r) ? 'disabled' : ''}>${icon('x')}</button></div>`).join('') || '<div class="mute mini">No runs yet</div>';
  for (const el of $('#runlist').querySelectorAll('.runitem')) {
    el.onclick = e => { if (!e.target.closest('.del')) openRun(+el.dataset.n); };
    el.querySelector('.del').onclick = () => deleteRun(+el.dataset.n);
  }
}
async function deleteRun(n) {
  if (!await ask(`Delete run #${n} and its results?`, { ok: 'Delete', danger: true })) return;
  try {
    await api(`/api/gens/${S.sid}/runs/${n}`, { method: 'DELETE' });
    if (S.run === n) { closeShape(); if (S.mode !== 'setup') setMode('setup'); }
    await refreshStudy(); toast(`Run #${n} deleted`, false);
  } catch (e) { toast(e.message); }
}
function closeShape() { empty(shapeGroup); S.R = null; S.run = null; S.view = null; previewKey = ''; previewTag = null; previewAt = 0; $('#r-log').hidden = true; if (probeDot) probeDot.visible = false; $('#sprobe').hidden = true; }
function showLog(r) {
  const text = (r?.log || '') + (r?.error && r.status === 'failed' ? `\n${r.error}` : '');
  $('#r-log').hidden = !text.trim(); const box = $('#logbox');
  if (box.textContent !== text) { box.textContent = text; box.scrollTop = 1e9; }
}
let openSeq = 0;
async function openRun(n) {
  const r = S.study.runs.find(x => x.n === n); if (!r) return;
  if (isLive(r)) { startPolling(n); setMode('live'); return; }
  const my = ++openSeq;
  try {
    const run = await api(`/api/gens/${S.sid}/runs/${n}`);
    const base = `/api/gens/${S.sid}/runs/${n}`;
    let R = null, shape = null, note = '';
    if (run.status === 'done' && run.summary) {
      try {
        const res = await api(`${base}/results`);
        R = { n, summary: run.summary, layout: res.layout, cases: new Map() };
        const worst = run.summary.cases.findIndex(c => c.id === run.summary.worst_case);
        S.resCase = Math.max(0, worst);
        await loadCase(R, S.resCase);
      } catch (e) { R = null; note = `No stress check for this run (${e.message}).`; }
    }
    if (!R) {                         // no check result: show the shape from the STL or the last preview
      shape = run.status === 'done' ? await bin(`${base}/stl`).then(parseStl).catch(() => null) : null;
      shape = shape || await bin(`${base}/preview`).then(parsePreview).catch(() => null);
    }
    if (my !== openSeq) return;
    closeShape(); S.run = n; S.view = { run, note }; S.R = R;
    if (R) buildResult(); else if (shape) showShape(shape, true);
    setMode('result'); renderRuns(); showLog(run);
  } catch (e) { toast(e.message); }
}

// ---------------------------------------------------------------- meshes of a run
function parsePreview(buf) {             // u32 V, u32 T, f32[3V], u32[3T]
  if (buf.byteLength < 8) return null;
  const [V, T] = new Uint32Array(buf, 0, 2);
  if (buf.byteLength !== 8 + V * 12 + T * 12) return null;
  return { V, T, pos: new Float32Array(buf, 8, V * 3), idx: new Uint32Array(buf, 8 + V * 12, T * 3) };
}
function parseStl(buf) {                 // binary STL
  if (buf.byteLength < 84) return null;
  const dv = new DataView(buf), T = dv.getUint32(80, true);
  if (buf.byteLength < 84 + T * 50) return null;
  const pos = new Float32Array(T * 9);
  for (let t = 0, o = 96; t < T; t++, o += 50) for (let k = 0; k < 9; k++) pos[t * 9 + k] = dv.getFloat32(o + k * 4, true);
  return { V: T * 3, T, pos, idx: null };
}
function showShape(s, flat) {
  empty(shapeGroup);
  if (!s || !s.V || !s.T) return;                     // nothing to draw yet
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(s.pos, 3));
  if (s.idx) geo.setIndex(new THREE.BufferAttribute(s.idx, 1));
  if (!flat) geo.computeVertexNormals();
  shapeGroup.add(new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color: SHAPE, metalness: 0.05, roughness: 0.65, side: THREE.DoubleSide, flatShading: flat })));
}

// ---------------------------------------------------------------- result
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
  $('#slegend .lt').textContent = `${fmt(hi)} ${unit}`; $('#slegend .lb').textContent = `${Math.abs(lo) < Math.abs(hi) * 1e-3 ? 0 : fmt(lo)} ${unit}`;
}
// colours exactly as in the legend, darkened only where the surface turns away, so that the form stays readable
const resultMaterial = () => new THREE.ShaderMaterial({ vertexColors: true, side: THREE.DoubleSide,
  vertexShader: 'varying vec3 vC; varying vec3 vP; void main(){ vC = color; vec4 p = modelViewMatrix * vec4(position, 1.0); vP = p.xyz; gl_Position = projectionMatrix * p; }',
  fragmentShader: 'varying vec3 vC; varying vec3 vP; void main(){ vec3 n = normalize(cross(dFdx(vP), dFdy(vP))); gl_FragColor = vec4(vC * (0.62 + 0.38 * abs(dot(n, normalize(vP)))), 1.0); }' });
async function loadCase(R, i) {
  if (R.cases.has(i)) return R.cases.get(i);
  const buf = await bin(`/api/gens/${S.sid}/runs/${R.n}/case/${i}`);
  const V = R.layout.vertices, T = R.layout.triangles;
  if (buf.byteLength < V * 32 + T * 12) throw new Error('the result file is incomplete');
  const c = { pos: new Float32Array(buf, 0, V * 3), disp: new Float32Array(buf, V * 12, V * 3), vm: new Float32Array(buf, V * 24, V),
    um: new Float32Array(buf, V * 28, V), idx: new Uint32Array(buf, V * 32, T * 3), V, T };
  c.range = {};
  for (const k of ['vm', 'um']) {
    let lo = 0, hi = 0;
    for (let v = 1; v < V; v++) { if (c[k][v] < c[k][lo]) lo = v; if (c[k][v] > c[k][hi]) hi = v; }
    c.range[k] = [lo, hi];
  }
  R.cases.set(i, c); return c;
}
const curCase = () => S.R?.cases.get(S.resCase);
function curScale() {                    // the slider at 0 shows the true shape; 100 exaggerates to 15 % of the part size
  const c = curCase(); if (!c || !c.V) return 0;
  const md = c.um[c.range.um[1]];
  return md > 1e-12 ? (S.scalePct / 100) * 0.15 * diag / md : 0;
}
function buildResult() {
  empty(shapeGroup);
  const c = curCase(); if (!c || !c.V || !c.T) return;
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(c.pos), 3));
  geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(c.V * 3), 3));
  geo.setIndex(new THREE.BufferAttribute(c.idx, 1));
  shapeGroup.add(new THREE.Mesh(geo, resultMaterial()));
  $('#scase').innerHTML = S.R.summary.cases.map((x, i) => `<option value="${i}">${esc(x.name)}</option>`).join('');
  $('#scase').value = S.resCase; $('#scase').hidden = S.R.summary.cases.length < 2;
  applyResult();
}
function applyResult() {
  const c = curCase(), mesh = shapeGroup.children[0]; if (!c || !mesh) return;
  const sc = curScale(), p = mesh.geometry.attributes.position.array;
  for (let i = 0; i < c.V * 3; i++) p[i] = c.pos[i] + sc * c.disp[i];
  mesh.geometry.attributes.position.needsUpdate = true; mesh.geometry.computeBoundingSphere(); mesh.geometry.boundingBox = null;
  const key = S.field === 'vm' ? 'vm' : 'um', a = c[key], [li, hi] = c.range[key], lo = a[li], span = a[hi] - lo || 1;
  const col = mesh.geometry.attributes.color.array, rgb = [0, 0, 0];
  for (let i = 0; i < c.V; i++) { cmap((a[i] - lo) / span, rgb); col[i * 3] = rgb[0]; col[i * 3 + 1] = rgb[1]; col[i * 3 + 2] = rgb[2]; }
  mesh.geometry.attributes.color.needsUpdate = true;
  drawLegend(lo, a[hi], S.field === 'vm' ? 'MPa' : 'mm');
  $('#sscalev').textContent = !sc ? '' : sc >= 10 ? `x${Math.round(sc)}` : `x${fmt(sc, 2)}`;
}
async function showResultCase(i) {
  if (!S.R) return;
  try { await loadCase(S.R, i); } catch (e) { $('#scase').value = S.resCase; return toast(e.message); }
  S.resCase = i; $('#scase').value = i; if (probeDot) probeDot.visible = false; $('#sprobe').hidden = true;
  buildResult(); renderRight();
}

// ---------------------------------------------------------------- markers + probe
function updateMarks() {
  const box = $('#smarks'), c = curCase(), mesh = shapeGroup.children[0];
  if (S.mode !== 'result' || !c || !mesh) { if (box.innerHTML) box.innerHTML = ''; return; }
  const key = S.field === 'vm' ? 'vm' : 'um', unit = S.field === 'vm' ? 'MPa' : 'mm', P = mesh.geometry.attributes.position.array, [lo, hi] = c.range[key];
  if (box.children.length !== 2) box.innerHTML = '<div></div><div></div>';
  [['max', hi, '#dc2626'], ['min', lo, '#2563eb']].forEach(([lab, v, colour], i) => {
    const el = box.children[i], p = new THREE.Vector3(P[v * 3], P[v * 3 + 1], P[v * 3 + 2]).project(camera);
    el.style.cssText = `left:${(p.x + 1) / 2 * vp.clientWidth}px;top:${(1 - p.y) / 2 * vp.clientHeight}px;--mk:${colour};display:${p.z < 1 ? 'block' : 'none'}`;
    const text = `${lab} ${Math.abs(c[key][v]) < Math.abs(c[key][hi]) * 1e-3 ? 0 : fmt(c[key][v])} ${unit}`;
    if (el.textContent !== text) el.textContent = text;
  });
}
function probe(ev) {
  const c = curCase(), mesh = shapeGroup.children[0], el = $('#sprobe');
  const h = c && mesh ? rayHit(ev, [mesh]) : null;
  if (!h) { el.hidden = true; if (probeDot) probeDot.visible = false; return; }
  const f = h.face, P = mesh.geometry.attributes.position, w = new THREE.Vector3();
  new THREE.Triangle(...[f.a, f.b, f.c].map(i => new THREE.Vector3().fromBufferAttribute(P, i))).getBarycoord(h.point, w);
  const mix = a => a[f.a] * w.x + a[f.b] * w.y + a[f.c] * w.z, r = canvas.getBoundingClientRect();
  el.hidden = false; el.innerHTML = `<b>${fmt(mix(c.vm))} MPa</b> von Mises<br>${fmt(mix(c.um))} mm displacement`;
  el.style.left = Math.min(ev.clientX - r.left + 12, vp.clientWidth - 170) + 'px'; el.style.top = Math.max(4, ev.clientY - r.top - 40) + 'px';
  if (!probeDot) { probeDot = new THREE.Mesh(new THREE.SphereGeometry(1, 12, 8), new THREE.MeshBasicMaterial({ color: 0xffffff, depthTest: false })); probeDot.renderOrder = 20; scene.add(probeDot); }
  probeDot.visible = true; probeDot.position.copy(h.point); probeDot.scale.setScalar(diag * 0.006);
}

// ---------------------------------------------------------------- modes
function applyVisibility() {
  const setup = S.mode === 'setup';
  designGroup.visible = regionGroup.visible = glyphs.visible = setup;
  shapeGroup.visible = !setup;
  ghostGroup.visible = !setup && (S.mode === 'live' || S.ghost);
}
function setMode(mode) {
  if (mode === 'result' && !S.view) {
    const r = designRuns().find(x => x.status === 'done') || designRuns().find(x => !isLive(x));     // never a verify run by default
    if (r) return openRun(r.n);
    toast('No results yet: press Run.', false); mode = 'setup';
  }
  if (mode === 'live' && !S.live) mode = 'setup';
  if (mode === 'live' && (S.mode !== 'live' || S.run !== S.live.n)) { closeShape(); S.run = S.live.n; }
  if (mode === 'result' && S.mode === 'live' && !S.view) mode = 'setup';
  S.mode = mode;
  for (const b of document.querySelectorAll('#smodes button')) b.classList.toggle('on', b.dataset.mode === mode);
  const coloured = mode === 'result' && !!curCase();
  $('#sresctl').hidden = mode !== 'result'; $('#colorctl').hidden = !coloured; $('#slegend').hidden = !coloured;
  if (mode !== 'result') { $('#sprobe').hidden = true; if (probeDot) probeDot.visible = false; }
  if (mode !== 'setup') { S.active = null; S.hover = null; renderTree(); }
  if (mode === 'setup') { $('#r-log').hidden = true; paintSetup(); }
  applyVisibility(); setHint(); renderRight(); renderRuns();
}
function setHint() {
  $('#shint').textContent = S.mode === 'setup' ? (S.active ? 'Click faces to add or remove them · Esc stops picking' : 'Add a support and a load, then click the faces they act on')
    : S.mode === 'live' ? (isVerify(S.live) ? 'Checking the re-modelled part' : 'The shape so far, inside the design space · middle-drag rotates')
      : curCase() ? 'Click the shape to probe a value · wheel zooms · middle-drag rotates · Space: views' : 'Wheel zooms · middle-drag rotates · Space: views';
}

// ---------------------------------------------------------------- right panel
function renderRunButton() {
  const st = S.study, live = st?.runs?.find(isLive);
  $('#runbtn').hidden = !!live; $('#cancelbtn').hidden = !live;
  const why = !st ? '' : st.problems?.length ? st.problems.join('\n') : '';
  $('#runbtn').disabled = !st || (!S.dirty && !!why);
  $('#runbtn').title = why || 'Compute the shape';
  $('#smodes [data-mode=live]').hidden = !live;
}
function curve(values) {
  if (!values || values.length < 2) return '';
  const lg = values.map(v => Math.log(Math.max(v, 1e-12))), lo = Math.min(...lg), hi = Math.max(...lg), span = hi - lo || 1;
  const pts = lg.map((v, i) => `${(4 + i / (lg.length - 1) * 272).toFixed(1)},${(74 - (v - lo) / span * 68).toFixed(1)}`).join(' ');
  return `<div class="mini mute" style="margin-top:10px" title="How much the shape gives way under the loads: lower is stiffer">Compliance: ${fmt(values.at(-1))} N·mm</div>
    <svg class="curve" viewBox="0 0 280 80" preserveAspectRatio="none" role="img" aria-label="Compliance per iteration"><polyline points="${pts}" fill="none" stroke="var(--acc)" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>`;
}
const dur = s => s >= 90 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`;
function liveCard(r) {
  const p = r.progress || {}, frac = p.max_iter ? Math.min(1, (p.iteration || 0) / p.max_iter) : 0;
  if (isVerify(r)) return `<h3>Run #${r.n}</h3><div><span class="st ${r.status}">${statusLabel(r)}</span></div>
    <div class="mute mini" style="margin-top:6px">${r.status === 'queued' ? 'Waiting for another run to finish.' : `${esc(r.verify?.part_name)} v${r.verify?.version_num}`}</div>`;
  return `<h3>Run #${r.n}</h3><div><span class="st ${r.status}">${LABEL[r.status]}</span></div>
    ${r.status === 'queued' ? '<div class="mute mini" style="margin-top:6px">Waiting for another run to finish.</div>' : `
    <div class="kv" style="margin-top:8px"><span>Iteration</span><span>${p.iteration || 0} of at most ${p.max_iter ?? '-'}</span>
    <span>Time left</span><span>${p.eta_s != null ? 'up to ' + dur(p.eta_s) : '-'}</span>
    ${p.lap > 1 ? `<span title="More material was needed for the safety factor">Lap</span><span>${p.lap} of at most 3</span>` : ''}</div>
    <div class="bar"><i style="width:${(r.status === 'optimizing' ? frac : r.status === 'preparing' ? 0 : 1) * 100}%"></i></div>${curve(p.compliance)}`}`;
}
const METHOD = { ccx: 'CalculiX', voxel: 'Voxel FEA' };
const sfCell = (v, target) => v == null ? '-' : `<span class="${v >= target ? 'ok' : 'bad'}">${fmt(v)}</span>`;
function compareHtml(s) {                 // a verify run against the newest generated shape
  const d = s.design_run;
  if (!d) return '<div class="note">There is no finished design run to compare with.</div>';
  const differ = d.method && d.method !== s.method;
  return `<h4>Against the generated shape</h4><table class="btab cmp"><tr><th></th><th>Mass (g)</th><th>SF</th></tr>
    <tr><td>This part</td><td>${fmt(s.mass_g)}</td><td>${sfCell(s.safety_factor, s.safety_target)}</td></tr>
    <tr><td>Generated, run #${d.n}</td><td>${fmt(d.mass_g)}</td><td>${sfCell(d.safety_factor, s.safety_target)}</td></tr></table>
    ${differ ? `<div class="flag">Checked with different methods (this part: ${esc(METHOD[s.method] || s.method)}, generated: ${esc(METHOD[d.method] || d.method)}): compare with care.</div>` : ''}`;
}
function resultCard() {
  const { run, note } = S.view, s = run.status === 'done' ? run.summary : null;
  const dl = run.status === 'done' ? `<a class="dlbtn" href="/api/gens/${S.sid}/runs/${run.n}/stl" download>Download STL</a>` : '';
  const verify = isVerify(run), v = run.verify;
  const head = verify ? `<h3>Verify run #${run.n}</h3><div class="note">${esc(v?.part_name)} v${v?.version_num}</div>` : `<h3>Result of run #${run.n}</h3>`;
  if (!s) return head + `<div><span class="st ${run.status}">${LABEL[run.status]}</span></div>`
    + (run.status === 'failed' ? `<div class="errbox">${esc(run.error)}</div>` : `<div class="note">${run.status === 'cancelled' ? 'The run was cancelled.' : 'This run has no result summary.'}</div>`)
    + (shapeGroup.children.length && run.status !== 'done' ? '<div class="note">The viewer shows the last shape before it stopped: unchecked, not for printing.</div>' : '') + dl;
  const target = s.safety_target, cell = x => sfCell(x, target), laps = s.laps || [], mixed = new Set(laps.map(l => l.method)).size > 1;
  const weak = s.full_design_safety_factor != null && s.full_design_safety_factor < target ? s.full_design_note : null;
  const voids = s.cavities?.count || 0;
  // the server repeats these two among its warnings and notes: each is said once, in its own place
  const warnings = (s.warnings || []).filter(t => t !== s.full_design_note), notes = (s.notes || []).filter(t => !(voids && /closed cavit/.test(t)));
  const maxDisp = Math.max(0, ...s.cases.map(c => c.max_disp?.value || 0));
  const saving = s.saving_pct == null ? '' : ` · ${fmt(Math.abs(s.saving_pct))} % ${s.saving_pct >= 0 ? 'lighter' : 'heavier'} than the full design space (${fmt(s.design_mass_g)} g)`;
  return head + `<div class="big">${fmt(s.mass_g)} g</div><div class="note">mass${saving}</div>
    <h4>Safety factor</h4><div class="${s.meets_target ? 'ok' : 'bad'} mini">${s.meets_target ? 'Target ' + fmt(target) + ' met' : 'Target ' + fmt(target) + ' not met'}</div>
    ${weak ? `<div class="flag bad weak">${esc(weak)}</div>` : ''}
    <table class="btab"><tr><th>Load case</th><th>SF</th><th>Max vM (MPa)</th><th>Disp (mm)</th></tr>${s.cases.map((c, i) =>
      `<tr data-case="${i}" class="${S.R && i === S.resCase ? 'on' : ''}"><td>${esc(c.name)}</td><td>${cell(c.safety_factor)}</td><td>${fmt(c.max_vm?.value)}</td><td>${fmt(c.max_disp?.value)}</td></tr>`).join('')}</table>
    ${verify ? compareHtml(s) : ''}
    <div class="kv"><span>Max deflection</span><span>${fmt(maxDisp)} mm</span>
    <span>Check</span><span>${esc(METHOD[s.method] || s.method)} ${s.method === 'voxel' || (s.method !== 'ccx' && s.approximate) ? '<span class="badge approx">approximate</span>' : ''}</span>
    <span>Strength</span><span>${fmt(s.strength_mpa)} MPa${s.printed ? ` (knock-down ${fmt(s.knockdown)})` : ''}</span>
    ${verify ? '' : `<span>Grid</span><span>${s.cells ? kfmt(s.cells) + ' cells of ' + fmt(s.cell_mm, 2) + ' mm' : '-'}</span>
    <span>Iterations</span><span>${s.iterations ?? '-'}${s.converged === false ? ' (not converged)' : ''}</span>`}
    <span>Time</span><span>${s.timings?.total_s != null ? dur(s.timings.total_s) : '-'}</span></div>
    ${note ? `<div class="flag">${esc(note)}</div>` : ''}
    ${voids ? `<div class="flag voids">${voids} closed cavit${voids === 1 ? 'y' : 'ies'} (${fmt(s.cavities.volume_mm3)} mm3): what is trapped inside cannot be removed.</div>` : ''}
    ${warnings.map(t => `<div class="flag">${esc(t)}</div>`).join('')}
    ${laps.length > 1 ? `<h4>Laps</h4><table class="btab"><tr><th>Lap</th><th>Volume</th><th>Mass (g)</th><th>SF</th></tr>${laps.map(l =>
      `<tr><td>${l.lap}${l.lap === s.best_lap ? ' (used)' : ''}${mixed && l.method ? ` <span class="mute lapm">${esc(METHOD[l.method] || l.method)}</span>` : ''}</td><td>${l.volume_fraction != null ? Math.round(l.volume_fraction * 100) + ' %' : '-'}</td><td>${fmt(l.mass_g)}</td><td>${cell(l.safety_factor)}</td></tr>`).join('')}</table>` : ''}
    ${[...notes, ...(s.print_notes || [])].map(t => `<div class="note">${esc(t)}</div>`).join('')}
    ${dl}${S.study.part_changed ? '<div class="changed">The part changed since the last finished run.</div>' : ''}`;
}
function setupCard() {
  const st = S.study, p = st.problems || [], last = st.runs?.[0];
  return `<h3>${p.length ? 'Not ready yet' : 'Ready to run'}</h3>`
    + (p.length ? `<ul class="mini">${p.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : '<div class="mini">Everything is set. Press <b>Run</b>.</div>')
    + (st.warnings || []).map(t => `<div class="flag">${esc(t)}</div>`).join('')
    + (last?.status === 'failed' ? `<div class="errbox"><b>Run #${last.n} failed:</b> ${esc(last.error)}</div>` : '')
    + (S.engine && !S.engine.available ? `<div class="errbox">The solver is not available on the server: ${esc(S.engine.message)}</div>` : '')
    + (st.part_changed ? '<div class="changed">The part changed since the last finished run.</div>' : '');
}
let cardHtml = '';
function renderRight() {
  if (!S.study) return;
  const live = S.live;
  // a run in progress is always shown, except while an older result is open
  const h = S.mode === 'result' && S.view ? resultCard() : live && isLive(live) ? liveCard(live) : setupCard();
  if (h !== cardHtml) $('#r-card').innerHTML = cardHtml = h;
}
$('#r-card').onclick = e => { const tr = e.target.closest('tr[data-case]'); if (tr && S.R) showResultCase(+tr.dataset.case); };

// ---------------------------------------------------------------- running
function banner(msg, err) {
  const b = $('#sbanner'); b.hidden = !msg; b.textContent = msg || ''; b.className = err ? 'err' : '';
  if (err) setTimeout(() => { if (b.textContent === msg) b.hidden = true; }, 9000);
}
async function runIt() {
  if (!await save()) return;
  if (S.study.problems?.length) { toast(S.study.problems[0]); setMode('setup'); return; }
  $('#runbtn').disabled = true;
  try {
    const r = await api(`/api/gens/${S.sid}/run`, { method: 'POST' });
    $('#sbanner').hidden = true;
    S.live = r; await refreshStudy(); startPolling(r.n); setMode('live');
  } catch (e) { banner(e.message, true); toast(e.message.split('\n')[0]); renderRunButton(); }
}
$('#runbtn').onclick = runIt;
$('#cancelbtn').onclick = async () => {
  const live = S.study.runs.find(isLive); if (!live) return;
  try { await api(`/api/gens/${S.sid}/runs/${live.n}/cancel`, { method: 'POST' }); } catch (e) { toast(e.message); }
};
let previewAt = 0, previewTag = null, previewKey = '';
function startPolling(n) {
  if (S.polling?.n === n) return;
  clearTimeout(S.polling?.t);
  S.polling = { n, t: setTimeout(tick, 100) }; previewAt = 0; previewTag = null; previewKey = '';
}
async function updatePreview(r) {
  const key = `${r.status}:${r.progress?.lap}:${r.progress?.iteration}`;
  if (!(r.progress?.lap > 1) && !(r.progress?.iteration >= 2)) return;      // the first preview is written after the first iteration
  if (key === previewKey || performance.now() - previewAt < 2000) return;
  previewAt = performance.now();
  const res = await fetch(`/api/gens/${S.sid}/runs/${r.n}/preview`, { cache: 'no-store' });
  if (!res.ok) return;                       // no preview yet
  previewKey = key;
  const tag = res.headers.get('etag');
  if (tag && tag === previewTag && shapeGroup.children.length) { res.body?.cancel(); return; }
  const shape = parsePreview(await res.arrayBuffer());
  if (!shape || S.mode !== 'live' || S.run !== r.n) { previewKey = ''; return; }
  previewTag = tag; showShape(shape, shape.T > 60000);
}
async function tick() {
  const poll = S.polling; if (!poll) return;
  try {
    const r = await api(`/api/gens/${S.sid}/runs/${poll.n}`);
    if (S.polling !== poll) return;
    S.live = r;
    if (isLive(r)) {
      const brief = S.study.runs.find(x => x.n === r.n);
      if (brief?.status !== r.status) { if (brief) brief.status = r.status; else await refreshStudy(); renderRuns(); renderRunButton(); }
      renderRight();
      if (S.mode === 'live' && S.run === r.n) { showLog(r); if (!shapeGroup.children.length) previewTag = null; await updatePreview(r); }
      poll.t = setTimeout(tick, 1000); return;
    }
    const watching = S.mode === 'live';
    S.polling = null; S.live = null;
    await refreshStudy();
    if (watching) await openRun(r.n); else { renderRight(); renderRunButton(); }
    if (r.status === 'done') toast(`Run #${r.n} finished`, false);
    else banner(r.status === 'failed' ? `Run #${r.n} failed: ${r.error}` : `Run #${r.n} cancelled`, r.status === 'failed');
  } catch (e) {
    if (e.status === 404) { S.polling = null; S.live = null; closeShape(); await refreshStudy().catch(gone); setMode('setup'); return; }
    if (S.polling === poll && e.message !== 'login required') poll.t = setTimeout(tick, 2500);
  }
}

// ---------------------------------------------------------------- buttons, canvas input
$('#sdup').onclick = async () => { await save(); try { const d = await api(`/api/gens/${S.sid}/duplicate`, { method: 'POST' }); location.hash = `#/${S.ref}/${d.id}`; } catch (e) { toast(e.message); } };
$('#sdel').onclick = async () => {
  if (!await ask(`Delete the study "${S.study.name}" and all its results?`, { ok: 'Delete', danger: true })) return;
  clearTimeout(saveT); S.dirty = false;
  try { await api(`/api/gens/${S.sid}`, { method: 'DELETE' }); } catch (e) { return toast(e.message); }
  if (opener && !opener.closed) window.close(); else location.href = `/#/${S.ref}`;
};
for (const b of document.querySelectorAll('#smodes button')) b.onclick = () => { if (S.study) setMode(b.dataset.mode); };
for (const b of document.querySelectorAll('[data-view]')) b.onclick = () => b.dataset.view === 'fit' ? nav.fit() : nav.setView(b.dataset.view);
$('#scase').onchange = e => showResultCase(+e.target.value);
$('#sfield').onchange = e => { S.field = e.target.value; applyResult(); };
$('#sscale').oninput = e => { S.scalePct = +e.target.value; applyResult(); };
$('#sghost').onclick = e => { S.ghost = !S.ghost; e.target.classList.toggle('on', S.ghost); applyVisibility(); };

let down = null, hoverRaf = 0;
canvas.addEventListener('pointerdown', e => { if (e.button === 0) down = { x: e.clientX, y: e.clientY }; });
canvas.addEventListener('pointerup', e => {
  if (e.button !== 0 || !down) return;
  const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y) > 4; down = null; if (moved) return;
  if (S.mode === 'result') return probe(e);
  if (S.mode !== 'setup' || !S.design) return;
  const h = rayHit(e, [S.design.mesh]); if (h) pickFace(S.design.faceOfTri[h.faceIndex]);
});
canvas.addEventListener('pointermove', e => {
  if (S.mode !== 'setup' || !S.active || e.buttons || hoverRaf) return;
  hoverRaf = requestAnimationFrame(() => {
    hoverRaf = 0; const h = S.design && rayHit(e, [S.design.mesh]), f = h ? S.design.faceOfTri[h.faceIndex] : null;
    if (f !== S.hover) { S.hover = f; paintSetup(); }
  });
});
canvas.addEventListener('pointerleave', () => { if (S.hover != null) { S.hover = null; if (S.mode === 'setup') paintSetup(); } });
addEventListener('keydown', e => { if (e.key === 'Escape' && S.active && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || '')) select(null); });

// ---------------------------------------------------------------- load
function renderCrumb() {
  $('#crumb').innerHTML = `/ <a href="/#/${esc(S.ref)}" title="Open the project">${esc(S.study?.project || S.ref)}</a> &rsaquo; <b>${esc(S.cfg?.name || '')}</b> <span class="mute">generative design</span>`;
  document.title = `${S.cfg?.name || 'Generative design'} - Clad`;
}
function gone() { banner('', false); const b = $('#sbanner'); b.hidden = false; b.className = 'err'; b.textContent = 'This study does not exist (any more).'; $('#runbtn').disabled = true; }
async function refreshStudy() {
  const st = await api(`/api/gens/${S.sid}`);
  if (S.dirty || S.saving) { S.study.runs = st.runs; S.study.part_changed = st.part_changed; renderRuns(); renderRight(); renderRunButton(); return; }
  await absorb(st);
  const live = st.runs.find(isLive);           // a run started elsewhere (the CLI, another window) is followed too
  if (live && !S.polling) { S.live = live; startPolling(live.n); renderRight(); renderRunButton(); }
}
async function init() {
  const m = location.hash.match(/^#\/([^/]+)\/(\d+)/);
  const fail = msg => { const b = $('#sbanner'); b.hidden = false; b.className = 'err'; b.textContent = msg; };
  if (!m) return fail('Open a study from Clad (Generative design in a part).');
  S.ref = decodeURIComponent(m[1]); S.sid = +m[2];
  try {
    const st = await api(`/api/gens/${S.sid}`);
    const [mats, status, parts] = await Promise.all([api('/api/sim-materials'), api('/api/gen-status'), api(`/api/projects/${encodeURIComponent(S.ref)}/parts`)]);
    S.mats = mats.materials; S.materials = Object.fromEntries(mats.materials.map(x => [x.key, x])); S.engine = status.engine; S.parts = parts;
    const sp = $('#solverpill'); sp.hidden = status.engine.available;
    if (!status.engine.available) { sp.classList.add('off'); sp.lastElementChild.textContent = 'Solver missing'; sp.title = status.engine.message; }
    S.study = st; S.cfg = cfgFromStudy(st);
    await loadVersions();
    for (const r of S.cfg.regions) if (r.source === 'part') loadRegionVersions(r.part);
    await absorb(st); setSave('Saved'); setHint();
    if (!st.design_info) banner(st.problems?.[0] || 'This part has no successful build yet.', true);
    const live = st.runs.find(isLive), done = designRuns().find(r => r.status === 'done');
    if (live) { S.live = live; startPolling(live.n); setMode('live'); }
    else if (done && designRuns()[0] === done) await openRun(done.n); else setMode('setup');
  } catch (e) {
    if (e.message === 'login required') return;
    if (e.status === 404) gone(); else fail(e.message);
  }
}
addEventListener('hashchange', () => location.reload());
addEventListener('focus', () => { if (S.study && !S.dirty && !S.saving && !S.polling) refreshStudy().catch(() => {}); });
// leaving with unsaved work: it is sent along without asking, and the request outlives the page
addEventListener('pagehide', () => {
  if (!(S.dirty || S.saving)) return;
  const body = JSON.stringify(payload());      // (a browser takes at most 64 KB along)
  fetch(`/api/gens/${S.sid}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body, keepalive: body.length < 60000 }).catch(() => {});
});

const frames = createFrames({ renderer, scene, camera, canvas, twoPass: true,   // ondemand.js: draw only when something changed
  state: () => [S.mode, S.field, S.run, S.resCase].join() });
function loop() {
  requestAnimationFrame(loop);
  nav.update();
  if (frames.due()) { renderer.render(scene, camera); updateMarks(); frames.done(); }
}
loop(); init();
// for tests / debugging
window.__gen = { S, nav, camera, scene, renderer, shapeGroup, regionGroup, ghostGroup, glyphs, openRun, setMode, showShape, buildResult, applyResult,
  pixelOfShape() {            // a screen pixel on the shape shown, or null
    const r = canvas.getBoundingClientRect();
    for (let j = 1; j < 60; j++) for (let i = 1; i < 60; i++) {
      const ev = { clientX: r.left + r.width * i / 60, clientY: r.top + r.height * j / 60 };
      if (rayHit(ev, pickables()) && document.elementFromPoint(ev.clientX, ev.clientY) === canvas) return [ev.clientX, ev.clientY];
    }
    return null;
  },
  pixelOfFace(fid) {          // a screen pixel where `fid` of the design space is the visible face (scans a grid), or null
    if (!S.design) return null;
    const r = canvas.getBoundingClientRect();
    for (let j = 1; j < 90; j++) for (let i = 1; i < 90; i++) {
      const ev = { clientX: r.left + r.width * i / 90, clientY: r.top + r.height * j / 90 }, h = rayHit(ev, [S.design.mesh]);
      if (h && S.design.faceOfTri[h.faceIndex] === fid && document.elementFromPoint(ev.clientX, ev.clientY) === canvas) return [ev.clientX, ev.clientY];
    }
    return null;
  } };
