const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const { playerCoverAddressSource } = require('../helpers/player-cover-address.js');

const waveformPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'player-and-waveform.js',
);
const loopPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'player-loop-playback.js',
);
const peaksPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'player-waveform-peaks.js',
);
const waveformSource = fs.readFileSync(waveformPath, 'utf8');
const loopSource = fs.readFileSync(loopPath, 'utf8');
const compactHelpersPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'compact-player-helpers.js');
const compactHelpersSource = fs.readFileSync(compactHelpersPath, 'utf8');
const peaksSource = fs.readFileSync(peaksPath, 'utf8');

test('waveform peak shaping preserves silence and separates hits from quieter material', () => {
  const { context } = loadRuntime();

  assert.equal(context.shapeWaveformPeak(0), 0);
  assert.equal(context.shapeWaveformPeak(1), 1);
  assert.ok(context.shapeWaveformPeak(0.5) < 0.25);
  assert.ok(context.shapeWaveformPeak(0.8) < 0.65);
});

test('updateWaveformAppearance publishes the effective seekbar presentation', async () => {
  const player = {
    attributes: {},
    getAttribute(name) { return this.attributes[name] ?? null; },
    querySelectorAll() { return []; },
    setAttribute(name, value) {
      this.attributes[name] = value;
    },
  };
  const wrapClasses = new Set();
  const documentRootClasses = new Set();
  const classList = (classes) => ({
    toggle(name, force) {
      if (force) classes.add(name);
      else classes.delete(name);
    },
  });
  const wrap = { classList: classList(wrapClasses) };
  const timeline = { parentElement: wrap };
  const waveformCanvas = { hidden: false, getContext: () => null };
  const documentRoot = { classList: classList(documentRootClasses) };
  const { context } = loadRuntime({
    document: {
      documentElement: documentRoot,
      getElementById(id) {
        if (id === 'player-timeline') return timeline;
        if (id === 'player-waveform-canvas') return waveformCanvas;
        return null;
      },
      querySelector(selector) {
        return selector === '.global-player' ? player : null;
      },
      querySelectorAll() { return []; },
      addEventListener() {},
    },
  });

  context.state.player.appearance.seekbarMode = 'default';
  await context.updateWaveformAppearance();

  assert.equal(player.attributes['data-player-seekbar-presentation'], 'regular');
  assert.equal(documentRootClasses.has('has-waveform-player'), false);
  assert.equal(wrapClasses.has('is-waveform'), false);

  context.state.player.appearance.seekbarMode = 'waveform';
  await context.updateWaveformAppearance();

  assert.equal(player.attributes['data-player-seekbar-presentation'], 'waveform');
  assert.equal(documentRootClasses.has('has-waveform-player'), true);
  assert.equal(wrapClasses.has('is-waveform'), true);

  context.state.player.appearance.seekbarMode = 'default';
  context.state.player.loopActive = true;
  await context.updateWaveformAppearance();

  assert.equal(player.attributes['data-player-seekbar-presentation'], 'waveform');
  assert.equal(documentRootClasses.has('has-waveform-player'), true);
  assert.equal(wrapClasses.has('is-waveform'), true);
});

// The playing song's waveform never disappears for a moment at a switch: it stays until the new song
// plays.
test('a pressed song that has not sounded yet leaves the playing song its waveform', async () => {
  const canvas = { hidden: false };
  const { context } = loadRuntime();
  context.getPlayerElements = () => ({ waveformCanvas: canvas });
  context.setPlayerSeekbarPresentation = () => {};
  const drawn = [];
  context.drawWaveformOnCanvas = (_canvas, waveform) => drawn.push(waveform);
  const peaks = { left: [0.5], right: [0.5] };
  Object.assign(context.state.player, {
    current: { path: 'old.flac' }, selectedTrack: { path: 'new.flac' },
  });
  context.state.player.appearance.seekbarMode = 'waveform';
  context.state.player.waveform.compactPeaks = { path: 'old.flac', data: peaks };

  await context.updateWaveformAppearance();

  assert.deepEqual(drawn, [peaks]);
});

function waveformSwitch() {
  const { context } = loadRuntime();
  const old = { src: 'old', path: 'old.flac', title: 'Old' };
  const next = { src: 'new', path: 'new.flac', title: 'New' };
  const oldPeaks = { left: [0.2], right: [0.2] };
  const newPeaks = { left: [0.9], right: [0.9] };
  const canvas = {};
  const shows = [];
  const snapshot = { src: 'old', currentTime: 100, duration: 200, generation: 1 };
  context.getPlayerElements = () => ({ waveformCanvas: canvas });
  context.getPlayerPlaybackSnapshot = () => ({ ...snapshot });
  context.setPlayerSeekbarPresentation = () => {};
  context.renderGlobalPlayerMetadata = () => {};
  context.clearWaveformCanvas = () => shows.push({ data: null });
  context.drawWaveformOnCanvas = (_canvas, data, progress) => shows.push({ data: data || null, progress });
  context.updatePlayerUi = () => { void context.updateWaveformAppearance(); };
  context.state.player.current = old;
  context.state.player.streaming = { mode: 'playing' };
  context.state.player.waveform.compactPeaks = { path: old.path, generation: 1, data: oldPeaks };
  return { context, old, next, oldPeaks, newPeaks, shows, snapshot };
}

