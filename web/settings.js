// Settings page: name, connecting the Designer (your own Claude), the printer (printer.js, admins), password.
import { icon } from './icons.js';
import { ask } from './dialog.js';

const A = window.CladAccount, { jfetch, esc } = A;
// the address of the app's page on this computer
const DOOR = /^http:\/\/127\.0\.0\.1:\d+\/[0-9a-f]{32}\/$/;

// The desktop app (1.1.2+) hands over its server list (appmark.js).
function serverList() {
  if (!document.documentElement.classList.contains('app')) return null;
  try { const d = JSON.parse(sessionStorage.getItem('clad.servers')); return Array.isArray(d?.servers) ? d : null; } catch { return null; }
}

// A newer signed release the app knows of (only then is it handed over): the window goes to the app's page, which installs
// it and comes back here.
function updateButton(d) {
  if (!/^\d+\.\d+\.\d+$/.test(d?.update) || !DOOR.test(d.door)) return '';
  return `<div><button type="button" class="primary" id="s-update">Update to ${d.update}</button></div>`;
}

// Picking another entry ('' for the app's own list) sends this window to the app's page on this computer, which goes on from
// there. Without one (no 'door') the app is asked by its link, and opens a window of its own.
function switchTo(d, server) {
  if (DOOR.test(d.door)) location.href = d.door + '?to=' + encodeURIComponent(server);
  else location.href = server ? 'clad-desktop://open?server=' + encodeURIComponent(server) : 'clad-desktop://switch-server';
}

function serverCard(d) {
  if (!d) return '';
  const list = d.local ? [{ url: 'local', name: 'This PC' }, ...d.servers] : d.servers;
  const row = s => `<li><button type="button" data-server="${esc(s.url)}"${s.url === d.on ? ' aria-current="true"' : ''}>
    <span><b>${esc(s.name)}</b>${s.url === 'local' ? '' : `<small>${esc(s.url)}</small>`}</span>${s.url === d.on ? icon('check') : ''}</button></li>`;
  return `<section class="acct-card" id="s-server"><h3>Server</h3>
    <ul class="acct-servers">${list.map(row).join('')}</ul>
    <button type="button" class="linkbtn" id="s-manage">Manage</button></section>`;
}

A.pages.settings = async root => {
  const u = A.user, servers = serverList();
  root.innerHTML = `<h1>Settings</h1>
  ${updateButton(servers)}
  <section class="acct-card"><h3>Profile</h3>
    <form id="s-name" class="acct-row"><input name="name" value="${esc(u.name)}" maxlength="40" aria-label="Name"><button>Save name</button></form>
    ${u.is_admin ? '<div class="mute">admin</div>' : ''}</section>
  ${serverCard(servers)}
  <section class="acct-card" id="s-own"><h3>Connect the Designer</h3>
    <p class="mute">The Designer is your own Claude, on your own Claude plan (Claude Code or claude.ai). It works on all your projects. You sign in to Clad in the browser; Clad never sees your Claude login.</p>
    ${u.is_admin ? '<p class="mute">As an admin you can also use Claude Code on this server: ask it to watch Clad (it runs <code>clad wait</code>). It handles the projects of admins and those without an owner.</p>' : ''}
    <div id="s-mcp" class="mute">Loading…</div>
    <h4>Connected apps</h4>
    <div id="s-apps" class="mute">Loading…</div></section>
  ${u.is_admin ? '<div id="s-printer"></div>' : ''}
  <section class="acct-card"><h3>Change password</h3>
    <form id="s-pw" class="acct-col"><input type="password" name="old" placeholder="Current password" autocomplete="current-password" required>
      <input type="password" name="new" placeholder="New password (at least 8 characters)" autocomplete="new-password" required minlength="8">
      <div><button>Change password</button> <span id="s-pwmsg" class="mute"></span></div></form></section>
  <p class="mute"><a id="s-source" href="https://github.com/Koen-sys/clad" target="_blank" rel="noopener">AGPL-3.0 · source</a></p>`;
  const $ = s => root.querySelector(s);
  loadMcp($);
  $('#s-update')?.addEventListener('click', e => {
    e.target.disabled = true; e.target.textContent = 'Updating…';
    location.href = servers.door + '?update=' + encodeURIComponent(servers.on);
  });
  // the app opens it in the computer's own browser, not in the Clad window
  $('#s-source').addEventListener('click', e => {
    if (!servers?.source) return;
    e.preventDefault(); location.href = 'clad-desktop://source';
  });
  $('#s-manage')?.addEventListener('click', () => switchTo(servers, ''));
  root.querySelectorAll('[data-server]:not([aria-current])').forEach(b => b.onclick = () => switchTo(servers, b.dataset.server));
  if (u.is_admin) import('./printer.js').then(m => m.card($('#s-printer')));

  $('#s-name').onsubmit = async e => {
    e.preventDefault();
    try { A.user = await jfetch('/api/me/settings', { method: 'PUT', body: { name: new FormData(e.target).get('name') } }); A.renderMenu(); } catch (ex) { window.CladApp?.toast(ex.message, true); }
  };
  $('#s-pw').onsubmit = async e => {
    e.preventDefault(); const f = Object.fromEntries(new FormData(e.target)), m = $('#s-pwmsg'); m.textContent = '';
    try { await jfetch('/api/me/password', { method: 'POST', body: f }); e.target.reset(); m.textContent = 'Password changed. Other sessions were logged out.'; }
    catch (ex) { m.textContent = ex.message; }
  };
};

