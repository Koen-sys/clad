// Cosmetic threads (contract 22): a threaded cylinder stays a plain cylinder, its pixels are shaded like a thread.
// mesh.faces[i].thread (server/threads_runtime.py) goes into per-vertex attributes of that face (every face has its own
// vertices) and the face material is patched, so colours, clipping, visibility and explode follow as for any part.
// Meshes without threads get no attributes and keep the stock shader.
import * as THREE from 'three';

export const threadsOn = { value: 1 };      // 0 while a thumbnail is drawn
const FAR = 1e6;                            // a thread end at (or past) the end of its face: no end line

// -> {aTO, aTD, aTP, aTS} for geo.setAttribute, or null when nothing is threaded
export function threadAttributes(mesh) {
  if (!mesh.faces?.some(f => f.thread)) return null;
  const n = mesh.positions.length / 3, P = mesh.positions, I = mesh.indices;
  const make = k => new THREE.BufferAttribute(new Float32Array(n * k), k);
  const out = { aTO: make(3), aTD: make(3), aTP: make(3), aTS: make(4) };
  mesh.faces.forEach((f, fid) => {
    const t = f.thread; if (!t) return;
    const [start, count] = mesh.faceRanges[fid], verts = I.slice(3 * start, 3 * (start + count));
    const [ox, oy, oz] = t.origin, [dx, dy, dz] = t.dir;
    let lo = Infinity, hi = -Infinity;
    for (const v of verts) { const h = (P[3 * v] - ox) * dx + (P[3 * v + 1] - oy) * dy + (P[3 * v + 2] - oz) * dz; lo = Math.min(lo, h); hi = Math.max(hi, h); }
    const span = [[t.from, t.to], ...(t.more || [])].flatMap(([a, b]) => [a <= lo + 0.02 ? -FAR : a, b >= hi - 0.02 ? FAR : b]);
    if (span.length < 4) span.push(2 * FAR, -2 * FAR);
    for (const v of verts) {
      out.aTO.setXYZ(v, ox, oy, oz); out.aTD.setXYZ(v, dx, dy, dz);
      out.aTP.setXYZ(v, t.pitch, t.starts * (t.left ? -1 : 1), t.internal ? -1 : 1);
      out.aTS.setXYZW(v, ...span);
    }
  });
  return out;
}

const VARYINGS = 'varying vec3 vTPos; varying vec3 vTO; varying vec3 vTD; varying vec3 vTP; varying vec4 vTS;';

// phase u (in pitches) = h / pitch - hand*starts * angle / 2pi, angle counterclockwise about dir: a right-hand thread
// has its ridges climbing along dir as the angle grows. The radial normal is computed per pixel (not from the facets),
// and the screen footprint from the gradient of u, which has no seam where the angle wraps.
const FRAGMENT = /* glsl */`
{
  vec3 qx = dFdx(vTPos), qy = dFdy(vTPos);
  if (vTP.x > 0.0 && uThreadOn > 0.5) {
    float P = vTP.x, starts = floor(vTP.y + 0.5), sgn = vTP.z;
    vec3 d = normalize(vTD), q = vTPos - vTO;
    float h = dot(q, d);
    vec3 rv = q - d * h;
    float r = max(length(rv), 1e-4);
    vec3 er = rv / r, around = cross(d, er);
    vec3 e1 = normalize(cross(d, abs(d.z) < 0.9 ? vec3(0.0, 0.0, 1.0) : vec3(1.0, 0.0, 0.0)));
    float u = h / P - starts * atan(dot(er, cross(d, e1)), dot(er, e1)) / (2.0 * PI);
    vec3 grad = d - around * (starts * P / (2.0 * PI * r));                  // gradient of u, times the pitch
    float fw = length(vec2(dot(grad, qx), dot(grad, qy))) / P;              // pitches per pixel
    float mmpx = max(length(vec2(dot(d, qx), dot(d, qy))), 1e-6);           // mm of the axis per pixel
    float inside = max(step(vTS.x, h) * step(h, vTS.y), step(vTS.z, h) * step(h, vTS.w));
    float fade = 1.0 - smoothstep(0.17, 0.36, fw);                          // gone below about 3 pixels per pitch
    float t = abs(2.0 * fract(u) - 1.0);                                    // 0 middle of the root, 1 of the crest
    float w = clamp(fw, 0.015, 0.3);
    float flank = smoothstep(0.2 - w, 0.2 + w, t) * (1.0 - smoothstep(0.8 - w, 0.8 + w, t));
    float root = 1.0 - smoothstep(0.2 - w, 0.8 + w, t);
    if (inside > 0.5) {
      vec3 nObj = normalize(sgn * er - 0.85 * sign(fract(u) - 0.5) * flank * fade * normalize(grad));
      normal = normalize(normalMatrix * nObj);
      diffuseColor.rgb *= mix(0.8, 1.04 - 0.46 * root, fade);
    }
    vec4 ends = abs(vec4(h) - vTS) / mmpx;
    float line = 1.0 - smoothstep(0.5, 1.3, min(min(ends.x, ends.y), min(ends.z, ends.w)));
    diffuseColor.rgb *= 1.0 - 0.75 * line;
  }
}`;

export function threadMaterial(m) {
  m.onBeforeCompile = s => {
    s.uniforms.uThreadOn = threadsOn;
    s.vertexShader = s.vertexShader
      .replace('#include <common>', `#include <common>\nattribute vec3 aTO; attribute vec3 aTD; attribute vec3 aTP; attribute vec4 aTS; ${VARYINGS}`)
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvTPos = position; vTO = aTO; vTD = aTD; vTP = aTP; vTS = aTS;');
    s.fragmentShader = s.fragmentShader
      .replace('#include <common>', `#include <common>\nuniform float uThreadOn; uniform mat3 normalMatrix; ${VARYINGS}`)
      .replace('#include <normal_fragment_maps>', '#include <normal_fragment_maps>\n' + FRAGMENT);
  };
  m.customProgramCacheKey = () => 'clad-thread';
  return m;
}

// gives geo and material the thread look (no-op for unthreaded meshes); attrs: reuse a threadAttributes() result
export function addThreads(geo, material, mesh, attrs = threadAttributes(mesh)) {
  if (!attrs) return;
  for (const [k, a] of Object.entries(attrs)) geo.setAttribute(k, a);
  threadMaterial(material);
}

export const threadText = f => f?.thread ? ` · ${f.thread.internal ? 'internal' : 'external'} thread ${f.thread.label}` : '';
