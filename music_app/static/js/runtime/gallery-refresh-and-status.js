// Root browsing has authoritative navigation and totals but only a bounded page
// of albums. Continuations never own the foreground/search request slot.
let rootGalleryPageRequest = null;
const ROOT_GALLERY_PREFETCH_VIEWPORT_COUNT = 8;
const ROOT_GALLERY_ANCHOR_RECOVERY_REQUEST_LIMIT = 8;
// How often a running scan's progressively published albums refresh the view.
const LIVE_SCAN_REFRESH_INTERVAL_MS = 5000;
// Refetches of a view whose gallery projection was stale, after 3, 6, 12, 24, 48 and 96 seconds.
const STALE_PROJECTION_VIEW_REFRESH_LIMIT = 6;
const STALE_PROJECTION_VIEW_REFRESH_BASE_DELAY_MS = 3000;

function isPagedRootGallery(view = state.view) {
  const surface = typeof resolveViewSurface === 'function'
    ? resolveViewSurface(view)
    : String(view?.surface?.active || view?.surface_request || 'albums');
  // A cleared search keeps the page-entry home surface while it shows the root gallery: it pages the same.
  return Boolean(view?.gallery_page
    && !String(view.query || '').trim()
    && !String(view.selected_artist || '').trim()
    && (surface === 'albums' || surface === 'home'));
}

function isRootGalleryPageRequestLoading() {
  return Boolean(rootGalleryPageRequest);
}

function cancelRootGalleryPageRequest() {
  rootGalleryPageRequest?.controller.abort();
  rootGalleryPageRequest = null;
}

// Ends a page request that is still the one under way. When the view changed under it and nothing replaced or
// cancelled it (another gallery view chosen while the page was on its way), its answer was dropped, and every ask
// made meanwhile was refused for the request under way: the page is asked for once more, as the view is now, or
// the gallery stays on what it has until a scroll.
function releaseRootGalleryPageRequest(request, answeredForAnotherView, askAgain) {
  if (rootGalleryPageRequest !== request) return;
  rootGalleryPageRequest = null;
  if (answeredForAnotherView && !request.controller.signal.aborted) void askAgain();
}

function mergeRootGalleryPageGroups(existing, incoming) {
  const groups = (existing || []).map(group => ({ ...group, albums: [...(group.albums || [])] }));
  const byArtist = new Map(groups.map(group => [rootGalleryGroupKey(group), group]));
  for (const incomingGroup of incoming || []) {
    const artistKey = rootGalleryGroupKey(incomingGroup);
    let group = byArtist.get(artistKey);
    if (!group) {
      group = { ...incomingGroup, albums: [] };
      groups.push(group);
      byArtist.set(artistKey, group);
    }
    const identities = new Set(group.albums.map(album => String(album.key || '')));
    for (const album of incomingGroup.albums || []) {
      const identity = String(album.key || '');
      if (!identity || identities.has(identity)) continue;
      identities.add(identity);
      group.albums.push(album);
    }
  }
  return groups;
}

function rootGalleryGroupKey(group) {
  return String(group?.display_artist_key || group?.artist || '');
}

// First loaded position of each root artist, per loaded list. Pages extend the
// list in place, so its index only reads groups added since its last use; a
// replaced list is indexed again once.
const rootGalleryArtistIndexes = new WeakMap();

function indexedRootGalleryArtistPositions(groups) {
  let index = rootGalleryArtistIndexes.get(groups);
  if (!index || index.length > groups.length) {
    index = { length: 0, positions: new Map() };
    rootGalleryArtistIndexes.set(groups, index);
  }
  for (let position = index.length; position < groups.length; position += 1) {
    const key = rootGalleryGroupKey(groups[position]);
    if (!index.positions.has(key)) index.positions.set(key, position);
  }
  index.length = groups.length;
  return index.positions;
}

// Splits a next page into the last loaded artist it continues and the artists
// it adds. Null when the page repeats any other loaded artist or one of its
// own, which only the full merge reconciles.
function splitRootGalleryContinuation(groups, incoming) {
  const positions = indexedRootGalleryArtistPositions(groups);
  const pageKeys = new Set();
  const continuation = { continued: null, added: [] };
  for (const [offset, group] of incoming.entries()) {
    const key = rootGalleryGroupKey(group);
    if (pageKeys.has(key)) return null;
    pageKeys.add(key);
    const position = positions.get(key);
    if (position === undefined) continuation.added.push(group);
    else if (offset === 0 && position === groups.length - 1) continuation.continued = group;
    else return null;
  }
  return continuation;
}

// Appends a next page whose artists follow the loaded ones. Only the page's
// groups are merged, applied, modelled and laid out, so the cost does not grow
// with the loaded gallery. False, changing nothing, when the page needs the
// full merge.
function appendRootGalleryPage(artistGroups, galleryPage, renderOptions) {
  const groups = state.view.artist_groups;
  if (!Array.isArray(groups) || state.view.primary_artist_groups?.length || state.view.family_artist_groups?.length
    || typeof virtualGrid === 'undefined' || typeof virtualGrid?.appendGroups !== 'function') return false;
  const continuation = splitRootGalleryContinuation(groups, artistGroups);
  if (!continuation) return false;
  const lastGroup = continuation.continued ? groups[groups.length - 1] : null;
  const replacedGroups = lastGroup ? buildGalleryMainRootPageGroups([lastGroup]) : [];
  const chromeWasCurrent = isGalleryMainChromeCurrent();
  const pageGroups = buildGalleryMainRootPageGroups(commitRootGalleryContinuation({
    mergedLastGroup: lastGroup && mergeRootGalleryPageGroups([lastGroup], [continuation.continued])[0],
    appendedGroups: continuation.added,
    galleryPage,
  }));
  const regroup = () => renderArtistGroups(renderOptions);
  if (!virtualGrid.appendGroups(pageGroups, replacedGroups, regroup)) regroup();
  else if (typeof document?.querySelector === 'function') appendGalleryMainChromeGroups(chromeWasCurrent, replacedGroups, pageGroups);
  return true;
}

function buildRootGalleryPageUrl(view) {
  return buildApiUrl({
    ...view, ...(view.gallery_page_scope || {}), surface: { ...(view.surface || {}), active: 'albums' }, surface_request: 'albums',
  });
}

// A root refresh reloads one anchored window around the artist on screen, whatever the scroll
// depth; pages outside it reload through the continuation owners when scrolled to. Neighbouring
// artists, nearest first, stand in when that artist no longer exists. Without a captured album,
// the artist whose label the scrolled viewport has passed is the one on screen.
function rootGalleryViewportArtists(groups = [], scrollAnchor = null, scrollTop = 0) {
  const albumKey = String(scrollAnchor?.albumKey || '');
  const holdsAnchorAlbum = group => (group.albums || []).some(album => String(album.key || '') === albumKey);
  // A jointly credited album sits under several artists: the captured card's own section says which
  // one is on screen. The first group holding it can be far above, and a window anchored there would
  // end before the artist on screen (FTC-TAGS-011/012).
  const anchorSection = typeof virtualGrid === 'undefined'
    ? null
    : virtualGrid?.sectionByRenderedKey?.get?.(String(scrollAnchor?.sectionOccurrenceKey || ''));
  const anchorSectionArtist = String(anchorSection?.group?.artist || '').trim();
  let viewportIndex = albumKey && anchorSectionArtist
    ? groups.findIndex(group => String(group.artist || '').trim() === anchorSectionArtist && holdsAnchorAlbum(group))
    : -1;
  if (viewportIndex < 0 && albumKey) viewportIndex = groups.findIndex(holdsAnchorAlbum);
  if (viewportIndex < 0 && scrollTop > 0) {
    const visibleArtist = findGalleryMainContextSection(scrollTop)?.artist;
    viewportIndex = visibleArtist ? groups.findIndex(group => galleryMainGroupArtist(group) === visibleArtist) : -1;
  }
  viewportIndex = Math.max(0, viewportIndex);
  const artists = [];
  for (let distance = 0; distance < groups.length && artists.length < ROOT_GALLERY_ANCHOR_RECOVERY_REQUEST_LIMIT; distance += 1) {
    for (const index of distance ? [viewportIndex + distance, viewportIndex - distance] : [viewportIndex]) {
      const artist = String(groups[index]?.artist || '').trim();
      if (artist && !artists.includes(artist)) artists.push(artist);
    }
  }
  return { artists: artists.slice(0, ROOT_GALLERY_ANCHOR_RECOVERY_REQUEST_LIMIT) };
}

function retainRootGalleryAnchorMetadata(currentPage = {}, nextPage = {}) {
  if (String(nextPage.anchor_artist || '').trim()) return nextPage;
  if (!String(currentPage.anchor_artist || '').trim()) return nextPage;
  return {
    ...nextPage,
    anchor_artist: currentPage.anchor_artist,
    anchor_offset: currentPage.anchor_offset,
    anchor_group_artist: currentPage.anchor_group_artist,
  };
}

// A continuation the server failed (a 5xx, a gateway timeout: slow, never Offline) is asked again by
// itself, after a wait that grows to half a minute: "Scroll to retry" left a gallery with too little
// loaded to scroll empty until a reload (owner, 2026-12-05, All artists at 100% CPU).
const ROOT_GALLERY_CONTINUATION_RETRY_FIRST_MS = 2000;
const ROOT_GALLERY_CONTINUATION_RETRY_MAX_MS = 30000;
let rootGalleryContinuationRetry = { timer: 0, delayMs: 0 };
function retryRootGalleryContinuationLater() {
  if (rootGalleryContinuationRetry.timer) return;
  const delayMs = Math.min(ROOT_GALLERY_CONTINUATION_RETRY_MAX_MS,
    rootGalleryContinuationRetry.delayMs ? rootGalleryContinuationRetry.delayMs * 2 : ROOT_GALLERY_CONTINUATION_RETRY_FIRST_MS);
  rootGalleryContinuationRetry = {
    delayMs,
    timer: scheduleBrowserTimeout(() => {
      rootGalleryContinuationRetry.timer = 0;
      void loadNextRootGalleryPage();
    }, delayMs) || 0,
  };
}

// The startup page holds its first continuation until the browser is idle after the first render,
// so fetching and appending the next page never competes with the first visible artwork.
let rootGalleryContinuationHeldForStartup = false;
function holdRootGalleryContinuationUntilIdle() {
  rootGalleryContinuationHeldForStartup = true;
  const release = () => {
    rootGalleryContinuationHeldForStartup = false;
    void loadNextRootGalleryPage();
    void loadDeferredRootArtistTree().catch((error) => {
      console.error('[AlbumHaven][Gallery] Failed to load the artist tree.', error);
    });
  };
  if (typeof window.requestIdleCallback === 'function') {
    window.requestIdleCallback(release, { timeout: 500 });
  } else {
    scheduleBrowserTimeout(release, 0);
  }
}

async function loadNextRootGalleryPage() {
  if (rootGalleryContinuationHeldForStartup) return false;
  const view = state.view;
  const page = view?.gallery_page;
  const scroll = document.getElementById('albums-scroll');
  if (!isPagedRootGallery(view) || !page.has_more || !page.next_cursor
    || rootGalleryPageRequest || state.busy || hasPendingSidebarNavigation()
    || !scroll || scroll.clientHeight <= 0
    // Space held below the loaded artists is not content: measure to the last loaded artist.
    || scroll.scrollHeight - Number(typeof virtualGrid === 'undefined' ? 0 : virtualGrid?.heldTrailingSpace || 0)
      - scroll.scrollTop - scroll.clientHeight
      > ROOT_GALLERY_PREFETCH_VIEWPORT_COUNT * scroll.clientHeight) return false;
  const request = {
    controller: new AbortController(),
    semanticScrollAnchor: typeof virtualGrid === 'undefined'
      ? null
      : virtualGrid?.captureScrollAnchor?.() || null,
    semanticScrollOwnerGeneration: typeof virtualGrid === 'undefined'
      ? null
      : virtualGrid?.getUserScrollIntentGeneration?.(),
    viewRevision: readViewStateRevision(),
    url: buildRootGalleryPageUrl(view),
    cursor: page.next_cursor,
    revision: page.revision,
  };
  rootGalleryPageRequest = request;
  const ownsResponse = () => rootGalleryPageRequest === request
    && !request.controller.signal.aborted
    && readViewStateRevision() === request.viewRevision
    && isPagedRootGallery()
    && buildRootGalleryPageUrl(state.view) === request.url
    && state.view.gallery_page.next_cursor === request.cursor
    && state.view.gallery_page.revision === request.revision;
  const ownsRootBrowseIdentity = () => rootGalleryPageRequest === request
    && !request.controller.signal.aborted
    && isPagedRootGallery()
    && buildRootGalleryPageUrl(state.view) === request.url;
  const url = new URL(request.url, window.location.href);
  url.searchParams.set('gallery_page_size', '50');
  url.searchParams.set('gallery_cursor', request.cursor);
  url.searchParams.set('omit_sidebar', '1');
  let answeredForAnotherView = false;
  try {
    let response = await fetchGalleryViewResponse(`${url.pathname}${url.search}`, request.controller.signal);
    let restarted = false;
    if (response.status === 409) {
      const conflict = await response.json();
      if (!ownsRootBrowseIdentity() || conflict?.restart_required !== true) return false;
      // Catalog changes invalidate every loaded cursor: reload the window on screen. This
      // conflict is the recovery's one revision restart and counts toward its request cap.
      const recovered = await recoverRootGalleryWindow(
        `${url.pathname}${url.search}`, response,
        rootGalleryViewportArtists(state.view.artist_groups, request.semanticScrollAnchor, scroll.scrollTop).artists,
        request.controller, ownsRootBrowseIdentity, { omitSidebar: false },
      );
      if (!recovered) return false;
      response = recovered.response;
      restarted = true;
    }
    const ownsDataResponse = restarted ? ownsRootBrowseIdentity : ownsResponse;
    const data = await readGalleryResponse(response, ownsDataResponse);
    if (!ownsDataResponse()) {
      answeredForAnotherView = true;
      return false;
    }
    rootGalleryContinuationRetry.delayMs = 0;
    setGalleryEndOffline('');
    if (!data.gallery_page || !data.gallery_page.revision
      || (!restarted && data.gallery_page.revision !== request.revision)
      || (data.gallery_page.has_more && (!data.gallery_page.next_cursor
        || (!restarted && data.gallery_page.next_cursor === request.cursor)))
      || !Array.isArray(data.artist_groups)) return false;
    const renderOptions = {
      preserveScroll: true,
      preserveMountedGalleryChildren: true,
      semanticScrollAnchor: request.semanticScrollAnchor,
      semanticScrollOwnerGeneration: request.semanticScrollOwnerGeneration,
    };
    const continuedPage = restarted ? null : {
      ...retainRootGalleryAnchorMetadata(state.view.gallery_page, data.gallery_page),
      previous_cursor: state.view.gallery_page?.previous_cursor || null,
      has_previous: Boolean(state.view.gallery_page?.has_previous),
    };
    if (continuedPage && appendRootGalleryPage(data.artist_groups, continuedPage, renderOptions)) {
      scheduleBrowserAnimationFrame(() => { void loadNextRootGalleryPage(); });
      return true;
    }
    const artistGroups = restarted
      ? data.artist_groups
      : mergeRootGalleryPageGroups(state.view.artist_groups, data.artist_groups);
    applyViewPayload({
      ...state.view,
      ...(restarted ? {
        ...data,
        gallery_page_scope: {
          ...(state.view.gallery_page_scope || {}),
          gallery_scope: data.gallery_scope,
          visible_library_categories: data.visible_library_categories,
        },
      } : {}),
      artist_groups: artistGroups,
      gallery_page: continuedPage || data.gallery_page,
      initial_view_partial: false,
    }, {
      trackSidebarReveal: false,
      preserveSidebarState: !restarted || state.view.gallery_page_scope?.preserve_sidebar === true,
      preserveGalleryBrowseLocationState: true,
      rootGalleryContinuation: true,
    });
    // A recovered window replaces the loaded artists above it, as a window refresh does: their height stays
    // as space, holding the scroll, so the albums on screen do not move (FTC-TAGS-050).
    if (restarted) renderView({ ...renderOptions, holdGalleryScrollTop: true });
    else renderArtistGroups(renderOptions);
    // Fill only the visible buffer, including a short initial page. Rechecking
    // geometry after rendering prevents an idle timer from draining the library.
    scheduleBrowserAnimationFrame(() => { void loadNextRootGalleryPage(); });
    return true;
  } catch (error) {
    if (!ownsResponse() || error?.name === 'AbortError') return false;
    // The end of the kept gallery says why nothing more loads, and stays until something does.
    if (error?.serverUnreachable || isOfflineShown()) setGalleryEndOffline(serverUnreachableMessage('more albums'));
    else {
      showToast('More albums did not load yet. Trying again.', 'info', 3200);
      retryRootGalleryContinuationLater();
    }
    return false;
  } finally {
    releaseRootGalleryPageRequest(request, answeredForAnotherView, loadNextRootGalleryPage);
  }
}

// The last automatic reverse prepend: a prepend must push the viewport down by
// about its own height. When it does not, the next one re-exposes the top and
// the chain walks the whole library backwards with no user input.
let rootGalleryPreviousPrepend = null;

function readRootGalleryUserScrollGeneration() {
  return typeof virtualGrid === 'undefined'
    ? null
    : virtualGrid?.getUserScrollIntentGeneration?.() ?? null;
}

function rootGalleryPreviousPrependStalled(scroll) {
  const last = rootGalleryPreviousPrepend;
  if (!last) return false;
  if (last.userScrollGeneration !== readRootGalleryUserScrollGeneration()) {
    rootGalleryPreviousPrepend = null;
    return false;
  }
  const grown = Number(scroll.scrollHeight || 0) - last.scrollHeight;
  return grown > 0 && Number(scroll.scrollTop || 0) - last.scrollTop < grown / 2;
}

