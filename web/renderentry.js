// Entry point to the render window (contract 21): one "Render" item in a project's "..." menu, wherever that menu exists
// (home cards, and the project section of the user menu). Self-contained: it adds the item to the menus deleteproject.js
// builds. From an open project the viewer's camera (and the part shown) is handed over through localStorage.
// The toolbar's Tools menu (tools.js) opens the same window through renderProject().
const route = () => location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)[0];
let card = null;                                   // slug of the home card whose menu was opened last
const cardSlug = e => {
  const c = e.target.closest?.('a.card.proj');
  if (c) card = (c.getAttribute('href') || '').replace(/^#\//, '');
};
document.addEventListener('click', cardSlug, true);
document.addEventListener('contextmenu', cardSlug, true);

function viewerState(slug) {
  const V = window.CLAD, S = V?.S;
  if (!S || S.project?.slug !== slug || document.getElementById('proj')?.hidden) return {};
  const part = S.view === 'part' ? S.part?.slug : null;
  if (!(S.view === 'asm' || (part && S.versionId))) return {};
  return { part, camera: { position: V.camera.position.toArray(), target: V.nav.target.toArray(), up: V.camera.up.toArray(), fov: V.camera.fov } };
}
function openRender(slug, state) {
  try { localStorage.setItem(`clad-render-open:${slug}`, JSON.stringify({ t: Date.now(), ...state })); } catch {}
  window.open(`/render.html#/${encodeURIComponent(slug)}`, `clad-render-${slug}`);
}
// The open project as the viewer shows it. Call it right in the click, so pop-up blockers allow the window.
export const renderProject = slug => openRender(slug, viewerState(slug));
function addItem(menu, slug, fromProject) {
  if (!slug || menu.querySelector('[data-render]')) return;
  const b = document.createElement('button');
  b.type = 'button'; b.dataset.render = ''; b.textContent = 'Render'; b.setAttribute('role', 'menuitem');
  if (menu.classList.contains('umproj')) b.className = 'linkbtn';
  b.onclick = e => {
    e.stopPropagation();
    const um = menu.closest('.umenu'); if (um) um.hidden = true; else menu.remove();
    openRender(slug, fromProject ? viewerState(slug) : {});
  };
  menu.insertBefore(b, menu.querySelector('[data-del]'));
}
new MutationObserver(list => {
  for (const m of list) for (const n of m.addedNodes) {
    if (n.classList?.contains('pmenu')) addItem(n, card, false);
    else if (n.classList?.contains('umproj')) addItem(n, route(), true);
  }
}).observe(document.body, { childList: true, subtree: true });
