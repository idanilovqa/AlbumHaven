function ensureAlbumCardContextMenu() {
  let menu = document.getElementById('album-card-context-menu');
  if (menu) return menu;
  menu = document.createElement('div');
  menu.id = 'album-card-context-menu';
  menu.className = 'album-card-context-menu';
  menu.hidden = true;
  menu.innerHTML = '';
  installSendToList(menu, hideAlbumCardContextMenu);
  document.body.appendChild(menu);
  return menu;
}

const POINTER_MENU_EDGE_MARGIN_PX = 8;

// A menu opened at the pointer shows whole inside the area above the persistent player: near the
// bottom (or right) edge it opens above (or left of) the pointer instead, and is clamped on screen.
// Call it once the menu is shown with its final items, so its own size is measured.
// The lowest a pointer menu may reach: the player bar's top, or the window's bottom without one. `rect` (the menu's
// own box) stands in where the window reports no height; a caller without one gets no limit there.
function pointerMenuBottomLimit(rect) {
  const playerTop = document.querySelector?.('[data-shell-slot="bottom_player"]')?.getBoundingClientRect?.().top;
  const viewportBottom = Number(window.innerHeight) || (rect ? rect.bottom : Infinity);
  return Math.min(viewportBottom, Number.isFinite(playerTop) && playerTop > 0 ? playerTop : viewportBottom)
    - POINTER_MENU_EDGE_MARGIN_PX;
}

// Entries added to an open menu make it taller: it moves up by what no longer fits, and stays where it is otherwise.
function refitPointerMenu(menu) {
  const rect = menu.getBoundingClientRect?.();
  if (!rect || typeof window === 'undefined') return;
  const overflow = rect.bottom - pointerMenuBottomLimit(rect);
  if (overflow > 0) menu.style.top = `${Math.max(POINTER_MENU_EDGE_MARGIN_PX, rect.top - overflow)}px`;
}

