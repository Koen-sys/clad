// Render window (contract 21): a live preview of exactly the picture that will be rendered, its settings, the materials of the
// parts and the project's renders. Opens at render.html#/<project>. The camera, framing, floor, explode and tone maths below
// repeat server/render/scene.py and tone.py: change them together, or preview and result stop lining up.
import * as THREE from 'three';
import { Nav } from './nav.js';
import { loadMesh } from './meshload.js';
import { accelerate } from './bvh.js';
import { icon } from './icons.js';
import { clipPlan, cutPlane, supportPoints, boundsOf, CLIP_EXPLODE, CLIP_FPS } from './rendervideo.js';
import { inApp } from './appwindow.js';
import { ask } from './dialog.js';

// ---------------------------------------------------------------- the server's numbers (scene.py, store.py, tone.py)
const FOV_V = 24, MARGIN = 0.86, EXPLODE_K = 1.5, PART_COLOR = '#cfc8bf';
const STUDIO = { floor: '#d9dadd', sky: [0.92, 0.95, 1.0], gain: 1.639, boxes: 1.0 };
const LOOK = { light: STUDIO, transparent: STUDIO, dark: { floor: '#24272e', sky: [0.0144, 0.0168, 0.0232], gain: 1.537, boxes: 1.0 } };
const LIGHT = 4.827;
const SOFTBOXES = [[-50, 50, 3.2, 1.6, 62], [60, 25, 3.5, 2.5, 16], [180, 45, 3.2, 1.5, 34]];   // azimuth, elevation, distance, size, power
const VIEWS = { iso: [[1, -1.2, 0.9], [0, 0, 1]], front: [[0, -1, 0], [0, 0, 1]], right: [[1, 0, 0], [0, 0, 1]], top: [[0, 0, 1], [0, 1, 0]],
  back: [[0, 1, 0], [0, 0, 1]], left: [[-1, 0, 0], [0, 0, 1]], bottom: [[0, 0, -1], [0, -1, 0]] };
const SURFACE = { print: [0, 0.5], aluminium: [1, 0.38], steel: [1, 0.22], brass: [1, 0.28], rubber: [0, 0.85], glass: [0, 0], wood: [0, 0.6], black_plastic: [0, 0.4] };   // metallic, roughness
const POWER = 1.924, SATURATION = 1.05;
// by eye against real renders: the preview has no light blocked by the model itself, so it needs less than the render
const MODEL_LIGHT = 0.52, METAL_LIGHT = 0.9, FLOOR_LIGHT = 0.9;   // metals mirror the studio: little to block
const AGX_IN = [.842479062253094, .0784335999999992, .0792237451477643, .0423282422610123, .878468636469772, .0791661274605434, .0423756549057051, .0784336, .879142973793104];
const SIZE_NAMES = { small: 'Small', medium: 'Standard', large: 'Large', fullhd: 'Full HD', '4k': '4K' };
const MAX_SIDE = 3840, MIN_SIDE = 64, MAX_PIXELS = 3840 * 2160;
const FINAL = ['done', 'failed', 'cancelled'];
const CLIP_MAX = [1920, 1080], GIF_WIDTH = 640, GIF_SIZES = { gif640: [640, 400], gif480: [480, 300], gif320: [320, 200] };
const JOINTS = { slider: 'Slider', revolute: 'Hinge', cylindrical: 'Slide and turn', planar: 'Flat slide', ball: 'Ball joint' };
const CLIP_NAMES = { spin: 'Turntable', explode: 'Exploded view', motion: 'Moving parts', cut: 'Cut through' };

// ---------------------------------------------------------------- helpers
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : s;
let toastT;
function toast(msg, err = true) {
  const t = $('#toast'); t.textContent = msg; t.className = err ? '' : 'ok'; t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, err ? 8000 : 3500);
}
async function api(path, opt = {}) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, cache: 'no-store', ...opt,
    body: opt.body && typeof opt.body !== 'string' ? JSON.stringify(opt.body) : opt.body });
  if (r.status === 401) { $('#login-ov').hidden = false; throw new Error('login required'); }
  const data = (r.headers.get('content-type') || '').includes('json') && r.status !== 204 ? await r.json() : null;
  if (!r.ok) {
    const e = new Error(r.status === 403 ? 'You are not allowed to change this project (read only).'
      : typeof data?.detail === 'string' ? data.detail : r.statusText);
    e.status = r.status; throw e;
  }
  return data;
}
// "about 6 minutes"
const human = s => s < 10 ? 'a few seconds' : s < 50 ? `about ${Math.round(s / 5) * 5} seconds` : s < 90 ? 'about a minute'
  : s < 3600 ? `about ${Math.round(s / 60)} minutes` : `about ${(s / 3600).toFixed(1)} hours`;
