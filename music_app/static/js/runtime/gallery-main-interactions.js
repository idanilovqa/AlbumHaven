function createAnchoredSurfaceController() {
  let active = null;
  const close = (returnFocus = true) => {
    if (!active) return false;
    const previous = active;
    active = null;
    if (returnFocus) previous.anchor?.focus?.();
    return true;
  };
  return {
    activate(next) {
      if (active?.key === next.key) { close(true); return 'closed'; }
      close(false);
      active = next;
      return 'opened';
    },
    close,
    current: () => active,
    isOpen: (key) => active?.key === key,
    handlePointerDown(event = {}) {
      if (!active || active.surface?.contains?.(event.target)) return false;
      return close(true);
    },
    handleKeyDown(event = {}) {
      if (!active || event.key !== 'Escape') return false;
      event.preventDefault?.();
      return close(true);
    },
  };
}

function observeArtistFamilyPanelBounds({ panel, player } = {}) {
  if (!panel || !player) return { disconnect() {} };
  const update = () => {
    const playerBounds = player.getBoundingClientRect?.();
    let panelBounds = panel.getBoundingClientRect?.();
    // Reserve the visible player's space using the drawer's settled box, not
    // its off-screen animation frame, so the first swipe cannot hit the player.
    const panelStyle = typeof getComputedStyle === 'function' ? getComputedStyle(panel) : null;
    if (panelBounds && panelStyle?.transform && panelStyle.transform !== 'none'
        && typeof DOMMatrixReadOnly === 'function') {
      const transform = new DOMMatrixReadOnly(panelStyle.transform);
      panelBounds = { left: panelBounds.left - transform.m41, right: panelBounds.right - transform.m41 };
    }
    const style = typeof getComputedStyle === 'function' ? getComputedStyle(player) : null;
    const opacity = Number.parseFloat(style?.opacity);
    const visible = !player.hidden
      && style?.display !== 'none'
      && style?.visibility !== 'hidden'
      && style?.visibility !== 'collapse'
      && (!Number.isFinite(opacity) || opacity > 0)
      && Number(playerBounds?.width || 0) > 0
      && Number(playerBounds?.height || 0) > 0;
    const overlapsPanel = visible
      && Number(playerBounds.right) > Number(panelBounds?.left || 0)
      && Number(playerBounds.left) < Number(panelBounds?.right || 0);
    const viewportHeight = Number(
      (typeof window !== 'undefined' && window.innerHeight)
      || (typeof document !== 'undefined' && document.documentElement?.clientHeight)
      || playerBounds?.bottom
      || 0,
    );
    const bottom = overlapsPanel ? Math.max(0, viewportHeight - Number(playerBounds.top || 0)) : 0;
    panel.style.bottom = `${Math.round(bottom)}px`;
  };
  update();
  if (typeof ResizeObserver !== 'function') return { disconnect() {}, refresh: update };
  const observer = new ResizeObserver(update);
  observer.observe(player);
  return { disconnect: () => observer.disconnect(), refresh: update };
}

function positionGalleryAnchoredSurface(surface, anchor, align = 'right') {
  if (!surface || !anchor?.getBoundingClientRect) return;
  // A phone shows the artist's information as a sheet of its own, not at the "i".
  if (surface.matches?.('.artist-info-overlay') && typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) {
    placeGalleryAnchoredSurface(surface, anchor, align);
    return;
  }
  const place = () => {
    placeGalleryAnchoredSurface(surface, anchor, align);
    const active = galleryMainSurfaceController?.current?.();
    if (active?.surface === surface && keepsGalleryArtistInfoResizeFit(active)) {
      constrainGalleryArtistInfoSurface(surface, anchor, getGalleryArtistInfoViewportBottom());
    }
  };
  if (typeof syncTriggerAnchor === 'function') syncTriggerAnchor(surface, anchor, { place });
  else place();
}

function placeGalleryAnchoredSurface(surface, anchor, align) {
  if (surface.matches?.('.artist-info-overlay') && typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) {
    ['top', 'left', 'right', 'max-width', '--artist-info-panel-max-height', '--artist-info-body-max-height']
      .forEach(name => surface.style.removeProperty(name));
    return;
  }
  const rect = anchor.getBoundingClientRect();
  surface.dataset.anchorEnvelope = align;
  surface.style.top = `${Math.round(rect.bottom - 1)}px`;
  if (align === 'left') {
    // The gallery's own bar: the page keeps other bars, and a hidden one has no place.
    const galleryLeft = document.querySelector('[data-gallery-bar-instance="gallery"]')?.getBoundingClientRect().left ?? rect.left;
    const left = Math.max(12, Math.round(galleryLeft));
    surface.style.maxWidth = `${Math.max(0, window.innerWidth - left - Math.min(left, 24))}px`;
    surface.style.left = `${left}px`;
    surface.style.right = 'auto';
  } else {
    surface.style.right = `${Math.max(12, Math.round(window.innerWidth - rect.right))}px`;
    surface.style.left = 'auto';
  }
}

function resolveCurrentGalleryAnchor(anchor, sectionKey = '') {
  if (!anchor || anchor.isConnected !== false) return anchor;
  const resolvedSectionKey = sectionKey
    || anchor.closest?.('[data-virtual-section-key]')?.dataset.virtualSectionKey;
  if (!resolvedSectionKey) return anchor;
  const section = Array.from(document.querySelectorAll?.('[data-virtual-section-key]') || [])
    .find(candidate => candidate.dataset.virtualSectionKey === resolvedSectionKey);
  return section?.querySelector?.('[data-artist-info-trigger]') || anchor;
}

function resolveVisibleGalleryArtistInfoAnchor(active, scroll) {
  if (!active?.key?.startsWith?.('artist:')) return active?.anchor || null;
  const artist = active.key.slice('artist:'.length);
  const resolved = resolveCurrentGalleryAnchor(active.anchor, active.anchorSectionKey);
  const candidates = [resolved, ...Array.from(document.querySelectorAll?.('[data-artist-info-trigger]') || [])]
    .filter((candidate, index, all) => all.indexOf(candidate) === index
      && String(candidate?.dataset?.artist || '') === artist
      && isGalleryArtistInfoAnchorVisible(candidate, scroll));
  return candidates.find(candidate => candidate.closest?.('.family-artist-header'))
    || candidates[0]
    || null;
}

// The open panel belongs to the "i" now on the page: the one before it closes its state, the next one takes it.
function moveGalleryArtistInfoAnchor(active, anchor) {
  if (!anchor || anchor === active.anchor) return false;
  active.anchor?.setAttribute?.('aria-expanded', 'false');
  anchor.setAttribute?.('aria-expanded', 'true');
  active.anchor = anchor;
  return true;
}

// Called by the grid after it has drawn its rows. A row drawn again brings a new "i", closed, and the open panel
// would be joined to none until the next scroll or resize. With no panel open, or its "i" still on the page,
// nothing is read. A panel whose artist has no "i" left on screen stays with the scroll and resize handlers.
function keepGalleryArtistInfoAnchorAfterRedraw() {
  const active = galleryMainSurfaceController?.current?.();
  if (!active?.key?.startsWith?.('artist:') || active.anchor?.isConnected !== false) return;
  const anchor = resolveVisibleGalleryArtistInfoAnchor(active, document.getElementById('albums-scroll'));
  if (moveGalleryArtistInfoAnchor(active, anchor)) positionGalleryAnchoredSurface(active.surface, anchor, 'left');
}

function isGalleryAnchorVisible(anchor, scroll) {
  if (!anchor || anchor.isConnected === false) return false;
  const bounds = anchor?.getBoundingClientRect?.();
  if (!bounds) return false;
  const viewport = scroll?.getBoundingClientRect?.();
  const top = Number(viewport?.top || 0);
  const windowBottom = Number(window.innerHeight);
  const bottom = Math.min(
    Number(viewport?.bottom || (Number.isFinite(windowBottom) ? windowBottom : Number.POSITIVE_INFINITY)),
    Number.isFinite(windowBottom) ? windowBottom : Number.POSITIVE_INFINITY,
  );
  return Number(bounds.bottom) > top && Number(bounds.top) < bottom;
}

function isGalleryArtistInfoAnchorVisible(anchor, scroll) {
  if (anchor?.closest?.('[data-gallery-bar-instance="gallery"]')) {
    const bounds = anchor.getBoundingClientRect?.();
    return Boolean(bounds) && Number(bounds.bottom) > 0 && Number(bounds.top) < window.innerHeight
      && galleryArtistSectionsRemainInView(anchor.dataset?.artist, scroll);
  }
  return isGalleryAnchorVisible(anchor, scroll);
}

// The header keeps naming an artist until the next label is completely hidden, by which time
// that artist's albums can all be gone. Its header "i" then no longer stands for anything on
// screen. Without rendered sections (no dividers) the header alone decides.
function galleryArtistSectionsRemainInView(artist, scroll) {
  const sections = artist && scroll?.querySelectorAll
    ? Array.from(scroll.querySelectorAll(`[data-scroll-artist="${cssEscape(artist)}"]`))
      .map(label => label.closest?.('.artist-section') || label)
    : [];
  if (!sections.length) return true;
  const viewportTop = Number(scroll.getBoundingClientRect?.().top || 0);
  return sections.some(section => Number(section.getBoundingClientRect?.().bottom) > viewportTop);
}

function constrainGalleryArtistInfoSurface(surface, anchor, viewportBottom) {
  const body = surface?.querySelector?.('.artist-info-overlay__body');
  const header = surface?.querySelector?.(':scope > header');
  const anchorBounds = anchor?.getBoundingClientRect?.();
  if (!body || !header || !anchorBounds || !Number.isFinite(viewportBottom)) return;
  const panelHeight = Math.max(0, Math.floor(viewportBottom - Number(anchorBounds.bottom)));
  surface.style.setProperty?.('--artist-info-panel-max-height', `${panelHeight}px`);
  const bodyStyle = typeof getComputedStyle === 'function' ? getComputedStyle(body) : null;
  const bodyChrome = ['paddingTop', 'paddingBottom', 'borderTopWidth', 'borderBottomWidth']
    .reduce((total, property) => total + (parseFloat(bodyStyle?.[property]) || 0), 0);
  const available = viewportBottom - Number(anchorBounds.bottom)
    - Number(header.getBoundingClientRect?.().height || 0) - bodyChrome - 2;
  surface.style.setProperty?.('--artist-info-body-max-height', `${Math.max(0, Math.floor(available))}px`);
}

// The artist info panel ends above a visible player.
function getGalleryArtistInfoViewportBottom() {
  const player = document.querySelector('[data-shell-slot="bottom_player"]');
  const playerBounds = player?.getBoundingClientRect?.();
  return player && !player.hidden && Number(playerBounds?.height || 0) > 0
    ? Math.min(window.innerHeight, Number(playerBounds.top))
    : window.innerHeight;
}

function revealGalleryArtistInfoSurface(surface, anchor) {
  if (!surface?.matches?.('.artist-info-overlay')
      || (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout())) return 0;
  const scroll = document.getElementById('albums-scroll');
  if (!scroll) return 0;
  const viewportBottom = getGalleryArtistInfoViewportBottom();
  surface.style?.removeProperty?.('--artist-info-panel-max-height');
  surface.style?.removeProperty?.('--artist-info-body-max-height');
  const requiredOffset = Math.max(0, Math.ceil(Number(surface.getBoundingClientRect?.().bottom || 0) - viewportBottom));
  const anchorBounds = anchor?.getBoundingClientRect?.();
  const scrollBounds = scroll.getBoundingClientRect?.();
  const maximumOffset = anchorBounds && scrollBounds
    ? Math.max(0, Math.floor(Number(anchorBounds.top) - Number(scrollBounds.top)))
    : requiredOffset;
  const offset = Math.min(requiredOffset, maximumOffset);
  if (!offset) {
    scroll.style?.removeProperty?.('--artist-info-reveal-space');
    if (Number(surface.getBoundingClientRect?.().bottom || 0) > viewportBottom) {
      constrainGalleryArtistInfoSurface(surface, anchor, viewportBottom);
    }
    return 0;
  }
  const currentRevealSpace = parseFloat(scroll.style?.getPropertyValue?.('--artist-info-reveal-space')) || 0;
  const remainingScroll = Math.max(0,
    Number(scroll.scrollHeight || 0) - Number(scroll.clientHeight || 0)
    - Number(scroll.scrollTop || 0) - currentRevealSpace);
  const revealSpace = Math.max(0, offset - remainingScroll);
  if (revealSpace) scroll.style?.setProperty?.('--artist-info-reveal-space', `${Math.ceil(revealSpace)}px`);
  else scroll.style?.removeProperty?.('--artist-info-reveal-space');
  scroll.scrollTop += offset;
  // The scroll event this reveal causes is not the user moving the gallery: it keeps the open-time fit.
  const opening = galleryMainSurfaceController?.current?.();
  if (opening?.surface === surface) opening.revealScrollTop = scroll.scrollTop;
  positionGalleryAnchoredSurface(surface, anchor, 'left');
  requestAnimationFrame(() => {
    const active = galleryMainSurfaceController?.current?.();
    const currentAnchor = resolveCurrentGalleryAnchor(anchor, active?.anchorSectionKey);
    if (active?.surface === surface) active.anchor = currentAnchor;
    positionGalleryAnchoredSurface(surface, currentAnchor, 'left');
    if (Number(surface.getBoundingClientRect?.().bottom || 0) > viewportBottom) {
      constrainGalleryArtistInfoSurface(surface, currentAnchor, viewportBottom);
    }
  });
  return offset;
}

// How often the user has scrolled the gallery; the gallery's own scrolls, as when it draws its rows anew, do not count.
function galleryUserScrolls() {
  return typeof virtualGrid !== 'undefined' ? virtualGrid?.getUserScrollIntentGeneration?.() : undefined;
}

