const MOBILE_ARTISTS_DRAWER_MEDIA_QUERY = '(max-width: 900px)';
const ARTIST_TREE_SETTLED_EVENT = 'album-haven:artist-tree-settled';
const ARTIST_TREE_TOGGLE_STARTING_EVENT = 'album-haven:artist-tree-toggle-starting';
const ARTIST_TREE_FOLDED_WIDTH = 64;
const ARTIST_TREE_EXPANDED_WIDTH = 320;
// Expanded, with the view buttons hidden.
const ARTIST_TREE_WITHOUT_MODE_RAIL_WIDTH = 261;
const DESKTOP_LIBRARY_MODE_RAIL_HIDE_DELAY_MS = 30000;
let cancelPendingArtistTreeResize = null;
// The pending resize is a fold's or an unfold's, not the view rail hiding or coming back in an unfolded panel.
let artistTreeFoldInMotion = false;
// From the edge's first move until the gallery's settled layout is announced.
let artistTreeShiftUnsettled = false;
function isArtistTreeShiftUnsettled() { return artistTreeShiftUnsettled; }
let desktopLibraryModeRailHideTimer = null;

function syncSideBarWidth(folded) {
  const modeRailHidden = !isArtistsDrawerMobileViewport()
    && document.getElementById('shell-navigation-rail')?.classList?.contains?.('is-library-mode-rail-hidden');
  const width = folded ? ARTIST_TREE_FOLDED_WIDTH
    : modeRailHidden ? ARTIST_TREE_WITHOUT_MODE_RAIL_WIDTH : ARTIST_TREE_EXPANDED_WIDTH;
  document.documentElement?.style?.setProperty('--compact-rail-width', `${width}px`);
}

function setDesktopLibraryModeRailVisible(visible) {
  const rail = document.getElementById('shell-navigation-rail');
  const anchor = document.getElementById('mobile-tree-edge-anchor');
  const canHide = !isArtistsDrawerMobileViewport() && !state.ui.artistTreeFolded;
  const show = !canHide || visible;
  rail?.classList?.toggle('is-library-mode-rail-hidden', !show);
  if (anchor && !isArtistsDrawerMobileViewport()) anchor.hidden = show;
  if (!isArtistsDrawerMobileViewport()) syncSideBarWidth(state.ui.artistTreeFolded);
  if (desktopLibraryModeRailHideTimer !== null) clearTimeout(desktopLibraryModeRailHideTimer);
  desktopLibraryModeRailHideTimer = null;
  desktopLibraryModeRailHideHeld = false;
  if (show && canHide) {
    if (isBackgroundOverlayOpen()) desktopLibraryModeRailHideHeld = true;
    else startDesktopLibraryModeRailHideTimer(rail);
  }
  return show;
}

// Owner 2026-11-18: when the view rail hides or shows on its own, the gallery refits its cards to the width the
// side bar gives back or takes, as it does after a fold; it used to only shift and leave dead space on the right.
function setDesktopLibraryModeRailVisibleAndRefit(visible) {
  const rail = document.getElementById('shell-navigation-rail');
  const wasHidden = Boolean(rail?.classList?.contains?.('is-library-mode-rail-hidden'));
  const shown = setDesktopLibraryModeRailVisible(visible);
  if (wasHidden === shown && !state.ui.artistTreeFolded) scheduleArtistTreeResizeAfterTransition();
  return shown;
}

function startDesktopLibraryModeRailHideTimer(rail) {
  desktopLibraryModeRailHideTimer = setTimeout(() => {
    desktopLibraryModeRailHideTimer = null;
    if (isBackgroundOverlayOpen()) {
      desktopLibraryModeRailHideHeld = true;
      return;
    }
    const focused = rail?.contains?.(document.activeElement);
    setDesktopLibraryModeRailVisibleAndRefit(Boolean(focused));
  }, DESKTOP_LIBRARY_MODE_RAIL_HIDE_DELAY_MS);
}

// Owner 2026-11-17: the side bar never collapses on its own behind an open modal. Its timer waits until the
// modal closes and then starts over; a modal opening before it fires holds it again.
const BACKGROUND_OVERLAY_IDS = [
  'track-modal', 'tag-editor-modal', 'utility-modal', 'cover-lookup-modal', 'non-album-modal', 'image-lightbox',
  'app-confirm-modal', 'app-form-modal', 'cover-lookup-delete-confirm-modal', 'loop-delete-confirm-modal',
  'loop-name-modal', 'repair-confirm-modal', 'repair-progress-overlay', 'tag-edit-confirm-modal',
  'musicbrainz-lookup-results-modal',
];
let desktopLibraryModeRailHideHeld = false;
let backgroundOverlayWatch = null;

function isBackgroundOverlayOpen() {
  return BACKGROUND_OVERLAY_IDS.some((id) => {
    const overlay = document.getElementById(id);
    return Boolean(overlay) && overlay.hidden === false;
  });
}

// The gallery behind a big overlay does not scroll, by any input, until the last overlay is closed; the app can still
// place it. Its scroll bar's room stays, so its grid keeps its width. A form anchored to its control is not one of them.
function holdGalleryBehindOverlays() {
  const gallery = document.getElementById('albums-scroll');
  const anchoredForm = document.getElementById('app-form-modal')?.classList?.contains('app-form-anchored');
  const held = BACKGROUND_OVERLAY_IDS.some((id) => (
    document.getElementById(id)?.hidden === false && !(anchoredForm && id === 'app-form-modal')
  ));
  if (!gallery?.classList || gallery.classList.contains('is-behind-overlay') === held) return;
  if (held) gallery.classList.toggle('has-scroll-bar', gallery.offsetWidth > gallery.clientWidth);
  gallery.classList.toggle('is-behind-overlay', held);
}

function installBackgroundOverlayWatch() {
  if (backgroundOverlayWatch || typeof MutationObserver !== 'function') return;
  backgroundOverlayWatch = new MutationObserver(() => {
    holdGalleryBehindOverlays();
    const rail = document.getElementById('shell-navigation-rail');
    if (isBackgroundOverlayOpen()) {
      if (desktopLibraryModeRailHideTimer === null) return;
      clearTimeout(desktopLibraryModeRailHideTimer);
      desktopLibraryModeRailHideTimer = null;
      desktopLibraryModeRailHideHeld = true;
    } else if (desktopLibraryModeRailHideHeld) {
      desktopLibraryModeRailHideHeld = false;
      startDesktopLibraryModeRailHideTimer(rail);
    }
  });
  BACKGROUND_OVERLAY_IDS.forEach((id) => {
    const overlay = document.getElementById(id);
    if (overlay) backgroundOverlayWatch.observe(overlay, { attributes: true, attributeFilter: ['hidden'] });
  });
  holdGalleryBehindOverlays();
}

