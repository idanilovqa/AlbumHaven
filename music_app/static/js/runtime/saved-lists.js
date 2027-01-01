// Playlists and Album Tops: the account's own lists in the side bar, the page or gallery each opens, and the one
// dialog that makes, edits or imports them. A playlist opens as a page of the Loose Tracks table, under a reserved
// page key; an Album Top is a gallery view (view.selected_album_top).
const SAVED_LIST_KINDS = {
  playlists: { kind: 'playlist', route: '/playlists', name: 'Playlist', heading: 'Playlists', unit: 'song', find: 'Add songs from your library', ids: 'track_ids', actions: 'library.playlists' },
  'album-tops': { kind: 'album_top', route: '/album-tops', name: 'Album Top', heading: 'Album Tops', unit: 'album', find: 'Add albums from your library', ids: 'album_ids', actions: 'library.album_tops' },
};
const PLAYLIST_FILE_TYPES = '.fpl,.fplite,.m3u,.m3u8,.pls,.xspf,.wpl,.zpl,.asx';
const SAVED_LIST_SEARCH_DELAY_MS = 250;
// The space above the playing album when its Album Top opens at it.
const PLAYING_ALBUM_OFFSET_PX = 16;
const ALBUM_GRIP_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="6" r="1.7"/><circle cx="15" cy="6" r="1.7"/><circle cx="9" cy="12" r="1.7"/><circle cx="15" cy="12" r="1.7"/><circle cx="9" cy="18" r="1.7"/><circle cx="15" cy="18" r="1.7"/></svg>';
const savedLists = { lists: {}, titles: {}, requests: {}, asked: {}, answered: {}, playlist: null };

function savedListAllowed(mode, action) {
  const capabilities = window.AlbumHavenCapabilities;
  return typeof capabilities?.allows !== 'function' || capabilities.allows(`${SAVED_LIST_KINDS[mode].actions}.${action}`);
}

// Long work answers in JSON lines: how far it is, in percent, then the answer. One cut short has no answer.
async function readProgressAnswer(response, onProgress, signal) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let text = '';
  // The request heeds the signal only until its answer begins.
  const stop = () => { reader.cancel().catch(() => {}); };
  signal?.addEventListener('abort', stop, { once: true });
  if (signal?.aborted) stop();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      text += decoder.decode(value || new Uint8Array(), { stream: !done });
      const lines = text.split('\n');
      text = lines.pop();
      for (const line of lines) {
        const said = JSON.parse(line);
        if (said.progress === undefined) return said;
        onProgress?.(said.progress);
      }
      if (done) return { ok: false };
    }
  } finally {
    signal?.removeEventListener('abort', stop);
    stop();
  }
}

async function requestSavedLists(url, { method = 'GET', json, body, signal, onProgress } = {}) {
  // Gives up, and says so, when the server stops answering: a window never waits for a lost answer.
  const response = await fetchGivingUpWhenUnreachable(url, {
    method,
    headers: { Accept: 'application/json', ...(json ? { 'Content-Type': 'application/json' } : {}) },
    ...(json ? { body: JSON.stringify(json) } : body ? { body } : {}),
    ...(signal ? { signal } : {}),
  });
  const answer = String(response.headers?.get?.('content-type') || '').includes('ndjson')
    ? await readProgressAnswer(response, onProgress, signal)
    : await response.json().catch(() => ({}));
  if (!response.ok || answer.ok === false) {
    throw Object.assign(new Error(answer.error || 'This could not be done. Please try again.'), { gone: response.status === 404 });
  }
  return answer;
}

// Makes (no ref), renames, deletes or, with `/items` after the ref, fills one list.
function changeSavedList(mode, method, ref = '', json = null) {
  return requestSavedLists(`${SAVED_LIST_KINDS[mode].route}${ref && `/${ref}`}`, { method, json });
}

function savedListCount(mode, count) {
  const { unit } = SAVED_LIST_KINDS[mode];
  return `${Number(count || 0).toLocaleString('en-US')} ${unit}${Number(count) === 1 ? '' : 's'}`;
}

// How long a list plays (owner 2026-12-29, design B of list-listen-time): a clock, the
// time in words where the header has the room and short where it has not, and from a day on what it is in days.
function listenTimeHtml(seconds) {
  const total = Math.floor(Number(seconds) || 0);
  if (total <= 0) return '';
  const parts = total >= 3600 ? [[Math.floor(total / 3600), 'hour'], [Math.floor(total / 60) % 60, 'minute']]
    : [[Math.floor(total / 60), 'minute'], [total % 60, 'second']];
  const text = (unit) => parts.filter(([number]) => number)
    .map(([number, name]) => `<b>${number.toLocaleString('en-US')}</b>${unit(name, number)}`).join(' ');
  const words = (name, number) => ` ${name}${number === 1 ? '' : 's'}`;
  const [days, hours] = [Math.floor(total / 86400), Math.floor(total / 3600) % 24];
  const inDays = [[days, 'day'], [hours, 'hour']].filter(([number]) => number)
    .map(([number, name]) => `${number.toLocaleString('en-US')}${words(name, number)}`).join(' and ');
  // A whole ring: a part of it read as how much had been listened to (owner 2027-01-01).
  return `<span class="listen-time__dot" aria-hidden="true">•</span><svg class="listen-time__clock" viewBox="0 0 36 36" aria-hidden="true">`
    + `<circle cx="18" cy="18" r="16"></circle><path d="M18 9.5V18l5.5 3.5"></path></svg>`
    + `<span class="listen-time"><span class="listen-time__words">${text(words)}</span>`
    + `<span class="listen-time__short">${text((name) => name[0])}</span>`
    + `${days ? `<span class="listen-time__days">${inDays} without a break</span>` : ''}</span>`;
}

// What the header says under a list's name: its size and how long it plays.
function savedListSummaryHtml(mode, count, seconds) {
  return `<span>${savedListCount(mode, count)}</span>${listenTimeHtml(seconds)}`;
}

// ---- The side bar

function openSavedListRef(mode) {
  if (mode === 'playlists') return libraryLooseTracksPageOpen() ? playlistPageRef(state.ui?.nonAlbumCollectionName) : '';
  return libraryLooseTracksPageOpen() ? '' : resolveViewAlbumTop(state.view);
}

function newSavedListButtonHtml(mode) {
  if (!savedListAllowed(mode, 'create')) return '';
  const label = `New ${SAVED_LIST_KINDS[mode].name}`;
  return ButtonComponent.renderActionButton({
    icon: 'add', presentation: 'bare', ariaLabel: label, title: label, attributes: { 'data-new-saved-list': mode },
  });
}

// The covers of a top's most played albums: four in a square, or the first alone where there are fewer.
function albumTopCoversHtml(covers = []) {
  const shown = covers.length < 4 ? covers.slice(0, 1) : covers;
  return `<span class="album-top-covers" data-covers="${shown.length}" aria-hidden="true">${(shown.length ? shown : [{}])
    .map((cover) => buildUtilityAlbumArtbox(cover, { label: '' })).join('')}</span>`;
}

function renderSavedListNavigation(mode, failure = '') {
  const list = document.getElementById('sidebar-list');
  if (!list) return;
  const tree = window.NavigationTree;
  const lists = savedLists.lists[mode];
  const open = openSavedListRef(mode);
  const playing = playingSavedList();
  const html = failure ? tree.renderEmpty({ text: failure })
    : lists ? (lists.map(({ ref, title, count, covers }) => tree.renderItem({
      action: true, variant: 'panel', key: ref, label: title, artworkHtml: mode === 'album-tops' ? albumTopCoversHtml(covers) : '', count, selected: ref === open, playing: playing?.ref === ref,
      attributes: { 'data-open-saved-list': ref, 'data-saved-list-mode': mode },
    })).join('') || tree.renderEmpty({ text: `No ${SAVED_LIST_KINDS[mode].heading} yet` })) : tree.renderSkeleton({ count: 3 });
  if (list.dataset.sidebarStructureSignature === html) return;
  list.dataset.sidebarVirtualized = 'false';
  list.innerHTML = html;
  // The Artists tree rebuilds from scratch when it returns.
  list.dataset.sidebarStructureSignature = html;
  list.albumHavenSidebarVirtualWindow = null;
}

function loadSavedLists(mode, { fresh = false } = {}) {
  if (!fresh && savedLists.requests[mode]) return savedLists.requests[mode];
  const asked = savedLists.asked[mode] = (savedLists.asked[mode] || 0) + 1;
  const request = requestSavedLists(SAVED_LIST_KINDS[mode].route).then(({ lists }) => {
    // An answer is shown unless a later question was answered first: a newer question alone keeps nothing back.
    if (asked < (savedLists.answered[mode] || 0)) return;
    savedLists.answered[mode] = asked;
    savedLists.lists[mode] = lists;
    lists.forEach(({ ref, title }) => { savedLists.titles[ref] = title; });
    if (state.ui.libraryNavigationMode === mode) renderSavedListNavigation(mode);
    syncPlayingSavedList();
  }).catch((error) => {
    if (savedLists.requests[mode] === request && !savedLists.lists[mode] && state.ui.libraryNavigationMode === mode) {
      renderSavedListNavigation(mode, error.message);
    }
  }).finally(() => { if (savedLists.requests[mode] === request) delete savedLists.requests[mode]; });
  savedLists.requests[mode] = request;
  return request;
}

