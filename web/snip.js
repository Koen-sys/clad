import { icon } from './icons.js';
// Snip: capture a user-preset box of the 3D view as a PNG "screenshot" and attach it to the chat composer.
// Shortcut: C (Shift+C redraws the box). The box is remembered per project (fractions of the viewer size).
// Chat attachment goes through CladAccount.addImages (newproject.js); the render comes from window.CLAD.
const $ = s => document.querySelector(s);
const MIN = 24;                                     // minimum box edge, CSS px
const key = () => 'clad.snip.' + (window.CLAD?.S?.project?.slug || '');
const load = () => { try { const b = JSON.parse(localStorage.getItem(key())); return b && [b.x, b.y, b.w, b.h].every(Number.isFinite) ? b : null; } catch { return null; } };
const save = b => { try { localStorage.setItem(key(), JSON.stringify(b)); } catch {} };
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const canvas = () => $('#c');
const inView = () => !$('#proj').hidden && window.CLAD && ['part', 'asm'].includes(window.CLAD.S.view) && canvas().clientWidth > 0;
const toast = (m, bad) => window.CladApp?.toast(m, bad !== false);

// preset (fractions) <-> pixel box clamped to the current viewer size
function pxBox(f, W, H) {
  const w = clamp(f.w * W, Math.min(MIN, W), W), h = clamp(f.h * H, Math.min(MIN, H), H);
  return { x: clamp(f.x * W, 0, W - w), y: clamp(f.y * H, 0, H - h), w, h };
}
const toFrac = (b, W, H) => ({ x: b.x / W, y: b.y / H, w: b.w / W, h: b.h / H });

