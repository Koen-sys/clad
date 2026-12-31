// The desktop app's window (<html class="app">, appmark.js). Its title bar already says Clad: the header shows no logo or name
// (style.css) and the brand link is a home icon. Everything stays in this one window: Clad's other pages (sim, gen, render,
// print) open in place of the current one, and no link opens a tab or a second window. In a normal tab nothing changes.
import { ICONS } from './icons.js';

const standalone = matchMedia('(display-mode: standalone)');
export const inApp = () => document.documentElement.classList.contains('app');
const FROM = 'clad.from', DRAFT = 'clad.draft';
const store = {
  get: k => { try { return sessionStorage.getItem(k); } catch { return null; } },
  set: (k, v) => { try { v == null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch {} },
};
const project = hash => { try { return decodeURIComponent(hash.replace(/^[^#]*#\/?/, '').split('/')[0]); } catch { return ''; } };

// Local mode (contract 41): these windows may need a pack first. On the start page login.js loads it.
if (['/sim.html', '/render.html', '/print.html'].includes(location.pathname))
  fetch('/api/auth/config').then(r => r.json()).then(c => c.local && import('/localmode.js')).catch(() => {});

// Before leaving the viewer in the app: where to come back to, and what was typed but not sent yet.
function remember() {
  store.set(FROM, location.pathname + location.hash);
  const typed = ['mtext', 'ctext'].map(id => document.getElementById(id)?.value || '');
  store.set(DRAFT, typed.some(Boolean) ? JSON.stringify([project(location.hash), ...typed]) : null);
}

// Opens one of Clad's own pages (sim, gen, render, print): in the app in this window, in a tab a plain window.open.
export function openWindow(url, name) {
  if (!inApp()) return window.open(url, name);
  if (location.pathname === '/') remember();
  location.assign(url);
  return window;
}

if (location.pathname === '/') {      // back in the viewer: put the unsent text back
  try {
    const [slug, mtext, ctext] = JSON.parse(store.get(DRAFT)) || [];
    if (slug && slug === project(location.hash)) {
      for (const [id, v] of [['mtext', mtext], ['ctext', ctext]]) { const el = document.getElementById(id); if (el && v) el.value = v; }
      store.set(DRAFT, null);
    }
  } catch {}
}

// The other pages' header links. The project name leads back to where the user came from (that part or the assembly). A page
// with unsaved work (window.cladLeave: sim.js, gen.js) saves first and stays, with its own message, if that fails.
let leaving = false;
if (location.pathname !== '/') document.getElementById('top')?.addEventListener('click', async e => {
  const a = e.target.closest('a[href]');
  if (!a || !inApp() || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  if (leaving) return;
  leaving = true;
  let to = a.getAttribute('href');
  const from = store.get(FROM);
  if (a.closest('#crumb') && from && project(from) === project(to)) to = from;
  if (!window.cladLeave || await window.cladLeave()) location.assign(to);
  leaving = false;
});

// Ctrl/Shift/middle click and links with a target would open a tab or a window: in the app they are plain clicks.
function onePlace(e) {
  if (!inApp() || e.button > 1 || !(e.button === 1 || e.ctrlKey || e.metaKey || e.shiftKey)) return;
  const a = e.target.closest?.('a[href]');
  if (!a) return;
  e.preventDefault(); e.stopImmediatePropagation();
  a.click();
}
addEventListener('click', onePlace, true);
addEventListener('auxclick', onePlace, true);
addEventListener('click', e => {
  const a = e.target.closest?.('a[href][target]');
  if (!a || !inApp() || e.defaultPrevented || a.target === '_self') return;
  e.preventDefault();
  location.assign(a.href);
});

const link = document.querySelector('#top .brand');
if (link) {
  const title = link.getAttribute('title');
  link.insertAdjacentHTML('beforeend', ICONS.home);
  const name = () => {
    if (inApp()) { link.title = 'All projects'; link.setAttribute('aria-label', 'All projects'); return; }
    link.removeAttribute('aria-label');
    if (title === null) link.removeAttribute('title'); else link.title = title;
  };
  standalone.addEventListener('change', name);      // (appmark.js listens first, so the class is already right)
  name();
}

// The app keeps the browser's download popup shut (contract 52): say that a download started.
let noticeT;
addEventListener('click', e => {
  if (!inApp() || !e.target.closest?.('a[download]')) return;
  if (window.CladApp) return window.CladApp.toast('Downloading', false);
  const t = document.getElementById('toast');
  if (!t) return;
  t.textContent = 'Downloading'; t.className = 'ok'; t.hidden = false;
  clearTimeout(noticeT); noticeT = setTimeout(() => { t.hidden = true; }, 3000);
}, true);
