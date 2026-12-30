const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const runtimeRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
const proposedRuntimeFiles = [
  'album-artbox.js',
  'gallery-main-components.js',
  'gallery-album-types.js',
  'gallery-main-state.js',
  'artist-family-cards.js',
  'artist-biography.js',
  'gallery-main-interactions.js',
];
const bootstrapGalleryEventHandlersSource = fs.readFileSync(
  path.join(runtimeRoot, 'bootstrap-gallery-event-handlers.js'),
  'utf8',
);
const coreStateAndHelpersSource = fs.readFileSync(
  path.join(runtimeRoot, 'core-state-and-helpers.js'),
  'utf8',
);
const galleryMainInteractionsSource = fs.readFileSync(
  path.join(runtimeRoot, 'gallery-main-interactions.js'),
  'utf8',
);
const galleryMainCssSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'gallery-main.css'),
  'utf8',
);
const galleryMainComponentsSource = fs.readFileSync(path.join(runtimeRoot, 'gallery-main-components.js'), 'utf8');
const galleryMainStateSource = fs.readFileSync(path.join(runtimeRoot, 'gallery-main-state.js'), 'utf8');
const mobileLayoutCssSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'mobile-layout.css'),
  'utf8',
);
const buttonComponentCssSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'button-component.css'),
  'utf8',
);
const triggerAnchorCssSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'trigger-anchor.css'),
  'utf8',
);
const searchInputCssSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'search-input.css'),
  'utf8',
);
const utilitiesCssSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'utilities.css'),
  'utf8',
);
const galleryBarTemplateSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'templates', 'partials', 'gallery-bar.html'),
  'utf8',
);
const indexTemplateSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'templates', 'index.html'),
  'utf8',
);

test('connected trigger accents follow light palette colors', () => {
  assert.match(
    triggerAnchorCssSource,
    /:root\[data-appearance-mode='light'\]\s*\{[^}]*--appearance-selected-accent:\s*var\(--appearance-accent,\s*#596775\);/,
  );
  assert.match(
    triggerAnchorCssSource,
    /--trigger-anchor-accent:\s*var\(--appearance-selected-accent\);/,
  );
});

test('connected triggers paint a continuous outline without changing their box geometry', () => {
  // The continuous outline and opaque inner mask own paint; native border
  // widths remain untouched so trigger contents never move when a menu opens.
  assert.match(
    triggerAnchorCssSource,
    /\.trigger-anchor-open\s*\{[^}]*border-color:\s*transparent !important;[^}]*linear-gradient\(var\(--trigger-anchor-background\), var\(--trigger-anchor-background\)\) padding-box !important;/s,
  );
  assert.match(
    triggerAnchorCssSource,
    /\.trigger-anchor-open::after\s*\{[^}]*background:\s*var\(--trigger-anchor-border-fill\);/s,
  );
  assert.match(
    triggerAnchorCssSource,
    /\.trigger-anchor-open\[data-trigger-anchor-edge="bottom"\]\s*\{[^}]*--trigger-anchor-direction:\s*to top;/s,
  );
  assert.match(
    triggerAnchorCssSource,
    /\.trigger-anchor-open\[data-trigger-anchor-edge="bottom"\]::before\s*\{[^}]*top:\s*calc\(-1 \* var\(--trigger-anchor-gap, 0px\) - 2 \* var\(--trigger-anchor-line, 2px\)\); bottom:\s*calc\(var\(--trigger-anchor-inset-bottom, 0px\) \+ var\(--trigger-anchor-line, 2px\)\);/s,
  );
});

test('anchored search actions keep identical closed and open border geometry', () => {
  assert.match(
    searchInputCssSource,
    /\.search-field-action > \.search-field-button\s*\{[^}]*border:\s*0;/s,
  );
  const openRule = triggerAnchorCssSource.match(/:root \.trigger-anchor-open\s*\{[^}]*\}/s)?.[0] || '';
  assert.match(openRule, /border-color:\s*transparent !important;/);
  assert.doesNotMatch(
    openRule,
    /\bborder(?:-top|-bottom)?\s*:/,
    'open state must not change border widths',
  );
  assert.doesNotMatch(openRule, /\bpadding(?:-top|-bottom)?\s*:/);
  const flippedRule = triggerAnchorCssSource.match(
    /:root \.trigger-anchor-open\[data-trigger-anchor-edge="bottom"\]\s*\{[^}]*\}/s,
  )?.[0] || '';
  assert.doesNotMatch(flippedRule, /\b(?:border|padding)(?:-top|-bottom)?\s*:/);
  assert.doesNotMatch(
    utilitiesCssSource,
    /--problem-filter-connected-edge|\.utility-problem-filter-menu\.trigger-anchor-surface/,
    'Problematic Files uses the shared continuous trigger-anchor outline',
  );
});

test('Gallery toolbar buttons keep the main surface on mobile and use the control surface on desktop', () => {
  assert.match(
    galleryMainCssSource,
    /\.gallery-bar__actions\s*\{[^}]*--gallery-toolbar-button-background:\s*var\(--appearance-main-surface,\s*var\(--panel\)\)/,
  );
  assert.match(
    galleryMainCssSource,
    /\.gallery-action-button\s*\{[^}]*background:\s*var\(--gallery-toolbar-button-background,\s*var\(--appearance-main-surface,\s*var\(--panel\)\)\)/,
  );
  assert.match(
    galleryMainCssSource,
    /@media \(min-width: 901px\)\s*\{[\s\S]*?\.gallery-bar__actions\s*\{[^}]*--gallery-toolbar-button-background:\s*var\(--appearance-control,\s*var\(--panel\)\)[^}]*\}[\s\S]*?\.gallery-action-button\s*\{[^}]*background:\s*var\(--gallery-toolbar-button-background,\s*var\(--appearance-control,\s*var\(--panel\)\)\)[^}]*\}/,
  );
  assert.match(
    galleryMainCssSource,
    /\.gallery-bar__actions :is\(\.gallery-view-cluster, \.gallery-view-choice\)\s*\{[^}]*background:\s*var\(--gallery-toolbar-button-background\)/,
  );
});

test('connected dropdown surfaces follow their light content context', () => {
  assert.match(
    indexTemplateSource,
    /data-anchored-surface="album-types" data-trigger-anchor-context="content"/,
  );
  assert.match(
    triggerAnchorCssSource,
    /:root\[data-appearance-mode='light'\] :is\(\.shell-main-surface, \.settings-outlet\)\s*\{[^}]*--trigger-anchor-background:\s*var\(--appearance-card\);/,
  );
  assert.match(
    triggerAnchorCssSource,
    /:root\s*\{[^}]*--trigger-anchor-background:\s*var\(--appearance-panel-background, var\(--panel\)\);/,
  );
  assert.match(
    triggerAnchorCssSource,
    /:root \[data-trigger-anchor-context='content'\],\s*:root\[data-appearance-palette\] \[data-trigger-anchor-context='content'\]\s*\{[^}]*--trigger-anchor-background:\s*var\(--appearance-card\);[^}]*--text:\s*var\(--appearance-ink\);[^}]*--muted:\s*var\(--appearance-muted\);/,
  );
  assert.match(
    triggerAnchorCssSource,
    /\.trigger-anchor-open\[data-trigger-anchor-context='content'\]\s*\{[^}]*--trigger-anchor-background:\s*var\(--appearance-card, var\(--panel\)\);/,
  );
});

test('app-bar dropdown surfaces use Settings panel text and hover tokens after portaling', () => {
  assert.match(
    indexTemplateSource,
    /data-anchored-surface="sources" data-trigger-anchor-context="chrome"/,
  );
  assert.match(
    triggerAnchorCssSource,
    /data-trigger-anchor-context='chrome'[^}]*\{[^}]*--text:\s*var\(--appearance-panel-ink,[^}]*--muted:\s*var\(--appearance-panel-muted,[^}]*--panel:\s*var\(--appearance-panel-background,[^}]*--dropdown-item-hover-background:\s*var\(--appearance-panel-action-hover-background,[^}]*color:\s*var\(--text\);/,
  );
  assert.match(
    triggerAnchorCssSource,
    /\.trigger-anchor-open\[data-trigger-anchor-context='chrome'\]\s*\{[^}]*--trigger-anchor-background:\s*var\(--appearance-panel-background, var\(--panel\)\);/,
  );
});

function loadRuntime(overrides = {}) {
  const context = {
    escapeHtml: (value) => String(value ?? '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;'),
    console,
    hasHydratedLibraryNonAlbumTracks: () => false,
    albumHasDisplayCover: album => Boolean(album?.cover_url),
    buildAlbumDisplayCoverUrl: album => album?.cover_url || '',
    buildAlbumLightboxCoverUrl: album => album?.cover_url || '',
    // The page loads the shared Button component before the runtime bundle.
    ButtonComponent: require('../../../music_app/static/js/button-component.js'),
    ...overrides,
  };
  vm.createContext(context);
  proposedRuntimeFiles.forEach((filename) => {
    const sourcePath = path.join(runtimeRoot, filename);
    if (fs.existsSync(sourcePath)) vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  });
  return context;
}

function requireContract(context, name) {
  assert.equal(typeof context[name], 'function', `${name} must be provided by the Gallery refactor runtime`);
  return context[name];
}

test('refreshing an open artist panel rebuilds it without toggling or refocusing the anchored surface', () => {
  let renders = 0;
  const previousControl = {};
  const refreshedControl = { focusCalls: 0, focus() { this.focusCalls += 1; } };
  let focusableControls = [previousControl];
  const anchor = { dataset: { artist: 'Aina' }, focusCalls: 0, focus() { this.focusCalls += 1; } };
  const surface = {
    contains: target => focusableControls.includes(target),
    querySelectorAll: () => focusableControls,
  };
  const context = loadRuntime({
    document: { activeElement: previousControl },
    testAnchor: anchor,
    testSurface: surface,
  });
  const refreshOpenGalleryArtistInfo = requireContract(context, 'refreshOpenGalleryArtistInfo');
  context.renderGalleryArtistInfo = currentAnchor => {
    assert.equal(currentAnchor, anchor);
    renders += 1;
    focusableControls = [refreshedControl];
    return surface;
  };
  vm.runInContext(
    "galleryMainSurfaceController = createAnchoredSurfaceController(); galleryMainSurfaceController.activate({ key: 'artist:Aina', anchor: testAnchor, surface: testSurface });",
    context,
  );

  assert.equal(refreshOpenGalleryArtistInfo(), true);
  assert.equal(renders, 1);
  assert.equal(anchor.focusCalls, 0);
  assert.equal(refreshedControl.focusCalls, 1);
  assert.equal(vm.runInContext("galleryMainSurfaceController.current().key", context), 'artist:Aina');
});

test('an explicitly closed artist panel stays closed after its Gallery anchor is replaced', () => {
  const previousControl = {};
  const restoredControl = { focusCalls: 0, focus() { this.focusCalls += 1; } };
  const oldAnchor = { dataset: { artist: 'Aina' }, isConnected: true };
  const newAnchor = { dataset: { artist: 'Aina' }, isConnected: true };
  const oldSurface = {
    contains: target => target === previousControl,
    querySelectorAll: () => [previousControl],
  };
  const newSurface = { querySelectorAll: () => [restoredControl] };
  const context = loadRuntime({
    document: {
      activeElement: previousControl,
      querySelectorAll: () => [newAnchor],
    },
    testAnchor: oldAnchor,
    testSurface: oldSurface,
  });
  const captureOpenGalleryArtistInfo = requireContract(context, 'captureOpenGalleryArtistInfo');
  const restoreOpenGalleryArtistInfo = requireContract(context, 'restoreOpenGalleryArtistInfo');
  vm.runInContext(
    "galleryMainSurfaceController = createAnchoredSurfaceController(); galleryMainSurfaceController.activate({ key: 'artist:Aina', anchor: testAnchor, surface: testSurface });",
    context,
  );

  const captured = captureOpenGalleryArtistInfo();
  assert.equal(captured.key, 'artist:Aina');
  assert.equal(captured.anchor, oldAnchor);
  vm.runInContext('galleryMainSurfaceController.close(false)', context);
  oldAnchor.isConnected = false;
  let renders = 0;
  let opens = 0;
  context.renderGalleryArtistInfo = () => { renders += 1; return newSurface; };
  context.openGalleryMainSurface = () => { opens += 1; return true; };

  assert.equal(restoreOpenGalleryArtistInfo(captured), false);
  assert.equal(renders, 0);
  assert.equal(opens, 0);
  assert.equal(restoredControl.focusCalls, 0);
  assert.equal(vm.runInContext('galleryMainSurfaceController.current()', context), null);
});

test('an artist panel closed by preserved Gallery scroll reopens while its position is settling', () => {
  const scroll = { scrollTop: 160, scrollLeft: 0 };
  const anchor = {
    dataset: { artist: 'Aina' },
    isConnected: true,
    setAttribute() {},
  };
  const surface = {
    classList: { remove() {} },
    matches: () => false,
    querySelectorAll: () => [],
    setAttribute() {},
  };
  const context = loadRuntime({
    document: {
      activeElement: null,
      getElementById: id => (id === 'albums-scroll' ? scroll : null),
    },
    testAnchor: anchor,
    testSurface: surface,
  });
  const capture = requireContract(context, 'captureOpenGalleryArtistInfo');
  const restore = requireContract(context, 'restoreOpenGalleryArtistInfo');
  vm.runInContext(
    "galleryMainSurfaceController = createAnchoredSurfaceController(); galleryMainSurfaceController.activate({ key: 'artist:Aina', anchor: testAnchor, surface: testSurface, openingScrollPosition: { top: 160, left: 0 } });",
    context,
  );
  const captured = capture();
  context.closeGalleryMainSurface(false, { immediate: true, reason: 'gallery-scroll' });
  scroll.scrollTop = 0;
  context.renderGalleryArtistInfo = currentAnchor => {
    assert.equal(currentAnchor, anchor);
    return surface;
  };
  context.openGalleryMainSurface = (key, currentAnchor, currentSurface) => {
    assert.equal(key, 'artist:Aina');
    assert.equal(currentAnchor, anchor);
    assert.equal(currentSurface, surface);
    return true;
  };

  assert.equal(restore(captured), true);
});

test('restoring an active artist panel rebinds a trigger replaced by Gallery rendering', () => {
  const previousControl = {};
  const restoredControl = { focusCalls: 0, focus() { this.focusCalls += 1; } };
  const oldAnchor = {
    dataset: { artist: 'Aina' }, isConnected: false, focusCalls: 0,
    focus() { this.focusCalls += 1; },
    closest(selector) { return selector === '.family-artist-header' ? {} : null; },
  };
  const stickyAnchor = {
    dataset: { artist: 'Aina' }, isConnected: true,
    closest(selector) { return selector === '.gallery-bar__context' ? {} : null; },
  };
  const newAnchor = {
    dataset: { artist: 'Aina' }, isConnected: true,
    closest(selector) { return selector === '.family-artist-header' ? {} : null; },
  };
  const oldSurface = { querySelectorAll: () => [previousControl] };
  const newSurface = { querySelectorAll: () => [restoredControl] };
  const context = loadRuntime({
    document: { activeElement: previousControl, querySelectorAll: () => [stickyAnchor, newAnchor] },
    testAnchor: oldAnchor,
    testSurface: oldSurface,
  });
  const capture = requireContract(context, 'captureOpenGalleryArtistInfo');
  const restore = requireContract(context, 'restoreOpenGalleryArtistInfo');
  vm.runInContext(
    "galleryMainSurfaceController = createAnchoredSurfaceController(); galleryMainSurfaceController.activate({ key: 'artist:Aina', anchor: testAnchor, surface: testSurface });",
    context,
  );
  const captured = capture();
  let closes = 0;
  let opens = 0;
  let staleRefreshes = 0;
  context.closeGalleryMainSurface = (returnFocus, options) => {
    assert.equal(returnFocus, false);
    assert.equal(options?.immediate, true);
    closes += 1;
    vm.runInContext('galleryMainSurfaceController.close(false)', context);
    return true;
  };
  context.refreshOpenGalleryArtistInfo = () => { staleRefreshes += 1; return true; };
  context.renderGalleryArtistInfo = anchor => {
    assert.equal(anchor, newAnchor);
    return newSurface;
  };
  context.openGalleryMainSurface = (key, anchor, surface, align) => {
    assert.equal(key, 'artist:Aina');
    assert.equal(anchor, newAnchor);
    assert.equal(surface, newSurface);
    assert.equal(align, 'left');
    opens += 1;
    return true;
  };

  assert.equal(restore(captured), true);
  assert.equal(closes, 1);
  assert.equal(opens, 1);
  assert.equal(staleRefreshes, 0);
  assert.equal(oldAnchor.focusCalls, 0);
  assert.equal(restoredControl.focusCalls, 1);
});

test('restoring an artist panel refreshes it in place when the controller stayed open', () => {
  const anchor = { dataset: { artist: 'Aina' }, isConnected: true };
  const surface = { querySelectorAll: () => [] };
  const context = loadRuntime({
    document: { activeElement: null },
    testAnchor: anchor,
    testSurface: surface,
  });
  const captureOpenGalleryArtistInfo = requireContract(context, 'captureOpenGalleryArtistInfo');
  const restoreOpenGalleryArtistInfo = requireContract(context, 'restoreOpenGalleryArtistInfo');
  vm.runInContext(
    "galleryMainSurfaceController = createAnchoredSurfaceController(); galleryMainSurfaceController.activate({ key: 'artist:Aina', anchor: testAnchor, surface: testSurface });",
    context,
  );
  const captured = captureOpenGalleryArtistInfo();
  let refreshes = 0;
  let opens = 0;
  context.refreshOpenGalleryArtistInfo = () => { refreshes += 1; return true; };
  context.openGalleryMainSurface = () => { opens += 1; return true; };

  assert.equal(restoreOpenGalleryArtistInfo(captured), true);
  assert.equal(refreshes, 1);
  assert.equal(opens, 0, 'restoring must not toggle an already-open anchored surface closed');
});

test('restoring an artist panel does not replace a newer anchored surface', () => {
  const artistAnchor = { dataset: { artist: 'Aina' }, isConnected: true };
  const surface = { querySelectorAll: () => [] };
  const context = loadRuntime({
    document: { activeElement: null },
    testAnchor: artistAnchor,
    testSurface: surface,
  });
  const captureOpenGalleryArtistInfo = requireContract(context, 'captureOpenGalleryArtistInfo');
  const restoreOpenGalleryArtistInfo = requireContract(context, 'restoreOpenGalleryArtistInfo');
  vm.runInContext(
    "galleryMainSurfaceController = createAnchoredSurfaceController(); galleryMainSurfaceController.activate({ key: 'artist:Aina', anchor: testAnchor, surface: testSurface });",
    context,
  );
  const captured = captureOpenGalleryArtistInfo();
  vm.runInContext(
    "galleryMainSurfaceController.activate({ key: 'album-types', anchor: {}, surface: testSurface });",
    context,
  );
  let opens = 0;
  context.openGalleryMainSurface = () => { opens += 1; return true; };

  assert.equal(restoreOpenGalleryArtistInfo(captured), false);
  assert.equal(opens, 0);
  assert.equal(vm.runInContext('galleryMainSurfaceController.current().key', context), 'album-types');
});

test('search gallery retains artist information and dividers in artist section headings', () => {
  const context = loadRuntime({ state: { view: { query: 'Neal Morse' } } });
  const config = { artist: 'Neal Morse', artistCount: 1, albumCount: 3, contextKind: 'artist' };
  const galleryBar = context.buildGalleryBarHtml(config);
  const artistHeading = context.buildFamilyArtistHeaderHtml(config);

  // Owner (11-08): the header names one artist during a search too, so its info icon shows there.
  assert.match(galleryBar, /data-artist-info-trigger="1" data-artist="Neal Morse"/);
  assert.match(
    artistHeading,
    /class="artist-name"[^>]*>Neal Morse<\/h2>[\s\S]*?data-artist-info-trigger[\s\S]*?gallery-divider__line[\s\S]*?3 albums/,
  );
  // Search results open the same artist panel, with its MusicBrainz and Discogs links.
  const opener = galleryMainInteractionsSource.slice(galleryMainInteractionsSource.indexOf('function openGalleryArtistInfo('));
  assert.doesNotMatch(opener.slice(0, opener.search(/\r?\n}\r?\n/)), /state\.view\.query/);
  const chrome = galleryMainInteractionsSource.slice(galleryMainInteractionsSource.indexOf('function updateGalleryMainChrome('));
  assert.match(chrome.slice(0, chrome.search(/\r?\n}\r?\n/)), /openingQuery[\s\S]*closeGalleryMainSurface\(false\)/,
    'a changed search closes the artist panel whose information it replaced');
});

function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

test('Artist Family controls follow selected artist and close without focusing a hidden root trigger', () => {
  let focusCount = 0;
  const trigger = { hidden: false, setAttribute() {}, focus() { focusCount += 1; } };
  const view = { selected_artist: '' };
  const context = loadRuntime({
    state: { view }, window: {},
    document: { querySelectorAll: () => [], getElementById: () => null,
      querySelector: selector => selector === '[data-gallery-bar-action="artist-family"]' ? trigger : null },
  });
  context.ensureGalleryMainState = () => ({});
  context.focusGalleryMainSurface = () => {};
  context.updateGalleryMainControls();
  assert.equal(trigger.hidden, true);
  view.selected_artist = 'Neal Morse';
  context.updateGalleryMainControls();
  assert.equal(trigger.hidden, false);
  const panel = { hidden: true, matches: () => false, setAttribute() {},
    classList: { add() {}, remove() {} } };
  context.openGalleryMainSurface('artist-family', trigger, panel);
  assert.equal(panel.hidden, false);
  view.selected_artist = '';
  context.updateGalleryMainControls();
  assert.equal(trigger.hidden, true);
  assert.equal(panel.hidden, true);
  assert.equal(focusCount, 0);
});

test('an open Album Types menu hydrates deferred loose tracks after navigation changes the view', async () => {
  let hydrationCount = 0;
  const view = {};
  const anchor = { setAttribute() {}, contains: () => false };
  const surface = {
    hidden: true,
    matches: () => false,
    setAttribute() {},
    dataset: {},
    querySelector: () => ({ dataset: {} }),
    contains: () => false,
    classList: { add() {}, remove() {} },
  };
  const context = loadRuntime({
    state: { view },
    window: {},
    document: {
      querySelectorAll: () => [],
      querySelector: () => null,
      getElementById: id => id === 'gallery-album-types-menu' ? surface : null,
      body: { appendChild() {} },
    },
  });
  context.ensureGalleryMainState = () => ({ hiddenAlbumTypes: [], sources: {} });
  context.focusGalleryMainSurface = () => {};
  context.hydrateDeferredNonAlbumTracks = async () => { hydrationCount += 1; };
  context.openGalleryMainSurface('album-types', anchor, surface);

  view.non_album_tracks_deferred = true;
  vm.runInContext('galleryMainSurfaceController = createAnchoredSurfaceController()', context);
  context.updateGalleryMainControls();
  await Promise.resolve();

  assert.equal(hydrationCount, 1);
});

test('opening Sources hydrates deferred loose tracks', async () => {
  let hydrationCount = 0;
  const view = { non_album_tracks_deferred: true };
  const anchor = { setAttribute() {}, contains: () => false };
  const surface = {
    hidden: true,
    matches: () => false,
    setAttribute() {},
    contains: () => false,
    classList: { add() {}, remove() {} },
  };
  const context = loadRuntime({
    state: { view },
    window: {},
    document: {
      querySelectorAll: () => [],
      querySelector: () => null,
      getElementById: () => null,
      body: { appendChild() {} },
    },
  });
  context.hydrateDeferredNonAlbumTracks = async () => { hydrationCount += 1; };

  context.openGalleryMainSurface('sources', anchor, surface);
  await Promise.resolve();

  assert.equal(hydrationCount, 1);
});

test('initial Artist Family markup is hidden only when no effective artist is selected', () => {
  const button = indexTemplateSource.match(/<button[^>]*data-gallery-bar-action="artist-family"[^>]*>/)?.[0];
  assert.match(button, /\{% if not effective_selected_artist %\} hidden\{% endif %\}/);
});

