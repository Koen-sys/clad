// Screen-space candidates for edge and vertex picking in the assembly: the same arithmetic as before, on scratch vectors,
// and instances whose projected bounding box is farther from the cursor than the tolerance are skipped.
import * as THREE from 'three';

const boxes = new WeakMap();        // mesh data -> box of its edge points and vertices (local)
function boxOf(mesh) {
  let b = boxes.get(mesh);
  if (!b) {
    b = new THREE.Box3(); const v = new THREE.Vector3();
    for (const x of mesh.vertices) b.expandByPoint(v.set(x.pos[0], x.pos[1], x.pos[2]));
    for (const e of mesh.edges) for (const p of e.points) b.expandByPoint(v.set(p[0], p[1], p[2]));
    boxes.set(mesh, b);
  }
  return b;
}
const A = new THREE.Vector3(), B = new THREE.Vector3(), P = new THREE.Vector3(), Q = new THREE.Vector3();
// Conservative: with every corner in front of the camera, every point of the box projects inside the corners' screen
// rectangle; with a corner behind it, the instance is kept.
function outOfReach(b, W, camera, rect, mx, my, lim) {
  if (b.isEmpty()) return true;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (let k = 0; k < 8; k++) {
    P.set(k & 1 ? b.max.x : b.min.x, k & 2 ? b.max.y : b.min.y, k & 4 ? b.max.z : b.min.z).applyMatrix4(W).applyMatrix4(camera.matrixWorldInverse);
    if (!(P.z < -1e-6)) return false;
    P.applyMatrix4(camera.projectionMatrix);
    const x = (P.x + 1) / 2 * rect.width, y = (1 - P.y) / 2 * rect.height;
    if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
  }
  return Math.hypot(Math.max(x0 - mx, 0, mx - x1), Math.max(y0 - my, 0, my - y1)) > lim + 0.5;
}

export function screenCandidates(cand, r, mode, camera, rect, mx, my, lim, plane) {
  const W = r.group.matrixWorld;
  if (outOfReach(boxOf(r.mesh), W, camera, rect, mx, my, lim)) return;
  let x = 0, y = 0, z = 0;          // screen position of the last projected point
  const world = (p, out) => out.set(p[0], p[1], p[2]).applyMatrix4(W);
  const seen = w => !plane || plane.distanceToPoint(w) >= -1e-6;
  const screen = w => { Q.copy(w).project(camera); x = (Q.x + 1) / 2 * rect.width; y = (1 - Q.y) / 2 * rect.height; z = Q.z; };
  if (mode === 'vertex') {
    for (const v of r.mesh.vertices) {
      if (!seen(world(v.pos, A))) continue;
      screen(A); if (z > 1) continue;
      const d = Math.hypot(x - mx, y - my); if (d < lim) cand.push({ d, best: v, rec: r, pt: v.pos, w: A.clone() });
    }
    return;
  }
  for (const e of r.mesh.edges) for (let i = 0; i < e.points.length - 1; i++) {
    const p = e.points[i], q = e.points[i + 1];
    world(p, A); world(q, B);
    if (!seen(A) && !seen(B)) continue;
    screen(A); const ax = x, ay = y, az = z;
    screen(B); if (az > 1 || z > 1) continue;
    const dx = x - ax, dy = y - ay, L2 = dx * dx + dy * dy;
    const t = L2 ? Math.max(0, Math.min(1, ((mx - ax) * dx + (my - ay) * dy) / L2)) : 0;
    const d = Math.hypot(ax + t * dx - mx, ay + t * dy - my);
    if (d < lim) cand.push({ d, best: e, rec: r, pt: p.map((v, k) => v + t * (q[k] - v)), w: A.clone().lerp(B, t) });
  }
}