// A list just made stands in the side bar from the answer that made it (owner 2027-01-01: an import showed nothing
// for a long time); the reading that follows brings its covers.
function holdNewSavedList(mode, list) {
  savedLists.titles[list.ref] = list.title;
  const lists = savedLists.lists[mode];
  if (!lists || lists.some((item) => item.ref === list.ref)) return;
  const name = String(list.title).toLowerCase();
  const at = lists.findIndex((item) => String(item.title).toLowerCase() > name);
  lists.splice(at < 0 ? lists.length : at, 0, { count: 0, covers: [], ...list });
  if (state.ui.libraryNavigationMode === mode) renderSavedListNavigation(mode);
}

async function showSavedListNavigation(mode) {
  renderSavedListNavigation(mode);
  // The live feed keeps a list that was read current.
  if (!savedLists.lists[mode]) await loadSavedLists(mode);
}

// `foundPath`: the song a playlist opens at.
function openSavedList(mode, ref, { foundPath = '' } = {}) {
  if (mode === 'playlists') {
    savedLists.playlist = null;
    openLooseTracksPage({ collectionName: `${PLAYLIST_PAGE_PREFIX}${ref}`, foundPath });
    return null;
  }
  // Asked for first: the side bar stays as it is until the top is there, instead of going by the gallery under the page.
  const opening = showAlbumTopGallery({ selected_album_top: ref });
  closeWhatLiesOverLists();
  return opening;
}

// Closed in place, never by a Back step: that one lands after the list's request has started, and brings the screen
// before it back over the list (owner 12-31: an import ended at the artists). `keep`: the playlist page stays.
function closeWhatLiesOverLists({ keep = '' } = {}) {
  const left = prepareMobileGalleryNavigation(keep);
  const page = getNonAlbumModalElements().overlay;
  if (!keep && page && !page.hidden) closeNonAlbumModal();
  if (document.getElementById('utility-modal')?.hidden === false) closeUtilityModal();
  if (document.getElementById('track-modal')?.hidden === false) closeTrackModal();
  return left;
}

// The gallery of one Album Top, or All artists.
function showAlbumTopGallery(request, push = true, options = {}) {
  return fetchAndRender(buildUrl({
    surface_request: 'albums', visible_library_categories: state.view?.visible_library_categories || [], ...request,
  }), push, options);
}

function handleSavedListClick(event) {
  const target = (name) => event.target.closest?.(`[${name}]`);
  const sort = target('data-album-top-sort');
  if (sort) { event.preventDefault(); openAlbumTopSortMenu(sort); return true; }
  const open = target('data-open-saved-list');
  const create = target('data-new-saved-list');
  const edit = target('data-edit-saved-list');
  if (!open && !create && !edit) return false;
  event.preventDefault();
  if (open) {
    const ref = open.getAttribute('data-open-saved-list');
    if (playingSavedList()?.ref === ref) void showPlayingInSavedList();
    else void openSavedList(open.getAttribute('data-saved-list-mode'), ref);
  }
  else if (create) openSavedListDialog(create.getAttribute('data-new-saved-list'));
  else void editSavedList(edit.getAttribute('data-edit-saved-list'));
  if (!edit && isArtistsDrawerMobileViewport()) closeArtistsDrawer({ restoreFocus: false });
  return true;
}

function savedListEditButtonHtml(mode, className) {
  if (!savedListAllowed(mode, 'manage')) return '';
  const label = `Edit ${SAVED_LIST_KINDS[mode].name}`;
  return ButtonComponent.renderActionButton({
    icon: 'edit', ariaLabel: label, title: label, className, attributes: { 'data-edit-saved-list': mode },
  });
}

// ---- The list the music is played from: `savedList` of the player's track, { mode, ref }

// The list a pressed song is in: the open playlist, or the Album Top whose album is open.
function savedListOfPress(button, album) {
  if (button.closest?.('#non-album-modal')) {
    const ref = playlistPageRef(state.ui?.nonAlbumCollectionName);
    return ref ? { mode: 'playlists', ref } : null;
  }
  const ref = album ? openSavedListRef('album-tops') : '';
  const key = ref && getAlbumPlaybackQueueRef(album);
  return key && flattenVisibleAlbums().some((shown) => getAlbumPlaybackQueueRef(shown) === key) ? { mode: 'album-tops', ref } : null;
}

function playingSavedList() {
  const { mode, ref } = state.player?.current?.savedList || {};
  if (!Object.hasOwn(SAVED_LIST_KINDS, mode || '') || isPlaybackLockedByAnotherTab()) return null;
  const lists = savedLists.lists[mode];
  // One deleted since is nothing to go back to.
  return lists && !lists.some((list) => list.ref === ref) ? null : { mode, ref };
}

// The list's songs, or its covers, and the way back to them.
const BACK_TO_LIST_ARROW = '<path d="M20.5 11v2.2a3.8 3.8 0 0 1-3.8 3.8H8"/><path d="m11.5 13-4 4 4 4"/>';
const BACK_TO_LIST_SHAPES = {
  playlists: `<path d="M3.5 4h17M3.5 8.5h11"/>${BACK_TO_LIST_ARROW}`,
  'album-tops': `<rect x="3.5" y="2.5" width="7" height="7" rx="1.6"/><rect x="13.5" y="2.5" width="7" height="7" rx="1.6"/>${BACK_TO_LIST_ARROW.replace('11v2.2', '12.5v.7')}`,
};
let shownPlayingSavedList = '';
// Every player update asks; the page is touched only when the playing list or its name changed.
function syncPlayingSavedList() {
  document.documentElement?.toggleAttribute?.('data-music-sounds', Boolean(state.player?.lastKnownWasPlaying));
  const playing = playingSavedList();
  const title = playing ? savedLists.titles[playing.ref] || `the ${SAVED_LIST_KINDS[playing.mode].name}` : '';
  const key = playing ? `${playing.mode}:${playing.ref}:${title}` : '';
  if (key === shownPlayingSavedList) return;
  shownPlayingSavedList = key;
  document.querySelectorAll('#shell-navigation-rail [data-library-navigation-mode]').forEach((button) => {
    const mark = button.querySelector('.playing-mark');
    if (button.dataset.libraryNavigationMode !== playing?.mode) mark?.remove();
    else if (!mark) button.insertAdjacentHTML('beforeend', window.NavigationTree.renderPlayingMark());
  });
  const back = document.getElementById('player-saved-list');
  if (back) {
    back.hidden = !playing;
    if (playing) {
      back.title = `Back to ${title}`;
      back.setAttribute('aria-label', back.title);
      back.firstElementChild.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true" data-icon="${playing.mode}">${BACK_TO_LIST_SHAPES[playing.mode]}</svg>`;
    }
  }
  const { libraryNavigationMode: shown } = state.ui;
  if (savedLists.lists[shown]) renderSavedListNavigation(shown);
}

// Back to the playing song in its playlist, or to the playing album in its Album Top (owner 2026-12-29).
async function showPlayingInSavedList() {
  const playing = playingSavedList();
  if (!playing) return;
  const { mode, ref } = playing;
  const isOpen = () => openSavedListRef(mode) === ref;
  const { path } = state.player.current;
  const album = { key: String(state.player.playbackQueue?.albumRef || '') };
  if (mode === 'playlists') {
    closeWhatLiesOverLists({ keep: 'non-album' });
    const row = isOpen() && looseTracksRowFor(path);
    if (row) {
      startLooseTracksFoundFlash(path, { inView: standsInView(row, findAlbumTrackTableScroller(row)) });
      flashLooseTracksFoundRow();
    } else openSavedList(mode, ref, { foundPath: path });
    return;
  }
  const scroll = document.getElementById('albums-scroll');
  // The top's gallery can still be there under what was opened over it.
  if (resolveViewAlbumTop(state.view) === ref && findReturnAlbum(album)) {
    if (closeWhatLiesOverLists()) pushBrowserViewState(state.view);
  } else await openSavedList(mode, ref);
  if (!isOpen() || !album.key) return;
  const key = findReturnAlbum(album)?.album.key;
  const card = key && [...scroll.querySelectorAll('.album-card [data-album-key]')].find((item) => item.dataset.albumKey === key)?.closest('.album-card');
  if (standsInView(card, scroll)) return;
  // Neither the top's first albums nor the way down to the playing one is painted.
  getReturnPlaceOwner()?.hide();
  try {
    // An album further down than what is read: the gallery's own next pages, as if it were scrolled to its end.
    while (isOpen() && !findReturnAlbum(album)) {
      scroll.scrollTop = scroll.scrollHeight;
      // The scroll itself may have asked for that page already.
      if (!await loadNextRootGalleryPage() && !isRootGalleryPageRequestLoading()) return;
      await waitForReturnFrame();
    }
    if (isOpen()) await returnToPlace({ top: 1, offset: PLAYING_ALBUM_OFFSET_PX, album });
  } finally { getReturnPlaceOwner()?.done(); }
}