const duration = s => s < 90 ? `${Math.max(1, Math.round(s))} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;

// ---------------------------------------------------------------- state
const slug = decodeURIComponent(location.hash.replace(/^#\/?/, '').split('/')[0] || '');
const P = `/api/projects/${encodeURIComponent(slug)}`;
const S = {
  project: null, status: null, mats: new Map(), target: '', view: { name: 'iso' }, viewerCam: null, look: 'light', sizeKey: 'medium',
  width: 1600, height: 1000, explode: 0, quality: 'standard', items: [], sig: '', sel: new Set(), anchor: null, tab: 'materials', renders: [], loading: false,
  // video: what moves. `other` keeps the size, look and explode of the kind that is not shown
  kind: 'image', type: 'spin', seconds: 4, format: 'mp4', together: false, mates: [], off: new Set(), motion: null, motionErr: '',
  vcut: { axis: 'x', flip: false }, cut: { axis: '', at: null, flip: false }, k: 0, playing: false, plan: null, shapes: [],
  other: { sizeKey: 'small', width: 960, height: 600, look: 'light', explode: CLIP_EXPLODE },
};

// ---------------------------------------------------------------- three.js
THREE.Object3D.DEFAULT_UP.set(0, 0, 1);
const invOut = new THREE.Matrix3().set(...AGX_IN).invert();
const glMat = a => `mat3(${a.map(v => v.toFixed(12)).join(',')})`;          // column-major
// tone.py's curve. three.js encodes the result to sRGB afterwards, so it is decoded here once.
THREE.ShaderChunk.tonemapping_pars_fragment = THREE.ShaderChunk.tonemapping_pars_fragment.replace(/vec3 CustomToneMapping\( vec3 color \) \{ return color; \}/,
  `vec3 CustomToneMapping( vec3 color ) {
    vec3 x = max(${glMat(new THREE.Matrix3().set(...AGX_IN).elements)} * color, vec3(1e-10));
    vec3 c = clamp((log2(x) + 12.47393) / (4.026069 + 12.47393), 0.0, 1.0);
    c = ((((((15.5 * c - 40.14) * c + 31.96) * c - 6.868) * c + 0.4298) * c + 0.1191) * c - 0.00232);
    c = pow(clamp(c, 0.0, 1.0), vec3(${POWER}));
    float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
    c = clamp(${glMat(invOut.elements)} * (l + ${SATURATION} * (c - l)), 0.0, 1.0);
    return mix(pow((c + 0.055) / 1.055, vec3(2.4)), c / 12.92, vec3(lessThanEqual(c, vec3(0.04045))));
  }`);
function agx(rgb) {                                   // the same curve for the background colour
  const mul = (m, v) => [0, 1, 2].map(r => m[3 * r] * v[0] + m[3 * r + 1] * v[1] + m[3 * r + 2] * v[2]);
  const c = mul(AGX_IN, rgb).map(x => {
    const t = Math.min(1, Math.max(0, (Math.log2(Math.max(x, 1e-10)) + 12.47393) / (4.026069 + 12.47393)));
    const y = ((((((15.5 * t - 40.14) * t + 31.96) * t - 6.868) * t + .4298) * t + .1191) * t - .00232);
    return Math.min(1, Math.max(0, y)) ** POWER;
  });
  const l = .2126 * c[0] + .7152 * c[1] + .0722 * c[2], e = invOut.elements;
  const s = c.map(v => l + SATURATION * (v - l));
  return [0, 1, 2].map(r => Math.min(1, Math.max(0, e[r] * s[0] + e[r + 3] * s[1] + e[r + 6] * s[2])));
}

const canvas = $('#rc'), stage = $('#stage'), frameEl = $('#frame');
let renderer = null;
try { renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: true }); }
catch { $('#engine').textContent = 'This browser cannot show 3D (WebGL is not available), so there is no preview.'; $('#engine').hidden = false; }
if (renderer) {
  renderer.setPixelRatio(Math.min(2, devicePixelRatio));
  renderer.toneMapping = THREE.CustomToneMapping;
  renderer.localClippingEnabled = true;
}
// the cut: what lies on the far side of this plane is not drawn (the server also closes the cut faces)
const clipPlane = new THREE.Plane(), clipPlanes = [clipPlane];
let cutting = false;
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(FOV_V, 1.6, 1, 100000);
camera.up.set(0, 0, 1);
const model = new THREE.Group(); scene.add(model);
// The floor is lit by the softboxes from their real places near the model (brighter close to them), which the environment
// map below cannot show, so it has its own small shader: albedo x (sky + the three area lights).
const floorMat = new THREE.ShaderMaterial({ side: THREE.DoubleSide,
  uniforms: { albedo: { value: new THREE.Color() }, sky: { value: new THREE.Vector3() }, pos: { value: [0, 1, 2].map(() => new THREE.Vector3()) },
    dir: { value: [0, 1, 2].map(() => new THREE.Vector3()) }, power: { value: [0, 0, 0] }, area: { value: [0, 0, 0] }, k: { value: 1 } },
  vertexShader: 'varying vec3 p; varying vec3 n; void main(){ p = position; n = normal; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.); }',
  fragmentShader: `uniform vec3 albedo, sky, pos[3], dir[3]; uniform float power[3], area[3], k; varying vec3 p; varying vec3 n;
    void main(){ vec3 e = sky, nn = normalize(n);
      for (int i = 0; i < 3; i++) { vec3 d = pos[i] - p; float r2 = dot(d, d); vec3 u = d / sqrt(r2);
        e += power[i] * area[i] * max(dot(nn, u), 0.0) * abs(dot(dir[i], u)) / (3.14159265 * r2 + area[i]); }
      gl_FragColor = vec4(albedo * e * k, 1.0);
      #include <tonemapping_fragment>
      #include <colorspace_fragment>
    }` });
const floor = new THREE.Mesh(new THREE.BufferGeometry(), floorMat); scene.add(floor);
floor.raycast = () => {};
let bounds = { lo: new THREE.Vector3(-1, -1, -1), hi: new THREE.Vector3(1, 1, 1), center: new THREE.Vector3(), radius: 1 };

let queued = false;
function draw() {
  if (queued || !renderer) return;
  queued = true;
  requestAnimationFrame(() => {
    queued = false;
    const d = camera.position.distanceTo(bounds.center), near = Math.max(bounds.radius * 0.002, (d - bounds.radius * 1.5) * 0.5), far = d + bounds.radius * 150;
    if (camera.near !== near || camera.far !== far) { camera.near = near; camera.far = far; camera.updateProjectionMatrix(); }
    renderer.render(scene, camera);
    canvas.dataset.drawn = String(1 + +(canvas.dataset.drawn || 0));
  });
}

// ---- studio light: the sky and the three softboxes of scene.py, baked into an environment map
let pmrem = null, envRT = null, envKey = '';
function updateEnv() {
  if (!renderer) return;
  const d = camera.position.clone().sub(nav.target).normalize();
  const base = Math.hypot(d.x, d.y) < 1e-3 ? 0 : Math.atan2(d.x, -d.y) * 180 / Math.PI;
  const floorZ = (bounds.lo.z - bounds.center.z) / bounds.radius;
  const key = [Math.round(base), S.look === 'dark' ? 'dark' : 'light', floorZ.toFixed(1)].join();
  if (key === envKey) return;
  envKey = key;
  const style = LOOK[S.look], env = new THREE.Scene(), made = [];
  const add = (geo, color, side = THREE.DoubleSide) => { const m = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color, side })); env.add(m); made.push(m); return m; };
  const sky = style.sky.map(v => v * style.gain);
  add(new THREE.SphereGeometry(40, 24, 12), new THREE.Color().setRGB(...sky), THREE.BackSide);
  const irr = [...sky];
  for (const [az, el, dist, size, power] of SOFTBOXES) {
    const a = (base + az) * Math.PI / 180, e = el * Math.PI / 180, gain = style.boxes * LIGHT * power / (4 * size * size);
    const q = add(new THREE.PlaneGeometry(size, size), new THREE.Color().setRGB(gain, gain, gain));
    q.position.set(Math.sin(a) * Math.cos(e), -Math.cos(a) * Math.cos(e), Math.sin(e)).multiplyScalar(dist);
    q.up.set(0, 0, 1); q.lookAt(0, 0, 0);
    const e1 = gain * (size / dist) ** 2 * Math.sin(e) / Math.PI;
    for (let k = 0; k < 3; k++) irr[k] += e1;
  }
  {                                                  // the floor lights the model from below (also when hidden)
    const c = new THREE.Color(style.floor);
    add(new THREE.CircleGeometry(30, 48), new THREE.Color().setRGB(c.r * irr[0], c.g * irr[1], c.b * irr[2])).position.z = floorZ - 0.01;
  }
  pmrem ||= new THREE.PMREMGenerator(renderer);
  const rt = pmrem.fromScene(env, 0, 0.1, 100);
  envRT?.dispose(); envRT = rt; scene.environment = rt.texture; scene.environmentIntensity = MODEL_LIGHT;
  for (const part of materials.keys()) paintMaterial(part);
  for (const m of made) { m.geometry.dispose(); m.material.dispose(); }
}

// ---- soft contact shadow: the height above the floor seen from below, blurred, laid on the floor
const contact = (() => {
  const target = () => new THREE.WebGLRenderTarget(512, 512);
  const a = target(), b = target();
  const depth = new THREE.ShaderMaterial({ side: THREE.DoubleSide, clipping: true, uniforms: { z0: { value: 0 }, range: { value: 1 } },   // clipping: a cut casts no shadow
    vertexShader: `#include <clipping_planes_pars_vertex>
      varying float h; uniform float z0;
      void main(){ vec4 w = modelMatrix * vec4(position,1.); h = w.z - z0; vec4 mvPosition = viewMatrix * w; gl_Position = projectionMatrix * mvPosition;
        #include <clipping_planes_vertex>
      }`,
    fragmentShader: `#include <clipping_planes_pars_fragment>
      varying float h; uniform float range;
      void main(){
        #include <clipping_planes_fragment>
        float k = 1. - clamp(h / range, 0., 1.); gl_FragColor = vec4(0.,0.,0., k*k); }` });
  const blur = new THREE.ShaderMaterial({ depthTest: false, blending: THREE.NoBlending, uniforms: { map: { value: null }, d: { value: new THREE.Vector2() } },
    vertexShader: 'varying vec2 v; void main(){ v = uv; gl_Position = vec4(position.xy,0.,1.); }',
    fragmentShader: `uniform sampler2D map; uniform vec2 d; varying vec2 v; void main(){ float s=0., n=0.;
      for(int i=-8;i<=8;i++){ float w = exp(-float(i*i)/28.); s += w*texture2D(map, v + d*float(i)).a; n += w; }
      gl_FragColor = vec4(0.,0.,0.,s/n); }` });
  const quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), blur), flat = new THREE.OrthographicCamera();
  const cam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1); cam.up.set(0, 1, 0);
  const plane = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.ShaderMaterial({ transparent: true, depthWrite: false, side: THREE.DoubleSide,
    uniforms: { map: { value: a.texture }, strength: { value: 0.5 } },
    vertexShader: 'varying vec2 v; void main(){ v = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.); }',
    fragmentShader: 'uniform sampler2D map; uniform float strength; varying vec2 v; void main(){ gl_FragColor = vec4(0.,0.,0., texture2D(map, v).a * strength); }' }));
  plane.raycast = () => {};
  scene.add(plane);
  return {
    plane,
    update() {
      if (!renderer) return;
      const { lo, hi, center, radius } = bounds, size = Math.max(hi.x - lo.x, hi.y - lo.y, radius) * 1.5, z = lo.z;
      const range = Math.max((hi.z - lo.z) * 0.22, radius * 0.08);
      Object.assign(cam, { left: -size / 2, right: size / 2, top: size / 2, bottom: -size / 2, far: range });
      cam.position.set(center.x, center.y, z - radius * 1e-3); cam.lookAt(center.x, center.y, z + 1); cam.updateProjectionMatrix(); cam.updateMatrixWorld();
      depth.uniforms.z0.value = z; depth.uniforms.range.value = range;
      const vis = [floor.visible, plane.visible]; floor.visible = plane.visible = false;
      const tm = renderer.toneMapping;
      depth.clippingPlanes = cutting ? clipPlanes : null;
      scene.overrideMaterial = depth; renderer.setRenderTarget(a); renderer.setClearColor(0x000000, 0); renderer.clear(); renderer.render(scene, cam); scene.overrideMaterial = null;
      for (const r of [1.8, 0.8]) for (const [src, dst, dx, dy] of [[a, b, 1, 0], [b, a, 0, 1]]) {
        blur.uniforms.map.value = src.texture; blur.uniforms.d.value.set(dx * r / 512, dy * r / 512);
        renderer.setRenderTarget(dst); renderer.render(quad, flat);
      }
      renderer.setRenderTarget(null); renderer.toneMapping = tm; [floor.visible, plane.visible] = vis;
      // seen from above, the camera-facing side is the top; flipped in x because it was drawn from below
      plane.scale.set(-size, size, 1); plane.position.set(center.x, center.y, z - radius * 5e-5);
      applyClear();
    },
  };
})();

function applyClear() {
  if (!renderer) return;
  if (S.look === 'transparent') return renderer.setClearColor(0x000000, 0);
  const style = LOOK[S.look];
  renderer.setClearColor(new THREE.Color().setRGB(...agx(style.sky.map(v => v * style.gain)), THREE.SRGBColorSpace), 1);
}

// ---- floor with the backdrop sweep (scene.floor_mesh)
function lightFloor(d) {
  const { center, radius } = bounds, style = LOOK[S.look], u = floorMat.uniforms;
  const base = Math.hypot(d.x, d.y) < 1e-3 ? 0 : Math.atan2(d.x, -d.y) * 180 / Math.PI;
  u.albedo.value.set(style.floor); u.sky.value.set(...style.sky).multiplyScalar(style.gain); u.k.value = FLOOR_LIGHT;
  SOFTBOXES.forEach(([az, el, dist, size, power], i) => {
    const a = (base + az) * Math.PI / 180, e = el * Math.PI / 180;
    const v = u.dir.value[i].set(Math.sin(a) * Math.cos(e), -Math.cos(a) * Math.cos(e), Math.sin(e));
    u.pos.value[i].copy(center).addScaledVector(v, dist * radius);
    u.power.value[i] = style.boxes * LIGHT * power / (4 * size * size); u.area.value[i] = (size * radius) ** 2;
  });
}
function updateFloor() {
  const { center, radius, lo } = bounds;
  const d = camera.position.clone().sub(nav.target).normalize();
  const z = lo.z - radius * 1e-4;
  floor.visible = S.look !== 'transparent' && camera.position.z > z + radius * 0.02;
  contact.plane.visible = camera.position.z > z + radius * 0.02;
  if (!floor.visible) return;
  lightFloor(d);
  const flat = Math.hypot(d.x, d.y), sweep = flat > 1e-3 && Math.asin(d.z) * 180 / Math.PI - camera.fov / 2 < 4;
  const bx = flat > 1e-3 ? -d.x / flat : 0, by = flat > 1e-3 ? -d.y / flat : 1, sx = -by, sy = bx;
  const s0 = 9, bend = 6, far = 60, profile = [[-far, 0, 0, 1]];
  if (sweep) {
    for (let i = 0; i < 25; i++) { const a = i / 24 * Math.PI / 2; profile.push([s0 + bend * Math.sin(a), bend * (1 - Math.cos(a)), -Math.sin(a), Math.cos(a)]); }
    profile.push([s0 + bend, far, -1, 0]);
  } else profile.push([far, 0, 0, 1]);
  const pos = [], nor = [], idx = [];
  for (const [s, up, ns, nu] of profile) for (const w of [-far, far]) {
    pos.push(center.x + radius * (bx * s + sx * w), center.y + radius * (by * s + sy * w), z + radius * up);
    nor.push(bx * ns, by * ns, nu);
  }
  for (let k = 0; k < profile.length - 1; k++) { const a = 2 * k; idx.push(a, a + 1, a + 3, a, a + 3, a + 2); }
  floor.geometry.dispose();
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute('normal', new THREE.Float32BufferAttribute(nor, 3)); g.setIndex(idx);
  floor.geometry = g;
}
let studioT = 0;
function updateStudio(now = false) {       // floor follows at once; the environment map (slower) when the camera rests
  updateFloor(); draw();
  clearTimeout(studioT);
  if (now) updateEnv(); else studioT = setTimeout(() => { updateEnv(); draw(); }, 120);
}

// ---------------------------------------------------------------- navigation
class OrbitNav extends Nav {           // a plain left-drag turns the model too: there is nothing to select by dragging here
  down(e) {
    if (e.button !== 0 || !this.enabled) return super.down(e);
    this.drag = { mode: 'left', x: e.clientX, y: e.clientY, sx: e.clientX, sy: e.clientY, moved: false, id: e.pointerId };
    this.anim = null;
    try { this.canvas.setPointerCapture(e.pointerId); } catch {}
  }
}
const nav = new OrbitNav(camera, canvas, frameEl, {
  active: () => false,                 // no view keys: the four views are in the panel
  surfacePoint: ev => pick(ev)?.point || null,
  pivotPoint: ev => pick(ev)?.point || null,
  onMove: () => {
    S.view = { camera: true };
    paintViews(); updateStudio(); scheduleEstimate();
  },
});
const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
function pick(ev) {
  const r = canvas.getBoundingClientRect();
  ndc.set((ev.clientX - r.left) / r.width * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  camera.updateMatrixWorld(); ray.setFromCamera(ndc, camera);
  return ray.intersectObjects(model.children, false).find(h => !cutting || clipPlane.distanceToPoint(h.point) >= 0) || null;
}
let press = null;
canvas.addEventListener('pointerdown', e => { press = e.button === 0 ? [e.clientX, e.clientY] : null; });
canvas.addEventListener('pointerup', e => {
  if (!press || Math.hypot(e.clientX - press[0], e.clientY - press[1]) > 4) return;
  press = null;
  const part = pick(e)?.object.userData.part || null;
  if (e.ctrlKey || e.metaKey) { if (part) toggle(part); }
  else select(part ? [part] : []);
  if (part) { unfold(part); paintMaterials(); showTab('materials'); scrollTo(part); }
});

// ---------------------------------------------------------------- the model
const geoms = new Map();               // key -> Promise<BufferGeometry>
const materials = new Map();           // part slug -> material shared by its instances
function loadGeom(key, url) {
  if (!geoms.has(key)) {
    const json = () => api(url);
    const p = (key.endsWith('~') ? json() : loadMesh(url, json)).then(mesh => {      // "~": a spring length still being built
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(mesh.positions), 3));
      g.setIndex(new THREE.BufferAttribute(new Uint32Array(mesh.indices), 1));
      g.computeVertexNormals(); g.computeBoundingBox(); g.computeBoundingSphere();
      return g;
    });
    p.catch(() => geoms.delete(key));
    geoms.set(key, p);
  }
  return geoms.get(key);
}
const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
const built = p => p.parts.filter(x => x.latest && x.mesh);
const hasAssembly = () => S.project.assembly.instances.length > 0;
function wanted() {                    // what is shown, like scene._items
  const p = S.project;
  let part = S.target;
  if (!part && !hasAssembly() && p.parts.length === 1) part = p.parts[0].slug;
  if (part) {
    const x = built(p).find(q => q.slug === part);
    return { single: true, items: x ? [{ part: x.slug, key: String(x.latest.id), url: x.mesh, M: IDENTITY }] : [] };
  }
  return { single: false, items: p.assembly.instances.filter(i => i.visible && i.version_id).map(i =>
    ({ part: i.part, iid: i.id, key: String(i.geom_key ?? i.version_id), url: i.mesh, M: i.matrix.flat() })) };
}

let loadTok = 0;
async function buildModel() {
  const want = wanted(), sig = JSON.stringify(want);
  if (sig === S.sig) return;
  S.sig = sig;
  const tok = ++loadTok, unique = new Map(want.items.map(i => [i.key, i.url]));
  let n = 0;
  S.loading = true; paintGo();
  const busy = $('#busy');
  const say = () => { busy.textContent = `Loading the model ${n} of ${unique.size}…`; busy.hidden = false; };
  say();
  const got = new Map(), queue = [...unique];
  let failed = null;
  await Promise.all(Array.from({ length: 6 }, async () => {
    while (queue.length && tok === loadTok) {
      const [key, url] = queue.shift();
      try { got.set(key, await loadGeom(key, url)); } catch (e) { failed = e; }
      n++; if (tok === loadTok) say();
    }
  }));
  if (tok !== loadTok) return;
  model.clear();
  S.items = want.items.filter(i => got.has(i.key)).map(i => {
    const geo = got.get(i.key), mesh = new THREE.Mesh(geo, materialFor(i.part));
    mesh.matrixAutoUpdate = false; mesh.userData.part = i.part;
    model.add(mesh); accelerate(mesh);
    return { ...i, mesh, ofs: [0, 0, 0], box: boxOf(geo, i.M) };
  });
  S.single = want.single;
  for (const [key, p] of geoms) if (!got.has(key)) { geoms.delete(key); p.then(g => g.dispose(), () => {}); }
  S.loading = false;
  busy.hidden = !(failed || !S.items.length);
  if (failed) busy.textContent = `Part of the model could not be loaded: ${failed.message}`;
  else if (!S.items.length) busy.textContent = 'There is nothing to show: no part here has been built, or every part is hidden.';
  paintPanel(); paintMaterials(); paintParts();
  motionKey = ''; S.motion = null;
  layout(); loadMotion();
  paintGo(); scheduleEstimate();
}

function boxOf(geo, m) {               // exact bounding box of the transformed vertices
  const p = geo.attributes.position.array, lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < p.length; i += 3) for (let r = 0; r < 3; r++) {
    const v = m[4 * r] * p[i] + m[4 * r + 1] * p[i + 1] + m[4 * r + 2] * p[i + 2] + m[4 * r + 3];
    if (v < lo[r]) lo[r] = v;
    if (v > hi[r]) hi[r] = v;
  }
  return { lo, hi };
}

function place(mesh, m) { mesh.matrix.set(...m); mesh.matrixWorldNeedsUpdate = true; }
function setCut(c) {
  if (c) { clipPlane.normal.set(-c.n[0], -c.n[1], -c.n[2]); clipPlane.constant = c.d; }
  if (!!c !== cutting) { cutting = !!c; for (const part of materials.keys()) paintMaterial(part); }
}
// where the instances are: a still (explode as in scene.prepare, one cut) or the frames of a clip (rendervideo.js)
function layout() {
  const items = S.items, video = S.kind === 'video';
  $('#playbar').hidden = !video || !items.length;
  if (!items.length) { floor.visible = contact.plane.visible = false; S.plan = null; return draw(); }
  if (video) {
    for (const it of items) { it.ofs = [0, 0, 0]; it.p = it.mesh.geometry.attributes.position.array; it.hull = supportPoints(it.mesh.geometry); }
    const motion = S.type === 'motion' && S.motion?.poses ? S.motion : { order: new Array(frameCount()).fill(0), poses: [{}] };
    S.plan = clipPlan(S.type, frameCount(), items, { explode: S.explode, explodeK: EXPLODE_K, cut: S.vcut, motion });
    S.shapes = S.plan.shapes;
  } else {
    const f = !S.single && items.length > 1 ? S.explode : 0;
    const cen = items.map(i => [0, 1, 2].map(k => (i.box.lo[k] + i.box.hi[k]) / 2));
    const common = [0, 1, 2].map(k => (Math.min(...cen.map(c => c[k])) + Math.max(...cen.map(c => c[k]))) / 2);
    S.plan = null;
    S.shapes = items.map((it, n) => {
      it.ofs = [0, 1, 2].map(k => (cen[n][k] - common[k]) * f * EXPLODE_K);
      const m = [...it.M];
      m[3] += it.ofs[0]; m[7] += it.ofs[1]; m[11] += it.ofs[2];
      place(it.mesh, m);
      return { p: it.mesh.geometry.attributes.position.array, m };
    });
  }
  let lo, hi;
  if (video) { const b = boundsOf(S.shapes); lo = b.min; hi = b.max; }
  else {
    lo = new THREE.Vector3(Infinity, Infinity, Infinity); hi = lo.clone().negate();
    for (const it of items) {
      lo.min(new THREE.Vector3(...it.box.lo.map((v, k) => v + it.ofs[k])));
      hi.max(new THREE.Vector3(...it.box.hi.map((v, k) => v + it.ofs[k])));
    }
  }
  bounds = { lo, hi, center: lo.clone().add(hi).multiplyScalar(0.5), radius: Math.max(hi.distanceTo(lo) / 2, 1e-3) };
  nav.setBounds(bounds.center, bounds.radius * 2);
  if (video) { S.k = Math.min(S.k, S.plan.N - 1); showFrame(S.k, false); paintPlay(); }
  else { setCut(S.cut.axis ? cutPlane(S.cut, lo.toArray(), hi.toArray()) : null); model.updateMatrixWorld(true); paintCut(); }
  contact.update();
  frameView();
}

// ---------------------------------------------------------------- the video in the preview
const frameCount = () => Math.round(S.seconds * CLIP_FPS);
// the frame shown while paused after a choice: fully apart, or half cut open
const posterFrame = () => Math.floor(frameCount() * (S.type === 'explode' ? 0.5 : S.type === 'cut' ? 0.25 : 0));
function showFrame(k, repaint = true) {
  if (!S.plan) return;
  S.k = k;
  const f = S.plan.frame(k);
  S.items.forEach((it, i) => place(it.mesh, f.M[i]));
  setCut(f.cut);
  model.updateMatrixWorld(true);
  if (repaint) { contact.update(); draw(); paintPlay(); }
}
function paintPlay() {
  const N = frameCount();
  $('#play').textContent = S.playing ? 'Pause' : 'Play';
  $('#scrub').max = N - 1; $('#scrub').value = S.k;
  $('#ptime').textContent = `${(S.k / CLIP_FPS).toFixed(1)} of ${S.seconds} s`;
}
let playRaf = 0;
function play(on) {
  cancelAnimationFrame(playRaf);
  S.playing = on && !!S.plan;
  paintPlay();
  if (!S.playing) return;
  const t0 = performance.now() - S.k / CLIP_FPS * 1000;          // normal speed: a slow computer skips frames
  const tick = now => {
    const N = frameCount(), k = ((Math.floor((now - t0) / 1000 * CLIP_FPS) % N) + N) % N;
    if (k !== S.k) showFrame(k);
    if (S.playing) playRaf = requestAnimationFrame(tick);
  };
  playRaf = requestAnimationFrame(tick);
}
$('#play').onclick = () => play(!S.playing);
$('#scrub').oninput = e => { play(false); showFrame(+e.target.value); };

// ---- the moving parts: the poses come from the server's solver
const picked = () => S.mates.filter(m => !S.off.has(m.id)).map(m => m.id);
let motionSeq = 0, motionKey = '';
const sayBusy = text => { $('#busy').textContent = text; $('#busy').hidden = !text; };
async function loadMotion() {
  if (S.kind !== 'video' || S.type !== 'motion' || S.loading) return;
  const ids = picked(), key = [ids.join(), S.together, frameCount(), S.sig].join('|');
  if (key === motionKey) return;
  motionKey = key;
  const my = ++motionSeq;
  S.motion = null; S.motionErr = ''; layout(); paintGo();
  if (!ids.length) return sayBusy('');
  sayBusy('Working out the movement…');
  try {
    const d = await api(`${P}/renders/motion?mates=${ids.join()}&together=${S.together}&frames=${frameCount()}`);
    if (my !== motionSeq) return;
    S.motion = d;
  } catch (e) {
    if (my !== motionSeq) return;
    S.motionErr = e.message.replace(/^motion clip: /, 'These parts cannot make this movement: ');
  }
  sayBusy(''); layout(); paintGo(); scheduleEstimate();
}
async function loadMates() {
  let mates = [];
  if (hasAssembly()) try {
    const [list, preview] = await Promise.all([api(`${P}/mates`), api(`${P}/renders/motion`)]);
    mates = (list.mates || []).filter(m => preview.moves[m.id]).map(m => ({ ...m, moves: preview.moves[m.id] }));
  } catch (e) { toast('The moving parts could not be read: ' + e.message); }
  if (JSON.stringify(mates) !== JSON.stringify(S.mates)) motionKey = '';       // else the movement we have still holds
  S.mates = mates;
}
function mateText(m) {
  const inst = new Map(S.project.assembly.instances.map(i => [i.id, i]));
  const size = i => i.bbox ? i.bbox.max.reduce((a, v, k) => a * Math.max(v - i.bbox.min[k], 1), 1) : 0;
  const count = new Map();                             // part name -> how many of it move, the biggest first
  for (const i of m.moves.map(id => inst.get(id)).filter(Boolean).sort((a, b) => size(b) - size(a))) count.set(i.part_name, (count.get(i.part_name) || 0) + 1);
  const names = [...count].map(([n, c]) => c > 1 ? `${n} ×${c}` : n);
  const short = names.slice(0, 3).join(', ') + (names.length > 3 ? ` and ${names.length - 3} more` : '');
  const range = m.limits.map((l, j) => l && l[0] != null && l[1] != null && l[1] > l[0]
    ? `${+l[0].toFixed(1)} to ${+l[1].toFixed(1)}${m.units[j] === 'deg' ? '°' : ' mm'}` : '').filter(Boolean).join(' and ');
  const n = S.mates.filter(x => x.type === m.type).indexOf(m) + 1;
  return { title: m.name || `${JOINTS[m.type] || 'Joint'} ${n}`, moves: `Moves ${short}`, all: names.join(', '), range: `Travel ${range}` };
}
function paintMates() {
  $('#matepick').innerHTML = S.mates.map(m => {
    const t = mateText(m);
    return `<label title="${esc('Moves: ' + t.all)}"><input type="checkbox" data-mate="${m.id}"${S.off.has(m.id) ? '' : ' checked'}>
      <span>${esc(t.title)}<small>${esc(t.moves)}</small><small>${esc(t.range)}</small></span></label>`;
  }).join('');
  $('#together').hidden = picked().length < 2;
  for (const b of $('#together').children) b.classList.toggle('on', (b.dataset.together === '1') === S.together);
}

// ---- which video types this model can do
const single = () => S.single || S.items.length < 2;
const usable = type => type === 'explode' ? !single() : type === 'motion' ? !single() && S.mates.length > 0 : true;
const WORDS = { x: ['From the right', 'From the left'], y: ['From the back', 'From the front'], z: ['From the top', 'From below'] };
function paintVideo() {
  const video = S.kind === 'video';
  for (const b of $('#kind').children) b.classList.toggle('on', b.dataset.kind === S.kind);
  $('#s-type').hidden = $('#s-clip').hidden = !video;
  $('#s-mates').hidden = !video || S.type !== 'motion';
  $('#s-vcut').hidden = !video || S.type !== 'cut';
  $('#s-cut').hidden = video;
  if (!video) return;
  for (const b of $('#types').children) { b.hidden = !usable(b.dataset.type); b.classList.toggle('on', b.dataset.type === S.type); }
  const note = !S.items.length ? '' : single() ? 'Exploded view and Moving parts need more than one part.'
    : !S.mates.length ? 'Moving parts needs a slider or hinge with travel limits; this project has none.' : '';
  $('#typenote').textContent = note; $('#typenote').hidden = !note;
  for (const b of $('#vaxis').children) b.classList.toggle('on', b.dataset.axis === S.vcut.axis);
  [...$('#vflip').children].forEach((b, i) => { b.textContent = WORDS[S.vcut.axis][i]; b.classList.toggle('on', (b.dataset.flip === '1') === S.vcut.flip); });
  $('#seconds').value = S.seconds; $('#secondsv').textContent = `${S.seconds} second${S.seconds > 1 ? 's' : ''}`;
  const clips = S.status?.clips;
  for (const b of $('#format').children) { b.hidden = b.dataset.format === 'mp4' && clips?.mp4 === false; b.classList.toggle('on', b.dataset.format === S.format); }
  paintMates();
}

// ---- the cut of a still picture
function paintCut() {
  for (const b of $('#cutaxis').children) b.classList.toggle('on', b.dataset.axis === S.cut.axis);
  $('#cutmore').hidden = !S.cut.axis;
  if (!S.cut.axis) { $('#cutv').textContent = ''; return; }
  const k = 'xyz'.indexOf(S.cut.axis), lo = bounds.lo.getComponent(k), hi = bounds.hi.getComponent(k), at = S.cut.at ?? (lo + hi) / 2;
  $('#cutpos').value = hi > lo ? Math.round((at - lo) / (hi - lo) * 1000) : 500;
  $('#cutv').textContent = `at ${S.cut.axis.toUpperCase()} = ${at.toFixed(1)} mm`;
}
function applyCut() {
  setCut(S.cut.axis && S.items.length ? cutPlane(S.cut, bounds.lo.toArray(), bounds.hi.toArray()) : null);
  paintCut(); contact.update(); draw(); scheduleEstimate();
}
$('#cutaxis').onclick = e => { const b = e.target.closest('[data-axis]'); if (!b) return; S.cut = { axis: b.dataset.axis, at: null, flip: S.cut.flip }; applyCut(); };
$('#cutflip').onclick = () => { S.cut.flip = !S.cut.flip; applyCut(); };
$('#cutpos').oninput = e => {
  const k = 'xyz'.indexOf(S.cut.axis), lo = bounds.lo.getComponent(k), hi = bounds.hi.getComponent(k);
  S.cut.at = +(lo + (hi - lo) * e.target.value / 1000).toFixed(2); applyCut();
};

// ---- the choices of a video
function changed(frame = posterFrame()) {          // something that moves changed
  if (!S.playing) S.k = frame;
  motionKey = '';
  if (S.type !== 'motion') { motionSeq++; S.motion = null; S.motionErr = ''; if (!S.loading && S.items.length) sayBusy(''); }
  paintPanel(); layout(); loadMotion(); scheduleEstimate(); paintGo();
}
$('#kind').onclick = e => {
  const b = e.target.closest('[data-kind]'); if (!b || b.dataset.kind === S.kind) return;
  play(false);
  const keep = { sizeKey: S.sizeKey, width: S.width, height: S.height, look: S.look, explode: S.explode };
  Object.assign(S, S.other, { kind: b.dataset.kind, other: keep });
  sizeBad = ''; $('#sizeerr').hidden = true;
  const sec = $('#s-explode');                        // in a video it belongs to its type, in an image to the settings
  if (S.kind === 'video') $('#s-type').after(sec); else $('#s-cut').before(sec);
  fillSizes(); applyClear(); sizeFrame(); changed();
};
$('#types').onclick = e => { const b = e.target.closest('[data-type]'); if (!b) return; S.type = b.dataset.type; changed(); };
$('#together').onclick = e => { const b = e.target.closest('[data-together]'); if (!b) return; S.together = b.dataset.together === '1'; changed(0); };
$('#matepick').onchange = e => {
  const id = +e.target.dataset.mate;
  e.target.checked ? S.off.delete(id) : S.off.add(id);
  changed(0);
};
$('#vaxis').onclick = e => { const b = e.target.closest('[data-axis]'); if (!b) return; S.vcut.axis = b.dataset.axis; changed(); };
$('#vflip').onclick = e => { const b = e.target.closest('[data-flip]'); if (!b) return; S.vcut.flip = b.dataset.flip === '1'; changed(); };
$('#seconds').oninput = e => { $('#secondsv').textContent = `${e.target.value} seconds`; };
$('#seconds').onchange = e => { const playing = S.playing; play(false); S.seconds = +e.target.value; changed(); play(playing); };
$('#format').onclick = e => {
  const b = e.target.closest('[data-format]'); if (!b) return;
  S.format = b.dataset.format;
  fillSizes(); paintPanel(); paintGo(); scheduleEstimate();
};

// ---- framing (scene.fit): a camera along d at which the model fills MARGIN of the picture, centred
function fit(d, up, tanH, tanV) {
  const x = new THREE.Vector3().crossVectors(up, d).normalize(), y = new THREE.Vector3().crossVectors(d, x);
  const T = bounds.center.clone();
  let D = 0;
  // per shape: depth, right and up of a vertex as linear functions of its local coordinates
  const lin = S.shapes.map(({ p, m }) => {
    const row = v => [v.x * m[0] + v.y * m[4] + v.z * m[8], v.x * m[1] + v.y * m[5] + v.z * m[9], v.x * m[2] + v.y * m[6] + v.z * m[10],
      v.x * m[3] + v.y * m[7] + v.z * m[11]];
    return { p, dep: row(d), X: row(x), Y: row(y) };
  });
  for (let pass = 0; pass < 20; pass++) {
    const td = T.dot(d), tx = T.dot(x), ty = T.dot(y), kx = 1 / (tanH * MARGIN), ky = 1 / (tanV * MARGIN);
    let far = -Infinity;
    for (const { p, dep, X, Y } of lin) for (let i = 0; i < p.length; i += 3) {
      const a = p[i], b = p[i + 1], c = p[i + 2];
      const z = dep[0] * a + dep[1] * b + dep[2] * c + dep[3] - td;
      const u = Math.abs(X[0] * a + X[1] * b + X[2] * c + X[3] - tx) * kx + z, v = Math.abs(Y[0] * a + Y[1] * b + Y[2] * c + Y[3] - ty) * ky + z;
      if (u > far) far = u;
      if (v > far) far = v;
    }
    const step = D; D = far;
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (const { p, dep, X, Y } of lin) for (let i = 0; i < p.length; i += 3) {
      const a = p[i], b = p[i + 1], c = p[i + 2];
      const k = 1 / (D - (dep[0] * a + dep[1] * b + dep[2] * c + dep[3] - td));
      const u = (X[0] * a + X[1] * b + X[2] * c + X[3] - tx) * k, v = (Y[0] * a + Y[1] * b + Y[2] * c + Y[3] - ty) * k;
      if (u < x0) x0 = u;
      if (u > x1) x1 = u;
      if (v < y0) y0 = v;
      if (v > y1) y1 = v;
    }
    const mx = (x1 + x0) / 2 * D, my = (y1 + y0) / 2 * D;
    T.addScaledVector(x, mx).addScaledVector(y, my);
    if (Math.hypot(mx, my) < bounds.radius * 1e-5 && Math.abs(D - step) < bounds.radius * 1e-4) break;
  }
  return { target: T, dist: D, y };
}

function direction(view) {
  if (view.name) { const [d, up] = VIEWS[view.name]; return [new THREE.Vector3(...d).normalize(), new THREE.Vector3(...up)]; }
  const a = view.az * Math.PI / 180, e = view.el * Math.PI / 180;
  const d = new THREE.Vector3(Math.sin(a) * Math.cos(e), -Math.cos(a) * Math.cos(e), Math.sin(e));
  if (Math.abs(view.el) > 89.9) { const s = view.el > 0 ? 1 : -1; return [d, new THREE.Vector3(-Math.sin(a) * s, Math.cos(a) * s, 0)]; }
  return [d, new THREE.Vector3(0, 0, 1)];
}

function frameView() {                 // put the camera where the server will
  if (!S.items.length) return;
  const aspect = S.width / S.height;
  camera.aspect = aspect;
  if (S.view.name || S.view.az != null) {
    camera.fov = FOV_V;
    const tanV = Math.tan(FOV_V * Math.PI / 360), [d, up] = direction(S.view), r = fit(d, up, tanV * aspect, tanV);
    nav.set(r.target.clone().addScaledVector(d, r.dist), r.target, r.y);
  } else if (S.view.viewer) {
    const c = S.viewerCam;
    camera.fov = c.fov;
    nav.set(new THREE.Vector3(...c.position), new THREE.Vector3(...c.target), new THREE.Vector3(...c.up));
  }                                    // else: the camera the user turned stays where it is
  camera.updateProjectionMatrix();
  updateStudio(true);
}

function viewForServer() {
  if (S.view.name) return S.view.name;
  if (S.view.az != null) return { az: S.view.az, el: S.view.el };
  const up = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);
  return { camera: { position: camera.position.toArray(), target: nav.target.toArray(), up: up.toArray(), fov: camera.fov } };
}

// ---- the frame: the canvas has the picture's aspect ratio
function sizeFrame() {
  const W = stage.clientWidth, H = stage.clientHeight;
  if (!W || !H) return;
  const k = Math.min(W / S.width, H / S.height), w = Math.round(S.width * k), h = Math.round(S.height * k);
  frameEl.style.width = w + 'px'; frameEl.style.height = h + 'px';
  camera.aspect = S.width / S.height; camera.updateProjectionMatrix();
  renderer?.setSize(w, h, false);
  draw();
}
new ResizeObserver(sizeFrame).observe(stage);

// ---------------------------------------------------------------- materials
function colorOf(part) {
  const x = S.mats.get(part);
  if (!x) return PART_COLOR;
  return S.single && x.preset === 'print' && !x.set_color ? PART_COLOR : x.color;
}
function paintMaterial(part) {
  const m = materials.get(part), x = S.mats.get(part);
  if (!m) return;
  const preset = x?.preset || 'print', [metal, rough] = SURFACE[preset] || SURFACE.print;
  m.color.set(colorOf(part)); m.metalness = metal; m.roughness = rough;
  const glass = preset === 'glass';
  m.transparent = glass; m.opacity = glass ? 0.25 : 1; m.depthWrite = !glass;
  m.emissive.set(S.sel.has(part) && S.tab === 'materials' ? 0xf4a27c : 0x000000); m.emissiveIntensity = 0.35;
  m.envMap = metal > 0.5 && envRT ? envRT.texture : null; m.envMapIntensity = METAL_LIGHT;    // its own strength
  m.clippingPlanes = cutting ? clipPlanes : null; m.side = cutting ? THREE.DoubleSide : THREE.FrontSide;   // no caps: show the inside
  m.needsUpdate = true;
}
function materialFor(part) {
  if (!materials.has(part)) { materials.set(part, new THREE.MeshStandardMaterial()); paintMaterial(part); }
  return materials.get(part);
}
async function loadMaterials() {
  const list = await api(`${P}/render-materials`);
  S.mats = new Map(list.map(x => [x.part, x]));
}
function select(parts) {
  const old = S.sel; S.sel = new Set(parts);
  if (parts.length === 1) S.anchor = parts[0];
  for (const p of new Set([...old, ...S.sel])) paintMaterial(p);
  paintMaterials(); draw();
}
function toggle(part) {
  const next = new Set(S.sel);
  next.has(part) ? next.delete(part) : next.add(part);
  S.anchor = part; select([...next]);
}
const scrollTo = part => $(`#matlist .mat[data-part="${CSS.escape(part)}"]`)?.scrollIntoView({ block: 'nearest' });

