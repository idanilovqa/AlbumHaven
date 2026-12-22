const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'playback-ownership-helpers.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
const trackSourcePath = path.join(path.dirname(helperPath), 'player-track-source.js');
const trackSourceSource = fs.readFileSync(trackSourcePath, 'utf8');
const protocolFixture = JSON.parse(fs.readFileSync(path.join(
  __dirname, '..', '..', 'fixtures', 'playback-protocol-v1.json',
), 'utf8'));

function loadHelper(overrides = {}) {
  const stopStreamingPlaybackCalls = [];
  const context = {
    state: {
      player: {
        current: null,
        ownership: {
          tabId: 'local-tab',
          lockStatus: 'unlocked',
          blockedReason: '',
          mirroredTrack: null,
          activeClaim: null,
          channel: null,
          heartbeatTimer: 0,
          initialized: true,
        },
      },
    },
    window: {},
    Blob,
    AbortController,
    getLocalStorageItem: () => '',
    setLocalStorageItem: () => true,
    updatePlayerUi: () => {},
    stopStreamingPlayback: (reason) => {
      stopStreamingPlaybackCalls.push(reason);
    },
    clearInterval: () => {},
    clearTimeout: () => {},
    setInterval: () => 0,
    setTimeout: () => 0,
    showToast: () => {},
    performance,
    console,
  };
  Object.assign(context, overrides);
  vm.createContext(context);
  vm.runInContext(trackSourceSource, context, { filename: trackSourcePath });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { context, stopStreamingPlaybackCalls };
}

function deferred() {
  let resolve;
  const promise = new Promise((nextResolve) => { resolve = nextResolve; });
  return { promise, resolve };
}

function jsonResponse(payload, options = {}) {
  return {
    ok: options.ok !== false,
    status: options.status || (options.ok === false ? 409 : 200),
    json: async () => payload,
  };
}

const localTrack = {
  src: '/track?path=local.flac',
  path: 'C:/Music/local.flac',
  title: 'Local Track',
  artist: 'Local Artist',
  album: 'Local Album',
  coverRef: '',
};

function activeOwnershipState() {
  return {
    player: {
      current: localTrack,
      ownership: {
        tabId: 'departing-client',
        lockStatus: 'unlocked',
        blockedReason: '',
        mirroredTrack: null,
        activeClaim: {
          claimToken: 'departing-claim',
          leaseDeadline: Infinity,
          track: { playbackRef: 'departing-ref' },
        },
        channel: null,
        heartbeatTimer: 0,
        initialized: true,
      },
    },
  };
}

test('a claim retry waiting out its 2 s runs at once when the server is back, and only once', () => {
  const timers = [];
  const cleared = [];
  const { context } = loadHelper({
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    clearTimeout: (id) => cleared.push(id),
  });
  let runs = 0;
  context.scheduleUnansweredPlaybackClaimRetry(() => { runs += 1; });
  assert.equal(timers.at(-1).delay, 2000);

  assert.equal(context.retryUnansweredPlaybackClaimNow(), true);
  assert.equal(runs, 1);
  assert.ok(cleared.includes(1), 'its timer no longer fires');
  assert.equal(context.retryUnansweredPlaybackClaimNow(), false, 'nothing waits any more');
  assert.equal(runs, 1);
});

// Play right after a page load gave 409 and no sound while the previous page's
// lease ran; its unload beacon had been dropped. The tab's identity now carries over in sessionStorage.
function sameTabHarness({ refuseInherited = false, record } = {}) {
  const storage = new Map([['albumhaven.playbackSameTab.v1', JSON.stringify(record)]]);
  const puts = [];
  const { context } = loadHelper({
    state: { player: { current: null, ownership: { tabId: '', lockStatus: 'unlocked', blockedReason: '',
      mirroredTrack: null, activeClaim: null, channel: null, heartbeatTimer: 0, initialized: true } } },
    crypto: require('node:crypto').webcrypto,
    window: { crypto: require('node:crypto').webcrypto },
    getSessionStorageItem: key => storage.get(key) || '',
    setSessionStorageItem: (key, value) => { storage.set(key, value); return true; },
    removeSessionStorageItem: key => storage.delete(key),
    fetch: async (url, options) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') {
        return jsonResponse({ ...protocolFixture.valid.refsResponse, expiresAt: '2099-10-24T00:00:00Z',
          tracks: [{ ...protocolFixture.valid.refsResponse.tracks[0], clientKey: body.tracks[0].clientKey }] });
      }
      if (options.method === 'PUT') {
        puts.push(body);
        if (refuseInherited && body.claimToken === record.claimToken) return jsonResponse({ ok: false }, { ok: false, status: 409 });
        return jsonResponse({ ...protocolFixture.valid.claimResponse, expiresAt: '2099-10-23T23:00:30Z' });
      }
      return jsonResponse({ protocol: 1, ok: true });
    },
  });
  return { context, storage, puts };
}
const sameTabRecord = { clientId: '7d0f6a52-3a61-4c9e-9d55-0c3b2b7e8a11', claimToken: 'A'.repeat(43) };

test('the next page of a tab renews the claim its previous page held, under the same identity, with no fresh acquire', async () => {
  const { context, storage, puts } = sameTabHarness({ record: sameTabRecord });
  assert.equal(storage.has('albumhaven.playbackSameTab.v1'), false, 'taken at load, so a duplicated tab cannot share it');

  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  assert.equal(puts.length, 1);
  assert.equal(puts[0].clientId, sameTabRecord.clientId);
  assert.equal(puts[0].claimToken, sameTabRecord.claimToken);
  assert.equal(context.state.player.ownership.activeClaim?.claimToken, protocolFixture.valid.claimResponse.claimToken);
});

test('a refused same-tab renewal leaves the page a new client that asks afresh at once', async () => {
  const { context, puts } = sameTabHarness({ refuseInherited: true, record: sameTabRecord });

  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  assert.equal(puts.length, 2);
  assert.equal(puts[1].claimToken, null);
  assert.notEqual(puts[1].clientId, sameTabRecord.clientId, 'another client played since: this page is new');
});

test('a page hands its claim to the next page of its tab only while it holds one', () => {
  const storage = new Map();
  const { context } = loadHelper({
    getSessionStorageItem: key => storage.get(key) || '',
    setSessionStorageItem: (key, value) => { storage.set(key, value); return true; },
    removeSessionStorageItem: key => storage.delete(key),
  });
  assert.equal(context.keepPlaybackClaimForThisTab(), false);
  context.state.player.ownership.activeClaim = { claimToken: 'B'.repeat(43) };
  assert.equal(context.keepPlaybackClaimForThisTab(), true);
  assert.deepEqual(JSON.parse(storage.get('albumhaven.playbackSameTab.v1')), { clientId: 'local-tab', claimToken: 'B'.repeat(43) });
});

// The server tells a live holder from a browser that closed without a word by
// its renewals, so a playing tab renews every 4 s; a tab without a claim still reads the shared state
// only every 10 s.
test('a playing tab renews every 4 s, and a tab without a claim reads the shared state every 10 s', () => {
  let heartbeat = null;
  let delay = 0;
  let now = 50_000;
  const requests = [];
  const { context } = loadHelper({
    performance: { now: () => now },
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 5 }),
    setInterval: (callback, ms) => { heartbeat = callback; delay = ms; return 9; },
    fetch: async (url, options = {}) => {
      requests.push(options.method || 'GET');
      return jsonResponse({ protocol: 1, is_playing_here: false, is_playing_elsewhere: false });
    },
  });
  context.startPlaybackOwnershipHeartbeat();
  assert.equal(delay, 4000);

  heartbeat();
  now += 4000;
  heartbeat();
  now += 4000;
  heartbeat();
  assert.equal(requests.filter((method) => method === 'GET').length, 1, 'no claim: one read in 8 s');
  now += 4000;
  heartbeat();
  assert.equal(requests.filter((method) => method === 'GET').length, 2, 'and the next one after 10 s');

  let renewals = 0;
  context.refreshPlaybackOwnershipClaim = () => { renewals += 1; return Promise.resolve(true); };
  context.state.player.ownership.activeClaim = { claimToken: 'C'.repeat(43), leaseDeadline: Number.POSITIVE_INFINITY };
  heartbeat();
  heartbeat();
  assert.equal(renewals, 2, 'holding playback: a renewal on every 4 s tick');
});

// A page closed within the pause hold sent nothing: its paused claim held every other device off for minutes.
test('a page leaving paused on the claim its pause keeps gives that claim back once, as it goes', () => {
  const requests = [];
  let beacons = 0;
  const state = activeOwnershipState();
  state.player.ownership.pausedAtMs = 1;
  const { context } = loadHelper({
    state,
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false, currentTime: 19 }),
    navigator: { sendBeacon: () => { beacons += 1; return true; } },
    fetch: (url, options = {}) => {
      requests.push({ url, method: options.method, keepalive: options.keepalive, body: JSON.parse(options.body) });
      return new Promise(() => {});
    },
  });

  assert.equal(context.stagePlaybackOwnershipHandoff(null), false, 'nothing is handed on');
  assert.equal(context.stagePlaybackOwnershipHandoff(null), false);

  assert.deepEqual(requests, [{ url: '/playback/state', method: 'DELETE', keepalive: true,
    body: { protocol: 1, clientId: 'departing-client', claimToken: 'departing-claim' } }]);
  assert.equal(beacons, 0);
  assert.equal(context.state.player.ownership.activeClaim, null, 'back from the page cache it holds no claim');
});

test('a page leaving paused without a claim of its own sends nothing', () => {
  const requests = [];
  const { context } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false, currentTime: 19 }),
    navigator: { sendBeacon: () => { requests.push('beacon'); return true; } },
    fetch: (url) => { requests.push(url); return new Promise(() => {}); },
  });

  assert.equal(context.stagePlaybackOwnershipHandoff(null), false);
  assert.deepEqual(requests, []);
});

test('rejected handoff beacon removes the unusable session envelope', () => {
  const storage = new Map();
  const removed = [];
  let beacons = 0;
  const { context } = loadHelper({
    state: activeOwnershipState(),
    crypto: require('node:crypto').webcrypto,
    window: { crypto: require('node:crypto').webcrypto },
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false }),
    getSessionStorageItem: key => storage.get(key) || '',
    setSessionStorageItem: (key, value) => { storage.set(key, value); return true; },
    removeSessionStorageItem: key => {
      if (storage.has(key)) removed.push(key);
      storage.delete(key);
    },
    navigator: { sendBeacon: () => { beacons += 1; return false; } },
  });

  assert.equal(context.stagePlaybackOwnershipHandoff(null), false);
  assert.equal(beacons, 1);
  assert.equal(storage.size, 0);
  assert.deepEqual(removed, ['albumhaven.playbackHandoff.v1']);
  assert.equal(context.stagePlaybackOwnershipHandoff(null), false);
  assert.equal(beacons, 1, 'one lifecycle cannot emit another handoff after a rejected beacon');
});

for (const failureMode of ['beacon', 'storage']) {
  test(`BFCache ${failureMode} failure renews the retained live claim without a null acquire`, async () => {
    const storage = new Map();
    const requests = [];
    let beacons = 0;
    const { context } = loadHelper({
      state: activeOwnershipState(),
      crypto: require('node:crypto').webcrypto,
      window: { crypto: require('node:crypto').webcrypto },
      getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 19 }),
      getSessionStorageItem: key => storage.get(key) || '',
      setSessionStorageItem: (key, value) => {
        if (failureMode === 'storage') return false;
        storage.set(key, value);
        return true;
      },
      removeSessionStorageItem: key => storage.delete(key),
      navigator: { sendBeacon: () => { beacons += 1; return false; } },
      fetch: async (url, options = {}) => {
        const body = JSON.parse(options.body);
        requests.push({ url, body });
        if (url === '/playback/refs') return jsonResponse({ protocol: 1,
          tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'retained-ref' }] });
        return jsonResponse({ protocol: 1, claimToken: body.claimToken,
          expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000, playbackState: { is_playing_here: true } });
      },
    });

    assert.equal(context.stagePlaybackOwnershipHandoff(null), false);
    assert.equal(beacons, failureMode === 'beacon' ? 1 : 0);
    assert.equal(storage.size, 0);
    assert.equal(await context.restorePlaybackOwnershipFromPageCache({
      paused: false, ended: false, currentTime: 19,
    }), true);

    const renewal = requests.find(({ url }) => url === '/playback/state');
    assert.ok(renewal);
    assert.equal(renewal.body.clientId, 'departing-client');
    assert.equal(renewal.body.claimToken, 'departing-claim');
    assert.equal(Object.prototype.hasOwnProperty.call(renewal.body, 'handoff'), false);
    assert.equal(requests.filter(({ url }) => url === '/playback/state').length, 1);
  });
}

test('expired handoff renews the still-live retained claim without a null acquire', async () => {
  const startedAt = Date.parse('2026-10-25T12:00:00Z');
  let now = startedAt;
  const storage = new Map();
  const requests = [];
  const state = activeOwnershipState();
  state.player.ownership.activeClaim.leaseDeadline = 30_000;
  const { context } = loadHelper({
    Date: class extends Date { static now() { return now; } },
    performance: { now: () => now - startedAt },
    state,
    crypto: require('node:crypto').webcrypto,
    window: { crypto: require('node:crypto').webcrypto },
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 19 }),
    getSessionStorageItem: key => storage.get(key) || '',
    setSessionStorageItem: (key, value) => { storage.set(key, value); return true; },
    removeSessionStorageItem: key => storage.delete(key),
    navigator: { sendBeacon: () => true },
    fetch: async (url, options = {}) => {
      const body = JSON.parse(options.body);
      requests.push({ url, body });
      if (url === '/playback/refs') return jsonResponse({ protocol: 1,
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'retained-ref' }] });
      return jsonResponse({ protocol: 1, claimToken: body.claimToken,
        expiresAt: new Date(now + 30_000).toISOString(), leaseMs: 30_000, playbackState: { is_playing_here: true } });
    },
  });

  assert.equal(context.stagePlaybackOwnershipHandoff(null), true);
  now = startedAt + 16_000;
  assert.equal(await context.restorePlaybackOwnershipFromPageCache({
    paused: false, ended: false, currentTime: 19,
  }), true);
  const renewal = requests.find(({ url }) => url === '/playback/state');
  assert.ok(renewal);
  assert.equal(renewal.body.clientId, 'departing-client');
  assert.equal(renewal.body.claimToken, 'departing-claim');
  assert.equal(Object.prototype.hasOwnProperty.call(renewal.body, 'handoff'), false);
  assert.equal(requests.filter(({ url }) => url === '/playback/state').length, 1);
});

for (const snapshot of [
  { paused: true, ended: false, currentTime: 19 },
  { paused: false, ended: true, currentTime: 19 },
]) {
  test(`BFCache fallback rejects a ${snapshot.paused ? 'paused' : 'ended'} saved snapshot`, async () => {
    let requests = 0;
    const { context } = loadHelper({
      state: activeOwnershipState(),
      getSessionStorageItem: () => '',
      removeSessionStorageItem: () => {},
      fetch: async () => { requests += 1; return jsonResponse({ protocol: 1 }); },
    });

    assert.equal(await context.restorePlaybackOwnershipFromPageCache(snapshot), false);
    assert.equal(requests, 0);
  });
}

test('BFCache fallback rejects an expired retained claim without acquiring anonymously', async () => {
  const state = activeOwnershipState();
  state.player.ownership.activeClaim.leaseDeadline = 30_000;
  let requests = 0;
  const { context } = loadHelper({
    performance: { now: () => 30_001 },
    state,
    getSessionStorageItem: () => '',
    removeSessionStorageItem: () => {},
    fetch: async () => { requests += 1; return jsonResponse({ protocol: 1 }); },
  });

  assert.equal(await context.restorePlaybackOwnershipFromPageCache({
    paused: false, ended: false, currentTime: 19,
  }), false);
  assert.equal(requests, 0);
  assert.equal(context.holdsPlaybackClaim(), false, 'a claim it may have given away never sounds first');
});

test('new document restore rejects a malformed envelope without retained ownership', async () => {
  let requests = 0;
  const { context } = loadHelper({
    state: { player: { current: localTrack, ownership: { tabId: '', activeClaim: null, initialized: true } } },
    getSessionStorageItem: () => '{not-json',
    removeSessionStorageItem: () => {},
    fetch: async () => { requests += 1; return jsonResponse({ protocol: 1 }); },
  });

  assert.equal(await context.restorePlaybackOwnershipFromPageCache({
    paused: false, ended: false, currentTime: 19,
  }), false);
  assert.equal(requests, 0);
});

test('BFCache fallback fails closed when retained claim renewal is rejected', async () => {
  const requests = [];
  const { context } = loadHelper({
    state: activeOwnershipState(),
    getSessionStorageItem: () => '',
    removeSessionStorageItem: () => {},
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push({ url, body });
      if (!body) return jsonResponse({ protocol: 1, is_playing_here: false, is_playing_elsewhere: false });
      if (url === '/playback/refs') return jsonResponse({ protocol: 1,
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'retained-ref' }] });
      return jsonResponse({ error: 'claim expired' }, { ok: false, status: 409 });
    },
  });

  assert.equal(await context.restorePlaybackOwnershipFromPageCache({
    paused: false, ended: false, currentTime: 19,
  }), false);
  const renewal = requests.find(({ url }) => url === '/playback/state');
  assert.ok(renewal);
  assert.equal(renewal.body.claimToken, 'departing-claim');
  assert.equal(Object.prototype.hasOwnProperty.call(renewal.body, 'handoff'), false);
  assert.equal(requests.filter(({ url }) => url === '/playback/state').length, 1);
});

