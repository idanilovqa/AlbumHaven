function invalidatePendingTrackModalLoad() {
  state.ui.pendingTrackModalLoadAlbumKey = '';
  state.ui.pendingTrackModalLoadToken = Number(state.ui.pendingTrackModalLoadToken || 0) + 1;
  return state.ui.pendingTrackModalLoadToken;
}

const trackModalAlbumDetailsLoads = new Map();
const trackModalSpeculativeAlbumDetailsLoadControllers = new Map();
const trackModalHydratedAlbumDetails = new Map();
const trackModalHydratedAlbumDetailsLru = new Map();
// Owner 2026-11-19: the details of the albums on screen load before the click. Hovered cards queue up to
// this many keys, two requests at a time; the cache keeps two screens of them.
const TRACK_MODAL_VISIBLE_PREWARM_CARD_LIMIT = 24;
const TRACK_MODAL_HYDRATED_ALBUM_DETAILS_LIMIT = TRACK_MODAL_VISIBLE_PREWARM_CARD_LIMIT * 2;
const TRACK_MODAL_SPECULATIVE_PREWARM_LIMIT = 2;
let trackModalActiveSpeculativePrewarms = 0;
let trackModalQueuedPrewarmKeys = [];
let trackModalCleanupGeneration = 0;
const trackModalSpeculativePrewarmControllers = new Set();
const trackModalCoverLoadSuspensionTokens = new Set();

// The newest library revision this page holds: the status poll's, or that of a current view it applied
// (a save's own view lands before the poll reports its revision).
function knownInventoryMutationRevision() {
  return Math.max(
    Number(state?.status?.inventory_mutation_revision || 0),
    Number(state?.ui?.appliedViewInventoryMutationRevision || 0),
  );
}

function albumRequiresHydration(album) {
  if (!album || typeof album !== 'object') return false;
  if (album.preview_only === true) return true;
  const tracks = Array.isArray(album.tracks) ? album.tracks : [];
  const declaredTrackCounts = [album.track_count_preview, album.track_count]
    .map((value) => Number(value))
    .filter((value) => Number.isFinite(value) && value > 0);
  return declaredTrackCounts.length > 0 && !declaredTrackCounts.includes(tracks.length);
}

// The details request returns what only album details carry (MusicBrainz type, Series and
// Featured In, a.k.a. titles); gallery payloads never do, even with every track.
function albumHasLoadedDetails(album) {
  return album?.album_details_loaded === true;
}

// MusicBrainz or Discogs data on album details (a provider type, series, a.k.a. titles, a correction, a
// track's sub-section or Latin title), its release pages, the facts below its tracks (a web page may be the only one
// with any) or a place apart in the track list (a joined bonus song, a song set on another edition's disc) that the
// gallery copy never carries, so the page shows it only when drawn again.
function albumDetailsCarryProviderData(album) {
  const present = (value) => Boolean(value) && !(Array.isArray(value) && !value.length);
  return Object.entries(album || {}).some(([field, value]) => /^(musicbrainz|discogs)_/.test(field) && present(value))
    || Boolean(album?.display_title || album?.display_artist || album?.display_edition)
    || present(album?.external_links) || Object.values(album?.facts || {}).some(present)
    || (Array.isArray(album?.track_rows) ? album.track_rows : []).some((row) => (
      row?.section || row?.title_transliteration || row?.edition_disc || row?.joined_bonus))
    || (Array.isArray(album?.tracks) ? album.tracks : []).some((track) => track?.display_title || track?.display_artist);
}

function renderTrackModalLoadingState(album) {
  let els = getTrackModalElements();
  if (!els.overlay || !album) return;
  if (typeof disposeAlbumTrackCreditMotion === 'function') disposeAlbumTrackCreditMotion(els.list);
  if (els.header && typeof buildTrackModalHeaderHtml === 'function') {
    writeAlbumDetailsHeader(els.header, buildTrackModalHeaderHtml(album));
    if (typeof watchAlbumDetailsTitle === 'function') watchAlbumDetailsTitle(els.header);
    els = getTrackModalElements();
  } else {
    els.title.textContent = [album.display_artist || album.album_artist || '', album.display_title || album.name || 'Album', album.year || ''].filter(Boolean).join(' - ');
  }
  els.subtitle.textContent = 'Loading album details...';
  if (els.folder) {
    els.folder.dataset.album = '';
    els.folder.dataset.albumKey = String(getAlbumRequestKey(album) || getAlbumIdentity(album) || album?.key || '');
  }
  if (els.editTags) {
    els.editTags.dataset.album = '';
    els.editTags.dataset.albumKey = String(getAlbumRequestKey(album) || getAlbumIdentity(album) || album?.key || '');
  }
  // The card's own picture shows at once, not after the details load: the one the preview cache holds, else loaded
  // through that cache. An image given the address itself requests the card's cover again (FTC-COVERS-014). The
  // details' render then reuses this element.
  // Owner 2026-12-07: loading the details again after a multi-cover save "returned to one art": the album's
  // saved covers stay stacked behind it, at the previews the loaded details show.
  const slots = typeof resolveAlbumDetailsCoverSlots === 'function' ? resolveAlbumDetailsCoverSlots(album) : [];
  const activeIndex = slots.length > 1 && typeof getTrackModalSelectedCoverIndex === 'function'
    ? getTrackModalSelectedCoverIndex(album) : 0;
  const coverSrc = activeIndex > 0 && !slots[activeIndex].unavailable
    ? albumDetailsCoverPreviewUrl(slots[activeIndex])
    : albumHasDisplayCover(album) ? buildAlbumDisplayCoverUrl(album) : '';
  // The same album loaded again (after a save or a library change) keeps the decoded pictures its artboxes show, and
  // loads none of them again: a new image showed an empty card, then the cover drawn in from the top (owner
  // 2026-12-09). The details' render then takes a changed front picture only once it has decoded.
  const sameAlbum = Boolean(coverSrc)
    && els.cover.dataset?.coverAlbumKey === String(getAlbumRequestKey(album) || getAlbumIdentity(album) || album?.key || '');
  const shownFront = sameAlbum ? els.cover.querySelector('.track-modal-cover-visual img') : null;
  const keptFront = shownFront?.getAttribute('data-cover-visual-state') === 'ready'
    && shownFront.complete && shownFront.naturalWidth > 0 ? shownFront : null;
  const keptRears = sameAlbum && typeof collectAlbumDetailsRearPictures === 'function'
    ? collectAlbumDetailsRearPictures(albumDetailsArtboxCoverStack(els.cover, 0)) : null;
  const heldSrc = coverSrc && !keptFront ? decodedCoverDisplaySrc(coverSrc) : '';
  const frontHtml = coverSrc
    ? buildAlbumArtboxHtml({
      state: 'ready',
      label: `Album cover for ${album.display_title || album.name || 'Album'}`,
      coverHtml: `<span class="track-modal-cover-visual">${keptFront ? '' : `<img${heldSrc ? ` src="${escapeHtml(heldSrc)}"` : ''} data-production-cover-src="${escapeHtml(coverSrc)}" data-loading-view-cover="1" alt="" decoding="async" data-cover-visual-state="ready" onload="handleAlbumDisplayCoverImageLoad(this)" onerror="handleAlbumDisplayCoverImageError(this)">`}</span>`,
    })
    : buildAlbumArtboxHtml({ state: 'loading', label: 'Loading cover art' });
  const coverHtml = `
    <div class="track-modal-cover-shell">
      ${coverSrc && slots.length > 1
    ? buildAlbumDetailsCoverStackHtml({ frontHtml, slots, activeIndex, albumName: album.name })
    : frontHtml}
    </div>
  `;
  if (keptRears) writeAlbumDetailsCoverMarkup(els.cover, coverHtml, (rear) => albumDetailsRedrawKeptPicture(keptRears, rear));
  else els.cover.innerHTML = coverHtml;
  if (keptFront) els.cover.querySelector('.track-modal-cover-visual')?.append(keptFront);
  const front = coverSrc && !keptFront ? els.cover.querySelector?.('.track-modal-cover-visual img') : null;
  if (front && !heldSrc) {
    loadTrackModalCoverImage(front, coverSrc, () => front.isConnected && !els.overlay.hidden);
  } else if (front && heldSrc !== coverSrc) {
    // Kept until the image has loaded: the cache may drop the picture meanwhile.
    galleryCoverPreviewCache.retainImageObjectUrl(front, heldSrc);
  }
  if (keptRears) keepAlbumDetailsRearPictures(keptRears, albumDetailsArtboxCoverStack(els.cover, 0));
  if (els.missingWarning) {
    els.missingWarning.hidden = true;
    els.missingWarning.innerHTML = '';
  }
  if (els.duplicateWarning) {
    els.duplicateWarning.hidden = true;
    els.duplicateWarning.innerHTML = '';
  }
  if (els.duplicateTabs) {
    els.duplicateTabs.hidden = true;
    els.duplicateTabs.innerHTML = '';
  }
  els.list.innerHTML = `
    <li class="track-modal-loading-row" role="status" aria-live="polite">
      <span class="ui-spinner ui-spinner--compact library-loader-spinner" aria-hidden="true"></span>
      <span>Loading album details...</span>
    </li>
  `;
  if (els.footer) {
    els.footer.hidden = true;
    els.footer.textContent = '';
  }
}

// The open album's details could not be loaded because the server cannot be reached: the artbox
// shows the offline cloud and the loading rows give way to the OfflineNotice line; nothing spins.
// The album Album Details shows as unreachable, loaded again once the server answers.
let trackModalUnreachableAlbum = null;

function renderTrackModalUnreachableState(album) {
  const els = getTrackModalElements();
  if (!els.overlay || !album) return;
  trackModalUnreachableAlbum = album;
  const detail = serverUnreachableDetail('the details');
  els.subtitle.textContent = '';
  els.cover.innerHTML = `
    <div class="track-modal-cover-shell">
      ${buildAlbumArtboxHtml({ state: 'offline', label: 'Cover art unavailable' })}
    </div>
  `;
  els.list.innerHTML = `<li class="track-modal-unreachable-row">${buildOfflineNoticeHtml({ variant: 'message', title: serverUnreachableTitle(), message: detail })}</li>`;
}

// The server answers again (onServerReachableAgain): Album Details still showing either state for the
// album it is open on loads that album.
function reloadTrackModalAfterServerReachable() {
  const els = getTrackModalElements();
  const shown = state.modalReleases?.[state.modalReleaseIndex];
  const album = trackModalUnreachableAlbum || (shown?.fromDeviceCopy ? shown : null);
  trackModalUnreachableAlbum = null;
  if (!album || !els.overlay || els.overlay.hidden || !shown) return;
  if (String(getAlbumRequestKey(shown) || '') !== String(getAlbumRequestKey(album) || '')) return;
  // Details shown from the device copy are loaded again from the server, never kept as loaded.
  openTrackModal({ ...album, preview_only: true, fromDeviceCopy: false });
}
if (typeof onServerReachableAgain === 'function') onServerReachableAgain(reloadTrackModalAfterServerReachable);

function clearTrackModalRenderedState() {
  const els = getTrackModalElements();
  if (!els.overlay) return;
  if (typeof disposeAlbumTrackCreditMotion === 'function') disposeAlbumTrackCreditMotion(els.list);
  if (els.title) {
    els.title.textContent = '';
  }
  if (els.subtitle) {
    els.subtitle.textContent = '';
  }
  if (els.cover) {
    els.cover.innerHTML = '';
  }
  if (els.missingWarning) {
    els.missingWarning.hidden = true;
    els.missingWarning.innerHTML = '';
  }
  if (els.duplicateWarning) {
    els.duplicateWarning.hidden = true;
    els.duplicateWarning.innerHTML = '';
  }
  if (els.duplicateTabs) {
    els.duplicateTabs.hidden = true;
    els.duplicateTabs.innerHTML = '';
  }
  if (els.list) {
    els.list.innerHTML = '';
  }
  if (els.footer) {
    els.footer.hidden = true;
    els.footer.textContent = '';
  }
  if (els.tabs) {
    els.tabs.hidden = true;
    els.tabs.innerHTML = '';
  }
  if (els.folder?.dataset) {
    els.folder.dataset.album = '';
    els.folder.dataset.albumKey = '';
  }
  if (els.editTags?.dataset) {
    els.editTags.dataset.album = '';
    els.editTags.dataset.albumKey = '';
  }
}

function scheduleTrackModalCleanupAfterPaint(generation, coverLoadSuspensionTokens = []) {
  const cleanup = () => {
    coverLoadSuspensionTokens.forEach((token) => resumeGalleryCoverLoadToken(token));
    if (generation !== trackModalCleanupGeneration) return;
    const els = getTrackModalElements();
    if (!els.overlay?.hidden) return;
    clearTrackModalRenderedState();
    if (typeof compactCurrentViewForIdle === 'function') {
      compactCurrentViewForIdle();
    }
  };
  if (typeof scheduleBrowserAnimationFrame !== 'function') {
    cleanup();
    return;
  }
  scheduleBrowserAnimationFrame(() => scheduleBrowserAnimationFrame(cleanup));
}

