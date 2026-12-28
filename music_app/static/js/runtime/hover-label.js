// HoverLabel: the app's own label for text its box cuts off, in place of the browser's native
// title tooltip. An element with data-hover-label shows the one shared label under it while a mouse rests on it or
// it holds keyboard focus, and only while its text is clipped. The attribute's value, or else the element's text,
// is the label. Each event reads one element's box; nothing walks the page.
let hoverLabelElement = null;
let hoverLabelAnchor = null;

function hoverLabelClipped(anchor) {
  return anchor.hasAttribute('data-text-shortened') || anchor.scrollWidth > anchor.clientWidth + 1 || anchor.scrollHeight > anchor.clientHeight + 1;
}

function hideHoverLabel() {
  if (hoverLabelElement) {
    hoverLabelElement.hidden = true;
    if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(hoverLabelElement);
  }
  hoverLabelAnchor = null;
}

function placeHoverLabel(anchor) {
  const box = anchor.getBoundingClientRect();
  const room = document.documentElement.clientWidth - hoverLabelElement.offsetWidth - 8;
  hoverLabelElement.style.left = `${Math.max(8, Math.min(Math.round(box.left), room))}px`;
  hoverLabelElement.style.top = `${Math.round(box.bottom + 4)}px`;
}

function showHoverLabel(event) {
  if (event.type === 'pointerover' && event.pointerType !== 'mouse') return;
  const anchor = event.target?.closest?.('[data-hover-label]') || null;
  if (anchor === hoverLabelAnchor) return;
  hideHoverLabel();
  if (!anchor || !hoverLabelClipped(anchor)) return;
  const text = (anchor.getAttribute('data-hover-label') || anchor.textContent || '').replace(/\s+/g, ' ').trim();
  if (!text) return;
  if (!hoverLabelElement) {
    hoverLabelElement = document.createElement('div');
    hoverLabelElement.className = 'hover-label';
    hoverLabelElement.setAttribute('role', 'tooltip');
    document.body.appendChild(hoverLabelElement);
  }
  hoverLabelElement.textContent = text;
  hoverLabelElement.hidden = false;
  if (typeof followTrigger === 'function') followTrigger(hoverLabelElement, anchor, () => placeHoverLabel(anchor));
  else placeHoverLabel(anchor);
  hoverLabelAnchor = anchor;
}

function leaveHoverLabel(event) {
  if (hoverLabelAnchor && !hoverLabelAnchor.contains(event.relatedTarget)) hideHoverLabel();
}

if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('pointerover', showHoverLabel);
  document.addEventListener('focusin', showHoverLabel);
  document.addEventListener('pointerout', leaveHoverLabel);
  document.addEventListener('focusout', leaveHoverLabel);
  document.addEventListener('pointerdown', hideHoverLabel);
  document.addEventListener('scroll', hideHoverLabel, { capture: true, passive: true });
}
