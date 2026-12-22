// The device's listen outbox: no heard listen is lost to an outage, a closed tab or a lapsed claim.
// Every listen completion is stored here before it is sent and removed only once the server stored
// it; whatever stays is replayed, claim-free, by this account's next session on this device. The
// server records a listen once per identity, so a replay of a listen the live write already stored
// is the same listen, never a second one.
const LISTEN_OUTBOX_DATABASE = 'album-haven-listen-outbox';
const LISTEN_OUTBOX_STORE = 'records';
// Where the records live when IndexedDB cannot open, as in some private windows.
const LISTEN_OUTBOX_FALLBACK_KEY = 'album-haven-listen-outbox';
// Who this device's next stored listens belong to, as the server last named it.
const LISTEN_OWNER_KEY = 'album-haven-listen-owner';
// While records wait, replay is tried this often even without another trigger.
const LISTEN_OUTBOX_TICK_MS = 30000;
const LISTEN_OUTBOX_REQUEST_TIMEOUT_MS = 10000;
const LISTEN_OWNER_MISMATCH_ERROR = 'listen_owner_mismatch';
// The device keeps at most this many records; past it the oldest listens go first, and the client log says so.
const LISTEN_OUTBOX_MAX_RECORDS = 5000;
// A listen the server refused for good stays on the device this long, then goes.
const LISTEN_OUTBOX_FAILED_KEEP_MS = 30 * 24 * 60 * 60 * 1000;
// Claim credentials are only good for the live write; a replay sends none.
const LISTEN_CLAIM_FIELDS = ['clientId', 'claimToken'];

const listenOutbox = {
  store: null,
  owner: '',
  replaying: null,
  retry: { attempts: 0, at: 0 },
  timer: 0,
  // Records this page's account was refused for: kept for their own account, not asked about again.
  foreign: new Set(),
  // Records this page stored before it knew its owner; only this page's account can have heard them.
  unowned: new Set(),
  // Live writes this page has on their way, by record: replay leaves those records to them.
  live: new Map(),
  started: false,
};

function listenOutboxKey(payload) {
  return `${payload.device_id}:${payload.session_id}`;
}

function listenOutboxRecord(payload) {
  const stored = { ...payload };
  LISTEN_CLAIM_FIELDS.forEach((field) => { delete stored[field]; });
  return {
    key: listenOutboxKey(payload),
    owner: currentListenOwner(),
    startedAtUnix: Number(payload.started_at_unix) || 0,
    sequence: Number(payload.sequence) || 0,
    failed: false,
    payload: stored,
  };
}

/** A record's ordering: oldest listen first, ties by identity so the order is stable. */
function compareListenOutboxRecords(left, right) {
  return left.startedAtUnix - right.startedAtUnix || (left.key < right.key ? -1 : left.key > right.key ? 1 : 0);
}

// ---- Storage: IndexedDB, else one localStorage entry, else this page's memory ----

function openIndexedDbListenOutbox() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(LISTEN_OUTBOX_DATABASE, 1);
    request.onupgradeneeded = () => {
      const records = request.result.createObjectStore(LISTEN_OUTBOX_STORE, { keyPath: 'key' });
      records.createIndex('startedAtUnix', 'startedAtUnix');
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
    request.onblocked = () => reject(new Error('The listen outbox is open in an older page.'));
  });
}

function idbRequest(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function indexedDbListenOutbox(database) {
  const records = (mode) => database.transaction(LISTEN_OUTBOX_STORE, mode).objectStore(LISTEN_OUTBOX_STORE);
  return {
    get: (key) => idbRequest(records('readonly').get(key)),
    put: (record) => idbRequest(records('readwrite').put(record)),
    delete: (key) => idbRequest(records('readwrite').delete(key)),
    count: () => idbRequest(records('readonly').count()),
    /** Removes the [count] oldest records, walking the start-time index only as far as them. */
    dropOldest: (count) => new Promise((resolve, reject) => {
      const dropped = [];
      const request = records('readwrite').index('startedAtUnix').openCursor();
      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        const cursor = request.result;
        if (!cursor || dropped.length >= count) return resolve(dropped);
        dropped.push(cursor.value);
        cursor.delete();
        cursor.continue();
      };
    }),
    /** Removes the refused records [expired] names, and stamps [stamp] on those not yet dated. */
    sweepFailed: (expired, stamp) => new Promise((resolve, reject) => {
      const removed = [];
      const request = records('readwrite').openCursor();
      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        const cursor = request.result;
        if (!cursor) return resolve(removed);
        const record = cursor.value;
        if (record.failed && !record.failedAtMs) cursor.update({ ...record, failedAtMs: stamp });
        else if (expired(record)) {
          removed.push(record);
          cursor.delete();
        }
        cursor.continue();
      };
    }),
    /** The oldest record [eligible] accepts, walking the start-time index only as far as it. */
    next: (eligible) => new Promise((resolve, reject) => {
      const request = records('readonly').index('startedAtUnix').openCursor();
      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        const cursor = request.result;
        if (!cursor) return resolve(null);
        if (eligible(cursor.value)) return resolve(cursor.value);
        cursor.continue();
      };
    }),
  };
}