// The playing song's waveform never disappears for a moment: it stays until the new song is playing.
test('a switch keeps the old waveform, never blank, until the pressed song sounds, then shows its own', async () => {
  const { context, next, oldPeaks, newPeaks, shows, snapshot } = waveformSwitch();
  await context.updateWaveformAppearance();
  shows.length = 0;

  // The press: title and time switch, the old song still sounds.
  context.state.player.selectedTrack = next;
  await context.updateWaveformAppearance();
  // Its peaks arrive before its sound.
  context.state.player.waveform.compactPeaks = { path: next.path, generation: 2, data: newPeaks };
  await context.updateWaveformAppearance();
  // The stream starts over: a new generation, the clock at the new start, no audio yet.
  Object.assign(snapshot, { src: 'new', currentTime: 0, duration: 180, generation: 2 });
  context.state.player.streaming.mode = 'starting';
  await context.updateWaveformAppearance();
  // The start returns, still before any sound.
  context.setCurrentPlayerTrack(next, { persist: false });
  context.state.player.selectedTrack = null;
  await context.updateWaveformAppearance();
  // A repaint (palette, resize) meanwhile.
  await context.updateWaveformAppearance(true);

  assert.ok(shows.at(-1).data === oldPeaks, 'the old song\u2019s waveform is still up');
  assert.deepEqual(shows.filter((shown) => shown.data && shown.data !== oldPeaks), [], 'not the new one before it sounds');
  assert.deepEqual([...new Set(shows.filter((shown) => shown.data).map((shown) => shown.progress))], [0.5],
    'where it was, never jumped to the new start');
  const blanks = shows.map((shown, index) => ({ shown, index }))
    .filter(({ shown, index }) => !shown.data && !shows[index + 1]?.data);
  assert.deepEqual(blanks, [], 'no blank is left on screen');

  shows.length = 0;
  context.state.player.streaming.mode = 'playing';
  await context.updateWaveformAppearance();
  assert.ok(shows.at(-1).data === newPeaks, 'the new one once it sounds');
});

test('in the Android app, where only the engine snapshot says starting, the old waveform stays until sound', async () => {
  const { context, next, oldPeaks, newPeaks, shows, snapshot } = waveformSwitch();
  // The native engine never moves the web engine's mode.
  context.state.player.streaming.mode = 'stopped';
  snapshot.mode = 'playing';
  await context.updateWaveformAppearance();
  shows.length = 0;

  context.state.player.selectedTrack = next;
  await context.updateWaveformAppearance();
  context.state.player.waveform.compactPeaks = { path: next.path, generation: 2, data: newPeaks };
  Object.assign(snapshot, { src: 'new', currentTime: 0, duration: 180, generation: 2, mode: 'starting' });
  context.setCurrentPlayerTrack(next, { persist: false });
  context.state.player.selectedTrack = null;
  await context.updateWaveformAppearance();
  assert.ok(shows.at(-1).data === oldPeaks, 'the old song\u2019s, until it sounds');

  snapshot.mode = 'playing';
  await context.updateWaveformAppearance();
  assert.ok(shows.at(-1).data === newPeaks, 'the new one once it sounds');
});

test('with nothing to play the kept waveform goes', async () => {
  const { context, shows } = waveformSwitch();
  await context.updateWaveformAppearance();
  context.setCurrentPlayerTrack(null, { persist: false });
  await context.updateWaveformAppearance();
  assert.equal(shows.at(-1).data, null);
});

test('a song that sounds with no peaks yet never keeps the previous song\u2019s waveform', async () => {
  const { context, next, shows, snapshot } = waveformSwitch();
  await context.updateWaveformAppearance();
  Object.assign(snapshot, { src: 'new', currentTime: 1, duration: 180, generation: 2 });
  context.setCurrentPlayerTrack(next, { persist: false });
  await context.updateWaveformAppearance();
  assert.equal(shows.at(-1).data, null);
});

test('saved-loop waveform settings refresh even without a main-player track', async () => {
  const modes = [];
  const { context } = loadRuntime();
  context.refreshUtilityLoopStereoWaveforms = () => {
    modes.push(context.state.player.appearance.seekbarMode);
  };
  assert.equal(context.state.player.current, null);
  context.state.player.appearance.seekbarMode = 'waveform';
  await context.updateWaveformAppearance(true);
  context.state.player.appearance.seekbarMode = 'default';
  await context.updateWaveformAppearance(true);
  assert.deepEqual(modes, ['waveform', 'default']);
});

