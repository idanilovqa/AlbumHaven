// The browser storage registry (BROWSER_STORAGE_REGISTRY in runtime/browser-storage-helpers.js):
// every name the web client stores under on the device is declared once with its class, and each
// class's properties hold for the code that writes it. The guard's rule (STORAGE_RULE) rejects
// writes under undeclared or retired names and library API responses kept on the device.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const { STORAGE_RULE, analyzeJavaScriptRepository } = require('../../../scripts/ci/bounded-interaction-discovery.cjs');
const { device } = require('../helpers/listen-outbox-device');

const ROOT = path.join(__dirname, '..', '..', '..');
const JS_DIR = path.join(ROOT, 'music_app', 'static', 'js');
const readScript = file => fs.readFileSync(path.join(JS_DIR, file), 'utf8');

const CLASSES = [
  'preference', 'offline-copy', 'audio-cache', 'log-buffer', 'device-session-state', 'pending-upload-outbox', 'pending-edit-overlay',
];
const AREAS = ['localStorage', 'sessionStorage', 'indexedDB', 'caches'];
// Classes holding records that wait for the server: bounded, keyed by record id, cleared once accepted.
const RECORD_CLASSES = ['pending-upload-outbox', 'pending-edit-overlay'];

function loadRegistry() {
  const context = { window: {} };
  vm.createContext(context);
  vm.runInContext(readScript('runtime/browser-storage-helpers.js'), context);
  return JSON.parse(JSON.stringify(vm.runInContext('BROWSER_STORAGE_REGISTRY', context)));
}

const REGISTRY = loadRegistry();
const label = item => `${item.area} ${item.name ?? `${item.prefix}*`}`;

// The value of `const NAME = <integer>` in [file], or null.
function scriptLimit({ limit, file }) {
  const source = readScript(file);
  const found = [...source.matchAll(new RegExp(`\\bconst ${limit} = (\\d+);`, 'g'))];
  const uses = source.split(limit).length - 1;
  return found.length === 1 && uses > 1 ? Number(found[0][1]) : null;
}

test('every declaration names one class, one area, and one name or prefix, once', () => {
  const seen = new Map();
  for (const item of REGISTRY) {
    assert.ok(CLASSES.includes(item.class), `${label(item)}: class ${item.class} is not one of ${CLASSES.join(', ')}`);
    assert.ok(AREAS.includes(item.area), `${label(item)}: area ${item.area} is not one of ${AREAS.join(', ')}`);
    assert.notEqual(typeof item.name === 'string', typeof item.prefix === 'string', `${label(item)}: declares exactly one of name or prefix`);
    assert.ok(item.name || item.prefix, `${label(item)}: an empty name declares nothing`);
    assert.equal(Array.isArray(item.stores), item.area === 'indexedDB', `${label(item)}: an IndexedDB database, and only one, lists its stores`);
    for (const other of seen.values()) {
      if (other.area !== item.area) continue;
      const covers = (a, b) => (a.prefix ? (b.name ?? b.prefix).startsWith(a.prefix) : a.name === b.name);
      assert.ok(!covers(other, item) && !covers(item, other), `${label(item)} is also declared by ${label(other)}`);
    }
    seen.set(label(item), item);
  }
});

test('every class is declared', () => {
  const classes = new Set(REGISTRY.map(item => item.class));
  for (const name of CLASSES) assert.ok(classes.has(name), `no ${name} declaration`);
});

test('the real code writes every live declaration, never a retired one, and nothing the rule rejects', { timeout: 300_000 }, () => {
  const { hazards, storageWrites } = analyzeJavaScriptRepository(ROOT);
  assert.deepEqual(hazards.filter(hazard => hazard.rule === STORAGE_RULE).map(hazard => `${hazard.operation} at ${hazard.path}:${hazard.line}`), []);
  const written = new Set(storageWrites.map(write => label(write.declaration)));
  for (const item of REGISTRY) {
    assert.equal(written.has(label(item)), !item.retired, `${label(item)}: ${item.retired ? 'a retired name is written' : 'declared but never written'}`);
  }
});

test('device-session-state is bounded, and what names an account goes at sign-out', () => {
  const login = readScript('login.js');
  const signOutKeys = name => JSON.parse(login.match(new RegExp(`const ${name} = (\\[[^\\]]*\\]);`))[1]);
  const cleared = { localStorage: signOutKeys('ACCOUNT_LOCAL_KEYS'), sessionStorage: signOutKeys('ACCOUNT_SESSION_KEYS') };
  for (const item of REGISTRY.filter(entry => entry.class === 'device-session-state')) {
    // A retired prefix names keys earlier versions left, which only the code that replaced them removes.
    if (item.prefix && item.retired) continue;
    assert.ok(['localStorage', 'sessionStorage'].includes(item.area) && item.name, `${label(item)}: device state is one web storage key`);
    assert.ok(['account', 'device'].includes(item.scope), `${label(item)}: scope is account or device`);
    if (item.scope === 'account') assert.ok(cleared[item.area].includes(item.name), `${label(item)}: signing out (login.js) does not remove it`);
    else assert.ok(!cleared[item.area].includes(item.name), `${label(item)}: a device key is not account state`);
    if (!item.retired) assertBound(item, ['one-value', 'one-album-queue']);
  }
});

