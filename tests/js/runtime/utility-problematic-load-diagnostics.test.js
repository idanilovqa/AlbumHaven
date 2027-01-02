const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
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
  'utility-loaders-and-cover-lookup.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
const listBuilderPath = path.join(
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
const listBuilderSource = fs.readFileSync(listBuilderPath, 'utf8');
const rendererSource = fs.readFileSync(path.join(
  __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'utility-renderers-and-actions.js',
), 'utf8');
const problematicTrackNavigationSource = listBuilderSource.slice(
  listBuilderSource.indexOf('function compareProblematicItems('),
  listBuilderSource.indexOf('function getIgnorableProblemRows('),
);

test('closing Settings clears session-only loop Space ownership', () => {
  const closeStart = helperSource.indexOf('function closeUtilityModal(');
  assert.notEqual(closeStart, -1, 'utility runtime must expose closeUtilityModal');
  const closeSource = helperSource.slice(closeStart, closeStart + 1800);
  assert.match(
    closeSource,
    /clearUtilityLoopSpaceOwner\s*\(/,
    'closing Settings must clear the active loop Space owner',
  );
});

test('an empty filtered window advances the bounded owner before declaring no matches', () => {
  const pagination = rendererSource.indexOf('void loadNextProblematicFilesPage();');
  const emptyState = rendererSource.indexOf('Nothing found.');
  assert.ok(pagination >= 0 && pagination < emptyState);
  assert.match(rendererSource, /!items\.length && moreToLoad\)[\s\S]{0,80}loadNextProblematicServerSearchPage/);
});

test('virtual paging under a search advances its own pages and the Artist owner, never the whole list', () => {
  const nearEndStart = rendererSource.indexOf('onNearEnd: (');
  const nearEndSource = rendererSource.slice(nearEndStart, nearEndStart + 1300);
  assert.match(nearEndSource, /if \(searching\) void loadNextProblematicServerSearchPage\(\);/);
  assert.match(nearEndSource, /problematicPageLoadFailed === true && !scrolled\) return;\s*if \(!searching\) void loadNextProblematicFilesPage\(\);\s*void loadNextProblematicArtistPage\(\);/);
  assert.doesNotMatch(
    rendererSource,
    /!items\.length && activeSearchQuery\.length < 2\s*&& \(state\.utility\.problematicHasMore \|\| state\.utility\.problematicArtistHasMore\)/,
    'settled searches must keep filling matching rows from the Artist owner',
  );
});

test('selected Problematic Files actions resolve a search-only row', () => {
  const context = {
    state: {
      utility: {
        problematicFiles: [{ key: 'base', name: 'Base' }],
        problematicArtistItems: [],
        problematicServerSearchItems: [{ key: 'search-only', name: 'Search only' }],
        selectedProblematicKey: 'search-only',
      },
    },
  };
  vm.createContext(context);
  const helpersStart = listBuilderSource.indexOf('function compareProblematicItems(');
  const helpersEnd = listBuilderSource.indexOf('function getAlbumProblemFilterReasons(');
  vm.runInContext(listBuilderSource.slice(helpersStart, helpersEnd), context, { filename: listBuilderPath });
  const selectedStart = listBuilderSource.indexOf('function getSelectedProblematicAlbum()');
  const selectedEnd = listBuilderSource.indexOf('function getAlbumTrackPaths(', selectedStart);
  vm.runInContext(listBuilderSource.slice(selectedStart, selectedEnd), context, { filename: listBuilderPath });

  assert.equal(context.getSelectedProblematicAlbum()?.key, 'search-only');
});

test('album and Artist feeds merge by the canonical Problematic Files sort key', () => {
  const context = {
    state: {
      utility: {
        problematicFiles: [
          { key: 'album-z', name: 'Zed', album_artist: 'Alpha', year: 2000 },
          { key: 'album-a', name: 'Same', album_artist: 'Beta', year: 2000 },
        ],
        problematicArtistItems: [
          { key: 'artist-a', name: 'Alpha', album_artist: '', year: '' },
          { key: 'artist-z', name: 'Same', album_artist: 'Alpha', year: 2000 },
        ],
        problematicServerSearchItems: [],
      },
    },
  };
  vm.createContext(context);
  const helpersStart = listBuilderSource.indexOf('function compareProblematicItems(');
  const helpersEnd = listBuilderSource.indexOf('function getAlbumProblemFilterReasons(');
  vm.runInContext(listBuilderSource.slice(helpersStart, helpersEnd), context, { filename: listBuilderPath });

  assert.deepEqual(
    Array.from(context.getProblematicBaseItems(), (item) => item.key),
    ['artist-a', 'artist-z', 'album-a', 'album-z'],
  );
});

test('settled search merges every loaded owner once in canonical Problematic Files order', () => {
  const context = {
    state: {
      utility: {
        searchQuery: 'needle',
        problematicServerSearchSettledQuery: JSON.stringify(['needle', []]),
        problematicFiles: [
          { key: 'missing', entity_kind: 'missing', name: 'Delta Needle' },
          { key: 'loose', entity_kind: 'loose', name: 'Bravo Needle' },
          { key: 'duplicate', entity_kind: 'album', name: 'Charlie Needle' },
        ],
        problematicArtistItems: [
          { key: 'artist', entity_kind: 'artist', name: 'Alpha Needle' },
        ],
        problematicServerSearchItems: [
          { key: 'server-album', entity_kind: 'album', name: 'Echo Needle' },
          { key: 'duplicate', entity_kind: 'album', name: 'Ignored duplicate Needle' },
        ],
      },
    },
  };
  vm.createContext(context);
  const helpersStart = listBuilderSource.indexOf('function compareProblematicItems(');
  const helpersEnd = listBuilderSource.indexOf('function getProblematicAlbumIssueLabel(');
  vm.runInContext(listBuilderSource.slice(helpersStart, helpersEnd), context, { filename: listBuilderPath });

  assert.deepEqual(
    Array.from(context.getFilteredProblematicAlbums(), (item) => item.key),
    ['artist', 'loose', 'duplicate', 'missing', 'server-album'],
  );
});

test('loading saved loops collapses every returned group before selecting the first group', async () => {
  const events = [];
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'loops',
        loops: [],
        loopsLoaded: false,
        loopsLoadPromise: null,
      },
    },
    async fetch() {
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            allowed_actions: {},
            loops: [
              { id: 'loop-1', artist: 'Artist', title: 'Song' },
              { id: 'loop-2', artist: 'Artist', title: 'Other Song' },
            ],
          };
        },
      };
    },
    groupUtilityLoops(loops) {
      events.push(['group', loops.map((loop) => loop.id)]);
      return [
        { key: 'artist::song', loops: [loops[0]] },
        { key: 'artist::other-song', loops: [loops[1]] },
      ];
    },
    collapseAllUtilityLoopGroups() {
      events.push(['collapse', context.state.utility.loops.map((loop) => loop.id)]);
      context.state.utility.collapsedLoopGroups = {
        'artist::song': true,
        'artist::other-song': true,
      };
    },
  });

  await context.loadUtilityLoops(true);

  assert.deepEqual(events, [
    ['group', ['loop-1', 'loop-2']],
    ['collapse', ['loop-1', 'loop-2']],
  ]);
  assert.equal(context.state.utility.selectedLoopGroupKey, 'artist::song');
  assert.equal(context.state.utility.selectedLoopId, 'loop-1');
  assert.equal(context.state.utility.selectedLoopDetailMode, 'group');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.utility.collapsedLoopGroups)), {
    'artist::song': true,
    'artist::other-song': true,
  });
});

test('opening Settings on Loops re-collapses groups before rendering the modal', async () => {
  const events = [];
  const overlay = { hidden: true };
  const { context } = loadHelper({
    state: {
      busy: false,
      ui: {},
      utility: {
        activeTab: 'loops',
        loopsLoaded: true,
        collapsedLoopGroups: { expanded: false },
      },
    },
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return { hidden: true, classList: { remove() {} } }; },
      querySelectorAll() { return []; },
    },
    getUtilityModalElements() { return { overlay }; },
    collapseAllUtilityLoopGroups() { events.push('collapse'); },
    renderUtilityModalContent() { events.push('render'); },
    async fetch(url) {
      events.push(`load:${url}`);
      return { async json() { return { loops: [] }; } };
    },
  });

  context.openUtilityModal({ forceLoad: true });
  await context.state.utility.loopsLoadPromise;

  assert.equal(overlay.hidden, false);
  const collapseIndex = events.indexOf('collapse');
  const renderIndex = events.indexOf('render');
  const loadIndex = events.indexOf('load:/utilities/loops');
  assert.ok(collapseIndex >= 0);
  assert.ok(renderIndex > collapseIndex);
  assert.ok(loadIndex > collapseIndex);
});

test('programmatic Log History navigation clears loop Space ownership before return', () => {
  let transitionCalls = 0;
  const { context } = loadHelper({
    state: {
      utility: {
        activeTab: 'loops',
        loopSpaceOwnerId: 'loop-1',
      },
    },
  });
  context.setUtilityActiveTab = (nextTab) => {
    transitionCalls += 1;
    if (context.state.utility.activeTab === 'loops' && nextTab !== 'loops') {
      context.state.utility.loopSpaceOwnerId = '';
    }
    context.state.utility.activeTab = nextTab;
    return nextTab;
  };
  context.openUtilityModal = () => {};

  context.openUtilityLogHistoryTab();
  assert.equal(transitionCalls, 1);
  assert.equal(context.state.utility.activeTab, 'log-history');
  assert.equal(context.state.utility.loopSpaceOwnerId, '');

  context.setUtilityActiveTab('loops');
  assert.equal(context.state.utility.loopSpaceOwnerId, '');
});

function createClock() {
  let current = 0;
  return {
    now() {
      current += 5;
      return current;
    },
  };
}

function createDeferred() {
  let resolve;
  let reject;
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function loadHelper(overrides = {}) {
  const clock = createClock();
  const calls = {
    renders: 0,
    consoleInfos: [],
    consoleErrors: [],
    toasts: [],
  };
  const context = {
    Promise,
    URLSearchParams,
    window: {
      performance: {
        now: () => clock.now(),
      },
    },
    console: {
      info(...args) {
        calls.consoleInfos.push(args);
      },
      error(...args) {
        calls.consoleErrors.push(args);
      },
      warn() {},
    },
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [],
        loaded: false,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: '',
        problematicDiagnostics: {
          summaryLoad: null,
          detailLoads: {},
          lastDetailLoad: null,
        },
      },
    },
    renderUtilityModalContent() {
      calls.renders += 1;
    },
    scheduleBrowserAnimationFrame(callback) {
      if (typeof callback === 'function') callback();
      return 1;
    },
    // Debounced work (the server-side search) stays pending unless a test runs it.
    scheduleBrowserTimeout() { return 0; },
    clearBrowserTimeout() { return true; },
    showToast(message, variant, duration) {
      calls.toasts.push([message, variant, duration]);
    },
  };
  Object.assign(context, overrides);
  // The loaders draw their own tab (renderProblematicFilesTab); here every draw is the counted stub.
  context.renderProblematicFilesTab ??= (...args) => context.renderUtilityModalContent(...args);
  vm.createContext(context);
  loadPendingProjectionFetch(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  // The search and filter the loaders send (utility-list-builders.js).
  if (typeof context.problematicServerQuery !== 'function') {
    vm.runInContext(listBuilderSource.slice(
      listBuilderSource.indexOf('function problematicServerQuery('),
      listBuilderSource.indexOf('function getFilteredProblematicAlbums('),
    ), context, { filename: listBuilderPath });
  }
  // The settled saves a reload keeps over its pending items, and the list replacement they use.
  if (typeof context.keepSettledProblematicSaves !== 'function') {
    for (const [from, to] of [
      ['function getAlbumTrackPaths(', 'function albumsHaveExactTrackMembership('],
      ['function albumsShareTrackPath(', 'function findAlbumByTrackPaths('],
      ['function replaceProblematicEntries(', 'function applyRepairResultToProblematicFiles('],
    ]) {
      vm.runInContext(listBuilderSource.slice(listBuilderSource.indexOf(from), listBuilderSource.indexOf(to)),
        context, { filename: listBuilderPath });
    }
  }
  return { context, calls };
}

test('reopening Problematic Files preserves the current query', () => {
  // Main 754510f36; FTC-UTIL-PROBLEMS-001 reopens Settings and finds its search kept.
  const overlay = { hidden: true };
  const { context } = loadHelper({
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return { hidden: true, classList: { remove() {} } }; },
      querySelectorAll() { return []; },
    },
    getUtilityModalElements() { return { overlay }; },
  });
  context.state.utility.searchQuery = 'art';

  context.openUtilityModal({ forceLoad: false });
  assert.equal(context.state.utility.searchQuery, 'art');

  overlay.hidden = true;
  context.openUtilityModal({ forceLoad: false, resetSearch: true });
  assert.equal(context.state.utility.searchQuery, '', 'a route that asks for a fresh list still gets one');
});

test('Problematic Files reads pages only: neither a background load nor an opened tab downloads the complete list', async () => {
  // BUGFIX-14 / PF-FIRST-PAGE-LATEST (owner): the list is paged; opening the tab never adds the complete list.
  const overlay = { hidden: true };
  const requested = [];
  const json = (body) => ({ ok: true, status: 200, async json() { return body; } });
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay }; },
    async fetch(url) {
      requested.push(String(url));
      return json({ complete: false, has_more: true, next_cursor: 'next', items: [{ key: 'a', name: 'A', detail_loaded: false }] });
    },
  });

  await context.loadProblematicFiles(true, { render: false });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50']);

  overlay.hidden = false;
  await context.loadActiveUtilityTab(false);
  await context.loadActiveUtilityTab(false);
  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50'], 'the opened tab reuses its first page');
  assert.equal(context.state.utility.problematicFilesComplete, false, 'more pages remain to load as the list scrolls');
});

test('opening Problematic Files with its search emptied sends only paged requests, follow-on work included', async () => {
  // Owner 2026-12-05 ("PF used to load instantaneous"): an unbounded /utilities/problematic-files costs 12 s and
  // 2.2 MB on a production copy. With the search emptied, the first page, its
  // Artist page and any server search that follow must each name a page limit.
  const timers = [];
  const requested = [];
  const json = (body) => ({ ok: true, status: 200, async json() { return body; } });
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: false } }; },
    scheduleBrowserTimeout(callback) { timers.push(callback); return timers.length; },
    async fetch(url) {
      requested.push(String(url));
      return json({ complete: false, has_more: true, next_cursor: 'next', items: [{ key: 'a', name: 'A', detail_loaded: false }] });
    },
  });
  context.state.utility.searchQuery = '';

  await context.loadActiveUtilityTab(true);
  while (timers.length) {
    timers.shift()();
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.ok(requested.includes('/utilities/problematic-files?limit=50'), 'the first page');
  assert.ok(requested.some((url) => url.includes('artists=true')), 'the follow-on Artist page ran');
  const lists = requested.filter((url) => url.startsWith('/utilities/problematic-files') && !url.includes('/detail'));
  assert.deepEqual(lists.filter((url) => !/[?&]limit=\d+/.test(url)), [], 'no unbounded list request');
});

test('a refresh re-reads the shown rows in one page and one commit, never a shorter page first', async () => {
  const overlay = { hidden: false };
  const requested = [];
  const shownDuringRequest = [];
  const album = (index) => ({
    key: `album-${String(index).padStart(3, '0')}`, name: `Album ${index}`, detail_loaded: false, problem_reasons: ['Missing year'],
  });
  const listed = Array.from({ length: 120 }, (_value, index) => album(index));
  const artistItem = { key: 'artist::x', name: 'X', detail_loaded: false, problem_reasons: ['Artist alias'] };
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay }; },
    async fetch(url) {
      requested.push(String(url));
      shownDuringRequest.push({
        files: context.state.utility.problematicFiles.length,
        artists: context.state.utility.problematicArtistItems.length,
        complete: context.state.utility.problematicFilesComplete,
      });
      const items = listed.slice(1);
      return {
        ok: true,
        status: 200,
        async json() {
          return { complete: false, has_more: true, next_cursor: 'next', items: [...items, artistItem] };
        },
      };
    },
  });
  Object.assign(context.state.utility, {
    activeTab: 'problematic-files',
    loaded: true,
    problematicFilesComplete: true,
    problematicFiles: listed,
    problematicArtistItems: [artistItem],
    selectedProblemFilters: ['Missing year'],
  });

  await context.loadProblematicFiles(true, { render: false });

  assert.deepEqual(requested, ['/utilities/problematic-files?limit=120'], 'the 120 shown rows in one page');
  assert.deepEqual(shownDuringRequest, [{ files: 120, artists: 1, complete: true }], 'the shown list stays whole until the commit');
  assert.equal(context.state.utility.problematicFiles.length, 120);
  assert.equal(context.state.utility.problematicArtistItems.length, 0, 'the page carries its Artist rows');
  assert.equal(context.state.utility.problematicFilesComplete, false, 'later pages still follow');
});

test('a paged refresh drops a selected album its page range no longer holds, and keeps one beyond the page', async () => {
  const item = (key, name) => ({ key, name, detail_loaded: false });
  for (const [selected, kept] of [['b', false], ['z', true]]) {
    const { context } = loadHelper({
      getUtilityModalElements() { return { overlay: { hidden: false } }; },
      async fetch() {
        return { ok: true, status: 200, async json() {
          return { complete: false, has_more: true, next_cursor: 'next', items: [item('a', 'A'), item('c', 'C'), item('d', 'D')] };
        } };
      },
    });
    Object.assign(context.state.utility, {
      loaded: true,
      problematicFiles: [item('a', 'A'), { ...item(selected, selected.toUpperCase()), detail_loaded: true }, item('c', 'C')],
      selectedProblematicKey: selected,
    });

    await context.loadProblematicFiles(true, { render: false });

    assert.equal(
      context.state.utility.problematicFiles.some((album) => album.key === selected),
      kept,
      kept ? 'an album after the page may still be listed further on' : 'an album within the page range that it lacks is gone',
    );
  }
});

test('opening the account menu prefetches Problematic Files and Settings reuses it', async () => {
  const overlay = { hidden: true };
  const requested = [];
  const json = (body) => ({ ok: true, status: 200, async json() { return body; } });
  const { context, calls } = loadHelper({
    getUtilityModalElements() { return { overlay }; },
    async fetch(url) {
      requested.push(String(url));
      return json({ complete: false, has_more: false, items: [{ key: 'a', name: 'A', detail_loaded: false }] });
    },
  });

  context.prefetchProblematicFilesForSettingsIntent();
  await context.state.utility.completeLoadPromise;
  await new Promise((resolve) => setImmediate(resolve));
  // A closed Settings modal prefetches the first page.
  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50']);
  assert.equal(calls.renders, 0, 'a closed Settings modal is not painted');

  overlay.hidden = false;
  await context.loadActiveUtilityTab(true);
  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50'], 'Settings reuses the prefetched page');
  assert.ok(calls.renders >= 1);
});

test('a Settings-intent prefetch pages on only as the opened list reaches its end', async () => {
  const overlay = { hidden: true };
  const requested = [];
  const json = (body) => ({ ok: true, status: 200, async json() { return body; } });
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay }; },
    // Run deferred work, as the browser would, so a scheduled Artist page is not hidden.
    scheduleBrowserTimeout(callback) { setImmediate(callback); return 1; },
    // Every open paint reaches the end of a short list, as the virtual list's onNearEnd does.
    renderUtilityModalContent() {
      if (overlay.hidden) return;
      void context.loadNextProblematicFilesPage();
      void context.loadNextProblematicArtistPage();
    },
    async fetch(url) {
      requested.push(String(url));
      const artists = String(url).includes('artists=true');
      const first = !String(url).includes('cursor=');
      return json({ complete: false, has_more: first && !artists, next_cursor: first && !artists ? 'next' : '', items: artists ? [] : [{ key: first ? 'a' : 'b', name: first ? 'A' : 'B', detail_loaded: false }] });
    },
  });

  context.prefetchProblematicFilesForSettingsIntent();
  await context.state.utility.loadPromise;
  await new Promise((resolve) => setImmediate(resolve));
  // The modal opens after the bounded page arrived; its paints reach the list end.
  overlay.hidden = false;
  context.renderUtilityModalContent();
  await context.loadActiveUtilityTab(true);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(
    [...new Set(requested)].sort(),
    [
      '/utilities/problematic-files?artists=true&limit=50&cursor=',
      '/utilities/problematic-files?limit=50',
      '/utilities/problematic-files?limit=50&cursor=next',
    ],
    'the first page, then the next album and Artist pages as the list end shows; never the complete list',
  );
  assert.equal(context.state.utility.problematicFilesComplete, true);
});

