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
  'player-state-persistence-helpers.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');

function loadHelper(overrides = {}) {
  const context = {
    PLAYER_STATE_STORAGE_KEY: 'albumhaven.playerState.v1',
    state: {
      player: {
        current: null,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
        restoredFromStorage: false,
        playbackQueue: ['queued'],
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      src: '',
      paused: true,
      ended: false,
      currentTime: 0,
      duration: 0,
    }),
    getLocalStorageItem: () => '',
    setLocalStorageItem: () => true,
    removeLocalStorageItem: () => true,
    setCurrentPlayerTrack: () => {},
    stopStreamingPlayback: () => Promise.resolve(),
    startStreamingTrack: () => Promise.resolve({ generation: 1, streamId: 1 }),
    canRestoreActivePlayback: () => true,
    // These restores are the same tab's next page: its own state, handed on moments ago.
    canThisTabResumePlayback: () => true,
    getSessionStorageItem: (key) => (key === 'albumhaven.playerTabState.v1'
      ? context.getLocalStorageItem(context.PLAYER_STATE_STORAGE_KEY) : ''),
    removeSessionStorageItem: () => true,
    getAlbumIdentity: (album) => String(album?.key || ''),
    resolveAlbumForPlayerTrack: () => null,
    setAlbumPlaybackQueue: () => {},
    updatePlayerUi: () => {},
    console,
  };
  Object.assign(context, overrides);
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

{
  const context = loadHelper({
    state: {
      player: {
        current: {
          src: '/track?path=song.flac',
          path: 'C:/Music/song.flac',
          title: 'Song',
          artist: 'Artist',
          album: 'Album',
          coverRef: 'C:/Music/cover.jpg',
        },
        lastKnownWasPlaying: true,
        lastPersistedSnapshot: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      src: '/track?path=song.flac',
      paused: false,
      ended: false,
      currentTime: 12.345,
      duration: 240.111,
    }),
  });

  assert.deepEqual(JSON.parse(JSON.stringify(context.buildPersistedPlayerState())), {
    track: {
      src: '/track?path=song.flac',
      path: 'C:/Music/song.flac',
      title: 'Song',
      artist: 'Artist',
      album: 'Album',
      coverRef: 'C:/Music/cover.jpg',
      durationSeconds: 240.111,
    },
    playbackQueue: null,
    currentTime: 12.35,
    paused: false,
    loop: { active: false, start: 0, end: 0 },
  });
}

{
  const currentTrack = {
    src: '/track?path=streamed.flac',
    path: 'C:/Music/streamed.flac',
    title: 'Streamed Song',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const context = loadHelper({
    state: {
      player: {
        current: currentTrack,
        playbackQueue: null,
        loopActive: true,
        loopStart: 4.25,
        loopEnd: 18.5,
        speed: 1.75,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      src: currentTrack.src,
      currentTime: 12.625,
      duration: 240,
      paused: false,
      ended: false,
      generation: 19,
      socket: { readyState: 1 },
      pcm: new Float32Array([0.25]),
      credits: { current: 48_000 },
    }),
  });

  const persisted = JSON.parse(JSON.stringify(context.buildPersistedPlayerState()));
  assert.deepEqual(Object.keys(persisted).sort(), [
    'currentTime',
    'loop',
    'paused',
    'playbackQueue',
    'track',
  ]);
  assert.equal(persisted.currentTime, 12.63, 'persistence uses the rendered streaming offset');
  assert.equal(persisted.paused, false, 'persistence keeps the streaming pause intent');
  assert.deepEqual(
    persisted.loop,
    { active: false, start: 4.25, end: 18.5 },
    'reload persistence keeps loop boundaries without preserving transient edit mode',
  );
  assert.equal('generation' in persisted, false);
  assert.equal('socket' in persisted, false);
  assert.equal('pcm' in persisted, false);
  assert.equal('credits' in persisted, false);
  assert.equal('speed' in persisted, false, 'the obsolete bottom-player speed is not serialized');
}

test('album artist, year and album snapshot survive streaming persistence and restore', async () => {
  const playingTrackPath = 'C:/Music/Various Artists/Featured Signal Collection/01 Signal.flac';
  const albumSnapshot = {
    key: 'featured-signal-collection',
    name: 'Featured Signal Collection',
    album_artist: 'Various Artists',
    tracks: [{
      path: playingTrackPath,
      title: 'Signal',
      artist: 'Solo Voice',
      album: 'Featured Signal Collection',
    }],
  };
  const persistedTrack = {
    src: '/track?path=signal.flac',
    path: playingTrackPath,
    title: 'Signal',
    artist: 'Solo Voice',
    albumArtist: 'Various Artists',
    album: 'Featured Signal Collection',
    year: '2011',
    coverRef: 'C:/Music/Various Artists/Featured Signal Collection/cover.jpg',
    durationSeconds: 30,
  };
  const buildContext = loadHelper({
    state: {
      player: {
        current: persistedTrack,
        playbackQueue: {
          tracks: [persistedTrack],
          currentIndex: 0,
          albumRef: albumSnapshot.key,
          albumSnapshot,
        },
        lastKnownWasPlaying: true,
        lastPersistedSnapshot: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      src: persistedTrack.src,
      paused: false,
      ended: false,
      currentTime: 7,
      duration: 30,
    }),
  });

  const persistedState = JSON.parse(JSON.stringify(buildContext.buildPersistedPlayerState()));
  assert.equal(persistedState.track.albumArtist, 'Various Artists');
  assert.equal(persistedState.track.durationSeconds, 30);
  assert.equal(persistedState.playbackQueue.tracks[0].albumArtist, 'Various Artists');
  assert.equal(persistedState.playbackQueue.tracks[0].durationSeconds, 30);
  assert.equal(persistedState.track.year, '2011');
  assert.equal(persistedState.playbackQueue.tracks[0].year, '2011');
  assert.equal(persistedState.playbackQueue.albumRef, albumSnapshot.key);
  assert.deepEqual(persistedState.playbackQueue.albumSnapshot, albumSnapshot);

  const restoredTracks = [];
  const restoreContext = loadHelper({
    state: {
      player: {
        current: null,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
        restoredFromStorage: false,
        playbackQueue: null,
      },
    },
    getLocalStorageItem: () => JSON.stringify(persistedState),
    setCurrentPlayerTrack: (track) => restoredTracks.push(track),
    setLocalStorageItem: () => true,
  });

  restoreContext.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(restoredTracks[0].albumArtist, 'Various Artists');
  assert.equal(restoredTracks[0].durationSeconds, 30);
  assert.equal(restoredTracks[0].year, '2011');
  assert.equal(restoreContext.state.player.playbackQueue.tracks[0].year, '2011');
  assert.equal(restoreContext.state.player.playbackQueue.albumRef, albumSnapshot.key);
  assert.deepEqual(
    JSON.parse(JSON.stringify(restoreContext.state.player.playbackQueue.albumSnapshot)),
    albumSnapshot,
  );
});

{
  const calls = [];
  const context = loadHelper({
    state: {
      player: {
        current: {
          src: '/track?path=song.flac',
          path: 'C:/Music/song.flac',
          title: 'Song',
          artist: 'Artist',
          album: 'Album',
          coverRef: '',
        },
        lastKnownWasPlaying: true,
        lastPersistedSnapshot: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      src: '/track?path=song.flac',
      paused: true,
      ended: false,
      currentTime: 3.219,
      duration: 10,
    }),
    setLocalStorageItem: (key, value) => {
      calls.push([key, value]);
      return true;
    },
  });

  context.persistPlayerState(true, { preservePlayingState: true });

  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], 'albumhaven.playerState.v1');
  assert.deepEqual(JSON.parse(calls[0][1]), {
    track: {
      src: '/track?path=song.flac',
      path: 'C:/Music/song.flac',
      title: 'Song',
      artist: 'Artist',
      album: 'Album',
      coverRef: '',
      durationSeconds: 10,
    },
    playbackQueue: null,
    currentTime: 3.22,
    paused: false,
    loop: { active: false, start: 0, end: 0 },
  });
}