// Whole and uncovered: a list's own sticky head can lie over its first rows.
function standsInView(element, scroller) {
  if (!element || !scroller) return false;
  const [box, view] = [element, scroller].map((part) => part.getBoundingClientRect());
  const top = document.elementFromPoint(box.left + box.width / 2, box.top + 2);
  return box.height > 0 && box.top >= view.top && box.bottom <= view.bottom && element.contains(top);
}

// ---- The playlist page (openNonAlbumModal asks these for a page key that names a playlist)

// The page of a section whose last list was deleted: nothing is selected, and the side bar stays in that section.
const noSavedListRef = (mode) => `none-${mode}`;
const noSavedListPages = Object.fromEntries(Object.entries(SAVED_LIST_KINDS).map(([mode, { heading }]) => (
  [noSavedListRef(mode), { ref: noSavedListRef(mode), title: heading, count: 0, rows: [], after: null, none: true }])));

function openPlaylist(pageKey) {
  const ref = playlistPageRef(pageKey);
  if (noSavedListPages[ref]) return noSavedListPages[ref];
  return ref && savedLists.playlist?.ref === ref ? savedLists.playlist : null;
}

function playlistPageTitle(pageKey) {
  return openPlaylist(pageKey)?.title || savedLists.titles[playlistPageRef(pageKey)] || 'Playlist';
}

// The phone's page header takes the place of the playlist's own.
function syncMobilePlaylistHeader(header, page) {
  const shown = page?.kind === 'non-album' && openPlaylist(page.collectionName)?.none === false;
  const actions = header.querySelector('[data-playlist-actions]');
  if (shown) {
    const { count, seconds } = openPlaylist(page.collectionName);
    header.querySelector('#mobile-page-summary').innerHTML = savedListSummaryHtml('playlists', count, seconds);
  }
  if (!shown) actions?.remove();
  else if (!actions) {
    header.insertAdjacentHTML('beforeend', `<div class="gallery-bar__actions" data-playlist-actions>${savedListEditButtonHtml('playlists', 'gallery-action-button')}</div>`);
  }
}

// A window narrowed to a phone's width moves the open playlist into the phone's page with the rows it has (owner
// 2027-01-01: drawing thousands of them again froze the page). Says whether it did.
function presentDrawnPlaylistPage() {
  const collectionName = String(state.ui?.nonAlbumCollectionName || '').trim();
  const playlist = state.ui?.nonAlbumLibraryWide ? openPlaylist(collectionName) : null;
  const { table } = getNonAlbumModalElements();
  if (!playlist || playlist.none || !table?.querySelector('.compact-data-table-body')) return false;
  const scrolled = table.closest('.non-album-modal-table-wrap')?.scrollTop || 0;
  presentMobilePage({
    ...mobilePageDescriptor('non-album', null, { libraryWide: true, collectionName, navigationSource: state.ui.nonAlbumNavigationSource }),
    title: playlistPageTitle(collectionName), subtitle: savedListCount('playlists', playlist.count),
  });
  // The page scrolls in another box now.
  const scroller = findAlbumTrackTableScroller(table);
  if (scroller && scrolled) scroller.scrollTop = scrolled;
  return true;
}

let playlistReads = 0;
async function loadPlaylistPage(pageKey, { more = false, through = '' } = {}) {
  const ref = playlistPageRef(pageKey);
  const held = openPlaylist(pageKey);
  if (held?.none) return [];
  const after = more ? held?.after : 0;
  if (more && !after) return [];
  const read = more ? playlistReads : ++playlistReads;
  const answer = await requestSavedLists(`/playlists/${encodeURIComponent(ref)}/songs?after=${after || 0}${through && `&through=${encodeURIComponent(through)}`}`);
  // Another playlist was opened, or this one was read again, while the page was on its way.
  if (read !== playlistReads || (more && openPlaylist(pageKey) !== held)) return [];
  const rows = answer.library_non_album_tracks || [];
  savedLists.playlist = more
    ? Object.assign(held, { rows: held.rows.concat(rows), after: answer.after })
    : { ref, title: answer.list.title, count: answer.list.count, seconds: answer.duration_seconds, rows, after: answer.after, none: false };
  return rows;
}

// A page that opens is drawn more than once while its songs are on their way; they are read once.
let openingPlaylist = null;
function readOpeningPlaylist(pageKey, through) {
  if (openingPlaylist?.pageKey !== pageKey || openingPlaylist.through !== through) {
    const opening = { pageKey, through };
    openingPlaylist = opening;
    opening.rows = loadPlaylistPage(pageKey, { through }).finally(() => { if (openingPlaylist === opening) openingPlaylist = null; });
  }
  return openingPlaylist.rows;
}

let playlistPageEndObserver = null;
// Later pages join the drawn table as its end comes near.
function observePlaylistPageEnd(table, plan, pageKey) {
  playlistPageEndObserver?.disconnect();
  playlistPageEndObserver = null;
  const held = openPlaylist(pageKey);
  const last = table.querySelector('.compact-data-table-body')?.lastElementChild;
  if (!held?.after || !last || typeof IntersectionObserver !== 'function') return;
  const current = () => openPlaylist(pageKey) === held && last.isConnected;
  const observer = new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return;
    observer.disconnect();
    const drawn = held.rows.length;
    loadPlaylistPage(pageKey, { more: true }).then((rows) => {
      if (!current()) return;
      const done = () => {
        nonAlbumTrackSelectionController?.refreshRows?.();
        observePlaylistPageEnd(table, plan, pageKey);
      };
      const chunks = [];
      for (let at = 0; at < rows.length; at += LOOSE_TRACKS_ROWS_PER_CHUNK) {
        chunks.push({ groupIndex: 0, items: rows.slice(at, at + LOOSE_TRACKS_ROWS_PER_CHUNK), startingIndex: drawn + at, rowOffset: drawn + at });
      }
      // A page whose songs have no working file adds no rows; the next one may.
      if (chunks.length) appendNonAlbumTrackChunks(table, plan, chunks, { current, done, stopped() {} });
      else done();
    }).catch((error) => { if (current()) showToast(error.message, 'error', 3200); });
  // Within the box the table scrolls in: against the window the margin would add nothing, and the next songs would
  // be asked for only once the last row is on screen.
  }, { root: findAlbumTrackTableScroller(last) || null, rootMargin: '0px 0px 1200px 0px' });
  observer.observe(last);
  playlistPageEndObserver = observer;
}

// ---- Changes: this tab's own and those the live feed reports

// A renamed list keeps its entries on screen; only its name is drawn anew.
function showSavedListTitle(mode, title) {
  if (mode === 'playlists') {
    const held = openPlaylist(state.ui.nonAlbumCollectionName);
    if (!held || held.title === title) return;
    held.title = title;
    refreshOpenLooseTracksPage();
  } else if (state.view.album_top && state.view.album_top.title !== title) {
    state.view.album_top = { ...state.view.album_top, title };
    updateGalleryMainChrome();
  }
}

// `changed`, when known, names the lists that did: the open one is read again only when it is among them and its
// entries are not the ones already read.
async function refreshSavedLists(mode, changed = null) {
  const ref = openSavedListRef(mode);
  // This tab takes songs out of the open playlist and its rows itself.
  if (ref && changed?.has(ref) && (playlistRemovals.has(ref) || savedLists.playlist?.moves)) return;
  const listed = () => savedLists.lists[mode]?.find((item) => item.ref === ref);
  const before = listed()?.changed;
  const known = savedLists.lists[mode];
  const reading = known || state.ui.libraryNavigationMode === mode ? loadSavedLists(mode, { fresh: true }) : null;
  if (changed?.has(ref) && before) {
    await reading;
    if (openSavedListRef(mode) !== ref) return;
    if (savedLists.lists[mode] && !listed()) {
      savedListRemoved(mode, ref, known);
      return;
    }
    if (listed()?.changed === before) {
      showSavedListTitle(mode, listed().title);
      return;
    }
  }
  if (!ref) {
    if (mode === 'playlists') savedLists.playlist = null;
    return;
  }
  if (changed && !changed.has(ref)) return;
  if (mode === 'playlists') {
    void loadPlaylistPage(state.ui.nonAlbumCollectionName).then(refreshOpenLooseTracksPage)
      .catch((error) => { if (error.gone) savedListRemoved(mode, ref, known); });
  } else void reloadAlbumTop();
}

