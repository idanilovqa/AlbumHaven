const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const looseTracksPageKeySource = (() => {
  const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/modal-and-overlay-helpers.js'), 'utf8');
  return source.slice(source.indexOf('const LOOSE_TRACKS_INTERVIEWS_KEY'), source.indexOf('function getVisibleNonAlbumTracks'));
})();

// The Series view rule is owned by the view-state module; run that exact function.
const viewSeriesSource = (() => {
  const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/view-state-helpers.js'), 'utf8');
  const start = source.indexOf('function resolveViewSeries');
  return source.slice(start, source.indexOf('\n}', start) + 2);
})();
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
  'shell-navigation-drawer.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');

function createClassList() {
  const values = new Set();
  return {
    add(value) { values.add(value); },
    remove(value) { values.delete(value); },
    toggle(value, force) {
      if (force === undefined) {
        if (values.has(value)) values.delete(value);
        else values.add(value);
        return values.has(value);
      }
      if (force) values.add(value);
      else values.delete(value);
      return values.has(value);
    },
    contains(value) { return values.has(value); },
  };
}

{
  const { context } = loadHelper({ isMobile: false });
  let closeReturnFocus = null;
  context.galleryMainSurfaceController = {
    current: () => ({ key: 'artist:Neal Morse' }),
  };
  context.closeGalleryMainSurface = (returnFocus) => {
    closeReturnFocus = returnFocus;
  };

  context.toggleArtistTreeFold();

  assert.equal(closeReturnFocus, false);
}

function createElement() {
  const attributes = new Map();
  const listeners = new Map();
  return {
    hidden: false,
    dataset: {},
    classList: createClassList(),
    setAttribute(name, value) {
      attributes.set(name, String(value));
    },
    getAttribute(name) {
      return attributes.has(name) ? attributes.get(name) : null;
    },
    removeAttribute(name) {
      attributes.delete(name);
    },
    focus() {},
    contains(target) {
      return target === this;
    },
    addEventListener(type, listener) {
      listeners.set(type, listener);
    },
    removeEventListener(type, listener) {
      if (listeners.get(type) === listener) listeners.delete(type);
    },
    dispatchEvent(event) {
      listeners.get(event.type)?.(event);
    },
  };
}

function loadHelper({ isMobile = false, artistTreeFolded = false, savedArtistTreeFolded = null } = {}) {
  const drawerRail = createElement();
  const modeRail = createElement();
  const modeRailAnchor = createElement();
  const drawerBackdrop = createElement();
  const foldButton = createElement();
  const navigationButton = createElement();
  const expandedTree = createElement();
  const compactNavigation = createElement();
  const artistList = createElement();
  const navigationHeading = createElement();
  const appShell = createElement();
  const documentElement = createElement();
  const rootStyles = new Map();
  documentElement.style = {
    setProperty(name, value) { rootStyles.set(name, value); },
  };
  const body = createElement();
  const documentListeners = new Map();
  const document = {
    body,
    documentElement,
    activeElement: null,
    addEventListener(type, listener) {
      documentListeners.set(type, listener);
    },
    removeEventListener(type, listener) {
      if (documentListeners.get(type) === listener) documentListeners.delete(type);
    },
    dispatchEvent(event) {
      documentListeners.get(event.type)?.(event);
    },
    getElementById(id) {
      return {
        'app-shell': appShell,
        'shell-navigation-rail': drawerRail,
        'mobile-tree-edge-anchor': modeRailAnchor,
        'shell-navigation-rail-backdrop': drawerBackdrop,
        'artist-tree-fold-button': foldButton,
        'artist-tree-navigation-button': navigationButton,
        'artist-tree-expanded': expandedTree,
        'shell-navigation-compact': compactNavigation,
        'sidebar-list': artistList,
        'library-navigation-heading': navigationHeading,
      }[id] || null;
    },
    querySelector(selector) {
      return selector === '.library-navigation-mode-rail' ? modeRail : null;
    },
    querySelectorAll() { return []; },
  };
  const pendingTimers = new Map();
  let nextTimerId = 0;
  const resizeEvents = [];
  const startingEvents = [];
  const settledEvents = [];
  const context = {
    state: {
      view: {
        shell_layout: {
          slots: {
            navigation_rail: {
              content_kind: 'artists_sidebar',
            },
          },
        },
      },
      ui: {
        artistsDrawerOpen: false,
        artistTreeFolded,
        libraryNavigationMode: 'artists',
        shellLayoutPreferences: {
          contextualPaneWidthPx: 320,
          infoDrawerWidthPx: 360,
          artistTreeFolded: savedArtistTreeFolded,
        },
      },
    },
    document,
    window: {
      matchMedia: () => ({
        matches: isMobile,
      }),
      innerWidth: isMobile ? 480 : 1200,
      dispatchEvent(event) {
        this.lastEvent = event;
        if (event.type === 'resize') resizeEvents.push(event);
        if (event.type === 'album-haven:artist-tree-toggle-starting') {
          startingEvents.push({ event, folded: appShell.classList.contains('is-artist-tree-folded') });
        }
        if (event.type === 'album-haven:artist-tree-settled') settledEvents.push(event);
      },
      getComputedStyle: () => ({
        getPropertyValue: name => name === '--compact-motion-duration' ? '420ms' : '',
      }),
    },
    setTimeout(callback, delay) {
      const id = ++nextTimerId;
      callback.delay = delay;
      pendingTimers.set(id, callback);
      return id;
    },
    clearTimeout(id) {
      pendingTimers.delete(id);
    },
    Event: class Event { constructor(type) { this.type = type; } },
    CustomEvent: class CustomEvent {
      constructor(type, options = {}) {
        this.type = type;
        this.detail = options.detail;
      }
    },
    console,
    persistShellLayoutPreferences() {
      context.persistShellLayoutPreferencesCallCount += 1;
    },
    persistShellLayoutPreferencesCallCount: 0,
  };
  // saved-lists.js and view-state-helpers.js own these.
  context.SAVED_LIST_KINDS ??= { playlists: {}, 'album-tops': {} };
  context.resolveViewAlbumTop ??= () => '';
  context.handleSavedListClick ??= () => false;
  context.renderSavedListNavigation ??= () => {};
  vm.createContext(context);
  // The Interviews key and its helpers are owned by the Loose Tracks module; run that exact snippet.
  vm.runInContext(looseTracksPageKeySource, context);
  vm.runInContext(viewSeriesSource, context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return {
    context,
    drawerRail,
    modeRail,
    modeRailAnchor,
    drawerBackdrop,
    foldButton,
    navigationButton,
    expandedTree,
    compactNavigation,
    artistList,
    navigationHeading,
    appShell,
    body,
    documentElement,
    rootStyles,
    pendingTimers,
    resizeEvents,
    startingEvents,
    settledEvents,
  };
}

function stubCollectionTree(context) {
  const renderedOptions = [];
  context.window.NavigationTree = {
    renderSeparator: ({ label }) => `<div class="navigation-tree-separator" role="separator" aria-label="${label}"></div>`,
    renderSkeleton: ({ count }) => `<div data-navigation-tree-skeleton="${count}"></div>`,
    renderEmpty: ({ text }) => `<p class="navigation-tree-empty">${text}</p>`,
    renderItem: (options) => {
      renderedOptions.push(options);
      const collection = options.attributes['data-open-custom-collection'];
      return collection
        ? `<button data-open-custom-collection="${collection}">${options.label}:${options.count}</button>`
        : '<button data-open-loose-tracks="1">All Loose Tracks</button>';
    },
  };
  context.hydrateDeferredNonAlbumTracks = () => {
    throw new Error('the Custom Collections tree must not load Loose Tracks');
  };
  return renderedOptions;
}

function stubCatalogFetch(context) {
  const requests = [];
  context.URL = URL;
  context.fetch = (path) => new Promise((resolve) => {
    requests.push({ path, respond: (collections, status = 200, looseTracksCount, interviewsCount) => resolve({
      ok: status < 400,
      status,
      json: async () => (status < 400
        ? { custom_collections: collections, loose_tracks_count: looseTracksCount, interviews_count: interviewsCount }
        : { ok: false, error: 'boom' }),
    }) });
  });
  return requests;
}

test('custom collections tree loads its bounded catalog, not Loose Tracks, and ignores the selected artist', async () => {
  const { context, artistList, navigationHeading } = loadHelper();
  artistList.dataset.sidebarStructureSignature = 'cached-artists';
  context.renderSidebar = () => { throw new Error('Artists must not render in collection mode'); };
  context.state.view.selected_artist = '3 Mice';
  context.state.view.visible_library_categories = ['main_library', 'hoard'];
  const renderedOptions = stubCollectionTree(context);
  const requests = stubCatalogFetch(context);

  const pending = context.setLibraryNavigationMode('custom-collections');

  assert.equal(requests.length, 1);
  assert.equal(requests[0].path, '/library/custom-collections?category=hoard&category=main_library');
  assert.equal(navigationHeading.textContent, 'Custom Collections');
  assert.match(artistList.innerHTML, /^<button data-open-loose-tracks="1">All Loose Tracks<\/button><div class="navigation-tree-separator"[^>]*><\/div><div data-navigation-tree-skeleton="3"><\/div>$/);
  requests[0].respond([{ name: 'Night', count: 2 }, { name: 'Женя машина', count: 85 }]);
  await pending;

  assert.equal(context.state.ui.libraryNavigationMode, 'custom-collections');
  assert.match(artistList.innerHTML, /<button data-open-custom-collection="Night">Night:2<\/button><button data-open-custom-collection="Женя машина">Женя машина:85<\/button>$/);
  assert.doesNotMatch(artistList.innerHTML, /skeleton/);
  assert.deepEqual(renderedOptions.filter(({ key }) => key !== 'all-loose-tracks').map(({ selected }) => selected), [false, false]);
  assert.equal(artistList.dataset.sidebarStructureSignature, undefined);
});

test('a search narrows the collections tree, and the catalog never sets the buttons\' search dot', async () => {
  // Owner 2026-11-17: searching also searches Custom Collections: only matching collections in the tree, and their
  // tables filtered to the matches. Owner 2026-12-12: the buttons' dot has one signal, data-search-match, set from
  // the view's loose-track answer (gallery-main-interactions.js); the catalog no longer sets a second one.
  const { context, artistList } = loadHelper();
  stubCollectionTree(context);
  const buttons = [{ attributes: new Map() }, { attributes: new Map() }].map((button) => Object.assign(button, {
    setAttribute(name, value) { this.attributes.set(name, value); },
    removeAttribute(name) { this.attributes.delete(name); },
  }));
  context.document.querySelectorAll = selector => (
    selector.includes('[data-library-navigation-mode="custom-collections"]') ? buttons : []
  );
  const requests = [];
  context.URL = URL;
  context.fetch = (path) => {
    requests.push(path);
    const matches = path.includes('q=night');
    return Promise.resolve({ ok: true, status: 200, json: async () => ({
      custom_collections: matches ? [{ name: 'Night', count: 1 }] : [],
      loose_tracks_count: matches ? 3 : 0,
    }) });
  };
  context.escapeHtml = value => String(value);
  context.state.view.query = 'night';
  // An artist matches too, so the search keeps its artist rather than opening a collection.
  context.state.view.artists_sidebar = [{ artist: 'Night Ranger' }];

  await context.syncCustomCollectionSearchIndicator();
  assert.equal(requests.at(-1), '/library/custom-collections?q=night');
  assert.deepEqual(buttons.map(button => button.attributes.size), [0, 0]);
  // Owner 2026-11-17: every sidebar redraw during a search refetched the catalog and all its artwork.
  await context.syncCustomCollectionSearchIndicator();
  await context.syncCustomCollectionSearchIndicator();
  assert.equal(requests.length, 1, 'redraws reuse the loaded catalog');
  await context.setLibraryNavigationMode('custom-collections');
  assert.match(artistList.innerHTML, /<button data-open-custom-collection="Night">Night:1<\/button>$/);
  assert.equal(artistList.dataset.customCollectionsSearch, '?q=night');

  context.state.view.query = 'nothing';
  await context.syncCustomCollectionSearchIndicator();
  assert.deepEqual(buttons.map(button => button.attributes.size), [0, 0]);
  await context.setLibraryNavigationMode('custom-collections');
  assert.match(artistList.innerHTML, /<p class="navigation-tree-empty">No match found<\/p>/);

  context.state.view.query = '';
  await context.syncCustomCollectionSearchIndicator();
  assert.deepEqual(buttons.map(button => button.attributes.size), [0, 0]);
});

test('reopening custom collections paints the cached catalog at once and refreshes it in place', async () => {
  const { context, artistList } = loadHelper();
  stubCollectionTree(context);
  const requests = stubCatalogFetch(context);
  context.renderSidebar = () => {};
  context.state.status = { inventory_mutation_revision: 1 };
  const first = context.setLibraryNavigationMode('custom-collections');
  requests[0].respond([{ name: 'Cached', count: 1 }]);
  await first;
  await context.setLibraryNavigationMode('artists');
  // The library changed since the catalog was loaded, so reopening asks again.
  context.state.status.inventory_mutation_revision = 2;

  const second = context.setLibraryNavigationMode('custom-collections');

  assert.match(artistList.innerHTML, /data-open-custom-collection="Cached"/);
  assert.doesNotMatch(artistList.innerHTML, /skeleton/);
  requests[1].respond([{ name: 'Cached', count: 1 }, { name: 'New', count: 4 }]);
  await second;
  assert.match(artistList.innerHTML, /data-open-custom-collection="New">New:4/);
});

test('a failed catalog request keeps a cached tree and explains an empty one', async () => {
  const { context, artistList } = loadHelper();
  stubCollectionTree(context);
  const requests = stubCatalogFetch(context);
  context.escapeHtml = value => String(value);
  const failing = context.setLibraryNavigationMode('custom-collections');
  requests[0].respond([], 502);
  await failing;
  assert.match(artistList.innerHTML, /Unable to load Custom Collections|boom/);
  assert.match(artistList.innerHTML, /data-open-loose-tracks="1"/, 'All Loose Tracks stays usable without the catalog');
});

test('desktop library mode rail hides after 30 seconds idle, then reveals at the left edge', () => {
  const {
    context, documentElement, drawerRail, modeRailAnchor, artistList, pendingTimers, rootStyles, settledEvents,
  } = loadHelper({ isMobile: false });
  context.syncArtistsDrawerVisibility();

  drawerRail.dispatchEvent({ type: 'pointerenter', target: drawerRail });

  const idleTimer = [...pendingTimers.values()].find(callback => callback.delay === 30000);
  assert.ok(idleTimer, 'a stationary cursor must not cancel the inactivity timer');
  idleTimer();
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), true);
  assert.equal(modeRailAnchor.hidden, false);
  assert.equal(rootStyles.get('--compact-rail-width'), '261px');
  // Owner 2026-11-18: once the narrower side bar settles, the gallery refits its cards to the freed width.
  const settledBefore = settledEvents.length;
  documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
  documentElement.dispatchEvent({ type: 'transitionend', target: documentElement, propertyName: '--compact-rail-width' });
  assert.equal(settledEvents.length, settledBefore + 1);

  modeRailAnchor.dispatchEvent({ type: 'pointerenter', target: modeRailAnchor });
  assert.equal(
    drawerRail.classList.contains('is-library-mode-rail-hidden'),
    true,
    'showing the anchor under a stationary cursor must not reopen the rail',
  );
  context.document.dispatchEvent({ type: 'pointermove', clientX: 2, clientY: 700 });
  assert.equal(
    drawerRail.classList.contains('is-library-mode-rail-hidden'),
    true,
    'near the edge must not reveal the rail',
  );
  context.document.dispatchEvent({ type: 'pointermove', clientX: 1, clientY: 700 });
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), false);
  assert.equal(modeRailAnchor.hidden, true);
  assert.equal(rootStyles.get('--compact-rail-width'), '320px');

  const nextIdleTimer = [...pendingTimers.values()].find(callback => callback.delay === 30000);
  nextIdleTimer();
  context.handleArtistsDrawerClick({
    target: {
      closest: selector => selector === '[data-reveal-library-mode-rail="1"]' ? modeRailAnchor : null,
    },
    preventDefault() {},
  });
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), false);

  artistList.dispatchEvent({ type: 'scroll', target: artistList });
  assert.ok(
    [...pendingTimers.values()].some(callback => callback.delay === 30000),
    'tree scrolling must reset the desktop idle timer',
  );
});

