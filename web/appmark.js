// Is this the desktop app's window? Either sign counts: display-mode: standalone, or the mark the app's connect page puts on
// the address (?app=1), remembered for this browser profile. Sets <html class="app"> before the page is drawn, so that the
// app look (style.css) never flashes the second logo. A classic script in <head> on purpose.
(() => {
  const standalone = matchMedia('(display-mode: standalone)');
  const url = new URL(location.href), mark = url.searchParams.get('app') === '1';
  let marked = mark;
  try {
    if (mark) localStorage.setItem('clad.app', '1');
    marked ||= localStorage.getItem('clad.app') === '1';
  } catch {}
  if (mark) { url.searchParams.delete('app'); history.replaceState(history.state, '', url.pathname + url.search + url.hash); }
  const set = () => document.documentElement.classList.toggle('app', marked || standalone.matches);
  standalone.addEventListener('change', set);
  set();
})();