// After a change of the window the gallery draws its rows anew, which moves the "i" and can scroll the gallery: until
// the user scrolls it, the panel is fitted above the player wherever its "i" then stands.
function keepsGalleryArtistInfoResizeFit(active) {
  return Number.isSafeInteger(active?.resizedAtScroll) && active.resizedAtScroll === galleryUserScrolls();
}

// The window changed with the artist's panel open. The panel stays open with what it shows, read where it was read:
// the phone's sheet on a phone-wide window, at the artist's "i" on a wider one, fitted above the player where it hangs.
// The gallery is not scrolled for it. It closes only on a wide window with no "i" of its artist on screen.
function keepGalleryArtistInfoThroughResize({ layoutChanged = false } = {}) {
  const active = galleryMainSurfaceController?.current?.();
  if (!active?.surface?.matches?.('.artist-info-overlay')) return;
  const { surface } = active;
  const mobile = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  const sheets = typeof syncMobileArtistInfoDialog === 'function';
  // Crossing between the phone and the wide layout draws the gallery anew; that change calls this once it has.
  if (sheets && !layoutChanged && surface.classList.contains('is-mobile-artist-dialog') !== mobile) return;
  const body = surface.querySelector?.('.artist-info-overlay__body');
  const read = Number(body?.scrollTop || 0);
  if (sheets) syncMobileArtistInfoDialog(surface, true);
  active.resizedAtScroll = mobile ? undefined : galleryUserScrolls();
  if (mobile) {
    // A sheet hangs from no trigger: the join to the "i" goes, and the panel stays the open one.
    if (surface.classList.contains('trigger-anchor-surface') && typeof clearTriggerAnchor === 'function') {
      clearTriggerAnchor(surface);
      activateGalleryMainTriggerSurface(surface, active.anchor);
    }
    placeGalleryAnchoredSurface(surface, active.anchor, 'left');
  } else {
    const anchor = resolveVisibleGalleryArtistInfoAnchor(active, document.getElementById('albums-scroll'));
    if (!anchor || anchor.isConnected === false) {
      closeGalleryMainSurface(false);
      return;
    }
    moveGalleryArtistInfoAnchor(active, anchor);
    surface.style.removeProperty('--artist-info-panel-max-height');
    surface.style.removeProperty('--artist-info-body-max-height');
    positionGalleryAnchoredSurface(surface, active.anchor, 'left');
    const viewportBottom = getGalleryArtistInfoViewportBottom();
    if (Number(surface.getBoundingClientRect().bottom) > viewportBottom) {
      constrainGalleryArtistInfoSurface(surface, active.anchor, viewportBottom);
    }
  }
  if (body && body.scrollTop !== read) body.scrollTop = read;
}

function positionArtistFamilyPanelEnvelope(panel, anchor) {
  if (!panel || !anchor?.getBoundingClientRect) return;
  const place = () => placeArtistFamilyPanelEnvelope(panel, anchor);
  if (typeof syncTriggerAnchor === 'function') syncTriggerAnchor(panel, anchor, { place });
  else place();
  galleryFamilyPanelObserver?.refresh?.();
}

function placeArtistFamilyPanelEnvelope(panel, anchor) {
  const rect = anchor.getBoundingClientRect();
  const bar = anchor.closest?.('.gallery-bar');
  const mobile = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  const panelTop = mobile ? rect.bottom - 1 : bar?.getBoundingClientRect?.().bottom;
  if (Number.isFinite(panelTop)) panel.style.top = `${Math.round(panelTop)}px`;
  panel.dataset.anchorEnvelope = 'right';
}

function positionSearchSuggestionsSurface(surface) {
  if (!surface?.style) return;
  const input = document.getElementById('search-input');
  if (!input?.getBoundingClientRect) return;
  const control = input.closest?.('.search-field-control') || input;
  if (surface.parentElement !== document.body) document.body.appendChild(surface);
  const place = () => placeSearchSuggestionsSurface(surface, control);
  if (typeof followTrigger === 'function') followTrigger(surface, control, place);
  else place();
}

function placeSearchSuggestionsSurface(surface, control) {
  const rect = control.getBoundingClientRect();
  if (typeof getComputedStyle === 'function') {
    const style = getComputedStyle(control);
    surface.style.setProperty('--search-joined-focus', style.getPropertyValue('--search-field-focus').trim() || style.borderColor);
    surface.style.setProperty('--search-joined-background', style.backgroundColor);
  }
  surface.style.position = 'fixed';
  surface.style.top = `${Math.round(rect.bottom - 1)}px`;
  surface.style.left = `${Math.round(rect.left)}px`;
  surface.style.right = 'auto';
  surface.style.width = `${Math.round(rect.width)}px`;
}

function focusGalleryMainSurface(surface) {
  if (!surface) return null;
  const target = surface.querySelector?.('button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])') || surface;
  if (target === surface) surface.tabIndex = -1;
  target.focus?.({ preventScroll: true });
  return target;
}

function shouldFocusGalleryMainSurface(key) {
  return key !== 'search-suggestions';
}

let galleryMainSurfaceController = null;
let galleryMainScrollFrame = 0;
let galleryFamilyPanelObserver = null;
let galleryFamilyDragHandlersBound = false;

function galleryMainGroupLists() {
  const primary = Array.isArray(state.view.primary_artist_groups) ? state.view.primary_artist_groups : [];
  const family = Array.isArray(state.view.family_artist_groups) ? state.view.family_artist_groups : [];
  const fallback = Array.isArray(state.view.artist_groups) ? state.view.artist_groups : [];
  return primary.length || family.length ? [primary, family] : [fallback];
}

function getGalleryMainGroups() {
  const [first, second] = galleryMainGroupLists();
  return second ? [...first, ...second] : first;
}

// First loaded group per artist label, rebuilt only when the view or one of its
// group lists is replaced or resized, so hover and focus prefetches stay
// constant work. A hit is rechecked in place because groups can be replaced
// inside an unchanged list.
let galleryMainGroupIndex = null;

function galleryMainGroupIndexToken() {
  const view = state.view;
  return [
    view,
    view.primary_artist_groups, view.primary_artist_groups?.length,
    view.family_artist_groups, view.family_artist_groups?.length,
    view.artist_groups, view.artist_groups?.length,
  ];
}

function indexGalleryMainGroups() {
  const byArtist = new Map();
  for (const list of galleryMainGroupLists()) {
    list.forEach((group, position) => {
      const artist = String(group.artist_display || group.artist || '');
      if (!byArtist.has(artist)) byArtist.set(artist, { group, list, position });
    });
  }
  return byArtist;
}

function findGalleryMainGroup(artist) {
  const token = galleryMainGroupIndexToken();
  const current = galleryMainGroupIndex?.token.every((part, index) => part === token[index]);
  let entry = current ? galleryMainGroupIndex.byArtist.get(artist) : null;
  if (entry === null || (entry && entry.list[entry.position] !== entry.group)) {
    galleryMainGroupIndex = { token, byArtist: indexGalleryMainGroups() };
    entry = galleryMainGroupIndex.byArtist.get(artist);
  }
  return entry?.group;
}

function galleryMainGroupArtist(group = {}) {
  return String(group.artist_display || group.artist || '').trim();
}

function getGalleryFamilyPanelGroups() {
  const primaryArtist = String(state.view.selected_artist || '').trim();
  if (!primaryArtist) return [];
  const relatedArtists = Array.isArray(state.view.related_artists)
    ? state.view.related_artists.map((artist) => String(artist || '').trim()).filter(Boolean)
    : [];
  const cacheState = typeof getRelatedFilterCacheState === 'function'
    ? getRelatedFilterCacheState()
    : state.gallery;
  const cacheMatchesView = cacheState
    && String(cacheState.relatedFilterBaseArtist || '') === primaryArtist
    && String(cacheState.relatedFilterBaseQuery || '') === String(state.view.query || '');
  const cachedGroups = cacheMatchesView
    ? [
      ...(Array.isArray(cacheState.relatedFilterBasePrimaryGroups) ? cacheState.relatedFilterBasePrimaryGroups : []),
      ...(Array.isArray(cacheState.relatedFilterBaseFamilyGroups) ? cacheState.relatedFilterBaseFamilyGroups : []),
      ...(Array.isArray(cacheState.relatedFilterDefaultPrimaryGroups) ? cacheState.relatedFilterDefaultPrimaryGroups : []),
      ...(Array.isArray(cacheState.relatedFilterDefaultFamilyGroups) ? cacheState.relatedFilterDefaultFamilyGroups : []),
    ]
    : [];
  const baseGroups = [
    ...(state.view.related_filter_base_primary_groups || []),
    ...(state.view.related_filter_base_family_groups || []),
  ];
  const candidates = baseGroups.length ? [...baseGroups, ...getGalleryMainGroups()] : [...cachedGroups, ...getGalleryMainGroups()];
  const fallbackArtists = getGalleryMainGroups().map((group) => galleryMainGroupArtist(group)).filter(Boolean);
  const familyArtists = relatedArtists.length ? relatedArtists : fallbackArtists;
  // A person the library has no artist of has no albums of their own to select: only their bands.
  const person = typeof galleryArtistFamily === 'function' && galleryArtistFamily()?.person === true;
  const names = [...(person ? [] : [primaryArtist]), ...familyArtists.filter((artist) => artist !== primaryArtist)];
  const resolvedGroups = names.map((artist) => {
    const exactGroup = candidates.reduce((best, group) => {
      if (galleryMainGroupArtist(group) !== artist || !(group.albums?.length > 0)) return best;
      return !best || group.albums.length > (best.albums?.length || 0) ? group : best;
    }, null);
    if (exactGroup) return exactGroup;
    const matchingArtist = new Set([artist]);
    const aliasGroup = candidates.reduce((best, group) => {
      const matches = galleryMainGroupArtist(group) === artist || (
        typeof groupMatchesRelatedArtists === 'function'
        && groupMatchesRelatedArtists(group, matchingArtist)
      );
      if (!matches) return best;
      return !best || (group.albums?.length || 0) > (best.albums?.length || 0) ? group : best;
    }, null);
    return aliasGroup || { artist, artist_display: artist, albums: [] };
  });
  return resolvedGroups.filter((group, index) => (
    resolvedGroups.findIndex((candidate) => galleryMainGroupArtist(candidate) === galleryMainGroupArtist(group)) === index
  ));
}

function hasGalleryArtistFamily() {
  const primaryArtist = String(state.view.selected_artist || '').trim();
  return Boolean(primaryArtist && getGalleryFamilyPanelGroups().length > 1);
}

function getGalleryMainContextSections() {
  const sections = typeof virtualGrid !== 'undefined' && Array.isArray(virtualGrid?.sections)
    ? virtualGrid.sections
    : [];
  const scroll = document.getElementById('albums-scroll');
  const labelBottoms = new Map();
  const pinching = typeof virtualGrid !== 'undefined' && Boolean(virtualGrid?._pinchPreview);
  if (scroll) {
    const viewportTop = scroll.getBoundingClientRect().top;
    document.querySelectorAll('[data-scroll-artist]').forEach(section => {
      const label = section.querySelector('.artist-name');
      if (label) labelBottoms.set(String(section.dataset.scrollArtist || '').trim(),
        label.getBoundingClientRect().bottom - viewportTop + scroll.scrollTop);
    });
  }
  return sections.filter((section) => section?.kind === 'artist' || section?.group).map((section) => ({
    artist: galleryMainGroupArtist(section.group),
    albumCount: Array.isArray(section.group?.albums) ? section.group.albums.length : 0,
    artist_musicbrainz: section.group?.artist_musicbrainz || null,
    top: Number(section.top || 0),
    // While pinching, transformed DOM labels and settled tops describe other layouts.
    labelBottom: (pinching ? virtualGrid.pinchContextLabelBottom?.(section) : null)
      ?? labelBottoms.get(galleryMainGroupArtist(section.group))
      ?? Number(section.top || 0) + Number(virtualGrid?.sectionHeaderHeight || 0),
  })).filter((section) => section.artist);
}

function syncGalleryFamilySelection(mainState, view = {}) {
  const related = (view.related_filter_artists || []).map(artist => String(artist).trim()).filter(Boolean);
  const primary = String(view.selected_artist || '').trim();
  mainState.familyArtists = [...new Set([
    ...(view.primary_filter_active && primary ? [primary] : []), ...related,
  ])];
  if (mainState.familyArtists.length) mainState.familySelectionExplicit = true;
  else delete mainState.familySelectionExplicit;
}

function ensureGalleryMainState() {
  if (state.gallery.mainState) return state.gallery.mainState;
  const visible = new Set(state.view.visible_library_categories || ['main_library', 'new_arrivals', 'hoard']);
  state.gallery.mainState = createGalleryMainState({
    sources: { main_library: visible.has('main_library'), new_arrivals: visible.has('new_arrivals'), hoard: visible.has('hoard') },
    view: state.view.gallery_display_mode,
  });
  syncGalleryFamilySelection(state.gallery.mainState, state.view);
  return state.gallery.mainState;
}

function cacheGallerySourceTotals(categories, payload) {
  if (typeof state === 'undefined' || !state?.gallery) return false;
  const artistCount = Number(payload?.artist_count ?? payload?.artistCount);
  const albumCount = Number(payload?.album_count ?? payload?.albumCount);
  if (!Number.isFinite(artistCount) || !Number.isFinite(albumCount)) return false;
  state.gallery.sourceTotalsByScope ||= {};
  state.gallery.sourceTotalsByScope[gallerySourceScopeKey(categories)] = { artistCount, albumCount };
  return true;
}

function cacheCurrentGallerySourceTotals() {
  if (typeof state === 'undefined' || !state?.view) return false;
  const categories = state.view.loaded_library_categories || state.view.visible_library_categories;
  if (!Array.isArray(categories)) return false;
  return cacheGallerySourceTotals(categories, state.view);
}

// While a source combination's totals are not yet published, ask again after 1 s, doubling to 4 s, six times at most.
const PENDING_SOURCE_TOTALS_RETRY_DELAYS_MS = [1000, 2000, 4000, 4000, 4000, 4000];
let pendingSourceTotalsRetry = null;

