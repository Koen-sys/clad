// The right-click menu (contract 32, amendment 1), one for the 3D view and the parts list: the selected components, and from the
// 3D view also the select modes and tools. app.js openMenu() decides which components; this shows it, at the pointer and inside the window.
export function createAsmMenu(ctx) {
  const menu = document.createElement('div');
  menu.className = 'ctxmenu asmmenu'; menu.setAttribute('role', 'menu'); menu.tabIndex = -1; menu.hidden = true;
  document.body.appendChild(menu);
  const items = () => [...menu.querySelectorAll('[role^=menuitem]')];
  const close = () => { const was = !menu.hidden; menu.hidden = true; return was; };
  const item = (a, text, role = 'menuitem', on) => `<button type="button" role="${role}" tabindex="-1" data-a="${a}"${on === undefined ? '' : ` aria-checked="${on}"`}>${text}</button>`;
  const group = (head, body) => `<div role="group" aria-label="${head}"><div class="mt" role="presentation">${head}</div>${body}</div>`;
  const esc = s => s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  function show(x, y, ids, full) {
    const insts = ids.map(ctx.instOf).filter(Boolean), s = full && ctx.state();
    if (!insts.length && !s) return close();
    const one = insts.length === 1 ? insts[0] : null, hidden = insts.every(i => !i.visible);
    ids = insts.map(i => i.id);
    let html = !insts.length ? '' : group(one ? esc(one.name) : `${insts.length} parts selected`,
      item('print', one ? 'Print' : 'Print together') + item('vis', hidden ? 'Show' : 'Hide') + item('only', one ? 'Show only this' : 'Show only these')
      + (one ? item('triad', 'Move with triad') + item('open', 'Open part') + item('del', 'Remove from assembly') : ''));
    if (s) html += group('Select', '<div class="modes">' + ['Face', 'Edge', 'Vertex', 'Point', 'Part'].map(m => item('mode', m, 'menuitemradio', s.mode === m.toLowerCase())).join('')
        + '</div>' + (s.selected ? item('clear', 'Clear selection') : ''))
      + group('Tools', item('section', 'Section', 'menuitemcheckbox', s.section) + item('measure', 'Measure', 'menuitemcheckbox', s.measure)
        + item('fit', 'Zoom to fit') + (s.hidden ? item('showAll', 'Show all parts') : ''));
    menu.innerHTML = html;
    menu.setAttribute('aria-label', menu.querySelector('.mt').textContent);
    menu.onclick = e => {
      const b = e.target.closest('[data-a]'), a = b?.dataset.a; if (!a) return;
      close();
      if (a === 'print') ctx.print(ids);
      else if (a === 'vis') ctx.setVisible(i => ids.includes(i.id) ? hidden : i.visible);
      else if (a === 'only') ctx.setVisible(i => ids.includes(i.id));
      else if (a === 'mode') ctx.mode(b.textContent.toLowerCase());
      else ctx[a](ids[0]);
    };
    menu.hidden = false;
    menu.style.left = menu.style.top = '0px';          // measured away from the edges
    menu.style.left = Math.max(4, Math.min(x, innerWidth - menu.offsetWidth - 4)) + 'px';
    menu.style.top = Math.max(4, Math.min(y, innerHeight - menu.offsetHeight - 4)) + 'px';
    menu.scrollTop = 0;
    menu.focus({ preventScroll: true });              // no item looks chosen: the arrow keys go to the first one
  }

  menu.addEventListener('keydown', e => {
    const all = items(), at = all.indexOf(document.activeElement), up = at < 0 ? -1 : at - 1;
    const to = { ArrowDown: at + 1, ArrowRight: at + 1, ArrowUp: up, ArrowLeft: up, Home: 0, End: -1 }[e.key];
    if (to !== undefined) { e.preventDefault(); all.at(to % all.length).focus(); }
    else if (e.key === 'Escape' || e.key === 'Tab') { e.preventDefault(); close(); }
    e.stopPropagation();                  // the view's shortcuts are not for the menu
  });
  menu.addEventListener('contextmenu', e => e.preventDefault());
  addEventListener('pointerdown', e => { if (!e.target.closest('.asmmenu')) close(); }, true);
  addEventListener('wheel', e => { if (!e.target.closest('.asmmenu')) close(); }, { capture: true, passive: true });
  for (const type of ['resize', 'blur', 'hashchange']) addEventListener(type, close);
  return { show, close };
}