test('BFCache valid handoff ignores the retained heartbeat until consume completes', async () => {
  const envelope = {
    id: '12345678-1234-4123-8123-123456789abc',
    token: 'H'.repeat(43),
    expiresAt: '2099-10-23T23:00:15Z',
  };
  const pendingConsume = deferred();
  const requests = [];
  let heartbeat = null;
  let storageReads = 0;
  const { context } = loadHelper({
    state: activeOwnershipState(),
    crypto: require('node:crypto').webcrypto,
    window: { crypto: { randomUUID: () => 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa' } },
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 19 }),
    getSessionStorageItem: () => (++storageReads === 1 ? '' : JSON.stringify(envelope)),
    removeSessionStorageItem: () => {},
    setInterval: (callback) => { heartbeat = callback; return 17; },
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push({ url, method: options.method, body });
      if (url === '/playback/refs') return jsonResponse({ protocol: 1,
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'handoff-ref' }] });
      if (options.method === 'PUT') {
        await pendingConsume.promise;
        return jsonResponse({ protocol: 1, claimToken: body.claimToken,
          expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000, playbackState: { is_playing_here: true } });
      }
      if (options.method === 'GET') return jsonResponse({ protocol: 1,
        is_playing_here: false, is_playing_elsewhere: true, track: localTrack });
      return jsonResponse({ protocol: 1 });
    },
  });
  context.startPlaybackOwnershipHeartbeat();

  const recovery = context.restorePlaybackOwnershipFromPageCache({
    paused: false, ended: false, currentTime: 19,
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(typeof heartbeat, 'function');
  heartbeat();
  await new Promise((resolve) => setImmediate(resolve));
  pendingConsume.resolve();

  assert.equal(await recovery, true);
  assert.equal(requests.filter(({ method }) => method === 'GET').length, 0,
    'the departing-client heartbeat cannot reject the fresh handoff client as another owner');
  assert.equal(context.isActivePlaybackOwner(), true);
  assert.equal(context.getPlaybackOwnershipState().tabId, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa');
  assert.equal(context.getPlaybackOwnershipState().heartbeatTimer, 17,
    'the retained heartbeat remains armed after recovery');
});

test('BFCache retained-claim fallback defers its heartbeat until the exact renewal completes', async () => {
  const pendingRenewal = deferred();
  const puts = [];
  let heartbeat = null;
  const { context } = loadHelper({
    state: activeOwnershipState(),
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 19 }),
    getSessionStorageItem: () => '',
    removeSessionStorageItem: () => {},
    setInterval: (callback) => { heartbeat = callback; return 23; },
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') return jsonResponse({ protocol: 1,
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'retained-ref' }] });
      if (url === '/playback/state' && options.method === 'PUT') {
        puts.push(body);
        if (puts.length === 1) await pendingRenewal.promise;
        return jsonResponse({ protocol: 1, claimToken: body.claimToken,
          expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000, playbackState: { is_playing_here: true } });
      }
      return jsonResponse({ protocol: 1, is_playing_here: true, is_playing_elsewhere: false });
    },
  });
  context.startPlaybackOwnershipHeartbeat();

  const recovery = context.restorePlaybackOwnershipFromPageCache({
    paused: false, ended: false, currentTime: 19,
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(typeof heartbeat, 'function');
  heartbeat();
  await new Promise((resolve) => setImmediate(resolve));
  pendingRenewal.resolve();

  assert.equal(await recovery, true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(puts.length, 1, 'the mid-recovery heartbeat cannot enqueue a second renewal');
  assert.equal(puts[0].clientId, 'departing-client');
  assert.equal(puts[0].claimToken, 'departing-claim');
  assert.equal(Object.prototype.hasOwnProperty.call(puts[0], 'handoff'), false);
  assert.equal(context.isActivePlaybackOwner(), true);
  assert.equal(context.getPlaybackOwnershipState().heartbeatTimer, 23);

  heartbeat();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(puts.length, 2, 'the retained heartbeat resumes ordinary renewal after recovery');
});

test('handoff retry reuses the same fresh runtime pair', async () => {
  const now = Date.parse('2026-10-25T12:00:00Z');
  const envelope = { id: '12345678-1234-4123-8123-123456789abc',
    token: 'A'.repeat(43), expiresAt: new Date(now + 15_000).toISOString() };
  const puts = [];
  const storageEvents = [];
  const { context } = loadHelper({
    Date: class extends Date { static now() { return now; } },
    crypto: require('node:crypto').webcrypto,
    window: { crypto: { randomUUID: () => 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa' } },
    state: { player: { current: null, ownership: { tabId: '', initialized: true } } },
    getSessionStorageItem: (key) => {
      if (key !== 'albumhaven.playbackHandoff.v1') return '';
      storageEvents.push('get');
      return JSON.stringify(envelope);
    },
    removeSessionStorageItem: (key) => { if (key === 'albumhaven.playbackHandoff.v1') storageEvents.push('remove'); },
    setTimeout: (callback, delay) => { if (delay === 100) callback(); return delay; },
    fetch: async (url, options = {}) => {
      const body = JSON.parse(options.body);
      if (url === '/playback/refs') return jsonResponse({ protocol: 1,
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'handoff-ref' }] });
      puts.push(body);
      if (puts.length === 1) return jsonResponse({ error: 'not staged yet' }, { ok: false, status: 409 });
      return jsonResponse({ protocol: 1, claimToken: body.claimToken,
        expiresAt: new Date(now + 30_000).toISOString(), leaseMs: 30_000, playbackState: { is_playing_here: true } });
    },
  });

  assert.deepEqual(storageEvents, ['get', 'remove'], 'the envelope is recovered before restore starts');
  assert.equal(await context.canRestoreActivePlayback({ track: localTrack }), true);
  assert.equal(puts.length, 2);
  assert.equal(puts[0].clientId, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa');
  assert.equal(puts[0].claimToken.length, 43);
  assert.deepEqual(puts[1], puts[0]);
  assert.deepEqual(puts[0].handoff, { id: envelope.id, token: envelope.token });
});

test('lost committed consume response retries the exact runtime pair', async () => {
  const now = Date.parse('2026-10-25T12:00:00Z');
  const envelope = { id: '12345678-1234-4123-8123-123456789abc',
    token: 'C'.repeat(43), expiresAt: new Date(now + 15_000).toISOString() };
  const puts = [];
  let committed = false;
  const { context } = loadHelper({
    Date: class extends Date { static now() { return now; } },
    crypto: require('node:crypto').webcrypto,
    window: { crypto: { randomUUID: () => 'cccccccc-cccc-4ccc-8ccc-cccccccccccc' } },
    state: { player: { current: null, ownership: { tabId: '', initialized: true } } },
    getSessionStorageItem: () => JSON.stringify(envelope),
    removeSessionStorageItem: () => {},
    setTimeout: (callback, delay) => { if (delay === 100) callback(); return delay; },
    fetch: async (url, options = {}) => {
      const body = JSON.parse(options.body);
      if (url === '/playback/refs') return jsonResponse({ protocol: 1,
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'handoff-ref' }] });
      puts.push(body);
      if (!committed) {
        committed = true;
        throw new Error('response lost after commit');
      }
      return jsonResponse({ protocol: 1, claimToken: body.claimToken,
        expiresAt: new Date(now + 30_000).toISOString(), leaseMs: 30_000, playbackState: { is_playing_here: true } });
    },
  });

  assert.equal(await context.canRestoreActivePlayback({ track: localTrack }), true);
  assert.equal(puts.length, 2);
  assert.deepEqual(puts[1], puts[0]);
  assert.equal(puts[0].clientId, 'cccccccc-cccc-4ccc-8ccc-cccccccccccc');
  assert.equal(puts[0].claimToken.length, 43);
  assert.deepEqual(puts[0].handoff, { id: envelope.id, token: envelope.token });
});

test('copied handoff envelope has one winner and bounded loser with fresh document credentials', async () => {
  const baseNow = Date.parse('2026-10-25T12:00:00Z');
  const envelope = { id: '12345678-1234-4123-8123-123456789abc',
    token: 'B'.repeat(43), expiresAt: new Date(baseNow + 500).toISOString() };
  let acceptedRuntimeClaim = '';
  const attempts = [];

  async function restoreCopy(clientId) {
    let now = baseNow;
    let storageReads = 0;
    const { context } = loadHelper({
      Date: class extends Date { static now() { return now; } },
      crypto: require('node:crypto').webcrypto,
      window: { crypto: { randomUUID: () => clientId } },
      state: { player: { current: localTrack, ownership: { tabId: '', initialized: true } } },
      getSessionStorageItem: () => (++storageReads === 1 ? '' : JSON.stringify(envelope)),
      removeSessionStorageItem: () => {},
      setTimeout: (callback, delay) => {
        if (delay <= 100) { now += 500; callback(); }
        return delay;
      },
      fetch: async (url, options = {}) => {
        const body = options.body ? JSON.parse(options.body) : null;
        if (!body) return jsonResponse({ protocol: 1, is_playing_here: false, is_playing_elsewhere: false });
        if (url === '/playback/refs') return jsonResponse({ protocol: 1,
          tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'handoff-ref' }] });
        attempts.push(body);
        if (!acceptedRuntimeClaim) {
          acceptedRuntimeClaim = body.claimToken;
          return jsonResponse({ protocol: 1, claimToken: body.claimToken,
            expiresAt: new Date(baseNow + 30_000).toISOString(), leaseMs: 30_000, playbackState: { is_playing_here: true } });
        }
        return jsonResponse({ error: 'handoff consumed' }, { ok: false, status: 409 });
      },
    });
    return context.restorePlaybackOwnershipFromPageCache({
      paused: false, ended: false, currentTime: 19,
    });
  }

  assert.equal(await restoreCopy('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'), true);
  assert.equal(await restoreCopy('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'), false);
  assert.equal(attempts.length, 2, 'the copied-envelope loser stops at the handoff deadline');
  assert.notEqual(attempts[0].clientId, attempts[1].clientId);
  assert.notEqual(attempts[0].claimToken, attempts[1].claimToken);
  assert.deepEqual(attempts.map(({ handoff }) => handoff), [
    { id: envelope.id, token: envelope.token },
    { id: envelope.id, token: envelope.token },
  ]);
  assert.equal(attempts.every(({ claimToken, handoff }) => Boolean(claimToken && handoff)), true,
    'a copied-envelope loser never falls back to an anonymous acquire');
});

test('server claim acquisition uses protocol v1 and keeps paths out of ownership state', async () => {
  const requests = [];
  const { context } = loadHelper({
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push({ url, method: options.method, body });
      if (url === '/playback/refs') {
        return jsonResponse({
          ...protocolFixture.valid.refsResponse,
          expiresAt: '2099-10-24T00:00:00Z',
          tracks: [{
            ...protocolFixture.valid.refsResponse.tracks[0],
            clientKey: body.tracks[0].clientKey,
          }],
        });
      }
      return jsonResponse({
        ...protocolFixture.valid.claimResponse,
        expiresAt: '2099-10-23T23:00:30Z',
        playbackRef: protocolFixture.valid.claimRequest.track.playbackRef,
        referenceExpiresAt: '2099-10-24T00:00:00Z',
      });
    },
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  // The shortened wait: one request, which names the song once, for the server alone.
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/playback/state');
  assert.equal(requests[0].method, 'PUT');
  assert.equal(requests[0].body.protocol, protocolFixture.protocol);
  assert.equal(requests[0].body.clientSurface, protocolFixture.valid.claimRequest.clientSurface);
  assert.equal(requests[0].body.state, protocolFixture.valid.claimRequest.state);
  const forbiddenClaimTrackKeys = Object.keys(
    protocolFixture.invalid.pathLeakingClaimRequest.track,
  ).filter((key) => key !== 'path' && !(key in protocolFixture.valid.claimRequest.track));
  assert.equal(forbiddenClaimTrackKeys.some((key) => key in requests[0].body.track), false);
  assert.equal(requests[0].body.track.path, localTrack.path);
  assert.equal(
    context.state.player.ownership.activeClaim.claimToken,
    protocolFixture.valid.claimResponse.claimToken,
  );
});

test('path-free browse tracks reuse their bounded reference and resume it only after expiry', async () => {
  const requests = [];
  const { context } = loadHelper({
    fetch: async (url, options = {}) => {
      const body = JSON.parse(options.body);
      requests.push({ url, body });
      return jsonResponse({
        protocol: 1,
        expiresAt: '2099-01-02T00:00:00Z',
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'refreshed-ref' }],
      });
    },
  });
  const track = {
    path: 'opaque-resume-token',
    mediaRef: 'opaque-resume-token',
    playbackRef: 'issued-ref',
    playbackRefExpiresAt: '2099-01-01T00:00:00Z',
    title: 'Path-free song',
  };

  const issued = await context.playbackOwnershipTrack(track);

  assert.equal(issued.track.playbackRef, 'issued-ref');
  assert.equal(requests.length, 0);

  track.playbackRefExpiresAt = '2000-01-01T00:00:00Z';
  const refreshed = await context.playbackOwnershipTrack(track);

  assert.equal(refreshed.track.playbackRef, 'refreshed-ref');
  assert.deepEqual(requests, [{
    url: '/playback/refs/resume',
    body: {
      protocol: 1,
      tracks: [{ clientKey: 'local-tab', resumeToken: 'opaque-resume-token' }],
    },
  }]);
});

test('CUE logical tracks request a segment reference without exposing a source path', async () => {
  const requests = [];
  const { context } = loadHelper({
    fetch: async (url, options = {}) => {
      const body = JSON.parse(options.body);
      requests.push({ url, body });
      return jsonResponse({
        protocol: 1,
        expiresAt: '2099-01-02T00:00:00Z',
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'cue-playback-ref' }],
      });
    },
  });

  const prepared = await context.playbackOwnershipTrack({
    path: 'cue:logical-track',
    cueSegmentRef: 'cue:logical-track',
    title: 'Logical CUE track',
  });

  assert.equal(prepared.track.playbackRef, 'cue-playback-ref');
  assert.deepEqual(requests, [{
    url: '/playback/refs',
    body: {
      protocol: 1,
      tracks: [{ clientKey: 'local-tab', cueSegmentRef: 'cue:logical-track' }],
    },
  }]);
  assert.equal(JSON.stringify(requests).includes('source_path'), false);
});

// Sandbox1, 2026-12-08: a CUE start opened at a guessed rate, was refused and opened again.
test('the rate a reference answer names is kept for the stream that opens with it', async () => {
  const remembered = [];
  const { context } = loadHelper({
    rememberStreamingReferenceRate: (path, sampleRate) => remembered.push([path, sampleRate]),
    fetch: async (_url, options = {}) => {
      const body = JSON.parse(options.body);
      return jsonResponse({ protocol: 1, expiresAt: '2099-01-02T00:00:00Z',
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'cue-playback-ref', sampleRate: 44_100 }] });
    },
  });

  await context.playbackOwnershipTrack({ path: 'cue:logical', cueSegmentRef: 'cue:logical', title: 'CUE' });

  assert.deepEqual(remembered, [['cue:logical', 44_100]]);
});

// A start's claim names a file song by its path (the shortened wait), but a CUE track's `cue:` path
// names no file: its claim names the segment by reference, the one it carries or one asked for first.
test('a CUE track is claimed by its segment reference, never by its cue: path', async () => {
  const requests = [];
  const { context } = loadHelper({
    fetch: async (url, options = {}) => {
      const body = JSON.parse(options.body);
      requests.push({ url, method: options.method, body });
      if (url === '/playback/refs') {
        return jsonResponse({ protocol: 1, expiresAt: '2099-01-02T00:00:00Z',
          tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'cue-playback-ref' }] });
      }
      return jsonResponse({ ...protocolFixture.valid.claimResponse, expiresAt: '2099-10-23T23:00:30Z' });
    },
  });
  const cueTrack = { src: '/track?cue=cue%3Alogical', path: 'cue:logical', cueSegmentRef: 'cue:logical', title: 'CUE' };

  assert.equal(await context.claimPlaybackOwnership(cueTrack), true);
  const claims = requests.filter(({ method }) => method === 'PUT');
  assert.equal(claims.length, 1);
  assert.equal(claims[0].body.track.playbackRef, 'cue-playback-ref');
  assert.equal('path' in claims[0].body.track, false);

  requests.length = 0;
  context.state.player.ownership.activeClaim = null;
  const carried = { ...cueTrack, playbackRef: 'carried-ref', playbackRefExpiresAt: '2099-01-01T00:00:00Z' };
  assert.equal(await context.claimPlaybackOwnership(carried), true);
  assert.deepEqual(requests.map(({ url }) => url), ['/playback/state']);
  assert.equal(requests[0].body.track.playbackRef, 'carried-ref');
});

test('path-free playback prefers a newly issued row reference over an expired previous reference', async () => {
  const requests = [];
  const { context } = loadHelper({
    fetch: async (...args) => {
      requests.push(args);
      return jsonResponse({});
    },
  });
  const track = {
    path: 'opaque-resume-token',
    mediaRef: 'opaque-resume-token',
    playbackRef: 'new-issued-ref',
    playbackRefExpiresAt: '2099-01-01T00:00:00Z',
    title: 'Path-free song',
  };
  const previous = {
    path: track.path,
    referenceExpiresAt: '2000-01-01T00:00:00Z',
    track: { playbackRef: 'expired-ref' },
  };

  const result = await context.playbackOwnershipTrack(track, previous);

  assert.equal(result.track.playbackRef, 'new-issued-ref');
  assert.equal(result.referenceExpiresAt, '2099-01-01T00:00:00Z');
  assert.equal(requests.length, 0);
});

