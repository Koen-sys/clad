// Lasso selection (contract 16): a freehand loop in the 3D view selects the faces / edges / vertices that are visible and
// lie entirely inside it, or whole parts. The geometry and selection rules at the top are pure (no DOM, no three.js) and
// tested with node: tests/section_lasso.test.mjs.

// ---------------------------------------------------------------- pure: polygon
export function simplifyPath(pts, min = 3) {
  const out = [];
  for (const p of pts) { const q = out[out.length - 1]; if (!q || Math.hypot(p[0] - q[0], p[1] - q[1]) >= min) out.push(p); }
  return out;
}

// even-odd polygon with the edges bucketed by row, so testing many points stays cheap
export function polygonTester(poly, row = 8) {
  const xs = poly.map(p => p[0]), ys = poly.map(p => p[1]);
  const bbox = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  const rows = Array.from({ length: Math.max(1, Math.floor((bbox[3] - bbox[1]) / row) + 1) }, () => []);
  const at = y => Math.max(0, Math.min(rows.length - 1, Math.floor((y - bbox[1]) / row)));
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const e = [poly[j][0], poly[j][1], poly[i][0], poly[i][1]];
    for (let r = at(Math.min(e[1], e[3])); r <= at(Math.max(e[1], e[3])); r++) rows[r].push(e);
  }
  const has = (x, y) => {
    if (poly.length < 3 || x < bbox[0] || x > bbox[2] || y < bbox[1] || y > bbox[3]) return false;
    let inside = false;
    for (const [ax, ay, bx, by] of rows[at(y)]) if ((ay > y) !== (by > y) && x < (bx - ax) * (y - ay) / (by - ay) + ax) inside = !inside;
    return inside;
  };
  const side = (ax, ay, bx, by, px, py) => (bx - ax) * (py - ay) - (by - ay) * (px - ax);
  const crosses = (ax, ay, bx, by) => {             // does the segment properly cross the loop?
    for (let r = at(Math.min(ay, by)); r <= at(Math.max(ay, by)); r++) for (const [cx, cy, dx, dy] of rows[r]) {
      if (side(ax, ay, bx, by, cx, cy) * side(ax, ay, bx, by, dx, dy) < 0 && side(cx, cy, dx, dy, ax, ay) * side(cx, cy, dx, dy, bx, by) < 0) return true;
    }
    return false;
  };
  const touches = (x0, y0, x1, y1) => {             // does any edge of the loop come near this rectangle?
    for (let r = at(y0); r <= at(y1); r++) for (const [ax, ay, bx, by] of rows[r])
      if (Math.min(ax, bx) <= x1 && Math.max(ax, bx) >= x0 && Math.min(ay, by) <= y1 && Math.max(ay, by) >= y0) return true;
    return false;
  };
  return { bbox, has, crosses, touches };
}