test('loaded track uses its resolved album cover when the track payload omits artwork', () => {
  const coverButton = {
    hidden: true,
    style: { backgroundImage: '' },
    textContent: '',
    classList: {
      toggle() {},
      remove() {},
    },
  };
  let imageProbe = null;
  class LoadedImage {
    constructor() {
      imageProbe = this;
    }
  }
  const album = { cover_ref: 'C:/Music/Artist/Album/cover.jpg' };
  const { context } = loadRuntime({
    Image: LoadedImage,
    resolveAlbumForPlayerTrack: () => album,
  });
  context.state.coverRefreshTokens = {};
  context.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__ = { bootstrap: { coverCacheToken: 'start' } };
  vm.runInContext(playerCoverAddressSource, context);
  context.getPlayerElements = () => ({ coverButton });

  context.setCurrentPlayerTrack({
    src: '/track?path=track.flac',
    path: 'C:/Music/Artist/Album/track.flac',
    title: 'Track',
    album: 'Album',
  }, { persist: false });
  imageProbe.onload();

  assert.equal(context.state.player.current.coverRef, album.cover_ref);
  assert.equal(imageProbe.src, `/cover/${encodeURIComponent(album.cover_ref)}?size=480&v=process-start`);
  assert.equal(
    coverButton.style.backgroundImage,
    `url("/cover/${encodeURIComponent(album.cover_ref)}?size=480&v=process-start")`,
  );
  assert.equal(coverButton.hidden, false);
});

// Pressing another song while one plays keeps the player's title, time, cover and waveform until the
// pressed song sounds, then they change together.
test('a pressed song whose peaks load before it sounds leaves the playing song its waveform until then', async () => {
  const canvas = { hidden: false };
  const { context } = loadRuntime();
  const old = { src: 'old', path: 'old.flac' };
  const next = { src: 'new', path: 'new.flac' };
  const oldPeaks = { left: [0.2], right: [0.2] };
  const newPeaks = { left: [0.9], right: [0.9] };
  const snapshot = { src: 'old', currentTime: 100, duration: 200, mode: 'playing' };
  const drawn = [];
  context.getPlayerElements = () => ({ waveformCanvas: canvas });
  context.getPlayerPlaybackSnapshot = () => ({ ...snapshot });
  context.setPlayerSeekbarPresentation = () => {};
  context.drawWaveformOnCanvas = (_canvas, data, progress) => drawn.push({ data, progress });
  context.state.player.appearance.seekbarMode = 'waveform';
  context.state.player.current = old;
  context.state.player.waveform.compactPeaks = { path: old.path, data: oldPeaks };
  await context.updateWaveformAppearance();

  context.state.player.current = next;
  context.state.player.waveform.compactPeaks = { path: next.path, data: newPeaks };
  Object.assign(snapshot, { src: 'new', currentTime: 0, duration: 180, mode: 'starting' });
  await context.updateWaveformAppearance();
  assert.deepEqual(drawn.slice(1), [{ data: oldPeaks, progress: 0.5 }],
    'the playing song\'s, where it was');

  snapshot.mode = 'playing';
  await context.updateWaveformAppearance();
  assert.deepEqual(drawn.at(-1), { data: newPeaks, progress: 0 }, 'the pressed song\'s once it sounds');
});

