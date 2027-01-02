const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const repoRoot = path.resolve(__dirname, '..', '..');
const read = (file) => fs.readFileSync(path.join(repoRoot, file), 'utf8');

// The All Artists start-up rows "full sidebar" and "badge" say how long after the start-up entry the whole tree
// and its badge were there. Both are read where they happen: the look that sees the entry also reads the two
// ends, and a later end is stamped by the page in the frame it shows. The test process's clock, and how long the
// page takes to answer it while it starts up, are in neither value.

const SELECTORS = {
  activeAllArtistsSelector: '.all-active',
  activeAllArtistsCountSelector: '.all-active .count',
  albumCardSelector: '.album-card',
  artistHeadingSelector: '.artist-heading',
  sidebarArtistSelector: '#sidebar-list [data-sidebar-artist]',
};
const TREE = {
  sidebarListSelector: '#sidebar-list',
  allArtistsCountSelector: '#sidebar-list [data-sidebar-all-artists="1"] .artist-count',
  minimumSidebarCount: 100,
};

// A started page in the paged-root state, as the page functions see it.
function withStartedPage({ mounted = 100, virtualized = true, treeLength = 1428, badge = '1428', now = 500 }, callback) {
  class FakeElement {
    constructor(fields = {}) { Object.assign(this, { hidden: false, textContent: '' }, fields); }
    getAttribute(name) { return this.attributes?.[name] ?? null; }
  }
  const sidebarList = new FakeElement({
    attributes: { 'data-sidebar-virtualized': virtualized ? 'true' : 'false' },
    albumHavenSidebarArtistList: Object.assign(Array.from({ length: treeLength }), { windowed: true }),
  });
  const byId = new Map([
    ['library-loader', new FakeElement({ hidden: true })],
    ['sidebar-list', sidebarList],
  ]);
  const previous = Object.fromEntries(['HTMLElement', 'document', 'state', 'window', 'performance']
    .map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]));
  const set = (name, value) => Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
  set('HTMLElement', FakeElement);
  set('performance', { now: () => now });
  set('document', {
    getElementById: (id) => byId.get(id) || null,
    querySelector: (selector) => {
      if (selector === SELECTORS.activeAllArtistsSelector) return new FakeElement();
      if (selector === SELECTORS.activeAllArtistsCountSelector || selector === TREE.allArtistsCountSelector) {
        return badge === null ? null : new FakeElement({ textContent: badge });
      }
      if (selector === TREE.sidebarListSelector) return sidebarList;
      return null;
    },
    querySelectorAll: (selector) => {
      if (selector === SELECTORS.sidebarArtistSelector) return Array.from({ length: mounted }, () => new FakeElement());
      if (selector === SELECTORS.artistHeadingSelector || selector === SELECTORS.albumCardSelector) return [new FakeElement()];
      return [];
    },
  });
  set('window', {
    __ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__: { bootstrap: { startupHydration: { tier: 'gallery_page' } } },
    __ALBUM_HAVEN_STARTUP_METRICS__: { marks: { first_gallery_paint: { detail: { artistSectionCount: 4 } } } },
  });
  set('state', {
    view: {
      persistence_backend: 'postgres', persistence_seam: 'library_browse', view_data_source: 'postgres_library_browse',
      payload_tier: 'gallery_page', initial_view_partial: false, query: '', selected_artist: '', artist_count: treeLength,
      artist_groups: [{ artist: 'A' }],
    },
  });
  try {
    return callback();
  } finally {
    for (const [name, descriptor] of Object.entries(previous)) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  }
}

const loadSnapshot = async () => (await import('../e2e/helpers/realAppBenchmarkHelpers.js')).readLibraryStartupEntrySnapshot;

// The two waits the clocks ended on before, run as the page would run them.
async function oldEnds() {
  const { NavigationPanelActions } = await import('../e2e/actions/navigationPanelActions.js');
  const conditions = [];
  const actions = new NavigationPanelActions({
    sidebarArtistSelector: SELECTORS.sidebarArtistSelector,
    sidebarListSelector: TREE.sidebarListSelector,
    allArtistsCountSelector: TREE.allArtistsCountSelector,
    waitForPageCondition: async (callback, _options, argument) => { conditions.push(() => Boolean(callback(argument))); },
  });
  await actions.waitForSidebarFullyHydrated();
  await actions.waitForSidebarAndAllArtistsCountSynchronized();
  return { fullTree: conditions[0], count: conditions[1] };
}