function setMobileLibraryModeRailVisible() {
  const rail = document.getElementById('shell-navigation-rail');
  const anchor = document.getElementById('mobile-tree-edge-anchor');
  state.ui.mobileLibraryModeRailVisible = true;
  rail?.classList?.remove('is-mobile-mode-rail-hidden');
  if (anchor && isArtistsDrawerMobileViewport()) anchor.hidden = true;
  return true;
}

function installMobileLibraryModeRailGestures() {
  const rail = document.getElementById('shell-navigation-rail');
  if (!rail || rail.dataset.mobileModeRailGestures === 'true') return;
  rail.dataset.mobileModeRailGestures = 'true';
  const list = document.getElementById('sidebar-list');
  const deferIdleHide = () => {
    if (
      state.ui.mobileLibraryModeRailVisible !== false
      && state.ui.artistsDrawerOpen
      && isArtistsDrawerMobileViewport()
    ) {
      setMobileLibraryModeRailVisible(true);
    } else if (
      !isArtistsDrawerMobileViewport()
      && !state.ui.artistTreeFolded
      && !rail.classList?.contains?.('is-library-mode-rail-hidden')
    ) {
      setDesktopLibraryModeRailVisible(true);
    }
  };
  list?.addEventListener('pointerdown', deferIdleHide, { passive: true });
  list?.addEventListener('scroll', deferIdleHide, { passive: true });
  rail.addEventListener('pointerenter', deferIdleHide, { passive: true });
  rail.addEventListener('pointermove', deferIdleHide, { passive: true });
  rail.addEventListener('focusin', deferIdleHide);
  rail.addEventListener('focusout', deferIdleHide);
  document.addEventListener('pointermove', (event) => {
    if (
      !Number.isFinite(event.clientX)
      || event.clientX > 1
      // A modal over the gallery owns the pointer: the edge never expands the panel behind it (owner 2026-11-16).
      || document.body?.classList?.contains?.('modal-open')
      || isArtistsDrawerMobileViewport()
      || state.ui.artistTreeFolded
      || !rail.classList?.contains?.('is-library-mode-rail-hidden')
    ) return;
    setDesktopLibraryModeRailVisibleAndRefit(true);
  }, { passive: true });
}

// The side panel's sections, all of them: each names its tree's heading and when the main panel shows something of
// its own (`pageOpen`: a page of tracks covers the gallery). The panel works out every selected button from this list,
// so a new section needs only its entry here.
const LIBRARY_NAVIGATION_MODES = {
  artists: { heading: 'Artists' },
  // MusicBrainz Series (D2 S6).
  series: { heading: 'Series', onScreen: (view, pageOpen) => !pageOpen && Boolean(resolveViewSeries(view)) },
  'custom-collections': {
    heading: 'Custom Collections',
    onScreen: (_view, pageOpen) => pageOpen && !playlistPageRef(state.ui?.nonAlbumCollectionName),
  },
  playlists: {
    heading: 'Playlists',
    headerAction: () => newSavedListButtonHtml('playlists'),
    onScreen: (_view, pageOpen) => pageOpen && !['', noSavedListRef('album-tops')].includes(playlistPageRef(state.ui?.nonAlbumCollectionName)),
  },
  'album-tops': {
    heading: 'Album Tops',
    headerAction: () => newSavedListButtonHtml('album-tops'),
    onScreen: (view, pageOpen) => (pageOpen ? playlistPageRef(state.ui?.nonAlbumCollectionName) === noSavedListRef('album-tops')
      : Boolean(resolveViewAlbumTop(view))),
  },
};

function normalizeLibraryNavigationMode(mode) {
  return Object.hasOwn(LIBRARY_NAVIGATION_MODES, mode) ? mode : 'artists';
}

function libraryNavigationFoldLabel(mode = state.ui?.libraryNavigationMode) {
  return mode === 'series' ? 'Collapse Series Tree' : 'Collapse Artist Tree';
}

function syncLibraryNavigationModePresentation(mode) {
  const normalized = normalizeLibraryNavigationMode(mode);
  const heading = document.getElementById('library-navigation-heading');
  if (heading) heading.textContent = LIBRARY_NAVIGATION_MODES[normalized].heading;
  // The section's own button, on the right of its heading. A redraw of the same section leaves it alone.
  const action = document.getElementById('library-navigation-header-action');
  if (action && action.dataset.section !== normalized) {
    action.dataset.section = normalized;
    action.innerHTML = LIBRARY_NAVIGATION_MODES[normalized].headerAction?.() || '';
  }
  const fold = document.getElementById('artist-tree-fold-button');
  const foldLabel = libraryNavigationFoldLabel(normalized);
  fold?.setAttribute('aria-label', foldLabel);
  fold?.setAttribute('title', foldLabel);
  markLibraryNavigationModeButtons(normalized);
}

// The view rail's highlight alone: which tree's button is pressed.
function markLibraryNavigationModeButtons(mode) {
  const normalized = normalizeLibraryNavigationMode(mode);
  document.querySelectorAll?.('[data-library-navigation-mode]').forEach((button) => {
    const selected = button.getAttribute('data-library-navigation-mode') === normalized;
    button.setAttribute('aria-pressed', selected ? 'true' : 'false');
    button.classList?.toggle?.('is-active', selected);
  });
}

// The tree lists collection names and counts from their own bounded request. It never
// waits for the library-wide Loose Tracks payload and never depends on the Artist tree.
// Each answer, with its All Loose Tracks total, is kept under the search it was asked for, so a late answer for
// an older search can never stand in for the current one (audit 2026-11-18). A few recent searches are kept.
const CUSTOM_COLLECTION_CATALOGS_KEPT = 8;
const customCollectionCatalogs = new Map();
const customCollectionCatalogRequests = new Map();
let customCollectionCatalogGeneration = 0;

function libraryInventoryRevision() {
  const revision = Number(state.status?.inventory_mutation_revision);
  return Number.isSafeInteger(revision) ? revision : null;
}

function currentCustomCollectionCatalog(view = state.view || {}) {
  return customCollectionCatalogs.get(customCollectionCatalogUrl(view).search) || null;
}

function storeCustomCollectionCatalog(key, catalog) {
  customCollectionCatalogs.delete(key);
  customCollectionCatalogs.set(key, catalog);
  while (customCollectionCatalogs.size > CUSTOM_COLLECTION_CATALOGS_KEPT) {
    customCollectionCatalogs.delete(customCollectionCatalogs.keys().next().value);
  }
}

// The current search's track total for a collection, or for All Loose Tracks without a name; undefined while
// that search's catalog is not loaded, so no other search's number is shown.
function customCollectionCatalogTrackCount(collectionName = '') {
  const catalog = currentCustomCollectionCatalog();
  if (!catalog) return undefined;
  const count = collectionName === LOOSE_TRACKS_INTERVIEWS_KEY
    ? catalog.interviewsCount
    : collectionName
    ? catalog.collections.find(({ name }) => name === collectionName)?.count
    : catalog.looseTracksCount;
  return Number.isInteger(count) ? count : undefined;
}