function loadRuntime(overrides = {}) {
  const context = {
    syncPlayingSavedList: () => {},
    state: {
      player: {
        current: null,
        playbackQueue: null,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        waveform: {
          renderToken: 0,
          compactPeaks: null,
        },
        appearance: {
          seekbarMode: 'waveform',
          waveformFillColor: '#ffffff',
          waveformEdgeColor: '#000000',
        },
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
    window: {
      devicePixelRatio: 1,
      addEventListener() {},
    },
    document: {
      getElementById() { return null; },
      querySelector() { return null; },
      querySelectorAll() {
        return [];
      },
      addEventListener() {},
    },
    getStreamingPlaybackSnapshot: () => ({
      currentTime: 0,
      duration: 0,
      paused: true,
      ended: false,
      src: '',
      readyState: 0,
    }),
    clearWaveformCanvas() {},
    persistPlayerState() {},
    refreshTrackModalPlaybackState() {},
    refreshNonAlbumModalPlaybackState() {},
    updateLoopInputsFromState() {},
    updateWaveformAppearance() {},
    loopEditSessionExpiryController: {
      stop() {},
    },
    showToast() {},
    showBrowserPrompt: () => '',
    buildUtilityLoopGroupKey: () => '',
    renderUtilityModalContent() {},
    formatLoopTime(value) {
      return String(value);
    },
    getTimelineSecondsFromClientX: () => 0,
    getTrackIdentity: (track) => String(track?.path || ''),
    resolveAlbumForPlayerTrack: () => null,
    openTrackModal() {},
    parseLoopTime: () => 0,
    setAlbumPlaybackQueue() {},
    getPlayerElements: () => ({}),
    console,
  };
  Object.assign(context, overrides);
  vm.createContext(context);
  vm.runInContext(waveformSource, context, { filename: waveformPath });
  vm.runInContext(loopSource, context, { filename: loopPath });
  vm.runInContext(compactHelpersSource, context, { filename: compactHelpersPath });
  return { context };
}

function deferred() {
  let resolve;
  const promise = new Promise((resolvePromise) => {
    resolve = resolvePromise;
  });
  return { promise, resolve };
}

function peakPayload(seed) {
  return {
    sampleCount: 720,
    left: Array.from({ length: 720 }, () => seed),
    right: Array.from({ length: 720 }, () => seed / 2),
  };
}

function loadWaveformSelectionRuntime(fetchImpl) {
  const loaded = loadRuntime({
    AbortController,
    Map,
    setTimeout,
    URLSearchParams,
    fetch: fetchImpl,
  });
  loaded.context.state.player.streaming = { generation: 7 };
  vm.runInContext(peaksSource, loaded.context, { filename: peaksPath });
  return loaded;
}

async function run() {
  {
    const { context } = loadRuntime();
    assert.equal(context.formatLoopTime(0.9996, true), '0:01.000');
    assert.equal(context.formatLoopTime(59.9996, true), '1:00.000');
    assert.equal(
      context.formatLoopTime(59.9996, false),
      '0:59',
      'whole-second display keeps its existing floor behavior',
    );
  }

  {
    const requests = [];
    const cachedHit = deferred();
    const { context } = loadWaveformSelectionRuntime((url, options) => {
      requests.push({ url: String(url), options });
      return cachedHit.promise;
    });
    let waveformRenders = 0;
    context.updateWaveformAppearance = async () => { waveformRenders += 1; };
    const track = { path: 'C:/Music/cached.flac', title: 'Cached' };

    context.setCurrentPlayerTrack(track);

    assert.equal(requests.length, 1, 'track selection asks for the playing song waveform at once');
    assert.match(requests[0].url, /(?:\?|&)priority=current(?:&|$)/);
    assert.match(requests[0].url, /(?:\?|&)progressive=1(?:&|$)/);
    assert.doesNotMatch(requests[0].url, /cachedOnly/);
    const readiness = context.handleStreamingPlaybackWaveformReady({
      generation: 7,
      currentPath: track.path,
      continuityPath: '',
    });
    assert.equal(
      requests.length,
      1,
      'audio readiness joins the request already in flight instead of asking again',
    );
    cachedHit.resolve({ ok: true, status: 200, json: async () => peakPayload(0.75) });
    await readiness;
    await new Promise((resolve) => setImmediate(resolve));
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(context.state.player.waveform.compactPeaks.path, track.path);
    assert.equal(context.state.player.waveform.compactPeaks.generation, 7);
    assert.equal(context.state.player.waveform.compactPeaks.data.left[0], 0.75);
    assert.equal(waveformRenders, 2, 'the cache hit rerenders after the selection-time empty canvas pass');
  }

  {
    const requests = [];
    const { context } = loadWaveformSelectionRuntime(async (url) => {
      requests.push(String(url));
      return { ok: true, status: 200, json: async () => peakPayload(0.5) };
    });
    const track = { path: 'C:/Music/uncached.flac', title: 'Uncached' };

    context.setCurrentPlayerTrack(track);
    assert.equal(requests.length, 1, 'an uncached song starts building as it starts playing');
    assert.match(requests[0], /(?:\?|&)priority=current(?:&|$)/, 'the playing song builds first');

    await context.handleStreamingPlaybackWaveformReady({
      generation: 7,
      currentPath: track.path,
      continuityPath: '',
    });

    assert.equal(requests.length, 1, 'audio readiness never asks for the playing song twice');
    assert.equal(context.state.player.waveform.compactPeaks.data.left[0], 0.5);
  }

  {
    const requests = [];
    const staleHit = deferred();
    const { context } = loadWaveformSelectionRuntime((url) => {
      requests.push(String(url));
      return staleHit.promise;
    });

    context.setCurrentPlayerTrack({ path: 'C:/Music/old.flac', title: 'Old' });
    context.state.player.streaming.generation = 8;
    context.state.player.current = { path: 'C:/Music/current.flac', title: 'Current' };
    staleHit.resolve({ ok: true, status: 200, json: async () => peakPayload(0.25) });
    await new Promise((resolve) => setImmediate(resolve));
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(requests.length, 1);
    assert.equal(context.state.player.waveform.compactPeaks, null,
      'a stale response never publishes into a newer path or generation');
  }

  {
    const requests = [];
    const { context } = loadWaveformSelectionRuntime(async (url) => {
      requests.push(String(url));
      return { ok: true, status: 200, json: async () => peakPayload(0.5) };
    });
    let waveformRenders = 0;
    context.updateWaveformAppearance = async () => { waveformRenders += 1; };
    const track = { path: 'C:/Music/seeked.flac', title: 'Seeked' };
    context.state.player.current = track;
    const shown = { left: [0.5], right: [0.25], sampleCount: 1 };
    context.state.player.waveform.compactPeaks = { path: track.path, generation: 7, data: shown };
    context.state.player.streaming.generation = 8;

    await context.handleStreamingPlaybackWaveformReady({
      generation: 8,
      currentPath: track.path,
      continuityPath: '',
    });

    assert.deepEqual(requests, [], 'a seek within the same song must not ask for its peaks again');
    assert.equal(context.state.player.waveform.compactPeaks.generation, 8);
    assert.equal(context.state.player.waveform.compactPeaks.data, shown,
      'the waveform drawn before the seek stays on screen');
    assert.equal(waveformRenders, 1);

    context.state.player.waveform.compactPeaks = {
      path: track.path, generation: 8, data: shown, partial: true,
    };
    context.state.player.streaming.generation = 9;
    await context.handleStreamingPlaybackWaveformReady({
      generation: 9,
      currentPath: track.path,
      continuityPath: '',
    });
    assert.equal(requests.length, 1, 'a waveform still streaming in is asked for again in full');
    assert.equal(context.state.player.waveform.compactPeaks.partial, undefined);
  }

  {
    const streamingSnapshot = {
      currentTime: 8.5,
      duration: 42,
      paused: false,
      ended: false,
      src: '/track?path=streaming.flac',
      readyState: 4,
    };
    const { context } = loadRuntime({
      getStreamingPlaybackSnapshot: () => streamingSnapshot,
    });

    assert.deepEqual(
      JSON.parse(JSON.stringify(context.getPlayerPlaybackSnapshot())),
      streamingSnapshot,
      'the player facade must delegate its playback snapshot to the streaming engine',
    );
    streamingSnapshot.currentTime = 41.25;
    streamingSnapshot.duration = 42.5;
    assert.equal(context.getPlayerPlaybackSnapshot().currentTime, 41.25);
    assert.equal(
      context.getPlayerPlaybackSnapshot().duration,
      42.5,
      'the facade must render the engine duration after authoritative EOS corrects provisional metadata',
    );
  }

  {
    assert.doesNotMatch(waveformSource, /function getPlayerAudioContext\s*\(/);
    assert.doesNotMatch(waveformSource, /decodeAudioData\s*\(/);
    assert.doesNotMatch(waveformSource, /\.arrayBuffer\s*\(/);
    assert.doesNotMatch(
      waveformSource,
      /fetch\s*\(\s*src\s*\)/,
      'waveform rendering must not fetch and decode the complete /track response',
    );
    assert.match(waveformSource, /loadWaveformPeaks\s*\(/);
  }

  {
    const operations = [];
    const drawingContext = {
      arc(...args) { operations.push(['arc', ...args]); },
      beginPath() { operations.push(['beginPath']); },
      clearRect() {},
      clip() {},
      closePath() {},
      fill() {},
      lineTo(...args) { operations.push(['lineTo', ...args]); },
      moveTo(...args) { operations.push(['moveTo', ...args]); },
      rect() {},
      restore() {},
      save() {},
      scale() {},
      setTransform() {},
      stroke() {},
    };
    const canvas = {
      clientHeight: 40,
      clientWidth: 100,
      getContext: () => drawingContext,
      height: 0,
      width: 0,
    };
    const { context } = loadRuntime();

    context.drawWaveformOnCanvas(canvas, {
      left: [0.1, 0.2, 0.3, 0.2],
      right: [0.2, 0.3, 0.2, 0.1],
    }, 0.75);

    const playheadStart = operations.findIndex((operation) => (
      operation[0] === 'moveTo' && operation[1] === 75 && operation[2] === 0
    ));
    assert.ok(playheadStart >= 0, 'the waveform canvas draws the playhead at 75% progress');
    assert.deepEqual(operations[playheadStart + 1], ['lineTo', 75, 40]);
    assert.ok(operations.some((operation) => (
      operation[0] === 'arc' && operation[1] === 75 && operation[2] === 20
    )), 'the waveform canvas draws the visible playhead cursor knob');
  }

  {
    const operations = [];
    const drawingContext = {
      arc(...args) { operations.push(['arc', ...args]); },
      beginPath() { operations.push(['beginPath']); },
      clearRect() {},
      clip() {},
      closePath() {},
      fill() {},
      lineTo(...args) { operations.push(['lineTo', ...args]); },
      moveTo(...args) { operations.push(['moveTo', ...args]); },
      rect() {},
      restore() {},
      save() {},
      scale() {},
      setTransform() {},
      stroke() {},
    };
    const canvas = {
      clientHeight: 40,
      clientWidth: 100,
      getContext: () => drawingContext,
      height: 0,
      width: 0,
    };
    const { context } = loadRuntime();

    context.drawWaveformOnCanvas(canvas, {
      left: [0.1, 0.2, 0.3, 0.2],
      right: [0.2, 0.3, 0.2, 0.1],
    }, 0.75);

    const playheadStart = operations.findIndex((operation) => (
      operation[0] === 'moveTo' && operation[1] === 75 && operation[2] === 0
    ));
    assert.ok(playheadStart >= 0, 'the waveform canvas draws the playhead at 75% progress');
    assert.deepEqual(operations[playheadStart + 1], ['lineTo', 75, 40]);
    assert.ok(operations.some((operation) => (
      operation[0] === 'arc' && operation[1] === 75 && operation[2] === 20
    )), 'the waveform canvas draws the visible playhead cursor knob');
  }

  {
    const { context } = loadRuntime();
    const opened = [];
    const createButton = () => {
      let clickHandler = null;
      return {
        addEventListener(type, handler) {
          if (type === 'click') clickHandler = handler;
        },
        click(target = { closest: () => null }) {
          clickHandler?.({ target });
        },
      };
    };
    const albumLink = createButton();
    const coverButton = createButton();
    const trackMeta = createButton();
    const title = { closest: (selector) => (selector === '.player-track-meta' ? trackMeta : null) };
    const current = {
      src: '/track?path=current.flac',
      path: 'C:/Music/current.flac',
      title: 'Current',
    };
    context.state.player.current = current;
    context.getPlayerElements = () => ({ albumLink, coverButton, title });
    context.openPlayerTrackAlbum = (track, options) => { opened.push([track, options]); };
    context.setCurrentPlayerTrack = () => {};
    context.updatePlayerUi = () => {};
    context.restorePlayerState = () => {};

    context.attachPlayerEvents();
    albumLink.click();
    coverButton.click();
    context.usesMobilePageLayout = () => false;
    trackMeta.click();
    context.usesMobilePageLayout = () => true;
    trackMeta.click();

    assert.equal(opened.length, 3, 'a desktop title click opens nothing; a phone tap on the title does');
    assert.strictEqual(opened[0][0], current);
    assert.equal(opened[0][1], undefined, 'the album title keeps the normal gallery-enabled modal default');
    assert.deepEqual(
      JSON.parse(JSON.stringify(opened[1][1])),
      { coverLightboxGallery: false, foreground: true },
      'the player cover opens a single-cover lightbox modal',
    );
    assert.deepEqual(opened[2], [current, undefined], 'a phone tap on the artist or title opens the playing album');

    const looseTrack = {
      path: 'C:/Music/Начало Века/2009 - Тебя ждала (single)/loose.mp3',
      title: 'Тебя ждала',
      looseTracksOrigin: { libraryWide: true },
    };
    context.state.player.current = looseTrack;
    coverButton.click();
    albumLink.click();
    assert.deepEqual(opened.slice(3).map(([track]) => track), [looseTrack, looseTrack],
      'player art and album link route loose tracks through the shared album opener');
    assert.deepEqual(JSON.parse(JSON.stringify(opened.slice(3).map(([, options]) => options))),
      [{ coverLightboxGallery: false, foreground: true }, null]);
  }
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

test('persistent-player loop editing keeps one stereo canvas with a symmetric overshoot overlay', () => {
  const template = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'templates', 'index.html',
  ), 'utf8');
  const css = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css',
  ), 'utf8');
  assert.equal((template.match(/id="player-waveform-canvas"/g) || []).length, 1);
  assert.doesNotMatch(template, /utility-saved-loop-waveform[^]*data-loop-range-owner="global-player"/);
  assert.match(waveformSource, /drawChannel\(peaksLeft,\s*topMid[^)]*\)[^]*drawChannel\(peaksRight,\s*bottomMid[^)]*\)/);
  assert.match(
    css,
    /\.player-timeline-wrap\s*>\s*\.loop-range-surface\s+\.loop-range-selection\s*\{[^}]*(?:inset-block:\s*-\d+(?:\.\d+)?px|top:\s*(-?\d+(?:\.\d+)?px)[^}]*bottom:\s*\1)/s,
  );
});

