import * as THREE from 'three';
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js';
import { Nav } from './nav.js';
import { createSection } from './section.js';
import { createAsmMove } from './asmmove.js';
import { createAsmMenu } from './asmmenu.js';
import { openWindow } from './appwindow.js';
import { Overlay, faceBoundary, STYLE, lineMaterial, disposeLineMat, setLineResolution, segGeometry, glowMaterial, glowTick, screenDot } from './selection.js';
import { icon } from './icons.js';
import { createSectionProfile } from './sectionprofile.js';
import { createLasso, collect, mergeLasso, selKey } from './lasso.js';
import { createFrames } from './ondemand.js';
import { instanceEdges, chooseEdgeLevels, disposeEdges } from './edges.js';
import { setPlanes, hideTiny } from './lean.js';
import { accelerate } from './bvh.js';
import { screenCandidates } from './pickfast.js';
import { addThreads, threadAttributes, threadText, threadsOn } from './threads.js';
import { createPrintlist } from './printlist.js';
import { askText } from './dialog.js';

// ---------------------------------------------------------------- helpers
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const api = async (path, opt = {}) => {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opt,
    body: opt.body && typeof opt.body !== 'string' ? JSON.stringify(opt.body) : opt.body });
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') && r.status !== 204 ? await r.json() : null;
  if (!r.ok) { if (r.status === 401) window.CladAccount?.onUnauth(); const e = new Error(data?.detail || data?.error || r.statusText); e.data = data; e.status = r.status; throw e; }
  return data;
};
const fmt = (n, d = 2) => (+n).toFixed(d).replace(/\.?0+$/, '');
const ago = t => { const s = Date.now() / 1000 - t; return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)}m ago` : s < 86400 ? `${Math.floor(s / 3600)}h ago` : new Date(t * 1000).toLocaleDateString(); };

const HINT = '';      // no standing hint line: the mouse and keys are listed under the ? button (nav.js)
const COL = { base: new THREE.Color(0xcfc8bf), hover: new THREE.Color(0xf0e9e0), sel: new THREE.Color(0xf4a27c),
  comment: new THREE.Color(0xff6b3d), check: new THREE.Color(0xdc2626) };

// ---------------------------------------------------------------- state
const S = {
  view: 'asm', part: null, selInst: null, asm: null, check: null, psig: '',
  project: null, versionId: null, version: null, mesh: null, comments: [],
  mode: 'face', selection: [], hover: null, focusComment: null, highlightCheck: null,
  section: { on: false },
  showEdges: true, followLatest: true, lastSig: '', measure: false, dims: false, pres: null,
};

// ---------------------------------------------------------------- three.js setup
const canvas = $('#c');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(Math.min(2, devicePixelRatio));
renderer.localClippingEnabled = true;
const scene = new THREE.Scene();
const dark = true;   // dark-only UI
scene.background = new THREE.Color(dark ? 0x0b0d10 : 0xeef0f3);
THREE.Object3D.DEFAULT_UP.set(0, 0, 1);
const camera = new THREE.PerspectiveCamera(35, 1, 0.1, 100000);
camera.up.set(0, 0, 1);
const controls = new Nav(camera, canvas, $('#viewport'), {
  active: () => !$('#proj').hidden && (S.view === 'part' || S.view === 'asm'),
  surfacePoint: ev => surfaceHit(ev),
  pivotPoint: ev => { const p = !S.mesh && S.view !== 'asm' ? null : pickMeasure(ev); if (!p?.point) return null; const v = new THREE.Vector3(...p.point); const r = p.inst && instRec(p.inst); if (r) v.add(r.ofs); return v; },
  leftBusy: ev => S.view === 'asm' && !printlist.on && !!hitInstance(ev) || section.busy() || (asmMove?.busy() ?? false),
  selectedFace: () => selectedFaceInfo(),
  toast: (m, err) => toast(m, err !== false),
});
scene.add(new THREE.HemisphereLight(0xffffff, 0x8a847d, 1.6));
const keyLight = new THREE.DirectionalLight(0xffffff, 1.6);
camera.add(keyLight); keyLight.position.set(1, 2, 3); scene.add(camera);

const clipPlane = new THREE.Plane(new THREE.Vector3(0, 0, -1), 0);
const world = new THREE.Group(); scene.add(world);
scene.onBeforeRender = chooseEdgeLevels;      // edge detail per instance, also for snapshots (edges.js)
let partMesh, capMesh, edgeLines, vertPoints, grid, markerGroup = new THREE.Group();
scene.add(markerGroup);
const overlay = new Overlay(markerGroup, () => S.section.on ? [clipPlane] : []);
const rimMats = new Set();
let faceOfTri = null, vertRange = [], bbox = new THREE.Box3(), diag = 100;

function resize() {
  const vp = $('#viewport'); const w = vp.clientWidth, h = vp.clientHeight;
  if (!w || !h) return;
  renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix(); setLineResolution(w, h);
}
new ResizeObserver(resize).observe($('#viewport'));

function dotTex() {
  if (dotTex.t) return dotTex.t;
  const c = document.createElement('canvas'); c.width = c.height = 64; const x = c.getContext('2d');
  x.fillStyle = '#fff'; x.beginPath(); x.arc(32, 32, 30, 0, 7); x.fill();
  return dotTex.t = new THREE.CanvasTexture(c);
}
function clearWorld() {
  for (const o of [...world.children]) { world.remove(o); o.geometry?.dispose(); if (o === edgeLines) disposeLineMat(o.material); }
  overlay.clear();
  clearMeasures(); clearDims();
  partMesh = capMesh = edgeLines = vertPoints = faceOfTri = null; vertRange = [];      // they keep the mesh alive
}

// meshload.js already gives typed arrays: used as they are. The JSON fallback has plain ones, converted in place so that they can go.
function typedMesh(mesh) {
  if (!(mesh.positions instanceof Float32Array)) mesh.positions = new Float32Array(mesh.positions);
  if (!(mesh.indices instanceof Uint32Array)) mesh.indices = new Uint32Array(mesh.indices);
  return mesh;
}

function buildScene(mesh, report) {
  clearWorld();
  const { positions: pos, indices: idx } = typedMesh(mesh);
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  geo.setIndex(new THREE.BufferAttribute(idx, 1));
  geo.computeVertexNormals();
  const colors = new Float32Array(pos.length);
  geo.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  // triangle -> face, face -> vertex range
  faceOfTri = new Int32Array(idx.length / 3);
  vertRange = mesh.faceRanges.map(([start, count], fid) => {
    let lo = Infinity, hi = -1;
    for (let t = start; t < start + count; t++) {
      faceOfTri[t] = fid;
      for (let k = 0; k < 3; k++) { const v = idx[t * 3 + k]; if (v < lo) lo = v; if (v > hi) hi = v; }
    }
    return [lo, hi];
  });
  const mat = new THREE.MeshStandardMaterial({ vertexColors: true, metalness: 0.05, roughness: 0.65,
    clippingPlanes: [], side: THREE.FrontSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });
  addThreads(geo, mat, mesh);
  partMesh = accelerate(new THREE.Mesh(geo, mat)); world.add(partMesh);
  // inside of the part, visible only through a section cut ("cap")
  capMesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: 0xe0564a, side: THREE.BackSide, clippingPlanes: [] }));
  capMesh.visible = false; world.add(capMesh);

  // edges (screen-space width, 1 px) and vertices (round dots, only in vertex mode)
  const seg = [];
  for (const e of mesh.edges) for (let i = 0; i < e.points.length - 1; i++) seg.push(...e.points[i], ...e.points[i + 1]);
  edgeLines = new LineSegments2(segGeometry(new Float32Array(seg)), lineMaterial(dark ? 0x0b0d10 : 0x2b303a, 1, { clippingPlanes: [] }));
  edgeLines.raycast = () => {}; edgeLines.visible = S.showEdges; world.add(edgeLines);
  const vg = new THREE.BufferGeometry();
  vg.setAttribute('position', new THREE.Float32BufferAttribute(mesh.vertices.flatMap(v => v.pos), 3));
  vertPoints = new THREE.Points(vg, new THREE.PointsMaterial({ color: 0x1f2937, size: 6, sizeAttenuation: false, clippingPlanes: [], alphaTest: 0.5, transparent: true, map: dotTex() }));
  vertPoints.visible = S.mode === 'vertex'; world.add(vertPoints);

  geo.computeBoundingBox(); bbox.copy(geo.boundingBox); diag = bbox.getSize(new THREE.Vector3()).length() || 100;
  controls.setBounds(bbox.getCenter(new THREE.Vector3()), diag);
  applySection(); paint(); if (S.dims) rebuildDims();
  hlSync();
}

function axesAt(p, L) {
  const g = new THREE.Group();
  [[1, 0, 0, 0xe11d48], [0, 1, 0, 0x16a34a], [0, 0, 1, 0x2563eb]].forEach(([x, y, z, c]) => {
    g.add(new THREE.ArrowHelper(new THREE.Vector3(x, y, z), p.clone(), L, c, L * 0.2, L * 0.1));
  });
  return g;
}

// ---------------------------------------------------------------- colors / highlights
function setFaceColor(colors, fid, col) {
  const [lo, hi] = vertRange[fid] || [0, -1];
  for (let v = lo; v <= hi; v++) col.toArray(colors, v * 3);
}
function paint() {
  if (S.view === 'asm') return paintAsm();
  if (!partMesh) return;
  const attr = partMesh.geometry.attributes.color, colors = attr.array;
  if (!partMesh.userData.base) { for (let f = 0; f < vertRange.length; f++) setFaceColor(colors, f, COL.base); partMesh.userData.base = true; attr.needsUpdate = true; }
  overlayDraw(S.mesh && { geo: partMesh.geometry, mesh: S.mesh }, null);
}
// selection / hover / comment / check visuals: translucent face fill + outline, Line2 edges, dots
function overlayDraw(t0, toTarget) {
  overlay.clear();
  const fc = (S.edit || S.focusComment) && S.comments.find(c => c.id === (S.edit || S.focusComment));      // the comment in the edit tray wins
  const tgt = s => toTarget ? toTarget(s) : t0 && { t: t0, m: null };
  const go = (s, style) => { const x = tgt(s); if (x) overlay.draw(toTarget ? { ...s, local: s.local ?? s.point } : s, x.t, style, x.m); };
  const fsels = S.edit === fc?.id && window.CladEditTray?.sels() || fc?.selections;      // the tray's live selection list while editing
  if (fc && fc.match !== 'lost') fsels.forEach(s => { if (s.kind !== 'section' && (toTarget || !s.part || s.part === fc.part)) go(toTarget ? { ...s, inst: s.instance ?? fc.instance_id, local: s.point } : s, STYLE.comment); });
  if (S.highlightCheck) S.highlightCheck.forEach(a => go(a, STYLE.check));
  if (S.hover && !S.selection.some(s => s.kind === S.hover.kind && s.id === S.hover.id && s.inst === S.hover.inst)) go(S.hover, STYLE.hover);
  S.selection.forEach(s => s.kind !== 'section' && go(s, STYLE.sel));
}

// ---------------------------------------------------------------- picking
const ray = new THREE.Raycaster();
const ndc = new THREE.Vector2();
function toNdc(ev) {
  const r = canvas.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  return [ev.clientX - r.left, ev.clientY - r.top, r];
}
function project(p, rect) {
  const v = new THREE.Vector3(...p).project(camera);
  return [(v.x + 1) / 2 * rect.width, (1 - v.y) / 2 * rect.height, v.z];
}
const occRay2 = new THREE.Raycaster();
function visibleFromCamera(p, objs) {      // is the world point p seen from the camera (not behind other surfaces)?
  const dir = p.clone().sub(camera.position), dist = dir.length();
  occRay2.set(camera.position, dir.normalize()); occRay2.far = dist;
  const h = occRay2.intersectObjects(objs, false).find(x => visibleBySection(x.point.toArray()));
  return !h || h.distance > dist - diag * 0.004 - dist * 0.003;
}
function visibleBySection(p) { return !S.section.on || clipPlane.distanceToPoint(new THREE.Vector3(...p)) >= -1e-6; }

function pick(ev, mode = S.mode, tol) {
  if (S.view === 'asm') return pickAsm(ev, mode, tol);
  if (!partMesh) return null;
  const [mx, my, rect] = toNdc(ev);
  ray.setFromCamera(ndc, camera);
  const hits = ray.intersectObject(partMesh, false).filter(h => visibleBySection(h.point.toArray()));
  const hit = hits[0];
  if (mode === 'part') return hit ? { kind: 'part' } : null;
  if (mode === 'face' || mode === 'point') {
    if (!hit) return null;
    const fid = faceOfTri[hit.faceIndex];
    if (mode === 'face') return { kind: 'face', id: fid, point: hit.point.toArray().map(v => +v.toFixed(4)) };
    const n = hit.face.normal.clone().transformDirection(partMesh.matrixWorld);
    return { kind: 'point', id: fid, point: hit.point.toArray().map(v => +v.toFixed(4)), pointNormal: n.toArray().map(v => +v.toFixed(4)) };
  }
  const objs = [partMesh], seen = p => visibleFromCamera(new THREE.Vector3(...p), objs);
  if (mode === 'vertex') {
    const cand = [], lim = tol ?? 12;
    for (const v of S.mesh.vertices) {
      if (!visibleBySection(v.pos)) continue;
      const [x, y, z] = project(v.pos, rect); if (z > 1) continue;
      const d = Math.hypot(x - mx, y - my); if (d < lim) cand.push([d, v]);
    }
    cand.sort((a, b) => a[0] - b[0]);
    const best = cand.slice(0, 8).find(c => seen(c[1].pos))?.[1];
    return best && { kind: 'vertex', id: best.id, point: best.pos };
  }
  if (mode === 'edge') {
    const cand = [], lim = tol ?? 9;
    for (const e of S.mesh.edges) {
      for (let i = 0; i < e.points.length - 1; i++) {
        const a = e.points[i], b = e.points[i + 1];
        if (!visibleBySection(a) && !visibleBySection(b)) continue;
        const [ax, ay, az] = project(a, rect), [bx, by, bz] = project(b, rect); if (az > 1 || bz > 1) continue;
        const dx = bx - ax, dy = by - ay, L2 = dx * dx + dy * dy;
        const t = L2 ? Math.max(0, Math.min(1, ((mx - ax) * dx + (my - ay) * dy) / L2)) : 0;
        const d = Math.hypot(ax + t * dx - mx, ay + t * dy - my);
        if (d < lim) cand.push([d, e, a.map((v, k) => v + t * (b[k] - v))]);
      }
    }
    cand.sort((x, y) => x[0] - y[0]);
    const seenIds = new Set(); let c = null;
    for (const x of cand) { if (seenIds.has(x[1].id)) continue; seenIds.add(x[1].id); if (seenIds.size > 8) break; if (seen(x[2])) { c = x; break; } }
    return c && { kind: 'edge', id: c[1].id, ...(tol != null && { point: c[2].map(v => +v.toFixed(4)) }) };
  }
  return null;
}

const pickMeasure = ev => pick(ev, 'vertex', 10) || pick(ev, 'edge', 8) || pick(ev, 'face');
// world point of the surface under the cursor (zoom to cursor), honouring the section cut
function surfaceHit(ev) {
  toNdc(ev); ray.setFromCamera(ndc, camera);
  const objs = S.view === 'asm' ? asmRecs.filter(r => r.group.visible).map(r => r.mesh3) : (partMesh ? [partMesh] : []);
  const h = ray.intersectObjects(objs, false).find(x => visibleBySection(x.point.toArray()));
  return h ? h.point.clone() : null;
}
function hitInstance(ev, caps) {        // caps: a click on a cut face counts for the cut instance (printlist)
  if (S.view !== 'asm') return null;
  toNdc(ev); ray.setFromCamera(ndc, camera);
  const h = ray.intersectObjects(asmRecs.filter(r => r.group.visible).flatMap(r => caps ? [r.mesh3, r.cap] : [r.mesh3]), false).find(x => visibleBySection(x.point.toArray()));
  return h ? { inst: h.object.userData.inst, point: h.point.clone() } : null;
}
// the selected planar face in world coordinates (Ctrl+8, section "align to face")
function selectedFaceInfo() {
  const s = [...S.selection].reverse().find(x => x.kind === 'face' || x.kind === 'point');
  if (!s) return null;
  const m = meshOf(s), f = m?.faces?.[s.id]; if (!f || !f.normal) return null;
  if (f.type && f.type !== 'PLANE') return null;
  const r = s.inst ? instRec(s.inst) : null;
  const c = new THREE.Vector3(...f.center), n = new THREE.Vector3(...f.normal);
  if (r) { c.applyMatrix4(r.group.matrixWorld); n.transformDirection(r.group.matrixWorld); }
  return { center: c, normal: n.normalize() };
}
const FACE_NAMES = { PLANE: 'Flat face', CYLINDER: 'Round face', CONE: 'Conical face', SPHERE: 'Ball face', TORUS: 'Rounded face' };
// the server's descriptions (also read by the Designer) carry numbers: the same words without them
const plainDesc = d => String(d).replace(/\b(face|edge|vertex) #\d+ /g, '$1 ').replace(/\(instance #\d+ /g, '(').replace(/^#\d+ /, '');
function describe(s) {
  if (s.kind === 'part') {      // whole part / instance (live selection: inst; stored on a comment: part, partName, instance, instanceName)
    const iid = s.inst ?? s.instance, i = iid != null ? instOf(iid) : null;
    const nm = s.partName || i?.part_name || S.part?.name || s.part || '?', inm = i?.name || s.instanceName;
    const fl = i?.flex?.compression_mm ? ` · ${fmt(i.flex.length)} of ${fmt(i.flex.free)} mm` : '';
    return `Part: ${nm}${iid != null ? ` (instance ${inm || '#' + iid})` : ''}${fl}`;
  }
  const m = meshOf(s);
  if (s.inst && m && s.kind !== 'section') return `${instOf(s.inst)?.name || ''}: ${describe({ ...s, inst: null, _m: m })}`;
  if (s.kind === 'face' || s.kind === 'point') {
    const f = m.faces[s.id]; if (!f) return '?';
    const hole = f.concave && f.full && f.radius != null;      // plain words, no face numbers: the Designer gets those with the pick
    const base = `${hole ? 'Hole Ø' + fmt(2 * f.radius) : (FACE_NAMES[f.type] || 'Curved face') + (f.radius != null ? ' r ' + fmt(f.radius) : '')} · ${fmt(f.area, 1)} mm²${threadText(f)}`;
    return s.kind === 'point' ? `Point (${s.point.map(v => fmt(v, 1)).join(', ')}) on ${base}` : base;
  }
  if (s.kind === 'edge') { const e = m.edges[s.id]; return `${e.type === 'LINE' ? 'Straight edge' : e.type === 'CIRCLE' ? 'Round edge' : 'Curved edge'}${e.radius != null ? ' r ' + fmt(e.radius) : ''} · ${fmt(e.length)} mm`; }
  if (s.kind === 'vertex') { const v = m.vertices[s.id]; return `Corner (${v.pos.map(x => fmt(x, 1)).join(', ')})`; }
  if (s.kind === 'section') return section.describe(s);
  return s.kind;
}

let downAt = null;
let gizmoDown = false;
let measDown = false;      // the click that ends measuring (measure is off again before the pointerup gets here)
canvas.addEventListener('pointerdown', ev => { downAt = [ev.clientX, ev.clientY]; gizmoDown = section.busy() || (asmMove?.busy() ?? false); measDown = S.measure; }, true);
canvas.addEventListener('pointerup', ev => {
  if (S.view !== 'part' && S.view !== 'asm') return;
  if (!downAt || Math.hypot(ev.clientX - downAt[0], ev.clientY - downAt[1]) > 4) return;
  if (gizmoDown) return;
  if (printlist.on) return printlist.click(ev);      // marks instead of selecting; right button too
  if (ev.button !== 0) return;
  if (S.measure) { measureClick(pickMeasure(ev)); return; }
  const p = pick(ev);
  if (window.CladEditTray?.pick(p)) return;         // the edit tray is open and adding: the pick goes to the edited comment (contract 14)
  if (guide?.on) guide.clicked(hitInstance(ev)?.inst);      // the step's parts play again
  if (S.view === 'asm' && (ev.ctrlKey || ev.metaKey)) { const h = hitInstance(ev); if (h) toggleInsts([h.inst]); return; }     // the whole component
  const same = s => s.kind === p?.kind && s.id === p?.id && s.inst === p?.inst && (p.kind !== 'point' || s.point?.join() === p.point?.join());
  if (!p) { if (!ev.shiftKey) S.selection = S.selection.filter(s => s.kind === 'section'); }
  else if (ev.shiftKey) { S.selection = S.selection.some(same) ? S.selection.filter(s => !same(s)) : [...S.selection, p]; }
  else S.selection = [...S.selection.filter(s => s.kind === 'section'), p];
  if (S.view === 'asm' && (p || (!ev.shiftKey && !measDown && !hitInstance(ev)))) followSel(p?.inst);     // a click on empty space deselects
  S.focusComment = null; S.highlightCheck = null;
  renderChips(); paint(); renderComments();
});
let hoverRaf = 0;
canvas.addEventListener('pointermove', ev => {
  if (S.view !== 'part' && S.view !== 'asm') return;
  if (ev.buttons) { $('#tip').hidden = true; profile.clearHover(); return; }
  if (section.busy() || (asmMove?.busy() ?? false)) { if (S.hover) { S.hover = null; paint(); } $('#tip').hidden = true; profile.clearHover(); return; }
  cancelAnimationFrame(hoverRaf);
  hoverRaf = requestAnimationFrame(() => {
    const h = printlist.on && hitInstance(ev, S.section.on);      // printlist: the instance as a whole
    const p = printlist.on ? h && { kind: 'part', inst: h.inst } : S.measure ? pickMeasure(ev) : pick(ev);
    const changed = (p?.kind !== S.hover?.kind) || (p?.id !== S.hover?.id) || (p?.inst !== S.hover?.inst);
    S.hover = p;
    const tip = $('#tip');
    const wall = S.measure ? (profile.clearHover(), null) : profile.hover(ev);      // cut material under the pointer
    const asm = S.view === 'asm', inst = asm && p ? instOf(p.inst) : null;           // assembly: the part's name only (the cut wall keeps its label)
    const text = [wall && profile.label(wall), asm ? (!wall && (inst?.part_name || inst?.name)) : p && describe(p)].filter(Boolean).join(' · ') + (printlist.on && inst ? printlist.suffix(inst) : '');
    if (text) { tip.hidden = false; tip.textContent = text; const [x, y] = toNdc(ev); tip.style.left = x + 14 + 'px'; tip.style.top = y + 14 + 'px'; }
    else tip.hidden = true;
    if (changed) paint();
  });
});
canvas.addEventListener('pointerleave', () => { cancelAnimationFrame(hoverRaf); S.hover = null; $('#tip').hidden = true; profile.clearHover(); paint(); });

function setMode(m) {
  S.mode = m; $$('#modes button').forEach(b => b.classList.toggle('on', b.dataset.mode === m));
  if (vertPoints) vertPoints.visible = m === 'vertex';
}
$$('#modes button').forEach(b => b.onclick = () => setMode(b.dataset.mode));

// ---------------------------------------------------------------- section
// The plane itself lives in section.js (gizmo in the viewport); here the clipping planes are applied to the materials.
const section = createSection({ scene, camera, canvas, viewport: $('#viewport'), clipPlane, nav: controls,
  getBBox: () => bbox, faceInfo: () => selectedFaceInfo(), toast: (m, err) => toast(m, err !== false),
  apply: () => applySection(), attach: () => { S.selection = [...S.selection.filter(s => s.kind !== 'section'), sectionSel()]; renderChips(); toast('Section plane attached to the next comment', false); } });
function applySection() {
  if (!partMesh && S.view !== 'asm') return;
  const sec = S.section, planes = sec.on ? [clipPlane] : [];
  if (S.view === 'asm') {
    for (const r of asmRecs) for (const o of [r.mesh3, r.cap, r.edges]) { setPlanes(o.material, planes); r.cap.visible = sec.on; }     // lean.js
  } else {
    [partMesh, capMesh, edgeLines, vertPoints].forEach(o => { if (o?.material) setPlanes(o.material, planes); });
    partMesh.material.side = THREE.FrontSide;
    capMesh.visible = sec.on;
  }
  for (const m of rimMats) setPlanes(m, planes);
  for (const m of overlay.items) if (m.material) setPlanes(m.material, planes);
  // keep an attached section selection in sync
  const i = S.selection.findIndex(s => s.kind === 'section');
  if (i >= 0) { S.selection[i] = sectionSel(); renderChips(); }
}
const sectionSel = () => section.selection();
function setSection(on) {
  S.section.on = on; $('#secbtn').classList.toggle('on', on); section.setOn(on);
  if (!on) { S.selection = S.selection.filter(s => s.kind !== 'section'); renderChips(); }
  applySection(); paint();
}
$('#secbtn').onclick = () => setSection(!S.section.on);

// what is on screen, for the section profile and the lasso: [{key, inst, geo, mesh, matrix (local -> world), M, mesh3}]
function shownMeshes() {
  if (S.view === 'asm') return asmRecs.filter(r => r.group.visible).map(r => ({ key: r.inst.id, inst: r.inst.id, geo: r.geo, mesh: r.mesh, matrix: r.group.matrixWorld, M: r.M, mesh3: r.mesh3 }));
  return S.view === 'part' && S.mesh && partMesh?.parent ? [{ key: 'part', inst: null, geo: partMesh.geometry, mesh: S.mesh, matrix: null, mesh3: partMesh }] : [];
}
// section profile (sectionprofile.js): cut outline in 3D, sidebar panel, wall thickness
const profile = createSectionProfile({ THREE, scene, camera, canvas, lineMaterial, segGeometry, LineSegments2, plane: clipPlane, panel: $('#secprofile'),
  isOn: () => S.section.on && (S.view === 'part' || S.view === 'asm'), dragging: () => section.dragging() || (asmMove?.dragging() ?? false), getDiag: () => diag, targets: shownMeshes });

// lasso selection (lasso.js)
const lasso = createLasso({ canvas, viewport: $('#viewport'), view: () => $('#proj').hidden || printlist.on ? '' : S.view, mode: () => S.mode, navMode: () => controls.mode, measuring: () => S.measure,
  gizmoBusy: () => section.busy() || (asmMove?.busy() ?? false), hitInstance: ev => hitInstance(ev), toast: m => toast(m, true),
  started: () => { cancelAnimationFrame(hoverRaf); S.hover = null; $('#tip').hidden = true; profile.clearHover(); controls.anim = null; paint(); },
  finish: (poly, shift) => lassoSelect(poly, shift) });
const LASSO_CAP = 40;
function lassoSelect(poly, shift) {
  if (poly.length < 3) return;
  const asm = S.view === 'asm', mode = S.mode, tray = window.CladEditTray?.target();      // true while the tray is open and adding
  const targets = shownMeshes();
  scene.updateMatrixWorld();
  let found = targets.length ? collect({ targets, camera, width: canvas.clientWidth, height: canvas.clientHeight, plane: S.section.on ? clipPlane : null, mode, poly, asm, diag, faceBoundary, covered: S.section.on ? profile.covers : null }) : [];
  if (tray) {                                        // the edit tray only gains selections
    const left = window.CladEditTray.add(found.sort((a, b) => b.size - a.size).map(f => f.sel), LASSO_CAP);
    if (left) toast(`Selection limit is ${LASSO_CAP}: ${left} more ${left === 1 ? 'was' : 'were'} left out`, true);
    return;
  }
  const r = mergeLasso(S.selection, found, { shift, asm, mode, cap: LASSO_CAP });
  S.selection = r.selection; S.focusComment = null; S.highlightCheck = null;
  if (asm && found.length) followSel(r.inst ?? S.selInst);     // an empty loop is a drag, not a deselect
  if (r.left) toast(`Selection limit is ${LASSO_CAP}: ${r.left} more ${r.left === 1 ? 'was' : 'were'} left out`, true);
  renderChips(); paint(); renderComments();
}

// ---------------------------------------------------------------- views
function setView(name, animate = false) {
  controls.setBounds(bbox.getCenter(new THREE.Vector3()), diag);
  if (name === 'fit') return controls.fit(animate);
  controls.setView(name, { animate });
}
$$('[data-view]').forEach(b => b.onclick = () => setView(b.dataset.view, true));
$('#edgebtn').onclick = () => { S.showEdges = !S.showEdges; $('#edgebtn').classList.toggle('on', S.showEdges); if (edgeLines) edgeLines.visible = S.showEdges; for (const r of asmRecs) r.edges.visible = S.showEdges; };

let escTaken = false;      // this Escape only closes something else (dialog, menu, popup, move triad): the selection stays
addEventListener('keydown', ev => {
  if (ev.key !== 'Escape') return;
  escTaken = (S.view === 'asm' && asmMove.triad) || !!document.querySelector('.dlg-back, .pmenu, .ctxmenu:not([hidden]), .viewpop:not([hidden]), #diffpanel:not([hidden]), #lightbox:not([hidden])');
  $('#lightbox').hidden = true;
}, true);
addEventListener('keydown', ev => {
  // #proj is hidden on the start, library and account pages, where S.view may still say 'part' or 'asm'
  if (/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) || ev.ctrlKey || ev.metaKey || ev.altKey || $('#proj').hidden) return;
  const k = ev.key.toLowerCase();
  if (k === '1') setMode('face'); else if (k === '2' || k === 'e') setMode('edge'); else if (k === '3' || k === 'v') setMode('vertex');
  else if (k === '4' || k === 'p') setMode('point'); else if (k === '5') setMode('part'); else if (k === 's') $('#secbtn').click();
  else if (k === 'm') setMeasure(!S.measure);
  else if (k === 'escape' && !escTaken) clearSelection();
});
function clearSelection() { clearMeasures(); S.selection = []; if (S.view === 'asm') selectInst(null, true); S.focusComment = null; S.highlightCheck = null; renderChips(); paint(); renderComments(); }

// ---------------------------------------------------------------- pins
function anchorPoint(sel) {
  for (const s of sel) {
    if (s.point) return s.point;
    if (s.kind === 'part') { const c = bbox.getCenter(new THREE.Vector3()); return [c.x, c.y, bbox.max.z]; }
    if (s.kind === 'face') return S.mesh.faces[s.id]?.center;
    if (s.kind === 'edge') { const e = S.mesh.edges[s.id]; if (e) return e.points[Math.floor(e.points.length / 2)]; }
    if (s.kind === 'vertex') return S.mesh.vertices[s.id]?.pos;
    if (s.kind === 'section') return s.origin.map((v, k) => k === { X: 0, Y: 1, Z: 2 }[s.axis] ? v : bbox.getCenter(new THREE.Vector3()).getComponent(k));
  }
  return null;
}
// assembly: a comment's pin goes with its component: the picked point (part coordinates), else the top of the component, on the
// instance as it is drawn now (also while it is dragged)
function asmPin(c) {
  const r = instRec(c.instance_id); if (!r) return null;
  const local = c.selections.find(s => s.point && (s.instance ?? c.instance_id) === c.instance_id)?.point;
  const top = !local && topCentre(r.inst);
  const p = local ? new THREE.Vector3(...local) : top ? new THREE.Vector3(...top).applyMatrix4(r.M.clone().invert()) : null;
  return p ? p.applyMatrix4(r.group.matrixWorld).toArray() : c.world_point;
}
function updatePins() {
  const box = $('#pins'), asm = S.view === 'asm';
  if (!(asm || (S.mesh && S.view === 'part'))) { box.innerHTML = ''; return; }
  const rect = canvas.getBoundingClientRect();
  const want = visibleComments().filter(c => asm ? c.world_point && instRec(c.instance_id)?.group.visible : c.selections.length && c.match !== 'lost' && c.match !== 'not-yet');
  const have = new Map([...box.children].map(el => [+el.dataset.id, el]));
  for (const c of want) {
    const p = asm ? asmPin(c) : anchorPoint(c.selections.filter(s => !s.part || s.part === c.part)); if (!p) continue;   // other parts' ids belong to other meshes
    let el = have.get(c.id);
    if (!el) { el = document.createElement('div'); el.dataset.id = c.id; el.onclick = () => clickComment(c.id); box.appendChild(el); }
    have.delete(c.id);
    el.className = `pin ${c.status}${S.focusComment === c.id || S.edit === c.id ? ' focus' : ''}`; el.textContent = c.id;
    const [x, y, z] = project(p, rect);
    el.style.display = z > 1 || !visibleBySection(p) ? 'none' : ''; el.style.left = x + 'px'; el.style.top = y + 'px';
    el.classList.toggle('behind', occludedPin(c.id, p));
  }
  for (const el of have.values()) el.remove();
}

// pins behind the part are dimmed; occlusion is re-tested at most every 250 ms per pin
const pinOcc = new Map();
const occRay = new THREE.Raycaster();
function occludedPin(id, p) {
  const now = performance.now(), cached = pinOcc.get(id);
  if (S.view === 'asm') return false;
  if (cached && now - cached.t < 250) return cached.v;
  const target = new THREE.Vector3(...p), dir = target.clone().sub(camera.position);
  const dist = dir.length(); occRay.set(camera.position, dir.normalize());
  const hit = occRay.intersectObject(partMesh, false).find(h => visibleBySection(h.point.toArray()));
  const v = !!hit && hit.distance < dist - diag * 0.01;
  pinOcc.set(id, { t: now, v }); return v;
}

const frames = createFrames({ renderer, scene, camera, canvas, plane: clipPlane, settle: () => updatePins(),     // ondemand.js
  state: () => [S.view, S.focusComment, S.edit, S.section.on, S.comments.map(c => `${c.id}:${c.status}:${c.match}:${c.world_point}`)].join() });
function loop() {
  requestAnimationFrame(loop);
  controls.update(); hlPulse(); section.tick(); profile.tick(); guide?.tick();
  if (!$('#proj').hidden && frames.due()) { const show = hideTiny(asmRecs, camera, canvas.height); renderer.render(scene, camera); show(); updatePins(); updateLabels(); frames.done(); }
}

// ---------------------------------------------------------------- comments UI
function renderChips() {
  updateAttach();
  if (S.view === 'asm' && listSig() !== gSig) renderPartsList();
  const box = $('#selchips');
  if (S.selection.length <= CHIPS) chipsOpen = false;
  if (!S.selection.length) { box.innerHTML = '<span class="mute">Whole part</span>'; return; }
  // long selections (lasso) are folded; the section chip always shows
  const list = S.selection.map((s, i) => [s, i]), shown = chipsOpen ? list : list.filter(([s], n) => n < CHIPS || s.kind === 'section'), more = list.length - shown.length;
  box.innerHTML = shown.map(([s, i]) => `<span class="chip">${esc(describe(s))}<b data-i="${i}" title="Remove">${icon('x')}</b></span>`).join('')
    + (list.length > CHIPS ? `<button type="button" class="chip chipmore">${chipsOpen ? 'Show fewer' : `+${more} more`}</button>` : '');
  box.querySelectorAll('b').forEach(b => b.onclick = () => { S.selection.splice(+b.dataset.i, 1); renderChips(); paint(); });
  const m = box.querySelector('.chipmore'); if (m) m.onclick = () => { chipsOpen = !chipsOpen; renderChips(); };
}
const CHIPS = 8;
let chipsOpen = false;
function visibleComments() {
  return S.comments.filter(c => c.status === 'draft' || c.status === 'open');     // only open comments (plus Edits-tray drafts) are listed and pinned
}
const selTexts = c => c.match === 'lost' ? c.description.map(plainDesc) : c.selections.map((s, i) => s.kind !== 'part' && (s.instance != null || s.part && s.part !== c.part) ? plainDesc(c.description[i])     // another instance: not in S.mesh
  : s.kind === 'part' || S.mesh && (s.id == null || s.kind === 'section' || (s.kind === 'edge' ? S.mesh.edges[s.id] : s.kind === 'vertex' ? S.mesh.vertices[s.id] : S.mesh.faces[s.id])) ? describe(s) : s.kind);
function renderComments() {
  window.CladEdits?.render();           // edits.js: the Edits panel (drafts, progress, history)
  window.CladEditTray?.sync();          // edittray.js: the comment being edited
}
// clicking a comment of the user's own (open or draft) opens it in the edit tray; Claude's comments only toggle focus
async function clickComment(id) {
  const c = S.comments.find(x => x.id === id);
  if (c && c.author === 'user' && (c.status === 'open' || c.status === 'draft') && window.CladEditTray) {
    if (!await window.CladEditTray.open(id)) return;          // refused (unsaved text in another comment)
    if (S.focusComment !== id) focusComment(id);
  } else focusComment(id);
}
function focusComment(id) {
  S.focusComment = S.focusComment === id ? null : id; S.highlightCheck = null;
  const c = S.comments.find(x => x.id === id);
  if (S.focusComment && c?.instance_id && S.view === 'asm') selectInst(c.instance_id, true);
  if (S.focusComment && c?.camera && (S.view !== 'asm' || c.instance_id)) {
    controls.set(new THREE.Vector3(...c.camera.position), new THREE.Vector3(...c.camera.target), c.camera.up ? new THREE.Vector3(...c.camera.up) : new THREE.Vector3(0, 0, 1));
  }
  if (S.focusComment && c) {
    const sec = c.selections.find(s => s.kind === 'section');
    if (sec) { S.section.on = true; $('#secbtn').classList.add('on'); section.setFromSel(sec); applySection(); }
  }
  paint(); renderComments();
}

// ---- images on comments (contract 10): attach button, paste, drop, snip (C) while the comment composer is open
const CIMG = { max: 6, bytes: 5 * 1024 * 1024, types: ['image/png', 'image/jpeg', 'image/webp', 'image/gif'], list: [] };   // list = data URLs
const imgError = (f, n) => !CIMG.types.includes(f.type) ? `${f.name || 'Image'}: only PNG, JPEG, WebP and GIF images`
  : f.size > CIMG.bytes ? `${f.name || 'Image'} is larger than 5 MB` : n >= CIMG.max ? `At most ${CIMG.max} images` : null;
const fileToUrl = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = no; r.readAsDataURL(f); });
function thumbsHtml(urls, rm) {
  return urls.map((u, i) => `<span class="thumb"><img src="${esc(u)}" alt="attached image"${rm ? '' : ' class="zoom"'}>${rm ? `<button type="button" data-rm="${i}" title="Remove">${icon('x')}</button>` : ''}</span>`).join('');
}
function zoomable(root) {
  root.querySelectorAll('.thumb img').forEach(i => i.onclick = () => { $('#lightbox img').src = i.src; $('#lightbox').hidden = false; });
}
function renderCImgs() {
  const w = $('#cimgs'); w.hidden = !CIMG.list.length;
  w.innerHTML = thumbsHtml(CIMG.list, true);
  w.querySelectorAll('[data-rm]').forEach(b => b.onclick = () => { CIMG.list.splice(+b.dataset.rm, 1); renderCImgs(); });
  zoomable(w);
}
async function addCommentFiles(files) {
  const ok = [];
  for (const f of files) {
    const err = imgError(f, CIMG.list.length + ok.length);
    if (err) { toast(err, true); if (/At most/.test(err)) break; continue; }
    ok.push(f);
  }
  for (const f of ok) { try { CIMG.list.push(await fileToUrl(f)); } catch { toast('Could not read the image', true); } }
  renderCImgs();
}
// the comment composer counts as open when the Comments tab is showing and a selection / text / image / focus is there
const composerOpen = () => !!S.project && !$('#proj').hidden && !$('#tab-comments').hidden &&
  !!(S.selection.length || $('#ctext').value.trim() || CIMG.list.length || document.activeElement === $('#ctext'));
function addCommentImages(files) {         // snip.js: true = the images went to the comment composer (or the open edit tray)
  if (window.CladEditTray?.isOpen() && document.activeElement !== $('#ctext')) { window.CladEditTray.addFiles([...files]); return true; }
  if (!composerOpen()) return false;
  addCommentFiles([...files]); return true;
}
$('#cattach').onclick = () => $('#cfile').click();
$('#cfile').onchange = e => { addCommentFiles([...e.target.files]); e.target.value = ''; };
const pastedImgs = e => [...(e.clipboardData?.files || [])].filter(f => f.type.startsWith('image/'));
$('#ctext').addEventListener('paste', e => { const im = pastedImgs(e); if (im.length) { e.preventDefault(); addCommentFiles(im); } });
$('#composer').addEventListener('dragover', e => { if ([...(e.dataTransfer?.types || [])].includes('Files')) e.preventDefault(); });
$('#composer').addEventListener('drop', e => { const im = [...e.dataTransfer.files].filter(f => f.type.startsWith('image/')); if (im.length) { e.preventDefault(); addCommentFiles(im); } });

// a selection as the server wants it: assembly picks send part-local points, a whole part names its instance, and so does
// a pick on another instance than the comment's (home), with the version its ids come from
function selOut(s, asm, home) {
  const { geom, inst, local, _m, ...rest } = s;
  if (s.kind === 'part') return { kind: 'part', ...(inst != null && { instance: inst }) };
  const away = asm && inst != null && inst !== home;
  return { ...rest, ...(asm && s.point && { point: local || rest.point }), ...(away && { instance: inst, version_id: instOf(inst)?.version_id }) };
}
// pin position of a whole instance: the centre of its bbox, at the top
const topCentre = i => i?.bbox ? [(i.bbox.min[0] + i.bbox.max[0]) / 2, (i.bbox.min[1] + i.bbox.max[1]) / 2, i.bbox.max[2]] : null;
async function postComment(now) {        // default: a draft in the Edits tray; now === true: draft + send just this one
  now = now === true;
  const text = $('#ctext').value.trim();
  const asm = S.view === 'asm', ai = asm ? instOf(S.selection.find(s => s.inst)?.inst ?? S.selInst) : null;
  if (!text || (asm ? !ai?.version_id : !S.versionId)) {
    if (!text && CIMG.list.length) toast('Add a few words to the comment', true);
    if (asm && text && !ai) toast('Select a face on an instance (or pick an instance in the list) to comment on it', true);
    return;
  }
  $('#cpost').disabled = true;
  const slug = S.project.slug;
  try {
    S.hover = null; paint(); renderer.render(scene, camera);
    const snapshot = snapshotUrl();
    // in the assembly the picked points are world coordinates: send part-local ones, and the world point on the side
    const sels = S.selection.filter(s => !asm || s.kind !== 'section').map(s => selOut(s, asm, ai?.id));
    const wp = asm ? (S.selection.find(s => s.inst === ai.id && s.point)?.point || topCentre(ai)) : null;
    const made = await api(asm ? `/api/projects/${S.project.slug}/comments` : `${partApi()}/comments`, { method: 'POST', body: {
      version_id: asm ? ai.version_id : S.versionId, text, selections: sels, snapshot, draft: true, images: CIMG.list,
      ...(asm && { instance_id: ai.id, world_point: wp }),
      camera: { position: camera.position.toArray(), target: controls.target.toArray(), up: camera.up.toArray() } } });
    const left = S.project?.slug !== slug;      // meanwhile: what is in the boxes now belongs to another project
    if (left) { const d = unsent.get(slug); if (d?.comment.trim() === text) { d.comment = ''; d.images = []; } }
    else { $('#ctext').value = ''; S.selection = []; CIMG.list = []; renderCImgs(); renderChips(); paint(); }
    if (now) await api(`/api/projects/${slug}/batches/send`, { method: 'POST', body: { comment_ids: [made.id] } });
    if (left) { $('#cpost').disabled = false; return; }
    await loadComments(true);
    if (now) pollChat();
    else toast('Added to edits');
  } catch (e) { toast('Could not post comment: ' + e.message, true); }
  $('#cpost').disabled = false;
}
$('#cpost').onclick = () => postComment();
$('#cnow').onclick = () => { if (window.CladEdits?.blocked()) return toast('The Designer is still working on the previous batch. Add it to the edits and send when it is done', true); postComment(true); };
$('#ctext').onkeydown = e => {            // Enter adds the edit, Shift+Enter is a newline
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
  e.preventDefault();
  if (!e.repeat && !$('#cpost').disabled) postComment();   // disabled = the previous one is still being saved
};

// ---------------------------------------------------------------- left panel
const kfmt = n => n == null ? '–' : n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(1).replace(/\.0$/, '') + 'k' : String(n);
const hasTok = t => !!t && t.total > 0;
const tokTip = (t, label) => t ? `${label}: input ${t.in ?? 0} · output ${t.out ?? 0} · cache read ${t.cache_read ?? 0} · cache write ${t.cache_write ?? 0} (total ${t.total ?? 0})` : '';
function renderVersions() {
  const vs = S.part.versions;
  $('#versions').innerHTML = vs.length ? [...vs].reverse().map(v => `
    <li class="${v.id === S.versionId ? 'on' : ''}" data-id="${v.id}"><span>v${v.num}</span>
      <span class="vmsg" title="${esc(v.message)}">${esc(v.message) || '<span class="mute">no message</span>'}</span>
      ${hasTok(v.tokens) ? `<span class="vtok" title="${esc(tokTip(v.tokens, 'v' + v.num))}">${kfmt(v.tokens.total)}</span>` : ''}<span class="mute">${ago(v.created)}</span></li>`).join('') : '<li class="mute">No versions yet</li>';
  $$('#versions li[data-id]').forEach(li => li.onclick = () => { const v = +li.dataset.id;
    S.followLatest = v === vs.at(-1).id; go(S.project.slug, vs.find(x => x.id === v).num); });
}
function renderPart() {
  const st = S.version.stats || {}, sz = st.size_mm || [];
  $('#stats').innerHTML = [
    ['Size', sz.length ? sz.map(v => fmt(v, 1)).join(' × ') + ' mm' : '–'], ['Volume', fmt((st.volume_mm3 || 0) / 1000, 2) + ' cm³'],
    ['Est. mass', `${fmt(st.mass_g || 0, 1)} g ${esc(S.project.printer.material || '')}`],
    ...(st.library ? [['Library', st.library.map(u => `${u.slug} r${u.rev}`).join(', ')]] : [])].map(([k, v]) => `<span>${k}</span><span>${v}</span>`).join('');
  $('#stats').title = `${st.faces} faces, ${st.edges} edges`;
  window.CladLibrary?.partExtras(S.part, S.project);      // library parts: read-only note + "Update to revision N"
  const labels = { 'part.stl': 'STL', 'part.step': 'STEP' };
  $('#downloads').innerHTML = (S.version.files.includes('part.stl') ? printLink(`${S.project.slug}/${S.part.slug}`) : '')
    + S.version.files.filter(f => labels[f]).map(f => `<a href="/api/versions/${S.versionId}/files/${f}" download>${labels[f]}</a>`).join('');
  const tt = hasTok(S.version.tokens) ? S.version.tokens : null, tp = hasTok(S.part.tokens_total) ? S.part.tokens_total : null;
  $('#tokrow').hidden = !(tt || tp);
  if (tt || tp) {
    $('#tokval').textContent = [tt && `${kfmt(tt.total)} this version`, tp && `${kfmt(tp.total)} total`].filter(Boolean).join(' · ');
    $('#tokval').title = tokTip(tt, 'This version') + (tp ? '\n' + tokTip(tp, 'All versions') : '');
  }
}
$('#banner').onclick = () => { S.followLatest = true; go(S.project.slug, S.part.versions.at(-1).num); };

// ---------------------------------------------------------------- loading & routing
async function loadComments(force) {
  if (!S.project) return;
  if (!S.part && S.view !== 'asm') return;
  const slug = S.project.slug;
  const [list0, drafts] = await Promise.all(['status=open', 'status=draft'].map(q => api(S.view === 'asm' ? `/api/projects/${S.project.slug}/comments?all=1${q && '&' + q}`
    : `${partApi()}/comments?${[S.versionId ? 'version=' + S.versionId : '', q].filter(Boolean).join('&')}`)));
  if (S.project?.slug !== slug) return;
  const list = [...list0, ...drafts];         // drafts (Edits tray) get pins too
  const sig = JSON.stringify(list);
  if (!force && sig === S.lastSig) return;
  S.lastSig = sig; S.comments = list; renderComments(); paint();
}

async function go(slug, num) {
  location.hash = `#/${slug}/part/${S.part.slug}` + (num ? `/v${num}` : '');
}
const partApi = () => `/api/projects/${S.project.slug}/parts/${S.part.slug}`;

