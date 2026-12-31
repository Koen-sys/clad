import { setupDead } from './robotdead.js';
import { setupWork } from './robotwork.js';
import { setupSleep, SLEEPY } from './robotsleep.js';
// The usage robot (contract 25): it peeks over the chat composer and, on hover, focus or tap, jumps up and shows how much of
// the Claude plan's limits is used. Admins only, on host projects (the host session works on those). Data: GET /api/claude/limits.
const $ = s => document.querySelector(s);
const A = () => window.CladAccount;
const POLL = 60000, FRESH = 15000, STALE = 600, GRACE = 280, SEGS = 18;
const MOODS = {                                              // by the highest `used`
  cheerful: ['Tank is full of sparks. Build away!', 'All systems happy. Beep.', 'Lots of room. I brought snacks.', 'Fresh battery smell. Love it.'],
  focused: ['Over half used. I am paying attention.', 'Steady pace, captain. Beep.', 'Goggles on. Spending wisely.', 'Cruising. One eye on the meter.'],
  worried: ['Uh oh. The meter is getting full.', 'I am sweating oil over here.', 'Careful now. Not much room left.', 'Small questions are my friends.'],
  exhausted: ['Almost out. Please speak softly.', 'Running on fumes and hope.', 'So... very... full. Nap soon.', 'Bzzt. Very little left.'],
  sleep: SLEEPY,
  dead: ['I am not here. Shh.', 'Playing dead until the Designer is back.', 'Do not poke the robot.', 'No Designer, no robot. Sorry.'],
};
const moodOf = u => u >= 95 ? 'exhausted' : u >= 80 ? 'worried' : u >= 50 ? 'focused' : 'cheerful';

