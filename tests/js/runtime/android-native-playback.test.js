const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { loadCapabilityUi } = require('../support/capability-ui-context.cjs');

const repoRoot = path.join(__dirname, '..', '..', '..');
const runtimeDir = path.join(repoRoot, 'music_app', 'static', 'js', 'runtime');
const fixture = JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'fixtures', 'android-bridge', 'v1.json'), 'utf8'));
const handshakePayload = fixture.handshakeResponse.payload;
const LOAD_KEYS = Object.keys(fixture.loadQueueRequest.payload).sort();
const ITEM_KEYS = Object.keys(fixture.loadQueueRequest.payload.items[0]).sort();

const tracks = ['Signal A', 'Signal B', 'Signal C'].map((title, index) => ({
  path: `C:/Music/Android Acceptance/0${index + 1} ${title}.flac`,
  src: `/track?id=${index}`,
  title,
  artist: 'Android Acceptance',
  album: 'Playback Ownership',
  durationSeconds: 180,
}));

function createHarness({ shell = true, refs = null, respond = null, listen = false } = {}) {
  const calls = [];
  const fetches = [];
  const bridge = {
    sent: [],
    postMessage(raw) {
      const message = JSON.parse(raw);
      bridge.sent.push(message);
      const payload = (respond && respond(message)) || (message.name === 'bridge.handshake'
        ? handshakePayload
        : { ok: true, ...(message.name === 'playback.loadQueue' ? { queueRevision: message.payload.queueRevision } : {}) });
      Promise.resolve(payload).then(answer => bridge.onmessage({
        data: JSON.stringify({ ...message, type: 'response', payload: answer }),
      }));
    },
    event(name, payload) {
      bridge.onmessage({ data: JSON.stringify({ protocol: 1, id: crypto.randomUUID(), type: 'event', name, payload }) });
    },
  };
  const forbidden = name => class { constructor() { throw new Error(`${name} must not start inside a native shell`); } };
  const window = { crypto, AudioContext: forbidden('AudioContext'), WebSocket: forbidden('WebSocket') };
  if (shell) window.AlbumHavenBridge = bridge;
  const context = {
    window,
    console,
    crypto,
    TextEncoder,
    URL,
    setTimeout,
    clearTimeout,
    queueMicrotask,
    performance: { now: () => 0 },
    AudioContext: window.AudioContext,
    WebSocket: window.WebSocket,
    state: {
      player: {
        playbackQueue: { tracks, currentIndex: 0 },
        current: null,
        streaming: {
          mode: 'stopped', generation: 0, roles: { current: null, continuity: null },
          snapshot: { currentTime: 0, duration: 0, paused: true, ended: false, src: '', readyState: 0 },
          diagnostics: { bufferedFrames: { current: 0, continuity: 0 }, inFlightFrames: { current: 0, continuity: 0 }, activeRoles: [] },
        },
      },
    },
    fetch: async (url, init) => {
      fetches.push({ url, init, body: JSON.parse(init.body) });
      const body = fetches.at(-1).body;
      // A kept queue's tokens (savedTrack) name the fixture tracks back by their index.
      if (url === '/playback/refs/resume') {
        return { ok: true, json: async () => ({ protocol: 1, tracks: body.tracks.map(track => ({
          clientKey: track.clientKey, playbackRef: 'opaque-ref', path: tracks[Number(track.resumeToken.split('-').pop())]?.path ?? null })) }) };
      }
      const issued = refs ? refs(body) : {
        protocol: 1,
        expiresAt: new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString(),
        tracks: body.tracks.map((track, index) => ({
          clientKey: track.clientKey, playbackRef: `opaque-ref-${index}`, resumeToken: `opaque-resume-${index}`,
        })),
      };
      return { ok: true, json: async () => issued };
    },
    handleStreamingPlaybackFirstFrame: async event => { calls.push(['firstFrame', event]); },
    handleStreamingPlaybackPosition: async event => { calls.push(['position', event]); },
    handleStreamingPlaybackBoundary: async event => { calls.push(['boundary', event]); },
    handleStreamingPlaybackEnded: async event => { calls.push(['ended', event]); },
    updatePlayerUi: () => {},
  };
  vm.createContext(context);
  loadCapabilityUi(context);
  // The listen helpers name the track identity a queue item's listen key is derived from.
  const files = ['player-track-source.js', 'player-saved-tokens.js', 'player-streaming-engine.js', 'android-bridge-client.js', 'playback-engine.js', 'player-listen-session-helpers.js',
    ...(listen ? ['playback-ownership-helpers.js'] : [])];
  for (const file of files) {
    vm.runInContext(fs.readFileSync(path.join(runtimeDir, file), 'utf8'), context, { filename: file });
  }
  vm.runInContext(`globalThis.api = { connectAndroidBridge, androidNativePlaybackRoute, isAndroidNativePlayback,
    getAndroidNativePlaybackClientId, start: startStreamingTrack, pause: pauseStreamingPlayback,
    resume: resumeStreamingPlayback, seek: seekStreamingPlayback, continuity: scheduleStreamingContinuity,
    setLoop: setStreamingLoop, stop: stopStreamingPlayback, snapshot: getStreamingPlaybackSnapshot,
    opened: streamingPlaybackOpened, native: androidNativePlayback };`, context);
  if (listen) {
    vm.runInContext(`Object.assign(globalThis.api, { postPlaybackSession, canEmitPlaybackSessionSideEffects,
      releasePlaybackOwnership, getPlaybackClaimContext });`, context);
  }
  return { api: context.api, bridge, calls, fetches, context };
}

const commands = (bridge, name) => bridge.sent.filter(message => message.name === name);
const settle = () => new Promise(resolve => setImmediate(resolve));

function state(revision, nativeState, positionMs = 0, currentIndex = 0) {
  return { ...fixture.stateEvent.payload, queueRevision: revision, state: nativeState, positionMs, currentIndex };
}

test('ordinary browsers keep the AudioWorklet path and never touch native playback', async () => {
  const { api, fetches } = createHarness({ shell: false });
  assert.equal(api.androidNativePlaybackRoute(), null);
  assert.equal(api.isAndroidNativePlayback(), false);
  assert.equal(api.getAndroidNativePlaybackClientId(), '');
  assert.equal(api.snapshot().diagnostics.native, undefined);
  assert.equal(fetches.length, 0);
});

test('a negotiated native shell routes a start through one reference batch and a path-free loadQueue', async () => {
  const { api, bridge, fetches } = createHarness();
  const role = await api.start(tracks[0], { startSeconds: 1.5, autoplay: true });

  assert.equal(fetches.length, 1);
  assert.equal(fetches[0].url, '/playback/refs');
  assert.equal(fetches[0].init.method, 'POST');
  assert.deepEqual(fetches[0].body.tracks.map(track => track.path), tracks.map(track => track.path));
  const [load] = commands(bridge, 'playback.loadQueue');
  assert.deepEqual(Object.keys(load.payload).sort(), LOAD_KEYS);
  assert.deepEqual(load.payload.items.map(item => Object.keys(item).sort()), tracks.map(() => ITEM_KEYS));
  assert.deepEqual(load.payload.items.map(item => item.playbackRef), ['opaque-ref-0', 'opaque-ref-1', 'opaque-ref-2']);
  // Each item names its path-free resume token and the artwork the server resolves for it.
  assert.deepEqual(load.payload.items.map(item => [item.resumeToken, item.artworkUrl]), [0, 1, 2].map(index => [
    `opaque-resume-${index}`, `/playback/artwork/opaque-resume-${index}`]));
  assert.equal(load.payload.queueRevision, 1);
  assert.equal(load.payload.positionMs, 1500);
  assert.equal(load.payload.autoplay, true);
  assert.equal(load.payload.items[0].durationMs, 180000);
  assert.ok(bridge.sent.every(message => !JSON.stringify(message).includes('C:/Music')));
  assert.equal(role.track, tracks[0]);
  assert.equal(api.snapshot().diagnostics.native, true);
  assert.equal(api.getAndroidNativePlaybackClientId(), handshakePayload.playback.clientId);
});

// A Play before Android holds the song's queue has nothing to resume: the player starts it afresh.
test('Android is opened only once it holds the song\'s queue', async () => {
  const { api } = createHarness();
  await api.connectAndroidBridge();
  assert.equal(api.opened(), false);
  await api.start(tracks[0], { startSeconds: 0, autoplay: false });
  assert.equal(api.opened(), true);
});

test('Android requests bounded references for pathless CUE queue items', async () => {
  const { context, fetches } = createHarness();
  const cueTracks = [{
    path: 'cue:logical-track',
    cueSegmentRef: 'cue:logical-track',
    title: 'Logical CUE track',
  }];

  const refs = await context.requestAndroidNativePlaybackRefs(cueTracks, 0);

  assert.equal(refs[0].playbackRef, 'opaque-ref-0');
  assert.deepEqual(fetches[0].body.tracks, [{
    clientKey: fetches[0].body.tracks[0].clientKey,
    cueSegmentRef: 'cue:logical-track',
  }]);
  assert.equal(JSON.stringify(fetches[0].body).includes('source_path'), false);
});

test('the album year reaches only an album-details-capable shell', async () => {
  const dated = tracks.map(track => ({ ...track, year: '1999' }));
  const current = createHarness();
  await current.api.start(dated[0]);
  assert.equal(commands(current.bridge, 'playback.loadQueue')[0].payload.items[0].year, '1999');
  // A track started from its row has no year; its album queue entry gives it.
  const fromRow = createHarness();
  fromRow.context.state.player.playbackQueue = { tracks: dated, currentIndex: 0 };
  await fromRow.api.start(tracks[0]);
  assert.ok(commands(fromRow.bridge, 'playback.loadQueue')[0].payload.items.every(item => item.year === '1999'));

  const withoutDetails = {
    ...handshakePayload,
    capabilities: handshakePayload.capabilities.filter(name => name !== 'playback.album_details.v1'),
  };
  const older = createHarness({ respond: message => (message.name === 'bridge.handshake' ? withoutDetails : null) });
  await older.api.start(dated[0]);
  assert.ok(commands(older.bridge, 'playback.loadQueue')[0].payload.items.every(item => !('year' in item)));
});