function loadSearchHelper(searchBody) {
  const overlay = { hidden: false };
  const timers = [];
  const requested = [];
  const loaded = loadHelper({
    getUtilityModalElements() { return { overlay }; },
    scheduleBrowserTimeout(callback) { timers.push(callback); return timers.length; },
    clearBrowserTimeout(id) { timers[id - 1] = null; },
    async fetch(url) {
      requested.push(String(url));
      return { ok: true, status: 200, async json() { return searchBody; } };
    },
  });
  Object.assign(loaded.context.state.utility, {
    loaded: true,
    problematicFilesComplete: false,
    problematicSummaryRequestToken: 3,
    problematicFiles: [{ key: 'first-page', name: 'First Page Album' }],
  });
  const runTimers = async () => {
    const pending = timers.splice(0).filter(Boolean);
    pending.forEach((callback) => callback());
    await new Promise((resolve) => setImmediate(resolve));
  };
  return { ...loaded, requested, runTimers };
}

test('a search before the complete list arrives adds the server matches beyond the first page', async () => {
  const { context, calls, requested, runTimers } = loadSearchHelper({
    complete: false,
    items: [{ key: 'first-page', name: 'First Page Album' }, { key: 'album-097', name: 'Needle Album' }],
  });

  context.state.utility.searchQuery = 'needle';
  context.scheduleProblematicServerSearch();
  context.state.utility.searchQuery = '  Needle album ';
  context.scheduleProblematicServerSearch();
  await runTimers();

  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50&q=Needle+album'], 'only the settled query is sent');
  assert.deepEqual([...context.state.utility.problematicFiles].map((item) => item.key), ['first-page']);
  assert.deepEqual([...context.state.utility.problematicServerSearchItems].map((item) => item.key), ['first-page', 'album-097']);
  assert.equal(calls.renders, 1);
});

function loadFilterHelper(items) {
  const helper = loadSearchHelper({ has_more: false, items });
  vm.runInContext(listBuilderSource.slice(
    listBuilderSource.indexOf('function normalizeProblemFilterReason('),
    listBuilderSource.indexOf('function getProblematicAlbumIssueLabel('),
  ), helper.context, { filename: listBuilderPath });
  const filterBy = async (reasons) => {
    helper.context.state.utility.selectedProblemFilters = reasons;
    helper.context.scheduleProblematicServerSearch();
    await helper.runTimers();
  };
  const shown = () => Array.from(helper.context.getFilteredProblematicAlbums(), (item) => (
    [item.key, Array.from(item.problem_reasons).join(), item.detail_loaded === true]));
  return { ...helper, filterBy, shown };
}

test('a filter answer replaces the rows loaded before it, so an album whose problem changed is listed', async () => {
  const gone = { key: 'gone', name: 'Gone Album', problem_reasons: ['Files missing'], detail_loaded: false };
  const { context, filterBy, shown } = loadFilterHelper([gone]);
  const { utility } = context.state;
  utility.problematicFiles = [
    { ...gone, problem_reasons: ['Missing cover art'], detail_loaded: true },
    { key: 'other', name: 'Other Album', problem_reasons: ['Missing cover art'] },
  ];
  await filterBy(['Files missing']);
  assert.deepEqual(shown(), [['gone', 'Files missing', false]]);
  await filterBy([]);
  assert.deepEqual(shown(), [['gone', 'Files missing', false], ['other', 'Missing cover art', false]],
    'the cleared filter shows the newer row too');

  // Read again since: the list's row is the newer one until the search answers again.
  await filterBy(['Files missing']);
  utility.problematicFiles = [{ ...gone, problem_reasons: ['Missing cover art'] }];
  assert.deepEqual(shown(), []);
});

test('a filter answer renews what else the list shows of an album, and an open detail whose problems changed', async () => {
  const answer = (key) => ({ key, name: 'New Title', album_artist: 'New Artist', problem_reasons: ['Files missing'], detail_loaded: false });
  const { context, filterBy } = loadFilterHelper([answer('listed'), answer('open')]);
  const { utility } = context.state;
  utility.problematicFiles = [
    { ...answer('listed'), name: 'Old Title', album_artist: 'Old Artist' },
    { ...answer('open'), name: 'Old Title', problem_reasons: ['Missing cover art'], detail_loaded: true },
  ];
  await filterBy(['Files missing']);
  assert.deepEqual(Array.from(utility.problematicFiles, (item) => [item.name, item.album_artist, item.detail_loaded]),
    [['New Title', 'New Artist', false], ['New Title', 'New Artist', false]]);
});

test('a filter answer keeps an open detail with the same problems and the album a running save makes', async () => {
  const row = (key, reason) => ({ key, name: key, problem_reasons: [reason], detail_loaded: false });
  const { context, filterBy, shown } = loadFilterHelper([row('open', 'Files missing'), row('saving', 'Files missing')]);
  const { utility } = context.state;
  utility.problematicFiles = [
    { ...row('open', 'Files missing'), detail_loaded: true }, row('saving', 'Year mismatch'),
  ];
  utility.pendingProblematicSaveTasks = { 7: { optimisticAlbums: [{ key: 'saving' }] } };
  await filterBy(['Files missing']);
  assert.deepEqual(shown(), [['open', 'Files missing', true]]);
});

test('a filter answer asked before the list was refreshed never replaces the refreshed rows', async () => {
  const row = (reason) => ({ key: 'album', name: 'Album', problem_reasons: [reason], detail_loaded: false });
  for (const olderAnswerFirst of [false, true]) {
    const { context, runTimers } = loadFilterHelper([]);
    const { utility } = context.state;
    utility.problematicFiles = [row('Missing cover art')];
    const asked = [];
    const answers = [];
    context.fetch = (url) => {
      asked.push(String(url));
      answers.push(createDeferred());
      return answers.at(-1).promise;
    };
    const reply = async (index, item) => {
      answers[index].resolve({ ok: true, status: 200, async json() {
        return { ok: true, complete: true, has_more: false, items: [item], operational_items: [] };
      } });
      await new Promise((resolve) => setImmediate(resolve));
    };
    utility.selectedProblemFilters = ['Missing cover art'];
    context.scheduleProblematicServerSearch();
    await runTimers();
    const refresh = context.loadProblematicFiles(true, { render: false });
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(asked, ['/utilities/problematic-files?limit=50&reason=Missing+cover+art', '/utilities/problematic-files?limit=50']);

    if (olderAnswerFirst) await reply(0, row('Missing cover art'));
    await reply(1, row('Files missing'));
    await refresh;
    if (!olderAnswerFirst) await reply(0, row('Missing cover art'));
    assert.deepEqual(Array.from(utility.problematicFiles, (item) => Array.from(item.problem_reasons).join()), ['Files missing']);
    assert.notEqual(utility.problematicServerSearchPendingQuery, '', 'the filter is asked again after the refresh');
  }
});

test('a later page of a filter answer replaces older loaded rows too', async () => {
  const { context, filterBy, shown } = loadFilterHelper([]);
  const { utility } = context.state;
  utility.problematicFiles = [{ key: 'late', name: 'Late', problem_reasons: ['Missing cover art'] }];
  await filterBy(['Files missing']);
  utility.problematicServerSearchHasMore = true;
  context.fetch = async () => ({ ok: true, async json() {
    return { items: [{ key: 'late', name: 'Late', problem_reasons: ['Files missing'] }] };
  } });
  await context.loadNextProblematicServerSearchPage();
  assert.deepEqual(shown(), [['late', 'Files missing', false]]);
});

test('a settled zero-result server search stops the pending state', async () => {
  const { context, calls, runTimers } = loadSearchHelper({
    complete: true,
    has_more: false,
    items: [],
  });
  context.state.utility.searchQuery = 'art zoyd';
  context.scheduleProblematicServerSearch();
  assert.equal(context.state.utility.problematicServerSearchPendingQuery, JSON.stringify(['art zoyd', []]));

  await runTimers();

  assert.equal(context.state.utility.problematicServerSearchPendingQuery, '');
  assert.equal(context.state.utility.problematicServerSearchSettledQuery, JSON.stringify(['art zoyd', []]));
  assert.deepEqual(Array.from(context.state.utility.problematicServerSearchItems), []);
  assert.equal(calls.renders, 1, 'the empty state must repaint after the request settles');
});

test('repeating a settled server search reuses its warm result without another request', async () => {
  const { context, requested, runTimers } = loadSearchHelper({
    complete: true,
    has_more: false,
    items: [{ key: 'art-zoyd', name: 'Art Zoyd' }],
  });
  context.state.utility.searchQuery = 'art zoyd';
  context.scheduleProblematicServerSearch();
  await runTimers();

  context.state.utility.searchQuery = '';
  context.scheduleProblematicServerSearch();
  context.state.utility.searchQuery = 'art zoyd';
  context.scheduleProblematicServerSearch();
  await runTimers();

  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50&q=art+zoyd']);
  assert.deepEqual(Array.from(context.state.utility.problematicServerSearchItems, item => item.key), ['art-zoyd']);
  assert.equal(context.state.utility.problematicServerSearchSettledQuery, JSON.stringify(['art zoyd', []]));
});

test('a pending server search does not present matching first-page rows as the complete result', () => {
  const { context } = loadSearchHelper({ items: [] });
  const filterSource = listBuilderSource.slice(
    listBuilderSource.indexOf('function normalizeProblemFilterReason('),
    listBuilderSource.indexOf('function getProblematicAlbumIssueLabel('),
  );
  vm.runInContext(filterSource, context, { filename: listBuilderPath });
  context.state.utility.problematicFiles = [
    { key: 'partial-art-zoyd', name: 'Art Zoyd' },
    { key: 'unrelated', name: 'Unrelated' },
  ];
  context.state.utility.searchQuery = 'art zoyd';
  context.scheduleProblematicServerSearch();

  assert.deepEqual(Array.from(context.getFilteredProblematicAlbums()), []);
});

test('server search page two appends in stable order without duplicates', async () => {
  const { context, requested, runTimers } = loadSearchHelper({
    complete: false,
    has_more: true,
    next_cursor: '97',
    items: [{ key: 'match-1', name: 'Art Zoyd' }],
  });
  context.state.utility.searchQuery = 'art zoyd';
  context.scheduleProblematicServerSearch();
  await runTimers();
  context.fetch = async (url) => {
    requested.push(String(url));
    return {
      ok: true,
      status: 200,
      async json() {
        return {
          complete: true,
          has_more: false,
          next_offset: 100,
          items: [{ key: 'match-1', name: 'Art Zoyd' }, { key: 'match-2', name: 'Art Zoyd 2' }],
        };
      },
    };
  };

  await context.loadNextProblematicServerSearchPage();

  assert.deepEqual(requested, [
    '/utilities/problematic-files?limit=50&q=art+zoyd',
    '/utilities/problematic-files?limit=50&q=art+zoyd&cursor=97',
  ]);
  assert.deepEqual(
    Array.from(context.state.utility.problematicServerSearchItems, (item) => item.key),
    ['match-1', 'match-2'],
  );
  assert.equal(context.state.utility.problematicServerSearchHasMore, false);
});

test('a newer query or a reload discards a server search answer', async () => {
  for (const supersede of [
    (utility) => { utility.searchQuery = 'other'; },
    (utility) => { utility.problematicSummaryRequestToken = 4; },
  ]) {
    const { context, calls } = loadSearchHelper({ items: [{ key: 'late', name: 'Late' }] });
    context.state.utility.searchQuery = 'late';
    const search = context.searchProblematicFilesOnServer(context.problematicServerQuery());
    supersede(context.state.utility);
    await search;
    assert.deepEqual([...context.state.utility.problematicFiles].map((item) => item.key), ['first-page']);
    assert.equal(calls.renders, 0);
  }
});

test('same-query search generations reject an old ab response after ab to ac to ab', async () => {
  const responses = [createDeferred(), createDeferred()];
  let requestIndex = 0;
  const { context } = loadSearchHelper({ items: [] });
  context.fetch = () => responses[requestIndex++].promise;

  context.state.utility.searchQuery = 'ab';
  context.scheduleProblematicServerSearch();
  const oldAb = context.searchProblematicFilesOnServer(context.problematicServerQuery());
  context.state.utility.searchQuery = 'ac';
  context.scheduleProblematicServerSearch();
  context.state.utility.searchQuery = 'ab';
  context.scheduleProblematicServerSearch();
  const freshAb = context.searchProblematicFilesOnServer(context.problematicServerQuery());

  responses[1].resolve({ ok: true, async json() { return { items: [{ key: 'fresh-ab' }] }; } });
  await freshAb;
  responses[0].resolve({ ok: true, async json() { return { items: [{ key: 'stale-ab' }] }; } });
  await oldAb;

  assert.deepEqual(Array.from(context.state.utility.problematicServerSearchItems, (item) => item.key), ['fresh-ab']);
});

test('clearing server search restores the canonical base page order', async () => {
  const { context, runTimers } = loadSearchHelper({
    items: [{ key: 'search-only', name: 'Needle' }],
  });
  context.state.utility.problematicFiles = [
    { key: 'base-b', name: 'Base B' },
    { key: 'base-a', name: 'Base A' },
  ];
  const filterSource = listBuilderSource.slice(
    listBuilderSource.indexOf('function normalizeProblemFilterReason('),
    listBuilderSource.indexOf('function getProblematicAlbumIssueLabel('),
  );
  vm.runInContext(filterSource, context, { filename: listBuilderPath });

  context.state.utility.searchQuery = 'needle';
  context.scheduleProblematicServerSearch();
  await runTimers();
  assert.deepEqual(Array.from(context.getFilteredProblematicAlbums(), (item) => item.key), ['search-only']);

  context.state.utility.searchQuery = '';
  context.scheduleProblematicServerSearch();
  assert.deepEqual(Array.from(context.getFilteredProblematicAlbums(), (item) => item.key), ['base-a', 'base-b']);
});

test('a search with problem filters asks the server for both, and the filters alone once the search is cleared', async () => {
  const { context, requested, runTimers } = loadSearchHelper({
    items: [
      { key: 'matching', name: 'Art Zoyd Match', problem_reasons: ['Missing year'] },
      { key: 'outside-filter', name: 'Art Zoyd Other', problem_reasons: ['Poor art quality'] },
    ],
  });
  const filterSource = listBuilderSource.slice(
    listBuilderSource.indexOf('function normalizeProblemFilterReason('),
    listBuilderSource.indexOf('function getProblematicAlbumIssueLabel('),
  );
  vm.runInContext(filterSource, context, { filename: listBuilderPath });
  context.state.utility.problematicFiles = [
    { key: 'base-match', name: 'Base Match', problem_reasons: ['Missing year'] },
    { key: 'base-other', name: 'Base Other', problem_reasons: ['Poor art quality'] },
  ];
  context.state.utility.selectedProblemFilters = ['Missing year'];
  context.state.utility.searchQuery = 'art zoyd';

  context.scheduleProblematicServerSearch();
  await runTimers();

  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50&q=art+zoyd&reason=Missing+year']);
  assert.deepEqual(Array.from(context.getFilteredProblematicAlbums(), (item) => item.key), ['matching']);

  context.state.utility.searchQuery = '';
  context.scheduleProblematicServerSearch();
  assert.deepEqual(Array.from(context.getFilteredProblematicAlbums()), [], 'the filter alone is still being asked');
  await runTimers();
  assert.equal(requested.at(-1), '/utilities/problematic-files?limit=50&reason=Missing+year');
  assert.deepEqual(Array.from(context.state.utility.selectedProblemFilters), ['Missing year']);
  assert.deepEqual(
    Array.from(context.getFilteredProblematicAlbums(), (item) => item.key),
    ['matching', 'base-match'],
  );
});

test('clearing server search retains its selected result for mutation continuity', async () => {
  const { context, runTimers } = loadSearchHelper({
    items: [{ key: 'search-only', name: 'Needle', detail_loaded: true }],
  });
  context.state.utility.searchQuery = 'needle';
  context.scheduleProblematicServerSearch();
  await runTimers();
  context.state.utility.selectedProblematicKey = 'search-only';

  context.state.utility.searchQuery = '';
  context.scheduleProblematicServerSearch();

  assert.equal(context.state.utility.problematicFiles.at(-1).key, 'search-only');
  assert.equal(context.state.utility.pinnedProblematicKey, 'search-only');
});

test('an empty query skips the server; a one-character query searches it like any other', async () => {
  // BUGFIX-13: a short query no longer pages the whole list looking for a local match.
  const { context, requested, runTimers } = loadSearchHelper({ items: [] });
  context.state.utility.searchQuery = '   ';
  context.scheduleProblematicServerSearch();
  await runTimers();
  assert.deepEqual(requested, []);
  context.state.utility.searchQuery = ' x ';
  context.scheduleProblematicServerSearch();
  await runTimers();
  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50&q=x']);
});

test('the Settings-intent prefetch skips other tabs and an already open modal', () => {
  const overlay = { hidden: true };
  const requested = [];
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay }; },
    async fetch(url) { requested.push(String(url)); return new Promise(() => {}); },
  });

  context.state.utility.activeTab = 'appearance';
  context.prefetchProblematicFilesForSettingsIntent();
  context.state.utility.activeTab = 'problematic-files';
  overlay.hidden = false;
  context.prefetchProblematicFilesForSettingsIntent();

  assert.deepEqual(requested, []);
});

// The real preload queue beside the real list load: what the two share is the server that answers them.
function loadHelperWithAlbumPreloads(answers) {
  const queueSource = fs.readFileSync(path.join(path.dirname(helperPath), 'track-modal-lightbox-helpers.js'), 'utf8');
  const albumRequests = [];
  const loaded = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: true } }; },
    async fetch() { return answers.shift()(); },
    TRACK_MODAL_SPECULATIVE_PREWARM_LIMIT: 2,
    TRACK_MODAL_VISIBLE_PREWARM_CARD_LIMIT: 24,
    trackModalQueuedPrewarmKeys: [],
    trackModalActiveSpeculativePrewarms: 0,
    trackModalSpeculativePrewarmControllers: new Set(),
    trackModalAlbumDetailsLoads: new Map(),
    getCachedHydratedTrackModalAlbum() { return null; },
    getIndexedAlbum(key) { return { key }; },
    albumRequiresHydration() { return true; },
    getTrackModalAlbumKeyAliases(key) { return [key]; },
    async loadTrackModalAlbumDetails(key) { albumRequests.push(key); },
  });
  const queueStart = queueSource.search(/(?:let trackModalPrewarmsHeldBy|function queueTrackModalAlbumDetailsPrewarm\()/);
  vm.runInContext(queueSource.slice(queueStart, queueSource.indexOf('function cancelTrackModalAlbumDetailsPrewarms(')), loaded.context);
  return { ...loaded, albumRequests };
}

for (const [outcome, answer] of [
  ['answered', () => ({ ok: true, status: 200, async json() { return { complete: true, items: [] }; } })],
  ['failed', () => { throw new Error('offline'); }],
]) {
  test(`opening the account menu holds album preloads back until the list has ${outcome}`, async () => {
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    // Later Artist pages of the list hold nothing back: they stay unanswered here.
    const { context, albumRequests } = loadHelperWithAlbumPreloads([
      () => gate.then(answer), () => new Promise(() => {}),
    ]);

    context.prefetchProblematicFilesForSettingsIntent();
    const list = context.state.utility.loadPromise;
    ['alpha', 'beta', 'gamma'].forEach((key) => context.queueTrackModalAlbumDetailsPrewarm(key));
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(albumRequests, [], 'no preload competes with the list');

    release();
    await list;
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(albumRequests, ['gamma', 'beta', 'alpha'], 'the held preloads leave once, the latest first');

    context.queueTrackModalAlbumDetailsPrewarm('delta');
    assert.equal(albumRequests.at(-1), 'delta', 'and later ones leave at once');
  });
}

test('optimistic problematic-file mutations wait through a paint before rollback', async () => {
  const scheduledFrames = [];
  const { context } = loadHelper({
    scheduleBrowserAnimationFrame(callback) {
      scheduledFrames.push(callback);
      return scheduledFrames.length;
    },
  });
  let settled = false;

  const completion = context.waitForProblematicUtilityRenderFrame().then(() => {
    settled = true;
  });

  assert.equal(scheduledFrames.length, 1);
  scheduledFrames.shift()();
  await Promise.resolve();
  assert.equal(settled, false, 'the first frame callback runs before that frame is painted');
  assert.equal(scheduledFrames.length, 1);

  scheduledFrames.shift()();
  await Promise.resolve();
  assert.equal(settled, false, 'the second frame callback still runs before its paint');
  assert.equal(scheduledFrames.length, 1);

  scheduledFrames.shift()();
  await completion;
  assert.equal(settled, true);
});