function customCollectionCatalogUrl(view = state.view || {}) {
  const url = new URL('/library/custom-collections', 'http://localhost');
  // A search narrows the tree to collections with a matching track (owner 2026-11-17).
  const query = String(view.query || '').trim();
  if (query) url.searchParams.set('q', query);
  // Sorted, so the same sources in another order reuse the loaded catalog instead of asking again.
  [...(view.visible_library_categories || [])].sort()
    .forEach((category) => url.searchParams.append('category', category));
  if (view.gallery_scope) url.searchParams.set('gallery_scope', view.gallery_scope);
  return url;
}

// Owner 2026-11-18/2026-12-05: the Artists tree arrives with the page, the collections tree used to wait for its own
// request on first open (one row for about 2 s). Bootstrap calls this once the gallery has painted: the catalog loads
// at the first idle moment, once per page, so opening the tree paints at once. A save does not reload it in the
// background; the next open does (syncCustomCollectionsAfterTagEdit).
let customCollectionCatalogPrefetched = false;
function prefetchCustomCollectionCatalogWhenIdle() {
  if (customCollectionCatalogPrefetched) return;
  customCollectionCatalogPrefetched = true;
  const run = () => { void loadCustomCollectionCatalog().catch(() => {}); };
  if (typeof requestIdleCallback === 'function') requestIdleCallback(run, { timeout: 1000 });
  else if (typeof scheduleBrowserTimeout === 'function') scheduleBrowserTimeout(run, 0);
}

// The tree draws its rows without artwork; each collection page's artwork then loads in the background, one pass at
// a time (prefetchCustomCollectionArtwork skips artwork it already has).
let customCollectionArtworkPrefetch = null;
function prefetchShownCustomCollectionArtwork(collections) {
  if (customCollectionArtworkPrefetch || typeof prefetchCustomCollectionArtwork !== 'function') return;
  customCollectionArtworkPrefetch = Promise.resolve(prefetchCustomCollectionArtwork(collections.map(({ name }) => name)))
    .finally(() => { customCollectionArtworkPrefetch = null; });
}

// Loads the current search's Custom Collections catalog and opens its best collection when the search just submitted
// asks for that choice. The catalog is cached per search, so redraws reuse it. The Custom Collections buttons' search
// dot is not set here: data-search-match, from the view's loose-track answer, is its only signal (owner 2026-12-12).
async function syncCustomCollectionSearchIndicator() {
  const query = String(state.view?.query || '').trim();
  if (!query) return;
  // Owner 2026-11-18: a search with no artist match must not flash the Artists tree's empty result before its best
  // collection opens; the tree keeps saying "Searching" until that choice is made.
  const deciding = state.ui.customCollectionSearchAutoOpenQuery === query && !state.ui.pendingViewTransition
    && !(Array.isArray(state.view?.artists_sidebar) && state.view.artists_sidebar.length);
  if (deciding) setLibraryTreeSearchLoading(true);
  try {
    await loadCustomCollectionCatalog();
  } catch {
    if (deciding) setLibraryTreeSearchLoading(false);
    // No catalog, no choice: the search stops waiting for one.
    if (state.ui.customCollectionSearchAutoOpenQuery === query) {
      state.ui.customCollectionSearchAutoOpenQuery = '';
      if (typeof renderLooseTracksSearchSettled === 'function') renderLooseTracksSearchSettled();
    }
    return;
  }
  if (String(state.view?.query || '').trim() !== query) return;
  openBestCustomCollectionForSearch(query);
  if (deciding) setLibraryTreeSearchLoading(false);
}

function setLibraryTreeSearchLoading(loading) {
  document.getElementById('artist-tree-expanded')?.classList?.toggle('is-search-loading', Boolean(loading));
}

// Owner 2026-11-18: when the Artists tree finds nothing but a collection does, the search opens the collection
// with the most matching tracks, as it opens the best-matching artist. Only for the search just submitted, once
// its results are in; redraws (a tag edit, a reload of the same view) never open anything, nor over an open page.
function openBestCustomCollectionForSearch(query) {
  const pending = state.ui.customCollectionSearchAutoOpenQuery;
  // A settled view for another search (Home, Back, a newer search) ends an older pending choice (audit 2026-11-18).
  if (pending && pending !== query && !state.ui.pendingViewTransition) state.ui.customCollectionSearchAutoOpenQuery = '';
  if (pending !== query || state.ui.pendingViewTransition) return;
  state.ui.customCollectionSearchAutoOpenQuery = '';
  openBestCustomCollection();
  // A loose-only match keeps the loader searching until this choice (isLibraryLooseTracksSearchPending); it is
  // settled after the page opens over it, so no frame shows "Nothing found" (FTC-LOOSE-OWNER-003).
  if (typeof renderLooseTracksSearchSettled === 'function') renderLooseTracksSearchSettled();
}

function openBestCustomCollection() {
  const collections = currentCustomCollectionCatalog()?.collections || [];
  const view = state.view || {};
  if (
    !(Number(customCollectionCatalogTrackCount()) > 0)
    || (Array.isArray(view.artists_sidebar) && view.artists_sidebar.length)
    || (typeof isEffectivelyEmptyView === 'function' && !isEffectivelyEmptyView(view))
    || document.querySelector?.('#non-album-modal:not([hidden])')
  ) return;
  // A matching loose track in no collection opens All Loose Tracks, already filtered by the search.
  const best = collections.reduce((top, item) => (!top || item.count > top.count ? item : top), null);
  // Opening the page moves the side bar to its tree (syncLibraryNavigationToMainPanel).
  openLooseTracksPage({ collectionName: best?.name || '' });
  if (typeof revealLooseTracksSearchMatch === 'function') void revealLooseTracksSearchMatch();
}