// The open playlist's rows leave the table in place: the page keeps its scroll and reads no songs again.
const playlistRemovals = new Set();
async function removeFromPlaylist(entries) {
  const pageKey = state.ui.nonAlbumCollectionName;
  const held = openPlaylist(pageKey);
  if (!held || playlistRemovals.has(held.ref)) return;
  playlistRemovals.add(held.ref);
  try {
    const { list, changed } = await changeSavedList('playlists', 'DELETE', `${held.ref}/items`, { track_ids: entries.map(({ id }) => id) });
    const gone = new Set(entries.map(({ id }) => id));
    const seconds = (rows) => rows.reduce((sum, row) => sum + (Number(row.duration_seconds) || 0), 0);
    const left = held.rows.filter((row) => !gone.has(row.cue_segment_ref || row.track_id));
    Object.assign(held, { seconds: held.seconds - seconds(held.rows) + seconds(left), rows: left, count: list.count });
    if (openPlaylist(pageKey) === held) {
      if (!left.length && held.after) await loadPlaylistPage(pageKey);
      refreshOpenLooseTracksPage();
    }
    showToast(`${savedListCount('playlists', changed)} removed from ${list.title}`);
    await loadSavedLists('playlists', { fresh: true });
  } catch (error) {
    showToast(error.message, 'error', 3200);
  } finally {
    playlistRemovals.delete(held.ref);
  }
}

// ---- A playlist's songs are moved by the handles of their rows, with a pointer or the arrow keys

function songGripHtml(title) {
  const label = escapeHtml(`Move ${title || 'this song'}`);
  return `<button type="button" class="album-track-table__grip" data-move-song aria-label="${label}">${ALBUM_GRIP_SVG}</button>`;
}

function letSongsMove(table) {
  const rowOf = (event) => event.target.closest('[data-move-song]')?.closest('[role="row"]');
  table.addEventListener('pointerdown', (event) => {
    const row = rowOf(event);
    if (row && event.button === 0) liftSong(event, row, nonAlbumTrackSelectionController?.rowsWith(row) || [row]);
  });
  table.addEventListener('keydown', (event) => {
    const row = rowOf(event);
    if (!row) return;
    const from = placeOfSong(row);
    if (moveInGridByKey(event, row.parentElement, row)) songMoved(from, placeOfSong(row));
    // The table's own arrow keys select rows.
    if (event.defaultPrevented) event.stopImmediatePropagation();
  }, true);
}

const placeOfSong = (row) => [...row.parentElement.children].indexOf(row);

// The row itself is moved in its list; `rows` go together to another playlist.
function liftSong(event, row, rows) {
  const from = placeOfSong(row);
  carryAlbum(event, { item: row, lifted: row, grid: row.parentElement, elsewhere: songsForPlaylist(rows),
    onEnd: (moved) => { if (moved && row.isConnected) songMoved(from, placeOfSong(row)); } });
}

let songMoves = Promise.resolve();
// The row stands in its new place already. Moves are saved one after another, each by the song now above it.
function songMoved(from, to) {
  const pageKey = state.ui.nonAlbumCollectionName;
  const held = openPlaylist(pageKey);
  if (!held || from === to) return;
  const [song] = held.rows.splice(from, 1);
  held.rows.splice(to, 0, song);
  nonAlbumTrackSelectionController?.refreshRows?.();
  held.moves = (held.moves || 0) + 1;
  const move = { track_id: song.song_id, after_id: held.rows[to - 1]?.song_id ?? null };
  songMoves = songMoves.then(() => changeSavedList('playlists', 'POST', `${held.ref}/items/reorder`, move)).catch((error) => {
    held.moveFailed = true;
    showToast(error.message, 'error', 3200);
  }).then(async () => {
    if (held.moves === 1) await loadSavedLists('playlists', { fresh: true });
    held.moves -= 1;
    // What was not saved goes back to where it was.
    if (!held.moves && held.moveFailed && openPlaylist(pageKey) === held) {
      held.moveFailed = false;
      await loadPlaylistPage(pageKey).then(refreshOpenLooseTracksPage).catch(() => {});
    }
  });
}

const removedSavedLists = new Set();
// An open list that was deleted gives way to its neighbour in the side panel, `known`. The deletion itself and
// the live feed both report it; the first report moves on.
function savedListRemoved(mode, ref, known = savedLists.lists[mode] || []) {
  savedLists.lists[mode] = savedLists.lists[mode]?.filter((item) => item.ref !== ref);
  // What plays from it plays to its end, the album of a top or the song of a playlist, and nothing follows it
  // (owner 2027-01-01).
  const queue = state.player?.playbackQueue;
  const playing = queue?.tracks?.[0]?.savedList;
  if (playing?.mode === mode && String(playing.ref) === String(ref)) queue.playbackContext = null;
  syncPlayingSavedList();
  if (openSavedListRef(mode) === ref && !removedSavedLists.has(ref)) {
    removedSavedLists.add(ref);
    const place = known.findIndex((item) => item.ref === ref);
    const next = known[place + 1] || known[place - 1];
    if (next) void openSavedList(mode, next.ref);
    else {
      openLooseTracksPage({ collectionName: `${PLAYLIST_PAGE_PREFIX}${noSavedListRef(mode)}` });
      // The deleted top's gallery is not kept under the page.
      if (mode === 'album-tops') void showAlbumTopGallery({ all_artists_active: true }, false);
    }
  }
  void setLibraryNavigationMode(mode);
}

// ---- The dialog

// A click anywhere on a found row adds its song or album. Only the X beside a row in the list takes it out
// (owner 2026-12-29).
// An album that the switch for new albums has just brought into the Edit list (owner 2027-01-01): a cover with the
// arrow that brought it, and the words.
const AUTO_ADDED_MARK = '<span class="saved-list-entry__auto"><svg viewBox="0 0 20 20" aria-hidden="true"><rect x="2.5" y="7" width="10.5" height="10.5" rx="2.2"/><path d="M17.5 12.5V7a3.5 3.5 0 0 0-3.5-3.5h-3.5"/><path d="m12.5 1.5-2 2 2 2"/></svg>Added automatically</span>';

function savedListEntryHtml(mode, item, { chosen, selected, number = 0 }) {
  const mark = chosen ? (item.added_automatically ? AUTO_ADDED_MARK : '')
    : `<span class="ui-button ui-button--icon action-button action-button--bare" role="img" aria-label="Add">${ButtonComponent.renderIconSvg('add', { className: 'action-button__icon' })}</span>`;
  const row = window.NavigationTree.renderItem({
    variant: 'wide',
    action: true,
    key: String(item.id),
    label: item.title || '',
    selected,
    // An album has its year after its artist; one found by a song on it names that song.
    subtitle: (mode === 'playlists' ? [item.artist, item.album] : [item.artist, item.year, item.song && `“${item.song}”`])
      .filter(Boolean).join(' • '),
    artworkHtml: buildUtilityAlbumArtbox({ cover_ref: item.cover_ref }, { label: '' }),
    trailingHtml: mark,
    attributes: { 'data-saved-list-entry': String(item.id) },
  });
  const remove = chosen ? ButtonComponent.renderActionButton({ ariaLabel: `Remove ${item.title || ''}`, icon: 'close', presentation: 'bare',
    attributes: { 'data-saved-list-remove': String(item.id) } }) : '';
  // An album's number in the top is also what it is dragged by.
  const place = number ? `<button type="button" class="saved-list-entry__number" data-move-album="${escapeHtml(String(item.id))}" aria-label="${escapeHtml(`Move ${item.title || ''}`)}"><span data-album-number>${number}</span>${ALBUM_GRIP_SVG}</button>` : '';
  return `<div class="saved-list-entry${mode === 'playlists' ? ' saved-list-entry--song' : ''}${chosen ? ' saved-list-entry--chosen' : ''}${number ? ' saved-list-entry--numbered' : ''}"${
    number ? ` data-entry-id="${escapeHtml(String(item.id))}"` : ''}>${place}${row}${remove}</div>`;
}

function savedListCountText(mode, held, chosen) {
  const unit = mode === 'playlists' ? 'song' : 'album';
  const added = [...chosen.keys()].filter((id) => !held.has(id)).length;
  const removed = [...held].filter((id) => !chosen.has(id)).length;
  return [[added, 'added'], [removed, 'removed']].filter(([number]) => number)
    .map(([number, what]) => `${number.toLocaleString('en-US')} ${unit}${number === 1 ? '' : 's'} ${what}`).join(' · ');
}