function openTrackModalShell(album, releaseSet = getAlbumReleaseSet(album)) {
  const els = getTrackModalElements();
  if (!els.overlay || !album) return;
  state.modalReleases = Array.isArray(releaseSet?.releases) && releaseSet.releases.length
    ? releaseSet.releases
    : [album];
  state.modalReleaseIndex = Number.isInteger(releaseSet?.selectedIndex)
    ? Math.max(0, Math.min(releaseSet.selectedIndex, state.modalReleases.length - 1))
    : 0;
  hideVersionContextMenu();
  renderTrackModalLoadingState(album);
  if (typeof renderTrackModalTabs === 'function') renderTrackModalTabs(els);
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
  if (typeof syncMobileAlbumComposition === 'function') syncMobileAlbumComposition(album);
  if (typeof presentMobileAlbumPage === 'function') presentMobileAlbumPage(album);
  if (typeof syncMobileAlbumComposition === 'function') syncMobileAlbumComposition(album);
}

function suspendGalleryCoverLoadsForTrackModal() {
  if (
    typeof virtualGrid !== 'undefined'
    && virtualGrid
    && typeof virtualGrid.suspendSelectedArtistCoverLoadsForUserAction === 'function'
  ) {
    const token = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
    if (token) trackModalCoverLoadSuspensionTokens.add(token);
    return token;
  }
  return 0;
}

function resumeGalleryCoverLoadsAfterTrackModalAction(token = 0) {
  const normalizedToken = Number(token);
  if (!normalizedToken || !trackModalCoverLoadSuspensionTokens.delete(normalizedToken)) return false;
  return resumeGalleryCoverLoadToken(normalizedToken);
}

function resumeGalleryCoverLoadToken(token = 0) {
  const normalizedToken = Number(token);
  if (!normalizedToken) return false;
  if (
    typeof virtualGrid !== 'undefined'
    && virtualGrid
    && typeof virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction === 'function'
  ) {
    return virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(normalizedToken);
  }
  return false;
}

function takeAllGalleryCoverLoadSuspensionTokens() {
  const tokens = Array.from(trackModalCoverLoadSuspensionTokens);
  tokens.forEach((token) => trackModalCoverLoadSuspensionTokens.delete(token));
  return tokens;
}

function getTrackModalAlbumVersionKey(album) {
  if (!album) return '';
  const normalize = (value) => String(value ?? '').trim().toLocaleLowerCase();
  return JSON.stringify([
    normalize(getAlbumRequestKey(album) || getAlbumIdentity(album)),
    normalize(album.album_artist || album.artist),
    normalize(album.name || album.album),
    normalize(album.year),
    normalize(album.edition),
  ]);
}

function cacheHydratedTrackModalAlbum(albumKey, album, options = {}) {
  if (!album) return;
  const requestedKey = String(albumKey || '').trim();
  const resolvedAlbum = attachGalleryPlaybackContextToAlbum(album);
  const liveAliases = getTrackModalAlbumKeyAliases(requestedKey, resolvedAlbum);
  const aliases = Array.from(new Set([
    ...liveAliases,
    ...Array.from(options.aliases || [], (alias) => String(alias || '').trim()),
  ].filter(Boolean)));
  const trustedAliases = new Set(
    Array.from(options.aliases || [], (alias) => String(alias || '').trim()).filter(Boolean),
  );
  const replacedAlbums = new Set(
    aliases.map((alias) => trackModalHydratedAlbumDetails.get(alias)).filter(Boolean),
  );
  const previewAlbumsByAlias = new Map();
  aliases.forEach((alias) => {
    const indexedAlbum = state?.gallery?.albumIndex instanceof Map
      ? state.gallery.albumIndex.get(alias)
      : null;
    if (albumRequiresHydration(indexedAlbum)) previewAlbumsByAlias.set(alias, indexedAlbum);
  });
  replacedAlbums.forEach((replacedAlbum) => {
    const replacedEntry = trackModalHydratedAlbumDetailsLru.get(replacedAlbum);
    replacedEntry?.previewAlbumsByAlias?.forEach((previewAlbum, alias) => {
      if (!previewAlbumsByAlias.has(alias)) previewAlbumsByAlias.set(alias, previewAlbum);
    });
  });
  aliases.forEach((alias) => {
    trackModalHydratedAlbumDetails.set(alias, resolvedAlbum);
  });
  liveAliases.forEach((alias) => {
    if (state?.gallery?.albumIndex instanceof Map) {
      const indexedAlbum = state.gallery.albumIndex.get(alias);
      if (
        options.tagEditMutationClaim
        && trackModalAlbumsShareLogicalRelease(indexedAlbum, resolvedAlbum)
        && !trackModalAlbumsHaveCompatibleMembership(indexedAlbum, resolvedAlbum)
      ) return;
      state.gallery.albumIndex.set(alias, resolvedAlbum);
    }
  });
  replacedAlbums.forEach((replacedAlbum) => {
    if (replacedAlbum === resolvedAlbum) return;
    const remainsCached = Array.from(trackModalHydratedAlbumDetails.values())
      .some((cachedAlbum) => cachedAlbum === replacedAlbum);
    if (!remainsCached) trackModalHydratedAlbumDetailsLru.delete(replacedAlbum);
  });
  // The ETag of a server answer, so the page can keep it once opened (album-details-cache.js). `keepOpenedCopies`: the
  // caller (a tag save) has already dropped the copies of the albums it changed; the rest stay.
  const etag = options.etag || (typeof albumDetailsAnswerEtag === 'function' ? albumDetailsAnswerEtag(album) : '');
  if (typeof updateOpenedAlbumDetails === 'function' && !options.keepOpenedCopies) {
    updateOpenedAlbumDetails(aliases, resolvedAlbum, etag);
  }
  trackModalHydratedAlbumDetailsLru.delete(resolvedAlbum);
  trackModalHydratedAlbumDetailsLru.set(
    resolvedAlbum,
    {
      aliases,
      previewAlbumsByAlias,
      trustedAliases,
      inventoryMutationRevision: knownInventoryMutationRevision(),
      tagEditMutationClaim: options.tagEditMutationClaim || null,
      etag,
    },
  );
  while (trackModalHydratedAlbumDetailsLru.size > TRACK_MODAL_HYDRATED_ALBUM_DETAILS_LIMIT) {
    const oldestAlbum = trackModalHydratedAlbumDetailsLru.keys().next().value;
    const oldestEntry = trackModalHydratedAlbumDetailsLru.get(oldestAlbum);
    trackModalHydratedAlbumDetailsLru.delete(oldestAlbum);
    trackModalHydratedAlbumDetails.forEach((cachedAlbum, alias) => {
      if (cachedAlbum === oldestAlbum) trackModalHydratedAlbumDetails.delete(alias);
    });
    if (state?.gallery?.albumIndex instanceof Map) {
      (oldestEntry?.aliases || []).forEach((alias) => {
        if (state.gallery.albumIndex.get(alias) !== oldestAlbum) return;
        const previewAlbum = oldestEntry.previewAlbumsByAlias.get(alias);
        if (previewAlbum) {
          state.gallery.albumIndex.set(alias, previewAlbum);
        } else {
          state.gallery.albumIndex.delete(alias);
        }
      });
    }
  }
}

// The loaded server answer for the release [album] shows, with its ETag, found by its keys and album id: the album
// shown is often another object than the answer (its full gallery card, whose rows the answer adds afterwards).
function loadedTrackModalAlbumDetails(album) {
  const albumId = Number(album?.album_id || album?.id || 0);
  for (const alias of getTrackModalAlbumKeyAliases(getAlbumRequestKey(album), album)) {
    const loaded = trackModalHydratedAlbumDetails.get(alias);
    const etag = loaded && trackModalHydratedAlbumDetailsLru.get(loaded)?.etag;
    if (etag && Number(loaded.album_id || loaded.id || 0) === albumId) return { album: loaded, etag };
  }
  return null;
}

// Details the server sent are kept once Album Details shows them (album-details-cache.js); an edit not yet saved is
// never kept.
function rememberShownTrackModalAlbumDetails(album) {
  if (typeof rememberOpenedAlbumDetails !== 'function'
    || (typeof hasPendingTagEditViewMutations === 'function' && hasPendingTagEditViewMutations())) return;
  const loaded = loadedTrackModalAlbumDetails(album);
  rememberOpenedAlbumDetails(loaded?.album || album, loaded?.etag);
}

// A save drops the albums' copies kept once opened too; a library change keeps them, to show at once and check.
function invalidateHydratedTrackModalAlbumDetails(albums, { keepOpenedCopies = false } = {}) {
  const candidates = Array.isArray(albums) ? albums.filter(Boolean) : [];
  if (!candidates.length) return 0;
  if (!keepOpenedCopies && typeof forgetOpenedAlbumDetails === 'function') {
    forgetOpenedAlbumDetails(candidates.flatMap((album) => getTrackModalAlbumKeyAliases(getAlbumRequestKey(album), album)));
  }
  // A cached copy is dropped by itself: following its key would also drop a newer copy of the same album
  // cached under that key since (FTC-TAGS-009, hosted run 46274284252). Any other album is matched by key.
  const cachedCandidates = candidates.filter((album) => trackModalHydratedAlbumDetailsLru.has(album));
  const targetAliases = new Set();
  candidates.forEach((album) => {
    if (trackModalHydratedAlbumDetailsLru.has(album)) return;
    getTrackModalAlbumKeyAliases(getAlbumRequestKey(album), album).forEach((alias) => {
      targetAliases.add(alias);
    });
  });
  const invalidatedAlbums = new Set([
    ...cachedCandidates,
    ...Array.from(targetAliases, (alias) => trackModalHydratedAlbumDetails.get(alias)).filter(Boolean),
  ]);
  invalidatedAlbums.forEach((cachedAlbum) => {
    const cachedEntry = trackModalHydratedAlbumDetailsLru.get(cachedAlbum);
    trackModalHydratedAlbumDetails.forEach((mappedAlbum, alias) => {
      if (mappedAlbum === cachedAlbum) trackModalHydratedAlbumDetails.delete(alias);
    });
    if (state?.gallery?.albumIndex instanceof Map) {
      (cachedEntry?.aliases || []).forEach((alias) => {
        if (state.gallery.albumIndex.get(alias) !== cachedAlbum) return;
        const previewAlbum = cachedEntry.previewAlbumsByAlias.get(alias);
        if (previewAlbum) state.gallery.albumIndex.set(alias, previewAlbum);
        else state.gallery.albumIndex.delete(alias);
      });
    }
    trackModalHydratedAlbumDetailsLru.delete(cachedAlbum);
  });
  return invalidatedAlbums.size;
}

// Details fetched once this page already showed `throughRevision` hold that revision's changes and stay.
// `namedAlbumKeys` (albums whose ratings changed) are dropped too, unless fetched at or after a
// `throughRevision` announced with them: a save that re-keys an album's ratings writes both at once.
function invalidateAllHydratedTrackModalAlbumDetails(throughRevision = Infinity, namedAlbumKeys = []) {
  const named = new Set(namedAlbumKeys);
  const namedThroughRevision = throughRevision > 0 ? throughRevision : Infinity;
  const cachedAlbums = Array.from(trackModalHydratedAlbumDetailsLru.keys()).filter((album) => {
    const entry = trackModalHydratedAlbumDetailsLru.get(album);
    const claim = entry?.tagEditMutationClaim;
    const revision = Number(entry?.inventoryMutationRevision || 0);
    const isNamed = named.size > 0 && (entry?.aliases || []).some((alias) => named.has(String(alias)));
    if (revision >= (isNamed ? namedThroughRevision : throughRevision)) return false;
    return !(claim
      && typeof tagEditViewMutationStillOwnsResources === 'function'
      && tagEditViewMutationStillOwnsResources(claim));
  });
  if (!cachedAlbums.length) return 0;
  return invalidateHydratedTrackModalAlbumDetails(cachedAlbums, { keepOpenedCopies: true });
}

function getTrackModalAlbumKeyAliases(albumKey, album = null) {
  const normalizedAlbumKey = String(albumKey || '').trim();
  const indexedAlbum = album || getIndexedAlbum(normalizedAlbumKey);
  return Array.from(new Set([
    normalizedAlbumKey,
    String(getAlbumRequestKey(indexedAlbum) || '').trim(),
    String(getAlbumIdentity(indexedAlbum) || '').trim(),
    getTrackModalAlbumVersionKey(indexedAlbum),
  ].filter(Boolean)));
}

