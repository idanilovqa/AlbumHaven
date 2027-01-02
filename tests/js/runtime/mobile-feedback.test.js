const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
const preferences = require('../../../music_app/static/js/client-device-preferences.js');
function load(name, globals = {}) {
  const context = vm.createContext({
    window: { innerWidth: 390 },
    console,
    state: { coverLookup: {}, ui: {} },
    URL,
    clearBrowserTimeout() {},
    looseTracksPageTitle: name => name,
    playlistPageRef: () => '',
    parseBrowserUrlState: url => ({ query: new URL(url, 'https://example.test').searchParams.get('q') || '' }),
    buildUrl: view => `/?q=${encodeURIComponent(view?.query || '')}&artist=${encodeURIComponent(view?.selected_artist || '')}`,
    ...globals,
  });
  vm.runInContext(fs.readFileSync(path.join(runtime, name), 'utf8'), context);
  return context;
}

const mobileParentFreshnessScenarios = [
  { name: 'unchanged live gallery', refreshes: 0, change() {} },
  { name: 'advanced inventory revision', refreshes: 1, change(state) { state.status.inventory_mutation_revision += 1; } },
  { name: 'same-revision continuation replaced gallery view', refreshes: 0,
    change(state) { state.view = { ...state.view }; } },
  { name: 'same-revision continuation replaced gallery groups', refreshes: 0,
    change(state) { state.view.artist_groups = [...state.view.artist_groups]; } },
  { name: 'deferred hidden-gallery group update', refreshes: 1,
    change(_state, context) {
      context.virtualGrid.hasDeferredMountedGroupUpdate = () => true;
    } },
  { name: 'changed parent route', refreshes: 1, change(state, context) { context.buildUrl = () => '/?surface=home'; } },
  { name: 'unknown inventory freshness', refreshes: 1,
    before(state) { delete state.status.inventory_mutation_revision; }, change() {} },
  { name: 'request active when parent was captured', refreshes: 1,
    before(state) { state.ui.activeViewRequestController = {}; },
    change(state) { state.ui.activeViewRequestController = null; } },
  { name: 'pending inventory reconciliation', refreshes: 1, change(state) { state.ui.pendingInventoryMutationViewRefresh = true; } },
  { name: 'pending view request', refreshes: 1, change(state) { state.ui.pendingViewRequest = { url: '/?surface=albums' }; } },
  { name: 'active view request', refreshes: 1, change(state) { state.ui.activeViewRequestController = {}; } },
  { name: 'active append-only root gallery continuation', refreshes: 0, change(_state, context) {
    vm.runInContext('var rootGalleryPageRequest = { controller: {} };', context);
  } },
  { name: 'reconstructed history descriptor', refreshes: 1, change(_state, context) {
    vm.runInContext('mobilePageState.pages = JSON.parse(JSON.stringify(mobilePageState.pages));', context);
  } },
];

for (const scenario of mobileParentFreshnessScenarios) {
  test(`Back safely aligns an exact jump anchor with ${scenario.name}`, () => {
  const scroll = { scrollTop: 1200, scrollLeft: 0, getBoundingClientRect: () => ({ top: 0, width: 390, height: 600 }) };
  const aligned = [];
    let refreshes = 0;
    let chromeUpdates = 0;
  const outlet = { dataset: {} };
  const context = load('mobile-navigation.js', {
    state: { view: { surface: 'albums', gallery_page: { anchor_artist: 'B', anchor_group_artist: 'B' },
      artist_groups: [{ artist: 'B', albums: [{ key: 'b-album' }] }] },
      ui: {}, status: { inventory_mutation_revision: 3 }, busy: false },
    window: { innerWidth: 390, history: { state: { albumHavenNavigationPosition: 2 } } },
    document: {
      getElementById: id => id === 'mobile-page-outlet' ? outlet : id === 'albums-scroll' ? scroll : id === 'track-modal' ? {} : null,
      querySelectorAll: () => [],
    },
    buildUrl: () => '/?surface=albums',
    virtualGrid: {
      scrollEl: scroll,
      captureScrollAnchor: () => null,
      scrollToArtist: artist => { aligned.push(artist); return true; },
    },
      stabilizeRootGalleryArtistAlignment() {},
      updateGalleryMainChrome() { chromeUpdates += 1; },
    handleGalleryBootstrapPopState: () => { refreshes += 1; },
    closeArtistsDrawer() {}, closeGalleryMainSurface() {}, requestAnimationFrame() {},
  });
  context.syncMobilePageShell = () => {};
  context.writeMobilePageHistory = () => {};
  context.cleanupMobilePage = () => {};
  vm.runInContext("mobilePageState.originals.set('album', {});", context);
  scenario.before?.(context.state);
  assert.equal(context.presentMobilePage({ kind: 'album', albumKey: 'b-album' }), true);
  vm.runInContext("mobilePageState.pages[0].parentGalleryAnchorArtist = 'B';", context);
  scenario.change(context.state, context);
  context.window.history.state = { albumHavenNavigationPosition: 2, mobilePages: [] };
  assert.equal(context.handleMobilePagePopState(), true);
  assert.deepEqual(aligned, ['B']);
    assert.equal(refreshes, scenario.refreshes, 'reuse only a fresh descriptor while reconciling every stale parent');
    assert.equal(chromeUpdates, scenario.refreshes ? 0 : 1,
      'a reused gallery parent must synchronize its chrome before return');
});
}

for (const scenario of mobileParentFreshnessScenarios) {
  test(`Back restores the departure anchor with ${scenario.name}`, () => {
  const anchor = { scrollTop: 1200, scrollLeft: 0, albumKey: 'b-album', sectionOccurrenceKey: 'artist:B', offsetTop: 16 };
  const scroll = { scrollTop: 1200, scrollLeft: 0, getBoundingClientRect: () => ({ top: 0, width: 390, height: 600 }) };
  const restored = [];
    let refreshes = 0;
    let chromeUpdates = 0;
  const outlet = { dataset: {} };
  const context = load('mobile-navigation.js', {
    state: { view: { surface: 'albums', artist_groups: [{ artist: 'B', albums: [{ key: 'b-album' }] }] },
      ui: {}, status: { inventory_mutation_revision: 3 }, busy: false },
    window: { innerWidth: 390, history: { state: { albumHavenNavigationPosition: 2 } } },
    document: { getElementById: id => id === 'mobile-page-outlet' ? outlet : id === 'albums-scroll' ? scroll : id === 'track-modal' ? {} : null },
    buildUrl: () => '/?surface=albums',
    virtualGrid: {
      scrollEl: scroll,
      captureScrollAnchor: () => anchor,
      restoreOwnedAbsoluteScrollPosition: position => { scroll.scrollTop = position.scrollTop; return true; },
      render() {},
      restoreOwnedScrollAnchor: value => {
        restored.push(value);
        scroll.scrollTop = value.scrollTop;
      },
    },
      updateGalleryMainChrome() { chromeUpdates += 1; },
      handleGalleryBootstrapPopState: () => { refreshes += 1; },
    closeArtistsDrawer() {}, closeGalleryMainSurface() {}, requestAnimationFrame() {},
  });
  context.syncMobilePageShell = () => {};
  context.writeMobilePageHistory = () => {};
  context.cleanupMobilePage = () => {};
  vm.runInContext("mobilePageState.originals.set('album', {});", context);
  scenario.before?.(context.state);
  assert.equal(context.presentMobilePage({ kind: 'album', albumKey: 'b-album' }), true);
  scenario.change(context.state, context);
  scroll.scrollTop = 0;
  context.window.history.state = { albumHavenNavigationPosition: 2, mobilePages: [] };
  assert.equal(context.handleMobilePagePopState(), true);
  assert.equal(scroll.scrollTop, 1200);
  assert.equal(restored.at(-1).albumKey, 'b-album');
    assert.equal(refreshes, scenario.refreshes, 'reuse unchanged content without suppressing required reconciliation');
    assert.equal(chromeUpdates, scenario.refreshes ? 0 : 1,
      'a reused departure anchor must synchronize gallery chrome before return');
});
}

test('Rows normalizes only the active wide presentation; 1/2/3 column cards remain distinct', () => {
  for (const width of [320, 390, 900]) assert.equal(preferences.resolveGalleryViewForWidth('list', width), 'list');
  for (const width of [901, 1180, 1440]) assert.equal(preferences.resolveGalleryViewForWidth('list', width), 'cards');
  for (const columns of [1, 2, 3]) {
    const result = preferences.resolveMobileGalleryGeometry({ availableWidth: 366, viewportWidth: 390, columns, gap: 12 });
    assert.equal(result.columns, columns);
    assert.ok(result.cardTrackWidth * columns + 12 * (columns - 1) <= 366);
  }
  assert.equal(preferences.resolveMobileGalleryGeometry({ viewportWidth: 1180 }), null);
});

test('wide mobile tablet read does not rewrite the narrow Rows preference', () => {
  const window = { innerWidth: 1180, navigator: { userAgent: 'Android tablet' }, setTimeout() {}, clearTimeout() {} };
  const store = preferences.createStore({ window, bootstrap: { account_id: 1, profiles: {
    mobile: { galleryDisplayPreferences: { defaultGalleryDisplayMode: 'list' } },
  } } });
  assert.equal(store.read('galleryDisplayPreferences', {}).defaultGalleryDisplayMode, 'cards');
  window.innerWidth = 390;
  assert.equal(store.read('galleryDisplayPreferences', {}).defaultGalleryDisplayMode, 'list');
});

test('mobile Settings consumes only server-authorized section actions', () => {
  const context = load('mobile-navigation.js');
  assert.equal(context.mobileUtilityTabAllowed('appearance', {}), true);
  assert.equal(context.mobileUtilityTabAllowed('rules', {}), false);
  assert.equal(context.mobileUtilityTabAllowed('rules', { 'library.rules.read': true }), true);
  assert.equal(context.mobileUtilityTabAllowed('loops', { 'library.loops.read': true }), true);
  assert.equal(context.mobileUtilityTabAllowed('problematic-files', { 'library.problems.read': true }), true);
  assert.equal(context.mobileUtilityTabAllowed('problematic-files', {}), false);
  assert.equal(context.mobileUtilityTabAllowed('__proto__', {}), false);
});

test('submitting an open mobile search with an empty draft still reaches gallery submission', () => {
  const closes = [];
  const context = load('mobile-navigation.js', {
    usesMobilePageLayout: () => true,
    document: {
      getElementById(id) {
        return id === 'search-input' ? { value: '' } : null;
      },
    },
  });
  vm.runInContext('mobilePageState.searchOpen = true', context);
  context.setMobileSearchOpen = (open) => closes.push(open);

  assert.equal(context.handleMobileSearchSubmit(), false);
  assert.deepEqual(closes, [false]);
});

test('single mobile track-body activation uses the real play control and excludes nested actions', () => {
  const calls = [];
  const button = { disabled: false, dataset: { trackPath: '/generated/track.mp3' }, click() { calls.push('play'); } };
  const row = { querySelector: () => button, contains: () => false, dataset: {}, ownerDocument: { getSelection: () => ({ removeAllRanges() {} }) } };
  const context = load('album-track-table.js', { usesMobilePageLayout: () => true,
    window: { getSelection: () => ({ removeAllRanges() {} }) }, state: { player: { current: null } },
    activateSharedTrackButton: (target, options) => {
      assert.equal(target, button);
      assert.equal(options.restart, true);
      calls.push('restart');
    },
  });
  // The table event uses the component's existing click route, never a second player.
  const event = { target: { closest: () => null }, currentTarget: row, detail: 1, preventDefault() {} };
  context.handleAlbumTrackRowClick(event);
  assert.equal(calls.filter(x => x === 'play').length, 1);
  context.handleAlbumTrackRowClick({ ...event, target: { closest: () => button } });
  assert.deepEqual(calls, ['play']);
  context.handleAlbumTrackRowClick({ ...event, detail: 2 });
  // Mobile handles the second tap above; a native dblclick must not restart twice.
  context.handleAlbumTrackRowDoubleClick(event);
  assert.equal(calls.filter(x => x === 'play').length, 1);
  assert.equal(calls.filter(x => x === 'restart').length, 1);
});

test('personal Home is distinct from the explicit All Artists route', () => {
  const context = load('mobile-home.js', { URL, usesMobilePageLayout: () => true,
    window: { location: { href: 'https://example.test/' } }, state: { view: { query: '', selected_artist: '' } } });
  assert.equal(context.shouldShowMobileHome(), true);
  context.window.location.href = 'https://example.test/?all_artists=1';
  assert.equal(context.shouldShowMobileHome(), false);
  context.window.location.href = 'https://example.test/';
  context.state.view.query = 'Northlight';
  assert.equal(context.shouldShowMobileHome(), false);
});

