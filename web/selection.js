// Selection / hover visuals (face fill + outline, Line2 edges, round vertex dots) and the "Claude is working" rim glow.
import * as THREE from 'three';
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js';
import { LineMaterial } from 'three/addons/lines/LineMaterial.js';
import { setPlanes } from './lean.js';

export const STYLE = {
  sel: { color: 0xf4a27c, fill: 0.26, face: 2.2, edge: 3.4, dot: 12 },
  hover: { color: 0xffb592, fill: 0.2, face: 1.6, edge: 2.4, dot: 10 },
  comment: { color: 0xff6b3d, fill: 0.26, face: 2.2, edge: 3.4, dot: 12 },
  check: { color: 0xdc2626, fill: 0.3, face: 2.2, edge: 3.4, dot: 12 },
};

const lineMats = new Set();
export function lineMaterial(color, width, opts = {}) {
  const m = new LineMaterial({ color, linewidth: width, worldUnits: false, ...opts });
  lineMats.add(m); return m;
}
export function disposeLineMat(m) { lineMats.delete(m); m.dispose(); }
export function setLineResolution(w, h) { for (const m of lineMats) m.resolution.set(w, h); }
export function segGeometry(positions) { const g = new LineSegmentsGeometry(); g.setPositions(positions); return g; }

let dotTex = null;
function dotTexture() {
  if (dotTex) return dotTex;
  const c = document.createElement('canvas'); c.width = c.height = 64; const x = c.getContext('2d');
  x.fillStyle = '#fff'; x.beginPath(); x.arc(32, 32, 30, 0, 7); x.fill();
  dotTex = new THREE.CanvasTexture(c); return dotTex;
}

// measurement / dimension end point: a round dot with the same size on screen (CSS px) at every zoom, drawn over the model.
// No alphaTest: faded (older) measurements lower the opacity. The texture is shared and survives material.dispose().
export function screenDot(p, color, size = 8.5) {
  const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute([0, 0, 0], 3));
  const o = new THREE.Points(g, new THREE.PointsMaterial({ color, size, sizeAttenuation: false, map: dotTexture(), depthTest: false, transparent: true }));
  o.position.set(p[0], p[1], p[2]); o.renderOrder = 11; o.raycast = () => {};
  return o;
}

// boundary segments of one face (edges used by exactly one of its triangles), cached per geometry+face
const boundaryCache = new WeakMap();
export function faceBoundary(geo, mesh, fid) {
  let m = boundaryCache.get(geo); if (!m) boundaryCache.set(geo, m = new Map());
  if (m.has(fid)) return m.get(fid);
  const [start, count] = mesh.faceRanges[fid], idx = geo.index.array, pos = geo.attributes.position.array;
  const cnt = new Map(), key = (a, b) => a < b ? a * 4294967296 + b : b * 4294967296 + a;
  // positions can be duplicated per vertex; weld by coordinates so the shared edges cancel
  const weld = new Map(), wid = v => { const k = `${pos[v * 3].toFixed(4)},${pos[v * 3 + 1].toFixed(4)},${pos[v * 3 + 2].toFixed(4)}`; let i = weld.get(k); if (i == null) weld.set(k, i = weld.size); return i; };
  const tris = [];
  for (let t = start; t < start + count; t++) {
    const v = [idx[t * 3], idx[t * 3 + 1], idx[t * 3 + 2]], w = v.map(wid);
    for (let k = 0; k < 3; k++) { const a = w[k], b = w[(k + 1) % 3], kk = key(a, b); const e = cnt.get(kk); if (e) e.n++; else cnt.set(kk, { n: 1, a: v[k], b: v[(k + 1) % 3] }); }
  }
  const out = [];
  for (const e of cnt.values()) if (e.n === 1) out.push(pos[e.a * 3], pos[e.a * 3 + 1], pos[e.a * 3 + 2], pos[e.b * 3], pos[e.b * 3 + 1], pos[e.b * 3 + 2]);
  const res = new Float32Array(out); m.set(fid, res); return res;
}
function faceGeometry(geo, mesh, fid) {
  const [start, count] = mesh.faceRanges[fid], idx = geo.index.array, pos = geo.attributes.position.array;
  const p = new Float32Array(count * 9);
  for (let t = 0; t < count; t++) for (let k = 0; k < 3; k++) { const v = idx[(start + t) * 3 + k]; p.set(pos.subarray(v * 3, v * 3 + 3), t * 9 + k * 3); }
  const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(p, 3)); return g;
}

// A see-through double sided material is drawn in two passes by default, and three.js raises its version on every draw:
// ondemand.js then sees a change each time and redraws without end while something is selected. One colour without depth
// writes looks the same in one pass (forceSinglePass on the fills).

// The overlay is built anew on every hover change, but its materials are kept: disposing the last material of a kind also
// frees its shader program, and the next hover would compile it again. One per kind, colour and size, so only a handful.
const kept = new Map();
function keptMaterial(key, planes, make) {
  let m = kept.get(key);
  if (!m) kept.set(key, m = make());
  setPlanes(m, planes);
  return m;
}

// all feature edges of a mesh as line segments, kept while the mesh is: hovering repaints every selected whole part
const outlines = new WeakMap();
function outline(mesh) {
  let a = outlines.get(mesh);
  if (!a) {
    const out = [];
    for (const e of mesh.edges || []) for (let i = 0; i < e.points.length - 1; i++) out.push(...e.points[i], ...e.points[i + 1]);
    outlines.set(mesh, a = new Float32Array(out));
  }
  return a;
}