test('each claim answer says afresh whether listen writes can reach Last.fm', async () => {
  const answers = [{ available: false }, { available: true }, undefined];
  const { context } = loadHelper({
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') {
        return jsonResponse({
          ...protocolFixture.valid.refsResponse,
          expiresAt: '2099-10-24T00:00:00Z',
          tracks: [{ ...protocolFixture.valid.refsResponse.tracks[0], clientKey: body.tracks[0].clientKey }],
        });
      }
      const scrobbling = answers.shift();
      return jsonResponse({
        ...protocolFixture.valid.claimResponse,
        expiresAt: '2099-10-23T23:00:30Z',
        ...(scrobbling ? { scrobbling } : {}),
      });
    },
  });

  assert.equal(context.isScrobblingUnavailableAtClaim(), false, 'no claim says nothing');
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  assert.equal(context.isScrobblingUnavailableAtClaim(), true);
  assert.equal(await context.refreshPlaybackOwnershipClaim(localTrack), true);
  assert.equal(context.isScrobblingUnavailableAtClaim(), false);
  // A heartbeat answer that does not say leaves the writes to the server's own 409.
  assert.equal(await context.refreshPlaybackOwnershipClaim(localTrack), true);
  assert.equal(context.state.player.ownership.activeClaim.scrobblingAvailable, null);
  assert.equal(context.isScrobblingUnavailableAtClaim(), false);
});

test('protocol fixture rejects unsupported responses and strips untrusted path metadata', async () => {
  let statePuts = 0;
  const { context } = loadHelper({
    fetch: async (url, options = {}) => {
      if (url === '/playback/refs') {
        return jsonResponse(protocolFixture.invalid.unsupportedRefsResponse);
      }
      if (options.method === 'PUT') statePuts += 1;
      return jsonResponse({ is_playing_here: false, is_playing_elsewhere: false });
    },
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack), false);
  assert.equal(statePuts, 1, 'one request, whose unsupported answer grants nothing');
  context.syncMirroredPlaybackState(protocolFixture.invalid.pathLeakingPlaybackState);
  assert.equal(
    Object.prototype.hasOwnProperty.call(context.state.player.ownership.mirroredTrack, 'path'),
    false,
  );
});

// A press in another browser right after the playing tab closed was refused for good, though the closed
// page's output drains within a second. The refusal names when to ask again, and the one press does.
test('a press refused while the playing page drains asks again when the server says, and starts', async () => {
  const puts = [];
  const waits = [];
  const { context } = loadHelper({
    setTimeout: (callback, delay) => {
      waits.push(delay);
      if (delay === 1000) queueMicrotask(callback);
      return waits.length;
    },
    fetch: async (_url, options = {}) => {
      if (options.method !== 'PUT') return jsonResponse({ protocol: 1, is_playing_elsewhere: true });
      puts.push(JSON.parse(options.body));
      if (puts.length === 1) {
        return { ...jsonResponse({}, { ok: false, status: 409 }), headers: new Map([['Retry-After', '1']]) };
      }
      return jsonResponse({ ...protocolFixture.valid.claimResponse, expiresAt: '2099-10-23T23:00:30Z' });
    },
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  assert.equal(puts.length, 2, 'the one press asked again');
  assert.ok(waits.includes(1000), 'after the second the server named');
  assert.equal(context.state.player.ownership.activeClaim?.claimToken, protocolFixture.valid.claimResponse.claimToken);
});

test('a press refused with no time to ask again stays refused', async () => {
  let puts = 0;
  const { context } = loadHelper({
    fetch: async (_url, options = {}) => {
      if (options.method !== 'PUT') return jsonResponse({ protocol: 1, is_playing_elsewhere: true });
      puts += 1;
      return { ...jsonResponse({}, { ok: false, status: 409 }), headers: new Map() };
    },
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack), false);
  assert.equal(puts, 1, 'a holder that still plays is not asked about again');
});

test('late acquisition releases its stale token without replacing the newer claim', async () => {
  const acquisitions = [];
  const releases = [];
  const { context } = loadHelper({
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') {
        return jsonResponse({
          protocol: 1,
          tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: `ref:${body.tracks[0].path}` }],
        });
      }
      if (options.method === 'DELETE') {
        releases.push(body);
        return jsonResponse({ protocol: 1 });
      }
      const pending = deferred();
      acquisitions.push({ body, pending });
      return pending.promise;
    },
  });
  const newerTrack = { ...localTrack, path: 'C:/Music/newer.flac', title: 'Newer' };

  const olderClaim = context.claimPlaybackOwnership(localTrack);
  await new Promise((resolve) => setImmediate(resolve));
  const newerClaim = context.claimPlaybackOwnership(newerTrack);
  await new Promise((resolve) => setImmediate(resolve));
  if (acquisitions.length === 1) {
    acquisitions[0].pending.resolve(jsonResponse({
      protocol: 1, claimToken: 'older-token', expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000,
      playbackState: { is_playing_here: true },
    }));
    assert.equal(await olderClaim, false);
    await new Promise((resolve) => setImmediate(resolve));
  }
  acquisitions[1].pending.resolve(jsonResponse({
    protocol: 1,
    claimToken: 'newer-token',
    expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000,
    playbackState: { is_playing_here: true },
  }));
  assert.equal(await newerClaim, true);
  acquisitions[0].pending.resolve(jsonResponse({
    protocol: 1,
    claimToken: 'older-token',
    expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000,
    playbackState: { is_playing_here: true },
  }));

  assert.equal(await olderClaim, false);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.state.player.ownership.activeClaim.claimToken, 'newer-token');
  assert.equal(releases.some((body) => body.claimToken === 'older-token'), true);
});

test('resume waits for server release before acquiring a replacement claim', async () => {
  const pendingRelease = deferred();
  let claimNumber = 0;
  let serverToken = null;
  let prematureAcquisitions = 0;
  const { context } = loadHelper({
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') {
        return jsonResponse({
          protocol: 1,
          tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: `ref-${claimNumber + 1}` }],
        });
      }
      if (options.method === 'DELETE') {
        await pendingRelease.promise;
        if (serverToken === body.claimToken) serverToken = null;
        return jsonResponse({ protocol: 1 });
      }
      if (options.method === 'GET') return jsonResponse({ is_playing_elsewhere: true });
      if (serverToken && body.claimToken !== serverToken) {
        prematureAcquisitions += 1;
        return jsonResponse({ error: 'Playback is already claimed.' }, { ok: false });
      }
      claimNumber += 1;
      serverToken = `claim-token-${claimNumber}`;
      return jsonResponse({
        protocol: 1,
        claimToken: `claim-token-${claimNumber}`,
        expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000,
        playbackState: { is_playing_here: true },
      });
    },
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  const release = context.releasePlaybackOwnership('paused', localTrack);
  await new Promise((resolve) => setImmediate(resolve));
  const resume = context.claimPlaybackOwnership(localTrack);
  await new Promise((resolve) => setImmediate(resolve));
  pendingRelease.resolve(jsonResponse({ protocol: 1 }));
  await release;
  assert.equal(await resume, true);
  assert.equal(prematureAcquisitions, 0);
  assert.equal(context.state.player.ownership.activeClaim.claimToken, 'claim-token-2');
  assert.equal(serverToken, 'claim-token-2');
});

test('overlapping selections sharing a claim token never delete the newer selection claim', async () => {
  const acquisitions = [];
  const releases = [];
  const { context } = loadHelper({
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') return jsonResponse({ protocol: 1, tracks: [{
        clientKey: body.tracks[0].clientKey, playbackRef: `ref:${body.tracks[0].path}`,
      }] });
      if (options.method === 'DELETE') {
        releases.push(body.claimToken);
        return jsonResponse({ protocol: 1 });
      }
      if (!body.claimToken) return jsonResponse({ protocol: 1, claimToken: 'shared-token',
        expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000, playbackState: { is_playing_here: true } });
      const pending = deferred();
      acquisitions.push({ body, pending });
      return pending.promise;
    },
  });
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  const older = context.claimPlaybackOwnership({ ...localTrack, path: 'older.flac' });
  await new Promise((resolve) => setImmediate(resolve));
  const newer = context.claimPlaybackOwnership({ ...localTrack, path: 'newer.flac' });
  await new Promise((resolve) => setImmediate(resolve));
  const response = () => jsonResponse({ protocol: 1, claimToken: 'shared-token', playbackRef: 'ref:newer.flac',
    expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000, playbackState: { is_playing_here: true } });
  if (acquisitions.length === 1) {
    acquisitions[0].pending.resolve(response());
    assert.equal(await older, false);
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.deepEqual(acquisitions.map(({ body }) => body.claimToken), ['shared-token', 'shared-token']);
  acquisitions[1].pending.resolve(response());
  assert.equal(await newer, true);
  acquisitions[0].pending.resolve(response());
  assert.equal(await older, false);
  assert.deepEqual(releases, []);
  assert.equal(context.state.player.ownership.activeClaim.claimToken, 'shared-token');
  assert.equal(context.state.player.ownership.activeClaim.track.playbackRef, 'ref:newer.flac');
});

test('ownership requests abort stalled transport within a bounded deadline', async () => {
  const timers = [];
  let requestSignal;
  const { context } = loadHelper({
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    fetch: (_url, options) => new Promise((_resolve, reject) => {
      requestSignal = options.signal;
      options.signal?.addEventListener('abort', () => reject(new Error('request aborted')), { once: true });
    }),
  });
  const request = context.playbackOwnershipRequest('GET', '/playback/state');
  const rejected = assert.rejects(request, /abort|timeout/i);
  assert.equal(timers.length, 1);
  assert.ok(timers[0].delay > 0 && timers[0].delay <= 10000);
  timers[0].callback();
  await rejected;
  assert.equal(requestSignal.aborted, true);
});

test('release drains claim-scoped listen requests before clearing and deleting the claim', async () => {
  const pendingDrain = deferred();
  const releases = [];
  const { context } = loadHelper({
    drainPlaybackSessionRequests: (claimToken) => {
      assert.equal(claimToken, 'claim-token-1');
      return pendingDrain.promise;
    },
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') {
        return jsonResponse({
          protocol: 1,
          tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'playback-ref-1' }],
        });
      }
      if (options.method === 'DELETE') {
        releases.push(body);
        return jsonResponse({ protocol: 1 });
      }
      return jsonResponse({
        protocol: 1,
        claimToken: 'claim-token-1',
        expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000,
        playbackState: { is_playing_here: true },
      });
    },
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  const release = context.releasePlaybackOwnership('paused', localTrack);
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(context.state.player.ownership.activeClaim.claimToken, 'claim-token-1');
  assert.deepEqual(releases, []);

  pendingDrain.resolve();
  assert.equal(await release, true);
  assert.equal(context.state.player.ownership.activeClaim, null);
  assert.equal(releases.length, 1);
  assert.equal(releases[0].claimToken, 'claim-token-1');
});

test('heartbeat does not renew a paused claim while its listen requests are draining', async () => {
  const pendingDrain = deferred();
  let heartbeat = null;
  let statePuts = 0;
  let paused = false;
  const { context } = loadHelper({
    setInterval: (callback) => { heartbeat = callback; return 17; },
    drainPlaybackSessionRequests: () => pendingDrain.promise,
    getPlayerPlaybackSnapshot: () => ({ paused, ended: false }),
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') {
        return jsonResponse({
          protocol: 1,
          tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'playback-ref-1' }],
        });
      }
      if (options.method === 'PUT') {
        statePuts += 1;
        return jsonResponse({
          protocol: 1,
          claimToken: 'claim-token-1',
          expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000,
          playbackState: { is_playing_here: true },
        });
      }
      return jsonResponse({ protocol: 1 });
    },
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  assert.equal(statePuts, 1);
  context.state.player.current = localTrack;
  paused = true;
  const release = context.releasePlaybackOwnership('paused', localTrack);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(typeof heartbeat, 'function');

  await heartbeat();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(statePuts, 1, 'a paused client cannot extend a claim while release is draining');

  pendingDrain.resolve();
  await release;
});

test('new selection renews while old listen drain is pending and obsolete release cannot delete it', async () => {
  const pendingDrain = deferred();
  const writes = [];
  const releases = [];
  const { context } = loadHelper({
    drainPlaybackSessionRequests: () => pendingDrain.promise,
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') return jsonResponse({ protocol: 1, tracks: [{
        clientKey: body.tracks[0].clientKey, playbackRef: `ref:${body.tracks[0].path}`,
      }] });
      if (options.method === 'DELETE') {
        releases.push(body.claimToken);
        return jsonResponse({ protocol: 1 });
      }
      writes.push(body);
      return jsonResponse({ protocol: 1, claimToken: 'shared-token', playbackRef: `ref:${body.track.path}`,
        expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000, playbackState: { is_playing_here: true } });
    },
  });
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  const release = context.releasePlaybackOwnership();
  await new Promise((resolve) => setImmediate(resolve));
  let acquired = false;
  const resume = context.claimPlaybackOwnership({ ...localTrack, path: 'new-selection.flac' })
    .then((result) => { acquired = result; return result; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(acquired, true, 'old listen drain must not block a new selection');
  assert.equal(writes.length, 2);
  assert.equal(writes[1].claimToken, 'shared-token');
  assert.equal(writes[1].track.path, 'new-selection.flac');
  pendingDrain.resolve();
  assert.equal(await release, false);
  assert.equal(await resume, true);
  assert.deepEqual(releases, []);
  assert.equal(context.state.player.ownership.activeClaim.track.playbackRef, 'ref:new-selection.flac');
});

test('renewal failure stops audible output and clears local ownership', async () => {
  let heartbeat = null;
  let stateRequests = 0;
  const { context, stopStreamingPlaybackCalls } = loadHelper({
    setInterval: (callback) => { heartbeat = callback; return 17; },
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') {
        return jsonResponse({ protocol: 1, tracks: [{
          clientKey: body.tracks[0].clientKey,
          playbackRef: 'playback-ref-1',
        }] });
      }
      stateRequests += 1;
      if (stateRequests === 1) {
        return jsonResponse({
          protocol: 1,
          claimToken: 'claim-token-1',
          expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000,
          playbackState: { is_playing_here: true },
        });
      }
      return jsonResponse({ error: 'claim expired' }, { ok: false, status: 409 });
    },
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false }),
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  assert.equal(typeof heartbeat, 'function');
  context.state.player.current = localTrack;
  await heartbeat();
  await new Promise((resolve) => setImmediate(resolve));

  // The refused renewal, then the state read that shows who plays now (a takeover's overlay).
  assert.equal(stateRequests, 3, 'renewal must reach the server before rejection stops playback');
  assert.equal(stopStreamingPlaybackCalls.length, 1);
  assert.match(stopStreamingPlaybackCalls[0], /ownership|claim|lease/);
  assert.equal(context.state.player.ownership.activeClaim, null);
});

for (const replacement of [false, true]) {
  test(`late renewal cannot restore ownership after ${replacement ? 'replacement' : 'stop'}`, async () => {
    const pendingRenewal = deferred();
    let acquisitions = 0;
    let renewals = 0;
    const { context, stopStreamingPlaybackCalls } = loadHelper({
      fetch: async (url, options = {}) => {
        const body = options.body ? JSON.parse(options.body) : null;
        if (url === '/playback/refs') return jsonResponse({ protocol: 1, tracks: [{
          clientKey: body.tracks[0].clientKey, playbackRef: 'playback-ref-1',
        }] });
        if (options.method === 'DELETE') return jsonResponse({ protocol: 1 });
        if (body.claimToken) {
          renewals += 1;
          return pendingRenewal.promise;
        }
        acquisitions += 1;
        return jsonResponse({ protocol: 1, claimToken: `claim-${acquisitions}`,
          expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000, playbackState: { is_playing_here: true } });
      },
    });
    assert.equal(await context.claimPlaybackOwnership(localTrack), true);
    context.state.player.current = localTrack;
    const renewal = context.refreshPlaybackOwnershipClaim();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(renewals, 1);
    const release = context.releasePlaybackOwnership();
    pendingRenewal.resolve(jsonResponse({ protocol: 1, claimToken: 'claim-1',
      expiresAt: '2099-10-24T00:00:30Z', leaseMs: 30_000, playbackState: { is_playing_here: true } }));
    assert.equal(await renewal, false);
    await release;
    if (replacement) assert.equal(await context.claimPlaybackOwnership(localTrack), true);
    const expectedClaim = context.state.player.ownership.activeClaim;
    assert.equal(context.state.player.ownership.activeClaim, expectedClaim);
    assert.equal(expectedClaim?.claimToken || null, replacement ? 'claim-2' : null);
    assert.deepEqual(stopStreamingPlaybackCalls, []);
  });
}

function leaseHarness({ clientOffsetMs = 0, renew }) {
  const serverNow = Date.parse('2026-10-25T12:00:00Z');
  const clock = { monotonic: 0 };
  const timers = [];
  let heartbeat = null;
  let renewals = 0;
  const loaded = loadHelper({
    Date: class extends Date { static now() { return serverNow + clientOffsetMs + clock.monotonic; } },
    performance: { now: () => clock.monotonic },
    setInterval: (callback) => { heartbeat = callback; return 17; },
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 0 }),
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      if (url === '/playback/refs') return jsonResponse({ protocol: 1, tracks: [{
        clientKey: body.tracks[0].clientKey, playbackRef: 'playback-ref-1',
      }], expiresAt: new Date(serverNow + clock.monotonic + 86_400_000).toISOString() });
      const answer = () => jsonResponse({ protocol: 1, claimToken: 'claim-1',
        expiresAt: new Date(serverNow + clock.monotonic + 30_000).toISOString(), leaseMs: 30_000,
        playbackState: { is_playing_here: true } });
      if (!body.claimToken) return answer();
      if (options.method === 'DELETE') return jsonResponse({ protocol: 1 }); // a give-back renews nothing
      renewals += 1;
      return renew ? renew(answer, options.signal, options) : answer();
    },
  });
  loaded.context.state.player.current = localTrack;
  const leaseTimers = () => timers.filter(({ delay }) => delay === 30_000);
  return { ...loaded, clock, timers, leaseTimers, heartbeat: () => heartbeat(), renewals: () => renewals };
}