function trackModalAlbumsShareLogicalRelease(leftAlbum, rightAlbum) {
  if (!leftAlbum || !rightAlbum) return false;
  const normalize = (value) => String(value ?? '').trim().toLocaleLowerCase();
  return normalize(leftAlbum.album_artist || leftAlbum.artist)
      === normalize(rightAlbum.album_artist || rightAlbum.artist)
    && normalize(leftAlbum.name || leftAlbum.album)
      === normalize(rightAlbum.name || rightAlbum.album)
    && normalize(leftAlbum.year) === normalize(rightAlbum.year)
    && normalize(leftAlbum.edition) === normalize(rightAlbum.edition);
}

function trackModalAlbumsHaveCompatibleMembership(indexedAlbum, cachedAlbum) {
  if (!indexedAlbum || !cachedAlbum) return true;
  const cachedTracks = Array.isArray(cachedAlbum.tracks) ? cachedAlbum.tracks : [];
  if (albumRequiresHydration(indexedAlbum)) {
    const declaredTrackCounts = [indexedAlbum.track_count_preview, indexedAlbum.track_count]
      .map((value) => Number(value))
      .filter((value) => Number.isFinite(value) && value >= 0);
    return !declaredTrackCounts.length || declaredTrackCounts.includes(cachedTracks.length);
  }
  if (!Array.isArray(indexedAlbum.tracks)) return true;
  const trackPaths = (tracks) => new Set(
    tracks.map((track) => String(track?.path || '').trim()).filter(Boolean),
  );
  const indexedPaths = trackPaths(indexedAlbum.tracks);
  const cachedPaths = trackPaths(cachedTracks);
  return indexedPaths.size === cachedPaths.size
    && Array.from(indexedPaths).every((path) => cachedPaths.has(path));
}

function getCachedHydratedTrackModalAlbum(albumKey) {
  const normalizedAlbumKey = String(albumKey || '').trim();
  if (!normalizedAlbumKey) return null;
  const cachedAlbum = trackModalHydratedAlbumDetails.get(normalizedAlbumKey);
  if (cachedAlbum && !albumRequiresHydration(cachedAlbum)) {
    const indexedAlbum = getIndexedAlbum(normalizedAlbumKey);
    const cachedEntry = trackModalHydratedAlbumDetailsLru.get(cachedAlbum);
    if (Array.isArray(cachedAlbum.release_candidate_family_keys)
      && typeof getManualVersionFamilyKeys === 'function') {
      const rules = typeof getAlbumReleaseRules === 'function' ? getAlbumReleaseRules(cachedAlbum) : state.view;
      const currentFamily = [...getManualVersionFamilyKeys(String(cachedAlbum.key || ''), rules?.manual_version_links || {})].sort();
      const cachedFamily = [...cachedAlbum.release_candidate_family_keys].map(String).sort();
      if (JSON.stringify(currentFamily) !== JSON.stringify(cachedFamily)) {
        invalidateHydratedTrackModalAlbumDetails([cachedAlbum]);
        return null;
      }
    }
    const cachedInventoryRevision = Number(cachedEntry?.inventoryMutationRevision || 0);
    const currentInventoryRevision = knownInventoryMutationRevision();
    const pendingMutationOwnsCachedMembership = Boolean(
      cachedEntry?.tagEditMutationClaim
      && typeof tagEditViewMutationStillOwnsResources === 'function'
      && tagEditViewMutationStillOwnsResources(cachedEntry.tagEditMutationClaim)
    );
    if (
      cachedInventoryRevision < currentInventoryRevision
      && !pendingMutationOwnsCachedMembership
    ) {
      invalidateHydratedTrackModalAlbumDetails([cachedAlbum], { keepOpenedCopies: true });
      return null;
    }
    const trustedAlias = cachedEntry?.trustedAliases?.has(normalizedAlbumKey);
    if (
      indexedAlbum
      && (
        !trackModalAlbumsShareLogicalRelease(indexedAlbum, cachedAlbum)
        || (!trustedAlias && !trackModalAlbumsHaveCompatibleMembership(indexedAlbum, cachedAlbum))
      )
    ) {
      return null;
    }
    trackModalHydratedAlbumDetailsLru.delete(cachedAlbum);
    trackModalHydratedAlbumDetailsLru.set(cachedAlbum, cachedEntry);
    return cachedAlbum;
  }
  return null;
}

function resolveGalleryPlaybackContext(playbackContext) {
  if (!playbackContext || typeof playbackContext !== 'object') return null;
  return playbackContext;
}

function resolveAlbumPlaybackContextFromView(album) {
  const playbackContext = state?.view?.playback_context;
  if (!playbackContext || typeof playbackContext !== 'object') return null;
  const albumRef = String(getAlbumRequestKey(album) || album?.key || '').trim();
  if (!albumRef) return null;
  const orderedAlbumRefs = Array.isArray(playbackContext.ordered_album_refs)
    ? playbackContext.ordered_album_refs.map((value) => String(value || '').trim()).filter(Boolean)
    : [];
  if (!orderedAlbumRefs.includes(albumRef)) return null;
  return resolveGalleryPlaybackContext(playbackContext);
}

function attachGalleryPlaybackContextToAlbum(album) {
  if (!album || typeof album !== 'object') return album;
  const playbackContext = resolveGalleryPlaybackContext(album.playback_context)
    || resolveAlbumPlaybackContextFromView(album);
  if (!playbackContext) return album;
  return {
    ...album,
    playback_context: playbackContext,
  };
}

async function fetchTrackModalAlbumDetails(albumKey, options = {}) {
  const normalizedAlbumKey = String(albumKey || '').trim();
  if (!normalizedAlbumKey) return null;
  const albumId = Number(options.albumId || 0);
  const albumIdQuery = Number.isInteger(albumId) && albumId > 0
    ? `&album_id=${encodeURIComponent(String(albumId))}`
    : '';
  const lineageQuery = options.resolveLineage === true ? '&resolve_lineage=1' : '';
  const albumKeyUrl = `/album-details?album_key=${encodeURIComponent(normalizedAlbumKey)}`;
  // `etag`: the copy the page shows asks whether it is current; unchanged, the server answers a bodiless 304.
  const requestOptions = {
    headers: { Accept: 'application/json', ...(options.etag ? { 'If-None-Match': options.etag } : {}) },
    priority: options.speculative === true ? 'low' : 'high',
    ...(options.etag ? { cache: 'no-store' } : {}),
    ...(options.signal ? { signal: options.signal } : {}),
  };
  let response = await fetchRetryingPendingProjection(`${albumKeyUrl}${albumIdQuery}${lineageQuery}`, requestOptions);
  let payload = null;
  try {
    payload = await response.json();
  } catch (_error) {
    payload = null;
  }
  if (
    albumIdQuery
    && response.status === 400
    && payload?.error === 'Unsupported album-details query parameter'
    && Array.isArray(payload.unsupported_parameters)
    && payload.unsupported_parameters.includes('album_id')
  ) {
    response = await fetchRetryingPendingProjection(albumKeyUrl, requestOptions);
    try {
      payload = await response.json();
    } catch (_error) {
      payload = null;
    }
  }
  if (options.etag && response.status === 304) return { notModified: true };
  if (typeof applyArtistLabels === 'function') applyArtistLabels(payload?.artist_labels);
  if (response.ok && payload?.ok && payload?.album && isDeviceCopyAnswer(response)) {
    return { ...payload.album, fromDeviceCopy: true };
  }
  if (!response.ok || !payload?.ok || !payload?.album) {
    const error = new Error(payload?.error || `Album detail request failed: ${response.status}`);
    error.status = response.status;
    if (Array.isArray(payload?.current_releases)) error.currentReleases = payload.current_releases;
    throw error;
  }
  // Marked on the parsed response itself, which the details caches keep by identity.
  payload.album.album_details_loaded = true;
  // Owner (2026-11-23): a save still finishing shows its values in the track table too.
  const pendingTagEdits = typeof window !== 'undefined' ? window.AlbumHavenPendingTagEdits : null;
  const album = pendingTagEdits?.overlayAlbumDetails ? pendingTagEdits.overlayAlbumDetails(payload.album) : payload.album;
  if (typeof noteAlbumDetailsAnswerEtag === 'function') noteAlbumDetailsAnswerEtag(album, response.headers?.get?.('ETag'));
  return album;
}

function sameAlbumTrackPaths(first, second) {
  const paths = (album) => (Array.isArray(album?.tracks) ? album.tracks : [])
    .map((track) => String(track?.path || '')).sort();
  const [left, right] = [paths(first), paths(second)];
  return left.length === right.length && left.every((path, index) => path === right[index]);
}

// The album an open modal shows is gone and no current album descends from it: the refreshed
// gallery's cards are where it is chosen again.
function closeTrackModalForChangedAlbum() {
  closeTrackModal();
  showToast('This album changed—choose it again in the gallery.', 'info', 4200);
}

// The album an open modal shows was regrouped elsewhere; its lineage decides what opens. The one album it
// became opens at once. Split into several, the stale album closes and a chooser asks which to open
// (closing the chooser leaves the refreshed gallery). With no descendant, it goes back to the gallery.
async function followRegroupedOpenAlbum(albumKey, album) {
  let successor = null;
  let releases = [];
  try {
    successor = await fetchTrackModalAlbumDetails(albumKey, {
      albumId: album?.album_id || album?.id,
      resolveLineage: true,
    });
  } catch (error) {
    releases = Array.isArray(error.currentReleases) ? error.currentReleases : [];
  }
  if (successor) {
    openTrackModal(successor);
    return;
  }
  if (releases.length < 2 || typeof chooseCurrentAlbumRelease !== 'function') {
    closeTrackModalForChangedAlbum();
    return;
  }
  closeTrackModal();
  const chosen = await chooseCurrentAlbumRelease(releases, {
    title: 'Album regrouped',
    message: `This album was regrouped and is now split into ${releases.length} albums. Choose the one you want to open.`,
    submitLabel: 'Open album',
    ariaLabel: 'Current releases',
  });
  if (!chosen) return;
  const key = chosen.album_key || chosen.key;
  openTrackModal({ ...chosen, key, preview_only: true, tracks: [] });
}

function albumDetailsAnswerIsComplete(album) {
  return String(album?.inventory_status || '') === 'missing'
    || (Array.isArray(album?.tracks) && album.tracks.length > 0);
}

// The details an album opens with at once: those loaded, else the copy kept when it was last opened, checked once in
// the background (album-details-cache.js), unless its card already names other tracks or another release (a split
// or a merge). None: it loads them. A card rendered before a library change (`stale`) skips the loaded details: only
// the copy, which asks the server for exactly its album id, may stand in until the server answers.
function trackModalAlbumDetailsAtOnce(albumKey, albumId, { stale = false } = {}) {
  const normalizedAlbumKey = String(albumKey || '').trim();
  const loaded = stale ? null : getCachedHydratedTrackModalAlbum(normalizedAlbumKey);
  if (loaded || typeof findOpenedAlbumDetails !== 'function') return loaded;
  const copy = findOpenedAlbumDetails(normalizedAlbumKey, albumId);
  const card = copy ? getIndexedAlbum(normalizedAlbumKey) : null;
  if (!copy || (card && !(trackModalAlbumsShareLogicalRelease(card, copy) && trackModalAlbumsHaveCompatibleMembership(card, copy)))) {
    return null;
  }
  checkOpenedAlbumDetails(normalizedAlbumKey, copy);
  return copy;
}