let routeTok = 0;
async function route() {
  const tok = ++routeTok;
  if (window.CladAccount?.handleRoute()) return;     // login / signup / settings pages (login.js)
  if (window.CladLibrary?.handleRoute()) return;     // component library pages (library.js)
  const seg = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean);
  const slug = seg[0];
  if (!slug) return showHome();
  $('#home').hidden = true; $('#proj').hidden = false; resize();
  const sameProject = S.project?.slug === slug;
  const left = () => tok !== routeTok || location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)[0] !== slug;      // went elsewhere meanwhile
  let project; try { project = await getProject(slug); } catch { return left() ? undefined : showHome(); }
  if (left()) return;
  if (!sameProject) { releaseProject(); S.part = null; S.asm = null; gUser.clear(); }
  S.project = project;
  if (!sameProject) backUnsent(slug);
  pollChat();
  const kind = seg[1];
  const legacyV = kind && /^v\d+$/.test(kind) ? kind : null;
  if (kind === 'part' || legacyV) {
    const ps = S.project.parts.find(x => x.slug === seg[2]) || S.project.parts[0];
    if (ps) return showPart(ps, kind === 'part' ? seg[3] : legacyV, sameProject);
  }
  // default: the assembly when the project has one (or several parts), else the only part
  const hasAsm = S.project.assembly.instances.length > 0 || S.project.parts.length > 1;
  if (kind !== 'assembly' && !hasAsm && S.project.parts.length === 1) return showPart(S.project.parts[0], null, sameProject);
  showAsm(sameProject);
}