function mapListenOutbox(read, write) {
  return {
    get: async (key) => read().get(key) || null,
    put: async (record) => { const records = read(); records.set(record.key, record); write(records); },
    delete: async (key) => { const records = read(); records.delete(key); write(records); },
    next: async (eligible) => [...read().values()].filter(eligible).sort(compareListenOutboxRecords)[0] || null,
    count: async () => read().size,
    dropOldest: async (count) => {
      const records = read();
      const dropped = [...records.values()].sort(compareListenOutboxRecords).slice(0, count);
      dropped.forEach((record) => records.delete(record.key));
      write(records);
      return dropped;
    },
    sweepFailed: async (expired, stamp) => {
      const records = read();
      const removed = [];
      for (const [key, record] of records) {
        if (record.failed && !record.failedAtMs) records.set(key, { ...record, failedAtMs: stamp });
        else if (expired(record)) {
          removed.push(record);
          records.delete(key);
        }
      }
      write(records);
      return removed;
    },
  };
}

function localStorageListenOutbox() {
  const read = () => {
    try {
      return new Map(Object.entries(JSON.parse(localStorage.getItem(LISTEN_OUTBOX_FALLBACK_KEY) || '{}')));
    } catch (_error) {
      return new Map();
    }
  };
  const write = (records) => localStorage.setItem(LISTEN_OUTBOX_FALLBACK_KEY, JSON.stringify(Object.fromEntries(records)));
  write(read());
  return mapListenOutbox(read, write);
}

function memoryListenOutbox() {
  const records = new Map();
  return mapListenOutbox(() => records, () => {});
}

function listenOutboxStore() {
  listenOutbox.store ||= (async () => {
    try {
      if (typeof indexedDB !== 'undefined' && indexedDB) return indexedDbListenOutbox(await openIndexedDbListenOutbox());
    } catch (error) {
      console.warn('[AlbumHaven][ListenOutbox] IndexedDB is unavailable; listens wait in local storage.', error);
    }
    try {
      if (typeof localStorage !== 'undefined' && localStorage) return localStorageListenOutbox();
    } catch (error) {
      console.warn('[AlbumHaven][ListenOutbox] Local storage is unavailable; listens wait only while this page lives.', error);
    }
    return memoryListenOutbox();
  })();
  return listenOutbox.store;
}

// ---- Owner ----

function currentListenOwner() {
  if (!listenOutbox.owner && typeof getLocalStorageItem === 'function') {
    listenOutbox.owner = String(getLocalStorageItem(LISTEN_OWNER_KEY) || '');
  }
  return listenOutbox.owner;
}

/** The server named who this page's account is: its listens are stamped and replayed as that owner. */
function rememberListenOwner(owner) {
  if (typeof owner !== 'string' || !owner || owner === currentListenOwner()) return;
  listenOutbox.owner = owner;
  listenOutbox.foreign.clear();
  if (typeof setLocalStorageItem === 'function') setLocalStorageItem(LISTEN_OWNER_KEY, owner);
  void adoptUnownedListens(owner).then(replayListenOutbox);
}

/** Stamps the listens this page stored before it knew its owner with the owner it now knows. */
async function adoptUnownedListens(owner) {
  const keys = [...listenOutbox.unowned];
  listenOutbox.unowned.clear();
  try {
    const store = await listenOutboxStore();
    for (const key of keys) {
      const record = await store.get(key);
      if (record && !record.owner) await store.put({ ...record, owner });
    }
  } catch (error) {
    console.warn('[AlbumHaven][ListenOutbox] Stored listens could not be given their owner.', error);
  }
}