test('persistent-player loop controls overlay beside Play without displacing the main area', () => {
  const css = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css',
  ), 'utf8');
  const shellRule = css.match(/(?:^|\n)\.player-shell\s*\{([^}]*)\}/s)?.[1] || '';
  const clusterRule = css.match(/\.loop-play-control-cluster\s*\{([^}]*)\}/s)?.[1] || '';
  const mountRule = css.match(/\.loop-play-control-actions\s*\{([^}]*)\}/s)?.[1] || '';
  const mainRule = css.match(/\.player-main\s*\{([^}]*)\}/s)?.[1] || '';
  const activeRootRule = css.match(
    /\.loop-edit-actions\.is-active\[data-loop-action-engaged="true"\]\s*\{([^}]*)\}/s,
  )?.[1] || '';

  assert.match(shellRule, /grid-template-columns:\s*auto\s+minmax\(0,\s*1fr\)/);
  assert.doesNotMatch(shellRule, /auto\s+auto\s+minmax/);
  assert.doesNotMatch(css, /grid-template-columns:\s*auto\s+auto\s+auto\s+minmax\(0,\s*1fr\)/);
  assert.match(mountRule, /position:\s*absolute/);
  assert.match(clusterRule, /--loop-play-control-size:\s*48px/);
  assert.match(clusterRule, /width:\s*56px/);
  assert.match(mountRule, /left:\s*52px/);
  assert.match(mountRule, /top:\s*5px/);
  assert.match(mountRule, /width:\s*34px/);
  assert.match(mainRule, /grid-column:\s*2/);
  assert.match(mainRule, /width:\s*100%/);
  assert.doesNotMatch(
    mainRule,
    /margin-left|width:\s*calc\(100%\s*-/,
    'the overlaid control pod must not reserve horizontal waveform space',
  );
  assert.doesNotMatch(activeRootRule, /margin-inline-end/);
  assert.match(
    css,
    /\[data-loop-control-style="companion"\]\s+\.loop-edit-action-pod::after\s*\{[^}]*clip-path:\s*path\(/s,
    'the companion draws its contour on a separate layer so action glyphs stay unclipped',
  );
});