const hasAssembly = () => S.project.assembly.instances.length > 0 || S.project.parts.length > 1;
function setCrumb(partName) {
  const p = S.project;
  $('#crumb').innerHTML = `/ <a href="#/${esc(p.slug)}">${esc(p.name)}</a>` +
    (partName ? (hasAssembly() ? ` › <a href="#/${esc(p.slug)}/assembly">Assembly</a>` : '') + ` › <b>${esc(partName)}</b>` : ' › <b>Assembly</b>');
}

async function showPart(ps, vparam, sameProject) {
  guide?.close(false); printlist.off(); $('#plseg').hidden = true;
  if (S.view === 'asm') { S.selection = []; S.focusComment = null; S.hover = null; S.comments = []; S.lastSig = ''; clearMeasures(); }
  S.view = 'part'; document.body.classList.remove('asm');
  $('#lp-part').hidden = false; $('#lp-asm').hidden = true; $('#asmbar').hidden = true; $('#toolbar').hidden = false;
  $('#pins').style.display = ''; $('#dims').style.display = '';
  world.visible = true; markerGroup.visible = true; dimScene.visible = true; asmGroup.visible = false; asmDeco.visible = false;
  $('#tab-comments').hidden = C.tab !== 'comments'; $('[data-tab=comments]').hidden = false;
  $('#hint').textContent = HINT;
  const samePart = S.part?.slug === ps.slug && sameProject;
  const tok = ++partTok, stale = () => tok !== partTok || S.view !== 'part';      // left, or another part was asked for
  const part = await api(`/api/projects/${S.project.slug}/parts/${ps.slug}`);
  if (stale()) return;
  S.part = part;
  setCrumb(S.part.name);
  const vs = S.part.versions;
  if (!vs.length) {
    S.versionId = null; S.mesh = null; S.meshVid = null; clearWorld(); renderVersions(); $('#buildinfo').textContent = '';
    $('#stats').innerHTML = `<span class="mute">Nothing built yet: the Designer builds with <code>clad build ${esc(S.project.slug)} part.py --part ${esc(S.part.slug)}</code>.</span>`;
    $('#downloads').innerHTML = ''; $('#tokrow').hidden = true; S.comments = []; renderComments(); return;
  }
  const want = vparam ? vs.find(x => x.num === +vparam.slice(1)) : vs.at(-1);
  const ver = want || vs.at(-1);
  S.followLatest = ver.id === vs.at(-1).id;
  S.versionId = ver.id;
  if (ver.id !== S.meshVid || !samePart) {      // meshVid: what is in the scene (a load can fail or be left)
    const keepCam = samePart && S.mesh;
    const [meta, mesh] = await Promise.all([api(`/api/versions/${ver.id}`), import('./meshload.js').then(m => m.loadMesh(`/api/versions/${ver.id}/mesh`, () => api(`/api/versions/${ver.id}/mesh`), ver.mesh_key))]);
    if (stale()) return;
    S.version = meta; S.mesh = mesh; S.meshVid = ver.id; S.selection = []; S.hover = null; S.highlightCheck = null; S.focusComment = null;
    buildScene(mesh, meta.report); renderChips();
    if (!keepCam) { setView('iso'); if (S.section.on) { section.forget(); section.setOn(true); } }
    maybeThumb(ver.id);
  }
  $('#buildinfo').textContent = '';
  $('#banner').hidden = true;
  renderVersions(); renderPart(); await loadComments(true);
}