// ---------------------------------------------------------------- pure: occlusion
// Screen space triangles binned in a fine grid. A point (x, y, depth) is hidden when a triangle covers it at a smaller
// depth: exact (no depth buffer resolution). d is the signed distance to the section plane per corner (negative = cut away).
export function occluder(width, height, cell = 5, capacity = 1024) {
  const nx = Math.max(1, Math.ceil(width / cell)), ny = Math.max(1, Math.ceil(height / cell));
  let tri = new Float32Array(12 * Math.max(1, capacity)), n = 0;      // x0 y0 z0 d0, x1 y1 z1 d1, x2 y2 z2 d2
  let slack = 0, start = null, list = null, near = null;        // grid, built on the first query; cells list the nearest triangles first
  const cx = x => x <= 0 ? 0 : Math.min(nx - 1, x / cell | 0), cy = y => y <= 0 ? 0 : Math.min(ny - 1, y / cell | 0);
  function build() {
    const m = n / 12, nz = new Float64Array(m);
    let lo = Infinity, hi = -Infinity;
    for (let t = 0; t < m; t++) { const i = t * 12, z = Math.min(tri[i + 2], tri[i + 6], tri[i + 10]); nz[t] = z; if (z < lo) lo = z; if (z > hi) hi = z; }
    // counting sort by nearest corner: a query can stop at the first triangle that starts behind its point
    const B = 4096, k = hi > lo ? (B - 1) / (hi - lo) : 0;
    slack = k ? 1 / k : 0;
    const count = new Int32Array(B), order = new Int32Array(m), bucket = new Int32Array(m);
    for (let t = 0; t < m; t++) count[bucket[t] = (nz[t] - lo) * k | 0]++;
    for (let j = 1; j < B; j++) count[j] += count[j - 1];
    for (let t = m - 1; t >= 0; t--) order[--count[bucket[t]]] = t;
    start = new Int32Array(nx * ny + 1);
    const span = new Int32Array(m * 4);
    for (let t = 0; t < m; t++) {
      const i = t * 12, x0 = tri[i], y0 = tri[i + 1], x1 = tri[i + 4], y1 = tri[i + 5], x2 = tri[i + 8], y2 = tri[i + 9];
      const c0 = cx(Math.min(x0, x1, x2)), c1 = cx(Math.max(x0, x1, x2)), r0 = cy(Math.min(y0, y1, y2)), r1 = cy(Math.max(y0, y1, y2));
      span[t * 4] = c0; span[t * 4 + 1] = c1; span[t * 4 + 2] = r0; span[t * 4 + 3] = r1;
      for (let r = r0; r <= r1; r++) for (let c = c0; c <= c1; c++) start[r * nx + c]++;
    }
    for (let j = 1; j <= nx * ny; j++) start[j] += start[j - 1];
    list = new Int32Array(start[nx * ny]); near = new Float32Array(start[nx * ny]);
    for (let q = m - 1; q >= 0; q--) {
      const t = order[q], z = nz[t];
      for (let r = span[t * 4 + 2]; r <= span[t * 4 + 3]; r++) for (let c = span[t * 4]; c <= span[t * 4 + 1]; c++) { const at = --start[r * nx + c]; list[at] = t * 12; near[at] = z; }
    }
  }
  return {
    add(x0, y0, z0, d0, x1, y1, z1, d1, x2, y2, z2, d2) {
      if ((x0 < 0 && x1 < 0 && x2 < 0) || (y0 < 0 && y1 < 0 && y2 < 0) || (x0 > width && x1 > width && x2 > width) || (y0 > height && y1 > height && y2 > height)
        || (d0 < 0 && d1 < 0 && d2 < 0) || !(z0 + z1 + z2 > 0)) return;
      const area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0);
      if (area > -1e-9 && area < 1e-9) return;
      if (n + 12 > tri.length) { const t = new Float32Array(tri.length * 2); t.set(tri); tri = t; }
      tri[n] = x0; tri[n + 1] = y0; tri[n + 2] = z0; tri[n + 3] = d0; tri[n + 4] = x1; tri[n + 5] = y1; tri[n + 6] = z1; tri[n + 7] = d1;
      tri[n + 8] = x2; tri[n + 9] = y2; tri[n + 10] = z2; tri[n + 11] = d2; n += 12; start = null;
    },
    hidden(x, y, depth, tol) {
      if (!start) build();
      const k = cy(y) * nx + cx(x);
      // within a depth bucket the order is not exact, hence the margin on the early stop
      const stop = depth - tol, margin = slack;
      for (let j = start[k], end = start[k + 1]; j < end; j++) {
        if (near[j] > stop + margin) break;
        const i = list[j], x0 = tri[i], y0 = tri[i + 1], x1 = tri[i + 4], y1 = tri[i + 5], x2 = tri[i + 8], y2 = tri[i + 9];
        if ((x < x0 && x < x1 && x < x2) || (x > x0 && x > x1 && x > x2) || (y < y0 && y < y1 && y < y2) || (y > y0 && y > y1 && y > y2)) continue;
        const area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0);
        const b1 = ((x - x0) * (y2 - y0) - (x2 - x0) * (y - y0)) / area; if (b1 < -1e-6 || b1 > 1 + 1e-6) continue;
        const b2 = ((x1 - x0) * (y - y0) - (x - x0) * (y1 - y0)) / area, b0 = 1 - b1 - b2;
        if (b2 < -1e-6 || b0 < -1e-6) continue;
        const w0 = b0 / tri[i + 2], w1 = b1 / tri[i + 6], w2 = b2 / tri[i + 10], z = 1 / (w0 + w1 + w2);      // perspective correct
        if (z >= depth - tol) continue;
        if ((w0 * tri[i + 3] + w1 * tri[i + 7] + w2 * tri[i + 11]) * z < -1e-6) continue;                          // that part is cut away
        return true;
      }
      return false;
    },
  };
}