test('a redraw while the view buttons are hidden keeps the side bar at its narrow width', () => {
  // Owner 2026-12-29: scrolling loaded more albums, the side bar grew back to 320px and the albums shrank.
  const { context, drawerRail, pendingTimers, rootStyles } = loadHelper({ isMobile: false });
  context.syncArtistsDrawerVisibility();
  [...pendingTimers.values()].find(callback => callback.delay === 30000)();
  context.syncArtistsDrawerVisibility();
  context.syncArtistTreeFoldVisibility();
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), true);
  assert.equal(rootStyles.get('--compact-rail-width'), '261px');
});

test('a view response that lands while the view rail slides back leaves the panel unfolded, with the rail\'s own buttons', () => {
  const {
    context, documentElement, drawerRail, expandedTree, compactNavigation, navigationButton, pendingTimers,
  } = loadHelper({ isMobile: false });
  const expectUnfoldedAtRest = (when) => {
    // "is-expanding" hides the view rail's buttons and draws the folded panel's, which fold the panel, in their place.
    for (const name of ['is-transitioning', 'is-expanding', 'is-collapsing', 'is-folded']) {
      assert.equal(drawerRail.classList.contains(name), false, `${when}: ${name}`);
    }
    assert.equal(compactNavigation.hidden, true, `${when}: the folded panel's buttons stay hidden`);
    assert.equal(navigationButton.hidden, true, when);
    assert.equal(expandedTree.hidden, false, when);
  };
  const settle = () => {
    documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
    documentElement.dispatchEvent({ type: 'transitionend', target: documentElement, propertyName: '--compact-rail-width' });
  };
  context.syncArtistsDrawerVisibility();
  drawerRail.dispatchEvent({ type: 'pointerenter', target: drawerRail });
  [...pendingTimers.values()].find(callback => callback.delay === 30000)();
  context.syncArtistsDrawerVisibility();
  expectUnfoldedAtRest('while the rail hides');
  settle();

  context.document.dispatchEvent({ type: 'pointermove', clientX: 1, clientY: 700 });
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), false);
  context.syncArtistsDrawerVisibility();
  expectUnfoldedAtRest('while the rail comes back');
  settle();
  expectUnfoldedAtRest('once the rail is back');
});

test('a view response that lands while the panel folds or unfolds keeps the motion, and its end clears it', () => {
  const { context, documentElement, drawerRail } = loadHelper({ isMobile: false });
  context.syncArtistsDrawerVisibility();
  for (const name of ['is-collapsing', 'is-expanding']) {
    context.toggleArtistTreeFold();
    context.syncArtistsDrawerVisibility();
    assert.equal(drawerRail.classList.contains(name), true, name);
    documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
    documentElement.dispatchEvent({ type: 'transitionend', target: documentElement, propertyName: '--compact-rail-width' });
    assert.equal(drawerRail.classList.contains(name), false, `${name} after the motion`);
  }
});

test('a modal over the gallery keeps the left edge from expanding the side panel', () => {
  // Owner 2026-11-16: "when some kind of modal opened ... moving a mouse/cursor to the left side of the
  // screen SHOULD NOT trigger side bar expanding".
  const { context, drawerRail, modeRailAnchor, pendingTimers, rootStyles, body } = loadHelper({ isMobile: false });
  context.syncArtistsDrawerVisibility();
  drawerRail.dispatchEvent({ type: 'pointerenter', target: drawerRail });
  [...pendingTimers.values()].find(callback => callback.delay === 30000)();
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), true);

  body.classList.add('modal-open');
  context.document.dispatchEvent({ type: 'pointermove', clientX: 0, clientY: 400 });
  context.document.dispatchEvent({ type: 'pointermove', clientX: 1, clientY: 700 });
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), true);
  assert.equal(modeRailAnchor.hidden, false);
  assert.equal(rootStyles.get('--compact-rail-width'), '261px');

  body.classList.remove('modal-open');
  context.document.dispatchEvent({ type: 'pointermove', clientX: 1, clientY: 700 });
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), false, 'without a modal the edge still reveals');
  assert.equal(rootStyles.get('--compact-rail-width'), '320px');
});

test('folded desktop navigation keeps the library mode rail visible', () => {
  const { context, drawerRail, modeRailAnchor, pendingTimers } = loadHelper({
    isMobile: false, artistTreeFolded: true,
  });
  context.syncArtistsDrawerVisibility();

  for (const callback of pendingTimers.values()) callback();
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), false);
  assert.equal(modeRailAnchor.hidden, true);
});

test('custom collections mode ignores a stale prior collection when its page is closed', async () => {
  const { context } = loadHelper();
  context.state.ui.nonAlbumCollectionName = 'Night';
  const requests = stubCatalogFetch(context);
  let renderedOptions = null;
  context.window.NavigationTree = {
    renderSeparator: ({ label }) => `<div class="navigation-tree-separator" role="separator" aria-label="${label}"></div>`,
    renderSkeleton: () => '',
    renderItem(options) { renderedOptions = options; return '<button>Night</button>'; },
  };

  const pending = context.setLibraryNavigationMode('custom-collections');
  requests[0].respond([{ name: 'Night', count: 2 }]);
  await pending;

  assert.equal(renderedOptions.selected, false);
});

test('custom collections mode selects the collection whose page is open', async () => {
  const { context } = loadHelper();
  context.state.ui.nonAlbumCollectionName = 'Night';
  context.state.ui.nonAlbumLibraryWide = true;
  const requests = stubCatalogFetch(context);
  const originalQuerySelector = context.document.querySelector.bind(context.document);
  context.document.querySelector = selector => (
    selector === '#non-album-modal:not([hidden])'
      ? { hidden: false }
      : originalQuerySelector(selector)
  );
  const renderedOptions = [];
  context.window.NavigationTree = {
    renderSeparator: ({ label }) => `<div role="separator" aria-label="${label}"></div>`,
    renderSkeleton: () => '',
    renderItem(options) { renderedOptions.push(options); return '<button></button>'; },
  };

  const pending = context.setLibraryNavigationMode('custom-collections');
  requests[0].respond([{ name: 'Night', count: 119 }]);
  await pending;

  assert.equal(renderedOptions.find(option => option.key === 'all-loose-tracks').selected, false);
  assert.equal(renderedOptions.find(option => option.key === 'Night').selected, true);
});

test('library navigation delegates modes and routes Loose Tracks without per-row listeners', () => {
  const { context } = loadHelper();
  const calls = [];
  context.setLibraryNavigationMode = mode => { calls.push(['mode', mode]); };
  context.openLooseTracksPage = options => { calls.push(['loose-tracks', options]); };
  context.closeArtistsDrawer = options => { calls.push(['close', options]); };
  context.window.NavigationTree = { setSelection: (list, key) => calls.push(['selection', list?.id, key]) };
  context.isArtistsDrawerMobileViewport = () => true;
  let prevented = 0;
  const event = target => ({ target, preventDefault() { prevented += 1; } });
  const mode = { getAttribute: () => 'custom-collections' };
  assert.equal(context.handleLibraryNavigationClick(event({
    closest: selector => selector === '[data-library-navigation-mode]' ? mode : null,
  })), true);
  const collection = { getAttribute: () => 'Night' };
  assert.equal(context.handleLibraryNavigationClick(event({
    closest: selector => selector === '[data-open-custom-collection]' ? collection : null,
  })), true);
  const allLooseTracks = { getAttribute: () => '1' };
  assert.equal(context.handleLibraryNavigationClick(event({
    closest: selector => selector === '[data-open-loose-tracks]' ? allLooseTracks : null,
  })), true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [
    ['mode', 'custom-collections'],
    ['loose-tracks', { collectionName: 'Night' }],
    ['close', { restoreFocus: false }],
    ['loose-tracks', { collectionName: '' }],
    ['close', { restoreFocus: false }],
  ]);
  assert.equal(prevented, 3);
});

test('compact Artists and Custom Collections actions restore the selected expanded view', () => {
  for (const mode of ['artists', 'custom-collections']) {
    const { context } = loadHelper({ artistTreeFolded: true });
    const calls = [];
    context.setLibraryNavigationMode = selectedMode => { calls.push(selectedMode); };
    context.toggleArtistTreeFold = () => { calls.push('expand'); };
    const button = {
      getAttribute: name => name === 'data-library-navigation-mode' ? mode : '',
    };

    const handled = context.handleArtistsDrawerClick({
      target: { closest: selector => selector === '[data-toggle-artist-tree-fold="1"]' ? button : null },
      preventDefault() {},
    });

    assert.equal(handled, true);
    assert.deepEqual(calls, [mode, 'expand']);
  }
});

test('compact Artists and Custom Collections template actions route and expand together', () => {
  const template = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'templates', 'index.html'), 'utf8');
  const compactNavigation = template.slice(
    template.indexOf('<nav class="shell-navigation-compact"'),
    template.indexOf('</nav>', template.indexOf('<nav class="shell-navigation-compact"')),
  );

  assert.match(compactNavigation, /Artist Tree[\s\S]*data-toggle-artist-tree-fold[\s\S]*data-library-navigation-mode[^}]*artists/);
  assert.match(compactNavigation, /Custom Collections[\s\S]*data-toggle-artist-tree-fold[\s\S]*data-library-navigation-mode[^}]*custom-collections/);
  assert.doesNotMatch(compactNavigation, /data-library-navigation-mode[^}]*loose-tracks/);
});