test('artist info stays open and follows its header while the gallery scrolls', () => {
  const listeners = {};
  const frames = [];
  let anchor;
  const anchorAttributes = new Map();
  const stickyAttributes = new Map();
  const scroll = {
    scrollTop: 0,
    scrollLeft: 0,
    addEventListener: (type, callback) => { listeners[type] = callback; },
    getBoundingClientRect: () => ({ top: 100, bottom: 700 }),
  };
  const currentAnchor = {
    isConnected: true,
    dataset: { artist: 'Neal Morse' },
    setAttribute(name, value) { anchorAttributes.set(name, value); },
    getBoundingClientRect: () => ({ top: 151 - scroll.scrollTop, bottom: 171 - scroll.scrollTop, left: 40, right: 60, width: 20, height: 20 }),
  };
  const stickyAnchor = {
    isConnected: true,
    dataset: { artist: 'Neal Morse' },
    closest: selector => selector === '[data-gallery-bar-instance="gallery"]' ? {} : null,
    setAttribute(name, value) { stickyAttributes.set(name, value); },
    getBoundingClientRect: () => ({ top: 60, bottom: 80, left: 40, right: 60, width: 20, height: 20 }),
  };
  const section = {
    dataset: { virtualSectionKey: 'artist:all:Neal Morse:0' },
    querySelector: () => currentAnchor,
  };
  const context = loadRuntime({
    document: { getElementById: id => id === 'albums-scroll' ? scroll : null,
      querySelector: () => null,
      querySelectorAll: selector => selector === '[data-virtual-section-key]'
        ? [section]
        : selector === '[data-artist-info-trigger]'
          ? [stickyAnchor]
        : selector === '[data-gallery-bar-instance="gallery"] [data-artist-info-trigger]'
          ? [stickyAnchor]
          : [],
      addEventListener() {} },
    window: { addEventListener() {}, innerHeight: 800, innerWidth: 1000 },
    requestAnimationFrame: callback => { frames.push(callback); return frames.length; },
  });
  // Keep unrelated chrome/layout work outside this event-lifecycle test.
  context.ensureGalleryMainState = () => ({});
  context.observeArtistFamilyPanelBounds = () => null;
  context.updateGalleryMainChrome = () => {};
  // A scroll updates only the bar's context (c343b0786); the virtual header is replaced by then.
  context.updateGalleryMainScrollContext = () => { if (anchor) anchor.isConnected = false; };
  context.focusGalleryMainSurface = () => {};
  context.initGalleryMain();
  anchor = {
    isConnected: true,
    closest: selector => anchor.isConnected && selector === '[data-virtual-section-key]'
      ? { dataset: { virtualSectionKey: 'artist:all:Neal Morse:0' } }
      : null,
    setAttribute() {},
    getBoundingClientRect: () => ({ top: 180 - scroll.scrollTop, bottom: 200 - scroll.scrollTop,
      left: 40, right: 60, width: 20, height: 20 }),
  };
  const surface = {
    hidden: true,
    matches: selector => selector.includes('.artist-info-overlay'),
    setAttribute() {},
    getAttribute: () => null,
    getBoundingClientRect: () => ({ bottom: 300 }),
    classList: { add() {}, remove() {} },
    dataset: {},
    style: { setProperty() {}, removeProperty() {} },
  };
  context.openGalleryMainSurface('artist:Neal Morse', anchor, surface);
  assert.equal(surface.style.top, '199px');
  scroll.scrollTop = 1;
  listeners.scroll();
  assert.equal(surface.hidden, false, 'wheel or touchpad scrolling over the gallery keeps the popup open');
  assert.equal(surface.style.top, '199px', 'scroll handling waits for the settled virtual header instead of jumping twice');
  frames.shift()();
  assert.equal(surface.style.top, '169px', 'the popup rebinds after virtual rendering replaces its header');
  scroll.scrollLeft = 1;
  listeners.scroll();
  assert.equal(surface.hidden, false, 'horizontal gallery scrolling also keeps the popup open');
  frames.shift()();
  scroll.scrollTop = 80;
  listeners.scroll();
  frames.shift()();
  assert.equal(surface.hidden, false, 'the popup transfers to the visible same-artist sticky information button');
  assert.equal(anchorAttributes.get('aria-expanded'), 'false');
  assert.equal(stickyAttributes.get('aria-expanded'), 'true');
  assert.equal(surface.style.top, '79px');
  context.stickyAnchor = stickyAnchor;
  assert.equal(vm.runInContext('galleryMainSurfaceController.current().anchor === stickyAnchor', context), true);

  stickyAnchor.dataset.artist = 'Transatlantic';
  scroll.scrollTop = 900;
  listeners.scroll();
  frames.shift()();
  assert.equal(surface.hidden, true, 'the popup closes once no visible trigger belongs to its artist');
});

test('artist info transfers between the gallery header and visible family separator', () => {
  const listeners = {};
  const frames = [];
  const scroll = {
    scrollTop: 0,
    addEventListener: (type, callback) => { listeners[type] = callback; },
    getBoundingClientRect: () => ({ top: 100, bottom: 700 }),
  };
  const galleryAnchor = {
    isConnected: true,
    dataset: { artist: 'Neal Morse' },
    closest: selector => selector === '[data-gallery-bar-instance="gallery"]' ? {} : null,
    setAttribute() {},
    getBoundingClientRect: () => ({ top: 60, bottom: 80, left: 40, right: 60, width: 20, height: 20 }),
  };
  const familyAnchor = {
    isConnected: true,
    dataset: { artist: 'Neal Morse' },
    closest: selector => selector === '.family-artist-header' ? {} : null,
    setAttribute() {},
    getBoundingClientRect: () => ({
      top: 750 - scroll.scrollTop,
      bottom: 770 - scroll.scrollTop,
      left: 40,
      right: 60,
      width: 20,
      height: 20,
    }),
  };
  const context = loadRuntime({
    document: {
      getElementById: id => id === 'albums-scroll' ? scroll : null,
      querySelector: () => null,
      querySelectorAll: selector => selector === '[data-artist-info-trigger]'
        ? [galleryAnchor, familyAnchor]
        : selector === '[data-gallery-bar-instance="gallery"] [data-artist-info-trigger]'
          ? [galleryAnchor]
          : [],
      addEventListener() {},
    },
    window: { addEventListener() {}, innerHeight: 800, innerWidth: 1000 },
    requestAnimationFrame: callback => { frames.push(callback); return frames.length; },
    // The gallery start loads the romanized artist names; none are stored here.
    fetch: async () => ({ ok: true, json: async () => ({ names: {} }) }),
  });
  context.ensureGalleryMainState = () => ({});
  context.observeArtistFamilyPanelBounds = () => null;
  context.updateGalleryMainChrome = () => {};
  context.focusGalleryMainSurface = () => {};
  context.initGalleryMain();
  const surface = {
    hidden: true,
    matches: selector => selector.includes('.artist-info-overlay'),
    setAttribute() {},
    getAttribute: () => null,
    getBoundingClientRect: () => ({ bottom: 300 }),
    classList: { add() {}, remove() {} },
    dataset: {},
    style: { setProperty() {}, removeProperty() {} },
  };

  context.openGalleryMainSurface('artist:Neal Morse', galleryAnchor, surface);
  scroll.scrollTop = 100;
  listeners.scroll();
  frames.shift()();
  context.familyAnchor = familyAnchor;
  assert.equal(surface.hidden, false);
  assert.equal(vm.runInContext('galleryMainSurfaceController.current().anchor === familyAnchor', context), true,
    'the open panel follows the family separator when that artist presentation enters the viewport');

  scroll.scrollTop = 0;
  listeners.scroll();
  frames.shift()();
  context.galleryAnchor = galleryAnchor;
  assert.equal(surface.hidden, false);
  assert.equal(vm.runInContext('galleryMainSurfaceController.current().anchor === galleryAnchor', context), true,
    'reverse scrolling returns the open panel to the gallery header');
});

test('Artist Info resolves its current rendered trigger after virtual resize', () => {
  const scroll = { getBoundingClientRect: () => ({ top: 100, bottom: 700 }) };
  const stale = { isConnected: false, dataset: { artist: 'Neal Morse' } };
  const current = {
    isConnected: true,
    dataset: { artist: 'Neal Morse' },
    getBoundingClientRect: () => ({ top: 151, bottom: 171 }),
  };
  const context = loadRuntime({
    window: { innerHeight: 800 },
    document: { querySelectorAll: selector => (selector === '[data-artist-info-trigger]' ? [current] : []) },
  });

  const resolved = requireContract(context, 'resolveVisibleGalleryArtistInfoAnchor')({
    key: 'artist:Neal Morse', anchor: stale,
  }, scroll);

  assert.equal(resolved, current);
});

test('mobile artist info clears its desktop-only body height constraint', () => {
  const removed = [];
  const context = loadRuntime({ window: { innerWidth: 390 } });
  vm.runInContext('function usesMobilePageLayout() { return true; }', context);
  context.positionGalleryAnchoredSurface({
    matches: selector => selector === '.artist-info-overlay',
    style: { removeProperty: property => removed.push(property) },
  }, { getBoundingClientRect() {} });

  assert.deepEqual(removed, [
    'top', 'left', 'right', 'max-width', '--artist-info-panel-max-height', '--artist-info-body-max-height',
  ]);
});

test('the artist panel opens at the left edge of the gallery\'s own bar, whatever other bars the page keeps', () => {
  // The page's first bar is the phone's page header, hidden on a wide window: it has no place.
  const bars = { '[data-gallery-bar]': { left: 0 }, '[data-gallery-bar-instance="gallery"]': { left: 318.4 } };
  const context = loadRuntime({
    window: { innerWidth: 1400 },
    document: { querySelector: selector => (bars[selector] ? { getBoundingClientRect: () => bars[selector] } : null) },
  });
  const surface = { matches: () => false, dataset: {}, style: {} };
  requireContract(context, 'placeGalleryAnchoredSurface')(surface, { getBoundingClientRect: () => ({ left: 640, right: 664, bottom: 171 }) }, 'left');
  assert.deepEqual({ ...surface.style }, { top: '170px', maxWidth: surface.style.maxWidth, left: '318px', right: 'auto' });
  // A menu opened to the right, such as Album types, hangs from its own button's right edge and reads no bar.
  const menu = { matches: () => false, dataset: {}, style: {} };
  context.placeGalleryAnchoredSurface(menu, { getBoundingClientRect: () => ({ left: 1300, right: 1340, bottom: 171 }) }, 'right');
  assert.deepEqual({ ...menu.style }, { top: '170px', right: '60px', left: 'auto' });
});

// An open artist panel and what the window does to it. `fits` says whether the panel ends above the window's bottom.
function openArtistInfoThroughResize({ mobile = false, sheet = false, fits = true, triggers = null } = {}) {
  const calls = [];
  const scroll = { scrollTop: 80, style: { removeProperty() {} }, getBoundingClientRect: () => ({ top: 100, bottom: 500 }) };
  const anchor = { isConnected: true, dataset: { artist: 'Fable Quartet' }, setAttribute() {}, closest: () => null,
    getBoundingClientRect: () => ({ top: 300, bottom: 320 }) };
  const body = { scrollTop: 64 };
  const limits = {};
  const classes = new Set(sheet ? ['is-mobile-artist-dialog'] : ['trigger-anchor-surface']);
  const surface = {
    matches: selector => selector === '.artist-info-overlay',
    dataset: {},
    classList: { contains: name => classes.has(name) },
    querySelector: selector => (selector === '.artist-info-overlay__body' ? body
      : selector === ':scope > header' ? { getBoundingClientRect: () => ({ height: 90 }) } : null),
    // A body given its whole height again shows from its start, as a browser's does.
    style: { removeProperty: (name) => { delete limits[name]; body.scrollTop = 0; }, setProperty: (name, value) => { limits[name] = value; } },
    getBoundingClientRect: () => ({ bottom: fits ? 480 : 620 }),
    setAttribute() {},
  };
  const context = loadRuntime({
    window: { innerHeight: 500, innerWidth: mobile ? 390 : 1400 },
    getComputedStyle: () => ({}),
    cssEscape: value => value,
    document: {
      getElementById: id => (id === 'albums-scroll' ? scroll : null),
      querySelector: () => null,
      querySelectorAll: selector => (selector === '[data-artist-info-trigger]' ? (triggers || [anchor]) : []),
    },
    testAnchor: anchor,
    testSurface: surface,
  });
  context.usesMobilePageLayout = () => mobile;
  context.syncMobileArtistInfoDialog = (target, open) => {
    calls.push(['sheet', target === surface, open]);
    if (mobile) classes.add('is-mobile-artist-dialog'); else classes.delete('is-mobile-artist-dialog');
  };
  context.clearTriggerAnchor = (target) => { calls.push(['unjoined', target === surface]); classes.delete('trigger-anchor-surface'); };
  context.activateTriggerSurface = target => calls.push(['kept the open one', target === surface]);
  const place = context.positionGalleryAnchoredSurface;
  context.positionGalleryAnchoredSurface = (target, placedAt) => calls.push(['placed', target === surface && placedAt === anchor]);
  vm.runInContext(
    "galleryMainSurfaceController = createAnchoredSurfaceController(); galleryMainSurfaceController.activate({ key: 'artist:Fable Quartet', anchor: testAnchor, surface: testSurface });",
    context,
  );
  const isOpen = () => vm.runInContext('galleryMainSurfaceController.current()?.surface === testSurface', context);
  return { context, calls, scroll, body, limits, isOpen, place, keep: requireContract(context, 'keepGalleryArtistInfoThroughResize') };
}

test('a resized window leaves the gallery where it is and the open artist panel read where it was read', () => {
  for (const fits of [true, false]) {
    const { calls, scroll, body, limits, isOpen, keep } = openArtistInfoThroughResize({ fits });
    keep();
    assert.equal(isOpen(), true);
    assert.equal(scroll.scrollTop, 80, 'the gallery is not scrolled for the panel');
    assert.equal(body.scrollTop, 64, 'the panel shows what it showed');
    assert.deepEqual(calls.filter(([what]) => what === 'placed'), [['placed', true]], 'it is placed at its "i" once');
    // Too tall for the window now, it is fitted above its bottom where it hangs.
    assert.deepEqual(Object.keys(limits), fits ? [] : ['--artist-info-panel-max-height', '--artist-info-body-max-height']);
  }
});

test('after a resize the panel is fitted wherever the gallery then moves its "i", until the user scrolls', () => {
  const { context, limits, keep, place } = openArtistInfoThroughResize({ fits: false });
  let userScrolls = 3;
  context.virtualGrid = { getUserScrollIntentGeneration: () => userScrolls };
  const heights = () => ['--artist-info-panel-max-height', '--artist-info-body-max-height'].map(name => limits[name]);
  const again = () => { for (const name of Object.keys(limits)) delete limits[name]; place(context.testSurface, context.testAnchor, 'left'); return heights(); };
  assert.deepEqual(again(), [undefined, undefined], 'no resize yet');
  keep();
  const fitted = again();
  assert.ok(fitted.every(value => /^\d+px$/.test(value)), `fitted again: ${fitted}`);
  userScrolls += 1;
  assert.deepEqual(again(), [undefined, undefined], 'the user scrolled: the panel follows its "i"');
});

test('the open artist panel closes on a resized wide window only when no "i" of its artist is on screen', () => {
  const { isOpen, keep } = openArtistInfoThroughResize({ triggers: [] });
  keep();
  assert.equal(isOpen(), true, 'its own "i" is on screen');
  const gone = openArtistInfoThroughResize({ triggers: [] });
  gone.context.testAnchor.isConnected = false;
  gone.context.closeGalleryMainSurface = () => vm.runInContext('galleryMainSurfaceController.close(false)', gone.context);
  gone.keep();
  assert.equal(gone.isOpen(), false);
});

test('crossing between the phone and the wide layout keeps the artist panel open with what it shows', () => {
  // The resize comes before the gallery is drawn for the other layout: the panel waits for that.
  const toPhone = openArtistInfoThroughResize({ mobile: true });
  toPhone.keep();
  assert.deepEqual(toPhone.calls, []);
  toPhone.keep({ layoutChanged: true });
  assert.equal(toPhone.isOpen(), true);
  assert.deepEqual(toPhone.calls, [['sheet', true, true], ['unjoined', true], ['kept the open one', true]],
    'it becomes the sheet, joined to no trigger, and stays the open panel');
  assert.equal(toPhone.body.scrollTop, 64);
  // Further resizes of the phone-wide window, such as a hidden address bar, announce no new panel.
  toPhone.calls.length = 0;
  toPhone.keep();
  assert.deepEqual(toPhone.calls, [['sheet', true, true]]);

  const toWide = openArtistInfoThroughResize({ sheet: true });
  toWide.keep();
  assert.deepEqual(toWide.calls, []);
  toWide.keep({ layoutChanged: true });
  assert.equal(toWide.isOpen(), true);
  assert.deepEqual(toWide.calls, [['sheet', true, true], ['placed', true]], 'it hangs from its "i" again');
  assert.equal(toWide.body.scrollTop, 64);
  assert.equal(toWide.scroll.scrollTop, 80);
});

test('Album Types uses the same theme-inheriting stacked-sleeves icon before and after hydration', () => {
  const context = loadRuntime();
  const bar = requireContract(context, 'buildGalleryBarHtml')({});
  const template = fs.readFileSync(path.join(__dirname, '../../../music_app/templates/index.html'), 'utf8');
  const icon = markup => markup.match(/data-gallery-bar-action="album-types"[^>]*>(<svg[\s\S]*?<\/svg>)/)[1];
  assert.equal(icon(bar), icon(template));
  assert.match(icon(bar), /<rect x="8" y="8" width="14" height="14" rx="2"\/>/);
  assert.match(icon(bar), /fill="currentColor" fill-rule="evenodd" stroke="none"/);
  assert.doesNotMatch(icon(bar), /#[0-9a-f]{3,8}|fill="(?:white|black)"/i);
});

test('reusable GalleryBar, switch, panel, divider, and artist heading render accessible contracts', () => {
  const context = loadRuntime();
  const buildGalleryBarHtml = requireContract(context, 'buildGalleryBarHtml');
  const buildSwitchHtml = requireContract(context, 'buildGallerySwitchHtml');
  const buildArtistFamilyPanelHtml = requireContract(context, 'buildArtistFamilyPanelHtml');
  const buildGalleryDividerHtml = requireContract(context, 'buildGalleryDividerHtml');
  const buildFamilyArtistHeaderHtml = requireContract(context, 'buildFamilyArtistHeaderHtml');

  const bar = buildGalleryBarHtml({
    primaryArtist: 'Neal Morse', artistCount: 3, albumCount: 12, contextKind: 'family',
  });
  assert.match(bar, /Neal Morse family/);
  assert.match(bar, /3 artists/);
  assert.match(bar, /12 albums/);
  assert.equal((bar.match(/data-gallery-bar-action=/g) || []).length, 3);
  assert.match(bar, /data-gallery-bar-action="artist-family"/);
  assert.match(bar, /data-gallery-bar-action="view"/);
  assert.match(bar, /data-gallery-bar-action="album-types"/);
  assert.doesNotMatch(bar, /aria-haspopup="menu"/);
  assert.doesNotMatch(bar, /data-artist-info-trigger/);

  const galleryBar = buildGalleryBarHtml({
    contextKind: 'gallery', artistCount: 1985, albumCount: 6057,
  });
  assert.match(galleryBar, /Gallery/);
  assert.match(galleryBar, /1985 artists/);
  assert.match(galleryBar, /6057 albums/);
  assert.doesNotMatch(galleryBar, /data-gallery-context-name>[^<]*family/);
  assert.doesNotMatch(galleryBar, /data-artist-info-trigger/);

  const artistBar = buildGalleryBarHtml({ contextKind: 'artist', artist: 'Transatlantic', albumCount: 5 });
  assert.match(artistBar, /Transatlantic/);
  assert.match(artistBar, /5 albums/);
  assert.match(artistBar, /data-artist-info-trigger/);

  const singleArtistBar = buildGalleryBarHtml({ contextKind: 'single-artist', artist: 'Alestorm', albumCount: 4 });
  assert.match(singleArtistBar, /data-gallery-context-name>Alestorm</);
  assert.match(singleArtistBar, /data-artist-info-trigger/);
  assert.match(singleArtistBar, /data-gallery-context-artist-divider hidden/);
  // "Alestorm (i) • 4 albums" on the title line; the summary line is free for pills.
  assert.match(singleArtistBar, /data-gallery-context-inline-total hidden><\/span>/);
  assert.match(singleArtistBar, /data-gallery-context-summary><span class="gallery-bar__summary-count">4 albums<\/span>/);

  const toggle = buildSwitchHtml({ id: 'gallery-source-hoard', label: 'Hoard', checked: true });
  assert.match(toggle, /role="switch"/);
  assert.match(toggle, /aria-checked="true"/);
  assert.match(toggle, />Hoard</);

  const panel = buildArtistFamilyPanelHtml({ title: 'Artist Family', bodyHtml: '<p>Related artists</p>' });
  assert.match(panel, /data-artist-family-panel/);
  assert.match(panel, /class="artist-family-panel__heading"/);
  assert.match(panel, /Select or unselect an artist to update Gallery\./);
  assert.match(panel, /aria-label="Artist Family"/);
  assert.match(panel, /aria-hidden="true" hidden/);
  assert.match(panel, /Related artists/);
  assert.match(panel, /data-toggle-combine-similar-artists="1"/);
  assert.match(panel, /role="switch"/);
  assert.match(panel, />Combine similar artists</);

  assert.match(buildGalleryDividerHtml({ label: 'Family', albumCount: 9 }), /Family[\s\S]*9 albums/);
  const artistHeading = buildFamilyArtistHeaderHtml({ artist: 'Flying Colors', albumCount: 4 });
  assert.match(artistHeading, /class="artist-name"[^>]*>Flying Colors</);
  assert.match(artistHeading, /Flying Colors[\s\S]*4 albums/);
  // A section header reads the names its cards show: one name, or every spelling of one artist as "A / B", while
  // it still scrolls to and opens information for the tagged artist.
  const corrected = buildFamilyArtistHeaderHtml({ artist: 'A&Z', infoArtist: 'A&Z', albumCount: 2, displayName: 'A-Z' });
  assert.match(corrected, /<h2 class="artist-name">A-Z<\/h2>/);
  assert.match(corrected, /data-scroll-artist="A&amp;Z"/);
  assert.match(corrected, /data-artist="A&amp;Z"/);
  const groupNames = requireContract(context, 'galleryGroupCardArtistNames');
  // A header joins the names its cards show only for albums that resolve to the group artist's own MBID: one
  // MusicBrainz artist under several names reads "A / B"; a different corrected name of that MBID still shows.
  const own = { artist_mbid: '00000000-0000-4000-8000-00000000a001' };
  const other = '00000000-0000-4000-8000-00000000b002';
  assert.equal(groupNames({ artist: 'A&Z', artist_musicbrainz: own, albums: [
    { album_artist: 'A&Z', display_artist: 'A-Z', album_artist_mbid: own.artist_mbid },
    { album_artist: 'A&Z', display_artist: 'A-Z', album_artist_mbid: own.artist_mbid }] }), 'A-Z');
  assert.equal(groupNames({ artist: 'Nick Cave', artist_musicbrainz: own, albums: [
    { album_artist: 'Nick Cave', display_artist: 'Nick Cave & Co', album_artist_mbid: own.artist_mbid },
    { album_artist: 'Nick Cave', album_artist_mbid: own.artist_mbid }] }), 'Nick Cave & Co / Nick Cave');
  assert.equal(groupNames({ artist: 'Vessel Choir', artist_musicbrainz: own, albums: [
    { album_artist: 'Vessel Choir', album_artist_mbid: own.artist_mbid },
    { album_artist: 'Vessel, Choir', album_artist_mbid: own.artist_mbid }] }), 'Vessel Choir / Vessel, Choir');
  // Never another artist's name: a guest, family member, joint credit or compilation of another MBID, or an album
  // with no MBID proof, whatever its tag says.
  assert.equal(groupNames({ artist: 'Vessel Choir', artist_musicbrainz: own, albums: [
    { album_artist: 'Vessel Choir', album_artist_mbid: own.artist_mbid },
    { album_artist: 'Orrin Vale', display_artist: 'Orrin Vale', album_artist_mbid: other },
    { album_artist: 'Vessel Choir & Orrin Vale' },
    { album_artist: 'Vessel, Choir' }] }), 'Vessel Choir');
  // An artist with no MBID keeps its own name (the header falls back to it).
  assert.equal(groupNames({ artist: 'Vessel Choir', albums: [{ album_artist: 'Vessel Choir', display_artist: 'Vessel Choir Live' },
    { album_artist: 'Vessel, Choir' }] }), '');
  assert.equal(groupNames({ artist: 'Solo', artist_musicbrainz: own, albums: [] }), '');
  assert.equal(groupNames({ artist: 'List', series: { name: 'List' }, artist_musicbrainz: own,
    albums: [{ album_artist: 'One', album_artist_mbid: own.artist_mbid }] }), '');
});

test('virtual gallery section headers name each group by the names its cards show', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'virtual-artist-grid.js'), 'utf8');
  const calls = source.match(/buildFamilyArtistHeaderHtml\(\{[^}]*\}/gu) || [];
  assert.ok(calls.length >= 2);
  for (const call of calls) assert.match(call, /displayName: galleryGroupCardArtistNames\(\w+\)/u);
});

