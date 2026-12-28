// Request-capture contracts (tests/ci/bounded-interactions.json) for the Utility loaders: the real
// loaders run with a recording fetch; every request must hit its owned endpoint, once per action.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');
const { loadPendingProjectionFetch } = require('../helpers/pending-projection-fetch');

const helperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'utility-loaders-and-cover-lookup.js');

function loadUtilityLoaders(capture, state, overrides = {}) {
  const context = vm.createContext({
    Promise, URL, console: { info() {}, error() {}, warn() {} },
    window: { performance: { now: () => 0 }, location: { origin: 'http://localhost' } },
    state,
    fetch: capture.fetch,
    FormData: class FormData { append() {} },
    renderUtilityModalContent() {},
    renderProblematicFilesTab() {},
    scheduleBrowserAnimationFrame(callback) { callback(); return 1; },
    showToast() {},
    // utility-list-builders.js: no search or filter is active.
    problematicServerQuery: () => ({ q: '', reasons: [], key: '' }),
    // No save has settled, so every read's items stand as they came.
    keepSettledProblematicSaves: (items) => items,
    ...overrides,
  });
  loadPendingProjectionFetch(context);
  vm.runInContext(fs.readFileSync(helperPath, 'utf8'), context, { filename: helperPath });
  return context;
}

function utilityState(items = []) {
  return {
    ui: { viewStateRevision: 0, pendingViewRequest: null, deferredUtilityViewRequest: null },
    view: {},
    utility: {
      activeTab: 'problematic-files', problematicFiles: items, loaded: false, loading: false, loadPromise: null,
      detailLoadPromises: {}, selectedProblematicKey: '',
      problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      localPlaylistImport: { selectedFile: null, analyzeBusy: false, error: '', lastAnalysis: null },
    },
  };
}

test('Edit Tags: a new Album typed over a joined album is not written to its bonus files; one given to bonus songs only is', () => {
  const context = loadUtilityLoaders({ fetch: async () => ({}) }, utilityState());
  const track = (folder, number, albumTag) => ({ path: `C:/Music/${folder}/${number}.flac`, title: `${folder} ${number}`,
    album: albumTag, track_number: number });
  const own = [track('own', 1, 'Quiet Engines'), track('own', 2, 'Quiet Engines')];
  const bonus = [track('bonus', 1, 'Bonus EP'), track('bonus', 2, 'Bonus EP')];
  const album = { name: 'Quiet Engines', track_rows: bonus.map((item) => ({ path: item.path, joined_bonus: true })) };
  const typed = (tracks, fields) => Object.fromEntries(tracks.map((item) => (
    [item.path, { ...context.getTrackTagInitialValues(item, album), ...fields }])));
  const plain = (value) => JSON.parse(JSON.stringify(value));

  // Every listed song selected and the album renamed: only the album's own files take the title.
  let updates = context.buildChangedTagEditorUpdates(album, [...own, ...bonus], typed([...own, ...bonus], { album: 'Quiet Engines II' }));
  assert.deepEqual(plain(updates), { [own[0].path]: { album: 'Quiet Engines II' }, [own[1].path]: { album: 'Quiet Engines II' } });

  // Another field typed with it still reaches the bonus files.
  updates = context.buildChangedTagEditorUpdates(album, [...own, ...bonus],
    typed([...own, ...bonus], { album: 'Quiet Engines II', year: '2019' }));
  assert.deepEqual(plain(updates[bonus[0].path]), { year: '2019' });
  assert.deepEqual(plain(updates[own[0].path]), { album: 'Quiet Engines II', year: '2019' });

  // The bonus songs alone given an Album: the user's own move, written.
  updates = context.buildChangedTagEditorUpdates(album, [...own, ...bonus],
    { ...typed(own, {}), ...typed(bonus, { album: 'Quiet Engines' }) });
  assert.deepEqual(plain(updates), { [bonus[0].path]: { album: 'Quiet Engines' }, [bonus[1].path]: { album: 'Quiet Engines' } });

  // An Edition typed over the album: a disc with a name of its own keeps its own, one without takes it.
  const named = { ...album, track_rows: album.track_rows.map((row) => ({ ...row, named_disc: true })) };
  const everySong = [...own, ...bonus];
  updates = context.buildChangedTagEditorUpdates(named, everySong, typed(everySong, { edition: 'Deluxe Edition', year: '2019' }));
  assert.deepEqual(plain(updates[bonus[0].path]), { year: '2019' });
  assert.deepEqual(plain(updates[own[0].path]), { edition: 'Deluxe Edition', year: '2019' });
  updates = context.buildChangedTagEditorUpdates(album, everySong, typed(everySong, { edition: 'Deluxe Edition' }));
  assert.deepEqual(plain(updates[bonus[0].path]), { edition: 'Deluxe Edition' });
  updates = context.buildChangedTagEditorUpdates(named, everySong, { ...typed(own, {}), ...typed(bonus, { edition: 'Live' }) });
  assert.deepEqual(Object.keys(updates), bonus.map((item) => item.path));

  // An album without joined songs is saved as before.
  updates = context.buildChangedTagEditorUpdates({ name: 'Quiet Engines' }, own, typed(own, { album: 'Renamed' }));
  assert.deepEqual(Object.keys(updates), own.map((item) => item.path));
});