// One armed retry. Only a retry continues the bounded wait at one inventory revision; a new revision starts it again.
function schedulePendingSourceTotalsRetry(revision) {
  if (pendingSourceTotalsRetry?.timer) return;
  const attempt = pendingSourceTotalsRetry?.revision === revision ? pendingSourceTotalsRetry.attempt + 1 : 0;
  const delay = PENDING_SOURCE_TOTALS_RETRY_DELAYS_MS[attempt];
  if (delay === undefined) return;
  const entry = { revision, attempt, timer: 0 };
  entry.timer = scheduleBrowserTimeout(() => {
    entry.timer = 0;
    return prefetchGallerySourceTotalsForAllScopes();
  }, delay);
  pendingSourceTotalsRetry = entry;
}

function settlePendingSourceTotalsRetry() {
  if (pendingSourceTotalsRetry?.timer && typeof clearBrowserTimeout === 'function') {
    clearBrowserTimeout(pendingSourceTotalsRetry.timer);
  }
  pendingSourceTotalsRetry = null;
}

async function prefetchGallerySourceTotalsForAllScopes() {
  if (typeof state === 'undefined' || !state?.gallery || !state?.view
    || typeof fetch !== 'function') return false;
  const currentRevision = Number(
    state.status?.inventory_mutation_revision ?? state.view?.inventory_mutation_revision ?? 0,
  );
  if (Number.isSafeInteger(state.gallery.sourceTotalsRevision)
    && state.gallery.sourceTotalsRevision !== currentRevision) {
    state.gallery.sourceTotalsByScope = {};
  }
  cacheCurrentGallerySourceTotals();
  const expectedKeys = [
    '', 'hoard', 'hoard|main_library', 'hoard|main_library|new_arrivals',
    'hoard|new_arrivals', 'main_library', 'main_library|new_arrivals', 'new_arrivals',
  ];
  if (state.gallery.sourceTotalsRevision === currentRevision
    && expectedKeys.every(key => state.gallery.sourceTotalsByScope?.[key])) return true;
  if (state.gallery.pendingSourceTotalsRequest) return state.gallery.pendingSourceTotalsRequest;
  const request = (async () => {
    try {
      const response = await fetch('/home-data?source_totals=1', {
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) return false;
      const payload = await response.json();
      const received = payload?.source_totals_by_scope;
      const pending = (Array.isArray(payload?.pending_source_scopes) ? payload.pending_source_scopes : []).map(String);
      const responseRevision = Number(payload?.inventory_mutation_revision);
      const latestRevision = Number(
        state.status?.inventory_mutation_revision ?? state.view?.inventory_mutation_revision ?? 0,
      );
      if (!Number.isSafeInteger(responseRevision) || responseRevision !== latestRevision
        || !received || !expectedKeys.every((key) => {
        const total = received[key];
        return pending.includes(key) || (Number.isFinite(Number(total?.artist_count))
          && Number.isFinite(Number(total?.album_count)));
      })) return false;
      // A pending scope keeps the current counts until its totals are published; then the final numbers show.
      state.gallery.sourceTotalsByScope = Object.fromEntries(expectedKeys
        .filter(key => !pending.includes(key))
        .map((key) => [key, {
          artistCount: Number(received[key].artist_count),
          albumCount: Number(received[key].album_count),
        }]));
      state.gallery.sourceTotalsRevision = responseRevision;
      applyGallerySourceTotalsSummary();
      if (pending.length) schedulePendingSourceTotalsRetry(responseRevision);
      else settlePendingSourceTotalsRetry();
      return true;
    } catch {
      return false;
    } finally {
      if (state.gallery.pendingSourceTotalsRequest === request) {
        state.gallery.pendingSourceTotalsRequest = null;
      }
    }
  })();
  state.gallery.pendingSourceTotalsRequest = request;
  return request;
}

function syncGalleryMainStateFromView(previousView = {}, nextView = {}) {
  const mainState = ensureGalleryMainState();
  const selectionChanged = String(previousView.selected_artist || '') !== String(nextView.selected_artist || '');
  if (selectionChanged) {
    syncGalleryFamilySelection(mainState, nextView);
  }
  state.gallery.mainState = mainState;
}

// An address naming no source shows the Sources selection the account saved. A page opened from the app's copy
// applies it again once the saved preferences are read anew (bootstrap-init.js). True when the selection changed.
function applySavedGallerySources(url = new URL(window.location.href)) {
  const saved = window.AlbumHavenDevicePreferences?.read('gallerySources', null);
  if (!saved || url.searchParams.getAll('category').length) return false;
  const mainState = ensureGalleryMainState();
  const sources = { main_library: true, new_arrivals: true, hoard: true, ...saved };
  if (['main_library', 'new_arrivals', 'hoard'].every(source => mainState.sources?.[source] === sources[source])) return false;
  mainState.sources = sources;
  return true;
}

function syncGalleryMainStateFromLocation(viewUrl) {
  const url = new URL(viewUrl || window.location.href, window.location.href);
  const categories = url.searchParams.getAll('category');
  const visible = new Set(categories.length ? categories : ['main_library', 'new_arrivals', 'hoard']);
  const mainState = ensureGalleryMainState();
  mainState.sources = { main_library: visible.has('main_library'), new_arrivals: visible.has('new_arrivals'), hoard: visible.has('hoard') };
  mainState.view = normalizeGalleryView(url.searchParams.get('gallery_display')
    || (viewUrl ? 'cards' : state.gallery.displayPreferences?.defaultGalleryDisplayMode) || 'cards');
  if (!categories.length) applySavedGallerySources(url);
  syncGalleryFamilySelection(mainState, {
    selected_artist: url.searchParams.get('artist'),
    related_filter_artists: url.searchParams.getAll('related_artist'),
    primary_filter_active: url.searchParams.get('primary_filter') === '1',
  });
  state.gallery.mainState = mainState;
}

function getFilteredGalleryMainModel() {
  const filterState = ensureGalleryMainState();
  const filter = groups => filterGalleryModel({ groups: groups || [], filterState }).groups;
  // Selection refers to original artist identities, never synthesized display names.
  const selectedArtist = String(state.view.selected_artist || '').trim();
  const panelSelection = selectedArtist && (filterState.familySelectionExplicit === true
    || filterState.familyArtists?.length > 0 || state.view.related_filter_artists?.length > 0
    || state.view.primary_filter_active);
  // A primary-only server view may omit family albums already available to the panel.
  const panelGroups = panelSelection ? getGalleryFamilyPanelGroups() : null;
  const primary = filter(panelGroups
    ? panelGroups.filter(group => galleryMainGroupArtist(group) === selectedArtist)
    : state.view.primary_artist_groups);
  const family = filter(panelGroups
    ? panelGroups.filter(group => galleryMainGroupArtist(group) !== selectedArtist)
    : state.view.family_artist_groups);
  const display = typeof buildSelectedArtistDisplayGroups === 'function'
    ? buildSelectedArtistDisplayGroups(primary, family, state.view.selected_artist)
    : { primaryGroups: primary, familyGroups: family };
  const fallbackGroups = filter(panelGroups || state.view.artist_groups);
  const chronological = String(state.view.selected_artist_family_display_mode
    ?? state.view.artist_page?.family_display_mode ?? 'grouped') === 'chronological';
  const primaryGroups = chronological ? [] : display.primaryGroups;
  const familyGroups = chronological ? [] : display.familyGroups;
  const sourceGroups = primaryGroups.length || familyGroups.length
    ? [...primaryGroups, ...familyGroups] : fallbackGroups;
  const groups = typeof buildDisplayGroups === 'function' ? buildDisplayGroups(sourceGroups) : sourceGroups;
  return {
    primaryGroups, familyGroups, fallbackGroups, groups,
    totals: {
      artistCount: groups.length,
      albumCount: groups.reduce((total, group) => total + group.albums.length, 0),
    },
  };
}

function getGalleryFamilyPanelModel() {
  const mainState = ensureGalleryMainState();
  return filterGalleryModel({
    groups: getGalleryFamilyPanelGroups(),
    filterState: {
      ...mainState,
      hiddenAlbumTypes: [],
      familyArtists: [],
      familySelectionExplicit: false,
    },
  });
}

const galleryMainSurfaceCloseCallbacks = new WeakMap();

function closeGalleryMainSurface(returnFocus = true, { immediate = false, reason = '' } = {}) {
  const active = galleryMainSurfaceController?.current?.();
  if (!active) return false;
  active.closedReason = reason;
  if (!immediate && active.surface.classList?.contains?.('is-mobile-artist-dialog') && typeof runBottomSheetExit === 'function'
      && runBottomSheetExit(active.surface, () => {
        if (galleryMainSurfaceController.current?.() === active) closeGalleryMainSurface(returnFocus, { immediate: true, reason });
      }, { backdrop: document.querySelector?.('.mobile-artist-info-backdrop') })) return true;
  const slidingPanel = active.surface.matches?.('.artist-family-panel, .mobile-settings-drawer') === true;
  if (active.surface.matches?.('.artist-info-overlay')) {
    document.getElementById('albums-scroll')?.style?.removeProperty?.('--artist-info-reveal-space');
    if (typeof syncMobileArtistInfoDialog === 'function') syncMobileArtistInfoDialog(active.surface, false);
  }
  if (active.key === 'search-suggestions' && state.ui) {
    state.ui.recentSearchPopoverOpen = false;
    state.ui.recentSearchActiveIndex = -1;
    active.anchor?.removeAttribute?.('aria-activedescendant');
  }
  active.surface.classList?.remove?.('is-open');
  active.surface.setAttribute?.('aria-hidden', 'true');
  active.anchor?.setAttribute?.('aria-expanded', 'false');
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(active.surface);
  const closed = galleryMainSurfaceController.close(active.key === 'search-suggestions' ? false : returnFocus);
  if (immediate || !slidingPanel || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
    active.surface.hidden = true;
  } else {
    let finished = false;
    let timeout;
    const cancel = () => {
      finished = true;
      active.surface.removeEventListener?.('transitionend', finish);
      window.clearTimeout?.(timeout);
      galleryMainSurfaceCloseCallbacks.delete(active.surface);
    };
    const finish = () => {
      if (finished) return;
      cancel();
      if (!active.surface.classList?.contains?.('is-open')) active.surface.hidden = true;
    };
    galleryMainSurfaceCloseCallbacks.set(active.surface, cancel);
    active.surface.addEventListener?.('transitionend', finish, { once: true });
    timeout = window.setTimeout?.(finish, 260);
  }
  return closed;
}

function getGalleryFamilyContextKey(view = state.view) {
  return JSON.stringify([
    String(view.selected_artist || '').trim(), String(view.query || '').trim(),
    String(view.gallery_scope || 'all'), String(view.surface?.active || 'albums'),
  ]);
}

// The open surface among those placed at triggers: opening another one closes it.
function activateGalleryMainTriggerSurface(surface, anchor) {
  if (typeof activateTriggerSurface === 'function') activateTriggerSurface(surface, () => {
    if (galleryMainSurfaceController.current()?.surface === surface) closeGalleryMainSurface(false);
  }, { anchor });
}

function openGalleryMainSurface(key, anchor, surface, align = 'right') {
  if (!anchor || !surface) return false;
  if (surface.matches?.('.gallery-anchored-menu') && surface.parentElement !== document.body) {
    document.body.appendChild(surface);
  }
  if (!galleryMainSurfaceController) galleryMainSurfaceController = createAnchoredSurfaceController();
  const previous = galleryMainSurfaceController.current();
  if (previous?.key === key) {
    closeGalleryMainSurface(true);
    return false;
  }
  if (key === 'sources') hydrateDeferredNonAlbumTracksForAlbumTypes();
  if (previous) closeGalleryMainSurface(false, { immediate: true });
  galleryMainSurfaceCloseCallbacks.get(surface)?.();
  activateGalleryMainTriggerSurface(surface, anchor);
  galleryMainSurfaceController.activate({ key, anchor, surface,
    anchorSectionKey: anchor.closest?.('[data-virtual-section-key]')?.dataset.virtualSectionKey || null,
    familyContextKey: key === 'artist-family' ? getGalleryFamilyContextKey() : null,
    openingQuery: String((typeof state === 'undefined' ? '' : state.view?.query) || '').trim() });
  anchor.setAttribute('aria-expanded', 'true');
  surface.hidden = false;
  if (surface.matches?.('.artist-family-panel, .mobile-settings-drawer')) {
    surface.classList?.remove?.('is-open');
    void surface.offsetWidth;
  }
  surface.classList?.add?.('is-open');
  surface.setAttribute?.('aria-hidden', 'false');
  if (surface.matches?.('.mobile-settings-drawer')) {
    surface.style.top = `${Math.max(0, Math.round(document.querySelector('#app-shell .app-bar').getBoundingClientRect().bottom))}px`;
  } else if (surface.matches?.('.gallery-anchored-menu, .artist-info-overlay')) {
    positionGalleryAnchoredSurface(surface, anchor, align);
    if (surface.matches?.('.artist-info-overlay')) revealGalleryArtistInfoSurface(surface, anchor);
  }
  if (surface.matches?.('.artist-family-panel')) positionArtistFamilyPanelEnvelope(surface, anchor);
  if (surface.matches?.('.artist-info-overlay') && typeof syncMobileArtistInfoDialog === 'function') syncMobileArtistInfoDialog(surface, true);
  if (shouldFocusGalleryMainSurface(key)) focusGalleryMainSurface(surface);
  return true;
}

// The shared indicator dot marks the Sources button while the source filter hides any source.
function syncGallerySourcesIndicator(mainState) {
  const button = document.getElementById?.('gallery-sources-button');
  if (!button) return;
  if (activeGallerySourceCategories(mainState).length < 3) {
    button.setAttribute('data-indicator', 'dot');
    button.setAttribute('aria-description', 'Some sources hidden');
  } else {
    button.removeAttribute('data-indicator');
    button.removeAttribute('aria-description');
  }
}

// The type rows follow the loaded view while their menu is open: closed, nothing reads the albums for them. They are
// made before the menu opens, so it is placed at the height it has.
function syncGalleryAlbumTypeControls(mainState, { opening = false } = {}) {
  const menu = document.getElementById?.('gallery-album-types-menu');
  if (!menu || (menu.hidden !== false && !opening)) return;
  syncGalleryAlbumTypeRows(menu.querySelector('[data-gallery-album-type-list]'), galleryAlbumsInGroups(
    state.view.primary_artist_groups, state.view.family_artist_groups, state.view.artist_groups,
  ), mainState.hiddenAlbumTypes);
  menu.querySelector('[data-gallery-customize]').hidden = !showsGalleryAlbumSections(state.view)
    || !galleryArtistSections(state.view) || Boolean(state.view.initial_view_partial);
}

function updateGalleryMainControls() {
  const mainState = ensureGalleryMainState();
  mainState.view = normalizeGalleryView(mainState.view);
  state.view.gallery_display_mode = normalizeGalleryView(state.view.gallery_display_mode);
  const rowChoice = document.querySelector('[data-gallery-view-choice="list"]');
  if (rowChoice) rowChoice.hidden = Number(window.innerWidth) > 900;
  const hasSelectedArtist = Boolean(String(state.view.selected_artist || '').trim());
  const familyTrigger = document.querySelector('[data-gallery-bar-action="artist-family"]');
  if (familyTrigger) familyTrigger.hidden = !hasSelectedArtist;
  if (!hasSelectedArtist && galleryMainSurfaceController?.current?.()?.key === 'artist-family') {
    closeGalleryMainSurface(false);
  }
  // The compact family count is independent of the deferred track payload.
  if (hasSelectedArtist || String(state.view.query || '').trim() || galleryMainSurfaceController?.current?.()?.key === 'album-types'
      || document.getElementById?.('gallery-album-types-menu')?.hidden === false) {
    hydrateDeferredNonAlbumTracksForAlbumTypes();
  }
  document.querySelectorAll('[data-gallery-source]').forEach((button) => {
    button.setAttribute('aria-checked', mainState.sources[button.dataset.gallerySource] === false ? 'false' : 'true');
  });
  syncGallerySourcesIndicator(mainState);
  syncGalleryAlbumTypeControls(mainState);
  document.querySelectorAll('[data-gallery-featured-on]').forEach((button) => {
    button.setAttribute('aria-pressed', mainState.showFeaturedOn === false ? 'false' : 'true');
    button.disabled = false;
  });
  const splitMode = mainState.splitAlbums;
  // Shown only when the discography in view has a split album, or a non-default position needs undoing.
  const hasSplitAlbums = splitMode !== 'show' || [state.view.primary_artist_groups, state.view.family_artist_groups, state.view.artist_groups]
    .some((groups) => (Array.isArray(groups) ? groups : []).some((group) => (group?.albums || []).some((album) => isGallerySplitAlbum(album))));
  document.querySelectorAll('[data-gallery-split-albums]').forEach((control) => {
    const position = GALLERY_SPLIT_ALBUM_MODES.indexOf(splitMode);
    control.hidden = !hasSplitAlbums;
    control.dataset.switchPosition = String(position);
    control.setAttribute('aria-valuenow', String(position));
    control.setAttribute('aria-valuetext', GALLERY_SPLIT_ALBUM_LABELS[splitMode]);
    const label = control.querySelector?.('[data-gallery-split-albums-label]');
    if (label) label.textContent = GALLERY_SPLIT_ALBUM_LABELS[splitMode];
  });
  document.querySelectorAll('[data-gallery-view-choice]').forEach((button) => {
    button.classList.toggle('is-active', button.dataset.galleryViewChoice === mainState.view);
  });
  const preferenceArtist = typeof getCurrentGalleryPreferenceArtist === 'function'
    ? getCurrentGalleryPreferenceArtist()
    : String(state.view.selected_artist || '').trim();
  document.querySelectorAll('[data-toggle-combine-similar-artists="1"]').forEach((button) => {
    const checked = Boolean(preferenceArtist)
      && typeof getCombineSimilarArtistsPreference === 'function'
      && getCombineSimilarArtistsPreference(preferenceArtist);
    const ariaChecked = checked ? 'true' : 'false';
    if (button.getAttribute('aria-checked') !== ariaChecked) button.setAttribute('aria-checked', ariaChecked);
    button.disabled = !preferenceArtist;
  });
  document.querySelectorAll('[data-toggle-family-all-albums="1"]').forEach((button) => {
    const ariaChecked = typeof getFamilyAllAlbumsPreference === 'function' && getFamilyAllAlbumsPreference() ? 'true' : 'false';
    if (button.getAttribute('aria-checked') !== ariaChecked) button.setAttribute('aria-checked', ariaChecked);
  });
  document.querySelectorAll('[data-open-non-album-tracks]').forEach((button) => {
    // Library-wide Loose Tracks is a navigation destination: always pressable (an empty library shows its empty state).
    const libraryWide = button.dataset.libraryWide === '1';
    const selectedArtist = String(state.view?.selected_artist || '').trim();
    const explicitArtist = Boolean(selectedArtist)
      && String(state.view?.search_context?.selected_artist_source || '').trim() !== 'auto_top_match';
    if (!libraryWide) {
      button.hidden = !explicitArtist;
      if (button.hidden) {
        button.disabled = true;
        button.setAttribute('aria-disabled', 'true');
        button.dataset.searchMatch = 'false';
        button.setAttribute('aria-description', '');
        return;
      }
    }
    const pendingArtist = String(state.ui?.pendingSidebarSelectedArtist || '').trim();
    const artistSelectionPending = Boolean(pendingArtist && pendingArtist !== selectedArtist);
    const artistFamily = !libraryWide && selectedArtist;
    const familyCountReady = artistFamily
      && !artistSelectionPending
      && typeof hasHydratedArtistNonAlbumAvailability === 'function'
      && hasHydratedArtistNonAlbumAvailability();
    const scopePending = libraryWide
      ? !hasHydratedLibraryNonAlbumTracks()
      : Boolean(state.view?.non_album_tracks_deferred);
    const enabled = libraryWide || (artistFamily
      ? familyCountReady && Number(state.view.non_album_track_count) > 0
      : scopePending || getVisibleNonAlbumTracks({ libraryWide }).length > 0);
    button.disabled = !enabled;
    button.setAttribute('aria-disabled', enabled ? 'false' : 'true');
    const matches = !artistFamily
      && typeof hasNonAlbumSearchMatches === 'function'
      && hasNonAlbumSearchMatches({ libraryWide: libraryWide || !selectedArtist });
    button.dataset.searchMatch = String(Boolean(matches));
    button.setAttribute('aria-description', matches ? 'Contains tracks matching your search' : '');
  });
  // Loose Tracks is a row of the Custom Collections tree; that tree's mode buttons carry the same search dot.
  const looseTracksMatches = typeof hasNonAlbumSearchMatches === 'function' && hasNonAlbumSearchMatches({ libraryWide: true });
  document.querySelectorAll(':is(.library-navigation-mode-action, .shell-navigation-compact-action)[data-library-navigation-mode="custom-collections"]').forEach((modeButton) => {
    modeButton.dataset.searchMatch = String(Boolean(looseTracksMatches));
    modeButton.setAttribute('aria-description', looseTracksMatches ? 'Contains tracks matching your search' : '');
  });
  revealHiddenRailForLooseTrackMatches(looseTracksMatches);
  // Owner 2026-12-11: the Artists tree buttons carry the same dot while the search's artist tree has results. It
  // reads the search answer's own tree (artists_sidebar), already in the view: no request, no scan.
  const artistTreeMatches = Boolean(String(state.view?.query || '').trim())
    && Array.isArray(state.view?.artists_sidebar) && state.view.artists_sidebar.length > 0;
  document.querySelectorAll('[data-library-navigation-mode="artists"]').forEach((modeButton) => {
    modeButton.dataset.searchMatch = String(artistTreeMatches);
    modeButton.setAttribute('aria-description', artistTreeMatches ? 'Contains artists matching your search' : '');
  });
  const viewCluster = document.querySelector('[data-gallery-view-cluster]');
  if (viewCluster) {
    const ratedButtons = viewCluster.querySelectorAll('[data-album-top-rated]');
    if (ratedButtons.length) syncAlbumTopRatedButtons(ratedButtons);
    viewCluster.querySelectorAll('[data-gallery-view-choice]').forEach(button => {
      button.dataset.actionValue = button.dataset.galleryViewChoice;
      button.removeAttribute('data-gallery-bar-action');
      button.removeAttribute('data-gallery-bar-action');
    });
    const direction = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout() ? 'down' : 'left';
    if (viewCluster.dataset.unfoldDirection && viewCluster.dataset.unfoldDirection !== direction) {
      UnfoldingActionButton.mount(viewCluster).close();
    }
    UnfoldingActionButton.mount(viewCluster, {
      label: 'Gallery view',
      direction,
      onOpen: () => { if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()
        && typeof activateTriggerSurface === 'function') activateTriggerSurface(viewCluster, () => UnfoldingActionButton.mount(viewCluster).close()); },
      onClose: () => { if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(viewCluster); },
      onSelect: (view, button) => (button.dataset.albumTopRated ? toggleAlbumTopRated(button.dataset.albumTopRated)
        : transitionGalleryMain({ type: 'set-view', view })),
    }).select(mainState.view);
  }
}

