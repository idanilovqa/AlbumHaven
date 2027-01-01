function getTriggerAnchorEdge(anchor, surface) {
  return surface.bottom <= anchor.top ? 'bottom' : 'top';
}

// The open trigger's outline is a 2px ring on its border box. The panel continues
// it with a 2px side line on a shared side (`side-*`, in the panel's padding-box
// coordinates) and with its joining line (the panel's ::after box) elsewhere, which
// stays open across the trigger's interior (`left`, `width`, `right`, in that line box).
// `reach` runs the trigger's ring from its padding box to that line, so both lines
// end on the same pixel row. `frame` holds the trigger's (`anchor`) and panel's
// (`surface`) border widths, the panel's line-box insets (`line`) and the device
// pixel ratio (`scale`).
//
// Every edge lands on a whole device pixel, whatever the ratio or a trigger's
// fractional width: the line is 2px rounded to device pixels (`line`), the ring's
// box is the trigger's border box rounded to device pixels (`inset-*`, from the
// trigger's padding box), and the joining line's box is moved onto device pixels
// (`line-shift-*`). A rasterised edge between device pixels would blend the line
// into its neighbours.
function getTriggerAnchorGeometry(anchor, surface, frame = {}) {
  const border = (owner, side) => frame[owner]?.[side] || 0;
  const line = { left: -1, right: -1, top: 0, bottom: 0, ...frame.line };
  const scale = frame.scale > 0 ? frame.scale : 1;
  const snap = value => Math.round(value * scale) / scale;
  const thickness = Math.max(1, Math.round(2 * scale)) / scale;
  const edge = getTriggerAnchorEdge(anchor, surface);
  const alignedLeft = Math.abs(anchor.left - surface.left) <= 2;
  const alignedRight = Math.abs(surface.right - anchor.right) <= 2;
  const ring = { left: snap(anchor.left), right: snap(anchor.right), top: snap(anchor.top), bottom: snap(anchor.bottom) };
  const lineLeft = surface.left + border('surface', 'left') + line.left;
  const lineRight = surface.right - border('surface', 'right') - line.right;
  // On a shared side the joining line starts at the ring's outer edge, even when the panel sits a fraction off it.
  const lineBox = {
    left: alignedLeft ? ring.left : snap(lineLeft),
    right: alignedRight ? ring.right : snap(lineRight),
  };
  // The joining line's near edge: its top below the trigger, its bottom above it.
  const lineEdge = edge === 'top'
    ? surface.top + border('surface', 'top') + line.top
    : surface.bottom - border('surface', 'bottom') - line.bottom;
  return {
    edge,
    side: alignedLeft && alignedRight ? 'both'
      : alignedLeft ? 'left' : alignedRight ? 'right' : 'none',
    line: thickness,
    left: Math.max(0, ring.left + thickness - lineBox.left),
    right: Math.max(0, lineBox.right - (ring.right - thickness)),
    width: ring.right - ring.left - 2 * thickness,
    gap: Math.max(0, edge === 'top' ? surface.top - anchor.bottom : anchor.top - surface.bottom),
    reach: edge === 'top'
      ? snap(lineEdge) - (anchor.bottom - border('anchor', 'bottom'))
      : anchor.top + border('anchor', 'top') - snap(lineEdge),
    'side-left': ring.left - (surface.left + border('surface', 'left')),
    'side-right': surface.right - border('surface', 'right') - ring.right,
    'line-shift-left': lineBox.left - lineLeft,
    'line-shift-right': lineRight - lineBox.right,
    'line-shift-y': snap(lineEdge) - lineEdge,
    'inset-left': ring.left - (anchor.left + border('anchor', 'left')),
    'inset-right': anchor.right - border('anchor', 'right') - ring.right,
    'inset-top': ring.top - (anchor.top + border('anchor', 'top')),
    'inset-bottom': anchor.bottom - border('anchor', 'bottom') - ring.bottom,
  };
}