async function loadPreviousRootGalleryPage() {
  const view = state.view;
  const page = view?.gallery_page;
  const scroll = document.getElementById('albums-scroll');
  if (!isPagedRootGallery(view) || !page?.has_previous || !page.previous_cursor
    || rootGalleryPageRequest || state.busy || hasPendingSidebarNavigation()
    || !scroll || scroll.clientHeight <= 0
    // Space held above the loaded artists is not content: measure from the first loaded artist.
    || scroll.scrollTop - Number(typeof virtualGrid === 'undefined' ? 0 : virtualGrid?.leadingExtent || 0)
      > scroll.clientHeight * ROOT_GALLERY_PREFETCH_VIEWPORT_COUNT
    || rootGalleryPreviousPrependStalled(scroll)) return false;

  const request = {
    controller: new AbortController(),
    semanticScrollAnchor: typeof virtualGrid === 'undefined'
      ? null
      : virtualGrid?.captureScrollAnchor?.() || null,
    semanticScrollOwnerGeneration: typeof virtualGrid === 'undefined'
      ? null
      : virtualGrid?.getUserScrollIntentGeneration?.(),
    cursor: page.previous_cursor,
    revision: page.revision,
    viewRevision: Number(state.ui.viewStateRevision || 0),
    url: buildRootGalleryPageUrl(view),
  };
  rootGalleryPageRequest = request;
  const ownsResponse = () => (
    rootGalleryPageRequest === request
    && !request.controller.signal.aborted
    && Number(state.ui.viewStateRevision || 0) === request.viewRevision
    && buildRootGalleryPageUrl(state.view) === request.url
    && state.view.gallery_page?.previous_cursor === request.cursor
    && state.view.gallery_page?.revision === request.revision
  );

  let answeredForAnotherView = false;
  try {
    const url = new URL(request.url, window.location.href);
    url.searchParams.set('gallery_page_size', '50');
    url.searchParams.set('gallery_cursor', request.cursor);
    url.searchParams.set('gallery_page_direction', 'previous');
    url.searchParams.set('omit_sidebar', '1');
    const response = await fetchGalleryViewResponse(`${url.pathname}${url.search}`, request.controller.signal);
    answeredForAnotherView = !ownsResponse();
    if (response.status === 409 || answeredForAnotherView) return false;
    const data = await readGalleryResponse(response, ownsResponse);
    answeredForAnotherView = !ownsResponse();
    if (answeredForAnotherView || !Array.isArray(data.artist_groups)
      || data.gallery_page?.revision !== request.revision
      || (data.gallery_page?.has_previous && !data.gallery_page.previous_cursor)
      || data.gallery_page?.previous_cursor === request.cursor) return false;

    const currentPage = state.view.gallery_page;
    rootGalleryPreviousPrepend = {
      scrollTop: Number(scroll.scrollTop || 0),
      scrollHeight: Number(scroll.scrollHeight || 0),
      userScrollGeneration: readRootGalleryUserScrollGeneration(),
    };
    applyViewPayload({
      ...state.view,
      artist_groups: mergeRootGalleryPageGroups(data.artist_groups, state.view.artist_groups),
      gallery_page: {
        ...currentPage,
        previous_cursor: data.gallery_page.previous_cursor || null,
        has_previous: Boolean(data.gallery_page.has_previous),
      },
      initial_view_partial: false,
    }, {
      trackSidebarReveal: false,
      preserveSidebarState: true,
      preserveGalleryBrowseLocationState: true,
      rootGalleryContinuation: true,
    });
    renderArtistGroups({
      preserveScroll: true,
      preserveMountedGalleryChildren: true,
      semanticScrollAnchor: request.semanticScrollAnchor,
      semanticScrollOwnerGeneration: request.semanticScrollOwnerGeneration,
    });
    return true;
  } catch (error) {
    // While the page says Offline, that line explains it: no error alert.
    if (error?.name !== 'AbortError' && !error?.serverUnreachable && !isOfflineShown()) {
      showToast(error.message || 'Unable to load earlier albums.', 'error', 3200);
    }
    return false;
  } finally {
    releaseRootGalleryPageRequest(request, answeredForAnotherView, loadPreviousRootGalleryPage);
  }
}

const STARTUP_FOLLOWUP_RETRY_DELAY_MS = 100;
const STARTUP_FOLLOWUP_VISIBLE_READY_DELAY_MS = 350;
const STARTUP_FOLLOWUP_MAX_AGE_MS = 1000;
const BROWSE_SCANNED_RETRY_DELAY_MS = 500;
const BROWSE_SCANNED_MAX_RETRIES = 90;
const SCAN_COMPLETION_VIEW_REFRESH_RETRY_DELAYS_MS = Object.freeze([1000, 3000]);
const COVER_COMPLETION_VIEW_REFRESH_RETRY_DELAYS_MS = Object.freeze([1000, 3000]);
const BACKGROUND_COMPLETION_VIEW_OWNERSHIP_RETRY_LIMIT = 2;
const STATUS_POLL_FOREGROUND_IDLE_RETRY_DELAY_MS = 25;
const STATUS_POLL_FOREGROUND_IDLE_MAX_WAIT_MS = 1200;
let pendingSidebarRenderFrameId = 0;
let libraryStatusAction = null;
let statusReadRevision = 0;
let statusPollSequence = 0;
let statusPollTimer = null;
// The next poll answers a live library change: it reads status without waiting for foreground covers.
let statusPollAnswersLiveChange = false;

function scheduleStatusPoll(delay) {
  const dueAt = Date.now() + delay;
  // Keep the earliest read, especially the 150/250ms action acknowledgement read.
  if (statusPollTimer && statusPollTimer.dueAt <= dueAt) return;
  if (statusPollTimer) clearBrowserTimeout(statusPollTimer.id);
  const scheduled = { dueAt, id: null };
  statusPollTimer = scheduled;
  scheduled.id = scheduleBrowserTimeout(() => {
    if (statusPollTimer !== scheduled) return;
    statusPollTimer = null;
    return pollStatus();
  }, delay);
}

// A live change from another tab or device refreshes exactly like an inventory change seen by
// the status poll, but now instead of at the next poll; the poll keeps its busy and navigation
// guards and owns the view, album and Problematic Files refreshes. Album details fetched at or after
// `inventoryRevision`, the newest revision the changes name, stay (as the poll keeps them: 888fe247b), so
// this tab's own save never drops details it fetched after the save; without one, every album goes. A
// ratings change drops only the albums it names (`ratedAlbumKeys`, old and new keys of a re-keyed album).
function requestLibraryChangeViewRefresh(inventoryRevision = Infinity, ratedAlbumKeys = []) {
  if (typeof invalidateAllHydratedTrackModalAlbumDetails === 'function') {
    invalidateAllHydratedTrackModalAlbumDetails(inventoryRevision, ratedAlbumKeys);
  }
  state.ui.pendingInventoryMutationViewRefresh = true;
  state.ui.pendingLiveChangeModalRefresh = true;
  if (typeof checkOpenTagEditorAlbumAfterLibraryChange === 'function') void checkOpenTagEditorAlbumAfterLibraryChange();
  pollStatusForLiveChange();
}

// Problematic Files and everything else the status names follow a live change with this poll.
function pollStatusForLiveChange() {
  const utility = state.utility;
  if (utility.loaded || utility.loading) {
    utility.problematicStatusRefreshRevision = Number(utility.problematicStatusRefreshRevision || 0) + 1;
  }
  // A structural save shows in a second commit, just after the first refresh drew cards whose covers now load:
  // waiting for them (up to 1.2 s) put a merge or split in another tab past 2 s (owner LIVE-UPDATES-01).
  statusPollAnswersLiveChange = true;
  scheduleStatusPoll(0);
}

// Whether the page shows only the album gallery, at rest: nothing is loading or scanning whose older answer could
// still land after the new cover.
function galleryAcceptsNamedCovers() {
  const status = state.status || {};
  return !state.busy && !rootGalleryPageRequest && !hasPendingSidebarNavigation()
    && !state.ui.pendingInventoryMutationViewRefresh
    && !status.scan_in_progress && !status.relations_in_progress
    && !hasPendingTagEditViewMutations()
    && !String(state.ui.nonAlbumCollectionName || '').trim()
    && !document.getElementById('shell-main-surface')?.classList.contains('has-mobile-home');
}

// ALBUM_COVERS_LIMIT in api_read_asgi_routes.py: more changed albums than one request may name load the view.
const ALBUM_COVERS_LIMIT = 100;
// Albums a cover run changed, named by its live events; their covers are read once, when the run has ended.
let coverRunAlbumKeys = new Set();

// The albums the page holds under these stored keys, by the key the page has them under; null when a named one
// cannot be told from another the page holds.
function heldAlbumsOfStoredKeys(albumKeys) {
  // The page may add the year to the key of one of several releases; its stored key need not have it.
  const storedKey = (key) => String(key || '').split('::year::')[0];
  const releases = new Map(albumKeys.map((key) => [storedKey(key), new Map()]));
  for (const album of listHeldAlbums()) {
    const key = getAlbumRequestKey(album);
    releases.get(storedKey(key))?.set(key, album);
  }
  const held = new Map();
  for (const key of albumKeys) {
    const named = releases.get(storedKey(key));
    // A key named with its year is that release alone; one without may stand for all of its years.
    if (key.includes('::year::') && named.has(key)) held.set(key, named.get(key));
    else if (named.size > 1) return null;
    else named.forEach((album, heldKey) => held.set(heldKey, album));
  }
  return held;
}

async function readAlbumCovers(held) {
  if (!held.length) return [];
  const response = await fetch(`/album-covers?ids=${held.map(([, album]) => Number(album.album_id)).join(',')}`);
  const answer = await response.json().catch(() => null);
  const covers = new Map((answer?.covers || []).map((cover) => [Number(cover.album_id), cover]));
  return held.map(([key, album]) => {
    const cover = response.ok ? covers.get(Number(album.album_id)) : null;
    if (!cover) throw new Error('The covers of the changed albums could not be read.');
    return [key, cover];
  });
}

// The latest read of each album being read: two reads of one album can answer in either order.
const albumCoverReads = new Map();

// Covers changed, here or on another page or device, and the change named its albums: only those the page holds
// are read again. Whatever this cannot settle for certain loads the view, as a change that names nothing does.
async function refreshAlbumsAfterCoverSave(albumKeys) {
  const { covers_in_progress: searching, scan_in_progress: scanning, relations_in_progress: relating } = state.status || {};
  // Whatever the page shows or does meanwhile: a cover the search found never loads the view by itself.
  if (searching && !scanning && !relating) {
    albumKeys.forEach((key) => coverRunAlbumKeys.add(key));
    invalidateAllHydratedTrackModalAlbumDetails(0, albumKeys);
    pollStatusForLiveChange();
    return;
  }
  const accepted = galleryAcceptsNamedCovers();
  const openAlbum = getTrackModalElements().overlay?.hidden === false
    ? state.modalReleases?.[state.modalReleaseIndex] || null : null;
  const openKey = openAlbum ? getAlbumRequestKey(openAlbum) : '';
  const held = accepted ? heldAlbumsOfStoredKeys(albumKeys) : null;
  // The open album is read with its details, as a single changed one is; several others share one request.
  const cards = [...held || []].filter(([key]) => key !== openKey);
  const several = cards.length > 1 ? cards : [];
  if (!held || (held.has(openKey) && albumRequiresHydration(openAlbum))
    || several.length > ALBUM_COVERS_LIMIT || several.some(([, album]) => !(Number(album.album_id) > 0))) {
    requestLibraryChangeViewRefresh();
    return;
  }
  invalidateAllHydratedTrackModalAlbumDetails(0, [...albumKeys, ...held.keys()]);
  pollStatusForLiveChange();
  if (!held.size) return;
  const read = {};
  held.forEach((_album, key) => albumCoverReads.set(key, read));
  const coverRevision = Number(state.ui.albumCoverMutationRevision || 0);
  try {
    const alone = [...held].filter(([key]) => key === openKey || !several.length);
    const [covers, ...albums] = await Promise.all([readAlbumCovers(several), ...alone.map(async ([key, album]) => [
      key, await loadTrackModalAlbumDetails(key, { albumId: album.album_id || album.id, canonicalRefresh: true }),
    ])]);
    if ([...held.keys()].some((key) => albumCoverReads.get(key) !== read)
      || albums.some(([, album]) => !albumDetailsAnswerIsComplete(album) || album.fromDeviceCopy)
      || !galleryAcceptsNamedCovers()) {
      requestLibraryChangeViewRefresh();
      return;
    }
    // A cover drawn here meanwhile may be newer than the answer, or be this very save confirmed late: ask again.
    if (coverRevision !== Number(state.ui.albumCoverMutationRevision || 0)) {
      await refreshAlbumsAfterCoverSave(albumKeys);
      return;
    }
    showSavedAlbumCovers(new Map([...covers, ...albums]));
  } catch (error) {
    console.error('[AlbumHaven][LiveEvents] Failed to read the albums of changed covers.', error);
    requestLibraryChangeViewRefresh();
  } finally {
    held.forEach((_album, key) => { if (albumCoverReads.get(key) === read) albumCoverReads.delete(key); });
  }
}

// A cover run names each album it changed over the live stream, and the page reads those alone. A run that changed
// covers loads the whole view only when no stream runs (`liveChanges` null), or when the stream had named nothing by
// the status answer after the one that showed the run's end.
function coverRunNeedsWholeView(liveChanges, runEnded, coversChanged) {
  const named = liveChanges !== null && liveChanges !== Number(state.liveCoverChangesAtIdle || 0);
  const awaited = state.ui.coverRunAwaitsLiveChange === true;
  state.ui.coverRunAwaitsLiveChange = runEnded && coversChanged && !named && liveChanges !== null;
  return !named && !state.ui.coverRunAwaitsLiveChange && (runEnded ? coversChanged : awaited);
}

function claimLibraryStatusAction(pendingStart) {
  libraryStatusAction = { pendingStart };
  state.ui.scanCancellationPending = false;
  statusReadRevision += 1;
  // Completion retries belong to the scan that produced them, not a later intent.
  clearPendingScanCompletionViewRefresh();
  state.ui.pendingScanCompletionViewRefreshPromise = null;
  state.ui.pendingCoverCompletionViewRefreshPromise = null;
  clearPendingCoverCompletionViewRefresh();
  return libraryStatusAction;
}

function clearPendingCoverCompletionViewRefresh() {
  if (state.ui.pendingCoverCompletionViewRefreshRetryScheduled) {
    clearBrowserTimeout(state.ui.pendingCoverCompletionViewRefreshRetryTimerId);
  }
  state.ui.pendingCoverCompletionViewRefreshRetryToken = (
    Number(state.ui.pendingCoverCompletionViewRefreshRetryToken || 0) + 1
  );
  state.ui.pendingCoverCompletionViewRefreshRetryScheduled = false;
  state.ui.pendingCoverCompletionViewRefreshRetryTimerId = 0;
  state.ui.pendingCoverCompletionViewRefreshRetryCount = 0;
  state.ui.pendingCoverCompletionViewRefreshRetryExhausted = false;
  state.ui.pendingCoverCompletionViewRefresh = false;
}

function settleLibraryStatusAction(action) {
  if (libraryStatusAction !== action) return false;
  action.pendingStart = false;
  statusReadRevision += 1;
  return true;
}

function currentStatusPollDelay() {
  const status = state.status || {};
  const busy = status.scan_in_progress || status.relations_in_progress || status.covers_in_progress;
  // The same pace with the Library menu open: an open menu keeps its rows, so a faster read has no reader.
  return busy ? 1000 : 3000;
}

function readViewStateRevision() {
  return Number(state.ui?.viewStateRevision || 0);
}

function requestOwnsCurrentViewState(requestId, requestViewStateRevision) {
  return (
    Number(state.ui?.activeViewRequestId || 0) === Number(requestId || 0)
    && readViewStateRevision() === Number(requestViewStateRevision || 0)
  );
}

function shouldAutoRefreshViewAfterCoverCompletion() {
  const query = String(state.view?.query || '').trim();
  if (query) return true;
  const selectedArtist = String(state.view?.selected_artist || '').trim();
  if (selectedArtist) return true;
  if (String(state.ui?.pendingSidebarSelectedArtist || '').trim()) return true;
  const activeRequestUrl = String(state.ui?.activeViewRequestUrl || '').trim();
  if (/(?:[?&])(?:artist|q)=[^&]+/.test(activeRequestUrl)) return true;
  return false;
}

function beginPendingViewTransition(requestId, options = {}) {
  state.ui.pendingGallerySearch = options.showSearchProgress === true;
  state.ui.pendingViewTransition = true;
  state.ui.pendingViewTransitionRequestId = Number(requestId || 0);
  state.ui.pendingViewTransitionKeepsGalleryBar = options.keepGalleryBar === true;
  // Keep the current gallery mounted while the replacement payload is loading.
  // Removing image sources here forced already-decoded covers to be requested and
  // decoded again after every search or artist-family transition.
  renderLibraryLoader({
    ...(state.status || {}),
    transition_in_progress: true,
    transition_detail: options.transitionDetail || 'Updating the current artist view...',
  });
}

function finishPendingViewTransition(requestId, options = {}) {
  const normalizedRequestId = Number(requestId || 0);
  if (
    !normalizedRequestId
    || Number(state.ui.pendingViewTransitionRequestId || 0) !== normalizedRequestId
  ) {
    return false;
  }
  const wasSearching = state.ui.pendingGallerySearch === true;
  state.ui.pendingViewTransition = false;
  state.ui.pendingGallerySearch = false;
  state.ui.pendingViewTransitionRequestId = 0;
  // The settled view is the main panel now: the side bar follows it (its redraw ran while the view was loading).
  if (typeof syncLibraryNavigationToMainPanel === 'function') syncLibraryNavigationToMainPanel();
  if (wasSearching || options.restoreCurrentGallery === true) {
    renderLibraryLoader({
      ...(state.status || {}),
      transition_in_progress: false,
    });
  }
  return true;
}

// The user's navigation holds the view request slot: its request is in flight, queued, or a side-bar click is about
// to send it. A deferred follow-up never takes the slot from it.
function userNavigationOwnsViewRequestSlot() {
  return Boolean(
    state.ui.pendingViewRequest
    || hasPendingSidebarNavigation()
    || (
      String(state.ui.activeViewRequestUrl || '').trim()
      && state.ui.activeViewRequestStartupRefresh !== true
    )
  );
}

function hasPendingSidebarNavigation() {
  return Boolean(
    String(state.ui?.pendingSidebarSelectedArtist || '').trim()
    || state.ui?.pendingSidebarAllArtistsActive,
  );
}

function readActiveScanCompletionPreviewRequestId() {
  if (!state.busy) return 0;
  const requestId = Number(state.ui?.activeViewRequestId || 0);
  const requestUrl = String(state.ui?.activeViewRequestUrl || '').trim();
  const startupHydrationTier = String(
    state.ui?.activeViewRequestStartupHydrationTier || '',
  ).trim().toLowerCase();
  if (
    !requestId
    || !requestUrl.startsWith('/view-data')
    || state.ui?.activeViewRequestStartupRefresh
    || startupHydrationTier === 'sidebar'
    || /(?:[?&])payload_tier=sidebar(?:&|$)/i.test(requestUrl)
  ) {
    return 0;
  }
  return requestId;
}

function isCanonicalFullViewPayload(data, requestOptions = {}) {
  const payloadTier = String(data?.payload_tier || '').trim().toLowerCase();
  const startupHydrationTier = String(
    requestOptions.startupHydrationTier || '',
  ).trim().toLowerCase();
  return (
    requestOptions.startupRefresh !== true
    && data?.initial_view_partial !== true
    && payloadTier !== 'sidebar'
    && startupHydrationTier !== 'sidebar'
    && Array.isArray(data?.artist_groups)
  );
}

function recordSuccessfulStatusObservation() {
  const observationSequence = (
    Number(state.ui.successfulStatusObservationSequence || 0) + 1
  );
  state.ui.successfulStatusObservationSequence = observationSequence;
  return observationSequence;
}

function recordSuccessfulCanonicalFullViewApply(data, requestOptions = {}) {
  const scanGeneration = Number(state.status?.scan_generation || 0);
  if (
    !state.status?.scan_in_progress
    || scanGeneration <= 0
    || !isCanonicalFullViewPayload(data, requestOptions)
  ) {
    return false;
  }
  state.ui.lastSuccessfulCanonicalFullViewApply = {
    scanGeneration,
    viewStateRevision: readViewStateRevision(),
    statusObservationSequence: Number(
      state.ui.successfulStatusObservationSequence || 0,
    ),
  };
  return true;
}

