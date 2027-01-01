// The "Tools" button in the toolbar: a menu with the simulation study types, the assembly's interference check
// and rendering.
// A clear backdrop lies under the open menu, so a click outside only closes it (nothing reaches the 3D view).
import { icon } from './icons.js';
import { simulate } from './simentry.js';
import { renderProject } from './renderentry.js';
const $ = s => document.querySelector(s);
const SIMS = [                                       // every study type there is (server/sim/store.py TYPES)
  ['static', 'Static', 'Stress and deflection under loads'],
  ['modal', 'Modal', 'Natural frequencies and mode shapes'],
  ['vibration', 'Vibration', 'How strongly it shakes when a motor or spindle runs']];
const item = (t, name, sub) => `<button type="button" role="menuitem" tabindex="-1" data-t="${t}"><b>${name}</b><span>${sub}</span></button>`;

const css = document.createElement('style');
css.textContent = `#toolsbtn{white-space:nowrap}
#toolsbtn .ic{width:14px;height:14px;vertical-align:-2px;margin-left:4px}
.toolsback{position:fixed;inset:0;z-index:59}.toolsback[hidden]{display:none}
.toolsmenu{position:fixed;z-index:60;width:min(290px,calc(100vw - 16px));overflow-y:auto;border:1px solid var(--line);border-radius:8px;padding:4px;box-shadow:0 6px 24px #0005}
.toolsmenu[hidden]{display:none}
.toolsmenu .tmh{padding:6px 10px 3px;font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.14em;color:var(--mute)}
.toolsmenu [role=group]+[role=group]{border-top:1px solid var(--line);margin-top:4px}
.toolsmenu button{display:block;width:100%;text-align:left;border:0;background:none;padding:5px 10px;border-radius:5px}
.toolsmenu button:hover,.toolsmenu button:focus-visible{background:var(--chip)}
.toolsmenu button b{display:block;font-weight:500;font-size:13px}.toolsmenu button span{display:block;font-size:12px;line-height:1.35;color:var(--mute)}
.toolsmenu button:active{color:var(--fg)}
.toolsmenu button:disabled,.toolsmenu button:disabled:hover{background:none}.toolsmenu button:disabled b{color:var(--mute)}`;
document.head.appendChild(css);

const seg = document.createElement('div'); seg.className = 'seg'; seg.id = 'toolsseg';
seg.innerHTML = `<button type="button" id="toolsbtn" title="Simulations, interference check and rendering" aria-haspopup="menu" aria-expanded="false" aria-controls="toolsmenu">Tools${icon('down')}</button>`;
$('#toolbar').appendChild(seg);
const btn = $('#toolsbtn');
const back = document.createElement('div'); back.className = 'toolsback'; back.hidden = true;
const menu = document.createElement('div'); menu.className = 'toolsmenu'; menu.id = 'toolsmenu'; menu.hidden = true;
menu.setAttribute('role', 'menu'); menu.setAttribute('aria-label', 'Tools');
menu.innerHTML = `<div role="group" aria-label="Simulations"><div class="tmh" aria-hidden="true">Simulations</div>${SIMS.map(s => item(...s)).join('')}</div>
  <div role="group" aria-label="Check"><div class="tmh" aria-hidden="true">Check</div>${item('check', 'Interference check', '')}</div>
  <div role="group" aria-label="Images"><div class="tmh" aria-hidden="true">Images</div>${item('render', 'Render', 'Realistic images and videos')}</div>`;
document.body.append(back, menu);
const checkItem = menu.querySelector('[data-t=check]');

const items = () => [...menu.querySelectorAll('button:not(:disabled)')];
function place() {
  const r = btn.getBoundingClientRect();
  menu.style.maxHeight = innerHeight - 16 + 'px';      // a low button in a short window: the menu moves up over it
  menu.style.top = Math.max(8, Math.min(r.bottom + 4, innerHeight - menu.offsetHeight - 8)) + 'px';
  menu.style.left = Math.max(8, Math.min(r.left, innerWidth - menu.offsetWidth - 8)) + 'px';
}
function close(refocus) {
  if (menu.hidden) return;
  menu.hidden = back.hidden = true; btn.setAttribute('aria-expanded', 'false'); btn.classList.remove('on');
  if (refocus) btn.focus();
}
function openMenu() {
  if ($('.snip-ov')) window.CladSnip?.snip();          // the snip editor would take Enter and Esc
  window.CLAD?.lasso?.cancel();
  const asm = window.CLAD?.S.view === 'asm';
  checkItem.disabled = !asm;
  checkItem.querySelector('span').textContent = asm ? 'Parts that overlap in the assembly' : 'Only in an assembly';
  menu.hidden = back.hidden = false; btn.setAttribute('aria-expanded', 'true'); btn.classList.add('on');
  place(); items()[0].focus({ preventScroll: true });
}

async function check() {
  const list = $('#icheck'), left = $('#left'), sec = $('#checksec');
  const show = () => left.scrollBy(0, sec.getBoundingClientRect().top - left.getBoundingClientRect().top);
  list.innerHTML = '<li class="mute">Checking…</li>'; show();
  await window.CladApp.runCheck(); show();             // again: the result makes the section taller
}
function run(t) {
  if (t === 'check') return check();
  const S = window.CLAD.S;
  if (t === 'render') return renderProject(S.project.slug);
  simulate(S.project.slug, { asm: S.view === 'asm', slug: S.view === 'part' ? S.part?.slug : null, type: t });
}

btn.onclick = () => (menu.hidden ? openMenu() : close());
back.onpointerdown = e => e.preventDefault();          // the focus stays where it is until the click closes the menu
back.onclick = () => close(true);
back.oncontextmenu = e => { e.preventDefault(); close(true); };
menu.onclick = e => { const b = e.target.closest('button'); if (!b || b.disabled) return; close(true); run(b.dataset.t); };
// while the menu is open it has the keyboard: the app's shortcuts (and the 3D view) see nothing
addEventListener('keydown', e => {
  if (menu.hidden) return;
  e.stopImmediatePropagation();
  const list = items(), k = list.indexOf(document.activeElement);
  const to = { ArrowDown: k + 1, ArrowUp: k < 0 ? -1 : k - 1, Home: 0, End: -1 }[e.key];
  if (e.key === 'Escape') { e.preventDefault(); close(true); }
  else if (e.key === 'Tab') close(true);             // the focus moves on from the button
  else if (to !== undefined) { e.preventDefault(); list.at(to % list.length).focus(); }
}, true);
addEventListener('resize', () => close());
addEventListener('hashchange', () => close());
