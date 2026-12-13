const MOBILE_ARTISTS_DRAWER_MEDIA_QUERY = '(max-width: 900px)';
const ARTIST_TREE_SETTLED_EVENT = 'album-haven:artist-tree-settled';
const ARTIST_TREE_TOGGLE_STARTING_EVENT = 'album-haven:artist-tree-toggle-starting';
let cancelPendingArtistTreeResize = null;

function isArtistsDrawerElement(value) {
  return Boolean(
    value
    && typeof value === 'object'
    && value.classList
    && typeof value.setAttribute === 'function'
  );
}

function getArtistsDrawerElements() {
  return {
    button: document.getElementById('artists-drawer-button'),
    rail: document.getElementById('shell-navigation-rail'),
    backdrop: document.getElementById('shell-navigation-rail-backdrop'),
  };
}

function getArtistTreeFoldElements() {
  return {
    shell: document.getElementById('app-shell'),
    button: document.getElementById('artist-tree-fold-button'),
    navigationButton: document.getElementById('artist-tree-navigation-button'),
    expandedTree: document.getElementById('artist-tree-expanded'),
    compactNavigation: document.getElementById('shell-navigation-compact'),
    rail: document.getElementById('shell-navigation-rail'),
    list: document.getElementById('sidebar-list'),
  };
}

function getArtistsDrawerNavigationContentKind(view = state.view || {}) {
  return String(view?.shell_layout?.slots?.navigation_rail?.content_kind || 'artists_sidebar')
    .trim()
    .toLowerCase();
}

function canUseArtistsDrawerForCurrentView() {
  const contentKind = getArtistsDrawerNavigationContentKind();
  return contentKind === 'artists_sidebar'
    || (contentKind === 'custom_collections'
      && document.getElementById('shell-navigation-rail')?.getAttribute('data-library-navigation-mode') === 'artists');
}

function isArtistsDrawerMobileViewport() {
  if (typeof window?.matchMedia === 'function') {
    return Boolean(window.matchMedia(MOBILE_ARTISTS_DRAWER_MEDIA_QUERY).matches);
  }
  return Number(window?.innerWidth || 0) <= 900;
}

function syncArtistsDrawerVisibility() {
  const { button, rail, backdrop } = getArtistsDrawerElements();
  const isMobile = isArtistsDrawerMobileViewport();
  const supportsArtistsDrawer = canUseArtistsDrawerForCurrentView();
  const isDrawerVisible = Boolean(isMobile && supportsArtistsDrawer);
  if (!isDrawerVisible) {
    state.ui.artistsDrawerOpen = false;
  }
  const isOpen = Boolean(isDrawerVisible && state.ui.artistsDrawerOpen);

  if (isArtistsDrawerElement(button)) {
    button.hidden = !isDrawerVisible;
    button.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
  }

  if (isArtistsDrawerElement(rail)) {
    rail.classList.toggle('is-mobile-drawer', isDrawerVisible);
    rail.classList.toggle('is-mobile-drawer-open', isOpen);
    rail.setAttribute('aria-hidden', isDrawerVisible && !isOpen ? 'true' : 'false');
    rail.inert = isDrawerVisible && !isOpen;
    const mobileLibraryButton = document.getElementById('mobile-library-button');
    mobileLibraryButton?.setAttribute('aria-expanded', String(isOpen));
    document.getElementById('mobile-page-library-button')?.setAttribute('aria-expanded', String(isOpen));
    if (isOpen) {
      mobileLibraryButton?.removeAttribute('data-search-results');
      mobileLibraryButton?.removeAttribute('aria-description');
    }
  }

  if (isArtistsDrawerElement(backdrop)) {
    backdrop.hidden = !isOpen;
  }

  document.body?.classList?.toggle('artists-drawer-open', isOpen);
  syncArtistTreeFoldVisibility();
}

function syncArtistTreeFoldVisibility(options = {}) {
  const {
    shell, button, navigationButton, expandedTree, compactNavigation, rail, list,
  } = getArtistTreeFoldElements();
  const canFold = !isArtistsDrawerMobileViewport() && canUseArtistsDrawerForCurrentView();
  if (state.ui.artistTreeFolded === null || state.ui.artistTreeFolded === undefined) {
    const savedFolded = state.ui.shellLayoutPreferences?.artistTreeFolded;
    state.ui.artistTreeFolded = typeof savedFolded === 'boolean'
      ? savedFolded
      : rail?.dataset?.shellDefaultCollapsed === 'true';
  }
  const isFolded = Boolean(canFold && state.ui.artistTreeFolded);
  const isTransitioning = Boolean(canFold && options.transitioning);
  const isExpanding = Boolean(isTransitioning && !isFolded);
  shell?.classList?.toggle('is-artist-tree-folded', isFolded);
  rail?.classList?.toggle('is-folded', isFolded);
  rail?.classList?.toggle('is-transitioning', isTransitioning);
  rail?.classList?.toggle('is-expanding', isExpanding);
  if (button) {
    button.hidden = !canFold || isFolded;
    button.setAttribute('aria-expanded', isFolded ? 'false' : 'true');
    const label = showsSeriesTree() ? 'Collapse Series Tree' : 'Collapse Artist Tree';
    button.setAttribute('aria-label', label);
    button.setAttribute('title', label);
  }
  if (navigationButton) {
    navigationButton.hidden = !(isFolded || isExpanding);
    navigationButton.setAttribute('aria-expanded', isFolded ? 'false' : 'true');
  }
  if (expandedTree) expandedTree.hidden = isFolded;
  if (compactNavigation) compactNavigation.hidden = !(isFolded || isExpanding);
  if (list) list.hidden = isFolded;
  document.documentElement?.style?.setProperty('--compact-rail-width', isFolded ? '64px' : '240px');
  if (typeof syncDockedCompactPresentation === 'function') syncDockedCompactPresentation();
  return isFolded;
}