function loadTrackModalAlbumDetails(albumKey, options = {}) {
  const normalizedAlbumKey = String(albumKey || '').trim();
  if (!normalizedAlbumKey) return Promise.resolve(null);
  const requiresIdentityResolution = options.canonicalRefresh === true;
  const cachedAlbum = requiresIdentityResolution
    ? null
    : getCachedHydratedTrackModalAlbum(normalizedAlbumKey);
  if (cachedAlbum) return Promise.resolve(cachedAlbum);
  const requestAliases = getTrackModalAlbumKeyAliases(normalizedAlbumKey);
  const existingLoad = requestAliases
    .map((alias) => trackModalAlbumDetailsLoads.get(alias))
    .find(Boolean);
  if (existingLoad && !requiresIdentityResolution) {
    const speculativeController = trackModalSpeculativeAlbumDetailsLoadControllers.get(existingLoad);
    if (options.speculative === true || !speculativeController) return existingLoad;
    trackModalSpeculativeAlbumDetailsLoadControllers.delete(existingLoad);
    trackModalSpeculativePrewarmControllers.delete(speculativeController);
    return existingLoad;
  }
  const requestInventoryRevision = knownInventoryMutationRevision();
  let load = null;
  load = fetchTrackModalAlbumDetails(normalizedAlbumKey, options)
    .then((album) => {
      const currentAlbum = getCachedHydratedTrackModalAlbum(normalizedAlbumKey);
      const currentClaim = trackModalHydratedAlbumDetailsLru.get(currentAlbum)?.tagEditMutationClaim;
      if (currentClaim && typeof tagEditViewMutationStillOwnsResources === 'function'
          && tagEditViewMutationStillOwnsResources(currentClaim)) {
        // A response started before an edit cannot replace its pending membership,
        // even before that edit advances the inventory revision.
        return currentAlbum;
      }
      if (requestInventoryRevision !== knownInventoryMutationRevision()) {
        // Release only this request's aliases before joining or starting a load
        // under the current revision. Foreground callers never receive stale data.
        trackModalAlbumDetailsLoads.forEach((mappedLoad, alias) => {
          if (mappedLoad === load) trackModalAlbumDetailsLoads.delete(alias);
        });
        const promotedToForeground = options.speculative === true
          && options.controller
          && !trackModalSpeculativeAlbumDetailsLoadControllers.has(load);
        return loadTrackModalAlbumDetails(normalizedAlbumKey,
          promotedToForeground ? { ...options, speculative: false } : options);
      }
      // A present album answered with no tracks is the brief window before a post-save relation projection
      // publishes (FTC-ALBUM-DETAILS-021). Keeping it would leave Album Details empty after the publish, so the
      // next open asks again; a missing album legitimately has none and is kept.
      if (!albumDetailsAnswerIsComplete(album)) return album;
      // Details from the device copy stand in until the server answers; they are never kept as
      // loaded, so the next open asks the server again.
      if (album?.fromDeviceCopy) return album;
      cacheHydratedTrackModalAlbum(normalizedAlbumKey, album);
      getTrackModalAlbumKeyAliases(normalizedAlbumKey, album).forEach((alias) => {
        trackModalAlbumDetailsLoads.set(alias, load);
      });
      if (typeof refreshTagEditorMusicBrainzRelease === 'function') refreshTagEditorMusicBrainzRelease(normalizedAlbumKey, album);
      return album;
    })
    .finally(() => {
      trackModalSpeculativeAlbumDetailsLoadControllers.delete(load);
      trackModalAlbumDetailsLoads.forEach((mappedLoad, alias) => {
        if (mappedLoad === load) trackModalAlbumDetailsLoads.delete(alias);
      });
    });
  if (options.speculative === true && options.controller) {
    trackModalSpeculativeAlbumDetailsLoadControllers.set(load, options.controller);
  }
  requestAliases.forEach((alias) => trackModalAlbumDetailsLoads.set(alias, load));
  return load;
}

// Albums this session edited: their rows were rendered optimistically, so they are not reloaded
// by identity, and a split they made is followed by name and year.
const locallyEditedAlbumKeys = new Set();

function rememberLocallyEditedAlbum(album) {
  const albumKey = String(getAlbumRequestKey(album) || '').trim();
  if (albumKey) locallyEditedAlbumKeys.add(albumKey);
}

// This session's own edit can split an album whose card or open modal still names the old
// identity. Its name and year still identify the release the user meant, so follow that one
// without asking; any other case returns null and goes back to the gallery's cards.
async function findLocallyEditedSplitRelease(albumKey, album) {
  if (!locallyEditedAlbumKeys.has(albumKey)) return null;
  let releases;
  try {
    return await fetchTrackModalAlbumDetails(albumKey, {
      albumId: album?.album_id || album?.id,
      resolveLineage: true,
    });
  } catch (error) {
    releases = error.currentReleases || [];
  }
  const matches = releases.filter((release) => (
    String(release?.name || '') === String(album?.name || '')
    && String(release?.year || '') === String(album?.year || '')
  ));
  if (matches.length !== 1) return null;
  const key = matches[0].album_key || matches[0].key;
  rememberLocallyEditedAlbum({ key });
  return { ...matches[0], key, preview_only: true, tracks: [] };
}

async function refreshOpenTrackModalAfterInventoryMutation() {
  const els = getTrackModalElements();
  const openAlbum = state.modalReleases?.[state.modalReleaseIndex] || null;
  if (!els.overlay || els.overlay.hidden || !openAlbum) return false;
  const albumKey = String(getAlbumRequestKey(openAlbum) || '').trim();
  if (!albumKey) return false;
  const albumVersionKey = getTrackModalAlbumVersionKey(openAlbum);
  // Rows this session edited were rendered optimistically, so they stay until canonical details land.
  const editedLocally = locallyEditedAlbumKeys.has(albumKey);
  // Shown from a kept copy, it asks only whether that changed (FTC-ALBUM-DETAILS-045); a change updates it in place.
  const keptCheck = !editedLocally && typeof checkShownOpenedAlbumDetails === 'function'
    ? checkShownOpenedAlbumDetails(albumKey, openAlbum.album_id || openAlbum.id)
    : null;
  if (keptCheck) {
    await keptCheck;
    return true;
  }
  if (!editedLocally && albumRequiresHydration(openAlbum)) renderTrackModalLoadingState(openAlbum);
  let refreshedAlbum = null;
  let loadError = null;
  try {
    refreshedAlbum = await loadTrackModalAlbumDetails(albumKey, {
      albumId: openAlbum.album_id || openAlbum.id,
      canonicalRefresh: true,
    });
  } catch (error) {
    loadError = error;
  }
  const currentAlbum = state.modalReleases?.[state.modalReleaseIndex] || null;
  if (
    els.overlay.hidden
    || !currentAlbum
    || (
      String(getAlbumRequestKey(currentAlbum) || '').trim() !== albumKey
      && getTrackModalAlbumVersionKey(currentAlbum) !== albumVersionKey
    )
  ) return false;
  if (loadError?.status === 404) {
    // A card clicked after the change is still loading its details: that open gives way to the refreshed
    // gallery when its own request is answered. Only Album Details that had opened is followed or asked.
    if (String(state.ui?.pendingTrackModalLoadAlbumKey || '').trim() === albumKey) return false;
    if (trackModalOpenedOutOfContactAlbumKey === albumKey) {
      giveWayToRefreshedGallery();
      return false;
    }
    const release = await findLocallyEditedSplitRelease(albumKey, openAlbum);
    if (els.overlay.hidden || state.modalReleases?.[state.modalReleaseIndex] !== currentAlbum) return false;
    if (release) {
      openTrackModal(release);
      return true;
    }
    // This session's own save rebinds the modal when it completes; a key derived before the server
    // added a release discriminator (::year::) is not an album that changed elsewhere.
    if (editedLocally) return false;
    await followRegroupedOpenAlbum(albumKey, openAlbum);
    return true;
  }
  if (loadError) throw loadError;
  trackModalOpenedOutOfContactAlbumKey = '';
  refreshOpenTrackModalVersionState(albumKey, refreshedAlbum);
  return true;
}

let trackModalPrewarmsHeldBy = null;

// While the Problematic Files list is read, no new prefetch leaves: the list's slowest first answers were the ones with
// two prefetches sent beside the request. They wait in the queue, which a scroll or a navigation still clears, and
// leave once the list has answered or failed. Requests already sent finish, and opening an album never waits here.
function trackModalPrewarmsAreHeld() {
  const listLoad = state?.utility?.loading ? state.utility.loadPromise : null;
  if (!listLoad) return false;
  if (trackModalPrewarmsHeldBy !== listLoad) {
    trackModalPrewarmsHeldBy = listLoad;
    const release = () => {
      if (trackModalPrewarmsHeldBy === listLoad) trackModalPrewarmsHeldBy = null;
      drainQueuedTrackModalAlbumDetailsPrewarms();
    };
    listLoad.then(release, release);
  }
  return true;
}

function queueTrackModalAlbumDetailsPrewarm(albumKey) {
  const normalizedAlbumKey = String(albumKey || '').trim();
  if (!normalizedAlbumKey) return;
  const committedQuery = String(state?.view?.query || '');
  const draftQuery = String(state?.ui?.searchDraftQuery ?? committedQuery);
  if (
    state?.busy
    || state?.ui?.albumDetailPrewarmSearchSuspended
    || draftQuery !== committedQuery
  ) return;
  if (getCachedHydratedTrackModalAlbum(normalizedAlbumKey)) return;
  const indexedAlbum = getIndexedAlbum(normalizedAlbumKey);
  if (!albumRequiresHydration(indexedAlbum)) return;
  // An album kept once opened opens from memory and checks itself then: it is never loaded whole ahead.
  if (typeof findOpenedAlbumDetails === 'function'
    && findOpenedAlbumDetails(normalizedAlbumKey, indexedAlbum.album_id || indexedAlbum.id, { peek: true })) return;
  const existingLoad = getTrackModalAlbumKeyAliases(normalizedAlbumKey)
    .map((alias) => trackModalAlbumDetailsLoads.get(alias))
    .find(Boolean);
  if (existingLoad) {
    existingLoad.catch(() => {});
    return;
  }
  if (trackModalActiveSpeculativePrewarms >= TRACK_MODAL_SPECULATIVE_PREWARM_LIMIT || trackModalPrewarmsAreHeld()) {
    // The latest intent (a hover, then the visible cards in screen order) goes first once a slot frees.
    trackModalQueuedPrewarmKeys = [normalizedAlbumKey, ...trackModalQueuedPrewarmKeys.filter(
      (key) => key !== normalizedAlbumKey,
    )].slice(0, TRACK_MODAL_VISIBLE_PREWARM_CARD_LIMIT);
    return;
  }
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  if (controller) trackModalSpeculativePrewarmControllers.add(controller);
  trackModalActiveSpeculativePrewarms += 1;
  loadTrackModalAlbumDetails(normalizedAlbumKey, {
    albumId: indexedAlbum.album_id || indexedAlbum.id,
    controller,
    signal: controller?.signal,
    speculative: true,
  }).catch(() => {
    // User-facing errors are shown only when the user actually opens the modal.
  }).finally(() => {
    if (controller) trackModalSpeculativePrewarmControllers.delete(controller);
    trackModalActiveSpeculativePrewarms = Math.max(0, trackModalActiveSpeculativePrewarms - 1);
    drainQueuedTrackModalAlbumDetailsPrewarms();
  });
}

function drainQueuedTrackModalAlbumDetailsPrewarms() {
  while (
    trackModalQueuedPrewarmKeys.length
    && trackModalActiveSpeculativePrewarms < TRACK_MODAL_SPECULATIVE_PREWARM_LIMIT
    && !trackModalPrewarmsAreHeld()
  ) {
    queueTrackModalAlbumDetailsPrewarm(trackModalQueuedPrewarmKeys.shift());
  }
}

function clearQueuedTrackModalAlbumDetailsPrewarms() {
  trackModalQueuedPrewarmKeys = [];
}

function cancelTrackModalAlbumDetailsPrewarms() {
  clearQueuedTrackModalAlbumDetailsPrewarms();
  // Unregister aborted loads now: their rejection can settle a task later, and an
  // open in between must start its own request instead of joining a doomed one.
  trackModalAlbumDetailsLoads.forEach((load, alias) => {
    if (trackModalSpeculativeAlbumDetailsLoadControllers.has(load)) trackModalAlbumDetailsLoads.delete(alias);
  });
  trackModalSpeculativeAlbumDetailsLoadControllers.clear();
  trackModalSpeculativePrewarmControllers.forEach((controller) => controller.abort());
  trackModalSpeculativePrewarmControllers.clear();
}

function visibleGalleryAlbumButtons(containerEl, scrollEl, limit) {
  if (!(containerEl instanceof HTMLElement) || !(scrollEl instanceof HTMLElement)) return [];
  const boundedLimit = Math.max(0, Number(limit) || 0);
  if (!boundedLimit) return [];
  const scrollRect = scrollEl.getBoundingClientRect();
  const visibleButtons = [];
  for (const button of containerEl.querySelectorAll('.album-title-button[data-open-tracklist="1"][data-album-key]')) {
    if (!(button instanceof HTMLElement)) continue;
    const rect = button.getBoundingClientRect();
    if (!(rect.width > 0 && rect.height > 0)) continue;
    if (rect.bottom <= scrollRect.top || rect.top >= scrollRect.bottom) continue;
    visibleButtons.push(button);
    if (visibleButtons.length >= boundedLimit) break;
  }
  return visibleButtons;
}

function queueVisibleTrackModalAlbumDetailsPrewarm(containerEl, scrollEl) {
  // A settled range replaces the previous range's queue; requests already in flight finish. As on main,
  // only the first visible cards are prefetched: the rest load on hover or click, so what was never
  // asked for is never kept on the device (FTC-IAR-W13/W26).
  trackModalQueuedPrewarmKeys = visibleGalleryAlbumButtons(
    containerEl,
    scrollEl,
    TRACK_MODAL_SPECULATIVE_PREWARM_LIMIT,
  ).map((button) => String(button.getAttribute('data-album-key') || '').trim()).filter(Boolean);
  drainQueuedTrackModalAlbumDetailsPrewarms();
}

