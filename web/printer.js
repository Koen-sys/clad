// The printer (contract 29): the card on the Settings page and the status line in the print window. Admins only.
// Read-only: there is nothing here that starts, pauses or stops a print.
import { icon } from './icons.js';
import { ask } from './dialog.js';

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
async function api(path, method = 'GET', body) {
  const r = await fetch(path, { method, cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
  const data = await r.json().catch(() => null);
  if (!r.ok) throw new Error(typeof data?.detail === 'string' ? data.detail : r.statusText);
  return data;
}

// call fn now and then every fn() milliseconds (0 = stop) while el is on the page and the page is visible
function poll(el, fn) {
  let timer = 0, running = false, again = false;
  const tick = async () => {
    clearTimeout(timer);
    if (!el.isConnected) return document.removeEventListener('visibilitychange', seen);
    if (document.hidden) return;
    if (running) { again = true; return; }
    running = true;
    let ms = 20000;
    try { ms = await fn(); } catch {}
    running = false;
    if (again) { again = false; return tick(); }
    if (ms) timer = setTimeout(tick, ms);
  };
  const seen = () => { if (!document.hidden) tick(); };
  document.addEventListener('visibilitychange', seen);
  tick();
  return tick;
}

const STATE = { idle: 'Idle', preparing: 'Preparing', printing: 'Printing', paused: 'Paused', finished: 'Finished', failed: 'Failed', unknown: 'State unknown' };
const BUSY = ['preparing', 'printing', 'paused'];
const statusMs = s => BUSY.includes(s?.state) ? 5000 : 20000;
const left = s => { const m = Math.round(s / 60); return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min left` : `${m} min left`; };
const clock = t => {
  const d = new Date(t * 1000), time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return d.toDateString() === new Date().toDateString() ? time : `${d.toLocaleDateString()} ${time}`;
};
function summary(s) {
  if (!s.online) return s.updated ? `offline since ${clock(s.updated)}` : 'not connected';
  const parts = [STATE[s.state] || STATE.unknown];
  if (BUSY.includes(s.state)) {
    if (s.percent != null) parts.push(`${Math.round(s.percent)}%`);
    if (s.remaining_s != null) parts.push(left(s.remaining_s));
  }
  return parts.join(' · ');
}

function statusHtml(s) {
  const temp = t => t?.temp == null ? null : `${Math.round(t.temp)}°C${t.target ? ` of ${Math.round(t.target)}°C` : ''}`;
  const rows = [['Job', BUSY.includes(s.state) || s.state === 'finished' || s.state === 'failed' ? s.job : null],
    ['Layer', BUSY.includes(s.state) && s.layer != null ? `${s.layer}${s.layers != null ? ` of ${s.layers}` : ''}` : null],
    ...s.nozzles.map(n => [n.name ? `${n.name} nozzle` : 'Nozzle', temp(n)]),
    ['Bed', temp(s.bed)], ['Chamber', s.chamber == null ? null : `${Math.round(s.chamber)}°C`]].filter(r => r[1] != null && r[1] !== '');
  const filaments = s.filaments.filter(f => f.type);
  return `<div class="pr-state ${s.online ? 'on' : ''}"><i></i><b>${esc(summary(s).replace(/^./, c => c.toUpperCase()))}</b>
      ${!s.online && s.updated ? '<span class="mute">last values below</span>' : ''}</div>
    ${s.error ? `<p class="pr-err">${esc(s.error)}</p>` : ''}
    ${s.updated ? `<dl class="pr-facts">${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>` : ''}
    ${filaments.length ? `<ul class="pr-fils">${filaments.map(f => `<li class="${f.active ? 'active' : ''}"><i style="background:${esc(f.color || 'transparent')}"></i>
      ${esc(f.slot)} ${esc(f.type)}${f.remain != null ? ` <span class="mute">${esc(f.remain)}%</span>` : ''}${f.active ? ' <span class="mute">in use</span>' : ''}</li>`).join('')}</ul>` : ''}
    ${s.errors.map(e => `<p class="pr-err">${icon('alert')} ${esc(e.code)}: ${esc(e.text)}</p>`).join('')}`;
}

// ================================================================ the card on the Settings page
const MARK = { ok: icon('check'), failed: icon('x'), running: '<span class="spin"></span>', waiting: '·', skipped: '−' };
const DEFAULT_MODEL = 'Bambu Lab X2D';

export async function card(root) {
  root.innerHTML = '<section class="acct-card pr-card"><h3>Printer</h3><p class="mute">Loading…</p></section>';
  let info, setup;
  try { [info, setup] = await Promise.all([api('/api/printer'), api('/api/print-status')]); }
  catch { root.querySelector('p').textContent = 'The printer settings cannot be loaded.'; return; }
  const models = setup.printers.map(p => p.model);
  if (info.model && !models.includes(info.model)) models.push(info.model);
  const field = (name, label, hint, attrs = '') => `<label>${label}<input name="${name}" autocomplete="off" spellcheck="false" ${attrs}>
    ${hint ? `<small class="mute">${hint}</small>` : ''}</label>`;
  root.innerHTML = `<section class="acct-card pr-card"><h3>Printer</h3>
    <p class="mute">Clad shows your printer's status and can put a file on it. It never starts, pauses or stops a print.
      Leave the printer in its normal cloud mode, without Developer Mode, so Bambu Handy keeps working. The test shows what your printer allows.</p>
    ${setup.ok ? '' : `<p class="pr-err">${esc(setup.message)}</p>`}
    <form id="pr-form" novalidate><div class="pr-two">
      ${field('name', 'Name', '', 'maxlength="60"')}
      <label>Model<select name="model">${models.map(m => `<option value="${esc(m)}">${esc(m.replace('Bambu Lab ', ''))}</option>`).join('')}</select></label>
      ${field('host', 'IP address', "On the printer's screen: Settings, then the network page.", 'maxlength="253" placeholder="192.0.2.10"')}
      ${field('serial', 'Serial number', "On the printer's screen: Settings, then the device or about page.", 'maxlength="32"')}
      ${field('code', 'Access code', "On the printer's screen: Settings, then the network or LAN page.", 'type="password" maxlength="32"')}
      </div>
      <div class="pr-buttons"><button class="primary" id="pr-save">Save</button><button type="button" id="pr-test">Test connection</button>
        <span class="spacer"></span><button type="button" id="pr-remove">Remove</button></div>
      <div id="pr-msg" class="pr-msg" role="status"></div></form>
    <ul id="pr-steps" class="pr-steps" aria-live="polite"></ul>
    <div id="pr-trust" hidden><button type="button">Trust the new certificate</button></div>
    <div id="pr-status" hidden></div>
    <div id="pr-send" hidden><h4>Test print</h4>
      <p class="mute">A small flat tag, 20 × 20 × 2 mm. Clad only copies the file to the printer: you start it.</p>
      <div class="pr-row"><select id="pr-material" aria-label="Material"></select><select id="pr-nozzle" aria-label="Nozzle"></select>
        <button type="button" id="pr-go">Send test file</button></div>
      <div id="pr-sent" aria-live="polite"></div></div></section>`;
  const $ = s => root.querySelector(s), form = $('#pr-form'), F = form.elements;
  let testing = false, sending = false, tested = false;

  const say = (text, bad = true) => { $('#pr-msg').textContent = text; $('#pr-msg').classList.toggle('bad', bad); };
  const dirty = () => !info.configured || ['name', 'model', 'host', 'serial'].some(k => F[k].value.trim() !== info[k]) || !!F.code.value;
  const buttons = () => {
    $('#pr-test').disabled = testing || sending || dirty();
    $('#pr-test').title = dirty() ? 'Save first' : '';
    $('#pr-save').disabled = testing || sending;
    $('#pr-remove').hidden = !info.configured;
    $('#pr-remove').disabled = testing || sending;
    $('#pr-go').disabled = testing || sending || !$('#pr-material').value;
    $('#pr-send').hidden = !info.trusted;
    $('#pr-status').hidden = !info.configured;
  };
  const fill = () => {
    F.name.value = info.name || '';
    F.model.value = info.model || (models.includes(DEFAULT_MODEL) ? DEFAULT_MODEL : models[0] || '');
    F.host.value = info.host || '';
    F.serial.value = info.serial || '';
    F.code.value = '';
    F.code.placeholder = info.has_code ? 'Saved' : '';
    buttons();
  };

  // ---- the material and nozzle of the test print
  async function materials() {
    const nozzles = setup.printers.find(p => p.model === info.model)?.nozzles || [];
    const nz = $('#pr-nozzle'), was = nz.value;
    nz.innerHTML = nozzles.map(n => `<option value="${esc(n)}">${esc(n)} mm</option>`).join('');
    nz.value = nozzles.includes(was) ? was : nozzles.includes('0.4') ? '0.4' : nozzles[0] || '';
    const sel = $('#pr-material'), old = sel.value;
    try {
      const list = await api(`/api/print-materials?printer=${encodeURIComponent(info.model)}&nozzle=${encodeURIComponent(nz.value)}`);
      sel.innerHTML = list.map(m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join('');
      sel.value = [old, 'Bambu PLA Basic', list[0]?.id].find(id => list.some(m => m.id === id)) || '';
    } catch { sel.innerHTML = ''; }
    buttons();
  }

  // ---- the connection test
  const showTest = t => {
    testing = t.running;
    $('#pr-steps').innerHTML = t.steps.map(s => `<li class="${esc(s.state)}"><span class="pr-mark" aria-label="${esc(s.state)}">${MARK[s.state] || ''}</span>
      <div>${esc(s.label)}${s.detail ? `<small>${esc(s.detail)}</small>` : ''}</div></li>`).join('');
  };
  const pollTest = () => poll(root.firstElementChild, async () => {
    const t = await api('/api/printer/test');
    showTest(t);
    if (!t.running) {
      if (tested) { tested = false; info = await api('/api/printer'); if (info.trusted) await materials(); if (t.passed) say('The test passed.', false); refresh(); }
      buttons();
      return 0;
    }
    buttons();
    return 800;
  });
  async function startTest(path) {
    say('');
    try { showTest(await api(path, 'POST')); testing = tested = true; $('#pr-trust').hidden = true; buttons(); pollTest(); }
    catch (e) { say(e.message); }
  }

  // ---- the status
  const refresh = poll(root.firstElementChild, async () => {
    if (!info.configured) return 20000;
    const s = await api('/api/printer/status');
    $('#pr-status').innerHTML = `<h4>Status</h4>${statusHtml(s)}`;
    $('#pr-trust').hidden = !s.cert_changed || testing;
    return testing ? 2000 : !s.online && !s.updated && !s.error ? 2000 : statusMs(s);
  });

  // ---- the test print
  function showPrint(p) {
    sending = p.state === 'slicing' || p.state === 'sending';
    const box = $('#pr-sent');
    if (p.state === 'idle') box.innerHTML = '';
    else if (p.state === 'slicing') box.innerHTML = '<p><span class="spin"></span> Slicing the test tag…</p>';
    else if (p.state === 'sending') box.innerHTML = `<p><span class="spin"></span> Copying it to the printer… ${p.percent ?? 0}%</p>`;
    else if (p.state === 'failed') box.innerHTML = `<p class="pr-err">${esc(p.detail)}</p>`;
    else box.innerHTML = `<p><b>${esc(p.file)}</b> is on the printer (${esc(clock(p.sent_at))}). Make sure the bed is clear. Clad does not start anything: you do, in one of these ways.</p>
      <ul>
        <li>Bambu Handy: open the printer, then the menu with the three dots, then Files. Pick <b>${esc(p.file)}</b>.</li>
        <li>Bambu Studio: the Device page, then Storage. Pick the file.</li>
        <li>The printer's screen: open the files on its storage and pick the file.</li></ul>
      ${p.seen ? `<p class="pr-ok">${icon('check')} Your printer is printing this file, so starting it outside Clad works.</p>`
        : '<p class="mute">Once it prints, this page says that Clad saw it.</p>'}`;
    buttons();
  }
  const pollPrint = () => poll(root.firstElementChild, async () => {
    const p = await api('/api/printer/testprint');
    showPrint(p);
    return sending ? 800 : p.state === 'sent' && !p.seen ? 5000 : 0;
  });

  form.oninput = () => { say(''); buttons(); };
  F.model.onchange = buttons;
  form.onsubmit = async e => {
    e.preventDefault();
    const data = Object.fromEntries(['name', 'model', 'host', 'serial', 'code'].map(k => [k, F[k].value.trim()]));
    data.serial = data.serial.toUpperCase();
    try {
      info = await api('/api/printer', 'PUT', data);
      fill(); $('#pr-steps').innerHTML = ''; showPrint({ state: 'idle' });
      say(info.trusted ? 'Saved.' : 'Saved. Now choose Test connection.', false);
      if (info.trusted) await materials();
      refresh();
    } catch (ex) { say(ex.message); }
  };
  $('#pr-test').onclick = () => startTest('/api/printer/test');
  $('#pr-trust button').onclick = async () => {
    if (await ask('Trust the new certificate? Do this only if you know why it changed, for example after a firmware update.', { ok: 'Trust' })) startTest('/api/printer/trust');
  };
  $('#pr-remove').onclick = async () => {
    if (!await ask('Remove this printer from Clad? Its settings and access code are deleted.', { ok: 'Remove', danger: true })) return;
    try {
      info = await api('/api/printer', 'DELETE');
      fill(); $('#pr-steps').innerHTML = $('#pr-status').innerHTML = ''; $('#pr-trust').hidden = true; showPrint({ state: 'idle' });
      say('Removed.', false);
    } catch (ex) { say(ex.message); }
  };
  $('#pr-nozzle').onchange = materials;
  $('#pr-go').onclick = async () => {
    say('');
    try { showPrint(await api('/api/printer/testprint', 'POST', { material: $('#pr-material').value, nozzle: $('#pr-nozzle').value })); pollPrint(); }
    catch (ex) { $('#pr-sent').innerHTML = `<p class="pr-err">${esc(ex.message)}</p>`; }
  };

  fill();
  if (info.trusted) await materials();
  pollTest();
  pollPrint();
}

// ================================================================ one line in the print window
async function line(el) {
  try {
    const user = await api('/api/auth/me');
    if (!user.is_admin || !(await api('/api/printer')).configured) return;
  } catch { return; }
  poll(el, async () => {
    const s = await api('/api/printer/status');
    el.hidden = !s.configured;
    el.classList.toggle('on', s.online);
    el.innerHTML = `<i></i><span>Printer: ${esc(summary(s))}</span>`;
    el.title = s.error || '';
    return statusMs(s);
  });
}
const el = document.getElementById('pr-line');
if (el) line(el);
