function ensureAlbumCardContextMenu() {
  let menu = document.getElementById('album-card-context-menu');
  if (menu) return menu;
  menu = document.createElement('div');
  menu.id = 'album-card-context-menu';
  menu.className = 'album-card-context-menu';
  menu.hidden = true;
  menu.innerHTML = '';
  document.body.appendChild(menu);
  return menu;
}

const POINTER_MENU_EDGE_MARGIN_PX = 8;

// A menu opened at the pointer shows whole inside the area above the persistent player: near the
// bottom (or right) edge it opens above (or left of) the pointer instead, and is clamped on screen.
// Call it once the menu is shown with its final items, so its own size is measured.
function placePointerMenu(menu, x, y) {
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
  const rect = menu.getBoundingClientRect?.();
  if (!rect || typeof window === 'undefined') return;
  const playerTop = document.querySelector?.('[data-shell-slot="bottom_player"]')?.getBoundingClientRect?.().top;
  const viewportBottom = Number(window.innerHeight) || rect.bottom;
  const bottomLimit = Math.min(viewportBottom, Number.isFinite(playerTop) && playerTop > 0 ? playerTop : viewportBottom)
    - POINTER_MENU_EDGE_MARGIN_PX;
  const rightLimit = (Number(window.innerWidth) || rect.right) - POINTER_MENU_EDGE_MARGIN_PX;
  const clamp = (value, max) => Math.max(POINTER_MENU_EDGE_MARGIN_PX, Math.min(value, max));
  const left = x + rect.width > rightLimit ? x - rect.width : x;
  const top = y + rect.height > bottomLimit ? y - rect.height : y;
  menu.style.left = `${clamp(left, rightLimit - rect.width)}px`;
  menu.style.top = `${clamp(top, bottomLimit - rect.height)}px`;
}

// A scroll event arrives in the frame after its scroll: a card scrolled into view and right-clicked at once
// reports that scroll only once its menu is open. The menu remembers where the page and every scroller under
// the pointer stood when it opened, and a scroll closes it only when one of them has really moved since.
function recordPointerMenuScrollOrigin(menu, x, y) {
  const origin = new Map();
  const record = (element) => { if (element) origin.set(element, [element.scrollTop, element.scrollLeft]); };
  for (let element = document.elementFromPoint?.(x, y); element; element = element.parentElement) record(element);
  record(document.scrollingElement);
  menu.scrollOrigin = origin;
}

function pointerMenuScrolledSinceOpen(menu, event) {
  const target = event?.target === document ? document.scrollingElement : event?.target;
  const origin = menu?.scrollOrigin?.get(target);
  return !origin || origin[0] !== target.scrollTop || origin[1] !== target.scrollLeft;
}

function hideAlbumCardContextMenuOnScroll(event) {
  const menu = document.getElementById('album-card-context-menu');
  if (menu && !menu.hidden && !pointerMenuScrolledSinceOpen(menu, event)) return;
  hideAlbumCardContextMenu();
}

function hideAlbumCardContextMenu() {
  const menu = document.getElementById('album-card-context-menu');
  if (!menu) return;
  menu.hidden = true;
  menu.dataset.albumKey = '';
  menu.dataset.menuKind = '';
  menu.albumContext = null;
  menu.scrollOrigin = null;
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(menu);
}

function showAlbumCardContextMenu(x, y, album) {
  if (isMobileClient() || usesMobilePageLayout()) { hideAlbumCardContextMenu(); return; }
  const menu = ensureAlbumCardContextMenu();
  menu.dataset.albumKey = getAlbumIdentity(album);
  menu.dataset.menuKind = 'album';
  menu.albumContext = album || null;
  const albumKey = String(album?.key || '');
  const manualVersionLinks = state.view?.manual_version_links && typeof state.view.manual_version_links === 'object'
    ? state.view.manual_version_links
    : {};
  const isMarkedVersion = Boolean(albumKey && manualVersionLinks[albumKey]);
  const moveActions = getAvailableAlbumMoveActions(album);
  const canEditTags = canEditAlbumTags(album);
  // Versions grouped under this card (or the card itself, when it is a version) can be separated.
  const releases = albumKey && typeof getAlbumReleaseSet === 'function' ? getAlbumReleaseSet(album).releases : [];
  const versions = releases.slice(1).filter((release) => release?.key);
  const ownVersion = versions.find((release) => String(release.key) === albumKey);
  const separableReleases = isMarkedVersion ? [] : (ownVersion ? [ownVersion] : versions);
  const separateItems = separableReleases.map((release) => {
    const label = separableReleases.length === 1
      ? 'Separate release'
      : `Separate release: ${release.tabLabel || release.name || 'Version'}`;
    return `<button type="button" class="album-card-context-menu-item" data-album-card-action="separate-release" data-separate-release-key="${escapeHtml(release.key)}">${escapeHtml(label)}</button>`;
  });
  menu.innerHTML = [
    '<button type="button" class="album-card-context-menu-item" data-album-card-action="open-explorer">Open in File Explorer</button>',
    `<button type="button" class="album-card-context-menu-item" data-album-card-action="edit-tags"${canEditTags ? '' : ' disabled aria-disabled="true"'}>Edit Tags</button>`,
    ...moveActions.map((item) => (
      `<button type="button" class="album-card-context-menu-item" data-album-card-action="${escapeHtml(item.action)}">${escapeHtml(getAlbumMoveActionLabel(item))}</button>`
    )),
    // INT-007 (owner): an existing link is undone in the same dialog, by deselecting its album.
    getVersionPickerCandidates(album).length || getLinkedVersionKeys(albumKey).size
      ? '<button type="button" class="album-card-context-menu-item" data-album-card-action="mark-version">Mark as a version</button>'
      : '',
    ...separateItems,
  ].join('');
  recordPointerMenuScrollOrigin(menu, x, y);
  menu.hidden = false;
  placePointerMenu(menu, x, y);
  if (typeof activateTriggerSurface === 'function') {
    activateTriggerSurface(menu, hideAlbumCardContextMenu);
  }
}

// allowed_actions is projected per request, so albums rebuilt in the browser after a tag
// edit lack it; fall back to the session capability. Missing albums never allow edits.
function canEditAlbumTags(album) {
  if (!album || album.inventory_status === 'missing') return false;
  const allowedActions = album.allowed_actions;
  if (allowedActions && typeof allowedActions === 'object'
      && Object.prototype.hasOwnProperty.call(allowedActions, 'library.files.edit_tags')) {
    return Boolean(allowedActions['library.files.edit_tags']);
  }
  const capabilities = typeof window === 'undefined' ? null : window.AlbumHavenCapabilities;
  return Boolean(capabilities?.allows?.('library.files.edit_tags'));
}

function ensureArtistTreeContextMenu() {
  let menu = document.getElementById('artist-tree-context-menu');
  if (menu) return menu;
  menu = document.createElement('div');
  menu.id = 'artist-tree-context-menu';
  menu.className = 'album-card-context-menu';
  menu.hidden = true;
  menu.innerHTML = '<button type="button" class="album-card-context-menu-item" data-artist-tree-action="scroll-to-artist">Scroll to this artist</button>';
  document.body.appendChild(menu);
  return menu;
}

function hideArtistTreeContextMenu() {
  const menu = document.getElementById('artist-tree-context-menu');
  if (!menu) return;
  menu.hidden = true;
  menu.dataset.artist = '';
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(menu);
}

function showArtistTreeContextMenu(x, y, artist) {
  const menu = ensureArtistTreeContextMenu();
  menu.dataset.artist = String(artist || '');
  menu.hidden = false;
  placePointerMenu(menu, x, y);
  if (!state.ui?.artistsDrawerOpen && typeof activateTriggerSurface === 'function') {
    activateTriggerSurface(menu, hideArtistTreeContextMenu);
  }
}

// Version identity ignores case, accents, punctuation and bracketed edition notes:
// "Helloween", "Helloween (Remastered 2006)" and "HELLOWEEN [Deluxe]" are one title.
function normalizeVersionTitle(value) {
  return String(value || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLocaleLowerCase()
    .replace(/[([][^)\]]*[)\]]/g, ' ').replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
}

// A gallery album lists its credited artists, or none (an empty list): then its album artist names it.
function versionPickerArtists(album) {
  const artists = Array.isArray(album?.artists) && album.artists.length ? album.artists : [album?.album_artist];
  return artists.map((value) => String(value || '').trim()).filter(Boolean);
}

