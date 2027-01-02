// Owner (2026-11-17): an Edit Tags save the page got no answer for (lost connection, overloaded server) is
// never rolled back or dropped. The edit stays as shown and the save waits here until the server confirms
// it: each save carries the page's id, which the server records once and refuses twice, so asking about it
// and sending it again are both safe. The Edit Queue (MusicBrainz Delivery 2) lists these entries through
// window.AlbumHavenPendingTagEdits; nothing else reads the storage key directly.
const PENDING_TAG_EDITS_STORAGE_KEY = 'albumHaven.pendingTagEdits';
const PENDING_TAG_EDITS_EVENT = 'albumhaven:pending-tag-edits-changed';
const PENDING_TAG_EDIT_SAVED = new Set(['completed', 'reconciled_external']);
const PENDING_TAG_EDIT_FAILED = new Set(['rolled_back', 'recovery_failed']);
const PENDING_TAG_EDIT_FIRST_DELAY_MS = 2000;
const PENDING_TAG_EDIT_MAX_DELAY_MS = 60000;
// 6.5 (11-23): a save with no final answer after a day is dropped and logged, never checked forever.
const PENDING_TAG_EDIT_MAX_AGE_MS = 24 * 60 * 60 * 1000;
// Owner (2026-11-23): a "finishing" save (files written and verified, the library still catching up) stays
// here so a reload or another tab still shows its values; it is never resent, only checked.
const PENDING_TAG_EDIT_SHOWN_STATES = new Set(['finishing', 'waiting', 'resending']);
// 6.5 (11-22): a retry pass asks about its waiting saves in requests of at most this many ids (the route's cap).
const PENDING_TAG_EDIT_STATUS_BATCH = 500;
// Owner (2026-12-04): the device keeps at most this many saves (every account's and library's). When full, a
// new one is refused and says so; a kept save is never dropped to make room.
const PENDING_TAG_EDIT_MAX_STORED = 500;
const PENDING_TAG_EDIT_FULL_MESSAGE = 'Too many unsaved tag edits. Retry or discard some in the Edit Queue, then save again.';
// Owner (2026-12-04): only the newest saves keep their copy of the album (shown over the gallery); every
// save keeps its edit, which album details and the Edit Queue use.
const PENDING_TAG_EDIT_ALBUM_COPIES = 50;

// T3: the account and library this page belongs to (an opaque key the page carries); entries of another
// scope stay in storage for their own pages and are neither shown nor checked here.
function currentPendingTagEditScope() {
  if (typeof document === 'undefined' || typeof document.querySelector !== 'function') return '';
  return String(document.querySelector('meta[name="album-haven-edit-scope"]')?.content || '');
}

