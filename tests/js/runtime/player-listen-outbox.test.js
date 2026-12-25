const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const { device } = require('../helpers/listen-outbox-device');

const runtimeDir = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
const outboxPath = path.join(runtimeDir, 'player-listen-outbox.js');
const helperPath = path.join(runtimeDir, 'player-listen-session-helpers.js');
const outboxSource = fs.readFileSync(outboxPath, 'utf8');
const helperSource = fs.readFileSync(helperPath, 'utf8');
const OWNER = 'owner-a';
const FALLBACK_KEY = 'album-haven-listen-outbox';

function storedRecords(phone) {
  if (phone.indexedDB) return phone.indexedDB.records();
  return Object.values(JSON.parse(phone.localStorage.getItem(FALLBACK_KEY) || '{}'));
}

/**
 * The device's records once it holds one: a save the page starts without awaiting it (`void`) lands some turns of
 * the event loop later, however long each turn takes. Counted in turns, never in time; a save that never lands
 * returns the empty list, and the assertion on it fails.
 */
async function recordsOnceStored(phone, turns = 200) {
  for (let turn = 0; turn < turns && !storedRecords(phone).length; turn += 1) await new Promise(setImmediate);
  return storedRecords(phone);
}

function answer(status, data = {}) {
  return { ok: status >= 200 && status < 300, status, headers: { get: () => null }, json: async () => data };
}

/** A page on [phone]. [respond] answers each request; each request also notes what the device held then. */
function loadPage({ phone = device(), respond = () => answer(200, { ok: true }), owner = OWNER, ...overrides } = {}) {
  const requests = [];
  const alerts = [];
  const timers = new Map();
  let nextTimer = 1;
  const context = {
    state: { player: { listenSession: null } },
    indexedDB: phone.indexedDB,
    localStorage: phone.localStorage,
    getLocalStorageItem: (key) => phone.localStorage.getItem(key),
    setLocalStorageItem: (key, value) => phone.localStorage.setItem(key, value),
    fetch: async (url, options) => {
      const body = JSON.parse(options.body);
      requests.push({ url, body, held: storedRecords(phone) });
      return respond(url, body, requests.length);
    },
    showRepairAlert: (...args) => alerts.push(args),
    window: { addEventListener: (type, listener) => { context.listeners[type] = listener; } },
    listeners: {},
    setTimeout: (callback, delay) => { const id = nextTimer++; timers.set(id, { callback, delay }); return id; },
    clearTimeout: (id) => timers.delete(id),
    AbortController,
    crypto: require('node:crypto'),
    getPlayerPlaybackSnapshot: () => ({ currentTime: 0, duration: 0 }),
    isoNow: () => '2026-11-30T12:00:00Z',
    unixNowSeconds: () => 1795000000,
    performance,
    console: { ...console, warn: () => {} },
    ...overrides,
  };
  vm.createContext(context);
  vm.runInContext(outboxSource, context, { filename: outboxPath });
  vm.runInContext(helperSource, context, { filename: helperPath });
  if (owner) phone.localStorage.setItem('album-haven-listen-owner', owner);
  const outbox = vm.runInContext('listenOutbox', context);
  /** Lets the page's replay run: each step due at once, until none is. */
  const drain = async () => {
    for (;;) {
      await outbox.replaying;
      await new Promise(setImmediate);
      const due = [...timers].find(([, timer]) => timer.delay === 0);
      if (!due && !outbox.replaying) return;
      if (due) {
        timers.delete(due[0]);
        due[1].callback();
      }
    }
  };
  return { context, outbox, drain, requests, alerts, timers, phone };
}

function completion(sessionId, { startedAtUnix = 1795000000, sequence = 1, ...changes } = {}) {
  return {
    measurement_version: 'rendered-pcm-v1', device_id: '11111111-1111-4111-8111-111111111111',
    session_id: sessionId, sequence, finalized: true, measured_listened_seconds: 70,
    max_measured_contiguous_seconds: 70, path: `${sessionId}.flac`, title: 'Song', artist: 'Artist',
    started_at_unix: startedAtUnix, started_at: '2026-11-30T11:00:00Z', ended_at: '2026-11-30T11:01:10Z',
    completion_reason: 'paused', scrobble_eligible: true, scrobbled: false, ...changes,
  };
}

