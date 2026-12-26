// The right-click menu of components in the assembly (contract 32), one for the 3D view and the parts list. app.js openMenu()
// decides which components it is for; this only shows it, at the pointer and inside the window.
export function createAsmMenu(ctx) {
  const menu = document.createElement('div');
  menu.className = 'ctxmenu asmmenu'; menu.setAttribute('role', 'menu'); menu.hidden = true;
  document.body.appendChild(menu);
  const items = () => [...menu.querySelectorAll('[role=menuitem]')];
  const close = () => { const was = !menu.hidden; menu.hidden = true; return was; };

  function show(x, y, ids) {
    const insts = ids.map(ctx.instOf).filter(Boolean);
    if (!insts.length) return close();
    const one = insts.length === 1 ? insts[0] : null, hidden = insts.every(i => !i.visible);
    const title = one ? one.name : `${insts.length} components`;
    const list = [['print', one ? 'Print' : 'Print together on one bed'], ['vis', hidden ? 'Show' : 'Hide'],
      ['only', one ? 'Show only this' : 'Show only these'],
      ...(one ? [['triad', 'Move with triad'], ['open', 'Open part'], ['del', 'Remove from assembly']] : [])];
    menu.setAttribute('aria-label', title);
    menu.innerHTML = '<div class="mt" role="presentation"></div>' + list.map(([a, text]) => `<button type="button" role="menuitem" tabindex="-1" data-a="${a}">${text}</button>`).join('');
    menu.firstChild.textContent = title;
    menu.onclick = e => {
      const a = e.target.closest('[data-a]')?.dataset.a; if (!a) return;
      close();
      if (a === 'print') ctx.print(ids);
      else if (a === 'vis') ctx.setVisible(i => ids.includes(i.id) ? hidden : i.visible);
      else if (a === 'only') ctx.setVisible(i => ids.includes(i.id));
      else ctx[a](ids[0]);
    };
    menu.hidden = false;
    menu.style.left = Math.max(4, Math.min(x, innerWidth - menu.offsetWidth - 4)) + 'px';
    menu.style.top = Math.max(4, Math.min(y, innerHeight - menu.offsetHeight - 4)) + 'px';
    items()[0].focus({ preventScroll: true });
  }

  menu.addEventListener('keydown', e => {
    const all = items(), at = all.indexOf(document.activeElement);
    const to = { ArrowDown: at + 1, ArrowUp: at < 0 ? -1 : at - 1, Home: 0, End: -1 }[e.key];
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