function settledCanonicalFullViewApplySatisfiesFinalizing(
  scanGeneration,
  statusObservationSequence,
) {
  const lastApply = state.ui.lastSuccessfulCanonicalFullViewApply;
  return Boolean(
    lastApply
    && !state.busy
    && Number(scanGeneration || 0) > 0
    && Number(lastApply.scanGeneration || 0) === Number(scanGeneration || 0)
    && Number(lastApply.viewStateRevision || 0) === readViewStateRevision()
    && Number(lastApply.statusObservationSequence || 0)
      === Number(statusObservationSequence || 0) - 1
  );
}

function clearPendingScanCompletionViewRefresh() {
  if (state.ui.pendingScanCompletionViewRefreshRetryScheduled) {
    clearBrowserTimeout(state.ui.pendingScanCompletionViewRefreshRetryTimerId);
  }
  state.ui.pendingScanCompletionViewRefreshRetryToken = (
    Number(state.ui.pendingScanCompletionViewRefreshRetryToken || 0) + 1
  );
  state.ui.pendingScanCompletionViewRefreshRetryScheduled = false;
  state.ui.pendingScanCompletionViewRefreshRetryTimerId = 0;
  state.ui.pendingScanCompletionViewRefreshRetryCount = 0;
  state.ui.pendingScanCompletionViewRefreshRetryExhausted = false;
  state.ui.pendingScanCompletionViewRefresh = false;
  state.ui.pendingScanCompletionViewRefreshEligibleRequestId = 0;
  state.ui.lastSuccessfulCanonicalFullViewApply = null;
}

function consumePendingScanCompletionViewRefresh(requestId, data, requestOptions = {}) {
  if (
    !state.ui.pendingScanCompletionViewRefresh
    || Number(state.ui.pendingScanCompletionViewRefreshEligibleRequestId || 0)
      !== Number(requestId || 0)
    || !isCanonicalFullViewPayload(data, requestOptions)
  ) {
    return false;
  }
  clearPendingScanCompletionViewRefresh();
  return true;
}

function dispatchPendingScanCompletionViewRefresh(shareStatusCompletion = false) {
  if (!shareStatusCompletion) return performPendingScanCompletionViewRefresh();
  if (!state.ui.pendingScanCompletionViewRefreshPromise) {
    const pending = performPendingScanCompletionViewRefresh().catch(error => {
      if (state.ui.pendingScanCompletionViewRefreshPromise === pending) state.ui.pendingScanCompletionViewRefreshPromise = null;
      throw error;
    });
    state.ui.pendingScanCompletionViewRefreshPromise = pending;
  }
  return state.ui.pendingScanCompletionViewRefreshPromise;
}

async function performPendingScanCompletionViewRefresh() {
  if (
    !state.ui?.pendingScanCompletionViewRefresh
    || state.ui?.pendingScanCompletionViewRefreshRetryExhausted
    || state.ui?.pendingScanCompletionViewRefreshRetryScheduled
    || state.busy
    || hasPendingSidebarNavigation()
  ) {
    return false;
  }
  const completionToken = Number(state.ui.pendingScanCompletionViewRefreshRetryToken || 0);
  state.ui.pendingScanCompletionViewRefresh = false;
  state.ui.pendingScanCompletionViewRefreshEligibleRequestId = 0;
  state.ui.lastSuccessfulCanonicalFullViewApply = null;
  state.awaitingInitialDataRefresh = false;
  try {
    const refreshApplied = await refreshCurrentViewAfterBackgroundCompletion({
      preserveScroll: true,
      restartIfSameUrl: true,
      shouldApplyResponse: data => data?.view_data_source !== 'transient_scan_state',
    });
    if (!refreshApplied) {
      throw new Error('The post-scan gallery refresh lost view-state ownership before it could apply.');
    }
    if (Number(state.ui.pendingScanCompletionViewRefreshRetryToken || 0) !== completionToken) {
      return true;
    }
    state.ui.pendingScanCompletionViewRefreshRetryCount = 0;
    state.ui.pendingScanCompletionViewRefreshRetryExhausted = false;
  } catch (error) {
    if (Number(state.ui.pendingScanCompletionViewRefreshRetryToken || 0) !== completionToken) {
      return true;
    }
    state.ui.pendingScanCompletionViewRefresh = true;
    const retryIndex = Math.max(
      0,
      Number(state.ui.pendingScanCompletionViewRefreshRetryCount || 0),
    );
    const retryDelayMs = SCAN_COMPLETION_VIEW_REFRESH_RETRY_DELAYS_MS[retryIndex];
    if (Number.isFinite(retryDelayMs)) {
      state.ui.pendingScanCompletionViewRefreshRetryCount = retryIndex + 1;
      const retryToken = Number(state.ui.pendingScanCompletionViewRefreshRetryToken || 0) + 1;
      state.ui.pendingScanCompletionViewRefreshRetryToken = retryToken;
      state.ui.pendingScanCompletionViewRefreshRetryScheduled = true;
      state.ui.pendingScanCompletionViewRefreshRetryTimerId = scheduleBrowserTimeout(
        () => {
          if (state.ui.pendingScanCompletionViewRefreshRetryToken !== retryToken) {
            return false;
          }
          state.ui.pendingScanCompletionViewRefreshRetryScheduled = false;
          state.ui.pendingScanCompletionViewRefreshRetryTimerId = 0;
          return dispatchPendingScanCompletionViewRefresh().catch(() => {});
        },
        retryDelayMs,
      );
    } else if (!state.ui.pendingScanCompletionViewRefreshRetryExhausted) {
      state.ui.pendingScanCompletionViewRefreshRetryExhausted = true;
      console.error('[AlbumHaven][Scan] Failed to refresh the gallery after scan completion.', error);
      showToast('Unable to refresh the gallery after the library scan.', 'error', 3200);
    }
  }
  return true;
}

function dispatchPendingCoverCompletionViewRefresh(shareStatusCompletion = false) {
  if (!shareStatusCompletion) return performPendingCoverCompletionViewRefresh();
  if (!state.ui.pendingCoverCompletionViewRefreshPromise) {
    const pending = performPendingCoverCompletionViewRefresh().catch(error => {
      if (state.ui.pendingCoverCompletionViewRefreshPromise === pending) state.ui.pendingCoverCompletionViewRefreshPromise = null;
      throw error;
    });
    state.ui.pendingCoverCompletionViewRefreshPromise = pending;
  }
  return state.ui.pendingCoverCompletionViewRefreshPromise;
}

async function performPendingCoverCompletionViewRefresh() {
  if (
    !state.ui?.pendingCoverCompletionViewRefresh
    || state.ui?.pendingCoverCompletionViewRefreshRetryExhausted
    || state.ui?.pendingCoverCompletionViewRefreshRetryScheduled
    || state.busy
    || hasPendingSidebarNavigation()
  ) {
    return false;
  }
  const completionToken = Number(state.ui.pendingCoverCompletionViewRefreshRetryToken || 0);
  state.ui.pendingCoverCompletionViewRefresh = false;
  try {
    const refreshApplied = await refreshCurrentViewAfterBackgroundCompletion({
      preserveScroll: true,
    });
    if (!refreshApplied) {
      throw new Error('The post-cover gallery refresh lost view-state ownership before it could apply.');
    }
    if (Number(state.ui.pendingCoverCompletionViewRefreshRetryToken || 0) !== completionToken) {
      return true;
    }
    state.ui.pendingCoverCompletionViewRefreshRetryCount = 0;
    state.ui.pendingCoverCompletionViewRefreshRetryExhausted = false;
  } catch (error) {
    if (Number(state.ui.pendingCoverCompletionViewRefreshRetryToken || 0) !== completionToken) {
      return true;
    }
    state.ui.pendingCoverCompletionViewRefresh = true;
    const retryIndex = Math.max(
      0,
      Number(state.ui.pendingCoverCompletionViewRefreshRetryCount || 0),
    );
    const retryDelayMs = COVER_COMPLETION_VIEW_REFRESH_RETRY_DELAYS_MS[retryIndex];
    if (Number.isFinite(retryDelayMs)) {
      state.ui.pendingCoverCompletionViewRefreshRetryCount = retryIndex + 1;
      const retryToken = Number(state.ui.pendingCoverCompletionViewRefreshRetryToken || 0) + 1;
      state.ui.pendingCoverCompletionViewRefreshRetryToken = retryToken;
      state.ui.pendingCoverCompletionViewRefreshRetryScheduled = true;
      state.ui.pendingCoverCompletionViewRefreshRetryTimerId = scheduleBrowserTimeout(
        () => {
          if (state.ui.pendingCoverCompletionViewRefreshRetryToken !== retryToken) {
            return false;
          }
          state.ui.pendingCoverCompletionViewRefreshRetryScheduled = false;
          state.ui.pendingCoverCompletionViewRefreshRetryTimerId = 0;
          return dispatchPendingCoverCompletionViewRefresh().catch(() => {});
        },
        retryDelayMs,
      );
    } else if (!state.ui.pendingCoverCompletionViewRefreshRetryExhausted) {
      state.ui.pendingCoverCompletionViewRefreshRetryExhausted = true;
      console.error('[AlbumHaven][Covers] Failed to reconcile the gallery after cover completion.', error);
      showToast('Unable to refresh the gallery after album covers updated.', 'error', 3200);
    }
  }
  return true;
}

// A view request the page sent itself, its start-up hydration or a background refresh, and no click waiting behind it.
function pageOwnsViewRequestInFlight() {
  return Boolean(state.ui.activeViewRequestStartupRefresh || state.ui.activeViewRequestBackgroundRefresh)
    && !state.ui.pendingViewRequest && !hasPendingSidebarNavigation();
}

// An open artist information panel shows the view it was opened over: every applied background refresh redraws it,
// also one opened while the refresh ran, once the refresh's own layout movement has settled.
function redrawArtistInfoAfterRefresh(openArtistInfo) {
  scheduleBrowserAnimationFrame(() => {
    if (openArtistInfo) restoreOpenGalleryArtistInfo(openArtistInfo);
    else if (typeof refreshOpenGalleryArtistInfo === 'function') refreshOpenGalleryArtistInfo();
  });
}

// replaceInFlight: the page's own request in flight asks for a view that no longer applies (a page from the app's
// copy whose saved Sources changed after reconnecting had already started a refresh), so this refresh replaces it.
// A request the user started is never replaced.
async function refreshCurrentViewAfterBackgroundCompletion({ replaceInFlight = false, ...options } = {}) {
  for (
    let attempt = 0;
    attempt <= BACKGROUND_COMPLETION_VIEW_OWNERSHIP_RETRY_LIMIT;
    attempt += 1
  ) {
    const tagEditOwnsGalleryResources = Boolean(
      typeof hasPendingTagEditViewMutations === 'function'
      && hasPendingTagEditViewMutations()
    );
    if ((state.busy && !(replaceInFlight && pageOwnsViewRequestInFlight()))
      || hasPendingSidebarNavigation() || tagEditOwnsGalleryResources) {
      return false;
    }
    const originatingRevision = readViewStateRevision();
    const openArtistInfo = typeof captureOpenGalleryArtistInfo === 'function' ? captureOpenGalleryArtistInfo() : null;
    const refreshApplied = await fetchAndRender(buildApiUrl(viewForSearchRefresh(state.view), { rootFullPayload: true }), false, {
      preserveGalleryOptionsMenu: true,
      ...options,
      preserveMountedGalleryChildren: true,
      backgroundRefresh: true,
    });
    if (refreshApplied) {
      redrawArtistInfoAfterRefresh(openArtistInfo);
      return true;
    }
    if (
      readViewStateRevision() === originatingRevision
      || state.busy
      || hasPendingSidebarNavigation()
    ) {
      return false;
    }
  }
  return false;
}

function readStartupHydrationTier(requestOptions = {}) {
  return String(requestOptions.startupHydrationTier || 'full').trim() || 'full';
}

function markStartupFollowup(name, requestOptions = {}, detail = {}) {
  if (
    !requestOptions.startupRefresh
    || !startupMetrics
    || typeof startupMetrics.markOnce !== 'function'
  ) {
    return;
  }
  const hydrationTier = readStartupHydrationTier(requestOptions);
  const markDetail = {
    ...(detail && typeof detail === 'object' ? detail : {}),
    hydrationTier,
  };
  startupMetrics.markOnce(`startup_followup_${name}`, markDetail);
  startupMetrics.markOnce(`startup_followup_${hydrationTier}_${name}`, markDetail);
  const progress = ({ fetch_started: 75, payload_received: 85, apply_complete: 90, render_complete: 95 })[name];
  if (progress && typeof startupMetrics.advanceInitialRefresh === 'function') {
    startupMetrics.advanceInitialRefresh(progress);
  }
}

function scheduleStartupFollowupPaintMark(name, requestOptions = {}, readDetail) {
  if (
    !requestOptions.startupRefresh
    || !startupMetrics
    || typeof startupMetrics.schedulePaintMark !== 'function'
  ) {
    return;
  }
  const hydrationTier = readStartupHydrationTier(requestOptions);
  const detailReader = typeof readDetail === 'function' ? readDetail : () => ({});
  const readMarkDetail = () => ({
    ...detailReader(),
    hydrationTier,
  });
  startupMetrics.schedulePaintMark(`startup_followup_${name}`, readMarkDetail);
  startupMetrics.schedulePaintMark(`startup_followup_${hydrationTier}_${name}`, readMarkDetail);
}

function scheduleSidebarRender() {
  if (pendingSidebarRenderFrameId && typeof cancelBrowserAnimationFrame === 'function') {
    cancelBrowserAnimationFrame(pendingSidebarRenderFrameId);
  }
  const renderSidebarOnNextFrame = () => {
    pendingSidebarRenderFrameId = 0;
    renderSidebar();
  };
  if (typeof scheduleBrowserAnimationFrame === 'function') {
    pendingSidebarRenderFrameId = scheduleBrowserAnimationFrame(renderSidebarOnNextFrame);
    return;
  }
  renderSidebarOnNextFrame();
}

function renderView(options = {}) {
  // A save still being written shows as it will leave the library, in every render.
  if (typeof saveFoldDecisions !== 'undefined') saveFoldDecisions.show();
  const renderOptions = { ...options };
  const galleryScroll = document.getElementById('albums-scroll');
  if (
    options.preserveAbsoluteScroll === true
    && options.absoluteScrollPositionApplied === true
    && galleryScroll
  ) {
    // The immediate mobile return already restored these coordinates. A later
    // response can prepend content, so preserve the visible album from here.
    renderOptions.preserveAbsoluteScroll = false;
    delete renderOptions.absoluteScrollPosition;
    delete renderOptions.absoluteScrollPositionApplied;
  }
  const preserveMountedSelectedViewNodes = Boolean(
    options.preserveMountedGalleryChildren === true
    && options.retainMountedSelectedViewState
    && typeof options.retainMountedSelectedViewState === 'object'
  );
  const searchInput = document.getElementById('search-input');
  if (searchInput) {
    searchInput.value = String(state.ui?.searchDraftQuery ?? state.view.query ?? '');
    if (typeof updateSearchClearAction === 'function') updateSearchClearAction(searchInput);
  }
  const searchForm = document.getElementById('search-form');
  const ensureHiddenInput = (name, values) => {
    if (!(searchForm instanceof HTMLFormElement)) return;
    searchForm.querySelectorAll(`input[type="hidden"][name="${cssEscape(name)}"]`).forEach((input) => input.remove());
    values
      .map((value) => String(value || '').trim())
      .filter(Boolean)
      .forEach((value) => {
        const input = document.createElement('input');
        input.type = 'hidden';
        input.name = name;
        input.value = value;
        searchForm.appendChild(input);
      });
  };
  ensureHiddenInput('artist', state.view.selected_artist ? [state.view.selected_artist] : []);
  ensureHiddenInput('gallery_scope', state.view.gallery_scope ? [state.view.gallery_scope] : []);
  ensureHiddenInput(
    'gallery_display',
    state.view.gallery_display_mode && state.view.gallery_display_mode !== 'cards'
      ? [state.view.gallery_display_mode]
      : [],
  );
  ensureHiddenInput(
    'gallery_scale_percent',
    Number.isInteger(Number(state.view.gallery_scale_percent)) && Number(state.view.gallery_scale_percent) !== 100
      ? [String(state.view.gallery_scale_percent)]
      : [],
  );
  ensureHiddenInput('category', state.view.visible_library_categories || []);
  if (!preserveMountedSelectedViewNodes) {
    renderRelated();
  }
  if (options.preserveMountedGallery !== true && !preserveMountedSelectedViewNodes) {
    renderArtistGroups(renderOptions);
  } else if (typeof updateGalleryMainChrome === 'function') {
    // Retained cards do not imply that search or artist context is unchanged.
    updateGalleryMainChrome();
  }
  renderLibraryLoader(state.status);
  scheduleSidebarRender();
  if (typeof syncMobileHome === 'function') syncMobileHome();
  if (typeof syncMobileGalleryControls === 'function') syncMobileGalleryControls();
  if (isPagedRootGallery()) {
    scheduleBrowserAnimationFrame(() => {
      scheduleBrowserAnimationFrame(() => { void loadNextRootGalleryPage(); });
    });
  }
}

function hasEquivalentGalleryRenderTopology(retainedGroups, canonicalGroups) {
  const retained = Array.isArray(retainedGroups) ? retainedGroups : [];
  const canonical = Array.isArray(canonicalGroups) ? canonicalGroups : [];
  if (!retained.length || retained.length !== canonical.length) return false;
  try {
    const buildSignature = (groups) => JSON.stringify(groups.map((group) => {
      const albums = Array.isArray(group?.albums) ? group.albums : [];
      return [
        String(group?.display_artist_key || group?.artist || ''),
        String(group?.artist_display || group?.artist || 'Artist'),
        albums.map((album) => getAlbumCardRenderKey(album)),
      ];
    }));
    return buildSignature(retained) === buildSignature(canonical);
  } catch (_error) {
    return false;
  }
}

function queueStartupHydrationFollowup(endpoint, options = {}) {
  const normalizedEndpoint = String(endpoint || '').trim();
  if (!normalizedEndpoint) {
    state.ui.pendingStartupHydrationFollowup = null;
    return;
  }
  const requestedQueuedAtMs = Number(options?.queuedAtMs || 0);
  const queuedAtMs = requestedQueuedAtMs > 0 ? requestedQueuedAtMs : Date.now();
  const {
    queuedAtMs: _ignoredQueuedAtMs,
    originatingViewStateRevision: _ignoredOriginatingViewStateRevision,
    ...normalizedOptions
  } = (options && typeof options === 'object') ? options : {};
  state.ui.pendingStartupHydrationFollowup = {
    endpoint: normalizedEndpoint,
    queuedAtMs,
    originatingViewStateRevision: Number(
      options?.originatingViewStateRevision ?? readViewStateRevision(),
    ),
    options: {
      startupRefresh: true,
      preserveScroll: true,
      startupHydrationTier: 'full',
      ...normalizedOptions,
    },
  };
}

function clearStartupHydrationFollowup() {
  const pendingFollowup = state.ui.pendingStartupHydrationFollowup;
  state.ui.pendingStartupHydrationFollowup = null;
  return pendingFollowup && typeof pendingFollowup === 'object'
    ? pendingFollowup
    : null;
}