test('current GalleryBar owner keeps desktop and mobile metadata to two lines without running under the controls', () => {
  const context = loadRuntime();
  const projection = {
    country: 'Russia',
    genres: ['Heavy Metal', 'Power Metal', 'Hard Rock', 'Fourth Genre'],
  };
  const markup = requireContract(context, 'buildGalleryBarHtml')({
    contextKind: 'artist',
    artist: 'Kipelov',
    albumCount: 4,
    artist_musicbrainz: projection,
  });

  const nameAt = markup.indexOf('Kipelov');
  const infoAt = markup.indexOf('data-artist-info-trigger');
  const countryAt = markup.indexOf('Russia');
  const countAt = markup.indexOf('4 albums');
  // Genre labels read in lower case, whatever the source's spelling.
  const firstGenreAt = markup.indexOf('heavy metal');
  assert.ok(nameAt >= 0 && nameAt < infoAt && infoAt < countryAt && countryAt < countAt && countAt < firstGenreAt);
  assert.match(markup, /gallery-bar__title[\s\S]*data-artist-info-trigger[\s\S]*data-gallery-context-metadata[\s\S]*Russia[\s\S]*<\/div>[\s\S]*<span class="gallery-bar__summary"[\s\S]*4 albums[\s\S]*heavy metal/);
  assert.match(markup, /class="ui-metadata-pill ui-metadata-pill--country"[^>]*>Russia</);
  // Line two, desktop and phone alike, holds only the highest-ranked genre (the info panel lists more).
  assert.equal((markup.match(/ui-metadata-pill--genre/g) || []).length, 2, 'one top genre on each of the two summary lines');
  assert.match(markup, />heavy metal</);
  assert.doesNotMatch(markup, /Power Metal|Hard Rock|Fourth Genre/i);
  assert.doesNotMatch(markup, /gallery-bar__actions[\s\S]*MusicBrainz/);
  // The information panel keeps the country and up to three genres.
  const panelMetadata = requireContract(context, 'buildGalleryArtistInfoMetadataHtml')(projection);
  assert.match(panelMetadata, /^<span class="ui-metadata-pill ui-metadata-pill--country">Russia<\/span>/);
  assert.equal((panelMetadata.match(/ui-metadata-pill--genre/g) || []).length, 3);
  assert.match(panelMetadata, />heavy metal<[\s\S]*>power metal<[\s\S]*>hard rock</);
  assert.doesNotMatch(panelMetadata, /Fourth Genre/i);
  assert.match(galleryMainInteractionsSource, /buildGalleryArtistInfoMetadataHtml\(group\.artist_musicbrainz\)/);

  assert.match(buttonComponentCssSource, /\.ui-metadata-pill\s*\{[^}]*display:\s*inline-flex/s);
  // Genre pills take the shared gold option; the genre class only marks them and has no colour.
  assert.doesNotMatch(buttonComponentCssSource, /\.ui-metadata-pill--genre\s*\{/);
  assert.doesNotMatch(buttonComponentCssSource, /#4199c3|#8bd9ff/);
  assert.match(buttonComponentCssSource, /\.ui-metadata-pill--gold\s*\{[^}]*--ui-metadata-pill-gold-fill:\s*#1f1910;[^}]*--ui-metadata-pill-gold-ink:\s*var\(--library-source-hoard, #d5a757\);/s);
  assert.match(buttonComponentCssSource, /:root\[data-appearance-mode='light'\] \.ui-metadata-pill--gold\s*\{[^}]*--ui-metadata-pill-gold-fill:\s*#f8f0e1;[^}]*--ui-metadata-pill-gold-ink:\s*var\(--library-source-hoard, #865b13\);/s);
  assert.doesNotMatch(buttonComponentCssSource, /ui-metadata-pill--violet/, 'genres are no longer violet');
  // Country pill: the owner-approved violet (2026-11-07), as tokens with a light-theme variant.
  assert.match(buttonComponentCssSource, /\.ui-metadata-pill--country\s*\{[^}]*--ui-metadata-pill-country-fill:\s*#1c1730;[^}]*--ui-metadata-pill-country-border:\s*#8b6fd6;[^}]*--ui-metadata-pill-country-ink:\s*#cbb8ff;[^}]*background:\s*var\(--ui-metadata-pill-country-fill\)/s);
  assert.match(buttonComponentCssSource, /:root\[data-appearance-mode='light'\] \.ui-metadata-pill--country\s*\{[^}]*--ui-metadata-pill-country-fill:\s*#f1ecfd;[^}]*--ui-metadata-pill-country-ink:\s*#4a2e99;/s);
  assert.doesNotMatch(galleryMainCssSource, /ui-metadata-pill--country/, 'no page-local country colour');
  assert.match(markup, /data-gallery-context-metadata><span class="gallery-bar__artist-country"><span class="ui-metadata-pill ui-metadata-pill--country">Russia<\/span><\/span><\/span>/,
    'the first line ends with the country pill');
  // Owner (ARTIST-HEADER-LABELS, 2026-11-24): the phone's second line is the count and only the top genre.
  assert.match(markup, /data-gallery-context-mobile-summary><span class="gallery-bar__summary-count">4 albums<\/span><span class="gallery-bar__artist-genres"><span class="gallery-bar__artist-genre"><span class="ui-metadata-pill ui-metadata-pill--gold ui-metadata-pill--genre">heavy metal<\/span><\/span><\/span><\/span>/,
    'mobile line two carries the count and only the top genre');
  assert.match(markup, /data-gallery-context-summary><span class="gallery-bar__summary-count">4 albums<\/span><span class="gallery-bar__artist-genres"><span class="gallery-bar__artist-genre"><span class="ui-metadata-pill ui-metadata-pill--gold ui-metadata-pill--genre">heavy metal<\/span><\/span><\/span><\/span>/,
    'desktop line two, like the phone\'s, carries the count and only the top genre');
  assert.doesNotMatch(galleryMainCssSource, /\.gallery-bar__artist-country::before\s*\{[^}]*content:/s);
  // Owner (2026-12-01): one fat dot, owned by the genres group and shown only before a visible genre; no dot
  // between genres, which are spaced by the group's gap.
  assert.match(galleryMainCssSource, /\.gallery-bar__artist-genres:has\(> \.gallery-bar__artist-genre:not\(\[hidden\]\)\)::before\s*\{[^}]*content:\s*"\\2022"/s);
  assert.match(galleryMainCssSource, /\.gallery-bar__artist-genres\s*\{[^}]*gap:\s*6px/s);
  assert.doesNotMatch(galleryMainCssSource + mobileLayoutCssSource, /\.gallery-bar__artist-genre::(?:before|after)/,
    'no separator on each genre');
  assert.match(galleryMainCssSource, /\.gallery-bar__summary\s*\{[^}]*display:\s*flex;[^}]*white-space:\s*nowrap/s);
  assert.doesNotMatch(galleryMainCssSource + mobileLayoutCssSource, /\.gallery-bar__artist-metadata\s*\{[^}]*flex-wrap:\s*wrap/s);
  assert.equal((markup.match(/data-gallery-context-mobile-summary/g) || []).length, 1, 'mobile metadata has one owner');
  assert.match(mobileLayoutCssSource, /\[data-gallery-bar-layout="mobile-primary"\] \{[^}]*--gallery-bar-title-line:\s*22px;[^}]*grid-template-rows:\s*minmax\(var\(--gallery-bar-title-line\), auto\) minmax\(16px, auto\);/s);
  assert.doesNotMatch(mobileLayoutCssSource, /data-gallery-context-kind="artist"[^{}]*\{[^}]*grid-template-rows/s,
    'the artist header keeps the two rows every header shares');
  // Owner (MOBILE-SETTINGS-HEADER 2, 6, 7; 2026-11-18): one line that stops before the title-line buttons.
  assert.match(mobileLayoutCssSource, /gallery-bar__artist-mobile-summary\s*\{[^}]*grid-column:\s*text \/ actions;[^}]*flex-wrap:\s*nowrap;[^}]*overflow:\s*hidden/s);
  // Owner (ARTIST-HEADER-LABELS, 2026-11-24): moved controls share line two; the header never grows a third line.
  assert.match(mobileLayoutCssSource, /is-controls-below > \.gallery-bar__actions\s*\{[^}]*grid-row:\s*2;/s);
  // FTC-GALLERY-HDR-001: on a desktop the moved controls are taller than the sub-line; it stays right under the name.
  assert.match(galleryMainCssSource, /\.gallery-bar\.is-controls-below \.gallery-bar__summary\s*\{[^}]*align-self:\s*start;/s);
  assert.match(mobileLayoutCssSource, /data-gallery-context-kind="artist"[^}]*\.gallery-bar__summary\s*\{\s*display:\s*none;/s);
  assert.match(galleryMainCssSource, /\.gallery-bar__artist-genres\s*\{[^}]*overflow:\s*hidden/s);
});

test('artist GalleryBar moves controls down before allowing the name to ellipsize', () => {
  const classes = new Set();
  const context = loadRuntime({ window: { innerWidth: 390 } });
  const metadata = { textContent: 'Russia' };
  const summary = { textContent: '4 albums Heavy Metal' };
  const bar = {
    dataset: { galleryContextKind: 'artist' },
    classList: {
      add: value => classes.add(value),
      remove: value => classes.delete(value),
    },
    querySelector: selector => ({
      '[data-artist-info-trigger]': {},
      '[data-gallery-context-metadata]': metadata,
      '[data-gallery-context-summary]': summary,
    }[selector] || null),
  };
  context.syncGalleryBarNameFit(bar, { textContent: 'A very long artist name', scrollWidth: 260, clientWidth: 100 });
  assert.equal(classes.has('is-controls-below'), true);
  assert.equal(classes.has('is-name-wrapping'), false, 'artist names never create a third metadata row');
});

test('a series header fits like an artist header: one name line, controls below when it is long', () => {
  for (const innerWidth of [390, 1440]) {
    const classes = new Set();
    const context = loadRuntime({ window: { innerWidth } });
    const bar = {
      dataset: { galleryContextKind: 'series' },
      classList: { add: value => classes.add(value), remove: value => classes.delete(value) },
      querySelector: selector => ({ '[data-gallery-context-summary]': { textContent: '2 albums' } }[selector] || null),
    };
    const name = { textContent: 'Synthetic Series Of A Thousand Albums You Should Hear', scrollWidth: 420, clientWidth: 200 };
    context.syncGalleryBarNameFit(bar, name);
    assert.equal(classes.has('is-controls-below'), true, `${innerWidth}: a long series name moves the controls below`);
    assert.equal(classes.has('is-name-wrapping'), false, `${innerWidth}: a series name never wraps`);
    name.textContent = 'Short';
    name.scrollWidth = 60;
    context.syncGalleryBarNameFit(bar, name);
    assert.equal(classes.has('is-controls-below'), false, `${innerWidth}: a short series name keeps the controls on its line`);
  }
});

test('a series header puts its album count on the sub-line on every width', () => {
  const context = loadRuntime({ window: { innerWidth: 390 } });
  for (const mobile of [true, false]) {
    const content = context.resolveSeriesGalleryBarContent({ series: { name: 'Synthetic Series', type_label: 'List' }, albumCount: 2, mobile });
    assert.equal(content.inlineTotal, '', `${mobile ? 'phone' : 'desktop'}: no total on the name line`);
    assert.match(content.metadataHtml || content.summary, /2 albums/u, `${mobile ? 'phone' : 'desktop'}: the count is the sub-line`);
  }
});

test('a hidden header action stays hidden on a phone (the Artist Family button on a series page)', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'mobile-layout.css'), 'utf8');
  const phone = css.slice(css.indexOf('.gallery-bar :is(.action-button, .gallery-action-button, .gallery-info-button) { display: inline-grid'));
  assert.match(phone.slice(0, 400), /\.gallery-bar \.gallery-action-button\[hidden\] \{ display: none; \}/u,
    'the phone button rule\'s display must not draw a hidden action');
});

test('a hidden artist GalleryBar keeps its fitted rows for the frame it is shown again', () => {
  // FTC-GALLERY-NAV-033: a mobile page hides the gallery bar; measuring it at zero size dropped
  // the controls row, so on Back the gallery started 42 px higher for a frame.
  const classes = new Set();
  const context = loadRuntime({ window: { innerWidth: 390 } });
  let laidOut = true;
  const bar = {
    get clientWidth() { return laidOut ? 390 : 0; },
    getClientRects: () => (laidOut ? [{}] : []),
    dataset: { galleryContextKind: 'artist' },
    classList: {
      add: value => classes.add(value),
      remove: value => classes.delete(value),
    },
    querySelector: selector => ({
      '[data-artist-info-trigger]': {},
      '[data-gallery-context-metadata]': { textContent: '' },
      '[data-gallery-context-summary]': { textContent: '8 albums' },
    }[selector] || null),
  };
  const name = {
    textContent: 'Synthetic Scale Artist 0207',
    get scrollWidth() { return laidOut ? 260 : 0; },
    get clientWidth() { return laidOut ? 180 : 0; },
  };
  context.syncGalleryBarNameFit(bar, name);
  assert.equal(classes.has('is-controls-below'), true);

  laidOut = false;
  context.syncGalleryBarNameFit(bar, name);
  assert.equal(classes.has('is-controls-below'), true, 'a bar without a layout box is not measured');

  laidOut = true;
  context.syncGalleryBarNameFit(bar, name);
  assert.equal(classes.has('is-controls-below'), true);
});

test('GalleryBar name fit cache includes artist metadata that changes available title width', () => {
  const classes = new Set();
  let removals = 0;
  const metadata = { textContent: 'Russia' };
  const summary = { textContent: '4 albums Heavy Metal' };
  const context = loadRuntime({ window: { innerWidth: 390 } });
  const bar = {
    dataset: { galleryContextKind: 'artist' },
    classList: {
      add: value => classes.add(value),
      remove: value => { removals += 1; classes.delete(value); },
    },
    querySelector: selector => ({
      '[data-artist-info-trigger]': {},
      '[data-gallery-context-metadata]': metadata,
      '[data-gallery-context-summary]': summary,
    }[selector] || null),
  };
  const name = { textContent: 'Kipelov', scrollWidth: 100, clientWidth: 100 };
  context.syncGalleryBarNameFit(bar, name);
  const firstRemovals = removals;
  context.syncGalleryBarNameFit(bar, name);
  assert.equal(removals, firstRemovals, 'unchanged content uses the cached fit result');
  metadata.textContent = 'United Kingdom';
  context.syncGalleryBarNameFit(bar, name);
  assert.ok(removals > firstRemovals, 'country changes invalidate the fit cache');
});

test('GalleryBar name fit cache follows same-viewport Artist Tree width changes', () => {
  const classes = new Set();
  const context = loadRuntime({ window: { innerWidth: 1200 } });
  const bar = {
    clientWidth: 760,
    dataset: { galleryContextKind: 'artist' },
    classList: {
      add: value => classes.add(value),
      remove: value => classes.delete(value),
    },
    querySelector: selector => ({
      '[data-artist-info-trigger]': {},
      '[data-gallery-context-metadata]': { textContent: 'United Kingdom' },
      '[data-gallery-context-summary]': { textContent: '4 albums · Progressive Rock' },
    }[selector] || null),
  };
  const name = { textContent: 'The Alan Parsons Project', scrollWidth: 220, clientWidth: 260 };

  context.syncGalleryBarNameFit(bar, name);
  assert.equal(classes.has('is-controls-below'), false);

  bar.clientWidth = 520;
  name.clientWidth = 180;
  context.syncGalleryBarNameFit(bar, name);
  assert.equal(classes.has('is-controls-below'), true,
    'opening Artist Tree must invalidate fit even when the browser viewport did not resize');
  assert.match(
    galleryMainInteractionsSource,
    /addEventListener\('album-haven:artist-tree-settled', updateGalleryMainChrome\)/,
    'the fit must be recomputed after the Artist Tree width transition settles',
  );
});

