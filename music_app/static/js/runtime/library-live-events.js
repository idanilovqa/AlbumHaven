// Live library change events (owner rule: every place showing a changed value updates at once,
// in every tab and on every device). One tab per browser profile holds the server-sent event
// stream and shares each event with its sibling tabs; every tab applies events through the
// owners that already refresh those values, never by patching markup here.
const LIBRARY_LIVE_EVENTS_URL = '/api/live/library-events';
const LIBRARY_LIVE_EVENTS_CHANNEL = 'album-haven-library-events';
const LIBRARY_LIVE_EVENTS_LOCK = 'album-haven-library-events';
const LIBRARY_LIVE_EVENTS_COALESCE_MS = 150;
const LIBRARY_LIVE_EVENTS_WRITE_SETTLE_MS = 300;
const LIBRARY_LIVE_EVENTS_RETRY_MS = 30000;

const libraryLiveEvents = {
  started: false,
  cursor: null,
  laggingCursor: null,
  source: null,
  channel: null,
  pendingKinds: new Set(),
  pendingCollectionNames: new Set(),
  pendingAllCollections: false,
  pendingAllSoundReleases: false,
  // The newest inventory revision the pending changes name, or Infinity when one names none.
  pendingInventoryRevision: 0,
  // Albums whose ratings changed (old and new keys of a re-keyed album): only their details are dropped.
  pendingRatedAlbumKeys: new Set(),
  // The playlists and Album Tops that changed; null once a change did not name its lists.
  pendingSavedListRefs: new Set(),
  // Albums whose cover was saved: with nothing else pending, only these are read again.
  pendingCoverAlbumKeys: new Set(),
  // What became of approved releases found by sound, by album: the newest of 'saving', 'held' and 'left'.
  pendingSoundReleases: new Map(),
  // How many changes that may concern a cover arrived: a cover run's end compares it with the count before the run.
  coverChanges: 0,
  flushTimer: 0,
  nextViewRefreshAt: 0,
};

// Null while no stream runs, or its head is unknown to the server: nothing then names a cover run's albums.
function liveCoverChangesSeen(head) {
  return libraryLiveEvents.started && readLibraryLiveEventsCursor(head) !== null ? libraryLiveEvents.coverChanges : null;
}

function readLibraryLiveEventsCursor(value) {
  if (value === null || value === undefined || value === '') return null;
  const cursor = Number(value);
  return Number.isSafeInteger(cursor) && cursor >= 0 ? cursor : null;
}

const LIBRARY_LIVE_SOUND_RELEASE_REFS = [['sound_release_saving_album_keys', 'saving'],
  ['sound_release_held_album_keys', 'held'], ['sound_release_album_keys', 'left']];