function dispatchStartupHydrationFollowup(followup, delayMs = 0) {
  const normalizedFollowup = followup && typeof followup === 'object'
    ? followup
    : null;
  if (!normalizedFollowup?.endpoint) {
    return;
  }
  const runDispatch = () => {
    const rootViewStillOwnsStartupHydration = Boolean(
      !String(state.view.query || '').trim()
      && !String(state.view.selected_artist || '').trim()
    );
    const userNavigationOwnsRequestSlot = userNavigationOwnsViewRequestSlot();
    const requiredCurrentGeneration = Boolean(
      state.awaitingInitialDataRefresh
      && rootViewStillOwnsStartupHydration
      && !userNavigationOwnsRequestSlot
      && normalizedFollowup.options?.startupRefresh === true
      && String(normalizedFollowup.options?.startupHydrationTier || '') === 'full'
      && Number(normalizedFollowup.originatingViewStateRevision || 0) === readViewStateRevision()
    );
    const followupAgeMs = Math.max(
      0,
      Date.now() - Number(normalizedFollowup.queuedAtMs || Date.now()),
    );
    if (followupAgeMs > STARTUP_FOLLOWUP_MAX_AGE_MS && !requiredCurrentGeneration) {
      clearStartupHydrationFollowup();
      state.awaitingInitialDataRefresh = false;
      return;
    }
    const retainedView = normalizedFollowup.options?.retainMountedSelectedViewState;
    const retainsSelectedSidebar = Boolean(
      normalizedFollowup.options?.startupHydrationTier === 'sidebar'
      && retainedView
      && String(retainedView.query || '').trim() === String(state.view.query || '').trim()
      && String(retainedView.selected_artist || '').trim() === String(state.view.selected_artist || '').trim()
    );
    // A follow-up kept for a selected view that is no longer shown (another artist, a search, or Home) would
    // bring that selection back when it applies (FTC-GALLERY-STARTUP-005Q).
    if (!retainsSelectedSidebar
      && (retainedView || String(state.view.query || '').trim() || String(state.view.selected_artist || '').trim())) {
      clearStartupHydrationFollowup();
      state.awaitingInitialDataRefresh = false;
      return;
    }
    if (
      Number(normalizedFollowup.originatingViewStateRevision || 0)
      !== readViewStateRevision()
    ) {
      clearStartupHydrationFollowup();
      state.awaitingInitialDataRefresh = false;
      return;
    }
    const utilityModal = document.getElementById('utility-modal');
    const utilityModalOpen = Boolean(utilityModal && !utilityModal.hidden);
    if (utilityModalOpen) {
      const deferredFollowup = clearStartupHydrationFollowup() || normalizedFollowup;
      state.ui.deferredUtilityViewRequest = {
        url: deferredFollowup.endpoint,
        push: false,
        options: deferredFollowup.options,
        originatingViewStateRevision: Number(
          deferredFollowup.originatingViewStateRevision || 0,
        ),
      };
      return;
    }
    if (state.busy) {
      queueStartupHydrationFollowup(normalizedFollowup.endpoint, {
        ...(normalizedFollowup.options || {}),
        queuedAtMs: normalizedFollowup.queuedAtMs,
        originatingViewStateRevision: normalizedFollowup.originatingViewStateRevision,
      });
      scheduleBrowserTimeout(() => {
        const retryFollowup = state.ui.pendingStartupHydrationFollowup;
        if (!retryFollowup?.endpoint) return;
        dispatchStartupHydrationFollowup(retryFollowup);
      }, STARTUP_FOLLOWUP_RETRY_DELAY_MS);
      return;
    }
    const nextFollowup = clearStartupHydrationFollowup() || normalizedFollowup;
    fetchAndRender(
      nextFollowup.endpoint,
      false,
      nextFollowup.options,
    );
  };
  if (delayMs > 0) {
    scheduleBrowserTimeout(runDispatch, delayMs);
    return;
  }
  Promise.resolve().then(runDispatch);
}

// The tree's own revision (the server's gallery source generation, carried by each status poll): it moves only
// when what the tree lists can change, never for album-only work such as a cover lookup or a gallery catch-up
// batch, which move the inventory revision (owner 2026-12-08: the whole tree, 531 KB, was read on every move).
function artistTreeStatusRevision(status = state.status) {
  const revision = status?.artist_tree_revision;
  return typeof revision === 'string' && revision ? revision : null;
}

// Every read of the library's whole artist tree goes through here. A scope not yet published answers pending with
// the gallery publication it missed; the read then waits under its own key until /status reports a later
// publication (owner, 2026-12-16: "i need proper architecture"): one request per publication, no retry loop and
// no give-up timer. Resolves to the response, or to null while the read waits. `resume` asks again; without it the
// status poll's own call asks again once the wait is cleared.
async function fetchArtistTree(key, url, init, resume = null) {
  const response = await fetchProjectionOnce(url, init);
  if (response.status !== 503 || isDeviceCopyAnswer(response)) return response;
  const pending = await response.clone().json().catch(() => null);
  if (pending?.code !== 'gallery_projection_pending') return response;
  const revision = pending.publication_revision;
  state.ui.artistTreePublicationWaits = {
    ...state.ui.artistTreePublicationWaits,
    [key]: { revision: typeof revision === 'string' ? revision : null, resume },
  };
  return null;
}

function artistTreeAwaitsPublication(key) {
  return Boolean(state.ui.artistTreePublicationWaits?.[key]);
}

// From the status poll: a tree read that missed an earlier publication than /status reports asks again, once.
function resumeArtistTreeReadsAfterPublication(status = state.status) {
  const revision = status?.gallery_publication_revision;
  const waits = state.ui.artistTreePublicationWaits;
  if (typeof revision !== 'string' || !revision || !waits) return;
  const due = Object.entries(waits).filter(([, wait]) => wait.revision !== revision);
  if (!due.length) return;
  state.ui.artistTreePublicationWaits = Object.fromEntries(
    Object.entries(waits).filter(([, wait]) => wait.revision === revision));
  due.forEach(([, wait]) => wait.resume?.());
}

// Watcher changes reach the tree on their own, without reloading the gallery or an open album.
// A tree the server sends (a whole tree, or a window of the root tree) shows the saves this page is still
// writing (optimistic-artist-tree.js).
function withPendingArtistTreeEditsInView(view) {
  return typeof applyPendingArtistTreeEditsToView === 'function' ? applyPendingArtistTreeEditsToView(view) : view;
}

async function refreshArtistTreeAfterInventoryMutation(revision) {
  const statusTreeRevision = artistTreeStatusRevision();
  if (statusTreeRevision && state.ui.appliedArtistTreeRevision === statusTreeRevision) {
    state.ui.pendingArtistTreeRefresh = false;
    return;
  }
  // The tree's own revision, when the server reports one, decides alone: the catch-up that brings the published
  // list up to date moves it without a later inventory revision (owner, 2026-12-17).
  const treeRevision = Number(state.ui.appliedArtistTreeInventoryMutationRevision);
  if (!statusTreeRevision && Number.isSafeInteger(treeRevision) && treeRevision >= revision) {
    state.ui.pendingArtistTreeRefresh = false;
    return;
  }
  // A search tree lists only its matches, so the next search response owns it.
  if (String(state.view?.query || '').trim()
    || !Array.isArray(state.view?.artists_sidebar) || !state.view.artists_sidebar.length) {
    state.ui.pendingArtistTreeRefresh = false;
    return;
  }
  // A gallery request in flight owns the view, a tree waiting on a publication asks only once that lands, and a
  // library tree still to arrive brings the change with it; each time the tree waits for a later poll.
  const viewBusy = () => Boolean(state.ui.pendingViewTransition || state.ui.activeViewRequestUrl);
  if (viewBusy() || artistTreeAwaitsPublication('inventory') || state.ui.rootArtistTreeDeferred) return;
  const viewRevision = readViewStateRevision();
  // A root tree held a window at a time re-reads the window it holds, by rank; never the whole tree.
  const windowStart = state.view.artists_sidebar_start;
  const windowed = Number.isSafeInteger(windowStart);
  const treeUrl = windowed
    ? buildSidebarArtistWindowUrl(state.view, { start: windowStart, size: SIDEBAR_ARTIST_WINDOW_SIZE })
    : buildApiUrl({ ...state.view, selected_artist: '' }, { payloadTier: 'sidebar' });
  // The purpose header marks a tree-only read; a failed read is retried by the next poll.
  const response = await fetchArtistTree('inventory', treeUrl, {
    headers: { Accept: 'application/json', 'X-Album-Haven-View-Purpose': 'artist-tree' },
  });
  if (!response) return;
  const data = await response.json();
  if (typeof applyArtistLabels === 'function') applyArtistLabels(data?.artist_labels);
  const rows = windowed ? data?.artists : data?.artists_sidebar;
  if (!response.ok || !Array.isArray(rows)) {
    throw new Error(data?.error || 'Failed to load the artist tree.');
  }
  if (viewBusy() || readViewStateRevision() !== viewRevision
    || String(state.view?.query || '').trim()) return;
  Object.assign(state.view, withPendingArtistTreeEditsInView(windowed
    ? { artists_sidebar: rows, artists_sidebar_start: Number(data.start) || 0,
      artist_count: Number(data.artist_count) || 0 }
    : { artists_sidebar: rows }));
  if (Object.prototype.hasOwnProperty.call(data, 'show_all_artists_sidebar_link')) {
    state.view.show_all_artists_sidebar_link = data.show_all_artists_sidebar_link;
  }
  const responseRevision = Number(data.inventory_mutation_revision);
  state.ui.appliedArtistTreeInventoryMutationRevision = Number.isSafeInteger(responseRevision)
    ? responseRevision
    : revision;
  if (statusTreeRevision) state.ui.appliedArtistTreeRevision = statusTreeRevision;
  state.ui.pendingArtistTreeRefresh = false;
  renderSidebar();
}

// The library's tree waits for its scope's first publication (owner, 2026-12-19, question 13): the library view
// owns the wait, so a navigation meanwhile keeps it, and the sidebar shows placeholder rows until the status poll
// that reports the publication reads the tree (loadDeferredRootArtistTree). It is the only wait for that tree: an
// artist page's start-up read, whose tree ends its start-up, hands both over (startupEndsWithArtistTree).
function awaitFirstArtistTreePublication() {
  state.ui.rootArtistTreeDeferred = true;
  if (state.ui.rootArtistTreeBuilding) return;
  state.ui.rootArtistTreeBuilding = true;
  renderSidebar();
}

// The paged root page arrives with only the tree's first rows (artists_sidebar_deferred); the tree's first
// window follows once the first screen is up, and a failed read is retried by the next status poll (one still
// unpublished, by the poll that reports its publication). A later view keeps it, as it keeps any tree it was
// not sent.
async function loadDeferredRootArtistTree() {
  if (!state.ui.rootArtistTreeDeferred || state.ui.rootArtistTreeLoading
    || artistTreeAwaitsPublication('deferred-root')) return;
  state.ui.rootArtistTreeLoading = true;
  const statusTreeRevision = artistTreeStatusRevision();
  let data;
  try {
    const treeUrl = buildApiUrl({ ...state.view, selected_artist: '' }, { payloadTier: 'artist_tree' });
    const response = await fetchArtistTree('deferred-root', treeUrl, {
      headers: { Accept: 'application/json', 'X-Album-Haven-View-Purpose': 'artist-tree' },
    }, state.ui.startupEndsWithArtistTree ? resumeDeferredRootArtistTree : null);
    if (!response) {
      awaitFirstArtistTreePublication();
      return;
    }
    data = await response.json();
    if (typeof applyArtistLabels === 'function') applyArtistLabels(data?.artist_labels);
    if (!response.ok || !Array.isArray(data?.artists_sidebar)) {
      throw new Error(data?.error || 'Failed to load the artist tree.');
    }
  } finally {
    state.ui.rootArtistTreeLoading = false;
  }
  state.ui.rootArtistTreeDeferred = false;
  state.ui.rootArtistTreeBuilding = false;
  // The tree is as new as this answer: a library change it already lists does not read it again.
  if (Number.isSafeInteger(data.inventory_mutation_revision)) {
    state.ui.appliedArtistTreeInventoryMutationRevision = data.inventory_mutation_revision;
  }
  if (statusTreeRevision) state.ui.appliedArtistTreeRevision = statusTreeRevision;
  // The boot view's flag no longer describes any view once the window is here.
  const tree = {
    ...withPendingArtistTreeEditsInView({
      artists_sidebar: data.artists_sidebar,
      artists_sidebar_start: data.artists_sidebar_start ?? null,
      artist_count: data.artist_count,
    }),
    ...(Object.prototype.hasOwnProperty.call(data, 'show_all_artists_sidebar_link')
      ? { show_all_artists_sidebar_link: data.show_all_artists_sidebar_link } : {}),
    artists_sidebar_deferred: false,
  };
  if (state.view) state.view.artists_sidebar_deferred = false;
  if (state.ui.startupEndsWithArtistTree) {
    state.ui.startupEndsWithArtistTree = false;
    startupMetrics.completeInitialRefresh(state.view);
  }
  // An artist opened from the rows shown meanwhile kept them as the sidebar's (sidebarArtistsOverride), and the
  // sidebar lists those before the view's own: the tree replaces them too. A window of the root tree stays the
  // view's own, never a pinned copy, so the override is dropped for it.
  if (Array.isArray(state.gallery?.sidebarArtistsOverride) && state.gallery.sidebarArtistsOverride.length) {
    state.gallery.sidebarArtistsOverride = Number.isSafeInteger(tree.artists_sidebar_start)
      ? null
      : tree.artists_sidebar;
  }
  // A search tree lists only its matches: the root tree waits for the search to be cleared.
  if (String(state.view?.query || '').trim()) {
    if (state.ui.preSearchView) Object.assign(state.ui.preSearchView, tree);
    return;
  }
  // The tree's first window: an artist selected deeper in the tree arrived with its own window around it
  // (FTC-GALLERY-NAV-052), which stays shown while the window around that artist is read again at this
  // publication; an artist the publication removed answers with the first window.
  const selected = String(state.view?.selected_artist || '').trim();
  const holdsSelected = rows => Array.isArray(rows) && rows.some(item => item?.artist === selected);
  if (selected && holdsSelected(state.view.artists_sidebar) && !holdsSelected(tree.artists_sidebar)
    && Number.isSafeInteger(tree.artists_sidebar_start)) {
    state.view.artist_count = tree.artist_count;
    state.ui.sidebarArtistWindowAnswered = null;
    renderSidebar();
    await loadSidebarArtistWindow(0, 0, { artist: selected });
    return;
  }
  Object.assign(state.view, tree);
  renderSidebar();
}

// The poll that reports the publication asks here, before its own gallery refresh, so the start-up does not end after
// that. A read that fails leaves the tree to the next poll.
function resumeDeferredRootArtistTree() {
  loadDeferredRootArtistTree().catch((error) => {
    console.error('[AlbumHaven][Gallery] Failed to load the artist tree.', error);
  });
}

// The root tree is held a window at a time (artists_sidebar_start of artist_count, 0374). Rows a scrolled
// sidebar shows but does not hold are read by rank, one window at a time, from the artist tree route; the
// window replaces the one held, so the page never holds the whole tree. A window that was just answered is not
// asked again until the tree or its scope changes.
const SIDEBAR_ARTIST_WINDOW_SIZE = 200;

function sidebarArtistWindowScope(view) {
  return JSON.stringify([view?.gallery_scope || '', view?.visible_library_categories || []]);
}

function buildSidebarArtistWindowUrl(view, params) {
  const url = new URL('/library/artist-tree', 'http://localhost');
  Object.entries(params).forEach(([key, value]) => url.searchParams.set(key, String(value)));
  if (view.gallery_scope) url.searchParams.set('gallery_scope', view.gallery_scope);
  (view.visible_library_categories || []).forEach(category => url.searchParams.append('category', category));
  return `${url.pathname}${url.search}`;
}

// Ranks [from, to), or with ``artist`` the window around that artist (a selection to reveal). The latest
// request wins: a window that arrives after a newer one was asked for is dropped. A scope not yet published
// waits for its publication (fetchArtistTree) and then asks for the same window again. A caller that wants
// the window only while something still holds (``wanted``: the exact search's field) gets no request and no
// window once it does not; ``shown`` runs after the window is in the sidebar.
async function loadSidebarArtistWindow(from, to, { artist = '', wanted = null, shown = null } = {}) {
  if (wanted && !wanted()) return;
  const view = state.view;
  const count = Number(view?.artist_count);
  if (!view || String(view.query || '').trim() || !Number.isSafeInteger(view.artists_sidebar_start)
    || !(count > 0)) return;
  const { start, size } = window.NavigationTree.windowRequest(from, to, count, SIDEBAR_ARTIST_WINDOW_SIZE);
  const url = buildSidebarArtistWindowUrl(view, artist
    ? { artist, before: Math.floor(SIDEBAR_ARTIST_WINDOW_SIZE / 2), size: SIDEBAR_ARTIST_WINDOW_SIZE }
    : { start, size });
  const scope = sidebarArtistWindowScope(view);
  // An artist the published tree does not list was answered so at a tree revision: the same question waits for
  // /status to report another one (the publication of an edit that adds it), never for a timer.
  const notInTree = state.ui.sidebarArtistNotInTree;
  if (artist && notInTree && notInTree.url === url
    && notInTree.revision === (artistTreeStatusRevision() ?? notInTree.revision)) return;
  const answered = state.ui.sidebarArtistWindowAnswered;
  if (state.ui.sidebarArtistWindowLoading === url
    || (answered && answered.url === url && answered.count === count && answered.rows === view.artists_sidebar)) {
    return;
  }
  state.ui.sidebarArtistWindowLoading = url;
  let data;
  try {
    const response = await fetchArtistTree('window', url, {
      headers: { Accept: 'application/json', 'X-Album-Haven-View-Purpose': 'artist-tree' },
    }, () => { loadSidebarArtistWindow(from, to, { artist, wanted, shown }).catch(() => {}); });
    if (!response) return;
    data = await response.json();
    if (typeof applyArtistLabels === 'function') applyArtistLabels(data?.artist_labels);
    if (!response.ok || !Array.isArray(data?.artists)) {
      throw new Error(data?.error || 'Failed to load the artist tree.');
    }
  } finally {
    if (state.ui.sidebarArtistWindowLoading === url) state.ui.sidebarArtistWindowLoading = '';
    else data = null;
  }
  // A newer window request, a search, another scope or a whole tree owns the tree now. A gallery page that
  // replaced the view meanwhile shows the same root tree: the window is its own, since that page may not
  // render the sidebar again to ask for it (FTC-GALLERY-NAV-032).
  const current = state.view;
  if (!data || !current || String(current.query || '').trim() || sidebarArtistWindowScope(current) !== scope
    || !Number.isSafeInteger(current.artists_sidebar_start) || (wanted && !wanted())) return;
  if (artist && data.artist_found === false) {
    // The tree keeps the rows it holds and the selection shows without a row: the first window is not this
    // artist's, and replacing the held rows with it would move the tree away from where it is.
    state.ui.sidebarArtistNotInTree = { url, revision: data.artist_tree_revision ?? null };
    return;
  }
  Object.assign(current, withPendingArtistTreeEditsInView({
    artists_sidebar: data.artists,
    artists_sidebar_start: Number(data.start) || 0,
    artist_count: Number(data.artist_count) || 0,
  }));
  state.ui.sidebarArtistWindowAnswered = { url, count: current.artist_count, rows: current.artists_sidebar };
  renderSidebar();
  shown?.();
}