function hydrateDeferredNonAlbumTracksForAlbumTypes() {
  const searching = Boolean(String(state.view?.query || '').trim());
  const artistSelected = Boolean(String(state.view.selected_artist || '').trim());
  const warn = error => console.warn('[AlbumHaven][Gallery] Failed to load non-album tracks.', error);
  if (artistSelected) {
    if (typeof hydrateArtistNonAlbumAvailability === 'function') {
      void hydrateArtistNonAlbumAvailability().catch(warn);
    }
  }
  if (artistSelected && !searching) {
    return;
  }
  if ((!state.view?.non_album_tracks_deferred && !searching) || typeof hydrateDeferredNonAlbumTracks !== 'function') return;
  void hydrateDeferredNonAlbumTracks({ libraryWide: searching || !artistSelected }).catch(warn);
  // A search probes library-wide loose tracks for its match indicator; the open menu's artist
  // button still needs that artist's own loose tracks to know whether it has any.
  const menuOpen = galleryMainSurfaceController?.current?.()?.key === 'album-types'
    || document.getElementById?.('gallery-album-types-menu')?.hidden === false;
  if (searching && artistSelected && menuOpen && state.view.non_album_tracks_deferred) {
    void hydrateDeferredNonAlbumTracks({ libraryWide: false }).catch(warn);
  }
}

function buildGalleryFamilyPanelBody() {
  const mainState = ensureGalleryMainState();
  const panelModel = getGalleryFamilyPanelModel();
  const albumCounts = new Map(panelModel.groups.map((group) => [
    String(group.artist_display || group.artist || '').trim(),
    Array.isArray(group.albums) ? group.albums.length : 0,
  ]));
  const primaryArtist = String(state.view.selected_artist || '').trim();
  const allPanelGroups = getGalleryFamilyPanelGroups();
  const primaryGroup = allPanelGroups.find((group) => galleryMainGroupArtist(group) === primaryArtist);
  const relatedGroups = allPanelGroups.filter((group) => galleryMainGroupArtist(group) !== primaryArtist);
  const relatedNames = relatedGroups.map((group) => galleryMainGroupArtist(group));
  const rememberedOrder = Array.isArray(mainState.familyArtistOrder) ? mainState.familyArtistOrder : [];
  const orderedNames = [
    ...rememberedOrder.filter((artist) => relatedNames.includes(artist)),
    ...relatedNames.filter((artist) => !rememberedOrder.includes(artist)),
  ];
  const groupsByArtist = new Map(relatedGroups.map((group) => [galleryMainGroupArtist(group), group]));
  const panelGroups = [...(primaryGroup ? [primaryGroup] : []), ...orderedNames.map((artist) => groupsByArtist.get(artist)).filter(Boolean)];
  return panelGroups.map((group, index) => {
    const artist = String(group.artist_display || group.artist || 'Artist');
    const count = albumCounts.get(artist) || 0;
    const active = mainState.familySelectionExplicit !== true || mainState.familyArtists.includes(artist);
    const primary = artist === primaryArtist;
    const albums = Array.isArray(group.albums) ? group.albums : [];
    const album = albums.find(albumHasDisplayCover) || albums[0];
    const artwork = album
      ? buildUtilityAlbumArtbox(album, { label: `${artist} album artwork`, deferPreview: true })
      : buildAlbumArtboxHtml({ state: 'empty', label: `${artist} album artwork` });
    const divider = primaryGroup && relatedGroups.length > 0 && index === 1
      ? '<div class="artist-family-panel__primary-divider gallery-divider__line" role="separator" aria-label="Related artists"></div>'
      : '';
    return `${divider}${buildFilterPillHtml({
      label: artist,
      count,
      selected: active,
      className: 'artist-family-panel__artist',
      modifierClassName: primary ? 'is-primary' : '',
      clipText: true,
      partClasses: {
        marker: 'artist-family-panel__marker',
        artwork: 'artist-family-panel__artwork',
        label: 'artist-family-panel__name',
        count: 'artist-family-panel__count',
      },
      artworkHtml: artwork,
      draggable: false,
      dataAttributes: { 'gallery-family-artist': artist },
      ...(primary ? {} : galleryFamilyPillConfig(artist)),
    })}`;
  }).join('') + buildGalleryFamilyOtherCardsHtml();
}