// Owner 2026-11-16: an album's other selected covers sit behind its main cover in Album Details. Their
// previews load for the settled visible gallery cards, so opening the album shows them at once. Low
// priority, once per URL, and paused while a search is being typed, like the Album Details prewarm.
// They start only when no card is waiting for its own cover (owner 2026-11-22).
const VISIBLE_SELECTED_COVER_PRELOAD_CARDS = 60;
const preloadedAlbumDetailsCoverUrls = new Set();
let selectedCoverPreloadWaiting = false;

// The addresses the page's images show or load (with those Album Details loads off the page to show next), and a
// test of a (relative) address against them. Cover responses are not kept for new images, so preloading an address
// already on the page requests it again (owner 2026-12-09: no picture on screen is fetched again). Read once per pass.
function coverAddressesOnPage() {
  const addresses = new Set();
  const offPage = typeof albumDetailsCoverPicturesLoadingOffPage === 'function' ? albumDetailsCoverPicturesLoadingOffPage() : [];
  [...Array.from(globalThis.document?.images || []), ...offPage].forEach((image) => {
    if (image.currentSrc) addresses.add(image.currentSrc);
    if (image.src) addresses.add(image.src);
  });
  const base = globalThis.location?.href || 'http://localhost/';
  return (source) => addresses.size > 0 && addresses.has(new URL(source, base).href);
}

function preloadVisibleAlbumDetailsCovers(containerEl, scrollEl) {
  if (typeof Image !== 'function' || state?.busy || state?.ui?.albumDetailPrewarmSearchSuspended) return;
  if (typeof galleryCoverLoadScheduler !== 'undefined' && !galleryCoverLoadScheduler.isForegroundIdle()) {
    if (selectedCoverPreloadWaiting) return;
    selectedCoverPreloadWaiting = true;
    galleryCoverLoadScheduler.whenForegroundIdle().then(() => {
      selectedCoverPreloadWaiting = false;
      preloadVisibleAlbumDetailsCovers(containerEl, scrollEl);
    });
    return;
  }
  const isOnPage = coverAddressesOnPage();
  visibleGalleryAlbumButtons(containerEl, scrollEl, VISIBLE_SELECTED_COVER_PRELOAD_CARDS).forEach((button) => {
    const album = getIndexedAlbum(String(button.getAttribute('data-album-key') || '').trim());
    resolveAlbumDetailsCoverSlots(album).slice(1).forEach((slot) => {
      const source = slot.unavailable ? '' : albumDetailsCoverPreviewUrl(slot);
      if (!source || preloadedAlbumDetailsCoverUrls.has(source) || isOnPage(source)) return;
      preloadedAlbumDetailsCoverUrls.add(source);
      const image = new Image();
      image.fetchPriority = 'low';
      image.decoding = 'async';
      image.onerror = () => preloadedAlbumDetailsCoverUrls.delete(source);
      image.src = source;
    });
  });
  preloadVisibleGalleryFullSizeArt(containerEl, scrollEl);
}

// Owner 2026-12-09: "when I click into full size i don't want to see it being loading long time". The full-size
// art a user may open next is downloaded and decoded ahead, two at a time at low priority, once the previews have
// painted and the page is idle: the covers Album Details' artboxes show, and in a selected artist's (or artist
// family's) gallery the front cover of each card on screen. Nothing else is preloaded: never another image of an
// album's folder, never a whole view, nothing on a Save-Data connection. The viewer opens these exact addresses,
// so it shows the decoded picture, or takes over the download still running (claimFullSizeArtPreload).
const FULL_SIZE_ART_PRELOAD_CONCURRENCY = 2;
// The first artbox's selected covers (at most three) and the second artbox's cover.
const ALBUM_DETAILS_FULL_SIZE_ART_LIMIT = 4;
const GALLERY_FULL_SIZE_ART_CARD_LIMIT = 24;
// `base` is what Album Details or the gallery last planned; the viewer's plan keeps it and adds the shown picture's
// neighbours, and closing the viewer returns to it.
// `opened` are the last pictures the viewer downloaded itself: one opened again shows at once (owner 2026-12-29).
const FULL_SIZE_ART_OPENED_LIMIT = 4;
const fullSizeArtPreload = { planned: [], entries: new Map(), running: 0, idle: null, generation: 0, base: [], opened: new Set() };

function cancelFullSizeArtPreloadIdle() {
  const idle = fullSizeArtPreload.idle;
  fullSizeArtPreload.idle = null;
  if (idle?.kind === 'idle') globalThis.cancelIdleCallback?.(idle.id);
  else if (idle) clearBrowserTimeout(idle.id);
}

function settleFullSizeArtPreload(entry, decoded) {
  if (entry.settled) return;
  entry.settled = true;
  entry.decoded = decoded;
  fullSizeArtPreload.running -= 1;
  entry.resolve(decoded);
}

function startFullSizeArtPreload(url, priority) {
  const image = new Image();
  image.fetchPriority = priority;
  image.decoding = 'async';
  const entry = { image, decoded: false, settled: false, resolve: null, ready: null };
  entry.ready = new Promise((resolve) => { entry.resolve = resolve; });
  fullSizeArtPreload.running += 1;
  fullSizeArtPreload.entries.set(url, entry);
  const finish = (decoded) => {
    if (entry.settled) return;
    settleFullSizeArtPreload(entry, decoded);
    if (!decoded && fullSizeArtPreload.entries.get(url) === entry) fullSizeArtPreload.entries.delete(url);
    pumpFullSizeArtPreload();
  };
  image.onload = () => Promise.resolve(image.decode?.()).then(() => finish(true), () => finish(false));
  image.onerror = () => finish(false);
  image.src = url;
  return entry;
}

function pumpFullSizeArtPreload() {
  while (fullSizeArtPreload.running < FULL_SIZE_ART_PRELOAD_CONCURRENCY && fullSizeArtPreload.planned.length) {
    startFullSizeArtPreload(fullSizeArtPreload.planned.shift(), 'low');
  }
}

// Replaces what is preloaded with `urls`, in order, starting once `after` resolves and the page is idle. A picture
// still wanted keeps its download or decoded copy; one no longer wanted is dropped, its download cancelled. The
// viewer's plan also keeps (without downloading more of) the base plan.
function planFullSizeArtPreload(urls, { after = null, limit = ALBUM_DETAILS_FULL_SIZE_ART_LIMIT, viewer = false } = {}) {
  const wanted = [...new Set(urls.map((url) => String(url || '').trim()).filter(Boolean))].slice(0, limit);
  if (!viewer) fullSizeArtPreload.base = wanted;
  const kept = viewer ? [...wanted, ...fullSizeArtPreload.base] : wanted;
  fullSizeArtPreload.entries.forEach((entry, url) => {
    if (kept.includes(url) || fullSizeArtPreload.opened.has(url)) return;
    fullSizeArtPreload.entries.delete(url);
    if (!entry.settled) entry.image.removeAttribute('src');
    settleFullSizeArtPreload(entry, false);
  });
  cancelFullSizeArtPreloadIdle();
  const generation = ++fullSizeArtPreload.generation;
  fullSizeArtPreload.planned = [];
  if (globalThis.navigator?.connection?.saveData === true || typeof Image !== 'function') return;
  const planned = wanted.filter((url) => !fullSizeArtPreload.entries.has(url));
  if (!planned.length) return;
  Promise.resolve(after).then(() => {
    if (generation !== fullSizeArtPreload.generation) return;
    fullSizeArtPreload.planned = planned;
    const start = () => {
      fullSizeArtPreload.idle = null;
      if (generation === fullSizeArtPreload.generation) pumpFullSizeArtPreload();
    };
    fullSizeArtPreload.idle = typeof globalThis.requestIdleCallback === 'function'
      ? { kind: 'idle', id: globalThis.requestIdleCallback(start, { timeout: 1000 }) }
      : { kind: 'timeout', id: scheduleBrowserTimeout(start, 0) };
  });
}

function cancelFullSizeArtPreload() {
  planFullSizeArtPreload([]);
}

// Closing the viewer drops the neighbours it preloaded, their downloads cancelled, and resumes the base plan.
function endFullSizeArtViewerPreload() {
  planFullSizeArtPreload(fullSizeArtPreload.base, { limit: fullSizeArtPreload.base.length });
}

// The viewer opening `url` takes its preload: decoded, or its download still running. A planned picture whose
// download has not started starts now, ahead of the rest. Null when `url` was never planned.
function claimFullSizeArtPreload(url) {
  const key = String(url || '').trim();
  const entry = fullSizeArtPreload.entries.get(key);
  if (entry || !fullSizeArtPreload.planned.includes(key)) return entry || null;
  fullSizeArtPreload.planned = fullSizeArtPreload.planned.filter((planned) => planned !== key);
  return startFullSizeArtPreload(key, 'high');
}

function rememberOpenedFullSizeArt(key) {
  const { opened } = fullSizeArtPreload;
  opened.delete(key);
  opened.add(key);
  if (opened.size > FULL_SIZE_ART_OPENED_LIMIT) opened.delete(opened.values().next().value);
}

// Art about to open: its full size starts now, so one the browser holds has decoded before the viewer shows.
function prepareFullSizeArt(url) {
  const key = String(url || '').trim();
  if (!key || typeof Image !== 'function') return;
  rememberOpenedFullSizeArt(key);
  if (!claimFullSizeArtPreload(key)) startFullSizeArtPreload(key, 'high');
}

// The viewer keeps the full size it downloaded and decoded itself like a preloaded one.
function adoptFullSizeArtPreload(url, image) {
  const key = String(url || '').trim();
  if (!key) return;
  rememberOpenedFullSizeArt(key);
  if (fullSizeArtPreload.entries.has(key)) return;
  fullSizeArtPreload.entries.set(key, {
    image, decoded: true, settled: true, resolve: null, ready: Promise.resolve(true),
  });
}

// Owner 2026-12-11: while the viewer is open, the full size of the picture after and the one before the picture
// shown is preloaded, nothing else: the picture shown keeps its own download, and the base plan its decoded copies.
function preloadLightboxNeighbourArt(items, index) {
  const fullSize = (item) => (item && !item.unavailable ? String(item.src || '').trim() : '');
  const shown = fullSize(items[index]);
  planFullSizeArtPreload([
    fullSizeArtPreload.entries.has(shown) ? shown : '',
    fullSize(items[index + 1]),
    fullSize(items[index - 1]),
  ], { limit: 3, viewer: true });
}

function fullSizeArtViewerOpen() {
  const overlay = typeof getLightboxElements === 'function' ? getLightboxElements().overlay : null;
  return Boolean(overlay && !overlay.hidden);
}

// Resolves once the image has painted a picture, or failed to.
function albumArtPreviewPainted(image) {
  if (image.complete && image.naturalWidth > 0) return Promise.resolve();
  return new Promise((resolve) => {
    image.addEventListener('load', resolve, { once: true });
    image.addEventListener('error', resolve, { once: true });
  });
}

// Album Details preloads the full-size art of the covers its artboxes show, front cover first, once every preview
// they show has painted.
function preloadAlbumDetailsFullSizeArt(coverElement, album) {
  if (!coverElement?.querySelector || fullSizeArtViewerOpen()) return;
  const front = coverElement.querySelector('.track-modal-cover-shell:not(.track-modal-additional-artbox) [data-open-lightbox="1"]');
  const second = coverElement.querySelector('.track-modal-additional-artbox [data-open-lightbox="1"]');
  const activeIndex = Number(front?.getAttribute('data-selected-cover-index') || 0);
  const rearCovers = resolveAlbumDetailsCoverSlots(album)
    .filter((slot, index) => index !== activeIndex && !slot.unavailable)
    .map((slot) => albumFullSizeArtUrl(album, slot));
  const previews = [front, second].map((trigger) => trigger?.querySelector('img'))
    .concat([...(coverElement.querySelectorAll?.('.album-details-cover-stack__rear img') || [])]).filter(Boolean);
  planFullSizeArtPreload([
    front?.getAttribute('data-cover-src'),
    ...rearCovers,
    second?.getAttribute('data-cover-src'),
  ], { after: Promise.all(previews.map(albumArtPreviewPainted)) });
}