test('resume tokens reach only a resumption-capable shell and artwork needs a valid token', async () => {
  const withoutResumption = {
    ...handshakePayload,
    capabilities: handshakePayload.capabilities.filter(name => name !== 'playback.resumption.v1'),
  };
  const older = createHarness({ respond: message => (message.name === 'bridge.handshake' ? withoutResumption : null) });
  await older.api.start(tracks[0]);
  const [olderLoad] = commands(older.bridge, 'playback.loadQueue');
  assert.ok(olderLoad.payload.items.every(item => !('resumeToken' in item)));
  assert.equal(olderLoad.payload.items[0].artworkUrl, '/playback/artwork/opaque-resume-0');

  const invalid = createHarness({
    refs: body => ({
      protocol: 1,
      expiresAt: new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString(),
      tracks: body.tracks.map((track, index) => ({
        clientKey: track.clientKey, playbackRef: `opaque-ref-${index}`,
        ...(index === 0 ? {} : { resumeToken: index === 1 ? '../cover/C:/Music' : 7 }),
      })),
    }),
  });
  await invalid.api.start(tracks[0]);
  const [load] = commands(invalid.bridge, 'playback.loadQueue');
  assert.deepEqual(load.payload.items.map(item => [item.artworkUrl, 'resumeToken' in item]), [
    [null, false], [null, false], [null, false]]);
});

test('a partial reference batch never reaches the native queue', async () => {
  const { api, bridge } = createHarness({
    refs: body => ({ protocol: 1, tracks: body.tracks.slice(1).map(track => ({ clientKey: track.clientKey, playbackRef: 'r' })) }),
  });
  await assert.rejects(api.start(tracks[0]), /Playback references are unavailable/);
  assert.equal(commands(bridge, 'playback.loadQueue').length, 0);
});

test('an overtaken start sends nothing and revisions keep increasing', async () => {
  const { api, bridge } = createHarness();
  await api.connectAndroidBridge();
  const [first, second] = await Promise.all([api.start(tracks[0]), api.start(tracks[1])]);
  assert.equal(first, null);
  assert.equal(second.track, tracks[1]);
  const loads = commands(bridge, 'playback.loadQueue');
  assert.deepEqual(loads.map(load => load.payload.queueRevision), [2]);
  assert.equal(loads[0].payload.items.length, 3);
  assert.equal(loads[0].payload.currentIndex, 1);
});

test('native events drive the existing player facade callbacks and stale revisions are ignored', async () => {
  const { api, bridge, calls } = createHarness();
  await api.start(tracks[0]);

  bridge.event('playback.state', state(0, 'playing', 9000));
  assert.equal(calls.length, 0);
  bridge.event('playback.state', state(1, 'playing', 250));
  bridge.event('playback.position', state(1, 'playing', 1250));
  assert.equal(api.snapshot().currentTime, 1.25);
  assert.equal(api.snapshot().paused, false);
  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 1), reason: 'advance' });
  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 1), reason: 'load' });

  assert.deepEqual(calls.map(([name]) => name), ['firstFrame', 'position', 'boundary']);
  assert.equal(calls[0][1].trackPath, tracks[0].path);
  assert.equal(calls[1][1].currentTime, 1.25);
  assert.equal(calls[2][1].outgoingTrackPath, tracks[0].path);
  assert.equal(calls[2][1].incomingTrackPath, tracks[1].path);
  assert.equal(calls[2][1].continuityKind, 'queued-next');
  assert.equal(api.snapshot().duration, 180);

  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 2), reason: 'advance' });
  bridge.event('playback.state', state(1, 'ended', 180000, 2));
  assert.equal(calls.at(-1)[0], 'ended');
  assert.equal(calls.at(-1)[1].trackPath, tracks[2].path);
  assert.equal(api.snapshot().ended, true);
});

// Your words: the tracklist and player still showed the first song while the app played on. A page
// that missed an advance follows the item Android reports instead of waiting for the next one.
test('a page that missed an advance shows the item Android plays', async () => {
  const { api, bridge, context } = createHarness();
  const { player } = withPlayer(context);
  await api.start(tracks[0]);
  // The player shows the song it started (setCurrentPlayerTrack runs beside the engine's start).
  context.state.player.current = tracks[0];
  bridge.event('playback.state', state(1, 'playing', 1000));

  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 2), reason: 'advance' });
  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath).slice(-1), [tracks[2].path]);
  bridge.event('playback.state', state(1, 'playing', 5000, 1));
  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath).slice(-1), [tracks[1].path], 'a state naming another item moves the page too');
  assert.equal(api.snapshot().currentTime, 5);

  // A song the page selected itself, still starting before Android plays it, stays shown.
  const shown = player.tracks.length;
  context.state.player.current = tracks[0];
  context.isPlayerStartPending = trackPath => trackPath === tracks[0].path;
  bridge.event('playback.state', state(1, 'playing', 6000, 2));
  assert.equal(player.tracks.length, shown);
});

/**
 * The album's track rows and the mini player as the page renders them (refreshTrackModalPlaybackState,
 * renderPlayerTimelinePosition), with the harness's engine callbacks and player kept, or with the
 * page's own player and its engine callbacks when [realPlayer].
 */
function withRenderedPlayer(context, { realPlayer = false } = {}) {
  const kept = Object.fromEntries((realPlayer ? ['updatePlayerUi'] : ['handleStreamingPlaybackFirstFrame',
    'handleStreamingPlaybackPosition', 'handleStreamingPlaybackBoundary', 'handleStreamingPlaybackEnded',
    'setCurrentPlayerTrack', 'updatePlayerUi'])
    .map(name => [name, context[name]]));
  const rows = tracks.map((track) => {
    const time = { dataset: { originalDuration: '3:00' }, textContent: '' };
    const classes = new Set();
    return {
      path: track.path,
      time,
      classes,
      dataset: {},
      classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)) },
      getAttribute: name => (name === 'data-track-row-path' ? track.path : null),
      querySelector: selector => (selector === '[data-track-duration-path]' ? time : null),
    };
  });
  // The rows update through the shared AlbumTrackTable playback sync, which reads them from the page.
  const page = { hidden: false, querySelectorAll: () => rows };
  context.document = {
    getElementById: id => (id === 'track-modal' ? page : null),
    querySelectorAll: () => [],
    documentElement: { getAttribute: () => null },
  };
  context.escapeHtml = value => String(value);
  for (const file of ['player-track-source.js', 'album-track-table.js', 'player-and-waveform.js', 'player-loop-playback.js', 'tag-editor-and-optimistic-updates.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtimeDir, file), 'utf8'), context, { filename: file });
  }
  Object.assign(context, kept, { loadPlayingWaveformPeaks: async () => null });
  if (realPlayer) context.loopEditSessionExpiryController = { stop: () => {} };
  context.state.player.waveform = { renderToken: 0 };
  return () => {
    context.refreshTrackModalPlaybackState();
    const playback = context.getPlayerPlaybackSnapshot();
    const mini = { time: { textContent: '' } };
    const status = context.resolvePlayerUiStatus(playback);
    context.renderPlayerTimelinePosition(mini, playback, status);
    const row = rows.find(candidate => candidate.classes.has('is-current'));
    return { row: row?.path, rowTime: row?.time.textContent, mini: status.displayTrack?.path, miniTime: mini.time.textContent };
  };
}

// Owner report, 2026-12-01 (stable 12): when the next song started, the track row and the mini player
// stayed on the first song at 0:00 and never moved, while the phone played the second. Android's
// advance moved the page's queue, but its player stayed on the outgoing song, and every later
// position named the second song and was dropped. The page follows the song Android plays.
test('an advance the player did not move to still shows the next song, and its time moves', async () => {
  const { api, bridge, context } = createHarness();
  const { player } = withPlayer(context);
  const rendered = withRenderedPlayer(context);
  await api.start(tracks[0]);
  context.state.player.current = tracks[0];
  bridge.event('playback.state', state(1, 'playing', 179000));
  assert.equal(rendered().row, tracks[0].path);

  // The boundary leaves the player on the first song, as the report shows.
  context.handleStreamingPlaybackBoundary = async () => {};
  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 1), reason: 'advance' });
  bridge.event('playback.position', state(1, 'playing', 1000, 1));
  const first = rendered();
  bridge.event('playback.position', state(1, 'playing', 6000, 1));
  const later = rendered();

  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath).slice(-1), [tracks[1].path]);
  assert.deepEqual([first.row, first.mini], [tracks[1].path, tracks[1].path]);
  assert.deepEqual([first.rowTime, first.miniTime], ['0:01 / 3:00', '0:01 / 3:00']);
  assert.deepEqual([later.row, later.mini], [tracks[1].path, tracks[1].path]);
  assert.deepEqual([later.rowTime, later.miniTime], ['0:06 / 3:00', '0:06 / 3:00']);
});

// An advance the page never heard, with no state change after it: the next position follows it.
test('a missed advance is followed from the next position, not only from a state change', async () => {
  const { api, bridge, context } = createHarness();
  const { player } = withPlayer(context);
  const rendered = withRenderedPlayer(context);
  await api.start(tracks[0]);
  context.state.player.current = tracks[0];
  bridge.event('playback.state', state(1, 'playing', 179000));

  bridge.event('playback.position', state(1, 'playing', 2000, 1));
  bridge.event('playback.position', state(1, 'playing', 3000, 1));

  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath), [tracks[1].path]);
  assert.deepEqual(rendered(), { row: tracks[1].path, rowTime: '0:03 / 3:00', mini: tracks[1].path, miniTime: '0:03 / 3:00' });
  // A pressed song still starting stays shown: the page selected it itself.
  context.state.player.current = tracks[0];
  context.isPlayerStartPending = trackPath => trackPath === tracks[0].path;
  bridge.event('playback.position', state(1, 'playing', 4000, 1));
  assert.equal(player.tracks.length, 1);
});

