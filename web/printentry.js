// Entry point to the print window (contract 23): the "Print" link in the assembly's export row and in a part's downloads
// (web/app.js writes <a data-print href="/print.html#/<project>[/<part>]">). A plain click opens it in its own window, one per
// project; Ctrl+click and middle-click keep doing what they do on any link.
import { openWindow } from './appwindow.js';

const style = document.createElement('style');
style.textContent = '.dl a[data-print]{background:var(--acc);border-color:var(--acc);color:var(--on-acc);font-weight:600}'
  + '.dl a[data-print]:hover{background:var(--acc2);border-color:var(--acc2)}';
document.head.appendChild(style);

document.addEventListener('click', e => {
  const a = e.target.closest?.('a[data-print]');
  if (!a || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  const href = a.getAttribute('href'), slug = href.split('#/')[1]?.split('/')[0] || '';
  const w = openWindow(href, `clad-print-${decodeURIComponent(slug)}`);
  if (w) { e.preventDefault(); w.focus(); }          // blocked pop-up: the link still navigates
});