function savedListDialogHtml(title, settingsHtml) {
  return `<div class="saved-list-form">
    <label class="saved-list-form__field"><span>Name</span><input type="text" maxlength="100" value="${escapeHtml(title)}" data-saved-list-title></label>
    ${settingsHtml}
    ${document.getElementById('saved-list-search-field').innerHTML}
    <p class="saved-list-form__count" role="status" data-saved-list-count></p>
    <div class="navigation-tree navigation-tree--choice" data-saved-list-entries aria-live="polite"></div>
    <input type="file" accept="${PLAYLIST_FILE_TYPES}" multiple hidden data-saved-list-files></div>`;
}

// Searches the library for songs or albums to add while a name is typed: `show` gets what was found, or null for no
// search. Returns what ends it.
function searchLibraryWhileTyping(input, mode, show) {
  let timer = 0;
  let generation = 0;
  const stop = () => { clearTimeout(timer); generation += 1; };
  input.addEventListener('input', () => {
    stop();
    const query = input.value.trim();
    const asked = generation;
    if (query.length < 2) { show(null); return; }
    timer = setTimeout(() => {
      requestSavedLists(`/library/list-search?${new URLSearchParams({ q: query, kind: SAVED_LIST_KINDS[mode()].kind })}`)
        .then((answer) => { if (asked === generation) show(answer.found); })
        .catch((error) => { if (asked === generation) document.getElementById('app-form-error').textContent = error.message; });
    }, SAVED_LIST_SEARCH_DELAY_MS);
  });
  return stop;
}

// The albums of a list are moved by their numbers, with a pointer or the arrow keys; `arranged` gets their ids.
function letAlbumsMove(list, arranged) {
  const entryOf = (event) => event.target.closest('[data-move-album]')?.closest('[data-entry-id]');
  const done = () => arranged([...list.children].map((entry) => entry.dataset.entryId).filter(Boolean));
  list.addEventListener('pointerdown', (event) => {
    const item = entryOf(event);
    if (item && event.button === 0) carryAlbum(event, { item, lifted: item, grid: list, onEnd: (moved) => { if (moved) done(); } });
  });
  list.addEventListener('keydown', (event) => {
    const item = entryOf(event);
    if (!item || !moveInGridByKey(event, list, item)) return;
    done();
    // The list may have been drawn anew.
    list.querySelector(`[data-entry-id="${item.dataset.entryId}"] [data-move-album]`)?.focus();
  });
}

// `saved` (with the entries it holds) edits that list; without it a new one is made. Nothing is written before Save.
// `entries` start a new list with songs or albums already chosen.
function openSavedListDialog(mode, saved = null, entries = []) {
  const { name, ids, find } = SAVED_LIST_KINDS[mode];
  const chosen = new Map((saved?.entries || entries).map((item) => [item.id, item]));
  const held = new Set(saved ? chosen.keys() : []);
  let found = null;
  let stopSearch = null;
  let files = null;
  let remove = false;
  let extra = null;
  // An Album Top's settings: as they were, and as they are chosen here.
  const isTop = mode === 'album-tops';
  const before = saved?.settings || (isTop ? NEW_ALBUM_TOP_SETTINGS : {});
  const settings = { ...before };
  // The albums in the order chosen; those added since come where that order puts them.
  const listed = () => (isTop ? sortAlbumTopEntries(chosen.values(), settings.order) : [...chosen.values()]);
  const changed = (content) => content.querySelector('[data-saved-list-title]').value.trim() !== saved.title
    || settings.moved || Object.keys(before).some((key) => settings[key] !== before[key]) || savedListCountText(mode, held, chosen);
  // What Save compares to tell a rename from new entries.
  if (saved && !savedLists.lists[mode]) void loadSavedLists(mode);
  // The list this dialog works on: a new one is made once, also when adding its entries has to be tried again.
  let list = saved;
  const finished = showAppFormDialog({
    title: `${saved ? 'Edit' : 'New'} ${name}`,
    submitLabel: saved ? 'Save' : 'Create',
    submitEnabled: Boolean(saved),
    // A top that exists is sorted from its gallery's own menu (owner 2027-01-01); a new one has no cover numbers to set yet.
    contentHtml: savedListDialogHtml(saved?.title || '', isTop ? albumTopSettingsHtml(settings, { made: Boolean(saved) }) : ''),
    onMount(content, controls) {
      const field = (key) => content.querySelector(key === 'search' ? 'input[type="search"]' : `[data-saved-list-${key}]`);
      Object.assign(field('search'), { placeholder: find, ariaLabel: find });
      const draw = () => {
        const items = found || listed();
        field('entries').innerHTML = items.map((item, index) => savedListEntryHtml(mode, item,
          { chosen: chosen.has(item.id), selected: Boolean(found) && chosen.has(item.id), number: isTop && !found ? index + 1 : 0 })).join('')
          || (found ? window.NavigationTree.renderEmpty({ text: 'No match found' }) : '');
        // During a search the count leads to the entries themselves, which show when nothing is searched.
        const count = savedListCountText(mode, held, chosen);
        field('count').innerHTML = found && chosen.size
          ? ButtonComponent.renderButton({ label: count || 'Show all', size: 'small', attributes: { 'data-saved-list-show': true } })
          : escapeHtml(count);
      };
      const submit = document.getElementById('app-form-submit');
      const leave = (action) => { action(); document.getElementById('app-form-cancel').click(); };
      field('title').addEventListener('input', (event) => controls.setSubmitEnabled(Boolean(event.target.value.trim())));
      field('title').addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); submit.click(); } });
      stopSearch = searchLibraryWhileTyping(field('search'), () => mode, (answer) => { found = answer; draw(); });
      field('entries').addEventListener('click', (event) => {
        const key = event.target.closest('[data-saved-list-remove]')?.dataset.savedListRemove;
        const row = event.target.closest('[data-saved-list-entry]');
        const item = (found || [...chosen.values()]).find((entry) => String(entry.id) === (key || row?.dataset.savedListEntry));
        if (!item || event.target.closest('[data-move-album]') || (!key && chosen.has(item.id))) return;
        if (key) chosen.delete(item.id);
        else chosen.set(item.id, item);
        draw();
        field('search').focus();
      });
      field('count').addEventListener('click', (event) => {
        if (!event.target.closest('[data-saved-list-show]')) return;
        field('search').value = '';
        field('search').dispatchEvent(new Event('input', { bubbles: true }));
        field('search').focus();
      });
      field('files').addEventListener('change', (event) => {
        if (event.target.files.length) leave(() => { files = [...event.target.files]; });
      });
      if (isTop) {
        showAlbumTopSettings(content, settings);
        // What the switch for new albums added, and takes away again.
        let offered = [];
        // The order the albums were moved into is the owner's own; the dropdown then says so.
        letAlbumsMove(field('entries'), (order) => {
          order.forEach((id, index) => chosen.set(Number(id), { ...chosen.get(Number(id)), own_place: index + 1 }));
          Object.assign(settings, { order: ALBUM_TOP_BY_HAND, arranged: true, moved: true });
          showAlbumTopSettings(content, settings);
        });
        // On the form itself: the dialog around it stays from one opening to the next.
        content.firstElementChild.addEventListener('click', (event) => {
          const toggle = event.target.closest('.gallery-switch');
          const choice = event.target.closest('[data-album-top-order-choice]');
          if (toggle) {
            const key = toggle.id.replace('album-top-', '');
            settings[key] = !settings[key];
            showAlbumTopSettings(content, settings);
            if (key !== 'load_new_albums' || !saved?.newer?.length || before.load_new_albums) return;
            // What the top's artists released since comes with it, to be seen and taken out before Save.
            if (settings.load_new_albums) {
              offered = saved.newer.filter((album) => !chosen.has(album.id));
              offered.forEach((album) => chosen.set(album.id, { ...album, added_automatically: true }));
            } else offered.forEach((album) => chosen.delete(album.id));
            draw();
          } else if (choice) {
            settings.order = choice.dataset.albumTopOrderChoice;
            showAlbumTopSettings(content, settings);
            draw();
          }
        });
      }
      const canImport = window.AlbumHavenCapabilities?.allows?.('integration.local_playlists.analyze') !== false;
      if (saved || canImport) {
        const holder = document.createElement('div');
        holder.innerHTML = ButtonComponent.renderButton({ label: saved ? 'Delete' : 'Import file', variant: saved ? 'destructive' : 'secondary', className: 'saved-list-form__extra' });
        extra = holder.firstElementChild;
        extra.addEventListener('click', () => (saved ? leave(() => { remove = true; }) : field('files').click()));
        document.getElementById('app-form-cancel').before(extra);
      }
      draw();
    },
    onClose() { stopSearch?.(); extra?.remove(); },
    async onSubmit(content) {
      const title = content.querySelector('[data-saved-list-title]').value;
      const { order, moved } = settings;
      const switches = isTop ? albumTopSwitchesOf(settings) : {};
      // Moved in this window, its order goes with the albums below.
      const byHand = isTop && moved && order === ALBUM_TOP_BY_HAND;
      if (!list) ({ list } = await changeSavedList(mode, 'POST', '', { title, ...(isTop ? { ...switches, ...(byHand ? {} : { order }) } : {}) }));
      else {
        const edits = { ...(title.trim() !== list.title ? { title } : {}),
          ...(isTop && !byHand && order !== before.order ? { order } : {}),
          ...Object.fromEntries(Object.entries(switches).filter(([key, value]) => value !== before[key])) };
        if (Object.keys(edits).length) await changeSavedList(mode, 'PATCH', list.ref, edits);
      }
      const added = [...chosen.keys()].filter((id) => !held.has(id));
      const dropped = [...held].filter((id) => !chosen.has(id));
      if (dropped.length) await changeSavedList(mode, 'DELETE', `${list.ref}/items`, { [ids]: dropped });
      if (added.length) await changeSavedList(mode, 'POST', `${list.ref}/items`, { [ids]: added });
      if (byHand) await changeSavedList(mode, 'PATCH', list.ref, { album_ids: listed().map(({ id }) => id) });
      return list;
    },
  });
  return finished.then(async (done) => {
    if (files) return openPlaylistImport(files);
    if (remove) return deleteSavedList(mode, saved);
    if (!done) {
      // Closed after its entries could not be added: the made list is there.
      if (list && !saved) refreshSavedLists(mode);
      return null;
    }
    if (saved) {
      void refreshSavedLists(mode, new Set([saved.ref]));
    } else {
      holdNewSavedList(mode, list);
      void loadSavedLists(mode, { fresh: true });
      openSavedList(mode, list.ref);
    }
    return list;
  });
}