function renderGalleryFamilyPanelBody(panelBody, html) {
  const focused = document.activeElement;
  const focusedArtist = panelBody.contains(focused) ? focused?.dataset?.galleryFamilyArtist : null;
  const scrollTop = panelBody.scrollTop;
  panelBody.innerHTML = html;
  if (typeof virtualGrid !== 'undefined') virtualGrid.activateGalleryCoverImages(panelBody);
  panelBody.scrollTop = scrollTop;
  if (focusedArtist) {
    const replacement = Array.from(panelBody.querySelectorAll('[data-gallery-family-artist]'))
      .find(button => button.dataset.galleryFamilyArtist === focusedArtist);
    replacement?.focus({ preventScroll: true });
  }
}

function syncGalleryBarSearchVisibility() {
  const bar = document.querySelector?.('[data-gallery-bar-instance="gallery"]');
  if (!bar) return;
  bar.hidden = false;
}

// Scroll-independent bar inputs from the last full chrome update, keyed by the
// view, its group lists, and each filter field, so a scroll frame never
// re-filters or re-counts the loaded gallery. Filter fields are compared one by
// one because they are assigned in place; their arrays are always replaced.
let galleryMainChromeInputs = null;

function galleryMainChromeToken() {
  const view = state.view || {};
  const filters = ensureGalleryMainState();
  return [
    view, view.artist_groups, view.artist_groups?.length,
    view.primary_artist_groups?.length, view.family_artist_groups?.length,
    filters, filters.sources?.main_library, filters.sources?.new_arrivals, filters.sources?.hoard,
    filters.view, filters.showFeaturedOn, filters.showSplitAlbums, filters.familySelectionExplicit,
    filters.hiddenAlbumTypes, filters.familyArtists, filters.familyArtistOrder,
  ];
}

function galleryMainChromeTokenMatches(token) {
  const current = galleryMainChromeToken();
  return token.length === current.length && token.every((part, index) => part === current[index]);
}

// Sections are laid out top-down, so the artist whose label the viewport has
// passed is found by binary search over the grid's live section positions.
function findGalleryMainContextSection(threshold) {
  const sections = typeof virtualGrid !== 'undefined' && Array.isArray(virtualGrid?.sections)
    ? virtualGrid.sections
    : [];
  // A pinch lays the same sections out for another column count; settled tops then name artists far away.
  const pinching = Boolean(sections.length && virtualGrid._pinchPreview);
  const sectionTop = section => (pinching ? virtualGrid.pinchContextTop?.(section) : null) ?? Number(section?.top || 0);
  let low = 0;
  let high = sections.length - 1;
  let index = -1;
  while (low <= high) {
    const middle = (low + high) >> 1;
    if (sectionTop(sections[middle]) <= threshold) {
      index = middle;
      low = middle + 1;
    } else {
      high = middle - 1;
    }
  }
  const scroll = document.getElementById('albums-scroll');
  const viewportTop = scroll?.getBoundingClientRect?.().top || 0;
  // A rendered label's position comes from the page, which can run ahead of the
  // modelled section tops until the rows are measured; it decides whenever it exists.
  const labelPosition = (section) => {
    if (section?.kind !== 'artist' && !section?.group) return null;
    const artist = galleryMainGroupArtist(section.group);
    if (!artist) return null;
    const label = scroll?.querySelector?.(`[data-scroll-artist="${cssEscape(artist)}"] .artist-name`);
    return {
      artist,
      rendered: Boolean(label),
      labelBottom: label
        ? label.getBoundingClientRect().bottom - viewportTop + scroll.scrollTop
        : sectionTop(section) + Number(virtualGrid?.sectionHeaderHeight || 0),
    };
  };
  // Rendered labels that the viewport has passed although their modelled top is still below it.
  for (let next = index + 1; next < sections.length; next += 1) {
    const position = labelPosition(sections[next]);
    if (!position) continue;
    if (!position.rendered || position.labelBottom > threshold) break;
    index = next;
  }
  for (; index >= 0; index -= 1) {
    const section = sections[index];
    const position = labelPosition(section);
    if (position && position.labelBottom <= threshold) {
      return {
        artist: position.artist,
        albumCount: Array.isArray(section.group?.albums) ? section.group.albums.length : 0,
        artist_musicbrainz: section.group?.artist_musicbrainz || null,
        top: Number(section.top || 0),
        labelBottom: position.labelBottom,
      };
    }
  }
  return null;
}

// A hidden gallery (a mobile page covers it) reads scrollTop 0; its bar keeps the context it had
// until the gallery shows again and its scroll position resolves the context.
function isGalleryScrollHidden(scroll) {
  return scroll.getClientRects?.().length === 0;
}

function updateGalleryMainScrollContext() {
  const bar = document.querySelector('[data-gallery-bar-instance="gallery"]');
  const scroll = document.getElementById('albums-scroll');
  if (!bar || !scroll || isGalleryScrollHidden(scroll)) return;
  if (!galleryMainChromeInputs || !galleryMainChromeTokenMatches(galleryMainChromeInputs.token)) {
    updateGalleryMainChrome();
    return;
  }
  const current = findGalleryMainContextSection(scroll.scrollTop);
  renderGalleryMainContext(bar, resolveGalleryBarContext({
    ...galleryMainChromeInputs.context,
    scrollTop: scroll.scrollTop,
    groups: current ? [current] : [],
  }));
}

function updateGalleryMainChrome() {
  // A new search replaces the artist an open info panel describes; the panel stays open within its own search.
  const activeSurface = galleryMainSurfaceController?.current?.();
  if (activeSurface?.surface?.matches?.('.artist-info-overlay')
      && (activeSurface.openingQuery ?? '') !== String(state.view.query || '').trim()) {
    closeGalleryMainSurface(false);
  }
  const bar = document.querySelector('[data-gallery-bar-instance="gallery"]');
  const scroll = document.getElementById('albums-scroll');
  if (!bar || !scroll) return;
  syncGalleryBarSearchVisibility();
  updateGalleryMainControls();
  const model = getFilteredGalleryMainModel();
  const primaryArtist = String(state.view.selected_artist || '').trim();
  const sections = getGalleryMainContextSections();
  const hasFamily = hasGalleryArtistFamily();
  cacheCurrentGallerySourceTotals();
  // Without a selected artist the summary counts distinct loaded albums; those
  // counts are kept so a root page append can extend them.
  const loadedTotals = primaryArtist
    ? null
    : countGalleryLoadedAlbums({ artistCount: 0, albumKeys: new Map(), unkeyedCount: 0 }, model.groups, 1);
  const summaryTotals = loadedTotals
    ? resolveGalleryLoadedSummaryTotals(loadedTotals)
    : resolveGallerySummaryTotals(
      state.view,
      model.totals,
      state.gallery.mainState,
      model.groups,
      state.gallery.sourceTotalsByScope,
    );
  const contextInputs = {
    primaryArtist,
    artistCount: summaryTotals.artistCount,
    albumCount: summaryTotals.albumCount,
    hasFamily,
    artist_musicbrainz: model.groups.find((group) => galleryMainGroupArtist(group) === primaryArtist)?.artist_musicbrainz || null,
  };
  galleryMainChromeInputs = { token: galleryMainChromeToken(), context: contextInputs, loadedTotals };
  if (!isGalleryScrollHidden(scroll)) {
    renderGalleryMainContext(bar, resolveGalleryBarContext({ ...contextInputs, scrollTop: scroll.scrollTop, groups: sections }));
  }
  updateGalleryFamilyPanelChrome(primaryArtist);
}

function countGalleryLoadedAlbums(totals, groups, step) {
  for (const group of groups) {
    for (const album of group.albums || []) {
      const key = String(album.key || '').trim();
      if (!key) {
        totals.unkeyedCount += step;
        continue;
      }
      const count = (totals.albumKeys.get(key) || 0) + step;
      if (count > 0) totals.albumKeys.set(key, count);
      else totals.albumKeys.delete(key);
    }
  }
  totals.artistCount += step * groups.length;
  return totals;
}

function resolveGalleryLoadedSummaryTotals(loadedTotals) {
  return resolveGallerySummaryTotals(state.view, {
    artistCount: loadedTotals.artistCount,
    albumCount: loadedTotals.albumKeys.size + loadedTotals.unkeyedCount,
  }, state.gallery.mainState, undefined, state.gallery.sourceTotalsByScope);
}

// Background source totals change only the bar's summary numbers, so they never re-filter,
// re-count or redraw the gallery chrome. While a foreground view request (a search) is in
// flight they leave the bar alone: its response's chrome update reads the cached totals.
function applyGallerySourceTotalsSummary() {
  const inputs = galleryMainChromeInputs;
  if (!inputs?.loadedTotals || !isGalleryMainChromeCurrent()) return;
  if (state.busy) {
    galleryMainChromeInputs = null;
    return;
  }
  const { artistCount, albumCount } = resolveGalleryLoadedSummaryTotals(inputs.loadedTotals);
  if (artistCount === inputs.context.artistCount && albumCount === inputs.context.albumCount) return;
  inputs.context = { ...inputs.context, artistCount, albumCount };
  updateGalleryMainScrollContext();
}

function isGalleryMainChromeCurrent() {
  return Boolean(galleryMainChromeInputs && galleryMainChromeTokenMatches(galleryMainChromeInputs.token));
}

// A root page append replaces `removedGroups` (an artist split across the page
// boundary) and adds `addedGroups` to the counted bar inputs instead of
// re-filtering and re-counting the loaded gallery. Inputs that were not current
// before the append (`wasCurrent`) take a full chrome update.
function appendGalleryMainChromeGroups(wasCurrent, removedGroups, addedGroups) {
  const inputs = galleryMainChromeInputs;
  if (!wasCurrent || !inputs?.loadedTotals) {
    updateGalleryMainChrome();
    return;
  }
  countGalleryLoadedAlbums(inputs.loadedTotals, removedGroups, -1);
  countGalleryLoadedAlbums(inputs.loadedTotals, addedGroups, 1);
  const summaryTotals = resolveGalleryLoadedSummaryTotals(inputs.loadedTotals);
  inputs.context = { ...inputs.context, artistCount: summaryTotals.artistCount, albumCount: summaryTotals.albumCount };
  inputs.token = galleryMainChromeToken();
  updateGalleryMainScrollContext();
}

// Root continuation groups as the gallery model shows them: filtering and
// display splitting work per artist group, so a page's share of the root model
// is built from that page alone.
function buildGalleryMainRootPageGroups(groups) {
  return buildDisplayGroups(filterGalleryModel({ groups, filterState: ensureGalleryMainState() }).groups);
}

function renderGalleryMainContext(bar, context) {
  const name = bar.querySelector('[data-gallery-context-name]');
  const romanized = galleryContextRomanizedElement(bar);
  // The info button follows the romanized name, which follows the name (approved J3).
  const infoAnchor = romanized || name;
  const summary = bar.querySelector('[data-gallery-context-summary]');
  const metadata = bar.querySelector('[data-gallery-context-metadata]');
  const mobileSummary = bar.querySelector('[data-gallery-context-mobile-summary]');
  const oldInfo = bar.querySelector('[data-artist-info-trigger]');
  const inlineDivider = bar.querySelector('[data-gallery-context-artist-divider]');
  const inlineTotal = bar.querySelector('[data-gallery-context-inline-total]');
  const mobileHome = typeof shouldShowMobileHome === 'function' && shouldShowMobileHome();
  const albumTop = !mobileHome && resolveViewAlbumTop(state.view) ? state.view.album_top : null;
  const series = state.view.series || null;
  // The series owns its header while scrolling.
  const seriesHeader = !mobileHome && !albumTop && Boolean(String(state.view.selected_series || '').trim())
    && Boolean(series || context.kind === 'gallery');
  if (bar.dataset) bar.dataset.galleryContextKind = mobileHome ? 'home' : albumTop ? 'gallery' : (seriesHeader ? 'series' : context.kind);
  if (albumTop || bar.querySelector('[data-album-top-sort]')) syncAlbumTopActions(bar, albumTop);
  const oldKindEdit = bar.querySelector('[data-series-kind-edit]');
  if (!seriesHeader) oldKindEdit?.remove();
  summary.hidden = false;
  if (romanized) {
    romanized.hidden = true;
    romanized.textContent = '';
  }
  if (metadata) {
    metadata.hidden = true;
    metadata.innerHTML = '';
  }
  if (mobileSummary) {
    mobileSummary.hidden = true;
    mobileSummary.innerHTML = '';
  }
  if (inlineDivider) inlineDivider.hidden = true;
  if (inlineTotal) {
    inlineTotal.hidden = true;
    inlineTotal.textContent = '';
  }
  if (mobileHome) {
    name.textContent = document.getElementById('mobile-home')?.dataset.accountName || 'My music';
    summary.textContent = '';
    oldInfo?.remove();
  } else if (albumTop) {
    name.textContent = albumTop.title;
    const summaryHtml = albumTopSummaryHtml(state.view.album_count, albumTop);
    if (summary.innerHTML !== summaryHtml) summary.innerHTML = summaryHtml;
    oldInfo?.remove();
  } else if (seriesHeader) {
    // The view's totals, also while a scrolled section names the header.
    const totals = galleryMainChromeInputs?.context || context;
    const content = resolveSeriesGalleryBarContent({
      series, seriesCount: totals.artistCount, albumCount: totals.albumCount,
      mobile: typeof usesMobilePageLayout === 'function' && usesMobilePageLayout(),
      canEditKind: typeof canReviewMusicBrainzCorrections === 'function' && canReviewMusicBrainzCorrections(),
    });
    name.textContent = content.name;
    // The bar's metadata sits on the title line: the series' kind and total are the line under it.
    const summaryHtml = content.metadataHtml || escapeHtml(content.summary);
    summary.hidden = !summaryHtml;
    summary.innerHTML = summaryHtml;
    if (inlineTotal) {
      inlineTotal.hidden = !content.inlineTotal;
      inlineTotal.textContent = content.inlineTotal;
    }
    if (!gallerySeriesHasInfo(series)) oldInfo?.remove();
    else if (!oldInfo) infoAnchor.insertAdjacentHTML('afterend', `<button class="gallery-info-button" type="button" data-artist-info-trigger="1" data-artist="${escapeHtml(series.name)}" aria-label="Information about ${escapeHtml(series.name)}" aria-expanded="false">${buildGalleryInfoGlyphHtml()}</button>`);
    else {
      oldInfo.dataset.artist = series.name;
      oldInfo.setAttribute('aria-label', `Information about ${series.name}`);
    }
    // A scroll re-render keeps the same series' edit icon (and its focus); another series gets its own.
    if (oldKindEdit && oldKindEdit.getAttribute('data-series-kind-edit') !== series?.mbid) oldKindEdit.remove();
    if (!content.kindEditHtml) bar.querySelector('[data-series-kind-edit]')?.remove();
    else if (!bar.querySelector('[data-series-kind-edit]')) {
      (bar.querySelector('[data-artist-info-trigger]') || infoAnchor).insertAdjacentHTML('afterend', content.kindEditHtml);
    }
  } else if (context.kind === 'gallery' || context.kind === 'family') {
    name.textContent = context.kind === 'gallery' ? 'Gallery' : `${context.primaryArtist} family`;
    summary.textContent = context.artistCount == null || context.albumCount == null
      ? ''
      : `${galleryMainPlural(context.artistCount, 'artist')} · ${galleryMainPlural(context.albumCount, 'album')}`;
    oldInfo?.remove();
  } else {
    // Artist: the name and its romanized form or split qualifier, the count and genres under it.
    const display = galleryArtistDisplayParts(galleryArtistDisplayName(context.artist, context.artist_musicbrainz));
    name.textContent = display.name;
    if (romanized) {
      romanized.textContent = display.secondary;
      romanized.hidden = !romanized.textContent;
    }
    const summaryHtml = buildGalleryArtistSummaryHtml(context.albumCount, context.artist_musicbrainz);
    summary.innerHTML = summaryHtml;
    if (metadata) {
      metadata.hidden = false;
      metadata.innerHTML = buildGalleryArtistMetadataHtml(context.artist_musicbrainz);
    }
    if (mobileSummary) {
      mobileSummary.hidden = false;
      mobileSummary.innerHTML = summaryHtml;
    }
    if (!oldInfo) infoAnchor.insertAdjacentHTML('afterend', `<button class="gallery-info-button" type="button" data-artist-info-trigger="1" data-artist="${escapeHtml(context.artist)}" aria-label="Information about ${escapeHtml(context.artist)}" aria-expanded="false">${buildGalleryInfoGlyphHtml()}</button>`);
    else {
      oldInfo.dataset.artist = context.artist;
      oldInfo.setAttribute('aria-label', `Information about ${context.artist}`);
    }
  }
  syncGalleryBarNameFit(bar, name);
  // A view the server could not be reached for has no counts to give, only its name.
  if (state.ui?.galleryUnreachable) {
    summary.hidden = true;
    summary.textContent = '';
    if (inlineTotal) {
      inlineTotal.hidden = true;
      inlineTotal.textContent = '';
    }
  }
  positionGalleryFamilyPanel(bar);
}

