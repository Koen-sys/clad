// The motion of a clip, for the render window's preview: the same path, easing and order as server/render/clip.py (the
// poses of "moving parts" come from the server's solver). Change them together (tests/test_render_web_constants.py).
import * as THREE from 'three';

export const HOLD = 0.08, CUT_LEFT = 0.04, CLIP_EXPLODE = 0.6, CLIP_FPS = 16, SPIN_SIGN = 1;      // +1: anticlockwise seen from above

// 0 -> 1 -> 0 over u = 0..1 with pauses at both ends (clip.pingpong)
export function pingpong(u) {
  u = Math.min(u, 1 - u);
  const x = Math.min(Math.max((u - HOLD) / (0.5 - 2 * HOLD), 0), 1);
  return x * x * x * (x * (6 * x - 15) + 10);
}

// (unit normal, d) with what is kept satisfying n.p <= d (store.cut_plane)
export function cutPlane(cut, lo, hi) {
  const k = 'xyz'.indexOf(cut.axis), at = cut.at ?? (lo[k] + hi[k]) / 2, s = cut.flip ? -1 : 1;
  return { n: [0, 1, 2].map(j => j === k ? s : 0), d: s * at };
}

// the plane of frame u = k / N of a cut clip, from nothing cut to CUT_LEFT left (clip._cut)
export function cutSweep(cut, points, lo, hi) {
  const { n, d: at } = cutPlane(cut, lo, hi);
  let min = Infinity, max = -Infinity;
  for (const p of points) for (let i = 0; i < p.length; i += 3) {
    const v = p[i] * n[0] + p[i + 1] * n[1] + p[i + 2] * n[2];
    if (v < min) min = v;
    if (v > max) max = v;
  }
  const start = max + 0.5;
  let end = min + CUT_LEFT * (max - min);
  if (cut.at != null && at > min && at < max) end = at;
  return u => ({ n, d: start + (end - start) * pingpong(u) });
}

// turn by a about the vertical axis through c (clip._spin), as a 4x4 row by row
export function spinMatrix(a, c) {
  const cos = Math.cos(a), sin = Math.sin(a) * SPIN_SIGN;
  return [cos, -sin, 0, c[0] - cos * c[0] + sin * c[1], sin, cos, 0, c[1] - sin * c[0] - cos * c[1], 0, 0, 1, 0, 0, 0, 0, 1];
}

export function multiply(a, b) {          // 4x4 row by row
  const out = new Array(16);
  for (let r = 0; r < 4; r++) for (let c = 0; c < 4; c++) out[4 * r + c] = a[4 * r] * b[c] + a[4 * r + 1] * b[4 + c] + a[4 * r + 2] * b[8 + c] + a[4 * r + 3] * b[12 + c];
  return out;
}

export function transform(p, m) {         // points by a 4x4 row by row
  const out = new Float64Array(p.length);
  for (let i = 0; i < p.length; i += 3) for (let r = 0; r < 3; r++) out[i + r] = m[4 * r] * p[i] + m[4 * r + 1] * p[i + 1] + m[4 * r + 2] * p[i + 2] + m[4 * r + 3];
  return out;
}

// The few vertices that can touch the frame: the furthest one in each of 98 directions (the server takes the convex hull).
// Framing a clip has to look at every frame at once, which all vertices would make slow.
const DIRS = [];
for (let i = -2; i <= 2; i++) for (let j = -2; j <= 2; j++) for (let k = -2; k <= 2; k++) {
  if (Math.max(Math.abs(i), Math.abs(j), Math.abs(k)) < 2) continue;
  const l = Math.hypot(i, j, k); DIRS.push(i / l, j / l, k / l);
}
const hulls = new WeakMap();
export function supportPoints(geometry) {
  let out = hulls.get(geometry);
  if (out) return out;
  const p = geometry.attributes.position.array, n = DIRS.length / 3, best = new Float64Array(n).fill(-Infinity), at = new Int32Array(n);
  for (let i = 0; i < p.length; i += 3) {
    const x = p[i], y = p[i + 1], z = p[i + 2];
    for (let k = 0; k < n; k++) {
      const v = x * DIRS[3 * k] + y * DIRS[3 * k + 1] + z * DIRS[3 * k + 2];
      if (v > best[k]) { best[k] = v; at[k] = i; }
    }
  }
  const ids = [...new Set(at)];
  out = new Float64Array(ids.length * 3);
  ids.forEach((i, k) => out.set(p.subarray(i, i + 3), 3 * k));
  hulls.set(geometry, out);
  return out;
}

