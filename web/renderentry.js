// Entry point to the render window (contract 21): the toolbar's Tools menu (tools.js) opens it through renderProject().
// The viewer's camera (and the part shown) is handed over through localStorage.
import { openWindow } from './appwindow.js';

function viewerState(slug) {
  const V = window.CLAD, S = V?.S;
  if (!S || S.project?.slug !== slug || document.getElementById('proj')?.hidden) return {};
  const part = S.view === 'part' ? S.part?.slug : null;
  if (!(S.view === 'asm' || (part && S.versionId))) return {};
  return { part, camera: { position: V.camera.position.toArray(), target: V.nav.target.toArray(), up: V.camera.up.toArray(), fov: V.camera.fov } };
}
function openRender(slug, state) {
  try { localStorage.setItem(`clad-render-open:${slug}`, JSON.stringify({ t: Date.now(), ...state })); } catch {}
  openWindow(`/render.html#/${encodeURIComponent(slug)}`, `clad-render-${slug}`);
}
// The open project as the viewer shows it. Call it right in the click, so pop-up blockers allow the window.
export const renderProject = slug => openRender(slug, viewerState(slug));
