// The library owner's manual MusicBrainz lookups (Delivery 2, S5). The album menu and Problematic
// Files start one for an artist or album; each batch is one "MusicBrainz lookup" card in
// the notification drawer (the cover-lookup card component), and opening it shows the
// results popup.
const MUSICBRAINZ_LOOKUP_REFRESH_MS = { running: 10000, idle: 300000, drawer: 60000 };
const musicBrainzLookups = { batches: [], signature: '', loadedAt: 0, promise: null, lookupsAvailable: false };

function mayRequestMusicBrainzLookups() {
  return state.status?.allowed_actions?.['catalogue.enrichment.request'] === true;
}

// Search items appear only once the server says a lookup can run (not while enrichment is off).
function canRequestMusicBrainzLookups() {
  return mayRequestMusicBrainzLookups() && musicBrainzLookups.lookupsAvailable;
}

function getMusicBrainzLookupBatches() {
  return musicBrainzLookups.batches;
}

// Piggybacks on the status poll: soon while a batch runs.
function refreshMusicBrainzLookupNotifications({ force = false, drawerOpened = false } = {}) {
  if (!mayRequestMusicBrainzLookups()) return Promise.resolve(false);
  if (musicBrainzLookups.promise) return musicBrainzLookups.promise;
  const interval = drawerOpened
    ? MUSICBRAINZ_LOOKUP_REFRESH_MS.drawer
    : musicBrainzLookups.batches.some((batch) => !batch.finished_at)
    ? MUSICBRAINZ_LOOKUP_REFRESH_MS.running
    : MUSICBRAINZ_LOOKUP_REFRESH_MS.idle;
  if (!force && Date.now() - musicBrainzLookups.loadedAt < interval) return Promise.resolve(false);
  musicBrainzLookups.promise = fetch('/api/musicbrainz/lookups', { headers: { Accept: 'application/json' } })
    .then(async (response) => {
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) return false;
      musicBrainzLookups.lookupsAvailable = payload.lookups_available !== false;
      const batches = Array.isArray(payload.batches) ? payload.batches : [];
      if (typeof applyEditsQueueWriteState === 'function') applyEditsQueueWriteState({ write_run: payload.write_run ?? null });
      if (typeof applyMatcherNotice === 'function') applyMatcherNotice(payload.matcher_notice ?? null);
      if (typeof applyWrongCovers === 'function') applyWrongCovers(payload.wrong_covers);
      const signature = JSON.stringify(batches);
      if (signature === musicBrainzLookups.signature) return false;
      musicBrainzLookups.signature = signature;
      musicBrainzLookups.batches = batches;
      if (typeof renderCoverLookupDrawer === 'function') renderCoverLookupDrawer();
      return true;
    })
    .catch(() => false)
    .finally(() => {
      musicBrainzLookups.loadedAt = Date.now();
      musicBrainzLookups.promise = null;
    });
  return musicBrainzLookups.promise;
}

// A look up runs, asked for or started by an unlink: the toast says so above whatever page is open, and its card
// appears now. While no look up can run it only waits, and nothing says it is searching.
function announceMusicBrainzLookup(subject) {
  if (canRequestMusicBrainzLookups()) {
    showToast(`Searching MusicBrainz for the ${subject}. The result appears in notifications.`, 'info', 3200);
  }
  void refreshMusicBrainzLookupNotifications({ force: true });
}

async function requestMusicBrainzLookup({ targetKind, albumKey = '', localArtistId = null }) {
  const target = albumKey ? { album_key: String(albumKey) } : { local_artist_id: Number(localArtistId) };
  try {
    const response = await fetch('/api/musicbrainz/lookups', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ target_kind: targetKind, ...target }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload?.detail || 'MusicBrainz lookup failed. Try again shortly.');
    announceMusicBrainzLookup(targetKind === 'artist' ? 'artist' : 'album');
    return payload;
  } catch (error) {
    showToast(error?.message || 'MusicBrainz lookup failed. Try again shortly.', 'error', 3200);
    return null;
  }
}