test('library navigation uses the approved collection glyph and generic mobile close label', () => {
  const template = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'templates', 'index.html'), 'utf8');
  const collectionActions = template.match(/action_button\('Custom Collections'[\s\S]*?<\/svg>\{% endcall %\}/g) || [];

  assert.equal(collectionActions.length, 2);
  for (const action of collectionActions) {
    assert.match(action, /M6 14V3\.5c2\.7 2\.2 5\.3 3\.4 8\.5 4\.6V14/);
    assert.match(action, /ellipse cx="3\.5" cy="15" rx="3" ry="2\.2"/);
    assert.match(action, /ellipse cx="11\.8" cy="15\.5" rx="3" ry="2\.2"/);
    assert.match(action, /circle cx="15\.5" cy="15" r="5\.2"/);
    assert.match(action, /m19\.2 18\.7 3\.3 3\.3/);
  }
  assert.doesNotMatch(template, /action_button\('Loose Tracks'[\s\S]*data-library-navigation-mode/);
  assert.match(template, /action_button\('Close library navigation'/);
  assert.doesNotMatch(template, /Back from Artists/);
});

{
  const { context, drawerRail } = loadHelper({
    artistTreeFolded: null,
    savedArtistTreeFolded: true,
  });
  drawerRail.dataset.shellDefaultCollapsed = 'false';

  const folded = context.syncArtistTreeFoldVisibility();

  assert.equal(folded, true);
  assert.equal(context.state.ui.artistTreeFolded, true);
}

{
  const { context, drawerRail, drawerBackdrop, body } = loadHelper({ isMobile: true });

  const opened = context.openArtistsDrawer();

  assert.equal(opened, true);
  assert.equal(context.state.ui.artistsDrawerOpen, true);
  assert.equal(drawerRail.getAttribute('aria-hidden'), 'false');
  assert.equal(drawerBackdrop.hidden, false);
  assert.equal(drawerRail.classList.contains('is-mobile-drawer-open'), true);
  assert.equal(body.classList.contains('artists-drawer-open'), true);
}

test('mobile mode rail stays visible and never exposes the edge anchor', () => {
  const { context, drawerRail, modeRailAnchor } = loadHelper({ isMobile: true });
  context.state.ui.artistsDrawerOpen = true;
  const visible = context.setMobileLibraryModeRailVisible(false);

  assert.equal(visible, true);
  assert.equal(context.state.ui.mobileLibraryModeRailVisible, true);
  assert.equal(drawerRail.classList.contains('is-mobile-mode-rail-hidden'), false);
  assert.equal(modeRailAnchor.hidden, true);
});

test('first drawer open selects the button for the tree already displayed', () => {
  const { context, artistList, navigationHeading } = loadHelper({ isMobile: true });
  const artistsButton = createElement();
  artistsButton.setAttribute('data-library-navigation-mode', 'artists');
  const collectionsButton = createElement();
  collectionsButton.setAttribute('data-library-navigation-mode', 'custom-collections');
  context.document.querySelectorAll = selector => selector === '[data-library-navigation-mode]'
    ? [artistsButton, collectionsButton]
    : [];
  artistList.dataset.navigationTree = 'custom-collections';

  context.openArtistsDrawer();

  assert.equal(artistsButton.getAttribute('aria-pressed'), 'false');
  assert.equal(artistsButton.classList.contains('is-active'), false);
  assert.equal(collectionsButton.getAttribute('aria-pressed'), 'true');
  assert.equal(collectionsButton.classList.contains('is-active'), true);
  assert.equal(navigationHeading.textContent, 'Custom Collections');
});

test('closing the phone drawer returns focus to the hamburger on screen, not the off-screen tablet button', () => {
  // artistTreeDrawer.spec.js: the close button returns focus to its opener, as main's #mobile-library-button did.
  const { context } = loadHelper({ isMobile: true });
  let focused = null;
  const opener = (rects) => ({ getClientRects: () => rects, focus() { focused = this; } });
  const tabletButton = opener([]);
  const galleryHamburger = opener([{}]);
  context.document.querySelectorAll = selector => (selector === '[data-toggle-artists-drawer="1"]:not([hidden])'
    ? [tabletButton, galleryHamburger] : []);

  context.openArtistsDrawer();
  context.closeArtistsDrawer();

  assert.equal(focused, galleryHamburger);
});

test('drawer hamburgers open their owning tree mode', () => {
  const { context } = loadHelper({ isMobile: true });
  const modes = [];
  let toggles = 0;
  context.setLibraryNavigationMode = async mode => { modes.push(mode); };
  context.toggleArtistsDrawer = () => { toggles += 1; };

  for (const mode of ['custom-collections', 'artists']) {
    const trigger = {
      getAttribute: name => name === 'data-library-navigation-mode' ? mode : null,
    };
    context.handleArtistsDrawerClick({
      target: { closest: selector => selector === '[data-toggle-artists-drawer="1"]' ? trigger : null },
      preventDefault() {},
    });
  }

  assert.deepEqual(modes, ['custom-collections', 'artists']);
  assert.equal(toggles, 2);
});

test('drawer hamburger selects the mode of the tree already displayed', () => {
  const { context, artistList } = loadHelper({ isMobile: true });
  const modes = [];
  context.setLibraryNavigationMode = async mode => { modes.push(mode); };
  context.toggleArtistsDrawer = () => {};

  for (const [displayedMode, staleTriggerMode] of [
    ['artists', 'custom-collections'],
    ['custom-collections', 'artists'],
  ]) {
    artistList.dataset.navigationTree = displayedMode;
    const trigger = {
      getAttribute: name => name === 'data-library-navigation-mode' ? staleTriggerMode : null,
    };
    context.handleArtistsDrawerClick({
      target: { closest: selector => selector === '[data-toggle-artists-drawer="1"]' ? trigger : null },
      preventDefault() {},
    });
  }

  assert.deepEqual(modes, ['artists', 'custom-collections']);
});

test('on a phone, a tree entry that opens a view closes the drawer; a folding group heading keeps it open', () => {
  const linkSelector = '#sidebar-list a[data-navigation-tree-item]:not([aria-disabled="true"])';
  for (const [entry, closes] of [['an artist, All artists, a series or a collection link', true], ['a group heading', false]]) {
    const { context, drawerRail } = loadHelper({ isMobile: true });
    context.state.ui.artistsDrawerOpen = true;
    drawerRail.contains = () => true;
    let prevented = false;
    const handled = context.handleArtistsDrawerClick({
      target: { closest: selector => (closes && selector === linkSelector ? {} : null) },
      preventDefault() { prevented = true; },
    });
    // The entry's own handler still opens its view.
    assert.equal(handled, false, entry);
    assert.equal(prevented, false, entry);
    assert.equal(context.state.ui.artistsDrawerOpen, !closes, entry);
  }
});

// Owner 2026-11-18: the side bar follows the main panel, from one owner (syncLibraryNavigationToMainPanel).
function openLibraryPage(context, { libraryWide = true, collectionName = '' } = {}) {
  let open = true;
  context.state.ui.nonAlbumLibraryWide = libraryWide;
  context.state.ui.nonAlbumCollectionName = collectionName;
  const originalQuerySelector = context.document.querySelector.bind(context.document);
  context.document.querySelector = selector => (
    selector === '#non-album-modal:not([hidden])' ? (open ? {} : null) : originalQuerySelector(selector)
  );
  return { close() { open = false; } };
}

test('a library Loose Tracks page owns the selection; an artist Loose Tracks page does not', () => {
  // Owner 2026-11-15: on a collection page, the Artists tree selects nothing (derived, never stored).
  const { context } = loadHelper({ isMobile: false });
  openLibraryPage(context, { libraryWide: true, collectionName: 'Mix' });
  assert.equal(context.libraryLooseTracksPageOpen(), true);
  openLibraryPage(context, { libraryWide: false });
  assert.equal(context.libraryLooseTracksPageOpen(), false);
});

test('the tree follows the main panel: a collection page, then the gallery it leaves for', () => {
  const { context } = loadHelper({ isMobile: false });
  const modes = [];
  context.setLibraryNavigationMode = async (mode) => { modes.push(mode); context.state.ui.libraryNavigationMode = mode; };
  context.state.ui.libraryNavigationMode = 'artists';
  context.state.view = { query: '', selected_artist: 'Rhapsody', artists_sidebar: [{ artist: 'Rhapsody' }] };
  context.syncLibraryNavigationToMainPanel();

  const page = openLibraryPage(context, { collectionName: 'Женя машина' });
  assert.equal(context.syncLibraryNavigationToMainPanel(), true, 'a collection page shows the Custom Collections tree');
  assert.deepEqual(modes, ['custom-collections']);

  // The rail can show the other tree while the main panel stays: nothing switches back on a redraw.
  context.state.ui.libraryNavigationMode = 'artists';
  assert.equal(context.syncLibraryNavigationToMainPanel(), false);

  page.close();
  context.state.ui.libraryNavigationMode = 'custom-collections';
  context.state.view = { query: 'rhapsody', selected_artist: 'Rhapsody', artists_sidebar: [{ artist: 'Rhapsody' }] };
  assert.equal(context.syncLibraryNavigationToMainPanel(), true, 'an artist in the gallery shows the Artists tree');
  assert.deepEqual(modes, ['custom-collections', 'artists']);
});

test('a search that found no artist keeps the tree until its best match decides', () => {
  const { context } = loadHelper({ isMobile: false });
  const modes = [];
  context.setLibraryNavigationMode = async (mode) => { modes.push(mode); context.state.ui.libraryNavigationMode = mode; };
  context.state.ui.libraryNavigationMode = 'custom-collections';
  context.state.ui.pendingViewTransition = true;
  context.state.view = { query: 'alas', selected_artist: '', artists_sidebar: [] };
  assert.equal(context.syncLibraryNavigationToMainPanel(), false, 'nothing moves while the search loads');
  context.state.ui.pendingViewTransition = false;
  assert.equal(context.syncLibraryNavigationToMainPanel(), false, 'no artist: the tree stays for a collection match');
  context.state.view = { query: 'rhapsody', selected_artist: 'Rhapsody', artists_sidebar: [{ artist: 'Rhapsody' }] };
  assert.equal(context.syncLibraryNavigationToMainPanel(), true, 'an artist match moves it to Artists');
  assert.deepEqual(modes, ['artists']);
});

test('mobile artist-tree scrolling does not schedule a mode-rail hide', () => {
  const { context, artistList, pendingTimers } = loadHelper({ isMobile: true });
  context.state.ui.artistsDrawerOpen = true;
  context.setMobileLibraryModeRailVisible(true);
  context.installMobileLibraryModeRailGestures();

  artistList.dispatchEvent({ type: 'scroll' });

  assert.equal(pendingTimers.size, 0);
});

test('returning to desktop clears every mobile-only tree rail state', () => {
  const { context, drawerRail, modeRailAnchor, expandedTree, compactNavigation } = loadHelper({ isMobile: true });
  context.state.ui.artistsDrawerOpen = true;
  context.setMobileLibraryModeRailVisible(false);
  context.syncArtistsDrawerVisibility();
  context.isArtistsDrawerMobileViewport = () => false;

  context.syncArtistsDrawerVisibility();

  assert.equal(drawerRail.classList.contains('is-mobile-mode-rail-hidden'), false);
  assert.equal(drawerRail.classList.contains('is-mobile-drawer'), false);
  assert.equal(drawerRail.classList.contains('is-mobile-drawer-open'), false);
  assert.equal(drawerRail.classList.contains('is-transitioning'), false);
  assert.equal(modeRailAnchor.hidden, true);
  assert.equal(expandedTree.hidden, false);
  assert.equal(compactNavigation.hidden, true);
});

test('pointer mode selection releases focus while the mobile rail stays visible', () => {
  const { context, drawerRail, modeRailAnchor, pendingTimers } = loadHelper({ isMobile: true });
  context.state.ui.artistsDrawerOpen = true;
  context.setLibraryNavigationMode = async () => 'artists';
  let blurred = 0;
  const mode = { getAttribute: () => 'artists', blur() { blurred += 1; } };

  context.handleLibraryNavigationClick({
    detail: 1,
    target: { closest: selector => selector === '[data-library-navigation-mode]' ? mode : null },
    preventDefault() {},
  });

  assert.equal(blurred, 1);
  assert.equal([...pendingTimers.values()].filter(callback => callback.delay === 3500).length, 0);
  assert.equal(drawerRail.classList.contains('is-mobile-mode-rail-hidden'), false);
  assert.equal(modeRailAnchor.hidden, true);
});

test('navigation tree rows stay on one line and expose the edge anchor chevron', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'app-chrome.css'), 'utf8');
  const template = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'templates', 'index.html'), 'utf8');

  assert.doesNotMatch(css, /\.shell-navigation-rail \.artist-link \.artist-name-label\s*\{/s);
  assert.match(css, /--app-sidebar-width:\s*320px/);
  assert.match(template, /mobile-tree-edge-anchor[\s\S]*&rsaquo;/);
});