// Owner report, 2026-12-02 (stable 14): a page that opened with the morning's song restored kept
// showing it after a new song was pressed, and its row sat at 0:00 through Android's advance. The
// shell had stopped handing the page Android's events (DocumentListeners); given them, the page's own
// player follows both the press and the advance.
test('a page opened on a stale song follows a pressed song and then the advance Android makes, with time moving', async () => {
  const { bridge, context } = createHarness();
  withPlayer(context);
  const rendered = withRenderedPlayer(context, { realPlayer: true });
  // The morning's song, restored paused; Android plays nothing for this page.
  context.state.player.current = tracks[0];
  assert.equal(rendered().mini, tracks[0].path);

  const pressed = context.playTrackFromPayload(tracks[1]);
  await settle();
  const revision = commands(bridge, 'playback.loadQueue')[0].payload.queueRevision;
  await pressed;
  bridge.event('playback.state', state(revision, 'loading', 0, 1));
  bridge.event('playback.state', state(revision, 'playing', 100, 1));
  bridge.event('playback.position', state(revision, 'playing', 1000, 1));
  const started = rendered();
  bridge.event('playback.position', state(revision, 'playing', 6000, 1));
  assert.deepEqual(started, { row: tracks[1].path, rowTime: '0:01 / 3:00', mini: tracks[1].path, miniTime: '0:01 / 3:00' });
  assert.deepEqual(rendered(), { row: tracks[1].path, rowTime: '0:06 / 3:00', mini: tracks[1].path, miniTime: '0:06 / 3:00' });

  bridge.event('playback.currentItem', { ...state(revision, 'playing', 0, 2), reason: 'advance' });
  bridge.event('playback.position', state(revision, 'playing', 2000, 2));
  assert.deepEqual(rendered(), { row: tracks[2].path, rowTime: '0:02 / 3:00', mini: tracks[2].path, miniTime: '0:02 / 3:00' });
  bridge.event('playback.position', state(revision, 'playing', 5000, 2));
  assert.deepEqual(rendered(), { row: tracks[2].path, rowTime: '0:05 / 3:00', mini: tracks[2].path, miniTime: '0:05 / 3:00' });
});

/** Android's answer to `playback.snapshot`, given when the test settles: after every event sent before. */
function answeringSnapshot(live) {
  return message => (message.name === 'playback.snapshot' ? { ok: true, ...live() } : null);
}

// Owner report, 2026-12-23 (stable 31): three songs played with the app in the background; the
// returned page ran through each of them, its row and mini player racing through every position,
// before it reached the song playing. The events Android sent meanwhile all arrive on the return.
// The page asks Android what plays now and shows only that.
test('a returned page shows the song playing now, never the songs and positions played while it was away', async () => {
  let live = state(1, 'playing', 59000, 2);
  const { api, bridge, calls, context } = createHarness({ respond: answeringSnapshot(() => live) });
  const { player } = withPlayer(context);
  const rendered = withRenderedPlayer(context);
  await api.start(tracks[0]);
  context.state.player.current = tracks[0];
  bridge.event('playback.state', state(1, 'playing', 170000));
  bridge.event('playback.position', state(1, 'playing', 171000));
  const left = { tracks: player.tracks.length, calls: calls.length };

  // The return, then everything Android sent since the page left, in order.
  assert.equal(context.resyncAndroidNativePlayback(), true);
  const shown = [];
  const backlog = (name, payload) => {
    bridge.event(name, payload);
    shown.push(rendered());
  };
  for (let index = 0; index < 3; index += 1) {
    if (index) backlog('playback.currentItem', { ...state(1, 'playing', 0, index), reason: 'advance' });
    if (index) backlog('playback.state', state(1, 'playing', 0, index));
    for (let positionMs = index ? 250 : 171250; positionMs < (index === 2 ? 59000 : 180000); positionMs += 250) {
      backlog('playback.position', state(1, 'playing', positionMs, index));
    }
  }
  assert.ok(shown.length > 900, 'the page was away for whole songs');
  assert.deepEqual([...new Set(shown.map(JSON.stringify))].map(JSON.parse),
    [{ row: tracks[0].path, rowTime: '2:51 / 3:00', mini: tracks[0].path, miniTime: '2:51 / 3:00' }],
    'the row and the mini player stay as they were left while the old events arrive');
  assert.equal(player.tracks.length, left.tracks);
  assert.equal(calls.length, left.calls);

  await settle();
  assert.deepEqual(player.tracks.slice(left.tracks).map(([trackPath]) => trackPath), [tracks[2].path],
    'one move, to the song playing now');
  assert.deepEqual(rendered(), { row: tracks[2].path, rowTime: '0:59 / 3:00', mini: tracks[2].path, miniTime: '0:59 / 3:00' });
  assert.equal(commands(bridge, 'playback.snapshot').length, 1);
  assert.equal(commands(bridge, 'playback.loadQueue').length, 1);

  // From then on the page follows Android as before.
  bridge.event('playback.position', state(1, 'playing', 61000, 2));
  assert.deepEqual(rendered(), { row: tracks[2].path, rowTime: '1:01 / 3:00', mini: tracks[2].path, miniTime: '1:01 / 3:00' });

  // A pause from the notification while the page was away again: the page pauses as after such a
  // pause it heard, and sends none back.
  live = state(1, 'paused', 90000, 2);
  context.resyncAndroidNativePlayback();
  bridge.event('playback.position', state(1, 'playing', 70000, 2));
  bridge.event('playback.state', { ...state(1, 'paused', 90000, 2), initiator: 'system' });
  assert.equal(api.snapshot().paused, false);
  await settle();
  assert.equal(api.snapshot().paused, true);
  assert.equal(api.snapshot().currentTime, 90);
  assert.equal(commands(bridge, 'playback.pause').length, 0);
});

// The positions of an hour away, sent by an app that still sends them to a hidden page, arrive before
// the page is shown again: none redraws the player, the song Android moved to is still followed, and
// the time is the last one given.
test('positions that reach a hidden page redraw nothing and keep the time and the song', async () => {
  const { api, bridge, calls, context } = createHarness();
  const { player } = withPlayer(context);
  let draws = 0;
  context.updatePlayerUi = () => { draws += 1; };
  await api.start(tracks[0]);
  context.state.player.current = tracks[0];
  bridge.event('playback.state', state(1, 'playing', 1000));
  context.document = { visibilityState: 'hidden' };
  const before = { draws, calls: calls.length };

  for (let positionMs = 1250; positionMs < 180000; positionMs += 250) bridge.event('playback.position', state(1, 'playing', positionMs));
  assert.deepEqual({ draws, calls: calls.length }, before);
  assert.equal(api.snapshot().currentTime, 179.75);
  bridge.event('playback.position', state(1, 'playing', 500, 1));
  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath), [tracks[1].path]);

  context.document.visibilityState = 'visible';
  bridge.event('playback.position', state(1, 'playing', 750, 1));
  assert.equal(calls.at(-1)[0], 'position');
  assert.equal(calls.at(-1)[1].currentTime, 0.75);
});

// Song and state changes that waited reach the page while it is still hidden. It applies none of
// them: it asks Android once what plays now, so the first frame of the return is already current.
// A song that ended the queue while the page was hidden still starts the next one.
test('a hidden page shows what Android plays now, not the song changes that waited for it', async () => {
  let live = state(1, 'playing', 42000, 2);
  const { api, bridge, calls, context } = createHarness({ respond: answeringSnapshot(() => live) });
  const { player } = withPlayer(context);
  await api.start(tracks[0]);
  context.state.player.current = tracks[0];
  bridge.event('playback.state', state(1, 'playing', 1000));
  context.document = { visibilityState: 'hidden' };

  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 1), reason: 'advance' });
  bridge.event('playback.state', state(1, 'playing', 0, 1));
  bridge.event('playback.position', state(1, 'playing', 250, 1));
  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 2), reason: 'advance' });
  assert.deepEqual(player.tracks, []);
  await settle();
  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath), [tracks[2].path]);
  assert.equal(api.snapshot().currentTime, 42);
  assert.equal(commands(bridge, 'playback.snapshot').length, 1);

  live = state(1, 'ended', 180000, 2);
  bridge.event('playback.state', state(1, 'ended', 180000, 2));
  await settle();
  assert.equal(calls.at(-1)[0], 'ended');
  assert.equal(calls.at(-1)[1].trackPath, tracks[2].path);
});