for (const clientOffsetMs of [300_000, -300_000]) {
  test(`a client clock ${clientOffsetMs > 0 ? 'ahead of' : 'behind'} the server by 5 minutes acquires and renews`, async () => {
    const harness = leaseHarness({ clientOffsetMs });
    const { context, clock, stopStreamingPlaybackCalls } = harness;

    assert.equal(await context.claimPlaybackOwnership(localTrack), true);
    assert.equal(context.isActivePlaybackOwner(), true);
    assert.equal(harness.leaseTimers().length, 1, 'the lease is timed from the answer, not the server clock');
    for (const at of [10_000, 20_000, 30_000, 40_000]) {
      clock.monotonic = at;
      harness.heartbeat();
      await new Promise((resolve) => setImmediate(resolve));
    }
    assert.equal(harness.renewals(), 4);
    clock.monotonic = 65_000;
    for (const { callback } of harness.leaseTimers().slice(0, -1)) await callback();
    assert.equal(context.isActivePlaybackOwner(), true);
    assert.equal(context.state.player.ownership.activeClaim.claimToken, 'claim-1');
    assert.equal(context.state.player.ownership.blockedReason, '');
    assert.deepEqual(stopStreamingPlaybackCalls, []);
  });
}

test('lease expiry defers to an in-flight renewal that the server confirms', async () => {
  const pendingRenewal = deferred();
  const harness = leaseHarness({ renew: (answer) => pendingRenewal.promise.then(answer) });
  const { context, clock, stopStreamingPlaybackCalls } = harness;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  clock.monotonic = 10_000;
  harness.heartbeat();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(harness.renewals(), 1);

  clock.monotonic = 30_000;
  const expiry = harness.leaseTimers()[0].callback();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.isActivePlaybackOwner(), false, 'listen writes stop at the local lease deadline');
  assert.deepEqual(stopStreamingPlaybackCalls, [], 'the pending renewal still decides ownership');
  pendingRenewal.resolve();
  await expiry;
  assert.equal(context.isActivePlaybackOwner(), true);
  assert.equal(context.state.player.ownership.activeClaim.claimToken, 'claim-1');
  assert.deepEqual(stopStreamingPlaybackCalls, []);
});

test('lease expiry leaves a play queued behind a slow renewal to decide ownership', async () => {
  const pendingRenewal = deferred();
  let slow = true;
  const harness = leaseHarness({ renew: (answer) => {
    if (!slow) return answer();
    slow = false;
    return pendingRenewal.promise.then(answer);
  } });
  const { context, clock, stopStreamingPlaybackCalls } = harness;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  clock.monotonic = 20_000;
  harness.heartbeat();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(harness.renewals(), 1);

  clock.monotonic = 30_000;
  const expiry = harness.leaseTimers()[0].callback();
  clock.monotonic = 32_000;
  const play = context.claimPlaybackOwnership(localTrack);
  clock.monotonic = 35_000;
  pendingRenewal.resolve();
  await expiry;
  assert.equal(await play, true, 'the queued play acquires once the renewal settles');
  assert.equal(harness.renewals(), 2);
  assert.equal(context.isActivePlaybackOwner(), true);
  assert.equal(context.state.player.ownership.blockedReason, '');
  assert.deepEqual(stopStreamingPlaybackCalls, []);
});

test('the local lease runs for the answer\'s leaseMs from before the request was sent', async () => {
  let leaseMs = 12_000;
  const harness = leaseHarness({ renew: (answer) => {
    harness.clock.monotonic += 4_000;
    return answer().json().then((body) => jsonResponse({ ...body, leaseMs }));
  } });
  const { context, clock } = harness;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  clock.monotonic = 10_000;
  assert.equal(await context.refreshPlaybackOwnershipClaim(localTrack), true);
  assert.equal(context.state.player.ownership.activeClaim.leaseDeadline, 22_000);
  assert.equal(harness.timers.at(-1).delay, 8_000);
  clock.monotonic = 22_000;
  assert.equal(context.isActivePlaybackOwner(), false);

  leaseMs = undefined;
  assert.equal(await context.refreshPlaybackOwnershipClaim(localTrack), false);
  assert.equal(context.state.player.ownership.activeClaim, null, 'an answer without leaseMs is refused');
});

// Losing the network never stops playback: playing on without the server for five minutes replaces
// dropping at the lease, and a claim the server has not refused keeps its token for the next renewal.
test('a lapsed lease with no answer keeps the claim, no listen writes and no more time to sound', async () => {
  const harness = leaseHarness({ renew: (_answer, signal) => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => reject(new Error('aborted')));
  }) });
  const { context, clock, stopStreamingPlaybackCalls } = harness;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  const until = context.playbackSoundPermission().untilMs;
  clock.monotonic = 30_000;
  const unanswered = harness.leaseTimers()[0].callback();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(harness.renewals(), 1, 'no renewal in flight: the lapsed lease asks the server once');
  harness.timers.filter(({ delay }) => delay === 10_000).at(-1).callback();
  await unanswered;

  assert.equal(context.state.player.ownership.activeClaim?.claimToken, 'claim-1');
  assert.equal(context.isActivePlaybackOwner(), false, 'listen writes wait for a renewed lease');
  assert.equal(context.playbackSoundPermission().untilMs, until);
  assert.equal(context.state.player.ownership.blockedReason, '');
  assert.equal(context.isPlaybackLockedByAnotherTab(), false);
  assert.deepEqual(stopStreamingPlaybackCalls, []);
  assert.ok(harness.timers.some(({ delay }) => delay === 2_000), 'the lapsed claim keeps retrying');
});

for (const outcome of ['renewed', 'taken over']) {
  test(`a lapsed claim's reconnect renewal ${outcome === 'renewed' ? 'keeps playing' : 'answered 409 stops'}`, async () => {
    let offline = true;
    const harness = leaseHarness({ renew: (answer) => {
      if (offline) return Promise.reject(new TypeError('Failed to fetch'));
      return outcome === 'renewed' ? answer() : jsonResponse({ error: 'claimed elsewhere' }, { ok: false, status: 409 });
    } });
    const { context, clock, stopStreamingPlaybackCalls } = harness;
    assert.equal(await context.claimPlaybackOwnership(localTrack), true);
    clock.monotonic = 95_000;
    await harness.leaseTimers()[0].callback();
    assert.equal(context.state.player.ownership.activeClaim?.claimToken, 'claim-1');
    offline = false;
    harness.timers.filter(({ delay }) => delay === 2_000).at(-1).callback();
    await new Promise((resolve) => setImmediate(resolve));
    if (outcome === 'renewed') {
      assert.equal(context.isActivePlaybackOwner(), true);
      assert.equal(context.state.player.ownership.activeClaim.leaseDeadline, 125_000);
      assert.deepEqual(stopStreamingPlaybackCalls, []);
    } else {
      assert.equal(context.state.player.ownership.activeClaim, null);
      assert.deepEqual(stopStreamingPlaybackCalls, ['ownership-lost']);
    }
  });
}

test('play while offline past the lease plays on with the kept token', async () => {
  let offline = false;
  const harness = leaseHarness({ renew: (answer) => (offline
    ? Promise.reject(new TypeError('Failed to fetch')) : answer()) });
  const { context, clock, stopStreamingPlaybackCalls } = harness;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  offline = true;
  clock.monotonic = 120_000;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  assert.equal(context.state.player.ownership.activeClaim?.claimToken, 'claim-1');
  assert.equal(context.state.player.ownership.blockedReason, '');
  assert.deepEqual(stopStreamingPlaybackCalls, []);
});

test('the browser coming back online renews a lapsed claim at once', async () => {
  const listeners = {};
  let offline = true;
  const harness = leaseHarness({ renew: (answer) => (offline
    ? Promise.reject(new TypeError('Failed to fetch')) : answer()) });
  const { context, clock } = harness;
  context.window.addEventListener = (type, listener) => { listeners[type] = listener; };
  context.state.player.ownership.initialized = false;
  context.initPlaybackOwnershipCoordinator();
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  clock.monotonic = 45_000;
  await harness.leaseTimers()[0].callback();
  const before = harness.renewals();
  offline = false;
  listeners.online();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(harness.renewals(), before + 1);
  assert.equal(context.isActivePlaybackOwner(), true);
});

// A network switch fails the renewals sent while it lasts. As Android's PlaybackClaimOwner, the claim
// and its audio outlive them until the lease ends; dropping the token at once also made the next play
// an anonymous acquire the server refused (409) while this client's own lease still ran.
for (const failure of ['network', 503, 429]) {
  test(`a renewal ${failure === 'network' ? 'with no answer' : `answered ${failure}`} inside the lease keeps playing and retries in 2 s`, async () => {
    let failing = true;
    const harness = leaseHarness({ renew: (answer) => {
      if (!failing) return answer();
      if (failure === 'network') return Promise.reject(new TypeError('Failed to fetch'));
      return jsonResponse({ error: 'busy' }, { ok: false, status: failure });
    } });
    const { context, clock, stopStreamingPlaybackCalls } = harness;
    assert.equal(await context.claimPlaybackOwnership(localTrack), true);
    clock.monotonic = 10_000;
    harness.heartbeat();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(harness.renewals(), 1);
    assert.equal(context.state.player.ownership.activeClaim?.claimToken, 'claim-1');
    assert.equal(context.state.player.ownership.blockedReason, '');
    assert.deepEqual(stopStreamingPlaybackCalls, []);

    const retry = harness.timers.filter(({ delay }) => delay === 2_000).at(-1);
    assert.ok(retry, 'the failed renewal is retried in 2 s');
    failing = false;
    clock.monotonic = 12_000;
    retry.callback();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(harness.renewals(), 2, 'the retry renews with the kept token');
    assert.equal(context.state.player.ownership.activeClaim.leaseDeadline, 42_000);
    assert.equal(context.isActivePlaybackOwner(), true);
    assert.deepEqual(stopStreamingPlaybackCalls, []);
  });
}

test('play while the network is down keeps a claim whose lease still runs', async () => {
  let offline = false;
  const harness = leaseHarness({ renew: (answer) => (offline
    ? Promise.reject(new TypeError('Failed to fetch')) : answer()) });
  const { context, clock, stopStreamingPlaybackCalls } = harness;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  offline = true;
  clock.monotonic = 15_000;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  assert.equal(harness.renewals(), 1);
  assert.equal(context.state.player.ownership.activeClaim?.claimToken, 'claim-1');
  assert.equal(context.state.player.ownership.blockedReason, '');
  assert.deepEqual(stopStreamingPlaybackCalls, []);
});

test('a client clock jump past the lease keeps a playing claim the server still honours', async () => {
  // Playwright's clock.install fakes performance.now and setTimeout but not the heartbeat interval
  // started before it, so fastForward fires the lease timer with no renewal in between.
  const harness = leaseHarness({});
  const { context, clock, stopStreamingPlaybackCalls } = harness;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  for (const jump of [1, 2]) {
    clock.monotonic += 299_000;
    assert.equal(context.isActivePlaybackOwner(), false);
    await harness.leaseTimers().at(-1).callback();
    assert.equal(harness.renewals(), jump, 'each lapsed lease asks the server once');
    assert.equal(context.isActivePlaybackOwner(), true);
    assert.equal(context.state.player.ownership.activeClaim.claimToken, 'claim-1');
    assert.equal(context.state.player.ownership.blockedReason, '');
  }
  assert.deepEqual(stopStreamingPlaybackCalls, []);
});

test('a client clock jump past the lease drops the claim when the server refuses its renewal', async () => {
  const harness = leaseHarness({ renew: () => jsonResponse({ error: 'claim expired' }, { ok: false, status: 409 }) });
  const { context, clock, stopStreamingPlaybackCalls } = harness;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  clock.monotonic += 299_000;
  await harness.leaseTimers()[0].callback();
  assert.equal(harness.renewals(), 1);
  assert.equal(context.state.player.ownership.activeClaim, null);
  assert.equal(context.state.player.ownership.blockedReason, 'playback_unavailable');
  assert.deepEqual(stopStreamingPlaybackCalls, ['ownership-lost']);
});

test('a paused claim lapses at the local lease deadline without renewing', async () => {
  const harness = leaseHarness({});
  const { context, clock, stopStreamingPlaybackCalls } = harness;
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  context.getPlayerPlaybackSnapshot = () => ({ paused: true, ended: false, currentTime: 0 });
  clock.monotonic += 299_000;
  await harness.leaseTimers()[0].callback();
  assert.equal(harness.renewals(), 0, 'a paused client cannot extend its claim');
  assert.equal(context.state.player.ownership.activeClaim, null);
  assert.deepEqual(stopStreamingPlaybackCalls, ['ownership-lost']);
});

{
  let updateCalls = 0;
  const { context, stopStreamingPlaybackCalls } = loadHelper({
    updatePlayerUi: () => {
      updateCalls += 1;
    },
  });
  const remoteTrack = {
    title: 'Remote Track',
    artist: 'Remote Artist',
    album: 'Remote Album',
    artworkUrl: null,
  };

  context.syncMirroredPlaybackState({
    is_playing_here: false,
    is_playing_elsewhere: true,
    status_label: 'Playing elsewhere',
    track: remoteTrack,
  });

  assert.deepEqual(
    stopStreamingPlaybackCalls,
    ['ownership-takeover'],
    'a remote owner closes the local streaming generation and both of its roles',
  );
  assert.equal(context.state.player.ownership.lockStatus, 'locked');
  assert.equal(context.state.player.ownership.blockedReason, 'playing_in_another_tab');
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.player.ownership.mirroredTrack)),
    remoteTrack,
  );
  assert.equal(updateCalls, 1);
}

test('APK without native playback stays visibly blocked without claiming ownership', async () => {
  const requests = [];
  const toasts = [];
  const { context } = loadHelper({
    isAndroidPlaybackUnavailable: () => true,
    showToast: message => toasts.push(message),
    fetch: async (url, options) => {
      requests.push(`${options?.method || 'GET'} ${url}`);
      return { ok: true, status: 200, json: async () => ({ is_playing_elsewhere: false }) };
    },
  });
  assert.equal(await vm.runInContext("claimPlaybackOwnership({ path: 'a', title: 'A' })", context), false);
  assert.equal(context.state.player.ownership.blockedReason, 'playback_unavailable');
  assert.equal(context.state.player.ownership.lockStatus, 'locked');
  assert.equal(requests.some(request => request.startsWith('PUT') || request.startsWith('POST')), false);
  assert.deepEqual(toasts, ['Playback is unavailable.']);
});

// Owner 2026-12-09: a song whose file was removed. The server finds no file to claim (404): the player says
// so on that song, with no generic toast, until a claim for a playable song succeeds.
test('a start the server answers 404 marks that song unplayable without a toast, and a granted claim clears it', async () => {
  const toasts = [];
  const unplayable = [];
  let missing = true;
  const { context } = loadHelper({
    showToast: (message) => toasts.push(message),
    showUnplayablePlayerTrack: (track) => {
      unplayable.push(track.path);
      context.state.player.unplayableTrackPath = track.path;
    },
    fetch: async (url, init = {}) => {
      if (init.method === 'PUT') {
        return missing ? jsonResponse({}, { ok: false, status: 404 })
          : jsonResponse({ protocol: 1, claimToken: 'claim', expiresAt: new Date(Date.now() + 60000).toISOString(), leaseMs: 60000 });
      }
      return jsonResponse({ is_playing_elsewhere: false });
    },
  });
  const gone = { path: 'C:/Music/gone.mp3', title: 'Gone' };

  assert.equal(await context.claimPlaybackOwnership(gone), false);
  assert.deepEqual(toasts, [], 'the player says it, not a toast');
  assert.deepEqual(unplayable, [gone.path], 'the player shows the pressed song as unplayable');
  assert.equal(context.state.player.ownership.lockStatus, 'unlocked', 'nothing else plays: no lock');

  missing = false;
  assert.equal(await context.claimPlaybackOwnership(gone), true);
  assert.equal(context.state.player.unplayableTrackPath, '', 'a granted claim proves the song playable');
});

test('a start refused for another reason still shows the generic toast and marks no song unplayable', async () => {
  const toasts = [];
  const unplayable = [];
  const { context } = loadHelper({
    showToast: (message) => toasts.push(message),
    showUnplayablePlayerTrack: (track) => unplayable.push(track.path),
    fetch: async (_url, init = {}) => (init.method === 'PUT'
      ? jsonResponse({}, { ok: false, status: 403 })
      : jsonResponse({ is_playing_elsewhere: false })),
  });

  assert.equal(await context.claimPlaybackOwnership({ path: 'C:/Music/song.mp3', title: 'Song' }), false);
  assert.deepEqual(toasts, ['Playback is unavailable.']);
  assert.deepEqual(unplayable, []);
});

test('a native-playback shell leaves the claim to Android and reads ownership as its client', async () => {
  const nativeClientId = '0c8f5a54-2d1e-4b7a-9a43-6f2d8b1c3e70';
  const requests = [];
  const { context } = loadHelper({
    // The native engine holds its own claim, under its own client id.
    currentPlaybackEngine: () => ({ holdsOwnClaim: true, claimClientId: () => nativeClientId, ownsPlayback: () => false }),
    fetch: async (url, init = {}) => {
      requests.push({ url, method: init.method || 'GET' });
      return jsonResponse({ protocol: 1, is_playing_here: true, is_playing_elsewhere: false });
    },
  });

  assert.equal(await context.canStartPlaybackInThisTab(localTrack), true);
  assert.equal(context.getPlaybackOwnershipTabId(), nativeClientId);
  await context.handlePlaybackOwnershipEvent();
  const read = { url: `/playback/state?client_id=${nativeClientId}`, method: 'GET' };
  assert.deepEqual(requests, [read, read], 'before the start, and the mirror: never a web claim');
  assert.equal(context.isActivePlaybackOwner(), false);
});

// playback.claim.takeover: Play while another client plays continues that
// client's song here from where it last said it was, and this claim replaces the other one.
function playingElsewhereState() {
  return {
    player: {
      current: null,
      ownership: {
        tabId: '0c8f5a54-2d1e-4b7a-9a43-6f2d8b1c3e70', lockStatus: 'locked',
        blockedReason: 'playing_in_another_tab', mirroredTrack: { title: 'Their Song' },
        activeClaim: null, channel: null, heartbeatTimer: 0, initialized: true,
      },
      playbackQueue: { tracks: [localTrack] },
    },
  };
}