test('the look that sees the start-up entry reads both ends and the page\'s time in the same call', async () => {
  const snapshot = await loadSnapshot();
  withStartedPage({ now: 512.75 }, () => {
    const seen = snapshot({ ...SELECTORS, startupTree: TREE });
    assert.equal(seen.startupMode, 'postgres-paged-root');
    assert.deepEqual(
      [seen.seenAtMs, seen.fullTreeComplete, seen.allArtistsCountSynchronized],
      [512.75, true, true],
    );
    // A caller that does not ask pays for none of it.
    const plain = snapshot(SELECTORS);
    assert.equal(Object.hasOwn(plain, 'fullTreeComplete'), false);
    assert.equal(Object.hasOwn(plain, 'seenAtMs'), false);
  });
});

test('the ends read with the entry are the conditions the two waits ended on, state for state', async () => {
  const snapshot = await loadSnapshot();
  const old = await oldEnds();
  const states = [
    {},
    { virtualized: false, mounted: 100 },
    { virtualized: false, mounted: 160, badge: '160' },
    { virtualized: false, mounted: 160, badge: '1428' },
    { mounted: 0 },
    { treeLength: 100, badge: '100' },
    { badge: '1,428' },
    { badge: '1400' },
    { badge: null },
  ];
  for (const pageState of states) {
    withStartedPage(pageState, () => {
      const seen = snapshot({ ...SELECTORS, startupTree: TREE, snapshot: true });
      assert.deepEqual(
        [seen.fullTreeComplete, seen.allArtistsCountSynchronized],
        [old.fullTree(), old.count()],
        JSON.stringify(pageState),
      );
    });
  }
});

test('a wait for an end answers only in the frame where the entry is seen and that end is there', async () => {
  const snapshot = await loadSnapshot();
  const until = (end) => ({ ...SELECTORS, startupTree: { ...TREE, until: end } });
  // More rows mounted than the minimum, the badge still on another number.
  withStartedPage({ virtualized: false, mounted: 160 }, () => {
    assert.equal(snapshot(until('full-tree')).fullTreeComplete, true);
    assert.equal(snapshot(until('all-artists-count')), false);
  });
  withStartedPage({ virtualized: false, mounted: 100 }, () => {
    assert.equal(snapshot(until('full-tree')), false);
    assert.equal(snapshot(until('all-artists-count')), false);
    assert.equal(snapshot({ ...SELECTORS, startupTree: TREE }).fullTreeComplete, false, 'the entry itself is still seen');
  });
});

// measureStartupSidebarHydration against a page that answers each wait with what its frame saw, as late as told.
async function measureStartup({ entry, fullTree, count, answerAfterMs = 0 }) {
  const { measureStartupSidebarHydration } = await import('../e2e/helpers/allArtistsResponsivenessHelpers.js');
  const issued = [];
  let answered = 0;
  const page = {
    waitForFunction: (pageFunction, selectors) => {
      issued.push({ until: selectors.startupTree?.until || 'entry', before: answered, name: pageFunction.name });
      const seen = { entry, 'full-tree': fullTree, 'all-artists-count': count }[selectors.startupTree?.until || 'entry'];
      return new Promise((resolve) => setTimeout(() => {
        answered += 1;
        resolve({ jsonValue: async () => ({ startupMode: 'postgres-paged-root', ...seen }) });
      }, answerAfterMs));
    },
  };
  const galleryPage = { page, albumCard: { cardSelector: SELECTORS.albumCardSelector }, artistHeadingSelector: SELECTORS.artistHeadingSelector };
  const navigationPanel = {
    activeAllArtistsSelector: SELECTORS.activeAllArtistsSelector,
    activeAllArtistsCountSelector: SELECTORS.activeAllArtistsCountSelector,
    sidebarArtistSelector: SELECTORS.sidebarArtistSelector,
    sidebarListSelector: TREE.sidebarListSelector,
    allArtistsCountSelector: TREE.allArtistsCountSelector,
  };
  const calls = [];
  const galleryActions = {
    galleryPage,
    goto: async () => {},
    switchToAllArtistsFromHome: async () => {},
    readInitialAllArtistsReadinessSnapshot: async () => ({}),
    waitForInitialAllArtistsSections: async () => {},
    waitForVisibleGalleryCoversLoaded: async () => {},
  };
  const navigationPanelActions = {
    navigationPanel,
    readSidebarArtistCount: async () => 100,
    readAllArtistsVisibleCount: async () => 1428,
    readHydratedSidebarArtistNames: async () => Array.from({ length: 1428 }, (_, index) => `Artist ${index}`),
    waitForSidebarFullyHydrated: async () => { calls.push('old full wait'); },
    waitForSidebarAndAllArtistsCountSynchronized: async () => { calls.push('old count wait'); },
  };
  const startup = await measureStartupSidebarHydration(galleryActions, navigationPanelActions);
  return { startup, issued, calls };
}