function parseCssTimeMs(value) {
  const text = String(value || '').trim();
  const amount = Number.parseFloat(text);
  if (!Number.isFinite(amount)) return 0;
  return text.endsWith('ms') ? amount : text.endsWith('s') ? amount * 1000 : 0;
}

function scheduleArtistTreeResizeAfterTransition(onSettled = null) {
  cancelPendingArtistTreeResize?.();

  const root = document.documentElement;
  let fallbackTimer = null;
  let settled = false;
  const cleanup = () => {
    root?.removeEventListener?.('transitionend', handleTransitionEnd);
    if (fallbackTimer !== null) clearTimeout(fallbackTimer);
    fallbackTimer = null;
    if (cancelPendingArtistTreeResize === cleanup) cancelPendingArtistTreeResize = null;
  };
  const finish = () => {
    if (settled) return;
    settled = true;
    cleanup();
    onSettled?.();
    window.dispatchEvent(new CustomEvent(ARTIST_TREE_SETTLED_EVENT, {
      detail: { folded: Boolean(state.ui.artistTreeFolded) },
    }));
  };
  const handleTransitionEnd = (event) => {
    if (event.target === root && event.propertyName === '--compact-rail-width') finish();
  };

  root?.addEventListener?.('transitionend', handleTransitionEnd);
  const styles = typeof window.getComputedStyle === 'function' ? window.getComputedStyle(root) : null;
  const duration = parseCssTimeMs(styles?.getPropertyValue?.('--compact-motion-duration'));
  fallbackTimer = setTimeout(finish, duration + 50);
  cancelPendingArtistTreeResize = cleanup;
}

// MusicBrainz Delivery 2, S6: the navigation tree lists series once the rail's Series button
// (or a series opened from album details) chose it. A phone's drawer keeps its artists (how a
// phone reaches the Series list is open).
function showsSeriesTree() {
  return state.ui.navigationTree === 'series' && !isArtistsDrawerMobileViewport();
}

// The folded rail's Series and Artist Tree buttons switch the tree and unfold it; the gallery
// keeps what it shows and nothing in the tree is newly selected.
function openNavigationTree(kind) {
  state.ui.navigationTree = kind === 'series' ? 'series' : 'artists';
  if (kind === 'series') void loadSeriesTree();
  // Series share the artists' tree slot: leave Loose Tracks' tree, then mark the chosen rail button.
  if (typeof syncLibraryNavigationMode === 'function') syncLibraryNavigationMode('artists');
  const series = state.ui.navigationTree === 'series';
  [['series-tree-navigation-button', series], ['artist-tree-navigation-button', !series]].forEach(([id, selected]) => {
    const button = document.getElementById(id);
    button?.classList.toggle('is-selected', selected);
    button?.setAttribute('aria-pressed', String(selected));
  });
  renderSidebar();
  syncArtistTreeFoldVisibility();
  if (state.ui.artistTreeFolded) toggleArtistTreeFold();
}

// The Series tree for any gallery; a Series view brings its own.
async function loadSeriesTree() {
  const params = new URLSearchParams();
  (state.view?.visible_library_categories || []).forEach((category) => params.append('category', category));
  try {
    const response = await fetch(`/series-tree?${params}`, { headers: { Accept: 'application/json' } });
    if (!response.ok) return false;
    state.ui.seriesTree = (await response.json()).series_sidebar || [];
  } catch (_error) {
    return false;
  }
  if (showsSeriesTree()) renderSidebar();
  return true;
}

