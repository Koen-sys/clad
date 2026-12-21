// Chat polish: smooth autoscroll that respects the user's scroll position, a "New messages" pill and long-message clamping.
const $ = s => document.querySelector(s);
const box = $('#msgs'), tab = $('#tab-chat');
const pill = document.createElement('button');
pill.id = 'newpill'; pill.hidden = true; pill.textContent = '↓ New messages'; tab.appendChild(pill);

let stick = true, quiet = 0;
const dist = () => box.scrollHeight - box.scrollTop - box.clientHeight;
function toBottom(smooth) {
  if (!box.clientHeight) return;
  quiet = Date.now() + (smooth ? 700 : 80);      // ignore the scroll events of our own animation
  box.scrollTo({ top: box.scrollHeight, behavior: smooth && !matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'auto' });
}
function placePill() { pill.style.top = (box.offsetTop + box.clientHeight - 38) + 'px'; }
function showPill() { placePill(); pill.hidden = false; }
box.addEventListener('scroll', () => {
  if (Date.now() < quiet) return;
  stick = dist() < 80; if (stick) pill.hidden = true;
});
pill.onclick = () => { stick = true; pill.hidden = true; toBottom(true); };

function prepare() {                 // a message is clamped only if the clamped text really is cut off
  box.querySelectorAll('.msg:not(.user):not(.system):not(.batchcard):not(.qcard) .mt:not([data-m])').forEach(mt => {
    if (!box.clientHeight) return; mt.dataset.m = 1;
    const m = mt.parentElement; m.classList.add('clamp');
    if (mt.scrollHeight > mt.clientHeight + 2) {
      const b = document.createElement('button'); b.className = 'more'; b.textContent = 'Show more';
      b.onclick = () => { const open = m.classList.toggle('open'); b.textContent = open ? 'Show less' : 'Show more'; };
      mt.after(b);
    } else m.classList.remove('clamp');
  });
}

const ro = new ResizeObserver(() => { prepare(); if (stick) toBottom(true); else placePill(); });
const seen = new WeakSet();
function watch() { for (const el of box.children) if (!seen.has(el)) { seen.add(el); ro.observe(el); } }
new MutationObserver(ms => {
  const added = ms.some(m => [...m.addedNodes].some(n => n.nodeType === 1 && !n.classList.contains('more')));
  if (!box.children.length) { stick = true; pill.hidden = true; return; }     // project switched: start at the bottom again
  watch(); prepare();
  if (added) { if (stick) toBottom(true); else if (dist() > 80) showPill(); }
}).observe(box, { childList: true });
new ResizeObserver(() => { placePill(); prepare(); if (stick) toBottom(false); }).observe(box);
watch(); prepare();
window.CladChat = { toBottom, get stick() { return stick; } };
