// The robot plays dead (contract 31): while the Designer is not connected (`CladLive.gone`, the #cwarn box) the usage robot
// lies on its back on the ledge. It topples when the Designer goes away and springs up when the Designer is back.
const FALL = 2000, REVIVE = 650;
const reduced = matchMedia('(prefers-reduced-motion: reduce)');

// Screen coordinates of the 112 x 58 drawing, the ledge at y 56. Head and torso are the robot's own pieces, turned on their back.
const HEAD = 'translate(32 31.5) rotate(-101) translate(-32 -25.5)';
const cross = x => `<path d="M${x - 3} 20.5l6 6M${x + 3} 20.5l-6 6"/>`;
const lamp = x => `<circle class="rd-glow" cx="${x}" cy="23.5" r="6"/><rect class="lit" x="${x - 2.6}" y="19.5" width="5.2" height="8" rx="2.6"/>`;
const leg = (d, x, y, r) => `<path class="limb" d="${d}"/><g transform="translate(${x} ${y}) rotate(${r})"><rect class="shoe" x="-6.5" y="-4" width="13" height="7.5" rx="3.6"/><path class="sole" d="M-4.500-3.500h9"/></g>`;
const petals = [0, 72, 144, 216, 288].map(a => `<circle class="petal" cx="0" cy="-3.6" r="2.9" transform="rotate(${a})"/>`).join('');
export const deadSvg = bot => `<svg width="112" height="58" viewBox="0 0 112 58" aria-hidden="true">
<g class="rd-body">
  <g class="rd-legs far">${leg('M73 38L82 20', 83.2, 17.5, 28)}</g>
  <g transform="translate(5 12)"><g transform="${HEAD}">${bot.TORSO}</g></g>
  <g class="rd-legs near">${leg('M74 47L94 32', 96.4, 30.2, 53)}</g>
  <path class="stem" d="M18 31.500C7 29 6 38 8 50"/><g class="rd-tip"><circle class="bulb" cx="8" cy="52" r="3.4"/><g class="rd-light"><circle class="rd-glow" cx="8" cy="52" r="5"/><circle class="lit" cx="8" cy="52" r="3.4"/></g></g>
  <g transform="${HEAD}">${bot.SKULL}${bot.VISOR}
    <g class="rd-x">${cross(25)}<g class="rd-shut">${cross(39)}</g></g>
    <g class="rd-awake">${lamp(25)}${lamp(39)}</g>
    <g class="rd-peek">${lamp(39)}</g>
    <path class="rd-mouth" d="M28 36.500h8"/>
  </g>
  <g class="rd-tongue"><path class="tongue" d="M40 30.500h5.500v8q0 3.200-2.750 3.200t-2.750-3.200z"/><path class="groove" d="M42.750 31.500v6.5"/></g>
  <path class="limb" d="M62 52q12 6 24 1"/><circle class="mitt" cx="89" cy="51.500" r="4.400"/>
  <g class="rd-flower"><path class="stalk" d="M65.500 33q-3-9 0-19"/><path class="leaf" d="M64 24q-7-.5-8-6q7-.5 8 6z"/><g transform="translate(66 10.500)">${petals}<circle class="pollen" r="2.6"/></g></g>
  <path class="limb" d="M59 36q-2 -9 6 -6"/><circle class="mitt" cx="66" cy="30.500" r="4.400"/>
</g>
<path class="rd-puff l" d="M13 55q-5 0-8-4M15 50l-4-4"/><path class="rd-puff r" d="M97 55q6 0 10-5M93 49l5-5"/>
</svg>`;

export function setupDead(root, tab, bot) {
  const el = document.createElement('div');
  el.className = 'rd';
  root.insertBefore(el, root.querySelector('#robo-btn'));
  let now = '', stood = null, fallT = 0, reviveT = 0;        // stood: the project where it was last seen on its feet
  const set = v => { now = v; root.dataset.dead = v; tab.classList.toggle('playdead', !!v); };
  const calm = () => { clearTimeout(reviveT); root.classList.remove('revive'); };
  return {
    get is() { return !!now; },
    sync(busy) {
      const slug = window.CLAD?.S?.project?.slug, gone = root.hidden ? null : window.CladLive?.gone;
      if (gone === true && !busy) {
        if (now && stood === slug) return;                   // lying already
        clearTimeout(fallT); calm();
        if (!el.firstChild) el.innerHTML = deadSvg(bot);
        const falls = stood === slug && !tab.hidden && !document.hidden && !reduced.matches;
        stood = slug;
        set(falls ? 'fall' : 'dead');
        if (falls) fallT = setTimeout(() => set('dead'), FALL);
        return;
      }
      if (now) {
        clearTimeout(fallT); set('');
        if (gone === false && !busy && stood === slug) {     // the Designer is back: up it springs
          root.classList.add('revive');
          reviveT = setTimeout(calm, REVIVE);
        }
      }
      stood = busy || gone === false ? slug : null;
    },
  };
}