test('closing Utility cancels an in-flight track navigation before it can reopen the modal', async () => {
  const trackPath = 'C:\\Music\\Artist Alpha\\Album Alpha Split\\05 Problem.flac';
  const optimisticAlbum = {
    key: 'album-alpha-split',
    name: 'Album Alpha Split',
    detail_loaded: false,
    track_paths: [trackPath],
    problematic_track_paths: [trackPath],
  };
  const saveTask = createDeferred();
  const overlay = { hidden: true };
  const { context } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        loaded: true,
        loading: false,
        problematicFiles: [],
        selectedProblematicKey: '',
        problematicNavigationToken: 0,
        pendingProblematicSaveTasks: {
          split: {
            promise: saveTask.promise,
            trackPaths: [trackPath],
            optimisticAlbums: [optimisticAlbum],
          },
        },
      },
    },
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return { hidden: true, classList: { remove() {} } }; },
      querySelectorAll() { return []; },
    },
    getUtilityModalElements() { return { overlay }; },
    loadActiveUtilityTab() {},
    setUtilityActiveTab(nextTab) {
      context.state.utility.activeTab = nextTab;
      return nextTab;
    },
    albumsShareTrackPath(album, paths) {
      return (album.track_paths || []).some((pathValue) => paths.has(pathValue));
    },
    async loadProblematicFiles() {
      context.state.utility.problematicFiles = [optimisticAlbum];
      return context.state.utility.problematicFiles;
    },
    async loadProblematicAlbumDetail() {
      optimisticAlbum.detail_loaded = true;
      return optimisticAlbum;
    },
    showToast() {},
  });
  vm.runInContext(problematicTrackNavigationSource, context, { filename: listBuilderPath });

  const navigation = context.openUtilityModalForTrack(trackPath);
  assert.equal(overlay.hidden, false, 'optimistic navigation must open Utility before persistence settles');
  const navigationToken = context.state.utility.problematicNavigationToken;

  context.closeUtilityModal();
  assert.equal(overlay.hidden, true);
  assert.notEqual(
    context.state.utility.problematicNavigationToken,
    navigationToken,
    'closing Utility must invalidate ownership held by pending track navigation',
  );
  assert.equal(
    context.state.utility.problematicNavigationActiveToken,
    0,
    'closing Utility must release active render ownership before pending navigation settles',
  );

  saveTask.resolve();
  await navigation;
  assert.equal(overlay.hidden, true, 'the dismissed Utility modal must stay closed after navigation settles');
});

test('loadProblematicFiles records summary diagnostics after the summary payload renders', async () => {
  const { context, calls } = loadHelper({
    async fetch() {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            items: [
              { key: 'album-1', name: 'The Lamb Lies Down on Broadway', detail_loaded: false },
              { key: 'album-2', name: 'A Trick of the Tail', detail_loaded: false },
            ],
          };
        },
      };
    },
  });

  await context.loadProblematicFiles(true);

  assert.equal(context.state.utility.problematicFiles.length, 2);
  assert.equal(context.state.utility.loaded, true);
  assert.equal(context.state.utility.loading, false);
  assert.equal(context.state.utility.loadPromise, null);
  assert.ok(calls.renders >= 2);
  assert.equal(calls.consoleErrors.length, 0);

  const summary = context.state.utility.problematicDiagnostics.summaryLoad;
  assert.equal(summary.itemCount, 2);
  assert.equal(summary.ok, true);
  assert.equal(summary.status, 200);
  assert.equal(summary.error, null);
  assert.ok(summary.requestMs >= 0);
  assert.ok(summary.parseMs >= 0);
  assert.ok(summary.stateCommitMs >= 0);
  assert.ok(summary.renderMs >= 0);
  assert.ok(summary.totalMs >= summary.requestMs);
});

test('loadProblematicFiles publishes the bounded page without starting an unbounded request', async () => {
  const requestedUrls = [];
  const { context, calls } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: true } }; },
    async fetch(url) {
      requestedUrls.push(String(url));
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            complete: false,
            has_more: true,
            next_offset: 50,
            items: [{ key: 'first', name: 'First', detail_loaded: false }],
            initial_detail: {
              key: 'first',
              name: 'First detail',
              detail_loaded: true,
              tracks: [],
              repair_preview_rows: [],
              track_problem_rows: [],
              problematic_track_paths: [],
            },
          };
        },
      };
    },
  });

  const result = await context.loadProblematicFiles(true);

  assert.deepEqual(requestedUrls, ['/utilities/problematic-files?limit=50']);
  assert.deepEqual(Array.from(result, (item) => item.key), ['first']);
  assert.equal(context.state.utility.problematicFiles.length, 1);
  assert.equal(context.state.utility.problematicFiles[0].name, 'First detail');
  assert.equal(context.state.utility.problematicFilesComplete, false);
  assert.equal(context.state.utility.problematicHasMore, true);
  assert.equal(context.state.utility.problematicNextCursor, '');
  assert.equal(context.state.utility.loading, false);
  assert.equal(context.state.utility.completeLoadPromise, null);
  assert.ok(calls.renders >= 1);
});

test('a bounded continuation preserves selected MusicBrainz detail and manual validation', async () => {
  const response = (payload) => ({
    ok: true,
    status: 200,
    async json() { return payload; },
  });
  const artist = {
    key: 'musicbrainz-artist:6',
    entity_kind: 'artist',
    local_artist_id: 6,
    name: 'Functional Balance Artist 03',
    detail_loaded: false,
  };
  const { context } = loadHelper({
    isMusicBrainzArtistProblem: (item) => item?.entity_kind === 'artist',
    getUtilityModalElements() { return { overlay: { hidden: true } }; },
    async fetch(url) {
      if (String(url).endsWith('?limit=50')) {
        return response({ complete: false, has_more: true, next_cursor: 'page-2', items: [{ ...artist }] });
      }
      return response({ complete: false, has_more: false, next_cursor: '', items: [{ key: 'later', detail_loaded: false }] });
    },
  });

  await context.loadProblematicFiles(true);
  context.state.utility.selectedProblematicKey = artist.key;
  const selected = context.state.utility.problematicFiles[0];
  selected.musicbrainz_detail = { problem_reason_code: 'musicbrainz_artist_not_found' };
  selected.musicbrainz_ui = {
    manualValue: '0e2e0001-0000-4000-8000-000000000008',
    validated: { canonical_name: artist.name },
  };

  await context.loadNextProblematicFilesPage();

  assert.equal(context.state.utility.problematicFiles[0], selected);
  assert.equal(context.state.utility.problematicFiles[0].musicbrainz_ui.validated.canonical_name, artist.name);
});

// FTC-DUPES-005: a search result's detail is open when the list's next page brings in the same album. The page's
// copy joins with the loaded detail: the open entry never returns to Loading or reads its detail again.
test('a later page joins an album whose detail the search results already loaded', async () => {
  const response = (payload) => ({ ok: true, status: 200, async json() { return payload; } });
  const searched = { key: 'solo::quiet light', name: 'Quiet Light', detail_loaded: false };
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: true } }; },
    async fetch(url) {
      if (String(url).endsWith('?limit=50')) {
        return response({ complete: false, has_more: true, next_cursor: 'page-2', items: [{ key: 'first', detail_loaded: false }] });
      }
      return response({ complete: true, has_more: false, next_cursor: '', items: [{ ...searched }] });
    },
  });

  await context.loadProblematicFiles(true);
  const loaded = {
    ...searched, detail_loaded: true, problem_reasons: ['Duplicate files'], album_problem_rows: [{ reason: 'Duplicate files' }],
  };
  context.state.utility.problematicServerSearchItems = [loaded];
  context.state.utility.selectedProblematicKey = searched.key;

  await context.loadNextProblematicFilesPage();

  const listed = context.state.utility.problematicFiles.find((item) => item.key === searched.key);
  assert.equal(listed.detail_loaded, true);
  assert.deepEqual([...listed.problem_reasons], ['Duplicate files']);
});

test('bounded page schedules a separate nonblocking owner Artist page', async () => {
  const timers = [];
  const requested = [];
  const response = (payload) => ({ ok: true, status: 200, async json() { return payload; } });
  const { context } = loadHelper({
    scheduleBrowserTimeout(callback) { timers.push(callback); return timers.length; },
    getUtilityModalElements() { return { overlay: { hidden: true } }; },
    async fetch(url) {
      requested.push(String(url));
      if (String(url).includes('artists=true')) {
        return response({ complete: true, has_more: false, next_cursor: '', items: [{
          key: 'musicbrainz-artist:7', entity_kind: 'artist', name: 'Unresolved Artist', detail_loaded: false,
        }] });
      }
      return response({ complete: false, has_more: true, next_cursor: 'album-page-2', items: [{ key: 'album', detail_loaded: false }] });
    },
  });

  await context.loadProblematicFiles(true);
  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50']);
  timers.shift()();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(requested, [
    '/utilities/problematic-files?limit=50',
    '/utilities/problematic-files?artists=true&limit=50&cursor=',
  ]);
  assert.deepEqual(Array.from(context.state.utility.problematicFiles, (item) => item.key), ['album']);
  assert.deepEqual(Array.from(context.state.utility.problematicArtistItems, (item) => item.key), ['musicbrainz-artist:7']);
});

test('Artist paging reaches rows beyond fifty and a refresh rejects the prior generation', async () => {
  const firstArtistPage = createDeferred();
  let artistRequestCount = 0;
  const requested = [];
  const response = (payload) => ({ ok: true, status: 200, async json() { return payload; } });
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: true } }; },
    async fetch(url) {
      requested.push(String(url));
      if (String(url).includes('artists=true')) {
        artistRequestCount += 1;
        if (artistRequestCount === 1) return firstArtistPage.promise;
        return response({
          has_more: true,
          next_cursor: 'artist-page-2',
          items: [{ key: 'artist-fresh', detail_loaded: false }],
        });
      }
      return response({ complete: false, has_more: true, next_cursor: 'album-page-2', items: [{ key: 'album', detail_loaded: false }] });
    },
  });
  await context.loadProblematicFiles(true);
  const staleArtistLoad = context.loadNextProblematicArtistPage();
  context.state.utility.problematicSummaryRequestToken += 1;
  context.state.utility.problematicArtistItems = [];
  context.state.utility.problematicArtistNextCursor = '';
  const freshArtistLoad = context.loadNextProblematicArtistPage();
  assert.notStrictEqual(freshArtistLoad, staleArtistLoad);
  await freshArtistLoad;
  firstArtistPage.resolve(response({
    has_more: true,
    next_cursor: 'artist-page-2',
    items: Array.from({ length: 50 }, (_, index) => ({ key: `artist-${index}`, detail_loaded: false })),
  }));
  await staleArtistLoad;
  assert.deepEqual(Array.from(context.state.utility.problematicArtistItems, (item) => item.key), ['artist-fresh']);

  context.fetch = async (url) => {
    requested.push(String(url));
    return response({ has_more: false, next_cursor: '', items: [{ key: 'artist-51', detail_loaded: false }] });
  };
  context.state.utility.problematicArtistHasMore = true;
  await context.loadNextProblematicArtistPage();
  assert.equal(requested.at(-1), '/utilities/problematic-files?artists=true&limit=50&cursor=artist-page-2');
  assert.deepEqual(
    Array.from(context.state.utility.problematicArtistItems, (item) => item.key),
    ['artist-fresh', 'artist-51'],
  );
});

test('Artist cursor restart removes stale later rows and rerenders unchanged page-one keys', async () => {
  const response = (payload) => ({ ok: true, status: 200, async json() { return payload; } });
  const { context, calls } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: false } }; },
    async fetch() {
      return response({
        cursor_restarted: true,
        has_more: false,
        next_cursor: '',
        items: [{ key: 'artist-1', name: 'Artist One', detail_loaded: false }],
      });
    },
  });
  Object.assign(context.state.utility, {
    problematicArtistItems: [
      { key: 'artist-1', name: 'Artist One', detail_loaded: false },
      { key: 'stale-artist-51', name: 'Stale Artist', detail_loaded: false },
    ],
    problematicArtistHasMore: true,
    problematicArtistNextCursor: 'stale-cursor',
  });

  await context.loadNextProblematicArtistPage();

  assert.deepEqual(
    Array.from(context.state.utility.problematicArtistItems, (item) => item.key),
    ['artist-1'],
  );
  assert.equal(calls.renders, 1, 'cursor restart must repaint after truncating stale later rows');
});

test('a settled two-character search can continue the album owner independently', async () => {
  const requested = [];
  const response = (payload) => ({ ok: true, status: 200, async json() { return payload; } });
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: true } }; },
    async fetch(url) {
      requested.push(String(url));
      return response({
        has_more: false,
        next_cursor: '',
        items: [{ key: 'needle-51', name: 'Needle 51', detail_loaded: false }],
      });
    },
  });
  Object.assign(context.state.utility, {
    searchQuery: 'needle',
    problematicFiles: [{ key: 'first', name: 'First' }],
    problematicHasMore: true,
    problematicNextCursor: 'page-2',
  });

  await context.loadNextProblematicFilesPage();

  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50&cursor=page-2']);
  assert.deepEqual(Array.from(context.state.utility.problematicFiles, (item) => item.key), ['first', 'needle-51']);
});

// FTC-UTIL-PROBLEMS-009: ten rows, read two at a time; the first load and a refresh read from the start.
function loadPagedProblematicList({ refreshRows }) {
  const response = (payload) => ({ ok: true, status: 200, async json() { return payload; } });
  const rows = (from, to) => Array.from({ length: to - from }, (_, index) => ({
    key: `k${String(from + index + 1).padStart(2, '0')}`, name: `K${from + index + 1}`, detail_loaded: false,
  }));
  const answer = (from, to) => ({
    complete: false, has_more: to < 10, next_cursor: to < 10 ? `c${to}` : '', items: rows(from, Math.min(to, 10)),
  });
  const requested = [];
  const pending = [];
  let summaries = 0;
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: true } }; },
    fetch(url) {
      const text = String(url);
      requested.push(text);
      if (text.includes('artists=true')) return Promise.resolve(response({ has_more: false, next_cursor: '', items: [] }));
      const cursor = /cursor=c(\d+)/.exec(text);
      summaries += cursor ? 0 : 1;
      const payload = cursor ? answer(Number(cursor[1]), Number(cursor[1]) + 2) : answer(0, summaries === 1 ? 2 : refreshRows);
      return new Promise((resolve) => pending.push({ url: text, answer: () => resolve(response(payload)) }));
    },
  });
  const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
  const answerNext = async (fragment) => {
    await settle();
    const index = pending.findIndex((entry) => entry.url.includes(fragment));
    assert.notEqual(index, -1, `a request with ${fragment} is in flight`);
    pending.splice(index, 1)[0].answer();
    await settle();
  };
  const keys = () => Array.from(context.state.utility.problematicFiles, (item) => item.key);
  const pageToEnd = async () => {
    while (context.state.utility.problematicHasMore) {
      const page = context.loadNextProblematicFilesPage();
      await answerNext(`cursor=${context.state.utility.problematicNextCursor}`);
      await page;
    }
  };
  return { context, requested, answerNext, keys, pageToEnd };
}

async function showFourRows(list) {
  const first = list.context.loadProblematicFiles(true);
  await list.answerNext('?limit=50');
  await first;
  const second = list.context.loadNextProblematicFilesPage();
  await list.answerNext('cursor=c2');
  await second;
  assert.deepEqual(list.keys(), ['k01', 'k02', 'k03', 'k04']);
}

const ALL_TEN = ['k01', 'k02', 'k03', 'k04', 'k05', 'k06', 'k07', 'k08', 'k09', 'k10'];
const pageUrls = (requested) => requested.filter((url) => url.includes('cursor='));

test('a page asked for while a refresh loads is dropped when the refresh moves the cursor, so no rows are skipped', async () => {
  const list = loadPagedProblematicList({ refreshRows: 2 });
  await showFourRows(list);

  const refresh = list.context.loadProblematicFiles(true);
  const stalePage = list.context.loadNextProblematicFilesPage();
  await list.answerNext('?limit=50'); // the refresh lands first: rows 1-2, cursor c2
  await refresh;
  await list.answerNext('cursor=c4'); // then the page asked from the old cursor: rows 5-6
  assert.equal(await stalePage, null);
  assert.deepEqual(list.keys(), ['k01', 'k02']);
  assert.equal(list.context.state.utility.problematicNextCursor, 'c2');

  await list.pageToEnd();
  assert.deepEqual(list.keys(), ALL_TEN);
  assert.deepEqual(pageUrls(list.requested), [
    '/utilities/problematic-files?limit=50&cursor=c2',
    '/utilities/problematic-files?limit=50&cursor=c4',
    '/utilities/problematic-files?limit=50&cursor=c2',
    '/utilities/problematic-files?limit=50&cursor=c4',
    '/utilities/problematic-files?limit=50&cursor=c6',
    '/utilities/problematic-files?limit=50&cursor=c8',
  ]);
});

test('a page asked for while a refresh loads still lands when the refresh keeps the cursor', async () => {
  const list = loadPagedProblematicList({ refreshRows: 4 });
  await showFourRows(list);

  const refresh = list.context.loadProblematicFiles(true);
  const page = list.context.loadNextProblematicFilesPage();
  await list.answerNext('?limit=50'); // the refresh re-reads rows 1-4, cursor c4
  await refresh;
  await list.answerNext('cursor=c4');
  assert.deepEqual(Array.from(await page, (item) => item.key), ['k05', 'k06']);

  await list.pageToEnd();
  assert.deepEqual(list.keys(), ALL_TEN);
  assert.deepEqual(pageUrls(list.requested), [
    '/utilities/problematic-files?limit=50&cursor=c2',
    '/utilities/problematic-files?limit=50&cursor=c4',
    '/utilities/problematic-files?limit=50&cursor=c6',
    '/utilities/problematic-files?limit=50&cursor=c8',
  ], 'no page is asked for twice');
});

test('a page started before a refresh is dropped by the refresh even when it answers first', async () => {
  const list = loadPagedProblematicList({ refreshRows: 2 });
  await showFourRows(list);

  const stalePage = list.context.loadNextProblematicFilesPage();
  const refresh = list.context.loadProblematicFiles(true);
  await list.answerNext('cursor=c4');
  assert.equal(await stalePage, null);
  assert.deepEqual(list.keys(), ['k01', 'k02', 'k03', 'k04'], 'the shown list stays until the refresh lands');
  await list.answerNext('?limit=50');
  await refresh;

  await list.pageToEnd();
  assert.deepEqual(list.keys(), ALL_TEN);
});

test('the next bounded Problematic Files page appends once without duplicates or selection churn', async () => {
  const requested = [];
  const response = (payload) => ({ ok: true, status: 200, async json() { return payload; } });
  const { context, calls } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: true } }; },
    async fetch(url) {
      requested.push(String(url));
      if (String(url).includes('cursor=page-2')) {
        return response({
          complete: false,
          has_more: false,
          next_cursor: '',
          items: [{ key: 'first', detail_loaded: false }, { key: 'second', detail_loaded: false }],
        });
      }
      return response({ complete: false, has_more: true, next_cursor: 'page-2', items: [{ key: 'first', detail_loaded: false }] });
    },
  });
  await context.loadProblematicFiles(true);
  context.state.utility.selectedProblematicKey = 'first';
  assert.deepEqual(calls.consoleErrors, []);
  assert.equal(context.state.utility.problematicHasMore, true);
  assert.equal(context.state.utility.problematicNextCursor, 'page-2');
  assert.equal(Boolean(context.state.utility.problematicPageLoadPromise), false);
  assert.equal(String(context.state.utility.searchQuery || ''), '');

  const [first, reused] = await Promise.all([
    context.loadNextProblematicFilesPage(),
    context.loadNextProblematicFilesPage(),
  ]);

  assert.deepEqual(requested, [
    '/utilities/problematic-files?limit=50',
    '/utilities/problematic-files?limit=50&cursor=page-2',
  ]);
  assert.deepEqual(Array.from(first, (item) => item.key), ['second']);
  assert.deepEqual(Array.from(reused, (item) => item.key), ['second']);
  assert.deepEqual(Array.from(context.state.utility.problematicFiles, (item) => item.key), ['first', 'second']);
  assert.equal(context.state.utility.selectedProblematicKey, 'first');
  assert.equal(context.state.utility.problematicHasMore, false);
});

