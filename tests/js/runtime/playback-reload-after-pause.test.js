// Hosted FTC-PLAYER-031: a page reloaded while its pause was still giving the claim back came back as another
// client, so the server's true answer, that the claim is still held, read as "Playing in another tab". Here two
// pages of one tab and a server that holds the give-back make every order happen on purpose.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const runtime = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
const sources = ['player-track-source.js', 'playback-ownership-helpers.js', 'player-listen-session-helpers.js']
  .map((name) => [path.join(runtime, name), fs.readFileSync(path.join(runtime, name), 'utf8')]);
const RECORD_KEY = 'albumhaven.playbackSameTab.v1';
const PAUSED_AT = 100;
const SONG = { src: '/track?path=made-up.flac', path: 'C:/Made Up/Album/One.flac', title: 'One', artist: 'Nobody', album: 'Album' };
const flush = () => new Promise((resolve) => { setImmediate(resolve); });

/** The claim rules of playback_claims_postgres.py that a reload meets, with one row for the account. */
function claimServer() {
  const server = { row: null, grants: 0, held: [], holdsReleases: false };
  const release = ({ clientId, claimToken }) => {
    if (!server.row) return 200;
    if (server.row.clientId !== clientId || server.row.token !== claimToken) return 403;
    server.row = null;
    return 200;
  };
  server.answer = async (method, url, body) => {
    if (method === 'GET') {
      const here = server.row?.clientId === new URL(url, 'http://made-up').searchParams.get('client_id');
      return [200, { protocol: 1, is_playing_here: here, is_playing_elsewhere: Boolean(server.row) && !here,
        track: server.row?.track || null }];
    }
    if (method === 'DELETE') {
      if (server.holdsReleases) await new Promise((resolve) => { server.held.push(resolve); });
      return [release(body), { protocol: 1 }];
    }
    const row = server.row;
    if (body.claimToken ? row?.clientId !== body.clientId || row?.token !== body.claimToken
      : row && row.clientId !== body.clientId) return [409, {}];
    const token = body.claimToken || String(server.grants += 1).padStart(43, 'G');
    server.row = { clientId: body.clientId, token, track: body.track };
    return [200, { protocol: 1, claimToken: token, leaseMs: 30_000, expiresAt: '2099-01-01T00:00:00Z',
      playbackRef: 'issued', referenceExpiresAt: '2099-01-01T00:00:00Z' }];
  };
  /** The held give-backs reach the server now. */
  server.landReleases = async () => {
    server.holdsReleases = false;
    server.held.splice(0).forEach((land) => land());
    await flush();
  };
  return server;
}

/** One browser tab: its session and the device's storage outlive each page. */
function browserTab(server) {
  return { server, session: new Map(), local: new Map(), clock: { now: Date.parse('2026-01-01T10:00:00Z') } };
}

function storageApi(name, map) {
  return {
    [`get${name}StorageItem`]: (key) => map.get(key) || '',
    [`set${name}StorageItem`]: (key, value) => { map.set(key, String(value)); return true; },
    [`remove${name}StorageItem`]: (key) => { map.delete(key); return true; },
  };
}