// Hosted FTC-SHELL-028 on a slow phone: the first frame of the return showed the right song 2.1 s behind,
// because the answer waited that long before the page handled it. Android names when it read a position,
// and the page adds the time since: to the answer, and to the events that waited behind it.
test('a position handled late on a slow phone shows where the song is now', async () => {
  const NOW = 1_793_613_600_000;
  const at = (payload, lateMs) => ({ ...payload, positionAtMs: NOW - lateMs });
  let live = at(state(1, 'playing', 15000, 2), 2100);
  const { api, bridge, context } = createHarness({ respond: answeringSnapshot(() => live) });
  withPlayer(context);
  vm.runInContext(`Date.now = () => ${NOW};`, context);
  await api.start(tracks[0]);
  context.state.player.current = tracks[0];
  bridge.event('playback.state', state(1, 'playing', 1000));
  const shown = () => api.snapshot().currentTime;

  context.resyncAndroidNativePlayback();
  await settle();
  assert.equal(shown(), 17.1);
  bridge.event('playback.position', at(state(1, 'playing', 15250, 2), 1850));
  assert.equal(shown(), 17.1, 'an event that waited behind the answer never pulls the time back');

  bridge.event('playback.position', at(state(1, 'playing', 179500, 2), 2100));
  assert.equal(shown(), 180, "never past the song's end");
  bridge.event('playback.position', at(state(1, 'playing', 20000, 2), -5000));
  assert.equal(shown(), 20, 'a clock set back meanwhile adds nothing');
  bridge.event('playback.position', at(state(1, 'playing', 20250, 2), 3_600_000));
  assert.equal(shown(), 20.25, 'nor does a clock set forward');
  bridge.event('playback.position', state(1, 'playing', 21000, 2));
  assert.equal(shown(), 21, 'an older app names no moment');

  api.native.loop = { kind: 'long-loop', startSeconds: 10, endSeconds: 30, sentRate: 0 };
  bridge.event('playback.position', at(state(1, 'playing', 29000, 2), 2100));
  assert.equal(shown(), 30, "never past the loop's end");
  api.native.loop = null;

  live = at(state(1, 'paused', 40000, 2), 2100);
  context.resyncAndroidNativePlayback();
  await settle();
  assert.equal(shown(), 40, 'a paused song has not gone on');
});

// The page's own Pause, pressed while the return's question is unanswered, is not undone by a state
// Android gave before it took the pause: the page asks again after its command.
test('a pause pressed on the returned page is kept over the state Android gave before it', async () => {
  const answers = [state(1, 'playing', 30000), state(1, 'paused', 30500)];
  const { api, bridge, context } = createHarness({ respond: answeringSnapshot(() => answers.shift()) });
  const { player } = withPlayer(context);
  await api.start(tracks[0]);
  context.state.player.current = tracks[0];
  bridge.event('playback.state', state(1, 'playing', 1000));

  context.resyncAndroidNativePlayback();
  await api.pause();
  await settle();

  assert.equal(commands(bridge, 'playback.snapshot').length, 2);
  assert.deepEqual(player.toggles, [], 'the earlier answer never resumes the paused page');
  assert.equal(api.snapshot().paused, true);
  assert.equal(api.snapshot().currentTime, 30.5);
});

// Nothing is asked of a shell that plays no queue of this page, and an unanswered question does not
// leave the page deaf.
test('a return with no native queue asks nothing, and a refused question leaves the page following events', async () => {
  const refusing = message => (message.name === 'playback.snapshot'
    ? { ok: false, error: { code: 'failed', message: 'No answer' } } : null);
  const { api, bridge, context } = createHarness({ respond: refusing });
  const { player } = withPlayer(context);
  assert.equal(context.resyncAndroidNativePlayback(), false);
  assert.equal(commands(bridge, 'playback.snapshot').length, 0);

  await api.start(tracks[0]);
  context.state.player.current = tracks[0];
  bridge.event('playback.state', state(1, 'playing', 1000));
  assert.equal(context.resyncAndroidNativePlayback(), true);
  await settle();
  bridge.event('playback.position', state(1, 'playing', 2000, 1));
  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath), [tracks[1].path]);
  assert.equal(api.snapshot().currentTime, 2);
});

test('transport commands name the applied revision and continuity reuses the native queue', async () => {
  const { api, bridge } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.state', { ...state(1, 'playing'), sampleRate: 44100 });

  await api.pause();
  assert.equal(api.snapshot().paused, true);
  assert.equal(await api.resume(), true);
  await api.seek(42.5);
  assert.equal(await api.continuity(tracks[1]) !== null, true);
  await api.continuity(tracks[0], { kind: 'long-loop', startSeconds: 10, endSeconds: 20 });
  api.setLoop(false);
  await settle();
  await api.stop('stopped');

  assert.deepEqual(commands(bridge, 'playback.pause').map(message => message.payload), [{}]);
  assert.deepEqual(commands(bridge, 'playback.play').map(message => message.payload), [{ queueRevision: 1 }]);
  assert.deepEqual(commands(bridge, 'playback.seek').map(message => message.payload), [{ queueRevision: 1, positionMs: 42500 }]);
  assert.deepEqual(commands(bridge, 'playback.setLoop').map(message => message.payload),
    [{ queueRevision: 1, startFrame: 441000, endFrame: 882000, sampleRate: 44100, kind: 'long-loop' }]);
  assert.deepEqual(commands(bridge, 'playback.clearLoop').map(message => message.payload), [{ queueRevision: 1 }]);
  assert.equal(commands(bridge, 'playback.stop').length, 1);
  assert.equal(commands(bridge, 'playback.loadQueue').length, 1);
  assert.equal(api.snapshot().mode, 'stopped');
});

test('a seek holds the seekbar at its target over positions Android sent before taking it', async () => {
  const { api, bridge } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.state', state(1, 'playing', 3000));

  await api.seek(42.5);
  bridge.event('playback.position', state(1, 'playing', 3250));
  assert.equal(api.snapshot().currentTime, 42.5);
  bridge.event('playback.state', state(1, 'playing', 3500));
  assert.equal(api.snapshot().currentTime, 42.5);

  bridge.event('playback.position', state(1, 'playing', 42600));
  assert.equal(api.snapshot().currentTime, 42.6);
  // Once Android has reported the target, every later position is its own again.
  bridge.event('playback.position', state(1, 'playing', 3000));
  assert.equal(api.snapshot().currentTime, 3);
});

test('a changed successor reloads the queue from the heard position', async () => {
  const { api, bridge, context } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.state', state(1, 'playing', 30000));
  context.state.player.playbackQueue = { tracks: [tracks[0], tracks[2]], currentIndex: 0 };

  await api.continuity(tracks[2]);
  const loads = commands(bridge, 'playback.loadQueue');
  assert.equal(loads.length, 2);
  assert.equal(loads[1].payload.queueRevision, 2);
  assert.equal(loads[1].payload.positionMs, 30000);
  assert.equal(loads[1].payload.items.length, 2);
  // Android keeps playing the same item; only the queue around it changes.
  assert.equal(loads[1].payload.keepCurrent, true);
  assert.equal(api.native.index, 0);
  assert.equal(api.snapshot().currentTime, 30);
});

test('inside a native shell the web builds and sends no listen write and never releases the claim', async () => {
  const { api, bridge, fetches, context } = createHarness({ listen: true });
  await api.start(tracks[0]);
  bridge.event('playback.ownership', { ...state(1, 'loading'), ownership: 'owned' });
  bridge.event('playback.state', state(1, 'playing', 250));
  vm.runInContext(`state.player.current = ${JSON.stringify(tracks[0])};
    startListenSession(state.player.current);`, context);
  assert.equal(context.state.player.listenSession, null);
  assert.equal(await vm.runInContext(`maybeSendNowPlaying(${JSON.stringify(tracks[0])}, null)`, context), false);
  assert.equal(api.canEmitPlaybackSessionSideEffects(), true);

  await api.pause();
  bridge.event('playback.state', state(1, 'paused', 900));
  assert.equal(await api.releasePlaybackOwnership(), false);
  assert.equal(vm.runInContext("flushListenSessionOnUnload('pagehide', getStreamingPlaybackSnapshot())", context), false);
  await settle();

  assert.deepEqual(bridge.sent.map(message => message.name).filter(name => /listen|releaseOwnership/i.test(name)), []);
  assert.ok(fetches.every(request => !request.url.startsWith('/playback/session')));
  assert.equal(JSON.stringify(api.getPlaybackClaimContext()), '{}');
  bridge.event('playback.ownership', { ...state(1, 'paused'), ownership: 'blocked' });
  assert.equal(api.canEmitPlaybackSessionSideEffects(), false);
});

test('a claim taken by another client is read at once and leaves the native client\'s own ownership alone', async () => {
  const { api, bridge, context } = createHarness();
  let reads = 0;
  context.handlePlaybackOwnershipEvent = async () => { reads += 1; };
  await api.start(tracks[0]);
  bridge.event('playback.ownership', { ...state(1, 'playing'), ownership: 'owned' });
  bridge.event('playback.ownership', { ...state(1, 'paused'), ownership: 'released' });
  assert.equal(reads, 0);

  // The server's playback-claimed, which the phone hears after it paused and gave its claim back.
  bridge.event('playback.ownership', { ...state(1, 'paused'), ownership: 'claimed' });
  assert.equal(reads, 1, 'what plays is read now, not at the next heartbeat');
  assert.equal(api.native.ownership, 'none');

  bridge.event('playback.ownership', { ...state(1, 'playing'), ownership: 'owned' });
  bridge.event('playback.ownership', { ...state(1, 'playing'), ownership: 'claimed' });
  assert.equal(reads, 2);
  assert.equal(api.native.ownership, 'owned', 'only the native client\'s own claim events change its ownership');
});

test('each queued item carries the track number Android names its listen writes with', async () => {
  const { api, bridge } = createHarness();
  await api.start({ ...tracks[0], trackNumber: '01' });
  const [load] = commands(bridge, 'playback.loadQueue');
  assert.deepEqual(load.payload.items.map(item => item.trackNumber), ['01', '', '']);
});

test('the native queue continues into the next album where the web queue would', async () => {
  const nextAlbum = ['Signal D', 'Signal E'].map((title, index) => ({
    ...tracks[0], path: `C:/Music/Android Acceptance/Second/0${index + 1} ${title}.flac`, title, album: 'Second',
  }));
  const { api, bridge, context } = createHarness();
  context.state.player.playbackQueue = { tracks, currentIndex: 0, albumRef: 'first' };
  context.resolveNextPlaybackContextQueue = queue => (queue.albumRef === 'first'
    ? { tracks: nextAlbum, currentIndex: 0, albumRef: 'second' }
    : { tracks: tracks.slice(0, 1), currentIndex: 0, albumRef: 'first' });
  await api.start(tracks[1]);

  const [load] = commands(bridge, 'playback.loadQueue');
  assert.deepEqual(load.payload.items.map(item => item.title),
    ['Signal A', 'Signal B', 'Signal C', 'Signal D', 'Signal E']);
  // Each album is one queue group, so Android's previous and next stay inside it.
  assert.deepEqual(load.payload.items.map(item => item.queueGroup), [0, 0, 0, 1, 1]);
  assert.equal(load.payload.currentIndex, 1);
  assert.equal(api.native.index, 1);
  assert.equal(api.native.items.at(-1), nextAlbum[1]);
  // The first track of the next album is already Android's successor, so nothing reloads.
  bridge.event('playback.state', state(1, 'playing', 1000, 1));
  await api.continuity(tracks[2]);
  assert.equal(commands(bridge, 'playback.loadQueue').length, 1);
});