test('the first bounded Problematic Files page opens its filter metadata after reopen', async () => {
  const response = (payload) => ({
    ok: true,
    status: 200,
    async json() { return payload; },
  });
  const { context } = loadHelper({
    async fetch(url) {
      if (String(url).endsWith('?limit=50')) {
        return response({
          complete: false,
          problem_reason_types: ['Missing year', 'Poor art quality'],
          items: [{
            key: 'first',
            name: 'First',
            problem_reasons: ['Missing year'],
            detail_loaded: false,
          }],
        });
      }
      throw new Error(`Unexpected request: ${url}`);
    },
    escapeHtml(value) { return String(value); },
    syncTriggerAnchor() {},
    clearTriggerAnchor() {},
  });
  const filterSource = listBuilderSource.slice(
    listBuilderSource.indexOf('function normalizeProblemFilterReason('),
    listBuilderSource.indexOf('function getFilteredProblematicAlbums('),
  );
  vm.runInContext(filterSource, context, { filename: listBuilderPath });
  const attributes = new Map();
  const elements = {
    problemFilterButton: {
      disabled: true,
      hidden: false,
      classList: { toggle() {} },
      setAttribute(name, value) { attributes.set(name, value); },
    },
    problemFilterMenu: { hidden: true, innerHTML: '' },
    problemFilterChips: { innerHTML: '' },
  };
  const clickFilter = () => {
    context.state.utility.problemDropdownOpen = !context.state.utility.problemDropdownOpen;
    context.renderProblemFilterControls(elements);
  };

  await context.loadProblematicFiles(true);
    assert.equal(context.state.utility.problematicFilesComplete, false);
    assert.deepEqual(
      Array.from(context.state.utility.completeProblemReasonTypes || []),
      ['Missing year', 'Poor art quality'],
      'the bounded response must carry complete filter metadata independently of the full album inventory',
    );

    context.renderProblemFilterControls(elements);
    assert.equal(elements.problemFilterButton.disabled, false);
    clickFilter();
    assert.equal(elements.problemFilterMenu.hidden, false, 'the first click on a cold PF open must open the filter');
    assert.match(elements.problemFilterMenu.innerHTML, /Missing year/);
    assert.match(elements.problemFilterMenu.innerHTML, /Poor art quality/);
    assert.equal(attributes.get('aria-expanded'), 'true');

    // Closing Settings tears down the visible surface, but not the bounded
    // response's complete filter metadata. A fresh PF render must still open.
    context.state.utility.problemDropdownOpen = false;
    context.renderProblemFilterControls(elements);
    assert.equal(elements.problemFilterMenu.hidden, true);
    clickFilter();
    assert.equal(elements.problemFilterMenu.hidden, false, 'the filter must also open after Settings is closed and reopened');
    assert.equal(attributes.get('aria-expanded'), 'true');
  context.state.utility.problemDropdownOpen = false;
  context.renderProblemFilterControls(elements);
  assert.match(elements.problemFilterMenu.innerHTML, /Missing year/);
  assert.match(elements.problemFilterMenu.innerHTML, /Poor art quality/);
});
test('loadProblematicFiles reuses its owned bounded request for a concurrent forced load', async () => {
  const boundedResponse = createDeferred();
  const requestedUrls = [];
  const detail = {
    key: 'first',
    name: 'First detail',
    detail_loaded: true,
    tracks: [],
    repair_preview_rows: [],
    track_problem_rows: [],
    problematic_track_paths: [],
  };
  const response = (payload) => ({
    ok: true,
    status: 200,
    async json() {
      return payload;
    },
  });
  const { context } = loadHelper({
    async fetch(url) {
      requestedUrls.push(String(url));
      return boundedResponse.promise;
    },
  });

  const firstLoad = context.loadProblematicFiles(true);
  const concurrentLoad = context.loadProblematicFiles(true);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(requestedUrls, ['/utilities/problematic-files?limit=50']);

  boundedResponse.resolve(response({
    complete: false,
    has_more: true,
    next_offset: 50,
    items: [{ key: 'first', name: 'First', detail_loaded: false }],
    initial_detail: detail,
  }));
  await Promise.all([firstLoad, concurrentLoad]);
});

test('navigation-owned Problematic Files loading paints the bounded page before completion', async () => {
  const fullResponse = createDeferred();
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicNavigationActiveToken: {},
      },
    },
    async fetch(url) {
      if (String(url).endsWith('?limit=50')) {
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              complete: false,
              items: [{ key: 'first', name: 'First', detail_loaded: false }],
            };
          },
        };
      }
      return fullResponse.promise;
    },
  });

  const load = context.loadProblematicFiles(true, {
    render: false,
    renderInitialPage: true,
  });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(context.state.utility.problematicFiles[0]?.key, 'first');
  assert.ok(calls.renders >= 1, 'navigation must paint the bounded page');

  fullResponse.resolve({
    ok: true,
    status: 200,
    async json() { return { items: [{ key: 'first', name: 'First', detail_loaded: false }] }; },
  });
  await load;
});

test('navigation-owned Problematic Files loading paints active-query matches before completion', async () => {
  const fullResponse = createDeferred();
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicNavigationActiveToken: {},
        searchQuery: 'First',
      },
    },
    async fetch(url) {
      if (String(url).endsWith('?limit=50')) {
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              complete: false,
              items: [{ key: 'first', name: 'First', detail_loaded: false }],
            };
          },
        };
      }
      return fullResponse.promise;
    },
  });

  const load = context.loadProblematicFiles(true, {
    render: false,
    renderInitialPage: true,
  });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(context.state.utility.problematicFiles[0]?.key, 'first');
  assert.ok(calls.renders >= 1, 'navigation must paint the bounded page');

  fullResponse.resolve({
    ok: true,
    status: 200,
    async json() { return { items: [{ key: 'first', name: 'First', detail_loaded: false }] }; },
  });
  await load;
});

test('loadProblematicFiles commits a forced canonical summary without initial or final rendering when render is false', async () => {
  const { context, calls } = loadHelper({
    async fetch() {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            items: [
              { key: 'canonical-album', name: 'Canonical Album', detail_loaded: false },
            ],
          };
        },
      };
    },
  });

  const result = await context.loadProblematicFiles(true, { render: false });

  assert.deepEqual(
    Array.from(result, (album) => album.key),
    ['canonical-album'],
    'render suppression must not suppress the canonical state commit',
  );
  assert.equal(context.state.utility.loaded, true);
  assert.equal(calls.renders, 0);
});

test('an existing Problematic Files load defers its final render after track navigation claims ownership', async () => {
  const responseReady = createDeferred();
  const { context, calls } = loadHelper({
    async fetch() {
      await responseReady.promise;
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            items: [
              { key: 'canonical-album', name: 'Canonical Album', detail_loaded: false },
            ],
          };
        },
      };
    },
  });

  const existingLoad = context.loadProblematicFiles(true);
  assert.equal(calls.renders, 1, 'the ordinary load must retain its initial loading render');

  context.state.utility.problematicNavigationActiveToken = 14;
  responseReady.resolve();
  await existingLoad;

  assert.equal(context.state.utility.problematicFiles[0]?.key, 'canonical-album');
  assert.equal(
    calls.renders,
    1,
    'the load finalizer must not repaint stale selection while navigation owns rendering',
  );
});

test('track-navigation ownership suppresses both renders when it predates an ordinary Problematic Files load', async () => {
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [],
        loaded: false,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: '',
        problematicNavigationActiveToken: 21,
        problematicDiagnostics: {
          summaryLoad: null,
          detailLoads: {},
          lastDetailLoad: null,
        },
      },
    },
    async fetch() {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            items: [
              { key: 'navigation-target', name: 'Navigation Target', detail_loaded: false },
            ],
          };
        },
      };
    },
  });

  await context.loadProblematicFiles(true);

  assert.equal(context.state.utility.problematicFiles[0]?.key, 'navigation-target');
  assert.equal(calls.renders, 0);
});

test('Settings defers an active full startup view request until the modal closes', async () => {
  let abortCalls = 0;
  const resumedRequests = [];
  const overlay = { hidden: true };
  const { context } = loadHelper({
    state: {
      ui: {
        activeViewRequestController: {
          abort() {
            abortCalls += 1;
          },
        },
        activeViewRequestUrl: '/view-data?surface=albums&omit_sidebar=1',
        activeViewRequestPush: false,
        activeViewRequestStartupRefresh: true,
        activeViewRequestStartupHydrationTier: 'full',
        deferredUtilityViewRequest: null,
        utilityViewPreemptionSequence: 0,
        utilityViewPreemptions: [],
        pendingViewRequest: null,
      },
      busy: true,
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: '',
        problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      },
    },
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return { hidden: true, classList: { remove() {} } }; },
      querySelectorAll() { return []; },
    },
    getUtilityModalElements() {
      return { overlay };
    },
    loadActiveUtilityTab() {},
    fetchAndRender(...args) {
      resumedRequests.push(args);
    },
  });

  context.openUtilityModal({ forceLoad: false });
  assert.equal(abortCalls, 1);
  assert.equal(context.state.ui.utilityViewPreemptionSequence, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.ui.utilityViewPreemptions)), [{
    normalizedUrl: '/view-data?surface=albums&omit_sidebar=1',
    reason: 'utility-modal-preemption',
    sequence: 1,
  }]);
  assert.equal(overlay.hidden, false);
  assert.equal(resumedRequests.length, 0);

  context.closeUtilityModal();
  await Promise.resolve();
  assert.equal(resumedRequests.length, 0);
  assert.equal(context.state.ui.deferredUtilityViewRequest, null);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.ui.pendingViewRequest)), {
    url: '/view-data?surface=albums&omit_sidebar=1',
    push: false,
    options: {
      startupRefresh: true,
      startupHydrationTier: 'full',
      preserveScroll: true,
      skipPendingViewTransition: true,
      interruptCurrent: false,
    },
    originatingViewStateRevision: 0,
  });

  const queuedRequest = context.state.ui.pendingViewRequest;
  context.state.ui.pendingViewRequest = null;
  context.state.ui.activeViewRequestUrl = '';
  context.state.busy = false;
  context.fetchAndRender(queuedRequest.url, queuedRequest.push, queuedRequest.options);
  assert.deepEqual(JSON.parse(JSON.stringify(resumedRequests)), [[
    '/view-data?surface=albums&omit_sidebar=1',
    false,
    {
      startupRefresh: true,
      startupHydrationTier: 'full',
      preserveScroll: true,
      skipPendingViewTransition: true,
      interruptCurrent: false,
    },
  ]]);
});

test('utility modal paints its visible shell before rendering and loading', () => {
  const events = [];
  const scheduledFrames = [];
  const overlay = { hidden: true };
  const { context } = loadHelper({
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return { hidden: true, classList: { remove() {} } }; },
      querySelectorAll() { return []; },
    },
    virtualGrid: {
      suspendSelectedArtistCoverLoadsForUserAction() {
        events.push('suspend');
        return 7;
      },
      resumeSelectedArtistCoverLoadsAfterUserAction(token) {
        events.push(`resume:${token}`);
      },
    },
    getUtilityModalElements() { return { overlay }; },
    scheduleBrowserAnimationFrame(callback) {
      scheduledFrames.push(callback);
      return scheduledFrames.length;
    },
    clearBrowserTimeout(timerId) { events.push(`clear:${timerId}`); },
    renderUtilityModalContent() { events.push('render'); },
    async fetch() {
      events.push('load');
      return { ok: true, status: 200, async json() { return { items: [] }; } };
    },
  });
  context.state.utility.pendingOpenLoadTimer = 12;

  context.openUtilityModal({ forceLoad: true });
  assert.equal(overlay.hidden, false);
  assert.equal(context.state.utility.pendingOpenLoadTimer, 0);
  assert.deepEqual(events, ['suspend', 'clear:12']);
  assert.equal(scheduledFrames.length, 1);

  scheduledFrames.shift()();
  assert.deepEqual(events, ['suspend', 'clear:12']);
  assert.equal(scheduledFrames.length, 1);

  scheduledFrames.shift()();
  assert.equal(events[0], 'suspend');
  assert.ok(events.indexOf('render') > events.indexOf('clear:12'));
  assert.ok(events.indexOf('load') > events.indexOf('render'));

  context.closeUtilityModal();
  assert.equal(overlay.hidden, true);
  assert.ok(events.indexOf('resume:7') > events.indexOf('load'));
});

test('a stale deferred Settings open cannot render or load after close and reopen', () => {
  const events = [];
  const scheduledFrames = [];
  const overlay = { hidden: true };
  const { context } = loadHelper({
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return { hidden: true, classList: { remove() {} } }; },
      querySelectorAll() { return []; },
    },
    getUtilityModalElements() { return { overlay }; },
    scheduleBrowserAnimationFrame(callback) {
      scheduledFrames.push(callback);
      return scheduledFrames.length;
    },
    renderUtilityModalContent() { events.push('render'); },
    async fetch() {
      events.push('load');
      return { ok: true, status: 200, async json() { return { items: [] }; } };
    },
  });

  context.openUtilityModal({ forceLoad: true });
  context.closeUtilityModal();
  context.openUtilityModal({ forceLoad: false });
  scheduledFrames.shift()();
  scheduledFrames.shift()();
  scheduledFrames.shift()();
  scheduledFrames.shift()();

  assert.deepEqual(events, ['render']);
});

test('utility modal production source is statically tied to scheduler suspension and resume without a test branch', () => {
  const openStart = helperSource.indexOf('function openUtilityModal(');
  const openEnd = helperSource.indexOf('\nfunction openUtilityLogHistoryTab(', openStart);
  const closeStart = helperSource.indexOf('function closeUtilityModal(');
  const closeEnd = helperSource.indexOf('\nfunction openRepairConfirmModal(', closeStart);
  assert.ok(openStart >= 0 && openEnd > openStart);
  assert.ok(closeStart >= 0 && closeEnd > closeStart);

  const openSource = helperSource.slice(openStart, openEnd);
  const closeSource = helperSource.slice(closeStart, closeEnd);
  const suspendIndex = openSource.indexOf('virtualGrid.suspendSelectedArtistCoverLoadsForUserAction()');
  const scheduleIndex = openSource.indexOf('scheduleUtilityModalOpenWorkAfterPaint(');
  assert.ok(suspendIndex >= 0);
  assert.ok(suspendIndex < scheduleIndex);
  assert.match(helperSource, /scheduleBrowserAnimationFrame\(\(\) => scheduleBrowserAnimationFrame\(run\)\)/);
  assert.match(closeSource, /virtualGrid\.resumeSelectedArtistCoverLoadsAfterUserAction\(coverLoadSuspensionToken\)/);
  assert.doesNotMatch(`${openSource}\n${closeSource}`, /galleryCoverLoadScheduler\.(?:suspend|resume)/);
  assert.doesNotMatch(`${openSource}\n${closeSource}`, /PLAYWRIGHT|__e2e|E2E_/i);
});

for (const utilityReleasesFirst of [true, false]) {
  test(`utility and navigation cover ownership stays suspended when ${utilityReleasesFirst ? 'utility' : 'navigation'} releases first`, () => {
    const overlay = { hidden: true };
    const activeTokens = new Set();
    let nextToken = 0;
    let schedulerSuspends = 0;
    let schedulerResumes = 0;
    const virtualGrid = {
      suspendSelectedArtistCoverLoadsForUserAction() {
        nextToken += 1;
        if (!activeTokens.size) schedulerSuspends += 1;
        activeTokens.add(nextToken);
        return nextToken;
      },
      resumeSelectedArtistCoverLoadsAfterUserAction(token) {
        if (!activeTokens.delete(Number(token))) return false;
        if (!activeTokens.size) schedulerResumes += 1;
        return true;
      },
    };
    const { context } = loadHelper({
      virtualGrid,
      document: {
        body: { classList: { add() {}, remove() {} } },
        getElementById() { return { hidden: true, classList: { remove() {} } }; },
        querySelectorAll() { return []; },
      },
      getUtilityModalElements() { return { overlay }; },
      loadActiveUtilityTab() {},
    });

    context.openUtilityModal({ forceLoad: false });
    const navigationToken = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
    assert.equal(schedulerSuspends, 1);
    assert.deepEqual([...activeTokens], [1, 2]);

    if (utilityReleasesFirst) {
      context.closeUtilityModal();
      assert.equal(schedulerResumes, 0);
      virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(navigationToken);
    } else {
      virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(navigationToken);
      assert.equal(schedulerResumes, 0);
      context.closeUtilityModal();
    }

    assert.equal(schedulerResumes, 1);
    assert.equal(activeTokens.size, 0);
  });
}

test('deferred startup resume retains ownership until an idle restart succeeds', async () => {
  const deferredRequest = {
    url: '/view-data?surface=albums&omit_sidebar=1',
    push: false,
    options: { startupRefresh: true, startupHydrationTier: 'full' },
  };
  const restartResults = [false, true];
  const { context } = loadHelper({
    state: {
      busy: false,
      ui: {
        activeViewRequestUrl: '',
        pendingViewRequest: null,
        deferredUtilityViewRequest: deferredRequest,
      },
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: '',
        problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      },
    },
    fetchAndRender() {
      return Promise.resolve(restartResults.shift());
    },
  });

  assert.equal(context.resumeDeferredUtilityViewRequest(), true);
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.ui.deferredUtilityViewRequest)),
    deferredRequest,
  );

  assert.equal(context.resumeDeferredUtilityViewRequest(), true);
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(context.state.ui.deferredUtilityViewRequest, null);
});

test('summary-provided initial detail avoids a detail request and second render', async () => {
  const requestedUrls = [];
  const { context, calls } = loadHelper({
    async fetch(url) {
      requestedUrls.push(url);
      if (String(url).startsWith('/utilities/problematic-files/detail?')) {
        return {
          ok: true,
          async json() {
            return {
              key: 'album-2',
              name: 'A Trick of the Tail',
              detail_loaded: true,
              tracks: [],
              repair_preview_rows: [],
              track_problem_rows: [{ path: 'track-2.mp3' }],
              problematic_track_paths: ['track-2.mp3'],
            };
          },
        };
      }
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            items: [
              { key: 'album-1', name: 'The Lamb Lies Down on Broadway', detail_loaded: false },
              { key: 'album-2', name: 'A Trick of the Tail', detail_loaded: false },
            ],
            initial_detail: {
              key: 'album-1',
              name: 'The Lamb Lies Down on Broadway',
              detail_loaded: true,
              tracks: [],
              repair_preview_rows: [],
              track_problem_rows: [{ path: 'track-1.mp3' }],
              problematic_track_paths: ['track-1.mp3'],
            },
          };
        },
      };
    },
  });

  await context.loadProblematicFiles(true);
  const rendersAfterSummary = calls.renders;
  const detail = await context.loadProblematicAlbumDetail('album-1');

  assert.equal(detail.detail_loaded, true);
  assert.deepEqual(requestedUrls, ['/utilities/problematic-files?limit=50']);
  assert.equal(calls.renders, rendersAfterSummary);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad, null);
  assert.equal(context.state.utility.problematicDiagnostics.summaryLoad.initialDetailKey, 'album-1');
  assert.equal(context.state.utility.problematicDiagnostics.summaryLoad.initialDetailMerged, true);

  context.state.utility.selectedProblematicKey = 'album-2';
  const secondDetail = await context.loadProblematicAlbumDetail('album-2');
  assert.equal(secondDetail.detail_loaded, true);
  assert.deepEqual(requestedUrls, [
    '/utilities/problematic-files?limit=50',
    '/utilities/problematic-files/detail?album_key=album-2',
  ]);
});

test('loadProblematicFiles rejects a JSON HTTP error without committing empty success state', async () => {
  const { context, calls } = loadHelper({
    async fetch() {
      return {
        ok: false,
        status: 503,
        clone() { return this; },
        async json() {
          return {
            error: 'Problematic-file projection is temporarily unavailable.',
            items: [],
          };
        },
      };
    },
  });

  await context.loadProblematicFiles(true);

  assert.equal(context.state.utility.problematicFiles.length, 0);
  assert.equal(context.state.utility.loaded, false);
  assert.equal(context.state.utility.loading, false);
  assert.equal(context.state.utility.loadPromise, null);
  assert.equal(calls.consoleErrors.length, 1);
  assert.match(String(calls.consoleErrors[0][1]?.message || ''), /temporarily unavailable/);
  assert.deepEqual(calls.toasts, [['Unable to load problematic files.', 'error', 3200]]);

  const summary = context.state.utility.problematicDiagnostics.summaryLoad;
  assert.equal(summary.itemCount, 0);
  assert.equal(summary.ok, false);
  assert.equal(summary.status, 503);
  assert.equal(summary.error, 'Problematic-file projection is temporarily unavailable.');
  assert.equal(summary.stateCommitMs, 0);
});

test('loadProblematicFiles rejects successful responses that violate the summary contract', async () => {
  const cases = [
    {
      payload: { ok: false, error: 'Projection rejected the request.', items: [] },
      error: /Projection rejected the request/,
    },
    {
      payload: { items: {} },
      error: /items array/,
    },
    {
      payload: { items: [null] },
      error: /items must be JSON objects/,
    },
    ...[
      true,
      1,
      'true',
      undefined,
      null,
    ].map((detailLoaded) => ({
      payload: {
        items: [{
          key: 'album-1',
          ...(detailLoaded === undefined ? {} : { detail_loaded: detailLoaded }),
        }],
      },
      error: /must be marked as not detail loaded/,
    })),
    {
      payload: {
        items: [{ key: 'album-1', detail_loaded: false }],
        initial_detail: { key: 'album-2' },
      },
      error: /key must match a summary item/,
    },
    {
      payload: {
        items: [{ key: 'album-1', detail_loaded: false }],
        initial_detail: {
          key: 'album-1',
          detail_loaded: true,
          tracks: [],
          repair_preview_rows: [],
          track_problem_rows: [],
        },
      },
      error: /problematic_track_paths array/,
    },
  ];

  for (const scenario of cases) {
    const { context, calls } = loadHelper({
      async fetch() {
        return {
          ok: true,
          status: 200,
          async json() {
            return scenario.payload;
          },
        };
      },
    });

    await context.loadProblematicFiles(true);

    assert.equal(context.state.utility.loaded, false);
    assert.equal(context.state.utility.problematicFiles.length, 0);
    assert.equal(context.state.utility.problematicDiagnostics.summaryLoad.ok, false);
    assert.equal(context.state.utility.problematicDiagnostics.summaryLoad.status, 200);
    assert.match(context.state.utility.problematicDiagnostics.summaryLoad.error, scenario.error);
    assert.equal(calls.consoleErrors.length, 1);
    assert.equal(calls.toasts.length, 1);
  }
});

