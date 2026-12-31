// Is this the desktop app's window? Either sign counts: display-mode: standalone, or the mark the app's connect page puts on
// the address (?app=1), remembered for this browser profile. Sets <html class="app"> before the page is drawn, so that the
// app look (style.css) never flashes the second logo. A classic script in <head> on purpose.
// From 1.1.2 the app also hands over its server list (#servers=, after #appv= for a server of its own), kept for this window
// only (settings.js). Its other marks (appv, appname) are for older servers' pages: here they only leave the address.
(() => {
  const standalone = matchMedia('(display-mode: standalone)');
  const url = new URL(location.href), mark = url.searchParams.get('app') === '1';
  const own = url.hash.match(/^#appv=[0-9.]+(?:&servers=([^&]*))?$/);
  const list = own ? own[1] : mark ? url.hash.match(/^#servers=([^&]*)$/)?.[1] : undefined;
  let marked = mark;
  try {
    if (mark) localStorage.setItem('clad.app', '1');
    marked ||= localStorage.getItem('clad.app') === '1';
  } catch {}
  try {
    if (list) sessionStorage.setItem('clad.servers', decodeURIComponent(list));
    else if (mark || own) sessionStorage.removeItem('clad.servers');      // an older app
  } catch {}
  if (mark || own) {
    url.searchParams.delete('app'); url.searchParams.delete('appv'); url.searchParams.delete('appname');
    if (own || list) url.hash = '';
    history.replaceState(history.state, '', url.pathname + url.search + url.hash);
  }
  const set = () => document.documentElement.classList.toggle('app', marked || standalone.matches);
  standalone.addEventListener('change', set);
  set();
})();