test('the offline copy drops a fetched cover only when one was downloaded', async () => {
  for (const downloaded of [1, 0]) {
    const dropped = [];
    const capture = createRequestCapture(() => jsonResponse({
      ok: true, downloaded_count: downloaded, updated_albums: [{ cover_ref: 'cover-jpg' }],
    }));
    const context = loadUtilityLoaders(capture, utilityState(), {
      console: { log() {}, error() {} },
      markAlbumCoverRefsFresh() {}, applyUpdatedAlbumsToCurrentView() {}, updateTrackModalIfStillShowingAlbum() {},
    });
    context.window.AlbumHavenAppCopy = { forgetCovers: references => dropped.push([...references]) };
    await context.fetchCoverForAlbum({ name: 'Album' }, { refreshProblematicFiles: false });
    assert.deepEqual(dropped, downloaded ? [['cover-jpg']] : []);
  }
});

test('request capture: Problematic Files loads one bounded page and one complete summary', async () => {
  // The list is paged (BUGFIX-14): an open reads one page and never the complete list. The test keeps its
  // registered identity.
  const id = 'js:runtime/utility-loaders-and-cover-lookup.js#fetchSummary';
  await measureInteractionContract(id, {
    setup(problematicAlbums) {
      const items = Array.from({ length: problematicAlbums }, (_, index) => ({ key: `album-${index}`, name: `Album ${index}`, detail_loaded: false }));
      const capture = createRequestCapture(url => jsonResponse({
        complete: false, has_more: problematicAlbums > 50, next_cursor: problematicAlbums > 50 ? 'next' : '',
        items: items.slice(0, 50),
      }));
      return { capture, context: loadUtilityLoaders(capture, utilityState(), {
        // Only an open Settings modal reconciles with the complete list (e01d0d613).
        getUtilityModalElements: () => ({ overlay: { hidden: false } }),
        scheduleBrowserTimeout: () => 0,
        clearBrowserTimeout() {},
      }), problematicAlbums };
    },
    async act({ capture, context, problematicAlbums }, pass) {
      const before = capture.requests.length;
      await Promise.all([context.loadProblematicFiles(true), context.loadProblematicFiles(true)]);
      await context.loadProblematicFiles();
      assert.equal(context.state.utility.problematicFiles.length, Math.min(50, problematicAlbums));
      const requests = capture.urls().slice(before);
      assert.deepEqual(requests, ['/utilities/problematic-files?limit=50']);
      return { requests };
    },
  });
});

test('Problematic Files summary and detail repeat a pending answer from a cold server until it loads', async () => {
  const pendingFirst = new Set();
  const capture = createRequestCapture((url) => {
    if (!pendingFirst.has(url)) {
      pendingFirst.add(url);
      return jsonResponse({ ok: false, code: 'gallery_projection_pending' }, { status: 503 });
    }
    if (url.startsWith('/utilities/problematic-files/detail')) return jsonResponse({
      key: 'album-0', detail_loaded: true, tracks: [], repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [],
    });
    return jsonResponse({ complete: true, items: [{ key: 'album-0', name: 'Album 0', detail_loaded: false }] });
  });
  const timers = [];
  const context = loadUtilityLoaders(capture, utilityState(), {
    setTimeout: (callback) => { timers.push(callback); return timers.length; },
    clearTimeout() {},
    scheduleBrowserTimeout: () => 0,
  });
  const settle = async () => { for (let turn = 0; turn < 10; turn += 1) await new Promise(setImmediate); };
  const runTimers = async () => { await settle(); while (timers.length) { timers.shift()(); await settle(); } };

  const summary = context.loadProblematicFiles(true);
  await runTimers();
  await summary;
  assert.equal(context.state.utility.problematicFiles.length, 1);
  context.state.utility.selectedProblematicKey = 'album-0';
  const detail = context.loadProblematicAlbumDetail('album-0', true);
  await runTimers();
  await detail;
  assert.equal(context.state.utility.problematicFiles[0].detail_loaded, true);
  const detailUrl = '/utilities/problematic-files/detail?album_key=album-0';
  assert.deepEqual(capture.urls(), [
    '/utilities/problematic-files?limit=50', '/utilities/problematic-files?limit=50', detailUrl, detailUrl,
  ], 'each pending answer repeats the same request once');
});