test('GalleryBar shows no genre pill or text for an artist with no genre and never leaks metadata into family contexts', () => {
  const context = loadRuntime();
  const buildGalleryBarHtml = requireContract(context, 'buildGalleryBarHtml');
  // No genre, or the placeholder for none, shows no pill.
  for (const genres of [['Genre unavailable'], [], null, ['', '  ']]) {
    const noGenre = buildGalleryBarHtml({
      contextKind: 'single-artist', artist: 'Unknown Artist', albumCount: 1,
      artist_musicbrainz: { country: 'Finland', genres },
    });
    assert.doesNotMatch(noGenre, /ui-metadata-pill--genre|Genre unavailable|unavailable/i, JSON.stringify(genres));
    assert.match(noGenre, /ui-metadata-pill--country">Finland</, 'the country pill still shows');
  }
  const withGenre = context.galleryArtistGenrePillsHtml({ genres: ['Genre unavailable', 'power metal'] }).join('');
  assert.equal(withGenre, '<span class="ui-metadata-pill ui-metadata-pill--gold ui-metadata-pill--genre">power metal</span>');

  const family = buildGalleryBarHtml({
    contextKind: 'family', primaryArtist: 'Kipelov', artistCount: 2, albumCount: 6,
    artist_musicbrainz: { country: 'Russia', genres: ['Heavy Metal'] },
  });
  assert.doesNotMatch(family, /ui-metadata-pill|Russia|Heavy Metal|Genre unavailable/i);

  const familyHeader = requireContract(context, 'buildFamilyArtistHeaderHtml')({
    artist: 'Kipelov', albumCount: 4,
    artist_musicbrainz: { country: 'Russia', genres: ['Heavy Metal'] },
  });
  const separator = requireContract(context, 'buildGalleryDividerHtml')({
    label: 'Family', albumCount: 2,
    artist_musicbrainz: { country: 'Russia', genres: ['Heavy Metal'] },
  });
  assert.doesNotMatch(familyHeader, /ui-metadata-pill|Russia|Heavy Metal|Genre unavailable/i);
  assert.doesNotMatch(separator, /ui-metadata-pill|Russia|Heavy Metal|Genre unavailable/i);
});

test('stored artist metadata survives the existing sticky-context projection into current owners', () => {
  const projection = { country: 'Russia', genres: ['Heavy Metal', 'Power Metal'] };
  const context = loadRuntime({
    virtualGrid: {
      sectionHeaderHeight: 52,
      sections: [{
        kind: 'artist', top: 200,
        group: { artist: 'Kipelov', albums: [{}, {}], artist_musicbrainz: projection },
      }],
    },
    document: {
      getElementById: () => ({ scrollTop: 260, getBoundingClientRect: () => ({ top: 100 }) }),
      querySelectorAll: () => [],
    },
  });

  const sections = plain(context.getGalleryMainContextSections());
  assert.deepEqual(sections[0].artist_musicbrainz, projection);
  const sticky = plain(context.resolveGalleryBarContext({
    scrollTop: 260,
    artistCount: 1,
    albumCount: 2,
    groups: sections,
  }));
  assert.deepEqual(sticky.artist_musicbrainz, projection);
  assert.equal(sticky.artist, 'Kipelov');

  assert.match(galleryMainInteractionsSource, /data-gallery-context-metadata/);
  assert.match(galleryMainInteractionsSource, /buildGalleryArtistMetadataHtml\s*\(/);
  assert.match(galleryMainInteractionsSource, /buildGalleryArtistSummaryHtml\s*\(/);
  assert.equal((galleryBarTemplateSource.match(/data-gallery-context-metadata/g) || []).length, 1,
    'the shared GalleryBar macro keeps one metadata slot for the gallery context');
  assert.match(galleryBarTemplateSource, /gallery-bar__title[\s\S]*data-gallery-context-name[\s\S]*data-gallery-context-metadata[\s\S]*data-gallery-context-artist-divider[\s\S]*<\/div><span class="gallery-bar__artist-mobile-summary" data-gallery-context-mobile-summary hidden><\/span><span class="gallery-bar__summary"/,
    'the server template keeps artist metadata beside the name and information action');
  assert.match(indexTemplateSource, /gallery_bar\([^)]*gallery_context=true/);
});

test('the existing delegated Gallery handler opens the exact artist problem occurrence', () => {
  assert.match(
    bootstrapGalleryEventHandlersSource,
    /closest\(['"]\[data-open-musicbrainz-artist-problem\]['"]\)/,
  );
  assert.match(
    bootstrapGalleryEventHandlersSource,
    /openMusicBrainzArtistProblem\s*\([^)]*(?:dataset\.openMusicbrainzArtistProblem|getAttribute\(['"]data-open-musicbrainz-artist-problem['"]\))[^)]*\)/,
  );
  assert.doesNotMatch(
    bootstrapGalleryEventHandlersSource,
    /data-open-musicbrainz-artist-problem[\s\S]{0,300}openProblematicFiles\s*\(\s*\)/,
    'activation must carry the occurrence identity rather than opening a generic list',
  );
});

test('the retired inline Artist Family surface is removed while GalleryBar owns the only panel', () => {
  assert.doesNotMatch(indexTemplateSource, /id="related-box"/);
  assert.doesNotMatch(indexTemplateSource, /id="related-list"/);
  assert.doesNotMatch(indexTemplateSource, /id="related-toggle"/);
  assert.match(indexTemplateSource, /id="artist-family-panel"/);
});

test('Combine similar artists sits in its own row directly below the Artist Family header', () => {
  const context = loadRuntime();
  const buildArtistFamilyPanelHtml = requireContract(context, 'buildArtistFamilyPanelHtml');
  const panel = buildArtistFamilyPanelHtml({ title: 'Artist Family', bodyHtml: '<p>Artists</p>' });
  const headerEnd = panel.indexOf('</header>');
  const combineRow = panel.indexOf('artist-family-panel__combine-row');
  const combineSwitch = panel.indexOf('data-toggle-combine-similar-artists="1"');
  const body = panel.indexOf('artist-family-panel__body');

  assert.ok(headerEnd >= 0 && headerEnd < combineRow);
  assert.ok(combineRow <= combineSwitch && combineSwitch < body);
  assert.doesNotMatch(panel.slice(0, headerEnd), /data-toggle-combine-similar-artists/);

  const livePanel = indexTemplateSource.slice(
    indexTemplateSource.indexOf('<aside class="artist-family-panel"'),
    indexTemplateSource.indexOf('<aside class="artist-info-overlay"'),
  );
  const liveHeaderEnd = livePanel.indexOf('</header>');
  const liveCombineRow = livePanel.indexOf('artist-family-panel__combine-row');
  assert.ok(liveHeaderEnd >= 0 && liveHeaderEnd < liveCombineRow);
  assert.doesNotMatch(livePanel.slice(0, liveHeaderEnd), /data-toggle-combine-similar-artists/);
  assert.match(triggerAnchorCssSource, /:is\([^}]*\.artist-family-panel__combine-row \.gallery-switch[^}]*\)\s*\{[^}]*transition:\s*background-color 150ms ease/);
  assert.match(triggerAnchorCssSource, /\.artist-family-panel__combine-row \.gallery-switch, \.ui-filter-pill\):hover[^{}]*\{\s*background: var\(--dropdown-item-hover-background/);
  assert.doesNotMatch(triggerAnchorCssSource, /\.artist-family-panel__combine-row \.gallery-switch:hover[^{}]*\{\s*background: transparent/);
  assert.match(triggerAnchorCssSource, /\.artist-family-panel__combine-row \.gallery-switch:active[^}]*\{[^}]*background:\s*var\(--dropdown-item-hover-background[^}]*border-color:\s*transparent/);
  assert.match(triggerAnchorCssSource, /\.artist-family-panel__combine-row \.gallery-switch:hover:not\(:disabled\):not\(\[aria-disabled="true"\]\),\s*:root \.artist-family-panel__combine-row \.gallery-switch:active/);
  assert.match(triggerAnchorCssSource, /\):hover:not\(:where\(\.gallery-switch\)\):not\(:disabled\):not\(\[aria-disabled="true"\]\)\s*\{\s*background: var\(--dropdown-item-hover-background/);
  assert.match(galleryMainCssSource, /\.gallery-switch, \.gallery-type-choice, \.gallery-menu-action[^}]*background:\s*transparent/);
  assert.match(galleryMainCssSource, /\.gallery-switch\[hidden\], \.gallery-menu-action\[hidden\]\s*\{\s*display:\s*none;/,
    'hidden Album Types actions stay out of layout despite their shared flex display');
});

test('Artist Family pills disable native dragging while the primary artist stays separated', () => {
  const state = {
    view: {
      selected_artist: 'Neal Morse',
      primary_artist_groups: [{ artist: 'Neal Morse', albums: [{}] }],
      family_artist_groups: [
        { artist: 'Cosmic Cathedral', albums: [{}] },
        { artist: 'The Neal Morse Band', albums: [{}] },
      ],
    },
    gallery: { mainState: createStateForContract() },
  };
  const context = loadRuntime({ state });
  const buildGalleryFamilyPanelBody = requireContract(context, 'buildGalleryFamilyPanelBody');
  const reorderGalleryFamilyArtists = requireContract(context, 'reorderGalleryFamilyArtists');
  const markup = buildGalleryFamilyPanelBody();

  assert.match(markup, /is-primary[^>]*draggable="false"/);
  assert.match(markup, /data-gallery-family-artist="Cosmic Cathedral"[^>]*draggable="false"/);
  const primaryIndex = markup.indexOf('data-gallery-family-artist="Neal Morse"');
  const dividerIndex = markup.indexOf('artist-family-panel__primary-divider');
  const relatedIndex = markup.indexOf('data-gallery-family-artist="Cosmic Cathedral"');
  assert.ok(primaryIndex >= 0 && primaryIndex < dividerIndex && dividerIndex < relatedIndex);
  assert.match(
    galleryMainCssSource,
    /\.artist-family-panel__primary-divider\s*\{[^}]*width:\s*100%[^}]*margin:/,
  );
  assert.deepEqual(
    plain(reorderGalleryFamilyArtists(['Cosmic Cathedral', 'The Neal Morse Band'], 'The Neal Morse Band', 'Cosmic Cathedral')),
    ['The Neal Morse Band', 'Cosmic Cathedral'],
  );
});

test('the Artist Family panel says why each artist is listed and lists those not in the library after the pills', () => {
  const card = { key: 'k', name: 'Ada Birk', reasons: ['Member from the start, 1980–1989'], missing: [], source: 'musicbrainz',
    musicbrainz_url: null, discogs_url: null, in_library: true, artists: ['Ada Birk'] };
  const context = loadRuntime({
    buildUtilitySectionHeading: title => `<h4>${title}</h4>`,
    state: {
      view: {
        selected_artist: 'Velnar',
        primary_artist_groups: [{ artist: 'Velnar', albums: [{}] }],
        family_artist_groups: [{ artist: 'Ada Birk', albums: [{}] }],
        artist_family: { artist: 'Velnar', pending: false, cut: false, cards: [card,
          { ...card, key: 'k2', name: 'Bo Falk', reasons: ['Current member'], in_library: false, artists: [] }] },
      },
      gallery: { mainState: createStateForContract() },
    },
  });
  const markup = context.buildGalleryFamilyPanelBody();
  const primary = markup.slice(0, markup.indexOf('</button>'));
  assert.match(primary, /data-gallery-family-artist="Velnar"/);
  assert.doesNotMatch(primary, /__detail/, 'the artist itself needs no reason');
  assert.match(markup, /data-gallery-family-artist="Ada Birk"[\s\S]*Member from the start, 1980–1989[\s\S]*<h4>Not in your library<\/h4>[\s\S]*Bo Falk/);
  assert.equal(markup.match(/data-gallery-family-artist=/g).length, 2, 'only local artists can be selected');
});

test('the Artist Family panel of a person the library has no artist of has no row for the person', () => {
  const band = { key: 'k', name: 'Velnar', reasons: ['Member'], missing: [], source: 'musicbrainz',
    musicbrainz_url: null, discogs_url: null, in_library: true, artists: ['Velnar'] };
  const view = person => ({ selected_artist: 'Bo Falk', related_artists: ['Velnar'], primary_artist_groups: [],
    family_artist_groups: [{ artist: 'Velnar', albums: [{}] }],
    artist_family: { artist: 'Bo Falk', pending: false, cut: false, person, cards: [band] } });
  const rows = person => {
    const context = loadRuntime({ state: { view: view(person), gallery: { mainState: createStateForContract() } } });
    const markup = context.buildGalleryFamilyPanelBody();
    return { names: [...markup.matchAll(/data-gallery-family-artist="([^"]*)"/g)].map(match => match[1]),
      divided: markup.includes('artist-family-panel__primary-divider') };
  };
  assert.deepEqual(rows(true), { names: ['Velnar'], divided: false });
  assert.deepEqual(rows(false).names, ['Bo Falk', 'Velnar'], 'an artist of the library keeps the row, albums in this view or not');
});

function createStateForContract() {
  return {
    sources: { main_library: true, new_arrivals: true, hoard: true },
    hiddenAlbumTypes: [],
    view: 'cards',
    familyArtists: [],
  };
}

test('a newly selected artist disables stale Loose Tracks on first paint until its zero count settles', () => {
  let opened = 0;
  const button = {
    dataset: {},
    disabled: false,
    setAttribute(name, value) { this[name] = value; },
    getAttribute(name) { return this[name]; },
  };
  const context = loadRuntime({
    state: {
      view: {
        selected_artist: 'Previous Artist',
        query: '',
        non_album_track_count: 2,
        non_album_track_count_scope: 'previous-artist',
      },
      ui: { pendingSidebarSelectedArtist: 'Начало Века' },
    },
    window: {},
    document: {
      querySelectorAll: selector => selector === '[data-open-non-album-tracks]' ? [button] : [],
      querySelector: () => null,
      getElementById: () => null,
    },
    getVisibleNonAlbumTracks: () => [{ title: 'Stale track' }],
    hydrateArtistNonAlbumAvailability: () => new Promise(() => {}),
    hasHydratedArtistNonAlbumAvailability: () => true,
    openNonAlbumModal: () => { opened += 1; },
  });
  context.ensureGalleryMainState = () => ({ sources: {} });

  context.updateGalleryMainControls();
  assert.equal(button.disabled, true, 'the first pending-artist paint must not inherit the previous artist count');
  context.handleGalleryMainClick({
    target: { closest: selector => selector === '[data-open-non-album-tracks]' ? button : null },
    preventDefault() {},
  });
  assert.equal(opened, 0, 'a fast click cannot open the stale Loose Tracks collection');

  context.state.view = {
    selected_artist: 'Начало Века',
    query: '',
    non_album_track_count: 0,
    non_album_track_count_scope: 'new-artist',
  };
  context.state.ui.pendingSidebarSelectedArtist = '';
  context.updateGalleryMainControls();
  assert.equal(button.disabled, true, 'the authoritative empty result stays disabled');
});

test('an enabled Loose Tracks click whose count is for an older inventory revision reads it again and opens', async () => {
  // FTC-NON-ALBUM-013 (step 2): a save moved the inventory revision after the count was answered, so the count's
  // scope no longer matched and the click was ignored while the item looked enabled.
  const opened = [];
  let reads = 0;
  const button = { dataset: {}, disabled: false, getAttribute(name) { return this[name]; } };
  const context = loadRuntime({
    state: { view: { selected_artist: 'E2E Rarity Artist', query: '', non_album_track_count: 1,
      non_album_track_count_scope: '/library/loose-tracks?artist=E2E+Rarity+Artist&inventory_revision=1' } },
    window: {},
    document: { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null },
    // The page now knows revision 2: the answer it holds is for revision 1.
    hasHydratedArtistNonAlbumAvailability: () => false,
    hydrateArtistNonAlbumAvailability: async () => {
      reads += 1;
      context.state.view.non_album_track_count = 1;
      return 1;
    },
    openNonAlbumModal: (options) => opened.push(options),
  });
  context.handleGalleryMainClick({
    target: { closest: selector => selector === '[data-open-non-album-tracks]' ? button : null },
    preventDefault() {},
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(reads, 1, 'the count is read again for the current revision');
  assert.equal(opened.length, 1, 'the click opens Loose Tracks');
  assert.equal(opened[0].libraryWide, false);

  // The re-read finds no loose track (another save moved it): nothing opens and the item is repainted.
  let repainted = 0;
  context.hydrateArtistNonAlbumAvailability = async () => 0;
  context.updateGalleryMainControls = () => { repainted += 1; };
  context.handleGalleryMainClick({
    target: { closest: selector => selector === '[data-open-non-album-tracks]' ? button : null },
    preventDefault() {},
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(opened.length, 1);
  assert.equal(repainted, 1, 'an empty answer disables the item instead of leaving it enabled');
});

test('artist non-album tracks stay disabled until the family count is known', () => {
  const requested = [];
  let opened = 0;
  const button = { dataset: {}, disabled: true, setAttribute(name, value) { this[name] = value; } };
  const context = loadRuntime({
    state: { view: { selected_artist: 'Agalloch', non_album_tracks_deferred: true } },
    window: {},
    document: {
      querySelectorAll: selector => selector === '[data-open-non-album-tracks]' ? [button] : [],
      querySelector: () => null,
      getElementById: () => null,
    },
    getVisibleNonAlbumTracks: () => [],
    hydrateArtistNonAlbumAvailability: () => { requested.push('availability'); return new Promise(() => {}); },
    hydrateDeferredNonAlbumTracks: options => { requested.push(options); return new Promise(() => {}); },
    hasHydratedArtistNonAlbumAvailability: () => Boolean(context.state.view.non_album_track_count_scope),
    openNonAlbumModal: () => { opened += 1; },
  });
  context.ensureGalleryMainState = () => ({ sources: {} });
  context.updateGalleryMainControls();
  assert.deepEqual(requested, ['availability']);
  assert.equal(button.disabled, true);
  assert.equal(button['aria-disabled'], 'true');
  context.state.view.non_album_track_count = 1;
  context.state.view.non_album_track_count_scope = 'artist-family:agalloch';
  context.updateGalleryMainControls();
  assert.equal(button.disabled, false);
  assert.equal(button['aria-disabled'], 'false');
  context.state.view.non_album_track_count = 0;
  context.updateGalleryMainControls();
  assert.equal(button.disabled, true, 'a confirmed empty artist collection is disabled');
  context.state.view = {
    query: 'Release',
    selected_artist: 'Agalloch',
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  context.hasNonAlbumSearchMatches = () => true;
  context.updateGalleryMainControls();
  assert.equal(requested.at(-2), 'availability', 'search still requests the selected artist availability');
  assert.equal(requested.at(-1).libraryWide, true, 'search also keeps its library-wide match probe');
  assert.equal(button.disabled, true, 'artist-scoped search stays disabled until its family count settles');
  assert.equal(button.dataset.searchMatch, 'false', 'every artist loose track is already in artist scope');
  context.handleGalleryMainClick({
    target: { closest: selector => (selector === '[data-open-non-album-tracks]' ? button : null) },
    preventDefault() {},
  });
  assert.equal(opened, 0, 'clicking the pending artist-scoped action cannot open an empty page');
  context.state.view = {
    ...context.state.view,
    selected_artist: 'ДДТ',
    non_album_track_count: 3,
    non_album_track_count_scope: 'artist-family:ддт',
  };
  context.updateGalleryMainControls();
  assert.equal(button.disabled, false, 'ДДТ enables as soon as its positive artist count settles');
  assert.equal(button.dataset.searchMatch, 'false');
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Начало Века',
    non_album_track_count: 0,
    non_album_track_count_scope: 'artist-family:начало-века',
  };
  context.updateGalleryMainControls();
  assert.equal(button.disabled, true, 'Начало Века remains disabled after its confirmed zero count');
  button.dataset.libraryWide = '1';
  context.hasHydratedLibraryNonAlbumTracks = () => false;
  context.updateGalleryMainControls();
  assert.equal(button.disabled, false, 'artist-only hydration cannot disable library-wide browsing');
  assert.equal(button.dataset.searchMatch, 'true', 'library-wide Loose Tracks keeps its meaningful match dot');
  context.hasHydratedLibraryNonAlbumTracks = () => true;
  context.updateGalleryMainControls();
  assert.equal(button.disabled, false, 'library-wide Loose Tracks is a navigation destination and stays pressable when empty');
  button.dataset.libraryWide = '';
  context.state.view = { query: 'Bright Eyes', selected_artist: '', non_album_tracks_deferred: true };
  context.hasNonAlbumSearchMatches = () => false;
  context.updateGalleryMainControls();
  assert.equal(requested.at(-1).libraryWide, true, 'search checks library-wide loose tracks without opening the menu');
  assert.equal(button.hidden, true, 'Album Types does not show an artist-only action in full Gallery');
  assert.equal(button.disabled, true);
  context.hasNonAlbumSearchMatches = () => true;
  context.updateGalleryMainControls();
  assert.equal(button.hidden, true, 'library-wide search matches do not turn the artist-only action into navigation');
});

test('a stale enabled artist Loose Tracks button cannot open an empty new artist scope', () => {
  let opened = 0;
  const button = {
    dataset: { libraryWide: '' },
    disabled: false,
    getAttribute: () => 'false',
  };
  const context = loadRuntime({
    state: { view: { selected_artist: 'Начало Века', query: '', non_album_track_count: 0 }, ui: {} },
    openNonAlbumModal: () => { opened += 1; },
    hasHydratedArtistNonAlbumAvailability: () => true,
  });
  context.handleGalleryMainClick({
    target: { closest: selector => selector === '[data-open-non-album-tracks]' ? button : null },
    preventDefault() {},
  });
  assert.equal(opened, 0);
});

test('the Custom Collections mode buttons (where Loose Tracks lives) show the search dot like the desktop button', () => {
  const tab = { dataset: {}, setAttribute(name, value) { this[name] = value; } };
  const context = loadRuntime({
    state: { view: { query: 'Dragonland', selected_artist: '' } },
    window: {},
    document: {
      querySelectorAll: selector => (
        selector === ':is(.library-navigation-mode-action, .shell-navigation-compact-action)[data-library-navigation-mode="custom-collections"]' ? [tab] : []
      ),
      querySelector: () => null,
      getElementById: () => null,
    },
    getVisibleNonAlbumTracks: () => [],
  });
  context.ensureGalleryMainState = () => ({ sources: {} });
  context.hasNonAlbumSearchMatches = options => options.libraryWide === true;
  context.updateGalleryMainControls();
  assert.equal(tab.dataset.searchMatch, 'true');
  context.hasNonAlbumSearchMatches = () => false;
  context.updateGalleryMainControls();
  assert.equal(tab.dataset.searchMatch, 'false');
});

// Owner 2026-12-11: the Artists tree buttons carry the same search dot while the search's artist tree has results.
test('the Artists tree buttons show the search dot only while the search answer lists artists', () => {
  const buttons = [
    { dataset: {}, setAttribute(name, value) { this[name] = value; } },
    { dataset: {}, setAttribute(name, value) { this[name] = value; } },
  ];
  const view = { query: 'Rarity', selected_artist: 'E2E Rarity Artist', artists_sidebar: [{ name: 'E2E Rarity Artist' }] };
  const context = loadRuntime({
    state: { view, ui: {} },
    window: {},
    document: {
      querySelectorAll: selector => (selector === '[data-library-navigation-mode="artists"]' ? buttons : []),
      querySelector: () => null,
      getElementById: () => null,
    },
    getVisibleNonAlbumTracks: () => [],
  });
  context.ensureGalleryMainState = () => ({ sources: {} });
  context.hasNonAlbumSearchMatches = () => false;
  const shown = () => buttons.map(button => [button.dataset.searchMatch, button['aria-description']]);

  context.updateGalleryMainControls();
  assert.deepEqual(shown(), Array(2).fill(['true', 'Contains artists matching your search']));
  view.artists_sidebar = [];
  context.updateGalleryMainControls();
  assert.deepEqual(shown(), Array(2).fill(['false', '']), 'a search with no artist results shows no dot');
  Object.assign(view, { query: '', artists_sidebar: [{ name: 'E2E Rarity Artist' }] });
  context.updateGalleryMainControls();
  assert.deepEqual(shown(), Array(2).fill(['false', '']), 'the full tree without a search shows no dot');
});

test('a search matching loose tracks opens the auto-hidden desktop side bar once; gallery-only matches leave it hidden', () => {
  const rail = { classList: { contains: name => name === 'is-library-mode-rail-hidden' } };
  const reveals = [];
  const context = loadRuntime({
    state: { view: { query: 'Dragonland', selected_artist: '' } },
    window: {},
    document: {
      querySelectorAll: () => [],
      querySelector: () => null,
      getElementById: id => (id === 'shell-navigation-rail' ? rail : null),
    },
    getVisibleNonAlbumTracks: () => [],
  });
  context.ensureGalleryMainState = () => ({ sources: {} });
  context.isArtistsDrawerMobileViewport = () => false;
  context.setDesktopLibraryModeRailVisibleAndRefit = visible => reveals.push(visible);
  context.hasNonAlbumSearchMatches = () => false;
  context.updateGalleryMainControls();
  assert.deepEqual(reveals, []);
  context.hasNonAlbumSearchMatches = () => true;
  context.updateGalleryMainControls();
  context.updateGalleryMainControls();
  assert.deepEqual(reveals, [true]);
  context.state.view.query = 'Other';
  context.isArtistsDrawerMobileViewport = () => true;
  context.updateGalleryMainControls();
  assert.deepEqual(reveals, [true]);
});

test('a search with an artist selected loads that artist\'s loose tracks only once its menu is open', () => {
  const requested = [];
  const menu = { hidden: true };
  const context = loadRuntime({
    state: { view: { query: 'Release', selected_artist: 'Agalloch', non_album_tracks_deferred: true } },
    window: {},
    document: {
      querySelectorAll: () => [],
      querySelector: () => null,
      getElementById: id => (id === 'gallery-album-types-menu' ? menu : null),
    },
    hydrateArtistNonAlbumAvailability: () => { requested.push('availability'); return new Promise(() => {}); },
    hydrateDeferredNonAlbumTracks: options => { requested.push(options.libraryWide); return new Promise(() => {}); },
  });
  const hydrate = requireContract(context, 'hydrateDeferredNonAlbumTracksForAlbumTypes');
  hydrate();
  assert.deepEqual(requested, ['availability', true],
    'a closed menu requests artist availability and keeps the search to its library-wide probe');
  menu.hidden = false;
  hydrate();
  assert.deepEqual(requested, ['availability', true, 'availability', true, false],
    'the open menu also resolves the artist\'s full collection');
});

test('the live Album types menu starts with unavailable loose tracks disabled', () => {
  assert.match(
    indexTemplateSource,
    /\[\('studio', 'Studio'\), \('ep', 'EP'\), \('live', 'Live'\), \('demo', 'Demo'\), \('compilation', 'Compilation'\), \('single', 'Single'\)\]/,
  );
  assert.match(
    indexTemplateSource,
    /data-gallery-album-type="\{\{ value \}\}"[^>]*aria-pressed="true" disabled aria-disabled="true"/,
  );
  assert.match(
    indexTemplateSource,
    /\{% endfor %\}[\s\S]*?<div class="gallery-menu-group">[\s\S]*?data-gallery-featured-on="1"[^>]*aria-pressed="true"[\s\S]*?<div class="gallery-menu-group">[\s\S]*?data-open-non-album-tracks="1"/,
  );
  assert.match(
    indexTemplateSource,
    /data-open-non-album-tracks="1"[^>]*disabled[^>]*aria-disabled="true"/,
  );
  assert.match(
    galleryMainInteractionsSource,
    /const artistFamily = !libraryWide && selectedArtist[\s\S]*?const familyCountReady = artistFamily[\s\S]*?hasHydratedArtistNonAlbumAvailability\(\);[\s\S]*?Number\(state\.view\.non_album_track_count\) > 0/,
  );
  assert.match(
    galleryMainInteractionsSource,
    /typeAnchor[\s\S]*?openGalleryMainSurface\('album-types'[\s\S]*?hydrateDeferredNonAlbumTracksForAlbumTypes\(\)/,
  );
  assert.match(
    galleryMainCssSource,
    /\.gallery-menu-action:is\(:disabled, \[aria-disabled="true"\]\)[^}]*opacity:\s*\.55[^}]*cursor:\s*not-allowed/,
  );
  const context = loadRuntime();
  const hasGalleryNonAlbumTracks = requireContract(context, 'hasGalleryNonAlbumTracks');
  assert.equal(hasGalleryNonAlbumTracks({ non_album_tracks: [] }), false);
  assert.equal(hasGalleryNonAlbumTracks({ non_album_tracks: [{ title: 'Loose' }] }), true);
  assert.equal(hasGalleryNonAlbumTracks({ non_album_tracks: [], non_album_tracks_deferred: true }), false);
});

test('artist info triggers use a larger plain information glyph with neutral envelope styling', () => {
  const context = loadRuntime();
  const buildFamilyArtistHeaderHtml = requireContract(context, 'buildFamilyArtistHeaderHtml');
  const markup = buildFamilyArtistHeaderHtml({ artist: 'Neal Morse', albumCount: 2 });
  // The shared icon set draws the "i", so the first layout needs no named font family.
  assert.match(markup, /<svg class="ui-icon gallery-info-button__glyph ui-icon--info"/);
  assert.doesNotMatch(markup, /ⓘ/);
  assert.match(galleryMainCssSource, /\.artist-info-overlay\s*\{[^}]*background:\s*var\(--panel\);[^}]*color:\s*var\(--text\);/);
  assert.match(galleryMainCssSource, /\.artist-info-overlay__full-page\s*\{[^}]*color:\s*var\(--appearance-accent,/);
  assert.match(galleryMainCssSource, /\.artist-info-overlay__image\s*\{[^}]*background:\s*var\(--panel-2,/);
  assert.match(galleryMainCssSource, /\.gallery-info-button\s*\{[^}]*width:\s*30px[^}]*height:\s*30px[^}]*border-radius:\s*6px/);
  assert.doesNotMatch(galleryMainCssSource, /\.artist-info-overlay::(?:before|after)/,
    'artist info uses the shared trigger-anchor connector instead of a second outline painter');
  assert.match(triggerAnchorCssSource, /:root \.trigger-anchor-open::after/);
  assert.match(triggerAnchorCssSource, /:root \.trigger-anchor-surface::after/);
  const artistInfoBodyRules = [...galleryMainCssSource.matchAll(/\.artist-info-overlay__body\s*\{([^}]*)\}/g)];
  assert.match(artistInfoBodyRules.at(-1)[1], /var\(--artist-info-body-max-height,/);
  assert.doesNotMatch(galleryMainCssSource, /\.artist-family-panel::(?:before|after)/,
    'Artist Family uses the shared trigger-anchor connector');
});

test('view navigation closes the drawer controller as well as clearing its rendered family', () => {
  const renderRelatedBody = coreStateAndHelpersSource.match(/function renderRelated\(\) \{[\s\S]*?\n\}/)?.[0] || '';
  assert.match(renderRelatedBody, /galleryMainSurfaceController\?\.isOpen\?\.\('artist-family'\)/);
  assert.match(renderRelatedBody, /closeGalleryMainSurface\(false\)/);
  assert.match(renderRelatedBody, /galleryPanel\.hidden = true/);
});

function familyRefreshRuntime() {
  const classes = new Set();
  const attributes = new Map();
  let focusCount = 0;
  const trigger = { hidden: false, setAttribute(name, value) { attributes.set(name, value); },
    focus() { focusCount += 1; } };
  const panel = { hidden: true, matches: () => false, setAttribute() {},
    classList: { add: name => classes.add(name), remove: name => classes.delete(name) } };
  const body = { innerHTML: '<button>Northlight</button>', dataset: { galleryRenderSignature: 'retained' } };
  const state = { view: { selected_artist: 'Northlight', query: 'Northlight', gallery_scope: 'all' }, ui: {} };
  const context = loadRuntime({ state, window: {}, document: {
    getElementById: () => null,
    querySelector: selector => ({
      '[data-artist-family-panel]': panel,
      '[data-gallery-bar-action="artist-family"]': trigger,
      '[data-gallery-family-panel-body]': body,
    })[selector] || null,
  } });
  context.focusGalleryMainSurface = () => {};
  vm.runInContext(coreStateAndHelpersSource.match(/function renderRelated\(\) \{[\s\S]*?\n\}/)[0], context);
  context.openGalleryMainSurface('artist-family', trigger, panel);
  return { context, state, panel, body, attributes, classes, focusCount: () => focusCount };
}

test('same-artist hydration preserves the open Family panel, its contents and focus', () => {
  const run = familyRefreshRuntime();
  run.state.view = { ...run.state.view, album_count: 4, related_artists: ['Northlight', 'Northlight Ensemble'] };
  run.context.renderRelated();
  assert.equal(run.panel.hidden, false);
  assert.equal(run.classes.has('is-open'), true);
  assert.equal(run.attributes.get('aria-expanded'), 'true');
  assert.equal(run.body.innerHTML, '<button>Northlight</button>');
  assert.equal(run.body.dataset.galleryRenderSignature, 'retained');
  assert.equal(run.focusCount(), 0);
  assert.equal(vm.runInContext('galleryMainSurfaceController.isOpen("artist-family")', run.context), true);
});

for (const change of [
  { selected_artist: 'Another Artist' }, { selected_artist: '' },
  { query: 'Other search' }, { gallery_scope: 'new_arrivals' },
]) {
  test(`Family panel closes on changed browse context ${JSON.stringify(change)}`, () => {
    const run = familyRefreshRuntime();
    Object.assign(run.state.view, change);
    run.context.renderRelated();
    assert.equal(run.panel.hidden, true);
    assert.equal(run.attributes.get('aria-expanded'), 'false');
    assert.equal(run.body.innerHTML, '');
    assert.equal(vm.runInContext('galleryMainSurfaceController.isOpen("artist-family")', run.context), false);
  });
}

test('pending artist navigation dismisses Family before the next payload arrives', () => {
  const run = familyRefreshRuntime();
  run.state.ui.pendingSidebarSelectedArtist = 'Another Artist';
  run.context.renderRelated();
  assert.equal(run.panel.hidden, true);
  assert.equal(run.body.innerHTML, '');
});

test('the collapsed Gallery view control hides the inactive icon instead of overlapping it', () => {
  const css = fs.readFileSync(path.join(runtimeRoot, '..', '..', 'css', 'unfolding-action-button.css'), 'utf8');
  for (const rule of ['flex: 0 0 0px', 'min-width: 0', 'overflow: hidden', 'visibility: hidden', 'pointer-events: none', 'outline: none !important', 'prefers-reduced-motion']) assert.ok(css.includes(rule));
 assert.doesNotMatch(css, /:is\(:hover, :focus-within\)[^{]*\{[^}]*outline:/);
 assert.doesNotMatch(css, /\.unfolding-action-button:focus-within\s*\{[^}]*outline:/);
 assert.match(css, /> \.unfolding-action-button__action:is\(:hover, :focus-visible\)\s*\{[^}]*color:\s*color-mix\(in srgb,[^}]*var\(--appearance-play, #4ade80\) 70%/s);
  assert.doesNotMatch(css, /border-left:/);
});

test('client Gallery state defaults to all sources, every album type, cards, and an unfiltered gallery', () => {
  const context = loadRuntime();
 const createGalleryMainState = requireContract(context, 'createGalleryMainState');
 assert.deepEqual(plain(createGalleryMainState()), {
    sources: { main_library: true, new_arrivals: true, hoard: true },
    hiddenAlbumTypes: [],
    showFeaturedOn: true,
    splitAlbums: 'show',
    view: 'cards',
    familyArtists: [],
  });
});

test('the types turned off are the state\'s own copy', () => {
  const context = loadRuntime();
  const hiddenAlbumTypes = ['live'];
  const created = requireContract(context, 'createGalleryMainState')({ hiddenAlbumTypes });
  assert.deepEqual(plain(created.hiddenAlbumTypes), ['live']);
  assert.notEqual(created.hiddenAlbumTypes, hiddenAlbumTypes);
});

test('new primary artist navigation resets filters while preserving the display preference', () => {
  const context = loadRuntime();
  const resetGalleryMainStateForPrimaryArtist = requireContract(context, 'resetGalleryMainStateForPrimaryArtist');
  const reset = resetGalleryMainStateForPrimaryArtist({
    sources: { main_library: false, new_arrivals: true, hoard: false },
    hiddenAlbumTypes: ['compilation'],
    view: 'covers',
    familyArtists: ['Neal Morse'],
    familySelectionExplicit: true,
  });

  assert.deepEqual(plain(reset), {
    sources: { main_library: true, new_arrivals: true, hoard: true },
    hiddenAlbumTypes: [],
    showFeaturedOn: true,
    splitAlbums: 'show',
    view: 'covers',
    familyArtists: [],
  });
});

test('source, featured relationship, album type, view, and family transitions retain durable values', () => {
  const context = loadRuntime();
  const createGalleryMainState = requireContract(context, 'createGalleryMainState');
  const reduceGalleryMainState = requireContract(context, 'reduceGalleryMainState');
  let state = createGalleryMainState();
  state = reduceGalleryMainState(state, { type: 'toggle-source', source: 'hoard' });
  state = reduceGalleryMainState(state, { type: 'toggle-featured-on' });
  state = reduceGalleryMainState(state, { type: 'toggle-album-type', albumType: 'compilation' });
  state = reduceGalleryMainState(state, { type: 'set-view', view: 'covers' });
  state = reduceGalleryMainState(state, { type: 'toggle-family-artist', artist: 'Flying Colors' });
  assert.deepEqual(plain(state), {
    sources: { main_library: true, new_arrivals: true, hoard: false },
    hiddenAlbumTypes: ['compilation'],
    showFeaturedOn: false,
    splitAlbums: 'show',
    view: 'covers',
    familyArtists: ['Flying Colors'],
  });
  assert.equal(reduceGalleryMainState(state, { type: 'set-view', view: 'No info' }).view, 'covers');
  assert.equal(reduceGalleryMainState(state, { type: 'set-view', view: 'Cards' }).view, 'cards');
});

test('Featured On is a relationship facet conjunctive with source and release filtering', () => {
  const context = loadRuntime();
  const createGalleryMainState = requireContract(context, 'createGalleryMainState');
  const reduceGalleryMainState = requireContract(context, 'reduceGalleryMainState');
  const filterGalleryModel = requireContract(context, 'filterGalleryModel');
  const groups = [{
    artist: 'Guest Artist',
    albums: [
      { key: 'owned-main-studio', artist_relationship: 'owned', type_key: 'studio', source: 'main_library' },
      { key: 'featured-main-studio', artist_relationship: 'featured', type_key: 'studio', source: 'main_library' },
      { key: 'featured-hoard-studio', artist_relationship: 'featured', type_key: 'studio', source: 'hoard' },
      { key: 'featured-main-compilation', artist_relationship: 'featured', type_key: 'compilation', source: 'main_library', is_compilation: true },
    ],
  }];

  let filterState = createGalleryMainState({
    sources: { main_library: true, new_arrivals: false, hoard: false },
    hiddenAlbumTypes: ['compilation'],
  });
  assert.deepEqual(
    plain(filterGalleryModel({ groups, filterState })).groups[0].albums.map(album => album.key),
    ['owned-main-studio', 'featured-main-studio'],
  );

  filterState = reduceGalleryMainState(filterState, { type: 'toggle-featured-on' });
  assert.deepEqual(plain(filterGalleryModel({ groups, filterState })), {
    groups: [{ artist: 'Guest Artist', albums: [groups[0].albums[0]] }],
    totals: { artistCount: 1, albumCount: 1 },
  });
});

test('relationship and album type controls synchronize and dispatch', () => {
  const featuredAttributes = new Map();
  const featured = {
    dataset: { galleryFeaturedOn: '1' },
    setAttribute(name, value) { featuredAttributes.set(name, value); },
  };
  const splitAttributes = new Map();
  const split = {
    dataset: { gallerySplitAlbums: '1' },
    setAttribute(name, value) { splitAttributes.set(name, value); },
  };
  const releaseType = { dataset: { galleryAlbumType: 'studio' } };
  const state = { gallery: { mainState: {
    sources: { main_library: true, new_arrivals: true, hoard: true },
    hiddenAlbumTypes: [],
    showFeaturedOn: false,
    splitAlbums: 'show',
    view: 'cards',
    familyArtists: [],
  } }, view: {} };
  const actions = [];
  const context = loadRuntime({
    state,
    window: { innerWidth: 1440 },
    document: {
      querySelector: () => null,
      querySelectorAll: selector => ({
        '[data-gallery-featured-on]': [featured],
        '[data-gallery-split-albums]': [split],
      })[selector] || [],
    },
  });
  context.updateGalleryMainControls();
  assert.equal(featuredAttributes.get('aria-pressed'), 'false');
  assert.equal(splitAttributes.get('aria-valuenow'), '2');
  assert.equal(splitAttributes.get('aria-valuetext'), 'Show Split Albums');
  assert.equal(featured.disabled, false);

  context.transitionGalleryMain = action => actions.push(action);
  const prevented = [];
  context.handleGalleryMainClick({
    preventDefault: () => prevented.push(true),
    target: { closest: selector => selector === '[data-gallery-featured-on]' ? featured : null },
  });
  assert.deepEqual(plain(actions), [{ type: 'toggle-featured-on' }]);
  assert.equal(prevented.length, 1);

  context.handleGalleryMainClick({
    preventDefault: () => prevented.push(true),
    detail: 1,
    clientX: 0,
    target: { closest: selector => selector === '[data-gallery-split-albums]' ? split : null },
  });
  assert.deepEqual(plain(actions), [
    { type: 'toggle-featured-on' },
    { type: 'set-split-albums', mode: 'separate' },
  ]);
  assert.equal(prevented.length, 2);

  context.handleGalleryMainClick({
    preventDefault: () => prevented.push(true),
    target: { closest: selector => selector === '[data-gallery-album-type]' ? releaseType : null },
  });
  assert.deepEqual(plain(actions.at(-1)), { type: 'toggle-album-type', albumType: 'studio' });
});

test('all-artists Album Types action is inert while library-wide Loose Tracks navigation still opens', () => {
  const context = loadRuntime({
    state: { view: { selected_artist: '' }, ui: {} },
    window: { innerWidth: 1440 },
    document: { getElementById: () => null },
  });
  const button = {
    dataset: {},
    disabled: false,
    getAttribute: () => 'false',
  };
  let opened;
  context.openNonAlbumModal = options => { opened = options; };

  context.handleGalleryMainClick({
    preventDefault() {},
    target: {
      closest: selector => selector === '[data-open-non-album-tracks]' ? button : null,
    },
  });

  assert.equal(opened, undefined);

  button.dataset.libraryWide = '1';
  context.handleGalleryMainClick({
    preventDefault() {},
    target: {
      closest: selector => selector === '[data-open-non-album-tracks]' ? button : null,
    },
  });
  assert.deepEqual(plain(opened), { libraryWide: true });
});

test('the first Artist Family click deselects that artist from the default all-selected state', () => {
  const context = loadRuntime();
  const createGalleryMainState = requireContract(context, 'createGalleryMainState');
  const reduceGalleryMainState = requireContract(context, 'reduceGalleryMainState');
  const filterGalleryModel = requireContract(context, 'filterGalleryModel');
  const availableArtists = ['Neal Morse', 'Morse Portnoy George', 'Cosmic Cathedral'];

  let state = reduceGalleryMainState(createGalleryMainState(), {
    type: 'toggle-family-artist',
    artist: 'Morse Portnoy George',
    availableArtists,
  });
  assert.deepEqual(plain(state.familyArtists), ['Neal Morse', 'Cosmic Cathedral']);
  assert.equal(state.familySelectionExplicit, true);

  state = reduceGalleryMainState(state, {
    type: 'toggle-family-artist', artist: 'Neal Morse', availableArtists,
  });
  state = reduceGalleryMainState(state, {
    type: 'toggle-family-artist', artist: 'Cosmic Cathedral', availableArtists,
  });
  assert.deepEqual(plain(state.familyArtists), []);
  assert.equal(state.familySelectionExplicit, true);

  const filtered = filterGalleryModel({
    groups: availableArtists.map((artist) => ({ artist, albums: [{ key: artist }] })),
    filterState: state,
  });
  assert.deepEqual(plain(filtered.groups), []);
});

test('Artist Family panel counts remain based on the full family selection', () => {
  const state = {
    view: {
      selected_artist: 'Neal Morse',
      primary_artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'one' }, { key: 'two' }] }],
      family_artist_groups: [{ artist: 'Cosmic Cathedral', albums: [{ key: 'deep-water' }] }],
    },
    gallery: {
      mainState: {
        sources: { main_library: true, new_arrivals: true, hoard: true },
        hiddenAlbumTypes: [],
        view: 'cards',
        familyArtists: [],
        familySelectionExplicit: true,
      },
    },
  };
  const context = loadRuntime({ state });
  const getGalleryFamilyPanelModel = requireContract(context, 'getGalleryFamilyPanelModel');

  const model = plain(getGalleryFamilyPanelModel());

  assert.equal(model.totals.artistCount, 2);
  assert.equal(model.totals.albumCount, 3);
  assert.deepEqual(model.groups.map((group) => group.artist), ['Neal Morse', 'Cosmic Cathedral']);
});

test('Artist Family counts follow Sources but ignore Album type filtering', () => {
  const state = {
    view: {
      selected_artist: 'Neal Morse',
      primary_artist_groups: [{
        artist: 'Neal Morse',
        albums: [
          { key: 'studio-main', type_key: 'studio', source: 'main_library' },
          { key: 'comp-main', type_key: 'compilation', source: 'main_library' },
          { key: 'studio-hoard', type_key: 'studio', source: 'hoard' },
        ],
      }],
      family_artist_groups: [],
    },
    gallery: {
      mainState: {
        sources: { main_library: true, new_arrivals: false, hoard: false },
        hiddenAlbumTypes: ['compilation'],
        view: 'cards',
        familyArtists: [],
      },
    },
  };
  const context = loadRuntime({ state });
  const getFilteredGalleryMainModel = requireContract(context, 'getFilteredGalleryMainModel');
  const getGalleryFamilyPanelModel = requireContract(context, 'getGalleryFamilyPanelModel');

  assert.equal(getFilteredGalleryMainModel().totals.albumCount, 1);
  assert.equal(getGalleryFamilyPanelModel().totals.albumCount, 2);

  state.gallery.mainState.hiddenAlbumTypes = ['studio'];
  assert.equal(getFilteredGalleryMainModel().totals.albumCount, 1);
  assert.equal(getGalleryFamilyPanelModel().totals.albumCount, 2);

  state.gallery.mainState.sources = { main_library: false, new_arrivals: false, hoard: true };
  assert.equal(getGalleryFamilyPanelModel().totals.albumCount, 1);
});

test('Artist Family panel loads the complete known family even when the current gallery contains only Devin', () => {
  const state = {
    view: {
      selected_artist: 'Devin Townsend',
      related_artists: [
        'Casualties of Cool',
        'IR8',
        'Strapping Young Lad',
        'The Devin Townsend Band',
        'The Devin Townsend Project',
      ],
      primary_artist_groups: [{ artist: 'Devin Townsend', albums: [{ key: 'ocean-machine' }] }],
      family_artist_groups: [],
    },
    gallery: {
      mainState: {
        sources: { main_library: true, new_arrivals: true, hoard: true },
        hiddenAlbumTypes: [],
        view: 'cards',
        familyArtists: [],
      },
    },
  };
  const context = loadRuntime({
    state,
    getRelatedFilterCacheState: () => ({
      relatedFilterBaseArtist: 'Devin Townsend',
      relatedFilterBaseQuery: '',
      relatedFilterBasePrimaryGroups: [{ artist: 'Devin Townsend', albums: [{ key: 'ocean-machine' }] }],
      relatedFilterBaseFamilyGroups: [
        { artist: 'Casualties of Cool', albums: [{ key: 'casualties' }] },
        { artist: 'IR8', albums: [{ key: 'ir8' }] },
        { artist: 'Strapping Young Lad', albums: [{ key: 'city' }] },
        { artist: 'The Devin Townsend Band', albums: [{ key: 'accelerated' }] },
        { artist: 'The Devin Townsend Project', albums: [{ key: 'ki' }] },
      ],
    }),
  });
  const getGalleryFamilyPanelGroups = requireContract(context, 'getGalleryFamilyPanelGroups');
  const buildGalleryFamilyPanelBody = requireContract(context, 'buildGalleryFamilyPanelBody');

  assert.deepEqual(
    plain(getGalleryFamilyPanelGroups()).map((group) => group.artist),
    [
      'Devin Townsend',
      'Casualties of Cool',
      'IR8',
      'Strapping Young Lad',
      'The Devin Townsend Band',
      'The Devin Townsend Project',
    ],
  );
  const markup = buildGalleryFamilyPanelBody();
  assert.match(markup, /data-gallery-family-artist="Casualties of Cool"/);
  assert.match(markup, /data-gallery-family-artist="IR8"/);
  assert.match(markup, /data-gallery-family-artist="The Devin Townsend Project"/);
});

test('Artist Family resolves an IR8 member identity to its visible split-release group', () => {
  const splitGroup = {
    artist: 'IR8 / Sexoturica',
    artist_display: 'IR8 / Sexoturica',
    variation_names: ['IR8', 'IR8 / Sexoturica'],
    albums: [{ key: 'split-release', name: 'IR8 vs Sexoturica' }],
  };
  const state = {
    view: {
      selected_artist: 'Devin Townsend',
      related_artists: ['IR8'],
      primary_artist_groups: [{ artist: 'Devin Townsend', albums: [{ key: 'ocean-machine' }] }],
      family_artist_groups: [
        { artist: 'IR8', artist_display: 'IR8', albums: [] },
        splitGroup,
      ],
    },
    gallery: {
      mainState: {
        sources: { main_library: true, new_arrivals: true, hoard: true },
        hiddenAlbumTypes: [],
        view: 'cards',
        familyArtists: [],
      },
    },
  };
  const context = loadRuntime({
    state,
    groupMatchesRelatedArtists: (group, artists) => (
      (group.variation_names || []).some((name) => artists.has(name))
    ),
  });
  const getGalleryFamilyPanelGroups = requireContract(context, 'getGalleryFamilyPanelGroups');
  const buildGalleryFamilyPanelBody = requireContract(context, 'buildGalleryFamilyPanelBody');

  const groups = plain(getGalleryFamilyPanelGroups());
  assert.deepEqual(groups.map((group) => group.artist), ['Devin Townsend', 'IR8 / Sexoturica']);
  assert.equal(groups[1].albums[0].name, 'IR8 vs Sexoturica');
  const markup = buildGalleryFamilyPanelBody();
  assert.match(markup, /data-gallery-family-artist="IR8 \/ Sexoturica"/);
  assert.doesNotMatch(markup, /data-gallery-family-artist="IR8"/);
});

test('Artist Family prefers nonempty exact groups over broad album-credit alias matches', () => {
  const state = {
    view: {
      selected_artist: 'Control Signal Lead',
      related_artists: [
        'Control Signal Lead / Control Signal Partner',
        'Control Signal Partner',
      ],
      primary_artist_groups: [{
        artist: 'Control Signal Lead',
        albums: [{
          key: 'compilation-credit',
          artists: [
            'Control Signal Lead',
            'Control Signal Lead / Control Signal Partner',
            'Control Signal Partner',
          ],
        }, { key: 'lead-solo' }],
      }],
      family_artist_groups: [{
        artist: 'Control Signal Partner',
        albums: [{ key: 'partner-solo' }],
      }, {
        artist: 'Control Signal Lead / Control Signal Partner',
        albums: [{ key: 'shared-release' }],
      }],
    },
    gallery: {
      mainState: {
        sources: { main_library: true, new_arrivals: true, hoard: true },
        hiddenAlbumTypes: [],
        view: 'cards',
        familyArtists: [],
      },
    },
  };
  const context = loadRuntime({
    state,
    groupMatchesRelatedArtists: (group, artists) => (
      (group.albums || []).some((album) => (
        (album.artists || []).some((artist) => artists.has(artist))
      ))
    ),
  });
  const getGalleryFamilyPanelGroups = requireContract(context, 'getGalleryFamilyPanelGroups');

  assert.deepEqual(
    plain(getGalleryFamilyPanelGroups()).map((group) => group.artist),
    [
      'Control Signal Lead',
      'Control Signal Lead / Control Signal Partner',
      'Control Signal Partner',
    ],
  );
});

test('GalleryBar scroll context uses absolute virtual section coordinates instead of mounted DOM offsets', () => {
  const context = loadRuntime({
    document: { getElementById: () => null },
    virtualGrid: {
      sections: [
        { top: 1200, group: { artist: 'Neal Morse & The Resonance', albums: [{}, {}] } },
        { top: 2200, group: { artist: 'Cosmic Cathedral', albums: [{}] } },
      ],
    },
  });
  const getGalleryMainContextSections = requireContract(context, 'getGalleryMainContextSections');
  assert.deepEqual(plain(getGalleryMainContextSections()), [
    { artist: 'Neal Morse & The Resonance', albumCount: 2, artist_musicbrainz: null, top: 1200, labelBottom: 1200 },
    { artist: 'Cosmic Cathedral', albumCount: 1, artist_musicbrainz: null, top: 2200, labelBottom: 2200 },
  ]);
});

test('family panel heading uses the selected primary artist with an adjacent count', () => {
  const title = {}, total = {}, name = {}, summary = {};
  const info = { dataset: {}, setAttribute() {}, remove() {} };
  const bar = { offsetHeight: 54, querySelector: selector => selector === '[data-gallery-context-name]' ? name : selector === '[data-gallery-context-summary]' ? summary : info };
  const context = loadRuntime({ state: { gallery: {}, view: {
    selected_artist: 'Neal Morse',
    primary_artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'one', source: 'main_library' }] }],
    family_artist_groups: [{ artist: 'Cosmic Cathedral', albums: [{ key: 'two', source: 'main_library' }] }],
  } }, document: {
    querySelectorAll: () => [],
    querySelector: selector => ({ '[data-gallery-bar-instance="gallery"]': bar, '[data-gallery-family-panel-title]': title, '[data-gallery-family-panel-total]': total })[selector] || null,
    getElementById: id => id === 'albums-scroll' ? { scrollTop: 0, getBoundingClientRect: () => ({ top: 0 }) } : null,
  } });
  context.updateGalleryMainControls = () => {};
  context.updateGalleryMainChrome();
  assert.equal(title.textContent, 'Neal Morse Family');
  assert.equal(title.title, title.textContent);
  assert.equal(total.textContent, '2 albums');
  const markup = context.buildArtistFamilyPanelHtml({ title: title.textContent, albumTotal: total.textContent });
  assert.match(markup, /<h2[^>]*>Neal Morse Family<\/h2><span aria-hidden="true">•<\/span><span data-gallery-family-panel-total>2 albums<\/span>/);
  assert.match(indexTemplateSource, /data-gallery-family-panel-title>Artist Family<\/h2><span aria-hidden="true">•<\/span><span data-gallery-family-panel-total>/);
});

test('Artist Family panel uses fixed-width reusable filter pills with optional artwork', () => {
  const state = {
    view: {
      selected_artist: 'Neal Morse',
      primary_artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'one', cover_url: '/cover/neal' }] }],
      family_artist_groups: [{ artist: 'Cosmic Cathedral', albums: [{ key: 'deep-water', cover_url: '/cover/cosmic' }] }],
    },
    gallery: {
      mainState: {
        sources: { main_library: true, new_arrivals: true, hoard: true },
        hiddenAlbumTypes: [],
        view: 'cards',
        familyArtists: [],
      },
    },
  };
  const context = loadRuntime({ state });
  const buildGalleryFamilyPanelBody = requireContract(context, 'buildGalleryFamilyPanelBody');
  const buildFilterPillHtml = requireContract(context, 'buildFilterPillHtml');

  const markup = buildGalleryFamilyPanelBody();
  const textOnlyPill = buildFilterPillHtml({ label: 'Text only', count: 3 });

  assert.match(markup, /class="ui-filter-pill ui-filter-pill--clipped artist-family-panel__artist is-active is-primary"[^>]*data-gallery-family-artist="Neal Morse"/);
  assert.match(markup, /class="ui-filter-pill ui-filter-pill--clipped artist-family-panel__artist is-active"[^>]*data-gallery-family-artist="Cosmic Cathedral"/);
  // A cut name is shown whole by the HoverLabel, not by the browser's own title.
  assert.match(markup, /artist-family-panel__name" data-hover-label>Cosmic Cathedral</);
  assert.doesNotMatch(markup, / title=/);
  assert.match(galleryMainCssSource, /\.artist-family-panel\s*\{[^}]*width:\s*min\(390px, 92vw\)/);
  assert.doesNotMatch(galleryMainCssSource, /\.artist-family-panel\s*\{[^}]*width:\s*max-content/);
  assert.match(markup, /ui-filter-pill__artwork artist-family-panel__artwork/);
  assert.match(markup, /data-gallery-cover-src="\/cover\/neal"/);
  assert.match(markup, /data-production-cover-src="\/cover\/cosmic"/);
  assert.doesNotMatch(markup, /<img[^>]+\ssrc=/);
  assert.match(markup, /ui-filter-pill__marker artist-family-panel__marker/);
  assert.match(markup, /ui-filter-pill__count artist-family-panel__count/);
  assert.match(galleryMainCssSource, /\.artist-family-panel__artist\.is-active\s*\{[^}]*border-color:\s*var\(--appearance-play,\s*#4bc173\)/);
  assert.match(galleryMainCssSource, /\.artist-family-panel__marker\s*\{[^}]*background:\s*var\(--appearance-play,\s*#4bc173\)/);
  assert.match(galleryMainCssSource, /\.artist-family-panel__count\s*\{[^}]*color:\s*var\(--appearance-ink[^}]*background:\s*color-mix\(in srgb, var\(--appearance-control/);
  assert.match(galleryMainCssSource, /:root \.artist-family-panel__artist\s*\{[^}]*background:\s*var\(--family-row-background,\s*var\(--panel,\s*#111517\)\)/);
  assert.doesNotMatch(galleryMainCssSource, /--family-row-selected/);
  assert.match(textOnlyPill, /class="ui-filter-pill"/);
  assert.match(textOnlyPill, /ui-filter-pill__label/);
  assert.doesNotMatch(textOnlyPill, /ui-filter-pill__artwork/);
  assert.match(galleryMainCssSource, /\.artist-family-panel__name\s*\{[^}]*text-overflow:\s*ellipsis/);
  assert.doesNotMatch(galleryMainCssSource, /\.artist-family-panel__artist:is\(:hover, :focus-visible\) \.artist-family-panel__name\s*\{[^}]*text-decoration:\s*underline/);
  assert.match(triggerAnchorCssSource, /:is\([^}]*\.ui-filter-pill[^}]*\)\s*\{[^}]*transition:\s*background-color 150ms ease/);
  assert.match(triggerAnchorCssSource, /:is\([^}]*\.ui-filter-pill[^}]*\):hover[^}]*\{[^}]*background:\s*var\(--dropdown-item-hover-background/);
  assert.doesNotMatch(galleryMainCssSource, /\.artist-family-panel__artist\.is-primary\s*\{/);
  assert.match(galleryMainCssSource, /height: 60px/);
  assert.doesNotMatch(galleryMainCssSource, /\.artist-family-panel__artist\s*\{[^}]*background:\s*[^;{}]*!important/);
});

test('Artist Family panel sends deferred artwork through the shared gallery cover loader', () => {
  const activated = [];
  const panelBody = {
    contains: () => false,
    innerHTML: '',
    querySelectorAll: () => [],
    scrollTop: 12,
  };
  const context = loadRuntime({
    document: { activeElement: null },
    virtualGrid: { activateGalleryCoverImages: root => activated.push(root) },
  });

  context.renderGalleryFamilyPanelBody(panelBody, '<button>Family</button>');

  assert.equal(panelBody.innerHTML, '<button>Family</button>');
  assert.deepEqual(activated, [panelBody]);
  assert.equal(panelBody.scrollTop, 12);
});

test('the gallery filters by the types left on, and by nothing until one is turned off', () => {
  const context = loadRuntime();
  const createGalleryMainState = requireContract(context, 'createGalleryMainState');
  const reduceGalleryMainState = requireContract(context, 'reduceGalleryMainState');
  const filterGalleryModel = requireContract(context, 'filterGalleryModel');
  assert.equal(createGalleryMainState().splitAlbums, 'show');
  for (const mode of ['hide', 'separate', 'show']) {
    assert.equal(reduceGalleryMainState(createGalleryMainState(), { type: 'set-split-albums', mode }).splitAlbums, mode);
  }
  assert.equal(reduceGalleryMainState(createGalleryMainState(), { type: 'set-split-albums', mode: 'bogus' }).splitAlbums, 'show');

  const filtered = plain(filterGalleryModel({
    groups: [
      {
        key: 'primary', artist: 'Neal Morse', albums: [
          { key: 'studio', release_type: 'studio', source: 'main_library' },
          { key: 'ep', release_type: 'ep', source: 'new_arrivals' },
          { key: 'live', release_type: 'live', source: 'main_library' },
        ],
      },
      { key: 'family', artist: 'Flying Colors', albums: [{ key: 'single', release_type: 'single', source: 'hoard' }] },
    ],
    filterState: {
      sources: { main_library: true, new_arrivals: true, hoard: true },
      hiddenAlbumTypes: [],
      view: 'cards',
      familyArtists: [],
    },
  }));
  assert.deepEqual(filtered.groups.map((group) => ({ key: group.key, albums: group.albums.map((album) => album.key) })), [
    { key: 'primary', albums: ['studio', 'ep', 'live'] },
    { key: 'family', albums: ['single'] },
  ]);
  assert.deepEqual(filtered.totals, { artistCount: 2, albumCount: 4 });

  const typed = [{ artist: 'Neal Morse', albums: [
    { key: 'studio', type_key: 'studio' }, { key: 'live', type_key: 'live' }, { key: 'unknown', type_key: 'unknown' }, { key: 'waiting' },
  ] }];
  const shown = (filterState) => plain(filterGalleryModel({ groups: typed, filterState })).groups
    .flatMap((group) => group.albums.map((album) => album.key));
  const withoutLive = reduceGalleryMainState(createGalleryMainState(), { type: 'toggle-album-type', albumType: 'live' });
  assert.deepEqual(shown(createGalleryMainState()), ['studio', 'live', 'unknown', 'waiting']);
  assert.deepEqual(shown(withoutLive), ['studio', 'unknown'], 'an album still waiting for its type is of no chosen type');
  assert.deepEqual(shown(reduceGalleryMainState(withoutLive, { type: 'toggle-album-type', albumType: 'live' })),
    ['studio', 'live', 'unknown', 'waiting']);

  const withoutSplits = plain(filterGalleryModel({
    groups: [{
      artist: 'Jordsjø',
      albums: [
        { key: 'split', release_type: 'Split', source: 'main_library' },
        { key: 'studio', release_type: 'Album', source: 'main_library' },
      ],
    }],
    filterState: { ...createGalleryMainState(), splitAlbums: 'hide' },
  }));
  assert.deepEqual(withoutSplits.groups[0].albums.map((album) => album.key), ['studio']);
  for (const splitAlbums of ['show', 'separate']) {
    const withSplits = plain(filterGalleryModel({
      groups: [{ artist: 'Jordsjø', albums: [{ key: 'split', release_type: 'Split', source: 'main_library' }] }],
      filterState: { ...createGalleryMainState(), splitAlbums },
    }));
    assert.deepEqual(withSplits.groups[0].albums.map((album) => album.key), ['split'], splitAlbums);
  }
});

test('art-only Gallery hover frame covers the complete card edge', () => {
  assert.match(
    galleryMainCssSource,
    /\.album-card\[data-gallery-release-year\]\[data-gallery-display="covers"\]::after\s*\{[^}]*inset:\s*-1px;[^}]*border:\s*5px solid transparent;[^}]*border-radius:\s*14px;[^}]*clip-path:/s,
  );
  assert.match(
    galleryMainCssSource,
    /\.album-card\[data-gallery-release-year\]\[data-gallery-display="covers"\]:is\(:hover, :has\(:focus-visible\)\)::after\s*\{[^}]*border-color:\s*var\(--gallery-artbox-hover-frame,[^}]*opacity:\s*1;/s,
  );
  assert.doesNotMatch(galleryMainCssSource, /\.gallery-card__year-frame\s*\{/);
});

test('default Gallery filters retain compilation metadata while type controls are unavailable', () => {
  const context = loadRuntime();
  const createGalleryMainState = requireContract(context, 'createGalleryMainState');
  const filterGalleryModel = requireContract(context, 'filterGalleryModel');
  const filtered = plain(filterGalleryModel({
    groups: [{
      artist: 'IR8 / Sexoturica',
      albums: [{
        key: 'ir8 / sexoturica::ir8 vs sexoturica',
        name: 'IR8 vs Sexoturica',
        is_compilation: true,
        source: 'main_library',
      }],
    }],
    filterState: createGalleryMainState(),
  }));

  assert.equal(filtered.groups.length, 1);
  assert.equal(filtered.groups[0].artist, 'IR8 / Sexoturica');
  assert.deepEqual(filtered.groups[0].albums.map((album) => album.key), ['ir8 / sexoturica::ir8 vs sexoturica']);
  assert.deepEqual(filtered.totals, { artistCount: 1, albumCount: 1 });
});

test('targeted reconciliation updates affected groups and counts without loader, menu, scroll, or root replacement', () => {
  const calls = [];
  const galleryRoot = { id: 'gallery-root' };
  const activeSurface = { id: 'album-types-menu' };
  const scrollContainer = { scrollTop: 640 };
  const context = loadRuntime();
  const reconcileGalleryMain = requireContract(context, 'reconcileGalleryMain');
  const result = reconcileGalleryMain({
    galleryRoot,
    activeSurface,
    scrollContainer,
    changedGroupKeys: ['artist:flying-colors'],
    nextGroups: [{ key: 'artist:flying-colors', albumCount: 2 }],
    totals: { artistCount: 2, albumCount: 8 },
    replaceGroup: (key) => calls.push(['replaceGroup', key]),
    updateCounts: (totals) => calls.push(['updateCounts', totals]),
    showCentralLoader: () => calls.push(['showCentralLoader']),
    closeSurface: () => calls.push(['closeSurface']),
    replaceGalleryRoot: () => calls.push(['replaceGalleryRoot']),
  });
  assert.deepEqual(calls, [
    ['replaceGroup', 'artist:flying-colors'],
    ['updateCounts', { artistCount: 2, albumCount: 8 }],
  ]);
  assert.equal(scrollContainer.scrollTop, 640);
  assert.equal(result.galleryRoot, galleryRoot);
  assert.equal(result.activeSurface, activeSurface);
});

test('scroll context distinguishes the gallery root, a selected family, and the current artist', () => {
  const context = loadRuntime();
  const resolveGalleryBarContext = requireContract(context, 'resolveGalleryBarContext');
  const groups = [
    { artist: 'Neal Morse', albumCount: 6, top: 80 },
    { artist: 'Transatlantic', albumCount: 4, top: 700 },
  ];
  assert.deepEqual(plain(resolveGalleryBarContext({ scrollTop: 0, artistCount: 1985, albumCount: 6057, groups })), {
    kind: 'gallery', artistCount: 1985, albumCount: 6057,
  });
  assert.deepEqual(plain(resolveGalleryBarContext({ scrollTop: 0, primaryArtist: 'Neal Morse', artistCount: 2, albumCount: 10, groups })), {
    kind: 'family', primaryArtist: 'Neal Morse', artistCount: 2, albumCount: 10,
  });
  assert.deepEqual(plain(resolveGalleryBarContext({ scrollTop: 0, primaryArtist: 'Alestorm', hasFamily: false, artistCount: 1, albumCount: 4, groups })), {
    kind: 'single-artist', artist: 'Alestorm', albumCount: 4,
  });
  assert.deepEqual(plain(resolveGalleryBarContext({ scrollTop: 760, galleryBarBottom: 120, primaryArtist: 'Neal Morse', artistCount: 2, albumCount: 10, groups })), {
    kind: 'artist', artist: 'Transatlantic', albumCount: 4,
  });
});

test('anchored surfaces toggle, dismiss, and return focus while switch activation stays open', () => {
  const context = loadRuntime();
  const createAnchoredSurfaceController = requireContract(context, 'createAnchoredSurfaceController');
  const anchor = { focusCalls: 0, focus() { this.focusCalls += 1; } };
  const surface = { contains: (target) => target === 'inside' };
  const controller = createAnchoredSurfaceController();
  assert.equal(controller.activate({ key: 'sources', anchor, surface }), 'opened');
  assert.equal(controller.handlePointerDown({ target: 'inside', isSwitchActivation: true }), false);
  assert.equal(controller.isOpen('sources'), true);
  assert.equal(controller.handlePointerDown({ target: 'outside' }), true);
  assert.equal(anchor.focusCalls, 1);
  controller.activate({ key: 'sources', anchor, surface });
  assert.equal(controller.activate({ key: 'sources', anchor, surface }), 'closed');
  assert.equal(anchor.focusCalls, 2);
  controller.activate({ key: 'sources', anchor, surface });
  assert.equal(controller.handleKeyDown({ key: 'Escape', preventDefault() {} }), true);
  assert.equal(anchor.focusCalls, 3);
});

test('search suggestions escape content stacking and align to the search field in viewport coordinates', () => {
  const body = { appendChild(surface) { surface.parentElement = body; } };
  const field = { getBoundingClientRect: () => ({ left: 72, bottom: 46, width: 360 }) };
  const input = { getBoundingClientRect: () => ({ width: 324 }), closest: () => field };
  const context = loadRuntime({ document: { body, getElementById: () => input } });
  const surface = { style: {}, parentElement: {} };
  context.positionSearchSuggestionsSurface(surface);
  assert.equal(surface.parentElement, body);
  assert.deepEqual(surface.style, { position: 'fixed', top: '45px', left: '72px', right: 'auto', width: '360px' });
  assert.match(bootstrapGalleryEventHandlersSource, /positionSearchSuggestionsSurface\(popover\)/);
});

test('opening Artist Info scrolls the gallery enough to clear the bottom player and reanchors the panel', () => {
  const scroll = { scrollTop: 80 };
  let settle;
  const player = { hidden: false, getBoundingClientRect: () => ({ top: 410, height: 90 }) };
  const surface = {
    hidden: false,
    matches: selector => selector === '.artist-info-overlay',
    getBoundingClientRect: () => ({ bottom: 486 }),
  };
  const anchor = {
    isConnected: false,
    closest: selector => selector === '[data-virtual-section-key]'
      ? { dataset: { virtualSectionKey: 'artist:all:14 Bis:0' } }
      : null,
  };
  const currentAnchor = { isConnected: true };
  const section = {
    dataset: { virtualSectionKey: 'artist:all:14 Bis:0' },
    querySelector: () => currentAnchor,
  };
  const positionedAnchors = [];
  const context = loadRuntime({
    window: { innerHeight: 500 },
    requestAnimationFrame: callback => { settle = callback; },
    document: {
      getElementById: id => (id === 'albums-scroll' ? scroll : null),
      querySelector: selector => (selector === '[data-shell-slot="bottom_player"]' ? player : null),
      querySelectorAll: selector => (selector === '[data-virtual-section-key]' ? [section] : []),
    },
  });
  context.positionGalleryAnchoredSurface = (target, positionedAnchor) => {
    assert.equal(target, surface);
    positionedAnchors.push(positionedAnchor);
  };

  requireContract(context, 'revealGalleryArtistInfoSurface')(surface, anchor);

  assert.equal(scroll.scrollTop, 156, 'the complete 76px overlap is revealed');
  assert.deepEqual(positionedAnchors, [anchor], 'the fixed panel follows its moved artist header immediately');
  settle();
  assert.deepEqual(positionedAnchors, [anchor, currentAnchor], 'the connector rebinds to the virtualized section header');
});

test('opening Artist Info adds the missing scroll range when the gallery is too short', () => {
  const revealStyles = new Map();
  const scroll = {
    scrollTop: 80,
    scrollHeight: 500,
    clientHeight: 400,
    getBoundingClientRect: () => ({ top: 0 }),
    style: {
      getPropertyValue: name => revealStyles.get(name) || '',
      setProperty: (name, value) => revealStyles.set(name, value),
      removeProperty: name => revealStyles.delete(name),
    },
  };
  const player = { hidden: false, getBoundingClientRect: () => ({ top: 410, height: 90 }) };
  const surface = {
    matches: selector => selector === '.artist-info-overlay',
    getBoundingClientRect: () => ({ bottom: 486 }),
    style: { removeProperty() {} },
  };
  const anchor = {
    isConnected: true,
    getBoundingClientRect: () => ({ top: 200 }),
    closest: () => null,
  };
  const context = loadRuntime({
    window: { innerHeight: 500 },
    requestAnimationFrame() {},
    document: {
      getElementById: id => (id === 'albums-scroll' ? scroll : null),
      querySelector: selector => (selector === '[data-shell-slot="bottom_player"]' ? player : null),
    },
  });
  context.positionGalleryAnchoredSurface = () => {};

  requireContract(context, 'revealGalleryArtistInfoSurface')(surface, anchor);

  assert.equal(revealStyles.get('--artist-info-reveal-space'), '56px');
  assert.equal(scroll.scrollTop, 156);
});

test('Artist Info constrains the complete panel when its pinned header cannot scroll farther', () => {
  const values = new Map();
  const body = {};
  const header = { getBoundingClientRect: () => ({ height: 218 }) };
  const surface = {
    querySelector: selector => (selector === '.artist-info-overlay__body' ? body : header),
    style: { setProperty: (name, value) => values.set(name, value) },
  };
  const anchor = { getBoundingClientRect: () => ({ bottom: 160 }) };
  const context = loadRuntime({ getComputedStyle: () => ({}) });

  requireContract(context, 'constrainGalleryArtistInfoSurface')(surface, anchor, 274);

  assert.equal(values.get('--artist-info-panel-max-height'), '114px');
  assert.equal(values.get('--artist-info-body-max-height'), '0px');
});

test('local artist information stays capability-bounded and leaves unavailable optional enrichment empty', () => {
  const context = loadRuntime();
  const resolveGalleryArtistInfo = requireContract(context, 'resolveGalleryArtistInfo');
  assert.deepEqual(plain(resolveGalleryArtistInfo({ albums: [{}, {}] }, 'Local Artist')), {
    summary: 'Local Artist has 2 albums in this Gallery view.',
    imageUrl: '',
    wikipediaUrl: '',
    isLongBiography: false,
  });
  const unsafe = resolveGalleryArtistInfo({
    albums: [],
    artist_summary: 'Short local summary',
    artist_image_url: 'C:\\Music\\private.jpg',
    wikipedia_url: 'javascript:alert(1)',
  }, 'Local Artist');
  assert.equal(unsafe.imageUrl, '');
  assert.equal(unsafe.wikipediaUrl, '');

  for (const artist of ['Neal Morse', 'Devin Townsend', 'Ария', 'The Flower Kings']) {
    const trial = resolveGalleryArtistInfo({ albums: [{}] }, artist);
    assert.match(trial.imageUrl, /^https:\/\/commons\.wikimedia\.org\/wiki\/Special:Redirect\/file\//);
  }
});

test('family panel reserves its lower bound only for an overlapping visible player', () => {
  const observed = [];
  let playerBounds = { left: 0, right: 800, top: 684, bottom: 800, width: 800, height: 116 };
  const player = {
    id: 'bottom-player', hidden: false, style: { untouched: 'yes' },
    getBoundingClientRect: () => playerBounds,
  };
  const panel = {
    style: { bottom: '' },
    getBoundingClientRect: () => ({ left: 410, right: 800, width: 390 }),
  };
  let observerCallback;
  class ResizeObserver {
    constructor(callback) { observerCallback = callback; }
    observe(target) { observed.push(target); }
    disconnect() {}
  }
  const context = loadRuntime({ ResizeObserver, window: { innerHeight: 800, innerWidth: 800 } });
  const observeArtistFamilyPanelBounds = requireContract(context, 'observeArtistFamilyPanelBounds');
  observeArtistFamilyPanelBounds({ panel, player });
  assert.deepEqual(observed, [player]);
  assert.equal(panel.style.bottom, '116px');

  playerBounds = { left: 0, right: 96, top: 704, bottom: 800, width: 96, height: 96 };
  observerCallback();
  assert.equal(panel.style.bottom, '0px');

  playerBounds = { left: 0, right: 800, top: 684, bottom: 800, width: 800, height: 116 };
  player.hidden = true;
  observerCallback();
  assert.equal(panel.style.bottom, '0px');
  assert.deepEqual(player.style, { untouched: 'yes' });

  context.refreshCount = 0;
  vm.runInContext('galleryFamilyPanelObserver = { refresh() { refreshCount += 1; } }', context);
  const positionArtistFamilyPanelEnvelope = requireContract(context, 'positionArtistFamilyPanelEnvelope');
  const positionedPanel = { dataset: {}, style: { setProperty() {} }, getBoundingClientRect: () => ({ top: 52 }) };
  const anchor = {
    getBoundingClientRect: () => ({ bottom: 42, right: 780, width: 34, height: 34 }),
    closest: () => ({ getBoundingClientRect: () => ({ bottom: 52 }) }),
  };
  positionArtistFamilyPanelEnvelope(positionedPanel, anchor);
  assert.equal(context.refreshCount, 1);
});

test('local Gallery filters preserve the current URL and browser history', () => {
  const context = loadRuntime();
  const applyGalleryClientTransition = requireContract(context, 'applyGalleryClientTransition');
  const historyCalls = [];
  const location = { href: 'https://albumhaven.test/?artist=Neal+Morse&q=progressive' };
  const history = {
    length: 7,
    pushState: (...args) => historyCalls.push(['pushState', ...args]),
    replaceState: (...args) => historyCalls.push(['replaceState', ...args]),
  };
  applyGalleryClientTransition({
    state: { sources: { main_library: true }, hiddenAlbumTypes: [], view: 'cards', familyArtists: [] },
    action: { type: 'set-view', view: 'covers' },
    location,
    history,
  });
  assert.equal(location.href, 'https://albumhaven.test/?artist=Neal+Morse&q=progressive');
  assert.equal(history.length, 7);
  assert.deepEqual(historyCalls, []);
});

test('enabling a source omitted by a direct category URL requests hidden source data without changing that URL', () => {
  const context = loadRuntime();
  const resolveGallerySourceHydrationRequest = requireContract(context, 'resolveGallerySourceHydrationRequest');
  const buildGallerySourceHydrationView = requireContract(context, 'buildGallerySourceHydrationView');
  const nextState = {
    sources: { main_library: true, new_arrivals: true, hoard: false },
    hiddenAlbumTypes: [],
    view: 'cards',
    familyArtists: [],
  };
  assert.deepEqual(plain(resolveGallerySourceHydrationRequest({
    currentCategories: ['new_arrivals'],
    nextState,
    action: { type: 'toggle-source', source: 'main_library' },
  })), ['main_library', 'new_arrivals']);
  assert.equal(resolveGallerySourceHydrationRequest({
    currentCategories: ['main_library', 'new_arrivals'],
    nextState: { ...nextState, sources: { ...nextState.sources, main_library: false } },
    action: { type: 'toggle-source', source: 'main_library' },
  }), null);
  assert.deepEqual(plain(buildGallerySourceHydrationView({
    currentView: { gallery_scope: 'new_arrivals', visible_library_categories: ['new_arrivals'], selected_artist: 'Neal Morse' },
    hydrationCategories: ['main_library', 'new_arrivals'],
  })), {
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'new_arrivals'],
    selected_artist: 'Neal Morse',
  });
});

test('source filtering keeps duplicated albums when any provenance category remains enabled', () => {
  const context = loadRuntime();
  const filterGalleryModel = requireContract(context, 'filterGalleryModel');
  const filtered = plain(filterGalleryModel({
    groups: [{
      artist: 'Shared Artist',
      albums: [{
        key: 'shared-release',
        library_root_category: 'main_library',
        root_provenance: { categories: ['main_library', 'hoard'] },
      }],
    }],
    filterState: {
      sources: { main_library: false, new_arrivals: false, hoard: true },
      hiddenAlbumTypes: [],
      view: 'cards',
      familyArtists: [],
    },
  }));
  assert.deepEqual(filtered.groups.map((group) => group.albums.map((album) => album.key)), [['shared-release']]);
});

test('opening a Gallery surface moves focus inside it or onto the empty dialog itself', () => {
  const context = loadRuntime();
  const focusGalleryMainSurface = requireContract(context, 'focusGalleryMainSurface');
  const shouldFocusGalleryMainSurface = requireContract(context, 'shouldFocusGalleryMainSurface');
  assert.equal(shouldFocusGalleryMainSurface('sources'), true);
  assert.equal(shouldFocusGalleryMainSurface('album-types'), true);
  assert.equal(shouldFocusGalleryMainSurface('artist-family'), true);
  assert.equal(shouldFocusGalleryMainSurface('artist:Local Artist'), true);
  assert.equal(shouldFocusGalleryMainSurface('search-suggestions'), false);
  let controlFocused = false;
  const control = { focus: () => { controlFocused = true; } };
  const menu = { querySelector: () => control };
  assert.equal(focusGalleryMainSurface(menu), control);
  assert.equal(controlFocused, true);

  let dialogFocused = false;
  const dialog = { querySelector: () => null, tabIndex: 0, focus: () => { dialogFocused = true; } };
  assert.equal(focusGalleryMainSurface(dialog), dialog);
  assert.equal(dialog.tabIndex, -1);
  assert.equal(dialogFocused, true);
});


test('Artist Family connector measures the trigger gap and tracks the Gallery bottom edge', () => {
  const synchronized = [];
  const context = loadRuntime({
    window: { innerWidth: 1200 },
    syncTriggerAnchor: (panel, anchor, { place }) => { place(); synchronized.push([panel, anchor]); },
  });
  const panel = { dataset: {}, style: {} };
  const anchor = {
    getBoundingClientRect: () => ({ width: 34, height: 34, right: 1100, bottom: 60 }),
    closest: () => ({ getBoundingClientRect: () => ({ bottom: 72 }) }),
  };
  context.positionArtistFamilyPanelEnvelope(panel, anchor);
  assert.equal(panel.style.top, '72px');
  assert.deepEqual(synchronized, [[panel, anchor]]);
});


test('Artist Family drag selection paints one state and never retoggles a crossed pill', () => {
  const context = loadRuntime();
  const toggled = [];
  const paint = context.createGalleryFamilyPaintController(artist => toggled.push(artist));
  paint.begin('first', true);
  paint.visit('second', true);
  paint.visit('already-off', false);
  paint.visit('first', false);
  assert.deepEqual(toggled, ['first', 'second']);
  paint.end();
  paint.visit('outside-gesture', true);
  assert.deepEqual(toggled, ['first', 'second']);
  paint.begin('first', false);
  paint.visit('second', false);
  paint.visit('already-on', true);
  assert.deepEqual(toggled, ['first', 'second', 'first', 'second']);
});

test('root gallery summary retains authoritative totals across full hydration', () => {
  const context = loadRuntime();
  const preview = {artistCount:7,albumCount:7};
  assert.deepEqual(JSON.parse(JSON.stringify(context.resolveGallerySummaryTotals({initial_view_partial:true,artist_count:120,album_count:900},preview))), {artistCount:120,albumCount:900});
  const hydrated = { artistCount: 135, albumCount: 915 };
  assert.deepEqual(JSON.parse(JSON.stringify(context.resolveGallerySummaryTotals(
    { initial_view_partial: false, artist_count: 120, album_count: 900 }, hydrated,
    context.createGalleryMainState(),
  ))), { artistCount: 120, albumCount: 900 });
  assert.equal(context.resolveGallerySummaryTotals({initial_view_partial:true,selected_artist:'Artist'},preview),preview);
});
test('full root gallery summary preserves client-filtered and query totals', () => {
  const context = loadRuntime();
  const view = { initial_view_partial: false, artist_count: 120, album_count: 900 };
  const filtered = { artistCount: 2, albumCount: 3 };
  const filters = [
    { sources: { hoard: false } },
    { hiddenAlbumTypes: ['live'] },
    { showFeaturedOn: false },
    { familyArtists: ['Artist'] },
    { familySelectionExplicit: true },
  ];
  for (const overrides of filters) {
    assert.equal(context.resolveGallerySummaryTotals(
      view, filtered, context.createGalleryMainState(overrides),
    ), filtered);
  }
  assert.equal(context.resolveGallerySummaryTotals(
    { ...view, query: 'Artist' }, filtered, context.createGalleryMainState(),
  ), filtered);
});
test('a source switch over a partial gallery keeps an immediate exact count below the title', () => {
  const context = loadRuntime();
  const partial = { initial_view_partial: true, artist_count: 120, album_count: 900, loaded_library_categories: ['main_library', 'new_arrivals', 'hoard'] };
  const mounted = { artistCount: 80, albumCount: 200 };
  const hoardOnly = context.createGalleryMainState({ sources: { main_library: false, new_arrivals: false, hoard: true } });

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.resolveGallerySummaryTotals(partial, mounted, hoardOnly, null, {
      hoard: { artistCount: 7, albumCount: 11 },
    }))),
    { artistCount: 7, albumCount: 11 },
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.resolveGallerySummaryTotals(partial, mounted, hoardOnly))),
    mounted,
  );
  const complete = { ...partial, initial_view_partial: false };
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.resolveGallerySummaryTotals(complete,
      mounted, hoardOnly, null, { hoard: { artistCount: 7, albumCount: 11 } }))),
    { artistCount: 7, albumCount: 11 },
  );
});