/** A measured listen of 70 s heard on [context]'s page, ready to pause or finish. */
function heardListen(context) {
  const track = { path: 'heard.flac', title: 'Heard', artist: 'Artist' };
  context.state.player.current = track;
  context.startListenSession(track);
  context.beginListenSegment(0);
  const session = context.state.player.listenSession;
  context.recordMeasuredStreamingFrames({ role: 'current', track }, { frames: 70 * 48000 }, 48000);
  return session;
}

test('a completion is on the device before its request leaves, and goes once the server stored it', async () => {
  const { context, drain, requests, phone } = loadPage({ canEmitPlaybackSessionSideEffects: () => true,
    getPlaybackClaimContext: () => ({ clientId: 'tab', claimToken: 'claim' }) });

  await context.postPlaybackSession('/playback/session/complete', completion('live'));
  await drain();

  assert.equal(requests.length, 1);
  const [held] = requests[0].held;
  assert.equal(held.payload.session_id, 'live');
  assert.equal('claimToken' in held.payload, false, 'claim credentials never reach the device store');
  assert.equal(held.owner, OWNER);
  assert.deepEqual(storedRecords(phone), []);
});

test('offline, a completion stays on the device with no alert, and is replayed claim-free once back online', async () => {
  let online = false;
  const { context, drain, requests, alerts, phone } = loadPage({
    canEmitPlaybackSessionSideEffects: () => true,
    getPlaybackClaimContext: () => ({ clientId: 'tab', claimToken: 'claim' }),
    respond: () => { if (!online) throw new TypeError('Failed to fetch'); return answer(200, { ok: true }); },
  });
  context.initListenOutbox();

  await assert.rejects(context.postPlaybackSession('/playback/session/complete', completion('offline')));
  assert.equal(storedRecords(phone).length, 1);
  assert.deepEqual(alerts, []);

  online = true;
  context.listeners.online();
  await drain();
  const replay = requests.at(-1);
  assert.equal(replay.url, '/playback/session/complete');
  assert.equal(replay.body.replay, true);
  assert.equal(replay.body.listenOwner, OWNER);
  assert.equal('claimToken' in replay.body || 'clientId' in replay.body, false);
  assert.deepEqual(storedRecords(phone), []);
  assert.deepEqual(alerts, []);
});

test('a listen heard after its claim lapsed is kept and replayed instead of dropped', async () => {
  const phone = device();
  const lapsed = loadPage({ phone, canEmitPlaybackSessionSideEffects: () => false,
    getPlayerPlaybackSnapshot: () => ({ currentTime: 70, duration: 200 }) });
  const session = heardListen(lapsed.context);

  await lapsed.context.finalizeListenSession('track-change', { session, currentTime: 70, duration: 200 });

  assert.deepEqual(lapsed.requests, [], 'no live write without the claim');
  const [record] = storedRecords(phone);
  assert.equal(record.payload.finalized, true);
  assert.equal(record.payload.measured_listened_seconds, 70);
  assert.equal(record.payload.completion_reason, 'track-change');

  // The next page on this device replays it.
  const next = loadPage({ phone });
  next.context.initListenOutbox();
  await next.drain();
  assert.equal(next.requests.length, 1);
  assert.equal(next.requests[0].body.session_id, record.payload.session_id);
  assert.equal(next.requests[0].body.replay, true);
  assert.deepEqual(storedRecords(phone), []);
});

test('a pause checkpoint without the claim is kept on the device', async () => {
  const { context, requests, phone } = loadPage({ canEmitPlaybackSessionSideEffects: () => false,
    getPlayerPlaybackSnapshot: () => ({ currentTime: 70, duration: 200 }) });
  heardListen(context);
  context.closeListenSegment(70);
  context.markListenSessionPaused(70);

  assert.equal(await context.persistPausedListenSession(), false);
  assert.deepEqual(requests, []);
  assert.equal(storedRecords(phone)[0].payload.completion_reason, 'paused');
});