// ---- how to connect your own Claude, and which apps are connected
async function loadMcp($) {
  let d;
  try { d = await jfetch('/api/me/mcp'); } catch { $('#s-mcp').textContent = 'Not available.'; $('#s-apps').textContent = ''; return; }
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname), https = location.protocol === 'https:';
  const box = $('#s-mcp'); box.classList.remove('mute');
  if (!https && !loopback) box.innerHTML = '<p class="mcp-warn"><b>Browser sign-in needs HTTPS here.</b> Open Clad through its https:// address (ask whoever runs this server) and come back to this page.</p>';
  else if (!d.url || !d.secure) box.innerHTML = '<p class="mcp-warn">This address is not configured for sign-in. Whoever runs this server must set <code>CLAD_PUBLIC_URL</code> to it.</p>';
  else {
    const cmd = `claude mcp add --transport http clad ${d.url}`;
    box.innerHTML = `<p><b>Claude Code</b></p><ol class="mcp-steps">
      <li>Run this in a terminal:<div class="mcp-cmd"><code>${esc(cmd)}</code><button type="button" data-copy="${esc(cmd)}">Copy</button></div></li>
      <li>In Claude Code type <code>/mcp</code>, pick <b>clad</b> and sign in. Your browser opens: log in and press Allow.</li>
      <li>Ask it: <i>"Watch my Clad projects"</i>.</li></ol>
      ${https ? `<p><b>claude.ai</b></p><p class="mute">In claude.ai add a custom connector with this address (your Clad server must be reachable from the internet):</p>
      <div class="mcp-cmd"><code>${esc(d.url)}</code><button type="button" data-copy="${esc(d.url)}">Copy</button></div>` : ''}`;
    box.querySelectorAll('[data-copy]').forEach(b => b.onclick = async () => {
      try { await navigator.clipboard.writeText(b.dataset.copy); b.textContent = 'Copied'; }
      catch { const r = document.createRange(); r.selectNodeContents(b.previousElementSibling); getSelection().removeAllRanges(); getSelection().addRange(r); b.textContent = 'Selected: press Ctrl+C'; }
      setTimeout(() => b.textContent = 'Copy', 2500);
    });
  }
  renderApps($, d.apps);
}
function renderApps($, apps) {
  const el = $('#s-apps'), when = t => t ? new Date(t * 1000).toLocaleString() : 'never';
  el.innerHTML = apps.length ? apps.map(a => `<div class="mcp-app"><div><b>${esc(a.name)}</b><br><span class="mute">connected ${esc(when(a.created))} · last used ${esc(when(a.last_used))}</span></div>
    <button type="button" data-id="${a.id}">Disconnect</button></div>`).join('') : 'None yet.';
  el.querySelectorAll('[data-id]').forEach(b => b.onclick = async () => {
    if (!await ask('Disconnect this app? It has to sign in again to use Clad.', { ok: 'Disconnect', danger: true })) return;
    try { await jfetch(`/api/me/mcp/${b.dataset.id}`, { method: 'DELETE' }); } catch (ex) { window.CladApp?.toast(ex.message, true); }
    loadMcp($);
  });
}
