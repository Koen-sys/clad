// Linux middle-click pastes the PRIMARY selection into the focused or hovered editable element. Clad uses the middle
// button to pan the 3D view, so a middle press anywhere outside a text field must never paste into the textarea the
// user was typing in. Shared by index.html and sim.html. A middle-click INSIDE a text field keeps the normal paste.
(() => {
  const EDIT = 'input:not([type=checkbox]):not([type=radio]):not([type=range]):not([type=button]):not([type=file]),textarea,select,[contenteditable=""],[contenteditable="true"]';
  const editable = el => !!(el && el.closest && el.closest(EDIT));
  let lastMiddle = -1e9;
  const stamp = () => { lastMiddle = performance.now(); };
  document.addEventListener('mousedown', e => {
    if (e.button !== 1 || editable(e.target)) return;
    stamp();
    e.preventDefault();                               // no autoscroll, no primary-selection paste on this press
    const a = document.activeElement;
    if (editable(a)) a.blur();                        // nothing left to paste into (the typed text stays as it is)
  }, true);
  document.addEventListener('mouseup', e => { if (e.button === 1 && !editable(e.target)) { stamp(); e.preventDefault(); } }, true);
  document.addEventListener('auxclick', e => { if (e.button !== 1 || editable(e.target)) return; stamp();
    if (!e.target.closest?.('a[href]')) e.preventDefault(); }, true);     // a middle click on a link opens a tab
  const guard = e => {
    if (performance.now() - lastMiddle < 500) { e.preventDefault(); e.stopImmediatePropagation(); }
  };
  document.addEventListener('paste', guard, true);
  document.addEventListener('beforeinput', e => { if (e.inputType === 'insertFromPaste' || e.inputType === 'insertFromPasteAsQuotation') guard(e); }, true);
})();