// Collects one event's work; repeated events within the window cost one refresh.
function noteLibraryLiveChange(message) {
  const revision = readLibraryLiveEventsCursor(message?.revision);
  if (revision !== null) {
    libraryLiveEvents.cursor = Math.max(libraryLiveEvents.cursor ?? 0, revision);
  }
  if (message?.type === 'resync') {
    libraryLiveEvents.coverChanges += 1;
    libraryLiveEvents.pendingKinds.add('resync');
    noteLibraryLiveInventoryRevision(Infinity);
  } else {
    const refs = message?.refs && typeof message.refs === 'object' ? message.refs : {};
    const bulk = new Set(Array.isArray(refs.bulk) ? refs.bulk : []);
    for (const kind of Array.isArray(message?.kinds) ? message.kinds : []) {
      libraryLiveEvents.pendingKinds.add(String(kind));
      if (/^(playlist|album_top)\./.test(kind)) {
        if (!Array.isArray(refs.saved_lists) || bulk.has(kind)) libraryLiveEvents.pendingSavedListRefs = null;
        refs.saved_lists?.forEach((ref) => libraryLiveEvents.pendingSavedListRefs?.add(String(ref)));
      }
      if (String(kind) === 'covers') libraryLiveEvents.coverChanges += 1;
      if (LIBRARY_LIVE_SURFACE_KINDS.has(String(kind))) continue;
      if (String(kind) === 'ratings' && !bulk.has('ratings') && Array.isArray(refs.album_keys)) {
        refs.album_keys.forEach((key) => libraryLiveEvents.pendingRatedAlbumKeys.add(String(key)));
      } else if (String(kind) === 'covers' && !bulk.has('covers')
        && Array.isArray(refs.cover_album_keys) && refs.cover_album_keys.length) {
        refs.cover_album_keys.forEach((key) => libraryLiveEvents.pendingCoverAlbumKeys.add(String(key)));
      } else {
        noteLibraryLiveInventoryRevision(String(kind) === 'inventory' ? newestInventoryRevision(refs) : Infinity);
      }
    }
    for (const [refsKey, became] of LIBRARY_LIVE_SOUND_RELEASE_REFS) {
      for (const key of Array.isArray(refs[refsKey]) ? refs[refsKey] : []) {
        libraryLiveEvents.pendingSoundReleases.set(String(key), became);
      }
    }
    if (bulk.has('sound_releases')) libraryLiveEvents.pendingAllSoundReleases = true;
    if (bulk.has('collections')) libraryLiveEvents.pendingAllCollections = true;
    for (const name of Array.isArray(refs.collection_names) ? refs.collection_names : []) {
      libraryLiveEvents.pendingCollectionNames.add(String(name));
    }
  }
  scheduleLibraryLiveEventsFlush(LIBRARY_LIVE_EVENTS_COALESCE_MS);
}

// An inventory change names the revision it wrote (migration 0189); album details fetched at or after the
// newest one are current, as the status poll judges them (888fe247b, FTC-TAGS-009/020). A change without one
// (another kind, a bulk burst, a resync) is Infinity: every cached album is dropped. A ratings change names its
// albums instead, so it drops only theirs.
function newestInventoryRevision(refs) {
  const revisions = (Array.isArray(refs.inventory_revisions) ? refs.inventory_revisions : [])
    .map(readLibraryLiveEventsCursor).filter((revision) => revision !== null);
  return revisions.length ? Math.max(...revisions) : Infinity;
}

function noteLibraryLiveInventoryRevision(revision) {
  libraryLiveEvents.pendingInventoryRevision = Math.max(libraryLiveEvents.pendingInventoryRevision, revision);
}

// The stream can stay open and deliver nothing (a tunnel that holds it back). The status check still gets
// through: a tab still behind its head on a second check missed changes, and refreshes as after a resync.
function observeLibraryLiveEventsHead(value) {
  const head = readLibraryLiveEventsCursor(value);
  if (!libraryLiveEvents.started || head === null) return;
  const { cursor, laggingCursor } = libraryLiveEvents;
  if (cursor === null) {
    libraryLiveEvents.cursor = head;
  } else if (head <= cursor) {
    libraryLiveEvents.laggingCursor = null;
  } else if (laggingCursor !== cursor) {
    libraryLiveEvents.laggingCursor = cursor;
  } else {
    libraryLiveEvents.laggingCursor = null;
    noteLibraryLiveChange({ type: 'resync', revision: head });
  }
}

function scheduleLibraryLiveEventsFlush(delay) {
  if (libraryLiveEvents.flushTimer) clearBrowserTimeout(libraryLiveEvents.flushTimer);
  libraryLiveEvents.flushTimer = scheduleBrowserTimeout(() => {
    libraryLiveEvents.flushTimer = 0;
    flushLibraryLiveEvents();
  }, delay);
}

// Kinds owned by one surface each; every other kind (inventory, covers, ratings, track
// preferences, MusicBrainz matches, a resync or a kind this page does not know yet) reaches the
// gallery, album pages and Problematic Files through the view refresh.
const LIBRARY_LIVE_SURFACE_KINDS = new Set(['collections', 'loops', 'appearance', 'library_settings', 'sound_releases',
  'playlist.updated', 'playlist.removed', 'album_top.updated', 'album_top.removed']);
// A watcher burst commits many small changes; the view follows them at most once a second.
const LIBRARY_LIVE_VIEW_REFRESH_INTERVAL_MS = 1000;