// What is typed or attached but not sent stays with its project: put aside on leaving it, back on returning to it
const unsent = new Map();      // project slug -> {msg, comment, images (data URLs), files}
function keepUnsent() {
  const slug = S.project?.slug; if (!slug) return;
  const d = { msg: $('#mtext').value, comment: $('#ctext').value, images: CIMG.list, files: window.CladAccount?.takeImages() || [] };
  if (d.msg || d.comment || d.images.length || d.files.length) unsent.set(slug, d); else unsent.delete(slug);
  $('#mtext').value = $('#ctext').value = ''; CIMG.list = []; renderCImgs();
}
function backUnsent(slug) {
  const d = unsent.get(slug); if (!d) return;
  unsent.delete(slug);
  $('#mtext').value = d.msg; $('#ctext').value = d.comment; CIMG.list = d.images; renderCImgs();
  if (d.files.length) window.CladAccount?.addImages(d.files);
}
// Leaving for the start page or another project: the viewer lets go of everything of the old one, and loads that are
// still running find their token stale (nothing of theirs is put back or drawn).
function releaseProject() {
  keepUnsent();
  asmTok++; partTok++; guide?.close(false);
  asmMove.setTriad(false); showCheckBox(null); hlClear();
  for (const r of [...asmRecs]) removeRec(r);
  pruneGeo([]); clearWorld();
  $('#icheck').innerHTML = '<li class="mute">Not run yet</li>';
  Object.assign(S, { mesh: null, meshVid: null, version: null, versionId: null, comments: [], lastSig: '', psig: '', check: null, checkSel: null,
    selInst: null, selection: [], hover: null, focusComment: null, highlightCheck: null });
  renderer.renderLists.dispose();
}

function showHome() {                         // the start page is home.js
  releaseProject();
  S.view = 'home'; S.part = null; document.body.classList.remove('asm');
  $('#proj').hidden = true; $('#home').hidden = false; $('#crumb').textContent = ''; $('#buildinfo').textContent = '';
  S.project = null; S.versionId = null; renderPresence(); window.CladHome.show();
}
let pendingShow = null;                        // start page "Show in assembly": {slug, part} to select once the assembly is up
function showInAssembly(slug, part) { pendingShow = { slug, part }; navigate(`#/${slug}/assembly`); }
function selectPending() {
  const want = pendingShow; pendingShow = null;
  if (!want || want.slug !== S.project.slug) return;
  const ids = S.project.assembly.instances.filter(i => i.part === want.part).map(i => i.id);
  if (!ids.length) return;
  S.selection = ids.map(id => ({ kind: 'part', inst: id }));
  followSel(ids[0]); renderChips(); paint();       // followSel: the category unfolds, the row is scrolled to, the triad is placed
}

// ---------------------------------------------------------------- presence
async function pollPresence() {
  try { S.pres = await api('/api/presence'); } catch { S.pres = null; }
  updateStatus(); renderPresence();
  if (!$('#home').hidden) window.CladHome.poll();
}
function renderPresence() {             // the start page's status line: the Claude Code session on this server
  window.CladHome?.presence(S.pres);
  window.CladLive?.paintPill();          // live.js: the project's pill and chat status line
}
setInterval(pollPresence, 5000); pollPresence();

// ---------------------------------------------------------------- chat
const C = { queued: new Set(), slug: null, last: 0, ok: true, unread: 0, tab: 'chat', questions: new Map(), answers: new Map(), first: 0, more: false, older: false };   // questions: id -> message; answers: question id -> answer message
function setTab(t) {
  C.tab = t; $$('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === t));
  $('#tab-chat').hidden = t !== 'chat'; $('#tab-comments').hidden = t !== 'comments';
  if (t === 'chat') { C.unread = 0; renderUnread(); const m = $('#msgs'); m.scrollTop = m.scrollHeight; fillChat(); }
}
$$('#tabs button').forEach(b => b.onclick = () => setTab(b.dataset.tab));
function renderUnread() { const u = $('#unread'); u.hidden = !C.unread; u.textContent = C.unread; }
function updateStatus() {
  $('#cstatus').dataset.down = C.ok ? '' : '1';
  if (!C.ok) { $('#cstatus').textContent = 'Chat is unavailable right now'; $('#cwarn').hidden = true; return; }
  window.CladLive?.paintPill();          // live.js writes the status line and the not-connected warning
  if (window.CladLive?.connected()) clearQueued();
}
function clearQueued() { C.queued.clear(); $$('#msgs .q').forEach(q => q.remove()); }
function updateAttach() {
  const n = S.selection.filter(s => s.kind !== 'section').length; $('#attachrow').hidden = !n; $('#attachlbl').textContent = `Attach selection (${n})`;
}
const clock = t => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
// ---- questions from the Designer (asks.py): a card with option buttons; answered cards show the chosen answer
const openQuestion = () => { let q = null; for (const m of C.questions.values()) if (!C.answers.has(m.id) && (!q || m.id > q.id)) q = m; return q; };
function questionHtml(m) {
  const ans = C.answers.get(m.id) || (m.answer_id ? { id: m.answer_id, text: m.answer } : null);
  const opts = (m.options || []).map(o => `<button type="button" class="qopt" data-q="${m.id}" data-o="${esc(o)}"${ans ? ' disabled' : ''}>${esc(o)}</button>`).join('');
  return `<div class="msg claude qcard${ans ? ' answered' : ' open'}" data-id="${m.id}" data-qid="${m.id}"><div class="qhd">${icon('help')}<span>Designer asks</span></div>
    <div class="mt">${esc(m.text)}</div>
    ${m.comment_id ? `<button type="button" class="qabout" data-c="${m.comment_id}">about edit #${m.comment_id}</button>` : ''}${m.ask_part ? `<span class="chip qpart">${esc(m.ask_part)}</span>` : ''}
    ${opts ? `<div class="qopts">${opts}</div>` : ''}
    <div class="qstate">${ans ? `${icon('check')}<span>Answered: ${esc(ans.text)}</span>` : '<span>waiting for your answer</span>'}</div>
    <span class="tm">Designer · ${clock(m.created)}</span></div>`;
}
function bindQuestion(el) {
  el.dataset.b = 1;
  el.querySelectorAll('.qopt').forEach(b => b.onclick = () => answerQuestion(+b.dataset.q, b.dataset.o));
  el.querySelectorAll('.qabout').forEach(b => b.onclick = () => { const id = +b.dataset.c; if (S.focusComment !== id) focusComment(id); });
}
function refreshQuestions() {      // re-render the cards whose answered state changed; the status line follows the open question
  $$('#msgs .qcard').forEach(el => {
    const m = C.questions.get(+el.dataset.qid); if (!m) return;
    if (el.classList.contains('answered') !== C.answers.has(m.id)) {
      const t = document.createElement('div'); t.innerHTML = questionHtml(m); const n = t.firstElementChild; el.replaceWith(n); bindQuestion(n);
    }
  });
}
// What the Designer sees with a comment or message: the view as drawn, at most 1280 px on the long side (a dense screen
// draws several times that, and every picture is stored). Call right after renderer.render.
function snapshotUrl() {
  const c = renderer.domElement, k = Math.min(1, 1280 / Math.max(c.width, c.height));
  if (k === 1) return c.toDataURL('image/png');
  const o = document.createElement('canvas');
  o.width = Math.round(c.width * k); o.height = Math.round(c.height * k);
  o.getContext('2d').drawImage(c, 0, 0, o.width, o.height);
  return o.toDataURL('image/png');
}
async function answerQuestion(qid, text) {
  const btns = () => $$(`#msgs .qcard[data-qid="${qid}"] .qopt`);
  btns().forEach(b => b.disabled = true);
  try {
    const m = await api(`/api/projects/${S.project.slug}/messages`, { method: 'POST', body: { text, author: 'user', reply_to: qid, selections: [] } });
    if (!window.CladLive?.connected()) C.queued.add(m.id);
    addMsgs([m], false); C.ok = true; updateStatus();
  } catch (e) { btns().forEach(b => b.disabled = false); toast('Could not send answer: ' + e.message, true); }
}
// ---- assembly guides (server/guides.py): a card in the chat; guide.js plays it and is loaded on the first Show
const guideCard = m => `<div class="msg claude gcard" data-id="${m.id}" data-guide="${m.guide?.id ?? ''}"><div class="qhd">${icon('box')}<span>Assembly guide</span><button type="button" class="gmore" aria-label="More">${icon('more')}</button></div>
    <div class="mt">${esc(m.text)}</div>
    <div class="row"><span class="mute gsteps">${m.guide ? `${m.guide.steps} step${m.guide.steps === 1 ? '' : 's'}` : ''}</span><span class="spacer"></span><button type="button" class="gshow primary">Show</button></div>
    <span class="tm">Designer · ${clock(m.created)}</span></div>`;
function msgHtml(m) {
  if (m.kind === 'question') return questionHtml(m);
  if (m.kind === 'guide') return guideCard(m);
  if (m.batch_id && window.CladEdits) return window.CladEdits.cardHtml(m, clock(m.created));   // edits.js: batch card
  const chips = (m.description || []).map(d => `<span class="chip" title="${esc(d)}">${esc(plainDesc(d))}</span>`).join('');
  return `<div class="msg ${esc(m.author)}" data-id="${m.id}"><div class="mt">${esc(m.text)}</div>${chips ? `<div class="chips">${chips}</div>` : ''}
    ${m.snapshot ? `<img src="${esc(m.snapshot)}?small=1" data-full="${esc(m.snapshot)}" alt="snapshot" loading="lazy">` : ''}${(m.images || []).map(u => `<img src="${esc(u)}" alt="attachment" loading="lazy">`).join('')}<span class="tm"${m.version_num ? ` title="v${m.version_num}"` : ''}>${m.author === 'system' || m.author === 'user' ? '' : (m.author === 'claude' ? 'Designer' : esc(m.author)) + ' · '}${clock(m.created)}${C.queued.has(m.id) ? '<span class="q" title="Waiting for the Designer to check in">queued</span>' : ''}</span></div>`;
}
const noteMsgs = list => { for (const m of list) { if (m.kind === 'question') C.questions.set(m.id, m); if (m.reply_to && m.author === 'user') C.answers.set(m.reply_to, m); } };
function wireMsgs() {
  const box = $('#msgs');
  box.querySelectorAll('.qcard:not([data-b])').forEach(bindQuestion);
  refreshQuestions(); updateStatus();
  box.querySelectorAll('.msg img:not([data-z])').forEach(i => { i.dataset.z = 1; i.onclick = () => { $('#lightbox img').src = i.dataset.full || i.src; $('#lightbox').hidden = false; }; });
}
function addMsgs(list, first) {
  const fresh = list.filter(m => m.id > C.last); if (!fresh.length) return;
  noteMsgs(fresh); C.first ||= fresh[0].id;
  const box = $('#msgs'), near = first || box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  box.insertAdjacentHTML('beforeend', fresh.map(msgHtml).join(''));
  wireMsgs(); window.CladLive?.noteSeen(fresh);
  C.last = Math.max(C.last, ...fresh.map(m => m.id));
  if (!first && fresh.some(m => m.author !== 'user') && C.tab !== 'chat') { C.unread += fresh.filter(m => m.author !== 'user').length; renderUnread(); }
  if (fresh.some(m => m.author !== 'user')) clearQueued();
  if (first) box.scrollTop = box.scrollHeight;
  if (!first && fresh.some(m => m.author === 'system' && /built/i.test(m.text))) pollProject();
}
$('#lightbox').onclick = () => { $('#lightbox').hidden = true; };
// ---- older messages (contract 36): the chat opens with the newest ones, scrolling up brings the rest
const PAGE = 50;
async function olderChat() {
  const box = $('#msgs'), slug = C.slug;
  if (!C.more || C.older || !box.clientHeight || box.scrollTop > 200) return;
  C.older = true;
  try {
    const r = await api(`/api/projects/${slug}/messages?limit=${PAGE}&before=${C.first}`);
    if (C.slug !== slug) return;
    const list = r.messages.filter(m => !box.querySelector(`[data-id="${m.id}"]`));      // an open question is there already
    const anchor = [...box.children].find(el => +el.dataset.id >= C.first), top = anchor?.getBoundingClientRect().top;
    noteMsgs(r.messages);
    if (box.scrollHeight > box.clientHeight) window.CladChat?.unstick();      // else it would jump to the newest
    for (const m of list) {
      const t = document.createElement('template'); t.innerHTML = msgHtml(m).trim();
      const el = t.content.firstElementChild; el.dataset.old = 1;
      box.insertBefore(el, [...box.children].find(x => +x.dataset.id > m.id) || null);
    }
    C.more = r.more; if (r.messages.length) C.first = r.messages[0].id;
    wireMsgs(); window.CladLive?.noteSeen(list);
    if (anchor) box.scrollTop += anchor.getBoundingClientRect().top - top;       // what was on screen stays there
  } catch { /* the next scroll tries again */ }
  finally { C.older = false; }
  fillChat();
}
function fillChat() { const box = $('#msgs'); if (box.scrollHeight <= box.clientHeight) olderChat(); }      // nothing to scroll yet
let chatTop = 0;
$('#msgs').addEventListener('scroll', () => { const t = $('#msgs').scrollTop, up = t < chatTop; chatTop = t; if (up) olderChat(); });
$('#msgs').addEventListener('wheel', e => { if (e.deltaY < 0) olderChat(); }, { passive: true });
async function pollChat() {
  if (!S.project) return;
  const slug = S.project.slug; let first = false;
  if (C.slug !== slug) { Object.assign(C, { slug, last: 0, unread: 0, first: 0, more: false }); C.questions.clear(); C.answers.clear(); $('#msgs').innerHTML = ''; renderUnread(); first = true; }
  try {
    const r = await api(`/api/projects/${slug}/messages?${C.last ? `after=${C.last}` : `limit=${PAGE}`}`);
    if (C.slug === slug) {
      C.ok = true;
      if (!r.messages) addMsgs(r, first);
      else if (!C.last && r.messages.length) { C.first = r.messages[0].id; C.more = r.more; addMsgs([...r.open, ...r.messages], true); fillChat(); }
    }
  } catch { C.ok = false; }
  updateStatus();
}
let liveTickC = 0;      // with the live event stream (live.js) up, polling is only a slow safety net
setInterval(() => { if (!document.hidden && !(window.CladLive?.ok && ++liveTickC % 10)) pollChat(); }, 2500);
async function sendMsg() {
  const text = $('#mtext').value.trim(); if (!text || !S.project || $('#msend').disabled) return;     // disabled: the last one is still on its way
  $('#msend').disabled = true;
  const slug = S.project.slug;
  let imgs = [];
  try {
    const body = { text, author: 'user', version_id: S.view === 'part' ? S.versionId : null, selections: [], snapshot: null };
    const asm = S.view === 'asm', ai = asm ? instOf(S.selection.find(s => s.inst)?.inst) : null;
    const att = (S.view === 'part' || (asm && ai?.version_id)) && S.selection.some(s => s.kind !== 'section') && $('#attach').checked;
    if (att && asm) body.version_id = ai.version_id;
    if (att) {
      S.hover = null; paint(); renderer.render(scene, camera);
      body.snapshot = snapshotUrl();
      body.selections = S.selection.filter(s => !asm || s.kind !== 'section').map(s => selOut(s, asm, ai?.id));
    }
    imgs = window.CladAccount?.takeImages() || [];
    const m = imgs.length ? await CladAccount.postMultipart(`/api/projects/${slug}/messages`, body, imgs)
      : await api(`/api/projects/${slug}/messages`, { method: 'POST', body });
    if (S.project?.slug !== slug) { if (unsent.get(slug)?.msg.trim() === text) unsent.get(slug).msg = ''; $('#msend').disabled = false; return; }
    $('#mtext').value = ''; if (att) { S.selection = []; renderChips(); paint(); }
    if (!window.CladLive?.connected()) C.queued.add(m.id);
    addMsgs([m], false); C.ok = true; updateStatus();
  } catch (e) {
    toast('Could not send message: ' + e.message, true);
    if (imgs.length && S.project?.slug === slug) CladAccount.addImages(imgs);      // not sent: they are still attached
    else if (imgs.length) { const d = unsent.get(slug); if (d) d.files = [...imgs, ...d.files]; }
  }
  $('#msend').disabled = false;
}
$('#msend').onclick = sendMsg;
$('#mtext').onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMsg(); } };