let activeTriggerSurface = null;
function activateTriggerSurface(surface, close, options = {}) {
  for (let owner = activeTriggerSurface; owner; owner = owner.parent) {
    if (owner.surface === surface) return;
  }
  while (activeTriggerSurface && !activeTriggerSurface.surface.contains?.(surface)) {
    const previous = activeTriggerSurface;
    activeTriggerSurface = previous.parent || null;
    previous.close();
  }
  activeTriggerSurface = { surface, close, anchor: options.anchor, parent: activeTriggerSurface };
  surface.addEventListener?.('wheel', keepWheelInPanel, { passive: false });
  if (typeof CustomEvent === 'function') surface.ownerDocument?.dispatchEvent?.(new CustomEvent('album-haven:surface-opening', { detail: { surface } }));
}

// The wheel over an open panel is the panel's: it scrolls what the panel can still scroll that way and stops at its
// end, and the page behind scrolls only with the pointer over the page. Heard on the open panel alone, so the wheel
// anywhere else stays a passive one; a closed panel hears none, so the listener stays with its panel. A pinch (the
// wheel with Ctrl) is left to the browser.
function keepWheelInPanel(event) {
  if (event.ctrlKey || event.defaultPrevented) return;
  const surface = event.currentTarget;
  const down = event.deltaY > 0;
  const sideways = !event.deltaY && event.deltaX;
  for (let element = event.target; element?.nodeType === 1; element = element === surface ? null : element.parentElement) {
    const [size, client, at, overflow] = sideways
      ? [element.scrollWidth, element.clientWidth, element.scrollLeft, 'overflowX']
      : [element.scrollHeight, element.clientHeight, element.scrollTop, 'overflowY'];
    if (size - client <= 1) continue;
    const further = sideways ? (event.deltaX > 0 ? at + client < size - 1 : at > 0) : (down ? at + client < size - 1 : at > 0);
    if (further && /auto|scroll/.test(getComputedStyle(element)[overflow])) return;
  }
  event.preventDefault();
}

// Every open panel placed at a trigger stays at it: whatever moves the trigger, its panel is placed again, and the join
// drawn again, before that frame is painted. `place` is the owner's own placing function.
//   - A transition or animation that starts anywhere (the side bar's fold moves the search box without a resize or a
//     scroll) is followed frame by frame until it has ended.
//   - A layout that changes at once resizes the trigger, an ancestor or a neighbour of one: a ResizeObserver reports it
//     before the paint. They are found once, when the panel opens.
//   - An IntersectionObserver around the trigger's box reports any other movement, a frame late.
// With no panel open there is no observer and no frame; with one open, none runs once the trigger stands still.
const followedPanels = new Map();
const MAX_WATCHED_NEIGHBOURS = 64;
const STILL_FRAMES = 2;
const PAINT_ONLY_PROPERTY = /color|background|shadow|opacity|visibility|filter|fill|stroke|outline|decoration/;
const OWN_BOX_PROPERTY = /^(transform|translate|scale|rotate|offset)/;
const followedMovements = new Set();
let followFrame = 0;
let stillFrames = 0;

// A text field cannot draw the joined outline (no pseudo-elements); the shared dropdown component's control draws it
// around the field instead.
function getTriggerVisualAnchor(anchor) {
  return anchor.matches?.('input, select, textarea') ? anchor.closest?.('.ui-dropdown-control') || anchor : anchor;
}

function getTriggerNeighbours(trigger, surface) {
  const ancestors = [];
  for (let node = trigger; node && ancestors.length < MAX_WATCHED_NEIGHBOURS; node = node.parentElement) ancestors.push(node);
  const watched = new Set(ancestors);
  for (const node of ancestors) {
    for (let next = node.parentElement?.firstElementChild; next; next = next.nextElementSibling) {
      if (watched.size >= MAX_WATCHED_NEIGHBOURS) return watched;
      if (next !== surface) watched.add(next);
    }
  }
  return watched;
}

function triggerHasMoved(from, to) {
  return ['left', 'top', 'right', 'bottom'].some(side => Math.abs(from[side] - to[side]) > 0.01);
}

