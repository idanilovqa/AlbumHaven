// Dragging a card between the section editor's lanes, by mouse, pen or touch. A mouse drags once it moves; a finger
// first holds still, so a swipe still scrolls. Only the lanes the card may go to are marked, and only while it is
// dragged. The Move menu of a card does the same by keyboard (gallery-section-editor.js).
const GALLERY_LANE_DRAG_DISTANCE_PX = 6;
const GALLERY_LANE_HOLD_MS = 350;
const GALLERY_LANE_HOLD_TOLERANCE_PX = 10;
const GALLERY_LANE_SCROLL_EDGE_PX = 56;

// `targets(card)` gives the lane elements the card may go to; `drop(card, lane)` puts it there.
function bindGalleryLaneDrag(root, { targets, drop, signal }) {
  let gesture = null;
  let suppressClick = false;

  const mark = (lane) => {
    if (gesture.over === lane) return;
    gesture.over?.removeAttribute('data-gallery-lane-over');
    lane?.setAttribute('data-gallery-lane-over', '');
    gesture.over = lane;
  };
  const track = () => {
    gesture.ghost.style.transform = `translate(${gesture.x - gesture.grabX}px, ${gesture.y - gesture.grabY}px)`;
    mark(document.elementFromPoint(gesture.x, gesture.y)?.closest('[data-gallery-lane-target]') || null);
  };
  const autoScroll = () => {
    if (!gesture?.active) return;
    const box = root.getBoundingClientRect();
    const step = Math.max(0, gesture.y - (box.bottom - GALLERY_LANE_SCROLL_EDGE_PX))
      - Math.max(0, box.top + GALLERY_LANE_SCROLL_EDGE_PX - gesture.y);
    if (step) {
      root.scrollTop += Math.sign(step) * Math.min(14, Math.ceil(Math.abs(step) / 4));
      track();
    }
    gesture.frame = requestAnimationFrame(autoScroll);
  };
  const end = () => {
    if (!gesture) return;
    clearTimeout(gesture.timer);
    if (gesture.active) {
      cancelAnimationFrame(gesture.frame);
      mark(null);
      gesture.targets.forEach((lane) => lane.removeAttribute('data-gallery-lane-target'));
      gesture.card.removeAttribute('data-gallery-lane-dragged');
      gesture.ghost.remove();
    }
    gesture = null;
  };
  const begin = () => {
    const { card } = gesture;
    const lanes = targets(card);
    if (!lanes.length) { end(); return; }
    suppressClick = true;
    const box = card.getBoundingClientRect();
    const ghost = card.cloneNode(true);
    ghost.classList.add('gallery-lane-ghost');
    ghost.setAttribute('aria-hidden', 'true');
    ghost.style.cssText = `left:${box.left}px;top:${box.top}px;width:${box.width}px`;
    root.append(ghost);
    lanes.forEach((lane) => lane.setAttribute('data-gallery-lane-target', ''));
    card.setAttribute('data-gallery-lane-dragged', '');
    Object.assign(gesture, { active: true, targets: lanes, ghost, over: null });
    card.setPointerCapture(gesture.pointerId);
    track();
    autoScroll();
  };

  root.addEventListener('pointerdown', (event) => {
    suppressClick = false;
    const card = event.target.closest('[data-gallery-lane-card]');
    if (gesture || !card || event.button !== 0 || !event.isPrimary) return;
    const { clientX: x, clientY: y } = event;
    gesture = { card, pointerId: event.pointerId, touch: event.pointerType === 'touch', x, y, grabX: x, grabY: y };
    if (gesture.touch) gesture.timer = setTimeout(begin, GALLERY_LANE_HOLD_MS);
  }, { signal });
  root.addEventListener('pointermove', (event) => {
    if (gesture?.pointerId !== event.pointerId) return;
    gesture.x = event.clientX;
    gesture.y = event.clientY;
    if (gesture.active) { track(); return; }
    const distance = Math.hypot(gesture.x - gesture.grabX, gesture.y - gesture.grabY);
    if (gesture.touch ? distance > GALLERY_LANE_HOLD_TOLERANCE_PX : !(event.buttons & 1)) end();
    else if (!gesture.touch && distance > GALLERY_LANE_DRAG_DISTANCE_PX) begin();
  }, { signal });
  root.addEventListener('pointerup', (event) => {
    if (gesture?.pointerId !== event.pointerId) return;
    const { card, over } = gesture;
    end();
    if (over) drop(card, over);
  }, { signal });
  root.addEventListener('pointercancel', end, { signal });
  // The browser would scroll, or open its own menu, under a finger that already holds a card.
  root.addEventListener('touchmove', (event) => { if (gesture?.active) event.preventDefault(); }, { signal, passive: false });
  root.addEventListener('contextmenu', (event) => {
    if (event.target.closest('[data-gallery-lane-card]')) event.preventDefault();
  }, { signal });
  root.addEventListener('dragstart', (event) => event.preventDefault(), { signal });
  root.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || !gesture?.active) return;
    event.preventDefault();
    event.stopPropagation();
    end();
  }, { signal });
  // The click a drag ends with is not a click on the card.
  root.addEventListener('click', (event) => {
    if (!suppressClick || event.detail === 0) return;
    suppressClick = false;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, { signal, capture: true });
  signal.addEventListener('abort', end);
}