const pendingTagEdits = (() => {
  const scope = currentPendingTagEditScope();
  // Ids this tab settled, discarded or expired: never written back from another tab's older copy.
  const removedIds = new Set();
  let entries = readEntries();
  let timer = 0;
  let delayMs = PENDING_TAG_EDIT_FIRST_DELAY_MS;
  let running = false;
  let answeredSinceLoad = false;
  const listeners = new Set();

  function readStoredEntries() {
    try {
      const stored = JSON.parse(getLocalStorageItem(PENDING_TAG_EDITS_STORAGE_KEY, '[]') || '[]');
      return Array.isArray(stored) ? stored.filter((entry) => entry && entry.id && entry.payload) : [];
    } catch (_error) {
      return [];
    }
  }

  // A save belongs to the one account and library that made it; an entry without a scope (an older
  // build's) is never shown or sent by a signed-in page.
  function inScope(entry) {
    return String(entry.scope || '') === scope;
  }

  function expired(entry) {
    const created = Number(entry.created_at || 0);
    return entry.state !== 'failed' && created > 0 && Date.now() - created > PENDING_TAG_EDIT_MAX_AGE_MS;
  }

  // A failed save whose record the server keeps open may still be finished there (its drive or its songs come
  // back). It is asked about once per page load, and during its first day like a waiting save; never sent again.
  function isAskedAbout(entry) {
    if (entry.state !== 'failed') return true;
    return entry.may_finish === true
      && (!answeredSinceLoad || Date.now() - Number(entry.created_at || 0) <= PENDING_TAG_EDIT_MAX_AGE_MS);
  }

  function readEntries() {
    return readStoredEntries().filter((entry) => {
      if (!inScope(entry) || removedIds.has(entry.id)) return false;
      if (!expired(entry)) return true;
      removedIds.add(entry.id);
      console.warn(`[AlbumHaven][PendingTagEdits] Dropped a pending save with no answer for 24 hours (${entry.id}).`);
      return false;
    });
  }

  function snapshot() {
    return entries.map((entry) => ({ ...entry, payload: undefined }));
  }

  function notifyListeners(current) {
    listeners.forEach((listener) => {
      try { listener(current); } catch (error) { console.error('[AlbumHaven][PendingTagEdits] Listener failed.', error); }
    });
  }

  // Past the newest PENDING_TAG_EDIT_ALBUM_COPIES saves, a save keeps its edit but not its album copy.
  function dropOldAlbumCopies(all) {
    const newest = new Set([...all].sort((left, right) => Number(right.created_at || 0) - Number(left.created_at || 0))
      .slice(0, PENDING_TAG_EDIT_ALBUM_COPIES));
    all.forEach((entry) => { if (!newest.has(entry) && 'display_album' in entry) delete entry.display_album; });
  }

  function publish() {
    // T4: merge per entry, so another tab's saves (and other scopes' saves) survive this tab's write.
    const ownIds = new Set(entries.map((entry) => entry.id));
    const others = readStoredEntries().filter((entry) => !ownIds.has(entry.id) && !removedIds.has(entry.id));
    dropOldAlbumCopies([...others, ...entries]);
    const stored = JSON.stringify([...others, ...entries]);
    // An unchanged write would still wake every other tab (a storage event, a render, a restarted timer).
    if (stored === getLocalStorageItem(PENDING_TAG_EDITS_STORAGE_KEY, '[]')) return;
    setLocalStorageItem(PENDING_TAG_EDITS_STORAGE_KEY, stored);
    const current = snapshot();
    notifyListeners(current);
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
      window.dispatchEvent(new CustomEvent(PENDING_TAG_EDITS_EVENT, { detail: { entries: current } }));
    }
  }

  function schedule(ms) {
    if (typeof clearTimeout === 'function') clearTimeout(timer);
    if (!entries.some(isAskedAbout) || typeof setTimeout !== 'function') return;
    timer = setTimeout(() => { void run(); }, ms);
  }

  async function readJson(response) {
    return response.json().catch(() => ({}));
  }

  // The server's answer for each waiting save, by id, one request per chunk; throws when it cannot be reached.
  async function readStatuses(ids) {
    const statuses = {};
    for (let start = 0; start < ids.length; start += PENDING_TAG_EDIT_STATUS_BATCH) {
      const status = await fetch('/utilities/edit-tags/requests/status', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ ids: ids.slice(start, start + PENDING_TAG_EDIT_STATUS_BATCH) }),
      });
      const answer = await readJson(status);
      if (!status.ok || answer.ok !== true) throw new Error(answer.error || `Save status answered ${status.status}`);
      Object.assign(statuses, answer.requests);
    }
    return statuses;
  }

  // 'saved', 'failed' or 'waiting' from the server's answer for this save; throws when a resend cannot reach it.
  async function settle(entry, known) {
    if (!known) throw new Error('The server did not accept this save id.');
    if (known.found && PENDING_TAG_EDIT_SAVED.has(known.status)) return 'saved';
    if (known.found && PENDING_TAG_EDIT_FAILED.has(known.status)) return 'failed';
    // A finishing save is already held by the server: it is only ever checked, never sent again.
    if (known.found || entry.state === 'finishing') return 'waiting';
    // The server never received it: send it again under the same id.
    Object.assign(entry, { state: 'resending', attempts: Number(entry.attempts || 0) + 1, last_attempt_at: Date.now() });
    publish();
    // A listener may have discarded it just now: a discarded save is never sent.
    if (removedIds.has(entry.id)) return 'waiting';
    const resent = await fetch('/utilities/edit-tags', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      // The server refuses it when its files changed after the page made it: a late resend never
      // overwrites a newer save.
      body: JSON.stringify({ ...entry.payload, resend: true, client_saved_at: Number(entry.created_at) || 0 }),
    });
    const result = await readJson(resent);
    if (result.code === 'duplicate_request') return 'waiting';
    if (typeof result.ok !== 'boolean') throw new Error(`Save answered ${resent.status}`);
    if (!resent.ok || !result.ok) {
      // A resend has no page to ask which rating to keep: nothing was written, and saving again asks.
      entry.last_error = result.error === 'rating_choice_required'
        ? 'These albums have different ratings, so nothing was saved. Edit the tags again to choose the rating to keep.'
        : String(result.error || 'The server refused this save.');
      return 'failed';
    }
    // A save without a file write keeps no journal entry, so its accepted answer is final.
    const taskStatus = String(result.save_task_status || '').trim().toLowerCase();
    return !result.save_task_id || taskStatus === 'completed' ? 'saved' : 'waiting';
  }

  // A save with no answer this pass keeps waiting; a finishing one stays finishing, so it is never resent.
  function keepWaiting(entry, error) {
    if (entry.state === 'failed') return;
    if (entry.state !== 'finishing') entry.state = 'waiting';
    entry.last_error = String(error?.message || error || '');
  }

  async function run() {
    if (running) return;
    running = true;
    let reachedServer = false;
    let settledAny = false;
    let resentAny = false;
    // Entries are looked up by id after every wait: a save discarded meanwhile is skipped, and another tab's
    // write may have replaced the entry objects.
    const current = (id) => (removedIds.has(id) ? null : entries.find((item) => item.id === id) || null);
    try {
      const waitingIds = entries.filter(isAskedAbout).map((item) => item.id);
      let statuses;
      try {
        statuses = await readStatuses(waitingIds);
        reachedServer = true;
        answeredSinceLoad = true;
      } catch (error) {
        waitingIds.map(current).filter(Boolean).forEach((entry) => keepWaiting(entry, error));
        return;
      }
      for (const id of waitingIds) {
        let entry = current(id);
        if (!entry) continue;
        if (entry.state === 'failed') {
          const known = statuses[id];
          if (known?.found && PENDING_TAG_EDIT_SAVED.has(known.status)) {
            entries = entries.filter((item) => item.id !== id);
            removedIds.add(id);
            settledAny = true;
          } else if (known && known.status !== 'recovery_failed') {
            entry.may_finish = false;
          }
          continue;
        }
        let outcome;
        try {
          outcome = await settle(entry, statuses[id]);
        } catch (error) {
          entry = current(id);
          if (entry) keepWaiting(entry, error);
          continue;
        }
        entry = current(id);
        if (!entry) continue;
        if (outcome === 'saved') {
          entries = entries.filter((item) => item.id !== id);
          removedIds.add(id);
          settledAny = true;
        } else if (outcome === 'failed') {
          entry.state = 'failed';
          entry.may_finish = statuses[id]?.status === 'recovery_failed';
          entry.last_error = entry.last_error || 'The server could not save this edit.';
          settledAny = true;
          if (typeof showToast === 'function') {
            showToast(`Tag edit for “${entry.album?.name || 'an album'}” was not saved. It is in the Edit Queue.`, 'error', 5200);
          }
        } else if (entry.state !== 'finishing') {
          resentAny ||= entry.state === 'resending';
          entry.state = 'waiting';
        }
      }
    } finally {
      running = false;
      // T6: saves the server holds but has not finished are checked less and less often, up to a minute;
      // only a pass that settled or sent a save checks again soon.
      delayMs = reachedServer && (settledAny || resentAny)
        ? PENDING_TAG_EDIT_FIRST_DELAY_MS
        : Math.min(delayMs * 2, PENDING_TAG_EDIT_MAX_DELAY_MS);
      publish();
      // What the library holds now replaces the kept edit once the server has decided, in place: the shown
      // gallery stays on screen at its position while the refresh loads (FTC-TAGS-043).
      if (settledAny && typeof refreshCurrentViewAfterBackgroundCompletion === 'function') {
        void refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true });
      }
      schedule(delayMs);
    }
  }

  // The Save's own optimistic path lays each shown save's values over the loaded view (every display site).
  // Each update commits the patched view as already laid, so the commit never calls back in here.
  function overlayCurrentView() {
    let laid = 0;
    for (const entry of entries) {
      const updates = entry.payload?.updates;
      if (!PENDING_TAG_EDIT_SHOWN_STATES.has(entry.state) || !entry.display_album || !updates) continue;
      if (typeof buildOptimisticUpdatedAlbumsFromEdits !== 'function' || typeof applyUpdatedAlbumsToCurrentView !== 'function') break;
      applyUpdatedAlbumsToCurrentView(buildOptimisticUpdatedAlbumsFromEdits(entry.display_album, updates), {
        skipRender: true, originalAlbum: entry.display_album, preserveScroll: true, tagEdits: updates,
      });
      if (typeof applyTagEditsToNonAlbumView === 'function') applyTagEditsToNonAlbumView(entry.display_album, updates);
      laid += 1;
    }
    return laid;
  }

  function overlayAlbumDetails(albumPayload) {
    if (!albumPayload || !Array.isArray(albumPayload.tracks)) return albumPayload;
    const values = {};
    for (const entry of entries) {
      if (!PENDING_TAG_EDIT_SHOWN_STATES.has(entry.state)) continue;
      Object.entries(entry.payload?.updates || {}).forEach(([path, fields]) => {
        values[path] = { ...(values[path] || {}), ...fields };
      });
    }
    if (!Object.keys(values).length) return albumPayload;
    return {
      ...albumPayload,
      tracks: albumPayload.tracks.map((track) => (values[track?.path] ? { ...track, ...values[track.path] } : track)),
    };
  }

  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    // Another tab wrote: show its saves here too (the storage event never fires in the writing tab). Only a
    // change to this page's saves is shown, in place, and only then is the next check moved.
    window.addEventListener('storage', (event) => {
      if (event?.key !== PENDING_TAG_EDITS_STORAGE_KEY) return;
      const before = JSON.stringify(snapshot());
      entries = readEntries();
      const current = snapshot();
      if (JSON.stringify(current) === before) return;
      notifyListeners(current);
      if (overlayCurrentView() && typeof renderView === 'function') renderView({ preserveScroll: true });
      schedule(delayMs);
    });
  }

  // True when the save is kept; false when it is not, and when the device is full it says so.
  function track({ id, payload, album = {} }, fields) {
    if (!id || !payload) return false;
    if (entries.some((entry) => entry.id === id)) return true;
    const others = readStoredEntries().filter((entry) => !removedIds.has(entry.id));
    const stored = new Set([...others, ...entries].map((entry) => entry.id));
    if (stored.size >= PENDING_TAG_EDIT_MAX_STORED) {
      console.warn(`[AlbumHaven][PendingTagEdits] Refused a save: this device already keeps ${stored.size}.`);
      if (typeof showRepairAlert === 'function') {
        showRepairAlert(PENDING_TAG_EDIT_FULL_MESSAGE, 'error', null, { title: 'Too many unsaved edits' });
      }
      return false;
    }
    entries.push({
      id,
      payload,
      album: {
        key: String(album.key || ''), name: String(album.name || ''),
        album_artist: String(album.album_artist || ''), year: album.year ?? null,
      },
      scope,
      created_at: Date.now(),
      attempts: 0,
      last_attempt_at: null,
      last_error: '',
      ...fields,
    });
    delayMs = PENDING_TAG_EDIT_FIRST_DELAY_MS;
    publish();
    schedule(delayMs);
    return true;
  }

  return {
    list: snapshot,
    overlayCurrentView,
    overlayAlbumDetails,
    addFinishing(save) {
      const album = save.album || {};
      return track(save, {
        display_album: JSON.parse(JSON.stringify(album)),
        track_count: Array.isArray(album.tracks) ? album.tracks.length : 0,
        state: 'finishing',
      });
    },
    add(save) {
      return track(save, { track_count: Number(save.trackCount) || 0, state: 'waiting' });
    },
    retry(id) {
      const entry = entries.find((item) => item.id === id);
      if (!entry) return;
      Object.assign(entry, { state: 'waiting', last_error: '' });
      delayMs = PENDING_TAG_EDIT_FIRST_DELAY_MS;
      publish();
      schedule(0);
    },
    discard(id) {
      entries = entries.filter((item) => item.id !== id);
      removedIds.add(id);
      publish();
      // A discarded edit may still have landed; show what the library holds, in place.
      if (typeof refreshCurrentViewAfterBackgroundCompletion === 'function') {
        void refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true });
      }
    },
    // Saves the server has not taken (waiting, being sent again, or refused) with their album and edits: the
    // Edits Queue lists them as data corrections not yet written. A finishing save the server already holds.
    unsaved() {
      return entries.filter((entry) => entry.state !== 'finishing')
        .map((entry) => ({ id: entry.id, state: entry.state, album: entry.payload.album || entry.album, updates: entry.payload.updates || {} }));
    },
    // The next write (Write to files) sends these saves again at once, refused ones included.
    resend(ids) {
      const wanted = new Set(ids);
      entries.forEach((entry) => {
        if (wanted.has(entry.id) && entry.state !== 'finishing') Object.assign(entry, { state: 'waiting', last_error: '' });
      });
      delayMs = PENDING_TAG_EDIT_FIRST_DELAY_MS;
      publish();
      schedule(0);
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    resume() {
      if (entries.some(isAskedAbout)) schedule(1000);
    },
  };
})();

if (typeof window !== 'undefined') {
  window.AlbumHavenPendingTagEdits = pendingTagEdits;
}
pendingTagEdits.resume();