test('the phone drawer is at most 320px and 75% of the screen, independent of the desktop side bar', () => {
  // Owner 2026-12-07: the phone drawer is capped at 75% of the screen; FTC-GALLERY-STARTUP-006M measures 292.5px at 390px.
  const cssRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css');
  const mobile = fs.readFileSync(path.join(cssRoot, 'mobile-layout.css'), 'utf8');
  const chrome = fs.readFileSync(path.join(cssRoot, 'app-chrome.css'), 'utf8');
  const phoneRail = mobile.match(/\.shell-layout \.shell-navigation-rail \{([^}]*)\}/)[1];
  for (const property of ['width', 'min-width', 'max-width']) {
    assert.match(phoneRail, new RegExp(`(?:^|[\\s;])${property}:\\s*min\\(320px, 75vw\\)`));
  }
  assert.doesNotMatch(chrome, /min-width:\s*min\(var\(--app-sidebar-width\), calc\(100vw - 56px\)\)/);
});

{
  const {
    context, drawerRail, foldButton, navigationButton, expandedTree, compactNavigation, artistList, appShell,
    documentElement, resizeEvents, startingEvents, settledEvents,
  } = loadHelper({ isMobile: false });
  drawerRail.contains = target => target === foldButton;
  context.document.activeElement = foldButton;
  navigationButton.focus = () => { context.document.activeElement = navigationButton; };

  const folded = context.toggleArtistTreeFold();

  assert.equal(startingEvents.length, 1);
  assert.equal(startingEvents[0].folded, false, 'The gallery anchor must be captured before folded layout begins');
  // Owner 2026-12-07: the gallery resizes continuously with the edge, from its current width to the folded one.
  assert.deepEqual({ ...startingEvents[0].event.detail.railWidth }, { from: 320, to: 64 });
  assert.equal(folded, true);
  assert.equal(context.state.ui.artistTreeFolded, true);
  assert.equal(context.state.ui.shellLayoutPreferences.artistTreeFolded, true);
  assert.equal(context.persistShellLayoutPreferencesCallCount, 1);
  assert.equal(appShell.classList.contains('is-artist-tree-folded'), true);
  assert.equal(drawerRail.classList.contains('is-folded'), true);
  // Owner 2026-11-16: while the edge moves, the expanded text stays and fades instead of vanishing.
  assert.equal(drawerRail.classList.contains('is-collapsing'), true);
  assert.equal(expandedTree.hidden, false);
  assert.equal(compactNavigation.hidden, false);
  assert.equal(artistList.hidden, false);
  assert.equal(foldButton.hidden, true);
  assert.equal(navigationButton.hidden, false);
  assert.equal(navigationButton.getAttribute('aria-expanded'), 'false');
  assert.equal(foldButton.getAttribute('aria-expanded'), 'false');
  assert.equal(context.document.activeElement, navigationButton);
  assert.equal(resizeEvents.length, 0);
  documentElement.dispatchEvent({
    type: 'transitionend',
    target: documentElement,
    propertyName: '--compact-player-width',
  });
  assert.equal(resizeEvents.length, 0);
  documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
  documentElement.dispatchEvent({
    type: 'transitionend',
    target: documentElement,
    propertyName: '--compact-rail-width',
  });
  assert.equal(resizeEvents.length, 0);
  assert.equal(settledEvents.length, 1);
  assert.equal(drawerRail.classList.contains('is-collapsing'), false);
  assert.equal(expandedTree.hidden, true);
  assert.equal(artistList.hidden, true);
  documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
  documentElement.dispatchEvent({
    type: 'transitionend',
    target: documentElement,
    propertyName: '--compact-rail-width',
  });
  assert.equal(resizeEvents.length, 0);
  assert.equal(settledEvents.length, 1);
}

{
  const { context, documentElement, pendingTimers, resizeEvents, settledEvents } = loadHelper({ isMobile: false });

  context.toggleArtistTreeFold();
  context.toggleArtistTreeFold();

  assert.equal([...pendingTimers.values()].filter(callback => callback.delay === 470).length, 1);
  // Owner 2026-12-12: the edge transition the second toggle replaced is cancelled after it has started listening.
  // That cancel does not settle the tree at the half-open width; the second toggle's own transition does.
  documentElement.dispatchEvent({ type: 'transitioncancel', target: documentElement, propertyName: '--compact-rail-width' });
  assert.equal(settledEvents.length, 0, 'the replaced transition does not settle the tree');
  documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
  documentElement.dispatchEvent({
    type: 'transitionend',
    target: documentElement,
    propertyName: '--compact-rail-width',
  });
  assert.equal(resizeEvents.length, 0);
  assert.equal(settledEvents.length, 1);
  assert.equal([...pendingTimers.values()].filter(callback => callback.delay === 470).length, 0);
}

{
  const { context, documentElement, pendingTimers, resizeEvents, settledEvents } = loadHelper({ isMobile: false });

  context.toggleArtistTreeFold();
  const [finishAfterMissingTransition] = pendingTimers.values();
  finishAfterMissingTransition();

  assert.equal(resizeEvents.length, 0);
  assert.equal(settledEvents.length, 1);
  assert.equal(pendingTimers.size, 0);
  documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
  documentElement.dispatchEvent({
    type: 'transitionend',
    target: documentElement,
    propertyName: '--compact-rail-width',
  });
  assert.equal(resizeEvents.length, 0);
  assert.equal(settledEvents.length, 1);
}

{
  const {
    context, drawerRail, foldButton, navigationButton, expandedTree, compactNavigation, artistList, appShell,
    documentElement,
  } = loadHelper({ isMobile: false });
  context.state.ui.artistTreeFolded = true;
  context.syncArtistTreeFoldVisibility();
  context.document.activeElement = navigationButton;
  context.document.getElementById('shell-navigation-rail').contains = target => target === navigationButton;
  foldButton.focus = () => { context.document.activeElement = foldButton; };

  const folded = context.toggleArtistTreeFold();

  assert.equal(folded, false);
  assert.equal(expandedTree.hidden, false);
  assert.equal(artistList.hidden, false);
  assert.equal(foldButton.hidden, false);
  assert.equal(compactNavigation.hidden, false);
  assert.equal(drawerRail.classList.contains('is-expanding'), true);
  assert.equal(drawerRail.classList.contains('is-transitioning'), true);
  assert.equal(context.document.activeElement, navigationButton);
  documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
  documentElement.dispatchEvent({
    type: 'transitionend',
    target: documentElement,
    propertyName: '--compact-rail-width',
  });
  assert.equal(expandedTree.hidden, false);
  assert.equal(compactNavigation.hidden, true);
  assert.equal(artistList.hidden, false);
  assert.equal(foldButton.hidden, false);
  assert.equal(navigationButton.hidden, true);
  assert.equal(foldButton.getAttribute('aria-expanded'), 'true');
  assert.equal(appShell.classList.contains('is-artist-tree-folded'), false);
  assert.equal(drawerRail.classList.contains('is-expanding'), false);
  assert.equal(drawerRail.classList.contains('is-transitioning'), false);
  assert.equal(context.document.activeElement, foldButton);
}

{
  const { context, navigationButton, drawerRail } = loadHelper({ isMobile: false, artistTreeFolded: true });
  context.state.view.shell_layout.slots.navigation_rail.content_kind = 'custom_collections';
  let navigationMode = null;
  // The Artist Tree button names its mode; the shared owner switches the tree (setLibraryNavigationMode).
  navigationButton.setAttribute('data-library-navigation-mode', 'artists');
  context.setLibraryNavigationMode = async mode => {
    navigationMode = mode;
    drawerRail.setAttribute('data-library-navigation-mode', mode);
  };
  navigationButton.closest = selector => (
    selector === '[data-toggle-artist-tree-fold="1"]' ? navigationButton : null
  );

  const handled = context.handleArtistsDrawerClick({
    target: navigationButton,
    preventDefault() {},
  });

  assert.equal(handled, true);
  assert.equal(navigationMode, 'artists');
  assert.equal(context.state.ui.artistTreeFolded, false);
}

{
  const { context, navigationButton, drawerRail } = loadHelper({ isMobile: false, artistTreeFolded: true });
  context.state.view.shell_layout.slots.navigation_rail.content_kind = 'playlist_sidebar';
  drawerRail.setAttribute('data-library-navigation-mode', 'artists');
  context.setLibraryNavigationMode = async () => {};
  navigationButton.closest = selector => (
    selector === '[data-toggle-artist-tree-fold="1"]' ? navigationButton : null
  );

  context.handleArtistsDrawerClick({ target: navigationButton, preventDefault() {} });

  assert.equal(context.state.ui.artistTreeFolded, true);
}

{
  const { context, foldButton, artistList, appShell } = loadHelper({ isMobile: true });
  context.state.ui.artistTreeFolded = true;

  context.syncArtistTreeFoldVisibility();

  assert.equal(context.state.ui.artistTreeFolded, true);
  assert.equal(foldButton.hidden, true);
  assert.equal(artistList.hidden, false);
  assert.equal(appShell.classList.contains('is-artist-tree-folded'), false);
}

{
  const { context, drawerRail, drawerBackdrop, body } = loadHelper({ isMobile: false });
  context.state.ui.artistsDrawerOpen = true;

  context.syncArtistsDrawerVisibility();

  assert.equal(context.state.ui.artistsDrawerOpen, false);
  assert.equal(drawerRail.classList.contains('is-mobile-drawer'), false);
  assert.equal(drawerBackdrop.hidden, true);
  assert.equal(body.classList.contains('artists-drawer-open'), false);
}

{
  const { context, drawerRail, drawerBackdrop, body } = loadHelper({ isMobile: true });
  context.state.ui.artistsDrawerOpen = true;
  context.state.view.shell_layout.slots.navigation_rail.content_kind = 'playlist_sidebar';

  context.syncArtistsDrawerVisibility();

  assert.equal(context.state.ui.artistsDrawerOpen, false);
  assert.equal(drawerRail.classList.contains('is-mobile-drawer'), false);
  assert.equal(drawerBackdrop.hidden, true);
  assert.equal(body.classList.contains('artists-drawer-open'), false);
}

{
  const { context } = loadHelper({ isMobile: true });
  context.state.view.shell_layout.slots.navigation_rail.content_kind = 'playlist_sidebar';

  const opened = context.openArtistsDrawer();

  assert.equal(opened, false);
  assert.equal(context.state.ui.artistsDrawerOpen, false);
}


{
  const { context } = loadHelper({ isMobile: true });
  context.state.ui.artistsDrawerOpen = true;
  let prevented = false;
  let propagationStopped = false;
  const target = {
    closest(selector) {
      return selector === '#artist-tree-context-menu' ? this : null;
    },
  };

  const handled = context.handleArtistsDrawerClick({
    target,
    preventDefault() { prevented = true; },
    stopImmediatePropagation() { propagationStopped = true; },
  });

  assert.equal(handled, false);
  assert.equal(prevented, false);
  assert.equal(propagationStopped, false);
  assert.equal(context.state.ui.artistsDrawerOpen, true);
}

// A pending hidden-tree reveal runs only after expansion settles. Ordinary
// expansion without a reveal must retain the user's existing scroll position.
for (const pendingArtist of ['', 'Latest Artist']) {
  const { context, documentElement } = loadHelper({ isMobile: false, artistTreeFolded: true });
  context.state.ui.pendingSidebarRevealArtist = pendingArtist;
  let renders = 0;
  context.renderSidebar = () => { renders += 1; };
  context.toggleArtistTreeFold();
  assert.equal(renders, 0);
  documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
  documentElement.dispatchEvent({ type: 'transitionend', target: documentElement,
    propertyName: '--compact-rail-width' });
  assert.equal(renders, pendingArtist ? 1 : 0);
}

{
  const { context } = loadHelper({ isMobile: true });
  const opener = createElement();
  opener.setAttribute('data-search-results', 'true');
  opener.setAttribute('aria-description', 'Search results available in Artists');
  const originalGetElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = id => id === 'mobile-library-button' ? opener : originalGetElementById(id);
  context.openArtistsDrawer();
  assert.equal(opener.getAttribute('aria-expanded'), 'true');
  assert.equal(opener.getAttribute('data-search-results'), null);
  assert.equal(opener.getAttribute('aria-description'), null);
}

