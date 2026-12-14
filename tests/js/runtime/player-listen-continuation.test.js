// A listen continued after a reload, or soon after a stop on this device, is one listen (owner decision
// 2026-12-11): the leaving page remembers where its listen stopped, and the next listen of the same track
// from that place names the listen it continues in every write, counting both parts toward Last.fm's point.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const runtimeDirectory = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
const helperPath = path.join(runtimeDirectory, 'player-listen-session-helpers.js');
const ownershipPath = path.join(runtimeDirectory, 'playback-ownership-helpers.js');
const helperSource = fs.readFileSync(helperPath, 'utf8');
const ownershipSource = fs.readFileSync(ownershipPath, 'utf8');

// A five-minute song: Last.fm counts it after 150 s.
const SONG = { path: 'C:/Music/Owner/Album/Maybe All a Dream.flac', title: 'Maybe All a Dream', artist: 'Owner', album: 'Album' };
const OTHER = { path: 'C:/Music/Owner/Album/Other.flac', title: 'Other', artist: 'Owner', album: 'Album' };
const DURATION = 300;
const SAMPLE_RATE = 48000;

/** One browser: its device storage and the tab's session storage outlive each page. */
function browser() {
  const local = new Map();
  const session = new Map();
  return { local, session, clock: { now: Date.parse('2026-12-11T10:00:00Z') } };
}

/** A page of [device]'s tab playing [track] at [snapshot]. */
function page(device, track = SONG) {
  const fetches = [];
  const beacons = [];
  const snapshot = { currentTime: 0, duration: DURATION, paused: false, ended: false };
  const { clock } = device;
  class PageDate extends Date {
    constructor(...args) { super(...(args.length ? args : [clock.now])); }

    static now() { return clock.now; }
  }
  const context = {
    Date: PageDate,
    state: {
      player: {
        current: track,
        listenSession: null,
        ownership: {
          tabId: 'tab-client', initialized: true,
          activeClaim: { claimToken: 'c'.repeat(43), leaseDeadline: Infinity, track: { playbackRef: 'ref' } },
        },
      },
    },
    async fetch(url, options = {}) {
      fetches.push({ url, body: options.body ? JSON.parse(options.body) : null });
      return { ok: true, headers: { get: () => null }, json: async () => ({ ok: true }) };
    },
    navigator: { sendBeacon(url, body) { beacons.push({ url, body }); return true; } },
    Blob,
    AbortController,
    setTimeout,
    clearTimeout,
    performance,
    console,
    crypto: webcrypto,
    window: { crypto: webcrypto, readSessionCsrfCookie: () => 'csrf' },
    getLocalStorageItem: (key) => (device.local.has(key) ? device.local.get(key) : ''),
    setLocalStorageItem: (key, value) => { device.local.set(key, String(value)); return true; },
    removeLocalStorageItem: (key) => { device.local.delete(key); return true; },
    getSessionStorageItem: (key) => (device.session.has(key) ? device.session.get(key) : ''),
    setSessionStorageItem: (key, value) => { device.session.set(key, String(value)); return true; },
    removeSessionStorageItem: (key) => { device.session.delete(key); return true; },
    canEmitPlaybackSessionSideEffects: () => true,
    getPlayerPlaybackSnapshot: () => snapshot,
    isoNow: () => new PageDate(clock.now).toISOString(),
    unixNowSeconds: () => Math.floor(clock.now / 1000),
  };
  vm.createContext(context);
  vm.runInContext(ownershipSource, context, { filename: ownershipPath });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return {
    context, fetches, beacons, snapshot,
    /** Starts the page's listen of [track] at [position]. */
    start(position) {
      snapshot.currentTime = position;
      context.startListenSession(track);
      context.beginListenSegment(position);
      return context.state.player.listenSession;
    },
    /** [seconds] of the playing song are heard. */
    hear(seconds) {
      context.recordMeasuredStreamingFrames({ role: 'current', track }, { frames: Math.round(seconds * SAMPLE_RATE) }, SAMPLE_RATE);
      snapshot.currentTime += seconds;
      context.noteListenPosition(context.state.player.listenSession, snapshot.currentTime);
      clock.now += seconds * 1000;
    },
    writes(url) {
      return fetches.filter((write) => write.url === url).map((write) => write.body);
    },
  };
}

async function beaconBody(beacon) {
  return JSON.parse(await beacon.body.text());
}

test('the reload handoff sends the leaving listen and remembers on the device where it stopped', async () => {
  const device = browser();
  const leaving = page(device);
  const session = leaving.start(0);
  leaving.hear(100);

  assert.equal(leaving.context.flushListenSessionOnUnload('pagehide'), true);

  assert.equal(leaving.beacons.length, 1);
  const body = await beaconBody(leaving.beacons[0]);
  assert.equal(body.completion.session_id, session.measurement.sessionId);
  assert.equal(body.completion.measured_listened_seconds, 100);
  assert.equal(body.completion.finalized, true);
  assert.deepEqual(body.completion.segments, [{ start_seconds: 0, end_seconds: 100 }]);
  assert.equal('continues' in body.completion, false, 'a first listen continues none');
  const envelope = JSON.parse(device.session.get('albumhaven.playbackHandoff.v1'));
  assert.equal(envelope.id, body.handoff.id);
  const stored = device.local.get('album-haven-ended-listen');
  assert.equal(stored.includes(SONG.path), false, 'the device never keeps the song path');
  const ended = JSON.parse(stored);
  assert.deepEqual(
    { ...ended, endedAtMs: typeof ended.endedAtMs, track: typeof ended.track },
    {
      deviceId: session.measurement.deviceId, sessionId: session.measurement.sessionId, track: 'string',
      position: 100, endedAtMs: 'number', heardSeconds: 100, scrobbled: false,
    },
  );
});