test('loadProblematicFiles keeps malformed successful responses retryable and recovers later', async () => {
  let requestCount = 0;
  const { context, calls } = loadHelper({
    async fetch() {
      requestCount += 1;
      if (requestCount === 1) {
        return {
          ok: true,
          status: 200,
          async json() {
            throw new SyntaxError('Unexpected end of JSON input');
          },
        };
      }
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            items: [
              { key: 'album-1', name: 'Foxtrot', detail_loaded: false },
            ],
          };
        },
      };
    },
  });

  await context.loadProblematicFiles(true);

  assert.equal(context.state.utility.loaded, false);
  assert.equal(context.state.utility.loading, false);
  assert.equal(context.state.utility.loadPromise, null);
  assert.equal(context.state.utility.problematicFiles.length, 0);
  assert.equal(context.state.utility.problematicDiagnostics.summaryLoad.ok, false);
  assert.equal(context.state.utility.problematicDiagnostics.summaryLoad.status, 200);
  assert.match(context.state.utility.problematicDiagnostics.summaryLoad.error, /Unexpected end of JSON input/);
  assert.ok(context.state.utility.problematicDiagnostics.summaryLoad.parseMs > 0);
  assert.deepEqual(calls.toasts, [['Unable to load problematic files.', 'error', 3200]]);

  await context.loadProblematicFiles();

  assert.equal(requestCount, 2);
  assert.equal(context.state.utility.loaded, true);
  assert.equal(context.state.utility.loading, false);
  assert.equal(context.state.utility.loadPromise, null);
  assert.equal(context.state.utility.problematicFiles.length, 1);
  assert.equal(context.state.utility.problematicFiles[0].key, 'album-1');
  assert.equal(context.state.utility.problematicDiagnostics.summaryLoad.ok, true);
  assert.equal(context.state.utility.problematicDiagnostics.summaryLoad.status, 200);
  assert.equal(context.state.utility.problematicDiagnostics.summaryLoad.error, null);
  assert.equal(calls.consoleErrors.length, 1);
  assert.deepEqual(calls.toasts, [['Unable to load problematic files.', 'error', 3200]]);
});

test('loadProblematicAlbumDetail records first-detail diagnostics after the selected album rerenders', async () => {
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [
          { key: 'album-1', name: 'Selling England by the Pound', detail_loaded: false },
        ],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: 'album-1',
        problematicDiagnostics: {
          summaryLoad: null,
          detailLoads: {},
          lastDetailLoad: null,
        },
      },
    },
    async fetch() {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            key: 'album-1',
            name: 'Selling England by the Pound',
            detail_loaded: true,
            tracks: [],
            repair_preview_rows: [],
            track_problem_rows: [{ path: 'track-1.mp3' }],
            problematic_track_paths: ['track-1.mp3'],
          };
        },
      };
    },
  });

  const detail = await context.loadProblematicAlbumDetail('album-1');

  assert.equal(detail.key, 'album-1');
  assert.equal(detail.detail_loaded, true);
  assert.equal(calls.consoleErrors.length, 0);

  const recorded = context.state.utility.problematicDiagnostics.lastDetailLoad;
  assert.equal(recorded.albumKey, 'album-1');
  assert.equal(recorded.ok, true);
  assert.equal(recorded.status, 200);
  assert.equal(recorded.error, null);
  assert.equal(recorded.detailLoaded, true);
  assert.ok(recorded.requestMs >= 0);
  assert.ok(recorded.parseMs >= 0);
  assert.ok(recorded.stateCommitMs >= 0);
  assert.ok(recorded.renderMs >= 0);
  assert.ok(recorded.totalMs >= recorded.requestMs);
  assert.deepEqual(
    context.state.utility.problematicDiagnostics.detailLoads['album-1'],
    recorded,
  );
});

test('loadProblematicAlbumDetail recovers from malformed success on explicit user retry', async () => {
  let requestCount = 0;
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [
          { key: 'album-1', name: 'Nursery Cryme', detail_loaded: false },
        ],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: 'album-1',
        problematicDiagnostics: {
          summaryLoad: null,
          detailLoads: {},
          lastDetailLoad: null,
        },
      },
    },
    async fetch() {
      requestCount += 1;
      if (requestCount === 1) {
        return {
          ok: true,
          status: 200,
          async json() {
            throw new SyntaxError('Unexpected end of JSON detail');
          },
        };
      }
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            key: 'album-1',
            name: 'Nursery Cryme',
            detail_loaded: true,
            tracks: [],
            repair_preview_rows: [],
            track_problem_rows: [{ path: 'track-1.mp3' }],
            problematic_track_paths: ['track-1.mp3'],
          };
        },
      };
    },
  });

  const failedDetail = await context.loadProblematicAlbumDetail('album-1');

  assert.equal(failedDetail, null);
  assert.equal(context.state.utility.problematicFiles[0].detail_loaded, false);
  assert.equal(context.state.utility.detailLoadPromises['album-1'], undefined);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.detailLoaded, false);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.ok, false);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.status, 200);
  assert.match(context.state.utility.problematicDiagnostics.lastDetailLoad.error, /Unexpected end of JSON detail/);
  assert.ok(context.state.utility.problematicDiagnostics.lastDetailLoad.parseMs > 0);
  assert.equal(calls.consoleErrors.length, 1);
  assert.match(String(calls.consoleErrors[0][1]?.message || ''), /Unexpected end of JSON detail/);
  assert.deepEqual(calls.toasts, [['Unable to load the selected problematic album.', 'error', 3200]]);

  const recoveredDetail = await context.loadProblematicAlbumDetail('album-1', true);

  assert.equal(requestCount, 2);
  assert.equal(recoveredDetail.detail_loaded, true);
  assert.equal(context.state.utility.problematicFiles[0].detail_loaded, true);
  assert.equal(context.state.utility.detailLoadPromises['album-1'], undefined);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.detailLoaded, true);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.ok, true);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.status, 200);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.error, null);
  assert.equal(calls.consoleErrors.length, 1);
  assert.deepEqual(calls.toasts, [['Unable to load the selected problematic album.', 'error', 3200]]);
});

test('a listed entry the library no longer has is marked gone, with no error toast and no second request', async () => {
  let requestCount = 0;
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [{ key: 'loose-1', name: 'Loose Tracks', detail_loaded: false,
          loose_track_folder_path: 'Fixture Root/Fixture Folder', problem_reasons: ['Broken Files'] }],
        loaded: true, loading: false, loadPromise: null, detailLoadPromises: {}, selectedProblematicKey: 'loose-1',
        problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      },
    },
    async fetch() {
      requestCount += 1;
      return { ok: false, status: 404, async json() { return { ok: false, error: 'Problematic album not found.' }; } };
    },
  });

  assert.equal(await context.loadProblematicAlbumDetail('loose-1'), null);

  const [item] = context.state.utility.problematicFiles;
  assert.equal(item.detail_gone, true);
  assert.equal(item.detail_load_failed, true, 'a gone entry is a failed load whose cause is known');
  assert.deepEqual(item.problem_reasons, ['Broken Files']);
  assert.deepEqual(calls.toasts, []);
  assert.equal(calls.consoleErrors.length, 0);
  assert.equal(await context.loadProblematicAlbumDetail('loose-1'), null);
  assert.equal(requestCount, 1);
});

test('loadProblematicAlbumDetail rejects successful responses that violate the detail contract', async () => {
  const completeDetail = {
    key: 'album-1',
    detail_loaded: true,
    tracks: [],
    repair_preview_rows: [],
    track_problem_rows: [],
    problematic_track_paths: [],
  };
  const cases = [
    {
      payload: { ok: false, error: 'Detail projection rejected the request.' },
      error: /Detail projection rejected the request/,
    },
    {
      payload: null,
      error: /must be a JSON object/,
    },
    {
      payload: [],
      error: /must be a JSON object/,
    },
    {
      payload: { key: 'album-2', detail_loaded: true },
      error: /key does not match the requested album/,
    },
    {
      payload: { ...completeDetail, detail_loaded: false },
      error: /must be marked as detail loaded/,
    },
    ...[
      'tracks',
      'repair_preview_rows',
      'track_problem_rows',
      'problematic_track_paths',
    ].map((field) => ({
      payload: { ...completeDetail, [field]: null },
      error: new RegExp(`${field} array`),
    })),
  ];

  for (const scenario of cases) {
    const { context, calls } = loadHelper({
      state: {
        utility: {
          activeTab: 'problematic-files',
          problematicFiles: [{ key: 'album-1', detail_loaded: false }],
          loaded: true,
          loading: false,
          loadPromise: null,
          detailLoadPromises: {},
          selectedProblematicKey: 'album-1',
          problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
        },
      },
      async fetch() {
        return {
          ok: true,
          status: 200,
          async json() {
            return scenario.payload;
          },
        };
      },
    });

    assert.equal(await context.loadProblematicAlbumDetail('album-1'), null);
    assert.equal(context.state.utility.problematicFiles[0].detail_loaded, false);
    assert.equal(context.state.utility.detailLoadPromises['album-1'], undefined);
    assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.ok, false);
    assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.status, 200);
    assert.match(context.state.utility.problematicDiagnostics.lastDetailLoad.error, scenario.error);
    assert.equal(calls.consoleErrors.length, 1);
    assert.equal(calls.toasts.length, 1);
  }
});

test('only literal true suppresses a detail request for preexisting album state', async () => {
  for (const detailLoaded of [1, 'true', undefined, null]) {
    let requestCount = 0;
    const { context, calls } = loadHelper({
      state: {
        utility: {
          activeTab: 'problematic-files',
          problematicFiles: [{
            key: 'album-1',
            ...(detailLoaded === undefined ? {} : { detail_loaded: detailLoaded }),
          }],
          loaded: true,
          loading: false,
          loadPromise: null,
          detailLoadPromises: {},
          selectedProblematicKey: 'album-1',
          problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
        },
      },
      async fetch() {
        requestCount += 1;
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              key: 'album-1',
              detail_loaded: true,
              tracks: [],
              repair_preview_rows: [],
              track_problem_rows: [],
              problematic_track_paths: [],
            };
          },
        };
      },
    });

    const detail = await context.loadProblematicAlbumDetail('album-1');

    assert.equal(requestCount, 1);
    assert.equal(detail.detail_loaded, true);
    assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.ok, true);
    assert.equal(calls.consoleErrors.length, 0);
    assert.equal(calls.toasts.length, 0);
  }
});

test('forced same-key detail loads coalesce so reverse completion cannot overwrite fresh state', async () => {
  const deferredPayload = createDeferred();
  let requestCount = 0;
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [{ key: 'album-1', name: 'Trespass', detail_loaded: false }],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: 'album-1',
        problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      },
    },
    async fetch() {
      requestCount += 1;
      return {
        ok: true,
        status: 200,
        json() {
          return deferredPayload.promise;
        },
      };
    },
  });

  const firstLoad = context.loadProblematicAlbumDetail('album-1');
  await Promise.resolve();
  const forcedLoad = context.loadProblematicAlbumDetail('album-1', true);
  await Promise.resolve();

  assert.equal(requestCount, 1);
  deferredPayload.resolve({
    key: 'album-1',
    name: 'Trespass',
    detail_loaded: true,
    tracks: [],
    repair_preview_rows: [],
    track_problem_rows: [{ path: 'track-1.mp3' }],
    problematic_track_paths: ['track-1.mp3'],
  });
  const [firstDetail, forcedDetail] = await Promise.all([firstLoad, forcedLoad]);

  assert.equal(firstDetail.detail_loaded, true);
  assert.equal(forcedDetail.detail_loaded, true);
  assert.equal(context.state.utility.problematicFiles[0].detail_loaded, true);
  assert.equal(context.state.utility.detailLoadPromises['album-1'], undefined);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.ok, true);
  assert.equal(calls.consoleErrors.length, 0);
  assert.equal(calls.toasts.length, 0);
});

test('rapid A to B to A detail navigation launches a current A owner and hydrates the reselected album', async () => {
  const responses = [createDeferred(), createDeferred(), createDeferred()];
  const requestedUrls = [];
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [
          { key: 'album-a', name: 'Album A', detail_loaded: false },
          { key: 'album-b', name: 'Album B', detail_loaded: false },
        ],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: 'album-a',
        problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      },
    },
    async fetch(url) {
      const requestIndex = requestedUrls.length;
      requestedUrls.push(String(url));
      return {
        ok: true,
        status: 200,
        json() {
          return responses[requestIndex].promise;
        },
      };
    },
  });

  const obsoleteA = context.loadProblematicAlbumDetail('album-a');
  await Promise.resolve();
  context.state.utility.selectedProblematicKey = 'album-b';
  const obsoleteB = context.loadProblematicAlbumDetail('album-b');
  await Promise.resolve();
  context.state.utility.selectedProblematicKey = 'album-a';
  const currentA = context.loadProblematicAlbumDetail('album-a');
  await Promise.resolve();

  assert.deepEqual(requestedUrls, [
    '/utilities/problematic-files/detail?album_key=album-a',
    '/utilities/problematic-files/detail?album_key=album-b',
    '/utilities/problematic-files/detail?album_key=album-a',
  ]);

  responses[0].resolve({
    key: 'album-a', name: 'Obsolete Album A', detail_loaded: true,
    tracks: [], repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [],
  });
  responses[1].resolve({
    key: 'album-b', name: 'Obsolete Album B', detail_loaded: true,
    tracks: [], repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [],
  });
  responses[2].resolve({
    key: 'album-a', name: 'Current Album A', detail_loaded: true,
    tracks: [], repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [],
  });
  const [firstAResult, bResult, currentAResult] = await Promise.all([obsoleteA, obsoleteB, currentA]);

  assert.equal(firstAResult, null);
  assert.equal(bResult, null);
  assert.equal(currentAResult.name, 'Current Album A');
  assert.equal(context.state.utility.problematicFiles[0].name, 'Current Album A');
  assert.equal(context.state.utility.problematicFiles[0].detail_loaded, true);
  assert.equal(context.state.utility.detailLoadPromises['album-a'], undefined);
  assert.deepEqual(calls.toasts, []);
});

test('obsolete detail failure cannot poison a fresh same-key summary owner', async () => {
  const oldDetailPayload = createDeferred();
  const requestedUrls = [];
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [{
          key: 'album-1',
          name: 'Old summary owner',
          detail_loaded: false,
        }],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: 'album-1',
        problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      },
    },
    async fetch(url) {
      requestedUrls.push(String(url));
      if (String(url).startsWith('/utilities/problematic-files/detail?')) {
        return {
          ok: true,
          status: 200,
          json() {
            return oldDetailPayload.promise;
          },
        };
      }
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            items: [{
              key: 'album-1',
              name: 'Fresh summary owner',
              detail_loaded: false,
            }],
          };
        },
      };
    },
  });

  const obsoleteDetailLoad = context.loadProblematicAlbumDetail('album-1');
  await Promise.resolve();
  await context.loadProblematicFiles(true);

  assert.equal(context.state.utility.problematicFiles[0].name, 'Fresh summary owner');
  assert.equal(context.state.utility.detailLoadPromises['album-1'], undefined);

  oldDetailPayload.reject(new Error('Obsolete detail response failed.'));
  assert.equal(await obsoleteDetailLoad, null);

  assert.deepEqual(requestedUrls, [
    '/utilities/problematic-files/detail?album_key=album-1',
    '/utilities/problematic-files?limit=50',
  ]);
  assert.equal(context.state.utility.problematicFiles[0].name, 'Fresh summary owner');
  assert.equal(context.state.utility.problematicFiles[0].detail_loaded, false);
  assert.equal(context.state.utility.problematicFiles[0].detail_load_failed, undefined);
  assert.equal(context.state.utility.detailLoadPromises['album-1'], undefined);
  assert.equal(context.state.utility.problematicDiagnostics.lastDetailLoad.ok, false);
  assert.match(
    context.state.utility.problematicDiagnostics.lastDetailLoad.error,
    /Obsolete detail response failed/,
  );
  assert.deepEqual(calls.toasts, []);
});

test('failed detail load becomes terminal until explicit force re-selection retries once', async () => {
  let requestCount = 0;
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [{ key: 'album-1', name: 'Trespass', detail_loaded: false }],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: 'album-1',
        problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      },
    },
    async fetch() {
      requestCount += 1;
      return {
        ok: false,
        status: 503,
        async json() {
          return { error: 'Detail projection unavailable.' };
        },
      };
    },
  });

  await context.loadProblematicAlbumDetail('album-1');
  assert.equal(requestCount, 1);
  assert.equal(context.state.utility.problematicFiles[0].detail_load_failed, true);

  await context.loadProblematicAlbumDetail('album-1');
  assert.equal(requestCount, 1);

  await context.loadProblematicAlbumDetail('album-1', true);
  assert.equal(requestCount, 2);
  assert.equal(calls.toasts.length, 2);
});

test('optimistic detail hydration treats a not-yet-committed Postgres album as retryable', async () => {
  const { context, calls } = loadHelper({
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [{ key: 'album-new', name: 'New Album', detail_loaded: false }],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: 'album-new',
        problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      },
    },
    async fetch() {
      return {
        ok: false,
        status: 404,
        async json() {
          return { error: 'Problematic album not found.' };
        },
      };
    },
  });

  assert.equal(
    await context.loadProblematicAlbumDetail('album-new', true, { allowMissing: true }),
    null,
  );
  assert.equal(context.state.utility.problematicFiles[0].detail_load_failed, undefined);
  assert.deepEqual(calls.toasts, []);
});


function logEntryHarness({ allowed = true, activeTab = 'appearance', entryLoaded = false, mobileAllowed = true } = {}) {
  const events = [];
  const permission = { allowed };
  const { context } = loadHelper({
    window: { AlbumHavenCapabilities: { allowsUtilityTab: tab => tab === 'log-history' && permission.allowed } },
    state: { utility: { activeTab, logHistory: entryLoaded ? [{ id: 'existing' }] : [] } },
    isMobileClient: () => !mobileAllowed,
    mobileUtilityTabAllowed: () => mobileAllowed,
  });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'utility-loop-playback.js'), 'utf8'), context);
  context.openUtilityModal = options => events.push(['open', options.forceLoad]);
  context.getUtilityLogHistoryController = () => ({
    refreshNavigation: async () => { events.push(['navigation']); },
    selectEvent: async id => { events.push(['event', id]); return id; },
  });
  context.confirmBackgroundAppearanceLeave = () => { events.push(['confirm']); return true; };
  return { context, events, permission };
}

for (const activeTab of ['appearance', 'log-history']) {
  test(`denied failed-tag Log History entry does no navigation or data work from ${activeTab}`, async () => {
    const h = logEntryHarness({ allowed: false, activeTab });
    await h.context.openUtilityLogHistoryTab('owned-failure-event');
    assert.deepEqual(h.events, []);
    assert.equal(h.context.state.utility.activeTab, activeTab);
  });
}

test('allowed Log History entry preserves exact-event selection and one navigation refresh', async () => {
  const h = logEntryHarness();
  assert.equal(await h.context.openUtilityLogHistoryTab('owned-failure-event'), 'owned-failure-event');
  assert.equal(h.context.state.utility.activeTab, 'log-history');
  assert.deepEqual(h.events, [['confirm'], ['open', false], ['navigation'], ['event', 'owned-failure-event']]);
  h.events.length = 0;
  h.context.state.utility.logHistory = [{ id: 'existing' }];
  await h.context.openUtilityLogHistoryTab('another-event');
  assert.deepEqual(h.events, [['open', false], ['event', 'another-event']]);
});

test('allowed general Log History navigation retains its normal forced load without an event request', () => {
  const h = logEntryHarness();
  h.context.openUtilityLogHistoryTab();
  assert.deepEqual(h.events, [['confirm'], ['open', true]]);
});

test('Log History entry stops when the client tab owner rejects the transition', async () => {
  const h = logEntryHarness({ mobileAllowed: false });
  await h.context.openUtilityLogHistoryTab('owned-failure-event');
  assert.equal(h.context.state.utility.activeTab, 'appearance');
  assert.deepEqual(h.events, [['confirm']]);
});