{
  // Owner 2026-11-15: a search that opens the folded tree must not render results at the
  // folded width and then shift them while the rail animates open.
  const {
    context, drawerRail, expandedTree, compactNavigation, documentElement, pendingTimers, settledEvents, startingEvents,
  } = loadHelper({ isMobile: false });
  const frames = [];
  context.scheduleBrowserAnimationFrame = (callback) => { frames.push(callback); return frames.length; };
  context.state.ui.artistTreeFolded = true;
  context.syncArtistTreeFoldVisibility();

  const folded = context.toggleArtistTreeFold({ instant: true });

  assert.equal(folded, false);
  assert.equal(startingEvents[0].event.detail.railWidth, undefined, 'An instant toggle gives the gallery no motion to follow');
  assert.equal(drawerRail.classList.contains('is-transitioning'), false);
  assert.equal(drawerRail.classList.contains('is-expanding'), false);
  assert.equal(expandedTree.hidden, false);
  assert.equal(compactNavigation.hidden, true);
  assert.equal(settledEvents.length, 1, 'The open width is final before the search renders');
  assert.equal([...pendingTimers.values()].filter(callback => callback.delay === 470).length, 0);
  assert.equal(documentElement.getAttribute('data-shell-motion'), 'instant');
  frames.forEach((callback) => callback());
  assert.equal(documentElement.getAttribute('data-shell-motion'), null);
}

test('collapsing the side bar shows the tree of the page on screen, not one only browsed', () => {
  // A tree the user opened without picking an item must not stay highlighted in the collapsed rail.
  const cases = [
    { name: 'Series browsed over an artist gallery', browsing: 'series', view: { selected_artist: 'Artist A' }, expected: ['artists'] },
    { name: 'Custom Collections browsed over the gallery', browsing: 'custom-collections', view: { all_artists_active: true }, expected: ['artists'] },
    { name: 'a series on screen keeps its tree', browsing: 'series', view: { series: 'series-1', selected_series: 'series-1' }, expected: [] },
  ];
  for (const { name, browsing, view, expected } of cases) {
    const { context } = loadHelper({ isMobile: false });
    context.scheduleBrowserAnimationFrame = (callback) => callback();
    const modes = [];
    context.setLibraryNavigationMode = async (mode) => { modes.push(mode); };
    context.state.view = { ...context.state.view, ...view };
    context.state.ui.libraryNavigationMode = browsing;
    context.state.ui.artistTreeFolded = false;
    context.syncArtistTreeFoldVisibility();

    assert.equal(context.toggleArtistTreeFold({ instant: true }), true, name);
    assert.deepEqual(modes, expected, name);

    modes.length = 0;
    context.toggleArtistTreeFold({ instant: true });
    assert.deepEqual(modes, [], `${name}: expanding keeps the tree as it is`);
  }
});

test('an animated collapse moves the rail highlight at its start and swaps the tree only once the panel is hidden', () => {
  const { context, pendingTimers } = loadHelper({ isMobile: false });
  const calls = [];
  context.setLibraryNavigationMode = async (mode) => { calls.push(`tree:${mode}`); };
  context.markLibraryNavigationModeButtons = (mode) => { calls.push(`highlight:${mode}`); };
  context.state.view = { ...context.state.view, selected_artist: 'Artist A' };
  context.state.ui.libraryNavigationMode = 'series';
  context.state.ui.artistTreeFolded = false;
  context.syncArtistTreeFoldVisibility();

  assert.equal(context.toggleArtistTreeFold(), true);

  assert.deepEqual(calls, ['highlight:artists'], 'while the panel folds, only the highlight has moved, once');
  assert.equal(context.state.ui.libraryNavigationMode, 'series', 'the panel still holds the tree it showed');
  for (const callback of [...pendingTimers.values()]) callback();
  assert.deepEqual(calls, ['highlight:artists', 'tree:artists'], 'the tree is put back after the panel is out of sight');
});

test('expanding again before a collapse has settled keeps the browsed tree and its highlight', () => {
  const { context, pendingTimers } = loadHelper({ isMobile: false });
  const calls = [];
  context.setLibraryNavigationMode = async (mode) => { calls.push(`tree:${mode}`); };
  context.markLibraryNavigationModeButtons = (mode) => { calls.push(`highlight:${mode}`); };
  context.state.view = { ...context.state.view, selected_artist: 'Artist A' };
  context.state.ui.libraryNavigationMode = 'series';
  context.state.ui.artistTreeFolded = false;
  context.syncArtistTreeFoldVisibility();

  context.toggleArtistTreeFold();
  context.toggleArtistTreeFold();
  for (const callback of [...pendingTimers.values()]) callback();

  assert.deepEqual(calls, ['highlight:artists', 'highlight:series']);
});

test('desktop Collapse button shares the "Artists" heading centre line', () => {
  // Owner 2026-11-16: "the back fold button in navigation tree is not aligned with Artists".
  const css = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'app-chrome.css'), 'utf8');
  const desktop = css.match(/@media \(min-width: 901px\) \{([\s\S]*?)\n\}/)?.[1] || '';
  // Owner 2026-11-17: less dead space under the header; the 32px heading line is unchanged.
  assert.match(desktop, /\.shell-navigation-rail-header\s*\{[^}]*height:\s*44px;[^}]*padding-bottom:\s*12px/);
  assert.doesNotMatch(css, /\.shell-navigation-rail-header h2\s*\{[^}]*padding-bottom/);
});

test('the Artist tree runs down to the player with no bottom gap', () => {
  // Owner 2026-11-16: "at the bottom of artist tree there's a black padding above the player".
  const root = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css');
  const chrome = fs.readFileSync(path.join(root, 'app-chrome.css'), 'utf8');
  const player = fs.readFileSync(path.join(root, 'runtime', 'non-album-and-player.css'), 'utf8');
  assert.match(chrome, /\.shell-navigation-rail \{[^}]*padding: var\(--app-page-header-top\) 14px 0;/);
  assert.match(player, /has-docked-compact-player #shell-navigation-rail \{[^}]*padding-bottom: 0;/);
});

test('folding reassembles the panel: buttons travel, the edge moves, text fades', () => {
  // Owner 2026-11-16: "buttons go up, right edge goes left, and text items slowly disappearing. The reverse
  // happening on expansion".
  const css = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'app-chrome.css'), 'utf8');
  const source = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'shell-navigation-drawer.js'), 'utf8');
  assert.match(css, /\.is-collapsing #artist-tree-expanded \{[^}]*animation: artist-tree-content-fade-out/);
  assert.match(css, /\.is-expanding \.library-navigation-mode-rail,\s*\.shell-navigation-rail\.is-collapsing \.library-navigation-mode-rail \{ visibility: hidden; \}/);
  assert.doesNotMatch(css, /\.is-expanding \.shell-navigation-compact \{[^}]*animation:/);
  assert.match(source, /function setLibraryViewButtonTravel\(/);
  // Owner 2026-11-17: the buttons ride the edge's own animated width, not a separate animation.
  assert.match(css, /\.is-collapsing\) \.shell-navigation-compact > \[data-library-navigation-mode\] \{\s*translate: calc\(\(var\(--compact-rail-width\) - 64px\) \* var\(--fold-travel-x, 0\)\)/);
  assert.doesNotMatch(source, /\.animate\(/);
});

{
  // Owner 2026-11-16: unfolding is one movement. The compact view buttons also switch the tree, whose
  // re-render re-synced the panel and cancelled the expanding state, so the buttons vanished mid-motion.
  const { context, drawerRail, compactNavigation, documentElement } = loadHelper({ isMobile: false });
  context.state.ui.artistTreeFolded = true;
  context.syncArtistTreeFoldVisibility();
  context.toggleArtistTreeFold();
  assert.equal(drawerRail.classList.contains('is-expanding'), true);
  context.syncArtistTreeFoldVisibility();
  assert.equal(drawerRail.classList.contains('is-expanding'), true, 'a re-sync keeps the motion');
  assert.equal(compactNavigation.hidden, false);
  documentElement.dispatchEvent({ type: 'transitionrun', target: documentElement, propertyName: '--compact-rail-width' });
  documentElement.dispatchEvent({ type: 'transitionend', target: documentElement, propertyName: '--compact-rail-width' });
  assert.equal(drawerRail.classList.contains('is-expanding'), false);
  assert.equal(compactNavigation.hidden, true);
}

test('the desktop side bar waits for an open modal to close before its idle collapse', () => {
  // Owner 2026-11-17: "when modal of any kind open that background overlays, in the background side bar should
  // not collapse on its own. the timer for that will wait until modal is closed. if it was not able to collapse
  // before next modal is open, timer resets".
  const { context, drawerRail, pendingTimers } = loadHelper({ isMobile: false });
  const trackModal = { hidden: true };
  const getElementById = context.document.getElementById;
  context.document.getElementById = id => (id === 'track-modal' ? trackModal : getElementById(id));
  let notifyOverlayChange = null;
  context.MutationObserver = class {
    constructor(callback) { notifyOverlayChange = callback; }
    observe() {}
  };
  const idleTimers = () => [...pendingTimers.values()].filter(callback => callback.delay === 30000);

  context.syncArtistsDrawerVisibility();
  assert.equal(idleTimers().length, 1);

  trackModal.hidden = false;
  notifyOverlayChange();
  assert.equal(idleTimers().length, 0, 'an open modal holds the collapse');

  trackModal.hidden = true;
  notifyOverlayChange();
  assert.equal(idleTimers().length, 1, 'closing the modal starts the full wait again');

  trackModal.hidden = false;
  notifyOverlayChange();
  assert.equal(idleTimers().length, 0, 'the next modal holds it again before it fires');
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), false);

  trackModal.hidden = true;
  notifyOverlayChange();
  idleTimers()[0]();
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), true, 'it collapses once nothing is open');
});

test('the gallery is held behind big overlays until the last is closed, and its scroll bar is measured once', () => {
  const { context } = loadHelper({ isMobile: false });
  const overlays = Object.fromEntries(['track-modal', 'image-lightbox', 'app-form-modal', 'non-album-modal', 'app-confirm-modal'].map(id => [id, { hidden: true, classList: createClassList() }]));
  let measured = 0;
  const gallery = { classList: createClassList(), clientWidth: 990, get offsetWidth() { measured += 1; return 1000; } };
  const getElementById = context.document.getElementById;
  context.document.getElementById = id => (id === 'albums-scroll' ? gallery : overlays[id] || getElementById(id));
  let changed = null;
  context.MutationObserver = class {
    constructor(callback) { changed = callback; }
    observe() {}
  };
  const show = (id, open) => { overlays[id].hidden = !open; changed(); };
  const held = () => gallery.classList.contains('is-behind-overlay');
  context.syncArtistsDrawerVisibility();
  assert.equal(held(), false);

  show('track-modal', true);
  assert.equal(held(), true);
  assert.equal(gallery.classList.contains('has-scroll-bar'), true);
  show('image-lightbox', true);
  show('image-lightbox', false);
  assert.equal(held(), true, 'Album Details is still open');
  assert.equal(measured, 1, 'an overlay over another one measures nothing');
  show('app-confirm-modal', true);
  show('track-modal', false);
  assert.equal(held(), true, 'Album Details closed under a confirmation that is still up');
  show('app-confirm-modal', false);
  assert.equal(held(), false);
  assert.equal(measured, 1, 'closing measures nothing');

  show('non-album-modal', true);
  assert.equal(held(), true, 'the Loose Tracks page');
  show('non-album-modal', false);

  overlays['app-form-modal'].classList.add('app-form-anchored');
  show('app-form-modal', true);
  assert.equal(held(), false, 'a form anchored to its control leaves the gallery free');
  overlays['app-form-modal'].classList.remove('app-form-anchored');
  show('app-form-modal', false);
  show('app-form-modal', true);
  assert.equal(held(), true, 'the same form as a window');
});

