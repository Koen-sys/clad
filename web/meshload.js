// Loads a version's view mesh (GET /api/versions/{id}/mesh.bin, see server/viewmesh.py) into the shape of mesh.json:
// positions (Float32Array), indices (Uint32Array), faceRanges [[start, count]], faces, edges (with points), vertices.

export function decodeMesh(buf) {
  const head = new DataView(buf);
  if (head.getUint32(0, true) !== 0x4d564c43 || head.getUint32(4, true) !== 2) throw new Error('not a view mesh');   // "CLVM", format 2
  const jsonLen = head.getUint32(44, true);
  const { counts: [nPos, nIdx, nFaces, nEdges, nPts], meta } = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 48, jsonLen)));
  let off = 48 + jsonLen;
  const take = (Type, n) => { const a = new Type(buf, off, n); off += a.byteLength; return a; };
  // copied out: views would keep the whole download alive (header JSON and the edge points, which become plain arrays below)
  const positions = take(Float32Array, nPos).slice(), indices = take(Uint32Array, nIdx).slice();
  const ranges = take(Uint32Array, 2 * nFaces), perEdge = take(Uint32Array, nEdges), pts = take(Float32Array, 3 * nPts);
  const faceRanges = Array.from({ length: nFaces }, (_, i) => [ranges[2 * i], ranges[2 * i + 1]]);
  // edge points are plain arrays (they are sent back to the server), rounded back to mesh.json's 4 decimals
  const r = v => Math.round(v * 1e4) / 1e4;
  let k = 0;
  meta.edges.forEach((e, i) => {
    e.points = [];
    for (let j = 0; j < perEdge[i]; j++, k += 3) e.points.push([r(pts[k]), r(pts[k + 1]), r(pts[k + 2])]);
  });
  return Object.assign(meta, { positions, indices, faceRanges });
}

// url: the JSON route (/api/versions/{id}/mesh, springs add ?length=); fallback() loads it when anything about the binary one fails.
// key: the content hash (mesh_key). With it the server lets the browser keep the answer (f: the format decoded here).
export async function loadMesh(url, fallback, key) {
  try {
    let bin = url.replace(/\/mesh(?=\?|$)/, '/mesh.bin');
    if (key) bin += `${bin.includes('?') ? '&' : '?'}k=${key}&f=2`;
    const r = await fetch(bin);
    if (!r.ok) throw new Error(`mesh.bin: ${r.status}`);
    return decodeMesh(await r.arrayBuffer());
  } catch (e) {
    console.warn(e);
    return fallback();
  }
}