test('cancelled beforeunload is inert and pagehide preserves its first rendered snapshot', () => {
  const storedSnapshots = [];
  const flushedSnapshots = [];
  let releaseCalls = 0;
  let snapshotReads = 0;
  let renderedCurrentTime = 3.219;
  const currentTrack = {
    src: '/track?path=song.flac',
    path: 'C:/Music/song.flac',
    title: 'Song',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const context = loadHelper({
    state: {
      player: {
        current: currentTrack,
        lastKnownWasPlaying: true,
        lastPersistedSnapshot: '',
      },
    },
    getPlayerPlaybackSnapshot: () => {
      snapshotReads += 1;
      return {
        src: currentTrack.src,
        paused: true,
        ended: false,
        currentTime: renderedCurrentTime,
        duration: 10,
      };
    },
    setLocalStorageItem: (_key, value) => {
      storedSnapshots.push(JSON.parse(value));
      return true;
    },
    flushListenSessionOnUnload: (reason, snapshot) => {
      flushedSnapshots.push({ reason, snapshot: { ...snapshot } });
    },
  });
  context.releasePlaybackOwnership = () => {
    releaseCalls += 1;
    context.state.player.lastKnownWasPlaying = false;
    context.persistPlayerState();
  };

  assert.equal(context.persistPlayerStateForUnload('beforeunload'), false);
  assert.equal(snapshotReads, 0);
  assert.deepEqual(flushedSnapshots, []);
  assert.deepEqual(storedSnapshots, []);

  assert.equal(context.persistPlayerStateForUnload('pagehide'), true);
  renderedCurrentTime = 0;
  assert.equal(context.persistPlayerStateForUnload('pagehide'), false);

  assert.equal(releaseCalls, 0, 'unload leaves claim expiry to bound recovery after final beacon effects');
  assert.equal(snapshotReads, 1);
  assert.deepEqual(flushedSnapshots.map(({ reason }) => reason), ['pagehide']);
  assert.deepEqual(flushedSnapshots.map(({ snapshot }) => snapshot.currentTime), [3.219]);
  assert.deepEqual(storedSnapshots.map((snapshot) => snapshot.paused), [false]);
  assert.equal(storedSnapshots.at(-1).currentTime, 3.22);
  assert.equal(storedSnapshots.at(-1).paused, false);
  assert.equal(context.resetPlayerUnloadPersistence().currentTime, 3.219);
});

test('delayed pageshow cannot autoplay with an expired restore claim', async () => {
  const starts = [];
  const timers = new Map();
  let nextTimer = 0;
  let now = Date.now();
  let initialPageshow;
  const restoredTrack = { src: '/track?path=expired-restore.flac', path: 'C:/Music/expired-restore.flac',
    title: 'Restored', durationSeconds: 120 };
  const context = loadHelper({
    AbortController,
    Date: class extends Date { static now() { return now; } },
    performance: { now: () => now },
    setTimeout: callback => { const id = ++nextTimer; timers.set(id, callback); return id; },
    clearTimeout: id => timers.delete(id),
    setInterval: () => 0,
    clearInterval: () => {},
    getLocalStorageItem: () => JSON.stringify({ track: restoredTrack, currentTime: 18, paused: false }),
    startStreamingTrack: async (track, options) => { starts.push({ track, options }); },
    setCurrentPlayerTrack: track => { context.state.player.current = track; },
    fetch: async url => ({ ok: true, json: async () => url === '/playback/refs'
      ? { protocol: 1, expiresAt: new Date(now + 86_400_000).toISOString(), tracks: [{ playbackRef: 'restore-ref' }] }
      : { protocol: 1, claimToken: 'restore-claim', expiresAt: new Date(now + 30_000).toISOString(), leaseMs: 30_000 } }),
    window: { crypto: { randomUUID: () => 'restore-client' }, addEventListener(type, listener) {
      if (type === 'pageshow') initialPageshow = listener;
    } },
  });
  const ownershipPath = path.join(path.dirname(helperPath), 'playback-ownership-helpers.js');
  vm.runInContext(fs.readFileSync(ownershipPath, 'utf8'), context, { filename: ownershipPath });
  context.canThisTabResumePlayback = () => true;
  context.restorePlayerState();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(typeof initialPageshow, 'function');
  assert.equal(context.isActivePlaybackOwner(), true);
  assert.deepEqual(starts, []);
  const expiry = timers.get(context.getPlaybackOwnershipState().expiryTimer);
  assert.equal(typeof expiry, 'function');
  now += 31_000;
  expiry();
  assert.equal(context.isActivePlaybackOwner(), false);
  initialPageshow();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(starts.some(start => start.options.autoplay), false,
    'an earlier successful acquisition cannot authorize autoplay after its lease expired');
});

test('active restore awaits server ownership before requesting autoplay', async () => {
  let resolveClaim;
  const claim = new Promise((resolve) => { resolveClaim = resolve; });
  const starts = [];
  let initialPageshow = null;
  const restoredTrack = {
    src: '/track?path=restored.flac',
    path: 'C:/Music/restored.flac',
    title: 'Restored',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const context = loadHelper({
    state: {
      player: {
        current: null,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
        restoredFromStorage: false,
        playbackQueue: null,
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack,
      playbackQueue: null,
      currentTime: 18,
      paused: false,
      loop: { active: false, start: 0, end: 0 },
    }),
    canRestoreActivePlayback: () => claim,
    startStreamingTrack: async (track, options) => { starts.push({ track, options }); },
    setCurrentPlayerTrack: (track) => { context.state.player.current = track; },
    resolveAlbumForPlayerTrack: () => null,
    window: {
      addEventListener(type, listener) {
        if (type === 'pageshow') initialPageshow = listener;
      },
    },
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(typeof initialPageshow, 'function');
  initialPageshow();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(starts, [], 'restore cannot treat a pending Promise as authorization');

  resolveClaim(true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(starts.length, 1);
  assert.equal(starts[0].options.autoplay, true);
});

test('unload preserves the rendered playhead before playback ownership teardown', () => {
  const storedSnapshots = [];
  const playback = {
    src: '/track?path=song.flac',
    paused: false,
    ended: false,
    currentTime: 37.25,
    duration: 120,
  };
  const currentTrack = {
    src: playback.src,
    path: 'C:/Music/song.flac',
    title: 'Song',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const context = loadHelper({
    state: {
      player: {
        current: currentTrack,
        lastKnownWasPlaying: true,
        lastPersistedSnapshot: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({ ...playback }),
    setLocalStorageItem: (_key, value) => {
      storedSnapshots.push(JSON.parse(value));
      return true;
    },
    flushListenSessionOnUnload: () => {},
  });
  context.releasePlaybackOwnership = () => {
    playback.paused = true;
    playback.currentTime = 0;
  };

  context.persistPlayerStateForUnload('pagehide');
  context.persistPlayerState(true, { preservePlayingState: true });

  assert.equal(storedSnapshots.length, 1);
  assert.equal(storedSnapshots[0].currentTime, 37.25);
  assert.equal(storedSnapshots[0].paused, false);
});

test('BFCache restoration re-enables normal player-state persistence after pagehide', () => {
  const storedSnapshots = [];
  const playback = {
    src: '/track?path=song.flac',
    paused: false,
    ended: false,
    currentTime: 12,
    duration: 120,
  };
  const currentTrack = {
    src: playback.src,
    path: 'C:/Music/song.flac',
    title: 'Song',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const context = loadHelper({
    state: {
      player: {
        current: currentTrack,
        lastKnownWasPlaying: true,
        lastPersistedSnapshot: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({ ...playback }),
    setLocalStorageItem: (_key, value) => {
      storedSnapshots.push(JSON.parse(value));
      return true;
    },
    flushListenSessionOnUnload: () => {},
  });
  context.releasePlaybackOwnership = () => {};

  context.persistPlayerStateForUnload('pagehide');
  playback.currentTime = 48;
  context.persistPlayerState();
  assert.equal(storedSnapshots.length, 1, 'ordinary persistence stays blocked during teardown');

  context.resetPlayerUnloadPersistence();
  context.persistPlayerState();

  assert.equal(storedSnapshots.length, 2);
  assert.equal(storedSnapshots.at(-1).currentTime, 48);
});

{
  const context = loadHelper({
    state: {
      player: {
        current: {
          src: '/track?path=song2.flac',
          path: 'C:/Music/song2.flac',
          title: 'Song 2',
          artist: 'Artist',
          album: 'Album',
          coverRef: '',
        },
        playbackQueue: {
          tracks: [
            {
              src: '/track?path=song1.flac',
              path: 'C:/Music/song1.flac',
              title: 'Song 1',
              artist: 'Artist',
              album: 'Album',
              coverRef: '',
            },
            {
              src: '/track?path=song2.flac',
              path: 'C:/Music/song2.flac',
              title: 'Song 2',
              artist: 'Artist',
              album: 'Album',
              coverRef: '',
            },
            {
              src: '/track?path=song3.flac',
              path: 'C:/Music/song3.flac',
              title: 'Song 3',
              artist: 'Artist',
              album: 'Album',
              coverRef: '',
            },
          ],
          currentIndex: 1,
        },
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      src: '/track?path=song2.flac',
      paused: true,
      ended: false,
      currentTime: 3,
      duration: 10,
    }),
  });

  assert.deepEqual(JSON.parse(JSON.stringify(context.buildPersistedPlayerState())), {
    track: {
      src: '/track?path=song2.flac',
      path: 'C:/Music/song2.flac',
      title: 'Song 2',
      artist: 'Artist',
      album: 'Album',
      coverRef: '',
      durationSeconds: 10,
    },
    playbackQueue: {
      tracks: [
        {
          src: '/track?path=song1.flac',
          path: 'C:/Music/song1.flac',
          title: 'Song 1',
          artist: 'Artist',
          album: 'Album',
          coverRef: '',
        },
        {
          src: '/track?path=song2.flac',
          path: 'C:/Music/song2.flac',
          title: 'Song 2',
          artist: 'Artist',
          album: 'Album',
          coverRef: '',
        },
        {
          src: '/track?path=song3.flac',
          path: 'C:/Music/song3.flac',
          title: 'Song 3',
          artist: 'Artist',
          album: 'Album',
          coverRef: '',
        },
      ],
      currentIndex: 1,
    },
    currentTime: 3,
    paused: true,
    loop: { active: false, start: 0, end: 0 },
  });
}

test('restore accepts a legacy path-signature album ref before same-name resolution', () => {
  const currentTrackPath = 'C:\\Music\\Various Artists\\Featured Signal Collection\\01 Signal.flac';
  const queueSnapshot = {
    key: 'featured-on-relationship-42',
    album_ref: 'various-artists::featured-signal-collection',
    name: 'Featured Signal Collection',
    album_artist: 'Various Artists',
    tracks: [{ path: currentTrackPath }],
  };
  const legacyAlbumRef = currentTrackPath;
  const sameNameFallback = {
    key: 'wrong-same-name-release',
    album_ref: 'wrong-same-name-release',
    name: queueSnapshot.name,
    album_artist: queueSnapshot.album_artist,
    tracks: [{ path: currentTrackPath }],
  };
  let resolveCalls = 0;
  const context = loadHelper({
    getLocalStorageItem: () => JSON.stringify({
      track: {
        src: `/track?path=${encodeURIComponent(currentTrackPath)}`,
        path: currentTrackPath,
        title: 'Signal',
        artist: 'Solo Voice',
        album: queueSnapshot.name,
        coverRef: '',
      },
      playbackQueue: {
        tracks: [{
          src: `/track?path=${encodeURIComponent(currentTrackPath)}`,
          path: currentTrackPath,
          title: 'Signal',
          artist: 'Solo Voice',
          album: queueSnapshot.name,
          coverRef: '',
        }],
        currentIndex: 0,
        albumRef: legacyAlbumRef,
        albumSnapshot: queueSnapshot,
      },
      currentTime: 0,
      paused: true,
      loop: { active: false, start: 0, end: 0 },
    }),
    getAlbumRequestKey: (album) => String(album?.album_ref || album?.key || ''),
    getAlbumIdentity: (album) => (Array.isArray(album?.tracks)
      ? album.tracks.map((track) => String(track?.path || '')).filter(Boolean).sort().join('|')
      : ''),
    resolveAlbumForPlayerTrack() {
      resolveCalls += 1;
      return sameNameFallback;
    },
  });

  context.restorePlayerState();

  assert.equal(resolveCalls, 0);
  assert.equal(context.state.player.playbackQueue.albumRef, queueSnapshot.album_ref);
  context.state.player.current = context.state.player.playbackQueue.tracks[0];
  const persistedState = JSON.parse(JSON.stringify(context.buildPersistedPlayerState()));
  assert.equal(persistedState.playbackQueue.albumRef, queueSnapshot.album_ref);
  assert.equal(context.state.player.playbackQueue.albumSnapshot.album_ref, queueSnapshot.album_ref);
});

test('restore normalizes a persisted queue before opening the fresh streaming role', async () => {
  const calls = {
    setCurrentPlayerTrack: [],
    resolveAlbumForPlayerTrack: [],
    setAlbumPlaybackQueue: [],
    stopStreamingPlayback: [],
    startStreamingTrack: [],
    updatePlayerUi: 0,
  };
  const restoredAlbum = {
    key: 'album',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: 'C:/Music/song.flac' }, { path: 'C:/Music/next.flac' }],
  };
  const context = loadHelper({
    state: {
      player: {
        current: null,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
        restoredFromStorage: false,
        playbackQueue: ['queued'],
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: {
        src: '/track?path=song.flac',
        path: 'C:/Music/song.flac',
        title: 'Song',
        artist: 'Artist',
        album: 'Album',
        coverRef: '',
      },
      playbackQueue: {
        tracks: [
          {
            src: '/track?path=song.flac',
            path: 'C:/Music/song.flac',
            title: 'Song',
            artist: 'Artist',
            album: 'Album',
            coverRef: '',
          },
          {
            src: '/track?path=next.flac',
            path: 'C:/Music/next.flac',
            title: 'Next Song',
            artist: 'Artist',
            album: 'Album',
            coverRef: '',
          },
          {
            src: '/track?path=other.flac',
            path: 'C:/Music/Other Artist/Other Album/01 Other.flac',
            title: 'Other Song',
            artist: 'Other Artist',
            album: 'Other Album',
            coverRef: '',
          },
        ],
        currentIndex: 0,
      },
      currentTime: 45,
      paused: false,
      loop: { active: false, start: 0, end: 0 },
    }),
    setCurrentPlayerTrack: (track) => { calls.setCurrentPlayerTrack.push(track); },
    stopStreamingPlayback: (reason) => {
      calls.stopStreamingPlayback.push(reason);
      return Promise.resolve();
    },
    startStreamingTrack: (track, options) => {
      calls.startStreamingTrack.push([track, options]);
      return Promise.resolve({ generation: 2, streamId: 21 });
    },
    resolveAlbumForPlayerTrack: (track) => {
      calls.resolveAlbumForPlayerTrack.push(track);
      return restoredAlbum;
    },
    setAlbumPlaybackQueue: (album, trackPath) => {
      calls.setAlbumPlaybackQueue.push([album, trackPath]);
    },
    getAlbumIdentity: (album) => String(album?.key || ''),
    updatePlayerUi: () => { calls.updatePlayerUi += 1; },
    setLocalStorageItem: () => true,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(calls.setCurrentPlayerTrack.length, 1);
  assert.equal(calls.resolveAlbumForPlayerTrack.length, 1);
  assert.equal(calls.setAlbumPlaybackQueue.length, 0);
  assert.equal(calls.setCurrentPlayerTrack[0].albumArtist, 'Artist');
  assert.deepEqual(calls.stopStreamingPlayback, []);
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.startStreamingTrack[0])),
    [
      JSON.parse(JSON.stringify(calls.setCurrentPlayerTrack[0])),
      {
        startSeconds: 45,
        autoplay: true,
        restartReason: 'restored after a page load',
        allowSuspendedAutoplayFallback: true,
      },
    ],
  );
  assert.equal(calls.updatePlayerUi, 1);
  assert.equal(context.state.player.restoredFromStorage, true);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.player.playbackQueue)), {
    tracks: [
      {
        src: '/track?path=song.flac',
        path: 'C:/Music/song.flac',
        title: 'Song',
        artist: 'Artist',
        albumArtist: 'Artist',
        album: 'Album',
        coverRef: '',
      },
      {
        src: '/track?path=next.flac',
        path: 'C:/Music/next.flac',
        title: 'Next Song',
        artist: 'Artist',
        albumArtist: 'Artist',
        album: 'Album',
        coverRef: '',
      },
      {
        src: '/track?path=other.flac',
        path: 'C:/Music/Other Artist/Other Album/01 Other.flac',
        title: 'Other Song',
        artist: 'Other Artist',
        album: 'Other Album',
        coverRef: '',
      },
    ],
    currentIndex: 0,
    albumRef: 'album',
    albumSnapshot: restoredAlbum,
  });
  assert.equal(context.state.player.playbackQueue.tracks[2].albumArtist, undefined);
});

test('restore refreshes a stale album snapshot while preserving queue order', async () => {
  const currentTrackPath = 'C:/Music/Various Artists/Featured Signal Collection/02 Current.flac';
  const firstTrackPath = 'C:/Music/Various Artists/Featured Signal Collection/01 First.flac';
  const freshAlbum = {
    key: 'featured-signal-collection',
    name: 'Featured Signal Collection',
    album_artist: 'Various Artists',
    tracks: [{ path: firstTrackPath }, { path: currentTrackPath }],
  };
  const staleAlbum = {
    key: 'stale-album',
    name: 'Stale Album',
    album_artist: 'Wrong Artist',
    tracks: [{ path: 'C:/Music/Wrong Artist/Stale Album/01 Stale.flac' }],
  };
  const calls = {
    resolveAlbumForPlayerTrack: [],
    setAlbumPlaybackQueue: [],
    setCurrentPlayerTrack: [],
  };
  const context = loadHelper({
    state: {
      player: {
        current: null,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
        restoredFromStorage: false,
        playbackQueue: null,
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: {
        src: '/track?path=current.flac',
        path: currentTrackPath,
        title: 'Current',
        artist: 'Solo Voice',
        album: 'Featured Signal Collection',
        coverRef: '',
      },
      playbackQueue: {
        tracks: [
          {
            src: '/track?path=first.flac',
            path: firstTrackPath,
            title: 'First',
            artist: 'Lead Voice',
            album: 'Featured Signal Collection',
            coverRef: '',
          },
          {
            src: '/track?path=current.flac',
            path: currentTrackPath,
            title: 'Current',
            artist: 'Solo Voice',
            album: 'Featured Signal Collection',
            coverRef: '',
          },
        ],
        currentIndex: 1,
        albumRef: freshAlbum.key,
        albumSnapshot: staleAlbum,
      },
      currentTime: 5,
      paused: true,
      loop: { active: false, start: 0, end: 0 },
    }),
    getAlbumIdentity: (album) => String(album?.key || ''),
    resolveAlbumForPlayerTrack: (track) => {
      calls.resolveAlbumForPlayerTrack.push(track);
      return freshAlbum;
    },
    setAlbumPlaybackQueue: (album, trackPath) => {
      calls.setAlbumPlaybackQueue.push([album, trackPath]);
    },
    setCurrentPlayerTrack: (track) => {
      calls.setCurrentPlayerTrack.push(track);
    },
    setLocalStorageItem: () => true,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(calls.resolveAlbumForPlayerTrack.length, 1);
  assert.equal(calls.setAlbumPlaybackQueue.length, 0);
  assert.equal(calls.setCurrentPlayerTrack[0].albumArtist, 'Various Artists');
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.player.playbackQueue.tracks.map((track) => track.path))),
    [firstTrackPath, currentTrackPath],
  );
  assert.equal(context.state.player.playbackQueue.currentIndex, 1);
  assert.equal(context.state.player.playbackQueue.albumRef, freshAlbum.key);
  assert.strictEqual(context.state.player.playbackQueue.albumSnapshot, freshAlbum);
  assert.equal(
    context.state.player.playbackQueue.tracks[1].albumArtist,
    'Various Artists',
  );
});

test('restore clears a missing persisted queue', async () => {
  const context = loadHelper({
    state: {
      player: {
        current: null,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
        restoredFromStorage: false,
        playbackQueue: ['queued'],
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: {
        src: '/track?path=song.flac',
        path: 'C:/Music/song.flac',
        title: 'Song',
        artist: 'Artist',
        album: 'Album',
        coverRef: '',
      },
      playbackQueue: null,
      currentTime: 5,
      paused: true,
      loop: { active: false, start: 0, end: 0 },
    }),
    resolveAlbumForPlayerTrack: () => null,
    setLocalStorageItem: () => true,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(context.state.player.playbackQueue, null);
});
test('restore honors ownership denial by keeping a saved playing track suspended', async () => {
  const calls = {
    startStreamingTrack: [],
    setCurrentPlayerTrack: [],
    updatePlayerUi: 0,
  };
  const context = loadHelper({
    state: {
      player: {
        current: null,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
        restoredFromStorage: false,
        playbackQueue: ['queued'],
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: {
        src: '/track?path=song.flac',
        path: 'C:/Music/song.flac',
        title: 'Song',
        artist: 'Artist',
        album: 'Album',
        coverRef: '',
      },
      playbackQueue: null,
      currentTime: 12,
      paused: false,
      loop: { active: false, start: 0, end: 0 },
    }),
    canRestoreActivePlayback: () => false,
    startStreamingTrack: (track, options) => {
      calls.startStreamingTrack.push([track, options]);
      return Promise.resolve({ generation: 2, streamId: 22 });
    },
    setCurrentPlayerTrack: (track) => { calls.setCurrentPlayerTrack.push(track); },
    updatePlayerUi: () => { calls.updatePlayerUi += 1; },
    setLocalStorageItem: () => true,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.startStreamingTrack[0])),
    [
      JSON.parse(JSON.stringify(calls.setCurrentPlayerTrack[0])),
      { startSeconds: 12, autoplay: false, restartReason: 'restored after a page load' },
    ],
  );
  assert.equal(calls.updatePlayerUi, 1);
});

test('restore exposes the full persisted track before browser audio startup can resume', () => {
  const restoredTrack = {
    src: '/track?path=restored.flac',
    path: 'C:/Music/restored.flac',
    title: 'Restored Song',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
    durationSeconds: 181,
  };
  const calls = {
    setCurrentPlayerTrack: [],
    updatePlayerUi: 0,
  };
  const context = loadHelper({
    state: {
      player: {
        current: null,
        playbackQueue: null,
        restoredFromStorage: false,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack,
      playbackQueue: null,
      currentTime: 33,
      paused: false,
      loop: { active: true, start: 0, end: 30 },
    }),
    startStreamingTrack: () => new Promise(() => {}),
    setCurrentPlayerTrack: (track, options) => {
      calls.setCurrentPlayerTrack.push([track, options]);
      context.state.player.current = track;
    },
    updatePlayerUi: () => { calls.updatePlayerUi += 1; },
  });

  context.restorePlayerState();

  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.setCurrentPlayerTrack)),
    [[restoredTrack, { persist: false }]],
  );
  assert.equal(context.state.player.current.durationSeconds, 181);
  assert.equal(context.state.player.loopActive, false);
  assert.equal(context.state.player.loopStart, 0);
  assert.equal(context.state.player.loopEnd, 30);
  assert.equal(calls.updatePlayerUi, 1);
});

test('paused restore requests waveform peaks after the restored streaming role is current', async () => {
  const waveformCalls = [];
  let updatePlayerUiCalls = 0;
  const restoredTrack = {
    src: '/track?path=restored.flac',
    path: 'C:/Music/restored.flac',
    title: 'Restored Song',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
    durationSeconds: 181,
  };
  const context = loadHelper({
    state: {
      player: {
        current: null,
        playbackQueue: null,
        restoredFromStorage: false,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack,
      playbackQueue: null,
      currentTime: 33,
      paused: true,
      loop: { active: false, start: 0, end: 181 },
    }),
    startStreamingTrack: () => Promise.resolve({ generation: 8, streamId: 81 }),
    setCurrentPlayerTrack: (track) => { context.state.player.current = track; },
    handleStreamingPlaybackWaveformReady: (event) => {
      waveformCalls.push(event);
      return Promise.resolve();
    },
    updatePlayerUi: () => { updatePlayerUiCalls += 1; },
    resolveAlbumForPlayerTrack: () => null,
    setLocalStorageItem: () => true,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(JSON.parse(JSON.stringify(waveformCalls)), [{
    generation: 8,
    currentPath: restoredTrack.path,
    continuityPath: '',
  }]);
  assert.equal(updatePlayerUiCalls, 2);
});

// The engine knows a restored song's place only once its stream opens; until then the restore keeps it, so a
// Play before that starts the song there (hosted FTC-PLAYER-038 started at 0.06 s, not its saved 2.8 s).
test('a paused restore keeps its saved place until its stream opens', async () => {
  const restoredTrack = {
    src: '/track?path=restored.flac', path: 'C:/Music/restored.flac', title: 'Restored Song',
    artist: 'Artist', album: 'Album', coverRef: '', durationSeconds: 181,
  };
  let openStream = null;
  const context = loadHelper({
    state: {
      player: {
        current: null, playbackQueue: null, restoredFromStorage: false, lastKnownWasPlaying: false,
        lastPersistedSnapshot: '', restoredPlace: null,
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack, playbackQueue: null, currentTime: 33, paused: true,
      loop: { active: false, start: 0, end: 181 },
    }),
    startStreamingTrack: () => new Promise((resolve) => { openStream = resolve; }),
    setCurrentPlayerTrack: (track) => { context.state.player.current = track; },
    handleStreamingPlaybackWaveformReady: () => Promise.resolve(),
    updatePlayerUi: () => {},
    resolveAlbumForPlayerTrack: () => null,
    setLocalStorageItem: () => true,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual({ ...context.state.player.restoredPlace }, { path: restoredTrack.path, seconds: 33 });

  openStream({ generation: 8, streamId: 81 });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.state.player.restoredPlace, null);
});

test('blocked active restore reconciles waveform and persists the retained paused role', async () => {
  const waveformCalls = [];
  const persistedStates = [];
  let initialPageshow = null;
  let playbackCurrentTime = 0;
  const restoredTrack = {
    src: '/track?path=blocked-restore.flac',
    path: 'C:/Music/blocked-restore.flac',
    title: 'Blocked Restore',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
    durationSeconds: 181,
  };
  const context = loadHelper({
    state: {
      player: {
        current: null,
        playbackQueue: null,
        restoredFromStorage: false,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack,
      playbackQueue: null,
      currentTime: 33,
      paused: false,
      loop: { active: false, start: 0, end: 181 },
    }),
    getPlayerPlaybackSnapshot: () => ({
      src: restoredTrack.src,
      paused: true,
      ended: false,
      currentTime: playbackCurrentTime,
      duration: 181,
    }),
    startStreamingTrack: () => {
      playbackCurrentTime = 33;
      return Promise.resolve({ generation: 4, streamId: 41 });
    },
    setCurrentPlayerTrack: (track) => { context.state.player.current = track; },
    handleStreamingPlaybackWaveformReady: (event) => {
      waveformCalls.push(event);
      return Promise.resolve();
    },
    setLocalStorageItem: (key, value) => {
      persistedStates.push([key, JSON.parse(value)]);
      return true;
    },
    window: {
      addEventListener: (type, listener) => {
        if (type === 'pageshow') initialPageshow = listener;
      },
    },
    resolveAlbumForPlayerTrack: () => null,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(typeof initialPageshow, 'function');

  initialPageshow();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(JSON.parse(JSON.stringify(waveformCalls)), [{
    generation: 4,
    currentPath: restoredTrack.path,
    continuityPath: '',
  }]);
  assert.equal(persistedStates.length, 1);
  assert.equal(persistedStates[0][1].track.path, restoredTrack.path);
  assert.equal(persistedStates[0][1].currentTime, 33);
  assert.equal(persistedStates[0][1].paused, true);
});

test('restore replaces stale streaming roles on the prepared transport at the saved offset', async () => {
  const streamingCalls = [];
  const restoredTrack = {
    src: '/track?path=restored.flac',
    path: 'C:/Music/restored.flac',
    title: 'Restored Song',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const context = loadHelper({
    state: {
      player: {
        current: null,
        playbackQueue: null,
        restoredFromStorage: false,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
        streaming: {
          generation: 7,
          roles: {
            current: { generation: 7, streamId: 71 },
            continuity: { generation: 7, streamId: 72 },
          },
        },
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack,
      playbackQueue: null,
      currentTime: 37.5,
      paused: true,
      loop: { active: false, start: 0, end: 240 },
    }),
    stopStreamingPlayback: (reason) => {
      streamingCalls.push(['stop', reason]);
      return Promise.resolve();
    },
    startStreamingTrack: (track, options) => {
      streamingCalls.push(['start', track, options]);
      return Promise.resolve({ generation: 8, streamId: 81 });
    },
    resolveAlbumForPlayerTrack: () => null,
    setLocalStorageItem: () => true,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(
    streamingCalls.filter(([type]) => type === 'stop'),
    [],
    'restore must preserve the prepared streaming transport',
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(streamingCalls[0])),
    ['start', restoredTrack, { startSeconds: 37.5, autoplay: false, restartReason: 'restored after a page load' }],
    'paused restore lets the engine replace stale roles at the rendered saved offset',
  );

  const playingStreamingCalls = [];
  let initialPageshow = null;
  const playingContext = loadHelper({
    state: {
      player: {
        current: null,
        playbackQueue: null,
        restoredFromStorage: false,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
        streaming: { generation: 0, roles: { current: null, continuity: null } },
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack,
      playbackQueue: null,
      currentTime: 37.5,
      paused: false,
      loop: { active: false, start: 0, end: 240 },
    }),
    stopStreamingPlayback: (reason) => {
      playingStreamingCalls.push(['stop', reason]);
      return Promise.resolve();
    },
    startStreamingTrack: (track, options) => {
      playingStreamingCalls.push(['start', track, options]);
      return Promise.resolve({ generation: 1, streamId: 11 });
    },
    window: {
      addEventListener: (type, listener) => {
        if (type === 'pageshow') initialPageshow = listener;
      },
    },
    resolveAlbumForPlayerTrack: () => null,
    setLocalStorageItem: () => true,
  });

  playingContext.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(
    playingStreamingCalls,
    [],
    'playing restore waits for the initial pageshow before requesting autoplay',
  );
  assert.equal(typeof initialPageshow, 'function');

  initialPageshow();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(
    typeof playingStreamingCalls[0][2].onAutoplayStarted,
    'function',
    'active restore supplies a one-shot autoplay completion callback',
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(playingStreamingCalls.map(([type, track, options]) => [
      type,
      track,
      {
        startSeconds: options.startSeconds,
        autoplay: options.autoplay,
        allowSuspendedAutoplayFallback: options.allowSuspendedAutoplayFallback,
      },
    ]))),
    [['start', restoredTrack, {
      startSeconds: 37.5,
      autoplay: true,
      allowSuspendedAutoplayFallback: true,
    }]],
    'initial pageshow requests one restore-only autoplay attempt at the persisted offset',
  );
});

test('immediate restore autoplay starts one listen session and persists the playing state once', async () => {
  const restoredTrack = {
    src: '/track?path=immediate-autoplay.flac',
    path: 'C:/Music/immediate-autoplay.flac',
    title: 'Immediate Autoplay',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
    durationSeconds: 181,
  };
  const listenSessionCalls = [];
  const persistedStates = [];
  let updateCalls = 0;
  let initialPageshow = null;
  let playbackPaused = true;
  const context = loadHelper({
    state: {
      player: {
        current: null,
        playbackQueue: null,
        restoredFromStorage: false,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack,
      playbackQueue: null,
      currentTime: 37.5,
      paused: false,
      loop: { active: false, start: 0, end: 181 },
    }),
    getPlayerPlaybackSnapshot: () => ({
      src: restoredTrack.src,
      paused: playbackPaused,
      ended: false,
      currentTime: 37.5,
      duration: 181,
    }),
    startStreamingTrack: (track, options) => {
      playbackPaused = false;
      options.onAutoplayStarted();
      return Promise.resolve({ generation: 1, streamId: 11 });
    },
    beginStreamingPlayerListenSession: (...args) => { listenSessionCalls.push(args); },
    setCurrentPlayerTrack: (track) => { context.state.player.current = track; },
    updatePlayerUi: () => { updateCalls += 1; },
    setLocalStorageItem: (key, value) => {
      persistedStates.push([key, JSON.parse(value)]);
      return true;
    },
    window: {
      addEventListener: (type, listener) => {
        if (type === 'pageshow') initialPageshow = listener;
      },
    },
    resolveAlbumForPlayerTrack: () => null,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));
  initialPageshow();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(
    JSON.parse(JSON.stringify(listenSessionCalls)),
    [[restoredTrack, 37.5]],
  );
  assert.equal(updateCalls, 2);
  assert.equal(persistedStates.length, 1);
  assert.equal(persistedStates[0][1].paused, false);
});

test('late restore autoplay completion transitions the persisted fallback once', async () => {
  const restoredTrack = {
    src: '/track?path=late-autoplay.flac',
    path: 'C:/Music/late-autoplay.flac',
    title: 'Late Autoplay',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
    durationSeconds: 181,
  };
  const listenSessionCalls = [];
  const persistedStates = [];
  let updateCalls = 0;
  let initialPageshow = null;
  let playbackPaused = true;
  let autoplayStarted = null;
  const context = loadHelper({
    state: {
      player: {
        current: null,
        playbackQueue: null,
        restoredFromStorage: false,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack,
      playbackQueue: null,
      currentTime: 37.5,
      paused: false,
      loop: { active: false, start: 0, end: 181 },
    }),
    getPlayerPlaybackSnapshot: () => ({
      src: restoredTrack.src,
      paused: playbackPaused,
      ended: false,
      currentTime: 37.5,
      duration: 181,
    }),
    startStreamingTrack: (track, options) => {
      autoplayStarted = options.onAutoplayStarted;
      return Promise.resolve({ generation: 1, streamId: 11 });
    },
    beginStreamingPlayerListenSession: (...args) => { listenSessionCalls.push(args); },
    setCurrentPlayerTrack: (track) => { context.state.player.current = track; },
    updatePlayerUi: () => { updateCalls += 1; },
    setLocalStorageItem: (key, value) => {
      persistedStates.push([key, JSON.parse(value)]);
      return true;
    },
    window: {
      addEventListener: (type, listener) => {
        if (type === 'pageshow') initialPageshow = listener;
      },
    },
    resolveAlbumForPlayerTrack: () => null,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));
  initialPageshow();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(typeof autoplayStarted, 'function');
  assert.deepEqual(listenSessionCalls, []);
  assert.equal(updateCalls, 1);
  assert.equal(persistedStates.length, 1);
  assert.equal(persistedStates[0][1].paused, true);

  playbackPaused = false;
  autoplayStarted();
  autoplayStarted();

  assert.deepEqual(
    JSON.parse(JSON.stringify(listenSessionCalls)),
    [[restoredTrack, 37.5]],
  );
  assert.equal(updateCalls, 2);
  assert.equal(persistedStates.length, 2);
  assert.equal(persistedStates[1][1].paused, false);
});

test('restore keeps saved loop boundaries but never re-enters loop edit mode', async () => {
  const events = [];
  const restoredTrack = {
    src: '/track?path=looped.flac',
    path: 'C:/Music/looped.flac',
    title: 'Looped Song',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
    durationSeconds: 180,
  };
  const context = loadHelper({
    state: {
      player: {
        current: null,
        playbackQueue: null,
        restoredFromStorage: false,
        lastKnownWasPlaying: false,
        lastPersistedSnapshot: '',
      },
    },
    getLocalStorageItem: () => JSON.stringify({
      track: restoredTrack,
      playbackQueue: null,
      currentTime: 25,
      paused: true,
      loop: { active: true, start: 20, end: 40 },
    }),
    stopStreamingPlayback: () => {
      events.push('stop');
      return Promise.resolve();
    },
    startStreamingTrack: () => {
      events.push('start');
      return Promise.resolve({ generation: 3, streamId: 31 });
    },
    setCurrentPlayerTrack: (track) => {
      context.state.player.current = track;
      context.state.player.loopActive = false;
      context.state.player.loopStart = 0;
      context.state.player.loopEnd = Number(track.durationSeconds) || 0;
      events.push('current');
    },
    dispatchActiveStreamingLoop: () => { events.push('loop'); },
    resolveAlbumForPlayerTrack: () => null,
    setLocalStorageItem: () => true,
  });

  context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(events, ['start', 'current']);
  assert.equal(context.state.player.loopActive, false);
  assert.equal(context.state.player.loopStart, 20);
  assert.equal(context.state.player.loopEnd, 40);
});

function loadCapabilityPlayerRestore(actions, paused) {
  const effects = [], events = new Map();
  const track = { src: '/track?path=saved.flac', path: 'saved.flac', title: 'Saved', durationSeconds: 120 };
  const raw = JSON.stringify({ track, currentTime: 17, paused, playbackQueue: null });
  const document = { readyState: 'loading', addEventListener() {}, querySelectorAll: () => [],
    getElementById: id => id === 'capability-bootstrap' ? { textContent: JSON.stringify({ allowed_actions: actions }) } : null };
  const context = loadHelper({ document,
    window: { document, addEventListener: (name, callback) => events.set(name, callback) },
    getLocalStorageItem: () => { effects.push('read'); return raw; },
    canRestoreActivePlayback: () => { effects.push('ownership'); return true; },
    startStreamingTrack: async (_track, options) => { effects.push(['stream', options.autoplay, options.startSeconds]); return { generation: 1, streamId: 1 }; },
    setCurrentPlayerTrack: value => { effects.push('track'); context.state.player.current = value; },
    updatePlayerUi: () => effects.push('render'),
  });
  if (actions !== undefined) vm.runInContext(fs.readFileSync(path.join(__dirname,
    '../../../music_app/static/js/capability-ui.js'), 'utf8'), context);
  context.persistPlayerState = () => effects.push('persist');
  return { context, effects, events, track };
}

test('stale saved-track acquisition cannot open a paused stream over a newer explicit selection', async () => {
  const f = loadCapabilityPlayerRestore({ 'library.media.read': true }, false);
  let finishOwnership;
  f.context.canRestoreActivePlayback = () => new Promise((resolve) => { finishOwnership = resolve; });
  const opened = [];
  f.context.startStreamingTrack = async (track, options) => {
    opened.push({ path: track.path, autoplay: options.autoplay });
    return { generation: opened.length, streamId: opened.length };
  };
  f.context.restorePlayerState();
  f.events.get('pageshow')();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(typeof finishOwnership, 'function');
  const selected = { ...f.track, path: 'selected.flac', title: 'Selected' };
  await f.context.startStreamingTrack(selected, { autoplay: true });
  f.context.state.player.current = selected;
  f.context.state.player.ownership = { requestVersion: 2, activeClaim: { claimToken: 'selected-token' } };
  finishOwnership(false);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(opened, [{ path: 'selected.flac', autoplay: true }]);
  assert.equal(f.context.state.player.current.path, 'selected.flac');
});

for (const paused of [true, false]) for (const actions of [{ 'library.media.read': false }, {}]) {
  test(`denied saved ${paused ? 'paused' : 'playing'} track cannot restore state or claim ownership (${Object.keys(actions).length ? 'denied' : 'missing grant'})`, async () => {
    const f = loadCapabilityPlayerRestore(actions, paused);
    const before = JSON.stringify(f.context.state.player);
    f.context.restorePlayerState();
    f.events.get('pageshow')?.();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(f.effects, []);
    assert.equal(JSON.stringify(f.context.state.player), before);
    assert.equal(f.events.has('pageshow'), false);
  });
}

for (const paused of [true, false]) for (const actions of [{ 'library.media.read': true }, undefined]) {
  test(`saved ${paused ? 'paused' : 'playing'} track retains existing restore timing (${actions ? 'granted' : 'legacy'})`, async () => {
    const f = loadCapabilityPlayerRestore(actions, paused);
    f.context.restorePlayerState();
    assert.equal(f.events.has('pageshow'), !paused);
    if (!paused) {
      assert.equal(f.effects.some(effect => Array.isArray(effect) && effect[0] === 'stream'), false);
      f.events.get('pageshow')();
    }
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(f.effects.filter(Array.isArray), [['stream', !paused, 17]]);
    assert.equal(f.effects.includes('ownership'), !paused);
    assert.equal(f.context.state.player.current.path, f.track.path);
    assert.equal(f.context.state.player.restoredFromStorage, true);
    assert.equal(f.context.state.player.playbackQueue, null);
  });
}

test('bootstrap attach cannot restore denied media before the later engine preparation guard', async () => {
  const f = loadCapabilityPlayerRestore({ 'library.media.read': false }, false);
  vm.runInContext(fs.readFileSync(path.join(__dirname,
    '../../../music_app/static/js/runtime/player-loop-playback.js'), 'utf8'), f.context);
  f.context.getPlayerElements = () => ({});
  f.context.setCurrentPlayerTrack = value => { assert.equal(value, null); };
  f.context.updatePlayerUi = () => {};
  for (const name of ['restorePlayerAppearance', 'attachModalEvents', 'attachAccountMenu', 'attachCoverLookupModalEvents',
    'attachCoverLookupDeleteConfirmEvents', 'attachUtilityModalEvents', 'attachRepairConfirmEvents', 'initRatingsAndLove']) f.context[name] = () => {};
  const attach = f.context.attachPlayerEvents;
  const order = [];
  f.context.attachPlayerEvents = () => { order.push('attach'); attach(); };
  f.context.initPlaybackOwnershipCoordinator = () => order.push('coordinator');
  f.context.prepareStreamingPlaybackEngine = () => { assert.fail('denied media must not prepare the engine'); };
  const bootstrap = fs.readFileSync(path.join(__dirname,
    '../../../music_app/static/js/runtime/bootstrap-init.js'), 'utf8');
  vm.runInContext(bootstrap.slice(0, bootstrap.indexOf('const bootstrapSearchParams')), f.context);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(order, ['attach', 'coordinator']);
  assert.deepEqual(f.effects, []);
  assert.equal(f.context.state.player.restoredFromStorage, false);
});

test('a restore inside the APK re-attaches to the native queue instead of starting it again', async () => {
  const persistedTrack = { src: '/track?path=a.flac', path: 'C:/Music/a.flac', title: 'A', durationSeconds: 60 };
  const persisted = JSON.stringify({ track: persistedTrack, playbackQueue: null, currentTime: 12, paused: false, loop: {} });
  const run = async (attached) => {
    const starts = [];
    const attachments = [];
    const context = loadHelper({
      state: { player: { current: null, lastKnownWasPlaying: false, lastPersistedSnapshot: '', restoredFromStorage: false } },
      getLocalStorageItem: () => persisted,
      startStreamingTrack: (track, options) => { starts.push([track.path, options.startSeconds]); return Promise.resolve(null); },
      adoptEnginePlayback: (state) => { attachments.push(state.track.path); return attached; },
    });
    context.restorePlayerState();
    await new Promise((resolve) => setImmediate(resolve));
    return { starts, attachments };
  };

  const adopted = await run(Promise.resolve(true));
  assert.deepEqual(adopted.attachments, [persistedTrack.path]);
  assert.deepEqual(adopted.starts, []);

  // No live native queue to adopt: the persisted track restores exactly as before.
  const restarted = await run(Promise.resolve(false));
  assert.deepEqual(restarted.starts, [[persistedTrack.path, 12]]);
  // Outside the APK the bridge answers null synchronously and nothing waits for it.
  const browser = await run(null);
  assert.deepEqual(browser.starts, [[persistedTrack.path, 12]]);
});

const cueTrack = (ref) => ({
  src: `/track?cue=${encodeURIComponent(ref)}`, path: ref, cueSegmentRef: ref, title: ref, artist: 'A', album: 'B', coverRef: '',
});

function loadRestoredCuePlayer(saved, { refused = false } = {}) {
  const requests = [];
  const streams = [];
  const context = loadHelper({
    getLocalStorageItem: () => JSON.stringify(saved),
    startStreamingTrack: (track) => {
      streams.push(JSON.parse(JSON.stringify(track)));
      return Promise.resolve({ generation: 1, streamId: 1 });
    },
    console: { error() {}, warn() {} },
  });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'playback-ownership-helpers.js'), 'utf8'), context);
  Object.assign(context, {
    canRestoreActivePlayback: () => true,
    getPlaybackOwnershipTabId: () => 'tab',
    getPlaybackOwnershipState: () => ({ activeClaim: null }),
    playbackOwnershipRequest: async (method, url, body) => {
      requests.push(JSON.parse(JSON.stringify({ method, url, body })));
      if (refused) throw new Error('refused');
      return { protocol: 1, expiresAt: '2999-01-01T00:00:00Z', tracks: [{ playbackRef: 'segment-ref' }] };
    },
  });
  context.setCurrentPlayerTrack = (track) => { context.state.player.current = track; };
  context.restorePlayerState();
  return { context, requests, streams };
}

test('a saved player keeps the CUE identity of its track and of its queue', () => {
  const current = cueTrack('cue:two');
  const context = loadHelper({
    state: { player: { current, playbackQueue: { tracks: [cueTrack('cue:one'), current], currentIndex: 1 } } },
  });

  const saved = JSON.parse(JSON.stringify(context.buildPersistedPlayerState()));

  assert.equal(saved.track.cueSegmentRef, 'cue:two');
  assert.deepEqual(saved.playbackQueue.tracks.map(track => track.cueSegmentRef), ['cue:one', 'cue:two']);
  assert.equal(context.restorePersistedPlaybackQueue(saved, 'cue:two'), true);
  assert.deepEqual(Array.from(context.state.player.playbackQueue.tracks, track => track.cueSegmentRef), ['cue:one', 'cue:two']);
});

for (const savedBeforeFix of [false, true]) {
  test(`a restored CUE track streams by a segment reference, never as a file path${savedBeforeFix ? ' (saved before the fix)' : ''}`, async () => {
    const track = cueTrack('cue:two');
    const next = cueTrack('cue:three');
    if (savedBeforeFix) {
      delete track.cueSegmentRef;
      delete next.cueSegmentRef;
    }
    const { context, requests, streams } = loadRestoredCuePlayer({
      track, playbackQueue: { tracks: [track, next], currentIndex: 0 }, paused: true, currentTime: 0,
    });
    await new Promise(resolve => setImmediate(resolve));

    assert.deepEqual(requests.map(({ url, body }) => [url, body.tracks]), [
      ['/playback/refs', [{ clientKey: 'tab', cueSegmentRef: 'cue:two' }]],
    ]);
    assert.equal(streams.length, 1);
    assert.equal(streams[0].playbackRef, 'segment-ref');
    assert.equal(context.state.player.playbackQueue.tracks[1].cueSegmentRef, 'cue:three');
  });
}

test('a restored CUE track with no reference stays loaded and opens no stream by path', async () => {
  const { context, streams } = loadRestoredCuePlayer(
    { track: cueTrack('cue:two'), paused: true, currentTime: 0 }, { refused: true },
  );
  await new Promise(resolve => setImmediate(resolve));

  assert.deepEqual(streams, []);
  assert.equal(context.state.player.current.path, 'cue:two');
});

// A new tab opens paused; a tab resumes only what that same tab played.
function openedTab({ own = null, ownHandover = true } = {}) {
  const shared = { track: { src: '/track?path=theirs.flac', path: 'C:/Music/theirs.flac', title: 'Theirs' },
    currentTime: 40, paused: false };
  const starts = [];
  const claimed = [];
  const removed = [];
  let context = null;
  context = loadHelper({
    getLocalStorageItem: () => JSON.stringify(shared),
    getSessionStorageItem: (key) => (key === 'albumhaven.playerTabState.v1' && own ? JSON.stringify(own) : ''),
    removeSessionStorageItem: (key) => removed.push(key),
    canThisTabResumePlayback: () => ownHandover,
    canRestoreActivePlayback: (parsed) => { claimed.push(parsed.track.title); return true; },
    startStreamingTrack: async (track, options) => { starts.push([track.title, options.startSeconds, options.autoplay]); },
    setCurrentPlayerTrack: (track) => { context.state.player.current = track; },
    resolveAlbumForPlayerTrack: () => null,
    isActivePlaybackOwner: () => true,
    window: { addEventListener: (type, listener) => { if (type === 'pageshow') queueMicrotask(listener); } },
  });
  return { context, starts, claimed, removed };
}

test('a new tab opens the saved song paused and claims nothing', async () => {
  const tab = openedTab({ ownHandover: false });

  tab.context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(tab.claimed, []);
  assert.deepEqual(tab.starts, [['Theirs', 40, false]]);
});

test('a reloaded tab resumes what it was playing, not what another tab saved since', async () => {
  const tab = openedTab({ own: { track: { src: '/track?path=mine.flac', path: 'C:/Music/mine.flac', title: 'Mine' },
    currentTime: 12, paused: false } });

  tab.context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(tab.claimed, ['Mine']);
  assert.deepEqual(tab.starts, [['Mine', 12, true]]);
  assert.ok(tab.removed.includes('albumhaven.playerTabState.v1'), 'a copy of the tab cannot use it again');
});

test('a tab with its own state but no live hand-over opens paused', async () => {
  const tab = openedTab({ ownHandover: false, own: { track: { src: '/track?path=mine.flac', path: 'C:/Music/mine.flac',
    title: 'Mine' }, currentTime: 12, paused: false } });

  tab.context.restorePlayerState();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(tab.claimed, []);
  assert.equal(tab.starts[0][2], false);
});

function accountRestore({ saved, page }) {
  const shown = [];
  const removed = [];
  const track = { src: '/track?ref=r', path: 'Artist/Album/01.flac', title: 'Song' };
  const context = loadHelper({
    pageAccountKey: () => page,
    canThisTabResumePlayback: () => false,
    getSessionStorageItem: () => '',
    getLocalStorageItem: () => JSON.stringify({ track, currentTime: 18, paused: true,
      ...(saved === undefined ? {} : { account: saved }) }),
    removeLocalStorageItem: key => { removed.push(key); return true; },
    setCurrentPlayerTrack: restored => { shown.push(restored.title); },
  });
  context.restorePlayerState();
  return { shown, removed };
}

test('the saved player opens only for the account that saved it', async () => {
  const same = accountRestore({ saved: 'acct-a', page: 'acct-a' });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(same.shown, ['Song']);

  for (const [name, saved] of [['another account', 'acct-b'], ['no account, saved before accounts were named', undefined]]) {
    const other = accountRestore({ saved, page: 'acct-a' });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([other.shown, other.removed], [[], ['albumhaven.playerState.v1']], name);
  }
});

test('the saved player names the account it is saved for', () => {
  const saved = [];
  const context = loadHelper({
    pageAccountKey: () => 'acct-a',
    getPlayerPlaybackSnapshot: () => ({ src: '/track?ref=r', paused: true, ended: false, currentTime: 3, duration: 9 }),
    setLocalStorageItem: (_key, value) => { saved.push(JSON.parse(value)); return true; },
  });
  context.state.player.current = { src: '/track?ref=r', path: 'Artist/Album/01.flac', title: 'Song' };
  context.persistPlayerState(true);
  assert.equal(saved.at(-1).account, 'acct-a');
});
