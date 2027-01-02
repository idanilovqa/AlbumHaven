// HoverLabel: the app's own label for text its box cuts off, in place of the browser's native
// title tooltip. An element with data-hover-label shows the one shared label under it while a mouse rests on it or
// it holds keyboard focus, and only while its text is clipped. The attribute's value, or else the element's text,
// is the label. Each event reads one element's box; nothing walks the page.
// A finger has no hover: an element that also carries data-hover-label-hold shows the label after a long hold on it.
// That label stays when the finger lifts, since under a finger it could not be read, and goes at the next press or
// scroll: a mouse passing elsewhere or the focus moving leaves it. A short tap shows nothing and does what it always
// did; a hold's release never counts as a tap.
const HOVER_LABEL_HOLD_MS = 500;
let hoverLabelElement = null;
let hoverLabelAnchor = null;
let hoverLabelHold = null;
let hoverLabelHeld = false;

function hoverLabelClipped(anchor) {
  return anchor.hasAttribute('data-text-shortened') || anchor.scrollWidth > anchor.clientWidth + 1 || anchor.scrollHeight > anchor.clientHeight + 1;
}

function hideHoverLabel() {
  if (hoverLabelElement) {
    hoverLabelElement.hidden = true;
    if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(hoverLabelElement);
  }
  hoverLabelAnchor = null;
  hoverLabelHeld = false;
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
  // A tap focuses what it taps: an element that answers a hold shows its label for a keyboard's focus only.
  if (event.type === 'focusin' && anchor?.hasAttribute('data-hover-label-hold') && !anchor.matches(':focus-visible')) return;
  if (anchor === hoverLabelAnchor) return;
  if (hoverLabelHeld && !(anchor && hoverLabelClipped(anchor))) return;
  revealHoverLabel(anchor);
}

function revealHoverLabel(anchor) {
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

function endHoverLabelHold() {
  if (!hoverLabelHold) return;
  clearTimeout(hoverLabelHold.timer);
  document.removeEventListener('contextmenu', answerHoverLabelHold, true);
  document.removeEventListener('click', answerHoverLabelHold, true);
  hoverLabelHold = null;
}

function showHeldHoverLabel(hold) {
  if (hoverLabelHold !== hold || hold.shown) return;
  hold.shown = true;
  revealHoverLabel(hold.anchor);
  hoverLabelHeld = Boolean(hoverLabelAnchor);
}

// A redraw puts new elements in the place of old ones. A held finger and a shown label on an element that left the
// page go over to the element `successorOf` names for it, and end where it names none.
function carryHoverLabelOver(successorOf) {
  const hold = hoverLabelHold;
  if (hold && !hold.anchor.isConnected) {
    const next = successorOf(hold.anchor);
    if (next) hold.anchor = next;
    else endHoverLabelHold();
  }
  if (!hoverLabelAnchor || hoverLabelAnchor.isConnected) return;
  const held = hoverLabelHeld;
  revealHoverLabel(successorOf(hoverLabelAnchor));
  hoverLabelHeld = held && Boolean(hoverLabelAnchor);
}

// What the browser makes of a hold: its own menu never opens over the element (where the browser calls the hold
// first, that call shows the label), and the click of the release is not a tap.
function answerHoverLabelHold(event) {
  const hold = hoverLabelHold;
  if (!hold) return;
  if (event.type === 'contextmenu') {
    if (!hold.anchor.contains(event.target)) return;
    event.preventDefault();
    showHeldHoverLabel(hold);
    return;
  }
  endHoverLabelHold();
  if (!hold.shown) return;
  event.preventDefault();
  event.stopPropagation();
}

function pressHoverLabel(event) {
  endHoverLabelHold();
  hideHoverLabel();
  if (!['touch', 'pen'].includes(event.pointerType)) return;
  const anchor = event.target?.closest?.('[data-hover-label][data-hover-label-hold]');
  if (!anchor || !hoverLabelClipped(anchor)) return;
  const hold = { anchor, shown: false, timer: 0 };
  hold.timer = setTimeout(() => showHeldHoverLabel(hold), HOVER_LABEL_HOLD_MS);
  hoverLabelHold = hold;
  document.addEventListener('contextmenu', answerHoverLabelHold, true);
  document.addEventListener('click', answerHoverLabelHold, true);
}

function scrollHoverLabel() {
  endHoverLabelHold();
  hideHoverLabel();
}

function leaveHoverLabel(event) {
  if (event.type === 'pointerout' && ['touch', 'pen'].includes(event.pointerType)) {
    // A finger lifted or moved away before the hold was long enough shows nothing; a label its hold brought stays.
    if (hoverLabelHold && !hoverLabelHold.shown && !hoverLabelHold.anchor.contains(event.relatedTarget)) endHoverLabelHold();
    return;
  }
  if (!hoverLabelHeld && hoverLabelAnchor && !hoverLabelAnchor.contains(event.relatedTarget)) hideHoverLabel();
}

if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('pointerover', showHoverLabel);
  document.addEventListener('focusin', showHoverLabel);
  document.addEventListener('pointerout', leaveHoverLabel);
  document.addEventListener('focusout', leaveHoverLabel);
  document.addEventListener('pointerdown', pressHoverLabel);
  document.addEventListener('scroll', scrollHoverLabel, { capture: true, passive: true });
}
