// web/bvh.js against three.js's own triangle loop (which is the brute force): same hits, same order, same numbers.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as THREE from '../web/vendor/three.core.js';
import { accelerate, buildNow, bvhPending, candidates, treeOf } from '../web/bvh.js';

let seed = 7;
const rnd = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
const R = (a = 1) => (rnd() - 0.5) * 2 * a;
const flat = hits => hits.map(h => [h.distance, h.faceIndex, ...h.point.toArray(), ...h.face.normal.toArray(), h.face.a, h.face.b, h.face.c]);

function geometry(pos, idx) {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pos), 3));
  g.setIndex(new THREE.BufferAttribute(new Uint32Array(idx), 1));
  return g;
}
const soup = (n, size, tri = 8) => {
  const pos = [], idx = [];
  for (let t = 0; t < n; t++) {
    const c = [R(size), R(size), R(size)];
    for (let k = 0; k < 3; k++) { pos.push(...c.map(v => v + R(tri))); idx.push(t * 3 + k); }
  }
  return geometry(pos, idx);
};
// flat grid in z = 0: shared edges and vertices, so rays through them hit several triangles at one distance
const grid = n => {
  const pos = [], idx = [];
  for (let y = 0; y <= n; y++) for (let x = 0; x <= n; x++) pos.push(x, y, 0);
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) { const a = y * (n + 1) + x; idx.push(a, a + 1, a + n + 2, a, a + n + 2, a + n + 1); }
  return geometry(pos, idx);
};
const degenerate = () => {
  const g = grid(12), p = g.attributes.position.array, idx = [...g.index.array];
  idx.push(0, 0, 0, 1, 2, 3, 5, 5, 9);                       // point, collinear, two equal corners
  for (let i = 0; i < 40; i++) idx.push(14, 14, 14);          // many identical centres
  idx.push(...idx.slice(0, 30));                              // duplicated triangles
  return geometry([...p], idx);
};

function compare(geo, targets, { rays = 600, clip = false } = {}) {
  let hits = 0;
  for (const side of [THREE.FrontSide, THREE.BackSide, THREE.DoubleSide]) {
    const plain = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ side }));
    const fast = accelerate(new THREE.Mesh(geo, plain.material));
    buildNow(geo);
    for (const m of [plain, fast]) {
      m.position.set(3, -2, 5); m.rotation.set(0.3, -0.7, 1.1); m.scale.set(1.5, 1, 0.75); m.updateMatrixWorld(true);
      if (side === THREE.DoubleSide) { m.position.set(0, 0, 0); m.rotation.set(0, 0, 0); m.scale.set(1, 1, 1); m.updateMatrixWorld(true); }   // axis-aligned rays stay exact
    }
    for (let i = 0; i < rays; i++) {
      const to = targets(i).applyMatrix4(plain.matrixWorld);
      const dir = i % 4 === 0 ? new THREE.Vector3().setComponent(i % 3, i % 8 ? 1 : -1) : new THREE.Vector3(R(), R(), R()).normalize();
      const from = to.clone().addScaledVector(dir, -(5 + rnd() * 300));
      const ray = new THREE.Raycaster(from, dir);
      if (i % 5 === 0) { ray.near = 4; ray.far = from.distanceTo(to); }       // far exactly at the target
      const a = flat(ray.intersectObject(plain, false)), b = flat(ray.intersectObject(fast, false));
      assert.deepStrictEqual(b, a, `side ${side} ray ${i}`);
      hits += a.length;
    }
  }
  assert.deepStrictEqual(geo.drawRange, { start: 0, count: Infinity });
  return hits;
}
const onTriangle = geo => () => {
  const p = geo.attributes.position, i = Math.floor(rnd() * geo.index.count / 3) * 3;
  const [a, b, c] = [0, 1, 2].map(k => new THREE.Vector3().fromBufferAttribute(p, geo.index.getX(i + k)));
  const u = rnd(), v = rnd() * (1 - u);
  return a.multiplyScalar(1 - u - v).addScaledVector(b, u).addScaledVector(c, v);
};

test('random triangle soups', () => {
  for (const [n, size] of [[1, 1], [9, 5], [300, 50], [4000, 100]]) { const g = soup(n, size); assert.ok(compare(g, onTriangle(g)) > 0); }
});
test('rays through shared edges and vertices of a flat grid', () => {
  const g = grid(20);
  assert.ok(compare(g, i => new THREE.Vector3(Math.floor(rnd() * 21), i % 2 ? Math.floor(rnd() * 21) : rnd() * 20, 0)) > 100);
});
test('degenerate, collinear and duplicated triangles', () => {
  const g = degenerate();
  assert.ok(compare(g, i => new THREE.Vector3(Math.floor(rnd() * 13), Math.floor(rnd() * 25) / 2, 0)) > 100);
});
test('slivers, from almost flat to merely thin, with rays along their lines', () => {
  for (const off of [0, 1e-7, 1e-5, 1e-3, 1e-1]) {
    const pos = [], idx = [], lines = [];
    for (let t = 0; t < 120; t++) {
      const a = new THREE.Vector3(R(40), R(40), R(40)), d = new THREE.Vector3(R(), R(), R()).normalize().multiplyScalar(6);
      const b = a.clone().add(d), c = a.clone().addScaledVector(d, 0.4).add(new THREE.Vector3(R(off), R(off), R(off)));
      pos.push(...a.toArray(), ...b.toArray(), ...c.toArray()); idx.push(t * 3, t * 3 + 1, t * 3 + 2); lines.push([a, d]);
    }
    compare(geometry(pos, idx), i => lines[i % lines.length][0].clone().addScaledVector(lines[i % lines.length][1], R(4)));
  }
});
test('the tree prunes, and lists triangles ascending', () => {
  const g = soup(20000, 500, 3);
  buildNow(g);
  const list = candidates(treeOf(g), new THREE.Ray(new THREE.Vector3(1, 2, 1000), new THREE.Vector3(0, 0, -1)));
  assert.ok(list.length < 400, `${list.length} of 20000`);
  assert.deepStrictEqual(list, [...list].sort((a, b) => a - b));
});
test('the first ray is answered by three.js, the tree is then built in slices, one for both geometries', async () => {
  const a = soup(30000, 100), b = new THREE.BufferGeometry();
  b.setAttribute('position', a.attributes.position); b.setIndex(a.index);
  const ray = new THREE.Raycaster(new THREE.Vector3(0, 0, 500), new THREE.Vector3(0, 0, -1)), mat = new THREE.MeshBasicMaterial({ side: THREE.DoubleSide });
  const first = flat(ray.intersectObject(accelerate(new THREE.Mesh(a, mat)), false));
  assert.equal(treeOf(a), null); assert.equal(bvhPending(), 1);
  while (bvhPending()) await new Promise(r => setTimeout(r, 1));
  assert.equal(treeOf(b), treeOf(a));
  assert.deepStrictEqual(flat(ray.intersectObject(accelerate(new THREE.Mesh(b, mat)), false)), first);
});