// ---------------------------------------------------------------- pure: selection rules (the same as clicking)
export const selKey = s => `${s.kind}|${s.id ?? ''}|${s.inst ?? ''}`;
// found: [{sel, size}] (visible, enclosed items). Returns {selection, left (over the cap), inst}.
export function mergeLasso(current, found, { shift = false, asm = false, mode = 'face', cap = 40 } = {}) {
  const sections = current.filter(s => s.kind === 'section');
  let list = found, inst = null;
  if (asm && mode !== 'part' && found.length) {       // one lasso takes faces, edges and vertices from one instance
    inst = shift ? current.find(s => s.inst != null && found.some(f => f.sel.inst === s.inst))?.inst ?? null : null;
    if (inst == null) {
      const n = new Map();
      for (const f of found) n.set(f.sel.inst, (n.get(f.sel.inst) || 0) + 1);
      inst = [...n].sort((a, b) => b[1] - a[1])[0][0];
    }
    list = found.filter(f => f.sel.inst === inst);
  }
  if (!list.length) return { selection: shift ? current : sections, left: 0, inst };
  let base = shift ? current.filter(s => s.kind !== 'section') : [];
  const have = new Set(base.map(selKey));
  const add = [...list].sort((a, b) => b.size - a.size).map(f => f.sel).filter(s => !have.has(selKey(s)));
  const room = Math.max(0, cap - base.length);
  return { selection: [...sections, ...base, ...add.slice(0, room)], left: Math.max(0, add.length - room), inst };
}

