// Every name the web client stores under on the device, declared once: localStorage and sessionStorage
// keys, IndexedDB databases (with their object stores) and Cache API caches, each with its class. A
// `prefix` declares every name that starts with it. The bounded-interaction guard (BI-17 in
// scripts/ci/bounded-interaction-discovery.cjs) rejects a write under any other name, a write under a
// `retired` name, and a library API response stored on the device;
// tests/js/runtime/browser-storage-registry.test.js asserts each class's properties against the code
// that writes it. The classes:
// - preference: a setting this device shows the app with. Bounded (`bound`);
// - offline-copy: the service worker's copy of the app and the gallery's cover previews;
// - audio-cache: songs kept for playback;
// - log-buffer: this browser's diagnostic log history;
// - device-session-state: what this device was doing (the player, this tab's playback claim, Back's
//   places, recent searches) and the device's playback id for each account. Bounded (`bound`), never a
//   copy of a library API response; `scope: 'account'` state goes at sign-out (login.js), `scope: 'device'`
//   stays and names an account only by the page's opaque account key;
// - pending-upload-outbox: records kept until the server accepts them, keyed by record id (`records`);
// - pending-edit-overlay: pending tag edits kept so optimistic edits survive a reload, keyed by edit id
//   and cleared on commit (`records`).
// `bound` is 'one-value' (a single record of fixed shape), 'one-album-queue' (one album's songs), or
// { limit, file }: a list capped by that constant of that script.
const BROWSER_STORAGE_REGISTRY = Object.freeze([
  { class: 'preference', area: 'localStorage', name: 'albumhaven.galleryDisplayPreferences.v1', bound: 'one-value' },
  { class: 'preference', area: 'localStorage', name: 'albumhaven.galleryPlaybackPreferences.v1', bound: 'one-value' },
  { class: 'preference', area: 'localStorage', name: 'albumhaven.shellLayoutPreferences.v1', bound: 'one-value' },
  { class: 'preference', area: 'localStorage', name: 'albumhaven.seriesTreeCollapsedGroups.v1', bound: 'one-value' },
  {
    class: 'preference', area: 'localStorage', name: 'albumhaven.combineSimilarArtists.v1',
    bound: { limit: 'COMBINE_SIMILAR_ARTISTS_LIMIT', file: 'runtime/client-preferences-helpers.js' },
  },
  {
    class: 'preference', area: 'localStorage', name: 'albumhaven.combineSimilarArtistsOrder.v1',
    bound: { limit: 'COMBINE_SIMILAR_ARTISTS_LIMIT', file: 'runtime/client-preferences-helpers.js' },
  },
  { class: 'preference', area: 'localStorage', name: 'albumhaven.albumOpenMode.v1', bound: 'one-value' },
  { class: 'preference', area: 'localStorage', name: 'albumhaven.familyAllAlbums.v1', bound: 'one-value' },
  { class: 'preference', area: 'localStorage', name: 'albumhaven.compactPlayer.mode.v1', bound: 'one-value' },
  { class: 'preference', area: 'localStorage', name: 'albumhaven.trackTableField.v1', bound: 'one-value' },
  { class: 'preference', area: 'localStorage', name: 'albumhaven.playerAppearance.v1', bound: 'one-value' },
  { class: 'preference', area: 'localStorage', name: 'albumhaven.playbackSampleRate.v1', bound: 'one-value' },
  {
    class: 'preference', area: 'localStorage', name: 'albumhaven.playbackSampleRateByFormat.v1',
    bound: { limit: 'STREAMING_RATE_FORMAT_LIMIT', file: 'runtime/player-streaming-engine.js' },
  },
  // One key per interrupted task, which earlier versions never removed: the notice is now the card's own
  // (cover-lookup-modal-and-drawer.js), and these are only cleared.
  { class: 'preference', area: 'localStorage', prefix: 'albumhaven.coverLookup.interruptionNotice.', retired: true },
  { class: 'offline-copy', area: 'caches', prefix: 'album-haven-app-copy-' },
  { class: 'offline-copy', area: 'caches', prefix: 'album-haven-gallery-previews-' },
  { class: 'audio-cache', area: 'caches', name: 'album-haven-tracks-v1' },
  { class: 'log-buffer', area: 'indexedDB', name: 'album-haven-client-diagnostics', stores: ['log-history'] },
  {
    class: 'device-session-state', area: 'localStorage', name: 'albumhaven.playerState.v2',
    scope: 'account', bound: 'one-album-queue',
  },
  {
    class: 'device-session-state', area: 'sessionStorage', name: 'albumhaven.playerTabState.v1',
    scope: 'account', bound: 'one-album-queue',
  },
  {
    class: 'device-session-state', area: 'localStorage', name: 'albumhaven.androidNativeQueue.v2',
    scope: 'account', bound: { limit: 'ANDROID_NATIVE_QUEUE_LIMIT', file: 'runtime/android-bridge-client.js' },
  },
  {
    class: 'device-session-state', area: 'sessionStorage', name: 'albumhaven.playbackHandoff.v1',
    scope: 'account', bound: 'one-value',
  },
  {
    class: 'device-session-state', area: 'sessionStorage', name: 'albumhaven.playbackSameTab.v1',
    scope: 'account', bound: 'one-value',
  },
  {
    class: 'device-session-state', area: 'localStorage', name: 'album-haven-return-places',
    scope: 'account', bound: { limit: 'MAX_PLACES', file: 'return-place.js' },
  },
  {
    class: 'device-session-state', area: 'sessionStorage', name: 'albumhaven.recentSearches.v1',
    scope: 'account', bound: { limit: 'RECENT_SEARCH_LIMIT', file: 'runtime/bootstrap-gallery-event-handlers.js' },
  },
  {
    class: 'device-session-state', area: 'localStorage', name: 'album-haven-playback-device-id',
    scope: 'device', bound: { limit: 'PLAYBACK_DEVICE_ID_ACCOUNT_LIMIT', file: 'runtime/player-listen-session-helpers.js' },
  },
  {
    class: 'device-session-state', area: 'localStorage', name: 'albumHaven.lastfmTotal',
    scope: 'account', bound: 'one-value',
  },
  // The device's last ended listen, which a next listen of the same song from where it stopped continues.
  {
    class: 'device-session-state', area: 'localStorage', name: 'album-haven-ended-listen',
    scope: 'account', bound: 'one-value',
  },
  // One key per Last.fm username, which earlier versions never removed: only moved away now.
  { class: 'device-session-state', area: 'localStorage', prefix: 'albumHaven.lastfmTotal.', scope: 'account', retired: true },
  // Earlier versions kept paths here: they are only removed.
  { class: 'device-session-state', area: 'localStorage', name: 'albumhaven.playerState.v1', scope: 'account', retired: true },
  { class: 'device-session-state', area: 'localStorage', name: 'albumhaven.androidNativeQueue.v1', scope: 'account', retired: true },
  {
    class: 'pending-upload-outbox', area: 'indexedDB', name: 'album-haven-listen-outbox', stores: ['records'],
    records: 'listen record id', bound: { limit: 'LISTEN_OUTBOX_MAX_RECORDS', file: 'runtime/player-listen-outbox.js' },
  },
  {
    class: 'pending-upload-outbox', area: 'localStorage', name: 'album-haven-listen-outbox',
    records: 'listen record id', bound: { limit: 'LISTEN_OUTBOX_MAX_RECORDS', file: 'runtime/player-listen-outbox.js' },
  },
  { class: 'pending-upload-outbox', area: 'localStorage', name: 'album-haven-listen-owner', bound: 'one-value' },
  {
    class: 'pending-edit-overlay', area: 'localStorage', name: 'albumHaven.pendingTagEdits',
    records: 'tag edit request id', bound: { limit: 'PENDING_TAG_EDIT_MAX_STORED', file: 'runtime/pending-tag-edits.js' },
  },
  {
    class: 'pending-edit-overlay', area: 'localStorage', name: 'albumHaven.savingTagEdits',
    records: 'save id', bound: { limit: 'SAVE_FOLD_MAX_SAVES', file: 'runtime/save-fold-decisions.js' },
  },
]);

