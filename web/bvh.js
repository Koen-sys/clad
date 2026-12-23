// Bounding volume hierarchy for picking. accelerate(mesh) replaces only the triangle loop of THREE.Mesh.raycast: the
// hierarchy selects candidate triangles and three.js's own loop tests exactly those (through drawRange), in index order.
// So the hits, their order, ties, face sides, near/far and bounding tests are those of three.js. The tree is built in
// small time slices after the first ray that needs it (until then three.js tests every triangle) and is shared by all
// geometries with the same index and position attributes. No imports: it also runs under node.
const LEAF = 8, SLICE_MS = 6;
const trees = new WeakMap();        // index attribute -> [{ position, tree | null }]
const queue = [];

function entryOf(geometry) {
  const { index } = geometry, position = geometry.attributes.position;
  let list = trees.get(index); if (!list) trees.set(index, list = []);
  let e = list.find(x => x.position === position && x.version === position.version);
  if (!e) list.push(e = { position, version: position.version, tree: null, steps: null, index });
  return e;
}

function* build(index, position) {
  const n = Math.floor(index.count / 3), box = new Float64Array(n * 6), mid = new Float64Array(n * 3), order = new Uint32Array(n);
  const flat = [];              // slivers with no area: tested by every ray (see candidates)
  const p = [0, 0, 0, 0, 0, 0, 0, 0, 0];
  for (let t = 0; t < n; t++) {
    order[t] = t;
    const a = index.getX(t * 3), b = index.getX(t * 3 + 1), c = index.getX(t * 3 + 2);
    for (let k = 0; k < 3; k++) {
      const x = position.getComponent(a, k), y = position.getComponent(b, k), z = position.getComponent(c, k);
      const lo = Math.min(x, y, z), hi = Math.max(x, y, z);
      p[k] = x; p[3 + k] = y - x; p[6 + k] = z - x;
      box[t * 6 + k] = lo; box[t * 6 + 3 + k] = hi; mid[t * 3 + k] = (lo + hi) / 2;
    }
    // three.js's watertight test can report a hit on a zero-area triangle far from the triangle itself (rounding noise in
    // the edge functions), so those cannot be pruned by their box
    const [, , , ux, uy, uz, vx, vy, vz] = p;
    const cx = uy * vz - uz * vy, cy = uz * vx - ux * vz, cz = ux * vy - uy * vx, l = (ux * ux + uy * uy + uz * uz) * (vx * vx + vy * vy + vz * vz);
    if (l > 0 && cx * cx + cy * cy + cz * cz <= 1e-10 * l) flat.push(t);
    if ((t & 1023) === 1023) yield;
  }
  const nodes = [];                 // { b: [6], start, count, l, r }
  const make = (start, count) => { const node = { b: [0, 0, 0, 0, 0, 0], start, count, l: null, r: null }; nodes.push(node); return node; };
  const root = make(0, n), todo = [root];
  while (todo.length) {
    const node = todo.pop(), { b, start, count } = node, end = start + count;
    let x0 = Infinity, y0 = Infinity, z0 = Infinity, x1 = -Infinity, y1 = -Infinity, z1 = -Infinity;
    const c0 = [Infinity, Infinity, Infinity], c1 = [-Infinity, -Infinity, -Infinity];
    for (let i = start; i < end; i++) {
      const t = order[i], o = t * 6;
      if (box[o] < x0) x0 = box[o]; if (box[o + 1] < y0) y0 = box[o + 1]; if (box[o + 2] < z0) z0 = box[o + 2];
      if (box[o + 3] > x1) x1 = box[o + 3]; if (box[o + 4] > y1) y1 = box[o + 4]; if (box[o + 5] > z1) z1 = box[o + 5];
      for (let k = 0; k < 3; k++) { const m = mid[t * 3 + k]; if (m < c0[k]) c0[k] = m; if (m > c1[k]) c1[k] = m; }
    }
    // padded, so that rounding in the slab test never loses a hit on the surface of a box
    const pad = 1e-6 * Math.max(x1 - x0, y1 - y0, z1 - z0, Math.abs(x0), Math.abs(y0), Math.abs(z0), Math.abs(x1), Math.abs(y1), Math.abs(z1)) + 1e-9;
    b[0] = x0 - pad; b[1] = y0 - pad; b[2] = z0 - pad; b[3] = x1 + pad; b[4] = y1 + pad; b[5] = z1 + pad;
    if (count <= LEAF) continue;
    let axis = 0; for (let k = 1; k < 3; k++) if (c1[k] - c0[k] > c1[axis] - c0[axis]) axis = k;
    const cut = (c0[axis] + c1[axis]) / 2;
    let i = start, j = end - 1;
    while (i <= j) { if (mid[order[i] * 3 + axis] < cut) i++; else { const t = order[i]; order[i] = order[j]; order[j--] = t; } }
    if (i === start || i === end) i = start + (count >> 1);      // all centres together: halve
    node.l = make(start, i - start); node.r = make(i, end - i);
    todo.push(node.l, node.r);
    yield;
  }
  return { root, order, flat };
}