// Album menu (F): a lookup for the artist and for the album, also when it already has a match. The menu is the
// shared album-card menu.
function buildAlbumMenuMusicBrainzItems() {
  const contribute = typeof canContribute === 'function' && canContribute()
    ? ['<button type="button" class="album-card-context-menu-item" data-album-card-action="musicbrainz-contribute">Add to or fix in MusicBrainz</button>'] : [];
  const separator = '<div class="account-menu-separator" role="separator"></div>';
  if (!canRequestMusicBrainzLookups()) return contribute.length ? [separator, ...contribute] : [];
  return [
    separator, ...contribute,
    '<button type="button" class="album-card-context-menu-item" data-album-card-action="musicbrainz-search-artist">Search MusicBrainz for the artist</button>',
    '<button type="button" class="album-card-context-menu-item" data-album-card-action="musicbrainz-search-album">Search MusicBrainz for the album</button>',
  ];
}

// The page's own right to edit an album's identity, as the server gave it with the page.
function canEditAlbumIdentity(album) {
  return Boolean(album?.key) && window.AlbumHavenCapabilities?.allows?.('library.album_identity.edit') === true;
}

// Whether the album has a MusicBrainz ID, from what the page holds: its card's mark, else the opened album's release.
function albumHasMusicBrainzId(album) {
  return typeof album?.has_musicbrainz_id === 'boolean'
    ? album.has_musicbrainz_id : Boolean(album?.musicbrainz_release?.release_group_mbid);
}

// MusicBrainz Info, worded by whether the album has an ID; it verifies with its own client, so it stays while no
// lookup can run. Built with the menu's other entries: opening a menu asks the server nothing.
function buildAlbumMenuMusicBrainzInfoItems(album) {
  if (!canEditAlbumIdentity(album)) return [];
  return [`<button type="button" class="album-card-context-menu-item" data-album-card-action="musicbrainz-album-info">${
    albumHasMusicBrainzId(album) ? 'Edit MusicBrainz ID' : 'Add MusicBrainz Release Group ID'}</button>`];
}

const ALBUM_MENU_MUSICBRAINZ_ACTIONS = { 'musicbrainz-search-artist': 'artist', 'musicbrainz-search-album': 'album' };

function runAlbumMenuMusicBrainzAction(action, album) {
  if (action === 'musicbrainz-album-info') {
    if (album?.key) void openMusicBrainzAlbumInfo(album.key, album);
    return true;
  }
  if (action === 'musicbrainz-contribute') {
    if (album?.key) void openContributionsAbout('album_key', album.key);
    return true;
  }
  const targetKind = ALBUM_MENU_MUSICBRAINZ_ACTIONS[action];
  if (!targetKind) return false;
  if (album?.key) void requestMusicBrainzLookup({ targetKind, albumKey: album.key });
  return true;
}

// Notification card (H1): the shared card; its kind is its title.
function buildMusicBrainzLookupCardHtml(batch) {
  const total = Math.max(0, Number(batch.total || 0));
  const matched = Math.max(0, Number(batch.matched || 0));
  const notMatched = Math.max(0, Number(batch.not_matched || 0));
  const running = !batch.finished_at;
  const single = total === 1;
  const noun = Number(batch.albums) === total ? 'releases ' : Number(batch.artists) === total ? 'artists ' : '';
  const byline = single
    ? [batch.single_title, batch.single_target_kind === 'album' ? batch.single_artist_name : 'Artist'].filter(Boolean).join(' · ')
    : `${matched} ${noun}matched, ${notMatched} not matched`;
  const singleMissed = single && batch.single_outcome === 'not_matched';
  const statusLabel = running
    ? `Looking up${single ? '' : ` ${matched + notMatched} of ${total}`}`
    : single ? (singleMissed ? (batch.single_problem_label || 'Not matched') : 'MBID found') : `${total} looked up`;
  const stateClass = running ? 'is-running' : singleMissed ? 'is-failed' : 'is-completed';
  const elapsed = formatCoverLookupTaskElapsedLabel({
    status: running ? 'running' : 'completed', created_at: batch.started_at, finished_at: batch.finished_at,
  });
  return buildNotificationTaskCardHtml({
    kind: 'musicbrainz',
    stateClass,
    openAttributes: `data-open-musicbrainz-lookup-batch="${escapeHtml(batch.batch_id)}"`,
    openLabel: `Open ${NOTIFICATION_CARD_TITLES.musicbrainz} results: ${byline}`,
    coverHtml: '<span class="cover-lookup-task-cover is-placeholder" aria-hidden="true"></span>',
    byline,
    statusLabel,
    elapsedHtml: elapsed ? `<span class="cover-lookup-task-elapsed ${running ? 'is-active' : stateClass}">${escapeHtml(elapsed)}</span>` : '',
    actionsHtml: running ? '' : ButtonComponent.renderActionButton({
      icon: 'delete', semantic: 'destructive', ariaLabel: 'Delete notification', title: 'Delete notification',
      className: 'cover-lookup-task-clear', attributes: { 'data-dismiss-musicbrainz-lookup-batch': String(batch.batch_id) },
    }),
    progress: running ? Math.round(((matched + notMatched) / Math.max(1, total)) * 100) : 100,
  });
}