test('a leaving page keeps its last checkpoint even when its handoff carries no listen', async () => {
  const staged = [];
  const { context, phone } = loadPage({ canEmitPlaybackSessionSideEffects: () => false,
    stagePlaybackOwnershipHandoff: (completionPayload) => { staged.push(completionPayload); return true; } });
  heardListen(context);

  context.flushListenSessionOnUnload('pagehide', { currentTime: 70, duration: 200 });

  assert.deepEqual(staged, [null], 'without the claim the handoff stages no listen');
  const [kept] = await recordsOnceStored(phone);
  assert.equal(kept?.payload.completion_reason, 'pagehide');
});

test('a newer checkpoint replaces an older one, never the reverse, and a late answer keeps the newer one', async () => {
  const { context, phone } = loadPage();
  await context.storeListenCompletion(completion('same', { sequence: 2 }));
  await context.storeListenCompletion(completion('same', { sequence: 1 }));
  assert.equal(storedRecords(phone)[0].sequence, 2);

  await context.storeListenCompletion(completion('same', { sequence: 3 }));
  await context.forgetListenCompletion(completion('same', { sequence: 2 }));
  assert.equal(storedRecords(phone)[0].sequence, 3);
  await context.forgetListenCompletion(completion('same', { sequence: 3 }));
  assert.deepEqual(storedRecords(phone), []);
});

test('replay sends the oldest listen first with one request in flight', async () => {
  let inFlight = 0;
  let mostInFlight = 0;
  const { context, drain, requests, phone } = loadPage({
    respond: async () => {
      inFlight += 1;
      mostInFlight = Math.max(mostInFlight, inFlight);
      await new Promise(setImmediate);
      inFlight -= 1;
      return answer(200, { ok: true });
    },
  });
  for (const [id, startedAtUnix] of [['third', 30], ['first', 10], ['second', 20]]) {
    await context.storeListenCompletion(completion(id, { startedAtUnix }));
  }

  context.replayListenOutbox();
  context.replayListenOutbox();
  context.noteListenWriteAnswered();
  await drain();

  assert.deepEqual(requests.map(({ body }) => body.session_id), ['first', 'second', 'third']);
  assert.equal(mostInFlight, 1);
  assert.deepEqual(storedRecords(phone), []);
});

test('replay leaves a listen alone while its live write is in flight, and sends it only if that write failed', async () => {
  let answerLive;
  let liveFails = false;
  const { context, drain, requests, phone } = loadPage({
    canEmitPlaybackSessionSideEffects: () => true,
    getPlaybackClaimContext: () => ({ clientId: 'tab', claimToken: 'claim' }),
    respond: (url, body) => {
      if (url !== '/playback/session/complete' || body.replay) return answer(200, { ok: true });
      return new Promise((resolve, reject) => {
        answerLive = () => (liveFails ? reject(new TypeError('Failed to fetch')) : resolve(answer(200, { ok: true })));
      });
    },
  });

  const sent = async () => { while (!answerLive) await new Promise(setImmediate); };
  const live = context.postPlaybackSession('/playback/session/complete', completion('live'));
  await sent();
  // The next song's now-playing is answered while the finished one's completion is still on its way.
  await context.postPlaybackSession('/playback/session/now-playing', { ...completion('next'), sequence: 0 });
  context.replayListenOutbox();
  await drain();
  assert.deepEqual(requests.map(({ url, body }) => [url, body.session_id, Boolean(body.replay)]), [
    ['/playback/session/complete', 'live', false],
    ['/playback/session/now-playing', 'next', false],
  ]);

  answerLive();
  answerLive = null;
  await live;
  await drain();
  assert.equal(requests.filter(({ body }) => body.replay).length, 0, 'a stored listen is never sent again');
  assert.deepEqual(storedRecords(phone), []);

  liveFails = true;
  const failed = context.postPlaybackSession('/playback/session/complete', completion('lost'));
  await sent();
  answerLive();
  await failed.catch(() => {});
  context.replayListenOutbox();
  await drain();
  assert.deepEqual(requests.filter(({ body }) => body.replay).map(({ body }) => body.session_id), ['lost']);
  assert.deepEqual(storedRecords(phone), []);
});

