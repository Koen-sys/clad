// In an app window (display-mode: standalone, the desktop app) the window's title bar already says Clad: the header shows
// no logo or name (style.css), and the brand link is a home icon. In a normal tab nothing changes.
import { ICONS } from './icons.js';

const app = matchMedia('(display-mode: standalone)');

// Opens one of Clad's own windows (sim, gen, render, print). From the app window it asks for a popup, which the browser
// shows as an app window too, not as a tabbed browser window with an address bar. In a tab: a plain window.open.
export function openWindow(url, name) {
  if (!app.matches) return window.open(url, name);
  return window.open(url, name, `popup,width=${Math.min(1400, screen.availWidth)},height=${Math.min(900, screen.availHeight)}`);
}

const link = document.querySelector('#top .brand');
if (link) {
  const title = link.getAttribute('title');
  link.insertAdjacentHTML('beforeend', ICONS.home);
  const name = () => {
    if (app.matches) { link.title = 'All projects'; link.setAttribute('aria-label', 'All projects'); return; }
    link.removeAttribute('aria-label');
    if (title === null) link.removeAttribute('title'); else link.title = title;
  };
  app.addEventListener('change', name);
  name();
}