for (const change of ['permission revoked', 'utility owner replaced']) {
  test(`deferred Log History navigation does not resume after ${change}`, async () => {
    const h = logEntryHarness();
    let deferred;
    h.context.confirmBackgroundAppearanceLeave = callback => { deferred = callback; return false; };
    h.context.openUtilityLogHistoryTab('owned-failure-event');
    assert.equal(typeof deferred, 'function');
    if (change === 'permission revoked') h.permission.allowed = false;
    else h.context.state.utility = { activeTab: 'appearance', logHistory: [] };
    await deferred();
    assert.deepEqual(h.events, []);
    assert.equal(h.context.state.utility.activeTab, 'appearance');
  });
}


test('Log History entry stops when its tab owner rejects a newly revoked transition', async () => {
  const h = logEntryHarness();
  const setTab = h.context.setUtilityActiveTab;
  h.context.setUtilityActiveTab = (...args) => {
    h.permission.allowed = false;
    return setTab(...args);
  };
  await h.context.openUtilityLogHistoryTab('owned-failure-event');
  assert.equal(h.context.state.utility.activeTab, 'appearance');
  assert.deepEqual(h.events, [['confirm']]);
});


for (const outcome of ['response', 'error']) {
  test(`invalidated problematic summary ${outcome} releases its owner and gives waiting callers one fresh read`, async () => {
    const oldResponse = createDeferred();
    const currentResponse = createDeferred();
    let requests = 0;
    const { context, calls } = loadHelper({
      fetch() {
        requests += 1;
        return requests === 1 ? oldResponse.promise : currentResponse.promise;
      },
    });
    const original = context.loadProblematicFiles(true);
    context.state.utility.problematicSummaryRequestToken += 1;
    context.state.utility.loaded = false;
    const navigation = context.loadProblematicFiles(true, { render: false });
    const concurrent = context.loadProblematicFiles(true, { render: false });
    if (outcome === 'error') oldResponse.reject(new Error('obsolete failed read'));
    else oldResponse.resolve({ ok: true, status: 200, json: async () => ({ items: [{ key: 'obsolete', name: 'Old', detail_loaded: false }] }) });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(await original, null);
    assert.equal(requests, 2, 'waiting navigation must fetch current data exactly once');
    assert.equal(context.state.utility.loading, true, 'fresh request retains loading ownership');
    assert.equal(context.state.utility.problematicFiles.length, 0, 'obsolete response never commits');
    currentResponse.resolve({ ok: true, status: 200, json: async () => ({ items: [{ key: 'restored', name: 'Restored album', detail_loaded: false }] }) });
    const results = await Promise.all([navigation, concurrent]);
    assert.deepEqual(calls.consoleErrors, [], 'valid fresh summary must not fail payload validation');
    assert.deepEqual(calls.toasts, []);
    for (const result of results) {
      assert.deepEqual(Array.from(result, item => item.key), ['restored']);
    }
    assert.equal(context.state.utility.loaded, true);
    assert.equal(context.state.utility.loading, false);
    assert.equal(context.state.utility.loadPromise, null);
    assert.equal(requests, 2);
  });
}

test('invalidated problematic summary finalizer never clears a newer promise owner', async () => {
  const response = createDeferred();
  const { context } = loadHelper({ fetch: () => response.promise });
  const original = context.loadProblematicFiles(true);
  const replacement = Promise.resolve(['replacement']);
  context.state.utility.problematicSummaryRequestToken += 1;
  context.state.utility.loadPromise = replacement;
  context.state.utility.loading = true;
  response.resolve({ ok: true, status: 200, json: async () => ({ items: [] }) });
  assert.equal(await original, null);
  assert.equal(context.state.utility.loadPromise, replacement);
  assert.equal(context.state.utility.loading, true);
});

for (const completion of ['fresh', 'selection-changed', 'failed']) {
  test(`status summary refresh keeps selected problem controls until detail is ${completion}`, async () => {
    const pendingDetail = createDeferred();
    let detailRequests = 0;
    const detail = { key: 'album-1', name: 'Fresh detail', detail_loaded: true,
      tracks: [], repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [] };
    const { context } = loadHelper({
      async fetch(url) {
        if (String(url).includes('/detail?')) {
          detailRequests += 1;
          return pendingDetail.promise;
        }
        return { ok: true, status: 200, async json() { return { items: [
          { key: 'album-1', name: 'New summary', detail_loaded: false },
          { key: 'album-2', name: 'Other album', detail_loaded: false },
        ] }; } };
      },
    });
    Object.assign(context.state.utility, {
      loaded: true, selectedProblematicKey: 'album-1',
      problematicFiles: [{ ...detail, name: 'Existing detail' }],
      problemExclusionSelections: { 'missing-year': true }, proposalSelections: {},
    });
    const refresh = context.loadProblematicFiles(true, { preserveSelectedDetail: true });
    for (let turn = 0; turn < 12; turn += 1) await Promise.resolve();
    assert.equal(context.state.utility.problematicFiles[0].detail_loaded, true,
      'background summary must not replace visible controls with a loading placeholder');
    assert.equal(detailRequests, 1, 'retained detail must still be refreshed');
    context.state.utility.proposalSelections['repair-artist'] = true;
    if (completion === 'selection-changed') context.state.utility.selectedProblematicKey = 'album-2';
    pendingDetail.resolve({ ok: completion !== 'failed', status: completion === 'failed' ? 500 : 200,
      async json() { return completion === 'failed' ? { error: 'Unavailable' } : detail; } });
    await refresh;
    assert.equal(context.state.utility.problemExclusionSelections['missing-year'], true);
    assert.equal(context.state.utility.proposalSelections['repair-artist'], true);
    const refreshed = context.state.utility.problematicFiles[0];
    if (completion === 'fresh') {
      assert.equal(refreshed.name, 'Fresh detail');
      assert.equal(refreshed.detail_loaded, true);
    } else {
      assert.equal(refreshed.detail_loaded, false, 'obsolete or failed detail must not remain usable');
      assert.equal(context.state.utility.selectedProblematicKey, completion === 'selection-changed' ? 'album-2' : 'album-1');
    }
  });
}

test('status summary refresh removes deleted selected albums without fetching obsolete detail', async () => {
  const requested = [];
  const { context } = loadHelper({ async fetch(url) {
    requested.push(url);
    return { ok: true, status: 200, async json() { return { items: [] }; } };
  } });
  Object.assign(context.state.utility, { loaded: true, selectedProblematicKey: 'removed',
    problematicFiles: [{ key: 'removed', detail_loaded: true }] });
  await context.loadProblematicFiles(true, { preserveSelectedDetail: true });
  assert.equal(context.state.utility.problematicFiles.length, 0);
  assert.deepEqual(requested, ['/utilities/problematic-files?limit=50']);
});

for (const answers of ['before', 'after']) {
  test(`a refresh answered ${answers} the save of its selected album is accepted asks nothing of that album (FTC-UTIL-PROBLEMS-007)`, async () => {
    const list = createDeferred();
    const requested = [];
    const errors = [];
    const { context, calls } = loadHelper({
      console: { ...console, info() {}, error: (...args) => errors.push(args.join(' ')) },
      async fetch(url) {
        requested.push(String(url));
        // The save has already changed the album on the server.
        if (String(url).includes('/detail?')) return { ok: false, status: 404, async json() { return { error: 'Problematic album not found.' }; } };
        return list.promise;
      },
    });
    const paths = ['Owner/Saved/01.flac'];
    Object.assign(context.state.utility, { loaded: true, activeTab: 'problematic-files', selectedProblematicKey: 'saved',
      problematicFiles: [{ key: 'kept', detail_loaded: false },
        { key: 'saved', track_paths: paths, problem_reasons: ['Missing cover art'], detail_loaded: true }],
      problematicMutation: { taskId: 'save', albumKey: 'saved' } });
    const acceptSave = () => {
      Object.assign(context.state.utility, { problematicMutation: null, selectedProblematicKey: '', problematicSelectionCleared: true,
        problematicFiles: context.state.utility.problematicFiles.filter((item) => item.key !== 'saved') });
      context.rememberSettledProblematicSave('saved', new Set(paths), null);
    };
    const refresh = context.loadProblematicFiles(true, { preserveSelectedDetail: true, keepUnchangedDetail: true });
    if (answers === 'after') acceptSave();
    list.resolve({ ok: true, status: 200, async json() { return { items: [{ key: 'kept', detail_loaded: false },
      { key: 'saved', track_paths: paths, problem_reasons: ['Missing cover art'], year: 1988, pending: true, detail_loaded: false }] }; } });
    await refresh;
    if (answers === 'before') {
      const listed = context.state.utility.problematicFiles.find((item) => item.key === 'saved');
      assert.equal(listed.detail_loaded, false, 'a save that fails leaves the changed row to be read again');
      assert.notEqual(listed.detail_load_failed, true);
      acceptSave();
    }
    assert.deepEqual(requested, ['/utilities/problematic-files?limit=50']);
    assert.deepEqual(Array.from(context.state.utility.problematicFiles, (item) => item.key), ['kept']);
    assert.deepEqual([errors, calls.toasts], [[], []]);
  });
}

for (const moment of ['is being saved', 'has just been saved']) {
test(`a detail read answered 404 while its album ${moment} reports no failure (FTC-UTIL-PROBLEMS-007)`, async () => {
  const detail = createDeferred();
  const errors = [];
  const { context, calls } = loadHelper({
    console: { ...console, info() {}, error: (...args) => errors.push(args.join(' ')) },
    fetch: async () => detail.promise,
  });
  Object.assign(context.state.utility, { loaded: true, selectedProblematicKey: 'saved',
    problematicFiles: [{ key: 'saved', detail_loaded: false }] });
  const read = context.loadProblematicAlbumDetail('saved', true);
  if (moment === 'is being saved') context.state.utility.problematicMutation = { taskId: 'save', albumKey: 'saved' };
  else {
    context.state.utility.problematicFiles = [];
    context.rememberSettledProblematicSave('saved', new Set(['Owner/Saved/01.flac']), null);
  }
  detail.resolve({ ok: false, status: 404, async json() { return { error: 'Problematic album not found.' }; } });
  assert.equal(await read, null);
  assert.notEqual(context.state.utility.problematicFiles[0]?.detail_load_failed, true);
  assert.deepEqual([errors, calls.toasts], [[], []]);
});
}

test('a refresh reads the kept detail of a selected album pinned past the page again (FTC-NON-ALBUM-014)', async () => {
  const requested = [];
  const { context } = loadHelper({ async fetch(url) {
    requested.push(url);
    if (String(url).includes('album_key=')) {
      return { ok: true, status: 200, async json() {
        return { key: 'z-later', name: 'Z Later', detail_loaded: true, tracks: [{ path: 'b.mp3' }],
          repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [] };
      } };
    }
    return { ok: true, status: 200, async json() {
      return { items: [{ key: 'a-first', name: 'A First', detail_loaded: false }], complete: false, has_more: true };
    } };
  } });
  Object.assign(context.state.utility, { loaded: true, selectedProblematicKey: 'z-later',
    problematicFiles: [{ key: 'z-later', name: 'Z Later', detail_loaded: true, tracks: [{ path: 'a.mp3' }, { path: 'b.mp3' }] }] });
  await context.loadProblematicFiles(true, { preserveSelectedDetail: true });
  assert.ok(requested.some((url) => String(url).includes("album_key=z-later")), 'the pinned detail is read again');
  const current = context.state.utility.problematicFiles.find((item) => item.key === 'z-later');
  assert.deepEqual(current.tracks.map((track) => track.path), ['b.mp3']);
});

for (const freshFirst of [true, false]) {
  test(`obsolete status refresh cannot discard fresh detail after A to B to A (fresh first: ${freshFirst})`, async () => {
    const oldA = createDeferred(), pendingB = createDeferred(), freshA = createDeferred();
    let requestsA = 0;
    const detail = (key, name) => ({ key, name, detail_loaded: true,
      tracks: [], repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [] });
    const response = body => ({ ok: true, status: 200, async json() { return body; } });
    const { context } = loadHelper({ async fetch(url) {
      if (String(url).includes('album_key=album-a')) return ++requestsA === 1 ? oldA.promise : freshA.promise;
      if (String(url).includes('album_key=album-b')) return pendingB.promise;
      return response({ items: [
        { key: 'album-a', detail_loaded: false }, { key: 'album-b', detail_loaded: false },
      ] });
    } });
    Object.assign(context.state.utility, { loaded: true, selectedProblematicKey: 'album-a',
      problematicFiles: [detail('album-a', 'Existing A')] });
    const refresh = context.loadProblematicFiles(true, { preserveSelectedDetail: true });
    for (let turn = 0; turn < 12; turn += 1) await Promise.resolve();
    assert.equal(requestsA, 1);
    context.state.utility.selectedProblematicKey = 'album-b';
    const loadB = context.loadProblematicAlbumDetail('album-b', true);
    await Promise.resolve();
    context.state.utility.selectedProblematicKey = 'album-a';
    const loadA = context.loadProblematicAlbumDetail('album-a', true);
    await Promise.resolve();
    if (freshFirst) {
      freshA.resolve(response(detail('album-a', 'Fresh A')));
      await loadA;
    }
    oldA.resolve(response(detail('album-a', 'Obsolete A')));
    await refresh;
    if (!freshFirst) {
      const pending = context.state.utility.problematicFiles.find(item => item.key === 'album-a');
      assert.equal(pending.detail_load_failed, false, 'obsolete failure must not replace the new pending request');
      freshA.resolve(response(detail('album-a', 'Fresh A')));
      await loadA;
    }
    pendingB.resolve(response(detail('album-b', 'Obsolete B')));
    await loadB;
    const current = context.state.utility.problematicFiles.find(item => item.key === 'album-a');
    assert.equal(current.name, 'Fresh A');
    assert.equal(current.detail_loaded, true);
  });
}

test('a pending Problematic Files response cannot rerender a different active tab', async () => {
  const responseReady = createDeferred();
  const { context, calls } = loadHelper({
    async fetch() {
      await responseReady.promise;
      return { ok: true, status: 200, async json() {
        return { items: [{ key: 'late-album', name: 'Late Album', detail_loaded: false }] };
      } };
    },
  });
  const pending = context.loadProblematicFiles(true);
  assert.equal(calls.renders, 1);
  context.state.utility.activeTab = 'loops';
  responseReady.resolve();
  await pending;
  assert.equal(context.state.utility.problematicFiles[0].key, 'late-album');
  assert.equal(context.state.utility.loaded, true);
  assert.equal(calls.renders, 1, 'late completion must not replace the active loop player DOM');
  await context.loadProblematicFiles();
  assert.equal(calls.renders, 1, 'cached background reads must not replace the active loop player DOM');
});

function createTargetNavigationHarness({ previewKeys = ['alpha', 'beta'], fullKeys = previewKeys, directKeys = [] } = {}) {
  const preview = createDeferred();
  const full = createDeferred();
  const requests = [];
  const trackLookups = [];
  const opens = [];
  const trackPath = (key) => `/synthetic/${key}/track.flac`;
  const summary = (key) => ({ key, name: key, detail_loaded: false,
    track_paths: [trackPath(key)], problematic_track_paths: [trackPath(key)] });
  const detail = (key) => ({ ...summary(key), detail_loaded: true,
    tracks: [{ path: trackPath(key), title: `${key} track` }],
    repair_preview_rows: [], track_problem_rows: [] });
  const response = (data, status = 200) => ({ ok: status === 200, status, json: async () => data });
  const { context, calls } = loadHelper({
    fetch(url) {
      const lookup = new URL(String(url), 'http://synthetic.test').searchParams.get('track_path');
      if (lookup) {
        // Album Details' direct track lookup; 404 unless the test opts in.
        trackLookups.push(lookup);
        const key = directKeys.find((candidate) => trackPath(candidate) === lookup);
        return Promise.resolve(key ? response(detail(key)) : response({ ok: false }, 404));
      }
      requests.push(String(url));
      if (String(url).endsWith('?limit=50')) return preview.promise;
      if (String(url).includes('/detail?')) {
        const key = new URL(String(url), 'http://synthetic.test').searchParams.get('album_key');
        return Promise.resolve(response(detail(key)));
      }
      return full.promise;
    },
    albumsShareTrackPath(album, paths) {
      return (album.track_paths || []).some((value) => paths.has(value));
    },
  });
  vm.runInContext(problematicTrackNavigationSource, context, { filename: listBuilderPath });
  context.setUtilityActiveTab = (tab) => { context.state.utility.activeTab = tab; };
  context.openUtilityModal = () => {
    const selected = context.state.utility.problematicFiles.find(
      (item) => item.key === context.state.utility.selectedProblematicKey,
    );
    opens.push({ key: selected?.key, loaded: selected?.detail_loaded,
      track: context.state.utility.focusedTrackPath });
  };
  const finishPreview = () => preview.resolve(response({ complete: false, items: previewKeys.map(summary) }));
  const finishFull = () => full.resolve(response({ items: fullKeys.map(summary) }));
  return { context, calls, requests, trackLookups, opens, preview, full, trackPath, summary, detail,
    response, finishPreview, finishFull };
}

const settleTargetNavigation = () => new Promise((resolve) => setImmediate(resolve));

test('track navigation opens hydrated preview target before full summary and keeps one detail request', async () => {
  const h = createTargetNavigationHarness();
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  h.finishPreview();
  try {
    await settleTargetNavigation();
    assert.deepEqual(h.opens, [{ key: 'beta', loaded: true, track: h.trackPath('beta') }]);
    assert.equal(h.context.state.utility.problematicFilesComplete, false);
    assert.equal(h.requests.filter((url) => url.includes('/detail?')).length, 1);
  } finally {
    h.finishFull();
    await navigation;
    await h.context.state.utility.completeLoadPromise;
  }
  assert.equal(h.requests.filter((url) => url.includes('/detail?')).length, 1,
    'same-summary continuation must not duplicate target hydration');
});

test('outside-page track opens its server-resolved album and remains pinned across a bounded refresh', async () => {
  const h = createTargetNavigationHarness({ previewKeys: ['alpha'], fullKeys: ['alpha', 'omega'], directKeys: ['omega'] });
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('omega'));
  try {
    await navigation;
    assert.deepEqual(h.trackLookups, [h.trackPath('omega')]);
    assert.deepEqual(h.opens, [{ key: 'omega', loaded: true, track: h.trackPath('omega') }]);
    assert.equal(h.requests.filter((url) => url.includes('/detail?')).length, 0);
    h.finishPreview();
    await settleTargetNavigation();
    assert.deepEqual(h.context.state.utility.problematicFiles.map((item) => item.key), ['alpha', 'omega'],
      'the bounded page must keep the opened album');
    assert.equal(h.context.state.utility.selectedProblematicKey, 'omega');
  } finally {
    h.finishPreview();
    h.finishFull();
    await h.context.state.utility.completeLoadPromise;
  }
  assert.deepEqual(h.context.state.utility.problematicFiles.map((item) => item.key), ['alpha', 'omega']);
  assert.equal(h.context.state.utility.pinnedProblematicKey, 'omega');
});

// The first page carries Artist rows from the whole alphabet beside its albums. An album opened by a song
// was measured against the page's last row, an Artist row after it, taken for gone and dropped.
test('a track-opened album past the first page stays open when that page ends in Artist rows', async () => {
  const h = createTargetNavigationHarness({ previewKeys: ['alpha'], fullKeys: ['alpha', 'omega'], directKeys: ['omega'] });
  const artistRow = { key: 'musicbrainz-artist:1', name: 'zulu', entity_kind: 'artist', detail_loaded: false };
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('omega'));
  try {
    await navigation;
    h.preview.resolve(h.response({ complete: false, has_more: true, items: [h.summary('alpha'), artistRow] }));
    await settleTargetNavigation();
    assert.deepEqual(h.context.state.utility.problematicFiles.map((item) => item.key),
      ['alpha', 'musicbrainz-artist:1', 'omega'], 'the page keeps the opened album');
    assert.equal(h.context.state.utility.selectedProblematicKey, 'omega');
    assert.equal(h.context.state.utility.pinnedProblematicKey, 'omega');
    const shown = h.context.state.utility.problematicFiles.find((item) => item.key === 'omega');
    assert.equal(shown.detail_loaded, true, 'its detail is the one opened');
  } finally {
    h.finishPreview();
    h.finishFull();
    await h.context.state.utility.completeLoadPromise;
  }
});

test('an album opened by a song that sorts inside the first page and is absent from it is gone', async () => {
  const h = createTargetNavigationHarness({ previewKeys: ['alpha', 'zeta'], fullKeys: ['alpha', 'zeta'], directKeys: ['omega'] });
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('omega'));
  try {
    await navigation;
    h.preview.resolve(h.response({ complete: false, has_more: true, items: [h.summary('alpha'), h.summary('zeta')] }));
    await settleTargetNavigation();
    assert.deepEqual(h.context.state.utility.problematicFiles.map((item) => item.key), ['alpha', 'zeta']);
    assert.equal(h.context.state.utility.pinnedProblematicKey, '');
  } finally {
    h.finishPreview();
    h.finishFull();
    await h.context.state.utility.completeLoadPromise;
  }
});