test('Play while another client plays, for an engine with its own claim, opens its song here at its place and claims with a takeover', async () => {
  const requests = [];
  const started = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    currentPlaybackEngine: () => ({ holdsOwnClaim: true, takesOver: () => true,
      claimClientId: () => '0c8f5a54-2d1e-4b7a-9a43-6f2d8b1c3e70', ownsPlayback: () => false }),
    playTrackFromPayload: async (track, options) => { started.push({ track, options }); return true; },
    fetch: async (url, init = {}) => {
      requests.push({ url, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null });
      return jsonResponse({ protocol: 1, claimToken: 'phone-claim', expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000,
        confirmed: true, path: 'C:/Music/their.flac',
        track: { playbackRef: 'their-ref', title: 'Their Song', artist: 'Them', album: 'Their Album', artworkUrl: null },
        position: { ms: 61500, durationMs: 300000 } });
    },
  });

  assert.equal(context.isPlaybackPlayingElsewhere(), true);
  assert.equal(await context.takeOverPlaybackHere(), true);

  assert.deepEqual(requests.map(({ url, method }) => [method, url]), [['PUT', '/playback/state']]);
  // The same rule in both directions: a phone taking over also continues at the confirmed place.
  assert.equal(requests[0].body.confirm, true);
  assert.equal(requests[0].body.clientSurface, 'mobile');
  assert.equal(requests[0].body.clientId, '0c8f5a54-2d1e-4b7a-9a43-6f2d8b1c3e70', 'the native client takes it');
  assert.equal(context.state.player.ownership.activeClaim, null, 'the native engine holds its own claim');
  assert.equal(started.length, 1);
  const [{ track, options }] = started;
  assert.equal(track.path, 'C:/Music/their.flac');
  assert.equal(track.src, '/track?path=C%3A%2FMusic%2Ftheir.flac');
  assert.equal(track.title, 'Their Song');
  assert.equal(track.durationSeconds, 300);
  assert.equal(options.startSeconds, 61.5);
  assert.equal(options.takeover, true);
  assert.equal(context.state.player.playbackQueue, null, 'their song is not this tab\'s old queue');
});

// Hosted FTC-PLAYBACK-TAKEOVER-006 (run 46790523991, 2026-12-02): on a starved host the server answered Play
// here 15 s after the press, having stopped the other browser and moved the claim here; the press had given
// up at 10 s, so nothing sounded anywhere.
test('Play here waits for the server\'s answer past the heartbeat deadline, as the server carries the press out', async () => {
  const timers = [];
  let signal;
  let answer;
  const started = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    currentPlaybackEngine: () => ({ holdsOwnClaim: true, takesOver: () => true,
      claimClientId: () => '0c8f5a54-2d1e-4b7a-9a43-6f2d8b1c3e70', ownsPlayback: () => false }),
    playTrackFromPayload: async (track, options) => { started.push({ track, options }); return true; },
    fetch: (_url, init = {}) => new Promise((resolve, reject) => {
      signal = init.signal;
      signal?.addEventListener('abort', () => reject(new Error('request aborted')), { once: true });
      answer = () => resolve(jsonResponse({ protocol: 1, claimToken: 'phone-claim', expiresAt: '2099-01-01T00:00:00Z',
        leaseMs: 30000, confirmed: true, path: 'C:/Music/their.flac',
        track: { playbackRef: 'their-ref', title: 'Their Song', artist: 'Them', album: 'Their Album', artworkUrl: null },
        position: { ms: 61500, durationMs: 300000 } }));
    }),
  });

  const pressed = context.takeOverPlaybackHere();
  await new Promise(resolve => setImmediate(resolve));
  for (const timer of timers.filter(({ delay }) => delay <= 15000)) timer.callback();
  assert.equal(signal.aborted, false, 'still waiting 15 s on');
  answer();
  assert.equal(await pressed, true);
  assert.equal(started.length, 1);
  assert.equal(started[0].options.startSeconds, 61.5);
});

// Hosted FTC-PLAYBACK-TAKEOVER-006 (run 49061020489): Play here, pressed while this tab's own switch press still
// waited for its answer, sounded the switched song from 0:00 instead of the paused song at its place.
test('Play here ends a press still waiting for its answer and silences its song before the taken-over song plays', async () => {
  const order = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    cancelPendingPlayerSelection: () => order.push('cancel pending press'),
    pauseStreamingPlayback: async () => { order.push('pause'); },
    playTrackFromPayload: async (track, options) => {
      order.push(`play ${track.title} at ${options.startSeconds}`);
      return true;
    },
    fetch: async () => jsonResponse({ protocol: 1, claimToken: 'taken-claim', expiresAt: '2099-01-01T00:00:00Z',
      leaseMs: 30000, confirmed: true, path: 'C:/Music/their.flac',
      track: { playbackRef: 'their-ref', title: 'Their Song', artist: 'Them', album: 'Their Album', artworkUrl: null },
      position: { ms: 17000, durationMs: 300000 } }),
  });

  assert.equal(await context.takeOverPlaybackHere(), true);
  assert.deepEqual(order, ['cancel pending press', 'pause', 'play Their Song at 17']);
});

test('a takeover claim asks to replace the other claim once and every claim request reports the place', async () => {
  const bodies = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 61.5, duration: 300 }),
    fetch: async (url, init = {}) => {
      if (url === '/playback/refs') {
        return jsonResponse({ protocol: 1, expiresAt: '2099-01-01T00:00:00Z', tracks: [{ playbackRef: 'ref-1' }] });
      }
      bodies.push(JSON.parse(init.body));
      return jsonResponse({ protocol: 1, claimToken: 'claim-1', expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000 });
    },
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack, { takeover: true }), true);
  assert.equal(bodies[0].takeover, true);
  assert.equal(bodies[0].claimToken, null);
  assert.deepEqual(bodies[0].position, { ms: 61500, durationMs: 300000 });

  assert.equal(await context.refreshPlaybackOwnershipClaim(localTrack), true);
  assert.equal('takeover' in bodies[1], false, 'a renewal never takes over');
  assert.deepEqual(bodies[1].position, { ms: 61500, durationMs: 300000 });

  context.getPlayerPlaybackSnapshot = () => ({ paused: false, ended: false, currentTime: 0, duration: 0 });
  assert.equal(await context.refreshPlaybackOwnershipClaim(localTrack), true);
  assert.equal('position' in bodies[2], false, 'no place is reported before the song\'s length is known');

  context.getPlayerPlaybackSnapshot = () => ({ paused: false, ended: false, currentTime: 200, duration: 250,
    src: '/track?path=previous.flac' });
  assert.equal(await context.refreshPlaybackOwnershipClaim(localTrack), true);
  assert.equal('position' in bodies[3], false, 'the previous song\'s place is never reported for this one');
});

// Hosted TAKEOVER-001 (run 44977805392, 2026-11-22): Play here 0.5 s after a seek started at 1 s
// instead of 1:27, as only the 4 s renewal told the claim where the song was.
test('a seek publishes at once, and a burst ends on its last place behind a slow request', async () => {
  const bodies = [];
  const timers = new Map();
  let nextTimer = 0;
  let currentTime = 2;
  const inFlight = deferred();
  const { context } = loadHelper({
    state: activeOwnershipState(),
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime, duration: 300 }),
    setTimeout: (callback, delay) => { timers.set(++nextTimer, { callback, delay }); return nextTimer; },
    clearTimeout: (id) => timers.delete(id),
    fetch: async (url, init = {}) => {
      if (url === '/playback/refs') {
        return jsonResponse({ protocol: 1, expiresAt: '2099-01-01T00:00:00Z', tracks: [{ playbackRef: 'ref-1' }] });
      }
      bodies.push(JSON.parse(init.body));
      if (bodies.length === 1) await inFlight.promise;
      return jsonResponse({ protocol: 1, claimToken: 'departing-claim', expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000 });
    },
  });
  const settle = () => new Promise((resolve) => setImmediate(resolve));

  currentTime = 30;
  context.publishPlaybackPositionSoon();
  await settle();
  assert.equal(bodies.length, 1, 'the first seek waits for no timer');
  assert.deepEqual(bodies[0].position, { ms: 30000, durationMs: 300000 });

  for (let seconds = 31; seconds <= 90; seconds += 1) {
    currentTime = seconds;
    context.publishPlaybackPositionSoon();
  }
  const waiting = [...timers.values()].filter(({ delay }) => delay <= 250);
  assert.equal(waiting.length, 1, 'one timer, however many seeks');
  const published = waiting[0].callback();
  inFlight.resolve();
  await published;
  await settle();
  assert.equal(bodies.length, 2, 'sixty-one seeks, two requests');
  assert.deepEqual(bodies[1].position, { ms: 90000, durationMs: 300000 });
});

test('a publish is not lost when another renewal takes its turn first', async () => {
  const bodies = [];
  const gates = [deferred(), deferred()];
  let currentTime = 10;
  const { context } = loadHelper({
    state: activeOwnershipState(),
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime, duration: 300 }),
    fetch: async (url, init = {}) => {
      if (url === '/playback/refs') {
        return jsonResponse({ protocol: 1, expiresAt: '2099-01-01T00:00:00Z', tracks: [{ playbackRef: 'ref-1' }] });
      }
      bodies.push(JSON.parse(init.body));
      if (gates[bodies.length - 1]) await gates[bodies.length - 1].promise;
      return jsonResponse({ protocol: 1, claimToken: 'departing-claim', expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000 });
    },
  });
  const settle = () => new Promise((resolve) => setImmediate(resolve));

  void context.refreshPlaybackOwnershipClaim();
  await settle();
  // The heartbeat is waiting on the same request, and gets the turn.
  void context.state.player.ownership.pendingOperation.then(() => context.refreshPlaybackOwnershipClaim());
  context.publishPlaybackPositionSoon();
  gates[0].resolve();
  await settle();
  currentTime = 90;
  gates[1].resolve();
  for (let turn = 0; turn < 4; turn += 1) await settle();

  assert.equal(bodies.length, 3);
  assert.deepEqual(bodies[2].position, { ms: 90000, durationMs: 300000 });
});

// A renewal during a switch: the pressed song is claimed, but the player's current song is still the old
// one until the new stream starts. Renewing that one handed the previous song to Play here.
test('a renewal while a switch is pending never gives the claim back to the previous song', async () => {
  const refs = deferred();
  const puts = [];
  const state = activeOwnershipState();
  const next = { ...localTrack, src: '/track?path=next.flac', path: 'C:/Music/next.flac', title: 'Next Track' };
  state.player.selectedTrack = next;
  const { context } = loadHelper({
    state,
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 127, duration: 195, src: localTrack.src }),
    fetch: async (url, init = {}) => {
      const body = JSON.parse(init.body);
      if (url === '/playback/refs') {
        if (body.tracks[0].path === next.path) await refs.promise;
        return jsonResponse({ protocol: 1, expiresAt: '2099-01-01T00:00:00Z', tracks: [{ playbackRef: `ref:${body.tracks[0].path}` }] });
      }
      puts.push(body);
      return jsonResponse({ protocol: 1, claimToken: 'departing-claim', expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000 });
    },
  });

  const switching = context.claimPlaybackOwnership(next);
  const heartbeat = context.refreshPlaybackOwnershipClaim();
  refs.resolve();
  await switching;
  await heartbeat;

  assert.equal(puts.at(-1).track.title, 'Next Track', 'the claim still names the pressed song');
  assert.equal('position' in puts.at(-1), false, "and never carries the previous song's place");
});

function handoverHolder({ sounding, paused = false, claim } = {}) {
  const order = [];
  const answers = [];
  const refs = [];
  const state = activeOwnershipState();
  state.player.ownership.activeClaim = claim === undefined ? {
    claimToken: 'departing-claim', leaseDeadline: Infinity, path: localTrack.path,
    referenceExpiresAt: '2099-01-01T00:00:00Z', track: { playbackRef: 'departing-ref' },
  } : claim;
  const { context } = loadHelper({
    state,
    getPlayerPlaybackSnapshot: () => ({ paused, ended: false, currentTime: 117.6, duration: 195, src: localTrack.src }),
    getSoundingStreamingPlayback: () => sounding || { track: localTrack, seconds: 117.6, durationSeconds: 195 },
    cancelPendingPlayerSelection: () => order.push('cancel'),
    pauseStreamingPlayback: () => { order.push('stop'); },
    stopStreamingPlayback: () => { order.push('socket closed'); },
    sendStreamingHandoverAnswer: (message) => { order.push('answer'); answers.push(message); return true; },
    fetch: async (url, init = {}) => {
      if (url !== '/playback/refs') throw new Error(`unexpected request ${url}`);
      refs.push(JSON.parse(init.body).tracks[0].path);
      return jsonResponse({ protocol: 1, expiresAt: '2099-01-01T00:00:00Z', tracks: [{ playbackRef: 'fetched-ref' }] });
    },
  });
  return { context, state, order, answers, refs };
}

// Confirmed handover: Play here asks the playing tab, which stops and says what sounds.
test('asked by Play here elsewhere, the playing tab cancels a pending switch, stops, then answers its place', async () => {
  const { context, state, order, answers, refs } = handoverHolder();
  await context.answerPlaybackHandover('request-1');
  assert.deepEqual(order, ['cancel', 'stop', 'answer']);
  assert.equal(answers[0].type, 'handover-answer');
  assert.equal(answers[0].requestId, 'request-1');
  assert.equal(answers[0].claimToken, 'departing-claim');
  assert.equal(answers[0].track.playbackRef, 'departing-ref');
  assert.equal(JSON.stringify(answers[0].position), JSON.stringify({ ms: 117600, durationMs: 195000 }));
  assert.equal('path' in answers[0].track, false, 'no path crosses the socket');
  assert.deepEqual(refs, [], 'the claimed song needs no reference request');
  assert.equal(state.player.ownership.blockedReason, 'playing_in_another_tab', 'it shows Play here at once');
});

test('during a switch it answers the song still sounding, not the one it claimed for the switch', async () => {
  const old = { src: '/track?path=old.flac', path: 'C:/Music/old.flac', title: 'Still Sounding', artist: 'A', album: 'B' };
  const { context, answers, state } = handoverHolder({ sounding: { track: old, seconds: 88.2, durationSeconds: 240 } });
  state.player.selectedTrack = { ...localTrack, title: 'Pressed' };
  await context.answerPlaybackHandover('request-2');
  assert.equal(answers[0].track.title, 'Still Sounding');
  assert.equal(answers[0].track.playbackRef, 'fetched-ref');
  assert.equal(answers[0].position.ms, 88200);
});

// Hosted FTC-PLAYBACK-TAKEOVER-006 (run 46812421634, 2026-12-02): the audio thread cut over to the pressed song
// while it fell silent, so the answer named that song at 0:00 though the old one at 0:19 was the last heard.
test('a switch that cuts over while it falls silent was never heard: it answers the song that sounded', async () => {
  const old = { src: '/track?path=old.flac', path: 'C:/Music/old.flac', title: 'Still Sounding', artist: 'A', album: 'B' };
  const pressed = { ...localTrack, title: 'Pressed' };
  let silenced = false;
  const { context, answers } = handoverHolder();
  context.getSoundingStreamingPlayback = () => (silenced
    ? { track: pressed, seconds: 0, durationSeconds: 195 }
    : { track: old, seconds: 19.2, durationSeconds: 60 });
  context.silenceStreamingPlaybackForHandover = async () => {
    silenced = true;
    return async () => true;
  };
  await context.answerPlaybackHandover('request-4');
  assert.equal(answers[0].track.title, 'Still Sounding');
  assert.equal(answers[0].position.ms, 19200);
});

test('a tab that just paused answers its paused place with the claim it gave back', async () => {
  const { context, state, answers, order } = handoverHolder({ paused: true, claim: null });
  state.player.ownership.releasedClaim = {
    claimToken: 'released-claim', path: localTrack.path,
    referenceExpiresAt: '2099-01-01T00:00:00Z', track: { playbackRef: 'departing-ref' },
  };
  await context.answerPlaybackHandover('request-3');
  assert.equal(answers[0].claimToken, 'released-claim');
  assert.equal(answers[0].position.ms, 117600);
  assert.equal(order.includes('answer'), true);
});

test('a tab with no claim and nothing sounding says it is silent, so the press need not wait', async () => {
  const { context, answers } = handoverHolder({ claim: null, paused: true });
  await context.answerPlaybackHandover('request-9');
  assert.equal(JSON.stringify(answers), JSON.stringify([{ type: 'handover-silent', requestId: 'request-9' }]));
});

test('a silent tab that cannot name its song says it is silent', async () => {
  const unnamed = { src: '/track?path=other.flac', path: 'C:/Music/other.flac', title: 'Other', artist: 'A', album: 'B' };
  const { context, answers } = handoverHolder({ sounding: { track: unnamed, seconds: 3, durationSeconds: 100 } });
  context.fetch = async () => { throw new Error('offline'); };
  await context.answerPlaybackHandover('request-10');
  assert.equal(JSON.stringify(answers), JSON.stringify([{ type: 'handover-silent', requestId: 'request-10' }]));
});

// The two tabs never sound at once. In one browser they tell each other directly.
test('a tab told by another tab of this browser that it took over stops without asking the server', async () => {
  const { context, stopStreamingPlaybackCalls } = loadHelper({
    state: activeOwnershipState(),
    fetch: () => new Promise(() => {}),
  });
  context.state.player.ownership.activeClaim = { claimToken: 'mine', path: localTrack.path, leaseDeadline: Infinity };
  context.receivePlaybackOwnershipMessage({
    data: { type: 'taken-over', clientId: context.getPlaybackOwnershipTabId() },
  });
  assert.deepEqual(stopStreamingPlaybackCalls, ['ownership-takeover']);
  assert.equal(context.state.player.ownership.blockedReason, 'playing_in_another_tab');
});