test('another account\'s listens wait on the device and are never sent under this account', async () => {
  const phone = device();
  const theirs = loadPage({ phone, owner: 'owner-b' });
  await theirs.context.storeListenCompletion(completion('theirs'));

  const mine = loadPage({ phone, owner: OWNER });
  await mine.context.storeListenCompletion(completion('mine'));
  mine.context.replayListenOutbox();
  await mine.drain();

  assert.deepEqual(mine.requests.map(({ body }) => body.session_id), ['mine']);
  assert.deepEqual(storedRecords(phone).map((record) => record.owner), ['owner-b']);

  // When that account is back on this device, its listen goes.
  const back = loadPage({ phone, owner: OWNER });
  back.context.rememberListenOwner('owner-b');
  await back.drain();
  assert.deepEqual(back.requests.map(({ body }) => [body.session_id, body.listenOwner]), [['theirs', 'owner-b']]);
  assert.deepEqual(storedRecords(phone), []);
});

test('an owner the server refuses keeps its listen on the device and replay moves on', async () => {
  const { context, drain, requests, alerts, phone } = loadPage({
    respond: (_url, body) => (body.session_id === 'refused'
      ? answer(403, { ok: false, error: 'listen_owner_mismatch' }) : answer(200, { ok: true })),
  });
  await context.storeListenCompletion(completion('refused', { startedAtUnix: 1 }));
  await context.storeListenCompletion(completion('later', { startedAtUnix: 2 }));

  context.replayListenOutbox();
  await drain();

  assert.deepEqual(requests.map(({ body }) => body.session_id), ['refused', 'later']);
  assert.deepEqual(storedRecords(phone).map((record) => record.payload.session_id), ['refused']);
  assert.deepEqual(alerts, []);
});

test('no answer, 429 or 5xx backs off; a permanent refusal keeps the listen marked failed with one alert', async () => {
  const statuses = [0, 503, 400];
  const { context, outbox, drain, requests, alerts, phone } = loadPage({
    respond: () => {
      const status = statuses.shift();
      if (!status) throw new TypeError('Failed to fetch');
      return answer(status, { ok: false, error: 'refused' });
    },
  });
  await context.storeListenCompletion(completion('kept'));

  context.replayListenOutbox();
  await drain();
  assert.equal(requests.length, 1);
  assert.ok(outbox.retry.at > performance.now(), 'no answer backs off');
  context.replayListenOutbox();
  await drain();
  assert.equal(requests.length, 1, 'nothing is sent again before the backoff ends');

  outbox.retry.at = 0;
  context.replayListenOutbox();
  await drain();
  assert.equal(requests.length, 2);
  assert.equal(outbox.retry.attempts, 2, '5xx backs off again');

  outbox.retry.at = 0;
  context.replayListenOutbox();
  await drain();
  context.replayListenOutbox();
  await drain();
  assert.equal(requests.length, 3, 'a refused listen is not replayed again');
  const [record] = storedRecords(phone);
  assert.equal(record.failed, true);
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0][1], 'error');
});

test('the replay timer runs only while a listen this page could send waits', async () => {
  let reachable = false;
  const { context, outbox, drain, timers, phone } = loadPage({
    respond: () => { if (!reachable) throw new TypeError('Failed to fetch'); return answer(200, { ok: true }); },
  });
  context.replayListenOutbox();
  await drain();
  assert.equal(timers.size, 0, 'nothing waits, so no timer');

  await context.storeListenCompletion(completion('waiting'));
  context.replayListenOutbox();
  await drain();
  assert.deepEqual([...timers.values()].map((timer) => timer.delay), [30000]);

  reachable = true;
  outbox.retry.at = 0;
  const [[id, tick]] = [...timers];
  timers.delete(id);
  tick.callback();
  await drain();
  assert.deepEqual(storedRecords(phone), []);
  assert.equal(timers.size, 0, 'with nothing left the timer stops');
});