// ---------------------------------------------------------------- thumbnails
const thumbSent = new Set();
function maybeThumb(vid) {
  const t = S.part?.thumbnail;
  if (thumbSent.has(vid) || (t && t.includes(`/versions/${vid}/`)) || !partMesh) return;
  thumbSent.add(vid);
  let data;
  const pr = renderer.getPixelRatio(), pos = camera.position.clone(), tg = controls.target.clone(), cq = camera.quaternion.clone(), cup = camera.up.clone();
  const hide = [markerGroup, dimScene, profile.group, ...rimObjs()]; hide.forEach(o => o.visible = false);
  try {
    renderer.setPixelRatio(1); renderer.setSize(400, 300, false); camera.aspect = 4 / 3; camera.updateProjectionMatrix();
    section.setOn(false); setView('iso'); threadsOn.value = 0; renderer.render(scene, camera); data = canvas.toDataURL('image/png'); if (S.section.on) section.setOn(true);
  } finally {
    threadsOn.value = 1; hide.forEach(o => o.visible = true); renderer.setPixelRatio(pr); resize();
    camera.position.copy(pos); controls.target.copy(tg); camera.quaternion.copy(cq); camera.up.copy(cup); camera.updateMatrixWorld();
  }
  api(`/api/versions/${vid}/thumbnail`, { method: 'POST', body: { image: data } }).catch(() => {});
}

// ---------------------------------------------------------------- measuring
const dimScene = new THREE.Group(); scene.add(dimScene);
const dimItems = [];                       // {pos, el}: HTML labels following 3D points
const M = { picks: [], cur: [], old: [], text: '' };
let dimDraws = [];
function mkLabel(pos, text, cls) {
  const el = document.createElement('div'); el.className = 'dl3 ' + cls; el.textContent = text; $('#dims').appendChild(el);
  const it = { pos, el }; dimItems.push(it); return it;
}
function dimLine(a, b, text, { color = 0xf4a27c, cls = '' } = {}) {
  const g = new THREE.Group(), A = new THREE.Vector3(...a), B = new THREE.Vector3(...b);
  const mk = m => new m({ color, depthTest: false, transparent: true });
  const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints([A, B]), mk(THREE.LineBasicMaterial)); line.renderOrder = 11; g.add(line);
  g.add(screenDot(a, color), screenDot(b, color));
  dimScene.add(g);
  return { group: g, label: mkLabel(A.clone().add(B).multiplyScalar(0.5), text, cls) };
}
function dotAt(p) {
  const g = new THREE.Group(); g.add(screenDot(p, 0xf4a27c)); dimScene.add(g); return { group: g };
}
function disposeDraw(d) {
  dimScene.remove(d.group); d.group.traverse(o => { o.geometry?.dispose(); o.material?.dispose(); });
  if (d.label) { d.label.el.remove(); dimItems.splice(dimItems.indexOf(d.label), 1); }
}
function updateLabels() {
  if (!dimItems.length) return;
  const rect = canvas.getBoundingClientRect();
  for (const it of dimItems) {
    const [x, y, z] = project(it.pos.toArray(), rect);
    it.el.style.display = z > 1 ? 'none' : ''; it.el.style.left = x + 'px'; it.el.style.top = y + 'px';
  }
}
function fade(items) { for (const d of items) { d.group.traverse(o => { if (o.material) o.material.opacity = 0.3; }); d.label?.el.classList.add('faint'); } }
const placeKey = id => { const r = instRec(id); return r && `${r.vid} ${r.M.elements.join()}`; };
// a measurement is in world coordinates: once one of its components moved, changed or went, it is wrong
function dropStaleMeasures() {
  const stale = d => d.of?.some(([id, key]) => placeKey(id) !== key);
  M.old = M.old.filter(d => !stale(d) || (d.forEach(disposeDraw), false));
  if (stale(M.cur)) { M.cur.forEach(disposeDraw); M.cur = []; M.picks = []; M.text = ''; $('#measpanel').hidden = true; }
}
function newMeasure() {
  if (M.cur.length) { fade(M.cur); M.old.push(M.cur); while (M.old.length > 5) M.old.shift().forEach(disposeDraw); }
  M.cur = []; M.picks = []; M.text = '';
}
function clearMeasures() {
  [...M.old, M.cur].forEach(a => a.forEach(disposeDraw)); M.old = []; M.cur = []; M.picks = []; M.text = '';
  $('#measpanel').hidden = true;
}
function clearDims() { dimDraws.forEach(disposeDraw); dimDraws = []; }
function rebuildDims() {
  clearDims(); if (!S.dims || (!S.mesh && S.view !== 'asm')) return;
  const { min, max } = bbox, o = diag * 0.04, sz = bbox.getSize(new THREE.Vector3());
  dimDraws = [
    dimLine([min.x, min.y - o, min.z], [max.x, min.y - o, min.z], `X ${fmt(sz.x)} mm`, { color: 0xe11d48, cls: 'dim' }),
    dimLine([max.x + o, min.y, min.z], [max.x + o, max.y, min.z], `Y ${fmt(sz.y)} mm`, { color: 0x16a34a, cls: 'dim' }),
    dimLine([min.x - o, min.y - o, min.z], [min.x - o, min.y - o, max.z], `Z ${fmt(sz.z)} mm`, { color: 0x2563eb, cls: 'dim' })];
}
$('#dimbtn').onclick = () => { S.dims = !S.dims; $('#dimbtn').classList.toggle('on', S.dims); rebuildDims(); };
function setMeasure(on) {
  if (on) printlist.off();
  S.measure = on; $('#measbtn').classList.toggle('on', on); canvas.style.cursor = on ? 'crosshair' : '';
  if (!on) clearMeasures(); else if (M.text) $('#measpanel').hidden = false;
  S.hover = null; paint();
  $('#hint').textContent = on ? 'Click two things to measure' : HINT;
}
$('#measbtn').onclick = () => setMeasure(!S.measure);
// While measuring, a click on anything but the model (empty viewport, any other page element) turns measure off (and clears it).
// Kept: the measure button, the readout panel, and orbit/pan drags (moved > 4 px).
{
  let md = null;
  document.addEventListener('pointerdown', ev => { md = S.measure && ev.button === 0 ? [ev.clientX, ev.clientY, ev.target, section.busy() || (asmMove?.busy() ?? false)] : null; }, true);
  document.addEventListener('pointerup', ev => {
    if (!md || !S.measure) { md = null; return; }
    const [x, y, tg, gz] = md; md = null;
    if (ev.button !== 0 || Math.hypot(ev.clientX - x, ev.clientY - y) > 4) return;
    if (tg.closest?.('#measbtn, #measpanel, .secchip, .asmmenu')) return;
    if (tg === canvas) {
      if (S.view !== 'part' && S.view !== 'asm') return;
      if (gz) return;
      const p = pickMeasure(ev);
      if (p) return;                      // geometry: the canvas handler measures it
    }
    setMeasure(false);
  }, true);
}
const pname = p => `${p.inst ? '#' + p.inst + ' ' : ''}${p.kind} #${p.id}`;      // in the copied text, for the Designer
const ptitle = p => ({ vertex: 'Corner', edge: 'Edge', face: 'Face', point: 'Point' })[p.kind] || p.kind;
function ptOf(p) { return p.point || (p.kind === 'vertex' ? meshOf(p).vertices[p.id]?.pos : null); }
function props(p) {
  const out = [], MM = meshOf(p);
  if (p.kind === 'face') { const f = MM.faces[p.id]; if (!f) return out;
    out.push(['Type', f.type.toLowerCase()], ['Area', fmt(f.area, 2) + ' mm²']);
    if (f.thread) out.push(['Thread', `${f.thread.label} ${f.thread.internal ? 'internal' : 'external'}`]);
    if (f.radius != null) out.push([f.type === 'CYLINDER' ? 'Cyl. radius' : 'Radius', fmt(f.radius) + ' mm'], ['Diameter', fmt(2 * f.radius) + ' mm']); }
  else if (p.kind === 'edge') { const e = MM.edges[p.id]; if (!e) return out;
    out.push(['Type', e.type.toLowerCase()], ['Length', fmt(e.length) + ' mm']);
    if (e.radius != null) out.push(['Radius', fmt(e.radius) + ' mm'], ['Diameter', fmt(2 * e.radius) + ' mm']); }
  else { const v = MM.vertices[p.id]; if (v) out.push(['Position', v.pos.map(x => fmt(x)).join(', ')]); }
  return out;
}
function showPanel(title, html, text) {
  M.text = text; const el = $('#measpanel'); el.hidden = false;
  el.innerHTML = `<b>${esc(title)}</b>${html}<div class="acts"><button data-a="copy">Copy</button><button data-a="add">Add to message</button></div>`;
  el.querySelector('[data-a=copy]').onclick = e => copyText(M.text, e.target);
  el.querySelector('[data-a=add]').onclick = () => {
    const t = $('#mtext'); t.value = (t.value ? t.value.replace(/\s*$/, '\n') : '') + M.text; setTab('chat'); t.focus();
  };
}
async function copyText(t, btn) {
  try { await navigator.clipboard.writeText(t); } catch {
    const ta = document.createElement('textarea'); ta.value = t; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch {} ta.remove();
  }
  if (btn) { btn.textContent = 'Copied'; setTimeout(() => btn.textContent = 'Copy', 1200); }
}
const kvHtml = rows => `<div class="kv">${rows.map(([k, v]) => `<span>${esc(k)}</span><span>${esc(v)}</span>`).join('')}</div>`;
async function measureClick(p) {
  if (!p || (!S.mesh && S.view !== 'asm')) return;
  if (M.picks.length >= 2) newMeasure();
  // clicking the same entity again as the second pick does nothing (distance 0 is meaningless)
  if (M.picks.length === 1 && M.picks[0].kind === p.kind && M.picks[0].id === p.id && M.picks[0].inst === p.inst && p.kind !== 'point') return;
  const picks = M.picks; picks.push(p);
  const pt = ptOf(p); if (pt) M.cur.push(dotAt(pt));
  M.cur.of = picks.filter(q => q.inst).map(q => [q.inst, placeKey(q.inst)]);      // where the measured components were
  if (picks.length === 1) {
    const rows = props(p);
    return showPanel(ptitle(p), kvHtml(rows) + '<div class="mute" style="margin-top:6px">Click a second entity to measure</div>',
      `${pname(p)}: ${rows.map(([k, v]) => `${k.toLowerCase()} ${v}`).join(', ')}`);
  }
  const [a, b] = picks, asm = S.view === 'asm', selOf = q => ({ kind: q.kind, id: q.id, ...(asm && { instance: q.inst, ...(q.kind === 'point' && { point: q.point }) }) });
  showPanel('Measuring…', '', '');
  let r = null;
  try { r = await api(asm ? `/api/projects/${S.project.slug}/assembly/measure` : `/api/versions/${S.versionId}/measure`, { method: 'POST', body: { a: selOf(a), b: selOf(b) } }); } catch {}
  if (M.picks !== picks) return;
  let d, pa, pb, delta, angle = null, par = null, exact = !!r && r.distance != null;
  if (exact) { d = r.distance; pa = r.point_a; pb = r.point_b; delta = r.delta; angle = r.angle_deg; par = r.parallel; }
  else { pa = ptOf(a); pb = ptOf(b); if (!pa || !pb) return showPanel('Measure failed', '', ''); delta = pb.map((v, k) => v - pa[k]); d = Math.hypot(...delta); }
  const near = d, cc = exact && r.center_distance != null;          // two holes: centre to centre, the end dots move onto the centres
  if (cc) { d = r.center_distance; pa = r.center_a; pb = r.center_b; delta = r.center_delta; if (r.axis_angle_deg >= 0.1) angle = r.axis_angle_deg; M.cur.splice(0).forEach(disposeDraw); }
  M.cur.push(dimLine(pa, pb, (exact ? '' : '≈ ') + fmt(d) + ' mm'));
  const rows = [[cc ? 'Center distance' : 'Distance', fmt(d, 2) + ' mm' + (exact ? '' : ' (approx)')], ['ΔX', fmt(delta[0], 2)], ['ΔY', fmt(delta[1], 2)], ['ΔZ', fmt(delta[2], 2)]];
  if (cc) rows.push(['Closest distance', fmt(near, 2) + ' mm']);
  if (angle != null) rows.push(['Angle', fmt(angle, 1) + '°']);
  if (par != null) rows.push(['Parallel', par ? 'yes' : 'no']);
  showPanel(`${ptitle(a)} ↔ ${ptitle(b)}`, kvHtml(rows) + (exact ? '' : '<div class="mute">approx: point to point, server measure unavailable</div>'),
    `${cc ? 'Center distance' : 'Distance'} ${pname(a)} ↔ ${pname(b)}: ${d.toFixed(2)} mm${exact ? '' : ' (approx)'}${angle != null ? `, angle ${fmt(angle, 1)}°` : ''}`);
}

// poll for new versions (Claude builds), imports, plate changes and comment changes
async function pollProject() {
  if (!S.project || $('#proj').hidden || xformBusy) return;
  try {
    const slug = S.project.slug, p = await getProject(slug);
    if (S.project?.slug !== slug) return;
    if (S.view === 'part') {
      const mine = p.parts.find(x => x.slug === S.part?.slug);
      S.project = p;
      if (mine && S.part && (mine.latest?.id ?? 0) !== (S.part.versions.at(-1)?.id ?? 0)) {
        const fresh = await api(`/api/projects/${p.slug}/parts/${mine.slug}`);
        S.part = fresh; renderVersions();
        if (S.followLatest || !S.versionId) go(p.slug, fresh.versions.at(-1).num);
        else { $('#banner').hidden = false; $('#banner').textContent = `v${fresh.versions.at(-1).num} is available: click to view`; }
      }
      await loadComments(false);
    } else {
      const sig = asmSig(p);
      S.project = p;
      if (sig !== S.psig) renderAsm();
      else if (printlist.on) paint();      // marks from another tab: colours only
      await loadComments(false);
    }
  } catch {}
}
let liveTickP = 0;
setInterval(() => { if (!document.hidden && !(window.CladLive?.ok && ++liveTickP % 10)) pollProject(); }, 3000);

// ---------------------------------------------------------------- assembly (section filled in below)
// One assembly per project: instances of parts with a transform. The viewer renders every visible instance with its
// 4x4 matrix; picks carry the instance id. Picked points are kept in true world coordinates .
const asmGroup = new THREE.Group(), asmDeco = new THREE.Group(); scene.add(asmGroup, asmDeco);
asmGroup.visible = false;
const asmRecs = [];                          // {inst, vid, group, mesh3, cap, edges, geo, mesh, faceOfTri, vertRange, base, M, ofs}
const AGEO = new Map();         // geoKey and mesh_key -> promise of a geometry record; only what the shown assembly uses is kept
let partTok = 0;
const PALETTE = [0x9fb4d0, 0xa8c9a0, 0xd8b98a, 0xc59fc0, 0x93c9c4, 0xd6a3a3];
let asmTok = 0, xformBusy = false, checkBox = null;
const colorOf = part => PALETTE[Math.max(0, S.project.parts.findIndex(x => x.id === part?.id)) % PALETTE.length];   // by position: parts.idx can repeat
const navigate = h => { if (location.hash === h) route(); else location.hash = h; };
const instRec = id => asmRecs.find(r => r.inst.id === id);
const instOf = id => (id == null ? null : S.project?.assembly.instances.find(i => i.id === id) || null);
const meshOf = s => s._m || (s.inst ? instRec(s.inst)?.mesh : S.mesh);
const M4 = m => new THREE.Matrix4().set(...m.flat());
const hex = c => '#' + c.toString(16).padStart(6, '0');
const geoKey = i => i.geom_key ?? i.version_id;      // flexible parts: the shape also depends on the installed length
const asmSig = p => JSON.stringify([p.assembly.instances.map(i => [i.id, i.name, i.part, geoKey(i), i.visible, i.status, ...i.at, ...i.rot]),
  p.parts.map(x => [x.id, x.name, x.group, x.status, x.latest?.id, x.instances, !!x.thumbnail])]);
