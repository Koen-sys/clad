// Skip needless drawing work.
import * as THREE from 'three';

// A shader recompile is only needed when the number of clipping planes changes; the plane itself is a uniform.
export function setPlanes(material, planes) {
  if ((material.clippingPlanes?.length || 0) !== planes.length) material.needsUpdate = true;
  material.clippingPlanes = planes;
}

// Hide instances smaller than about a pixel for one draw. Returns the function that shows them again (picking and the
// snapshots see every instance). heightPx: height of the drawing buffer.
const c = new THREE.Vector3();
export function hideTiny(recs, camera, heightPx) {
  const hidden = [], k = heightPx / Math.tan(camera.fov * Math.PI / 360), e = camera.matrixWorldInverse.elements;
  for (const r of recs) {
    if (!r.group.visible) continue;
    if (!r.geo.boundingSphere) r.geo.computeBoundingSphere();
    const s = r.geo.boundingSphere, W = r.group.matrixWorld;
    c.copy(s.center).applyMatrix4(W);
    const radius = s.radius * W.getMaxScaleOnAxis(), depth = -(e[2] * c.x + e[6] * c.y + e[10] * c.z + e[14]) - radius;
    if (depth > 0 && radius * k < depth) { r.group.visible = false; hidden.push(r.group); }       // diameter on screen < 1 px
  }
  return () => { for (const g of hidden) g.visible = true; };
}