test('the native queue starts at the album\'s first track so Android\'s previous reaches it', async () => {
  const { api, bridge, context } = createHarness();
  await api.start(tracks[2]);
  const [load] = commands(bridge, 'playback.loadQueue');
  assert.deepEqual(load.payload.items.map(item => item.title), ['Signal A', 'Signal B', 'Signal C']);
  assert.equal(load.payload.currentIndex, 2);
  assert.equal(load.payload.positionMs, 0);

  // A long album sheds earlier tracks before following ones to fit the message budget, never the current item.
  const album = Array.from({ length: 100 }, (_, index) => ({
    ...tracks[0], path: `C:/Music/Long/${index}.flac`, title: 'x'.repeat(500), artist: 'y'.repeat(500),
  }));
  context.state.player.playbackQueue = { tracks: album, currentIndex: 90 };
  await api.start(album[90]);
  const long = commands(bridge, 'playback.loadQueue').at(-1).payload;
  assert.ok(new TextEncoder().encode(JSON.stringify(long)).length <= 60 * 1024);
  assert.equal(long.items[long.currentIndex].title, album[90].title);
  assert.equal(api.native.items[api.native.index], album[90]);
  assert.equal(long.items.length - 1, long.currentIndex + 9);
  assert.ok(long.currentIndex > 0 && long.currentIndex < 90);
  assert.equal(api.native.items.length, long.items.length);
});

test('a loop names the web\'s kind so Android replays a short loop from retained PCM', async () => {
  const { api, bridge } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.state', { ...state(1, 'playing'), sampleRate: 96000 });
  await api.continuity(tracks[0], { kind: 'short-loop', startSeconds: 1.3, endSeconds: 6.3 });
  assert.deepEqual(commands(bridge, 'playback.setLoop').map(message => message.payload),
    [{ queueRevision: 1, startFrame: 124800, endFrame: 604800, sampleRate: 96000, kind: 'short-loop' }]);
});

test('loop points wait for the track\'s own rate and follow it when Android reports another', async () => {
  const { api, bridge } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.state', state(1, 'loading'));
  await api.continuity(tracks[0], { kind: 'long-loop', startSeconds: 2, endSeconds: 9 });
  assert.equal(commands(bridge, 'playback.setLoop').length, 0, 'no rate, no loop points');

  bridge.event('playback.state', { ...state(1, 'playing'), sampleRate: 44100 });
  bridge.event('playback.position', { ...state(1, 'playing', 500), sampleRate: 44100 });
  bridge.event('playback.position', { ...state(1, 'playing', 900), sampleRate: 88200 });
  await settle();
  assert.deepEqual(commands(bridge, 'playback.setLoop').map(message => message.payload), [
    { queueRevision: 1, startFrame: 88200, endFrame: 396900, sampleRate: 44100, kind: 'long-loop' },
    { queueRevision: 1, startFrame: 176400, endFrame: 793800, sampleRate: 88200, kind: 'long-loop' },
  ]);
  api.setLoop(false);
  bridge.event('playback.position', { ...state(1, 'playing', 1200), sampleRate: 48000 });
  await settle();
  assert.equal(commands(bridge, 'playback.setLoop').length, 2, 'a cleared loop is not sent again');
});

test('held references are reused and an expired one is fetched again', async () => {
  const { api, bridge, fetches } = createHarness();
  await api.start(tracks[0]);
  await api.start(tracks[1]);
  assert.equal(fetches.length, 1);
  const loads = commands(bridge, 'playback.loadQueue');
  assert.deepEqual(loads[1].payload.items.map(item => item.playbackRef), ['opaque-ref-0', 'opaque-ref-1', 'opaque-ref-2']);

  bridge.event('playback.referenceExpired', state(2, 'error', 0, 1));
  await settle();
  assert.equal(fetches.length, 2);
  // The playing track is asked for first.
  assert.deepEqual(fetches[1].body.tracks.map(track => track.path), [tracks[1], tracks[2], tracks[0]].map(track => track.path));
});

test('a refreshed reference keeps the opaque listen key Android tells one listen by', async () => {
  const { api, bridge } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.referenceExpired', state(1, 'error', 0, 0));
  await settle();

  const [first, retried] = commands(bridge, 'playback.loadQueue');
  const keys = first.payload.items.map(item => item.listenKey);
  assert.deepEqual(retried.payload.items.map(item => item.listenKey), keys);
  assert.equal(new Set(keys).size, tracks.length);
  assert.ok(keys.every(key => /^lk1-[0-9a-f]{16}$/.test(key)));
  // A different source of the same path is another track, as the web's own track identity says.
  await api.start({ ...tracks[0], src: '/track?id=other' });
  assert.notEqual(commands(bridge, 'playback.loadQueue').at(-1).payload.items[0].listenKey, keys[0]);
});

test('a successor the rebuilt queue cannot reach never reloads Android', async () => {
  const { api, bridge, context } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.state', state(1, 'playing', 30000));
  context.state.player.playbackQueue = { tracks: [tracks[0]], currentIndex: 0 };

  const role = await api.continuity(tracks[2]);
  assert.equal(role.track, tracks[0]);
  assert.equal(commands(bridge, 'playback.loadQueue').length, 1);
});

function withPlayer(context) {
  const storage = new Map();
  const player = { tracks: [], sessions: [], pauses: [], toggles: [], persisted: 0 };
  Object.assign(context, {
    getLocalStorageItem: key => storage.get(key) || '',
    setLocalStorageItem: (key, value) => { storage.set(key, value); return true; },
    setCurrentPlayerTrack: (track, options) => { player.tracks.push([track.path, options]); context.state.player.current = track; },
    beginStreamingPlayerListenSession: (track, startSeconds) => player.sessions.push([track.path, startSeconds]),
    pausePlayerPlaybackForHandoff: snapshot => { player.pauses.push(snapshot); return context.pauseStreamingPlayback(); },
    togglePlayerPlayback: options => player.toggles.push(options),
    persistPlayerState: () => { player.persisted += 1; },
  });
  return { storage, player };
}

function liveHandshake(playback) {
  return message => (message.name === 'bridge.handshake'
    ? { ...handshakePayload, playback: { ...handshakePayload.playback, ...playback } }
    : null);
}

test('a loaded queue is remembered for the next document of the origin', async () => {
  const { api, context } = createHarness();
  const { storage } = withPlayer(context);
  await api.start({ ...tracks[1], year: '1999' });
  const record = JSON.parse(storage.get('albumhaven.androidNativeQueue.v2'));
  // The next document's queue keeps the album year the media card shows.
  assert.equal(record.tracks[1].year, '1999');
  assert.equal(record.clientId, handshakePayload.playback.clientId);
  assert.equal(record.queueRevision, 1);
  // Each track is kept by its resume token: no path or stream address is on the device.
  assert.deepEqual(record.tracks.map(track => track.resumeToken).sort(), tracks.map((_track, index) => `opaque-resume-${index}`));
  assert.ok(record.tracks.every(track => !('path' in track) && !('src' in track)));
});

// The queue as the device keeps it: each fixture track by a token naming its index.
const savedTrack = ({ path: _path, src: _src, ...shown }, index) => ({ ...shown, resumeToken: `kept-resume-${index}` });

test('a reloaded document re-attaches its UI to the queue Android kept playing', async () => {
  const live = { state: 'playing', queueRevision: 7, currentIndex: 1, positionMs: 61500, durationMs: 180000 };
  const { api, bridge, fetches, context } = createHarness({ respond: liveHandshake(live) });
  const { storage, player } = withPlayer(context);
  storage.set('albumhaven.androidNativeQueue.v2', JSON.stringify({
    clientId: handshakePayload.playback.clientId, queueRevision: 7, tracks: tracks.map(savedTrack),
  }));

  assert.equal(await vm.runInContext('attachAndroidNativePlayback({})', context), true);
  assert.equal(commands(bridge, 'playback.loadQueue').length, 0);
  // The one request asks the server for the kept tokens' paths.
  assert.deepEqual(fetches.map(fetched => fetched.url), ['/playback/refs/resume']);
  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath), [tracks[1].path]);
  // Android's listen of the playing item continues; the document starts none.
  assert.deepEqual(player.sessions, []);
  assert.deepEqual(commands(bridge, 'playback.clearLoop').map(message => message.payload), [{ queueRevision: 7 }]);
  assert.equal(api.snapshot().paused, false);
  assert.equal(api.snapshot().currentTime, 61.5);
  assert.equal(api.snapshot().mode, 'playing');
  await api.pause();
  assert.deepEqual(commands(bridge, 'playback.pause').map(message => message.payload), [{}]);
  assert.equal(await api.resume(), true);
  assert.deepEqual(commands(bridge, 'playback.play').map(message => message.payload), [{ queueRevision: 7 }]);
  await api.start(tracks[0]);
  assert.equal(commands(bridge, 'playback.loadQueue')[0].payload.queueRevision, 8);
});

