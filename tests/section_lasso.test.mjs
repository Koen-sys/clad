// Pure geometry of the section profile and the lasso (contract 16). Run: node --test tests/section_lasso.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { planeBasis, sliceMesh, thicknessAt, thinnestWall, profileStats, insideBody } from '../web/sectionprofile.js';
import { polygonTester, simplifyPath, occluder, mergeLasso } from '../web/lasso.js';

const near = (a, b, tol = 1e-3) => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b} (+-${tol})`);
// ---- mesh builders (vertices are duplicated per face, like the tessellated parts)
function mesh() {
  const pos = [], idx = [];
  const quad = (a, b, c, d) => { const n = pos.length / 3; pos.push(...a, ...b, ...c, ...d); idx.push(n, n + 1, n + 2, n, n + 2, n + 3); };
  // vertical walls of a closed outline (counter clockwise = outward normals; reverse the points for a hole)
  const walls = (pts, z0, z1) => pts.forEach((p, i) => { const q = pts[(i + 1) % pts.length]; quad([...p, z0], [...q, z0], [...q, z1], [...p, z1]); });
  const box = (x0, y0, z0, x1, y1, z1) => {
    walls([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], z0, z1);
    quad([x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]); quad([x0, y0, z0], [x0, y1, z0], [x1, y1, z0], [x1, y0, z0]);
  };
  return { pos, idx, quad, walls, box };
}
const rect = (x0, y0, x1, y1) => [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
const circle = (cx, cy, r, n = 96) => Array.from({ length: n }, (_, i) => [cx + r * Math.cos(2 * Math.PI * i / n), cy + r * Math.sin(2 * Math.PI * i / n)]);
const Z = planeBasis([0, 0, 1]);
const cut = (m, w, basis = Z, matrix = null) => sliceMesh(new Float32Array(m.pos), m.idx, matrix, basis, w);

test('plane basis keeps world axes', () => {
  assert.deepEqual([Z.u, Z.v, Z.axes, Z.aligned], [[1, 0, 0], [0, 1, 0], ['X', 'Y'], true]);
  const x = planeBasis([-1, 0, 0]); assert.deepEqual(x.axes, ['Y', 'Z']); near(x.u[1], 1); near(x.v[2], 1);
  const y = planeBasis([0, 1, 0]); assert.deepEqual(y.axes, ['X', 'Z']); near(y.u[0], 1); near(y.v[2], 1);
  assert.equal(planeBasis([0.2, 0, 1]).aligned, false);
});

test('hollow box with 2.4 mm walls', () => {
  const m = mesh(); m.box(0, 0, 0, 40, 30, 20); m.walls(rect(2.4, 2.4, 37.6, 27.6).reverse(), 2.4, 17.6);
  const b = cut(m, 10);
  assert.equal(b.loops.length, 2); assert.equal(b.open.length, 0);
  near(b.area, 40 * 30 - 35.2 * 25.2);
  const s = profileStats([b]); near(s.width, 40); near(s.height, 30);
  assert.equal(insideBody(b, 20, 15), false); assert.equal(insideBody(b, 1, 15), true);
  near(thicknessAt(b, 1, 15).t, 2.4); near(thicknessAt(b, 20, 29).t, 2.4);
  near(thicknessAt(b, 2.2, 2.2).t, 2.4);                       // next to an inner corner
  assert.equal(thicknessAt(b, 20, 15), null);
  near(thinnestWall([b]).t, 2.4);
});

test('tube: the wall is the radial difference', () => {
  const m = mesh(); m.walls(circle(0, 0, 10), 0, 5); m.walls(circle(0, 0, 8).reverse(), 0, 5);
  const b = cut(m, 2);
  assert.equal(b.loops.length, 2);
  near(b.area, Math.PI * (100 - 64), 0.2); near(thicknessAt(b, 9, 0).t, 2, 0.01); near(thinnestWall([b]).t, 2, 0.01);
});

test('plate with holes: the narrowest bridge', () => {
  const m = mesh(); m.walls(rect(0, 0, 50, 20), 0, 3); m.walls(circle(10, 10, 4).reverse(), 0, 3); m.walls(circle(19.5, 10, 4).reverse(), 0, 3);
  const b = cut(m, 1.5);
  assert.equal(b.loops.length, 3);
  near(thinnestWall([b]).t, 1.5, 0.02);                        // between the two holes
  near(thicknessAt(b, 14.75, 10).t, 1.5, 0.02);
});

test('filleted and chamfered corners give no false thin wall', () => {
  const arc = (cx, cy, a0) => Array.from({ length: 13 }, (_, i) => [cx + 5 * Math.cos(a0 + i * Math.PI / 24), cy + 5 * Math.sin(a0 + i * Math.PI / 24)]);
  const m = mesh();                                             // two fillets, two chamfers, 30 x 20
  m.walls([[0, 6], [6, 0], ...arc(25, 5, -Math.PI / 2), [30, 14], [24, 20], ...arc(5, 15, Math.PI / 2)], 0, 4);
  const b = cut(m, 2);
  assert.equal(b.loops.length, 1);
  assert.ok(thinnestWall([b]).t > 12, String(thinnestWall([b]).t));
});

test('tilted plane', () => {
  const m = mesh(); m.box(0, 0, 0, 10, 10, 10);
  const basis = planeBasis([0, 1, 1]), b = cut(m, 10 / Math.SQRT2, basis);   // the diagonal y + z = 10
  assert.equal(b.loops.length, 1); near(b.area, 100 * Math.SQRT2, 0.01);
  const s = profileStats([b]); near(s.width, 10); near(s.height, 10 * Math.SQRT2, 0.01);
});

test('plane exactly on a face', () => {
  const m = mesh(); m.box(0, 0, 0, 10, 8, 6);
  const top = cut(m, 6); assert.equal(top.loops.length, 1); assert.equal(top.open.length, 0); near(top.area, 80);
  assert.equal(cut(m, 0).loops.length, 0);                      // nothing is kept below the bottom face
  assert.equal(cut(m, 7).loops.length, 0); assert.equal(cut(m, -1).loops.length, 0);
});

test('two bodies, an instance matrix, and a plane that misses', () => {
  const m = mesh(); m.box(0, 0, 0, 5, 5, 5); m.box(8, 0, 0, 10, 5, 5);
  const b = cut(m, 2.5);
  assert.equal(b.loops.length, 2); near(b.area, 35); near(thicknessAt(b, 9, 2.5).t, 2);
  assert.equal(thicknessAt(b, 6, 2), null);
  const moved = cut(m, 102.5, Z, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 20, 0, 100, 1]);
  near(moved.bbox[0], 20); near(moved.area, 35);
  assert.equal(profileStats([cut(m, 50)]), null);
});

test('open and broken meshes draw what chains and never throw', () => {
  const m = mesh(); m.box(0, 0, 0, 10, 10, 10);
  const holed = { pos: m.pos, idx: m.idx.slice(6) };            // one side wall missing
  const b = cut(holed, 5);
  assert.equal(b.loops.length, 0); assert.equal(b.open.length, 1); assert.equal(thinnestWall([b]), null); assert.equal(thicknessAt(b, 5, 5), null);
  const junk = cut({ pos: [0, 0, 0, NaN, 1, 1, 1, 0, 1], idx: [0, 1, 2, 2, 2, 2, 0, 9, 1] }, 0.5);
  assert.ok(Array.isArray(junk.loops));
});

test('lasso polygon: inside, outline crossing, concave loop, simplify', () => {
  const t = polygonTester([[0, 0], [100, 0], [100, 100], [60, 100], [50, 20], [40, 100], [0, 100]]);   // notch from below
  assert.ok(t.has(10, 50)); assert.ok(t.has(90, 50)); assert.ok(!t.has(50, 60)); assert.ok(!t.has(120, 50));
  assert.ok(t.crosses(10, 60, 90, 60)); assert.ok(!t.crosses(10, 10, 90, 10));
  assert.equal(simplifyPath([[0, 0], [1, 0], [2, 0], [5, 0], [6, 0]], 3).length, 2);
});

test('lasso occlusion: covered, in front, on the surface, cut away', () => {
  const o = occluder(200, 200);
  o.add(0, 0, 10, 1, 100, 0, 10, 1, 0, 100, 10, 1);
  assert.ok(o.hidden(20, 20, 12, 0.02)); assert.ok(!o.hidden(20, 20, 9, 0.02)); assert.ok(!o.hidden(20, 20, 10, 0.02)); assert.ok(!o.hidden(150, 150, 99, 0.02));
  const c = occluder(200, 200); c.add(0, 0, 10, -1, 100, 0, 10, -1, 0, 100, 10, 1);      // only the corner near (0, 100) is kept
  assert.ok(!c.hidden(20, 20, 12, 0.02)); assert.ok(c.hidden(5, 90, 12, 0.02));
});

test('lasso selection rules: replace, Shift adds, one instance, cap, empty', () => {
  const sec = { kind: 'section' }, f = (id, inst, size = 1) => ({ sel: { kind: 'face', id, inst }, size });
  const found = [f(1, 7), f(2, 7), f(3, 9)];
  const a = mergeLasso([sec, { kind: 'face', id: 5, inst: 9 }], found, { asm: true });
  assert.deepEqual(a.selection.map(s => s.id), [undefined, 1, 2]); assert.equal(a.inst, 7);
  const b = mergeLasso([sec, { kind: 'face', id: 5, inst: 9 }], found, { asm: true, shift: true });
  assert.deepEqual(b.selection.map(s => s.id), [undefined, 5, 3]); assert.equal(b.inst, 9);
  const kept = [{ kind: 'part', inst: 3 }, { kind: 'face', id: 5, inst: 4 }];      // Shift keeps any mix of types and instances
  const d = mergeLasso(kept, found, { asm: true, shift: true });
  assert.deepEqual(d.selection.slice(0, 2), kept); assert.equal(d.inst, 7); assert.equal(d.selection.length, 4);
  const many = Array.from({ length: 47 }, (_, i) => ({ sel: { kind: 'edge', id: i }, size: i }));
  const c = mergeLasso([], many, {});
  assert.equal(c.selection.length, 40); assert.equal(c.left, 7); assert.equal(c.selection[0].id, 46);
  assert.deepEqual(mergeLasso([sec, { kind: 'face', id: 1 }], [], {}).selection, [sec]);
  assert.equal(mergeLasso([sec, { kind: 'face', id: 1 }], [], { shift: true }).selection.length, 2);
  const p = mergeLasso([{ kind: 'part', inst: 3 }], [{ sel: { kind: 'part', inst: 4 }, size: 1 }], { asm: true, mode: 'part', shift: true });
  assert.equal(p.selection.length, 2);
});