test('every playback state answer names the owner the next stored listens belong to', async () => {
  const phone = device();
  const earlier = loadPage({ phone, owner: '' });
  await earlier.context.storeListenCompletion(completion('earlier-page'));

  const { context, drain, requests } = loadPage({ phone, owner: '', respond: () => { throw new TypeError('Failed to fetch'); } });
  await context.storeListenCompletion(completion('before'));
  context.rememberListenOwner('owner-c');
  await drain();
  await context.storeListenCompletion(completion('after'));

  const owners = Object.fromEntries(storedRecords(phone).map((record) => [record.payload.session_id, record.owner]));
  // This page's listen before its first answer is its account's; an earlier page's cannot be told.
  assert.deepEqual(owners, { 'earlier-page': '', before: 'owner-c', after: 'owner-c' });
  assert.equal(phone.localStorage.getItem('album-haven-listen-owner'), 'owner-c');
  assert.deepEqual(requests.map(({ body }) => body.listenOwner), ['owner-c']);
});

test('without IndexedDB the listens wait in local storage and a reloaded page still replays them', async () => {
  const phone = device({ indexedDb: false });
  const offline = loadPage({ phone, respond: () => { throw new TypeError('Failed to fetch'); } });
  await offline.context.storeListenCompletion(completion('kept'));
  assert.equal(storedRecords(phone).length, 1);

  const reloaded = loadPage({ phone });
  reloaded.context.initListenOutbox();
  await reloaded.drain();
  assert.deepEqual(reloaded.requests.map(({ body }) => body.session_id), ['kept']);
  assert.deepEqual(storedRecords(phone), []);
});

test('bounded interaction: one replay tick sends one listen however many wait on the device', async () => {
  const { createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  const { measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/player-listen-outbox.js#armListenOutboxTimer', {
    async setup(waiting) {
      const counter = createInteractionCounter();
      const page = loadPage({ respond: () => { throw new TypeError('Failed to fetch'); } });
      for (let listen = 0; listen < waiting; listen += 1) {
        await page.context.storeListenCompletion(completion(`waiting-${listen}`, { startedAtUnix: listen + 1 }));
      }
      page.context.replayListenOutbox();
      await page.drain();
      page.phone.indexedDB.state.counter = counter;
      return { ...page, counter, waiting };
    },
    // One 30 s tick while the server is still unreachable.
    async act(session) {
      const { context, counter, drain, outbox, requests, timers, phone, waiting } = session;
      const before = requests.length;
      outbox.retry.at = 0;
      const metrics = await counter.measure(async () => {
        const [[id, tick]] = [...timers];
        timers.delete(id);
        tick.callback();
        await drain();
        counter.count('timers', timers.size);
        counter.count('requests', requests.length - before);
      });
      assert.equal(storedRecords(phone).length, waiting, 'nothing is lost or sent twice');
      assert.deepEqual([...timers.values()].map((timer) => timer.delay), [30000]);
      assert.equal(context.listenOutbox, undefined);
      return { requests: requests.slice(before).map(({ url }) => url), metrics };
    },
  });
});

const DAY_MS = 24 * 60 * 60 * 1000;

/** [count] stored listens as an earlier page left them on [phone], oldest first. */
function seedRecords(phone, count, changes = () => ({})) {
  const records = Array.from({ length: count }, (_, index) => {
    const payload = completion(`seeded-${index}`, { startedAtUnix: 1000 + index });
    return { key: `${payload.device_id}:${payload.session_id}`, owner: OWNER, startedAtUnix: payload.started_at_unix,
      sequence: 1, failed: false, payload, ...changes(index) };
  });
  if (phone.indexedDB) phone.indexedDB.seed(records);
  else {
    const kept = JSON.parse(phone.localStorage.getItem(FALLBACK_KEY) || '{}');
    records.forEach((record) => { kept[record.key] = record; });
    phone.localStorage.setItem(FALLBACK_KEY, JSON.stringify(kept));
  }
}