const unionBBox = list => {
  const bs = list.map(i => i.bbox).filter(Boolean);
  return bs.length ? { min: [0, 1, 2].map(k => Math.min(...bs.map(b => b.min[k]))), max: [0, 1, 2].map(k => Math.max(...bs.map(b => b.max[k]))) } : null;
};

function loadAsmGeo(inst) {
  const id = geoKey(inst), key = inst.mesh_key;            // same content hash = same geometry
  if (AGEO.has(id)) return AGEO.get(id);
  if (key && AGEO.has(key)) { AGEO.set(id, AGEO.get(key)); return AGEO.get(id); }
  const json = () => api(inst.mesh);                       // "~": a spring length that is not built yet has only the JSON stand-in
  const loading = (String(id).endsWith('~') ? json() : import('./meshload.js').then(m => m.loadMesh(inst.mesh, json, inst.mesh_key))).then(mesh => {
    typedMesh(mesh);
    const pos = new THREE.BufferAttribute(mesh.positions, 3), idx = new THREE.BufferAttribute(mesh.indices, 1);
    const geo = new THREE.BufferGeometry(); geo.setAttribute('position', pos); geo.setIndex(idx); geo.computeVertexNormals();
    const faceOfTri = new Int32Array(idx.count / 3);
    const vertRange = mesh.faceRanges.map(([start, count], fid) => {
      let lo = Infinity, hi = -1;
      for (let t = start; t < start + count; t++) {
        faceOfTri[t] = fid;
        for (let k = 0; k < 3; k++) { const v = idx.array[t * 3 + k]; if (v < lo) lo = v; if (v > hi) hi = v; }
      }
      return [lo, hi];
    });
    const seg = [];
    for (const e of mesh.edges) for (let i = 0; i < e.points.length - 1; i++) seg.push(...e.points[i], ...e.points[i + 1]);
    return { mesh, geo, pos, idx, nor: geo.attributes.normal, thread: threadAttributes(mesh), edge2: segGeometry(new Float32Array(seg)), faceOfTri, vertRange };
  });
  AGEO.set(id, loading);
  if (key) AGEO.set(key, loading);
  loading.catch(() => { for (const [k, p] of AGEO) if (p === loading) AGEO.delete(k); });      // a failed load is tried again next time
  return loading;
}
// drop every entry `insts` do not use, and free what no kept entry and no record uses
function pruneGeo(insts) {
  const used = new Set(insts.flatMap(i => [geoKey(i), i.mesh_key])), dropped = new Set();
  for (const [k, p] of AGEO) if (!used.has(k)) { dropped.add(p); AGEO.delete(k); }
  for (const p of AGEO.values()) dropped.delete(p);
  for (const p of dropped) p.then(g => {
    if (asmRecs.some(r => r.mesh === g.mesh)) return;
    g.geo.dispose(); g.edge2.dispose(); disposeEdges(g);
  }, () => {});
}

function makeRec(inst, g, part) {
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', g.pos); geo.setAttribute('normal', g.nor); geo.setIndex(g.idx);
  geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(g.pos.count * 3), 3));
  const mesh3 = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ vertexColors: true, metalness: 0.05, roughness: 0.65, clippingPlanes: [],
    polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1, emissive: 0x000000 }));
  addThreads(geo, mesh3.material, g.mesh, g.thread);
  const cap = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: 0xe0564a, side: THREE.BackSide, clippingPlanes: [] })); cap.visible = false;
  const edges = instanceEdges(g, dark ? 0x0b0d10 : 0x2b303a); edges.visible = S.showEdges;     // edges.js
  const group = new THREE.Group(); group.matrixAutoUpdate = false; group.add(mesh3, cap, edges); asmGroup.add(group);
  mesh3.userData.inst = cap.userData.inst = inst.id; accelerate(mesh3);      // bvh.js
  const rec = { inst, vid: geoKey(inst), group, mesh3, cap, edges, geo, mesh: g.mesh, faceOfTri: g.faceOfTri, vertRange: g.vertRange,
    base: new THREE.Color(colorOf(part)), M: new THREE.Matrix4(), ofs: new THREE.Vector3() };
  asmRecs.push(rec); return rec;
}
function removeRec(r) { asmGroup.remove(r.group); r.geo.dispose(); r.mesh3.material.dispose(); r.cap.material.dispose(); disposeLineMat(r.edges.material); asmRecs.splice(asmRecs.indexOf(r), 1); }

// ---- 3D highlight of the part Claude is working on: a soft fresnel rim light (accent colour, ~1.6 s breathing, steady under
// reduced motion) drawn as an additive shell over the surface. Instances carry it in their group, so it follows the
// instance matrix, the section clipping and version reloads.
const hl = { part: null, objs: [] };
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');
const rimObjs = () => hl.objs;
function hlClear() { for (const o of hl.objs) { o.parent?.remove(o); rimMats.delete(o.material); o.material.dispose(); } hl.objs = []; }
function hlAttach(parent, geo) {
  const m = glowMaterial(S.section.on ? [clipPlane] : []); rimMats.add(m);
  const rim = new THREE.Mesh(geo, m); rim.visible = !printlist.on; rim.renderOrder = 2; rim.raycast = () => {}; rim.userData.hl = true;
  parent.add(rim); hl.objs.push(rim);
}
function hlSync() {
  hlClear();
  const slug = hl.part; if (!slug) return;
  if (S.view === 'asm') { for (const r of asmRecs) if (r.inst.part === slug) hlAttach(r.group, r.geo); }
  else if (S.view === 'part' && partMesh && S.part?.slug === slug) hlAttach(world, partMesh.geometry);
}
function setWork(slug) { slug = slug || null; if (slug === hl.part) return; hl.part = slug; hlSync(); }
function hlPulse() { if (hl.objs.length) glowTick(reduceMotion.matches); }

function placeAll() {
  for (const r of asmRecs) {
    r.M = M4(r.inst.matrix); r.ofs = new THREE.Vector3();
    r.group.matrix.copy(r.M).premultiply(new THREE.Matrix4().makeTranslation(r.ofs.x, r.ofs.y, r.ofs.z));
    r.group.matrixWorldNeedsUpdate = true; r.group.visible = !!r.inst.visible;
  }
  guide?.apply();      // an open assembly guide decides what is shown, and where a moving part is
  asmGroup.updateMatrixWorld(true);
}

function asmDecor() {
  for (const o of [...asmDeco.children]) { if (o === checkBox) continue; asmDeco.remove(o); o.geometry?.dispose(); o.children?.forEach?.(c => c.geometry?.dispose()); }
  const vis = S.project.assembly.instances.filter(i => i.visible);
  const box = unionBBox(vis.length ? vis : S.project.assembly.instances) || S.project.assembly.bbox;
  if (!box) { bbox.set(new THREE.Vector3(-50, -50, 0), new THREE.Vector3(50, 50, 50)); diag = 150; return; }
  bbox.set(new THREE.Vector3(...box.min), new THREE.Vector3(...box.max)); diag = bbox.getSize(new THREE.Vector3()).length() || 100;
  controls.setBounds(bbox.getCenter(new THREE.Vector3()), diag);
}

async function showAsm(sameProject) {
  const was = S.view;
  if (was === 'part') { clearWorld(); S.mesh = null; S.meshVid = null; S.versionId = null; }
  S.view = 'asm'; document.body.classList.add('asm'); S.part = null;
  S.selection = []; S.hover = null; S.focusComment = null; S.comments = []; S.lastSig = '';
  $('#lp-part').hidden = true; $('#lp-asm').hidden = false; $('#asmbar').hidden = false; $('#toolbar').hidden = false;
  $('#pins').style.display = ''; $('#dims').style.display = '';
  world.visible = false; markerGroup.visible = true; dimScene.visible = true; asmGroup.visible = true; asmDeco.visible = true;
  $('[data-tab=comments]').hidden = false; $('#tab-comments').hidden = C.tab !== 'comments';
  $('#banner').hidden = true; $('#measpanel').hidden = true;
  $('#hint').textContent = HINT; $('#plseg').hidden = false;
  $('#buildinfo').textContent = '';
  setCrumb(null); renderChips();
  const newCam = S.camAsm !== S.project.slug;
  $('#partslist').style.paddingTop = '';
  const slug = S.project.slug;
  await renderAsm();
  if (S.view !== 'asm' || S.project?.slug !== slug) return;      // left while it loaded
  S.camAsm = slug;
  if (newCam || was === 'part') setView(newCam ? 'iso' : 'fit');
  selectPending();
  if (pendingGuide?.slug === slug) { const id = pendingGuide.id; pendingGuide = null; showGuide(id); }
  await loadComments(true);
}

async function renderAsm() {
  if (!S.project || S.view !== 'asm') return;
  const tok = ++asmTok, P = S.project, insts = P.assembly.instances;
  S.psig = asmSig(P);
  const live = id => insts.some(i => i.id === id);     // nothing stays selected that was removed meanwhile
  if (S.selInst != null && !live(S.selInst)) S.selInst = null;
  if (S.selection.some(s => s.inst && !live(s.inst))) { S.selection = S.selection.filter(s => !s.inst || live(s.inst)); renderChips(); }
  const need = insts.filter(i => i.version_id);
  const geos = await Promise.all(need.map(loadAsmGeo));
  if (tok !== asmTok || S.view !== 'asm') return;
  for (const r of [...asmRecs]) { const i = insts.find(x => x.id === r.inst.id); if (!i || geoKey(i) !== r.vid) removeRec(r); }
  need.forEach((i, k) => {
    const part = P.parts.find(x => x.id === i.part_id);
    const r = instRec(i.id) || makeRec(i, geos[k], part);
    r.inst = i; r.base.setHex(colorOf(part));
  });
  placeAll(); asmDecor(); followPlacement(); applySection(); paint(); hlSync(); asmMove.placeTriad();
  if (S.check && S.checkAt !== checkSig()) runCheck();      // something was moved, rebuilt, added or removed since
  if (!document.activeElement?.closest?.('#xform')) renderXform();
  renderPartsList(); renderAsmExport(); renderCheck();
  if (S.dims) rebuildDims();
  need.forEach((i, k) => { const part = P.parts.find(x => x.id === i.part_id); if (part && !part.thumbnail && part.latest?.id === i.version_id && !i.flex?.compression_mm) plateThumb(part, geos[k]); });
  pruneGeo(need);      // older versions, other spring lengths, removed instances
}

// what is kept in world coordinates follows the components: the picked points (chips, a new comment's pin) and measurements
function followPlacement() {
  let changed = false;
  for (const s of S.selection) {
    const r = s.local && s.point && instRec(s.inst); if (!r) continue;
    const p = new THREE.Vector3(...s.local).applyMatrix4(r.M).toArray().map(v => +v.toFixed(4));
    if (p.join() !== s.point.join()) { s.point = p; changed = true; }
  }
  if (changed) renderChips();
  dropStaleMeasures();
}

// ---- painting
function faceCol(r, fid, col) {
  const [lo, hi] = r.vertRange[fid] || [0, -1], a = r.geo.attributes.color.array;
  for (let v = lo; v <= hi; v++) col.toArray(a, v * 3);
}
function paintAsm() {
  if (printlist.on) return printlist.paint();
  for (const r of asmRecs) {
    const attr = r.geo.attributes.color, a = attr.array, id = r.inst.id;
    const base = S.checkSel?.ids.includes(id) ? COL.check : r.base;
    const key = base.getHex();
    if (r.paintKey !== key) { for (let i = 0; i < a.length; i += 3) { a[i] = base.r; a[i + 1] = base.g; a[i + 2] = base.b; } attr.needsUpdate = true; r.paintKey = key; }
    r.mesh3.material.emissive.setHex(id === S.selInst ? 0xf4a27c : 0x000000); r.mesh3.material.emissiveIntensity = 0.18;
  }
  guide?.paint();
  overlayDraw(true, s => { const r = s.inst && instRec(s.inst); return r && { t: { geo: r.geo, mesh: r.mesh }, m: r.group }; });
}

// ---- picking (faces/points by ray, edges/vertices by screen distance); points are returned in true world coordinates
function pickAsm(ev, mode = S.mode, tol) {
  const [mx, my, rect] = toNdc(ev);
  ray.setFromCamera(ndc, camera);
  const vis = asmRecs.filter(r => r.group.visible);
  const hit = ray.intersectObjects(vis.map(r => r.mesh3), false).filter(h => visibleBySection(h.point.toArray()))[0];
  const R = hit && instRec(hit.object.userData.inst);
  const fix = (r, wp) => { const l = wp.clone().applyMatrix4(r.group.matrixWorld.clone().invert()); return [l.toArray().map(v => +v.toFixed(4)), l.clone().applyMatrix4(r.M).toArray().map(v => +v.toFixed(4))]; };
  if (mode === 'part') return R ? { kind: 'part', inst: R.inst.id } : null;
  if (mode === 'face' || mode === 'point') {
    if (!R) return null;
    const fid = R.faceOfTri[hit.faceIndex], [local, point] = fix(R, hit.point);
    if (mode === 'face') return { kind: 'face', id: fid, inst: R.inst.id, point, local };
    const n = hit.face.normal.clone().transformDirection(R.M);
    return { kind: 'point', id: fid, inst: R.inst.id, point, local, pointNormal: n.toArray().map(v => +v.toFixed(4)) };
  }
  const objs = vis.map(r => r.mesh3), seen = p => visibleFromCamera(p, objs);
  const cand = [], lim = tol ?? (mode === 'vertex' ? 12 : 9);
  if (mode === 'vertex' || mode === 'edge') for (const r of vis) screenCandidates(cand, r, mode, camera, rect, mx, my, lim, S.section.on ? clipPlane : null);     // pickfast.js
  cand.sort((x, y) => x.d - y.d);
  const res = cand.slice(0, 10).find(c => seen(c.w));
  if (!res) return null;
  const local = res.pt.map(v => +v.toFixed(4)), point = new THREE.Vector3(...res.pt).applyMatrix4(res.rec.M).toArray().map(v => +v.toFixed(4));
  return mode === 'vertex' ? { kind: 'vertex', id: res.best.id, inst: res.rec.inst.id, point, local }
    : { kind: 'edge', id: res.best.id, inst: res.rec.inst.id, ...(tol != null && { point, local }) };
}

// ---- selection, transform panel (instances are rows of the parts list)
function selectInst(id, fromPick) { S.selInst = id ?? null; renderPartsList(); renderXform(); asmMove.placeTriad(); if (!fromPick) paint(); }
// S.selInst follows a changed S.selection: `id` if it is (still) selected, else another selected instance, else none
function followSel(id) { selectInst(S.selection.some(s => s.inst && s.inst === id) ? id : S.selection.find(s => s.inst)?.inst, true); }
// Ctrl+click: whole components in or out of the selection (all in when one of them is not yet)
const wholeSel = ids => ids.map(id => ({ kind: 'part', inst: id }));
function showSel(id) { S.focusComment = null; S.highlightCheck = null; followSel(id); renderChips(); paint(); renderComments(); }
function toggleInsts(ids) {
  if (printlist.on) return;
  if (S.selInst != null && !S.selection.some(s => s.inst === S.selInst))       // selected by a list click only: it stays
    S.selection = [...S.selection.filter(s => s.kind === 'section'), ...wholeSel([S.selInst])];
  const off = ids.every(id => S.selection.some(s => s.kind === 'part' && s.inst === id));
  S.selection = [...S.selection.filter(s => !ids.includes(s.inst)), ...(off ? [] : wholeSel(ids))];
  showSel(off ? S.selInst : ids[0]);
}
// the right-click menu. From the 3D view (`view`) it has the tools too and never changes a selection: the component under the
// pointer is selected only when nothing is. From the parts list: for the selection the row is part of, else the row is selected.
function openMenu(x, y, ids, view) {
  if (printlist.on || (S.view !== 'asm' && S.view !== 'part')) return;       // the printlist has its own right-click
  const asm = S.view === 'asm';
  if (asm && ids.length && !(view ? selInsts().length : ids.every(id => selInsts().includes(id)))) {
    S.selection = [...S.selection.filter(s => s.kind === 'section'), ...wholeSel(ids)];
    showSel(ids[0]);
  }
  $('#tip').hidden = true;
  asmMenu.show(x, y, asm ? selInsts() : [], view);
}
const asmMenu = createAsmMenu({ instOf: id => instOf(id), open: id => openInst(id), del: id => removeInst(id), triad: () => asmMove.setTriad(true),
  setVisible: want => setVisible(want),
  state: () => ({ mode: S.mode, section: S.section.on, measure: S.measure, selected: !!S.selection.length || S.view === 'asm' && S.selInst != null,
    hidden: S.view === 'asm' && S.project.assembly.instances.some(i => !i.visible) }),
  mode: m => setMode(m), clear: () => clearSelection(), section: () => $('#secbtn').click(), measure: () => setMeasure(!S.measure),
  fit: () => setView('fit', true), showAll: () => $('#showall').click(),
  print: ids => {
    const url = `/print.html#/${S.project.slug}/~${ids.join(',')}`;
    const w = openWindow(url, `clad-print-${S.project.slug}`);
    if (w) w.focus(); else location.assign(url);          // blocked pop-up
  } });