function updateGalleryFamilyPanelChrome(primaryArtist) {
  const panelBody = document.querySelector('[data-gallery-family-panel-body]');
  if (panelBody) {
    const panelSignature = JSON.stringify({
      filters: ensureGalleryMainState(),
      groups: getGalleryFamilyPanelGroups().map((group) => [group.artist_display || group.artist, group.albums?.length || 0]),
      family: galleryArtistFamilySignature(),
    });
    if (panelBody.dataset.galleryRenderSignature !== panelSignature) {
      renderGalleryFamilyPanelBody(panelBody, buildGalleryFamilyPanelBody());
      panelBody.dataset.galleryRenderSignature = panelSignature;
    }
  }
  const panelTitle = document.querySelector('[data-gallery-family-panel-title]');
  if (panelTitle) {
    const title = primaryArtist ? `${primaryArtist} Family` : 'Artist Family';
    if (panelTitle.textContent !== title) panelTitle.textContent = title;
    if (panelTitle.title !== title) panelTitle.title = title;
  }
  const panelTotal = document.querySelector('[data-gallery-family-panel-total]');
  if (panelTotal) {
    const total = galleryMainPlural(getGalleryFamilyPanelModel().totals.albumCount, 'album');
    if (panelTotal.textContent !== total) panelTotal.textContent = total;
  }
}

function positionGalleryFamilyPanel(bar) {
  const panel = document.querySelector('[data-artist-family-panel]');
  if (panel) {
    panel.style.top = `${Math.round(bar.getBoundingClientRect().bottom)}px`;
    const active = galleryMainSurfaceController?.current?.();
    if (active?.surface === panel) positionArtistFamilyPanelEnvelope(panel, active.anchor);
  }
}

function transitionGalleryMain(action, options = {}) {
  cacheCurrentGallerySourceTotals();
  const previousView = ensureGalleryMainState().view;
  const nextState = applyGalleryClientTransition({ state: state.gallery.mainState, action, location: window.location, history: window.history });
  // Loose-track payloads have no per-track source provenance. Refresh their
  // authoritative scope on both hide and show; scope mismatch blocks stale edits.
  const sourcesChanged = action.type === 'toggle-source' || action.type === 'show-all-sources';
  const hydrationCategories = sourcesChanged ? activeGallerySourceCategories(nextState) : null;
  if (hydrationCategories) {
    state.gallery.pendingSourceHydrationCategories = hydrationCategories;
  }
  const sourceTotalsCurrent = state.gallery.sourceTotalsRevision === Number(
    state.status?.inventory_mutation_revision ?? state.view?.inventory_mutation_revision ?? 0,
  );
  if (sourcesChanged && options.sourceTotalsResolved !== true
    && (!sourceTotalsCurrent
      || !state.gallery.sourceTotalsByScope?.[gallerySourceScopeKey(hydrationCategories)])) {
    return Promise.resolve(prefetchGallerySourceTotalsForAllScopes())
      .then((resolved) => {
        if (resolved) return transitionGalleryMain(action, { sourceTotalsResolved: true });
        if (gallerySourceScopesEqual(
          state.gallery.pendingSourceHydrationCategories,
          hydrationCategories,
        )) state.gallery.pendingSourceHydrationCategories = null;
        return false;
      });
  }
  state.gallery.mainState = nextState;
  if (hydrationCategories && gallerySourceScopesEqual(
    state.gallery.pendingSourceHydrationCategories,
    hydrationCategories,
  )) state.gallery.pendingSourceHydrationCategories = null;
  if (sourcesChanged) prefetchGallerySourceTotalsForAllScopes();
  if (action.type === 'set-view') {
    state.view.gallery_display_mode = nextState.view;
    persistCurrentGalleryDisplayPreferences(state.view);
    const displayHref = window.location?.href && typeof window.history?.replaceState === 'function'
      ? galleryDisplayLocationHref(window.location.href, nextState.view) : null;
    if (displayHref) window.history.replaceState(window.history.state, '', displayHref);
  }
  if (sourcesChanged) {
    window.AlbumHavenDevicePreferences?.write('gallerySources', nextState.sources);
    // A tree a tree click kept lists the old sources; the refresh below brings the scoped one.
    state.gallery.sidebarArtistsOverride = null;
    state.gallery.sidebarShowAllArtistsOverride = null;
    const sourcesHref = window.location?.href && typeof window.history?.pushState === 'function'
      ? gallerySourcesLocationHref(window.location.href, nextState) : null;
    if (sourcesHref) window.history.pushState(window.history.state, '', sourcesHref);
  }
  if (previousView !== state.gallery.mainState.view && virtualGrid) virtualGrid.lastKey = '';
  renderArtistGroups({ preserveScroll: true, preserveAbsoluteScroll: previousView === nextState.view });
  if (typeof syncMobileHome === 'function') syncMobileHome();
  if (typeof syncMobileGalleryControls === 'function') syncMobileGalleryControls();
  if (hydrationCategories?.length && typeof buildApiUrl === 'function' && typeof fetchAndRender === 'function') {
    // An artist page stays on its artist; only the root tree, scoped to the sources, comes with it.
    const hydrationUrl = buildApiUrl(buildGallerySourceHydrationView({
      currentView: state.view,
      hydrationCategories,
    }), { omitSidebar: false, rootSidebar: Boolean(state.view.selected_artist && !state.view.query) });
    void fetchAndRender(hydrationUrl, false, {
      preserveScroll: true,
      preserveAbsoluteScroll: true,
      preserveGalleryOptionsMenu: true,
      preserveSidebarState: false,
      revealSidebarSelection: true,
      preserveGalleryBrowseLocationState: true,
      // Loaded albums may not cover the new sources; load instead of flashing an empty Library.
      showViewTransition: getFilteredGalleryMainModel().totals.albumCount === 0,
      transitionDetail: 'Loading the selected sources...',
      keepGalleryBar: true,
    });
  }
}

// Only an accepted MusicBrainz match carries a projection, so unresolved artists show no links.
const GALLERY_ARTIST_FULL_PAGE_LABEL = 'Open full page';

function buildGalleryArtistExternalLinksHtml(artistMusicBrainz, artist) {
  if (!artistMusicBrainz || typeof artistMusicBrainz !== 'object') return '';
  const links = ['musicbrainz', 'discogs'].map((service) => ButtonComponent.renderExternalServiceLink({
    service,
    href: service === 'musicbrainz' ? artistMusicBrainz.musicbrainz_url : artistMusicBrainz.discogs_url,
    subject: artist,
  })).join('');
  return links ? `<div class="ui-external-link-list">${links}</div>` : '';
}

// A local name whose albums belong to several MusicBrainz artists (Amarok) lists each
// with its albums and its own MusicBrainz link.
// A settled collaboration lists each credited member, in credit order with
// its join phrase, with its own MusicBrainz link.
function buildGalleryArtistCollaborationHtml(members) {
  const items = members.map((member) => {
    const link = ButtonComponent.renderExternalServiceLink({
      service: 'musicbrainz', href: member.musicbrainz_url, subject: member.name,
    });
    return `<li class="artist-info-overlay__identity"><span>${escapeHtml(`${member.name}${member.join_phrase || ''}`.trim())}</span>${link}</li>`;
  }).join('');
  return `<div class="artist-info-overlay__identities" data-artist-info-identities><p class="artist-info-overlay__source">MusicBrainz credits this name as:</p><ul>${items}</ul></div>`;
}

function buildGalleryArtistIdentitiesHtml(artistMusicBrainz) {
  const members = Array.isArray(artistMusicBrainz?.collaboration) ? artistMusicBrainz.collaboration : [];
  if (members.length) return buildGalleryArtistCollaborationHtml(members);
  const identities = Array.isArray(artistMusicBrainz?.identities) ? artistMusicBrainz.identities : [];
  if (!identities.length) return '';
  const items = identities.map((identity) => {
    const name = [identity.canonical_name, identity.disambiguation ? `(${identity.disambiguation})` : '']
      .filter(Boolean).join(' ');
    const link = ButtonComponent.renderExternalServiceLink({
      service: 'musicbrainz', href: identity.musicbrainz_url, subject: name,
    });
    return `<li class="artist-info-overlay__identity"><span>${escapeHtml(name)} · ${escapeHtml(galleryMainPlural(identity.album_count, 'album'))}</span>${link}</li>`;
  }).join('');
  const heading = `Your albums belong to ${escapeHtml(galleryMainPlural(identities.length, 'MusicBrainz artist'))}:`;
  return `<div class="artist-info-overlay__identities" data-artist-info-identities><p class="artist-info-overlay__source">${heading}</p><ul>${items}</ul></div>`;
}

// A series' i: its kind and name; MusicBrainz's disambiguation and "You have X of Y" (the
// album count when the size is unknown or below it); the stored Wikipedia introduction when
// there is one; then the MusicBrainz and Wikipedia links. A series has no picture of its own,
// so there is no art box. Everything is stored; opening it asks no service.
function renderGallerySeriesInfo(overlay, series) {
  const closeAction = ButtonComponent.renderActionButton({ icon: 'close', ariaLabel: 'Close series information', presentation: 'bare', className: 'mobile-artist-info-close', attributes: { 'data-close-mobile-artist-info': '' } });
  const owned = Number(series.album_count || 0);
  const size = Number(series.member_count || 0);
  const count = size >= owned && size > 0 ? `You have ${owned} of ${size}` : galleryMainPlural(owned, 'album');
  const facts = [series.disambiguation, count].filter(Boolean).map(escapeHtml).join(' · ');
  const summary = series.wikipedia?.extract ? `<p data-series-info-summary>${escapeHtml(series.wikipedia.extract)}</p>` : '';
  const links = ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', href: series.musicbrainz_url, subject: series.name })
    + ButtonComponent.renderExternalServiceLink({ service: 'wikipedia', href: series.wikipedia?.url });
  overlay.setAttribute('aria-label', `Information about ${series.name}`);
  overlay.innerHTML = `${closeAction}<header><div><span>${escapeHtml(series.type_label || 'Series')}</span><h2>${escapeHtml(series.name)}</h2></div></header><div class="artist-info-overlay__body gallery-scrollbar"><p class="artist-info-overlay__source" data-series-info-facts>${facts}</p>${summary}${links ? `<div class="artist-info-overlay__links"><div class="ui-external-link-list">${links}</div></div>` : ''}</div>`;
  return overlay;
}

