const assert = require('node:assert/strict');
const test = require('node:test');
const { classifyProfile, resolveMobileGalleryGeometry, createStore } = require('../../music_app/static/js/client-device-preferences.js');

test('phones share one profile; wide mobile tablets keep mobile preferences, not desktop preferences', () => {
  assert.equal(classifyProfile({ viewportWidth: 390 }), 'mobile');
  assert.equal(classifyProfile({ viewportWidth: 1440 }), 'web_desktop');
  assert.equal(classifyProfile({ viewportWidth: 1280, userAgent: 'Android Tablet' }), 'mobile');
  assert.equal(classifyProfile({ viewportWidth: 1024, platform: 'MacIntel', maxTouchPoints: 5 }), 'mobile');
  assert.equal(classifyProfile({ viewportWidth: 1920, clientSurfaceClass: 'tv' }), 'tv');
  // Owner (11-08): after Chrome's device toolbar switches back to the web layout the phone user agent can
  // linger; a wide browser with no touch input is the web layout whatever its user agent or server hint says.
  assert.equal(classifyProfile({ viewportWidth: 1440, userAgent: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) Mobile', maxTouchPoints: 0 }), 'web_desktop');
  assert.equal(classifyProfile({ viewportWidth: 1440, clientSurfaceClass: 'mobile', maxTouchPoints: 0 }), 'web_desktop');
  assert.equal(classifyProfile({ viewportWidth: 1440, userAgent: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) Mobile', maxTouchPoints: 5 }), 'mobile');
  assert.equal(classifyProfile({ viewportWidth: 390, maxTouchPoints: 0 }), 'mobile');
});

test('phone geometry is two or three columns; rows fill the width and covers stay square', () => {
  assert.equal(resolveMobileGalleryGeometry({ availableWidth: 360, viewportWidth: 390, mode: 'cards' }).columns, 3);
  const two = resolveMobileGalleryGeometry({ availableWidth: 360, viewportWidth: 390, columns: 2, mode: 'cards', gap: 14 });
  assert.equal(two.columns, 2);
  assert.equal(two.cardTrackWidth, 173);
  const fractional = resolveMobileGalleryGeometry({
    availableWidth: 366,
    viewportWidth: 390,
    columns: 3,
    mode: 'cards',
    gap: 13,
  });
  assert.equal(fractional.cardTrackWidth, 113);
  assert.equal(fractional.estimatedRowHeight, 221);
  const three = resolveMobileGalleryGeometry({ availableWidth: 360, viewportWidth: 390, columns: 3, mode: 'covers', gap: 14 });
  assert.equal(three.columns, 3);
  assert.equal(three.estimatedRowHeight, three.cardTrackWidth);
  assert.equal(resolveMobileGalleryGeometry({ availableWidth: 360, viewportWidth: 390, columns: 3, mode: 'list' }).columns, 1);
  assert.equal(resolveMobileGalleryGeometry({ availableWidth: 1000, viewportWidth: 1280, mode: 'cards' }), null);
});

function fixture(fetch) {
  const window = { innerWidth: 390, navigator: {}, setTimeout: () => 1, clearTimeout() {}, addEventListener() {} };
  const bootstrap = { account_id: 12, profiles: {
    mobile: { mobileGridColumns: 2, albumOpenMode: 'page' },
    web_desktop: { mobileGridColumns: 3, albumOpenMode: 'modal' },
  } };
  return { window, store: createStore({ window, bootstrap, fetch }) };
}

test('durable preferences are profile-scoped and do not read a previous account localStorage', async () => {
  const writes = [];
  const { store, window } = fixture(async (_url, options) => { writes.push(JSON.parse(options.body)); return { ok: true }; });
  assert.equal(store.getItem('albumhaven.albumOpenMode.v1'), 'page');
  store.write('mobileGridColumns', 3);
  window.innerWidth = 1440;
  assert.equal(store.getItem('albumhaven.albumOpenMode.v1'), 'modal');
  await store.flush();
  assert.deepEqual(writes, [{ profile: 'mobile', changes: { mobileGridColumns: 3 } }]);
  assert.equal(store.syncState, 'saved');
});

test('an unsuccessful save remains unsaved and can be retried without losing the newer value', async () => {
  let fail = true;
  const { store } = fixture(async () => ({ ok: !fail }));
  store.write('mobileGridColumns', 3);
  await store.flush();
  assert.equal(store.syncState, 'unsaved');
  store.write('mobileGridColumns', 2);
  fail = false;
  await store.flush();
  assert.equal(store.read('mobileGridColumns'), 2);
  assert.equal(store.syncState, 'saved');
});

// The phone kept its network while the server was down: `online` never fired, and "Settings have not
// synced" stayed after the server was back.
test('unsaved settings are saved, and the notice goes, once the page hears from the server again', async () => {
  let fail = true;
  const listeners = new Map();
  const window = { innerWidth: 390, navigator: {}, setTimeout: () => 1, clearTimeout() {},
    addEventListener: (name, listener) => listeners.set(name, listener) };
  const store = createStore({ window, fetch: async () => ({ ok: !fail }),
    bootstrap: { account_id: 12, load_failed: true, profiles: {} } });
  assert.equal(store.syncState, 'unavailable');
  store.write('mobileGridColumns', 3);
  await store.flush();
  assert.equal(store.syncState, 'unsaved');

  fail = false;
  listeners.get('album-haven:server-reachable')();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(store.syncState, 'saved');

  // Settings that could not be loaded say so only until the server answers.
  const loadFailed = createStore({ window, fetch: async () => ({ ok: true }),
    bootstrap: { account_id: 12, load_failed: true, profiles: {} } });
  listeners.get('album-haven:server-reachable')();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(loadFailed.syncState, 'saved');
});

test('anonymous contexts never claim an account preference namespace', () => {
  const store = createStore({ bootstrap: {}, window: { innerWidth: 390, navigator: {} } });
  assert.equal(store.handles('albumhaven.albumOpenMode.v1'), false);
  assert.equal(store.write('mobileGridColumns', 3), false);
});


test('bootstrap sync state is visible before a no-op preference action and needs no save', async () => {
  for (const loadFailed of [false, true]) {
    const status = new Map();
    const events = [];
    const requests = [];
    const shell = { artistTreeFolded: false };
    const window = {
      innerWidth: 1440, navigator: {}, addEventListener() {},
      CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } },
      document: {
        documentElement: { setAttribute: (name, value) => status.set(name, value) },
        dispatchEvent: event => events.push(event),
      },
    };
    const store = createStore({
      window,
      bootstrap: { account_id: 42, load_failed: loadFailed, profiles: loadFailed ? {} : {
        web_desktop: { shellLayoutPreferences: shell },
      } },
      fetch: async (...args) => { requests.push(args); return { ok: true }; },
    });
    const expected = loadFailed ? 'unavailable' : 'saved';
    assert.equal(status.get('data-preferences-sync'), expected);
    assert.equal(store.syncState, expected);
    assert.deepEqual(events.map(event => [event.type, event.detail.state]), [
      ['album-haven:preferences-sync', expected],
    ]);
    if (!loadFailed) assert.equal(store.write('shellLayoutPreferences', shell), true);
    await store.flush();
    assert.equal(status.get('data-preferences-sync'), expected);
    assert.equal(events.length, 1, 'Unchanged state needs no duplicate notification');
    assert.equal(requests.length, 0, 'An initial or unchanged preference needs no synthetic save');
  }
});

test('an anonymous store does not publish an account sync status', () => {
  const changes = [];
  createStore({
    bootstrap: {},
    window: { document: { documentElement: { setAttribute: (...args) => changes.push(args) } } },
  });
  assert.deepEqual(changes, []);
});

test('an appearance save targets its edited profile even after the viewport changes', async () => {
  const writes = [];
  const { store, window } = fixture(async (_url, options) => { writes.push(JSON.parse(options.body)); return { ok: true }; });
  window.innerWidth = 1440;
  assert.equal(store.write('playerAppearance', { seekbarMode: 'waveform' }, 'mobile'), true);
  assert.deepEqual(store.read('playerAppearance', null, 'mobile'), { seekbarMode: 'waveform' });
  assert.equal(store.read('playerAppearance', null), null);
  assert.equal(store.write('playerAppearance', {}, 'invalid'), false);
  await store.flush();
  assert.deepEqual(writes, [{ profile: 'mobile', changes: { playerAppearance: { seekbarMode: 'waveform' } } }]);
});

test('each Artist Tree write synchronously replaces prior saved status until its server response completes', async () => {
  const status = new Map();
  const requests = [];
  let acknowledge;
  const window = {
    innerWidth: 1440, navigator: {}, setTimeout: () => 1, clearTimeout() {}, addEventListener() {},
    document: { documentElement: { setAttribute: (name, value) => status.set(name, value) } },
  };
  const shell = { contextualPaneWidthPx: 320, infoDrawerWidthPx: 360, artistTreeFolded: false };
  const store = createStore({
    window,
    bootstrap: { account_id: 42, profiles: { web_desktop: { shellLayoutPreferences: shell } } },
    fetch: async (_url, options) => {
      requests.push(JSON.parse(options.body));
      return new Promise(resolve => { acknowledge = () => resolve({ ok: true }); });
    },
  });
  for (const folded of [true, false]) {
    assert.equal(status.get('data-preferences-sync'), 'saved');
    store.setItem('albumhaven.shellLayoutPreferences.v1', JSON.stringify({ ...shell, artistTreeFolded: folded }));
    assert.equal(status.get('data-preferences-sync'), 'pending');
    const saving = store.flush();
    assert.equal(status.get('data-preferences-sync'), 'pending');
    assert.deepEqual(requests.at(-1), { profile: 'web_desktop', changes: {
      shellLayoutPreferences: { ...shell, artistTreeFolded: folded },
    } });
    acknowledge();
    await saving;
    assert.equal(status.get('data-preferences-sync'), 'saved');
  }
});


test('flush acknowledges its finite profile revisions while preserving newer queued writes', async () => {
  const requests = [], acknowledgements = [];
  let markSecondRequest;
  const secondRequest = new Promise(resolve => { markSecondRequest = resolve; });
  const { store } = fixture((_url, options) => {
    requests.push(JSON.parse(options.body));
    if (requests.length === 2) markSecondRequest('request-started');
    return new Promise(resolve => acknowledgements.push(resolve));
  });
  store.write('albumOpenMode', 'page', 'web_desktop');
  const first = store.flush();
  store.write('playerAppearance', { seekbarMode: 'waveform' }, 'mobile');
  let saved = false;
  const appearanceSave = store.flush().then(result => { saved = result; return result; });
  store.write('albumOpenMode', 'modal', 'web_desktop');
  acknowledgements[0]({ ok: true });
  assert.equal(await Promise.race([secondRequest, appearanceSave.then(() => 'save-acknowledged')]), 'request-started');
  assert.equal(saved, false);
  assert.equal(store.syncState, 'pending');
  assert.deepEqual(requests[1], { profile: 'mobile', changes: { playerAppearance: { seekbarMode: 'waveform' } } });
  acknowledgements[1]({ ok: true });
  await Promise.resolve();
  assert.equal(await first, true);
  assert.equal(await appearanceSave, true);
  assert.equal(requests.length, 2, 'A completed Save must not wait for unrelated future edits');
  assert.equal(store.syncState, 'pending');
  const newerSave = store.flush();
  assert.deepEqual(requests[2], { profile: 'web_desktop', changes: { albumOpenMode: 'modal' } });
  acknowledgements[2]({ ok: true });
  assert.equal(await newerSave, true);
  assert.equal(store.syncState, 'saved');
  assert.equal(store.read('albumOpenMode', null, 'web_desktop'), 'modal');
  assert.deepEqual(store.read('playerAppearance', null, 'mobile'), { seekbarMode: 'waveform' });
});

// Owner (2026-12-05): a server answering slowly at 100% CPU "is not offline". Owner (2026-12-06):
// offline and server unavailable are told apart. Only the device offline speaks of reconnecting and
// waits for the network; a network error while online is the server unavailable, and it, like a
// failed or slow answer, retries by itself after a growing wait.
test('a save the server fails retries by itself; a network error online is the server unavailable; only the device offline waits to reconnect', async () => {
  const timers = [];
  const events = [];
  let answer = async () => ({ ok: false, status: 500 });
  const window = {
    innerWidth: 390, navigator: { onLine: true },
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    clearTimeout() {}, addEventListener() {},
    CustomEvent: function CustomEvent(name, init) { this.name = name; this.detail = init.detail; },
    document: { documentElement: { setAttribute() {} }, dispatchEvent: event => events.push(event.detail) },
  };
  const retryDelays = () => timers.filter(timer => timer.delay >= 5000).map(timer => timer.delay);
  const store = createStore({ window, bootstrap: { account_id: 12, profiles: {} }, fetch: (...args) => answer(...args) });
  store.write('mobileGridColumns', 3);
  await store.flush();
  assert.equal(store.syncState, 'unsaved');
  assert.equal(store.offline, false);
  assert.equal(store.serverUnavailable, false);
  assert.deepEqual(events.at(-1), { state: 'unsaved', offline: false, serverUnavailable: false });
  assert.deepEqual(retryDelays(), [5000], 'one retry, in 5 s');

  timers.at(-1).callback();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(retryDelays(), [5000, 10000], 'the wait grows');

  answer = async () => { throw new TypeError('Failed to fetch'); };
  timers.at(-1).callback();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(store.offline, false);
  assert.equal(store.serverUnavailable, true);
  assert.deepEqual(events.at(-1), { state: 'unsaved', offline: false, serverUnavailable: true });
  assert.deepEqual(retryDelays(), [5000, 10000, 20000], 'the server unavailable retries by itself');

  window.navigator.onLine = false;
  timers.at(-1).callback();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(store.offline, true);
  assert.equal(store.serverUnavailable, false);
  assert.deepEqual(events.at(-1), { state: 'unsaved', offline: true, serverUnavailable: false });
  assert.equal(retryDelays().length, 3, 'offline waits for the network instead');

  window.navigator.onLine = true;
  answer = async () => ({ ok: true });
  assert.equal(await store.flush(), true);
  assert.equal(store.syncState, 'saved');
});

test('failed flush reports failure and retry persists the newer profile edit', async () => {
  const requests = [];
  let rejectRequest;
  const { store } = fixture((_url, options) => {
    requests.push(JSON.parse(options.body));
    if (requests.length === 1) return new Promise((_resolve, reject) => { rejectRequest = reject; });
    return Promise.resolve({ ok: true });
  });
  store.write('playerAppearance', { seekbarMode: 'waveform' }, 'mobile');
  const saving = store.flush();
  store.write('playerAppearance', { seekbarMode: 'thin' }, 'mobile');
  rejectRequest(new Error('offline'));
  assert.equal(await saving, false);
  assert.equal(requests.length, 1, 'A failed request must not create an unbounded retry loop');
  assert.equal(store.syncState, 'unsaved');
  assert.equal(await store.flush(), true);
  assert.deepEqual(requests[1], { profile: 'mobile', changes: { playerAppearance: { seekbarMode: 'thin' } } });
  assert.equal(store.syncState, 'saved');
});

// Owner (2026-12-05 on sandbox1): "Settings have not synced. They will retry when you reconnect." while
// online. Saving a setting online shows no notice; one shows only for a save or load that really failed,
// and only the device offline speaks of reconnecting.
test('the settings sync notice: none for a save online, even a slow one; each real failure says its cause', async () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const vm = require('node:vm');
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../music_app/static/js/runtime/mobile-navigation.js'), 'utf8'), context);
  const notices = [];
  let answer = async () => ({ ok: true });
  const window = {
    innerWidth: 1280, navigator: { onLine: true },
    setTimeout: () => 0, clearTimeout() {}, addEventListener() {},
    CustomEvent: function CustomEvent(name, init) { this.name = name; this.detail = init.detail; },
    document: { documentElement: { setAttribute() {} }, dispatchEvent: event => notices.push(context.preferenceSyncNotice(event.detail)) },
  };
  const store = createStore({ window, bootstrap: { account_id: 12, profiles: {} }, fetch: (...args) => answer(...args) });

  let release;
  answer = () => new Promise(resolve => { release = () => resolve({ ok: true }); });
  store.write('mobileGridColumns', 2);
  const slow = store.flush();
  await new Promise(resolve => setImmediate(resolve));
  release();
  assert.equal(await slow, true);
  assert.deepEqual(notices, ['', '', ''], 'loaded, saving and saved show nothing');

  answer = async () => ({ ok: false, status: 503 });
  store.write('mobileGridColumns', 3);
  await store.flush();
  assert.equal(notices.at(-1), 'Settings have not synced yet. They will retry shortly.');
  answer = async () => { throw new TypeError('Failed to fetch'); };
  await store.flush();
  assert.equal(notices.at(-1), 'Settings have not synced. Can’t reach the server, they will retry when it answers.');
  window.navigator.onLine = false;
  await store.flush();
  assert.equal(notices.at(-1), 'Settings have not synced. You’re offline, they will retry when you reconnect.');
  window.navigator.onLine = true;
  answer = async () => ({ ok: true });
  await store.flush();
  assert.equal(notices.at(-1), '', 'the next save online clears it');

  notices.length = 0;
  createStore({ window, bootstrap: { account_id: 12, profiles: {}, load_failed: true }, fetch: answer });
  assert.deepEqual(notices, ['Settings could not be loaded. Changes you make are still saved.']);
});

// Owner (2026-12-15, sandbox app): a page the Android app opened from its copy kept the Sources of when it was
// kept (New Arrivals alone) after the account had saved all three. Once the server answers, the account's saved
// preferences replace the kept ones; a change still being saved keeps its newer value.
test('refresh replaces a kept page\'s preferences with the account\'s saved ones, keeping unsaved changes', async () => {
  const requests = [];
  let saved = { mobile: { gallerySources: { main_library: true, new_arrivals: true, hoard: true }, mobileGridColumns: 3 } };
  const window = { innerWidth: 390, navigator: {}, setTimeout: () => 1, clearTimeout() {}, addEventListener() {} };
  const store = createStore({
    window,
    bootstrap: { account_id: 12, profiles: {
      mobile: { gallerySources: { main_library: false, new_arrivals: true, hoard: false }, mobileGridColumns: 2 },
    } },
    fetch: async (url, init = {}) => {
      requests.push(`${init.method || 'GET'} ${url}`);
      return { ok: true, redirected: false, json: async () => ({ account_id: 12, profiles: saved, load_failed: false }) };
    },
  });
  assert.equal(await store.refresh(), true);
  assert.deepEqual(requests, ['GET /account/layout-preferences']);
  assert.deepEqual(store.read('gallerySources'), { main_library: true, new_arrivals: true, hoard: true });
  assert.equal(store.read('mobileGridColumns'), 3);
  assert.equal(await store.refresh(), false, 'the same saved preferences change nothing');

  // Another account's answer, or none, changes nothing.
  saved = { mobile: { mobileGridColumns: 1 } };
  const other = createStore({ window, bootstrap: { account_id: 12, profiles: {} },
    fetch: async () => ({ ok: true, redirected: false, json: async () => ({ account_id: 99, profiles: saved }) }) });
  assert.equal(await other.refresh(), false);
  assert.equal(other.read('mobileGridColumns', null), null);
  const failing = createStore({ window, bootstrap: { account_id: 12, profiles: {} }, fetch: async () => { throw new TypeError('offline'); } });
  assert.equal(await failing.refresh(), false);

  // A change made before the answer is not undone by it.
  store.write('mobileGridColumns', 2);
  assert.equal(await store.refresh(), false);
  assert.equal(store.read('mobileGridColumns'), 2);
});

// Request-capture contract (tests/ci/bounded-interactions.json): the copy's server answer reads the saved
// preferences with one keyed GET, whatever their size, and the same answer again sends nothing more.
const { measureInteractionContract, createRequestCapture, jsonResponse } = require('./helpers/request-capture');

test('request capture: a copy hearing from the server reads the saved preferences once, and a repeated answer sends nothing more', async () => {
  await measureInteractionContract('js:client-device-preferences.js#refresh', {
    setup(fields) {
      const kept = {}, saved = {};
      for (let index = 0; index < fields; index += 1) { kept[`field${index}`] = 0; saved[`field${index}`] = index + 1; }
      const capture = createRequestCapture(() => jsonResponse({ account_id: 12, profiles: { mobile: saved } }));
      const window = { innerWidth: 390, navigator: {}, setTimeout: () => 1, clearTimeout() {}, addEventListener() {} };
      return { capture, store: createStore({ window, bootstrap: { account_id: 12, profiles: { mobile: kept } }, fetch: capture.fetch }) };
    },
    async act({ capture, store }, pass) {
      const before = capture.requests.length;
      const changed = await store.refresh();
      assert.equal(changed, pass === 1, 'the first answer applies the saved preferences, a repeat changes nothing');
      return { requests: capture.requests.slice(before).map(({ url, options }) => ({ url, method: options?.method })) };
    },
  });
});