// run queued builds for about `ms`
function work(ms) {
  const until = performance.now() + ms;
  while (queue.length) {
    const e = queue[0];
    for (;;) {
      const s = e.steps.next();
      if (s.done) { e.tree = s.value; e.steps = null; queue.shift(); break; }
      if (performance.now() >= until) return false;
    }
  }
  return true;
}
const pump = () => { if (!work(SLICE_MS)) setTimeout(pump, 0); };
function request(e) {
  if (e.tree || e.steps) return;
  e.steps = build(e.index, e.position); queue.push(e);
  if (queue.length === 1) setTimeout(pump, 0);
}
export const treeOf = geometry => entryOf(geometry).tree;
export const bvhPending = () => queue.length;
export function buildNow(geometry) { request(entryOf(geometry)); work(Infinity); }

// triangle numbers, ascending, whose leaf box the ray (local coordinates) passes through
export function candidates(tree, ray) {
  const o = ray.origin, d = ray.direction, out = [], todo = [tree.root];
  const ix = 1 / d.x, iy = 1 / d.y, iz = 1 / d.z;
  while (todo.length) {
    const node = todo.pop(), b = node.b;
    let near = 0, far = Infinity;
    if (d.x === 0) { if (o.x < b[0] || o.x > b[3]) continue; }
    else { const s = (b[0] - o.x) * ix, t = (b[3] - o.x) * ix; near = Math.max(near, Math.min(s, t)); far = Math.min(far, Math.max(s, t)); }
    if (d.y === 0) { if (o.y < b[1] || o.y > b[4]) continue; }
    else { const s = (b[1] - o.y) * iy, t = (b[4] - o.y) * iy; near = Math.max(near, Math.min(s, t)); far = Math.min(far, Math.max(s, t)); }
    if (d.z === 0) { if (o.z < b[2] || o.z > b[5]) continue; }
    else { const s = (b[2] - o.z) * iz, t = (b[5] - o.z) * iz; near = Math.max(near, Math.min(s, t)); far = Math.min(far, Math.max(s, t)); }
    if (near > far) continue;
    if (node.l) todo.push(node.l, node.r);
    else for (let i = node.start; i < node.start + node.count; i++) out.push(tree.order[i]);
  }
  out.sort((a, b) => a - b);
  if (!tree.flat.length) return out;
  return [...new Set(out.concat(tree.flat))].sort((a, b) => a - b);
}

export function accelerate(mesh) {
  const all = Object.getPrototypeOf(mesh)._computeIntersections;
  mesh._computeIntersections = function (raycaster, intersects, localRay) {
    const g = this.geometry, range = g.drawRange;
    // only the plain case is taken over; anything else goes to three.js unchanged
    if (!g.index || Array.isArray(this.material) || g.morphAttributes.position || range.start !== 0 || range.count !== Infinity) return all.call(this, raycaster, intersects, localRay);
    const e = entryOf(g);
    if (!e.tree) { request(e); return all.call(this, raycaster, intersects, localRay); }
    const tris = candidates(e.tree, localRay);
    try {
      for (let i = 0; i < tris.length;) {
        let j = i + 1; while (j < tris.length && tris[j] === tris[j - 1] + 1) j++;
        range.start = tris[i] * 3; range.count = (j - i) * 3;
        all.call(this, raycaster, intersects, localRay);
        i = j;
      }
    } finally { range.start = 0; range.count = Infinity; }
  };
  return mesh;
}
