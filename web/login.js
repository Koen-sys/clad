import { icon } from './icons.js';
// Accounts: session state, login/signup pages, header user menu, route guard.
// Loaded before app.js; app.js calls CladAccount.handleRoute() / onUnauth() (small hooks).
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

async function jfetch(path, opt = {}) {
  const r = await fetch(path, { headers: opt.form ? {} : { 'Content-Type': 'application/json' }, ...opt,
    body: opt.body && !opt.form && typeof opt.body !== 'string' ? JSON.stringify(opt.body) : opt.body });
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') ? await r.json().catch(() => null) : null;
  if (!r.ok) { const e = new Error(typeof data?.detail === 'string' ? data.detail : r.statusText); e.status = r.status; throw e; }
  return data;
}

const A = window.CladAccount = { user: null, cfg: { signup: true }, loaded: false, pages: {}, jfetch, esc };

function root() {
  let el = $('#acct');
  if (!el) { el = document.createElement('main'); el.id = 'acct'; el.hidden = true; document.body.appendChild(el); }
  return el;
}

A.load = async () => {
  try { A.user = await jfetch('/api/auth/me'); } catch { A.user = null; }
  try { A.cfg = await jfetch('/api/auth/config'); } catch { /* keep defaults */ }
  A.loaded = true; A.renderMenu();
  if (A.cfg.local) import('/localmode.js');
  // the MCP consent page sends logged-out users here with ?next=/oauth/authorize?...: go back there after log in / sign up
  const back = new URLSearchParams(location.search).get('next');
  if (back && back.startsWith('/oauth/authorize?')) {
    if (A.user) { sessionStorage.removeItem('clad_next'); location.replace(back); return; }
    sessionStorage.setItem('clad_next', back);
  }
  const home = $('#presence'); if (home) home.hidden = !!A.user && !A.user.is_admin;   // the card about the session on this server is for admins
  A.afterLoad?.();
};

A.renderMenu = () => {
  const m = $('#usermenu'); if (!m) return;
  if (!A.user) { m.innerHTML = A.loaded ? '<a href="#/login">Log in</a>' : ''; return; }
  m.innerHTML = `<button class="umbtn" aria-haspopup="true">${esc(A.user.name || A.user.email)} ${icon('down')}</button>
    <div class="umenu" hidden><div class="mute">${esc(A.user.email)}</div><a href="#/settings">Settings</a>${A.cfg.local ? '' : '<button class="linkbtn" data-logout>Log out</button>'}</div>`;
  const btn = m.querySelector('.umbtn'), menu = m.querySelector('.umenu');
  btn.onclick = e => { e.stopPropagation(); menu.hidden = !menu.hidden; };
  menu.onclick = e => { if (e.target.dataset.logout !== undefined) A.logout(); else if (e.target.tagName === 'A') menu.hidden = true; };
};
addEventListener('click', () => { const m = $('#usermenu .umenu'); if (m) m.hidden = true; });

A.logout = async () => {
  try { await jfetch('/api/auth/logout', { method: 'POST' }); } catch { /* ignore */ }
  A.user = null; sessionStorage.removeItem('clad_next'); location.hash = '#/login'; location.reload();
};