// Places one panel again where its trigger moved, or in any case when `force`d; `rejoin` draws the join of an unmoved one
// again. A trigger that is gone, or has no box, places nothing: its owner closes the panel.
function keepPanelAtTrigger(surface, panel, force, rejoin) {
  if (surface.hidden || surface.isConnected === false) { stopFollowingTrigger(surface); return false; }
  if (panel.anchor.isConnected === false) return false;
  const bounds = panel.trigger.getBoundingClientRect();
  if (bounds.width === 0 && bounds.height === 0) return false;
  const moved = triggerHasMoved(panel.bounds, bounds);
  if (moved || force) {
    panel.bounds = bounds;
    panel.place?.();
  } else if (!rejoin) return false;
  if (triggerAnchorBindings.has(surface)) syncTriggerAnchor(surface, panel.anchor);
  return moved;
}

// A panel opened inside another follows it, so it comes after.
function keepPanelsAtTriggers(force = false, rejoin = false) {
  let moved = false;
  for (const [surface, panel] of followedPanels) moved = keepPanelAtTrigger(surface, panel, force, rejoin) || moved;
  if (moved) followFrames();
  return moved;
}

function followFrames() {
  stillFrames = 0;
  if (!followFrame && followedPanels.size && typeof requestAnimationFrame === 'function') {
    followFrame = requestAnimationFrame(followNextFrame);
  }
}

function followNextFrame() {
  followFrame = 0;
  const animated = followedMovements.size > 0;
  for (const movement of followedMovements) if (movement.playState !== 'running') followedMovements.delete(movement);
  if (!keepPanelsAtTriggers() && !animated) stillFrames += 1;
  if (!followedPanels.size) followedMovements.clear();
  else if (stillFrames < STILL_FRAMES) followFrame ||= requestAnimationFrame(followNextFrame);
  else for (const panel of followedPanels.values()) watchTriggerBox(panel);
}

// Only a movement that ends is followed, and only one that can move a trigger.
function followStartedMovement(event) {
  if (!followedPanels.size || event.pseudoElement) return;
  const property = event.propertyName || '';
  if (PAINT_ONLY_PROPERTY.test(property)) return;
  if (OWN_BOX_PROPERTY.test(property)
      && ![...followedPanels.values()].some(({ trigger }) => event.target.contains?.(trigger))) return;
  for (const movement of event.target.getAnimations?.() || []) {
    if ((property ? movement.transitionProperty === property : movement.animationName === event.animationName)
        && Number.isFinite(Number(movement.effect?.getComputedTiming?.().endTime))) followedMovements.add(movement);
  }
  if (followedMovements.size) followFrames();
}

function watchTriggerBox(panel) {
  panel.boxObserver?.disconnect();
  if (typeof IntersectionObserver !== 'function' || panel.anchor.isConnected === false) return;
  const { left, top, right, bottom } = panel.bounds;
  const { clientWidth, clientHeight } = document.documentElement;
  const margin = [top, clientWidth - right, clientHeight - bottom, left].map(side => `${-Math.floor(side)}px`).join(' ');
  panel.boxObserver = new IntersectionObserver((entries) => {
    if (triggerHasMoved(panel.bounds, entries[entries.length - 1].boundingClientRect)) followFrames();
  }, { rootMargin: margin, threshold: [0, 0.25, 0.5, 0.75, 0.99, 1] });
  panel.boxObserver.observe(panel.trigger);
}

// Places `surface` at `anchor` with `place`, and again whenever the anchor moves, until clearTriggerAnchor(surface).
function followTrigger(surface, anchor, place = null) {
  const known = followedPanels.get(surface);
  const trigger = getTriggerVisualAnchor(anchor);
  const bounds = trigger.getBoundingClientRect();
  if (known?.anchor === anchor) Object.assign(known, { bounds, place: place || known.place });
  place?.();
  if (known?.anchor === anchor) return;
  stopFollowingTrigger(surface);
  const panel = { anchor, trigger, place, bounds };
  followedPanels.set(surface, panel);
  if (typeof ResizeObserver !== 'function') return;
  let watching = false;
  panel.resizeObserver = new ResizeObserver((entries = []) => {
    if (surface.hidden) { clearTriggerAnchor(surface); return; }
    // The first report only says what is watched. While frames are followed, only a trigger that moved is placed again.
    const force = watching && !followFrame && entries.some(entry => entry.target !== surface);
    if (!watching) watchTriggerBox(panel);
    watching = true;
    keepPanelsAtTriggers(force, true);
  });
  for (const node of getTriggerNeighbours(trigger, surface)) panel.resizeObserver.observe(node);
  panel.resizeObserver.observe(surface);
}

