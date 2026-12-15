// Owner 2026-12-11: "When I open the same album's album details in a row ... album details should not be loaded
// every time". The albums opened last keep the details the server sent in this page's memory. Opening one again
// shows it at once, even after a library change dropped the loaded details, then asks the server once whether it
// is still current (its ETag: a bodiless 304 when it is) and updates the open page in place when it changed.
// Kept for this page only and never stored: the server's indexed projection stays the authority.
const OPENED_ALBUM_DETAILS_LIMIT = 20;
// Least recently opened first, by album id (by key for an album without one) -> { albumKeys, album, etag }.
const openedAlbumDetails = new Map();
// The check in flight per kept copy, so opening it again while one runs asks nothing more.
const openedAlbumDetailsChecks = new Map();
// The library revision each running check was asked under.
const openedAlbumDetailsCheckRevisions = new WeakMap();
// The ETag of each /album-details answer, by the album object fetchTrackModalAlbumDetails returned.
const albumDetailsAnswerEtags = new WeakMap();

function noteAlbumDetailsAnswerEtag(album, etag) {
  if (album && typeof album === 'object' && etag) albumDetailsAnswerEtags.set(album, String(etag));
}

function albumDetailsAnswerEtag(album) {
  return album && typeof album === 'object' ? albumDetailsAnswerEtags.get(album) || '' : '';
}

function openedAlbumDetailsId(album) {
  const albumId = Number(album?.album_id || album?.id || 0);
  return Number.isInteger(albumId) && albumId > 0 ? albumId : 0;
}

// Every key the album is known by: the server's answer names it by its reference, its gallery card by its key.
function openedAlbumDetailsKeys(album) {
  return [...new Set([getAlbumRequestKey(album), album?.album_ref, album?.key]
    .map((key) => String(key || '').trim()).filter(Boolean))];
}

function openedAlbumDetailsEntryKey(albumId, albumKey) {
  const id = openedAlbumDetailsId({ album_id: albumId });
  return id ? `id:${id}` : `key:${String(albumKey || '').trim()}`;
}

// The details Album Details shows, as the server answered them with [etag]. Shown again, a kept copy (whose answer
// the page no longer holds as loaded) keeps its own ETag. A copy without one is never kept.
function rememberOpenedAlbumDetails(album, etag = '') {
  const albumKeys = openedAlbumDetailsKeys(album);
  if (!albumKeys.length || album?.fromDeviceCopy) return;
  const entryKey = openedAlbumDetailsEntryKey(openedAlbumDetailsId(album), albumKeys[0]);
  const kept = openedAlbumDetails.get(entryKey);
  const validator = String(etag || albumDetailsAnswerEtag(album) || (kept?.album === album ? kept.etag : '') || '');
  if (!validator) return;
  openedAlbumDetails.delete(entryKey);
  openedAlbumDetails.set(entryKey, { albumKeys, album, etag: validator });
  while (openedAlbumDetails.size > OPENED_ALBUM_DETAILS_LIMIT) {
    openedAlbumDetails.delete(openedAlbumDetails.keys().next().value);
  }
}

// The kept copy of [albumKey] with exactly [albumId] (a shared key alone can name several releases).
// Found, it becomes the most recently opened unless [peek].
function findOpenedAlbumDetails(albumKey, albumId = 0, { peek = false } = {}) {
  const key = String(albumKey || '').trim();
  if (!key) return null;
  const entryKey = openedAlbumDetailsEntryKey(albumId, key);
  const entry = openedAlbumDetails.get(entryKey);
  if (!entry?.albumKeys.includes(key)) return null;
  if (!peek) {
    openedAlbumDetails.delete(entryKey);
    openedAlbumDetails.set(entryKey, entry);
  }
  return entry.album;
}

// A save of the album's tags or covers drops its copy at once ([albumKeys]: any key the album is known by), so an
// old copy never shows over the user's own change.
function forgetOpenedAlbumDetails(albumKeys) {
  const keys = new Set(Array.from(albumKeys || [], (key) => String(key || '').trim()).filter(Boolean));
  if (!keys.size) return;
  openedAlbumDetails.forEach((entry, entryKey) => {
    if (entry.albumKeys.some((key) => keys.has(key))) openedAlbumDetails.delete(entryKey);
  });
}

