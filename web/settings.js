// Settings page: name, Claude connection (API key + model), usage, password.
const A = window.CladAccount, { jfetch, esc } = A;

const MODELS = [
  ['claude-opus-5-5', 'Opus 5.5', 'Best results. $4 / $20 per million input / output tokens.'],
  ['claude-sonnet-5-5', 'Sonnet 5.5', 'Faster. $2 / $10 per million tokens.'],
  ['claude-haiku-5-5', 'Haiku 5.5', 'Cheapest. $0.10 / $0.50 per million tokens.'],
];
const nf = n => (n || 0).toLocaleString();

A.pages.settings = async root => {
  const u = A.user;
  root.innerHTML = `<h1>Settings</h1>
  <section class="acct-card"><h3>Profile</h3>
    <form id="s-name" class="acct-row"><input name="name" value="${esc(u.name)}" maxlength="80" aria-label="Name"><button>Save name</button></form>
    <div class="mute">${esc(u.email)}${u.is_admin ? ' · admin' : ''}</div></section>
  <section class="acct-card" id="s-own"><h3>Your own Claude (subscription)</h3>
    <p class="mute">Use Claude Code or claude.ai with your own Claude plan. You sign in to Clad in the browser; Clad never sees your Claude login and needs no API key.</p>
    <div id="s-mcp" class="mute">Loading…</div>
    <h4>Connected apps</h4>
    <div id="s-apps" class="mute">Loading…</div></section>
  <section class="acct-card"><h3>Claude for new projects</h3>
    <div id="s-assist">
      <label class="acct-model"><input type="radio" name="assistant" value="own" ${u.default_assistant === 'own' ? 'checked' : ''}>
        <span><b>Your own Claude</b><br><span class="mute">Your subscription, through the connection above. No API key needed.</span></span></label>
      ${u.can_use_resident ? `<label class="acct-model"><input type="radio" name="assistant" value="resident" ${u.default_assistant === 'resident' ? 'checked' : ''}>
        <span><b>Resident Claude on this VM</b><br><span class="mute">The VM owner's Claude subscription. Admins only.</span></span></label>` : ''}
      <label class="acct-model"><input type="radio" name="assistant" value="builtin" ${u.default_assistant === 'builtin' ? 'checked' : ''}>
        <span><b>Built-in</b><br><span class="mute">Your API key, billed to your Console account.</span></span></label></div>
    <p class="mute">You can change this per project in the project menu.</p></section>
  <section class="acct-card"><h3>API key (alternative, for the built-in Claude)</h3>
    <div id="s-status" class="acct-status"></div>
    <form id="s-key" class="acct-row"><input name="key" type="password" autocomplete="off" spellcheck="false" aria-label="Anthropic API key"
        placeholder="${u.has_api_key ? esc(u.api_key_hint) + ' (saved)' : 'sk-ant-…'}">
      <button class="primary">Save key</button><button type="button" id="s-rm" ${u.has_api_key ? '' : 'hidden'}>Remove</button></form>
    <p class="mute">Clad uses your own Anthropic Console API key; it is stored encrypted and never shown again.
      <a href="https://platform.claude.com/keys/api-keys" target="_blank" rel="noopener">Create a key</a> in the Anthropic Console.</p>
    <p class="mute">An API key is billed separately from a claude.ai subscription. To work on your subscription, connect your own Claude above instead.</p>
    <h3 style="margin-top:16px">Model</h3>
    <div id="s-models">${MODELS.map(([id, n, d]) => `<label class="acct-model"><input type="radio" name="model" value="${id}" ${u.model === id ? 'checked' : ''}>
      <span><b>${n}</b><br><span class="mute">${d}</span></span></label>`).join('')}</div></section>
  <section class="acct-card"><h3>Usage, last 30 days</h3><div id="s-usage" class="mute">Loading…</div></section>
  <section class="acct-card"><h3>Change password</h3>
    <form id="s-pw" class="acct-col"><input type="password" name="old" placeholder="Current password" autocomplete="current-password" required>
      <input type="password" name="new" placeholder="New password (at least 8 characters)" autocomplete="new-password" required minlength="8">
      <div><button>Change password</button> <span id="s-pwmsg" class="mute"></span></div></form></section>`;
  const $ = s => root.querySelector(s);
  const status = (txt, bad) => { const el = $('#s-status'); el.textContent = txt; el.className = 'acct-status ' + (bad ? 'bad' : u.has_api_key ? 'ok' : ''); };
  const refreshStatus = () => status(A.user.has_api_key ? `API key saved (${A.user.api_key_hint})` : 'No API key saved (only the built-in Claude needs one).');
  refreshStatus();

  loadMcp($);

  $('#s-name').onsubmit = async e => {
    e.preventDefault();
    try { A.user = await jfetch('/api/me/settings', { method: 'PUT', body: { name: new FormData(e.target).get('name') } }); A.renderMenu(); } catch (ex) { alert(ex.message); }
  };
  $('#s-key').onsubmit = async e => {
    e.preventDefault(); const key = new FormData(e.target).get('key').trim(); if (!key) return;
    status('Checking the key…'); const btn = e.submitter; if (btn) btn.disabled = true;
    try {
      A.user = await jfetch('/api/me/settings', { method: 'PUT', body: { api_key: key } });
      e.target.reset(); sessionStorage.removeItem('clad_banner'); u.has_api_key = true; refreshStatus(); $('#s-rm').hidden = false;
      e.target.key.placeholder = A.user.api_key_hint + ' (saved)';
    } catch (ex) { status(ex.message, true); }
    if (btn) btn.disabled = false;
  };
  $('#s-rm').onclick = async () => {
    if (!confirm('Remove your API key? Claude will stop answering until you add one.')) return;
    A.user = await jfetch('/api/me/api_key', { method: 'DELETE' }); u.has_api_key = false; $('#s-rm').hidden = true; $('#s-key').key.placeholder = 'sk-ant-…'; refreshStatus();
  };
  root.querySelectorAll('#s-assist input').forEach(i => i.onchange = async () => {
    try { A.user = await jfetch('/api/me/settings', { method: 'PUT', body: { default_assistant: i.value } }); } catch (ex) { alert(ex.message); }
  });
  root.querySelectorAll('#s-models input').forEach(i => i.onchange = async () => {
    try { A.user = await jfetch('/api/me/settings', { method: 'PUT', body: { model: i.value } }); } catch (ex) { alert(ex.message); }
  });
  $('#s-pw').onsubmit = async e => {
    e.preventDefault(); const f = Object.fromEntries(new FormData(e.target)), m = $('#s-pwmsg'); m.textContent = '';
    try { await jfetch('/api/me/password', { method: 'POST', body: f }); e.target.reset(); m.textContent = 'Password changed. Other sessions were logged out.'; }
    catch (ex) { m.textContent = ex.message; }
  };
  try {
    const g = await jfetch('/api/me/usage');
    $('#s-usage').innerHTML = g.runs ? `${nf(g.runs)} run${g.runs === 1 ? '' : 's'} · ${nf(g.input_tokens)} input tokens · ${nf(g.output_tokens)} output tokens
      · ${nf(g.cache_read_tokens)} cache-read · ${nf(g.cache_write_tokens)} cache-write` : 'No designer runs yet.';
  } catch { $('#s-usage').textContent = 'Usage is not available.'; }
};

// ---- your own Claude: how to connect, and which apps are connected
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
    if (!confirm('Disconnect this app? It has to sign in again to use Clad.')) return;
    try { await jfetch(`/api/me/mcp/${b.dataset.id}`, { method: 'DELETE' }); } catch (ex) { alert(ex.message); }
    loadMcp($);
  });
}