// A selected artist's (or artist family's) gallery preloads the front cover of each card on screen. All artists,
// searches across the library and Loose Tracks preload nothing at full size.
function preloadVisibleGalleryFullSizeArt(containerEl, scrollEl) {
  const trackModal = typeof getTrackModalElements === 'function' ? getTrackModalElements().overlay : null;
  if ((trackModal && !trackModal.hidden) || fullSizeArtViewerOpen()) return;
  const view = state?.view || {};
  // Loose Tracks and a scan page keep the selected artist in the view but are not that artist's gallery.
  const otherPage = Boolean(state?.ui?.looseTracksNavigationActive || state?.ui?.scanPageReturnContext
    || (typeof libraryLooseTracksPageOpen === 'function' && libraryLooseTracksPageOpen()));
  if (otherPage || !String(view.selected_artist || '').trim() || String(view.query || '').trim()
    || view.all_artists_active) {
    cancelFullSizeArtPreload();
    return;
  }
  planFullSizeArtPreload(visibleGalleryAlbumButtons(containerEl, scrollEl, GALLERY_FULL_SIZE_ART_CARD_LIMIT).map((button) => {
    const album = getIndexedAlbum(String(button.getAttribute('data-album-key') || '').trim());
    return album ? albumFullSizeArtUrl(album, resolveAlbumDetailsCoverSlots(album)[0]) : '';
  }), { limit: GALLERY_FULL_SIZE_ART_CARD_LIMIT });
}

// Until a tag edit is saved, the server (and any earlier hydrated copy) still holds the album
// as it was. The card is what the user sees, so details add the tracks the unsaved edit moved
// in (the card carries them). A full card also drops tracks the edit moved out; a compact card
// knows only its additions, so it never removes saved members.
function overlayPendingTagEditMembership(hydratedAlbum, visibleAlbum) {
  if (!hydratedAlbum || !visibleAlbum || hydratedAlbum === visibleAlbum
      || typeof hasPendingTagEditViewMutations !== 'function'
      || !hasPendingTagEditViewMutations()) return hydratedAlbum;
  const membership = Array.isArray(visibleAlbum.track_paths)
    ? new Set(visibleAlbum.track_paths.map((path) => String(path || '')).filter(Boolean))
    : null;
  if (!membership?.size) return hydratedAlbum;
  const hydratedTracks = Array.isArray(hydratedAlbum.tracks) ? hydratedAlbum.tracks : [];
  const known = new Set(hydratedTracks.map((track) => String(track?.path || '')));
  const movedIn = (Array.isArray(visibleAlbum.tracks) ? visibleAlbum.tracks : [])
    .filter((track) => membership.has(String(track?.path || '')) && !known.has(String(track?.path || '')));
  const kept = visibleAlbum.preview_only === true
    ? hydratedTracks
    : hydratedTracks.filter((track) => membership.has(String(track?.path || '')));
  if (!movedIn.length && kept.length === hydratedTracks.length) return hydratedAlbum;
  const tracks = [...kept, ...movedIn];
  if (typeof compareAlbumTracks === 'function') tracks.sort(compareAlbumTracks);
  const totalDurationSeconds = tracks.reduce((sum, track) => {
    const duration = Number(track?.duration_seconds || 0);
    return sum + (Number.isFinite(duration) ? Math.max(0, duration) : 0);
  }, 0);
  return {
    ...hydratedAlbum,
    tracks,
    track_paths: tracks.map((track) => String(track?.path || '')).filter(Boolean),
    track_count: tracks.length,
    track_count_preview: tracks.length,
    total_duration_seconds: totalDurationSeconds,
    ...(typeof formatCanonicalAlbumDuration === 'function'
      ? { total_duration_display: formatCanonicalAlbumDuration(totalDurationSeconds) }
      : {}),
  };
}

const ALBUM_OPEN_PHASES = ['shell', 'details-requested', 'details-loaded', 'rendered'];

// Named marks for each phase of opening Album Details, so a slow open shows where its time went.
// Each open replaces the previous one's marks.
function markAlbumOpenPhase(phase) {
  if (typeof performance === 'undefined' || typeof performance.mark !== 'function') return;
  if (phase === ALBUM_OPEN_PHASES[0]) {
    ALBUM_OPEN_PHASES.forEach((name) => performance.clearMarks?.(`album-haven:album-open:${name}`));
  }
  performance.mark(`album-haven:album-open:${phase}`);
}

// The album a card opened at once, from details in memory, while the status connection was lost: the page had
// not heard of a change made meanwhile, so that open is a card opened after the change. Emptied when the server
// answers for the album or Album Details closes.
let trackModalOpenedOutOfContactAlbumKey = '';

// A card opened after its album changed gives way to the refreshed gallery.
function giveWayToRefreshedGallery() {
  closeTrackModal();
  if (typeof refreshCurrentViewAfterBackgroundCompletion === 'function') {
    refreshCurrentViewAfterBackgroundCompletion().catch((refreshError) => {
      console.error('[AlbumHaven][AlbumDetails] Failed to refresh the gallery.', refreshError);
    });
  }
}

function openTrackModal(album, options = {}) {
  const els = getTrackModalElements();
  if (!els.overlay || !album) return;
  const opensFromGallery = els.overlay.hidden;
  if (opensFromGallery) trackModalOpenedOutOfContactAlbumKey = '';
  // The gallery card Album Details was opened from keeps its hover frame until it closes; an
  // edition switch or a refresh of the open Album Details keeps it.
  if ((options.originCardKey || els.overlay.hidden) && typeof setAlbumCardSurface === 'function') {
    setAlbumCardSurface('album-details', options.originCardKey);
  }
  trackModalCleanupGeneration += 1;
  if (options.foreground && document.getElementById('utility-modal')?.hidden === false) {
    els.overlay.classList.add('is-above-settings');
  }
  state.ui.trackModalCoverLightboxGallery = options.coverLightboxGallery !== false;
  state.ui.trackModalSelectedCoverBrowser = null;
  if (typeof clearPendingSelectedArtistReconcile === 'function') {
    clearPendingSelectedArtistReconcile();
  }
  let albumWithPlaybackContext = attachGalleryPlaybackContextToAlbum(album);
  if (!albumRequiresHydration(albumWithPlaybackContext) && typeof flattenVisibleAlbums === 'function') {
    // An earlier full copy predates an unsaved tag edit; the visible card carries the edit.
    const requestKey = getAlbumRequestKey(albumWithPlaybackContext);
    const card = flattenVisibleAlbums().find((candidate) => getAlbumRequestKey(candidate) === requestKey);
    albumWithPlaybackContext = overlayPendingTagEditMembership(albumWithPlaybackContext, card);
  }
  // Details already in memory render at once, never behind a loading frame.
  let detailsAlbum = album;
  const detailsAtOnce = albumRequiresHydration(albumWithPlaybackContext)
    ? trackModalAlbumDetailsAtOnce(
      getAlbumRequestKey(albumWithPlaybackContext),
      albumWithPlaybackContext.album_id || albumWithPlaybackContext.id,
      { stale: albumWithPlaybackContext.refresh_identity === true },
    )
    : null;
  if (detailsAtOnce) {
    detailsAlbum = overlayPendingTagEditMembership(detailsAtOnce, albumWithPlaybackContext);
    albumWithPlaybackContext = attachGalleryPlaybackContextToAlbum(detailsAlbum);
  }
  if (albumRequiresHydration(albumWithPlaybackContext)) {
    const albumKey = getAlbumRequestKey(albumWithPlaybackContext);
    const loadToken = invalidatePendingTrackModalLoad();
    state.ui.pendingTrackModalLoadAlbumKey = albumKey;
    markAlbumOpenPhase('shell');
    // Before the loading view: suspending cancels every cover load under way, and the view may start its own.
    const coverLoadSuspensionToken = suspendGalleryCoverLoadsForTrackModal();
    openTrackModalShell(albumWithPlaybackContext, options.releaseSet);
    // Already offline: Offline at once instead of loading rows; an answer still replaces it.
    if (isOfflineShown()) renderTrackModalUnreachableState(albumWithPlaybackContext);
    markAlbumOpenPhase('details-requested');
    const detailsPromise = loadTrackModalAlbumDetails(albumKey, {
      albumId: albumWithPlaybackContext.album_id || albumWithPlaybackContext.id,
      canonicalRefresh: albumWithPlaybackContext.refresh_identity === true,
    });
    detailsPromise.then((hydratedAlbum) => {
      if (loadToken !== state.ui.pendingTrackModalLoadToken) return;
      markAlbumOpenPhase('details-loaded');
      const refreshedAlbum = getIndexedAlbum(albumKey);
      const resolvedAlbum = overlayPendingTagEditMembership(
        (!refreshedAlbum || albumRequiresHydration(refreshedAlbum)) ? hydratedAlbum : refreshedAlbum,
        albumWithPlaybackContext,
      );
      if (loadToken !== state.ui.pendingTrackModalLoadToken) return;
      if (!resolvedAlbum || albumRequiresHydration(resolvedAlbum) || els.overlay.hidden) return;
      trackModalUnreachableAlbum = null;
      invalidatePendingTrackModalLoad();
      openTrackModal(resolvedAlbum, { ...options, foreground: false });
    }).catch(async (error) => {
      if (loadToken !== state.ui.pendingTrackModalLoadToken) return;
      if (error.status === 404) {
        const release = await findLocallyEditedSplitRelease(albumKey, albumWithPlaybackContext);
        if (loadToken !== state.ui.pendingTrackModalLoadToken) return;
        if (release) {
          openTrackModal(release);
          return;
        }
        // Owner (2026-11-21): "This album changed" belongs only to a modal that was already open on
        // the old identity. A card opened after the change just gives way to the refreshed gallery.
        giveWayToRefreshedGallery();
        return;
      }
      if (error?.serverUnreachable) {
        renderTrackModalUnreachableState(albumWithPlaybackContext);
        return;
      }
      console.error('[AlbumHaven][AlbumDetails] Failed to load full album details.', error);
      showToast('Unable to load album details.', 'error', 3200);
    }).finally(() => {
      resumeGalleryCoverLoadsAfterTrackModalAction(coverLoadSuspensionToken);
    });
    return;
  }
  invalidatePendingTrackModalLoad();
  if (opensFromGallery && state.status?.status_connection_lost === true) {
    trackModalOpenedOutOfContactAlbumKey = String(getAlbumRequestKey(albumWithPlaybackContext) || '').trim();
  }
  // Edition hydration must not rebuild the tabs around a different base name.
  const preserved = options.releaseSet;
  const preservedAlbum = preserved?.releases?.[preserved.selectedIndex];
  const releaseSet = preservedAlbum
    && getAlbumRequestKey(preservedAlbum) === getAlbumRequestKey(albumWithPlaybackContext)
    ? {
      releases: preserved.releases.map((release, index) => index === preserved.selectedIndex
        ? { ...albumWithPlaybackContext, tabLabel: release.tabLabel } : release),
      selectedIndex: preserved.selectedIndex,
    }
    : getAlbumReleaseSet(albumWithPlaybackContext);
  state.modalReleases = releaseSet.releases;
  state.modalReleaseIndex = releaseSet.selectedIndex;
  hideVersionContextMenu();
  renderTrackModalRelease(state.modalReleases[state.modalReleaseIndex]);
  markAlbumOpenPhase('rendered');
  rememberShownTrackModalAlbumDetails(detailsAlbum);
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
  if (typeof presentMobileAlbumPage === 'function') presentMobileAlbumPage(albumWithPlaybackContext);
  if (typeof syncMobileAlbumComposition === 'function') syncMobileAlbumComposition(albumWithPlaybackContext);
  revealTrackModalSearchDisc(getAlbumRequestKey(albumWithPlaybackContext));
  attachSharedPlayer();
  completeOpenTrackModalAlbumDetails(albumWithPlaybackContext);
}