async function dismissMusicBrainzLookupBatch(batchId) {
  const previous = musicBrainzLookups.batches;
  musicBrainzLookups.batches = previous.filter((batch) => String(batch.batch_id) !== String(batchId));
  renderCoverLookupDrawer({ preserveInteraction: false });
  try {
    const response = await fetch(`/api/musicbrainz/lookups/batches/${encodeURIComponent(batchId)}/dismiss`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: '{}',
    });
    if (!response.ok) throw new Error('Failed to delete notification.');
    musicBrainzLookups.signature = '';
  } catch (error) {
    musicBrainzLookups.batches = previous;
    renderCoverLookupDrawer({ preserveInteraction: false });
    showToast(error.message, 'error', 2800);
  }
}

// Results popup (H2): the app's modal header and close button; rows are navigation-tree
// items, as in Problematic Files.
function buildMusicBrainzLookupResultRowHtml(item) {
  const isAlbum = item.target_kind === 'album';
  const title = (isAlbum ? item.album_title : item.artist_name) || 'Unknown';
  const loadedAlbum = isAlbum && typeof getIndexedAlbum === 'function' ? getIndexedAlbum(item.album_key) : null;
  const artworkLabel = isAlbum ? `Artwork for ${title}` : `Artist ${title}`;
  const artworkHtml = loadedAlbum
    ? buildUtilityAlbumArtbox(loadedAlbum, { label: artworkLabel })
    : buildAlbumArtboxHtml({ state: 'missing', label: artworkLabel });
  const mbid = String(item.result_mbid || '');
  const result = item.outcome === 'matched'
    ? `<span class="musicbrainz-lookup-result-mbid">${mbid ? `MBID ${escapeHtml(`${mbid.slice(0, 8)}…${mbid.slice(-4)}`)}`
      : item.target_kind === 'album' ? 'MBID found' : 'MBID per album'}</span>`
    : item.outcome === 'not_matched'
      ? buildAlertLabelHtml({ severity: 'warning', message: item.problem_label || 'Not matched' })
      : '<span class="musicbrainz-lookup-result-mbid">Looking up…</span>';
  const attributes = item.outcome === 'matched' && mbid
    ? { 'data-open-musicbrainz-url': `https://musicbrainz.org/${item.result_entity || 'artist'}/${mbid}` }
    : item.outcome === 'not_matched'
      ? { 'data-open-musicbrainz-lookup-problem': String(item.problem_occurrence_id || '') }
      : {};
  return window.NavigationTree.renderItem({
    variant: 'wide', action: true, key: String(item.request_id), label: title,
    subtitle: isAlbum ? item.artist_name || '' : 'Artist', year: isAlbum && item.year ? String(item.year) : '',
    artworkHtml, artworkLabel, count: null, attributes,
    className: 'musicbrainz-lookup-result', trailingHtml: `<span class="musicbrainz-lookup-result-detail">${result}</span>`,
  });
}