test('persistent-player controls and timelines use mode-specific centerlines', () => {
  const css = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css',
  ), 'utf8');
  const playerRule = css.match(/\.global-player\s*\{([^}]*)\}/s)?.[1] || '';
  const waveformRule = css.match(/\.player-waveform-canvas\s*\{([^}]*)\}/s)?.[1] || '';
  const waveformTimelineRule = css.match(
    /\.player-timeline-wrap\.is-waveform\s+\.player-timeline\s*\{([^}]*)\}/s,
  )?.[1] || '';

  assert.match(playerRule, /--player-waveform-centerline:\s*57px/);
  assert.match(playerRule, /--player-regular-centerline:\s*39px/);
  assert.match(playerRule, /--player-controls-size:\s*48px/);
  assert.match(playerRule, /--player-waveform-height:\s*56px/);
  const dimension = name => Number(playerRule.match(new RegExp(`--${name}:\\s*(\\d+)px`))?.[1]);
  assert.equal(dimension('player-waveform-centerline') - dimension('player-waveform-height') / 2, 29);
  assert.doesNotMatch(playerRule, /--player-leading-width:/);
  assert.match(css, /\.player-main\s*\{[^}]*grid-column:\s*1\s*\/\s*-1[^}]*grid-template-columns:\s*subgrid/s);
  assert.match(
    css,
    /\.global-player\[data-player-seekbar-presentation="waveform"\]\s+\.player-controls\s*\{[^}]*margin-top:\s*calc\(var\(--player-waveform-centerline\)\s*-\s*\(var\(--player-controls-size\)\s*\/\s*2\)\)/s,
  );
  assert.match(
    css,
    /\.global-player\[data-player-seekbar-presentation="regular"\]\s+\.player-controls\s*\{[^}]*margin-top:\s*calc\(var\(--player-regular-centerline\)\s*-\s*\(var\(--player-controls-size\)\s*\/\s*2\)\)/s,
  );
  assert.match(
    css,
    /\.global-player\[data-player-seekbar-presentation="waveform"\]\s+\.player-timeline-wrap\s*\{[^}]*top:\s*calc\(var\(--player-waveform-centerline\)\s*-\s*var\(--player-waveform-height\)\s*\/\s*2\)[^}]*height:\s*var\(--player-waveform-height\)/s,
  );
  assert.match(
    css,
    /\.global-player\[data-player-seekbar-presentation="regular"\]\s+\.player-timeline-wrap\s*\{[^}]*top:\s*27px[^}]*height:\s*48px/s,
  );
  assert.match(waveformRule, /bottom:\s*0/);
  assert.match(waveformRule, /height:\s*56px/);
  assert.match(waveformTimelineRule, /position:\s*absolute/);
  assert.match(waveformTimelineRule, /opacity:\s*0\.42/);
  assert.match(waveformTimelineRule, /appearance:\s*none/);
  assert.match(
    css,
    /\.player-timeline-wrap\.is-waveform\s+\.player-timeline::-webkit-slider-runnable-track\s*\{[^}]*background:\s*transparent/s,
  );
  assert.match(
    css,
    /\.player-timeline-wrap\.is-waveform\s+\.player-timeline::-webkit-slider-thumb\s*\{[^}]*appearance:\s*none[^}]*width:\s*0[^}]*height:\s*0/s,
  );
});