test('a tab that is not the one taken over, as of another account, is not stopped by that', async () => {
  const { context, stopStreamingPlaybackCalls } = loadHelper({
    state: activeOwnershipState(),
    fetch: () => new Promise(() => {}),
  });
  context.state.player.ownership.activeClaim = { claimToken: 'mine', path: localTrack.path, leaseDeadline: Infinity };
  context.receivePlaybackOwnershipMessage({
    data: { type: 'taken-over', clientId: '6b1f2e0a-9c4d-4e53-8a77-2f0d9e8c1b22' },
  });
  assert.deepEqual(stopStreamingPlaybackCalls, []);
});

test('Play here names the tab it took over to this browser, before it starts', async () => {
  const order = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    playTrackFromPayload: async () => { order.push('start'); return true; },
    fetch: async () => jsonResponse({ protocol: 1, claimToken: 'taker-claim', expiresAt: '2099-01-01T00:00:00Z',
      leaseMs: 30000, confirmed: false, previousClientId: 'the-holder', path: 'C:/Music/their.flac',
      track: { playbackRef: 'their-ref', title: 'Their Song', artist: 'Them', album: 'B', artworkUrl: null } }),
  });
  context.state.player.ownership.channel = { postMessage: (message) => {
    if (message.type === 'taken-over') order.push(message.clientId);
  } };
  await context.takeOverPlaybackHere();
  assert.deepEqual(order, ['the-holder', 'start']);
});

test('a tab that cannot prove its output silent pauses and does not answer', async () => {
  const { context, order, answers } = handoverHolder();
  context.silenceStreamingPlaybackForHandover = async () => null;
  await context.answerPlaybackHandover('request-7');
  assert.deepEqual(order, ['cancel', 'stop']);
  assert.deepEqual(answers, [], 'nobody may start on a guess of silence');
});

test('a tab played again before its output drained does not answer', async () => {
  const { context, answers } = handoverHolder();
  context.silenceStreamingPlaybackForHandover = async () => async () => false;
  await context.answerPlaybackHandover('request-8');
  assert.deepEqual(answers, []);
});

test('a tab that holds and gave back no claim answers nothing', async () => {
  const { context, answers } = handoverHolder({ claim: null });
  await context.answerPlaybackHandover('request-4');
  assert.deepEqual(answers, []);
});

// Plays never overlap, and a refused press never leaves the holder stopped.
for (const [name, here, paused, playsOn] of [
  ['was refused', true, false, true],
  ['went through', false, false, false],
  ['was refused for a tab that was paused', true, true, false],
]) {
  test(`a press that ${name}: the asked tab ${playsOn ? 'plays on, as a new claim' : 'stays silent'}`, async () => {
    const { context } = handoverHolder({ paused });
    const resumed = [];
    await context.answerPlaybackHandover('request-5');
    assert.equal(context.holdsPlaybackClaim(), false, 'the token it answered with is never sounded on again');
    context.getPlayerPlaybackSnapshot = () => ({ paused: true, ended: false, currentTime: 117.6, duration: 195 });
    context.togglePlayerPlayback = () => { resumed.push(context.state.player.ownership.activeClaim); };
    context.fetch = async () => jsonResponse({ protocol: 1, is_playing_here: here, is_playing_elsewhere: !here,
      track: { title: 'Theirs' } });

    await context.settlePlaybackHandover();

    assert.deepEqual(resumed, playsOn ? [null] : []);
  });
}

// Hosted FTC-PLAYBACK-TAKEOVER-006 (run 46857320909, 2026-12-02): asked during a switch, the tab handed on and
// later took playback back with Play here; the word on the first press came only then, and it played the song
// pressed for that switch from its start instead of what it had just taken over.
test('a press settled after this tab took playback over since replays nothing of the earlier hand-over', async () => {
  const { context, state } = handoverHolder();
  const replayed = [];
  state.player.selectedTrack = { ...localTrack, title: 'Pressed For The Switch' };
  await context.answerPlaybackHandover('request-13');
  state.player.ownership.activeClaim = { claimToken: 'taken-over-since', leaseDeadline: Infinity,
    path: 'C:/Music/theirs.flac', referenceExpiresAt: '2099-01-01T00:00:00Z', track: { playbackRef: 'theirs' } };
  context.getPlayerPlaybackSnapshot = () => ({ paused: true, ended: false, currentTime: 0, duration: 300 });
  context.playTrackFromPayload = async (track) => { replayed.push(track.title); return true; };
  context.togglePlayerPlayback = () => { replayed.push('resumed'); };
  context.fetch = async () => jsonResponse({ protocol: 1, is_playing_here: true, is_playing_elsewhere: false });

  await context.settlePlaybackHandover();

  assert.deepEqual(replayed, []);
  assert.equal(state.player.ownership.activeClaim.claimToken, 'taken-over-since');
});

// Hosted FTC-PLAYBACK-TAKEOVER-006 (run 47339254009, 2026-12-04): asked during a switch, the tab fell silent and
// answered, then the switch's own claim was granted before the server moved playback to the taker. It sounded
// that song until the taker's claim was read, and the two browsers sounded together for 3 ms.
function switchGrantedWhileAsked() {
  const harness = handoverHolder();
  const permissions = [];
  harness.context.syncStreamingSoundPermission = () => permissions.push(harness.context.playbackSoundPermission());
  const grant = async () => {
    harness.context.fetch = async () => jsonResponse({ protocol: 1, claimToken: 'switch-claim',
      expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000 });
    assert.equal(await harness.context.claimPlaybackOwnership({ ...localTrack, title: 'Pressed For The Switch' }), true);
  };
  return { ...harness, permissions, grant };
}

test('a song claimed after this tab answered Play here elsewhere never sounds, and goes to the taker with the press', async () => {
  const { context, state, permissions, grant, answers } = switchGrantedWhileAsked();
  await context.answerPlaybackHandover('request-14');
  assert.equal(answers[0].type, 'handover-answer');
  await grant();
  assert.equal(state.player.ownership.activeClaim.claimToken, 'switch-claim');
  assert.equal(permissions.every(({ untilMs, forMs }) => untilMs === 0 && forMs === 0), true,
    'no moment of sound while the press is not over');

  const stopped = [];
  context.pauseStreamingPlayback = () => {};
  context.stopStreamingPlayback = (reason) => { stopped.push(reason); };
  context.fetch = async () => jsonResponse({ protocol: 1, is_playing_here: false, is_playing_elsewhere: true,
    track: { title: 'Theirs' } });
  await context.settlePlaybackHandover(true);

  assert.equal(state.player.ownership.activeClaim, null, 'the press took that song over');
  assert.deepEqual(stopped.slice(0, 1), ['ownership-takeover']);
  assert.equal(state.player.ownership.blockedReason, 'playing_in_another_tab');
  assert.equal(permissions.every(({ untilMs, forMs }) => untilMs === 0 && forMs === 0), true);
});

test('a switch press granted while asked and still waiting for its paint never starts once the press takes it over', async () => {
  // Hosted FTC-PLAYBACK-TAKEOVER-006: the press claimed its song while Play here elsewhere asked, waited for
  // the frame that shows it, and started the song muted after the taker won; the next Play here unmuted it.
  const { context, grant } = switchGrantedWhileAsked();
  let selection = 0;
  context.cancelPendingPlayerSelection = () => { selection += 1; };
  await context.answerPlaybackHandover('request-16');
  await grant();
  const pressToken = selection;
  const paint = deferred();
  const starts = [];
  const press = paint.promise.then(() => {
    if (pressToken === selection) starts.push('Pressed For The Switch');
  });
  context.pauseStreamingPlayback = () => {};
  context.stopStreamingPlayback = () => {};
  context.fetch = async () => jsonResponse({ protocol: 1, is_playing_here: false, is_playing_elsewhere: true,
    track: { title: 'Theirs' } });

  await context.settlePlaybackHandover(true);
  paint.resolve();
  await press;

  assert.deepEqual(starts, [], 'the press whose claim went to the taker never starts its stream');
});

test('a song claimed while asked sounds once the press is refused', async () => {
  const { context, state, permissions, grant } = switchGrantedWhileAsked();
  await context.answerPlaybackHandover('request-15');
  await grant();
  assert.equal(permissions.at(-1).untilMs, 0);
  context.fetch = async () => jsonResponse({ protocol: 1, is_playing_here: true, is_playing_elsewhere: false });

  await context.settlePlaybackHandover(false);

  assert.equal(state.player.ownership.activeClaim.claimToken, 'switch-claim');
  assert.equal(permissions.at(-1).untilMs > 0, true, 'it plays on');
  context.state.player.ownership.askedToStop = true;
  context.updatePlaybackSoundPermission();
  assert.equal(permissions.at(-1).untilMs > 0, true, 'asked again, it fades out as any song that sounds');
});

test('an asked tab that never hears the press is over sounds only once the server says it plays here', async () => {
  const { context, state, permissions, grant } = switchGrantedWhileAsked();
  await context.answerPlaybackHandover('request-16');
  await grant();
  context.fetch = async () => { throw new Error('offline'); };
  await context.settlePlaybackHandover();
  assert.equal(permissions.at(-1).untilMs, 0, 'a failed read lifts nothing');
  context.fetch = async () => jsonResponse({ protocol: 1, is_playing_here: true, is_playing_elsewhere: false });

  await context.settlePlaybackHandover();

  assert.equal(state.player.ownership.activeClaim.claimToken, 'switch-claim');
  assert.equal(permissions.at(-1).untilMs > 0, true);
});

test('told the press is over while still falling silent, the asked tab still plays on', async () => {
  const { context } = handoverHolder();
  const drained = deferred();
  const resumed = [];
  context.silenceStreamingPlaybackForHandover = async () => async () => drained.promise;
  const answering = context.answerPlaybackHandover('request-11');
  await new Promise((resolve) => setImmediate(resolve));
  context.getPlayerPlaybackSnapshot = () => ({ paused: true, ended: false, currentTime: 117.6, duration: 195 });
  context.togglePlayerPlayback = () => { resumed.push(true); };
  context.fetch = async () => jsonResponse({ protocol: 1, is_playing_here: true, is_playing_elsewhere: false });

  const settled = context.settlePlaybackHandover();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(resumed, [], 'not while its answer may still go out');
  drained.resolve(true);
  await answering;
  await settled;

  assert.deepEqual(resumed, [true]);
});

test('a tab with nothing to hand on says it is silent only once its output drained', async () => {
  const { context, answers } = handoverHolder({ claim: null, paused: true });
  const drained = deferred();
  context.drainStreamingOutput = () => drained.promise;
  const answering = context.answerPlaybackHandover('request-12');
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(answers, []);
  drained.resolve();
  await answering;
  assert.equal(answers[0].type, 'handover-silent');
});

test('an unanswered Play here is refused with the toast there is, and starts nothing', async () => {
  const toasts = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    showToast: (text) => toasts.push(text),
    playTrackFromPayload: async () => assert.fail('nothing starts without proof'),
    fetch: async (_url, init = {}) => (init.method === 'PUT'
      ? jsonResponse({}, { ok: false, status: 409 })
      : jsonResponse({ protocol: 1, is_playing_elsewhere: true, track: { title: 'Theirs' } })),
  });

  assert.equal(await context.takeOverPlaybackHere(), false);
  assert.deepEqual(toasts, ['Playback is active in another tab.']);
});

test('Play here is one confirmed request and starts exactly at the place the playing tab answered', async () => {
  const requests = [];
  const started = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    playTrackFromPayload: async (track, options) => { started.push({ track, options }); return true; },
    fetch: async (url, init = {}) => {
      requests.push({ url, body: init.body ? JSON.parse(init.body) : null });
      return jsonResponse({ protocol: 1, claimToken: 'taker-claim', expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000,
        confirmed: true, path: 'C:/Music/their.flac',
        track: { playbackRef: 'their-ref', title: 'Their Song', artist: 'Them', album: 'Their Album', artworkUrl: null },
        position: { ms: 117600, durationMs: 195000 } });
    },
  });

  assert.equal(await context.takeOverPlaybackHere(), true);

  assert.equal(requests.length, 1, 'no read before it and no claim after it');
  assert.equal(requests[0].url, '/playback/state');
  assert.equal(requests[0].body.confirm, true);
  assert.equal(requests[0].body.takeover, true);
  assert.equal('track' in requests[0].body, false);
  assert.equal(started[0].track.path, 'C:/Music/their.flac');
  assert.equal(started[0].options.startSeconds, 117.6);
  assert.equal(started[0].options.ownershipClaimed, true);
});

test('a Play here on a song the other device reported at its end starts it from 0:00, in one takeover request', async () => {
  // The server hands on the song's start for a place at or past its end; the place shown here is not where it starts.
  const requests = [];
  const started = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    playTrackFromPayload: async (track, options) => { started.push({ track, options }); return true; },
    fetch: async (url, init = {}) => {
      requests.push({ url, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null });
      return jsonResponse({ protocol: 1, claimToken: 'taker-claim', expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000,
        confirmed: true, path: 'C:/Music/their.flac',
        track: { playbackRef: 'their-ref', title: 'Their Song', artist: 'Them', album: 'Their Album', artworkUrl: null },
        position: { ms: 0, durationMs: 195000 } });
    },
  });
  context.syncMirroredPlaybackState({ protocol: 1, is_playing_here: false, is_playing_elsewhere: true,
    track: { playbackRef: 'their-ref', title: 'Their Song', artist: 'Them', album: 'Their Album', artworkUrl: null },
    position: { ms: 195000, durationMs: 195000 } });

  assert.equal(await context.takeOverPlaybackHere(), true);

  assert.deepEqual(requests.map(({ method, url }) => [method, url]), [['PUT', '/playback/state']]);
  assert.equal(requests[0].body.takeover, true);
  assert.equal(requests[0].body.confirm, true);
  assert.equal(started.length, 1);
  assert.equal(started[0].options.startSeconds, 0);
  assert.equal(started[0].track.durationSeconds, 195);
});

test('two Play here presses at once send one request', async () => {
  let requests = 0;
  const { context } = loadHelper({
    state: playingElsewhereState(),
    playTrackFromPayload: async () => true,
    fetch: async () => {
      requests += 1;
      return jsonResponse({ protocol: 1, claimToken: 'taker-claim', expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000,
        confirmed: true, path: 'C:/Music/their.flac', position: { ms: 1000, durationMs: 195000 },
        track: { playbackRef: 'their-ref', title: 'Their Song', artist: 'Them', album: 'B', artworkUrl: null } });
    },
  });
  await Promise.all([context.takeOverPlaybackHere(), context.takeOverPlaybackHere()]);
  assert.equal(requests, 1);
});

test('a second release keeps the claim a just-paused tab answers with', async () => {
  const { context } = loadHelper({ state: activeOwnershipState(), fetch: async () => jsonResponse({ protocol: 1 }) });
  await context.releasePlaybackOwnership();
  await context.releasePlaybackOwnership();
  assert.equal(context.state.player.ownership.releasedClaim?.claimToken, 'departing-claim');
});

test('asked during its first start, a tab with nothing sounding answers that start and its place', async () => {
  const { context, state, answers } = handoverHolder();
  context.getSoundingStreamingPlayback = () => null;
  state.player.current = null;
  state.player.selectedTrack = { ...localTrack, durationSeconds: 195 };
  state.player.selectedStartSeconds = 87;
  await context.answerPlaybackHandover('request-6');
  assert.equal(answers[0].track.playbackRef, 'departing-ref');
  assert.equal(answers[0].position.ms, 87000);
});

test('Play here on a song that cannot be opened here says so', async () => {
  const toasts = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    showToast: (text) => toasts.push(text),
    fetch: async (url, init = {}) => (init.method === 'PUT'
      ? jsonResponse({}, { ok: false, status: 422 })
      : jsonResponse({ protocol: 1, is_playing_elsewhere: true, track: { title: 'Their Song' } })),
  });
  assert.equal(await context.takeOverPlaybackHere(), false);
  assert.deepEqual(toasts, ['That song cannot be opened here.']);
});

test('inside the app Play here waits to learn whether Android plays before it chooses how to take over', async () => {
  let engine = null;
  const surfaces = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    playbackEngineHandshake: () => Promise.resolve().then(() => {
      engine = { holdsOwnClaim: true, takesOver: () => true,
        claimClientId: () => '0c8f5a54-2d1e-4b7a-9a43-6f2d8b1c3e70', ownsPlayback: () => false };
    }),
    currentPlaybackEngine: () => engine,
    playTrackFromPayload: async () => true,
    fetch: async (url, init = {}) => {
      if (init.body) surfaces.push(JSON.parse(init.body).clientSurface);
      return jsonResponse({ protocol: 1, is_playing_elsewhere: false });
    },
  });
  await context.takeOverPlaybackHere();
  assert.equal(surfaces[0], 'mobile', 'Android takes over as the phone');
});

test('a renewal refused because another client took over shows that client as playing elsewhere', async () => {
  const requests = [];
  const { context } = loadHelper({
    state: activeOwnershipState(),
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 5, duration: 60 }),
    fetch: async (url, init = {}) => {
      if (url === '/playback/refs') {
        return jsonResponse({ protocol: 1, expiresAt: '2099-01-01T00:00:00Z', tracks: [{ playbackRef: 'ref-1' }] });
      }
      requests.push(init.method || 'GET');
      if ((init.method || 'GET') === 'PUT') return jsonResponse({}, { ok: false, status: 409 });
      return jsonResponse({ protocol: 1, is_playing_elsewhere: true,
        track: { title: 'Taken Song', artist: 'Them', album: 'Their Album', artworkUrl: null } });
    },
  });

  assert.equal(await context.refreshPlaybackOwnershipClaim(localTrack), false);

  assert.deepEqual(requests, ['PUT', 'GET']);
  assert.equal(context.isPlaybackPlayingElsewhere(), true);
  assert.equal(context.getMirroredPlaybackTrack().title, 'Taken Song');
});