function stopFollowingTrigger(surface) {
  const panel = followedPanels.get(surface);
  panel?.resizeObserver?.disconnect();
  panel?.boxObserver?.disconnect();
  followedPanels.delete(surface);
}

const triggerAnchorBindings = new WeakMap();
function clearTriggerAnchor(surface) {
  stopFollowingTrigger(surface);
  let owner = activeTriggerSurface;
  while (owner && owner.surface !== surface) owner = owner.parent;
  if (owner) {
    while (activeTriggerSurface !== owner) {
      const child = activeTriggerSurface;
      activeTriggerSurface = child.parent;
      child.close();
    }
    activeTriggerSurface = owner.parent || null;
  }
  const binding = triggerAnchorBindings.get(surface);
  if (!binding) return;
  binding.observer?.disconnect();
 binding.anchor.classList.remove('trigger-anchor-open');
 binding.visualAnchor?.classList.remove('trigger-anchor-open');
 surface.classList.remove('trigger-anchor-surface');
 delete binding.anchor.dataset.triggerAnchorEdge;
 delete binding.anchor.dataset.triggerAnchorContext;
 if (binding.visualAnchor && binding.visualAnchor !== binding.anchor) {
   delete binding.visualAnchor.dataset.triggerAnchorEdge;
   delete binding.visualAnchor.dataset.triggerAnchorContext;
   binding.visualAnchor.style.removeProperty?.('--trigger-anchor-background');
   binding.visualAnchor.style.removeProperty?.('--trigger-anchor-gap');
 }
 delete surface.dataset.triggerAnchorContext;
 delete surface.dataset.triggerAnchorEdge;
  delete surface.dataset.triggerAnchorSide;
  delete surface.dataset.triggerAnchorSearch;
 binding.anchor.style.removeProperty?.('--trigger-anchor-background');
 surface.style.removeProperty?.('--trigger-anchor-background');
 triggerAnchorBindings.delete(surface);
}