async function editSavedList(mode) {
  const ref = openSavedListRef(mode);
  if (mode === 'album-tops') {
    const top = state.view.album_top || {};
    let entries;
    let newer;
    try { ({ albums: entries, newer } = await readAlbumTopAlbums(ref, { newer: !top.load_new_albums })); } catch (error) {
      showToast(error.message, 'error', 3200);
      return null;
    }
    if (openSavedListRef(mode) !== ref) return null;
    return openSavedListDialog(mode, { ref, title: top.title || '', entries, newer,
      settings: { order: top.order, arranged: top.arranged === true, ...albumTopSwitchesOf(top) } });
  }
  const held = openPlaylist(state.ui.nonAlbumCollectionName);
  if (!held) return null;
  // The rows read so far: a long playlist lists more once it is scrolled.
  return openSavedListDialog(mode, { ref, title: held.title,
    entries: held.rows.map((row) => ({ id: row.song_id, title: row.title, artist: row.artist, album: row.album, cover_ref: row.cover_ref })) });
}

async function deleteSavedList(mode, saved) {
  const confirmed = await showAppFormDialog({ title: `Delete ${saved.title}?`, submitLabel: 'Delete', danger: true,
    description: 'Your music files stay.',
    // Already gone: an earlier press deleted it and only its answer was lost.
    onSubmit: () => changeSavedList(mode, 'DELETE', saved.ref).catch((error) => { if (!error.gone) throw error; }) });
  if (confirmed) savedListRemoved(mode, saved.ref);
  return confirmed;
}

// ---- Send to: the item of a right-click menu whose second layer lists the account's playlists or Album Tops

function sendToListItemHtml(mode, entries) {
  if (!entries.length || !savedListAllowed(mode, 'items.manage')) return '';
  return `<div class="send-to-list" data-send-to-list="${mode}"><button type="button" class="album-card-context-menu-item" data-send-to-list-open aria-haspopup="menu" aria-expanded="false">Send to ${SAVED_LIST_KINDS[mode].name}<span aria-hidden="true">›</span></button><div class="album-card-context-menu send-to-list__menu" role="menu" aria-label="${SAVED_LIST_KINDS[mode].heading}" hidden></div></div>`;
}

function sendToListRowsHtml(mode) {
  const row = (label, attributes) => `<button type="button" role="menuitem" class="album-card-context-menu-item" title="${escapeHtml(label)}" ${attributes}>${escapeHtml(label)}</button>`;
  const lists = savedLists.lists[mode];
  const note = !lists ? (savedLists.requests[mode] ? 'Loading…' : 'Your lists could not be read.')
    : lists.length ? '' : `No ${SAVED_LIST_KINDS[mode].heading} yet`;
  return (savedListAllowed(mode, 'create') ? row(`New ${SAVED_LIST_KINDS[mode].name}…`, 'data-send-to-new-list') : '')
    + (lists || []).map(({ ref, title }) => row(title, `data-send-to-list-ref="${escapeHtml(ref)}"`)).join('')
    + (note ? `<p class="send-to-list__note" role="status">${note}</p>` : '');
}

// The second layer opens beside its item, on the side with room, and stays on screen.
function drawSendToList(item) {
  const menu = item.querySelector('.send-to-list__menu');
  menu.innerHTML = sendToListRowsHtml(item.dataset.sendToList);
  menu.hidden = false;
  menu.style.top = '';
  menu.classList.remove('send-to-list__menu--left');
  if (menu.getBoundingClientRect().right > window.innerWidth - POINTER_MENU_EDGE_MARGIN_PX) menu.classList.add('send-to-list__menu--left');
  const { top, bottom } = menu.getBoundingClientRect();
  const over = Math.min(Math.max(0, bottom - pointerMenuBottomLimit()), Math.max(0, top - POINTER_MENU_EDGE_MARGIN_PX));
  menu.style.top = `${menu.offsetTop - over}px`;
}

async function openSendToList(item) {
  const opener = item.querySelector('[data-send-to-list-open]');
  if (opener.getAttribute('aria-expanded') === 'true') return;
  opener.setAttribute('aria-expanded', 'true');
  const mode = item.dataset.sendToList;
  const reading = savedLists.lists[mode] ? null : loadSavedLists(mode);
  drawSendToList(item);
  if (!reading) return;
  await reading;
  if (item.isConnected && opener.getAttribute('aria-expanded') === 'true') drawSendToList(item);
}

function closeSendToList(item) {
  if (!item) return;
  item.querySelector('[data-send-to-list-open]').setAttribute('aria-expanded', 'false');
  item.querySelector('.send-to-list__menu').hidden = true;
}

// Set up once per menu; the menu's `sendEntries` are what it was opened on, and `close` hides it.
function installSendToList(menu, close) {
  menu.addEventListener('mouseover', (event) => {
    const item = event.target.closest('[data-send-to-list]');
    if (item) void openSendToList(item);
    // The menu's own edge, on the way to the second layer, closes nothing.
    else if (event.target.closest('.album-card-context-menu-item')) closeSendToList(menu.querySelector('[data-send-to-list]'));
  });
  menu.addEventListener('click', (event) => {
    if (event.target.closest('[data-remove-from-playlist]')) {
      close();
      void removeFromPlaylist(menu.sendEntries);
      return;
    }
    const item = event.target.closest('[data-send-to-list]');
    if (!item) return;
    // The page's own click handlers close every menu.
    event.stopPropagation();
    const mode = item.dataset.sendToList;
    const ref = event.target.closest('[data-send-to-list-ref]')?.dataset.sendToListRef;
    const entries = menu.sendEntries;
    if (ref) { close(); void sendToSavedList(mode, ref, entries); }
    else if (event.target.closest('[data-send-to-new-list]')) { close(); void openSavedListDialog(mode, null, entries); }
    else if (event.target.closest('[data-send-to-list-open]')) void openSendToList(item);
  });
}

async function sendToSavedList(mode, ref, entries) {
  try {
    const { list, changed } = await changeSavedList(mode, 'POST', `${ref}/items`, { [SAVED_LIST_KINDS[mode].ids]: entries.map(({ id }) => id) });
    showToast(changed ? `${savedListCount(mode, changed)} added to ${list.title}` : `Already in ${list.title}`);
    if (changed) refreshSavedLists(mode, new Set([ref]));
  } catch (error) {
    showToast(error.message, 'error', 3200);
  }
}

// Songs being dragged, as a label beside the pointer: `follow` says whether they are over the side panel's
// playlists, and `end` adds them to the one they are let go on, as by Send to Playlist.
function songsForPlaylist(rows) {
  const entries = songEntriesOfRows(rows);
  if (!entries.length || state.ui.libraryNavigationMode !== 'playlists' || !savedListAllowed('playlists', 'items.manage')) return null;
  const label = document.createElement('div');
  label.className = 'album-card-context-menu carried-songs';
  label.textContent = savedListCount('playlists', entries.length);
  document.body.append(label);
  let target = null;
  return {
    follow({ clientX, clientY }) {
      Object.assign(label.style, { left: `${clientX + 14}px`, top: `${clientY + 14}px` });
      const under = document.elementFromPoint(clientX, clientY);
      const over = under?.closest('#sidebar-list [data-open-saved-list]');
      target?.classList.remove('is-drop-target');
      target = over && over.dataset.openSavedList !== openSavedListRef('playlists') ? over : null;
      target?.classList.add('is-drop-target');
      return Boolean(under?.closest('#sidebar-list'));
    },
    end(kept) {
      label.remove();
      target?.classList.remove('is-drop-target');
      if (kept && target) void sendToSavedList('playlists', target.dataset.openSavedList, entries);
    },
  };
}

