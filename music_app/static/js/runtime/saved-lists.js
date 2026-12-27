// Playlists and Album Tops: the account's own lists in the side bar, the page or gallery each opens, and the one
// dialog that makes, edits or imports them. A playlist opens as a page of the Loose Tracks table, under a reserved
// page key; an Album Top is a gallery view (view.selected_album_top).
const SAVED_LIST_KINDS = {
  playlists: { kind: 'playlist', route: '/playlists', name: 'Playlist', heading: 'Playlists', unit: 'song', find: 'Add songs from your library', ids: 'track_ids', actions: 'library.playlists' },
  'album-tops': { kind: 'album_top', route: '/album-tops', name: 'Album Top', heading: 'Album Tops', unit: 'album', find: 'Add albums from your library', ids: 'album_ids', actions: 'library.album_tops' },
};
const PLAYLIST_FILE_TYPES = '.fpl,.fplite,.m3u,.m3u8,.pls,.xspf,.wpl,.zpl,.asx';
const SAVED_LIST_SEARCH_DELAY_MS = 250;
const savedLists = { lists: {}, titles: {}, requests: {}, playlist: null };

function savedListAllowed(mode, action) {
  const capabilities = window.AlbumHavenCapabilities;
  return typeof capabilities?.allows !== 'function' || capabilities.allows(`${SAVED_LIST_KINDS[mode].actions}.${action}`);
}