// ---- the parts in the project's groups, as in the parts tree of the viewer (web/app.js): same order, its own stored fold
// state, ungrouped parts last, no headers when nothing is grouped
const UNG = 'Ungrouped', gkey = `clad.render.groups.${slug}`;
function foldState() { try { return JSON.parse(localStorage.getItem(gkey) || '{}') || {}; } catch { return {}; } }
function setFold(g, open) { const f = foldState(); f[g] = open; try { localStorage.setItem(gkey, JSON.stringify(f)); } catch {} }
const listed = () => new Set(S.items.map(i => i.part));
const groupName = x => (x.group || '').trim() || UNG;
function groups() {                    // [[group name or null, [part slug, ...]]]
  const shown = listed(), parts = S.project.parts.filter(x => shown.has(x.slug) && S.mats.has(x.slug));
  if (shown.size < 2 || !S.project.parts.some(x => (x.group || '').trim())) return [[null, parts.map(x => x.slug)]];
  const by = new Map();
  for (const x of parts) { const g = groupName(x); if (!by.has(g)) by.set(g, []); by.get(g).push(x.slug); }
  return [...by].sort(([a], [b]) => a === UNG ? 1 : b === UNG ? -1 : a.localeCompare(b, undefined, { sensitivity: 'base' }));
}
function unfold(part) {
  const g = groups().find(([, parts]) => parts.includes(part))?.[0];
  if (g) setFold(g, true);
}
const SOURCE = { set: 'Your choice', simulation: 'Automatic: from the simulation', guess: 'Automatic: guessed from the name', default: 'Automatic: 3D print in the part’s colour' };
const options = current => (current == null ? '<option value="" selected disabled>Mixed</option>' : '')
  + Object.entries(S.status?.presets || {}).map(([k, v]) => `<option value="${esc(k)}"${k === current ? ' selected' : ''}>${esc(v)}</option>`).join('');