test('source total prefetch caches every rapid toggle combination from one request', async () => {
  const requests = [];
  let responseRevision = 42;
  const sourceTotals = Object.fromEntries([
    '',
    'hoard',
    'hoard|main_library',
    'hoard|main_library|new_arrivals',
    'hoard|new_arrivals',
    'main_library',
    'main_library|new_arrivals',
    'new_arrivals',
  ].map((key, index) => [key, { artist_count: index, album_count: index + 10 }]));
  const context = loadRuntime({
    state: {
      status: { inventory_mutation_revision: 42 },
      gallery: {
        mainState: {
          sources: { main_library: true, new_arrivals: true, hoard: true },
        },
        sourceTotalsByScope: {},
      },
      view: {
        loaded_library_categories: ['main_library', 'new_arrivals', 'hoard'],
        artist_count: 120,
        album_count: 900,
      },
    },
    fetch: async (url) => {
      requests.push(url);
      return { ok: true, json: async () => ({
        inventory_mutation_revision: responseRevision,
        source_totals_by_scope: sourceTotals,
      }) };
    },
  });

  await Promise.all([
    context.prefetchGallerySourceTotalsForAllScopes(),
    context.prefetchGallerySourceTotalsForAllScopes(),
  ]);

  assert.deepEqual(requests, ['/home-data?source_totals=1']);
  assert.deepEqual(plain(context.state.gallery.sourceTotalsByScope), Object.fromEntries(
    Object.entries(sourceTotals).map(([key, value]) => [key, {
      artistCount: value.artist_count,
      albumCount: value.album_count,
    }]),
  ));
  assert.equal(context.state.gallery.sourceTotalsRevision, 42);

  context.state.status.inventory_mutation_revision = 43;
  responseRevision = 43;
  await context.prefetchGallerySourceTotalsForAllScopes();

  assert.deepEqual(requests, [
    '/home-data?source_totals=1',
    '/home-data?source_totals=1',
  ]);
  assert.equal(context.state.gallery.sourceTotalsRevision, 43);
});
const SOURCE_SCOPE_KEYS = [
  '', 'hoard', 'hoard|main_library', 'hoard|main_library|new_arrivals',
  'hoard|new_arrivals', 'main_library', 'main_library|new_arrivals', 'new_arrivals',
];