async function requestSavedLists(url, { method = 'GET', json, body } = {}) {
  const response = await fetch(url, {
    method,
    headers: { Accept: 'application/json', ...(json ? { 'Content-Type': 'application/json' } : {}) },
    ...(json ? { body: JSON.stringify(json) } : body ? { body } : {}),
  });
  const answer = await response.json().catch(() => ({}));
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

// ---- The side bar

function openSavedListRef(mode) {
  if (mode === 'playlists') return libraryLooseTracksPageOpen() ? playlistPageRef(state.ui?.nonAlbumCollectionName) : '';
  return libraryLooseTracksPageOpen() ? '' : resolveViewAlbumTop(state.view);
}

function renderSavedListNavigation(mode, failure = '') {
  const list = document.getElementById('sidebar-list');
  if (!list) return;
  const { name } = SAVED_LIST_KINDS[mode];
  const tree = window.NavigationTree;
  const lists = savedLists.lists[mode];
  const open = openSavedListRef(mode);
  const add = savedListAllowed(mode, 'create') ? tree.renderItem({
    action: true, variant: 'panel', key: 'new-saved-list', label: `New ${name}`, icon: '+',
    attributes: { 'data-new-saved-list': mode },
  }) + tree.renderSeparator({ label: SAVED_LIST_KINDS[mode].heading }) : '';
  const rows = failure ? tree.renderEmpty({ text: failure })
    : lists ? lists.map(({ ref, title, count }) => tree.renderItem({
      action: true, variant: 'panel', key: ref, label: title, count, selected: ref === open,
      attributes: { 'data-open-saved-list': ref, 'data-saved-list-mode': mode },
    })).join('') : tree.renderSkeleton({ count: 3 });
  const html = add + rows;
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

// The gallery of one Album Top, or All artists once it is gone.
function showAlbumTopGallery(request, push = true) {
  return fetchAndRender(buildUrl({
    surface_request: 'albums', visible_library_categories: state.view?.visible_library_categories || [], ...request,
  }), push);
}

function handleSavedListClick(event) {
  const target = (name) => event.target.closest?.(`[${name}]`);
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

function openPlaylist(pageKey) {
  const ref = playlistPageRef(pageKey);
  return ref && savedLists.playlist?.ref === ref ? savedLists.playlist : null;
}

function playlistPageTitle(pageKey) {
  return openPlaylist(pageKey)?.title || savedLists.titles[playlistPageRef(pageKey)] || 'Playlist';
}

// The phone's page header takes the place of the playlist's own.
function syncMobilePlaylistEditButton(header, page) {
  const shown = page?.kind === 'non-album' && Boolean(openPlaylist(page.collectionName));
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
  const after = more ? held?.after : 0;
  if (more && !after) return [];
  const read = more ? playlistReads : ++playlistReads;
  const answer = await requestSavedLists(`/playlists/${encodeURIComponent(ref)}/songs?after=${after || 0}`);
  // Another playlist was opened, or this one was read again, while the page was on its way.
  if (read !== playlistReads || (more && openPlaylist(pageKey) !== held)) return [];
  const rows = answer.library_non_album_tracks || [];
  savedLists.playlist = more
    ? Object.assign(held, { rows: held.rows.concat(rows), after: answer.after })
    : { ref, title: answer.list.title, count: answer.list.count, seconds: answer.duration_seconds, rows, after: answer.after };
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

function refreshSavedLists(mode) {
  if (savedLists.lists[mode] || state.ui.libraryNavigationMode === mode) void loadSavedLists(mode, { fresh: true });
  const ref = openSavedListRef(mode);
  if (!ref) {
    if (mode === 'playlists') savedLists.playlist = null;
    return;
  }
  if (mode === 'playlists') {
    void loadPlaylistPage(state.ui.nonAlbumCollectionName).then(refreshOpenLooseTracksPage)
      .catch((error) => { if (error.gone) closeNonAlbumModal(); });
  } else void showAlbumTopGallery({ selected_album_top: ref }, false);
}

function savedListRemoved(mode, ref) {
  savedLists.lists[mode] = savedLists.lists[mode]?.filter((item) => item.ref !== ref);
  if (openSavedListRef(mode) === ref) {
    if (mode === 'playlists') closeNonAlbumModal();
    else void showAlbumTopGallery({ all_artists_active: true });
  }
  void setLibraryNavigationMode(mode);
}

// ---- The dialog

function savedListEntryHtml(mode, item, action) {
  const id = item.id;
  const detail = [item.artist, mode === 'playlists' ? item.album : item.year].filter(Boolean).join(' · ');
  const button = action === 'add'
    ? ButtonComponent.renderButton({ label: 'Add', size: 'small', ariaLabel: `Add ${item.title}`, attributes: { 'data-saved-list-add': id } })
    : ButtonComponent.renderActionButton({ icon: 'close', presentation: 'bare', ariaLabel: `Remove ${item.title}`, attributes: { 'data-saved-list-drop': id } });
  return `<li class="saved-list-entry">${buildUtilityAlbumArtbox({ cover_ref: item.cover_ref }, { label: '' })}<span class="saved-list-entry__text"><span>${escapeHtml(item.title || '')}</span><small>${escapeHtml(detail)}</small></span>${button}</li>`;
}

function savedListDialogHtml(title) {
  return `<div class="saved-list-form">
    <label class="saved-list-form__field"><span>Name</span><input type="text" maxlength="100" value="${escapeHtml(title)}" data-saved-list-title></label>
    ${document.getElementById('saved-list-search-field').innerHTML}
    <ul class="saved-list-entries" data-saved-list-entries aria-live="polite"></ul>
    <input type="file" accept="${PLAYLIST_FILE_TYPES}" multiple hidden data-saved-list-files></div>`;
}

// `saved` (with the entries it holds) edits that list; without it a new one is made. Nothing is written before Save.
function openSavedListDialog(mode, saved = null) {
  const { name, ids, find } = SAVED_LIST_KINDS[mode];
  const chosen = new Map((saved?.entries || []).map((item) => [item.id, item]));
  const held = new Set(chosen.keys());
  let found = null;
  let timer = 0;
  let generation = 0;
  let files = null;
  let remove = false;
  let extra = null;
  // The list this dialog works on: a new one is made once, also when adding its entries has to be tried again.
  let list = saved;
  const finished = showAppFormDialog({
    title: `${saved ? 'Edit' : 'New'} ${name}`,
    submitLabel: saved ? 'Save' : 'Create',
    submitEnabled: Boolean(saved),
    contentHtml: savedListDialogHtml(saved?.title || ''),
    onMount(content, controls) {
      const field = (key) => content.querySelector(key === 'search' ? 'input[type="search"]' : `[data-saved-list-${key}]`);
      Object.assign(field('search'), { placeholder: find, ariaLabel: find });
      const draw = () => {
        const items = found || [...chosen.values()];
        field('entries').innerHTML = items.map((item) => savedListEntryHtml(mode, item, chosen.has(item.id) ? 'drop' : 'add')).join('')
          || (found ? '<li class="utility-empty-state compact">No match found</li>' : '');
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
        const add = event.target.closest('[data-saved-list-add]');
        const drop = event.target.closest('[data-saved-list-drop]');
        if (add) { const id = Number(add.dataset.savedListAdd); chosen.set(id, found.find((item) => item.id === id)); }
        else if (drop) chosen.delete(Number(drop.dataset.savedListDrop));
        else return;
        draw();
        field('search').focus();
      });
      field('files').addEventListener('change', (event) => {
        if (event.target.files.length) leave(() => { files = [...event.target.files]; });
      });
      const canImport = window.AlbumHavenCapabilities?.allows?.('integration.local_playlists.analyze') !== false;
      if (saved || canImport) {
        const holder = document.createElement('div');
        holder.innerHTML = ButtonComponent.renderButton({ label: saved ? 'Delete' : 'Import file', className: 'saved-list-form__extra' });
        extra = holder.firstElementChild;
        extra.addEventListener('click', () => (saved ? leave(() => { remove = true; }) : field('files').click()));
        document.getElementById('app-form-cancel').before(extra);
      }
      draw();
      field('title').focus();
    },
    onClose() { clearTimeout(timer); generation += 1; extra?.remove(); },
    async onSubmit(content) {
      const title = content.querySelector('[data-saved-list-title]').value;
      if (!list) ({ list } = await changeSavedList(mode, 'POST', '', { title }));
      else if (title.trim() !== list.title) await changeSavedList(mode, 'PATCH', list.ref, { title });
      const added = [...chosen.keys()].filter((id) => !held.has(id));
      const dropped = [...held].filter((id) => !chosen.has(id));
      if (dropped.length) await changeSavedList(mode, 'DELETE', `${list.ref}/items`, { [ids]: dropped });
      if (added.length) await changeSavedList(mode, 'POST', `${list.ref}/items`, { [ids]: added });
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
      refreshSavedLists(mode);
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
    const albums = (state.view.artist_groups || []).flatMap((group) => group.albums || []);
    return openSavedListDialog(mode, { ref, title: state.view.album_top?.title || '',
      entries: albums.map((album) => ({ id: Number(album.album_id), title: album.display_name || album.name, artist: album.album_artist, year: album.year, cover_ref: album.cover_ref })) });
  }
  const held = openPlaylist(state.ui.nonAlbumCollectionName);
  if (!held) return null;
  // The rows read so far: a long playlist lists more once it is scrolled.
  return openSavedListDialog(mode, { ref, title: held.title,
    entries: held.rows.map((row) => ({ id: Number(row.track_id), title: row.title, artist: row.artist, album: row.album, cover_ref: row.cover_ref })) });
}

async function deleteSavedList(mode, saved) {
  const confirmed = await showAppFormDialog({ title: `Delete ${saved.title}?`, submitLabel: 'Delete',
    description: 'Your music files stay.',
    onSubmit: () => changeSavedList(mode, 'DELETE', saved.ref) });
  if (confirmed) savedListRemoved(mode, saved.ref);
  return confirmed;
}

// ---- Importing playlist files

function choosePlaylistFiles() {
  const input = document.createElement('input');
  Object.assign(input, { type: 'file', multiple: true, accept: PLAYLIST_FILE_TYPES });
  input.addEventListener('change', () => { if (input.files.length) void openPlaylistImport([...input.files]); });
  input.click();
}

function playlistImportSummary(item, kind) {
  const count = (number, unit) => `${number.toLocaleString('en-US')} ${unit}${number === 1 ? '' : 's'}`;
  return [
    kind === 'album_top' ? `${count(item.albums, 'album')} found` : `${count(item.songs, 'song')} found`,
    item.repeated && kind === 'playlist' ? `${count(item.repeated, 'repeat')} removed` : '',
    item.missing ? `${count(item.missing, 'song')} not in your library` : '',
  ].filter(Boolean).join(' · ');
}

function playlistImportRowHtml(entry, index) {
  if (entry.error) return `<li class="saved-list-import"><strong>${escapeHtml(entry.file)}</strong><small role="alert">${escapeHtml(entry.error)}</small></li>`;
  const { preview } = entry;
  const missing = preview.missing_names?.length
    ? `<details><summary>Not found</summary><ul>${preview.missing_names.map((name) => `<li>${escapeHtml(name)}</li>`).join('')}</ul></details>` : '';
  return `<li class="saved-list-import" data-playlist-import="${index}">
    <label class="saved-list-form__field"><span>Name</span><input type="text" maxlength="100" value="${escapeHtml(preview.title)}" data-playlist-import-title${preview.ref ? '' : ' disabled'}></label>
    ${ButtonComponent.renderTextSwitch({ attribute: 'data-playlist-import-kind', label: 'Import as', onLabel: 'Album Top', onValue: 'album_top', offLabel: 'Playlist', offValue: 'playlist' })}
    <small data-playlist-import-summary></small>${missing}</li>`;
}

// Every file is read first, one at a time, and nothing is added before Import.
async function openPlaylistImport(files) {
  const entries = [];
  let closed = false;
  const imported = await showAppFormDialog({
    title: files.length === 1 ? 'Import playlist' : 'Import playlists',
    submitLabel: 'Import', submitEnabled: false,
    contentHtml: '<ul class="saved-list-entries saved-list-imports" data-playlist-imports></ul><p role="status" data-playlist-import-progress></p>',
    onMount(content, controls) {
      const list = content.querySelector('[data-playlist-imports]');
      const progress = content.querySelector('[data-playlist-import-progress]');
      const show = (index) => {
        const row = list.querySelector(`[data-playlist-import="${index}"]`);
        const entry = entries[index];
        if (!row) return;
        ButtonComponent.syncTextSwitch(row.querySelector('.ui-text-switch'), entry.kind === 'album_top');
        row.querySelector('[data-playlist-import-summary]').textContent = playlistImportSummary(entry.preview, entry.kind);
      };
      list.addEventListener('click', (event) => {
        const choice = event.target.closest('[data-playlist-import-kind]');
        if (!choice) return;
        const index = Number(choice.closest('[data-playlist-import]').dataset.playlistImport);
        entries[index].kind = choice.getAttribute('data-playlist-import-kind');
        show(index);
      });
      void (async () => {
        for (const [index, file] of files.entries()) {
          if (closed) return;
          progress.textContent = `Reading ${file.name}…`;
          const entry = { file: file.name };
          try {
            entry.preview = (await requestSavedLists(`/utilities/imports/local-playlists/analyze?${new URLSearchParams({ filename: file.name })}`,
              { method: 'POST', body: file })).preview;
            entry.kind = entry.preview.kind;
          } catch (error) { entry.error = error.message; }
          if (closed) return;
          entries.push(entry);
          list.insertAdjacentHTML('beforeend', playlistImportRowHtml(entry, index));
          show(index);
        }
        progress.remove();
        controls.setSubmitEnabled(entries.some((entry) => entry.preview?.ref));
      })();
    },
    onClose() { closed = true; },
    async onSubmit(content) {
      let last = null;
      for (const [index, entry] of entries.entries()) {
        if (!entry.preview?.ref || entry.done) continue;
        const title = content.querySelector(`[data-playlist-import="${index}"] [data-playlist-import-title]`).value;
        entry.done = last = await requestSavedLists('/utilities/imports/local-playlists/import',
          { method: 'POST', json: { ref: entry.preview.ref, kind: entry.kind, title } });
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