test('every search-results marker uses the selection accent, falling back to the player colour', () => {
  const cssRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css');
  const chrome = fs.readFileSync(path.join(cssRoot, 'app-chrome.css'), 'utf8');
  const mobile = fs.readFileSync(path.join(cssRoot, 'mobile-layout.css'), 'utf8');
  assert.match(chrome, /--search-results-accent:\s*var\(--navigation-tree-selection-accent-color,\s*var\(--appearance-player-accent,\s*var\(--appearance-play,/);
  // Owner 2026-12-12: no page-local search dot; every button's dot is the ActionButton indicator dot.
  assert.doesNotMatch(chrome, /\[data-search-(?:results|match)=['"]true['"]\][^{]*::(?:before|after)/);
  // The phone search button's query marker is the shared indicator dot (button-component.css, owner 2026-12-01).
  const buttons = fs.readFileSync(path.join(cssRoot, 'button-component.css'), 'utf8');
  assert.match(buttons, /\[data-indicator='dot'\]:not\(\[aria-expanded='true'\], \.trigger-anchor-open\)::before/);
  assert.match(mobile, /#mobile-library-button\[data-search-results='true'\]\s*\{[^}]*border-color:\s*var\(--search-results-accent\)/s);
  for (const css of [chrome, mobile]) {
    assert.doesNotMatch(css, /search-results='true'\][^{]*\{[^}]*(?:#72baff|#64a8ff|--appearance-info)/s);
  }
});

test('a search with no artist opens the collection holding the most matching tracks, once', async () => {
  // Owner 2026-11-18: the best match in Custom Collections opens the way the best-matching artist does.
  const { context } = loadHelper();
  stubCollectionTree(context);
  context.document.querySelectorAll = () => [];
  context.URL = URL;
  context.escapeHtml = value => String(value);
  let pageOpen = false;
  context.document.querySelector = selector => (selector === '#non-album-modal:not([hidden])' && pageOpen ? {} : null);
  context.isEffectivelyEmptyView = () => true;
  const opened = [];
  context.openLooseTracksPage = ({ collectionName }) => { opened.push(collectionName); pageOpen = true; };
  context.fetch = (path) => Promise.resolve({ ok: true, status: 200, json: async () => ({
    custom_collections: path.includes('q=ace') ? [{ name: 'Car', count: 1 }, { name: 'Disco', count: 4 }] : [],
    loose_tracks_count: path.includes('q=ace') || path.includes('q=solo') ? 5 : 0,
  }) });
  context.state.view.artists_sidebar = [];
  context.state.view.query = 'ace';

  // A redraw during a search that was not just submitted (e.g. after a tag edit) opens nothing.
  await context.syncCustomCollectionSearchIndicator();
  assert.deepEqual(opened, []);

  context.state.ui.customCollectionSearchAutoOpenQuery = 'ace';
  await context.syncCustomCollectionSearchIndicator();
  // Opening the page is the whole step; the page moves the tree (syncLibraryNavigationToMainPanel).
  assert.deepEqual(opened, ['Disco']);
  pageOpen = false;
  await context.syncCustomCollectionSearchIndicator();
  assert.deepEqual(opened, ['Disco'], 'a redraw of the same search does not reopen it');

  // A matching loose track in no collection opens All Loose Tracks.
  context.state.view.query = 'solo';
  context.state.ui.customCollectionSearchAutoOpenQuery = 'solo';
  await context.syncCustomCollectionSearchIndicator();
  assert.deepEqual(opened, ['Disco', '']);

  // An artist match, or an open page, keeps the search where it is.
  pageOpen = false;
  context.state.view.query = 'ace again';
  context.state.ui.customCollectionSearchAutoOpenQuery = 'ace again';
  context.state.view.artists_sidebar = [{ artist: 'Ace Of Base' }];
  await context.syncCustomCollectionSearchIndicator();
  assert.deepEqual(opened, ['Disco', '']);
});

test('the best-collection choice settles the searching loader once it has chosen, opened or not', async () => {
  // FTC-LOOSE-OWNER-003: the loader keeps "Searching" while a loose-only match waits for this choice.
  const { context } = loadHelper();
  stubCollectionTree(context);
  context.document.querySelectorAll = () => [];
  context.document.querySelector = () => null;
  context.URL = URL;
  context.escapeHtml = value => String(value);
  context.isEffectivelyEmptyView = () => true;
  const events = [];
  context.openLooseTracksPage = ({ collectionName }) => events.push(`open ${collectionName}`);
  context.renderLooseTracksSearchSettled = () => events.push(`settled ${context.state.ui.customCollectionSearchAutoOpenQuery}`);
  context.fetch = (path) => Promise.resolve({ ok: true, status: 200, json: async () => ({
    custom_collections: [], loose_tracks_count: path.includes('q=solo') ? 1 : 0,
  }) });
  context.state.view.artists_sidebar = [];

  context.state.view.query = 'solo';
  context.state.ui.customCollectionSearchAutoOpenQuery = 'solo';
  await context.syncCustomCollectionSearchIndicator();
  assert.deepEqual(events, ['open ', 'settled ']);

  // A search the catalog finds nothing for opens nothing, and is settled as well.
  context.state.view.query = 'none';
  context.state.ui.customCollectionSearchAutoOpenQuery = 'none';
  await context.syncCustomCollectionSearchIndicator();
  assert.deepEqual(events, ['open ', 'settled ', 'settled ']);
});

test('a tag edit recounts the open collections tree at once, then takes the saved catalog', async () => {
  // Owner 2026-11-18 (COLL-LIVE-01): a new collection made by a tag edit appears in the tree immediately.
  const { context, artistList } = loadHelper();
  stubCollectionTree(context);
  context.URL = URL;
  context.escapeHtml = value => String(value);
  context.state.ui.libraryNavigationMode = 'custom-collections';
  // The owned library-wide list (the view may hold an empty copy after a refresh).
  context.state.view.library_non_album_tracks = [];
  context.completeLibraryLooseTracks = () => owned;
  const owned = [
    { exception_type: 'Custom Collection', custom_collection_name: 'Женя машина 2' },
    { exception_type: 'Custom Collection', custom_collection_name: 'Женя машина 2' },
    { exception_type: 'Custom Collection', custom_collection_name: 'Женя машина' },
    { exception_type: '', custom_collection_name: '' },
  ];
  let fetches = 0;
  context.fetch = () => {
    fetches += 1;
    return Promise.resolve({ ok: true, status: 200, json: async () => ({
      custom_collections: [{ name: 'Женя машина', count: 1 }, { name: 'Женя машина 2', count: 2 }],
      loose_tracks_count: 4,
    }) });
  };

  context.syncCustomCollectionsAfterTagEdit();
  assert.equal(fetches, 0, 'the edit itself asks the server nothing');
  assert.match(artistList.innerHTML, /data-open-custom-collection="Женя машина">Женя машина:1<\/button><button data-open-custom-collection="Женя машина 2">Женя машина 2:2<\/button>$/);
  assert.equal(context.customCollectionCatalogTrackCount(), 4);

  context.syncCustomCollectionsAfterTagEdit({ fresh: true });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(fetches, 1, 'the completed save refreshes the catalog');
  assert.match(artistList.innerHTML, /Женя машина 2:2<\/button>$/);

  // With the Artists tree on screen a save adds no catalog query to the browsing that follows.
  context.state.ui.libraryNavigationMode = 'artists';
  context.syncCustomCollectionsAfterTagEdit({ fresh: true });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(fetches, 1);
});

test('reopening the collections tree draws its cached list once when the refreshed list is the same', async () => {
  // Owner 2026-11-18: "the custom collection items still blink before loading".
  const { context, artistList } = loadHelper();
  stubCollectionTree(context);
  context.URL = URL;
  context.escapeHtml = value => String(value);
  context.fetch = () => Promise.resolve({ ok: true, status: 200, json: async () => ({
    custom_collections: [{ name: 'Night', count: 2 }], loose_tracks_count: 2,
  }) });
  await context.setLibraryNavigationMode('custom-collections');
  let writes = 0;
  const html = artistList.innerHTML;
  Object.defineProperty(artistList, 'innerHTML', {
    get: () => html,
    set: () => { writes += 1; },
    configurable: true,
  });
  await context.setLibraryNavigationMode('custom-collections');
  assert.equal(writes, 1, 'the cached rows are drawn once; the identical refresh does not redraw them');
});

test('a submitted search asks for its collections catalog at once, and the redraw reuses that request', async () => {
  // Profile 2026-11-18: the catalog waited for the rendered gallery, adding a full round trip to a searched collection.
  const { context } = loadHelper();
  stubCollectionTree(context);
  context.URL = URL;
  context.escapeHtml = value => String(value);
  const requests = [];
  context.fetch = (path) => {
    requests.push(path);
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ custom_collections: [], loose_tracks_count: 0 }) });
  };
  context.state.view.query = '';
  context.prefetchCustomCollectionCatalogForSearch('fields');
  assert.deepEqual(requests, ['/library/custom-collections?q=fields'], 'requested before the gallery answers');
  context.state.view.query = 'fields';
  await context.syncCustomCollectionSearchIndicator();
  assert.equal(requests.length, 1, 'the redraw after the gallery answers reuses it');
});

test('a submitted search closing a collection page moves the tree only once its view arrives', () => {
  // Owner 2026-11-18: "when I hit search I see that side bar immediately selects artist button. That's wrong."
  const { context } = loadHelper({ isMobile: false });
  const modes = [];
  context.setLibraryNavigationMode = async (mode) => { modes.push(mode); context.state.ui.libraryNavigationMode = mode; };
  context.state.ui.libraryNavigationMode = 'custom-collections';
  context.state.view = { query: '', selected_artist: '', artists_sidebar: [] };
  context.state.ui.libraryNavigationAwaitingQuery = 'rhapsody';
  assert.equal(context.syncLibraryNavigationToMainPanel(), false, 'the page closed but the old gallery is not the answer');
  context.state.view = { query: 'rhapsody', selected_artist: 'Rhapsody', artists_sidebar: [{ artist: 'Rhapsody' }] };
  assert.equal(context.syncLibraryNavigationToMainPanel(), true);
  assert.deepEqual(modes, ['artists']);
  assert.equal(context.state.ui.libraryNavigationAwaitingQuery, null);
});

test('a late answer for an older search never replaces the current search catalog or count', async () => {
  // Audit 2026-11-18 #4/#5: the tree kept a cleared search's collections and match count.
  const { context, artistList } = loadHelper();
  const renderedOptions = stubCollectionTree(context);
  const requests = stubCatalogFetch(context);
  context.escapeHtml = value => String(value);
  context.state.view.query = 'night';
  const searched = context.setLibraryNavigationMode('custom-collections');
  context.state.view.query = '';
  const cleared = context.setLibraryNavigationMode('custom-collections');
  assert.deepEqual(requests.map(({ path }) => path), ['/library/custom-collections?q=night', '/library/custom-collections']);

  requests[1].respond([{ name: 'Night', count: 2 }, { name: 'Day', count: 9 }], 200, 120);
  await cleared;
  requests[0].respond([{ name: 'Night', count: 1 }], 200, 3);
  await searched;

  assert.match(artistList.innerHTML, /Day:9<\/button><button data-open-custom-collection="Night">Night:2<\/button>$/);
  assert.equal(renderedOptions.filter(({ key }) => key === 'all-loose-tracks').at(-1).count, 120);
  assert.equal(context.customCollectionCatalogTrackCount(), 120);
  assert.equal(context.customCollectionCatalogTrackCount('Night'), 2);
  context.syncCustomCollectionNavigationSelection();
  assert.match(artistList.innerHTML, /Day:9/);

  // A search whose catalog is not loaded yet shows no number rather than another search's count.
  context.state.view.query = 'other';
  assert.equal(context.customCollectionCatalogTrackCount(), undefined);
  context.state.view.query = 'night';
  assert.equal(context.customCollectionCatalogTrackCount(), 3, 'the searched answer is kept under its own search');
});

test('the collections tree asks the server again only when the library changed, and a failure is not retried per redraw', async () => {
  // Audit 2026-11-18 #8: every mode click, drawer toggle and status-poll redraw refetched the catalog.
  const { context, artistList } = loadHelper();
  stubCollectionTree(context);
  const requests = stubCatalogFetch(context);
  context.escapeHtml = value => String(value);
  context.renderSidebar = () => {};
  context.state.status = { inventory_mutation_revision: 5 };
  const first = context.setLibraryNavigationMode('custom-collections');
  requests[0].respond([{ name: 'Night', count: 2 }], 200, 4);
  await first;
  await context.setLibraryNavigationMode('custom-collections');
  await context.setLibraryNavigationMode('artists');
  await context.setLibraryNavigationMode('custom-collections');
  assert.equal(requests.length, 1, 'an unchanged library reuses the loaded catalog');
  context.state.status.inventory_mutation_revision = 6;
  const refreshed = context.setLibraryNavigationMode('custom-collections');
  assert.equal(requests.length, 2);
  requests[1].respond([{ name: 'Night', count: 3 }], 200, 5);
  await refreshed;
  assert.match(artistList.innerHTML, /Night:3/);

  context.state.view.query = 'gone';
  const failing = context.setLibraryNavigationMode('custom-collections');
  requests[2].respond([], 502);
  await failing;
  assert.equal(artistList.dataset.customCollectionsSearch, '?q=gone',
    'the failed tree is stamped with its search, so renderSidebar does not retry it on every redraw');
});

test('redrawing the collections tree leaves an auto-hidden view rail hidden; switching to it shows the rail', async () => {
  // Audit 2026-11-18 #9: search changes and retries brought the hidden rail back and restarted its timer.
  const { context, drawerRail } = loadHelper({ isMobile: false });
  stubCollectionTree(context);
  context.URL = URL;
  context.escapeHtml = value => String(value);
  context.renderSidebar = () => {};
  context.fetch = () => Promise.resolve({ ok: true, status: 200, json: async () => ({ custom_collections: [] }) });
  await context.setLibraryNavigationMode('custom-collections');
  drawerRail.classList.add('is-library-mode-rail-hidden');
  context.state.view.query = 'night';
  await context.setLibraryNavigationMode('custom-collections');
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), true);
  await context.setLibraryNavigationMode('artists');
  drawerRail.classList.add('is-library-mode-rail-hidden');
  await context.setLibraryNavigationMode('custom-collections');
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), false);
});


test('Interviews are listed under All Loose Tracks once they have tracks, and open as their own page (owner 2026-11-21)', async () => {
  const { context, artistList } = loadHelper();
  stubCollectionTree(context);
  const requests = stubCatalogFetch(context);
  const pending = context.setLibraryNavigationMode('custom-collections');
  assert.doesNotMatch(artistList.innerHTML, /Interviews/, 'no row while its count is unknown');
  requests[0].respond([{ name: 'Night', count: 2 }], 200, 9, 3);
  await pending;
  assert.match(artistList.innerHTML, /^<button data-open-loose-tracks="1">All Loose Tracks<\/button><button data-open-custom-collection="@interviews">Interviews:3<\/button><div class="navigation-tree-separator"/);
  assert.equal(context.customCollectionCatalogTrackCount('@interviews'), 3);

  const { context: emptyContext, artistList: emptyList } = loadHelper();
  stubCollectionTree(emptyContext);
  const emptyRequests = stubCatalogFetch(emptyContext);
  const emptyPending = emptyContext.setLibraryNavigationMode('custom-collections');
  emptyRequests[0].respond([{ name: 'Night', count: 2 }], 200, 9, 0);
  await emptyPending;
  assert.doesNotMatch(emptyList.innerHTML, /Interviews/, 'a library without interviews shows no row');
});
test('the gallery first paint loads the collections catalog once when idle, so opening the tree draws its rows at once (owner 2026-12-05)', async () => {
  // Owner 2026-12-05: "Loose tracks side panel does not load its items immediately." The catalog was asked for only
  // on the click and answered ~1.9 s later, leaving one row on screen.
  const { context, artistList } = loadHelper();
  stubCollectionTree(context);
  const requests = stubCatalogFetch(context);
  context.escapeHtml = value => String(value);
  context.renderSidebar = () => {};
  context.state.status = { inventory_mutation_revision: 3 };
  const idle = [];
  context.requestIdleCallback = (callback, options) => { idle.push({ callback, options }); return idle.length; };

  context.prefetchCustomCollectionCatalogWhenIdle();
  context.prefetchCustomCollectionCatalogWhenIdle();
  assert.equal(idle.length, 1, 'one background load per page');
  assert.ok(idle[0].options.timeout <= 1000, 'it waits for idle time, never for seconds');
  assert.equal(requests.length, 0, 'nothing is asked before the page is idle');
  idle[0].callback();
  assert.deepEqual(requests.map(({ path }) => path), ['/library/custom-collections']);
  requests[0].respond([{ name: 'Night', count: 2 }, { name: 'Day', count: 1 }], 200, 9);
  await new Promise(resolve => setImmediate(resolve));

  const opened = context.setLibraryNavigationMode('custom-collections');
  assert.match(artistList.innerHTML, /Day:1<\/button><button data-open-custom-collection="Night">Night:2<\/button>$/,
    'the rows are drawn in the click itself');
  await opened;
  assert.equal(requests.length, 1, 'an unchanged library is not asked again');

  // A save outdates the catalog; the hidden tree waits for its next open, and the page never loads it again.
  await context.setLibraryNavigationMode('artists');
  context.syncCustomCollectionsAfterTagEdit({ fresh: true });
  context.prefetchCustomCollectionCatalogWhenIdle();
  assert.equal(idle.length, 1);
  assert.equal(requests.length, 1);
});

test('a catalog load asks for no artwork; the shown tree draws its rows first, then fills in their artwork', async () => {
  const { context, artistList } = loadHelper();
  stubCollectionTree(context);
  const requests = stubCatalogFetch(context);
  context.renderSidebar = () => {};
  const artwork = [];
  let finishArtwork = () => {};
  context.prefetchCustomCollectionArtwork = (names) => {
    artwork.push(names);
    return new Promise((resolve) => { finishArtwork = resolve; });
  };
  const loading = context.loadCustomCollectionCatalog();
  requests[0].respond([{ name: 'Night', count: 2 }]);
  await loading;
  assert.deepEqual(artwork, [], 'the background load is the catalog request alone');

  const opened = context.setLibraryNavigationMode('custom-collections');
  assert.match(artistList.innerHTML, /Night:2/, 'rows never wait for artwork');
  await opened;
  assert.deepEqual(artwork, [['Night']]);
  await context.setLibraryNavigationMode('custom-collections');
  assert.equal(artwork.length, 1, 'a redraw while artwork is loading starts no second pass');
  finishArtwork();
  await new Promise(resolve => setImmediate(resolve));
  await context.setLibraryNavigationMode('custom-collections');
  assert.equal(artwork.length, 2, 'a later open looks again; the loader skips artwork it already has');
});

// REC-007 / MOBILE-EMPTY-SEARCH: the band an empty phone search kept is revealed when the drawer opens.
{
  const { context } = loadHelper({ isMobile: true });
  let renders = 0;
  context.renderSidebar = () => { renders += 1; };
  context.state.ui.pendingSidebarRevealArtist = 'Neal Morse';
  assert.equal(context.openArtistsDrawer(), true);
  assert.equal(renders, 1);
  context.closeArtistsDrawer({ restoreFocus: false });
  context.state.ui.pendingSidebarRevealArtist = '';
  context.openArtistsDrawer();
  assert.equal(renders, 1);
}

// An app-bar control (the logo's Home) closes the open phone drawer and still runs its own action.
{
  const { context, drawerRail } = loadHelper({ isMobile: true });
  drawerRail.contains = () => false;
  let prevented = false;
  let stopped = false;
  context.openArtistsDrawer();
  const handled = context.handleArtistsDrawerClick({
    target: { closest: selector => (selector === '.app-bar a, .app-bar button' ? {} : null) },
    preventDefault() { prevented = true; },
    stopImmediatePropagation() { stopped = true; },
  });
  assert.equal(handled, false);
  assert.equal(prevented, false);
  assert.equal(stopped, false);
  assert.equal(context.state.ui.artistsDrawerOpen, false);
}

// Series is the third library navigation mode, run as the artist and loose-track trees are: one mode value drives both rails, the heading, the fold label and the tree.
function modeButton(mode, { id = '', fold = false } = {}) {
  const button = createElement();
  button.id = id;
  button.setAttribute('data-library-navigation-mode', mode);
  if (fold) button.setAttribute('data-toggle-artist-tree-fold', '1');
  button.closest = (selector) => (selector === '[data-library-navigation-mode]'
    || (fold && selector === '[data-toggle-artist-tree-fold="1"]') ? button : null);
  return button;
}

function loadSeriesMode({ isMobile = false, artistTreeFolded = false, view = { selected_artist: 'Mavra', selected_series: '' } } = {}) {
  const helper = loadHelper({ isMobile, artistTreeFolded });
  const { context } = helper;
  const expanded = ['artists', 'series', 'custom-collections'].map((mode) => modeButton(mode));
  const compact = [modeButton('artists', { id: 'artist-tree-navigation-button', fold: true }),
    modeButton('series', { fold: true }), modeButton('custom-collections', { fold: true })];
  context.document.querySelectorAll = (selector) => (selector === '[data-library-navigation-mode]' ? [...expanded, ...compact] : []);
  const calls = { fetchAndRender: [], renderSidebar: 0, fetch: [], pushState: 0 };
  context.state.ui.libraryNavigationMode = 'artists';
  context.state.view = { ...view, visible_library_categories: ['main_library', 'hoard'] };
  context.state.status = { inventory_mutation_revision: 7 };
  context.fetchAndRender = (...args) => calls.fetchAndRender.push(args);
  context.renderSidebar = () => { calls.renderSidebar += 1; };
  context.history = { pushState: () => { calls.pushState += 1; }, replaceState: () => { calls.pushState += 1; } };
  context.URLSearchParams = URLSearchParams;
  context.fetch = async (url) => {
    calls.fetch.push(url);
    return { ok: true, json: async () => ({ series_sidebar: [{ mbid: 's1', name: 'Cendrel Projects', kind: 'series' }] }) };
  };
  const pressed = (buttons) => buttons.map((button) => [button.getAttribute('aria-pressed'), button.classList.contains('is-active')]);
  return { ...helper, calls, expanded, compact, pressed };
}

const ONLY_SERIES = [['false', false], ['true', true], ['false', false]];
const ONLY_ARTISTS = [['true', true], ['false', false], ['false', false]];

test('Series is a mode of both rails: its buttons alone are pressed, and the heading and fold label say Series', () => {
  const { context, expanded, compact, pressed, navigationHeading, foldButton } = loadSeriesMode();
  context.syncLibraryNavigationModePresentation('series');
  assert.deepEqual(pressed(expanded), ONLY_SERIES);
  assert.deepEqual(pressed(compact), ONLY_SERIES, 'the folded Artist Tree button is not selected while Series shows');
  assert.equal(navigationHeading.textContent, 'Series');
  assert.equal(foldButton.getAttribute('aria-label'), 'Collapse Series Tree');
  context.syncLibraryNavigationModePresentation('artists');
  assert.deepEqual(pressed(expanded), ONLY_ARTISTS);
  assert.deepEqual(pressed(compact), ONLY_ARTISTS);
  assert.equal(navigationHeading.textContent, 'Artists');
  assert.equal(foldButton.getAttribute('aria-label'), 'Collapse Artist Tree');
});

test('the expanded rail\'s Series button switches only the tree, and reads it once per library revision', async () => {
  const { context, calls, expanded, pressed, artistList } = loadSeriesMode();
  const click = (button) => context.handleLibraryNavigationClick({ target: button, detail: 1, preventDefault() {} });
  assert.equal(click(expanded[1]), true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.state.ui.libraryNavigationMode, 'series');
  assert.equal(artistList.dataset.navigationTree, 'series');
  assert.deepEqual(pressed(expanded), ONLY_SERIES);
  assert.deepEqual(calls.fetch, ['/series-tree?category=main_library&category=hoard']);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.ui.seriesTree)),
    [{ mbid: 's1', name: 'Cendrel Projects', kind: 'series' }]);
  // The gallery stays: no navigation, no history entry, the view untouched.
  assert.deepEqual(calls.fetchAndRender, []);
  assert.equal(calls.pushState, 0);
  assert.equal(context.state.view.selected_artist, 'Mavra');
  assert.ok(calls.renderSidebar >= 2, 'drawn at once, then with the loaded tree');

  click(expanded[0]);
  assert.equal(context.state.ui.libraryNavigationMode, 'artists');
  assert.equal(artistList.dataset.navigationTree, 'artists');
  click(expanded[1]);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.fetch.length, 1, 'the same library shows the tree it already read');
  context.state.status.inventory_mutation_revision = 8;
  click(expanded[0]);
  click(expanded[1]);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.fetch.length, 2, 'a changed library reads the tree again');
  assert.deepEqual(calls.fetchAndRender, []);
});

