// Section profile (contract 16): cut the displayed meshes with the section plane, chain the cut into closed loops in plane
// coordinates, draw them (3D outline + sidebar panel) and measure wall thickness. The geometry functions at the top are pure
// (no DOM, no three.js) and tested with node: tests/section_lasso.test.mjs. The drawing code gets three.js injected.
//
// Thickness definition: take the nearest boundary point q of the body, go from q along the inward normal through the
// material to the first opposite boundary; the thickness is that chord. Holes are boundaries. Every body (instance) is
// measured on its own.

// ---------------------------------------------------------------- pure geometry
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const norm = a => { const l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
const AXES = ['X', 'Y', 'Z'];

// In-plane axes for a plane normal. The dominant component of n picks the world axes shown as horizontal / vertical
// (Z: X,Y; X: Y,Z; Y: X,Z), so the drawing keeps its orientation when the plane is flipped or tilted a little.
export function planeBasis(normal) {
  const n = norm(normal), ab = n.map(Math.abs), i = ab.indexOf(Math.max(...ab));
  const [h, k] = i === 2 ? [0, 1] : i === 0 ? [1, 2] : [0, 2];
  const e = j => [0, 1, 2].map(c => c === j ? 1 : 0);
  const reject = (a, b) => { const d = dot(a, b); return [a[0] - d * b[0], a[1] - d * b[1], a[2] - d * b[2]]; };
  const u = norm(reject(e(h), n));
  let v = norm(cross(n, u)); if (v[k] < 0) v = [-v[0], -v[1], -v[2]];
  return { n, u, v, axes: [AXES[h], AXES[k]], aligned: ab[i] > 1 - 1e-6 };
}

// vertex ids after merging vertices with identical coordinates (faces are tessellated separately)
export function weldIds(positions) {
  const n = positions.length / 3, ids = new Int32Array(n), map = new Map(), first = [];
  for (let i = 0; i < n; i++) {
    const k = `${Math.round(positions[i * 3] * 1e4)},${Math.round(positions[i * 3 + 1] * 1e4)},${Math.round(positions[i * 3 + 2] * 1e4)}`;
    let id = map.get(k); if (id === undefined) { map.set(k, id = first.length); first.push(i); }
    ids[i] = id;
  }
  return { ids, first };
}

// Cut one triangle mesh. matrix: null or 16 numbers, column major (three.js Matrix4.elements). w: the plane is dot(n, p) = w.
// A vertex on the plane counts as above it, which gives the limit of the cut from the kept side (below): a plane lying exactly
// on the top face still shows the outline, one on the bottom face (nothing kept) shows nothing, coplanar triangles give none.
export function sliceMesh(positions, indices, matrix, basis, w, weld = weldIds(positions)) {
  const { ids, first } = weld, nv = first.length, d = new Float64Array(nv), P = new Float64Array(nv * 3), m = matrix;
  for (let i = 0; i < nv; i++) {
    const s = first[i] * 3; let x = positions[s], y = positions[s + 1], z = positions[s + 2];
    if (m) [x, y, z] = [m[0] * x + m[4] * y + m[8] * z + m[12], m[1] * x + m[5] * y + m[9] * z + m[13], m[2] * x + m[6] * y + m[10] * z + m[14]];
    P[i * 3] = x; P[i * 3 + 1] = y; P[i * 3 + 2] = z;
    d[i] = basis.n[0] * x + basis.n[1] * y + basis.n[2] * z - w;
  }
  const { u, v } = basis, pts = new Map();           // cut point per mesh edge
  const point = (a, b) => {
    const key = a < b ? a * nv + b : b * nv + a;
    if (!pts.has(key)) {
      const lo = Math.min(a, b), hi = Math.max(a, b), t = Math.max(0, Math.min(1, d[lo] / (d[lo] - d[hi])));
      const x = P[lo * 3] + t * (P[hi * 3] - P[lo * 3]), y = P[lo * 3 + 1] + t * (P[hi * 3 + 1] - P[lo * 3 + 1]), z = P[lo * 3 + 2] + t * (P[hi * 3 + 2] - P[lo * 3 + 2]);
      pts.set(key, [x * u[0] + y * u[1] + z * u[2], x * v[0] + y * v[1] + z * v[2]]);
    }
    return key;
  };
  const EPS = -1e-4, segs = [];
  for (let t = 0; t + 2 < indices.length; t += 3) {
    const a = ids[indices[t]], b = ids[indices[t + 1]], c = ids[indices[t + 2]];
    if (a === undefined || b === undefined || c === undefined) continue;
    const sa = d[a] > EPS, sb = d[b] > EPS, sc = d[c] > EPS;
    if (sa === sb && sb === sc) continue;
    const ends = [];
    if (sa !== sb) ends.push(point(a, b));
    if (sb !== sc) ends.push(point(b, c));
    if (sc !== sa) ends.push(point(c, a));
    if (ends.length === 2 && ends[0] !== ends[1]) segs.push(ends);
  }
  return buildBody(chain(segs, pts));
}

// chain segments (pairs of point keys) into polylines; open or broken meshes give open polylines
export function chain(segs, pts) {
  const at = new Map();
  segs.forEach((s, i) => { for (const k of s) { let l = at.get(k); if (!l) at.set(k, l = []); l.push(i); } });
  const used = new Uint8Array(segs.length), loops = [], open = [];
  const next = k => { const l = at.get(k); while (l.length) { const i = l.pop(); if (!used[i]) return i; } return -1; };
  const walk = start => {
    for (;;) {
      let i = next(start); if (i < 0) return;
      let path = [start]; const pos = new Map([[start, 0]]);
      let cur = start;
      while (i >= 0) {
        used[i] = 1; cur = segs[i][0] === cur ? segs[i][1] : segs[i][0];
        const j = pos.get(cur);
        if (j !== undefined) {                        // closed: cut the loop out of the path
          loops.push(path.slice(j));
          for (let k = j + 1; k < path.length; k++) pos.delete(path[k]);
          path.length = j + 1;
        } else { pos.set(cur, path.length); path.push(cur); }
        i = next(cur);
      }
      if (path.length > 1) open.push(path);
    }
  };
  for (const [k, l] of at) if (l.length % 2) walk(k);
  for (const k of at.keys()) walk(k);
  const coords = path => {                            // points, without repeats (zero length pieces at on-plane vertices)
    const out = [];
    for (const k of path) { const p = pts.get(k), q = out[out.length - 1]; if (!q || Math.abs(p[0] - q[0]) > 1e-6 || Math.abs(p[1] - q[1]) > 1e-6) out.push(p); }
    return out;
  };
  const closed = [], rest = [];
  for (const l of loops) { const c = coords(l); if (c.length > 1 && Math.hypot(c[0][0] - c.at(-1)[0], c[0][1] - c.at(-1)[1]) <= 1e-6) c.pop(); if (c.length > 2) closed.push(c); }
  for (const l of open) {
    const c = coords(l); if (c.length < 2) continue;
    if (c.length > 3 && Math.hypot(c[0][0] - c.at(-1)[0], c[0][1] - c.at(-1)[1]) < 1e-2) closed.push(c); else rest.push(c);
  }
  return { loops: closed, open: rest };
}

const signedArea = l => { let a = 0; for (let i = 0, j = l.length - 1; i < l.length; j = i++) a += l[j][0] * l[i][1] - l[i][0] * l[j][1]; return a / 2; };
function inLoop(l, x, y) {
  let inside = false;
  for (let i = 0, j = l.length - 1; i < l.length; j = i++) {
    const a = l[i], b = l[j];
    if ((a[1] > y) !== (b[1] > y) && x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]) inside = !inside;
  }
  return inside;
}