// An API call came back 401: remember where we were going and show the login page.
A.onUnauth = () => {
  if (/^#\/(login|signup)/.test(location.hash)) return;
  if (location.hash && !/^#\/?$/.test(location.hash)) sessionStorage.setItem('clad_next', location.hash);
  A.user = null; A.renderMenu(); location.hash = '#/login';
};

function show(html) {
  $('#home').hidden = true; $('#proj').hidden = true; $('#crumb').textContent = ''; $('#buildinfo').textContent = '';
  const r = root(); r.hidden = false; r.innerHTML = html; return r;
}

// Called at the start of app.js route(). Returns true when it handled the route (login, signup, settings).
A.handleRoute = () => {
  const first = location.hash.replace(/^#\/?/, '').split('/')[0].split('?')[0];
  if (first !== 'login' && first !== 'signup' && first !== 'settings') { root().hidden = true; return false; }
  if (!A.loaded) { show('<div class="acct-card"><p class="mute">Loading…</p></div>'); A.afterLoad = () => { A.afterLoad = null; dispatchEvent(new HashChangeEvent('hashchange')); }; return true; }
  if (first === 'settings') {
    if (!A.user) { sessionStorage.setItem('clad_next', '#/settings'); location.hash = '#/login'; return true; }
    A.pages.settings ? A.pages.settings(show('<div class="acct-wrap" id="settings"></div>').firstElementChild) : show('<p>Settings are not available.</p>');
    return true;
  }
  if (A.user) { location.hash = '#/'; return true; }
  if (first === 'signup' && !A.cfg.signup) { location.hash = '#/login'; return true; }
  authPage(first);
  return true;
};

function authPage(kind) {
  const signup = kind === 'signup';
  const r = show(`<div class="acct-card auth"><div class="acct-brand"><img src="/logo.png" alt="">Clad</div>
    <p class="mute">${signup ? 'Create an account to design and review 3D parts.' : 'Log in to your projects.'}</p>
    <form id="authform" autocomplete="on">
      ${signup ? '<label>Name<input name="name" autocomplete="name" placeholder="Your name"></label>' : ''}
      <label>Email<input name="email" type="email" autocomplete="email" required autofocus></label>
      <label>Password<input name="password" type="password" required minlength="${signup ? 8 : 1}" autocomplete="${signup ? 'new-password' : 'current-password'}">
        ${signup ? '<span class="mute">At least 8 characters</span>' : ''}</label>
      <div class="acct-err" id="autherr" role="alert" hidden></div>
      <button class="primary" id="authbtn">${signup ? 'Create account' : 'Log in'}</button>
    </form>
    <p class="mute">${signup ? 'Already have an account? <a href="#/login">Log in</a>' : (A.cfg.signup ? 'New here? <a href="#/signup">Create an account</a>' : 'Sign-ups are closed on this server.')}</p></div>`);
  const f = r.querySelector('#authform'), err = r.querySelector('#autherr');
  f.onsubmit = async e => {
    e.preventDefault(); err.hidden = true; r.querySelector('#authbtn').disabled = true;
    const v = Object.fromEntries(new FormData(f));
    try {
      await jfetch(signup ? '/api/auth/signup' : '/api/auth/login', { method: 'POST', body: v });
      if (signup) sessionStorage.setItem('clad_banner', '1');
      const next = sessionStorage.getItem('clad_next') || '#/'; sessionStorage.removeItem('clad_next');
      if (next.startsWith('/oauth/authorize?')) { location.replace(next); return; }
      location.hash = next; location.reload();
    } catch (ex) { err.textContent = ex.message; err.hidden = false; r.querySelector('#authbtn').disabled = false; }
  };
}

// Is anything connected that would answer? A Claude app signed in over MCP, or (admins) the session on this server.
async function connected() {
  try {
    if ((await jfetch('/api/me/mcp')).apps.length) return true;
    return A.user.is_admin && (await jfetch('/api/presence')).connected;
  } catch { return true; }    // unknown: no banner
}

// One-time banner on the home page after signup, only while nothing is connected.
A.homeBanner = async () => {
  if (!A.user || !sessionStorage.getItem('clad_banner')) return;
  const done = await connected(), wrap = $('#home .home-wrap'), old = $('#designerbanner');
  if (done) return old?.remove();
  if (!wrap || old) return;
  const b = document.createElement('div'); b.id = 'designerbanner'; b.className = 'acct-banner';
  b.innerHTML = `<div><b>Connect the Designer to get to work.</b> Connect your own Claude in <a href="#/settings">Settings</a>, then describe a part or import one.${
    A.user.is_admin ? ' On this server you can also open Claude Code and ask it to watch Clad (<code>clad wait</code>).' : ''}</div><button class="linkbtn" title="Dismiss" aria-label="Dismiss">${icon('x')}</button>`;
  b.querySelector('button').onclick = () => { sessionStorage.removeItem('clad_banner'); b.remove(); };
  wrap.prepend(b);
};
addEventListener('hashchange', () => setTimeout(A.homeBanner, 50));

A.load().then(() => A.homeBanner());