function getVersionPickerCandidates(sourceAlbum) {
  const sourceKey = String(sourceAlbum?.key || '');
  const sourceTitle = normalizeVersionTitle(sourceAlbum?.name);
  const sourceArtists = new Set(versionPickerArtists(sourceAlbum));
  const seen = new Set();
  if (!sourceTitle) return [];
  return flattenVisibleAlbums()
    .filter((item) => (
      String(item?.key || '') !== sourceKey
      && normalizeVersionTitle(item?.name) === sourceTitle
      && versionPickerArtists(item).some((artist) => sourceArtists.has(artist))
    ))
    .filter((item) => {
      const key = String(item?.key || '');
      if (!key || seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .sort(compareAlbumVariants);
}

// Albums already linked as versions of this album (either direction of the {version: album} map).
function getLinkedVersionKeys(albumKey) {
  const view = typeof state === 'undefined' ? null : state.view;
  const links = view?.manual_version_links && typeof view.manual_version_links === 'object'
    ? view.manual_version_links : {};
  const key = String(albumKey || '');
  const linked = new Set();
  if (!key) return linked;
  if (links[key]) linked.add(String(links[key]));
  Object.entries(links).forEach(([version, target]) => { if (String(target) === key) linked.add(String(version)); });
  return linked;
}

function buildVersionPickerListHtml(candidates, linkedKeys = new Set()) {
  if (!candidates.length) return '<div class="version-picker-empty">No other album of this name shares at least half of its tracks.</div>';
  // INT-007 (owner): an album already marked as a version shows as selected. Each album is the shared wide
  // navigation-tree item, the same element the split-release choice uses.
  return candidates.map((item) => {
    const label = String(item.name || 'Album');
    const trackCount = Number(item.track_count || (Array.isArray(item.tracks) ? item.tracks.length : 0));
    return window.NavigationTree.renderItem({
      variant: 'wide',
      action: true,
      key: String(item.key || ''),
      label,
      selected: linkedKeys.has(String(item.key || '')),
      subtitle: [item.album_artist, item.edition].filter(Boolean).join(' · '),
      year: String(item.year || ''),
      artworkHtml: buildUtilityAlbumArtbox(item, { label: `Artwork for ${label}` }),
      count: trackCount ? `${trackCount} ${trackCount === 1 ? 'track' : 'tracks'}` : null,
      attributes: { 'data-version-picker-target': String(item.key || '') },
    });
  }).join('');
}

// Mark As A Version uses the shared app-form dialog: backdrop click, Escape and Cancel close it.
// Owner (11-09, INT-007 / UI-11 / UI-VERSION-ROWS): the albums this album already groups with, linked or automatic,
// start selected, and any number can be selected. The list and selection come from the album's own details:
// the gallery loads version rules lazily and folds versions into one card, so neither is a reliable source.
async function loadVersionPickerState(album) {
  const details = await fetchTrackModalAlbumDetails(album.key, { albumId: album.album_id }).catch(() => null);
  const albumKey = String(album.key || '');
  const rules = details?.release_candidate_rules || {};
  const links = { ...(rules.manual_version_links || {}), ...(state.view?.manual_version_links || {}) };
  const releaseCandidates = Array.isArray(details?.release_candidates) ? details.release_candidates : null;
  const releases = getAlbumReleaseSet({ ...album, ...(releaseCandidates ? { release_candidates: releaseCandidates } : {}),
    release_candidate_rules: { ...rules, manual_version_links: links } }).releases;
  const current = new Set([
    ...releases.map((item) => String(item?.key || '')),
    ...getManualVersionFamilyKeys(albumKey, links),
  ].filter((key) => key && key !== albumKey));
  // The server marks whether a same-name album shares at least half of this album's tracks; without details,
  // the gallery's same-name albums are offered.
  const galleryOffered = releaseCandidates ? null : new Set(getVersionPickerCandidates(album).map((item) => String(item.key)));
  // Release candidates are headers only (no cover); the gallery's copy of the same album supplies its artwork.
  const visible = flattenVisibleAlbums();
  const galleryAlbum = (key) => state.gallery?.albumIndex?.get?.(key) || visible.find((item) => String(item?.key || '') === key);
  const byKey = new Map();
  [...(releaseCandidates || []), ...releases, ...visible].forEach((item) => {
    const key = String(item?.key || '');
    if (!key || key === albumKey || byKey.has(key)) return;
    const offered = releaseCandidates ? item.shares_tracks === true : galleryOffered.has(key);
    if (offered || current.has(key)) byKey.set(key, { ...(galleryAlbum(key) || {}), ...item });
  });
  return { candidates: [...byKey.values()].sort(compareAlbumVariants), current, links };
}

// Save closes at once (UI-11): the version links are library data, not tag writes, so they apply in the background
// and the gallery follows without a Loading page.
function applyVersionPickerChanges(album, { current, links }, selected) {
  const albumKey = String(album.key || '');
  const added = [...selected].filter((key) => !current.has(key));
  const removed = [...current].filter((key) => !selected.has(key));
  const changes = [
    ...added.map((key) => () => markAlbumVersion(key, albumKey, { quiet: true })),
    ...removed.map((key) => {
      if (links[key]) return () => unmarkAlbumVersion(key, { quiet: true });
      if (links[albumKey] === key) return () => unmarkAlbumVersion(albumKey, { quiet: true });
      return () => ignoreAlbumVersion(key, { quiet: true });
    }),
  ];
  // One gallery refresh and one toast for the whole Save; a failed change is named in that toast.
  void (async () => {
    const saved = [];
    const failed = [];
    for (const change of changes) {
      try {
        const message = await change();
        if (message) saved.push(message);
      } catch (error) {
        failed.push(error);
      }
    }
    scheduleVersionGalleryRefresh();
    if (failed.length) {
      const reason = failed[0]?.message || 'A version change failed.';
      showToast(changes.length === 1 ? reason : `${failed.length} of ${changes.length} version changes failed: ${reason}`, 'error', 3200);
    } else if (saved.length) {
      showToast(saved.length === 1 ? saved[0] : `${saved.length} version changes saved.`, 'success', 2600);
    }
  })();
  return true;
}

function openVersionPickerModal(album) {
  if (!album) return Promise.resolve(null);
  const selected = new Set();
  let pickerState = null;
  let onPick = null;
  const sameSelection = () => selected.size === pickerState.current.size
    && [...selected].every((key) => pickerState.current.has(key));
  return showAppFormDialog({
    title: 'Mark As A Version',
    description: `Select the albums that are versions of ${String(album.name || 'this album')}.`,
    submitLabel: 'Save',
    submitEnabled: false,
    contentHtml: '<nav class="navigation-tree navigation-tree--choice" data-version-picker-list aria-label="Album versions" aria-busy="true"><div class="version-picker-empty">Finding versions…</div></nav>',
    onMount(content, controls) {
      void loadVersionPickerState(album).then((loaded) => {
        const list = content.querySelector?.('[data-version-picker-list]');
        if (!list) return;
        pickerState = loaded;
        loaded.current.forEach((key) => selected.add(key));
        list.removeAttribute('aria-busy');
        list.innerHTML = buildVersionPickerListHtml(loaded.candidates, loaded.current);
      });
      onPick = (event) => {
        const option = event.target.closest?.('[data-version-picker-target]');
        if (!option || !pickerState) return;
        const key = option.getAttribute('data-version-picker-target') || '';
        if (selected.has(key)) selected.delete(key); else selected.add(key);
        window.NavigationTree.setItemSelected(option, selected.has(key));
        controls.setSubmitEnabled(!sameSelection());
      };
      content.addEventListener('click', onPick);
    },
    onClose(content) { if (onPick) content.removeEventListener('click', onPick); },
    onSubmit: () => applyVersionPickerChanges(album, pickerState, selected),
  });
}

function getVisibleNonAlbumTracks(options = {}) {
  const view = state.view;
  // Library-wide Loose Tracks never narrow to the open artist: they are the
  // whole library's loose tracks for the active sources (and search, when the
  // search matched loose tracks). The hydrated scope key already encodes both.
  if (options.libraryWide) {
    return (hasHydratedLibraryNonAlbumTracks() || hasPartialLibraryNonAlbumTracks())
      && Array.isArray(view.library_non_album_tracks)
      ? view.library_non_album_tracks
      : [];
  }
  const mainState = state.gallery?.mainState;
  if (mainState) {
    const pendingSources = state.gallery?.pendingSourceHydrationCategories;
    const activeSources = Array.isArray(pendingSources)
      ? pendingSources
      : activeGallerySourceCategories(mainState);
    const payloadSources = view.non_album_library_categories
      || view.loaded_library_categories || view.visible_library_categories
      || ['main_library', 'new_arrivals', 'hoard'];
    if (!activeSources.length || !gallerySourceScopesEqual(activeSources, payloadSources)) return [];
  }
  const tracks = Array.isArray(view.non_album_tracks) ? view.non_album_tracks : [];
  const selectedArtist = String(view.selected_artist || '').trim();
  if (!selectedArtist) return tracks;
  const artistKey = (value) => String(value || '').trim().toLocaleLowerCase();
  const artists = new Set([
    selectedArtist,
    ...(selectedArtist && Array.isArray(view.related_artists) ? view.related_artists : []),
    ...(Array.isArray(view.artist_groups) ? view.artist_groups : [])
      .flatMap((group) => [group.artist, group.artist_display]),
  ].map(artistKey).filter(Boolean));
  // Family filters carry the server's canonical/alias identities. Expand only
  // the currently displayed family, since a retained root response can still
  // contain filters for unrelated artists during navigation.
  for (const filter of Array.isArray(view.artist_family_filters) ? view.artist_family_filters : []) {
    const names = [filter?.display_name,
      ...(Array.isArray(filter?.variation_names) ? filter.variation_names : [])]
      .map(artistKey).filter(Boolean);
    if (names.some((name) => artists.has(name))) names.forEach((name) => artists.add(name));
  }
  // Folder matching uses the search punctuation/word rules rather than exact
  // artist identity (for example, "Family_Alias" and "Family Alias").
  const folderKey = (value) => artistKey(value)
    .replace(/ß/g, 'ss').replace(/ς/g, 'σ')
    .replace(/['’]/g, '').replace(/[^\p{L}\p{N}]+/gu, ' ').trim()
    .split(/\s+/).map((word) => word.length > 3 && word.endsWith('s') ? word.slice(0, -1) : word)
    .join(' ');
  const artistFolders = new Set([...artists].map(folderKey).filter(Boolean));
  return tracks.filter((track) => (
    artists.has(artistKey(track.album_artist || track.artist))
    || String(track.display_path || track.path || '').split(/[\\/]/).slice(0, -1)
      .some((part) => artistFolders.has(folderKey(part)))
  ));
}

function getNonAlbumMenuLabel() {
  return state.view.selected_artist ? 'Non-album tracks' : 'Loose tracks';
}

// The library-wide request is the current browse scope without the open
// artist or family selection, so every artist page shares one library result.
// A search keeps its own view request: its loose tracks are query-scoped.
// A search's library-wide Loose Tracks depend only on these: never on the
// artist the search auto-selects, so the request can start with the search.
const LIBRARY_NON_ALBUM_SEARCH_PARAMS = new Set(['surface', 'q', 'gallery_scope', 'category']);

function buildLibraryNonAlbumSearchUrl(sourceUrl) {
  const source = new URL(sourceUrl, 'http://localhost');
  const url = new URL(source.pathname, 'http://localhost');
  for (const [key, value] of source.searchParams.entries()) {
    if (LIBRARY_NON_ALBUM_SEARCH_PARAMS.has(key)) url.searchParams.append(key, value);
  }
  url.searchParams.set('omit_sidebar', '1');
  url.searchParams.set('include_non_album', '1');
  url.searchParams.set('include_library_wide_non_album', '1');
  return url;
}

let libraryNonAlbumSearchPrefetch = null;

// Started with the search's own view request so the Loose Tracks indicator is
// not a second round trip after the gallery (it was ~0.5 s on the synthetic
// library, 1-2 s on the owner's).
function prefetchLibraryNonAlbumSearch(searchRequestUrl) {
  const source = new URL(searchRequestUrl, 'http://localhost');
  if (!String(source.searchParams.get('q') || '').trim() || source.pathname !== '/view-data') return;
  const url = buildLibraryNonAlbumSearchUrl(source);
  const key = getDeferredNonAlbumScopeKey(url);
  if (libraryNonAlbumSearchPrefetch?.key === key) return;
  const promise = fetchNonAlbumPayload(url);
  promise.catch(() => {});
  libraryNonAlbumSearchPrefetch = { key, promise };
}

function fetchLibraryNonAlbumPayload(url) {
  const prefetched = libraryNonAlbumSearchPrefetch;
  if (prefetched?.key === getDeferredNonAlbumScopeKey(url)) {
    libraryNonAlbumSearchPrefetch = null;
    return prefetched.promise;
  }
  return fetchNonAlbumPayload(url);
}

function buildLibraryNonAlbumRequestUrl(view = state.view || {}, { withQuery = true } = {}) {
  const searching = withQuery && Boolean(String(view.query || '').trim());
  if (searching) return buildLibraryNonAlbumSearchUrl(buildApiUrl(view, { omitSidebar: true }));
  // Loose Tracks alone: the all-artists view-data response also carried the whole gallery
  // (67 MB, minutes cold, on a full library) for a few hundred tracks.
  const url = new URL('/library/loose-tracks', 'http://localhost');
  (view.visible_library_categories || []).forEach((category) => url.searchParams.append('category', category));
  if (view.gallery_scope) url.searchParams.set('gallery_scope', view.gallery_scope);
  const inventoryRevision = Number(state.status?.inventory_mutation_revision);
  if (Number.isSafeInteger(inventoryRevision)) url.searchParams.set('inventory_revision', String(inventoryRevision));
  return url;
}

function buildArtistNonAlbumRequestUrl(view = state.view || {}, { availability = false } = {}) {
  const url = new URL('/library/loose-tracks', 'http://localhost');
  url.searchParams.set('artist', String(view.selected_artist || '').trim());
  (view.visible_library_categories || []).forEach((category) => url.searchParams.append('category', category));
  if (view.gallery_scope) url.searchParams.set('gallery_scope', view.gallery_scope);
  const inventoryRevision = Number(state.status?.inventory_mutation_revision);
  if (Number.isSafeInteger(inventoryRevision)) url.searchParams.set('inventory_revision', String(inventoryRevision));
  if (availability) url.searchParams.set('availability', '1');
  return url;
}

function getLibraryNonAlbumScopeKey(view = state.view || {}) {
  return getDeferredNonAlbumScopeKey(buildLibraryNonAlbumRequestUrl(view));
}

function hasHydratedLibraryNonAlbumTracks() {
  const view = state.view || {};
  return Boolean(view.library_non_album_tracks_hydrated_scope)
    && view.library_non_album_tracks_hydrated_scope === getLibraryNonAlbumScopeKey(view);
}

// A search whose library-wide loose tracks are not known yet: a loose-only match may still open Loose Tracks, so
// the gallery must not say "Nothing found" meanwhile (owner, SEARCH-DURING-SCAN 11-29).
function isLibraryLooseTracksSearchPending(view = state.view || {}) {
  if (!String(view.query || '').trim()) return false;
  const scopeKey = getLibraryNonAlbumScopeKey(view);
  return view.library_non_album_tracks_hydrated_scope !== scopeKey
    && view.library_non_album_search_probe_scope !== scopeKey
    // A wait for a store still being prepared that ran out settles the search as well.
    && !libraryNonAlbumWaitExhausted();
}

// The gallery's loader shows "Searching" while a search's loose tracks are unknown; each answer that settles them
// redraws it, or it would spin on under (and after closing) the Loose Tracks page a loose-only match opened.
function renderLooseTracksSearchSettled() {
  if (typeof renderLibraryLoader === 'function') renderLibraryLoader(state.status);
}

// While the server still builds Loose Tracks, the rows it stored so far are shown (owner, 2026-11-22).
function hasPartialLibraryNonAlbumTracks() {
  const view = state.view || {};
  return Boolean(view.library_non_album_tracks_partial_scope)
    && view.library_non_album_tracks_partial_scope === getLibraryNonAlbumScopeKey(view);
}

// The note under a partial list (owner-approved wording A, 2026-11-22).
function buildLooseTracksPartialNoteHtml() {
  return '<div class="utility-empty-state compact" data-loose-tracks-partial-note>'
    + 'Still indexing loose tracks, so more may appear.</div>';
}

// A running library scan may add loose tracks too, so the same note shows under any listed Loose Tracks.
function looseTracksScanRunning() {
  return Boolean(state.status?.scan_in_progress);
}

// Each status update keeps the note in step with the scan without re-reading or re-rendering the list.
function syncLooseTracksPartialNote() {
  const table = getNonAlbumModalElements().table;
  if (!table?.querySelector('.album-track-table:not([aria-busy])')) return;
  const note = table.querySelector('[data-loose-tracks-partial-note]');
  const wanted = looseTracksScanRunning()
    || (state.ui?.nonAlbumLibraryWide === true && hasPartialLibraryNonAlbumTracks());
  if (wanted && !note) table.insertAdjacentHTML('beforeend', buildLooseTracksPartialNoteHtml());
  else if (!wanted) note?.remove();
}

// While the one-time Loose Tracks build runs, the page says how far it has come (owner, 2026-11-25). The percent
// arrives with each status poll; no request of its own asks for it.
function looseTracksPreparationPercent() {
  const percent = Number(state.status?.loose_tracks_preparation?.percent);
  return Number.isFinite(percent) ? Math.max(0, Math.min(100, Math.floor(percent))) : null;
}

function buildLooseTracksPreparationNoteHtml() {
  const percent = looseTracksPreparationPercent();
  return percent === null ? '' : '<div class="utility-empty-state compact" data-loose-tracks-preparation-note>'
    + `Preparing Loose Tracks… ${percent}%</div>`;
}

// Each status update moves the note; when the build is done the note goes and an unfinished page asks once.
function syncLooseTracksPreparationNote() {
  const { overlay, table } = getNonAlbumModalElements();
  if (!overlay || overlay.hidden || !table) return;
  const note = table.querySelector('[data-loose-tracks-preparation-note]');
  const html = buildLooseTracksPreparationNoteHtml();
  if (html && note) note.outerHTML = html;
  else if (html) table.insertAdjacentHTML('afterbegin', html);
  else if (note) {
    note.remove();
    const libraryWide = state.ui?.nonAlbumLibraryWide === true;
    const unfinished = libraryWide ? !hasHydratedLibraryNonAlbumTracks() : Boolean(state.view?.non_album_tracks_deferred);
    if (!unfinished) return;
    settleDeferredNonAlbumRetry(libraryWide ? 'library' : 'artist');
    openNonAlbumModal({ libraryWide, syncNavigation: false });
  }
}

// A watched change (owner LIB-011: a loose track deleted on disk) moves the inventory revision, so the open
// library-wide page no longer holds its current scope: it asks once for it and repaints, with no reload.
function syncOpenLooseTracksToInventory() {
  const { overlay } = getNonAlbumModalElements();
  if (!overlay || overlay.hidden || state.ui?.nonAlbumLibraryWide !== true) return;
  if (looseTracksPreparationPercent() !== null || libraryNonAlbumHydrationRequest || deferredNonAlbumRetries.has('library')) return;
  const view = state.view || {};
  if (!view.library_non_album_tracks_hydrated_scope || hasHydratedLibraryNonAlbumTracks()) return;
  hydrateLibraryNonAlbumTracks({ resolveLibrary: true })
    .catch((error) => console.warn('[AlbumHaven][Loose Tracks] Failed to refresh after a library change.', error));
}

// The bounded wait ran out with no stored row (owner-approved wording, 2026-11-22).
const LOOSE_TRACKS_STILL_PREPARING = 'Loose tracks are still being prepared. Open Loose Tracks again in a moment.';

function libraryNonAlbumWaitExhausted() {
  const retry = deferredNonAlbumRetries.get('library');
  return Boolean(retry?.exhausted) && retry.scopeKey === getLibraryNonAlbumScopeKey(state.view || {});
}

// Owner-approved (2026-11-30): a save that moves a track into Loose Tracks can make it problematic (a cleared
// Album, say), which the row built from the edit cannot know. Each edited loose row reads its current Problematic
// Files flag per track path, and an open Loose Tracks page shows its "!" slot without a reload.
async function refreshLooseTrackProblemFlags(paths) {
  const view = state.view || {};
  const rowsFor = (path) => [view.non_album_tracks, view.library_non_album_tracks]
    .flatMap((rows) => (Array.isArray(rows) ? rows : []))
    .filter((row) => String(row?.path || '') === path);
  const loosePaths = Array.from(new Set((paths || []).map((path) => String(path || '')).filter(Boolean)))
    .filter((path) => rowsFor(path).length);
  if (!loosePaths.length) return false;
  // The Loose Tracks read gives each row the flag the server reads per track from the Problematic Files index.
  const url = String(view.selected_artist || '').trim()
    ? buildArtistNonAlbumRequestUrl(view)
    : buildLibraryNonAlbumRequestUrl(view, { withQuery: false });
  const payload = await fetchNonAlbumPayload(url);
  const fresh = new Map(
    [...(payload?.non_album_tracks || []), ...(payload?.library_non_album_tracks || [])]
      .map((track) => [String(track?.path || ''), track]),
  );
  let changed = false;
  loosePaths.forEach((path) => {
    const answered = fresh.get(path);
    // A row the answer does not list keeps the flag the server last sent.
    if (!answered) return;
    const problematic = Boolean(answered.is_problematic);
    rowsFor(path).forEach((row) => {
      const before = Boolean(row.is_problematic);
      // Recorded even when unchanged: the row now holds the server's flag (see readMissingLooseTrackProblemFlags).
      row.is_problematic = problematic;
      row.problem_reasons = problematic && Array.isArray(answered.problem_reasons) ? answered.problem_reasons : [];
      if (before !== problematic) changed = true;
    });
  });
  const overlay = getNonAlbumModalElements().overlay;
  if (changed && overlay && !overlay.hidden) {
    openNonAlbumModal({ libraryWide: Boolean(state.ui?.nonAlbumLibraryWide), syncNavigation: false });
  }
  return changed;
}

// Only the Loose Tracks read names a row's Problematic Files flag; a gallery payload's loose rows carry none
// (FTC-NON-ALBUM-013: the gallery refresh after a rescan replaced the flagged rows, so the "!" was lost). An
// opened page whose rows never received the flag reads it once for those rows and repaints.
function readMissingLooseTrackProblemFlags(tracks) {
  const paths = (tracks || [])
    .filter((track) => track && !Object.prototype.hasOwnProperty.call(track, 'is_problematic'))
    .map((track) => String(track.path || ''))
    .filter(Boolean);
  if (!paths.length) return false;
  void refreshLooseTrackProblemFlags(paths).catch((error) => {
    console.warn('[AlbumHaven][Loose Tracks] Failed to read the Problematic Files flags.', error);
  });
  return true;
}

// A save queues the Problematic Files index pass for its albums, so the read right after it can still see the
// old index; the edited loose rows are read again once a status poll reports the index idle.
const looseProblemFlagsAwaitingIndex = new Set();

function refreshLooseTrackProblemFlagsAfterSave(paths) {
  (paths || []).forEach((path) => { if (String(path || '')) looseProblemFlagsAwaitingIndex.add(String(path)); });
  return refreshLooseTrackProblemFlags(paths);
}

function refreshLooseTrackProblemFlagsOnIndexIdle(status) {
  if (!looseProblemFlagsAwaitingIndex.size || status?.problematic_index_in_progress === true) return false;
  const paths = Array.from(looseProblemFlagsAwaitingIndex);
  looseProblemFlagsAwaitingIndex.clear();
  void refreshLooseTrackProblemFlags(paths).catch(() => {});
  return true;
}

function rerenderOpenLibraryNonAlbumModal() {
  const overlay = getNonAlbumModalElements().overlay;
  if (overlay && !overlay.hidden && state.ui?.nonAlbumLibraryWide) {
    openNonAlbumModal({ libraryWide: true, syncNavigation: false });
  }
}

// Owner (11-29): a search whose only matches are loose tracks opens Loose Tracks by itself, at the matching rows,
// which carry the album tables' search-match highlight. Once per search; a search with albums opens nothing.
// A search that showed albums stays that search: when a save then leaves it only loose tracks, nothing opens.
let looseOnlySearchOpenedScope = '';
let looseOnlySearchWithAlbums = '';
function openLooseTracksForLooseOnlySearch(scopeKey, matched = true) {
  const view = state.view || {};
  const query = String(view.query || '').trim();
  if (!query) return;
  const search = `${Number(state.ui?.gallerySearchGeneration || 0)}:${query}`;
  if (Number(view.album_count) > 0 || (view.artist_groups || []).some((group) => group?.albums?.length)) {
    looseOnlySearchWithAlbums = search;
    return;
  }
  if (!matched || looseOnlySearchWithAlbums === search || looseOnlySearchOpenedScope === scopeKey) return;
  looseOnlySearchOpenedScope = scopeKey;
  openNonAlbumModal({ libraryWide: true });
  // Once every row is in the page (a long list adds its rows over several frames), in the frame after.
  return whenNonAlbumRowsRendered().then(() => scheduleBrowserAnimationFrame(() => {
    const match = getNonAlbumModalElements().table?.querySelector('[data-track-search-match="true"]');
    const section = match?.closest('.album-track-table__disc');
    if (section) revealAlbumTrackTableDisc(section);
    else match?.scrollIntoView({ block: 'center' });
  }));
}

function hasNonAlbumSearchMatches(options = {}) {
  const view = state.view || {};
  if (!String(view.query || '').trim()) return false;
  if (options.libraryWide) {
    if (hasHydratedLibraryNonAlbumTracks()) {
      return view.library_non_album_tracks_search_matched === true
        && getVisibleNonAlbumTracks(options).length > 0;
    }
    // Decision A (owner, 2026-11-29): the search answer says whether a loose track matches, so the dot shows
    // with its first results frame; the Loose Tracks read's own answer replaces it once hydrated.
    return view.library_non_album_search_match === true;
  }
  if (view.non_album_tracks_deferred) return false;
  return getVisibleNonAlbumTracks(options).length > 0;
}

let deferredNonAlbumHydrationRequest = null;

function getDeferredNonAlbumScopeKey(url) {
  const entries = Array.from(url.searchParams.entries()).sort(([leftKey, leftValue], [rightKey, rightValue]) => (
    leftKey.localeCompare(rightKey) || leftValue.localeCompare(rightValue)
  ));
  const query = entries
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(value)}`)
    .join('&');
  return `${url.pathname}${query ? `?${query}` : ''}`;
}

let libraryNonAlbumHydrationRequest = null;
let artistNonAlbumAvailabilityRequest = null;

// While the server still prepares loose tracks, ask again after 250 ms, doubling to 2 s, eight times at most.
const DEFERRED_NON_ALBUM_RETRY_DELAYS_MS = [250, 500, 1000, 2000, 2000, 2000, 2000, 2000];
const deferredNonAlbumRetries = new Map();

function clearDeferredNonAlbumRetryTimer(entry) {
  if (entry?.timer && typeof clearBrowserTimeout === 'function') clearBrowserTimeout(entry.timer);
}

// One armed retry per kind ('artist' or 'library'). Only a retry continues the bounded wait; a new scope or
// a new ask (reopening Loose Tracks) starts it again.
function scheduleDeferredNonAlbumRetry(kind, scopeKey, isCurrentScope, retry) {
  const previous = deferredNonAlbumRetries.get(kind);
  clearDeferredNonAlbumRetryTimer(previous);
  const attempt = previous?.scopeKey === scopeKey && previous.retrying ? previous.attempt + 1 : 0;
  const delay = DEFERRED_NON_ALBUM_RETRY_DELAYS_MS[attempt];
  if (delay === undefined) {
    deferredNonAlbumRetries.set(kind, { scopeKey, attempt, timer: 0, exhausted: true });
    if (kind === 'library') {
      rerenderOpenLibraryNonAlbumModal();
      renderLooseTracksSearchSettled();
    }
    return;
  }
  const entry = { scopeKey, attempt, timer: 0, retrying: false };
  entry.timer = scheduleBrowserTimeout(() => {
    entry.timer = 0;
    if (!isCurrentScope()) {
      deferredNonAlbumRetries.delete(kind);
      return undefined;
    }
    entry.retrying = true;
    return retry();
  }, delay);
  deferredNonAlbumRetries.set(kind, entry);
}

function settleDeferredNonAlbumRetry(kind) {
  clearDeferredNonAlbumRetryTimer(deferredNonAlbumRetries.get(kind));
  deferredNonAlbumRetries.delete(kind);
}

// Leaving the view leaves no retry armed.
function cancelDeferredNonAlbumRetries() {
  for (const kind of Array.from(deferredNonAlbumRetries.keys())) settleDeferredNonAlbumRetry(kind);
}

function hasHydratedArtistNonAlbumAvailability(view = state.view || {}) {
  if (!String(view.selected_artist || '').trim() || !view.non_album_track_count_scope) return false;
  const current = buildArtistNonAlbumRequestUrl(view, { availability: true });
  if (view.non_album_track_count_scope === getDeferredNonAlbumScopeKey(current)) return true;
  // The scope names the revision its answer was for; before the page knows the revision, it still answers.
  if (current.searchParams.has('inventory_revision')) return false;
  const answered = new URL(view.non_album_track_count_scope, 'http://localhost');
  answered.searchParams.delete('inventory_revision');
  return getDeferredNonAlbumScopeKey(answered) === getDeferredNonAlbumScopeKey(current);
}

async function fetchNonAlbumPayload(url) {
  const response = await fetch(`${url.pathname}${url.search}`, {
    headers: { Accept: 'application/json' },
  });
  const payload = await response.json();
  if (!response.ok || payload?.ok === false) {
    throw new Error(payload?.error || `Loose tracks request failed: ${response.status}`);
  }
  return payload;
}

function hydrateArtistNonAlbumAvailability() {
  const view = state.view || {};
  const selectedArtist = String(view.selected_artist || '').trim();
  if (!selectedArtist) return Promise.resolve(0);
  const url = buildArtistNonAlbumRequestUrl(view, { availability: true });
  const scopeKey = getDeferredNonAlbumScopeKey(url);
  if (hasHydratedArtistNonAlbumAvailability(view)) {
    return Promise.resolve(Number(view.non_album_track_count) || 0);
  }
  if (artistNonAlbumAvailabilityRequest?.key === scopeKey) {
    return artistNonAlbumAvailabilityRequest.promise;
  }
  const request = { key: scopeKey, promise: null };
  request.promise = fetchNonAlbumPayload(url).then((payload) => {
    const currentScopeKey = getDeferredNonAlbumScopeKey(buildArtistNonAlbumRequestUrl(state.view || {}, { availability: true }));
    // An ask sent before the page knew the inventory revision is answered for the revision the server
    // names: when that is the one now known, the answer is current and is not asked again.
    const answeredUrl = new URL(url.href);
    const answeredRevision = Number(payload?.inventory_mutation_revision);
    if (!url.searchParams.has('inventory_revision') && Number.isSafeInteger(answeredRevision)) {
      answeredUrl.searchParams.set('inventory_revision', String(answeredRevision));
    }
    const answeredScopeKey = getDeferredNonAlbumScopeKey(answeredUrl);
    if (currentScopeKey !== scopeKey && currentScopeKey !== answeredScopeKey) {
      // The scope moved while this answer was on its way (the status poll raised the inventory revision):
      // ask again for the current scope rather than drop the answer with nothing asking again.
      return artistNonAlbumAvailabilityRequest === request
        && String(state.view?.selected_artist || '').trim() === selectedArtist
        ? hydrateArtistNonAlbumAvailability()
        : Number(state.view?.non_album_track_count) || 0;
    }
    state.view.non_album_track_count = Number(payload?.non_album_track_count) || 0;
    if (payload?.non_album_tracks_deferred) {
      delete state.view.non_album_track_count_scope;
      request.deferred = true;
      return state.view.non_album_track_count;
    }
    state.view.non_album_track_count_scope = answeredScopeKey;
    // An artist with no loose tracks has none to load: its (empty) list is complete.
    if (state.view.non_album_track_count === 0) {
      state.view.non_album_tracks = [];
      state.view.non_album_tracks_deferred = false;
    }
    settleDeferredNonAlbumRetry('artist');
    if (String(state.view.query || '').trim()
        && getVisibleNonAlbumTracks().length !== state.view.non_album_track_count) {
      state.view.non_album_tracks_deferred = true;
    }
    if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
    return state.view.non_album_track_count;
  }).finally(() => {
    if (artistNonAlbumAvailabilityRequest !== request) return;
    artistNonAlbumAvailabilityRequest = null;
    if (request.deferred) {
      scheduleDeferredNonAlbumRetry(
        'artist', scopeKey,
        () => getDeferredNonAlbumScopeKey(buildArtistNonAlbumRequestUrl(state.view || {}, { availability: true })) === scopeKey,
        () => hydrateArtistNonAlbumAvailability().catch((error) => {
          console.warn('[AlbumHaven][Loose Tracks] Failed to retry the deferred artist availability.', error);
        }),
      );
    }
  });
  artistNonAlbumAvailabilityRequest = request;
  return request.promise;
}

// The library-wide list arrives a page at a time (0373): the first answer names every section with its count,
// length and where it continues ("" before its first row, null once complete). A search's list is not paged.
function storeLibraryLooseTrackPages(payload) {
  const sections = Array.isArray(payload?.library_non_album_sections) ? payload.library_non_album_sections : null;
  state.view.library_non_album_sections = sections && sections.map((section) => ({ ...section }));
  state.view.library_non_album_track_total = sections ? Number(payload.library_non_album_track_total) || 0 : null;
}

function hydrateLibraryNonAlbumTracks({ resolveLibrary = false } = {}) {
  const view = state.view || {};
  const scopeKey = getLibraryNonAlbumScopeKey(view);
  if (view.library_non_album_tracks_hydrated_scope === scopeKey) {
    return Promise.resolve(view.library_non_album_tracks || []);
  }
  // A search that found no loose tracks only resolves the whole library when
  // Loose Tracks is actually opened; the search indicator never pays for it.
  if (!resolveLibrary && view.library_non_album_search_probe_scope === scopeKey) return Promise.resolve([]);
  const requestKey = `${scopeKey}|${resolveLibrary ? 'library' : 'probe'}`;
  if (libraryNonAlbumHydrationRequest?.key === requestKey) return libraryNonAlbumHydrationRequest.promise;
  const searching = Boolean(String(view.query || '').trim());
  const libraryTracks = (payload) => (Array.isArray(payload?.library_non_album_tracks)
    ? payload.library_non_album_tracks
    : Array.isArray(payload?.non_album_tracks) ? payload.non_album_tracks : []);
  const request = { key: requestKey, promise: null };
  // The scope moved while this answer was on its way (on a reload the inventory revision arrives after the
  // first ask): ask again for the current scope rather than drop the answer with nothing asking again.
  const askCurrentScope = () => (libraryNonAlbumHydrationRequest === request
    ? hydrateLibraryNonAlbumTracks({ resolveLibrary })
    : state.view?.library_non_album_tracks || []);
  request.promise = (async () => {
    // The search answer already said no loose track matches (decision A): asking the read again is the same
    // answer at the price of a second search.
    const probed = view.library_non_album_search_probe_scope === scopeKey
      || (searching && view.library_non_album_search_match === false);
    const payload = probed ? null : await fetchLibraryNonAlbumPayload(buildLibraryNonAlbumRequestUrl(view));
    let listPayload = payload;
    let tracks = libraryTracks(payload);
    const searchMatched = searching && tracks.length > 0;
    if (getLibraryNonAlbumScopeKey(state.view || {}) !== scopeKey) return askCurrentScope();
    if (payload?.non_album_tracks_deferred) {
      request.deferred = true;
      return tracks;
    }
    if (payload?.non_album_tracks_partial) {
      // Shown now; the same bounded back-off keeps asking until more rows or the ready list replace them.
      state.view.library_non_album_tracks = tracks;
      storeLibraryLooseTrackPages(payload);
      state.view.library_non_album_tracks_partial_scope = scopeKey;
      request.deferred = true;
      if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
      rerenderOpenLibraryNonAlbumModal();
      return tracks;
    }
    if (searching && !searchMatched) {
      openLooseTracksForLooseOnlySearch(scopeKey, false);
      state.view.library_non_album_search_probe_scope = scopeKey;
      // The read's answer replaces the search answer's; only a search answer says false.
      state.view.library_non_album_search_match = null;
      // The search is settled: an empty gallery may now say "Nothing found".
      renderLooseTracksSearchSettled();
      if (!resolveLibrary) {
        if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
        return [];
      }
      // A search narrows Loose Tracks only when it found loose tracks.
      listPayload = await fetchNonAlbumPayload(buildLibraryNonAlbumRequestUrl(view, { withQuery: false }));
      tracks = libraryTracks(listPayload);
      if (getLibraryNonAlbumScopeKey(state.view || {}) !== scopeKey) return askCurrentScope();
    }
    state.view.library_non_album_tracks = tracks;
    storeLibraryLooseTrackPages(listPayload);
    state.view.library_non_album_tracks_search_matched = searchMatched;
    state.view.library_non_album_tracks_hydrated_scope = scopeKey;
    delete state.view.library_non_album_tracks_partial_scope;
    settleDeferredNonAlbumRetry('library');
    if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
    rerenderOpenLibraryNonAlbumModal();
    if (searchMatched) openLooseTracksForLooseOnlySearch(scopeKey);
    // After the page opens over it, so a loose-only match never shows a "Nothing found" frame (FTC-LOOSE-OWNER-003).
    if (searching) renderLooseTracksSearchSettled();
    return tracks;
  })().finally(() => {
    if (libraryNonAlbumHydrationRequest !== request) return;
    libraryNonAlbumHydrationRequest = null;
    if (request.deferred) {
      scheduleDeferredNonAlbumRetry(
        'library', scopeKey,
        () => getLibraryNonAlbumScopeKey(state.view || {}) === scopeKey,
        () => hydrateLibraryNonAlbumTracks({ resolveLibrary }).catch((error) => {
          console.warn('[AlbumHaven][Loose Tracks] Failed to retry the deferred library tracks.', error);
        }),
      );
    }
  });
  libraryNonAlbumHydrationRequest = request;
  return request.promise;
}

async function hydrateDeferredNonAlbumTracks(options = {}) {
  if (options.libraryWide === true) {
    return hydrateLibraryNonAlbumTracks({ resolveLibrary: options.resolveLibrary === true });
  }
  const view = state.view || {};
  const requestedArtist = String(view.selected_artist || '');
  const familyOnly = Boolean(String(view.selected_artist || '').trim());
  const requestUrl = familyOnly
    ? buildArtistNonAlbumRequestUrl(view)
    : new URL(buildApiUrl(view, { omitSidebar: true }), 'http://localhost');
  if (!familyOnly) requestUrl.searchParams.set('include_non_album', '1');
  const requestScopeKey = getDeferredNonAlbumScopeKey(requestUrl);
  if (!view.non_album_tracks_deferred) return view.non_album_tracks || [];
  if (deferredNonAlbumHydrationRequest?.key === requestScopeKey) {
    return deferredNonAlbumHydrationRequest.promise;
  }
  const request = { key: requestScopeKey, promise: null };
  request.promise = (async () => {
    const payload = await fetchNonAlbumPayload(requestUrl);
    const currentView = state.view || {};
    const currentFamilyOnly = Boolean(String(currentView.selected_artist || '').trim());
    const currentScopeUrl = currentFamilyOnly
      ? buildArtistNonAlbumRequestUrl(currentView)
      : new URL(buildApiUrl(currentView, { omitSidebar: true }), 'http://localhost');
    if (!currentFamilyOnly) currentScopeUrl.searchParams.set('include_non_album', '1');
    const currentScopeKey = getDeferredNonAlbumScopeKey(currentScopeUrl);
    if (String(currentView.selected_artist || '') !== requestedArtist) {
      return state.view?.non_album_tracks || [];
    }
    if (currentScopeKey !== requestScopeKey) {
      // Same artist, newer scope (the status poll raised the inventory revision): ask again for it.
      return deferredNonAlbumHydrationRequest === request
        ? hydrateDeferredNonAlbumTracks(options)
        : state.view?.non_album_tracks || [];
    }
    state.view.non_album_tracks = Array.isArray(payload.non_album_tracks)
      ? payload.non_album_tracks
      : [];
    state.view.non_album_tracks_deferred = false;
    if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
    return state.view.non_album_tracks;
  })().finally(() => {
    if (deferredNonAlbumHydrationRequest === request) {
      deferredNonAlbumHydrationRequest = null;
    }
  });
  deferredNonAlbumHydrationRequest = request;
  return request.promise;
}

function buildNonAlbumTrackRowsMarkup(items, startingIndex, problematicIndex = buildProblematicAlbumTrackPathIndex()) {
  const playback = getPlayerPlaybackSnapshot();
  return items.map((item, offset) => {
    const rowIndex = startingIndex + offset + 1;
    const duration = formatTrackDuration(item.duration_seconds);
    const trackPath = String(item.path || '');
    const isCurrentTrack = String(state.player.current?.path || '') === trackPath;
    const isActivelyPlaying = isCurrentTrack && !playback.paused && !playback.ended;
    const problematicAlbum = problematicIndex.get(trackPath) || null;
    const displayPath = String(item.display_path || '').trim();
    const metadataTitle = String(item.title || '').trim();
    const filename = String(item.filename || item.file_name || '').trim();
    const title = metadataTitle && metadataTitle.toLocaleLowerCase() !== 'unknown track'
      ? metadataTitle
      : filename || 'Unknown track';
    const metadataArtist = String(item.artist || '').trim();
    const knownArtist = metadataArtist && metadataArtist.toLocaleLowerCase() !== 'unknown artist'
      ? metadataArtist
      : '';
    const yearLabel = String(item.year_label || '').trim();
    return {
      path: trackPath,
      trackId: String(item.track_id || ''),
      fileFormat: String(item.file_format || ''),
      // Loose Tracks rows lead with the title; artist and year share the quieter second line.
      title,
      playbackTitle: title,
      artist: String(item.artist || ''),
      albumArtist: String(item.album_artist || ''),
      album: '',
      coverRef: '',
      durationSeconds: Number(item.duration_seconds) || 0,
      duration,
      originalDuration: duration,
      trackNumber: rowIndex,
      secondaryArtist: [knownArtist, yearLabel && yearLabel !== 'Unknown' ? yearLabel : ''].filter(Boolean).join(' • '),
      displayPath: displayPath || filename,
      isCurrent: isCurrentTrack,
      isPlaying: isActivelyPlaying,
      isProblematic: Boolean(problematicAlbum || item.is_problematic),
      problemReasons: Array.isArray(item.problem_reasons) ? item.problem_reasons : [],
      isSearchMatch: matchesAlbumTrackSearch(
        state.view?.query,
        title,
        knownArtist,
        item.album_artist,
        filename,
      ),
    };
  });
}

function formatLooseTrackCount(count) {
  return `${count} ${count === 1 ? 'track' : 'tracks'}`;
}

function canReadLibraryPaths() {
  return window.AlbumHavenCapabilities?.allows?.('library.paths.read') === true;
}

function buildNonAlbumTrackLoadingMarkup() {
  return buildAlbumTrackTableHtml({
    groups: [{ discLabel: 'Loading', loadingRows: 4 }],
    showPath: canReadLibraryPaths(),
    collapsibleGroups: true,
    ariaLabel: 'Loading loose tracks',
    idPrefix: 'loose-track-loading',
    density: 'default',
  });
}

// Choosing an artist or All artists in the tree leaves the Loose Tracks page, on the desktop page and on a phone
// (where the drawer's Artists mode button only shows the tree). The choice writes its own history entry, so the
// page retires without moving history.
function closeNonAlbumPageOnTreeNavigation(event) {
  if (!event.target?.closest?.('#sidebar-list [data-sidebar-artist], #sidebar-list [data-sidebar-all-artists]')
      || !document.querySelector('#non-album-modal:not([hidden])')) return;
  if (typeof retireMobilePageForNavigation !== 'function' || !retireMobilePageForNavigation('non-album')) closeNonAlbumModal();
}

// Desktop shows Loose Tracks as a page over the gallery in the main surface; mobile uses the mobile page outlet.
function setNonAlbumPagePresentation(overlay, open, navigationActive = open, syncNavigation = true) {
  const main = document.getElementById('shell-main-surface');
  const page = open && main && !(typeof usesMobilePageLayout === 'function' && usesMobilePageLayout())
    && !overlay.classList.contains('is-mobile-page');
  overlay.classList.toggle('non-album-modal--page', Boolean(page));
  if (page && overlay.parentElement !== main) main.appendChild(overlay);
  // Opening from the Album types menu must not leave that menu over the page.
  if (page && typeof closeGalleryMainSurface === 'function' && galleryMainSurfaceController?.current?.()) closeGalleryMainSurface(false);
  if (open) document.addEventListener('click', closeNonAlbumPageOnTreeNavigation, true);
  else document.removeEventListener('click', closeNonAlbumPageOnTreeNavigation, true);
  const dialog = overlay.querySelector('.non-album-modal-dialog');
  if (dialog) {
    if (page) { dialog.setAttribute('role', 'region'); dialog.removeAttribute('aria-modal'); }
    else if (!overlay.classList.contains('is-mobile-page')) { dialog.setAttribute('role', 'dialog'); dialog.setAttribute('aria-modal', 'true'); }
  }
  const libraryWideOpen = Boolean(navigationActive && state.ui.nonAlbumLibraryWide);
  if (syncNavigation) syncNonAlbumNavigationPresentation(libraryWideOpen, Boolean(page));
  return Boolean(page);
}

function syncNonAlbumNavigationPresentation(libraryWideOpen, page) {
  syncLibraryNavigationMode(libraryWideOpen && !page ? 'collections' : 'artists');
  if (page && libraryWideOpen) syncCompactLibraryNavigation(true);
  // While library-wide Loose Tracks is the page, no artist (or All artists) is the tree's selection.
  if (Boolean(state.ui.looseTracksNavigationActive) === libraryWideOpen) return;
  state.ui.looseTracksNavigationActive = libraryWideOpen;
  if (typeof renderSidebar === 'function') renderSidebar();
}

function syncCompactLibraryNavigation(looseTracks) {
  const setSelected = (button, selected) => {
    if (!button) return;
    if (selected) button.classList.add('is-selected');
    else button.classList.remove('is-selected');
    button.setAttribute('aria-pressed', String(selected));
  };
  setSelected(document.getElementById('artist-tree-navigation-button'), !looseTracks);
  document.querySelectorAll('#shell-navigation-compact [data-open-non-album-tracks][data-library-wide="1"]').forEach((button) => {
    setSelected(button, looseTracks);
    if (looseTracks) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
}

// Mobile navigation has two explicit modes: Artists and Loose Tracks (the Custom Collections tree).
// Showing a tree changes neither the page nor the selection (the drawer's mode buttons).
function showLibraryNavigationTree(mode) {
  const collections = mode === 'collections';
  document.querySelectorAll('[data-navigation-mode]').forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.navigationMode === mode));
  });
  const heading = document.getElementById('navigation-tree-heading');
  if (heading) heading.textContent = collections ? 'Custom Collections' : 'Artists';
  // The rail carries the mode, so the CSS shows exactly one tree whatever re-renders a tree's own attributes.
  document.getElementById('shell-navigation-rail')?.setAttribute('data-library-navigation-mode', mode);
  const collectionsTree = document.getElementById('sidebar-collections');
  const artistsTree = document.getElementById('sidebar-list');
  if (collectionsTree) collectionsTree.hidden = !collections;
  if (artistsTree) artistsTree.hidden = collections;
}

// The page's navigation: its tree shows and its item is the selection.
function syncLibraryNavigationMode(mode) {
  const collections = mode === 'collections';
  showLibraryNavigationTree(mode);
  document.getElementById('sidebar-collections')?.querySelectorAll('[data-navigation-tree-item]').forEach((item) => window.NavigationTree?.setItemSelected(item, collections));
  syncCompactLibraryNavigation(collections);
}

function buildNonAlbumTrackSectionsMarkup(items) {
  return planNonAlbumTrackSections(items).html;
}

// Up to this many rows paint with the page; the rest follow this many per frame, so a library-wide list of
// ~1,000 rows never builds and lays out in one frozen task (FTC-LOOSE-PERF-001P). Sections, counts and
// totals are whole from the first paint; only rows arrive later.
const LOOSE_TRACKS_ROWS_PER_CHUNK = 100;

// A paged section's heading, as the sections built from the rows name theirs.
function looseTrackSectionTitle(type, collectionName) {
  if (type === 'Interview') return 'Interviews';
  if (!type) return 'Other';
  return collectionName ? `${type} — ${collectionName}` : type;
}

// With `sections` (a paged library-wide list, 0373) every section shows from the first paint with the server's
// count and length, and holds the rows loaded so far; the rest arrive as it nears the viewport.
function planNonAlbumTrackSections(items, { firstRows = Infinity, sections = null } = {}) {
  const exceptionType = (item) => String(
    Object.prototype.hasOwnProperty.call(item || {}, 'exception_type')
      ? item.exception_type
      : item?.reason_label || '',
  ).trim();
  const knownTypes = new Set(['Non-album rarity', 'Interview', '']);
  const dynamicDefinitions = [];
  const seenDynamicKeys = new Set();
  items.forEach((item) => {
    const type = exceptionType(item);
    if (knownTypes.has(type)) return;
    const collectionName = type === 'Custom Collection'
      ? String(item?.custom_collection_name || '').trim()
      : '';
    const key = `${type}\u0000${collectionName}`;
    if (seenDynamicKeys.has(key)) return;
    seenDynamicKeys.add(key);
    dynamicDefinitions.push({
      key: `custom-${dynamicDefinitions.length + 1}`,
      title: collectionName ? `${type} — ${collectionName}` : type,
      exceptionType: type,
      collectionName,
    });
  });
  const paged = Array.isArray(sections) && sections.length > 0;
  const sectionDefinitions = paged ? sections.map((section, index) => ({
    key: `page-${index}`,
    title: looseTrackSectionTitle(section.exception_type, section.collection_name),
    token: section.section,
    count: Number(section.file_count) || 0,
    seconds: Number(section.duration_seconds) || 0,
  })) : [
    { key: 'non-album-rarity', title: 'Non-album rarity', exceptionType: 'Non-album rarity' },
    { key: 'interview', title: 'Interviews', exceptionType: 'Interview' },
    ...dynamicDefinitions,
    { key: 'other', title: 'Other', exceptionType: '' },
  ];
  let runningIndex = 0;
  let rowsLeft = firstRows;
  const later = [];
  const problematicIndex = buildProblematicAlbumTrackPathIndex();
  const groups = sectionDefinitions.map((section) => {
    const sectionItems = paged ? items.filter((item) => item?.loose_section === section.token) : items.filter((item) => (
      exceptionType(item) === section.exceptionType
      && (
        section.collectionName === undefined
        || String(item?.custom_collection_name || '').trim() === section.collectionName
      )
    ));
    if (!sectionItems.length && !paged) return null;
    const start = runningIndex;
    const shown = Math.max(0, Math.min(sectionItems.length, rowsLeft));
    rowsLeft -= shown;
    const tracks = buildNonAlbumTrackRowsMarkup(sectionItems.slice(0, shown), runningIndex, problematicIndex);
    for (let offset = shown; offset < sectionItems.length; offset += LOOSE_TRACKS_ROWS_PER_CHUNK) {
      later.push({ section: section.key, items: sectionItems.slice(offset, offset + LOOSE_TRACKS_ROWS_PER_CHUNK),
        startingIndex: runningIndex + offset, rowOffset: offset });
    }
    runningIndex += paged ? section.count : sectionItems.length;
    const sectionSeconds = paged
      ? section.seconds
      : sectionItems.reduce((sum, item) => sum + (Number(item?.duration_seconds) || 0), 0);
    return {
      discLabel: section.title,
      sectionKey: section.key,
      tracks,
      countLabel: formatLooseTrackCount(paged ? section.count : sectionItems.length),
      lengthDisplay: formatAlbumDuration(sectionSeconds),
      page: { start, loaded: sectionItems.length },
    };
  }).filter(Boolean);
  const totalSeconds = paged
    ? sectionDefinitions.reduce((sum, section) => sum + section.seconds, 0)
    : items.reduce((sum, item) => sum + (Number(item?.duration_seconds) || 0), 0);
  const groupIndexes = new Map(groups.map((group, index) => [group.sectionKey, index]));
  const config = {
    groups,
    // Decided over every row, so rows appended later fit the columns the first paint drew; a list with pages
    // still to come keeps the slot, since a later row may need it.
    problemColumn: (paged && sections.some((section) => section.next !== null))
      || items.some((item) => Boolean(problematicIndex.get(String(item?.path || '')) || item?.is_problematic)),
    // The server sends display paths only to viewers allowed to read library paths.
    showPath: items.some((item) => String(item?.display_path || '').trim()),
    forceGroupLabels: true,
    collapsibleGroups: true,
    ariaLabel: 'Loose tracks',
    idPrefix: 'loose-track-table',
    density: 'default',
    totalLength: formatAlbumDuration(totalSeconds),
    playingAnimation: document.documentElement?.getAttribute('data-album-playing-row-animation') !== 'disabled',
  };
  return {
    html: buildAlbumTrackTableHtml(config),
    config,
    problematicIndex,
    later: later.map(({ section, ...chunk }) => ({ ...chunk, groupIndex: groupIndexes.get(section) })),
    // Per section of a paged list: where its numbering starts and how many of its rows are shown.
    pages: paged ? groups.map((group) => ({ ...group.page })) : null,
    sections: paged ? sections : null,
  };
}

// The rows of one later chunk, built when they are added so they show the playback state of that moment.
function appendNonAlbumTrackChunk(table, plan, chunk) {
  const tableId = `${plan.config.idPrefix}-tracks-${chunk.groupIndex + 1}`;
  const section = table.querySelector(`[id="${tableId}"]`);
  const body = section?.querySelector('.compact-data-table-body');
  if (!body) return false;
  section.querySelector('[data-cdt-empty]')?.remove();
  body.insertAdjacentHTML('beforeend', buildAlbumTrackTableSectionRowsHtml(plan.config, chunk.groupIndex, {
    tracks: buildNonAlbumTrackRowsMarkup(chunk.items, chunk.startingIndex, plan.problematicIndex),
    rowOffset: chunk.rowOffset,
  }));
  return true;
}

// A paged library-wide list (0373): the plan the open page drew, and one observer over its sections' ends.
let looseTracksOpenPlan = null;
let looseTracksSectionEnds = null;
const looseTracksSectionLoads = new Map();

function buildLooseTracksMoreHtml(groupIndex) {
  return `<div class="utility-empty-state compact" data-loose-tracks-more="${groupIndex}">Loading more loose tracks…</div>`;
}

// Each section with rows still to come ends in a note; as one nears the viewport, its section's next page is read.
// A collapsed section hides its note, so it reads nothing.
function observeLooseTracksSectionEnds(table, plan) {
  looseTracksSectionEnds?.disconnect();
  looseTracksSectionEnds = null;
  looseTracksOpenPlan = plan?.sections ? plan : null;
  if (!looseTracksOpenPlan) return;
  plan.sections.forEach((section, groupIndex) => {
    if (section.next === null) return;
    table.querySelector(`[id="${plan.config.idPrefix}-tracks-${groupIndex + 1}"]`)
      ?.insertAdjacentHTML('afterend', buildLooseTracksMoreHtml(groupIndex));
  });
  const ends = table.querySelectorAll('[data-loose-tracks-more]');
  if (!ends.length || typeof IntersectionObserver !== 'function') return;
  looseTracksSectionEnds = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting) void loadLooseTracksSectionPage(Number(entry.target.dataset.looseTracksMore));
    });
  }, { rootMargin: '600px 0px' });
  ends.forEach((end) => looseTracksSectionEnds.observe(end));
}

// One section's next page, once per position; its rows join the list and, while the page that drew it is open,
// its table.
function loadLooseTracksSectionPage(groupIndex) {
  const view = state.view || {};
  const sections = view.library_non_album_sections;
  const section = Array.isArray(sections) ? sections[groupIndex] : null;
  if (!section || typeof section.next !== 'string') return Promise.resolve(false);
  const url = buildLibraryNonAlbumRequestUrl(view, { withQuery: false });
  url.searchParams.set('section', section.section);
  if (section.next) url.searchParams.set('after', section.next);
  const key = getDeferredNonAlbumScopeKey(url);
  if (looseTracksSectionLoads.has(key)) return looseTracksSectionLoads.get(key);
  const after = section.next;
  const promise = fetchNonAlbumPayload(url).then(async (payload) => {
    // A newer list (another scope or revision) or another load of this section answered meanwhile.
    if (state.view?.library_non_album_sections !== sections || section.next !== after) return false;
    const rows = (Array.isArray(payload?.library_non_album_tracks) ? payload.library_non_album_tracks : [])
      .filter((track) => track?.loose_section === section.section);
    state.view.library_non_album_tracks = [...(state.view.library_non_album_tracks || []), ...rows];
    section.next = typeof payload?.library_non_album_section_next === 'string'
      ? payload.library_non_album_section_next : null;
    // Rows the open page still adds a frame at a time come first.
    await whenNonAlbumRowsRendered();
    appendLooseTracksSectionRows(groupIndex, rows);
    return true;
  }).catch((error) => {
    console.warn('[AlbumHaven][Loose Tracks] Failed to load more loose tracks.', error);
    return false;
  }).finally(() => looseTracksSectionLoads.delete(key));
  looseTracksSectionLoads.set(key, promise);
  return promise;
}

function appendLooseTracksSectionRows(groupIndex, rows) {
  const { overlay, table } = getNonAlbumModalElements();
  const plan = looseTracksOpenPlan;
  const page = plan?.pages?.[groupIndex];
  if (!overlay || overlay.hidden || !table || !page || plan.sections !== state.view?.library_non_album_sections) return;
  if (rows.length) {
    appendNonAlbumTrackChunk(table, plan, {
      groupIndex, items: rows, startingIndex: page.start + page.loaded, rowOffset: page.loaded,
    });
    page.loaded += rows.length;
    attachSharedPlayer();
    if (typeof syncAlbumTrackCreditMotion === 'function') syncAlbumTrackCreditMotion(table);
  }
  const end = table.querySelector(`[data-loose-tracks-more="${groupIndex}"]`);
  if (!end) return;
  looseTracksSectionEnds?.unobserve(end);
  if (plan.sections[groupIndex].next === null) end.remove();
  // Observed again, so an end still in view after these rows asks for the next page at once.
  else looseTracksSectionEnds?.observe(end);
}

// The open list's row rendering. A waiter (a search opening Loose Tracks at its match) follows a newer render.
let nonAlbumRowsRender = null;

function beginNonAlbumRowsRender() {
  nonAlbumRowsRender?.settle();
  let settle;
  const done = new Promise((resolve) => { settle = resolve; });
  nonAlbumRowsRender = { done, settle };
  return nonAlbumRowsRender;
}

async function whenNonAlbumRowsRendered() {
  for (let render = nonAlbumRowsRender; render; render = nonAlbumRowsRender) {
    await render.done;
    if (render === nonAlbumRowsRender) return;
  }
}

const LIBRARY_CATEGORY_LABELS = Object.freeze({
  main_library: 'Main Library',
  hoard: 'Hoard',
  new_arrivals: 'New Arrivals',
});

function getLibraryCategoryLabel(category) {
  const normalized = String(category || '').trim();
  return LIBRARY_CATEGORY_LABELS[normalized] || normalized || 'Library';
}

function getAlbumMoveAvailability(album) {
  return album?.move_availability && typeof album.move_availability === 'object'
    ? album.move_availability
    : null;
}

function getAlbumMoveActionConfig(album, action) {
  const availability = getAlbumMoveAvailability(album);
  if (!availability) return null;
  const normalizedAction = String(action || '').trim();
  if (!normalizedAction) return null;
  const actionPayload = availability.actions && typeof availability.actions === 'object'
    ? availability.actions[normalizedAction]
    : null;
  if (!actionPayload || typeof actionPayload !== 'object') return null;
  const targetCategory = String(actionPayload.target_category || '').trim();
  const blockedReasons = Array.isArray(actionPayload.blocked_reasons)
    ? actionPayload.blocked_reasons.map((reason) => String(reason || '').trim()).filter(Boolean)
    : [];
  return {
    action: normalizedAction,
    available: Boolean(actionPayload.available),
    targetCategory,
    targetLabel: getLibraryCategoryLabel(targetCategory),
    destinationPath: String(actionPayload.destination_path || '').trim(),
    destinationFolderName: String(actionPayload.destination_folder_name || '').trim(),
    blockedReasons,
  };
}

function getAvailableAlbumMoveActions(album) {
  const availability = getAlbumMoveAvailability(album);
  const actionNames = Array.isArray(availability?.available_actions)
    ? availability.available_actions
    : [];
  return actionNames
    .map((action) => getAlbumMoveActionConfig(album, action))
    .filter((item) => item && item.available);
}

function getAlbumMoveActionLabel(actionConfig) {
  if (!actionConfig || typeof actionConfig !== 'object') return 'Move album';
  return `Move to ${actionConfig.targetLabel || 'Library'}`;
}

function buildAlbumMoveConfirmMessage(album, actionConfig) {
  const albumName = String(album?.name || 'this album').trim() || 'this album';
  const destinationFolder = String(actionConfig?.destinationFolderName || '').trim();
  const targetLabel = String(actionConfig?.targetLabel || 'Library').trim() || 'Library';
  if (destinationFolder) {
    return `Move "${albumName}" to ${targetLabel} as "${destinationFolder}"?`;
  }
  return `Move "${albumName}" to ${targetLabel}?`;
}

function renderGalleryOptionsMenu() {
  if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
}

function showGalleryOptionsMenu(anchor) {
  const sources = document.getElementById('gallery-sources-menu');
  if (sources && typeof openGalleryMainSurface === 'function') openGalleryMainSurface('sources', anchor, sources);
}

function hideGalleryOptionsMenu() {
  state.gallery.menuOpen = false;
  if (typeof galleryMainSurfaceController !== 'undefined' && galleryMainSurfaceController?.isOpen?.('sources')) closeGalleryMainSurface(false);
}

function openNonAlbumModal(options = {}) {
  const els = getNonAlbumModalElements();
  if (!els.overlay || !els.table) return;
  bindOverlayPointerOrigin(els.overlay);
  const libraryWide = options.libraryWide === true;
  state.ui.nonAlbumLibraryWide = libraryWide;
  const partial = libraryWide && hasPartialLibraryNonAlbumTracks();
  const hydrationPending = libraryWide
    ? !hasHydratedLibraryNonAlbumTracks() && !partial
    : Boolean(state.view?.non_album_tracks_deferred);
  const looseTracks = getVisibleNonAlbumTracks({ libraryWide });
  // A paged list counts every listed file, not only the rows loaded so far.
  const pagedSections = libraryWide && Array.isArray(state.view.library_non_album_sections)
    ? state.view.library_non_album_sections : null;
  const trackTotal = pagedSections ? Number(state.view.library_non_album_track_total) || 0 : looseTracks.length;
  const scope = !libraryWide && state.view.selected_artist ? ` · ${state.view.selected_artist} and family` : '';
  const subtitle = hydrationPending
    ? (libraryWide ? 'Loading loose tracks across the library…' : 'Loading loose tracks…')
    : `${formatLooseTrackCount(trackTotal)}${scope}`;
  const leadingHtml = !libraryWide && state.view.selected_artist
    ? ButtonComponent.renderActionButton({
      icon: 'back',
      presentation: 'bare',
      ariaLabel: `Back to ${state.view.selected_artist}`,
      // The shared page Back slot (gallery-main.css): text shifts sideways only, on the Gallery header lines (BUGFIX-09).
      className: 'non-album-modal-back page-gallery-bar__back',
      attributes: { 'data-close-non-album-modal': '1' },
    })
    : '';
  if (els.header) {
    els.header.innerHTML = buildLooseTracksPageHeaderHtml({
      subtitle,
      leadingHtml,
      actionsHtml: trackTotal ? buildLooseTracksHeaderActionsHtml() : '',
    });
  }
  if (typeof presentMobilePage === 'function') {
    // A repaint (syncNavigation: false) re-presents the page without moving the navigation selection.
    presentMobilePage({ ...mobilePageDescriptor('non-album', null, { libraryWide }), subtitle },
      { syncNavigation: options.syncNavigation !== false });
  }
  const waitExhausted = hydrationPending && libraryWide && libraryNonAlbumWaitExhausted();
  const plan = !hydrationPending && trackTotal
    ? planNonAlbumTrackSections(looseTracks, { firstRows: LOOSE_TRACKS_ROWS_PER_CHUNK, sections: pagedSections })
    : null;
  const rowsRender = beginNonAlbumRowsRender();
  els.table.innerHTML = buildLooseTracksPreparationNoteHtml() + (waitExhausted
    ? `<div class="utility-empty-state">${escapeHtml(LOOSE_TRACKS_STILL_PREPARING)}</div>`
    : hydrationPending
    ? buildNonAlbumTrackLoadingMarkup()
    : plan
      ? `${plan.html}${partial || looseTracksScanRunning() ? buildLooseTracksPartialNoteHtml() : ''}`
      : '<div class="utility-empty-state">No non-album tracks found in this view.</div>');
  observeLooseTracksSectionEnds(els.table, plan);
  const enhancementRevision = String((Number(els.table.dataset.enhancementRevision) || 0) + 1);
  els.table.dataset.enhancementRevision = enhancementRevision;
  els.overlay.hidden = false;
  if (!hydrationPending) readMissingLooseTrackProblemFlags(looseTracks);
  if (!setNonAlbumPagePresentation(els.overlay, true, true, options.syncNavigation !== false)
      && !els.overlay.classList.contains('is-mobile-page')) document.body.classList.add('modal-open');
  const current = () => !els.overlay.hidden && els.table.dataset.enhancementRevision === enhancementRevision;
  const finishRows = () => {
    if (typeof syncAlbumTrackCreditMotion === 'function') syncAlbumTrackCreditMotion(els.table);
    rowsRender.settle();
  };
  const later = plan?.later || [];
  const appendLater = (index) => scheduleBrowserAnimationFrame(() => {
    if (!current() || !appendNonAlbumTrackChunk(els.table, plan, later[index])) {
      rowsRender.settle();
      return;
    }
    attachSharedPlayer();
    if (index + 1 < later.length) appendLater(index + 1);
    else finishRows();
  });
  scheduleBrowserAnimationFrame(() => {
    scheduleBrowserAnimationFrame(() => {
      if (!current()) {
        rowsRender.settle();
        return;
      }
      if (!later.length) finishRows();
      syncAlbumTrackTableSections(els.table);
      attachSharedPlayer();
      if (later.length) appendLater(0);
    });
  });
  // A partial list reopened after leaving (which cancelled its retry) asks once more, then backs off again.
  // A wait that ran out asks nothing more until the page is opened again (leaving clears it).
  if ((hydrationPending && !waitExhausted) || (partial && !deferredNonAlbumRetries.has('library'))) {
    hydrateDeferredNonAlbumTracks({ libraryWide, resolveLibrary: true })
      .then(() => {
        // Library-wide answers repaint through rerenderOpenLibraryNonAlbumModal; a still-preparing answer
        // waits for its armed retry instead of asking again at once.
        if (!els.overlay.hidden && !libraryWide) openNonAlbumModal({ ...options, syncNavigation: false });
      })
      .catch((error) => {
        if (!els.overlay.hidden) {
          els.table.innerHTML = `<div class="utility-empty-state">${escapeHtml(error.message || 'Unable to load loose tracks.')}</div>`;
        }
      });
  }
}

function openNonAlbumTagEditor() {
  if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) return;
  const tracks = getVisibleNonAlbumTracks({
    libraryWide: state.ui?.nonAlbumLibraryWide === true,
  });
  if (!tracks.length) {
    showRepairAlert('No tracks to edit.', 'error');
    return;
  }
  const selectedArtist = String(state.view.selected_artist || '').trim();
  const album = {
    key: `non-album-tracks::${selectedArtist.toLocaleLowerCase() || 'all'}`,
    name: '',
    album_artist: '',
    tag_editor_title: getNonAlbumMenuLabel(),
    tag_editor_collection: true,
    tracks,
  };
  closeNonAlbumModal();
  openTagEditor(album, { tracksMode: 'all' });
}

function bindOverlayPointerOrigin(overlay) {
  // TODO: Make this backdrop-origin contract intrinsic to a shared modal component when modal shells are componentized.
  if (!overlay || overlay.dataset.pointerOriginBound === '1') return;
  overlay.dataset.pointerOriginBound = '1';
  overlay.dataset.pointerDownStartedOnOverlay = '0';
  overlay.addEventListener('pointerdown', (event) => {
    overlay.dataset.pointerDownStartedOnOverlay = event.target === overlay ? '1' : '0';
  });
  overlay.addEventListener('click', () => {
    scheduleBrowserTimeout(() => {
      overlay.dataset.pointerDownStartedOnOverlay = '0';
    }, 0);
  });
  overlay.addEventListener('pointercancel', () => {
    overlay.dataset.pointerDownStartedOnOverlay = '0';
  });
}

function getGalleryFocusGlowElements() {
  return {
    glow: document.getElementById('gallery-focus-glow'),
    viewport: document.getElementById('albums-viewport'),
    scroll: document.getElementById('albums-scroll'),
  };
}

function getOffsetWithinAncestor(element, ancestor) {
  let top = 0;
  let left = 0;
  let current = element;
  while (current && current !== ancestor) {
    top += current.offsetTop || 0;
    left += current.offsetLeft || 0;
    current = current.offsetParent;
  }
  return { top, left };
}

function getGalleryFocusGlowKey(card, viewport) {
  return getGalleryFocusGlowMetrics(card, viewport).key;
}

function getGalleryFocusGlowMetrics(card, viewport) {
  if (!(card instanceof HTMLElement) || !(viewport instanceof HTMLElement)) {
    return { left: 0, top: 0, key: '' };
  }
  const glowAnchor = card.querySelector('.cover');
  const anchor = glowAnchor instanceof HTMLElement ? glowAnchor : card;
  const offset = getOffsetWithinAncestor(anchor, viewport);
  const width = Number(anchor.offsetWidth || 0);
  const height = Number(anchor.offsetHeight || 0);
  const left = offset.left + (width / 2);
  const top = offset.top + (height / 2);
  return {
    left,
    top,
    key: [left, top, width, height, viewport.clientWidth || 0, viewport.clientHeight || 0].join(':'),
  };
}

function positionGalleryFocusGlow(card, glowMetrics = null) {
  const { glow, viewport, scroll } = getGalleryFocusGlowElements();
  if (!(glow instanceof HTMLElement) || !(viewport instanceof HTMLElement) || !(scroll instanceof HTMLElement) || !(card instanceof HTMLElement)) {
    return;
  }
  const metrics = glowMetrics && typeof glowMetrics === 'object'
    ? glowMetrics
    : getGalleryFocusGlowMetrics(card, viewport);
  const nextGlowKey = String(metrics.key || '');
  if (!nextGlowKey) return;
  const nextLeft = `${metrics.left}px`;
  const nextTop = `${metrics.top}px`;
  if (state.gallery.focusGlowKey !== nextGlowKey || glow.style.left !== nextLeft) {
    glow.style.left = nextLeft;
  }
  if (state.gallery.focusGlowKey !== nextGlowKey || glow.style.top !== nextTop) {
    glow.style.top = nextTop;
  }
  glow.hidden = false;
  glow.classList.add('is-visible');
  state.gallery.focusedAlbumGlowCard = card;
  state.gallery.focusGlowKey = nextGlowKey;
  state.gallery.focusGlowVisible = true;
}

function scheduleGalleryFocusGlow(card, options = {}) {
  if (!(card instanceof HTMLElement)) return;
  const force = Boolean(options.force);
  if (!force && state.gallery.focusedAlbumGlowCard === card && !state.gallery.focusGlowRaf) {
    return;
  }
  state.gallery.pendingAlbumGlowCard = card;
  if (state.gallery.focusGlowRaf) return;
  state.gallery.focusGlowRaf = scheduleBrowserAnimationFrame(() => {
    state.gallery.focusGlowRaf = 0;
    const nextCard = state.gallery.pendingAlbumGlowCard;
    state.gallery.pendingAlbumGlowCard = null;
    if (nextCard instanceof HTMLElement) {
      const { glow, viewport } = getGalleryFocusGlowElements();
      if (!(glow instanceof HTMLElement) || !(viewport instanceof HTMLElement)) return;
      const nextGlowMetrics = getGalleryFocusGlowMetrics(nextCard, viewport);
      const nextGlowKey = nextGlowMetrics.key;
      const glowVisible = !glow.hidden && glow.classList.contains('is-visible');
      if (
        nextGlowKey
        && state.gallery.focusedAlbumGlowCard === nextCard
        && state.gallery.focusGlowKey === nextGlowKey
        && state.gallery.focusGlowVisible
        && glowVisible
      ) {
        return;
      }
      positionGalleryFocusGlow(nextCard, nextGlowMetrics);
    }
  });
}

function hideGalleryFocusGlow() {
  const { glow } = getGalleryFocusGlowElements();
  if (!(glow instanceof HTMLElement)) return;
  if (state.gallery.focusGlowRaf) {
    cancelBrowserAnimationFrame(state.gallery.focusGlowRaf);
    state.gallery.focusGlowRaf = 0;
  }
  state.gallery.pendingAlbumGlowCard = null;
  glow.classList.remove('is-visible');
  state.gallery.focusedAlbumGlowCard = null;
  state.gallery.focusGlowKey = '';
  state.gallery.focusGlowVisible = false;
  scheduleBrowserTimeout(() => {
    if (!glow.classList.contains('is-visible')) {
      glow.hidden = true;
    }
  }, 260);
}

function overlayClickStartedOnOverlay(overlay, event) {
  if (!overlay) return false;
  if (Date.now() < Number(state.ui?.ignoreOverlayCloseUntil || 0)) return false;
  return event.target === overlay && overlay.dataset.pointerDownStartedOnOverlay === '1';
}

function closeNonAlbumModal() {
  if (typeof dismissMobilePage === 'function' && dismissMobilePage('non-album')) return;
  const els = getNonAlbumModalElements();
  if (typeof disposeAlbumTrackCreditMotion === 'function') disposeAlbumTrackCreditMotion(els.table);
  // Leaving Loose Tracks leaves no deferred retry armed.
  settleDeferredNonAlbumRetry('library');
  looseTracksSectionEnds?.disconnect();
  looseTracksSectionEnds = null;
  if (!els.overlay) return;
  els.overlay.hidden = true;
  setNonAlbumPagePresentation(els.overlay, false);
  const trackModalOpen = !document.getElementById('track-modal')?.hidden;
  const utilityModalOpen = !document.getElementById('utility-modal')?.hidden;
  const lightboxOpen = !document.getElementById('image-lightbox')?.hidden;
  if (!trackModalOpen && !utilityModalOpen && !lightboxOpen) {
    document.body.classList.remove('modal-open');
  }
}

const OPEN_ALBUM_LOCATION_SUCCESS_COOLDOWN_MS = 750;
const openAlbumLocationRequestsInFlight = new Set();
const openAlbumLocationRecentSuccesses = new Map();

async function openAlbumInExplorer(album) {
  if (typeof window !== 'undefined' && window.AlbumHavenCapabilities
    && !window.AlbumHavenCapabilities.allows('library.files.open_location')) return;
  if (!album) {
    showToast('No album payload found for File Explorer action.', 'error', 3200);
    return;
  }
  const requestBody = JSON.stringify({ album });
  const now = Date.now();
  for (const [key, openedAt] of openAlbumLocationRecentSuccesses) {
    if (now - openedAt >= OPEN_ALBUM_LOCATION_SUCCESS_COOLDOWN_MS) {
      openAlbumLocationRecentSuccesses.delete(key);
    }
  }
  if (openAlbumLocationRequestsInFlight.has(requestBody)
      || openAlbumLocationRecentSuccesses.has(requestBody)) return;
  openAlbumLocationRequestsInFlight.add(requestBody);
  try {
    const response = await fetch('/open-album-location', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: requestBody,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.ok) {
      throw new Error(payload.error || 'Failed to open album location');
    }
    openAlbumLocationRecentSuccesses.set(requestBody, Date.now());
  } catch (error) {
    console.error(`${ALBUM_MENU_LOG_PREFIX} Open in File Explorer failed:`, error);
    showToast(error.message || 'Failed to open album location.', 'error', 3200);
  } finally {
    openAlbumLocationRequestsInFlight.delete(requestBody);
  }
}

function getTrackModalElements() {
  return {
    overlay: document.getElementById('track-modal'),
    header: typeof document.querySelector === 'function'
      ? document.querySelector('#track-modal > .track-modal-dialog > .track-modal-header')
      : null,
    title: document.getElementById('track-modal-title'),
    subtitle: document.getElementById('track-modal-subtitle'),
    cover: document.getElementById('track-modal-cover'),
    missingWarning: document.getElementById('track-modal-missing-warning'),
    duplicateWarning: document.getElementById('track-modal-duplicate-warning'),
    duplicateTabs: document.getElementById('track-modal-duplicate-tabs'),
    list: document.getElementById('track-modal-list'),
    footer: document.getElementById('track-modal-footer'),
    tabs: document.getElementById('track-modal-tabs'),
    editTags: document.getElementById('track-modal-edit-tags'),
    folder: document.getElementById('track-modal-folder'),
    close: document.getElementById('track-modal-close'),
  };
}

function getLightboxElements() {
  return {
    overlay: document.getElementById('image-lightbox'),
    image: document.getElementById('image-lightbox-image'),
    loading: document.getElementById('image-lightbox-loading'),
    error: document.getElementById('image-lightbox-error'),
    status: document.getElementById('image-lightbox-status'),
    retry: document.getElementById('image-lightbox-retry'),
    close: document.getElementById('image-lightbox-close'),
    prev: document.getElementById('image-lightbox-prev'),
    next: document.getElementById('image-lightbox-next'),
  };
}

function getLightboxVisibleAlbumGroups() {
  const primaryGroups = Array.isArray(state.view?.primary_artist_groups) ? state.view.primary_artist_groups : [];
  const familyGroups = Array.isArray(state.view?.family_artist_groups) ? state.view.family_artist_groups : [];
  if (primaryGroups.length || familyGroups.length) {
    return [...primaryGroups, ...familyGroups];
  }
  return Array.isArray(state.view?.artist_groups) ? state.view.artist_groups : [];
}

function getLightboxGalleryItems() {
  const seen = new Set();
  return getLightboxVisibleAlbumGroups()
    .flatMap((group) => Array.isArray(group?.albums) ? group.albums : [])
    .filter((album) => album && albumHasDisplayCover(album))
    .map((album) => ({
      key: getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`,
      src: typeof buildAlbumLightboxCoverUrl === 'function'
        ? buildAlbumLightboxCoverUrl(album)
        : buildAlbumDisplayCoverUrl(album),
      previewSrc: buildAlbumDisplayCoverUrl(album),
      remoteSrc: String(album?.remote_cover_url || album?.remote_cover_thumbnail_url || '').trim()
        ? buildAlbumRemoteCoverUrl(album, { preferThumbnail: false })
        : '',
      alt: `Album cover for ${album.name || 'Album'}`,
      album,
    }))
    .filter((item) => {
      if (!item.key || seen.has(item.key)) return false;
      seen.add(item.key);
      return true;
    });
}

const DISPLAY_COVER_MAX_SIZE = 480;
// Album Details on a dense screen (a phone draws it 1,000 to 1,400 device pixels wide) takes this tier.
const DISPLAY_COVER_SHARP_SIZE = 1000;

function getFailedLocalDisplayCoverRefState() {
  if (!state.coverFailures || typeof state.coverFailures !== 'object') {
    state.coverFailures = { localDisplayPaths: {} };
  }
  if (!state.coverFailures.localDisplayPaths || typeof state.coverFailures.localDisplayPaths !== 'object') {
    state.coverFailures.localDisplayPaths = {};
  }
  const root = typeof globalThis !== 'undefined' && globalThis ? globalThis : null;
  if (!root) {
    return {
      localDisplayPaths: state.coverFailures.localDisplayPaths,
      sharedLocalDisplayPaths: null,
    };
  }
  if (!root.__ALBUM_HAVEN_FAILED_LOCAL_DISPLAY_COVERS__
    || typeof root.__ALBUM_HAVEN_FAILED_LOCAL_DISPLAY_COVERS__ !== 'object') {
    root.__ALBUM_HAVEN_FAILED_LOCAL_DISPLAY_COVERS__ = {};
  }
  return {
    localDisplayPaths: state.coverFailures.localDisplayPaths,
    sharedLocalDisplayPaths: root.__ALBUM_HAVEN_FAILED_LOCAL_DISPLAY_COVERS__,
  };
}

function isKnownFailedLocalDisplayCoverRef(coverRef) {
  const normalizedPath = String(coverRef || '').trim();
  if (!normalizedPath) return false;
  const { localDisplayPaths, sharedLocalDisplayPaths } = getFailedLocalDisplayCoverRefState();
  return Boolean(localDisplayPaths[normalizedPath] || sharedLocalDisplayPaths?.[normalizedPath]);
}

function rememberFailedLocalDisplayCoverRef(coverRef) {
  const normalizedPath = String(coverRef || '').trim();
  if (!normalizedPath) return;
  const { localDisplayPaths, sharedLocalDisplayPaths } = getFailedLocalDisplayCoverRefState();
  localDisplayPaths[normalizedPath] = true;
  if (sharedLocalDisplayPaths) {
    sharedLocalDisplayPaths[normalizedPath] = true;
  }
}

function clearFailedLocalDisplayCoverRef(coverRef) {
  const normalizedPath = String(coverRef || '').trim();
  if (!normalizedPath) return;
  const { localDisplayPaths, sharedLocalDisplayPaths } = getFailedLocalDisplayCoverRefState();
  delete localDisplayPaths[normalizedPath];
  if (sharedLocalDisplayPaths) {
    delete sharedLocalDisplayPaths[normalizedPath];
  }
}

function markAlbumDisplayCoverImagePending(imageElement) {
  if (!(imageElement instanceof HTMLImageElement)) return false;
  imageElement.setAttribute('data-cover-visual-state', 'pending');
  imageElement.removeAttribute('data-cover-decoded-at-ms');
  imageElement.setAttribute('aria-hidden', 'true');
  return true;
}

function handleAlbumDisplayCoverImageLoad(imageElement) {
  if (
    !(imageElement instanceof HTMLImageElement)
    || !imageElement.complete
    || Number(imageElement.naturalWidth || 0) <= 0
  ) {
    return false;
  }
  imageElement.setAttribute('data-cover-visual-state', 'ready');
  imageElement.removeAttribute('data-gallery-cover-object-retry');
  imageElement.removeAttribute('aria-hidden');
  const loadedCoverRef = imageElement.getAttribute('data-cover-ref') || '';
  if (coverPreviewUrlMatchesAlbum(imageElement.currentSrc || imageElement.src, loadedCoverRef)) {
    clearFailedLocalDisplayCoverRef(loadedCoverRef);
  }
  const releaseObjectUrl = () => {
    if (
      typeof galleryCoverPreviewCache !== 'undefined'
      && typeof galleryCoverPreviewCache.releaseImageObjectUrl === 'function'
    ) {
      galleryCoverPreviewCache.releaseImageObjectUrl(imageElement);
    }
  };
  if (typeof imageElement.decode === 'function') {
    const decodedSource = String(imageElement.currentSrc || imageElement.src || '');
    Promise.resolve(imageElement.decode()).then(() => {
      const currentSource = String(imageElement.currentSrc || imageElement.src || '');
      if (
        currentSource !== decodedSource
        || !imageElement.complete
        || Number(imageElement.naturalWidth || 0) <= 0
        || imageElement.getAttribute('data-cover-visual-state') !== 'ready'
      ) {
        return;
      }
      imageElement.setAttribute('data-cover-decoded-at-ms', String(performance.now()));
    }).catch(() => {
      // The existing image error path remains authoritative for failed cover decoding.
    }).finally(releaseObjectUrl);
  } else {
    releaseObjectUrl();
  }
  return true;
}

function handleAlbumDisplayCoverImageError(imageElement) {
  if (!imageElement) return false;
  if (imageElement instanceof HTMLImageElement) {
    markAlbumDisplayCoverImagePending(imageElement);
  }
  const currentSource = imageElement instanceof HTMLImageElement
    ? String(imageElement.currentSrc || imageElement.src || '').trim()
    : '';
  const productionUrl = imageElement instanceof HTMLImageElement && typeof imageElement.getAttribute === 'function'
    ? String(imageElement.getAttribute('data-production-cover-src') || '').trim()
    : '';
  if (
    imageElement instanceof HTMLImageElement
    && typeof galleryCoverPreviewCache !== 'undefined'
    && typeof galleryCoverPreviewCache.releaseImageObjectUrl === 'function'
  ) {
    galleryCoverPreviewCache.releaseImageObjectUrl(imageElement);
  }
  if (
    currentSource.startsWith('blob:')
    && productionUrl
    && imageElement.getAttribute('data-gallery-cover-object-retry') !== '1'
    && typeof galleryCoverLoadScheduler !== 'undefined'
    && typeof galleryCoverLoadScheduler.enqueue === 'function'
  ) {
    imageElement.setAttribute('data-gallery-cover-object-retry', '1');
    galleryCoverLoadScheduler.enqueue(productionUrl, {
      image: imageElement,
      priority: String(imageElement.getAttribute('data-gallery-cover-priority') || 'near'),
    });
    return false;
  }
  if (typeof imageElement.getAttribute === 'function') {
    rememberFailedLocalDisplayCoverRef(imageElement.getAttribute('data-cover-ref') || '');
  }
  const remoteFallbackUrl = imageElement instanceof HTMLImageElement && typeof imageElement.getAttribute === 'function'
    ? String(imageElement.getAttribute('data-remote-cover-url') || '').trim()
    : '';
  if (remoteFallbackUrl && imageElement instanceof HTMLImageElement && imageElement.dataset?.remoteCoverTried !== '1') {
    imageElement.dataset.remoteCoverTried = '1';
    // Through the app's remote-image proxy: the page never requests a provider's host itself.
    imageElement.src = buildRemoteCoverLookupImageUrl(remoteFallbackUrl);
    return false;
  }
  const trackModalVisual = typeof imageElement.closest === 'function'
    ? imageElement.closest('.track-modal-cover-visual')
    : null;
  const lightboxTrigger = trackModalVisual instanceof HTMLElement && typeof trackModalVisual.closest === 'function'
    ? trackModalVisual.closest('[data-open-lightbox="1"]')
    : null;
  if (lightboxTrigger instanceof HTMLElement) {
    lightboxTrigger.removeAttribute('data-open-lightbox');
    lightboxTrigger.removeAttribute('data-cover-src');
    lightboxTrigger.removeAttribute('data-cover-preview-src');
    lightboxTrigger.removeAttribute('data-cover-alt');
    lightboxTrigger.removeAttribute('data-lightbox-gallery');
    if ('disabled' in lightboxTrigger) {
      lightboxTrigger.disabled = true;
    } else {
      lightboxTrigger.setAttribute('aria-disabled', 'true');
    }
  }
  const replacementTarget = trackModalVisual instanceof HTMLElement ? trackModalVisual : imageElement;
  if (typeof replacementTarget.replaceWith === 'function') {
    const placeholder = document.createElement('div');
    const albumCard = typeof imageElement.closest === 'function'
      ? imageElement.closest('.album-card')
      : null;
    placeholder.className = albumCard instanceof HTMLElement
      ? 'cover-placeholder cover-placeholder-blank'
      : 'cover-placeholder';
    if (albumCard instanceof HTMLElement) {
      placeholder.setAttribute('aria-hidden', 'true');
    } else {
      placeholder.textContent = 'No cover art';
    }
    replacementTarget.replaceWith(placeholder);
  }
  return false;
}

const coverSessionVersionTokens = new Map();

function buildCoverUrl(coverRef, options = {}) {
  const normalizedRef = String(coverRef || '').trim();
  if (!normalizedRef) return '';
  const explicitRefreshToken = state.coverRefreshTokens[normalizedRef];
  const persistedRevision = String(options?.revision || '').trim();
  const size = Number(options?.size || 0);
  const coverUrlPath = `/cover/${encodeURIComponent(normalizedRef)}`;
  const params = [];
  if (Number.isFinite(size) && size > 0) {
    params.push(`size=${encodeURIComponent(String(Math.round(size)))}`);
  }
  const baseCoverUrl = params.length ? `${coverUrlPath}?${params.join('&')}` : coverUrlPath;
  // A content hash names the exact bytes, so callers showing a known file may prefer it to a refresh stamp.
  let refreshToken = (options?.preferRevision && persistedRevision)
    || explicitRefreshToken || persistedRevision || coverSessionVersionTokens.get(baseCoverUrl);
  if (!refreshToken) {
    const processToken = String(
      globalThis.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__?.bootstrap?.coverCacheToken || '',
    ).trim();
    refreshToken = processToken
      ? `process-${processToken}`
      : `epoch-${Math.floor(Date.now() / 300000)}`;
    coverSessionVersionTokens.set(baseCoverUrl, refreshToken);
  }
  params.push(`v=${encodeURIComponent(String(refreshToken))}`);
  return `${coverUrlPath}?${params.join('&')}`;
}

// The reference a `/cover/<reference>` URL names, or ''.
function readCoverUrlReference(url) {
  const path = String(url || '').replace(/^[a-z][a-z0-9+.-]*:\/\/[^/]*/i, '').split(/[?#]/, 1)[0];
  if (!path.startsWith('/cover/')) return '';
  try {
    return decodeURIComponent(path.slice('/cover/'.length));
  } catch (_error) {
    return '';
  }
}

function readCoverUrlQueryParam(url, name) {
  const query = String(url || '').split('?', 2)[1]?.split('#', 1)[0] || '';
  if (!query) return '';
  const expectedName = String(name || '');
  for (const part of query.split('&')) {
    const separatorIndex = part.indexOf('=');
    const rawName = separatorIndex >= 0 ? part.slice(0, separatorIndex) : part;
    try {
      if (decodeURIComponent(rawName.replace(/\+/g, ' ')) !== expectedName) continue;
      const rawValue = separatorIndex >= 0 ? part.slice(separatorIndex + 1) : '';
      return decodeURIComponent(rawValue.replace(/\+/g, ' '));
    } catch (_error) {
      return '';
    }
  }
  return '';
}

function coverPreviewUrlMatchesAlbum(url, coverRef, coverRevision = '') {
  const normalizedUrl = String(url || '').trim();
  const normalizedRef = String(coverRef || '').trim();
  const normalizedRevision = String(coverRevision || '').trim();
  if (!normalizedUrl || !normalizedRef) return false;
  if (readCoverUrlReference(normalizedUrl) !== normalizedRef) return false;
  return !normalizedRevision || readCoverUrlQueryParam(normalizedUrl, 'v') === normalizedRevision;
}

function buildAlbumRemoteCoverUrl(album, options = {}) {
  const preferThumbnail = options?.preferThumbnail !== false;
  const remoteUrl = String(
    (preferThumbnail
      ? album?.remote_cover_thumbnail_url || album?.remote_cover_url
      : album?.remote_cover_url || album?.remote_cover_thumbnail_url) || '',
  ).trim();
  if (!remoteUrl) return '';
  const signature = getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
  return buildRemoteCoverLookupImageUrl(remoteUrl, `album:${signature}:${album?.remote_cover_source || 'remote'}`);
}

function albumHasDisplayCover(album) {
  const signature = getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
  const optimistic = state.coverLookup.optimisticAlbumCovers[signature];
  const localCoverRef = String(album?.cover_ref || '').trim();
  return Boolean(
    (optimistic && optimistic.src)
    || String(album?.cover_preview_url || '').trim()
    || (localCoverRef && !isKnownFailedLocalDisplayCoverRef(localCoverRef))
    || String(album?.remote_cover_thumbnail_url || album?.remote_cover_url || '').trim()
  );
}

// A cover URL's revision: the saved cover_revision, else the hash the local cover inventory published for the
// album's current cover file. Only image addresses use the hash; it never identifies a saved art choice.
function albumCoverUrlRevision(album) {
  return String(album?.cover_revision || album?.cover_file_sha256 || '').trim();
}

function buildAlbumDisplayCoverUrl(album) {
  const signature = getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
  const optimistic = state.coverLookup.optimisticAlbumCovers[signature];
  if (optimistic && optimistic.src) {
    return optimistic.src;
  }
  const localCoverRef = String(album?.cover_ref || '').trim();
  const canonicalPreviewUrl = String(album?.cover_preview_url || '').trim();
  if (!localCoverRef && canonicalPreviewUrl) return canonicalPreviewUrl;
  if (localCoverRef && !isKnownFailedLocalDisplayCoverRef(localCoverRef)) {
    const coverRevision = albumCoverUrlRevision(album);
    const rememberedStartupUrls = globalThis.__ALBUM_HAVEN_STARTUP_COVER_URLS__ instanceof Map
      ? globalThis.__ALBUM_HAVEN_STARTUP_COVER_URLS__
      : new Map();
    if (coverPreviewUrlMatchesAlbum(canonicalPreviewUrl, localCoverRef, coverRevision)) {
      rememberedStartupUrls.set(localCoverRef, canonicalPreviewUrl);
      globalThis.__ALBUM_HAVEN_STARTUP_COVER_URLS__ = rememberedStartupUrls;
    }
    const rememberedStartupUrl = String(rememberedStartupUrls.get(localCoverRef) || '').trim();
    const startupPreviewUrl = coverPreviewUrlMatchesAlbum(canonicalPreviewUrl, localCoverRef, coverRevision)
      ? canonicalPreviewUrl
      : (coverPreviewUrlMatchesAlbum(rememberedStartupUrl, localCoverRef, coverRevision)
        ? rememberedStartupUrl
        : '');
    if (startupPreviewUrl && !state.coverRefreshTokens[localCoverRef]) {
      return startupPreviewUrl;
    }
    return buildCoverUrl(localCoverRef, {
      size: DISPLAY_COVER_MAX_SIZE,
      revision: coverRevision,
    });
  }
  if (String(album?.remote_cover_thumbnail_url || album?.remote_cover_url || '').trim()) {
    return buildAlbumRemoteCoverUrl(album, { preferThumbnail: true });
  }
  return '';
}

// The local cover's sharp tier where the display one would be enlarged at [drawnCssPx] times
// [devicePixelRatio]; '' where 480 is enough or the cover is not local.
function buildAlbumDetailsSharpCoverUrl(album, drawnCssPx, devicePixelRatio) {
  const localCoverRef = String(album?.cover_ref || '').trim();
  if (!localCoverRef || isKnownFailedLocalDisplayCoverRef(localCoverRef)) return '';
  if (!(Number(drawnCssPx) * (Number(devicePixelRatio) || 1) > DISPLAY_COVER_MAX_SIZE)) return '';
  return buildCoverUrl(localCoverRef, {
    size: DISPLAY_COVER_SHARP_SIZE,
    revision: String(album?.cover_revision || '').trim(),
  });
}

// Album Details' cover, shown at the display tier, takes the sharp one once that has decoded off
// the page, so it never blanks; never again for the same tier, nor on a cover [isShown] says moved on.
async function sharpenAlbumDetailsCover(image, album, isShown, {
  devicePixelRatio = globalThis.devicePixelRatio || 1,
  createImage = () => new Image(),
} = {}) {
  const sharpSrc = buildAlbumDetailsSharpCoverUrl(album, image.getBoundingClientRect().width, devicePixelRatio);
  if (!sharpSrc || image.getAttribute('data-sharp-cover-src') === sharpSrc) return;
  const loader = createImage();
  loader.src = sharpSrc;
  try {
    await loader.decode();
  } catch (_error) {
    return;
  }
  if (!isShown()) return;
  image.setAttribute('data-sharp-cover-src', sharpSrc);
  image.src = sharpSrc;
}

function buildAlbumLightboxCoverUrl(album) {
  const signature = getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
  const optimistic = state.coverLookup.optimisticAlbumCovers[signature];
  if (optimistic && optimistic.src) {
    return optimistic.src;
  }
  const localCoverRef = String(album?.cover_ref || '').trim();
  if (localCoverRef && !isKnownFailedLocalDisplayCoverRef(localCoverRef)) {
    return buildCoverUrl(localCoverRef, { revision: albumCoverUrlRevision(album) });
  }
  if (String(album?.remote_cover_url || '').trim() || String(album?.remote_cover_thumbnail_url || '').trim()) {
    return buildAlbumRemoteCoverUrl(album, { preferThumbnail: false });
  }
  return '';
}

function markAlbumCoverRefsFresh(albums) {
  const candidates = Array.isArray(albums) ? albums.filter(Boolean) : [];
  if (!candidates.length) return;
  const refreshToken = Date.now();
  candidates.forEach((album) => {
    const coverRef = String(album?.cover_ref || '').trim();
    const coverRevision = String(album?.cover_revision || '').trim();
    if (coverRef) {
      clearFailedLocalDisplayCoverRef(coverRef);
      state.coverRefreshTokens[coverRef] = coverRevision || refreshToken;
    }
    const tracks = Array.isArray(album?.tracks) ? album.tracks : [];
    tracks.forEach((track) => {
      const trackCoverRef = String(track?.cover_ref || '').trim();
      const trackCoverRevision = String(track?.cover_revision || '').trim();
      if (trackCoverRef) {
        clearFailedLocalDisplayCoverRef(trackCoverRef);
        state.coverRefreshTokens[trackCoverRef] = trackCoverRevision
          || (trackCoverRef === coverRef ? coverRevision : '')
          || refreshToken;
      }
    });
  });
}

function updateLightboxNavState() {
  const els = getLightboxElements();
  const count = Array.isArray(state.lightbox.items) ? state.lightbox.items.length : 0;
  const canNavigate = count > 1 && state.lightbox.currentIndex >= 0;
  if (els.prev) {
    els.prev.hidden = !canNavigate;
    els.prev.disabled = !canNavigate;
  }
  if (els.next) {
    els.next.hidden = !canNavigate;
    els.next.disabled = !canNavigate;
  }
}

function getLightboxItemSources(item) {
  const fullSource = String(item?.src || '').trim();
  const sources = [
    fullSource,
    item?.previewSrc,
    item?.remoteSrc,
  ]
    .map((source) => String(source || '').trim())
    .filter(Boolean);
  return sources.filter((source, index) => sources.indexOf(source) === index);
}

const LIGHTBOX_SOURCE_TIMEOUT_MS = 8000;
const LOCAL_FULL_SIZE_LIGHTBOX_RETRY_DELAY_MS = 150;

function isLocalFullSizeLightboxSource(source) {
  return /^\/cover[/?]/.test(String(source || '').trim());
}

function buildLightboxCoverRetryUrl(source) {
  const normalizedSource = String(source || '').trim();
  if (!normalizedSource) return '';
  const hashIndex = normalizedSource.indexOf('#');
  const sourceWithoutHash = hashIndex >= 0 ? normalizedSource.slice(0, hashIndex) : normalizedSource;
  const hash = hashIndex >= 0 ? normalizedSource.slice(hashIndex) : '';
  const separator = sourceWithoutHash.includes('?') ? '&' : '?';
  const retryNonce = Number(state.lightbox.fullSizeRetryNonce || 0) + 1;
  state.lightbox.fullSizeRetryNonce = retryNonce;
  return `${sourceWithoutHash}${separator}_album_haven_retry=${encodeURIComponent(`${Date.now()}-${retryNonce}`)}${hash}`;
}

function showLightboxRetryControl(label = 'Retry cover') {
  const { retry } = getLightboxElements();
  if (!retry) return;
  retry.textContent = label;
  retry.setAttribute?.('aria-label', label);
  retry.hidden = false;
}

function clearActiveLightboxSourceTimeout() {
  const timeoutId = state.lightbox.activeSourceTimeoutId;
  if (timeoutId != null) clearBrowserTimeout(timeoutId);
  state.lightbox.activeSourceTimeoutId = null;
}

function cancelActiveLightboxPreloader() {
  clearActiveLightboxSourceTimeout();
  const activePreloader = state.lightbox.activePreloader;
  if (!activePreloader) return;
  activePreloader.onload = null;
  activePreloader.onerror = null;
  state.lightbox.activePreloader = null;
}

function setLightboxLoadingPresentation(imageElement, loadingElement, isLoading, alt = '') {
  const { error, retry } = getLightboxElements();
  if (loadingElement) loadingElement.hidden = !isLoading;
  if (error) error.hidden = true;
  if (retry) retry.hidden = true;
  if (!imageElement) return;
  if (isLoading) {
    imageElement.hidden = true;
    imageElement.alt = '';
    if (typeof imageElement.setAttribute === 'function') imageElement.setAttribute('aria-hidden', 'true');
    return;
  }
  imageElement.alt = alt || 'Full-size album cover';
  if (typeof imageElement.removeAttribute === 'function') imageElement.removeAttribute('aria-hidden');
  imageElement.hidden = false;
}

function startLightboxSourcePreload(imageElement, loadToken) {
  if (!imageElement || Number(loadToken || 0) !== Number(state.lightbox.loadToken || 0)) return false;
  const sources = Array.isArray(state.lightbox.activeSources) ? state.lightbox.activeSources : [];
  const sourceIndex = Number(state.lightbox.activeSourceIndex || 0);
  const expectedSource = String(sources[sourceIndex] || '').trim();
  if (!expectedSource) {
    const { loading, error, status, retry } = getLightboxElements();
    if (loading) loading.hidden = true;
    if (error) error.hidden = false;
    if (status) status.textContent = 'Cover could not be loaded.';
    if (retry) showLightboxRetryControl(
      isLocalFullSizeLightboxSource(state.lightbox.activeFullSource)
        ? 'Retry full-size cover'
        : 'Retry cover',
    );
    if (imageElement.hidden || !String(imageElement.src || '').trim()) {
      if (typeof imageElement.removeAttribute === 'function') imageElement.removeAttribute('src');
      imageElement.hidden = true;
      imageElement.alt = '';
      if (typeof imageElement.setAttribute === 'function') imageElement.setAttribute('aria-hidden', 'true');
    }
    if (imageElement.classList?.add) imageElement.classList.add('is-unavailable');
    return false;
  }
  cancelActiveLightboxPreloader();
  const preloader = new Image();
  state.lightbox.activePreloader = preloader;
  const isCurrentLoad = () => (
    Number(loadToken || 0) === Number(state.lightbox.loadToken || 0)
    && state.lightbox.activePreloader === preloader
    && Number(state.lightbox.activeSourceIndex || 0) === sourceIndex
    && String(state.lightbox.activeSources?.[sourceIndex] || '').trim() === expectedSource
  );
  const continueToNextSource = (reason = 'error') => {
    if (!isCurrentLoad()) return;
    clearActiveLightboxSourceTimeout();
    preloader.onload = null;
    preloader.onerror = null;
    state.lightbox.activePreloader = null;
    if (
      reason === 'error'
      && sourceIndex === 0
      && isLocalFullSizeLightboxSource(state.lightbox.activeFullSource)
      && !state.lightbox.fullSizeRetryAttempted
    ) {
      state.lightbox.fullSizeRetryAttempted = true;
      state.lightbox.activeSourceTimeoutId = scheduleBrowserTimeout(() => {
        if (Number(loadToken || 0) !== Number(state.lightbox.loadToken || 0)) return;
        if (Number(state.lightbox.activeSourceIndex || 0) !== sourceIndex) return;
        state.lightbox.activeSourceTimeoutId = null;
        state.lightbox.activeSources[0] = buildLightboxCoverRetryUrl(state.lightbox.activeFullSource);
        startLightboxSourcePreload(imageElement, loadToken);
      }, LOCAL_FULL_SIZE_LIGHTBOX_RETRY_DELAY_MS);
      return;
    }
    state.lightbox.activeSourceIndex = sourceIndex + 1;
    startLightboxSourcePreload(imageElement, loadToken);
  };
  preloader.onload = () => {
    if (!isCurrentLoad()) return;
    preloader.onload = null;
    preloader.onerror = null;
    const decodeResult = typeof preloader.decode === 'function'
      ? preloader.decode()
      : Promise.resolve();
    Promise.resolve(decodeResult).then(() => {
      if (!isCurrentLoad()) return;
      clearActiveLightboxSourceTimeout();
      state.lightbox.activePreloader = null;
      imageElement.src = expectedSource;
      const { loading } = getLightboxElements();
      setLightboxLoadingPresentation(
        imageElement,
        loading,
        false,
        state.lightbox.activeAlt || 'Full-size album cover',
      );
      if (imageElement.classList?.remove) imageElement.classList.remove('is-unavailable');
      if (sourceIndex > 0 && isLocalFullSizeLightboxSource(state.lightbox.activeFullSource)) {
        showLightboxRetryControl('Retry full-size cover');
      }
    }).catch(() => {
      continueToNextSource();
    });
  };
  preloader.onerror = () => {
    continueToNextSource('error');
  };
  state.lightbox.activeSourceTimeoutId = scheduleBrowserTimeout(
    () => continueToNextSource('timeout'),
    LIGHTBOX_SOURCE_TIMEOUT_MS,
  );
  preloader.src = expectedSource;
  return true;
}

function retryActiveLightboxImage() {
  const els = getLightboxElements();
  if (!els.image || !Array.isArray(state.lightbox.activeSources) || !state.lightbox.activeSources.length) {
    return false;
  }
  cancelActiveLightboxPreloader();
  const loadToken = Number(state.lightbox.loadToken || 0) + 1;
  state.lightbox.loadToken = loadToken;
  state.lightbox.fullSizeRetryAttempted = true;
  state.lightbox.activeSourceIndex = 0;
  state.lightbox.activeSources[0] = buildLightboxCoverRetryUrl(state.lightbox.activeFullSource);
  const preserveVisibleImage = !els.image.hidden && Boolean(String(els.image.src || '').trim());
  if (els.error) els.error.hidden = true;
  if (els.retry) els.retry.hidden = true;
  if (els.loading) els.loading.hidden = preserveVisibleImage;
  if (!preserveVisibleImage) {
    setLightboxLoadingPresentation(els.image, els.loading, true);
    if (typeof els.image.removeAttribute === 'function') els.image.removeAttribute('src');
  }
  if (els.image.classList?.remove) els.image.classList.remove('is-unavailable');
  return startLightboxSourcePreload(els.image, loadToken);
}

function applyLightboxImageItem(item) {
  const els = getLightboxElements();
  if (!els.image || !item) return false;
  cancelActiveLightboxPreloader();
  const loadToken = Number(state.lightbox.loadToken || 0) + 1;
  state.lightbox.loadToken = loadToken;
  state.lightbox.activeFullSource = String(item?.src || '').trim();
  state.lightbox.fullSizeRetryAttempted = false;
  state.lightbox.activeAlt = item.alt || 'Full-size album cover';
  const sources = getLightboxItemSources(item);
  state.lightbox.activeSources = sources;
  state.lightbox.activeSourceIndex = 0;
  setLightboxLoadingPresentation(els.image, els.loading, true);
  if (typeof els.image.removeAttribute === 'function') els.image.removeAttribute('src');
  if (els.image.classList?.remove) els.image.classList.remove('is-unavailable');
  return sources.length ? startLightboxSourcePreload(els.image, loadToken) : false;
}

function showStandaloneLightboxItem(item) {
  state.lightbox.currentIndex = -1;
  if (!applyLightboxImageItem(item)) return false;
  state.lightbox.panX = 0;
  state.lightbox.panY = 0;
  state.lightbox.dragging = false;
  setLightboxZoom(1);
  updateLightboxNavState();
  return true;
}

function showLightboxItem(index) {
  const els = getLightboxElements();
  const items = Array.isArray(state.lightbox.items) ? state.lightbox.items : [];
  if (!els.overlay || !els.image || !items.length) return false;
  if (!Number.isInteger(index) || index < 0 || index >= items.length) return false;
  const item = items[index];
  state.lightbox.currentIndex = index;
  if (!applyLightboxImageItem(item)) return false;
  state.lightbox.panX = 0;
  state.lightbox.panY = 0;
  state.lightbox.dragging = false;
  setLightboxZoom(1);
  updateLightboxNavState();
  return true;
}

function stepLightbox(direction) {
  const items = Array.isArray(state.lightbox.items) ? state.lightbox.items : [];
  if (items.length <= 1) return;
  const currentIndex = Number.isInteger(state.lightbox.currentIndex) ? state.lightbox.currentIndex : 0;
  const nextIndex = currentIndex + direction;
  if (nextIndex < 0 || nextIndex >= items.length) return;
  showLightboxItem(nextIndex);
}

function setLightboxZoom(zoom, options = {}) {
  const els = getLightboxElements();
  if (!els.image) return;
  const clampedZoom = Math.min(5, Math.max(1, Number(zoom) || 1));
  const nextZoom = Math.round(clampedZoom * 1000) / 1000;
  state.lightbox.zoom = nextZoom;
  if (nextZoom <= 1) {
    state.lightbox.panX = 0;
    state.lightbox.panY = 0;
    state.lightbox.zoomBasisRect = null;
    state.lightbox.zoomOriginX = 50;
    state.lightbox.zoomOriginY = 50;
  }
  setLightboxTransform(options);
}

function setLightboxTransform(options = {}) {
  const els = getLightboxElements();
  if (!els.image) return;
  if (options.originX != null && options.originY != null) {
    state.lightbox.zoomOriginX = Number(options.originX);
    state.lightbox.zoomOriginY = Number(options.originY);
  } else if (state.lightbox.zoom <= 1) {
    state.lightbox.zoomOriginX = 50;
    state.lightbox.zoomOriginY = 50;
  }
  clampLightboxPan();
  els.image.style.transformOrigin = `${state.lightbox.zoomOriginX}% ${state.lightbox.zoomOriginY}%`;
  const targetTransform = `translate(${state.lightbox.panX}px, ${state.lightbox.panY}px) scale(${state.lightbox.zoom})`;
  els.image.style.transform = targetTransform;
  els.image.dataset.lightboxZoom = String(state.lightbox.zoom);
  els.image.dataset.lightboxTargetTransform = targetTransform;
  els.image.dataset.lightboxTargetOrigin = els.image.style.transformOrigin;
  els.image.classList.toggle('is-zoomed', state.lightbox.zoom > 1);
  els.image.classList.toggle('is-dragging', Boolean(state.lightbox.dragging));
}

/**
 * Keeps the zoomed picture covering the frame it fills at fit: no edge is ever pulled inside it.
 * The allowed offset shrinks with the zoom, so zooming out (wheel, double tap or pinch) brings a
 * far-panned picture back gradually and centres it at fit, never leaving an empty overlay.
 */
function clampLightboxPan() {
  const basis = state.lightbox.zoomBasisRect;
  if (!(basis?.width > 0) || !(basis?.height > 0)) return;
  const zoom = Math.max(1, Number(state.lightbox.zoom) || 1);
  const clampAxis = (pan, size, originPercent) => {
    const origin = (size * Number(originPercent ?? 50)) / 100;
    return Math.min(origin * (zoom - 1), Math.max(-(size - origin) * (zoom - 1), Number(pan) || 0));
  };
  state.lightbox.panX = clampAxis(state.lightbox.panX, basis.width, state.lightbox.zoomOriginX);
  state.lightbox.panY = clampAxis(state.lightbox.panY, basis.height, state.lightbox.zoomOriginY);
}

function startLightboxDrag(event) {
  if (state.lightbox.zoom <= 1) return;
  state.lightbox.dragging = true;
  state.lightbox.dragStartX = Number(event.clientX || 0);
  state.lightbox.dragStartY = Number(event.clientY || 0);
  state.lightbox.dragOriginX = Number(state.lightbox.panX || 0);
  state.lightbox.dragOriginY = Number(state.lightbox.panY || 0);
  setLightboxTransform();
}

function updateLightboxDrag(event) {
  if (!state.lightbox.dragging) return;
  state.lightbox.panX = state.lightbox.dragOriginX + (Number(event.clientX || 0) - state.lightbox.dragStartX);
  state.lightbox.panY = state.lightbox.dragOriginY + (Number(event.clientY || 0) - state.lightbox.dragStartY);
  setLightboxTransform();
}

function stopLightboxDrag() {
  if (!state.lightbox.dragging) return;
  state.lightbox.dragging = false;
  setLightboxTransform();
}

function getUtilityModalElements() {
  return {
    overlay: document.getElementById('utility-modal'),
    close: document.getElementById('utility-modal-close'),
    tabs: Array.from(document.querySelectorAll('[data-utility-tab]')),
    sidebarLabel: document.getElementById('utility-sidebar-label'),
    count: document.getElementById('utility-problematic-count'),
    search: document.getElementById('utility-problematic-search'),
    problemFilterButton: document.getElementById('utility-problem-filter-button'),
    problemFilterMenu: document.getElementById('utility-problem-filter-menu'),
    list: document.getElementById('utility-problematic-list'),
    detail: document.getElementById('utility-problematic-detail'),
  };
}

function getRepairConfirmElements() {
  return {
    overlay: document.getElementById('repair-confirm-modal'),
    dialog: document.querySelector('#repair-confirm-modal .confirm-modal-dialog'),
    title: document.getElementById('repair-confirm-title'),
    text: document.getElementById('repair-confirm-text'),
    cancel: document.getElementById('repair-confirm-cancel'),
    accept: document.getElementById('repair-confirm-accept'),
  };
}

function getRepairProgressElements() {
  return {
    overlay: document.getElementById('repair-progress-overlay'),
    title: document.getElementById('repair-progress-title'),
    text: document.getElementById('repair-progress-text'),
  };
}

function getTagEditorElements() {
  return {
    overlay: document.getElementById('tag-editor-modal'),
    subtitle: document.getElementById('tag-editor-subtitle'),
    list: document.getElementById('tag-editor-track-list'),
    form: document.getElementById('tag-editor-form'),
    artwork: document.getElementById('tag-editor-artwork'),
    autoNumberButton: document.getElementById('tag-editor-auto-number'),
    autoNumberStatus: document.getElementById('tag-editor-auto-number-status'),
    albumInput: document.getElementById('tag-editor-album'),
    applyButton: document.querySelector('[data-open-tag-edit-confirm="1"]'),
  };
}

function getNonAlbumModalElements() {
  return {
    overlay: document.getElementById('non-album-modal'),
    header: document.getElementById('non-album-modal-header'),
    table: document.getElementById('non-album-modal-table'),
  };
}

function getTagEditConfirmElements() {
  return {
    overlay: document.getElementById('tag-edit-confirm-modal'),
    nonAlbumWarning: document.getElementById('tag-edit-non-album-warning'),
  };
}