test('outside-page track without a direct server match never guesses an identity', async () => {
  const h = createTargetNavigationHarness({ previewKeys: ['alpha'], fullKeys: ['alpha', 'omega'] });
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('omega'));
  h.finishPreview();
  await navigation;
  assert.deepEqual(h.opens, []);
  assert.equal(h.requests.filter((url) => url.includes('/detail?')).length, 0);
  assert.equal(h.calls.toasts.at(-1)?.[0], 'This track is not currently listed in Problematic Files.');
  h.finishFull();
});

test('concurrent track navigation reuses the bounded summary and opens only the latest target', async () => {
  const h = createTargetNavigationHarness();
  const older = h.context.openUtilityModalForTrack(h.trackPath('alpha'));
  const newer = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  h.finishPreview();
  try {
    await settleTargetNavigation();
    assert.deepEqual(h.opens, [{ key: 'beta', loaded: true, track: h.trackPath('beta') }]);
    assert.deepEqual(h.requests.filter((url) => !url.includes('/detail?')), [
      '/utilities/problematic-files?limit=50',
    ]);
  } finally {
    h.finishFull();
    await Promise.all([older, newer]);
    await h.context.state.utility.completeLoadPromise;
  }
});

test('bounded navigation reports incomplete while more pages remain', async () => {
  const h = createTargetNavigationHarness();
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  h.finishPreview();
  try {
    await settleTargetNavigation();
    await settleTargetNavigation();
    assert.equal(h.context.state.utility.problematicFilesComplete, false);
    assert.deepEqual(h.opens, [{ key: 'beta', loaded: true, track: h.trackPath('beta') }]);
  } finally {
    h.finishFull();
    await navigation;
  }
});

for (const cancellation of ['close', 'navigate-away']) {
  test(`${cancellation} before preview arrives prevents delayed track navigation from opening`, async () => {
    const h = createTargetNavigationHarness();
    const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
    h.context.state.utility.problematicNavigationToken += 1;
    h.context.state.utility.problematicNavigationActiveToken = 0;
    if (cancellation === 'navigate-away') h.context.state.utility.activeTab = 'loops';
    h.finishPreview();
    await settleTargetNavigation();
    h.finishFull();
    await navigation;
    assert.deepEqual(h.opens, []);
    assert.equal(h.requests.filter((url) => url.includes('/detail?')).length, 0);
  });
}

for (const terminal of ['error', 'superseded']) {
  test(`initial summary ${terminal} settles track navigation without opening stale content`, async () => {
    const h = createTargetNavigationHarness();
    let settled = false;
    const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta')).finally(() => { settled = true; });
    // The direct track lookup misses first; supersede the summary load it then starts.
    await settleTargetNavigation();
    assert.deepEqual(h.trackLookups, [h.trackPath('beta')]);
    if (terminal === 'superseded') h.context.state.utility.problematicSummaryRequestToken += 1;
    h.preview.resolve(terminal === 'error'
      ? h.response({ error: 'Synthetic preview failure' }, 503)
      : h.response({ complete: false, items: [h.summary('beta')] }));
    await settleTargetNavigation();
    assert.equal(settled, true, 'failed or obsolete initial readiness must never hang');
    await navigation;
    assert.deepEqual(h.opens, []);
    assert.equal(h.context.state.utility.loading, false);
  });
}

test('pending tag save settles before preview navigation uses refreshed canonical identity', async () => {
  const h = createTargetNavigationHarness();
  const save = createDeferred();
  h.context.state.utility.pendingProblematicSaveTasks = {
    edit: { promise: save.promise, trackPaths: [h.trackPath('beta')] },
  };
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  await settleTargetNavigation();
  assert.deepEqual(h.requests, [], 'do not read canonical summary before the owning save settles');
  save.resolve();
  await settleTargetNavigation();
  h.finishPreview();
  try {
    await settleTargetNavigation();
    assert.deepEqual(h.opens, [{ key: 'beta', loaded: true, track: h.trackPath('beta') }]);
  } finally {
    h.finishFull();
    await navigation;
    await h.context.state.utility.completeLoadPromise;
  }
});

// FTC-TAGS-020 (12-13, runs 49075972246 and 49076496242): a track moved by a split is opened from its new
// album while the save runs. The save's own refresh reads the list right after the commit, while the index
// still serves the source album's row from before the move (`pending`, still listing the moved track).
test('a list read before the index evaluated a split keeps the moved track on its opened album', async () => {
  const h = createTargetNavigationHarness();
  const moved = '/synthetic/source/moved.flac';
  const remaining = '/synthetic/source/remaining.flac';
  const source = { key: 'source', name: 'Source', detail_loaded: false,
    track_paths: [moved, remaining], problematic_track_paths: [moved, remaining] };
  const split = { key: 'source5', name: 'Source5', detail_loaded: false,
    track_paths: [moved], problematic_track_paths: [moved] };
  const save = createDeferred();
  h.context.fetch = async (url) => {
    h.requests.push(String(url));
    const key = new URL(String(url), 'http://synthetic.test').searchParams.get('album_key');
    if (key) {
      return h.response({ ...(key === split.key ? split : source), detail_loaded: true,
        tracks: [{ path: moved, title: 'Moved' }], repair_preview_rows: [], track_problem_rows: [] });
    }
    // The row the save changed, as the index held it before evaluating the change.
    return h.response({ complete: true, has_more: false, items: [{ ...source, pending: true }] });
  };
  Object.assign(h.context.state.utility, {
    loaded: true,
    problematicFilesComplete: true,
    problematicFiles: [source],
    pendingProblematicSaveTasks: {
      edit: { promise: save.promise, acceptedPromise: Promise.resolve(), trackPaths: [moved], optimisticAlbums: [split] },
    },
  });

  const navigation = h.context.openUtilityModalForTrack(moved);
  assert.equal(h.context.state.utility.selectedProblematicKey, split.key);
  // The save completed: its refresh commits the read.
  await h.context.loadProblematicFiles(true, { render: false });
  assert.equal(h.context.state.utility.selectedProblematicKey, split.key);
  assert.ok(h.context.state.utility.problematicFiles.some((item) => item.key === split.key),
    'a read from before the save evaluated cannot drop the album the save moved the track to');
  save.resolve();
  await navigation;

  assert.equal(h.context.state.utility.selectedProblematicKey, split.key,
    'the pending row of the source album does not take the moved track back');
  assert.ok(h.opens.every((open) => open.key === split.key), JSON.stringify(h.opens));
});

test('full summary continuation retains an in-flight target detail when summary content is unchanged', async () => {
  const h = createTargetNavigationHarness();
  const detailResponse = createDeferred();
  const fetch = h.context.fetch;
  h.context.fetch = (url) => {
    if (String(url).includes('/detail?album_key')) {
      h.requests.push(String(url));
      return detailResponse.promise;
    }
    return fetch(url);
  };
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  h.finishPreview();
  try {
    await settleTargetNavigation();
    assert.equal(h.requests.filter((url) => url.includes('/detail?')).length, 1,
      'target detail must start while complete summary is outstanding');
    h.finishFull();
    await settleTargetNavigation();
    assert.equal(h.requests.filter((url) => url.includes('/detail?')).length, 1);
  } finally {
    h.finishFull();
    detailResponse.resolve(h.response(h.detail('beta')));
    await navigation;
    await h.context.state.utility.completeLoadPromise;
  }
  assert.deepEqual(h.opens, [{ key: 'beta', loaded: true, track: h.trackPath('beta') }]);
});

test('track navigation survives an in-flight summary refresh that retains its target', async () => {
  const h = createTargetNavigationHarness({
    previewKeys: ['alpha'],
    fullKeys: ['alpha', 'beta'],
  });
  const firstDetail = createDeferred();
  const fetch = h.context.fetch;
  let detailRequests = 0;
  h.context.fetch = (url) => {
    if (String(url).includes('/detail?album_key')) {
      h.requests.push(String(url));
      detailRequests += 1;
      if (detailRequests === 1) return firstDetail.promise;
    }
    return fetch(url);
  };
  h.context.state.utility.problematicFiles = [h.summary('beta')];
  h.context.state.utility.loaded = true;
  h.context.state.utility.problematicFilesComplete = true;

  const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  await settleTargetNavigation();
  assert.equal(detailRequests, 1, 'navigation starts from the previously loaded target');

  const refresh = h.context.loadProblematicFiles(true, { render: false });
  firstDetail.resolve(h.response(h.detail('beta')));
  await settleTargetNavigation();
  h.finishPreview();
  await settleTargetNavigation();
  h.finishFull();
  await refresh;
  await navigation;
  await h.context.state.utility.completeLoadPromise;

  assert.deepEqual(h.opens, [{ key: 'beta', loaded: true, track: h.trackPath('beta') }]);
});

test('track navigation retries detail superseded by a completed summary refresh', async () => {
  const h = createTargetNavigationHarness();
  const firstDetail = createDeferred();
  const fetch = h.context.fetch;
  let detailRequests = 0;
  h.context.fetch = (url) => {
    if (String(url).includes('/detail?album_key')) {
      h.requests.push(String(url));
      detailRequests += 1;
      if (detailRequests === 1) return firstDetail.promise;
    }
    return fetch(url);
  };
  h.context.state.utility.problematicFiles = [h.summary('beta')];
  h.context.state.utility.loaded = true;
  h.context.state.utility.problematicFilesComplete = true;

  const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  await settleTargetNavigation();
  assert.equal(detailRequests, 1, 'navigation starts from the previously loaded target');

  const refresh = h.context.loadProblematicFiles(true, { render: false });
  h.finishPreview();
  h.finishFull();
  await refresh;
  assert.equal(h.context.state.utility.completeLoadPromise, null,
    'the summary refresh completes before the superseded detail response');

  firstDetail.resolve(h.response(h.detail('beta')));
  await navigation;

  assert.equal(detailRequests, 1,
    'the bounded refresh retains the owned target instead of forcing duplicate hydration');
  assert.deepEqual(h.opens, [{ key: 'beta', loaded: true, track: h.trackPath('beta') }]);
});

test('track navigation keeps the selected detail while a bounded refresh omits it', async () => {
  const h = createTargetNavigationHarness({
    previewKeys: ['alpha'],
    fullKeys: ['alpha', 'beta'],
  });
  const firstDetail = createDeferred();
  const fetch = h.context.fetch;
  let detailRequests = 0;
  h.context.fetch = (url) => {
    if (String(url).includes('/detail?album_key')) {
      h.requests.push(String(url));
      detailRequests += 1;
      if (detailRequests === 1) return firstDetail.promise;
    }
    return fetch(url);
  };
  h.context.state.utility.problematicFiles = [h.summary('beta')];
  h.context.state.utility.loaded = true;
  h.context.state.utility.problematicFilesComplete = true;

  const refresh = h.context.loadProblematicFiles(true, { render: false });
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  await settleTargetNavigation();
  assert.equal(detailRequests, 1, 'navigation hydrates the target from the prior summary');

  h.finishPreview();
  await settleTargetNavigation();
  firstDetail.resolve(h.response(h.detail('beta')));
  await settleTargetNavigation();

  assert.deepEqual(h.opens, [{ key: 'beta', loaded: true, track: h.trackPath('beta') }],
    'navigation must not fall back to the first bounded item while selected detail ownership settles');

  h.finishFull();
  await refresh;
  await navigation;

  assert.equal(detailRequests, 1,
    'the bounded refresh must not invalidate an unchanged selected detail');
  assert.deepEqual(h.opens, [{ key: 'beta', loaded: true, track: h.trackPath('beta') }]);
});

test('mutation invalidation during preview-derived detail cannot open obsolete selected content', async () => {
  const h = createTargetNavigationHarness();
  const detailResponse = createDeferred();
  const fetch = h.context.fetch;
  h.context.fetch = (url) => {
    if (String(url).includes('/detail?album_key')) {
      h.requests.push(String(url));
      return detailResponse.promise;
    }
    return fetch(url);
  };
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  h.finishPreview();
  await settleTargetNavigation();
  // Same invalidation contract used when a problem-exclusion mutation completes.
  h.context.state.utility.problematicSummaryRequestToken += 1;
  h.context.state.utility.loaded = false;
  detailResponse.resolve(h.response(h.detail('beta')));
  h.finishFull();
  await navigation;
  await h.context.state.utility.completeLoadPromise;
  assert.deepEqual(h.opens, [], 'invalidated preview cannot authorize a later modal open');
  assert.equal(h.context.state.utility.loaded, false);
});

test('actual closeUtilityModal cancels navigation waiting for initial summary readiness', async () => {
  const h = createTargetNavigationHarness();
  const overlay = { hidden: false };
  h.context.getUtilityModalElements = () => ({ overlay });
  h.context.document = {
    body: { classList: { remove() {} } },
    getElementById() { return { hidden: true }; },
    querySelectorAll() { return []; },
  };
  const navigation = h.context.openUtilityModalForTrack(h.trackPath('beta'));
  const owner = h.context.state.utility.problematicNavigationToken;
  h.context.closeUtilityModal();
  assert.equal(overlay.hidden, true);
  assert.notEqual(h.context.state.utility.problematicNavigationToken, owner);
  h.finishPreview();
  await settleTargetNavigation();
  h.finishFull();
  await navigation;
  await h.context.state.utility.completeLoadPromise;
  assert.deepEqual(h.opens, []);
  assert.equal(h.requests.filter((url) => url.includes('/detail?')).length, 0);
});

test('Settings keeps its body hidden until the requested section renders (no Problematic Files flash)', () => {
  const attributes = new Map([['data-active-tab', 'problematic-files']]);
  const overlay = {
    hidden: true,
    getAttribute: (name) => (attributes.has(name) ? attributes.get(name) : null),
    toggleAttribute: (name, force) => { if (force) attributes.set(name, ''); else attributes.delete(name); },
  };
  const { context } = loadHelper({
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return { hidden: true, classList: { remove() {} } }; },
      querySelectorAll() { return []; },
    },
    getUtilityModalElements() { return { overlay }; },
    scheduleBrowserAnimationFrame() { return 1; },
    renderUtilityModalContent() {},
  });
  context.state.utility.activeTab = 'appearance';
  context.openUtilityModal({ forceLoad: false });
  assert.equal(overlay.hidden, false, 'the shell still paints first');
  assert.equal(attributes.has('data-utility-tab-pending'), true, 'the stale section is not shown');

  attributes.set('data-active-tab', 'appearance');
  context.closeUtilityModal();
  context.openUtilityModal({ forceLoad: false });
  assert.equal(attributes.has('data-utility-tab-pending'), false, 'reopening the same section shows it at once');

  // FTC-TAGS-020 (run 46225873887): Problematic Files reopened for another album first painted the previous
  // search's album until its after-paint render.
  attributes.set('data-active-tab', 'problematic-files');
  context.state.utility.activeTab = 'problematic-files';
  context.state.utility.selectedProblematicKey = 'ddt::studio4';
  context.state.utility.searchQuery = 'studio4';
  attributes.set('data-rendered-problematic-view', context.renderedProblematicViewKey());
  context.closeUtilityModal();
  context.state.utility.selectedProblematicKey = 'ddt::studio5';
  context.openUtilityModal({ resetSearch: true, resetSelection: false, forceLoad: false });
  assert.equal(attributes.has('data-utility-tab-pending'), true, 'the previous album is not shown');

  attributes.delete('data-utility-tab-pending');
  attributes.set('data-rendered-problematic-view', context.renderedProblematicViewKey());
  context.closeUtilityModal();
  context.openUtilityModal({ resetSearch: true, resetSelection: false, forceLoad: false });
  assert.equal(attributes.has('data-utility-tab-pending'), false, 'reopening the same album shows it at once');

  const runtime = require('node:path').join(__dirname, '../../../music_app');
  const fs = require('node:fs');
  assert.match(fs.readFileSync(require('node:path').join(runtime, 'static/js/runtime/utility-renderers-and-actions.js'), 'utf8'),
    /setAttribute\('data-active-tab', activeTab\);\s*els\.overlay\?\.removeAttribute\?\.\('data-utility-tab-pending'\)/);
  assert.match(fs.readFileSync(require('node:path').join(runtime, 'static/css/runtime/utilities.css'), 'utf8'),
    /#utility-modal\[data-utility-tab-pending\] \.utility-modal-body \{ visibility: hidden; \}/);
});

test('a mutation refresh may remove its selected stale bounded identity', async () => {
  const item = (key, detailLoaded = false) => ({ key, name: key, detail_loaded: detailLoaded });
  const { context } = loadHelper({
    async fetch() {
      return { ok: true, async json() { return { complete: false, has_more: true, items: [item('survivor')] }; } };
    },
    renderUtilityModalContent() {},
  });
  Object.assign(context.state.utility, {
    loaded: true,
    problematicFilesComplete: true,
    problematicFiles: [item('stale', true), item('survivor', true)],
    selectedProblematicKey: 'stale',
    problematicMutation: { albumKey: 'stale' },
  });

  await context.loadProblematicFiles(true, { preserveSelectedDetail: true });

  assert.deepEqual(Array.from(context.state.utility.problematicFiles, (album) => album.key), ['survivor']);
});

test('a forced refresh keeps the prior list on screen until the bounded replacement arrives', async () => {
  const renderedLengths = [];
  const item = (key) => ({ key, name: key, detail_loaded: false });
  const response = (payload) => ({ ok: true, status: 200, async json() { return payload; } });
  const { context } = loadHelper({
    async fetch(url) {
      return response({ complete: false, has_more: true, next_offset: 50, items: [item('first')] });
    },
    renderUtilityModalContent() {
      renderedLengths.push(context.state.utility.problematicFiles.length);
    },
  });
  Object.assign(context.state.utility, {
    loaded: true,
    problematicFilesComplete: true,
    problematicFiles: [item('first'), item('second'), item('third')],
  });

  await context.loadProblematicFiles(true, { preserveSelectedDetail: true });
  assert.equal(context.state.utility.problematicFilesComplete, false);

  assert.deepEqual(renderedLengths, [3, 1], 'the old list paints first, then the bounded replacement');
});

test('a track-opened album that no longer lists the track is not kept on a bounded page (FTC-TAGS-020)', async () => {
  // Restore 3: Problematic Files opened the restored track on the merged-away suffix album from a list read
  // during the save. Its detail listed no tracks, yet the bounded page kept it pinned until the complete
  // list arrived, so the album the merge removed still showed in the list.
  const trackPath = 'D:/Music/DDT/Studio/03.mp3';
  const completeList = new Promise(() => {});
  const { context } = loadHelper({
    async fetch(url) {
      if (!String(url).endsWith('?limit=50')) return completeList;
      return {
        ok: true,
        status: 200,
        async json() {
          return { complete: false, has_more: true, items: [
            { key: 'source', name: 'Studio', track_paths: [trackPath], detail_loaded: false },
          ] };
        },
      };
    },
  });
  Object.assign(context.state.utility, {
    activeTab: 'problematic-files',
    loaded: true,
    problematicFilesComplete: false,
    selectedProblematicKey: 'merged-suffix',
    focusedTrackPath: trackPath,
    problematicFiles: [
      { key: 'merged-suffix', name: 'Studio3', track_paths: [], tracks: [], detail_loaded: true },
      { key: 'source', name: 'Studio', track_paths: [trackPath], detail_loaded: false },
    ],
  });

  void context.loadProblematicFiles(true, { render: false });
  await context.state.utility.initialLoadPromise;

  assert.deepEqual(Array.from(context.state.utility.problematicFiles, (item) => item.key), ['source']);
});

// FTC-UTIL-PROBLEMS-016: under filters, the list already shows every matching loaded row, so a later filter page
// can add no row and the list stays at its end. Its render asked for the next page while that page was still in
// flight and was ignored, so "Loading more results…" never cleared. The render now follows the page's settling.
test('a filter page that adds no shown row still lets the list at its end ask for the next page', async () => {
  const page = (cursor, next) => ({ has_more: Boolean(next), next_cursor: next, items: [{ key: `match-${cursor}` }] });
  const answers = [page(0, '1'), page(1, '2'), page(2, '')];
  const { context, requested, runTimers } = loadSearchHelper(answers[0]);
  context.state.utility.selectedProblemFilters = ['Missing year'];
  context.scheduleProblematicServerSearch();
  await runTimers();
  let pending = null;
  context.fetch = async (url) => {
    requested.push(String(url));
    const body = answers[requested.length - 1];
    return { ok: true, status: 200, async json() { return body; } };
  };
  // The list is at its end: every render asks for the next page, as its near-end check does.
  context.renderProblematicFilesTab = () => { pending = context.loadNextProblematicServerSearchPage(); };

  await context.loadNextProblematicServerSearchPage();
  while (pending) { const current = pending; pending = null; await current; }

  assert.deepEqual(requested, [
    '/utilities/problematic-files?limit=50&reason=Missing+year',
    '/utilities/problematic-files?limit=50&reason=Missing+year&cursor=1',
    '/utilities/problematic-files?limit=50&reason=Missing+year&cursor=2',
  ]);
  assert.equal(context.state.utility.problematicServerSearchHasMore, false);
});

