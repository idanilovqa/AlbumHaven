// HoverLabel: the app's own label for text its box cuts off, in place of the browser's native
// title tooltip. An element with data-hover-label shows the one shared label under it while a mouse rests on it or
// it holds keyboard focus, and only while its text is clipped. The attribute's value, or else the element's text,
// is the label. Each event reads one element's box; nothing walks the page.
// An element with data-hover-note (see hoverNoteAttributes) explains itself instead: its note shows whole, line by
// line, after a short rest, whether or not its text is clipped.
const HOVER_NOTE_DELAY_MS = 250;
let hoverLabelElement = null;
let hoverLabelAnchor = null;
let hoverNoteTimer = null;

// The attributes that give an element its note, for a pointer, the keyboard and a screen reader.
function hoverNoteAttributes(note) {
  const text = escapeHtml(note);
  return ` data-hover-note="${text}" aria-description="${text}"`;
}

function hoverLabelClipped(anchor) {
  return anchor.hasAttribute('data-text-shortened') || anchor.scrollWidth > anchor.clientWidth + 1 || anchor.scrollHeight > anchor.clientHeight + 1;
}

function hideHoverLabel() {
  clearTimeout(hoverNoteTimer);
  if (hoverLabelElement) hoverLabelElement.hidden = true;
  hoverLabelAnchor = null;
}

function placeHoverLabel(anchor) {
  const box = anchor.getBoundingClientRect();
  const room = document.documentElement.clientWidth - hoverLabelElement.offsetWidth - 8;
  hoverLabelElement.style.left = `${Math.max(8, Math.min(Math.round(box.left), room))}px`;
  const below = box.bottom + 4 + hoverLabelElement.offsetHeight <= document.documentElement.clientHeight;
  hoverLabelElement.style.top = `${Math.round(below ? box.bottom + 4 : box.top - 4 - hoverLabelElement.offsetHeight)}px`;
}

function showHoverLabel(event) {
  if (event.type === 'pointerover' && event.pointerType !== 'mouse') return;
  const anchor = event.target?.closest?.('[data-hover-label], [data-hover-note]') || null;
  if (anchor === hoverLabelAnchor) return;
  hideHoverLabel();
  const note = anchor?.getAttribute('data-hover-note');
  if (note) {
    // A press also focuses what it lands on; only the keyboard's focus asks for the note.
    if (event.type === 'focusin' && !anchor.matches(':focus-visible')) return;
    hoverLabelAnchor = anchor;
    hoverNoteTimer = setTimeout(() => { if (anchor.isConnected) openHoverLabel(anchor, note, true); }, HOVER_NOTE_DELAY_MS);
    return;
  }
  if (!anchor || !hoverLabelClipped(anchor)) return;
  const text = (anchor.getAttribute('data-hover-label') || anchor.textContent || '').replace(/\s+/g, ' ').trim();
  if (text) openHoverLabel(anchor, text);
}

function openHoverLabel(anchor, text, isNote = false) {
  if (!hoverLabelElement) {
    hoverLabelElement = document.createElement('div');
    hoverLabelElement.className = 'hover-label';
    hoverLabelElement.setAttribute('role', 'tooltip');
    document.body.appendChild(hoverLabelElement);
  }
  hoverLabelElement.classList.toggle('hover-label--note', isNote);
  hoverLabelElement.textContent = text;
  hoverLabelElement.hidden = false;
  placeHoverLabel(anchor);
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