// ---------------------------------------------------------------- capture
function cssPx(v) { const n = parseFloat(v); return Number.isFinite(n) ? n : 0; }
function rr(ctx, x, y, w, h, r) { r = Math.min(r, w / 2, h / 2); ctx.beginPath(); ctx.roundRect ? ctx.roundRect(x, y, w, h, r) : ctx.rect(x, y, w, h); }
function drawEl(ctx, root, ox, oy) {
  const rs = getComputedStyle(root);
  if (rs.display === 'none' || rs.visibility === 'hidden') return;
  const alpha = cssPx(rs.opacity) || (rs.opacity === '0' ? 0 : 1);
  ctx.save(); ctx.globalAlpha = alpha;
  const els = [root, ...root.querySelectorAll('*')];
  for (const el of els) {
    const cs = el === root ? rs : getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const r = el.getBoundingClientRect(); if (r.width < 1 || r.height < 1) continue;
    const x = r.left - ox, y = r.top - oy, rad = cs.borderRadius.includes('%') ? Math.min(r.width, r.height) / 2 : cssPx(cs.borderTopLeftRadius);
    const bg = cs.backgroundColor, bw = cssPx(cs.borderTopWidth);
    if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent') {
      if (cs.boxShadow !== 'none' && el === root) { ctx.shadowColor = 'rgba(0,0,0,.3)'; ctx.shadowBlur = 4; ctx.shadowOffsetY = 1; }
      ctx.fillStyle = bg; rr(ctx, x, y, r.width, r.height, rad); ctx.fill(); ctx.shadowColor = 'transparent';
    }
    if (bw > 0 && cs.borderTopStyle !== 'none') { ctx.strokeStyle = cs.borderTopColor; ctx.lineWidth = bw; rr(ctx, x + bw / 2, y + bw / 2, r.width - bw, r.height - bw, rad); ctx.stroke(); }
    if (el === root && cs.outlineStyle !== 'none' && cssPx(cs.outlineWidth) > 0) { ctx.strokeStyle = cs.outlineColor; ctx.lineWidth = cssPx(cs.outlineWidth); rr(ctx, x - 1, y - 1, r.width + 2, r.height + 2, rad + 1); ctx.stroke(); }
    // text: each own text node at its real position (Range rect), or an input/select value
    const items = [];
    if (el.tagName === 'INPUT' && !/checkbox|radio/.test(el.type)) items.push([el.value || '', r.left + cssPx(cs.paddingLeft) + cssPx(cs.borderLeftWidth), r.top, r.height]);
    else if (el.tagName === 'SELECT') items.push([el.selectedOptions[0]?.textContent || '', r.left + cssPx(cs.paddingLeft), r.top, r.height]);
    else for (const n of el.childNodes) {
      if (n.nodeType !== 3 || !n.textContent.trim()) continue;
      const rg = document.createRange(); rg.selectNodeContents(n); const tr = rg.getBoundingClientRect();
      if (tr.width >= 1) items.push([n.textContent.replace(/\s+/g, ' ').trim(), tr.left, tr.top, tr.height]);
    }
    if (items.length) { ctx.fillStyle = cs.color; ctx.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`; ctx.textBaseline = 'middle'; ctx.textAlign = 'left'; }
    for (const [t, tx, ty, th] of items) ctx.fillText(t, tx - ox, ty - oy + th / 2 + 0.5);
  }
  ctx.restore();
}

// Capture a CSS-pixel box (relative to the canvas) -> PNG blob. box = null: the whole view.
export async function capture(box) {
  const C = window.CLAD, cv = canvas(), rect = cv.getBoundingClientRect();
  C.S.hover = null; try { C.paint?.(); } catch {}
  C.renderer.render(C.scene, C.camera);                      // fresh frame; copied below in the same task
  const sx = cv.width / rect.width, sy = cv.height / rect.height;
  const b = box || { x: 0, y: 0, w: rect.width, h: rect.height };
  const px = Math.round(b.x * sx), py = Math.round(b.y * sy), pw = Math.max(1, Math.round(b.w * sx)), ph = Math.max(1, Math.round(b.h * sy));
  const out = document.createElement('canvas'); out.width = pw; out.height = ph;
  const ctx = out.getContext('2d');
  ctx.drawImage(cv, px, py, pw, ph, 0, 0, pw, ph);
  // HTML overlays that are visible inside the box: pins, measurement/dimension labels, section chip
  ctx.scale(sx, sy);
  const ox = rect.left + px / sx, oy = rect.top + py / sy;
  ctx.beginPath(); ctx.rect(0, 0, pw / sx, ph / sy); ctx.clip();
  for (const el of document.querySelectorAll('#pins .pin, #viewport .dl3, #viewport .secchip')) {
    if (el.closest('[hidden]')) continue;
    const r = el.getBoundingClientRect();
    if (r.right < ox || r.left > ox + pw / sx || r.bottom < oy || r.top > oy + ph / sy || r.width < 1) continue;
    drawEl(ctx, el, ox, oy);
  }
  const blob = await new Promise(res => out.toBlob(res, 'image/png'));
  return { blob, width: pw, height: ph };
}

// ---------------------------------------------------------------- toast after a capture
let toastEl, toastTimer;
function showToast(file, attached, why, where = 'chat message') {
  if (!toastEl) { toastEl = document.createElement('div'); toastEl.className = 'snip-toast'; document.body.appendChild(toastEl); toastEl.onmouseenter = () => clearTimeout(toastTimer); toastEl.onmouseleave = arm; }
  const url = URL.createObjectURL(file);
  toastEl.innerHTML = `<img src="${url}" alt=""><span>${attached ? 'Snip attached to the ' + where : esc(why || 'Snip captured')}</span>
    ${navigator.clipboard && window.ClipboardItem ? '<button data-a="copy">Copy</button>' : ''}<button data-a="dl">Download PNG</button><button data-a="x" title="Dismiss" aria-label="Dismiss">${icon('x')}</button>`;
  toastEl.hidden = false;
  toastEl.onclick = async e => {
    const a = e.target.dataset?.a; if (!a) return;
    if (a === 'copy') { try { await navigator.clipboard.write([new ClipboardItem({ 'image/png': file })]); e.target.textContent = 'Copied'; } catch { e.target.textContent = 'Copy failed'; } }
    else if (a === 'dl') { const l = document.createElement('a'); l.href = url; l.download = file.name; l.click(); }
    else toastEl.hidden = true;
  };
  arm();
  function arm() { clearTimeout(toastTimer); toastTimer = setTimeout(() => { toastEl.hidden = true; }, 9000); }
}
const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

async function snipNow(box) {
  if (!inView()) return;
  const { blob, width, height } = await capture(box);
  const d = new Date(), p = n => String(n).padStart(2, '0');
  const file = new File([blob], `snip-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.png`, { type: 'image/png' });
  window.CladSnip.last = { file, width, height };
  let ok = false, where = 'chat message';
  try { if (window.CladApp?.addCommentImages?.([file])) { ok = true; where = 'comment'; } } catch { ok = false; }   // an open comment composer wins
  if (!ok) {
    try { ok = !!window.CladAccount?.addImages?.([file]); } catch { ok = false; }
    if (ok) $('[data-tab=chat]')?.click();
  }
  showToast(file, ok, ok ? '' : 'Snip captured (the chat is not available here)', where);
}

// ---------------------------------------------------------------- box editor
let ov = null;
function closeEditor() { ov?.remove(); ov = null; $('#snipbtn')?.classList.remove('on'); }
function openEditor(start) {
  closeEditor();
  const cv = canvas(); $('#snipbtn').classList.add('on');
  ov = document.createElement('div'); ov.className = 'snip-ov';
  Object.assign(ov.style, { left: cv.offsetLeft + 'px', top: cv.offsetTop + 'px', width: cv.offsetWidth + 'px', height: cv.offsetHeight + 'px' });
  ov.innerHTML = `<div class="sn-help">Drag a rectangle over the view · Enter captures · Esc cancels</div>
    <div class="sn-box" hidden>${['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'].map(h => `<i data-h="${h}"></i>`).join('')}<span class="sn-size"></span>
      <div class="sn-acts"><button class="primary" data-a="ok">Capture</button><button data-a="cancel">Cancel</button></div></div>`;
  cv.parentElement.appendChild(ov);
  const W = () => ov.clientWidth, H = () => ov.clientHeight;
  const boxEl = ov.querySelector('.sn-box'), sizeEl = ov.querySelector('.sn-size'), acts = ov.querySelector('.sn-acts');
  let box = start ? pxBox(start, W(), H()) : null, drag = null;
  const paint = () => {
    boxEl.hidden = !box; if (!box) return;
    Object.assign(boxEl.style, { left: box.x + 'px', top: box.y + 'px', width: box.w + 'px', height: box.h + 'px' });
    const sc = cv.width / cv.clientWidth; sizeEl.textContent = `${Math.round(box.w * sc)} × ${Math.round(box.h * sc)} px`;
    sizeEl.classList.toggle('in', box.y < 30); acts.classList.toggle('up', box.y + box.h > H() - 44); acts.classList.toggle('in', box.y + box.h > H() - 44 && box.y < 44);
  };
  paint();
  const pt = e => { const r = ov.getBoundingClientRect(); return [clamp(e.clientX - r.left, 0, r.width), clamp(e.clientY - r.top, 0, r.height)]; };
  ov.onpointerdown = e => {
    if (e.target.closest('.sn-acts')) return;
    const [x, y] = pt(e), h = e.target.dataset?.h;
    if (h && box) drag = { m: 'resize', h, x, y, b: { ...box } };
    else if (box && e.target.closest('.sn-box')) drag = { m: 'move', x, y, b: { ...box } };
    else { drag = { m: 'new', x, y }; box = { x, y, w: 0, h: 0 }; }
    ov.setPointerCapture(e.pointerId); e.preventDefault(); e.stopPropagation();
  };
  ov.onpointermove = e => {
    if (!drag) return;
    const [x, y] = pt(e), dx = x - drag.x, dy = y - drag.y;
    if (drag.m === 'new') box = { x: Math.min(x, drag.x), y: Math.min(y, drag.y), w: Math.abs(x - drag.x), h: Math.abs(y - drag.y) };
    else if (drag.m === 'move') box = { ...drag.b, x: clamp(drag.b.x + dx, 0, W() - drag.b.w), y: clamp(drag.b.y + dy, 0, H() - drag.b.h) };
    else {
      let l = drag.b.x, t = drag.b.y, r = l + drag.b.w, b = t + drag.b.h;
      if (drag.h.includes('w')) l = clamp(l + dx, 0, r - MIN); if (drag.h.includes('e')) r = clamp(r + dx, l + MIN, W());
      if (drag.h.includes('n')) t = clamp(t + dy, 0, b - MIN); if (drag.h.includes('s')) b = clamp(b + dy, t + MIN, H());
      box = { x: l, y: t, w: r - l, h: b - t };
    }
    paint();
  };
  ov.onpointerup = () => {
    if (drag?.m === 'new' && (box.w < MIN || box.h < MIN)) box = null;   // a click, not a drag
    drag = null; paint();
  };
  const confirm = () => {
    if (!box || box.w < MIN || box.h < MIN) return toast('Drag a rectangle over the view first');
    const b = { ...box }; save(toFrac(b, W(), H())); closeEditor(); snipNow(b);
  };
  ov.querySelector('[data-a=ok]').onclick = confirm;
  ov.querySelector('[data-a=cancel]').onclick = closeEditor;
  ov._confirm = confirm;
}
addEventListener('keydown', e => {
  if (!ov) return;
  if (e.key === 'Enter') { e.preventDefault(); e.stopImmediatePropagation(); ov._confirm(); }
  else if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); closeEditor(); }
}, true);
addEventListener('hashchange', closeEditor);
new ResizeObserver(() => { if (ov) { const cv = canvas(); Object.assign(ov.style, { width: cv.offsetWidth + 'px', height: cv.offsetHeight + 'px' }); } }).observe($('#viewport'));

// ---------------------------------------------------------------- button, menu, shortcut
function snip({ redraw = false, full = false } = {}) {
  if (!inView()) return;
  if (full) { closeEditor(); return snipNow(null); }
  if (ov && !redraw) { return closeEditor(); }
  const f = load();
  if (redraw || !f) return openEditor(null);
  const r = canvas().getBoundingClientRect();
  snipNow(pxBox(f, r.width, r.height));
}
const CAM = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/></svg>';
const seg = document.createElement('div'); seg.className = 'seg'; seg.id = 'snipseg';
seg.innerHTML = `<button id="snipbtn" title="Snip (C): screenshot of your preset box to the open comment, else to the chat. Shift+click redraws the box">${CAM}Snip</button><button id="snipmore" title="Snip options" aria-haspopup="true">${icon('down')}</button>`;
$('#toolbar').appendChild(seg);
const menu = document.createElement('div'); menu.className = 'snipmenu'; menu.hidden = true;
menu.innerHTML = '<button data-a="redraw">Redraw box</button><button data-a="full">Full view</button>';
document.body.appendChild(menu);
$('#snipbtn').onclick = e => snip({ redraw: e.shiftKey });
$('#snipmore').onclick = e => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); menu.style.left = Math.min(r.left, innerWidth - 150) + 'px'; menu.style.top = r.bottom + 4 + 'px'; menu.hidden = !menu.hidden; };
menu.onclick = e => { const a = e.target.dataset.a; if (!a) return; menu.hidden = true; snip(a === 'full' ? { full: true } : { redraw: true }); };
addEventListener('pointerdown', e => { if (!menu.hidden && !e.target.closest('.snipmenu,#snipmore')) menu.hidden = true; });
addEventListener('keydown', e => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.key.toLowerCase() !== 'c' || ov) return;
  if (/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '') || document.activeElement?.isContentEditable) return;
  if (!inView()) return;
  e.preventDefault(); snip({ redraw: e.shiftKey });
});
window.CladSnip = { capture, snip, load, save, last: null };