function placePointerMenu(menu, x, y) {
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
  const rect = menu.getBoundingClientRect?.();
  if (!rect || typeof window === 'undefined') return;
  const bottomLimit = pointerMenuBottomLimit(rect);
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
function recordPointerMenuScrollOrigin(menu, x, y, under = document.elementFromPoint?.(x, y)) {
  const origin = new Map();
  const record = (element) => { if (element) origin.set(element, [element.scrollTop, element.scrollLeft]); };
  for (let element = under; element; element = element.parentElement) record(element);
  record(document.scrollingElement);
  menu.scrollOrigin = origin;
}

function pointerMenuScrolledSinceOpen(menu, event) {
  // A long list in the menu's own second layer scrolls inside it.
  if (menu?.contains?.(event?.target)) return false;
  const target = event?.target === document ? document.scrollingElement : event?.target;
  const origin = menu?.scrollOrigin?.get(target);
  return !origin || origin[0] !== target.scrollTop || origin[1] !== target.scrollLeft;
}

function hideAlbumCardContextMenuOnScroll(event) {
  const menu = document.getElementById('album-card-context-menu');
  // A long menu scrolls inside itself and stays.
  if (menu && !menu.hidden && (menu.contains(event.target) || albumCardContextMenuAwaitsShift(menu)
    || !pointerMenuScrolledSinceOpen(menu, event))) return;
  hideAlbumCardContextMenu();
}

// While the side bar's edge moves, the gallery refits its cards and scrolls to keep its place: those scrolls are the
// page's, not the reader's, and the menu is judged once the gallery has settled.
function albumCardContextMenuAwaitsShift(menu) {
  return Boolean(menu.shiftCheck) || (typeof isArtistTreeShiftUnsettled === 'function' && isArtistTreeShiftUnsettled());
}

// A menu opened at the pointer has no trigger to follow. After a page shift it stays exactly where it is while its
// card is still under the point it was opened at, and closes otherwise: one look, on the frame after the gallery
// has drawn its settled layout, and none with no menu open. It also closes when that layout was put off (the look
// would judge a gallery that moves again later) and when the move left the menu outside the window or over the
// side bar.
function settleAlbumCardContextMenuAfterShift() {
  const menu = document.getElementById('album-card-context-menu');
  if (!menu || menu.hidden || !menu.pointerOrigin || menu.shiftCheck) return;
  menu.shiftCheck = requestAnimationFrame(() => {
    menu.shiftCheck = 0;
    if (menu.hidden || !menu.pointerOrigin) return;
    const [x, y] = menu.pointerOrigin;
    const key = menu.dataset.originCardKey;
    const postponed = typeof isGallerySettlementPostponed === 'function' && isGallerySettlementPostponed();
    const card = !postponed && key && (document.elementsFromPoint?.(x, y) || [])
      .map((element) => element.closest?.('.album-card'))
      .find((owner) => owner?.getAttribute('data-gallery-card-key') === key);
    const box = card && menu.getBoundingClientRect();
    const sideBarRight = card ? document.getElementById('shell-navigation-rail')?.getBoundingClientRect().right || 0 : 0;
    const clear = box && box.left >= sideBarRight && box.top >= 0
      && box.right <= window.innerWidth && box.bottom <= window.innerHeight;
    if (clear) recordPointerMenuScrollOrigin(menu, x, y, card);
    else hideAlbumCardContextMenu();
  });
}

function hideAlbumCardContextMenu() {
  const menu = document.getElementById('album-card-context-menu');
  if (!menu) return;
  menu.hidden = true;
  menu.dataset.albumKey = '';
  menu.dataset.menuKind = '';
  menu.albumContext = null;
  menu.dataset.originCardKey = '';
  menu.scrollOrigin = null;
  menu.pointerOrigin = null;
  if (typeof setAlbumCardSurface === 'function') setAlbumCardSurface('context-menu');
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(menu);
}

// A phone has no right-click menus: its long press offers only "Go to artist".
function hasAlbumCardContextMenu() {
  return !isMobileClient() && !usesMobilePageLayout();
}

// The card the menu was opened from keeps its hover frame while the menu is open: the menu acts on it.
// D2 row 37: a phone's long press offers only "Go to artist", one entry per credited artist in the library
// (the album artist when the credit names one artist). The desktop file and tag actions stay desktop-only.
function buildAlbumGoToArtistItems(album) {
  const credit = Array.isArray(album?.artist_credit_links) ? album.artist_credit_links.filter((part) => part?.artist) : [];
  const albumArtist = String(album?.album_artist || '').trim();
  const artists = credit.length ? credit.map((part) => [part.artist, part.name || part.artist])
    : (albumArtist ? [[albumArtist, String(album.display_artist || albumArtist)]] : []);
  return artists.map(([artist, name]) => `<button type="button" class="album-card-context-menu-item" data-album-card-action="go-to-artist" data-go-to-artist="${escapeHtml(artist)}">Go to artist: ${escapeHtml(name)}</button>`);
}

// `sendEntries`: the album as what "Send to Album Top" sends.
function buildAlbumDesktopMenuItems(album, sendEntries) {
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
  return [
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
    sendToListItemHtml('album-tops', sendEntries),
    // MusicBrainz Info stands last.
    ...(typeof buildAlbumMenuMusicBrainzItems === 'function' ? buildAlbumMenuMusicBrainzItems() : []),
    ...(typeof buildAlbumMenuMusicBrainzInfoItems === 'function' ? buildAlbumMenuMusicBrainzInfoItems(album) : []),
  ];
}

function showAlbumCardContextMenu(x, y, album, card = null) {
  const sendEntries = albumEntries(album);
  const items = hasAlbumCardContextMenu() ? buildAlbumDesktopMenuItems(album, sendEntries) : buildAlbumGoToArtistItems(album);
  if (!items.length) { hideAlbumCardContextMenu(); return; }
  const menu = ensureAlbumCardContextMenu();
  menu.dataset.originCardKey = card?.getAttribute('data-gallery-card-key') || '';
  if (typeof setAlbumCardSurface === 'function') setAlbumCardSurface('context-menu', menu.dataset.originCardKey);
  menu.dataset.albumKey = getAlbumIdentity(album);
  menu.dataset.menuKind = 'album';
  menu.albumContext = album || null;
  menu.sendEntries = sendEntries;
  menu.innerHTML = items.join('');
  recordPointerMenuScrollOrigin(menu, x, y);
  menu.pointerOrigin = [x, y];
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
  document.body.appendChild(menu);
  return menu;
}

// Owner 2026-11-16: right-clicking selected Loose Tracks offers Edit Tags in the album-card menu. Owner 2026-12-28:
// a song in any track table can be sent to a playlist from it.
function ensureLooseTracksContextMenu() {
  let menu = document.getElementById('loose-tracks-context-menu');
  if (menu) return menu;
  menu = document.createElement('div');
  menu.id = 'loose-tracks-context-menu';
  menu.className = 'album-card-context-menu';
  menu.hidden = true;
  installSendToList(menu, hideLooseTracksContextMenu);
  document.body.appendChild(menu);
  return menu;
}

function hideLooseTracksContextMenu(event) {
  const menu = document.getElementById('loose-tracks-context-menu');
  if (!menu || menu.hidden || (event?.type === 'scroll' && !pointerMenuScrolledSinceOpen(menu, event))) return;
  menu.hidden = true;
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(menu);
}

function showLooseTracksContextMenu(event) {
  if (isMobileClient() || usesMobilePageLayout()) return false;
  // A heart whose love differs from Last.fm opens its own note.
  if (event.target?.closest?.('button[data-love-differs]')) return false;
  let rows = [event.target?.closest?.('[data-track-row-path]')];
  let canEdit = false;
  let select = () => {};
  if (!event.target?.closest?.('#track-modal')) {
    // Edit Tags shows in the header only for accounts allowed to edit; the menu follows it.
    canEdit = Boolean(document.querySelector('#non-album-modal [data-open-non-album-tag-editor="1"]'));
    const controller = nonAlbumTrackSelectionController;
    const path = controller?.pathForRow?.(controller.rowFromEvent?.(event));
    if (!path) return false;
    const selected = controller.getSelectedPaths().includes(path) ? controller.getSelectedPaths() : [path];
    rows = selected.map((selectedPath) => controller.rowByPath?.get(selectedPath));
    select = () => controller.sync(selected);
  }
  const entries = songEntriesOfRows(rows);
  const sendItem = sendToListItemHtml('playlists', entries);
  const removeItem = sendItem && !event.target?.closest?.('#track-modal') && openSavedListRef('playlists')
    ? '<button type="button" class="album-card-context-menu-item" data-remove-from-playlist>Remove from Playlist</button>' : '';
  if (!canEdit && !sendItem) return false;
  select();
  const menu = ensureLooseTracksContextMenu();
  menu.sendEntries = entries;
  // The header Edit Tags button's own action, so both open the editor for the same selection.
  menu.innerHTML = `${canEdit ? '<button type="button" class="album-card-context-menu-item" data-open-non-album-tag-editor="1">Edit Tags</button>' : ''}${sendItem}${removeItem}`;
  recordPointerMenuScrollOrigin(menu, event.clientX, event.clientY);
  menu.hidden = false;
  placePointerMenu(menu, event.clientX, event.clientY);
  if (typeof activateTriggerSurface === 'function') activateTriggerSurface(menu, hideLooseTracksContextMenu);
  return true;
}

function hideArtistTreeContextMenu() {
  const menu = document.getElementById('artist-tree-context-menu');
  if (!menu) return;
  menu.hidden = true;
  menu.dataset.artist = '';
  menu.dataset.series = '';
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(menu);
}

// The tree's one context menu, for an artist or (Series tree) a series.
function openTreeContextMenu(x, y, itemsHtml, { artist = '', series = '' } = {}) {
  const menu = ensureArtistTreeContextMenu();
  menu.innerHTML = itemsHtml;
  menu.dataset.artist = String(artist || '');
  menu.dataset.series = String(series || '');
  menu.hidden = false;
  placePointerMenu(menu, x, y);
  if (!state.ui?.artistsDrawerOpen && typeof activateTriggerSurface === 'function') {
    activateTriggerSurface(menu, hideArtistTreeContextMenu);
  }
}

function showArtistTreeContextMenu(x, y, artist) {
  openTreeContextMenu(x, y, '<button type="button" class="album-card-context-menu-item" data-artist-tree-action="scroll-to-artist">Scroll to this artist</button>', { artist });
}

// Right-clicking a series in the Series tree (5B): Series or Featured In,
// its current kind disabled; the MusicBrainz default comes back only after a library owner's choice.
function showSeriesTreeContextMenu(x, y, mbid) {
  const series = (resolveSeriesTreeItems() || []).find((item) => item.mbid === mbid);
  if (!series) return false;
  const choice = (kind, label) => `<button type="button" class="album-card-context-menu-item" data-series-tree-kind="${kind}"${series.kind === kind ? ' disabled aria-disabled="true"' : ''}>${label}</button>`;
  openTreeContextMenu(x, y, choice('series', 'Mark as Series') + choice('featured_in', 'Mark as Featured In')
    + (series.owner_kind ? choice('', 'Use MusicBrainz default') : ''), { series: mbid });
  return true;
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
      subtitle: [item.display_artist || item.album_artist, item.edition].filter(Boolean).join(' · '),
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
    description: `Select the albums that are versions of ${String(album.display_title || album.name || 'this album')}.`,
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

// Interviews are a Loose Tracks category, not a collection, but the Custom Collections tree lists them beside the
// collections and they open the same page (owner 2026-11-21). One reserved key carries them through every place a
// collection page is named (URL, history, tree selection, recounts); these two helpers are its only readers.
const LOOSE_TRACKS_INTERVIEWS_KEY = '@interviews';

// A playlist opens as a page of this table (saved-lists.js), under a reserved page key.
const PLAYLIST_PAGE_PREFIX = '@playlist:';
function playlistPageRef(pageKey) {
  const key = String(pageKey || '');
  return key.startsWith(PLAYLIST_PAGE_PREFIX) ? key.slice(PLAYLIST_PAGE_PREFIX.length) : '';
}

function trackBelongsToLooseTracksPage(track, collectionKey) {
  // A playlist's rows are read for it alone.
  if (playlistPageRef(collectionKey)) return true;
  const exceptionType = String(track?.exception_type || '').trim();
  if (collectionKey === LOOSE_TRACKS_INTERVIEWS_KEY) return exceptionType === 'Interview';
  return exceptionType === 'Custom Collection'
    && String(track?.custom_collection_name || '').trim() === collectionKey;
}

function looseTracksPageTitle(collectionKey) {
  if (playlistPageRef(collectionKey)) return playlistPageTitle(collectionKey);
  return collectionKey === LOOSE_TRACKS_INTERVIEWS_KEY ? 'Interviews' : collectionKey;
}

function getVisibleNonAlbumTracks(options = {}) {
  const view = state.view;
  // Library-wide Loose Tracks never narrow to the open artist: they are the
  // whole library's loose tracks for the active sources (and search, when the
  // search matched loose tracks). The hydrated scope key already encodes both.
  // The side panel's Loose Tracks and collections are their own page: only the search scopes them, never the
  // Artist tree or the gallery's selection and source toggles (owner 2026-11-16). An artist view replaces
  // state.view and its list, so the hydration cache is their first source (owner 2026-11-16: back from an
  // artist, every Loose Tracks item opened empty).
  if (options.libraryWide) {
    const collectionName = String(options.collectionName || '').trim();
    if (playlistPageRef(collectionName)) return openPlaylist(collectionName)?.rows || [];
    // A collection lists from the library-wide rows only once they are all read.
    const pagesFollow = Boolean(collectionName) && libraryLooseTracksIncomplete(view);
    const hydrated = !pagesFollow && (hasHydratedLibraryNonAlbumTracks() || hasPartialLibraryNonAlbumTracks());
    const library = (pagesFollow ? null : currentLibraryLooseTracks(view))
      || (hydrated && Array.isArray(view.library_non_album_tracks) ? view.library_non_album_tracks : null);
    // A collection opened before the library-wide list was read shows the collection's own read.
    const tracks = library || (collectionName && currentCollectionLooseTracks(collectionName, view)) || [];
    return collectionName ? tracks.filter((track) => trackBelongsToLooseTracksPage(track, collectionName)) : tracks;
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
    .replace(/['’]/g, '').replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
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

// The library-wide request is the current browse scope without the open artist or family selection, so
// every artist page shares one library result. A search adds only its query: the server filters the stored
// Loose Tracks list with the Gallery's search rule, never building a search page (owner 2026-11-16: a
// searched collection took 5-7 s per request through the search route). A search's library-wide Loose Tracks
// never depend on the artist the search auto-selects, so the request can start with the search.
function buildLibraryNonAlbumSearchUrl(sourceUrl) {
  const source = new URL(sourceUrl, 'http://localhost');
  return buildLibraryNonAlbumRequestUrl({
    query: source.searchParams.get('q') || '',
    visible_library_categories: source.searchParams.getAll('category'),
    gallery_scope: source.searchParams.get('gallery_scope') || '',
  });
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

// The Loose Tracks list's own revision (the server's loose_track_store.revision, carried by each status poll): it
// moves only when the stored list changes, never for album-only work such as a cover lookup, which moves the
// library's inventory revision several times a second (owner 2026-12-07: an open collection was read again,
// 809 KB each time, on every such move).
function looseTracksListRevision() {
  const revision = state.status?.loose_tracks_revision;
  return typeof revision === 'string' && revision ? revision : null;
}

function buildLibraryNonAlbumRequestUrl(view = state.view || {}, { withQuery = true, collection = '' } = {}) {
  // Loose Tracks alone: the all-artists view-data response also carried the whole gallery
  // (67 MB, minutes cold, on a full library) for a few hundred tracks.
  const url = new URL('/library/loose-tracks', 'http://localhost');
  const query = withQuery ? String(view.query || '').trim() : '';
  if (query) url.searchParams.set('q', query);
  // One collection's page reads only that collection (its own keyed rows), never the whole list.
  if (collection) url.searchParams.set('collection', collection);
  (view.visible_library_categories || []).forEach((category) => url.searchParams.append('category', category));
  if (view.gallery_scope) url.searchParams.set('gallery_scope', view.gallery_scope);
  const revision = looseTracksListRevision();
  if (revision) url.searchParams.set('loose_revision', revision);
  return url;
}

// The scope a library-wide answer was for: the revision it names when that differs from the one asked (the read
// drained marked tracks), so the next status poll naming that revision asks nothing again.
function answeredLooseTracksScopeKey(url, payload) {
  const answered = new URL(url.href);
  const revision = payload?.loose_tracks_revision;
  if (typeof revision === 'string' && revision) answered.searchParams.set('loose_revision', revision);
  return getDeferredNonAlbumScopeKey(answered);
}

function looseTracksScopeMatches(held, scopeKey) {
  return Boolean(held) && (held.key === scopeKey || held.answeredKey === scopeKey);
}

// A collection opened before the library-wide list was read keeps its own read (one per collection at a time).
let libraryNonAlbumCollectionCache = null;
let libraryNonAlbumCollectionRequest = null;

function getLibraryCollectionScopeKey(collectionName, view = state.view || {}) {
  return getDeferredNonAlbumScopeKey(buildLibraryNonAlbumRequestUrl(view, { collection: collectionName }));
}

function currentCollectionLooseTracks(collectionName, view = state.view || {}) {
  const held = libraryNonAlbumCollectionCache;
  if (!held || held.collection !== collectionName) return null;
  // Edits keep it while the list revision moves on (as the library-wide list); a newer read replaces it.
  const listUrl = buildLibraryNonAlbumRequestUrl(view, { collection: collectionName });
  listUrl.searchParams.delete('loose_revision');
  if (held.listKey !== getDeferredNonAlbumScopeKey(listUrl)) return null;
  return held.tracks.filter((track) => trackBelongsToLooseTracksPage(track, collectionName));
}

function hasHydratedCollectionLooseTracks(collectionName, view = state.view || {}) {
  return looseTracksScopeMatches(libraryNonAlbumCollectionCache, getLibraryCollectionScopeKey(collectionName, view));
}

// A tag edit changes the held collection list as it changes the library-wide one.
function updateCollectionLooseTracks(change) {
  if (libraryNonAlbumCollectionCache) {
    libraryNonAlbumCollectionCache = { ...libraryNonAlbumCollectionCache, tracks: change(libraryNonAlbumCollectionCache.tracks) };
  }
}

// Reads one collection's tracks. A store that is still being prepared answers through the library-wide read, which
// owns the preparing states (partial rows, bounded retries).
function hydrateLibraryCollectionTracks(collectionName) {
  const view = state.view || {};
  const url = buildLibraryNonAlbumRequestUrl(view, { collection: collectionName });
  const scopeKey = getDeferredNonAlbumScopeKey(url);
  if (looseTracksScopeMatches(libraryNonAlbumCollectionCache, scopeKey)) {
    return Promise.resolve(currentCollectionLooseTracks(collectionName, view) || []);
  }
  if (libraryNonAlbumCollectionRequest?.key === scopeKey) return libraryNonAlbumCollectionRequest.promise;
  const request = { key: scopeKey, promise: null };
  request.promise = fetchNonAlbumPayload(url).then((payload) => {
    if (payload?.non_album_tracks_deferred || payload?.non_album_tracks_partial) {
      return hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
    }
    const listUrl = new URL(url.href);
    listUrl.searchParams.delete('loose_revision');
    libraryNonAlbumCollectionCache = {
      key: scopeKey,
      answeredKey: answeredLooseTracksScopeKey(url, payload),
      listKey: getDeferredNonAlbumScopeKey(listUrl),
      collection: collectionName,
      tracks: Array.isArray(payload?.library_non_album_tracks) ? payload.library_non_album_tracks : [],
    };
    rerenderOpenLibraryNonAlbumModal();
    return libraryNonAlbumCollectionCache.tracks;
  }).finally(() => {
    if (libraryNonAlbumCollectionRequest === request) libraryNonAlbumCollectionRequest = null;
  });
  libraryNonAlbumCollectionRequest = request;
  return request.promise;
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

// The library-wide Loose Tracks list has one owner, the hydration cache (audit 2026-11-18): tag edits apply to it,
// and the open page and the Custom Collections tree read it. It belongs to the same sources and search whatever
// the inventory revision: a save moves the revision on, and the edited list must stay the one shown.
function getLibraryLooseTracksListKey(view = state.view || {}) {
  const url = buildLibraryNonAlbumRequestUrl(view);
  url.searchParams.delete('loose_revision');
  return getDeferredNonAlbumScopeKey(url);
}

// The library-wide list is current for the scope it was asked for, and for the revision its answer named.
function isLibraryNonAlbumScopeHydrated(view, scopeKey) {
  return Boolean(view.library_non_album_tracks_hydrated_scope)
    && (view.library_non_album_tracks_hydrated_scope === scopeKey
      || view.library_non_album_tracks_answered_scope === scopeKey);
}

// The rows of the library-wide list read so far: the whole list, or its first pages while more follow.
function currentLibraryLooseTracks(view = state.view || {}) {
  if (!libraryNonAlbumHydrationCache) return null;
  return libraryNonAlbumHydrationCache.listKey === getLibraryLooseTracksListKey(view)
    ? libraryNonAlbumHydrationCache.tracks
    : null;
}

// The library-wide list is read a page at a time (owner, 2026-12-08): while pages follow, the held rows are not
// the whole list, so a collection page, the tree's counts and anything else that needs every row reads its own.
function libraryLooseTracksIncomplete(view = state.view || {}) {
  return Boolean(currentLibraryLooseTracks(view) && libraryNonAlbumHydrationCache.after);
}

function completeLibraryLooseTracks(view = state.view || {}) {
  return libraryLooseTracksIncomplete(view) ? null : currentLibraryLooseTracks(view);
}

function replaceCurrentLibraryLooseTracks(tracks, view = state.view || {}) {
  if (libraryNonAlbumHydrationCache?.listKey !== getLibraryLooseTracksListKey(view)) return false;
  libraryNonAlbumHydrationCache = { ...libraryNonAlbumHydrationCache, tracks };
  // An edit made under a search may change rows the kept unsearched list still holds: that list is asked again.
  libraryNonAlbumUnsearchedCache = String(view.query || '').trim() ? null : libraryNonAlbumHydrationCache;
  return true;
}

function hasHydratedLibraryNonAlbumTracks() {
  const view = state.view || {};
  return isLibraryNonAlbumScopeHydrated(view, getLibraryNonAlbumScopeKey(view));
}

// A search that found no loose track, for the scope it asked and for the revision its answer named: a search sent
// before the first status poll asks with no revision, and that poll's revision must not undo it (FTC-TAGS-051).
function isLibraryNonAlbumSearchProbed(view, scopeKey) {
  return Boolean(view.library_non_album_search_probe_scope)
    && (view.library_non_album_search_probe_scope === scopeKey
      || view.library_non_album_search_probe_answered_scope === scopeKey);
}

// A search settled for one Loose Tracks revision is asked once when a status poll names another; the gallery's
// loader would otherwise go back to "Searching" with nothing asking. A search not settled yet has its own read or an
// armed retry, whose bounded wait another ask would start again; an open page asks first
// (syncOpenLooseTracksToInventory). The answer never reopens a page the user closed.
function syncLooseTracksSearchToStatus() {
  const view = state.view || {};
  if (!String(view.query || '').trim() || libraryNonAlbumHydrationRequest || deferredNonAlbumRetries.get('library')?.timer) return;
  if (!view.library_non_album_search_probe_scope && !view.library_non_album_tracks_hydrated_scope) return;
  if (!isLibraryLooseTracksSearchPending(view)) return;
  hydrateLibraryNonAlbumTracks()
    .catch((error) => console.warn('[AlbumHaven][Loose Tracks] Failed to search again after a library change.', error));
}

// A search whose library-wide loose tracks are not known yet: a loose-only match may still open Loose Tracks, so
// the gallery must not say "Nothing found" meanwhile (owner, SEARCH-DURING-SCAN 11-29).
function isLibraryLooseTracksSearchPending(view = state.view || {}) {
  const query = String(view.query || '').trim();
  if (!query) return false;
  const scopeKey = getLibraryNonAlbumScopeKey(view);
  if (!isLibraryNonAlbumScopeHydrated(view, scopeKey)) {
    return !isLibraryNonAlbumSearchProbed(view, scopeKey)
      // A wait for a store still being prepared that ran out settles the search as well.
      && !libraryNonAlbumWaitExhausted();
  }
  // A loose-only match whose page the best-collection choice still has to open (openBestCustomCollectionForSearch
  // settles the loader once it has chosen) is still searching too (FTC-LOOSE-OWNER-003).
  return state.ui?.customCollectionSearchAutoOpenQuery === query && hasNonAlbumSearchMatches({ libraryWide: true });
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
    repaintNonAlbumPage(libraryWide);
  }
}

// A watched change (owner LIB-011: a loose track deleted on disk) moves the Loose Tracks list's own revision, so
// the open library-wide page no longer holds its current scope: it asks once for it and repaints, with no reload.
// Album-only work (cover lookups) moves only the inventory revision and asks nothing (owner 2026-12-07).
function syncOpenLooseTracksToInventory() {
  const { overlay } = getNonAlbumModalElements();
  if (!overlay || overlay.hidden || state.ui?.nonAlbumLibraryWide !== true) return;
  if (looseTracksPreparationPercent() !== null || libraryNonAlbumHydrationRequest || deferredNonAlbumRetries.has('library')) return;
  const view = state.view || {};
  const collectionName = String(state.ui?.nonAlbumCollectionName || '').trim();
  if (playlistPageRef(collectionName)) return;
  if (collectionName && !completeLibraryLooseTracks(view) && libraryNonAlbumCollectionCache?.collection === collectionName) {
    // The open collection was read on its own: only it is asked again.
    if (libraryNonAlbumCollectionRequest || hasHydratedCollectionLooseTracks(collectionName, view)) return;
    hydrateLibraryCollectionTracks(collectionName)
      .catch((error) => console.warn('[AlbumHaven][Loose Tracks] Failed to refresh after a library change.', error));
    return;
  }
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
    repaintNonAlbumPage();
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

// A repaint keeps the open page (its scope, collection and navigation source) and never moves the navigation.
function repaintNonAlbumPage(libraryWide = state.ui?.nonAlbumLibraryWide === true) {
  openNonAlbumModal({
    libraryWide,
    collectionName: libraryWide ? state.ui?.nonAlbumCollectionName || '' : '',
    navigationSource: state.ui?.nonAlbumNavigationSource,
    syncNavigation: false,
  });
}

function rerenderOpenLibraryNonAlbumModal() {
  const overlay = getNonAlbumModalElements().overlay;
  if (overlay && !overlay.hidden && state.ui?.nonAlbumLibraryWide) repaintNonAlbumPage(true);
}

// Owner (11-29): a search whose only matches are loose tracks opens Loose Tracks by itself, at the matching rows,
// which carry the album tables' search-match highlight. Once per search; a search with albums opens nothing.
// A search that showed albums stays that search: when a save then leaves it only loose tracks, nothing opens.
// Only the search submitted on this page decides (state.ui.looseOnlySearchSubmittedQuery): a reload, direct load
// or Back/Forward restores its search results and never opens Loose Tracks (owner 2026-12-11, Sandbox1).
let looseOnlySearchOpened = '';
let looseOnlySearchWithAlbums = '';
function openLooseTracksForLooseOnlySearch(matched = true) {
  const view = state.view || {};
  const query = String(view.query || '').trim();
  if (!query || state.ui?.looseOnlySearchSubmittedQuery !== query) return;
  const search = `${Number(state.ui?.gallerySearchGeneration || 0)}:${query}`;
  if (Number(view.album_count) > 0 || (view.artist_groups || []).some((group) => group?.albums?.length)) {
    looseOnlySearchWithAlbums = search;
    return;
  }
  // Once per search, not per scope: a re-read after the list's revision moves never reopens a page the user closed.
  if (!matched || looseOnlySearchWithAlbums === search || looseOnlySearchOpened === search) return;
  // Owner 2026-11-18: the search's best collection opens once its catalog is in (openBestCustomCollectionForSearch,
  // which brings the match into view), and a page that choice opened stays: All Loose Tracks never replaces it.
  if (state.ui?.customCollectionSearchAutoOpenQuery === query) return;
  looseOnlySearchOpened = search;
  const overlay = getNonAlbumModalElements().overlay;
  if (!overlay || overlay.hidden || !state.ui?.nonAlbumLibraryWide) openLooseTracksPage();
  return revealLooseTracksSearchMatch();
}

function revealLooseTracksSearchMatch() {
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
let libraryNonAlbumHydrationCache = null;
// The whole library-wide list, kept while a search shows its matches: clearing the search on Loose Tracks shows every
// row at once instead of placeholder rows while the list is read again (owner COLL-SEARCH-CLEAR-01, 2026-12-05).
// Its key names the Loose Tracks list's revision, so a change of that list since it was read asks again.
let libraryNonAlbumUnsearchedCache = null;

function getDeferredNonAlbumScopeKey(url) {
  const entries = Array.from(url.searchParams.entries()).sort(([leftKey, leftValue], [rightKey, rightValue]) => (
    leftKey.localeCompare(rightKey) || leftValue.localeCompare(rightValue)
  ));
  const query = entries
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(value)}`)
    .join('&');
  return `${url.pathname}${query ? `?${query}` : ''}`;
}

function needsNonAlbumHydration(options = {}) {
  if (options.libraryWide === true) return !hasHydratedLibraryNonAlbumTracks() && !hasPartialLibraryNonAlbumTracks();
  return Boolean(state.view?.non_album_tracks_deferred);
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
  // While the one-time build runs on an open page, the status poll owns the next ask: the page asks once when
  // the build is done (syncLooseTracksPreparationNote), never on this back-off.
  const { overlay } = getNonAlbumModalElements();
  if (looseTracksPreparationPercent() !== null && overlay && !overlay.hidden) {
    deferredNonAlbumRetries.delete(kind);
    return;
  }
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
  if (typeof rememberSearchHighlights === 'function') rememberSearchHighlights(payload?.search_highlights);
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
          console.warn('[AlbumHaven][Loose Tracks] Failed to retry a deferred list.', error);
        }),
      );
    }
  });
  artistNonAlbumAvailabilityRequest = request;
  return request.promise;
}

function hydrateLibraryNonAlbumTracks({ resolveLibrary = false } = {}) {
  const view = state.view || {};
  const scopeKey = getLibraryNonAlbumScopeKey(view);
  if (isLibraryNonAlbumScopeHydrated(view, scopeKey)) {
    const cached = looseTracksScopeMatches(libraryNonAlbumHydrationCache, scopeKey) ? libraryNonAlbumHydrationCache : null;
    const tracks = view.library_non_album_tracks?.length
      ? view.library_non_album_tracks
      : cached?.tracks || view.library_non_album_tracks || [];
    view.library_non_album_tracks = tracks;
    if (cached) view.library_non_album_tracks_search_matched = cached.searchMatched;
    return Promise.resolve(tracks);
  }
  // A search that found no loose tracks only resolves the whole library when
  // Loose Tracks is actually opened; the search indicator never pays for it.
  if (!resolveLibrary && isLibraryNonAlbumSearchProbed(view, scopeKey)) return Promise.resolve([]);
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
    const probed = isLibraryNonAlbumSearchProbed(view, scopeKey)
      || (searching && view.library_non_album_search_match === false);
    const kept = !searching && looseTracksScopeMatches(libraryNonAlbumUnsearchedCache, scopeKey)
      ? libraryNonAlbumUnsearchedCache : null;
    const requestUrl = buildLibraryNonAlbumRequestUrl(view);
    const payload = probed ? null
      : kept ? { library_non_album_tracks: kept.tracks, loose_tracks_page: { after: kept.after },
        loose_tracks_totals: kept.totals }
      : await fetchLibraryNonAlbumPayload(withShownLooseTracksPages(requestUrl, view));
    let tracks = libraryTracks(payload);
    const searchMatched = searching && tracks.length > 0;
    // The revision the answer names (a read that drained marked tracks answers for the list after the drain).
    const answeredKey = kept ? kept.answeredKey : answeredLooseTracksScopeKey(requestUrl, payload);
    const currentKey = getLibraryNonAlbumScopeKey(state.view || {});
    if (currentKey !== scopeKey && currentKey !== answeredKey) return askCurrentScope();
    if (payload?.non_album_tracks_deferred) {
      request.deferred = true;
      return tracks;
    }
    if (payload?.non_album_tracks_partial) {
      // Shown now; the same bounded back-off keeps asking until more rows or the ready list replace them.
      state.view.library_non_album_tracks = tracks;
      state.view.library_non_album_tracks_partial_scope = scopeKey;
      // The list's count so far, from the server's tallies: the header never counts only the rows of this page.
      state.view.library_non_album_tracks_partial_totals = payload?.loose_tracks_totals || null;
      request.deferred = true;
      if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
      rerenderOpenLibraryNonAlbumModal();
      return tracks;
    }
    if (searching && !searchMatched) {
      openLooseTracksForLooseOnlySearch(false);
      state.view.library_non_album_search_probe_scope = scopeKey;
      state.view.library_non_album_search_probe_answered_scope = answeredKey;
      // The read's answer replaces the search answer's; only a search answer says false.
      state.view.library_non_album_search_match = null;
      // The search is settled: an empty gallery may now say "Nothing found".
      renderLooseTracksSearchSettled();
      if (!resolveLibrary) {
        if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
        return [];
      }
      // A search that matched no loose track lists none, as the tree's 0 says (owner 2026-11-21: the page showed every
      // loose track while the tree said 0). It used to fall back to the whole library.
    }
    state.view.library_non_album_tracks = tracks;
    state.view.library_non_album_tracks_search_matched = searchMatched;
    state.view.library_non_album_tracks_hydrated_scope = scopeKey;
    state.view.library_non_album_tracks_answered_scope = answeredKey;
    delete state.view.library_non_album_tracks_partial_scope;
    delete state.view.library_non_album_tracks_partial_totals;
    libraryNonAlbumHydrationCache = {
      key: scopeKey, answeredKey, listKey: getLibraryLooseTracksListKey(state.view || {}), tracks, searchMatched,
      // Where the next page starts while more follow, and the whole list's counts.
      after: payload?.loose_tracks_page?.after || null,
      totals: payload?.loose_tracks_totals || null,
    };
    if (!searching) libraryNonAlbumUnsearchedCache = libraryNonAlbumHydrationCache;
    settleDeferredNonAlbumRetry('library');
    if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
    rerenderOpenLibraryNonAlbumModal();
    if (searchMatched) openLooseTracksForLooseOnlySearch();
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
          console.warn('[AlbumHaven][Loose Tracks] Failed to retry a deferred list.', error);
        }),
      );
    }
  });
  libraryNonAlbumHydrationRequest = request;
  return request.promise;
}

// The tracks one page of the library-wide list holds (the server's loose_track_store.PAGE_SIZE), and the most one
// read may ask for (its MAX_NON_ALBUM_CANDIDATE_LIMIT).
const LOOSE_TRACKS_PAGE_ROWS = 200;
const LOOSE_TRACKS_MAX_PAGE_ROWS = 5000;

// An open list read again (its revision moved) asks for every row it already shows, so it keeps its place.
function withShownLooseTracksPages(url, view = state.view || {}) {
  const shown = currentLibraryLooseTracks(view)?.length || 0;
  if (shown <= LOOSE_TRACKS_PAGE_ROWS || String(view.query || '').trim()) return url;
  const sized = new URL(url.href);
  sized.searchParams.set('page_size', String(Math.min(shown, LOOSE_TRACKS_MAX_PAGE_ROWS)));
  return sized;
}

let libraryLooseTracksPageRequest = null;

// The next page of the library-wide list (owner, 2026-12-08), added to the held rows and to the open page. One
// request per page; nothing once every page is read. `through` (a track's path) makes it reach that track in whole
// pages, so a cleared search's found track further down arrives in one read (LOOSE-SEARCH-CLEAR-01).
function loadNextLibraryLooseTracksPage({ through = '' } = {}) {
  const view = state.view || {};
  const held = libraryNonAlbumHydrationCache;
  if (!libraryLooseTracksIncomplete(view)) return Promise.resolve([]);
  const asked = libraryLooseTracksPageRequest;
  if (asked?.after === held.after) {
    // A plain page already asked from here lands first; the read through the track follows unless it brought it.
    return !through || asked.through === through ? asked.promise : asked.promise.then((tracks) => (
      state.ui?.looseTracksPendingFound === through && !tracks.some((track) => track?.path === through)
        ? loadNextLibraryLooseTracksPage({ through }) : []));
  }
  const url = buildLibraryNonAlbumRequestUrl(view);
  url.searchParams.set('after', held.after);
  if (through) url.searchParams.set('through', through);
  const request = { after: held.after, through, promise: null };
  request.promise = fetchNonAlbumPayload(url).then((payload) => {
    const current = libraryNonAlbumHydrationCache;
    // A newer read (the list changed, or another source or search) replaced the rows this page continues.
    if (!current || current.key !== held.key || current.after !== request.after) return [];
    const tracks = Array.isArray(payload?.library_non_album_tracks) ? payload.library_non_album_tracks : [];
    libraryNonAlbumHydrationCache = {
      ...current,
      tracks: [...current.tracks, ...tracks],
      after: payload?.loose_tracks_page?.after || null,
      totals: payload?.loose_tracks_totals || current.totals,
    };
    if (libraryNonAlbumUnsearchedCache === current) libraryNonAlbumUnsearchedCache = libraryNonAlbumHydrationCache;
    state.view.library_non_album_tracks = libraryNonAlbumHydrationCache.tracks;
    appendLooseTracksPageRows(tracks);
    return tracks;
  }).finally(() => {
    if (libraryLooseTracksPageRequest === request) libraryLooseTracksPageRequest = null;
  });
  libraryLooseTracksPageRequest = request;
  return request.promise;
}

// The open library-wide page's sections, planned from the whole list's counts while pages follow: where each
// section's rows are numbered from, and how many of them the page shows.
let looseTracksOpenPages = null;

function appendLooseTracksPageRows(tracks) {
  const open = looseTracksOpenPages;
  const { overlay, table } = getNonAlbumModalElements();
  if (!open || !table || overlay?.hidden || table.dataset.enhancementRevision !== open.revision) return;
  const bySection = new Map();
  tracks.forEach((track) => {
    // A section the counts did not name (an edit still being saved) shows with the next full redraw.
    const groupIndex = open.groupIndexes.get(looseTrackSectionKey(track));
    if (groupIndex === undefined) return;
    if (!bySection.has(groupIndex)) bySection.set(groupIndex, []);
    bySection.get(groupIndex).push(track);
  });
  const chunks = [];
  [...bySection.keys()].sort((left, right) => left - right).forEach((groupIndex) => {
    const items = bySection.get(groupIndex);
    for (let offset = 0; offset < items.length; offset += LOOSE_TRACKS_ROWS_PER_CHUNK) {
      const rowOffset = open.shown[groupIndex];
      const chunk = items.slice(offset, offset + LOOSE_TRACKS_ROWS_PER_CHUNK);
      chunks.push({ groupIndex, items: chunk, startingIndex: open.starts[groupIndex] + rowOffset, rowOffset });
      open.shown[groupIndex] += chunk.length;
    }
  });
  const settled = () => {
    nonAlbumTrackSelectionController?.refreshRows?.();
    if (claimPendingLooseTracksFound()) flashLooseTracksFoundRow();
    observeLooseTracksPageEnd(table);
  };
  if (!chunks.length) {
    settled();
    return;
  }
  appendNonAlbumTrackChunks(table, open.plan, chunks, {
    current: () => looseTracksOpenPages === open,
    done: settled,
    stopped: () => {},
  });
}

// The open page asks for the next page when its last row comes within a screen of view.
let looseTracksPageEndObserver = null;

function observeLooseTracksPageEnd(table) {
  looseTracksPageEndObserver?.disconnect();
  looseTracksPageEndObserver = null;
  const open = looseTracksOpenPages;
  if (!open || !libraryLooseTracksIncomplete() || typeof IntersectionObserver !== 'function') return;
  const lastGroup = open.shown.reduce((last, shown, groupIndex) => (shown ? groupIndex : last), -1);
  const last = lastGroup < 0 ? null : table.querySelector(
    `[id="${open.plan.config.idPrefix}-tracks-${lastGroup + 1}"] .compact-data-table-body`,
  )?.lastElementChild;
  if (!last) return;
  const observer = new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return;
    observer.disconnect();
    if (looseTracksPageEndObserver === observer) looseTracksPageEndObserver = null;
    loadNextLibraryLooseTracksPage()
      .catch((error) => console.warn('[AlbumHaven][Loose Tracks] Failed to read the next page.', error));
  }, { rootMargin: '0px 0px 600px 0px' });
  observer.observe(last);
  looseTracksPageEndObserver = observer;
}

function stopLooseTracksPages() {
  looseTracksPageEndObserver?.disconnect();
  looseTracksPageEndObserver = null;
  looseTracksOpenPages = null;
}

async function hydrateDeferredNonAlbumTracks(options = {}) {
  if (options.libraryWide === true) {
    // A collection page reads its own collection unless the library-wide list is already held (owner 2026-12-07:
    // opening one collection read every loose track of the library, 809 KB, before showing a row).
    const collectionName = String(options.collectionName || '').trim();
    if (playlistPageRef(collectionName)) {
      const current = state.player?.current;
      // A page opened at the playing song reaches it.
      const through = state.ui.looseTracksPendingFound && state.ui.looseTracksPendingFound === current?.path ? current.path : '';
      return readOpeningPlaylist(collectionName, through);
    }
    if (collectionName && !String(state.view?.query || '').trim() && !completeLibraryLooseTracks()
        && !hasPartialLibraryNonAlbumTracks()) {
      return hydrateLibraryCollectionTracks(collectionName);
    }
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

function buildNonAlbumTrackRowsMarkup(items, startingIndex, problematicIndex = buildProblematicAlbumTrackPathIndex(), { songColumns = false } = {}) {
  const playback = getPlayerPlaybackSnapshot();
  return items.map((item, offset) => {
    const rowIndex = startingIndex + offset + 1;
    const duration = formatTrackDuration(item.duration_seconds);
    const trackPath = String(item.path || '');
    const mediaRef = String(item.media_ref || item.mediaRef || '');
    // A playlist's song from a CUE sheet has no file of its own.
    const cueSegmentRef = String(item.cue_segment_ref || '');
    const isCurrentTrack = String(state.player.current?.path || '') === (trackPath || mediaRef || cueSegmentRef);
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
      mediaRef,
      cueSegmentRef,
      playbackRef: String(item.playback_ref || item.playbackRef || ''),
      playbackRefExpiresAt: String(item.playback_ref_expires_at || item.playbackRefExpiresAt || ''),
      trackId: String(item.track_id || ''),
      fileFormat: String(item.file_format || ''),
      sampleRate: Number(item.sample_rate) || 0,
      // Loose Tracks rows lead with the title, with its Latin form and its translation when the server sends them
      // (as for Album Details); artist and year share the quieter line under them.
      title,
      titleTransliteration: String(item.title_transliteration || ''),
      titleTransliterationLanguage: String(item.title_transliteration_language || ''),
      titleTranslation: String(item.title_translation || ''),
      playbackTitle: title,
      artist: String(item.artist || ''),
      albumArtist: String(item.album_artist || ''),
      // Loose tracks are on no album; a playlist's songs name theirs.
      album: songColumns ? String(item.album || '') : '',
      coverRef: songColumns ? String(item.cover_ref || '') : '',
      durationSeconds: Number(item.duration_seconds) || 0,
      duration,
      originalDuration: duration,
      trackNumber: rowIndex,
      secondaryArtist: [knownArtist, !songColumns && yearLabel !== 'Unknown' && yearLabel].filter(Boolean).join(' • '),
      year: item.year || '',
      trackPreference: noteTrackPreference(trackPath || mediaRef || cueSegmentRef, item, mediaRef),
      trackStats: item.track_stats || (
        item.track_scrobble_count === null || item.track_scrobble_count === undefined
          ? {}
          : { scrobble_count: item.track_scrobble_count }
      ),
      trackPopularity: item.track_popularity || {},
      foobarTaste: item.foobar_taste || null,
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
    preferences: true,
    idPrefix: 'loose-track-loading',
    density: 'default',
  });
}

function buildNonAlbumTrackSectionsMarkup(items, options = {}) {
  return planNonAlbumTrackSections(items, options).html;
}

// Up to this many rows paint with the page; the rest follow this many per frame, so a library-wide list of
// ~1,000 rows never builds and lays out in one frozen task (FTC-LOOSE-PERF-001P). Sections, counts and
// totals are whole from the first paint; only rows arrive later.
const LOOSE_TRACKS_ROWS_PER_CHUNK = 100;

// A loose track's exception, as its section names it.
function looseTrackExceptionType(item) {
  return String(
    Object.prototype.hasOwnProperty.call(item || {}, 'exception_type')
      ? item.exception_type
      : item?.reason_label || '',
  ).trim();
}

// The section a loose track is listed in: its exception, and a custom collection's name.
function looseTrackSectionKey(item) {
  const type = looseTrackExceptionType(item);
  const name = type === 'Custom Collection' ? String(item?.custom_collection_name || '').trim() : '';
  return `${type}\u0000${name}`;
}

// AlbumTrackTable plan for Loose Tracks: one group per exception section, or one unlabelled group for a
// collection page. While the library-wide list's pages follow, `totals` (the server's whole-list counts) names
// every section, its count and length, and where its rows are numbered from; later pages add rows to them.
function planNonAlbumTrackSections(items, { firstRows = Infinity, collectionName = '', totals = null } = {}) {
  const collectionKey = String(collectionName || '').trim();
  const visibleItems = collectionKey
    ? items.filter((item) => trackBelongsToLooseTracksPage(item, collectionKey))
    : items;
  const songColumns = Boolean(playlistPageRef(collectionKey));
  const paged = !collectionKey && Array.isArray(totals?.sections);
  const counted = new Map(paged ? totals.sections.map((section) => [
    looseTrackSectionKey(section), section,
  ]) : []);
  const knownTypes = new Set(['Non-album rarity', 'Interview', '']);
  const dynamicDefinitions = [];
  const seenDynamicKeys = new Set();
  // In the server's section order while pages follow (its list order), else as the rows name them.
  [...(paged ? totals.sections : []), ...visibleItems].forEach((item) => {
    const type = looseTrackExceptionType(item);
    if (knownTypes.has(type)) return;
    const key = looseTrackSectionKey(item);
    if (seenDynamicKeys.has(key)) return;
    seenDynamicKeys.add(key);
    const name = key.slice(type.length + 1);
    dynamicDefinitions.push({
      key: `custom-${dynamicDefinitions.length + 1}`,
      title: name ? `${type} — ${name}` : type,
      exceptionType: type,
      collectionName: name,
    });
  });
  const sectionDefinitions = [
    { key: 'non-album-rarity', title: 'Non-album rarity', exceptionType: 'Non-album rarity' },
    { key: 'interview', title: 'Interviews', exceptionType: 'Interview' },
    ...dynamicDefinitions,
    { key: 'other', title: 'Other', exceptionType: '' },
  ];
  const sections = collectionKey
    ? [{ key: 'custom-collection', title: '', items: visibleItems }]
    : sectionDefinitions.map((section) => {
      const matchKey = `${section.exceptionType}\u0000${section.collectionName || ''}`;
      return {
        ...section,
        matchKey,
        whole: counted.get(matchKey) || null,
        items: visibleItems.filter((item) => looseTrackSectionKey(item) === matchKey),
      };
    });
  let runningIndex = 0;
  let rowsLeft = firstRows;
  const later = [];
  const problematicIndex = buildProblematicAlbumTrackPathIndex();
  const pages = { groupIndexes: new Map(), starts: [], shown: [] };
  const groups = sections.map((section) => {
    const sectionItems = section.items;
    const count = section.whole ? Number(section.whole.track_count) || 0 : sectionItems.length;
    if (!sectionItems.length && !count) return null;
    const shown = Math.max(0, Math.min(sectionItems.length, rowsLeft));
    rowsLeft -= shown;
    const tracks = buildNonAlbumTrackRowsMarkup(sectionItems.slice(0, shown), runningIndex, problematicIndex, { songColumns });
    for (let offset = shown; offset < sectionItems.length; offset += LOOSE_TRACKS_ROWS_PER_CHUNK) {
      later.push({ section: section.key, items: sectionItems.slice(offset, offset + LOOSE_TRACKS_ROWS_PER_CHUNK),
        startingIndex: runningIndex + offset, rowOffset: offset });
    }
    pages.groupIndexes.set(section.matchKey, pages.starts.length);
    pages.starts.push(runningIndex);
    pages.shown.push(sectionItems.length);
    runningIndex += Math.max(count, sectionItems.length);
    if (collectionKey) return { discLabel: '', sectionKey: section.key, tracks };
    const sectionSeconds = section.whole
      ? Number(section.whole.duration_seconds) || 0
      : sectionItems.reduce((sum, item) => sum + (Number(item?.duration_seconds) || 0), 0);
    return {
      discLabel: section.title,
      sectionKey: section.key,
      tracks,
      countLabel: formatLooseTrackCount(count),
      lengthDisplay: formatAlbumDuration(sectionSeconds),
    };
  }).filter(Boolean);
  const playlistSeconds = songColumns ? openPlaylist(collectionKey)?.seconds : undefined;
  const totalSeconds = paged || playlistSeconds !== undefined
    ? Number(paged ? totals.duration_seconds : playlistSeconds) || 0
    : visibleItems.reduce((sum, item) => sum + (Number(item?.duration_seconds) || 0), 0);
  const groupIndexes = new Map(groups.map((group, index) => [group.sectionKey, index]));
  // Decided over every row, so rows appended later fit the columns the first paint drew; while pages follow,
  // the rows not read yet may need it, so the slot is kept.
  const problemColumn = paged
    || visibleItems.some((item) => Boolean(problematicIndex.get(String(item?.path || '')) || item?.is_problematic));
  const config = {
    groups,
    problemColumn,
    // The server sends display paths only to viewers allowed to read library paths.
    showPath: visibleItems.some((item) => String(item?.display_path || '').trim()),
    forceGroupLabels: !collectionKey,
    collapsibleGroups: !collectionKey,
    ariaLabel: looseTracksPageTitle(collectionKey) || 'Loose tracks',
    idPrefix: 'loose-track-table',
    density: 'default',
    mobile: 'grouped',
    mobileColumns: 'var(--album-track-preference-columns)',
    preferences: true,
    songColumns,
    movable: songColumns && savedListAllowed('playlists', 'items.manage'),
    totalLength: formatAlbumDuration(totalSeconds),
    playingAnimation: document.documentElement?.getAttribute('data-album-playing-row-animation') !== 'disabled',
  };
  return {
    html: buildAlbumTrackTableHtml(config),
    config,
    problematicIndex,
    later: later.map(({ section, ...chunk }) => ({ ...chunk, groupIndex: groupIndexes.get(section) })),
    pages: paged ? pages : null,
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
    tracks: buildNonAlbumTrackRowsMarkup(chunk.items, chunk.startingIndex, plan.problematicIndex, plan.config),
    rowOffset: chunk.rowOffset,
  }));
  return true;
}

// Adds rows a chunk per animation frame, in list order, while the page that planned them is current: a long
// list's rows after its first paint, and each later page's (FTC-LOOSE-PERF-001P). Then `done`, or `stopped`
// once the page is no longer the one shown.
function appendNonAlbumTrackChunks(table, plan, chunks, { current, done, stopped }) {
  const appendLater = (index) => scheduleBrowserAnimationFrame(() => {
    if (!current() || !appendNonAlbumTrackChunk(table, plan, chunks[index])) {
      stopped();
      return;
    }
    attachSharedPlayer();
    if (index + 1 < chunks.length) appendLater(index + 1);
    else done();
  });
  appendLater(0);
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


function buildCustomCollectionArtworkMarkup(collectionName, artwork = null) {
  const name = String(collectionName || '').trim();
  const label = `${name || 'Custom collection'} artwork`;
  if (String(artwork?.image_url || '').trim()) {
    // Owner 2026-11-17: a collection's cover opens full size in the same lightbox as an album cover.
    return buildAlbumArtboxHtml({
      state: 'ready',
      label,
      coverHtml: `<button class="track-modal-cover-button" type="button" data-open-lightbox="1" data-cover-src="${escapeHtml(artwork.image_url)}" data-cover-alt="${escapeHtml(label)}" aria-label="${escapeHtml(`Enlarge ${label}`)}"><img src="${escapeHtml(artwork.image_url)}" alt="${escapeHtml(label)}"></button>`,
      overlayHtml: ButtonComponent.renderActionButton({
        ariaLabel: `Edit ${label}`,
        title: `Edit ${label}`,
        icon: 'edit',
        className: 'custom-collection-detail__edit-art',
        presentation: 'bare',
        attributes: { 'data-edit-custom-collection-artwork': name },
      }),
    });
  }
  return buildAlbumArtboxHtml({
    state: 'add',
    label,
    addLabel: 'Add art',
    addAttributes: { 'data-choose-custom-collection-artwork': name },
    actionHtml: `<input type="file" accept="image/*" hidden data-custom-collection-artwork-input="${escapeHtml(name)}">`,
  });
}

function buildCustomCollectionHeaderArtworkMarkup(collectionName, artwork = null) {
  const name = String(collectionName || '').trim();
  const hasArtwork = Boolean(String(artwork?.image_url || '').trim());
  return `<span class="custom-collection-header-art gallery-bar__leading" data-custom-collection-header-art="${escapeHtml(name)}"${hasArtwork ? ' hidden' : ''}>${hasArtwork ? '' : buildCustomCollectionArtworkMarkup(name)}</span>`;
}

function buildCustomCollectionDetailMarkup(items, collectionName, artwork = null, { tracksHtml = '' } = {}) {
  const name = String(collectionName || '').trim();
  const hasArtwork = Boolean(String(artwork?.image_url || '').trim());
  const artbox = hasArtwork ? buildCustomCollectionArtworkMarkup(name, artwork) : '';
  const tracks = tracksHtml || (items.length
    ? buildNonAlbumTrackSectionsMarkup(items, { collectionName: name })
    : '<div class="utility-empty-state">No tracks are assigned to this collection.</div>');
  return `<div class="custom-collection-detail track-modal-body"><div class="custom-collection-detail__art track-modal-cover"${hasArtwork ? '' : ' hidden'}>${artbox}</div><div class="custom-collection-detail__tracks track-modal-main">${tracks}</div></div>`;
}

let customCollectionArtworkRequest = 0;

function renderCurrentCustomCollectionArtwork(collectionName) {
  const name = String(collectionName || '').trim();
  if (String(state.ui?.nonAlbumCollectionName || '').trim() !== name) return;
  const artwork = state.ui.customCollectionArtworkByName?.[name] || null;
  const hasArtwork = Boolean(String(artwork?.image_url || '').trim());
  const host = document.querySelector?.('.custom-collection-detail__art');
  if (host) {
    host.hidden = !hasArtwork;
    host.innerHTML = hasArtwork ? buildCustomCollectionArtworkMarkup(name, artwork) : '';
  }
  const headerArt = document.querySelector?.('.non-album-modal-header .custom-collection-header-art');
  if (headerArt) {
    headerArt.hidden = hasArtwork;
    headerArt.innerHTML = hasArtwork ? '' : buildCustomCollectionArtworkMarkup(name);
  }
  if (typeof scheduleMobileAlbumThumbnail === 'function') scheduleMobileAlbumThumbnail();
}

async function fetchCustomCollectionArtwork(name) {
  const response = await fetch(
    `/api/custom-collections/artwork?collection_name=${encodeURIComponent(name)}`,
    { headers: { Accept: 'application/json' } },
  );
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) throw new Error(data.error || 'Unable to load collection artwork.');
  state.ui.customCollectionArtworkByName ||= {};
  state.ui.customCollectionArtworkByName[name] = data.artwork || null;
  return data.artwork || null;
}

async function loadCustomCollectionArtwork(collectionName) {
  const name = String(collectionName || '').trim();
  if (playlistPageRef(name)) return null;
  if (!name) return null;
  const request = ++customCollectionArtworkRequest;
  const artwork = await fetchCustomCollectionArtwork(name);
  if (request === customCollectionArtworkRequest) renderCurrentCustomCollectionArtwork(name);
  return artwork;
}

// Owner 2026-11-16: a collection with artwork must open with its big artbox already in place, not a small
// placeholder that is replaced after the page shifts. The tree knows every collection name, so their artwork
// (and its image) loads in the background before any is opened.
const CUSTOM_COLLECTION_ARTWORK_PREFETCH_LIMIT = 50;

async function prefetchCustomCollectionArtwork(names) {
  for (const name of (Array.isArray(names) ? names : []).slice(0, CUSTOM_COLLECTION_ARTWORK_PREFETCH_LIMIT)) {
    if (!name || Object.prototype.hasOwnProperty.call(state.ui.customCollectionArtworkByName || {}, name)) continue;
    try {
      const artwork = await fetchCustomCollectionArtwork(name);
      if (artwork?.image_url && typeof Image === 'function') new Image().src = artwork.image_url;
    } catch {
      // The page loads the artwork itself when the collection opens.
    }
  }
}

async function saveCustomCollectionArtworkFile(collectionName, file) {
  const name = String(collectionName || '').trim();
  if (!name || !file) return null;
  const dataUrl = await fileToDataUrl(file);
  const response = await fetch('/api/custom-collections/artwork', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      collection_name: name,
      data_url: dataUrl,
      filename: String(file.name || 'collection-cover.jpg'),
    }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) throw new Error(data.error || 'Unable to save collection artwork.');
  state.ui.customCollectionArtworkByName ||= {};
  state.ui.customCollectionArtworkByName[name] = data.artwork || null;
  renderCurrentCustomCollectionArtwork(name);
  return data.artwork || null;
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
  const albumName = String(album?.display_title || album?.name || 'this album').trim() || 'this album';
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

var nonAlbumTrackSelectionController = null;

function installNonAlbumTrackSelection(els) {
  nonAlbumTrackSelectionController?.destroy?.();
  nonAlbumTrackSelectionController = null;
  if (typeof TrackSelectionController !== 'function' || !els?.table) return;
  const statusContainer = els.header?.querySelector?.('[data-non-album-selection-status]');
  const status = statusContainer?.querySelector?.('[data-non-album-selection-count]')
    || els.header?.querySelector?.('[data-non-album-selection-count]');
  const editButton = els.header?.querySelector?.('[data-open-non-album-tag-editor="1"]');
  const updateSelectionCount = (count) => {
    if (status) status.textContent = count ? `${count} selected` : '';
    if (statusContainer) statusContainer.hidden = count === 0;
    if (editButton) {
      const label = count ? `Edit tags for ${count} selected ${count === 1 ? 'track' : 'tracks'}` : 'Edit tags';
      editButton.setAttribute?.('aria-label', label);
      editButton.setAttribute?.('title', label);
    }
  };
  nonAlbumTrackSelectionController = new TrackSelectionController(els.table, {
    scrollTarget: els.table.closest?.('.non-album-modal-table-wrap'),
    onCountChange: updateSelectionCount,
    onChange: paths => updateSelectionCount(paths.length),
    onCarry: globalThis.carrySongs,
  });
}

// Owner 2026-11-21: clearing a search on a collection page keeps the tracks selected during it, and the full list
// scrolls to the track the search found and flashes it, so the user does not lose it. Every redraw of the open
// page for another search records it here, before the drawn rows go: a cleared search's list loads first
// (a loading table in between), and later answers redraw the page again.
function captureLooseTracksSearchContext(els) {
  const query = String(state.view?.query || '').trim();
  const drawnQuery = els.table.dataset.looseTracksQuery;
  if (drawnQuery === undefined || drawnQuery === query) return;
  const previous = state.ui.looseTracksSearchContext;
  const drawnPaths = Array.from(els.table.querySelectorAll?.('[data-track-row-path]') || [],
    row => String(row.dataset?.trackRowPath || '')).filter(Boolean);
  state.ui.looseTracksSearchContext = {
    // A table that never showed its rows (a search cleared while it loaded) keeps the selection before it.
    selectedPaths: drawnPaths.length
      ? nonAlbumTrackSelectionController?.getSelectedPaths?.() || []
      : previous?.selectedPaths || [],
    foundPaths: drawnQuery ? drawnPaths : [],
    cleared: Boolean(drawnQuery && !query),
  };
  state.ui.looseTracksPendingFound = null;
}

const looseTracksRowFor = path => nonAlbumTrackSelectionController?.rowByPath?.get(path) || null;

// `inView`: the row is on screen already, so the list stays where it is.
function startLooseTracksFoundFlash(path, { inView = false } = {}) {
  state.ui.looseTracksFoundRow = { path, inView, until: Date.now() + ALBUM_TRACK_TABLE_FOUND_FLASH_MS };
}

// A found track on a page of the list not read yet (LOOSE-SEARCH-CLEAR-01) flashes once its row arrives; when the
// read through it ends without it, nothing waits for it any longer.
function claimPendingLooseTracksFound() {
  const path = state.ui.looseTracksPendingFound;
  if (!path) return false;
  if (looseTracksRowFor(path)) {
    state.ui.looseTracksPendingFound = null;
    startLooseTracksFoundFlash(path);
    return true;
  }
  if (!libraryLooseTracksPageRequest) state.ui.looseTracksPendingFound = null;
  return false;
}

function restoreLooseTracksSearchContext(els) {
  const context = state.ui.looseTracksSearchContext;
  state.ui.looseTracksSearchContext = null;
  if (context) {
    const present = context.selectedPaths.filter(looseTracksRowFor);
    if (present.length) nonAlbumTrackSelectionController?.sync?.(present);
    const foundPath = context.cleared ? context.foundPaths.find(looseTracksRowFor) : '';
    if (foundPath) startLooseTracksFoundFlash(foundPath);
    else if (context.cleared && context.foundPaths.length && looseTracksOpenPages && libraryLooseTracksIncomplete()) {
      // The paged list (0361) shows only its first pages: one read reaches through the first found track.
      state.ui.looseTracksPendingFound = context.foundPaths[0];
      loadNextLibraryLooseTracksPage({ through: context.foundPaths[0] })
        .catch((error) => console.warn('[AlbumHaven][Loose Tracks] Failed to read through the found track.', error));
    }
  }
  claimPendingLooseTracksFound();
  flashLooseTracksFoundRow();
}

// The found track stays in view and flashing through any redraw while its flash lasts (a late answer or a
// Problematic Files flag redraws the page, and a redrawn long list starts shorter than the one it replaces).
function flashLooseTracksFoundRow() {
  const found = state.ui.looseTracksFoundRow;
  if (!found) return;
  const row = looseTracksRowFor(found.path);
  const left = found.until - Date.now();
  // Rows above it drawn after its reveal change the list's height: it stays in view while it flashes.
  if (row && left > 0 && !found.inView) keepAlbumTrackTableRowRevealed(row, left + ALBUM_TRACK_TABLE_FOUND_FLASH_SETTLE_MS);
  const flashing = flashAlbumTrackTableFoundRow(row, found.until, () => {
    if (state.ui.looseTracksFoundRow === found) state.ui.looseTracksFoundRow = null;
  }, { reveal: !found.inView });
  if (!flashing) state.ui.looseTracksFoundRow = null;
}

function clearNonAlbumTrackSelection() {
  nonAlbumTrackSelectionController?.clear?.();
}

function isCurrentNonAlbumModalRequest(options = {}) {
  return state.ui?.nonAlbumLibraryWide === (options.libraryWide === true)
    && String(state.ui?.nonAlbumCollectionName || '').trim()
      === String(options.collectionName || '').trim();
}

// Choosing an artist, All artists or a series in the tree, or the logo (the library landing page, owner
// 2026-11-15), leaves the Loose Tracks page, on the desktop page and on a phone: every tree row that opens a gallery.
function closeNonAlbumPageOnTreeNavigation(event) {
  if (!event.target?.closest?.('#sidebar-list [data-sidebar-artist], #sidebar-list [data-sidebar-all-artists], #sidebar-list [data-sidebar-series], [data-library-home="1"]')) return;
  const overlay = document.querySelector('#non-album-modal:not([hidden])');
  if (!['is-mobile-page', 'non-album-modal--page'].some(name => overlay?.classList.contains(name))) return;
  // Close in place, never by history traversal: a Back step lands after the artist's
  // request starts and restores the parent gallery over it (owner 2026-11-15).
  if (!(typeof prepareMobileGalleryNavigation === 'function' && prepareMobileGalleryNavigation())) closeNonAlbumModal();
}

// Desktop shows Loose Tracks as a page over the gallery in the main surface; mobile uses the mobile page outlet.
// The side bar follows the page from its own owner (syncLibraryNavigationAfterPageChange).
function setNonAlbumPagePresentation(overlay, open) {
  const main = document.getElementById('shell-main-surface');
  const mobilePage = Boolean(overlay.classList?.contains?.('is-mobile-page'));
  const page = open && main && !(typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) && !mobilePage;
  overlay.classList?.toggle?.('non-album-modal--page', Boolean(page));
  if (page && overlay.parentElement !== main) main.appendChild(overlay);
  // Opening from the Album types menu must not leave that menu over the page.
  if (page && typeof closeGalleryMainSurface === 'function'
      && typeof galleryMainSurfaceController !== 'undefined'
      && galleryMainSurfaceController?.current?.()) closeGalleryMainSurface(false);
  document.removeEventListener('click', closeNonAlbumPageOnTreeNavigation, true);
  if (open) document.addEventListener('click', closeNonAlbumPageOnTreeNavigation, true);
  const dialog = overlay.querySelector?.('.non-album-modal-dialog');
  if (dialog) {
    if (page) { dialog.setAttribute('role', 'region'); dialog.removeAttribute('aria-modal'); }
    else if (!mobilePage) { dialog.setAttribute('role', 'dialog'); dialog.setAttribute('aria-modal', 'true'); }
  }
  return Boolean(page);
}

function openLooseTracksPage(options = {}) {
  openNonAlbumModal({
    libraryWide: true,
    collectionName: options.collectionName || '',
    navigationSource: 'library-tree',
    ...(options.foundPath ? { foundPath: options.foundPath } : {}),
  });
}

// A search with no loose track says so in the tree's words (owner 2026-11-21).
function looseTracksEmptyMarkup() {
  const text = String(state.view?.query || '').trim() ? 'No match found' : 'No non-album tracks found in this view.';
  return `<div class="utility-empty-state">${text}</div>`;
}

// Owner 2026-11-18: a tag edit shows at once on the open Loose Tracks or collection page: tracks that left
// the collection go, its count follows. The page is redrawn in place, without a new history entry.
function refreshOpenLooseTracksPage() {
  const els = getNonAlbumModalElements();
  if (!els.overlay || els.overlay.hidden || !els.table || state.ui?.nonAlbumLibraryWide !== true) return false;
  repaintNonAlbumPage(true);
  return true;
}

function openNonAlbumModal(options = {}) {
  const els = getNonAlbumModalElements();
  if (!els.overlay || !els.table) return;
  bindOverlayPointerOrigin(els.overlay);
  const libraryWide = options.libraryWide === true;
  const collectionName = String(options.collectionName || '').trim();
  const collectionArtwork = state.ui.customCollectionArtworkByName?.[collectionName] || null;
  const playlistPage = libraryWide && Boolean(playlistPageRef(collectionName));
  const playlist = playlistPage ? openPlaylist(collectionName) : null;
  const syncNavigation = options.syncNavigation !== false;
  const samePage = !els.overlay.hidden && state.ui.nonAlbumLibraryWide === libraryWide
    && String(state.ui.nonAlbumCollectionName || '').trim() === collectionName;
  if (libraryWide && samePage) captureLooseTracksSearchContext(els);
  else state.ui.looseTracksSearchContext = state.ui.looseTracksFoundRow = state.ui.looseTracksPendingFound = null;
  // The track the page opens at, shown once its row is drawn.
  if (options.foundPath) state.ui.looseTracksPendingFound = options.foundPath;
  state.ui.nonAlbumLibraryWide = libraryWide;
  state.ui.nonAlbumCollectionName = collectionName;
  state.ui.nonAlbumNavigationSource = options.navigationSource === 'library-tree' ? 'library-tree' : 'artist';
  const page = setNonAlbumPagePresentation(els.overlay, true);
  // Switching collections keeps the page open, so the tab title is renamed here too.
  if (typeof syncAlbumHavenDocumentTitle === 'function') syncAlbumHavenDocumentTitle();
  const partial = libraryWide && !playlistPage && hasPartialLibraryNonAlbumTracks();
  // The library-wide list a tag edit changed stays the one shown while the inventory revision moves on.
  // A collection lists from the library-wide rows only once every page of them is read.
  const pagesFollow = libraryWide && !playlistPage && libraryLooseTracksIncomplete();
  const hydrationPending = playlistPage ? !playlist : libraryWide
    ? (collectionName
      ? !completeLibraryLooseTracks() && (needsNonAlbumHydration({ libraryWide }) || pagesFollow)
      : !currentLibraryLooseTracks() && needsNonAlbumHydration({ libraryWide }))
      && !(collectionName && currentCollectionLooseTracks(collectionName))
    : needsNonAlbumHydration({ libraryWide });
  const looseTracks = getVisibleNonAlbumTracks({ libraryWide, collectionName });
  // While pages follow, the counts are the whole list's (the server's tallies), not the rows read so far.
  const pageTotals = pagesFollow && !collectionName ? libraryNonAlbumHydrationCache.totals : null;
  // The header names the whole list's count (owner, 2026-12-11): the server's tallies until every row is read.
  const listTotals = pageTotals
    || (partial && !collectionName ? state.view.library_non_album_tracks_partial_totals : null);
  const scope = !libraryWide && state.view.selected_artist ? ` · ${state.view.selected_artist} and family` : '';
  // Before the rows load, the current search's tree catalog total stands in when it is known (audit 2026-11-18).
  const pendingTotal = libraryWide && hydrationPending && typeof customCollectionCatalogTrackCount === 'function'
    ? customCollectionCatalogTrackCount(collectionName)
    : undefined;
  const subtitle = playlistPage ? (playlist && !playlist.none ? savedListCount('playlists', playlist.count) : '') : !hydrationPending
    ? `${formatLooseTrackCount(listTotals ? Number(listTotals.track_count) || 0 : looseTracks.length)}${scope}`
    : Number.isInteger(pendingTotal)
    ? formatLooseTrackCount(pendingTotal)
    : libraryWide ? 'Loading loose tracks across the library…' : 'Loading loose tracks…';
  const title = looseTracksPageTitle(collectionName) || 'Loose Tracks';
  const leadingHtml = playlistPage ? '' : collectionName && collectionName !== LOOSE_TRACKS_INTERVIEWS_KEY
    ? buildCustomCollectionHeaderArtworkMarkup(collectionName, collectionArtwork)
    : !libraryWide && state.view.selected_artist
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
      title,
      subtitle,
      ...(playlist && !playlist.none ? { subtitleHtml: savedListSummaryHtml('playlists', playlist.count, playlist.seconds) } : {}),
      leadingHtml,
      actionsHtml: playlistPage ? (playlist && !playlist.none ? savedListEditButtonHtml('playlists', 'album-details-header__action') : '') : looseTracks.length ? buildLooseTracksHeaderActionsHtml({ showClose: !page }) : '',
    });
  }
  if (typeof presentMobilePage === 'function') {
    presentMobilePage({
      ...mobilePageDescriptor('non-album', null, {
        libraryWide,
        collectionName,
        navigationSource: state.ui.nonAlbumNavigationSource,
      }),
      title,
      subtitle,
    });
  }
  const waitExhausted = hydrationPending && libraryWide && !playlistPage && libraryNonAlbumWaitExhausted();
  const plan = !hydrationPending && looseTracks.length
    ? planNonAlbumTrackSections(looseTracks, { firstRows: LOOSE_TRACKS_ROWS_PER_CHUNK, collectionName, totals: pageTotals })
    : null;
  const rowsRender = beginNonAlbumRowsRender();
  const tracksHtml = waitExhausted
    ? `<div class="utility-empty-state">${escapeHtml(LOOSE_TRACKS_STILL_PREPARING)}</div>`
    : hydrationPending
    ? buildNonAlbumTrackLoadingMarkup()
    : plan
      ? `${plan.html}${partial || looseTracksScanRunning() ? buildLooseTracksPartialNoteHtml() : ''}`
      : playlistPage ? (playlist.none ? buildGalleryEmptySelectionHtml('Nothing is selected') : '<div class="utility-empty-state">No songs yet</div>') : looseTracksEmptyMarkup();
  // A collection paints its final layout, its big artbox included when its artwork is known, while its rows load.
  const collectionLayout = collectionName && !playlistPage && (plan || (hydrationPending && collectionArtwork?.image_url));
  els.table.innerHTML = (playlistPage ? '' : buildLooseTracksPreparationNoteHtml()) + (collectionLayout
    ? buildCustomCollectionDetailMarkup(looseTracks, collectionName, collectionArtwork, { tracksHtml })
    : tracksHtml);
  // The search this table was drawn for, so a redraw for another search knows what the user was looking at.
  els.table.dataset.looseTracksQuery = String(state.view?.query || '').trim();
  const enhancementRevision = String((Number(els.table.dataset.enhancementRevision) || 0) + 1);
  els.table.dataset.enhancementRevision = enhancementRevision;
  // A page opened anew starts at its first row; Chrome keeps a hidden scroller's offset (FTC-LOOSE-PAGES-001).
  // A redraw of the page already shown keeps where the user scrolled.
  const scroller = samePage ? null : els.table.closest?.('.non-album-modal-table-wrap');
  if (scroller) scroller.scrollTop = 0;
  els.overlay.hidden = false;
  if (!hydrationPending) readMissingLooseTrackProblemFlags(looseTracks);
  // Every open path (tree click, Back/Forward, direct load, a search's best match) shows its tree with this row
  // selected (owner 2026-11-18); a repaint never moves the navigation (FTC-ARTIST-TREE-005).
  if (syncNavigation && typeof syncLibraryNavigationAfterPageChange === 'function') syncLibraryNavigationAfterPageChange();
  if (!page && !els.overlay.classList.contains('is-mobile-page')) document.body.classList.add('modal-open');
  const current = () => !els.overlay.hidden && els.table.dataset.enhancementRevision === enhancementRevision;
  // Later pages add their rows to this table's sections while it is the one shown.
  stopLooseTracksPages();
  const pages = plan?.pages ? { ...plan.pages, plan, revision: enhancementRevision } : null;
  looseTracksOpenPages = pages;
  const finishRows = () => {
    if (typeof syncAlbumTrackCreditMotion === 'function') syncAlbumTrackCreditMotion(els.table);
    nonAlbumTrackSelectionController?.refreshRows?.();
    if (!hydrationPending) restoreLooseTracksSearchContext(els);
    rowsRender.settle();
    if (pages && looseTracksOpenPages === pages) observeLooseTracksPageEnd(els.table);
    if (playlistPage && plan) observePlaylistPageEnd(els.table, plan, collectionName);
  };
  const later = plan?.later || [];
  const appendLaterRows = () => appendNonAlbumTrackChunks(els.table, plan, later, {
    current,
    done: finishRows,
    stopped: () => rowsRender.settle(),
  });
  scheduleBrowserAnimationFrame(() => {
    scheduleBrowserAnimationFrame(() => {
      if (!current()) {
        rowsRender.settle();
        return;
      }
      installNonAlbumTrackSelection(els);
      if (!later.length) finishRows();
      syncAlbumTrackTableSections(els.table);
      attachSharedPlayer();
      if (later.length) appendLaterRows();
      if (collectionName && !hydrationPending) {
        void loadCustomCollectionArtwork(collectionName).catch((error) => {
          showRepairAlert(error.message || 'Unable to load collection artwork.', 'error');
        });
      }
    });
  });
  // A partial list reopened after leaving (which cancelled its retry) asks once more, then backs off again.
  // A wait that ran out asks nothing more until the page is opened again (leaving clears it).
  if ((hydrationPending && !waitExhausted) || (partial && !deferredNonAlbumRetries.has('library'))) {
    hydrateDeferredNonAlbumTracks({ libraryWide, resolveLibrary: true, collectionName })
      .then(() => {
        if (els.overlay.hidden || !isCurrentNonAlbumModalRequest(options)) return;
        if (!libraryWide) {
          openNonAlbumModal({ ...options, syncNavigation: false });
          return;
        }
        // Library-wide answers repaint through rerenderOpenLibraryNonAlbumModal, and a still-preparing answer
        // waits for its armed retry. A loading table that no answer replaced (owner 2026-12-05: a search
        // cleared at once stayed on its placeholder rows) is redrawn once its list is known, or asks once more.
        const known = playlistPage || Boolean(currentLibraryLooseTracks()) || !needsNonAlbumHydration({ libraryWide })
          || Boolean(collectionName && currentCollectionLooseTracks(collectionName));
        // While the one-time build runs, its status poll asks again when the build is done.
        const idle = !libraryNonAlbumHydrationRequest && !libraryNonAlbumCollectionRequest
          && !deferredNonAlbumRetries.has('library')
          && looseTracksPreparationPercent() === null;
        if (hydrationPending && current() && (known || (idle && !options.pendingRetried))) {
          openNonAlbumModal({ ...options, syncNavigation: false, pendingRetried: !known });
        }
      })
      .catch((error) => {
        if (!els.overlay.hidden && isCurrentNonAlbumModalRequest(options)) {
          els.table.innerHTML = `<div class="utility-empty-state">${escapeHtml(error.message || 'Unable to load loose tracks.')}</div>`;
        }
      });
  }
}

function openNonAlbumTagEditor() {
  if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) return;
  const capabilities = typeof window !== 'undefined' ? window.AlbumHavenCapabilities : null;
  if (typeof capabilities?.allows === 'function' && !capabilities.allows('library.files.edit_tags')) return;
  const tracks = getVisibleNonAlbumTracks({
    libraryWide: state.ui?.nonAlbumLibraryWide === true,
    collectionName: state.ui?.nonAlbumCollectionName,
  });
  if (!tracks.length) {
    showRepairAlert('No tracks to edit.', 'error');
    return;
  }
  const editableTracks = tracks.map((track) => (
    track?.path || !track?.media_ref
      ? track
      : { ...track, path: String(track.media_ref) }
  ));
  const selectedArtist = String(state.view.selected_artist || '').trim();
  const selectedPaths = nonAlbumTrackSelectionController?.getSelectedPaths?.() || [];
  const album = {
    key: `non-album-tracks::${selectedArtist.toLocaleLowerCase() || 'all'}`,
    name: '',
    album_artist: '',
    tag_editor_title: looseTracksPageTitle(String(state.ui?.nonAlbumCollectionName || '').trim()) || getNonAlbumMenuLabel(),
    tag_editor_collection: true,
    selected_track_paths: selectedPaths,
    tracks: editableTracks,
  };
  // Edit Tags takes the place of the Loose Tracks page, as on main: the page never covers the gallery,
  // the Status page or the views a save leads to once the editor closes.
  closeNonAlbumModal();
  openTagEditor(album, { tracksMode: selectedPaths.length ? 'selected' : 'all' });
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
  return event.target === overlay && overlay.dataset.pointerDownStartedOnOverlay === '1';
}

function closeNonAlbumModal() {
  nonAlbumTrackSelectionController?.destroy?.();
  nonAlbumTrackSelectionController = null;
  // A closed page asks for no further page.
  stopLooseTracksPages();
  if (typeof dismissMobilePage === 'function' && dismissMobilePage('non-album')) return;
  const els = getNonAlbumModalElements();
  if (typeof disposeAlbumTrackCreditMotion === 'function') disposeAlbumTrackCreditMotion(els.table);
  // Leaving Loose Tracks leaves no deferred retry armed.
  settleDeferredNonAlbumRetry('library');
  if (!els.overlay) return;
  els.overlay.hidden = true;
  setNonAlbumPagePresentation(els.overlay, false);
  // The gallery is back: its tree and its selection return (audit 2026-11-18: the Artists tree selected nothing).
  if (typeof syncLibraryNavigationAfterPageChange === 'function') syncLibraryNavigationAfterPageChange();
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
    rating: document.getElementById('track-modal-rating'),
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
    waiting: document.getElementById('image-lightbox-waiting'),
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

function getLightboxAlbumKey(album) {
  return getAlbumPathSignature(album)
    || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
}

function buildLightboxGalleryItemsForAlbum(album) {
  if (!album) return [];
  const key = getLightboxAlbumKey(album);
  const slots = typeof resolveAlbumDetailsCoverSlots === 'function'
    ? resolveAlbumDetailsCoverSlots(album) : [];
  if (slots.length) {
    return slots.map((slot, index) => ({
      key: index === 0 ? key : `${key}::selected-cover:${index}`,
      src: slot.unavailable ? '' : slot.imageUrl,
      previewSrc: slot.unavailable
        ? '' : `${slot.imageUrl}${slot.imageUrl.includes('?') ? '&' : '?'}size=480`,
      remoteSrc: '',
      alt: `Album cover ${index + 1} of ${slots.length} for ${album.display_title || album.name || 'Album'}`,
      album,
      selectedCoverIndex: index,
      unavailable: slot.unavailable,
    }));
  }
  if (!albumHasDisplayCover(album)) return [];
  return [{
    key,
    src: typeof buildAlbumLightboxCoverUrl === 'function'
      ? buildAlbumLightboxCoverUrl(album)
      : buildAlbumDisplayCoverUrl(album),
    previewSrc: buildAlbumDisplayCoverUrl(album),
    remoteSrc: String(album?.remote_cover_url || album?.remote_cover_thumbnail_url || '').trim()
      ? buildAlbumRemoteCoverUrl(album, { preferThumbnail: false })
      : '',
    alt: `Album cover for ${album.display_title || album.name || 'Album'}`,
    album,
  }];
}

function getLightboxGalleryItems() {
  const seen = new Set();
  return getLightboxVisibleAlbumGroups()
    .flatMap((group) => Array.isArray(group?.albums) ? group.albums : [])
    .flatMap(buildLightboxGalleryItemsForAlbum)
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
    imageElement.src = buildRemoteCoverLookupImageUrl(remoteFallbackUrl, '', { preview: true });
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
  return buildRemoteCoverLookupImageUrl(
    remoteUrl, `album:${signature}:${album?.remote_cover_source || 'remote'}`, { preview: preferThumbnail },
  );
}

// A saved loop's full-size artwork, the scoped `/cover?loop_id=…` URL the server projects; '' for anything else.
function savedLoopArtworkUrl(item) {
  const url = String(item?.cover_url || '').trim();
  return url.startsWith('/cover?loop_id=') ? url : '';
}

function albumHasDisplayCover(album) {
  const signature = getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
  const optimistic = state.coverLookup.optimisticAlbumCovers[signature];
  const localCoverRef = String(album?.cover_ref || '').trim();
  return Boolean(
    (optimistic && optimistic.src)
    || savedLoopArtworkUrl(album)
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

// The last revision the gallery showed each played cover at: it may move on to other albums while the song plays.
// A cover changed outside this page meanwhile shows once the gallery has loaded its album again.
const playerCoverRevisions = new Map();

// The small cover both players show, at the gallery's address once the playing album has been loaded there.
function playerCoverUrl(track) {
  const coverRef = String(track?.coverRef || '');
  if (!coverRef) return '';
  const album = state.gallery?.albumIndex?.get(state.player.playbackQueue?.albumRef);
  const shownRevision = album?.cover_ref === coverRef ? albumCoverUrlRevision(album) : '';
  if (shownRevision) playerCoverRevisions.set(coverRef, shownRevision);
  return buildCoverUrl(coverRef, { size: DISPLAY_COVER_MAX_SIZE, revision: playerCoverRevisions.get(coverRef) });
}

function buildAlbumDisplayCoverUrl(album) {
  const signature = getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
  const optimistic = state.coverLookup.optimisticAlbumCovers[signature];
  if (optimistic && optimistic.src) {
    return optimistic.src;
  }
  const artworkUrl = savedLoopArtworkUrl(album);
  if (artworkUrl) return `${artworkUrl}&size=${DISPLAY_COVER_MAX_SIZE}`;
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
  const artworkUrl = savedLoopArtworkUrl(album);
  if (artworkUrl) return artworkUrl;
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

// Stepping never wraps, so the first picture has no previous arrow and the last no next arrow (owner 2026-12-11: "when
// user lists album art and arrives at the last one there should be no > arrow, the same on the first - no < arrow").
function updateLightboxNavState() {
  const els = getLightboxElements();
  const count = Array.isArray(state.lightbox.items) ? state.lightbox.items.length : 0;
  const index = Number.isInteger(state.lightbox.currentIndex) ? state.lightbox.currentIndex : -1;
  const arrows = [
    { button: els.prev, other: els.next, shown: count > 1 && index > 0 },
    { button: els.next, other: els.prev, shown: count > 1 && index >= 0 && index < count - 1 },
  ];
  arrows.forEach(({ button, shown }) => {
    if (!button) return;
    button.hidden = !shown;
    button.disabled = !shown;
  });
  // An arrow that hides under the keyboard hands its focus to the other one, so stepping on keeps its place.
  const focused = arrows.find(({ button, shown }) => !shown && button && button === globalThis.document?.activeElement);
  if (focused?.other && !focused.other.hidden) focused.other.focus?.();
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
  const previewLoader = state.lightbox.activePreviewLoader;
  state.lightbox.activePreviewLoader = null;
  if (previewLoader) {
    previewLoader.onload = null;
    previewLoader.removeAttribute?.('src');
  }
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

// The viewer names the real cover address of the picture it shows: a decoded page picture's src is a blob:.
function setLightboxImageSource(imageElement, src, productionSrc = src) {
  imageElement.src = src;
  const production = String(productionSrc || '').trim();
  if (production) imageElement.setAttribute?.('data-production-cover-src', production);
  else imageElement.removeAttribute?.('data-production-cover-src');
}

// While a preview stands in for the full size, a small spinner under it says that more is coming (owner 2026-12-29).
function showLightboxWaiting(isWaiting) {
  const { waiting } = getLightboxElements();
  if (waiting) waiting.hidden = !isWaiting;
}

// Shows a source whose picture has decoded: the swap paints it at once, never an empty frame.
function showDecodedLightboxSource(imageElement, source, sourceIndex) {
  clearActiveLightboxSourceTimeout();
  state.lightbox.activeSourceShown = true;
  showLightboxWaiting(false);
  setLightboxImageSource(imageElement, source);
  const { loading } = getLightboxElements();
  setLightboxLoadingPresentation(imageElement, loading, false, state.lightbox.activeAlt || 'Full-size album cover');
  if (imageElement.classList?.remove) imageElement.classList.remove('is-unavailable');
  if (sourceIndex > 0 && isLocalFullSizeLightboxSource(state.lightbox.activeFullSource)) {
    showLightboxRetryControl('Retry full-size cover');
  }
}

function startLightboxSourcePreload(imageElement, loadToken, preloadedFullSize = null) {
  if (!imageElement || Number(loadToken || 0) !== Number(state.lightbox.loadToken || 0)) return false;
  const sources = Array.isArray(state.lightbox.activeSources) ? state.lightbox.activeSources : [];
  const sourceIndex = Number(state.lightbox.activeSourceIndex || 0);
  const expectedSource = String(sources[sourceIndex] || '').trim();
  // The full-size art preloaded for this cover: its running download is awaited, never started a second time.
  if (preloadedFullSize && sourceIndex === 0 && expectedSource) {
    cancelActiveLightboxPreloader();
    preloadedFullSize.ready.then((decoded) => {
      if (Number(loadToken || 0) !== Number(state.lightbox.loadToken || 0)
        || Number(state.lightbox.activeSourceIndex || 0) !== 0) return;
      if (decoded) showDecodedLightboxSource(imageElement, expectedSource, 0);
      else startLightboxSourcePreload(imageElement, loadToken);
    });
    return true;
  }
  if (!expectedSource) {
    const { loading, error, status, retry } = getLightboxElements();
    if (loading) loading.hidden = true;
    showLightboxWaiting(false);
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
      state.lightbox.activePreloader = null;
      // Its decoded full size is kept like a preloaded one, so stepping back to it shows it at once.
      if (sourceIndex === 0 && typeof adoptFullSizeArtPreload === 'function') {
        adoptFullSizeArtPreload(state.lightbox.activeFullSource, preloader);
      }
      showDecodedLightboxSource(imageElement, expectedSource, sourceIndex);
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
  showLightboxWaiting(preserveVisibleImage);
  if (!preserveVisibleImage) {
    setLightboxLoadingPresentation(els.image, els.loading, true);
    if (typeof els.image.removeAttribute === 'function') els.image.removeAttribute('src');
  }
  if (els.image.classList?.remove) els.image.classList.remove('is-unavailable');
  return startLightboxSourcePreload(els.image, loadToken);
}

// A picture on the page already decoded from the item's preview address (a gallery card or an artbox), else ''.
function decodedLightboxPreviewOnPage(item) {
  const preview = String(item?.previewSrc || '').trim();
  const images = globalThis.document?.images;
  if (!preview || !images) return '';
  let wanted = preview;
  try { wanted = new URL(preview, document.baseURI).href; } catch { /* compared as written */ }
  for (const image of images) {
    if (!image.complete || !(image.naturalWidth > 0)) continue;
    const shown = String(image.currentSrc || image.src || '');
    if (shown === wanted || shown === preview || image.getAttribute?.('data-production-cover-src') === preview) return shown;
  }
  return '';
}

function startLightboxPreviewLoad(imageElement, loadToken, previewSrc) {
  const source = String(previewSrc || '').trim();
  if (!source || typeof Image !== 'function') return;
  const previewLoader = new Image();
  previewLoader.decoding = 'async';
  state.lightbox.activePreviewLoader = previewLoader;
  previewLoader.onload = () => Promise.resolve(previewLoader.decode?.()).then(() => {
    if (state.lightbox.activePreviewLoader !== previewLoader) return;
    state.lightbox.activePreviewLoader = null;
    if (Number(loadToken) !== Number(state.lightbox.loadToken || 0) || state.lightbox.activeSourceShown) return;
    setLightboxImageSource(imageElement, source);
    setLightboxLoadingPresentation(imageElement, getLightboxElements().loading, false, state.lightbox.activeAlt);
    showLightboxWaiting(true);
  }, () => {});
  previewLoader.src = source;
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
  state.lightbox.activeSourceShown = false;
  if (els.image.classList?.remove) els.image.classList.remove('is-unavailable');
  const preloadedFullSize = typeof claimFullSizeArtPreload === 'function'
    ? claimFullSizeArtPreload(state.lightbox.activeFullSource) : null;
  if (preloadedFullSize?.decoded) {
    showDecodedLightboxSource(els.image, sources[0], 0);
    return true;
  }
  // Owner 2026-12-09: opened before its full size has arrived, the art shows at once as the decoded preview it was
  // clicked on, scaled up, then turns full size; never a spinner in its place or an empty viewer. Owner 2026-12-11: the same for
  // every picture the viewer steps to ("I saw spinners when I were looking at all the dragonland art via < >").
  const openingPreview = state.lightbox.openingPreview;
  state.lightbox.openingPreview = null;
  const decodedPreview = openingPreview?.src === item.src && openingPreview.preview
    ? openingPreview.preview : decodedLightboxPreviewOnPage(item);
  const showingPicture = !els.image.hidden && Boolean(String(els.image.src || '').trim());
  if (decodedPreview) {
    // The page picture is this item's decoded preview, so the viewer names that preview's real address.
    setLightboxImageSource(els.image, decodedPreview, item.previewSrc);
    setLightboxLoadingPresentation(els.image, els.loading, false, state.lightbox.activeAlt);
  } else {
    // A step to a cover no page picture has decoded: the picture already on screen stays while the cover's smallest
    // cached size (the 480 preview) loads beside its full size and shows first if it decodes first, so the frame is
    // never empty. Opened with nothing on screen, or with no preview to show, the viewer waits for the full size.
    if (showingPicture && String(item.previewSrc || '').trim()) {
      setLightboxLoadingPresentation(els.image, els.loading, false, state.lightbox.activeAlt);
      startLightboxPreviewLoad(els.image, loadToken, item.previewSrc);
    } else {
      setLightboxLoadingPresentation(els.image, els.loading, true);
      if (typeof els.image.removeAttribute === 'function') {
        els.image.removeAttribute('src');
        els.image.removeAttribute('data-production-cover-src');
      }
    }
  }
  showLightboxWaiting(!els.image.hidden);
  startLightboxSourcePreload(els.image, loadToken, preloadedFullSize);
  return true;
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
  if (typeof preloadLightboxNeighbourArt === 'function') preloadLightboxNeighbourArt(items, index);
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
    viewTabs: document.getElementById('tag-editor-view-tabs'),
    cueAlert: document.getElementById('tag-editor-cue-alert'),
    cueStructure: document.getElementById('tag-editor-cue-structure'),
    cueIndex01: document.getElementById('tag-editor-cue-index-01'),
    cueEnd: document.getElementById('tag-editor-cue-end'),
    cueIndexes: document.getElementById('tag-editor-cue-indexes'),
    autoNumberButton: document.getElementById('tag-editor-auto-number'),
    autoNumberStatus: document.getElementById('tag-editor-auto-number-status'),
    albumInput: document.getElementById('tag-editor-album'),
    applyButton: document.getElementById('tag-editor-apply'),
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