// `place`: the owner's placing function; it runs now and whenever the trigger moves while the panel is open.
function syncTriggerAnchor(surface, anchor, { place } = {}) {
  if (!surface?.getBoundingClientRect || !anchor?.getBoundingClientRect || surface.hidden) return;
  const visualAnchor = getTriggerVisualAnchor(anchor);
  const previous = triggerAnchorBindings.get(surface);
  if (previous && previous.anchor !== anchor) clearTriggerAnchor(surface);
  const contextOwner = anchor.closest?.('.trigger-anchor-surface, .shell-main-surface, .settings-outlet');
  const anchorContext = surface.matches?.('.mobile-settings-drawer') ? 'chrome'
    : contextOwner?.dataset?.triggerAnchorContext || (contextOwner ? 'content' : 'chrome');
  const contextChanged = surface.dataset.triggerAnchorContext !== anchorContext;
  if (contextChanged) surface.dataset.triggerAnchorContext = anchorContext;
  if (anchor.dataset.triggerAnchorContext !== anchorContext) anchor.dataset.triggerAnchorContext = anchorContext;
  if (visualAnchor.dataset.triggerAnchorContext !== anchorContext) visualAnchor.dataset.triggerAnchorContext = anchorContext;
  activateTriggerSurface(surface, () => {
    surface.hidden = true;
    anchor.setAttribute?.('aria-expanded', 'false');
    clearTriggerAnchor(surface);
  });
  // Establish the owning surface before sampling its paint for the joined trigger.
  if (!surface.classList.contains('trigger-anchor-surface')) surface.classList.add('trigger-anchor-surface');
  if (!previous || previous.anchor !== anchor || contextChanged) {
    surface.style.removeProperty?.('--trigger-anchor-background');
  }
  if (place || followedPanels.get(surface)?.anchor !== anchor) followTrigger(surface, anchor, place);
  const surfaceStyle = globalThis.getComputedStyle?.(surface);
  let bounds = surface.getBoundingClientRect();
  // Side drawers animate their position, not their layout width. The joined
  // outline belongs to the final layout box, not the in-flight transform.
  if (surface.matches?.('.artist-family-panel') && surfaceStyle?.transform && surfaceStyle.transform !== 'none') {
    const transform = new DOMMatrixReadOnly(surfaceStyle.transform);
    bounds = { left: bounds.left - transform.m41, right: bounds.right - transform.m41,
      top: bounds.top - transform.m42, bottom: bounds.bottom - transform.m42 };
  }
  const anchorBounds = visualAnchor.getBoundingClientRect();
  // The joining line's box depends on the edge, so the edge is applied before it is read.
  const edge = getTriggerAnchorEdge(anchorBounds, bounds);
  if (surface.dataset.triggerAnchorEdge !== edge) surface.dataset.triggerAnchorEdge = edge;
  const anchorStyle = globalThis.getComputedStyle?.(visualAnchor);
  const lineStyle = globalThis.getComputedStyle?.(surface, '::after');
  // Lengths keyed by side, from the style properties `properties` names per side.
  const lengths = (style, properties) => {
    const values = {};
    for (const [side, property] of Object.entries(properties)) {
      const value = Number.parseFloat(style?.[property]);
      if (Number.isFinite(value)) values[side] = value;
    }
    return values;
  };
  const borderWidths = { top: 'borderTopWidth', right: 'borderRightWidth', bottom: 'borderBottomWidth', left: 'borderLeftWidth' };
  const anchorBorders = lengths(anchorStyle, borderWidths);
  // The line box's computed sides include the device-pixel shift this sync wrote last time.
  const line = lengths(lineStyle, { top: 'top', right: 'right', bottom: 'bottom', left: 'left' });
  for (const side of ['left', 'right']) {
    if (side in line) line[side] -= Number.parseFloat(surface.style.getPropertyValue?.(`--trigger-anchor-line-shift-${side}`)) || 0;
  }
  const geometry = getTriggerAnchorGeometry(anchorBounds, bounds, {
    anchor: anchorBorders, surface: lengths(surfaceStyle, borderWidths), line,
    scale: globalThis.devicePixelRatio,
  });
  const renderedBackground = surfaceStyle?.backgroundColor?.trim();
  const surfaceBackground = renderedBackground
    && renderedBackground !== 'transparent'
    && renderedBackground !== 'rgba(0, 0, 0, 0)'
    // Connected surfaces must be opaque: otherwise the button's border paint
    // and the page underneath the popup produce different visible colors.
    ? renderedBackground.replace(/^(rgba\([\d.]+,\s*[\d.]+,\s*[\d.]+),\s*[\d.]+\)$/, '$1, 1)')
    : surfaceStyle?.getPropertyValue?.('--trigger-anchor-background')?.trim();
  if (surfaceBackground) {
    surface.style.setProperty('--trigger-anchor-background', surfaceBackground);
    visualAnchor.style.setProperty('--trigger-anchor-background', surfaceBackground);
  }
  if (anchor.matches?.('.search-field-button')) {
    if (surface.dataset.triggerAnchorSearch !== 'true') surface.dataset.triggerAnchorSearch = 'true';
  }
  else delete surface.dataset.triggerAnchorSearch;
  if (!visualAnchor.classList.contains('trigger-anchor-open')) visualAnchor.classList.add('trigger-anchor-open');
  if (surface.dataset.triggerAnchorSide !== geometry.side) surface.dataset.triggerAnchorSide = geometry.side;
  if (visualAnchor.dataset.triggerAnchorEdge !== geometry.edge) visualAnchor.dataset.triggerAnchorEdge = geometry.edge;
  // Scroll and resize resynchronize often; only changed geometry is written.
  const write = (element, name, length) => {
    const value = `${length}px`;
    if (element.style.getPropertyValue?.(`--trigger-anchor-${name}`) !== value) {
      element.style.setProperty(`--trigger-anchor-${name}`, value);
    }
  };
  for (const name of ['line', 'left', 'right', 'width', 'gap', 'side-left', 'side-right', 'line-shift-left', 'line-shift-right', 'line-shift-y']) {
    write(surface, name, geometry[name]);
  }
  // The trigger's ring sits on its border box, on device pixels, and reaches the panel's joining line.
  write(visualAnchor, 'line', geometry.line);
  write(visualAnchor, 'gap', geometry.reach);
  for (const side of Object.keys(borderWidths)) write(visualAnchor, `inset-${side}`, geometry[`inset-${side}`]);
  if (previous?.anchor === anchor) return;
  const observer = typeof MutationObserver === 'function' ? new MutationObserver(() => {
    if (surface.hidden || surface.getAttribute('aria-hidden') === 'true') clearTriggerAnchor(surface);
  }) : null;
  observer?.observe(surface, { attributes: true, attributeFilter: ['hidden', 'aria-hidden'] });
  triggerAnchorBindings.set(surface, { anchor, visualAnchor, observer });
}