test('phone Home renders Top albums and Top Artists disabled with Top tracks selected (NEW-001)', () => {
  const host = { dataset: {}, innerHTML: '', querySelector: () => null };
  const context = load('mobile-home.js', {
    URL, usesMobilePageLayout: () => true, window: { location: { href: 'https://example.test/' } },
    state: { view: { query: '', selected_artist: '' }, ui: {} }, mountInPageTabs() {},
    escapeHtml: value => String(value),
    document: { getElementById: id => (id === 'mobile-home' ? host : null) },
  });
  vm.runInContext(fs.readFileSync(path.join(runtime, 'in-page-tabs.js'), 'utf8'), context);
  context.renderMobileHome();
  const tab = key => host.innerHTML.match(new RegExp(`<button[^>]*data-in-page-tab="${key}"[^>]*>`))[0];
  assert.match(tab('tracks'), /aria-selected="true"/);
  assert.doesNotMatch(tab('tracks'), /disabled/);
  for (const key of ['albums', 'artists']) {
    assert.match(tab(key), / disabled aria-disabled="true"/);
    assert.match(tab(key), /aria-selected="false"/);
  }
});

test('mobile player metadata separates artist from track and album without changing desktop copy', () => {
  let mobile = true;
  const context = load('player-loop-playback.js', { usesMobilePageLayout: () => mobile });
  const elements = { artist: {}, title: {}, albumLink: {} };
  const track = { artist: 'Northlight', title: 'Open Water', album: 'After the Rain' };
  context.renderGlobalPlayerMetadata(elements, track);
  assert.equal(elements.artist.textContent, 'Northlight');
  assert.equal(elements.artist.hidden, false);
  assert.equal(elements.title.textContent, 'Open Water');
  assert.equal(elements.albumLink.textContent, 'After the Rain');
  mobile = false;
  context.renderGlobalPlayerMetadata(elements, track);
  assert.equal(elements.artist.hidden, true);
  assert.equal(elements.title.textContent, 'Northlight - Open Water /');
});


test('mobile play/pause uses the shared SVG without rebuilding it every playback tick', () => {
  let mobile = true, writes = 0;
  const attributes = new Map();
  const button = { textContent: '', getAttribute: key => attributes.get(key),
    setAttribute: (key, value) => attributes.set(key, value),
    set innerHTML(value) { this.markup = value; writes += 1; },
  };
  const context = load('player-loop-playback.js', {
    usesMobilePageLayout: () => mobile,
    window: { ButtonComponent: require('../../../music_app/static/js/button-component.js') },
  });
  context.renderGlobalPlayerPlayGlyph(button, false);
  assert.match(button.markup, /<svg/);
  assert.match(button.markup, /M7.5 6.5/);
  context.renderGlobalPlayerPlayGlyph(button, false);
  assert.equal(writes, 1);
  context.renderGlobalPlayerPlayGlyph(button, true);
  assert.match(button.markup, /M9 6.4/);
  assert.equal(writes, 2);
  mobile = false;
  context.renderGlobalPlayerPlayGlyph(button, true);
  assert.match(button.markup, /M9 6.4/);
  assert.equal(writes, 2);
  mobile = true;
  context.renderGlobalPlayerPlayGlyph(button, true);
  assert.equal(writes, 2);
  context.renderGlobalPlayerPlayGlyph(button, false);
  assert.equal(writes, 3);
  assert.match(button.markup, /M7.5 6.5/);
});


test('hierarchical mobile Back preserves the original parent across album replacements and history restoration', () => {
  const api = load('mobile-navigation.js');
  const descriptor = { kind: 'album', albumKey: 'second' };
  assert.equal(api.resolveMobileParentPosition(descriptor, null, { albumHavenNavigationPosition: 2 }), 2);
  assert.equal(api.resolveMobileParentPosition(descriptor, { parentPosition: 2 }, { albumHavenNavigationPosition: 5 }), 2);
  assert.equal(api.resolveMobileParentPosition(descriptor, null, { albumHavenNavigationPosition: 5,
    mobilePages: [{ ...descriptor, parentPosition: 2 }] }), 2);
  assert.equal(api.mobileParentHistoryDelta(2, 5), -3);
  for (const invalid of [null, undefined, -1, 1.5, NaN, 5, 6]) {
    assert.equal(api.mobileParentHistoryDelta(invalid, 5), null);
  }
  assert.equal(api.mobileParentHistoryDelta(0, 1), -1);
});

test('header Back traverses to its parent without replacing the child history entry before popstate', () => {
  const movements = [];
  const context = load('mobile-navigation.js', { window: { history: {
    state: { albumHavenNavigationPosition: 4 }, go: delta => movements.push(delta),
    replaceState() { throw new Error('Back must retain the child entry for Forward'); },
  } } });
  vm.runInContext("mobilePageState.pages.push({ kind: 'album', albumKey: 'one', parentPosition: 2 });", context);
  assert.equal(context.dismissMobilePage('album'), true);
  assert.deepEqual(movements, [-2]);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 1);
});


test('breakpoint promotion retains open surfaces and puts an album above Settings in the same order', () => {
  const calls = [];
  const nodes = Object.fromEntries(['track-modal', 'utility-modal', 'cover-lookup-modal', 'non-album-modal'].map(id => [id, {
    hidden: id === 'non-album-modal', classList: { contains: name => id === 'track-modal' && name === 'is-above-settings' },
  }]));
  const album = { key: 'generated-album', name: 'Generated album' };
  const context = load('mobile-navigation.js', {
    document: { getElementById: id => nodes[id] },
    state: { utility: { activeTab: 'problematic-files' }, coverLookup: { modal: { album } } },
    getCurrentTrackModalAlbum: () => album,
    loadActiveUtilityTab: () => calls.push('load'),
    renderUtilityModalContent: () => calls.push('render'),
  });
  context.mobileUtilityTabAllowed = tab => tab === 'appearance';
  context.setUtilityActiveTab = tab => { context.state.utility.activeTab = tab; };
  context.mobilePageDescriptor = (kind, value) => ({ kind, album: value });
  context.presentMobilePage = descriptor => calls.push(descriptor);
  context.promoteVisibleMobileDialogs();
  assert.deepEqual(calls.map(call => typeof call === 'string' ? call : call.kind), ['load', 'utilities', 'render', 'album', 'cover-lookup']);
  assert.equal(calls[3].album, album);
  assert.equal(context.state.utility.activeTab, 'appearance');
  calls.length = 0;
  context.window.innerWidth = 1280;
  context.promoteVisibleMobileDialogs();
  assert.deepEqual(calls, []);
});

test('breakpoint promotion repaints an open library-wide Loose Tracks page with its own header', () => {
  const calls = [];
  const nodes = Object.fromEntries(['track-modal', 'utility-modal', 'cover-lookup-modal', 'non-album-modal'].map(id => [id, {
    hidden: id !== 'non-album-modal', classList: { contains: () => false },
  }]));
  const context = load('mobile-navigation.js', {
    window: { innerWidth: 390 },
    document: { getElementById: id => nodes[id] },
    state: { ui: { nonAlbumLibraryWide: true }, coverLookup: { modal: {} } },
  });
  // A bare descriptor would wipe the count ("19 tracks") and the library-wide header (owner CHAT-11).
  context.mobilePageDescriptor = kind => ({ kind, subtitle: '' });
  context.presentMobilePage = descriptor => calls.push(['present', descriptor.kind]);
  // The repaint keeps the open page's scope, collection and navigation source (modal-and-overlay-helpers.js).
  context.repaintNonAlbumPage = () => calls.push(['repaint']);

  context.promoteVisibleMobileDialogs();

  assert.deepEqual(calls, [['repaint']]);
});

test('breakpoint promotion leaves a notification Cover Lookup sheet above its drawer', () => {
  const calls = [];
  const nodes = Object.fromEntries(['track-modal', 'utility-modal', 'cover-lookup-modal', 'non-album-modal'].map(id => [id, {
    hidden: id !== 'cover-lookup-modal',
    classList: { contains: name => id === 'cover-lookup-modal' && name === 'is-mobile-sheet' },
  }]));
  const context = load('mobile-navigation.js', {
    window: { innerWidth: 390 },
    document: { getElementById: id => nodes[id] },
    state: { coverLookup: { modal: { album: { name: 'Album' } } } },
  });
  context.mobilePageDescriptor = kind => ({ kind });
  context.presentMobilePage = descriptor => calls.push(descriptor);

  context.promoteVisibleMobileDialogs();

  assert.deepEqual(calls, []);
});

test('utility detail pushes its index parent and Back preserves the Forward entry', () => {
  const writes = [], movements = [];
  const outlet = { scrollTop: 120 }, modal = { dataset: {} };
  const context = load('mobile-navigation.js', {
    window: { innerWidth: 390, history: { state: { albumHavenNavigationPosition: 7 }, go: delta => movements.push(delta) } },
    document: { getElementById: id => id === 'mobile-page-outlet' ? outlet : modal },
  });
  vm.runInContext("mobilePageState.pages.push({kind:'utilities',tab:'problematic-files'})", context);
  context.writeMobilePageHistory = mode => writes.push({ mode: mode || 'push', key: vm.runInContext('mobilePageState.pages.at(-1).utilityDetail', context) });
  context.openMobileUtilityDetail('generated-album');
  assert.deepEqual(writes, [{ mode: 'replace', key: undefined }, { mode: 'push', key: 'generated-album' }]);
  assert.equal(modal.dataset.mobileUtilityView, 'detail');
  assert.equal(outlet.scrollTop, 0);
  context.window.history.state.albumHavenNavigationPosition = 8;
  context.navigateMobileBack();
  assert.deepEqual(movements, [-1]);
  assert.equal(writes.length, 2);
  context.window.innerWidth = 1280;
  context.openMobileUtilityDetail('another-album');
  assert.equal(writes.length, 2);
});

test('reloaded album remains the history parent of a subsequently opened child', () => {
  const history = { state: { albumHavenNavigationPosition: 4 }, replaceState(value) { this.state = value; } };
  const context = load('mobile-navigation.js', {
    URL,
    window: { innerWidth: 390, location: { href: 'https://example.test/?mobile_page=album&mobile_album=one' },
      history, addEventListener() {}, matchMedia: () => ({ addEventListener() {} }) },
    document: { getElementById: id => id === 'mobile-navigation' ? {} : null, createComment: () => ({}), addEventListener() {},
      documentElement: { dataset: {}, style: { setProperty() {} } } },
    state: { utility: { activeTab: 'appearance' } },
  });
  context.promoteVisibleMobileDialogs = () => {};
  context.restoreMobilePage = descriptor => {
    context.restoredDescriptor = descriptor;
    vm.runInContext('mobilePageState.pages.push(restoredDescriptor)', context);
  };
  context.initMobileNavigation();
  assert.equal(history.state.mobilePages.length, 1);
  assert.equal(history.state.mobilePages[0].albumKey, 'one');
  assert.equal(context.resolveMobileParentPosition({ kind: 'cover-lookup', albumKey: 'one' }, null, history.state), 4);
});


test('leaving the last mobile page reconciles its retained gallery parent without resetting scroll', () => {
  const calls = [];
  const context = load('mobile-navigation.js', {
    window: { history: { state: { mobilePages: [] } } },
    handleGalleryBootstrapPopState: options => calls.push(options),
  });
  context.cleanupMobilePage = () => null;
  context.syncMobilePageShell = () => {};
  vm.runInContext("mobilePageState.pages.push({kind:'album',albumKey:'one'});", context);
  assert.equal(context.handleMobilePagePopState(), true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].preserveScroll, true);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 0);
  // An ordinary gallery traversal remains owned by the normal popstate handler.
  assert.equal(context.handleMobilePagePopState(), false);
  assert.equal(calls.length, 1);
});

