const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { loadPendingProjectionFetch } = require('../helpers/pending-projection-fetch');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-list-builders.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
const albumIdentityHelperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'virtual-artist-grid.js',
);
const albumIdentityHelperSource = fs.readFileSync(albumIdentityHelperPath, 'utf8');
const statusUiHelperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'status-ui-helpers.js',
);
const statusUiHelperSource = fs.readFileSync(statusUiHelperPath, 'utf8');
const utilityRendererPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-renderers-and-actions.js',
);
const utilityRendererSource = fs.readFileSync(utilityRendererPath, 'utf8');
const utilityLoaderPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-loaders-and-cover-lookup.js',
);
const utilityLoaderSource = fs.readFileSync(utilityLoaderPath, 'utf8');
const playbackControlClusterPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'playback-control-cluster.js',
);
const playbackControlClusterSource = fs.readFileSync(playbackControlClusterPath, 'utf8');
const compactDataTablePath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'compact-data-table.js',
);
const compactDataTableSource = fs.readFileSync(compactDataTablePath, 'utf8');
const alertComponentsPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'alert-components.js',
);
const alertComponentsSource = fs.readFileSync(alertComponentsPath, 'utf8');
const albumDetailsComponentsPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'album-details-components.js',
);
const albumDetailsComponentsSource = fs.readFileSync(albumDetailsComponentsPath, 'utf8');
const tagEditorHelperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'tag-editor-and-optimistic-updates.js',
);
const tagEditorHelperSource = fs.readFileSync(tagEditorHelperPath, 'utf8');
const orderAlbumTracksHelperSource = tagEditorHelperSource.slice(
  0,
  tagEditorHelperSource.indexOf('function openTagEditor'),
);

function loadHelpers() {
  const context = {
    Map,
    state: {
      view: {
        selected_artist: 'Mono',
        selected_artist_family_display_mode: 'chronological',
        primary_filter_active: false,
        related_filter_artists: [],
        related_artists: ['World\'s End Girlfriend'],
        artist_groups: [],
        primary_artist_groups: [],
        family_artist_groups: [],
      },
    },
    // browser-navigation-helpers.js, loaded before this file in the page.
    replaceBrowserViewState(view) {
      (context.window.history || context.history).replaceState({}, '', context.buildUrl(view));
    },
    mergeViewPayload(payload) {
      context.lastMergedPayload = payload;
      context.state.view = {
        ...context.state.view,
        ...payload,
      };
      return context.state.view;
    },
    rebuildAlbumIndex(groups) {
      const nextIndex = new Map();
      (Array.isArray(groups) ? groups : []).forEach((group) => {
        (Array.isArray(group?.albums) ? group.albums : []).forEach((album) => {
          const identity = typeof context.getAlbumIdentity === 'function'
            ? String(context.getAlbumIdentity(album) || '').trim()
            : '';
          const requestKey = typeof context.getAlbumRequestKey === 'function'
            ? String(context.getAlbumRequestKey(album) || '').trim()
            : '';
          if (identity) nextIndex.set(identity, album);
          if (requestKey) nextIndex.set(requestKey, album);
        });
      });
      context.state.gallery = context.state.gallery || {};
      context.state.gallery.albumIndex = nextIndex;
      return nextIndex;
    },
    renderView() {},
    rememberCurrentRuntimeAlbumCoverAuthority() {},
    getViewportScrollPosition() {
      return { x: 0, y: 0 };
    },
    document: {
      scrollingElement: {
        scrollLeft: 0,
        scrollTop: 0,
      },
      documentElement: {
        scrollLeft: 0,
        scrollTop: 0,
      },
      body: {
        scrollLeft: 0,
        scrollTop: 0,
      },
      getElementById() {
        return null;
      },
    },
    window: {
      scrollTo() {},
    },
    scheduleBrowserAnimationFrame(callback) {
      if (typeof callback === 'function') callback();
      return 1;
    },
    setUtilityActiveTab(nextTab) {
      context.state.utility = context.state.utility || {};
      if (context.state.utility.activeTab === 'loops' && nextTab !== 'loops') {
        context.state.utility.loopSpaceOwnerId = '';
      }
      context.state.utility.activeTab = nextTab;
      return nextTab;
    },
    groupMatchesRelatedArtists(group, activeArtists) {
      const groupArtist = String(group?.artist || '').trim();
      return Boolean(groupArtist && activeArtists.has(groupArtist));
    },
    lastMergedPayload: null,
  };
  vm.createContext(context);
  loadPendingProjectionFetch(context);
  context.window = context;
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'view-state-helpers.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/button-component.js'), 'utf8'), context);
  vm.runInContext(
    orderAlbumTracksHelperSource,
    context,
    { filename: tagEditorHelperPath },
  );
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'gallery-album-types.js'), 'utf8'), context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

test('Appearance navigation exposes the Album page editor', () => {
  assert.match(utilityRendererSource, /'alerts'/);
  assert.match(utilityRendererSource, /Alerts/);
  assert.match(utilityRendererSource, /mountAlertsAppearanceEditor/);
  assert.match(utilityRendererSource, /'album-page'/);
  assert.match(utilityRendererSource, /Album page/);
  assert.match(utilityRendererSource, /mountAlbumPageAppearanceEditor/);
});

test('problematic track index preserves the first matching album', () => {
  const context = loadHelpers();
  const first = { key: 'first', track_paths: ['D:/Music/Shared.flac', 'D:/Music/First.flac'] };
  const second = { key: 'second', problematic_track_paths: ['D:/Music/Shared.flac', 'D:/Music/Second.flac'] };
  context.state.utility = { problematicFiles: [first, second] };

  const index = context.buildProblematicAlbumTrackPathIndex();

  assert.strictEqual(index.get('D:/Music/Shared.flac'), first);
  assert.strictEqual(index.get('D:/Music/Second.flac'), second);
});

function loadPlayerAlbumResolutionHelpers() {
  const context = loadHelpers();
  context.state.modalReleases = [];
  context.state.player = {
    current: null,
    playbackQueue: null,
  };
  context.state.utility = {
    problematicFiles: [],
  };
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.flattenVisibleAlbums = () => [
    ...context.state.view.primary_artist_groups,
    ...context.state.view.family_artist_groups,
    ...context.state.view.artist_groups,
  ].flatMap((group) => group.albums || []);
  return context;
}

function loadPlayerAlbumOpener(fetchResult) {
  const context = loadPlayerAlbumResolutionHelpers();
  context.opened = [];
  context.toasts = [];
  context.requests = [];
  context.openTrackModal = (album, options) => context.opened.push({ album, options });
  context.showToast = (message, variant) => context.toasts.push({ message, variant });
  context.fetch = async (url) => {
    context.requests.push(url);
    if (fetchResult instanceof Error) throw fetchResult;
    return { ok: fetchResult.status === 200, json: async () => fetchResult.body };
  };
  return context;
}

const unloadedTrack = { path: 'C:\\Music\\Elsewhere\\Album\\01 Song.flac', album: 'Album', artist: 'Elsewhere' };

test('the player opens an album this page already holds without a request', async () => {
  const context = loadPlayerAlbumOpener(new Error('no request expected'));
  const album = { key: 'elsewhere::album', name: 'Album', album_artist: 'Elsewhere', tracks: [{ path: unloadedTrack.path }] };
  context.state.view.artist_groups = [{ artist: 'Elsewhere', albums: [album] }];

  assert.equal(await context.openPlayerTrackAlbum(unloadedTrack, { foreground: true }), true);
  assert.strictEqual(context.opened[0].album, album);
  assert.equal(context.opened[0].options.foreground, true);
  assert.deepEqual(context.requests, []);
});

test('the player opens an album the page no longer holds from the server by the playing file', async () => {
  const album = { key: 'elsewhere::album', name: 'Album', tracks: [] };
  const context = loadPlayerAlbumOpener({ status: 200, body: { ok: true, album } });
  context.state.player.current = unloadedTrack;

  assert.equal(await context.openPlayerTrackAlbum(unloadedTrack), true);
  assert.deepEqual(context.requests, [`/album-details?track_path=${encodeURIComponent(unloadedTrack.path)}`]);
  assert.equal(context.opened[0].album, album);
  assert.deepEqual(context.toasts, []);
});

test('the player asks for its album by the track reference, never the file path, once it has one', async () => {
  const album = { key: 'elsewhere::album', name: 'Album', tracks: [] };
  const context = loadPlayerAlbumOpener({ status: 200, body: { ok: true, album } });
  const track = { ...unloadedTrack, trackId: 'TrackReference00000001' };
  context.state.player.current = track;

  assert.equal(await context.openPlayerTrackAlbum(track), true);
  assert.deepEqual(context.requests, ['/album-details?track=TrackReference00000001']);
});

test('a player album the server cannot find says why instead of doing nothing', async () => {
  const context = loadPlayerAlbumOpener({ status: 404, body: { ok: false, error: "The playing track's album isn't in the library." } });
  context.state.player.current = unloadedTrack;

  assert.equal(await context.openPlayerTrackAlbum(unloadedTrack), false);
  assert.deepEqual(context.opened, []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.toasts)), [{ message: "The playing track's album isn't in the library.", variant: 'error' }]);
});

test('a failed player album request shows a retry message', async () => {
  const context = loadPlayerAlbumOpener(new Error('offline'));
  context.state.player.current = unloadedTrack;

  assert.equal(await context.openPlayerTrackAlbum(unloadedTrack), false);
  assert.equal(context.toasts[0].message, "The playing album couldn't be opened. Try again.");
});

test('the player opens nothing when the track changed while its album loaded', async () => {
  const context = loadPlayerAlbumOpener({ status: 200, body: { ok: true, album: { key: 'elsewhere::album' } } });
  context.state.player.current = { path: 'C:\\Music\\Next\\01 Other.flac' };

  assert.equal(await context.openPlayerTrackAlbum(unloadedTrack), false);
  assert.deepEqual(context.opened, []);
});

test('the player art of a loose track reopens the Loose Tracks it was played from without a request', async () => {
  const context = loadPlayerAlbumOpener(new Error('no request expected'));
  const opened = [];
  context.openNonAlbumModal = (options) => opened.push(options);
  const looseTrack = { path: 'C:\Music\Strays\01 Stray.mp3', album: '', looseTracksOrigin: { libraryWide: true } };
  context.state.player.current = looseTrack;

  assert.equal(await context.openPlayerTrackAlbum(looseTrack, { foreground: true }), true);
  assert.deepEqual(JSON.parse(JSON.stringify(opened)), [{ libraryWide: true }]);
  assert.deepEqual(context.requests, []);
  assert.deepEqual(context.opened, []);
});

test('the player art opens the album of a playlist song, and the collection a loose track was played from', async () => {
  const album = { key: 'strays::album' };
  const context = loadPlayerAlbumOpener({ status: 200, body: { ok: true, album } });
  const opened = [];
  Object.assign(context, {
    playlistPageRef: name => (name.startsWith('@playlist:') ? name.slice(10) : ''),
    openLooseTracksPage: options => opened.push(options.collectionName),
    openNonAlbumModal: () => opened.push('Loose Tracks'),
  });
  const song = { path: 'C:\\Music\\Strays\\01 Stray.mp3', album: 'Strays' };
  context.state.player.current = song;
  const press = collectionName => context.openPlayerTrackAlbum({ ...song, looseTracksOrigin: { libraryWide: true, collectionName } });
  assert.equal(await press('Tapes'), true);
  assert.equal(await press(''), true);
  assert.deepEqual(opened, ['Tapes', 'Loose Tracks']);
  assert.deepEqual(context.requests, []);
  assert.equal(await press('@playlist:p1'), true);
  assert.deepEqual(opened, ['Tapes', 'Loose Tracks']);
  assert.equal(context.requests.length, 1);
  assert.equal(context.opened.length, 1);
});

test('player queue retains the canonical album ref for a hydrated path-bearing snapshot', () => {
  const context = loadPlayerAlbumResolutionHelpers();
  const identityHelperStart = albumIdentityHelperSource.indexOf('function getAlbumRequestKey(album)');
  const identityHelperEnd = albumIdentityHelperSource.indexOf('function rebuildAlbumIndex(groupsList)');
  vm.runInContext(
    albumIdentityHelperSource.slice(identityHelperStart, identityHelperEnd),
    context,
    { filename: albumIdentityHelperPath },
  );

  const canonicalAlbumRef = 'various-artists::featured-signal-collection';
  const playingTrackPath = 'C:\\Music\\Various Artists\\Featured Signal Collection\\01 Signal.flac';
  const queueSnapshot = {
    key: 'featured-on-relationship-42',
    album_ref: canonicalAlbumRef,
    name: 'Featured Signal Collection',
    album_artist: 'Various Artists',
    tracks: [{ path: playingTrackPath }],
  };
  const playingTrack = {
    path: playingTrackPath,
    artist: 'Solo Voice',
    albumArtist: 'Various Artists',
    album: 'Featured Signal Collection',
  };
  const sameNameFallback = {
    key: 'wrong-same-name-release',
    album_ref: 'wrong-same-name-release',
    name: queueSnapshot.name,
    album_artist: queueSnapshot.album_artist,
    tracks: [{ path: 'C:\\Music\\Other Root\\Featured Signal Collection\\01 Other.flac' }],
  };
  context.state.view.artist_groups = [{ artist: 'Various Artists', albums: [sameNameFallback] }];
  context.state.player.playbackQueue = {
    albumRef: canonicalAlbumRef,
    albumSnapshot: queueSnapshot,
    currentIndex: 0,
    tracks: [{ ...playingTrack }],
  };

  assert.equal(context.getAlbumRequestKey(queueSnapshot), canonicalAlbumRef);
  assert.strictEqual(context.resolveAlbumForPlayerTrack(playingTrack), queueSnapshot);
});

test('player queue accepts a legacy path-signature album ref before same-name fallback', () => {
  const context = loadPlayerAlbumResolutionHelpers();
  const identityHelperStart = albumIdentityHelperSource.indexOf('function getAlbumRequestKey(album)');
  const identityHelperEnd = albumIdentityHelperSource.indexOf('function rebuildAlbumIndex(groupsList)');
  vm.runInContext(
    albumIdentityHelperSource.slice(identityHelperStart, identityHelperEnd),
    context,
    { filename: albumIdentityHelperPath },
  );

  const playingTrackPath = 'C:\\Music\\Various Artists\\Featured Signal Collection\\01 Signal.flac';
  const queueSnapshot = {
    key: 'featured-on-relationship-42',
    album_ref: 'various-artists::featured-signal-collection',
    name: 'Featured Signal Collection',
    album_artist: 'Various Artists',
    tracks: [{ path: playingTrackPath }],
  };
  const playingTrack = {
    path: playingTrackPath,
    artist: 'Solo Voice',
    albumArtist: 'Various Artists',
    album: 'Featured Signal Collection',
  };
  const sameNameFallback = {
    key: 'wrong-same-name-release',
    album_ref: 'wrong-same-name-release',
    name: queueSnapshot.name,
    album_artist: queueSnapshot.album_artist,
    tracks: [{ path: 'C:\\Music\\Other Root\\Featured Signal Collection\\01 Other.flac' }],
  };
  context.state.view.artist_groups = [{ artist: 'Various Artists', albums: [sameNameFallback] }];
  context.state.player.playbackQueue = {
    albumRef: context.getAlbumIdentity(queueSnapshot),
    albumSnapshot: queueSnapshot,
    currentIndex: 0,
    tracks: [{ ...playingTrack }],
  };

  assert.strictEqual(context.resolveAlbumForPlayerTrack(playingTrack), queueSnapshot);
});

test('player album resolution uses the active queue album after the visible search context changes', () => {
  const context = loadPlayerAlbumResolutionHelpers();
  const playingTrackPath = 'C:\\Music\\Various Artists\\Featured Signal Collection\\01 Signal.flac';
  const playingAlbum = {
    key: 'featured-signal-collection',
    name: 'Featured Signal Collection',
    album_artist: 'Various Artists',
    tracks: [{ path: playingTrackPath }],
  };
  const playingTrack = {
    path: playingTrackPath,
    artist: 'Solo Voice',
    albumArtist: 'Various Artists',
    album: 'Featured Signal Collection',
  };
  context.state.view.artist_groups = [{
    artist: 'Unrelated Artist',
    albums: [{
      key: 'unrelated-album',
      name: 'Unrelated Album',
      album_artist: 'Unrelated Artist',
      tracks: [{ path: 'C:\\Music\\Unrelated Artist\\Unrelated Album\\01 Other.flac' }],
    }],
  }];
  context.state.player.current = playingTrack;
  context.state.player.playbackQueue = {
    albumRef: playingAlbum.key,
    albumSnapshot: playingAlbum,
    currentIndex: 0,
    tracks: [{ ...playingTrack }],
  };

  assert.strictEqual(context.resolveAlbumForPlayerTrack(playingTrack), playingAlbum);
});

test('player album resolution prefers fresh exact-track data over the active queue snapshot', () => {
  const context = loadPlayerAlbumResolutionHelpers();
  const playingTrackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Signal.flac';
  const queueSnapshot = {
    key: 'album-alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    cover_ref: 'C:\\Music\\Artist Alpha\\Album Alpha\\old-cover.jpg',
    tracks: [{ path: playingTrackPath }],
  };
  const freshAlbum = {
    ...queueSnapshot,
    cover_ref: 'C:\\Music\\Artist Alpha\\Album Alpha\\new-cover.jpg',
  };
  const playingTrack = {
    path: playingTrackPath,
    artist: 'Artist Alpha',
    albumArtist: 'Artist Alpha',
    album: 'Album Alpha',
  };
  context.state.view.artist_groups = [{ artist: 'Artist Alpha', albums: [freshAlbum] }];
  context.state.player.playbackQueue = {
    albumRef: queueSnapshot.key,
    albumSnapshot: queueSnapshot,
    currentIndex: 0,
    tracks: [{ ...playingTrack }],
  };

  assert.strictEqual(context.resolveAlbumForPlayerTrack(playingTrack), freshAlbum);
});

test('player album resolution rejects an active queue snapshot with a mismatched album identity', () => {
  const context = loadPlayerAlbumResolutionHelpers();
  const playingTrackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Signal.flac';
  const queueSnapshot = {
    key: 'stale-album',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    tracks: [{ path: playingTrackPath }],
  };
  const playingTrack = {
    path: playingTrackPath,
    artist: 'Artist Alpha',
    albumArtist: 'Artist Alpha',
    album: 'Album Alpha',
  };
  context.state.player.playbackQueue = {
    albumRef: 'active-album',
    albumSnapshot: queueSnapshot,
    currentIndex: 0,
    tracks: [{ ...playingTrack }],
  };

  assert.equal(context.resolveAlbumForPlayerTrack(playingTrack), null);
});

test('player album resolution rejects an active queue snapshot without the requested track path', () => {
  const context = loadPlayerAlbumResolutionHelpers();
  const playingTrackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Signal.flac';
  const queueSnapshot = {
    key: 'album-alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    tracks: [{ path: 'C:\\Music\\Artist Alpha\\Album Alpha\\02 Other.flac' }],
  };
  const playingTrack = {
    path: playingTrackPath,
    artist: 'Artist Alpha',
    albumArtist: 'Artist Alpha',
    album: 'Album Alpha',
  };
  context.state.player.playbackQueue = {
    albumRef: queueSnapshot.key,
    albumSnapshot: queueSnapshot,
    currentIndex: 0,
    tracks: [{ ...playingTrack }],
  };

  assert.equal(context.resolveAlbumForPlayerTrack(playingTrack), null);
});

test('player album resolution rejects an active queue snapshot when the requested track left the queue', () => {
  const context = loadPlayerAlbumResolutionHelpers();
  const playingTrackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Signal.flac';
  const queueSnapshot = {
    key: 'album-alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    tracks: [{ path: playingTrackPath }],
  };
  const playingTrack = {
    path: playingTrackPath,
    artist: 'Artist Alpha',
    albumArtist: 'Artist Alpha',
    album: 'Album Alpha',
  };
  context.state.player.playbackQueue = {
    albumRef: queueSnapshot.key,
    albumSnapshot: queueSnapshot,
    currentIndex: 0,
    tracks: [{
      ...playingTrack,
      path: 'C:\\Music\\Artist Alpha\\Album Alpha\\02 Other.flac',
    }],
  };

  assert.equal(context.resolveAlbumForPlayerTrack(playingTrack), null);
});

function loadLoopBuilderHelpers() {
  const context = {
    ButtonComponent: require('../../../music_app/static/js/button-component.js'),
    state: {
      utility: {
        loops: [],
        selectedLoopId: '',
        loopRepeatEnabled: false,
      },
    },
    escapeHtml(value) {
      return String(value ?? '');
    },
    formatLoopTime(value, includeMilliseconds = false) {
      const seconds = Math.max(0, Number(value) || 0);
      const wholeMinutes = Math.floor(seconds / 60);
      const remaining = seconds - (wholeMinutes * 60);
      return includeMilliseconds
        ? `${wholeMinutes}:${remaining.toFixed(3).padStart(6, '0')}`
        : `${wholeMinutes}:${String(Math.floor(remaining)).padStart(2, '0')}`;
    },
  };
  context.window = context;
  vm.createContext(context);
  vm.runInContext(playbackControlClusterSource, context, { filename: playbackControlClusterPath });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'player-and-waveform.js'), 'utf8'), context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

// The server has answered the current search or filter (its matches here are the loaded rows).
function settleProblematicServerQuery(context) {
  context.state.utility.problematicServerSearchSettledQuery = context.problematicServerQuery().key;
}

function loadProblematicTrackNavigationHelpers() {
  const trackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\18 Late Problem.flac';
  const album = {
    key: 'album-alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    detail_loaded: true,
    problematic_track_paths: [trackPath],
    track_paths: [trackPath],
    tracks: [{ path: trackPath, title: 'Late Problem' }],
    track_problem_rows: [{
      path: trackPath,
      filename: '18 Late Problem.flac',
      file_type: 'FLAC',
      reasons: ['Missing year'],
      ignorable_reasons: [],
    }],
    repair_preview_rows: [],
  };
  const unrelatedAlbum = {
    key: 'album-beta',
    name: 'Album Beta',
    album_artist: 'Artist Beta',
    detail_loaded: true,
    problematic_track_paths: ['C:\\Music\\Artist Beta\\Album Beta\\01 Other Problem.flac'],
    track_paths: ['C:\\Music\\Artist Beta\\Album Beta\\01 Other Problem.flac'],
    tracks: [{
      path: 'C:\\Music\\Artist Beta\\Album Beta\\01 Other Problem.flac',
      title: 'Other Problem',
    }],
    track_problem_rows: [],
    repair_preview_rows: [],
  };
  const context = {
    console,
    state: {
      utility: {
        activeTab: 'problematic-files',
        loaded: true,
        problematicFiles: [album, unrelatedAlbum],
        selectedProblematicKey: '',
        searchQuery: 'Existing filter',
        focusedTrackPath: '',
        showRepairedDisplay: false,
        deferProblematicAutoSelection: true,
        selectedProblemFilters: ['Missing year'],
        problemDropdownOpen: true,
        repairSelections: {},
        separateReleaseSelections: {},
        collapsedSections: {},
      },
    },
    openUtilityModal(options = {}) {
      if (options.resetSearch) {
        context.state.utility.searchQuery = '';
      }
    },
    async loadProblematicFiles() {},
    async loadProblematicAlbumDetail() {},
    async loadProblematicAlbumDetailForTrackPath() { return null; },
    getSelectedProblematicAlbum() {
      return context.state.utility.problematicFiles.find(
        (item) => item.key === context.state.utility.selectedProblematicKey,
      ) || null;
    },
    albumMatchesProblemFilters() {
      return true;
    },
    renderUtilityModalContent() {},
    showToast() {},
    setUtilityActiveTab(nextTab) {
      if (context.state.utility.activeTab === 'loops' && nextTab !== 'loops') {
        context.state.utility.loopSpaceOwnerId = '';
      }
      context.state.utility.activeTab = nextTab;
      return nextTab;
    },
    escapeHtml(value) {
      return String(value);
    },
    getTrackFileType(item) {
      return String(item?.file_format || '');
    },
    getTrackFileName(item) {
      return String(item?.file_name || item?.filename || '');
    },
  };
  vm.createContext(context);
  context.buildCompactDataTable = vm.runInContext(
    `(() => { ${compactDataTableSource}; return buildCompactDataTable; })()`,
    context,
    { filename: compactDataTablePath },
  );
  vm.runInContext(alertComponentsSource, context, { filename: alertComponentsPath });
  context.window = context;
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/button-component.js'), 'utf8'), context);
  vm.runInContext(albumDetailsComponentsSource, context, { filename: albumDetailsComponentsPath });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { album, context, trackPath };
}

// Owner, 2026-12-06 (DUP-COUNT-01): ДДТ «Прекрасная Любовь» 2007 is a 15-track album folder plus 10 of its
// tracks loose in the artist folder. A save's updated album lists all 25 track rows; the card keeps the count
// the server's gallery card shows (the counted copy's), never a recount of the copies summed.
test('applyUpdatedAlbumsToCurrentView keeps the server copy count of an album with copies', () => {
  const context = loadHelpers();
  const track = (folder, number) => ({
    path: `N:/ДДТ/${folder}${String(number).padStart(2, '0')}.flac`, title: `Песня ${number}`, duration_seconds: 200,
  });
  const full = Array.from({ length: 15 }, (_, index) => track('2007 - Прекрасная любовь/', index + 1));
  const loose = [1, 2, 5, 6, 8, 10, 11, 12, 13, 15].map((number) => track('', number));
  const identity = { key: 'ддт::прекрасная любовь', name: 'Прекрасная Любовь', album_artist: 'ДДТ', year: 2007 };
  const card = { ...identity, preview_only: true, track_count_preview: 15, total_duration_seconds: 3000,
    total_duration_display: '50m 00s', has_duplicate_files: true };
  const group = { artist: 'ДДТ', albums: [card] };
  context.state.view = {
    ...context.state.view, selected_artist: 'ДДТ', artist_groups: [group], primary_artist_groups: [group],
    family_artist_groups: [],
  };
  const updated = { ...identity, preview_only: false, tracks: [...full, ...loose], track_count_preview: 25,
    has_duplicate_files: true, copy_track_count: 15, copy_total_duration_seconds: 3000,
    copy_total_duration_display: '50:00' };
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView([updated], {
    originalAlbum: { ...identity, preview_only: false, tracks: [...full, ...loose] },
    skipRender: true,
    tagEdits: { [full[2].path]: { title: 'Новое название' } },
  });

  const cards = context.state.view.primary_artist_groups.flatMap((item) => item.albums);
  assert.equal(cards.length, 1);
  assert.equal(cards[0].copy_track_count, 15, 'the card shows the counted copy, not 25 tracks');
  assert.equal(cards[0].copy_total_duration_display, '50:00');

  // A later save that breaks the copies says so (null): the card counts its own tracks again.
  context.applyUpdatedAlbumsToCurrentView([{ ...updated, tracks: full, track_count_preview: 15,
    has_duplicate_files: false, copy_track_count: null, copy_total_duration_seconds: null,
    copy_total_duration_display: null }], { skipRender: true });
  const [after] = context.state.view.primary_artist_groups.flatMap((item) => item.albums);
  assert.equal(after.copy_track_count, null);
  assert.equal(after.copy_total_duration_display, null, 'no stale copy duration outlives its copies');
});

test('applyUpdatedAlbumsToCurrentView removes a source album with no optimistic candidates', () => {
  const context = loadHelpers();
  const album = {
    key: 'mono::only album::2009',
    name: 'Only Album',
    album_artist: 'Mono',
    year: 2009,
    tracks: [{ path: 'C:\\Music\\Mono\\Only Album\\01 Only.flac' }],
  };
  const primaryGroup = { artist: 'Mono', albums: [album] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Mono',
    artist_groups: [primaryGroup],
    primary_artist_groups: [primaryGroup],
    family_artist_groups: [],
  };

  context.applyUpdatedAlbumsToCurrentView([], {
    originalAlbum: album,
    skipRender: true,
    tagEdits: { [album.tracks[0].path]: { album: '' } },
  });

  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.artist_groups)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.primary_artist_groups)), []);
  assert.equal(context.state.view.album_count, 0);
});

// FTC-TAGS-043's reload: mounting a view lays each finishing save over it (applyViewPayload's tail), and laying
// one commits the patched view. That commit is the laid view plus this save, so it never runs the overlay
// again: no save is laid twice or skipped, and the page never recurses until the stack overflows.
test('a view mount lays each finishing save exactly once, and committing a laid save never re-runs the overlay', () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\Mono\\Queued\\01 Queued.flac';
  const album = { key: 'mono::queued::2026', name: 'Queued', album_artist: 'Mono', year: 2026, tracks: [{ path: trackPath }] };
  const primaryGroup = { artist: 'Mono', albums: [album] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Mono',
    artist_groups: [primaryGroup],
    primary_artist_groups: [primaryGroup],
    family_artist_groups: [],
  };
  const stored = [{
    id: '8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a6b',
    payload: { confirmed: true, updates: { [trackPath]: { album: 'Finished' } } },
    album: { key: album.key, name: album.name, album_artist: 'Mono', year: 2026 },
    display_album: album,
    state: 'finishing',
    created_at: Date.now(),
  }];
  Object.assign(context, {
    getLocalStorageItem: (key, fallback) => (key === 'albumHaven.pendingTagEdits' ? JSON.stringify(stored) : fallback),
    setLocalStorageItem() {},
    setTimeout: () => 0,
    clearTimeout() {},
    addEventListener() {},
    dispatchEvent() {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    buildOptimisticUpdatedAlbumsFromEdits: (source, updates) => [{
      ...source, key: 'mono::finished::2026', name: Object.values(updates)[0].album,
      tracks: source.tracks.map((track) => ({ ...track, ...updates[track.path] })),
    }],
  });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'pending-tag-edits.js'), 'utf8'), context);
  const overlay = context.AlbumHavenPendingTagEdits.overlayCurrentView;
  const laidPerOverlay = [];
  // applyViewPayload's tail, as in response-state-helpers.js: a mount lays the open saves over the view
  // unless the caller says the view it commits is already laid.
  context.mergeViewPayload = (payload, options = {}) => {
    context.state.view = { ...context.state.view, ...payload };
    if (options.overlayPendingTagEdits !== false) laidPerOverlay.push(overlay());
    return context.state.view;
  };

  laidPerOverlay.push(overlay());

  assert.deepEqual(laidPerOverlay, [1], 'one overlay per mount, laying the one finishing save');
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.primary_artist_groups[0].albums.map((shown) => shown.name))),
    ['Finished'],
  );
  assert.equal(context.state.view.album_count, 1);
});

// 6.5 (11-24): two finishing saves on albums of the same view; one finishes. The other keeps showing ITS
// pending edit while that save's answer is applied, when the finished one's new view is mounted, and after
// a reload: a commit marked as already laid must never drop another album's overlay.
function loadTwoFinishingSaves({ storedIds }) {
  const context = loadHelpers();
  const albums = ['First', 'Second'].map((name) => ({
    key: `mono::${name.toLowerCase()}::2026`, name, album_artist: 'Mono', year: 2026,
    tracks: [{ path: `C:\\Music\\Mono\\${name}\\01 ${name}.flac` }],
  }));
  const mount = (shownAlbums) => {
    const group = { artist: 'Mono', albums: shownAlbums.map((album) => JSON.parse(JSON.stringify(album))) };
    context.state.view = { ...context.state.view, selected_artist: 'Mono', artist_groups: [group],
      primary_artist_groups: [group], family_artist_groups: [] };
  };
  const ids = { First: '8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a01', Second: '8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a02' };
  const stored = albums
    .filter((album) => storedIds.includes(album.name))
    .map((album) => ({
      id: ids[album.name],
      payload: { confirmed: true, updates: { [album.tracks[0].path]: { album: `${album.name} Renamed` } } },
      album: { key: album.key, name: album.name, album_artist: 'Mono', year: 2026 },
      display_album: album, state: 'finishing', created_at: Date.now(),
    }));
  Object.assign(context, {
    getLocalStorageItem: (key, fallback) => (key === 'albumHaven.pendingTagEdits' ? JSON.stringify(stored) : fallback),
    setLocalStorageItem() {},
    setTimeout: () => 0,
    clearTimeout() {},
    addEventListener() {},
    dispatchEvent() {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    buildOptimisticUpdatedAlbumsFromEdits: (source, updates) => [{
      ...source, key: `${source.key}::renamed`, name: Object.values(updates)[0].album,
      tracks: source.tracks.map((track) => ({ ...track, ...updates[track.path] })),
    }],
  });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'pending-tag-edits.js'), 'utf8'), context);
  const overlay = context.AlbumHavenPendingTagEdits.overlayCurrentView;
  // applyViewPayload's tail (response-state-helpers.js): a mount lays the open saves unless already laid.
  context.mergeViewPayload = (payload, options = {}) => {
    context.state.view = { ...context.state.view, ...payload };
    if (options.overlayPendingTagEdits !== false) overlay();
    return context.state.view;
  };
  const mountServerView = (shownAlbums) => { mount(shownAlbums); overlay(); };
  const shown = () => JSON.parse(JSON.stringify(
    context.state.view.primary_artist_groups.flatMap((group) => group.albums.map((album) => album.name)),
  )).sort();
  return { context, albums, ids, mountServerView, shown };
}

test('when one of two finishing saves in a view finishes, the other album keeps showing its pending edit', () => {
  const { context, albums, ids, mountServerView, shown } = loadTwoFinishingSaves({ storedIds: ['First', 'Second'] });
  const [first, second] = albums;
  mountServerView(albums);
  assert.deepEqual(shown(), ['First Renamed', 'Second Renamed'], 'both pending edits show after the mount');

  // The first save finishes: its answer is applied as an already laid commit.
  context.AlbumHavenPendingTagEdits.discard(ids.First);
  const finished = { ...first, key: 'mono::first renamed::2026', name: 'First Renamed' };
  const shownFirst = context.state.view.primary_artist_groups[0].albums.find((album) => album.name === 'First Renamed');
  context.applyUpdatedAlbumsToCurrentView([finished], { originalAlbum: shownFirst, skipRender: true,
    tagEdits: { [first.tracks[0].path]: { album: 'First Renamed' } } });
  assert.deepEqual(shown(), ['First Renamed', 'Second Renamed'], 'the other pending edit survives the finished save');

  // The library's next view holds the first save only: the second is laid over it again.
  mountServerView([finished, second]);
  assert.deepEqual(shown(), ['First Renamed', 'Second Renamed'], 'the other pending edit survives the next mount');
});

test('after a reload, the save still finishing shows its pending edit beside the one that finished', () => {
  const { albums, mountServerView, shown } = loadTwoFinishingSaves({ storedIds: ['Second'] });
  const [first, second] = albums;
  mountServerView([{ ...first, key: 'mono::first renamed::2026', name: 'First Renamed' }, second]);
  assert.deepEqual(shown(), ['First Renamed', 'Second Renamed']);
});

test('applyUpdatedAlbumsToCurrentView inserts an album restored from selected-artist loose tracks', () => {
  const context = loadHelpers();
  const existingAlbum = {
    key: 'folkstone::dreams',
    name: 'Dreams',
    album_artist: 'Folkstone',
    year: 2003,
    tracks: [{ path: 'C:\\Music\\Folkstone\\Dreams\\01 Track.flac' }],
  };
  const looseTrackPath = 'C:\\Music\\Folkstone\\ballad.mp3';
  const looseCollection = {
    key: 'folkstone::non-album',
    name: 'Non-album tracks',
    album_artist: 'Folkstone',
    tag_editor_collection: true,
    tracks: [{
      path: looseTrackPath,
      album: 'Folkstone',
      album_artist: 'Folkstone',
      exception_type: 'Non-album rarity',
    }],
  };
  const restoredAlbum = {
    key: 'folkstone::folkstone',
    name: 'Folkstone',
    album_artist: 'Folkstone',
    year: 2009,
    tracks: [{
      path: looseTrackPath,
      album: 'Folkstone',
      album_artist: 'Folkstone',
      exception_type: '',
    }],
  };
  const primaryGroup = { artist: 'Folkstone', albums: [existingAlbum] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Folkstone',
    artist_groups: [primaryGroup],
    primary_artist_groups: [primaryGroup],
    family_artist_groups: [],
  };

  context.applyUpdatedAlbumsToCurrentView([restoredAlbum], {
    originalAlbum: looseCollection,
    skipRender: true,
    tagEdits: { [looseTrackPath]: { exception_type: '' } },
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(
      context.state.view.primary_artist_groups[0].albums.map((album) => album.name),
    )),
    ['Dreams', 'Folkstone'],
  );
  assert.equal(context.state.view.album_count, 2);
});

test('applyUpdatedAlbumsToCurrentView keeps a restored album beside an existing Other album', () => {
  const context = loadHelpers();
  const restoredPath = 'X:\\SyntheticMusic\\Fictional Artist\\ballad.mp3';
  const otherPath = 'X:\\SyntheticMusic\\Fictional Artist\\second-track.mp3';
  const existingAlbum = {
    key: 'folkstone::dreams',
    name: 'Dreams',
    album_artist: 'Folkstone',
    year: 2003,
    tracks: [{ path: 'X:\\SyntheticMusic\\Fictional Artist\\Synthetic Album\\01 Track.mp3' }],
  };
  const otherAlbum = {
    key: 'folkstone::',
    name: 'Unknown Album',
    album_artist: 'Folkstone',
    year: 2009,
    tracks: [{ path: otherPath, album: 'Unknown Album', album_artist: 'Folkstone' }],
  };
  const looseCollection = {
    key: 'non-album-tracks::folkstone',
    name: '',
    album_artist: '',
    tag_editor_collection: true,
    tracks: [
      {
        path: restoredPath,
        album: 'Folkstone',
        album_artist: 'Folkstone',
        exception_type: 'Non-album rarity',
      },
      {
        path: otherPath,
        album: '',
        album_artist: 'Folkstone',
        exception_type: '',
      },
    ],
  };
  const restoredAlbum = {
    key: 'folkstone::folkstone',
    name: 'Folkstone',
    album_artist: 'Folkstone',
    year: 2009,
    tracks: [{ path: restoredPath, album: 'Folkstone', album_artist: 'Folkstone' }],
  };
  const finalizedOtherAlbum = {
    ...otherAlbum,
    tracks: [{ path: otherPath, album: 'Unknown Album', album_artist: 'Folkstone' }],
  };
  const primaryGroup = { artist: 'Folkstone', albums: [existingAlbum, otherAlbum] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Folkstone',
    artist_groups: [primaryGroup],
    primary_artist_groups: [primaryGroup],
    family_artist_groups: [],
  };

  context.applyUpdatedAlbumsToCurrentView(
    [restoredAlbum, finalizedOtherAlbum],
    {
      originalAlbum: looseCollection,
      skipRender: true,
      tagEdits: { [restoredPath]: { exception_type: '' } },
    },
  );

  assert.deepEqual(
    JSON.parse(JSON.stringify(
      context.state.view.primary_artist_groups[0].albums.map((album) => album.name),
    )),
    ['Dreams', 'Folkstone', 'Unknown Album'],
  );
  assert.equal(context.state.view.album_count, 3);
});

test('a credit move never makes the new artist family, and undoing it restores the album (FTC-TAGS-040, FTC-ARTIST-FAMILY-002)', () => {
  // A failed save undoes its optimistic credit move. The moved-to artist once stayed in related_artists,
  // so the selected artist's bar became a one-artist family and lost its "N albums" count.
  const context = loadHelpers();
  const path = 'D:\\Music\\Save Artist\\Twin Release\\01.mp3';
  const twin = {
    key: 'save artist::twin release',
    name: 'Twin Release',
    album_artist: 'Save Artist',
    year: 2020,
    tracks: [{ path, album: 'Twin Release', artist: 'Save Artist', album_artist: 'Save Artist' }],
  };
  const kept = { key: 'save artist::kept', name: 'Kept', album_artist: 'Save Artist', year: 2021,
    tracks: [{ path: 'D:\\Music\\Save Artist\\Kept\\01.mp3', album: 'Kept', artist: 'Save Artist', album_artist: 'Save Artist' }] };
  const group = { artist: 'Save Artist', artist_display: 'Save Artist', albums: [twin, kept] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Save Artist',
    selected_artist_family_display_mode: 'grouped',
    related_artists: ['Kept Relative'],
    primary_artist_groups: [group],
    family_artist_groups: [],
    artist_groups: [group],
  };
  const moved = {
    ...twin,
    key: 'save artist moved::twin release',
    album_artist: 'Save Artist moved',
    tracks: [{ ...twin.tracks[0], artist: 'Save Artist moved', album_artist: 'Save Artist moved' }],
  };
  context.applyUpdatedAlbumsToCurrentView([moved], {
    originalAlbum: twin,
    skipRender: true,
    tagEdits: { [path]: { artist: 'Save Artist moved', album_artist: 'Save Artist moved' } },
  });
  assert.deepEqual([...context.state.view.related_artists], ['Kept Relative']);
  assert.deepEqual([...context.state.view.artist_groups].map((shown) => [shown.artist, shown.albums.map(({ name }) => name).join()]),
    [['Save Artist', 'Kept']], 'the album left with its artist');

  context.applyUpdatedAlbumsToCurrentView([twin], {
    originalAlbum: twin,
    skipRender: true,
    tagEdits: { [path]: { artist: 'Save Artist', album_artist: 'Save Artist' } },
  });
  assert.deepEqual([...context.state.view.related_artists], ['Kept Relative']);
  assert.deepEqual(
    context.state.view.primary_artist_groups.map((primary) => primary.albums.length),
    [2],
  );
});

test('applyUpdatedAlbumsToCurrentView preserves chronological selected-artist family display', () => {
  const context = loadHelpers();
  const monoAlbum = {
    key: 'mono-1',
    name: 'Hymn to the Immortal Wind',
    album_artist: 'Mono',
    year: 2009,
    release_date: '2009-03-24',
    tracks: [{ path: 'C:\\Music\\Mono\\Hymn\\01 Track.flac' }],
  };
  const wegAlbum = {
    key: 'weg-1',
    name: 'Palmless Prayer / Mass Murder Refrain',
    album_artist: 'World\'s End Girlfriend',
    year: 2006,
    release_date: '2006-01-01',
    tracks: [{ path: 'C:\\Music\\Worlds End Girlfriend\\Palmless\\01 Track.flac' }],
  };

  context.state.view.primary_artist_groups = [{
    artist: 'Mono',
    albums: [monoAlbum],
  }];
  context.state.view.family_artist_groups = [{
    artist: 'World\'s End Girlfriend',
    albums: [wegAlbum],
  }];
  context.state.view.artist_groups = [{
    artist: 'Chronological',
    artist_display: 'Chronological',
    albums: [wegAlbum, monoAlbum],
  }];

  context.applyUpdatedAlbumsToCurrentView([{
    ...monoAlbum,
    name: 'Hymn to the Immortal Wind (Updated)',
  }], { skipRender: true });

  assert.deepEqual(JSON.parse(JSON.stringify(context.lastMergedPayload.primary_artist_groups)), [{
    artist: 'Mono',
    artist_display: 'Mono',
    albums: [{
      key: 'mono-1',
      name: 'Hymn to the Immortal Wind (Updated)',
      album_artist: 'Mono',
      year: 2009,
      release_date: '2009-03-24',
      tracks: [{ path: 'C:\\Music\\Mono\\Hymn\\01 Track.flac' }],
    }],
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(context.lastMergedPayload.family_artist_groups)), [{
    artist: 'World\'s End Girlfriend',
    artist_display: 'World\'s End Girlfriend',
    albums: [wegAlbum],
  }]);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.lastMergedPayload.related_artists)),
    ['World\'s End Girlfriend'],
  );
  assert.deepEqual(JSON.parse(JSON.stringify(context.lastMergedPayload.artist_groups)), [{
    artist: 'Chronological',
    artist_display: 'Chronological',
    albums: [
      wegAlbum,
      {
        key: 'mono-1',
        name: 'Hymn to the Immortal Wind (Updated)',
        album_artist: 'Mono',
        year: 2009,
        release_date: '2009-03-24',
        tracks: [{ path: 'C:\\Music\\Mono\\Hymn\\01 Track.flac' }],
      },
    ],
  }]);
  assert.equal(context.lastMergedPayload.artist_count, 2);
  assert.equal(context.lastMergedPayload.album_count, 2);
});

test('applyUpdatedAlbumsToCurrentView keeps unknown-year chronological albums after dated albums', () => {
  const context = loadHelpers();
  const unknownYearAlbum = {
    key: 'unknown-year',
    name: 'Unknown Year',
    album_artist: 'Mono',
    year: null,
    release_date: '',
    tracks: [{ path: 'C:\\Music\\Mono\\Unknown\\01 Track.flac' }],
  };
  const datedAlbum = {
    key: 'dated',
    name: 'Dated Album',
    album_artist: 'World\'s End Girlfriend',
    year: 2006,
    release_date: '',
    tracks: [{ path: 'C:\\Music\\Worlds End Girlfriend\\Dated\\01 Track.flac' }],
  };

  context.state.view.primary_artist_groups = [{
    artist: 'Mono',
    albums: [unknownYearAlbum],
  }];
  context.state.view.family_artist_groups = [{
    artist: 'World\'s End Girlfriend',
    albums: [datedAlbum],
  }];
  context.state.view.artist_groups = [{
    artist: 'Chronological',
    artist_display: 'Chronological',
    albums: [datedAlbum, unknownYearAlbum],
  }];

  context.applyUpdatedAlbumsToCurrentView([{
    ...unknownYearAlbum,
    name: 'Unknown Year (Updated)',
  }], { skipRender: true });

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.lastMergedPayload.artist_groups[0].albums.map((album) => album.key))),
    ['dated', 'unknown-year'],
  );
});

test('applyUpdatedAlbumsToCurrentView preserves mounted artist groups when raw credits differ from the group artist', () => {
  const context = loadHelpers();
  const earlyAlbum = {
    key: 'ддт::я получил эту роль::1985',
    name: 'Я получил эту роль',
    album_artist: 'Юрий Шевчук',
    year: 1985,
    tracks: [{ path: 'D:\\Music\\ДДТ\\Я получил эту роль\\01 Early.flac' }],
  };
  const publicationAlbum = {
    key: 'ддт::публикация::1987',
    name: 'Публикация',
    album_artist: 'ДДТ / Юрий Шевчук',
    year: 1987,
    tracks: [{ path: 'D:\\Music\\ДДТ\\Публикация\\01 Publication.flac' }],
  };
  const movedPath = 'D:\\Music\\ДДТ\\Студийные записи\\01 Moved.flac';
  const siblingPath = 'D:\\Music\\ДДТ\\Студийные записи\\02 Sibling.flac';
  const originalAlbum = {
    key: 'ддт::студийные записи::1988',
    name: 'Студийные записи',
    album_artist: 'Юрий Шевчук / ДДТ',
    year: 1988,
    tracks: [
      { path: movedPath, album: 'Студийные записи', album_artist: 'Юрий Шевчук / ДДТ' },
      { path: siblingPath, album: 'Студийные записи', album_artist: 'Юрий Шевчук / ДДТ' },
    ],
  };
  const laterAlbum = {
    key: 'ддт::актер весна::1992',
    name: 'Актриса Весна',
    album_artist: 'ДДТ',
    year: 1992,
    tracks: [{ path: 'D:\\Music\\ДДТ\\Актриса Весна\\01 Later.flac' }],
  };
  const familyFirst = {
    key: 'юрий-шевчук::сольный первый::2008',
    name: 'Сольный первый',
    album_artist: 'Юрий Шевчук',
    year: 2008,
    tracks: [{ path: 'D:\\Music\\Юрий Шевчук\\Сольный первый\\01 First.flac' }],
  };
  const familySecond = {
    key: 'юрий-шевчук::сольный второй::2010',
    name: 'Сольный второй',
    album_artist: 'Юрий Шевчук',
    year: 2010,
    tracks: [{ path: 'D:\\Music\\Юрий Шевчук\\Сольный второй\\01 Second.flac' }],
  };
  const primaryGroup = {
    artist: 'ДДТ',
    artist_display: 'ДДТ',
    albums: [earlyAlbum, publicationAlbum, originalAlbum, laterAlbum],
  };
  const unrelatedFamilyGroup = {
    artist: 'Юрий Шевчук',
    artist_display: 'Юрий Шевчук',
    albums: [familyFirst, familySecond],
  };
  context.state.view.selected_artist = 'ДДТ';
  context.state.view.selected_artist_family_display_mode = 'grouped';
  context.state.view.related_artists = ['Юрий Шевчук'];
  context.state.view.primary_artist_groups = [primaryGroup];
  context.state.view.family_artist_groups = [unrelatedFamilyGroup];
  context.state.view.artist_groups = [primaryGroup, unrelatedFamilyGroup];

  const finalizedSource = {
    ...originalAlbum,
    tracks: [originalAlbum.tracks[1]],
  };
  const finalizedSuffix = {
    key: 'ддт::студийные записи2::1988',
    name: 'Студийные записи2',
    album_artist: 'Юрий Шевчук',
    year: 1988,
    tracks: [{
      ...originalAlbum.tracks[0],
      album: 'Студийные записи2',
    }],
  };

  context.applyUpdatedAlbumsToCurrentView(
    [finalizedSource, finalizedSuffix],
    { originalAlbum, skipRender: true },
  );

  const groups = JSON.parse(JSON.stringify(context.lastMergedPayload.artist_groups));
  assert.deepEqual(
    groups.map((group) => group.artist),
    ['ДДТ', 'Юрий Шевчук'],
    'raw and composite card credits must not synthesize new gallery artist groups',
  );
  assert.deepEqual(
    groups[0].albums.map((album) => album.key),
    [
      earlyAlbum.key,
      publicationAlbum.key,
      finalizedSource.key,
      finalizedSuffix.key,
      laterAlbum.key,
    ],
    'the split cards must replace the source in chronological order inside its mounted group',
  );
  assert.deepEqual(
    groups[1].albums.map((album) => album.key),
    [familyFirst.key, familySecond.key],
    'an unrelated family group must retain its membership and order',
  );
  assert.equal(context.lastMergedPayload.primary_artist_groups.length, 1);
  assert.equal(context.lastMergedPayload.primary_artist_groups[0].artist, 'ДДТ');
  assert.equal(context.lastMergedPayload.primary_artist_groups[0].albums.length, 5);
  assert.deepEqual(
    context.lastMergedPayload.family_artist_groups.map((group) => group.artist),
    ['Юрий Шевчук'],
  );
});

test('applyUpdatedAlbumsToCurrentView normalizes an explicitly blank album artist destination', () => {
  const context = loadHelpers();
  const movedPath = 'D:\\Music\\Artist\\Source\\01 Moved.flac';
  const sourcePath = 'D:\\Music\\Artist\\Source\\02 Source.flac';
  const originalAlbum = {
    key: 'artist::source::2000',
    name: 'Source',
    album_artist: 'Artist',
    year: 2000,
    tracks: [
      { path: movedPath, album: 'Source', album_artist: 'Artist' },
      { path: sourcePath, album: 'Source', album_artist: 'Artist' },
    ],
  };
  const sourceGroup = { artist: 'Artist', albums: [originalAlbum] };
  // The whole Gallery: on the artist's own page a split to another Album Artist waits for the server's family.
  context.state.view.selected_artist = '';
  context.state.view.artist_groups = [sourceGroup];

  context.applyUpdatedAlbumsToCurrentView([
    { ...originalAlbum, tracks: [originalAlbum.tracks[1]] },
    {
      key: 'unknown::destination::2000',
      name: 'Destination',
      album_artist: '',
      year: 2000,
      tracks: [{ ...originalAlbum.tracks[0], album: 'Destination', album_artist: '' }],
    },
  ], {
    originalAlbum,
    skipRender: true,
    tagEdits: { [movedPath]: { album: 'Destination', album_artist: '' } },
  });

  assert.deepEqual(context.state.view.artist_groups.map((group) => group.artist).sort(), ['Artist', 'Unknown Artist']);
});

test('applyUpdatedAlbumsToCurrentView keeps every candidate when no semantic groups are mounted', () => {
  const context = loadHelpers();
  const movedPath = 'D:\\Music\\Artist\\Source\\01 Moved.flac';
  const sourcePath = 'D:\\Music\\Artist\\Source\\02 Source.flac';
  const originalAlbum = {
    key: 'artist::source::2000',
    name: 'Source',
    album_artist: 'Artist',
    year: 2000,
    tracks: [
      { path: movedPath, album: 'Source', album_artist: 'Artist' },
      { path: sourcePath, album: 'Source', album_artist: 'Artist' },
    ],
  };
  context.state.view.selected_artist = '';
  context.state.view.artist_groups = [];

  context.applyUpdatedAlbumsToCurrentView([
    { ...originalAlbum, tracks: [originalAlbum.tracks[1]] },
    {
      key: 'target::destination::2000',
      name: 'Destination',
      album_artist: 'Target',
      year: 2000,
      tracks: [{ ...originalAlbum.tracks[0], album: 'Destination', album_artist: 'Target' }],
    },
  ], {
    originalAlbum,
    skipRender: true,
    tagEdits: { [movedPath]: { album: 'Destination', album_artist: 'Target' } },
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(
      context.state.view.artist_groups
        .flatMap((group) => group.albums.map((album) => album.name))
        .sort(),
    )),
    ['Destination', 'Source'],
  );
});

test('applyUpdatedAlbumsToCurrentView replaces a trackless preview by its stable album alias', () => {
  const context = loadHelpers();
  const previewAlbum = {
    key: 'preview-sparse-album',
    album_ref: 'stable-sparse-album',
    name: 'Sparse Album',
    album_artist: 'Rarity Artist',
    year: 2000,
  };
  const hydratedOriginalAlbum = {
    ...previewAlbum,
    tracks: [{ path: 'D:\\Synthetic Music\\Rarity Artist\\Sparse Album\\01 Track.mp3' }],
  };
  const hydratedAlbum = {
    key: 'hydrated-sparse-album',
    album_ref: 'stable-sparse-album',
    name: 'Sparse Album',
    album_artist: 'Rarity Artist',
    year: 2000,
    tracks: [{ path: 'D:\\Synthetic Music\\Rarity Artist\\Sparse Album\\01 Track.mp3' }],
  };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'Rarity Artist',
    albums: [previewAlbum],
  }];
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(
    [hydratedAlbum],
    { originalAlbum: hydratedOriginalAlbum, skipRender: true },
  );

  assert.equal(context.lastMergedPayload.album_count, 1);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.lastMergedPayload.artist_groups[0].albums)),
    [hydratedAlbum],
  );
});

test('a merge into a compact card keeps its own duration and adds only the moved tracks', () => {
  const context = loadHelpers();
  // Sandbox2, 2026-11-15: ДДТ – Ремиксы2 (5 tracks, 16:56) merged back into a compact Ремиксы card (6 tracks, 32:00).
  const visible = {
    key: 'ддт::ремиксы::year::2000', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, preview_only: true,
    track_count_preview: 6, total_duration_seconds: 1920, total_duration_display: '32m 00s',
  };
  const moved = Array.from({ length: 5 }, (_, index) => ({ path: `N:/DDT/Remixes/0${index + 1}.mp3`, duration_seconds: index === 0 ? 204 : 203 }));
  const candidate = { key: 'ддт::ремиксы', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: moved };
  const merged = context.mergeVisibleAlbumWithOptimisticCandidate(visible, candidate);
  assert.equal(merged.track_count_preview, 11);
  assert.equal(merged.total_duration_seconds, 1920 + 1016, 'the card shows the whole merged album, not only the moved tracks');
});

test('applyUpdatedAlbumsToCurrentView replaces a trackless source preview during destination-to-source merge', () => {
  const context = loadHelpers();
  const sourcePreview = {
    key: 'source',
    name: 'Same Name',
    album_artist: 'Rarity Artist',
    year: 2000,
    preview_only: true,
  };
  const destinationPreview = {
    key: 'dest',
    name: 'Changed Name',
    album_artist: 'Rarity Artist',
    year: 2000,
    preview_only: true,
  };
  const originalDestinationAlbum = {
    ...destinationPreview,
    tracks: [{
      path: 'D:\\Synthetic Music\\Rarity Artist\\Same Name\\02 Moved Track.mp3',
      title: 'Moved Track',
    }],
  };
  const hydratedSource = {
    ...sourcePreview,
    preview_only: false,
    tracks: [{
      path: 'D:\\Synthetic Music\\Rarity Artist\\Same Name\\01 Source Track.mp3',
      title: 'Source Track',
    }, {
      path: 'D:\\Synthetic Music\\Rarity Artist\\Same Name\\02 Moved Track.mp3',
      title: 'Moved Track',
    }],
  };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'Rarity Artist',
    albums: [sourcePreview, destinationPreview],
  }];
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(
    [hydratedSource],
    { originalAlbum: originalDestinationAlbum, skipRender: true },
  );

  assert.equal(context.lastMergedPayload.album_count, 1);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.lastMergedPayload.artist_groups[0].albums)),
    [hydratedSource],
  );
});

test('albumsShareTrackPath matches an explicit track_paths-only album', () => {
  const context = loadHelpers();
  const sharedPath = 'D:\\Synthetic Music\\Rarity Artist\\Same Name\\01 Source Track.mp3';

  assert.equal(context.albumsShareTrackPath(
    { track_paths: [sharedPath] },
    new Set([sharedPath]),
  ), true);
});

test('findVisibleAlbumByTrackPaths prefers a duplicate projection with album preference data', () => {
  const context = loadHelpers();
  const sharedPath = 'D:\\Synthetic Music\\Rarity Artist\\Duplicate\\01 Source Track.mp3';
  const preferenceEmptyProjection = {
    key: 'duplicate-empty',
    track_paths: [sharedPath],
    album_preference: { rating: null, can_edit: true },
  };
  const legacyRatedProjection = {
    key: 'duplicate-legacy-rated',
    track_paths: [sharedPath],
    album_preference: null,
    album_rating: 7,
  };
  const preferenceOwningProjection = {
    key: 'duplicate-rated',
    track_paths: [sharedPath],
    album_preference: { rating: 8, loved: true },
  };
  context.flattenVisibleAlbums = () => [
    preferenceEmptyProjection,
    legacyRatedProjection,
    preferenceOwningProjection,
  ];

  assert.strictEqual(
    context.findVisibleAlbumByTrackPaths(new Set([sharedPath])),
    preferenceOwningProjection,
  );

  context.flattenVisibleAlbums = () => [
    preferenceEmptyProjection,
    legacyRatedProjection,
  ];
  assert.strictEqual(
    context.findVisibleAlbumByTrackPaths(new Set([sharedPath])),
    legacyRatedProjection,
    'a valid legacy rating must beat generic preference metadata when no display preference rating exists',
  );

  const secondPreferenceEmptyProjection = {
    key: 'duplicate-empty-second',
    track_paths: [sharedPath],
    album_preference: null,
  };
  context.flattenVisibleAlbums = () => [
    preferenceEmptyProjection,
    secondPreferenceEmptyProjection,
  ];
  assert.strictEqual(
    context.findVisibleAlbumByTrackPaths(new Set([sharedPath])),
    preferenceEmptyProjection,
    'the lookup must retain first-match behavior when duplicate projections have no preference data',
  );
});

test('findVisibleAlbumByTrackPaths fills missing cover authority from duplicate projections', () => {
  const context = loadHelpers();
  const sharedPath = 'D:\\Synthetic Music\\Rarity Artist\\Duplicate\\01 Source Track.mp3';
  context.flattenVisibleAlbums = () => [{
    key: 'preferred',
    track_paths: [sharedPath],
    album_preference: { rating: 8 },
    cover_ref: null,
  }, {
    key: 'covered',
    track_paths: [sharedPath],
    cover_ref: 'D:\\Synthetic Music\\Rarity Artist\\Duplicate\\cover.png',
  }];

  const album = context.findVisibleAlbumByTrackPaths(new Set([sharedPath]));

  assert.equal(album.key, 'preferred');
  assert.equal(
    album.cover_ref,
    'D:\\Synthetic Music\\Rarity Artist\\Duplicate\\cover.png',
  );
});

test('applyUpdatedAlbumsToCurrentView merges a second moved track into the stable visible destination', () => {
  const context = loadHelpers();
  const firstMovedTrack = {
    path: 'D:\\Synthetic Music\\Rarity Artist\\Split\\01 First Moved.mp3',
    title: 'First Moved',
  };
  const secondMovedTrack = {
    path: 'D:\\Synthetic Music\\Rarity Artist\\Split\\02 Second Moved.mp3',
    title: 'Second Moved',
  };
  const sourceSiblings = [{
    path: 'D:\\Synthetic Music\\Rarity Artist\\Split\\03 Source Sibling.mp3',
    title: 'Source Sibling',
  }, {
    path: 'D:\\Synthetic Music\\Rarity Artist\\Split\\04 Final Sibling.mp3',
    title: 'Final Sibling',
  }];
  const visibleSource = {
    key: 'rarity artist::selected track split fixture',
    album_ref: 'stable-source-ref',
    name: 'Selected Track Split Fixture',
    album_artist: 'Rarity Artist',
    year: 2026,
    tracks: [secondMovedTrack, ...sourceSiblings],
  };
  const visibleDestination = {
    key: 'stable-destination-key',
    album_ref: 'stable-destination-ref',
    name: 'Selected Track Split Result',
    album_artist: 'Rarity Artist',
    year: 2026,
    edition: 'Stable Destination Edition',
    release_date: '2026-07-22',
    genres: ['Progressive Rock'],
    label: 'Fixture Records',
    cover_ref: 'D:\\Synthetic Music\\Rarity Artist\\Split\\folder.jpg',
    remote_cover_url: 'https://covers.example/stable-destination.jpg',
    remote_cover_thumbnail_url: 'https://covers.example/stable-destination-thumb.jpg',
    tracks: [firstMovedTrack],
  };
  const optimisticSource = {
    ...visibleSource,
    key: 'rarity artist::selected track split fixture::::2026',
    tracks: sourceSiblings,
  };
  const optimisticDestination = {
    key: 'logical:rarity-artist:selected-track-split-result:2026',
    name: visibleDestination.name,
    album_artist: visibleDestination.album_artist,
    year: visibleDestination.year,
    tracks: [secondMovedTrack],
  };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'Rarity Artist',
    albums: [visibleSource, visibleDestination],
  }];
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(
    [optimisticSource, optimisticDestination],
    { originalAlbum: visibleSource, skipRender: true },
  );

  const mergedAlbums = JSON.parse(JSON.stringify(
    context.lastMergedPayload.artist_groups[0].albums,
  ));
  const mergedSources = mergedAlbums.filter((album) => (
    album.name === visibleSource.name && album.year === visibleSource.year
  ));
  const mergedDestinations = mergedAlbums.filter((album) => (
    album.name === visibleDestination.name && album.year === visibleDestination.year
  ));
  assert.equal(context.lastMergedPayload.album_count, 2);
  assert.deepEqual(mergedSources, [{
    ...optimisticSource,
    key: visibleSource.key,
  }]);
  assert.equal(mergedDestinations.length, 1);
  assert.deepEqual(mergedDestinations[0], {
    ...visibleDestination,
    tracks: [firstMovedTrack, secondMovedTrack],
  });
});

test('applyUpdatedAlbumsToCurrentView keeps mounted covers when finalized split payloads omit them', () => {
  const context = loadHelpers();
  const sourcePath = 'D:\\Music\\Artist\\Album\\02 Source.mp3';
  const destinationPath = 'D:\\Music\\Artist\\Album\\01 Destination.mp3';
  const coverRef = 'D:\\Music\\Artist\\Album\\cover.png';
  const remoteCoverUrl = 'https://covers.example/album.jpg';
  const visibleSource = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    year: 2000,
    cover_ref: coverRef,
    remote_cover_url: remoteCoverUrl,
    tracks: [{ path: sourcePath }],
  };
  const visibleDestination = {
    key: 'artist::album renamed::2000',
    name: 'Album Renamed',
    album_artist: 'Artist',
    year: 2000,
    cover_ref: coverRef,
    remote_cover_url: remoteCoverUrl,
    tracks: [{ path: destinationPath }],
  };
  const finalized = [visibleSource, visibleDestination].map((album) => ({
    ...album,
    cover_ref: null,
    remote_cover_url: null,
  }));
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'Artist',
    albums: [visibleSource, visibleDestination],
  }];
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(finalized, {
    originalAlbum: visibleSource,
    skipRender: true,
  });

  for (const album of context.lastMergedPayload.artist_groups[0].albums) {
    assert.equal(album.cover_ref, coverRef);
    assert.equal(album.remote_cover_url, remoteCoverUrl);
  }
});

test('applyUpdatedAlbumsToCurrentView keeps covers through consecutive selected-artist splits', () => {
  const context = loadHelpers();
  const coverRef = 'D:\\Music\\Artist\\Album\\cover.png';
  const coverPreviewUrl = '/cover/opaque?size=480&v=revision';
  const remoteCoverUrl = 'https://covers.example/album.jpg';
  const albums = [
    ['artist::source::2000', 'Source', '03 Source.mp3'],
    ['artist::split-a::2000', 'Split A', '01 Split A.mp3'],
    ['artist::split-b::2000', 'Split B', '02 Split B.mp3'],
  ].map(([key, name, fileName]) => ({
    key,
    album_ref: key,
    name,
    album_artist: 'Artist',
    year: 2000,
    tracks: [{ path: `D:\\Music\\Artist\\Album\\${fileName}` }],
  }));
  const coveredAlbums = albums.map((album) => ({
    ...album,
    cover_ref: coverRef,
    cover_preview_url: coverPreviewUrl,
    remote_cover_url: remoteCoverUrl,
  }));
  const finalizedAlbums = albums.map((album) => ({
    ...album,
    cover_ref: null,
    cover_preview_url: null,
    remote_cover_url: null,
  }));
  context.state.view.selected_artist = 'Artist';
  context.state.view.primary_artist_groups = [{ artist: 'Artist', albums }];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{ artist: 'Artist', albums: coveredAlbums }];
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(finalizedAlbums, {
    originalAlbum: albums[0],
    skipRender: true,
  });

  for (const album of context.lastMergedPayload.primary_artist_groups[0].albums) {
    assert.equal(album.cover_ref, coverRef);
    assert.equal(album.cover_preview_url, coverPreviewUrl);
    assert.equal(album.remote_cover_url, remoteCoverUrl);
  }
});

test('applyUpdatedAlbumsToCurrentView merges disjoint tracks for the same visible runtime album identity', () => {
  const context = loadHelpers();
  const firstTrack = {
    path: 'D:\\Synthetic Music\\Rarity Artist\\Merged\\01 Existing.mp3',
    title: 'Existing',
    duration_seconds: 61,
  };
  const incomingTrack = {
    path: 'D:\\Synthetic Music\\Rarity Artist\\Merged\\02 Incoming.mp3',
    title: 'Incoming',
    duration_seconds: 79,
  };
  const visibleDestination = {
    key: 'stable-destination-key',
    album_ref: 'stable-destination-ref',
    name: 'Merged Destination',
    album_artist: 'Rarity Artist',
    year: 2026,
    track_count_preview: 1,
    total_duration_seconds: 61,
    total_duration_display: '1:01',
    tracks: [firstTrack],
  };
  const optimisticDestination = {
    ...visibleDestination,
    track_count_preview: 1,
    total_duration_seconds: 79,
    total_duration_display: '1:19',
    tracks: [incomingTrack],
  };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'Rarity Artist',
    albums: [visibleDestination],
  }];
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.formatAlbumDuration = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;

  context.applyUpdatedAlbumsToCurrentView(
    [optimisticDestination],
    { originalAlbum: visibleDestination, skipRender: true },
  );

  const [publishedAlbum] = JSON.parse(JSON.stringify(
    context.lastMergedPayload.artist_groups[0].albums,
  ));
  assert.equal(context.lastMergedPayload.album_count, 1);
  assert.deepEqual(publishedAlbum.tracks, [firstTrack, incomingTrack]);
  assert.equal(publishedAlbum.track_count_preview, 2);
  assert.equal(publishedAlbum.total_duration_seconds, 140);
  assert.equal(publishedAlbum.total_duration_display, '2m 20s');
});

test('applyUpdatedAlbumsToCurrentView replaces a compact source projection with full canonical membership', () => {
  const context = loadHelpers();
  const compactPaths = Array.from({ length: 15 }, (_value, index) => (
    `D:\\Synthetic Music\\DDT\\Stale Preview\\${String(index + 1).padStart(2, '0')}.mp3`
  ));
  const canonicalTracks = Array.from({ length: 14 }, (_value, index) => ({
    path: `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 1).padStart(2, '0')}.mp3`,
    title: `Canonical Track ${index + 1}`,
  }));
  const visibleCompactSource = {
    key: 'stable-studio-source-key',
    album_ref: 'stable-studio-source-ref',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 1999,
    preview_only: true,
    track_count_preview: 15,
    track_paths: compactPaths,
    tracks: [],
  };
  const incomingCanonicalSource = {
    ...visibleCompactSource,
    preview_only: false,
    track_count_preview: 14,
    track_paths: canonicalTracks.map((track) => track.path),
    tracks: canonicalTracks,
  };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'DDT',
    albums: [visibleCompactSource],
  }];
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(
    [incomingCanonicalSource],
    { originalAlbum: visibleCompactSource, skipRender: true },
  );

  const [publishedAlbum] = JSON.parse(JSON.stringify(
    context.lastMergedPayload.artist_groups[0].albums,
  ));
  assert.equal(publishedAlbum.key, visibleCompactSource.key);
  assert.equal(publishedAlbum.album_ref, visibleCompactSource.album_ref);
  assert.equal(publishedAlbum.preview_only, false);
  assert.equal(publishedAlbum.track_count_preview, 14);
  assert.deepEqual(publishedAlbum.track_paths, incomingCanonicalSource.track_paths);
  assert.deepEqual(publishedAlbum.tracks, canonicalTracks);
});

test('applyUpdatedAlbumsToCurrentView preserves compact destination membership during a one-track structural restore', () => {
  const context = loadHelpers();
  const restoredPath = 'D:\\Synthetic Music\\DDT\\Studio Records\\14 Studio Track.mp3';
  const canonicalPreviewDestination = {
    key: 'canonical-studio-records',
    album_ref: 'canonical-studio-records',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 2026,
    preview_only: true,
    tracks: [],
    track_paths: [],
    track_count_preview: 13,
  };
  const oneTrackStructuralDestination = {
    ...canonicalPreviewDestination,
    preview_only: false,
    tracks: [{ path: restoredPath, title: 'Studio Track 14' }],
    track_paths: [restoredPath],
    track_count_preview: 1,
  };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'DDT',
    albums: [canonicalPreviewDestination],
  }];
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(
    [oneTrackStructuralDestination],
    { skipRender: true },
  );

  const [publishedAlbum] = JSON.parse(JSON.stringify(
    context.lastMergedPayload.artist_groups[0].albums,
  ));
  assert.equal(publishedAlbum.preview_only, true);
  assert.equal(publishedAlbum.track_count_preview, 14);
  assert.deepEqual(publishedAlbum.track_paths, [restoredPath]);
  assert.deepEqual(publishedAlbum.tracks, [oneTrackStructuralDestination.tracks[0]]);
  assert.ok(
    publishedAlbum.tracks.length < publishedAlbum.track_count_preview,
    'partial representative tracks must not claim that the compact release is fully hydrated',
  );
});

test('canonical optimistic album duration formatting matches server card payloads', () => {
  const context = loadHelpers();

  assert.equal(context.formatCanonicalAlbumDuration(140), '2m 20s');
  assert.equal(context.formatCanonicalAlbumDuration(3661), '1h 1m');
});

test('finalized compact albums preserve canonical gallery preview track counts', () => {
  const context = loadHelpers();
  const canonicalAlbum = {
    key: 'compact-preview-album',
    album_ref: 'compact-preview-album-ref',
    name: 'Compact Preview Album',
    album_artist: 'Preview Artist',
    year: 2000,
    preview_only: true,
    tracks: [],
    track_count_preview: 10,
  };
  const finalizedAlbum = {
    key: canonicalAlbum.key,
    album_ref: canonicalAlbum.album_ref,
    name: canonicalAlbum.name,
    album_artist: canonicalAlbum.album_artist,
    year: canonicalAlbum.year,
    preview_only: true,
    tracks: [],
  };

  const [enrichedAlbum] = context.enrichFinalizedAlbumsWithCanonicalVisibleProjections(
    [finalizedAlbum],
    [canonicalAlbum],
  );

  assert.equal(enrichedAlbum.track_count_preview, 10);
});

test('compact canonical enrichment preserves finalized modal membership while adopting canonical identity', () => {
  const context = loadHelpers();
  const finalizedTracks = Array.from({ length: 13 }, (_, index) => ({
    path: `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 1).padStart(2, '0')}.mp3`,
    title: `Studio Track ${index + 1}`,
  }));
  const finalizedAlbum = {
    key: 'canonical-studio-source',
    album_ref: 'canonical-studio-source',
    request_key: 'save-task-studio-source',
    identity_key: 'save-task-studio-source',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 1999,
    preview_only: false,
    track_count_preview: 13,
    tracks: finalizedTracks,
  };
  const canonicalCompactAlbum = {
    key: 'canonical-studio-source',
    album_ref: 'canonical-studio-source',
    request_key: 'postgres-studio-source',
    identity_key: 'postgres-studio-source',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 1999,
    edition: 'Original',
    cover_ref: 'D:\\Synthetic Music\\DDT\\Studio Records\\cover.jpg',
    preview_only: true,
    track_count_preview: 13,
    tracks: [],
  };

  const [enrichedAlbum] = context.enrichFinalizedAlbumsWithCanonicalVisibleProjections(
    [finalizedAlbum],
    [canonicalCompactAlbum],
  );

  assert.equal(enrichedAlbum.key, 'canonical-studio-source');
  assert.equal(enrichedAlbum.request_key, 'postgres-studio-source');
  assert.equal(enrichedAlbum.identity_key, 'postgres-studio-source');
  assert.equal(enrichedAlbum.edition, 'Original');
  assert.equal(enrichedAlbum.cover_ref, canonicalCompactAlbum.cover_ref);
  assert.equal(enrichedAlbum.preview_only, false);
  assert.equal(enrichedAlbum.track_count_preview, 13);
  assert.deepEqual(
    Array.from(enrichedAlbum.tracks, (track) => track.path),
    finalizedTracks.map((track) => track.path),
  );
});

test('compact finalized album restores hydrated modal tracks from its optimistic membership', () => {
  const context = loadHelpers();
  const siblingTrack = {
    path: 'D:\\Synthetic Music\\Rarity Artist\\Album\\02 Sibling.mp3',
    title: 'Sibling',
    duration_seconds: 4,
  };
  const finalizedAlbum = {
    key: 'canonical-rarity-album',
    request_key: 'canonical-rarity-request',
    identity_key: 'canonical-rarity-identity',
    name: 'Album',
    album_artist: 'Rarity Artist',
    year: 2026,
    preview_only: true,
    track_paths: [siblingTrack.path],
    track_count_preview: 1,
    total_duration_seconds: 4,
    tracks: [],
  };
  const optimisticAlbum = {
    name: finalizedAlbum.name,
    album_artist: finalizedAlbum.album_artist,
    year: finalizedAlbum.year,
    tracks: [siblingTrack],
  };

  const [modalAlbum] = context.enrichFinalizedAlbumsWithOptimisticModalTracks(
    [finalizedAlbum],
    [optimisticAlbum],
  );

  assert.equal(modalAlbum.request_key, finalizedAlbum.request_key);
  assert.equal(modalAlbum.identity_key, finalizedAlbum.identity_key);
  assert.equal(modalAlbum.preview_only, false);
  assert.deepEqual(Array.from(modalAlbum.tracks), [siblingTrack]);
});

test('applyUpdatedAlbumsToCurrentView preserves a distinct same-name/year trackless preview', () => {
  const context = loadHelpers();
  const targetedPreview = {
    key: 'preview-target',
    album_ref: 'stable-preview-target',
    name: 'Same Name',
    album_artist: 'Rarity Artist',
    year: 2000,
  };
  const distinctPreview = {
    key: 'preview-distinct',
    album_ref: 'stable-preview-distinct',
    name: 'Same Name',
    album_artist: 'Rarity Artist',
    year: 2000,
  };
  const hydratedOriginalAlbum = {
    ...targetedPreview,
    tracks: [{ path: 'D:\\Synthetic Music\\Rarity Artist\\Same Name\\01 Track.mp3' }],
  };
  const hydratedTarget = {
    key: 'hydrated-target',
    album_ref: 'stable-preview-target',
    name: 'Same Name',
    album_artist: 'Rarity Artist',
    year: 2000,
    tracks: [{ path: 'D:\\Synthetic Music\\Rarity Artist\\Same Name\\01 Track.mp3' }],
  };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'Rarity Artist',
    albums: [targetedPreview, distinctPreview],
  }];
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(
    [hydratedTarget],
    { originalAlbum: hydratedOriginalAlbum, skipRender: true },
  );

  assert.equal(context.lastMergedPayload.album_count, 2);
  assert.deepEqual(
    new Set(context.lastMergedPayload.artist_groups[0].albums.map((album) => album.key)),
    new Set(['preview-distinct', 'hydrated-target']),
  );
});

// Owner 2026-12-11 (Sandbox1, Dragonland - Holy War: three releases, two artboxes): a first-artbox cover save made
// the second artbox disappear and closed Album Details with "album changed". A cover save never changes the album:
// the open release keeps its identity, its release tabs and its second artbox, and takes only the saved cover.
test('a cover save keeps the open release, its tab and its second artbox, and shows only the saved cover', () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Release Artist\\Release (2002)\\01 One.mp3';
  const releases = [
    { key: 'release::year::2001', album_id: 70, name: 'Release', year: '2001', tracks: [{ path: 'D:\\other\\01.mp3' }] },
    {
      key: 'release::year::2002', album_id: 71, name: 'Release', year: '2002', tracks: [{ path: trackPath }],
      cover_ref: 'old-front', cover_revision: 'old', additional_artworks: [{ slot: 1, cover_ref: 'second-art' }],
    },
    { key: 'release::year::2014', album_id: 72, name: 'Release', year: '2014', tracks: [{ path: 'D:\\later\\01.mp3' }] },
  ];
  const open = releases[1];
  context.state.modalReleases = releases.slice();
  context.state.modalReleaseIndex = 1;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.getAlbumTrackPaths = (album) => new Set((album?.tracks || []).map((track) => track.path));
  const rendered = [];
  context.renderTrackModalRelease = (album) => rendered.push(album);
  context.updateOpenTrackModalAfterTagEdit = () => { throw new Error('a cover save is not a tag edit'); };
  // The save's answer: the album as the runtime library names it, a key the open release does not use, no artboxes.
  const coverFields = { cover_ref: 'new-front', cover_revision: 'new', cover_preview_url: '/cover/new-front?size=480&v=new' };
  const saved = { key: 'release', album_id: 71, name: 'Release', tracks: [{ path: trackPath }], ...coverFields };

  context.updateTrackModalIfStillShowingAlbum(open, [saved], { coverFields });

  assert.deepEqual(context.state.modalReleases, releases, 'the release tabs stay');
  assert.equal(context.state.modalReleaseIndex, 1, 'the open tab stays');
  assert.strictEqual(context.state.modalReleases[1], open);
  assert.equal(open.key, 'release::year::2002', 'the open release keeps its identity');
  assert.deepEqual(JSON.parse(JSON.stringify(open.additional_artworks)), [{ slot: 1, cover_ref: 'second-art' }]);
  assert.deepEqual([open.cover_ref, open.cover_revision, open.cover_preview_url],
    ['new-front', 'new', '/cover/new-front?size=480&v=new'], 'and shows the saved cover');
  assert.deepEqual(rendered, [open]);

  // The page already draws these covers: confirming them again redraws nothing.
  context.albumDetailsShowsCovers = (_cover, album) => album.cover_revision === 'new';
  context.updateTrackModalIfStillShowingAlbum(open, [saved], { coverFields });
  assert.deepEqual(rendered, [open]);
  context.updateTrackModalIfStillShowingAlbum(open, [saved], { coverFields: { ...coverFields, cover_revision: 'newer' } });
  assert.deepEqual(rendered, [open, open], 'another picture is drawn');
});

test('updateOpenTrackModalAfterTagEdit reconciles stale modal aliases to the remaining track', () => {
  const context = loadHelpers();
  const removedPath = 'D:\\Synthetic Music\\Rarity Artist\\Two Tracks\\01 Apply Rarity.mp3';
  const siblingPath = 'D:\\Synthetic Music\\Rarity Artist\\Two Tracks\\02 Remain Editable.mp3';
  const originalAlbum = {
    key: 'rarity-album-before-save',
    request_key: 'request-before-save',
    identity_key: 'identity-before-save',
    name: 'Two Tracks',
    album_artist: 'Rarity Artist',
    tracks: [
      { path: removedPath, title: 'Apply Rarity' },
      { path: siblingPath, title: 'Remain Editable' },
    ],
  };
  const currentAlbum = {
    ...originalAlbum,
    key: 'rarity-album-current-modal',
    request_key: 'request-current-modal',
    identity_key: 'identity-current-modal',
  };
  const canonicalAlbum = {
    ...originalAlbum,
    key: 'rarity-album-after-save',
    request_key: 'request-after-save',
    identity_key: 'identity-after-save',
    tracks: [{ path: siblingPath, title: 'Remain Editable' }],
  };
  const cacheCalls = [];
  context.state.view.selected_artist = 'Rarity Artist';
  context.state.view.related_artists = [];
  context.state.view.artist_groups = [{ artist: 'Rarity Artist', albums: [originalAlbum] }];
  context.state.view.primary_artist_groups = [{ artist: 'Rarity Artist', albums: [originalAlbum] }];
  context.state.view.family_artist_groups = [];
  context.state.modalReleases = [currentAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: false } : null
  );
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.cacheHydratedTrackModalAlbum = (albumKey, album, options = {}) => {
    cacheCalls.push({ albumKey, album, aliases: Array.from(options.aliases || []) });
  };
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = () => {};

  context.updateOpenTrackModalAfterTagEdit(originalAlbum, [canonicalAlbum]);

  assert.equal(cacheCalls.length, 1);
  assert.equal(cacheCalls[0].albumKey, 'request-after-save');
  assert.strictEqual(cacheCalls[0].album, canonicalAlbum);
  assert.deepEqual(
    new Set(cacheCalls[0].aliases),
    new Set([
      'request-before-save',
      'identity-before-save',
      'request-current-modal',
      'identity-current-modal',
    ]),
  );
  assert.strictEqual(context.state.modalReleases[0], canonicalAlbum);
  assert.deepEqual(
    Array.from(context.state.modalReleases[0].tracks, (track) => track.title),
    ['Remain Editable'],
  );
});

test('updateOpenTrackModalAfterTagEdit gives a merge destination the whole album, not only the moved track', () => {
  // FTC-TAGS-020: restoring a split-off track into "Студийные записи" showed 1 track instead of 16.
  const context = loadHelpers();
  const path = (number) => `D:/Music/ДДТ/Студийные записи/${String(number).padStart(2, '0')}.mp3`;
  const sourceTracks = Array.from({ length: 15 }, (_, index) => ({ path: path(index + 2), title: `Track ${index + 2}` }));
  const destination = {
    key: 'ддт::студийные записи', name: 'Студийные записи', album_artist: 'ДДТ', year: 1999,
    preview_only: false, tracks: sourceTracks, track_count_preview: 15,
  };
  const suffixAlbum = {
    key: 'ддт::студийные записи2', name: 'Студийные записи2', album_artist: 'ДДТ', year: 1999,
    tracks: [{ path: path(1), title: 'Track 1' }],
  };
  const restored = { ...destination, tracks: [{ path: path(1), title: 'Track 1' }], track_count_preview: 1 };
  const cacheCalls = [];
  context.state.view.selected_artist = 'ДДТ';
  context.state.view.related_artists = [];
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.getIndexedAlbum = (key) => (key === destination.key ? destination : null);
  context.cacheHydratedTrackModalAlbum = (albumKey, album) => cacheCalls.push({ albumKey, album });
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = () => {};

  context.updateOpenTrackModalAfterTagEdit(suffixAlbum, [restored]);

  const cachedDestination = cacheCalls.find(({ albumKey }) => albumKey === destination.key);
  assert.ok(cachedDestination, 'the restored destination is cached for Album Details');
  assert.equal(cachedDestination.album.tracks.length, 16);
  assert.deepEqual(
    new Set(cachedDestination.album.tracks.map((track) => track.path)),
    new Set([path(1), ...sourceTracks.map((track) => track.path)]),
  );

  // A source that only lost tracks never takes them back from its earlier full copy.
  cacheCalls.length = 0;
  const remainder = { ...destination, tracks: sourceTracks.slice(1), track_count_preview: 14 };
  context.updateOpenTrackModalAfterTagEdit(destination, [remainder]);
  assert.equal(cacheCalls.find(({ albumKey }) => albumKey === destination.key).album.tracks.length, 14);
});

// FTC-ALBUM-DETAILS-045 (hosted run 48825551369): a save answers with every album of the artist as refreshed cards.
// Only the album it edited loses the copy Album Details kept once opened; the other albums keep theirs.
test('a tag save drops the kept Album Details copy of the album it edited only, never of the other cards it refreshes', () => {
  const context = loadHelpers();
  const kept = new Set(['genre-album', 'title-album', 'year-album']);
  const forget = (keys) => keys.forEach((key) => kept.delete(key));
  context.forgetOpenedAlbumDetails = forget;
  context.getTrackModalAlbumKeyAliases = (albumKey) => [albumKey];
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  // As track-modal-lightbox-helpers.js: caching a card without an ETag drops its copy unless the caller kept it.
  context.cacheHydratedTrackModalAlbum = (albumKey, album, options = {}) => {
    if (!options.keepOpenedCopies) forget([albumKey]);
  };
  const card = (key, name, year) => ({
    key, name, album_artist: 'E2E Rarity Artist', year, preview_only: true, track_count_preview: 18,
  });
  const edited = { ...card('genre-album', 'Sparse Genre Edit Fixture', 2003), tracks: [{ path: 'genre/01.mp3' }] };
  context.document.getElementById = () => ({ hidden: true });

  context.updateOpenTrackModalAfterTagEdit(edited, [
    card('genre-album', 'Sparse Genre Edit Fixture', 2003),
    card('title-album', 'Sparse Title Edit Fixture', 2002),
    card('year-album', 'Sparse Year Edit Fixture', 2004),
  ]);

  assert.deepEqual([...kept].sort(), ['title-album', 'year-album']);
});

test('updateOpenTrackModalAfterTagEdit preserves the newly hydrated post-edit source over an empty canonical preview', () => {
  const context = loadHelpers();
  const originalTracks = Array.from({ length: 13 }, (_value, index) => ({
    path: `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 1).padStart(2, '0')}.mp3`,
    title: `Studio Track ${index + 1}`,
  }));
  const originalAlbum = {
    key: 'studio-source-before-save',
    request_key: 'studio-source-before-request',
    identity_key: 'studio-source-before-identity',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 1999,
    preview_only: false,
    track_count_preview: 13,
    tracks: originalTracks,
  };
  const currentHydratedAlbum = {
    ...originalAlbum,
    key: 'studio-source-current',
    request_key: 'studio-source-current-request',
    identity_key: 'studio-source-current-identity',
    track_count_preview: 12,
    tracks: originalTracks.slice(1),
  };
  const canonicalCompactAlbum = {
    ...originalAlbum,
    key: 'studio-source-canonical',
    request_key: 'studio-source-canonical-request',
    identity_key: 'studio-source-canonical-identity',
    edition: 'Canonical edition',
    preview_only: true,
    track_count_preview: 12,
    tracks: [],
  };
  const cacheCalls = [];
  const renderedAlbums = [];
  context.state.modalReleases = [currentHydratedAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.cacheHydratedTrackModalAlbum = (albumKey, album, options = {}) => {
    cacheCalls.push({ albumKey, album, aliases: Array.from(options.aliases || []) });
  };
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);

  context.updateOpenTrackModalAfterTagEdit(
    originalAlbum,
    [canonicalCompactAlbum],
    {
      patchVisibleState: false,
      preserveHydratedModalAfterCanonicalSave: true,
    },
  );

  const [modalAlbum] = context.state.modalReleases;
  assert.equal(modalAlbum.key, canonicalCompactAlbum.key);
  assert.equal(modalAlbum.edition, canonicalCompactAlbum.edition);
  assert.equal(modalAlbum.preview_only, false);
  assert.equal(modalAlbum.track_count_preview, 12);
  assert.deepEqual(
    Array.from(modalAlbum.tracks, (track) => track.path),
    currentHydratedAlbum.tracks.map((track) => track.path),
    'terminal canonical refresh must retain the post-edit 12-track modal, not the 13-track pre-edit source',
  );
  assert.deepEqual(renderedAlbums, [modalAlbum]);
  assert.ok(cacheCalls.some((call) => call.album === modalAlbum));
});

test('updateOpenTrackModalAfterTagEdit retains the hydrated modal when an empty preview declares conflicting membership', () => {
  const context = loadHelpers();
  const originalTracks = Array.from({ length: 13 }, (_value, index) => ({
    path: `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 1).padStart(2, '0')}.mp3`,
    title: `Studio Track ${index + 1}`,
  }));
  const originalAlbum = {
    key: 'studio-source-before-save',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 1999,
    preview_only: false,
    track_count_preview: 13,
    tracks: originalTracks,
  };
  const currentHydratedAlbum = {
    ...originalAlbum,
    key: 'studio-source-current',
    track_count_preview: 12,
    tracks: originalTracks.slice(1),
  };
  const conflictingCompactAlbum = {
    ...originalAlbum,
    key: 'studio-source-transient-canonical',
    request_key: 'studio-source-transient-request',
    identity_key: 'studio-source-transient-identity',
    preview_only: true,
    track_count_preview: 25,
    tracks: [],
  };
  const renderedAlbums = [];
  context.state.modalReleases = [currentHydratedAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.cacheHydratedTrackModalAlbum = () => {};
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);

  context.updateOpenTrackModalAfterTagEdit(
    originalAlbum,
    [conflictingCompactAlbum],
    {
      patchVisibleState: false,
      preserveHydratedModalAfterCanonicalSave: true,
    },
  );

  assert.strictEqual(context.state.modalReleases[0], currentHydratedAlbum);
  assert.deepEqual(renderedAlbums, [currentHydratedAlbum]);
  assert.equal(currentHydratedAlbum.preview_only, false);
  assert.deepEqual(
    currentHydratedAlbum.tracks.map((track) => track.path),
    originalTracks.slice(1).map((track) => track.path),
  );
});

for (const modalOpen of [true, false]) {
  test(`a saved album that left the page never gives way to another album of the page (Album Details ${modalOpen ? 'open' : 'closed'})`, async () => {
    const context = loadHelpers();
    const trackPath = 'D:\\Synthetic Music\\Quillmere\\North Shore\\01.flac';
    const originalAlbum = {
      key: 'quillmere::north shore', name: 'North Shore', album_artist: 'Quillmere', year: 2026, tracks: [{ path: trackPath }],
    };
    const savedAlbum = { ...originalAlbum, key: 'quillmere collective::north shore', album_artist: 'Quillmere Collective' };
    // A gallery card: it lists no tracks.
    const otherAlbum = {
      key: 'quillmere::south shore', name: 'South Shore', album_artist: 'Quillmere', year: 2026, track_count_preview: 2, preview_only: true, tracks: [],
    };
    const group = { artist: 'Quillmere', albums: [otherAlbum] };
    Object.assign(context.state, {
      ui: { viewStateRevision: 7 }, modalReleases: modalOpen ? [savedAlbum] : [], modalReleaseIndex: 0,
      view: { ...context.state.view, selected_artist: 'Quillmere', artist_groups: [group], primary_artist_groups: [group], family_artist_groups: [] },
    });
    const drawn = [];
    const aliased = [];
    context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: !modalOpen } : null);
    context.getAlbumRequestKey = (album) => String(album?.key || '');
    context.getAlbumIdentity = (album) => String(album?.key || '');
    context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
    context.renderTrackModalRelease = (album) => drawn.push(album.name);
    context.cacheHydratedTrackModalAlbum = (_key, album, options = {}) => {
      if (Array.from(options.aliases || []).includes(originalAlbum.key)) aliased.push(album.name);
    };
    context.buildApiUrl = () => '/view-data?artist=Quillmere';
    context.showRepairAlert = () => {};
    let refreshes = 0;
    context.fetchAndRender = async () => { refreshes += 1; return true; };

    await context.watchSaveTask('album-artist-task', {
      originalAlbum,
      originatingViewStateRevision: 7,
      tagEdits: { [trackPath]: { artist: 'Quillmere Collective', album_artist: 'Quillmere Collective' } },
      terminalPayload: {
        ok: true, save_task_id: 'album-artist-task', save_task_status: 'completed', requires_view_refresh: true,
        inventory_mutation_revision: 2, destination_artist: 'Quillmere Collective', destination_album_key: savedAlbum.key,
      },
    });

    assert.equal(refreshes, 1, 'the page was drawn again from the server');
    assert.deepEqual(drawn, []);
    assert.deepEqual(aliased, [], 'the old key opens no other album');
    if (modalOpen) assert.strictEqual(context.state.modalReleases[context.state.modalReleaseIndex], savedAlbum);
  });
}

test('updateOpenTrackModalAfterTagEdit refreshes same-count membership aliases while modal is closed', () => {
  const context = loadHelpers();
  const retainedPath = 'D:\\Synthetic Music\\Rarity Artist\\Two Tracks\\01 Retained.mp3';
  const removedPath = 'D:\\Synthetic Music\\Rarity Artist\\Two Tracks\\02 Removed.mp3';
  const replacementPath = 'D:\\Synthetic Music\\Rarity Artist\\Two Tracks\\03 Replacement.mp3';
  const originalAlbum = {
    key: 'rarity-album-before-save',
    request_key: 'request-before-save',
    identity_key: 'identity-before-save',
    name: 'Two Tracks',
    album_artist: 'Rarity Artist',
    tracks: [
      { path: retainedPath, title: 'Retained' },
      { path: removedPath, title: 'Removed' },
    ],
  };
  const canonicalAlbum = {
    ...originalAlbum,
    key: 'rarity-album-after-save',
    request_key: 'request-after-save',
    identity_key: 'identity-after-save',
    tracks: [
      { path: retainedPath, title: 'Retained' },
      { path: replacementPath, title: 'Replacement' },
    ],
  };
  const cacheCalls = [];
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: true } : null);
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.cacheHydratedTrackModalAlbum = (albumKey, album, options = {}) => {
    cacheCalls.push({ albumKey, album, aliases: Array.from(options.aliases || []) });
  };

  context.updateOpenTrackModalAfterTagEdit(originalAlbum, [canonicalAlbum]);

  assert.equal(cacheCalls.length, 1);
  assert.equal(cacheCalls[0].albumKey, 'request-after-save');
  assert.strictEqual(cacheCalls[0].album, canonicalAlbum);
  assert.deepEqual(
    new Set(cacheCalls[0].aliases),
    new Set(['request-before-save', 'identity-before-save']),
    'closed-modal saves must replace stale same-count membership under historical aliases',
  );
});

test('updateOpenTrackModalAfterTagEdit keeps a year-split source alias independent of candidate order', () => {
  const retainedPaths = Array.from({ length: 17 }, (_value, index) => (
    `D:\\Synthetic Music\\Rarity Artist\\Sparse Year\\${String(index + 2).padStart(2, '0')}.mp3`
  ));
  const movedPath = 'D:\\Synthetic Music\\Rarity Artist\\Sparse Year\\01.mp3';
  const originalAlbum = {
    key: 'persistent-album-before-year-split',
    request_key: 'request-before-year-split',
    identity_key: 'identity-before-year-split',
    name: 'Sparse Year',
    album_artist: 'Rarity Artist',
    year: 2004,
    tracks: [
      { path: movedPath, title: 'Move' },
      ...retainedPaths.map((path) => ({ path, title: path })),
    ],
  };
  const remainingSource = {
    ...originalAlbum,
    key: 'persistent-album-remaining-source',
    request_key: 'request-remaining-source',
    identity_key: 'identity-remaining-source',
    tracks: retainedPaths.map((path) => ({ path, title: path })),
  };
  const movedDestination = {
    ...originalAlbum,
    year: 2014,
    tracks: [{ path: movedPath, title: 'Move' }],
  };

  for (const candidates of [
    [remainingSource, movedDestination],
    [movedDestination, remainingSource],
  ]) {
    const context = loadHelpers();
    const cachedByAlias = new Map();
    context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: true } : null);
    context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
    context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
    context.cacheHydratedTrackModalAlbum = (albumKey, album, options = {}) => {
      [
        albumKey,
        context.getAlbumRequestKey(album),
        context.getAlbumIdentity(album),
        ...Array.from(options.aliases || []),
      ].map((alias) => String(alias || '').trim()).filter(Boolean).forEach((alias) => {
        cachedByAlias.set(alias, album);
      });
    };

    context.updateOpenTrackModalAfterTagEdit(originalAlbum, candidates);

    assert.strictEqual(
      cachedByAlias.get(originalAlbum.request_key),
      remainingSource,
      'the historical source request key must resolve to the retained 2004 membership',
    );
    assert.strictEqual(
      cachedByAlias.get(originalAlbum.identity_key),
      remainingSource,
      'the historical source identity must resolve to the retained 2004 membership',
    );
  }
});

test('updateOpenTrackModalAfterTagEdit does not let an older save replace a newly opened sibling modal', () => {
  const context = loadHelpers();
  const suffix5Track = {
    path: 'D:\\Synthetic Music\\DDT\\Studio Records\\04.mp3',
    title: 'Studio Track 4',
  };
  const suffix4Track = {
    path: 'D:\\Synthetic Music\\DDT\\Studio Records\\03.mp3',
    title: 'Studio Track 3',
  };
  const originalSuffix5 = {
    key: 'studio-suffix-5',
    request_key: 'request-suffix-5',
    identity_key: 'identity-suffix-5',
    name: 'Studio Records5',
    album_artist: 'DDT',
    tracks: [suffix5Track],
  };
  const newlyOpenedSuffix4 = {
    key: 'studio-suffix-4',
    request_key: 'request-suffix-4',
    identity_key: 'identity-suffix-4',
    name: 'Studio Records4',
    album_artist: 'DDT',
    tracks: [suffix4Track],
  };
  const restoredSource = {
    key: 'studio-source',
    request_key: 'request-source',
    identity_key: 'identity-source',
    name: 'Studio Records',
    album_artist: 'DDT',
    tracks: Array.from({ length: 13 }, (_value, index) => ({
      path: `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 4).padStart(2, '0')}.mp3`,
      title: `Studio Track ${index + 4}`,
    })),
  };
  const cacheCalls = [];
  const renderedAlbums = [];
  context.state.modalReleases = [newlyOpenedSuffix4];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.cacheHydratedTrackModalAlbum = (albumKey, album, options = {}) => {
    cacheCalls.push({ albumKey, album, aliases: Array.from(options.aliases || []) });
  };
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);

  context.updateOpenTrackModalAfterTagEdit(originalSuffix5, [restoredSource]);

  assert.strictEqual(
    context.state.modalReleases[0],
    newlyOpenedSuffix4,
    'the newer sibling modal must remain active while the older restore finishes',
  );
  assert.deepEqual(renderedAlbums, []);
  assert.equal(cacheCalls.length, 1);
  assert.strictEqual(cacheCalls[0].album, restoredSource);
  assert.deepEqual(
    new Set(cacheCalls[0].aliases),
    new Set(['request-suffix-5', 'identity-suffix-5']),
    'the older restore must not assign its source membership to the newer suffix aliases',
  );
});

test('updateOpenTrackModalAfterTagEdit keeps source aliases on the remaining album when destination is first', () => {
  const context = loadHelpers();
  const movedTrackPath = 'D:\\Synthetic Music\\Rarity Artist\\Source\\01 Move.mp3';
  const siblingTrackPath = 'D:\\Synthetic Music\\Rarity Artist\\Source\\02 Stay.mp3';
  const originalAlbum = {
    key: 'source-before-save',
    request_key: 'request-before-save',
    identity_key: 'identity-before-save',
    name: 'Source',
    album_artist: 'Rarity Artist',
    tracks: [
      { path: movedTrackPath, title: 'Move' },
      { path: siblingTrackPath, title: 'Stay' },
    ],
  };
  const currentModalAlbum = {
    ...originalAlbum,
    key: 'source-current-modal',
    request_key: 'request-current-modal',
    identity_key: 'identity-current-modal',
  };
  const movedDestinationAlbum = {
    key: 'destination-after-save',
    request_key: 'request-destination-after-save',
    identity_key: 'identity-destination-after-save',
    name: 'Destination',
    album_artist: 'Rarity Artist',
    tracks: [{ path: movedTrackPath, title: 'Move' }],
  };
  const remainingSourceAlbum = {
    key: 'source-after-save',
    request_key: 'request-source-after-save',
    identity_key: 'identity-source-after-save',
    name: 'Source',
    album_artist: 'Rarity Artist',
    tracks: [{ path: siblingTrackPath, title: 'Stay' }],
  };
  const cacheCalls = [];
  const renderedAlbums = [];
  context.state.view.selected_artist = 'Rarity Artist';
  context.state.view.related_artists = [];
  context.state.view.artist_groups = [{ artist: 'Rarity Artist', albums: [originalAlbum] }];
  context.state.view.primary_artist_groups = [{ artist: 'Rarity Artist', albums: [originalAlbum] }];
  context.state.view.family_artist_groups = [];
  context.state.modalReleases = [currentModalAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.cacheHydratedTrackModalAlbum = (albumKey, album, options = {}) => {
    cacheCalls.push({ albumKey, album, aliases: Array.from(options.aliases || []) });
  };
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);

  context.updateOpenTrackModalAfterTagEdit(
    originalAlbum,
    [movedDestinationAlbum, remainingSourceAlbum],
  );

  assert.strictEqual(
    context.state.modalReleases[0],
    remainingSourceAlbum,
    'a partial split must keep the already-open Album Details modal on the remaining source',
  );
  assert.deepEqual(renderedAlbums, [remainingSourceAlbum]);
  const remainingSourceCache = cacheCalls.find((call) => call.album === remainingSourceAlbum);
  assert.ok(remainingSourceCache, 'the remaining source must receive its own hydrated cache entry');
  assert.equal(remainingSourceCache.albumKey, 'request-source-after-save');
  assert.deepEqual(
    new Set(remainingSourceCache.aliases),
    new Set([
      'request-before-save',
      'identity-before-save',
      'request-current-modal',
      'identity-current-modal',
    ]),
    'historical source aliases must remain owned by the remaining source album',
  );
  const movedDestinationCache = cacheCalls.find((call) => call.album === movedDestinationAlbum);
  assert.ok(movedDestinationCache, 'the moved destination must retain its own hydrated cache entry');
  assert.equal(movedDestinationCache.albumKey, 'request-destination-after-save');
  assert.deepEqual(
    movedDestinationCache.aliases,
    [],
    'the destination cache entry must not inherit historical source aliases',
  );
});

test('applyUpdatedAlbumsToCurrentView merges a restored track into hydrated source membership', () => {
  const context = loadHelpers();
  const sourceTracks = Array.from({ length: 12 }, (_, index) => ({
    path: `D:\\Synthetic Music\\ДДТ\\Студийные записи\\${String(index + 5).padStart(2, '0')}.mp3`,
    title: `Source Track ${index + 5}`,
  }));
  const restoredTrack = {
    path: 'D:\\Synthetic Music\\ДДТ\\Студийные записи\\04.mp3',
    title: 'Restored Track 4',
  };
  const compactSourcePreview = {
    key: 'ddt::studio-records',
    album_ref: 'ddt::studio-records',
    name: 'Студийные записи',
    album_artist: 'ДДТ',
    year: 1999,
    preview_only: true,
    track_count_preview: 12,
  };
  const suffixAlbum = {
    key: 'ddt::studio-records5',
    album_ref: 'ddt::studio-records5',
    name: 'Студийные записи5',
    album_artist: 'ДДТ',
    year: 1999,
    tracks: [restoredTrack],
  };
  const hydratedSource = {
    ...compactSourcePreview,
    preview_only: false,
    tracks: sourceTracks,
  };
  const optimisticRestoredSource = {
    ...compactSourcePreview,
    preview_only: false,
    tracks: [restoredTrack],
  };
  context.state.view.selected_artist = 'ДДТ';
  context.state.view.related_artists = [];
  context.state.view.primary_artist_groups = [{
    artist: 'ДДТ',
    albums: [compactSourcePreview, suffixAlbum],
  }];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = context.state.view.primary_artist_groups;
  context.state.modalReleases = [suffixAlbum];
  context.state.modalReleaseIndex = 0;
  context.state.gallery = {
    albumIndex: new Map([
      [compactSourcePreview.key, hydratedSource],
      [compactSourcePreview.album_ref, hydratedSource],
    ]),
  };
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(
    [optimisticRestoredSource],
    { originalAlbum: suffixAlbum, skipRender: true },
  );

  const source = context.lastMergedPayload.artist_groups[0].albums.find(
    (album) => album.name === 'Студийные записи',
  );
  assert.equal(source.tracks.length, 13);
  assert.deepEqual(
    Array.from(source.tracks, (track) => track.path),
    [restoredTrack.path, ...sourceTracks.map((track) => track.path)],
  );
  assert.equal(source.track_count_preview, 13);
});

test('applyUpdatedAlbumsToCurrentView restores compact source membership from the hydrated modal cache', () => {
  const context = loadHelpers();
  const sourceAlias = 'ддт::студийные записи::fixture edition';
  const sourceTracks = Array.from({ length: 12 }, (_, index) => ({
    path: `D:\\Synthetic Music\\ДДТ\\Студийные записи\\${String(index + 5).padStart(2, '0')}.mp3`,
    title: `Source Track ${index + 5}`,
    track_number: index + 5,
  }));
  const restoredTrack = {
    path: 'D:\\Synthetic Music\\ДДТ\\Студийные записи\\04.mp3',
    title: 'Restored Track 4',
    track_number: 4,
  };
  const compactSourcePreview = {
    key: sourceAlias,
    album_ref: sourceAlias,
    request_key: sourceAlias,
    identity_key: sourceAlias,
    name: 'Студийные записи',
    album_artist: 'ДДТ',
    edition: 'Fixture Edition',
    year: 1999,
    preview_only: true,
    track_count_preview: 12,
    tracks: [],
  };
  const hydratedSource = {
    ...compactSourcePreview,
    preview_only: false,
    tracks: sourceTracks,
  };
  const suffixAlbum = {
    key: 'ддт::студийные записи4::fixture edition',
    album_ref: 'ддт::студийные записи4::fixture edition',
    name: 'Студийные записи4',
    album_artist: 'ДДТ',
    edition: 'Fixture Edition',
    year: 1999,
    preview_only: false,
    track_count_preview: 1,
    tracks: [restoredTrack],
  };
  const optimisticRestoredSource = {
    ...compactSourcePreview,
    preview_only: false,
    track_count_preview: 1,
    tracks: [restoredTrack],
  };
  context.state.view.selected_artist = 'ДДТ';
  context.state.view.related_artists = [];
  context.state.view.primary_artist_groups = [{
    artist: 'ДДТ',
    albums: [compactSourcePreview, suffixAlbum],
  }];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = context.state.view.primary_artist_groups;
  context.state.gallery = {
    albumIndex: new Map([[sourceAlias, compactSourcePreview]]),
  };
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.album_ref || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  const hydratedCacheLookups = [];
  context.getCachedHydratedTrackModalAlbum = (alias) => {
    hydratedCacheLookups.push(alias);
    return alias === sourceAlias ? hydratedSource : null;
  };

  context.applyUpdatedAlbumsToCurrentView(
    [optimisticRestoredSource],
    { originalAlbum: suffixAlbum, skipRender: true },
  );

  const source = context.lastMergedPayload.artist_groups[0].albums.find(
    (album) => album.name === 'Студийные записи',
  );
  assert.equal(
    context.lastMergedPayload.artist_groups[0].albums.some(
      (album) => album.name === suffixAlbum.name,
    ),
    false,
    'the immediate optimistic restore must remove the emptied suffix album',
  );
  assert.equal(
    source.tracks.length,
    13,
    'the immediate optimistic restore must retain all 12 hydrated source tracks',
  );
  assert.deepEqual(
    Array.from(source.tracks, (track) => track.path),
    [restoredTrack.path, ...sourceTracks.map((track) => track.path)],
  );
  assert.equal(source.track_count_preview, 13);
  assert.deepEqual(
    Array.from(new Set(hydratedCacheLookups)),
    [sourceAlias],
    'the compact gallery index must fall back to the hydrated modal cache by the same alias',
  );
});

test('moving tracks into an album whose details are loaded shows the merged album at once', () => {
  const context = loadHelpers();
  const artist = 'Мумий Тролль';
  const name = '8 (Часть 1)';
  const makeAlbum = (albumName, start, count, extra = {}) => ({
    key: `мумий тролль::${albumName.toLowerCase()}`,
    album_ref: `мумий тролль::${albumName.toLowerCase()}`,
    name: albumName, album_artist: artist, artists: [artist], display_artist: artist,
    year: 2008, edition: null, preview_only: false, track_count_preview: count,
    total_duration_seconds: count * 4,
    tracks: Array.from({ length: count }, (_, index) => ({
      path: `owned-track-${start + index}.mp3`, title: `Track ${start + index}`,
      album: albumName, album_artist: artist, artist, year: 2008, edition: null,
      track_number: start + index, disc_number: 1, duration_seconds: 4,
    })),
    ...extra,
  });
  const loadedDestination = makeAlbum(name, 1, 8, { album_id: 739000 });
  // The gallery card is a preview: its track list was never loaded.
  const previewDestination = { ...loadedDestination, preview_only: true, tracks: [] };
  const original = makeAlbum(`${name}332`, 9, 2);
  const groups = [{ artist, albums: [previewDestination, original] }];
  context.state.view = {
    ...context.state.view, selected_artist: artist, related_artists: [],
    artist_groups: groups, primary_artist_groups: groups, family_artist_groups: [],
  };
  context.getAlbumRequestKey = album => album.album_ref || album.key;
  context.getAlbumIdentity = album => album.key;
  context.deepCloneJson = value => JSON.parse(JSON.stringify(value));
  context.formatAlbumDuration = () => '';
  context.findVisibleAlbumByTrackPaths = () => original;
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'utility-loaders-and-cover-lookup.js'), 'utf8'), context);
  context.getCachedHydratedTrackModalAlbum = key => (key === loadedDestination.key ? loadedDestination : null);
  const updates = Object.fromEntries(original.tracks.map(track => [track.path, { album: name }]));

  const [merged] = context.buildOptimisticUpdatedAlbumsFromEdits(original, updates);

  assert.equal(merged.key, loadedDestination.key);
  assert.equal(merged.album_id, 739000);
  assert.deepEqual(Array.from(merged.tracks, track => track.track_number), [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  assert.equal(merged.track_count_preview, 10);
});

test('album-name merge keeps all sixteen tracks visible before canonical refresh', () => {
  const context = loadHelpers();
  const artist = 'DDT';
  const name = 'Studio Records';
  const makeAlbum = (albumName, start, count) => ({
    key: `ddt::${albumName.toLowerCase()}`,
    album_ref: `ddt::${albumName.toLowerCase()}`,
    name: albumName, album_artist: artist, artists: [artist], display_artist: artist,
    year: 1988, edition: null, preview_only: false, track_count_preview: count,
    total_duration_seconds: count * 4,
    tracks: Array.from({ length: count }, (_, index) => ({
      path: `owned-track-${start + index}.mp3`, title: `Track ${start + index}`,
      album: albumName, album_artist: artist, artist, year: 1988, edition: null,
      track_number: start + index, disc_number: 1, duration_seconds: 4,
    })),
  });
  const destination = makeAlbum(name, 1, 13);
  const original = makeAlbum(`${name} merge candidate`, 14, 3);
  const groups = [{ artist, albums: [destination, original] }];
  context.state.view = {
    ...context.state.view, selected_artist: artist, related_artists: [],
    artist_groups: groups, primary_artist_groups: groups, family_artist_groups: [],
  };
  context.getAlbumRequestKey = album => album.album_ref || album.key;
  context.getAlbumIdentity = album => album.key;
  context.deepCloneJson = value => JSON.parse(JSON.stringify(value));
  context.formatAlbumDuration = () => '';
  context.findVisibleAlbumByTrackPaths = () => original;
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'utility-loaders-and-cover-lookup.js'), 'utf8'), context);
  const updates = Object.fromEntries(original.tracks.map(track => [track.path, { album: name }]));
  const candidates = context.buildOptimisticUpdatedAlbumsFromEdits(original, updates);
  context.applyUpdatedAlbumsToCurrentView(candidates, { originalAlbum: original, tagEdits: updates, skipRender: true });
  for (const key of ['artist_groups', 'primary_artist_groups']) {
    const albums = context.state.view[key].flatMap(group => group.albums);
    assert.equal(albums.length, 1);
    assert.equal(albums[0].tracks.length, 16);
    assert.equal(albums[0].track_count_preview, 16);
    assert.equal(new Set(albums[0].tracks.map(track => track.path)).size, 16);
  }
});

test('partial tag rename retains the untouched album and Hoard styling through destination-only completion', () => {
  const context = loadHelpers();
  context.flattenVisibleAlbums = () => context.state.view.artist_groups.flatMap(group => group.albums);
  context.deepCloneJson = value => JSON.parse(JSON.stringify(value));
  vm.runInContext(utilityLoaderSource, context, { filename: utilityLoaderPath });
  const artist = 'Мумий Тролль';
  const original = {
    key: 'мумий тролль::8', name: '8', album_artist: artist, year: 2008,
    root_provenance: { categories: ['hoard'] },
    tracks: [
      { path: 'hoard/8/part1.mp3', title: 'First part', album: '8', album_artist: artist, duration_seconds: 120 },
      { path: 'hoard/8/part2.mp3', title: 'Second part', album: '8', album_artist: artist, duration_seconds: 180 },
    ],
  };
  const groups = [{ artist, albums: [original] }];
  context.state.view = { ...context.state.view, selected_artist: artist, related_artists: [], artist_groups: groups, primary_artist_groups: groups, family_artist_groups: [] };
  const edits = { 'hoard/8/part1.mp3': { album: '8 Часть 1' } };
  const optimistic = context.buildOptimisticUpdatedAlbumsFromEdits(original, edits);
  const assertSplit = () => {
    for (const field of ['artist_groups', 'primary_artist_groups']) {
      const albums = context.state.view[field].flatMap(group => group.albums);
      assert.equal(albums.length, 2);
      const remainder = albums.find(album => album.name === '8');
      const edited = albums.find(album => album.name === '8 Часть 1');
      assert.deepEqual(Array.from(remainder.tracks, track => track.path), ['hoard/8/part2.mp3']);
      assert.deepEqual(Array.from(edited.tracks, track => track.path), ['hoard/8/part1.mp3']);
      for (const album of albums) assert.deepEqual(Array.from(album.root_provenance.categories), ['hoard']);
    }
  };
  context.applyUpdatedAlbumsToCurrentView(optimistic, { originalAlbum: original, tagEdits: edits, skipRender: true });
  assertSplit();
  const destination = optimistic.find(album => album.name === '8 Часть 1');
  context.applyUpdatedAlbumsToCurrentView([destination], { originalAlbum: original, tagEdits: edits, skipRender: true });
  assertSplit();
  context.applyUpdatedAlbumsToCurrentView(optimistic, { originalAlbum: original, tagEdits: edits, skipRender: true });
  assertSplit();
});

test('applyUpdatedAlbumsToCurrentView reconciles duplicate selected-artist source projections during restore', () => {
  const context = loadHelpers();
  const sourcePaths = Array.from({ length: 13 }, (_value, index) => (
    `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 4).padStart(2, '0')}.mp3`
  ));
  const restoredTrack = {
    path: 'D:\\Synthetic Music\\DDT\\Studio Records\\03.mp3',
    title: 'Restored Track 3',
  };
  const qualifiedSourceKey = 'ddt::studio-records::fixture-edition';
  const simpleSourceKey = 'ddt::studio-records';
  const compactPrimarySource = {
    key: qualifiedSourceKey,
    album_ref: qualifiedSourceKey,
    name: 'Studio Records',
    album_artist: 'DDT',
    edition: 'Fixture Edition',
    year: 1999,
    preview_only: true,
    track_count_preview: 13,
    track_paths: [],
    tracks: [],
  };
  const duplicateLogicalSource = {
    ...compactPrimarySource,
    key: simpleSourceKey,
    album_ref: simpleSourceKey,
    edition: null,
    track_paths: sourcePaths,
  };
  const suffixAlbum = {
    key: 'ddt::studio-records4::fixture-edition',
    album_ref: 'ddt::studio-records4::fixture-edition',
    name: 'Studio Records4',
    album_artist: 'DDT',
    edition: 'Fixture Edition',
    year: 1999,
    preview_only: false,
    track_count_preview: 1,
    track_paths: [restoredTrack.path],
    tracks: [restoredTrack],
  };
  const optimisticRestoredSource = {
    ...compactPrimarySource,
    key: simpleSourceKey,
    album_ref: simpleSourceKey,
    edition: null,
    preview_only: false,
    track_count_preview: 1,
    track_paths: [restoredTrack.path],
    tracks: [restoredTrack],
  };
  context.state.view.selected_artist = 'DDT';
  context.state.view.related_artists = [];
  context.state.view.primary_artist_groups = [{
    artist: 'DDT',
    albums: [compactPrimarySource, suffixAlbum],
  }];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'DDT',
    albums: [duplicateLogicalSource, suffixAlbum],
  }];
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(
    [optimisticRestoredSource],
    { originalAlbum: suffixAlbum, skipRender: true },
  );

  for (const groups of [
    context.lastMergedPayload.primary_artist_groups,
    context.lastMergedPayload.artist_groups,
  ]) {
    const albums = groups.flatMap((group) => group.albums || []);
    const sources = albums.filter((album) => album.name === 'Studio Records');
    assert.equal(sources.length, 1);
    assert.equal(sources[0].key, simpleSourceKey);
    assert.equal(sources[0].album_ref, simpleSourceKey);
    assert.equal(sources[0].track_count_preview, 14);
    assert.deepEqual(
      new Set(sources[0].track_paths),
      new Set([restoredTrack.path, ...sourcePaths]),
    );
    assert.equal(albums.some((album) => album.name === suffixAlbum.name), false);
  }
});

test('applyUpdatedAlbumsToCurrentView retains compact destination membership during a structural merge', () => {
  const context = loadHelpers();
  const movedTracks = Array.from({ length: 3 }, (_value, index) => ({
    path: `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 1).padStart(2, '0')}.mp3`,
    title: `Moved Track ${index + 1}`,
  }));
  const destinationPaths = Array.from({ length: 16 }, (_value, index) => (
    `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 1).padStart(2, '0')}.mp3`
  ));
  const compactDestination = {
    key: 'ddt::studio-records',
    album_ref: 'ddt::studio-records',
    name: 'Studio Records',
    album_artist: 'DDT',
    preview_only: true,
    track_count_preview: 13,
    track_paths: destinationPaths,
    tracks: [],
  };
  const temporarySource = {
    key: 'ddt::temporary-split',
    album_ref: 'ddt::temporary-split',
    name: 'Temporary Split',
    album_artist: 'DDT',
    preview_only: false,
    track_count_preview: 3,
    track_paths: movedTracks.map((track) => track.path),
    tracks: movedTracks,
  };
  const optimisticDestination = {
    ...compactDestination,
    preview_only: false,
    track_count_preview: 3,
    track_paths: movedTracks.map((track) => track.path),
    tracks: movedTracks,
  };
  context.state.view.selected_artist = 'DDT';
  context.state.view.related_artists = [];
  context.state.view.primary_artist_groups = [{
    artist: 'DDT',
    albums: [compactDestination, temporarySource],
  }];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = context.state.view.primary_artist_groups;
  context.getAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');

  context.applyUpdatedAlbumsToCurrentView(
    [optimisticDestination],
    { originalAlbum: temporarySource, skipRender: true },
  );

  const albums = context.lastMergedPayload.artist_groups[0].albums;
  const destination = albums.find((album) => album.name === 'Studio Records');
  assert.equal(albums.some((album) => album.name === temporarySource.name), false);
  assert.equal(destination.track_count_preview, 16);
  assert.deepEqual(new Set(destination.track_paths), new Set(destinationPaths));
});

test('updateOpenTrackModalAfterTagEdit keeps source aliases on the remaining album when source is first', () => {
  const context = loadHelpers();
  const movedTrackPath = 'D:\\Synthetic Music\\Rarity Artist\\Source\\01 Move.mp3';
  const siblingTrackPath = 'D:\\Synthetic Music\\Rarity Artist\\Source\\02 Stay.mp3';
  const originalAlbum = {
    key: 'rarity artist::source',
    name: 'Source',
    album_artist: 'Rarity Artist',
    year: 2026,
    tracks: [
      { path: movedTrackPath, title: 'Move' },
      { path: siblingTrackPath, title: 'Stay' },
    ],
  };
  const remainingSourceAlbum = {
    ...originalAlbum,
    tracks: [{ path: siblingTrackPath, title: 'Stay' }],
  };
  const movedDestinationAlbum = {
    key: 'rarity artist::destination',
    name: 'Destination',
    album_artist: 'Rarity Artist',
    year: 2026,
    tracks: [{ path: movedTrackPath, title: 'Move' }],
  };
  const cacheCalls = [];
  context.state.modalReleases = [originalAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.cacheHydratedTrackModalAlbum = (albumKey, album, options = {}) => {
    cacheCalls.push({ albumKey, album, aliases: Array.from(options.aliases || []) });
  };
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = () => {};

  context.updateOpenTrackModalAfterTagEdit(
    originalAlbum,
    [remainingSourceAlbum, movedDestinationAlbum],
  );

  const sourceCache = cacheCalls.find((call) => call.album === remainingSourceAlbum);
  assert.ok(sourceCache);
  assert.deepEqual(new Set(sourceCache.aliases), new Set([originalAlbum.key]));
  const destinationCache = cacheCalls.find((call) => call.album === movedDestinationAlbum);
  assert.ok(destinationCache);
  assert.deepEqual(destinationCache.aliases, []);
});

test('reconcileCommittedTagEditDestination selects the committed artist and removes only confirmed orphans', async () => {
  const context = loadHelpers();
  const destinationAlbum = {
    key: 'album:telepathic-minds',
    identity_key: 'album:telepathic-minds',
    name: 'Telepathic Minds',
    album_artist: 'Overhead',
    tracks: [{ path: 'D:\\Synthetic Music\\Ovderhead\\Telepathic Minds\\01.flac' }],
  };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Ovderhead',
    artists_sidebar: [
      { artist: 'Ovderhead', count: 1 },
      { artist: 'Overhead', count: 1 },
      { artist: 'Retained Artist', count: 1 },
    ],
    artist_groups: [{ artist: 'Ovderhead', albums: [] }],
    primary_artist_groups: [{ artist: 'Ovderhead', albums: [] }],
    family_artist_groups: [],
  };
  const requests = [];
  const historyCalls = [];
  context.buildApiUrl = (view) => {
    requests.push(JSON.parse(JSON.stringify(view)));
    return `/api/library?artist=${encodeURIComponent(view.selected_artist || '')}`;
  };
  context.fetchAndRender = async (_url, _push, options) => {
    assert.equal(options.restartIfSameUrl, true);
    assert.equal(options.shouldApplyResponse(), true);
    context.state.view = {
      ...context.state.view,
      selected_artist: 'Overhead',
      artists_sidebar: [
        { artist: 'Overhead', count: 1 },
        { artist: 'Retained Artist', count: 1 },
      ],
      artist_groups: [{ artist: 'Overhead', albums: [destinationAlbum] }],
      primary_artist_groups: [{ artist: 'Overhead', albums: [destinationAlbum] }],
      family_artist_groups: [],
    };
    return true;
  };
  context.buildUrl = (view) => `/albums?artist=${encodeURIComponent(view.selected_artist || '')}`;
  context.window.history = {
    state: { retained: true },
    replaceState(snapshot, _unused, url) {
      historyCalls.push({ snapshot, url });
    },
  };

  const reconciled = await context.reconcileCommittedTagEditDestination({
    ok: true,
    status: 'completed',
    destination_artist: 'Overhead',
    destination_album_key: destinationAlbum.identity_key,
    orphaned_source_artists: ['Ovderhead'],
    updated_albums: [destinationAlbum],
  }, {
    shouldApplyResponse: () => true,
  });

  assert.equal(reconciled, true);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].selected_artist, 'Overhead');
  assert.equal(context.state.view.selected_artist, 'Overhead');
  assert.deepEqual(
    Array.from(context.state.view.artists_sidebar, (item) => item.artist),
    ['Overhead', 'Retained Artist'],
  );
  assert.equal(context.collectVisibleAlbumsUnique()[0].identity_key, destinationAlbum.identity_key);
  assert.equal(historyCalls.length, 1);
  assert.equal(historyCalls[0].url, '/albums?artist=Overhead');
});

test('reconcileCommittedTagEditDestination does not turn an automatic search match into an explicit artist selection', async () => {
  const context = loadHelpers();
  context.state.view = {
    ...context.state.view,
    query: 'ремиксы',
    selected_artist: 'ДДТ',
    search_context: { selected_artist_source: 'auto_top_match' },
  };
  let refreshCount = 0;
  context.buildApiUrl = () => '/view-data';
  context.fetchAndRender = async () => {
    refreshCount += 1;
    return false;
  };

  assert.equal(await context.reconcileCommittedTagEditDestination({
    status: 'completed',
    destination_artist: 'ДДТ',
    destination_album_key: 'ddt::remixes',
  }), false);
  assert.equal(refreshCount, 0);
  assert.equal(context.state.view.search_context.selected_artist_source, 'auto_top_match');
});

test('reconcileCommittedTagEditDestination inserts a newly committed artist into a stale sidebar', async () => {
  const context = loadHelpers();
  const destinationAlbum = {
    album_id: 14712,
    identity_key: 'overhead::telepathic minds',
    name: 'Telepathic Minds',
    album_artist: 'Overhead',
    tracks: [{ path: 'D:\\Synthetic Music\\Overhead\\Telepathic Minds\\01.flac' }],
  };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Ovderhead',
    artists_sidebar: [
      { artist: 'Ovderhead', count: 1 },
      { artist: 'Retained Artist', count: 1 },
    ],
  };
  context.buildApiUrl = () => '/api/library?artist=Overhead';
  context.buildUrl = () => '/albums?artist=Overhead';
  context.window.history = { state: {}, replaceState() {} };
  context.fetchAndRender = async () => {
    const destinationGroup = { artist: 'Overhead', albums: [destinationAlbum] };
    context.state.view = {
      ...context.state.view,
      selected_artist: 'Overhead',
      artist_groups: [destinationGroup],
      primary_artist_groups: [destinationGroup],
      family_artist_groups: [],
    };
    return true;
  };

  assert.equal(await context.reconcileCommittedTagEditDestination({
    status: 'completed',
    destination_artist: 'Overhead',
    destination_album_id: 14712,
    destination_album_key: destinationAlbum.identity_key,
    orphaned_source_artists: ['Ovderhead'],
  }), true);
  assert.deepEqual(
    Array.from(context.state.view.artists_sidebar, (item) => item.artist),
    ['Overhead', 'Retained Artist'],
  );
  assert.equal(context.state.view.artists_sidebar[0].count, 1);
});

test('reconcileCommittedTagEditDestination accepts the destination album after its key is canonicalized', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Ovderhead\\Telepathic Minds\\01.flac';
  const destinationAlbum = {
    album_id: 14712,
    key: 'overhead::telepathic minds',
    identity_key: 'overhead::telepathic minds',
    name: 'Telepathic Minds',
    album_artist: 'Overhead',
    year: 1999,
    tracks: [{ path: trackPath }],
  };
  context.state.view.selected_artist = 'Ovderhead';
  context.buildApiUrl = () => '/api/library?artist=Overhead';
  context.buildUrl = (view) => `/albums?artist=${encodeURIComponent(view.selected_artist || '')}`;
  const historyCalls = [];
  context.window.history = {
    state: {},
    replaceState(_snapshot, _unused, url) {
      historyCalls.push(url);
    },
  };
  context.fetchAndRender = async () => {
    const destinationGroup = { artist: 'Overhead', albums: [destinationAlbum] };
    context.state.view = {
      ...context.state.view,
      selected_artist: 'Overhead',
      artist_groups: [destinationGroup],
      primary_artist_groups: [destinationGroup],
      family_artist_groups: [],
    };
    return true;
  };

  assert.equal(await context.reconcileCommittedTagEditDestination({
    status: 'completed',
    destination_artist: 'Overhead',
    destination_album_id: 14712,
    destination_album_key: 'overhead::telepathic minds::year::1999',
    orphaned_source_artists: ['Ovderhead'],
    updated_albums: [destinationAlbum],
  }), true);
  assert.deepEqual(historyCalls, ['/albums?artist=Overhead']);
});

test('reconcileCommittedTagEditDestination rejects an unrelated album by the destination artist', async () => {
  const context = loadHelpers();
  const unrelatedAlbum = {
    album_id: 14713,
    key: 'overhead::unrelated',
    identity_key: 'overhead::unrelated',
    name: 'Unrelated',
    album_artist: 'Overhead',
    tracks: [{ path: 'D:\\Synthetic Music\\Overhead\\Unrelated\\01.flac' }],
  };
  context.buildApiUrl = () => '/api/library?artist=Overhead';
  context.fetchAndRender = async () => {
    const destinationGroup = { artist: 'Overhead', albums: [unrelatedAlbum] };
    context.state.view = {
      ...context.state.view,
      selected_artist: 'Overhead',
      artist_groups: [destinationGroup],
      primary_artist_groups: [destinationGroup],
      family_artist_groups: [],
    };
    return true;
  };

  assert.equal(await context.reconcileCommittedTagEditDestination({
    status: 'completed',
    destination_artist: 'Overhead',
    destination_album_id: 14712,
    destination_album_key: 'overhead::telepathic minds::year::1999',
    updated_albums: [unrelatedAlbum],
  }), false);
});

test('reconcileCommittedTagEditDestination keeps a retained source artist', async () => {
  const context = loadHelpers();
  const destinationAlbum = {
    identity_key: 'album:telepathic-minds',
    album_artist: 'Overhead',
    tracks: [{ path: 'track.flac' }],
  };
  context.state.view.selected_artist = 'Overhead';
  context.state.view.artists_sidebar = [
    { artist: 'Ovderhead', count: 1 },
    { artist: 'Overhead', count: 1 },
  ];
  context.buildApiUrl = () => '/api/library?artist=Overhead';
  context.buildUrl = () => '/albums?artist=Overhead';
  context.window.history = { state: {}, replaceState() {} };
  context.fetchAndRender = async () => {
    const destinationGroup = { artist: 'Overhead', albums: [destinationAlbum] };
    context.state.view = {
      ...context.state.view,
      selected_artist: 'Overhead',
      artists_sidebar: [
        { artist: 'Ovderhead', count: 1 },
        { artist: 'Overhead', count: 1 },
      ],
      artist_groups: [destinationGroup],
      primary_artist_groups: [destinationGroup],
      family_artist_groups: [],
    };
    return true;
  };

  assert.equal(await context.reconcileCommittedTagEditDestination({
    status: 'completed',
    destination_artist: 'Overhead',
    destination_album_key: destinationAlbum.identity_key,
    orphaned_source_artists: [],
  }), true);
  assert.deepEqual(
    Array.from(context.state.view.artists_sidebar, (item) => item.artist),
    ['Ovderhead', 'Overhead'],
  );
});

test('reconcileCommittedTagEditDestination preserves a retained source selection after a partial split', async () => {
  const context = loadHelpers();
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Various Artists',
    artists_sidebar: [
      { artist: 'Various Artists', count: 1 },
      { artist: 'Solo Voice', count: 1 },
    ],
  };
  let refreshCount = 0;
  context.buildApiUrl = () => '/api/library?artist=Solo%20Voice';
  context.fetchAndRender = async () => {
    refreshCount += 1;
    return true;
  };

  assert.equal(await context.reconcileCommittedTagEditDestination({
    status: 'completed',
    destination_artist: 'Solo Voice',
    destination_album_key: 'solo voice::featured signal collection split credit',
    orphaned_source_artists: [],
  }), false);
  assert.equal(refreshCount, 0);
  assert.equal(context.state.view.selected_artist, 'Various Artists');
});

test('reconcileCommittedTagEditDestination cannot overwrite superseding navigation', async () => {
  const context = loadHelpers();
  context.state.view.selected_artist = 'Newer Navigation';
  let refreshCount = 0;
  context.fetchAndRender = async () => {
    refreshCount += 1;
    return true;
  };

  assert.equal(await context.reconcileCommittedTagEditDestination({
    status: 'completed',
    destination_artist: 'Overhead',
    destination_album_key: 'album:telepathic-minds',
    orphaned_source_artists: ['Ovderhead'],
  }, {
    shouldApplyResponse: () => false,
  }), false);
  assert.equal(refreshCount, 0);
  assert.equal(context.state.view.selected_artist, 'Newer Navigation');
});

test('watchSaveTask routes a committed typo rename through destination reconciliation', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Ovderhead\\Telepathic Minds\\01.flac';
  const originalAlbum = {
    key: 'album:telepathic-minds-old',
    name: 'Telepathic Minds',
    album_artist: 'Ovderhead',
    tracks: [{ path: trackPath }],
  };
  const destinationAlbum = {
    key: 'album:telepathic-minds',
    identity_key: 'album:telepathic-minds',
    name: 'Telepathic Minds',
    album_artist: 'Overhead',
    tracks: [{ path: trackPath }],
  };
  const sourceGroup = { artist: 'Ovderhead', albums: [originalAlbum] };
  Object.assign(context.state, {
    ui: { viewStateRevision: 7 },
    view: {
      ...context.state.view,
      selected_artist: 'Ovderhead',
      artists_sidebar: [
        { artist: 'Ovderhead', count: 1 },
        { artist: 'Overhead', count: 1 },
      ],
      artist_groups: [sourceGroup],
      primary_artist_groups: [sourceGroup],
      family_artist_groups: [],
    },
  });
  const destinationRequests = [];
  context.buildApiUrl = (view) => {
    destinationRequests.push(JSON.parse(JSON.stringify(view)));
    return `/api/library?artist=${encodeURIComponent(view.selected_artist || '')}`;
  };
  context.buildUrl = (view) => `/albums?artist=${encodeURIComponent(view.selected_artist || '')}`;
  context.window.history = { state: {}, replaceState() {} };
  context.fetchAndRender = async (_url, _push, options) => {
    if (!options.shouldApplyResponse({ inventory_mutation_revision: 13 })) return false;
    const destinationGroup = { artist: 'Overhead', albums: [destinationAlbum] };
    context.state.view = {
      ...context.state.view,
      selected_artist: 'Overhead',
      artists_sidebar: [{ artist: 'Overhead', count: 1 }],
      artist_groups: [destinationGroup],
      primary_artist_groups: [destinationGroup],
      family_artist_groups: [],
    };
    return true;
  };
  context.showRepairAlert = () => {};

  await context.watchSaveTask('typo-rename-task', {
    originalAlbum,
    originatingViewStateRevision: 7,
    tagEdits: { [trackPath]: { artist: 'Overhead', album_artist: 'Overhead' } },
    terminalPayload: {
      ok: true,
      save_task_id: 'typo-rename-task',
      save_task_status: 'completed',
      requires_view_refresh: true,
      inventory_mutation_revision: 13,
      destination_artist: 'Overhead',
      destination_album_key: destinationAlbum.identity_key,
      orphaned_source_artists: ['Ovderhead'],
      updated_albums: [destinationAlbum],
    },
  });

  assert.equal(destinationRequests.length, 1);
  assert.equal(destinationRequests[0].selected_artist, 'Overhead');
  assert.equal(context.state.view.selected_artist, 'Overhead');
  assert.deepEqual(
    Array.from(context.state.view.artists_sidebar, (item) => item.artist),
    ['Overhead'],
  );
});

test('watchSaveTask reports a saved rename when the server accepts it, before the Gallery refetch', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Ovderhead\\Telepathic Minds\\01.flac';
  const originalAlbum = {
    key: 'ovderhead::telepathic minds',
    name: 'Telepathic Minds',
    album_artist: 'Ovderhead',
    tracks: [{ path: trackPath }],
  };
  const destinationAlbum = {
    ...originalAlbum,
    key: 'overhead::telepathic minds',
    identity_key: 'overhead::telepathic minds',
    album_artist: 'Overhead',
  };
  const sourceGroup = { artist: 'Ovderhead', albums: [originalAlbum] };
  Object.assign(context.state, {
    ui: { viewStateRevision: 7 },
    view: {
      ...context.state.view,
      selected_artist: 'Ovderhead',
      artists_sidebar: [{ artist: 'Ovderhead', count: 1 }],
      artist_groups: [sourceGroup],
      primary_artist_groups: [sourceGroup],
      family_artist_groups: [],
    },
  });
  context.buildApiUrl = (view) => `/view-data?artist=${encodeURIComponent(view.selected_artist || '')}`;
  context.buildUrl = (view) => `/?artist=${encodeURIComponent(view.selected_artist || '')}`;
  const historyUrls = [];
  context.window.history = { state: {}, replaceState: (_state, _title, url) => historyUrls.push(url) };
  let finishOpenAlbumReload;
  const events = [];
  context.fetchAndRender = async (_url, _push, options) => {
    events.push('gallery');
    if (!options.shouldApplyResponse({ inventory_mutation_revision: 2 })) return false;
    const destinationGroup = { artist: 'Overhead', albums: [destinationAlbum] };
    context.state.view = {
      ...context.state.view,
      selected_artist: 'Overhead',
      artists_sidebar: [{ artist: 'Ovderhead', count: 1 }, { artist: 'Overhead', count: 1 }],
      artist_groups: [destinationGroup],
      primary_artist_groups: [destinationGroup],
      family_artist_groups: [],
    };
    options.deferOpenTrackModalRefresh(new Promise((resolve) => {
      finishOpenAlbumReload = resolve;
    }));
    return true;
  };
  context.showRepairAlert = (message) => events.push(`alert:${message}`);
  context.updateOpenTrackModalAfterTagEdit = () => events.push('modal');

  const watch = context.watchSaveTask('typo-rename-task', {
    originalAlbum,
    originatingViewStateRevision: 7,
    tagEdits: { [trackPath]: { artist: 'Overhead', album_artist: 'Overhead' } },
    tagEditAlert: { completionMessage: 'Saved changes to 1 track in “Telepathic Minds”.' },
    terminalPayload: {
      ok: true,
      save_task_id: 'typo-rename-task',
      save_task_status: 'completed',
      requires_view_refresh: true,
      inventory_mutation_revision: 2,
      destination_artist: 'Overhead',
      destination_album_key: destinationAlbum.identity_key,
      orphaned_source_artists: ['Ovderhead'],
      updated_albums: [],
    },
  });
  for (let attempt = 0; attempt < 20 && !finishOpenAlbumReload; attempt += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }

  // Owner (2026-11-19): "Saved" on accept; the Gallery refetch follows and corrects the cards.
  assert.deepEqual(events, ['alert:Saved changes to 1 track in “Telepathic Minds”.', 'gallery']);
  assert.deepEqual(
    Array.from(context.state.view.artists_sidebar, (item) => item.artist),
    ['Overhead'],
  );
  assert.deepEqual(historyUrls, ['/?artist=Overhead']);
  finishOpenAlbumReload();
  await watch;
  assert.deepEqual(events.slice(2), ['modal']);
});

test('watchSaveTask leaves a search started after Saved alone instead of refetching the old artist', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\ДДТ\\Ремиксы2\\01.flac';
  const originalAlbum = {
    key: 'ддт::ремиксы2',
    name: 'Ремиксы2',
    album_artist: 'ДДТ',
    tracks: [{ path: trackPath }],
  };
  const sourceGroup = { artist: 'ДДТ', albums: [originalAlbum] };
  Object.assign(context.state, {
    busy: false,
    ui: { viewStateRevision: 7, activeViewRequestId: 10 },
    view: {
      ...context.state.view,
      selected_artist: 'ДДТ',
      query: '',
      artist_groups: [sourceGroup],
      primary_artist_groups: [sourceGroup],
      family_artist_groups: [],
    },
  });
  context.buildApiUrl = (view) => `/view-data?artist=${view.selected_artist || ''}&q=${view.query || ''}`;
  context.waitForBrowserTimeout = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  // The person starts a search right after "Saved", before the save's Gallery refetch.
  context.refreshLoadedProblematicFilesAfterSaveCompletion = async () => {
    context.state.busy = true;
    context.state.ui.activeViewRequestId = 11;
  };
  setTimeout(() => {
    const searchGroup = { artist: 'Ария', albums: [{ key: 'ария::герой асфальта', name: 'Герой асфальта', album_artist: 'Ария', tracks: [] }] };
    context.state.view = {
      ...context.state.view,
      selected_artist: 'Ария',
      query: 'Ария',
      artist_groups: [searchGroup],
      primary_artist_groups: [searchGroup],
    };
    context.state.busy = false;
  }, 150);
  const fetchedUrls = [];
  context.fetchAndRender = async (url) => {
    fetchedUrls.push(url);
    return true;
  };
  const alerts = [];
  context.showRepairAlert = (message) => alerts.push(message);
  // The album was unlinked by this save: its MusicBrainz look up is announced after the save's own message, once.
  context.announceMusicBrainzLookup = (subject) => alerts.push(`look up: ${subject}`);
  context.updateOpenTrackModalAfterTagEdit = () => {};

  await context.watchSaveTask('merge-task', {
    originalAlbum,
    musicBrainzUnlinked: true,
    originatingViewStateRevision: 7,
    tagEdits: { [trackPath]: { album: 'Ремиксы' } },
    tagEditAlert: { completionMessage: 'Saved changes to 1 track in “Ремиксы2”.' },
    terminalPayload: {
      ok: true,
      save_task_id: 'merge-task',
      save_task_status: 'completed',
      requires_view_refresh: true,
      inventory_mutation_revision: 2,
      updated_albums: [],
    },
  });

  assert.deepEqual(alerts, ['Saved changes to 1 track in “Ремиксы2”.', 'look up: album']);
  assert.deepEqual(fetchedUrls, []);
  assert.equal(context.state.view.query, 'Ария');
});

// EDIT-TAGS-PARTIAL-SAVE (owner decision, 2026-12-08): a partly saved edit ends with the tracks it could not save,
// linked to Log History, instead of "Tags updated".
test('FTC-TAGS-045 watchSaveTask ends a partly saved edit with the unsaved-tracks alert', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Artist\\Album\\01.flac';
  const originalAlbum = { key: 'artist::album', name: 'Album', album_artist: 'Artist', tracks: [{ path: trackPath }] };
  const group = { artist: 'Artist', albums: [originalAlbum] };
  Object.assign(context.state, {
    busy: false,
    ui: { viewStateRevision: 7, activeViewRequestId: 10 },
    view: { ...context.state.view, selected_artist: 'Artist', query: '', artist_groups: [group], primary_artist_groups: [group], family_artist_groups: [] },
  });
  context.buildApiUrl = (view) => `/view-data?artist=${view.selected_artist || ''}`;
  context.refreshLoadedProblematicFilesAfterSaveCompletion = async () => {};
  context.fetchAndRender = async () => true;
  context.updateOpenTrackModalAfterTagEdit = () => {};
  const alerts = [];
  context.showRepairAlert = (...args) => alerts.push(args);
  const message = 'Saved changes to 1 of 2 tracks in “Album”. Not saved: “Cut Song”.';
  const options = { title: 'Some tracks not saved', logHistoryEntryId: 'tag-edit-failure-77', logHistoryLink: true };

  await context.watchSaveTask('partial-task', {
    originalAlbum,
    originatingViewStateRevision: 7,
    tagEdits: { [trackPath]: { genre: 'Jazz' } },
    tagEditAlert: {
      completionMessage: 'Saved changes to 2 tracks in “Album”.',
      unsaved: { message, options },
    },
    terminalPayload: {
      ok: true, save_task_id: 'partial-task', save_task_status: 'completed', requires_view_refresh: true, updated_albums: [],
    },
  });

  assert.deepEqual(JSON.parse(JSON.stringify(alerts)), [[message, 'warning', null, options]]);
});

test('watchSaveTask reconciles an open destination modal locally after a structural merge', async () => {
  const context = loadHelpers();
  const destinationTrackPath = 'D:\\Synthetic Music\\Merge Artist\\Destination\\01 Existing.mp3';
  const movedTrackPath = 'D:\\Synthetic Music\\Merge Artist\\Source\\02 Move Me.mp3';
  const sourceSiblingPath = 'D:\\Synthetic Music\\Merge Artist\\Source\\01 Stay Put.mp3';
  const originalAlbum = {
    key: 'source-before-merge',
    name: 'Source',
    album_artist: 'Merge Artist',
    tracks: [
      { path: sourceSiblingPath, title: 'Stay Put' },
      { path: movedTrackPath, title: 'Move Me' },
    ],
  };
  const staleDestinationAlbum = {
    key: 'destination',
    name: 'Destination',
    album_artist: 'Merge Artist',
    tracks: [{ path: destinationTrackPath, title: 'Existing' }],
  };
  const refreshedSourceAlbum = {
    ...originalAlbum,
    tracks: [{ path: sourceSiblingPath, title: 'Stay Put' }],
  };
  const refreshedDestinationAlbum = {
    ...staleDestinationAlbum,
    tracks: [
      { path: destinationTrackPath, title: 'Existing' },
      { path: movedTrackPath, title: 'Move Me' },
    ],
  };
  const renderedAlbums = [];
  let refreshCount = 0;
  const completedAlbums = [refreshedSourceAlbum, refreshedDestinationAlbum];
  context.state.view.artist_groups = [{
    artist: 'Merge Artist',
    albums: [originalAlbum, staleDestinationAlbum],
  }];
  context.state.modalReleases = [staleDestinationAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.buildApiUrl = () => '/api/library';
  context.fetchAndRender = async () => {
    refreshCount += 1;
    throw new Error('A nonempty finalized structural merge must reconcile without fetching.');
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: completedAlbums,
      };
    },
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.cacheHydratedTrackModalAlbum = () => {};
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('structural-merge-task', { originalAlbum });

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.modalReleases[0])),
    refreshedDestinationAlbum,
  );
  assert.deepEqual(
    Array.from(context.state.modalReleases[0].tracks, (track) => track.title),
    ['Existing', 'Move Me'],
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(renderedAlbums)),
    [refreshedDestinationAlbum],
  );
  assert.equal(refreshCount, 0);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.artist_groups[0].albums)),
    [refreshedDestinationAlbum, refreshedSourceAlbum],
  );
});

test('watchSaveTask reconciles nonempty finalized state locally without a canonical refresh', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Refresh Artist\\Album\\01 Track.flac';
  const finalizedTrack = {
    path: trackPath,
    title: 'Track after save',
    duration_seconds: 125,
    embedded_art: { mime_type: 'image/jpeg', byte_count: 4200 },
  };
  const originalAlbum = {
    key: 'refresh-album',
    name: 'Album',
    album_artist: 'Refresh Artist',
    tracks: [{ path: trackPath, title: 'Track' }],
  };
  const sparseFinalizedAlbum = {
    ...originalAlbum,
    album_preference: null,
    tracks: [finalizedTrack],
  };
  const renderedAlbums = [];
  const cachedAlbums = [];
  let refreshCount = 0;
  context.state.view.artist_groups = [{
    artist: 'Refresh Artist',
    albums: [originalAlbum],
  }];
  context.state.modalReleases = [originalAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: false } : null
  );
  context.buildApiUrl = () => '/api/library';
  context.fetchAndRender = async () => {
    refreshCount += 1;
    throw new Error('A nonempty finalized album must reconcile without fetching.');
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [sparseFinalizedAlbum],
      };
    },
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.cacheHydratedTrackModalAlbum = (albumKey, album, options = {}) => {
    cachedAlbums.push({ albumKey, album, aliases: Array.from(options.aliases || []) });
  };
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('canonical-refresh-task', { originalAlbum });

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.artist_groups[0].albums[0])),
    sparseFinalizedAlbum,
  );
  const enrichedModalAlbum = context.state.modalReleases[0];
  assert.deepEqual(
    JSON.parse(JSON.stringify(enrichedModalAlbum.album_preference)),
    sparseFinalizedAlbum.album_preference,
  );
  assert.equal(enrichedModalAlbum.tracks.length, 1);
  assert.deepEqual(
    JSON.parse(JSON.stringify(enrichedModalAlbum.tracks[0])),
    finalizedTrack,
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(renderedAlbums)),
    [sparseFinalizedAlbum],
  );
  assert.equal(cachedAlbums.length, 1);
  assert.strictEqual(cachedAlbums[0].album, enrichedModalAlbum);
  assert.equal(refreshCount, 0);
});

// Sandbox1, 2026-12-05 (EDIT-TAGS-REMIX-01): ДДТ – Ремиксы had three 2000 albums; saves joined them all into
// one, yet the page kept three cards. Compact cards list no tracks, so only the save's retired albums tell
// which cards are gone.
test('watchSaveTask drops the cards of albums the save joined into another', async () => {
  const context = loadHelpers();
  const path = (number) => `N:/DDT/Remixes/${String(number).padStart(2, '0')}.mp3`;
  const tracks = (first, last) => Array.from({ length: last - first + 1 }, (_, index) => ({
    path: path(first + index), title: `Remix ${first + index}`, duration_seconds: 200,
  }));
  const card = (key, albumId, trackCount) => ({
    key, album_id: albumId, name: 'Ремиксы', album_artist: 'ДДТ', year: 2000,
    preview_only: true, track_count_preview: trackCount,
  });
  const other = { key: 'ддт::мир номер ноль', name: 'Мир номер ноль', album_artist: 'ДДТ', year: 1985, preview_only: true, track_count_preview: 9 };
  const joined = card('ддт::ремиксы', 37072, 4);
  const edited = card('ддт::ремиксы::year::2005', 1235554, 6);
  const alsoJoined = card('ддт::ремиксы::year::2032', 1235555, 1);
  const group = { artist: 'ДДТ', albums: [other, joined, edited, alsoJoined] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'ДДТ',
    related_artists: [],
    artist_groups: [group],
    primary_artist_groups: [group],
    family_artist_groups: [],
  };
  const { track_count_preview: _count, ...editedFields } = edited;
  const originalAlbum = { ...editedFields, preview_only: false, tracks: tracks(5, 10) };
  const tagEdits = Object.fromEntries(originalAlbum.tracks.map((track) => [track.path, { year: '2000' }]));
  const destination = {
    key: 'ддт::ремиксы', album_id: 37072, name: 'Ремиксы', album_artist: 'ДДТ', year: 2000,
    preview_only: false, tracks: tracks(1, 11), track_count_preview: 11,
  };
  context.buildApiUrl = () => '/api/library?artist=ДДТ';
  context.fetchAndRender = async () => {
    throw new Error('The finalized albums reconcile without fetching.');
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [destination],
        retired_album_keys: [edited.key, alsoJoined.key],
      };
    },
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.showRepairAlert = () => {};

  await context.watchSaveTask('ddt-remix-join', { originalAlbum, tagEdits });

  const cards = context.state.view.primary_artist_groups.flatMap((item) => item.albums);
  assert.deepEqual(Array.from(cards, (album) => album.key), [other.key, 'ддт::ремиксы']);
  assert.equal(cards[1].track_count_preview, 11, 'the album the others joined shows all of its tracks');
  assert.deepEqual(
    Array.from(context.state.view.artist_groups.flatMap((item) => item.albums), (album) => album.key),
    [other.key, 'ддт::ремиксы'],
  );
  assert.equal(context.state.view.album_count, 2);
});

test('watchSaveTask adopts canonical structural membership transfers without a second refresh', async () => {
  const context = loadHelpers();
  const existingTracks = Array.from({ length: 12 }, (_, index) => ({
    path: `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 5).padStart(2, '0')}.mp3`,
    title: `Studio Track ${index + 5}`,
  }));
  const restoredTrack = {
    path: 'D:\\Synthetic Music\\DDT\\Studio Records\\04.mp3',
    title: 'Studio Track 4',
  };
  const hydratedSource = {
    key: 'legacy-studio-source',
    album_ref: 'legacy-studio-source',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 1999,
    preview_only: false,
    track_count_preview: 12,
    tracks: existingTracks,
  };
  const suffixAlbum = {
    key: 'studio-suffix-5',
    album_ref: 'studio-suffix-5',
    name: 'Studio Records5',
    album_artist: 'DDT',
    year: 1999,
    preview_only: false,
    track_count_preview: 1,
    tracks: [restoredTrack],
  };
  const finalizedSource = {
    ...hydratedSource,
    key: 'canonical-studio-source',
    album_ref: 'postgres-studio-ref',
    request_key: 'postgres-studio-source',
    identity_key: 'postgres-studio-source',
    edition: 'Original',
    cover_ref: 'D:\\Synthetic Music\\DDT\\Studio Records\\cover.jpg',
    track_count_preview: 13,
    tracks: [restoredTrack, ...existingTracks],
  };
  const selectedArtistGroups = [{
    artist: 'DDT',
    albums: [hydratedSource, suffixAlbum],
  }];
  context.state.view.selected_artist = 'DDT';
  context.state.view.primary_artist_groups = selectedArtistGroups;
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = selectedArtistGroups;
  context.state.gallery = {
    albumIndex: new Map([
      [hydratedSource.key, hydratedSource],
      [suffixAlbum.key, suffixAlbum],
    ]),
  };
  const refreshCalls = [];
  const renderOptions = [];
  const localRenderSnapshots = [];
  context.buildApiUrl = () => '/view-data?surface=albums&artist=DDT';
  context.fetchAndRender = async (...args) => {
    refreshCalls.push(args);
    throw new Error('A canonical terminal payload must not start a second gallery refresh.');
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [finalizedSource],
      };
    },
  });
  context.getAlbumRequestKey = (album) => String(album?.key || album?.album_ref || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: true } : null
  );
  context.renderView = (options) => {
    renderOptions.push(options);
    localRenderSnapshots.push(JSON.parse(JSON.stringify(
      context.state.view.artist_groups[0].albums,
    )));
  };
  context.showRepairAlert = () => {};

  await context.watchSaveTask('canonical-compact-membership-task', {
    originalAlbum: suffixAlbum,
    tagEdits: {
      [restoredTrack.path]: { album: 'Studio Records' },
    },
  });

  assert.deepEqual(
    refreshCalls,
    [],
    'the canonical terminal payload must be the only gallery adoption',
  );
  assert.equal(renderOptions.length, 1);
  assert.equal(renderOptions[0].preserveMountedGalleryChildren, true);
  assert.equal(localRenderSnapshots[0].length, 1);
  assert.equal(localRenderSnapshots[0][0].key, finalizedSource.key);
  assert.equal(localRenderSnapshots[0][0].album_ref, finalizedSource.album_ref);
  assert.equal(localRenderSnapshots[0][0].track_count_preview, 13);
  assert.deepEqual(
    Array.from(localRenderSnapshots[0][0].tracks, (track) => track.path),
    [restoredTrack.path, ...existingTracks.map((track) => track.path)],
  );
  const canonicalHydratedSource = context.state.view.artist_groups[0].albums[0];
  assert.strictEqual(
    context.state.view.primary_artist_groups[0].albums[0],
    canonicalHydratedSource,
  );
  assert.equal(canonicalHydratedSource.key, finalizedSource.key);
  assert.equal(canonicalHydratedSource.album_ref, finalizedSource.album_ref);
  assert.equal(canonicalHydratedSource.request_key, finalizedSource.request_key);
  assert.equal(canonicalHydratedSource.identity_key, finalizedSource.identity_key);
  assert.equal(canonicalHydratedSource.edition, finalizedSource.edition);
  assert.equal(canonicalHydratedSource.cover_ref, finalizedSource.cover_ref);
  assert.equal(canonicalHydratedSource.track_count_preview, 13);
  assert.deepEqual(
    Array.from(canonicalHydratedSource.tracks, (track) => track.path),
    [restoredTrack.path, ...existingTracks.map((track) => track.path)],
    'canonical terminal adoption must retain finalized membership for an immediate restore',
  );
  assert.equal(canonicalHydratedSource.preview_only, false);
  [
    finalizedSource.key,
    finalizedSource.album_ref,
    finalizedSource.request_key,
    finalizedSource.identity_key,
  ].forEach((alias) => {
    const indexedCanonicalSource = context.state.gallery.albumIndex.get(alias);
    assert.strictEqual(
      indexedCanonicalSource,
      canonicalHydratedSource,
      `the next card/modal lookup for ${alias} must use the hydrated canonical album`,
    );
    assert.equal(indexedCanonicalSource.key, finalizedSource.key);
    assert.equal(indexedCanonicalSource.request_key, finalizedSource.request_key);
    assert.equal(indexedCanonicalSource.identity_key, finalizedSource.identity_key);
    assert.equal(indexedCanonicalSource.tracks.length, 13);
  });
});

// BUGFIX-04: an auto-selected search is refreshed as the same search, so the server picks its top artist
// again with every other match; asking for that artist by name (or for all artists) changed the results.
for (const scenario of [
  { name: 'auto-selected content search', source: 'auto_top_match', reselects: true },
  { name: 'explicit artist selection', source: 'requested_artist' },
  { name: 'same-owner split', source: 'auto_top_match', sameOwner: true, reselects: true },
  { name: 'nonstructural edit', source: 'auto_top_match', field: 'title', reselects: true },
  { name: 'superseded view', source: 'auto_top_match', superseded: true, reselects: true },
  { name: 'changed query', source: 'auto_top_match', changedQuery: true },
  { name: 'artist-name search', source: 'auto_top_match', artistNameMatch: true },
  { name: 'explicit family filter', source: 'auto_top_match', familyFilter: true },
  { name: 'explicit primary filter', source: 'auto_top_match', primaryFilter: true },
  { name: 'failed refresh', source: 'auto_top_match', failedRefresh: true, reselects: true },
]) {
  test(`watchSaveTask preserves split search intent for ${scenario.name}`, async () => {
    const context = loadHelpers();
    Object.assign(context, {
      URL, URLSearchParams,
      normalizeGalleryDisplayMode: value => value || 'cards',
      normalizeGalleryScalePercent: value => Number(value || 100),
      resolveSelectedArtistFamilyDisplayMode: () => 'grouped',
      normalizeSearchFilters: value => value || {},
  });
    for (const file of ['view-state-helpers.js', 'browser-navigation-helpers.js']) {
      vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), file), 'utf8'), context);
    }
    const originalAlbum = {
      key: 'various artists::collection', name: 'Collection', album_artist: 'Various Artists',
      tracks: [{ path: 'selected.flac' }, { path: 'sibling.flac' }],
    };
    const source = { ...originalAlbum, tracks: [originalAlbum.tracks[1]] };
    const destination = {
      key: 'solo voice::collection split', name: 'Collection Split',
      album_artist: scenario.sameOwner ? 'Various Artists' : 'Solo Voice',
      tracks: [originalAlbum.tracks[0]],
    };
    const originatingSearchContext = {
      committed_query: 'Collection',
      selected_artist_source: scenario.source,
      artist_name_match_artists: scenario.artistNameMatch ? ['Various Artists'] : [],
    };
    Object.assign(context.state.view, {
      surface: 'albums', query: 'Collection', selected_artist: 'Various Artists',
      related_artists: [], related_filter_artists: scenario.familyFilter ? ['Solo Voice'] : [],
      primary_filter_active: Boolean(scenario.primaryFilter), search_filters: {},
      visible_library_categories: ['main_library'],
      search_context: originatingSearchContext,
      artist_groups: [{ artist: 'Various Artists', albums: [source, destination] }],
      primary_artist_groups: [], family_artist_groups: [],
    });
    context.state.ui = { viewStateRevision: scenario.superseded ? 8 : 7 };
    const originUrl = context.buildApiUrl(context.state.view);
    if (scenario.changedQuery) context.state.view.query = 'Another query';
    const currentUrl = context.buildApiUrl(context.state.view);
    context.location = { origin: 'http://localhost', href: `http://localhost${context.buildUrl(context.state.view)}` };
    const historyCalls = [];
    context.history = {
      state: { preserved: true },
      replaceState(snapshot, unused, url) {
        historyCalls.push({ snapshot, url });
        context.location.href = new URL(url, context.location.origin).href;
      },
    };
    const refreshCalls = [];
    context.fetchAndRender = async (url, push, options) => {
      refreshCalls.push({ url, push, options });
      if (scenario.failedRefresh) return false;
      Object.assign(context.state.view, context.parseBrowserUrlState(url));
      return true;
    };
    context.getAlbumRequestKey = album => album.key;
    context.getAlbumIdentity = album => album.key;
    context.showRepairAlert = () => {};
    await context.watchSaveTask('split-search-task', {
      originalAlbum, optimisticAlbums: [source, destination],
      originatingViewStateRevision: 7, originatingViewRequestUrl: originUrl,
      tagEdits: { 'selected.flac': { [scenario.field || 'album']: 'Collection Split' } },
      terminalPayload: { ok: true, save_task_id: 'split-search-task', save_task_status: 'completed',
        requires_view_refresh: true, updated_albums: [] },
    });
    assert.equal(refreshCalls.length, 1);
    const refreshed = context.parseBrowserUrlState(refreshCalls[0].url);
    assert.equal(refreshed.all_artists_active, false);
    assert.equal(refreshed.selected_artist, scenario.reselects ? '' : 'Various Artists');
    // The same search names the artist it had picked, so an edit that reorders owners keeps it.
    assert.equal(
      new URL(refreshCalls[0].url, 'http://localhost').searchParams.get('keep_artist'),
      scenario.reselects ? 'Various Artists' : null,
    );
    assert.equal(refreshed.query, scenario.changedQuery ? 'Another query' : 'Collection');
    assert.deepEqual(Array.from(refreshed.visible_library_categories), ['main_library']);
    assert.equal(refreshCalls[0].push, false);
    assert.equal(historyCalls.length, 0, 'the address keeps the search as the person made it');
    if (!scenario.reselects) assert.equal(refreshCalls[0].url, currentUrl);
  });
}

test('watchSaveTask rejects a stale partial-year split projection before applying the committed revision', async () => {
  const context = loadHelpers();
  const selectedPath = 'D:\\Synthetic Music\\Rarity Artist\\Sparse Year Edit Fixture\\01 Selected.flac';
  const siblingPath = 'D:\\Synthetic Music\\Rarity Artist\\Sparse Year Edit Fixture\\02 Sibling.flac';
  const originalAlbum = {
    key: 'rarity-artist::sparse-year-edit-fixture::year::2004',
    request_key: 'rarity-artist::sparse-year-edit-fixture::year::2004',
    identity_key: 'rarity-artist::sparse-year-edit-fixture::year::2004',
    name: 'Sparse Year Edit Fixture',
    album_artist: 'Rarity Artist',
    year: 2004,
    track_paths: [selectedPath],
    tracks: [
      { path: selectedPath, title: 'Selected', year: 2004 },
      { path: siblingPath, title: 'Sibling', year: 2004 },
    ],
  };
  const finalizedDestination = {
    key: 'rarity-artist::sparse-year-edit-fixture::year::2014',
    request_key: 'rarity-artist::sparse-year-edit-fixture::year::2014',
    identity_key: 'rarity-artist::sparse-year-edit-fixture::year::2014',
    name: 'Sparse Year Edit Fixture',
    album_artist: 'Rarity Artist',
    year: 2014,
    tracks: [{ path: selectedPath, title: 'Selected', year: 2014 }],
  };
  const canonicalSource = {
    ...originalAlbum,
    track_paths: [],
    tracks: [{ path: siblingPath, title: 'Sibling', year: 2004 }],
  };
  const canonicalGroups = [{
    artist: 'Rarity Artist',
    albums: [canonicalSource, finalizedDestination],
  }];
  const selectedArtistGroups = [{
    artist: 'Rarity Artist',
    albums: [originalAlbum],
  }];
  context.state.view.selected_artist = 'Rarity Artist';
  context.state.view.primary_artist_groups = selectedArtistGroups;
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = selectedArtistGroups;
  context.state.ui = {};
  const refreshCalls = [];
  context.buildApiUrl = () => '/view-data?surface=albums&artist=Rarity%20Artist';
  const responsePayloads = [
    { inventory_mutation_revision: 3, gallery_page: { projection_stale: true } },
    { inventory_mutation_revision: 3, gallery_page: { projection_stale: false } },
  ];
  context.fetchAndRender = async (...args) => {
    refreshCalls.push(args);
    const responsePayload = responsePayloads[refreshCalls.length - 1];
    const accepted = args[2].shouldApplyResponse(responsePayload);
    if (!accepted) {
      return false;
    }
    context.state.ui.appliedViewInventoryMutationRevision = responsePayload.inventory_mutation_revision;
    context.state.view.primary_artist_groups = canonicalGroups;
    context.state.view.artist_groups = canonicalGroups;
    return true;
  };
  const terminalPayload = {
    ok: true,
    status: 'completed',
    requires_view_refresh: true,
    updated_albums: [finalizedDestination],
    inventory_mutation_revision: 3,
  };
  let saveTaskPollCount = 0;
  context.fetch = async () => {
    saveTaskPollCount += 1;
    return ({
    ok: true,
    async json() {
        return terminalPayload;
    },
    });
  };
  context.waitForBrowserTimeout = async () => {};
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: true } : null
  );
  context.renderView = () => {};
  context.showRepairAlert = () => {};

  await context.watchSaveTask('partial-year-split-task', {
    originalAlbum,
    optimisticAlbums: [canonicalSource, finalizedDestination],
    tagEdits: {
      [selectedPath]: { year: '2014' },
    },
    terminalPayload,
  });

  assert.equal(refreshCalls.length, 2);
  assert.equal(saveTaskPollCount, 0);
  assert.equal(refreshCalls[0][2].preserveGalleryOptionsMenu, true);
  assert.equal(refreshCalls[1][2].preserveGalleryOptionsMenu, true);
  assert.deepEqual(
    Array.from(context.state.view.artist_groups[0].albums, (album) => album.year),
    [2004, 2014],
  );
});

// A split of three tracks' album where one of the two chosen files stayed unsaved; `answers` are the gallery
// answers in order (the last repeats). Returns the watch's context and how often it asked.
async function watchSplitWithAnUnsavedFile(answersFor) {
  const context = loadHelpers();
  const folder = 'D:\\Synthetic Music\\Harbor Artist\\Split Fixture\\';
  const [savedPath, missingPath, keptPath] = ['01 Saved.flac', '02 Missing.flac', '03 Kept.flac'].map((name) => folder + name);
  const album = (name, paths) => ({
    key: `harbor-artist::${name}`, request_key: `harbor-artist::${name}`, identity_key: `harbor-artist::${name}`,
    name, album_artist: 'Harbor Artist', year: 2001,
    tracks: paths.map((path) => ({ path, title: path.slice(folder.length) })),
  });
  const originalAlbum = album('Split Fixture', [savedPath, missingPath, keptPath]);
  // The save wrote one of the two chosen files; the other left the disk and keeps its old album.
  const savedSource = album('Split Fixture', [keptPath]);
  const savedSplit = album('Split Fixture Two', [savedPath]);
  const shown = [{ artist: 'Harbor Artist', albums: [savedSource, savedSplit] }];
  context.state.view.selected_artist = 'Harbor Artist';
  context.state.view.primary_artist_groups = shown;
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = shown;
  context.state.ui = {};
  context.buildApiUrl = () => '/view-data?surface=albums&artist=Harbor%20Artist';
  // The save's revision is committed and nothing is marked stale, but the gallery has not listed the new album
  // yet: the first answer shows only the album the tracks left.
  const answers = answersFor(savedSource, savedSplit).map((albums) => ({
    inventory_mutation_revision: 3,
    gallery_page: { projection_stale: false },
    primary_artist_groups: [{ artist: 'Harbor Artist', albums }],
    artist_groups: [{ artist: 'Harbor Artist', albums }],
  }));
  let fetched = 0;
  context.fetchAndRender = async (_url, _push, options) => {
    const answer = answers[Math.min(fetched, answers.length - 1)];
    fetched += 1;
    if (!options.shouldApplyResponse(answer)) return false;
    context.state.ui.appliedViewInventoryMutationRevision = answer.inventory_mutation_revision;
    context.state.view.primary_artist_groups = answer.primary_artist_groups;
    context.state.view.artist_groups = answer.artist_groups;
    return true;
  };
  const terminalPayload = {
    ok: true, status: 'completed', requires_view_refresh: true, inventory_mutation_revision: 3,
    updated_albums: [savedSource, savedSplit],
  };
  context.fetch = async () => ({ ok: true, async json() { return terminalPayload; } });
  context.waitForBrowserTimeout = async () => {};
  context.getAlbumRequestKey = (entry) => String(entry?.request_key || entry?.key || '');
  context.getAlbumIdentity = (entry) => String(entry?.identity_key || entry?.key || '');
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: true } : null);
  context.renderView = () => {};
  context.showRepairAlert = () => {};

  await context.watchSaveTask('split-with-a-missing-file', {
    originalAlbum,
    // What the page drew at once: both chosen files in the new album.
    optimisticAlbums: [savedSource, album('Split Fixture Two', [savedPath, missingPath])],
    tagEdits: { [savedPath]: { album: 'Split Fixture Two' } },
    terminalPayload,
  });

  return { context, fetched };
}

test('FTC-TAGS-065 watchSaveTask waits for a gallery answer that lists the split album when a chosen file stayed unsaved', async () => {
  const { context, fetched } = await watchSplitWithAnUnsavedFile((source, split) => [[source], [source, split]]);
  assert.equal(fetched, 2, 'the answer without the split album is not drawn; the page asks again');
  assert.deepEqual(
    Array.from(context.state.view.artist_groups[0].albums, (entry) => entry.name),
    ['Split Fixture', 'Split Fixture Two'],
  );
});

test('FTC-TAGS-065 watchSaveTask keeps its drawing and stops asking when the split album never reaches the answer', async () => {
  const { context, fetched } = await watchSplitWithAnUnsavedFile((source) => [[source]]);
  assert.equal(fetched, 120, 'one ask per attempt of the watch, then no more');
  assert.deepEqual(
    Array.from(context.state.view.artist_groups[0].albums, (entry) => entry.name),
    ['Split Fixture', 'Split Fixture Two'],
    'the answer without the split album is never drawn',
  );
});

test('watchSaveTask locally reconciles a nonempty requires_view_refresh payload without fetching', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Local Reconcile\\Album\\01 Track.flac';
  const originalAlbum = {
    key: 'local-reconcile-album',
    name: 'Album',
    album_artist: 'Local Reconcile',
    tracks: [{ path: trackPath, title: 'Before' }],
  };
  const finalizedAlbum = {
    ...originalAlbum,
    tracks: [{ path: trackPath, title: 'After' }],
  };
  let refreshCount = 0;
  const renderOptions = [];
  const selectedArtistGroups = [{
    artist: 'Local Reconcile',
    albums: [originalAlbum],
  }];
  context.state.view.selected_artist = 'Local Reconcile';
  context.state.view.primary_artist_groups = selectedArtistGroups;
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = selectedArtistGroups;
  context.fetchAndRender = async () => {
    refreshCount += 1;
    throw new Error('The finalized payload must reconcile locally.');
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [finalizedAlbum],
      };
    },
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: true } : null
  );
  context.renderView = (options) => renderOptions.push(options);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('local-reconcile-task', {
    originalAlbum,
    tagEdits: {
      [trackPath]: { track_number: '2' },
    },
  });

  assert.equal(refreshCount, 0);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.artist_groups[0].albums)),
    [finalizedAlbum],
  );
  assert.equal(renderOptions.length, 1);
  assert.equal(renderOptions[0].preserveMountedGalleryChildren, true);
});

test('watchSaveTask refreshes already-loaded Problematic Files after structural completion', async () => {
  const context = loadHelpers();
  const problematicLoads = [];
  const viewRefreshes = [];
  context.state.ui = { viewStateRevision: 81 };
  context.state.utility = {
    loaded: true,
    problematicFiles: [{
      key: 'studio-records-4',
      name: 'Studio Records4',
    }],
  };
  context.buildApiUrl = () => '/view-data?surface=albums&artist=DDT';
  context.fetchAndRender = async (...args) => {
    viewRefreshes.push(args);
    return true;
  };
  context.loadProblematicFiles = async (force) => {
    problematicLoads.push(force);
    context.state.utility.problematicFiles = [
      ...context.state.utility.problematicFiles,
      {
        key: 'studio-records-5',
        name: 'Studio Records5',
      },
    ];
    return context.state.utility.problematicFiles;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      context.state.ui.viewStateRevision = 82;
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [],
        updated_problematic_album: null,
      };
    },
  });
  context.showRepairAlert = () => {};
  context.settleTagEditViewMutation = () => {};

  await context.watchSaveTask('studio-records-split-5', {
    originatingViewStateRevision: 81,
  });

  assert.equal(viewRefreshes.length, 1);
  assert.deepEqual(
    problematicLoads,
    [true],
    'terminal structural completion must refresh a Problematic Files summary that loaded while the save was pending',
  );
  assert.deepEqual(
    Array.from(context.state.utility.problematicFiles, (album) => album.name),
    ['Studio Records4', 'Studio Records5'],
  );
});

test('terminal Problematic Files refresh does not render its prior selection during owned track navigation', async () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\DDT\\Studio Records\\04 Track.flac';
  const previousAlbum = {
    key: 'studio-records-4',
    name: 'Studio Records4',
    detail_loaded: true,
    track_paths: ['C:\\Music\\DDT\\Studio Records\\03 Track.flac'],
  };
  const targetAlbum = {
    key: 'studio-records-5',
    name: 'Studio Records5',
    detail_loaded: false,
    problematic_track_paths: [trackPath],
    track_paths: [trackPath],
  };
  const renderedTitles = [];
  let detailLoads = 0;
  let summaryLoads = 0;
  let releaseCanonicalRefresh;
  let markCanonicalRefreshStarted;
  const canonicalRefreshStarted = new Promise((resolve) => {
    markCanonicalRefreshStarted = resolve;
  });
  const canonicalRefreshRelease = new Promise((resolve) => {
    releaseCanonicalRefresh = resolve;
  });

  context.state.ui = { viewStateRevision: 81 };
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    loading: false,
    problematicFiles: [previousAlbum],
    selectedProblematicKey: previousAlbum.key,
    pendingProblematicSaveTasks: {},
  };
  context.buildApiUrl = () => '/view-data?surface=albums&artist=DDT';
  context.fetchAndRender = async () => true;
  context.renderUtilityModalContent = () => {
    const selected = context.state.utility.problematicFiles.find((album) => (
      album.key === context.state.utility.selectedProblematicKey
    ));
    if (selected?.name) renderedTitles.push(selected.name);
  };
  context.openUtilityModal = () => context.renderUtilityModalContent();
  context.loadProblematicAlbumDetail = async () => {
    detailLoads += 1;
    if (detailLoads < 3) return null;
    const hydratedAlbum = { ...targetAlbum, detail_loaded: true };
    context.state.utility.problematicFiles = [hydratedAlbum];
    return hydratedAlbum;
  };
  context.loadProblematicFiles = async (force, options = {}) => {
    assert.equal(force, true);
    summaryLoads += 1;
    const titleAtRefreshStart = previousAlbum.name;
    context.state.utility.problematicSummaryRequestToken = Number(
      context.state.utility.problematicSummaryRequestToken || 0,
    ) + 1;
    canonicalRefreshRelease.problematicSummaryRequestToken = (
      context.state.utility.problematicSummaryRequestToken
    );
    context.state.utility.completeLoadPromise = canonicalRefreshRelease;
    markCanonicalRefreshStarted();
    await canonicalRefreshRelease;
    context.state.utility.completeLoadPromise = null;
    context.state.utility.problematicFiles = [targetAlbum];
    if (options.render !== false) renderedTitles.push(titleAtRefreshStart);
    return context.state.utility.problematicFiles;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [],
      };
    },
  });
  context.showRepairAlert = () => {};
  context.settleTagEditViewMutation = () => {};

  const terminalRefresh = context.watchSaveTask('studio-records-split-5', {
    originatingViewStateRevision: 81,
    problematicMutationOriginKey: '',
  });
  context.state.utility.pendingProblematicSaveTasks.optimistic = {
    promise: terminalRefresh,
    acceptedPromise: Promise.resolve(),
    trackPaths: [trackPath],
    optimisticAlbums: [targetAlbum],
  };
  await canonicalRefreshStarted;
  const navigation = context.openUtilityModalForTrack(trackPath);
  releaseCanonicalRefresh();
  await Promise.all([terminalRefresh, navigation]);

  assert.ok(renderedTitles.length > 0);
  assert.equal(
    renderedTitles.every((title) => title === targetAlbum.name),
    true,
    `owned navigation must not render the prior title: ${JSON.stringify(renderedTitles)}`,
  );
  assert.equal(context.state.utility.selectedProblematicKey, targetAlbum.key);
  assert.equal(context.state.utility.problematicNavigationActiveToken, 0);
  assert.equal(summaryLoads, 1, 'navigation must reuse the terminal post-save summary');
  assert.equal(detailLoads, 3, 'navigation must retry canonical detail without refreshing the summary');
});

test('terminal Problematic Files refresh does not repaint stale detail while Settings is hidden', async () => {
  const context = loadHelpers();
  let renders = 0;
  let loads = 0;
  context.state.utility = {
    loaded: true,
    loading: false,
    problematicFiles: [{ key: 'old', name: 'Old selection' }],
    selectedProblematicKey: 'old',
  };
  context.getUtilityModalElements = () => ({ overlay: { hidden: true } });
  context.loadProblematicFiles = async (force, options) => {
    assert.equal(force, true);
    assert.equal(options.render, false);
    loads += 1;
    context.state.utility.problematicFiles = [{ key: 'new', name: 'Canonical selection' }];
  };
  context.renderUtilityModalContent = () => { renders += 1; };

  assert.equal(await context.refreshLoadedProblematicFilesAfterSaveCompletion(), true);
  assert.equal(loads, 1);
  assert.equal(renders, 0, 'hidden Settings DOM must not repaint a stale selected detail');
});

test('watchSaveTask does not claim a Problematic Files view opened after a tag edit started', async () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\DDT\\Studio Records\\05 Track.flac';
  const staleAlbum = {
    key: 'studio-records',
    name: 'Studio Records',
    tracks: [{ path: trackPath }],
  };
  const mutationStates = [];
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    loading: false,
    problematicFiles: [staleAlbum],
    selectedProblematicKey: staleAlbum.key,
  };
  context.loadProblematicFiles = async () => context.state.utility.problematicFiles;
  context.fetch = async () => {
    mutationStates.push(context.state.utility.problematicMutation || null);
    return {
      ok: true,
      async json() {
        return {
          ok: true,
          task_id: 'album-details-edit',
          status: 'completed',
          requires_view_refresh: false,
          updated_albums: [],
        };
      },
    };
  };
  context.showRepairAlert = () => {};
  context.settleTagEditViewMutation = () => {};

  await context.watchSaveTask('album-details-edit', {
    originalAlbum: staleAlbum,
    problematicMutationOriginKey: '',
  });

  assert.deepEqual(
    mutationStates,
    [null],
    'opening Problematic Files after submission must not acquire the edit-origin mutation scrim',
  );
  assert.equal(context.state.utility.problematicMutation, undefined);
});

test('watchSaveTask owns Problematic Files mutation state until its matching terminal task reconciles selection and scroll', async () => {
  const scenarios = [
    {
      name: 'a removed middle album leaves nothing selected',
      beforeKeys: ['album-first', 'album-removed', 'album-last'],
      selectedKey: 'album-removed',
      afterKeys: ['album-first', 'album-last'],
      expectedSelectedKey: '',
    },
    {
      name: 'a removed first album leaves nothing selected',
      beforeKeys: ['album-removed', 'album-last'],
      selectedKey: 'album-removed',
      afterKeys: ['album-last'],
      expectedSelectedKey: '',
    },
    {
      name: 'surviving album retains selection',
      beforeKeys: ['album-first', 'album-selected', 'album-last'],
      selectedKey: 'album-selected',
      afterKeys: ['album-first', 'album-selected', 'album-last'],
      expectedSelectedKey: 'album-selected',
    },
  ];

  for (const [scenarioIndex, scenario] of scenarios.entries()) {
    const context = loadHelpers();
    const taskId = `problematic-mutation-${scenarioIndex}`;
    const priorScrollTop = 237 + scenarioIndex;
    const listElement = { scrollTop: priorScrollTop };
    const albumsByKey = new Map(scenario.beforeKeys.map((key) => [key, {
      key,
      name: key,
      tracks: [{ path: `C:/Music/${key}/01 Track.flac` }],
    }]));
    const mutationAtPolls = [];
    const loadedTaskIds = [];
    let pollIndex = 0;

    context.state.utility = {
      activeTab: 'problematic-files',
      loaded: true,
      loading: false,
      problematicFiles: scenario.beforeKeys.map((key) => albumsByKey.get(key)),
      selectedProblematicKey: scenario.selectedKey,
    };
    context.getUtilityModalElements = () => ({ list: listElement });
    context.loadProblematicFiles = async (force) => {
      assert.equal(force, true);
      loadedTaskIds.push(taskId);
      listElement.scrollTop = 0;
      context.state.utility.problematicFiles = scenario.afterKeys.map((key) => albumsByKey.get(key));
      return context.state.utility.problematicFiles;
    };
    context.fetch = async () => {
      const mutation = context.state.utility.problematicMutation;
      mutationAtPolls.push(mutation ? {
        taskId: mutation.taskId,
        albumKey: mutation.albumKey,
        priorScrollTop: mutation.priorScrollTop,
      } : null);
      const responseTaskId = pollIndex === 0 ? 'unrelated-save-task' : taskId;
      pollIndex += 1;
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            task_id: responseTaskId,
            status: 'completed',
            requires_view_refresh: false,
            updated_albums: [],
          };
        },
      };
    };
    context.waitForBrowserTimeout = async () => {};
    context.showRepairAlert = () => {};
    context.settleTagEditViewMutation = () => {};
    context.renderView = () => {
      listElement.scrollTop = 0;
    };

    await context.watchSaveTask(taskId, {
      originalAlbum: albumsByKey.get(scenario.selectedKey),
    });

    assert.deepEqual(
      mutationAtPolls,
      [0, 1].map(() => ({
        taskId,
        albumKey: scenario.selectedKey,
        priorScrollTop,
      })),
      `${scenario.name}: mutation ownership must exist before polling and survive an unrelated terminal payload`,
    );
    assert.equal(pollIndex, 2, `${scenario.name}: the unrelated task must not settle this mutation`);
    assert.deepEqual(loadedTaskIds, [taskId], `${scenario.name}: only the matching terminal task may refresh`);
    assert.equal(context.state.utility.selectedProblematicKey, scenario.expectedSelectedKey, scenario.name);
    assert.equal(listElement.scrollTop, priorScrollTop, `${scenario.name}: list scroll must be restored after refresh`);
    assert.equal(context.state.utility.problematicMutation, null, `${scenario.name}: settled mutation state must be cleared`);
  }
});

test('a completed save that answered with its Problematic Files entry reads no whole list afterwards', async () => {
  for (const problematicEntryApplied of [true, false]) {
    const context = loadHelpers();
    const reads = [];
    context.state.utility = { activeTab: 'problematic-files', loaded: true, loading: false, problematicFiles: [] };
    context.getUtilityModalElements = () => ({ list: { scrollTop: 0 } });
    context.loadProblematicFiles = async (force) => { reads.push(force); return []; };
    context.waitForBrowserTimeout = async () => {};
    context.showRepairAlert = () => {};
    context.settleTagEditViewMutation = () => {};
    context.renderView = () => {};

    await context.watchSaveTask('saved-task', {
      problematicMutationOriginKey: '',
      problematicEntryApplied,
      terminalPayload: { ok: true, task_id: 'saved-task', status: 'completed', requires_view_refresh: false, updated_albums: [] },
    });

    assert.deepEqual(reads, problematicEntryApplied ? [] : [true]);
  }
});

test('Problematic Files mutation follows the retained source album when a structural edit changes its key', async () => {
  const context = loadHelpers();
  const retainedTrackPath = 'C:/Music/Rarity/02 - Remain Editable.mp3';
  const originalAlbum = {
    key: 'rarity-before-edit',
    name: 'Two Track Rarity Fixture',
    tracks: [
      { path: 'C:/Music/Rarity/01 - Apply Rarity Here.mp3' },
      { path: retainedTrackPath },
    ],
  };
  const unrelatedAlbum = {
    key: 'unrelated-neighbor',
    name: 'Unrelated Neighbor',
    detail_loaded: true,
    track_paths: ['C:/Music/Unrelated/01 - Track.mp3'],
  };
  const retainedAlbum = {
    key: 'rarity-after-edit',
    name: 'Two Track Rarity Fixture',
    detail_loaded: true,
    track_paths: [retainedTrackPath],
  };
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    problematicFiles: [unrelatedAlbum, originalAlbum],
    selectedProblematicKey: originalAlbum.key,
    pinnedProblematicKey: originalAlbum.key,
  };
  context.getUtilityModalElements = () => ({ list: { scrollTop: 0, scrollHeight: 0, clientHeight: 0 } });
  context.renderUtilityModalContent = () => {};

  context.claimProblematicSaveTaskMutation('structural-key-change', originalAlbum);
  assert.equal(context.state.utility.pinnedProblematicKey, '', 'the mutation refresh must be allowed to remove the stale key');
  context.state.utility.problematicFiles = [unrelatedAlbum, retainedAlbum];
  await context.settleProblematicSaveTaskMutation('structural-key-change', { reconcileSelection: true });

  assert.equal(
    context.state.utility.selectedProblematicKey,
    retainedAlbum.key,
    'a surviving track must keep the edited logical album selected before neighbor fallback',
  );
});

test('a save entry settles a filtered Problematic Files mutation at once: the album leaves and nothing is selected', async () => {
  const context = loadHelpers();
  const album = (key, name, reasons) => ({
    key,
    name,
    album_artist: 'Artist',
    detail_loaded: true,
    problem_reasons: reasons,
    tracks: [{ path: `C:/Music/${name}/01 Track.flac` }],
  });
  const above = album('album-a', 'Album A', ['Missing year']);
  const hidden = album('album-b', 'Album B', ['Missing cover']);
  const edited = album('album-c', 'Album C', ['Missing year', 'Missing cover']);
  const below = album('album-d', 'Album D', ['Missing year']);
  const loadedDetails = [];
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    problematicFiles: [above, hidden, edited, below],
    selectedProblemFilters: ['Missing year'],
    // The filter's server answer has arrived (its matches are loaded rows here).
    problematicServerSearchSettledQuery: JSON.stringify(['', ['Missing year']]),
    problematicServerSearchItems: [],
    selectedProblematicKey: edited.key,
  };
  context.getUtilityModalElements = () => ({ list: { scrollTop: 0, scrollHeight: 0, clientHeight: 0 } });
  context.renderUtilityModalContent = () => {};
  context.loadProblematicAlbumDetail = async (key) => { loadedDetails.push(key); };

  context.claimProblematicSaveTaskMutation('year-saved', edited);
  // The year is saved: the album keeps only its cover problem, under a key with the new year.
  const savedEntry = { ...album('album-c-1999', 'Album C', ['Missing cover']), tracks: edited.tracks };
  await context.settleProblematicSaveTaskMutation('year-saved', { reconcileSelection: true, problematicAlbum: savedEntry });

  assert.equal(context.state.utility.problematicMutation, null);
  assert.deepEqual(
    Array.from(context.state.utility.problematicFiles, (item) => item.key),
    ['album-a', 'album-b', 'album-c-1999', 'album-d'],
  );
  assert.deepEqual(Array.from(context.getFilteredProblematicAlbums(), (item) => item.key), ['album-a', 'album-d']);
  assert.equal(context.state.utility.selectedProblematicKey, '', 'no other album is selected in its place');
  assert.equal(context.state.utility.problematicSelectionCleared, true);
  assert.deepEqual(loadedDetails, []);

  context.state.utility.selectedProblematicKey = below.key;
  context.claimProblematicSaveTaskMutation('year-saved-again', below);
  await context.settleProblematicSaveTaskMutation('year-saved-again', { reconcileSelection: true, problematicAlbum: null });
  assert.deepEqual(
    Array.from(context.state.utility.problematicFiles, (item) => item.key),
    ['album-a', 'album-b', 'album-c-1999'],
    'an album with no problem left leaves the list',
  );
  assert.equal(context.state.utility.selectedProblematicKey, '');
});

test('pending Problematic Files mutation preserves explicit sidebar navigation and its newer scroll position', async () => {
  const context = loadHelpers();
  const removedAlbum = {
    key: 'album-removed',
    name: 'Album Removed',
    tracks: [{ path: 'C:/Music/Removed/01 Track.flac' }],
  };
  const explicitAlbum = {
    key: 'album-explicit',
    name: 'Album Explicit',
    detail_loaded: true,
    tracks: [{ path: 'C:/Music/Explicit/01 Track.flac' }],
  };
  const listElement = { scrollTop: 237 };
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    loading: false,
    problematicFiles: [removedAlbum, explicitAlbum],
    selectedProblematicKey: removedAlbum.key,
  };
  context.getUtilityModalElements = () => ({ list: listElement });
  context.renderUtilityModalContent = () => {};
  context.loadProblematicFiles = async () => {
    context.state.utility.problematicFiles = [explicitAlbum];
    return context.state.utility.problematicFiles;
  };
  context.fetch = async () => {
    context.state.utility.selectedProblematicKey = explicitAlbum.key;
    listElement.scrollTop = 411;
    return {
      ok: true,
      async json() {
        return {
          ok: true,
          task_id: 'explicit-navigation-task',
          status: 'completed',
          requires_view_refresh: false,
          updated_albums: [],
        };
      },
    };
  };
  context.showRepairAlert = () => {};
  context.settleTagEditViewMutation = () => {};

  await context.watchSaveTask('explicit-navigation-task', { originalAlbum: removedAlbum });

  assert.equal(
    context.state.utility.selectedProblematicKey,
    explicitAlbum.key,
    'terminal reconciliation must not replace a selection the user made while the mutation was pending',
  );
  assert.equal(
    listElement.scrollTop,
    411,
    'terminal reconciliation must preserve the newer user-controlled sidebar scroll position',
  );
});

test('final-row mutation retains enough list geometry to restore scrollTop 659 after max scroll shrinks to 572', async () => {
  const context = loadHelpers();
  const removedAlbum = {
    key: 'album-removed',
    name: 'Album Removed',
    tracks: [{ path: 'C:/Music/Removed/01 Track.flac' }],
  };
  const survivingAlbum = {
    key: 'album-previous',
    name: 'Album Previous',
    detail_loaded: true,
    tracks: [{ path: 'C:/Music/Previous/01 Track.flac' }],
  };
  let contentHeight = 859;
  let storedScrollTop = 659;
  let retainedContentHeight = 0;
  const retainedNodes = [];
  const listElement = {
    get clientHeight() {
      return Math.max(200, Number.parseFloat(this.style.minHeight) || 0);
    },
    style: { minHeight: '' },
    ownerDocument: {
      createElement() {
        return {
          style: {},
          setAttribute() {},
          remove() {
            retainedContentHeight = 0;
          },
        };
      },
    },
    appendChild(node) {
      retainedNodes.push(node);
      retainedContentHeight = Number.parseFloat(node.style.height || node.style.flexBasis) || 0;
      return node;
    },
    get scrollHeight() {
      return Math.max(contentHeight + retainedContentHeight, this.clientHeight);
    },
    get scrollTop() {
      return storedScrollTop;
    },
    set scrollTop(value) {
      storedScrollTop = Math.min(Number(value) || 0, Math.max(0, this.scrollHeight - this.clientHeight));
    },
  };
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    problematicFiles: [survivingAlbum, removedAlbum],
    selectedProblematicKey: removedAlbum.key,
  };
  context.getUtilityModalElements = () => ({ list: listElement });
  context.renderUtilityModalContent = () => {
    if (!context.state.utility.problematicMutation) contentHeight = 772;
  };

  const mutation = context.claimProblematicSaveTaskMutation('remove-final-row', removedAlbum);
  assert.equal(mutation.priorScrollTop, 659);
  context.state.utility.problematicFiles = [survivingAlbum];
  await context.settleProblematicSaveTaskMutation('remove-final-row', { reconcileSelection: true });

  assert.equal(contentHeight - 200, 572, 'the final row removal must reduce the natural max scroll');
  assert.equal(listElement.scrollTop, 659, 'temporary retained geometry must allow exact scroll restoration');
  assert.equal(retainedNodes.length, 1, 'retained geometry must be scrollable content, not container min-height');
  assert.equal(context.state.utility.selectedProblematicKey, '');
});

test('Problematic Files mutation restores sidebar scroll after deferred browser anchoring', async () => {
  const context = loadHelpers();
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = (callback) => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  const removedAlbum = {
    key: 'album-removed',
    name: 'Album Removed',
    tracks: [{ path: 'C:/Music/Removed/01 Track.flac' }],
  };
  const survivingAlbum = {
    key: 'album-previous',
    name: 'Album Previous',
    detail_loaded: true,
    tracks: [{ path: 'C:/Music/Previous/01 Track.flac' }],
  };
  const listElement = {
    clientHeight: 200,
    scrollHeight: 2000,
    scrollTop: 1266,
  };
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    problematicFiles: [survivingAlbum, removedAlbum],
    selectedProblematicKey: removedAlbum.key,
  };
  context.getUtilityModalElements = () => ({ list: listElement });
  context.renderUtilityModalContent = () => {};

  context.claimProblematicSaveTaskMutation('remove-after-anchor', removedAlbum);
  context.state.utility.problematicFiles = [survivingAlbum];
  await context.settleProblematicSaveTaskMutation('remove-after-anchor', { reconcileSelection: true });
  assert.equal(listElement.scrollTop, 1266, 'the synchronous restore should preserve the owned position');

  listElement.scrollTop = 0;
  assert.equal(scheduledFrames.length, 1, 'the restore must survive browser scroll anchoring on the next frame');
  scheduledFrames.shift()();
  assert.equal(listElement.scrollTop, 1266);

  listElement.scrollTop = 0;
  assert.equal(scheduledFrames.length, 1, 'a second bounded frame must survive late layout anchoring');
  scheduledFrames.shift()();
  assert.equal(listElement.scrollTop, 1266);
});

test('Problematic Files mutation preserves sidebar scroll when list geometry shrinks on the next frame', async () => {
  const context = loadHelpers();
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = (callback) => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  const removedAlbum = {
    key: 'album-removed',
    name: 'Album Removed',
    tracks: [{ path: 'C:/Music/Removed/01 Track.flac' }],
  };
  const survivingAlbum = {
    key: 'album-previous',
    name: 'Album Previous',
    detail_loaded: true,
    tracks: [{ path: 'C:/Music/Previous/01 Track.flac' }],
  };
  let contentHeight = 2000;
  let storedScrollTop = 1266;
  let retainedNode = null;
  const listElement = {
    clientHeight: 200,
    ownerDocument: {
      createElement() {
        return {
          style: {},
          setAttribute() {},
          remove() {
            retainedNode = null;
          },
        };
      },
    },
    appendChild(node) {
      retainedNode = node;
      return node;
    },
    get scrollHeight() {
      const retainedHeight = Number.parseFloat(retainedNode?.style?.height || '') || 0;
      return Math.max(contentHeight + retainedHeight, this.clientHeight);
    },
    get scrollTop() {
      return storedScrollTop;
    },
    set scrollTop(value) {
      storedScrollTop = Math.min(Number(value) || 0, Math.max(0, this.scrollHeight - this.clientHeight));
    },
  };
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    problematicFiles: [survivingAlbum, removedAlbum],
    selectedProblematicKey: removedAlbum.key,
  };
  context.getUtilityModalElements = () => ({ list: listElement });
  context.renderUtilityModalContent = () => {};

  context.claimProblematicSaveTaskMutation('remove-before-layout', removedAlbum);
  context.state.utility.problematicFiles = [survivingAlbum];
  await context.settleProblematicSaveTaskMutation('remove-before-layout', { reconcileSelection: true });
  assert.equal(listElement.scrollTop, 1266);

  contentHeight = 1300;
  listElement.scrollTop = 1266;
  assert.equal(listElement.scrollTop, 1100, 'the delayed layout shrink should initially clamp the list');
  assert.equal(scheduledFrames.length, 1);
  scheduledFrames.shift()();

  assert.equal(listElement.scrollTop, 1266, 'retained geometry must restore the exact owned position');
  assert.equal(listElement.scrollHeight, 2000, 'the pre-mutation list geometry must remain available');
  assert.equal(scheduledFrames.length, 1);
  scheduledFrames.shift()();
});

test('watchSaveTask reloads Problematic Files after an in-flight stale load settles', async () => {
  const context = loadHelpers();
  const loadEvents = [];
  let resolveStaleLoad;
  const staleLoadPromise = new Promise((resolve) => {
    resolveStaleLoad = () => {
      loadEvents.push({ phase: 'stale-settled' });
      context.state.utility.loading = false;
      context.state.utility.problematicFiles = [{
        key: 'studio-records-4',
        name: 'Studio Records4',
      }];
      resolve(context.state.utility.problematicFiles);
    };
  });
  context.state.ui = { viewStateRevision: 91 };
  context.state.utility = {
    loaded: false,
    loading: true,
    loadPromise: staleLoadPromise,
    problematicFiles: [],
  };
  context.buildApiUrl = () => '/view-data?surface=albums&artist=DDT';
  context.fetchAndRender = async () => true;
  context.loadProblematicFiles = async (force) => {
    if (context.state.utility.loading) {
      loadEvents.push({ force, phase: 'reused-stale' });
      return context.state.utility.loadPromise;
    }
    loadEvents.push({ force, phase: 'authoritative' });
    context.state.utility.loaded = true;
    context.state.utility.problematicFiles = [
      {
        key: 'studio-records-4',
        name: 'Studio Records4',
      },
      {
        key: 'studio-records-5',
        name: 'Studio Records5',
      },
    ];
    return context.state.utility.problematicFiles;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      context.state.ui.viewStateRevision = 92;
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [],
        updated_problematic_album: null,
      };
    },
  });
  context.showRepairAlert = () => {};
  context.settleTagEditViewMutation = () => {};

  const watchPromise = context.watchSaveTask('studio-records-split-5-racing-load', {
    originatingViewStateRevision: 91,
  });
  await new Promise((resolve) => setImmediate(resolve));
  resolveStaleLoad();
  await watchPromise;

  const staleSettledIndex = loadEvents.findIndex((event) => event.phase === 'stale-settled');
  const authoritativeIndex = loadEvents.findIndex((event) => event.phase === 'authoritative');
  assert.notEqual(staleSettledIndex, -1);
  assert.ok(
    authoritativeIndex > staleSettledIndex,
    'save completion must force a new authoritative load after the stale in-flight promise settles',
  );
  assert.deepEqual(
    loadEvents
      .filter((event) => event.phase === 'authoritative')
      .map((event) => event.force),
    [true],
  );
  assert.deepEqual(
    Array.from(context.state.utility.problematicFiles, (album) => album.name),
    ['Studio Records4', 'Studio Records5'],
  );
});

test('watchSaveTask replaces mounted cards from one canonical identity-change payload', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Local Reconcile\\Album\\01 Track.flac';
  const originalAlbum = {
    key: 'local-reconcile-album',
    name: 'Album',
    album_artist: 'Local Reconcile',
    tracks: [{ path: trackPath, title: 'Before' }],
  };
  const finalizedAlbum = {
    ...originalAlbum,
    key: 'local-reconcile-renamed',
    album_ref: 'local-reconcile-renamed-ref',
    request_key: 'postgres-local-reconcile-renamed',
    identity_key: 'postgres-local-reconcile-renamed',
    name: 'Renamed Album',
    tracks: [
      { path: trackPath, title: 'After' },
      {
        path: 'D:\\Synthetic Music\\Local Reconcile\\Destination\\02 Existing.flac',
        title: 'Existing destination track',
      },
    ],
  };
  const renderOptions = [];
  const refreshCalls = [];
  const selectedArtistGroups = [{
    artist: 'Local Reconcile',
    albums: [originalAlbum],
  }];
  context.state.view.selected_artist = 'Local Reconcile';
  context.state.view.primary_artist_groups = selectedArtistGroups;
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = selectedArtistGroups;
  context.buildApiUrl = () => '/view-data?surface=albums&artist=Local%20Reconcile';
  context.fetchAndRender = async (...args) => {
    refreshCalls.push(args);
    throw new Error('A canonical identity-change payload must not start a second refresh.');
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [finalizedAlbum],
      };
    },
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: true } : null
  );
  context.renderView = (options) => renderOptions.push(options);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('local-identity-reconcile-task', {
    originalAlbum,
    tagEdits: {
      [trackPath]: { album: 'Renamed Album' },
    },
  });

  assert.equal(
    renderOptions.length,
    1,
    'the canonical terminal payload must render exactly once',
  );
  assert.deepEqual(refreshCalls, []);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.primary_artist_groups[0].albums)),
    [finalizedAlbum],
    'the selected-artist renderer input must preserve canonical destination membership',
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.artist_groups[0].albums)),
    [finalizedAlbum],
    'the chronological/fallback renderer input must preserve canonical destination membership',
  );
});

test('watchSaveTask adopts one canonical terminal payload without a second view refresh', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Queued Rename\\01 Track.mp3';
  const staleAlbum = {
    key: 'queued-rename::old::2025',
    album_ref: 'queued-rename::old::2025',
    name: 'Old Album',
    album_artist: 'Queued Rename',
    year: 2025,
    preview_only: false,
    tracks: [{ path: trackPath, title: 'Hydrated Track' }],
  };
  const canonicalAlbum = {
    key: 'queued-rename::new::2026',
    album_ref: 'queued-rename::new::2026',
    request_key: 'postgres::queued-rename::new::2026',
    identity_key: 'postgres::queued-rename::new::2026',
    name: 'New Album',
    album_artist: 'Queued Rename',
    year: 2026,
    preview_only: true,
    tracks: [{ path: trackPath }],
  };
  const renderSnapshots = [];
  const modalRenders = [];
  const alerts = [];
  const problematicLoads = [];
  let viewRefreshCount = 0;
  const groups = [{ artist: 'Queued Rename', albums: [staleAlbum] }];
  context.state.ui = { viewStateRevision: 12 };
  context.state.view.selected_artist = 'Queued Rename';
  context.state.view.primary_artist_groups = groups;
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = groups;
  context.state.modalReleases = [staleAlbum];
  context.state.modalReleaseIndex = 0;
  context.state.utility = {
    loaded: true,
    loading: false,
    problematicFiles: [{ key: staleAlbum.key, name: staleAlbum.name }],
  };
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: false } : null
  );
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.buildApiUrl = () => '/view-data?surface=albums&artist=Queued%20Rename';
  context.fetchAndRender = async () => {
    viewRefreshCount += 1;
    throw new Error('Canonical terminal albums already own reconciliation.');
  };
  context.loadProblematicFiles = async (force) => {
    problematicLoads.push(force);
    return context.state.utility.problematicFiles;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
          reconciliation_pending: true,
          warnings: [
            'Canonical album reconciliation unavailable after persistence committed.',
          ],
        updated_albums: [canonicalAlbum],
      };
    },
  });
  context.renderView = (options) => {
    renderSnapshots.push({
      albums: context.state.view.artist_groups[0].albums.map((album) => album.key),
      options,
    });
  };
  context.cacheHydratedTrackModalAlbum = () => {};
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => modalRenders.push(album);
  context.showRepairAlert = (...args) => alerts.push(args);
  context.settleTagEditViewMutation = () => {};

  context.showRepairAlert('Tag changes queued. Finalizing library view...', 'info', null);

  await context.watchSaveTask('queued-rename-terminal', {
    originalAlbum: staleAlbum,
    originatingViewStateRevision: 12,
    tagEditAlert: {
      completionMessage: 'Saved changes to 1 track in “New Album”.',
    },
    tagEdits: {
      [trackPath]: { album: 'New Album', year: '2026' },
    },
  });

  assert.equal(viewRefreshCount, 0, 'canonical terminal adoption must not start a second gallery refresh');
  assert.deepEqual(problematicLoads, [true]);
  assert.equal(renderSnapshots.length, 1, 'the terminal payload must render exactly once');
  assert.deepEqual(
    JSON.parse(JSON.stringify(renderSnapshots[0].albums)),
    [canonicalAlbum.key],
  );
  assert.equal(context.state.view.artist_groups[0].albums[0].key, canonicalAlbum.key);
  assert.equal(context.state.view.artist_groups[0].albums.some((album) => album.key === staleAlbum.key), false);
  assert.equal(modalRenders.length, 1);
  assert.equal(modalRenders[0].key, canonicalAlbum.key);
  assert.deepEqual(
    Array.from(modalRenders[0].tracks, (track) => track.title),
    ['Hydrated Track'],
    'canonical identity adoption must retain hydrated modal membership',
  );
  assert.deepEqual(JSON.parse(JSON.stringify(alerts)), [
    ['Tag changes queued. Finalizing library view...', 'info', null],
    [
        'Saved changes to 1 track in “New Album”. Canonical album reconciliation unavailable after persistence committed.',
        'warning',
        8000,
        { title: 'Tags saved with warning' },
    ],
  ]);
});

test('watchSaveTask reconciles a provided terminal payload without polling and emits one final success', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Terminal Artist\\Old Album\\01 Track.mp3';
  const originalAlbum = {
    key: 'terminal-artist::old-album::2025',
    name: 'Old Album',
    album_artist: 'Terminal Artist',
    year: 2025,
    tracks: [{ path: trackPath, title: 'Track' }],
  };
  const canonicalAlbum = {
    key: 'terminal-artist::new-album::2026',
    name: 'New Album',
    album_artist: 'Terminal Artist',
    year: 2026,
    tracks: [{ path: trackPath, title: 'Track' }],
  };
  const mutationClaim = {};
  const alerts = [];
  const settledClaims = [];
  const invalidatedAlbums = [];
  let canonicalRefreshCount = 0;
  let saveTaskFetchCount = 0;
  context.state.ui = { viewStateRevision: 7 };
  context.state.view.artist_groups = [{ artist: 'Terminal Artist', albums: [originalAlbum] }];
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.fetch = async () => {
    saveTaskFetchCount += 1;
    throw new Error('A provided terminal payload must not be fetched again.');
  };
  context.waitForBrowserTimeout = async () => {};
  context.buildApiUrl = () => '/view-data?surface=albums&artist=Terminal%20Artist';
  context.fetchAndRender = async () => {
    canonicalRefreshCount += 1;
    context.state.view.artist_groups = [{ artist: 'Terminal Artist', albums: [canonicalAlbum] }];
    return true;
  };
  context.showRepairAlert = (...args) => alerts.push(args);
  context.invalidateHydratedTrackModalAlbumDetails = (albums) => {
    invalidatedAlbums.push(...albums);
  };
  context.tagEditViewMutationStillOwnsResources = (claim) => claim === mutationClaim;
  context.settleTagEditViewMutation = (claim) => settledClaims.push(claim);

  await context.watchSaveTask('completed-refresh-task', {
    originalAlbum,
    originatingViewStateRevision: 7,
    tagEditMutationClaim: mutationClaim,
    tagEdits: { [trackPath]: { album: 'New Album', year: '2026' } },
    tagEditAlert: { completionMessage: 'Saved changes to 1 track in “Old Album”.' },
    problematicMutationOriginKey: '',
    terminalPayload: {
      ok: true,
      task_id: 'completed-refresh-task',
      status: 'completed',
      requires_view_refresh: true,
      updated_albums: [],
    },
  });

  assert.equal(saveTaskFetchCount, 0);
  assert.equal(canonicalRefreshCount, 1);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, canonicalAlbum.key);
  assert.equal(invalidatedAlbums.includes(originalAlbum), true);
  assert.equal(invalidatedAlbums.includes(canonicalAlbum), true);
  assert.deepEqual(JSON.parse(JSON.stringify(alerts)), [[
    'Saved changes to 1 track in “Old Album”.',
    'success',
    2000,
    { title: 'Tags updated' },
  ]]);
  assert.deepEqual(settledClaims, [mutationClaim]);
});

test('watchSaveTask keeps full restored source membership when canonical refresh finishes with its modal open', async () => {
  const context = loadHelpers();
  const existingPath = 'D:\\Synthetic Music\\DDT\\Studio Records\\05 Existing.mp3';
  const restoredPath = 'D:\\Synthetic Music\\DDT\\Studio Records\\04 Restored.mp3';
  const suffixAlbum = {
    key: 'ddt::studio-records4',
    name: 'Studio Records4',
    album_artist: 'DDT',
    year: 1999,
    preview_only: false,
    tracks: [{ path: restoredPath, title: 'Restored' }],
  };
  const restoredSource = {
    key: 'ddt::studio-records',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 1999,
    preview_only: false,
    tracks: [
      { path: restoredPath, title: 'Restored' },
      { path: existingPath, title: 'Existing' },
    ],
  };
  const oneTrackOptimisticSource = {
    ...restoredSource,
    tracks: [{ path: restoredPath, title: 'Restored' }],
  };
  const compactCanonicalSource = {
    ...restoredSource,
    preview_only: true,
    track_count_preview: 2,
    track_paths: [restoredPath, existingPath],
    tracks: [],
  };
  const renderedAlbums = [];
  const cachedAlbums = [];
  context.state.view.selected_artist = 'DDT';
  context.state.view.related_artists = [];
  context.state.view.primary_artist_groups = [{ artist: 'DDT', albums: [restoredSource] }];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = context.state.view.primary_artist_groups;
  context.state.modalReleases = [suffixAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.buildApiUrl = () => '/view-data?surface=albums&artist=DDT';
  context.fetch = async () => {
    throw new Error('A provided terminal payload must not poll save-task status.');
  };
  context.fetchAndRender = async () => {
    context.state.view.primary_artist_groups = [{ artist: 'DDT', albums: [compactCanonicalSource] }];
    context.state.view.artist_groups = context.state.view.primary_artist_groups;
    return true;
  };
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.cacheHydratedTrackModalAlbum = (albumKey, album) => {
    cachedAlbums.push({ albumKey, album });
  };
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('restore-terminal-task', {
    originalAlbum: suffixAlbum,
    optimisticAlbums: [oneTrackOptimisticSource],
    tagEdits: { [restoredPath]: { album: 'Studio Records' } },
    terminalPayload: {
      ok: true,
      task_id: 'restore-terminal-task',
      status: 'completed',
      requires_view_refresh: true,
      updated_albums: [],
    },
  });

  assert.equal(renderedAlbums.length, 1);
  assert.deepEqual(
    Array.from(renderedAlbums[0].tracks, (track) => track.path),
    [restoredPath, existingPath],
    'the canonical preview must retain the pre-refresh hydrated source membership while the modal stays open',
  );
  const sourceCache = cachedAlbums.find(({ albumKey }) => albumKey === compactCanonicalSource.key);
  assert.ok(sourceCache);
  assert.deepEqual(
    Array.from(sourceCache.album.tracks, (track) => track.path),
    [restoredPath, existingPath],
  );
});

test('watchSaveTask does not replace a newly hydrated post-edit modal with an empty canonical preview', async () => {
  const context = loadHelpers();
  const originalTracks = Array.from({ length: 13 }, (_value, index) => ({
    path: `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 1).padStart(2, '0')}.mp3`,
    title: `Studio Track ${index + 1}`,
  }));
  const originalAlbum = {
    key: 'ddt::studio-records-before-split',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 1999,
    preview_only: false,
    track_count_preview: 13,
    tracks: originalTracks,
  };
  const currentHydratedSource = {
    ...originalAlbum,
    key: 'ddt::studio-records-current-modal',
    track_count_preview: 12,
    tracks: originalTracks.slice(1),
  };
  const compactCanonicalSource = {
    ...originalAlbum,
    key: 'ddt::studio-records-canonical',
    request_key: 'ddt::studio-records-canonical-request',
    identity_key: 'ddt::studio-records-canonical-identity',
    preview_only: true,
    track_count_preview: 12,
    track_paths: currentHydratedSource.tracks.map((track) => track.path),
    tracks: [],
  };
  const renderedAlbums = [];
  context.state.view.selected_artist = 'DDT';
  context.state.view.related_artists = [];
  context.state.view.primary_artist_groups = [{ artist: 'DDT', albums: [compactCanonicalSource] }];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = context.state.view.primary_artist_groups;
  context.state.modalReleases = [currentHydratedSource];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.buildApiUrl = () => '/view-data?surface=albums&artist=DDT';
  context.fetch = async () => {
    throw new Error('A provided terminal payload must not poll save-task status.');
  };
  context.fetchAndRender = async () => {
    context.state.view.primary_artist_groups = [{ artist: 'DDT', albums: [compactCanonicalSource] }];
    context.state.view.artist_groups = context.state.view.primary_artist_groups;
    return true;
  };
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.cacheHydratedTrackModalAlbum = () => {};
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('split-terminal-task', {
    originalAlbum,
    optimisticAlbums: [currentHydratedSource],
    tagEdits: { [originalTracks[0].path]: { album: 'Studio Records5' } },
    terminalPayload: {
      ok: true,
      task_id: 'split-terminal-task',
      status: 'completed',
      requires_view_refresh: true,
      updated_albums: [],
    },
  });

  assert.equal(renderedAlbums.length, 1);
  assert.equal(renderedAlbums[0].preview_only, false);
  assert.deepEqual(
    Array.from(renderedAlbums[0].tracks, (track) => track.path),
    currentHydratedSource.tracks.map((track) => track.path),
    'the terminal refresh must preserve the source details loaded after the edit response arrived',
  );
});

test('watchSaveTask keeps optimistic state without an error when polling exhausts on running status', async () => {
  const context = loadHelpers();
  const alerts = [];
  const settledClaims = [];
  const releasedClaims = [];
  let fetchCount = 0;
  context.fetch = async () => {
    fetchCount += 1;
    return {
      ok: true,
      async json() {
        return { ok: true, status: 'running' };
      },
    };
  };
  context.waitForBrowserTimeout = async () => {};
  context.showRepairAlert = (...args) => alerts.push(args);
  context.settleTagEditViewMutation = (claim) => settledClaims.push(claim);
  context.releaseFailedTagEditViewMutation = (claim) => releasedClaims.push(claim);

  context.showRepairAlert('Tag changes queued. Finalizing library view...', 'info', null);

  await context.watchSaveTask('never-terminal');

  assert.equal(fetchCount, 120);
  assert.deepEqual(JSON.parse(JSON.stringify(alerts)), [
    ['Tag changes queued. Finalizing library view...', 'info', null],
    [
      'Your edits remain queued.',
      'info',
      8000,
      { title: 'Tags still updating', dismissible: true },
    ],
  ]);
  assert.equal(settledClaims.length, 1, 'poll exhaustion must retain the optimistic result');
  assert.deepEqual(releasedClaims, [], 'running status must not use failed-task cleanup');
  assert.equal(
    alerts.some(([, kind]) => kind === 'error'),
    false,
    'running status without a server error must not emit an error alert',
  );
});

test('watchSaveTask does not let an exhausted older edit overwrite a newer notification', async () => {
  const context = loadHelpers();
  const alerts = [];
  let fetchCount = 0;
  context.fetch = async () => {
    fetchCount += 1;
    return { ok: true, async json() { return { ok: true, status: 'running' }; } };
  };
  context.waitForBrowserTimeout = async () => {};
  context.showRepairAlert = (...args) => alerts.push(args);
  context.tagEditViewMutationStillOwnsResources = () => false;
  context.settleTagEditViewMutation = () => {};

  await context.watchSaveTask('superseded-task', { tagEditMutationClaim: {} });

  assert.equal(fetchCount, 120);
  assert.deepEqual(alerts, []);
});

test('watchSaveTask preserves finalized raw credits for album-only splits', async () => {
  const context = loadHelpers();
  const movedPath = 'D:\\Music\\ДДТ\\Студийные записи\\01 Moved.flac';
  const siblingPath = 'D:\\Music\\ДДТ\\Студийные записи\\02 Sibling.flac';
  const originalAlbum = {
    key: 'ддт::студийные записи::1988',
    name: 'Студийные записи',
    album_artist: 'Юрий Шевчук / ДДТ',
    year: 1988,
    tracks: [
      { path: movedPath, title: 'Moved', album_artist: 'Юрий Шевчук / ДДТ' },
      { path: siblingPath, title: 'Sibling', album_artist: 'Юрий Шевчук / ДДТ' },
    ],
  };
  const finalizedSource = {
    key: 'raw-credit::студийные записи::1988',
    name: 'Студийные записи',
    album_artist: 'Юрий Шевчук / ДДТ',
    year: 1988,
    tracks: [{
      path: siblingPath,
      title: 'Sibling',
      album_artist: 'Юрий Шевчук / ДДТ',
    }],
  };
  const finalizedSuffix = {
    key: 'raw-credit::студийные записи2::1988',
    name: 'Студийные записи2',
    album_artist: 'Юрий Шевчук / ДДТ',
    year: 1988,
    tracks: [{
      path: movedPath,
      title: 'Moved',
      album_artist: 'Юрий Шевчук / ДДТ',
    }],
  };
  const tagEdits = {
    [movedPath]: { album: finalizedSuffix.name },
  };
  const canonicalCompactSource = {
    ...finalizedSource,
    request_key: 'postgres-raw-credit-source',
    identity_key: 'postgres-raw-credit-source',
    edition: 'Original',
    cover_ref: 'D:\\Music\\DDT\\Studio Records\\source-cover.jpg',
    preview_only: true,
    track_count_preview: 1,
    tracks: [],
  };
  const canonicalCompactSuffix = {
    ...finalizedSuffix,
    request_key: 'postgres-raw-credit-suffix',
    identity_key: 'postgres-raw-credit-suffix',
    edition: 'Original',
    cover_ref: 'D:\\Music\\DDT\\Studio Records\\suffix-cover.jpg',
    preview_only: true,
    track_count_preview: 1,
    tracks: [],
  };
  Object.assign(finalizedSource, {
    request_key: canonicalCompactSource.request_key,
    identity_key: canonicalCompactSource.identity_key,
    edition: canonicalCompactSource.edition,
    cover_ref: canonicalCompactSource.cover_ref,
    preview_only: false,
    track_count_preview: 1,
  });
  Object.assign(finalizedSuffix, {
    request_key: canonicalCompactSuffix.request_key,
    identity_key: canonicalCompactSuffix.identity_key,
    edition: canonicalCompactSuffix.edition,
    cover_ref: canonicalCompactSuffix.cover_ref,
    preview_only: false,
    track_count_preview: 1,
  });
  const tagEditMutationClaim = context.claimTagEditViewMutation(
    originalAlbum,
    [movedPath],
    tagEdits,
  );
  const refreshCalls = [];
  const localRenderSnapshots = [];
  const sourceGroup = {
    artist: 'ДДТ',
    albums: [{
      ...originalAlbum,
      album_artist: 'Юрий Шевчук / ДДТ',
    }],
  };
  context.state.view.selected_artist = 'ДДТ';
  context.state.view.selected_artist_family_display_mode = 'grouped';
  context.state.view.related_artists = [];
  context.state.view.primary_artist_groups = [sourceGroup];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [sourceGroup];
  context.state.ui = { viewStateRevision: 71 };
  context.state.modalReleases = [originalAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: false } : null
  );
  context.buildApiUrl = () => '/view-data?surface=albums&artist=DDT';
  context.fetchAndRender = async (...args) => {
    refreshCalls.push(args);
    throw new Error('Canonical terminal raw-credit albums must not start a second refresh.');
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [finalizedSource, finalizedSuffix],
      };
    },
  });
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.cacheHydratedTrackModalAlbum = () => {};
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = () => {};
  context.renderView = () => {
    localRenderSnapshots.push(JSON.parse(JSON.stringify(
      context.state.view.artist_groups.flatMap((group) => group.albums),
    )));
  };
  context.showRepairAlert = () => {};

  await context.watchSaveTask('raw-credit-album-only-task', {
    originalAlbum,
    originatingViewStateRevision: 71,
    tagEditMutationClaim,
    projectedAlbumArtist: 'Юрий Шевчук / ДДТ',
    tagEdits: {
      [movedPath]: { album: 'Студийные записи2' },
    },
  });

  assert.deepEqual(refreshCalls, []);
  assert.equal(localRenderSnapshots.length, 1);
  const reconciledAlbums = localRenderSnapshots[0];
  assert.deepEqual(
    JSON.parse(JSON.stringify(reconciledAlbums.map((album) => ({
      albumArtist: album.album_artist,
      name: album.name,
      trackAlbumArtists: album.tracks.map((track) => track.album_artist),
    })).sort((left, right) => left.name.localeCompare(right.name)))),
    [
      {
        albumArtist: 'Юрий Шевчук / ДДТ',
        name: 'Студийные записи',
        trackAlbumArtists: ['Юрий Шевчук / ДДТ'],
      },
      {
        albumArtist: 'Юрий Шевчук / ДДТ',
        name: 'Студийные записи2',
        trackAlbumArtists: ['Юрий Шевчук / ДДТ'],
      },
    ],
  );
  const canonicalHydratedAlbums = context.state.view.artist_groups[0].albums;
  assert.equal(canonicalHydratedAlbums.length, 2);
  assert.deepEqual(
    JSON.parse(JSON.stringify(canonicalHydratedAlbums.map((album) => ({
      requestKey: album.request_key,
      identityKey: album.identity_key,
      edition: album.edition,
      coverRef: album.cover_ref,
      previewOnly: album.preview_only,
      trackCount: album.track_count_preview,
      trackPaths: album.tracks.map((track) => track.path),
    })))),
    [{
      requestKey: canonicalCompactSource.request_key,
      identityKey: canonicalCompactSource.identity_key,
      edition: canonicalCompactSource.edition,
      coverRef: canonicalCompactSource.cover_ref,
      previewOnly: false,
      trackCount: 1,
      trackPaths: [siblingPath],
    }, {
      requestKey: canonicalCompactSuffix.request_key,
      identityKey: canonicalCompactSuffix.identity_key,
      edition: canonicalCompactSuffix.edition,
      coverRef: canonicalCompactSuffix.cover_ref,
      previewOnly: false,
      trackCount: 1,
      trackPaths: [movedPath],
    }],
  );
  assert.equal(context.state.modalReleases[0].name, 'Студийные записи');
  assert.equal(context.state.modalReleases[0].request_key, 'postgres-raw-credit-source');
  assert.equal(context.state.modalReleases[0].identity_key, 'postgres-raw-credit-source');
  assert.equal(context.state.modalReleases[0].edition, 'Original');
  assert.equal(context.state.modalReleases[0].cover_ref, canonicalCompactSource.cover_ref);
  assert.equal(context.state.modalReleases[0].track_count_preview, 1);
  assert.equal(context.state.modalReleases[0].preview_only, false);
  assert.equal(
    context.state.modalReleases[0].tracks[0].album_artist,
    finalizedSource.tracks[0].album_artist,
  );
  assert.deepEqual(
    Array.from(context.state.modalReleases[0].tracks, (track) => track.path),
    [siblingPath],
  );
});

test('watchSaveTask honors an explicit album_artist edit in finalized raw-credit payloads', async () => {
  const context = loadHelpers();
  const movedPath = 'D:\\Music\\ДДТ\\Студийные записи\\01 Moved.flac';
  const siblingPath = 'D:\\Music\\ДДТ\\Студийные записи\\02 Sibling.flac';
  const originalAlbum = {
    key: 'ддт::студийные записи::1988',
    name: 'Студийные записи',
    album_artist: 'Юрий Шевчук / ДДТ',
    year: 1988,
    tracks: [
      { path: movedPath, title: 'Moved', album_artist: 'Юрий Шевчук / ДДТ' },
      { path: siblingPath, title: 'Sibling', album_artist: 'Юрий Шевчук / ДДТ' },
    ],
  };
  const finalizedSource = {
    ...originalAlbum,
    tracks: [originalAlbum.tracks[1]],
  };
  const finalizedSuffix = {
    key: 'raw-credit::студийные записи2::1988',
    name: 'Студийные записи2',
    album_artist: 'Юрий Шевчук / ДДТ',
    year: 1988,
    tracks: [{
      path: movedPath,
      title: 'Moved',
      album_artist: 'Юрий Шевчук / ДДТ',
    }],
  };
  const unaffectedDdtAlbum = {
    key: 'ддт::публикация::1987',
    name: 'Публикация',
    album_artist: 'Юрий Шевчук / ДДТ',
    year: 1987,
    tracks: [{
      path: 'D:\\Music\\ДДТ\\Публикация\\01 Publication.flac',
      title: 'Publication',
      album_artist: 'Юрий Шевчук / ДДТ',
    }],
  };
  const unaffectedFamilyAlbum = {
    key: 'юрий-шевчук::сольный::2008',
    name: 'Сольный',
    album_artist: 'Юрий Шевчук',
    year: 2008,
    tracks: [{
      path: 'D:\\Music\\Юрий Шевчук\\Сольный\\01 Solo.flac',
      title: 'Solo',
      album_artist: 'Юрий Шевчук',
    }],
  };
  const sourceGroup = {
    artist: 'ДДТ',
    artist_display: 'ДДТ',
    albums: [
      unaffectedDdtAlbum,
      {
        ...originalAlbum,
        album_artist: 'Юрий Шевчук / ДДТ',
      },
    ],
  };
  const familyGroup = {
    artist: 'Юрий Шевчук',
    artist_display: 'Юрий Шевчук',
    albums: [unaffectedFamilyAlbum],
  };
  context.state.view.selected_artist = 'ДДТ';
  context.state.view.selected_artist_family_display_mode = 'grouped';
  context.state.view.related_artists = ['Юрий Шевчук'];
  context.state.view.primary_artist_groups = [sourceGroup];
  context.state.view.family_artist_groups = [familyGroup];
  context.state.view.artist_groups = [sourceGroup, familyGroup];
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: true } : null
  );
  context.fetchAndRender = async () => {
    throw new Error('A finalized split must reconcile locally.');
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: false,
        updated_albums: [finalizedSource, finalizedSuffix],
      };
    },
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.showRepairAlert = () => {};

  await context.watchSaveTask('raw-credit-explicit-artist-task', {
    originalAlbum,
    projectedAlbumArtist: 'Юрий Шевчук / ДДТ',
    tagEdits: {
      [movedPath]: {
        album: 'Студийные записи2',
        album_artist: 'Юрий Шевчук',
      },
    },
  });

  const suffix = context.state.view.artist_groups
    .flatMap((group) => group.albums)
    .find((album) => album.name === 'Студийные записи2');
  assert.equal(suffix?.album_artist, 'Юрий Шевчук');
  assert.equal(suffix?.tracks[0]?.album_artist, 'Юрий Шевчук');
  const suffixGroup = context.state.view.artist_groups.find(
    (group) => group.albums.some((album) => album.name === 'Студийные записи2'),
  );
  assert.equal(suffixGroup?.artist, 'Юрий Шевчук');
  assert.deepEqual(
    JSON.parse(JSON.stringify(
      context.state.view.primary_artist_groups.map((group) => ({
        artist: group.artist,
        albums: group.albums.map((album) => album.name),
      })),
    )),
    [{
      artist: 'ДДТ',
      albums: ['Публикация', 'Студийные записи'],
    }],
    'explicit album-artist edits must not regroup unaffected DDT releases by raw credit',
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(
      context.state.view.family_artist_groups.map((group) => ({
        artist: group.artist,
        albums: group.albums.map((album) => album.name),
      })),
    )),
    [{
      artist: 'Юрий Шевчук',
      albums: ['Студийные записи2', 'Сольный'],
    }],
    'only the explicitly edited destination release migrates to the target family group',
  );
});

test('watchSaveTask patches finalized albums into visible state when canonical refresh fails', async () => {
  const context = loadHelpers();
  const trackPath = 'D:\\Synthetic Music\\Refresh Artist\\Fallback\\01 Track.flac';
  const originalAlbum = {
    key: 'refresh-fallback-album',
    name: 'Fallback',
    album_artist: 'Refresh Artist',
    album_preference: { rating: 8 },
    tracks: [{ path: trackPath, title: 'Track' }],
  };
  const sparseFinalizedAlbum = {
    ...originalAlbum,
    name: 'Fallback Updated',
    album_preference: null,
  };
  const cachedAlbums = [];
  const renderedAlbums = [];
  const refreshCalls = [];
  const renderOptions = [];
  context.state.view.artist_groups = [{
    artist: 'Refresh Artist',
    albums: [originalAlbum],
  }];
  context.state.modalReleases = [originalAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: false } : null
  );
  context.buildApiUrl = () => '/api/library';
  context.fetchAndRender = async (...args) => {
    refreshCalls.push(args);
    return false;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [sparseFinalizedAlbum],
      };
    },
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.cacheHydratedTrackModalAlbum = (albumKey, album) => {
    cachedAlbums.push({ albumKey, album });
  };
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);
  context.renderView = (options) => renderOptions.push(options);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('failed-refresh-task', {
    originalAlbum,
    tagEdits: {
      [trackPath]: { album: 'Fallback Updated' },
    },
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(refreshCalls)),
    [[
      '/api/library',
      false,
      {
        preserveScroll: true,
        preserveGalleryOptionsMenu: true,
        preserveMountedGalleryChildren: true,
        preserveMissingAlbumCoverAuthority: true,
        restartIfSameUrl: true,
      },
    ]],
  );
  assert.strictEqual(
    context.state.view.artist_groups[0].albums[0],
    sparseFinalizedAlbum,
  );
  assert.equal(renderOptions.length, 1);
  assert.equal(renderOptions[0].preserveMountedGalleryChildren, true);
  assert.strictEqual(context.state.modalReleases[0], sparseFinalizedAlbum);
  assert.deepEqual(renderedAlbums, [sparseFinalizedAlbum]);
  assert.equal(cachedAlbums.length, 1);
  assert.strictEqual(cachedAlbums[0].album, sparseFinalizedAlbum);
});

test('watchSaveTask ignores an older stale save-task completion after a newer edit completes', async () => {
  const context = loadHelpers();
  const existingDestinationTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Destination\\00 Existing.flac',
    title: 'Existing',
  };
  const firstMovedTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source\\01 First.flac',
    title: 'First',
  };
  const secondMovedTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source\\02 Second.flac',
    title: 'Second',
  };
  const remainingTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source\\03 Remaining.flac',
    title: 'Remaining',
  };
  const originalSource = {
    key: 'ordering-source',
    name: 'Source',
    album_artist: 'Ordering Artist',
    tracks: [firstMovedTrack, secondMovedTrack, remainingTrack],
  };
  const originalDestination = {
    key: 'ordering-destination',
    name: 'Destination',
    album_artist: 'Ordering Artist',
    tracks: [existingDestinationTrack],
  };
  const afterEditA = [{
    ...originalSource,
    tracks: [secondMovedTrack, remainingTrack],
  }, {
    ...originalDestination,
    tracks: [existingDestinationTrack, firstMovedTrack],
  }];
  const afterEditB = [{
    ...originalSource,
    tracks: [remainingTrack],
  }, {
    ...originalDestination,
    tracks: [existingDestinationTrack, firstMovedTrack, secondMovedTrack],
  }];
  const pendingResponses = new Map();
  context.state.ui = { viewStateRevision: 31 };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'Ordering Artist',
    albums: [originalSource, originalDestination],
  }];
  context.state.modalReleases = [originalDestination];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: false } : null
  );
  context.fetch = (url) => new Promise((resolve) => {
    pendingResponses.set(String(url).split('/').pop(), resolve);
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.cacheHydratedTrackModalAlbum = () => {};
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = () => {};
  context.showRepairAlert = () => {};

  const olderCompletion = context.watchSaveTask('edit-a', {
    originalAlbum: originalSource,
    originatingViewStateRevision: 31,
  });
  const newerCompletion = context.watchSaveTask('edit-b', {
    originalAlbum: afterEditA[0],
    originatingViewStateRevision: 31,
  });
  const completedResponse = (updatedAlbums) => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: false,
        updated_albums: updatedAlbums,
      };
    },
  });

  pendingResponses.get('edit-b')(completedResponse(afterEditB));
  await newerCompletion;
  pendingResponses.get('edit-a')(completedResponse(afterEditA));
  await olderCompletion;

  const finalAlbums = JSON.parse(JSON.stringify(
    context.state.view.artist_groups[0].albums,
  ));
  assert.equal(context.state.view.album_count, 2);
  assert.deepEqual(
    finalAlbums.map((album) => album.key),
    ['ordering-destination', 'ordering-source'],
  );
  assert.deepEqual(
    finalAlbums.find((album) => album.key === 'ordering-source').tracks,
    [remainingTrack],
  );
  assert.deepEqual(
    finalAlbums.find((album) => album.key === 'ordering-destination').tracks,
    [existingDestinationTrack, firstMovedTrack, secondMovedTrack],
  );
  assert.equal(context.state.modalReleases[0].key, 'ordering-destination');
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.modalReleases[0].tracks)),
    [existingDestinationTrack, firstMovedTrack, secondMovedTrack],
  );
});

test('a pending second move supersedes the first move before either save task completes', () => {
  const context = loadHelpers();
  const firstTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source\\01 First.flac',
    title: 'First',
  };
  const secondTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source\\02 Second.flac',
    title: 'Second',
  };
  const remainingTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source\\03 Remaining.flac',
    title: 'Remaining',
  };
  const source = {
    key: 'ordering-source',
    name: 'Source',
    album_artist: 'Ordering Artist',
    tracks: [firstTrack, secondTrack, remainingTrack],
  };
  const sourceAfterFirstMove = {
    ...source,
    tracks: [secondTrack, remainingTrack],
  };

  const firstClaim = context.claimTagEditViewMutation(
    source,
    [firstTrack.path],
    { [firstTrack.path]: { album: 'Destination' } },
  );
  const secondClaim = context.claimTagEditViewMutation(
    sourceAfterFirstMove,
    [secondTrack.path],
    { [secondTrack.path]: { album: 'Destination' } },
  );

  assert.equal(context.tagEditViewMutationStillOwnsResources(firstClaim), false);
  assert.equal(context.tagEditViewMutationStillOwnsResources(secondClaim), true);
});

test('tag-edit mutation claims report pending ownership until they settle', () => {
  const context = loadHelpers();
  const track = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source\\01 First.flac',
    title: 'First',
  };
  const source = {
    key: 'ordering-source',
    name: 'Source',
    album_artist: 'Ordering Artist',
    tracks: [track],
  };

  assert.equal(context.hasPendingTagEditViewMutations(), false);
  const claim = context.claimTagEditViewMutation(
    source,
    [track.path],
    { [track.path]: { album: 'Destination' } },
  );
  assert.equal(context.hasPendingTagEditViewMutations(), true);

  context.settleTagEditViewMutation(claim);

  assert.equal(context.hasPendingTagEditViewMutations(), false);
});

test('watchSaveTask prevents a delayed canonical terminal payload from overwriting a newer overlapping edit', async () => {
  const context = loadHelpers();
  const movedTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source\\01 Move.flac',
    title: 'Move',
  };
  const siblingTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source\\02 Stay.flac',
    title: 'Stay',
  };
  const originalSource = {
    key: 'ordering-source',
    name: 'Source',
    album_artist: 'Ordering Artist',
    year: 2026,
    tracks: [movedTrack, siblingTrack],
  };
  const finalizedSource = {
    ...originalSource,
    tracks: [siblingTrack],
  };
  const finalizedDestination = {
    key: 'ordering-destination-a',
    name: 'Destination A',
    album_artist: 'Ordering Artist',
    year: 2026,
    tracks: [movedTrack],
  };
  const staleCanonicalAlbums = [{
    ...finalizedSource,
    preview_only: true,
    track_count_preview: 1,
    tracks: [],
  }, {
    ...finalizedDestination,
    preview_only: true,
    track_count_preview: 1,
    tracks: [],
  }];
  const newerSource = {
    ...originalSource,
    tracks: [siblingTrack],
  };
  const newerDestination = {
    key: 'ordering-destination-b',
    name: 'Destination B',
    album_artist: 'Ordering Artist',
    year: 2026,
    tracks: [movedTrack],
  };
  const olderTagEdits = {
    [movedTrack.path]: { album: finalizedDestination.name },
  };
  const newerTagEdits = {
    [movedTrack.path]: { album: newerDestination.name },
  };
  const olderClaim = context.claimTagEditViewMutation(
    originalSource,
    [movedTrack.path],
    olderTagEdits,
  );
  context.state.ui = { viewStateRevision: 61 };
  const initialGroups = [{
    artist: 'Ordering Artist',
    albums: [originalSource],
  }];
  context.state.view.selected_artist = 'Ordering Artist';
  context.state.view.primary_artist_groups = initialGroups;
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = initialGroups;
  context.state.modalReleases = [originalSource];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: false } : null
  );
  context.buildApiUrl = () => '/view-data?surface=albums&artist=Ordering%20Artist';
  let releaseTerminalPayload;
  let markTerminalPayloadStarted;
  const terminalPayloadStarted = new Promise((resolve) => {
    markTerminalPayloadStarted = resolve;
  });
  const terminalPayloadRelease = new Promise((resolve) => {
    releaseTerminalPayload = resolve;
  });
  context.fetch = async () => ({
    ok: true,
    async json() {
      markTerminalPayloadStarted();
      await terminalPayloadRelease;
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [finalizedSource, finalizedDestination],
      };
    },
  });
  context.fetchAndRender = async () => {
    throw new Error('A superseded canonical terminal payload must not refresh the gallery.');
  };
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.cacheHydratedTrackModalAlbum = () => {};
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = () => {};
  context.renderView = () => {};
  context.showRepairAlert = () => {};

  const olderCompletion = context.watchSaveTask('in-flight-canonical-a', {
    originalAlbum: originalSource,
    originatingViewStateRevision: 61,
    tagEditMutationClaim: olderClaim,
    tagEdits: olderTagEdits,
  });
  await terminalPayloadStarted;

  context.claimTagEditViewMutation(
    originalSource,
    [movedTrack.path],
    newerTagEdits,
  );
  context.state.ui.viewStateRevision = 62;
  const newerGroups = [{
    artist: 'Ordering Artist',
    albums: [newerSource, newerDestination],
  }];
  context.state.view.primary_artist_groups = newerGroups;
  context.state.view.artist_groups = newerGroups;
  context.state.modalReleases = [newerDestination];
  context.state.modalReleaseIndex = 0;

  releaseTerminalPayload();
  await olderCompletion;

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.primary_artist_groups[0].albums)),
    [newerSource, newerDestination],
    'the stale canonical payload must not replace the newer overlapping gallery state',
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.artist_groups[0].albums)),
    [newerSource, newerDestination],
    'the stale canonical payload must not replace the newer fallback gallery state',
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.modalReleases)),
    [newerDestination],
    'the older completion must not replace the newer overlapping modal state',
  );
});

test('watchSaveTask reconciles an older disjoint save-task completion after a newer edit completes', async () => {
  const context = loadHelpers();
  const albumA = {
    key: 'disjoint-a',
    name: 'Disjoint A',
    album_artist: 'Ordering Artist',
    tracks: [{
      path: 'D:\\Synthetic Music\\Ordering Artist\\Disjoint A\\01 A.flac',
      title: 'A',
    }],
  };
  const albumB = {
    key: 'disjoint-b',
    name: 'Disjoint B',
    album_artist: 'Ordering Artist',
    tracks: [{
      path: 'D:\\Synthetic Music\\Ordering Artist\\Disjoint B\\01 B.flac',
      title: 'B',
    }],
  };
  const finalizedA = {
    ...albumA,
    key: 'disjoint-a-final',
    name: 'Disjoint A Final',
  };
  const finalizedB = {
    ...albumB,
    key: 'disjoint-b-final',
    name: 'Disjoint B Final',
  };
  const pendingResponses = new Map();
  context.state.ui = { viewStateRevision: 41 };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'Ordering Artist',
    albums: [albumA, albumB],
  }];
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: true } : null
  );
  context.fetch = (url) => new Promise((resolve) => {
    pendingResponses.set(String(url).split('/').pop(), resolve);
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.showRepairAlert = () => {};
  const completedResponse = (updatedAlbum) => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: false,
        updated_albums: [updatedAlbum],
      };
    },
  });

  const olderCompletion = context.watchSaveTask('disjoint-a-task', {
    originalAlbum: albumA,
    originatingViewStateRevision: 41,
  });
  const newerCompletion = context.watchSaveTask('disjoint-b-task', {
    originalAlbum: albumB,
    originatingViewStateRevision: 41,
  });

  pendingResponses.get('disjoint-b-task')(completedResponse(finalizedB));
  await newerCompletion;
  pendingResponses.get('disjoint-a-task')(completedResponse(finalizedA));
  await olderCompletion;

  const finalAlbums = JSON.parse(JSON.stringify(
    context.state.view.artist_groups[0].albums,
  ));
  assert.equal(context.state.view.album_count, 2);
  assert.deepEqual(
    new Set(finalAlbums.map((album) => album.key)),
    new Set(['disjoint-a-final', 'disjoint-b-final']),
  );
});

test('watchSaveTask rejects an older completion when disjoint sources target the same release', async () => {
  const context = loadHelpers();
  const sourceATrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source A\\01 A.flac',
    title: 'A',
  };
  const sourceBTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Source B\\01 B.flac',
    title: 'B',
  };
  const existingDestinationTrack = {
    path: 'D:\\Synthetic Music\\Ordering Artist\\Shared Destination\\00 Existing.flac',
    title: 'Existing',
  };
  const sourceA = {
    key: 'target-overlap-source-a',
    name: 'Source A',
    album_artist: 'Ordering Artist',
    year: 2026,
    tracks: [sourceATrack],
  };
  const sourceB = {
    key: 'target-overlap-source-b',
    name: 'Source B',
    album_artist: 'Ordering Artist',
    year: 2026,
    tracks: [sourceBTrack],
  };
  const destination = {
    key: 'target-overlap-destination',
    name: 'Shared Destination',
    album_artist: 'Ordering Artist',
    year: 2026,
    tracks: [existingDestinationTrack],
  };
  const afterEditA = [{
    ...sourceA,
    tracks: [],
  }, {
    ...destination,
    tracks: [existingDestinationTrack, sourceATrack],
  }];
  const afterEditB = [{
    ...sourceB,
    tracks: [],
  }, {
    ...destination,
    tracks: [existingDestinationTrack, sourceBTrack],
  }];
  const destinationUpdates = (trackPath) => ({
    [trackPath]: {
      album: 'Shared Destination',
      album_artist: 'Ordering Artist',
      year: 2026,
    },
  });
  const claimA = context.claimTagEditViewMutation(
    sourceA,
    [sourceATrack.path],
    destinationUpdates(sourceATrack.path),
  );
  const claimB = context.claimTagEditViewMutation(
    sourceB,
    [sourceBTrack.path],
    destinationUpdates(sourceBTrack.path),
  );
  const pendingResponses = new Map();
  context.state.ui = { viewStateRevision: 51 };
  context.state.view.selected_artist = '';
  context.state.view.primary_artist_groups = [];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [{
    artist: 'Ordering Artist',
    albums: [sourceA, sourceB, destination],
  }];
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: true } : null
  );
  context.fetch = (url) => new Promise((resolve) => {
    pendingResponses.set(String(url).split('/').pop(), resolve);
  });
  context.getAlbumRequestKey = (album) => String(album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.key || '');
  context.showRepairAlert = () => {};
  const completedResponse = (updatedAlbums) => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: false,
        updated_albums: updatedAlbums,
      };
    },
  });

  const olderCompletion = context.watchSaveTask('target-overlap-a', {
    originalAlbum: sourceA,
    originatingViewStateRevision: 51,
    tagEditMutationClaim: claimA,
  });
  const newerCompletion = context.watchSaveTask('target-overlap-b', {
    originalAlbum: sourceB,
    originatingViewStateRevision: 51,
    tagEditMutationClaim: claimB,
  });

  pendingResponses.get('target-overlap-b')(completedResponse(afterEditB));
  await newerCompletion;
  pendingResponses.get('target-overlap-a')(completedResponse(afterEditA));
  await olderCompletion;

  const destinationAlbum = JSON.parse(JSON.stringify(
    context.state.view.artist_groups[0].albums.find(
      (album) => album.key === destination.key,
    ),
  ));
  assert.deepEqual(
    destinationAlbum.tracks,
    [existingDestinationTrack, sourceBTrack],
  );
});

test('watchSaveTask preserves absolute scroll intent through a required view refresh', async () => {
  const context = loadHelpers();
  context.state.view.surface = { active: 'albums' };
  context.state.view.selected_artist = '';
  const refreshCalls = [];
  const buildApiOptions = [];
  context.buildApiUrl = (_view, options) => {
    buildApiOptions.push(options);
    return '/api/library';
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [],
      };
    },
  });
  context.fetchAndRender = async (...args) => {
    refreshCalls.push(args);
    return true;
  };
  context.showRepairAlert = () => {};

  await context.watchSaveTask('absolute-refresh-task', {
    preserveAbsoluteScroll: true,
  });

  assert.deepEqual(JSON.parse(JSON.stringify(buildApiOptions)), [{ rootFullPayload: true }]);
  assert.equal(refreshCalls.length, 1);
  assert.equal(refreshCalls[0][0], '/api/library');
  assert.equal(refreshCalls[0][1], false);
  assert.deepEqual(
    JSON.parse(JSON.stringify(refreshCalls[0][2])),
    {
      preserveScroll: true,
      preserveAbsoluteScroll: true,
      preserveGalleryOptionsMenu: true,
      preserveMountedGalleryChildren: true,
    preserveMissingAlbumCoverAuthority: true,
      retainMountedGalleryIfEquivalent: true,
      restartIfSameUrl: true,
    },
  );
});

test('watchSaveTask preserves the committed search request without a root payload tier', async () => {
  const context = loadHelpers();
  context.state.view.surface = { active: 'albums' };
  context.state.view.selected_artist = '';
  context.state.view.query = 'Sparse';
  const refreshCalls = [];
  context.buildApiUrl = (_view, options = {}) => (
    `/view-data?surface=albums&q=Sparse${options.payloadTier ? `&payload_tier=${options.payloadTier}` : ''}`
  );
  context.fetch = async () => ({
    ok: true,
    async json() {
      return { ok: true, status: 'completed', requires_view_refresh: true, updated_albums: [] };
    },
  });
  context.fetchAndRender = async (...args) => {
    refreshCalls.push(args);
    return true;
  };
  context.showRepairAlert = () => {};

  await context.watchSaveTask('committed-search-refresh-task');

  assert.equal(refreshCalls.length, 1);
  assert.equal(refreshCalls[0][0], '/view-data?surface=albums&q=Sparse');
});

test('watchSaveTask preserves absolute scroll intent while rendering finalized albums', async () => {
  const context = loadHelpers();
  const finalizedAlbum = {
    key: 'finalized-absolute-album',
    name: 'Finalized Absolute Album',
    album_artist: 'Rarity Artist',
    tracks: [{ path: 'D:\\Synthetic Music\\Rarity Artist\\Finalized\\01 Track.mp3' }],
  };
  const renderCalls = [];
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: false,
        updated_albums: [finalizedAlbum],
      };
    },
  });
  context.renderView = (options) => renderCalls.push(options);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('absolute-finalized-task', {
    preserveAbsoluteScroll: true,
  });

  assert.equal(renderCalls.length, 1);
  assert.deepEqual(
    JSON.parse(JSON.stringify(renderCalls[0])),
    { preserveScroll: true, preserveAbsoluteScroll: true },
  );
});

test('watchSaveTask keeps default callers on ordinary anchor preservation', async () => {
  const context = loadHelpers();
  const renderCalls = [];
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: false,
        updated_albums: [],
      };
    },
  });
  context.renderView = (options) => renderCalls.push(options);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('ordinary-finalized-task');

  assert.equal(renderCalls.length, 1);
  assert.deepEqual(
    JSON.parse(JSON.stringify(renderCalls[0])),
    { preserveScroll: true },
  );
});

test('watchSaveTask keeps Edit Tags closed after a late failure and exposes Log History', async () => {
  const context = loadHelpers();
  const originalAlbum = { key: 'artist::album', name: 'Album', tracks: [] };
  const tagEditorDraft = { album: originalAlbum, values: {} };
  const logEntry = {
    id: 'failed-tag-edit-1',
    action: 'Tag edit failed',
    error: 'Full structural persistence failure for D:\\Music\\Artist\\Album\\01 Track.flac',
  };
  const persistedEntries = [];
  const alerts = [];
  const restoredDrafts = [];
  const clearedOptimisticSplits = [];
  const coverLookupOptimisticSplit = { taskIds: ['cover-task-1'] };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'failed',
        error: logEntry.error,
        log_entry: logEntry,
      };
    },
  });
  context.prependUtilityLogHistoryEntry = async (entry) => persistedEntries.push(entry);
  context.showRepairAlert = (...args) => alerts.push(args);
  context.restoreTagEditorDraftAfterFailedSave = (draft) => restoredDrafts.push(draft);
  context.clearCoverLookupOptimisticSplit = (split) => clearedOptimisticSplits.push(split);

  await context.watchSaveTask('failed-tag-task', {
    originalAlbum,
    tagEditorDraft,
    coverLookupOptimisticSplit,
  });

  assert.deepEqual(persistedEntries, [logEntry]);
  assert.deepEqual(restoredDrafts, []);
  assert.deepEqual(clearedOptimisticSplits, [coverLookupOptimisticSplit]);
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0][0], logEntry.error);
  assert.equal(alerts[0][1], 'error');
  assert.equal(alerts[0][2], null);
  assert.equal(alerts[0][3].logHistoryLink, true);

  clearedOptimisticSplits.length = 0;
  context.tagEditViewMutationStillOwnsResources = () => false;
  await context.watchSaveTask('superseded-failed-tag-task', {
    originalAlbum,
    tagEditorDraft,
    tagEditMutationClaim: { generation: 1 },
    coverLookupOptimisticSplit,
  });
  assert.deepEqual(clearedOptimisticSplits, [], 'an older failure cannot roll back newer cover topology');
});

test('watchSaveTask refreshes the compensated authoritative view before surfacing a failed tag edit', async () => {
  const context = loadHelpers();
  const events = [];
  context.buildApiUrl = () => '/api/library';
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'failed',
        error: 'Structural persistence failed after media compensation.',
      };
    },
  });
  context.fetchAndRender = async (...args) => {
    events.push(['refresh', ...args]);
    return true;
  };
  context.showRepairAlert = (...args) => events.push(['alert', ...args]);

  await context.watchSaveTask('failed-compensated-tag-task', {
    preserveAbsoluteScroll: true,
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(events)),
    [
      [
        'refresh',
        '/api/library',
        false,
        {
          preserveScroll: true,
          preserveAbsoluteScroll: true,
          preserveGalleryOptionsMenu: true,
        },
      ],
      [
        'alert',
        'Structural persistence failed after media compensation.',
        'error',
        null,
        { logHistoryLink: true },
      ],
    ],
  );
});

test('watchSaveTask preserves the hydrated open modal when a failed save refresh returns a partial projection', async () => {
  const context = loadHelpers();
  const firstTrackPath = 'D:\\Synthetic Music\\Failure Artist\\Source Album\\01 First.flac';
  const secondTrackPath = 'D:\\Synthetic Music\\Failure Artist\\Source Album\\02 Second.flac';
  const hydratedAlbum = {
    key: 'failure-source-album',
    request_key: 'failure-source-request',
    identity_key: 'failure-source-identity',
    name: 'Source Album',
    album_artist: 'Failure Artist',
    track_count_preview: 2,
    preview_only: false,
    tracks: [
      { path: firstTrackPath, title: 'First' },
      { path: secondTrackPath, title: 'Second' },
    ],
  };
  const optimisticAlbum = {
    ...hydratedAlbum,
    track_count_preview: 1,
    preview_only: false,
    tracks: [
      { path: secondTrackPath, title: 'Second' },
    ],
  };
  const partialAlbum = {
    ...optimisticAlbum,
    track_count_preview: 2,
    preview_only: true,
  };
  const renderedAlbums = [];
  context.state.view.artist_groups = [{
    artist: 'Failure Artist',
    albums: [hydratedAlbum],
  }];
  context.state.modalReleases = [optimisticAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: false } : null
  );
  context.buildApiUrl = () => '/api/library';
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'failed',
        error: 'permission denied for table ignored_versions',
      };
    },
  });
  context.fetchAndRender = async () => {
    context.state.view.artist_groups = [{
      artist: 'Failure Artist',
      albums: [partialAlbum],
    }];
    return true;
  };
  context.getAlbumRequestKey = (album) => String(album?.request_key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || '');
  context.cacheHydratedTrackModalAlbum = () => {};
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = (album) => renderedAlbums.push(album);
  context.showRepairAlert = () => {};

  await context.watchSaveTask('failed-partial-refresh-task', {
    originalAlbum: hydratedAlbum,
  });

  const renderedModal = renderedAlbums.at(-1);
  assert.ok(renderedModal);
  assert.equal(renderedModal.request_key, hydratedAlbum.request_key);
  assert.equal(renderedModal.identity_key, hydratedAlbum.identity_key);
  assert.deepEqual(
    Array.from(renderedModal.tracks, (track) => track.path),
    [firstTrackPath, secondTrackPath],
  );
  assert.equal(renderedModal.preview_only, false);
});

test('watchSaveTask restores the pre-edit album before surfacing an error when compensated refresh fails', async () => {
  const context = loadHelpers();
  const originalAlbum = {
    key: 'pre-edit-source',
    name: 'Source Album',
    album_artist: 'Compensation Artist',
    tracks: [
      { path: 'D:\\Music\\Compensation Artist\\Source Album\\01 First.flac' },
      { path: 'D:\\Music\\Compensation Artist\\Source Album\\02 Second.flac' },
    ],
  };
  const events = [];
  context.console = { warn() {} };
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: true } : null
  );
  context.buildApiUrl = () => '/api/library';
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'failed',
        error: 'Structural persistence failed after media compensation.',
      };
    },
  });
  context.fetchAndRender = async () => {
    throw new Error('authoritative refresh unavailable');
  };
  context.applyUpdatedAlbumsToCurrentView = (albums, options) => {
    events.push(['restore', albums, options]);
  };
  context.renderView = (options) => events.push(['render', options]);
  context.showRepairAlert = (...args) => events.push(['alert', ...args]);

  await context.watchSaveTask('failed-compensated-refresh-task', {
    originalAlbum,
    preserveAbsoluteScroll: true,
  });

  assert.equal(events[0][0], 'restore');
  assert.strictEqual(events[0][1][0], originalAlbum);
  assert.deepEqual(
    JSON.parse(JSON.stringify(events[0][2])),
    {
      skipRender: true,
      originalAlbum,
      preserveScroll: true,
    },
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(events.slice(1))),
    [
      ['render', { preserveScroll: true, preserveAbsoluteScroll: true }],
      [
        'alert',
        'Structural persistence failed after media compensation.',
        'error',
        null,
        { logHistoryLink: true },
      ],
    ],
  );
});

test('watchSaveTask does not restore origin-bound album state after navigation before a failed task', async () => {
  const context = loadHelpers();
  const originalAlbum = {
    key: 'pre-edit-source',
    name: 'Source Album',
    album_artist: 'Compensation Artist',
    tracks: [{ path: 'D:\\Music\\Compensation Artist\\Source Album\\01 First.flac' }],
  };
  const localMutations = [];
  const alerts = [];
  const restoredDrafts = [];
  const tagEditorDraft = { album: originalAlbum, values: {} };
  context.state.ui = { viewStateRevision: 7 };
  context.console = { warn() {} };
  context.document.getElementById = (id) => (
    id === 'track-modal' ? { hidden: false } : null
  );
  context.buildApiUrl = () => '/api/library';
  context.fetch = async () => ({
    ok: true,
    async json() {
      context.state.ui.viewStateRevision = 8;
      return {
        ok: true,
        status: 'failed',
        error: 'Structural persistence failed after media compensation.',
      };
    },
  });
  context.fetchAndRender = async () => {
    throw new Error('current-view refresh unavailable');
  };
  context.applyUpdatedAlbumsToCurrentView = (...args) => localMutations.push(['apply', ...args]);
  context.renderView = (...args) => localMutations.push(['render', ...args]);
  context.updateOpenTrackModalAfterTagEdit = (...args) => localMutations.push(['modal', ...args]);
  context.showRepairAlert = (...args) => alerts.push(args);
  context.restoreTagEditorDraftAfterFailedSave = (draft) => restoredDrafts.push(draft);

  await context.watchSaveTask('navigated-failed-tag-task', {
    originalAlbum,
    originatingViewStateRevision: 7,
    tagEditorDraft,
  });

  assert.deepEqual(localMutations, []);
  assert.deepEqual(restoredDrafts, []);
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0][0], 'Structural persistence failed after media compensation.');
});

test('watchSaveTask leaves an unrelated foreground search untouched after save completion', async () => {
  const context = loadHelpers();
  const originalAlbum = {
    key: 'pre-edit-source',
    name: 'Source Album',
    album_artist: 'Edit Artist',
    tracks: [{ path: 'D:\\Music\\Edit Artist\\Source Album\\01 First.flac' }],
  };
  const finalizedAlbum = {
    key: 'renamed-destination',
    name: 'Renamed Destination',
    album_artist: 'Edit Artist',
    tracks: originalAlbum.tracks,
  };
  const unrelatedAlbum = {
    key: 'unrelated-search-result',
    name: 'Unrelated Search Result',
    album_artist: 'Foreground Artist',
    tracks: [{ path: 'D:\\Music\\Foreground Artist\\Result\\01 Other.flac' }],
  };
  const refreshes = [];
  context.state.ui = { viewStateRevision: 11 };
  context.state.view.query = 'Unrelated Search Result';
  context.state.view.selected_artist = 'Foreground Artist';
  context.state.view.selected_artist_source = 'auto_top_match';
  context.state.view.artist_groups = [{
    artist: 'Foreground Artist',
    albums: [unrelatedAlbum],
  }];
  context.buildApiUrl = () => '/api/unrelated-search';
  context.fetchAndRender = async (...args) => {
    refreshes.push(args);
    return true;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      context.state.ui.viewStateRevision = 12;
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [finalizedAlbum],
      };
    },
  });
  context.showRepairAlert = () => {};

  await context.watchSaveTask('navigated-unrelated-search-task', {
    originalAlbum,
    originatingViewStateRevision: 11,
  });

  assert.deepEqual(refreshes, []);
});

test('watchSaveTask does not apply finalized origin albums after navigation before completion', async () => {
  const context = loadHelpers();
  const originalAlbum = {
    key: 'pre-edit-source',
    name: 'Source Album',
    tracks: [{ path: 'D:\\Music\\Artist\\Source Album\\01 First.flac' }],
  };
  const finalizedAlbum = {
    key: 'renamed-destination',
    name: 'Renamed Destination',
    tracks: originalAlbum.tracks,
  };
  const localMutations = [];
  const requestedViews = [];
  const authoritativeRefreshes = [];
  const alerts = [];
  context.state.ui = { viewStateRevision: 11 };
  context.state.view.artist_groups = [{
    artist: 'Edit Artist',
    albums: [finalizedAlbum],
  }];
  context.buildApiUrl = (view) => {
    requestedViews.push(view);
    return '/api/current-library-view';
  };
  context.fetchAndRender = async (...args) => {
    authoritativeRefreshes.push(args);
    return true;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      context.state.ui.viewStateRevision = 12;
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: false,
        updated_albums: [finalizedAlbum],
      };
    },
  });
  context.applyUpdatedAlbumsToCurrentView = (...args) => localMutations.push(['apply', ...args]);
  context.renderView = (...args) => localMutations.push(['render', ...args]);
  context.updateOpenTrackModalAfterTagEdit = (...args) => localMutations.push(['modal', ...args]);
  context.showRepairAlert = (...args) => alerts.push(args);

  await context.watchSaveTask('navigated-completed-tag-task', {
    originalAlbum,
    originatingViewStateRevision: 11,
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: {
      scrollLeft: 19,
      scrollTop: 777,
    },
  });

  assert.deepEqual(localMutations, []);
  assert.deepEqual(requestedViews, [context.state.view]);
  assert.deepEqual(
    JSON.parse(JSON.stringify(authoritativeRefreshes)),
    [[
      '/api/current-library-view',
      false,
      { preserveScroll: true, preserveGalleryOptionsMenu: true },
    ]],
  );
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0][0], 'Library view updated from saved files.');
});

test('watchSaveTask drops origin absolute scroll after navigation before a required refresh', async () => {
  const context = loadHelpers();
  const requestedViews = [];
  const authoritativeRefreshes = [];
  context.state.ui = { viewStateRevision: 21 };
  context.buildApiUrl = (view) => {
    requestedViews.push(view);
    return '/api/current-library-view';
  };
  context.fetchAndRender = async (...args) => {
    authoritativeRefreshes.push(args);
    return true;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      context.state.ui.viewStateRevision = 22;
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [],
      };
    },
  });
  context.showRepairAlert = () => {};

  await context.watchSaveTask('navigated-required-refresh-task', {
    originatingViewStateRevision: 21,
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: {
      scrollLeft: 23,
      scrollTop: 888,
    },
  });

  assert.deepEqual(requestedViews, [context.state.view]);
  assert.deepEqual(
    JSON.parse(JSON.stringify(authoritativeRefreshes)),
    [[
      '/api/current-library-view',
      false,
      {
        preserveScroll: true,
        preserveGalleryOptionsMenu: true,
        preserveMountedGalleryChildren: true,
          preserveMissingAlbumCoverAuthority: true,
        retainMountedGalleryIfEquivalent: true,
        restartIfSameUrl: true,
      },
    ]],
  );
});

test('watchSaveTask retains origin absolute scroll after an overlay-only revision change', async () => {
  const context = loadHelpers();
  const authoritativeRefreshes = [];
  context.state.ui = { viewStateRevision: 21 };
  context.buildApiUrl = () => '/api/library?selected_artist=DDT';
  context.fetchAndRender = async (...args) => {
    authoritativeRefreshes.push(args);
    return true;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      context.state.ui.viewStateRevision = 22;
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [],
      };
    },
  });
  context.showRepairAlert = () => {};

  await context.watchSaveTask('overlay-required-refresh-task', {
    originatingViewStateRevision: 21,
    originatingViewRequestUrl: '/api/library?selected_artist=DDT',
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: {
      scrollLeft: 31,
      scrollTop: 1147,
    },
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(authoritativeRefreshes)),
    [[
      '/api/library?selected_artist=DDT',
      false,
      {
        preserveScroll: true,
        preserveAbsoluteScroll: true,
        absoluteScrollPosition: {
          scrollLeft: 31,
          scrollTop: 1147,
        },
        preserveGalleryOptionsMenu: true,
        preserveMountedGalleryChildren: true,
        preserveMissingAlbumCoverAuthority: true,
        retainMountedGalleryIfEquivalent: true,
        restartIfSameUrl: true,
      },
    ]],
  );
});

test('watchSaveTask completes an owned terminal reconciliation at the captured gallery scroll', async () => {
  const context = loadHelpers();
  const galleryScroll = { scrollLeft: 0, scrollTop: 1129 };
  const ownedRestores = [];
  const originalAlbum = {
    key: 'ddt::studio-records5',
    name: 'Studio Records5',
    album_artist: 'DDT',
    tracks: [{ path: 'D:\\Synthetic Music\\DDT\\Studio Records5\\05 Track.flac' }],
  };
  context.state.ui = { viewStateRevision: 21 };
  context.state.view.artist_groups = [{ artist: 'DDT', albums: [originalAlbum] }];
  context.buildApiUrl = () => '/api/library?selected_artist=DDT';
  context.document.getElementById = (id) => {
    if (id === 'albums-scroll') return galleryScroll;
    if (id === 'track-modal') return { hidden: true };
    return null;
  };
  context.virtualGrid = {
    restoreOwnedAbsoluteScrollPosition(position) {
      ownedRestores.push({ ...position });
      galleryScroll.scrollLeft = position.scrollLeft;
      galleryScroll.scrollTop = position.scrollTop;
      return true;
    },
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: false,
        updated_albums: [originalAlbum],
        log_entry: { id: 'ddt-split-5-complete' },
      };
    },
  });
  context.applyUpdatedAlbumsToCurrentView = (albums) => albums;
  context.renderView = () => {
    galleryScroll.scrollTop = 1147;
  };
  context.updateOpenTrackModalAfterTagEdit = () => {};
  context.prependUtilityLogHistoryEntry = async () => {
    galleryScroll.scrollTop = 1129;
  };
  context.showRepairAlert = () => {};

  await context.watchSaveTask('ddt-split-5-terminal', {
    originalAlbum,
    originatingViewStateRevision: 21,
    originatingViewRequestUrl: '/api/library?selected_artist=DDT',
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: { scrollLeft: 0, scrollTop: 1147 },
  });

  assert.equal(
    galleryScroll.scrollTop,
    1147,
    'the terminal owner must reassert its captured position after overlapping UI work settles',
  );
  assert.deepEqual(ownedRestores, [{ scrollLeft: 0, scrollTop: 1147 }]);
});

test('watchSaveTask preserves user scrolling that occurs while tag changes finalize', async () => {
  const context = loadHelpers();
  const galleryScroll = { scrollLeft: 23, scrollTop: 17546 };
  const refreshes = [];
  const ownedRestores = [];
  let userScrollGeneration = 6;
  context.state.ui = { viewStateRevision: 21 };
  context.buildApiUrl = () => '/api/library?selected_artist=DDT';
  context.document.getElementById = (id) => (
    id === 'albums-scroll' ? galleryScroll : null
  );
  context.virtualGrid = {
    getUserScrollIntentGeneration: () => userScrollGeneration,
    restoreOwnedAbsoluteScrollPosition(position) {
      ownedRestores.push({ ...position });
      return true;
    },
  };
  context.fetchAndRender = async (...args) => {
    refreshes.push(args);
    return true;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      userScrollGeneration = 7;
      return {
        ok: true,
        status: 'completed',
        requires_view_refresh: true,
        updated_albums: [],
      };
    },
  });
  context.showRepairAlert = () => {};

  await context.watchSaveTask('user-scrolled-refresh-task', {
    originatingViewStateRevision: 21,
    originatingViewRequestUrl: '/api/library?selected_artist=DDT',
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: { scrollLeft: 0, scrollTop: 7144 },
    absoluteScrollOwnerGeneration: 6,
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(refreshes[0][2].absoluteScrollPosition)),
    { scrollLeft: 23, scrollTop: 17546 },
  );
  assert.deepEqual(ownedRestores, [{ scrollLeft: 23, scrollTop: 17546 }]);
});

test('watchSaveTask drops origin absolute scroll after navigation before a failed-task refresh', async () => {
  const context = loadHelpers();
  const requestedViews = [];
  const authoritativeRefreshes = [];
  const alerts = [];
  context.state.ui = { viewStateRevision: 31 };
  context.buildApiUrl = (view) => {
    requestedViews.push(view);
    return '/api/current-library-view';
  };
  context.fetchAndRender = async (...args) => {
    authoritativeRefreshes.push(args);
    return true;
  };
  context.fetch = async () => ({
    ok: true,
    async json() {
      context.state.ui.viewStateRevision = 32;
      return {
        ok: true,
        status: 'failed',
        error: 'Structural persistence failed after media compensation.',
      };
    },
  });
  context.showRepairAlert = (...args) => alerts.push(args);

  await context.watchSaveTask('navigated-failed-refresh-task', {
    originatingViewStateRevision: 31,
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: {
      scrollLeft: 29,
      scrollTop: 999,
    },
  });

  assert.deepEqual(requestedViews, [context.state.view]);
  assert.deepEqual(
    JSON.parse(JSON.stringify(authoritativeRefreshes)),
    [[
      '/api/current-library-view',
      false,
      { preserveScroll: true, preserveGalleryOptionsMenu: true },
    ]],
  );
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0][0], 'Structural persistence failed after media compensation.');
});

test('track problem navigation keeps the full album list unfiltered while focusing the exact track', async () => {
  const { context, trackPath } = loadProblematicTrackNavigationHelpers();

  await context.openUtilityModalForTrack(trackPath);

  assert.equal(context.state.utility.selectedProblematicKey, 'album-alpha');
  assert.equal(context.state.utility.searchQuery, '');
  assert.equal(context.state.utility.focusedTrackPath, trackPath);
  assert.deepEqual(
    Array.from(context.getFilteredProblematicAlbums(), (item) => item.key),
    ['album-alpha', 'album-beta'],
  );
});

test('track-origin Problematic Files navigation clears loop Space ownership on both open paths', async () => {
  for (const optimistic of [false, true]) {
    const { context, trackPath } = loadProblematicTrackNavigationHelpers();
    let transitionCalls = 0;
    context.state.utility.activeTab = 'loops';
    context.state.utility.loopSpaceOwnerId = 'loop-1';
    context.setUtilityActiveTab = (nextTab) => {
      transitionCalls += 1;
      if (context.state.utility.activeTab === 'loops' && nextTab !== 'loops') {
        context.state.utility.loopSpaceOwnerId = '';
      }
      context.state.utility.activeTab = nextTab;
      return nextTab;
    };
    if (optimistic) {
      context.state.utility.pendingProblematicSaveTasks = {
        optimistic: {
          promise: Promise.resolve(),
          trackPaths: [trackPath],
          optimisticAlbums: [context.state.utility.problematicFiles[0]],
        },
      };
    }

    await context.openUtilityModalForTrack(trackPath);
    assert.ok(transitionCalls >= 1, `expected transition policy for optimistic=${optimistic}`);
    assert.equal(context.state.utility.activeTab, 'problematic-files');
    assert.equal(context.state.utility.loopSpaceOwnerId, '');

    context.setUtilityActiveTab('loops');
    assert.equal(context.state.utility.loopSpaceOwnerId, '');
  }
});

test('track problem navigation opens an optimistic structural album before its owning save settles', async () => {
  const { context, trackPath } = loadProblematicTrackNavigationHelpers();
  let releaseSaveTask;
  const saveTask = new Promise((resolve) => {
    releaseSaveTask = resolve;
  });
  let releaseAcceptedEdit;
  const acceptedEdit = new Promise((resolve) => {
    releaseAcceptedEdit = resolve;
  });
  const refreshedAlbum = {
    ...context.state.utility.problematicFiles[0],
    key: 'album-alpha-split',
    name: 'Album Alpha Split',
    detail_loaded: false,
  };
  const summaryLoads = [];
  const detailLoads = [];
  let markDetailStarted;
  const detailStarted = new Promise((resolve) => {
    markDetailStarted = resolve;
  });
  const opens = [];
  context.state.utility.pendingProblematicSaveTasks = {
    'split-task': {
      promise: saveTask,
      acceptedPromise: acceptedEdit,
      trackPaths: [trackPath],
      optimisticAlbums: [refreshedAlbum],
    },
  };
  context.loadProblematicFiles = async (force) => {
    summaryLoads.push(force);
    context.state.utility.problematicFiles = [
      refreshedAlbum,
      context.state.utility.problematicFiles[1],
    ];
    return context.state.utility.problematicFiles;
  };
  context.openUtilityModal = () => {
    opens.push(context.state.utility.selectedProblematicKey);
  };
  context.loadProblematicAlbumDetail = async (albumKey, force, options) => {
    detailLoads.push([albumKey, force, options]);
    markDetailStarted();
    return { ...refreshedAlbum, detail_loaded: true };
  };

  const navigation = context.openUtilityModalForTrack(trackPath);
  assert.deepEqual(
    opens,
    [refreshedAlbum.key],
    'the optimistic Problematic Files shell must open synchronously instead of waiting for persistence',
  );
  assert.equal(context.state.utility.selectedProblematicKey, refreshedAlbum.key);
  assert.equal(context.state.utility.focusedTrackPath, trackPath);
  assert.equal(
    context.state.utility.problematicFiles.some((album) => album.key === refreshedAlbum.key),
    true,
    'the optimistic structural album must already exist in the sidebar tree',
  );
  assert.deepEqual(detailLoads, []);
  releaseAcceptedEdit();
  await detailStarted;
  assert.equal(
    detailLoads[0]?.[0],
    refreshedAlbum.key,
    'the targeted Postgres detail request must start before the broader save task settles',
  );
  releaseSaveTask();
  await navigation;

  assert.deepEqual(summaryLoads, [true]);
  assert.equal(context.state.utility.selectedProblematicKey, refreshedAlbum.key);
  assert.equal(context.state.utility.focusedTrackPath, trackPath);
});

test('optimistic Problematic Files rows do not claim a false zero-issue count', () => {
  const context = loadHelpers();

  assert.equal(
    context.getProblematicAlbumIssueLabel({ detail_loading_deferred: true }),
    'Loading issues…',
  );
  assert.equal(
    context.getProblematicAlbumIssueLabel({ problem_reasons: ['Missing year'] }),
    '1 issue',
  );
});

test('track-origin Problematic Files navigation renders only after the canonical album owns selection', async () => {
  const { context, trackPath } = loadProblematicTrackNavigationHelpers();
  const renderedStates = [];
  context.renderUtilityModalContent = () => {
    renderedStates.push({
      key: context.state.utility.selectedProblematicKey,
      trackPath: context.state.utility.focusedTrackPath,
    });
  };
  context.openUtilityModal = (options = {}) => {
    if (options.resetSearch) context.state.utility.searchQuery = '';
    if (options.resetSelection) context.state.utility.selectedProblematicKey = '';
    context.renderUtilityModalContent();
  };

  await context.openUtilityModalForTrack(trackPath);

  assert.deepEqual(renderedStates, [{ key: 'album-alpha', trackPath }]);
});

test('overlapping track-origin navigation lets only the newest request open and render in either completion order', async (t) => {
  for (const completionOrder of [['older', 'newer'], ['newer', 'older']]) {
    await t.test(completionOrder.join(' then '), async () => {
      const { context, album: olderAlbum, trackPath: olderTrackPath } = loadProblematicTrackNavigationHelpers();
    const newerTrackPath = 'C:\\Music\\Artist Beta\\Album Beta\\02 Newer Problem.flac';
    const newerAlbum = {
      key: 'album-beta',
      name: 'Album Beta',
      album_artist: 'Artist Beta',
      detail_loaded: false,
      problematic_track_paths: [newerTrackPath],
      track_paths: [newerTrackPath],
      tracks: [{ path: newerTrackPath, title: 'Newer Problem' }],
      track_problem_rows: [],
      repair_preview_rows: [],
    };
    olderAlbum.detail_loaded = false;
    context.state.utility.problematicFiles = [olderAlbum, newerAlbum];
    const completions = new Map();
    context.loadProblematicAlbumDetail = (albumKey) => new Promise((resolve) => {
      completions.set(albumKey, () => {
        const target = context.state.utility.problematicFiles.find((item) => item.key === albumKey);
        if (target) target.detail_loaded = true;
        resolve(target);
      });
    });
    const opens = [];
    context.openUtilityModal = () => {
      opens.push({
        key: context.state.utility.selectedProblematicKey,
        trackPath: context.state.utility.focusedTrackPath,
      });
    };

    const olderNavigation = context.openUtilityModalForTrack(olderTrackPath);
    const newerNavigation = context.openUtilityModalForTrack(newerTrackPath);
    await Promise.resolve();
    const completionByName = {
      older: completions.get(olderAlbum.key),
      newer: completions.get(newerAlbum.key),
    };
    assert.equal(typeof completionByName.older, 'function');
    assert.equal(typeof completionByName.newer, 'function');
    completionByName[completionOrder[0]]();
    await Promise.resolve();
    completionByName[completionOrder[1]]();
    await Promise.all([olderNavigation, newerNavigation]);

      assert.deepEqual(opens, [{ key: newerAlbum.key, trackPath: newerTrackPath }]);
    });
  }
});

test('track-origin navigation clears active ownership when an unexpected detail dependency rejects', async () => {
  const { context, album, trackPath } = loadProblematicTrackNavigationHelpers();
  album.detail_loaded = false;
  context.loadProblematicAlbumDetail = async () => {
    throw new Error('unexpected detail dependency failure');
  };

  await assert.rejects(
    context.openUtilityModalForTrack(trackPath),
    /unexpected detail dependency failure/,
  );

  assert.equal(context.state.utility.problematicNavigationActiveToken, 0);
});

test('hydrated incomplete-order detail remains visible under the summary problem filter', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.problematicFiles = [{
    key: 'incomplete-order-album',
    name: 'Incomplete Order Album',
    album_artist: 'Artist Alpha',
    detail_loaded: true,
    problem_reasons: ['Incomplete track order: Disc 1 missing 2, 4'],
  }];
  context.state.utility.selectedProblemFilters = ['Incomplete track order'];
  context.state.utility.searchQuery = '';
  settleProblematicServerQuery(context);

  assert.deepEqual(
    Array.from(context.getProblemReasonTypes()),
    ['Incomplete track order'],
  );
  assert.deepEqual(
    Array.from(context.getFilteredProblematicAlbums(), (item) => item.key),
    ['incomplete-order-album'],
  );
});

test('problematic search always includes structured summary fields beside compact track-title text', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.problematicFiles = [{
    key: 'structured-search-album',
    name: 'Structured Match Album',
    album_artist: 'Structured Match Artist',
    year: '2026',
    raw_name: 'Structured Raw Album',
    raw_album_artist: 'Structured Raw Artist',
    problem_reasons: ['Incomplete track order'],
    search_text: 'Only Track Title',
  }];
  context.state.utility.selectedProblemFilters = [];

  for (const query of ['structured match album', 'structured raw artist', '2026', 'only track title']) {
    context.state.utility.searchQuery = query;
    settleProblematicServerQuery(context);
    assert.deepEqual(
      Array.from(context.getFilteredProblematicAlbums(), (item) => item.key),
      ['structured-search-album'],
    );
  }
});

test('problematic search does not treat problem reasons as artist, album, or track content', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.problematicFiles = [{
    key: 'reason-only-album',
    name: 'Unrelated Album',
    album_artist: 'Unrelated Performer',
    problem_reasons: ['Album artist mismatch', 'Poor art quality'],
  }];
  context.state.utility.selectedProblemFilters = [];

  context.state.utility.searchQuery = 'art';
  settleProblematicServerQuery(context);
  assert.deepEqual(Array.from(context.getFilteredProblematicAlbums()), []);

  context.state.utility.searchQuery = 'album artist mismatch';
  settleProblematicServerQuery(context);
  assert.deepEqual(Array.from(context.getFilteredProblematicAlbums()), []);
});

test('track problem navigation refreshes one stale loaded summary before selecting the exact track', async () => {
  const { context, trackPath } = loadProblematicTrackNavigationHelpers();
  const refreshedAlbum = {
    key: 'album-alpha-refreshed',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    detail_loaded: false,
    problematic_track_paths: [trackPath],
    track_paths: [trackPath],
  };
  const summaryLoads = [];
  const detailLoads = [];
  context.state.utility.problematicFiles = context.state.utility.problematicFiles.slice(1);
  context.loadProblematicFiles = async (force) => {
    summaryLoads.push(force);
    context.state.utility.problematicFiles = [
      refreshedAlbum,
      ...context.state.utility.problematicFiles,
    ];
  };
  context.loadProblematicAlbumDetail = async (albumKey, force) => {
    detailLoads.push([albumKey, force]);
    refreshedAlbum.detail_loaded = true;
    return refreshedAlbum;
  };

  await context.openUtilityModalForTrack(trackPath);

  assert.deepEqual(summaryLoads, [true]);
  assert.deepEqual(detailLoads, [['album-alpha-refreshed', undefined]]);
  assert.equal(context.state.utility.selectedProblematicKey, 'album-alpha-refreshed');
  assert.equal(context.state.utility.focusedTrackPath, trackPath);
});

test('track problem navigation refreshes canonical membership when stale detail drops the track', async () => {
  const { context, album: staleAlbum, trackPath } = loadProblematicTrackNavigationHelpers();
  const canonicalAlbum = {
    ...staleAlbum,
    key: 'album-alpha-restored',
    detail_loaded: false,
  };
  const summaryLoads = [];
  const detailLoads = [];
  const opens = [];
  staleAlbum.detail_loaded = false;
  context.loadProblematicAlbumDetail = async (albumKey) => {
    detailLoads.push(albumKey);
    if (albumKey === staleAlbum.key) {
      staleAlbum.problematic_track_paths = [];
      staleAlbum.track_paths = [];
      return staleAlbum;
    }
    canonicalAlbum.detail_loaded = true;
    return canonicalAlbum;
  };
  context.loadProblematicFiles = async (force) => {
    summaryLoads.push(force);
    context.state.utility.problematicFiles = [canonicalAlbum];
    return context.state.utility.problematicFiles;
  };
  context.openUtilityModal = () => {
    opens.push(context.state.utility.selectedProblematicKey);
  };

  await context.openUtilityModalForTrack(trackPath);

  assert.deepEqual(summaryLoads, [true]);
  assert.deepEqual(detailLoads, [staleAlbum.key, canonicalAlbum.key]);
  assert.deepEqual(opens, [canonicalAlbum.key]);
  assert.equal(context.state.utility.selectedProblematicKey, canonicalAlbum.key);
  assert.equal(context.state.utility.focusedTrackPath, trackPath);
});

test('track problem navigation waits out a stale summary before refreshing restored membership', async () => {
  const { context, album: staleAlbum, trackPath } = loadProblematicTrackNavigationHelpers();
  const canonicalAlbum = {
    ...staleAlbum,
    key: 'album-alpha-restored-after-pending',
    detail_loaded: true,
  };
  let releaseStaleSummary;
  const staleSummary = new Promise((resolve) => {
    releaseStaleSummary = resolve;
  });
  const summaryLoads = [];
  const opens = [];
  staleAlbum.detail_loaded = false;
  context.state.utility.problematicFilesComplete = false;
  context.state.utility.completeLoadPromise = staleSummary;
  staleSummary.finally(() => {
    context.state.utility.completeLoadPromise = null;
    staleAlbum.problematic_track_paths = [trackPath];
    staleAlbum.track_paths = [trackPath];
    context.state.utility.problematicFiles = [staleAlbum];
  });
  let staleDetailLoads = 0;
  context.loadProblematicAlbumDetail = async () => {
    staleDetailLoads += 1;
    staleAlbum.problematic_track_paths = [];
    staleAlbum.track_paths = [];
    return staleAlbum;
  };
  context.loadProblematicFiles = async () => {
    if (context.state.utility.completeLoadPromise) {
      summaryLoads.push('reused');
      return context.state.utility.completeLoadPromise;
    }
    summaryLoads.push('fresh');
    context.state.utility.problematicFiles = [canonicalAlbum];
    return context.state.utility.problematicFiles;
  };
  context.openUtilityModal = () => {
    opens.push(context.state.utility.selectedProblematicKey);
  };

  const navigation = context.openUtilityModalForTrack(trackPath);
  setImmediate(() => releaseStaleSummary(context.state.utility.problematicFiles));
  await navigation;

  assert.deepEqual(summaryLoads, ['fresh']);
  assert.deepEqual(opens, [canonicalAlbum.key]);
  assert.equal(staleDetailLoads, 2);
  assert.equal(context.state.utility.selectedProblematicKey, canonicalAlbum.key);
});

test('track problem navigation reuses an in-flight summary before refreshing it again', async () => {
  const { context, album: staleAlbum, trackPath } = loadProblematicTrackNavigationHelpers();
  const summaryAlbum = {
    ...staleAlbum,
    detail_loaded: false,
    problematic_track_paths: [],
    track_paths: [],
  };
  const hydratedAlbum = { ...staleAlbum, detail_loaded: true };
  let releaseSummary;
  const inFlightSummary = new Promise((resolve) => {
    releaseSummary = resolve;
  });
  const detailLoads = [];
  const opens = [];
  let summaryLoads = 0;
  staleAlbum.detail_loaded = false;
  context.state.utility.problematicFilesComplete = false;
  context.state.utility.completeLoadPromise = inFlightSummary;
  context.loadProblematicAlbumDetail = async (albumKey) => {
    detailLoads.push(albumKey);
    if (detailLoads.length === 1) return null;
    context.state.utility.problematicFiles = [hydratedAlbum];
    return hydratedAlbum;
  };
  context.loadProblematicFiles = async () => {
    summaryLoads += 1;
    return context.state.utility.problematicFiles;
  };
  context.openUtilityModal = () => {
    opens.push(context.state.utility.selectedProblematicKey);
  };

  const navigation = context.openUtilityModalForTrack(trackPath);
  setImmediate(() => {
    context.state.utility.problematicFiles = [summaryAlbum];
    context.state.utility.completeLoadPromise = null;
    releaseSummary(context.state.utility.problematicFiles);
  });
  await navigation;

  assert.equal(summaryLoads, 0);
  assert.deepEqual(detailLoads, [staleAlbum.key, staleAlbum.key]);
  assert.deepEqual(opens, [staleAlbum.key]);
});

test('track problem navigation refreshes canonical membership when the stale detail key is missing', async () => {
  const { context, album: staleAlbum, trackPath } = loadProblematicTrackNavigationHelpers();
  const canonicalAlbum = {
    ...staleAlbum,
    key: 'album-alpha-restored-after-missing-detail',
    detail_loaded: true,
  };
  const detailOptions = [];
  const summaryLoads = [];
  const opens = [];
  staleAlbum.detail_loaded = false;
  context.loadProblematicAlbumDetail = async (_albumKey, _force, options) => {
    detailOptions.push(options);
    return null;
  };
  context.loadProblematicFiles = async () => {
    summaryLoads.push(true);
    context.state.utility.problematicFiles = [canonicalAlbum];
    return context.state.utility.problematicFiles;
  };
  context.openUtilityModal = () => {
    opens.push(context.state.utility.selectedProblematicKey);
  };

  await context.openUtilityModalForTrack(trackPath);

  assert.deepEqual(
    JSON.parse(JSON.stringify(detailOptions)),
    [{ render: false, allowMissing: true }],
  );
  assert.deepEqual(summaryLoads, [true]);
  assert.deepEqual(opens, [canonicalAlbum.key]);
  assert.equal(context.state.utility.selectedProblematicKey, canonicalAlbum.key);
});

test('failed stale-summary refresh does not add a second missing-track error', async () => {
  const { context, trackPath } = loadProblematicTrackNavigationHelpers();
  const toasts = [];
  context.state.utility.problematicFiles = context.state.utility.problematicFiles.slice(1);
  context.loadProblematicFiles = async () => {
    context.showToast('Unable to load problematic files.', 'error', 3200);
    return null;
  };
  context.showToast = (...args) => toasts.push(args);

  await context.openUtilityModalForTrack(trackPath);

  assert.deepEqual(toasts, [['Unable to load problematic files.', 'error', 3200]]);
});

test('structural reconciliation removes every obsolete problematic identity after restore', () => {
  const { context, trackPath } = loadProblematicTrackNavigationHelpers();
  const restoredPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Restored.flac';
  const obsoleteDestination = {
    key: 'album-alpha-split',
    name: 'Album Alpha Split',
    track_paths: [trackPath, restoredPath],
  };
  const obsoleteDestinationAlias = {
    key: 'album-alpha-split-stale-alias',
    name: 'Album Alpha Split',
    track_paths: [restoredPath],
  };
  const unrelatedAlbum = context.state.utility.problematicFiles[1];
  context.state.utility.problematicFiles = [
    obsoleteDestination,
    obsoleteDestinationAlias,
    unrelatedAlbum,
  ];
  context.state.utility.selectedProblematicKey = obsoleteDestination.key;

  context.applyRepairResultToProblematicFiles(obsoleteDestination, null);

  assert.deepEqual(
    Array.from(context.state.utility.problematicFiles, (album) => album.key),
    [unrelatedAlbum.key],
  );
  assert.equal(context.state.utility.selectedProblematicKey, '');
});

test('removing the selected problematic row leaves nothing selected', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  const first = { key: 'album-first', track_paths: ['C:\\Music\\First\\01.flac'] };
  const removed = { key: 'album-removed', track_paths: ['C:\\Music\\Removed\\01.flac'] };
  const last = { key: 'album-last', track_paths: ['C:\\Music\\Last\\01.flac'] };
  context.state.utility.problematicFiles = [first, removed, last];
  context.state.utility.selectedProblematicKey = removed.key;
  context.state.utility.problematicMutation = {
    taskId: 'task-17',
    albumKey: removed.key,
    priorScrollTop: 237,
  };

  context.applyRepairResultToProblematicFiles(removed, null);

  assert.deepEqual(
    Array.from(context.state.utility.problematicFiles, (album) => album.key),
    [first.key, last.key],
  );
  assert.equal(context.state.utility.selectedProblematicKey, '');
  assert.equal(context.state.utility.problematicSelectionCleared, true);
  assert.equal(context.state.utility.problematicMutation?.priorScrollTop, 237);
});

test('detected problem rows expose their track path as stable DOM identity', () => {
  const { album, context, trackPath } = loadProblematicTrackNavigationHelpers();

  const html = context.buildDetectedProblemsHtml(album);

  assert.ok(
    html.includes(`data-problematic-track-path="${trackPath}"`),
    'the detected problem row should expose the exact server-owned track path',
  );
});

test('detected problem rows preserve each server-owned disc missing-number label', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.selectedProblemFilters = [];
  const discOnePath = 'C:\\Music\\Artist Alpha\\Album Alpha\\Disc 1\\03 Third.flac';
  const discTwoPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\Disc 2\\04 Fourth.flac';
  const album = {
    problem_reasons: ['Incomplete track order'],
    track_problem_rows: [
      {
        path: discOnePath,
        reasons: ['Incomplete track order: Disc 1 missing 1, 2'],
        ignorable_reasons: [],
      },
      {
        path: discTwoPath,
        reasons: ['Incomplete track order: Disc 2 missing 1, 3'],
        ignorable_reasons: [],
      },
    ],
  };

  const html = context.buildDetectedProblemsHtml(album);
  const discOneStart = html.indexOf(`data-problematic-track-path="${discOnePath}"`);
  const discTwoStart = html.indexOf(`data-problematic-track-path="${discTwoPath}"`);
  const discOneRow = html.slice(discOneStart, discTwoStart);
  const discTwoRow = html.slice(discTwoStart);

  assert.ok(discOneStart >= 0);
  assert.ok(discTwoStart > discOneStart);
  assert.match(discOneRow, /Incomplete track order: Disc 1 missing 1, 2/);
  assert.doesNotMatch(discOneRow, /Disc 2 missing/);
  assert.match(discTwoRow, /Incomplete track order: Disc 2 missing 1, 3/);
  assert.doesNotMatch(discTwoRow, /Disc 1 missing/);
  assert.deepEqual(album.problem_reasons, ['Incomplete track order']);
});

test('detected problems do not promote track reasons into an empty album-level section', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.selectedProblemFilters = [];
  const html = context.buildDetectedProblemsHtml({
    problem_reasons: ['Undecoded characters'],
    album_problem_rows: [],
    track_problem_rows: [{
      path: 'C:\\Music\\Neal Morse\\Questions\\01 The Temple of the Living God.flac',
      filename: '01 The Temple of the Living God.flac',
      reasons: ['Undecoded characters'],
      ignorable_reasons: [{
        row_key: 'opaque-file-problem',
        reason: 'Undecoded characters',
      }],
    }],
  });

  const albumSection = html.slice(
    html.indexOf('utility-album-problem-labels'),
    html.indexOf('utility-detected-table'),
  );
  assert.doesNotMatch(albumSection, /Undecoded characters/);
  assert.match(html, /01 The Temple of the Living God\.flac/);
  assert.match(html, /Undecoded characters/);
});

test('album-only detected problems retain their disabled exception action without an empty table or unused Apply action', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.selectedProblemFilters = [];
  const html = context.buildDetectedProblemsHtml({
    problem_reasons: ['Undecoded characters'],
    album_problem_rows: [{
      row_key: 'neal morse::?::problem-album::undecoded-characters',
      reason: 'Undecoded characters',
      display_reason: 'Undecoded characters ("?" in Album)',
    }],
    track_problem_rows: [],
  });

  assert.match(html, /Undecoded characters \("\?" in Album\)/);
  assert.doesNotMatch(html, /TRACK-LEVEL PROBLEMS/);
  assert.doesNotMatch(html, /No per-track problems|Detected problems/);
  context.state.utility.duplicateCopyRemovalPending = { albumKey: 'neal morse::problem-album' };
  assert.match(context.buildProblematicAlbumDetail(null), /A copy of this album is going to be deleted\. You can browse other entries\./);
  context.state.utility.duplicateCopyRemovalPending = null;
  assert.match(context.buildProblematicAlbumDetail(null), /Select an album to inspect/);
  assert.doesNotMatch(html, /problematic-track-problems|utility-detected-table/);
  assert.match(html, /data-open-exclusion-confirm="1" disabled aria-disabled="true"/);
  assert.match(html, />Create Exception</);
  assert.doesNotMatch(html, />Apply All</);
});

test('problem exclusion selection stays independent from Suggested Edits Apply or ignore state', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  const problemRowKey = 'album-alpha::problem::missing-year';
  const suggestionRowKey = 'track-alpha::suggestion::decoded-title';
  context.state.utility.repairSelections = { [suggestionRowKey]: 'repair' };
  context.state.utility.problemExclusionSelections = {};

  context.selectProblemExclusion(problemRowKey);

  assert.equal(context.state.utility.repairSelections[suggestionRowKey], 'repair');
  assert.equal(context.getIgnoredRepairRowKeys().includes(suggestionRowKey), false);

  context.applyRepairChoice({
    getAttribute(name) {
      return name === 'data-repair-row-key' ? suggestionRowKey : '';
    },
  }, 'ignore');

  assert.equal(context.state.utility.repairSelections[suggestionRowKey], 'ignore');
  assert.deepEqual(
    Object.keys(context.state.utility.problemExclusionSelections),
    [problemRowKey],
  );
});

test('Problematic Files detail renders the approved three-column compact table contract', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.selectedProblemFilters = [];
  context.state.coverLookup = { optimisticAlbumCovers: {} };
  for (const file of ['modal-and-overlay-helpers.js', 'album-artbox.js']) {
    const sourcePath = path.join(__dirname, '../../../music_app/static/js/runtime', file);
    vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  }
  context.getProblematicAlbumDisplayValue = (album, field) => (
    field === 'album' ? album.name : album.album_artist
  );
  context.getProblematicAlbumFileTypes = () => [];
  context.getSelectedRepairFileCount = () => 0;
  context.buildAlbumDisplayCoverUrl = () => '';
  context.getAvailableAlbumMoveActions = () => [];
  context.buildCompactDataTable = (config) => {
    context.lastCompactTableConfig = config;
    const headers = config.columnsConfig.map((column) => `<span role="columnheader">${column.label}</span>`).join('');
    const rows = config.rows.map((row) => (
      `<span role="row" data-cdt-row-key="${row.key}">`
      + config.columnsConfig.map((column) => `<span role="cell" data-cdt-column="${column.key}">${row.cells[column.key] || ''}</span>`).join('')
      + '</span>'
    )).join('');
    return `<div role="table" data-cdt-frame="${config.frame}" data-cdt-mobile="${config.mobile}">${headers}${rows}</div>`;
  };
  const album = {
    key: 'album-alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    issue_count: 3,
    detail_loaded: true,
    problem_reasons: ['Missing cover art', 'Missing year', 'Missing track number'],
    album_problem_rows: [
      { row_key: 'opaque-album-cover', reason: 'Missing cover art' },
      { row_key: 'opaque-album-year', reason: 'Missing year' },
      { row_key: 'opaque-album-number', reason: 'Missing track number' },
    ],
    tracks: [{ path: 'C:\\Music\\Artist Alpha\\Album Alpha\\01 First.flac' }],
    track_problem_rows: [{
      path: 'C:\\Music\\Artist Alpha\\Album Alpha\\01 First.flac',
      filename: '01 First.flac',
      reasons: ['Missing year', 'Missing track number'],
      ignorable_reasons: [
        { row_key: 'opaque-file-year', reason: 'Missing year' },
        { row_key: 'opaque-file-number', reason: 'Missing track number' },
      ],
    }],
    repair_preview_rows: [],
  };

  const html = context.buildProblematicAlbumDetail(album);

  assert.equal(
    (html.match(/>\s*Detected Problems\s*</gi) || []).length,
    1,
    'the expanded detail must expose exactly one visible Detected Problems heading',
  );
  assert.doesNotMatch(html, /ALBUM-LEVEL PROBLEMS|TRACK-LEVEL PROBLEMS/);
  assert.ok(html.indexOf('Missing cover art') < html.indexOf('role="table"'));
  assert.deepEqual(
    album.album_problem_rows.map((row) => row.reason),
    ['Missing cover art', 'Missing year', 'Missing track number'],
  );
  assert.equal(context.lastCompactTableConfig.frame, 'outline');
  assert.equal(context.lastCompactTableConfig.mobile, 'stack');
  assert.equal(context.lastCompactTableConfig.overflow, 'local');
  assert.equal(context.lastCompactTableConfig.columnsConfig.length, 3);
  assert.deepEqual(
    Array.from(context.lastCompactTableConfig.columnsConfig, (column) => column.label),
    ['Track / file', 'Problems', 'Current Value -> Suggested Value'],
  );
  assert.deepEqual(
    Array.from(context.lastCompactTableConfig.rows, (row) => row.key),
    ['C:\\Music\\Artist Alpha\\Album Alpha\\01 First.flac'],
  );
  assert.ok(html.indexOf('Missing year') < html.indexOf('Missing track number'));
  assert.equal((html.match(/>Create Exception</g) || []).length, 1);
  assert.doesNotMatch(html, /utility-file-type-chip|>FLAC<|overflow menu|Not a problem|data-open-repair-confirm/);
});

test('Problematic Files routes static and selectable reasons through AlertLabel', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.selectedProblemFilters = [];
  context.state.utility.problemExclusionSelections = {
    'opaque-album-cover': true,
    'opaque-file-year': true,
  };
  const html = context.buildDetectedProblemsHtml({
    album_problem_rows: [
      { row_key: 'opaque-album-cover', reason: 'Missing cover art' },
      { row_key: '', reason: 'Missing year' },
    ],
    track_problem_rows: [{
      path: 'C:\\Music\\Artist Alpha\\Album Alpha\\01 First.flac',
      filename: '01 First.flac',
      reasons: ['Missing year', 'Missing track number'],
      ignorable_reasons: [
        { row_key: 'opaque-file-year', reason: 'Missing year' },
        { row_key: '', reason: 'Missing track number' },
      ],
    }],
  });

  assert.equal((html.match(/alert-label alert-label--error/g) || []).length, 4);
  assert.match(html, /alert-label--error[^>]*utility-problem-exclusion-pill is-active[^>]*data-album-problem-type="Missing cover art"[^>]*aria-pressed="true"/);
  assert.match(html, /data-problem-exclusion-scope="file"[^>]*data-problem-exclusion-row-key="opaque-file-year"[^>]*aria-pressed="true"/);
  assert.match(html, /data-problem-exclusion-reason="Missing track number"[^>]*aria-pressed="false"[^>]*aria-disabled="true" disabled/);
});

test('missing-album reason uses a static error AlertLabel without becoming excludable', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  const html = context.buildDetectedProblemsHtml({
    inventory_status: 'missing',
    allowed_actions: { 'library.inventory.manage': true },
  });

  assert.match(html, /<span class="alert-label alert-label--error" data-alert-label="error">Files missing<\/span>/);
  assert.doesNotMatch(html, /data-problem-exclusion-reason="Files missing"/);
});

test('missing album is an album-level non-excludable problem with shared recovery actions', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  const album = {
    key: 'transatlantic-roine-stolt-mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    album_artist: 'Transatlantic',
    inventory_status: 'missing',
    missing_reason: 'deleted',
    missing_since: '2026-09-03T12:00:00Z',
    problem_reasons: ['Files missing'],
    album_problem_rows: [{ reason: 'Files missing', display_reason: 'Files missing', row_key: '' }],
    track_problem_rows: [],
    allowed_actions: { 'library.inventory.manage': true },
  };

  const html = context.buildDetectedProblemsHtml(album);

  assert.match(html, /ALBUM-LEVEL PROBLEMS[^]*Files missing/);
  assert.match(html, /The files of this album were deleted from disk\./);
  assert.doesNotMatch(html, /Re-scan|data-rescan-missing-album/, 'two buttons: remove or keep');
  assert.match(html, /data-remove-missing-album="1"[^>]*data-album-key="transatlantic-roine-stolt-mixes"[^]*Remove from library/);
  assert.match(html, /data-keep-missing-album="1"[^]*>Keep</);
  assert.doesNotMatch(html, /data-problem-exclusion-reason="Files missing"/);
  assert.doesNotMatch(html, /Exclude the problem/);
  assert.doesNotMatch(html, /data-problematic-track-path|TRACK-LEVEL PROBLEMS/);
});

test('missing album Problematic Files detail gives read-only reviewers explanatory copy', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  const html = context.buildDetectedProblemsHtml({
    key: 'transatlantic-roine-stolt-mixes',
    inventory_status: 'missing',
    missing_reason: 'unreachable',
    missing_since: '2026-09-03T12:00:00Z',
    problem_reasons: ['Files missing'],
    album_problem_rows: [{ reason: 'Files missing', display_reason: 'Files missing', row_key: '' }],
    track_problem_rows: [],
    allowed_actions: { 'library.inventory.manage': false },
  });

  assert.match(html, /The drive or network share holding this album cannot be reached\./);
  assert.match(html, /Ask an owner or administrator to remove it\./);
  assert.doesNotMatch(html, /data-rescan-missing-album|data-remove-missing-album|Exclude the problem/);
});

test('Problematic Files accepts a path-free targeted reconciliation failure warning', () => {
  const context = {};
  vm.createContext(context);
  vm.runInContext(utilityLoaderSource, context, { filename: utilityLoaderPath });

  const result = context.validateProblematicSummaryPayload({
    ok: true,
    items: [],
    operational_items: [{
      state: 'reconciliation_failed',
      root_key: 'root_1234567890abcdef',
      detected_at: '2026-09-07T12:00:00+00:00',
      message: 'Some library changes may have been missed.',
      allowed_actions: { 'library.refresh': true },
    }],
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(result.operationalItems)),
    [{
      state: 'reconciliation_failed',
      root_key: 'root_1234567890abcdef',
      detected_at: '2026-09-07T12:00:00+00:00',
      message: 'Some library changes may have been missed.',
      allowed_actions: { 'library.refresh': true },
    }],
  );
});

test('Problematic Files accepts a path-free stable-write warning', () => {
  const context = {};
  vm.createContext(context);
  vm.runInContext(utilityLoaderSource, context, { filename: utilityLoaderPath });

  const result = context.validateProblematicSummaryPayload({
    ok: true,
    items: [],
    operational_items: [{
      state: 'stable_write_unavailable',
      root_key: 'root_fedcba0987654321',
      detected_at: '2026-09-07T12:00:00+00:00',
      message: 'Some library changes may have been missed.',
      allowed_actions: { 'library.refresh': true },
    }],
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(result.operationalItems)),
    [{
      state: 'stable_write_unavailable',
      root_key: 'root_fedcba0987654321',
      detected_at: '2026-09-07T12:00:00+00:00',
      message: 'Some library changes may have been missed.',
      allowed_actions: { 'library.refresh': true },
    }],
  );
});

test('Problematic Files excludes library-wide warnings from album rows and counts', () => {
  const elements = {
    overlay: {},
    list: { innerHTML: '', scrollTop: 0 },
    detail: {
      innerHTML: '',
      removeAttribute() {},
    },
    count: { textContent: '' },
    sidebarLabel: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
  };
  const context = {
    console,
    escapeHtml(value) { return String(value ?? ''); },
    state: {
      utility: {
        libraryWatchHealthProblems: [{
          state: 'overflow',
          root_key: 'root_1234567890abcdef',
          message: 'Some library changes may have been missed.',
          allowed_actions: { 'library.refresh': true },
        }],
        selectedProblematicKey: '',
        selectedProblemFilters: [],
        searchQuery: '',
      loaded: true,
        loading: false,
      },
    },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return []; },
    renderProblemFilterControls() {},
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  vm.runInContext(utilityRendererSource, context, { filename: utilityRendererPath });

  context.renderProblematicFiles();

  assert.equal(elements.count.textContent, '0');
  assert.doesNotMatch(elements.list.innerHTML, /Some library changes may have been missed|data-status-action/);
  assert.match(elements.list.innerHTML, /Nothing found\./);
  assert.doesNotMatch(elements.list.innerHTML, /root_1234567890abcdef/);
});

test('Problematic Files renders load failure instead of a successful empty state', () => {
  const elements = {
    overlay: {},
    list: { innerHTML: '', scrollTop: 0 },
    detail: { innerHTML: '', removeAttribute() {} },
    count: { textContent: '' },
    sidebarLabel: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
  };
  const context = {
    console,
    escapeHtml(value) { return String(value ?? ''); },
    state: { utility: {
      problematicFiles: [],
      libraryWatchHealthProblems: [],
      selectedProblematicKey: '',
      selectedProblemFilters: [],
      searchQuery: '',
      loaded: false,
      loading: false,
      problematicLoadError: 'Access denied.',
    } },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return []; },
    renderProblemFilterControls() {},
    buildOnPageAlertHtml({ title, message }) {
      return `<div role="alert">${title}: ${message}</div>`;
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  vm.runInContext(utilityRendererSource, context, { filename: utilityRendererPath });

  context.renderProblematicFiles();

  assert.match(elements.list.innerHTML, /Unable to load problematic albums/);
  assert.match(elements.detail.innerHTML, /Problematic Files unavailable/);
  assert.doesNotMatch(`${elements.list.innerHTML}${elements.detail.innerHTML}`, /No matching/);
});

function fakeIndexingElement(tag = 'div') {
  const attributes = new Map();
  const classes = new Set();
  const children = [];
  const element = {
    tagName: tag.toUpperCase(),
    className: '',
    textContent: '',
    disabled: false,
    children,
    ownerDocument: { createElement: (childTag) => fakeIndexingElement(childTag) },
    classList: {
      toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
      contains: (name) => classes.has(name),
    },
    setAttribute(name, value) { attributes.set(name, String(value)); },
    removeAttribute(name) { attributes.delete(name); },
    hasAttribute(name) { return attributes.has(name); },
    getAttribute(name) { return attributes.has(name) ? attributes.get(name) : null; },
    appendChild(child) { children.push(child); child.parent = element; return child; },
    remove() {
      const siblings = element.parent?.children;
      if (siblings) siblings.splice(siblings.indexOf(element), 1);
    },
    querySelector(selector) {
      return selector === ':scope > [data-problematic-indexing-overlay]'
        ? children.find((child) => child.hasAttribute('data-problematic-indexing-overlay')) || null
        : null;
    },
  };
  return element;
}

function renderIndexingState({ phone, indexing }) {
  const sidebar = fakeIndexingElement('aside');
  const filterButtons = [fakeIndexingElement('button'), fakeIndexingElement('button')];
  const searchField = { querySelectorAll: () => filterButtons };
  const elements = {
    overlay: {},
    list: { innerHTML: '', scrollTop: 0, closest: (selector) => (selector === '.utility-sidebar' ? sidebar : null) },
    detail: { innerHTML: 'previous detail', removeAttribute() {} },
    count: { textContent: '12' },
    sidebarLabel: { textContent: '' },
    search: {
      disabled: false, placeholder: '', value: '',
      closest: (selector) => (selector === '.search-field' ? searchField : null),
    },
    problemFilterButton: fakeIndexingElement('button'),
  };
  const alerts = [];
  const context = {
    console,
    document: { createElement: (tag) => fakeIndexingElement(tag) },
    escapeHtml(value) { return String(value ?? ''); },
    state: { utility: {
      problematicFiles: [], libraryWatchHealthProblems: [], selectedProblematicKey: '',
      selectedProblemFilters: [], searchQuery: '', loaded: false, loading: true,
      problematicLoadError: '', problematicIndexing: indexing,
    } },
    usesMobilePageLayout: () => phone,
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return []; },
    renderProblemFilterControls() {},
    buildOnPageAlertHtml(config) {
      alerts.push(config);
      return `<section data-alert>${config.title}</section>`;
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  vm.runInContext(utilityRendererSource, context, { filename: utilityRendererPath });
  context.renderProblematicFiles();
  return { context, elements, sidebar, filterButtons, alerts };
}

function finishIndexing(context) {
  context.state.utility.problematicIndexing = null;
  context.state.utility.loading = false;
  context.state.utility.loaded = true;
  context.renderProblematicFiles();
}

const APPROVED_INDEXING_ALERT = {
  severity: 'info',
  role: 'status',
  flat: true,
  title: 'Indexing Problematic Files…',
  message: 'A one-time step after an update. The list opens by itself when it is ready.',
  progress: { value: (1226 / 2665) * 100, label: '1,226 of 2,665 albums checked' },
};

test('Problematic Files indexing on desktop: the left panel is inert under the Under construction overlay', () => {
  const { context, elements, sidebar, alerts } = renderIndexingState({ phone: false, indexing: { done: 1226, total: 2665 } });

  assert.deepEqual(JSON.parse(JSON.stringify(alerts)), [APPROVED_INDEXING_ALERT]);
  assert.equal(elements.detail.innerHTML, '<section data-alert>Indexing Problematic Files…</section>');
  assert.equal(elements.list.innerHTML, '', 'The list shows no Indexing text.');
  assert.equal(sidebar.hasAttribute('inert'), true);
  assert.equal(sidebar.getAttribute('aria-hidden'), 'true');
  assert.equal(sidebar.classList.contains('is-indexing'), true);
  const overlays = sidebar.children.filter((child) => child.hasAttribute('data-problematic-indexing-overlay'));
  assert.equal(overlays.length, 1);
  assert.equal(overlays[0].className, 'problematic-mutation-overlay', 'The shared overlay, not a page-local copy.');
  assert.equal(overlays[0].textContent, 'Under construction');
  assert.equal(elements.search.disabled, false, 'Desktop blocks the panel, not the field.');
  assert.equal(elements.count.textContent, '');

  finishIndexing(context);
  assert.equal(sidebar.hasAttribute('inert'), false);
  assert.equal(sidebar.hasAttribute('aria-hidden'), false);
  assert.equal(sidebar.children.length, 0, 'The overlay leaves when the list opens.');
});

test('Problematic Files indexing on a phone: only the filter is disabled, with no overlay', () => {
  const { context, elements, sidebar, filterButtons, alerts } = renderIndexingState({ phone: true, indexing: { done: 1226, total: 2665 } });

  assert.deepEqual(JSON.parse(JSON.stringify(alerts)), [APPROVED_INDEXING_ALERT]);
  assert.equal(elements.list.innerHTML, '<section data-alert>Indexing Problematic Files…</section>');
  assert.equal(elements.detail.innerHTML, 'previous detail');
  assert.equal(elements.search.disabled, true);
  assert.equal(elements.problemFilterButton.disabled, true);
  assert.deepEqual(filterButtons.map((button) => button.disabled), [true, true]);
  assert.equal(sidebar.hasAttribute('inert'), false);
  assert.equal(sidebar.children.length, 0, 'No overlay on a phone.');

  finishIndexing(context);
  // The field is usable again; the filter button follows its own rule (enabled once reasons exist).
  assert.equal(elements.search.disabled, false);
  assert.deepEqual(filterButtons.map((button) => button.disabled), [false, false]);
});

test('Problematic Files indexing styles: plain mobile page body, flat alert, themed overlay, disabled search input', () => {
  const cssRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css');
  const css = (relative) => fs.readFileSync(path.join(cssRoot, ...relative.split('/')), 'utf8');
  // The filter and the card are separate elements on the plain page background: no shared band.
  assert.match(css('mobile-layout.css'), /#utility-modal\.is-mobile-page \.utility-modal-body \{ background: transparent; \}/);
  assert.match(css('runtime/alert-components.css'), /\.on-page-alert\.on-page-alert--flat \{ box-shadow: none; \}/);
  const overlay = css('runtime/utilities.css').match(/\.problematic-mutation-overlay \{[^}]*\}/)[0];
  assert.match(overlay, /background: color-mix\(in srgb, var\(--appearance-panel-background, var\(--panel\)\) 78%, transparent\);/);
  assert.match(overlay, /color: var\(--appearance-panel-ink, var\(--text\)\);/);
  assert.doesNotMatch(overlay, /rgba\(14, 22, 33/);
  assert.match(css('button-component.css'), /\.ui-input-action:has\(> input:disabled\) \{ opacity: \.45; cursor: not-allowed; \}/);
});

test('watcher warning retains title copy while the status icon stays green beside the separate warning control', () => {
  const context = {
    formatDurationCompact(value) { return String(value); },
  };
  vm.createContext(context);
  vm.runInContext(statusUiHelperSource, context, { filename: statusUiHelperPath });
  const status = {
    watcher_health: {
      state: 'warning',
      problems: [{ message: 'Some library changes may have been missed.' }],
    },
  };

  assert.equal(context.resolveStatusIndicatorTone(status), 'warning');
  assert.match(
    context.buildStatusIndicatorTitleText(status),
    /Some library changes may have been missed\./,
  );
  assert.match(
    fs.readFileSync(path.join(
      __dirname,
      '..',
      '..',
      '..',
      'music_app',
      'static',
      'css',
      'runtime',
      'non-album-and-player.css',
    ), 'utf8'),
    /\.status-indicator\.is-warning[^}]*color:\s*var\(--success\)/s,
  );
});

test('Problem exclusions use separate album and file compact tables without collapsing Rules layout', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.groupProblemIgnoreItems = () => [];
  const tableConfigs = [];
  context.buildCompactDataTable = (config) => {
    tableConfigs.push(config);
    return `<div role="table" data-action-track="${config.actionTrackWidth}">${config.rows.map((row) => (
      // A cell is its content, or an object holding it (CompactDataTable's cell shape).
      ['target', 'reason', 'action'].map((column) => row.cells[column]?.content ?? row.cells[column]).join('')
    )).join('')}</div>`;
  };
  const html = context.buildUtilityRuleDetail({
    key: 'problem-ignores',
    title: 'Problem exclusions',
    description: 'Album or file problems excluded from Problematic Files.',
    count: 2,
    album_items: [{
      row_key: 'opaque-album-cover',
      artist: 'Neal Morse',
      album: '?',
      year: '2005',
      problem_reason: 'Undecoded characters',
    }],
    file_items: [{
      row_key: 'opaque-file-year',
      filename: '01 First.flac',
      album: 'Album Alpha',
      problem_reason: 'Missing year',
    }],
  });

  assert.match(html, /Problem exclusions/);
  assert.match(html, /Album or file problems excluded from Problematic Files\./);
  assert.match(html, /ALBUM EXCLUSIONS/);
  assert.match(html, /FILE EXCLUSIONS/);
  assert.equal(tableConfigs.length, 2);
  assert.deepEqual(
    Array.from(tableConfigs[0].columnsConfig, (column) => column.label),
    ['Artist / Album', 'Reason', 'Actions'],
  );
  assert.deepEqual(
    Array.from(tableConfigs[1].columnsConfig, (column) => column.label),
    ['Filename', 'Reason', 'Actions'],
  );
  assert.ok(tableConfigs.every((config) => config.actionTrackWidth === '88px'));
  assert.ok(tableConfigs.every((config) => config.mobile === 'stack'));
  assert.equal((html.match(/>Revert rule</g) || []).length, 2);
  assert.equal((html.match(/Neal Morse - \? - 2005/g) || []).length, 1);
  assert.match(html, /01 First\.flac/);
  assert.match(html, /Album Alpha/);
});

test('pending Problem exclusions expose busy state and disable Revert until acknowledgement', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  let albumRows = [];
  context.buildCompactDataTable = (config) => {
    if (config.id === 'problem-exclusions-album') albumRows = config.rows;
    return config.rows.map((row) => row.cells.action).join('');
  };

  const html = context.buildUtilityRuleDetail({
    key: 'problem-ignores',
    count: 1,
    album_items: [{
      row_key: 'album::neal-morse-question-2005::undecoded-characters',
      artist: 'Neal Morse',
      album: '?',
      year: '2005',
      problem_reason: 'Undecoded characters',
      pending: true,
    }],
    file_items: [],
  });

  assert.equal(albumRows.length, 1);
  assert.match(albumRows[0].cells.action, /aria-busy="true"/);
  assert.match(albumRows[0].cells.action, /\bdisabled\b/);
  assert.match(albumRows[0].cells.action, />Revert rule</);
  assert.match(html, /aria-busy="true"/);
});

test('utility compact-table rendering fails loudly when the shared component is not registered', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  delete context.buildCompactDataTable;

  assert.throws(
    () => context.buildUtilityCompactTable({
      ariaLabel: 'Problem exclusions',
      columnsConfig: [{ key: 'target', label: 'Album' }],
      rows: [{ key: 'album-a', cells: { target: 'Album A' } }],
    }),
    /CompactDataTable|buildCompactDataTable|not (?:registered|available|loaded)/i,
    'a missing shared renderer must stop the owning surface instead of silently emitting degraded markup',
  );
});

test('saved loop entry uses the compact shared scissors control and inline range surface', () => {
  const context = loadLoopBuilderHelpers();
  context.buildLoopEditActionControl = ({ ownerId }) => (
    `<span data-loop-action-owner="${ownerId}"><button data-loop-action="enter" aria-label="Create another loop"></button></span>`
  );

  const html = context.buildUtilityLoopEntry({
    id: 'loop-1',
    name: 'Opening phrase',
    duration_seconds: 12,
  });

  assert.match(html, /data-loop-action-owner="saved-loop-loop-1"/);
  assert.match(html, /data-loop-action="enter"[^>]*aria-label="Create another loop"/);
  assert.match(
    html,
    /class="[^"]*playback-control-cluster[^"]*utility-loop-play-cluster"[^]*class="loop-play-control-button utility-loop-play"[^]*class="loop-play-control-actions utility-loop-actions"[^]*data-loop-action-owner="saved-loop-loop-1"/s,
    'saved loops must render the same Play/edit-control component hierarchy as the persistent player',
  );
  assert.match(html, /data-saved-loop-main-surface="loop-1"/);
  assert.match(html, /data-loop-range-surface/);
  assert.match(html, /data-loop-range-handle="start"/);
  assert.match(html, /data-loop-range-handle="end"/);
  assert.match(html, /data-loop-pitch-controls="loop-1"/);
  assert.doesNotMatch(html, /data-create-loop-from-saved=|data-saved-loop-editor=|>\s*Create another loop\s*</);
  assert.doesNotMatch(html, /\bBPM\b|metronome|pre-count/i);
});

test('saved loop player renders compact pitch copy and one top-right time slot', () => {
  const context = loadLoopBuilderHelpers();
  context.buildLoopEditActionControl = ({ ownerId }) => (
    `<span data-loop-action-owner="${ownerId}"></span>`
  );
  const html = context.buildUtilityLoopEntry({
    id: 'loop-1',
    name: 'Opening phrase',
    duration_seconds: 12,
  });

  assert.match(
    html,
    /data-loop-pitch-step="-1"[^>]*>\s*-\s*<\/button>\s*<span data-loop-pitch-value>0 pst<\/span>\s*<button[^>]*data-loop-pitch-step="1"[^>]*>\s*\+\s*<\/button>/,
  );
  assert.equal((html.match(/data-loop-time=/g) || []).length, 1);
  assert.doesNotMatch(html, /data-loop-range-times|data-loop-range-time=/);
  assert.match(html, /data-loop-player-top-row[^]*data-loop-pitch-control[^]*data-loop-time[^]*utility-loop-timeline-wrap/);
});

test('saved loop layout keeps edit timestamps in a dedicated row above the mono waveform', () => {
  const css = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css',
  ), 'utf8');
  const mainRule = css.match(/\.utility-loop-main\s*\{([^}]*)\}/s)?.[1] || '';
  const playRule = css.match(/\.loop-play-control-button\s*\{([^}]*)\}/s)?.[1] || '';
  const topRowRule = css.match(/\.utility-loop-player-top-row\s*\{([^}]*)\}/s)?.[1] || '';
  const timelineWrapRule = css.match(/\.utility-loop-timeline-wrap\s*\{([^}]*)\}/s)?.[1] || '';
  const globalRangeSurfaceRule = css.match(/\.loop-range-surface\s*\{([^}]*)\}/s)?.[1] || '';
  const savedRangeSurfaceRule = css.match(
    /\.utility-loop-timeline-wrap\s*>\s*\.loop-range-surface\s*\{([^}]*)\}/s,
  )?.[1] || '';
  const genericHandleRule = css.match(/\.loop-range-handle\s*\{([^}]*)\}/s)?.[1] || '';
  const savedPodRule = css.match(/\.loop-play-control-actions\s*\{([^}]*)\}/s)?.[1] || '';
  const savedActionRule = css.match(
    /\.utility-loop-play-cluster\s+\.loop-edit-action\s*\{([^}]*)\}/s,
  )?.[1] || '';
  assert.match(css, /\.utility-loop-shell\s*\{[^}]*align-items:\s*center/s);
  assert.match(mainRule, /display:\s*grid/);
  assert.match(
    mainRule,
    /grid-template-rows:\s*22px\s+44px/,
    'the saved player must reserve the same timestamp-row height when edit mode hides pitch',
  );
  assert.doesNotMatch(mainRule, /grid-template-rows:\s*auto/);
  assert.match(mainRule, /height:\s*70px/);
  assert.match(mainRule, /(?:row-)?gap:\s*4px/);
  assert.match(
    mainRule,
    /position:\s*relative/,
    'the saved player owns the timestamp and waveform row coordinate system',
  );
  assert.match(topRowRule, /position:\s*relative/);
  assert.doesNotMatch(topRowRule, /position:\s*absolute/);
  assert.match(timelineWrapRule, /position:\s*relative/);
  assert.match(
    timelineWrapRule,
    /grid-row:\s*2/,
    'the waveform occupies its own row below timestamps',
  );
  assert.doesNotMatch(
    timelineWrapRule,
    /transform\s*:/,
    'a transformed timeline wrapper traps the saved z4 range handles below the overlaid z3 Play pod',
  );
  assert.match(timelineWrapRule, /min-height:\s*44px/);
  assert.match(timelineWrapRule, /height:\s*44px/);
  assert.match(globalRangeSurfaceRule, /z-index:\s*2/);
  assert.match(savedPodRule, /position:\s*absolute/);
  assert.match(savedPodRule, /z-index:\s*4/);
  assert.match(genericHandleRule, /z-index:\s*4/);
  assert.match(
    savedRangeSurfaceRule,
    /z-index:\s*auto/,
    'the saved range surface must not trap its z4 handles below the overlaid z3 Play pod',
  );
  assert.doesNotMatch(
    savedRangeSurfaceRule,
    /pointer-events:\s*none/,
    'the saved range remains a real pointer-driven editing surface',
  );
  assert.match(savedPodRule, /pointer-events:\s*none/,
    'the structural overlay must not intercept the native Play button');
  assert.doesNotMatch(savedActionRule, /pointer-events:\s*none/,
    'visible saved action buttons inherit the engaged action owner hit behavior');
  assert.match(playRule, /pointer-events:\s*auto/);
  assert.match(css, /\.loop-edit-actions\s*\{[^}]*pointer-events:\s*none/s,
    'folded actions remain inert');
  assert.match(css, /\.loop-edit-actions\[data-loop-action-engaged="true"\]\s*\{[^}]*pointer-events:\s*auto/s,
    'only the engaged action owner restores native action hit behavior');
  assert.doesNotMatch(playRule, /(?:top|inset-block-start):\s*-\d/);
  assert.match(playRule, /top:\s*4px/);
  assert.match(css, /\[data-loop-control-style="companion"\]\s+\.loop-play-control-button\s*\{[^}]*top:\s*0/s);
  assert.match(playRule, /width:\s*var\(--loop-play-control-size\)/);
  assert.match(css, /\.utility-loop-main\.is-loop-editing\s+\.utility-loop-pitch-control\s*\{[^}]*display:\s*none/s);
  assert.doesNotMatch(css, /\.utility-loop-main\.is-loop-editing\s+\.utility-loop-time\s*\{[^}]*display:\s*none/s);
  assert.match(css, /\.utility-loop-pitch-control\s*\{[^}]*border:\s*0/s);
  assert.match(css, /\.utility-loop-pitch-control\s*\{[^}]*background:\s*transparent/s);
  assert.match(css, /\.utility-loop-pitch-control\s*\{[^}]*box-shadow:\s*none/s);
  assert.doesNotMatch(css, /\.utility-loop-entry:first-child\s*\{[^}]*padding-top:\s*0/s);
  assert.match(css, /\.utility-loop-group-main\s*\{[^}]*padding-top:\s*0/s);
  assert.doesNotMatch(css, /\.utility-loop-entry:first-child\s+\.utility-loop-shell\s*\{[^}]*padding-top:\s*0/s);
  assert.match(css, /\.utility-loop-entry\s*\{[^}]*padding:\s*16px\s+18px\s+24px/s);
});

function loadLogHistoryBuilderHelpers() {
  const persistedEntries = [];
  const stale = [];
  const context = {
    window: {},
    state: {
      utility: {
        activeTab: 'log-history',
        logHistory: [],
        logHistoryLoaded: false,
        selectedLogHistoryId: '',
        logHistoryController: { markStale: revision => stale.push(revision) },
      },
    },
    escapeHtml(value) {
      return String(value ?? '');
    },
    formatLogHistoryTimestamp(value) {
      return String(value || '');
    },
    async persistBrowserLogHistoryEntries(entries) {
      persistedEntries.push(...entries);
      return {
        items: entries.map((entry) => ({
          ...entry,
          source: 'this_browser',
          source_label: 'This browser',
        })),
        status: {
          persistent: true,
          storage: 'indexeddb',
          message: 'Stored in this browser.',
        },
      };
    },
    renderUtilityModalContent() {},
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), '../button-component.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'utility-log-history-ui.js'), 'utf8'), context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { context, persistedEntries, stale };
}

test('log history detail identifies the sanitized server source and exposes Copy log', () => {
  const { context } = loadLogHistoryBuilderHelpers();
  const html = context.buildUtilityLogHistoryDetail({
    id: 'entry-1',
    action: 'Tag edit completed',
    timestamp: '2026-07-24T18:19:20.000Z',
    source: 'this_browser',
    source_label: 'This browser',
    files: [],
  });
  assert.match(html, /this_browser/);
  assert.match(html, /data-log-history-action="copy"/);
  assert.match(html, /aria-label="Copy log"/);
});

test('immediate operation events mark the captured history stale without persisting or inserting them', async () => {
  const { context, persistedEntries, stale } = loadLogHistoryBuilderHelpers();
  const entry = {
    id: 'operation-entry-1',
    action: 'Cover update completed',
    timestamp: '2026-07-24T18:19:20.000Z',
  };
  await context.prependUtilityLogHistoryEntry(entry);
  assert.deepEqual(persistedEntries, []);
  assert.equal(context.state.utility.logHistory.length, 0);
  assert.deepEqual(stale, ['new-activity']);
});

test('Problem exclusions distinguish empty rules from a search with no matches', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  const empty = context.buildUtilityRuleDetail({ key: 'problem-ignores', album_items: [], file_items: [] });
  assert.match(empty, /No problem exclusions yet\./);
  context.matchesUtilityRuleSearch = () => false;
  const filtered = context.buildUtilityRuleDetail({ key: 'problem-ignores', album_items: [{ album: 'Elsewhere' }], file_items: [] });
  assert.match(filtered, /No problem exclusions match your search\./);
});

test('watchSaveTask hydrates an open merged destination from canonical visible state after a superseded refresh', async () => {
  const context = loadHelpers();
  const movedPath = 'D:\\Synthetic Music\\Merge Artist\\Temporary\\01 Move.mp3';
  const siblingPaths = Array.from(
    { length: 16 },
    (_value, index) => `D:\\Synthetic Music\\Merge Artist\\Source\\${String(index + 2).padStart(2, '0')} Stay.mp3`,
  );
  const originalAlbum = {
    key: 'temporary-destination',
    name: 'Temporary',
    album_artist: 'Merge Artist',
    preview_only: false,
    tracks: [{ path: movedPath, title: 'Move' }],
  };
  const optimisticMergedAlbum = {
    ...originalAlbum,
    key: 'canonical-source',
    request_key: 'canonical-source',
    identity_key: 'canonical-source',
    name: 'Source',
  };
  const canonicalCompactAlbum = {
    key: 'canonical-source',
    request_key: 'canonical-source',
    identity_key: 'canonical-source',
    name: 'Source',
    album_artist: 'Merge Artist',
    edition: 'Canonical edition',
    preview_only: true,
    track_count_preview: 17,
    tracks: [],
  };
  const hydratedCanonicalAlbum = {
    ...canonicalCompactAlbum,
    preview_only: false,
    tracks: [
      { path: movedPath, title: 'Move' },
      ...siblingPaths.map((path, index) => ({ path, title: `Stay ${index + 2}` })),
    ],
  };
  const loadedKeys = [];

  context.state.view.artist_groups = [{ artist: 'Merge Artist', albums: [originalAlbum] }];
  context.state.view.primary_artist_groups = context.state.view.artist_groups;
  context.state.view.family_artist_groups = [];
  context.state.modalReleases = [optimisticMergedAlbum];
  context.state.modalReleaseIndex = 0;
  context.document.getElementById = (id) => (id === 'track-modal' ? { hidden: false } : null);
  context.buildApiUrl = () => '/api/library';
  context.fetchAndRender = async () => {
    const group = { artist: 'Merge Artist', albums: [canonicalCompactAlbum] };
    context.state.view.artist_groups = [group];
    context.state.view.primary_artist_groups = [group];
    context.state.view.family_artist_groups = [];
    return false;
  };
  context.getAlbumRequestKey = (album) => String(album?.request_key || album?.key || '');
  context.getAlbumIdentity = (album) => String(album?.identity_key || album?.key || '');
  context.invalidateHydratedTrackModalAlbumDetails = () => {};
  context.loadTrackModalAlbumDetails = async (albumKey) => {
    loadedKeys.push(albumKey);
    return hydratedCanonicalAlbum;
  };
  context.cacheHydratedTrackModalAlbum = () => {};
  context.getAlbumReleaseSet = (album) => ({ releases: [album], selectedIndex: 0 });
  context.renderTrackModalRelease = () => {};
  context.showRepairAlert = () => {};

  await context.watchSaveTask('merge-back-task', {
    originalAlbum,
    problematicMutationOriginKey: '',
    optimisticAlbums: [optimisticMergedAlbum],
    tagEdits: { [movedPath]: { album: 'Source' } },
    terminalPayload: {
      ok: true,
      save_task_id: 'merge-back-task',
      save_task_status: 'completed',
      requires_view_refresh: true,
      updated_albums: [],
    },
  });

  assert.deepEqual(loadedKeys, ['canonical-source']);
  assert.equal(context.state.modalReleases[0].tracks.length, 17);
  assert.equal(context.state.modalReleases[0].preview_only, false);
});

test('PF Discogs and MusicBrainz buttons open a known artist page and search only when the artist is unknown', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  const opened = [];
  context.window.open = (url) => { opened.push(url); };
  context.buildDiscogsSearchUrl = () => 'https://www.discogs.com/search/?q=fallback';
  const unknown = { album_artist: 'Sample Artist', name: 'Sample Album', year: 1997 };
  const known = { ...unknown, musicbrainz_artist: {
    musicbrainz_url: 'https://musicbrainz.org/artist/0d2b2d0a-0000-4000-8000-000000000001',
    discogs_url: 'https://www.discogs.com/artist/12345',
  } };
  assert.match(context.buildMusicBrainzReleaseSearchUrl(unknown), /^https:\/\/musicbrainz\.org\/search\?query=Sample/);
  assert.equal(context.buildMusicBrainzReleaseSearchUrl(known), known.musicbrainz_artist.musicbrainz_url);
  context.openAlbumOnDiscogs(unknown);
  context.openAlbumOnDiscogs(known);
  context.openAlbumOnDiscogs({ ...unknown, musicbrainz_artist: { musicbrainz_url: known.musicbrainz_artist.musicbrainz_url } });
  assert.deepEqual(opened, ['https://www.discogs.com/search/?q=fallback', 'https://www.discogs.com/artist/12345', 'https://www.discogs.com/search/?q=fallback']);
});

test('reopening Settings keeps the Problematic Files search unless the route asks for a fresh list', () => {
  // Main 754510f36 and FTC-UTIL-PROBLEMS-001: "Reopening Settings keeps the search and clears the selection".
  const loaderSource = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'utility-loaders-and-cover-lookup.js',
  ), 'utf8');
  assert.match(loaderSource, /function openUtilityModal\(\{ resetSearch = false, resetSelection = true, forceLoad = true \} = \{\}\)/);
});

test('Edit Tags orders untagged multi-disc files by the disc in their folder, then by file name (Kiama)', () => {
  const context = loadHelpers();
  // Tracks are named by opaque references; an actor who may read paths gets each real location.
  const track = (folder, file) => {
    const location = ['N:', 'Music', 'Kiama', '2016 - Sign Of IV', folder, file].join('/');
    return { path: `ref:${location}`, file_name: file, display_path: location };
  };
  const ordered = context.orderAlbumTracks([
    track('cd2 (bonus)', '01. Come On Home.mp3'),
    track('CD1', '02. Tears.mp3'),
    track('cd2 (bonus)', '02. The Things You Do.mp3'),
    track('CD1', '01. Cold Black Heart.mp3'),
  ]);
  assert.deepEqual(Array.from(ordered, (item) => item.display_path.split('/').slice(-2).join('/')), [
    'CD1/01. Cold Black Heart.mp3',
    'CD1/02. Tears.mp3',
    'cd2 (bonus)/01. Come On Home.mp3',
    'cd2 (bonus)/02. The Things You Do.mp3',
  ]);
  assert.equal(context.getAlbumTrackDiscNumber({ display_path: 'D:/Music/TFK/Adam & Eve CD2/01.flac' }), 2);
  assert.equal(context.getAlbumTrackDiscNumber({ display_path: 'D:/Music/Band/Discography/01.flac' }), null);
  assert.equal(context.getAlbumTrackDiscNumber({ display_path: 'D:/Music/CD3/01.flac', disc_number: '1' }), 1, 'a disc tag wins');
});

test('Problematic Files names tagged tracks with their number and untagged tracks by file name', () => {
  const context = loadHelpers();
  // Main's track references (owner, 2026-12-02): a row carries its file name, never a path to read it from.
  context.getTrackFileName = (item) => String(item?.file_name || item?.filename || '');
  assert.equal(
    context.formatProblematicTrackLabel({ title: 'Bruit, silence - Bruit, repos', track_number: 1 }, { filename: '01 - Bruit.flac' }),
    '01. Bruit, silence - Bruit, repos',
  );
  assert.equal(
    context.formatProblematicTrackLabel({ title: 'Trio', track_number: null }, { path: 'TrackReference00000001', file_name: '03 - Trio.flac' }),
    '03 - Trio.flac',
  );
  assert.equal(context.formatProblematicTrackLabel({}, { filename: '07 - Untitled.mp3' }), '07 - Untitled.mp3');
});

test('Problematic Files highlights only the matching track title or filename substring', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
  assert.equal(
    context.highlightProblematicTrackLabel('03 - The Art of Noise.flac', 'art'),
    '03 - The <mark class="utility-track-search-match">Art</mark> of Noise.flac',
  );
  assert.equal(
    context.highlightProblematicTrackLabel('<Art>', 'art'),
    '&lt;<mark class="utility-track-search-match">Art</mark>&gt;',
  );
  assert.equal(context.highlightProblematicTrackLabel('Track', 'artist'), 'Track');
});

test('Problematic Files keeps complete filter types while a bounded refresh is pending', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.problematicFilesComplete = true;
  context.state.utility.problematicFiles = [
    { key: 'missing-year', problem_reasons: ['Missing year'] },
    { key: 'poor-art', problem_reasons: ['Poor art quality'] },
  ];
  assert.deepEqual(Array.from(context.getProblemReasonTypes()), ['Missing year', 'Poor art quality']);

  context.state.utility.problematicFilesComplete = false;
  context.state.utility.problematicFiles = [{ key: 'missing-year', problem_reasons: ['Missing year'] }];
  assert.deepEqual(Array.from(context.getProblemReasonTypes()), ['Missing year', 'Poor art quality']);
  const elements = {
    problemFilterButton: { classList: { toggle() {} }, setAttribute() {} },
    problemFilterMenu: { hidden: true, innerHTML: '' },
  };
  context.renderProblemFilterControls(elements);
  assert.match(elements.problemFilterMenu.innerHTML, /Poor art quality/);
  assert.doesNotMatch(elements.problemFilterMenu.innerHTML, /Loading more problem types/);
});

test('Problematic Files keeps a picked filter in its menu after the last row of its type leaves', () => {
  // A Retry that resolves the last "Provider unavailable" row leaves the type picked with nothing
  // listing it: the menu still offers it, marked, so the user can clear the filter hiding every row.
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.problematicFilesComplete = false;
  context.state.utility.completeProblemReasonTypes = ['Missing year'];
  context.state.utility.problematicFiles = [{ key: 'missing-year', problem_reasons: ['Missing year'] }];
  context.state.utility.selectedProblemFilters = ['MusicBrainz: Provider unavailable'];
  const elements = {
    problemFilterButton: { disabled: true, classList: { toggle() {} }, setAttribute() {} },
    problemFilterMenu: { hidden: true, innerHTML: '' },
  };

  context.renderProblemFilterControls(elements);

  assert.equal(elements.problemFilterButton.disabled, false);
  assert.match(elements.problemFilterMenu.innerHTML, /data-problem-filter-value="MusicBrainz: Provider unavailable"/);
  assert.match(elements.problemFilterMenu.innerHTML, /data-problem-filter-value="Missing year"/);
});

test('Problematic Files keeps a cold incomplete problem filter disabled and closed', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.problematicFilesComplete = false;
  context.state.utility.completeProblemReasonTypes = [];
  context.state.utility.problematicFiles = [{ problem_reasons: ['Missing year'] }];
  context.state.utility.problemDropdownOpen = true;
  const elements = {
    problemFilterButton: { disabled: false, classList: { toggle() {} }, setAttribute() {} },
    problemFilterMenu: { hidden: false, innerHTML: '' },
  };

  context.renderProblemFilterControls(elements);

  assert.equal(elements.problemFilterButton.disabled, true);
  assert.equal(context.state.utility.problemDropdownOpen, false);
  assert.equal(elements.problemFilterMenu.hidden, true);
  assert.doesNotMatch(elements.problemFilterMenu.innerHTML, /Loading more problem types/);
});

test('Problematic Files filter uses a shared inner scroll owner so its anchor outline stays fixed', () => {
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/utilities.css'), 'utf8');
  const menuRule = css.match(/\.utility-problem-filter-menu\s*\{([^}]*)\}/)?.[1] || '';
  const triggerCss = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/trigger-anchor.css'), 'utf8');
  const scrollRule = triggerCss.match(/\.trigger-anchor-scroll\s*\{([^}]*)\}/)?.[1] || '';

  assert.match(helperSource, /<div class="trigger-anchor-scroll">\$\{optionsHtml\}<\/div>/);
  assert.doesNotMatch(menuRule, /overflow-y:\s*auto/);
  assert.match(scrollRule, /overflow-y:\s*auto/);
  assert.match(scrollRule, /max-height:\s*var\(--trigger-anchor-scroll-max-height/);
});

test('track problem labels align while album problem labels stay content-sized', () => {
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/utilities.css'), 'utf8');
  assert.match(css, /\.utility-track-problem-labels > \.utility-problem-exclusion-pill \{[^}]*inline-size: min\(100%, 16rem\);/);
  assert.doesNotMatch(css, /\.utility-album-problem-labels > \.utility-problem-exclusion-pill[^}]*inline-size:/);
});

test('Problematic Files tag display toggle is compact and actionable in both states', () => {
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/utilities.css'), 'utf8');
  const toggleRule = css.match(/\.utility-repair-toggle\s*\{([^}]*)\}/)?.[1] || '';

  assert.match(helperSource, /showRepairedDisplay \? 'Displaying: converted tags' : 'Displaying: original tags'/);
  assert.match(helperSource, /aria-pressed="\$\{showRepairedDisplay \? 'true' : 'false'\}"/);
  assert.match(toggleRule, /min-height:\s*22px/);
  assert.match(toggleRule, /padding:\s*3px 8px/);
  assert.match(toggleRule, /font-size:\s*0\.71rem/);
  assert.match(toggleRule, /color:\s*var\(--text\)/);
  assert.doesNotMatch(toggleRule, /width:\s*140px/);
  assert.doesNotMatch(css, /\.utility-repair-toggle\.is-active\s*\{/);
});

test('Problematic Files reuses Album Details Edit Tags icon', () => {
  assert.match(
    helperSource,
    /ariaLabel: 'Edit Tags'[\s\S]*?iconClass: 'album-details-header__action-icon album-details-header__action-icon--edit'[\s\S]*?'data-open-tag-editor': '1'/,
  );
});

test('problematic track-path index matches the per-row lookup for long Loose Tracks lists', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const vm = require('node:vm');
  const albums = [
    { key: 'a', problematic_track_paths: ['x.mp3'], track_paths: ['x.mp3', 'y.mp3'] },
    { key: 'b', track_paths: ['y.mp3', 'z.mp3'] },
    { key: 'c', problematic_track_paths: ['z.mp3'] },
  ];
  const context = vm.createContext({ state: { utility: { problematicFiles: albums } }, window: {}, escapeHtml: value => value });
  vm.runInContext(fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/js/runtime/utility-list-builders.js'), 'utf8'), context);
  const index = context.buildProblematicAlbumTrackPathIndex();
  for (const trackPath of ['x.mp3', 'y.mp3', 'z.mp3', 'missing.mp3']) {
    assert.equal(index.get(trackPath) || null, context.getProblematicAlbumForTrackPath(trackPath), trackPath);
  }
});

test('problematic track-path index matches the per-row lookup for long Loose Tracks lists', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const vm = require('node:vm');
  const albums = [
    { key: 'a', problematic_track_paths: ['x.mp3'], track_paths: ['x.mp3', 'y.mp3'] },
    { key: 'b', track_paths: ['y.mp3', 'z.mp3'] },
    { key: 'c', problematic_track_paths: ['z.mp3'] },
  ];
  const context = vm.createContext({ state: { utility: { problematicFiles: albums } }, window: {}, escapeHtml: value => value });
  vm.runInContext(fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/js/runtime/utility-list-builders.js'), 'utf8'), context);
  const index = context.buildProblematicAlbumTrackPathIndex();
  for (const trackPath of ['x.mp3', 'y.mp3', 'z.mp3', 'missing.mp3']) {
    assert.equal(index.get(trackPath) || null, context.getProblematicAlbumForTrackPath(trackPath), trackPath);
  }
});

// Owner (2026-11-23): a finishing save is watched until it ends, so the page never stays silent. The
// "Tags still updating" notice still shows at about a minute; polling then slows and continues.
test('watchSaveTask keeps watching a finishing save past the usual polls until it completes', async () => {
  const context = loadHelpers();
  const alerts = [];
  const waits = [];
  let fetchCount = 0;
  context.fetch = async () => {
    fetchCount += 1;
    const status = fetchCount < 150 ? 'finishing' : 'failed';
    return { ok: true, async json() { return { ok: true, status, error: 'stop here' }; } };
  };
  context.waitForBrowserTimeout = async (ms) => { waits.push(ms); };
  context.showRepairAlert = (...args) => alerts.push(args);
  context.settleTagEditViewMutation = () => {};
  context.releaseFailedTagEditViewMutation = () => {};

  await context.watchSaveTask('finishing-task');

  assert.equal(fetchCount, 150, 'a finishing save stopped being watched before it ended');
  const notices = alerts.filter(([message]) => message === 'Your edits remain queued.');
  assert.equal(notices.length, 1, 'the "Tags still updating" notice shows once');
  assert.ok(Math.max(...waits) <= 5000 && Math.max(...waits) > 500, `polling slowed to at most 5 s: ${Math.max(...waits)}`);
});

// 6.5 (11-24), owner-approved wording: an Ignore or Unignore the library could not apply after a held
// publication is reported in the problem exclusions rule through the shared alert, never left showing as pending.
test('the problem exclusions rule reports rule changes that were not applied, in the approved words', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  const rule = { key: 'problem-ignores', title: 'Problem exclusions', album_items: [], file_items: [] };
  context.state.utility.failedIgnoredRepairs = [];
  assert.doesNotMatch(context.buildUtilityRuleDetail(rule), /on-page-alert/);
  const failed = (name, reason, kind) => ({
    row_key: `${name}::problem-file::x`, scope: 'file', filename: name, problem_reason: reason, failure_kind: kind,
  });
  context.state.utility.failedIgnoredRepairs = [failed('03 Song.flac', 'Missing year', 'error')];
  let html = context.buildUtilityRuleDetail(rule);
  assert.match(html, /data-on-page-alert="error"/);
  assert.match(html, />This change wasn(?:'|&#0?39;)t applied</);
  assert.match(html, />03 Song\.flac: Missing year\. The library could not save it\. Change it again to try once more\.</);
  context.state.utility.failedIgnoredRepairs = [
    failed('03 Song.flac', 'Missing year', 'stuck'), failed('04 Song.flac', 'Missing cover art', 'stuck'),
  ];
  html = context.buildUtilityRuleDetail(rule);
  assert.match(html, />2 changes weren(?:'|&#0?39;)t applied</);
  assert.match(html, />03 Song\.flac: Missing year\. 04 Song\.flac: Missing cover art\. It was still waiting after the library finished updating\. Change it again to try once more\.</);
});

// Owner (11-24): a rule whose album or file is no longer in the library says so, beside its own Revert rule button.
test('a rule whose album or file is gone says it applies to nothing, beside its Revert rule button', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.failedIgnoredRepairs = [];
  const html = context.buildUtilityRuleDetail({
    key: 'problem-ignores', title: 'Problem exclusions', album_items: [],
    file_items: [{
      row_key: 'C:\Music\Gone\03 Song.flac::problem-file::missing-year', scope: 'file', filename: '03 Song.flac',
      problem_reason: 'Missing year', target_missing: true, missing_name: '03 Song.flac',
    }, {
      row_key: 'C:\Music\Here\01 Here.flac::problem-file::missing-year', scope: 'file', filename: '01 Here.flac',
      problem_reason: 'Missing year',
    }],
  });
  assert.match(html, /data-small-alert="warning"/);
  assert.match(html, /03 Song\.flac is no longer in your library\. This rule applies to nothing\. Revert rule\?/);
  assert.equal((html.match(/data-small-alert=/g) || []).length, 1, 'only the gone rule says so');
  assert.equal((html.match(/data-revert-problem-ignore=/g) || []).length, 2, 'each rule keeps its Revert rule button');
  // Owner (12-03): its target and reason show as inactive; its Revert rule stays enabled and looks as ever.
  const row = (name) => html.slice(html.lastIndexOf('<div role="row"', html.indexOf(name)), html.indexOf('</button>', html.indexOf(name)));
  const cell = (rowHtml, column) => rowHtml.match(new RegExp(`<div role="cell" data-cdt-column="${column}"[^>]*>`))[0];
  const gone = row('03 Song.flac');
  assert.match(cell(gone, 'target'), /aria-disabled="true"/);
  assert.match(cell(gone, 'reason'), /aria-disabled="true"/);
  assert.doesNotMatch(cell(gone, 'action'), /aria-disabled/);
  assert.doesNotMatch(gone.slice(gone.indexOf('<button')), /disabled/);
  const here = row('01 Here.flac');
  assert.doesNotMatch(here, /aria-disabled/);
});

// Owner (2026-11-24): problem filters narrow the list only. An open entry shows every problem it has, as
// album labels and per-track rows, whatever the filters, and never says nothing matches them.
test('problem filters never hide an open entry\'s problems', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  const path = 'C:\Music\Juha\Tales\01.flac';
  const album = {
    key: 'tales', tracks: [{ path }], problem_reasons: ['Album name mismatch', 'Duplicate files', 'Missing year'],
    album_problem_rows: [{ reason: 'Album name mismatch', row_key: 'a' }, { reason: 'Duplicate files', row_key: 'b' }],
    track_problem_rows: [{ path, reasons: ['Missing year'], ignorable_reasons: [{ reason: 'Missing year', row_key: 'c' }] }],
    suggested_edits: [{ id: 'year', path, reason: 'Missing year', field: 'year', original: '', corrected: '2013' }],
  };
  const labels = html => [...html.matchAll(/<(?:button|span) class="alert-label[^>]*>([^<]*)</g)]
    .map(match => match[1]).sort();
  context.state.utility.selectedProblemFilters = [];
  const unfiltered = context.buildDetectedProblemsHtml(album);
  for (const filters of [['Album name mismatch'], ['Duplicate files'], ['Missing year'], ['Album name mismatch', 'Missing year']]) {
    context.state.utility.selectedProblemFilters = filters;
    const filtered = context.buildDetectedProblemsHtml(album);
    assert.deepEqual(labels(filtered), labels(unfiltered), `filters ${filters.join(', ')}`);
    assert.ok(filtered.includes(`data-problematic-track-path="${path}"`), 'the per-track row stays');
    assert.ok(!filtered.includes('match the selected filters'));
  }
  assert.deepEqual(labels(unfiltered).filter(label => !label.includes('2013')),
    ['Album name mismatch', 'Duplicate files', 'Missing year']);
});

test('a merge completed from a hydrated destination declares every merged track as its membership (FTC-TAGS-020)', () => {
  // Restore 5: the optimistic destination carried only the moved track's path; merged with the hydrated
  // source it listed 13 tracks but kept that one path, so Album Details trimmed it to one row.
  const context = loadHelpers();
  const path = (number) => `D:/Music/DDT/Studio/${String(number).padStart(2, '0')}.mp3`;
  const hydrated = {
    key: 'source', name: 'Studio', album_artist: 'DDT', year: 1999, preview_only: false,
    tracks: Array.from({ length: 12 }, (_, index) => ({ path: path(index + 5) })),
    track_paths: Array.from({ length: 12 }, (_, index) => path(index + 5)),
  };
  const candidate = {
    key: 'source', name: 'Studio', album_artist: 'DDT', year: 1999, preview_only: true,
    tracks: [{ path: path(4) }], track_paths: [path(4)], track_count_preview: 13,
  };
  const { track_paths: _paths, ...hydratedWithoutMembership } = hydrated;
  for (const visible of [hydrated, hydratedWithoutMembership]) {
    const merged = context.mergeVisibleAlbumWithOptimisticCandidate(visible, candidate);
    assert.equal(merged.tracks.length, 13);
    assert.deepEqual(new Set(merged.track_paths), new Set(merged.tracks.map((track) => track.path)));
  }
});

// Owner (2026-11-25, round 12): the open entry's info block has one Paths row: the label on its own line and
// each folder of the entry and its duplicates on its own indented line, once. Only path readers receive them.
test('the Problematic Files detail header names every folder once under one Paths label', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.buildUtilityAlbumArtbox = () => '<div class="album-artbox"></div>';
  context.buildAlbumDisplayCoverUrl = () => '';
  context.getAvailableAlbumMoveActions = () => [];
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/problematic-album-helpers.js'), 'utf8'), context);
  context.state.utility.selectedProblemFilters = [];
  const album = {
    key: 'real', name: 'Real Album', album_artist: 'Artist', year: 2026, tracks: [], problem_reasons: ['Duplicate files'],
    album_folders: ['D:\\Music\\Orphan', 'D:\\Music\\Real Album'],
    album_problem_rows: [], track_problem_rows: [], allowed_actions: {},
  };
  const folderRows = html => [...html.matchAll(/<div class="utility-detail-meta" data-problematic-detail-folders="(\w+)"><span class="utility-detail-meta-label">([^<]*)<\/span>((?:<span class="utility-detail-meta-value" data-problematic-detail-folder>[^<]*<\/span>)*)<\/div>/g)]
    .map(match => [match[1], match[2], [...match[3].matchAll(/folder>([^<]*)</g)].map(folder => folder[1])]);
  const html = context.buildProblematicAlbumDetail(album);
  assert.deepEqual(folderRows(html), [['album', 'Paths:', ['D:\\Music\\Orphan', 'D:\\Music\\Real Album']]]);
  assert.ok(!html.includes('Duplicate files path'), 'no separate duplicate row');
  assert.deepEqual(folderRows(context.buildProblematicAlbumDetail({ ...album, album_folders: ['D:\\Music\\Real Album'] })),
    [['album', 'Path:', ['D:\\Music\\Real Album']]]);
  const { album_folders: _albumFolders, ...memberAlbum } = album;
  assert.deepEqual(folderRows(context.buildProblematicAlbumDetail(memberAlbum)), []);
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/utilities.css'), 'utf8');
  assert.match(css, /\.utility-detail-meta-value\s*\{[^}]*display:\s*block[^}]*margin-inline-start:/u, 'values sit indented under the label');
});

// Owner (2026-11-25): the third column is "Current Value -> Suggested Value": a suggested edit shows
// current -> suggested as before; a row without one shows its current values, so a mixed-folder row
// names the fields that differ across its folder.
test('a problem row without a suggested edit shows its current values', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.selectedProblemFilters = [];
  context.state.utility.searchQuery = '';
  const mixed = 'C:\Music\Mixed\01.flac';
  const year = 'C:\Music\Mixed\02.flac';
  const album = {
    key: 'mixed', tracks: [{ path: mixed }, { path: year }], problem_reasons: ['Mixed album metadata in one folder', 'Missing year'],
    album_problem_rows: [],
    track_problem_rows: [
      { path: mixed, reasons: ['Mixed album metadata in one folder'], ignorable_reasons: [],
        current_values: [{ field: 'album_artist', label: 'Album artist', value: 'Cyan' }, { field: 'album', label: 'Album', value: 'Crown' }] },
      { path: year, reasons: ['Missing year'], ignorable_reasons: [], current_values: [{ field: 'year', label: 'Year', value: null }] },
    ],
    suggested_edits: [{ id: 'y', path: year, field: 'year', type: 'year', reason: 'Missing year', original: null, corrected: 2008 }],
    allowed_actions: {},
  };
  const html = context.buildDetectedProblemsHtml(album);
  assert.ok(html.includes('Current Value -&gt; Suggested Value') || html.includes('Current Value -> Suggested Value'));
  const current = [...html.matchAll(/data-problem-current-values>([^<]*)</g)].map(match => match[1]);
  assert.deepEqual(current, ['Album artist: Cyan, Album: Crown'], 'only the row without a suggestion shows current values');
  assert.ok(html.includes('data-problem-suggestion-id="y"'), 'the suggested edit still shows current -> suggested');
});

// A file nothing can be played from has no tag values to show: its row says what is wrong with it, in the server's
// own sentence, and the label is drawn as every other file problem.
test('a damaged or empty file\'s row says what is wrong with it', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
  context.state.utility.selectedProblemFilters = [];
  context.state.utility.searchQuery = '';
  const row = (path, reason, sentence) => ({
    path, reasons: [reason], ignorable_reasons: [{ reason, field: 'problem-file', path, row_key: `${path}::key` }],
    current_values: [], problem_sentence: sentence,
  });
  const html = context.buildDetectedProblemsHtml({
    key: 'damaged', tracks: [], problem_reasons: ['Broken Files'], album_problem_rows: [],
    allowed_actions: {},
    track_problem_rows: [
      row('a.mp3', 'Broken Files', 'The file is <damaged>.'),
      row('b.mp3', 'Broken Files', 'The file is empty.'),
      { path: 'c.mp3', reasons: ['Missing year'], ignorable_reasons: [], current_values: [] },
    ],
  });
  assert.deepEqual([...html.matchAll(/data-problem-sentence>([^<]*)</g)].map(match => match[1]),
    ['The file is &lt;damaged&gt;.', 'The file is empty.']);
  assert.ok(html.includes('data-problem-exclusion-reason="Broken Files"'));
});

// A broken file with a good copy beside it is a duplicate too: its row shows both labels and names the good file by
// the link every duplicate has, after what is wrong with it.
test('a broken file with a good copy beside it names that copy', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
  context.state.utility.selectedProblemFilters = [];
  context.state.utility.searchQuery = '';
  const broken = '/m/Strays/01 - Harbor.mp3';
  const copy = (number, path, album) => ({
    copy_number: number, album_title: album, folder_name: 'Strays', track_count: 1,
    tracks: [{ path, file_name: path.split('/').pop(), title: 'Harbor', track_number: 1, disc_number: null }],
  });
  const album = {
    key: 'strays', tracks: [], problem_reasons: ['Broken Files', 'Duplicate files'], album_problem_rows: [],
    allowed_actions: {},
    duplicate_copy_review: [copy(1, broken, null), copy(2, '/m/Strays/01 Harbor.mp3', 'Good Album')],
    track_problem_rows: [{ path: broken, filename: '01 - Harbor.mp3', reasons: ['Broken Files', 'Duplicate files'],
      ignorable_reasons: [], current_values: [], problem_sentence: 'The file is empty.' }],
  };
  const html = context.buildDetectedProblemsHtml(album);
  assert.match(html, /data-problem-sentence>The file is empty\.<\/span><span class="duplicate-copy-links"/);
  assert.match(html, /data-open-duplicate-copy="problematic-duplicate-review-2">Copy 2<\/button><span class="utility-detail-meta">Good Album · 1\. Harbor</);
});

test('a filter saved under one of the two labels before "Broken Files" finds the broken files', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  for (const former of ['Empty audio file', 'Damaged audio file']) {
    assert.equal(context.normalizeProblemFilterReason(former), 'Broken Files');
  }
});

// Owner (2026-11-25): a mixed-folder entry lists the folder's other album after its own tracks, in one table,
// each row with its own problems and values.
test('a mixed folder entry lists the other album\'s tracks after its own, with their own values', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.selectedProblemFilters = [];
  context.state.utility.searchQuery = '';
  const own = 'C:\Music\Are You There\01.flac';
  const other = 'C:\Music\Are You There\Breathe.flac';
  const album = {
    key: 'michal::are you there', tracks: [{ path: own, title: 'Intro', track_number: 1 }],
    problem_reasons: ['Mixed album metadata in one folder'], album_problem_rows: [], allowed_actions: {},
    track_problem_rows: [{ path: own, reasons: ['Mixed album metadata in one folder'], ignorable_reasons: [],
      current_values: [{ field: 'album_artist', label: 'Album artist', value: 'Michał Łapaj' }] }],
    folder_neighbor_rows: [{ path: other, album_key: 'are you there::breathe', album_title: 'Breathe', track_title: 'Breathe',
      track_number: 1, reasons: ['Mixed album metadata in one folder'], ignorable_reasons: [], suggested_edits: [],
      current_values: [{ field: 'album_artist', label: 'Album artist', value: 'Are You There' }] }],
  };
  const html = context.buildDetectedProblemsHtml(album);
  const order = [...html.matchAll(/data-problematic-track-path="([^"]+)"/g)].map(match => match[1]);
  assert.deepEqual([...new Set(order)], [own, other], 'own tracks first, then the other album');
  assert.ok(html.includes('data-problematic-folder-neighbor="are you there::breathe"'));
  assert.deepEqual([...html.matchAll(/data-problem-current-values>([^<]*)</g)].map(match => match[1]),
    ['Album artist: Michał Łapaj', 'Album artist: Are You There']);
  assert.ok(html.includes('01. Breathe'), 'the other album\'s row names its track');
});

// FTC-TAGS-050 (instrumented hosted run 46273444770): a save that gives an album a new Album Artist drew the new
// artist's section at the end of the loaded gallery (21604) instead of right after E2E Rarity Artist (14343), so
// the card was not in place until the server answered.
test('a new artist section from an Album Artist edit takes its sorted place in the root gallery', () => {
  const context = loadHelpers();
  context.state.view.selected_artist = '';
  const album = (name) => ({ key: `x::${name}`, name, tracks: [] });
  const groups = [
    { artist: 'E2E Rarity Artist', artist_display: 'E2E Rarity Artist', albums: [album('Kept')] },
    { artist: 'Flaming Row', artist_display: 'Flaming Row', albums: [album('Other')] },
  ];
  const next = context.appendMigratedAlbumsToSemanticGroups(groups, [
    { album: album('Two Track Rarity Fixture'), artist: 'E2E Reconciled Artist' },
  ]);
  assert.deepEqual(next.map((group) => group.artist), ['E2E Rarity Artist', 'E2E Reconciled Artist', 'Flaming Row']);

  // An artist page keeps its own section order.
  context.state.view.selected_artist = 'Flaming Row';
  const page = context.appendMigratedAlbumsToSemanticGroups(groups, [
    { album: album('Two Track Rarity Fixture'), artist: 'E2E Reconciled Artist' },
  ]);
  assert.deepEqual(page.map((group) => group.artist), ['E2E Rarity Artist', 'Flaming Row', 'E2E Reconciled Artist']);
});

// Owner report (11-29, Dark Moor2): an artist whose only own album an edit removes keeps its page and shows FEATURED
// ON from the tracks still credited to it. Its family comes from MusicBrainz and links made by hand, never from
// its albums, so an edit leaves the family as it is.
function darkMoorShadowland() {
  const path = (number) => `D:/Music/Metal/Dark Moor/2002 - Shadowland/${String(number).padStart(2, "0")}.flac`;
  const track = (number, artist, albumArtist) => ({
    path: path(number), title: `Track ${number}`, track_number: number, album: 'Shadowland', year: 2002,
    artist, album_artist: albumArtist,
  });
  const featuredTracks = Array.from({ length: 9 }, (_, index) => index + 2)
    .map((number) => track(number, number <= 3 ? 'Dark Moor2' : 'Dark Moor', 'Dark Moor'));
  return {
    path,
    own: { key: 'dark moor2::shadowland', name: 'Shadowland', album_artist: 'Dark Moor2', year: 2002,
      tracks: [track(1, 'Dark Moor', 'Dark Moor2')], track_count_preview: 1 },
    featured: { key: 'dark moor::shadowland', name: 'Shadowland', album_artist: 'Dark Moor', year: 2002,
      artist_relationship: 'featured', tracks: featuredTracks, track_count_preview: 9 },
    merged: { key: 'dark moor::shadowland', name: 'Shadowland', album_artist: 'Dark Moor', year: 2002,
      tracks: [track(1, 'Dark Moor', 'Dark Moor'), ...featuredTracks], track_count_preview: 10 },
    discography: [
      { key: 'dark moor::tarot', name: 'Tarot', album_artist: 'Dark Moor', year: 2009,
        tracks: [track(11, 'Dark Moor', 'Dark Moor')] },
      { key: 'dark moor::ars musica', name: 'Ars Musica', album_artist: 'Dark Moor', year: 2013,
        tracks: [track(12, 'Dark Moor', 'Dark Moor')] },
    ],
  };
}

test('an artist that loses its only own album shows FEATURED ON and keeps its family, as the server does', () => {
  const context = loadHelpers();
  const { path, own, featured, merged, discography } = darkMoorShadowland();
  const primary = { artist: 'Dark Moor2', albums: [own, featured] };
  const family = { artist: 'Dark Moor', albums: discography };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Dark Moor2',
    related_artists: ['Dark Moor'],
    artist_groups: [primary, family],
    primary_artist_groups: [primary],
    family_artist_groups: [family],
  };

  context.applyUpdatedAlbumsToCurrentView([merged], {
    originalAlbum: own,
    skipRender: true,
    tagEdits: { [path(1)]: { album_artist: 'Dark Moor' } },
  });

  const view = JSON.parse(JSON.stringify(context.state.view));
  assert.deepEqual(view.family_artist_groups.map((group) => [group.artist, group.albums.length]), [['Dark Moor', 2]]);
  assert.deepEqual(view.related_artists, ['Dark Moor']);
  assert.deepEqual(view.primary_artist_groups.map((group) => [group.artist, group.albums.map((album) => [
    album.name, album.album_artist, album.artist_relationship, album.tracks.length])]),
  [['Dark Moor2', [['Shadowland', 'Dark Moor', 'featured', 10]]]]);
  assert.equal(view.album_count, 3);
  assert.equal(view.artist_count, 2);
});

test('an artist that keeps an own album keeps its family in the post-save guess', () => {
  const context = loadHelpers();
  const { path, own, featured, merged, discography } = darkMoorShadowland();
  const second = { key: 'dark moor2::demo', name: 'Demo', album_artist: 'Dark Moor2', year: 2020,
    tracks: [{ path: 'D:/Music/Metal/Dark Moor/2020 - Demo/01.flac', artist: 'Dark Moor2', album_artist: 'Dark Moor2' }] };
  const primary = { artist: 'Dark Moor2', albums: [own, second, featured] };
  const family = { artist: 'Dark Moor', albums: discography };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Dark Moor2',
    related_artists: ['Dark Moor'],
    artist_groups: [primary, family],
    primary_artist_groups: [primary],
    family_artist_groups: [family],
  };

  context.applyUpdatedAlbumsToCurrentView([merged], {
    originalAlbum: own,
    skipRender: true,
    tagEdits: { [path(1)]: { album_artist: 'Dark Moor' } },
  });

  const view = JSON.parse(JSON.stringify(context.state.view));
  assert.deepEqual(view.related_artists, ['Dark Moor']);
  assert.deepEqual(view.family_artist_groups.map((group) => group.artist), ['Dark Moor']);
});

test('FTC-TAGS-051 a save that takes the last credit of the page\'s artist keeps the page and names the artist to open', () => {
  const context = loadHelpers();
  const { path, merged } = darkMoorShadowland();
  const featured = { ...merged, artist_relationship: 'featured',
    tracks: merged.tracks.map((track, index) => (index === 1 || index === 2 ? { ...track, artist: 'Dark Moor2' } : track)) };
  const primary = { artist: 'Dark Moor2', albums: [featured] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Dark Moor2',
    related_artists: [],
    artist_groups: [primary],
    primary_artist_groups: [primary],
    family_artist_groups: [],
  };
  const before = JSON.stringify(context.state.view);
  const opened = [];

  context.applyUpdatedAlbumsToCurrentView([merged], {
    originalAlbum: featured,
    skipRender: true,
    tagEdits: { [path(2)]: { artist: 'Dark Moor' }, [path(3)]: { artist: 'Dark Moor' } },
    onSelectedArtistEmptied: (artist) => opened.push(artist),
  });

  assert.equal(JSON.stringify(context.state.view), before);
  assert.deepEqual(opened, ['Dark Moor']);
});

test("FTC-TAGS-051 a split of the artist's album to another Album Artist keeps the page until the server answers", () => {
  const context = loadHelpers();
  const { path, own, merged, discography } = darkMoorShadowland();
  const remaining = { ...merged, tracks: merged.tracks.slice(1), track_count_preview: 9 };
  const primary = { artist: 'Dark Moor', albums: [merged, ...discography] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Dark Moor',
    related_artists: [],
    artist_groups: [primary],
    primary_artist_groups: [primary],
    family_artist_groups: [],
  };
  const before = JSON.stringify(context.state.view);

  context.applyUpdatedAlbumsToCurrentView([remaining, own], {
    originalAlbum: merged,
    skipRender: true,
    tagEdits: { [path(1)]: { album_artist: 'Dark Moor2' } },
  });

  assert.equal(JSON.stringify(context.state.view), before);
});

test("FTC-TAGS-051 a family member's album that comes to credit the page's artist shows under its Featured On", () => {
  const context = loadHelpers();
  const { discography } = darkMoorShadowland();
  const [tarot] = discography;
  const demo = { key: 'dark moor2::demo', name: 'Demo', album_artist: 'Dark Moor2', year: 2020,
    tracks: [{ path: 'D:/Music/Metal/Dark Moor/2020 - Demo/01.flac', artist: 'Dark Moor2', album_artist: 'Dark Moor2' }] };
  const primary = { artist: 'Dark Moor2', albums: [demo] };
  const family = { artist: 'Dark Moor', albums: [tarot] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Dark Moor2',
    related_artists: ['Dark Moor'],
    artist_groups: [primary, family],
    primary_artist_groups: [primary],
    family_artist_groups: [family],
  };
  const credited = { ...tarot, tracks: tarot.tracks.map((track) => ({ ...track, artist: 'Dark Moor2' })) };

  context.applyUpdatedAlbumsToCurrentView([credited], {
    originalAlbum: tarot,
    skipRender: true,
    tagEdits: { [tarot.tracks[0].path]: { artist: 'Dark Moor2' } },
  });

  const view = JSON.parse(JSON.stringify(context.state.view));
  assert.deepEqual(view.family_artist_groups, []);
  assert.deepEqual(view.related_artists, ['Dark Moor']);
  assert.deepEqual(view.primary_artist_groups.map((group) => [group.artist, group.albums.map((album) => [
    album.name, album.artist_relationship || 'owned'])]), [['Dark Moor2', [['Demo', 'owned'], ['Tarot', 'featured']]]]);
});

// FTC-ALBUM-DETAILS-006: an album-only split of a compilation names the new album after its one track artist, yet
// no Album Artist was edited; the split shows at Save.
test('an album-only split whose new album takes its track artist still renders at Save', () => {
  const context = loadHelpers();
  const track = (number, artist, album = 'Signal Collection') => ({
    path: `D:/Music/Signal Collection/0${number}.flac`, title: `Track ${number}`, track_number: number,
    album, artist, album_artist: 'Various Artists',
  });
  const original = { key: 'various artists::signal collection', name: 'Signal Collection', album_artist: 'Various Artists',
    year: 2020, tracks: [track(1, 'Signal Artist'), track(2, 'Other Artist')] };
  const remaining = { ...original, tracks: [original.tracks[1]] };
  const split = { key: 'signal artist::split signal', name: 'Split Signal', album_artist: 'Signal Artist', year: 2020,
    tracks: [track(1, 'Signal Artist', 'Split Signal')] };
  const primary = { artist: 'Various Artists', albums: [original] };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Various Artists',
    related_artists: [],
    artist_groups: [primary],
    primary_artist_groups: [primary],
    family_artist_groups: [],
  };
  const before = JSON.stringify(context.state.view);

  context.applyUpdatedAlbumsToCurrentView([remaining, split], {
    originalAlbum: original,
    skipRender: true,
    tagEdits: { [original.tracks[0].path]: { album: 'Split Signal' } },
  });

  assert.notEqual(JSON.stringify(context.state.view), before);
});

// Owner (2026-12-01, "Switch all, keep arrow"): the tag display toggle switches every repaired value in the
// track rows. Original mode shows each value as the file holds it; converted mode keeps "original → converted".
test('the tag display toggle switches every repaired track value between the file value and original → converted', () => {
  const { context } = loadProblematicTrackNavigationHelpers();
  context.state.utility.selectedProblemFilters = [];
  context.state.utility.searchQuery = '';
  const repaired = 'C:\Music\Enc\01 - Track 1.mp3';
  const numbered = 'C:\Music\Enc\02 - Track 2.mp3';
  const album = {
    key: 'enc', has_encoding_repairs: true, problem_reasons: ['Encoding problem'], album_problem_rows: [], allowed_actions: {},
    tracks: [{ path: repaired, title: 'Broken Signal' }, { path: numbered, title: 'Fixed Title', track_number: 2 }],
    repair_preview_rows: [
      { path: repaired, field: 'artist', original: 'Ãrtist', repaired: 'Artist' },
      { path: repaired, field: 'title', original: 'BrÃ¶ken', repaired: 'Broken Signal' },
      { path: numbered, field: 'title', original: 'FÃ¯xed', repaired: 'Fixed Title' },
    ],
    suggested_edits: [
      { id: 'a', path: repaired, field: 'artist', type: 'artist', original: 'Ãrtist', corrected: 'Artist' },
      { id: 't', path: repaired, field: 'title', type: 'title', original: 'BrÃ¶ken', corrected: 'Broken Signal' },
    ],
    track_problem_rows: [
      { path: repaired, filename: '01 - Track 1.mp3', reasons: ['Encoding problem'], ignorable_reasons: [] },
      { path: numbered, filename: '02 - Track 2.mp3', reasons: ['Encoding problem'], ignorable_reasons: [],
        current_values: [{ field: 'title', label: 'Title', value: 'FÃ¯xed' }] },
    ],
  };
  const shown = () => {
    const html = context.buildDetectedProblemsHtml(album);
    return {
      labels: [...html.matchAll(/class="utility-track-problem-file"[^>]*>([^<]*)</g)].map(match => match[1]),
      html,
      current: [...html.matchAll(/data-problem-current-values>([^<]*)</g)].map(match => match[1]),
    };
  };
  context.state.utility.showRepairedDisplay = true;
  const converted = shown();
  assert.deepEqual(converted.labels, ['01 - Track 1.mp3', '02. Fixed Title']);
  assert.deepEqual(converted.current, ['Title: FÃ¯xed → Fixed Title']);
  assert.ok(converted.html.includes('Artist: Ãrtist → Artist') && converted.html.includes('Title: BrÃ¶ken → Broken Signal'));
  context.state.utility.showRepairedDisplay = false;
  const original = shown();
  assert.deepEqual(original.labels, ['01 - Track 1.mp3', '02. FÃ¯xed']);
  assert.deepEqual(original.current, ['Title: FÃ¯xed']);
  assert.ok(original.html.includes('Artist: Ãrtist<') && original.html.includes('Title: BrÃ¶ken<'));
  assert.ok(!original.html.includes('→'), 'original mode shows no converted value');
});

// FTC-UTIL-PROBLEMS-017 (owner, 2026-12-01: never a partial or wrong frame). A fixed album leaving a list
// scrolled to its end shrinks the list, so the settle's render reads the offset the browser clamped to; the
// settle then restores the owned offset. Without mounting that offset's window in the same task, the next
// painted frame showed the clamped offset's rows (one row too many at the top) until a scroll event re-rendered.
// The line after the last row while a refresh reads the list's further pages ("Loading more results…").
for (const refreshLine of ['absent', 'shown when the save settles, then gone', 'shown after the save settled, then gone']) {
test(`Problematic Files removal mounts the restored offset\'s window before the next paint (refresh line ${refreshLine})`, async () => {
  const virtualListPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime',
    'problematic-files-virtual-list.js');
  const STRIDE = 68;
  const children = [];
  const document = { activeElement: null };
  const heightOf = (node) => {
    if (node.isRow) return STRIDE;
    if (node.getAttribute('data-problematic-list-footer') !== null) return 88;
    const match = String(node.style.cssText || '').match(/height:(\d+(?:\.\d+)?)px/)
      || String(node.style.height || '').match(/(\d+(?:\.\d+)?)px/);
    return match ? Number(match[1]) : 0;
  };
  const makeNode = (attributes = {}, isRow = false) => {
    const node = {
      isRow, attributes: { ...attributes }, style: { cssText: '' }, dataset: {}, ownerDocument: document,
      parentNode: null,
      setAttribute(name, value) { this.attributes[name] = String(value); },
      getAttribute(name) { return this.attributes[name] ?? null; },
      get nextElementSibling() { return this.parentNode ? children[children.indexOf(this) + 1] || null : null; },
      get isConnected() { return this.parentNode !== null; },
      contains(other) { return other === this; },
      get offsetTop() { return children.slice(0, children.indexOf(this)).reduce((sum, other) => sum + heightOf(other), 0); },
      remove() {
        if (!this.parentNode) return;
        children.splice(children.indexOf(this), 1);
        this.parentNode = null;
      },
    };
    return node;
  };
  document.createElement = (tagName) => {
    if (tagName !== 'template') return makeNode();
    return {
      content: {},
      set innerHTML(html) {
        const key = html.match(/data-problematic-album-key="([^"]+)"/)[1];
        this.content.firstElementChild = makeNode({ 'data-problematic-album-key': key }, true);
      },
    };
  };
  let storedScrollTop = 0;
  const list = {
    clientHeight: 340,
    clientWidth: 320,
    dataset: {},
    ownerDocument: document,
    contains: (node) => children.includes(node),
    querySelector: (selector) => children.find((node) => node.getAttribute(selector.slice(1, -1)) !== null) || null,
    get scrollHeight() { return Math.max(children.reduce((sum, node) => sum + heightOf(node), 0), this.clientHeight); },
    get scrollTop() { return storedScrollTop; },
    set scrollTop(value) { storedScrollTop = Math.min(Math.max(0, Number(value) || 0), this.scrollHeight - this.clientHeight); },
    insertBefore(node, reference) {
      node.remove();
      const index = reference ? children.indexOf(reference) : children.length;
      children.splice(index, 0, node);
      node.parentNode = list;
      return node;
    },
    appendChild(node) { return list.insertBefore(node, null); },
    replaceChildren(...nodes) { [...children].forEach((node) => node.remove()); nodes.forEach((node) => list.appendChild(node)); },
    addEventListener() {},
    removeEventListener() {},
  };
  const virtualContext = {
    window: {
      innerHeight: 800,
      requestAnimationFrame: () => 1,
      cancelAnimationFrame() {},
      addEventListener() {},
      removeEventListener() {},
    },
  };
  vm.createContext(virtualContext);
  vm.runInContext(fs.readFileSync(virtualListPath, 'utf8'), virtualContext, { filename: virtualListPath });
  const api = virtualContext.window.ProblematicFilesVirtualList;
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
  });
  const mountedKeys = () => children.filter((node) => node.isRow).map((node) => node.getAttribute('data-problematic-album-key'));
  const windowAt = (items, offset) => {
    const range = api.calculateRange({ count: items.length, offset, viewport: list.clientHeight, stride: STRIDE });
    return items.slice(range.start, range.end).map((item) => item.key);
  };

  const context = loadHelpers();
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = (callback) => scheduledFrames.push(callback);
  const albums = Array.from({ length: 15 }, (_value, index) => ({
    key: `album-${String(index).padStart(2, '0')}`,
    name: `Album ${index}`,
    detail_loaded: true,
    tracks: [{ path: `C:/Music/Album ${index}/01 Track.flac` }],
  }));
  const removedAlbum = albums[12];
  context.state.utility = {
    activeTab: 'problematic-files', loaded: true, problematicFiles: albums, selectedProblematicKey: removedAlbum.key,
  };
  context.getUtilityModalElements = () => ({ list });
  let footer = '';
  context.renderUtilityModalContent = () => virtualList.render(
    context.state.utility.problematicFiles, context.state.utility.selectedProblematicKey, { footer },
  );
  context.syncProblematicFilesVirtualWindow = () => virtualList.sync();

  context.renderUtilityModalContent();
  list.scrollTop = 680; // the end of 15 rows in a 340 px list
  virtualList.sync();
  assert.deepEqual(mountedKeys(), windowAt(albums, 680));

  context.claimProblematicSaveTaskMutation('remove-at-end', removedAlbum);
  const survivors = albums.filter((album) => album !== removedAlbum);
  context.state.utility.problematicFiles = survivors;
  if (refreshLine.startsWith('shown when')) footer = 'Loading more results…';
  await context.settleProblematicSaveTaskMutation('remove-at-end', { reconcileSelection: true });

  assert.equal(list.scrollTop, 680, 'the owned scroll position is kept');
  assert.notDeepEqual(windowAt(survivors, 612), windowAt(survivors, 680),
    'the clamped and the restored offsets mount different windows, so this case can show the race');
  assert.deepEqual(mountedKeys(), windowAt(survivors, 680),
    'before any frame paints, the mounted rows are the restored offset\'s window');
  while (scheduledFrames.length) {
    scheduledFrames.shift()();
    assert.equal(list.scrollTop, 680);
    assert.deepEqual(mountedKeys(), windowAt(survivors, 680), 'every later restore keeps its window mounted');
  }
  if (refreshLine.startsWith('shown after')) {
    footer = 'Loading more results…';
    context.renderUtilityModalContent();
    assert.equal(list.scrollTop, 680, 'the refresh drawing its line leaves the place');
  }
  footer = '';
  context.renderUtilityModalContent();
  assert.equal(list.scrollTop, 680, 'the place outlasts the refresh line (FTC-UTIL-PROBLEMS-007)');
  assert.deepEqual(mountedKeys(), windowAt(survivors, 680));
});
}
