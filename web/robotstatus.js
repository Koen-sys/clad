// The small robot beside the Designer status on the start page (contract 47): at work while the Designer is busy, sunbathing
// while it is connected with nothing to do, playing dead while it is away. The robot and two of its poses are the usage
// robot's own drawings; only CSS moves.
import { PARTS } from './robot.js';
import { build } from './robotwork.js';
import { deadSvg } from './robotdead.js';

const SCENES = ['hammer', 'shovel', 'blueprint'];
const shell = svg => svg.replaceAll('url(#rb-shell)', 'url(#rbx-shell)');       // its own gradient: #robo may not be drawn
const DEFS = `<svg class="rbx-defs" width="0" height="0"><defs><linearGradient id="rbx-shell" x1="0" y1="0" x2="0" y2="1"><stop offset="0" class="s0"/><stop offset=".55" class="s1"/><stop offset="1" class="s2"/></linearGradient></defs></svg>`;
const rays = [0, 45, 90, 135, 180, 225, 270, 315].map(a => `<path d="M0-9.500V-13" transform="rotate(${a})"/>`).join('');
const leg = (d, x, y, r) => `<path class="limb" d="${d}"/><rect class="shoe" x="-4" y="-6.500" width="7.500" height="13" rx="3.600" transform="translate(${x} ${y}) rotate(${r})"/>`;

// 112 x 64, the ground at y 62: a deck chair, the robot leaning back in it in sunglasses, a small sun
const sun = bot => `<svg class="rs-svg" viewBox="0 0 112 64">
<g transform="translate(96 15)"><g class="rs-rays">${rays}</g><circle class="rs-sun" r="7"/></g>
<path class="rs-frame" d="M14 14L52 62M10 62L58 40M50 45L78 62"/>
<path class="rs-canvas" d="M13 12q10 30 33 36l30 2"/><path class="rs-stripe" d="M13 12q10 30 33 36l30 2"/>
<g transform="translate(40 36) rotate(-38) translate(-32 -52)">${bot.TORSO}</g>
${leg('M48 43L66 40L80 53', 83, 54, -20)}
<g class="rs-foot">${leg('M46 46L70 36L88 45', 91, 45, -30)}</g>
<g transform="translate(27 21) rotate(-20) translate(-32 -25)">${bot.SKULL}${bot.VISOR}
<path class="rs-shades" d="M17 19h13v5q-1 4-6.500 4t-6.500-4zM34 19h13v5q-1 4-6.500 4t-6.500-4zM30 20.500h4"/><path class="rs-glint" d="M20 22l3-2M37 22l3-2"/>
<path class="rs-smile" d="M27 35.500q5 4 10 0"/></g>
<path class="limb" d="M36 34q-4 14 14 12"/><circle class="mitt" cx="52" cy="46" r="4.400"/>
<path class="rs-ground" d="M4 62.500h104"/>
</svg>`;

let now = '', scene = 0;
export function statusRobot(el, pose) {
  if (!el || pose === now) return;                  // a poll only redraws when the pose changes
  now = el.dataset.pose = pose;
  if (!pose) return el.replaceChildren();
  let html;
  if (pose === 'work') {
    const s = build(SCENES[scene++ % SCENES.length], PARTS);
    html = `<div class="rw" style="--dur:${s.dur}s">${s.svg}</div>`;
  } else html = pose === 'sun' ? sun(PARTS) : `<div class="rd">${deadSvg(PARTS)}</div>`;
  el.innerHTML = DEFS + shell(html);
}