test('persistent-player metadata and timestamps use approved mode offsets', () => {
  const css = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css',
  ), 'utf8');

  assert.match(css, /\.global-player\[data-player-seekbar-presentation="waveform"\]\s+\.player-meta\s*\{[^}]*top:\s*7px[^}]*left:\s*0/s);
  assert.match(css, /\.global-player\[data-player-seekbar-presentation="waveform"\]\s+\.player-time\s*\{[^}]*top:\s*8px/s);
  assert.match(css, /\.global-player\[data-player-seekbar-presentation="regular"\]\s+\.player-meta\s*\{[^}]*top:\s*18px[^}]*left:\s*0/s);
  assert.match(css, /\.global-player\[data-player-seekbar-presentation="regular"\]\s+\.player-time\s*\{[^}]*top:\s*19px/s);
});

test('persistent player restores the compact unclipped player and stereo waveform geometry', () => {
  const css = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css',
  ), 'utf8');
  const baseLayoutCss = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'base-layout.css',
  ), 'utf8');
  const playerHeight = Number(baseLayoutCss.match(/--player-height:\s*(\d+)px/)?.[1] || 0);
  const waveformRule = css.match(/\.player-waveform-canvas\s*\{([^}]*)\}/s)?.[1] || '';
  const rangeSurfaceRule = css.match(
    /\.player-timeline-wrap\s*>\s*\.loop-range-surface\s*\{([^}]*)\}/s,
  )?.[1] || '';
  const waveformHeight = Number(waveformRule.match(/height:\s*(\d+)px/)?.[1] || 0);

  assert.equal(playerHeight, 76, 'regular mode retains the eight-pixel bottom clearance for joined loop controls');
  assert.match(css, /:root\.has-waveform-player\s*\{[^}]*--player-height:\s*100px/s);
  assert.match(css, /:root\.has-compact-player\s*\{[^}]*--player-height:\s*0px/s);
  assert.equal(waveformHeight, 56, 'the stereo canvas is slightly smaller than the foobar reference');
  assert.match(rangeSurfaceRule, /height:\s*56px/);
});