// The OfflineNotice line at the end of the gallery: [message] shows it, '' hides it.
function setGalleryEndOffline(message) {
  const notice = typeof document === 'undefined' ? null : document.getElementById?.('gallery-end-offline');
  if (!notice) return;
  const text = notice.querySelector?.('.offline-notice__text');
  if (text && message) text.textContent = message;
  // Written only when it changes: every applied view clears it (applyViewPayload).
  if (notice.hidden !== !message) notice.hidden = !message;
}

// Brings a view shown from the device copy up to date in place. The first requests after a reconnect can still fail:
// such a refresh is asked for again once the server answers.
async function refreshViewFromCopy(options = {}) {
  try {
    await refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true, ...options });
  } catch (error) {
    if (error?.serverUnreachable) refreshCopyOnNextServerAnswer();
  }
}

// The server answers again (onServerReachableAgain): the view that could not load loads, a view
// shown from the device copy is brought up to date in place, and a gallery that could not load
// more continues where it stopped.
function resumeGalleryAfterServerReachable({ copyServed = false } = {}) {
  const notice = typeof document === 'undefined' ? null : document.getElementById?.('gallery-end-offline');
  const endWasOffline = Boolean(notice && !notice.hidden);
  setGalleryEndOffline('');
  if (state.ui?.galleryUnreachable) {
    void fetchAndRender(`${window.location.pathname}${window.location.search}`, false).catch(() => {});
  } else if (copyServed) {
    void refreshViewFromCopy();
  } else if (endWasOffline) {
    void loadNextRootGalleryPage();
  }
}
if (typeof onServerReachableAgain === 'function') onServerReachableAgain(resumeGalleryAfterServerReachable);

function fetchGalleryViewResponse(url, signal) {
  return fetchRetryingPendingProjection(url, { headers: { Accept: 'application/json' }, signal });
}

async function readGalleryResponse(response, ownsResponse) {
  if (response.status === 401) {
    if (ownsResponse() && !window.AlbumHavenAppearance?.instance?.sessionExpired?.()) window.location.assign('/login');
    throw new Error('Sign in again to continue.');
  }
  const responsePayload = await response.json();
  const data = typeof expandCompactSelectedArtistGroups === 'function'
    ? expandCompactSelectedArtistGroups(responsePayload)
    : responsePayload;
  if (!response.ok || data?.ok === false) {
    throw new Error(data?.error || `View request failed: ${response.status}`);
  }
  if (typeof applyArtistLabels === 'function') applyArtistLabels(data?.artist_labels);
  // The tree in a response doesn't hold the saves this page is still writing.
  if (Array.isArray(data?.artists_sidebar)) withPendingArtistTreeEditsInView(data);
  return data;
}

// Whether a preserveScroll request refreshes the loaded paged root gallery in place.
function refreshesRootGalleryWindow(apiUrl, options) {
  if (!options.preserveScroll || options.startupRefresh || !isPagedRootGallery()) return false;
  const url = new URL(apiUrl, 'http://localhost');
  if (url.pathname !== '/view-data' || url.searchParams.get('surface') !== 'albums'
    || !url.searchParams.has('gallery_page_size')
    || (url.searchParams.has('payload_tier') && url.searchParams.get('payload_tier') !== 'full')
    || ['q', 'artist', 'genre', 'mood', 'style', 'duration_min', 'duration_max',
      'related_artist', 'primary_filter', 'gallery_cursor', 'root_sidebar']
      .some(key => url.searchParams.has(key))) return false;
  const scope = state.view.gallery_page_scope || state.view;
  if (String(scope.gallery_scope || '') !== String(url.searchParams.get('gallery_scope') || '')) return false;
  const categories = [...(scope.visible_library_categories || [])].sort();
  const requestedCategories = url.searchParams.getAll('category').sort();
  if (JSON.stringify(categories) !== JSON.stringify(requestedCategories)) return false;
  return (state.view.artist_groups || []).some(group => (group.albums || []).length > 0);
}

async function recoverRootGalleryWindow(
  apiUrl, response, windowArtists, controller, ownsResponse,
  { omitSidebar = true } = {},
) {
  const requestedArtist = String(
    new URL(apiUrl, 'http://localhost').searchParams.get('gallery_anchor_artist') || '',
  ).trim();
  const artists = [...new Set(windowArtists)].filter(Boolean);
  if (response && requestedArtist) {
    const requestedIndex = artists.indexOf(requestedArtist);
    if (requestedIndex >= 0) artists.splice(requestedIndex, 1);
    artists.unshift(requestedArtist);
  }
  let artistIndex = 0;
  let currentResponse = response;
  let currentUrl = apiUrl;
  let restarted = false;
  let requestCount = currentResponse ? 1 : 0;
  const fetchArtist = async artist => {
    if (requestCount >= ROOT_GALLERY_ANCHOR_RECOVERY_REQUEST_LIMIT) {
      throw new Error('The previously viewed gallery artists are unavailable. Refresh the gallery to continue.');
    }
    requestCount += 1;
    const url = new URL(apiUrl, 'http://localhost');
    url.searchParams.delete('gallery_cursor');
    url.searchParams.set('gallery_page_size', '50');
    url.searchParams.set('gallery_anchor_artist', artist);
    if (omitSidebar) url.searchParams.set('omit_sidebar', '1');
    else url.searchParams.delete('omit_sidebar');
    const nextUrl = `${url.pathname}${url.search}`;
    const nextResponse = await fetchGalleryViewResponse(nextUrl, controller?.signal);
    return ownsResponse() ? { response: nextResponse, url: nextUrl } : null;
  };
  if (!currentResponse) {
    if (!artists.length) {
      throw new Error('The previously viewed gallery artists are unavailable. Refresh the gallery to continue.');
    }
    const initial = await fetchArtist(artists[artistIndex]);
    if (!initial) return null;
    currentResponse = initial.response;
    currentUrl = initial.url;
  }
  while (ownsResponse()) {
    if (currentResponse.status === 409) {
      if (restarted) throw new Error('Root gallery changed again while refreshing the visible albums.');
      if (!artists.length) break;
      restarted = true;
      const retry = await fetchArtist(artists[artistIndex]);
      if (!retry) return null;
      currentResponse = retry.response;
      currentUrl = retry.url;
      continue;
    }
    if (currentResponse.status === 400) {
      const failure = await currentResponse.json();
      if (!ownsResponse()) return null;
      const message = String(failure?.error || failure?.detail || 'Unable to refresh gallery.');
      if (message !== 'Gallery artist anchor is unavailable.') throw new Error(message);
      artistIndex += 1;
      if (artistIndex >= artists.length) break;
      const alternate = await fetchArtist(artists[artistIndex]);
      if (!alternate) return null;
      currentResponse = alternate.response;
      currentUrl = alternate.url;
      continue;
    }
    return { response: currentResponse, url: currentUrl };
  }
  throw new Error('The previously viewed gallery artists are unavailable. Refresh the gallery to continue.');
}

// A search refresh asks to keep its auto-picked artist (keep_artist); the answer may no longer pick one (an
// edit moved the artist's matches away). The address then names the view on screen, not the artist it lost.
function syncAddressAfterKeptArtistRefresh(apiUrl) {
  if (!new URL(apiUrl, 'http://localhost').searchParams.has('keep_artist')) return;
  const addressArtist = String(new URL(getBrowserLocationHref()).searchParams.get('artist') || '').trim();
  if (addressArtist !== String(state.view?.selected_artist || '').trim()) replaceBrowserViewState(state.view);
}

// [url]'s view with no albums: its name in the bar and, in place of the albums, why they cannot
// be shown. The next view the server answers replaces it.
function applyUnreachableView(url) {
  const requested = parseBrowserUrlState(url);
  const subject = requested.selected_artist
    || (requested.query ? `results for "${requested.query}"` : 'the library');
  applyViewPayload({
    ...state.view,
    selected_artist: requested.selected_artist,
    all_artists_active: requested.all_artists_active,
    query: requested.query,
    related_artists: [],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    artist_count: 0,
    album_count: 0,
    gallery_page: null,
  }, { trackSidebarReveal: false });
  state.ui.galleryUnreachable = serverUnreachableDetail(subject);
  if (typeof document !== 'undefined') document.body?.toggleAttribute?.('data-gallery-view-unreachable', true);
}

function showUnreachableView(apiUrl, push) {
  applyUnreachableView(apiUrl);
  renderView({ resetScrollForUserArtistSelection: true });
  if (push) pushBrowserViewState(state.view);
}