function rowHtml(part, count) {
  const x = S.mats.get(part), on = S.sel.has(part), one = on && S.sel.size === 1, n = count.get(part), name = S.status?.presets?.[x.preset] || x.preset;
  return `<div class="mat${on ? ' on' : ''}" data-part="${esc(part)}">
    <button class="mathead" aria-pressed="${on}" title="${esc(SOURCE[x.source] || '')}"><span class="sw" style="background:${esc(colorOf(part))}"></span>
      <span class="nm">${esc(x.name)}${n > 1 ? ` <span class="mute">×${n}</span>` : ''}<small>${esc(name)}</small></span>
      <span class="tag${x.source === 'set' ? ' set' : ''}">${x.source === 'set' ? 'chosen' : 'auto'}</span></button>
    ${one ? `<div class="matbody"><div class="row2">
        <select aria-label="Material">${options(x.preset)}</select>
        <input type="color" aria-label="Colour" title="Colour" value="${esc(colorOf(part))}"></div>
      <p>${esc(SOURCE[x.source] || '')}.${n > 1 ? ` This part is used ${n} times: all of them change together.` : ''}</p>
      ${x.source === 'set' ? '<button data-reset>Reset to automatic</button>' : ''}</div>` : ''}
  </div>`;
}
function multiHtml() {                  // one editor for all selected parts
  const parts = [...S.sel], xs = parts.map(p => S.mats.get(p));
  const same = f => new Set(xs.map(f)).size === 1 ? f(xs[0]) : null;
  const preset = same(x => x.preset), color = same(x => colorOf(x.part));
  const chosen = xs.filter(x => x.source === 'set').length;
  return `<div class="matbody multi"><b>${parts.length} parts</b><div class="row2">
      <select aria-label="Material">${options(preset)}</select>
      <input type="color" aria-label="Colour" title="${color ? 'Colour' : 'Colour: mixed'}" class="${color ? '' : 'mixed'}" value="${esc(color || colorOf(parts[0]))}"></div>
    <p>${color ? '' : 'Colour: Mixed. '}${chosen === 0 ? 'All automatic.' : chosen === xs.length ? 'All chosen by you.' : `${chosen} chosen by you, ${xs.length - chosen} automatic.`}</p>
    ${chosen ? '<button data-reset>Reset to automatic</button>' : ''}</div>`;
}
function paintMaterials() {
  const count = new Map();
  for (const i of S.items) count.set(i.part, (count.get(i.part) || 0) + 1);
  if ([...S.sel].some(p => !count.has(p))) S.sel = new Set([...S.sel].filter(p => count.has(p)));
  const fold = foldState(), multi = $('#matmulti');
  multi.innerHTML = S.sel.size > 1 ? multiHtml() : ''; multi.hidden = S.sel.size < 2;
  $('#matlist').innerHTML = groups().map(([g, parts]) => {
    const rows = () => parts.map(p => rowHtml(p, count)).join('');
    if (g == null) return rows();
    const open = fold[g] === true, some = parts.some(p => S.sel.has(p));
    return `<div class="ggroup"><div class="grow${some ? ' sel' : ''}" data-grp="${esc(g)}" role="button" tabindex="0" aria-expanded="${open}" title="Click folds or unfolds, Ctrl+click selects every part in the group">
      <span class="chev">${icon(open ? 'down' : 'right')}</span><span class="gn">${esc(g)}</span><span class="gc">${parts.length}</span></div>
      ${open ? `<div class="gbody">${rows()}</div>` : ''}</div>`;
  }).join('') || '<p class="mute note">No parts to show.</p>';
}
// preset and colour of each part, one PUT after the other, then one repaint; parts that were not saved are named
async function saveMaterials(parts, choose) {
  if (S.saving) return;
  S.saving = true;
  const failed = [];
  let why = '', done = 0, auto = false;
  $('#tab-materials').inert = true;
  for (const part of parts) {
    const [preset, color] = choose(S.mats.get(part));
    auto = !preset && !color;
    try { S.mats.set(part, await api(`${P}/render-materials`, { method: 'PUT', body: { part, preset, color } })); done++; }
    catch (e) { failed.push(S.mats.get(part).name); why = e.message; }
  }
  $('#tab-materials').inert = false;
  S.saving = false;
  const what = done === 1 ? S.mats.get(parts[0]).name : `${done} parts`;
  if (failed.length) toast(`Not saved: ${failed.join(', ')} (${why})`);
  else if (done) toast(auto ? `${what}: back to automatic` : `Saved: ${what}`, false);
  for (const part of parts) paintMaterial(part);
  paintMaterials(); draw();
}
const edited = el => el.closest('#matmulti') ? [...S.sel] : [el.closest('.mat').dataset.part];
const tab = $('#tab-materials');
tab.addEventListener('click', e => {
  const reset = e.target.closest('[data-reset]');
  if (reset) return saveMaterials(edited(reset).filter(p => S.mats.get(p).source === 'set'), () => [null, null]);
  const add = e.ctrlKey || e.metaKey;
  const head = e.target.closest('.grow');
  if (head) {
    const g = head.dataset.grp;
    if (add) { setFold(g, true); return select(groups().find(([n]) => n === g)[1]); }     // the whole group, as in the parts tree
    setFold(g, foldState()[g] !== true); return paintMaterials();
  }
  const row = e.target.closest('.mathead'); if (!row) return;
  const part = row.closest('.mat').dataset.part;
  if (add) return toggle(part);
  if (e.shiftKey && S.anchor) {                                                          // a range of the rows on screen
    const order = [...document.querySelectorAll('#matlist .mat')].map(el => el.dataset.part);
    const a = order.indexOf(S.anchor), b = order.indexOf(part);
    if (a >= 0) return select(order.slice(Math.min(a, b), Math.max(a, b) + 1));
  }
  S.anchor = part;
  select(S.sel.size === 1 && S.sel.has(part) ? [] : [part]);
});
tab.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.classList.contains('grow')) e.target.click(); });
tab.addEventListener('mousedown', e => { if (e.shiftKey) e.preventDefault(); });          // no text selection on Shift+click
tab.addEventListener('input', e => {        // live preview while the colour picker is open
  if (e.target.type !== 'color') return;
  for (const part of edited(e.target)) { const m = materials.get(part); m?.color.set(e.target.value); m?.emissive.set(0x000000); }
  draw();
});
tab.addEventListener('change', e => {
  const el = e.target;
  // a new material takes its own colour; a 3D print keeps the colour it had
  if (el.tagName === 'SELECT') saveMaterials(edited(el), x => [el.value, el.value === 'print' ? x.set_color : null]);
  else if (el.type === 'color') saveMaterials(edited(el), x => [x.preset, el.value]);
});