// ---- Writes ----

/**
 * Keeps a listen completion on the device before it is sent. A newer checkpoint of the same listen
 * replaces an older one; an older one never replaces a newer one.
 */
async function storeListenCompletion(payload) {
  if (!payload?.device_id || !payload?.session_id) return;
  try {
    const store = await listenOutboxStore();
    const record = listenOutboxRecord(payload);
    const existing = await store.get(record.key);
    if (existing && existing.sequence > record.sequence) return;
    // An existing record keeps the owner it was heard under.
    const kept = existing?.owner ? { ...record, owner: existing.owner } : record;
    await store.put(kept);
    if (!kept.owner) listenOutbox.unowned.add(kept.key);
    if (!existing) await capListenOutbox(store);
  } catch (error) {
    console.warn('[AlbumHaven][ListenOutbox] A listen could not be kept on this device.', error);
  }
}

/** Over [LISTEN_OUTBOX_MAX_RECORDS], the oldest records go, and the client log names how many. */
async function capListenOutbox(store) {
  const excess = (await store.count()) - LISTEN_OUTBOX_MAX_RECORDS;
  if (excess <= 0) return;
  const dropped = await store.dropOldest(excess);
  logListenOutboxDrop(`${dropped.length} oldest unsent listen(s) were dropped: this device keeps at most `
    + `${LISTEN_OUTBOX_MAX_RECORDS}.`);
}

/** Refused listens older than [LISTEN_OUTBOX_FAILED_KEEP_MS] go; one refused before they were dated is dated now. */
async function expireFailedListens() {
  try {
    const now = Date.now();
    const removed = await (await listenOutboxStore()).sweepFailed(
      record => record.failed && now - record.failedAtMs > LISTEN_OUTBOX_FAILED_KEEP_MS, now);
    if (removed.length) logListenOutboxDrop(`${removed.length} listen(s) the server refused 30 days ago or more were removed.`);
  } catch (error) {
    console.warn('[AlbumHaven][ListenOutbox] Refused listens could not be cleared.', error);
  }
}

function logListenOutboxDrop(message) {
  console.warn(`[AlbumHaven][ListenOutbox] ${message}`);
  if (typeof persistBrowserLogHistoryEntries === 'function') {
    void Promise.resolve(persistBrowserLogHistoryEntries([{
      level: 'warning', action: 'Listen outbox trimmed', source: 'Listening history', message,
    }])).catch(() => {});
  }
}

/** The server stored [payload]'s listen: its record goes, unless a newer checkpoint replaced it meanwhile. */
async function forgetListenCompletion(payload) {
  try {
    const store = await listenOutboxStore();
    const key = listenOutboxKey(payload);
    const existing = await store.get(key);
    if (existing && existing.sequence <= (Number(payload.sequence) || 0)) await store.delete(key);
  } catch (error) {
    console.warn('[AlbumHaven][ListenOutbox] A stored listen could not be removed.', error);
  }
}

/**
 * A live write of [payload]'s listen is on its way: replay leaves its record to that write, which
 * removes it once stored, until the returned release runs.
 */
function holdListenForLiveWrite(payload) {
  const key = listenOutboxKey(payload);
  listenOutbox.live.set(key, (listenOutbox.live.get(key) || 0) + 1);
  return () => {
    const left = (listenOutbox.live.get(key) || 1) - 1;
    if (left > 0) listenOutbox.live.set(key, left);
    else listenOutbox.live.delete(key);
  };
}

/** The live listen writes were answered: the server is reachable, so anything waiting goes now. */
function noteListenWriteAnswered() {
  listenOutbox.retry.at = 0;
  void replayListenOutbox();
}

// ---- Replay ----

function isListenOutboxRecordDue(record) {
  return !record.failed && record.owner === currentListenOwner() && !listenOutbox.foreign.has(record.key)
    && !listenOutbox.live.has(record.key);
}

