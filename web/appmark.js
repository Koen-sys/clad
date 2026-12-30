// Is this the desktop app's window? Either sign counts: display-mode: standalone, or the mark the app's connect page puts on
// the address (?app=1), remembered for this browser profile. Sets <html class="app"> before the page is drawn, so that the
// app look (style.css) never flashes the second logo. A classic script in <head> on purpose.
// With it the app says its version (&appv=, or #appv= for a server of its own), remembered the same way: what the page may
// ask of the app (settings.js).
(() => {
  const standalone = matchMedia('(display-mode: standalone)');
  const url = new URL(location.href), mark = url.searchParams.get('app') === '1';
  const own = url.hash.match(/^#appv=([0-9.]+)$/), version = own ? own[1] : url.searchParams.get('appv');
  let marked = mark;
  try {
    if (mark) localStorage.setItem('clad.app', '1');
    marked ||= localStorage.getItem('clad.app') === '1';
    if (version) localStorage.setItem('clad.appv', version);
    else if (mark) localStorage.removeItem('clad.appv');      // an older app
  } catch {}
  if (mark || own) {
    url.searchParams.delete('app'); url.searchParams.delete('appv');
    if (own) url.hash = '';
    history.replaceState(history.state, '', url.pathname + url.search + url.hash);
  }
  const set = () => document.documentElement.classList.toggle('app', marked || standalone.matches);
  standalone.addEventListener('change', set);
  set();
})();