const eye = (x, inner) => `<circle class="glow" cx="${x}" cy="23.5" r="7"/>${inner}`;
// the drawing in pieces: robotwork.js puts the same robot on its job site
const LEGS = `<g class="legs"><path class="limb" d="M26 62v9M38 62v9"/><rect class="shoe" x="18.5" y="69" width="12" height="6.5" rx="3.2"/><rect class="shoe" x="33.5" y="69" width="12" height="6.5" rx="3.2"/></g>`;
const TORSO = `<rect class="neck" x="26" y="37" width="12" height="9" rx="2"/>
<rect fill="url(#rb-shell)" x="19.5" y="43" width="25" height="22" rx="9"/>
<rect class="glass" x="24" y="48.5" width="16" height="9" rx="3"/><rect class="cell" x="26" y="51" width="12" height="4" rx="1.5"/><rect class="charge" x="26" y="51" width="12" height="4" rx="1.5"/>`;
const ANTENNA = `<path class="stem straight" d="M32 12V6"/><path class="stem bent" d="M32 11q0-9.5-8-6"/><g class="tip"><circle class="halo" cx="32" cy="5" r="5"/><circle class="bulb" cx="32" cy="5" r="3.2"/></g>`;
const SKULL = `<rect class="ear" x="7.5" y="18" width="8" height="13" rx="3.5"/><rect class="ear" x="48.5" y="18" width="8" height="13" rx="3.5"/>
<rect fill="url(#rb-shell)" x="11" y="10" width="42" height="31" rx="14"/>
<path class="shine" d="M19 14.2q5-2.6 10-2.4"/>`;
const VISOR = `<rect class="glass visor" x="15.5" y="15" width="33" height="17.5" rx="8"/>
<path class="glare" d="M19.5 20q1.5-2.6 5-2.8"/>`;
const EYES = `<g class="glance"><g class="blink">
  <g class="e-cheerful">${eye(25, '<rect class="lit open-hide" x="22.2" y="19" width="5.6" height="9.5" rx="2.8"/><path class="arc open-show" d="M21.3 26q3.7-7.4 7.4 0"/>')}${eye(39, '<rect class="lit open-hide" x="36.2" y="19" width="5.6" height="9.5" rx="2.8"/><path class="arc open-show" d="M35.3 26q3.7-7.4 7.4 0"/>')}</g>
  <g class="e-focused">${eye(25, '<path class="lit" d="M21 20.5l8.5 3v3.5H21z"/>')}${eye(39, '<path class="lit" d="M43 20.5l-8.5 3v3.5H43z"/>')}</g>
  <g class="e-worried">${eye(25, '<circle class="lit" cx="25" cy="25" r="3.7"/><path class="brow" d="M21 20.5l7.5-2.8"/>')}${eye(39, '<circle class="lit" cx="39" cy="25" r="3.7"/><path class="brow" d="M43 20.5l-7.5-2.8"/>')}</g>
  <g class="e-exhausted">${eye(25, '<path class="lit" d="M21 24.8l8.5-1.8q.2 5-4 5.2t-4.5-3.4z"/><path class="brow" d="M20.3 23.2l9.5-2"/>')}${eye(39, '<path class="lit" d="M43 24.8l-8.5-1.8q-.2 5 4 5.2t4.500-3.4z"/><path class="brow" d="M43.700 23.2l-9.500-2"/>')}</g>
</g></g>`;
const MOUTH = `<g class="mouth">
  <path class="m-cheerful open-hide" d="M28.5 35.5q3.500 3 7 0"/><path class="m-cheerful open-show fill" d="M27.500 34.500h9q-.500 4.800-4.500 4.800t-4.500-4.800z"/>
  <path class="m-focused" d="M29 36.500h6"/><path class="m-worried" d="M27 37.500q1.700-2.500 3.300-.500t3.400 0 3.300.500"/><ellipse class="m-exhausted fill" cx="32" cy="36.800" rx="2.400" ry="2.700"/>
</g>`;
const CHEEKS = `<g class="cheeks"><circle cx="17.500" cy="35" r="2.300"/><circle cx="46.500" cy="35" r="2.300"/></g>`;
const EXTRA = `<path class="drop" d="M52.500 9.500q4.200 5.600 3.500 8a3.600 3.600 0 0 1-7 0q-.700-2.400 3.500-8z"/>
<path class="zzz" d="M45 2.500h5l-5 5.500h5M53 .800h3.500l-3.500 3.800h3.500"/>`;
const FACE = `${EYES}
${MOUTH}
${CHEEKS}
${EXTRA}`;
const BOT = `<svg width="64" height="76" viewBox="0 0 64 76" aria-hidden="true">
<defs><linearGradient id="rb-shell" x1="0" y1="0" x2="0" y2="1"><stop offset="0" class="s0"/><stop offset=".55" class="s1"/><stop offset="1" class="s2"/></linearGradient></defs>
${LEGS}
${TORSO}
${ANTENNA}
${SKULL}
${VISOR}
${FACE}
<g class="arm l"><path class="limb" d="M21 49q-8 3-11 11"/><circle class="mitt" cx="10" cy="61" r="4.600"/></g>
<g class="arm r"><path class="limb" d="M43 49q8 3 11 11"/><circle class="mitt" cx="54" cy="61" r="4.600"/></g>
</svg>`;
const hand = x => `<g transform="translate(${x} 0)"><rect class="mitt" x="-6" y="1" width="12" height="10.500" rx="5"/><path class="groove" d="M-2 7.500v4M2 7.500v4"/></g>`;
const HANDS = `<svg width="64" height="13" viewBox="0 0 64 13" aria-hidden="true">${hand(11)}${hand(53)}</svg>`;

export const PARTS = { LEGS, TORSO, ANTENNA, SKULL, VISOR, EYES, MOUTH, CHEEKS, EXTRA };      // robotstatus.js draws the same robot