// Draws into `group`. Each target: { geo, mesh, parent? }; `parent` = the instance's own group: what is drawn hangs in it and so
// moves along with the instance (drag, triad, mates, a guide) without a repaint.
export class Overlay {
  constructor(group, planes) { this.group = group; this.planes = planes; this.items = []; }
  clear() {
    for (const o of this.items) { o.parent?.remove(o); if (o.userData.ownGeo) o.geometry.dispose(); }
    this.items = []; this.group.clear();
  }
  place(obj, parent) { (parent || this.group).add(obj); this.items.push(obj); return obj; }
  lines(arr, style, width, parent, order = 6) {
    if (!arr.length) return;
    const mat = keptMaterial(`line:${style.color}:${width}`, this.planes(), () => lineMaterial(style.color, width, { transparent: true }));
    const o = new LineSegments2(segGeometry(arr), mat);
    o.userData = { ownGeo: true }; o.renderOrder = order; o.raycast = () => {};
    this.place(o, parent);
  }
  fill(color, opacity) {
    return keptMaterial(`fill:${color}:${opacity}`, this.planes(), () => new THREE.MeshBasicMaterial({ color, transparent: true, opacity,
      depthWrite: false, side: THREE.DoubleSide, forceSinglePass: true, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 }));
  }
  face(t, fid, style, parent) {
    if (!t.mesh.faceRanges[fid]) return;
    const f = new THREE.Mesh(faceGeometry(t.geo, t.mesh, fid), this.fill(style.color, style.fill));
    f.userData = { ownGeo: true }; f.renderOrder = 4; f.raycast = () => {};
    this.place(f, parent);
    this.lines(faceBoundary(t.geo, t.mesh, fid), style, style.face, parent);
  }
  // a whole part / instance: tinted fill over the whole mesh + all its feature edges as outline
  part(t, style, parent) {
    if (!t.geo) return;
    const f = new THREE.Mesh(t.geo, this.fill(style.color, style.fill * 0.8));
    f.renderOrder = 4; f.raycast = () => {};
    this.place(f, parent);
    this.lines(outline(t.mesh), style, style.face, parent, 7);
  }
  edge(t, id, style, parent) {
    const e = t.mesh.edges[id]; if (!e) return;
    const a = []; for (let i = 0; i < e.points.length - 1; i++) a.push(...e.points[i], ...e.points[i + 1]);
    this.lines(new Float32Array(a), style, style.edge, parent, 7);
  }
  dot(p, style, parent) {
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(p, 3));
    const o = new THREE.Points(g, keptMaterial(`dot:${style.color}:${style.dot}`, this.planes(), () => new THREE.PointsMaterial({ color: style.color, size: style.dot,
      sizeAttenuation: false, map: dotTexture(), alphaTest: 0.5, transparent: true })));
    o.userData = { ownGeo: true }; o.renderOrder = 8; o.raycast = () => {};
    this.place(o, parent);
  }
  // s: a selection-like object {kind,id,point,local}; t: target for its mesh; parent: see above
  draw(s, t, style, parent) {
    if (!t) return;
    if (s.kind === 'part') this.part(t, style, parent);
    else if (s.kind === 'face') this.face(t, s.id, style, parent);
    else if (s.kind === 'point') { this.face(t, s.id, { ...style, fill: style.fill * 0.5 }, parent); const p = s.local || s.point; if (p) this.dot(p, style, parent); }
    else if (s.kind === 'edge') this.edge(t, s.id, style, parent);
    else if (s.kind === 'vertex') { const p = t.mesh.vertices[s.id]?.pos || s.local; if (p) this.dot(p, style, parent); }
  }
}

// ---------------------------------------------------------------- working glow: fresnel rim light (no postprocessing)
export const glowUniforms = { uK: { value: 0.8 }, uColor: { value: new THREE.Color(0xf4a27c) } };
export function glowMaterial(planes) {
  const m = new THREE.ShaderMaterial({
    uniforms: glowUniforms, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, clipping: true,
    polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1, clippingPlanes: planes,
    vertexShader: `#include <common>
      #include <clipping_planes_pars_vertex>
      varying vec3 vN; varying vec3 vV;
      void main(){ vec4 mvPosition = modelViewMatrix * vec4(position,1.0); vN = normalize(normalMatrix * normal); vV = -mvPosition.xyz;
        gl_Position = projectionMatrix * mvPosition;
        #include <clipping_planes_vertex>
      }`,
    fragmentShader: `#include <common>
      #include <clipping_planes_pars_fragment>
      uniform float uK; uniform vec3 uColor; varying vec3 vN; varying vec3 vV;
      void main(){
        #include <clipping_planes_fragment>
        float f = 1.0 - abs(dot(normalize(vN), normalize(vV)));
        float rim = pow(f, 1.4);
        float a = (0.10 + 1.0 * rim) * uK * 0.6;
        gl_FragColor = vec4(uColor * a, a);
      }`,
  });
  return m;
}
export function glowTick(reduced) {
  glowUniforms.uK.value = reduced ? 0.8 : 0.55 + 0.45 * (0.5 + 0.5 * Math.sin(performance.now() / 1000 * (2 * Math.PI / 1.6)));
}