function flushLibraryLiveEvents() {
  // This tab's own write is still in flight: its optimistic owner already shows the change,
  // so the matching event waits until the write settles instead of racing it.
  if (Number(window.albumHavenWritesInFlight || 0) > 0) {
    scheduleLibraryLiveEventsFlush(LIBRARY_LIVE_EVENTS_WRITE_SETTLE_MS);
    return;
  }
  const kinds = libraryLiveEvents.pendingKinds;
  const collectionNames = libraryLiveEvents.pendingCollectionNames;
  const resync = kinds.has('resync');
  const allCollections = libraryLiveEvents.pendingAllCollections || resync;
  const inventoryRevision = libraryLiveEvents.pendingInventoryRevision;
  const ratedAlbumKeys = libraryLiveEvents.pendingRatedAlbumKeys;
  const savedListRefs = resync ? null : libraryLiveEvents.pendingSavedListRefs;
  libraryLiveEvents.pendingSavedListRefs = new Set();
  const coverAlbumKeys = libraryLiveEvents.pendingCoverAlbumKeys;
  const soundReleases = libraryLiveEvents.pendingSoundReleases;
  const allSoundReleases = libraryLiveEvents.pendingAllSoundReleases || resync;
  libraryLiveEvents.pendingKinds = new Set();
  libraryLiveEvents.pendingCollectionNames = new Set();
  libraryLiveEvents.pendingAllCollections = false;
  libraryLiveEvents.pendingAllSoundReleases = false;
  libraryLiveEvents.pendingInventoryRevision = 0;
  libraryLiveEvents.pendingRatedAlbumKeys = new Set();
  libraryLiveEvents.pendingCoverAlbumKeys = new Set();
  libraryLiveEvents.pendingSoundReleases = new Map();
  const viewKinds = [...kinds].filter((kind) => !LIBRARY_LIVE_SURFACE_KINDS.has(kind));
  if (viewKinds.length) {
    // An unnamed change notes a revision: without one, every pending change is a cover save that names its albums.
    const onlyNamedCovers = viewKinds.length === 1 && coverAlbumKeys.size > 0 && inventoryRevision === 0;
    if (onlyNamedCovers) refreshLibraryLiveCovers(coverAlbumKeys);
    else refreshLibraryLiveView(coverAlbumKeys.size ? Infinity : inventoryRevision, ratedAlbumKeys);
  }
  if (kinds.has('playlist.updated') || kinds.has('playlist.removed') || resync) refreshSavedLists('playlists', savedListRefs);
  if (kinds.has('album_top.updated') || kinds.has('album_top.removed') || resync) refreshSavedLists('album-tops', savedListRefs);
  if (kinds.has('collections') || resync) refreshLiveCollectionArtwork(collectionNames, allCollections);
  if (allSoundReleases) void refreshEditsQueueAfterChange();
  else if (soundReleases.size) void followEditsQueueSoundReleases(soundReleases);
  if ((kinds.has('loops') || resync) && state.utility?.loopsLoaded) void loadUtilityLoops(true, { background: true });
  if (kinds.has('appearance') || resync) {
    const controller = window.AlbumHavenAppearance?.instance?.controller;
    // Unsaved edits in this tab's Appearance editor stay; its Save reports the newer revision.
    if (controller && !controller.getState().dirty) void window.AlbumHavenAppearance.instance.load({ background: true });
  }
  if (kinds.has('library_settings') || resync) {
    const settings = state.utility?.librarySettings;
    if (settings?.loaded && settings.settings
      && serializeLibrarySettingsDraft(settings.draft) === serializeLibrarySettingsDraft(settings.settings)) {
      void loadUtilityLibrarySettings(true);
    }
  }
}

function refreshLibraryLiveView(inventoryRevision, ratedAlbumKeys) {
  const wait = libraryLiveEvents.nextViewRefreshAt - Date.now();
  if (wait > 0) {
    libraryLiveEvents.pendingKinds.add('inventory');
    noteLibraryLiveInventoryRevision(inventoryRevision);
    ratedAlbumKeys.forEach((key) => libraryLiveEvents.pendingRatedAlbumKeys.add(key));
    scheduleLibraryLiveEventsFlush(wait);
    return;
  }
  libraryLiveEvents.nextViewRefreshAt = Date.now() + LIBRARY_LIVE_VIEW_REFRESH_INTERVAL_MS;
  requestLibraryChangeViewRefresh(inventoryRevision, [...ratedAlbumKeys]);
}