test('bounded interaction: mobile navigation installs its listeners once at any library size', async () => {
  const { createInteractionCounter, countedCollection, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const initialize = async (albums) => {
    const counter = createInteractionCounter();
    const listen = { addEventListener() { counter.count('listeners'); } };
    // The library the page holds; installing navigation must not walk it.
    const library = countedCollection(Array.from({ length: albums }, (_value, index) => ({ key: `album-${index}` })), counter);
    const context = load('mobile-navigation.js', {
      URL, virtualGrid: null,
      ResizeObserver: class { constructor() { counter.count('observers'); } observe() {} },
      requestAnimationFrame: () => { counter.count('animationFrames'); return 1; },
      window: { innerWidth: 390, location: { href: 'https://example.test/' }, history: { state: {} },
        ...listen, matchMedia: () => listen },
      document: { getElementById: id => (id === 'mobile-navigation' ? {} : null), querySelector: () => null,
        createComment: () => ({}), ...listen, documentElement: { dataset: {}, style: { setProperty() {} } } },
      state: { utility: { activeTab: 'appearance' }, albums: library, view: { artist_groups: library } },
      renderCoverLookupModal() {}, galleryMainSurfaceController: null,
      syncMobileHome() {}, renderArtistGroups() {}, restorePlayerAppearance() {}, updatePlayerUi() {},
    });
    context.promoteVisibleMobileDialogs = () => {};
    return counter.measure(() => {
      context.initMobileNavigation();
      context.initMobileNavigation(); // a second start installs nothing more
    });
  };
  await measureScalePair({
    id: 'js:runtime/mobile-navigation.js#initMobileNavigation',
    small: 20,
    large: 14000,
    run: initialize,
    // The open suggestions follow the search field through the shared follower, so a start observes nothing.
    budgets: { listeners: 8, observers: 0, animationFrames: 0, itemsVisited: 0 },
    growth: { metric: 'listeners', largeMinusSmallMax: 0 },
  });
});

test('cover gallery presentation refreshes across the shared breakpoint only while open', () => {
  let onBreakpoint, renders = 0;
  const overlay = { hidden: false };
  const context = load('mobile-navigation.js', {
    URL, virtualGrid: null,
    window: { innerWidth: 390, location: { href: 'https://example.test/' },
      history: { state: {} }, addEventListener() {}, matchMedia: () => ({ addEventListener(_event, callback) { onBreakpoint = callback; } }) },
    document: { getElementById: id => id === 'mobile-navigation' ? {} : id === 'cover-lookup-modal' ? overlay : null,
      createComment: () => ({}), addEventListener() {}, documentElement: { dataset: {}, style: { setProperty() {} } } },
    state: { utility: { activeTab: 'appearance' } },
    renderCoverLookupModal: () => { renders += 1; },
    galleryMainSurfaceController: null, syncMobileHome() {}, renderArtistGroups() {}, restorePlayerAppearance() {}, updatePlayerUi() {},
  });
  context.promoteVisibleMobileDialogs = () => {};
  context.initMobileNavigation();
  assert.equal(renders, 1);
  context.window.innerWidth = 1280;
  onBreakpoint();
  assert.equal(renders, 2);
  context.window.innerWidth = 390;
  onBreakpoint();
  assert.equal(renders, 3);
  overlay.hidden = true;
  onBreakpoint();
  assert.equal(renders, 3);
});

test('mobile child-to-parent traversal does not refresh the gallery behind the parent page', () => {
  let refreshes = 0;
  const context = load('mobile-navigation.js', {
    window: { history: { state: { mobilePages: [{kind:'album',albumKey:'one'}] } } },
    handleGalleryBootstrapPopState: () => { refreshes += 1; },
  });
  context.cleanupMobilePage = () => null;
  context.syncMobilePageShell = () => {};
  vm.runInContext("mobilePageState.pages.push({kind:'album',albumKey:'one'}, {kind:'cover-lookup',albumKey:'one'});", context);
  assert.equal(context.handleMobilePagePopState(), true);
  assert.equal(refreshes, 0);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 1);
});

test('shared gallery popstate forwards retained-scroll options to the existing request owner', () => {
  const calls = [], options = { preserveScroll: true };
  const context = load('bootstrap-gallery-event-handlers.js', {
    syncGalleryMainStateFromLocation: () => calls.push('location'),
    getBrowserLocationHref: () => 'https://example.test/?q=After+the+Rain',
    parseBrowserUrlState: (href) => ({ q: new URL(href, 'https://example.test').searchParams.get('q') || '' }),
    buildUrl: (view) => `/?q=${encodeURIComponent(view.q || '')}`,
    fetchAndRender: (...args) => calls.push(args),
  });
  context.handleGalleryBootstrapPopState(options);
  assert.equal(calls[0], 'location');
  assert.equal(calls[1][0], 'https://example.test/?q=After+the+Rain');
  assert.equal(calls[1][1], false);
  assert.equal(calls[1][2], options);
});

test('direct or reloaded mobile Back restores the gallery when there is no traversable parent entry', () => {
  const calls = [];
  const context = load('mobile-navigation.js', {
    window: { history: { state: { albumHavenNavigationPosition: 4 } } },
    handleGalleryBootstrapPopState: options => calls.push(['parent', options.preserveScroll]),
  });
  context.cleanupMobilePage = () => null;
  context.writeMobilePageHistory = mode => calls.push(['history', mode]);
  context.syncMobilePageShell = () => calls.push(['shell']);
  vm.runInContext("mobilePageState.pages.push({kind:'album',albumKey:'one',parentPosition:4});", context);
  assert.equal(context.dismissMobilePage('album'), true);
  assert.deepEqual(calls, [['history', 'replace'], ['shell'], ['parent', true]]);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 0);
});

test('fallback Back to another mobile page leaves its background gallery alone', () => {
  let refreshes = 0;
  const context = load('mobile-navigation.js', {
    window: { history: { state: {} } },
    handleGalleryBootstrapPopState: () => { refreshes += 1; },
  });
  context.cleanupMobilePage = () => null;
  context.writeMobilePageHistory = () => {};
  context.syncMobilePageShell = () => {};
  vm.runInContext("mobilePageState.pages.push({kind:'album',albumKey:'one'}, {kind:'cover-lookup',albumKey:'one'});", context);
  assert.equal(context.dismissMobilePage('cover-lookup'), true);
  assert.equal(refreshes, 0);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 1);
});


test('mobile parent scroll position is captured once and survives reload and responsive promotion', () => {
  const context = load('mobile-navigation.js');
  const descriptor = {kind:'album', albumKey:'one'};
  const initial = context.resolveMobileParentScrollPosition(descriptor, null, {}, {scrollTop:180, scrollLeft:0});
  assert.equal(initial.scrollTop, 180);
  const previous = {...descriptor, parentScrollPosition:initial};
  const moved = {scrollTop:1400, scrollLeft:0};
  assert.equal(context.resolveMobileParentScrollPosition(descriptor, previous, {}, moved).scrollTop, 180);
  assert.equal(context.resolveMobileParentScrollPosition(descriptor, null, {mobilePages:[previous]}, moved).scrollTop, 180);
  assert.equal(context.resolveMobileParentScrollPosition(descriptor, null, {}, null), null);
  assert.equal(context.resolveMobileParentScrollPosition(descriptor, null, {}, {scrollTop:NaN, scrollLeft:0}), null);
});

test('mobile album navigation retains the first captured semantic gallery anchor', () => {
  const context = load('mobile-navigation.js');
  const descriptor = { kind: 'album', albumKey: 'one' };
  const captured = {
    albumKey: 'visible-album',
    sectionOccurrenceKey: 'artist:visible',
    offsetTop: 16,
    scrollTop: 640,
    scrollLeft: 0,
  };
  const later = { ...captured, albumKey: 'different-album', scrollTop: 1280 };

  assert.deepEqual(
    { ...context.resolveMobileParentScrollAnchor(descriptor, null, {}, captured) },
    captured,
  );
  assert.deepEqual(
    { ...context.resolveMobileParentScrollAnchor(
      descriptor,
      { ...descriptor, parentScrollAnchor: captured },
      {},
      later,
    ) },
    captured,
  );
});

test('mobile gallery return restores saved coordinates before refreshing through the existing request owner', () => {
  const calls = [];
  const position = {scrollTop:0, scrollLeft:0};
  const context = load('mobile-navigation.js', {
    virtualGrid: {restoreOwnedAbsoluteScrollPosition: value => { calls.push(['position',value]); return true; }, render: force => calls.push(['render',force])},
    handleGalleryBootstrapPopState: options => calls.push(['request',options]),
  });
  context.restoreMobileGalleryParent({parentScrollPosition:position});
  assert.equal(calls[0][1], position);
  assert.deepEqual(calls[1], ['render',true]);
  assert.equal(calls[2][1].preserveScroll,true);
  assert.equal(calls[2][1].preserveAbsoluteScroll,true);
  assert.equal(calls[2][1].absoluteScrollPositionApplied,true);
  assert.equal(calls[2][1].absoluteScrollPosition,position);
});

test('mobile album return restores the captured gallery anchor before refreshing', () => {
  const calls = [];
  let queuedAbsoluteRestore = null;
  const position = { scrollTop: 720, scrollLeft: 0 };
  const anchor = {
    albumKey: 'album-at-viewport-top',
    sectionOccurrenceKey: 'artist:example',
    offsetTop: 12,
    scrollTop: 720,
    scrollLeft: 0,
  };
  const context = load('mobile-navigation.js', {
    virtualGrid: {
      restoreOwnedAbsoluteScrollPosition: value => {
        calls.push(['position', value]);
        queuedAbsoluteRestore = () => calls.push(['stale-position', value]);
        return true;
      },
      render: force => calls.push(['render', force]),
      restoreOwnedScrollAnchor: value => calls.push(['anchor', value]),
      getUserScrollIntentGeneration: () => 7,
    },
    handleGalleryBootstrapPopState: options => calls.push(['request', options]),
  });

  context.restoreMobileGalleryParent({
    parentScrollPosition: position,
    parentScrollAnchor: anchor,
  });

  assert.deepEqual(calls.slice(0, 2), [
    ['render', true],
    ['anchor', anchor],
  ]);
  assert.equal(queuedAbsoluteRestore, null, 'semantic restoration must not leave an absolute RAF owner');
  assert.equal(calls[2][0], 'request');
  assert.equal(calls[2][1].semanticScrollAnchor, anchor);
  assert.equal(calls[2][1].semanticScrollOwnerGeneration, 7);
  assert.equal(calls[2][1].preserveMountedGalleryChildren, true);
});

test('mobile album return re-applies the semantic anchor after the gallery layout frame', () => {
  const frames = [];
  const restored = [];
  let chromeUpdates = 0;
  const anchor = {
    albumKey: 'album-at-viewport-top',
    sectionOccurrenceKey: 'artist:example',
    offsetTop: 12.375,
    scrollTop: 720,
    scrollLeft: 0,
  };
  const context = load('mobile-navigation.js', {
    requestAnimationFrame: callback => { frames.push(callback); return frames.length; },
    virtualGrid: {
      render() {},
      restoreOwnedScrollAnchor: value => restored.push(value),
      getUserScrollIntentGeneration: () => 7,
    },
    updateGalleryMainChrome() { chromeUpdates += 1; },
    handleGalleryBootstrapPopState() {},
  });

  context.restoreMobileGalleryParent({ parentScrollAnchor: anchor });

  assert.deepEqual(restored, [anchor]);
  assert.equal(chromeUpdates, 0);
  assert.equal(frames.length, 1);
  frames.shift()();
  assert.deepEqual(restored, [anchor, anchor]);
  assert.equal(chromeUpdates, 1,
    'the final semantic-anchor frame must synchronize chrome to the restored artist');
});

test('mobile album return does not re-apply the semantic anchor after user scroll ownership changes', () => {
  const frames = [];
  const restored = [];
  let userScrollGeneration = 7;
  const anchor = {
    albumKey: 'album-at-viewport-top',
    sectionOccurrenceKey: 'artist:example',
    offsetTop: 12.375,
    scrollTop: 720,
    scrollLeft: 0,
  };
  const context = load('mobile-navigation.js', {
    requestAnimationFrame: callback => { frames.push(callback); return frames.length; },
    virtualGrid: {
      render() {},
      restoreOwnedScrollAnchor: value => restored.push(value),
      getUserScrollIntentGeneration: () => userScrollGeneration,
    },
    handleGalleryBootstrapPopState() {},
  });

  context.restoreMobileGalleryParent({ parentScrollAnchor: anchor });
  userScrollGeneration += 1;
  frames.shift()();

  assert.deepEqual(restored, [anchor]);
});