// ---------------------------------------------------------------- enclosed and visible items
// targets: [{inst (null in Part view), geo, mesh, matrix (Matrix4, local -> world), M (Matrix4, local -> assembly)}]
// covered(worldPoint): is the point behind the section's cut face (the red cap)? Such items are not visible.
export function collect({ targets, camera, width, height, plane, mode, poly, asm, diag, faceBoundary, covered }) {
  const test = polygonTester(poly), [lx0, ly0, lx1, ly1] = test.bbox;
  camera.updateMatrixWorld();
  const view = camera.matrixWorldInverse.elements, P = camera.projectionMatrix.elements, near = camera.near;
  const pn = plane?.normal, pc = plane?.constant ?? 0;
  // world point -> [screen x, screen y, view depth, distance to the section plane]
  const prep = t => {
    const m = t.matrix?.elements;
    return (x, y, z, out, o = 0) => {
      if (m) { const X = m[0] * x + m[4] * y + m[8] * z + m[12], Y = m[1] * x + m[5] * y + m[9] * z + m[13]; z = m[2] * x + m[6] * y + m[10] * z + m[14]; x = X; y = Y; }
      const vx = view[0] * x + view[4] * y + view[8] * z + view[12], vy = view[1] * x + view[5] * y + view[9] * z + view[13], vz = view[2] * x + view[6] * y + view[10] * z + view[14];
      const depth = -vz, k = depth > near ? 1 / depth : NaN;
      out[o] = ((P[0] * vx + P[8] * vz) * k + 1) / 2 * width; out[o + 1] = (1 - (P[5] * vy + P[9] * vz) * k) / 2 * height;
      out[o + 2] = depth; out[o + 3] = pn ? pn.x * x + pn.y * y + pn.z * z + pc : 1;
      if (Array.isArray(out)) { out[4] = x; out[5] = y; out[6] = z; }      // world point, for the section cap test
      return out;
    };
  };
  const data = targets.map(t => {
    const pos = t.geo.attributes.position.array, idx = t.geo.index.array, proj = prep(t), n = pos.length / 3;
    const s = new Float64Array(n * 4);
    // all vertices at once (the same maths as prep, with one combined model-view matrix: this is the hot loop)
    const mv = camera.matrixWorldInverse.clone(); if (t.matrix) mv.multiply(t.matrix);
    const a = mv.elements, m = t.matrix?.elements;
    for (let i = 0, o = 0; i < n; i++, o += 4) {
      const x = pos[i * 3], y = pos[i * 3 + 1], z = pos[i * 3 + 2];
      const vz = a[2] * x + a[6] * y + a[10] * z + a[14], k = -vz > near ? -1 / vz : NaN;
      s[o] = ((P[0] * (a[0] * x + a[4] * y + a[8] * z + a[12]) + P[8] * vz) * k + 1) / 2 * width;
      s[o + 1] = (1 - (P[5] * (a[1] * x + a[5] * y + a[9] * z + a[13]) + P[9] * vz) * k) / 2 * height;
      s[o + 2] = -vz;
      s[o + 3] = !pn ? 1 : !m ? pn.x * x + pn.y * y + pn.z * z + pc
        : pn.x * (m[0] * x + m[4] * y + m[8] * z + m[12]) + pn.y * (m[1] * x + m[5] * y + m[9] * z + m[13]) + pn.z * (m[2] * x + m[6] * y + m[10] * z + m[14]) + pc;
    }
    return { t, pos, idx, proj, s };
  });
  let occ = null;
  if (mode !== 'part') {
    occ = occluder(width, height, 5, data.reduce((a, d) => a + d.idx.length / 3, 0) * 0.6 | 0);      // about half faces the camera
    for (const { idx, s } of data) for (let i = 0; i < idx.length; i += 3) {
      const a = idx[i] * 4, b = idx[i + 1] * 4, c = idx[i + 2] * 4;
      // front faces only (screen y is down: negative area); what the section cap hides is tested with covered()
      if ((s[b] - s[a]) * (s[c + 1] - s[a + 1]) - (s[c] - s[a]) * (s[b + 1] - s[a + 1]) >= 0) continue;
      if ((s[a] > lx1 && s[b] > lx1 && s[c] > lx1) || (s[a] < lx0 && s[b] < lx0 && s[c] < lx0) || (s[a + 1] > ly1 && s[b + 1] > ly1 && s[c + 1] > ly1) || (s[a + 1] < ly0 && s[b + 1] < ly0 && s[c + 1] < ly0)) continue;
      occ.add(s[a], s[a + 1], s[a + 2], s[a + 3], s[b], s[b + 1], s[b + 2], s[b + 3], s[c], s[c + 1], s[c + 2], s[c + 3]);
    }
  }
  const tol = Math.max(0.02, diag * 2e-4);
  const seen = p => !occ.hidden(p[0], p[1], p[2], tol) && !covered?.([p[4], p[5], p[6]]);
  const found = [], tmp = [0, 0, 0, 0], tmp2 = [0, 0, 0, 0];
  const lerp3 = (a, b, f) => [a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1]), a[2] + f * (b[2] - a[2])];

  for (const { t, pos, idx, proj, s } of data) {
    const inst = t.inst, mesh = t.mesh;
    const P3 = v => [pos[v * 3], pos[v * 3 + 1], pos[v * 3 + 2]];
    const memo = mode === 'face' ? new Uint8Array(pos.length / 3) : null;      // vertex inside the loop: 1 yes, 2 no
    const has = v => memo[v] || (memo[v] = test.has(s[v * 4], s[v * 4 + 1]) ? 1 : 2);
    const inside = (p, o = 0) => test.has(p[o], p[o + 1]);
    // the kept part of a polyline: every point inside and no piece crossing the loop. Returns the kept pieces, or null.
    const enclosed = points => {
      const pieces = [];
      for (let i = 0; i < points.length - 1; i++) {
        let a = points[i], b = points[i + 1];
        const da = proj(a[0], a[1], a[2], tmp)[3], db = proj(b[0], b[1], b[2], tmp2)[3];
        if (da < -1e-6 && db < -1e-6) continue;
        if (da < -1e-6) a = lerp3(a, b, da / (da - db)); else if (db < -1e-6) b = lerp3(a, b, da / (da - db));
        proj(a[0], a[1], a[2], tmp); proj(b[0], b[1], b[2], tmp2);
        if (!inside(tmp) || !inside(tmp2) || test.crosses(tmp[0], tmp[1], tmp2[0], tmp2[1])) return null;
        pieces.push([a, b]);
      }
      return pieces.length ? pieces : null;
    };
    const emit = (sel, size, local) => {             // the same shape as pick()
      if (inst != null) sel.inst = inst;
      if (local) {
        const r = v => +v.toFixed(4), v = local.slice();
        const apply = M => { const e = M.elements; return [e[0] * v[0] + e[4] * v[1] + e[8] * v[2] + e[12], e[1] * v[0] + e[5] * v[1] + e[9] * v[2] + e[13], e[2] * v[0] + e[6] * v[1] + e[10] * v[2] + e[14]].map(r); };
        sel.point = asm ? apply(t.M) : v.map(r); if (asm) sel.local = v.map(r);
      }
      found.push({ sel, size });
    };

    if (mode === 'part') {
      let any = false, ok = true;
      for (let i = 0; i < s.length && ok; i += 4) if (s[i + 3] >= -1e-6) { any = true; ok = test.has(s[i], s[i + 1]); }
      for (const e of mesh.edges || []) { if (!ok) break; const p = enclosed(e.points); if (!p && e.points.some(q => proj(q[0], q[1], q[2], tmp)[3] >= -1e-6)) ok = false; }
      if (any && ok) emit({ kind: 'part' }, 1);
    } else if (mode === 'vertex') {
      for (const v of mesh.vertices) {
        const q = proj(v.pos[0], v.pos[1], v.pos[2], tmp);
        if (q[3] >= -1e-6 && inside(q) && seen(q)) emit({ kind: 'vertex', id: v.id }, 1, v.pos);
      }
    } else if (mode === 'edge') {
      for (const e of mesh.edges) {
        const pieces = enclosed(e.points); if (!pieces) continue;
        const len = pieces.map(([a, b]) => Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2])), total = len.reduce((x, y) => x + y, 0);
        const visible = [0.5, 0.2, 0.8, 0.05, 0.95, 0.35, 0.65].some(f => {
          let d = f * total, i = 0; while (i < len.length - 1 && d > len[i]) d -= len[i++];
          const p = lerp3(pieces[i][0], pieces[i][1], len[i] ? d / len[i] : 0);
          return seen(proj(p[0], p[1], p[2], tmp));
        });
        if (visible) emit({ kind: 'edge', id: e.id }, total);
      }
    } else if (mode === 'face') {
      const ids = [], areas = [];                    // front facing triangles of the current face
      const q = [0, 0, 0, 0];
      for (let fid = 0; fid < mesh.faceRanges.length; fid++) {
        const [start, count] = mesh.faceRanges[fid];
        // cheap rejection first: every kept corner inside
        let ok = true, any = false, cutAway = false, x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
        for (let k = start * 3; k < (start + count) * 3; k++) {
          const o = idx[k] * 4; if (s[o + 3] < -1e-6) { cutAway = true; continue; }
          any = true; const x = s[o], y = s[o + 1];
          if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
          if (has(o / 4) !== 1) { ok = false; break; }
        }
        if (!ok || !any) continue;
        ids.length = 0; areas.length = 0;
        const clipped = [];                          // pieces of triangles that the section cuts
        let size = 0;
        for (let tr = start; tr < start + count && ok; tr++) {
          const a = idx[tr * 3] * 4, b = idx[tr * 3 + 1] * 4, c = idx[tr * 3 + 2] * 4;
          const out = cutAway ? (s[a + 3] < -1e-6) + (s[b + 3] < -1e-6) + (s[c + 3] < -1e-6) : 0;
          if (!out) {
            const area = (s[c] - s[a]) * (s[b + 1] - s[a + 1]) - (s[b] - s[a]) * (s[c + 1] - s[a + 1]);       // positive = front
            if (area > 1e-9) { ids.push(tr); areas.push(area); size += area; }
          } else if (out < 3) {
            const v = [a / 4, b / 4, c / 4], poly3 = [];
            for (let k = 0; k < 3; k++) {
              const i = v[k], j = v[(k + 1) % 3], di = s[i * 4 + 3], dj = s[j * 4 + 3];
              if (di >= -1e-6) poly3.push(P3(i));
              if ((di >= -1e-6) !== (dj >= -1e-6)) {
                const p = lerp3(P3(i), P3(j), di / (di - dj)); proj(p[0], p[1], p[2], tmp);
                if (!inside(tmp)) ok = false;
                x0 = Math.min(x0, tmp[0]); x1 = Math.max(x1, tmp[0]); y0 = Math.min(y0, tmp[1]); y1 = Math.max(y1, tmp[1]);
                poly3.push(p);
              }
            }
            for (let k = 2; k < poly3.length; k++) {
              const t3 = [poly3[0], poly3[k - 1], poly3[k]], [A, B, C] = t3.map(p => proj(p[0], p[1], p[2], [0, 0, 0, 0]));
              const area = (C[0] - A[0]) * (B[1] - A[1]) - (B[0] - A[0]) * (C[1] - A[1]);
              if (area > 1e-9) { clipped.push(t3); ids.push(-clipped.length); areas.push(area); size += area; }
            }
          }
        }
        if (!ok || !ids.length) continue;
        // the outline must not cross the loop (only possible when the loop comes near the face)
        if (test.touches(x0, y0, x1, y1)) {
          const b = faceBoundary(t.geo, mesh, fid);
          for (let i = 0; i < b.length && ok; i += 6) if (!enclosed([[b[i], b[i + 1], b[i + 2]], [b[i + 3], b[i + 4], b[i + 5]]])
            && (proj(b[i], b[i + 1], b[i + 2], tmp)[3] >= -1e-6 || proj(b[i + 3], b[i + 4], b[i + 5], tmp2)[3] >= -1e-6)) ok = false;
          if (!ok) continue;
        }
        // visibility on a few points: the largest front facing triangles and a spread of the others
        const pick = [], used = new Set(), step = Math.max(1, Math.floor(ids.length / 8));
        for (let k = 0; k < 8 && k < ids.length; k++) {
          let best = -1;
          for (let i = 0; i < ids.length; i++) if (!used.has(i) && (best < 0 || areas[i] > areas[best])) best = i;
          used.add(best); pick.push(ids[best]);
        }
        for (let i = 0; i < ids.length && pick.length < 16; i += step) if (!used.has(i)) pick.push(ids[i]);
        const visible = [];
        for (const [wa, wb, wc] of [[1, 1, 1], [8, 1, 1], [1, 8, 1], [1, 1, 8]]) {
          for (const id of pick) {
            const [a, b, c] = id < 0 ? clipped[-id - 1] : [P3(idx[id * 3]), P3(idx[id * 3 + 1]), P3(idx[id * 3 + 2])];
            const sum = wa + wb + wc, p = [0, 1, 2].map(k => (wa * a[k] + wb * b[k] + wc * c[k]) / sum);
            proj(p[0], p[1], p[2], q);
            if (seen(q)) visible.push(p);
          }
          if (visible.length >= 4) break;
        }
        if (!visible.length) continue;
        const mean = [0, 1, 2].map(k => visible.reduce((x, p) => x + p[k], 0) / visible.length);
        const dist = p => Math.hypot(p[0] - mean[0], p[1] - mean[1], p[2] - mean[2]);
        emit({ kind: 'face', id: fid }, size, visible.reduce((x, p) => dist(p) < dist(x) ? p : x));
      }
    }
  }
  return found;
}