// A page whose /home-data source totals leave `pending` scopes out until `publish()` is called.
function loadPendingSourceTotalsPage({ pending = ['hoard|new_arrivals'], albums = 0, counter = null } = {}) {
  const renders = [];
  const requests = [];
  const live = new Map();
  let published = false;
  let nextTimer = 0;
  let maxLive = 0;
  const context = loadRuntime({
    state: { status: { inventory_mutation_revision: 42 }, gallery: {}, view: {
      loaded_library_categories: ['main_library', 'new_arrivals', 'hoard'],
      artist_count: 120,
      album_count: 900,
      artist_groups: Array.from({ length: albums }, (_value, index) => ({ artist: `Artist ${index}`, albums: [] })),
    } },
    window: { location: {}, history: {} },
    renderArtistGroups: options => renders.push(options),
    fetch: async (url) => {
      requests.push(url);
      counter?.count('requests');
      const omitted = published ? [] : pending;
      return { ok: true, json: async () => ({
        inventory_mutation_revision: 42,
        pending_source_scopes: omitted,
        source_totals_by_scope: Object.fromEntries(SOURCE_SCOPE_KEYS.filter(key => !omitted.includes(key))
          .map((key, index) => [key, { artist_count: key === 'hoard|new_arrivals' ? 7 : index,
            album_count: key === 'hoard|new_arrivals' ? 11 : index + 10 }])),
      }) };
    },
  });
  context.scheduleBrowserTimeout = (callback) => {
    nextTimer += 1;
    live.set(nextTimer, callback);
    maxLive = Math.max(maxLive, live.size);
    return nextTimer;
  };
  context.clearBrowserTimeout = id => { live.delete(id); };
  const summaryUpdates = [];
  context.applyGallerySourceTotalsSummary = () => summaryUpdates.push(plain(context.state.gallery.sourceTotalsByScope));
  context.state.gallery.mainState = context.createGalleryMainState();
  const fireAll = async () => {
    for (let fired = 0; live.size && fired < 100; fired += 1) {
      const [id, callback] = live.entries().next().value;
      live.delete(id);
      await callback();
    }
  };
  return {
    context, renders, requests, live, summaryUpdates, fireAll, publish: () => { published = true; }, maxLive: () => maxLive,
  };
}

