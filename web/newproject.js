import { icon } from './icons.js';
// New project dialog (import a part / describe it) and image attachments in the chat box.
const A = window.CladAccount, { jfetch, esc } = A;
const $ = s => document.querySelector(s);
const MAX_IMAGES = 6, MAX_BYTES = 5 * 1024 * 1024, TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];
const toast = (m, bad) => { const t = $('#toast'); if (!t) return alert(m); t.textContent = m; t.className = bad ? 'bad' : ''; t.hidden = false; setTimeout(() => t.hidden = true, 4000); };

// ---- shared image picker: drag and drop, paste, file picker, thumbnails with remove buttons
function picker(host, { onChange } = {}) {
  const files = [];
  const add = list => {
    for (const f of list) {
      if (!TYPES.includes(f.type)) { toast(`${f.name || 'Image'}: only PNG, JPEG, WebP and GIF images`, true); continue; }
      if (f.size > MAX_BYTES) { toast(`${f.name || 'Image'} is larger than 5 MB`, true); continue; }
      if (files.length >= MAX_IMAGES) { toast(`At most ${MAX_IMAGES} images`, true); break; }
      files.push(f);
    }
    render();
  };
  const render = () => {
    host.querySelector('.thumbs').innerHTML = files.map((f, i) => `<span class="thumb"><img src="${URL.createObjectURL(f)}" alt=""><button type="button" data-i="${i}" title="Remove">${icon('x')}</button></span>`).join('');
    host.querySelectorAll('.thumb button').forEach(b => b.onclick = () => { files.splice(+b.dataset.i, 1); render(); });
    onChange?.(files);
  };
  const input = host.querySelector('input[type=file]');
  input.onchange = () => { add(input.files); input.value = ''; };
  host.querySelector('[data-pick]')?.addEventListener('click', () => input.click());
  const zone = host.querySelector('.dropzone') || host;
  zone.addEventListener('dragover', e => { if ([...(e.dataTransfer?.types || [])].includes('Files')) { e.preventDefault(); e.stopPropagation(); zone.classList.add('over'); } });
  zone.addEventListener('dragleave', () => zone.classList.remove('over'));
  zone.addEventListener('drop', e => { zone.classList.remove('over'); const imgs = [...e.dataTransfer.files].filter(f => f.type.startsWith('image/')); if (imgs.length) { e.preventDefault(); e.stopPropagation(); add(imgs); } });
  return { files, add, clear: () => { files.length = 0; render(); }, pasteHandler: e => { const imgs = [...(e.clipboardData?.files || [])].filter(f => f.type.startsWith('image/')); if (imgs.length) { e.preventDefault(); add(imgs); } } };
}