// ---------------------------------------------------------------- the panel
function paintParts() {
  const sel = $('#what'), p = S.project, opts = [];
  if (hasAssembly()) opts.push(['', 'Assembly (all parts)']);
  if (hasAssembly() || built(p).length > 1) for (const x of built(p)) opts.push([x.slug, 'Part: ' + x.name]);
  else if (built(p).length) opts.push(['', built(p)[0].name]);
  sel.innerHTML = opts.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join('');
  sel.value = S.target;
}
function paintViews() {
  const names = [...(S.viewerCam ? [['viewer', 'Viewer']] : []), ['iso', 'Iso'], ['front', 'Front'], ['right', 'Right'], ['top', 'Top'],
    ['back', 'Back'], ['left', 'Left'], ['bottom', 'Bottom']];
  const cur = S.view.name || (S.view.viewer ? 'viewer' : null);
  $('#views').innerHTML = names.map(([k, t]) => `<button data-v="${k}" class="${k === cur ? 'on' : ''}"${k === 'viewer' ? ' title="The view you had in the viewer when you opened this window"' : ''}>${t}</button>`).join('');
  $('#recentre').hidden = !(S.view.camera || S.view.viewer);
}
function paintPanel() {
  paintViews();
  for (const b of $('#looks').children) b.classList.toggle('on', b.dataset.look === S.look);
  for (const b of $('#quality').children) b.classList.toggle('on', b.dataset.q === S.quality);
  frameEl.classList.toggle('checker', S.look === 'transparent');
  $('#looks [data-look=transparent]').hidden = S.kind === 'video';
  if (S.items.length && !usable(S.type)) S.type = 'spin';
  paintVideo();
  $('#s-explode').hidden = single() || (S.kind === 'video' && S.type !== 'explode');
  $('#s-explode label').textContent = S.kind === 'video' ? 'How far' : 'Explode';
  $('#explode').min = S.kind === 'video' ? 5 : 0; $('#explode').value = Math.round(S.explode * 100);
  $('#explodev').textContent = S.explode ? `${Math.round(S.explode * 100)} %` : 'off';
  $('#custom').hidden = S.sizeKey !== 'custom';
  $('#sizelabel').textContent = `${S.width} × ${S.height} px`;
}
let sizeBad = '';
function videoProblem() {
  if (S.kind !== 'video' || S.type !== 'motion' || S.loading) return '';
  return !picked().length ? 'Tick at least one thing that moves.' : S.motionErr;
}
function paintGo() {
  const why = !S.status ? ' ' : !S.status.available ? 'Rendering is not available on this server (see the message above the picture).'
    : sizeBad ? '' : !S.loading && !S.items.length ? 'There is nothing to render yet.' : videoProblem();
  $('#renderbtn').disabled = !S.status?.available || !!sizeBad || !!videoProblem() || S.loading || !S.items.length || S.sending;
  $('#gomsg').textContent = why.trim(); $('#gomsg').hidden = !why.trim();
}
function settings() {                 // the body of a new render
  const body = { view: viewForServer(), width: S.width, height: S.height, look: S.look, quality: S.quality };
  if (S.target) body.part = S.target;
  if (S.kind === 'image') {
    body.explode = single() ? 0 : S.explode;
    if (S.cut.axis) body.cut = { ...S.cut };
    return body;
  }
  body.clip = { type: S.type, seconds: S.seconds, format: S.format };
  if (S.type === 'motion') Object.assign(body.clip, { mates: picked(), together: S.together });
  if (S.type === 'explode') body.explode = S.explode;
  if (S.type === 'cut') body.cut = { axis: S.vcut.axis, at: null, flip: S.vcut.flip };
  return body;
}
function estimateQuery() {
  const { view, clip, cut, ...plain } = settings(), q = new URLSearchParams(plain);
  if (clip) for (const [k, v] of Object.entries(clip)) q.set(k === 'type' ? 'clip' : k, Array.isArray(v) ? v.join() : v);
  if (cut) q.set('cut', `${cut.flip ? '-' : ''}${cut.axis}${cut.at == null ? '' : '=' + cut.at}`);
  return q;
}
let estT = 0, estSeq = 0;
function scheduleEstimate() {
  clearTimeout(estT);
  estT = setTimeout(async () => {
    const my = ++estSeq, el = $('#estimate');
    if (!S.items.length || videoProblem()) { el.hidden = true; return; }
    let d = null;
    try {
      const r = await fetch(`${P}/renders/estimate?${estimateQuery()}`, { cache: 'no-store' });
      if (r.ok) d = await r.json();
    } catch {}
    if (my !== estSeq) return;
    el.hidden = !(d?.seconds > 0);
    if (el.hidden) return;
    const busy = d.waiting || S.renders.some(r => !FINAL.includes(r.status));
    el.textContent = `Takes ${human(d.seconds)}.${busy ? ' Something else runs first, so it starts later.' : ''}`;
    if (d.waiting) estT = setTimeout(scheduleEstimate, 8000);              // until the server is free again
  }, 300);
}