function toggleArtistTreeFold() {
  if (isArtistsDrawerMobileViewport() || !canUseArtistsDrawerForCurrentView()) return false;
  const activeGallerySurface = typeof galleryMainSurfaceController !== 'undefined'
    ? galleryMainSurfaceController?.current?.()
    : null;
  if (activeGallerySurface?.key?.startsWith?.('artist:')
    && typeof closeGalleryMainSurface === 'function') {
    closeGalleryMainSurface(false);
  }
  const { button, navigationButton, rail } = getArtistTreeFoldElements();
  const moveFocusWithinRail = Boolean(rail?.contains?.(document.activeElement));
  const wasFolded = Boolean(state.ui.artistTreeFolded);
  const nextFolded = !wasFolded;
  window.dispatchEvent(new CustomEvent(ARTIST_TREE_TOGGLE_STARTING_EVENT, {
    detail: { folded: nextFolded },
  }));
  state.ui.artistTreeFolded = nextFolded;
  state.ui.shellLayoutPreferences = {
    ...(state.ui.shellLayoutPreferences || {}),
    artistTreeFolded: state.ui.artistTreeFolded,
  };
  if (typeof persistShellLayoutPreferences === 'function') persistShellLayoutPreferences();
  const isFolded = syncArtistTreeFoldVisibility({ transitioning: true });
  if (moveFocusWithinRail && isFolded) {
    navigationButton?.focus?.();
  }
  const settleArtistTree = () => {
    if (Boolean(state.ui.artistTreeFolded) !== isFolded) return;
    syncArtistTreeFoldVisibility();
    if (!isFolded && state.ui.pendingSidebarRevealArtist) renderSidebar();
    if (moveFocusWithinRail && !isFolded) button?.focus?.();
  };
  scheduleArtistTreeResizeAfterTransition(settleArtistTree);
  return isFolded;
}

function openArtistsDrawer() {
  if (!isArtistsDrawerMobileViewport() || !canUseArtistsDrawerForCurrentView()) {
    syncArtistsDrawerVisibility();
    return false;
  }
  const rail = document.getElementById('shell-navigation-rail');
  if (typeof activateTriggerSurface === 'function') activateTriggerSurface(rail, () => closeArtistsDrawer({ restoreFocus: false }), { anchor: document.getElementById('mobile-library-button') || document.getElementById('artists-drawer-button') });
  state.ui.artistsDrawerOpen = true;
  syncArtistsDrawerVisibility();
  // REC-007 / MOBILE-EMPTY-SEARCH: a selection the closed drawer could not reveal (an empty search kept
  // the band) is centred once the drawer lays out, as the unfolded desktop tree does.
  if (state.ui.pendingSidebarRevealArtist && typeof renderSidebar === 'function') renderSidebar();
  document.querySelector?.('#artist-tree-expanded [data-close-artists-drawer]')?.focus?.({ preventScroll: true });
  return true;
}

function closeArtistsDrawer(options = {}) {
  const wasOpen = Boolean(state.ui.artistsDrawerOpen);
  state.ui.artistsDrawerOpen = false;
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(document.getElementById('shell-navigation-rail'));
  syncArtistsDrawerVisibility();
  if (wasOpen && options.restoreFocus !== false) {
    (document.getElementById('mobile-library-button') || document.getElementById('artists-drawer-button'))?.focus?.({ preventScroll: true });
  }
  return wasOpen;
}

function toggleArtistsDrawer() {
  if (state.ui.artistsDrawerOpen) {
    return closeArtistsDrawer();
  }
  return openArtistsDrawer();
}

function handleArtistsDrawerClick(event) {
  const seriesButton = event.target.closest('[data-open-series-tree="1"]');
  if (seriesButton) {
    event.preventDefault();
    openNavigationTree('series');
    return true;
  }
  const foldButton = event.target.closest('[data-toggle-artist-tree-fold="1"]');
  if (foldButton) {
    event.preventDefault();
    const navigationButton = foldButton === document.getElementById('artist-tree-navigation-button');
    if (navigationButton && showsSeriesTree()) openNavigationTree('artists');
    else {
      if (navigationButton && typeof syncLibraryNavigationMode === 'function') syncLibraryNavigationMode('artists');
      toggleArtistTreeFold();
    }
    return true;
  }

  const toggleButton = event.target.closest('[data-toggle-artists-drawer="1"]');
  if (toggleButton) {
    event.preventDefault();
    toggleArtistsDrawer();
    return true;
  }

  const closeTarget = event.target.closest('[data-close-artists-drawer="1"], #shell-navigation-rail-backdrop');
  if (closeTarget) {
    event.preventDefault();
    event.stopImmediatePropagation?.();
    closeArtistsDrawer();
    return true;
  }

  if (event.target.closest('#artist-tree-context-menu')) return false;

  if (!state.ui.artistsDrawerOpen || !isArtistsDrawerMobileViewport()) {
    return false;
  }

  const { button, rail } = getArtistsDrawerElements();
  if (rail?.contains?.(event.target) || button?.contains?.(event.target)) {
    return false;
  }
  // The app bar stays visible above the drawer: its controls (the logo's Home, Search, Settings) close the
  // drawer and still do their own job. Only a tap on the dimmed background is consumed (SMALL-19).
  if (event.target.closest('.app-bar a, .app-bar button')) {
    closeArtistsDrawer({ restoreFocus: false });
    return false;
  }

  event.preventDefault();
  event.stopImmediatePropagation?.();
  closeArtistsDrawer();
  return true;
}

function handleArtistsDrawerKeydown(event) {
  if (event.key !== 'Escape' || !state.ui.artistsDrawerOpen || !isArtistsDrawerMobileViewport()) {
    return false;
  }
  event.preventDefault();
  closeArtistsDrawer();
  return true;
}
