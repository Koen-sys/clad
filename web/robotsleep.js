// The robot asleep (contract 37): while a usage window is at 100% with its reset still ahead, the usage robot (robot.js) lies
// in a little bed on the ledge until no window is full any more. Work going on comes first; sleeping comes before playing dead.
const TOBED = 2800, WAKE = 1500, SETTLE = 3000;   // SETTLE: just back from hidden, what changed meanwhile is not acted out
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
export const SLEEPY = ['Out of sparks. Tucked in.', 'Shh. Recharging.', 'Dreaming of fresh tokens.', 'Snore.exe is running. Beep.', 'Nap first, build later.'];

// Screen coordinates of the 116 x 60 drawing, the ledge at y 60. Head, torso and arms are the robot's own pieces (robot
// coordinates, 64 x 76); `.rs-bot` puts them on their feet or on the pillow. The base styles are the sleeping picture.
const arm = (c, d, x) => `<g class="rs-arm ${c}"><path class="limb" d="${d}"/><circle class="mitt" cx="${x}" cy="61" r="4.6"/></g>`;
const lamp = x => `<circle class="rs-glow" cx="${x}" cy="23.5" r="6"/><rect class="lit" x="${x - 2.6}" y="19.5" width="5.2" height="8" rx="2.6"/>`;
const shut = x => `M${x - 4.5} 23q4.5 4.500 9 0`;
const zed = (n, x, y, s) => `<path class="rs-z rs-z${n}" d="M${x} ${y}h${s}l-${s} ${s}h${s}"/>`;
const svg = bot => `<svg width="116" height="60" viewBox="0 0 116 60" aria-hidden="true">
<g class="rs-bed">
  <rect class="rs-wood" x="103" y="24" width="9" height="36" rx="3"/><circle class="rs-wood" cx="107.500" cy="23" r="4.200"/>
  <rect class="rs-sheet" x="10" y="44" width="94" height="10" rx="4"/>
  <rect class="rs-pillow" x="66" y="33" width="38" height="15" rx="7.500"/>
</g>
<g class="rs-bot">
  <g class="rs-sit">${bot.TORSO}${arm('l', 'M21 49q-8 3-11 11', 10)}${arm('r', 'M43 49q8 3 11 11', 54)}</g>
  <g class="rs-head"><g class="rs-ant">${bot.ANTENNA}</g>${bot.SKULL}${bot.VISOR}
    <path class="rs-shut" d="${shut(25)}${shut(39)}"/>
    <g class="rs-open">${lamp(25)}${lamp(39)}</g><g class="rs-peek">${lamp(25)}</g>
    <ellipse class="rs-mouth" cx="32" cy="36.500" rx="2.200" ry="1.900"/>
    <g class="rs-cap">
      <path class="rs-hat" d="M12.500 18C13 4 24-.500 36 1.500C50 4 58 11 63.500 23L57.500 26C54 18 50 15.500 46 15Q29 11.500 12.500 18Z"/>
      <path class="rs-stripe" d="M25 2.500Q29 7 28 13M42 3.500Q45 9 42.500 14.500M54 10.500Q55 14 52.500 17.500"/>
      <path class="rs-band" d="M13 18Q29 10.500 47 15"/>
      <circle class="rs-pom-glow" cx="61" cy="27" r="7.500"/><circle class="rs-pom" cx="61" cy="27" r="4.400"/><circle class="rs-pom-lit" cx="61" cy="27" r="3.900"/>
    </g>
  </g>
</g>
<g class="rs-blanket"><g class="rs-breath">
  <path class="rs-quilt" d="M9 55V41Q10 35 19 35Q26 35.500 30 39.500Q39 29 54 30Q68 31 75 40.500Q77 43 76 46V53Q76 55 73 55Z"/>
  <path class="rs-patch" d="M18 43.500l8.500-1 1 8.500-8.500 1zM40 36.500l9 1-1 8.500-9-1zM53 46l8.500-.500.500 7.500-8.500.500z"/>
  <path class="rs-fold" d="M61 31.500Q70 33.500 75 40.500Q77 43 76 46L70.500 47Q69 37.500 61 31.500Z"/>
  <g class="rs-hold"><circle class="mitt" cx="72" cy="42" r="4.600"/><path class="groove" d="M70.500 43v3M73.500 43v3"/></g>
</g></g>
<g class="rs-bed">
  <rect class="rs-wood" x="8" y="52" width="97" height="5" rx="2"/>
  <rect class="rs-wood" x="4" y="34" width="8" height="26" rx="3"/><circle class="rs-wood" cx="8" cy="33" r="3.600"/>
  <path class="rs-grain" d="M18 54.500h30M62 54.500h26M107.500 31v22"/>
</g>
<g class="rs-zs">${zed(1, 60, 21, 5)}${zed(2, 49, 11.5, 6.5)}${zed(3, 35, 2.5, 8)}</g>
</svg>`;

export function setupSleep(root, tab, bot) {
  const el = document.createElement('div');
  el.className = 'rs';
  root.insertBefore(el, root.querySelector('#robo-btn'));
  let now = '', stood = null, timer = 0, until = null, hid = false, shown = 0;   // stood: the project where it was last seen up
  const set = v => {
    clearTimeout(timer); timer = 0;
    if (v && !el.firstChild) el.innerHTML = svg(bot);
    if (!v && el.firstChild) el.textContent = '';
    now = v; root.dataset.sleep = v; tab.classList.toggle('inbed', !!v);
    if (v === 'tobed') timer = setTimeout(set, TOBED, 'asleep');
    if (v === 'wake') timer = setTimeout(set, WAKE, '');
  };
  return {
    get is() { return !!now; },                              // in the drawing, waking included
    get asleep() { return now === 'asleep' || now === 'tobed'; },
    get until() { return until; },                           // the latest reset of the full windows, in server seconds
    // list: values() of robot.js, null without the robot
    sync(list, busy) {
      const slug = list ? window.CLAD?.S?.project?.slug : null;
      const full = (list || []).filter(w => w.used >= 100 && w.resets_at != null);
      until = full.length ? Math.max(...full.map(w => w.resets_at)) : null;
      const unseen = tab.hidden || document.hidden;
      if (hid && !unseen) shown = Date.now();
      hid = unseen;
      const watched = stood === slug && !unseen && !reduced.matches && Date.now() - shown >= SETTLE;
      const moved = stood !== slug;
      stood = slug;
      if (!slug || busy || (moved && !full.length)) { if (now) set(''); return; }
      if (full.length) {
        if (now === 'asleep' && !moved) return;
        if (now === 'tobed' && !moved && !unseen) return;
        set(!now && watched && !moved ? 'tobed' : 'asleep');
      } else if (now && !(now === 'wake' && !unseen)) set(now !== 'wake' && watched ? 'wake' : '');
    },
  };
}