test('a give-back nobody answered is sent again until it is answered', async () => {
  let offline = true;
  let heartbeat = null;
  const released = [];
  const { context } = loadHelper({
    state: activeOwnershipState(),
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false, currentTime: 5 }),
    setInterval: (callback) => { heartbeat = callback; return 1; },
    fetch: async (_url, init = {}) => {
      if (init.method !== 'DELETE') return jsonResponse({ protocol: 1, is_playing_elsewhere: false });
      if (offline) throw new TypeError('Failed to fetch');
      assert.equal(init.keepalive, true, 'a closing page still delivers it');
      released.push(JSON.parse(init.body).claimToken);
      return jsonResponse({ protocol: 1 });
    },
  });
  context.startPlaybackOwnershipHeartbeat();
  await context.releasePlaybackOwnership();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(released, []);

  offline = false;
  heartbeat();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(released, ['departing-claim']);
});

test('a claim lost without a takeover is given back only after the audio stopped', async () => {
  const stopped = deferred();
  const released = [];
  const { context } = loadHelper({
    state: activeOwnershipState(),
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 5 }),
    stopStreamingPlayback: () => stopped.promise,
    fetch: async (url, init = {}) => {
      if (url === '/playback/refs') return jsonResponse({}, { ok: false, status: 404 });
      if (init.method === 'DELETE') released.push(JSON.parse(init.body).claimToken);
      return jsonResponse({ protocol: 1 });
    },
  });

  assert.equal(await context.refreshPlaybackOwnershipClaim(localTrack), false);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(released, [], 'not while it may still sound');

  stopped.resolve();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(released, ['departing-claim']);
});

test('a claim held by a tab that is not playing is given back', async () => {
  let heartbeat = null;
  const released = [];
  const paused = [];
  const { context } = loadHelper({
    state: activeOwnershipState(),
    pauseStreamingPlayback: async () => { paused.push(true); },
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false, currentTime: 5 }),
    setInterval: (callback) => { heartbeat = callback; return 1; },
    fetch: async (_url, init = {}) => {
      if (init.method === 'DELETE') released.push(JSON.parse(init.body).claimToken);
      return jsonResponse({ protocol: 1, is_playing_here: true });
    },
  });
  context.startPlaybackOwnershipHeartbeat();

  heartbeat();
  heartbeat();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(released, [], 'a pause first drains its listen writes');
  heartbeat();
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(released, ['departing-claim'], 'with no lease to lapse it would lock every client');
  assert.deepEqual(paused, [true], 'a start the browser held back cannot sound after the give-back');
});

test('a paused tab that closes says it is silent', async () => {
  const released = [];
  const { context } = loadHelper({
    state: activeOwnershipState(),
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false, currentTime: 5 }),
    setSessionStorageItem: () => true,
    fetch: async (_url, init = {}) => {
      if (init.method === 'DELETE') released.push(JSON.parse(init.body).claimToken);
      return jsonResponse({ protocol: 1 });
    },
  });

  context.keepPlaybackClaimForThisTab();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(released, ['departing-claim']);
  assert.equal(context.holdsPlaybackClaim(), false, 'back from the page cache it asks before it sounds');
});

for (const [name, answer, allowed] of [
  ['nobody plays', { protocol: 1, is_playing_elsewhere: false }, true],
  ['another client may sound', { protocol: 1, is_playing_elsewhere: true, track: { title: 'Theirs' } }, false],
]) {
  test(`an app with its own claim is let start only on the server's word: ${name}`, async () => {
    const toasts = [];
    const { context } = loadHelper({
      currentPlaybackEngine: () => ({ holdsOwnClaim: true, claimClientId: () => 'app-client', ownsPlayback: () => false }),
      showToast: (message) => toasts.push(message),
      fetch: async () => {
        if (!answer) throw new TypeError('Failed to fetch');
        return jsonResponse(answer);
      },
    });

    assert.equal(await context.claimPlaybackOwnership(localTrack), allowed);
    assert.equal(toasts.length, allowed ? 0 : 1);
  });
}

test('an app that owns playback switches without asking', async () => {
  const { context } = loadHelper({
    currentPlaybackEngine: () => ({ holdsOwnClaim: true, claimClientId: () => 'app-client', ownsPlayback: () => true }),
    fetch: async () => assert.fail('no request'),
  });

  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
});

test('a page that said it is leaving has no claim to sound on before the server answers', async () => {
  const state = activeOwnershipState();
  state.player.ownership.handoffAttempted = true;
  const { context } = loadHelper({ state });

  assert.equal(context.holdsPlaybackClaim(), false);
});

test('a taken-over tab identity is not confused with the claim its previous page left', async () => {
  const stored = JSON.stringify({ clientId: '0c8f5a54-2d1e-4b7a-9a43-6f2d8b1c3e70', claimToken: 'P'.repeat(43) });
  const offered = [];
  const { context } = loadHelper({
    state: playingElsewhereState(),
    getSessionStorageItem: (key) => (key === 'albumhaven.playbackSameTab.v1' ? stored : ''),
    removeSessionStorageItem: () => {},
    playTrackFromPayload: async () => true,
    fetch: async (url, init = {}) => {
      if (url === '/playback/refs') {
        return jsonResponse({ protocol: 1, expiresAt: '2099-01-01T00:00:00Z', tracks: [{ playbackRef: 'ref-1' }] });
      }
      if (init.method === 'PUT') offered.push(JSON.parse(init.body).claimToken);
      return jsonResponse({ protocol: 1, claimToken: 'taker-claim', expiresAt: '2099-01-01T00:00:00Z', leaseMs: 30000,
        path: 'C:/Music/their.flac', track: { playbackRef: 'their-ref', title: 'Theirs', artist: '', album: '' } });
    },
  });
  await context.takeOverPlaybackHere();
  context.state.player.ownership.activeClaim = null;

  await context.claimPlaybackOwnership(localTrack);

  assert.equal(offered.at(-1), null);
});

for (const first of [true, false]) {
  test(`a refused press that stopped a ${first ? 'first start' : 'switch'} plays the pressed song on`, async () => {
    const { context, state } = handoverHolder();
    const pressed = { ...localTrack, title: 'Pressed', durationSeconds: 195 };
    if (first) {
      context.getSoundingStreamingPlayback = () => null;
      state.player.current = null;
    }
    state.player.selectedTrack = pressed;
    state.player.selectedStartSeconds = 87;
    await context.answerPlaybackHandover('request-13');
    const played = [];
    context.playTrackFromPayload = async (track, options) => { played.push([track.title, options.startSeconds]); };
    context.getPlayerPlaybackSnapshot = () => ({ paused: true, ended: false, currentTime: 0, duration: 195 });
    context.fetch = async () => jsonResponse({ protocol: 1, is_playing_here: true, is_playing_elsewhere: false });

    await context.settlePlaybackHandover();

    assert.deepEqual(played, [['Pressed', 87]]);
    assert.equal(state.player.ownership.unreleasedClaim?.claimToken, 'departing-claim', 'given back if it cannot');
  });
}

// The shortened wait, 5 minutes without the server, and an outage start waits.
function claimingTab(answer, overrides = {}) {
  const clock = { monotonic: 1_000 };
  const requests = [];
  const permissions = [];
  const timers = [];
  let heartbeat = null;
  const loaded = loadHelper({
    performance: { now: () => clock.monotonic },
    Date: class extends Date { static now() { return 50_000_000 + clock.monotonic; } },
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    setInterval: (callback) => { heartbeat = callback; return 1; },
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 0, duration: 0 }),
    syncStreamingSoundPermission: () => permissions.push(loaded.context.playbackSoundPermission()),
    fetch: async (url, init = {}) => {
      const body = init.body ? JSON.parse(init.body) : null;
      requests.push({ method: init.method || 'GET', url, body });
      if (init.method === 'GET') return jsonResponse({ protocol: 1, is_playing_elsewhere: false });
      if (init.method === 'DELETE') return jsonResponse({ protocol: 1 });
      return answer({ clock, body }) || jsonResponse({ protocol: 1, claimToken: 'granted', leaseMs: 30_000,
        expiresAt: '2099-01-01T00:00:00Z', playbackRef: 'issued', referenceExpiresAt: '2099-01-01T00:00:00Z' });
    },
    ...overrides,
  });
  loaded.context.state.player.current = localTrack;
  const askAgain = () => timers.filter(({ delay }) => delay === 2_000).at(-1).callback();
  return { ...loaded, clock, requests, permissions, timers, askAgain, heartbeat: () => heartbeat() };
}

test('a start is one request: it names its song and is issued the reference', async () => {
  const tab = claimingTab(() => null);

  assert.equal(await tab.context.claimPlaybackOwnership(localTrack), true);

  assert.equal(tab.requests.length, 1);
  assert.equal(tab.requests[0].url, '/playback/state');
  assert.equal(tab.requests[0].body.track.path, localTrack.path);
  assert.equal('playbackRef' in tab.requests[0].body.track, false);
  // No promise to fall silent by a time: a press elsewhere asks this tab instead.
  assert.equal('silencesItself' in tab.requests[0].body, false);
  const claim = tab.context.state.player.ownership.activeClaim;
  assert.equal(claim.track.playbackRef, 'issued');
  assert.equal('path' in claim.track, false);
});

// FTC-PLAYER-015: a page left just after a start still saves its song, as the claim answer names it by its
// resume token; the queue's other tokens come in their own batch (player-saved-tokens.js).
test('a start keeps the resume token its claim answer brings, so the saved player can name the song at once', async () => {
  const remembered = [];
  const tab = claimingTab(() => jsonResponse({ protocol: 1, claimToken: 'granted', leaseMs: 30_000,
    expiresAt: '2099-01-01T00:00:00Z', playbackRef: 'issued', referenceExpiresAt: '2099-01-01T00:00:00Z',
    resumeToken: 'claim-resume' }), { rememberPlaybackResumeToken: (path, token) => remembered.push([path, token]) });

  assert.equal(await tab.context.claimPlaybackOwnership(localTrack), true);

  assert.deepEqual(remembered, [[localTrack.path, 'claim-resume']]);
  assert.equal(tab.requests.length, 1, 'no second request for it');
});

test('a resume after Pause claims with the reference it had', async () => {
  const tab = claimingTab(() => null);
  await tab.context.claimPlaybackOwnership(localTrack);
  await tab.context.releasePlaybackOwnership();
  tab.requests.length = 0;

  assert.equal(await tab.context.claimPlaybackOwnership(localTrack), true);

  assert.equal(tab.requests.length, 1);
  assert.equal(tab.requests[0].body.track.playbackRef, 'issued');
});

test('a pause gives its claim back at once and once, with no 12 s hold, and Play after it asks the server', async () => {
  const tab = claimingTab(() => null);
  await tab.context.claimPlaybackOwnership(localTrack);
  tab.context.getPlayerPlaybackSnapshot = () => ({ paused: true, ended: false, currentTime: 42, duration: 300 });
  tab.requests.length = 0;
  const timersBefore = tab.timers.length;

  assert.equal(await tab.context.releasePlaybackOwnership(), true);

  assert.deepEqual(tab.requests.map(({ method, body }) => [method, body.claimToken]), [['DELETE', 'granted']]);
  assert.equal(tab.context.holdsPlaybackClaim(), false, 'nothing is held for a Play after the pause');
  assert.deepEqual(tab.timers.slice(timersBefore).map(({ delay }) => delay), [10_000],
    'only the give-back\'s own request deadline, no hold that lapses later');
  // Past where a hold would have lapsed, and past the lease: the heartbeat only reads, and nothing is renewed or
  // given back again.
  tab.clock.monotonic += 31_000;
  tab.heartbeat();
  await Promise.all(tab.timers.map(({ callback }) => callback()));
  assert.deepEqual(tab.requests.filter(({ method }) => method !== 'GET').map(({ method }) => method), ['DELETE']);

  tab.requests.length = 0;
  tab.context.getPlayerPlaybackSnapshot = () => ({ paused: false, ended: false, currentTime: 42, duration: 300 });
  assert.equal(await tab.context.claimPlaybackOwnership(localTrack), true);
  assert.deepEqual(tab.requests.map(({ method, url }) => [method, url]), [['PUT', '/playback/state']]);
  assert.equal(tab.requests[0].body.claimToken, null, 'a new claim, never the given-back one renewed');
});

test('it may sound from its grant on, with no five-minute limit without the server', async () => {
  const tab = claimingTab(({ clock }) => { clock.monotonic += 700; return null; });
  assert.equal(tab.context.playbackSoundPermission().forMs, 0, 'no grant, no sound');

  await tab.context.claimPlaybackOwnership(localTrack);

  const granted = tab.permissions.at(-1);
  assert.equal(granted.forMs, 24 * 60 * 60 * 1000 - 700);
  assert.equal(granted.untilMs, 50_000_000 + 1_000 + 24 * 60 * 60 * 1000);
});

for (const [how, loses] of [
  ['gives its claim back', (context) => context.releasePlaybackOwnership()],
  ['loses its claim', (context) => context.losePlaybackOwnership()],
  ['closes while paused', (context) => {
    context.getPlayerPlaybackSnapshot = () => ({ paused: true, ended: false });
    return context.keepPlaybackClaimForThisTab();
  }],
  ['comes back from the page cache', (context) => {
    context.restorePlaybackOwnershipFromPageCache({ paused: true, ended: false });
  }],
]) {
  test(`a tab that ${how} may no longer sound, at once`, async () => {
    const tab = claimingTab(() => null);
    await tab.context.claimPlaybackOwnership(localTrack);
    assert.ok(tab.permissions.at(-1).forMs > 0);

    await loses(tab.context);

    assert.equal(tab.permissions.at(-1).forMs, 0);
  });
}

test('an unanswered renewal keeps the claim and its first deadline, and an answer extends it', async () => {
  let offline = false;
  const tab = claimingTab(() => { if (offline) throw new TypeError('Failed to fetch'); return null; });
  await tab.context.claimPlaybackOwnership(localTrack);
  const until = tab.context.playbackSoundPermission().untilMs;
  offline = true;
  tab.clock.monotonic += 60_000;

  assert.equal(await tab.context.refreshPlaybackOwnershipClaim(localTrack), false);

  assert.equal(tab.context.state.player.ownership.activeClaim?.claimToken, 'granted', 'no answer is not a refusal');
  assert.deepEqual(tab.stopStreamingPlaybackCalls, []);
  assert.equal(tab.context.playbackSoundPermission().untilMs, until, 'no answer, no more time');

  offline = false;
  assert.equal(await tab.context.refreshPlaybackOwnershipClaim(localTrack), true);
  assert.equal(tab.context.playbackSoundPermission().untilMs, until + 60_000);
});

test('Play with no network plays at once, and holds the claim once the server answers', async () => {
  let offline = true;
  const tab = claimingTab(() => { if (offline) throw new TypeError('Failed to fetch'); return null; });

  assert.equal(await tab.context.claimPlaybackOwnership(localTrack), true, 'it waits for nothing');
  assert.ok(tab.context.playbackSoundPermission().forMs > 0, 'it may sound now');

  offline = false;
  tab.askAgain();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(tab.context.state.player.ownership.activeClaim.claimToken, 'granted');
  assert.ok(tab.context.playbackSoundPermission().forMs > 0);
});

test('Play with no network stops once the server answers that another device plays', async () => {
  let offline = true;
  const tab = claimingTab(() => {
    if (offline) throw new TypeError('Failed to fetch');
    return jsonResponse({ detail: 'Playback is active on another client.' }, { ok: false, status: 409 });
  });
  const stopped = [];
  tab.context.stopStreamingPlayback = async (reason) => { stopped.push(reason); };
  assert.equal(await tab.context.claimPlaybackOwnership(localTrack), true);

  offline = false;
  tab.askAgain();
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(stopped, ['ownership-takeover']);
  assert.equal(tab.context.playbackSoundPermission().forMs, 0);
  assert.equal(tab.context.state.player.ownership.activeClaim, null);
});

test('a Pause while it plays with no network ends it, and a late answer is given back', async () => {
  let offline = true;
  const tab = claimingTab(() => { if (offline) throw new TypeError('Failed to fetch'); return null; });
  await tab.context.claimPlaybackOwnership(localTrack);

  await tab.context.releasePlaybackOwnership();
  assert.equal(tab.context.playbackSoundPermission().forMs, 0);
  const asked = tab.requests.length;
  offline = false;
  tab.askAgain();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(tab.context.state.player.ownership.activeClaim, null);
  assert.equal(tab.requests.length, asked, 'nothing is asked for it any more');
});

test('another tab of this browser playing with no network stops this one, which can hear that much', async () => {
  const tab = claimingTab(() => null);
  await tab.context.claimPlaybackOwnership(localTrack);
  const stopped = [];
  tab.context.stopStreamingPlayback = async (reason) => { stopped.push(reason); };

  await tab.context.receivePlaybackOwnershipMessage({ data: { type: 'playing-without-server', clientId: 'other-tab' } });

  assert.deepEqual(stopped, ['ownership-takeover']);
  assert.equal(tab.context.state.player.ownership.activeClaim, null);
});

test('a held claim switches songs during an outage, inside its five minutes', async () => {
  let offline = false;
  const tab = claimingTab(() => { if (offline) throw new TypeError('Failed to fetch'); return null; });
  await tab.context.claimPlaybackOwnership(localTrack);
  offline = true;

  assert.equal(await tab.context.claimPlaybackOwnership({ ...localTrack, path: 'C:/Music/next.flac' }), true);
  assert.ok(tab.context.playbackSoundPermission().forMs > 0);
});