function renderGalleryArtistInfo(anchor) {
  if (!anchor) return null;
  const artist = String(anchor.dataset.artist || '').trim();
  const group = findGalleryMainGroup(artist) || {};
  const overlay = document.querySelector('[data-artist-info-overlay]');
  if (!overlay) return null;
  if (group.series) return renderGallerySeriesInfo(overlay, group.series);
  const { summary, imageUrl, isLongBiography } = resolveGalleryArtistInfo(group, artist, storedArtistBiography(artist)?.text);
  const biographySource = buildArtistBiographySourceHtml(artist);
  overlay.setAttribute('aria-label', `Information about ${artist}`);
  // The text always ends with the full-page control; it stays disabled until artist pages exist.
  const fullPage = `<button type="button" class="artist-info-overlay__full-page" aria-disabled="true" disabled title="Artist pages are not available yet">${GALLERY_ARTIST_FULL_PAGE_LABEL}</button>`;
  const links = buildGalleryArtistExternalLinksHtml(group.artist_musicbrainz, artist);
  const metadata = buildGalleryArtistInfoMetadataHtml(group.artist_musicbrainz);
  // Matched under another name: the MusicBrainz name is the title.
  const displayName = galleryArtistDisplayName(artist, group.artist_musicbrainz);
  const identities = buildGalleryArtistIdentitiesHtml(group.artist_musicbrainz);
  const closeAction = ButtonComponent.renderActionButton({ icon: 'close', ariaLabel: 'Close artist information', presentation: 'bare', className: 'mobile-artist-info-close', attributes: { 'data-close-mobile-artist-info': '' } });
  overlay.innerHTML = `${closeAction}<header>${imageUrl ? `<img class="artist-info-overlay__image" src="${escapeHtml(imageUrl)}" alt="" width="176" height="176" decoding="async" fetchpriority="high">` : '<div class="artist-info-overlay__image artist-info-overlay__image--empty" aria-hidden="true">♪</div>'}<div><span>Artist</span><h2>${escapeHtml(displayName)}</h2>${metadata ? `<div class="artist-info-overlay__metadata">${metadata}</div>` : ''}</div></header><div class="artist-info-overlay__body gallery-scrollbar"><p data-artist-info-summary${isLongBiography ? ' data-artist-info-long' : ''}>${escapeHtml(summary)} ${fullPage}</p>${biographySource}${links ? `<div class="artist-info-overlay__links">${links}</div>` : ''}${identities}</div>`;
  // A long biography that still fits in five lines needs no clamp or fade.
  const summaryElement = overlay.querySelector('[data-artist-info-long]');
  if (summaryElement && summaryElement.scrollHeight <= summaryElement.clientHeight + 1) summaryElement.removeAttribute('data-artist-info-long');
  return overlay;
}

function refreshOpenGalleryArtistInfo() {
  const active = galleryMainSurfaceController?.current?.();
  if (!active?.key?.startsWith?.('artist:')) return false;
  const artist = String(active.anchor?.dataset?.artist || '').trim();
  if (!artist || active.key !== `artist:${artist}`) return false;
  const focusable = 'button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';
  const focusedIndex = [...(active.surface.querySelectorAll?.(focusable) || [])].indexOf(document.activeElement);
  const surfaceFocused = document.activeElement === active.surface;
  if (!renderGalleryArtistInfo(active.anchor)) return false;
  if (surfaceFocused) active.surface.focus?.({ preventScroll: true });
  else if (focusedIndex >= 0) {
    [...(active.surface.querySelectorAll?.(focusable) || [])][focusedIndex]?.focus?.({ preventScroll: true });
  }
  return true;
}

function galleryArtistInfoAnchorOwner(anchor) {
  if (anchor?.closest?.('.family-artist-header')) return 'family-artist-header';
  if (anchor?.closest?.('.gallery-bar__context')) return 'gallery-bar-context';
  return '';
}

function captureOpenGalleryArtistInfo() {
  const active = galleryMainSurfaceController?.current?.();
  if (!active?.key?.startsWith?.('artist:')) return null;
  const artist = String(active.anchor?.dataset?.artist || '').trim();
  if (!artist || active.key !== `artist:${artist}`) return null;
  const focusable = 'button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';
  return {
    key: active.key,
    anchor: active.anchor,
    anchorOwner: galleryArtistInfoAnchorOwner(active.anchor),
    surfaceState: active,
    focusedIndex: [...(active.surface.querySelectorAll?.(focusable) || [])].indexOf(document.activeElement),
    surfaceFocused: document.activeElement === active.surface,
  };
}

function restoreOpenGalleryArtistInfo(captured) {
  const artist = String(captured?.key || '').startsWith('artist:')
    ? String(captured.key).slice('artist:'.length)
    : '';
  if (!artist || !captured?.anchor) return false;
  const active = galleryMainSurfaceController?.current?.();
  if (!active) {
    if (captured.surfaceState?.closedReason !== 'gallery-scroll') return false;
  } else {
    if (active.key !== captured.key) return false;
    if (active.anchor?.isConnected !== false) return refreshOpenGalleryArtistInfo();
  }
  closeGalleryMainSurface(false, { immediate: true });
  const anchor = captured.anchor.isConnected === false
    ? [...(document.querySelectorAll?.('[data-artist-info-trigger]') || [])]
      .find((candidate) => String(candidate.dataset?.artist || '').trim() === artist
        && galleryArtistInfoAnchorOwner(candidate) === captured.anchorOwner)
    : captured.anchor;
  const surface = anchor ? renderGalleryArtistInfo(anchor) : null;
  if (!surface || !openGalleryMainSurface(captured.key, anchor, surface, 'left')) return false;
  const focusable = 'button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';
  if (captured.surfaceFocused) surface.focus?.({ preventScroll: true });
  else if (captured.focusedIndex >= 0) {
    [...(surface.querySelectorAll?.(focusable) || [])][captured.focusedIndex]
      ?.focus?.({ preventScroll: true });
  }
  return true;
}

function openGalleryArtistInfo(anchor) {
  const artist = String(anchor.dataset.artist || '').trim();
  const overlay = renderGalleryArtistInfo(anchor);
  if (!overlay || !openGalleryMainSurface(`artist:${artist}`, anchor, overlay, 'left')) return;
  const group = findGalleryMainGroup(artist) || {};
  // A name several artists share, a credited pair and a series are no one artist.
  if (group.series || group.artist_musicbrainz?.identities || group.artist_musicbrainz?.collaboration) return;
  const refresh = (found) => {
    if (found && galleryMainSurfaceController.current()?.key === `artist:${artist}`) refreshOpenGalleryArtistInfo();
  };
  if (typeof loadArtistBiography === 'function') void loadArtistBiography(artist).then(refresh);
}

// A link to a gallery from album details or a card: the gallery opens, closing Album Details first, and the
// side bar follows it into its tree. The gallery already shown stays: only its tree is brought up.
function openLinkedGallery({ tree, shown, request }) {
  const navigate = () => {
    const view = state.view || {};
    if (resolveViewSurface(view) === 'albums' && shown(view) && isMountedViewSettled()) {
      void setLibraryNavigationMode(tree);
      return;
    }
    fetchAndRender(buildUrl({
      surface_request: 'albums',
      visible_library_categories: view.visible_library_categories || [],
      ...request,
    }), true);
  };
  if (document.getElementById('track-modal')?.hidden === false) {
    closeTrackModal();
    // A phone's album page closes through history: open the gallery once it has.
    if (typeof hasActiveMobilePage === 'function' && hasActiveMobilePage()) {
      window.addEventListener('popstate', () => setTimeout(navigate, 0), { once: true });
      return;
    }
  }
  navigate();
}

// A SERIES or FEATURED IN link in album details opens that series' gallery (approved 1B, 4A); the side bar follows
// it into the Series mode.
function openSeriesGallery(mbid) {
  openLinkedGallery({ tree: 'series', shown: (view) => resolveViewSeries(view) === mbid, request: { selected_series: mbid } });
}

// A credited artist's name opens that artist's gallery, in the Artists tree.
function openArtistGallery(artist) {
  openLinkedGallery({ tree: 'artists',
    shown: (view) => !view.query && String(view.selected_artist || '') === artist,
    request: { selected_artist: artist, all_artists_active: false } });
}

// The Series tree menu's choice (5B): Series, Featured In, or null for the
// MusicBrainz default. Once saved the tree is read again and regroups in place; a Series view
// also reloads (its header names the kind), any other gallery stays.
async function saveSeriesKind(mbid, kind) {
  try {
    const response = await fetch(`/api/musicbrainz/series/${encodeURIComponent(mbid)}/kind`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ kind }),
    });
    if (!response.ok) throw new Error((await response.json().catch(() => ({})))?.detail || '');
  } catch (error) {
    showToast(error?.message || 'The series could not be saved.', 'error', 3200);
    return false;
  }
  const tree = loadSeriesTree({ fresh: true });
  if (!String(state.view?.selected_series || '')) return tree;
  const [, reloaded] = await Promise.all([tree, refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true })]);
  return reloaded;
}

// A click or drag release on the track picks the nearest position; elsewhere on the row it steps right, wrapping.
// Owner (11-08): every click, on the knob, the track or the label, moves to the next position in the cycle
// Show -> Separate -> Hide -> Show, so three clicks visit every position once.
function resolveSplitAlbumsSwitchMode() {
  const current = Math.max(0, GALLERY_SPLIT_ALBUM_MODES.indexOf(ensureGalleryMainState().splitAlbums));
  return GALLERY_SPLIT_ALBUM_MODES[(current + GALLERY_SPLIT_ALBUM_MODES.length - 1) % GALLERY_SPLIT_ALBUM_MODES.length];
}

function handleSplitAlbumsSwitchKeydown(event) {
  if (!event.target?.closest?.('[data-gallery-split-albums]')) return false;
  const current = GALLERY_SPLIT_ALBUM_MODES.indexOf(ensureGalleryMainState().splitAlbums);
  const next = { ArrowLeft: current - 1, ArrowDown: current - 1, ArrowRight: current + 1, ArrowUp: current + 1, Home: 0, End: 2 }[event.key];
  if (next === undefined) return false;
  event.preventDefault();
  const mode = GALLERY_SPLIT_ALBUM_MODES[Math.min(2, Math.max(0, next))];
  if (mode !== GALLERY_SPLIT_ALBUM_MODES[current]) transitionGalleryMain({ type: 'set-split-albums', mode });
  return true;
}

function handleGalleryMainClick(event) {
  if (typeof handleSongInfoTriggerClick === 'function' && handleSongInfoTriggerClick(event)) return true;
  if (typeof handleContributionEvent === 'function' && handleContributionEvent(event)) return true;
  const seriesLink = event.target.closest?.('[data-open-series]');
  if (seriesLink) { event.preventDefault(); openSeriesGallery(seriesLink.dataset.openSeries); return true; }
  // Another local album named by key (a bonus disc's main album): its Album Details, loaded by key.
  const albumLink = event.target.closest?.('[data-open-album-key]');
  if (albumLink) {
    event.preventDefault();
    const key = albumLink.dataset.openAlbumKey;
    openTrackModal({ album_key: key, key, title: albumLink.dataset.openAlbumTitle || '', preview_only: true, tracks: [] });
    return true;
  }
  const artistLink = event.target.closest?.('[data-open-artist]');
  if (artistLink) { event.preventDefault(); event.stopPropagation?.(); openArtistGallery(artistLink.dataset.openArtist); return true; }
  if (event.target.closest?.('[data-close-mobile-artist-info]')) { event.preventDefault(); closeGalleryMainSurface(true); return true; }
  const source = event.target.closest?.('[data-gallery-source]');
  if (source) { event.preventDefault(); transitionGalleryMain({ type: 'toggle-source', source: source.dataset.gallerySource }); return true; }
  if (event.target.closest?.('[data-gallery-show-all-sources]')) { event.preventDefault(); transitionGalleryMain({ type: 'show-all-sources' }); return true; }
  const featuredOn = event.target.closest?.('[data-gallery-featured-on]');
  if (featuredOn) { event.preventDefault(); transitionGalleryMain({ type: 'toggle-featured-on' }); return true; }
  const splitAlbums = event.target.closest?.('[data-gallery-split-albums]');
  if (splitAlbums) {
    event.preventDefault();
    transitionGalleryMain({ type: 'set-split-albums', mode: resolveSplitAlbumsSwitchMode() });
    return true;
  }
  const type = event.target.closest?.('[data-gallery-album-type]');
  if (type) {
    event.preventDefault();
    transitionGalleryMain({ type: 'toggle-album-type', albumType: type.dataset.galleryAlbumType });
    return true;
  }
  const familyArtist = event.target.closest?.('[data-gallery-family-artist]');
  if (familyArtist) {
    event.preventDefault();
    transitionGalleryMain({
      type: 'toggle-family-artist',
      artist: familyArtist.dataset.galleryFamilyArtist,
      availableArtists: getGalleryFamilyPanelGroups().map((group) => galleryMainGroupArtist(group)).filter(Boolean),
    });
    return true;
  }
  const info = event.target.closest?.('[data-artist-info-trigger]');
  if (info) { event.preventDefault(); openGalleryArtistInfo(info); return true; }
  const sourcesAnchor = event.target.closest?.('[data-gallery-sources-anchor]');
  if (sourcesAnchor) { event.preventDefault(); openGalleryMainSurface('sources', sourcesAnchor, document.getElementById('gallery-sources-menu')); return true; }
  const familyAnchor = event.target.closest?.('[data-gallery-bar-action="artist-family"]');
  if (familyAnchor) { event.preventDefault(); openGalleryMainSurface('artist-family', familyAnchor, document.getElementById('artist-family-panel')); return true; }
  const typeAnchor = event.target.closest?.('[data-gallery-bar-action="album-types"]');
  if (typeAnchor) {
    event.preventDefault();
    syncGalleryAlbumTypeControls(ensureGalleryMainState(), { opening: true });
    openGalleryMainSurface('album-types', typeAnchor, document.getElementById('gallery-album-types-menu'));
    hydrateDeferredNonAlbumTracksForAlbumTypes();
    return true;
  }
  const nonAlbum = event.target.closest?.('[data-open-non-album-tracks]');
  if (nonAlbum) {
    event.preventDefault();
    const libraryWide = nonAlbum.dataset.libraryWide === '1';
    const explicitArtist = Boolean(String(state.view?.selected_artist || '').trim())
      && String(state.view?.search_context?.selected_artist_source || '').trim() !== 'auto_top_match';
    if (!libraryWide && !explicitArtist) return true;
    if (nonAlbum.disabled || nonAlbum.getAttribute('aria-disabled') === 'true') return true;
    const open = () => {
      openNonAlbumModal({
        libraryWide,
      });
      // Choosing the tree item is the navigation: the phone drawer gives way to the page.
      if (libraryWide && typeof closeArtistsDrawer === 'function' && typeof usesMobilePageLayout === 'function'
        && usesMobilePageLayout()) closeArtistsDrawer();
    };
    const availabilityCurrent = libraryWide || (
      typeof hasHydratedArtistNonAlbumAvailability === 'function' && hasHydratedArtistNonAlbumAvailability()
    );
    if (availabilityCurrent) {
      if (libraryWide || Number(state.view?.non_album_track_count) > 0) open();
      return true;
    }
    // The enabled item's count was answered for an earlier inventory revision (a save or the status poll moved
    // it): the click is never dropped. The count is read again for the current revision, then the page opens.
    const artist = String(state.view?.selected_artist || '').trim();
    Promise.resolve(typeof hydrateArtistNonAlbumAvailability === 'function' ? hydrateArtistNonAlbumAvailability() : 0)
      .then((count) => {
        if (Number(count) > 0 && String(state.view?.selected_artist || '').trim() === artist) open();
        else if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
      })
      .catch((error) => console.warn('[AlbumHaven][Loose Tracks] Failed to read the loose track count.', error));
    return true;
  }
  const sectionEditor = event.target.closest?.('[data-gallery-customize], [data-gallery-fix-types]');
  if (sectionEditor) {
    event.preventDefault();
    // Focus goes back to the Album Types button first: the editor returns it there when it closes.
    closeGalleryMainSurface(true);
    openGallerySectionEditor(sectionEditor.matches('[data-gallery-fix-types]') ? 'types' : 'sections');
    return true;
  }
  const active = galleryMainSurfaceController?.current?.();
  if (active && !active.surface.contains(event.target) && !active.anchor.contains(event.target)) closeGalleryMainSurface(true);
  return false;
}