// Orient the loops (outer counter clockwise, holes clockwise, so material is always left of an edge) and collect the
// boundary segments with their inward normals. segs: [ax, ay, bx, by, nx, ny] per edge.
export function buildBody({ loops, open = [] }) {
  const info = loops.map(l => {
    const xs = l.map(p => p[0]), ys = l.map(p => p[1]);
    return { l, a: signedArea(l), x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
  }).filter(o => Math.abs(o.a) > 1e-6);
  const out = [];
  let area = 0;
  for (const o of info) {
    const px = (o.l[0][0] + o.l[1][0]) / 2, py = (o.l[0][1] + o.l[1][1]) / 2;
    let depth = 0;
    for (const q of info) if (q !== o && px >= q.x0 && px <= q.x1 && py >= q.y0 && py <= q.y1 && inLoop(q.l, px, py)) depth++;
    const hole = depth % 2 === 1;
    if ((o.a > 0) === hole) o.l.reverse();
    area += hole ? -Math.abs(o.a) : Math.abs(o.a);
    out.push(o.l);
  }
  let n = 0; for (const l of out) n += l.length;
  const segs = new Float64Array(n * 6);
  let k = 0;
  for (const l of out) for (let i = 0; i < l.length; i++) {
    const a = l[i], b = l[(i + 1) % l.length], dx = b[0] - a[0], dy = b[1] - a[1], len = Math.hypot(dx, dy) || 1;
    segs.set([a[0], a[1], b[0], b[1], -dy / len, dx / len], k); k += 6;
  }
  const all = [...out, ...open].flat();
  const bbox = all.length ? [Math.min(...all.map(p => p[0])), Math.min(...all.map(p => p[1])), Math.max(...all.map(p => p[0])), Math.max(...all.map(p => p[1]))] : null;
  return { loops: out, open, segs, area, bbox };
}

export function insideBody(body, x, y) {             // even-odd over all closed loops
  let inside = false;
  const s = body.segs;
  for (let i = 0; i < s.length; i += 6) {
    const ay = s[i + 1], by = s[i + 3];
    if ((ay > y) !== (by > y) && x < (s[i + 2] - s[i]) * (y - ay) / (by - ay) + s[i]) inside = !inside;
  }
  return inside;
}

// first boundary hit from (x, y) along the unit vector (dx, dy), ignoring the boundary at the start: [distance, segment offset]
function castRay(s, x, y, dx, dy) {
  let best = Infinity, seg = -1;
  for (let i = 0; i < s.length; i += 6) {
    const ex = s[i + 2] - s[i], ey = s[i + 3] - s[i + 1], den = dx * ey - dy * ex;
    if (den > -1e-12 && den < 1e-12) continue;
    const rx = s[i] - x, ry = s[i + 1] - y, t = (rx * ey - ry * ex) / den;
    if (t <= 1e-5 || t >= best) continue;
    const k = (rx * dy - ry * dx) / den;
    if (k >= -1e-7 && k <= 1 + 1e-7) { best = t; seg = i; }
  }
  return [best, seg];
}

// wall thickness at a point inside the material, or null. a = nearest boundary point, b = the opposite boundary.
export function thicknessAt(body, x, y) {
  if (!insideBody(body, x, y)) return null;
  const s = body.segs;
  let best = Infinity, q = null;
  const near = [];                                    // segments touching the nearest point (two at a corner)
  for (let i = 0; i < s.length; i += 6) {
    const ex = s[i + 2] - s[i], ey = s[i + 3] - s[i + 1], L = ex * ex + ey * ey;
    const t = L ? Math.max(0, Math.min(1, ((x - s[i]) * ex + (y - s[i + 1]) * ey) / L)) : 0;
    const px = s[i] + t * ex, py = s[i + 1] + t * ey, d = Math.hypot(x - px, y - py);
    if (d < best - 1e-9) { best = d; q = [px, py]; near.length = 0; near.push(i); }
    else if (d <= best + 1e-9) near.push(i);
  }
  if (!q) return null;
  const vx = x - q[0], vy = y - q[1];
  let n = near[0], m = -Infinity;
  for (const i of near) { const k = vx * s[i + 4] + vy * s[i + 5]; if (k > m) { m = k; n = i; } }
  const dx = s[n + 4], dy = s[n + 5], [t] = castRay(s, q[0], q[1], dx, dy);
  return t === Infinity ? null : { t, a: q, b: [q[0] + dx * t, q[1] + dy * t] };
}

// Smallest wall over all bodies. Boundary samples (at most `cap`, spread by length) cast along the inward normal; only hits
// on a boundary whose normal is within 30 degrees of antiparallel count, so corners, chamfers and fillets give no false
// near-zero values. null when nothing qualifies.
export function thinnestWall(bodies, cap = 4000) {
  let total = 0, count = 0;
  for (const b of bodies) for (let i = 0; i < b.segs.length; i += 6) { total += Math.hypot(b.segs[i + 2] - b.segs[i], b.segs[i + 3] - b.segs[i + 1]); count++; }
  if (!count) return null;
  const step = total / Math.max(1, cap - Math.min(count, cap)), COS = -Math.cos(Math.PI / 6) + 1e-9;
  const stride = Math.max(1, Math.ceil(count / cap));
  let best = null, k = 0;
  for (const body of bodies) {
    const s = body.segs;
    for (let i = 0; i < s.length; i += 6) {
      if (k++ % stride) continue;
      const len = Math.hypot(s[i + 2] - s[i], s[i + 3] - s[i + 1]), n = stride > 1 ? 1 : Math.max(1, Math.ceil(len / step));
      for (let j = 0; j < n; j++) {
        const f = (j + 0.5) / n, x = s[i] + f * (s[i + 2] - s[i]), y = s[i + 1] + f * (s[i + 3] - s[i + 1]);
        const [t, h] = castRay(s, x, y, s[i + 4], s[i + 5]);
        if (h < 0 || (best && t >= best.t)) continue;
        if (s[i + 4] * s[h + 4] + s[i + 5] * s[h + 5] <= COS) best = { t, a: [x, y], b: [x + s[i + 4] * t, y + s[i + 5] * t] };
      }
    }
  }
  return best;
}

export function profileStats(bodies) {
  const boxes = bodies.map(b => b.bbox).filter(Boolean);
  if (!boxes.length) return null;
  const bbox = [Math.min(...boxes.map(b => b[0])), Math.min(...boxes.map(b => b[1])), Math.max(...boxes.map(b => b[2])), Math.max(...boxes.map(b => b[3]))];
  return { bbox, width: bbox[2] - bbox[0], height: bbox[3] - bbox[1], area: bodies.reduce((a, b) => a + b.area, 0) };
}

// ---------------------------------------------------------------- drawing
const fmt = (v, d = 2) => (+v).toFixed(d).replace(/\.?0+$/, '') || '0';
const SLOW = 30;                                     // ms: above this a plane drag slices on release
const NOTE = 'Values come from the display mesh: exact on flat walls, approximate on curved ones.';

// ctx: THREE, scene, camera, canvas, lineMaterial, segGeometry, LineSegments2, plane (the clip plane), panel (element),
//      isOn(), dragging(), getDiag(), targets() -> [{key, geo, matrix (Matrix4 or null), mesh3}]
export function createSectionProfile(ctx) {
  const { THREE, scene, camera, plane, panel, lineMaterial, segGeometry, LineSegments2 } = ctx;
  const group = new THREE.Group(); scene.add(group);
  const welds = new WeakMap(), cache = new Map();
  let key = '', bodies = [], basis = null, w = 0, stats = null, thin = null, thinTimer = 0;
  let stale = false, last = 0, outline = null, hover = null, active = false;
  const info = { slices: 0, sliceMs: 0, thinMs: 0 };

  panel.title = NOTE;
  panel.innerHTML = `<h3>Section profile</h3><canvas class="spcanvas" title="Wheel zooms, drag pans, double-click fits. ${NOTE}"></canvas>
    <div class="spmiss mute" hidden>The plane does not cut the part</div><div class="kv spstats"></div>`;
  const cv = panel.querySelector('canvas'), miss = panel.querySelector('.spmiss'), dl = panel.querySelector('.spstats');

  // ---- 3D: cut outline and dimension line
  const olMat = lineMaterial(0xfff4ec, 1.8, { transparent: true });
  const dimMat = lineMaterial(0xffffff, 1.5, { transparent: true, depthTest: false });
  let dim = null;
  const world = (p, off = 0) => [0, 1, 2].map(k => basis.u[k] * p[0] + basis.v[k] * p[1] + basis.n[k] * (w + off));
  const drop = o => { if (o) { group.remove(o); o.geometry.dispose(); } return null; };
  const addLines = (arr, mat, order) => {
    const o = new LineSegments2(segGeometry(new Float32Array(arr)), mat); o.renderOrder = order; o.raycast = () => {}; o.frustumCulled = false; group.add(o); return o;
  };
  function drawOutline() {
    outline = drop(outline);
    const off = ctx.getDiag() * 2e-4, arr = [];
    for (const b of bodies) {
      for (const [list, closed] of [[b.loops, true], [b.open, false]]) for (const l of list) {
        for (let i = 0; i < l.length - (closed ? 0 : 1); i++) arr.push(...world(l[i], off), ...world(l[(i + 1) % l.length], off));
      }
    }
    if (arr.length) outline = addLines(arr, olMat, 5);
  }
  function drawDim() {
    dim = drop(dim);
    if (!hover || !basis) return;
    const { a, b, t } = hover, dx = (b[0] - a[0]) / t, dy = (b[1] - a[1]) / t;
    const tick = camera.position.distanceTo(new THREE.Vector3(...world(a))) * 0.007;       // end ticks: about constant on screen
    const end = p => [...world([p[0] - dy * tick, p[1] + dx * tick]), ...world([p[0] + dy * tick, p[1] - dx * tick])];
    dim = addLines([...world(a), ...world(b), ...end(a), ...end(b)], dimMat, 12);
  }

  // ---- slicing
  const targetKey = t => `${t.key}:${t.geo.attributes.position.id ?? t.geo.id}:${t.matrix ? t.matrix.elements.map(v => Math.round(v * 1e4)).join(',') : ''}`;
  function slice(targets, planeKey) {
    const t0 = performance.now(), n = basis.n;
    const out = [], seen = new Set();
    for (const t of targets) {
      const k = planeKey + targetKey(t); seen.add(t.key);
      let c = cache.get(t.key);
      if (!c || c.k !== k) {
        const g = t.geo; if (!g.boundingBox) g.computeBoundingBox();
        const bb = g.boundingBox.clone(); if (t.matrix) bb.applyMatrix4(t.matrix);
        const mid = bb.getCenter(new THREE.Vector3()), half = bb.getSize(new THREE.Vector3()).multiplyScalar(0.5);
        const dist = n[0] * mid.x + n[1] * mid.y + n[2] * mid.z - w;
        let body = null;
        if (Math.abs(dist) <= Math.abs(n[0]) * half.x + Math.abs(n[1]) * half.y + Math.abs(n[2]) * half.z + 1e-3) {
          const pos = g.attributes.position.array;
          let weld = welds.get(g.attributes.position); if (!weld) welds.set(g.attributes.position, weld = weldIds(pos));
          body = sliceMesh(pos, g.index.array, t.matrix?.elements, basis, w, weld);
          if (!body.bbox) body = null;
        }
        cache.set(t.key, c = { k, body });
      }
      if (c.body) out.push(c.body);
    }
    for (const k of cache.keys()) if (!seen.has(k)) cache.delete(k);
    bodies = out; stats = profileStats(bodies);
    last = performance.now() - t0; info.slices++; info.sliceMs = last;
  }

  function computeThin() {
    thinTimer = 0;
    if (ctx.dragging()) { thinTimer = setTimeout(computeThin, 150); return; }
    const t0 = performance.now();
    thin = thinnestWall(bodies); info.thinMs = performance.now() - t0;
    renderStats(); draw();
  }

  function clear() {
    clearTimeout(thinTimer); thinTimer = 0; key = ''; bodies = []; stats = null; thin = null; hover = null; stale = false; last = 0; basis = null;
    cache.clear(); outline = drop(outline); dim = drop(dim); panel.hidden = true; view.fitted = true; view.basis = '';
  }

  function tick() {                                   // every frame
    if (!ctx.isOn()) { if (active) { active = false; clear(); } return; }
    if (!active) { active = true; panel.hidden = false; }
    const planeKey = `${plane.normal.toArray().map(v => v.toFixed(5))},${plane.constant.toFixed(4)};`;
    const targets = ctx.targets(), k = planeKey + targets.map(targetKey).join(';');
    if (k === key) { if (cv.clientWidth && cv.clientWidth !== view.w) draw(); return; }
    if (last > SLOW && ctx.dragging()) {              // too slow to follow the drag: slice on release
      if (!stale) { stale = true; hover = null; dim = drop(dim); if (outline) outline.visible = false; draw(); }
      return;
    }
    key = k; stale = false; thin = null; hover = null; dim = drop(dim);
    basis = planeBasis(plane.normal.clone().negate().toArray()); w = plane.constant;
    slice(targets, planeKey);
    drawOutline();
    const bk = basis.u.concat(basis.v).map(v => v.toFixed(2)).join();
    if (bk !== view.basis) { view.basis = bk; view.fitted = true; }
    clearTimeout(thinTimer); thinTimer = setTimeout(computeThin, 120);       // shown as … until it is known
    renderStats(); draw();
  }

  // ---- panel
  const view = { fitted: true, basis: '', s: 1, cx: 0, cy: 0, w: 0, h: 0 };
  function renderStats() {
    const has = !!stats; miss.hidden = has; cv.hidden = !has; dl.hidden = !has;
    if (!has) return;
    const wall = thin ? `${fmt(thin.t)} mm` : thinTimer ? '…' : '-';
    dl.innerHTML = `<span>Width × height</span><span data-k="size">${fmt(stats.width)} × ${fmt(stats.height)} mm</span>
      <span>Cut area</span><span data-k="area">${stats.area > 0 ? fmt(stats.area, 1) + ' mm²' : '-'}</span>
      <span>Thinnest wall</span><span data-k="thin">${thin ? '<i class="spkey"></i>' : ''}${wall}</span>`;
  }
  function fit() {
    const b = stats.bbox, pad = 18;
    view.s = Math.min((view.w - 2 * pad) / Math.max(b[2] - b[0], 1e-6), (view.h - 2 * pad) / Math.max(b[3] - b[1], 1e-6));
    view.cx = (b[0] + b[2]) / 2; view.cy = (b[1] + b[3]) / 2;
  }
  const sx = x => view.w / 2 + (x - view.cx) * view.s, sy = y => view.h / 2 - (y - view.cy) * view.s;
  function draw() {
    if (!stats || cv.hidden || !cv.clientWidth) return;
    const dpr = Math.min(2, devicePixelRatio), W = cv.clientWidth, H = cv.clientHeight;
    view.w = W; view.h = H;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    if (view.fitted) fit();
    const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
    g.lineJoin = 'round';
    for (const b of bodies) {
      const p = new Path2D();
      for (const l of b.loops) { l.forEach((q, i) => i ? p.lineTo(sx(q[0]), sy(q[1])) : p.moveTo(sx(q[0]), sy(q[1]))); p.closePath(); }
      g.fillStyle = 'rgba(224,86,74,.45)'; g.fill(p, 'evenodd');
      g.strokeStyle = '#e8e1d9'; g.lineWidth = 1; g.stroke(p);
      if (b.open.length) {
        g.setLineDash([3, 3]); g.beginPath();
        for (const l of b.open) l.forEach((q, i) => i ? g.lineTo(sx(q[0]), sy(q[1])) : g.moveTo(sx(q[0]), sy(q[1])));
        g.stroke(); g.setLineDash([]);
      }
    }
    const chord = (c, color) => {
      const x0 = sx(c.a[0]), y0 = sy(c.a[1]), x1 = sx(c.b[0]), y1 = sy(c.b[1]), l = Math.hypot(x1 - x0, y1 - y0) || 1, nx = -(y1 - y0) / l * 4, ny = (x1 - x0) / l * 4;
      g.strokeStyle = color; g.lineWidth = 1.5; g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1);
      for (const [x, y] of [[x0, y0], [x1, y1]]) { g.moveTo(x - nx, y - ny); g.lineTo(x + nx, y + ny); }
      g.stroke();
    };
    if (thin) {
      chord(thin, '#f2c14e');
      g.beginPath(); g.arc((sx(thin.a[0]) + sx(thin.b[0])) / 2, (sy(thin.a[1]) + sy(thin.b[1])) / 2, Math.max(7, thin.t * view.s / 2 + 3), 0, 2 * Math.PI);
      g.lineWidth = 1; g.stroke();
    }
    g.font = '11px "Exo 2", system-ui, sans-serif';
    if (hover) {
      chord(hover, '#ffffff');
      const text = `${fmt(hover.t)} mm`, tw = g.measureText(text).width + 10;
      const x = Math.max(2, Math.min(W - tw - 2, (sx(hover.a[0]) + sx(hover.b[0])) / 2 + 8)), y = Math.max(2, Math.min(H - 20, (sy(hover.a[1]) + sy(hover.b[1])) / 2 - 22));
      g.fillStyle = '#0b0d10'; g.strokeStyle = '#3a3f47'; g.lineWidth = 1; g.beginPath(); g.rect(x, y, tw, 17); g.fill(); g.stroke();
      g.fillStyle = '#e8e1d9'; g.textBaseline = 'middle'; g.textAlign = 'left'; g.fillText(text, x + 5, y + 9);
    }
    g.fillStyle = '#9c968f'; g.textBaseline = 'alphabetic';
    if (basis.aligned) {
      g.textAlign = 'right'; g.fillText(`${basis.axes[0]} →`, W - 5, H - 5);
      g.textAlign = 'left'; g.fillText(`↑ ${basis.axes[1]}`, 5, 13);
    } else { g.textAlign = 'left'; g.fillText('tilted plane', 5, 13); }
  }

  function at(x, y) {                                 // thickness at plane coordinates
    for (const b of bodies) { const r = thicknessAt(b, x, y); if (r) return r; }
    return null;
  }
  function setHover(h) {
    if (!h && !hover) return;
    hover = h; drawDim(); draw();
  }
  let pan = null;
  const local = e => { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const uv = ([x, y]) => [view.cx + (x - view.w / 2) / view.s, view.cy - (y - view.h / 2) / view.s];
  cv.addEventListener('pointerdown', e => { if (e.button !== 0 && e.button !== 1) return; e.preventDefault(); pan = { p: local(e), cx: view.cx, cy: view.cy }; cv.setPointerCapture(e.pointerId); });
  cv.addEventListener('pointermove', e => {
    const p = local(e);
    if (pan) {
      if (view.fitted && Math.hypot(p[0] - pan.p[0], p[1] - pan.p[1]) < 3) return;
      view.fitted = false; view.cx = pan.cx - (p[0] - pan.p[0]) / view.s; view.cy = pan.cy + (p[1] - pan.p[1]) / view.s; draw(); return;
    }
    if (!stale) setHover(at(...uv(p)));
  });
  cv.addEventListener('pointerup', () => { pan = null; });
  cv.addEventListener('pointercancel', () => { pan = null; });
  cv.addEventListener('pointerleave', () => setHover(null));
  cv.addEventListener('dblclick', () => { view.fitted = true; draw(); });
  cv.addEventListener('wheel', e => {
    e.preventDefault();
    if (!stats) return;
    const p = local(e), [x, y] = uv(p), f = Math.exp(-Math.max(-300, Math.min(300, e.deltaY)) * 0.0016);
    view.s = Math.max(1e-3, Math.min(1e5, view.s * f)); view.fitted = false;
    view.cx = x - (p[0] - view.w / 2) / view.s; view.cy = y + (p[1] - view.h / 2) / view.s; draw();
  }, { passive: false });

  // ---- pointer over the 3D view: thickness where the ray meets cut material that is not hidden behind kept geometry
  const ray = new THREE.Raycaster();
  function hoverAt(ev) {
    if (!active || stale || !bodies.length) { setHover(null); return null; }
    const r = ctx.canvas.getBoundingClientRect();
    ray.setFromCamera(new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1), camera);
    const p = ray.ray.intersectPlane(plane, new THREE.Vector3());
    let h = p && at(p.dot(new THREE.Vector3(...basis.u)), p.dot(new THREE.Vector3(...basis.v)));
    if (h) {
      const lim = p.distanceTo(ray.ray.origin) - ctx.getDiag() * 1e-4;
      const hidden = ray.intersectObjects(ctx.targets().map(t => t.mesh3), false).some(x => x.distance < lim && plane.distanceToPoint(x.point) >= -1e-6);
      if (hidden) h = null;
    }
    setHover(h);
    return h;
  }

  // is the world point p hidden behind cut material, seen from the camera? (the cap is drawn there)
  function covers(p) {
    if (!active || stale || !bodies.length) return false;
    const c = camera.position, dc = plane.normal.dot(c) + plane.constant, dp = plane.normal.x * p[0] + plane.normal.y * p[1] + plane.normal.z * p[2] + plane.constant;
    if (!(dc < 0 && dp > 1e-3)) return false;        // camera on the removed side, point below the plane
    const f = dc / (dc - dp), q = [c.x + f * (p[0] - c.x), c.y + f * (p[1] - c.y), c.z + f * (p[2] - c.z)];
    const x = q[0] * basis.u[0] + q[1] * basis.u[1] + q[2] * basis.u[2], y = q[0] * basis.v[0] + q[1] * basis.v[1] + q[2] * basis.v[2];
    return bodies.some(b => insideBody(b, x, y));
  }

  return {
    tick, covers, hover: hoverAt, clearHover: () => setHover(null), group,
    label: h => `wall ${fmt(h.t)} mm`,
    // for tests
    info, get bodies() { return bodies; }, get basis() { return basis; }, get stats() { return stats; }, get thin() { return thin; }, get current() { return hover; }, view, world,
    screenOf: p => [sx(p[0]), sy(p[1])],
  };
}