test('the folded rail\'s Series button opens the Series tree in place and unfolds it, as Custom Collections does', async () => {
  const { context, calls, compact, pressed } = loadSeriesMode({ artistTreeFolded: true });
  assert.equal(context.handleArtistsDrawerClick({ target: compact[1], preventDefault() {} }), true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.state.ui.libraryNavigationMode, 'series');
  assert.equal(context.state.ui.artistTreeFolded, false);
  assert.deepEqual(pressed(compact), ONLY_SERIES);
  assert.deepEqual(calls.fetchAndRender, []);
});

test('the tree follows a Series gallery like a collection page: a reload or link to a series opens the Series mode', () => {
  const { context } = loadSeriesMode({ view: { selected_series: 's1', series_sidebar: [] } });
  const modes = [];
  context.setLibraryNavigationMode = async (mode) => { modes.push(mode); context.state.ui.libraryNavigationMode = mode; };
  assert.equal(context.libraryNavigationModeForMainPanel(), 'series');
  assert.equal(context.syncLibraryNavigationToMainPanel(), true);
  assert.deepEqual(modes, ['series']);
  // The rail may show another tree while the series stays on screen.
  context.state.ui.libraryNavigationMode = 'artists';
  assert.equal(context.syncLibraryNavigationToMainPanel(), false);
  // An artist in the gallery brings the Artists tree back; the Series view itself is left alone.
  context.state.ui.libraryNavigationMode = 'series';
  context.state.view = { selected_artist: 'Mavra', selected_series: '' };
  assert.equal(context.syncLibraryNavigationToMainPanel(), true);
  assert.deepEqual(modes, ['series', 'artists']);
});