test('a source switch to a scope whose totals are still pending happens at once and shows the real totals when they arrive', async () => {
  // Pending totals switch to the final numbers when ready: no wait and no new text; the current counts stay until then.
  const page = loadPendingSourceTotalsPage();
  const { context } = page;

  await context.transitionGalleryMain({ type: 'toggle-source', source: 'main_library' });

  assert.equal(context.state.gallery.mainState.sources.main_library, false, 'the switch happens at once');
  assert.equal(page.renders.length, 1);
  assert.equal(context.state.gallery.sourceTotalsByScope['hoard|new_arrivals'], undefined);
  assert.deepEqual(plain(context.resolveGallerySummaryTotals(
    context.state.view, { artistCount: 80, albumCount: 200 }, context.state.gallery.mainState, null,
    context.state.gallery.sourceTotalsByScope,
  )), { artistCount: 80, albumCount: 200 }, 'the current counts stay while the scope is pending');
  assert.equal(page.live.size, 1, 'one retry waits for the pending scope');

  page.publish();
  await page.fireAll();

  assert.deepEqual(plain(context.state.gallery.sourceTotalsByScope['hoard|new_arrivals']), { artistCount: 7, albumCount: 11 });
  assert.deepEqual(page.summaryUpdates.at(-1)['hoard|new_arrivals'], { artistCount: 7, albumCount: 11 },
    'the gallery bar summary is updated with the real totals');
  assert.deepEqual(plain(context.resolveGallerySummaryTotals(
    context.state.view, { artistCount: 80, albumCount: 200 }, context.state.gallery.mainState, null,
    context.state.gallery.sourceTotalsByScope,
  )), { artistCount: 7, albumCount: 11 }, 'the real totals replace them once published');
  assert.equal(page.live.size, 0, 'no retry stays armed');
});

// FTC-GALLERY-STARTUP-005R: a pending-totals retry that lands as the first search is submitted
// re-filtered and redrew the whole gallery chrome, holding the search's requests and tree selection.
function loadSourceTotalsRetryRace() {
  const summary = { textContent: '' };
  const name = { textContent: '' };
  const bar = { offsetHeight: 54, dataset: {},
    querySelector: selector => selector === '[data-gallery-context-name]' ? name
      : selector === '[data-gallery-context-summary]' ? summary : null };
  const scroll = { scrollTop: 0, getBoundingClientRect: () => ({ top: 0 }), getClientRects: () => [{}] };
  const work = { fullChromeUpdates: 0, galleryFilterPasses: 0, controlUpdates: 0, galleryRenders: 0, sidebarRenders: 0 };
  const context = loadRuntime({
    state: { status: { inventory_mutation_revision: 42 }, gallery: {}, view: {
      loaded_library_categories: ['main_library', 'new_arrivals', 'hoard'],
      artist_count: 120,
      album_count: 900,
      artist_groups: [
        { artist: 'Root Artist A', albums: [{ key: 'a1', source: 'hoard' }, { key: 'a2', source: 'new_arrivals' }] },
        { artist: 'Root Artist B', albums: [{ key: 'b1', source: 'hoard' }] },
      ],
    } },
    document: {
      querySelectorAll: () => [],
      querySelector: selector => selector === '[data-gallery-bar-instance="gallery"]' ? bar : null,
      getElementById: id => id === 'albums-scroll' ? scroll : null,
    },
    renderArtistGroups: () => { work.galleryRenders += 1; },
    renderSidebar: () => { work.sidebarRenders += 1; },
    fetch: async () => ({ ok: true, json: async () => ({
      inventory_mutation_revision: 42,
      pending_source_scopes: [],
      source_totals_by_scope: Object.fromEntries(SOURCE_SCOPE_KEYS.map((key, index) => [key, {
        artist_count: key === 'hoard|new_arrivals' ? 7 : index,
        album_count: key === 'hoard|new_arrivals' ? 11 : index + 10,
      }])),
    }) }),
  });
  context.updateGalleryMainControls = () => { work.controlUpdates += 1; };
  context.state.gallery.mainState = context.createGalleryMainState({
    sources: { main_library: false, new_arrivals: true, hoard: true },
  });
  // The bar is drawn once while the hoard + new arrivals totals are still pending.
  context.updateGalleryMainChrome();
  const updateGalleryMainChrome = context.updateGalleryMainChrome;
  context.updateGalleryMainChrome = () => { work.fullChromeUpdates += 1; updateGalleryMainChrome(); };
  const getFilteredGalleryMainModel = context.getFilteredGalleryMainModel;
  context.getFilteredGalleryMainModel = () => { work.galleryFilterPasses += 1; return getFilteredGalleryMainModel(); };
  work.controlUpdates = 0;
  return { context, summary, work, updateGalleryMainChrome };
}

test('a pending source totals retry landing during a search submit leaves the search its main thread', async () => {
  const { context, summary, work, updateGalleryMainChrome } = loadSourceTotalsRetryRace();
  assert.equal(summary.textContent, '2 artists · 3 albums', 'the loaded counts show while the scope is pending');
  // The search has been submitted and its view request is in flight.
  context.state.busy = true;

  assert.equal(await context.prefetchGallerySourceTotalsForAllScopes(), true);

  assert.deepEqual(plain(context.state.gallery.sourceTotalsByScope['hoard|new_arrivals']), { artistCount: 7, albumCount: 11 });
  assert.deepEqual(work, { fullChromeUpdates: 0, galleryFilterPasses: 0, controlUpdates: 0, galleryRenders: 0, sidebarRenders: 0 },
    'the retry neither re-filters nor redraws the gallery, its controls, or the tree while the search runs');
  assert.equal(summary.textContent, '2 artists · 3 albums', 'the bar is left to the search');

  context.state.busy = false;
  updateGalleryMainChrome();
  assert.equal(summary.textContent, '7 artists · 11 albums', 'the next chrome update shows the published totals');
});

test('published source totals change only the gallery bar summary', async () => {
  const { context, summary, work } = loadSourceTotalsRetryRace();

  assert.equal(await context.prefetchGallerySourceTotalsForAllScopes(), true);

  assert.equal(summary.textContent, '7 artists · 11 albums');
  assert.deepEqual(work, { fullChromeUpdates: 0, galleryFilterPasses: 0, controlUpdates: 0, galleryRenders: 0, sidebarRenders: 0 });
});

test('bounded interaction: pending source totals keep one retry and stop at the same bound at any library size', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const episode = async (albums) => {
    const counter = createInteractionCounter();
    const page = loadPendingSourceTotalsPage({ albums, counter });
    return counter.measure(async () => {
      await Promise.all([
        page.context.prefetchGallerySourceTotalsForAllScopes(),
        page.context.prefetchGallerySourceTotalsForAllScopes(),
      ]);
      await page.fireAll();
      counter.count('timers', page.maxLive());
      assert.equal(page.live.size, 0, 'no retry stays armed');
    });
  };
  await measureScalePair({
    id: 'js:runtime/gallery-main-interactions.js#schedulePendingSourceTotalsRetry',
    small: 20,
    large: 14000,
    run: episode,
    budgets: { requests: 7, timers: 1, itemsVisited: 0 },
    growth: { metric: 'requests', largeMinusSmallMax: 0 },
  });
});

test('a source transition waits for its exact total instead of flashing the previous count', async () => {
  let releaseTotals;
  const totalsReady = new Promise(resolve => { releaseTotals = resolve; });
  const renders = [];
  const context = loadRuntime({
    state: { status: { inventory_mutation_revision: 42 }, gallery: {}, view: {
      loaded_library_categories: ['main_library', 'new_arrivals', 'hoard'],
      artist_count: 120,
      album_count: 900,
    } },
    window: { location: {}, history: {} },
    renderArtistGroups: options => renders.push(options),
  });
  context.state.gallery.mainState = context.createGalleryMainState();
  context.state.gallery.sourceTotalsRevision = 41;
  context.state.gallery.sourceTotalsByScope = {
    'hoard|new_arrivals': { artistCount: 99, albumCount: 99 },
  };
  context.prefetchGallerySourceTotalsForAllScopes = async () => {
    await totalsReady;
    context.state.gallery.sourceTotalsByScope['hoard|new_arrivals'] = {
      artistCount: 7,
      albumCount: 11,
    };
    return true;
  };

  const transition = context.transitionGalleryMain({
    type: 'toggle-source',
    source: 'main_library',
  });
  assert.equal(context.state.gallery.mainState.sources.main_library, true);
  assert.equal(renders.length, 0);

  releaseTotals();
  await transition;

  assert.equal(context.state.gallery.mainState.sources.main_library, false);
  assert.equal(renders.length, 1);
});
test('a source transition keeps its current state when exact totals stay stale', async () => {
  const renders = [];
  const context = loadRuntime({
    state: { status: { inventory_mutation_revision: 42 }, gallery: {}, view: {
      loaded_library_categories: ['main_library', 'new_arrivals', 'hoard'],
      artist_count: 120,
      album_count: 900,
    } },
    window: { location: {}, history: {} },
    renderArtistGroups: options => renders.push(options),
  });
  context.state.gallery.mainState = context.createGalleryMainState();
  context.state.gallery.sourceTotalsRevision = 41;
  context.prefetchGallerySourceTotalsForAllScopes = async () => false;

  assert.equal(await context.transitionGalleryMain({
    type: 'toggle-source',
    source: 'main_library',
  }), false);
  assert.equal(context.state.gallery.mainState.sources.main_library, true);
  assert.equal(renders.length, 0);
});
test('a hidden gallery keeps its bar context instead of resolving one from scrollTop 0', () => {
  // FTC-GALLERY-NAV-033: a mobile page hides the gallery, whose scrollTop then reads 0. A chrome
  // update in that time showed the top of the gallery's context, so Back painted a shorter bar.
  const name = { textContent: 'Synthetic Scale Artist 0207' };
  const summary = { textContent: '8 albums' };
  const bar = { offsetHeight: 98, dataset: { galleryContextKind: 'artist' },
    querySelector: selector => selector === '[data-gallery-context-name]' ? name
      : selector === '[data-gallery-context-summary]' ? summary : null };
  let laidOut = false;
  const scroll = { scrollTop: 0, getBoundingClientRect: () => ({ top: 0 }),
    getClientRects: () => (laidOut ? [{}] : []) };
  const context = loadRuntime({ state: { gallery: {}, view: {
    artist_count: 2, album_count: 2,
    artist_groups: [{ artist: 'First Root Artist', albums: [{ key: 'first', source: 'main_library' }] }],
  } }, document: {
    querySelectorAll: () => [],
    querySelector: selector => selector === '[data-gallery-bar-instance="gallery"]' ? bar : null,
    getElementById: id => id === 'albums-scroll' ? scroll : null,
  } });
  context.updateGalleryMainControls = () => {};
  context.state.gallery.mainState = context.createGalleryMainState();

  context.updateGalleryMainChrome();
  context.updateGalleryMainScrollContext();
  assert.equal(name.textContent, 'Synthetic Scale Artist 0207');
  assert.equal(bar.dataset.galleryContextKind, 'artist');

  laidOut = true;
  context.updateGalleryMainScrollContext();
  assert.notEqual(name.textContent, 'Synthetic Scale Artist 0207', 'a shown gallery resolves its context again');
});

test('partial bootstrap gallery chrome reports empty results after all sources are hidden', () => {
  const name = { textContent: '' };
  const summary = { textContent: '' };
  const bar = { offsetHeight: 54,
    querySelector: selector => selector === '[data-gallery-context-name]' ? name
      : selector === '[data-gallery-context-summary]' ? summary : null };
  const scroll = { scrollTop: 0, getBoundingClientRect: () => ({ top: 0 }) };
  const context = loadRuntime({ state: { gallery: {}, view: {
    initial_view_partial: true, artist_count: 120, album_count: 900,
    artist_groups: [{ artist: 'Preview artist', albums: [{ key: 'preview', source: 'main_library' }] }],
  } }, document: {
    querySelectorAll: () => [],
    querySelector: selector => selector === '[data-gallery-bar-instance="gallery"]' ? bar : null,
    getElementById: id => id === 'albums-scroll' ? scroll : null,
  } });
  context.updateGalleryMainControls = () => {};
  context.state.gallery.mainState = context.createGalleryMainState({
    sources: { main_library: false, new_arrivals: false, hoard: false },
  });
  context.updateGalleryMainChrome();
  assert.equal(summary.textContent, '0 artists · 0 albums');
});

test('gallery bar stays visible throughout active search transitions', () => {
  assert.match(bootstrapGalleryEventHandlersSource,
    /function updateGallerySearchDraftQuery\(nextQuery\)[\s\S]*?syncGalleryBarSearchVisibility\(\);/);
  const name = { textContent: '' };
  const summary = { textContent: '' };
  const bar = { hidden: false, offsetHeight: 54,
    querySelector: selector => selector === '[data-gallery-context-name]' ? name
      : selector === '[data-gallery-context-summary]' ? summary : null };
  const context = loadRuntime({ state: { gallery: {}, ui: { searchDraftQuery: '' }, view: {
    query: '', artist_groups: [],
  } }, document: {
    querySelectorAll: () => [],
    querySelector: selector => selector === '[data-gallery-bar-instance="gallery"]' ? bar : null,
    getElementById: id => id === 'albums-scroll' ? { scrollTop: 0, getBoundingClientRect: () => ({ top: 0 }) } : null,
  } });
  context.updateGalleryMainControls = () => {};
  context.state.gallery.mainState = context.createGalleryMainState();

  context.updateGalleryMainChrome();
  assert.equal(bar.hidden, false);

  context.state.ui.searchDraftQuery = 'neal morse';
  context.updateGalleryMainChrome();
  assert.equal(bar.hidden, false, 'Gallery header remains visible during search');

  context.state.ui.searchDraftQuery = '';
  context.state.view.query = 'neal morse';
  context.updateGalleryMainChrome();
  assert.equal(bar.hidden, false, 'Gallery header remains visible during search');

  context.state.ui.searchDraftQuery = 'neal morse';
  context.state.view.selected_artist = 'Neal Morse';
  context.syncGalleryBarSearchVisibility();
  assert.equal(bar.hidden, false, 'resolved artist links show the Gallery family controls even when q is retained');

  context.state.ui.searchDraftQuery = 'neal morse band';
  context.syncGalleryBarSearchVisibility();
  assert.equal(bar.hidden, false, 'Gallery header remains visible during search');

  context.state.ui.searchDraftQuery = '';
  context.state.view.selected_artist = '';
  context.state.view.query = '';
  context.updateGalleryMainChrome();
  assert.equal(bar.hidden, false, 'clearing search restores Gallery context');
});

test('server-rendered searches retain the gallery bar', () => {
  assert.match(indexTemplateSource,
    /gallery_bar\('Gallery'[^)]*aria_label='Gallery controls'\)/);
});

test('root gallery summary counts canonical albums once across artist credits after filtering', () => {
  const name = { textContent: '' };
  const summary = { textContent: '' };
  const bar = { offsetHeight: 54,
    querySelector: selector => selector === '[data-gallery-context-name]' ? name
      : selector === '[data-gallery-context-summary]' ? summary : null };
  const shared = { key: 'shared-release', album: 'Same title', source: 'main_library' };
  const distinctVersion = { key: 'distinct-release', album: 'Same title', source: 'hoard' };
  const context = loadRuntime({ state: { gallery: {}, view: {
    artist_count: 2, album_count: 2,
    artist_groups: [
      { artist: 'Lead', albums: [shared, distinctVersion] },
      { artist: 'Guest', albums: [{ ...shared }] },
    ],
  } }, document: {
    querySelectorAll: () => [],
    querySelector: selector => selector === '[data-gallery-bar-instance="gallery"]' ? bar : null,
    getElementById: id => id === 'albums-scroll' ? { scrollTop: 0, getBoundingClientRect: () => ({ top: 0 }) } : null,
  } });
  context.updateGalleryMainControls = () => {};
  context.state.gallery.mainState = context.createGalleryMainState();
  context.updateGalleryMainChrome();
  assert.equal(summary.textContent, '2 artists · 2 albums');
  assert.equal(context.getFilteredGalleryMainModel().totals.albumCount, 3,
    'card placements remain available to existing model consumers');
  context.state.gallery.mainState.sources.hoard = false;
  context.updateGalleryMainChrome();
  assert.equal(summary.textContent, '2 artists · 1 album');
  context.state.gallery.mainState.sources.main_library = false;
  context.updateGalleryMainChrome();
  assert.equal(summary.textContent, '0 artists · 0 albums');
});

test('root summary preserves unkeyed occurrences and selected-artist family totals', () => {
  const context = loadRuntime();
  const groups = [
    { artist: 'Lead', albums: [{ key: 'shared' }, { album: 'Untitled' }] },
    { artist: 'Guest', albums: [{ key: 'shared' }, { album: 'Untitled' }] },
  ];
  const mounted = { artistCount: 2, albumCount: 4 };
  const root = context.resolveGallerySummaryTotals({}, mounted, context.createGalleryMainState(), groups);
  assert.equal(root.albumCount, 3, 'missing keys must not collapse unrelated records');
  assert.equal(context.resolveGallerySummaryTotals({ selected_artist: 'Lead' }, mounted,
    context.createGalleryMainState(), groups), mounted);
});


test('family header contributes to panel width and never truncates the full family name', () => {
  assert.match(galleryMainCssSource, /\.artist-family-panel__title-row h2\s*\{[^}]*white-space:\s*normal;[^}]*overflow-wrap:\s*anywhere/);
  assert.doesNotMatch(galleryMainCssSource, /\.artist-family-panel > header\s*\{[^}]*contain:\s*inline-size/);
  assert.match(galleryMainCssSource, /\.artist-family-panel__heading p\s*\{[^}]*contain:\s*inline-size/);
});

test('family rows use available album art and retain independent pressed states', () => {
  const groups = [
    { artist: 'One', albums: [{}, { cover_url: '/cover/one' }] },
    { artist: 'Two', albums: [{ cover_url: '/cover/two' }] },
    { artist: 'Three', albums: [] },
  ];
  const context = loadRuntime({ state: { view: { selected_artist: 'One' } } });
  context.ensureGalleryMainState = () => ({ familySelectionExplicit: true, familyArtists: ['One', 'Two'] });
  context.getGalleryFamilyPanelModel = () => ({ groups });
  context.getGalleryFamilyPanelGroups = () => groups;
  const html = context.buildGalleryFamilyPanelBody();
  assert.equal((html.match(/aria-pressed="true"/g) || []).length, 2);
  assert.equal((html.match(/aria-pressed="false"/g) || []).length, 1);
  assert.match(html, /src="\/cover\/one"/);
  assert.match(html, /src="\/cover\/two"/);
  assert.match(html, /data-album-artbox-state="empty"/);
  assert.equal((html.match(/<button /g) || []).length, 3);
  assert.match(html, /artist-family-panel__primary-divider/);
  assert.doesNotMatch(html, /data-open-lightbox/);
});


test('Home keeps its context through density refreshes and returns to Gallery on a wide viewport', () => {
  const name = { textContent: '' }, summary = { textContent: '' };
  const bar = { hidden: false, offsetHeight: 54, dataset: {},
    querySelector: selector => selector === '[data-gallery-context-name]' ? name
      : selector === '[data-gallery-context-summary]' ? summary : null };
  const context = loadRuntime({ URL, window: { innerWidth: 390, location: { href: 'https://albumhaven.example/' } },
    state: { gallery: {}, ui: {}, view: { query: '', selected_artist: '', artist_groups: [], artist_count: 4, album_count: 8 } },
    document: {
    querySelectorAll: () => [],
      querySelector: selector => selector === '[data-gallery-bar-instance="gallery"]' ? bar : null,
      getElementById: id => id === 'albums-scroll' ? { scrollTop: 0, getBoundingClientRect: () => ({ top: 0 }) } : id === 'mobile-home' ? { dataset: { accountName: 'Rendref' } } : null,
    },
  });
  vm.runInContext('function usesMobilePageLayout() { return window.innerWidth <= 900; }', context);
  vm.runInContext(fs.readFileSync(path.join(runtimeRoot, 'mobile-home.js'), 'utf8'), context);
  context.updateGalleryMainControls = () => {};
  context.state.gallery.mainState = context.createGalleryMainState();
  context.updateGalleryMainChrome();
  assert.equal(name.textContent, 'Rendref');
  assert.equal(summary.textContent, '');
  context.state.gallery.mainState.view = 'cards';
  context.updateGalleryMainChrome();
  assert.equal(name.textContent, 'Rendref');
  assert.equal(bar.dataset.galleryContextKind, 'home');
  context.window.innerWidth = 1180;
  context.updateGalleryMainChrome();
  assert.equal(name.textContent, 'Gallery');
  assert.equal(bar.dataset.galleryContextKind, 'gallery');
});