test('a queue another client or revision applied is never adopted', async () => {
  for (const record of [
    { clientId: 'b3c1e2d4-0000-4000-8000-000000000000', queueRevision: 7 },
    { clientId: handshakePayload.playback.clientId, queueRevision: 6 },
  ]) {
    const { bridge, context } = createHarness({
      respond: liveHandshake({ state: 'playing', queueRevision: 7, currentIndex: 0, positionMs: 1000 }),
    });
    const { storage, player } = withPlayer(context);
    storage.set('albumhaven.androidNativeQueue.v2', JSON.stringify({ ...record, tracks }));
    assert.equal(await vm.runInContext('attachAndroidNativePlayback({})', context), false);
    assert.equal(player.tracks.length, 0);
    assert.equal(bridge.sent.filter(message => message.name !== 'bridge.handshake').length, 0);
  }
  const { context } = createHarness({ respond: liveHandshake({ state: 'idle', queueRevision: 7, currentIndex: 0 }) });
  const { storage } = withPlayer(context);
  storage.set('albumhaven.androidNativeQueue.v2', JSON.stringify({
    clientId: handshakePayload.playback.clientId, queueRevision: 7, tracks,
  }));
  assert.equal(await vm.runInContext('attachAndroidNativePlayback({})', context), false);
  assert.equal(vm.runInContext('attachAndroidNativePlayback({})', createHarness({ shell: false }).context), null);
});

test('pauses and resumes from Android controls run the web pause and resume paths once', async () => {
  const { api, bridge, context } = createHarness();
  const { player } = withPlayer(context);
  await api.start(tracks[0]);
  bridge.event('playback.state', state(1, 'playing', 1000));

  bridge.event('playback.state', { ...state(1, 'paused', 4000), initiator: 'system' });
  assert.equal(player.pauses.length, 1);
  // Android paused already (a call took the audio): no pause goes back, which would count as the
  // user's and drop the resume Android holds for the end of the call.
  assert.equal(commands(bridge, 'playback.pause').length, 0);
  assert.equal(player.pauses[0].paused, false);
  assert.equal(player.pauses[0].currentTime, 4);
  assert.equal(api.snapshot().paused, true);
  bridge.event('playback.state', { ...state(1, 'paused', 4000), initiator: 'system' });
  assert.equal(player.pauses.length, 1);

  bridge.event('playback.state', { ...state(1, 'loading', 4000), initiator: 'system' });
  assert.equal(JSON.stringify(player.toggles), '[{"focusTimelineOnResume":false}]');
  assert.equal(api.snapshot().paused, false);
  // The web's own pause is already applied when Android reports it, and is sent.
  await api.pause();
  assert.equal(commands(bridge, 'playback.pause').length, 1);
  bridge.event('playback.state', state(1, 'paused', 5000));
  assert.equal(player.pauses.length, 1);
});

test('a skip from Android controls selects the item Android moved to', async () => {
  const { api, bridge, context } = createHarness();
  const { player } = withPlayer(context);
  context.peekNextQueuedTrack = () => tracks[1];
  let advanced = 0;
  context.getNextQueuedTrack = () => { advanced += 1; return tracks[1]; };
  await api.start(tracks[0]);
  bridge.event('playback.state', state(1, 'playing', 1000));

  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 1), reason: 'next', initiator: 'system' });
  assert.equal(advanced, 1);
  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath), [tracks[1].path]);
  assert.equal(player.tracks[0][1].previousPlaybackSnapshot.currentTime, 1);
  assert.deepEqual(player.sessions, []);
  assert.equal(api.native.index, 1);
  assert.equal(commands(bridge, 'playback.loadQueue').length, 1);

  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 0), reason: 'previous', initiator: 'system' });
  assert.deepEqual(player.tracks.map(([trackPath]) => trackPath), [tracks[1].path, tracks[0].path]);
  assert.equal(context.state.player.playbackQueue.currentIndex, 0);
  // The web's own skips load a queue, so their echoes change nothing.
  bridge.event('playback.currentItem', { ...state(1, 'playing', 0, 1), reason: 'next' });
  assert.equal(player.tracks.length, 2);
});
test('a closing document leaves playback to the media session that outlives it', async () => {
  const { api, bridge } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.state', state(1, 'playing', 1000));
  await api.stop('unload');
  assert.equal(commands(bridge, 'playback.stop').length, 0);
  assert.equal(api.snapshot().paused, false);
  await api.stop('stopped');
  assert.equal(commands(bridge, 'playback.stop').length, 1);
});
test('an ownership read inside the APK waits for the handshake that names the native client', async () => {
  const { context } = createHarness({ listen: true });
  const urls = [];
  context.AbortController = AbortController;
  context.fetch = async (url) => {
    urls.push(url);
    return { ok: true, json: async () => ({ is_playing_elsewhere: false }) };
  };
  await vm.runInContext('handlePlaybackOwnershipEvent()', context);
  assert.deepEqual(urls, [`/playback/state?client_id=${handshakePayload.playback.clientId}`]);
});

test('a playback claim inside the APK waits for the handshake that names the native player', async () => {
  const { context } = createHarness({ listen: true });
  const urls = [];
  context.AbortController = AbortController;
  context.fetch = async (url) => {
    urls.push(url);
    return { ok: true, json: async () => ({ is_playing_elsewhere: false }) };
  };
  const claim = `claimPlaybackOwnership(${JSON.stringify(tracks[0])}, { showBlockedToast: false })`;
  assert.equal(await vm.runInContext(claim, context), true);
  assert.notEqual(vm.runInContext('getPlaybackOwnershipState().lockStatus', context), 'locked');
  assert.equal(urls.length, 1, 'Android claims for itself, and starts only on the word that nobody plays');
  assert.match(urls[0], /^\/playback\/state\?client_id=/, 'read as the native client, never a web claim');
});

test('events the stopped queue still emits never revive playback or ownership', async () => {
  const { api, bridge } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.state', state(1, 'playing', 1000));
  await api.stop('stopped');
  // Android releases its claim with the stop.
  assert.equal(api.native.ownership, 'none');

  bridge.event('playback.state', state(1, 'playing', 2000));
  bridge.event('playback.ownership', { ...state(1, 'playing'), ownership: 'owned' });
  assert.equal(api.snapshot().paused, true);
  assert.equal(api.snapshot().mode, 'stopped');
  assert.equal(api.snapshot().currentTime, 0);
  assert.equal(api.native.ownership, 'none');
  assert.equal(api.snapshot().diagnostics.queueRevision, 0);
});

test('a stop while the first queue load is pending stops what Android loads', async () => {
  let releaseLoad;
  const held = new Promise(resolve => { releaseLoad = resolve; });
  // The shell applies commands in the order they arrive; only the load's answer is delayed.
  let audible = false;
  const { api, bridge } = createHarness({
    respond: (message) => {
      if (message.name === 'playback.loadQueue') {
        audible = message.payload.autoplay;
        return held.then(() => ({ ok: true, queueRevision: message.payload.queueRevision }));
      }
      if (message.name === 'playback.stop') audible = false;
      return null;
    },
  });
  await api.connectAndroidBridge();
  const starting = api.start(tracks[0], { autoplay: true });
  while (!commands(bridge, 'playback.loadQueue').length) await settle();
  await api.stop('stopped');
  assert.deepEqual(bridge.sent.slice(1).map(message => message.name), ['playback.loadQueue', 'playback.stop']);
  releaseLoad();
  assert.equal(await starting, null);
  await settle();

  assert.equal(audible, false, 'Android plays nothing the web shows stopped');
  assert.equal(api.snapshot().mode, 'stopped');
  assert.equal(api.snapshot().diagnostics.queueRevision, 0);
  assert.equal(api.native.ownerIntent, false);
  bridge.event('playback.state', state(1, 'playing', 1000));
  assert.equal(api.snapshot().paused, true);
});

test('a stop after a superseded queue load lands still stops what Android loads', async () => {
  let releaseLoad;
  let releaseRefs;
  const heldLoad = new Promise(resolve => { releaseLoad = resolve; });
  const heldRefs = new Promise(resolve => { releaseRefs = resolve; });
  let audible = false;
  const { api, bridge, fetches } = createHarness({
    refs: (body) => {
      const issued = { protocol: 1, expiresAt: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
        tracks: body.tracks.map((track, index) => ({ clientKey: track.clientKey, playbackRef: `opaque-ref-${index}` })) };
      return fetches.length === 1 ? issued : heldRefs.then(() => issued);
    },
    respond: (message) => {
      if (message.name === 'playback.loadQueue') {
        audible = message.payload.autoplay;
        return heldLoad.then(() => ({ ok: true, queueRevision: message.payload.queueRevision }));
      }
      if (message.name === 'playback.stop') audible = false;
      return null;
    },
  });
  await api.connectAndroidBridge();
  const first = api.start(tracks[0], { autoplay: true });
  while (!commands(bridge, 'playback.loadQueue').length) await settle();
  // The second pick's references are not held yet, so it waits on them while the first load lands.
  const second = api.start({ ...tracks[1], path: 'C:/Music/Elsewhere/01 Signal D.flac' }, { autoplay: true });
  while (fetches.length < 2) await settle();
  releaseLoad();
  assert.equal(await first, null);
  await api.stop('stopped');
  releaseRefs();
  assert.equal(await second, null);
  await settle();

  assert.deepEqual(bridge.sent.slice(1).map(message => message.name), ['playback.loadQueue', 'playback.stop']);
  assert.equal(audible, false, 'Android plays nothing the web shows stopped');
});