async function fetchAndRender(url, push = true, options = {}) {
  const requestOptions = (options && typeof options === 'object') ? options : {};
  // A deferred start-up hydration, whichever path dispatches it, drops itself while the user's navigation holds the
  // slot: it would abort that request, and the click would be lost (FTC-LOOSE-OWNER-002). The navigation brings the
  // view the user chose, which completes start-up readiness.
  if (requestOptions.startupRefresh === true && userNavigationOwnsViewRequestSlot()) {
    clearStartupHydrationFollowup();
    state.awaitingInitialDataRefresh = false;
    return false;
  }
  cancelRootGalleryPageRequest();
  // A view the user has already chosen (it shows as selected) is named in the address when its request starts,
  // so a reload before the response keeps the choice; the response then pushes no second entry.
  // A view the user chose: its request changes the address, or asks once more for one whose answer was dropped.
  const userNavigation = Boolean(push || requestOptions.pushViewNow || requestOptions.repeatsDroppedAnswer)
    && !requestOptions.startupRefresh && !requestOptions.backgroundRefresh;
  if (requestOptions.pushViewNow) {
    pushBrowserViewState(requestOptions.pushViewNow);
    push = false;
  }
  const albumDetailPrewarmSearchGeneration = state.ui?.albumDetailPrewarmSearchSuspended
    ? Number(state.ui.albumDetailPrewarmSearchGeneration || 0)
    : 0;
  let waveformPeakLoadSuspension = null;
  if (typeof cancelTrackModalAlbumDetailsPrewarms === 'function') {
    cancelTrackModalAlbumDetailsPrewarms();
  }
  const canInterruptCurrent = requestOptions.interruptCurrent !== false;
  const restartIfSameUrl = requestOptions.restartIfSameUrl === true;
  let apiUrl = url.startsWith('/view-data') || url.startsWith('/home-data')
    ? url
    : buildApiUrl(parseBrowserUrlState(url));
  // Reading scrollTop forces a layout, so only a root window refresh, which needs it, reads it.
  const refreshesRootWindow = refreshesRootGalleryWindow(apiUrl, requestOptions);
  const galleryScrollTop = refreshesRootWindow
    ? Number(document.getElementById('albums-scroll')?.scrollTop || 0)
    : 0;
  const rootWindow = refreshesRootWindow
    ? rootGalleryViewportArtists(
      state.view.artist_groups,
      typeof virtualGrid === 'undefined' ? null : virtualGrid?.captureScrollAnchor?.(),
      galleryScrollTop,
    )
    : null;
  // Once scrolled, or in a jump's window, refresh the window on screen rather than the top of
  // the gallery or the jump's original target.
  if (rootWindow?.artists.length && (galleryScrollTop > 0 || state.view.gallery_page?.anchor_artist)) {
    const refreshUrl = new URL(apiUrl, 'http://localhost');
    if (!refreshUrl.searchParams.has('gallery_anchor_artist')) {
      refreshUrl.searchParams.set('gallery_anchor_artist', rootWindow.artists[0]);
      apiUrl = `${refreshUrl.pathname}${refreshUrl.search}`;
    }
  }
  const retainedRootGalleryPage = rootWindow ? state.view?.gallery_page : null;
  const encodedCommittedQuery = String(
    apiUrl.match(/(?:[?&])q=([^&]*)/)?.[1] || ''
  ).replace(/\+/g, ' ');
  let committedQuery = encodedCommittedQuery;
  try {
    committedQuery = decodeURIComponent(encodedCommittedQuery);
  } catch (_error) {
    // A malformed query is not eligible for mounted-gallery preservation.
    committedQuery = '';
  }
  const retainedCommittedSearchGallery = (
    apiUrl.startsWith('/view-data')
    && (
      String(committedQuery || '').trim()
      || requestOptions.retainMountedGalleryIfEquivalent === true
    )
    && Array.isArray(state.view?.artist_groups)
    && state.view.artist_groups.some((group) => (
      Array.isArray(group?.albums) && group.albums.length > 0
    ))
  )
    ? state.view.artist_groups
    : null;
  if (!requestOptions.startupRefresh) {
    clearStartupHydrationFollowup();
    // Foreground navigation supersedes a Home hydration deferred by Settings,
    // including a resumed request that was just interrupted by this search.
    state.ui.deferredUtilityViewRequest = null;
    state.awaitingInitialDataRefresh = false;
  }
  if (state.busy) {
    if (
      String(state.ui.activeViewRequestUrl || '') === apiUrl
      && Number(state.ui.activeViewRequestTagEditMutationRevision || 0)
        === Number(state.ui.tagEditOptimisticMutationRevision || 0)
      && Number(state.ui.activeViewRequestCoverMutationRevision || 0)
        === Number(state.ui.albumCoverMutationRevision || 0)
    ) {
      const activeController = state.ui.activeViewRequestController;
      if (
        restartIfSameUrl
        && activeController
        && typeof activeController.abort === 'function'
      ) {
        activeController.abort();
      } else {
        state.ui.activeViewRequestPush = Boolean(state.ui.activeViewRequestPush || push);
        return false;
      }
    }
    const activeController = state.ui.activeViewRequestController;
    if (canInterruptCurrent && activeController && typeof activeController.abort === 'function') {
      activeController.abort();
    } else {
      state.ui.pendingViewRequest = {
        url,
        push,
        options: requestOptions,
        originatingViewStateRevision: readViewStateRevision(),
      };
      return false;
    }
  }
  if (typeof suspendPlayerWaveformPeakLoadsForForegroundView === 'function') {
    waveformPeakLoadSuspension = state.ui?.pendingSearchWaveformPeakLoadSuspension || null;
    if (waveformPeakLoadSuspension) {
      state.ui.pendingSearchWaveformPeakLoadSuspension = null;
    } else {
      waveformPeakLoadSuspension = suspendPlayerWaveformPeakLoadsForForegroundView();
    }
  }
  const shouldReconcileFamilyPrefetch = Boolean(
    String(state.view?.selected_artist || '').trim()
    || String(state.ui?.pendingSidebarSelectedArtist || '').trim(),
  );
  const familyPrefetchReconciliationGeneration = (
    shouldReconcileFamilyPrefetch
    && typeof galleryCoverLoadScheduler !== 'undefined'
    && typeof galleryCoverLoadScheduler.beginFamilyPrefetchReconciliation === 'function'
  )
    ? galleryCoverLoadScheduler.beginFamilyPrefetchReconciliation()
    : 0;
  let viewRendered = false;
  const requestId = Number(state.ui.activeViewRequestId || 0) + 1;
  const requestViewStateRevision = readViewStateRevision();
  const requestTagEditMutationRevision = Number(state.ui.tagEditOptimisticMutationRevision || 0);
  const requestCoverMutationRevision = Number(state.ui.albumCoverMutationRevision || 0);
  const requestModalAlbum = state.modalReleases?.[state.modalReleaseIndex] || null;
  const requestModalCoverAuthority = requestModalAlbum ? { ...requestModalAlbum } : null;
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  state.ui.activeViewRequestId = requestId;
  state.ui.activeViewRequestTagEditMutationRevision = requestTagEditMutationRevision;
  state.ui.activeViewRequestCoverMutationRevision = requestCoverMutationRevision;
  state.ui.activeViewRequestUrl = apiUrl;
  state.ui.activeViewRequestPush = Boolean(push);
  state.ui.activeViewRequestStartupRefresh = Boolean(requestOptions.startupRefresh);
  state.ui.activeViewRequestBackgroundRefresh = Boolean(requestOptions.backgroundRefresh);
  state.ui.activeViewRequestStartupHydrationTier = state.ui.activeViewRequestStartupRefresh
    ? String(requestOptions.startupHydrationTier || 'full')
    : '';
  state.ui.activeViewRequestController = controller;
  state.ui.activeViewRequestRestoreShownPage = userNavigation
    ? () => restoreShownPageAfterNavigation(requestOptions)
    : null;
  state.ui.pendingViewRequest = null;
  // A search's Loose Tracks indicator runs alongside it, not after the gallery.
  if (typeof prefetchLibraryNonAlbumSearch === 'function') prefetchLibraryNonAlbumSearch(apiUrl);
  state.busy = true;
  state.ui.activeViewPayloadReady = false;
  const retainsMountedSelectedViewState = Boolean(
    requestOptions.retainMountedSelectedViewState
    && typeof requestOptions.retainMountedSelectedViewState === 'object'
  );
  if (!retainsMountedSelectedViewState) {
    renderRelated();
  }
  if (requestOptions.showSearchProgress || requestOptions.showViewTransition || state.ui.pendingViewTransition
    || (!requestOptions.preserveScroll && requestOptions.skipPendingViewTransition !== true)) {
    beginPendingViewTransition(requestId, requestOptions);
  }
  if (!requestOptions.preserveScanPage && !state.ui.scanPageReturnContext) {
    state.ui.forceScanPageVisible = false;
  }
  if (requestOptions.preserveGalleryOptionsMenu !== true && !requestOptions.startupRefresh) {
    hideGalleryOptionsMenu();
  }
  try {
    markStartupFollowup('fetch_started', requestOptions, {
      endpoint: apiUrl,
    });
    // The start-up tree is the library view's own, also under an artist's page: while its scope is first published,
    // the gallery follows without it and the library's tree waits (awaitFirstArtistTreePublication). Any other request
    // that keeps the mounted view reads only that tree (after a search or a Sources change): an unpublished scope
    // waits for its publication, and the view it was asked for, if still shown, asks again then, unless the library's
    // tree is still to arrive and brings it.
    const startupTreeRead = Boolean(requestOptions.startupRefresh && requestOptions.startupHydrationTier === 'sidebar');
    let response = startupTreeRead
      ? await fetchArtistTree('deferred-root', apiUrl, { headers: { Accept: 'application/json' }, signal: controller?.signal },
        retainsMountedSelectedViewState ? resumeDeferredRootArtistTree : null)
      : retainsMountedSelectedViewState
        ? await fetchArtistTree('view', apiUrl, { headers: { Accept: 'application/json' }, signal: controller?.signal },
          () => {
            if (state.ui.rootArtistTreeDeferred || readViewStateRevision() !== requestViewStateRevision) return;
            void fetchAndRender(apiUrl, push, { ...requestOptions, retainMountedSelectedViewState: { ...state.view } })
              .catch(() => {});
          })
        : await fetchGalleryViewResponse(apiUrl, controller?.signal);
    if (!response) {
      if (startupTreeRead) {
        state.ui.startupEndsWithArtistTree = retainsMountedSelectedViewState;
        awaitFirstArtistTreePublication();
        queueStartupHydrationFollowup(requestOptions.startupHydrationFollowupEndpoint, { startupHydrationTier: 'full' });
      }
      return false;
    }
    const ownsInitialResponse = () => requestOwnsCurrentViewState(requestId, requestViewStateRevision);
    if (rootWindow) {
      const recovered = await recoverRootGalleryWindow(
        apiUrl, response, rootWindow.artists, controller, ownsInitialResponse,
        { omitSidebar: false },
      );
      if (!recovered) return false;
      response = recovered.response;
      apiUrl = recovered.url;
    }
    let data = await readGalleryResponse(response, ownsInitialResponse);
    if (rootWindow) {
      data = {
        ...data,
        gallery_page: retainRootGalleryAnchorMetadata(retainedRootGalleryPage, data.gallery_page),
      };
    }
    markStartupFollowup('payload_received', requestOptions, {
      endpoint: apiUrl,
      artistCount: Number(data?.artist_count || 0),
      albumCount: Number(data?.album_count || 0),
      payloadTier: String(data?.payload_tier || ''),
    });
    if (!requestOwnsCurrentViewState(requestId, requestViewStateRevision)) {
      return false;
    }
    if (
      // A response dispatched before a tag edit must not replace its optimistic view.
      requestTagEditMutationRevision !== Number(state.ui.tagEditOptimisticMutationRevision || 0)
      // Artwork published after this request started owns the album cover state.
      || requestCoverMutationRevision !== Number(state.ui.albumCoverMutationRevision || 0)
    ) {
      // Startup has no other request to finish it. A pending cover draws from its own overlay;
      // a pending tag edit has none, so that one is not asked again.
      if (
        requestOptions.startupRefresh
        && !state.ui.pendingViewRequest
        && !(typeof hasPendingTagEditViewMutations === 'function' && hasPendingTagEditViewMutations())
      ) {
        state.ui.pendingViewRequest = {
          url: apiUrl,
          push: state.ui.activeViewRequestPush,
          options: retainsMountedSelectedViewState
            ? { ...requestOptions, retainMountedSelectedViewState: { ...state.view } }
            : requestOptions,
          originatingViewStateRevision: requestViewStateRevision,
        };
      } else if (userNavigation && !state.ui.pendingViewRequest) {
        // The user chose this view: the tree and the address already name it, so it is asked once more, for the
        // page as it is now. Over a tag edit still being saved, or when the repeat is dropped too, the page the
        // user left is put back instead, so tree, address and gallery always agree.
        if (
          !requestOptions.repeatsDroppedAnswer
          && !(typeof hasPendingTagEditViewMutations === 'function' && hasPendingTagEditViewMutations())
        ) {
          const { pushViewNow: _addressAlreadyNamesIt, ...repeatOptions } = requestOptions;
          state.ui.pendingViewRequest = {
            url: apiUrl,
            push: state.ui.activeViewRequestPush,
            options: { ...repeatOptions, repeatsDroppedAnswer: true },
            originatingViewStateRevision: requestViewStateRevision,
          };
        } else {
          restoreShownPageAfterNavigation(requestOptions);
        }
      }
      return false;
    }
    if (typeof requestOptions.shouldApplyResponse === 'function') {
      let shouldApplyResponse = false;
      try {
        shouldApplyResponse = requestOptions.shouldApplyResponse(data) === true;
      } catch (_error) {
        return false;
      }
      if (!shouldApplyResponse) return false;
    }
    const startupHydrationTier = String(requestOptions.startupHydrationTier || 'full');
    if (data.gallery_page && !requestOptions.startupRefresh) state.awaitingInitialDataRefresh = false;
    if (
      requestOptions.startupRefresh
      && startupHydrationTier !== 'sidebar'
      && typeof isEffectivelyEmptyView === 'function'
    ) {
      try {
        if (!isEffectivelyEmptyView(data)) {
          state.awaitingInitialDataRefresh = false;
        }
      } catch (_error) {
        // Leave the flag unchanged when the current payload cannot be classified safely.
      }
    }
    markStartupFollowup('apply_started', requestOptions);
    const retainedMountedSelectedViewState = (
      requestOptions.retainMountedSelectedViewState
      && typeof requestOptions.retainMountedSelectedViewState === 'object'
    )
      ? requestOptions.retainMountedSelectedViewState
      : null;
    const payloadToApply = retainedMountedSelectedViewState
      ? {
        ...state.view,
        ...retainedMountedSelectedViewState,
        ...(
          Object.prototype.hasOwnProperty.call(data || {}, 'artists_sidebar')
            ? { artists_sidebar: data.artists_sidebar, artists_sidebar_start: data.artists_sidebar_start ?? null }
            : {}
        ),
        ...(
          Object.prototype.hasOwnProperty.call(data || {}, 'artist_count')
            ? { artist_count: data.artist_count }
            : {}
        ),
        ...(
          Object.prototype.hasOwnProperty.call(data || {}, 'show_all_artists_sidebar_link')
            ? { show_all_artists_sidebar_link: data.show_all_artists_sidebar_link }
            : {}
        ),
      }
      : data;
    const responseApplyOptions = retainedMountedSelectedViewState
      ? {
        ...requestOptions,
        preserveMountedGalleryChildren: true,
      }
      : requestOptions;
    const responseModalAlbum = state.modalReleases?.[state.modalReleaseIndex] || null;
    const requestKnownAlbum = !requestModalAlbum && responseModalAlbum
      && typeof flattenVisibleAlbums === 'function'
      ? flattenVisibleAlbums().find((album) => album.key === responseModalAlbum.key)
      : null;
    const responseModalCoverAuthority = requestModalCoverAuthority || requestKnownAlbum;
    // Save replaces the known album object even when its selected bytes and
    // legacy selection fields are unchanged. Check before applying this view.
    const responseOwnsModalAlbum = Boolean(responseModalAlbum?.key && responseModalCoverAuthority
      && (!requestModalAlbum || responseModalAlbum === requestModalAlbum)
      && ['cover_ref', 'cover_revision', 'cover_selection_origin', 'cover_selection_provenance',
        'remote_cover_url', 'remote_cover_thumbnail_url', 'remote_cover_source'].every(
        (field) => responseModalAlbum[field] === responseModalCoverAuthority[field],
      ));
    const responseInventoryMutationRevision = Number(data?.inventory_mutation_revision);
    const responseProjectionIsCurrent = data?.gallery_page?.projection_stale !== true;
    if (responseProjectionIsCurrent
      && Number.isSafeInteger(responseInventoryMutationRevision)
      && responseInventoryMutationRevision >= 0) {
      [
        payloadToApply?.primary_artist_groups,
        payloadToApply?.family_artist_groups,
        payloadToApply?.artist_groups,
      ].forEach((groups) => {
        if (!Array.isArray(groups)) return;
        groups.forEach((group) => {
          if (!Array.isArray(group?.albums)) return;
          group.albums.forEach((album) => {
            if (album && typeof album === 'object') {
              album.identity_revision = responseInventoryMutationRevision;
            }
          });
        });
      });
    }
    applyViewPayload(payloadToApply, responseApplyOptions);
    const previousAppliedInventoryMutationRevision = Number(
      state.ui.appliedViewInventoryMutationRevision,
    );
    const appliedInventoryMutationRevision = Number(data?.inventory_mutation_revision);
    const appliedNewInventoryRevision = Number.isSafeInteger(appliedInventoryMutationRevision)
      && appliedInventoryMutationRevision >= 0
      && (
        !Number.isSafeInteger(previousAppliedInventoryMutationRevision)
        || appliedInventoryMutationRevision > previousAppliedInventoryMutationRevision
      );
    if (responseProjectionIsCurrent
      && Number.isSafeInteger(appliedInventoryMutationRevision)
      && appliedInventoryMutationRevision >= 0
      && Array.isArray(payloadToApply?.artists_sidebar)) {
      state.ui.appliedArtistTreeInventoryMutationRevision = appliedInventoryMutationRevision;
      if (artistTreeStatusRevision()) state.ui.appliedArtistTreeRevision = artistTreeStatusRevision();
    }
    // A stale projection's albums lag its revision; counting it as applied kept the gallery from refetching.
    if (responseProjectionIsCurrent
      && Number.isSafeInteger(appliedInventoryMutationRevision)
      && appliedInventoryMutationRevision >= 0) {
      state.ui.appliedViewInventoryMutationRevision = appliedInventoryMutationRevision;
      const observedInventoryMutationRevision = Number(
        state.status?.inventory_mutation_revision,
      );
      if (
        state.ui.pendingInventoryMutationViewRefresh
        && isCanonicalFullViewPayload(data, requestOptions)
        && Number.isSafeInteger(observedInventoryMutationRevision)
        && appliedInventoryMutationRevision >= observedInventoryMutationRevision
      ) {
        state.ui.pendingInventoryMutationViewRefresh = false;
      }
    }
    // Cards whose stored duplicate results wait for the background pass (a large rescan's marks).
    const responseDuplicateStateSettled = ![
      payloadToApply?.primary_artist_groups,
      payloadToApply?.family_artist_groups,
      payloadToApply?.artist_groups,
    ].some((groups) => Array.isArray(groups) && groups.some(
      (group) => Array.isArray(group?.albums) && group.albums.some((album) => album?.duplicate_state_pending === true),
    ));
    if (responseProjectionIsCurrent && responseDuplicateStateSettled) {
      state.ui.staleProjectionViewRefreshCount = 0;
      state.ui.staleProjectionViewRefreshDueAt = null;
    } else {
      // The library change is not published in the gallery (or the cards' duplicate state) yet, and the
      // status revision has already moved for it, so nothing else would ask again: an idle poll refetches,
      // backing off.
      const staleProjectionViewRefreshCount = Number(state.ui.staleProjectionViewRefreshCount || 0);
      if (staleProjectionViewRefreshCount < STALE_PROJECTION_VIEW_REFRESH_LIMIT) {
        state.ui.staleProjectionViewRefreshCount = staleProjectionViewRefreshCount + 1;
        state.ui.staleProjectionViewRefreshDueAt = Date.now()
          + STALE_PROJECTION_VIEW_REFRESH_BASE_DELAY_MS * (2 ** staleProjectionViewRefreshCount);
      }
    }
    finishPendingViewTransition(requestId);
    markStartupFollowup('apply_complete', requestOptions, {
      artistCount: Number(state.view?.artist_count || 0),
      albumCount: Number(state.view?.album_count || 0),
    });
    markStartupFollowup('render_started', requestOptions);
    attachModalEvents();
    state.ui.activeViewPayloadReady = true;
    const mountedGalleryContainer = document.getElementById('artist-groups');
    const hasMountedGalleryContent = Boolean(
      mountedGalleryContainer?.querySelector('.artist-section, .album-card'),
    );
    const preserveMountedGallery = Boolean(
      retainedCommittedSearchGallery
      && requestOptions.preserveScroll !== false
      && hasMountedGalleryContent
      && hasEquivalentGalleryRenderTopology(
        retainedCommittedSearchGallery,
        state.view?.artist_groups,
      )
    );
    renderView({
      ...responseApplyOptions,
      ...(responseApplyOptions.preserveScroll === true && hasMountedGalleryContent
        ? { preserveMountedGalleryChildren: true }
        : {}),
      ...(preserveMountedGallery ? { preserveMountedGallery: true } : {}),
      // The window replaces the loaded artists above it; their height stays as space, holding the scroll.
      ...(rootWindow ? { holdGalleryScrollTop: true } : {}),
    });
    if (appliedNewInventoryRevision
        && typeof invalidateAllHydratedTrackModalAlbumDetails === 'function') {
      invalidateAllHydratedTrackModalAlbumDetails(appliedInventoryMutationRevision);
      if (typeof refreshOpenTrackModalAfterInventoryMutation === 'function') {
        // An open album that no longer exists must not leave the applied gallery half-finished.
        const openTrackModalRefresh = refreshOpenTrackModalAfterInventoryMutation()
          .catch((modalRefreshError) => {
            console.error('[AlbumHaven][Watcher] Failed to refresh the open album.', modalRefreshError);
          });
        // A caller that reports the applied gallery first takes the open album's reload instead.
        if (typeof requestOptions.deferOpenTrackModalRefresh === 'function') {
          requestOptions.deferOpenTrackModalRefresh(openTrackModalRefresh);
        } else {
          await openTrackModalRefresh;
        }
      }
    }
    const currentModalAlbum = state.modalReleases?.[state.modalReleaseIndex] || null;
    if (responseOwnsModalAlbum && currentModalAlbum === responseModalAlbum
        && typeof refreshOpenTrackModalVersionState === 'function'
        && typeof flattenVisibleAlbums === 'function'
        && typeof albumRequiresHydration === 'function') {
      const canonicalAlbum = [data.primary_artist_groups, data.family_artist_groups, data.artist_groups]
        .flatMap((groups) => (Array.isArray(groups) ? groups : []))
        .flatMap((group) => (Array.isArray(group?.albums) ? group.albums : []))
        .find((album) => (
          album.key === currentModalAlbum.key && !albumRequiresHydration(album)
          && (Object.prototype.hasOwnProperty.call(album, 'cover_ref')
            || Object.prototype.hasOwnProperty.call(album, 'remote_cover_url'))
        ));
      if (canonicalAlbum && !retainedMountedSelectedViewState) {
        refreshOpenTrackModalVersionState(currentModalAlbum.key, canonicalAlbum);
      }
    }
    if (
      requestOptions.preserveGalleryOptionsMenu === true
      && state.gallery?.menuOpen
      && typeof renderGalleryOptionsMenu === 'function'
    ) {
      renderGalleryOptionsMenu();
    }
    viewRendered = true;
    markStartupFollowup('render_complete', requestOptions, {
      artistHeadingCount: document.querySelectorAll('#artist-groups .artist-section').length,
      sidebarArtistCount: document.querySelectorAll('#sidebar-list [data-sidebar-artist]').length,
    });
    scheduleStartupFollowupPaintMark('first_post_render_paint', requestOptions, () => ({
      artistHeadingCount: document.querySelectorAll('#artist-groups .artist-section').length,
      splitLabelCount: document.querySelectorAll('#artist-groups .section-split-label').length,
    }));
    if (
      requestOptions.startupRefresh
      && startupMetrics
      && typeof startupMetrics.completeVisibleInitialRefresh === 'function'
    ) {
      startupMetrics.completeVisibleInitialRefresh(state.view, {
        hydrationTier: startupHydrationTier,
      });
    }
    // A selected page answered while its root sidebar was still being rebuilt names the sidebar request.
    const startupFollowupEndpoint = requestOptions.startupRefresh
      ? String(requestOptions.startupHydrationFollowupEndpoint || data?.root_sidebar_followup_endpoint || '').trim()
      : '';
    if (
      response.ok
      && data?.ok !== false
      && (
        (requestOptions.startupRefresh && !startupFollowupEndpoint)
        || isCanonicalFullViewPayload(data, requestOptions)
      )
    ) {
      startupMetrics.completeInitialRefresh(state.view);
    }
    if (startupFollowupEndpoint) {
      const followupHydrationTier = startupHydrationTier === 'sidebar' ? 'full' : 'sidebar';
      queueStartupHydrationFollowup(
        startupFollowupEndpoint,
        {
          startupHydrationTier: followupHydrationTier,
          ...(followupHydrationTier === 'sidebar'
            ? {
              retainMountedSelectedViewState: { ...state.view },
              skipPendingViewTransition: true,
            }
            : {}),
        },
      );
    }
    if (state.ui.activeViewRequestPush) pushBrowserViewState(state.view);
    else syncAddressAfterKeptArtistRefresh(apiUrl);
    recordSuccessfulCanonicalFullViewApply(data, requestOptions);
    consumePendingScanCompletionViewRefresh(requestId, data, requestOptions);
    // A selected page that asked for its root tree after startup (a Sources change on an artist page)
    // was answered before that tree was built: the tree follows, and the page stays as it is.
    const rootSidebarFollowupEndpoint = requestOptions.startupRefresh
      ? '' : String(data?.root_sidebar_followup_endpoint || '').trim();
    if (rootSidebarFollowupEndpoint && !state.ui.pendingViewRequest) {
      state.ui.pendingViewRequest = {
        url: rootSidebarFollowupEndpoint,
        push: false,
        options: {
          preserveScroll: true,
          preserveSidebarState: false,
          revealSidebarSelection: true,
          retainMountedSelectedViewState: { ...state.view },
          skipPendingViewTransition: true,
          // The tree completes the request that asked for it: a Sources switch keeps its menu open.
          preserveGalleryOptionsMenu: requestOptions.preserveGalleryOptionsMenu === true,
        },
        originatingViewStateRevision: readViewStateRevision(),
      };
    }
    return true;
  } catch (error) {
    if (!requestOwnsCurrentViewState(requestId, requestViewStateRevision)) {
      return false;
    }
    finishPendingViewTransition(requestId, { restoreCurrentGallery: true });
    const deferredUtilityRequest = state.ui.deferredUtilityViewRequest;
    const sameGenerationUtilityDeferralOwnsRetry = Boolean(
      deferredUtilityRequest?.url === apiUrl
      && Number(deferredUtilityRequest.originatingViewStateRevision || 0)
        === requestViewStateRevision
      && deferredUtilityRequest.options?.startupRefresh === true
      && String(deferredUtilityRequest.options?.startupHydrationTier || '') === 'full'
    );
    const terminalFullStartupHydration = Boolean(
      requestOptions.startupRefresh === true
      && String(requestOptions.startupHydrationTier || 'full') === 'full'
    );
    if (terminalFullStartupHydration && !sameGenerationUtilityDeferralOwnsRetry) {
      state.awaitingInitialDataRefresh = false;
    }
    if (error?.name === 'AbortError') {
      clearStartupHydrationFollowup();
      return false;
    }
    clearStartupHydrationFollowup();
    // The startup screen asks the same request again while the server answers, however slowly, and
    // says Offline or Server unavailable only under the reachability rule (owner 2026-12-06).
    if (requestOptions.startupRefresh) {
      void window.AlbumHavenStartupProgress?.fail({
        serverUnreachable: error?.serverUnreachable === true,
        retry: () => {
          if (terminalFullStartupHydration) state.awaitingInitialDataRefresh = true;
          fetchAndRender(apiUrl, push, requestOptions).catch(() => {});
        },
      });
    }
    if (typeof clearPendingSidebarSelection === 'function') {
      clearPendingSidebarSelection();
      renderSidebar();
    }
    // A view opened while the server cannot be reached names what was asked for and why it is
    // empty, rather than leaving the previous view on screen as if nothing happened.
    if (error?.serverUnreachable && !requestOptions.preserveScroll && !requestOptions.startupRefresh) {
      showUnreachableView(apiUrl, push);
      return false;
    }
    // The repeat of a dropped answer was sent by the page, so nobody waits for it: the click's own failure
    // handling runs here.
    if (requestOptions.repeatsDroppedAnswer && typeof requestOptions.navigationFailed === 'function') {
      requestOptions.navigationFailed();
      return false;
    }
    throw error;
  } finally {
    if (
      albumDetailPrewarmSearchGeneration > 0
      && Number(state.ui?.albumDetailPrewarmSearchGeneration || 0)
        === albumDetailPrewarmSearchGeneration
    ) {
      state.ui.albumDetailPrewarmSearchSuspended = false;
    }
    if (
      (!viewRendered || retainsMountedSelectedViewState)
      && familyPrefetchReconciliationGeneration
      && typeof galleryCoverLoadScheduler !== 'undefined'
      && typeof galleryCoverLoadScheduler.cancelFamilyPrefetchReconciliation === 'function'
    ) {
      galleryCoverLoadScheduler.cancelFamilyPrefetchReconciliation(
        familyPrefetchReconciliationGeneration,
      );
    }
    if (requestOwnsCurrentViewState(requestId, requestViewStateRevision)) {
      finishPendingViewTransition(requestId, { restoreCurrentGallery: true });
    } else {
      // A view applied locally meanwhile (a reused or optimistic artist view) took the view without a request of
      // its own: this request's transition still ends with it, so no transition waits on nothing (FTC-TAGS-026P).
      // A newer request's transition carries its own id and is left alone.
      finishPendingViewTransition(requestId);
    }
    if (state.ui.activeViewRequestId === requestId) {
      state.ui.activeViewRequestController = null;
      state.ui.activeViewRequestRestoreShownPage = null;
      state.ui.activeViewRequestTagEditMutationRevision = null;
      state.ui.activeViewRequestUrl = '';
      state.ui.activeViewRequestPush = false;
      state.ui.activeViewRequestStartupRefresh = false;
      state.ui.activeViewRequestBackgroundRefresh = false;
      state.ui.activeViewRequestStartupHydrationTier = '';
      state.busy = false;
      state.ui.activeViewPayloadReady = false;
      if (
        !viewRendered
        && !retainsMountedSelectedViewState
        && requestOwnsCurrentViewState(requestId, requestViewStateRevision)
      ) {
        renderRelated();
      }
      const pendingRequest = state.ui.pendingViewRequest;
      const pendingStartupHydrationFollowup = state.ui.pendingStartupHydrationFollowup;
      let pendingViewRequestDispatched = false;
      if (pendingRequest) {
        state.ui.pendingViewRequest = null;
        const pendingOriginatingRevision = Number(
          pendingRequest.originatingViewStateRevision || 0,
        );
        if (pendingOriginatingRevision === readViewStateRevision()) {
          clearStartupHydrationFollowup();
          pendingViewRequestDispatched = true;
          fetchAndRender(
            pendingRequest.url,
            pendingRequest.push,
            pendingRequest.options,
          );
        }
      }
      if (pendingViewRequestDispatched) {
        // The current queued request owns the active slot.
      } else if (await dispatchPendingScanCompletionViewRefresh()) {
        // The one-shot post-scan refresh now owns the active request slot.
      } else if (await dispatchPendingCoverCompletionViewRefresh()) {
        // The one-shot post-cover refresh now owns the active request slot.
      } else if (pendingStartupHydrationFollowup) {
        dispatchStartupHydrationFollowup(
          pendingStartupHydrationFollowup,
          STARTUP_FOLLOWUP_VISIBLE_READY_DELAY_MS,
        );
      }
      const utilityModal = document.getElementById('utility-modal');
      if (
        state.ui.deferredUtilityViewRequest?.url
        && Boolean(!utilityModal || utilityModal.hidden)
        && typeof resumeDeferredUtilityViewRequest === 'function'
      ) {
        Promise.resolve().then(() => resumeDeferredUtilityViewRequest());
      }
    }
    if (
      waveformPeakLoadSuspension
      && typeof resumePlayerWaveformPeakLoadsAfterForegroundView === 'function'
    ) {
      void Promise.resolve(
        resumePlayerWaveformPeakLoadsAfterForegroundView(waveformPeakLoadSuspension),
      ).catch(() => {});
    }
    if (
      !state.busy
      && !state.ui.pendingViewRequest
      && !state.ui.scanPageReturnContext
      && !state.ui.forceScanPageVisible
    ) {
      resumeScanPageGalleryCoverLoads();
    }
  }
}