// A series header's edit icon follows its i; a scroll re-render keeps the same icon, another
// series replaces it, and a header that is not one series' (or a viewer who may not change the type) has none.
test('U3: the series header edit icon follows the i, stays across re-renders and leaves with the series', () => {
  const nodes = {};
  const node = (html) => {
    const element = { html, dataset: {}, setAttribute() {}, remove() { delete nodes[key]; } };
    const key = /data-series-kind-edit/.test(html) ? 'kindEdit' : 'info';
    element.getAttribute = (name) => (html.match(new RegExp(`${name}="([^"]*)"`)) || [])[1] ?? null;
    nodes[key] = element;
  };
  const anchors = [];
  const insertAfter = (slot) => (position, html) => { anchors.push([slot, position]); node(html); };
  const name = { textContent: '', insertAdjacentHTML: insertAfter('name') };
  const summary = { textContent: '', innerHTML: '' };
  const bar = { hidden: false, offsetHeight: 54, dataset: {},
    querySelector: (selector) => ({ '[data-gallery-context-name]': name, '[data-gallery-context-summary]': summary,
      '[data-artist-info-trigger]': nodes.info && { ...nodes.info, insertAdjacentHTML: insertAfter('info') },
      '[data-series-kind-edit]': nodes.kindEdit }[selector] || null) };
  const series = (mbid, seriesName) => ({ mbid, name: seriesName, type_label: 'Album series' });
  const context = loadRuntime({ URL, window: { innerWidth: 1180, location: { href: 'https://albumhaven.example/' } },
    state: { gallery: {}, ui: {}, view: { query: '', selected_artist: '', selected_series: 'one', series: series('one', 'One'),
      artist_groups: [], artist_count: 1, album_count: 2 } },
    document: { querySelectorAll: () => [],
      querySelector: (selector) => (selector === '[data-gallery-bar-instance="gallery"]' ? bar : null),
      getElementById: (id) => (id === 'albums-scroll' ? { scrollTop: 0, getBoundingClientRect: () => ({ top: 0 }) } : null) },
  });
  let allowed = true;
  context.canReviewMusicBrainzCorrections = () => allowed;
  context.updateGalleryMainControls = () => {};
  context.state.gallery.mainState = context.createGalleryMainState();

  context.updateGalleryMainChrome();
  assert.equal(nodes.kindEdit.getAttribute('data-series-kind-edit'), 'one');
  assert.deepEqual(anchors.map(([slot]) => slot), ['name', 'info'], 'the i after the name, the edit icon after the i');
  const first = nodes.kindEdit;
  context.updateGalleryMainChrome();
  assert.equal(nodes.kindEdit, first, 'a re-render keeps the same icon');

  context.state.view.selected_series = 'two';
  context.state.view.series = series('two', 'Two');
  context.updateGalleryMainChrome();
  assert.equal(nodes.kindEdit.getAttribute('data-series-kind-edit'), 'two');

  allowed = false;
  context.updateGalleryMainChrome();
  assert.equal(nodes.kindEdit, undefined, 'no icon for a viewer who may not change the type');
  allowed = true;
  context.updateGalleryMainChrome();
  context.state.view.selected_series = '';
  context.state.view.series = null;
  context.updateGalleryMainChrome();
  assert.equal(nodes.kindEdit, undefined, 'an artist gallery header has no series edit icon');
});

test('sticky artist changes only after the complete label is hidden, including reverse scrolling', () => {
  const context = loadRuntime();
  const groups = [{ artist: 'Previous', albumCount: 2, top: 0, labelBottom: 40 },
    { artist: 'Wrapped artist', albumCount: 3, top: 200, labelBottom: 268 }];
  for (const [scrollTop, artist] of [[267, 'Previous'], [268, 'Wrapped artist'], [269, 'Wrapped artist'], [267, 'Previous']]) {
    assert.equal(context.resolveGalleryBarContext({ scrollTop, galleryBarBottom: 100, groups }).artist, artist);
  }
});

test('context sections measure actual wrapped labels and retain a virtual offscreen fallback', () => {
  const context = loadRuntime({
    virtualGrid: { sectionHeaderHeight: 52, sections: [
      { top: 200, group: { artist: 'Wrapped', albums: [{}] } },
      { top: 900, group: { artist: 'Offscreen', albums: [{}] } },
    ] },
    document: {
      getElementById: () => ({ scrollTop: 180, getBoundingClientRect: () => ({ top: 120 }) }),
      querySelectorAll: () => [{ dataset: { scrollArtist: 'Wrapped' },
        querySelector: () => ({ getBoundingClientRect: () => ({ bottom: 208 }) }) }],
    },
  });
  assert.deepEqual(plain(context.getGalleryMainContextSections()).map(section => section.labelBottom), [268, 952]);
});

test('pinch context keeps the current artist until the modeled next label crosses the header', () => {
  const sections = [
    { kind: 'artist', sectionKey: 'artist:first', top: 0, group: { artist: 'First', albums: [{}, {}] } },
    { kind: 'artist', sectionKey: 'artist:second', top: 400, group: { artist: 'Second', albums: [{}] } },
  ];
  const context = loadRuntime({
    virtualGrid: {
      sectionHeaderHeight: 52,
      sections,
      getRenderedSectionKey: section => section.sectionKey,
      _pinchPreview: {},
      pinchContextLabelBottom: section => ({ 'artist:first': 180, 'artist:second': 640 })[section.sectionKey],
    },
    document: {
      getElementById: () => ({ scrollTop: 500, getBoundingClientRect: () => ({ top: 100 }) }),
      querySelectorAll: () => [
        { dataset: { scrollArtist: 'First' }, querySelector: () => ({ getBoundingClientRect: () => ({ bottom: 900 }) }) },
        { dataset: { scrollArtist: 'Second' }, querySelector: () => ({ getBoundingClientRect: () => ({ bottom: 120 }) }) },
      ],
    },
  });

  const groups = plain(context.getGalleryMainContextSections());
  assert.deepEqual(groups.map(group => group.labelBottom), [180, 640], 'temporary transformed DOM labels cannot own pinch context');
  assert.equal(context.resolveGalleryBarContext({ scrollTop: 639, groups }).artist, 'First');
  assert.equal(context.resolveGalleryBarContext({ scrollTop: 640, groups }).artist, 'Second');
});

test('canonical parent Cards route does not fall back to an unrelated saved Rows default', () => {
  const mainState = {};
  const context = loadRuntime({ URL,
    window: { location: { href: 'https://example.test/?gallery_display=list' } },
    state: { gallery: { displayPreferences: { defaultGalleryDisplayMode: 'list' } } },
  });
  context.ensureGalleryMainState = () => mainState;
  context.syncGalleryMainStateFromLocation('/?surface=albums&artist=Northlight');
  assert.equal(mainState.view, 'cards');
  assert.equal(context.window.location.href, 'https://example.test/?gallery_display=list');
  // A normal reload/route sync still honors the explicit URL override; parent
  // restoration must not rewrite the existing local-view/history contract.
  context.syncGalleryMainStateFromLocation();
  assert.equal(mainState.view, 'list');
});

test('retained gallery chrome leaves unchanged Artist Family DOM untouched and still refreshes new context', () => {
  const writes = [];
  const tracked = (label, values) => new Proxy(values, {
    set(target, property, value) {
      writes.push(`${label}.${String(property)}`);
      target[property] = value;
      return true;
    },
  });
  const title = tracked('title', { textContent: 'Lead Family', title: 'Lead Family' });
  const total = tracked('total', { textContent: '2 albums' });
  const checkedAttributes = { 'aria-checked': 'false' };
  const combine = {
    disabled: false,
    getAttribute: name => checkedAttributes[name] ?? null,
    setAttribute(name, value) {
      writes.push(`combine.${name}`);
      checkedAttributes[name] = value;
    },
  };
  const panel = { style: { top: '72px' } };
  const name = { textContent: '' };
  const summary = { textContent: '' };
  let barBottom = 72;
  const bar = {
    offsetHeight: 54,
    getBoundingClientRect: () => ({ bottom: barBottom }),
    querySelector: selector => selector === '[data-gallery-context-name]' ? name
      : selector === '[data-gallery-context-summary]' ? summary : null,
  };
  const groups = [{ artist: 'Lead', albums: [{ key: 'one' }, { key: 'two' }] }];
  const body = tracked('body', { dataset: tracked('body.dataset', {}) });
  const elements = new Map([
    ['[data-gallery-bar-instance="gallery"]', bar],
    ['[data-gallery-family-panel-title]', title],
    ['[data-gallery-family-panel-total]', total],
    ['[data-gallery-family-panel-body]', body],
    ['[data-artist-family-panel]', panel],
  ]);
  let combineEnabled = false;
  let albumCount = 2;
  const context = loadRuntime({
    window: { innerWidth: 1440 },
    state: { gallery: {}, ui: { searchDraftQuery: 'Lead' }, view: {
      query: 'Lead', selected_artist: 'Lead', artist_groups: groups,
    } },
    getCombineSimilarArtistsPreference: () => combineEnabled,
    document: {
      querySelector: selector => elements.get(selector) || null,
      querySelectorAll: selector => selector === '[data-toggle-combine-similar-artists="1"]' ? [combine] : [],
      getElementById: id => id === 'albums-scroll' ? { scrollTop: 104 } : null,
    },
  });
  const mainState = context.ensureGalleryMainState();
  body.dataset.galleryRenderSignature = JSON.stringify({
    filters: mainState,
    groups: groups.map(group => [group.artist, group.albums.length]),
    family: '',
  });
  context.getFilteredGalleryMainModel = () => ({ groups, totals: { artistCount: 1, albumCount } });
  context.getGalleryFamilyPanelGroups = () => groups;
  context.getGalleryFamilyPanelModel = () => ({ totals: { albumCount } });
  context.getGalleryMainContextSections = () => [];
  context.hasGalleryArtistFamily = () => true;
  writes.length = 0;

  context.updateGalleryMainChrome();
  context.state.view.query = '';
  context.state.ui.searchDraftQuery = '';
  context.updateGalleryMainChrome();
  assert.deepEqual(writes, [], 'search clear and repeated chrome refreshes must not rewrite retained family DOM');
  assert.equal(name.textContent, 'Lead family');
  assert.equal(bar.hidden, false);

  context.state.view.selected_artist = 'Next';
  albumCount = 3;
  combineEnabled = true;
  barBottom = 80;
  context.updateGalleryMainChrome();
  assert.equal(name.textContent, 'Next family');
  assert.equal(title.textContent, 'Next Family');
  assert.equal(title.title, 'Next Family');
  assert.equal(total.textContent, '3 albums');
  assert.equal(checkedAttributes['aria-checked'], 'true');
  assert.equal(panel.style.top, '80px');
  assert.deepEqual(writes.sort(), ['combine.aria-checked', 'title.textContent', 'title.title', 'total.textContent']);

  context.state.view.selected_artist = '';
  context.updateGalleryMainControls();
  assert.equal(combine.disabled, true, 'no selected artist disables the family switch');
  assert.equal(checkedAttributes['aria-checked'], 'false');
});


function animatedFamilySurfaceRuntime() {
  const timers = new Map();
  let nextTimer = 0, hiddenWrites = 0, hidden = false;
  const listeners = new Map();
  const classes = new Set(['is-open']);
  const panel = {
    get hidden() { return hidden; },
    set hidden(value) { hiddenWrites++; hidden = value; },
    matches: selector => selector.includes('.artist-family-panel'),
    classList: { add: name => classes.add(name), remove: name => classes.delete(name), contains: name => classes.has(name) },
    setAttribute() {},
    addEventListener(type, fn) { listeners.set(type, fn); },
    removeEventListener(type, fn) { if (listeners.get(type) === fn) listeners.delete(type); },
  };
  const anchor = { setAttribute() {}, focus() {} };
  const context = loadRuntime({ state: { view: {}, ui: {} }, window: {
    matchMedia: () => ({ matches: false }),
    setTimeout(fn) { const id = ++nextTimer; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); },
  }, document: { getElementById: () => null } });
  context.focusGalleryMainSurface = () => {};
  context.positionArtistFamilyPanelEnvelope = () => {};
  context.panel = panel; context.anchor = anchor;
  vm.runInContext("galleryMainSurfaceController = createAnchoredSurfaceController(); galleryMainSurfaceController.activate({ key: 'artist-family', surface: panel, anchor });", context);
  return { context, panel, anchor, timers, listeners, hiddenWrites: () => hiddenWrites };
}

test('surface replacement finishes the departing family drawer before search suggestions activate', () => {
  const run = animatedFamilySurfaceRuntime();
  const suggestions = { matches: () => false, hidden: true, setAttribute() {}, classList: { add() {} } };
  run.context.openGalleryMainSurface('search-suggestions', run.anchor, suggestions);
  assert.equal(run.panel.hidden, true);
  assert.equal(suggestions.hidden, false);
  assert.equal(run.timers.size, 0);
  assert.equal(run.listeners.size, 0);
  assert.equal(run.hiddenWrites(), 1);
});

for (const completion of ['transitionend', 'timeout']) {
  test(`animated family dismissal completes once through ${completion}`, () => {
    const run = animatedFamilySurfaceRuntime();
    run.context.closeGalleryMainSurface(false);
    assert.equal(run.panel.hidden, false, 'ordinary dismissal retains its closing animation');
    const transition = run.listeners.get('transitionend');
    const timeout = [...run.timers.values()][0];
    if (completion === 'transitionend') transition(); else timeout();
    assert.equal(run.panel.hidden, true);
    assert.equal(run.timers.size, 0);
    assert.equal(run.listeners.size, 0);
    transition(); timeout();
    assert.equal(run.hiddenWrites(), 1, 'already queued callbacks must not mutate a finished drawer');
  });
}

test('reopening a family drawer cancels the earlier closing callbacks', () => {
  const run = animatedFamilySurfaceRuntime();
  run.context.closeGalleryMainSurface(false);
  const staleFinish = [...run.timers.values()][0];
  run.context.openGalleryMainSurface('artist-family', run.anchor, run.panel);
  assert.equal(run.timers.size, 0);
  assert.equal(run.listeners.size, 0);
  run.context.closeGalleryMainSurface(false);
  const writes = run.hiddenWrites();
  staleFinish();
  assert.equal(run.panel.hidden, false, 'a stale close cannot finish the new animation');
  assert.equal(run.hiddenWrites(), writes);
});

test('ID-012: each click on the Split Albums switch moves Show -> Separate -> Hide -> Show', () => {
  const context = loadRuntime();
  const state = { splitAlbums: 'show' };
  context.ensureGalleryMainState = () => state;
  const visited = [];
  for (let click = 0; click < 3; click += 1) {
    state.splitAlbums = context.resolveSplitAlbumsSwitchMode();
    visited.push(state.splitAlbums);
  }
  assert.deepEqual(visited, ['separate', 'hide', 'show']);
  assert.match(galleryMainCssSource, /data-switch-position="1"\] \.gallery-switch__track \{ background: color-mix\(in oklch, #4da3ff 72%, var\(--appearance-play, #4bc173\)\); \}/);
});

test('artist information links Discogs once, at the top, and shows no block of Discogs names or relations', () => {
  const start = galleryMainInteractionsSource.indexOf('function renderGalleryArtistInfo(');
  const rest = galleryMainInteractionsSource.slice(start);
  const builder = rest.slice(0, rest.search(/\r?\n}\r?\n/));
  assert.equal(builder.match(/buildGalleryArtistExternalLinksHtml\(/g)?.length, 1, 'the MusicBrainz and Discogs links are built once');
  assert.equal(builder.match(/\$\{links\}/g)?.length, 1, 'and stand in one place');
  assert.doesNotMatch(builder, /Discogs/, 'nothing else of Discogs is put into the window');
  // Real name, Member of, Formerly in, Also known as, Also written: read and drawn nowhere in the client.
  const client = galleryMainInteractionsSource + fs.readFileSync(path.join(runtimeRoot, 'discogs-information.js'), 'utf8');
  assert.doesNotMatch(client, /artists\/relationships|data-artist-info-discogs|Real name|Member of|Formerly in|Also known as|Also written/);
});

test('artist information links MusicBrainz and Discogs only for an accepted match, as icon and text', () => {
  const ButtonComponent = require('../../../music_app/static/js/button-component.js');
  const context = loadRuntime({ ButtonComponent, state: { view: { query: '' } } });
  const build = requireContract(context, 'buildGalleryArtistExternalLinksHtml');
  const mbid = 'c0926f5d-098c-4f29-a463-5489b43a273a';

  const links = build({
    artist_mbid: mbid,
    musicbrainz_url: `https://musicbrainz.org/artist/${mbid}`,
    discogs_url: 'https://www.discogs.com/artist/218108',
  }, 'Neal Morse');
  assert.match(links, new RegExp(`<a class="ui-external-link ui-external-link--musicbrainz" href="https://musicbrainz\.org/artist/${mbid}" target="_blank" rel="noopener noreferrer" aria-label="Open Neal Morse on MusicBrainz">`));
  assert.match(links, /ui-external-link__icon[^>]*aria-hidden="true"[\s\S]*?<span class="ui-external-link__text">MusicBrainz<\/span>/);
  assert.match(links, /href="https:\/\/www\.discogs\.com\/artist\/218108"[^>]*aria-label="Open Neal Morse on Discogs"[\s\S]*?>Discogs</);
  assert.doesNotMatch(links, /ui-button/, 'links are plain icon and text, not buttons');
  assert.match(links, /^<div class="ui-external-link-list"><a class="ui-external-link ui-external-link--musicbrainz"[\s\S]*<\/a><\/div>$/,
    'service links share one vertical list');

  assert.equal(build(null, 'Angra'), '', 'unresolved artists carry no projection and show no links');
  assert.doesNotMatch(build({ musicbrainz_url: `https://musicbrainz.org/artist/${mbid}` }, 'Angra'), /Discogs/);
  assert.equal(build({ musicbrainz_url: `http://127.0.0.1:5050/artist/${mbid}`, discogs_url: 'https://evil.example/artist/1' }, 'Angra'), '',
    'only the public MusicBrainz and Discogs artist pages are linked');
});

test('the artist panel ends its text with one disabled Open full page and lists service links below it', () => {
  assert.doesNotMatch(galleryMainCssSource, /\.artist-info-overlay__links :is\(a, button\)/);
  assert.doesNotMatch(galleryMainCssSource, /\.ui-external-link[^,{]*\{/, 'no page-local external link styling');
  const panelSources = galleryMainInteractionsSource + galleryMainComponentsSource + galleryMainStateSource + galleryMainCssSource + mobileLayoutCssSource;
  assert.doesNotMatch(panelSources, /Read more|Read less|data-artist-info-read-more|canReadMore|is-expanded|artist-info-overlay__actions|data-artist-info-full-page|buildArtistInfoOverlayHtml/,
    'no expand or collapse, no Read more, and no separate Full page action');

  assert.match(galleryMainInteractionsSource, /^const GALLERY_ARTIST_FULL_PAGE_LABEL = 'Open full page';$/m, 'one label constant');
  const builder = galleryMainInteractionsSource.slice(galleryMainInteractionsSource.indexOf('function renderGalleryArtistInfo('));
  assert.match(builder, /const fullPage = `<button type="button" class="artist-info-overlay__full-page" aria-disabled="true" disabled title="Artist pages are not available yet">\$\{GALLERY_ARTIST_FULL_PAGE_LABEL\}<\/button>`;/,
    'disabled for every artist, with the same title Full page had');
  assert.match(builder, /<p data-artist-info-summary\$\{isLongBiography \? ' data-artist-info-long' : ''\}>\$\{escapeHtml\(summary\)\} \$\{fullPage\}<\/p>\$\{biographySource\}\$\{links \? `<div class="artist-info-overlay__links">\$\{links\}<\/div>` : ''\}/,
    'the control is the last item of the text; the biography source, then the service links follow below it');
  // An artist matched under another name shows the MusicBrainz name as its title, with no
  // "Tagged as" line; a split artist lists its MusicBrainz artists.
  assert.match(builder, /<\/div>` : ''\}\$\{identities\}/);
  assert.doesNotMatch(galleryMainInteractionsSource, /Tagged as|data-artist-info-credit/);
  assert.match(builder, /<h2>\$\{escapeHtml\(displayName\)\}<\/h2>/);
  assert.match(builder, /scrollHeight <= summaryElement\.clientHeight \+ 1\) summaryElement\.removeAttribute\('data-artist-info-long'\)/,
    'text that fits in five lines gets no clamp or fade');

  const clamp = galleryMainCssSource.match(/\.artist-info-overlay__body \[data-artist-info-summary\]\[data-artist-info-long\]\s*\{([^}]*)\}/);
  assert.ok(clamp, 'a long biography is clamped');
  assert.match(clamp[1], /max-height:\s*7\.5em;\s*overflow:\s*hidden/, 'five 1.5-line-height lines');
  assert.match(galleryMainCssSource, /\[data-artist-info-long\] \.artist-info-overlay__full-page\s*\{[^}]*position:\s*absolute;[^}]*bottom:\s*0;[^}]*--artist-info-full-page-background:\s*linear-gradient\(to right, transparent, var\(--panel\) 2em\)/,
    'the clamped control sits at the end of line five over a fade in the panel colour of either theme');
  assert.match(galleryMainCssSource, /\[data-artist-info-long\] \.artist-info-overlay__full-page::before\s*\{\s*content:\s*"…";\s*display:\s*inline-block/);
  assert.doesNotMatch(galleryMainCssSource + mobileLayoutCssSource, /-webkit-line-clamp/, 'one clamp mechanism, on desktop and mobile');
  const disabled = galleryMainCssSource.match(/\.artist-info-overlay__full-page:disabled\s*\{([^}]*)\}/)[1];
  assert.match(disabled, /color:\s*color-mix\(in srgb, var\(--appearance-accent,[^)]*\)\) 45%, transparent\)/, 'dimmed like Full page was');
  assert.doesNotMatch(disabled, /opacity/, 'dimming the colour keeps the fade behind it opaque');
});

test('Loose Tracks opens only from the Custom Collections tree, never a separate GalleryBar button', () => {
  // Owner NAV-01: "that separate Loose tracks button ... freezes the app. get rid of it."
  const template = fs.readFileSync(path.join(__dirname, '../../../music_app/templates/index.html'), 'utf8');
  assert.doesNotMatch(template, /data-open-non-album-tracks="1"[^>]*data-library-wide="1"/);
  assert.doesNotMatch(template, /class="gallery-action-button"[^>]*aria-label="Loose Tracks"/);
});

test('a clicked gallery card shows no frame behind Album Details; keyboard focus still does', () => {
  // Owner 2026-11-15: "when clicking on the album and it opens the hover frame remains visible".
  for (const file of ['gallery-main.css', 'mobile-layout.css', 'runtime/non-album-and-player.css']) {
    const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css', file), 'utf8');
    assert.doesNotMatch(source, /\.album-card[^{,]*:focus-within/, `${file} frames a card after a mouse click`);
  }
  const shared = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/non-album-and-player.css'), 'utf8');
  assert.match(shared, /\.album-card:has\(:focus-visible\)(?:\s*,\s*[^{,]+)*\s*\{[^}]*border-color/);
});

test('bounded interaction: a GalleryBar refit visits only its own genres and keeps one size observer at any page size', async () => {
  const { createInteractionCounter, countedCollection, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const GENRES = 6;
  const refit = async (otherBars) => {
    const counter = createInteractionCounter();
    const observed = [];
    // The rest of the page: other bars' genres and the gallery's cards. Touching any of them is counted.
    const page = countedCollection(Array.from({ length: otherBars * (GENRES + 4) }, () => ({ hidden: false })), counter);
    const context = loadRuntime({
      document: { querySelectorAll: () => page, querySelector: () => null },
      window: { innerWidth: 390 },
      ResizeObserver: class {
        constructor(callback) {
          counter.count('observers');
          this.callback = callback;
        }

        observe(target) {
          observed.push([this, target]);
        }
      },
    });
    const pills = Array.from({ length: GENRES }, (_value, index) => ({
      hidden: false,
      getBoundingClientRect: () => ({ right: 40 * (index + 1) }),
    }));
    const genres = {
      getClientRects: () => [{}],
      getBoundingClientRect: () => ({ right: 120 }),
      querySelectorAll: () => countedCollection(pills, counter),
    };
    const name = { textContent: 'Kipelov', scrollWidth: 100, clientWidth: 100 };
    const bar = {
      clientWidth: 300,
      dataset: { galleryContextKind: 'artist' },
      classList: { add: () => {}, remove: () => {} },
      querySelector: selector => ({
        '[data-gallery-context-name]': name,
        '.gallery-bar__summary .gallery-bar__artist-genres': genres,
      }[selector] || null),
      querySelectorAll: () => countedCollection(pills, counter),
    };
    context.syncGalleryBarNameFit(bar, name); // the bar's first fit installs its observer
    const measured = await counter.measure(() => {
      bar.clientWidth = 301; // a new width refits once, through the bar's own observer
      observed[0][0].callback();
      assert.equal(pills.slice(3).every(pill => pill.hidden), true, 'genres past the line end are dropped whole');
    });
    assert.equal(counter.snapshot().observers, 1, 'one size observer exists across the first fit and the refit');
    assert.equal(observed.length, 1, 'the bar is observed once');
    return measured;
  };
  // One refit shows, then measures, each of the bar's own genres: 2 x 6 visits, none outside the bar.
  await measureScalePair({
    id: 'js:runtime/gallery-main-interactions.js#syncGalleryBarNameFit',
    small: 10,
    large: 1000,
    run: refit,
    budgets: { itemsVisited: 12, observers: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('choosing library-wide Loose Tracks in the phone drawer opens it and closes the drawer', () => {
  const calls = [];
  const item = { dataset: { libraryWide: '1' }, disabled: false, getAttribute: () => null };
  const context = loadRuntime({
    state: { view: {}, ui: {} },
    window: {},
    document: { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null },
    usesMobilePageLayout: () => true,
    openNonAlbumModal: options => calls.push(['open', options.libraryWide]),
    closeArtistsDrawer: () => calls.push(['close-drawer']),
  });
  context.handleGalleryMainClick({
    target: { closest: selector => (selector === '[data-open-non-album-tracks]' ? item : null) },
    preventDefault() {},
  });
  assert.deepEqual(calls, [['open', true], ['close-drawer']]);
});
