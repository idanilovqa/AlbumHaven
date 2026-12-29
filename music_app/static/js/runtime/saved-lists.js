// Playlists and Album Tops: the account's own lists in the side bar, the page or gallery each opens, and the one
// dialog that makes, edits or imports them. A playlist opens as a page of the Loose Tracks table, under a reserved
// page key; an Album Top is a gallery view (view.selected_album_top).
const SAVED_LIST_KINDS = {
  playlists: { kind: 'playlist', route: '/playlists', name: 'Playlist', heading: 'Playlists', unit: 'song', find: 'Add songs from your library', ids: 'track_ids', actions: 'library.playlists' },
  'album-tops': { kind: 'album_top', route: '/album-tops', name: 'Album Top', heading: 'Album Tops', unit: 'album', find: 'Add albums from your library', ids: 'album_ids', actions: 'library.album_tops' },
};
const PLAYLIST_FILE_TYPES = '.fpl,.fplite,.m3u,.m3u8,.pls,.xspf,.wpl,.zpl,.asx';
const SAVED_LIST_SEARCH_DELAY_MS = 250;
const ALBUM_GRIP_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="6" r="1.7"/><circle cx="15" cy="6" r="1.7"/><circle cx="9" cy="12" r="1.7"/><circle cx="15" cy="12" r="1.7"/><circle cx="9" cy="18" r="1.7"/><circle cx="15" cy="18" r="1.7"/></svg>';
const savedLists = { lists: {}, titles: {}, requests: {}, playlist: null };

function savedListAllowed(mode, action) {
  const capabilities = window.AlbumHavenCapabilities;
  return typeof capabilities?.allows !== 'function' || capabilities.allows(`${SAVED_LIST_KINDS[mode].actions}.${action}`);
}

// Long work answers in JSON lines: how far it is, in percent, then the answer. One cut short has no answer.
async function readProgressAnswer(response, onProgress) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let text = '';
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
}

