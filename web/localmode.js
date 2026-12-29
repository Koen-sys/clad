// Local mode (contract 41; loaded only when /api/auth/config says local). In a simulation, render or print window whose
// pack is missing, one "Install" button stands in the place of the feature. On the start page: a line when builds cannot run.
const PACK = { '/sim.html': 'sim', '/render.html': 'render', '/print.html': 'print' }[location.pathname];

async function get(path, method = 'GET') {
  const r = await fetch(path, { method });
  if (!r.ok) throw new Error(r.statusText);
  return r.json();
}

async function installer(name) {
  const find = async () => (await get('/api/local/packs')).find(p => p.pack === name);
  let p = await find();
  if (p.installed) return;
  const box = document.createElement('div');
  box.id = 'packbox';
  box.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:1000;display:flex;flex-direction:column;gap:10px;align-items:center;justify-content:center;background:var(--bg,#0B0D10)';
  box.innerHTML = '<button type="button" class="primary">Install</button><span class="mute" role="status"></span>';
  box.style.top = `${document.getElementById('top')?.offsetHeight || 0}px`;      // the header stays: the way back
  const btn = box.querySelector('button'), note = box.querySelector('span');
  document.body.appendChild(box);
  const busy = () => p.state === 'downloading' || p.state === 'unpacking';
  const show = () => {
    btn.disabled = busy();
    note.textContent = p.state === 'downloading' ? `${Math.floor(100 * p.done / (p.total || 1)) || 0}%`
      : p.state === 'unpacking' ? 'Unpacking' : p.state === 'failed' ? p.error : p.size ? `${Math.round(p.size / 1e6)} MB` : '';
  };
  const poll = async () => {
    try { p = await find(); } catch { /* try again */ }
    if (p.installed) { location.reload(); return; }
    show();
    if (busy()) setTimeout(poll, 1000);
  };
  btn.onclick = async () => {
    btn.disabled = true;
    try { p = await get(`/api/local/packs/${name}`, 'POST'); } catch (e) { p = { ...p, state: 'failed', error: e.message }; }
    show();
    setTimeout(poll, 500);
  };
  show();
  if (busy()) setTimeout(poll, 1000);
}

async function sandboxNote() {
  const { sandbox } = await get('/api/local/status');
  const wrap = document.querySelector('#home .home-wrap');
  if (!sandbox || !wrap || document.getElementById('sandboxnote')) return;
  const b = document.createElement('div');
  b.id = 'sandboxnote'; b.className = 'acct-banner'; b.textContent = sandbox;
  wrap.prepend(b);
}

(PACK ? installer(PACK) : sandboxNote()).catch(() => {});