test('request capture: local playlist analysis posts once to the advertised analysis route', async () => {
  const id = 'js:runtime/utility-loaders-and-cover-lookup.js#runLocalPlaylistImportAnalysis';
  const integration = { key: 'local_playlist_import', analyze_route: '/utilities/imports/local-playlists/analyze' };
  await measureInteractionContract(id, {
    setup(clicks) {
      const session = { clicks, capture: createRequestCapture(() => jsonResponse({ ok: true, analysis: { status: { key: 'preview_contract_ready' } } })) };
      const state = utilityState();
      state.utility.localPlaylistImport.selectedFile = { name: 'mix.m3u8' };
      session.context = loadUtilityLoaders(session.capture, state, { getSelectedUtilityIntegration: () => session.integration });
      return session;
    },
    async act(session) {
      const { capture, clicks, context } = session;
      const before = capture.requests.length;
      const clickMany = () => Promise.all(Array.from({ length: clicks }, () => context.runLocalPlaylistImportAnalysis()));
      session.integration = integration;
      await clickMany();
      session.integration = null;
      await clickMany();
      const requests = capture.requests.slice(before).map(({ url, options }) => ({ url, method: options.method }));
      assert.deepEqual(requests, [
        { url: '/utilities/imports/local-playlists/analyze', method: 'POST' }, { url: '/utilities/imports/local-playlists/analyze', method: 'POST' },
      ]);
      return { requests };
    },
  });
});

test('request capture: closing Settings resumes a deferred view on its own endpoint, once', async () => {
  const id = 'js:runtime/utility-loaders-and-cover-lookup.js#resumeDeferredUtilityViewRequest';
  await measureInteractionContract(id, {
    setup(problematicAlbums) {
      // fetchAndRender passes /home-data and /view-data URLs to fetch unchanged; its own contract covers it.
      const capture = createRequestCapture(() => Promise.resolve(true));
      const state = utilityState(Array.from({ length: problematicAlbums }, (_, index) => ({ key: `album-${index}` })));
      return { capture, state, context: loadUtilityLoaders(capture, state, { fetchAndRender: url => capture.fetch(url) }) };
    },
    async act({ capture, state, context }) {
      const before = capture.requests.length;
      state.ui.viewStateRevision = 0;
      const defer = (url, view = {}) => {
        state.view = view;
        state.ui.deferredUtilityViewRequest = { url, push: false, options: { startupRefresh: true }, originatingViewStateRevision: 0 };
      };
      const resumeTwice = async () => {
        assert.equal(context.resumeDeferredUtilityViewRequest(), true);
        await Promise.resolve();
        assert.equal(context.resumeDeferredUtilityViewRequest(), false, 'a resumed request is not resumed again');
      };
      defer('/home-data');
      await resumeTwice();
      defer('/view-data?surface=albums&q=neal', {
        query: 'neal', selected_artist: 'Neal Morse', search_context: { selected_artist_source: 'auto_top_match' },
      });
      await resumeTwice();
      defer('/view-data?surface=albums&artist=Stale');
      state.ui.viewStateRevision = 1;
      assert.equal(context.resumeDeferredUtilityViewRequest(), false, 'a superseded view is dropped');
      const requests = capture.urls().slice(before);
      assert.deepEqual(requests, ['/home-data', '/view-data?surface=albums&q=neal&artist=Neal+Morse'], 'Home resumes on /home-data, never /view-data');
      return { requests };
    },
  });
});

// Review fix (release 0.12.0): Problematic Files indexing keeps one poll, asked only while its tab is open.
test('Problematic Files indexing keeps one poll and stops asking once another Settings tab is open', async () => {
  const capture = createRequestCapture(() => jsonResponse({ indexing: { done: 1, total: 4 } }));
  const timers = new Map();
  let nextTimer = 0;
  const context = loadUtilityLoaders(capture, utilityState(), {
    getUtilityModalElements: () => ({ overlay: { hidden: false } }),
    scheduleBrowserTimeout: (callback) => { nextTimer += 1; timers.set(nextTimer, callback); return nextTimer; },
    clearBrowserTimeout: (id) => { timers.delete(id); },
  });
  await context.loadProblematicFiles(true);
  await context.loadProblematicFiles(true);
  await context.loadProblematicFiles(true);
  assert.equal(timers.size, 1, 'one indexing poll however many loads saw the index filling');

  context.state.utility.activeTab = 'loops';
  const before = capture.urls().length;
  [...timers.values()].forEach((poll) => poll());
  await new Promise(setImmediate);
  assert.equal(capture.urls().length, before, 'no poll while another Settings tab is open');
});