// A bound is one of [kinds] or { limit, file }: a positive constant that script uses.
function assertBound(item, kinds) {
  if (typeof item.bound === 'object') {
    assert.ok(scriptLimit(item.bound) > 0, `${label(item)}: ${item.bound.limit} is not one positive constant used in ${item.bound.file}`);
  } else {
    assert.ok(kinds.includes(item.bound), `${label(item)}: declares no bound`);
  }
}

test('every preference is bounded: one fixed-shape value, or entries capped by a constant', () => {
  const unbounded = [];
  for (const item of REGISTRY.filter(entry => entry.class === 'preference' && !entry.retired)) {
    try {
      assertBound(item, ['one-value']);
    } catch (error) {
      unbounded.push(error.message);
    }
  }
  assert.deepEqual(unbounded, []);
});

// ---- Record stores: bounded, keyed by record id, cleared once the server accepts the record ----

/**
 * Asserts the three record properties through [store]: { put(id), accept(id), ids() } over the real
 * code (or a seeded store), with [limit] the bound the store declares. A store with `fill(count)`
 * starts full, as an earlier page left it, instead of taking [limit] writes one by one.
 */
async function assertRecordStore(store, limit, name) {
  await store.put('first');
  await store.put('second');
  assert.deepEqual((await store.ids()).sort(), ['first', 'second'], `${name}: each record is kept under its own id`);
  await store.accept('first');
  assert.deepEqual(await store.ids(), ['second'], `${name}: an accepted record is not cleared`);
  if (store.fill) await store.fill(limit);
  else for (let count = 0; count < limit; count += 1) await store.put(`record-${count}`);
  for (let count = 0; count < 5; count += 1) await store.put(`over-${count}`);
  const kept = (await store.ids()).length;
  assert.ok(kept <= limit, `${name}: keeps ${kept} records, more than its bound of ${limit}`);
}

const LISTEN_DEVICE = '11111111-1111-4111-8111-111111111111';

/** The real listen outbox on a device with (or without) IndexedDB, driven by record id. */
function listenOutboxStore({ indexedDb }) {
  const phone = device({ indexedDb });
  const context = {
    indexedDB: phone.indexedDB,
    localStorage: phone.localStorage,
    getLocalStorageItem: key => phone.localStorage.getItem(key),
    setLocalStorageItem: (key, value) => phone.localStorage.setItem(key, value),
    console: { ...console, warn: () => {} },
  };
  vm.createContext(context);
  vm.runInContext(readScript('runtime/player-listen-outbox.js'), context);
  phone.localStorage.setItem('album-haven-listen-owner', 'owner-a');
  let started = 1795000000;
  const payload = id => ({ device_id: LISTEN_DEVICE, session_id: id, sequence: 1, started_at_unix: started++ });
  const stored = () => (indexedDb ? phone.indexedDB.records()
    : Object.values(JSON.parse(phone.localStorage.getItem('album-haven-listen-outbox') || '{}')));
  return {
    put: id => context.storeListenCompletion(payload(id)),
    fill(count) {
      const records = Array.from({ length: count }, (_, index) => {
        const filled = payload(`filled-${index}`);
        return { key: `${LISTEN_DEVICE}:${filled.session_id}`, owner: 'owner-a', startedAtUnix: filled.started_at_unix,
          sequence: 1, failed: false, payload: filled };
      });
      if (indexedDb) return phone.indexedDB.seed(records);
      const kept = JSON.parse(phone.localStorage.getItem('album-haven-listen-outbox') || '{}');
      records.forEach((record) => { kept[record.key] = record; });
      return phone.localStorage.setItem('album-haven-listen-outbox', JSON.stringify(kept));
    },
    // What the outbox does once the server stored the listen, live or replayed.
    accept: id => context.forgetListenCompletion(payload(id)),
    async ids() {
      return stored().map((record) => {
        assert.equal(record.key, `${LISTEN_DEVICE}:${record.payload.session_id}`, 'a listen record is keyed by its listen');
        return record.payload.session_id;
      });
    },
  };
}