async function triggerLibraryRefresh(fullRescan = false) {
  const indicator = document.getElementById('scan-indicator');
  if (!indicator) return;
  if (state.status?.scan_in_progress || state.status?.relations_in_progress) {
    showToast('Library scan is already running.', 'info', 2200);
    return false;
  }
  if (state.status?.covers_in_progress) {
    return false;
  }
  const previousStatus = { ...state.status };
  const action = claimLibraryStatusAction(true);
  state.ui.scanCancellationAcknowledged = false;
  indicator.classList.remove('is-done', 'is-idle');
  indicator.classList.add('is-busy');
  indicator.title = 'Starting library scan...';
  startStatusIndicatorImmediately({
    scan_in_progress: true,
    scan_processed: 0,
    scan_total: 0,
    relations_in_progress: false,
    relations_processed: 0,
    relations_total: 0,
  });
  try {
    const response = await fetch('/refresh-api', {
      method: 'POST',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ full_rescan: Boolean(fullRescan) }),
    });
    const data = await response.json().catch(() => ({}));
    // Reads taken before HTTP acceptance may still contain the pre-start snapshot.
    if (!settleLibraryStatusAction(action)) return false;
    if (response.status === 409 && data?.already_running) {
      updateStatusIndicator(previousStatus);
      showToast('Library scan is already running.', 'info', 2200);
      scheduleStatusPoll(250);
      return false;
    }
    if (!response.ok || data?.ok === false) {
      throw new Error(data?.error || `Refresh failed: ${response.status}`);
    }
    if (fullRescan) {
      state.status = {
        ...state.status,
        scan_in_progress: true,
        scan_mode: 'manual_full_rescan',
      };
    }
    state.wasPollingBusy = true;
    showToast('Library scan started.', 'success', 2200);
    scheduleStatusPoll(250);
    return true;
  } catch (error) {
    if (!settleLibraryStatusAction(action)) return false;
    updateStatusIndicator(previousStatus);
    indicator.classList.remove('is-busy');
    indicator.classList.add('is-done');
    indicator.title = 'Unable to start library scan';
    showToast('Unable to start library scan.', 'error', 3200);
    return false;
  }
}
// The page a navigation left is shown again when its view will not come: the tree and the address stop naming the
// view that was asked for. A tree click brings its own way back (restoreShownPage); any other navigation had not
// changed the address yet and only marked the tree.
function restoreShownPageAfterNavigation(requestOptions = {}) {
  if (typeof requestOptions.restoreShownPage === 'function') {
    requestOptions.restoreShownPage();
    return;
  }
  if (typeof clearPendingSidebarSelection === 'function') clearPendingSidebarSelection();
  renderSidebar();
}

// restoreInterruptedNavigation: the caller takes the view for something that is not a navigation (a tag save), so
// a view the user had asked for and is still loading will never be shown. The page goes back to the one on
// screen. A newer navigation does not pass it: it brings its own tree row and address.
function claimLocalViewStateNavigation({ restoreInterruptedNavigation = false } = {}) {
  cancelRootGalleryPageRequest();
  state.ui.viewStateRevision = Number(state.ui.viewStateRevision || 0) + 1;
  state.ui.pendingViewRequest = null;
  const hadPendingTransition = Boolean(state.ui.pendingViewTransition);
  state.ui.pendingViewTransition = false;
  state.ui.pendingViewTransitionRequestId = 0;
  const restoreShownPage = state.ui.activeViewRequestRestoreShownPage;
  state.ui.activeViewRequestRestoreShownPage = null;
  const activeController = state.ui.activeViewRequestController;
  if (activeController && typeof activeController.abort === 'function') {
    activeController.abort();
  }
  if (restoreInterruptedNavigation && typeof restoreShownPage === 'function') restoreShownPage();
  // The loading state of the ended transition is taken off the page now; nothing else is due to draw it.
  if (hadPendingTransition) renderLibraryLoader(state.status);
}

function suspendScanPageGalleryCoverLoads() {
  if (Number(state.ui.scanPageCoverLoadSuspensionToken || 0)) return;
  if (
    typeof virtualGrid === 'undefined'
    || !virtualGrid
    || typeof virtualGrid.suspendSelectedArtistCoverLoadsForUserAction !== 'function'
  ) return;
  state.ui.scanPageCoverLoadSuspensionToken = Number(
    virtualGrid.suspendSelectedArtistCoverLoadsForUserAction() || 0,
  );
}

function resumeScanPageGalleryCoverLoads() {
  const token = Number(state.ui.scanPageCoverLoadSuspensionToken || 0);
  state.ui.scanPageCoverLoadSuspensionToken = 0;
  if (
    !token
    || typeof virtualGrid === 'undefined'
    || !virtualGrid
    || typeof virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction !== 'function'
  ) return;
  virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(token);
}


function openScanPage() {
  if (!state.ui.scanPageReturnContext) {
    const galleryScroll = document.getElementById('albums-scroll');
    state.ui.scanPageReturnContext = {
      view: JSON.parse(JSON.stringify(state.view || {})),
      searchDraftQuery: String(state.ui.searchDraftQuery ?? state.view?.query ?? ''),
      url: typeof window !== 'undefined' ? String(window.location?.href || '') : '',
      galleryScrollPosition: galleryScroll ? {
        scrollTop: Number(galleryScroll.scrollTop || 0),
        scrollLeft: Number(galleryScroll.scrollLeft || 0),
      } : null,
    };
  }
  suspendScanPageGalleryCoverLoads();
  state.ui.forceScanPageVisible = true;
  const searchInput = document.getElementById('search-input');
  if (searchInput) {
    searchInput.value = '';
    if (typeof updateSearchClearAction === 'function') updateSearchClearAction(searchInput);
  }
  renderSidebar();
  renderRelated();
  renderLibraryLoader(state.status, { scanPageVisible: true });
}

function abandonScanPageForNavigation(options = {}) {
  const scanPageWasVisible = Boolean(
    state.ui.scanPageReturnContext
    || state.ui.forceScanPageVisible
  );
  if (!scanPageWasVisible) return false;

  claimLocalViewStateNavigation();
  state.ui.scanPageReturnContext = null;
  state.ui.forceScanPageVisible = false;
  if (typeof unmountLibraryStatusBar === 'function') unmountLibraryStatusBar();
  if (options.clearSelection === true) {
    state.view = {
      ...state.view,
      selected_artist: '',
      all_artists_active: false,
      related_filter_artists: [],
      primary_filter_active: false,
      related_artists: [],
      primary_artist_groups: [],
      family_artist_groups: [],
    };
    state.ui.pendingSidebarSelectedArtist = '';
    state.ui.pendingSidebarAllArtistsActive = false;
    renderSidebar();
    renderRelated();
  }
  return true;
}

function closeScanPage() {
  const returnContext = state.ui.scanPageReturnContext;
  state.ui.forceScanPageVisible = false;
  if (!returnContext) {
    resumeScanPageGalleryCoverLoads();
    renderLibraryLoader(state.status);
    return;
  }
  claimLocalViewStateNavigation();
  const currentViewUsable = typeof isEffectivelyEmptyView !== 'function'
    || !isEffectivelyEmptyView(state.view);
  const retainedViewUsable = returnContext.view
    && (
      typeof isEffectivelyEmptyView !== 'function'
      || !isEffectivelyEmptyView(returnContext.view)
    );
  const restoreRetainedCancelledView = Boolean(
    returnContext.scanCancelled === true
    && retainedViewUsable
  );
  if (
    retainedViewUsable
    && (
      !currentViewUsable
      || restoreRetainedCancelledView
    )
  ) {
    state.view = JSON.parse(JSON.stringify(returnContext.view));
  }
  state.ui.searchDraftQuery = String(returnContext.searchDraftQuery ?? state.view?.query ?? '');
  state.ui.scanPageReturnContext = null;
  if (typeof unmountLibraryStatusBar === 'function') unmountLibraryStatusBar();
  const searchInput = document.getElementById('search-input');
  if (searchInput) {
    searchInput.value = state.ui.searchDraftQuery;
    if (typeof updateSearchClearAction === 'function') updateSearchClearAction(searchInput);
  }
  if (
    returnContext.url
    && typeof window !== 'undefined'
    && window.history?.replaceState
    && String(window.location?.href || '') !== returnContext.url
  ) {
    window.history.replaceState(window.history.state, '', returnContext.url);
  }
  const mountedGallery = document.getElementById('artist-groups');
  const retainedGalleryCardsRemainMounted = Boolean(
    returnContext.view
    && typeof hasEquivalentGalleryRenderTopology === 'function'
    && hasEquivalentGalleryRenderTopology(
      returnContext.view.artist_groups,
      state.view?.artist_groups,
    )
    && mountedGallery
    && typeof mountedGallery.querySelectorAll === 'function'
    && mountedGallery.querySelectorAll('.album-card').length > 0
  );
  if (retainedGalleryCardsRemainMounted) {
    renderView({ preserveMountedGallery: true });
  } else {
    renderView(returnContext.galleryScrollPosition ? {
      preserveScroll: true,
      preserveAbsoluteScroll: true,
      absoluteScrollPosition: returnContext.galleryScrollPosition,
    } : undefined);
  }
  const galleryScroll = document.getElementById('albums-scroll');
  if (galleryScroll && returnContext.galleryScrollPosition) {
    galleryScroll.scrollTop = returnContext.galleryScrollPosition.scrollTop;
    galleryScroll.scrollLeft = returnContext.galleryScrollPosition.scrollLeft;
  }
  resumeScanPageGalleryCoverLoads();
}

async function cancelLibraryScan() {
  if (state.ui.scanCancellationPending) return false;
  const isFullRescan = String(state.status?.scan_mode || '') === 'manual_full_rescan';
  const scanLabel = isFullRescan ? 'full rescan' : 'scan';
  const action = claimLibraryStatusAction(false);
  state.ui.scanCancellationPending = true;
  renderLibraryLoader(state.status, {
    scanPageVisible: Boolean(state.ui.scanPageReturnContext),
  });
  try {
    const response = await fetch('/cancel-refresh-api', {
      method: 'POST',
      headers: { Accept: 'application/json' },
    });
    const data = await response.json();
    if (!settleLibraryStatusAction(action)) return false;
    if (!response.ok || !data?.ok) {
      throw new Error(data?.error || `Failed to cancel ${scanLabel} (${response.status}).`);
    }
    if (!state.ui.scanPageReturnContext) {
      state.ui.forceScanPageVisible = false;
    }
    if (data.cancelled && state.ui.scanPageReturnContext) {
      state.ui.scanPageReturnContext.scanCancelled = true;
    }
    state.ui.scanCancellationAcknowledged = Boolean(data.cancelled);
    state.status = {
      ...state.status,
      scan_in_progress: false,
      scan_mode: 'idle',
    };
    renderLibraryLoader(state.status);
    showToast(
      data.cancelled
        ? `${isFullRescan ? 'Full rescan' : 'Scan'} cancelled.`
        : 'No scan was running.',
      'success',
      2600,
    );
    scheduleStatusPoll(150);
    return Boolean(data.cancelled);
  } catch (error) {
    if (!settleLibraryStatusAction(action)) return false;
    showToast(error?.message || `Failed to cancel ${scanLabel}.`, 'error', 3200);
    return false;
  } finally {
    if (libraryStatusAction === action) {
      state.ui.scanCancellationPending = false;
      renderLibraryLoader(state.status, {
        scanPageVisible: Boolean(state.ui.scanPageReturnContext),
      });
    }
  }
}

async function browseScannedLibrarySnapshot() {
  if (state.ui.browseScannedResultsLoading) return;
  const browseReturnContext = state.ui.scanPageReturnContext;
  const mountedGalleryViewBeforeBrowse = state.view;
  const browseView = {
    ...state.view,
    query: '',
    selected_artist: '',
    all_artists_active: true,
    related_filter_artists: [],
    primary_filter_active: false,
    surface: {
      ...(state.view?.surface || {}),
      active: 'albums',
    },
    surface_request: 'albums',
  };
  const browseUrl = buildApiUrl(browseView);
  const reusableRootBrowseView = typeof getReusableRootBrowseView === 'function'
    ? getReusableRootBrowseView(browseView, browseReturnContext?.view)
    : null;
  const reusableRootBrowseAvailable = Boolean(
    reusableRootBrowseView
    && !isEffectivelyEmptyView(reusableRootBrowseView),
  );
  if (reusableRootBrowseAvailable) {
    claimLocalViewStateNavigation();
    applyViewPayload({
      ...reusableRootBrowseView,
      query: '',
      selected_artist: '',
      all_artists_active: true,
      related_filter_artists: [],
      primary_filter_active: false,
      surface: browseView.surface,
      surface_request: 'albums',
    }, {
      trackSidebarReveal: false,
    });
    state.ui.scanPageReturnContext = null;
    state.ui.forceScanPageVisible = false;
    if (typeof unmountLibraryStatusBar === 'function') unmountLibraryStatusBar();
    state.ui.searchDraftQuery = '';
    const searchInput = document.getElementById('search-input');
    if (searchInput) searchInput.value = '';
    pushBrowserViewState(state.view);
    const mountedGallery = document.getElementById('artist-groups');
    const reusableGalleryRemainsMounted = Boolean(
      mountedGallery
      && typeof mountedGallery.querySelectorAll === 'function'
      && mountedGallery.querySelectorAll('.album-card').length > 0
      && hasEquivalentGalleryRenderTopology(
        mountedGalleryViewBeforeBrowse?.artist_groups,
        reusableRootBrowseView?.artist_groups,
      )
    );
    renderView(reusableGalleryRemainsMounted ? { preserveMountedGalleryChildren: true } : undefined);
    resumeScanPageGalleryCoverLoads();
    const scanRelatedWorkActive = Boolean(
      state.status?.scan_in_progress
      || state.status?.relations_in_progress
      || state.status?.covers_in_progress
    );
    if (scanRelatedWorkActive) {
      return;
    }
  }
  state.ui.browseScannedResultsLoading = true;
  renderLibraryLoader(state.status);
  try {
    if (reusableRootBrowseAvailable) {
      await fetchAndRender(browseUrl, false, {
        preserveScroll: true,
        restartIfSameUrl: true,
        skipPendingViewTransition: true,
      });
      return;
    }
    let browseRendered = await fetchAndRender(browseUrl, false, {
      preserveScroll: true,
      restartIfSameUrl: true,
    });
    let retryCount = 0;
    while (
      browseReturnContext
      && state.ui.scanPageReturnContext === browseReturnContext
      && isEffectivelyEmptyView(state.view)
      && retryCount < BROWSE_SCANNED_MAX_RETRIES
    ) {
      retryCount += 1;
      await new Promise((resolve) => {
        scheduleBrowserTimeout(resolve, BROWSE_SCANNED_RETRY_DELAY_MS);
      });
      browseRendered = await fetchAndRender(browseUrl, false, {
        preserveScroll: true,
        restartIfSameUrl: true,
      });
    }
    if (isEffectivelyEmptyView(state.view)) {
      showToast('No scanned albums are ready to browse yet.', 'info', 2600);
    } else if (
      browseRendered
      && browseReturnContext
      && state.ui.scanPageReturnContext === browseReturnContext
    ) {
      state.ui.scanPageReturnContext = null;
      state.ui.forceScanPageVisible = false;
      if (typeof unmountLibraryStatusBar === 'function') unmountLibraryStatusBar();
      state.ui.searchDraftQuery = '';
      const searchInput = document.getElementById('search-input');
      if (searchInput) searchInput.value = '';
      pushBrowserViewState(state.view);
      renderView();
      resumeScanPageGalleryCoverLoads();
    }
  } catch (error) {
    showToast(error?.message || 'Unable to load scanned albums yet.', 'error', 3200);
  } finally {
    state.ui.browseScannedResultsLoading = false;
    renderLibraryLoader(state.status);
  }
}