test('mobile album return does not restore a stale anchor at another history position', () => {
  const calls = [];
  const context = load('mobile-navigation.js', {
    window: { history: { state: { albumHavenNavigationPosition: 8 } } },
    virtualGrid: {
      restoreOwnedScrollAnchor: value => calls.push(['anchor', value]),
    },
    handleGalleryBootstrapPopState: options => calls.push(['request', options]),
  });

  context.restoreMobileGalleryParent({
    parentPosition: 7,
    parentScrollAnchor: {
      albumKey: 'stale-album',
      scrollTop: 720,
      scrollLeft: 0,
    },
  });

  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], 'request');
  assert.equal(calls[0][1].preserveScroll, true);
});

test('both history Back and direct Back restore the root page viewport, not a hidden gallery position', () => {
  for (const traversal of [false,true]) {
    const calls = [];
    const position = {scrollTop:64,scrollLeft:0};
    const context = load('mobile-navigation.js', {
      window:{history:{state:{mobilePages:[]}}},
      restorePosition:position,
    });
    context.cleanupMobilePage = () => null;
    context.syncMobilePageShell = () => {};
    context.writeMobilePageHistory = () => {};
    context.restoreMobileGalleryParent = page => calls.push(page.parentScrollPosition);
    vm.runInContext("mobilePageState.pages.push({kind:'album',albumKey:'one',parentScrollPosition:restorePosition});",context);
    if(traversal) context.handleMobilePagePopState();
    else context.dismissMobilePage('album');
    assert.equal(calls.length,1);
    assert.equal(calls[0],position);
  }
});

test('closing mobile Album Details opened from Notifications restores the drawer', () => {
  let renders = 0;
  let restores = 0;
  const context = load('mobile-navigation.js', {
    document: { getElementById: () => null },
    state: {
      coverLookup: {
        drawerOpen: false,
        drawerScrollTop: 384,
        returnToDrawerAfterAlbumDetails: true,
      },
    },
    closeTrackModal() {},
    renderCoverLookupDrawer() { renders += 1; },
    restoreCoverLookupDrawerScroll() { restores += 1; },
  });

  context.cleanupMobilePage({ kind: 'album' });

  assert.equal(context.state.coverLookup.drawerOpen, true);
  assert.equal(context.state.coverLookup.drawerScrollTop, 384);
  assert.equal(context.state.coverLookup.returnToDrawerAfterAlbumDetails, false);
  assert.equal(renders, 1);
  assert.equal(restores, 1);
});

test('mobile page presentation round-trips the same surfaces and parent stack without closing or rewriting history', () => {
  function node(attributes = {}) {
    const classes = new Set();
    return { hidden: false, inert: false, dataset: {}, slot: 'desktop', attributes: { ...attributes },
      classList: { contains: name => classes.has(name), add: name => classes.add(name), remove: name => classes.delete(name),
        toggle(name, on) { if (on) classes.add(name); else classes.delete(name); } },
      getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; },
      setAttribute(name, value) { this.attributes[name] = value; }, removeAttribute(name) { delete this.attributes[name]; },
      getClientRects() { return this.hidden ? [] : [{}]; },
    };
  }
  const ids = ['shell-main-surface', 'mobile-page-header', 'mobile-page-outlet', 'mobile-back-button',
    'mobile-library-button', 'mobile-page-title', 'mobile-page-summary', 'mobile-settings-actions', 'mobile-settings-button'];
  const nodes = Object.fromEntries(ids.map(id => [id, node()]));
  const album = nodes['track-modal'] = node({ role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Original album' });
  const settings = nodes['utility-modal'] = node({ role: 'dialog', 'aria-modal': 'true' });
  nodes['mobile-page-outlet'].appendChild = surface => { surface.slot = 'mobile'; };
  const body = node();
  // Earlier hidden modal wrappers leave their inner aria-modal dialog in the DOM.
  const hiddenEarlierDialog = node({ role: 'dialog', 'aria-modal': 'true' });
  hiddenEarlierDialog.getClientRects = () => [];
  let closes = 0;
  const context = load('mobile-navigation.js', {
    document: { body, getElementById: id => nodes[id], querySelectorAll: () =>
      [hiddenEarlierDialog, settings, album].filter(surface => surface.getAttribute('aria-modal') === 'true' && !surface.hidden) },
    window: { innerWidth: 390, history: { replaceState() { throw Error('resize must not replace history'); },
      pushState() { throw Error('resize must not push history'); } } },
  });
  // Native Close and Escape both enter this same existing modal owner.
  context.closeTrackModal = () => {
    if (context.dismissMobilePage('album')) return;
    closes++; album.hidden = true;
  };
  context.syncMobileAlbumHeader = context.syncMobileLoopHeader = () => {};
  context.surfaces = { album, utilities: settings };
  vm.runInContext(`
    mobilePageState.pages.push({ kind: 'utilities', title: 'Settings', parentPosition: 2 },
      { kind: 'album', title: 'Album', albumKey: 'one', parentPosition: 3 });
    for (const [kind, dialog] of Object.entries(surfaces)) {
      mobilePageState.originals.set(kind, { dialog, role: dialog.getAttribute('role'),
        modal: dialog.getAttribute('aria-modal'), label: dialog.getAttribute('aria-label'),
        placeholder: { before(element) { element.slot = 'desktop'; }, replaceWith(element) { element.slot = 'desktop'; } } });
    }
  `, context);
  const initialPages = vm.runInContext('mobilePageState.pages', context);
  for (const width of [390, 1440, 390]) {
    context.window.innerWidth = width;
    context.syncMobilePageShell();
    const mobile = width <= 900;
    assert.equal(album.slot, mobile ? 'mobile' : 'desktop');
    assert.equal(settings.slot, mobile ? 'mobile' : 'desktop');
    assert.equal(album.getAttribute('role'), mobile ? 'region' : 'dialog');
    assert.equal(album.getAttribute('aria-modal'), mobile ? null : 'true');
    assert.equal(album.getAttribute('aria-label'), mobile ? 'Album details' : 'Original album');
    assert.equal(settings.getAttribute('aria-label'), mobile ? 'Settings' : null);
    assert.equal(album.classList.contains('is-mobile-page'), mobile);
    assert.equal(album.hidden, false);
    assert.equal(settings.hidden, mobile);
    assert.equal(settings.inert, mobile);
    assert.equal(nodes['mobile-page-header'].hidden, !mobile);
    assert.equal(nodes['shell-main-surface'].classList.contains('has-mobile-page'), mobile);
    assert.equal(body.classList.contains('modal-open'), !mobile);
    assert.equal(vm.runInContext('mobilePageState.pages', context), initialPages);
    assert.equal(vm.runInContext('mobilePageState.pages[1].parentPosition', context), 3);
    assert.equal(closes, 0);
  }
  context.window.innerWidth = 1440;
  context.syncMobilePageShell();
  let dismissalWrites = 0;
  context.writeMobilePageHistory = mode => { assert.equal(mode, 'replace'); dismissalWrites++; };
  context.closeTrackModal();
  assert.equal(closes, 1);
  assert.equal(dismissalWrites, 1);
  assert.equal(album.hidden, true);
  assert.equal(album.slot, 'desktop');
  assert.equal(vm.runInContext("mobilePageState.originals.has('album')", context), false);
  context.window.innerWidth = 390;
  context.syncMobilePageShell();
  assert.equal(album.hidden, true);
  assert.equal(album.slot, 'desktop');
  assert.equal(settings.slot, 'mobile');
  assert.equal(settings.hidden, false);
  assert.equal(vm.runInContext("mobilePageState.pages.some(page => page.kind === 'album')", context), false);
  assert.equal(closes, 1);
  assert.equal(dismissalWrites, 1);
});

test('canonical mobile parent route distinguishes root Gallery, Home and explicit All Artists through history', () => {
  const context = load('mobile-navigation.js');
  vm.runInContext(fs.readFileSync(path.join(runtime, 'view-state-helpers.js'), 'utf8'), context);
  context.URLSearchParams = URLSearchParams;
  const descriptor = { kind: 'album', albumKey: 'one' };
  for (const [view, expected] of [
    [{ surface: { active: 'albums' } }, '/albums'],
    [{ surface: { active: 'home' } }, '/'],
    [{ surface: { active: 'albums' }, all_artists_active: true }, '/albums?all_artists=1'],
  ]) {
    const url = context.buildUrl(view);
    assert.equal(url, expected);
    assert.equal(context.resolveMobileParentViewUrl(descriptor, null, {}, url), expected);
    const saved = { ...descriptor, parentViewUrl: expected };
    assert.equal(context.resolveMobileParentViewUrl(descriptor, null, { mobilePages: [saved] }, '/?q=unrelated'), expected);
    assert.equal(context.resolveMobileParentViewUrl(descriptor, saved, {}, '/?q=unrelated'), expected);
  }
  assert.equal(context.resolveMobileParentViewUrl(descriptor, null,
    { mobilePages: [{ kind: 'album', albumKey: 'other', parentViewUrl: '/?q=wrong' }] }, '/'), '/');
});

test('gallery return retires every retained mobile page topmost first and is a no-op without pages', () => {
  const calls = [];
  const context = load('mobile-navigation.js');
  context.cleanupMobilePage = descriptor => calls.push(`cleanup:${descriptor.kind}`);
  context.syncMobilePageShell = () => calls.push('sync-shell');
  context.writeMobilePageHistory = mode => calls.push(`history:${mode}`);
  context.syncMobileHome = () => calls.push('sync-home');
  vm.runInContext("mobilePageState.pages.push({ kind: 'utilities' }, { kind: 'album', albumKey: 'a::b' })", context);

  assert.equal(context.returnMobilePagesToGallery(), true);
  assert.deepEqual(calls, ['cleanup:album', 'cleanup:utilities', 'sync-shell', 'history:replace', 'sync-home']);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 0);

  calls.length = 0;
  assert.equal(context.returnMobilePagesToGallery(), false);
  assert.deepEqual(calls, []);
});

test('desktop Loose Tracks owns a reloadable URL with Back and Forward history', () => {
  const location = { href: 'https://example.test/?surface=albums' };
  let pushedUrl = '';
  const history = {
    state: {},
    pushState(snapshot, _title, url) {
      this.state = snapshot;
      pushedUrl = String(url);
      location.href = new URL(url, location.href).href;
    },
  };
  const nonAlbum = {};
  const restored = [];
  const context = load('mobile-navigation.js', {
    URL,
    window: { innerWidth: 1180, location, history },
    document: { getElementById: id => id === 'non-album-modal' ? nonAlbum : null },
    state: { view: { surface: { active: 'albums' } }, ui: {}, status: {} },
    buildUrl: () => '/?surface=albums',
    mobileGalleryParentIsSettled: () => false,
    captureMobileParentGalleryAnchorArtist: () => '',
    closeArtistsDrawer() {},
    closeGalleryMainSurface() {},
  });
  context.syncMobilePageShell = () => {};
  context.cleanupMobilePage = descriptor => restored.push(`closed:${descriptor.kind}`);
  context.restoreMobileGalleryParent = () => {};
  context.openNonAlbumModal = options => {
    restored.push(`non-album:${options.libraryWide}`);
    context.presentMobilePage({ kind: 'non-album', albumKey: '', libraryWide: options.libraryWide });
  };

  assert.equal(context.presentMobilePage({ kind: 'non-album', albumKey: '', libraryWide: true }), true);
  assert.equal(new URL(pushedUrl).searchParams.get('mobile_page'), null);
  assert.equal(new URL(pushedUrl).searchParams.get('loose_tracks'), null);
  assert.equal(new URL(pushedUrl).pathname, '/loose-tracks');
  assert.equal(new URL(pushedUrl).searchParams.has('surface'), false);
  const forwardState = history.state;

  history.state = {};
  assert.equal(context.handleMobilePagePopState(), true);
  assert.deepEqual(restored, ['closed:non-album']);

  history.state = forwardState;
  assert.equal(context.handleMobilePagePopState(), true);
  assert.deepEqual(restored, ['closed:non-album', 'non-album:true']);

  // Owner HISTORY-01 (2026-12-05): a step to the same page under another search (one cleared there) shows that
  // search; the same search changes nothing.
  const galleryPops = [];
  context.handleGalleryBootstrapPopState = () => galleryPops.push(location.href);
  context.parseCurrentBrowserUrlState = () => ({ query: new URL(location.href).searchParams.get('q') || '' });
  location.href = 'https://example.test/loose-tracks?q=lambada';
  assert.equal(context.handleMobilePagePopState(), true);
  context.state.view.query = 'lambada';
  assert.equal(context.handleMobilePagePopState(), true);
  assert.deepEqual(galleryPops, ['https://example.test/loose-tracks?q=lambada']);
  assert.deepEqual(restored, ['closed:non-album', 'non-album:true'], 'the page itself stays open');
});