// A resize also moves the edges a panel is kept inside; a scroll only what stands in the scrolled box.
function syncActiveTriggerSurfaces(event) {
  if (followedPanels.size) keepPanelsAtTriggers(event?.type === 'resize', true);
}

globalThis.addEventListener?.('resize', syncActiveTriggerSurfaces);
globalThis.addEventListener?.('scroll', syncActiveTriggerSurfaces, true);
globalThis.visualViewport?.addEventListener?.('resize', syncActiveTriggerSurfaces);
globalThis.document?.addEventListener?.('transitionrun', followStartedMovement, true);
globalThis.document?.addEventListener?.('animationstart', followStartedMovement, true);
// Applied account themes refresh paint; geometry-only scroll/resize updates do
// not remove and reinstate an unchanged surface color.
globalThis.addEventListener?.('album-haven-appearance-change', () => {
  for (let owner = activeTriggerSurface; owner; owner = owner.parent) {
    owner.surface.style?.removeProperty?.('--trigger-anchor-background');
  }
  syncActiveTriggerSurfaces();
});
function confinePanelTextSelection(selection, surface) {
  if (!selection?.anchorNode || !selection.focusNode || !surface.contains(selection.anchorNode)
      || surface.contains(selection.focusNode)) return;
  const bounds = surface.ownerDocument.createRange();
  bounds.selectNodeContents(surface);
  const before = bounds.comparePoint(selection.focusNode, selection.focusOffset) < 0;
  selection.setBaseAndExtent(selection.anchorNode, selection.anchorOffset,
    before ? bounds.startContainer : bounds.endContainer,
    before ? bounds.startOffset : bounds.endOffset);
}