function initGalleryMain() {
  if (typeof installPanelSelectionBoundary === 'function') installPanelSelectionBoundary();
  ensureGalleryMainState();
  prefetchGallerySourceTotalsForAllScopes();
  galleryMainSurfaceController = createAnchoredSurfaceController();
  const panel = document.querySelector('[data-artist-family-panel]');
  const player = document.querySelector('[data-shell-slot="bottom_player"]');
  galleryFamilyPanelObserver?.disconnect?.();
  galleryFamilyPanelObserver = observeArtistFamilyPanelBounds({ panel, player });
  const scroll = document.getElementById('albums-scroll');
  scroll?.addEventListener('scroll', () => {
    if (galleryMainScrollFrame) return;
    galleryMainScrollFrame = requestAnimationFrame(() => {
      galleryMainScrollFrame = 0;
      // Scrolling only moves the bar's context; the full chrome update stays with view changes.
      updateGalleryMainScrollContext();
      const settled = galleryMainSurfaceController?.current?.();
      if (settled?.key?.startsWith?.('artist:') && settled.surface.getAttribute?.('aria-modal') !== 'true') {
        const previousAnchor = settled.anchor;
        const artist = String(settled.key).slice('artist:'.length);
        const nextAnchor = resolveVisibleGalleryArtistInfoAnchor(settled, scroll);
        if (nextAnchor !== previousAnchor && String(nextAnchor?.dataset?.artist || '') === artist
            && isGalleryArtistInfoAnchorVisible(nextAnchor, scroll)) {
          moveGalleryArtistInfoAnchor(settled, nextAnchor);
        }
        if (String(settled.anchor?.dataset?.artist || '') === artist
            && isGalleryArtistInfoAnchorVisible(settled.anchor, scroll)) {
          // A panel following its divider "i" may pass behind the player, except on the reveal's
          // own scroll and on the gallery's own after a change of the window. The header "i" does not move, so a panel it owns keeps fitting above the player.
          const followsGallery = !settled.anchor.closest?.('[data-gallery-bar-instance="gallery"]');
          if (!followsGallery || (settled.revealScrollTop !== scroll.scrollTop && !keepsGalleryArtistInfoResizeFit(settled))) {
            settled.revealScrollTop = null;
            settled.surface.style?.removeProperty?.('--artist-info-panel-max-height');
            settled.surface.style?.removeProperty?.('--artist-info-body-max-height');
          }
          positionGalleryAnchoredSurface(settled.surface, settled.anchor, 'left');
          const viewportBottom = getGalleryArtistInfoViewportBottom();
          if (!followsGallery && Number(settled.surface.getBoundingClientRect?.().bottom || 0) > viewportBottom) {
            constrainGalleryArtistInfoSurface(settled.surface, settled.anchor, viewportBottom);
          }
        } else {
          closeGalleryMainSurface(false);
        }
      }
    });
  }, { passive: true });
  window.addEventListener('album-haven:artist-tree-settled', updateGalleryMainChrome);
  window.addEventListener('resize', () => {
    updateGalleryMainChrome();
    keepGalleryArtistInfoThroughResize();
  });
  if (!galleryFamilyDragHandlersBound) {
    galleryFamilyDragHandlersBound = true;
    const prefetchedPortraits = new Set();
    const prefetchPortrait = event => {
      const anchor = event.target.closest?.('[data-artist-info-trigger]');
      if (!anchor) return;
      const artist = anchor.dataset.artist;
      const group = findGalleryMainGroup(artist) || {};
      const { imageUrl } = resolveGalleryArtistInfo(group, artist);
      if (!imageUrl || prefetchedPortraits.has(imageUrl)) return;
      prefetchedPortraits.add(imageUrl);
      const image = new Image();
      image.decoding = 'async';
      image.src = imageUrl;
    };
    document.addEventListener('pointerover', prefetchPortrait);
    document.addEventListener('focusin', prefetchPortrait);

    const paint = createGalleryFamilyPaintController((artist) => {
      transitionGalleryMain({
        type: 'toggle-family-artist', artist,
        availableArtists: getGalleryFamilyPanelGroups().map(galleryMainGroupArtist).filter(Boolean),
      });
    });
    let pointerId = null;
    let suppressClick = false;
    const pillAt = event => document.elementFromPoint(event.clientX, event.clientY)?.closest?.('[data-gallery-family-artist]');
    const visit = pill => {
      if (pill) paint.visit(pill.dataset.galleryFamilyArtist, pill.getAttribute('aria-pressed') === 'true');
    };
    document.addEventListener('pointerdown', event => {
      suppressClick = false;
      if (event.button !== 0 || event.pointerType !== 'mouse') return;
      const pill = event.target.closest?.('[data-gallery-family-artist]');
      if (!pill) return;
      event.preventDefault();
      pointerId = event.pointerId;
      suppressClick = true;
      pill.focus({ preventScroll: true });
      paint.begin(pill.dataset.galleryFamilyArtist, pill.getAttribute('aria-pressed') === 'true');
    });
    document.addEventListener('pointermove', event => {
      if (pointerId !== event.pointerId) return;
      if (!(event.buttons & 1)) { pointerId = null; paint.end(); return; }
      visit(pillAt(event));
    });
    const finish = event => {
      if (pointerId !== event.pointerId) return;
      if (event.type === 'pointerup') visit(pillAt(event));
      pointerId = null;
      paint.end();
    };
    document.addEventListener('pointerup', finish);
    document.addEventListener('pointercancel', finish);
    window.addEventListener('blur', () => { pointerId = null; paint.end(); });
    document.addEventListener('click', event => {
      if (!suppressClick || event.detail === 0) return;
      suppressClick = false;
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
  }
  document.addEventListener('keydown', (event) => {
    if (handleSplitAlbumsSwitchKeydown(event)) return;
    if (event.key === 'Escape' && galleryMainSurfaceController?.current?.()) {
      event.preventDefault();
      closeGalleryMainSurface(true);
    }
  });
  const recentSearch = document.getElementById('recent-search-popover');
  if (recentSearch) recentSearch.dataset.anchoredSurface = 'search-suggestions';
  updateGalleryMainChrome();
  openAlbumTopFromLocation();
  openSeriesViewFromLocation();
}

// The page renders unsearched browsing first; an Album Top's URL (a reload, a shared link) then opens it.
function openAlbumTopFromLocation() {
  const locationState = typeof parseBrowserUrlState === 'function' ? parseBrowserUrlState(window.location.href) : {};
  if (resolveViewAlbumTop(locationState) && !state.view.selected_album_top) void showAlbumTopGallery(locationState, false);
}

// The page renders unsearched browsing first; a Series view URL (reload, shared link)
// then opens its series, unless a series is already shown.
function openSeriesViewFromLocation() {
  const locationState = typeof parseBrowserUrlState === 'function' ? parseBrowserUrlState(window.location.href) : {};
  if (typeof resolveViewSeries === 'function' && resolveViewSeries(locationState) && !state.view.selected_series) {
    void fetchAndRender(buildUrl(locationState), false);
  }
}

function createGalleryFamilyPaintController(toggle) {
  let selected = null;
  const visited = new Set();
  function visit(artist, currentSelected) {
    if (selected === null || !artist || visited.has(artist)) return;
    visited.add(artist);
    if (currentSelected !== selected) toggle(artist);
  }
  return {
    begin(artist, currentSelected) {
      visited.clear(); selected = !currentSelected; visit(artist, currentSelected);
    },
    visit,
    end() { selected = null; visited.clear(); },
  };
}

// Non-artist mobile contexts may wrap long names. Artist headers first move controls
// to the metadata row, then ellipsize only when the full title row still cannot fit.
// Measure only when visible title content or window width changes, never on every scroll frame.
function syncGalleryBarNameFit(bar, name) {
  if (!bar?.classList || !name) return;
  // A header painted before it is laid out (width 0) measures again once it has its size.
  if (!bar.galleryNameFitObserver && typeof ResizeObserver === 'function') {
    bar.galleryNameFitObserver = new ResizeObserver(() => {
      const currentName = bar.querySelector?.('[data-gallery-context-name]');
      if (currentName) syncGalleryBarNameFit(bar, currentName);
    });
    bar.galleryNameFitObserver.observe(bar);
    // A button that appears later narrows the labels' line without resizing the bar.
    const actions = bar.querySelector?.('.gallery-bar__actions');
    if (actions) bar.galleryNameFitObserver.observe(actions);
  }
  // A hidden bar (a mobile page covers the gallery) has nothing to measure; its fitted rows stay
  // as they were so the gallery is not shown with a shorter bar for a frame.
  if (bar.getClientRects?.().length === 0) return;
  const contextKind = String(bar.dataset.galleryContextKind || '');
  const metadata = bar.querySelector?.('[data-gallery-context-metadata]')?.textContent || '';
  const summary = bar.querySelector?.('[data-gallery-context-summary]')?.textContent || '';
  const key = `${name.textContent}|${metadata}|${summary}|${window.innerWidth}|${bar.clientWidth}|${bar.querySelector?.('.gallery-bar__actions')?.clientWidth || 0}|${bar.querySelector?.('[data-artist-info-trigger]') ? 1 : 0}|${contextKind}`;
  if (bar.dataset.galleryNameFitKey === key) return;
  bar.dataset.galleryNameFitKey = key;
  bar.classList.remove('is-name-wrapping');
  bar.classList.remove('is-controls-below');
  // A series header is fitted as an artist header is: one name line, and the controls move below before it is cut.
  if (contextKind === 'series') {
    if (name.scrollWidth > name.clientWidth + 1) bar.classList.add('is-controls-below');
    return;
  }
  if (contextKind === 'artist' || contextKind === 'single-artist') {
    if (name.scrollWidth > name.clientWidth + 1) bar.classList.add('is-controls-below');
    const fittedLabels = '.gallery-bar__summary .gallery-bar__artist-genre, '
      + '[data-gallery-context-mobile-summary] :is(.gallery-bar__artist-country, .gallery-bar__artist-genre)';
    Array.from(bar.querySelectorAll?.(fittedLabels) || []).forEach((pill) => { pill.hidden = false; });
    // Owner (MOBILE-SETTINGS-HEADER 6, 2026-11-22): on every width a label that does not fit before the
    // line's end is dropped whole, with every label after it; none is ever cut.
    [
      bar.querySelector?.('.gallery-bar__summary .gallery-bar__artist-genres'),
      bar.querySelector?.('[data-gallery-context-mobile-summary]'),
    ].filter((container) => container?.getClientRects?.().length).forEach((container) => {
      const right = container.getBoundingClientRect().right;
      let overflowed = false;
      container.querySelectorAll('.gallery-bar__artist-country, .gallery-bar__artist-genre').forEach((pill) => {
        overflowed = overflowed || pill.getBoundingClientRect().right > right + 1;
        pill.hidden = overflowed;
      });
    });
    return;
  }
  if (Number(window.innerWidth) > 900) return;
  if (name.scrollWidth > name.clientWidth + 1) bar.classList.add('is-name-wrapping');
}

// Owner 2026-12-05: a search that also matches loose tracks opens the auto-hidden side bar once, so its dot shows;
// matches only on the gallery page on screen leave it hidden. Redraws for the same search never reopen it.
let looseTrackMatchRailRevealedFor = '';
function revealHiddenRailForLooseTrackMatches(looseTracksMatches) {
  const query = String(state.view?.query || '').trim();
  if (!query || !looseTracksMatches) return;
  if (looseTrackMatchRailRevealedFor === query) return;
  looseTrackMatchRailRevealedFor = query;
  const rail = document.getElementById('shell-navigation-rail');
  if (!rail?.classList?.contains?.('is-library-mode-rail-hidden')) return;
  if (typeof isArtistsDrawerMobileViewport === 'function' && isArtistsDrawerMobileViewport()) return;
  if (typeof setDesktopLibraryModeRailVisibleAndRefit === 'function') setDesktopLibraryModeRailVisibleAndRefit(true);
}