test('desktop copied Loose Tracks URL restores through the existing page route', () => {
  const restored = [];
  const context = load('mobile-navigation.js', {
    URL,
    window: {
      innerWidth: 1180,
      location: { href: 'https://example.test/loose-tracks' },
    },
    openNonAlbumModal: options => restored.push(`non-album:${options.libraryWide}`),
    getMobileLoopPage: () => null,
  });
  context.writeMobilePageHistory = mode => restored.push(mode);

  context.restoreMobilePageFromUrl();

  assert.deepEqual(restored, ['non-album:true', 'replace']);
});

test('mobile parent restoration retains the transient root gallery anchor outside the canonical URL', () => {
  const descriptor = { kind: 'album', albumKey: 'doombound' };
  const context = load('mobile-navigation.js');

  assert.equal(
    context.resolveMobileParentGalleryAnchorArtist(descriptor, null, {}, 'Battlelore'),
    'Battlelore',
  );
  assert.equal(
    context.resolveMobileParentGalleryAnchorArtist(
      descriptor,
      { ...descriptor, parentGalleryAnchorArtist: 'Battlelore' },
      {},
      '3 Inches of Blood',
    ),
    'Battlelore',
  );

  const calls = [];
  const position = { scrollTop: 320, scrollLeft: 0 };
  const scrollAnchor = {
    albumKey: 'album-below-battlelore',
    sectionOccurrenceKey: 'artist:later',
    offsetTop: 0,
    scrollTop: 320,
    scrollLeft: 0,
  };
  const restoreContext = load('mobile-navigation.js', {
    virtualGrid: {
      restoreOwnedAbsoluteScrollPosition: value => {
        calls.push(['position', value]);
        return true;
      },
      render: force => calls.push(['render', force]),
      restoreOwnedScrollAnchor: value => calls.push(['anchor', value]),
    },
    handleGalleryBootstrapPopState: options => calls.push(options),
  });
  restoreContext.restoreMobileGalleryParent({
    parentViewUrl: '/?surface=albums&all_artists=1',
    parentGalleryAnchorArtist: 'Battlelore',
    parentScrollPosition: position,
    parentScrollAnchor: scrollAnchor,
  });
  assert.deepEqual(calls.slice(0, 2), [
    ['render', true],
    ['anchor', scrollAnchor],
  ]);
  assert.equal(calls[2].parentViewUrl, '/?surface=albums&all_artists=1');
  assert.equal(calls[2].galleryAnchorArtist, 'Battlelore');
  assert.equal(calls[2].preserveScroll, true);
  assert.equal(calls[2].semanticScrollAnchor, scrollAnchor);
  assert.equal(calls[2].preserveAbsoluteScroll, undefined);
  assert.equal(calls[2].absoluteScrollPosition, undefined);
  assert.equal(calls.length, 3);
});

test('mobile album capture drops a transient jump anchor after ordinary gallery scrolling', () => {
  let rowsTop = 98;
  const scroll = {
    clientTop: 2,
    getBoundingClientRect: () => ({ top: 96, bottom: 780 }),
  };
  const section = {
    querySelector: selector => (
      selector === '.artist-rows'
        ? { getBoundingClientRect: () => ({ top: rowsTop }) }
        : { getBoundingClientRect: () => ({ top: rowsTop }) }
    ),
  };
  const header = { getAttribute: () => 'Battlelore', closest: () => section };
  const context = load('mobile-navigation.js', {
    state: {
      view: {
        gallery_page: {
          anchor_artist: 'Battlelore',
          anchor_group_artist: 'Battlelore',
        },
      },
    },
    document: {
      getElementById: id => id === 'albums-scroll' ? scroll : null,
      querySelectorAll: () => [header],
    },
  });

  assert.equal(context.captureMobileParentGalleryAnchorArtist(), 'Battlelore');
  rowsTop = 99;
  assert.equal(context.captureMobileParentGalleryAnchorArtist(), '',
    'one pixel of user-owned movement must end transient jump ownership');
  rowsTop = 240;
  assert.equal(context.captureMobileParentGalleryAnchorArtist(), '');
});

test('mobile Back restores the exact departure anchor after one-pixel movement from a jump', () => {
  const calls = [];
  const departureAnchor = {
    albumKey: 'album-after-one-pixel-scroll',
    sectionOccurrenceKey: 'artist:battlelore',
    offsetTop: 1,
    scrollTop: 321,
    scrollLeft: 0,
  };
  const jumpAnchor = {
    albumKey: 'battlelore-album',
    sectionOccurrenceKey: 'artist:battlelore',
    offsetTop: 0,
    scrollTop: 320,
    scrollLeft: 0,
  };
  const context = load('mobile-navigation.js', {
    state: {
      view: {
        gallery_page: {
          anchor_artist: 'Battlelore',
          anchor_group_artist: 'Battlelore',
        },
      },
    },
    virtualGrid: {
      scrollToArtist: artist => {
        calls.push(['align', artist]);
        return true;
      },
      captureScrollAnchor: () => jumpAnchor,
      render: force => calls.push(['render', force]),
      restoreOwnedScrollAnchor: anchor => calls.push(['anchor', anchor]),
      getUserScrollIntentGeneration: () => 9,
    },
    stabilizeRootGalleryArtistAlignment: artist => calls.push(['stabilize', artist]),
    handleGalleryBootstrapPopState: options => calls.push(['request', options]),
  });

  context.restoreMobileGalleryParent({
    parentViewUrl: '/?surface=albums&all_artists=1',
    parentGalleryAnchorArtist: 'Battlelore',
    parentScrollPosition: { scrollTop: 321, scrollLeft: 0 },
    parentScrollAnchor: departureAnchor,
  });

  const restored = calls.find(call => call[0] === 'anchor');
  const request = calls.find(call => call[0] === 'request');
  assert.equal(restored[1], departureAnchor);
  assert.equal(request[1].semanticScrollAnchor, departureAnchor);
});

test('mobile Back reconciles an unproven transient artist after optimistic alignment', () => {
  const calls = [];
  const jumpAnchor = {
    albumKey: 'battlelore-album',
    sectionOccurrenceKey: 'artist:battlelore',
    offsetTop: 0,
    scrollTop: 320,
    scrollLeft: 0,
  };
  const context = load('mobile-navigation.js', {
    state: {
      view: {
        gallery_page: {
          anchor_artist: 'Battlelore',
          anchor_group_artist: 'Battlelore (canonical)',
        },
      },
    },
    virtualGrid: {
      scrollToArtist: artist => {
        calls.push(['align', artist]);
        return true;
      },
      captureScrollAnchor: () => jumpAnchor,
      getUserScrollIntentGeneration: () => 9,
    },
    stabilizeRootGalleryArtistAlignment: artist => calls.push(['stabilize', artist]),
    handleGalleryBootstrapPopState: options => calls.push(options),
  });

  context.restoreMobileGalleryParent({
    parentViewUrl: '/?surface=albums&all_artists=1',
    parentGalleryAnchorArtist: 'Battlelore',
    parentScrollPosition: { scrollTop: 320, scrollLeft: 0 },
  });

  assert.deepEqual(calls.slice(0, 2), [
    ['align', 'Battlelore (canonical)'],
    ['stabilize', 'Battlelore (canonical)'],
  ]);
  assert.equal(calls[2].preserveScroll, true);
  assert.equal(calls[2].preserveMountedGalleryChildren, true);
  assert.equal(calls[2].semanticScrollAnchor, jumpAnchor);
  assert.equal(calls[2].semanticScrollOwnerGeneration, 9);
  assert.equal(calls[2].parentViewUrl, '/?surface=albums&all_artists=1');
  assert.equal(calls[2].galleryAnchorArtist, 'Battlelore');
  assert.equal(calls.length, 3);
});

test('mobile Back reloads a missing retained artist without pushing gallery history', () => {
  const calls = [];
  const context = load('mobile-navigation.js', {
    state: {
      view: {
        gallery_page: {
          anchor_artist: 'Battlelore',
          anchor_group_artist: 'Battlelore (canonical)',
        },
      },
    },
    virtualGrid: {
      scrollToArtist: artist => {
        calls.push(['align', artist]);
        return false;
      },
    },
    stabilizeRootGalleryArtistAlignment: artist => calls.push(['stabilize', artist]),
    handleGalleryBootstrapPopState: options => calls.push(['reload', options]),
  });

  context.restoreMobileGalleryParent({
    parentViewUrl: '/?surface=albums&all_artists=1',
    parentGalleryAnchorArtist: 'Battlelore',
    parentScrollPosition: { scrollTop: 320, scrollLeft: 0 },
  });

  assert.deepEqual(calls[0], ['align', 'Battlelore (canonical)']);
  assert.equal(calls[1][0], 'reload');
  assert.equal(calls[1][1].preserveScroll, false);
  assert.equal(calls[1][1].parentViewUrl, '/?surface=albums&all_artists=1');
  assert.equal(calls[1][1].galleryAnchorArtist, 'Battlelore');
  assert.equal(calls.length, 2);
});

test('nested mobile presentation inherits the root canonical route without creating another history entry', () => {
  const context = load('mobile-navigation.js', {
    window: { innerWidth: 390, history: { state: { albumHavenNavigationPosition: 3 } } },
    document: { getElementById: () => ({}) }, state: { view: {} },
    buildUrl: () => { throw new Error('Nested pages must inherit the retained root route'); },
  });
  context.syncMobilePageShell = () => {};
  context.writeMobilePageHistory = () => { throw new Error('Same page presentation must not push history'); };
  vm.runInContext("mobilePageState.pages.push({kind:'album',albumKey:'one',parentViewUrl:'/?surface=albums'}, {kind:'cover-lookup',albumKey:'one'});", context);
  // Already presented on mobile, so its original surface is registered.
  vm.runInContext("mobilePageState.originals.set('cover-lookup', {});", context);
  assert.equal(context.presentMobilePage({ kind: 'cover-lookup', albumKey: 'one' }), true);
  assert.equal(vm.runInContext('mobilePageState.pages[1].parentViewUrl', context), '/?surface=albums');
});

test('mobile popstate restores canonical route and scroll only at the immediate parent destination', () => {
  for (const destination of [1, 2]) {
    const calls = [], restored = [];
    const context = load('mobile-navigation.js', {
      window: { history: { state: { albumHavenNavigationPosition: destination, mobilePages: [] } } },
      virtualGrid: { restoreOwnedAbsoluteScrollPosition: position => { restored.push(position.scrollTop); return true; }, render() {} },
      syncGalleryMainStateFromLocation() {}, getBrowserLocationHref: () => '/?q=Gallery+A',
      parseBrowserUrlState: (href) => ({ q: new URL(href, 'https://example.test').searchParams.get('q') || '' }),
      buildUrl: (view) => `/?q=${encodeURIComponent(view.q || '')}`,
      fetchAndRender: (...args) => calls.push(args),
    });
    vm.runInContext(fs.readFileSync(path.join(runtime, 'bootstrap-gallery-event-handlers.js'), 'utf8'), context);
    context.cleanupMobilePage = () => null;
    context.syncMobilePageShell = () => {};
    vm.runInContext("mobilePageState.pages.push({kind:'album',albumKey:'one',parentPosition:2,parentViewUrl:'/?surface=albums&q=Gallery+B',parentScrollPosition:{scrollTop:800,scrollLeft:0}});", context);
    assert.equal(context.handleMobilePagePopState(), true);
    assert.equal(calls[0][0], destination === 2 ? '/?surface=albums&q=Gallery+B' : '/?q=Gallery+A');
    assert.equal(calls[0][1], false);
    assert.deepEqual(restored, destination === 2 ? [800] : []);
  }
});

test('canonical parent restoration uses one route for Gallery controls and its data request', () => {
  const calls = [];
  const context = load('bootstrap-gallery-event-handlers.js', {
    syncGalleryMainStateFromLocation: url => calls.push(['controls', url]),
    getBrowserLocationHref: () => '/?gallery_display=list',
    fetchAndRender: url => calls.push(['data', url]),
  });
  context.handleGalleryBootstrapPopState({ parentViewUrl: '/?surface=albums&artist=Northlight' });
  assert.deepEqual(calls, [['controls', '/?surface=albums&artist=Northlight'], ['data', '/?surface=albums&artist=Northlight']]);
});