const openInst = id => { const i = instOf(id); if (i) navigate(`#/${S.project.slug}/part/${i.part}`); };
function renderXform() {}      // the transform panel was removed: move instances with the triad (T / right-click)
const asmMove = createAsmMove({ scene, camera, canvas, nav: controls,
  active: () => !$('#proj').hidden && S.view === 'asm' && !printlist.on && !guide?.on, measuring: () => S.measure, sectionBusy: () => section.busy(),
  hitInstance: ev => hitInstance(ev), instOf: id => instOf(id), rec: id => instRec(id), selected: () => S.selInst,
  selectInst: (id, p) => selectInst(id, p), patch: (id, body) => patchInst(id, body), menu: (x, y, inst) => openMenu(x, y, inst == null ? [] : [inst], true), closeMenu: () => asmMenu.close(), toast: (m, err) => toast(m, err !== false),
  hasMates: () => true, freeInfo: id => api(`/api/projects/${S.project.slug}/mates/free?instance=${id}`),
  drive: (id, target) => driveInst({ instance: id, target }), driveValues: values => driveInst({ values }),
  preview: (id, D, chain = []) => {
    if (!D) return placeAll();
    for (const k of [id, ...chain]) {
      const r = instRec(k); if (!r) continue;
      r.group.matrix.copy(r.M).premultiply(new THREE.Matrix4().makeTranslation(r.ofs.x, r.ofs.y, r.ofs.z)).premultiply(D); r.group.matrixWorldNeedsUpdate = true;
    }
  } });
// Mate drive (instances positioned by mates, set by the agent): the server projects onto the free directions and clamps at the limits.
async function driveInst(body) {
  xformBusy = true;
  try {
    const slug = S.project.slug;
    const r = await api(`/api/projects/${slug}/mates/drive`, { method: 'POST', body });
    if (S.project?.slug !== slug) return null;
    const list = S.project.assembly.instances;
    for (const i of r.instances || []) { const k = list.findIndex(x => x.id === i.id); if (k >= 0) list[k] = i; }
    S.project.assembly.bbox = unionBBox(list);
    await renderAsm();
    return r;
  } catch (e) { toast(e.message, true); placeAll(); return null; }
  finally { xformBusy = false; }
}
async function patchInst(id, body) {
  xformBusy = true;
  try {
    const slug = S.project.slug;
    const r = await api(`/api/projects/${slug}/assembly/instances/${id}`, { method: 'PATCH', body });
    if (S.project?.slug !== slug) return;
    const list = S.project.assembly.instances, k = list.findIndex(x => x.id === id);
    if (k >= 0) list[k] = r;
    S.project.assembly.bbox = unionBBox(list);
    await renderAsm();
    if (list.some(i => i.flex?.mode === 'between')) await reloadProject();      // springs follow their seats
    if (!('visible' in body) && !S.check) runCheck();      // a check on screen: renderAsm has renewed it
  } catch (e) { toast(e.message, true); placeAll(); }      // refused (e.g. a spring between seats): back to where it is
  finally { xformBusy = false; }
}
async function removeInst(id) {
  const i = instOf(id); if (!i) return;
  try { await api(`/api/projects/${S.project.slug}/assembly/instances/${i.id}`, { method: 'DELETE' }); S.selInst = null; S.selection = []; renderChips(); await reloadProject(); }
  catch (e) { toast(e.message, true); }
};
// show exactly the instances `want` says: one PATCH each that differs, one reload at the end
async function setVisible(want) {
  xformBusy = true;
  try { await Promise.all(S.project.assembly.instances.filter(i => i.visible !== want(i)).map(i => api(`/api/projects/${S.project.slug}/assembly/instances/${i.id}`, { method: 'PATCH', body: { visible: want(i) } }))); }
  catch (e) { toast(e.message, true); }
  xformBusy = false; await reloadProject();
}
$('#isobtn').onclick = () => S.selInst == null ? toast('Select an instance first', true) : setVisible(i => i.id === S.selInst);
$('#showall').onclick = () => setVisible(() => true);
const getProject = slug => printlist.keep(() => api(`/api/projects/${slug}`));
async function reloadProject() {
  const slug = S.project?.slug; if (!slug) return;
  const p = await getProject(slug);
  if (S.project?.slug === slug) { S.project = p; await renderAsm(); }
}

// ---- printlist (printlist.js): a colour filter over the assembly
const printlist = createPrintlist({ S, api, recs: asmRecs, instOf: id => instOf(id), hit: ev => hitInstance(ev, S.section.on), overlay, hint: HINT,
  toast: (m, err) => toast(m, err), paint: () => paint(), checkBox: () => checkBox,
  enter: () => {
    if (S.measure) setMeasure(false);
    lasso.cancel(); asmMove.setTriad(false);
    S.selection = []; S.focusComment = null; S.highlightCheck = null; selectInst(null, true); renderChips(); renderComments();
  } });

// ---- assembly guides (contract 50): the step player; its chat card is above msgHtml
let guide = null, pendingGuide = null, guideLib = null;
const guideEnv = { THREE, S, recs: asmRecs, controls, camera, instOf: id => instOf(id), paint: () => paint(),
  enter: () => {
    printlist.off(); if (S.measure) setMeasure(false); lasso.cancel(); asmMove.setTriad(false); asmMenu.close();
    S.selection = []; S.hover = null; S.focusComment = null; S.highlightCheck = null; selectInst(null, true); renderChips(); renderComments();
  },
  leave: saved => {
    S.selection = saved.selection.filter(s => !s.inst || instOf(s.inst));
    selectInst(instOf(saved.selInst) ? saved.selInst : null, true); placeAll(); renderChips(); paint(); renderComments();
  } };
function dropGuideCard(gid) { $$(`#msgs .gcard[data-guide="${gid}"]`).forEach(el => el.remove()); }
async function showGuide(id) {
  if (!S.project) return;
  const slug = S.project.slug;
  if (S.view !== 'asm') { pendingGuide = { slug, id }; navigate(`#/${slug}/assembly`); return; }
  try {
    const [data, lib] = await Promise.all([api(`/api/projects/${slug}/guides/${id}`), guideLib ||= import('./guide.js')]);
    if (S.project?.slug !== slug || S.view !== 'asm') return;
    guide ||= lib.createGuide(guideEnv);
    guide.open(data, slug);
  } catch (e) {
    guideLib = null;
    if (e.status === 404 || /no guide/.test(e.message)) { guide?.id === id && guide.close(true); dropGuideCard(id); toast('This guide was deleted', true); }
    else toast(e.message, true);
  }
}
// the server changed or deleted a guide (live.js)
async function guideEvent(d) {
  if (d.deleted) { if (guide?.id === d.id) guide.close(true); dropGuideCard(d.id); return; }
  const slug = S.project?.slug; if (!slug) return;
  const g = (await api(`/api/projects/${slug}/guides`)).find(x => x.id === d.id);
  if (!g || S.project?.slug !== slug) return;
  $$(`#msgs .gcard[data-guide="${d.id}"]`).forEach(el => { el.querySelector('.mt').textContent = g.title; el.querySelector('.gsteps').textContent = `${g.steps} step${g.steps === 1 ? '' : 's'}`; });
  if (guide?.id === d.id) showGuide(d.id);
}
const guideMenu = document.createElement('div');
guideMenu.className = 'ctxmenu gmenu'; guideMenu.hidden = true; guideMenu.innerHTML = '<button type="button">Delete</button>';
document.body.appendChild(guideMenu);
addEventListener('pointerdown', e => { if (!guideMenu.contains(e.target)) guideMenu.hidden = true; }, true);
guideMenu.onclick = async () => {
  guideMenu.hidden = true;
  const id = +guideMenu.dataset.id, slug = S.project?.slug;
  try { await api(`/api/projects/${slug}/guides/${id}`, { method: 'DELETE' }); if (guide?.id === id) guide.close(true); dropGuideCard(id); }
  catch (e) { toast(e.message, true); }
};
$('#msgs').addEventListener('click', e => {
  const card = e.target.closest('.gcard'); if (!card) return;
  const id = +card.dataset.guide;
  if (e.target.closest('.gshow')) showGuide(id);
  else if (e.target.closest('.gmore')) {
    const r = e.target.closest('.gmore').getBoundingClientRect();
    guideMenu.dataset.id = id; guideMenu.hidden = false;
    guideMenu.style.left = Math.max(4, r.right - guideMenu.offsetWidth) + 'px'; guideMenu.style.top = r.bottom + 4 + 'px';
  }
});
// ---- export
const printLink = path => `<a data-print href="/print.html#/${path}">Print</a>`;       // opened by printentry.js
function renderAsmExport() {
  const s = S.project.slug, has = S.project.assembly.instances.some(i => i.version_id);
  $('#asmexport').innerHTML = has ? printLink(s) + ['step', 'stl'].map(k => `<a href="/api/projects/${s}/assembly/export.${k}">${k.toUpperCase()}</a>`).join('') : '<span class="mute">nothing built yet</span>';
}

// ---- interference check
const checkSig = () => JSON.stringify(S.project.assembly.instances.map(i => [i.id, geoKey(i), ...i.at, ...i.rot]));
// One at a time per project (a large assembly takes minutes): what moves meanwhile is checked once more at the end.
let checking = null;      // {slug, done}
function runCheck() {
  const slug = S.project.slug;
  if (S.check && S.checkAt !== checkSig()) { S.checkSel = null; showCheckBox(null); paint(); }      // the marked overlap may be gone
  if (checking?.slug === slug) return checking.done;
  const run = checking = { slug };
  return run.done = checkNow(slug).finally(() => { if (checking === run) checking = null; });
}
async function checkNow(slug) {
  const here = () => S.view === 'asm' && S.project?.slug === slug;
  for (let at = null; here() && at !== checkSig();) {
    at = checkSig();
    let c; try { c = await api(`/api/projects/${slug}/assembly/check`); }
    catch (e) { if (here()) $('#icheck').innerHTML = `<li class="mute">Check failed: ${esc(e.message)}</li>`; return; }
    if (!here()) return;
    S.check = c; S.checkAt = at; S.checkSel = null; showCheckBox(null); renderCheck(); paint();
  }
}
function showCheckBox(bb) {
  if (checkBox) { asmDeco.remove(checkBox); checkBox.geometry.dispose(); checkBox = null; }
  if (!bb) return;
  const sz = bb.max.map((v, k) => Math.max(v - bb.min[k], 0.5));
  checkBox = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(...sz)), new THREE.LineBasicMaterial({ color: 0xdc2626, depthTest: false }));
  checkBox.position.set(...bb.min.map((v, k) => v + sz[k] / 2)); checkBox.renderOrder = 12; asmDeco.add(checkBox);
}
function renderCheck() {
  const c = S.check; if (!c) return;
  const items = [
    ...c.failed.map(f => `<li data-f="${f.instance}"><span class="lvl error"></span><b>${esc(f.name)}</b>: ${esc(f.problem)}</li>`),
    ...c.interferences.map((i, k) => `<li data-k="${k}" title="Click to highlight"><span class="lvl error"></span><b>${esc(i.a_name)}</b> × <b>${esc(i.b_name)}</b>: ${i.volume_mm3 == null ? 'overlap' : '~' + fmt(i.volume_mm3, 1) + ' mm³ overlap'}</li>`),
    ...c.floating.map(f => `<li data-f="${f.instance}"><span class="lvl warn"></span><b>${esc(f.name)}</b> touches no other instance</li>`),
    ...(c.springs || []).map(f => `<li data-f="${f.instance}"><span class="lvl ${['tight', 'loose'].includes(f.status) ? 'warn' : 'error'}"></span><b>${esc(f.name)}</b>: ${esc(f.status)}, ${esc(f.note)}</li>`)];
  $('#icheck').innerHTML = items.length ? items.join('') : '<li><span class="lvl ok"></span>No interference</li>';
  $$('#icheck li[data-k]').forEach(li => li.onclick = () => {
    const i = c.interferences[+li.dataset.k]; S.checkSel = { ids: [i.a, i.b] }; showCheckBox(i.bbox); selectInst(i.a); paint();
  });
  $$('#icheck li[data-f]').forEach(li => li.onclick = () => selectInst(+li.dataset.f));
}
$('#runcheck').onclick = runCheck;