// Owner 2026-11-18: a tag edit that moves tracks between collections shows in the tree at once. Right after
// the edit the counts come from the edited Loose Tracks list; once the save completes (`fresh`), the server's
// catalog replaces them. The tree is redrawn only while it is the one on screen.
function syncCustomCollectionsAfterTagEdit({ fresh = false } = {}) {
  const redraw = (collections) => {
    if (state.ui.libraryNavigationMode === 'custom-collections') renderCustomCollectionNavigation(collections);
  };
  if (fresh) {
    // The saved library outdates every search's catalog, and any answer still on its way.
    customCollectionCatalogs.clear();
    customCollectionCatalogRequests.clear();
    customCollectionCatalogGeneration += 1;
    // Only a tree on screen asks the server now; otherwise the next open fetches it, so a save never adds
    // a catalog query to the browsing that follows it.
    if (state.ui.libraryNavigationMode === 'custom-collections') {
      void loadCustomCollectionCatalog({ fresh: true }).then(redraw, () => {});
    }
    return;
  }
  const view = state.view || {};
  // Counted from the owned library-wide list only: a view refresh can leave an empty copy in the view, which
  // emptied the tree (audit 2026-11-18).
  const tracks = typeof completeLibraryLooseTracks === 'function' ? completeLibraryLooseTracks(view) : null;
  if (!Array.isArray(tracks)) return;
  // During a search the tree counts matches; a list that is not the search's own cannot recount it.
  if (String(view.query || '').trim() && view.library_non_album_tracks_search_matched !== true) return;
  const counts = new Map();
  tracks.forEach((track) => {
    const name = String(track?.custom_collection_name || '').trim();
    if (!name || String(track?.exception_type || '').trim().toLowerCase() !== 'custom collection') return;
    counts.set(name, (counts.get(name) || 0) + 1);
  });
  const collections = [...counts.entries()]
    .map(([name, count]) => ({ name, count }))
    .sort((left, right) => left.name.localeCompare(right.name));
  const key = customCollectionCatalogUrl().search;
  // The recount keeps the loaded catalog's revision: it is a local estimate, not a newer server answer.
  storeCustomCollectionCatalog(key, {
    revision: customCollectionCatalogs.get(key)?.revision ?? null,
    collections,
    looseTracksCount: tracks.length,
    interviewsCount: tracks.filter((track) => trackBelongsToLooseTracksPage(track, LOOSE_TRACKS_INTERVIEWS_KEY)).length,
  });
  redraw(collections);
}

// Owner 2026-11-18 (profile of a slow "fields" search): a submitted search asks for its collections catalog at
// once, beside its gallery request, instead of after the gallery has rendered; the redraw then finds it loaded
// or in flight under the same key.
function prefetchCustomCollectionCatalogForSearch(query) {
  const normalized = String(query || '').trim();
  if (!normalized) return;
  void loadCustomCollectionCatalog({ view: { ...(state.view || {}), query: normalized } }).catch(() => {});
}

const CUSTOM_COLLECTION_CATALOG_DEFERRED_RETRIES = 20;
const CUSTOM_COLLECTION_CATALOG_DEFERRED_DELAY_MS = 750;

function loadCustomCollectionCatalog({ fresh = false, view = state.view || {} } = {}) {
  const url = customCollectionCatalogUrl(view);
  const key = url.search;
  const pending = customCollectionCatalogRequests.get(key);
  if (pending) return pending;
  // A loaded catalog answers again: every sidebar redraw during a search used to refetch it and its artwork.
  const cached = customCollectionCatalogs.get(key);
  if (!fresh && cached) return Promise.resolve(cached.collections);
  const generation = customCollectionCatalogGeneration;
  const revision = libraryInventoryRevision();
  const promise = (async () => {
    let payload = null;
    // A search's tree waits while the server is still building the stored Loose Tracks list (owner 2026-11-21):
    // the skeleton stays and the request is repeated, a few times, instead of showing unsearched counts.
    for (let attempt = 0; ; attempt += 1) {
      const response = await fetch(`${url.pathname}${url.search}`, { headers: { Accept: 'application/json' } });
      payload = await response.json().catch(() => ({}));
      if (!response.ok || payload?.ok === false) {
        throw new Error(payload?.error || `Custom Collections request failed: ${response.status}`);
      }
      if (payload?.deferred !== true) break;
      if (attempt >= CUSTOM_COLLECTION_CATALOG_DEFERRED_RETRIES || generation !== customCollectionCatalogGeneration) {
        throw new Error('Custom Collections are still loading. Try again in a moment.');
      }
      await new Promise(resolve => scheduleBrowserTimeout(resolve, CUSTOM_COLLECTION_CATALOG_DEFERRED_DELAY_MS));
    }
    const collections = (Array.isArray(payload.custom_collections) ? payload.custom_collections : [])
      .map(({ name, count }) => ({ name: String(name || '').trim(), count: Number(count) || 0 }))
      .filter(({ name }) => name)
      .sort((left, right) => left.name.localeCompare(right.name));
    // null while the server's Loose Tracks snapshot is not current: show no number rather than a wrong one.
    const looseTracksCount = Number.isInteger(payload.loose_tracks_count) ? payload.loose_tracks_count : null;
    const interviewsCount = Number.isInteger(payload.interviews_count) ? payload.interviews_count : null;
    if (generation === customCollectionCatalogGeneration) {
      storeCustomCollectionCatalog(key, { revision, collections, looseTracksCount, interviewsCount });
    }
    return collections;
  })();
  customCollectionCatalogRequests.set(key, promise);
  const release = () => {
    if (customCollectionCatalogRequests.get(key) === promise) customCollectionCatalogRequests.delete(key);
  };
  promise.then(release, release);
  return promise;
}

// Only the tree whose page is on screen shows a selection (owner 2026-11-15): while
// library-wide Loose Tracks or a collection is open, the Artists tree selects nothing.
function libraryLooseTracksPageOpen() {
  return Boolean(document.querySelector?.('#non-album-modal:not([hidden])'))
    && state.ui?.nonAlbumLibraryWide === true;
}

// Owner 2026-11-18: the side bar follows the main panel, from this one place. A Loose Tracks or collection page on
// screen means the Custom Collections tree with that row selected (the Artists tree then selects nothing); a Series
// gallery means the Series tree with that series selected; any other gallery means the Artists tree with the
// gallery's artist selected. A search that found no artist keeps the tree
// shown, because its best match may be a collection, which opens next. It acts only when the main panel changes,
// so the rail buttons can still show the other tree until then.
function libraryNavigationMainPanelKey(view = state.view || {}) {
  if (libraryLooseTracksPageOpen()) {
    return `page:${String(state.ui?.nonAlbumCollectionName || '').trim()}|${String(view.query || '').trim()}`;
  }
  if (resolveViewAlbumTop(view)) return `album-top:${resolveViewAlbumTop(view)}`;
  const series = resolveViewSeries(view);
  if (series) return `series:${series}`;
  return `gallery:${String(view.query || '').trim()}|${String(view.selected_artist || '').trim()}|${view.all_artists_active ? 1 : 0}`;
}

function libraryNavigationModeForMainPanel(view = state.view || {}) {
  const pageOpen = libraryLooseTracksPageOpen();
  return Object.keys(LIBRARY_NAVIGATION_MODES).find((mode) => LIBRARY_NAVIGATION_MODES[mode].onScreen?.(view, pageOpen)) || 'artists';
}

function searchFoundNoArtist(view = state.view || {}) {
  return Boolean(String(view.query || '').trim())
    && !String(view.selected_artist || '').trim()
    && !(Array.isArray(view.artists_sidebar) && view.artists_sidebar.length);
}

