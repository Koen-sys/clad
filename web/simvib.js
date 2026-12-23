// Vibration studies (contract 20): everything vibration-specific of the simulation window. sim.js calls the hooks returned by initVib().
import * as THREE from 'three';

export const VIB_BC = { mass: 0xeab308, unbalance: 0xec4899, torque: 0x14b8a6 };
const OUT_COL = 0x22d3ee, LINK_COL = 0x8b5cf6;
const SERIES = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'];   // dark categorical, fixed order
const PCT = 0.01;                                                                    // damping is typed in % of critical
const clone = o => JSON.parse(JSON.stringify(o));
const uid = p => p + Date.now().toString(36).slice(-7) + Math.floor(Math.random() * 36).toString(36);

export function initVib(X) {
  const { S, $, esc, fmt, icon } = X;
  const vc = () => S.cfg.vib;
  const isVib = () => S.cfg?.type === 'vibration';
  const um = v => v == null || !isFinite(v) ? '-' : v >= 1000 ? `${fmt(v / 1000)} mm` : `${fmt(v)} µm`;
  const hz = f => `${fmt(f, 4)} Hz`;
  const bodies = () => S.study.body_info || [];
  const bname = id => bodies().find(b => b.id === id)?.name || id;
  let rounds = null, chartHidden = new Set(), hiddenFor = '', cursor = null;

  // ---------------------------------------------------------------- study <-> cfg
  function cfgFrom(st) {
    const v = clone(st.vib || {}), info = id => st.body_info?.find(x => x.id === id);
    const item = o => o && { ...o, face_ids: [...(o.face_ids_now || o.face_ids || [])], version_id: info(o.body)?.version_id ?? o.version_id, _edited: false };
    return { fmin: v.fmin ?? null, fmax: v.fmax ?? null, modes: v.modes ?? 20, damping: v.damping ?? null, base: v.base || null,
      speeds: v.speeds || [], outputs: (v.outputs || []).map(item), relative: v.relative || [], joints: v.joints || {},
      links: (v.links || []).map(l => ({ ...l, a: item(l.a), b: item(l.b) })) };
  }
  function payload() {
    const v = vc();
    if (!isVib() && !v.outputs.length && !v.links.length) return null;
    const face = o => o && { body: o.body, ...(o._edited ? { face_ids: o.face_ids, version_id: o.version_id } : {}) };
    const keys = ['trans', 'rot', 'drive', 'drive_rot'];
    return { fmin: v.fmin, fmax: v.fmax, modes: v.modes, damping: v.damping, base: v.base, speeds: v.speeds, relative: v.relative,
      joints: Object.fromEntries(Object.entries(v.joints).filter(([, j]) => keys.some(k => j[k] != null))),
      outputs: v.outputs.map(o => ({ id: o.id, name: o.name, ...face(o) })),
      links: v.links.map(l => ({ id: l.id, name: l.name, spring: l.spring ?? null, a: face(l.a), b: face(l.b), axis: l.axis ?? null,
        axial: l.axial ?? null, lateral: l.lateral ?? null, tilt: l.tilt ?? null, damping: l.damping ?? null, basis: l.basis || '' })) };
  }
  function dropBodies(keep) {                       // bodies removed from the study: their points and links go with them
    const v = vc(), outs = v.outputs.filter(o => keep.has(o.body)), ids = new Set(outs.map(o => o.id));
    v.outputs = outs; v.relative = v.relative.filter(r => ids.has(r.a) && ids.has(r.b));
    v.links = v.links.filter(l => [l.a, l.b].every(s => !s || keep.has(s.body)));
  }

  // ---------------------------------------------------------------- active face set ("out:<id>" | "link:<id>:a|b")
  function faceSet(key = S.active) {
    const [kind, id, side] = String(key || '').split(':');
    if (kind === 'out') return vc().outputs.find(o => o.id === id) || null;
    if (kind === 'link') return vc().links.find(l => l.id === id)?.[side] || null;
    return null;
  }
  function pickFace(bi, fid) {
    const o = faceSet(); if (!o) return;
    const info = S.bodies[bi].info;
    if (o.body !== info.id) { o.body = info.id; o.face_ids = []; }
    o.face_ids = o.face_ids.includes(fid) ? o.face_ids.filter(x => x !== fid) : [...o.face_ids, fid].sort((a, b) => a - b);
    o.version_id = info.version_id; o.status = 'exact'; o._edited = true;
    X.touch(); renderSetup(); X.paintSetup();
  }
  const allSets = () => !isVib() ? [] : [
    ...vc().outputs.map(o => ({ o, key: `out:${o.id}`, col: OUT_COL })),
    ...vc().links.flatMap(l => ['a', 'b'].filter(s => l[s]).map(s => ({ o: l[s], key: `link:${l.id}:${s}`, col: LINK_COL })))];
  function paint(bodyIdx, base, fill) {
    for (const { o, key, col } of allSets()) {
      if (X.bodyIndexOf(o.body) !== bodyIdx) continue;
      const c = new THREE.Color(o.status === 'weak' ? 0xd97706 : col);
      if (key !== S.active) c.lerp(base, 0.25);
      for (const f of o.face_ids) fill(f, c);
    }
  }
  // markers: added mass = cube, unbalance / torque = ring around the axis, watched point = ball
  function marker(geo, col, pos, quat) {
    const m = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: col, depthTest: false }));
    m.position.copy(pos); if (quat) m.quaternion.copy(quat); m.renderOrder = 10; return m;
  }
  const faceWorld = (b, fid) => { const f = b.data.faces[fid]; return f ? new THREE.Vector3(...f.center).applyMatrix4(b.group.matrix) : null; };
  function bcGlyph(bc, b, add, size) {
    if (bc.kind === 'mass' && bc.cog) return add(marker(new THREE.BoxGeometry(size * 2.2, size * 2.2, size * 2.2), VIB_BC.mass, new THREE.Vector3(...bc.cog)));
    const rot = new THREE.Matrix3().setFromMatrix4(b.group.matrix);
    for (const fid of bc.face_ids) {
      const c = faceWorld(b, fid); if (!c) continue;
      if (bc.kind === 'mass') { add(marker(new THREE.BoxGeometry(size * 1.8, size * 1.8, size * 1.8), VIB_BC.mass, c)); continue; }
      const f = b.data.faces[fid], a = bc.axis ? new THREE.Vector3(...bc.axis) : new THREE.Vector3(...(f.axis?.dir || f.normal || [0, 0, 1])).applyMatrix3(rot);
      const q = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), a.normalize());
      add(marker(new THREE.TorusGeometry(size * 3, size * 0.5, 8, 32, Math.PI * 1.6), VIB_BC[bc.kind], c, q));
    }
  }
  function glyphs(add, size) {
    if (!isVib()) return;
    for (const o of vc().outputs) {
      const b = S.bodies[X.bodyIndexOf(o.body)]; if (!b) continue;
      for (const f of o.face_ids.slice(0, 1)) { const c = faceWorld(b, f); if (c) add(marker(new THREE.SphereGeometry(size * 1.1, 16, 10), OUT_COL, c)); }
    }
  }

  // ---------------------------------------------------------------- boundary condition cards
  const num = (attr, val, ph = '', extra = '') => `<input ${attr} type="number" step="any" value="${val ?? ''}" placeholder="${esc(ph)}" ${extra}>`;
  const row = (label, tip, html) => `<span title="${esc(tip)}">${label}</span>${html}`;
  const opts = (list, cur) => list.map(([v, t, dis]) => `<option value="${esc(v)}" ${String(v) === String(cur) ? 'selected' : ''} ${dis ? 'disabled' : ''}>${esc(t)}</option>`).join('');
  const BASIS = 'Where does this value come from? (datasheet, measured, estimate)';
  const basisRow = (attr, val) => row('Source', BASIS, `<input ${attr} value="${esc(val || '')}" placeholder="datasheet, measured, estimate" maxlength="80" list="basislist" aria-label="${BASIS}">`);
  const axisOf = a => !a ? 'auto' : ['x', 'y', 'z'].find((_, i) => Math.abs(Math.abs(a[i]) - 1) < 1e-6) || 'vec';
  const phaseRow = bc => row('Phase (deg)', 'When in the cycle this load peaks, compared to the other loads. Leave 0 with a single load.', num('data-f="phase"', bc.phase ?? 0));
  function bcBody(bc) {
    const k = bc.kind;
    if (k === 'force' && isVib()) return row('Amplitude (N)', 'The force swings between plus and minus this value, once per turn (or per order).', num('data-f="magnitude"', bc.magnitude ?? 10, '', 'min="0"')) + phaseRow(bc);
    if (k === 'mass') return row('Mass (kg)', 'A heavy part that is not modelled, such as a motor or spindle.', num('data-f="magnitude"', bc.magnitude, '', 'min="0"'))
      + row('Weight sits', 'Where the centre of gravity of this mass is', `<select data-f="cogmode">${opts([['auto', 'automatic: on the faces'], ['point', 'at a point']], bc.cog ? 'point' : 'auto')}</select>`)
      + (bc.cog ? row('x y z (mm)', 'Centre of gravity in assembly coordinates', `<span class="row xyz">${[0, 1, 2].map(i => num(`data-f="cog${i}" aria-label="${'xyz'[i]}"`, bc.cog[i])).join('')}</span>`) : '');
    if (k === 'unbalance' || k === 'torque') {
      const cur = axisOf(bc.axis);
      return (k === 'unbalance' ? row('Unbalance (g mm)', 'Off-centre mass times its distance from the axis. Example: 1 g at 20 mm = 20 g mm. A balanced spindle has about 1 to 5.', num('data-f="magnitude"', bc.magnitude, '', 'min="0"'))
          : row('Torque (N mm)', 'The torque swings between plus and minus this value.', num('data-f="magnitude"', bc.magnitude, '', 'min="0"')))
        + row('Axis', 'The rotation axis. Automatic takes the axis of a hole or cylinder among the picked faces.', `<select data-f="axis">${opts([['auto', 'automatic: hole axis'], ['x', 'X'], ['y', 'Y'], ['z', 'Z'], ...(cur === 'vec' ? [['vec', bc.axis.map(x => fmt(x, 2)).join(', ')]] : [])], cur)}</select>`)
        + phaseRow(bc);
    }
    if (k === 'fixed' && isVib()) {
      const s = bc.stiffness;
      return row('Support', 'Rigid holds the faces still. Flexible acts like rubber feet or a springy table.', `<select data-f="soft">${opts([['rigid', 'rigid'], ['flex', 'flexible (springy)']], s ? 'flex' : 'rigid')}</select>`)
        + (s ? row('Stiffness (N/mm)', 'Total over all picked faces: force needed to move the support by 1 mm', Array.isArray(s) ? `<span class="row xyz">${s.map((x, i) => num(`data-f="stiff${i}" aria-label="${'xyz'[i]}"`, x)).join('')}</span>` : num('data-f="stiffness"', s, '', 'min="0"'))
          + row('Damping (%)', 'How fast this support swallows vibration. Automatic: 3% (estimate).', num('data-f="damp"', bc.damping != null ? +(bc.damping / PCT).toFixed(3) : null, 'automatic: 3'))
          + basisRow('data-f="basis"', bc.basis) : '');
    }
    return null;
  }
  function bcInput(bc, f, e) {                        // -> true when handled here
    const t = e.target, v = parseFloat(t.value);
    const done = redraw => { X.touch(); if (redraw) { X.renderTree(); X.paintSetup(); } else X.rebuildGlyphs(); return true; };
    if (f === 'phase') { bc.phase = isFinite(v) ? v : 0; return done(); }
    if (f === 'cogmode') {
      const b = S.bodies[X.bodyIndexOf(bc.body)], c = b && bc.face_ids.length ? faceWorld(b, bc.face_ids[0]) : null;
      bc.cog = t.value === 'point' ? (c ? c.toArray().map(x => +x.toFixed(2)) : [0, 0, 0]) : null; return done(true);
    }
    if (f.startsWith('cog')) { if (isFinite(v)) bc.cog[+f[3]] = v; return done(); }
    if (f === 'axis') { if (t.value !== 'vec') bc.axis = t.value === 'auto' ? null : [+(t.value === 'x'), +(t.value === 'y'), +(t.value === 'z')]; return done(); }
    if (f === 'soft') { bc.stiffness = t.value === 'flex' ? 500 : null; return done(true); }
    if (f === 'stiffness') { if (v > 0) { bc.stiffness = v; done(); } return true; }
    if (f.startsWith('stiff')) { if (v > 0) { bc.stiffness[+f[5]] = v; done(); } return true; }
    if (f === 'damp') { bc.damping = isFinite(v) && v >= 0 ? v * PCT : null; return done(); }
    if (f === 'basis') { bc.basis = t.value; return done(); }
    return false;
  }
  const newBc = (bc, kind) => { bc.magnitude = kind === 'mass' ? 0.1 : kind === 'unbalance' ? 5 : 100; if (kind === 'mass') bc.cog = null; else bc.axis = null; };

  // ---------------------------------------------------------------- setup panel
  const badge = o => o.status === 'weak' ? '<span class="badge weak" title="The geometry changed: pick the faces again">changed</span>'
    : o.status === 'lost' ? '<span class="badge lost" title="The picked faces no longer exist">gone</span>'
      : o.status === 'moved' ? '<span class="badge moved" title="Followed the rebuilt geometry">moved</span>' : '';
  const nfaces = o => o.face_ids.length ? `${o.face_ids.length} face${o.face_ids.length > 1 ? 's' : ''}` : '<span class="bad">no faces</span>';
  const bodySel = (k, cur) => `<select data-k="${k}">${opts(bodies().map(b => [b.id, b.name]), cur)}</select>`;
  const stale = o => o.status === 'weak' || o.status === 'lost' ? '<div class="full warn">Its geometry changed since you picked it. Click the faces again.</div>' : '';
  const delBtn = (what, title = 'Remove') => `<button class="x" data-del="${what}" title="${title}" aria-label="${title}">${icon('x')}</button>`;
  const head = (col, name, meta, extra, open) => `<div class="hd" ${open ? `data-open="${open}" tabindex="0" role="button"` : ''}><i class="sw" style="background:#${col.toString(16).padStart(6, '0')}"></i><span class="nm" title="${esc(name)}">${esc(name)}</span>${meta}${extra}</div>`;

  function speedsHtml() {
    const v = vc();
    return `<div class="row"><h3 class="grow" title="The speeds the motor or spindle runs at. The results say how strongly it shakes there.">Running speeds</h3><button data-add="speed">+ Speed</button></div>
      <div class="blist">${v.speeds.map((s, i) => {
        const same = s.max_rpm === s.min_rpm, f = same ? hz(s.min_rpm / 60) : `${fmt(s.min_rpm / 60, 4)} to ${hz(s.max_rpm / 60)}`;
        return `<div class="bitem"><div class="hd"><input class="nm" data-k="speeds.${i}.name" value="${esc(s.name)}" maxlength="40" aria-label="Speed name">${delBtn('speed:' + i)}</div>
          <div class="bd">${row('From (rpm)', 'Turns per minute', num(`data-k="speeds.${i}.min_rpm"`, s.min_rpm, '', 'min="1" aria-label="From rpm"'))}
          ${row('To (rpm)', 'For a variable speed: the highest value. Empty = one fixed speed.', num(`data-k="speeds.${i}.max_rpm"`, same ? null : s.max_rpm, 'same', 'min="1" aria-label="To rpm"'))}
          ${row('Orders', 'How often per turn the load occurs: 1 = once (unbalance); a 2-flute cutter: 1, 2', `<input data-k="speeds.${i}.orders" value="${s.orders.join(', ')}" aria-label="Orders">`)}
          <span class="full mute">= ${f}</span></div></div>`;
      }).join('') || '<div class="mute mini">None: the results then show the response over all frequencies, without a value at running speed.</div>'}</div>`;
  }
  function watchHtml() {
    const v = vc(), name = o => v.outputs.find(x => x.id === o)?.name || o;
    const outs = v.outputs.map((o, i) => {
      const key = `out:${o.id}`, on = S.active === key;
      return `<div class="bitem ${on ? 'on' : ''}">${head(OUT_COL, o.name, `<span class="mute mini">${nfaces(o)}</span>`, badge(o) + delBtn('out:' + i), key)}
        ${on ? `<div class="bd"><span>Name</span><input data-k="outputs.${i}.name" value="${esc(o.name)}" maxlength="40">${bodies().length > 1 ? '<span>Body</span>' + bodySel(`outputs.${i}.body`, o.body) : ''}${stale(o)}<span class="full mute">Click faces to choose where to measure the motion.</span></div>` : ''}</div>`;
    }).join('');
    const rel = v.relative.map((r, i) => `<div class="bitem"><div class="hd"><input class="nm" data-k="relative.${i}.name" value="${esc(r.name)}" maxlength="40" aria-label="Pair name">${delBtn('rel:' + i)}</div>
      <div class="bd">${['a', 'b'].map(s => `<span>${s === 'a' ? 'Between' : 'and'}</span><select data-k="relative.${i}.${s}" title="${esc(name(r[s]))}">${opts(v.outputs.map(o => [o.id, o.name]), r[s])}</select>`).join('')}</div></div>`).join('');
    return `<div class="row"><h3 class="grow" title="Where you want to know how much it moves, for example the tool and the bed">Points to watch</h3><button data-add="out">+ Point</button></div>
      <div class="blist">${outs || '<div class="mute mini">Add at least one point, such as the tool tip.</div>'}</div>
      <div class="row" style="margin-top:8px"><span class="mini mute" style="flex:1" title="How much two points move against each other. For a machine: tool against bed.">Relative pairs</span><button data-add="rel" ${v.outputs.length < 2 ? 'disabled title="Needs two points"' : 'title="Motion of one point against another"'}>+ Pair</button></div>
      <div class="blist">${rel}</div>`;
  }
  const mates = () => (S.study.mates || []).filter(m => m.type !== 'fastened');
  const treatment = id => S.cfg.mates[id] || (vc().joints[id] ? 'spring' : 'locked');
  const STIFF = [['trans', 'Holding (N/mm)', 'Stiffness across the directions the joint holds (bearing or rail play under force)'],
    ['rot', 'Holding, turn (N mm/rad)', 'Stiffness against tipping in the directions the joint holds'],
    ['drive', 'Drive (N/mm)', 'Stiffness in the sliding direction: belt or lead screw'], ['drive_rot', 'Drive, turn (N mm/rad)', 'Stiffness in the turning direction: motor, belt or brake']];
  function mateHtml(m) {
    const t = treatment(m.id), j = vc().joints[m.id] || {}, free = String(m.free || '');
    const has = k => k === 'trans' || k === 'rot' || (k === 'drive' ? /slider|cylindrical|planar/.test(m.type) : /revolute|cylindrical|planar|ball/.test(m.type));
    return `<div class="bitem"><div class="hd"><span class="nm" title="Mate ${m.id}: ${esc(m.name || m.type)}, free to ${esc(free)}">${esc(m.name || `${m.type} ${m.id}`)}</span><span class="mute mini">${esc(m.type)}</span></div>
      <div class="bd">${row('Behaves', 'Locked: held stiff, as by a belt or screw (optimistic). Free: moves without resistance. Spring: give a stiffness, the most realistic.', `<select data-mate="${m.id}">${opts([['locked', 'locked (automatic)'], ['spring', 'spring (stiffness)'], ['free', 'free to move'], ['at_limit', 'at its limit', !m.has_limits]], t)}</select>`)}
      ${t === 'spring' ? STIFF.filter(s => has(s[0])).map(([k, label, tip]) => row(label, tip, num(`data-k="joints.${m.id}.${k}"`, j[k], k.startsWith('drive') ? 'none: moves freely' : 'rigid', 'min="0"'))).join('')
        + row('Damping (%)', 'Automatic: 3% (estimate)', num(`data-k="joints.${m.id}.damping" data-s="${PCT}"`, j.damping != null ? +(j.damping / PCT).toFixed(3) : null, 'automatic: 3'))
        + basisRow(`data-k="joints.${m.id}.basis"`, j.basis) + '<span class="full mute">Give at least one stiffness.</span>' : ''}</div></div>`;
  }
  function linkHtml(l, i) {
    const open = String(S.active || '').startsWith(`link:${l.id}:`), springs = S.assembly.filter(a => a.flex && (a.flex.mode === 'between' || a.flex.between));
    const side = s => {
      const o = l[s], key = `link:${l.id}:${s}`, S_ = s.toUpperCase();
      if (!o) return `<span>Side ${S_}</span><span class="row"><span class="mute" style="flex:1">automatic: spring seat</span><button data-side="${i}.${s}">Pick</button></span>`;
      return `<span title="One end of the connection">Side ${S_}</span>${bodySel(`links.${i}.${s}.body`, o.body)}<span></span><span class="row"><button class="${S.active === key ? 'on' : ''}" style="flex:1" data-pick="${key}" aria-pressed="${S.active === key}" title="Then click faces in the 3D view">Pick faces</button><span class="mini">${nfaces(o)}</span>${badge(o)}</span>${stale(o)}`;
    };
    const given = v => v != null ? v : null;
    return `<div class="bitem ${open ? 'on' : ''}">${head(LINK_COL, l.name, `<span class="mute mini">${l.axial != null ? fmt(l.axial) + ' N/mm' : l.spring != null ? 'spring rate' : '<span class="bad">no stiffness</span>'}</span>`, delBtn('link:' + i), `link:${l.id}:a`)}
      ${open ? `<div class="bd"><span>Name</span><input data-k="links.${i}.name" value="${esc(l.name)}" maxlength="40">
      ${springs.length || l.spring != null ? row('Spring part', 'Take seats and stiffness from a spring of the assembly', `<select data-k="links.${i}.spring">${opts([['', 'none'], ...springs.map(a => [a.id, a.name])], l.spring ?? '')}</select>`) : ''}
      ${side('a')}${side('b')}
      ${row('Along (N/mm)', 'Stiffness in the line from side A to side B: force to stretch it by 1 mm', num(`data-k="links.${i}.axial"`, given(l.axial), l.spring != null ? 'automatic: spring rate' : 'required', 'min="0"'))}
      ${row('Sideways (N/mm)', 'Stiffness across that line. 0 = none.', num(`data-k="links.${i}.lateral"`, given(l.lateral), 'automatic: same as along', 'min="0"'))}
      ${row('Tilt (N mm/rad)', 'Stiffness against tipping one side relative to the other', num(`data-k="links.${i}.tilt"`, given(l.tilt), 'none', 'min="0"'))}
      ${row('Damping (%)', 'Automatic: 3% (estimate)', num(`data-k="links.${i}.damping" data-s="${PCT}"`, l.damping != null ? +(l.damping / PCT).toFixed(3) : null, 'automatic: 3'))}
      ${basisRow(`data-k="links.${i}.basis"`, l.basis)}</div>` : ''}</div>`;
  }
  function sourcesHtml() {
    const list = S.study?.stiffness_sources || []; if (!list.length) return '';
    return `<h4 title="An improvement only counts if it also helps when the guesses are wrong">Known or guessed?</h4>${list.map(x =>
      `<div class="note ${x.state}" title="${esc(x.names.join(', '))}${x.said ? `: “${esc(x.said)}”` : ''}">${x.state === 'guess' ? icon('alert') : icon('check')}<span>${esc(x.value)}: ${x.state === 'known' ? 'known, ' : ''}${esc(x.source)}</span></div>`).join('')}`;
  }
  const renderSources = () => { const el = $('#srcs'); if (el) el.innerHTML = sourcesHtml(); };       // after a save, also while a field has the focus
  function connHtml() {
    const v = vc();
    return `<div class="row"><h3 class="grow" title="How parts are connected where they are not simply glued together">Joints and links</h3><button data-add="link" ${bodies().length < 2 ? 'disabled title="Needs two bodies"' : 'title="A springy connection between faces of two bodies: screws, belt, rubber, coupling"'}>+ Link</button></div>
      <div class="blist">${mates().map(mateHtml).join('')}${v.links.map(linkHtml).join('')}</div>
      ${!mates().length && !v.links.length ? '<div class="mute mini">Touching faces are joined rigidly. Add a link for a belt, rubber or screw connection.</div>' : ''}
      <div id="srcs" class="srcs">${sourcesHtml()}</div>
      <datalist id="basislist"><option value="datasheet"><option value="measured"><option value="estimate"></datalist>`;
  }
  function dampHtml() {
    const v = vc(), r = S.study.vib?.range || [], used = S.R?.vib && S.R.summary.damping;
    const auto = `automatic: about ${[...new Set(S.cfg.bodies.map(b => /AL6061|S235|SS304/.test(b.material?.key) ? '0.3' : '2'))].join(' and ')}% per material`;
    return `<h3>Damping and range</h3><div class="fld">
      ${row('Damping (%)', 'How fast vibration dies out. Higher = lower peaks. Automatic estimates it per material and joint; one value here applies to everything.', num(`data-k="damping" data-s="${PCT}"`, v.damping != null ? +(v.damping / PCT).toFixed(3) : null, 'automatic', 'min="0" aria-label="Damping in percent"'))}
      ${row('From (Hz)', 'Lowest frequency in the response chart', num('data-k="fmin"', v.fmin, `automatic${v.fmin == null && r[0] != null ? ': ' + fmt(r[0], 3) : ''}`))}
      ${row('To (Hz)', 'Highest frequency in the response chart', num('data-k="fmax"', v.fmax, `automatic${v.fmax == null && r[1] != null ? ': ' + fmt(r[1], 3) : ''}`))}
      ${row('Modes', 'Number of natural vibration shapes computed (1 to 40). Raise it when the results warn about it.', num('data-k="modes"', v.modes, '', 'min="1" max="40" step="1"'))}</div>
      <div class="mute mini" style="margin-top:4px">${v.damping == null ? `${auto}, 3% for joints and links (estimates)${used ? `. Last results used ${fmt(used.min / PCT, 2)}${used.max > used.min ? ' to ' + fmt(used.max / PCT, 2) : ''}%` : ''}.` : 'This one value is used for every mode.'}</div>`;
  }
  function baseHtml() {
    const b = vc().base, ax = b ? (typeof b.axis === 'string' ? b.axis : axisOf(b.axis)) : 'z';
    return `<label class="row mini" style="margin-top:8px" title="The floor or table shakes and moves the fixtures"><input type="checkbox" data-k="baseon" ${b ? 'checked' : ''}> Shaking base (the fixtures move)</label>
      ${b ? `<div class="fld"><span>Direction</span><select data-k="base.axis">${opts([['x', 'X'], ['y', 'Y'], ['z', 'Z'], ...(['x', 'y', 'z'].includes(ax) ? [] : [[ax, String(b.axis)]])], ax)}</select>
      ${row('Strength', 'How hard the base shakes', `<span class="row xyz">${num('data-k="base.value" aria-label="Base shaking strength"', b.value, '', 'min="0"')}<select data-k="base.unit" aria-label="Unit">${opts([['g', 'g'], ['mm/s2', 'mm/s²'], ['um', 'µm']], b.unit)}</select></span>`)}</div>` : ''}`;
  }
  function renderSetup() {
    const vib = isVib();
    for (const id of ['s-mass', 's-speeds', 's-watch', 's-conn', 's-vdamp', 'basebox']) $('#' + id).hidden = !vib;
    for (const id of ['addunb', 'addtorque']) $('#' + id).hidden = !vib;
    $('#addpress').hidden = vib; $('#gravbox').hidden = vib;
    if (!vib) return;
    const focus = document.activeElement?.closest?.('#stree') ? document.activeElement.dataset.open : null;
    $('#basebox').innerHTML = baseHtml(); $('#s-speeds').innerHTML = speedsHtml(); $('#s-watch').innerHTML = watchHtml();
    $('#s-conn').innerHTML = connHtml(); $('#s-vdamp').innerHTML = dampHtml();
    if (focus) $(`#stree [data-open="${focus}"]`)?.focus();
  }
  const redraw = () => { X.touch(); renderSetup(); X.paintSetup(); X.setHint(); };
  function activate(key) {
    S.active = S.active === key ? null : key; if (S.mode !== 'setup') X.setMode('setup');
    X.renderTree(); X.paintSetup(); X.setHint();
  }
  function add(kind) {
    const v = vc(), b0 = bodies()[0], face = i => { const b = bodies()[i] || b0; return { body: b.id, face_ids: [], version_id: b.version_id, status: 'empty', _edited: true }; };
    if (kind === 'speed') v.speeds.push({ name: `speed ${v.speeds.length + 1}`, min_rpm: 6000, max_rpm: 6000, orders: [1] });
    if (kind === 'out') { const o = { id: uid('o'), name: `point ${v.outputs.length + 1}`, ...face(0) }; v.outputs.push(o); S.active = `out:${o.id}`; if (S.mode !== 'setup') X.setMode('setup'); }
    if (kind === 'rel') { const [a, b] = v.outputs; v.relative.push({ name: `${a.name} vs ${b.name}`.slice(0, 40), a: a.id, b: b.id }); }
    if (kind === 'link') { const l = { id: uid('l'), name: `connection ${v.links.length + 1}`, a: face(0), b: face(1), spring: null, basis: '' }; v.links.push(l); S.active = `link:${l.id}:a`; if (S.mode !== 'setup') X.setMode('setup'); }
    redraw();
  }
  function remove(what) {
    const [kind, i] = what.split(':'), v = vc();
    if (kind === 'speed') v.speeds.splice(+i, 1);
    if (kind === 'rel') v.relative.splice(+i, 1);
    if (kind === 'out') { const [o] = v.outputs.splice(+i, 1); v.relative = v.relative.filter(r => r.a !== o.id && r.b !== o.id); }
    if (kind === 'link') v.links.splice(+i, 1);
    if (!faceSet() && /^(out|link):/.test(S.active || '')) S.active = null;
    redraw();
  }
  function change(e) {
    const t = e.target, v = vc();
    if (t.dataset.mate) {
      const id = t.dataset.mate; S.cfg.mates[id] = t.value; if (t.value !== 'spring') delete v.joints[id];
      return redraw();
    }
    const k = t.dataset.k; if (!k) return;
    const revert = msg => { if (msg) X.toast(msg, false); renderSetup(); };
    if (k === 'baseon') { v.base = t.checked ? { axis: 'z', value: 0.5, unit: 'g' } : null; return redraw(); }
    const path = k.split('.'), key = path.pop();
    let o = v; for (const p of path) o = o[p] ??= {};
    let val = t.type === 'number' ? (t.value === '' ? null : parseFloat(t.value) * (+t.dataset.s || 1)) : t.value;
    if (t.type === 'number' && val != null && !isFinite(val)) return revert();
    if (path[0] === 'speeds') {
      if (key === 'min_rpm') { if (!(val >= 1)) return revert(); if (o.max_rpm === o.min_rpm || o.max_rpm < val) o.max_rpm = val; }
      if (key === 'max_rpm') { if (val == null) val = o.min_rpm; else if (val < o.min_rpm) return revert('The highest speed cannot be below the lowest.'); }
      if (key === 'orders') { val = t.value.split(/[,; ]+/).map(Number).filter(x => x >= 0.1 && x <= 100).slice(0, 6); if (!val.length) val = [1]; }
    }
    if (path[0] === 'base' && key === 'value' && !(val > 0)) return revert();
    if (k === 'modes') { if (!(val >= 1 && val <= 40)) return revert('1 to 40 modes.'); val = Math.round(val); }
    if (k === 'damping' && val != null && !(val >= 1e-4 && val <= 0.5)) return revert('Damping between 0.01 and 50 %.');
    if ((k === 'fmin' || k === 'fmax') && val != null && !(val > 0)) return revert();
    if (path[0] === 'relative' && (key === 'a' || key === 'b') && val === o[key === 'a' ? 'b' : 'a']) return revert('A pair needs two different points.');
    if (path[0] === 'links' && key === 'spring') { val = val ? +val : null; o.spring = val; if (val != null) o.a = o.b = null; else for (const [i, s] of ['a', 'b'].entries()) o[s] ||= { body: (bodies()[i] || bodies()[0]).id, face_ids: [], version_id: (bodies()[i] || bodies()[0]).version_id, status: 'empty', _edited: true }; return redraw(); }
    if (key === 'body') { o.face_ids = []; o._edited = true; o.version_id = bodies().find(b => b.id === val)?.version_id; o.status = 'empty'; }
    o[key] = val;
    X.touch(); X.paintSetup();
    if (path[0] === 'links' && key === 'axial') t.closest('.bitem').querySelector('.hd .mini').innerHTML = val != null ? `${fmt(val)} N/mm` : '<span class="bad">no stiffness</span>';
    // redraw what shows the value; keep the panel (and the focus) alone while the user tabs through fields
    if (key === 'body' || path[0] === 'speeds' || k === 'damping') setTimeout(() => { if (!document.activeElement?.matches?.('#stree input')) renderSetup(); }, 0);
  }
  for (const id of ['s-speeds', 's-watch', 's-conn', 's-vdamp', 'basebox']) {
    const el = $('#' + id);
    el.addEventListener('change', change);
    el.addEventListener('click', e => {
      const a = e.target.closest('[data-add]'), d = e.target.closest('[data-del]'), p = e.target.closest('[data-pick]'), o = e.target.closest('[data-open]'), sd = e.target.closest('[data-side]');
      if (d) return remove(d.dataset.del);
      if (a) return add(a.dataset.add);
      if (p) return activate(p.dataset.pick);
      if (sd) { const [i, s] = sd.dataset.side.split('.'), b = bodies()[s === 'a' ? 0 : 1] || bodies()[0], l = vc().links[+i]; l[s] = { body: b.id, face_ids: [], version_id: b.version_id, status: 'empty', _edited: true }; S.active = `link:${l.id}:${s}`; return redraw(); }
      if (o) activate(o.dataset.open.startsWith('link:') && String(S.active).startsWith(o.dataset.open.slice(0, -1)) ? S.active : o.dataset.open);
    });
    el.addEventListener('keydown', e => { if ((e.key === 'Enter' || e.key === ' ') && e.target.matches('[data-open]')) { e.preventDefault(); e.target.click(); } });
  }

  // ---------------------------------------------------------------- results: stored shapes
  async function load(n, R) {
    const [curves, buf] = await Promise.all([X.api(`/api/sims/${S.sid}/runs/${n}/vib`),
      fetch(`/api/sims/${S.sid}/runs/${n}/vib.bin`).then(r => { if (!r.ok) throw new Error('vibration shapes are gone'); return r.arrayBuffer(); })]);
    const V = R.V, frames = curves.frames.map((f, i) => {
      const o = i * V * 7 * 4;
      return { ...f, re: new Float32Array(buf, o, V * 3), im: new Float32Array(buf, o + V * 12, V * 3), vm: new Float32Array(buf, o + V * 24, V) };
    });
    R.vib = { curves, frames, frame: 0 };
    const key = `${S.sid}:${curves.curves.map(c => c.id).join()}`;
    if (key !== hiddenFor) { hiddenFor = key; chartHidden = new Set(curves.curves.slice(SERIES.length).map(c => c.id)); }
    cursor = null;
    prepare(R);
  }
  function prepare(R) {                  // amplitude per vertex (µm) and the phase of the still picture
    const f = R.vib.frames[R.vib.frame]; if (!f) { R.um = new Float32Array(R.V); return; }
    if (!f.amp) {
      f.amp = new Float32Array(R.V); let top = 0, th = 0;
      for (let v = 0; v < R.V; v++) {
        let n2 = 0, sr = 0, si = 0;
        for (let k = v * 3; k < v * 3 + 3; k++) { const a = f.re[k], b = f.im[k]; n2 += a * a + b * b; sr += a * a - b * b; si += 2 * a * b; }
        const amp = Math.sqrt((n2 + Math.hypot(sr, si)) / 2) * 1000; f.amp[v] = amp;
        if (amp > top) { top = amp; th = -0.5 * Math.atan2(si, sr); }
      }
      f.top = top / 1000; f.still = th;
    }
    R.um = f.amp;
  }
  const frameOf = R => R.vib.frames[R.vib.frame];
  function write(R, p, off, factor, phase) {
    const f = frameOf(R), t = phase ?? f?.still ?? 0, c = Math.cos(t) * factor, s = Math.sin(t) * factor;
    for (let i = 0; i < R.V; i++) { const b = R.vb[i] * 3; for (let k = 0; k < 3; k++) { const j = i * 3 + k; p[j] = R.pos[j] + off[b + k] + (f ? c * f.re[j] - s * f.im[j] : 0); } }
  }
  const colours = (R, field) => {
    const f = frameOf(R), arr = field === 'vm' ? f?.vm || R.vm : R.um;
    let hi = 0; for (const x of arr) if (x > hi) hi = x;
    return { arr, lo: 0, hi, unit: field === 'vm' ? 'MPa' : 'µm' };
  };
  const autoScale = (R, diag) => 0.08 * diag / Math.max(frameOf(R)?.top || 0, 1e-9);
  function show(freq) {                  // the stored shape nearest to `freq`
    const R = S.R; if (!R?.vib?.frames.length) return;
    let best = 0;
    R.vib.frames.forEach((f, i) => { if (Math.abs(f.freq - freq) < Math.abs(R.vib.frames[best].freq - freq)) best = i; });
    R.vib.frame = best; prepare(R);
    const got = R.vib.frames[best].freq;
    if (Math.abs(got - freq) > 0.01 * freq) X.toast(`No shape is stored for ${hz(freq)}: showing ${hz(got)}.`, false);
    if (S.mode !== 'results') X.setMode('results'); else { X.applyResultView(); X.renderRight(); drawChart(); }
  }

  // ---------------------------------------------------------------- response chart (SVG)
  const box = $('#vchart');
  const colour = i => SERIES[i] || '#9c968f';
  let geo = null;
  function chartVisible() {
    const on = S.mode === 'results' && !!S.R?.vib;
    box.hidden = !on; $('#sim').classList.toggle('vib', isVib() || on);
    if (on) drawChart();
  }
  const niceStep = (span, n) => { const s = 10 ** Math.floor(Math.log10(span / n)), r = span / n / s; return s * (r > 5 ? 10 : r > 2 ? 5 : r > 1 ? 2 : 1); };
  const interp = (xs, ys, x) => {
    let lo = 0, hi = xs.length - 1; if (x <= xs[0]) return ys[0]; if (x >= xs[hi]) return ys[hi];
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (xs[m] <= x) lo = m; else hi = m; }
    return ys[lo] + (ys[hi] - ys[lo]) * (x - xs[lo]) / (xs[hi] - xs[lo] || 1);
  };
  function drawChart() {
    const R = S.R; if (box.hidden || !R?.vib) return;
    const C = R.vib.curves, f = C.freq, shown = C.curves.map((c, i) => ({ ...c, i })).filter(c => !chartHidden.has(c.id));
    if (!box.firstElementChild) {
      box.innerHTML = '<div id="vframes" role="group" aria-label="Shapes to show in the 3D view"></div><div id="vplot" tabindex="0" role="img"></div><div id="vlegend"></div><div id="vtip" hidden></div>';
      bindChart(); new ResizeObserver(() => drawChart()).observe(box.querySelector('#vplot'));
    }
    const fr = frameOf(R);
    $('#vframes').innerHTML = '<span class="mute mini">Show shape at</span>' + R.vib.frames.map((x, i) => `<button data-fr="${i}" class="${i === R.vib.frame ? 'on' : ''}" aria-pressed="${i === R.vib.frame}" title="${x.kind === 'speed' ? 'Running speed' : 'Resonance peak'}: largest motion ${um(x.max_disp_um)}, peak stress ${fmt(x.max_vm)} MPa">${esc(x.kind === 'speed' ? `${x.label} · ${hz(x.freq)}` : x.label)}</button>`).join('');
    $('#vlegend').innerHTML = C.curves.map((c, i) => `<button class="leg ${chartHidden.has(c.id) ? 'off' : ''}" data-curve="${esc(c.id)}" aria-pressed="${!chartHidden.has(c.id)}" title="${esc(c.name)}: show or hide the line"><i style="background:${colour(i)}"></i>${esc(c.name)}</button>`).join('');
    const plot = $('#vplot'), W = Math.max(plot.clientWidth, 200), H = Math.max(plot.clientHeight, 90), L = 52, Rg = 10, T = 16, B = 30;
    plot.setAttribute('aria-label', `Response chart: vibration amplitude against frequency, ${fmt(C.fmin)} to ${fmt(C.fmax)} Hz. Left and right arrows move the reading, Enter shows the nearest stored shape.`);
    let lo = Infinity, hi = 0;
    for (const c of shown) for (const y of c.amp_um) { if (y > hi) hi = y; if (y > 0 && y < lo) lo = y; }
    if (!hi) { lo = 0.1; hi = 10; }
    const e1 = Math.ceil(Math.log10(hi * 1.05)), e0 = Math.min(e1 - 1, Math.max(Math.floor(Math.log10(lo)), e1 - 8));
    const x = v => L + (v - C.fmin) / (C.fmax - C.fmin) * (W - L - Rg);
    const y = v => T + (e1 - Math.log10(Math.max(v, 10 ** e0))) / (e1 - e0) * (H - T - B);
    geo = { x, y, L, Rg, T, B, W, H, f, shown };
    const tick = e => e >= 3 ? `${10 ** (e - 3)} mm` : `${e < 0 ? (10 ** e).toFixed(-e) : 10 ** e} µm`;
    let s = '';
    for (let e = e0; e <= e1; e++) s += `<line class="grid" x1="${L}" x2="${W - Rg}" y1="${y(10 ** e)}" y2="${y(10 ** e)}"/><text x="${L - 6}" y="${y(10 ** e) + 4}" text-anchor="end">${tick(e)}</text>`;
    const step = niceStep(C.fmax - C.fmin, Math.max(3, (W - L) / 90));
    for (let v = Math.ceil(C.fmin / step) * step; v <= C.fmax + 1e-9; v += step) s += `<line class="grid" x1="${x(v)}" x2="${x(v)}" y1="${H - B}" y2="${H - B + 4}"/><text x="${x(v)}" y="${H - B + 15}" text-anchor="middle">${+v.toFixed(6)}</text>`;
    s += `<text x="${(L + W - Rg) / 2}" y="${H - 3}" text-anchor="middle">frequency (Hz)</text>`;
    let labelEnd = -Infinity;
    for (const b of [...C.speeds].sort((a, b) => a.fmin - b.fmin)) {
      const a = Math.max(b.fmin, C.fmin), z = Math.min(b.fmax, C.fmax); if (z < a) continue;
      const x0 = x(a), w = Math.max(x(z) - x0, 3), name = `${b.name}${b.order === 1 ? '' : ' x' + b.order}`;
      s += `<rect class="band" data-band="${b.fmin},${b.fmax}" x="${x0 - (w === 3 ? 1.5 : 0)}" y="${T}" width="${w}" height="${H - T - B}"><title>Running speed ${esc(name)}: ${fmt(b.fmin, 4)}${b.fmax > b.fmin ? ' to ' + fmt(b.fmax, 4) : ''} Hz. Click to show its shape.</title></rect>`;
      const tx = Math.min(x0, W - Rg - 70);
      if (tx > labelEnd) { const t = name.length > 18 ? name.slice(0, 17) + '…' : name; s += `<text class="bandlab" x="${tx}" y="${T - 5}">${esc(t)}</text>`; labelEnd = tx + t.length * 6.5 + 8; }
    }
    if (fr) s += `<line class="sel" x1="${x(fr.freq)}" x2="${x(fr.freq)}" y1="${T}" y2="${H - B}"/>`;
    for (const c of shown) s += `<path class="curve ${c.id === C.primary ? 'main' : ''}" stroke="${colour(c.i)}"${c.kind === 'relative' ? ' stroke-dasharray="7 4"' : ''} d="M${c.amp_um.map((a, i) => `${x(f[i]).toFixed(1)},${y(a).toFixed(1)}`).join('L')}"/>`;
    for (const p of C.peaks) {
      const c = shown.find(q => q.id === p.curve); if (!c || p.amp_um < 10 ** e0) continue;
      s += `<g class="peak" data-peak="${p.freq}"><circle class="hit" cx="${x(p.freq)}" cy="${y(p.amp_um)}" r="10"/><circle cx="${x(p.freq)}" cy="${y(p.amp_um)}" r="4" fill="${colour(c.i)}"/><title>Peak of ${esc(c.name)}: ${um(p.amp_um)} at ${hz(p.freq)} (mode ${p.mode})</title></g>`;
    }
    s += '<g id="vcross"></g>';
    plot.innerHTML = `<svg width="${W}" height="${H}">${s}</svg>`;
    if (cursor != null) read(cursor);
  }
  function read(freq) {
    if (!geo) return;
    const C = S.R.vib.curves, { x, y, T, B, H, W, f, shown } = geo;
    cursor = Math.min(C.fmax, Math.max(C.fmin, freq));
    const vals = shown.map(c => ({ c, v: interp(f, c.amp_um, cursor), tr: c.transmissibility && interp(f, c.transmissibility, cursor) })).sort((a, b) => b.v - a.v);
    const cross = box.querySelector('#vcross'); if (!cross) return;
    cross.innerHTML = `<line x1="${x(cursor)}" x2="${x(cursor)}" y1="${T}" y2="${H - B}"/>` + vals.map(o => `<circle cx="${x(cursor)}" cy="${y(o.v)}" r="3" fill="${colour(o.c.i)}"/>`).join('');
    const tip = $('#vtip');
    tip.hidden = false;
    tip.innerHTML = `<b>${hz(cursor)}</b> <span class="mute">${Math.round(cursor * 60)} rpm</span>` + vals.slice(0, 8).map(o => `<div><i style="background:${colour(o.c.i)}"></i><span>${esc(o.c.name)}</span><b>${um(o.v)}</b>${o.tr ? `<span class="mute">×${fmt(o.tr, 2)} base</span>` : ''}</div>`).join('');
    const plot = $('#vplot'), px = plot.offsetLeft + x(cursor);
    tip.style.left = `${px + 12 + tip.offsetWidth > W ? Math.max(0, px - tip.offsetWidth - 12) : px + 12}px`;
    tip.style.top = `${Math.max(0, plot.offsetTop + plot.offsetHeight - tip.offsetHeight - B)}px`;
  }
  function unread() { cursor = null; $('#vtip') && ($('#vtip').hidden = true); const c = box.querySelector('#vcross'); if (c) c.innerHTML = ''; }
  function bindChart() {
    const plot = $('#vplot');
    const fAt = e => { const r = plot.getBoundingClientRect(), C = S.R.vib.curves; return C.fmin + (e.clientX - r.left - geo.L) / (geo.W - geo.L - geo.Rg) * (C.fmax - C.fmin); };
    plot.onpointermove = e => read(fAt(e));
    plot.onpointerleave = unread;
    plot.onclick = e => {
      const p = e.target.closest('[data-peak]'), b = e.target.closest('[data-band]');
      if (p) return show(+p.dataset.peak);
      if (b) { const [lo, hi] = b.dataset.band.split(',').map(Number), fr = S.R.vib.frames.find(x => x.kind === 'speed' && x.freq >= lo - 0.01 && x.freq <= hi + 0.01); return show(fr ? fr.freq : fAt(e)); }
      show(fAt(e));
    };
    plot.onkeydown = e => {
      const C = S.R.vib.curves, at = cursor ?? frameOf(S.R)?.freq ?? C.fmin, step = (C.fmax - C.fmin) / 200;
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        const d = e.key === 'ArrowLeft' ? -1 : 1;
        const peaks = C.peaks.filter(p => !chartHidden.has(p.curve)).map(p => p.freq).sort((a, b) => a - b);
        read(e.shiftKey ? (d > 0 ? peaks.find(p => p > at * 1.001) : peaks.reverse().find(p => p < at * 0.999)) ?? at : at + d * step);
      } else if (e.key === 'Enter' && cursor != null) show(cursor);
      else if (e.key === 'Escape') unread(); else return;
      e.preventDefault(); e.stopPropagation();
    };
    plot.onblur = unread;
    box.addEventListener('click', e => {
      const fr = e.target.closest('[data-fr]'), c = e.target.closest('[data-curve]');
      if (fr) { show(S.R.vib.frames[+fr.dataset.fr].freq); $(`#vframes [data-fr="${fr.dataset.fr}"]`)?.focus(); }
      if (c) { const id = c.dataset.curve; chartHidden.has(id) ? chartHidden.delete(id) : chartHidden.add(id); drawChart(); $(`#vlegend [data-curve="${id}"]`)?.focus(); }
    });
  }

  // ---------------------------------------------------------------- results card
  function marginState(m) {
    if (!m || m.margin_pct == null) return { cls: '', ic: 'info', word: 'No resonance found', tip: 'The load does not excite any computed mode near this speed.' };
    const d = m.margin_pct, at = `Nearest resonance ${hz(m.mode_freq)} (mode ${m.mode}), ${fmt(d, 2)}% away from the running speed.`;
    if (d < 5) return { cls: 'bad', ic: 'alert', word: 'At resonance', tip: at };
    if (d < 20) return { cls: 'warn', ic: 'alert', word: `Close: ${fmt(d, 2)}% away`, tip: at };
    return { cls: 'ok', ic: 'check', word: `Fine: ${fmt(d, 2)}% away`, tip: at };
  }
  const chip = m => { const s = marginState(m); return `<span class="vstate ${s.cls}" title="${esc(s.tip + ' Below 20% counts as close.')}">${icon(s.ic)}${s.word}</span>`; };
  // predicted effects of small changes, the most useful first (the order both the card and its clicks use)
  const fxList = s => (s.effects?.items || []).filter(x => Math.abs(x.effect) >= 0.5)
    .sort((a, b) => (a.effect - b.effect) * (s.effects.metric === 'margin' ? -1 : 1)).slice(0, 6);
  function fxRow(s, x, i) {
    const margin = s.effects.metric === 'margin', good = margin ? x.effect > 0 : x.effect < 0;
    const what = x.change === 'stiffness' ? '20% stiffer' : x.change === 'mass' ? '10% heavier' : '10% more added mass';
    const gives = margin ? `${good ? 'further from' : 'closer to'} resonance` : `${good ? 'less' : 'more'} shaking`;
    const nm = x.kind === 'body' ? bname(x.id) : x.label;
    return `<button class="spot" data-spot="fx.${i}" title="Predicted for this change alone. Click to mark it in the 3D view"><b>${x.effect > 0 ? '+' : ''}${fmt(x.effect, 2)}${margin ? '' : '%'}</b><span class="nm" title="${esc(nm)}">${esc(nm)}</span><span class="mute">${what}: ${gives}</span><i style="width:${Math.max(2, Math.min(100, Math.abs(x.effect)))}%"></i></button>`;
  }
  // the judged value with the guessed stiffnesses lower and higher
  function guessed(s) {
    const g = s.effects?.guess; if (!g?.length) return '';
    const v = g.map(x => x.value), v0 = s.effects.value, lo = Math.min(...v), hi = Math.max(...v), pct = s.effects.metric === 'margin';
    const show = x => pct ? `${fmt(x, 3)}%` : um(x), top = g.reduce((a, b) => Math.abs(b.value - v0) > Math.abs(a.value - v0) ? b : a);
    const much = Math.max(hi - v0, v0 - lo) >= 0.05 * v0;
    return `<h4 title="Estimated from the computed modes">If the guessed stiffness is wrong</h4><div class="${much ? 'flag' : 'note'} vguess">${much ? icon('alert') : ''}<span>${esc(s.effects.output)}: ${show(v0)} becomes ${show(lo)} to ${show(hi)} with the guesses 40% lower or 60% higher.${much ? ` Most by ${esc(top.label)} ${top.factor < 1 ? 'lower' : 'higher'}.` : ''}</span></div>`;
  }
  function direction(s, main) {
    const v = main?.xyz_um;
    if (!v) return '';
    const [a, b] = [0, 1, 2].sort((i, j) => v[j] - v[i]);
    const along = v[a] > 1.5 * v[b] ? `mostly along ${'xyz'[a]}` : `along ${'xyz'[a]} and ${'xyz'[b]}`;
    const who = (s.weak_spots?.motion || []).map(x => `${bname(x.body)} along ${x.axis.replace('+', ' and ')}`).join(', ');
    return `<div class="note vdir">${esc(main.name)} moves ${along} (x ${um(v[0])}, y ${um(v[1])}, z ${um(v[2])}).${who ? ` In the strongest mode: ${esc(who)}.` : ''}</div>`;
  }
  function advice(s, main, spot, ws) {
    if (!s.effects) return `<h4 title="Where the deforming energy sits at resonance: making this stiffer raises the resonance most">Weak spots: stiffen</h4><div class="vlist">${ws.strain.map((x, i) => spot(x, i, 'strain')).join('')}</div>
      <h4 title="Where the moving mass sits at resonance: making this lighter raises the resonance most">Heavy movers: lighten</h4><div class="vlist">${ws.kinetic.map((x, i) => spot(x, i, 'kinetic')).join('')}</div>`;
    const list = fxList(s), note = s.regime_note ? s.regime_note.charAt(0).toUpperCase() + s.regime_note.slice(1) + '.' : '';
    return `<h4 title="Estimates from the computed modes, one small change at a time">What a small change would do</h4>
      ${note ? `<div class="note vregime">${esc(note.replace(/\bum\b/g, 'µm'))}</div>` : ''}${direction(s, main)}
      <div class="vlist">${list.length ? list.map((x, i) => fxRow(s, x, i)).join('') : '<div class="note">No single small change moves it by more than 0.5%.</div>'}</div>`;
  }
  function card(R, extra) {
    const s = R.summary, res = s.results, main = res.find(r => r.id === s.primary) || res[0];
    const sfv = s.stress.safety_factor_speed ?? s.safety_factor_speed, sf = sfv ?? s.safety_factor;
    const cls = sf == null ? '' : sf >= 2 ? 'ok' : sf >= 1 ? 'warn' : 'bad';
    const w = s.worst, m = w && s.margins.find(x => x.speed === w.speed && x.order === w.order);
    const name = r => `${r.speed}${r.order === 1 ? '' : ' x' + r.order}`;
    const speeds = (main.speeds || []).map(r => {
      const mm = s.margins.find(x => x.speed === r.speed && x.order === r.order);
      return `<button class="vrow" data-show="${r.freq}" title="Show the shape at this speed. Velocity ${fmt(r.velocity_mm_s)} mm/s RMS, acceleration ${fmt(r.accel_g)} g."><span class="nm">${esc(name(r))}</span><b>${um(r.amp_um)}</b><span class="mute">${fmt(r.rpm, 5)} rpm · ${hz(r.freq)}</span>${chip(mm)}</button>`;
    }).join('');
    const points = res.map(r => `<tr><td title="${esc(r.name)}${r.kind === 'relative' ? ' (one point against the other)' : ''}">${esc(r.name)}</td><td>${um(r.speeds.length ? Math.max(...r.speeds.map(x => x.amp_um)) : null)}</td>
      <td><button class="lnk" data-show="${r.peak.freq}" title="Highest peak in the range${r.peak.transmissibility ? `, ${fmt(r.peak.transmissibility, 3)} times the base motion` : ''}. Click to show its shape.">${um(r.peak.amp_um)} at ${hz(r.peak.freq)}</button></td></tr>`).join('');
    const spot = (x, i, list) => {
      const what = list === 'kinetic' ? x.label : x.label, pct = Math.round(x.share * 100);
      const nm = x.kind === undefined || x.kind === 'body' ? bname(x.body ?? x.id) : what;
      const sub = list === 'kinetic' ? (x.attached_share > 0.01 ? `${Math.round(x.attached_share * 100)}% from the added mass` : '')
        : x.kind === 'body' ? (x.face != null ? `face ${x.face}, ${fmt(x.stress_mpa)} MPa` : '') : `${Array.isArray(x.k) ? x.k.join('/') : fmt(+x.k)} ${/rot/.test(x.what) ? 'N mm/rad' : 'N/mm'}${x.basis ? ', ' + x.basis : ''}`;
      return `<button class="spot" data-spot="${list}.${i}" title="Click to mark it in the 3D view"><b>${pct}%</b><span class="nm" title="${esc(what)}">${esc(nm)}</span><span class="mute">${esc(sub)}</span><i style="width:${Math.max(2, Math.min(100, pct))}%"></i></button>`;
    };
    const ws = s.weak_spots || { strain: [], kinetic: [] };
    const warns = flags(s.warnings);
    const headline = w ? `<div class="mini mute">${esc(main.name)} at running speed</div><div class="vbig">${um(w.amp_um)}</div>
        <div class="mini">${esc(name(w))}, ${fmt(w.rpm, 5)} rpm</div>${chip(m)}`
      : `<div class="mini mute">${esc(main.name)}, highest peak (no running speed given)</div><div class="vbig">${um(main.peak.amp_um)}</div><div class="mini">at ${hz(main.peak.freq)} = ${Math.round(main.peak.freq * 60)} rpm</div>`;
    return `<h3>Results of run #${R.n}</h3>${headline}${warns ? `<div class="vwarn">${warns}</div>` : ''}
      ${speeds ? `<h4>Running speeds</h4><div class="vlist">${speeds}</div>` : ''}
      <h4>Watched points</h4><table class="btab vpts"><tr><th></th><th>At speed</th><th>Highest peak</th></tr>${points}</table>
      <h4>Stress</h4><div class="row sfrow"><div class="sf ${cls}" title="Safety factor = static strength / peak stress">${sf == null ? 'n/a' : fmt(sf, 3)}</div>
        <div class="note">safety factor ${sfv != null ? 'at running speed' : 'at the worst case computed'}${sfv != null && s.safety_factor != null && s.safety_factor !== sfv ? `; ${fmt(s.safety_factor, 3)} at the highest resonance` : ''}</div></div>
      <div class="kv">${w ? `<span>At worst speed</span><span>${fmt(s.stress.worst_speed.value)} MPa</span>` : ''}<span>At highest peak</span><span>${fmt(s.stress.peak.value)} MPa</span><span title="Includes added masses">Mass</span><span>${fmt(s.mass.total_kg)} kg</span></div>
      <div class="note">${esc(s.stress.note.charAt(0).toUpperCase() + s.stress.note.slice(1))}.</div>
      ${advice(s, main, spot, ws)}
      ${guessed(s)}
      <details class="est" open><summary>Estimated values (${s.estimates.length})</summary><ul>${s.estimates.map(t => `<li>${esc(t)}</li>`).join('')}</ul></details>
      ${extra}<div class="note">${esc(s.caveat)}</div>`;
  }
  function spotFaces(x, list) {                     // -> [{b, f}] to highlight
    const whole = id => { const b = X.bodyIndexOf(id), body = S.bodies[b]; return body ? body.data.faceRanges.map((_, f) => ({ b, f })) : []; };
    const of = (o, faces) => o ? (faces || []).map(f => ({ b: X.bodyIndexOf(o), f })) : [];
    if (list === 'kinetic') return whole(x.body);
    if (list === 'fx' && x.kind === 'body') return whole(x.id);
    if (x.kind === 'body') return x.face != null ? of(x.id, [x.face]) : whole(x.id);
    if (x.kind === 'link') { const l = (S.study.vib?.links || []).find(l => l.id === x.id); return l ? ['a', 'b'].flatMap(s => of(l[s]?.body, l[s]?.face_ids_now)) : []; }
    if (x.kind === 'support') { const bc = S.cfg.bcs.find(b => b.id === x.id); return bc ? of(bc.body, bc.face_ids) : []; }
    return (S.study.contacts || []).filter(c => c.mate?.ids?.includes(+x.id)).flatMap(c => [...of(c.a, [c.fa]), ...of(c.b, [c.fb])]);
  }
  function bindCard(el, R) {
    for (const b of el.querySelectorAll('[data-show]')) b.onclick = () => show(+b.dataset.show);
    for (const b of el.querySelectorAll('[data-spot]')) b.onclick = () => {
      const [list, i] = b.dataset.spot.split('.'), on = !b.classList.contains('on');
      for (const o of el.querySelectorAll('[data-spot]')) o.classList.remove('on');
      const faces = on ? spotFaces(list === 'fx' ? fxList(R.summary)[+i] : R.summary.weak_spots[list][+i], list) : [];
      if (on && !faces.length) return X.toast('This one has no faces in the current study to mark.', false);
      b.classList.toggle('on', on); X.hilite(faces);
    };
  }
  function problems() {
    const out = [...(S.study.checks || [])];
    const sides = vc().links.flatMap(l => ['a', 'b'].filter(s => l[s]).map(s => ({ ...l[s], name: `${l.name}, side ${s.toUpperCase()}` })));
    for (const x of [...S.cfg.bcs.filter(b => b.kind !== 'gravity'), ...vc().outputs, ...sides]) {
      if (out.some(t => t.includes(x.name))) continue;
      if (!x.face_ids.length) out.push(`${x.name}: pick its faces.`);
      else if (x.status === 'weak' || x.status === 'lost') out.push(`${x.name}: pick its faces again (the geometry changed).`);
    }
    return out;
  }
  const warnings = () => isVib() ? flags(S.study.warnings) : '';
  const brief = r => r.amp_um != null ? `<span title="Vibration at running speed">${um(r.amp_um)}</span>` : r.peak_um != null ? `<span title="Highest peak">peak ${um(r.peak_um)}</span>` : '';

  // ---------------------------------------------------------------- improvement rounds
  async function loadRounds() {
    const sid = S.sid;
    if (S.study?.improve === false) { rounds = null; return renderRounds(); }
    try { const d = await X.api(`/api/sims/${sid}/rounds`); rounds = d?.rounds ? d : null; } catch { rounds = null; }
    renderRounds();
  }
  const flags = list => [...new Set(list || [])].map(t => `<div class="flag">${icon('alert')}<span>${esc(t.charAt(0).toUpperCase() + t.slice(1))}</span></div>`).join('');
  const METRICS = { at_speed: ['Motion at running speed', '≤', 'µm'], peak: ['Highest peak', '≤', 'µm'], margin: ['Distance to resonance', '≥', '%'], stress: ['Peak stress', '≤', 'MPa'] };
  const LIMITS = [['mass_pct', 'Mass, at most +%', 10, 'How much heavier the design may become'], ['static_disp_pct', 'Static bending, at most +%', 10, 'How much more it may bend, under the loads of the static study and under a small push at the judged point (the worst of x, y and z). A round that could not be checked does not count.'],
    ['size_pct', 'Outer size, at most +%', 0, '0 = the outer size stays the same'], ['sf_min', 'Safety factor, at least', 2, 'Strength divided by the highest stress']];
  const limit = (g, k) => g?.limits?.[k] ?? LIMITS.find(l => l[0] === k)[2];
  let draft = null;                                 // the goal while it is being edited
  function parts() {
    const m = new Map(S.assembly.map(a => [a.part, { slug: a.part, name: a.part_name || a.part, bought: a.kind === 'library' || a.kind === 'imported' }]));
    if (!m.size && S.study.part) m.set(S.study.part.slug, { ...S.study.part, bought: false });
    return [...m.values()].sort((a, b) => a.name.localeCompare(b.name));
  }
  function goalView(g) {
    const edit = `<button data-goal="edit" title="Change what the improvement rounds aim for">${g ? 'Edit' : 'Set a goal'}</button>`;
    if (!g) return `<div class="row"><span class="mini mute" style="flex:1">No improvement goal yet.</span>${edit}</div>`;
    const [what, cmp, unit] = METRICS[g.metric] || [g.metric, '', ''], names = new Map(parts().map(p => [p.slug, p.name]));
    const list = (g.parts || []).map(p => names.get(p) || p);
    const size = limit(g, 'size_pct');
    return `<div class="goal"><div><b>${esc(what)}</b>${g.output ? ' of ' + esc(g.output) : ''}${g.target != null ? ` <b class="nowrap">${cmp} ${fmt(g.target)} ${unit}</b>` : ' (as good as possible)'}</div>
      <div class="kv"><span title="Every other part must stay as it is">May change</span><span>${list.length ? esc(list.join(', ')) : 'no parts named'}</span>
      <span>Limits</span><span>mass +${fmt(limit(g, 'mass_pct'))}% · bending +${fmt(limit(g, 'static_disp_pct'))}% · ${size ? `size +${fmt(size)}%` : 'same outer size'} · safety factor ≥ ${fmt(limit(g, 'sf_min'))}${g.static_study ? '' : ' · bending is checked with a small push at the judged point'}</span>
      ${rounds?.design_rounds ? `<span title="Changes of the design that were tried; the first baseline does not count">Design rounds</span><span>${rounds.design_rounds.used} of ${rounds.design_rounds.max} used</span>`
    : `<span>Rounds</span><span>${rounds?.rounds.length || 0} of ${g.max_rounds ?? 8}</span>`}
      ${(rounds?.user_ok || []).length ? `<span title="Your words that allowed more than the normal limits">You allowed</span><span class="okd">${rounds.user_ok.slice(-3).map(o => `“${esc(o.text)}”${o.what ? ` <span class="mute">(${esc(o.what)})</span>` : ''}`).join('<br>')}</span>` : ''}</div><div class="row" style="justify-content:flex-end">${edit}</div></div>`;
  }
  function goalForm() {
    const d = draft, names = [...vc().outputs.map(o => o.name), ...vc().relative.map(r => r.name)];
    return `<div class="bitem goalform"><div class="bd">
      ${row('Improve', 'What should get better', `<select data-g="metric">${opts(Object.entries(METRICS).map(([k, v]) => [k, v[0]]), d.metric)}</select>`)}
      ${row('Of', 'The watched point or pair to judge', `<select data-g="output">${opts([...(d.metric === 'margin' || d.metric === 'stress' ? [['', 'all']] : []), ...names.map(n => [n, n])], d.output || '')}</select>`)}
      ${row(`Target (${METRICS[d.metric][2]})`, 'Good enough when this is reached. Empty = as good as possible.', num('data-g="target"', d.target, 'none', 'min="0"'))}
      <span class="full" title="Only these may change. Bought parts (library, imported) stay as they are unless you tick them.">Parts that may change</span>
      <div class="full plist">${parts().map(p => `<label title="${esc(p.name)}"><input type="checkbox" data-gpart="${esc(p.slug)}" ${d.parts.includes(p.slug) ? 'checked' : ''}><span>${esc(p.name)}</span>${p.bought ? '<em class="mute">bought</em>' : ''}</label>`).join('')}</div>
      ${LIMITS.map(([k, label, , tip]) => row(label, tip, num(`data-g="${k}" aria-label="${label}"`, d.limits[k], '', 'min="0"'))).join('')}
      ${row('Rounds', 'How many changes may be tried', num('data-g="max_rounds"', d.max_rounds, '', 'min="1" step="1"'))}
      <span class="full row" style="justify-content:flex-end"><button data-goal="cancel">Cancel</button><button class="primary" data-goal="save">Save goal</button></span></div></div>`;
  }
  function startEdit() {
    const g = S.study.vib?.goal || {};
    draft = { metric: g.metric || (vc().speeds.length ? 'at_speed' : 'peak'), output: g.output ?? (vc().relative[0]?.name || vc().outputs[0]?.name || ''),
      target: g.target ?? null, parts: [...(g.parts || [])], max_rounds: g.max_rounds ?? 8, limits: Object.fromEntries(LIMITS.map(([k]) => [k, limit(g, k)])) };
    renderRounds();
  }
  async function saveGoal() {
    const d = draft, old = S.study.vib?.goal || {};
    if (!d.parts.length) return X.toast('Tick at least one part that may change.', false);
    if ((d.metric === 'at_speed' || d.metric === 'peak') && !d.output) return X.toast('Add a point to watch first.', false);
    if ((d.metric === 'at_speed' || d.metric === 'margin') && !vc().speeds.length) return X.toast('This goal needs a running speed.', false);
    const limits = { ...old.limits, ...d.limits }; delete limits.frozen;
    const goal = { ...old, metric: d.metric, output: d.output || null, target: d.target, parts: d.parts, limits, max_rounds: d.max_rounds };
    try { await X.saveGoal(goal); draft = null; renderRounds(); X.toast('Goal saved', false); } catch (e) { X.toast(e.message); }
  }
  const goalEl = $('#s-rounds');
  goalEl.addEventListener('click', e => {
    const b = e.target.closest('[data-goal]');
    if (b?.dataset.goal === 'edit') return startEdit();
    if (b?.dataset.goal === 'cancel') { draft = null; return renderRounds(); }
    if (b?.dataset.goal === 'save') return saveGoal();
    const t = e.target.closest('tbody[data-run]'); if (t?.dataset.run) X.openRun(+t.dataset.run);
  });
  goalEl.addEventListener('keydown', e => { if ((e.key === 'Enter' || e.key === ' ') && e.target.matches('tbody[data-run]')) { e.preventDefault(); e.target.click(); } });
  goalEl.addEventListener('change', e => {
    const t = e.target; if (!draft) return;
    if (t.dataset.gpart) { draft.parts = t.checked ? [...draft.parts, t.dataset.gpart] : draft.parts.filter(p => p !== t.dataset.gpart); return; }
    const k = t.dataset.g; if (!k) return;
    const v = t.value === '' ? null : parseFloat(t.value);
    if (k === 'metric') { draft.metric = t.value; if (!draft.output && (t.value === 'at_speed' || t.value === 'peak')) draft.output = vc().relative[0]?.name || vc().outputs[0]?.name || ''; return renderRounds(); }
    if (k === 'output') draft.output = t.value;
    else if (k === 'target') draft.target = v;
    else if (k === 'max_rounds') { if (v >= 1) draft.max_rounds = Math.round(v); else t.value = draft.max_rounds; }
    else if (v >= 0) draft.limits[k] = v; else t.value = draft.limits[k];
  });
  // what the guessed stiffnesses mean for a round: rejected for it, or how much of the gain is left when they are off
  function guessNote(r) {
    const g = r.guess; if (!g || g.ok === undefined) return '';
    const off = (label, f) => `${esc(label)} ${Math.round(Math.abs(f - 1) * 100)}% ${f < 1 ? 'lower' : 'higher'}`, w = g.worst;
    const note = (cls, html) => `<tr class="rnote ${cls}"><td></td><td colspan="4">${html}</td></tr>`;
    if (!g.ok) return note('bad', g.why ? 'Does not count: a close call with a guessed stiffness could not be confirmed with a full calculation'
      : `Only better if the guessed stiffness is right: ${fmt(Math.max(0, g.gain), 3)}% better becomes ${w && w[0] < 0 ? fmt(-w[0], 3) + '% worse' : 'no better'}${w ? ` with ${off(w[1], w[2])} (${w[5] ? 'calculated' : 'predicted'})` : ''}`)
      + (g.ask ? note('guess', `Matters most: ${esc(g.ask)}. A datasheet or measured value ${g.ask_enough === false ? 'helps, but may not settle it alone' : 'can settle it'}.`) : '');
    return (g.miss ? note('guess', `${icon('alert')} Target only met if the guess is right: ${fmt(g.miss[0], 3)} with ${off(g.miss[1], g.miss[2])}`) : '')
      + (w && !/^(rejected|failed|unverified)/.test(r.verdict || '') ? note('', `Still at least ${fmt(w[0], 3)}% better with the guesses 40% lower or 60% higher`) : '');
  }
  function table() {
    if (!rounds?.rounds.length) return '';
    const first = rounds.rounds.find(r => r.n === rounds.baseline) || rounds.rounds[0], start = first.metrics?.objective, best = typeof rounds.best === 'object' ? rounds.best?.n : rounds.best;
    const note = (cls, html) => `<tr class="rnote ${cls}"><td></td><td colspan="4">${html}</td></tr>`;
    return `<table class="btab rtab"><tr><th>#</th><th>Value</th><th title="Change against the start">Change</th><th>Mass</th><th>Verdict</th></tr>${rounds.rounds.map(r => {
      const m = r.metrics || {}, d = start && m.objective != null ? (m.objective - start) / Math.abs(start) * 100 : null;
      const has = S.study.runs.some(x => x.n === r.run), v = String(r.verdict || ''), bad = /^(rejected|failed|unverified|guess-dependent)/.test(v), good = /improved|target/.test(v);
      const word = v.split(':')[0], why = r.violated?.length ? r.violated.join('; ') : r.unverified?.length ? r.unverified.join('; ') : v.includes(':') ? v.slice(v.indexOf(':') + 1).trim() : '';
      return `<tbody class="${r.n === best ? 'best' : ''} ${bad ? 'rej' : ''}" data-run="${has ? r.run : ''}" ${has ? 'tabindex="0" role="button"' : ''} title="${has ? `Click to open run #${r.run}` : 'Its run is not kept any more'}">
        <tr><td>${r.n}</td><td>${m.objective == null ? '-' : fmt(m.objective)} ${esc(m.unit === 'um' ? 'µm' : m.unit || '')}</td><td>${d == null || r === first ? '-' : (d > 0 ? '+' : '') + Math.round(d) + '%'}</td><td>${m.mass_kg == null ? '-' : fmt(m.mass_kg) + ' kg'}</td><td class="${bad ? 'bad' : good ? 'ok' : ''}">${bad ? icon('x') : ''}${esc(word.charAt(0).toUpperCase() + word.slice(1))}${r.n === best ? ' (best)' : ''}</td></tr>
        ${bad && why && word !== 'guess-dependent' ? note('bad', `${word === 'failed' ? 'Failed' : word === 'unverified' ? 'Not checked, so it does not count' : 'Broke a limit'}: ${esc(why.replace(/\bum\b/g, 'µm'))}`) : ''}
        ${m.push_pct != null && r !== first && !bad ? note('', `<span title="Movement of the judged point under a small push, worst of x, y and z, against the start">Gives way ${m.push_pct > 0 ? '+' : ''}${fmt(m.push_pct, 3)}% under a push</span>`) : ''}
${guessNote(r)}
        ${r.note ? note('', esc(r.note)) : ''}
        ${r.user_ok ? note('okd', `Looser limit allowed by you: “${esc(r.user_ok)}”`) : ''}</tbody>`;
    }).join('')}</table>`;
  }
  function renderRounds() {
    const el = goalEl; el.hidden = !isVib() || S.study?.improve === false; if (el.hidden) return;
    el.innerHTML = `<h3 title="An agent changes the design step by step; each try is measured against the first one">Improvement rounds</h3>
      ${flags(rounds?.warnings?.length ? rounds.warnings.map(w => w.replace(/^warning: /i, '')) : S.study.warnings)}${draft ? goalForm() : goalView(S.study.vib?.goal)}
      ${rounds?.setup_changes?.length ? `<div class="flag setup">${icon('alert')}<span>Setup changed since the start: ${esc(rounds.setup_changes.join('; '))}</span></div>` : ''}${table()}`;
  }

  return { isVib, cfgFrom, payload, dropBodies, faceSet, pickFace, paint, glyphs, bcGlyph, bcBody, bcInput, newBc, renderSetup, renderSources, load, write, colours,
    autoScale, chartVisible, card, bindCard, problems, brief, loadRounds, renderRounds, warnings, um };
}