function renderMusicBrainzLookupResults(batch) {
  const modal = document.getElementById('musicbrainz-lookup-results-modal');
  if (!modal) return;
  const matched = Number(batch.matched || 0);
  const notMatched = Number(batch.not_matched || 0);
  modal.querySelector('#musicbrainz-lookup-results-summary').textContent = [
    `${matched} matched, ${notMatched} not matched.`,
    notMatched ? 'Not matched items are in Problematic Files.' : '',
    batch.finished_at ? '' : 'Still looking up…',
  ].filter(Boolean).join(' ');
  modal.querySelector('#musicbrainz-lookup-results-list').innerHTML = (batch.items || [])
    .map(buildMusicBrainzLookupResultRowHtml).join('');
}

async function openMusicBrainzLookupResults(batchId) {
  const modal = document.getElementById('musicbrainz-lookup-results-modal');
  if (!modal) return;
  try {
    const response = await fetch(`/api/musicbrainz/lookups/batches/${encodeURIComponent(batchId)}`,
      { headers: { Accept: 'application/json' } });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload?.batch) throw new Error(payload?.detail || 'Lookup results are unavailable.');
    renderMusicBrainzLookupResults(payload.batch);
    bindOverlayPointerOrigin(modal);
    modal.hidden = false;
    document.body.classList.add('modal-open');
    modal.querySelector('[data-close-musicbrainz-lookup-results]')?.focus?.();
  } catch (error) {
    showToast(error.message, 'error', 2800);
  }
}

function closeMusicBrainzLookupResults() {
  const modal = document.getElementById('musicbrainz-lookup-results-modal');
  if (!modal || modal.hidden) return false;
  modal.hidden = true;
  const otherModalOpen = ['track-modal', 'utility-modal', 'image-lightbox']
    .some((id) => document.getElementById(id)?.hidden === false);
  if (!otherModalOpen) document.body.classList.remove('modal-open');
  return true;
}

function openProblematicFilesFromMusicBrainzLookup(occurrenceId = '') {
  closeMusicBrainzLookupResults();
  state.coverLookup.drawerOpen = false;
  renderCoverLookupDrawer();
  if (occurrenceId) {
    void openMusicBrainzArtistProblem(occurrenceId);
    return;
  }
  setUtilityActiveTab('problematic-files');
  openUtilityModal({ resetSearch: true, resetSelection: false, forceLoad: true });
}

function handleMusicBrainzLookupEvent(event) {
  const target = event.target;
  if (event.type === 'keydown') {
    if (event.key === 'Escape' && closeMusicBrainzLookupResults()) {
      event.preventDefault();
      return true;
    }
    if (event.key !== 'Enter' && event.key !== ' ') return false;
  } else if (event.type !== 'click') {
    return false;
  }
  const albumLookup = target?.closest?.('[data-musicbrainz-lookup-album]');
  if (albumLookup && event.type === 'click') {
    event.preventDefault();
    void requestMusicBrainzLookup({ targetKind: 'album', albumKey: albumLookup.dataset.musicbrainzLookupAlbum });
    return true;
  }
  const dismiss = target?.closest?.('[data-dismiss-musicbrainz-lookup-batch]');
  if (dismiss && event.type === 'click') {
    event.preventDefault();
    event.stopPropagation();
    void dismissMusicBrainzLookupBatch(dismiss.getAttribute('data-dismiss-musicbrainz-lookup-batch'));
    return true;
  }
  const open = target?.closest?.('[data-open-musicbrainz-lookup-batch]');
  if (open) {
    event.preventDefault();
    void openMusicBrainzLookupResults(open.getAttribute('data-open-musicbrainz-lookup-batch'));
    return true;
  }
  if (event.type !== 'click') return false;
  const modal = document.getElementById('musicbrainz-lookup-results-modal');
  if (target?.closest?.('[data-close-musicbrainz-lookup-results]')
      || (modal && typeof overlayClickStartedOnOverlay === 'function' && overlayClickStartedOnOverlay(modal, event))) {
    event.preventDefault();
    closeMusicBrainzLookupResults();
    return true;
  }
  const problem = target?.closest?.('[data-open-musicbrainz-lookup-problem]');
  if (problem || target?.closest?.('[data-open-problematic-files-from-lookup]')) {
    event.preventDefault();
    openProblematicFilesFromMusicBrainzLookup(problem?.getAttribute('data-open-musicbrainz-lookup-problem') || '');
    return true;
  }
  return false;
}