test('persistent-player handles live inside the full stereo range surface', () => {
  const template = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'templates', 'index.html',
  ), 'utf8');
  assert.match(
    template,
    /<div class="loop-range-surface" data-loop-range-surface hidden>[^]*id="player-loop-start-handle"[^]*id="player-loop-end-handle"[^]*<\/div>/s,
  );
  assert.doesNotMatch(
    template,
    /id="player-loop-region"[^>]*><\/div>\s*<\/div>\s*<button[^>]*id="player-loop-start-handle"/s,
    'the range surface must not close before either stereo-spanning handle',
  );
});

test('waveform progress redraws both stereo channels inside one clipped trail', () => {
  const operations = [];
  const drawingContext = {
    arc(...args) { operations.push(['arc', ...args]); },
    beginPath() {},
    clearRect() {},
    clip() { operations.push(['clip']); },
    closePath() {},
    fill() { operations.push(['fill']); },
    lineTo() {},
    moveTo() {},
    rect(...args) { operations.push(['rect', ...args]); },
    restore() { operations.push(['restore']); },
    save() { operations.push(['save']); },
    scale() {},
    setTransform() {},
    stroke() {},
  };
  const canvas = {
    clientHeight: 40,
    clientWidth: 100,
    getContext: () => drawingContext,
    height: 0,
    width: 0,
  };
  const { context } = loadRuntime();

  context.drawWaveformOnCanvas(canvas, {
    left: [0.1, 0.2, 0.3, 0.2],
    right: [0.2, 0.3, 0.2, 0.1],
  }, 0.75);

  assert.deepEqual(operations.filter(([name]) => name === 'rect'), [['rect', 0, 0, 75, 40]]);
  assert.equal(operations.filter(([name]) => name === 'clip').length, 1);
  const playheadArcIndex = operations.findIndex(([name]) => name === 'arc');
  assert.ok(playheadArcIndex > 0);
  assert.equal(
    operations.slice(0, playheadArcIndex).filter(([name]) => name === 'fill').length,
    4,
    'base and played treatments must each render both L and R channels',
  );
  assert.equal(operations.filter(([name]) => name === 'save').length, 1);
  assert.equal(operations.filter(([name]) => name === 'restore').length, 1);
});