function setSize(w, h) {
  if (S.kind === 'video') { w -= w % 2; h -= h % 2; }      // as the server does: H.264 needs even sides
  S.width = w; S.height = h; sizeFrame(); frameView(); paintPanel(); scheduleEstimate();
}
const gif = () => S.kind === 'video' && S.format === 'gif';
function sizeRule(w, h) {             // '' when the server takes this size
  if (!(w >= MIN_SIDE && h >= MIN_SIDE)) return `Each side at least ${MIN_SIDE} px.`;
  if (gif()) return w <= GIF_WIDTH && h <= CLIP_MAX[1] ? '' : `A GIF is at most ${GIF_WIDTH} px wide.`;
  if (S.kind === 'video') return Math.max(w, h) <= CLIP_MAX[0] && Math.min(w, h) <= CLIP_MAX[1] ? '' : `A video is at most ${CLIP_MAX[0]} × ${CLIP_MAX[1]} px.`;
  return w <= MAX_SIDE && h <= MAX_SIDE && w * h <= MAX_PIXELS ? '' : `Each side ${MIN_SIDE} to ${MAX_SIDE} px, at most 3840 × 2160 pixels in total.`;
}
function readCustom() {
  const w = Math.round(+$('#cw').value), h = Math.round(+$('#ch').value);
  sizeBad = sizeRule(w, h);
  $('#sizeerr').textContent = sizeBad; $('#sizeerr').hidden = !sizeBad;
  if (!sizeBad) setSize(w, h);
  paintGo();
}
const sizeList = () => gif() ? GIF_SIZES : Object.fromEntries(Object.entries(S.status.sizes).filter(([, [w, h]]) => !sizeRule(w, h)));
function fillSizes() {                // only sizes that work for what is being made
  const sizes = sizeList();
  $('#size').innerHTML = Object.entries(sizes).map(([k, [w, h]]) => `<option value="${esc(k)}">${esc(SIZE_NAMES[k] ? SIZE_NAMES[k] + ' · ' : '')}${w} × ${h}</option>`).join('')
    + '<option value="custom">Custom size…</option>';
  if (S.sizeKey !== 'custom' || sizeRule(S.width, S.height)) {
    if (!sizes[S.sizeKey]) S.sizeKey = gif() ? 'gif640' : S.kind === 'video' ? 'small' : 'medium';
    [S.width, S.height] = sizes[S.sizeKey];
    sizeFrame(); frameView();
  }
  sizeBad = ''; $('#sizeerr').hidden = true;
  $('#size').value = S.sizeKey;
}
$('#size').onchange = e => {
  S.sizeKey = e.target.value; sizeBad = ''; $('#sizeerr').hidden = true;
  if (S.sizeKey === 'custom') { $('#cw').value = S.width; $('#ch').value = S.height; paintPanel(); }
  else setSize(...sizeList()[S.sizeKey]);
  paintGo();
};
$('#cw').onchange = $('#ch').onchange = readCustom;
$('#what').onchange = e => { S.target = e.target.value; S.sel = new Set(); play(false); S.k = 0; if (S.view.viewer || S.view.camera) S.view = { name: 'iso' }; for (const p of materials.keys()) paintMaterial(p); buildModel(); };
$('#views').onclick = e => {
  const b = e.target.closest('[data-v]'); if (!b) return;
  S.view = b.dataset.v === 'viewer' ? { viewer: true } : { name: b.dataset.v };
  if (b.dataset.v === 'viewer' && S.target !== S.viewerPart) { S.target = S.viewerPart; $('#what').value = S.target; buildModel().then(frameView); }
  frameView(); paintPanel(); scheduleEstimate();
};
$('#recentre').onclick = () => {
  const d = camera.position.clone().sub(nav.target).normalize();
  S.view = { az: Math.atan2(d.x, -d.y) * 180 / Math.PI, el: Math.asin(Math.max(-1, Math.min(1, d.z))) * 180 / Math.PI };
  frameView(); paintPanel();
};
$('#looks').onclick = e => {
  const b = e.target.closest('[data-look]'); if (!b) return;
  S.look = b.dataset.look;
  contact.plane.material.uniforms.strength.value = S.look === 'transparent' ? 0.45 : 0.5;
  applyClear(); updateStudio(true); paintPanel(); scheduleEstimate();
};
$('#quality').onclick = e => { const b = e.target.closest('[data-q]'); if (!b) return; S.quality = b.dataset.q; paintPanel(); scheduleEstimate(); };
let expQueued = false;
$('#explode').oninput = e => {
  S.explode = +e.target.value / 100; paintPanel();
  if (expQueued) return;
  expQueued = true;
  requestAnimationFrame(() => { expQueued = false; if (S.kind === 'video' && !S.playing) S.k = posterFrame(); layout(); scheduleEstimate(); });
};
$('#renderbtn').onclick = async () => {
  S.sending = true; paintGo();
  play(false);
  try {
    await api(`${P}/renders`, { method: 'POST', body: settings() });
    showTab('results'); await refresh(); $('#tab-results').scrollTop = 0;
  } catch (e) { toast('Not started: ' + e.message); }
  S.sending = false; paintGo();
};
function showTab(name) {
  S.tab = name;
  for (const b of document.querySelectorAll('.tabs button')) b.setAttribute('aria-selected', String(b.dataset.tab === name));
  $('#tab-materials').hidden = name !== 'materials'; $('#tab-results').hidden = name !== 'results';
  if (S.sel.size) { for (const p of S.sel) paintMaterial(p); draw(); }
}
document.querySelectorAll('.tabs button').forEach(b => b.onclick = () => showTab(b.dataset.tab));