for (const indexedDb of [true, false]) {
  const where = indexedDb ? 'IndexedDB' : 'the local storage fallback';

  test(`in ${where}, the device keeps at most 5000 listens: the oldest goes first and the client log says so`, async () => {
    const phone = device({ indexedDb });
    const logged = [];
    const { context } = loadPage({ phone, persistBrowserLogHistoryEntries: async (entries) => { logged.push(...entries); } });
    await context.storeListenCompletion(completion('first-of-page', { startedAtUnix: 5 }));
    seedRecords(phone, 4999);
    await context.storeListenCompletion(completion('newest', { startedAtUnix: 9_999_999 }));

    const kept = storedRecords(phone).map((record) => record.payload.session_id);
    assert.equal(kept.length, 5000);
    assert.ok(!kept.includes('first-of-page'), 'the oldest listen went');
    assert.ok(kept.includes('newest') && kept.includes('seeded-0'));
    assert.equal(logged.length, 1);
    assert.match(logged[0].message, /^1 oldest unsent listen\(s\) were dropped: this device keeps at most 5000\.$/);

    // A newer checkpoint of a kept listen replaces it and drops nothing.
    await context.storeListenCompletion(completion('newest', { startedAtUnix: 9_999_999, sequence: 2 }));
    assert.equal(storedRecords(phone).length, 5000);
    assert.equal(logged.length, 1);
  });

  test(`in ${where}, a refused listen goes 30 days after it was refused; an undated one is dated first`, async () => {
    const phone = device({ indexedDb });
    const logged = [];
    const { context } = loadPage({ phone, persistBrowserLogHistoryEntries: async (entries) => { logged.push(...entries); } });
    await context.storeListenCompletion(completion('pending'));
    const now = Date.now();
    seedRecords(phone, 3, (index) => ({ failed: true, ...[{ failedAtMs: now - 31 * DAY_MS }, { failedAtMs: now - 29 * DAY_MS }, {}][index] }));

    await context.expireFailedListens();

    const kept = new Map(storedRecords(phone).map((record) => [record.payload.session_id, record]));
    assert.deepEqual([...kept.keys()].sort(), ['pending', 'seeded-1', 'seeded-2']);
    assert.ok(kept.get('seeded-2').failedAtMs >= now, 'an undated refusal is dated now, and goes 30 days later');
    assert.equal(logged.length, 1);
    assert.match(logged[0].message, /^1 listen\(s\) the server refused 30 days ago or more were removed\.$/);
  });
}

test('a permanent refusal is dated so it can expire', async () => {
  const { context, phone } = loadPage({ respond: () => answer(400, { ok: false, error: 'refused' }) });
  const before = Date.now();
  await context.storeListenCompletion(completion('refused'));
  await context.replayListenOutbox();
  const [record] = storedRecords(phone);
  assert.equal(record.failed, true);
  assert.ok(record.failedAtMs >= before);
});

test('each listen the server confirms, sent live or resent after an outage, tells an open statistics page; a refused one does not', async () => {
  let online = true;
  let confirmed = 0;
  const { context, drain } = loadPage({
    canEmitPlaybackSessionSideEffects: () => true,
    refreshListenStatisticsAfterSave: () => { confirmed += 1; },
    respond: () => { if (!online) throw new TypeError('Failed to fetch'); return answer(200, { ok: true }); },
  });
  context.initListenOutbox();
  await context.postPlaybackSession('/playback/session/now-playing', { title: 'Song' });
  assert.equal(confirmed, 0, 'a now-playing write saves no listen');
  await context.postPlaybackSession('/playback/session/complete', completion('live'));
  assert.equal(confirmed, 1);

  online = false;
  await assert.rejects(context.postPlaybackSession('/playback/session/complete', completion('offline')));
  await drain();
  assert.equal(confirmed, 1);
  online = true;
  context.listeners.online();
  await drain();
  assert.equal(confirmed, 2);
});