export function boundsOf(shapes) {        // [{p, m}] -> Box3 of all of them
  const box = new THREE.Box3(), v = new THREE.Vector3();
  for (const { p, m } of shapes) for (let i = 0; i < p.length; i += 3) {
    const x = p[i], y = p[i + 1], z = p[i + 2];
    box.expandByPoint(v.set(m[0] * x + m[1] * y + m[2] * z + m[3], m[4] * x + m[5] * y + m[6] * z + m[7], m[8] * x + m[9] * y + m[10] * z + m[11]));
  }
  return box;
}

/* The plan of a clip over the preview's items [{iid, M: 16 numbers, p: all vertices, hull, box: {lo, hi}}].
   -> {frame(k) -> {M: [per item], cut: {n, d} | null}, shapes: [{p, m}] everything that is ever seen (for the framing),
       floor: height of the floor or null (= the lowest point)} */
export function clipPlan(type, N, items, o) {
  const still = it => ({ p: it.hull, m: it.M });
  if (type === 'spin') {
    const b = boundsOf(items.map(still)), c = [(b.min.x + b.max.x) / 2, (b.min.y + b.max.y) / 2];
    const turned = k => { const R = spinMatrix(2 * Math.PI * k / N, c); return items.map(it => multiply(R, it.M)); };
    const shapes = [];
    for (let k = 0; k < N; k++) turned(k).forEach((m, i) => shapes.push({ p: items[i].hull, m }));
    return { N, frame: k => ({ M: turned(k), cut: null }), shapes, floor: null };
  }
  if (type === 'explode') {
    const cen = items.map(it => [0, 1, 2].map(k => (it.box.lo[k] + it.box.hi[k]) / 2));
    const common = [0, 1, 2].map(k => (Math.min(...cen.map(c => c[k])) + Math.max(...cen.map(c => c[k]))) / 2);
    const off = cen.map(c => c.map((v, k) => (v - common[k]) * o.explode * o.explodeK));
    const floor = Math.min(...items.map(it => it.box.lo[2]));
    const at = f => {
      const lift = floor - Math.min(...items.map((it, i) => it.box.lo[2] + f * off[i][2]));     // the lowest part stays on the floor
      return items.map((it, i) => { const m = [...it.M]; m[3] += f * off[i][0]; m[7] += f * off[i][1]; m[11] += f * off[i][2] + lift; return m; });
    };
    const shapes = [0, 1].flatMap(f => at(f).map((m, i) => ({ p: items[i].hull, m })));
    return { N, frame: k => ({ M: at(pingpong(k / N)), cut: null }), shapes, floor };
  }
  if (type === 'cut') {
    const shapes = items.map(still), b = boundsOf(shapes);
    const plane = cutSweep(o.cut, shapes.map(s => transform(s.p, s.m)), b.min.toArray(), b.max.toArray());
    return { N, frame: k => ({ M: items.map(it => it.M), cut: plane(k / N) }), shapes, floor: null };
  }
  // motion: {order, poses: [{instance id: 16 numbers}]} of the server
  const pose = j => items.map(it => o.motion.poses[j][it.iid] || it.M);
  const seen = new Set(), shapes = [];
  o.motion.poses.forEach((_, j) => pose(j).forEach((m, i) => {
    const key = i + ':' + m.map(v => Math.round(v * 1000)).join();
    if (!seen.has(key)) { seen.add(key); shapes.push({ p: items[i].hull, m }); }
  }));
  return { N, frame: k => ({ M: pose(o.motion.order[k]), cut: null }), shapes, floor: null };
}