// ---------------------------------------------------------------- results
const cards = new Map(), seen = new Map();        // id -> element; id -> first progress seen here (for the time left)
let pollT = 0, refreshing = false;
function titleOf(r) {
  if (r.config.target !== 'part') return 'Assembly';
  return S.project.parts.find(x => x.slug === r.config.part)?.name || r.config.part;
}
function progressOf(r) {
  if (r.status === 'queued') return { text: 'Waiting for its turn: something else runs first', pct: 0 };
  const p = r.progress || {};
  if (p.stage === 'cutting') return { text: 'Cutting the model open', pct: 0.03 };
  if (r.kind === 'clip') {
    if (p.stage === 'springs') return { text: `Building the spring shapes: ${p.frame} of ${p.frames}`, pct: 0.02 };
    if (p.stage === 'encoding') return { text: 'Putting the video together', pct: 0.97 };
    if (p.stage === 'rendering' && p.frames) {
      const n = Math.min((p.frame || 0) + 1, p.frames);
      return { text: `Picture ${n} of ${p.frames}${p.eta_s > 0 ? ` · ${human(p.eta_s)} left` : ''}`, pct: 0.03 + 0.92 * (p.frame || 0) / p.frames };
    }
  }
  if (r.status === 'preparing') return { text: 'Preparing the model', pct: 0.02 };
  if (p.stage === 'shadow') return { text: 'Adding the floor shadow', pct: 0.95 };
  const s = p.sample || 0, n = p.samples || r.config.samples, now = Date.now() / 1000;
  if (!s) return { text: 'Rendering: starting', pct: 0.05 };
  if (!seen.has(r.id)) seen.set(r.id, { t: now, s });
  const first = seen.get(r.id);
  let left = p.left;
  if (left == null) left = s > first.s ? (n - s) * (now - first.t) / (s - first.s) : r.started ? (n - s) * (now - r.started) / s : null;
  return { text: `Rendering: sample ${s} of ${n}${left > 0 && s < n ? ` · about ${duration(left)} left` : s >= n ? ' · finishing' : ''}`, pct: s / n };
}
const fileName = r => `${slug}-render-${r.id}.${r.kind === 'clip' ? r.config.clip.format : 'png'}`;     // as the server names it
const resultUrl = (r, what = 'file') => `${P}/renders/${r.id}/${what}`;
function cardHtml(r) {
  const c = r.config, live = !FINAL.includes(r.status), url = resultUrl(r), clip = r.kind === 'clip' ? c.clip : null;
  const view = c.view.name ? cap(c.view.name) : 'Custom view';
  const label = { queued: 'Queued', preparing: 'Preparing', rendering: 'Rendering', done: 'Done', failed: 'Failed', cancelled: 'Cancelled' }[r.status] || r.status;
  const info = [clip ? `${CLIP_NAMES[clip.type]} · ${clip.seconds} s · ${clip.format.toUpperCase()}` : '', `${c.width} × ${c.height}`, cap(c.look), view,
    c.quality ? cap(c.quality) : '', c.explode && clip?.type !== 'spin' ? `exploded ${Math.round(c.explode * 100)} %` : '', c.cut && !clip ? 'cut open' : '',
    r.status === 'done' && r.stats?.seconds ? `took ${duration(r.stats.seconds)}` : ''].filter(Boolean).join(' · ');
  const prog = live ? progressOf(r) : null, done = r.status === 'done';
  const notes = [r.stats?.skipped?.length ? `Left out (not built): ${r.stats.skipped.join(', ')}` : '',
    r.stats?.clamped?.length ? `A spring was asked to go past its range, so it is shown at the nearest length it can have: ${r.stats.clamped.map(x => String(x).split(':')[0]).join(', ')}.` : '',
    r.stats?.uncapped?.length ? `Cut without a closed face (the shape is not a closed solid): ${r.stats.uncapped.join(', ')}.` : ''].filter(Boolean);
  return `<div class="t"><b>${esc(titleOf(r))}</b><span class="st ${esc(r.status)}">${esc(label)}</span></div>
    <div class="mute">${esc(info)}</div>
    ${prog ? `<div class="bar"><i style="width:${Math.round(prog.pct * 100)}%"></i></div><div class="prog">${esc(prog.text)}</div>` : ''}
    ${r.status === 'failed' ? `<div class="err">${esc(r.error || 'No reason was given.')}</div>` : ''}
    ${notes.map(n => `<div class="rnote">${esc(n)}</div>`).join('')}
    <div class="acts">${live ? '<button data-cancel>Cancel</button>' : ''}
      ${done ? (clip ? '<button data-play>Play</button>' : `<a href="${esc(url)}" target="_blank" rel="noopener">Open full size</a>`)
        + `<a href="${esc(url)}" download="${esc(fileName(r))}">Download ${clip ? clip.format.toUpperCase() : 'PNG'}</a>` : ''}
      ${live ? '' : '<button class="del" data-del>Delete</button>'}</div>`;
}
// a finished clip is watched here: a video in a loop, or the GIF as a picture
const overlay = $('#playov');
function openClip(r) {
  const url = resultUrl(r);
  overlay.querySelector('.pv').innerHTML = r.config.clip.format === 'gif' ? `<img src="${esc(url)}" alt="${esc(CLIP_NAMES[r.config.clip.type])}">`
    : `<video src="${esc(url)}" poster="${esc(resultUrl(r, 'poster'))}" controls loop muted playsinline autoplay></video>`;
  $('#playname').textContent = `${titleOf(r)} · ${CLIP_NAMES[r.config.clip.type]}`;
  const a = $('#playdl'); a.href = url; a.download = fileName(r); a.textContent = `Download ${r.config.clip.format.toUpperCase()}`;
  overlay.hidden = false; $('#playclose').focus();
}
// the desktop app has one window: a finished picture fills the page instead of a new tab; a click shows its real size
function openPicture(r) {
  const url = resultUrl(r);
  overlay.querySelector('.pv').innerHTML = `<img class="full" src="${esc(url)}" alt="${esc(titleOf(r))}" title="Click for actual size">`;
  overlay.querySelector('img').onclick = e => e.target.closest('.pv').classList.toggle('actual');
  $('#playname').textContent = titleOf(r);
  const a = $('#playdl'); a.href = url; a.download = fileName(r); a.textContent = 'Download PNG';
  overlay.hidden = false; $('#playclose').focus();
}
function closeClip() {
  overlay.querySelector('.pv').classList.remove('actual'); overlay.hidden = true; overlay.querySelector('.pv').innerHTML = ''; }