// A row pulled sideways. A song of a list its owner may arrange is moved in it, or to another playlist.
function carrySongs(event, rows, row) {
  if (row.querySelector('[data-move-song]')) {
    liftSong(event, row, rows);
    return true;
  }
  return carrySongsToPlaylist(event, rows);
}

function carrySongsToPlaylist(event, rows) {
  const songs = songsForPlaylist(rows);
  if (!songs) return false;
  const listening = new AbortController();
  const drop = (kept) => {
    listening.abort();
    document.documentElement.classList.remove('is-carrying');
    songs.end(kept);
  };
  const listener = { capture: true, signal: listening.signal };
  document.addEventListener('pointermove', (move) => { if (move.buttons) songs.follow(move); else drop(false); }, listener);
  document.addEventListener('pointerup', (up) => { songs.follow(up); drop(true); }, listener);
  document.addEventListener('pointercancel', () => drop(false), listener);
  // On the window: at the document an Escape would close the playlist's page first.
  window.addEventListener('keydown', (key) => {
    if (key.key !== 'Escape') return;
    key.stopImmediatePropagation();
    drop(false);
  }, listener);
  document.documentElement.classList.add('is-carrying');
  songs.follow(event);
  return true;
}

// What a menu sends: the songs of table rows (their Play buttons hold the file's reference), or a gallery card's
// album. A song inside a CUE file has no file of its own: it goes by its own reference.
function songEntriesOfRows(rows) {
  return rows.map((row) => row?.querySelector?.('.play-track-button[data-track-id]')?.dataset).filter((song) => song?.trackId || song?.cueSegmentRef)
    .map((song) => ({ id: song.cueSegmentRef || song.trackId, title: song.trackTitle, artist: song.trackArtist, album: song.trackAlbum, cover_ref: song.trackCover }));
}

function albumEntries(album) {
  const id = Number(album?.album_id);
  return id ? [{ id, title: album.display_name || album.name, artist: album.album_artist, year: album.year, cover_ref: album.cover_ref }] : [];
}

// ---- Importing playlist files

function choosePlaylistFiles() {
  const input = document.createElement('input');
  Object.assign(input, { type: 'file', multiple: true, accept: PLAYLIST_FILE_TYPES });
  input.addEventListener('change', () => { if (input.files.length) void openPlaylistImport([...input.files]); });
  input.click();
}

const playlistImportMode = (entry) => (entry.kind === 'album_top' ? 'album-tops' : 'playlists');

// How many will be imported, then what will not be.
function playlistImportSummaryHtml({ preview, kind, lists }) {
  const count = (number, unit) => `${number.toLocaleString('en-US')} ${unit}${number === 1 ? '' : 's'}`;
  const isTop = kind === 'album_top';
  const { added, dropped } = lists[kind];
  const number = (isTop ? preview.albums : preview.songs) + added.size - dropped.size;
  const icon = document.querySelector(`#shell-navigation-rail [data-library-navigation-mode="${playlistImportMode({ kind })}"] svg`)?.outerHTML || '';
  const left = [preview.repeated && `${count(preview.repeated, 'repeat')} removed`,
    isTop && preview.without_album && `${count(preview.without_album, 'song')} without an album left out`].filter(Boolean);
  return `${icon}<span><b>${number.toLocaleString('en-US')}</b> ${isTop ? 'album' : 'song'}${number === 1 ? '' : 's'} will be imported${
    left.length ? `<small>${left.join(' · ')}</small>` : ''}</span>`;
}

// What a single file will import, as in the Edit window (several files show no entries, owner 2026-12-29).
function playlistImportItems({ kind, order, lists }) {
  const { read, added, dropped, places } = lists[kind];
  const items = [...read || [], ...added.values()].filter((item) => !dropped.has(item.id));
  if (kind !== 'album_top') return items;
  // An album added since the last move by hand stands last.
  return sortAlbumTopEntries(places ? items.map((item) => ({ ...item, own_place: places.get(item.id) })) : items, order);
}

function playlistImportEntriesHtml(entry) {
  const { kind, lists, found } = entry;
  const { read, others, dropped } = lists[kind];
  if (!read && !found) return window.NavigationTree.renderEmpty({ text: 'Loading…' });
  const items = playlistImportItems(entry);
  const held = new Set([...items.map(({ id }) => id), ...others].filter((id) => !dropped.has(id)));
  const rows = (found || items).map((item, index) => savedListEntryHtml(playlistImportMode(entry), item,
    { chosen: held.has(item.id), selected: Boolean(found) && held.has(item.id), number: kind === 'album_top' && !found ? index + 1 : 0 })).join('');
  return rows || (found ? window.NavigationTree.renderEmpty({ text: 'No match found' }) : '');
}

// The heading of a folding part ends in an arrow that turns when it opens; songs not found have a note with a cross.
const PLAYLIST_IMPORT_FOLD_MARK = '<svg class="saved-list-import__fold" viewBox="0 0 16 16" aria-hidden="true"><path d="m6 3.5 4.5 4.5L6 12.5"/></svg>';
const PLAYLIST_IMPORT_MISSING_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9.5 17.5V5.5l9-2v5"/><ellipse cx="6.8" cy="17.5" rx="2.7" ry="2.2"/><path d="m15 14.5 5 5m0-5-5 5"/></svg>';

function playlistImportRowHtml(entry, index, withEntries) {
  if (entry.error) return `<li class="saved-list-import"><strong>${escapeHtml(entry.file)}</strong><small role="alert">${escapeHtml(entry.error)}</small></li>`;
  const { preview } = entry;
  // What will be imported and what was not found are two parts of one look, each folding at its heading (owner
  // 2027-01-01).
  const part = (heading, body, open) => `<details class="saved-list-import__part"${open ? ' open' : ''}><summary>${heading}${PLAYLIST_IMPORT_FOLD_MARK}</summary>${body}</details>`;
  const missing = preview.missing_names?.length
    ? part(`<span class="saved-list-import__result saved-list-import__result--missing">${PLAYLIST_IMPORT_MISSING_ICON}<span><b>${preview.missing.toLocaleString('en-US')}</b> song${preview.missing === 1 ? '' : 's'} not found</span></span>`,
      `<ul>${preview.missing_names.map((name) => `<li>${escapeHtml(name)}</li>`).join('')}${
        preview.missing > preview.missing_names.length ? `<li>and ${(preview.missing - preview.missing_names.length).toLocaleString('en-US')} more</li>` : ''}</ul>`, false) : '';
  const note = (text) => (text ? `<small>${text}</small>` : '');
  const result = (tag) => `<${tag} class="saved-list-import__result" role="status" data-playlist-import-summary></${tag}>`;
  return `<li class="saved-list-import saved-list-form" data-playlist-import="${index}">
    <div class="saved-list-import__name">
      <label class="saved-list-form__field"><span>Name</span><input type="text" maxlength="100" value="${escapeHtml(preview.title)}" data-playlist-import-title${preview.ref ? '' : ' disabled'}></label>
      <div>${ButtonComponent.renderTextSwitch({ attribute: 'data-playlist-import-kind', label: 'Import as', choice: true, onLabel: 'Album Top', onValue: 'album_top', offLabel: 'Playlist', offValue: 'playlist' })}${
    note(preview.kind === 'album_top' && 'Suggested: whole albums')}</div>
    </div>
    <div class="saved-list-form__field" data-playlist-import-order><span>Order</span>${albumTopOrderPickerHtml(entry.order)}${note(preview.relisten && 'Suggested: relisten by year')}</div>
    ${withEntries && preview.ref ? part(result('span'), `${document.getElementById('saved-list-search-field').innerHTML}
    <div class="navigation-tree navigation-tree--choice" data-saved-list-entries></div><p class="saved-list-import__more" data-playlist-import-more hidden></p>`, true) : result('p')}${missing}</li>`;
}