// X plays; the switch to Y waits on its references, or on its posted load when `holdLoad` is set.
async function pauseDuringSwitch({ holdLoad }) {
  let releaseRefs;
  let releaseLoad;
  const heldRefs = new Promise(resolve => { releaseRefs = resolve; });
  const heldLoad = new Promise(resolve => { releaseLoad = resolve; });
  let audible = false;
  const { api, bridge, fetches } = createHarness({
    refs: (body) => {
      const issued = { protocol: 1, expiresAt: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
        tracks: body.tracks.map((track, index) => ({ clientKey: track.clientKey, playbackRef: `opaque-ref-${index}` })) };
      return fetches.length === 1 || holdLoad ? issued : heldRefs.then(() => issued);
    },
    respond: (message) => {
      if (message.name === 'playback.loadQueue') {
        audible = message.payload.autoplay;
        if (message.payload.queueRevision === 2 && holdLoad) {
          return heldLoad.then(() => ({ ok: true, queueRevision: 2 }));
        }
      }
      if (message.name === 'playback.pause' || message.name === 'playback.stop') audible = false;
      return null;
    },
  });
  await api.start(tracks[0], { autoplay: true });
  bridge.event('playback.state', state(1, 'playing', 30000));
  const switching = api.start({ ...tracks[1], path: 'C:/Music/Elsewhere/01 Signal D.flac' }, { autoplay: true });
  if (holdLoad) {
    while (commands(bridge, 'playback.loadQueue').length < 2) await settle();
  } else {
    while (fetches.length < 2) await settle();
  }
  await api.pause();
  releaseRefs();
  releaseLoad();
  assert.equal(await switching, null);
  await settle();

  assert.equal(audible, false, 'Android plays nothing while the web shows a pause');
  assert.equal(api.snapshot().paused, true);
  assert.equal(api.snapshot().mode, 'stopped');
  assert.equal(api.snapshot().currentTime, 30, 'the next play restarts the shown track where it paused');
  return bridge.sent.slice(1).map(message => message.name);
}

test('a pause while a track switch waits on references supersedes the switch', async () => {
  assert.deepEqual(await pauseDuringSwitch({ holdLoad: false }), ['playback.loadQueue', 'playback.stop']);
});

test('a pause after a track switch posted its load stops what Android loads', async () => {
  assert.deepEqual(await pauseDuringSwitch({ holdLoad: true }),
    ['playback.loadQueue', 'playback.loadQueue', 'playback.stop']);
});

test('a pause while a queue replacement waits on references keeps Android paused', async () => {
  let releaseRefs;
  const heldRefs = new Promise(resolve => { releaseRefs = resolve; });
  const { api, bridge, context, fetches } = createHarness({
    refs: (body) => {
      const issued = { protocol: 1, expiresAt: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
        tracks: body.tracks.map((track, index) => ({ clientKey: track.clientKey, playbackRef: `opaque-ref-${index}` })) };
      return fetches.length === 1 ? issued : heldRefs.then(() => issued);
    },
  });
  await api.start(tracks[0], { autoplay: true });
  bridge.event('playback.state', state(1, 'playing', 30000));
  const successor = { ...tracks[2], path: 'C:/Music/Elsewhere/03 Signal E.flac' };
  context.state.player.playbackQueue = { tracks: [tracks[0], successor], currentIndex: 0 };
  const replacing = api.continuity(successor);
  while (fetches.length < 2) await settle();
  await api.pause();
  releaseRefs();
  assert.notEqual(await replacing, null);

  const loads = commands(bridge, 'playback.loadQueue');
  assert.equal(loads.length, 2);
  assert.equal(loads[1].payload.keepCurrent, true);
  assert.equal(loads[1].payload.autoplay, false);
  assert.equal(api.snapshot().paused, true);
});

test('a start whose references or queue load fail leaves Android no owner intent', async () => {
  const refused = createHarness({ refs: () => ({ protocol: 1, tracks: [] }) });
  await assert.rejects(refused.api.start(tracks[0]), /Playback references are unavailable/);
  assert.equal(refused.api.native.ownerIntent, false);

  const rejected = createHarness({
    respond: message => (message.name === 'playback.loadQueue'
      ? { ok: false, error: { code: 'invalid_queue', message: 'Refused' } } : null),
  });
  await assert.rejects(rejected.api.start(tracks[0]), /Refused/);
  assert.equal(rejected.api.native.ownerIntent, false);
});

test('a refused resume leaves Android no owner intent', async () => {
  const { api, bridge } = createHarness({
    respond: message => (message.name === 'playback.play'
      ? { ok: false, error: { code: 'invalid_state', message: 'Refused' } } : null),
  });
  await api.start(tracks[0], { autoplay: false });
  bridge.event('playback.state', state(1, 'paused'));
  await assert.rejects(api.resume(), /Refused/);
  assert.equal(api.native.ownerIntent, false);
});

test('a reference that expires again after a recovered one is refreshed again', async () => {
  const { api, bridge, fetches } = createHarness();
  await api.start(tracks[0]);
  bridge.event('playback.referenceExpired', state(1, 'error', 0, 0));
  await settle();
  assert.equal(fetches.length, 2);
  bridge.event('playback.state', state(2, 'playing', 5000));

  bridge.event('playback.referenceExpired', state(2, 'error', 0, 0));
  await settle();
  assert.equal(fetches.length, 3);
  assert.equal(api.snapshot().mode, 'starting');
  // A refreshed reference that expires before it plays is a real failure.
  bridge.event('playback.referenceExpired', state(3, 'error', 0, 0));
  assert.equal(api.snapshot().mode, 'error');
});
test('references are asked for the started track first, then the ones after it, then the ones before', async () => {
  const { api, fetches, context } = createHarness();
  context.state.player.playbackQueue = { tracks, currentIndex: 1 };
  await api.start(tracks[1]);
  const refs = fetches.find(({ url }) => String(url) === '/playback/refs');
  assert.deepEqual(refs.body.tracks.map(track => track.path), [tracks[1].path, tracks[2].path, tracks[0].path]);
});