test('anchored parent restoration reloads the same root window without exposing the anchor in browser history', () => {
  const calls = [];
  const context = load('bootstrap-gallery-event-handlers.js', {
    URLSearchParams,
    syncGalleryMainStateFromLocation: url => calls.push(['controls', url]),
    getBrowserLocationHref: () => '/?surface=albums&all_artists=1',
    parseBrowserUrlState: () => ({ surface: { active: 'albums' }, all_artists_active: true }),
    buildApiUrl: (_view, options) => `/view-data?surface=albums&all_artists=1&gallery_anchor_artist=${encodeURIComponent(options.galleryAnchorArtist)}`,
    fetchAndRender: (url, push, options) => calls.push(['data', url, push, options]),
  });
  const options = {
    parentViewUrl: '/?surface=albums&all_artists=1',
    galleryAnchorArtist: 'Battlelore',
  };

  context.handleGalleryBootstrapPopState(options);

  assert.deepEqual(calls[0], ['controls', '/?surface=albums&all_artists=1']);
  assert.deepEqual(calls[1].slice(0, 3), [
    'data',
    '/view-data?surface=albums&all_artists=1&gallery_anchor_artist=Battlelore',
    false,
  ]);
  assert.equal(calls[1][3], options);
});

// Owner decision (2026-11-28): file mutations are blocked only while the phone layout is shown; a wide mobile
// client (a tablet at 1180 px) shows the desktop layout and keeps them.
for (const [width, blocked] of [[390, true], [1180, false]]) test(`mobile duplicate Folder action is ${blocked ? 'unavailable' : 'available'} at ${width}px while Files browsing stays intact`, () => {
  const captures = [];
  const context = load('mobile-navigation.js', {
    URL,
    window: { innerWidth: width, location: { href: 'https://example.test/?surface=albums' },
      AlbumHavenDevicePreferences: { profile: () => 'mobile', read: (_key, fallback) => fallback },
      addEventListener() {}, matchMedia: () => ({ addEventListener() {} }) },
    document: { getElementById: id => id === 'mobile-navigation' ? {} : null, createComment: () => ({}),
      addEventListener: (name, handler, capture) => { if (name === 'click' && capture) captures.push(handler); },
      documentElement: { dataset: {}, style: { setProperty() {} } } },
    state: { utility: { activeTab: 'appearance' } },
  });
  context.promoteVisibleMobileDialogs = () => {};
  context.initMobileNavigation();
  const click = selector => {
    let prevented = false, stopped = false;
    const event = { target: { closest: selectors => selectors.split(',').map(item => item.trim()).includes(selector) ? {} : null },
      preventDefault() { prevented = true; }, stopImmediatePropagation() { stopped = true; } };
    captures.forEach(handler => handler(event));
    return { prevented, stopped };
  };
  assert.deepEqual(click('[data-open-track-modal-duplicate-folder]'), { prevented: blocked, stopped: blocked });
  assert.deepEqual(click('[data-track-duplicate-source-index]'), { prevented: false, stopped: false });
  const css = fs.readFileSync(path.join(runtime, '../../css/mobile-layout.css'), 'utf8');
  // Hidden by the phone layout's width, never by the device profile.
  assert.doesNotMatch(css, /data-client-profile="mobile"\][^{]*#track-modal-edit-tags/);
  const hidden = css.match(/@media \(max-width: 900px\) \{ :is\(([^)]+)\) \{ display: none !important; \} \}/)[1];
  assert.ok(hidden.includes('[data-open-track-modal-duplicate-folder]'));
  assert.ok(hidden.includes('#track-modal-edit-tags') && hidden.includes('#track-modal-folder'));
  assert.equal(hidden.includes('[data-track-duplicate-source-index]'), false);
});

test('mobile action controls preserve a 40px touch target at phone width', () => { const css = fs.readFileSync(path.join(runtime, '../../css/mobile-layout.css'), 'utf8'); const actionRule = css.match(/\.mobile-bar-action\s*\{[^}]*flex:\s*0\s+0\s+40px[^}]*\}/)?.[0] || ''; assert.notEqual(actionRule, ''); }); test('mobile gallery geometry keeps requested one, two, and three-column taps within the viewport', () => {
  for (const [viewportWidth, availableWidth] of [[320, 296], [390, 366], [480, 456]]) {
    for (const columns of [1, 2, 3]) {
      const geometry = preferences.resolveMobileGalleryGeometry({ viewportWidth, availableWidth, columns, gap: 12 });
      assert.equal(geometry.columns, columns);
      assert.ok(geometry.cardTrackWidth >= 0);
      assert.ok(geometry.cardTrackWidth * columns + 12 * (columns - 1) <= availableWidth);
    }
  }
});

test('mobile gallery cards do not move when touch hover or focus changes during scroll', () => {
  const css = fs.readFileSync(path.join(runtime, '../../css/mobile-layout.css'), 'utf8');
  assert.match(
    css,
    /\.album-card:is\(:hover, :has\(:focus-visible\)\)\s*\{[^}]*transform:\s*none;/,
  );
});

test('mobile album Cover Lookup keeps the full image extractor visible', () => {
  const css = fs.readFileSync(path.join(runtime, '../../css/mobile-layout.css'), 'utf8');
  assert.doesNotMatch(
    css,
    /\.is-mobile-page\s+\.cover-lookup-manual-add[^}]*display:\s*none/,
  );
  assert.doesNotMatch(
    css,
    /\.is-mobile-page\s+:is\(\.cover-lookup-manual-row,\s*\.cover-lookup-manual-actions\)\s*\{[^}]*display:\s*none/,
  );
  assert.doesNotMatch(
    css,
    /\.is-mobile-page\s+\.cover-lookup-results\[data-search-started="false"\][^}]*display:\s*none/,
  );
});

test('notification card status labels stay on one line', () => {
  const css = fs.readFileSync(
    path.join(runtime, '../../css/runtime/cover-lookup-drawer-and-related.css'),
    'utf8',
  );
  const rule = css.match(/\.cover-lookup-task-status-label\s*\{[^}]*\}/)?.[0] || '';
  assert.match(rule, /white-space:\s*nowrap/);
  assert.match(rule, /overflow:\s*hidden/);
  assert.match(rule, /text-overflow:\s*ellipsis/);
});

test('Home names the account and drops all previous artist metadata', () => {
  // Owner (11-09): going back to Home kept the "i" beside the account name, and it opened the last searched band.
  const removed = [];
  const info = { remove: () => removed.push('info') };
  const name = { textContent: 'Folkstone' };
  const summary = { textContent: '2 albums' };
  const metadata = { hidden: false, innerHTML: '<span>singer-songwriter</span>' };
  const bar = {
    parentElement: null,
    before() {},
    hidden: true,
    querySelector: (selector) => ({
      '[data-gallery-context-name]': name,
      '[data-gallery-context-summary]': summary,
      '[data-gallery-context-metadata]': metadata,
      '[data-artist-info-trigger]': info,
      '.gallery-bar__home-tabs': { hidden: false },
      '.gallery-bar__actions': { hidden: false },
    })[selector] || null,
  };
  const host = { dataset: { accountName: 'Rendref', homeMounted: 'true' }, hidden: true, prepend(node) { node.parentElement = host; } };
  const context = load('mobile-home.js', {
    window: { innerWidth: 390, location: { href: 'https://example.test/' } },
    URL,
    state: { view: { query: '', selected_artist: '' }, ui: {} },
    usesMobilePageLayout: () => true,
    showMobileGalleryPinchHint() {},
    document: {
      getElementById: (id) => (id === 'mobile-home' ? host : null),
      querySelector: (selector) => (selector === '[data-gallery-bar-instance="gallery"]' ? bar : null),
      createComment: () => ({ after() {}, parentNode: null }),
    },
  });
  context.syncMobileHome();
  assert.equal(name.textContent, 'Rendref');
  assert.equal(summary.textContent, '');
  assert.equal(metadata.hidden, true);
  assert.equal(metadata.innerHTML, '');
  assert.deepEqual(removed, ['info']);
});

test('Loose Tracks reapplies surface ownership across the mobile breakpoint', () => {
  function node(attributes = {}) {
    const classes = new Set();
    return {
      hidden: false,
      inert: false,
      dataset: {},
      slot: 'desktop',
      attributes: { ...attributes },
      classList: {
        contains: name => classes.has(name),
        add: name => classes.add(name),
        remove: name => classes.delete(name),
        toggle(name, force) {
          if (force) classes.add(name);
          else classes.delete(name);
        },
      },
      getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; },
      setAttribute(name, value) { this.attributes[name] = String(value); },
      removeAttribute(name) { delete this.attributes[name]; },
      appendChild() {},
    };
  }

  const ids = [
    'shell-main-surface', 'mobile-page-header', 'mobile-page-outlet', 'mobile-back-button',
    'mobile-library-button', 'mobile-page-title', 'mobile-page-summary',
    'mobile-settings-actions', 'mobile-settings-button',
  ];
  const nodes = Object.fromEntries(ids.map(id => [id, node()]));
  const surface = nodes['non-album-modal'] = node();
  const dialog = node({ role: 'dialog', 'aria-modal': 'true' });
  surface.querySelector = selector => selector === '.non-album-modal-dialog' ? dialog : null;
  const originalParent = node();
  surface.parentElement = originalParent;
  nodes['mobile-page-outlet'].appendChild = element => {
    element.parentElement = nodes['mobile-page-outlet'];
    element.slot = 'mobile';
  };
  nodes['shell-main-surface'].appendChild = element => {
    element.parentElement = nodes['shell-main-surface'];
    element.slot = 'main';
  };
  const body = node();
  const presentationCalls = [];
  const context = load('mobile-navigation.js', {
    document: {
      body,
      title: 'Album Haven',
      getElementById: id => nodes[id] || null,
      querySelectorAll: () => [],
    },
    window: { innerWidth: 390 },
    originalParent,
    setNonAlbumPagePresentation: (element, open) => {
      presentationCalls.push([element, open]);
      const page = open && context.window.innerWidth > 900 && !element.classList.contains('is-mobile-page');
      element.classList.toggle('non-album-modal--page', page);
      if (page) nodes['shell-main-surface'].appendChild(element);
      if (page) {
        dialog.setAttribute('role', 'region');
        dialog.removeAttribute('aria-modal');
      } else if (!element.classList.contains('is-mobile-page')) {
        dialog.setAttribute('role', 'dialog');
        dialog.setAttribute('aria-modal', 'true');
      }
    },
  });
  context.syncMobileAlbumHeader = () => {};
  context.syncMobileLoopHeader = () => {};
  vm.runInContext(`
    mobilePageState.pages.push({ kind: 'non-album', title: 'Loose Tracks', libraryWide: true });
    mobilePageState.originals.set('non-album', {
      dialog: document.getElementById('non-album-modal').querySelector('.non-album-modal-dialog'),
      role: 'dialog', modal: 'true', label: null,
      placeholder: { before(element) { element.parentElement = originalParent; element.slot = 'desktop'; } },
    });
  `, context);

  context.syncMobilePageShell();
  assert.equal(surface.classList.contains('is-mobile-page'), true);
  assert.equal(surface.classList.contains('non-album-modal--page'), false);
  assert.equal(surface.parentElement, nodes['mobile-page-outlet']);
  assert.equal(surface.slot, 'mobile');
  assert.equal(dialog.getAttribute('role'), 'region');
  assert.equal(dialog.getAttribute('aria-modal'), null);
  assert.deepEqual(presentationCalls.at(-1), [surface, true]);

  context.window.innerWidth = 1440;
  context.syncMobilePageShell();
  assert.equal(surface.classList.contains('is-mobile-page'), false);
  assert.equal(surface.classList.contains('non-album-modal--page'), true);
  assert.equal(surface.parentElement, nodes['shell-main-surface']);
  assert.equal(surface.slot, 'main');
  assert.equal(dialog.getAttribute('role'), 'region');
  assert.equal(dialog.getAttribute('aria-modal'), null);
  assert.deepEqual(presentationCalls.at(-1), [surface, true]);

  context.window.innerWidth = 390;
  context.syncMobilePageShell();
  assert.equal(surface.classList.contains('is-mobile-page'), true);
  assert.equal(surface.classList.contains('non-album-modal--page'), false);
  assert.equal(surface.parentElement, nodes['mobile-page-outlet']);
  assert.equal(dialog.getAttribute('role'), 'region');
  assert.equal(dialog.getAttribute('aria-modal'), null);

  context.window.innerWidth = 1440;
  vm.runInContext("mobilePageState.pages.push({ kind: 'album', title: 'Child album' })", context);
  context.syncMobilePageShell();
  assert.equal(surface.classList.contains('non-album-modal--page'), true);
  assert.equal(surface.parentElement, nodes['shell-main-surface']);
  assert.deepEqual(presentationCalls.at(-1), [surface, true]);

  vm.runInContext('mobilePageState.pages.pop()', context);
  context.syncMobilePageShell();
  assert.equal(surface.classList.contains('non-album-modal--page'), true);
  assert.deepEqual(presentationCalls.at(-1), [surface, true]);

  vm.runInContext(`
    mobilePageState.pages.length = 0;
    mobilePageState.pages.push({ kind: 'non-album', title: 'Artist Loose Tracks', libraryWide: false });
  `, context);
  context.syncMobilePageShell();
  assert.equal(surface.classList.contains('non-album-modal--page'), true);
  assert.equal(surface.parentElement, nodes['shell-main-surface']);
  assert.deepEqual(presentationCalls.at(-1), [surface, true]);
});

