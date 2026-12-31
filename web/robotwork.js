// The robot at work (contract 30): while the Designer works or a part builds, the usage robot (robot.js) climbs onto the ledge with
// a hard hat on and works. A scene is data (drawings and key poses); its motion is turned into CSS keyframes once, so no code
// runs per frame. The state comes from live.js (`CladLive.work`), the same one the chat status line shows.
const HOLD = 2500, FLAP = 1500, CHEER = 1500, FAIL = 2000, LEAVE = 750;
const ROTATE = ['shovel', 'hammer', 'saw', 'blueprint'];
const STAGE = { queued: 'wait', running: 'weld', exporting: 'stack', meshing: 'stack', checks: 'measure', anchoring: 'wrench' };
const SAYS = {
  shovel: ['Digging into it.', 'Somewhere under here is your part.', 'Heavy lifting. Very heavy.'],
  hammer: ['If it does not fit, I hit it.', 'Measure twice, bonk once.', 'This nail had it coming.'],
  saw: ['Cutting to the chase.', 'Sawdust is my glitter.', 'Back, forth, back, forth.'],
  blueprint: ['I am sure this side goes up.', 'Reading the plan. For once.', 'Who drew this? Oh. Me.'],
  wait: ['In the queue. Tapping politely.', 'Any second now.'],
  weld: ['Do not look at the arc.', 'Hot work. Stand back.', 'Fusing bits together.'],
  stack: ['One block, then another block.', 'Careful, it is a tower now.'],
  measure: ['Looking very closely.', 'Yep, that is a part.', 'Checking my own homework.'],
  wrench: ['Lefty loosey, righty tighty.', 'Nearly snug. One more turn.'],
  cheer: ['Ta-da!'], fail: ['That did not go to plan.'],
};
const reduced = matchMedia('(prefers-reduced-motion: reduce)');

// ---------------------------------------------------------------- motion: key poses to CSS keyframes
const EASE = { lin: u => u, io: u => u * u * (3 - 2 * u), in: u => u * u * u, out: u => 1 - (1 - u) ** 3, step: u => (u < 1 ? 0 : 1) };
const BASE = { x: 0, y: 0, r: 0, sx: 1, sy: 1, o: 1 };
const full = keys => { let last = BASE; return keys.map(([t, p, ease = 'io']) => ({ t, ease, p: (last = { ...last, ...p }) })); };
function at(keys, t) {                                       // keys: full(); the ease of a key is that of the way to it
  let i = keys.findIndex(k => k.t >= t);
  if (i < 0) return keys[keys.length - 1].p;
  if (i === 0 || keys[i].t === t) return keys[i].p;
  const a = keys[i - 1], b = keys[i], u = EASE[b.ease]((t - a.t) / (b.t - a.t)), out = {};
  for (const n in BASE) out[n] = a.p[n] + (b.p[n] - a.p[n]) * u;
  return out;
}
const num = v => +v.toFixed(2);
const css = p => `transform:translate(${num(p.x)}px,${num(p.y)}px) rotate(${num(p.r)}deg) scale(${num(p.sx)},${num(p.sy)});opacity:${num(p.o)}`;
const world = (p, [hx, hy]) => { const c = Math.cos(p.r * Math.PI / 180), s = Math.sin(p.r * Math.PI / 180); return [p.x + hx * c - hy * s, p.y + hx * s + hy * c]; };

// ---------------------------------------------------------------- drawing
const WALL = (x, y) => `M${x} ${y + 18}v-14q0-4 4-4h2q4 0 4 4v14z`;      // a side of the little part being put together
const P = (d, cls) => `<path class="${cls}" d="${d}"/>`;
const R = (x, y, w, h, cls, rx = 1) => `<rect class="${cls}" x="${x}" y="${y}" width="${w}" height="${h}" rx="${rx}"/>`;
const C = (x, y, r, cls) => `<circle class="${cls}" cx="${x}" cy="${y}" r="${r}"/>`;
const mitt = ([x, y]) => `<g transform="translate(${x} ${y})">${C(0, 0, 4.8, 'mitt')}<path class="groove" d="M-1.5 1v3M1.5 1v3"/></g>`;
const HAT = P('M17 15.5C16.500 5.500 23 2 32 2s15.500 3.500 15 13.500Z', 'hat') + P('M29 2.500h6v10h-6z', 'hat-rib') + R(12, 13.5, 40, 4.2, 'hat', 2.1) + P('M21 11q1-4.500 5.500-6', 'shine');
const legs = x => R(x, 73, 5, 2.5, 'wood-d', 0.5);                                // a block under a beam
const trestle = (x, y, w) => R(x, y, w, 8, 'wood', 1.5) + P(`M${x + 4} ${y + 4}h${w - 9}`, 'grain') + P(`M${x + 7} ${y + 8}l-4 ${67.500 - y}M${x + w - 7} ${y + 8}l4 ${67.500 - y}`, 'trestle');
// a particle flying through `points` between times a and b, invisible otherwise
const fly = (svg, a, b, points, o = 1) => {
  const n = points.length - 1, first = { x: points[0][0], y: points[0][1], o: 0 };
  const turn = i => { const [p, q] = [points[Math.max(0, i - 1)], points[Math.max(1, i)]]; return Math.atan2(q[1] - p[1], q[0] - p[0]) * 180 / Math.PI; };
  return { svg, keys: [[0, { ...first, r: turn(0) }, 'step'], [a, { ...first, r: turn(0) }, 'step'],
    ...points.map(([x, y], i) => [a + (b - a) * i / n + 0.5, { x, y, r: turn(i), o: i === n ? 0 : o }, 'lin']), [100, { o: 0 }, 'lin']] };
};
const spark = (a, b, pts) => fly(P('M-4 0H3', 'spark') + P('M1 0h2', 'spark-tip'), a, b, pts);
const impact = (x, y, a) => ({ svg: P('M-9-2l-5-3M-6-7l-2-5M9-2l5-3M6-7l2-5', 'hit'), keys: [[0, { x, y, o: 0, sx: 0.5, sy: 0.5 }], [a, {}, 'step'], [a + 1, { o: 1 }, 'step'], [a + 12, { sx: 1.1, sy: 1.1 }, 'out'], [a + 16, { o: 0 }], [100, {}]] });