// INT-036: gallery copies leave out track rows (display titles and featured credits) to keep the
// gallery payload small, and every gallery copy lacks what only album details carry (MusicBrainz
// type, Series and Featured In, a.k.a. titles, sub-sections, Latin titles, corrections). An album
// opened from one still renders at once, and its keyed, shared /album-details request completes it
// when it answers, if the album is still the one open:
// - details with MusicBrainz or Discogs data draw the page again with them (it recomposes the phone
//   page too), never with other tracks than the open album's: details cached
//   before a move or split still list the old tracks;
// - otherwise the track rows are added in place. The gallery copy can also predate a cover the
//   server has applied since (an automatic provider cover): when the page shows no cover and the
//   server's details have one, the page is drawn again with it (FTC-COVERS-018).
// Details from the device copy, or a held copy, never replace a cover the page already shows.
function completeOpenTrackModalAlbumDetails(album) {
  const albumKey = String(getAlbumRequestKey(album) || '').trim();
  // A shared key alone can name several releases: only a copy that carries its own album id asks.
  const albumId = Number(album?.album_id || album?.id || 0);
  if (!albumKey || !Number.isInteger(albumId) || albumId <= 0) return;
  if (albumHasLoadedDetails(album) || album.inventory_status === 'missing') return;
  const generation = trackModalCleanupGeneration;
  const detailsAtOnce = trackModalAlbumDetailsAtOnce(albumKey, albumId);
  (detailsAtOnce ? Promise.resolve(detailsAtOnce) : loadTrackModalAlbumDetails(albumKey, { albumId })).then((details) => {
    const els = getTrackModalElements();
    const openAlbum = state.modalReleases?.[state.modalReleaseIndex];
    if (generation !== trackModalCleanupGeneration || !els.overlay || els.overlay.hidden
      || String(getAlbumRequestKey(openAlbum) || '').trim() !== albumKey) return;
    const coverArrived = !details.fromDeviceCopy && !albumHasDisplayCover(openAlbum) && albumHasDisplayCover(details);
    const coverFieldsOf = (source) => Object.fromEntries(Object.entries(source).filter(([field]) => field.includes('cover')));
    if (albumHasLoadedDetails(details) && !albumRequiresHydration(details)
      && sameAlbumTrackPaths(details, openAlbum) && albumDetailsCarryProviderData(details)) {
      const withContext = attachGalleryPlaybackContextToAlbum(coverArrived ? details : { ...details, ...coverFieldsOf(openAlbum) });
      // An edition tab keeps its label.
      const completed = openAlbum.tabLabel === undefined ? withContext : { ...withContext, tabLabel: openAlbum.tabLabel };
      state.modalReleases[state.modalReleaseIndex] = completed;
      renderTrackModalRelease(completed);
      rememberShownTrackModalAlbumDetails(completed);
      return;
    }
    if (!Array.isArray(details?.track_rows) || Array.isArray(album?.track_rows)) return;
    const updated = { ...openAlbum, ...(coverArrived ? coverFieldsOf(details) : {}), track_rows: details.track_rows };
    state.modalReleases[state.modalReleaseIndex] = updated;
    if (coverArrived) renderTrackModalRelease(updated);
    if (typeof applyAlbumTrackRows === 'function') applyAlbumTrackRows(getTrackModalElements().list, details.track_rows);
    rememberShownTrackModalAlbumDetails(updated);
  }).catch((error) => {
    // The album stays as the gallery showed it; opening it again retries.
    console.error('[AlbumHaven][AlbumDetails] Failed to load track credits.', error);
  });
}

// A search that matched a CD name opens Album Details on that CD, once per album and query.
let revealedTrackModalSearchDisc = '';

function revealTrackModalSearchDisc(albumKey) {
  const query = String(state.view?.query || '').trim();
  const revealKey = `${albumKey}\n${query}`;
  if (!query || revealedTrackModalSearchDisc === revealKey) return;
  const disc = getTrackModalElements().list?.querySelector('[data-disc-search-match="true"]');
  if (!disc) return;
  revealedTrackModalSearchDisc = revealKey;
  // Align once the album page has laid out, and again after its header settles from that scroll.
  scheduleBrowserAnimationFrame(() => {
    revealAlbumTrackTableDisc(disc);
    scheduleBrowserAnimationFrame(() => revealAlbumTrackTableDisc(disc));
  });
}

function getCurrentTrackModalAlbum() {
  return state.modalReleases[state.modalReleaseIndex] || null;
}

function getTrackModalButtonAlbumKey(button) {
  if (!(button instanceof HTMLElement)) return '';
  return (typeof button.getAttribute === 'function' ? button.getAttribute('data-album-key') : '')
    || button.dataset.albumKey
    || '';
}

function getTrackModalButtonAlbumVersionKey(button) {
  if (!(button instanceof HTMLElement)) return '';
  return (typeof button.getAttribute === 'function' ? button.getAttribute('data-album-version-key') : '')
    || button.dataset.albumVersionKey
    || '';
}

function parseTrackModalButtonAlbumFallback(button) {
  if (!(button instanceof HTMLElement)) return null;
  try {
    const parsedAlbum = JSON.parse(button.getAttribute('data-album') || 'null');
    return parsedAlbum && typeof parsedAlbum === 'object' ? parsedAlbum : null;
  } catch (_error) {
    return null;
  }
}

function findIndexedTrackModalLogicalRelease(album) {
  if (!album || !(state?.gallery?.albumIndex instanceof Map)) return null;
  const matches = Array.from(new Set(state.gallery.albumIndex.values())).filter(
    (candidate) => trackModalAlbumsShareLogicalRelease(candidate, album),
  );
  return matches.length === 1 ? matches[0] : null;
}

function resolveTrackModalActionAlbum(button) {
  const albumKey = String(getTrackModalButtonAlbumKey(button) || '').trim();
  const albumVersionKey = String(getTrackModalButtonAlbumVersionKey(button) || '').trim();
  const currentAlbum = getCurrentTrackModalAlbum();
  const fallbackAlbum = parseTrackModalButtonAlbumFallback(button);
  const renderedIdentityRevision = Number(fallbackAlbum?.identity_revision);
  const currentIdentityRevision = Number(state?.status?.inventory_mutation_revision || 0);
  if (
    fallbackAlbum
    && fallbackAlbum.identity_revision !== null
    && fallbackAlbum.identity_revision !== undefined
    && Number.isSafeInteger(renderedIdentityRevision)
    && renderedIdentityRevision >= 0
    && currentIdentityRevision > renderedIdentityRevision
    && !locallyEditedAlbumKeys.has(albumKey)
  ) {
    return { ...fallbackAlbum, refresh_identity: true };
  }
  if (albumVersionKey) {
    const currentAlbumVersionKey = getTrackModalAlbumVersionKey(currentAlbum);
    if (currentAlbum && !albumRequiresHydration(currentAlbum) && currentAlbumVersionKey === albumVersionKey) {
      return currentAlbum;
    }
    const cachedVersionAlbum = getCachedHydratedTrackModalAlbum(albumVersionKey);
    if (cachedVersionAlbum) return cachedVersionAlbum;
    const indexedVersionAlbum = getIndexedAlbum(albumVersionKey);
    if (indexedVersionAlbum) return indexedVersionAlbum;
  }
  if (albumKey) {
    const currentAlbumKey = String(getAlbumRequestKey(currentAlbum) || getAlbumIdentity(currentAlbum) || currentAlbum?.key || '');
    if (currentAlbum && !albumRequiresHydration(currentAlbum) && currentAlbumKey === albumKey) {
      return currentAlbum;
    }
    const cachedAlbum = getCachedHydratedTrackModalAlbum(albumKey);
    if (currentAlbum && cachedAlbum === currentAlbum) {
      return currentAlbum;
    }
    const indexedAlbum = getIndexedAlbum(albumKey);
    if (indexedAlbum) return indexedAlbum;
    if (currentAlbumKey === albumKey) {
      return currentAlbum;
    }
  }
  if (currentAlbum) return currentAlbum;
  return findIndexedTrackModalLogicalRelease(fallbackAlbum) || fallbackAlbum;
}

async function resolveHydratedTrackModalActionAlbum(button) {
  const album = resolveTrackModalActionAlbum(button);
  if (!album || !albumRequiresHydration(album)) return album;
  const albumKey = String(
    getTrackModalButtonAlbumKey(button)
    || getAlbumRequestKey(album)
    || getAlbumIdentity(album)
    || album.key
    || '',
  ).trim();
  if (!albumKey) return null;
  try {
    return await loadTrackModalAlbumDetails(albumKey, {
      albumId: album.album_id || album.id,
      canonicalRefresh: album.refresh_identity === true,
    });
  } catch (error) {
    console.error('[AlbumHaven][AlbumDetails] Failed to load full album details for action.', error);
    showToast('Unable to load album details.', 'error', 3200);
    return null;
  }
}

function resolveTrackModalDuplicateSourceAlbum(button) {
  const album = resolveTrackModalActionAlbum(button);
  if (!album || !(button instanceof HTMLElement)) return album;
  const duplicateSources = Array.isArray(album?.duplicate_sources) ? album.duplicate_sources : [];
  const sourceIndexAttribute = String(button.getAttribute('data-duplicate-source-index') || '').trim();
  const sourceIndex = sourceIndexAttribute
    ? Number(sourceIndexAttribute)
    : getTrackModalDuplicateSourceIndex(album, duplicateSources);
  if (!Number.isInteger(sourceIndex) || sourceIndex < 0 || sourceIndex >= duplicateSources.length) {
    return album;
  }
  const source = duplicateSources[sourceIndex];
  const folderPath = String(source?.folder_path || '').trim();
  return {
    ...album,
    tracks: Array.isArray(source?.tracks) ? source.tracks : [],
    open_directory_ref: [],
    open_directory_paths: folderPath ? [folderPath] : [],
  };
}

function getTrackModalLightboxSourceAlbumKey(button) {
  const album = resolveTrackModalActionAlbum(button);
  if (!album || typeof album !== 'object') return '';
  let key = '';
  if (typeof getAlbumPathSignature === 'function') {
    const signature = getAlbumPathSignature(album);
    if (signature) key = signature;
  }
  if (!key) {
    key = String(getAlbumIdentity(album) || album?.key
      || `${album?.name || ''}::${album?.album_artist || ''}`);
  }
  const selectedCoverIndex = Number(button?.getAttribute?.('data-selected-cover-index'));
  return Number.isInteger(selectedCoverIndex) && selectedCoverIndex > 0
    ? `${key}::selected-cover:${selectedCoverIndex}`
    : key;
}

let imageLightboxReturnFocus = null;
let imageLightboxHistoryOpen = false;
let imageLightboxHistoryClosing = false;

function handleImageLightboxPopState() {
  if (!imageLightboxHistoryOpen) return false;
  imageLightboxHistoryOpen = false;
  imageLightboxHistoryClosing = false;
  closeImageLightbox();
  return true;
}

function bindLightboxSwipe(overlay) {
  if (overlay.dataset.swipeBound === '1') return;
  overlay.dataset.swipeBound = '1';
  let start = null;
  overlay.addEventListener('touchstart', event => {
    start = !overlay.hidden && typeof usesMobilePageLayout === 'function'
      && usesMobilePageLayout() && state.lightbox.zoom <= 1 && event.touches.length === 1
      ? { x: event.touches[0].clientX, y: event.touches[0].clientY } : null;
  }, { passive: true });
  overlay.addEventListener('touchmove', event => {
    if (event.touches.length !== 1 || state.lightbox.zoom > 1) start = null;
  }, { passive: true });
  overlay.addEventListener('touchcancel', () => { start = null; }, { passive: true });
  overlay.addEventListener('touchend', event => {
    const origin = start;
    start = null;
    if (!origin || overlay.hidden || state.lightbox.zoom > 1 || event.touches.length) return;
    const end = event.changedTouches[0];
    const dx = end.clientX - origin.x;
    const dy = end.clientY - origin.y;
    if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
    event.preventDefault();
    stepLightbox(dx < 0 ? 1 : -1);
  }, { passive: false });
}

function getLightboxOpeningIndex(items, src, sourceKey = '') {
  const sourceIndex = items.findIndex((item) => item?.src === src);
  if (sourceIndex >= 0) return sourceIndex;
  return sourceKey ? items.findIndex((item) => item?.key === sourceKey) : -1;
}

function openImageLightbox(src, alt, options = {}) {
  const els = getLightboxElements();
  if (!els.overlay || !els.image || !src) return;
  if (els.overlay.hidden) imageLightboxReturnFocus = document.activeElement;
  if (els.overlay.hidden && typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()
      && typeof window !== 'undefined' && window.history?.pushState) {
    window.history.pushState({ ...window.history.state, imageLightbox: true }, '');
    imageLightboxHistoryOpen = true;
    imageLightboxHistoryClosing = false;
  }
  bindLightboxSwipe(els.overlay);
  bindOverlayPointerOrigin(els.overlay);
  state.lightbox.sourceAlbumKey = String(options.sourceAlbumKey || '');
  state.lightbox.items = Array.isArray(options.items) ? options.items.filter(Boolean) : [];
  // The decoded picture the art was clicked on, shown until its full size has decoded.
  state.lightbox.openingPreview = { src, preview: String(options.shownPreviewSrc || '') };
  state.lightbox.currentIndex = -1;
  const itemIndex = getLightboxOpeningIndex(
    state.lightbox.items,
    src,
    state.lightbox.sourceAlbumKey,
  );
  if (itemIndex >= 0) {
    showLightboxItem(itemIndex);
  } else {
    const standaloneItem = {
      src,
      previewSrc: String(options.previewSrc || ''),
      remoteSrc: String(options.remoteSrc || ''),
      alt: alt || 'Full-size album cover',
    };
    if (typeof showStandaloneLightboxItem === 'function') {
      showStandaloneLightboxItem(standaloneItem);
    } else {
      els.image.src = src;
      els.image.alt = standaloneItem.alt;
    }
    state.lightbox.panX = 0;
    state.lightbox.panY = 0;
    state.lightbox.dragging = false;
    setLightboxZoom(1);
    updateLightboxNavState();
  }
  els.overlay.hidden = false;
  els.overlay.setAttribute?.('role', 'dialog');
  els.overlay.setAttribute?.('aria-modal', 'true');
  els.overlay.setAttribute?.('aria-label', 'Full-size album cover');
  document.body.classList.add('modal-open');
  // The viewer itself takes the focus: no button of it looks chosen (owner 2026-12-29).
  els.overlay.focus?.({ preventScroll: true });
}