async function requestSavedLists(url, { method = 'GET', json, body, signal, onProgress } = {}) {
  const response = await fetch(url, {
    method,
    headers: { Accept: 'application/json', ...(json ? { 'Content-Type': 'application/json' } : {}) },
    ...(json ? { body: JSON.stringify(json) } : body ? { body } : {}),
    ...(signal ? { signal } : {}),
  });
  const answer = String(response.headers?.get?.('content-type') || '').includes('ndjson')
    ? await readProgressAnswer(response, onProgress)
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

// What the header says under a list's name: its size and how long it plays.
function savedListSummary(mode, count, seconds) {
  return [savedListCount(mode, count), Number(seconds) > 0 && formatCanonicalAlbumDuration(seconds)].filter(Boolean).join(' • ');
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

function renderSavedListNavigation(mode, failure = '') {
  const list = document.getElementById('sidebar-list');
  if (!list) return;
  const tree = window.NavigationTree;
  const lists = savedLists.lists[mode];
  const open = openSavedListRef(mode);
  const html = failure ? tree.renderEmpty({ text: failure })
    : lists ? (lists.map(({ ref, title, count }) => tree.renderItem({
      action: true, variant: 'panel', key: ref, label: title, count, selected: ref === open,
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
  const request = requestSavedLists(SAVED_LIST_KINDS[mode].route).then(({ lists }) => {
    if (savedLists.requests[mode] !== request) return;
    savedLists.lists[mode] = lists;
    lists.forEach(({ ref, title }) => { savedLists.titles[ref] = title; });
    if (state.ui.libraryNavigationMode === mode) renderSavedListNavigation(mode);
  }).catch((error) => {
    if (savedLists.requests[mode] === request && !savedLists.lists[mode] && state.ui.libraryNavigationMode === mode) {
      renderSavedListNavigation(mode, error.message);
    }
  }).finally(() => { if (savedLists.requests[mode] === request) delete savedLists.requests[mode]; });
  savedLists.requests[mode] = request;
  return request;
}

async function showSavedListNavigation(mode) {
  renderSavedListNavigation(mode);
  // The live feed keeps a list that was read current.
  if (!savedLists.lists[mode]) await loadSavedLists(mode);
}

function openSavedList(mode, ref) {
  if (mode === 'playlists') {
    savedLists.playlist = null;
    openLooseTracksPage({ collectionName: `${PLAYLIST_PAGE_PREFIX}${ref}` });
    return;
  }
  const page = getNonAlbumModalElements().overlay;
  if (page && !page.hidden) closeNonAlbumModal();
  void showAlbumTopGallery({ selected_album_top: ref });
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
  if (open) openSavedList(open.getAttribute('data-saved-list-mode'), open.getAttribute('data-open-saved-list'));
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
function syncMobilePlaylistEditButton(header, page) {
  const shown = page?.kind === 'non-album' && openPlaylist(page.collectionName)?.none === false;
  const actions = header.querySelector('[data-playlist-actions]');
  if (!shown) actions?.remove();
  else if (!actions) {
    header.insertAdjacentHTML('beforeend', `<div class="gallery-bar__actions" data-playlist-actions>${savedListEditButtonHtml('playlists', 'gallery-action-button')}</div>`);
  }
}

let playlistReads = 0;
async function loadPlaylistPage(pageKey, { more = false } = {}) {
  const ref = playlistPageRef(pageKey);
  const held = openPlaylist(pageKey);
  if (held?.none) return [];
  const after = more ? held?.after : 0;
  if (more && !after) return [];
  const read = more ? playlistReads : ++playlistReads;
  const answer = await requestSavedLists(`/playlists/${encodeURIComponent(ref)}/songs?after=${after || 0}`);
  // Another playlist was opened, or this one was read again, while the page was on its way.
  if (read !== playlistReads || (more && openPlaylist(pageKey) !== held)) return [];
  const rows = answer.library_non_album_tracks || [];
  savedLists.playlist = more
    ? Object.assign(held, { rows: held.rows.concat(rows), after: answer.after })
    : { ref, title: answer.list.title, count: answer.list.count, seconds: answer.duration_seconds, rows, after: answer.after, none: false };
  return rows;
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
      // A page whose songs have no working file adds no rows; the next one may.
      if (rows.length) appendNonAlbumTrackChunk(table, plan, { groupIndex: 0, items: rows, startingIndex: drawn, rowOffset: drawn });
      attachSharedPlayer();
      nonAlbumTrackSelectionController?.refreshRows?.();
      observePlaylistPageEnd(table, plan, pageKey);
    }).catch((error) => { if (current()) showToast(error.message, 'error', 3200); });
  }, { rootMargin: '0px 0px 1200px 0px' });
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
  if (ref && changed?.has(ref) && playlistRemovals.has(ref)) return;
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
    const left = held.rows.filter((row) => !gone.has(row.track_id));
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

const removedSavedLists = new Set();
// An open list that was deleted gives way to its neighbour in the side panel, `known`. The deletion itself and
// the live feed both report it; the first report moves on.
function savedListRemoved(mode, ref, known = savedLists.lists[mode] || []) {
  savedLists.lists[mode] = savedLists.lists[mode]?.filter((item) => item.ref !== ref);
  if (openSavedListRef(mode) === ref && !removedSavedLists.has(ref)) {
    removedSavedLists.add(ref);
    const place = known.findIndex((item) => item.ref === ref);
    const next = known[place + 1] || known[place - 1];
    if (next) openSavedList(mode, next.ref);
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
function savedListEntryHtml(mode, item, { chosen, selected, number = 0 }) {
  const mark = chosen ? ''
    : `<span class="ui-button ui-button--icon action-button action-button--bare" role="img" aria-label="Add">${ButtonComponent.renderIconSvg('add', { className: 'action-button__icon' })}</span>`;
  const row = window.NavigationTree.renderItem({
    variant: 'wide',
    action: true,
    key: String(item.id),
    label: item.title || '',
    selected,
    // An album found by a song on it names that song.
    subtitle: [item.artist, mode === 'playlists' ? item.album : item.song && `“${item.song}”`].filter(Boolean).join(' · '),
    year: mode === 'playlists' ? '' : String(item.year || ''),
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

// `saved` (with the entries it holds) edits that list; without it a new one is made. Nothing is written before Save.
// `entries` start a new list with songs or albums already chosen.
function openSavedListDialog(mode, saved = null, entries = []) {
  const { name, ids, find } = SAVED_LIST_KINDS[mode];
  const chosen = new Map((saved?.entries || entries).map((item) => [item.id, item]));
  const held = new Set(saved ? chosen.keys() : []);
  let found = null;
  let timer = 0;
  let generation = 0;
  let files = null;
  let remove = false;
  let extra = null;
  let reorder = false;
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
    contentHtml: savedListDialogHtml(saved?.title || '', isTop ? albumTopSettingsHtml(settings, { reorder: Boolean(saved) }) : ''),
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
      field('search').addEventListener('input', (event) => {
        clearTimeout(timer);
        const query = event.target.value.trim();
        const asked = ++generation;
        if (query.length < 2) { found = null; draw(); return; }
        timer = setTimeout(() => {
          const kind = SAVED_LIST_KINDS[mode].kind;
          requestSavedLists(`/library/list-search?${new URLSearchParams({ q: query, kind })}`).then((answer) => {
            if (asked === generation) { found = answer.found; draw(); }
          }).catch((error) => { if (asked === generation) document.getElementById('app-form-error').textContent = error.message; });
        }, SAVED_LIST_SEARCH_DELAY_MS);
      });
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
        // The order the albums were moved into is the owner's own; the dropdown then says so.
        const arrange = () => {
          const order = [...field('entries').children].map((entry) => entry.dataset.entryId);
          const albums = new Map(listed().map((item) => [String(item.id), item]));
          chosen.clear();
          order.forEach((id) => chosen.set(albums.get(id).id, albums.get(id)));
          Object.assign(settings, { order: ALBUM_TOP_BY_HAND, moved: true });
          showAlbumTopOrder(content.querySelector('[data-album-top-order-choice]'), settings.order);
        };
        const entryOf = (event) => event.target.closest('[data-move-album]')?.closest('[data-entry-id]');
        field('entries').addEventListener('pointerdown', (event) => {
          const item = entryOf(event);
          if (item && event.button === 0) carryAlbum(event, { item, lifted: item, grid: field('entries'), onEnd: (moved) => { if (moved) arrange(); } });
        });
        field('entries').addEventListener('keydown', (event) => {
          const item = entryOf(event);
          if (item && moveInGridByKey(event, field('entries'), item)) { arrange(); event.target.focus(); }
        });
        // On the form itself: the dialog around it stays from one opening to the next.
        content.firstElementChild.addEventListener('click', (event) => {
          const toggle = event.target.closest('.gallery-switch');
          const choice = event.target.closest('[data-album-top-order-choice]');
          if (toggle) {
            const on = toggle.getAttribute('aria-checked') !== 'true';
            toggle.setAttribute('aria-checked', String(on));
            settings[toggle.id === 'album-top-show-positions' ? 'show_positions' : 'load_new_albums'] = on;
          } else if (choice) {
            chooseAlbumTopOrder(choice, settings.order, (order) => { Object.assign(settings, { order, moved: false }); draw(); });
          } else if (event.target.closest('[data-album-top-reorder]')) {
            // Arranging starts from the top as it is stored, so what was changed here is saved first.
            if (changed(content)) { reorder = true; submit.click(); } else leave(() => { reorder = true; });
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
    onClose() { clearTimeout(timer); generation += 1; extra?.remove(); },
    async onSubmit(content) {
      const title = content.querySelector('[data-saved-list-title]').value;
      // A save that fails leaves the window open; closing it then arranges nothing.
      const arrangeNext = reorder;
      reorder = false;
      const { order, moved } = settings;
      const switches = { show_positions: settings.show_positions, load_new_albums: settings.load_new_albums };
      const byHand = isTop && order === ALBUM_TOP_BY_HAND;
      if (!list) ({ list } = await changeSavedList(mode, 'POST', '', { title, ...(isTop ? { ...switches, ...(byHand ? {} : { order }) } : {}) }));
      else {
        const edits = { ...(title.trim() !== list.title ? { title } : {}),
          ...(isTop && !byHand && order !== before.order ? { order } : {}),
          ...Object.fromEntries(Object.entries(switches).filter(([key, value]) => isTop && value !== before[key])) };
        if (Object.keys(edits).length) await changeSavedList(mode, 'PATCH', list.ref, edits);
      }
      const added = [...chosen.keys()].filter((id) => !held.has(id));
      const dropped = [...held].filter((id) => !chosen.has(id));
      if (dropped.length) await changeSavedList(mode, 'DELETE', `${list.ref}/items`, { [ids]: dropped });
      if (added.length) await changeSavedList(mode, 'POST', `${list.ref}/items`, { [ids]: added });
      if (byHand && moved) await changeSavedList(mode, 'PATCH', list.ref, { album_ids: [...chosen.keys()] });
      reorder = arrangeNext;
      return list;
    },
  });
  return finished.then(async (done) => {
    if (files) return openPlaylistImport(files);
    if (remove) return deleteSavedList(mode, saved);
    if (!done) {
      // Closed after its entries could not be added: the made list is there.
      if (list && !saved) refreshSavedLists(mode);
      if (reorder) void arrangeAlbumTop();
      return null;
    }
    if (saved) {
      void refreshSavedLists(mode, new Set([saved.ref]));
      if (reorder) void arrangeAlbumTop();
    } else {
      await loadSavedLists(mode, { fresh: true });
      openSavedList(mode, list.ref);
    }
    return list;
  });
}

async function editSavedList(mode) {
  const ref = openSavedListRef(mode);
  if (mode === 'album-tops') {
    const { title, order, show_positions, load_new_albums } = state.view.album_top || {};
    let entries;
    try { entries = await readAlbumTopAlbums(ref); } catch (error) {
      showToast(error.message, 'error', 3200);
      return null;
    }
    if (openSavedListRef(mode) !== ref) return null;
    return openSavedListDialog(mode, { ref, title: title || '', entries, settings: { order, show_positions, load_new_albums } });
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
    onSubmit: () => changeSavedList(mode, 'DELETE', saved.ref) });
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

// Selected songs dragged onto a playlist in the side panel are added to it, as by Send to Playlist.
function carrySongsToPlaylist(event, rows) {
  const entries = songEntriesOfRows(rows);
  if (!entries.length || state.ui.libraryNavigationMode !== 'playlists' || !savedListAllowed('playlists', 'items.manage')) return false;
  const label = document.createElement('div');
  label.className = 'album-card-context-menu carried-songs';
  label.textContent = savedListCount('playlists', entries.length);
  document.body.append(label);
  document.documentElement.classList.add('is-carrying');
  let target = null;
  const follow = ({ clientX, clientY }) => {
    Object.assign(label.style, { left: `${clientX + 14}px`, top: `${clientY + 14}px` });
    const over = document.elementFromPoint(clientX, clientY)?.closest('#sidebar-list [data-open-saved-list]');
    target?.classList.remove('is-drop-target');
    target = over && over.dataset.openSavedList !== openSavedListRef('playlists') ? over : null;
    target?.classList.add('is-drop-target');
  };
  const listening = new AbortController();
  const drop = () => {
    listening.abort();
    label.remove();
    document.documentElement.classList.remove('is-carrying');
    target?.classList.remove('is-drop-target');
  };
  const listener = { capture: true, signal: listening.signal };
  document.addEventListener('pointermove', (move) => { if (move.buttons) follow(move); else drop(); }, listener);
  document.addEventListener('pointerup', (up) => {
    follow(up);
    const ref = target?.dataset.openSavedList;
    drop();
    if (ref) void sendToSavedList('playlists', ref, entries);
  }, listener);
  document.addEventListener('pointercancel', drop, listener);
  // On the window: at the document an Escape would close the playlist's page first.
  window.addEventListener('keydown', (key) => {
    if (key.key !== 'Escape') return;
    key.stopImmediatePropagation();
    drop();
  }, listener);
  follow(event);
  return true;
}

// What a menu sends: the songs of table rows (their Play buttons hold the file's reference), or a gallery card's
// album. A song inside a CUE file has no file of its own to send.
function songEntriesOfRows(rows) {
  return rows.map((row) => row?.querySelector?.('.play-track-button[data-track-id]')?.dataset).filter((song) => song?.trackId && !song.cueSegmentRef)
    .map((song) => ({ id: song.trackId, title: song.trackTitle, artist: song.trackArtist, album: song.trackAlbum, cover_ref: song.trackCover }));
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

function playlistImportSummaryHtml(item, kind) {
  const count = (number, unit) => `${number.toLocaleString('en-US')} ${unit}${number === 1 ? '' : 's'}`;
  const found = kind === 'album_top' ? count(item.albums, 'album') : count(item.songs, 'song');
  return `<b>${found}</b>${item.repeated ? ` · ${count(item.repeated, 'repeat')} removed` : ''}`;
}

// What a single file will import, in its order (several files show no entries, owner 2026-12-29): its songs, or its albums for an Album Top.
function playlistImportEntriesHtml({ preview, kind }) {
  const listed = preview.listed?.[kind] || [];
  if (!listed.length) return '';
  const count = kind === 'album_top' ? preview.albums : preview.songs;
  const rows = listed.map(({ title, artist, year }) => (
    `<li>${escapeHtml(title)}<small>${escapeHtml([artist, year].filter(Boolean).join(' · '))}</small></li>`)).join('');
  const rest = count > listed.length ? `<p>and ${(count - listed.length).toLocaleString('en-US')} more</p>` : '';
  return `<div><ol>${rows}</ol>${rest}</div>`;
}

function playlistImportRowHtml(entry, index, withEntries) {
  if (entry.error) return `<li class="saved-list-import"><strong>${escapeHtml(entry.file)}</strong><small role="alert">${escapeHtml(entry.error)}</small></li>`;
  const { preview } = entry;
  const missing = preview.missing_names?.length
    ? `<details><summary>Not found (${preview.missing.toLocaleString('en-US')})</summary><ul>${preview.missing_names.map((name) => `<li>${escapeHtml(name)}</li>`).join('')}${
      preview.missing > preview.missing_names.length ? `<li>and ${(preview.missing - preview.missing_names.length).toLocaleString('en-US')} more</li>` : ''}</ul></details>` : '';
  const row = (label, control, note, attributes = '') => `<span class="saved-list-import__label"${attributes}>${label}</span><div${attributes}>${control}${note ? `<small>${note}</small>` : ''}</div>`;
  return `<li class="saved-list-import" data-playlist-import="${index}">
    <label class="saved-list-form__field"><span>Name</span><input type="text" maxlength="100" value="${escapeHtml(preview.title)}" data-playlist-import-title${preview.ref ? '' : ' disabled'}></label>
    ${row('Import as', ButtonComponent.renderTextSwitch({ attribute: 'data-playlist-import-kind', label: 'Import as', onLabel: 'Album Top', onValue: 'album_top', offLabel: 'Playlist', offValue: 'playlist' }),
    preview.kind === 'album_top' && 'Suggested: whole albums')}
    ${row('Order', albumTopOrderButtonHtml(entry.order), preview.relisten && 'Suggested: relisten by year', ' data-playlist-import-order')}
    ${withEntries ? '<details open class="saved-list-import__result"><summary data-playlist-import-summary></summary><div data-playlist-import-entries></div></details>'
    : '<p class="saved-list-import__result" data-playlist-import-summary></p>'}${missing}</li>`;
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
        row.querySelector('[data-playlist-import-summary]').innerHTML = playlistImportSummaryHtml(entry.preview, entry.kind);
        row.querySelectorAll('[data-playlist-import-order]').forEach((part) => { part.hidden = entry.kind !== 'album_top'; });
        const listed = row.querySelector('[data-playlist-import-entries]');
        if (listed) listed.innerHTML = playlistImportEntriesHtml(entry);
      };
      list.addEventListener('click', (event) => {
        const choice = event.target.closest('[data-playlist-import-kind], [data-album-top-order-choice]');
        if (!choice) return;
        const index = Number(choice.closest('[data-playlist-import]').dataset.playlistImport);
        if (choice.matches('[data-album-top-order-choice]')) {
          chooseAlbumTopOrder(choice, entries[index].order, (order) => { entries[index].order = order; });
          return;
        }
        entries[index].kind = choice.getAttribute('data-playlist-import-kind');
        show(index);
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
          } catch (error) { entry.error = error.message; }
          if (reading.signal.aborted) return;
          read += file.size;
          entries.push(entry);
          list.insertAdjacentHTML('beforeend', playlistImportRowHtml(entry, index, files.length === 1));
          show(index);
        }
        showPlaylistImportProgress(content, '');
        controls.setSubmitEnabled(entries.some((entry) => entry.preview?.ref));
      })();
    },
    onClose() { reading.abort(); },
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
        entry.done = last = await requestSavedLists('/utilities/imports/local-playlists/import',
          { method: 'POST', json: { ref: entry.preview.ref, kind: entry.kind, title, ...(entry.kind === 'album_top' ? { order: entry.order } : {}) } })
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
  Object.keys(SAVED_LIST_KINDS).forEach((mode) => { void loadSavedLists(mode, { fresh: true }); });
  if (typeof closeUtilityModal === 'function' && document.getElementById('utility-modal')?.hidden === false) closeUtilityModal();
  openSavedList(imported.kind === 'album_top' ? 'album-tops' : 'playlists', imported.list.ref);
  return imported;
}