$('#playclose').onclick = closeClip;
overlay.addEventListener('click', e => { if (e.target === overlay) closeClip(); });
addEventListener('keydown', e => { if (e.key === 'Escape' && !overlay.hidden) closeClip(); });
function paintResults() {
  const list = $('#reslist');
  for (const [id, el] of cards) if (!S.renders.some(r => r.id === id)) { el.remove(); cards.delete(id); }
  if (!S.renders.length) list.innerHTML = '<p class="mute note">Nothing rendered yet. Press Render to make the first one.</p>';
  else list.querySelector(':scope > .note')?.remove();
  let prev = null;
  for (const r of S.renders) {
    let el = cards.get(r.id);
    if (!el) { el = document.createElement('div'); el.className = 'res'; el.dataset.id = r.id; el.innerHTML = '<div class="bd"></div>'; cards.set(r.id, el); }
    if (r.status === 'done' && !el.querySelector('.thumb')) {
      const a = document.createElement('a'), clip = r.kind === 'clip';
      a.className = 'thumb' + (r.config.look === 'transparent' ? ' checker' : '') + (clip ? ' clip' : '');
      a.href = resultUrl(r); a.title = clip ? 'Play' : 'Open full size';
      if (clip) a.dataset.play = ''; else { a.target = '_blank'; a.rel = 'noopener'; }
      a.innerHTML = `<img loading="lazy" decoding="async" alt="Render ${r.id}" src="${esc(resultUrl(r, 'poster'))}">`;
      el.prepend(a);
    }
    const html = cardHtml(r), bd = el.querySelector('.bd');
    if (el._html !== html) { bd.innerHTML = html; el._html = html; }
    const at = prev ? prev.nextSibling : list.firstChild;
    if (at !== el) list.insertBefore(el, at);
    prev = el;
  }
  $('#nres').textContent = S.renders.length ? `(${S.renders.length})` : '';
}
async function refresh() {
  clearTimeout(pollT);
  if (refreshing) return;
  refreshing = true;
  try {
    const live = () => S.renders.filter(r => !FINAL.includes(r.status)).length, before = live();
    S.renders = await api(`${P}/renders`);
    paintResults();
    if (live() !== before) scheduleEstimate();
  } catch (e) { if (e.status === 404) toast('This project is gone.'); }
  refreshing = false;
  clearTimeout(pollT);
  if (S.renders.some(r => !FINAL.includes(r.status))) pollT = setTimeout(refresh, 1000);      // only while something runs
}
$('#reslist').addEventListener('click', async e => {
  const card = e.target.closest('.res'); if (!card) return;
  const id = +card.dataset.id;
  if (e.target.closest('[data-play]')) { e.preventDefault(); return openClip(S.renders.find(r => r.id === id)); }
  if (inApp() && e.target.closest('a[target=_blank]')) { e.preventDefault(); return openPicture(S.renders.find(r => r.id === id)); }
  try {
    if (e.target.closest('[data-cancel]')) await api(`${P}/renders/${id}/cancel`, { method: 'POST' });
    else if (e.target.closest('[data-del]')) {
      if (!await ask(card.querySelector('.thumb.clip') ? 'Delete this video?' : 'Delete this picture?', { ok: 'Delete', danger: true })) return;
      await api(`${P}/renders/${id}`, { method: 'DELETE' });
    } else return;
  } catch (ex) { toast(ex.message); }
  refresh();
});

// ---------------------------------------------------------------- start
function takeHandover() {             // what the "Render" menu item left: the viewer's camera and the part it showed
  const key = `clad-render-open:${slug}`;
  let h = null;
  try { h = JSON.parse(localStorage.getItem(key)); localStorage.removeItem(key); } catch {}
  if (!h || Date.now() - h.t > 30000 || !h.camera) return false;
  S.viewerCam = h.camera; S.viewerPart = h.part || ''; S.target = S.viewerPart; S.view = { viewer: true };
  return true;
}
addEventListener('storage', e => {     // the window was already open
  if (e.key !== `clad-render-open:${slug}` || !e.newValue || !S.project || !takeHandover()) return;
  $('#what').value = S.target;
  play(false); buildModel().then(() => { frameView(); paintPanel(); });
});
async function reload() {             // parts may have been rebuilt or moved meanwhile
  try { S.project = await api(P); await loadMaterials(); } catch { return; }
  for (const part of materials.keys()) paintMaterial(part);
  await loadMates();
  await buildModel(); paintPanel(); loadMotion(); paintMaterials(); draw();
  clearTimeout(S.springT);
  if (S.project.assembly.instances.some(i => String(i.geom_key || '').endsWith('~'))) S.springT = setTimeout(reload, 2500);
}
addEventListener('focus', () => { if (S.project) { reload(); refresh(); } });
addEventListener('hashchange', () => location.reload());

async function start() {
  if (!slug) return location.replace('/');
  takeHandover();
  applyClear(); showTab('materials'); paintPanel(); sizeFrame();
  try {
    const [project, status] = await Promise.all([api(P), api('/api/render-status')]);
    S.project = project; S.status = status;
  } catch (e) {
    $('#busy').textContent = e.status === 404 ? 'This project does not exist, or it is not yours.' : 'Cannot load the project: ' + e.message;
    $('#busy').hidden = false; return;
  }
  document.title = `${S.project.name}: render`;
  $('#crumb').innerHTML = `/ <a href="/#/${esc(encodeURIComponent(slug))}">${esc(S.project.name)}</a> › <b>Render</b>`;
  if (S.target && !built(S.project).some(x => x.slug === S.target)) S.target = '';
  if (!hasAssembly()) { S.target = built(S.project).length > 1 ? (S.target || built(S.project)[0].slug) : ''; if (S.viewerCam) S.viewerPart = S.target; }
  if (!S.status.available) { $('#engine').textContent = S.status.message; $('#engine').hidden = false; }
  $('#s-kind').hidden = !S.status.clips;
  fillSizes();
  try { await loadMaterials(); } catch (e) { toast('Materials could not be loaded: ' + e.message); }
  refresh();
  await reload();
  window.CLAD_RENDER = { S, camera, nav, renderer, scene, floorMat, settings, bounds: () => bounds,
    seek: k => { play(false); showFrame(k); } };       // for the browser test
  paintGo();
}
start();