// The signed-in account this page was rendered for: what it saves for that account is read back only for it.
function pageAccountKey() {
  if (typeof document === 'undefined') return '';
  return document.querySelector?.('meta[name="album-haven-account"]')?.getAttribute('content') || '';
}

function getBrowserLocalStorage() {
  try {
    return window.localStorage || null;
  } catch (_error) {
    return null;
  }
}

function getLocalStorageItem(key, fallback = '') {
  const preferences = window.AlbumHavenDevicePreferences;
  if (preferences?.handles?.(key)) return preferences.getItem(key) ?? fallback;
  const storage = getBrowserLocalStorage();
  if (!storage) return fallback;
  try {
    const value = storage.getItem(String(key || ''));
    return value == null ? fallback : String(value);
  } catch (_error) {
    return fallback;
  }
}

function setLocalStorageItem(key, value) {
  const preferences = window.AlbumHavenDevicePreferences;
  if (preferences?.handles?.(key)) return preferences.setItem(key, String(value ?? ''));
  const storage = getBrowserLocalStorage();
  if (!storage) return false;
  try {
    storage.setItem(String(key || ''), String(value ?? ''));
    return true;
  } catch (_error) {
    return false;
  }
}

function removeLocalStorageItem(key) {
  const storage = getBrowserLocalStorage();
  if (!storage) return false;
  try {
    storage.removeItem(String(key || ''));
    return true;
  } catch (_error) {
    return false;
  }
}

// Removes every localStorage key under [prefix] and returns them: for names a retired prefix left behind.
function removeLocalStorageItemsWithPrefix(prefix) {
  const storage = getBrowserLocalStorage();
  if (!storage || !prefix) return [];
  try {
    const keys = [];
    for (let index = storage.length - 1; index >= 0; index -= 1) {
      const key = storage.key(index);
      if (key?.startsWith(prefix)) keys.push(key);
    }
    keys.forEach(key => storage.removeItem(key));
    return keys;
  } catch (_error) {
    return [];
  }
}

function getBrowserSessionStorage() {
  try {
    return window.sessionStorage || null;
  } catch (_error) {
    return null;
  }
}

function getSessionStorageItem(key, fallback = '') {
  const storage = getBrowserSessionStorage();
  if (!storage) return fallback;
  try {
    const value = storage.getItem(String(key || ''));
    return value == null ? fallback : String(value);
  } catch (_error) {
    return fallback;
  }
}

function setSessionStorageItem(key, value) {
  const storage = getBrowserSessionStorage();
  if (!storage) return false;
  try {
    storage.setItem(String(key || ''), String(value ?? ''));
    return true;
  } catch (_error) {
    return false;
  }
}

function removeSessionStorageItem(key) {
  const storage = getBrowserSessionStorage();
  if (!storage) return false;
  try {
    storage.removeItem(String(key || ''));
    return true;
  } catch (_error) {
    return false;
  }
}