test('the reloaded page continues the listen it took over: its writes name it, and it scrobbles once both parts reach the point', async () => {
  const device = browser();
  const leaving = page(device);
  const first = leaving.start(0);
  leaving.hear(100);
  leaving.context.flushListenSessionOnUnload('pagehide');
  const handoff = (await beaconBody(leaving.beacons[0])).handoff;
  device.clock.now += 2000;

  const reloaded = page(device);
  const second = reloaded.start(100.6);
  assert.deepEqual({ ...second.continues }, { session_id: first.measurement.sessionId, handoff_id: handoff.id });
  assert.notEqual(second.measurement.sessionId, first.measurement.sessionId);
  assert.equal(device.local.has('album-haven-ended-listen'), false, 'a listen continues the last one once');

  reloaded.hear(40);
  assert.equal(await reloaded.context.maybeScrobbleListenSession(second), false, '140 s is short of 150 s');
  reloaded.hear(10);
  assert.equal(await reloaded.context.maybeScrobbleListenSession(second), true);
  await reloaded.context.finalizeListenSession('ended', { session: second, finishedFully: true, currentTime: 300, duration: DURATION });

  const [scrobble] = reloaded.writes('/playback/session/scrobble');
  assert.equal(reloaded.writes('/playback/session/scrobble').length, 1);
  assert.deepEqual(scrobble.continues, { session_id: first.measurement.sessionId, handoff_id: handoff.id });
  assert.equal(scrobble.session_id, second.measurement.sessionId);
  assert.equal(scrobble.measured_listened_seconds, 50, 'each part reports its own heard seconds');
  assert.equal(scrobble.segments[0].start_seconds, 100.6);
  const [completion] = reloaded.writes('/playback/session/complete');
  assert.deepEqual(completion.continues, scrobble.continues);
  assert.equal(completion.finalized, true);
  assert.equal(completion.scrobble_eligible, true);
});

test('a continuation of a listen that already scrobbled never scrobbles, and a short one is still sent', async () => {
  const device = browser();
  const leaving = page(device);
  const first = leaving.start(0);
  leaving.hear(160);
  assert.equal(await leaving.context.maybeScrobbleListenSession(first), true);
  leaving.context.flushListenSessionOnUnload('pagehide');
  device.clock.now += 2000;

  const reloaded = page(device);
  const second = reloaded.start(160);
  assert.equal(second.continues.session_id, first.measurement.sessionId);
  reloaded.hear(4);
  assert.equal(await reloaded.context.maybeScrobbleListenSession(second), false);
  await reloaded.context.finalizeListenSession('stopped', { session: second, currentTime: 164, duration: DURATION });

  assert.deepEqual(reloaded.writes('/playback/session/scrobble'), []);
  const [completion] = reloaded.writes('/playback/session/complete');
  assert.equal(completion.measured_listened_seconds, 4);
  assert.equal(completion.continues.session_id, first.measurement.sessionId);
});

test('without a handoff a listen continues only on this device within two minutes, from where the last stopped, of the same song', async () => {
  const cases = [
    { name: 'within two minutes', after: 115_000, position: 103, track: SONG, continues: true },
    { name: 'over two minutes later', after: 121_000, position: 100, track: SONG, continues: false },
    { name: 'a restart from the beginning', after: 5_000, position: 0, track: SONG, continues: false },
    { name: 'a seek far ahead', after: 5_000, position: 106, track: SONG, continues: false },
    { name: 'a different song', after: 5_000, position: 100, track: OTHER, continues: false },
  ];
  for (const item of cases) {
    const device = browser();
    const stopped = page(device);
    const first = stopped.start(0);
    stopped.hear(100);
    await stopped.context.finalizeListenSession('stopped', { session: first, currentTime: 100, duration: DURATION });
    device.clock.now += item.after;

    const next = page(device, item.track);
    const second = next.start(item.position);
    next.hear(20);
    await next.context.finalizeListenSession('stopped', { session: second, currentTime: item.position + 20, duration: DURATION });

    const [completion] = next.writes('/playback/session/complete');
    if (item.continues) {
      assert.deepEqual(completion.continues, { session_id: first.measurement.sessionId }, item.name);
    } else {
      assert.equal('continues' in completion, false, item.name);
    }
  }
});

test('another account on the device never continues a listen', async () => {
  const device = browser();
  const stopped = page(device);
  const first = stopped.start(0);
  stopped.hear(100);
  await stopped.context.finalizeListenSession('stopped', { session: first, currentTime: 100, duration: DURATION });

  const other = page(device);
  other.context.pageAccountKey = () => 'another-account';
  const second = other.start(100);
  assert.equal(second.continues, undefined);
});