const root = document.createElement('div');
root.id = 'robo'; root.hidden = true; root.dataset.mood = 'cheerful';
root.innerHTML = `<div class="rb-stage"><div class="rb-bot">${BOT}</div><i class="rb-dust l"></i><i class="rb-dust r"></i></div>
<div class="rb-hands">${HANDS}</div>
<button type="button" id="robo-btn" aria-expanded="false" aria-describedby="robo-bubble"></button>
<div class="rb-bridge"></div>
<div id="robo-bubble" role="tooltip"><div class="rb-scroll">
  <div class="rb-head"><i></i>Plan limits<span>used so far</span></div>
  <p class="rb-line"></p><div class="rb-wins"></div><div class="rb-stale" hidden></div><div class="rb-job" hidden></div>
</div></div>`;
const tab = $('#tab-chat');
tab.insertBefore(root, $('#cwarn'));
const q = s => root.querySelector(s);
const btn = q('#robo-btn'), bubble = q('#robo-bubble'), wins = q('.rb-wins');

let data = null, skew = 0, asked = 0, busy = false, open = false, line = '', lineMood = '', leaveT = 0, hovering = false, touch = false;
const work = setupWork(root, tab, PARTS, () => open);
const dead = setupDead(root, tab, { TORSO, SKULL, VISOR });
const sleep = setupSleep(root, tab, { TORSO, ANTENNA, SKULL, VISOR });
const serverNow = () => Date.now() / 1000 + skew;
const set = (el, text) => { if (el.textContent !== text) el.textContent = text; };

function eligible() {
  const a = A(), S = window.CLAD?.S;
  if (!a || !S?.project?.host || $('#proj').hidden) return false;
  return a.user ? !!a.user.is_admin : a.loaded;            // no user once loaded: loopback without accounts
}

async function load() {
  if (busy) return;
  busy = true; asked = Date.now();
  try {
    const d = await A().jfetch('/api/claude/limits', { signal: AbortSignal.timeout(10000) });
    if (d?.available) skew = d.now - Date.now() / 1000;
    data = d; paint();
  } catch { /* keep the last values */ }
  busy = false;
}

function span(s) {
  const m = Math.floor(s / 60), h = Math.floor(m / 60), d = Math.floor(h / 24);
  return d ? `${d}d ${h % 24}h` : h ? `${h}h ${m % 60}m` : m ? `${m}m` : 'under 1m';
}

function values() {                                          // a window past its reset time counts as empty
  return data.windows.map(w => {
    const over = w.resets_at != null && w.resets_at <= serverNow();
    return { ...w, used: over ? 0 : Math.round(w.used), resets_at: over ? null : w.resets_at };
  });
}

