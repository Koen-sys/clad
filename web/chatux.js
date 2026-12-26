// Chat polish: smooth autoscroll that respects the user's scroll position, and a "New messages" pill.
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

const ro = new ResizeObserver(() => { if (stick) toBottom(true); else placePill(); });
const seen = new WeakSet();
function watch() { for (const el of box.children) if (!seen.has(el)) { seen.add(el); ro.observe(el); } }
new MutationObserver(ms => {
  const added = ms.some(m => [...m.addedNodes].some(n => n.nodeType === 1 && !n.dataset.old));      // old: loaded on scrolling up
  if (!box.children.length) { stick = true; pill.hidden = true; return; }     // project switched: start at the bottom again
  watch();
  if (added) { if (stick) toBottom(true); else if (dist() > 80) showPill(); }
}).observe(box, { childList: true });
new ResizeObserver(() => { placePill(); if (stick) toBottom(false); }).observe(box);
watch();
window.CladChat = { toBottom, get stick() { return stick; }, unstick() { stick = false; } };      // unstick: older messages come in above