// Returns true when it switched the tree (which redraws it); the caller then has nothing left to draw.
function syncLibraryNavigationToMainPanel() {
  // Mid-transition states (a view loading, history closing one page and opening another) are not the main panel.
  if (state.ui.pendingViewTransition) return false;
  if (typeof mobilePageState !== 'undefined' && mobilePageState.restoring) return false;
  // A failed search leaves the main panel as it was: stop waiting for its view.
  if (state.ui.failedGallerySearch) state.ui.libraryNavigationAwaitingQuery = null;
  const awaitingQuery = state.ui.libraryNavigationAwaitingQuery;
  if (typeof awaitingQuery === 'string') {
    if (String(state.view?.query || '').trim() !== awaitingQuery) return false;
    state.ui.libraryNavigationAwaitingQuery = null;
  }
  const key = libraryNavigationMainPanelKey();
  if (key === state.ui.libraryNavigationMainPanelKey) return false;
  const previousKey = String(state.ui.libraryNavigationMainPanelKey || '');
  state.ui.libraryNavigationMainPanelKey = key;
  // A page kept through a search change (a cleared search) shows its tracks for the new search.
  if (key.startsWith('page:') && previousKey.startsWith('page:') && typeof refreshOpenLooseTracksPage === 'function') {
    refreshOpenLooseTracksPage();
  }
  // Owner 2026-12-05: clearing a search that leaves the gallery on the same artist keeps the tree the user is
  // looking at (e.g. Custom Collections); the artist stays selected in the Artists tree, just not on screen.
  if (clearedSearchKeptGalleryArtist(previousKey, key)) return false;
  const mode = libraryNavigationModeForMainPanel();
  if (state.ui.libraryNavigationMode === mode || (mode === 'artists' && searchFoundNoArtist())) return false;
  void setLibraryNavigationMode(mode);
  return true;
}

function clearedSearchKeptGalleryArtist(previousKey, key) {
  const parse = value => {
    const match = /^gallery:(.*)\|(.*)\|([01])$/.exec(String(value || ''));
    return match ? { query: match[1], artist: match[2] } : null;
  };
  const before = parse(previousKey);
  const after = parse(key);
  return Boolean(before && after && before.query && !after.query && before.artist && before.artist === after.artist);
}

// A page opening, switching or closing changes what the tree selects, in whichever tree is shown.
function syncLibraryNavigationAfterPageChange() {
  if (syncLibraryNavigationToMainPanel()) return;
  if (Object.hasOwn(SAVED_LIST_KINDS, state.ui?.libraryNavigationMode)) renderSavedListNavigation(state.ui.libraryNavigationMode);
  else if (state.ui?.libraryNavigationMode === 'custom-collections') syncCustomCollectionNavigationSelection();
  else if (typeof renderSidebar === 'function') renderSidebar();
}

// Redraws the Custom Collections selection after its page opens or closes.
function syncCustomCollectionNavigationSelection() {
  if (state.ui?.libraryNavigationMode !== 'custom-collections') return;
  const catalog = currentCustomCollectionCatalog();
  if (catalog) renderCustomCollectionNavigation(catalog.collections);
}

// collections === null renders placeholders where the named rows will appear.
function renderCustomCollectionNavigation(collections, { failure = '' } = {}) {
  const list = document.getElementById('sidebar-list');
  if (!list) return;
  const pageOpen = libraryLooseTracksPageOpen();
  const activeCollectionName = pageOpen ? String(state.ui?.nonAlbumCollectionName || '').trim() : '';
  const allLooseTracksSelected = pageOpen && !activeCollectionName;
  list.dataset.navigationTree = 'custom-collections';
  // Which search this tree is for, so a new search or a cleared one redraws it. A loading or failed tree is stamped
  // too: its own request redraws it, and status-poll redraws must not retry a failure (audit 2026-11-18).
  list.dataset.customCollectionsSearch = customCollectionCatalogUrl().search;
  list.dataset.sidebarVirtualized = 'false';
  delete list.dataset.sidebarStructureSignature;
  const allLooseTracks = window.NavigationTree.renderItem({
    action: true,
    variant: 'panel',
    key: 'all-loose-tracks',
    label: 'All Loose Tracks',
    count: customCollectionCatalogTrackCount(),
    selected: allLooseTracksSelected,
    disabled: Boolean(String(state.view?.query || '').trim()) && customCollectionCatalogTrackCount() === 0,
    attributes: { 'data-open-loose-tracks': '1' },
  });
  const query = String(state.view?.query || '').trim();
  // Interviews sit under All Loose Tracks as the other Loose Tracks category (owner 2026-11-21). Like a collection,
  // the row shows only once its count is known and above 0, so it never flashes in and out.
  const interviewsCount = customCollectionCatalogTrackCount(LOOSE_TRACKS_INTERVIEWS_KEY);
  const interviews = failure || !(interviewsCount > 0) ? '' : window.NavigationTree.renderItem({
    action: true,
    variant: 'panel',
    key: LOOSE_TRACKS_INTERVIEWS_KEY,
    label: 'Interviews',
    count: interviewsCount,
    selected: activeCollectionName === LOOSE_TRACKS_INTERVIEWS_KEY,
    attributes: { 'data-open-custom-collection': LOOSE_TRACKS_INTERVIEWS_KEY },
  });
  const collectionRows = failure
    ? `<p class="utility-empty-state compact">${escapeHtml(failure)}</p>`
    : collections === null
      ? window.NavigationTree.renderSkeleton({ count: 3 })
      : !collections.length && query && !interviews
        ? window.NavigationTree.renderEmpty({ text: 'No match found' })
      : collections.map(({ name, count }) => window.NavigationTree.renderItem({
        action: true,
        variant: 'panel',
        key: name,
        label: name,
        count,
        selected: name === activeCollectionName,
        attributes: { 'data-open-custom-collection': name },
      })).join('');
  list.innerHTML = `${allLooseTracks}${interviews}${window.NavigationTree.renderSeparator({ label: 'Custom Collections' })}${collectionRows}`;
}