// What the import is doing. The bar shows only for work that says how far it is; without a text nothing shows.
function showPlaylistImportProgress(content, text, percent = null) {
  const progress = content.querySelector('[data-playlist-import-progress]');
  if (!progress) return;
  const status = progress.querySelector('[role="status"]');
  const bar = progress.querySelector('[role="progressbar"]');
  const number = bar.previousElementSibling;
  progress.hidden = !text;
  // Said once per file, not at every percent.
  if (status.textContent !== text) status.textContent = text;
  bar.hidden = number.hidden = percent === null;
  if (percent === null) return;
  const shown = Math.min(100, Math.floor(percent));
  number.textContent = `${shown}%`;
  bar.setAttribute('aria-valuenow', String(shown));
  bar.firstElementChild.style.width = `${shown}%`;
}

// Every file is read first, one at a time, and nothing is added before Import.
async function openPlaylistImport(files) {
  const entries = [];
  const reading = new AbortController();
  let stopSearch = null;
  const total = files.reduce((sum, file) => sum + file.size, 0) || 1;
  const imported = await showAppFormDialog({
    title: files.length === 1 ? 'Import playlist' : 'Import playlists',
    submitLabel: 'Import', submitEnabled: false, closesByButtonOnly: true,
    contentHtml: '<ul class="saved-list-entries saved-list-imports" data-playlist-imports></ul>'
      + '<div class="saved-list-progress" data-playlist-import-progress><p role="status"></p><span aria-hidden="true"></span>'
      + '<div class="progress-bar" role="progressbar" aria-label="Playlist files" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><div class="progress-fill"></div></div></div>',
    onMount(content, controls) {
      const list = content.querySelector('[data-playlist-imports]');
      const show = (index) => {
        const row = list.querySelector(`[data-playlist-import="${index}"]`);
        const entry = entries[index];
        if (!row) return;
        ButtonComponent.syncTextSwitch(row.querySelector('.ui-text-switch'), entry.kind === 'album_top');
        row.querySelector('[data-playlist-import-summary]').innerHTML = playlistImportSummaryHtml(entry);
        row.querySelector('[data-playlist-import-order]').hidden = entry.kind !== 'album_top';
        showAlbumTopOrder(row, entry.order, Boolean(entry.lists.album_top.places));
        const listed = row.querySelector('[data-saved-list-entries]');
        if (!listed) return;
        const { find } = SAVED_LIST_KINDS[playlistImportMode(entry)];
        Object.assign(row.querySelector('input[type="search"]'), { placeholder: find, ariaLabel: find });
        listed.innerHTML = playlistImportEntriesHtml(entry);
        const { others, dropped } = entry.lists[entry.kind];
        const left = others.filter(id => !dropped.has(id)).length;
        const more = row.querySelector('[data-playlist-import-more]');
        more.hidden = !left || Boolean(entry.found);
        more.textContent = `and ${left.toLocaleString('en-US')} more`;
      };
      // The entries come as a request of their own, once for each kind that is looked at.
      const readEntries = async (index) => {
        const { preview, kind, lists } = entries[index];
        if (files.length > 1 || !preview.ref || lists[kind].read) return;
        try {
          const { entries: read, others } = await requestSavedLists(`/utilities/imports/local-playlists/entries?${new URLSearchParams({ ref: preview.ref, kind })}`,
            { signal: reading.signal });
          Object.assign(lists[kind], { read, others });
          show(index);
        } catch (error) { if (!reading.signal.aborted) document.getElementById('app-form-error').textContent = error.message; }
      };
      const letEntriesChange = (index) => {
        const row = list.querySelector(`[data-playlist-import="${index}"]`);
        const listed = row?.querySelector('[data-saved-list-entries]');
        if (!listed) return;
        const entry = entries[index];
        const search = row.querySelector('input[type="search"]');
        stopSearch = searchLibraryWhileTyping(search, () => playlistImportMode(entry), (found) => { entry.found = found; show(index); });
        letAlbumsMove(listed, (ids) => {
          entry.order = ALBUM_TOP_BY_HAND;
          entry.lists.album_top.places = new Map(ids.map((id, at) => [Number(id), at]));
          show(index);
        });
        listed.addEventListener('click', (event) => {
          const { added, dropped, read, others } = entry.lists[entry.kind];
          const key = event.target.closest('[data-saved-list-remove]')?.dataset.savedListRemove;
          const id = Number(key || event.target.closest('[data-saved-list-entry]')?.dataset.savedListEntry);
          const inFile = others.includes(id) || read?.some((item) => item.id === id);
          if (!id || event.target.closest('[data-move-album]')) return;
          if (key) {
            if (!added.delete(id)) dropped.add(id);
          } else if (dropped.has(id)) dropped.delete(id);
          else if (!inFile && !added.has(id) && entry.found) added.set(id, entry.found.find((item) => item.id === id));
          else return;
          show(index);
          search.focus();
        });
      };
      list.addEventListener('click', (event) => {
        const choice = event.target.closest('[data-playlist-import-kind], [data-album-top-order-choice]');
        if (!choice) return;
        const index = Number(choice.closest('[data-playlist-import]').dataset.playlistImport);
        if (choice.matches('[data-album-top-order-choice]')) {
          entries[index].order = choice.dataset.albumTopOrderChoice;
        } else {
          entries[index].kind = choice.getAttribute('data-playlist-import-kind');
          // What was searched for was of the other kind.
          const search = choice.closest('[data-playlist-import]').querySelector('input[type="search"]');
          if (search?.value) { search.value = ''; search.dispatchEvent(new Event('input', { bubbles: true })); }
        }
        show(index);
        void readEntries(index);
      });
      void (async () => {
        let read = 0;
        for (const [index, file] of files.entries()) {
          const showRead = (percent) => showPlaylistImportProgress(content, `Reading ${file.name}…`, (read * 100 + file.size * percent) / total);
          showRead(0);
          const entry = { file: file.name };
          try {
            entry.preview = (await requestSavedLists(`/utilities/imports/local-playlists/analyze?${new URLSearchParams({ filename: file.name })}`,
              { method: 'POST', body: file, signal: reading.signal, onProgress: showRead })).preview;
            entry.kind = entry.preview.kind;
            entry.order = entry.preview.relisten ? 'year' : NEW_ALBUM_TOP_SETTINGS.order;
            // What the file holds as read here (`others`: the ids of those not shown), and what its owner changes before the import.
            entry.lists = Object.fromEntries(['playlist', 'album_top'].map((kind) => [kind, { read: null, others: [], added: new Map(), dropped: new Set(), places: null }]));
          } catch (error) { entry.error = error.message; }
          if (reading.signal.aborted) return;
          read += file.size;
          entries.push(entry);
          list.insertAdjacentHTML('beforeend', playlistImportRowHtml(entry, index, files.length === 1));
          if (!entry.preview) continue;
          show(index);
          letEntriesChange(index);
          void readEntries(index);
        }
        showPlaylistImportProgress(content, '');
        controls.setSubmitEnabled(entries.some((entry) => entry.preview?.ref));
      })();
    },
    onClose() { reading.abort(); stopSearch?.(); },
    async onSubmit(content) {
      let last = null;
      let added = 0;
      const waiting = entries.filter((entry) => entry.preview?.ref && !entry.done);
      const songs = waiting.reduce((sum, entry) => sum + entry.preview.songs, 0);
      for (const entry of waiting) {
        if (reading.signal.aborted) break;
        const index = entries.indexOf(entry);
        // One list is added in one step, which cannot say how far it is.
        showPlaylistImportProgress(content, `Adding ${entry.preview.title}…`, waiting.length > 1 ? added * 100 / songs : null);
        added += entry.preview.songs;
        const title = content.querySelector(`[data-playlist-import="${index}"] [data-playlist-import-title]`).value;
        const { added: extra, dropped } = entry.lists[entry.kind];
        const byHand = entry.order === ALBUM_TOP_BY_HAND && { album_ids: playlistImportItems(entry).map(({ id }) => id) };
        const order = entry.kind === 'album_top' ? byHand || { order: entry.order } : {};
        entry.done = last = await requestSavedLists('/utilities/imports/local-playlists/import',
          { method: 'POST', json: { ref: entry.preview.ref, kind: entry.kind, title, ...order,
            ...(extra.size ? { added: [...extra.keys()] } : {}), ...(dropped.size ? { dropped: [...dropped] } : {}) } })
          .finally(() => showPlaylistImportProgress(content, ''));
      }
      return last || entries.findLast((entry) => entry.done)?.done;
    },
  });
  if (!imported) {
    // An import stopped by an error may have added the lists before it.
    if (entries.some((entry) => entry.done)) Object.keys(SAVED_LIST_KINDS).forEach((mode) => refreshSavedLists(mode));
    return null;
  }
  const mode = imported.kind === 'album_top' ? 'album-tops' : 'playlists';
  holdNewSavedList(mode, imported.list);
  Object.keys(SAVED_LIST_KINDS).forEach((kind) => { void loadSavedLists(kind, { fresh: true }); });
  if (mode === 'playlists') closeWhatLiesOverLists({ keep: 'non-album' });
  void openSavedList(mode, imported.list.ref);
  return imported;
}
