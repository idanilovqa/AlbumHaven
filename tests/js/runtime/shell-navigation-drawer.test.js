const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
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
  const drawerBackdrop = createElement();
  const foldButton = createElement();
  const navigationButton = createElement();
  const expandedTree = createElement();
  const compactNavigation = createElement();
  const artistList = createElement();
  const appShell = createElement();
  const documentElement = createElement();
  documentElement.style = { setProperty() {} };
  const body = createElement();
  const document = {
    body,
    documentElement,
    activeElement: null,
    getElementById(id) {
      return {
        'app-shell': appShell,
        'shell-navigation-rail': drawerRail,
        'shell-navigation-rail-backdrop': drawerBackdrop,
        'artist-tree-fold-button': foldButton,
        'artist-tree-navigation-button': navigationButton,
        'artist-tree-expanded': expandedTree,
        'shell-navigation-compact': compactNavigation,
        'sidebar-list': artistList,
      }[id] || null;
    },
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
    setTimeout(callback) {
      const id = ++nextTimerId;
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
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return {
    context,
    drawerRail,
    drawerBackdrop,
    foldButton,
    navigationButton,
    expandedTree,
    compactNavigation,
    artistList,
    appShell,
    body,
    documentElement,
    pendingTimers,
    resizeEvents,
    startingEvents,
    settledEvents,
  };
}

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
  assert.equal(folded, true);
  assert.equal(context.state.ui.artistTreeFolded, true);
  assert.equal(context.state.ui.shellLayoutPreferences.artistTreeFolded, true);
  assert.equal(context.persistShellLayoutPreferencesCallCount, 1);
  assert.equal(appShell.classList.contains('is-artist-tree-folded'), true);
  assert.equal(drawerRail.classList.contains('is-folded'), true);
  assert.equal(expandedTree.hidden, true);
  assert.equal(compactNavigation.hidden, false);
  assert.equal(artistList.hidden, true);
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
  documentElement.dispatchEvent({
    type: 'transitionend',
    target: documentElement,
    propertyName: '--compact-rail-width',
  });
  assert.equal(resizeEvents.length, 0);
  assert.equal(settledEvents.length, 1);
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

  assert.equal(pendingTimers.size, 1);
  documentElement.dispatchEvent({
    type: 'transitionend',
    target: documentElement,
    propertyName: '--compact-rail-width',
  });
  assert.equal(resizeEvents.length, 0);
  assert.equal(settledEvents.length, 1);
  assert.equal(pendingTimers.size, 0);
}

{
  const { context, documentElement, pendingTimers, resizeEvents, settledEvents } = loadHelper({ isMobile: false });

  context.toggleArtistTreeFold();
  const [finishAfterMissingTransition] = pendingTimers.values();
  finishAfterMissingTransition();

  assert.equal(resizeEvents.length, 0);
  assert.equal(settledEvents.length, 1);
  assert.equal(pendingTimers.size, 0);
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
  context.syncLibraryNavigationMode = mode => {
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
  context.syncLibraryNavigationMode = () => {};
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

// The rail's Series and Artist Tree buttons switch the tree only; the gallery,
// the URL and history stay, and no tree row is newly selected.
function loadTreeSwitch({ view = { selected_artist: 'Mavra', selected_series: '' } } = {}) {
  const helper = loadHelper({ artistTreeFolded: true });
  const { context } = helper;
  const calls = { fetchAndRender: [], renderSidebar: 0, fetch: [], pushState: 0 };
  context.state.view = { ...view, visible_library_categories: ['main_library', 'hoard'] };
  context.fetchAndRender = (...args) => calls.fetchAndRender.push(args);
  context.renderSidebar = () => { calls.renderSidebar += 1; };
  context.history = { pushState: () => { calls.pushState += 1; }, replaceState: () => { calls.pushState += 1; } };
  context.URLSearchParams = URLSearchParams;
  context.fetch = async (url) => {
    calls.fetch.push(url);
    return { ok: true, json: async () => ({ series_sidebar: [{ mbid: 's1', name: 'Cendrel Projects', kind: 'series' }] }) };
  };
  return { ...helper, calls };
}

(async () => {
  const { context, calls, foldButton } = loadTreeSwitch();
  context.openNavigationTree('series');
  assert.equal(context.state.ui.navigationTree, 'series');
  assert.equal(context.showsSeriesTree(), true);
  assert.equal(foldButton.getAttribute('aria-label'), 'Collapse Series Tree');
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls.fetch, ['/series-tree?category=main_library&category=hoard']);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.ui.seriesTree)),
    [{ mbid: 's1', name: 'Cendrel Projects', kind: 'series' }]);
  // The gallery stays: no navigation, no history entry, the view untouched.
  assert.deepEqual(calls.fetchAndRender, []);
  assert.equal(calls.pushState, 0);
  assert.equal(context.state.view.selected_artist, 'Mavra');
  assert.equal(context.state.view.selected_series, '');
  assert.ok(calls.renderSidebar >= 2);

  context.openNavigationTree('artists');
  assert.equal(context.showsSeriesTree(), false);
  assert.equal(foldButton.getAttribute('aria-label'), 'Collapse Artist Tree');
  assert.deepEqual(calls.fetchAndRender, []);
  assert.equal(calls.fetch.length, 1);
  assert.equal(context.state.view.selected_artist, 'Mavra');
})();

{
  // A Series view open in the gallery stays open when the artists come back.
  const { context, calls } = loadTreeSwitch({ view: { selected_series: 's1', series_sidebar: [] } });
  context.state.ui.navigationTree = 'series';
  context.openNavigationTree('artists');
  assert.equal(context.state.view.selected_series, 's1');
  assert.deepEqual(calls.fetchAndRender, []);
}

{
  // A phone keeps its artists drawer whatever was chosen on a desktop.
  const { context } = loadHelper({ isMobile: true });
  context.state.ui.navigationTree = 'series';
  assert.equal(context.showsSeriesTree(), false);
}