async function setLibraryNavigationMode(mode) {
  const normalized = normalizeLibraryNavigationMode(mode);
  const switched = state.ui.libraryNavigationMode !== normalized;
  state.ui.libraryNavigationMode = normalized;
  syncLibraryNavigationModePresentation(normalized);
  if (normalized === 'artists' || normalized === 'series') {
    const list = document.getElementById('sidebar-list');
    if (list) list.dataset.navigationTree = normalized;
    renderSidebar();
    // Like Custom Collections, only a switch shows the auto-hidden view rail, and the Series tree is read again only
    // for other categories or a changed library.
    if (normalized === 'series') {
      if (switched) setDesktopLibraryModeRailVisible(true);
      if (state.ui.seriesTreeKey !== seriesTreeKey()) await loadSeriesTree();
    }
    return normalized;
  }
  if (Object.hasOwn(SAVED_LIST_KINDS, normalized)) {
    document.getElementById('sidebar-list').dataset.navigationTree = normalized;
    if (switched) setDesktopLibraryModeRailVisible(true);
    await showSavedListNavigation(normalized);
    return normalized;
  }
  const key = customCollectionCatalogUrl().search;
  const cached = customCollectionCatalogs.get(key) || null;
  renderCustomCollectionNavigation(cached ? cached.collections : null);
  // Only a switch to this tree shows the auto-hidden view rail; redraws leave it as it is (audit 2026-11-18).
  if (switched) setDesktopLibraryModeRailVisible(true);
  // The server is asked again only when this search has no catalog or the library changed since it was loaded.
  if (cached && cached.revision === libraryInventoryRevision()) {
    prefetchShownCustomCollectionArtwork(cached.collections);
    return normalized;
  }
  // A newer search or the other tree owns the side bar once this answer arrives; its own redraw shows it.
  const stillShown = () => state.ui.libraryNavigationMode === normalized && customCollectionCatalogUrl().search === key;
  try {
    await loadCustomCollectionCatalog({ fresh: true });
    const loaded = customCollectionCatalogs.get(key);
    // The refreshed list replaces the drawn one only when it differs: redrawing the same rows made them blink.
    const unchanged = cached !== null && loaded !== undefined
      && JSON.stringify([cached.collections, cached.looseTracksCount, cached.interviewsCount])
        === JSON.stringify([loaded.collections, loaded.looseTracksCount, loaded.interviewsCount]);
    if (stillShown() && loaded && !unchanged) renderCustomCollectionNavigation(loaded.collections);
    if (stillShown() && loaded) prefetchShownCustomCollectionArtwork(loaded.collections);
  } catch (error) {
    if (stillShown() && cached === null) {
      renderCustomCollectionNavigation(null, { failure: error?.message || 'Unable to load Custom Collections.' });
    }
  }
  return normalized;
}

function handleLibraryNavigationClick(event) {
  const modeButton = event.target.closest?.('[data-library-navigation-mode]');
  if (modeButton) {
    event.preventDefault();
    if (isArtistsDrawerMobileViewport()) {
      setMobileLibraryModeRailVisible(true);
      if (Number(event.detail || 0) > 0) modeButton.blur?.();
    }
    // The phone's menu button on a playlist or an Album Top opens the tree that list is in.
    const shown = modeButton.getAttribute('data-toggle-artists-drawer') ? libraryNavigationModeForMainPanel() : '';
    void setLibraryNavigationMode(Object.hasOwn(SAVED_LIST_KINDS, shown) ? shown : modeButton.getAttribute('data-library-navigation-mode'));
    return true;
  }
  if (handleSavedListClick(event)) return true;
  const collectionButton = event.target.closest?.('[data-open-custom-collection]');
  const allLooseTracksButton = event.target.closest?.('[data-open-loose-tracks]');
  if (!collectionButton && !allLooseTracksButton) return false;
  event.preventDefault();
  const collectionName = String(collectionButton?.getAttribute('data-open-custom-collection') || '').trim();
  openLooseTracksPage({ collectionName });
  if (isArtistsDrawerMobileViewport()) closeArtistsDrawer({ restoreFocus: false });
  return true;
}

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
  if (!isMobile) setMobileLibraryModeRailVisible(true);
  const supportsArtistsDrawer = canUseArtistsDrawerForCurrentView();
  const isDrawerVisible = Boolean(isMobile && supportsArtistsDrawer);
  if (!isDrawerVisible) {
    state.ui.artistsDrawerOpen = false;
  }
  const isOpen = Boolean(isDrawerVisible && state.ui.artistsDrawerOpen);
  if (isOpen) {
    syncLibraryNavigationModePresentation(
      document.getElementById('sidebar-list')?.dataset?.navigationTree || state.ui.libraryNavigationMode,
    );
  }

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
  installMobileLibraryModeRailGestures();
  installBackgroundOverlayWatch();
  syncArtistTreeFoldVisibility();
  // Owner 2026-12-05: a redraw never brings the auto-hidden view rail back; only the left edge, a fold change or
  // entering the desktop layout does.
  if (!isMobile && lastDrawerSyncWasMobile !== false) setDesktopLibraryModeRailVisible(true);
  lastDrawerSyncWasMobile = isMobile;
}
let lastDrawerSyncWasMobile = null;

let lastSyncedArtistTreeFolded = null;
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
  // A re-sync while the fold motion runs (the compact view buttons also switch the tree, which re-renders it)
  // keeps the motion; only its settle ends it. Cancelling it mid-way made the buttons vanish (owner 2026-11-16).
  // The view rail's own motion is no fold: taken for one, it swapped in the folded panel's buttons for good.
  const isTransitioning = Boolean(canFold && (options.transitioning ?? artistTreeFoldInMotion));
  const isExpanding = Boolean(isTransitioning && !isFolded);
  // While folding, the expanded content stays on screen to fade out behind the moving edge.
  const isCollapsing = Boolean(isTransitioning && isFolded);
  shell?.classList?.toggle('is-artist-tree-folded', isFolded);
  rail?.classList?.toggle('is-folded', isFolded);
  rail?.classList?.toggle('is-transitioning', isTransitioning);
  rail?.classList?.toggle('is-expanding', isExpanding);
  rail?.classList?.toggle('is-collapsing', isCollapsing);
  if (button) {
    button.hidden = !canFold || isFolded;
    button.setAttribute('aria-expanded', isFolded ? 'false' : 'true');
    const label = libraryNavigationFoldLabel();
    button.setAttribute('aria-label', label);
    button.setAttribute('title', label);
  }
  if (navigationButton) {
    navigationButton.hidden = !(isFolded || isExpanding);
    navigationButton.setAttribute('aria-expanded', isFolded ? 'false' : 'true');
  }
  if (expandedTree) expandedTree.hidden = isFolded && !isCollapsing;
  if (compactNavigation) compactNavigation.hidden = !(isFolded || isExpanding);
  if (list) list.hidden = isFolded && !isCollapsing;
  syncSideBarWidth(isFolded);
  if (!isArtistsDrawerMobileViewport() && lastSyncedArtistTreeFolded !== isFolded) setDesktopLibraryModeRailVisible(true);
  lastSyncedArtistTreeFolded = isFolded;
  if (typeof syncDockedCompactPresentation === 'function') syncDockedCompactPresentation();
  return isFolded;
}

// Owner 2026-11-16: folding and unfolding reassemble the panel. The compact view buttons travel between
// their expanded places (the view rail) and their collapsed places while the edge moves and the text fades;
// the expanded and compact buttons are matched by data-library-navigation-mode.
// Owner 2026-11-17: the buttons must move with the edge. A separate button animation ran smoothly while the
// edge, which re-lays out the gallery every frame, stepped behind it on a busy machine. Each button now records
// its full travel per pixel of rail width, and CSS derives its offset from the same animated
// --compact-rail-width as the edge, so both are drawn in the same frames.
function setLibraryViewButtonTravel({ compactNavigation, expandedTree }) {
  const expanded = new Map([...(expandedTree?.querySelectorAll?.('.library-navigation-mode-rail [data-library-navigation-mode]') || [])]
    .map((button) => [button.getAttribute('data-library-navigation-mode'), button]));
  compactNavigation?.querySelectorAll?.('[data-library-navigation-mode]').forEach((button) => {
    const target = expanded.get(button.getAttribute('data-library-navigation-mode'));
    if (!target?.getBoundingClientRect || !button.style) return;
    clearLibraryViewButtonTravel(button);
    const from = target.getBoundingClientRect();
    const to = button.getBoundingClientRect();
    const span = ARTIST_TREE_EXPANDED_WIDTH - ARTIST_TREE_FOLDED_WIDTH;
    button.style.setProperty('--fold-travel-x', String((from.left - to.left) / span));
    button.style.setProperty('--fold-travel-y', String((from.top - to.top) / span));
  });
}

