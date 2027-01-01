// Clad's own questions instead of the browser's (contract 52): ask() and askText(), on every page. A <dialog> shown as a modal
// stays on top, and the page behind it cannot be clicked. Enter = OK, Esc = Cancel, Tab stays inside.
let open = null;      // {el, done} of the question on screen: one at a time

const style = document.createElement('style');
style.textContent = `dialog.cdlg{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:12px;width:min(420px,94vw);padding:16px 18px}
dialog.cdlg::backdrop{background:#0008}
dialog.cdlg p{margin:0 0 14px;white-space:pre-line;overflow-wrap:anywhere}
dialog.cdlg label{display:block;margin:0 0 14px}
dialog.cdlg input{display:block;width:100%;margin-top:6px}
dialog.cdlg .row{justify-content:flex-end;gap:8px}
dialog.cdlg button.danger{background:var(--err);border-color:var(--err);color:var(--on-acc)}`;
document.head.appendChild(style);

function show(html, { ok, danger }, value) {
  if (open) return Promise.resolve(null);      // a second question while one is open is not answered for the user
  const el = document.createElement('dialog');
  el.className = 'cdlg';
  el.innerHTML = `${html}<div class="row"><button type="button" data-no>Cancel</button><button type="button" class="${danger ? 'danger' : 'primary'}" data-ok></button></div>`;
  const okBtn = el.querySelector('[data-ok]'), input = el.querySelector('input');
  okBtn.textContent = ok;
  const before = document.activeElement;
  return new Promise(resolve => {
    const done = yes => {
      if (!open) return;
      open = null; el.close(); el.remove();
      before?.focus?.({ preventScroll: true });
      resolve(yes ? (input ? input.value.trim() : true) : null);
    };
    open = { el, done };
    el.querySelector('[data-no]').onclick = () => done(false);
    okBtn.onclick = () => done(true);
    el.addEventListener('cancel', e => { e.preventDefault(); done(false); });
    // drops and pastes on the question are not the page's
    for (const type of ['click', 'paste', 'drop', 'dragover']) el.addEventListener(type, e => e.stopPropagation());
    document.body.appendChild(el);
    el.showModal();
    if (input) { input.value = value; input.focus(); input.select(); } else okBtn.focus();
  });
}

// The page's own shortcuts (Esc closes the edit tray, letters switch modes) stay out while a question is open.
addEventListener('keydown', e => {
  if (!open) return;
  e.stopImmediatePropagation();
  const { el, done } = open;
  if (e.key === 'Escape') { e.preventDefault(); done(false); }
  else if (e.key === 'Enter' && !e.isComposing) {
    e.preventDefault();
    if (!e.repeat) done(document.activeElement !== el.querySelector('[data-no]'));
  } else if (e.key === 'Tab') {
    e.preventDefault();
    const all = [...el.querySelectorAll('input, button')], at = all.indexOf(document.activeElement);
    all[(at + (e.shiftKey ? -1 : 1) + all.length) % all.length].focus();
  }
}, true);
addEventListener('hashchange', () => open?.done(false));      // the page moved on under it (Back)

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export const ask = async (text, { ok = 'OK', danger = false } = {}) => !!await show(`<p>${esc(text)}</p>`, { ok, danger });
export const askText = (label, value = '', { ok = 'OK' } = {}) => show(`<label>${esc(label)}<input maxlength="80" autocomplete="off" spellcheck="false"></label>`, { ok }, value);