function paint() {
  const show = eligible() && !!data?.available;
  if (root.hidden === show) { root.hidden = !show; tab.classList.toggle('hasrobot', show); }
  if (!show) { setOpen(false, true); work.sync(); sleep.sync(null); dead.sync(); return; }
  const list = values(), top = Math.max(...list.map(w => w.used)), mood = moodOf(top);
  root.dataset.mood = mood;
  q('.charge').style.transform = `scaleX(${top / 100})`;
  work.sync();
  sleep.sync(list, work.busy());
  dead.sync(work.busy() || sleep.is);
  const label = `Usage limit robot. ${list.map(w => `${w.label}: ${w.used}% used`).join(', ')}.${work.says()}${dead.is ? ' The Designer is not connected.' : ''}${sleep.asleep ? ' Sleeping until the limit resets.' : ''}`;
  if (btn.getAttribute('aria-label') !== label) btn.setAttribute('aria-label', label);
  const kind = sleep.asleep ? 'sleep' : dead.is ? 'dead' : mood;
  if (kind !== lineMood) { lineMood = kind; const all = MOODS[kind]; line = all[Math.floor(Math.random() * all.length)]; }
  set(q('.rb-line'), sleep.asleep ? `${line} Back in ${span(sleep.until - serverNow())}.` : top >= 100 && !dead.is ? 'Limit reached. Wake me after the reset.' : line);

  const keys = list.map(w => w.key).join();
  if (wins.dataset.keys !== keys) {
    wins.dataset.keys = keys;
    wins.innerHTML = list.map(() => `<div class="rb-win"><div class="rb-row"><span></span><b></b></div>
      <div class="rb-bar" aria-hidden="true">${Array.from({ length: SEGS }, (_, i) => `<i style="--i:${i}"></i>`).join('')}</div><div class="rb-reset"></div></div>`).join('');
  }
  list.forEach((w, n) => {
    const el = wins.children[n], lit = w.used ? Math.max(1, Math.floor(w.used / 100 * SEGS)) : 0;
    el.dataset.mood = moodOf(w.used); el.dataset.key = w.key;
    set(el.querySelector('.rb-row span'), w.label);
    set(el.querySelector('b'), `${w.used}% used`);
    el.querySelectorAll('.rb-bar i').forEach((s, i) => s.classList.toggle('on', i < lit));
    let reset = w.used === 0 && w.resets_at == null ? 'has reset' : '';
    if (w.resets_at != null) {
      reset = `resets in ${span(w.resets_at - serverNow())}`;
      if (w.key === 'seven_day') reset += ` · ${new Date((w.resets_at - skew) * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })}`;
    }
    set(el.querySelector('.rb-reset'), reset);
  });
  const age = serverNow() - data.updated, stale = q('.rb-stale');
  stale.hidden = age <= STALE;
  if (age > STALE) set(stale, `Last seen ${age < 3600 ? `${Math.floor(age / 60)} min` : age < 86400 ? `${Math.floor(age / 3600)} h` : `${Math.floor(age / 86400)} d`} ago`);
}

function setOpen(on, quiet) {
  clearTimeout(leaveT);
  if (on === open) return;
  open = on;
  btn.setAttribute('aria-expanded', String(on));
  if (on) {
    lineMood = ''; paint();                                   // a new line per opening
    bubble.style.setProperty('--room', Math.max(120, root.offsetTop - 92) + 'px');
    if (Date.now() - asked > FRESH) load();
  }
  root.classList.toggle('up', on);
  root.classList.toggle('down', !on && !quiet);
  work.opened(on);
}

const enter = e => { if (e.pointerType === 'touch') return; hovering = true; setOpen(true); };
const leave = e => {
  if (e.pointerType === 'touch') return;
  hovering = false; clearTimeout(leaveT);
  leaveT = setTimeout(() => { if (!hovering && !btn.matches(':focus-visible')) setOpen(false); }, GRACE);
};
q('.rb-bot').addEventListener('animationend', e => { if (e.animationName === 'rb-drop') root.classList.remove('down'); });
for (const el of [btn, q('.rb-bridge'), bubble]) { el.addEventListener('pointerenter', enter); el.addEventListener('pointerleave', leave); }
for (const el of [q('.rb-bridge'), bubble]) el.addEventListener('mousedown', e => e.preventDefault());    // a tap on the bubble keeps the focus, so it stays
btn.addEventListener('pointerdown', e => { touch = e.pointerType !== 'mouse'; });
btn.addEventListener('click', e => setOpen(e.detail === 0 || touch ? !open : true));     // keyboard and tap toggle
btn.addEventListener('focus', () => { if (btn.matches(':focus-visible')) setOpen(true); });
btn.addEventListener('blur', () => { if (!hovering) setOpen(false); });
addEventListener('pointerdown', e => { if (open && !root.contains(e.target)) setOpen(false); }, true);
addEventListener('keydown', e => {                             // capture: Esc only closes the bubble, the selection stays
  if (e.key !== 'Escape' || !open) return;
  e.preventDefault(); e.stopImmediatePropagation(); setOpen(false);
}, true);

function tick() {
  const here = eligible() && !tab.hidden && document.visibilityState === 'visible';
  if (here && Date.now() - asked >= POLL) load();
  if (tab.hidden) setOpen(false, true);
  paint();
}
addEventListener('clad-work', () => paint());
setInterval(tick, 1000);
document.addEventListener('visibilitychange', tick);