const TAP_SHOE = `<path class="limb" d="M26 62v9"/>` + R(18.5, 69, 12, 6.5, 'shoe', 3.2);

// Robot coordinates: the robot is the 64 x 76 drawing, feet at y 75.5; the job site is left of it (x below 0).
// tool: poses of the thing in the near hand; its drawing has that hand at 0,0. near/far: a point on the tool, or own poses.
const SCENES = {
  shovel: {
    dur: 1.9, still: 14,
    tool: [[0, { x: -1, y: 58, r: -28 }], [14, { x: -5, y: 61, r: -33 }, 'in'], [28, { x: -3, y: 58, r: -16 }], [46, { x: 3, y: 51, r: 34 }, 'in'], [56, { x: 5, y: 49, r: 47 }, 'out'], [74, { x: 1, y: 55, r: 4 }], [100, { x: -1, y: 58, r: -28 }]],
    toolSvg: P('M17 0H-23', 'shaft') + P('M18-4.500v9', 'shaft') + P('M-21-6.500L-31-5.500Q-38 0-31 5.500L-21 6.500Z', 'metal'),
    carry: { svg: P('M-35-4q2-7 7-5q5-3 7 4q-7 2-14 1z', 'dirt'), keys: [[0, { o: 0 }], [12, { o: 0 }], [16, { o: 1 }, 'step'], [46, {}], [50, { o: 0 }, 'step'], [100, {}]] },
    far: [16, 0], farFront: true, elbow: -9,                 // the elbow hangs under the shaft, so the arm is seen
    back: P('M-68 75.500Q-60 66-53 62Q-46 53-38 62Q-28 67-23 75.500Z', 'dirt') + C(-61, 73.5, 2.2, 'stone') + C(-48, 63, 1.8, 'stone'),
    front: P('M-40 75.500Q-35 67-29 69Q-23 70-19 75.500Z', 'dirt') + C(-27, 73, 1.6, 'stone'),
    body: [[0, { y: 0, r: -3 }], [14, { y: 2.5, r: -6 }, 'in'], [46, { y: -1, r: 2 }, 'in'], [60, { y: -1, r: 4 }, 'out'], [100, { y: 0, r: -3 }]],
    head: [[0, { r: -6 }], [14, { r: -10, y: 1 }], [48, { r: 4, y: -0.5 }], [70, { r: 9 }], [100, { r: -6 }]],
    eyes: [[0, { x: -1, y: 2 }], [30, {}], [48, { x: -1, y: -2 }], [70, { x: 3, y: -1 }], [100, { x: -1, y: 2 }]],
    fx: [[-26, 30, 18, -5, 56, 12, 3.6], [-30, 33, 10, -4, 50, 20, 2.8], [-23, 27, 24, -2, 62, 6, 2.4], [-32, 37, 2, 3, 40, 26, 2.2]].map(([x, y, mx, my, ex, ey, r], i) =>
      fly(C(0, 0, r, 'dirt'), 47 + i * 2, 76 + i * 3, [[x, y], [(x + mx) / 2 - 2, (y + my) / 2 - 3], [mx, my], [(mx + ex) / 2 + 2, (my + ey) / 2 - 2], [ex, ey]]))
      .concat([fly(C(0, 0, 2, 'dirt'), 14, 30, [[-30, 68], [-35, 61], [-39, 66]]), fly(C(0, 0, 1.6, 'dirt'), 14, 30, [[-28, 68], [-22, 62], [-19, 70]])]),
  },
  hammer: {
    dur: 1.1, still: 0,
    tool: [[0, { x: 3, y: 51, r: 0 }], [14, { x: 4, y: 48, r: 16 }, 'out'], [52, { x: 9, y: 43, r: 70 }, 'io'], [66, { x: 10, y: 42, r: 80 }, 'out'], [77, { x: 3, y: 51, r: 0 }, 'in'], [100, {}]],
    toolSvg: P('M6 0H-17', 'handle') + R(-23.5, -8, 9, 14, 'metal', 1.5) + P('M-23.500-4.500h9', 'edge'),
    far: [[0, { x: 49, y: 59 }]],
    back: trestle(-40, 62, 40) + R(-17.2, 57.5, 2.4, 6, 'nail', 0.5) + R(-19.5, 56.6, 7, 2, 'nail', 0.8) + R(-33, 61, 7, 2, 'nail', 0.8),
    body: [[0, { y: 2, r: -4 }], [20, { y: 0, r: -1 }], [64, { y: -1.5, r: 4 }], [77, { y: 2.5, r: -5 }, 'in'], [100, { y: 2, r: -4 }]],
    head: [[0, { r: -8, y: 1.5 }], [20, { r: -5 }], [64, { r: 3, y: -0.5 }], [77, { r: -9, y: 2 }, 'in'], [100, { r: -8, y: 1.5 }]],
    eyes: [[0, { x: -1, y: 2 }], [40, { x: -1, y: 0 }], [77, { x: -1, y: 2 }], [100, {}]],
    fx: [impact(-16, 57, 77), spark(77, 98, [[-21, 56], [-30, 48], [-35, 53]]), spark(77, 96, [[-12, 56], [-5, 46], [0, 48]])],
  },
  saw: {
    dur: 0.95, still: 45,
    tool: [[0, { x: 5, y: 42, r: -32 }], [46, { x: -6, y: 49, r: -32 }], [54, { x: -6, y: 49, r: -32 }], [100, { x: 5, y: 42, r: -32 }]],
    toolSvg: P('M-3-7L-36-4V2L-30.5 8.0L-29.4 2.8L-23.9 8.8L-22.8 3.6L-17.3 9.6L-16.2 4.4L-10.7 10.4L-9.6 5.2L-4.1 11.2L-3.0 6.0Z', 'blade saw')
      + P('M-5-8h8q4 1 4 7.500t-4 8.500h-8z', 'handle-d'),
    cut: 68,                                                 // the blade is not drawn below this: it is inside the beam
    far: [[0, { x: 10, y: 61 }]], farFront: true,
    back: '',
    front: legs(-32) + legs(8) + R(-38, 63, 54, 10, 'wood', 1.5) + P('M-34 68.500h19M-6 68.500h17', 'grain') + P('M-13.500 63v5', 'kerf') + mitt([10, 61]),
    body: [[0, { y: 0, r: 3 }], [46, { y: 1.5, r: -5 }], [54, { y: 1.5, r: -5 }], [100, { y: 0, r: 3 }]],
    head: [[0, { r: -5 }], [50, { r: -10, y: 1.5 }], [100, { r: -5 }]],
    eyes: [[0, { x: -1, y: 1 }], [50, { x: -2, y: 2 }], [100, { x: -1, y: 1 }]],
    fx: [[6, -20, 74], [18, -4, 73], [30, -24, 75], [55, -2, 74], [68, -19, 72], [2, 0, 68]].map(([a, x, y], i) => fly(C(0, 0, i % 2 ? 1.6 : 2.2, 'dust'), a, a + 30, [[-14, 62], [(x - 14) / 2, 52 + (i % 3) * 2], [x, y]])),
  },
  blueprint: {
    dur: 5, still: 10,
    tool: [[0, { x: -7, y: 56, r: -3 }], [30, { y: 54, r: 1 }], [56, { y: 56, r: -3 }], [66, { y: 59, r: -9 }], [88, {}], [100, { x: -7, y: 56, r: -3 }]],
    toolSvg: R(-3, -15, 34, 23, 'paper', 1) + R(-5.5, -16, 4.5, 25, 'paper-roll', 2.2) + R(29, -16, 4.5, 25, 'paper-roll', 2.2) + P('M3-9h11v11H3zM19-4a4.500 4.500 0 1 0 .100 0M3 5h11M3 3.500v3M14 3.500v3M17-10h9', 'ink'),
    near: [-3, 1],
    far: [[0, { x: 24, y: 55 }], [56, { x: 24, y: 55 }], [61, { x: 59, y: 38 }, 'in'], [66, { x: 58, y: 18 }, 'out'], [71, { x: 55, y: 12 }, 'lin'], [76, { x: 59, y: 20 }, 'lin'], [81, { x: 55, y: 12 }, 'lin'], [86, { x: 59, y: 20 }, 'lin'], [91, { x: 59, y: 38 }], [96, { x: 24, y: 55 }], [100, {}]],
    farFront: true,
    back: R(-56, 61, 19, 14.5, 'wood', 1.5) + P('M-56 61l19 14.500M-37 61l-19 14.500', 'grain') + R(-52, 49, 13, 12, 'wood', 1.5) + P('M-52 55h13', 'grain'),
    body: [[0, { r: -1 }], [30, { y: -0.5, r: 1 }], [56, { r: -1 }], [66, { r: 3 }], [90, { r: 3 }], [100, { r: -1 }]],
    head: [[0, { r: -4, y: 2 }], [18, { r: -7 }], [40, { r: 1 }], [56, { r: -4 }], [66, { r: 10, y: 0 }], [90, { r: 10 }], [100, { r: -4, y: 2 }]],
    eyes: [[0, { x: -3, y: 3 }], [16, { x: 2, y: 3 }, 'io'], [20, { x: -3, y: 3.5 }], [36, { x: 2, y: 3.5 }], [40, { x: -3, y: 4 }], [54, { x: 2, y: 4 }], [66, { x: 1, y: -3 }], [90, { x: 1, y: -3 }], [100, { x: -3, y: 3 }]],
    fx: [{ svg: P('M-4-5q0-4 4-4t4 4q0 2.500-4 4.500v3M0 7v.100', 'qmark'), keys: [[0, { x: -20, y: 22, o: 0, sx: 0.5, sy: 0.5 }], [64, {}], [70, { o: 1, sx: 1.15, sy: 1.15 }, 'out'], [74, { sx: 1, sy: 1 }], [90, {}], [95, { o: 0, y: 17 }], [100, {}]] }],
  },
  wait: {
    dur: 1.3, still: 0,
    tool: [[0, { x: 6, y: 55, r: -14 }], [50, { y: 54, r: -8 }], [100, { y: 55, r: -14 }]],
    toolSvg: P('M0 7V-12', 'wrench-h') + P('M-6-23q-4 9 3.500 12.500h5q7.500-3.500 3.500-12.500l-3.500-1.500v7h-5v-7z', 'metal'),
    far: [[0, { x: 49, y: 59 }]],
    tap: [[0, {}], [20, { r: 0 }], [38, { r: 30 }, 'out'], [46, { r: 0 }, 'in'], [62, {}], [80, { r: 30 }, 'out'], [90, { r: 0 }, 'in'], [100, {}]],
    back: P('M-44 72L-37 52h6l7 20z', 'cone') + P('M-40.500 62h13l1.800 5h-16.600z', 'cone-w') + R(-48, 71.5, 28, 4, 'cone', 1.5),
    body: [[0, { r: 2 }], [46, { y: 0.8 }], [60, { y: 0 }], [90, { y: 0.8 }], [100, { y: 0, r: 2 }]],
    head: [[0, { r: 8 }], [40, { r: 8 }], [52, { r: 3, y: 0.5 }], [92, { r: 3 }], [100, { r: 8 }]],
    eyes: [[0, { x: -3, y: 1 }], [40, { x: -3, y: 1 }], [50, { x: 2, y: -2 }], [90, { x: 2, y: -2 }], [100, { x: -3, y: 1 }]],
    fx: [[-41, 8], [-31, 30], [-21, 52]].map(([x, a]) => ({ svg: C(0, 0, 2.6, 'tick-dot'), keys: [[0, { x, y: 36, o: 0 }], [a, {}], [a + 3, { o: 1, y: 33 }, 'out'], [a + 10, { y: 36 }], [88, {}], [92, { o: 0 }], [100, {}]] }))
      .concat([{ svg: P('M-2 0l-6-2M-1-3l-4-4', 'hit'), keys: [[0, { x: 18, y: 72, o: 0 }], [45, {}], [47, { o: 1 }, 'step'], [58, { o: 0 }], [89, {}], [91, { o: 1 }, 'step'], [100, { o: 0 }]] }]),
  },
  weld: {
    dur: 2.4, still: 0, mask: true,
    tool: [[0, { x: 1, y: 49.5, r: -30 }], [25, { x: -0.5, y: 50, r: -32 }], [50, { x: 1.5, y: 49.5, r: -29 }], [75, { x: 3, y: 49, r: -28 }], [100, { x: 1, y: 49.5, r: -30 }]],
    toolSvg: P('M3 1q9 5 5 14t3 12', 'cable') + P('M4 0H-7', 'torch') + P('M-7 0L-13 0', 'torch-n') + P('M-13 0H-19', 'wire') + P('M-1 1.500l-1 5', 'torch'),
    far: [[0, { x: 49, y: 59 }]],
    back: R(-44, 63, 40, 4.5, 'steel', 1) + P('M-40 67.500v8M-9 67.500v8', 'trestle') + R(-36, 59, 30, 4, 'metal', 0.8) + R(-25, 45, 5, 14, 'metal', 0.8) + P('M-20 58.500h9', 'bead'),
    body: [[0, { y: 1, r: -5 }], [50, { y: 1.8, r: -6 }], [100, { y: 1, r: -5 }]],
    head: [[0, { r: -7, y: 1 }], [50, { r: -9, y: 1.5 }], [100, { r: -7, y: 1 }]],
    eyes: [[0, { x: -1, y: 0.5 }]],
    // the arc: a small bright star at the torch tip; only it flickers, its light breathes slowly
    arc: true,
    fx: [[-28, 42, -37, 62], [-33, 52, -47, 72], [-22, 34, -31, 36], [-9, 41, -3, 58], [-29, 47, -41, 47], [-13, 33, -8, 34], [-31, 62, -44, 75], [-7, 52, 0, 72]]
      .map(([mx, my, ex, ey], i) => spark(i * 9, i * 9 + 30, [[-18, 56], [mx, my], [ex, ey]])),
  },
  stack: {
    dur: 2.4, still: 66,
    tool: [[0, { x: 9, y: 66, r: 0 }], [12, { x: 9, y: 66 }], [42, { x: 6, y: 46, r: 6 }, 'out'], [58, { x: 0, y: 53, r: 0 }], [68, { x: 0, y: 65.5 }, 'in'], [76, { x: 1, y: 66 }], [84, { x: 4, y: 48 }], [100, { x: 9, y: 66 }]],
    toolSvg: '',
    carry: { svg: P(WALL(-10, -18), 'part held') + C(-5, -11, 2.4, 'hole'), keys: [[0, { o: 0 }], [6, { o: 0 }], [8, { o: 1 }, 'step'], [69, {}], [70, { o: 0 }, 'step'], [100, {}]] },
    near: [-3, 1],
    far: [[0, { x: 49, y: 59 }]],
    // a U bracket: the base and one side are there, the other side is on its way
    back: P('M-26 65.500h26v8q0 2-2 2h-22q-2 0-2-2z', 'part') + P(WALL(-26, 47.5), 'part') + C(-21, 54.5, 2.4, 'hole') + P(WALL(-10, 47.5), 'ghost'),
    set: { svg: P(WALL(-10, 47.5), 'part') + C(-5, 54.5, 2.4, 'hole'), keys: [[0, { o: 0 }], [68, { o: 0 }], [70, { o: 1 }, 'step'], [94, {}], [99, { o: 0 }], [100, {}]] },
    body: [[0, { y: 2, r: 4 }], [12, { y: 2.5 }], [42, { y: -2, r: 0 }], [68, { y: 1.5, r: -5 }], [84, { y: 0, r: -2 }], [100, { y: 2, r: 4 }]],
    head: [[0, { r: 4, y: 1 }], [42, { r: 0, y: 0 }], [68, { r: -9, y: 1.5 }], [84, { r: -6 }], [100, { r: 4, y: 1 }]],
    eyes: [[0, { x: 1, y: 2 }], [42, { x: 0, y: -2 }], [68, { x: -2, y: 1 }], [100, { x: 1, y: 2 }]],
    fx: [impact(-5, 47, 68)],
  },
  measure: {
    dur: 3.2, still: 30,
    tool: [[0, { x: 4, y: 57, r: 4 }], [30, { x: -1, y: 55, r: -2 }], [50, {}], [78, { x: 8, y: 58, r: 8 }], [100, { x: 4, y: 57, r: 4 }]],
    toolSvg: P('M2 1L-9-4', 'handle') + C(-17, -7.5, 10, 'lens') + P('M-23-9q1-5 6-6', 'shine'),
    far: [[0, { x: 49, y: 59 }]],
    back: R(-40, 63, 36, 4, 'wood', 1) + P('M-36 67v8.500M-9 67v8.500', 'trestle') + P('M-30 63V45h9v9h13v9z', 'part') + C(-25.5, 50, 2.2, 'hole'),
    body: [[0, { r: -3 }], [30, { y: 1.5, r: -7 }], [50, { y: 1.5, r: -7 }], [78, { y: 0, r: -2 }], [100, { r: -3 }]],
    head: [[0, { r: -6 }], [30, { r: -11, y: 2 }], [50, { r: -11, y: 2 }], [78, { r: -3, y: 0 }], [100, { r: -6 }]],
    eyes: [[0, { x: -1, y: 1 }], [30, { x: -2, y: 2.5 }], [50, { x: -2, y: 2.5 }], [78, { x: 0, y: 0 }], [100, { x: -1, y: 1 }]],
    fx: [{ svg: C(0, 0, 8, 'tick-bg') + P('M-4 0l3 3 5.500-6', 'tick'), keys: [[0, { x: -47, y: 36, o: 0, sx: 0.3, sy: 0.3 }], [52, {}], [58, { o: 1, sx: 1.25, sy: 1.25 }, 'out'], [64, { sx: 1, sy: 1 }], [86, {}], [94, { o: 0, y: 30 }], [100, {}]] }],
  },
  wrench: {
    dur: 1.5, still: 0,
    tool: wrenchPoses([[0, -34, 'lin'], [30, -6, 'in'], [40, -8, 'io'], [58, 24, 'out'], [68, 26, 'lin'], [100, -34, 'io']]),
    toolSvg: ['wrench-o', 'wrench-h'].map(c => P('M5 0H-12M-23.500-5.500A7.200 7.200 0 1 1-23.500 5.500', c)).join(''),
    far: [[0, { x: 49, y: 59 }]],
    back: R(-33, 41, 29, 34.5, 'steel', 2) + C(-29, 45, 1.4, 'stone') + C(-8, 45, 1.4, 'stone') + C(-29, 71, 1.4, 'stone') + C(-8, 71, 1.4, 'stone'),
    bolt: { svg: P('M5 0L2.500 4.300H-2.500L-5 0L-2.500-4.300H2.500Z', 'nail') + C(0, 0, 1.6, 'hole'), keys: [[0, { x: -15, y: 56, r: -34 }, 'lin'], [30, { r: -6 }, 'in'], [40, { r: -8 }], [58, { r: 24 }, 'out'], [68, { r: 26 }, 'lin'], [100, {}]] },
    body: [[0, { r: -2 }], [30, { y: 1, r: -5 }], [40, { y: 0.5 }], [58, { y: 2.5, r: -7 }, 'out'], [68, { y: 2.5 }], [100, { y: 0, r: -2 }]],
    head: [[0, { r: -5 }], [30, { r: -8, y: 1 }], [58, { r: -12, y: 2.5 }], [68, { r: -11 }], [100, { r: -5, y: 0 }]],
    eyes: [[0, { x: -2, y: 0 }], [58, { x: -2, y: 2.5 }], [100, { x: -2, y: 0 }]],
    fx: [{ svg: P('M-10-6l-5-4M-12 1h-6M-7-11l-2-5', 'hit'), keys: [[0, { x: -15, y: 56, o: 0 }], [56, {}], [59, { o: 1, sx: 1.2, sy: 1.2 }, 'out'], [68, {}], [74, { o: 0 }], [100, {}]] }],
  },
  cheer: {
    dur: 0.75, still: 50,
    tool: [[0, {}]], toolSvg: '',
    near: [[0, { x: 7, y: 36 }], [50, { x: 1, y: 22 }, 'out'], [100, { x: 7, y: 36 }, 'in']],
    far: [[0, { x: 57, y: 36 }], [50, { x: 63, y: 22 }, 'out'], [100, { x: 57, y: 36 }, 'in']],
    farFront: true,
    hop: [[0, { y: 0, sx: 1.08, sy: 0.9 }], [50, { y: -2, sx: 0.96, sy: 0.98 }, 'out'], [100, { y: 0, sx: 1.08, sy: 0.9 }, 'in']],
    fx: [[-8, 18, '-18 10', 'ok'], [2, 10, '-6 5', 'warn'], [56, 10, '61 5', 'info'], [-16, 58, '-28 50', 'ok'], [-14, 40, '-30 30', 'info'], [8, 18, '-8 12', 'spark'], [-22, 26, '-36 14', 'warn']]
      .map(([x, y, to, c], i) => fly(P('M0-3.500L1-1 3.500 0 1 1 0 3.500-1 1-3.500 0-1-1Z', 'conf ' + c), i * 4, 70 + i * 4, [[x, y], to.split(' ').map(Number)])),
  },
  fail: {
    dur: 2, still: 30, once: true,
    tool: [[0, {}]], toolSvg: '',
    near: [[0, { x: 12, y: 62 }]], far: [[0, { x: 52, y: 62 }]],
    sad: true,
    // the bracket on the bench: the upright with a stump of the base, and the rest of the base knocked loose
    back: R(-46, 66, 46, 4.5, 'steel', 1) + P('M-42 70.500v5M-5 70.500v5', 'trestle')
      + P('M-40 66V42q0-2 2-2h5q2 0 2 2v15h8l-4 2.500 5 2-4.500 2 2.500 2.500z', 'metal') + C(-35.5, 47, 2, 'hole')
      + `<g transform="translate(-17 65) rotate(-13)">${P('M0 0l3-2.500-3.500-3 5-3.500H17q2 0 2 2v5q0 2-2 2z', 'metal')}${C(12, -4.5, 2, 'hole')}</g>`
      + P('M-22 55l-1-6M-17 57l4-5M-27 52l-3-4', 'hit'),
    body: [[0, { y: 0 }], [15, { y: 2 }], [100, { y: 2 }]],
    head: [[0, { r: 0 }], [14, { r: -4, y: 3 }], [26, { x: -4, r: -7 }], [40, { x: 4, r: 7 }], [54, { x: -4, r: -7 }], [68, { x: 4, r: 7 }], [82, { x: 0, r: 0 }], [100, {}]],
    eyes: [[0, { x: 0, y: 2.5 }]],
    fx: [[-18, 0, 7], [-12, 8, 6], [-22, 14, 5], [-15, 22, 8]].map(([x, a, r], i) => ({ svg: C(0, 0, r, 'smoke'), keys: [[0, { x, y: 52, o: 0, sx: 0.3, sy: 0.3 }], [a, {}], [a + 14, { y: 40, o: 0.8, sx: 1, sy: 1 }, 'out'], [a + 72, { x: x + (i % 2 ? 9 : -5), y: 16 - i * 2, o: 0, sx: 1.4, sy: 1.4 }, 'lin'], [100, {}]] })),
  },
};
function wrenchPoses(angles) {                               // the hand circles the bolt: many small steps along that arc
  const keys = full(angles.map(([t, r, ease]) => [t, { r }, ease]));
  const times = [...new Set([...angles.map(a => a[0]), ...Array.from({ length: 25 }, (_, i) => i * 4)])].sort((a, b) => a - b);
  return times.map(t => { const r = at(keys, t).r, a = r * Math.PI / 180; return [t, { x: -15 + 19 * Math.cos(a), y: 56 + 19 * Math.sin(a), r }, 'lin']; });
}