// The page loaded new details for an album known by [albumKeys]: a server answer ([etag]) replaces its kept copy;
// anything else (an edit shown before it is saved) drops it.
function updateOpenedAlbumDetails(albumKeys, album, etag = '') {
  if (!etag) {
    forgetOpenedAlbumDetails(albumKeys);
    return;
  }
  const answerKeys = openedAlbumDetailsKeys(album);
  const entryKey = openedAlbumDetailsEntryKey(openedAlbumDetailsId(album), answerKeys[0]);
  if (openedAlbumDetails.has(entryKey)) openedAlbumDetails.set(entryKey, { albumKeys: answerKeys, album, etag: String(etag) });
}

function openedAlbumDetailsShown(albumKey) {
  const overlay = typeof getTrackModalElements === 'function' ? getTrackModalElements().overlay : null;
  const shown = state.modalReleases?.[state.modalReleaseIndex];
  return Boolean(overlay && !overlay.hidden && shown && openedAlbumDetailsKeys(shown).includes(albumKey));
}

// Asks the server once whether the kept [copy] of [albumKey], just shown, is still current. Unchanged, it is loaded
// details again; changed, the open page takes the new details in place; gone or split, the open album follows the
// server's answer like any library change (refreshOpenTrackModalAfterInventoryMutation). Unreachable, or answered
// from the device copy (older than this one), the copy stays as shown.
function checkOpenedAlbumDetails(albumKey, copy) {
  const albumId = openedAlbumDetailsId(copy);
  const entryKey = openedAlbumDetailsEntryKey(albumId, albumKey);
  const revision = knownInventoryMutationRevision();
  const running = openedAlbumDetailsChecks.get(entryKey);
  // A check asked before a newer library change answers for an older library: the copy asks again once it ends.
  if (running) {
    if (openedAlbumDetailsCheckRevisions.get(running) >= revision) return running;
    return running.then(() => {
      const kept = findOpenedAlbumDetails(albumKey, albumId, { peek: true });
      return kept ? checkOpenedAlbumDetails(albumKey, kept) : undefined;
    });
  }
  const etag = openedAlbumDetails.get(entryKey)?.etag || '';
  const check = fetchTrackModalAlbumDetails(albumKey, { albumId, etag })
    .then((answer) => {
      if (!answer || answer.fromDeviceCopy) return;
      const current = answer.notModified ? copy : answer;
      const currentEtag = answer.notModified ? etag : albumDetailsAnswerEtag(answer);
      // A library change while it was asked may have changed the album again: it stays a copy, checked next time.
      if (revision === knownInventoryMutationRevision()) {
        cacheHydratedTrackModalAlbum(albumKey, current, { etag: currentEtag });
      }
      rememberOpenedAlbumDetails(current, currentEtag);
      if (answer.notModified || !openedAlbumDetailsShown(albumKey)) return;
      refreshOpenTrackModalVersionState(albumKey, current);
    }, (error) => {
      if (error?.status !== 404) return;
      forgetOpenedAlbumDetails([albumKey]);
      if (openedAlbumDetailsShown(albumKey)) return refreshOpenTrackModalAfterInventoryMutation();
    })
    .catch((error) => {
      console.error('[AlbumHaven][AlbumDetails] Failed to check the details shown from memory.', error);
    })
    .finally(() => {
      openedAlbumDetailsChecks.delete(entryKey);
    });
  openedAlbumDetailsChecks.set(entryKey, check);
  openedAlbumDetailsCheckRevisions.set(check, revision);
  return check;
}

// A library change applied while Album Details shows [albumKey] from a kept copy asks only whether that copy is
// still current, never for the whole album again. Null: no copy is kept, so the album is loaded.
function checkShownOpenedAlbumDetails(albumKey, albumId) {
  const copy = findOpenedAlbumDetails(albumKey, albumId, { peek: true });
  return copy ? checkOpenedAlbumDetails(albumKey, copy) : null;
}

// An action that edits what Album Details shows starts from current details: it waits for a running check.
function afterOpenedAlbumDetailsChecked(run) {
  const checks = Array.from(openedAlbumDetailsChecks.values());
  if (!checks.length) return run();
  return Promise.allSettled(checks).then(run);
}