test('while the Series projection first fills, the tree shows its progress and asks again once, until it is ready', async () => {
  const { context, calls, expanded, pendingTimers } = loadSeriesMode();
  const answers = [{ series_sidebar: null, indexing: { done: 500, total: 2000 } },
    { series_sidebar: [{ mbid: 's1', name: 'Cendrel Projects', kind: 'series' }] }];
  context.fetch = async (url) => { calls.fetch.push(url); const body = answers.shift(); return { ok: true, json: async () => body }; };
  context.handleLibraryNavigationClick({ target: expanded[1], detail: 1, preventDefault() {} });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.state.ui.seriesTree, undefined, 'no tree yet');
  assert.deepEqual({ ...context.state.ui.seriesTreeIndexing }, { done: 500, total: 2000 });
  const retries = [...pendingTimers].filter(([, callback]) => callback.delay === 3000);
  assert.equal(retries.length, 1, 'one pending re-ask');
  // Redraws while it waits ask nothing more.
  await context.setLibraryNavigationMode('series');
  assert.equal(calls.fetch.length, 1);
  const [[retryId, retry]] = retries;
  pendingTimers.delete(retryId);
  retry();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.fetch.length, 2);
  assert.equal(context.state.ui.seriesTreeIndexing, null);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.ui.seriesTree)), [{ mbid: 's1', name: 'Cendrel Projects', kind: 'series' }]);
  assert.equal([...pendingTimers.values()].filter((callback) => callback.delay === 3000).length, 0);
});

test('a re-ask that comes after the Series mode closed asks nothing', async () => {
  const { context, calls, expanded, pendingTimers } = loadSeriesMode();
  context.fetch = async (url) => { calls.fetch.push(url); return { ok: true, json: async () => ({ series_sidebar: null, indexing: { done: 0, total: 0 } }) }; };
  context.handleLibraryNavigationClick({ target: expanded[1], detail: 1, preventDefault() {} });
  await new Promise((resolve) => setImmediate(resolve));
  context.handleLibraryNavigationClick({ target: expanded[0], detail: 1, preventDefault() {} });
  [...pendingTimers.values()].filter((callback) => callback.delay === 3000).forEach((callback) => callback());
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.fetch.length, 1);
});

test('a phone\'s drawer shows the Series mode like the other two', async () => {
  const { context, calls, expanded, pressed, navigationHeading } = loadSeriesMode({ isMobile: true });
  context.handleLibraryNavigationClick({ target: expanded[1], detail: 0, preventDefault() {} });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.state.ui.libraryNavigationMode, 'series');
  assert.equal(navigationHeading.textContent, 'Series');
  assert.deepEqual(pressed(expanded), ONLY_SERIES);
  assert.equal(calls.fetch.length, 1);
});

// Request-capture contract (tests/ci/bounded-interactions.json): the catalog URL is built from the view, so the
// guard cannot read it statically. Any number of concurrent redraws asking for one view share a single request to
// the dedicated catalog endpoint, and asking again once it is loaded sends nothing.
const { measureInteractionContract } = require('../helpers/request-capture');

test('request capture: concurrent collections-tree redraws share one catalog request per view', async () => {
  await measureInteractionContract('js:runtime/shell-navigation-drawer.js#loadCustomCollectionCatalog', {
    setup(redraws) {
      const { context } = loadHelper();
      const requests = [];
      context.URL = URL;
      context.fetch = (url, options = {}) => {
        requests.push({ url, method: options.method });
        return Promise.resolve({ ok: true, status: 200, json: async () => ({
          custom_collections: [{ name: 'Night', count: 2 }], loose_tracks_count: 2,
        }) });
      };
      return { context, requests, redraws };
    },
    async act({ context, requests, redraws }, pass) {
      const before = requests.length;
      const views = [{ query: '' }, { query: 'night', visible_library_categories: ['main_library', 'hoard'] }];
      const loads = views.flatMap(view => Array.from({ length: redraws }, () => context.loadCustomCollectionCatalog({ view })));
      const catalogs = await Promise.all(loads);
      assert.ok(catalogs.every(collections => collections.length === 1 && collections[0].name === 'Night'));
      const sent = requests.slice(before);
      if (pass === 1) {
        assert.deepEqual(sent.map(({ url }) => url), [
          '/library/custom-collections', '/library/custom-collections?q=night&category=hoard&category=main_library',
        ]);
      } else {
        assert.deepEqual(sent, [], 'a loaded catalog answers again without a request');
      }
      return { requests: sent };
    },
  });
});

// Request-capture contract for the background load after the gallery's first paint: any number of first-paint and
// redraw calls send one catalog request, opening the tree then draws from it without asking again, and each library
// revision costs at most one request (the open after a change refreshes in place).
test('request capture: the first-paint collections catalog load sends one request per library revision', async () => {
  await measureInteractionContract('js:runtime/shell-navigation-drawer.js#prefetchCustomCollectionCatalogWhenIdle', {
    setup(calls) {
      const { context, artistList } = loadHelper();
      stubCollectionTree(context);
      const requests = [];
      const idle = [];
      context.URL = URL;
      context.escapeHtml = value => String(value);
      context.renderSidebar = () => {};
      context.state.status = { inventory_mutation_revision: 0 };
      context.requestIdleCallback = (callback) => { idle.push(callback); return idle.length; };
      context.fetch = (url, options = {}) => {
        requests.push({ url, method: options.method });
        return Promise.resolve({ ok: true, status: 200, json: async () => ({
          custom_collections: [{ name: 'Night', count: 2 }], loose_tracks_count: 2,
        }) });
      };
      return { context, artistList, requests, idle, calls };
    },
    async act({ context, artistList, requests, idle, calls }, pass) {
      const before = requests.length;
      context.state.status.inventory_mutation_revision = pass;
      for (let call = 0; call < calls; call += 1) context.prefetchCustomCollectionCatalogWhenIdle();
      idle.splice(0).forEach(callback => callback());
      await new Promise(resolve => setImmediate(resolve));
      const opened = context.setLibraryNavigationMode('custom-collections');
      assert.match(artistList.innerHTML, /Night:2/, 'the tree is drawn from the loaded catalog in the click');
      await opened;
      await context.setLibraryNavigationMode('artists');
      const sent = requests.slice(before);
      assert.deepEqual(sent.map(({ url }) => url), ['/library/custom-collections'],
        pass === 1 ? 'the background load, and no second request on open' : 'only the open after the library changed');
      return { requests: sent };
    },
  });
});

// Request-capture contract for the Series tree's re-ask while its projection first fills: any number of redraws
// while it waits send nothing, and the one pending re-ask reads the finished tree.
test('request capture: the Series tree asks once and re-asks once while its projection fills', async () => {
  await measureInteractionContract('js:runtime/shell-navigation-drawer.js#retrySeriesTree', {
    setup(calls) {
      const mode = loadSeriesMode();
      const requests = [];
      mode.context.fetch = (url, options = {}) => {
        requests.push({ url, method: options.method });
        const ready = requests.length % 2 === 0;
        return Promise.resolve({ ok: true, status: 200, json: async () => (ready
          ? { series_sidebar: [{ mbid: 's1', name: 'Cendrel Projects', kind: 'series' }] }
          : { series_sidebar: null, indexing: { done: 1, total: 2 } }) });
      };
      return { ...mode, requests, calls };
    },
    async act({ context, expanded, pendingTimers, requests, calls }, pass) {
      const before = requests.length;
      context.state.status.inventory_mutation_revision = pass;
      context.handleLibraryNavigationClick({ target: expanded[1], detail: 1, preventDefault() {} });
      await new Promise((resolve) => setImmediate(resolve));
      for (let call = 0; call < calls; call += 1) await context.setLibraryNavigationMode('series');
      const retries = [...pendingTimers].filter(([, callback]) => callback.delay === 3000);
      assert.equal(retries.length, 1);
      retries.forEach(([id, callback]) => { pendingTimers.delete(id); callback(); });
      await new Promise((resolve) => setImmediate(resolve));
      assert.equal(context.state.ui.seriesTree.length, 1, 'the re-ask reads the finished tree');
      context.handleLibraryNavigationClick({ target: expanded[0], detail: 1, preventDefault() {} });
      return { requests: requests.slice(before) };
    },
  });
});

test('a gallery redraw never brings the auto-hidden desktop view rail back (owner 2026-12-05)', () => {
  const { context, drawerRail, pendingTimers } = loadHelper({ isMobile: false });
  context.syncArtistsDrawerVisibility();
  drawerRail.dispatchEvent({ type: 'pointerenter', target: drawerRail });
  const idleTimer = [...pendingTimers.values()].find(callback => callback.delay === 30000);
  idleTimer();
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), true);
  // Every view response re-syncs the drawer and the fold state: neither may reveal the rail again.
  context.syncArtistsDrawerVisibility();
  context.syncArtistsDrawerVisibility();
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), true,
    'only the left edge reveals the hidden rail');
  context.document.dispatchEvent({ type: 'pointermove', clientX: 1, clientY: 700 });
  assert.equal(drawerRail.classList.contains('is-library-mode-rail-hidden'), false);
});

test('clearing a search that keeps the gallery artist leaves the tree the user is on (owner 2026-12-05)', () => {
  const { context } = loadHelper({ isMobile: false });
  const modes = [];
  context.setLibraryNavigationMode = async (mode) => { modes.push(mode); context.state.ui.libraryNavigationMode = mode; };
  context.state.ui.libraryNavigationMode = 'artists';
  context.state.view = { query: 'band', selected_artist: 'Band', artists_sidebar: [{ artist: 'Band' }] };
  context.syncLibraryNavigationToMainPanel();
  // The user looks at Custom Collections without opening anything there, then clears the search.
  context.state.ui.libraryNavigationMode = 'custom-collections';
  context.state.view = { query: '', selected_artist: 'Band', artists_sidebar: [{ artist: 'Band' }] };
  assert.equal(context.syncLibraryNavigationToMainPanel(), false, 'the tree stays on Custom Collections');
  assert.deepEqual(modes, []);
  // A different artist in the gallery still brings the Artists tree.
  context.state.view = { query: '', selected_artist: 'Other', artists_sidebar: [{ artist: 'Other' }] };
  assert.equal(context.syncLibraryNavigationToMainPanel(), true);
  assert.deepEqual(modes, ['artists']);
});

// Owner 2026-12-28: a section looked through without opening anything in it stayed selected once the panel folded.
test('a folded panel selects the section the main panel shows, whichever section was being looked through', () => {
  const sections = ['artists', 'custom-collections', 'playlists', 'album-tops'];
  const screens = {
    artists: () => {},
    'custom-collections': context => { context.libraryLooseTracksPageOpen = () => true; },
    playlists: context => { context.libraryLooseTracksPageOpen = () => true; context.playlistPageRef = () => 'list-1';
      context.noSavedListRef = mode => `none-${mode}`; },
    'album-tops': context => { context.resolveViewAlbumTop = () => 'top-1'; },
  };
  for (const [shown, open] of Object.entries(screens)) {
    for (const browsed of sections) {
      const { context, pendingTimers } = loadHelper();
      const buttons = sections.map((mode) => {
        const button = createElement();
        button.setAttribute('data-library-navigation-mode', mode);
        return button;
      });
      const selected = () => buttons.filter(button => button.getAttribute('aria-pressed') === 'true')
        .map(button => button.getAttribute('data-library-navigation-mode'));
      context.document.querySelectorAll = selector => (selector === '[data-library-navigation-mode]' ? buttons : []);
      context.setLibraryNavigationMode = (mode) => {
        context.state.ui.libraryNavigationMode = mode;
        context.syncLibraryNavigationModePresentation(mode);
      };
      open(context);
      context.setLibraryNavigationMode(browsed);
      assert.deepEqual(selected(), [browsed], 'an open panel selects the section looked through');

      context.toggleArtistTreeFold();
      assert.deepEqual(selected(), [shown], `${browsed} looked through, ${shown} on screen: at once`);
      [...pendingTimers.values()].forEach(run => run());
      assert.deepEqual(selected(), [shown], `${browsed} looked through, ${shown} on screen: settled`);
      assert.equal(context.state.ui.libraryNavigationMode, shown);
    }
  }
});