function closeImageLightbox() {
  if (imageLightboxHistoryOpen) {
    if (!imageLightboxHistoryClosing) {
      imageLightboxHistoryClosing = true;
      window.history.back();
    }
    return;
  }
  const els = getLightboxElements();
  if (!els.overlay || !els.image) return;
  els.overlay.hidden = true;
  stopLightboxDrag();
  state.lightbox.panX = 0;
  state.lightbox.panY = 0;
  state.lightbox.items = [];
  state.lightbox.currentIndex = -1;
  state.lightbox.sourceAlbumKey = '';
  state.lightbox.activeSources = [];
  state.lightbox.activeSourceIndex = -1;
  state.lightbox.activeFullSource = '';
  state.lightbox.activeAlt = '';
  state.lightbox.fullSizeRetryAttempted = false;
  state.lightbox.loadToken = Number(state.lightbox.loadToken || 0) + 1;
  cancelActiveLightboxPreloader();
  endFullSizeArtViewerPreload();
  setLightboxZoom(1);
  els.image.onload = null;
  els.image.onerror = null;
  if (els.loading) els.loading.hidden = true;
  if (els.waiting) els.waiting.hidden = true;
  if (els.error) els.error.hidden = true;
  if (els.retry) els.retry.hidden = true;
  els.image.hidden = true;
  if (els.image.classList?.remove) els.image.classList.remove('is-unavailable');
  els.image.removeAttribute('src');
  els.image.alt = '';
  if (typeof els.image.setAttribute === 'function') els.image.setAttribute('aria-hidden', 'true');
  updateLightboxNavState();
  const trackModalOpen = !document.getElementById('track-modal')?.hidden;
  const utilityModalOpen = !document.getElementById('utility-modal')?.hidden;
  if (!trackModalOpen && !utilityModalOpen) {
    document.body.classList.remove('modal-open');
  }
  const returnFocus = imageLightboxReturnFocus;
  imageLightboxReturnFocus = null;
  let focusTarget = returnFocus?.isConnected ? returnFocus : null;
  if (!focusTarget && returnFocus?.getAttribute) {
    const triggerAttribute = ['data-open-lightbox', 'data-cover-lookup-open-lightbox']
      .find((attribute) => returnFocus.getAttribute(attribute) === '1');
    if (triggerAttribute) {
      const coverSrc = returnFocus.getAttribute('data-cover-src') || '';
      const coverAlt = returnFocus.getAttribute('data-cover-alt') || '';
      const replacements = Array.from(document.querySelectorAll(`[${triggerAttribute}="1"]`))
        .filter((candidate) => {
          const visibility = getComputedStyle(candidate).visibility;
          return candidate.disabled !== true
            && !candidate.closest('[hidden], [inert]')
            && candidate.getClientRects().length > 0
            && visibility !== 'hidden'
            && visibility !== 'collapse'
            && (candidate.getAttribute('data-cover-src') || '') === coverSrc
            && (candidate.getAttribute('data-cover-alt') || '') === coverAlt;
        });
      if (replacements.length === 1) [focusTarget] = replacements;
    }
  }
  focusTarget?.focus?.();
}

function closeTrackModal() {
  // Leaving Album Details stops preloading its full-size art.
  cancelFullSizeArtPreload();
  // An empty second artbox, or a Re-scan's message, never outlives Album Details.
  if (typeof clearPendingAlbumAdditionalArtbox === 'function') clearPendingAlbumAdditionalArtbox();
  if (typeof clearMissingAlbumRescanResult === 'function') clearMissingAlbumRescanResult();
  revealedTrackModalSearchDisc = '';
  if (typeof dismissMobilePage === 'function' && dismissMobilePage('album')) return;
  if (typeof setAlbumCardSurface === 'function') setAlbumCardSurface('album-details');
  const els = getTrackModalElements();
  if (typeof disposeAlbumTrackCreditMotion === 'function') disposeAlbumTrackCreditMotion(els.list);
  if (!els.overlay) return;
  const cleanupGeneration = ++trackModalCleanupGeneration;
  const coverLoadSuspensionTokens = takeAllGalleryCoverLoadSuspensionTokens();
  els.overlay.hidden = true;
  els.overlay.classList.remove('is-above-settings');
  invalidatePendingTrackModalLoad();
  trackModalOpenedOutOfContactAlbumKey = '';
  state.modalReleases = [];
  state.modalReleaseIndex = 0;
  // A copy chosen in Album Details lasts while it is open; the next open follows its card.
  state.modalDuplicateSourceIndices = {};
  hideVersionContextMenu();
  const lightboxOpen = !document.getElementById('image-lightbox')?.hidden;
  const utilityModalOpen = !document.getElementById('utility-modal')?.hidden;
  if (!lightboxOpen && !utilityModalOpen) {
    document.body.classList.remove('modal-open');
  }
  scheduleTrackModalCleanupAfterPaint(cleanupGeneration, coverLoadSuspensionTokens);
}

function openTrackModalForButton(button) {
  if (!(button instanceof HTMLElement)) return false;
  const albumKey = (typeof button.getAttribute === 'function' ? button.getAttribute('data-album-key') : '')
    || button.dataset.albumKey
    || '';
  if (!albumKey) return false;
  openTrackModal(resolveTrackModalActionAlbum(button), {
    originCardKey: button.closest('.album-card')?.getAttribute('data-gallery-card-key') || '',
  });
  return true;
}

function attachTrackButtons() {
  document.querySelectorAll('[data-open-tracklist="1"]').forEach((button) => {
    if (button.dataset.bound === '1') return;
    button.dataset.bound = '1';
    button.addEventListener('click', () => {
      openTrackModalForButton(button);
    });
  });
}

// Escape belongs to the visible foreground overlay, even when focus is behind it.
function getTopmostOpenModal() {
  const overlays = '.track-modal, .utility-modal, .confirm-modal, .tag-editor-modal, .cover-lookup-modal, .non-album-modal, .image-lightbox, .repair-progress-overlay';
  const candidates = [...new Set(Array.from(document.querySelectorAll(
    `${overlays}, [aria-modal="true"], #app-form-modal`,
  )).map(node => node.closest(overlays) || node))];
  const stack = node => {
    const contexts = [];
    for (let current = node; current; current = current.parentElement) {
      const style = getComputedStyle(current);
      if (style.zIndex !== 'auto' && style.zIndex !== ''
          || ['fixed', 'sticky'].includes(style.position)
          || Number(style.opacity) < 1
          || style.transform && style.transform !== 'none'
          || style.filter && style.filter !== 'none'
          || style.isolation === 'isolate'
          || /paint|layout|strict|content/.test(style.contain || '')) {
        contexts.unshift({ node: current, z: Number(style.zIndex) || 0 });
      }
    }
    return contexts;
  };
  const visible = candidates.filter(node => {
    if (node.classList?.contains?.('is-mobile-page')) return false;
    if (node.closest('[hidden], [inert]') || !node.getClientRects().length) return false;
    const style = getComputedStyle(node);
    return style.visibility !== 'hidden' && style.visibility !== 'collapse';
  }).map(node => ({ node, stack: stack(node) }));
  visible.sort((a, b) => {
    let index = 0;
    while (a.stack[index] && b.stack[index] && a.stack[index].node === b.stack[index].node) index += 1;
    const left = a.stack[index];
    const right = b.stack[index];
    const order = (left?.z || 0) - (right?.z || 0);
    if (order) return order;
    return (left?.node || a.node).compareDocumentPosition(right?.node || b.node) & 4 ? -1 : 1;
  });
  return visible.at(-1)?.node || null;
}

function handleModalEscapeKeydown(event) {
  if (event.key !== 'Escape') return;
  const modal = getTopmostOpenModal();
  if (!modal) return;
  // Capture and stop immediately: closing one dialog must not expose another
  // to this same keypress, including handlers attached directly to its controls.
  event.stopImmediatePropagation?.();
  if (event.defaultPrevented) return;
  event.preventDefault?.();
  if (event.repeat || event.isComposing) return;
  // A dropdown lies over the dialog it was opened in, and closes first.
  if (typeof closeUtilityChoiceDropdown === 'function' && closeUtilityChoiceDropdown()) return;
  if (modal.id === 'tag-editor-modal') {
    if (state.tagEditor.reorder) {
      clearTagEditorReorderCue();
    } else if (getSelectedTagEditorPaths(state.tagEditor.tracks || []).length > 1) {
      setTagEditorSelectedPaths([]);
      state.tagEditor.anchorPath = '';
      renderTagEditor({ preserveTrackList: true });
    } else {
      closeTagEditor();
    }
    return;
  }
  if (modal.id === 'utility-modal') {
    if (state.utility.activeTab === 'problematic-files' && state.utility.problemDropdownOpen) {
      const els = getUtilityModalElements();
      state.utility.problemDropdownOpen = false;
      els.problemFilterMenu.hidden = true;
      els.problemFilterButton.setAttribute('aria-expanded', 'false');
      if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(els.problemFilterMenu);
      els.problemFilterButton.focus();
      return;
    }
    if (state.utility.activeTab === 'edits-queue' && typeof closeEditsQueueFilter === 'function' && closeEditsQueueFilter({ focus: true })) return;
    if (typeof cancelActiveSavedLoopCreation === 'function' && cancelActiveSavedLoopCreation()) return;
    const editor = typeof getBackgroundAppearanceEditor === 'function' ? getBackgroundAppearanceEditor() : null;
    if (editor?.allowLeave(() => true) === false) return;
    closeUtilityModal(true);
    return;
  }
  dismissForegroundModal(modal);
}

function dismissForegroundModal(modal) {
  // A form that holds work already done closes by its own buttons only.
  if (modal.dataset?.closesByButtonOnly) return;
  if (modal.id === 'tag-editor-modal') { closeTagEditorFromBackdrop(); return; }
  if (modal.id === 'utility-modal') { closeUtilityModal(); return; }
  const close = {
    'track-modal': () => closeTrackModal(),
    'image-lightbox': () => closeImageLightbox(),
    'repair-confirm-modal': () => closeRepairConfirmModal(),
    'tag-edit-confirm-modal': () => closeTagEditConfirmModal(),
    'cover-lookup-modal': () => closeCoverLookupModal(),
    'cover-lookup-delete-confirm-modal': () => closeCoverLookupDeleteConfirm(),
    'non-album-modal': () => closeNonAlbumModal(),
  }[modal.id];
  if (close) close();
  else {
    // Promise-backed dialogs must settle through their own cancel actions.
    modal.querySelector('#app-confirm-cancel, #app-form-cancel, #loop-name-cancel, #loop-delete-confirm-cancel')?.click();
  }
}

function attachModalEvents() {
  const els = getTrackModalElements();
  if (!els.overlay || els.overlay.dataset.bound === '1') return;
  els.overlay.dataset.bound = '1';
  bindOverlayPointerOrigin(els.overlay);
  // The table outlives its rows, and only a playlist's rows have the handles.
  const songs = document.getElementById('non-album-modal-table');
  if (songs) globalThis.letSongsMove?.(songs);
  els.overlay.addEventListener('click', (event) => {
    if (els.overlay.hidden) return;
    if (overlayClickStartedOnOverlay(els.overlay, event) || event.target.closest('[data-close-track-modal="1"]')) {
      closeTrackModal();
    }
  });
  document.addEventListener('keydown', handleModalEscapeKeydown, true);
  document.addEventListener('keydown', (event) => {
    const lightboxEls = getLightboxElements();
    if (!lightboxEls.overlay || lightboxEls.overlay.hidden) return;
    if (event.key === 'Tab' && !event.ctrlKey && !event.altKey && !event.metaKey) {
      const controls = Array.from(lightboxEls.overlay.querySelectorAll?.('button, [href], input, select, textarea, [tabindex]') || [])
        .filter(control => !control.hidden && !control.disabled && control.tabIndex >= 0
          && !control.closest?.('[hidden], [inert]') && control.getClientRects().length > 0);
      const first = controls[0];
      const last = controls[controls.length - 1];
      if (!first) return;
      const outside = document.activeElement === lightboxEls.overlay || !lightboxEls.overlay.contains(document.activeElement);
      if (outside || (event.shiftKey ? document.activeElement === first : document.activeElement === last)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
      return;
    }
    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      stepLightbox(-1);
      return;
    }
    if (event.key === 'ArrowRight') {
      event.preventDefault();
      stepLightbox(1);
    }
  });
}