test('a background refresh keeps the open detail whose album row did not change, and reads a changed one again (owner, 12-08)', async () => {
  // Sandbox1: every inventory change elsewhere (four a second) read the open album's detail again, so the
  // Duplicate files detail of one album reloaded constantly. Only the album's own changed row may reload it.
  const requested = [];
  let rowName = 'Прекрасная Любовь';
  const { context } = loadHelper({ async fetch(url) {
    requested.push(String(url));
    if (String(url).includes('album_key=')) {
      return { ok: true, status: 200, async json() {
        return { key: 'love', name: rowName, detail_loaded: true, tracks: [],
          repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [] };
      } };
    }
    return { ok: true, status: 200, async json() {
      return { items: [{ key: 'other', name: 'Other', detail_loaded: false },
        { key: 'love', name: rowName, problem_reasons: ['Duplicate files'], detail_loaded: false }] };
    } };
  } });
  Object.assign(context.state.utility, { loaded: true, selectedProblematicKey: 'love',
    problematicFiles: [{ key: 'love', name: rowName, problem_reasons: ['Duplicate files'], detail_loaded: true }] });
  const background = { preserveSelectedDetail: true, keepUnchangedDetail: true };
  await context.loadProblematicFiles(true, background); // the first refresh records the rows it read
  const detailReads = () => requested.filter((url) => url.includes('album_key=')).length;
  const afterFirst = detailReads();
  for (let change = 0; change < 5; change += 1) await context.loadProblematicFiles(true, background);
  assert.equal(detailReads(), afterFirst, 'an unchanged album row must not read its open detail again');
  assert.equal(context.state.utility.problematicFiles.find((item) => item.key === 'love').detail_loaded, true,
    'the open detail stays shown');
  rowName = 'Прекрасная Любовь (renamed)';
  await context.loadProblematicFiles(true, background);
  assert.equal(detailReads(), afterFirst + 1, "the album's own changed row reads its detail again");
});

test('an assigned artist leaves the list although a background refresh was reading it (FTC-MBID-003)', async () => {
  const answers = [];
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: false } }; },
    fetch() { return new Promise((resolve) => { answers.push(resolve); }); },
  });
  const settle = () => new Promise((resolve) => { setImmediate(resolve); });
  const album = { key: 'other', name: 'Other', problem_reasons: ['Missing year'], detail_loaded: false };
  const artist = { key: 'musicbrainz-artist:6', name: 'Invented Artist', problem_reasons: ['MBID: Not found'], detail_loaded: false };
  const answer = async (items) => {
    answers.shift()({ ok: true, status: 200, async json() { return { complete: true, has_more: false, items }; } });
    await settle();
  };
  const listed = () => [...context.state.utility.problematicFiles, ...context.state.utility.problematicArtistItems]
    .map((item) => item.key).join();
  Object.assign(context.state.utility, { loaded: true, problematicFiles: [album], problematicArtistItems: [artist],
    problematicArtistHasMore: false });

  const background = context.loadProblematicFiles(true, { preserveSelectedDetail: true, keepUnchangedDetail: true });
  await settle();
  const asked = context.loadProblematicFiles(true); // the assignment is saved; its own refresh
  await settle();
  assert.equal(answers.length, 1, 'one list is read at a time');
  await answer([{ ...album }, { ...artist }]);
  await background;
  assert.equal(answers.length, 1, 'the list is read again after the assignment');
  await answer([{ ...album }]);
  await asked;
  assert.equal(listed(), album.key);
});

test('a reload keeps a settled save over its album\'s pending index row until a read shows the album evaluated (FTC-UTIL-PROBLEMS-017)', async () => {
  const pages = [];
  const json = (body) => ({ ok: true, status: 200, async json() { return body; } });
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: false } }; },
    async fetch() { return json(pages.shift()); },
  });
  const paths = ['Owner/Fix 11/01.flac'];
  const before = { key: 'fix-11', name: 'Fix 11', track_paths: paths, detail_loaded: false,
    problem_reasons: ['Missing year', 'Missing cover art'] };
  const answer = { key: 'fix-11::year::2001', name: 'Fix 11', track_paths: paths, detail_loaded: false,
    problem_reasons: ['Missing cover art'] };
  const other = { key: 'other', name: 'Other', track_paths: ['Owner/Other/01.flac'], detail_loaded: false,
    problem_reasons: ['Missing year'] };
  const listed = () => JSON.parse(JSON.stringify(
    context.state.utility.problematicFiles.map((item) => [item.key, item.problem_reasons])));
  context.rememberSettledProblematicSave('fix-11', new Set(paths), answer);

  // The index had not evaluated the save yet: its row is the one from before the save.
  pages.push({ complete: true, has_more: false, items: [{ ...before, pending: true }, other] });
  await context.loadProblematicFiles(true, { render: false });
  assert.deepEqual(listed(), [[answer.key, answer.problem_reasons], [other.key, other.problem_reasons]],
    'the save\'s answer stays in place of the pending row');

  // The index evaluated the album: its row is the server's from now on.
  const evaluated = { ...answer, problem_reasons: ['Missing cover art', 'Low bitrate'] };
  pages.push({ complete: true, has_more: false, items: [evaluated, other] });
  await context.loadProblematicFiles(true, { render: false });
  assert.deepEqual(listed(), [[evaluated.key, evaluated.problem_reasons], [other.key, other.problem_reasons]]);
  assert.equal(context.state.utility.problematicSettledSaves.length, 0, 'the evaluated save is no longer kept');
});

test('a save whose album left the list stays gone while the index still serves its pending row', async () => {
  const pages = [];
  const json = (body) => ({ ok: true, status: 200, async json() { return body; } });
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: false } }; },
    async fetch() { return json(pages.shift()); },
  });
  const paths = ['Owner/Fixed/01.flac'];
  context.rememberSettledProblematicSave('fixed', new Set(paths), null);
  pages.push({ complete: true, has_more: false, items: [
    { key: 'fixed', name: 'Fixed', track_paths: paths, detail_loaded: false, problem_reasons: ['Missing year'], pending: true },
  ] });
  await context.loadProblematicFiles(true, { render: false });
  assert.equal(context.state.utility.problematicFiles.length, 0, 'the fixed album does not come back');
  // A complete read without the album shows it evaluated.
  pages.push({ complete: true, has_more: false, items: [] });
  await context.loadProblematicFiles(true, { render: false });
  assert.equal(context.state.utility.problematicSettledSaves.length, 0);
});

// FTC-UTIL-PROBLEMS-010 (run 51153258270): three albums answered as "Files missing" never showed under that
// filter. Every order of a live refresh (the summary load) and the filter's server query must end with the
// rows listed and drawn, and with no query left pending while nothing is in flight to answer it.
const OWNED_MISSING = ['missing-a', 'missing-b', 'missing-c'].map((key) => ({
  key, name: `PF Missing Album ${key}`, album_artist: 'PF Missing Artist', problem_reasons: ['Files missing'],
  detail_loaded: false,
}));
const SHOWN_PAGE = Array.from({ length: 100 }, (_value, index) => ({
  key: `shown-${String(index).padStart(3, '0')}`, name: `Shown ${index}`, problem_reasons: ['Missing year'],
  detail_loaded: false,
}));

function loadOrderHelper() {
  const timers = [];
  const summaries = [];
  const searches = [];
  const draws = [];
  const json = (body) => ({ ok: true, status: 200, async json() { return body; } });
  const { context } = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: false } }; },
    scheduleBrowserTimeout(callback) { timers.push(callback); return timers.length; },
    clearBrowserTimeout(id) { timers[id - 1] = null; },
    fetch(url) {
      const target = new URL(String(url), 'http://album-haven.test');
      if (target.pathname !== '/utilities/problematic-files') return Promise.resolve(json({}));
      if (target.searchParams.has('q') || target.searchParams.has('reason')) {
        const answer = createDeferred();
        searches.push({ url: String(url), ...answer });
        return answer.promise;
      }
      if (target.searchParams.has('cursor') || target.searchParams.has('artists')) {
        return Promise.resolve(json({ complete: true, has_more: false, items: [] }));
      }
      const answer = createDeferred();
      summaries.push({ url: String(url), ...answer });
      return answer.promise;
    },
  });
  vm.runInContext(listBuilderSource.slice(
    listBuilderSource.indexOf('function normalizeProblemFilterReason('),
    listBuilderSource.indexOf('function getProblematicAlbumIssueLabel('),
  ), context, { filename: listBuilderPath });
  const listed = () => Array.from(context.getFilteredProblematicAlbums(), (item) => item.key);
  context.renderProblematicFilesTab = () => { draws.push(listed()); };
  context.renderUtilityModalContent = () => { draws.push(listed()); };
  Object.assign(context.state.utility, {
    loaded: true, problematicFilesComplete: false, problematicHasMore: true, problematicSummaryRequestToken: 3,
    problematicFiles: SHOWN_PAGE.map((item) => ({ ...item })), selectedProblemFilters: [], searchQuery: '',
  });
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  // Answers the oldest query out; a query answered from the page's cache sent none.
  const answerSearch = async (items = OWNED_MISSING) => {
    const search = searches.shift();
    if (!search) return;
    search.resolve(json({ complete: true, has_more: false, items: items.map((item) => ({ ...item })) }));
    await settle();
  };
  const answerSummary = async () => {
    summaries.shift().resolve(json({
      complete: false, has_more: true, next_cursor: '100', items: SHOWN_PAGE.map((item) => ({ ...item })),
    }));
    await settle();
    await settle();
  };
  const runTimers = async () => {
    timers.splice(0).filter(Boolean).forEach((callback) => callback());
    await settle();
  };
  const inFlight = () => timers.some(Boolean) || searches.length > 0 || Boolean(context.state.utility.loading);
  const steps = {
    // The live refresh a watcher change starts (gallery-refresh-and-status.js).
    refresh: async () => {
      void context.loadProblematicFiles(true, { preserveSelectedDetail: true, keepUnchangedDetail: true });
      await settle();
    },
    refreshAnswer: answerSummary,
    // The filter menu's click (bootstrap-utility-event-handlers.js).
    filter: async () => {
      context.state.utility.selectedProblemFilters = ['Files missing'];
      context.scheduleProblematicServerSearch();
      context.renderUtilityModalContent();
    },
    search: async () => {
      context.state.utility.searchQuery = 'PF Missing Album';
      context.scheduleProblematicServerSearch();
    },
    sent: runTimers,
    searchAnswer: () => answerSearch(),
  };
  // Lets every remaining timer, page and query answer, as a server would.
  const quiesce = async () => {
    for (let round = 0; round < 20 && inFlight(); round += 1) {
      await runTimers();
      while (summaries.length) await answerSummary();
      while (searches.length) await answerSearch();
    }
  };
  return { context, steps, quiesce, inFlight, listed, draws, answerSearch };
}

function interleavings(first, second) {
  if (!first.length) return [second];
  if (!second.length) return [first];
  return [
    ...interleavings(first.slice(1), second).map((rest) => [first[0], ...rest]),
    ...interleavings(first, second.slice(1)).map((rest) => [second[0], ...rest]),
  ];
}

const QUERY_SEQUENCES = {
  'the filter': ['filter', 'sent', 'searchAnswer'],
  'the filter, then a search within the same ms': ['filter', 'search', 'sent', 'searchAnswer'],
  'a search, then the filter within the same ms': ['search', 'filter', 'sent', 'searchAnswer'],
};

async function assertOrderEndsListedAndDrawn(order, prepare = async () => {}) {
  const helper = loadOrderHelper();
  const { context, steps, quiesce, inFlight, listed, draws } = helper;
  await prepare(helper);
  for (const step of order) {
    await steps[step]();
    const utility = context.state.utility;
    assert.ok(
      !utility.problematicServerSearchPendingQuery || inFlight(),
      `${order.join(' > ')}: after ${step} a query is pending with nothing in flight to answer it`,
    );
  }
  await quiesce();
  const owned = OWNED_MISSING.map((item) => item.key);
  assert.deepEqual(listed().filter((key) => owned.includes(key)).sort(), owned, `${order.join(' > ')}: the rows are listed`);
  assert.deepEqual(
    (draws.at(-1) || []).filter((key) => owned.includes(key)).sort(), owned, `${order.join(' > ')}: the last draw shows them`,
  );
  assert.equal(context.state.utility.problematicServerSearchPendingQuery, '', `${order.join(' > ')}: nothing stays pending`);
}

for (const [name, query] of Object.entries(QUERY_SEQUENCES)) {
  test(`FTC-UTIL-PROBLEMS-010: ${name} and a live refresh, in every order, end listed and drawn`, async () => {
    for (const order of interleavings(['refresh', 'refreshAnswer'], query)) await assertOrderEndsListedAndDrawn(order);
  });
}

test('FTC-UTIL-PROBLEMS-010: a filter answered before its albums went missing is asked again around a live refresh', async () => {
  // The cache path: the same filter answered earlier without these albums, cleared, then chosen again.
  const answeredBefore = async ({ context, steps, answerSearch }) => {
    await steps.filter();
    await steps.sent();
    await answerSearch([]);
    context.state.utility.selectedProblemFilters = [];
    context.scheduleProblematicServerSearch();
  };
  for (const order of interleavings(['refresh', 'refreshAnswer'], QUERY_SEQUENCES['the filter'])) {
    await assertOrderEndsListedAndDrawn(order, answeredBefore);
  }
});

// A later page of the list (albums or Artist rows) that fails left "Loading more results…" under the last row
// with nothing loading. It now says what a failed first page says, with that failure's toast, and nothing asks
// again until the list's end is scrolled to.
const FAILED_PAGE_TOAST = ['Unable to load problematic files.', 'error', 3200];

function loadListWithPagesToCome(answer) {
  const requested = [];
  const json = (body) => ({ ok: true, status: 200, async json() { return body; } });
  const loaded = loadHelper({
    getUtilityModalElements() { return { overlay: { hidden: false } }; },
    async fetch(url) {
      requested.push(String(url));
      return answer({ url: String(url), attempt: requested.length, json });
    },
  });
  Object.assign(loaded.context.state.utility, {
    loaded: true,
    problematicFiles: [{ key: 'a', name: 'A', detail_loaded: false }],
    problematicHasMore: true,
    problematicNextCursor: 'next',
    problematicArtistItems: [{ key: 'artist-a', name: 'Artist A', detail_loaded: false }],
    problematicArtistHasMore: true,
    problematicArtistNextCursor: 'artist-next',
  });
  return { ...loaded, requested };
}

const PAGE_LOADERS = [
  { name: 'Artist', load: (context) => context.loadNextProblematicArtistPage(), more: 'problematicArtistHasMore',
    rows: 'problematicArtistItems', known: 'artist-a', url: '/utilities/problematic-files?artists=true&limit=50&cursor=artist-next' },
  { name: 'album', load: (context) => context.loadNextProblematicFilesPage(), more: 'problematicHasMore',
    rows: 'problematicFiles', known: 'a', url: '/utilities/problematic-files?limit=50&cursor=next' },
];

for (const page of PAGE_LOADERS) {
  for (const [failure, answer] of [
    ['the server refuses it', () => ({ ok: false, status: 503 })],
    ['the request never arrives', () => { throw new Error('offline'); }],
    ['its answer is not a list page', ({ json }) => json({ items: 'none' })],
  ]) {
    test(`a failed ${page.name} page (${failure}) says so once and asks for nothing more`, async () => {
      const { context, calls, requested } = loadListWithPagesToCome(answer);

      await page.load(context);

      assert.equal(context.state.utility.problematicPageLoadFailed, true, 'the list knows its next page failed');
      assert.equal(context.state.utility[page.more], true, 'rows are still missing');
      assert.deepEqual(calls.toasts, [FAILED_PAGE_TOAST], 'one toast for the one failed request');
      assert.equal(calls.renders, 1, 'the list is drawn once with the failure under its last row');
      assert.deepEqual(requested, [page.url]);

      // Draws that follow (a selection, a status poll) neither toast nor ask again.
      context.renderProblematicFilesTab();
      context.renderProblematicFilesTab();
      await new Promise((resolve) => setImmediate(resolve));
      assert.deepEqual(calls.toasts, [FAILED_PAGE_TOAST]);
      assert.deepEqual(requested, [page.url]);
    });
  }

  test(`the ${page.name} page asked for again after a failure says Loading again, then adds its rows once`, async () => {
    const { context, calls, requested } = loadListWithPagesToCome(({ attempt, json }) => (attempt === 1
      ? { ok: false, status: 503 }
      : json({ has_more: false, next_cursor: '', items: [
        { key: page.known, name: 'Known', detail_loaded: false },
        { key: 'new', name: 'New', detail_loaded: false },
      ] })));
    await page.load(context);
    assert.equal(context.state.utility.problematicPageLoadFailed, true);
    const rendersAfterFailure = calls.renders;

    // The user scrolls to the list's end: one request, and the list says it is loading while that is in flight.
    const retry = page.load(context);
    assert.equal(context.state.utility.problematicPageLoadFailed, false, 'the failure text goes as the request starts');
    assert.equal(calls.renders, rendersAfterFailure + 1, 'and the list is drawn without it');
    await retry;

    assert.deepEqual(requested, [page.url, page.url], 'the same page, once');
    assert.equal(context.state.utility.problematicPageLoadFailed, false);
    assert.equal(context.state.utility[page.more], false);
    assert.deepEqual(Array.from(context.state.utility[page.rows], (item) => item.key), [page.known, 'new'],
      'the new row is added and the known one is not added twice');
    assert.deepEqual(calls.toasts, [FAILED_PAGE_TOAST], 'no second toast');
    assert.ok(calls.renders > rendersAfterFailure + 1, 'the added rows are drawn');
  });
}

// The text under the last row is the standing signal; a toast for every failed scroll would bury it.
for (const page of PAGE_LOADERS) {
  test(`${page.name} pages failing one after another toast once, and again only after a success or a reread`, async () => {
    let inFlight = 0;
    let mostInFlight = 0;
    let fails = true;
    const { context, calls, requested } = loadListWithPagesToCome(async ({ json }) => {
      inFlight += 1;
      mostInFlight = Math.max(mostInFlight, inFlight);
      await new Promise((resolve) => setImmediate(resolve));
      inFlight -= 1;
      return fails ? { ok: false, status: 503 }
        : json({ has_more: true, next_cursor: 'later', items: [{ key: `new-${requested.length}`, name: 'New', detail_loaded: false }] });
    });

    // Three scrolls to the list's end, each asking twice while its request is in flight.
    for (let nearEnd = 0; nearEnd < 3; nearEnd += 1) {
      const asked = page.load(context);
      void page.load(context);
      await asked;
      assert.equal(context.state.utility.problematicPageLoadFailed, true, `failure ${nearEnd + 1} is shown`);
    }
    assert.equal(requested.length, 3, 'one request per scroll to the end');
    assert.equal(mostInFlight, 1, 'never two at a time');
    assert.deepEqual(calls.toasts, [FAILED_PAGE_TOAST], 'one toast for the streak');

    // A page that arrives ends the streak: the next failure is news again.
    fails = false;
    await page.load(context);
    assert.equal(context.state.utility.problematicPageLoadFailed, false);
    fails = true;
    await page.load(context);
    assert.deepEqual(calls.toasts, [FAILED_PAGE_TOAST, FAILED_PAGE_TOAST], 'a failure after a success toasts');

    // So does reading the list again.
    fails = false;
    await context.loadProblematicFiles(true, { preserveSelectedDetail: true });
    Object.assign(context.state.utility, { [page.more]: true });
    fails = true;
    await page.load(context);
    assert.deepEqual(calls.toasts, [FAILED_PAGE_TOAST, FAILED_PAGE_TOAST, FAILED_PAGE_TOAST], 'a failure after a reread toasts');
  });
}

test('a page that fails after the list was read again is not that list\'s failure', async () => {
  let release = null;
  const { context, calls } = loadListWithPagesToCome(() => new Promise((resolve) => {
    release = () => resolve({ ok: false, status: 503 });
  }));
  context.state.utility.problematicSummaryRequestToken = 4;
  const page = context.loadNextProblematicArtistPage();
  await new Promise((resolve) => setImmediate(resolve));
  context.state.utility.problematicSummaryRequestToken = 5;
  release();
  await page;

  assert.notEqual(context.state.utility.problematicPageLoadFailed, true);
  assert.deepEqual(calls.toasts, []);
});

test('reading the list again clears a failed page', async () => {
  const { context } = loadListWithPagesToCome(({ json }) => json({ items: [{ key: 'a', name: 'A', detail_loaded: false }] }));
  context.state.utility.problematicPageLoadFailed = true;

  await context.loadProblematicFiles(true, { preserveSelectedDetail: true });

  assert.equal(context.state.utility.problematicPageLoadFailed, false);
});