/** Loads the next page of [tab], as the app starts: identity first, then the shared state is read. */
function loadPage(tab, { read = true } = {}) {
  const { clock } = tab;
  const requests = [];
  const stops = [];
  const snapshot = { currentTime: PAUSED_AT, duration: 300, paused: true, ended: false, src: SONG.src };
  const context = {
    state: { player: { current: SONG, listenSession: null } },
    Date: class extends Date {
      constructor(...args) { super(...(args.length ? args : [clock.now])); }

      static now() { return clock.now; }
    },
    window: { crypto: webcrypto, readSessionCsrfCookie: () => 'csrf' },
    navigator: { sendBeacon: () => true },
    crypto: webcrypto, Blob, AbortController, performance, console,
    setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
    ...storageApi('Session', tab.session), ...storageApi('Local', tab.local),
    getPlayerPlaybackSnapshot: () => snapshot,
    stopStreamingPlayback: (reason) => { stops.push(reason); },
    updatePlayerUi: () => {}, showToast: () => {},
    isoNow: () => new Date(clock.now).toISOString(),
    unixNowSeconds: () => Math.floor(clock.now / 1000),
    fetch: async (url, init = {}) => {
      const body = init.body ? JSON.parse(init.body) : null;
      requests.push({ method: init.method || 'GET', url, body });
      if (!url.startsWith('/playback/state')) return { ok: true, status: 200, headers: { get: () => null }, json: async () => ({ ok: true }) };
      const [status, payload] = await tab.server.answer(init.method || 'GET', url, body);
      return { ok: status === 200, status, headers: { get: () => null }, json: async () => payload };
    },
  };
  vm.createContext(context);
  for (const [filename, source] of sources) vm.runInContext(source, context, { filename });
  context.getPlaybackOwnershipTabId();
  const page = {
    context, requests, snapshot, stops,
    ownership: () => context.getPlaybackOwnershipState(),
    sent: (method) => requests.filter((request) => request.method === method && request.url.startsWith('/playback/state')),
    saysPlayHere: () => context.isPlaybackPlayingElsewhere(),
    async play() {
      const granted = await context.claimPlaybackOwnership(SONG);
      if (granted) {
        snapshot.paused = false;
        await context.resumeListenSessionPlayback(SONG, snapshot.currentTime);
      }
      return granted;
    },
    hear(seconds) {
      context.recordMeasuredStreamingFrames({ role: 'current', track: SONG }, { frames: seconds * 48000 }, 48000);
      snapshot.currentTime += seconds;
      context.noteListenPosition(context.state.player.listenSession, snapshot.currentTime);
      clock.now += seconds * 1000;
    },
    /** The pause, up to and with its give-back; not awaited, as the give-back may be held. */
    async pause() {
      snapshot.paused = true;
      context.closeListenSegment(snapshot.currentTime);
      const released = context.releasePlaybackOwnership();
      await flush();
      return released;
    },
    /** What pagehide does, in its order (persistPlayerStateForUnload). */
    unload() {
      context.keepPlaybackClaimForThisTab();
      context.flushListenSessionOnUnload('pagehide', snapshot);
    },
  };
  page.ready = read ? context.handlePlaybackOwnershipEvent() : Promise.resolve();
  return page;
}

/** A page that heard [seconds] and is left paused: with its give-back on the way, or not yet begun. */
async function leavePaused(tab, { giveBackBegun = true, seconds = 0 } = {}) {
  const page = loadPage(tab);
  await page.ready;
  assert.equal(await page.play(), true);
  if (seconds) page.hear(seconds);
  tab.server.holdsReleases = true;
  if (giveBackBegun) void page.pause();
  else page.snapshot.paused = true;
  await flush();
  page.unload();
  await flush();
  assert.equal(page.sent('DELETE').length, 1, 'it is given back once');
  return page;
}

for (const [how, giveBackBegun] of [['while its pause gives the claim back', true], ['paused before the give-back began', false]]) {
  test(`a page left ${how} is the same client after the reload, and no Play here shows`, async () => {
    const tab = browserTab(claimServer());
    const left = await leavePaused(tab, { giveBackBegun });
    assert.ok(tab.server.row, 'the server still holds the claim when the next page reads it');

    const next = loadPage(tab);
    await next.ready;

    assert.equal(next.ownership().tabId, left.ownership().tabId);
    assert.equal(next.saysPlayHere(), false);
    assert.equal(next.ownership().lockStatus, 'unlocked');
  });

  test(`Play after a reload ${how} is a new claim, which the late give-back cannot end`, async () => {
    const tab = browserTab(claimServer());
    await leavePaused(tab, { giveBackBegun });
    const next = loadPage(tab);
    await next.ready;

    assert.equal(await next.play(), true);
    const claim = next.ownership().activeClaim;
    assert.deepEqual(next.sent('PUT').map(({ body }) => body.claimToken), [null], 'one request, and no old token renewed');
    await tab.server.landReleases();

    assert.equal(tab.server.row?.token, claim.claimToken, 'the server still holds the new claim');
    assert.equal(await next.context.refreshPlaybackOwnershipClaim(SONG), true, 'and renews it');
    assert.deepEqual(next.stops, []);
  });
}

test('a give-back that never arrived is sent again by the next page, and a press does not wait for it', async () => {
  const tab = browserTab(claimServer());
  await leavePaused(tab);
  const next = loadPage(tab);
  await next.ready;

  next.context.retryPlaybackRelease();
  await flush();
  assert.equal(next.sent('DELETE').length, 1);
  assert.equal(await next.play(), true, 'the give-back is still unanswered');
  await tab.server.landReleases();

  assert.equal(tab.server.row?.token, next.ownership().activeClaim.claimToken);
});