function watcherHealthRefreshSignature(status) {
  const health = status?.watcher_health || {};
  const problems = Array.isArray(health.problems) ? health.problems : [];
  return JSON.stringify([
    String(health.state || ''),
    problems.map(problem => [
      String(problem?.root_key || ''),
      String(problem?.state || ''),
      String(problem?.detected_at || ''),
      String(problem?.message || ''),
      Object.entries(problem?.allowed_actions || {}).sort(([left], [right]) => left.localeCompare(right)),
    ]).sort((left, right) => JSON.stringify(left).localeCompare(JSON.stringify(right))),
  ]);
}

async function pollStatus() {
  const sequence = ++statusPollSequence;
  const readRevision = statusReadRevision;
  const startedDuringPendingStart = Boolean(libraryStatusAction?.pendingStart);
  const ownsStatus = () => sequence === statusPollSequence
    && readRevision === statusReadRevision
    && !startedDuringPendingStart;
  let nextPollDelay = null;
  const knownStatus = state.status || {};
  // Like the inventory revision, the first observed watcher health is a baseline: the loaded lists already reflect it.
  const knownWatcherHealth = Object.prototype.hasOwnProperty.call(knownStatus, 'watcher_health')
    ? watcherHealthRefreshSignature(knownStatus) : null;
  const hadKnownInventoryRevision = Object.prototype.hasOwnProperty.call(
    knownStatus,
    'inventory_mutation_revision',
  );
  const knownInventoryRevision = Number(knownStatus.inventory_mutation_revision || 0);
  const knownGalleryProcessRevision = knownStatus.gallery_process_revision;
  const knownBusy = Boolean(
    knownStatus.scan_in_progress
    || knownStatus.relations_in_progress
    || knownStatus.covers_in_progress
  );
  const coverScheduler = typeof galleryCoverLoadScheduler !== 'undefined'
    ? galleryCoverLoadScheduler
    : null;
  const answersLiveChange = statusPollAnswersLiveChange;
  statusPollAnswersLiveChange = false;
  try {
    if (
      !knownBusy
      && !answersLiveChange
      && coverScheduler?.isForegroundIdle?.() === false
      && typeof coverScheduler.whenForegroundIdle === 'function'
    ) {
      let idleDeadlineId = 0;
      const foregroundIdleBeforeDeadline = await Promise.race([
        coverScheduler.whenForegroundIdle().then(() => true),
        new Promise((resolve) => {
          idleDeadlineId = scheduleBrowserTimeout(
            () => resolve(false),
            STATUS_POLL_FOREGROUND_IDLE_MAX_WAIT_MS,
          );
        }),
      ]);
      if (foregroundIdleBeforeDeadline) {
        clearBrowserTimeout(idleDeadlineId);
        if (ownsStatus()) nextPollDelay = STATUS_POLL_FOREGROUND_IDLE_RETRY_DELAY_MS;
        return;
      }
    }
    const response = await fetch('/status');
    const data = await readGalleryResponse(response, ownsStatus);
    if (startedDuringPendingStart && sequence === statusPollSequence
        && readRevision === statusReadRevision && libraryStatusAction?.coverPreparation
        && data.covers_in_progress && data.covers_phase === 'preparing'
        && data.covers_run_mode === 'manual-bulk'
        && data.scan_generation === knownStatus.scan_generation
        && !data.scan_in_progress && !data.relations_in_progress) {
      updateStatusIndicator({ ...state.status,
        covers_elapsed_seconds: data.covers_elapsed_seconds,
        status_connection_lost: false });
      return;
    }
    if (!ownsStatus()) return;
    updateStatusIndicator({ ...data, status_connection_lost: false });
    const normalizedStatus = state.status;
    if (typeof observeLibraryLiveEventsHead === 'function') observeLibraryLiveEventsHead(data.live_events_head);
    const currentInventoryRevision = Number(
      normalizedStatus.inventory_mutation_revision || 0,
    );
    const inventoryAdvanced = hadKnownInventoryRevision
      && currentInventoryRevision > knownInventoryRevision;
    if (inventoryAdvanced) {
      if (typeof invalidateAllHydratedTrackModalAlbumDetails === 'function') {
        invalidateAllHydratedTrackModalAlbumDetails(currentInventoryRevision);
      }
      const appliedViewInventoryRevision = Number(
        state.ui.appliedViewInventoryMutationRevision,
      );
      if (!Number.isSafeInteger(appliedViewInventoryRevision)
        || appliedViewInventoryRevision < currentInventoryRevision) {
        state.ui.pendingInventoryMutationViewRefresh = true;
      }
    }
    // The tree reads again only when its own revision moved; a server without one counts every inventory advance.
    const statusTreeRevision = artistTreeStatusRevision(normalizedStatus);
    if (statusTreeRevision && !state.ui.appliedArtistTreeRevision) {
      // Like the inventory revision, the first observed tree revision is a baseline: the loaded tree reflects it.
      state.ui.appliedArtistTreeRevision = statusTreeRevision;
    } else if (statusTreeRevision ? statusTreeRevision !== state.ui.appliedArtistTreeRevision : inventoryAdvanced) {
      state.ui.pendingArtistTreeRefresh = true;
    }
    // A republished gallery (a MusicBrainz label for a split name, say) asks for the tree, never for the view:
    // a scan and a cover run publish too, and a pending view reload would refuse the read of their named covers.
    // Any change counts: the server's count restarts with its process.
    if (Number.isSafeInteger(knownGalleryProcessRevision)
      && Number.isSafeInteger(normalizedStatus.gallery_process_revision)
      && normalizedStatus.gallery_process_revision !== knownGalleryProcessRevision) {
      state.ui.pendingArtistTreeRefresh = true;
    }
    // A tree read answered pending asks again only now that a later publication is reported: the deferred root tree
    // and the inventory tree from this poll's own calls below, a view's tree through its resume.
    resumeArtistTreeReadsAfterPublication(normalizedStatus);
    const utility = state.utility;
    const healthChanged = knownWatcherHealth !== null
      && knownWatcherHealth !== watcherHealthRefreshSignature(normalizedStatus);
    // A list read while an evaluation held the index answers from the index as it was; the evaluation moves
    // the index revision, and only that reads the list again (FTC-UTIL-PROBLEMS-014).
    const listedIndexRevision = utility.problematicIndexRevision ?? null;
    const currentIndexRevision = normalizedStatus.problematic_index_revision ?? null;
    const problematicIndexMoved = utility.loaded && !utility.loading
      && listedIndexRevision !== null && currentIndexRevision !== null
      && currentIndexRevision !== listedIndexRevision;
    if (typeof refreshLooseTrackProblemFlagsOnIndexIdle === 'function') {
      refreshLooseTrackProblemFlagsOnIndexIdle(normalizedStatus);
    }
    if ((utility.loaded || utility.loading) && (inventoryAdvanced || healthChanged || problematicIndexMoved)) {
      utility.problematicStatusRefreshRevision = Number(utility.problematicStatusRefreshRevision || 0) + 1;
    }
    const requestedRefreshRevision = Number(utility.problematicStatusRefreshRevision || 0);
    if (!utility.loading && requestedRefreshRevision > Number(utility.problematicStatusSyncedRevision || 0)) {
      try {
        // An earlier in-flight summary cannot satisfy a later status change.
        // Failed/superseded loads return null; keep the change pending for the next poll.
        const refreshedItems = await loadProblematicFiles(true, { preserveSelectedDetail: true, keepUnchangedDetail: true });
        if (!ownsStatus()) return;
        if (state.utility === utility && Array.isArray(refreshedItems)) {
          utility.problematicStatusSyncedRevision = requestedRefreshRevision;
        }
      } catch (problematicFilesError) {
        if (!ownsStatus()) return;
        console.error(
          '[AlbumHaven][Watcher] Failed to refresh Problematic Files after a status change.',
          problematicFilesError,
        );
      }
    }
    const statusObservationSequence = recordSuccessfulStatusObservation();

    const logHistoryRevision = String(
      normalizedStatus.log_history_revision ?? '',
    ).trim();
    if (
      logHistoryRevision
      && logHistoryRevision !== String(state.utility.logHistoryRevision || '')
      && typeof syncUtilityLogHistoryRevision === 'function'
    ) {
      try {
        const historySync = syncUtilityLogHistoryRevision(logHistoryRevision);
        Promise.resolve(historySync).catch((historyError) => {
          console.error(
            '[AlbumHaven][History] Failed to synchronize server-recorded history.',
            historyError,
          );
        });
      } catch (historyError) {
        console.error(
          '[AlbumHaven][History] Failed to synchronize server-recorded history.',
          historyError,
        );
      }
    }

    const scanOutcome = String(normalizedStatus.scan_outcome || '').trim().toLowerCase();
    const lastErrorText = scanOutcome === 'running'
      ? ''
      : String(normalizedStatus.last_error || '').trim();
    if (lastErrorText) {
      if (state.ui.lastStatusErrorToastIdentity !== lastErrorText) {
        state.ui.lastStatusErrorToastIdentity = lastErrorText;
      showToast(`Last scan error: ${lastErrorText}`, 'error', 4800);
      }
    } else {
      state.ui.lastStatusErrorToastIdentity = '';
      state.ui.lastStatusErrorHistoryIdentity = '';
    }

    const scanFinalizing = Boolean(normalizedStatus.scan_in_progress)
      && String(normalizedStatus.scan_phase || '').trim().toLowerCase() === 'finalizing';
    const busyNow = normalizedStatus.scan_in_progress || normalizedStatus.relations_in_progress;
    // A reading scan publishes finished albums as it goes; show them while it
    // runs, at most every few seconds, rather than only once it completes.
    const liveScanRefreshDue = Boolean(normalizedStatus.scan_in_progress)
      && !scanFinalizing
      && !normalizedStatus.relations_in_progress
      && Date.now() - Number(state.ui.lastLiveScanRefreshAt || 0) >= LIVE_SCAN_REFRESH_INTERVAL_MS;
    const inventoryRefreshAllowed = !busyNow || liveScanRefreshDue;
    const coverBusyNow = Boolean(normalizedStatus.covers_in_progress);
    const wasPollingBusy = Boolean(state.wasPollingBusy);
    const wasScanFinalizing = Boolean(state.wasScanFinalizing);
    const wasCoverPollingBusy = Boolean(state.wasCoverPollingBusy);
    if (busyNow && state.ui.pendingScanCompletionViewRefreshPromise) {
      clearPendingScanCompletionViewRefresh();
      state.ui.pendingScanCompletionViewRefreshPromise = null;
    }
    if (coverBusyNow && state.ui.pendingCoverCompletionViewRefreshPromise) {
      clearPendingCoverCompletionViewRefresh();
      state.ui.pendingCoverCompletionViewRefreshPromise = null;
    }
    // Keep a terminal transition pending until its owned async effects finish.
    // A newer idle observation can then finish it instead of losing completion.
    if (busyNow) state.wasPollingBusy = true;
    state.wasScanFinalizing = scanFinalizing;
    if (coverBusyNow) state.wasCoverPollingBusy = true;
    if ((!busyNow || scanFinalizing) && !state.ui.scanPageReturnContext) {
      state.ui.forceScanPageVisible = false;
    }
    if (scanFinalizing && !wasScanFinalizing) {
      state.ui.pendingScanCompletionViewRefreshRetryCount = 0;
      state.ui.pendingScanCompletionViewRefreshRetryExhausted = false;
      state.ui.pendingScanCompletionViewRefresh = true;
      state.ui.pendingScanCompletionViewRefreshEligibleRequestId = (
        readActiveScanCompletionPreviewRequestId()
      );
      const scanGeneration = Number(normalizedStatus.scan_generation || 0);
      const settledApplySatisfiesFinalizing = (
        !state.ui.pendingScanCompletionViewRefreshEligibleRequestId
        && settledCanonicalFullViewApplySatisfiesFinalizing(
          scanGeneration,
          statusObservationSequence,
        )
      );
      state.ui.lastSuccessfulCanonicalFullViewApply = null;
      if (settledApplySatisfiesFinalizing) {
        clearPendingScanCompletionViewRefresh();
      } else if (!hasPendingSidebarNavigation()) {
        await dispatchPendingScanCompletionViewRefresh();
        if (!ownsStatus()) return;
      }
    }
    if (wasPollingBusy && !busyNow) {
      const scanWasCancelled = (
        Boolean(state.ui.scanCancellationAcknowledged)
        || String(normalizedStatus.scan_outcome || '').trim().toLowerCase() === 'cancelled'
      );
      if (!state.ui.pendingScanCompletionViewRefreshPromise) {
        clearPendingScanCompletionViewRefresh();
        state.ui.pendingScanCompletionViewRefresh = true;
      }
      if (!hasPendingSidebarNavigation()) {
        await dispatchPendingScanCompletionViewRefresh(true);
        if (!ownsStatus()) return;
      }
      state.ui.scanCancellationAcknowledged = false;
      if (!normalizedStatus.last_error && !scanWasCancelled) {
        showToast('Library scan complete.', 'success', 3200);
      }
      state.ui.pendingInventoryMutationViewRefresh = false;
    }
    state.wasPollingBusy = busyNow;
    state.ui.pendingScanCompletionViewRefreshPromise = null;
    // Cover runs that changed nothing (a watcher pass over a folder still downloading)
    // leave the open gallery and album details as they are. A server without the
    // revision counts every run as a change.
    const coverChangeRevision = normalizedStatus.covers_change_revision;
    const coversChangedSinceIdle = !Number.isSafeInteger(coverChangeRevision)
      || coverChangeRevision !== state.coverChangeRevisionAtIdle;
    const coverRunEnded = wasCoverPollingBusy && !coverBusyNow;
    const liveCoverChanges = typeof liveCoverChangesSeen === 'function'
      ? liveCoverChangesSeen(data.live_events_head) : null;
    if (!coverBusyNow && coverRunNeedsWholeView(liveCoverChanges, coverRunEnded, coversChangedSinceIdle)
      && shouldAutoRefreshViewAfterCoverCompletion()) {
      if (!state.ui.pendingCoverCompletionViewRefreshPromise) {
        clearPendingCoverCompletionViewRefresh();
        state.ui.pendingCoverCompletionViewRefresh = true;
      }
      await dispatchPendingCoverCompletionViewRefresh(true);
      if (!ownsStatus()) return;
    }
    if (coverRunEnded) {
      // Only a cover run that changed something can change a Problematic Files row.
      if (state.utility.loaded && coversChangedSinceIdle) {
        await loadProblematicFiles(true, { preserveSelectedDetail: true, keepUnchangedDetail: true });
        if (!ownsStatus()) return;
      }
      const coverOutcome = String(normalizedStatus.covers_outcome || '').trim().toLowerCase();
      if (!['completed', 'cancelled', 'failed'].includes(coverOutcome)) {
        showToast('Cover search was interrupted.', 'warning', 4800);
      }
    }
    state.wasCoverPollingBusy = coverBusyNow;
    if (!coverBusyNow) state.coverChangeRevisionAtIdle = coverChangeRevision;
    if (!coverBusyNow && !state.ui.coverRunAwaitsLiveChange) state.liveCoverChangesAtIdle = liveCoverChanges;
    if (!coverBusyNow && coverRunAlbumKeys.size) {
      const albumKeys = [...coverRunAlbumKeys];
      coverRunAlbumKeys = new Set();
      void refreshAlbumsAfterCoverSave(albumKeys);
    }
    state.ui.pendingCoverCompletionViewRefreshPromise = null;
    if (busyNow && liveScanRefreshDue
      && (state.ui.pendingInventoryMutationViewRefresh || state.ui.pendingArtistTreeRefresh)) {
      state.ui.lastLiveScanRefreshAt = Date.now();
    }
    const staleProjectionViewRefreshDueAt = Number(state.ui.staleProjectionViewRefreshDueAt);
    if (staleProjectionViewRefreshDueAt > 0 && Date.now() >= staleProjectionViewRefreshDueAt) {
      state.ui.staleProjectionViewRefreshDueAt = null;
      state.ui.pendingInventoryMutationViewRefresh = true;
    }
    if (
      state.ui.pendingInventoryMutationViewRefresh
      && inventoryRefreshAllowed
      // A cover search alone holds nothing back: a reload left pending would refuse the covers the search names.
      && !(coverBusyNow && busyNow)
      && !state.busy
      // The reload would cancel a gallery page in flight: a later poll runs it.
      && !isRootGalleryPageRequestLoading()
      && !hasPendingSidebarNavigation()
    ) {
      state.ui.pendingInventoryMutationViewRefresh = false;
      const appliedRevisionBeforeRefresh = state.ui.appliedViewInventoryMutationRevision;
      try {
        const refreshApplied = await refreshCurrentViewAfterBackgroundCompletion({
          preserveScroll: true,
          restartIfSameUrl: true,
        });
        if (!ownsStatus()) return;
        if (!refreshApplied) {
          state.ui.pendingInventoryMutationViewRefresh = true;
        } else if (typeof invalidateAllHydratedTrackModalAlbumDetails === 'function') {
          invalidateAllHydratedTrackModalAlbumDetails(Number(state.status?.inventory_mutation_revision || 0));
          // A live change that moved no inventory revision (a cover, a rating) still has to
          // reach the open album; a newer revision already refreshed it while applying.
          const refreshOpenAlbum = state.ui.pendingLiveChangeModalRefresh
            && state.ui.appliedViewInventoryMutationRevision === appliedRevisionBeforeRefresh;
          state.ui.pendingLiveChangeModalRefresh = false;
          if (refreshOpenAlbum) {
            // The refreshed view stands even if the open album cannot be reloaded.
            await refreshOpenTrackModalAfterInventoryMutation().catch((modalRefreshError) => {
              console.error('[AlbumHaven][LiveEvents] Failed to refresh the open album.', modalRefreshError);
            });
            if (!ownsStatus()) return;
          }
        }
      } catch (inventoryRefreshError) {
        if (!ownsStatus()) return;
        state.ui.pendingInventoryMutationViewRefresh = true;
        console.error(
          '[AlbumHaven][Watcher] Failed to refresh the gallery after an inventory change.',
          inventoryRefreshError,
        );
      }
    }
    if (!rootGalleryContinuationHeldForStartup) {
      void loadDeferredRootArtistTree().catch((error) => {
        console.error('[AlbumHaven][Gallery] Failed to load the artist tree.', error);
      });
    }
    if (state.ui.pendingArtistTreeRefresh && inventoryRefreshAllowed && !state.busy && !hasPendingSidebarNavigation()) {
      try {
        await refreshArtistTreeAfterInventoryMutation(currentInventoryRevision);
        if (!ownsStatus()) return;
      } catch (treeRefreshError) {
        if (!ownsStatus()) return;
        console.error(
          '[AlbumHaven][Watcher] Failed to refresh the artist tree after an inventory change.',
          treeRefreshError,
        );
      }
    }
    nextPollDelay = currentStatusPollDelay();
  } catch (error) {
    if (ownsStatus()) {
      nextPollDelay = 3000;
      state.status = { ...state.status, status_connection_lost: true };
      if (typeof invalidateStatusIndicatorPresentation === 'function') {
        invalidateStatusIndicatorPresentation();
      }
      if (typeof renderLibraryLoader === 'function') {
        renderLibraryLoader(state.status);
      }
    }
  } finally {
    // A newer poll owns its continuation. Discarded work must not stop polling
    // or postpone an earlier action read that is already scheduled.
    if (sequence === statusPollSequence && (ownsStatus() || !statusPollTimer)) {
      scheduleStatusPoll(nextPollDelay ?? currentStatusPollDelay());
    }
  }
}