test('an app start with no network plays at once', async () => {
  let offline = true;
  const timers = [];
  const { context } = loadHelper({
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    currentPlaybackEngine: () => ({ holdsOwnClaim: true, claimClientId: () => 'app-client', ownsPlayback: () => false }),
    fetch: async () => {
      if (offline) throw new TypeError('Failed to fetch');
      return jsonResponse({ protocol: 1, is_playing_elsewhere: false });
    },
  });
  assert.equal(await context.claimPlaybackOwnership(localTrack), true);
  assert.equal(offline, true);
});

for (const [name, envelope, resumes] of [
  ['this tab was just playing', { expiresAt: () => new Date(Date.now() + 10_000).toISOString() }, true],
  ['this tab handed on too long ago, as after a browser restart', { expiresAt: () => new Date(Date.now() - 1).toISOString() }, false],
  ['another tab was playing', null, false],
]) {
  test(`a loaded page resumes by itself only if this tab was playing: ${name}`, () => {
    const stored = envelope && JSON.stringify({
      id: '12345678-1234-4123-8123-123456789abc', token: 'H'.repeat(43), expiresAt: envelope.expiresAt(),
    });
    const { context } = loadHelper({
      crypto: require('node:crypto').webcrypto,
      getSessionStorageItem: (key) => (key === 'albumhaven.playbackHandoff.v1' ? stored || '' : ''),
      removeSessionStorageItem: () => {},
    });

    assert.equal(context.canThisTabResumePlayback(), resumes);
  });
}

// Request-capture contract (tests/ci/bounded-interactions.json): rapid track selections claim
// once, renewal reuses a live reference, and release and refusal each add one bounded request.
const { createRequestCapture, measureInteractionContract } = require('../helpers/request-capture');

test('request capture: playback ownership requests stay on ownership endpoints with one claim per selection burst', async () => {
  const id = 'js:runtime/playback-ownership-helpers.js#playbackOwnershipRequest';
  await measureInteractionContract(id, {
    setup(selections) {
      const session = { refuseClaims: false };
      session.capture = createRequestCapture(async (url, options) => {
        const body = options.body ? JSON.parse(options.body) : null;
        if (url === '/playback/refs') {
          return jsonResponse({ ...protocolFixture.valid.refsResponse, expiresAt: '2099-10-24T00:00:00Z',
            tracks: [{ ...protocolFixture.valid.refsResponse.tracks[0], clientKey: body.tracks[0].clientKey }] });
        }
        if (options.method === 'PUT' && session.refuseClaims) return jsonResponse({ ok: false }, { ok: false, status: 409 });
        if (options.method === 'PUT') return jsonResponse({ ...protocolFixture.valid.claimResponse, expiresAt: '2099-10-23T23:00:30Z' });
        return jsonResponse({ protocol: 1, ok: true });
      });
      session.context = loadHelper({ fetch: session.capture.fetch }).context;
      session.tracks = Array.from({ length: selections }, (_, index) => ({ ...localTrack, path: `C:/Music/${index}.flac` }));
      return session;
    },
    async act(session) {
      const { capture, context, tracks } = session;
      const before = capture.requests.length;
      session.refuseClaims = false;
      const claims = tracks.map(track => context.claimPlaybackOwnership(track));
      assert.equal((await Promise.all(claims)).at(-1), true, 'the latest selection owns playback');
      context.state.player.current = tracks.at(-1);
      assert.equal(await context.refreshPlaybackOwnershipClaim(), true);
      assert.equal(await context.releasePlaybackOwnership(), true);
      session.refuseClaims = true;
      assert.equal(await context.claimPlaybackOwnership(localTrack, { showBlockedToast: false }), false);
      const requests = capture.requests.slice(before).map(({ url, options }) => ({ url, method: options.method }));
      assert.deepEqual(requests.map(({ url, method }) => `${method} ${url.split('?')[0]}`), [
        'PUT /playback/state', 'PUT /playback/state', 'DELETE /playback/state',
        'PUT /playback/state', 'GET /playback/state',
      ]);
      return { requests };
    },
  });
});

// Bounded-interaction contracts (tests/ci/bounded-interactions.json): over a long session the
// heartbeat, other tabs' broadcasts and the lease renewals repaint the player only when the lock,
// its reason or the mirrored track changes, never once per tick.
const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');

function loadCountedOwnership(counter, { ownership = {}, ...overrides } = {}) {
  let heartbeat = null;
  const leaseTimers = [];
  const loaded = loadHelper({
    performance: { now: () => 0 },
    setInterval: (callback) => { counter.count('timers'); heartbeat = callback; return 17; },
    setTimeout: (callback, delay) => {
      if (delay === 30_000) { counter.count('timers'); leaseTimers.push(callback); }
      return leaseTimers.length;
    },
    getPlayerPlaybackSnapshot: () => ({ paused: false, ended: false, currentTime: 0 }),
    updatePlayerUi: () => counter.count('renderCommits'),
    ...overrides,
  });
  Object.assign(loaded.context.state.player.ownership, ownership);
  loaded.context.state.player.current = localTrack;
  return { ...loaded, heartbeat: () => heartbeat(), leaseTimers };
}

function countedOwnershipFetch(counter, { elsewhere = () => null } = {}) {
  return async (url, options = {}) => {
    counter.count('requests');
    const body = options.body ? JSON.parse(options.body) : null;
    if (url === '/playback/refs') {
      return jsonResponse({ protocol: 1, expiresAt: '2099-10-24T00:00:00Z',
        tracks: [{ clientKey: body.tracks[0].clientKey, playbackRef: 'playback-ref-1' }] });
    }
    if (options.method === 'PUT') {
      return jsonResponse({ protocol: 1, claimToken: 'claim-1', expiresAt: '2099-10-23T23:00:30Z', leaseMs: 30_000 });
    }
    const track = elsewhere();
    return jsonResponse(track ? { is_playing_elsewhere: true, track } : { is_playing_elsewhere: false });
  };
}

const flushOwnershipTick = () => new Promise((resolve) => setImmediate(resolve));
const remoteOwnershipTrack = { title: 'Remote Track', artist: 'Remote Artist', album: 'Remote Album', artworkUrl: null };

test('bounded interaction: a playback ownership heartbeat repaints the player only when the lock changes', async () => {
  const run = async (ticks) => {
    const counter = createInteractionCounter();
    const owner = loadCountedOwnership(counter, { fetch: countedOwnershipFetch(counter) });
    assert.equal(await owner.context.claimPlaybackOwnership(localTrack), true);
    let remote = null;
    let mirrorNow = 0;
    const mirror = loadCountedOwnership(counter, {
      fetch: countedOwnershipFetch(counter, { elsewhere: () => remote }),
      performance: { now: () => mirrorNow },
    });
    mirror.context.startPlaybackOwnershipHeartbeat();
    const work = await counter.measure(async () => {
      for (let tick = 0; tick < ticks; tick += 1) {
        owner.heartbeat();
        if (tick === 1) remote = remoteOwnershipTrack;
        mirror.heartbeat();
        mirrorNow += 10_000;
        await flushOwnershipTick();
      }
    });
    assert.equal(owner.context.isActivePlaybackOwner(), true, 'every renewal keeps the claim');
    assert.equal(mirror.context.isPlaybackLockedByAnotherTab(), true);
    assert.equal(mirror.context.getMirroredPlaybackTrack().title, 'Remote Track');
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/playback-ownership-helpers.js#startPlaybackOwnershipHeartbeat',
    small: 6,
    large: 2160,
    run,
    budgets: { renderCommits: 1 },
    growth: { metric: 'renderCommits', largeMinusSmallMax: 0 },
  });
});

test('bounded interaction: ownership broadcasts from other tabs repaint the player only when the lock changes', async () => {
  const run = async (messages) => {
    const counter = createInteractionCounter();
    const channels = [];
    let remote = null;
    const tab = loadCountedOwnership(counter, {
      ownership: { initialized: false },
      fetch: countedOwnershipFetch(counter, { elsewhere: () => remote }),
      BroadcastChannel: class {
        constructor() { this.listeners = []; channels.push(this); }
        addEventListener(type, listener) { counter.count('listeners'); this.listeners.push(listener); }
        postMessage() {}
      },
    });
    tab.context.initPlaybackOwnershipCoordinator();
    await flushOwnershipTick();
    const work = await counter.measure(async () => {
      for (let message = 0; message < messages; message += 1) {
        if (message === messages - 1) remote = remoteOwnershipTrack;
        channels[0].listeners.forEach((listener) => listener({ data: { type: 'changed' } }));
        await flushOwnershipTick();
      }
    });
    assert.equal(tab.context.isPlaybackLockedByAnotherTab(), true, 'the last broadcast mirrors the other tab');
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/playback-ownership-helpers.js#initPlaybackOwnershipCoordinator',
    small: 6,
    large: 2160,
    run,
    budgets: { renderCommits: 1, listeners: 0 },
    growth: { metric: 'renderCommits', largeMinusSmallMax: 0 },
  });
});

// A seek, a start's first frame or a gapless move publishes the claim's place at once; a burst of them sends
// one request at its start and one when it settles, however long it is.
test('bounded interaction: a burst of seeks publishes the claimed place at most twice', async () => {
  const run = async (seeks) => {
    const counter = createInteractionCounter();
    const publishTimers = new Map();
    let nextTimer = 100;
    const holder = loadCountedOwnership(counter, {
      fetch: countedOwnershipFetch(counter),
      setTimeout: (callback, delay) => {
        if (delay !== 200) return 1;
        nextTimer += 1;
        publishTimers.set(nextTimer, callback);
        return nextTimer;
      },
      clearTimeout: (timer) => { publishTimers.delete(timer); },
    });
    assert.equal(await holder.context.claimPlaybackOwnership(localTrack), true);
    const work = await counter.measure(async () => {
      for (let seek = 0; seek < seeks; seek += 1) {
        holder.context.publishPlaybackPositionSoon();
        await flushOwnershipTick();
      }
      for (const settle of [...publishTimers.values()]) await settle();
      await flushOwnershipTick();
    });
    assert.equal(holder.context.isActivePlaybackOwner(), true);
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/playback-ownership-helpers.js#publishPlaybackPositionSoon',
    small: 6,
    large: 2160,
    run,
    budgets: { requests: 2, renderCommits: 0 },
    growth: { metric: 'requests', largeMinusSmallMax: 0 },
  });
});

test('bounded interaction: playing lease renewals keep the claim without repainting the player', async () => {
  const run = async (leases) => {
    const counter = createInteractionCounter();
    const owner = loadCountedOwnership(counter, { fetch: countedOwnershipFetch(counter) });
    assert.equal(await owner.context.claimPlaybackOwnership(localTrack), true);
    const work = await counter.measure(async () => {
      for (let lease = 0; lease < leases; lease += 1) await owner.leaseTimers.at(-1)();
    });
    assert.equal(owner.context.isActivePlaybackOwner(), true);
    assert.equal(owner.leaseTimers.length, leases + 1, 'each renewal times exactly one new lease');
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/playback-ownership-helpers.js#acceptPlaybackClaim',
    small: 6,
    large: 2160,
    run,
    budgets: { renderCommits: 0 },
    growth: { metric: 'renderCommits', largeMinusSmallMax: 0 },
  });
});

test('only the browser engine needs a CUE reference attached before a restored stream opens', () => {
  const context = { console };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'playback-ownership-helpers.js'), 'utf8'), context);
  const track = { path: 'cue:two', cueSegmentRef: 'cue:two' };
  context.currentPlaybackEngine = () => ({ holdsOwnClaim: false });
  assert.equal(context.cueTrackNeedsPlaybackRef(track), true);
  assert.equal(context.cueTrackNeedsPlaybackRef({ path: 'C:/song.mp3' }), false);
  assert.equal(context.cueTrackNeedsPlaybackRef({ ...track, playbackRef: 'ref', playbackRefExpiresAt: '2999-01-01T00:00:00Z' }), false);
  context.currentPlaybackEngine = () => ({ holdsOwnClaim: true });
  assert.equal(context.cueTrackNeedsPlaybackRef(track), false);
});

// Play after Pause sounded up to 0.9 s later than before Play here, as the pause
// gave the claim back and Play asked for it again. A pause now keeps the claim for its hold: Play within it
// sounds at once and asks nothing. A plain press on another device meanwhile asks this tab to yield.
const yieldContract = JSON.parse(fs.readFileSync(path.join(
  __dirname, '..', '..', 'fixtures', 'playback-handover-yield-v1.json',
), 'utf8'));

function pausedHolder({ playing = false } = {}) {
  const state = activeOwnershipState();
  const clock = { now: 1_000 };
  const requests = [];
  const states = [];
  const answers = [];
  const intervals = [];
  const playback = { paused: !playing };
  const drains = [];
  const { context } = loadHelper({
    state,
    performance: { now: () => clock.now },
    setInterval: (callback, delay) => { intervals.push({ callback, delay }); return intervals.length; },
    getPlayerPlaybackSnapshot: () => ({ paused: playback.paused, ended: false, currentTime: 42, duration: 195,
      src: localTrack.src }),
    pauseStreamingPlayback: async () => { playback.paused = true; },
    drainStreamingOutput: () => new Promise((resolve) => { drains.push(resolve); }),
    sendStreamingHandoverAnswer: (message) => { answers.push(message); return true; },
    fetch: async (url, init = {}) => {
      requests.push(`${init.method || 'GET'} ${url}`);
      if (init.method === 'PUT') {
        const body = JSON.parse(init.body);
        states.push(body.state);
        // A renewal keeps its token; a fresh claim is issued one.
        return jsonResponse({ ...protocolFixture.valid.claimResponse, expiresAt: '2099-10-23T23:00:30Z',
          ...(body.claimToken ? { claimToken: body.claimToken } : {}) });
      }
      return jsonResponse({ protocol: 1, is_playing_elsewhere: false });
    },
  });
  state.player.ownership.activeClaim = {
    claimToken: 'held-claim', path: localTrack.path, leaseDeadline: Infinity,
    referenceExpiresAt: '2099-01-01T00:00:00Z', track: { playbackRef: 'held-ref' },
    soundDeadline: Infinity, soundUntilWallMs: Date.now() + 300_000,
  };
  const settle = async () => {
    for (let turn = 0; turn < 10; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  };
  return { context, state, clock, requests, states, answers, intervals, playback, drains, settle };
}

test('asked to yield while paused on a claim not yet given back, it says so only once its output drained', async () => {
  const { context, state, answers, drains, requests, settle } = pausedHolder();

  const answering = context.yieldPausedPlaybackClaim(yieldContract.ask.requestId);
  await settle();
  assert.deepEqual(answers, [], 'no word before what it rendered has left the output');
  drains.forEach((drained) => drained());
  await answering;

  assert.equal(JSON.stringify(answers), JSON.stringify([yieldContract.silent]));
  assert.equal(state.player.ownership.activeClaim, null, 'it dropped its claim as it said so');
  assert.deepEqual(requests.filter((request) => request.startsWith('DELETE')), [],
    'nothing is given back: the press elsewhere replaces it');
  assert.notEqual(context.canStartPlaybackInThisTab(localTrack), true);
  await settle();
  assert.equal(requests.at(-1), 'PUT /playback/state');
});

test('a playing tab declines a yield at once and keeps its claim', async () => {
  const { context, state, answers, drains } = pausedHolder({ playing: true });

  await context.yieldPausedPlaybackClaim(yieldContract.ask.requestId);

  assert.equal(JSON.stringify(answers), JSON.stringify([yieldContract.declined]));
  assert.equal(drains.length, 0);
  assert.equal(state.player.ownership.activeClaim.claimToken, 'held-claim');
});

test('a Play while its yield drains renews its claim, and the yield declines', async () => {
  const { context, state, answers, drains, playback, states, settle } = pausedHolder();
  const answering = context.yieldPausedPlaybackClaim(yieldContract.ask.requestId);
  await settle();

  const playing = context.canStartPlaybackInThisTab(localTrack);
  playback.paused = false;
  drains.forEach((drained) => drained());
  await answering;

  assert.equal(await playing, true);
  assert.equal(JSON.stringify(answers), JSON.stringify([yieldContract.declined]));
  assert.equal(state.player.ownership.activeClaim.claimToken, 'held-claim');
  assert.deepEqual(states, ['playing'], 'the Play asks the server, with the claim it still holds');
});

test('Play here with no network says the network is what failed, and the other tab plays on', async () => {
  const toasts = [];
  const tab = claimingTab(() => { throw new TypeError('Failed to fetch'); },
    { state: playingElsewhereState(), showToast: (message) => toasts.push(message) });

  assert.equal(await tab.context.takeOverPlaybackHere(), false);

  assert.deepEqual(toasts, ['Can’t move playback here without a network connection.']);
  assert.equal(tab.context.state.player.ownership.blockedReason, 'playing_in_another_tab');
});

test('neither the browser nor the app promises a time to fall silent', () => {
  // A device the server cannot reach is not waited for: a press elsewhere asks it and starts when it
  // says nothing, so the clients no longer stop by themselves after a time without the server. This
  // source check runs here, in test_js, so an Android-only change runs it (PR Gates change classes).
  const app = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'apps', 'android-shell', 'app', 'src', 'main', 'java',
    'org', 'albumhaven', 'shell', 'playback', 'PlaybackNetwork.kt',
  ), 'utf8');
  assert.equal(helperSource.includes('silencesItself'), false);
  assert.equal(app.includes('silencesItself'), false);
});

// The player compares sources to tell which song sounds (FTC-PLAYER-031): a CUE track taken over from
// another device is named as its queue entry names it, not `/track?path=cue%3A...`.
test('a taken-over track gets the source its queue entry has, a CUE track its segment source', () => {
  const { context } = loadHelper();

  assert.equal(context.takenOverTrack({ path: 'cue:tone-two', track: { title: 'Tone Two' } }).src,
    '/track?cue=cue%3Atone-two');
  assert.equal(context.takenOverTrack({ path: 'C:/Music/One.flac', track: { title: 'One' } }).src,
    '/track?path=C%3A%2FMusic%2FOne.flac');
});
