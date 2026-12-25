// Render on demand. The page (app.js, sim.js, gen.js) keeps its rAF loop and asks due() whether what is on screen can have changed. Three nets:
// any input or resize; a snapshot of everything drawable (camera, transforms, visibility, geometry and attribute versions,
// material values, the section plane, the caller's state for the HTML overlays); and a slow safety redraw.
export function createFrames({ renderer, scene, camera, canvas, plane, state = () => '', settle, twoPass }) {
  let dirty = true, frame = -1, drawnAt = 0, settled = true, key = '';
  let cur = new Float64Array(4096), old = new Float64Array(4096), n = 0, oldN = -1;
  const invalidate = () => { dirty = true; };
  for (const t of ['pointerdown', 'pointermove', 'pointerup', 'pointercancel', 'pointerout', 'wheel', 'keydown', 'keyup', 'dblclick', 'contextmenu', 'drop', 'resize', 'focus', 'blur'])
    addEventListener(t, invalidate, { capture: true, passive: true });
  document.addEventListener('visibilitychange', invalidate);
  canvas.addEventListener('webglcontextrestored', invalidate);
  new ResizeObserver(invalidate).observe(canvas.parentElement);      // setSize clears the canvas, even at the same size

  const put = v => {
    if (n === cur.length) { const c = new Float64Array(n * 2); c.set(cur); cur = c; const o = new Float64Array(n * 2); o.set(old); old = o; }
    cur[n++] = v;
  };
  const matrix = m => { const e = m.elements; for (let i = 0; i < 16; i++) put(e[i]); };
  const color = c => { if (c) { put(c.r); put(c.g); put(c.b); } };
  const version = a => { if (a) put(a.isInterleavedBufferAttribute ? a.data.version : a.version); };
  function walk(o) {
    if (!o.visible) return;
    const m = o.material, g = o.geometry;
    if (m && g) {
      const a = g.attributes;
      put(o.id); put(o.renderOrder); matrix(o.matrixWorld);
      if (!o.userData.lod) {     // edge detail is chosen during the draw itself (edges.js)
        put(g.id); version(g.index); version(a.position); version(a.color); version(a.instanceStart); put(g.drawRange.count);
      }
      // three.js draws a transparent double sided material in two passes and raises its version on every render: with twoPass
      // that version is left out, or each draw would ask for the next one
      put(m.id); put(twoPass && m.transparent && m.side === 2 && !m.forceSinglePass ? 0 : m.version); put(+m.visible); put(m.opacity); put(+m.depthTest); put(m.side); put(m.linewidth || 0); put(m.size || 0);
      color(m.color); color(m.emissive); put(m.emissiveIntensity || 0); put(m.clippingPlanes?.length || 0);
      if (m.uniforms?.uK) put(m.uniforms.uK.value);       // the working glow breathes
    }
    const c = o.children; for (let i = 0; i < c.length; i++) walk(c[i]);
  }
  function changed() {
    scene.updateMatrixWorld();
    n = 0;
    put(canvas.width); put(canvas.height); put(canvas.clientWidth); put(canvas.clientHeight);
    matrix(camera.matrixWorld); matrix(camera.projectionMatrix);
    if (plane) { put(plane.normal.x); put(plane.normal.y); put(plane.normal.z); put(plane.constant); }
    color(scene.background);
    walk(scene);
    let diff = n !== oldN;
    for (let i = 0; !diff && i < n; i++) diff = cur[i] !== old[i];
    const t = cur; cur = old; old = t; oldN = n;
    const k = state(); if (k !== key) { key = k; diff = true; }
    return diff;
  }

  const api = {
    safetyMs: 1000, invalidate, drawn: 0, skipped: 0,
    due() {
      const now = performance.now();
      const diff = changed();           // always taken, so that it stays current
      const go = diff || dirty || renderer.info.render.frame !== frame /* someone else drew, e.g. a snapshot */ || now - drawnAt >= api.safetyMs;
      if (!go) {
        api.skipped++;
        if (!settled && now - drawnAt > 300) { settled = true; settle?.(); }      // throttled work in the overlays (pin occlusion)
      }
      return go;
    },
    done() { dirty = false; settled = false; drawnAt = performance.now(); frame = renderer.info.render.frame; api.drawn++; },
  };
  globalThis.CLAD_FRAMES = api;          // for tests and benchmarks
  return api;
}