function refreshLibraryLiveCovers(albumKeys) {
  const wait = libraryLiveEvents.nextViewRefreshAt - Date.now();
  if (wait > 0) {
    libraryLiveEvents.pendingKinds.add('covers');
    albumKeys.forEach((key) => libraryLiveEvents.pendingCoverAlbumKeys.add(key));
    scheduleLibraryLiveEventsFlush(wait);
    return;
  }
  libraryLiveEvents.nextViewRefreshAt = Date.now() + LIBRARY_LIVE_VIEW_REFRESH_INTERVAL_MS;
  void refreshAlbumsAfterCoverSave([...albumKeys]);
}

function refreshLiveCollectionArtwork(names, all) {
  const loaded = Object.keys(state.ui?.customCollectionArtworkByName || {});
  const targets = all ? loaded : loaded.filter((name) => names.has(name));
  const current = String(state.ui?.nonAlbumCollectionName || '').trim();
  if (current && (all || names.has(current)) && !targets.includes(current)) targets.push(current);
  for (const name of targets) {
    void loadCustomCollectionArtwork(name).catch((error) => {
      console.error('[AlbumHaven][LiveEvents] Failed to refresh collection artwork.', error);
    });
  }
}

function receiveLibraryLiveEvent(type, event) {
  let data = {};
  try {
    data = JSON.parse(event.data || '{}');
  } catch (_error) {
    data = {};
  }
  const message = { type, revision: event.lastEventId, kinds: data.kinds, refs: data.refs };
  libraryLiveEvents.channel?.postMessage(message);
  noteLibraryLiveChange(message);
}

function openLibraryLiveEventsSource() {
  const cursor = libraryLiveEvents.cursor;
  const url = cursor === null ? LIBRARY_LIVE_EVENTS_URL : `${LIBRARY_LIVE_EVENTS_URL}?since=${cursor}`;
  const source = new EventSource(url);
  libraryLiveEvents.source = source;
  source.addEventListener('change', (event) => receiveLibraryLiveEvent('change', event));
  source.addEventListener('resync', (event) => receiveLibraryLiveEvent('resync', event));
  source.addEventListener('unauthorized', () => source.close());
  source.addEventListener('error', () => {
    // EventSource reconnects by itself with Last-Event-ID; a refused stream stays closed,
    // and the status poll keeps the page current until the next attempt.
    if (source.readyState !== EventSource.CLOSED || libraryLiveEvents.source !== source) return;
    scheduleBrowserTimeout(() => {
      if (libraryLiveEvents.source === source) openLibraryLiveEventsSource();
    }, LIBRARY_LIVE_EVENTS_RETRY_MS);
  });
}

function startLibraryLiveEvents(bootstrapHead) {
  if (libraryLiveEvents.started || typeof EventSource !== 'function') return;
  if (window.AlbumHavenCapabilities && !window.AlbumHavenCapabilities.allows('library.browse.read')) return;
  libraryLiveEvents.started = true;
  libraryLiveEvents.cursor = readLibraryLiveEventsCursor(bootstrapHead);
  if (typeof BroadcastChannel === 'function') {
    libraryLiveEvents.channel = new BroadcastChannel(LIBRARY_LIVE_EVENTS_CHANNEL);
    libraryLiveEvents.channel.addEventListener('message', (event) => noteLibraryLiveChange(event.data));
  }
  // Browsers allow few connections per origin, so only the lock holder streams; when it
  // closes, the next tab takes the lock and resumes from the last revision it was sent.
  if (navigator.locks?.request && libraryLiveEvents.channel) {
    void navigator.locks.request(LIBRARY_LIVE_EVENTS_LOCK, () => {
      openLibraryLiveEventsSource();
      return new Promise(() => {});
    });
  } else {
    openLibraryLiveEventsSource();
  }
}
