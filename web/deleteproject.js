import { icon } from './icons.js';
// Deleting projects: a "⋯" menu on every project card (home) and in the project header, with a confirmation modal
// where the project name has to be typed. Self-contained: it decorates the DOM that app.js renders.
const A = window.CladAccount;
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const NAMES = { own: 'Your own', resident: 'Resident', builtin: 'Built-in' };
const choices = () => ['own', ...(A?.user?.can_use_resident ? ['resident'] : []), 'builtin'];
const toast = (m, bad) => { const t = $('#toast'); if (!t) return alert(m); t.textContent = m; t.className = bad ? 'bad' : ''; t.hidden = false; setTimeout(() => t.hidden = true, 4000); };
const hashSlug = () => { const s = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)[0]; return ['login', 'signup', 'settings'].includes(s) ? null : s; };

// ---- the floating menu (one element, so it survives the home list being re-rendered every few seconds)
let menu = null;
function closeMenu() { menu?.remove(); menu = null; }
function openMenu(anchor, slug, name, { fromProject }) {
  closeMenu();
  menu = document.createElement('div'); menu.className = 'pmenu'; menu.setAttribute('role', 'menu');
  const cur = window.CLAD?.S?.project?.assistant;
  const asst = fromProject && A?.user && cur ? choices().map(v =>
    `<button role="menuitemradio" aria-checked="${cur === v}" data-assist="${v}">${cur === v ? icon('check') + ' ' : '&emsp;'}Claude: ${NAMES[v]}</button>`).join('') : '';
  menu.innerHTML = asst + '<button role="menuitem" class="danger" data-del>Delete project…</button>';
  document.body.appendChild(menu);
  if (anchor.getBoundingClientRect) {
    const r = anchor.getBoundingClientRect();
    menu.style.top = `${r.bottom + 4}px`; menu.style.left = `${Math.max(8, Math.min(r.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 8))}px`;
  } else {      // {x, y}: opened at the mouse pointer (right-click)
    menu.style.top = `${Math.max(8, Math.min(anchor.y, innerHeight - menu.offsetHeight - 8))}px`;
    menu.style.left = `${Math.max(8, Math.min(anchor.x, innerWidth - menu.offsetWidth - 8))}px`;
  }
  menu.querySelectorAll('[data-assist]').forEach(b => b.onclick = async e => {
    e.stopPropagation(); closeMenu();
    if (b.dataset.assist === cur) return;
    try {
      const p = await A.jfetch(`/api/projects/${encodeURIComponent(slug)}`, { method: 'PATCH', body: { assistant: b.dataset.assist } });
      if (window.CLAD?.S?.project?.slug === slug) window.CLAD.S.project = p;      // pollers repaint the pills and status
      toast(`Claude: ${NAMES[b.dataset.assist]}`);
    } catch (ex) { toast('Switch failed: ' + ex.message, true); }
  });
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
    document.querySelectorAll('#projlist a.card.proj').forEach(c => { if (c.getAttribute('href') === `#/${slug}`) c.remove(); });
    if (fromProject || hashSlug() === slug) location.hash = '#/';
    else window.dispatchEvent(new HashChangeEvent('hashchange'));
  };
  inp.focus();
}

// ---- home page: a "⋯" button on each card
function decorateCards() {
  document.querySelectorAll('#projlist a.card.proj').forEach(card => {
    if (card.querySelector('.pmore')) return;
    const slug = (card.getAttribute('href') || '').replace(/^#\//, ''), name = card.querySelector('.bd b')?.textContent || slug;
    const b = document.createElement('button'); b.type = 'button'; b.className = 'pmore'; b.title = 'Project actions'; b.setAttribute('aria-haspopup', 'menu');
    b.setAttribute('aria-label', `Actions for ${name}`); b.innerHTML = icon('more');
    b.onclick = e => { e.preventDefault(); e.stopPropagation(); openMenu(b, slug, name, { fromProject: false }); };
    card.appendChild(b);
  });
}
const list = $('#projlist');
if (list) list.addEventListener('contextmenu', e => {      // right-click on a card = same menu as the ⋯ button, at the pointer
  const card = e.target.closest('a.card.proj'); if (!card) return;
  e.preventDefault(); e.stopPropagation();
  const slug = (card.getAttribute('href') || '').replace(/^#\//, ''), name = card.querySelector('.bd b')?.textContent || slug;
  openMenu({ x: e.clientX, y: e.clientY }, slug, name, { fromProject: false });
});
if (list) { new MutationObserver(decorateCards).observe(list, { childList: true }); decorateCards(); }

// ---- project page: project actions live in the user menu (top right), above Settings / Log out
function fillUserMenu() {
  const um = $('#usermenu .umenu'); if (!um || um.hidden) return;
  um.querySelector('.umproj')?.remove();
  const slug = hashSlug(); if (!(slug && $('#proj') && !$('#proj').hidden)) return;
  const S = window.CLAD?.S, name = S?.project?.slug === slug ? S.project.name || slug : slug, cur = S?.project?.assistant;
  const asst = A?.user && cur ? choices().map(v =>
    `<button class="linkbtn" role="menuitemradio" aria-checked="${cur === v}" data-assist="${v}">${cur === v ? icon('check') + ' ' : '&emsp;'}Claude: ${NAMES[v]}</button>`).join('') : '';
  const sec = document.createElement('div'); sec.className = 'umproj';
  sec.innerHTML = `<div class="mute umhead">Project: ${esc(name)}</div>${asst}<button class="linkbtn umdanger" data-del>Delete project…</button><hr>`;
  um.insertBefore(sec, um.firstChild);
  sec.querySelectorAll('[data-assist]').forEach(b => b.onclick = async e => {
    e.stopPropagation(); um.hidden = true;
    if (b.dataset.assist === cur) return;
    try {
      const p = await A.jfetch(`/api/projects/${encodeURIComponent(slug)}`, { method: 'PATCH', body: { assistant: b.dataset.assist } });
      if (window.CLAD?.S?.project?.slug === slug) window.CLAD.S.project = p;
      toast(`Claude: ${NAMES[b.dataset.assist]}`);
    } catch (ex) { toast('Switch failed: ' + ex.message, true); }
  });
  sec.querySelector('[data-del]').onclick = e => { e.stopPropagation(); um.hidden = true; confirmDelete(slug, name, true); };
}
document.addEventListener('click', e => { if (e.target.closest?.('#usermenu .umbtn')) setTimeout(fillUserMenu, 0); }, true);