test('a give-back the server answered leaves nothing for the next page', async () => {
  const tab = browserTab(claimServer());
  const page = loadPage(tab);
  await page.play();
  await page.pause();
  page.unload();

  assert.equal(tab.session.has(RECORD_KEY), false);
  assert.equal(page.sent('DELETE').length, 1);
});

test('a page left while it plays still hands its claim on to be renewed', async () => {
  const tab = browserTab(claimServer());
  const page = loadPage(tab);
  await page.play();
  const { claimToken } = page.ownership().activeClaim;
  page.context.keepPlaybackClaimForThisTab();

  const next = loadPage(tab);
  await next.ready;
  assert.equal(await next.play(), true);

  assert.deepEqual(next.sent('PUT').map(({ body }) => body.claimToken), [claimToken]);
});

for (const late of [false, true]) {
  test(`a song heard before the pause and after the reload is one listen and one scrobble${late ? ', with a late give-back' : ''}`, async () => {
    const tab = browserTab(claimServer());
    const left = await leavePaused(tab, { seconds: 100 });
    const ended = JSON.parse(tab.local.get('album-haven-ended-listen'));
    const next = loadPage(tab);
    await next.ready;
    next.snapshot.currentTime = left.snapshot.currentTime;

    assert.equal(await next.play(), true);
    if (late) await tab.server.landReleases();
    next.hear(60);
    if (!late) await tab.server.landReleases();

    const listen = next.context.state.player.listenSession;
    assert.equal(listen.continues?.session_id, ended.sessionId, 'it names the listen it continues');
    assert.equal(next.context.listenHeardSeconds(listen), 160, 'both parts count toward the one scrobble');
    assert.equal(next.context.canEmitPlaybackSessionSideEffects(), true, 'and its writes have a live claim');
    await next.context.maybeScrobbleListenSession(listen);
    await next.context.maybeScrobbleListenSession(listen);
    assert.equal(next.requests.filter(({ url }) => url === '/playback/session/scrobble').length, 1);
  });
}

for (const [kind, track] of [['an ordinary song', SONG],
  ['a CUE track', { ...SONG, path: 'cue:made-up', cueSegmentRef: 'segment', playbackRef: 'cue-ref', playbackRefExpiresAt: '2099-01-01T00:00:00Z' }]]) {
  test(`Play after the reload claims ${kind} at the place it was paused`, async () => {
    const tab = browserTab(claimServer());
    await leavePaused(tab);
    const next = loadPage(tab);
    await next.ready;

    assert.equal(await next.context.claimPlaybackOwnership(track), true);

    assert.deepEqual(next.sent('PUT')[0].body.position, { ms: PAUSED_AT * 1000, durationMs: 300_000 });
  });
}

test('another device that took the song over meanwhile still shows Play here and refuses a plain Play', async () => {
  const tab = browserTab(claimServer());
  await leavePaused(tab);
  await tab.server.landReleases();
  tab.server.row = { clientId: 'another-device', token: 'theirs', track: { title: 'One' } };

  const next = loadPage(tab);
  await next.ready;

  assert.equal(next.saysPlayHere(), true);
  assert.equal(await next.context.claimPlaybackOwnership(SONG), false);
  assert.equal(next.saysPlayHere(), true);
  assert.equal(tab.server.row.token, 'theirs');
});

test('the note is used by one load only, and a duplicated or reopened tab never shares a live id', async () => {
  const tab = browserTab(claimServer());
  const left = await leavePaused(tab);
  const id = left.ownership().tabId;

  const next = loadPage(tab, { read: false });
  assert.equal(next.ownership().tabId, id);
  assert.equal(tab.session.has(RECORD_KEY), false, 'gone at load, whether or not it is used');
  const duplicate = loadPage({ ...tab, session: new Map(tab.session) }, { read: false });
  assert.notEqual(duplicate.ownership().tabId, id, 'a duplicate copies the storage of a live tab, which holds no note');
  next.unload();
  const reopened = loadPage({ ...tab, session: new Map(tab.session) }, { read: false });
  assert.notEqual(reopened.ownership().tabId, id, 'this page never played: it leaves no note of the page before it');
});

test('a page back from the page cache is the live one again and leaves no note behind', async () => {
  const tab = browserTab(claimServer());
  const left = await leavePaused(tab);
  assert.equal(tab.session.has(RECORD_KEY), true);

  left.context.restorePlaybackOwnershipFromPageCache(left.snapshot);

  assert.equal(tab.session.has(RECORD_KEY), false);
  assert.notEqual(loadPage(tab, { read: false }).ownership().tabId, left.ownership().tabId);
});