function clearLibraryViewButtonTravel(button) {
  button.style?.removeProperty?.('--fold-travel-x');
  button.style?.removeProperty?.('--fold-travel-y');
}

function parseCssTimeMs(value) {
  const text = String(value || '').trim();
  const amount = Number.parseFloat(text);
  if (!Number.isFinite(amount)) return 0;
  return text.endsWith('ms') ? amount : text.endsWith('s') ? amount * 1000 : 0;
}

// The gallery's hook for the end of a fold (VirtualArtistGrid.finishArtistTreeFoldMotion, given at its
// construction): called with the announcement when the panel edge settles, it returns whether it will call it once
// the gallery has drawn its final layout. It always does, by its last frame or when its preview ends otherwise.
let artistTreeFoldMotionFinisher = null;
// Counts the toggles that wait for the edge, so a late announcement of a replaced one is dropped.
let artistTreeSettleGeneration = 0;
function setArtistTreeFoldMotionFinisher(finisher) {
  artistTreeFoldMotionFinisher = typeof finisher === 'function' ? finisher : null;
}

function announceArtistTreeSettled() {
  artistTreeShiftUnsettled = false;
  window.dispatchEvent(new CustomEvent(ARTIST_TREE_SETTLED_EVENT, {
    detail: { folded: Boolean(state.ui.artistTreeFolded) },
  }));
}

function scheduleArtistTreeResizeAfterTransition(onSettled = null) {
  cancelPendingArtistTreeResize?.();

  const root = document.documentElement;
  let fallbackTimer = null;
  let settled = false;
  let edgeMoving = false;
  const cleanup = () => {
    root?.removeEventListener?.('transitionrun', handleTransitionRun);
    root?.removeEventListener?.('transitionend', handleTransitionEnd);
    root?.removeEventListener?.('transitioncancel', handleTransitionEnd);
    if (fallbackTimer !== null) clearTimeout(fallbackTimer);
    fallbackTimer = null;
    if (cancelPendingArtistTreeResize === cleanup) cancelPendingArtistTreeResize = null;
    artistTreeFoldInMotion = false;
  };
  const generation = ++artistTreeSettleGeneration;
  // Announces once, unless a later toggle has started since.
  let announced = false;
  const announce = () => {
    if (announced || generation !== artistTreeSettleGeneration) return;
    announced = true;
    announceArtistTreeSettled();
  };
  const finish = () => {
    if (settled) return;
    settled = true;
    cleanup();
    onSettled?.();
    // The gallery may still be drawing the end of its fold when the edge settles (owner 2026-12-11): it then draws
    // its final layout and calls back, and the settled reflow takes over from there. With nothing to draw, or no
    // gallery, the tree is announced at once.
    if (!artistTreeFoldMotionFinisher?.(announce)) announce();
  };
  const isEdge = event => event.target === root && event.propertyName === '--compact-rail-width';
  const handleTransitionRun = (event) => {
    if (isEdge(event)) edgeMoving = true;
  };
  // A toggle during the motion replaces the edge's transition, and the replaced one is cancelled after this toggle
  // has started listening (owner 2026-12-12, Sandbox1 recording: folding back mid-motion settled the gallery at the
  // half-open width, and the edge's later travel reflowed it without its anchor, toward the top). Only an end of
  // this toggle's own transition, which has run, settles; with no transition of its own, the timer does.
  const handleTransitionEnd = (event) => {
    if (isEdge(event) && edgeMoving) finish();
  };

  root?.addEventListener?.('transitionrun', handleTransitionRun);
  root?.addEventListener?.('transitionend', handleTransitionEnd);
  root?.addEventListener?.('transitioncancel', handleTransitionEnd);
  const styles = typeof window.getComputedStyle === 'function' ? window.getComputedStyle(root) : null;
  const duration = parseCssTimeMs(styles?.getPropertyValue?.('--compact-motion-duration'));
  // The edge's transition starts at the next frame, later on a busy one, so the timer can fire while the edge is
  // still easing its last pixel in. The tree settles when that transition ends or is cancelled (owner 2026-12-11):
  // a gallery settled early jumps its cards the rest of the way. The timer alone settles a motion with no transition.
  fallbackTimer = setTimeout(() => {
    if (!edgeMoving) finish();
  }, duration + 50);
  cancelPendingArtistTreeResize = cleanup;
  artistTreeShiftUnsettled = true;
  artistTreeFoldInMotion = onSettled !== null;
}

// The Series mode's tree, the same for every gallery: read for the shown categories and kept until they or the
// library change.
function seriesTreeParams() {
  const params = new URLSearchParams();
  (state.view?.visible_library_categories || []).forEach((category) => params.append('category', category));
  return params;
}

function seriesTreeKey() {
  return `${seriesTreeParams()}|${libraryInventoryRevision()}`;
}

// Redraws asking for the same tree share one request; `fresh` (a saved series kind) always asks again.
let seriesTreeRequest = null;
// While the server first fills the Series tree it answers with progress; one pending re-ask follows while the
// Series mode shows, and redraws meanwhile ask nothing.
const SERIES_TREE_RETRY_MS = 3000;
let seriesTreeRetry = null;

function retrySeriesTree() {
  if (seriesTreeRetry !== null) return;
  seriesTreeRetry = setTimeout(() => {
    seriesTreeRetry = null;
    if (state.ui.libraryNavigationMode === 'series') loadSeriesTree();
  }, SERIES_TREE_RETRY_MS);
}

function loadSeriesTree({ fresh = false } = {}) {
  const key = seriesTreeKey();
  if (!fresh && seriesTreeRequest?.key === key) return seriesTreeRequest.promise;
  if (!fresh && seriesTreeRetry !== null) return Promise.resolve(false);
  const promise = (async () => {
    try {
      const response = await fetch(`/series-tree?${seriesTreeParams()}`, { headers: { Accept: 'application/json' } });
      if (!response.ok) return false;
      const body = await response.json();
      state.ui.seriesTreeIndexing = body.series_sidebar ? null : (body.indexing || null);
      if (state.ui.seriesTreeIndexing) {
        retrySeriesTree();
      } else {
        state.ui.seriesTree = body.series_sidebar || [];
        state.ui.seriesTreeKey = key;
      }
    } catch (_error) {
      return false;
    } finally {
      if (seriesTreeRequest?.promise === promise) seriesTreeRequest = null;
    }
    if (state.ui.libraryNavigationMode === 'series') renderSidebar();
    return true;
  })();
  seriesTreeRequest = { key, promise };
  return promise;
}