// The side bar follows the page from its own owner (syncLibraryNavigationAfterPageChange), so a Loose Tracks
// repaint only re-presents the page and never asks the presentation to sync navigation (FTC-ARTIST-TREE-005).
test('a desktop Loose Tracks repaint re-presents the page without a navigation sync', () => {
  const element = () => ({ hidden: false, dataset: {}, classList: { toggle() {}, remove() {}, add() {} } });
  const elements = {};
  const presentations = [];
  const context = load('mobile-navigation.js', {
    window: { innerWidth: 1280, history: { state: {} } },
    state: { view: { surface: 'albums' }, ui: {}, status: {}, coverLookup: {}, utility: {} },
    document: {
      getElementById: (id) => (elements[id] ||= element()),
      querySelectorAll: () => [],
      body: element(),
    },
    buildUrl: () => '/?surface=albums',
    setNonAlbumPagePresentation: (...args) => { presentations.push(args.length); },
  });
  context.syncMobileAlbumHeader = () => {};
  context.syncMobileLoopHeader = () => {};
  context.writeMobilePageHistory = () => {};
  context.closeArtistsDrawer = () => {};
  vm.runInContext("mobilePageState.pages.push({ kind: 'non-album', albumKey: '' });", context);

  assert.equal(context.presentMobilePage({ kind: 'non-album', albumKey: '' }), true);

  assert.deepEqual(presentations, [2]);
});


// An album with neither a reference nor a key was named by its track paths, which phone-width history kept.
function loadWithAlbumKeys(globals = {}) {
  const context = load('mobile-navigation.js', {
    getAlbumRequestKey: album => String(album?.album_ref || album?.key || '')
      || (album.tracks || []).map(track => track.path).sort().join('|'),
    ...globals,
  });
  // The grid's two naming rules alone: the rest of its file needs a document.
  const grid = fs.readFileSync(path.join(runtime, 'virtual-artist-grid.js'), 'utf8');
  for (const name of ['getAlbumHistoryKey', 'isPathLikeAlbumKey']) {
    vm.runInContext(grid.match(new RegExp(String.raw`function ${name}\([\s\S]*?\r?\n}\r?\n`))[0], context);
  }
  return context;
}

test('history names an album by its reference, key or id, never by its track paths', () => {
  const context = loadWithAlbumKeys();
  const tracks = [{ path: 'Artist/Album/01 - One.flac' }, { path: 'Artist/Album/02 - Two.flac' }];

  assert.equal(context.getAlbumHistoryKey({ album_ref: 'ref-1', key: 'artist::album', album_id: 7, tracks }), 'ref-1');
  assert.equal(context.getAlbumHistoryKey({ key: 'artist::album', album_id: 7, tracks }), 'artist::album');
  assert.equal(context.getAlbumHistoryKey({ album_id: 7, tracks }), 'id:7');
  assert.equal(context.getAlbumHistoryKey({ tracks }), '');
  const descriptor = context.mobilePageDescriptor('album', { album_id: 7, name: 'Album', tracks });
  assert.equal(descriptor.albumKey, 'id:7');
  assert.doesNotMatch(JSON.stringify(descriptor), /\.flac/);
});

test('a page loaded with an entry that names an album by its paths is rewritten without them', () => {
  const replaced = [];
  const signature = 'Artist/Album/01 - One.flac|Artist/Album/02 - Two.flac';
  const history = {
    state: { albumHavenNavigationPosition: 3, mobilePages: [
      { kind: 'album', albumKey: signature },
      { kind: 'utilities', albumKey: '', parentScrollAnchor: { albumKey: 'Other/Song.mp3', offset: 4 } },
    ] },
    replaceState(value, _title, href) { this.state = value; replaced.push(href); },
  };
  const context = loadWithAlbumKeys({ URL, window: { innerWidth: 390, history } });
  const url = new URL(`https://example.test/?surface=albums&mobile_page=album&mobile_album=${encodeURIComponent(signature)}`);

  context.forgetPathLikeAlbumKeys(url);

  assert.equal(replaced.length, 1);
  assert.doesNotMatch(replaced[0], /flac|mp3/);
  assert.doesNotMatch(JSON.stringify(history.state), /flac|mp3/);
  assert.equal(history.state.albumHavenNavigationPosition, 3);
  assert.deepEqual(history.state.mobilePages.map(page => page.kind), ['utilities']);
});

test('the phone album page header shows the romanized artist name on its own line (J3)', () => {
  const context = load('mobile-navigation.js', {
    getAlbumRequestKey: (album) => album.key,
    albumDetailsRomanizedArtist: (album) => (album.album_artist === '星門' ? 'Seimon' : ''),
  });
  const album = { key: 'a', name: 'Hoshi no Uta', album_artist: '星門', year: 2002 };
  assert.equal(context.mobilePageDescriptor('album', album).romanized, 'Seimon');
  assert.equal(context.mobilePageDescriptor('album', { ...album, album_artist: 'Avlen' }).romanized, '');
  assert.equal(context.mobilePageDescriptor('cover-lookup', album).romanized, '');
  const source = fs.readFileSync(path.join(runtime, 'mobile-navigation.js'), 'utf8');
  assert.match(source, /romanized\.className = 'mobile-page-romanized'; romanized\.textContent = `\(\$\{active\.romanized\}\)`/);
  const css = fs.readFileSync(path.join(runtime, '../../css/mobile-layout.css'), 'utf8');
  assert.match(css, /\.mobile-page-romanized \{ display: block; color: var\(--muted\); \}/);
});

test('shared mobile Settings hamburger uses the bare aligned GalleryBar action', () => {
  const template = fs.readFileSync(path.join(__dirname, '../../../music_app/templates/partials/gallery-bar.html'), 'utf8');
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/mobile-layout.css'), 'utf8');
  assert.match(template, /action_button\('Settings sections'[^\n]*presentation='bare'/);
  // Owner 2026-11-16: hamburger, then Back, then artbox, then the title; buttons sit on the title line, never overlap.
  // The page header is the named-slot GalleryBar grid: each 40px action is on the title line, its icon level with the letters.
  assert.match(css, /\[data-gallery-bar-layout="mobile-primary"\] > :is\(\.mobile-bar-action, \.page-gallery-bar__back\)\s*\{[^}]*grid-row:\s*1;[^}]*inline-size:\s*40px;[^}]*margin-block:\s*calc\(\(var\(--gallery-bar-title-line\) - 40px\) \/ 2 \+ var\(--gallery-bar-icon-drop\)\) calc\(\(var\(--gallery-bar-title-line\) - 40px\) \/ 2 - var\(--gallery-bar-icon-drop\)\)/s);
  assert.match(css, /\[data-gallery-bar-layout="mobile-primary"\] > \.mobile-bar-action:not\(\.page-gallery-bar__back\)\s*\{\s*grid-column:\s*menu;/);
  const order = ['mobile-settings-button', 'mobile-page-library-button', 'mobile-back-button', 'mobile-page-collection-artwork', 'mobile-page-cover', 'mobile-page-title']
    .map((id) => template.search(new RegExp(`id=['"]${id}['"]`)));
  assert.ok(order.every((at) => at >= 0), 'every header slot is present');
  assert.deepEqual(order, [...order].sort((left, right) => left - right), 'hamburgers, Back, artbox, cover, title');
});

test('mobile page and Gallery hamburgers declare their NavigationTree owners', () => {
  const template = fs.readFileSync(path.join(__dirname, '../../../music_app/templates/partials/gallery-bar.html'), 'utf8');
  assert.match(template, /id='mobile-page-library-button'[^\n]*'data-library-navigation-mode': 'custom-collections'/);
  assert.match(template, /id='mobile-library-button'[^\n]*'data-library-navigation-mode': 'artists'/);
  assert.match(template, /id="mobile-page-collection-artwork"[^>]*hidden/);
});

test('mobile Loose Tracks header uses library navigation only for tree entry', () => {
  const template = fs.readFileSync(path.join(__dirname, '../../../music_app/templates/partials/gallery-bar.html'), 'utf8');
  assert.match(template, /action_button\('Open library navigation'[^\n]*id='mobile-page-library-button'[^\n]*presentation='bare'/);

  const context = load('mobile-navigation.js', {
    getAlbumRequestKey: () => '',
    cancelMobileGalleryPinch() {},
  });
  const fromTree = context.mobilePageDescriptor('non-album', null, {
    libraryWide: true,
    navigationSource: 'library-tree',
  });
  const fromArtist = context.mobilePageDescriptor('non-album', null, { libraryWide: false });
  assert.equal(fromTree.navigationSource, 'library-tree');
  assert.equal(fromArtist.navigationSource, 'artist');
});

test('direct Loose Tracks URL restores the library-tree header action', () => {
  const restored = [];
  const calls = [];
  const context = load('mobile-navigation.js', {
    URL,
    window: {
      innerWidth: 390,
      location: { href: 'https://example.test/loose-tracks?collection=Night' },
    },
  });
  context.restoreMobilePage = descriptor => {
    calls.push('restore');
    restored.push(descriptor);
  };
  context.setLibraryNavigationMode = mode => calls.push(`mode:${mode}`);
  context.writeMobilePageHistory = () => {};

  context.restoreMobilePageFromUrl();

  assert.equal(restored[0].navigationSource, 'library-tree');
  assert.equal(restored[0].collectionName, 'Night');
  // Owner 2026-11-18: the restored page moves the side bar to its tree (syncLibraryNavigationToMainPanel); the
  // URL restore does not switch it separately.
  assert.deepEqual(calls, ['restore']);
});

test('restoring Loose Tracks preserves its navigation source', () => {
  const opened = [];
  const context = load('mobile-navigation.js', {
    openNonAlbumModal: options => opened.push(options),
  });

  context.restoreMobilePage({
    kind: 'non-album',
    libraryWide: true,
    navigationSource: 'library-tree',
  });

  assert.equal(opened[0].navigationSource, 'library-tree');
});

test('tree navigation retires the current mobile page without rewriting its history entry', () => {
  const calls = [];
  const context = load('mobile-navigation.js');
  context.cleanupMobilePage = descriptor => calls.push(['cleanup', descriptor.kind]);
  context.syncMobilePageShell = () => calls.push(['sync']);
  context.writeMobilePageHistory = () => calls.push(['history']);
  vm.runInContext("mobilePageState.pages.push({ kind: 'non-album' });", context);

  assert.equal(context.prepareMobileGalleryNavigation(), true);
  assert.deepEqual(calls, [['cleanup', 'non-album'], ['sync']]);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 0);

  // Only what lies over a kept page closes, and the history entry then names the kept page.
  calls.length = 0;
  vm.runInContext("mobilePageState.pages.push({ kind: 'non-album' }, { kind: 'utilities' });", context);
  assert.equal(context.prepareMobileGalleryNavigation('non-album'), true);
  assert.deepEqual(calls, [['cleanup', 'utilities'], ['history'], ['sync']]);
  assert.equal(context.prepareMobileGalleryNavigation('non-album'), false);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 1);
});

// Owner 2026-11-21: search, clear it, Back: the URL came back but the field kept the cleared text.
test('gallery popstate shows the history entry query in the search field, not the last draft', () => {
  const state = { ui: { searchDraftQuery: '', pendingSearchCommitTimer: 7 }, view: { query: '' } };
  const cleared = [];
  const context = load('bootstrap-gallery-event-handlers.js', {
    state,
    syncGalleryMainStateFromLocation() {},
    getBrowserLocationHref: () => 'https://example.test/?surface=albums&q=sample+band&artist=Sample+Band',
    clearBrowserTimeout: timer => cleared.push(timer),
    fetchAndRender() {},
  });
  context.handleGalleryBootstrapPopState();
  assert.equal(state.ui.searchDraftQuery, 'sample band');
  assert.deepEqual(cleared, [7], 'a typed search waiting to commit never overrides the history entry');

  context.handleGalleryBootstrapPopState({ parentViewUrl: 'https://example.test/?surface=albums&artist=Other+Band' });
  assert.equal(state.ui.searchDraftQuery, '');
});