// ---------------------------------------------------------------- a scene as svg + keyframes
const built = new Map();
let sheet;
export function build(id, bot) {
  if (built.has(id)) return built.get(id);
  const S = SCENES[id], rules = [];
  const all = [S.tool, S.near, S.far, S.body, S.head, S.eyes, S.hop, S.tap].filter(k => k && typeof k[0] !== 'number');
  const times = new Set([0, 100]);
  for (const keys of all) keys.forEach(k => times.add(k[0]));
  const grid = [...times].sort((a, b) => a - b).flatMap((t, i, l) => {       // fine steps: the limbs follow the hands closely
    const next = l[i + 1];
    if (next == null) return [t];
    const n = Math.ceil((next - t) / 5);
    return Array.from({ length: n }, (_, j) => t + (next - t) * j / n);
  });
  let n = 0;
  // one animated <g>; `frames` = [[time, pose]] already sampled, `still` = the pose shown without motion
  const anim = (frames, inner, cls, still) => {
    const name = `rw-${id}-${n++}`, moves = new Set(frames.map(f => css(f[1]))).size > 1;
    if (moves) rules.push(`@keyframes ${name}{${frames.map(([t, p]) => `${num(t)}%{${css(p)}}`).join('')}}`);
    return `<g class="${cls}" style="${css(still)}${moves ? `;animation-name:${name}` : ''}">${inner}</g>`;
  };
  const track = (keys, inner, cls = 'rw-t') => { const k = full(keys); return anim(grid.map(t => [t, at(k, t)]), inner, cls, at(k, S.still)); };
  const own = (keys, inner, cls = 'rw-t') => { const k = full(keys); return anim(k.map(x => [x.t, x.p]), inner, cls, at(k, S.still)); };   // particles: only their own keys
  const tool = full(S.tool), toolAt = t => at(tool, t);
  const hand = (def, dflt) => {                              // where a hand is at time t
    const d = def || dflt;
    if (typeof d[0] === 'number') return { on: d, at: t => world(toolAt(t), d) };
    const k = full(d);
    return { at: t => { const p = at(k, t); return [p.x, p.y]; } };
  };
  const near = hand(S.near, [0, 0]), far = hand(S.far, [49, 59]);
  const limb = (h, sx, sy, bend) => {                        // a filled band of length 1, turned and stretched to the hand (its width stays)
    let last = null;
    const pose = t => {
      const [x, y] = h.at(t);
      let r = Math.atan2(y - sy, x - sx) * 180 / Math.PI;
      if (last != null) r += 360 * Math.round((last - r) / 360);
      last = r;
      return { ...BASE, x: sx, y: sy, r, sx: Math.hypot(x - sx, y - sy) };
    };
    const frames = grid.map(t => [t, pose(t)]);
    last = null;
    return anim(frames, P(`M0-1.700Q.5 ${bend - 1.7} 1-1.700V1.700Q.5 ${bend + 1.7} 0 1.700Z`, 'sleeve'), 'rw-t', pose(S.still));
  };
  const loose = h => (h.on ? '' : anim(grid.map(t => { const [x, y] = h.at(t); return [t, { ...BASE, x, y }]; }), mitt([0, 0]), 'rw-t', { ...BASE, x: h.at(S.still)[0], y: h.at(S.still)[1] }));
  const held = track(S.tool, S.toolSvg + (S.carry ? own(S.carry.keys, S.carry.svg) : '') + (near.on ? mitt(near.on) : '') + (far.on ? mitt(far.on) : ''));
  const farArm = limb(far, 42, 50, -5), nearArm = limb(near, 22, 50, S.elbow || 5);
  const about = (x, y, keys, inner, cls) => `<g transform="translate(${x} ${y})">${track(keys || [[0, {}]], `<g transform="translate(${-x} ${-y})">${inner}</g>`, cls)}</g>`;

  // only the eyes and mouth look to the job; cheeks, sweat drop and zzz stay put on the skull
  const eyes = S.sad ? `<g>${bot.EYES.match(/<g class="e-worried">(.*)<\/g>/)[1]}</g>` : bot.EYES;
  const mouth = S.sad ? `<g class="mouth">${P('M27 39q5-5.500 10 0', 'sad')}</g>` : bot.MOUTH;
  const face = `${bot.VISOR}<g transform="translate(-2.5 0)">${about(32, 24, S.eyes, eyes, 'rw-t rw-look')}${mouth}</g>${S.sad ? '' : bot.CHEEKS}${bot.EXTRA}`;
  // the antenna goes through the hat: the robot's own light, on a longer stem
  const antenna = `${P('M32 4V-2', 'stem straight')}${P('M32 4q0-9-8-6', 'stem bent')}<g transform="translate(0 -7)">${bot.ANTENNA.slice(bot.ANTENNA.indexOf('<g class="tip">'))}</g>`;
  const mask = S.mask ? `<g class="rw-mask">${P('M10 18q0-5 5-5h27q5 0 5 5v13q0 11-18.500 13Q10 42 10 31Z', 'mask')}${R(15, 20, 27, 10, 'mask-glass', 2.5)}
    <rect class="mask-eye" x="20" y="22.500" width="5.500" height="5" rx="2"/><rect class="mask-eye" x="32" y="22.500" width="5.500" height="5" rx="2"/>${P('M14 36.500h8', 'mask-slit')}${C(12, 19, 1.6, 'stone')}${C(45, 19, 1.6, 'stone')}</g>` : '';
  const head = about(32, 40, S.head, bot.SKULL + face + `<g class="rw-hat">${HAT}${antenna}</g>` + mask, 'rw-t rw-look');
  const feet = S.tap
    ? `<g class="legs"><g transform="translate(29 74)">${track(S.tap, `<g transform="translate(-29 -74)">${TAP_SHOE}</g>`)}</g><path class="limb" d="M38 62v9"/>${R(33.5, 69, 12, 6.5, 'shoe', 3.2)}</g>`
    : bot.LEGS;
  const upper = about(32, 68, S.body, bot.TORSO + head, 'rw-t');
  const caps = C(21.5, 50, 2.6, 'cap') + C(42.5, 50, 2.6, 'cap');
  const inHand = S.cut ? `<g clip-path="url(#rw-cut)">${held}</g>` : held;
  const body = (S.farFront ? '' : farArm) + feet + upper + (S.farFront ? farArm : '') + nearArm + caps + inHand + loose(near) + loose(far);
  const hop = S.hop ? `<g transform="translate(32 75)">${track(S.hop, `<g transform="translate(-32 -75)">${body}</g>`)}</g>` : body;

  let fx = (S.fx || []).map(f => own(f.keys, f.svg, 'rw-t rw-fx')).join('');
  if (S.arc) {                                               // at the torch tip, moving with it
    const tip = t => { const [x, y] = world(toolAt(t), [-19.5, 0]); return { ...BASE, x, y }; };
    const core = Array.from({ length: 13 }, (_, i) => ({ ...BASE, t: i * 100 / 12, sx: [1, 0.72, 1.12, 0.8][i % 4], sy: [1, 1.1, 0.75, 0.9][i % 4], r: (i % 4) * 22, o: i % 2 ? 0.85 : 1 }));
    fx = anim(grid.map(t => [t, tip(t)]), own([[0, { o: 0.3 }], [20, { o: 0.55 }], [40, { o: 0.32 }], [60, { o: 0.5 }], [80, { o: 0.34 }], [100, { o: 0.3 }]], '<circle cx="0" cy="0" r="30" fill="url(#rw-light)"/>', 'rw-t')
      + anim(core.map(p => [p.t, p]), P('M0-8L1.800-2.200 7-5 3 0 8 3 2 2.500 1 8-1.500 2.800-7 5-3.200 0-8-3-2-2Z', 'arc-star') + C(0, 0, 2.6, 'arc-core'), 'rw-t', BASE), 'rw-t rw-fx rw-arc', tip(S.still)) + fx;
  }
  const svg = `<svg class="rw-svg" width="136" height="84" viewBox="-70 -8.5 136 84" aria-hidden="true">
<defs><radialGradient id="rw-light"><stop offset="0" class="l0"/><stop offset=".35" class="l1"/><stop offset="1" class="l2"/></radialGradient>${S.cut ? `<clipPath id="rw-cut"><rect x="-70" y="-20" width="140" height="${S.cut + 20}"/></clipPath>` : ''}</defs>
<g class="rw-site">${S.back || ''}${S.set ? own(S.set.keys, S.set.svg) : ''}</g><g class="rw-bot">${hop}</g><g class="rw-site">${S.front || ''}${S.bolt ? track(S.bolt.keys, S.bolt.svg) : ''}</g>${fx}</svg>`;
  if (rules.length) {
    sheet ||= document.head.appendChild(Object.assign(document.createElement('style'), { id: 'rw-keyframes' }));
    sheet.textContent += rules.join('\n');
  }
  const out = { svg, dur: S.dur, once: !!S.once };
  built.set(id, out);
  return out;
}

