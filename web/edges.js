// Feature edges of an assembly instance: LineSegments2 as before, but drawn from a simplified copy of the edge polylines
// where the difference cannot be seen. Each frame every instance gets the coarsest level whose tolerance is under a
// quarter of a device pixel at the nearest point of its bounding sphere. Picking, selection, hover, comment and section
// visuals work from the mesh data and always have the full edges. Levels are built lazily, in small time slices, once
// per geometry (shared by its instances).
import * as THREE from 'three';
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js';
import { lineMaterial } from './selection.js';

const TOL = [0.01, 0.05, 0.1, 0.25, 1];       // mm, Douglas-Peucker
const PIXELS = 0.25, SLICE_MS = 5;
const built = new WeakMap();                  // shared geometry record g -> one LineSegmentsGeometry per TOL, or null
const queue = [];
const live = new Set();                       // the edge objects of the instances
const stats = { builds: 0, ms: 0, maxSliceMs: 0 };
export const edgeLod = { enabled: true, TOL, stats, pending: () => queue.length };
globalThis.CLAD_EDGES = edgeLod;              // for tests and benchmarks

export function instanceEdges(g, color) {
  const edges = new LineSegments2(g.edge2, lineMaterial(color, 1, { clippingPlanes: [] }));
  edges.raycast = () => {};
  edges.userData.lod = g;
  live.add(edges);
  return edges;
}

// Douglas-Peucker once per polyline: every point gets the largest tolerance at which it is still kept (ends: always).
function significance(p) {
  const n = p.length, sig = new Float64Array(n), todo = [[0, n - 1, Infinity]];
  sig[0] = sig[n - 1] = Infinity;
  while (todo.length) {
    const [a, b, cap] = todo.pop();
    if (b - a < 2) continue;
    const [x, y, z] = p[a], dx = p[b][0] - x, dy = p[b][1] - y, dz = p[b][2] - z, len2 = dx * dx + dy * dy + dz * dz;
    let far = -1, at = a + 1;
    for (let i = a + 1; i < b; i++) {
      const px = p[i][0] - x, py = p[i][1] - y, pz = p[i][2] - z;
      const t = len2 ? Math.max(0, Math.min(1, (px * dx + py * dy + pz * dz) / len2)) : 0;
      const d = (px - t * dx) ** 2 + (py - t * dy) ** 2 + (pz - t * dz) ** 2;
      if (d > far) { far = d; at = i; }
    }
    const d = Math.min(Math.sqrt(far), cap);
    if (d <= TOL[0]) continue;
    sig[at] = d;
    todo.push([a, at, d], [at, b, d]);
  }
  return sig;
}

function* build(g) {
  const out = TOL.map(() => []);
  for (const e of g.mesh.edges) {
    const p = e.points;
    if (p.length < 2) continue;
    const sig = significance(p);
    for (let t = 0; t < TOL.length; t++) {
      let last = 0;
      for (let i = 1; i < p.length; i++) if (sig[i] > TOL[t]) { out[t].push(...p[last], ...p[i]); last = i; }
    }
    yield;
  }
  const levels = [];
  let finer = g.edge2;
  for (const seg of out) {
    if (seg.length / 6 < finer.attributes.instanceStart.count) { finer = new LineSegmentsGeometry(); finer.setPositions(new Float32Array(seg)); }
    levels.push(finer);                       // nothing gained over the finer level: share it
    yield;
  }
  return levels;
}

// the geometry record is dropped: free its levels and forget it
export function disposeEdges(g) {
  const at = queue.findIndex(j => j.g === g); if (at >= 0) queue.splice(at, 1);
  built.get(g)?.forEach(l => l.dispose()); built.delete(g);
  for (const e of live) if (e.userData.lod === g) live.delete(e);
}

// run queued builds for about `ms`
function work(ms) {
  const start = performance.now();
  while (queue.length && performance.now() - start < ms) {
    const job = queue[0], s = job.steps.next();
    if (s.done) { built.set(job.g, s.value); queue.shift(); stats.builds++; globalThis.CLAD_FRAMES?.invalidate(); }
  }
  const took = performance.now() - start;
  stats.ms += took; stats.maxSliceMs = Math.max(stats.maxSliceMs, took);
}
function pump() { work(SLICE_MS); if (queue.length) setTimeout(pump, 0); }

function levelsOf(g) {
  let l = built.get(g);
  if (l === undefined) {
    built.set(g, l = null);
    queue.push({ g, steps: build(g) });
    if (queue.length === 1) setTimeout(pump, 0);
  }
  return l;
}

// scene.onBeforeRender: runs for every render of the scene (the loop and the snapshots), after the matrices are current.
const size = new THREE.Vector2(), c = new THREE.Vector3();
export function chooseEdgeLevels(renderer, scene, camera) {
  const P = camera.projectionMatrix.elements, V = camera.matrixWorldInverse.elements;
  // device pixels per mm at depth 1; the last factor covers the stretch away from the screen centre
  const k = renderer.getDrawingBufferSize(size).y / 2 * P[5] * Math.sqrt(1 + 1 / (P[0] * P[0]) + 1 / (P[5] * P[5]));
  for (const edges of live) {
    const group = edges.parent;
    if (!group?.parent) { live.delete(edges); continue; }       // instance removed
    if (!group.visible) continue;
    const g = edges.userData.lod, sphere = g.edge2.boundingSphere, W = edges.matrixWorld, scale = W.getMaxScaleOnAxis();
    c.copy(sphere.center).applyMatrix4(W);
    const depth = -(V[2] * c.x + V[6] * c.y + V[10] * c.z + V[14]) - sphere.radius * scale;       // nearest point
    const allowed = edgeLod.enabled && depth > 0 && scale > 0 ? PIXELS * depth / (k * scale) : 0;
    let i = TOL.length - 1;
    while (i >= 0 && TOL[i] >= allowed) i--;
    const geometry = (i >= 0 && levelsOf(g)?.[i]) || g.edge2;
    if (edges.geometry !== geometry) edges.geometry = geometry;
  }
}