async function sendListenReplay(record) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), LISTEN_OUTBOX_REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch('/playback/session/complete', {
      method: 'POST',
      signal: controller.signal,
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...record.payload, replay: true, listenOwner: record.owner }),
    });
    const data = await response.json().catch(() => ({}));
    return { status: Number(response.status) || 0, data, retryAfterMs: parseRetryAfterMs(response.headers?.get?.('Retry-After')) };
  } catch (_error) {
    return { status: 0, data: {}, retryAfterMs: null };
  } finally {
    clearTimeout(timeout);
  }
}

function backOffListenReplay(retryAfterMs) {
  const retry = listenOutbox.retry;
  retry.attempts += 1;
  const backoff = LISTEN_WRITE_RETRY_BASE_MS * 2 ** Math.min(retry.attempts - 1, 16);
  const jittered = Math.min(LISTEN_WRITE_RETRY_MAX_MS, Math.round(backoff * (0.8 + 0.4 * listenWriteRetryJitter())));
  retry.at = listenWriteClockMs() + (Number.isFinite(retryAfterMs) ? retryAfterMs : jittered);
}

/** One replay: the oldest due record, one request; true when the next one may follow at once. */
async function replayNextListen() {
  const store = await listenOutboxStore();
  const record = await store.next(isListenOutboxRecordDue);
  if (!record) return false;
  const { status, data, retryAfterMs } = await sendListenReplay(record);
  if (status >= 200 && status < 300 && data?.ok) {
    listenOutbox.retry.attempts = 0;
    await forgetListenCompletion(record.payload);
    if (typeof refreshListenStatisticsAfterSave === 'function') refreshListenStatisticsAfterSave();
    return true;
  }
  if (status === 403 && data?.error === LISTEN_OWNER_MISMATCH_ERROR) {
    listenOutbox.foreign.add(record.key);
    return true;
  }
  if (!status || status === 429 || status >= 500) {
    backOffListenReplay(retryAfterMs);
    return false;
  }
  // A permanent refusal keeps the listen on the device, marked, and says so once.
  await store.put({ ...record, failed: true, failedAtMs: Date.now() });
  console.warn('[AlbumHaven][ListenOutbox] The server refused a stored listen.', status, data?.error);
  if (typeof showRepairAlert === 'function') {
    showRepairAlert('A listen heard on this device could not be saved to your listening history.', 'error', null);
  }
  return true;
}

/**
 * Sends the oldest waiting listen, one request at a time. A listen answered or skipped schedules the
 * next one at once; otherwise, while any wait, a timer tries again. Every trigger shares the step in
 * progress, so each sends at most one request however many listens wait.
 */
function replayListenOutbox() {
  if (listenOutbox.replaying) return listenOutbox.replaying;
  if (!currentListenOwner() || listenWriteClockMs() < listenOutbox.retry.at) {
    return armListenOutboxTimer(LISTEN_OUTBOX_TICK_MS);
  }
  listenOutbox.replaying = (async () => {
    let movedOn = false;
    try {
      movedOn = await replayNextListen();
    } catch (error) {
      console.warn('[AlbumHaven][ListenOutbox] Replay stopped.', error);
    } finally {
      listenOutbox.replaying = null;
    }
    await armListenOutboxTimer(movedOn ? 0 : LISTEN_OUTBOX_TICK_MS);
  })();
  return listenOutbox.replaying;
}

/**
 * Runs the next replay step after [delay] while a listen this page could send waits, and no timer
 * when none does. A step due at once replaces a slower one already waiting.
 */
async function armListenOutboxTimer(delay) {
  let waiting = false;
  try {
    waiting = Boolean(await (await listenOutboxStore()).next(isListenOutboxRecordDue));
  } catch (_error) {
    waiting = false;
  }
  if (listenOutbox.timer && (!waiting || delay === 0)) {
    clearTimeout(listenOutbox.timer);
    listenOutbox.timer = 0;
  }
  if (waiting && !listenOutbox.timer) {
    listenOutbox.timer = setTimeout(() => {
      listenOutbox.timer = 0;
      void replayListenOutbox();
    }, delay);
  }
}

/** Starts replay for this page: now, and whenever the device reports the network back. */
function initListenOutbox() {
  if (listenOutbox.started) return;
  listenOutbox.started = true;
  void expireFailedListens();
  window.addEventListener?.('online', () => {
    listenOutbox.retry.at = 0;
    void replayListenOutbox();
  });
  void replayListenOutbox();
}