// `instant` skips the rail animation: a search that opens the tree must not render its
// first results at the folded width and then shift them while the rail grows.
function toggleArtistTreeFold({ instant = false } = {}) {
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
  const root = document.documentElement;
  // An animated toggle tells the gallery the edge's travel, so it can resize continuously with it.
  const railFrom = Number.parseFloat(window.getComputedStyle?.(root)?.getPropertyValue?.('--compact-rail-width'));
  window.dispatchEvent(new CustomEvent(ARTIST_TREE_TOGGLE_STARTING_EVENT, {
    detail: {
      folded: nextFolded,
      ...(instant ? {} : {
        railWidth: {
          from: Number.isFinite(railFrom) ? railFrom : (wasFolded ? ARTIST_TREE_FOLDED_WIDTH : ARTIST_TREE_EXPANDED_WIDTH),
          to: nextFolded ? ARTIST_TREE_FOLDED_WIDTH : ARTIST_TREE_EXPANDED_WIDTH,
        },
      }),
    },
  }));
  state.ui.artistTreeFolded = nextFolded;
  state.ui.shellLayoutPreferences = {
    ...(state.ui.shellLayoutPreferences || {}),
    artistTreeFolded: state.ui.artistTreeFolded,
  };
  if (typeof persistShellLayoutPreferences === 'function') persistShellLayoutPreferences();
  // Owner 2026-12-28: a section can be looked through without opening anything in it. That lasts while the panel is
  // open: a folded panel shows no tree, so its selected button is always the section the main panel shows.
  // The collapsed rail marks the page on screen: a tree only browsed, with no item picked, is put back. One motion:
  // the highlight moves as the collapse starts, and the panel keeps the browsed tree until it is out of sight (its
  // heading and rows swapped under the user's eyes while it was still folding). Expanding again first keeps it.
  const mainPanelMode = libraryNavigationModeForMainPanel();
  const putBack = nextFolded && normalizeLibraryNavigationMode(state.ui.libraryNavigationMode) !== mainPanelMode;
  markLibraryNavigationModeButtons(putBack ? mainPanelMode : state.ui.libraryNavigationMode);
  if (instant) root?.setAttribute?.('data-shell-motion', 'instant');
  const isFolded = syncArtistTreeFoldVisibility({ transitioning: !instant });
  const { compactNavigation, expandedTree } = getArtistTreeFoldElements();
  if (!instant) setLibraryViewButtonTravel({ compactNavigation, expandedTree });
  if (moveFocusWithinRail && isFolded) {
    navigationButton?.focus?.();
  }
  const settleArtistTree = () => {
    if (Boolean(state.ui.artistTreeFolded) !== isFolded) return;
    syncArtistTreeFoldVisibility();
    if (putBack) void setLibraryNavigationMode(mainPanelMode);
    // The expanded view rail takes over exactly where the travelling compact buttons stopped.
    compactNavigation?.querySelectorAll?.('[data-library-navigation-mode]')
      .forEach(clearLibraryViewButtonTravel);
    if (!isFolded && state.ui.pendingSidebarRevealArtist) renderSidebar();
    if (moveFocusWithinRail && !isFolded) button?.focus?.();
  };
  if (instant) {
    cancelPendingArtistTreeResize?.();
    window.getComputedStyle?.(root)?.getPropertyValue?.('--compact-rail-width');
    settleArtistTree();
    announceArtistTreeSettled();
    scheduleBrowserAnimationFrame(() => root?.removeAttribute?.('data-shell-motion'));
    return isFolded;
  }
  scheduleArtistTreeResizeAfterTransition(settleArtistTree);
  return isFolded;
}

// The opener the user sees: the gallery or Loose Tracks page hamburger. The tablet "Artists" button comes first in
// the page and is un-hidden on a phone too, where its CSS keeps it off screen and it cannot take focus.
function visibleArtistsDrawerOpener() {
  const openers = Array.from(document.querySelectorAll?.('[data-toggle-artists-drawer="1"]:not([hidden])') || []);
  return openers.find(opener => opener.getClientRects?.().length) || document.getElementById('artists-drawer-button');
}

function openArtistsDrawer() {
  if (!isArtistsDrawerMobileViewport() || !canUseArtistsDrawerForCurrentView()) {
    syncArtistsDrawerVisibility();
    return false;
  }
  const rail = document.getElementById('shell-navigation-rail');
  if (typeof activateTriggerSurface === 'function') activateTriggerSurface(rail, () => closeArtistsDrawer({ restoreFocus: false }), { anchor: visibleArtistsDrawerOpener() });
  state.ui.artistsDrawerOpen = true;
  syncArtistsDrawerVisibility();
  setMobileLibraryModeRailVisible(true);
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
  if (wasOpen && options.restoreFocus !== false) visibleArtistsDrawerOpener()?.focus?.({ preventScroll: true });
  return wasOpen;
}

function toggleArtistsDrawer() {
  if (state.ui.artistsDrawerOpen) {
    return closeArtistsDrawer();
  }
  return openArtistsDrawer();
}

function handleArtistsDrawerClick(event) {
  const modeRailAnchor = event.target.closest('[data-reveal-library-mode-rail="1"]');
  if (modeRailAnchor) {
    event.preventDefault();
    if (isArtistsDrawerMobileViewport()) setMobileLibraryModeRailVisible(true);
    else setDesktopLibraryModeRailVisible(true);
    document.querySelector?.('.library-navigation-mode-action.is-active')?.focus?.({ preventScroll: true });
    return true;
  }
  const foldButton = event.target.closest('[data-toggle-artist-tree-fold="1"]');
  if (foldButton) {
    event.preventDefault();
    const mode = foldButton.getAttribute?.('data-library-navigation-mode');
    if (mode && typeof setLibraryNavigationMode === 'function') void setLibraryNavigationMode(mode);
    toggleArtistTreeFold();
    return true;
  }

  const toggleButton = event.target.closest('[data-toggle-artists-drawer="1"]');
  if (toggleButton) {
    event.preventDefault();
    const mode = document.getElementById('sidebar-list')?.dataset?.navigationTree
      || toggleButton.getAttribute?.('data-library-navigation-mode');
    if (mode) void setLibraryNavigationMode(mode);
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

  // A tree entry that opens a view (a link: All artists, an artist, a series) closes the phone drawer so the view
  // it opens is seen; a folding group heading keeps it open. Collection rows close it in their own handler. The
  // entry's own handler still runs.
  if (event.target.closest('#sidebar-list a[data-navigation-tree-item]:not([aria-disabled="true"])')) {
    closeArtistsDrawer({ restoreFocus: false });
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