// Play again while a song is still starting is ignored.
async function rowPressesInTheApp(options = {}) {
  const harness = createHarness(options);
  const { api, context } = harness;
  let now = 0;
  context.performance = { now: () => now };
  for (const file of ['player-loop-playback.js', 'player-track-source.js', 'album-track-table.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtimeDir, file), 'utf8'), context, { filename: file });
  }
  Object.assign(context, {
    getPlayerPlaybackSnapshot: api.snapshot,
    canStartPlaybackInThisTab: () => true,
    setCurrentPlayerTrack: (track) => { context.state.player.current = track; },
    renderSelectedTrackState: () => {},
    beginStreamingPlayerListenSession: () => {},
    setAlbumPlaybackQueue: () => {},
    closeListenSegment: () => {},
    markListenSessionPaused: () => {},
    maybeScrobbleListenSession: async () => {},
    persistPausedListenSession: async () => {},
    releasePlaybackOwnership: async () => {},
    focusPlayerTimeline: () => {},
    updatePlayerUi: () => {},
    triggerAlbumTrackPlayActivation: () => {},
    usesMobilePageLayout: () => true,
    document: { getElementById: () => ({ hidden: true }) },
  });
  context.window.AlbumHavenCapabilities = { ...context.window.AlbumHavenCapabilities, allows: () => true };
  await api.connectAndroidBridge();
  const track = tracks[1];
  const attributes = { 'data-src': track.src, 'data-track-path': track.path, 'data-track-duration-seconds': '180' };
  const button = {
    getAttribute: key => attributes[key] || '',
    classList: { contains: () => false },
    click: () => context.activateSharedTrackButton(button),
  };
  const row = { dataset: {}, querySelector: () => button, ownerDocument: { getSelection: () => null } };
  const settled = async () => { for (let turn = 0; turn < 4; turn += 1) await settle(); };
  return {
    ...harness,
    settled,
    setNow: (value) => { now = value; },
    async press() {
      button.click();
      await settled();
    },
    async doubleTap() {
      for (const detail of [1, 2]) {
        context.handleAlbumTrackRowClick({
          detail, currentTarget: row, target: { closest: () => null }, preventDefault() {},
        });
        await settled();
      }
    },
  };
}

for (const waiting of ['references', 'loadQueue answer']) {
  for (const again of ['presses', 'a double tap']) {
    test(`${again} on a row waiting for its ${waiting} send one loadQueue`, async () => {
      let answer;
      const held = new Promise((resolve) => { answer = resolve; });
      const app = await rowPressesInTheApp(waiting === 'references' ? {} : {
        respond: message => (message.name === 'playback.loadQueue'
          ? held.then(() => ({ ok: true, queueRevision: message.payload.queueRevision })) : null),
      });
      if (waiting === 'references') {
        const answered = app.context.fetch;
        app.context.fetch = async (...request) => {
          const response = answered(...request);
          await held;
          return response;
        };
      }
      if (again === 'presses') await app.press();
      else await app.doubleTap();
      for (let press = 0; press < 3; press += 1) await app.press();
      answer();
      await app.settled();

      assert.equal(app.fetches.length, 1, 'the references are asked for once');
      assert.equal(commands(app.bridge, 'playback.loadQueue').length, 1);
      assert.equal(commands(app.bridge, 'playback.pause').length, 0);
    });
  }
}

test('a press while Android loads or buffers is ignored, and once it plays the row pauses', async () => {
  const app = await rowPressesInTheApp();
  await app.press();
  const [load] = commands(app.bridge, 'playback.loadQueue');
  const report = nativeState => app.bridge.event('playback.state',
    state(load.payload.queueRevision, nativeState, 0, load.payload.currentIndex));
  for (const starting of ['answered', 'loading', 'buffering']) {
    if (starting !== 'answered') report(starting);
    await app.press();
    await app.doubleTap();
    assert.equal(commands(app.bridge, 'playback.pause').length, 0, `no pause while ${starting}`);
    assert.equal(commands(app.bridge, 'playback.loadQueue').length, 1, `no second load while ${starting}`);
  }
  report('playing');
  report('buffering');
  await app.press();
  assert.equal(commands(app.bridge, 'playback.pause').length, 1, 'a song that has sounded pauses, buffering or not');
});

test('a start Android reports failed can be pressed again at once', async () => {
  const app = await rowPressesInTheApp();
  await app.press();
  const [load] = commands(app.bridge, 'playback.loadQueue');
  app.bridge.event('playback.state', state(load.payload.queueRevision, 'error', 0, load.payload.currentIndex));
  await app.settled();
  const before = app.bridge.sent.length;
  await app.press();

  assert.ok(app.bridge.sent.slice(before).some(({ name }) => name === 'playback.loadQueue' || name === 'playback.play'));
});

test('a loadQueue the bridge timed out can be pressed again at once', async () => {
  let unanswered = true;
  const app = await rowPressesInTheApp({
    respond: message => (message.name === 'playback.loadQueue' && unanswered ? new Promise(() => {}) : null),
  });
  const deadlines = [];
  app.context.setTimeout = (callback, delay) => {
    if (delay !== 15_000) return setTimeout(callback, delay);
    deadlines.push(callback);
    return 0;
  };
  await app.press();
  assert.equal(commands(app.bridge, 'playback.loadQueue').length, 1);
  unanswered = false;
  for (const deadline of deadlines.splice(0)) deadline();
  await app.settled();
  await app.press();

  assert.equal(commands(app.bridge, 'playback.loadQueue').length, 2);
});

test('references that never answer stop holding the row after fifteen seconds', async () => {
  const app = await rowPressesInTheApp();
  let asked = 0;
  app.context.fetch = () => {
    asked += 1;
    return new Promise(() => {});
  };
  await app.press();
  app.setNow(14_999);
  await app.press();
  assert.equal(asked, 1);
  app.setNow(15_000);
  await app.press();

  assert.equal(asked, 2);
});

// One song whose file is gone (moved, renamed by a tag save, or on a drive that is off) must not stop the
// others. The server answers it without a reference; a request for gone songs alone is refused with 404.
function goneSongHarness(gone, queueTracks = tracks) {
  const harness = createHarness({
    refs: body => (body.tracks.every(track => gone.has(track.path || track.cueSegmentRef)) ? null : {
      protocol: 1,
      expiresAt: new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString(),
      tracks: body.tracks.map((track) => {
        const identity = track.path || track.cueSegmentRef;
        const index = queueTracks.findIndex(item => item.path === identity);
        return gone.has(identity) ? { clientKey: track.clientKey, playbackRef: null }
          : { clientKey: track.clientKey, playbackRef: `ref-${index}`, resumeToken: `resume-${index}` };
      }),
    }),
  });
  const { context } = harness;
  const issue = context.fetch;
  context.fetch = async (url, init) => {
    const response = await issue(url, init);
    return url === '/playback/refs' && await response.json() === null
      ? { ok: false, status: 404, json: async () => ({}) } : response;
  };
  context.state.player.playbackQueue = { tracks: queueTracks, currentIndex: 0 };
  // The page's own queue steps, and the player that follows them.
  const queueSource = fs.readFileSync(path.join(runtimeDir, 'tag-editor-and-optimistic-updates.js'), 'utf8').replace(/\r\n/g, '\n');
  for (const name of ['nextQueuedPlace', 'peekNextQueuedTrack', 'getNextQueuedTrack']) {
    const source = queueSource.match(new RegExp(`^function ${name}\\([\\s\\S]*?\\n}\\n`, 'm'));
    if (source) vm.runInContext(source[0], context);
  }
  context.resolveNextPlaybackContextQueue = () => null;
  context.setCurrentPlayerTrack = track => { context.state.player.current = track; };
  context.unplayable = [];
  context.showUnplayablePlayerTrack = track => { context.unplayable.push(track.path); };
  return { ...harness, gone };
}
const loadedTitles = bridge => commands(bridge, 'playback.loadQueue').map(load => load.payload.items.map(item => item.title));

test('a gone song in the middle of the queue is passed: the chosen song plays and the one after it follows', async () => {
  const { api, bridge, context } = goneSongHarness(new Set([tracks[1].path]));
  context.state.player.current = tracks[0];
  const role = await api.start(tracks[0]);
  assert.equal(role.track, tracks[0]);
  assert.deepEqual(loadedTitles(bridge), [['Signal A', 'Signal C']]);
  assert.equal(commands(bridge, 'playback.loadQueue')[0].payload.currentIndex, 0);
  assert.deepEqual(context.unplayable, []);

  // The page agrees with Android on what comes next, so it does not send the queue again.
  assert.equal(context.peekNextQueuedTrack(), tracks[2]);
  await api.continuity(context.peekNextQueuedTrack());
  assert.equal(commands(bridge, 'playback.loadQueue').length, 1);
  assert.equal(context.getNextQueuedTrack(), tracks[2]);
  assert.equal(context.state.player.playbackQueue.currentIndex, 2);
  assert.deepEqual(context.state.player.playbackQueue.tracks, tracks, 'the gone song keeps its place in the queue');
});

test('a CUE track whose key changed is passed as any other gone song', async () => {
  const cue = { path: 'cue:old-key', cueSegmentRef: 'cue:old-key', title: 'Old key' };
  const { api, bridge, context } = goneSongHarness(new Set([cue.path]), [tracks[0], cue, tracks[2]]);
  context.state.player.current = tracks[0];
  await api.start(tracks[0]);
  assert.deepEqual(loadedTitles(bridge), [['Signal A', 'Signal C']]);
  assert.equal(context.peekNextQueuedTrack(), tracks[2]);
});

test('references that expired after a day come back for the songs still there, at the heard place', async () => {
  const { api, bridge, context, gone } = goneSongHarness(new Set());
  context.state.player.current = tracks[0];
  await api.start(tracks[0]);
  bridge.event('playback.state', state(1, 'playing', 42000));
  gone.add(tracks[1].path);
  bridge.event('playback.referenceExpired', state(1, 'error', 42000, 0));
  await settle();
  assert.deepEqual(loadedTitles(bridge).at(-1), ['Signal A', 'Signal C']);
  assert.equal(commands(bridge, 'playback.loadQueue').at(-1).payload.positionMs, 42000);
  assert.deepEqual(context.unplayable, []);
});

test('a gone song before the chosen one moves the place of the chosen one in the queue Android gets', async () => {
  const { api, bridge } = goneSongHarness(new Set([tracks[0].path]));
  await api.start(tracks[2]);
  assert.deepEqual(loadedTitles(bridge), [['Signal B', 'Signal C']]);
  assert.equal(commands(bridge, 'playback.loadQueue')[0].payload.currentIndex, 1);
  assert.equal(api.native.index, 1);
});

test('a gone song asked for alone leaves the queue whose references are held', async () => {
  const { api, bridge, gone } = goneSongHarness(new Set());
  await api.start(tracks[0]);
  api.native.refs.delete(tracks[1].path);
  gone.add(tracks[1].path);
  await api.start(tracks[2]);
  assert.deepEqual(loadedTitles(bridge).at(-1), ['Signal A', 'Signal C']);
});

test('a queue change around a playing song reaches Android although a gone song stands between', async () => {
  const added = { ...tracks[2], path: 'C:/Music/Android Acceptance/04 Signal D.flac', src: '/track?id=3', title: 'Signal D' };
  const queueTracks = [...tracks, added];
  const { api, bridge, context } = goneSongHarness(new Set([tracks[1].path]), queueTracks);
  context.state.player.current = tracks[0];
  await api.start(tracks[0]);
  context.state.player.playbackQueue.tracks = [tracks[0], tracks[1], added, tracks[2]];
  assert.equal(context.peekNextQueuedTrack(), added);
  let leftOutWhenDrawn = null;
  context.updatePlayerUi = () => { leftOutWhenDrawn = [...api.native.leftOut]; };
  await api.continuity(added);
  assert.equal(leftOutWhenDrawn?.length, 1, 'the player is drawn again once the songs left out are known');
  const [, changed] = commands(bridge, 'playback.loadQueue');
  assert.deepEqual(changed.payload.items.map(item => item.title), ['Signal A', 'Signal D', 'Signal C']);
  assert.equal(changed.payload.keepCurrent, true);
});

test('the last song of a queue whose end is gone ends the playback instead of starting the gone one', async () => {
  const { api, bridge, calls, context } = goneSongHarness(new Set([tracks[2].path]));
  context.state.player.current = tracks[1];
  await api.start(tracks[1]);
  bridge.event('playback.state', state(1, 'ended', 180000, 1));
  await settle();
  assert.equal(calls.find(([name]) => name === 'ended')[1].startNextTrackPath, '');
});

test('a song that is back plays from its old place at the next start', async () => {
  const { api, bridge, context, gone } = goneSongHarness(new Set([tracks[1].path]));
  context.state.player.current = tracks[0];
  await api.start(tracks[0]);
  gone.clear();
  await api.start(tracks[0]);
  assert.deepEqual(loadedTitles(bridge).at(-1), ['Signal A', 'Signal B', 'Signal C']);
  assert.equal(context.peekNextQueuedTrack(), tracks[1]);
});

test('a chosen song that is gone says so, as in a browser, and starts nothing', async () => {
  const { api, bridge, context } = goneSongHarness(new Set([tracks[1].path]));
  await api.start(tracks[0]);
  await assert.rejects(api.start(tracks[1]), /Playback track is unavailable/);
  assert.deepEqual(context.unplayable, [tracks[1].path]);
  assert.equal(commands(bridge, 'playback.loadQueue').length, 1);
  // The song before it stops, as a browser's does, so the player does not turn back to it.
  assert.equal(commands(bridge, 'playback.stop').length, 1);
  assert.equal(api.native.ownerIntent, false);
});

test('a saved song restored without playing keeps Play, and a later start clears the message', async () => {
  const { api, context, gone } = goneSongHarness(new Set(tracks.map(track => track.path)));
  await assert.rejects(api.start(tracks[0], { autoplay: false }), /Playback track is unavailable/);
  assert.deepEqual(context.unplayable, []);
  gone.clear();
  context.state.player.unplayableTrackPath = tracks[0].path;
  await api.start(tracks[0]);
  assert.equal(context.state.player.unplayableTrackPath, '');
});
