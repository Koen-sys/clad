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
  ${u.can_use_resident ? `<section class="acct-card"><h3>Claude for new projects</h3>
    <div id="s-assist">
      <label class="acct-model"><input type="radio" name="assistant" value="resident" ${u.default_assistant === 'resident' ? 'checked' : ''}>
        <span><b>Resident Claude on this VM</b><br><span class="mute">Your Claude subscription. No API key needed.</span></span></label>
      <label class="acct-model"><input type="radio" name="assistant" value="builtin" ${u.default_assistant === 'builtin' ? 'checked' : ''}>
        <span><b>Built-in</b><br><span class="mute">Your API key, billed to your Console account.</span></span></label></div>
    <p class="mute">You can change this per project. Only admins can use the resident Claude; everyone else uses the built-in designer on their own key.</p></section>` : ''}
  <section class="acct-card"><h3>Claude connection</h3>
    <div id="s-status" class="acct-status"></div>
    <form id="s-key" class="acct-row"><input name="key" type="password" autocomplete="off" spellcheck="false" aria-label="Anthropic API key"
        placeholder="${u.has_api_key ? esc(u.api_key_hint) + ' (saved)' : 'sk-ant-…'}">
      <button class="primary">Save key</button><button type="button" id="s-rm" ${u.has_api_key ? '' : 'hidden'}>Remove</button></form>
    <p class="mute">Clad uses your own Anthropic Console API key; it is stored encrypted and never shown again.
      <a href="https://platform.claude.com/keys/api-keys" target="_blank" rel="noopener">Create a key</a> in the Anthropic Console.</p>
    <p class="mute">A claude.ai subscription can't be used directly, because the API bills separately. Max and Team subscribers can
      <a href="https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers" target="_blank" rel="noopener">claim their plan's monthly API credits</a>
      into a Console organization and use a key from there.</p>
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
  const refreshStatus = () => status(A.user.has_api_key ? `Connected (${A.user.api_key_hint})` : 'Not connected: add an API key to let Claude design for you.');
  refreshStatus();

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