let panelSelectionBoundaryInstalled = false;
function installPanelSelectionBoundary() {
  if (panelSelectionBoundaryInstalled) return;
  panelSelectionBoundaryInstalled = true;
  let origin = null;
  let originMarked = false;
  let gestureOrigin = null;
  // The marker classes restyle the whole document (their rules reach every
  // element), so they wait for a drag: a plain click never pays two full style
  // passes (~100 ms each on a long Loose Tracks list).
  const markOrigin = () => {
    if (!origin || originMarked) return;
    originMarked = true;
    origin.classList.add('panel-selection-origin');
    document.documentElement.classList.add('panel-text-selection-active');
  };
  const release = () => {
    if (originMarked) {
      origin?.classList.remove('panel-selection-origin');
      document.documentElement.classList.remove('panel-text-selection-active');
    }
    originMarked = false;
    origin = null;
  };
  const confine = () => {
    if (origin?.isConnected) confinePanelTextSelection(document.getSelection(), origin);
  };
  document.addEventListener('pointerdown', event => {
    release();
    if (event.pointerType === 'touch') { gestureOrigin = null; return; }
    gestureOrigin = event.button === 0 ? event.target.closest?.('.trigger-anchor-surface, .artist-info-overlay, [role="dialog"], [role="menu"]') : null;
    origin = event.button === 0 ? event.target.closest?.('.artist-info-overlay, .trigger-anchor-surface, .album-track-table, [role=dialog]') : null;
  }, true);
  document.addEventListener('pointermove', event => {
    if (origin && !originMarked && (event.buttons & 1)) markOrigin();
  }, { capture: true, passive: true });
  // A click generated by releasing a drag outside its starting surface is not
  // an outside-click dismissal or an activation of the background underneath.
  document.addEventListener('click', event => {
    const startedInside = gestureOrigin;
    gestureOrigin = null;
    if (event.detail !== 0 && startedInside && !startedInside.contains(event.target)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);
  document.addEventListener('selectionchange', confine);
  document.addEventListener('selectstart', event => {
    if (origin && !origin.contains(event.target)) event.preventDefault();
  }, true);
  document.addEventListener('pointerup', () => { confine(); release(); }, true);
  document.addEventListener('pointercancel', () => { gestureOrigin = null; release(); }, true);
  globalThis.addEventListener?.('blur', () => { gestureOrigin = null; release(); });
}

// Standalone Settings pages participate without depending on the library bundle.
globalThis.document?.addEventListener?.('album-haven:surface-opening', event => {
  const surface = event.detail?.surface;
  if (!surface) return;
  while (activeTriggerSurface && activeTriggerSurface.surface !== surface
      && !activeTriggerSurface.surface.contains?.(surface)) {
    const previous = activeTriggerSurface;
    activeTriggerSurface = previous.parent || null;
    previous.close();
  }
});

// The existing surface/modal owners remain authoritative. This adapter only
// reserves a real backdrop gesture before any target or document handler sees it.
const MOBILE_DISMISSIBLE_SURFACE_SELECTOR = '.shell-navigation-rail, .mobile-settings-drawer, .artist-family-panel, .gallery-anchored-menu';
function getDismissibleForegroundSurface() {
  const modal = typeof getTopmostOpenModal === 'function' ? getTopmostOpenModal() : null;
  const isBackdrop = target => Boolean(modal && target === modal)
    || Boolean(target?.matches?.('#shell-navigation-rail-backdrop, .settings-nav-backdrop, .mobile-artist-info-backdrop')
      && !target.hidden && target.getClientRects().length);
  const owner = activeTriggerSurface;
  const anchor = owner && (triggerAnchorBindings.get(owner.surface)?.anchor || owner.anchor);
  if (owner && !owner.surface.hidden && (!modal || modal === owner.surface
      || modal.contains(owner.surface) || (anchor && modal.contains(anchor)))) {
    // On mobile a gallery tap outside an open side panel or dropdown only
    // closes it; it must never also select or frame the album underneath.
    // Always-visible surfaces (such as the view switcher) keep normal taps.
    const mobileGalleryTapDismisses = !modal && typeof usesMobilePageLayout === 'function'
      && usesMobilePageLayout()
      && Boolean(owner.surface.matches?.(MOBILE_DISMISSIBLE_SURFACE_SELECTOR)
        || owner.surface.classList?.contains('trigger-anchor-surface'));
    return { surface: owner.surface, anchor,
      isBackdrop: mobileGalleryTapDismisses
        ? target => isBackdrop(target) || Boolean(target?.closest?.('#albums-scroll'))
        : isBackdrop,
      dismiss() {
      if (activeTriggerSurface !== owner) return;
      owner.close();
      if (anchor?.isConnected) anchor.focus?.({ preventScroll: true });
    } };
  }
  if (!modal) return null;
  return { surface: modal, isBackdrop, contains: target => target !== modal && modal.contains(target), dismiss() {
    if (getTopmostOpenModal() === modal) dismissForegroundModal(modal);
  } };
}
if (typeof window !== 'undefined' && globalThis.AlbumHavenSurfaceDismissal) {
  globalThis.AlbumHavenSurfaceDismissal.bind(window, getDismissibleForegroundSurface);
}