// An artist page's view carries no Artists tree: Forward from a search to a cleared search kept the search's 3 artists.
test('gallery popstate from a search to an artist page loads the library tree after the page', async () => {
  const requests = [];
  const state = { ui: {}, view: { query: 'sample band', selected_artist: 'Sample Band' } };
  const context = load('bootstrap-gallery-event-handlers.js', {
    state,
    syncGalleryMainStateFromLocation() {},
    getBrowserLocationHref: () => 'https://example.test/?surface=albums&artist=Sample+Band',
    parseBrowserUrlState: url => ({
      query: new URL(url).searchParams.get('q') || '',
      selected_artist: new URL(url).searchParams.get('artist') || '',
    }),
    buildApiUrl: (view, options) => `/view-data?artist=${view.selected_artist}&payload_tier=${options.payloadTier}`,
    fetchAndRender: async (url, push, options) => {
      requests.push([url, push, options]);
      if (requests.length === 1) state.view = { query: '', selected_artist: 'Sample Band', artist_groups: [] };
      return true;
    },
  });
  context.handleGalleryBootstrapPopState();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 2);
  assert.equal(requests[0][0], 'https://example.test/?surface=albums&artist=Sample+Band');
  assert.equal(requests[1][0], '/view-data?artist=&payload_tier=sidebar');
  assert.equal(requests[1][1], false, 'a history move writes no history');
  assert.equal(requests[1][2].retainMountedSelectedViewState.selected_artist, 'Sample Band');

  // From a library page the tree is already the library's; a page superseded before it applied loads no tree.
  const scenarios = [
    { shown: { query: '', selected_artist: 'Other Band' }, applied: true },
    { shown: { query: 'sample band', selected_artist: 'Sample Band' }, applied: false },
  ];
  for (const { shown, applied } of scenarios) {
    requests.length = 0;
    state.view = shown;
    context.fetchAndRender = async (url) => { requests.push(url); return applied; };
    context.handleGalleryBootstrapPopState();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(requests, ['https://example.test/?surface=albums&artist=Sample+Band']);
  }
});

// Owner HISTORY-01 (2026-12-05): Forward from a search to the artist page it cleared to drew the library tree at its
// top, with the selected artist far below and out of view. The loaded tree scrolls to it, selected.
test('gallery popstate from a search to an artist page reveals the artist in the library tree it loads', async () => {
  const state = { ui: {}, view: { query: 'sample band', selected_artist: 'Sample Band' } };
  const renders = [];
  const context = load('bootstrap-gallery-event-handlers.js', {
    state,
    syncGalleryMainStateFromLocation() {},
    getBrowserLocationHref: () => 'https://example.test/?surface=albums&artist=Sample+Band',
    parseBrowserUrlState: url => ({
      query: new URL(url).searchParams.get('q') || '',
      selected_artist: new URL(url).searchParams.get('artist') || '',
    }),
    buildApiUrl: () => '/view-data?payload_tier=sidebar',
    fetchAndRender: async (url) => {
      if (!url.includes('payload_tier=sidebar')) state.view = { query: '', selected_artist: 'Sample Band' };
      return true;
    },
    renderSidebar: () => renders.push(state.ui.pendingSidebarRevealArtist),
  });
  context.handleGalleryBootstrapPopState();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(renders, ['Sample Band']);

  // A navigation that took over while the tree loaded keeps its own selection.
  renders.length = 0;
  state.ui.pendingSidebarRevealArtist = '';
  state.view = { query: 'sample band', selected_artist: 'Sample Band' };
  context.fetchAndRender = async (url) => {
    state.view = url.includes('payload_tier=sidebar')
      ? { query: '', selected_artist: 'Other Band' }
      : { query: '', selected_artist: 'Sample Band' };
    return true;
  };
  context.handleGalleryBootstrapPopState();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(renders, []);
  assert.equal(state.ui.pendingSidebarRevealArtist, '');
});

test('Loose Tracks remains a page while its mobile presentation round-trips through desktop', () => {
  function node(attributes = {}) {
    const classes = new Set();
    return { hidden: false, inert: false, dataset: {}, slot: 'desktop', attributes: { ...attributes },
      classList: { contains: name => classes.has(name), add: name => classes.add(name), remove: name => classes.delete(name),
        toggle(name, on) { if (on) classes.add(name); else classes.delete(name); } },
      getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; },
      setAttribute(name, value) { this.attributes[name] = value; }, removeAttribute(name) { delete this.attributes[name]; },
      getClientRects() { return this.hidden ? [] : [{}]; },
    };
  }
  const ids = ['shell-main-surface', 'mobile-page-header', 'mobile-page-outlet', 'mobile-back-button',
    'mobile-page-library-button', 'mobile-library-button', 'mobile-page-title', 'mobile-page-summary',
    'mobile-settings-actions', 'mobile-settings-button'];
  const nodes = Object.fromEntries(ids.map(id => [id, node()]));
  const looseTracks = nodes['non-album-modal'] = node({ role: 'region', 'aria-label': 'Loose Tracks' });
  nodes['mobile-page-outlet'].appendChild = surface => { surface.slot = 'mobile'; };
  const body = node();
  const context = load('mobile-navigation.js', {
    document: { body, getElementById: id => nodes[id], querySelectorAll: () => [] },
    window: { innerWidth: 390, history: {} },
  });
  context.syncMobileAlbumHeader = context.syncMobileLoopHeader = () => {};
  context.looseTracks = looseTracks;
  vm.runInContext(`
    mobilePageState.pages.push({ kind: 'non-album', title: 'Loose Tracks', libraryWide: true,
      navigationSource: 'library-tree' });
    mobilePageState.originals.set('non-album', { dialog: looseTracks,
      role: looseTracks.getAttribute('role'), modal: looseTracks.getAttribute('aria-modal'),
      label: looseTracks.getAttribute('aria-label'),
      placeholder: { before(element) { element.slot = 'desktop'; } } });
  `, context);

  for (const width of [390, 1440, 390]) {
    context.window.innerWidth = width;
    context.syncMobilePageShell();
    const mobile = width <= 900;
    assert.equal(looseTracks.slot, mobile ? 'mobile' : 'desktop');
    assert.equal(looseTracks.classList.contains('is-mobile-page'), mobile);
    assert.equal(looseTracks.getAttribute('role'), 'region');
    assert.equal(looseTracks.getAttribute('aria-modal'), null);
    assert.equal(looseTracks.hidden, false);
    assert.equal(looseTracks.inert, false);
  }
});

test('Loose Tracks opened at desktop width moves into the page outlet with its route when narrowed to a phone', () => {
  function node(attributes = {}) {
    const classes = new Set();
    return { hidden: false, inert: false, dataset: {}, slot: 'desktop', attributes: { ...attributes },
      classList: { contains: name => classes.has(name), add: name => classes.add(name), remove: name => classes.delete(name),
        toggle(name, on) { if (on) classes.add(name); else classes.delete(name); } },
      getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; },
      setAttribute(name, value) { this.attributes[name] = value; }, removeAttribute(name) { delete this.attributes[name]; },
      getClientRects() { return this.hidden ? [] : [{}]; }, querySelector: () => null, before() {},
    };
  }
  const ids = ['shell-main-surface', 'mobile-page-header', 'mobile-page-outlet', 'mobile-back-button',
    'mobile-page-library-button', 'mobile-library-button', 'mobile-page-title', 'mobile-page-summary',
    'mobile-settings-actions', 'mobile-settings-button', 'track-modal', 'utility-modal', 'cover-lookup-modal'];
  const nodes = Object.fromEntries(ids.map(id => [id, node()]));
  for (const id of ['track-modal', 'utility-modal', 'cover-lookup-modal']) nodes[id].hidden = true;
  const looseTracks = nodes['non-album-modal'] = node({ role: 'region', 'aria-label': 'Loose Tracks' });
  nodes['mobile-page-outlet'].appendChild = surface => { surface.slot = 'mobile'; };
  const historyWrites = [];
  const context = load('mobile-navigation.js', {
    document: { body: node(), activeElement: null, getElementById: id => nodes[id], querySelectorAll: () => [],
      createComment: () => ({ before(element) { element.slot = 'desktop'; } }) },
    window: { innerWidth: 1440, history: { state: {} } },
    state: { coverLookup: { modal: {} }, utility: {}, view: {}, status: {} },
  });
  context.syncMobileAlbumHeader = context.syncMobileLoopHeader = () => {};
  context.writeMobilePageHistory = mode => historyWrites.push(mode);
  // The page's own repaint (openNonAlbumModal) re-presents it with its route.
  context.repaintNonAlbumPage = () => context.presentMobilePage({
    ...context.mobilePageDescriptor('non-album', null, { libraryWide: true, collectionName: 'Road trip', navigationSource: 'library-tree' }),
    title: 'Road trip', subtitle: '3 tracks',
  });
  // Opening a collection from the desktop tree records a history-only page; the surface stays in place.
  vm.runInContext(`mobilePageState.pages.push({ kind: 'non-album', albumKey: '', title: 'Road trip', subtitle: '3 tracks',
    libraryWide: true, collectionName: 'Road trip', navigationSource: 'library-tree', parentViewUrl: '/' });`, context);
  assert.equal(vm.runInContext("mobilePageState.originals.has('non-album')", context), false);

  context.window.innerWidth = 390;
  context.promoteVisibleMobileDialogs();

  assert.equal(looseTracks.slot, 'mobile');
  assert.equal(looseTracks.classList.contains('is-mobile-page'), true);
  assert.equal(looseTracks.hidden, false);
  assert.equal(nodes['mobile-page-title'].textContent, 'Road trip');
  const page = vm.runInContext('mobilePageState.pages.at(-1)', context);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 1);
  assert.equal(page.libraryWide, true);
  assert.equal(page.collectionName, 'Road trip');
  assert.equal(page.navigationSource, 'library-tree');
  assert.deepEqual(historyWrites, []);
});

test('library-wide Loose Tracks history names the collection and drops the Artist tree selection', () => {
  const pushed = [];
  const context = load('mobile-navigation.js', {
    URL,
    window: {
      innerWidth: 1600,
      location: { href: 'https://example.test/?artist=Sample+Artist&family_display=flat&category=hoard&gallery_scope=all' },
      history: { state: null, pushState: (_state, _title, url) => pushed.push(String(url)) },
    },
  });
  vm.runInContext('mobilePageState', context).pages.push({
    kind: 'non-album', albumKey: '', libraryWide: true, collectionName: 'Дорожная коллекция',
  });

  context.writeMobilePageHistory('push');

  const url = new URL(pushed[0]);
  assert.equal(url.pathname, '/loose-tracks');
  assert.equal(url.searchParams.get('collection'), 'Дорожная коллекция');
  assert.equal(url.searchParams.has('artist'), false);
  assert.equal(url.searchParams.has('family_display'), false);
  assert.deepEqual(url.searchParams.getAll('category'), ['hoard']);
});

test('the mobile page header uses the same mobile GalleryBar layout as the Gallery header', () => {
  // Owner 2026-11-15: headers on Loose Tracks and every mobile page must sit like the Gallery header.
  const template = fs.readFileSync(path.join(__dirname, '../../../music_app/templates/index.html'), 'utf8');
  assert.match(template, /gallery_bar\('', '', class_name='mobile-page-header', instance='page', mobile_layout='mobile-primary'/);
  assert.match(template, /gallery_bar\('Gallery', [^)]*mobile_layout='mobile-primary'/);
});

test('the phone idle overlay label centres beside the disabled Play, never under it (owner 2026-12-05 idle label)', () => {
  const css = fs.readFileSync(path.join(runtime, '../../css/mobile-layout.css'), 'utf8');
  const phone = css.slice(css.indexOf('.global-player .player-empty-message:not([hidden])'));
  const rule = phone.match(/\.global-player\.is-empty:not\(\.is-playing-elsewhere\) \.player-elsewhere-overlay\s*\{([^}]*)\}/)?.[1] || '';
  const reserved = Number(rule.match(/padding-inline-end:\s*(\d+)px/)?.[1]);
  // 12px player gutter + 52px Play + a 10px gap.
  assert.ok(reserved >= 12 + 52 + 10, 'the label leaves the transport column clear');
});
