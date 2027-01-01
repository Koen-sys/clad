// SolidWorks-style navigation for the 3D viewport (replaces OrbitControls).
// Mouse: middle-drag orbit, Ctrl+middle pan, Shift+middle zoom, Alt+middle roll, wheel zooms to the cursor,
// middle-click sets the rotation centre. Keys: arrows rotate, Ctrl+1..8 views, F fit, Space view popup.
// Trackpad mode: left-drag on empty space rotates, Shift+left-drag pans, two-finger scroll zooms.
import * as THREE from 'three';

const V = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
const RAD = Math.PI / 180;
const VIEWS = {
  front: { dir: [0, -1, 0], up: [0, 0, 1], label: 'Front', key: 1 },
  back: { dir: [0, 1, 0], up: [0, 0, 1], label: 'Back', key: 2 },
  left: { dir: [-1, 0, 0], up: [0, 0, 1], label: 'Left', key: 3 },
  right: { dir: [1, 0, 0], up: [0, 0, 1], label: 'Right', key: 4 },
  top: { dir: [0, 0, 1], up: [0, 1, 0], label: 'Top', key: 5 },
  bottom: { dir: [0, 0, -1], up: [0, -1, 0], label: 'Bottom', key: 6 },
  iso: { dir: [1, -1.2, 0.9], up: [0, 0, 1], label: 'Isometric', key: 7 },
  normal: { dir: null, up: [0, 0, 1], label: 'Normal to', key: 8 },
};
const ease = t => t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
const store = { get: k => { try { return localStorage.getItem(k); } catch { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch {} } };

export class Nav {
  constructor(camera, canvas, viewport, hooks = {}) {
    Object.assign(this, { camera, canvas, viewport, hooks });
    this.target = V(); this.pivot = null; this.center = V(); this.diag = 100;
    this.enabled = true; this.anim = null; this.drag = null; this.markerUntil = 0;
    this.mode = store.get('clad.nav') === 'trackpad' ? 'trackpad' : 'sw';
    this.reverse = store.get('clad.wheelRev') === '1';
    this.buildUi();
    const c = canvas;
    c.addEventListener('pointerdown', e => this.down(e));
    // middle-drag pans/orbits everywhere on the viewport, also when it starts over an overlay (pin, label, gizmo, hint);
    // the canvas captures the pointer, so move/up arrive there
    viewport.addEventListener('pointerdown', e => { if (e.button === 1 && e.target !== c && !e.target.closest('.navhelp,.viewpop,#measpanel,.secchip,.ctxmenu,input,select,textarea,button')) this.down(e); }, true);
    c.addEventListener('pointermove', e => this.move(e));
    c.addEventListener('pointerup', e => this.up(e));
    c.addEventListener('pointercancel', e => this.up(e));
    c.addEventListener('mousedown', e => { if (e.button === 1) e.preventDefault(); });
    c.addEventListener('contextmenu', e => { if ((e.buttons & 2) || performance.now() - (this.rPanned || 0) < 400) e.preventDefault(); });   // no browser menu after a right-drag (or while it is held)
    c.addEventListener('auxclick', e => { if (e.button === 1) e.preventDefault(); });
    viewport.addEventListener('wheel', e => { if (!e.target.closest('.navhelp,.viewpop,#measpanel,.secchip,.ctxmenu')) this.wheel(e); }, { passive: false });
    addEventListener('keydown', e => this.key(e));
  }

  // ---- state helpers
  get dist() { return this.camera.position.distanceTo(this.target); }
  setBounds(center, diag) { this.center.copy(center); this.diag = diag || 100; }
  rotCenter() { return this.pivot || this.center; }
  set(position, target, up) {
    this.anim = null; this.camera.position.copy(position); this.target.copy(target);
    if (up) this.camera.up.copy(up);
    this.camera.lookAt(this.target); this.camera.updateMatrixWorld();
  }
  state() { return { pos: this.camera.position.clone(), q: this.camera.quaternion.clone(), target: this.target.clone() }; }
  applyState(s) {
    const c = this.camera; c.quaternion.copy(s.q); this.target.copy(s.target);
    c.position.copy(s.pos); c.up.set(0, 1, 0).applyQuaternion(s.q); c.updateMatrixWorld();
  }
  animateTo(s, ms = 250) {
    if (!ms || matchMedia('(prefers-reduced-motion: reduce)').matches && ms > 0 && false) { this.applyState(s); return; }
    this.anim = { t0: performance.now(), ms, from: this.state(), to: s, d0: this.dist, d1: s.pos.distanceTo(s.target) };
  }
  step() {
    const a = this.anim; if (!a) return;
    const k = Math.min(1, (performance.now() - a.t0) / a.ms), e = ease(k);
    const q = a.from.q.clone().slerp(a.to.q, e), t = a.from.target.clone().lerp(a.to.target, e);
    const d = a.d0 + (a.d1 - a.d0) * e;
    const back = V(0, 0, 1).applyQuaternion(q);
    this.applyState({ q, target: t, pos: t.clone().addScaledVector(back, d) });
    if (k >= 1) this.anim = null;
  }
  // called every frame by the render loop
  update() {
    this.step();
    const cam = this.camera, d = this.dist, far = d + this.diag * 4;
    const near = Math.max(this.diag * 0.0002, d * 0.01);
    if (Math.abs(cam.near - near) > near * 0.05 || Math.abs(cam.far - far) > far * 0.05) { cam.near = near; cam.far = far; cam.updateProjectionMatrix(); }
    this.drawMarker();
  }

  // rotate about the rotation centre by a world quaternion
  rotated(q) {
    const c = this.rotCenter(), s = this.state();
    s.pos.sub(c).applyQuaternion(q).add(c); s.target.sub(c).applyQuaternion(q).add(c); s.q.premultiply(q);
    return s;
  }
  axes() {
    const q = this.camera.quaternion;
    return { right: V(1, 0, 0).applyQuaternion(q), up: V(0, 1, 0).applyQuaternion(q), back: V(0, 0, 1).applyQuaternion(q) };
  }
  rotateBy(yaw, pitch, roll, animate) {
    const ax = this.axes(), q = new THREE.Quaternion();
    // yaw about the view-up axis, pitch about the view-right axis, roll about the view direction
    q.multiply(new THREE.Quaternion().setFromAxisAngle(ax.up, yaw));
    q.multiply(new THREE.Quaternion().setFromAxisAngle(ax.right, pitch));
    q.multiply(new THREE.Quaternion().setFromAxisAngle(ax.back, roll));
    const s = this.rotated(q);
    animate ? this.animateTo(s, 160) : (this.anim = null, this.applyState(s));
  }
  panBy(dx, dy, animate) {     // pixels
    const ax = this.axes(), h = this.canvas.clientHeight || 1;
    const k = 2 * this.dist * Math.tan(this.camera.fov * RAD / 2) / h;
    const v = V().addScaledVector(ax.right, -dx * k).addScaledVector(ax.up, dy * k);
    const s = this.state(); s.pos.add(v); s.target.add(v);
    animate ? this.animateTo(s, 120) : (this.anim = null, this.applyState(s));
  }
  // dolly about a world point (keeps that point fixed on screen); f < 1 zooms in
  zoomAt(point, f, moveTarget = true) {
    const d = this.dist, nd = Math.min(this.diag * 40, Math.max(this.diag * 0.002, d * f)), ff = nd / d;
    const s = this.state();
    s.pos.sub(point).multiplyScalar(ff).add(point);
    if (moveTarget) s.target.sub(point).multiplyScalar(ff).add(point);
    else { const back = V(0, 0, 1).applyQuaternion(s.q); s.pos.copy(s.target).addScaledVector(back, nd); }
    this.anim = null; this.applyState(s);
  }
  pointUnder(ev) {
    const p = this.hooks.surfacePoint?.(ev);
    if (p) return p;
    const r = this.canvas.getBoundingClientRect(), ndc = new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
    const ray = new THREE.Raycaster(); ray.setFromCamera(ndc, this.camera);
    const n = V(0, 0, -1).applyQuaternion(this.camera.quaternion), pl = new THREE.Plane().setFromNormalAndCoplanarPoint(n, this.target);
    return ray.ray.intersectPlane(pl, V()) || this.target.clone();
  }

  // ---- views
  viewDist() { return this.diag * 1.6 / Math.min(1, (this.camera.aspect || 1) * 1.25); }   // a tall, narrow view steps back so the sides stay in it
  setView(name, { animate = true, center, normal } = {}) {
    const v = VIEWS[name]; if (!v) return;
    const c = (center || this.center).clone(), d = this.viewDist();
    let dir = v.dir ? V(...v.dir).normalize() : (normal ? normal.clone().normalize() : null);
    if (!dir) return false;
    let up = V(...v.up); if (Math.abs(dir.dot(up)) > 0.999) up = V(0, 1, 0);
    const m = new THREE.Matrix4().lookAt(c.clone().add(dir), c, up);
    const q = new THREE.Quaternion().setFromRotationMatrix(m);
    const s = { q, target: c, pos: c.clone().addScaledVector(dir, d) };
    animate ? this.animateTo(s, 250) : (this.anim = null, this.applyState(s));
    this.pivot = null; return true;
  }
  fit(animate = true) {
    const s = this.state(), back = V(0, 0, 1).applyQuaternion(s.q);
    s.target.copy(this.center); s.pos.copy(this.center).addScaledVector(back, this.viewDist());
    animate ? this.animateTo(s, 250) : (this.anim = null, this.applyState(s)); this.pivot = null;
  }
  face8() {   // Ctrl+8: normal to the selected face
    const f = this.hooks.selectedFace?.();
    if (f) this.setView('normal', { center: f.center, normal: f.normal });
    else this.hooks.toast?.('Select a planar face first (Ctrl+8 looks at it head-on)');
  }

  // ---- mouse
  down(e) {
    if (!this.enabled) return;
    this.hooks.onDown?.(e);
    let mode = null;
    if (e.button === 1) mode = 'mid';
    else if (e.button === 0 && this.mode === 'trackpad' && !this.hooks.leftBusy?.(e)) mode = 'left';
    else if (e.button === 2) mode = 'pan';     // right-drag pans in both modes
    if (!mode) return;
    this.drag = { mode, x: e.clientX, y: e.clientY, sx: e.clientX, sy: e.clientY, moved: false, id: e.pointerId };
    this.anim = null;
    try { this.canvas.setPointerCapture(e.pointerId); } catch {}
  }
  move(e) {
    const d = this.drag; if (!d || e.pointerId !== d.id) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y; d.x = e.clientX; d.y = e.clientY;
    if (!d.moved && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) < 3) return;
    if (!d.moved && d.mode === 'pan') document.querySelectorAll('.ctxmenu').forEach(m => m.hidden = true);
    d.moved = true;
    const h = this.canvas.clientHeight || 1;
    let act = 'orbit';
    if (d.mode === 'mid') act = e.ctrlKey ? 'pan' : e.shiftKey ? 'zoom' : e.altKey ? 'roll' : 'orbit';
    else if (d.mode === 'left') act = e.shiftKey ? 'pan' : e.ctrlKey ? 'zoom' : 'orbit';
    else if (d.mode === 'pan') act = 'pan';
    if (act === 'orbit') { this.rotateBy(-dx * 2 * Math.PI / h, -dy * 2 * Math.PI / h, 0, false); this.markerUntil = performance.now() + 700; }
    else if (act === 'pan') this.panBy(dx, dy, false);
    else if (act === 'zoom') { this.zoomAt(this.target, Math.exp(dy * 0.006), false); }
    else if (act === 'roll') {
      const r = this.canvas.getBoundingClientRect(), cx = r.left + r.width / 2, cy = r.top + r.height / 2;
      const a1 = Math.atan2(e.clientY - dy - cy, e.clientX - dx - cx), a2 = Math.atan2(e.clientY - cy, e.clientX - cx);
      let da = a2 - a1; if (da > Math.PI) da -= 2 * Math.PI; if (da < -Math.PI) da += 2 * Math.PI;
      this.rotateBy(0, 0, -da, false); this.markerUntil = performance.now() + 700;
    }
    this.hooks.onMove?.();
  }
  up(e) {
    const d = this.drag; if (!d || e.pointerId !== d.id) return;
    this.drag = null; try { this.canvas.releasePointerCapture(e.pointerId); } catch {}
    if (d.mode === 'mid' && !d.moved) this.middleClick(e);
    if (d.mode === 'pan' && d.moved) this.rPanned = performance.now();
  }
  middleClick(e) {
    const p = this.hooks.pivotPoint?.(e);
    if (p) this.pivot = p.clone();
    else this.pivot = null;
    this.markerUntil = performance.now() + 1500;
  }
  wheel(e) {
    if (!this.enabled) return;
    e.preventDefault();
    let dy = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 100 : 1);
    if (this.mode === 'trackpad') dy = -dy * (e.ctrlKey ? 2.5 : 1);      // scroll up / pinch out zooms in
    if (this.reverse) dy = -dy;
    // SolidWorks (default): rolling the wheel towards you (deltaY > 0) zooms in
    const f = Math.exp(-Math.max(-300, Math.min(300, dy)) * 0.0016);
    this.zoomAt(this.pointUnder(e), f, true);
    this.hooks.onMove?.();
  }

  // ---- keys
  key(e) {
    if (!this.enabled || /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '') || document.activeElement?.isContentEditable) return;
    if (this.hooks.active && !this.hooks.active()) return;
    const k = e.key;
    if (k === ' ' || k === 'Spacebar') { e.preventDefault(); this.togglePopup(); return; }
    if (this.popup && !this.popup.hidden && k === 'Escape') { this.popup.hidden = true; return; }
    if (e.ctrlKey && /^[1-8]$/.test(k)) {
      e.preventDefault();
      const name = Object.keys(VIEWS).find(n => VIEWS[n].key === +k);
      name === 'normal' ? this.face8() : this.setView(name); return;
    }
    if (!e.ctrlKey && !e.metaKey && !e.altKey && k.toLowerCase() === 'f') { this.fit(); return; }
    const arrow = { ArrowLeft: [1, 0], ArrowRight: [-1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[k];
    if (!arrow) return;
    e.preventDefault();
    if (e.ctrlKey) { const s = this.canvas.clientHeight * 0.06; this.panBy(-arrow[0] * s, -arrow[1] * s, true); return; }
    if (e.altKey) { if (arrow[0]) this.rotateBy(0, 0, arrow[0] * -15 * RAD, true); return; }
    const a = (e.shiftKey ? 90 : 15) * RAD;
    this.rotateBy(arrow[0] * a, arrow[1] * -a * -1, 0, true);
    this.markerUntil = performance.now() + 700;
  }

  // ---- UI: rotation centre marker, view popup, help
  buildUi() {
    const vp = this.viewport, h = (cls, html, tag = 'div') => { const el = document.createElement(tag); el.className = cls; el.innerHTML = html; vp.appendChild(el); return el; };
    this.popup = h('viewpop', Object.keys(VIEWS).map(n => `<button data-v="${n}" title="Ctrl+${VIEWS[n].key}"><b>${VIEWS[n].key}</b>${VIEWS[n].label}</button>`).join('')); this.popup.hidden = true;
    this.popup.onclick = e => { const b = e.target.closest('[data-v]'); if (!b) return; b.dataset.v === 'normal' ? this.face8() : this.setView(b.dataset.v); this.popup.hidden = true; };
    this.helpBtn = h('navhelp-btn', '?', 'button'); this.helpBtn.title = 'Navigation help';
    this.help = h('navhelp', `
      <h4>Navigation</h4>
      <label>Mode <select data-k="mode"><option value="sw">SolidWorks (default)</option><option value="trackpad">Trackpad</option></select></label>
      <label class="chk"><input type="checkbox" data-k="rev"> Reverse wheel zoom</label>
      <div class="navkeys sw-only"><b>Middle-drag</b><span>Rotate</span><b>Ctrl + middle-drag</b><span>Pan</span><b>Shift + middle-drag</b><span>Zoom</span>
        <b>Alt + middle-drag</b><span>Roll</span><b>Wheel</b><span>Zoom to cursor</span><b>Middle-click</b><span>Set rotation centre (empty space resets)</span>
        <b>Right-drag</b><span>Pan</span>
        <b>Left-click</b><span>Select</span>
        <b>Left-drag</b><span>Lasso select (assembly: start on empty space)</span><b>L, then drag</b><span>Lasso, may start on a part (Shift adds, Esc cancels)</span></div>
      <div class="navkeys tp-only"><b>Left-drag (empty space)</b><span>Rotate</span><b>Shift + left-drag</b><span>Pan</span><b>Two-finger scroll</b><span>Zoom</span>
        <b>Right-drag</b><span>Pan</span><b>Middle-drag</b><span>Rotate (if you have it)</span>
        <b>L, then left-drag</b><span>Lasso select (Shift adds, Esc cancels)</span></div>
      <div class="navkeys"><b>Arrows</b><span>Rotate 15° (Shift: 90°)</span><b>Alt + Left/Right</b><span>Roll 15°</span><b>Ctrl + arrows</b><span>Pan</span>
        <b>F</b><span>Zoom to fit</span><b>Ctrl+1 … 8</b><span>Front, back, left, right, top, bottom, isometric, normal to face</span>
        <b>Space</b><span>View orientation popup</span><b>1 … 5</b><span>Select faces, edges, vertices, points, whole parts (Shift adds)</span><b>S</b><span>Section on/off</span><b>C</b><span>Snip: draw a box, screenshot to the chat</span><b>T</b><span>Move triad (assembly)</span><b>Drag a part</b><span>Move it (assembly)</span><b>Double-click</b><span>Open the part (assembly)</span><b>Ctrl+Z</b><span>Undo last move</span></div>`);
    this.help.hidden = true;
    const sync = () => {
      this.help.querySelector('[data-k=mode]').value = this.mode; this.help.querySelector('[data-k=rev]').checked = this.reverse;
      this.help.classList.toggle('tp', this.mode === 'trackpad');
    };
    sync();
    this.helpBtn.onclick = () => { this.help.hidden = !this.help.hidden; sync(); };
    this.help.querySelector('[data-k=mode]').onchange = e => { this.mode = e.target.value; store.set('clad.nav', this.mode); sync(); };
    this.help.querySelector('[data-k=rev]').onchange = e => { this.reverse = e.target.checked; store.set('clad.wheelRev', this.reverse ? '1' : '0'); };
    addEventListener('pointerdown', e => { if (!this.help.hidden && !e.target.closest('.navhelp,.navhelp-btn')) this.help.hidden = true; });
  }
  togglePopup() { this.popup.hidden = !this.popup.hidden; }
  drawMarker() {}   // the rotation-centre dot was removed on purpose; the pivot itself still works
}