// ---------------------------------------------------------------- the robot: rest -> work -> cheer -> leave -> rest
export function setupWork(root, tab, bot, isOpen) {
  const stage = document.createElement('div');
  stage.className = 'rw';
  root.insertBefore(stage, root.querySelector('#robo-btn'));
  const job = root.querySelector('.rb-job');
  let phase = 'rest', scene = null, since = 0, slug = null, seen = null, forced = null, lastWork = null, saying = '';
  let endT = 0, holdT = 0, rotateT = 0, phaseT = 0;
  const stop = () => { clearTimeout(endT); clearTimeout(holdT); clearTimeout(rotateT); clearTimeout(phaseT); endT = holdT = rotateT = 0; };
  const pick = list => list[Math.floor(Math.random() * list.length)];
  const state = () => window.CladLive?.state;

  function draw(id) {
    const s = build(id, bot);
    stage.innerHTML = s.svg;
    stage.dataset.scene = scene = id;
    stage.style.setProperty('--dur', `${s.dur}s`);
    stage.classList.toggle('once', s.once);
    since = Date.now();
    saying = pick(SAYS[id]);
    job.textContent = saying;
  }
  function show(id) {
    draw(id);
    clearTimeout(rotateT); rotateT = 0;
    if (ROTATE.includes(id)) { lastWork = id; rotateT = setTimeout(rotate, 20000 + Math.random() * 10000); }
  }
  function rotate() {
    rotateT = setTimeout(rotate, 2000);
    if (forced || phase !== 'work' || isOpen() || document.hidden || tab.hidden || endT) return;
    show(pick(ROTATE.filter(x => x !== lastWork)));
  }
  function setPhase(p) {
    phase = p;
    root.dataset.work = p === 'rest' ? '' : p;
    tab.classList.toggle('atwork', p !== 'rest');
    job.hidden = p === 'rest';
  }
  function rest() {
    stop(); setPhase('rest');
    stage.innerHTML = ''; scene = null; delete stage.dataset.scene; job.textContent = saying = '';
  }
  function enter(id) {                                       // climb up (from rest), or just change what it is doing
    const climb = phase === 'rest' || phase === 'leave';
    stop(); setPhase('work');
    stage.classList.toggle('climb', climb);
    seen = state()?.result?.ts ?? null;
    show(id);
  }
  function finish() {
    endT = 0;
    const r = state()?.result, failed = !!r && !r.ok && r.ts !== seen;
    clearTimeout(rotateT); clearTimeout(holdT); holdT = 0;
    setPhase('cheer');
    stage.classList.remove('climb');
    show(failed ? 'fail' : 'cheer');
    phaseT = setTimeout(() => {
      setPhase('leave');
      phaseT = setTimeout(rest, reduced.matches ? 0 : LEAVE);
    }, failed ? FAIL : CHEER);
  }
  function sync() {
    tab.classList.toggle('rw-small', tab.clientWidth > 0 && (tab.clientWidth < 300 || innerHeight < 650));
    root.classList.toggle('rw-paused', document.hidden);
    if (root.hidden) { if (phase !== 'rest') rest(); slug = null; return; }
    const w = window.CladLive?.work, here = window.CLAD?.S?.project?.slug;
    if (slug && slug !== here && phase !== 'rest') rest();   // another project: nothing to cheer about
    slug = here;
    if (forced) return;
    const want = w && w.slug === here ? w : null;
    if (!want) {
      clearTimeout(holdT); holdT = 0;
      if (phase === 'work' && !endT) endT = setTimeout(finish, Math.max(FLAP, since + HOLD - Date.now()));
      return;
    }
    clearTimeout(endT); endT = 0;
    const id = want.building ? STAGE[want.stage] || 'weld' : null;
    if (phase !== 'work') return enter(id || pick(ROTATE.filter(x => x !== lastWork)));
    if (id ? id === scene : ROTATE.includes(scene)) { clearTimeout(holdT); holdT = 0; return; }
    const left = since + HOLD - Date.now();                  // every scene gets its time; stages that are over by then are skipped
    if (left > 0) { holdT ||= setTimeout(() => { holdT = 0; sync(); }, left); return; }
    stage.classList.remove('climb');
    show(id || pick(ROTATE.filter(x => x !== lastWork)));
  }
  document.addEventListener('visibilitychange', sync);
  addEventListener('resize', sync);

  window.CladRobot = {                                       // for tests and for looking at one scene
    scenes: Object.keys(SCENES),
    scene(id) { forced = id || null; if (id) enter(id); else { rest(); sync(); } },
    get now() { return { phase: (phase === 'rest' && (root.dataset.sleep || root.dataset.dead)) || phase, scene }; },   // robotsleep.js, robotdead.js
  };
  return {
    sync,
    busy: () => phase !== 'rest',
    opened(on) { if (on && scene) job.textContent = saying = pick(SAYS[scene]); },
    says: () => (phase !== 'work' ? '' : window.CladLive?.work?.building ? ' Building.' : ' Working.'),
  };
}
