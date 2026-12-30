// Deleting projects: a "⋯" menu on every project row (start page, home.js) and in the project header, with a confirmation modal
// where the project name has to be typed.
const A = window.CladAccount;
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const toast = (m, bad) => { const t = $('#toast'); if (!t) return alert(m); t.textContent = m; t.className = bad ? 'bad' : ''; t.hidden = false; setTimeout(() => t.hidden = true, 4000); };
const hashSlug = () => { const s = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)[0]; return ['login', 'signup', 'settings'].includes(s) ? null : s; };

const exportUrl = slug => `/api/projects/${encodeURIComponent(slug)}/export`;

// ---- the floating menu (one element, so it survives the home list being re-rendered every few seconds)
let menu = null;
function closeMenu() { menu?.remove(); menu = null; }
function openMenu(anchor, slug, name, { fromProject }) {
  closeMenu();
  menu = document.createElement('div'); menu.className = 'pmenu'; menu.setAttribute('role', 'menu');
  menu.innerHTML = `<a role="menuitem" href="${exportUrl(slug)}" download>Export project</a><button role="menuitem" class="danger" data-del>Delete project…</button>`;
  document.body.appendChild(menu);
  if (anchor.getBoundingClientRect) {
    const r = anchor.getBoundingClientRect();
    menu.style.top = `${r.bottom + 4}px`; menu.style.left = `${Math.max(8, Math.min(r.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 8))}px`;
  } else {      // {x, y}: opened at the mouse pointer (right-click)
    menu.style.top = `${Math.max(8, Math.min(anchor.y, innerHeight - menu.offsetHeight - 8))}px`;
    menu.style.left = `${Math.max(8, Math.min(anchor.x, innerWidth - menu.offsetWidth - 8))}px`;
  }
  menu.querySelector('[data-del]').onclick = e => { e.stopPropagation(); closeMenu(); confirmDelete(slug, name, fromProject); };
}
addEventListener('click', closeMenu);
addEventListener('keydown', e => { if (e.key === 'Escape') closeMenu(); });
addEventListener('hashchange', closeMenu);

// ---- the confirmation modal
function confirmDelete(slug, name, fromProject) {
  const d = document.createElement('div'); d.className = 'dlg-back';
  d.innerHTML = `<div class="dlg" role="alertdialog" aria-label="Delete project">
    <h2>Delete ${esc(name)}?</h2>
    <p>This deletes all parts, versions, comments and chat. It can't be undone.</p>
    <label class="mute" for="delconfirm">Type <b>${esc(name)}</b> to confirm</label>
    <input id="delconfirm" autocomplete="off" spellcheck="false" style="width:100%;margin:6px 0 12px">
    <p data-err role="alert" hidden style="color:var(--err)"></p>
    <div class="row" style="justify-content:flex-end;gap:8px"><button data-cancel>Cancel</button><button class="dangerbtn" data-ok disabled>Delete</button></div></div>`;
  document.body.appendChild(d);
  const inp = d.querySelector('#delconfirm'), ok = d.querySelector('[data-ok]');
  const close = () => { d.remove(); removeEventListener('keydown', onKey); };
  const onKey = e => { if (e.key === 'Escape') close(); };
  addEventListener('keydown', onKey);
  d.onclick = e => { if (e.target === d) close(); };
  d.querySelector('[data-cancel]').onclick = close;
  inp.oninput = () => { ok.disabled = inp.value.trim() !== name.trim(); };
  inp.onkeydown = e => { if (e.key === 'Enter' && !ok.disabled) ok.click(); };
  ok.onclick = async () => {
    ok.disabled = true; ok.textContent = 'Deleting…';
    try {
      await A.jfetch(`/api/projects/${encodeURIComponent(slug)}`, { method: 'DELETE' });
    } catch (ex) {
      ok.textContent = 'Delete'; ok.disabled = false;
      if (ex.status !== 409) return toast('Delete failed: ' + ex.message, true);
      const err = d.querySelector('[data-err]'); err.textContent = ex.message; err.hidden = false; return;
    }
    close(); toast(`Deleted ${name}`);
    window.CladHome?.removeProject(slug);
    if (fromProject || hashSlug() === slug) location.hash = '#/';
  };
  inp.focus();
}

// ---- start page: the "⋯" button of a row, or a right-click on the row
const list = $('#projlist');
const rowInfo = row => ({ slug: (row.getAttribute('href') || '').replace(/^#\//, ''), name: row.querySelector('.bd b')?.textContent || '' });
function rowMenu(at, row) {
  const { slug, name } = rowInfo(row);
  openMenu(at, slug, name, { fromProject: false });
  const m = menu, from = row.querySelector('.pmore');
  setTimeout(() => m.querySelector('[role=menuitem]')?.focus());
  m.addEventListener('keydown', e => {
    const items = [...m.querySelectorAll('[role=menuitem]')], i = items.indexOf(document.activeElement);
    const to = { ArrowDown: i + 1, ArrowUp: i - 1 }[e.key];
    if (to !== undefined) { e.preventDefault(); items[(to + items.length) % items.length].focus(); }
    else if (e.key === 'Escape' || e.key === 'Tab') { e.preventDefault(); e.stopPropagation(); closeMenu(); from?.focus(); }
  });
}
if (list) {
  list.addEventListener('click', e => {
    const b = e.target.closest('.pmore'); if (!b) return;
    e.preventDefault(); e.stopPropagation(); rowMenu(b, b.closest('a.card.proj'));
  });
  list.addEventListener('contextmenu', e => {      // right-click on a row = same menu as the ⋯ button, at the pointer
    const row = e.target.closest('a.card.proj'); if (!row) return;
    e.preventDefault(); e.stopPropagation();
    rowMenu(e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : row.querySelector('.pmore'), row);
  });
}

// ---- project page: project actions live in the user menu (top right), above Settings / Log out
function fillUserMenu() {
  const um = $('#usermenu .umenu'); if (!um || um.hidden) return;
  um.querySelector('.umproj')?.remove();
  const slug = hashSlug(); if (!(slug && $('#proj') && !$('#proj').hidden)) return;
  const S = window.CLAD?.S, name = S?.project?.slug === slug ? S.project.name || slug : slug;
  const sec = document.createElement('div'); sec.className = 'umproj';
  sec.innerHTML = `<div class="mute umhead">Project: ${esc(name)}</div><a class="linkbtn" href="${exportUrl(slug)}" download>Export project</a><button class="linkbtn umdanger" data-del>Delete project…</button><hr>`;
  um.insertBefore(sec, um.firstChild);
  sec.querySelector('[data-del]').onclick = e => { e.stopPropagation(); um.hidden = true; confirmDelete(slug, name, true); };
}
document.addEventListener('click', e => { if (e.target.closest?.('#usermenu .umbtn')) setTimeout(fillUserMenu, 0); }, true);