/** The real pending tag edits (runtime/pending-tag-edits.js): a save is accepted once the server says it completed. */
function pendingTagEditStore() {
  const storage = new Map();
  const timers = [];
  const accepted = new Set();
  const context = {
    console: { ...console, warn: () => {} },
    CustomEvent: class { constructor(type, init) { this.detail = init.detail; } },
    window: { dispatchEvent() {} },
    getLocalStorageItem: (key, fallback) => (storage.has(key) ? storage.get(key) : fallback),
    setLocalStorageItem: (key, value) => storage.set(key, value),
    setTimeout: (run) => timers.push(run),
    clearTimeout() {},
    showRepairAlert() {},
    showToast() {},
    fetch: async (_url, options) => {
      const { ids } = JSON.parse(options.body);
      const requests = Object.fromEntries(ids.map(id => [id, { found: true, status: accepted.has(id) ? 'completed' : 'running' }]));
      return { ok: true, status: 200, json: async () => ({ ok: true, requests }) };
    },
  };
  vm.createContext(context);
  vm.runInContext(readScript('runtime/pending-tag-edits.js'), context);
  const edits = context.window.AlbumHavenPendingTagEdits;
  return {
    put: id => edits.add({ id, payload: { updates: { [`${id}.flac`]: { year: '2001' } } }, album: { name: id } }),
    async accept(id) {
      accepted.add(id);
      const check = timers.pop();
      timers.length = 0;
      check();
      // The check runs on its own (`void run()`): let its requests settle.
      for (let turn = 0; turn < 5; turn += 1) await new Promise(setImmediate);
    },
    ids: async () => JSON.parse(storage.get('albumHaven.pendingTagEdits') || '[]').map(entry => entry.id),
  };
}

/** The real saves in progress (runtime/save-fold-decisions.js): a save is over once its answer arrives. */
function savingTagEditStore() {
  const storage = new Map();
  const context = {
    console, setTimeout, clearTimeout,
    state: { status: { inventory_mutation_revision: 1 }, view: {} },
    getLocalStorageItem: (key, fallback) => storage.get(key) ?? fallback,
    setLocalStorageItem: (key, value) => storage.set(key, value),
    fetch: () => Promise.resolve({ ok: true, json: async () => ({ ok: true, albums: [] }) }),
    collectVisibleAlbumsUnique: () => [],
    getAlbumTrackPaths: () => new Set(),
    showRepairAlert() {}, renderView() {},
  };
  vm.createContext(context);
  vm.runInContext(`${readScript('runtime/save-fold-decisions.js')}
globalThis.saveFolds = saveFoldDecisions;`, context);
  const saves = new Map();
  // Each save is named by the album it edited; the id it is stored under is its own.
  const stored = () => JSON.parse(storage.get('albumHaven.savingTagEdits') || '[]');
  return {
    put(name) {
      saves.set(name, context.saveFolds.start({ album: { name, tracks: [] }, updates: {}, stillOwns: () => true, render() {} }));
      const ids = stored().filter(save => save.album.name === name).map(save => save.id);
      assert.equal(new Set(ids).size, ids.length, 'a save is kept once under its own id');
    },
    accept: name => saves.get(name).finish(),
    ids: async () => stored().map(save => save.album.name),
  };
}

const RECORD_STORES = new Map([
  ['indexedDB album-haven-listen-outbox', () => listenOutboxStore({ indexedDb: true })],
  ['localStorage album-haven-listen-outbox', () => listenOutboxStore({ indexedDb: false })],
  ['localStorage albumHaven.pendingTagEdits', pendingTagEditStore],
  ['localStorage albumHaven.savingTagEdits', savingTagEditStore],
]);

for (const recordClass of RECORD_CLASSES) {
  test(`${recordClass}: every record store is bounded, keyed by record id, and cleared once accepted`, async () => {
    for (const item of REGISTRY.filter(entry => entry.class === recordClass)) {
      if (!item.records) {
        assert.equal(item.bound, 'one-value', `${label(item)}: a store beside the records holds one value`);
        continue;
      }
      assert.ok(RECORD_STORES.has(label(item)), `${label(item)}: no driver runs its real code here`);
      const limit = typeof item.bound === 'object' ? scriptLimit(item.bound) : null;
      assert.ok(limit > 0, `${label(item)}: declares no bound, and its code keeps every record until the server accepts it`);
      await assertRecordStore(RECORD_STORES.get(label(item))(), limit, label(item));
    }
  });
}

// A seeded store shows the record assertions catch each failure.
function seededEditStore({ limit = 3, keyedById = true, clearedOnCommit = true, bounded = true } = {}) {
  const kept = new Map();
  let position = 0;
  return {
    async put(id) {
      kept.set(keyedById ? id : `edit-${position++}`, { id });
      if (bounded && kept.size > limit) kept.delete(kept.keys().next().value);
    },
    async accept(id) {
      if (clearedOnCommit) kept.delete(keyedById ? id : [...kept].find(([, edit]) => edit.id === id)?.[0]);
    },
    async ids() { return [...kept.keys()]; },
  };
}

test('pending-edit-overlay: the record assertions accept a sound seeded store and reject each defect', async () => {
  await assertRecordStore(seededEditStore(), 3, 'seeded pending edits');
  await assert.rejects(() => assertRecordStore(seededEditStore({ bounded: false }), 3, 'unbounded'), /more than its bound/);
  await assert.rejects(() => assertRecordStore(seededEditStore({ keyedById: false }), 3, 'unkeyed'), /under its own id/);
  await assert.rejects(() => assertRecordStore(seededEditStore({ clearedOnCommit: false }), 3, 'kept'), /accepted record is not cleared/);
});