test('both ends already there when the entry is seen are 0 by observation, however slowly the page answers', async () => {
  const complete = { seenAtMs: 900, fullTreeComplete: true, allArtistsCountSynchronized: true };
  const { startup, issued, calls } = await measureStartup({
    entry: complete, fullTree: { ...complete, seenAtMs: 900.2 }, count: { ...complete, seenAtMs: 900.3 }, answerAfterMs: 120,
  });
  assert.deepEqual(
    [startup.fullSidebarMs, startup.fullCountSynchronizedMs, startup.fullSidebarCompleteAtEntry, startup.fullCountCompleteAtEntry],
    [0, 0, true, true],
  );
  assert.equal(startup.startupMode, 'postgres-paged-root');
  // The three waits are in the page before any of them answers, so each stamps its own frame.
  assert.deepEqual(issued.map((wait) => [wait.until, wait.before]), [['entry', 0], ['full-tree', 0], ['all-artists-count', 0]]);
  assert.ok(issued.every((wait) => wait.name === 'readLibraryStartupEntrySnapshot'));
  assert.deepEqual(calls, [], 'no clock ends on a wait timed by the test process');
});

test('an end that comes after the entry is the gap on the page\'s clock, not the time the answer took', async () => {
  const { startup } = await measureStartup({
    entry: { seenAtMs: 900, fullTreeComplete: false, allArtistsCountSynchronized: false },
    fullTree: { seenAtMs: 937.4, fullTreeComplete: true, allArtistsCountSynchronized: false },
    count: { seenAtMs: 1012.6, fullTreeComplete: true, allArtistsCountSynchronized: true },
    answerAfterMs: 150,
  });
  assert.deepEqual(
    [startup.fullSidebarMs, startup.fullCountSynchronizedMs, startup.fullSidebarCompleteAtEntry, startup.fullCountCompleteAtEntry],
    [37, 113, false, false],
  );
  const mixed = await measureStartup({
    entry: { seenAtMs: 900, fullTreeComplete: true, allArtistsCountSynchronized: false },
    fullTree: { seenAtMs: 900.1, fullTreeComplete: true, allArtistsCountSynchronized: false },
    count: { seenAtMs: 948, fullTreeComplete: true, allArtistsCountSynchronized: true },
  });
  assert.deepEqual([mixed.startup.fullSidebarMs, mixed.startup.fullCountSynchronizedMs], [0, 48]);
});

test('an end stamped before the entry is a fault of the method and fails; it never reads as 0', async () => {
  await assert.rejects(measureStartup({
    entry: { seenAtMs: 900, fullTreeComplete: false, allArtistsCountSynchronized: false },
    fullTree: { seenAtMs: 880.5, fullTreeComplete: true, allArtistsCountSynchronized: false },
    count: { seenAtMs: 948, fullTreeComplete: true, allArtistsCountSynchronized: true },
  }), /The whole tree was stamped at 880\.5 ms, before the start-up entry at 900 ms on the same page clock\./u);
  await assert.rejects(measureStartup({
    entry: { seenAtMs: 900, fullTreeComplete: true, allArtistsCountSynchronized: false },
    fullTree: { seenAtMs: 900, fullTreeComplete: true, allArtistsCountSynchronized: false },
    count: { seenAtMs: 899, fullTreeComplete: true, allArtistsCountSynchronized: true },
  }), /The All artists badge was stamped at 899 ms, before the start-up entry at 900 ms/u);
});

test('the spec says in its own run that the two clocks were read on the page, and the rows say what 0 means', () => {
  const spec = read('tests/e2e/syntheticLargeLibrary/allArtistsResponsiveness.spec.js');
  const checkpoint = spec.slice(spec.indexOf("key: 'measure-method-changed'"));
  assert.ok(checkpoint.length > 0 && checkpoint.length < spec.length, 'the checkpoint is written');
  const written = checkpoint.slice(0, checkpoint.indexOf('});'));
  assert.match(written, /details: \{\s*measures: \['startupFullSidebarMs', 'startupFullAllArtistsCountMs'\],/);
  const benchmark = read('tests/e2e/helpers/syntheticPerformanceBenchmark.js');
  for (const key of ['startupFullSidebarMs', 'startupFullAllArtistsCountMs']) {
    const row = benchmark.slice(benchmark.indexOf(`key: '${key}'`));
    assert.match(row.slice(0, row.indexOf('},')), /0 means it was already complete when the start-up entry was seen/, key);
  }
});

test('the budgets of the two rows are the ones they had', () => {
  const targets = read('tests/ci/performance-targets.json');
  assert.ok(targets.includes('all-artists'), 'the target is still listed');
  const benchmark = read('tests/e2e/helpers/syntheticPerformanceBenchmark.js');
  for (const key of ['startupFullSidebarMs', 'startupFullAllArtistsCountMs']) {
    const row = benchmark.slice(benchmark.indexOf(`key: '${key}'`));
    assert.match(row.slice(0, row.indexOf('},\n    {')).replace(/\r/g, ''), /maxAllowed: 1200,/, key);
  }
});