// ---- parts list
// categories are folded unless they hold a selected instance, or were opened by hand (until the selection changes)
const gUser = new Map();   // group -> open (true) / folded (false) by hand
let gSig = 'null:', gPoint = null, gQuiet = false;
// the selected instances: S.selInst, plus the rest of the 3D / list selection it is part of
const selInsts = () => S.selInst == null ? [] : S.selection.some(s => s.inst === S.selInst) ? [...new Set(S.selection.map(s => s.inst).filter(Boolean))] : [S.selInst];
const listSig = () => `${S.selInst}:${selInsts().sort()}`;
// scroll the sidebar (never the page) so that a row is visible
function showRow(el) {
  const box = $('#left'), r = el.getBoundingClientRect(), b = box.getBoundingClientRect();
  if (!el.offsetParent || (r.top >= b.top && r.bottom <= b.bottom)) return;
  box.scrollTo({ top: box.scrollTop + r.top - b.top - (b.height - r.height) / 2, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
}
// a click in the list: what was clicked stays under the pointer although categories above it fold (padded until the pointer leaves)
function keepPut(el, sel, fn) {
  const list = $('#partslist'), y = el.getBoundingClientRect().top;
  gQuiet = true; try { fn(); } finally { gQuiet = false; }
  const now = list.querySelector(sel); if (!now) return;
  const off = () => now.getBoundingClientRect().top - y;
  $('#left').scrollTop += off();
  list.style.paddingTop = Math.max(0, (parseFloat(list.style.paddingTop) || 0) - off()) + 'px';
}
$('#left').addEventListener('pointerleave', () => { $('#partslist').style.paddingTop = ''; });
const pOpen = new Map();   // part slug -> user's expand/collapse choice (default: expanded)
function renderPartsList() {
  const p = S.project, insts = p.assembly.instances;
  const row = (x, mine) => {
    const one = mine.length === 1 ? mine[0] : null, multi = mine.length > 1;
    const hasSel = mine.some(i => sel.has(i.id));
    const open = multi && (hasSel || (pOpen.has(x.slug) ? pOpen.get(x.slug) : true));
    const cnt = mine.length ? `${mine.length}× in assembly` : 'not in assembly';
    const head = `<div class="prow${one && sel.has(one.id) ? ' sel' : ''}${one && !one.visible ? ' hid' : ''}${multi ? ' multi' : ''}" data-slug="${esc(x.slug)}"${one ? ` data-id="${one.id}"` : ''} title="${one ? 'Click selects the instance, double-click opens the part' : multi ? 'Click expands or collapses the instances' : 'Not in the assembly yet: use + to add it'}">
      <div class="pth">${x.thumbnail ? `<img src="${esc(x.thumbnail)}" alt="">` : icon('box')}</div>
      <div class="pn" title="${esc(x.name)}">${multi ? `<span class="chev">${icon(open ? 'down' : 'right')}</span>` : ''}<span class="sw" style="background:${hex(colorOf(x))}"></span><span class="pt">${esc(x.name)}</span></div>
      <div class="pm">${x.kind === 'library' ? '<span class="badge library" title="Placed from the component library">library</span>' : ''}${x.status !== 'ok' ? `<span class="badge ${x.status}">${x.status}</span>` : ''}${one && one.status !== 'ok' ? `<span class="badge ${one.status}">${one.status}</span>` : ''}<span>${cnt}</span>${hasTok(x.tokens_total) ? `<span title="${esc(tokTip(x.tokens_total, 'All versions'))}">${kfmt(x.tokens_total.total)} tokens</span>` : ''}</div>
      <div class="pa">${one ? `<span class="eye" data-eye="${one.id}" title="Show / hide">${icon(one.visible ? 'eye' : 'eye-off')}</span>` : ''}${mine.length ? `<button class="ib" data-cmt="${esc(x.slug)}"${one ? ` data-cid="${one.id}"` : ''} title="Comment on this whole part (select it and open the comment box)" aria-label="Comment">${icon('pencil')}</button>` : ''}<button class="ib" data-add="${esc(x.slug)}" title="Add an instance of this part to the assembly" aria-label="Add instance">${icon('plus')}</button><button class="ib" data-open="${esc(x.slug)}" title="Open the part" aria-label="Open">${icon('open')}</button></div></div>`;
    const kids = open ? `<ul class="ilist">${mine.map(i => `<li class="irow${sel.has(i.id) ? ' sel' : ''}${i.visible ? '' : ' hid'}" data-id="${i.id}" title="Click selects, double-click opens the part">
        <span class="eye" data-eye="${i.id}" title="Show / hide">${icon(i.visible ? 'eye' : 'eye-off')}</span><span class="nm">${esc(i.name)}</span>${i.status !== 'ok' ? `<span class="badge ${i.status}">${i.status}</span>` : ''}<button class="ib" data-cmt="${esc(x.slug)}" data-cid="${i.id}" title="Comment on this whole instance" aria-label="Comment">${icon('pencil')}</button></li>`).join('')}</ul>` : '';
    return `<div class="pgroup">${head}${kids}</div>`;
  };
  // groups are set by the agent (clad group / set_part_groups); the UI only shows them
  const UNG = 'Ungrouped';
  localStorage.removeItem(`clad.groups.${p.slug}`);      // the fold state is no longer stored
  const gname = x => (x.group || '').trim() || UNG;
  const byGroup = new Map();
  p.parts.forEach(x => { const g = gname(x); if (!byGroup.has(g)) byGroup.set(g, []); byGroup.get(g).push(x); });
  const names = [...byGroup.keys()].sort((a, b) => a === UNG ? 1 : b === UNG ? -1 : a.localeCompare(b, undefined, { sensitivity: 'base' }));
  const sig = listSig();
  if (sig !== gSig) { gSig = sig; gUser.clear(); if (!gQuiet) $('#partslist').style.paddingTop = ''; }
  const sel = new Set(selInsts()), selG = new Set(p.parts.filter(x => insts.some(i => i.part_id === x.id && sel.has(i.id))).map(gname));
  const grow = g => {
    const parts = byGroup.get(g), ids = parts.flatMap(x => insts.filter(i => i.part_id === x.id));
    const open = gUser.get(g) ?? selG.has(g), allVis = ids.length > 0 && ids.every(i => i.visible);
    return `<div class="ggroup"><div class="grow${ids.length && ids.some(i => S.selection.some(c => c.kind === 'part' && c.inst === i.id)) ? ' sel' : ''}" data-grp="${esc(g)}" title="Unfolds when one of its components is selected. Click to look inside or fold, Ctrl+click selects every instance in the group">
      <span class="chev">${icon(open ? 'down' : 'right')}</span><span class="gn">${esc(g)}</span><span class="gc">${parts.length}</span>
      ${ids.length ? `<span class="eye" data-geye="${esc(g)}" title="Show / hide the whole group">${icon(allVis ? 'eye' : 'eye-off')}</span>` : ''}</div>
      ${open ? `<div class="gbody">${parts.map(x => row(x, insts.filter(i => i.part_id === x.id))).join('')}</div>` : ''}</div>`;
  };
  $('#partslist').innerHTML = p.parts.length ? names.map(grow).join('')
    : '<p class="mute">No parts yet. Drop a STEP file here, or let the Designer build one.</p>';
  const pt = S.selInst != null && $(`#partslist [data-id="${S.selInst}"]`);      // point at the selected instance
  if (pt) {
    pt.classList.add('point');
    if (S.selInst !== gPoint) { pt.classList.add('nudge'); if (!gQuiet) showRow(pt); }
  }
  gPoint = pt ? S.selInst : null;
  const rowSel = r => r.dataset.id ? `[data-id="${r.dataset.id}"]` : `.prow[data-slug="${CSS.escape(r.dataset.slug)}"]`;
  $$('#partslist .grow').forEach(el => {
    const g = el.dataset.grp;
    el.onclick = e => {
      if (e.target.closest('[data-geye]')) return;
      if (e.ctrlKey || e.metaKey) {                    // select every instance of every part in the group
        const ids = p.parts.filter(x => gname(x) === g).flatMap(x => insts.filter(i => i.part_id === x.id).map(i => i.id));
        if (!ids.length) return;
        S.selection = ids.map(id => ({ kind: 'part', inst: id })); S.focusComment = null; S.selInst = ids[0];
        keepPut(el, `[data-grp="${CSS.escape(g)}"]`, () => { gUser.delete(g); setTab('comments'); renderPartsList(); renderXform(); renderChips(); paint(); renderComments(); });
        $('#ctext').focus();
        return;
      }
      gUser.set(g, !el.parentElement.querySelector('.gbody')); renderPartsList();
    };
  });
  $$('#partslist [data-geye]').forEach(el => el.onclick = async e => {
    e.stopPropagation();
    const g = el.dataset.geye, ids = p.parts.filter(x => gname(x) === g).flatMap(x => insts.filter(i => i.part_id === x.id));
    const vis = !ids.every(i => i.visible); xformBusy = true;
    try { await Promise.all(ids.filter(i => i.visible !== vis).map(i => api(`/api/projects/${p.slug}/assembly/instances/${i.id}`, { method: 'PATCH', body: { visible: vis } }))); }
    catch (er) { toast(er.message, true); }
    xformBusy = false; await reloadProject();
  });
  $$('#partslist [data-eye]').forEach(el => el.onclick = e => { e.stopPropagation(); const i = instOf(+el.dataset.eye); patchInst(i.id, { visible: !i.visible }); });
  $$('#partslist [data-id]').forEach(el => {
    const id = +el.dataset.id;
    el.onclick = e => {
      if (e.target.closest('[data-eye],button')) return;
      keepPut(el, rowSel(el), () => {
        if (e.ctrlKey || e.metaKey || e.shiftKey) return toggleInsts([id]);
        S.selection = S.selection.filter(s => s.kind !== 'part' || s.inst === id);      // a plain click: other whole components let go
        selectInst(id); renderChips();
      });
    };
    el.ondblclick = e => { if (!e.target.closest('[data-eye],button') && !(e.ctrlKey || e.metaKey || e.shiftKey)) openInst(id); };
  });
  $$('#partslist .irow, #partslist .prow').forEach(el => {
    const ids = () => el.dataset.id ? [+el.dataset.id] : insts.filter(i => i.part === el.dataset.slug).map(i => i.id);     // several: all of them
    el.onmousedown = e => { if (e.shiftKey) e.preventDefault(); };       // Shift+click is not a text selection
    el.oncontextmenu = e => { e.preventDefault(); keepPut(el, rowSel(el), () => openMenu(e.clientX, e.clientY, ids())); };
  });
  $$('#partslist .prow.multi').forEach(el => el.onclick = e => {
    if (e.target.closest('button')) return;
    if (e.ctrlKey || e.metaKey || e.shiftKey) return keepPut(el, rowSel(el), () => toggleInsts(insts.filter(i => i.part === el.dataset.slug).map(i => i.id)));
    const cur = el.nextElementSibling?.classList.contains('ilist');
    pOpen.set(el.dataset.slug, !cur); renderPartsList();
  });
  $$('#partslist [data-add]').forEach(b => b.onclick = async e => {
    e.stopPropagation();
    try { const i = await api(`/api/projects/${p.slug}/assembly/instances`, { method: 'POST', body: { part: b.dataset.add } }); S.selInst = i.id; await reloadProject(); }
    catch (er) { toast(er.message, true); }
  });
  $$('#partslist [data-cmt]').forEach(b => b.onclick = e => {      // select the whole instance(s) and open the comment composer
    e.stopPropagation();
    const ids = b.dataset.cid ? [+b.dataset.cid] : insts.filter(i => i.part === b.dataset.cmt).map(i => i.id);
    S.selection = ids.map(id => ({ kind: 'part', inst: id })); S.focusComment = null; S.selInst = ids[0];
    const r = b.closest('.irow, .prow');
    keepPut(r, rowSel(r), () => { setTab('comments'); renderPartsList(); renderXform(); renderChips(); paint(); renderComments(); });
    $('#ctext').focus();
  });
  $$('#partslist [data-open]').forEach(b => b.onclick = e => { e.stopPropagation(); navigate(`#/${p.slug}/part/${b.dataset.open}`); });
}
$('#newpart').onclick = async () => {
  const slug = S.project.slug, name = await askText('Name of the new part', '', { ok: 'Create' }); if (!name) return;
  try { await api(`/api/projects/${slug}/parts`, { method: 'POST', body: { name } }); await reloadProject(); }
  catch (e) { toast(e.message, true); }
};
$('#viewport').addEventListener('dblclick', ev => {
  if (S.view !== 'asm' || printlist.on) return;
  const p = pickAsm(ev, 'face'); if (p) openInst(p.inst);
});

// thumbnails for parts nobody has opened yet (rendered once, offscreen)
let tr = null, tscene, tcam;
function plateThumb(part, g) {
  const vid = part.latest.id; if (thumbSent.has(vid)) return; thumbSent.add(vid);
  try {
    if (!tr) {
      tr = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true }); tr.setSize(400, 300, false);
      tscene = new THREE.Scene(); tscene.background = new THREE.Color(dark ? 0x0b0d10 : 0xeef0f3);
      tscene.add(new THREE.HemisphereLight(0xffffff, 0x8a847d, 1.6));
      tcam = new THREE.PerspectiveCamera(35, 4 / 3, 0.1, 100000); tcam.up.set(0, 0, 1);
      const l = new THREE.DirectionalLight(0xffffff, 1.6); l.position.set(1, 2, 3); tcam.add(l); tscene.add(tcam);
    }
    const m = new THREE.Mesh(g.geo, new THREE.MeshStandardMaterial({ color: 0xcfc8bf, roughness: 0.65 }));
    const seg = new THREE.BufferGeometry(); seg.setAttribute('position', new THREE.BufferAttribute(g.edge2.attributes.instanceStart.data.array, 3));
    const l = new THREE.LineSegments(seg, new THREE.LineBasicMaterial({ color: 0x2b303a }));
    tscene.add(m, l); g.geo.computeBoundingBox();
    const c = g.geo.boundingBox.getCenter(new THREE.Vector3()), d = g.geo.boundingBox.getSize(new THREE.Vector3()).length() || 50;
    tcam.position.copy(c).addScaledVector(new THREE.Vector3(1, -1.2, 0.9).normalize(), d * 1.6); tcam.lookAt(c);
    tr.render(tscene, tcam); const data = tr.domElement.toDataURL('image/png');
    tscene.remove(m, l); m.material.dispose(); l.material.dispose(); seg.dispose(); g.geo.dispose();      // nothing stays on the thumbnail renderer
    api(`/api/versions/${vid}/thumbnail`, { method: 'POST', body: { image: data } }).catch(() => {});
  } catch {}
}

// ---------------------------------------------------------------- STEP import and drag & drop
let toastT = 0;
function toast(msg, err) {
  const t = $('#toast'); t.textContent = msg; t.className = err ? '' : 'ok'; t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, err ? 8000 : 4000);
}
function busy(msg) { $('#busy').hidden = !msg; if (msg) $('#busy span').textContent = msg; }
const isStep = f => /\.(step|stp)$/i.test(f.name);
const onHome = () => !S.project || !$('#home').hidden;
// POST with upload progress (fetch has none): onPct(percent, loaded, total, uploadDone)
function xhrPost(url, fd, onPct) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest(); x.open('POST', url);
    x.upload.onprogress = e => { if (e.lengthComputable) onPct?.(Math.min(100, Math.round(e.loaded / e.total * 100)), e.loaded, e.total, false); };
    x.upload.onload = () => onPct?.(100, 0, 0, true);
    x.onload = () => {
      let data = null; try { data = JSON.parse(x.responseText); } catch {}
      if (x.status >= 200 && x.status < 300) resolve(data);
      else reject(Object.assign(new Error(typeof data?.detail === 'string' ? data.detail : (x.statusText || `HTTP ${x.status}`)), { status: x.status }));
    };
    x.onerror = () => reject(new Error('network error')); x.onabort = () => reject(new Error('upload aborted'));
    x.send(fd);
  });
}
const isProjectFile = f => /\.cladproj$/i.test(f.name);
// A .cladproj (contract 44) goes up as the request body and becomes a new project.
async function importProject(file) {
  busy(`Uploading ${file.name}… 0%`);
  try {
    const data = await xhrPost('/api/projects/import', file, (pct, _l, _t, done) => busy(done ? `Importing ${file.name}…` : `Uploading ${file.name}… ${pct}%`));
    toast(`Imported ${data.project.name}`);
    navigate(`#/${data.project.slug}`);
  } catch (e) { toast('Import failed: ' + e.message, true); }
  finally { busy(false); }
}
async function importFiles(files) {
  const project = [...files].find(isProjectFile);
  if (project) return importProject(project);
  const steps = [...files].filter(isStep);
  if (!steps.length) return toast('Only .step and .stp files can be imported', true);
  const home = onHome();
  const what = steps.length === 1 ? steps[0].name : steps.length + ' files';
  busy(`Uploading ${what}… 0%`);
  try {
    const fd = new FormData(); steps.forEach(f => fd.append('file', f));
    const data = await xhrPost(home ? '/api/projects/import' : `/api/projects/${S.project.slug}/import`, fd, (pct, _l, _t, done) => {
      if (!done) return busy(`Uploading ${what}… ${pct}%`);
      // upload finished: on a project page the banner shows the server stages, elsewhere the overlay stays
      if (!home && window.CladLive?.ok) busy(false); else busy(`Importing ${what}… (processing on the server)`);
    });
    toast(`Imported ${data.parts.length} part${data.parts.length === 1 ? '' : 's'}`);
    if (home) navigate(`#/${data.project.slug}`);
    else { S.project = data.project; navigate(`#/${data.project.slug}/assembly`); }
  } catch (e) { toast('Import failed: ' + e.message, true); }
  finally { busy(false); }
}
let dragDepth = 0;
const hasFiles = ev => [...(ev.dataTransfer?.types || [])].includes('Files');
function showDrop(on) {
  $('#dropov').hidden = !on;
  if (on) $('#dropov div').textContent = window.CladLibrary?.active ? 'Drop library file' : onHome() ? 'Drop STEP or project file' : `Drop STEP to add to ${S.project?.name || 'this project'}`;
}
// The page-wide STEP overlay. Elements with their own drop handling (dialogs and their drop boxes, the comment
// composer, the edit tray, the chat box) get no overlay, and the overlay is always removed when a drag ends,
// even when such an element stops the drop event before it reaches the window.
const OWN_DROP = '.dlg, .dropzone, #composer, #edtray, #chatcomp';
const ownsDrop = ev => !!document.querySelector('.dlg') || !!ev.target?.closest?.(OWN_DROP);
let dropTimer = 0;
function endDrag() { dragDepth = 0; clearTimeout(dropTimer); showDrop(false); }
function armDropTimer() { clearTimeout(dropTimer); dropTimer = setTimeout(endDrag, 400); }   // dragover stops: drag left or ended
addEventListener('dragenter', ev => { if (!hasFiles(ev)) return; ev.preventDefault(); dragDepth++; showDrop(!ownsDrop(ev)); armDropTimer(); });
addEventListener('dragover', ev => { if (!hasFiles(ev)) return; ev.preventDefault(); ev.dataTransfer.dropEffect = 'copy'; showDrop(!ownsDrop(ev)); armDropTimer(); });
addEventListener('dragleave', ev => { if (!hasFiles(ev)) return; dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) endDrag(); });
addEventListener('drop', endDrag, true);          // capture phase: runs even if a drop box calls stopPropagation
addEventListener('dragend', endDrag, true);
addEventListener('drop', ev => { if (!hasFiles(ev)) return; ev.preventDefault(); if (document.querySelector('.dlg')) return;
  if (window.CladLibrary?.active) return window.CladLibrary.dropFiles(ev.dataTransfer.files);
  importFiles(ev.dataTransfer.files); });
for (const [btn, inp] of [['#importbtn', '#importfile'], ['#importplate', '#importfile2']]) {
  $(btn).onclick = () => $(inp).click();
  $(inp).onchange = e => { const f = [...e.target.files]; e.target.value = ''; if (f.length) importFiles(f); };
}

addEventListener('hashchange', route);
window.CladApp = { S, C, api, runCheck, addCommentImages, imgError, fileToUrl, thumbsHtml, zoomable, pollProject, pollChat, toast, esc, ago, setWork, xhrPost, busy, showInAssembly, loadComments, focusComment, repaint: () => { paint(); renderComments(); }, setTab, selTexts, clickComment, selOut, describe, guideEvent };   // for live.js (contract 6)
route(); resize(); loop();
window.CLAD = { renderer, paint, pick, S, hl, world, asmRecs, camera, nav: controls, section, asmMove, profile, lasso, shownMeshes, overlay, scene, setView, pickMeasure, instRec, get guide() { return guide; }, showGuide, toScreen: (x, y, z) => { const r = canvas.getBoundingClientRect(); const [px, py] = project([x, y, z], r); return [r.left + px, r.top + py]; } };