// ---------------------------------------------------------------- the gesture
// ctx: canvas, viewport, view(), mode(), navMode(), measuring(), gizmoBusy(), hitInstance(ev), finish(polygon, shift), toast(msg)
export function createLasso(ctx) {
  const { canvas, viewport } = ctx;
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.id = 'lasso'; svg.style.display = 'none';
  svg.innerHTML = '<path></path>';
  viewport.appendChild(svg);
  const path = svg.firstChild;
  let armed = false, drag = null;
  const api = { get armed() { return armed; }, get active() { return !!drag?.active; }, last: null };

  const cursor = () => { canvas.style.cursor = armed || drag?.active ? 'crosshair' : ctx.measuring() ? 'crosshair' : ''; };
  const dialogOpen = () => !!document.querySelector('.dlg, .toolsback:not([hidden]), .snip-ov, #lightbox:not([hidden]), #busy:not([hidden])');
  const allowed = () => (ctx.view() === 'part' || ctx.view() === 'asm') && !ctx.measuring() && !dialogOpen();
  function hide() { svg.style.display = 'none'; path.setAttribute('d', ''); document.body.classList.remove('lassoing'); }
  function reset() { armed = false; drag = null; hide(); cursor(); }
  const local = e => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const swallow = e => { e.stopPropagation(); e.preventDefault(); };

  addEventListener('pointerdown', e => {
    if (e.target !== canvas || e.button !== 0 || drag) return;
    if (!allowed() || ctx.mode() === 'point' || ctx.gizmoBusy()) return;
    if (!armed && (ctx.navMode() !== 'sw' || (ctx.view() === 'asm' && ctx.hitInstance(e)))) return;
    drag = { id: e.pointerId, pts: [local(e)], active: false, armed, shift: e.shiftKey };
    if (armed) swallow(e);                            // nothing else (rotate, move, select) sees an armed drag
  }, true);
  addEventListener('pointermove', e => {
    const d = drag; if (!d || e.pointerId !== d.id) return;
    if (d.cancelled) return swallow(e);
    if (!(e.buttons & 1)) { drag = null; hide(); cursor(); return; }
    const p = local(e);
    if (!d.active) {
      if (Math.hypot(p[0] - d.pts[0][0], p[1] - d.pts[0][1]) <= 6) { if (d.armed) swallow(e); return; }
      if (ctx.gizmoBusy()) { drag = null; return; }
      d.active = true;
      try { canvas.setPointerCapture(d.id); } catch {}
      getSelection()?.removeAllRanges(); document.body.classList.add('lassoing');
      Object.assign(svg.style, { display: '', left: canvas.offsetLeft + 'px', top: canvas.offsetTop + 'px', width: canvas.clientWidth + 'px', height: canvas.clientHeight + 'px' });
      ctx.started?.(); cursor();
    }
    d.pts.push(p);
    path.setAttribute('d', 'M' + d.pts.map(q => q.map(v => v.toFixed(1)).join(' ')).join('L') + 'Z');
    swallow(e);
  }, true);
  addEventListener('pointerup', e => {
    const d = drag; if (!d || e.pointerId !== d.id || e.button !== 0) return;
    drag = null; hide();
    if (d.cancelled) { cursor(); return swallow(e); }
    if (!d.active) { if (d.armed) swallow(e); return; }        // a plain click: behaves as before
    swallow(e); armed = false; cursor();
    try { canvas.releasePointerCapture(d.id); } catch {}
    const t0 = performance.now();
    ctx.finish(simplifyPath([...d.pts, local(e)]), e.shiftKey || d.shift);
    api.last = { ms: performance.now() - t0 };
  }, true);
  addEventListener('pointercancel', e => { if (drag && e.pointerId === drag.id) { drag = null; hide(); cursor(); } }, true);
  addEventListener('keydown', e => {
    if (e.key === 'Escape') {                         // cancels the lasso and nothing else (the selection stays)
      if (!armed && !drag?.active) return;
      e.preventDefault(); e.stopImmediatePropagation();
      armed = false; if (drag) drag.cancelled = true; hide(); cursor(); return;
    }
    if (e.key.toLowerCase() !== 'l' || e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    if (/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '') || document.activeElement?.isContentEditable || !allowed() || drag) return;
    if (ctx.mode() === 'point') return ctx.toast('Lasso does not work in Point mode');
    armed = !armed; cursor();
  }, true);
  addEventListener('hashchange', reset);
  addEventListener('blur', () => { if (drag) reset(); });
  return Object.assign(api, { cancel: reset });
}