// ---- the dialog
function openDialog() {
  const d = document.createElement('div'); d.className = 'dlg-back';
  d.innerHTML = `<div class="dlg" role="dialog" aria-label="New project">
    <div class="row"><h2 class="grow">New project</h2><button class="linkbtn" data-close title="Close" aria-label="Close">${icon('x')}</button></div>
    <div class="dlg-tabs"><button data-t="import" class="on">Import a part</button><button data-t="describe">Describe it</button></div>
    <div id="dlg-import" class="dlg-body">
      <div class="dropzone big" id="stepzone"><p><b>Drop a STEP file here</b><br><span class="mute">.step or .stp, or</span></p><button type="button" class="primary" id="steppick">Choose file</button>
        <input type="file" id="stepfile" accept=".step,.stp,.STEP,.STP" multiple hidden></div></div>
    <div id="dlg-describe" class="dlg-body" hidden></div></div>`;
  document.body.appendChild(d);
  const close = () => d.remove();
  d.onclick = e => { if (e.target === d) close(); };
  d.querySelector('[data-close]').onclick = close;
  addEventListener('keydown', function esc(e) { if (e.key === 'Escape') { close(); removeEventListener('keydown', esc); } });
  d.querySelectorAll('.dlg-tabs button').forEach(b => b.onclick = () => {
    d.querySelectorAll('.dlg-tabs button').forEach(x => x.classList.toggle('on', x === b));
    d.querySelector('#dlg-import').hidden = b.dataset.t !== 'import'; d.querySelector('#dlg-describe').hidden = b.dataset.t !== 'describe';
  });
  // import tab: the existing STEP import endpoint
  const zone = d.querySelector('#stepzone'), inp = d.querySelector('#stepfile');
  const doImport = async list => {
    const steps = [...list].filter(f => /\.(step|stp)$/i.test(f.name));
    if (!steps.length) return toast('Only .step and .stp files can be imported', true);
    zone.classList.add('busy'); zone.querySelector('p').innerHTML = '<b>Uploading… 0%</b>';
    const fd = new FormData(); steps.forEach(f => fd.append('file', f));
    try {
      const data = await window.CladApp.xhrPost('/api/projects/import', fd, (pct, _l, _t, done) => {
        zone.querySelector('p').innerHTML = done ? '<b>Importing… (processing on the server)</b>' : `<b>Uploading… ${pct}%</b>`;
      });
      close(); location.hash = `#/${data.project.slug}`;
    } catch (ex) { zone.classList.remove('busy'); zone.querySelector('p').innerHTML = `<b>Drop a STEP file here</b><br><span class="mute">.step or .stp, or</span>`; toast('Import failed: ' + ex.message, true); }
  };
  d.querySelector('#steppick').onclick = () => inp.click();
  inp.onchange = () => doImport(inp.files);
  zone.addEventListener('dragover', e => { e.preventDefault(); e.stopPropagation(); zone.classList.add('over'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('over'));
  zone.addEventListener('drop', e => { e.preventDefault(); e.stopPropagation(); zone.classList.remove('over'); doImport(e.dataTransfer.files); });
  // describe tab
  const box = d.querySelector('#dlg-describe');
  if (!A.user) { box.innerHTML = '<p>Log in to describe a part to Claude. <a href="#/login" data-close2>Log in</a></p>'; box.querySelector('a').onclick = close; return; }
  // without an API key the built-in Claude can't answer: offer the user's own Claude first
  const pick = A.user.default_assistant === 'builtin' && !A.user.has_api_key && !A.user.can_use_resident ? 'own' : A.user.default_assistant;
  const opt = (v, t) => `<option value="${v}" ${pick === v ? 'selected' : ''}>${t}</option>`;
  box.innerHTML = `<form id="genform" class="acct-col">
    <input name="name" placeholder="Name (optional: Claude proposes one)" maxlength="80">
    <textarea name="prompt" rows="5" required placeholder="Describe the part: what it is for, rough dimensions, how it is printed. Paste or drop pictures for reference."></textarea>
    <div class="imgpick"><div class="dropzone small"><span class="mute">Drop or paste images (up to ${MAX_IMAGES}, 5 MB each)</span> <button type="button" data-pick>Add images</button>
      <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden></div><div class="thumbs"></div></div>
    <label class="row mute">Claude: <select name="assistant" aria-label="Claude for this project">
      ${opt('own', 'Your own Claude (subscription)')}${A.user.can_use_resident ? opt('resident', 'Resident (on this VM)') : ''}${opt('builtin', 'Built-in (your API key)')}</select></label>
      <div class="mute" id="nokeyhint" hidden>The built-in Claude needs an API key. <a href="#/settings">Open Settings</a></div>
      <div class="mute" id="ownhint" hidden>It waits in the chat until your Claude is connected. <a href="#/settings">How to connect</a></div>
    <div class="acct-err" id="generr" hidden></div>
    <div class="row"><span class="spacer"></span><button class="primary" id="genbtn">Create and start</button></div></form>`;
  const form = box.querySelector('#genform'), pk = picker(box.querySelector('.imgpick'));
  form.prompt.addEventListener('paste', pk.pasteHandler);
  const syncHint = () => {
    box.querySelector('#nokeyhint').hidden = !(form.elements.assistant.value === 'builtin' && !A.user.has_api_key);
    box.querySelector('#ownhint').hidden = form.elements.assistant.value !== 'own';
  };
  form.elements.assistant?.addEventListener('change', syncHint); syncHint();
  box.querySelectorAll('#nokeyhint a, #ownhint a').forEach(a => a.addEventListener('click', close));
  form.onsubmit = async e => {
    e.preventDefault(); const err = box.querySelector('#generr'); err.hidden = true; box.querySelector('#genbtn').disabled = true;
    const fd = new FormData(); fd.append('prompt', form.prompt.value); if (form.elements.name.value.trim()) fd.append('name', form.elements.name.value.trim());
    pk.files.forEach(f => fd.append('image', f));
    if (form.elements.assistant) fd.append('assistant', form.elements.assistant.value);
    try { const p = await jfetch('/api/projects/generate', { method: 'POST', body: fd, form: true }); close(); location.hash = `#/${p.slug}`; }
    catch (ex) { err.textContent = ex.message; err.hidden = false; box.querySelector('#genbtn').disabled = false; }
  };
}

// ---- home page: a New project button, the old name-only form is hidden
function setupHome() {
  const row = $('#importbtn')?.parentElement; if (!row || $('#newbtn')) return;
  const b = document.createElement('button'); b.id = 'newbtn'; b.className = 'primary'; b.textContent = 'New project'; b.onclick = openDialog;
  row.insertBefore(b, $('#importbtn')); $('#importbtn').classList.remove('primary');
  const f = $('#newproj'); if (f) { f.hidden = true; f.previousElementSibling && (f.previousElementSibling.hidden = true); }
}
setupHome();

// ---- chat attachments (builtin projects only)
const chat = { pk: null, files: [] };
const chatOn = () => !!window.CLAD?.S?.project && !$('#proj').hidden;     // both resident and built-in projects
function setupChat() {
  const comp = $('#chatcomp'); if (!comp || $('#chatimgs')) return;
  const w = document.createElement('div'); w.id = 'chatimgs'; w.className = 'imgpick'; w.hidden = true;
  w.innerHTML = '<div class="thumbs"></div><input type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden>';
  comp.insertBefore(w, $('#mtext'));
  const attach = document.createElement('button'); attach.type = 'button'; attach.id = 'attachbtn'; attach.title = 'Attach images (or paste)'; attach.textContent = 'Attach image'; attach.hidden = true;
  const sendRow = $('#msend').parentElement; sendRow.insertBefore(attach, $('#msend').previousElementSibling || $('#msend'));
  chat.pk = picker(w, { onChange: fs => { w.hidden = !fs.length; } });
  attach.onclick = () => w.querySelector('input[type=file]').click();
  $('#mtext').addEventListener('paste', e => { if (chatOn()) chat.pk.pasteHandler(e); });
  comp.addEventListener('dragover', e => { if (chatOn() && [...(e.dataTransfer?.types || [])].includes('Files')) { e.preventDefault(); e.stopPropagation(); } });
  comp.addEventListener('drop', e => { if (!chatOn()) return; const imgs = [...e.dataTransfer.files].filter(f => f.type.startsWith('image/')); if (imgs.length) { e.preventDefault(); e.stopPropagation(); chat.pk.add(imgs); } });
}
A.addImages = files => { setupChat(); if (!chat.pk) return false; chat.pk.add(files); return true; };    // snip.js: attach a screenshot to the chat composer
A.takeImages = () => { if (!chat.pk || !chatOn()) return []; const f = [...chat.pk.files]; chat.pk.clear(); return f; };
A.postMultipart = (url, body, imgs) => {
  const fd = new FormData(); fd.append('text', body.text); if (body.version_id) fd.append('version_id', body.version_id);
  fd.append('selections', JSON.stringify(body.selections || [])); if (body.snapshot) fd.append('snapshot', body.snapshot);
  imgs.forEach(f => fd.append('image', f));
  return jfetch(url, { method: 'POST', body: fd, form: true });
};
A.openNewProject = openDialog;

// ---- built-in Claude presence (replaces the resident-Claude pill/status inside builtin projects)
const D = { slug: null, st: null, timer: null };
A.builtin = () => window.CLAD?.S?.project?.assistant === 'builtin' && !$('#proj').hidden;
A.paint = () => {
  const st = D.st, pill = $('#pill'), s = st?.state; if (!pill) return;
  const cls = s === 'working' || s === 'queued' ? 'on' : s === 'no_key' ? 'off' : 'idle';
  const label = s === 'working' ? 'working' : s === 'queued' ? 'queued' : s === 'no_key' ? 'no API key' : 'idle';
  pill.className = `pill ${cls}`; if (pill.lastElementChild) pill.lastElementChild.textContent = `Claude (built-in): ${label}`;
  const cs = $('#cstatus');
  if (cs) cs.dataset.st = cls;
  if (cs) cs.textContent = s === 'no_key' ? 'No API key: add one in Settings and Claude will answer.' : s !== 'working' && s !== 'queued' && document.querySelector('#msgs .qcard.open') ? 'Claude asked a question' : s === 'no_key' ? 'No API key: add one in Settings and Claude will answer.' : s === 'working' || s === 'queued' ? `Claude is working: ${st.activity || '…'}` : 'Claude (built-in) is ready';
  const cw = $('#cwarn'); if (cw) cw.hidden = true;
  const link = s === 'no_key' ? ' <a href="#/settings">Open Settings</a>' : ''; if (link && cs) cs.insertAdjacentHTML('beforeend', link);
  const ab = $('#attachbtn'); if (ab) ab.hidden = false;
};
async function pollDesigner() {
  const S = window.CLAD?.S; setupChat();
  if (!A.builtin()) { if ($('#attachbtn')) $('#attachbtn').hidden = !chatOn(); D.slug = null; return; }
  try { D.st = await jfetch(`/api/projects/${S.project.slug}/designer`); D.slug = S.project.slug; A.paint(); } catch { /* ignore */ }
}
setInterval(pollDesigner, 2000);
addEventListener('hashchange', () => { setupHome(); setTimeout(pollDesigner, 300); });
