const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('mobile library-home navigation retires an open Loose Tracks page first', () => {
  const { context } = createContext();
  let retirements = 0;
  context.usesMobilePageLayout = () => true;
  context.prepareMobileGalleryNavigation = () => {
    retirements += 1;
    return true;
  };

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.equal(retirements, 1);
});

const helperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'bootstrap-gallery-event-handlers.js');
const helperSource = fs.readFileSync(helperPath, 'utf8');
const viewStateHelperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'view-state-helpers.js');
const viewStateHelperSource = fs.readFileSync(viewStateHelperPath, 'utf8');
const modalHelperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'modal-and-overlay-helpers.js');
const modalHelperSource = fs.readFileSync(modalHelperPath, 'utf8');
const galleryAlbumTypesPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'gallery-album-types.js');
const galleryMainStateHelperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'gallery-main-state.js');
const galleryMainStateHelperSource = fs.readFileSync(galleryMainStateHelperPath, 'utf8');

function createContext(options = {}) {
  const productionUrlContext = {
    URLSearchParams,
  };
  vm.createContext(productionUrlContext);
  vm.runInContext(viewStateHelperSource, productionUrlContext, { filename: viewStateHelperPath });
  let nextCoverLoadSuspensionToken = 8;
  const calls = {
    applyViewPayload: [],
    renderView: [],
    renderSidebar: 0,
    renderRelated: 0,
    renderLibraryLoader: [],
    renderArtistGroups: [],
    scheduleBrowserAnimationFrame: 0,
    pushBrowserViewState: [],
    fetchAndRender: [],
    buildApiUrl: [],
    buildApiUrlOptions: [],
    openAlbumInExplorer: [],
    resolveTrackModalDuplicateSourceAlbum: [],
    scheduledSearchCommits: [],
    closeArtistsDrawer: [],
    suspendSelectedArtistCoverLoadsForUserAction: 0,
    resumeSelectedArtistCoverLoadsAfterUserAction: [],
    deepCloneJson: 0,
    sequence: [],
    hideVersionContextMenu: 0,
    hideStatusContextMenu: 0,
    hideGalleryOptionsMenu: 0,
    renderGalleryOptionsMenu: 0,
    setCombineSimilarArtistsPreference: [],
    openNonAlbumTagEditor: 0,
    clearNonAlbumTrackSelection: 0,
    renderUtilityModalContent: 0,
    renderCoverLookupDrawer: 0,
    stopCoverLookupPollingIfIdle: 0,
    getSessionStorageItem: [],
    setSessionStorageItem: [],
    getReusableRootBrowseView: [],
    abandonScanPageForNavigation: [],
    committedSearchOperationOrder: [],
    triggerLibraryRefresh: [],
    cancelTrackModalAlbumDetailsPrewarms: 0,
    waveformPeakLoadSuspensions: [],
    waveformPeakLoadResumptions: [],
    albumDetailPrewarms: [],
    galleryFocusGlows: [],
    missingAlbumRemovalConfirms: [],
    resumeScanPageGalleryCoverLoads: 0,
    showToast: [],
  };
  const cachedRootView = options.cachedRootView || null;
  const cachedSelectedArtistView = options.cachedSelectedArtistView || null;
  const searchInput = {
    value: options.searchInputValue ?? '',
  };
  const trackModal = {
    hidden: options.trackModalHidden ?? true,
  };
  const context = {
    // Owned and tested by modal-and-overlay-helpers.js.
    canEditAlbumTags: album => Boolean(album?.allowed_actions?.['library.files.edit_tags']),
    window: {
      location: new URL(options.currentUrl || 'http://localhost/?surface=albums&artist=A.C.T'),
    },
    document: {
      getElementById(id) {
        if (id === 'search-input') return searchInput;
        if (id === 'track-modal') return trackModal;
        return null;
      },
      querySelectorAll(selector) {
        return selector === '.utility-loop-speed-menu'
          ? (options.utilityLoopSpeedMenus || [])
          : [];
      },
    },
    state: {
      status: options.status || {},
      view: {
        query: '',
        selected_artist: 'A.C.T',
        all_artists_active: false,
        gallery_scope: 'all',
        visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
        related_filter_artists: ['A.C.T'],
        primary_filter_active: true,
      },
      ui: {
        pendingSidebarSelectedArtist: '',
        pendingSidebarAllArtistsActive: false,
        pendingSearchCommitTimer: 0,
        pendingSearchClearOnBlur: false,
        searchDraftQuery: options.searchInputValue ?? '',
      },
      gallery: {
        menuOpen: Boolean(options.galleryMenuOpen),
        sidebarArtistsOverride: [{ artist: 'A.C.T', count: 1 }],
        sidebarShowAllArtistsOverride: true,
      },
      utility: {
        problemDropdownOpen: Boolean(options.problemDropdownOpen),
      },
      coverLookup: {
        drawerOpen: Boolean(options.coverLookupDrawerOpen),
      },
    },
    hideVersionContextMenu() {
      calls.hideVersionContextMenu += 1;
    },
    hideStatusContextMenu() {
      calls.hideStatusContextMenu += 1;
    },
    triggerLibraryRefresh(fullRescan) {
      calls.triggerLibraryRefresh.push(Boolean(fullRescan));
    },
    cancelTrackModalAlbumDetailsPrewarms() {
      calls.cancelTrackModalAlbumDetailsPrewarms += 1;
    },
    queueTrackModalAlbumDetailsPrewarm(albumKey) {
      calls.albumDetailPrewarms.push(albumKey);
    },
    scheduleGalleryFocusGlow(albumCard) {
      calls.galleryFocusGlows.push(albumCard);
    },
    updateLightboxDrag() {},
    hideGalleryFocusGlow() {},
    suspendPlayerWaveformPeakLoadsForForegroundView() {
      const suspension = { id: calls.waveformPeakLoadSuspensions.length + 1 };
      calls.waveformPeakLoadSuspensions.push(suspension);
      return suspension;
    },
    resumePlayerWaveformPeakLoadsAfterForegroundView(suspension) {
      calls.waveformPeakLoadResumptions.push(suspension);
      return Promise.resolve(null);
    },
    resumeScanPageGalleryCoverLoads() {
      calls.resumeScanPageGalleryCoverLoads += 1;
    },
    showToast(message, level, durationMs, runtimeOptions) {
      calls.showToast.push({ message, level, durationMs, runtimeOptions });
    },
    hideGalleryOptionsMenu() {
      calls.hideGalleryOptionsMenu += 1;
      context.state.gallery.menuOpen = false;
    },
    getCurrentGalleryPreferenceArtist() {
      return context.state.view.selected_artist;
    },
    getCombineSimilarArtistsPreference() {
      return context.combineSimilarArtistsPreference;
    },
    setCombineSimilarArtistsPreference(artist, enabled) {
      calls.setCombineSimilarArtistsPreference.push({ artist, enabled });
      context.combineSimilarArtistsPreference = enabled;
    },
    openNonAlbumTagEditor() {
      calls.openNonAlbumTagEditor += 1;
    },
    clearNonAlbumTrackSelection() {
      calls.clearNonAlbumTrackSelection += 1;
    },
    confirmMissingAlbumRemoval(album, runtimeOptions) {
      calls.missingAlbumRemovalConfirms.push({ album, runtimeOptions });
      return Promise.resolve(true);
    },
    renderGalleryOptionsMenu() {
      calls.renderGalleryOptionsMenu += 1;
    },
    renderUtilityModalContent() {
      calls.renderUtilityModalContent += 1;
    },
    renderCoverLookupDrawer() {
      calls.renderCoverLookupDrawer += 1;
    },
    stopCoverLookupPollingIfIdle() {
      calls.stopCoverLookupPollingIfIdle += 1;
    },
    getSessionStorageItem(key, fallback = '') {
      calls.getSessionStorageItem.push({ key, fallback });
      return context.sessionStorageItems.has(key)
        ? context.sessionStorageItems.get(key)
        : fallback;
    },
    setSessionStorageItem(key, value) {
      const result = options.sessionStorageWriteSucceeds !== false;
      calls.setSessionStorageItem.push({ key, value, result });
      if (result) context.sessionStorageItems.set(key, value);
      return result;
    },
    abandonScanPageForNavigation(runtimeOptions = {}) {
      const normalizedOptions = JSON.parse(JSON.stringify(runtimeOptions));
      calls.abandonScanPageForNavigation.push(normalizedOptions);
      calls.sequence.push('abandonScanPageForNavigation');
      const scanPageWasVisible = Boolean(
        context.state.ui.scanPageReturnContext
        || context.state.ui.forceScanPageVisible
      );
      context.state.ui.scanPageReturnContext = null;
      context.state.ui.forceScanPageVisible = false;
      if (runtimeOptions.clearSelection) {
        context.state.view = {
          ...context.state.view,
          selected_artist: '',
          all_artists_active: false,
          related_filter_artists: [],
          primary_filter_active: false,
          related_artists: [],
          primary_artist_groups: [],
          family_artist_groups: [],
        };
      }
      return scanPageWasVisible;
    },
    closeArtistsDrawer(options) {
      calls.closeArtistsDrawer.push(options || {});
    },
    overlayClickStartedOnOverlay() {
      return false;
    },
    renderSidebar() {
      calls.renderSidebar += 1;
      calls.sequence.push('renderSidebar');
    },
    renderRelated() {
      calls.renderRelated += 1;
    },
    renderLibraryLoader(status) {
      calls.renderLibraryLoader.push(status);
    },
    renderArtistGroups(runtimeOptions) {
      calls.renderArtistGroups.push(runtimeOptions);
    },
    scheduleBrowserAnimationFrame(callback) {
      calls.scheduleBrowserAnimationFrame += 1;
      if (typeof callback === 'function') callback();
      return 1;
    },
    applyViewPayload(payload, runtimeOptions) {
      calls.committedSearchOperationOrder.push('applyViewPayload');
      calls.applyViewPayload.push({ payload, runtimeOptions });
      context.state.view = {
        ...context.state.view,
        ...payload,
      };
    },
    renderView(runtimeOptions) {
      calls.renderView.push(runtimeOptions);
    },
    pushBrowserViewState(view) {
      calls.pushBrowserViewState.push(view);
    },
    getReusableRootBrowseView(view) {
      calls.getReusableRootBrowseView.push(JSON.parse(JSON.stringify(view)));
      return cachedRootView ? { ...cachedRootView } : null;
    },
    getReusableSelectedArtistBrowseView() {
      return cachedSelectedArtistView ? JSON.parse(JSON.stringify(cachedSelectedArtistView)) : null;
    },
    virtualGrid: {
      suspendSelectedArtistCoverLoadsForUserAction() {
        calls.committedSearchOperationOrder.push('suspendCoverLoads');
        calls.suspendSelectedArtistCoverLoadsForUserAction += 1;
        nextCoverLoadSuspensionToken += 1;
        return nextCoverLoadSuspensionToken;
      },
      resumeSelectedArtistCoverLoadsAfterUserAction(token) {
        calls.resumeSelectedArtistCoverLoadsAfterUserAction.push(token);
      },
    },
    buildApiUrl(view, runtimeOptions = {}) {
      calls.buildApiUrl.push(JSON.parse(JSON.stringify(view)));
      calls.buildApiUrlOptions.push(JSON.parse(JSON.stringify(runtimeOptions)));
      if (options.useProductionBuildApiUrl) {
        return productionUrlContext.buildApiUrl(view, runtimeOptions);
      }
      return '/view-data?artist=&gallery_scope=all&omit_sidebar=1';
    },
    resolveViewSurface: (view) => productionUrlContext.resolveViewSurface(view),
    buildSelectedArtistRuntimeArtistGroups(view, primaryGroups, familyGroups) {
      return [...(Array.isArray(primaryGroups) ? primaryGroups : []), ...(Array.isArray(familyGroups) ? familyGroups : [])];
    },
    resolveSidebarArtists(view, override) {
      if (Array.isArray(override) && override.length) return override;
      return Array.isArray(view?.artists_sidebar) ? view.artists_sidebar : [];
    },
    deepCloneJson(value) {
      calls.deepCloneJson += 1;
      return JSON.parse(JSON.stringify(value));
    },
    resolveTrackModalDuplicateSourceAlbum(button) {
      calls.resolveTrackModalDuplicateSourceAlbum.push(button);
      return { key: 'duplicate-source-album' };
    },
    openAlbumInExplorer(album) {
      calls.openAlbumInExplorer.push(album);
    },
    fetchAndRender(url, push, runtimeOptions) {
      calls.fetchAndRender.push({ url, push, runtimeOptions });
      calls.sequence.push('fetchAndRender');
      return typeof options.fetchAndRenderResult === 'function'
        ? options.fetchAndRenderResult(calls.fetchAndRender.length)
        : options.fetchAndRenderResult;
    },
    stopLightboxDrag() {},
    scheduleBrowserTimeout(callback, delay) {
      const timer = {
        id: calls.scheduledSearchCommits.length + 1,
        callback,
        delay,
        cleared: false,
      };
      calls.scheduledSearchCommits.push(timer);
      return timer.id;
    },
    clearBrowserTimeout(timeoutId) {
      const timer = calls.scheduledSearchCommits.find((entry) => entry.id === timeoutId);
      if (timer) timer.cleared = true;
    },
    sessionStorageItems: new Map(),
    combineSimilarArtistsPreference: options.combineSimilarArtistsPreference ?? true,
  };

  vm.createContext(context);
  vm.runInContext(fs.readFileSync(galleryAlbumTypesPath, 'utf8'), context, { filename: galleryAlbumTypesPath });
  vm.runInContext(galleryMainStateHelperSource, context, { filename: galleryMainStateHelperPath });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { context, calls };
}

test('album-card prewarm requires pointer movement instead of incidental layout hover', () => {
  const { context, calls } = createContext();
  const detailsButton = {
    getAttribute(name) {
      return name === 'data-album-key' ? 'hovered-album-key' : null;
    },
  };
  const albumCard = {
    querySelector(selector) {
      return selector === '.album-title-button[data-open-tracklist="1"][data-album-key]'
        ? detailsButton
        : null;
    },
  };

  const target = {
    closest(selector) {
      return selector === '.album-card' ? albumCard : null;
    },
  };

  context.handleGalleryBootstrapMouseOver({ target });

  assert.deepEqual(calls.albumDetailPrewarms, []);
  assert.deepEqual(calls.galleryFocusGlows, [albumCard]);

  context.handleGalleryBootstrapPointerMove({
    pointerType: 'mouse',
    target,
  });

  assert.deepEqual(calls.albumDetailPrewarms, ['hovered-album-key']);
});

test('touch movement never starts speculative album-detail hydration', () => {
  const { context, calls } = createContext();
  const detailsButton = {
    getAttribute(name) {
      return name === 'data-album-key' ? 'touch-album-key' : null;
    },
  };
  const albumCard = {
    querySelector() {
      return detailsButton;
    },
  };

  context.handleGalleryBootstrapPointerMove({
    pointerType: 'touch',
    target: {
      closest(selector) {
        return selector === '.album-card' ? albumCard : null;
      },
    },
  });

  assert.deepEqual(calls.albumDetailPrewarms, []);
});

test('touch long press opens the artist tree context menu and consumes the synthetic click', () => {
  const { context, calls } = createContext();
  const opened = [];
  const artistLink = {
    getAttribute(name) {
      return name === 'data-sidebar-artist' ? 'A Forest Of Stars' : null;
    },
  };
  const target = {
    closest(selector) {
      return selector === '[data-sidebar-artist]' ? artistLink : null;
    },
  };
  context.showArtistTreeContextMenu = (...args) => opened.push(args);

  context.handleGalleryBootstrapPointerDown({
    pointerType: 'touch',
    isPrimary: true,
    pointerId: 7,
    clientX: 42,
    clientY: 84,
    target,
  });

  const longPressTimer = calls.scheduledSearchCommits.find(({ delay }) => delay === 500);
  assert.ok(longPressTimer);
  longPressTimer.callback();
  assert.deepEqual(opened, [[42, 84, 'A Forest Of Stars']]);

  let pointerUpPrevented = false;
  context.handleGalleryBootstrapPointerUp({
    pointerId: 7,
    preventDefault() { pointerUpPrevented = true; },
  });
  assert.equal(pointerUpPrevented, true);

  let clickPrevented = false;
  let clickStopped = false;
  assert.equal(context.consumeArtistTreeLongPressClick({
    target,
    preventDefault() { clickPrevented = true; },
    stopPropagation() { clickStopped = true; },
  }), true);
  assert.equal(clickPrevented, true);
  assert.equal(clickStopped, true);
});

test('touch long press opens the album card context menu and consumes the synthetic click', () => {
  const { context, calls } = createContext();
  const album = { key: 'broadcast::tender-buttons' };
  const opened = [];
  const trigger = {
    getAttribute(name) {
      return name === 'data-album-key' ? album.key : null;
    },
  };
  const card = { querySelector: () => trigger };
  const target = {
    closest(selector) {
      return selector === '.album-card' ? card : null;
    },
  };
  context.resolveGalleryCardAlbum = key => (key === album.key ? album : null);
  context.showAlbumCardContextMenu = (...args) => opened.push(args);

  context.handleGalleryBootstrapPointerDown({
    pointerType: 'touch',
    isPrimary: true,
    pointerId: 8,
    clientX: 21,
    clientY: 63,
    target,
  });
  const longPressTimer = calls.scheduledSearchCommits.find(({ delay }) => delay === 500);
  assert.ok(longPressTimer);
  longPressTimer.callback();
  assert.deepEqual(opened, [[21, 63, album]]);

  let pointerUpPrevented = false;
  context.handleGalleryBootstrapPointerUp({
    pointerId: 8,
    preventDefault() { pointerUpPrevented = true; },
  });
  assert.equal(pointerUpPrevented, true);

  let clickPrevented = false;
  let clickStopped = false;
  assert.equal(context.consumeAlbumCardLongPressClick({
    target,
    preventDefault() { clickPrevented = true; },
    stopPropagation() { clickStopped = true; },
  }), true);
  assert.equal(clickPrevented, true);
  assert.equal(clickStopped, true);
});

test('a second finger cancels a waiting album card long press: a held pinch opens no menu', () => {
  const { context, calls } = createContext();
  const album = { key: 'quiet-harbor::night-atlas' };
  const opened = [];
  const trigger = { getAttribute: name => (name === 'data-album-key' ? album.key : null) };
  const card = { querySelector: () => trigger };
  const target = { closest: selector => (selector === '.album-card' ? card : null) };
  context.resolveGalleryCardAlbum = key => (key === album.key ? album : null);
  context.showAlbumCardContextMenu = (...args) => opened.push(args);

  context.handleGalleryBootstrapPointerDown({ pointerType: 'touch', isPrimary: true, pointerId: 8, clientX: 140, clientY: 280, target });
  const longPressTimer = calls.scheduledSearchCommits.find(({ delay }) => delay === 500);
  assert.ok(longPressTimer);
  context.handleGalleryBootstrapPointerDown({ pointerType: 'touch', isPrimary: false, pointerId: 9, clientX: 250, clientY: 280, target });

  assert.equal(longPressTimer.cleared, true);
  longPressTimer.callback();
  assert.deepEqual(opened, []);
  assert.equal(calls.scheduledSearchCommits.filter(({ delay }) => delay === 500).length, 1);
});

test('scroll movement cancels an artist tree long press before the menu opens', () => {
  const { context, calls } = createContext();
  const opened = [];
  const artistLink = {
    getAttribute(name) {
      return name === 'data-sidebar-artist' ? 'Broadcast' : null;
    },
  };
  const target = {
    closest(selector) {
      return selector === '[data-sidebar-artist]' ? artistLink : null;
    },
  };
  context.showArtistTreeContextMenu = (...args) => opened.push(args);

  context.handleGalleryBootstrapPointerDown({
    pointerType: 'touch',
    isPrimary: true,
    pointerId: 9,
    clientX: 10,
    clientY: 10,
    target,
  });
  const longPressTimer = calls.scheduledSearchCommits.find(({ delay }) => delay === 500);
  context.handleGalleryBootstrapPointerMove({
    pointerType: 'touch',
    pointerId: 9,
    clientX: 10,
    clientY: 30,
    target,
  });

  assert.equal(longPressTimer.cleared, true);
  longPressTimer.callback();
  assert.deepEqual(opened, []);
});

test('Album Details cover controls delegate browsing without saving', () => {
  const calls = [];
  const context = {
    document: { getElementById: () => null },
    state: { relatedExpanded: false, versionPicker: {} },
    handleGalleryMainClick: () => false,
    hideVersionContextMenu() {},
    overlayClickStartedOnOverlay: () => false,
    browseTrackModalSelectedCover(value, options) { calls.push({ value, options }); },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const fire = (selector, attributes, classNames = []) => {
    const button = {
      classList: { contains: (name) => classNames.includes(name) },
      getAttribute: (name) => attributes[name] || '',
    };
    let prevented = false;
    context.handleGalleryBootstrapClick({
      preventDefault() { prevented = true; },
      target: { closest: (candidate) => (candidate === selector ? button : null) },
    });
    assert.equal(prevented, true);
  };

  fire('[data-album-details-cover-index]', { 'data-album-details-cover-index': '2' });
  fire('[data-album-details-cover-step]', { 'data-album-details-cover-step': '-1' });

  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [
    { value: 2, options: { absolute: true } },
    { value: -1 },
  ]);
});

test('handleGalleryBootstrapClick opens all loose tracks in the tag editor', () => {
  const { context, calls } = createContext();
  let prevented = false;

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '[data-open-non-album-tag-editor="1"]' ? {} : null;
      },
    },
    preventDefault() {
      prevented = true;
    },
  });

  assert.equal(prevented, true);
  assert.equal(calls.openNonAlbumTagEditor, 1);
});

test('handleGalleryBootstrapClick clears Loose Tracks selection in one click', () => {
  const { context, calls } = createContext();
  let prevented = false;

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '[data-clear-non-album-track-selection="1"]' ? {} : null;
      },
    },
    preventDefault() { prevented = true; },
  });

  assert.equal(prevented, true);
  assert.equal(calls.clearNonAlbumTrackSelection, 1);
});

test('selecting a related artist clears an active primary-only family filter', () => {
  const { context, calls } = createContext();
  const localFilterCalls = [];
  context.state.view = {
    ...context.state.view,
    related_filter_artists: [],
    primary_filter_active: true,
  };
  context.applyLocalRelatedArtistFilter = (relatedArtists, options) => {
    localFilterCalls.push({
      relatedArtists: [...relatedArtists],
      options: { ...(options || {}) },
    });
    return false;
  };
  context.buildUrl = context.buildApiUrl;
  const chip = {
    getAttribute(name) {
      return name === 'data-related-artist' ? 'Vitaliy Dubinin' : '';
    },
  };

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '[data-related-artist]' ? chip : null;
      },
    },
    preventDefault() {},
  });

  assert.deepEqual(localFilterCalls, [{
    relatedArtists: ['Vitaliy Dubinin'],
    options: { primary_filter_active: false },
  }]);
  assert.equal(calls.buildApiUrl[0].primary_filter_active, false);
  assert.deepEqual(calls.buildApiUrl[0].related_filter_artists, ['Vitaliy Dubinin']);
});

test('unselecting the last related artist leaves primary-filter ownership to local view state', () => {
  const { context } = createContext();
  const localFilterCalls = [];
  context.state.view = {
    ...context.state.view,
    related_filter_artists: ['Vitaliy Dubinin'],
    primary_filter_active: false,
  };
  context.applyLocalRelatedArtistFilter = (relatedArtists, options) => {
    localFilterCalls.push({
      relatedArtists: [...relatedArtists],
      options: { ...(options || {}) },
    });
    return true;
  };
  const chip = {
    getAttribute(name) {
      return name === 'data-related-artist' ? 'Vitaliy Dubinin' : '';
    },
  };

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '[data-related-artist]' ? chip : null;
      },
    },
    preventDefault() {},
  });

  assert.deepEqual(localFilterCalls, [{
    relatedArtists: [],
    options: {},
  }]);
});

test('openNonAlbumTagEditor closes its Loose Tracks page and hands every displayed track to Edit Tags', () => {
  const { context } = createContext();
  const tracks = [
    { path: 'C:/Music/A/one.mp3', title: 'One', album_artist: 'A', exception_type: 'Non-album rarity' },
    { path: 'C:/Music/A/two.mp3', title: 'Two', album_artist: 'A', exception_type: 'Interview' },
  ];
  const calls = [];
  let closes = 0;
  context.state.view.non_album_tracks = tracks;
  context.state.view.selected_artist = 'A';
  vm.runInContext(modalHelperSource, context, { filename: modalHelperPath });
  context.closeNonAlbumModal = () => { closes += 1; calls.push({ name: 'close' }); };
  context.openTagEditor = (album, options) => calls.push({ name: 'open', album, options });

  context.openNonAlbumTagEditor();

  // As on main: the page closes before the editor opens, so it never covers what the save leads to.
  assert.equal(closes, 1);
  assert.deepEqual(calls.map((call) => call.name), ['close', 'open']);
  calls.shift();
  assert.equal(calls[0].name, 'open');
  assert.deepEqual(Array.from(calls[0].album.tracks), tracks);
  assert.equal(calls[0].album.name, '');
  assert.equal(calls[0].album.album_artist, '');
  assert.equal(calls[0].album.tag_editor_title, 'Non-album tracks');
  assert.equal(calls[0].album.tag_editor_collection, true);
  assert.deepEqual({ ...calls[0].options }, { tracksMode: 'all' });
});

test('openNonAlbumTagEditor keeps member paths private while reusing the existing editor', () => {
  const { context } = createContext();
  const track = {
    media_ref: 'opaque-resume-token',
    playback_ref: 'opaque-playback-ref',
    title: 'Path-free song',
    album_artist: 'A',
  };
  const calls = [];
  context.state.view.non_album_tracks = [track];
  context.state.view.selected_artist = 'A';
  vm.runInContext(modalHelperSource, context, { filename: modalHelperPath });
  context.closeNonAlbumModal = () => {};
  context.openTagEditor = (album, options) => calls.push({ album, options });

  context.openNonAlbumTagEditor();

  assert.equal(calls[0].album.tracks[0].path, 'opaque-resume-token');
  assert.equal(calls[0].album.tracks[0].media_ref, 'opaque-resume-token');
  assert.equal(JSON.stringify(calls[0]).includes('C:/'), false);
});

test('openNonAlbumTagEditor hands only selected loose tracks to the existing editor', () => {
  const { context } = createContext();
  const tracks = [
    { path: 'C:/Music/A/one.mp3', title: 'One', album_artist: 'A' },
    { path: 'C:/Music/A/two.mp3', title: 'Two', album_artist: 'A' },
  ];
  const calls = [];
  context.state.view.non_album_tracks = tracks;
  context.state.view.selected_artist = 'A';
  vm.runInContext(modalHelperSource, context, { filename: modalHelperPath });
  context.nonAlbumTrackSelectionController = {
    getSelectedPaths: () => ['C:/Music/A/two.mp3'],
  };
  context.closeNonAlbumModal = () => {};
  context.openTagEditor = (album, options) => calls.push({ album, options });

  context.openNonAlbumTagEditor();

  assert.deepEqual(Array.from(calls[0].album.selected_track_paths), ['C:/Music/A/two.mp3']);
  assert.deepEqual({ ...calls[0].options }, { tracksMode: 'selected' });
});

function submitSearch(context, query) {
  context.document.getElementById('search-input').value = query;
  context.handleGalleryBootstrapSearchSubmit({ preventDefault() {} });
}

function createAllArtistsEvent({ libraryHome = false } = {}) {
  const button = {
    getAttribute(name) {
      return name === 'data-library-home' && libraryHome ? '1' : null;
    },
  };
  let prevented = false;
  const event = {
    target: {
      closest(selector) {
        return selector === '[data-sidebar-all-artists="1"]' ? button : null;
      },
    },
    preventDefault() {
      prevented = true;
    },
  };
  return {
    event,
    wasPrevented() {
      return prevented;
    },
  };
}

test('busy scan indicator click stays inert while status polling catches up', () => {
  const { context, calls } = createContext({ status: {} });
  const indicator = {
    classList: {
      contains(className) {
        return className === 'is-busy';
      },
    },
  };

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '#scan-indicator' ? indicator : null;
      },
    },
    preventDefault() {},
  });

  assert.equal(calls.hideStatusContextMenu, 1);
  assert.deepEqual(calls.triggerLibraryRefresh, []);
});

function createHomeEvent() {
  const button = {};
  let prevented = false;
  return {
    event: {
      target: {
        closest(selector) {
          return selector === '[data-sidebar-home="1"]' ? button : null;
        },
      },
      preventDefault() {
        prevented = true;
      },
    },
    wasPrevented() {
      return prevented;
    },
  };
}

test('rapid lightbox wheel input keeps one stable untransformed zoom origin', () => {
  const { context } = createContext();
  const zoomCalls = [];
  let rectReads = 0;
  const image = {
    style: {},
    dataset: {},
    classList: {
      toggle() {},
    },
    getBoundingClientRect() {
      rectReads += 1;
      return rectReads === 1
        ? { left: 100, top: 100, width: 200, height: 200 }
        : { left: 60, top: 70, width: 360, height: 340 };
    },
  };
  context.state.lightbox = {
    zoom: 1,
    panX: 0,
    panY: 0,
    dragging: false,
    zoomBasisRect: null,
    zoomOriginX: 50,
    zoomOriginY: 50,
  };
  context.document.getElementById = (id) => (
    id === 'image-lightbox' ? { hidden: false } : null
  );
  vm.runInContext(modalHelperSource, context, { filename: modalHelperPath });
  context.getLightboxElements = () => ({ image });
  const setProductionLightboxZoom = context.setLightboxZoom;
  context.setLightboxZoom = (zoom, options) => {
    setProductionLightboxZoom(zoom, options);
    zoomCalls.push({ zoom: context.state.lightbox.zoom, ...options });
  };
  const event = {
    target: {
      closest(selector) {
        return selector === '#image-lightbox-image' ? image : null;
      },
    },
    clientX: 200,
    clientY: 200,
    deltaY: -120,
    preventDefault() {},
  };

  for (let index = 0; index < 4; index += 1) {
    context.handleGalleryBootstrapWheel(event);
  }

  assert.equal(rectReads, 1, 'in-flight transformed rectangles must not alter later wheel anchors');
  assert.deepEqual(JSON.parse(JSON.stringify(zoomCalls)), [
    { zoom: 1.2, originX: 50, originY: 50 },
    { zoom: 1.4, originX: 50, originY: 50 },
    { zoom: 1.6, originX: 50, originY: 50 },
    { zoom: 1.8, originX: 50, originY: 50 },
  ]);
  assert.equal(image.dataset.lightboxZoom, '1.8');
  assert.equal(image.dataset.lightboxTargetTransform, 'translate(0px, 0px) scale(1.8)');
  assert.equal(image.dataset.lightboxTargetOrigin, '50% 50%');

  context.state.lightbox.panX = 20;
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.getStableLightboxZoomOrigin(image, 200, 200))),
    { originX: 44.444444, originY: 50 },
    'the deterministic target rectangle must retain cursor-relative zoom after panning',
  );
  assert.equal(rectReads, 1);
});

test('lightbox double click zooms into the selected image point and toggles back out', () => {
  const { context } = createContext();
  let prevented = 0;
  const image = {
    style: {},
    dataset: {},
    classList: {
      toggle() {},
    },
    getBoundingClientRect() {
      return { left: 100, top: 50, width: 200, height: 100 };
    },
  };
  context.state.lightbox = {
    zoom: 1,
    panX: 0,
    panY: 0,
    dragging: false,
    zoomBasisRect: null,
    zoomOriginX: 50,
    zoomOriginY: 50,
  };
  context.document.getElementById = (id) => (
    id === 'image-lightbox' ? { hidden: false } : null
  );
  vm.runInContext(modalHelperSource, context, { filename: modalHelperPath });
  context.getLightboxElements = () => ({ image });
  const event = {
    target: {
      closest(selector) {
        return selector === '#image-lightbox-image' ? image : null;
      },
    },
    clientX: 150,
    clientY: 75,
    preventDefault() {
      prevented += 1;
    },
  };

  assert.equal(context.handleGalleryBootstrapDoubleClick(event), true);
  assert.equal(context.state.lightbox.zoom, 2);
  assert.equal(image.style.transformOrigin, '25% 25%');
  assert.equal(image.style.transform, 'translate(0px, 0px) scale(2)');

  assert.equal(context.handleGalleryBootstrapDoubleClick(event), true);
  assert.equal(context.state.lightbox.zoom, 1);
  assert.equal(image.style.transformOrigin, '50% 50%');
  assert.equal(image.style.transform, 'translate(0px, 0px) scale(1)');
  assert.equal(prevented, 2);
});

test('lightbox touch double tap repeatedly toggles point zoom without native double-click duplication', () => {
  const { context } = createContext();
  const image = {
    style: {},
    dataset: {},
    classList: {
      toggle() {},
    },
    getBoundingClientRect() {
      return { left: 100, top: 50, width: 200, height: 100 };
    },
  };
  context.state.lightbox = {
    zoom: 1,
    panX: 0,
    panY: 0,
    dragging: false,
    zoomBasisRect: null,
    zoomOriginX: 50,
    zoomOriginY: 50,
  };
  context.document.getElementById = (id) => (
    id === 'image-lightbox' ? { hidden: false } : null
  );
  vm.runInContext(modalHelperSource, context, { filename: modalHelperPath });
  context.getLightboxElements = () => ({ image });
  context.startLightboxDrag = () => {};
  const touch = (timeStamp) => ({
    target: {
      closest(selector) {
        return selector === '#image-lightbox-image' ? image : null;
      },
    },
    pointerId: 7,
    pointerType: 'touch',
    isPrimary: true,
    clientX: 150,
    clientY: 75,
    timeStamp,
    preventDefault() {},
  });
  const doubleTap = (firstTimeStamp) => {
    const first = touch(firstTimeStamp);
    context.handleGalleryBootstrapPointerDown(first);
    context.handleGalleryBootstrapPointerUp(first);
    const second = touch(firstTimeStamp + 120);
    context.handleGalleryBootstrapPointerDown(second);
    context.handleGalleryBootstrapPointerUp(second);
    return second;
  };

  const firstDoubleTap = doubleTap(100);
  assert.equal(context.state.lightbox.zoom, 2);
  assert.equal(image.style.transformOrigin, '25% 25%');
  context.handleGalleryBootstrapDoubleClick(firstDoubleTap);
  assert.equal(context.state.lightbox.zoom, 2, 'synthetic dblclick must not undo the touch gesture');

  doubleTap(700);
  assert.equal(context.state.lightbox.zoom, 1);
  assert.equal(image.style.transformOrigin, '50% 50%');
});

/** An open lightbox whose fitted picture spans 100..300 x 50..150 on screen, for touch gestures. */
function createPinchLightbox() {
  const { context } = createContext();
  const image = {
    style: {},
    dataset: {},
    classList: { toggle() {} },
    getBoundingClientRect() {
      return { left: 100, top: 50, width: 200, height: 100 };
    },
  };
  context.state.lightbox = {
    zoom: 1, panX: 0, panY: 0, dragging: false, zoomBasisRect: null, zoomOriginX: 50, zoomOriginY: 50,
  };
  context.document.getElementById = (id) => (
    id === 'image-lightbox' ? { hidden: false } : id === 'image-lightbox-image' ? image : null);
  vm.runInContext(modalHelperSource, context, { filename: modalHelperPath });
  context.getLightboxElements = () => ({ image });
  let timeStamp = 1000;
  // Fingers outside the picture (x < 100 or x > 300) land on the dark view around it.
  const finger = (pointerId, clientX, clientY) => ({
    target: { closest: (selector) => (selector === '#image-lightbox' || (selector === '#image-lightbox-image'
      && clientX >= 100 && clientX <= 300) ? image : null) },
    pointerId, pointerType: 'touch', isPrimary: pointerId === 1, clientX, clientY,
    timeStamp: (timeStamp += 16), preventDefault() {},
  });
  /** Where the picture's untransformed point (x, y) is on screen now. */
  const onScreen = (x, y) => {
    const { zoom, panX, panY, zoomOriginX, zoomOriginY } = context.state.lightbox;
    const ox = 100 + (200 * zoomOriginX) / 100;
    const oy = 50 + (100 * zoomOriginY) / 100;
    return { x: ox + panX + zoom * (x - ox), y: oy + panY + zoom * (y - oy) };
  };
  return { context, image, finger, onScreen };
}

test('spreading two fingers zooms the picture in around the point between them, never the page', () => {
  const { context, finger, onScreen } = createPinchLightbox();
  const down = [finger(1, 140, 75), finger(2, 160, 75)];
  down.forEach((event) => context.handleGalleryBootstrapPointerDown(event));
  context.handleGalleryBootstrapPointerMove(finger(1, 120, 75));
  context.handleGalleryBootstrapPointerMove(finger(2, 180, 75));

  assert.equal(context.state.lightbox.zoom, 3);
  const anchored = onScreen(150, 75);
  assert.ok(Math.abs(anchored.x - 150) < 0.001 && Math.abs(anchored.y - 75) < 0.001,
    `the point between the fingers stays under them: ${JSON.stringify(anchored)}`);

  // A third finger moves nothing.
  const pan = [context.state.lightbox.panX, context.state.lightbox.panY];
  context.handleGalleryBootstrapPointerDown(finger(3, 200, 120));
  context.handleGalleryBootstrapPointerMove(finger(3, 260, 140));
  assert.deepEqual([context.state.lightbox.zoom, context.state.lightbox.panX, context.state.lightbox.panY], [3, ...pan]);
  context.handleGalleryBootstrapPointerUp(finger(3, 260, 140));
  // The two fingers still down go on pinching.
  context.handleGalleryBootstrapPointerMove(finger(2, 210, 75));
  assert.equal(context.state.lightbox.zoom, 4.5);
  context.handleGalleryBootstrapPointerMove(finger(2, 180, 75));
  assert.equal(context.state.lightbox.zoom, 3);

  context.handleGalleryBootstrapPointerUp(finger(2, 180, 75));
  context.handleGalleryBootstrapPointerUp(finger(1, 120, 75));
  assert.equal(context.state.lightbox.zoom, 3, 'the zoom stays once the fingers lift');
  assert.equal(context.state.lightbox.dragging, false);
});

test('pinching in zooms out, and letting go below fit snaps back to fit; spreading stops at 5x', () => {
  const { context, finger } = createPinchLightbox();
  context.handleGalleryBootstrapPointerDown(finger(1, 90, 75));
  context.handleGalleryBootstrapPointerDown(finger(2, 310, 75));
  context.handleGalleryBootstrapPointerMove(finger(1, -500, 75));
  context.handleGalleryBootstrapPointerMove(finger(2, 810, 75));
  assert.equal(context.state.lightbox.zoom, 5, 'never past 5x, with the fingers beyond the fitted picture');

  context.handleGalleryBootstrapPointerMove(finger(1, 149, 75));
  context.handleGalleryBootstrapPointerMove(finger(2, 151, 75));
  context.handleGalleryBootstrapPointerUp(finger(1, 149, 75));
  context.handleGalleryBootstrapPointerUp(finger(2, 151, 75));
  assert.equal(context.state.lightbox.zoom, 1);
  assert.equal(context.state.lightbox.panX, 0);
  assert.equal(context.state.lightbox.panY, 0);
});

test('two fingers moved together pan the zoomed picture, and a pinch is never taken for a tap', () => {
  const { context, finger, onScreen } = createPinchLightbox();
  context.handleGalleryBootstrapPointerDown(finger(1, 140, 75));
  context.handleGalleryBootstrapPointerDown(finger(2, 160, 75));
  context.handleGalleryBootstrapPointerMove(finger(1, 130, 75));
  context.handleGalleryBootstrapPointerMove(finger(2, 170, 75));
  assert.equal(context.state.lightbox.zoom, 2);
  const before = onScreen(150, 75);

  context.handleGalleryBootstrapPointerMove(finger(1, 130, 95));
  context.handleGalleryBootstrapPointerMove(finger(2, 170, 95));
  assert.equal(context.state.lightbox.zoom, 2);
  const after = onScreen(150, 75);
  assert.ok(Math.abs(after.y - before.y - 20) < 0.001 && Math.abs(after.x - before.x) < 0.001,
    `the picture follows the fingers: ${JSON.stringify({ before, after })}`);

  // Lifting both fingers quickly, twice, is not a double tap.
  context.handleGalleryBootstrapPointerUp(finger(2, 170, 95));
  context.handleGalleryBootstrapPointerUp(finger(1, 130, 95));
  context.handleGalleryBootstrapPointerDown(finger(1, 130, 95));
  context.handleGalleryBootstrapPointerUp(finger(1, 130, 95));
  assert.equal(context.state.lightbox.zoom, 2);
});

test('a picture dragged far while zoomed drifts back as the wheel zooms out and is centred at fit, never off screen', () => {
  const { context, image, onScreen } = createPinchLightbox();
  const mouse = (clientX, clientY, deltaY = 0) => ({
    target: { closest: (selector) => (selector === '#image-lightbox-image' || selector === '#image-lightbox' ? image : null) },
    pointerId: 1, pointerType: 'mouse', isPrimary: true, clientX, clientY, deltaY, preventDefault() {},
  });
  for (let step = 0; step < 10; step += 1) context.handleGalleryBootstrapWheel(mouse(280, 140, -120));
  const zoomedIn = context.state.lightbox.zoom;
  assert.ok(zoomedIn >= 3, `zoomed in to ${zoomedIn}`);

  // Dragged almost off the screen to the left and up.
  context.handleGalleryBootstrapPointerDown(mouse(280, 140));
  context.handleGalleryBootstrapPointerMove(mouse(-3000, -2000));
  context.handleGalleryBootstrapPointerUp(mouse(-3000, -2000));

  /** The picture still covers the frame it fills at fit (100..300 x 50..150), so it is on screen. */
  const assertCoversFrame = (when) => {
    const topLeft = onScreen(100, 50);
    const bottomRight = onScreen(300, 150);
    assert.ok(topLeft.x <= 100.001 && topLeft.y <= 50.001 && bottomRight.x >= 299.999 && bottomRight.y >= 149.999,
      `${when}: the picture spans ${JSON.stringify({ topLeft, bottomRight })}`);
  };
  assertCoversFrame('after the drag');
  let previousOffset = Math.hypot(context.state.lightbox.panX, context.state.lightbox.panY);
  while (context.state.lightbox.zoom > 1) {
    context.handleGalleryBootstrapWheel(mouse(150, 100, 120));
    assertCoversFrame(`zoomed out to ${context.state.lightbox.zoom}`);
    const offset = Math.hypot(context.state.lightbox.panX, context.state.lightbox.panY);
    assert.ok(offset <= previousOffset + 0.001, `the picture drifts back as it zooms out: ${previousOffset} -> ${offset}`);
    previousOffset = offset;
  }
  const centre = onScreen(200, 100);
  assert.deepEqual([context.state.lightbox.panX, context.state.lightbox.panY, centre.x, centre.y], [0, 0, 200, 100],
    'at fit the picture is centred where it opened');
});

test('the open picture view keeps every touch from the browser, in the stylesheet the app page loads', () => {
  const app = path.join(__dirname, '..', '..', '..', 'music_app');
  const stylesheet = 'css/runtime/track-modal-and-lightbox.css';
  assert.ok(fs.readFileSync(path.join(app, 'templates', 'index.html'), 'utf8').includes(`filename='${stylesheet}'`));
  const css = fs.readFileSync(path.join(app, 'static', stylesheet), 'utf8');
  assert.match(css, /\.image-lightbox\s*\{[^}]*touch-action:\s*none/);
});

function createSidebarArtistEvent(artist = 'Broadcast') {
  const button = {
    getAttribute(name) {
      return name === 'data-sidebar-artist' ? artist : null;
    },
  };
  let prevented = false;
  return {
    event: {
      target: {
        closest(selector) {
          return selector === '[data-sidebar-artist]' ? button : null;
        },
      },
      preventDefault() {
        prevented = true;
      },
    },
    wasPrevented() {
      return prevented;
    },
  };
}

function createImmediateSidebarArtistEvent(sidebarArtists, artist = 'Broadcast', options = {}) {
  const mutations = [];
  const createLink = (name, active = false) => ({
    active,
    ariaCurrent: active ? 'true' : '',
    classList: {
      add(className) {
        mutations.push(`${name}:add:${className}`);
        if (className === 'active') this.owner.active = true;
      },
      remove(className) {
        mutations.push(`${name}:remove:${className}`);
        if (className === 'active') this.owner.active = false;
      },
      owner: null,
    },
    getAttribute(attributeName) {
      return attributeName === 'data-sidebar-artist' ? name : null;
    },
    setAttribute(attributeName, value) {
      if (attributeName === 'aria-current') this.ariaCurrent = value;
    },
    removeAttribute(attributeName) {
      if (attributeName === 'aria-current') this.ariaCurrent = '';
    },
  });
  const previousLink = createLink(options.previousArtist || 'A.C.T', true);
  const selectedLink = createLink(artist, false);
  previousLink.classList.owner = previousLink;
  selectedLink.classList.owner = selectedLink;
  const sidebarList = {
    albumHavenSidebarArtistsSource: options.renderedSource || sidebarArtists,
    albumHavenSidebarShowAllArtists: options.renderedShowAllArtists ?? true,
    albumHavenActiveSidebarLink: previousLink,
  };
  selectedLink.closest = (selector) => (selector === '#sidebar-list' ? sidebarList : null);
  let prevented = false;
  return {
    event: {
      target: {
        closest(selector) {
          return selector === '[data-sidebar-artist]' ? selectedLink : null;
        },
      },
      preventDefault() {
        prevented = true;
      },
    },
    mutations,
    previousLink,
    selectedLink,
    sidebarList,
    wasPrevented() {
      return prevented;
    },
  };
}

function createSubmitEvent() {
  let prevented = false;
  return {
    preventDefault() {
      prevented = true;
    },
    wasPrevented() {
      return prevented;
    },
  };
}

test('handleGalleryBootstrapClick restores the cached root browse view before refreshing all artists', () => {
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: [{ artist: 'Broadcast' }],
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
  };
  const { context, calls } = createContext({ cachedRootView });
  const { event, wasPrevented } = createAllArtistsEvent();

  context.handleGalleryBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(calls.renderSidebar, 1);
  assert.equal(calls.renderRelated, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.applyViewPayload)), [{
    payload: cachedRootView,
    runtimeOptions: { trackSidebarReveal: false },
  }]);
  assert.deepEqual(calls.renderView, []);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.renderArtistGroups)), [{ preserveScroll: true }]);
  assert.equal(calls.scheduleBrowserAnimationFrame, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.pushBrowserViewState)), [{
    query: '',
    selected_artist: '',
    selected_album_top: '',
    album_top: null,
    selected_series: '',
    series: null,
    all_artists_active: true,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender)), [{
    url: '/view-data?artist=&gallery_scope=all&omit_sidebar=1',
    push: false,
    runtimeOptions: { preserveScroll: true },
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.closeArtistsDrawer)), [{
    restoreFocus: false,
  }]);
  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);
  assert.equal(context.state.gallery.sidebarArtistsOverride, null);
  assert.equal(context.state.ui.pendingSidebarAllArtistsActive, true);
});

test('All Artists abandons a pending search draft and releases every search suspension before navigation', () => {
  const { context, calls } = createContext({ searchInputValue: 'draft query' });
  context.state.view.query = 'committed query';
  context.handleGalleryBootstrapSearchInput('draft query');
  context.state.ui.recentSearchPopoverOpen = true;

  context.handleGalleryBootstrapClick(createAllArtistsEvent().event);

  assert.equal(context.state.ui.pendingSearchCommitTimer, 0);
  assert.equal(context.state.ui.searchDraftQuery, 'committed query');
  assert.equal(context.document.getElementById('search-input').value, 'committed query');
  assert.equal(context.state.ui.recentSearchPopoverOpen, false);
  assert.equal(context.state.ui.albumDetailPrewarmSearchSuspended, false);
  assert.equal(context.state.ui.pendingSearchCoverLoadSuspensionToken, null);
  assert.equal(context.state.ui.pendingSearchWaveformPeakLoadSuspension, null);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
  assert.deepEqual(calls.waveformPeakLoadResumptions, [{ id: 1 }]);
  assert.equal(calls.fetchAndRender.length, 1);
});

test('handleGalleryBootstrapClick preserves the artist scroll anchor when toggling similar artists', () => {
  const { context, calls } = createContext({ combineSimilarArtistsPreference: true });
  const button = { disabled: false };
  let prevented = false;

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '[data-toggle-combine-similar-artists="1"]' ? button : null;
      },
    },
    preventDefault() {
      prevented = true;
    },
  });

  assert.equal(prevented, true);
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.setCombineSimilarArtistsPreference)),
    [{ artist: 'A.C.T', enabled: false }],
  );
  assert.equal(context.getCombineSimilarArtistsPreference('A.C.T'), false);
  assert.equal(calls.renderGalleryOptionsMenu, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.renderArtistGroups)), [{ preserveScroll: true }]);
});

test('handleGalleryBootstrapClick falls back to the server round-trip when no cached root browse view is available', () => {
  const { context, calls } = createContext();
  const { event, wasPrevented } = createAllArtistsEvent();

  context.handleGalleryBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(calls.renderSidebar, 1);
  assert.deepEqual(calls.applyViewPayload, []);
  assert.deepEqual(calls.pushBrowserViewState, []);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender)), [{
    url: '/view-data?artist=&gallery_scope=all&omit_sidebar=1',
    push: true,
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.closeArtistsDrawer)), [{
    restoreFocus: false,
  }]);
  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);
});

test('All artists from a series gallery leaves the series: it asks for the All artists gallery, not the series again', () => {
  const { context, calls } = createContext({ useProductionBuildApiUrl: true });
  context.state.view.selected_series = 'series-mbid-1';
  context.state.view.series = { mbid: 'series-mbid-1', name: 'Fixture Series' };
  const { event, wasPrevented } = createAllArtistsEvent();

  context.handleGalleryBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(calls.fetchAndRender.length, 1);
  const url = new URL(calls.fetchAndRender[0].url, 'http://local.test');
  assert.equal(url.searchParams.has('series'), false, calls.fetchAndRender[0].url);
  assert.equal(context.state.ui.pendingSidebarAllArtistsActive, true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.closeArtistsDrawer)), [{ restoreFocus: false }]);
});

test('handleGalleryBootstrapClick ignores the retired Home sidebar target', () => {
  const { context, calls } = createContext();
  const { event, wasPrevented } = createHomeEvent();

  context.handleGalleryBootstrapClick(event);

  assert.equal(wasPrevented(), false);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.deepEqual(calls.closeArtistsDrawer, []);
  assert.equal(calls.renderSidebar, 0);
});

test('scrollRootGalleryToArtist requests an anchored root page and jumps after render', async () => {
  const { context, calls } = createContext({ useProductionBuildApiUrl: true });
  let scrolledArtist = '';
  context.virtualGrid._renderGeneration = 1;
  context.state.view.gallery_page = {
    anchor_artist: 'A Forest Of Stars',
    anchor_group_artist: 'A Forest of Stars',
  };
  context.virtualGrid.scrollToArtist = (artist) => {
    if (context.virtualGrid._renderGeneration === 1) return false;
    scrolledArtist = artist;
    return true;
  };
  const fetchAndRender = context.fetchAndRender;
  context.fetchAndRender = (...args) => {
    const result = fetchAndRender(...args);
    context.virtualGrid._renderGeneration = 2;
    return result;
  };

  await context.scrollRootGalleryToArtist('A Forest Of Stars');

  assert.equal(calls.buildApiUrl.at(-1).selected_artist, '');
  assert.equal(calls.buildApiUrl.at(-1).query, '');
  assert.equal(calls.buildApiUrlOptions.at(-1).galleryAnchorArtist, 'A Forest Of Stars');
  assert.equal(calls.buildApiUrlOptions.at(-1).omitSidebar, true);
  assert.equal(
    new URL(calls.fetchAndRender.at(-1).url, 'http://localhost')
      .searchParams.get('gallery_anchor_artist'),
    'A Forest Of Stars',
  );
  assert.equal(scrolledArtist, 'A Forest of Stars');
});

test('scrollRootGalleryToArtist cancels stale selected-artist reconciliation before loading the anchor', async () => {
  const { context, calls } = createContext({ useProductionBuildApiUrl: true });
  context.virtualGrid.scrollToArtist = () => false;
  context.scheduleCachedSelectedArtistReconcile({
    ...context.state.view,
    selected_artist: 'Atlantis 1001',
    all_artists_active: false,
  });
  const staleReconcile = calls.scheduledSearchCommits.at(-1);

  await context.scrollRootGalleryToArtist('Bal-Sagoth');

  assert.equal(staleReconcile.cleared, true);
  staleReconcile.callback();
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, '');
  assert.equal(calls.buildApiUrlOptions.at(-1).galleryAnchorArtist, 'Bal-Sagoth');
});

for (const query of ['', 'A.C.T']) {
  test(`scrollRootGalleryToArtist leaves a selected artist view even when its albums are mounted (query=${query})`, async () => {
    const { context, calls } = createContext({ useProductionBuildApiUrl: true });
    context.state.view.query = query;
    context.state.view.selected_artist = 'A.C.T';
    context.virtualGrid.scrollToArtist = () => true;

    assert.equal(await context.scrollRootGalleryToArtist('A.C.T'), true);

    assert.equal(calls.fetchAndRender.length, 1, 'mounted filtered albums cannot stand in for the full gallery');
    assert.equal(calls.buildApiUrl.at(-1).query, '');
    assert.equal(calls.buildApiUrl.at(-1).selected_artist, '');
    assert.equal(calls.buildApiUrl.at(-1).all_artists_active, true);
    assert.deepEqual(Array.from(calls.buildApiUrl.at(-1).related_filter_artists), []);
    assert.equal(calls.buildApiUrlOptions.at(-1).galleryAnchorArtist, 'A.C.T');
    assert.equal(calls.renderLibraryLoader.length, 1);
  });
}

function createRootGalleryContext(options = {}) {
  const result = createContext(options);
  Object.assign(result.context.state.view, {
    query: '',
    selected_artist: '',
    all_artists_active: true,
    related_filter_artists: [],
    primary_filter_active: false,
  });
  return result;
}

test('scrollRootGalleryToArtist uses the mounted grid without loading another page', async () => {
  const { context, calls } = createRootGalleryContext({ useProductionBuildApiUrl: true });
  const scrolledArtists = [];
  context.virtualGrid.scrollToArtist = (artist) => {
    scrolledArtists.push(artist);
    return true;
  };

  assert.equal(await context.scrollRootGalleryToArtist('Anthony'), true);

  assert.deepEqual(scrolledArtists, ['Anthony']);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.deepEqual(calls.renderLibraryLoader, []);
});

test('scrollRootGalleryToArtist keeps correcting the requested heading until it is stably at the top', async () => {
  const { context } = createRootGalleryContext();
  const frames = [];
  let headerTop = 96;
  let scrollCalls = 0;
  const scroll = { getBoundingClientRect: () => ({ top: 0 }) };
  const header = {
    getAttribute: (name) => (name === 'data-scroll-artist' ? 'Baul Meets Saz' : null),
    getBoundingClientRect: () => ({ top: headerTop }),
  };
  const getElementById = context.document.getElementById.bind(context.document);
  const querySelectorAll = context.document.querySelectorAll.bind(context.document);
  context.document.getElementById = (id) => (id === 'albums-scroll' ? scroll : getElementById(id));
  context.document.querySelectorAll = (selector) => (
    selector === '[data-scroll-artist]' ? [header] : querySelectorAll(selector)
  );
  context.scheduleBrowserAnimationFrame = (callback) => {
    frames.push(callback);
    return frames.length;
  };
  context.virtualGrid.scrollToArtist = () => {
    scrollCalls += 1;
    if (scrollCalls > 1) headerTop = 0;
    return true;
  };

  assert.equal(await context.scrollRootGalleryToArtist('Baul Meets Saz'), true);
  while (frames.length) frames.shift()();

  assert.ok(scrollCalls > 1, 'late layout drift must trigger another exact alignment');
  assert.equal(headerTop, 0);
});

test('Artist Tree alignment does not accept a covered separator with stale gallery chrome', async () => {
 const { context } = createRootGalleryContext();
 const frames = [];
 let scrollCalls = 0;
 const scroll = { getBoundingClientRect: () => ({ top: 0 }) };
 const firstRow = { getBoundingClientRect: () => ({ top: scrollCalls > 1 ? 0 : 54 }) };
 const header = {
 getAttribute: name => (name === 'data-scroll-artist' ? 'Baul Meets Saz' : null),
 getBoundingClientRect: () => ({ top: 0 }),
 parentElement: { querySelector: selector => (selector === '.artist-rows' ? firstRow : null) },
 };
 const chromeName = { textContent: 'Battleroar' };
 const getElementById = context.document.getElementById.bind(context.document);
 context.document.getElementById = id => (id === 'albums-scroll' ? scroll : getElementById(id));
 context.document.querySelectorAll = selector => (selector === '[data-scroll-artist]' ? [header] : []);
 context.document.querySelector = selector => (
 selector === '[data-gallery-bar-instance="gallery"] [data-gallery-context-name]'
 ? chromeName
 : null
 );
 context.scheduleBrowserAnimationFrame = callback => {
 frames.push(callback);
 return frames.length;
 };
 context.virtualGrid.scrollToArtist = () => {
 scrollCalls += 1;
 if (scrollCalls > 1) chromeName.textContent = 'Baul Meets Saz';
 return true;
 };

 assert.equal(await context.scrollRootGalleryToArtist('Baul Meets Saz'), true);
 while (frames.length) frames.shift()();

 assert.ok(scrollCalls > 1);
 assert.equal(chromeName.textContent, 'Baul Meets Saz');
 assert.equal(firstRow.getBoundingClientRect().top, 0);
});

test('a second Artist Tree jump cancels the first artist alignment before its page loads', async () => {
 const { context } = createRootGalleryContext({ useProductionBuildApiUrl: true });
 const frames = [];
 const scrolledArtists = [];
 let finishFetch;
 const scroll = { getBoundingClientRect: () => ({ top: 0 }) };
 const rows = { getBoundingClientRect: () => ({ top: 80 }) };
 const header = {
 getAttribute: name => (name === 'data-scroll-artist' ? 'Battlelore' : null),
 parentElement: { querySelector: selector => (selector === '.artist-rows' ? rows : null) },
 };
 const getElementById = context.document.getElementById.bind(context.document);
 context.document.getElementById = id => (id === 'albums-scroll' ? scroll : getElementById(id));
 context.document.querySelectorAll = selector => (selector === '[data-scroll-artist]' ? [header] : []);
 context.document.querySelector = () => ({ textContent: 'Battlelore' });
 context.scheduleBrowserAnimationFrame = callback => {
 frames.push(callback);
 return frames.length;
 };
 context.virtualGrid.scrollToArtist = artist => {
 scrolledArtists.push(artist);
 return artist === 'Battlelore';
 };
 context.fetchAndRender = () => new Promise(resolve => { finishFetch = resolve; });

 assert.equal(await context.scrollRootGalleryToArtist('Battlelore'), true);
 const secondJump = context.scrollRootGalleryToArtist('Quiet Sun');
 scrolledArtists.length = 0;
 frames.shift()();

 assert.deepEqual(scrolledArtists, [], 'the first target must surrender ownership immediately');
 finishFetch(false);
  assert.equal(await secondJump, false);
});

test('a local Artist Tree jump cancels an older remote jump waiting for its section to render', async () => {
  const { context } = createRootGalleryContext({ useProductionBuildApiUrl: true });
  const frames = [];
  const scrolledArtists = [];
  let remoteLoaded = false;
  context.scheduleBrowserAnimationFrame = callback => {
    frames.push(callback);
    return frames.length;
  };
  context.virtualGrid.scrollToArtist = artist => {
    scrolledArtists.push(artist);
    return artist === 'Quiet Sun' || (artist === 'Battlelore' && remoteLoaded);
  };
  context.fetchAndRender = async () => {
    remoteLoaded = true;
    return true;
  };

  assert.equal(await context.scrollRootGalleryToArtist('Battlelore'), true);
  assert.equal(frames.length, 1, 'the remote jump must be waiting for the virtual section');
  assert.equal(await context.scrollRootGalleryToArtist('Quiet Sun'), true);
  scrolledArtists.length = 0;
  frames.shift()();

  assert.deepEqual(scrolledArtists, [], 'the stale remote render loop must surrender ownership');
});

test('Artist Tree alignment keeps ownership through delayed virtual-grid measurement drift', async () => {
 const { context } = createRootGalleryContext();
 const frames = [];
 let frameReads = 0;
 let rowsTop = 0;
 let scrollCalls = 0;
 const scroll = { getBoundingClientRect: () => ({ top: 0 }) };
 const rows = {
 getBoundingClientRect: () => {
 frameReads += 1;
 if (frameReads === 10) rowsTop = 80;
 return { top: rowsTop };
 },
 };
 const header = {
 getAttribute: name => (name === 'data-scroll-artist' ? 'Battleroar' : null),
 parentElement: { querySelector: selector => (selector === '.artist-rows' ? rows : null) },
 };
 const chromeName = { textContent: 'Battleroar' };
 const getElementById = context.document.getElementById.bind(context.document);
 context.document.getElementById = id => (id === 'albums-scroll' ? scroll : getElementById(id));
 context.document.querySelectorAll = selector => (selector === '[data-scroll-artist]' ? [header] : []);
 context.document.querySelector = selector => (
 selector === '[data-gallery-bar-instance="gallery"] [data-gallery-context-name]'
 ? chromeName
 : null
 );
 context.scheduleBrowserAnimationFrame = callback => {
 frames.push(callback);
 return frames.length;
 };
 context.virtualGrid.scrollToArtist = () => {
 scrollCalls += 1;
 rowsTop = 0;
 return true;
 };

 assert.equal(await context.scrollRootGalleryToArtist('Battleroar'), true);
 while (frames.length) frames.shift()();

 assert.ok(frameReads > 10, 'alignment must remain active after the first six stable frames');
 assert.ok(scrollCalls > 1, 'delayed measurement drift must be corrected');
 assert.equal(rowsTop, 0);
});

test('user wheel input cancels pending Artist Tree alignment', async () => {
  const { context } = createRootGalleryContext();
  const frames = [];
  let scrollCalls = 0;
  const scroll = { getBoundingClientRect: () => ({ top: 0 }) };
  const header = {
    getAttribute: () => 'Alice in Chains',
    getBoundingClientRect: () => ({ top: 80 }),
  };
  const getElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = (id) => (id === 'albums-scroll' ? scroll : getElementById(id));
  context.document.querySelectorAll = (selector) => (
    selector === '[data-scroll-artist]' ? [header] : []
  );
  context.scheduleBrowserAnimationFrame = (callback) => {
    frames.push(callback);
    return frames.length;
  };
  context.virtualGrid.scrollToArtist = () => {
    scrollCalls += 1;
    return true;
  };

  await context.scrollRootGalleryToArtist('Alice in Chains');
  context.handleGalleryBootstrapWheel({
    target: { closest: (selector) => (selector === '#albums-scroll' ? scroll : null) },
  });
  while (frames.length) frames.shift()();

  assert.equal(scrollCalls, 1);
});

test('scrollRootGalleryToArtist waits for the replacement grid before accepting the same artist', async () => {
  const { context } = createRootGalleryContext({ useProductionBuildApiUrl: true });
  const frames = [];
  const scrolledArtists = [];
  context.virtualGrid._renderGeneration = 4;
  context.state.view.gallery_page = {
    anchor_artist: 'Anthony',
    anchor_group_artist: 'Anthony',
  };
  context.virtualGrid.scrollToArtist = (artist) => {
    if (context.virtualGrid._renderGeneration === 4) return false;
    scrolledArtists.push(artist);
    return true;
  };
  context.scheduleBrowserAnimationFrame = (callback) => {
    frames.push(callback);
    return frames.length;
  };

  await context.scrollRootGalleryToArtist('Anthony');

  assert.deepEqual(scrolledArtists, [], 'the old selected-artist grid must not own the jump');
  for (let attempt = 0; attempt < 12; attempt += 1) {
    assert.equal(frames.length, 1);
    frames.shift()();
  }
  assert.deepEqual(scrolledArtists, []);
  context.virtualGrid._renderGeneration = 5;
  frames.shift()();
  assert.deepEqual(scrolledArtists, ['Anthony']);
});

test('scrollRootGalleryToArtist abandons delayed alignment after the anchored page loses ownership', async () => {
  const { context } = createRootGalleryContext({ useProductionBuildApiUrl: true });
  const frames = [];
  context.state.view.gallery_page = {
    anchor_artist: 'Anthony',
    anchor_group_artist: 'Anthony',
  };
  context.virtualGrid.scrollToArtist = () => false;
  context.scheduleBrowserAnimationFrame = (callback) => {
    frames.push(callback);
    return frames.length;
  };

  await context.scrollRootGalleryToArtist('Anthony');
  assert.equal(frames.length, 1);
  context.state.view.gallery_page = { anchor_artist: 'Another artist' };
  frames.shift()();
  assert.equal(frames.length, 0);
});

test('artist tree context action closes the menu before scrolling the root gallery', () => {
  const { context, calls } = createContext();
  const menu = { dataset: { artist: 'A Forest Of Stars' } };
  const action = {
    closest(selector) {
      return selector === '#artist-tree-context-menu' ? menu : null;
    },
  };
  let prevented = false;
  let hidden = false;
  let requestedArtist = '';
  context.hideArtistTreeContextMenu = () => { hidden = true; };
  context.scrollRootGalleryToArtist = (artist) => {
    requestedArtist = artist;
    return Promise.resolve(true);
  };

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '[data-artist-tree-action="scroll-to-artist"]' ? action : null;
      },
    },
    preventDefault() { prevented = true; },
  });

  assert.equal(prevented, true);
  assert.equal(hidden, true);
  assert.equal(requestedArtist, 'A Forest Of Stars');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.closeArtistsDrawer)), [{ restoreFocus: false }]);
});

// MusicBrainz Delivery 2: 4B collapsible group headings, 5B the series menu.
function seriesTreeClick(context, matches) {
  let prevented = false;
  context.handleGalleryBootstrapClick({
    target: { closest: (selector) => matches[selector] || null },
    preventDefault() { prevented = true; },
  });
  return prevented;
}

test('4B: a Series tree heading toggles its group, re-renders the tree and keeps focus there', () => {
  const { context, calls } = createContext();
  const toggled = [];
  const focused = [];
  context.toggleSeriesTreeGroup = (kind) => { toggled.push(kind); return true; };
  context.document.querySelector = (selector) => (
    selector === '[data-series-tree-group="featured_in"]' ? { focus: () => focused.push(selector) } : null);
  const heading = { getAttribute: (name) => (name === 'data-series-tree-group' ? 'featured_in' : null) };

  assert.equal(seriesTreeClick(context, { '[data-series-tree-group]': heading }), true);
  assert.deepEqual(toggled, ['featured_in']);
  assert.equal(calls.renderSidebar, 1);
  assert.deepEqual(focused, ['[data-series-tree-group="featured_in"]']);
  assert.deepEqual(calls.fetchAndRender, []);
});

for (const [chosen, saved] of [['featured_in', 'featured_in'], ['series', 'series'], ['', null]]) {
  test(`5B: the series menu saves "${chosen || 'Use MusicBrainz default'}" for its series and closes`, () => {
    const { context } = createContext();
    const saves = [];
    let hidden = false;
    context.hideArtistTreeContextMenu = () => { hidden = true; };
    context.saveSeriesKind = (...args) => { saves.push(args); return Promise.resolve(true); };
    const menu = { dataset: { series: 'pitchfork', artist: '' } };
    const choice = {
      getAttribute: (name) => (name === 'data-series-tree-kind' ? chosen : null),
      closest: (selector) => (selector === '#artist-tree-context-menu' ? menu : null),
    };

    assert.equal(seriesTreeClick(context, { '#artist-tree-context-menu [data-series-tree-kind]': choice }), true);
    assert.equal(hidden, true);
    assert.deepEqual(saves, [['pitchfork', saved]]);
  });
}

test('U3: the series header edit icon opens its series type menu under the icon', () => {
  const { context } = createContext();
  const opened = [];
  context.showSeriesTreeContextMenu = (...args) => { opened.push(args); return true; };
  const icon = {
    getAttribute: (name) => (name === 'data-series-kind-edit' ? 'pitchfork' : null),
    getBoundingClientRect: () => ({ left: 40, bottom: 72, top: 50, right: 60 }),
  };

  assert.equal(seriesTreeClick(context, { '[data-series-kind-edit]': icon }), true);
  assert.deepEqual(opened, [[40, 72, 'pitchfork']]);
});

test('switching primary artist preserves the active search and requested-artist provenance', () => {
  const { context, calls } = createContext({
    searchInputValue: 'neal morse', useProductionBuildApiUrl: true,
    currentUrl: 'http://localhost/?q=neal+morse&artist=Neal+Morse',
  });
  const artists = [{ artist: 'Neal Morse', count: 3 }, { artist: 'Resonance', count: 2 }];
  context.state.view = {
    ...context.state.view, query: 'neal morse', selected_artist: 'Neal Morse',
    artists_sidebar: artists, related_artists: ['The Neal Morse Band'],
    primary_artist_groups: [{ artist: 'Neal Morse', albums: [] }], family_artist_groups: [],
    search_context: { selected_artist: 'Neal Morse', selected_artist_source: 'requested_artist', kind: 'artist' },
  };
  context.state.gallery.mainState = context.createGalleryMainState({
    view: 'covers', familyArtists: ['The Neal Morse Band'], familySelectionExplicit: true,
  });
  context.handleSidebarArtistSelectionClick(createImmediateSidebarArtistEvent(artists, 'Resonance').event);

  const requested = calls.buildApiUrl.at(-1);
  assert.equal(requested.query, 'neal morse', 'choosing a search result must not silently clear the query');
  assert.equal(context.document.getElementById('search-input').value, 'neal morse');
  assert.equal(requested.selected_artist, 'Resonance');
  assert.equal(requested.search_context.selected_artist, 'Resonance');
  assert.equal(requested.search_context.selected_artist_source, 'requested_artist');
  assert.equal(requested.search_context.kind, 'artist');
  const requestUrl = new URL(calls.fetchAndRender.at(-1).url, 'http://localhost');
  assert.equal(requestUrl.searchParams.get('q'), 'neal morse');
  assert.equal(requestUrl.searchParams.get('artist'), 'Resonance');
  assert.deepEqual(Array.from(context.state.gallery.mainState.familyArtists), []);
  assert.equal(context.state.gallery.mainState.view, 'covers');
});

test('library-home navigation clears active search state before opening All artists', () => {
  const { context, calls } = createContext();
  context.state.view.query = 'slow search';
  context.state.view.search_context = { kind: 'text' };
  context.state.view.artists_sidebar = [{ artist: 'The Flower Kings', count: 1 }];

  const { event, wasPrevented } = createAllArtistsEvent({ libraryHome: true });
  context.handleGalleryBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(context.document.getElementById('search-input').value, '');
  assert.equal(context.state.ui.searchDraftQuery, '');
  assert.equal(calls.buildApiUrl.at(-1).query, '');
  assert.equal(calls.buildApiUrl.at(-1).search_context, null);
  assert.deepEqual(calls.buildApiUrlOptions.at(-1), {});
});

for (const mobile of [false, true]) {
  test(`${mobile ? 'phone' : 'desktop'}: the logo returns the side panel to the Artists tree`, () => {
    // Owner 2026-11-16: the logo reloaded the gallery top "but left the side bar at loose tracks".
    const { context } = createContext({ useProductionBuildApiUrl: true });
    context.usesMobilePageLayout = () => mobile;
    context.state.ui.libraryNavigationMode = 'custom-collections';
    const modes = [];
    context.setLibraryNavigationMode = (mode) => { modes.push(mode); context.state.ui.libraryNavigationMode = mode; };

    context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

    // Owner 2026-11-18: the click does not switch the tree itself; the All artists gallery it opens does, through
    // syncLibraryNavigationToMainPanel (covered in shell-navigation-drawer.test.js).
    assert.deepEqual(modes, []);
    assert.equal(context.state.ui.pendingSidebarAllArtistsActive, !mobile);
  });
}

for (const mobile of [false, true]) {
  test(`${mobile ? 'phone' : 'desktop'}: the logo ends the search-results pulse on the phone library button`, () => {
    // Audit 2026-11-18 #10: the phone's empty submit goes through the logo, which left the pulse on.
    const { context } = createContext({ useProductionBuildApiUrl: true });
    context.usesMobilePageLayout = () => mobile;
    const attributes = new Map([['data-search-results', 'true'], ['aria-description', 'Search results available in Artists']]);
    const libraryButton = {
      setAttribute(name, value) { attributes.set(name, value); },
      removeAttribute(name) { attributes.delete(name); },
    };
    const getElementById = context.document.getElementById.bind(context.document);
    context.document.getElementById = id => (id === 'mobile-library-button' ? libraryButton : getElementById(id));
    context.state.view.query = 'night';

    context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

    assert.equal(attributes.has('data-search-results'), false);
    assert.equal(attributes.has('aria-description'), false);
  });
}

test('library-home navigation opens Home on mobile instead of All artists', () => {
  const { context, calls } = createContext({ useProductionBuildApiUrl: true });
  context.usesMobilePageLayout = () => true;
  context.state.view.query = 'slow search';
  context.state.view.selected_artist = 'The Flower Kings';
  context.state.view.all_artists_active = false;

  const { event, wasPrevented } = createAllArtistsEvent({ libraryHome: true });
  context.handleGalleryBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(context.document.getElementById('search-input').value, '');
  assert.equal(calls.applyViewPayload[0].payload.surface.active, 'home');
  assert.equal(calls.applyViewPayload[0].payload.surface_request, 'home');
  assert.equal(calls.applyViewPayload[0].payload.selected_artist, '');
  assert.equal(calls.applyViewPayload[0].payload.all_artists_active, false);
  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(calls.applyViewPayload[0].payload.surface.active, 'home');
  assert.equal(calls.applyViewPayload[0].runtimeOptions.trackSidebarReveal, false);
  assert.equal(calls.fetchAndRender.at(-1).url, '/home-data');
});

test('mobile library-home logo never enters the generic view-data builder', () => {
  const { context, calls } = createContext();
  context.usesMobilePageLayout = () => true;
  context.state.view.surface = { active: 'playlists' };
  context.state.view.surface_request = 'playlists';

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.equal(calls.fetchAndRender.at(-1).url, '/home-data');
  assert.equal(calls.buildApiUrl.length, 0);
});

test('mobile Home restores the cached full Artist Tree before its request completes', () => {
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: true,
    artists_sidebar: [{ artist: 'Broadcast', count: 7 }, { artist: 'Mono', count: 4 }],
    show_all_artists_sidebar_link: true,
  };
  const { context, calls } = createContext({ cachedRootView, useProductionBuildApiUrl: true });
  let searchIndicatorSyncs = 0;
  context.usesMobilePageLayout = () => true;
  context.syncMobileSearchQueryIndicator = () => { searchIndicatorSyncs += 1; };
  context.state.view.query = 'flower kings';
  context.state.view.artists_sidebar = [{ artist: 'The Flower Kings', count: 1 }];

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.applyViewPayload[0].payload.artists_sidebar)),
    cachedRootView.artists_sidebar,
  );
  assert.equal(calls.applyViewPayload[0].payload.query, '');
  assert.equal(calls.applyViewPayload[0].payload.surface.active, 'home');
  assert.equal(searchIndicatorSyncs, 1, 'Home retires the visible mobile search marker with the query');
  assert.equal(calls.fetchAndRender.at(-1).url, '/home-data?omit_sidebar=1', 'Home asks for no tree it already shows');
});

test('mobile Home leaves Loose Tracks mode and restores the full unqueried Artist Tree', () => {
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: true,
    artists_sidebar: [{ artist: 'Broadcast', count: 7 }, { artist: 'Mono', count: 4 }],
    show_all_artists_sidebar_link: true,
  };
  const { context, calls } = createContext({ cachedRootView, useProductionBuildApiUrl: true });
  const navigationModes = [];
  const button = {
    attributes: { 'data-search-results': 'true' },
    removeAttribute(name) { delete this.attributes[name]; },
  };
  const getElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = id => id === 'mobile-library-button' ? button : getElementById(id);
  context.usesMobilePageLayout = () => true;
  context.setLibraryNavigationMode = mode => navigationModes.push(mode);
  context.state.ui.nonAlbumLibraryWide = true;
  context.state.view.query = 'flower kings';
  context.state.view.artists_sidebar = [{ artist: 'The Flower Kings', count: 1 }];

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  // The All artists gallery leaves Loose Tracks mode when it arrives (syncLibraryNavigationToMainPanel), not the click.
  assert.deepEqual(navigationModes, []);
  assert.equal(button.attributes['data-search-results'], undefined);
  assert.equal(context.document.getElementById('search-input').value, '');
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.applyViewPayload[0].payload.artists_sidebar)),
    cachedRootView.artists_sidebar,
  );
});

test('mobile Home synchronously retires every retained mobile page before rendering Home', () => {
  const { context, calls } = createContext({ useProductionBuildApiUrl: true });
  const order = [];
  // Problematic Files (Utilities) with its album's Album Details on top, the owner-reported stack.
  const retainedPages = ['utilities', 'album'];
  const applyViewPayload = context.applyViewPayload;
  context.usesMobilePageLayout = () => true;
  context.returnMobilePagesToGallery = () => {
    order.push(`return-to-gallery:${retainedPages.join('+')}`);
    retainedPages.length = 0;
    return true;
  };
  context.applyViewPayload = (payload, runtimeOptions) => {
    order.push(`render:${payload.surface.active}`);
    assert.deepEqual(retainedPages, [], 'Album Details and Problematic Files must be retired before Home renders');
    return applyViewPayload(payload, runtimeOptions);
  };

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.deepEqual(order, ['return-to-gallery:utilities+album', 'render:home']);
  assert.equal(calls.applyViewPayload[0].payload.surface.active, 'home');
  assert.equal(calls.fetchAndRender.length, 1, 'Home requests only its own data, once');
  assert.equal(new URL(calls.fetchAndRender[0].url, 'http://localhost').pathname, '/home-data');
});

test('mobile Home removes the Artists search-results dot left by an earlier search', () => {
  const { context } = createContext({ searchInputValue: 'DDT', useProductionBuildApiUrl: true });
  const button = {
    attributes: {},
    setAttribute(name, value) { this.attributes[name] = value; },
    removeAttribute(name) { delete this.attributes[name]; },
  };
  const getElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = id => id === 'mobile-library-button' ? button : getElementById(id);
  context.usesMobilePageLayout = () => true;
  context.handleGalleryBootstrapSearchSubmit({ preventDefault() {} });
  assert.equal(button.attributes['data-search-results'], 'true');

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.equal(button.attributes['data-search-results'], undefined);
  assert.equal(button.attributes['aria-description'], undefined);
  assert.equal(context.document.getElementById('search-input').value, '');
});

test('mobile Home removes the Custom Collections (Loose Tracks) search-match dot and its search answers in the same click', () => {
  const { context } = createContext({ useProductionBuildApiUrl: true });
  const looseTracks = {
    dataset: { searchMatch: 'true' },
    attributes: { 'aria-description': 'Contains tracks matching your search' },
    setAttribute(name, value) { this.attributes[name] = value; },
  };
  const artists = {
    dataset: { searchMatch: 'true' },
    attributes: { 'aria-description': 'Contains artists matching your search' },
    setAttribute(name, value) { this.attributes[name] = value; },
  };
  const querySelectorAll = context.document.querySelectorAll?.bind(context.document);
  context.document.querySelectorAll = selector => {
    if (selector === ':is(.library-navigation-mode-action, .shell-navigation-compact-action)[data-library-navigation-mode="custom-collections"]') return [looseTracks];
    if (selector === '[data-library-navigation-mode="artists"]') return [artists];
    return querySelectorAll?.(selector) || [];
  };
  context.usesMobilePageLayout = () => true;
  context.state.view.query = 'Rarity';
  context.state.view.library_non_album_search_match = true;
  context.state.view.library_non_album_tracks_search_matched = true;

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.equal(looseTracks.dataset.searchMatch, 'false');
  assert.equal(looseTracks.attributes['aria-description'], '');
  // Owner 2026-12-11: the Artists tree buttons' search dot goes in the same click.
  assert.equal(artists.dataset.searchMatch, 'false');
  assert.equal(artists.attributes['aria-description'], '');
  assert.equal(context.state.view.library_non_album_search_match, false);
  assert.equal(context.state.view.library_non_album_tracks_search_matched, false);
});

test('mobile Home invalidates an earlier search response and its remembered query', () => {
  const { context, calls } = createContext({ useProductionBuildApiUrl: true });
  context.usesMobilePageLayout = () => true;
  context.commitGallerySearchQuery('Neal Morse');
  const searchRequest = calls.fetchAndRender.at(-1);
  assert.equal(searchRequest.runtimeOptions.shouldApplyResponse(), true);
  context.state.ui.preSearchView = { query: 'older query' };
  const { event } = createAllArtistsEvent({ libraryHome: true });
  context.handleGalleryBootstrapClick(event);
  assert.equal(searchRequest.runtimeOptions.shouldApplyResponse(), false);
  assert.equal(context.state.ui.preSearchView, null);
  assert.equal(context.document.getElementById('search-input').value, '');
  assert.equal(calls.fetchAndRender.at(-1).url, '/home-data');
});

test('empty mobile Search clears the query and keeps the selected artist, as on web', () => {
  // Owner (2026-11-18): search a band, delete the query, tap Search: the full tree returns with the
  // band still selected; the phone must not go Home.
  const { context, calls } = createContext({ searchInputValue: '', useProductionBuildApiUrl: true });
  context.usesMobilePageLayout = () => true;
  context.state.view.query = 'ддт';
  context.state.view.selected_artist = 'ДДТ';
  let homeClicks = 0;
  const querySelector = context.document.querySelector?.bind(context.document);
  context.document.querySelector = selector => (String(selector).includes('data-library-home')
    ? { click() { homeClicks += 1; } }
    : querySelector?.(selector));
  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  assert.equal(homeClicks, 0);
  assert.equal(calls.buildApiUrl.at(-1).query, '');
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, 'ДДТ');
  assert.notEqual(calls.fetchAndRender.at(-1).url, '/home-data');
});

test('an empty Search on the unsearched gallery reloads nothing (owner 11-21: the view is already shown)', () => {
  const { context, calls } = createContext({ searchInputValue: '', useProductionBuildApiUrl: true });
  context.state.view.query = '';
  context.state.view.selected_artist = '';
  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  assert.deepEqual(calls.fetchAndRender, []);
});

test('library-home cached root refresh requests an authoritative Artist Tree', () => {
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: true,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: [{ artist: 'Broadcast', albums: [] }],
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
  };
  const { context, calls } = createContext({ cachedRootView, useProductionBuildApiUrl: true });
  context.state.view.query = 'flower kings';
  context.state.view.artists_sidebar = [{ artist: 'The Flower Kings', count: 1 }];

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.deepEqual(calls.buildApiUrlOptions.at(-1), {});
  const refreshUrl = new URL(calls.fetchAndRender.at(-1).url, 'http://localhost');
  assert.equal(refreshUrl.searchParams.get('q'), null);
  assert.equal(refreshUrl.searchParams.has('omit_sidebar'), false);
});

test('library-home navigation already at the root responds by scrolling to the top without fetching', () => {
  const { context, calls } = createContext({
    currentUrl: 'http://localhost/?surface=albums&all_artists=1',
  });
  context.state.view = {
    ...context.state.view,
    surface: { active: 'albums' },
    query: '',
    selected_artist: '',
    all_artists_active: true,
    related_filter_artists: [],
    primary_filter_active: false,
    gallery_page: { has_previous: false },
  };
  const albumsScroll = { scrollTop: 4800 };
  const getElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = (id) => (
    id === 'albums-scroll' ? albumsScroll : getElementById(id)
  );

  const { event, wasPrevented } = createAllArtistsEvent({ libraryHome: true });
  context.handleGalleryBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(albumsScroll.scrollTop, 0);
  assert.equal(calls.fetchAndRender.length, 0);
  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 0);
  assert.equal(calls.pushBrowserViewState.length, 1);
});

test('Back to the gallery from a freshly loaded root gallery keeps the shown gallery instead of reloading it', () => {
  // Owner, 11-18: Back from Admin rebuilt the whole root gallery (three view-data reads) after every page load,
  // because the loaded root view reports all_artists_active: false although it is exactly Home's gallery.
  const { context, calls } = createContext({ currentUrl: 'http://localhost/albums' });
  context.state.view = {
    ...context.state.view,
    surface: { active: 'albums' },
    query: '',
    selected_artist: '',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    gallery_page: { has_previous: false },
  };

  const { event, wasPrevented } = createAllArtistsEvent({ libraryHome: true });
  context.handleGalleryBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(calls.fetchAndRender.length, 0);
  assert.equal(calls.pushBrowserViewState.length, 1);
  assert.equal(calls.pushBrowserViewState[0].all_artists_active, true);
});

test('library-home navigation still loads the gallery when the shown view is the Home surface', () => {
  const { context, calls } = createContext({ currentUrl: 'http://localhost/' });
  context.state.view = {
    ...context.state.view,
    surface: { active: 'home' },
    query: '',
    selected_artist: '',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    gallery_page: { has_previous: false },
  };

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.equal(calls.fetchAndRender.length, 1);
});

test('library-home navigation does not use the no-fetch shortcut while a view request is active', () => {
  const { context, calls } = createContext({
    currentUrl: 'http://localhost/?surface=albums&all_artists=1',
  });
  context.state.view = {
    ...context.state.view,
    surface: { active: 'albums' },
    query: '',
    selected_artist: '',
    all_artists_active: true,
    related_filter_artists: [],
    primary_filter_active: false,
    gallery_page: { has_previous: false },
  };
  context.state.ui.activeViewRequestController = {};
  const albumsScroll = { scrollTop: 4800 };
  const getElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = (id) => (
    id === 'albums-scroll' ? albumsScroll : getElementById(id)
  );

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.equal(albumsScroll.scrollTop, 0, 'Home always lands at the top of the gallery');
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);
});

test('library-home navigation restarts in-app navigation: closes surfaces, family selection and tree position', () => {
  const { context, calls } = createContext({ useProductionBuildApiUrl: true });
  const albumsScroll = { scrollTop: 4800 };
  const sidebarList = { scrollTop: 0, albumHavenSidebarVirtualScrollTop: 9100 };
  const sidebarScroll = { scrollTop: 9100 };
  const getElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = (id) => (
    id === 'albums-scroll' ? albumsScroll : id === 'sidebar-list' ? sidebarList : getElementById(id)
  );
  context.resolveSidebarScrollContainer = (list) => (list === sidebarList ? sidebarScroll : null);
  const openSurfaces = ['track-modal', 'artist-family-panel'];
  const dismissed = [];
  context.getDismissibleForegroundSurface = () => (openSurfaces.length ? {
    surface: openSurfaces[openSurfaces.length - 1],
    dismiss() { dismissed.push(openSurfaces.pop()); },
  } : null);
  context.state.ui.pendingSidebarRevealArtist = 'Art Zoyd';
  context.state.gallery.mainState = context.createGalleryMainState({
    familyArtists: ['Art Zoyd'],
    familySelectionExplicit: true,
  });
  context.state.view.selected_artist = 'Art Zoyd';

  context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);

  assert.deepEqual(dismissed, ['artist-family-panel', 'track-modal']);
  assert.equal(albumsScroll.scrollTop, 0);
  assert.equal(sidebarScroll.scrollTop, 0);
  assert.equal(sidebarList.albumHavenSidebarVirtualScrollTop, 0);
  assert.equal(context.state.ui.pendingSidebarRevealArtist, '');
  assert.deepEqual(Array.from(context.state.gallery.mainState.familyArtists), []);
  assert.equal(context.state.gallery.mainState.familySelectionExplicit, undefined);
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, '');
  assert.equal(calls.buildApiUrl.at(-1).all_artists_active, true);
  assert.equal(context.state.ui.pendingSidebarAllArtistsActive, true);
});

test('handleSidebarArtistSelectionClick closes the mobile drawer before loading a selected artist', () => {
  const { context, calls } = createContext();
  const { event, wasPrevented } = createSidebarArtistEvent('Broadcast');

  context.handleSidebarArtistSelectionClick(event);

  assert.equal(wasPrevented(), true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.closeArtistsDrawer)), [{
    restoreFocus: false,
  }]);
  assert.equal(context.state.ui.pendingSidebarSelectedArtist, 'Broadcast');
  assert.equal(context.state.ui.pendingSidebarAllArtistsActive, false);
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.fetchAndRender[0].url, '/view-data?artist=&gallery_scope=all&omit_sidebar=1');
  // The address names the chosen artist when its request starts, before the response.
  assert.equal(calls.fetchAndRender[0].runtimeOptions.pushViewNow.selected_artist, 'Broadcast');
});

test('sidebar artist navigation suspends old gallery covers until the selected view renders', async () => {
  let finishRequest;
  const { context, calls } = createContext({
    fetchAndRenderResult: new Promise((resolve) => {
      finishRequest = resolve;
    }),
  });

  context.handleSidebarArtistSelectionClick(createSidebarArtistEvent('Broadcast').event);

  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, []);

  finishRequest(true);
  await Promise.resolve();
  await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.resumeSelectedArtistCoverLoadsAfterUserAction)),
    [9],
  );
});

test('all-artists cover suspension survives a queued production view request', async () => {
  const { context, calls } = createContext({ fetchAndRenderResult: false });
  const { event } = createAllArtistsEvent();
  context.state.ui.activeViewRequestController = {};
  context.state.ui.pendingViewRequest = { url: '/view-data?queued=1' };

  context.handleGalleryBootstrapClick(event);
  await Promise.resolve();

  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, []);
  const resumeTimer = calls.scheduledSearchCommits.find((entry) => entry.delay === 16);
  assert.ok(resumeTimer, 'queued navigation should retain scheduler suspension until the request lifecycle settles');
  context.state.ui.activeViewRequestController = null;
  context.state.ui.pendingViewRequest = null;
  resumeTimer.callback();

  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
});

for (const completionOrder of [[2, 1], [1, 2]]) {
  test(`overlapping all-artists navigations release their own cover tokens in ${completionOrder.join('-')} completion order`, async () => {
    const pendingRequests = new Map();
    const { context, calls } = createContext({
      fetchAndRenderResult(callNumber) {
        return new Promise((resolve) => pendingRequests.set(callNumber, resolve));
      },
    });

    context.handleGalleryBootstrapClick(createAllArtistsEvent().event);
    context.handleGalleryBootstrapClick(createAllArtistsEvent().event);

    assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 2);
    assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, []);

    pendingRequests.get(completionOrder[0])(true);
    await Promise.resolve();
    await Promise.resolve();
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(
      JSON.parse(JSON.stringify(calls.resumeSelectedArtistCoverLoadsAfterUserAction)),
      [completionOrder[0] === 1 ? 9 : 10],
    );

    pendingRequests.get(completionOrder[1])(true);
    await Promise.resolve();
    await Promise.resolve();
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(
      JSON.parse(JSON.stringify(calls.resumeSelectedArtistCoverLoadsAfterUserAction)),
      completionOrder.map((requestNumber) => (requestNumber === 1 ? 9 : 10)),
    );
  });
}

test('sidebar artist selection reuses the rendered sidebar and updates only previous and clicked links before fetch', () => {
  const { context, calls } = createContext();
  const sidebarArtists = [
    { artist: 'A.C.T', count: 1 },
    { artist: 'Broadcast', count: 2 },
  ];
  context.state.view.artists_sidebar = sidebarArtists;
  context.state.view.show_all_artists_sidebar_link = true;
  context.state.gallery.sidebarArtistsOverride = null;
  const selection = createImmediateSidebarArtistEvent(sidebarArtists);

  const handled = context.handleSidebarArtistSelectionClick(selection.event);

  assert.equal(handled, true);
  assert.equal(selection.wasPrevented(), true);
  assert.equal(context.state.gallery.sidebarArtistsOverride, sidebarArtists);
  assert.equal(calls.deepCloneJson, 0);
  assert.equal(calls.renderSidebar, 0);
  assert.deepEqual(calls.sequence, ['fetchAndRender']);
  assert.equal(selection.previousLink.active, false);
  assert.equal(selection.previousLink.ariaCurrent, '');
  assert.equal(selection.selectedLink.active, true);
  assert.equal(selection.selectedLink.ariaCurrent, 'true');
  assert.equal(selection.sidebarList.albumHavenActiveSidebarLink, selection.selectedLink);
  assert.deepEqual(selection.mutations, [
    'A.C.T:remove:active',
    'Broadcast:add:active',
  ]);
});

test('sidebar artist selection dispatches before a full sidebar fallback when rendered structure changed', () => {
  const { context, calls } = createContext();
  const sidebarArtists = [
    { artist: 'A.C.T', count: 1 },
    { artist: 'Broadcast', count: 2 },
  ];
  context.state.view.artists_sidebar = sidebarArtists;
  context.state.view.show_all_artists_sidebar_link = true;
  context.state.gallery.sidebarArtistsOverride = null;
  const selection = createImmediateSidebarArtistEvent(sidebarArtists, 'Broadcast', {
    renderedSource: [{ artist: 'Stale artist', count: 1 }],
  });

  const handled = context.handleSidebarArtistSelectionClick(selection.event);

  assert.equal(handled, true);
  assert.equal(calls.deepCloneJson, 0);
  assert.deepEqual(calls.sequence, ['fetchAndRender', 'renderSidebar']);
  assert.equal(selection.previousLink.active, true);
  assert.equal(selection.selectedLink.active, false);
});

test('root sidebar selection keeps the current gallery mounted when no optimistic artist view is available', () => {
  const { context, calls } = createContext();
  const sidebarArtists = [
    { artist: 'A.C.T', count: 1 },
    { artist: 'Broadcast', count: 2 },
  ];
  context.state.view = {
    query: '',
    selected_artist: '',
    all_artists_active: true,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    related_artists: [],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'A.C.T',
      albums: [{ key: 'act-one' }],
    }, {
      artist: 'Broadcast',
      albums: [{ key: 'broadcast-one' }, { key: 'broadcast-two' }],
    }],
    artists_sidebar: sidebarArtists,
    show_all_artists_sidebar_link: true,
  };
  context.state.gallery.sidebarArtistsOverride = null;
  const selection = createImmediateSidebarArtistEvent(sidebarArtists, 'Broadcast');

  const handled = context.handleSidebarArtistSelectionClick(selection.event);

  assert.equal(handled, true);
  assert.deepEqual(calls.applyViewPayload, []);
  assert.deepEqual(calls.renderView, []);
  assert.equal(context.state.view.selected_artist, '');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.artist_groups)), [{
    artist: 'A.C.T',
    albums: [{ key: 'act-one' }],
  }, {
    artist: 'Broadcast',
    albums: [{ key: 'broadcast-one' }, { key: 'broadcast-two' }],
  }]);
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.fetchAndRender[0].url, '/view-data?artist=&gallery_scope=all&omit_sidebar=1');
  // The address names the chosen artist when its request starts, before the response.
  assert.equal(calls.fetchAndRender[0].runtimeOptions.pushViewNow.selected_artist, 'Broadcast');
});

test('unrelated sidebar artist selection clears the stale family panel while its view request loads', () => {
  const { context, calls } = createContext();
  const sidebarArtists = [
    { artist: 'Neal Morse', count: 3 },
    { artist: 'Broadcast', count: 2 },
  ];
  context.state.view = {
    query: 'progressive',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library'],
    related_filter_artists: ['The Neal Morse Band'],
    primary_filter_active: false,
    related_artists: ['The Neal Morse Band'],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-one' }],
    }],
    family_artist_groups: [{
      artist: 'The Neal Morse Band',
      albums: [{ key: 'nmb-one' }],
    }],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-one' }],
    }, {
      artist: 'The Neal Morse Band',
      albums: [{ key: 'nmb-one' }],
    }],
    artists_sidebar: sidebarArtists,
    show_all_artists_sidebar_link: true,
  };
  context.state.gallery.sidebarArtistsOverride = null;
  const selection = createImmediateSidebarArtistEvent(sidebarArtists, 'Broadcast');

  const handled = context.handleSidebarArtistSelectionClick(selection.event);

  assert.equal(handled, true);
  assert.equal(context.state.view.selected_artist, 'Broadcast');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.related_artists)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.primary_artist_groups)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.family_artist_groups)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.artist_groups)), []);
  assert.deepEqual(calls.sequence, ['fetchAndRender']);
});

// Owner 2026-11-21: an artist clicked while the server restarted kept the tree and heading on it, the URL on the old
// artist and an empty gallery; the cleared search then read "All artists 0" from that placeholder view.
test('an unrelated sidebar artist that fails to load puts back the page it left and says so', async () => {
  for (const newerNavigation of [false, true]) {
    const { context, calls } = createContext({ fetchAndRenderResult: Promise.reject(new TypeError('Failed to fetch')) });
    const sidebarArtists = [{ artist: 'Neal Morse', count: 3 }, { artist: 'Broadcast', count: 2 }];
    const searchView = {
      query: 'progressive',
      selected_artist: 'Neal Morse',
      all_artists_active: false,
      gallery_scope: 'all',
      visible_library_categories: ['main_library'],
      related_filter_artists: [],
      primary_filter_active: false,
      related_artists: ['The Neal Morse Band'],
      primary_artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'neal-morse-one' }] }],
      family_artist_groups: [{ artist: 'The Neal Morse Band', albums: [{ key: 'nmb-one' }] }],
      artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'neal-morse-one' }] }],
      artists_sidebar: sidebarArtists,
      artist_count: 2,
      show_all_artists_sidebar_link: true,
    };
    context.state.view = searchView;
    context.state.gallery.sidebarArtistsOverride = null;

    context.handleSidebarArtistSelectionClick(createImmediateSidebarArtistEvent(sidebarArtists, 'Broadcast').event);
    assert.equal(context.state.view.selected_artist, 'Broadcast');
    const newerView = { ...searchView, selected_artist: 'Yes' };
    if (newerNavigation) context.state.view = newerView;
    await new Promise((resolve) => setImmediate(resolve));

    if (newerNavigation) {
      assert.equal(context.state.view, newerView);
      assert.equal(calls.showToast.length, 0);
    } else {
      assert.equal(context.state.view.selected_artist, 'Neal Morse');
      assert.equal(context.state.view.artist_count, 2);
      assert.deepEqual(context.state.view.artist_groups, searchView.artist_groups);
      assert.equal(context.state.gallery.sidebarArtistsOverride, null);
      assert.deepEqual(calls.showToast.map(({ message, level }) => [message, level]), [
        ['This artist could not be loaded. Try again.', 'error'],
      ]);
    }
  }
});

test('tree selection preserves search while rendering an optimistic selected-artist view before fetch', () => {
  const { context, calls } = createContext();
  context.state.view = {
    query: 'bi2',
    selected_artist: '',
    all_artists_active: true,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    show_all_artists_sidebar_link: true,
    artists_sidebar: [
      { artist: 'БИ-2', count: 2 },
      { artist: 'Broadcast', count: 1 },
    ],
    primary_artist_groups: [{
      artist: 'БИ-2',
      albums: [{ key: 'bi2-1' }, { key: 'bi2-2' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'БИ-2',
      albums: [{ key: 'bi2-1' }, { key: 'bi2-2' }],
    }],
  };
  context.state.gallery.sidebarArtistsOverride = null;
  const { event, wasPrevented } = createSidebarArtistEvent('БИ-2');

  context.handleSidebarArtistSelectionClick(event);

  assert.equal(wasPrevented(), true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.applyViewPayload)), [{
    payload: {
      query: 'bi2',
      selected_artist: 'БИ-2',
      all_artists_active: false,
      gallery_scope: 'all',
      visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
      related_filter_artists: [],
      primary_filter_active: false,
      search_context: { selected_artist: 'БИ-2', selected_artist_source: 'requested_artist' },
      show_all_artists_sidebar_link: true,
      artists_sidebar: [
        { artist: 'БИ-2', count: 2 },
        { artist: 'Broadcast', count: 1 },
      ],
      primary_artist_groups: [{
        artist: 'БИ-2',
        albums: [{ key: 'bi2-1' }, { key: 'bi2-2' }],
      }],
      family_artist_groups: [],
      artist_groups: [{
        artist: 'БИ-2',
        albums: [{ key: 'bi2-1' }, { key: 'bi2-2' }],
      }],
      related_artists: [],
      artist_count: 1,
      album_count: 2,
    },
    runtimeOptions: { trackSidebarReveal: false },
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.renderView)), [{
    preserveScroll: true,
    resetScrollForUserArtistSelection: true,
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.pushBrowserViewState)), [{
    query: 'bi2',
    selected_artist: 'БИ-2',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: { selected_artist: 'БИ-2', selected_artist_source: 'requested_artist' },
    show_all_artists_sidebar_link: true,
    artists_sidebar: [
      { artist: 'БИ-2', count: 2 },
      { artist: 'Broadcast', count: 1 },
    ],
    primary_artist_groups: [{
      artist: 'БИ-2',
      albums: [{ key: 'bi2-1' }, { key: 'bi2-2' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'БИ-2',
      albums: [{ key: 'bi2-1' }, { key: 'bi2-2' }],
    }],
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender)), [{
    url: '/view-data?artist=&gallery_scope=all&omit_sidebar=1',
    push: false,
    runtimeOptions: {
      preserveScroll: true,
      restartIfSameUrl: true,
      skipPendingViewTransition: true,
    },
  }]);
});

test('tree selection preserves search while reusing a matching result during reconciliation', () => {
  const { context, calls } = createContext();
  context.state.view = {
    ...context.state.view,
    query: 'Ария',
    selected_artist: '',
    all_artists_active: true,
    artist_groups: [
      {
        artist: 'Broadcast',
        albums: [{ key: 'broadcast-tender-buttons' }, { key: 'broadcast-work-and-non-work' }],
      },
      {
        artist: 'БИ-2',
        albums: [{ key: 'bi-2-moloko' }],
      },
    ],
    artists_sidebar: [
      { artist: 'Broadcast', count: 2 },
      { artist: 'БИ-2', count: 1 },
    ],
  };
  const initialView = JSON.parse(JSON.stringify(context.state.view));
  const { event, wasPrevented } = createSidebarArtistEvent('БИ-2');

  context.handleSidebarArtistSelectionClick(event);

  assert.equal(wasPrevented(), true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.applyViewPayload)), [{
    payload: {
      ...initialView,
      query: 'Ария',
      selected_artist: 'БИ-2',
      all_artists_active: false,
      visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
      related_filter_artists: [],
      primary_filter_active: false,
      search_context: { selected_artist: 'БИ-2', selected_artist_source: 'requested_artist' },
      related_artists: [],
      primary_artist_groups: [{
        artist: 'БИ-2',
        albums: [{ key: 'bi-2-moloko' }],
      }],
      family_artist_groups: [],
      artist_groups: [{
        artist: 'БИ-2',
        albums: [{ key: 'bi-2-moloko' }],
      }],
      artist_count: 1,
      album_count: 1,
    },
    runtimeOptions: {
      trackSidebarReveal: false,
    },
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.renderView)), [{
    preserveScroll: true,
    resetScrollForUserArtistSelection: true,
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.pushBrowserViewState)), [{
    ...initialView,
    query: 'Ария',
    selected_artist: 'БИ-2',
    all_artists_active: false,
    visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: { selected_artist: 'БИ-2', selected_artist_source: 'requested_artist' },
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender)), [{
    url: '/view-data?artist=&gallery_scope=all&omit_sidebar=1',
    push: false,
    runtimeOptions: {
      preserveScroll: true,
      restartIfSameUrl: true,
      skipPendingViewTransition: true,
    },
  }]);
});

test('tree selection preserves search while restoring a cached artist preview before reconciliation', () => {
  const cachedSelectedArtistView = {
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    related_artists: ['Cosmic Cathedral', 'The Neal Morse Band'],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-one', preview_only: true }],
    }],
    family_artist_groups: [{
      artist: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-deep-water', preview_only: true }],
    }],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-one', preview_only: true }],
    }, {
      artist: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-deep-water', preview_only: true }],
    }],
    artist_count: 2,
    album_count: 2,
  };
  const { context, calls } = createContext({
    cachedSelectedArtistView,
  });
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Cosmic Cathedral',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: true,
    artist_groups: [{
      artist: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-deep-water' }],
    }],
    primary_artist_groups: [{
      artist: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-deep-water' }],
    }],
    family_artist_groups: [],
    artists_sidebar: [
      { artist: 'Neal Morse', count: 12 },
      { artist: 'Cosmic Cathedral', count: 1 },
    ],
  };
  const { event, wasPrevented } = createSidebarArtistEvent('Neal Morse');
  const expectedNextView = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: { selected_artist: 'Neal Morse', selected_artist_source: 'requested_artist' },
  };
  const originalViewStateRevision = 11;
  context.state.ui.viewStateRevision = originalViewStateRevision;

  context.handleSidebarArtistSelectionClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(
    context.state.ui.viewStateRevision,
    originalViewStateRevision + 1,
    'the cached artist transition must invalidate older completion-refresh ownership',
  );
  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(calls.applyViewPayload[0].runtimeOptions.trackSidebarReveal, false);
  assert.equal(calls.applyViewPayload[0].payload.selected_artist, 'Neal Morse');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.applyViewPayload[0].payload.related_artists)), ['Cosmic Cathedral', 'The Neal Morse Band']);
  assert.equal(calls.applyViewPayload[0].payload.primary_artist_groups[0].artist, 'Neal Morse');
  assert.equal(calls.applyViewPayload[0].payload.family_artist_groups[0].artist, 'Cosmic Cathedral');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.renderView)), [{
    preserveScroll: true,
    resetScrollForUserArtistSelection: true,
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.pushBrowserViewState)), [{
    ...expectedNextView,
  }]);
  assert.equal(calls.fetchAndRender.length, 0);
  assert.equal(calls.scheduledSearchCommits.length, 1);
  assert.equal(calls.scheduledSearchCommits[0].delay, 1200);
  calls.scheduledSearchCommits[0].callback();
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender)), [{
    url: '/view-data?artist=&gallery_scope=all&omit_sidebar=1',
    push: false,
    runtimeOptions: {
      preserveScroll: true,
      skipPendingViewTransition: true,
    },
  }]);
});

test('handleSidebarArtistSelectionClick does not reconcile a complete cached selected artist gallery', () => {
  const completeAlbums = Array.from({ length: 10 }, (_, index) => ({
    key: `neal-morse-${index + 1}`,
  }));
  const cachedSelectedArtistView = {
    query: 'The Neal Morse Band',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{ artist: 'Neal Morse', albums: completeAlbums }],
    family_artist_groups: [],
    artist_groups: [{ artist: 'Neal Morse', albums: completeAlbums }],
    artists_sidebar: [{ artist: 'Neal Morse', count: 10 }],
    artist_sections: ['Neal Morse', 'Cosmic Cathedral', 'The Neal Morse Band'].map((artist) => ({ artist, sections: [], albums: {} })),
    artist_count: 1,
    album_count: 10,
  };
  const { context, calls } = createContext({ cachedSelectedArtistView });
  context.state.view = {
    ...context.state.view,
    query: 'The Neal Morse Band',
    selected_artist: 'The Neal Morse Band',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: [{ artist: 'The Neal Morse Band', albums: [{ key: 'nmb-one' }] }],
    primary_artist_groups: [{ artist: 'The Neal Morse Band', albums: [{ key: 'nmb-one' }] }],
    family_artist_groups: [],
    artists_sidebar: [
      { artist: 'Neal Morse', count: 10 },
      { artist: 'The Neal Morse Band', count: 10 },
    ],
  };
  const { event } = createSidebarArtistEvent('Neal Morse');

  context.handleSidebarArtistSelectionClick(event);

  assert.equal(context.state.view.selected_artist, 'Neal Morse');
  assert.equal(context.state.view.primary_artist_groups[0].albums.length, 10);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.deepEqual(calls.scheduledSearchCommits, []);
});

test('handleSidebarArtistSelectionClick asks the server once for an artist whose sections are not loaded', () => {
  const completeAlbums = Array.from({ length: 10 }, (_, index) => ({
    key: `neal-morse-${index + 1}`,
  }));
  const cachedSelectedArtistView = {
    query: 'The Neal Morse Band',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{ artist: 'Neal Morse', albums: completeAlbums }],
    family_artist_groups: [],
    artist_groups: [{ artist: 'Neal Morse', albums: completeAlbums }],
    artists_sidebar: [{ artist: 'Neal Morse', count: 10 }],
    artist_count: 1,
    album_count: 10,
  };
  const { context, calls } = createContext({ cachedSelectedArtistView });
  context.state.view = {
    ...context.state.view,
    query: 'The Neal Morse Band',
    selected_artist: 'The Neal Morse Band',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: [{ artist: 'The Neal Morse Band', albums: [{ key: 'nmb-one' }] }],
    primary_artist_groups: [{ artist: 'The Neal Morse Band', albums: [{ key: 'nmb-one' }] }],
    family_artist_groups: [],
    artists_sidebar: [
      { artist: 'Neal Morse', count: 10 },
      { artist: 'The Neal Morse Band', count: 10 },
    ],
  };
  const { event } = createSidebarArtistEvent('Neal Morse');

  context.handleSidebarArtistSelectionClick(event);

  assert.equal(context.state.view.selected_artist, 'Neal Morse');
  assert.equal(context.state.view.primary_artist_groups[0].albums.length, 10);
  // The page is drawn from what is loaded at once; one timed request then brings the artist's sections.
  assert.deepEqual(calls.fetchAndRender, []);
  assert.equal(calls.scheduledSearchCommits.length, 1);
});

test('Album Details removal action opens the shared missing-album confirmation', () => {
  const { context, calls } = createContext();
  const album = {
    key: 'transatlantic-roine-stolt-mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    inventory_status: 'missing',
    missing_since: '2026-09-03T12:00:00Z',
  };
  context.resolveTrackModalActionAlbum = () => album;
  let prevented = false;
  const button = {};

  context.handleGalleryBootstrapClick({
    preventDefault() { prevented = true; },
    target: {
      closest(selector) {
        return selector === '[data-remove-missing-album="1"]' ? button : null;
      },
    },
  });

  assert.equal(prevented, true);
  assert.deepEqual(calls.missingAlbumRemovalConfirms, [{
    album,
    runtimeOptions: { source: 'album-details' },
  }]);
});

test('tree selection preserves search while reconciling a family artist that matched search content', () => {
  const { context, calls } = createContext();
  context.state.view = {
    ...context.state.view,
    query: 'transatlantic',
    selected_artist: 'Transatlantic',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Transatlantic',
      selected_artist_source: 'auto_top_match',
      artist_name_match_artists: ['Transatlantic'],
    },
    related_artists: ['Neal Morse'],
    primary_artist_groups: [{
      artist: 'Transatlantic',
      albums: [{ key: 'transatlantic-smpte' }],
    }],
    family_artist_groups: [{
      artist: 'Neal Morse',
      albums: [
        { key: 'neal-one' },
        { key: 'neal-transatlantic-demos' },
      ],
    }],
    artist_groups: [],
    artists_sidebar: [
      { artist: 'Transatlantic', count: 1 },
      { artist: 'Neal Morse', count: 1 },
    ],
  };
  const { event } = createSidebarArtistEvent('Neal Morse');

  context.handleSidebarArtistSelectionClick(event);

  assert.equal(context.state.view.selected_artist, 'Neal Morse');
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.pushBrowserViewState[0].query, 'transatlantic');
  assert.equal(calls.pushBrowserViewState[0].selected_artist, 'Neal Morse');
});

test('exact artist-name search leaves its complete selected gallery mounted', () => {
  const mountedAlbums = Array.from({ length: 18 }, (_, index) => ({
    key: `transatlantic-${index + 1}`,
    preview_only: index >= 12,
  }));
  const { context, calls } = createContext();
  context.state.view = {
    ...context.state.view,
    query: 'transatlantic',
    selected_artist: 'Transatlantic',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Transatlantic',
      selected_artist_source: 'auto_top_match',
      artist_name_match_artists: ['Transatlantic'],
    },
    related_artists: ['Neal Morse'],
    primary_artist_groups: [{
      artist: 'Transatlantic',
      albums: mountedAlbums,
    }],
    family_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-transatlantic-demos' }],
    }],
    artist_groups: [],
    artists_sidebar: [
      { artist: 'Transatlantic', count: 18 },
      { artist: 'Neal Morse', count: 1 },
    ],
  };
  const { event } = createSidebarArtistEvent('Transatlantic');
  let galleryControlRefreshes = 0;
  context.updateGalleryMainControls = () => { galleryControlRefreshes += 1; };

  context.handleSidebarArtistSelectionClick(event);

  assert.equal(context.state.view.primary_artist_groups[0].albums.length, 18);
  assert.deepEqual(calls.applyViewPayload, []);
  assert.deepEqual(calls.renderView, []);
  assert.deepEqual(calls.fetchAndRender, []);
  // Choosing the artist in the tree makes the search's top match the user's own selection, which offers the
  // artist's Non-album tracks (FTC-LOOSE-PERF-001P).
  assert.equal(context.state.view.search_context.selected_artist_source, 'requested_artist');
  assert.deepEqual(context.state.view.search_context.artist_name_match_artists, ['Transatlantic']);
  assert.equal(galleryControlRefreshes, 1);
});

test('handleSidebarArtistSelectionClick ignores a complete cached family view for a content-only search match', () => {
  const cachedSelectedArtistView = {
    query: '',
    selected_artist: 'Neal Morse',
    artists_sidebar: [{ artist: 'Neal Morse', count: 2 }],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-one' }, { key: 'neal-two' }],
    }],
    family_artist_groups: [],
    related_artists: [],
  };
  const { context, calls } = createContext({ cachedSelectedArtistView });
  context.state.view = {
    ...context.state.view,
    query: 'transatlantic',
    selected_artist: 'Transatlantic',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Transatlantic',
      selected_artist_source: 'auto_top_match',
      artist_name_match_artists: ['Transatlantic'],
      direct_match_artists: ['Transatlantic'],
      related_match_artists: [],
    },
    related_artists: ['Neal Morse'],
    primary_artist_groups: [{
      artist: 'Transatlantic',
      albums: [{ key: 'transatlantic-smpte' }],
    }],
    family_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{
        key: 'neal-transatlantic-demos',
        name: 'The Transatlantic Demos',
        preview_only: true,
      }],
    }],
    artist_groups: [],
    artists_sidebar: [
      { artist: 'Transatlantic', count: 1 },
      { artist: 'Neal Morse', count: 1 },
    ],
  };
  const { event } = createSidebarArtistEvent('Neal Morse');

  context.handleSidebarArtistSelectionClick(event);

  assert.deepEqual(
    context.state.view.primary_artist_groups[0].albums.map((album) => album.key),
    ['neal-transatlantic-demos'],
  );
  assert.equal(calls.fetchAndRender.length, 1);
});

test('an album whose corrected title alone matches the search keeps its artist\'s gallery as a tag title match does', () => {
  const clickWith = (album) => {
    const { context, calls } = createContext();
    context.state.view = {
      ...context.state.view,
      query: 'winter embers', selected_artist: 'Lead Artist', all_artists_active: false,
      artist_sections: ['Lead Artist', 'Family Artist'].map((artist) => ({ artist, sections: [], albums: {} })),
      related_filter_artists: [], primary_filter_active: false,
      search_context: {
        selected_artist: 'Lead Artist', artist_name_match_artists: ['Lead Artist'],
        direct_match_artists: ['Lead Artist'], related_match_artists: ['Family Artist'],
      },
      related_artists: ['Family Artist'],
      primary_artist_groups: [{ artist: 'Lead Artist', albums: [{ key: 'lead-one', name: 'Lead One' }] }],
      family_artist_groups: [{ artist: 'Family Artist', albums: [{ key: 'family-one', ...album }] }],
      artist_groups: [],
      artists_sidebar: [{ artist: 'Lead Artist', count: 1 }, { artist: 'Family Artist', count: 1 }],
    };
    // The clicked artist is outside the search's classified artists only when the search never named it.
    context.state.view.search_context.related_match_artists = [];
    context.handleSidebarArtistSelectionClick(createSidebarArtistEvent('Family Artist').event);
    return JSON.stringify([context.state.view, calls.fetchAndRender.map((call) => call)]);
  };
  const byTag = clickWith({ name: 'Winter Embers' });
  const byCorrection = clickWith({ name: 'wntr embrs', display_title: 'Winter Embers' });
  const neither = clickWith({ name: 'wntr embrs', display_title: 'Another Title' });
  const comparable = (value) => value.replaceAll('"name":"Winter Embers"', '"album"')
    .replaceAll('"name":"wntr embrs","display_title":"Winter Embers"', '"album"')
    .replaceAll('"name":"wntr embrs","display_title":"Another Title"', '"album"');
  assert.equal(comparable(byCorrection), comparable(byTag));
  assert.notEqual(comparable(neither), comparable(byTag));
});

test('tree selection preserves search while promoting a visible family group to primary', () => {
  const speedMenu = { hidden: false };
  const { context, calls } = createContext({
    galleryMenuOpen: true,
    problemDropdownOpen: true,
    coverLookupDrawerOpen: true,
    utilityLoopSpeedMenus: [speedMenu],
  });
  context.state.view = {
    ...context.state.view,
    artist_sections: ['Neal Morse', 'Cosmic Cathedral', 'The Neal Morse Band'].map((artist) => ({ artist, sections: [], albums: {} })),
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    related_filter_artists: ['Cosmic Cathedral', 'The Neal Morse Band'],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'auto_top_match',
      artist_name_match_artists: ['Neal Morse'],
      direct_match_artists: ['Neal Morse'],
      related_match_artists: [],
    },
    related_artists: ['Cosmic Cathedral', 'The Neal Morse Band'],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      artist_display: 'Neal Morse',
      albums: [{ key: 'neal-morse-one', preview_only: true }],
    }],
    family_artist_groups: [{
      artist: 'Cosmic Cathedral',
      artist_display: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-deep-water', preview_only: true }],
    }, {
      artist: 'The Neal Morse Band',
      artist_display: 'The Neal Morse Band',
      albums: [{ key: 'the-neal-morse-band-innocence', preview_only: true }],
    }],
    artist_groups: [{
      artist: 'Neal Morse',
      artist_display: 'Neal Morse',
      albums: [{ key: 'neal-morse-one', preview_only: true }],
    }, {
      artist: 'Cosmic Cathedral',
      artist_display: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-deep-water', preview_only: true }],
    }, {
      artist: 'The Neal Morse Band',
      artist_display: 'The Neal Morse Band',
      albums: [{ key: 'the-neal-morse-band-innocence', preview_only: true }],
    }],
    artists_sidebar: [
      { artist: 'Neal Morse', count: 12 },
      { artist: 'Cosmic Cathedral', count: 1 },
      { artist: 'The Neal Morse Band', count: 2 },
    ],
  };
  const initialView = JSON.parse(JSON.stringify(context.state.view));
  const { event, wasPrevented } = createSidebarArtistEvent('Cosmic Cathedral');

  context.handleSidebarArtistSelectionClick(event);

  assert.equal(wasPrevented(), true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.applyViewPayload)), [{
    payload: {
      ...initialView,
      query: 'Neal Morse',
      selected_artist: 'Cosmic Cathedral',
      all_artists_active: false,
      visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
      related_filter_artists: [],
      primary_filter_active: false,
      search_context: { ...initialView.search_context, selected_artist: 'Cosmic Cathedral', selected_artist_source: 'requested_artist' },
      related_artists: ['Neal Morse', 'The Neal Morse Band'],
      primary_artist_groups: [{
        artist: 'Cosmic Cathedral',
        artist_display: 'Cosmic Cathedral',
        albums: [{ key: 'cosmic-cathedral-deep-water', preview_only: true }],
      }],
      related_filter_base_primary_groups: [{
        artist: 'Cosmic Cathedral',
        artist_display: 'Cosmic Cathedral',
        albums: [{ key: 'cosmic-cathedral-deep-water', preview_only: true }],
      }],
      family_artist_groups: [{
        artist: 'Neal Morse',
        artist_display: 'Neal Morse',
        albums: [{ key: 'neal-morse-one', preview_only: true }],
      }, {
        artist: 'The Neal Morse Band',
        artist_display: 'The Neal Morse Band',
        albums: [{ key: 'the-neal-morse-band-innocence', preview_only: true }],
      }],
      related_filter_base_family_groups: [{
        artist: 'Neal Morse',
        artist_display: 'Neal Morse',
        albums: [{ key: 'neal-morse-one', preview_only: true }],
      }, {
        artist: 'The Neal Morse Band',
        artist_display: 'The Neal Morse Band',
        albums: [{ key: 'the-neal-morse-band-innocence', preview_only: true }],
      }],
      artist_groups: [{
        artist: 'Cosmic Cathedral',
        artist_display: 'Cosmic Cathedral',
        albums: [{ key: 'cosmic-cathedral-deep-water', preview_only: true }],
      }, {
        artist: 'Neal Morse',
        artist_display: 'Neal Morse',
        albums: [{ key: 'neal-morse-one', preview_only: true }],
      }, {
        artist: 'The Neal Morse Band',
        artist_display: 'The Neal Morse Band',
        albums: [{ key: 'the-neal-morse-band-innocence', preview_only: true }],
      }],
      artist_count: 3,
      album_count: 3,
    },
    runtimeOptions: {
      trackSidebarReveal: false,
    },
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.renderView)), [{
    preserveScroll: true,
    resetScrollForUserArtistSelection: true,
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.pushBrowserViewState)), [{
    ...initialView,
    query: 'Neal Morse',
    selected_artist: 'Cosmic Cathedral',
    all_artists_active: false,
    visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: { ...initialView.search_context, selected_artist: 'Cosmic Cathedral', selected_artist_source: 'requested_artist' },
  }]);
  assert.equal(calls.fetchAndRender.length, 0);
  assert.equal(calls.scheduledSearchCommits.length, 0);
  assert.equal(calls.hideVersionContextMenu, 1);
  assert.equal(calls.hideGalleryOptionsMenu, 1);
  assert.equal(speedMenu.hidden, true);
  assert.equal(context.state.utility.problemDropdownOpen, false);
  assert.equal(calls.renderUtilityModalContent, 1);
  assert.equal(context.state.coverLookup.drawerOpen, false);
  assert.equal(calls.renderCoverLookupDrawer, 1);
  assert.equal(calls.stopCoverLookupPollingIfIdle, 1);
});

test('retained artist search fetches shared ownership even when mounted member count matches', () => {
  const { context, calls } = createContext();
  const lead = 'Control Signal Lead';
  const partner = 'Control Signal Partner';
  const sharedOwner = `${lead} / ${partner}`;
  const sharedAlbum = {
    key: 'shared-release', name: 'Non-Compilation Cross-Credits',
    album_artist: sharedOwner, artists: [lead, partner, sharedOwner],
  };
  context.state.view = {
    ...context.state.view,
    query: lead,
    selected_artist: lead,
    all_artists_active: false,
    related_artists: [partner, sharedOwner],
    related_filter_artists: [],
    primary_filter_active: false,
    artists_sidebar: [{ artist: partner, count: 1 }],
    primary_artist_groups: [{ artist: lead, albums: [sharedAlbum] }],
    family_artist_groups: [
      { artist: partner, albums: [{ key: 'partner-solo', artists: [partner] }] },
      { artist: sharedOwner, albums: [sharedAlbum] },
    ],
    search_context: {
      artist_name_match_artists: [lead],
      direct_match_artists: [lead],
      related_match_artists: [],
    },
  };
  context.handleSidebarArtistSelectionClick(createSidebarArtistEvent(partner).event);
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(context.state.view.query, lead);
});

for (const authoritativeCount of [1, undefined]) {
  test(`sidebar family selection fetches shared albums missing from a mounted member (count ${authoritativeCount})`, () => {
    const { context, calls } = createContext();
    const lead = 'Control Signal Lead';
    const partner = 'Control Signal Partner';
    const sharedOwner = `${lead} / ${partner}`;
    const sharedAlbum = { key: 'shared-release', name: 'Non-Compilation Cross-Credits' };
    context.state.view = {
      ...context.state.view,
      query: '',
      payload_tier: 'full',
      initial_view_partial: false,
      selected_artist: lead,
      all_artists_active: false,
      related_artists: [partner, sharedOwner],
      related_filter_artists: [],
      primary_filter_active: false,
      artists_sidebar: [{ artist: lead, count: 1 }, { artist: partner, count: authoritativeCount }],
      primary_artist_groups: [{ artist: lead, albums: [sharedAlbum] }],
      family_artist_groups: [
        { artist: partner, albums: [] },
        { artist: sharedOwner, albums: [sharedAlbum] },
      ],
    };
    assert.equal(context.buildOptimisticSidebarArtistSelectionGroups(partner).skipFetch, false);
    context.handleSidebarArtistSelectionClick(createSidebarArtistEvent(partner).event);
    assert.equal(calls.fetchAndRender.length, 1);
  });
}

for (const query of ['', 'Control Signal Partner']) {
  test(`sidebar selection does not demote ambiguous guest appearances into family membership (${query || 'no query'})`, () => {
    const { context, calls } = createContext();
    const lead = 'Control Signal Lead';
    const partner = 'Control Signal Partner';
    const primaryGroups = [{
      artist: partner,
      albums: [
        { key: 'partner-solo', artist_relationship: 'owned' },
        { key: 'lead-solo', artist_relationship: 'featured' },
      ],
    }];
    context.state.view = {
      ...context.state.view,
      query,
      payload_tier: 'full',
      initial_view_partial: false,
      selected_artist: partner,
      all_artists_active: false,
      related_artists: [lead],
      related_filter_artists: [],
      primary_filter_active: false,
      artists_sidebar: [{ artist: lead, count: 1 }, { artist: partner, count: 2 }],
      primary_artist_groups: primaryGroups,
      family_artist_groups: [{ artist: lead, albums: [{ key: 'lead-solo', artist_relationship: 'owned' }] }],
    };

    context.handleSidebarArtistSelectionClick(createSidebarArtistEvent(lead).event);

    assert.equal(calls.fetchAndRender.length, 1);
    assert.equal(calls.buildApiUrl.at(-1).selected_artist, lead);
    assert.equal(calls.buildApiUrl.at(-1).query, query);
    assert.equal(context.state.view.primary_artist_groups, primaryGroups,
      'Keep the old gallery until authoritative family membership arrives');
    assert.equal(calls.renderView.length, 0);
  });
}

test('no-query sidebar family selection reuses the complete mounted family without fetch or reconcile', () => {
  const { context, calls } = createContext();
  const sidebarArtists = [
    { artist: 'Neal Morse', count: 12 },
    { artist: 'Cosmic Cathedral', count: 1 },
    { artist: 'The Neal Morse Band', count: 2 },
  ];
  context.state.view = {
    ...context.state.view,
    artist_sections: ['Neal Morse', 'Cosmic Cathedral', 'The Neal Morse Band'].map((artist) => ({ artist, sections: [], albums: {} })),
    query: '',
    payload_tier: 'full',
    initial_view_partial: false,
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    related_artists: ['Cosmic Cathedral', 'The Neal Morse Band'],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      artist_display: 'Neal Morse',
      albums: [{ key: 'neal-morse-one' }],
    }],
    family_artist_groups: [{
      artist: 'Cosmic Cathedral',
      artist_display: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-deep-water', preview_only: true }],
    }, {
      artist: 'The Neal Morse Band',
      artist_display: 'The Neal Morse Band',
      albums: [{ key: 'the-neal-morse-band-innocence', preview_only: true }],
    }],
    artist_groups: [{
      artist: 'Chronological',
      artist_display: 'Chronological',
      albums: [
        { key: 'neal-morse-one' },
        { key: 'cosmic-cathedral-deep-water' },
        { key: 'the-neal-morse-band-innocence' },
      ],
    }],
    artists_sidebar: sidebarArtists,
  };
  context.state.gallery.sidebarArtistsOverride = sidebarArtists;
  const selection = createImmediateSidebarArtistEvent(
    sidebarArtists,
    'Cosmic Cathedral',
    { previousArtist: 'Neal Morse' },
  );

  const handled = context.handleSidebarArtistSelectionClick(selection.event);

  assert.equal(handled, true);
  assert.equal(selection.wasPrevented(), true);
  assert.equal(context.state.view.selected_artist, 'Cosmic Cathedral');
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.primary_artist_groups)),
    [{
      artist: 'Cosmic Cathedral',
      artist_display: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-deep-water', preview_only: true }],
    }],
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.family_artist_groups)),
    [{
      artist: 'Neal Morse',
      artist_display: 'Neal Morse',
      albums: [{ key: 'neal-morse-one' }],
    }, {
      artist: 'The Neal Morse Band',
      artist_display: 'The Neal Morse Band',
      albums: [{ key: 'the-neal-morse-band-innocence', preview_only: true }],
    }],
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.related_artists)),
    ['Neal Morse', 'The Neal Morse Band'],
  );
  assert.equal(calls.fetchAndRender.length, 0);
  assert.equal(calls.scheduledSearchCommits.length, 0);
  assert.deepEqual(calls.renderLibraryLoader, []);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.renderView)), [{
    preserveScroll: true,
    resetScrollForUserArtistSelection: true,
    preserveMountedGalleryChildren: true,
  }]);
  assert.equal(calls.pushBrowserViewState.length, 1);
  assert.equal(calls.pushBrowserViewState[0].selected_artist, 'Cosmic Cathedral');
  assert.equal(selection.previousLink.active, false);
  assert.equal(selection.selectedLink.active, true);
});

test('no-query sidebar family selection fetches when the mounted family payload is partial', () => {
  const { context, calls } = createContext();
  context.state.view = {
    ...context.state.view,
    query: '',
    payload_tier: 'sidebar',
    initial_view_partial: true,
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    related_artists: ['Cosmic Cathedral'],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-preview', preview_only: true }],
    }],
    family_artist_groups: [{
      artist: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-preview', preview_only: true }],
    }],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-preview', preview_only: true }],
    }, {
      artist: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-preview', preview_only: true }],
    }],
  };

  context.handleSidebarArtistSelectionClick(
    createSidebarArtistEvent('Cosmic Cathedral').event,
  );

  assert.equal(calls.applyViewPayload.length, 0);
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.scheduledSearchCommits.length, 0);
});

test('no-query sidebar selection fetches for an artist outside the complete mounted family', () => {
  const { context, calls } = createContext();
  context.state.view = {
    ...context.state.view,
    query: '',
    payload_tier: 'full',
    initial_view_partial: false,
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    related_artists: ['Cosmic Cathedral'],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-one' }],
    }],
    family_artist_groups: [{
      artist: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-one' }],
    }],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-one' }],
    }, {
      artist: 'Cosmic Cathedral',
      albums: [{ key: 'cosmic-cathedral-one' }],
    }],
  };

  context.handleSidebarArtistSelectionClick(
    createSidebarArtistEvent('Broadcast').event,
  );

  assert.equal(context.state.view.selected_artist, 'Broadcast');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.artist_groups)), []);
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.scheduledSearchCommits.length, 0);
});

test('handleGalleryBootstrapClick resolves duplicate-folder actions from the current modal album state', () => {
  const { context, calls } = createContext();
  const duplicateFolderButton = {};
  let prevented = false;

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '[data-open-track-modal-duplicate-folder="1"]' ? duplicateFolderButton : null;
      },
    },
    preventDefault() {
      prevented = true;
    },
  });

  assert.equal(prevented, true);
  assert.deepEqual(calls.resolveTrackModalDuplicateSourceAlbum, [duplicateFolderButton]);
  assert.deepEqual(calls.openAlbumInExplorer, [{ key: 'duplicate-source-album' }]);
});

test('Album Details Edit Tags uses the active duplicate Files source', () => {
  const { context } = createContext();
  const sourceButtons = [{ sourceIndex: 0 }, { sourceIndex: 1 }];
  const sourceAlbums = [
    {
      key: 'shared-album',
      tracks: [{ path: 'C:/Music/Holy War/01.flac', album: 'Holy War' }],
    },
    {
      key: 'shared-album',
      tracks: [{ path: 'D:/Music/Holy War/01.flac', album: 'HOLY WÄR' }],
    },
  ];
  const opened = [];
  context.resolveTrackModalDuplicateSourceAlbum = (button) => sourceAlbums[button.sourceIndex];
  context.openTagEditor = (album, options) => opened.push({ album, options });

  for (const button of sourceButtons) {
    context.handleGalleryBootstrapClick({
      target: {
        closest(selector) {
          return selector === '[data-open-track-modal-editor="1"]' ? button : null;
        },
      },
      preventDefault() {},
    });
  }

  assert.deepEqual(
    opened.map(({ album }) => album.tracks[0].path),
    ['C:/Music/Holy War/01.flac', 'D:/Music/Holy War/01.flac'],
  );
  assert.deepEqual(
    opened.map(({ album }) => album.tracks[0].album),
    ['Holy War', 'HOLY WÄR'],
  );
  assert.deepEqual(opened.map(({ album }) => album.key), ['shared-album', 'shared-album']);
  assert.deepEqual(opened.map(({ options }) => ({ ...options })), [
    { tracksMode: 'all' },
    { tracksMode: 'all' },
  ]);
});

test('album context Edit Tags closes the menu before opening the full-album editor', () => {
  const { context } = createContext();
  const album = {
    key: 'context-album',
    allowed_actions: { 'library.files.edit_tags': true },
  };
  const menu = { dataset: { albumKey: album.key, originCardKey: 'context-album-card' } };
  const action = {
    getAttribute(name) {
      return name === 'data-album-card-action' ? 'edit-tags' : '';
    },
  };
  const order = [];
  context.document.getElementById = (id) => (id === 'album-card-context-menu' ? menu : null);
  context.resolveGalleryCardAlbum = (key) => (key === album.key ? album : null);
  context.hideAlbumCardContextMenu = () => order.push('close');
  context.openTagEditor = (editedAlbum, options) => order.push({ editedAlbum, options });

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '[data-album-card-action]' ? action : null;
      },
    },
    preventDefault() {},
  });

  assert.equal(order[0], 'close');
  assert.equal(order[1].editedAlbum, album);
  // The card the menu was opened from stays framed while Edit Tags is open (owner, 2026-12-07).
  assert.deepEqual({ ...order[1].options }, { tracksMode: 'all', originCardKey: 'context-album-card' });
});

test('album context Edit Tags retains its target across post-save gallery reconciliation', () => {
  const { context } = createContext();
  const rightClickedAlbum = {
    key: 'renamed-album-before-refresh',
    allowed_actions: { 'library.files.edit_tags': true },
  };
  const menu = {
    dataset: { albumKey: rightClickedAlbum.key },
    albumContext: rightClickedAlbum,
  };
  const action = {
    getAttribute(name) {
      return name === 'data-album-card-action' ? 'edit-tags' : '';
    },
  };
  const opened = [];
  context.document.getElementById = (id) => (id === 'album-card-context-menu' ? menu : null);
  // Save-task reconciliation can replace the gallery index after the menu is
  // painted but before the user clicks its action.
  context.resolveGalleryCardAlbum = () => null;
  context.hideAlbumCardContextMenu = () => {};
  context.openTagEditor = (album, options) => opened.push({ album, options });

  context.handleGalleryBootstrapClick({
    target: {
      closest(selector) {
        return selector === '[data-album-card-action]' ? action : null;
      },
    },
    preventDefault() {},
  });

  assert.equal(opened.length, 1);
  assert.equal(opened[0].album, rightClickedAlbum);
  assert.deepEqual({ ...opened[0].options }, { tracksMode: 'all', originCardKey: '' });
});

test('exact artist search immediately highlights the unique rendered sidebar artist', () => {
  const unresolvedRequest = new Promise(() => {});
  const sidebarArtists = [
    { artist: 'A.C.T', count: 1 },
    { artist: 'Neal Morse', count: 13 },
  ];
  const { context, calls } = createContext({
    searchInputValue: 'neal morse',
    fetchAndRenderResult: unresolvedRequest,
  });
  const selection = createImmediateSidebarArtistEvent(sidebarArtists, 'Neal Morse');
  context.state.gallery.sidebarArtistsOverride = sidebarArtists;
  context.document.querySelectorAll = (selector) => (
    selector === '#sidebar-list [data-sidebar-artist]'
      ? [selection.selectedLink]
      : []
  );

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(selection.previousLink.active, false);
  assert.equal(selection.previousLink.ariaCurrent, '');
  assert.equal(selection.selectedLink.active, true);
  assert.equal(selection.selectedLink.ariaCurrent, 'true');
  assert.equal(context.state.ui.pendingSidebarSelectedArtist, 'Neal Morse');
  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].query, 'neal morse');
  assert.equal(calls.buildApiUrl[0].selected_artist, '');
  assert.equal(calls.fetchAndRender.length, 1);
});

test('exact artist search rerenders a mounted match after sidebar hydration replaces its source', () => {
  const unresolvedRequest = new Promise(() => {});
  const sidebarArtists = [
    { artist: 'A.C.T', count: 1 },
    { artist: 'Neal Morse', count: 13 },
  ];
  const { context, calls } = createContext({
    searchInputValue: 'neal morse',
    fetchAndRenderResult: unresolvedRequest,
  });
  const selection = createImmediateSidebarArtistEvent(sidebarArtists, 'Neal Morse');
  context.state.gallery.sidebarArtistsOverride = sidebarArtists.map(entry => ({ ...entry }));
  context.document.querySelectorAll = selector => (
    selector === '#sidebar-list [data-sidebar-artist]'
      ? [selection.selectedLink]
      : []
  );

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(context.state.ui.pendingSidebarSelectedArtist, 'Neal Morse');
  assert.equal(context.state.ui.pendingSidebarAllArtistsActive, false);
  assert.equal(context.state.ui.pendingSidebarRevealArtist, 'Neal Morse');
  assert.equal(calls.renderSidebar, 1);
  assert.equal(calls.fetchAndRender.length, 1);
});

test('exact search for the mounted selected artist retains its complete gallery and scroll', () => {
  const unresolvedRequest = new Promise(() => {});
  const albums = Array.from({ length: 141 }, (_, index) => ({ key: `ddt-${index}` }));
  const sidebarArtists = [{ artist: 'ДДТ', count: albums.length }];
  const { context, calls } = createContext({
    searchInputValue: 'ДДТ',
    fetchAndRenderResult: unresolvedRequest,
    useProductionBuildApiUrl: true,
  });
  const selection = createImmediateSidebarArtistEvent(sidebarArtists, 'ДДТ');
  context.state.gallery.sidebarArtistsOverride = sidebarArtists;
  context.state.view = {
    ...context.state.view,
    query: '',
    selected_artist: 'ДДТ',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    artists_sidebar: sidebarArtists,
    primary_artist_groups: [{ artist: 'ДДТ', albums }],
    family_artist_groups: [],
    artist_groups: [{ artist: 'ДДТ', albums }],
    listen_through_scope_candidates: {
      artist: {
        artist_ref: 'ДДТ',
        local_completion_denominator: { album_count: albums.length },
      },
    },
  };
  context.document.querySelectorAll = (selector) => (
    selector === '#sidebar-list [data-sidebar-artist]' ? [selection.selectedLink] : []
  );

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(context.state.view.query, 'ДДТ');
  assert.equal(context.state.view.selected_artist, 'ДДТ');
  assert.equal(context.state.view.artist_groups[0].artist, 'ДДТ');
  assert.equal(context.state.view.artist_groups[0].albums.length, albums.length);
  assert.equal(calls.fetchAndRender.length, 1);
  const requestUrl = new URL(calls.fetchAndRender[0].url, 'http://localhost');
  assert.equal(requestUrl.searchParams.get('q'), 'ДДТ');
  assert.equal(requestUrl.searchParams.has('artist'), false);
  assert.equal(calls.fetchAndRender[0].runtimeOptions.preserveScroll, true);
});

test('exact artist search immediately renders a unique offscreen virtualized sidebar artist', () => {
  const unresolvedRequest = new Promise(() => {});
  const sidebarArtists = Array.from({ length: 250 }, (_, index) => ({
    artist: index === 220 ? 'Ария' : `Artist ${String(index).padStart(3, '0')}`,
    count: 1,
  }));
  const { context, calls } = createContext({
    searchInputValue: 'ария',
    fetchAndRenderResult: unresolvedRequest,
  });
  const selection = createImmediateSidebarArtistEvent(sidebarArtists, 'Ария');
  const getElementById = context.document.getElementById.bind(context.document);
  context.state.gallery.sidebarArtistsOverride = sidebarArtists;
  context.document.getElementById = (id) => (
    id === 'sidebar-list' ? selection.sidebarList : getElementById(id)
  );
  context.document.querySelectorAll = () => [];

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(context.state.ui.pendingSidebarSelectedArtist, 'Ария');
  assert.equal(context.state.ui.pendingSidebarAllArtistsActive, false);
  assert.equal(context.state.ui.pendingSidebarRevealArtist, 'Ария');
  assert.equal(calls.renderSidebar, 1);
  assert.equal(calls.buildApiUrl[0].query, 'ария');
  assert.equal(calls.fetchAndRender.length, 1);
});

test('search submit abandons Scan Page before dispatching an unfiltered query request', () => {
  const unresolvedRequest = new Promise(() => {});
  const { context, calls } = createContext({
    searchInputValue: 'Broadcast',
    fetchAndRenderResult: unresolvedRequest,
  });
  context.state.view = {
    ...context.state.view,
    query: '',
    selected_artist: 'Neal Morse',
    all_artists_active: true,
    related_filter_artists: ['The Neal Morse Band'],
    primary_filter_active: true,
    related_artists: ['The Neal Morse Band'],
    primary_artist_groups: [{ artist: 'Neal Morse' }],
    family_artist_groups: [{ artist: 'The Neal Morse Band' }],
  };
  context.state.ui.scanPageReturnContext = {
    view: JSON.parse(JSON.stringify(context.state.view)),
    searchDraftQuery: '',
    url: 'http://localhost/?surface=albums&artist=Neal+Morse',
  };
  context.state.ui.forceScanPageVisible = true;

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(context.state.view.selected_artist, '');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.related_artists)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.primary_artist_groups)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.family_artist_groups)), []);

  assert.deepEqual(JSON.parse(JSON.stringify(calls.abandonScanPageForNavigation)), [{
    clearSelection: true,
  }]);
  assert.deepEqual(calls.sequence, [
    'abandonScanPageForNavigation',
    'fetchAndRender',
  ]);
  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].query, 'Broadcast');
  assert.equal(calls.buildApiUrl[0].selected_artist, '');
  assert.equal(calls.buildApiUrl[0].all_artists_active, false);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.buildApiUrl[0].related_filter_artists)), []);
  assert.equal(calls.buildApiUrl[0].primary_filter_active, false);
  assert.deepEqual(calls.buildApiUrlOptions, [{}]);
  assert.equal(calls.fetchAndRender.length, 1);
});

test('committed search suspends gallery cover downloads until its view request settles', async () => {
  let resolveRequest;
  const request = new Promise((resolve) => {
    resolveRequest = resolve;
  });
  const { context, calls } = createContext({
    searchInputValue: 'Joseph',
    fetchAndRenderResult: request,
  });

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);
  assert.deepEqual(
    calls.committedSearchOperationOrder.slice(-2),
    ['suspendCoverLoads'],
    'cover requests must be suspended before the optimistic search render can enqueue new images',
  );
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, []);

  resolveRequest(true);
  await request;
  await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
});

test('different committed search retains the mounted artist family until full results settle', () => {
  const unresolvedRequest = new Promise(() => {});
  const { context, calls } = createContext({ searchInputValue: 'The Flower Kings', fetchAndRenderResult: unresolvedRequest });
  context.state.view.artist_groups = [{ artist: 'Neal Morse', albums: [{ key: 'joseph' }] }];
  const mounted = JSON.parse(JSON.stringify(context.state.view.artist_groups));
  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  assert.ok(calls.fetchAndRender.length >= 1);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.artist_groups)), mounted);
});

test('startup search retains the applied root query until complete results arrive', () => {
  const { context, calls } = createContext({
    searchInputValue: 'neal morse',
    fetchAndRenderResult: new Promise(() => {}),
    useProductionBuildApiUrl: true,
  });
  context.state.view.payload_tier = 'sidebar';
  context.state.view.initial_view_partial = true;
  context.state.view.artist_groups = [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }];
  const appliedView = context.state.view;
  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  assert.equal(context.state.view, appliedView, 'startup resize must see the unchanged applied model');
  assert.equal(context.state.view.query, '');
  assert.equal(new URL(calls.fetchAndRender[0].url, 'http://localhost').searchParams.get('q'), 'neal morse');
});

test('same-query commit cancels cached selected-artist reconcile before its stale callback can issue a duplicate q-plus-artist fetch', () => {
  const unresolvedRequest = new Promise(() => {});
  const { context, calls } = createContext({
    searchInputValue: 'Neal Morse',
    fetchAndRenderResult: unresolvedRequest,
  });
  const selectedArtist = 'The Neal Morse Band';
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: selectedArtist,
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      committed_query: 'Neal Morse',
      selected_artist: selectedArtist,
      selected_artist_source: 'requested_artist',
    },
    primary_artist_groups: [{
      artist: selectedArtist,
      albums: [{ key: 'innocence-and-danger' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: selectedArtist,
      albums: [{ key: 'innocence-and-danger' }],
    }],
  };
  const reconcileView = {
    ...context.state.view,
    selected_artist: selectedArtist,
  };
  context.scheduleCachedSelectedArtistReconcile(reconcileView);
  const staleReconcile = calls.scheduledSearchCommits.at(-1);
  assert.equal(staleReconcile.delay, 1200);
  assert.equal(context.state.ui.pendingSelectedArtistReconcileTimer, staleReconcile.id);

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.buildApiUrl[0].query, 'Neal Morse');
  assert.equal(calls.buildApiUrl[0].selected_artist, '');
  assert.equal(staleReconcile.cleared, true);
  assert.equal(context.state.ui.pendingSelectedArtistReconcileTimer, 0);

  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: selectedArtist,
  };
  if (!staleReconcile.cleared) staleReconcile.callback();
  assert.equal(
    calls.fetchAndRender.length,
    1,
    'The canceled reconcile must not add a serial q-plus-artist request after q-only selection settles.',
  );
});

test('edited search draft invalidates cached selected-artist reconcile before explicit submission', () => {
  const { context, calls } = createContext();
  const selectedArtist = 'Neal Morse';
  context.state.view = {
    ...context.state.view,
    query: 'The Neal Morse Band',
    selected_artist: selectedArtist,
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.searchDraftQuery = 'The Neal Morse Band';
  context.scheduleCachedSelectedArtistReconcile({
    ...context.state.view,
  });
  const staleReconcile = calls.scheduledSearchCommits.at(-1);
  assert.equal(staleReconcile.delay, 1200);

  context.handleGalleryBootstrapSearchInput('');
  if (!staleReconcile.cleared) staleReconcile.callback();

  assert.equal(staleReconcile.cleared, true);
  assert.equal(context.state.ui.pendingSelectedArtistReconcileTimer, 0);
  assert.equal(calls.fetchAndRender.length, 0);
});

test('search focus cancels cached selected-artist reconcile before browser input dispatch can race it', () => {
  const { context, calls } = createContext();
  context.state.view = {
    ...context.state.view,
    query: 'The Neal Morse Band',
    selected_artist: 'Neal Morse',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.searchDraftQuery = 'The Neal Morse Band';
  context.scheduleCachedSelectedArtistReconcile({
    ...context.state.view,
  });
  const staleReconcile = calls.scheduledSearchCommits.at(-1);
  assert.equal(staleReconcile.delay, 1200);

  context.handleGalleryBootstrapSearchFocus();
  if (!staleReconcile.cleared) staleReconcile.callback();

  assert.equal(staleReconcile.cleared, true);
  assert.equal(context.state.ui.pendingSelectedArtistReconcileTimer, 0);
  assert.equal(calls.fetchAndRender.length, 0);
});

test('new committed search that abandons Scan Page invalidates cached selected-artist reconcile', () => {
  const unresolvedRequest = new Promise(() => {});
  const { context, calls } = createContext({
    searchInputValue: 'Broadcast',
    fetchAndRenderResult: unresolvedRequest,
  });
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'sola-scriptura' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'sola-scriptura' }],
    }],
  };
  context.scheduleCachedSelectedArtistReconcile({
    ...context.state.view,
    selected_artist: 'Neal Morse',
  });
  const staleReconcile = calls.scheduledSearchCommits.at(-1);
  assert.equal(staleReconcile.delay, 1200);
  context.state.ui.scanPageReturnContext = {
    view: JSON.parse(JSON.stringify(context.state.view)),
    searchDraftQuery: '',
    url: 'http://localhost/?surface=albums&q=Neal+Morse&artist=Neal+Morse',
  };
  context.state.ui.forceScanPageVisible = true;

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.deepEqual(JSON.parse(JSON.stringify(calls.abandonScanPageForNavigation)), [{
    clearSelection: true,
  }]);
  assert.equal(staleReconcile.cleared, true);
  assert.equal(context.state.ui.pendingSelectedArtistReconcileTimer, 0);
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.buildApiUrl.at(-1).query, 'Broadcast');
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, '');
});

test('same committed query abandons Scan Page and renders the current gallery once without fetching', () => {
  const { context, calls } = createContext({ searchInputValue: 'Broadcast' });
  context.state.view = {
    ...context.state.view,
    query: 'Broadcast',
    selected_artist: 'Broadcast',
    all_artists_active: true,
    related_filter_artists: ['The Neal Morse Band'],
    primary_filter_active: true,
  };
  context.state.ui.scanPageReturnContext = {
    view: JSON.parse(JSON.stringify(context.state.view)),
    searchDraftQuery: 'Broadcast',
    url: 'http://localhost/?surface=albums&q=Broadcast&artist=Neal+Morse',
  };
  context.state.ui.forceScanPageVisible = true;

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.deepEqual(JSON.parse(JSON.stringify(calls.abandonScanPageForNavigation)), [{}]);
  assert.equal(context.state.view.selected_artist, 'Broadcast');
  assert.deepEqual(calls.renderView, [undefined]);
  assert.deepEqual(calls.buildApiUrl, []);
  assert.deepEqual(calls.fetchAndRender, []);
});

test('same committed query after manual tree selection requests a query-only best match again', () => {
  const unresolvedRequest = new Promise(() => {});
  const { context, calls } = createContext({
    searchInputValue: 'Neal Morse',
    fetchAndRenderResult: unresolvedRequest,
  });
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'The Neal Morse Band',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      committed_query: 'Neal Morse',
      selected_artist: 'The Neal Morse Band',
      selected_artist_source: 'requested_artist',
    },
    primary_artist_groups: [{
      artist: 'The Neal Morse Band',
      albums: [{ key: 'innocence-and-danger' }],
    }],
    family_artist_groups: [],
  };

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.buildApiUrl.at(-1).query, 'Neal Morse');
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, '');
  assert.equal(calls.buildApiUrl.at(-1).all_artists_active, false);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.buildApiUrl.at(-1).related_filter_artists)), []);
  assert.equal(calls.buildApiUrl.at(-1).primary_filter_active, false);
});

test('filtered artist-tree selection abandons Scan Page before optimistic selection and fetch', () => {
  const { context, calls } = createContext();
  context.state.view = {
    ...context.state.view,
    query: 'progressive',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    related_filter_artists: ['The Neal Morse Band'],
    primary_filter_active: true,
    related_artists: ['The Neal Morse Band'],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-one' }],
    }],
    family_artist_groups: [{
      artist: 'The Neal Morse Band',
      albums: [{ key: 'nmb-one' }],
    }],
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast-one' }],
    }],
  };
  context.state.ui.scanPageReturnContext = {
    view: JSON.parse(JSON.stringify(context.state.view)),
    searchDraftQuery: 'progressive',
    url: 'http://localhost/?surface=albums&q=progressive&artist=Neal+Morse',
  };
  context.state.ui.forceScanPageVisible = true;
  const applyViewPayload = context.applyViewPayload;
  context.applyViewPayload = (...args) => {
    calls.sequence.push('applyViewPayload');
    return applyViewPayload(...args);
  };
  const renderView = context.renderView;
  context.renderView = (...args) => {
    calls.sequence.push('renderView');
    return renderView(...args);
  };

  context.handleSidebarArtistSelectionClick(createSidebarArtistEvent('Broadcast').event);

  assert.deepEqual(JSON.parse(JSON.stringify(calls.abandonScanPageForNavigation)), [{}]);
  assert.deepEqual(calls.sequence, [
    'abandonScanPageForNavigation',
    'applyViewPayload',
    'renderView',
    'fetchAndRender',
    'renderSidebar',
  ]);
  assert.equal(context.state.view.selected_artist, 'Broadcast');
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, 'Broadcast');
});

test('handleGalleryBootstrapSearchSubmit does not infer a selection from a sole primary group when clearing a search', () => {
  const { context, calls } = createContext({ searchInputValue: '' });
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Neal Morse',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{ artist: 'Neal Morse', artist_display: 'Neal Morse' }],
  };
  context.state.ui.pendingSidebarSelectedArtist = '';
  context.state.ui.pendingSidebarAllArtistsActive = false;
  const event = createSubmitEvent();

  context.handleGalleryBootstrapSearchSubmit(event);

  assert.equal(event.wasPrevented(), true);
  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].surface.active, 'albums');
  assert.equal(calls.buildApiUrl[0].surface_request, 'albums');
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, '');
  assert.equal(calls.buildApiUrl[0].gallery_scope, '');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.buildApiUrl[0].visible_library_categories)), []);
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.fetchAndRender[0].runtimeOptions)),
    { completePageEntryBrowseContext: true },
  );
  assert.equal(context.state.ui.searchDraftQuery, '');
});

test('clearing an interactive canonical-root search reloads the full auto-selected artist gallery', () => {
  const queryFilteredPrimaryGroup = {
    artist: 'The Neal Morse Band',
    artist_display: 'The Neal Morse Band',
    albums: [{ key: 'the-neal-morse-band-joseph' }],
  };
  const { context, calls } = createContext({
    cachedRootView: {
      query: '',
      selected_artist: '',
      all_artists_active: true,
      gallery_scope: 'all',
      visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
      artists_sidebar: [
        { artist: 'Earlier Artist', count: 2 },
        { artist: 'The Neal Morse Band', count: 10 },
      ],
      artist_count: 2,
      show_all_artists_sidebar_link: true,
    },
    searchInputValue: '',
    useProductionBuildApiUrl: true,
  });
  context.state.view = {
    surface: { active: 'albums' },
    query: 'The Neal Morse Band',
    selected_artist: 'The Neal Morse Band',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'The Neal Morse Band',
      selected_artist_source: 'auto_top_match',
    },
    primary_artist_groups: [queryFilteredPrimaryGroup],
    family_artist_groups: [],
    artist_groups: [queryFilteredPrimaryGroup],
    artists_sidebar: [{ artist: 'The Neal Morse Band', count: 1 }],
    album_count: 1,
  };
  context.state.ui.preSearchView = {
    selected_artist: 'Previously Selected Artist',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';
  const event = createSubmitEvent();

  context.handleGalleryBootstrapSearchSubmit(event);

  assert.equal(event.wasPrevented(), true);
  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].surface.active, 'albums');
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, 'The Neal Morse Band');
  assert.deepEqual(calls.buildApiUrlOptions[0], {});
  assert.equal(calls.fetchAndRender.length, 1);
  const requestUrl = new URL(calls.fetchAndRender[0].url, 'http://localhost');
  assert.equal(requestUrl.searchParams.get('artist'), 'The Neal Morse Band');
  assert.equal(requestUrl.searchParams.get('payload_tier'), 'gallery_summary');
  assert.equal(calls.fetchAndRender[0].runtimeOptions, undefined);
});

// Owner 2026-11-21: after opening an artist outside the best match's family, the cleared search read "All artists 1":
// the restored tree took the artist page's own count.
test('clearing a search onto an artist page restores the saved tree with its own artist count', () => {
  const selectedGroup = { artist: 'Roine Stolt', artist_display: 'Roine Stolt', albums: [{ key: 'roine-stolt-signal' }] };
  const { context, calls } = createContext({ searchInputValue: '', useProductionBuildApiUrl: true });
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Signal',
    selected_artist: 'Roine Stolt',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [selectedGroup],
    family_artist_groups: [],
    artist_groups: [selectedGroup],
    artists_sidebar: [{ artist: 'Signal Family Lead', count: 1 }, { artist: 'Roine Stolt', count: 1 }],
    artist_count: 1,
    album_count: 1,
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
    artists_sidebar: [
      { artist: 'Agents Of Mercy', count: 1 },
      { artist: 'Roine Stolt', count: 10 },
      { artist: 'Signal Family Lead', count: 1 },
    ],
    artist_count: 39,
    show_all_artists_sidebar_link: true,
  };
  context.state.ui.preSearchViewOrigin = 'interactive';

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(context.state.view.artist_count, 39);
  assert.deepEqual(context.state.view.artists_sidebar.map(({ artist }) => artist),
    ['Agents Of Mercy', 'Roine Stolt', 'Signal Family Lead']);
  assert.equal(calls.fetchAndRender.length, 1);
  const requestUrl = new URL(calls.fetchAndRender[0].url, 'http://localhost');
  assert.equal(requestUrl.searchParams.get('artist'), 'Roine Stolt');
  assert.equal(requestUrl.searchParams.get('q'), null);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender[0].runtimeOptions)), { preserveSidebarState: true });
});

test('interactive-origin no-match clear restores Home with a bounded albums request without restoring a pre-search artist', () => {
  const { context, calls } = createContext({
    searchInputValue: '',
    useProductionBuildApiUrl: true,
  });
  context.state.view = {
    surface: { active: 'albums' },
    surface_request: 'albums',
    query: 'Album Haven deterministic no-match 7f4c29',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    artists_sidebar: [],
  };
  context.state.ui.preSearchView = {
    selected_artist: 'Previously Selected Artist',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'interactive';

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].surface.active, 'albums');
  assert.equal(calls.buildApiUrl[0].surface_request, 'albums');
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, '');
  assert.equal(calls.buildApiUrl[0].gallery_scope, '');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.buildApiUrl[0].visible_library_categories)), []);
  assert.equal(calls.fetchAndRender[0].url, '/view-data?surface=albums&gallery_page_size=50');
  assert.equal(context.state.view.surface.active, 'home');
  assert.equal(context.state.view.surface_request, 'home');
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.fetchAndRender[0].runtimeOptions)),
    { completePageEntryBrowseContext: true },
  );
});

function noMatchSearchContext(rootRevision, statusRevision) {
  const cachedRootView = {
    surface: { active: 'albums' },
    query: '',
    selected_artist: '',
    all_artists_active: true,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'broadcast-tender' }] }],
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    inventory_mutation_revision: rootRevision,
  };
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView,
    status: { inventory_mutation_revision: statusRevision },
  });
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Album Haven deterministic no-match 7f4c29',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    artists_sidebar: [],
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';
  return { context, calls, cachedRootView };
}

test('clearing back to the full gallery shows the remembered gallery with no request when the library is unchanged', () => {
  const { context, calls, cachedRootView } = noMatchSearchContext(7, 7);

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.deepEqual(calls.fetchAndRender, []);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.applyViewPayload)), [{
    payload: cachedRootView,
    runtimeOptions: { trackSidebarReveal: false },
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.renderArtistGroups)), [{ preserveScroll: true }]);
});

test('clearing while a search is still loading refreshes, so the refresh supersedes that search', () => {
  const { context, calls } = noMatchSearchContext(7, 7);
  context.state.ui.activeViewRequestController = { abort() {} };

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.fetchAndRender.length, 1);
});

test('clearing back to the full gallery still refreshes when the library changed since it was remembered', () => {
  const { calls, context } = noMatchSearchContext(7, 8);

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.fetchAndRender.length, 1);
});

test('Home shows a current remembered gallery with no request', () => {
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: [{ artist: 'Broadcast' }],
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    inventory_mutation_revision: 3,
  };
  const { context, calls } = createContext({ cachedRootView, status: { inventory_mutation_revision: 3 } });

  context.handleGalleryBootstrapClick(createAllArtistsEvent().event);

  assert.equal(calls.applyViewPayload.length, 1);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.equal(calls.resumeSelectedArtistCoverLoadsAfterUserAction.length, 1);
});

test('Home refreshes while a gallery page is loading, so the refresh supersedes the page it cancels', () => {
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: [{ artist: 'Broadcast' }],
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    inventory_mutation_revision: 3,
  };
  const { context, calls } = createContext({ cachedRootView, status: { inventory_mutation_revision: 3 } });
  // Showing a gallery cancels the loading page request, as the real applyViewPayload does.
  let pageRequestLoading = true;
  context.isRootGalleryPageRequestLoading = () => pageRequestLoading;
  const applyViewPayload = context.applyViewPayload;
  context.applyViewPayload = (...args) => {
    pageRequestLoading = false;
    return applyViewPayload(...args);
  };

  context.handleGalleryBootstrapClick(createAllArtistsEvent().event);

  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(calls.fetchAndRender.length, 1);
});

test('canonical no-match clear requests a full albums projection for the Home completion', () => {
  const { context, calls } = createContext({ searchInputValue: '' });
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Album Haven deterministic no-match 7f4c29',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    artists_sidebar: [],
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].surface.active, 'albums');
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, '');
  assert.equal(calls.buildApiUrl[0].gallery_scope, '');
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.fetchAndRender[0].runtimeOptions)),
    { completePageEntryBrowseContext: true },
  );
});

test('cold direct-loaded Signal 1/1 clear requests only the root sidebar while retaining the complete mounted gallery', () => {
  const { context, calls } = createContext({ searchInputValue: '' });
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Signal',
    selected_artist: 'Signal',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{
      artist: 'Signal',
      artist_display: 'Signal',
      albums: [{ key: 'signal-signal' }],
    }],
    listen_through_scope_candidates: {
      artist: {
        artist_ref: 'Signal',
        local_completion_denominator: {
          album_count: 1,
        },
      },
    },
    artists_sidebar: [{ artist: 'Signal', count: 1 }],
    search_context: {
      selected_artist: 'Signal',
      selected_artist_source: 'auto_match',
    },
  };
  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.getReusableRootBrowseView.length, 1);
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, '');
  assert.deepEqual(calls.buildApiUrlOptions.at(-1), { payloadTier: 'sidebar' });
  assert.equal(calls.fetchAndRender.length, 1);
  const runtimeOptions = JSON.parse(
    JSON.stringify(calls.fetchAndRender[0].runtimeOptions || {}),
  );
  const retainedSelectedViewState = runtimeOptions.retainMountedSelectedViewState;
  delete runtimeOptions.retainMountedSelectedViewState;
  assert.equal(retainedSelectedViewState.query, '');
  assert.equal(retainedSelectedViewState.selected_artist, 'Signal');
  assert.equal(retainedSelectedViewState.search_context, null);
  assert.deepEqual(
    runtimeOptions,
    {
      preserveScroll: true,
      retainMountedGalleryIfEquivalent: true,
      skipPendingViewTransition: true,
    },
  );
});

test('explicit sidebar selection replaces auto-match provenance before an immediate search clear', () => {
  const autoSelectedView = {
    query: 'Joseph',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'auto_top_match',
    },
    artists_sidebar: [{ artist: 'Neal Morse', count: 1 }],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-joseph' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-joseph' }],
    }],
  };
  const { context, calls } = createContext({
    cachedSelectedArtistView: autoSelectedView,
    searchInputValue: '',
  });
  context.state.view = JSON.parse(JSON.stringify(autoSelectedView));
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'interactive';

  context.handleSidebarArtistSelectionClick(createSidebarArtistEvent('Neal Morse').event);
  context.state.ui.pendingSidebarSelectedArtist = '';
  context.state.ui.pendingSidebarAllArtistsActive = false;
  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(context.state.view.search_context.selected_artist_source, 'requested_artist');
  assert.equal(calls.buildApiUrl.at(-1).query, '');
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, 'Neal Morse');
  assert.deepEqual(calls.buildApiUrlOptions.at(-1), {});
  assert.equal(calls.fetchAndRender.at(-1).runtimeOptions, undefined);
});

test('selecting a different tree artist preserves search and resets filters while retaining Gallery display mode', () => {
  const { context, calls } = createContext({ searchInputValue: 'neal morse' });
  context.state.view = {
    ...context.state.view,
    query: 'neal morse',
    selected_artist: 'Neal Morse',
    visible_library_categories: ['hoard'],
    related_filter_artists: ['Cosmic Cathedral'],
    primary_filter_active: true,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'requested_artist',
    },
  };
  context.state.gallery.mainState = context.createGalleryMainState({
    sources: { main_library: false, new_arrivals: false, hoard: true },
    hiddenAlbumTypes: ['compilation'],
    view: 'covers',
    familyArtists: ['Cosmic Cathedral'],
    familySelectionExplicit: true,
  });
  context.state.ui.preSearchView = { selected_artist: 'Neal Morse' };
  context.state.ui.preSearchViewOrigin = 'interactive';
  context.state.ui.pendingSearchCommitTimer = 17;
  context.state.ui.pendingSearchClearOnBlur = true;

  context.handleSidebarArtistSelectionClick(createSidebarArtistEvent('Devin Townsend').event);

  const requestedView = calls.buildApiUrl.at(-1);
  assert.equal(requestedView.selected_artist, 'Devin Townsend');
  assert.equal(requestedView.query, 'neal morse');
  assert.deepEqual(requestedView.search_context, { selected_artist: 'Devin Townsend', selected_artist_source: 'requested_artist' });
  assert.deepEqual(Array.from(requestedView.visible_library_categories), ['main_library', 'new_arrivals', 'hoard']);
  assert.deepEqual(Array.from(requestedView.related_filter_artists), []);
  assert.equal(requestedView.primary_filter_active, false);
  assert.equal(context.document.getElementById('search-input').value, 'neal morse');
  assert.equal(context.state.ui.searchDraftQuery, 'neal morse');
  assert.equal(context.state.ui.preSearchView.selected_artist, 'Neal Morse');
  assert.equal(context.state.ui.preSearchViewOrigin, 'interactive');
  assert.equal(context.state.ui.pendingSearchCommitTimer, 0);
  assert.equal(context.state.ui.pendingSearchClearOnBlur, false);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.gallery.mainState)), {
    sources: { main_library: true, new_arrivals: true, hoard: true },
    hiddenAlbumTypes: [],
    view: 'covers',
    familyArtists: [],
    showFeaturedOn: true,
    splitAlbums: 'show',
  });
});

test('pending uncached sidebar selection survives an immediate search clear without optimistic groups', () => {
  const { context, calls } = createContext({ searchInputValue: '' });
  context.state.view = {
    query: 'Joseph',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'auto_top_match',
    },
    artists_sidebar: [{ artist: 'Uncached Artist', count: 1 }],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-joseph' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse-joseph' }],
    }],
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'interactive';

  context.handleSidebarArtistSelectionClick(createSidebarArtistEvent('Uncached Artist').event);
  assert.deepEqual(calls.applyViewPayload, []);
  assert.equal(context.state.ui.pendingSidebarSelectedArtist, 'Uncached Artist');

  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.buildApiUrl.at(-1).query, '');
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, 'Uncached Artist');
  assert.deepEqual(calls.buildApiUrlOptions.at(-1), {});
  assert.equal(calls.fetchAndRender.at(-1).runtimeOptions, undefined);
});

test('explicit All artists selection clears captured family filters before an immediate search clear', () => {
  const { context, calls } = createContext({ searchInputValue: '' });
  context.state.view = {
    query: 'Joseph',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: ['Cosmic Cathedral'],
    primary_filter_active: true,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'requested_artist',
    },
  };
  context.state.ui.preSearchView = {
    selected_artist: 'Neal Morse',
    related_filter_artists: ['Cosmic Cathedral'],
    primary_filter_active: true,
  };
  context.state.ui.preSearchViewOrigin = 'interactive';

  context.handleGalleryBootstrapClick(createAllArtistsEvent().event);
  submitSearch(context, '');

  const clearedView = calls.buildApiUrl.at(-1);
  assert.equal(clearedView.query, '');
  assert.equal(clearedView.selected_artist, '');
  assert.deepEqual(JSON.parse(JSON.stringify(clearedView.related_filter_artists)), []);
  assert.equal(clearedView.primary_filter_active, false);
});

test('handleGalleryBootstrapSearchSubmit retains a requested artist selected during an interactive search begun from root', () => {
  const { context, calls } = createContext({
    searchInputValue: '',
    useProductionBuildApiUrl: true,
  });
  context.state.view = {
    query: 'Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'requested_artist',
    },
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'interactive';
  const event = createSubmitEvent();

  context.handleGalleryBootstrapSearchSubmit(event);

  assert.equal(event.wasPrevented(), true);
  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, 'Neal Morse');
  assert.deepEqual(calls.buildApiUrlOptions[0], {});
  assert.equal(calls.fetchAndRender.length, 1);
  const requestUrl = new URL(calls.fetchAndRender[0].url, 'http://localhost');
  assert.equal(requestUrl.pathname, '/view-data');
  assert.equal(requestUrl.searchParams.get('surface'), 'albums');
  assert.equal(requestUrl.searchParams.get('artist'), 'Neal Morse');
  assert.equal(requestUrl.searchParams.get('gallery_scope'), 'all');
  assert.deepEqual(requestUrl.searchParams.getAll('category'), [
    'main_library',
    'hoard',
    'new_arrivals',
  ]);
  assert.equal(requestUrl.searchParams.has('q'), false);
  assert.equal(requestUrl.searchParams.get('payload_tier'), 'gallery_summary');
  assert.equal(calls.fetchAndRender[0].push, true);
  assert.equal(calls.fetchAndRender[0].runtimeOptions, undefined);
});

test('clearing an interactive search retains its current explicitly requested artist instead of the captured artist', () => {
  const { context, calls } = createContext({ searchInputValue: '' });
  context.state.view = {
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'requested_artist',
    },
  };
  context.state.ui.preSearchView = {
    selected_artist: '3',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'interactive';

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.buildApiUrl.at(-1).query, '');
  assert.equal(calls.buildApiUrl.at(-1).selected_artist, 'Neal Morse');
  assert.deepEqual(calls.buildApiUrlOptions.at(-1), {});
  assert.equal(calls.fetchAndRender.at(-1).runtimeOptions, undefined);
});

test('direct artist category search captures its origin but an unselected result clears to canonical Home', () => {
  const { context, calls } = createContext();
  context.state.view = {
    surface: { active: 'albums' },
    query: '',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_filters: {
      genre: [],
      mood: [],
      style: [],
      duration: { min_seconds: null, max_seconds: null },
    },
  };
  context.state.ui.pageEntryBrowseContextPending = true;

  context.handleGalleryBootstrapSearchInput('Joseph');
  submitSearch(context, 'Joseph');

  assert.equal(context.state.ui.preSearchViewOrigin, 'interactive');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.ui.preSearchView)), {
    selected_artist: 'Neal Morse',
    related_filter_artists: [],
    primary_filter_active: false,
  });

  context.state.view = {
    ...context.state.view,
    query: 'Joseph',
    selected_artist: '',
    all_artists_active: false,
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'joseph-part-one' }],
    }],
  };
  context.handleGalleryBootstrapSearchInput('');
  submitSearch(context, '');

  assert.equal(calls.buildApiUrl.length, 2);
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.buildApiUrl[0].visible_library_categories)),
    ['main_library'],
  );
  assert.deepEqual(calls.buildApiUrlOptions[0], {});
  assert.equal(calls.buildApiUrl[1].surface.active, 'albums');
  assert.equal(calls.buildApiUrl[1].surface_request, 'albums');
  assert.equal(calls.buildApiUrl[1].query, '');
  assert.equal(calls.buildApiUrl[1].selected_artist, '');
  assert.equal(calls.buildApiUrl[1].gallery_scope, '');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.buildApiUrl[1].visible_library_categories)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender.at(-1))), {
    url: '/view-data?artist=&gallery_scope=all&omit_sidebar=1',
    push: true,
    runtimeOptions: {
      completePageEntryBrowseContext: true,
    },
  });
});

test('search input stages a draft and explicit submission commits it', () => {
  const { context, calls } = createContext({ searchInputValue: 'Neal Morse' });

  context.handleGalleryBootstrapSearchInput('Neal Morse');

  assert.equal(calls.cancelTrackModalAlbumDetailsPrewarms, 1);
  assert.equal(context.state.ui.albumDetailPrewarmSearchSuspended, true);
  assert.equal(context.state.ui.searchDraftQuery, 'Neal Morse');
  assert.deepEqual(calls.fetchAndRender, []);
  assert.equal(calls.scheduledSearchCommits.length, 0);
  assert.deepEqual(calls.setSessionStorageItem, []);

  submitSearch(context, 'Neal Morse');

  const expectedSearchView = {
    query: 'Neal Morse',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
  };
  assert.deepEqual(calls.buildApiUrl, [expectedSearchView]);
  assert.deepEqual(calls.buildApiUrlOptions, [{}]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender)), [{
    url: '/view-data?artist=&gallery_scope=all&omit_sidebar=1',
    push: true,
    runtimeOptions: {
      preserveScroll: false,
      skipPendingViewTransition: true,
      showSearchProgress: true,
      restartIfSameUrl: true,
    },
  }]);
  assert.deepEqual(JSON.parse(calls.setSessionStorageItem[0].value), ['Neal Morse']);
});

test('submitted search loads complete family results under one atomic request owner', async () => {
  const { context, calls } = createContext({
    searchInputValue: 'Neal Morse',
    useProductionBuildApiUrl: true,
    fetchAndRenderResult: true,
  });

  context.handleGalleryBootstrapSearchInput('Neal Morse');
  submitSearch(context, 'Neal Morse');
  await Promise.resolve();
  await Promise.resolve();

  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.fetchAndRender[0].runtimeOptions.shouldApplyResponse(), true);
  const hydrationRequest = new URL(calls.fetchAndRender[0].url, 'http://localhost');
  assert.equal(hydrationRequest.searchParams.get('q'), 'Neal Morse');
  assert.equal(hydrationRequest.searchParams.has('payload_tier'), false);
  assert.equal(hydrationRequest.searchParams.has('omit_sidebar'), false);
  assert.equal(calls.fetchAndRender[0].push, true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender[0].runtimeOptions)), {
    preserveScroll: false,
    skipPendingViewTransition: true,
    showSearchProgress: true,
    restartIfSameUrl: true,
  });
});

test('an obsolete search cannot apply over a newer search or clear', async () => {
  let resolveSearch;
  const pendingSearch = new Promise(resolve => { resolveSearch = resolve; });
  const { context, calls } = createContext({ fetchAndRenderResult: pendingSearch });
  context.commitGallerySearchQuery('Devin');
  context.commitGallerySearchQuery('Neal Morse');
  resolveSearch(false);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.fetchAndRender.length, 2, 'one owner per submitted query');
  assert.equal(context.state.view.query, '', 'the applied root model remains intact while searching');
  assert.equal(calls.fetchAndRender[0].runtimeOptions.shouldApplyResponse(), false);
  const hydration = calls.fetchAndRender[1].runtimeOptions;
  assert.equal(hydration.shouldApplyResponse(), true);
  context.commitGallerySearchQuery('');
  assert.equal(hydration.shouldApplyResponse(), false, 'clear invalidates pending search results');
});

for (const changedOwner of ['activeViewRequestId', 'viewStateRevision']) {
  test(`pending search cannot apply after navigation changes ${changedOwner}`, async () => {
    let resolveSearch;
    const pendingSearch = new Promise(resolve => { resolveSearch = resolve; });
    const { context, calls } = createContext({ fetchAndRenderResult: pendingSearch });
    context.commitGallerySearchQuery('Devin');
    context.state.ui[changedOwner] = Number(context.state.ui[changedOwner] || 0) + 1;
    resolveSearch(false);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(calls.fetchAndRender.length, 1);
  });
}

test('search input suspends cover loads immediately and reuses the token through submit', async () => {
  let resolveRequest;
  const request = new Promise((resolve) => {
    resolveRequest = resolve;
  });
  const { context, calls } = createContext({ fetchAndRenderResult: request });

  context.handleGalleryBootstrapSearchInput('Neal');

  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, []);

  context.handleGalleryBootstrapSearchInput('Neal Morse');
  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);

  submitSearch(context, 'Neal Morse');
  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, []);

  resolveRequest(true);
  await request;
  await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
});

test('search input releases its cover suspension when the preview is not applied', async () => {
  const { context, calls } = createContext({ fetchAndRenderResult: false });

  context.handleGalleryBootstrapSearchInput('Devin');
  submitSearch(context, 'Devin');
  await Promise.resolve();
  await Promise.resolve();

  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
  assert.deepEqual(calls.showToast, []);
});

test('canceling or clearing a pending search draft releases its cover suspension', () => {
  const { context, calls } = createContext();

  context.handleGalleryBootstrapSearchInput('Devin');
  context.handleGalleryBootstrapSearchInput('');

  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 1);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);

  context.state.view.query = 'Neal Morse';
  context.handleGalleryBootstrapSearchInput('Different');
  context.handleGalleryBootstrapSearchInput('Neal Morse');

  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 2);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9, 10]);
});

test('cleared search blur ends the search as Enter does and keeps the selected artist', () => {
  // Owner 2026-11-18: an emptied field ends the search when focus leaves it, as Enter does.
  const { context, calls } = createContext({ searchInputValue: '' });
  const groups = [{ artist: 'Neal Morse', albums: [{ key: 'one', name: 'One' }] }];
  context.state.view.query = 'Neal';
  context.state.view.selected_artist = 'Neal Morse';
  context.state.view.artist_groups = groups;
  context.resolveEffectiveSearchSelectedArtist = () => 'Neal Morse';
  context.isMountedSelectedGalleryComplete = () => false;
  context.readReusableRootBrowseViewForClearedSearch = () => null;
  context.syncSearchClear();
  context.handleGalleryBootstrapSearchBlur();
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, 'Neal Morse');
  context.handleGalleryBootstrapSearchBlur();
  assert.equal(calls.fetchAndRender.length, 1, 'Repeated blur must not submit twice');
});

for (const activation of ['pointer', 'keyboard']) {
  test(`cleared search ${activation} submission commits once across native blur ordering`, () => {
    const { context, calls } = createContext({ searchInputValue: '' });
    const input = context.document.getElementById('search-input');
    const submit = {};
    const form = { contains: target => target === input || target === submit };
    const lookup = context.document.getElementById;
    context.document.getElementById = id => id === 'search-form' ? form : lookup(id);
    context.state.view.query = 'Neal';
    context.state.view.selected_artist = 'Neal Morse';
    context.resolveEffectiveSearchSelectedArtist = () => 'Neal Morse';
    context.isMountedSelectedGalleryComplete = () => false;
    context.readReusableRootBrowseViewForClearedSearch = () => null;
    context.syncSearchClear();
    input.blur = () => context.handleGalleryBootstrapSearchBlur({ relatedTarget: null });
    if (activation === 'pointer') {
      context.handleGalleryBootstrapSearchBlur({ relatedTarget: submit });
      assert.equal(calls.fetchAndRender.length, 0, 'focusing Search must leave submission to the form');
    }
    submitSearch(context, '');
    assert.equal(calls.fetchAndRender.length, 1);
    assert.equal(calls.buildApiUrl[0].query, '');
    assert.equal(calls.buildApiUrl[0].selected_artist, 'Neal Morse');
  });
}

test('abandoning an unsubmitted search draft on blur releases every search suspension', async () => {
  const { context, calls } = createContext();

  context.handleGalleryBootstrapSearchInput('Devin');
  context.handleGalleryBootstrapSearchBlur();
  await Promise.resolve();

  assert.equal(context.state.ui.albumDetailPrewarmSearchSuspended, false);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
  assert.deepEqual(calls.waveformPeakLoadResumptions, [{ id: 1 }]);
});

test('sidebar navigation releases every suspension owned by an abandoned search draft', async () => {
  const { context, calls } = createContext({ searchInputValue: 'Devin' });
  const artists = [{ artist: 'A.C.T', count: 1 }, { artist: 'Broadcast', count: 1 }];
  context.state.view.artists_sidebar = artists;

  context.handleGalleryBootstrapSearchInput('Devin');
  context.handleSidebarArtistSelectionClick(createImmediateSidebarArtistEvent(artists, 'Broadcast').event);
  await Promise.resolve();

  assert.equal(context.state.ui.pendingSearchCommitTimer, 0);
  assert.equal(context.state.ui.albumDetailPrewarmSearchSuspended, false);
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.resumeSelectedArtistCoverLoadsAfterUserAction)),
    [9, 10],
  );
  assert.deepEqual(calls.waveformPeakLoadResumptions, [{ id: 1 }]);
});

test('canceled mobile Appearance leave releases search suspensions and confirmation reacquires them', async () => {
  const { context, calls } = createContext({ searchInputValue: 'Devin' });
  let confirmedSearch = null;
  context.prepareMobileGallerySearch = (onConfirmed, skipAppearanceGuard) => {
    if (!skipAppearanceGuard) {
      confirmedSearch = onConfirmed;
      return false;
    }
    return true;
  };

  context.handleGalleryBootstrapSearchInput('Devin');
  submitSearch(context, 'Devin');
  await Promise.resolve();

  assert.equal(typeof confirmedSearch, 'function');
  assert.equal(context.state.ui.albumDetailPrewarmSearchSuspended, false);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
  assert.deepEqual(calls.waveformPeakLoadResumptions, [{ id: 1 }]);

  confirmedSearch();

  assert.equal(context.state.ui.albumDetailPrewarmSearchSuspended, true);
  assert.equal(calls.suspendSelectedArtistCoverLoadsForUserAction, 2);
  assert.deepEqual(calls.waveformPeakLoadSuspensions, [{ id: 1 }, { id: 2 }]);
  assert.equal(calls.fetchAndRender.length, 1);
});

test('confirmed mobile blank-search exits release exactly one cover suspension token', () => {
  const scenarios = [
    {
      name: 'no-op',
      configure(context) {
        context.state.view.query = '';
        context.state.view.selected_artist = 'A.C.T';
      },
      expectedRequests: 0,
    },
    {
      name: 'cached restore',
      configure(context) {
        context.state.view.query = 'Devin';
        context.state.view.selected_artist = '';
        context.state.ui.preSearchView = {
          selected_artist: '',
          related_filter_artists: [],
          primary_filter_active: false,
        };
        context.tryRestoreClearedSearchView = () => true;
      },
      expectedRequests: 0,
    },
    {
      name: 'network clear',
      configure(context) {
        context.state.view.query = 'Devin';
        context.state.view.selected_artist = '';
        context.state.ui.preSearchView = {
          selected_artist: '',
          related_filter_artists: [],
          primary_filter_active: false,
        };
        context.tryRestoreClearedSearchView = () => false;
      },
      expectedRequests: 1,
    },
  ];

  for (const scenario of scenarios) {
    const { context, calls } = createContext();
    scenario.configure(context);

    context.commitGallerySearchQuery('', { mobileLeaveConfirmed: true });

    assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9], scenario.name);
    assert.equal(context.state.ui.pendingSearchCoverLoadSuspensionToken, null, scenario.name);
    assert.equal(calls.fetchAndRender.length, scenario.expectedRequests, scenario.name);
  }
});

for (const rejectedStage of ['hydration']) {
  test(`${rejectedStage} rejection reports the failed search stage and keeps the applied view`, async () => {
    const { context, calls } = createContext({
      searchInputValue: 'Devin',
      fetchAndRenderResult() {
        return Promise.reject(Object.assign(new Error(`${rejectedStage} failed`), {
          gallerySearchStage: rejectedStage,
        }));
      },
    });
    const appliedView = context.state.view;

    context.handleGalleryBootstrapSearchInput('Devin');
    submitSearch(context, 'Devin');
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(calls.fetchAndRender.length, 1);
    assert.equal(calls.showToast.length, 1);
    assert.equal(calls.showToast[0].level, 'error');
    assert.match(
      calls.showToast[0].message,
      /full search results failed/i,
    );
    assert.match(calls.showToast[0].message, /retry/i);
    assert.equal(context.state.view, appliedView);
  });
}

test('failed search restores the prior view and same-query submit retries full results', async () => {
  const previousGroups = [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }];
  const { context, calls } = createContext({
    searchInputValue: 'Devin',
    useProductionBuildApiUrl: true,
    fetchAndRenderResult(requestNumber) {
      if (requestNumber === 1) return Promise.reject(Object.assign(new Error('search failed'), {
        gallerySearchStage: 'hydration',
      }));
      return Promise.resolve(true);
    },
  });
  context.state.view.artist_groups = previousGroups;

  context.handleGalleryBootstrapSearchInput('Devin');
  submitSearch(context, 'Devin');
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(context.state.view.query, '');
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.artist_groups)),
    previousGroups,
  );

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(calls.fetchAndRender.length, 2);
  assert.equal(
    new URL(calls.fetchAndRender[1].url, 'http://localhost').searchParams.has('payload_tier'),
    false,
  );
});

test('failed search hydration same-query submit retries only full hydration', async () => {
  const { context, calls } = createContext({
    searchInputValue: 'Devin',
    useProductionBuildApiUrl: true,
    fetchAndRenderResult(requestNumber) {
      if (requestNumber === 1) return Promise.reject(Object.assign(new Error('hydration failed'), {
        gallerySearchStage: 'hydration',
      }));
      return Promise.resolve(true);
    },
  });

  context.handleGalleryBootstrapSearchInput('Devin');
  submitSearch(context, 'Devin');
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.fetchAndRender.length, 1);

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(calls.fetchAndRender.length, 2);
  const retryRequest = new URL(calls.fetchAndRender[1].url, 'http://localhost');
  assert.equal(retryRequest.searchParams.has('payload_tier'), false);
  assert.equal(retryRequest.searchParams.has('omit_sidebar'), false);
  assert.equal(calls.fetchAndRender[1].push, true);
  assert.equal(calls.fetchAndRender[1].runtimeOptions.searchPreviewUrl, undefined);
});

test('search input suspends optional waveform work through draft updates and reuses one token', () => {
  const { context, calls } = createContext();

  context.handleGalleryBootstrapSearchInput('Neal');
  context.handleGalleryBootstrapSearchInput('Neal Morse');

  assert.deepEqual(calls.waveformPeakLoadSuspensions, [{ id: 1 }]);
  assert.deepEqual(calls.waveformPeakLoadResumptions, []);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.ui.pendingSearchWaveformPeakLoadSuspension)),
    { id: 1 },
  );
});

test('same-query search input immediately releases its waveform intent suspension', async () => {
  const { context, calls } = createContext();
  context.state.view.query = 'Neal Morse';

  context.handleGalleryBootstrapSearchInput('Neal Morse');
  await Promise.resolve();

  assert.deepEqual(calls.waveformPeakLoadSuspensions, [{ id: 1 }]);
  assert.deepEqual(calls.waveformPeakLoadResumptions, [{ id: 1 }]);
  assert.equal(context.state.ui.pendingSearchWaveformPeakLoadSuspension, null);
});

test('same-query explicit submit releases every no-op search suspension', () => {
  const { context, calls } = createContext({ searchInputValue: 'Devin' });
  context.state.view.query = 'Devin';

  context.handleGalleryBootstrapSearchInput('Devin');
  submitSearch(context, 'Devin');

  assert.equal(context.state.ui.albumDetailPrewarmSearchSuspended, false);
  assert.equal(context.state.ui.pendingSearchCoverLoadSuspensionToken, null);
  assert.equal(context.state.ui.pendingSearchWaveformPeakLoadSuspension, null);
  assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
  assert.deepEqual(calls.waveformPeakLoadResumptions, [{ id: 1 }, { id: 2 }]);
  assert.deepEqual(calls.fetchAndRender, []);
});

test('handleGalleryBootstrapSearchSubmit persists an explicitly submitted query in recent history', () => {
  const { context, calls } = createContext({ searchInputValue: 'Neal Morse' });

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(calls.setSessionStorageItem.length, 1);
  assert.deepEqual(JSON.parse(calls.setSessionStorageItem[0].value), ['Neal Morse']);
});

test('draft search abandons Scan Page only when explicitly submitted', () => {
  const { context, calls } = createContext({ searchInputValue: 'Broadcast' });
  context.state.view = {
    ...context.state.view,
    query: '',
    selected_artist: 'Neal Morse',
    all_artists_active: true,
    related_filter_artists: ['The Neal Morse Band'],
    primary_filter_active: true,
    related_artists: ['The Neal Morse Band'],
    primary_artist_groups: [{ artist: 'Neal Morse' }],
    family_artist_groups: [{ artist: 'The Neal Morse Band' }],
  };
  context.state.ui.scanPageReturnContext = {
    view: JSON.parse(JSON.stringify(context.state.view)),
    searchDraftQuery: '',
    url: 'http://localhost/?surface=albums&artist=Neal+Morse',
  };
  context.state.ui.forceScanPageVisible = true;

  context.handleGalleryBootstrapSearchInput('Broadcast');

  assert.deepEqual(calls.abandonScanPageForNavigation, []);
  assert.equal(calls.scheduledSearchCommits.length, 0);
  assert.equal(context.state.ui.scanPageReturnContext !== null, true);

  submitSearch(context, 'Broadcast');

  assert.deepEqual(JSON.parse(JSON.stringify(calls.abandonScanPageForNavigation)), [{
    clearSelection: true,
  }]);
  assert.equal(context.state.ui.scanPageReturnContext, null);
  assert.equal(context.state.ui.forceScanPageVisible, false);
  assert.equal(context.state.view.selected_artist, '');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.related_artists)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.primary_artist_groups)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.family_artist_groups)), []);
  assert.deepEqual(calls.sequence.slice(-2), [
    'abandonScanPageForNavigation',
    'fetchAndRender',
  ]);
});
test('search begun at the canonical root records that origin for an exact-search clear', () => {
  const { context, calls } = createContext({ currentUrl: 'http://localhost/' });
  context.state.view = {
    surface: { active: 'albums' },
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
  };

  context.handleGalleryBootstrapSearchInput('The Neal Morse Band');
  submitSearch(context, 'The Neal Morse Band');

  assert.equal(context.state.ui.preSearchViewOrigin, 'canonical_root');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.ui.preSearchView)), {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  });
});

test('recordRecentSearchQuery keeps eight nonblank queries in newest-first order', () => {
  const { context, calls } = createContext();

  for (const query of [
    'First',
    'Second',
    'Third',
    'Fourth',
    'Fifth',
    'Sixth',
    'Seventh',
    'Eighth',
    'Ninth',
  ]) {
    context.recordRecentSearchQuery(query);
  }

  assert.deepEqual(JSON.parse(JSON.stringify(context.readRecentSearchQueries())), [
    'Ninth',
    'Eighth',
    'Seventh',
    'Sixth',
    'Fifth',
    'Fourth',
    'Third',
    'Second',
  ]);
  assert.equal(calls.setSessionStorageItem.length, 9);
});

test('readRecentSearchQueries rehydrates and normalizes a valid session storage value', () => {
  const { context, calls } = createContext();
  context.sessionStorageItems.set('albumhaven.recentSearches.v1', JSON.stringify([
    '  Joseph  ',
    'The Neal Morse Band',
    'joseph',
    '',
    'Third',
    'Fourth',
    'Fifth',
    'Sixth',
    'Seventh',
    'Eighth',
    'Ninth',
  ]));

  assert.deepEqual(JSON.parse(JSON.stringify(context.readRecentSearchQueries())), [
    'Joseph',
    'The Neal Morse Band',
    'Third',
    'Fourth',
    'Fifth',
    'Sixth',
    'Seventh',
    'Eighth',
  ]);
  assert.deepEqual(calls.getSessionStorageItem, [{
    key: 'albumhaven.recentSearches.v1',
    fallback: '',
  }]);
});

test('recordRecentSearchQuery rejects blanks and moves a case-insensitive match using its newest spelling', () => {
  const { context, calls } = createContext();

  context.recordRecentSearchQuery('The Neal Morse Band');
  context.recordRecentSearchQuery('Joseph');
  context.recordRecentSearchQuery('  THE NEAL MORSE BAND  ');
  context.recordRecentSearchQuery('   ');

  assert.deepEqual(JSON.parse(JSON.stringify(context.readRecentSearchQueries())), [
    'THE NEAL MORSE BAND',
    'Joseph',
  ]);
  assert.equal(calls.setSessionStorageItem.length, 3);
});

test('recordRecentSearchQuery keeps the new query in memory when session storage rejects the write', () => {
  const { context, calls } = createContext({ sessionStorageWriteSucceeds: false });

  context.recordRecentSearchQuery('Joseph');

  assert.equal(calls.setSessionStorageItem.length, 1);
  assert.equal(calls.setSessionStorageItem[0].result, false);
  assert.deepEqual(JSON.parse(JSON.stringify(context.readRecentSearchQueries())), ['Joseph']);
});

test('native clear changes only the input draft until focus leaves the emptied field', () => {
  const { context, calls } = createContext({ searchInputValue: '' });
  context.state.view.query = 'Neal Morse';

  context.syncSearchClear();
  assert.equal(context.state.ui.searchDraftQuery, '');
  assert.deepEqual(calls.buildApiUrl, [], 'clearing alone commits nothing');

  // Owner 2026-11-18: clearing the search and clicking outside restores the full tree.
  context.handleGalleryBootstrapSearchBlur();
  assert.equal(context.state.ui.pendingSearchClearOnBlur, false);
  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].query, '');
});

test('selecting a recent search immediately submits that query', () => {
  const { context, calls } = createContext();
  context.recordRecentSearchQuery('Devin Townsend');

  const selected = context.selectRecentSearchQuery('Devin Townsend');

  assert.equal(selected, true);
  assert.equal(context.state.ui.searchDraftQuery, 'Devin Townsend');
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.buildApiUrl[0].query, 'Devin Townsend');
  assert.deepEqual(calls.buildApiUrlOptions[0], {});
});

test('search Enter owns submission before gallery focus can activate an album card', () => {
  const { context } = createContext({ searchInputValue: 'Featured Signal Collection' });
  let prevented = 0;
  let stopped = 0;
  let submitted = 0;

  const handled = context.handleGalleryBootstrapSearchKeyDown({
    key: 'Enter',
    currentTarget: {
      form: {
        requestSubmit() {
          submitted += 1;
        },
      },
    },
    preventDefault() {
      prevented += 1;
    },
    stopPropagation() {
      stopped += 1;
    },
  });

  assert.equal(handled, true);
  assert.equal(prevented, 1);
  assert.equal(stopped, 1);
  assert.equal(submitted, 1);
});

test('handleGalleryBootstrapSearchInput does not capture a blank query before explicit submission', () => {
  const { context, calls } = createContext({ searchInputValue: '   ' });

  context.handleGalleryBootstrapSearchInput('   ');

  assert.equal(calls.scheduledSearchCommits.length, 0);
  assert.deepEqual(calls.setSessionStorageItem, []);
});

test('submitted interactive-origin no-match clear restores the cached root and refreshes it with a bounded albums page', () => {
  const cachedRootGroups = [{
    artist: 'A.C.T',
    albums: [{ key: 'last-epic' }],
  }];
  const { context, calls } = createContext({
    searchInputValue: '',
    useProductionBuildApiUrl: true,
    cachedRootView: {
      surface: { active: 'home' },
      query: '',
      selected_artist: '',
      all_artists_active: false,
      gallery_scope: '',
      visible_library_categories: [],
      artists_sidebar: [{ artist: 'A.C.T', count: 1 }],
      artist_groups: cachedRootGroups,
      primary_artist_groups: cachedRootGroups,
      family_artist_groups: [],
      show_all_artists_sidebar_link: true,
    },
  });
  context.state.view = {
    surface: { active: 'albums' },
    surface_request: 'albums',
    query: 'Album Haven deterministic no-match 7f4c29',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    artists_sidebar: [],
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'interactive';
  context.state.ui.recentSearchPopoverOpen = true;
  context.state.ui.recentSearchActiveIndex = -1;
  context.state.ui.recentSearchQueries = ['Album Haven deterministic no-match 7f4c29'];
  context.state.ui.recentSearchesLoaded = true;

  context.handleGalleryBootstrapSearchInput('');
  submitSearch(context, '');

  assert.equal(context.state.ui.recentSearchPopoverOpen, false);
  assert.equal(calls.scheduledSearchCommits.length, 0);


  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(context.state.view.query, '');
  assert.equal(context.state.view.surface.active, 'home');
  assert.equal(context.state.view.surface_request, 'home');
  assert.equal(context.state.view.artist_groups.length > 0, true);
  assert.equal(calls.renderView.length > 0, true);
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.fetchAndRender[0].url, '/view-data?surface=albums&gallery_page_size=50&omit_sidebar=1');
  assert.equal(calls.fetchAndRender[0].runtimeOptions.restartIfSameUrl, true);
  assert.equal(
    calls.buildApiUrl.at(-1).surface.active,
    'albums',
    'cached canonical Home clear must refresh with the full albums projection',
  );
  assert.equal(
    calls.fetchAndRender[0].runtimeOptions.completePageEntryBrowseContext,
    true,
  );
});

test('empty explicit submission commits the same cleared-search view as Apply', () => {
  const { context, calls } = createContext({ searchInputValue: '' });
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Neal Morse',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{ artist: 'Neal Morse', artist_display: 'Neal Morse' }],
  };
  context.state.ui.pendingSearchClearOnBlur = true;

  // Leaving the emptied field (owner 2026-11-18) commits exactly what Enter does.
  context.handleGalleryBootstrapSearchBlur();

  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].surface.active, 'albums');
  assert.equal(calls.buildApiUrl[0].surface_request, 'albums');
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, '');
  assert.equal(calls.buildApiUrl[0].gallery_scope, '');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.buildApiUrl[0].visible_library_categories)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.fetchAndRender)), [{
    url: '/view-data?artist=&gallery_scope=all&omit_sidebar=1',
    push: true,
    runtimeOptions: {
      completePageEntryBrowseContext: true,
    },
  }]);
  assert.equal(context.state.ui.pendingSearchClearOnBlur, false);
});

test('native clear reloads the full selected-artist gallery when the search has captured origin state', () => {
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    artists_sidebar: Array.from({ length: 120 }, (_, index) => ({
      artist: `Artist ${index}`,
      count: index + 1,
    })),
    show_all_artists_sidebar_link: true,
  };
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView,
  });
  const mountedGalleryGroups = [{
    artist: 'Neal Morse',
    artist_display: 'Neal Morse',
    albums: [{ key: 'neal-morse-album' }],
  }];
  context.state.view = {
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{ artist: 'Neal Morse', artist_display: 'Neal Morse' }],
    artist_groups: mountedGalleryGroups,
    artists_sidebar: [{ artist: 'Neal Morse', count: 7 }],
  };

  const originalViewStateRevision = 17;
  const olderQueuedViewRequest = {
    url: '/view-data?surface=albums&q=Neal+Morse&artist=Neal+Morse',
    push: false,
    options: {
      preserveScroll: true,
      interruptCurrent: false,
    },
    originatingViewStateRevision: originalViewStateRevision,
  };
  context.state.ui.viewStateRevision = originalViewStateRevision;
  context.state.ui.pendingViewRequest = olderQueuedViewRequest;
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';
  context.state.ui.pendingSearchClearOnBlur = true;
  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur();

  assert.deepEqual(calls.applyViewPayload, []);
  assert.equal(context.state.view.artist_groups, mountedGalleryGroups);
  assert.equal(calls.renderSidebar, 0);
  assert.deepEqual(calls.renderView, []);
  assert.deepEqual(calls.pushBrowserViewState, []);
  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, 'Neal Morse');
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.fetchAndRender[0].runtimeOptions, undefined);
  assert.deepEqual(calls.renderLibraryLoader, []);
  assert.equal(context.state.ui.pendingViewRequest, olderQueuedViewRequest);
  assert.equal(context.state.ui.viewStateRevision, originalViewStateRevision);
  assert.equal(context.state.gallery.sidebarArtistsOverride, null);
  assert.equal(context.state.gallery.sidebarShowAllArtistsOverride, null);
});

test('canonical search clear keeps browse scope for a retained artist request but resets it without selection', () => {
  const visibleLibraryCategories = ['main_library', 'hoard', 'new_arrivals'];
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: visibleLibraryCategories,
    artists_sidebar: [
      { artist: 'Earlier Artist', count: 4 },
      { artist: 'The Neal Morse Band', count: 10 },
      { artist: 'Zebra Artist', count: 2 },
    ],
    artist_count: 3,
    show_all_artists_sidebar_link: true,
  };
  const blankClear = createContext({
    searchInputValue: '',
    cachedRootView,
  });
  blankClear.context.state.view = {
    surface: { active: 'albums' },
    query: 'No exact artist',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: visibleLibraryCategories,
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [],
    artists_sidebar: [],
  };
  blankClear.context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  blankClear.context.state.ui.preSearchViewOrigin = 'canonical_root';
  blankClear.context.state.ui.pendingSearchClearOnBlur = true;

  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  blankClear.context.document.getElementById('search-input').value = '';
  blankClear.context.handleGalleryBootstrapSearchBlur();

  assert.deepEqual(blankClear.calls.getReusableRootBrowseView, [{
    query: '',
    selected_artist: '',
    all_artists_active: true,
    gallery_scope: '',
    visible_library_categories: [],
    related_filter_artists: [],
    primary_filter_active: false,
  }]);
  assert.equal(blankClear.calls.buildApiUrl[0].surface.active, 'albums');
  assert.equal(blankClear.calls.buildApiUrl[0].gallery_scope, '');
  assert.deepEqual(blankClear.calls.buildApiUrl[0].visible_library_categories, []);
  assert.equal(
    blankClear.calls.fetchAndRender.at(-1).runtimeOptions.completePageEntryBrowseContext,
    true,
  );

  const retainedArtistClear = createContext({
    searchInputValue: '',
    cachedRootView,
  });
  retainedArtistClear.context.state.view = {
    surface: { active: 'albums' },
    query: 'The Neal Morse Band',
    selected_artist: 'The Neal Morse Band',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: visibleLibraryCategories,
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'The Neal Morse Band',
      selected_artist_source: 'auto_top_match',
    },
    primary_artist_groups: [{
      artist: 'The Neal Morse Band',
      artist_display: 'The Neal Morse Band',
      albums: [{ key: 'the-neal-morse-band-album' }],
    }],
    artists_sidebar: [
      { artist: 'Neal Morse', count: 10 },
      { artist: 'The Neal Morse Band', count: 10 },
    ],
  };
  retainedArtistClear.context.state.ui.preSearchView = {
    selected_artist: 'Previously Selected Artist',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  retainedArtistClear.context.state.ui.preSearchViewOrigin = 'canonical_root';
  retainedArtistClear.context.state.ui.pendingSearchClearOnBlur = true;

  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  retainedArtistClear.context.document.getElementById('search-input').value = '';
  retainedArtistClear.context.handleGalleryBootstrapSearchBlur();

  assert.deepEqual(retainedArtistClear.calls.getReusableRootBrowseView, [{
    query: '',
    selected_artist: '',
    all_artists_active: true,
    gallery_scope: 'all',
    visible_library_categories: visibleLibraryCategories,
    related_filter_artists: [],
    primary_filter_active: false,
  }]);
  assert.equal(retainedArtistClear.calls.buildApiUrl[0].surface.active, 'albums');
  assert.equal(retainedArtistClear.calls.buildApiUrl[0].selected_artist, 'The Neal Morse Band');
  assert.equal(retainedArtistClear.calls.buildApiUrl[0].gallery_scope, 'all');
  assert.deepEqual(
    retainedArtistClear.calls.buildApiUrl[0].visible_library_categories,
    visibleLibraryCategories,
  );
});

test('native exact-artist 10/10 clear restores the cached root around the complete mounted gallery', () => {
  const cachedRootSidebar = [
    { artist: 'Earlier Artist', count: 4 },
    { artist: 'The Neal Morse Band', count: 10 },
    { artist: 'Zebra Artist', count: 2 },
  ];
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    artists_sidebar: cachedRootSidebar,
    artist_count: cachedRootSidebar.length,
    show_all_artists_sidebar_link: true,
  };
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView,
  });
  const completeSelectedAlbums = Array.from({ length: 10 }, (_, index) => ({
    key: `the-neal-morse-band-album-${index + 1}`,
  }));
  const mountedPrimaryGroup = {
    artist: 'The Neal Morse Band',
    artist_display: 'The Neal Morse Band',
    albums: completeSelectedAlbums,
  };
  const mountedGalleryGroups = [{
    ...mountedPrimaryGroup,
  }];
  context.state.view = {
    surface: { active: 'albums' },
    query: 'The Neal Morse Band',
    selected_artist: 'The Neal Morse Band',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'The Neal Morse Band',
      selected_artist_source: 'auto_top_match',
    },
    primary_artist_groups: [mountedPrimaryGroup],
    family_artist_groups: [],
    artist_groups: mountedGalleryGroups,
    artists_sidebar: [
      { artist: 'Morse Portnoy George', count: 2 },
      { artist: 'Neal Morse', count: 10 },
      { artist: 'The Neal Morse Band', count: 10 },
    ],
    artist_count: 3,
  };
  context.state.ui.preSearchView = {
    selected_artist: 'Previously Selected Artist',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';
  context.state.ui.pendingSearchClearOnBlur = true;
  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur();

  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(calls.applyViewPayload[0].payload.query, '');
  assert.equal(calls.applyViewPayload[0].payload.selected_artist, 'The Neal Morse Band');
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.applyViewPayload[0].payload.artists_sidebar)),
    cachedRootSidebar,
  );
  assert.equal(context.state.view.artist_groups, mountedGalleryGroups);
  assert.equal(calls.renderSidebar, 1);
  assert.deepEqual(calls.renderView, []);
  assert.deepEqual(calls.buildApiUrl, []);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.deepEqual(calls.renderLibraryLoader, []);
});

// A window of the root tree keeps its rows at their ranks: a selection it does not hold is revealed by reading the
// window around it, never pinned on top (FTC-SEARCH-NAV-026 reads the tree by rank).
for (const start of [0, 400]) {
  test(`clearing a search over a root window at rank ${start} restores the window without pinning a selection it does not hold`, () => {
    const rootWindow = [
      { artist: 'Earlier Artist', count: 4 },
      { artist: 'Zebra Artist', count: 2 },
    ];
    const { context, calls } = createContext({
      searchInputValue: '',
      cachedRootView: {
        query: '',
        selected_artist: '',
        all_artists_active: false,
        gallery_scope: 'all',
        visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
        artists_sidebar: rootWindow,
        artists_sidebar_start: start,
        artist_count: 900,
        show_all_artists_sidebar_link: true,
      },
    });
    const selectedRow = { artist: 'Ария', count: 10 };
    const mountedPrimaryGroup = {
      artist: 'Ария',
      artist_display: 'Ария',
      albums: Array.from({ length: 10 }, (_, index) => ({ key: `aria-album-${index + 1}` })),
    };
    context.state.view = {
      surface: { active: 'albums' },
      query: 'Ария',
      selected_artist: 'Ария',
      all_artists_active: false,
      gallery_scope: 'all',
      visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
      // Filtered to one family member, as FTC-SEARCH-NAV-026 clears it: the filtered gallery stays mounted.
      related_filter_artists: ['Виталий Дубинин'],
      primary_filter_active: false,
      search_context: { selected_artist: 'Ария', selected_artist_source: 'auto_top_match' },
      primary_artist_groups: [mountedPrimaryGroup],
      family_artist_groups: [],
      artist_groups: [{ artist: 'Виталий Дубинин', artist_display: 'Виталий Дубинин', albums: [{ key: 'dubinin-1' }] }],
      artists_sidebar: [selectedRow],
      artist_count: 1,
    };
    context.state.ui.preSearchView = {
      selected_artist: '',
      related_filter_artists: [],
      primary_filter_active: false,
    };
    context.state.ui.preSearchViewOrigin = 'canonical_root';
    context.state.ui.pendingSearchClearOnBlur = true;
    // Clicking Search blurs the field first; focus moves inside the form, and the click then submits on its own.
    const submit = {};
    const lookup = context.document.getElementById;
    context.document.getElementById = id => id === 'search-form' ? { contains: target => target === submit } : lookup(id);
    context.handleGalleryBootstrapSearchBlur({ relatedTarget: submit });
    submitSearch(context, '');

    assert.equal(calls.applyViewPayload.length, 1);
    const restored = calls.applyViewPayload[0].payload;
    assert.deepEqual(
      JSON.parse(JSON.stringify(restored.artists_sidebar)),
      rootWindow,
    );
    assert.equal(restored.artists_sidebar_start, start);
    assert.equal(restored.artist_count, 900);
    assert.deepEqual(calls.fetchAndRender, []);
  });
}

test('native exact-artist clear uses the selected-gallery completion denominator before the grouped root sidebar count', () => {
  const cachedRootSidebar = [
    { artist: 'Earlier Artist', count: 4 },
    { artist: 'Neal Morse', count: 10 },
    { artist: 'Zebra Artist', count: 2 },
  ];
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView: {
      query: '',
      selected_artist: '',
      all_artists_active: false,
      gallery_scope: 'all',
      visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
      artists_sidebar: cachedRootSidebar,
      artist_count: cachedRootSidebar.length,
      show_all_artists_sidebar_link: true,
    },
  });
  const completeSelectedAlbums = Array.from({ length: 20 }, (_, index) => ({
    key: `neal-morse-album-${index + 1}`,
  }));
  const mountedPrimaryGroup = {
    artist: 'Neal Morse',
    artist_display: 'Neal Morse',
    albums: completeSelectedAlbums,
  };
  const mountedGalleryGroups = [mountedPrimaryGroup];
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'auto_top_match',
    },
    primary_artist_groups: [mountedPrimaryGroup],
    family_artist_groups: [],
    artist_groups: mountedGalleryGroups,
    artists_sidebar: [{ artist: 'Neal Morse', count: 20 }],
    artist_count: 1,
    listen_through_scope_candidates: {
      artist: {
        artist_ref: 'Neal Morse',
        local_completion_denominator: {
          album_count: 20,
        },
      },
    },
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';
  context.state.ui.pendingSearchClearOnBlur = true;

  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur();

  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(calls.applyViewPayload[0].payload.query, '');
  assert.equal(calls.applyViewPayload[0].payload.selected_artist, 'Neal Morse');
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.applyViewPayload[0].payload.artists_sidebar)),
    cachedRootSidebar,
  );
  assert.equal(context.state.view.artist_groups, mountedGalleryGroups);
  assert.equal(calls.renderSidebar, 1);
  assert.deepEqual(calls.renderView, []);
  assert.deepEqual(calls.buildApiUrl, []);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.deepEqual(calls.renderLibraryLoader, []);
});

test('native exact-artist clear restores the captured sidebar preview instead of an expanded reusable root', () => {
  const capturedSidebarPreview = [
    { artist: 'Selected Artist', count: 2 },
    { artist: 'Preview Artist', count: 4 },
  ];
  const expandedReusableRoot = [
    { artist: 'Expanded Artist 1', count: 7 },
    { artist: 'Expanded Artist 2', count: 8 },
    { artist: 'Selected Artist', count: 2 },
  ];
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView: {
      query: '',
      selected_artist: '',
      all_artists_active: false,
      gallery_scope: 'all',
      visible_library_categories: ['main_library'],
      artists_sidebar: expandedReusableRoot,
      artist_count: expandedReusableRoot.length,
      show_all_artists_sidebar_link: true,
    },
  });
  const mountedPrimaryGroup = {
    artist: 'Selected Artist',
    artist_display: 'Selected Artist',
    albums: [
      { key: 'selected-album-1' },
      { key: 'selected-album-2' },
    ],
  };
  const mountedGalleryGroups = [mountedPrimaryGroup];
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Selected Artist',
    selected_artist: 'Selected Artist',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Selected Artist',
      selected_artist_source: 'auto_top_match',
    },
    primary_artist_groups: [mountedPrimaryGroup],
    family_artist_groups: [],
    artist_groups: mountedGalleryGroups,
    artists_sidebar: [{ artist: 'Selected Artist', count: 2 }],
    artist_count: 1,
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
    artists_sidebar: capturedSidebarPreview,
    artist_count: capturedSidebarPreview.length,
    show_all_artists_sidebar_link: true,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';
  context.state.ui.pendingSearchClearOnBlur = true;

  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur();

  assert.equal(calls.applyViewPayload.length, 1);
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.applyViewPayload[0].payload.artists_sidebar)),
    [
      { artist: 'Selected Artist', count: 2 },
      { artist: 'Preview Artist', count: 4 },
    ],
  );
  assert.equal(calls.applyViewPayload[0].payload.artist_count, capturedSidebarPreview.length);
  assert.equal(context.state.view.artist_groups, mountedGalleryGroups);
  assert.deepEqual(calls.fetchAndRender, []);
});

test('native exact-artist clear fetches when a query-scoped denominator understates the cached root album count', () => {
  const cachedRootSidebar = [
    { artist: 'Earlier Artist', count: 4 },
    { artist: 'Neal Morse', count: 10 },
    { artist: 'Zebra Artist', count: 2 },
  ];
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView: {
      query: '',
      selected_artist: '',
      all_artists_active: false,
      gallery_scope: 'all',
      visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
      artists_sidebar: cachedRootSidebar,
      artist_count: cachedRootSidebar.length,
      show_all_artists_sidebar_link: true,
    },
  });
  const mountedPrimaryGroup = {
    artist: 'Neal Morse',
    artist_display: 'Neal Morse',
    albums: [{ key: 'neal-morse-query-match' }],
  };
  const mountedGalleryGroups = [mountedPrimaryGroup];
  context.state.view = {
    surface: { active: 'albums' },
    query: 'query match',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'requested_artist',
    },
    primary_artist_groups: [mountedPrimaryGroup],
    family_artist_groups: [],
    artist_groups: mountedGalleryGroups,
    artists_sidebar: [{ artist: 'Neal Morse', count: 1 }],
    artist_count: 1,
    listen_through_scope_candidates: {
      artist: {
        artist_ref: 'Neal Morse',
        local_completion_denominator: {
          album_count: 1,
        },
      },
    },
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';
  context.state.ui.pendingSearchClearOnBlur = true;

  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur();

  assert.deepEqual(calls.applyViewPayload, []);
  assert.equal(context.state.view.query, 'query match');
  assert.equal(context.state.view.selected_artist, 'Neal Morse');
  assert.equal(context.state.view.artist_groups, mountedGalleryGroups);
  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, 'Neal Morse');
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.fetchAndRender[0].runtimeOptions, undefined);
  assert.deepEqual(calls.renderLibraryLoader, []);
});

test('native clear does not retain a query-filtered selected-artist group over the full response', () => {
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    artists_sidebar: [
      { artist: 'Neal Morse', count: 10 },
      { artist: 'Neal Morse & The Resonance', count: 8 },
    ],
    artist_groups: [{
      artist: 'Neal Morse',
      artist_display: 'Neal Morse',
      albums: [
        { key: 'neal-morse-joseph', name: 'Joseph' },
        { key: 'neal-morse-sola-scriptura', name: 'Sola Scriptura' },
        { key: 'neal-morse-testimony', name: 'Testimony' },
      ],
    }],
    artist_count: 2,
    show_all_artists_sidebar_link: true,
  };
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView,
  });
  const retainedFamilyGroup = {
    artist: 'Neal Morse & The Resonance',
    artist_display: 'Neal Morse & The Resonance',
    albums: [{ key: 'resonance-no-hill-for-a-climber' }],
  };
  const mountedPrimaryGroup = {
    artist: 'Neal Morse',
    artist_display: 'Neal Morse',
    albums: [{ key: 'neal-morse-joseph', name: 'Joseph' }],
  };
  const mountedGalleryGroups = [
    mountedPrimaryGroup,
    retainedFamilyGroup,
  ];
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Joseph',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'requested_artist',
    },
    primary_artist_groups: [mountedPrimaryGroup],
    family_artist_groups: [retainedFamilyGroup],
    artist_groups: mountedGalleryGroups,
    artists_sidebar: [{ artist: 'Neal Morse', count: 1 }],
    artist_count: 2,
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';
  context.state.ui.pendingSearchClearOnBlur = true;

  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur();

  assert.equal(context.state.view.query, 'Joseph');
  assert.equal(context.state.view.selected_artist, 'Neal Morse');
  assert.equal(context.state.view.primary_artist_groups[0], mountedPrimaryGroup);
  assert.equal(context.state.view.family_artist_groups[0], retainedFamilyGroup);
  assert.equal(context.state.view.artist_groups, mountedGalleryGroups);
  assert.equal(calls.renderSidebar, 0);
  assert.deepEqual(calls.renderView, []);
  assert.equal(calls.buildApiUrl.length, 1);
  assert.equal(calls.buildApiUrl[0].query, '');
  assert.equal(calls.buildApiUrl[0].selected_artist, 'Neal Morse');
  assert.equal(calls.fetchAndRender.length, 1);
  assert.equal(calls.fetchAndRender[0].runtimeOptions, undefined);
  assert.deepEqual(calls.renderLibraryLoader, []);
});

for (const pendingTransition of [false, true]) {
test(`cold direct-loaded Signal 1/1 clear preserves a complete cached root and mounted gallery without a request (pending transition: ${pendingTransition})`, () => {
  const cachedRootSidebar = [
    { artist: 'Earlier Artist', count: 4 },
    { artist: 'Signal', count: 1 },
    { artist: 'Zebra Artist', count: 2 },
  ];
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    artists_sidebar: cachedRootSidebar,
    artist_count: cachedRootSidebar.length,
    show_all_artists_sidebar_link: true,
    payload_tier: 'sidebar',
    initial_view_partial: true,
  };
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView,
  });
  const mountedGalleryGroups = [{
    artist: 'Signal',
    artist_display: 'Signal',
    albums: [{ key: 'signal-signal' }],
  }];
  const mountedFamilyGroups = [{
    artist: 'Signal Family',
    artist_display: 'Signal Family',
    albums: [{ key: 'signal-family-album' }],
  }];
  const mountedRelatedArtists = ['Signal Family'];
  const mountedRelatedFilterArtists = ['Signal Family'];
  const mountedArtistGroups = [...mountedGalleryGroups, ...mountedFamilyGroups];
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Signal',
    selected_artist: 'Signal',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: mountedRelatedFilterArtists,
    primary_filter_active: true,
    search_context: {
      selected_artist: 'Signal',
      selected_artist_source: 'auto_top_match',
    },
    related_artists: mountedRelatedArtists,
    primary_artist_groups: mountedGalleryGroups,
    family_artist_groups: mountedFamilyGroups,
    artist_groups: mountedArtistGroups,
    artists_sidebar: [{ artist: 'Signal', count: 1 }],
    artist_count: 1,
  };
  context.buildApiUrl = (view, options = {}) => {
    calls.buildApiUrl.push({
      view: JSON.parse(JSON.stringify(view)),
      options: JSON.parse(JSON.stringify(options)),
    });
    return options.omitSidebar
      ? '/view-data?artist=Signal&gallery_scope=all&omit_sidebar=1'
      : '/view-data?artist=Signal&gallery_scope=all';
  };

  context.state.ui.pendingViewTransition = pendingTransition;
  let galleryControlRefreshes = 0;
  context.updateGalleryMainControls = () => { galleryControlRefreshes += 1; };
  context.syncSearchClear();

  assert.equal(context.state.ui.pendingSearchClearOnBlur, true);

  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur();
  assert.ok(galleryControlRefreshes >= 1, 'clearing search refreshes the Loose Tracks search dot');

  assert.equal(calls.applyViewPayload.length, 1);
  const restoredPayload = calls.applyViewPayload[0].payload;
  assert.equal(restoredPayload.surface.active, 'albums');
  assert.equal(restoredPayload.query, '');
  assert.equal(restoredPayload.selected_artist, 'Signal');
  assert.deepEqual(
    JSON.parse(JSON.stringify(restoredPayload.artists_sidebar)),
    cachedRootSidebar,
  );
  assert.equal(restoredPayload.artist_count, cachedRootSidebar.length);
  assert.equal(context.state.view.artist_groups, mountedArtistGroups);
  assert.equal(context.state.view.primary_artist_groups, mountedGalleryGroups);
  assert.equal(context.state.view.family_artist_groups, mountedFamilyGroups);
  assert.equal(context.state.view.related_artists, mountedRelatedArtists);
  assert.equal(context.state.view.related_filter_artists, mountedRelatedFilterArtists);
  assert.equal(context.state.view.primary_filter_active, true);
  assert.equal(
    calls.applyViewPayload[0].runtimeOptions.preserveMountedGalleryChildren,
    true,
  );
  assert.equal(calls.renderSidebar, 1);
  assert.equal(calls.renderRelated, 0);
  assert.deepEqual(calls.renderView, []);
  assert.deepEqual(calls.buildApiUrl, []);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.equal(calls.renderLibraryLoader.length, pendingTransition ? 1 : 0);
  assert.equal(context.state.ui.pendingViewTransition, false);
  assert.equal(context.state.ui.pendingSearchClearOnBlur, false);
});
}

test('native clear preserves an intentionally family-filtered mounted gallery and the complete family controls', () => {
  const cachedRootSidebar = [
    { artist: 'Earlier Artist', count: 4 },
    { artist: 'Ария', count: 24 },
    { artist: 'Zebra Artist', count: 2 },
  ];
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView: {
      query: '',
      selected_artist: '',
      all_artists_active: false,
      gallery_scope: 'all',
      visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
      artists_sidebar: cachedRootSidebar,
      artist_count: cachedRootSidebar.length,
      show_all_artists_sidebar_link: true,
    },
  });
  const mountedFamilyGroups = [{
    artist: 'Виталий Дубинин',
    artist_display: 'Виталий Дубинин',
    albums: [
      { key: 'vitaliy-dubinin-autumn' },
      { key: 'vitaliy-dubinin-masquerade' },
    ],
  }];
  const mountedRelatedArtists = [
    'Ария',
    'Кипелов',
    'Виталий Дубинин',
    'Дубинин & Холстинин',
  ];
  const mountedRelatedFilterArtists = ['Виталий Дубинин'];
  context.state.view = {
    surface: { active: 'albums' },
    query: 'Ария',
    selected_artist: 'Ария',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: mountedRelatedFilterArtists,
    primary_filter_active: false,
    search_context: {
      selected_artist: 'Ария',
      selected_artist_source: 'auto_top_match',
    },
    related_artists: mountedRelatedArtists,
    primary_artist_groups: [],
    family_artist_groups: mountedFamilyGroups,
    artist_groups: mountedFamilyGroups,
    artists_sidebar: [{ artist: 'Ария', count: 24 }],
    artist_count: 1,
    listen_through_scope_candidates: {
      artist: {
        artist_ref: 'Ария',
        local_completion_denominator: {
          album_count: 24,
        },
      },
    },
  };
  context.state.ui.preSearchView = {
    selected_artist: '',
    related_filter_artists: [],
    primary_filter_active: false,
  };
  context.state.ui.preSearchViewOrigin = 'canonical_root';

  context.syncSearchClear();
  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur();

  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(calls.applyViewPayload[0].payload.query, '');
  assert.equal(calls.applyViewPayload[0].payload.selected_artist, 'Ария');
  assert.equal(context.state.view.artist_groups, mountedFamilyGroups);
  assert.equal(context.state.view.family_artist_groups, mountedFamilyGroups);
  assert.equal(context.state.view.related_artists, mountedRelatedArtists);
  assert.equal(context.state.view.related_filter_artists, mountedRelatedFilterArtists);
  assert.equal(context.state.view.primary_filter_active, false);
  assert.equal(
    calls.applyViewPayload[0].runtimeOptions.preserveMountedGalleryChildren,
    true,
  );
  assert.equal(calls.renderSidebar, 1);
  assert.equal(calls.renderRelated, 0);
  assert.deepEqual(calls.renderView, []);
  assert.deepEqual(calls.buildApiUrl, []);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.deepEqual(calls.renderLibraryLoader, []);
});

test('native clear restores the captured pre-search artist tree when no reusable root cache exists', () => {
  const { context, calls } = createContext({
    currentUrl: 'http://localhost/',
    searchInputValue: '',
  });
  const preSearchSidebar = [
    { artist: 'Earlier Artist', count: 4 },
    { artist: 'Middle Artist', count: 6 },
    { artist: 'Zebra Artist', count: 2 },
  ];
  context.state.view = {
    surface: { active: 'albums' },
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    artists_sidebar: preSearchSidebar,
    artist_count: 1986,
    show_all_artists_sidebar_link: true,
  };

  context.handleGalleryBootstrapSearchInput('Aria');
  submitSearch(context, 'Aria');

  const mountedFamilyGroups = [{
    artist: 'Vitaliy Dubinin',
    albums: [{ key: 'vitaliy-dubinin-autumn' }],
  }];
  context.state.view = {
    ...context.state.view,
    query: 'Aria',
    selected_artist: 'Aria',
    related_filter_artists: ['Vitaliy Dubinin'],
    primary_filter_active: false,
    related_artists: ['Aria', 'Vitaliy Dubinin'],
    primary_artist_groups: [],
    family_artist_groups: mountedFamilyGroups,
    artist_groups: mountedFamilyGroups,
    artists_sidebar: [{ artist: 'Aria', count: 24 }],
    artist_count: 1,
  };
  calls.applyViewPayload.length = 0;
  calls.buildApiUrl.length = 0;
  calls.buildApiUrlOptions.length = 0;
  calls.fetchAndRender.length = 0;

  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.syncSearchClear();
  context.handleGalleryBootstrapSearchBlur();

  assert.equal(context.state.view.query, '');
  assert.equal(context.state.view.selected_artist, 'Aria');
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.view.artists_sidebar)),
    [
      { artist: 'Aria', count: 24 },
      ...preSearchSidebar,
    ],
  );
  assert.equal(context.state.view.artist_count, 1986);
  assert.equal(context.state.view.show_all_artists_sidebar_link, true);
  assert.equal(context.state.view.artist_groups, mountedFamilyGroups);
  assert.equal(context.state.view.family_artist_groups, mountedFamilyGroups);
  assert.deepEqual(calls.buildApiUrl, []);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.deepEqual(calls.renderLibraryLoader, []);
});

test('syncSearchClear injects the selected artist into a cached preview sidebar after blur when the preview tree does not include it', () => {
  const cachedRootView = {
    query: '',
    selected_artist: '',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    artists_sidebar: [
      { artist: '3', count: 1 },
      { artist: '3 Mice', count: 1 },
    ],
    show_all_artists_sidebar_link: true,
    payload_tier: 'sidebar',
    initial_view_partial: true,
  };
  const { context, calls } = createContext({
    searchInputValue: '',
    cachedRootView,
  });
  context.state.view = {
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{
      artist: 'Neal Morse',
      artist_display: 'Neal Morse',
      albums: Array.from({ length: 12 }, (_, index) => ({
        key: `neal-morse-album-${index + 1}`,
      })),
    }],
    artists_sidebar: [{ artist: 'Neal Morse', artist_display: 'Neal Morse', count: 12 }],
  };

  context.syncSearchClear();

  assert.equal(context.state.ui.pendingSearchClearOnBlur, true);

  // Owner 2026-11-18: leaving an emptied field ends the search, as Enter does.
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur();

  assert.deepEqual(JSON.parse(JSON.stringify(calls.applyViewPayload)), [{
    payload: {
      query: '',
      selected_artist: 'Neal Morse',
      all_artists_active: false,
      gallery_scope: 'all',
      visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
      related_filter_artists: [],
      primary_filter_active: false,
      search_context: null,
      primary_artist_groups: [{
        artist: 'Neal Morse',
        artist_display: 'Neal Morse',
        albums: Array.from({ length: 12 }, (_, index) => ({
          key: `neal-morse-album-${index + 1}`,
        })),
      }],
      artists_sidebar: [
        { artist: 'Neal Morse', artist_display: 'Neal Morse', count: 12 },
        { artist: '3', count: 1 },
        { artist: '3 Mice', count: 1 },
      ],
      show_all_artists_sidebar_link: true,
    },
  }]);
});

test('handleGalleryBootstrapSearchSubmit is a no-op for an already-cleared empty search with the same selected artist', () => {
  const { context, calls } = createContext({ searchInputValue: '' });
  context.state.view = {
    query: '',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{ artist: 'Neal Morse', artist_display: 'Neal Morse' }],
  };
  let prevented = false;

  context.handleGalleryBootstrapSearchSubmit({
    preventDefault() {
      prevented = true;
    },
  });

  assert.equal(prevented, true);
  assert.deepEqual(calls.buildApiUrl, []);
  assert.deepEqual(calls.fetchAndRender, []);
  assert.deepEqual(calls.setSessionStorageItem, []);
});

test('typing a new query reopens recent searches after clearing the field', () => {
  const { context } = createContext();
  context.recordRecentSearchQuery('Devin Townsend');
  context.handleGalleryBootstrapSearchInput('');
  context.handleGalleryBootstrapSearchInput('devin');
  assert.equal(context.state.ui.recentSearchPopoverOpen, true);
});

test('keyboard opening uses the same positioned search popup path as focus', () => {
  const { context } = createContext();
  context.recordRecentSearchQuery('Devin Townsend');
  let opens = 0;
  context.openRecentSearchPopover = () => { opens += 1; context.state.ui.recentSearchPopoverOpen = true; context.state.ui.recentSearchActiveIndex = -1; return true; };
  context.handleGalleryBootstrapSearchKeyDown({ key: 'ArrowDown', preventDefault() {} });
  assert.equal(opens, 1);
  assert.equal(context.state.ui.recentSearchActiveIndex, 0);
});


test('version selection hydrates the selected preview through the modal opener', () => {
  const {context} = createContext();
  const version = {key:'anniversary-preview',tracks:[],track_count:17};
  context.state.modalReleases = [{key:'original'},version];
  let opened;
  context.openTrackModal = (album, options) => { opened = {album,options}; };
  context.handleGalleryBootstrapClick({
    target:{closest: selector => selector === '[data-track-tab-index]' ? {getAttribute:()=> '1'} : null},
    preventDefault() {},
  });
  assert.equal(opened.album, version);
  assert.equal(context.state.modalReleaseIndex, 1);
  assert.equal(opened.options.coverLightboxGallery, true);
  assert.equal(opened.options.releaseSet.selectedIndex, 1);
  assert.equal(opened.options.releaseSet.releases[1], version);
});

test('gallery presentation changes preserve a semantic anchor instead of obsolete pixel coordinates', () => {
  const { context } = createContext();
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'gallery-main-interactions.js'), 'utf8'), context);
  context.state.gallery.mainState = context.createGalleryMainState({});
  context.persistCurrentGalleryDisplayPreferences = () => {};
  const renders = [];
  context.renderArtistGroups = options => renders.push(options);
  context.transitionGalleryMain({ type: 'set-view', view: 'covers' });
  assert.equal(renders[0].preserveScroll, true);
  assert.equal(renders[0].preserveAbsoluteScroll, false);
});

test('enabled source remains in search requests after category-restricted hydration', () => {
  const { context, calls } = createContext({ useProductionBuildApiUrl: true,
    currentUrl: 'http://localhost/albums?category=main_library' });
  context.appBootstrap = { getInitialView: () => ({ visible_library_categories: ['main_library'] }) };
  const runtimeRoot = path.dirname(helperPath);
  for (const file of ['response-state-helpers.js', 'gallery-main-interactions.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtimeRoot, file), 'utf8'), context);
  }
  context.state.view = { ...context.state.view, surface: { active: 'albums' },
    selected_artist: '', related_filter_artists: [], primary_filter_active: false,
    visible_library_categories: ['main_library'], loaded_library_categories: ['main_library'] };
  context.state.gallery.mainState = context.createGalleryMainState({
    sources: { main_library: true, new_arrivals: false, hoard: false },
  });
  context.state.gallery.sourceTotalsRevision = 0;
  context.state.gallery.sourceTotalsByScope = {
    'hoard|main_library': { artistCount: 1, albumCount: 1 },
  };
  context.transitionGalleryMain({ type: 'toggle-source', source: 'hoard' });
  assert.deepEqual(new URL(calls.fetchAndRender.at(-1).url, 'http://localhost').searchParams.getAll('category'), ['main_library', 'hoard']);
  context.applyViewPayload({ ...context.state.view,
    visible_library_categories: ['main_library', 'hoard'],
    loaded_library_categories: ['main_library', 'hoard'],
    artist_groups: [{ artist: 'Hoard artist', albums: [{ key: 'hoard-only', source: 'hoard' }] }],
  }, { preserveGalleryBrowseLocationState: true, retainFullAlbums: true });
  assert.deepEqual(Array.from(context.state.view.visible_library_categories), ['main_library']);
  assert.equal(context.state.gallery.mainState.sources.hoard, true);
  context.commitGallerySearchQuery('Hoard album');
  const search = new URL(calls.fetchAndRender.at(-1).url, 'http://localhost');
  assert.equal(search.searchParams.get('q'), 'Hoard album');
  assert.deepEqual(search.searchParams.getAll('category'), ['main_library', 'hoard']);
  context.applyViewPayload({ ...context.state.view, query: 'Hoard album' });
  context.commitGallerySearchQuery('');
  const cleared = new URL(calls.fetchAndRender.at(-1).url, 'http://localhost');
  assert.equal(cleared.searchParams.get('q'), null);
  assert.deepEqual(cleared.searchParams.getAll('category'), ['main_library', 'hoard']);
});

test('source changes request an authoritative Artist Tree instead of preserving the stale sidebar', () => {
  const { context, calls } = createContext({
    useProductionBuildApiUrl: true,
    currentUrl: 'http://localhost/albums?category=main_library',
  });
  const runtimeRoot = path.dirname(helperPath);
  vm.runInContext(fs.readFileSync(path.join(runtimeRoot, 'gallery-main-interactions.js'), 'utf8'), context);
  context.state.view = {
    ...context.state.view,
    surface: { active: 'albums' },
    selected_artist: '',
    visible_library_categories: ['main_library'],
    loaded_library_categories: ['main_library'],
  };
  context.state.gallery.mainState = context.createGalleryMainState({
    sources: { main_library: true, new_arrivals: false, hoard: false },
  });
  context.state.gallery.sourceTotalsRevision = 0;
  context.state.gallery.sourceTotalsByScope = {
    'main_library|new_arrivals': { artistCount: 1, albumCount: 1 },
  };

  context.transitionGalleryMain({ type: 'toggle-source', source: 'new_arrivals' });

  assert.equal(calls.buildApiUrlOptions.at(-1).omitSidebar, false);
  assert.equal(calls.buildApiUrlOptions.at(-1).rootSidebar, false, 'the root gallery response carries its own tree');
  assert.equal(calls.fetchAndRender.at(-1).runtimeOptions.preserveSidebarState, false);
});

test('a source change on an artist page asks for the scoped tree and keeps the gallery on that artist', async () => {
  const { context, calls } = createContext({
    useProductionBuildApiUrl: true,
    currentUrl: 'http://localhost/?surface=albums&artist=Echo%20Harbor',
  });
  const runtimeRoot = path.dirname(helperPath);
  vm.runInContext(fs.readFileSync(path.join(runtimeRoot, 'gallery-main-interactions.js'), 'utf8'), context);
  context.state.view = {
    ...context.state.view,
    surface: { active: 'albums' },
    selected_artist: 'Echo Harbor',
    visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
  };
  context.state.gallery.mainState = context.createGalleryMainState({
    sources: { main_library: true, new_arrivals: true, hoard: true },
  });
  // The Sources switch reads the current source totals first, then refreshes the artist page.
  const totalsRequests = [];
  const scopes = ['', 'hoard', 'hoard|main_library', 'hoard|main_library|new_arrivals',
    'hoard|new_arrivals', 'main_library', 'main_library|new_arrivals', 'new_arrivals'];
  context.fetch = async (url) => {
    totalsRequests.push({ url, hydrationRequestsBefore: calls.buildApiUrlOptions.length });
    return { ok: true, json: async () => ({
      inventory_mutation_revision: 0,
      source_totals_by_scope: Object.fromEntries(scopes.map(scope => [scope, { artist_count: 1, album_count: 1 }])),
    }) };
  };

  await context.transitionGalleryMain({ type: 'toggle-source', source: 'main_library' });

  assert.deepEqual(totalsRequests, [{ url: '/home-data?source_totals=1', hydrationRequestsBefore: 0 }]);
  assert.equal(calls.buildApiUrlOptions.length, 1);
  assert.equal(calls.buildApiUrlOptions.at(-1).rootSidebar, true);
  const url = new URL(calls.fetchAndRender.at(-1).url, 'http://localhost');
  assert.equal(url.searchParams.get('artist'), 'Echo Harbor');
  assert.equal(url.searchParams.get('root_sidebar'), '1');
  assert.deepEqual(url.searchParams.getAll('category'), ['new_arrivals', 'hoard']);
  const options = calls.fetchAndRender.at(-1).runtimeOptions;
  assert.equal(options.preserveSidebarState, false);
  assert.equal(options.revealSidebarSelection, true);
  assert.equal(options.fallbackToAllArtistsWhenSelectionMissing, undefined, 'the gallery stays on the artist');
});


for (const [loadedSource, expectsLoader] of [['new_arrivals', false], ['main_library', true]]) {
  test(`switching to New Arrivals ${expectsLoader ? 'shows the shared loader when no loaded album remains' : 'keeps loaded New Arrivals albums visible'}`, () => {
    const { context, calls } = createContext({
      useProductionBuildApiUrl: true,
      currentUrl: 'http://localhost/albums',
    });
    vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'gallery-main-interactions.js'), 'utf8'), context);
    const categories = ['main_library', 'new_arrivals', 'hoard'];
    context.state.view = {
      ...context.state.view,
      surface: { active: 'albums' },
      visible_library_categories: categories,
      loaded_library_categories: categories,
      artist_groups: [{ artist: 'Loaded artist', albums: [{ key: 'loaded', library_root_category: loadedSource }] }],
    };
    context.state.gallery.mainState = context.createGalleryMainState({
      sources: { main_library: false, new_arrivals: true, hoard: true },
    });
    context.state.gallery.sourceTotalsRevision = 0;
    context.state.gallery.sourceTotalsByScope = {
      new_arrivals: { artistCount: 1, albumCount: 1 },
    };

    context.transitionGalleryMain({ type: 'toggle-source', source: 'hoard' });

    const options = calls.fetchAndRender.at(-1).runtimeOptions;
    assert.equal(options.showViewTransition, expectsLoader);
    assert.equal(options.transitionDetail, 'Loading the selected sources...');
    assert.equal(options.keepGalleryBar, true);
  });
}

for (const [mountedCount, loadedCategories, sidebarCategories = ['main_library', 'new_arrivals', 'hoard']] of [[10, ['main_library', 'new_arrivals', 'hoard']], [9, ['main_library', 'new_arrivals', 'hoard']], [10, ['main_library']], [10, ['main_library', 'new_arrivals', 'hoard'], ['main_library']]]) {
  test(`manual family clear validates captured full-tree completeness and source scope (${mountedCount}/10, ${loadedCategories.length} sources, ${sidebarCategories.length} sidebar sources)`, () => {
    const { context, calls } = createContext({ searchInputValue: '' });
    const categories = ['main_library', 'new_arrivals', 'hoard'];
    const primaryGroups = [{ artist: 'Family Member', albums: Array.from({ length: mountedCount }, (_, index) => ({ key: `member-${index}` })) }];
    const familyGroups = [{ artist: 'Original Primary', albums: [{ key: 'original' }] }];
    context.state.gallery.mainState = context.createGalleryMainState({ sources: { main_library: true, new_arrivals: true, hoard: true } });
    context.state.view = {
      surface: { active: 'albums' }, query: 'Original Primary', selected_artist: 'Family Member',
      all_artists_active: false, gallery_scope: 'all', visible_library_categories: categories,
      loaded_library_categories: loadedCategories, non_album_library_categories: loadedCategories,
      related_filter_artists: [], primary_filter_active: false,
      search_context: { selected_artist: 'Family Member', selected_artist_source: 'requested_artist' },
      primary_artist_groups: primaryGroups, family_artist_groups: familyGroups,
      artist_groups: [...primaryGroups, ...familyGroups], related_artists: ['Original Primary'],
      artists_sidebar: [{ artist: 'Original Primary', count: 1 }, { artist: 'Family Member', count: mountedCount }],
    };
    context.state.ui.preSearchView = {
      selected_artist: 'Original Primary', related_filter_artists: [], primary_filter_active: false,
      sidebar_library_categories: sidebarCategories,
      artists_sidebar: [{ artist: 'Original Primary', count: 1 }, { artist: 'Family Member', count: 10 }],
      show_all_artists_sidebar_link: true, artist_count: 2,
    };
    context.state.ui.preSearchViewOrigin = 'interactive';
    context.commitGallerySearchQuery('');
    if (mountedCount === 10 && loadedCategories.length === 3 && sidebarCategories.length === 3) {
      assert.deepEqual(calls.fetchAndRender, []);
      assert.equal(context.state.view.primary_artist_groups, primaryGroups);
      assert.equal(context.state.view.family_artist_groups, familyGroups);
      assert.equal(context.state.view.selected_artist, 'Family Member');
      assert.equal(context.state.view.query, '');
    } else {
      assert.equal(calls.fetchAndRender.length, 1);
    }
  });
}

test('nonempty mobile search keeps Artists closed, marks results available and keeps its tree until results pick one', () => {
  const { context, calls } = createContext({ searchInputValue: 'Devin' });
  const button = { attributes: {}, setAttribute(name, value) { this.attributes[name] = value; } };
  const originalGetElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = id => id === 'mobile-library-button' ? button : originalGetElementById(id);
  context.usesMobilePageLayout = () => true;
  context.state.ui.libraryNavigationMode = 'custom-collections';
  const navigationModes = [];
  context.setLibraryNavigationMode = mode => {
    navigationModes.push(mode);
    context.state.ui.libraryNavigationMode = mode;
  };
  context.openArtistsDrawer = () => { throw new Error('Search must not open Artists automatically'); };
  context.handleGalleryBootstrapSearchSubmit({ preventDefault() {} });
  // Owner 2026-11-18: the best match may be a collection, so submitting does not switch to Artists.
  assert.deepEqual(navigationModes, []);
  assert.equal(context.state.ui.libraryNavigationMode, 'custom-collections');
  assert.equal(button.attributes['data-search-results'], 'true');
  assert.equal(button.attributes['aria-description'], 'Search results available in Artists');
  assert.equal(calls.buildApiUrl[0].query, 'Devin');
});

test('empty submitted search restores the gallery without opening the mobile Artists drawer', () => {
  const { context } = createContext({ searchInputValue: '   ' });
  context.usesMobilePageLayout = () => true;
  context.openArtistsDrawer = () => { throw new Error('Empty search must not open Artists'); };
  context.handleGalleryBootstrapSearchSubmit({ preventDefault() {} });
});

test('search reveal keeps the tree mode and expands only a folded desktop tree', () => {
  const { context } = createContext();
  let folded = true;
  let toggles = 0;
  const navigationModes = [];
  context.state.ui.libraryNavigationMode = 'custom-collections';
  context.setLibraryNavigationMode = mode => {
    navigationModes.push(mode);
    context.state.ui.libraryNavigationMode = mode;
  };
  context.usesMobilePageLayout = () => false;
  context.document.getElementById = id => id === 'app-shell' ? { classList: { contains: name => name === 'is-artist-tree-folded' && folded } } : null;
  const toggleOptions = [];
  context.toggleArtistTreeFold = (options) => { toggles += 1; toggleOptions.push(options); folded = false; };
  context.revealArtistTreeForSearch();
  context.revealArtistTreeForSearch();
  assert.equal(toggles, 1);
  // Owner 2026-11-15: results must not render before the panel finishes opening.
  assert.deepEqual(JSON.parse(JSON.stringify(toggleOptions)), [{ instant: true }]);
  assert.deepEqual(navigationModes, []);
  assert.equal(context.state.ui.libraryNavigationMode, 'custom-collections');
});


for (const query of ['Devin', '']) {
  test(`mobile search submission closes an already open Artists drawer (${query || 'empty'})`, () => {
    const { context } = createContext({ searchInputValue: query });
    context.usesMobilePageLayout = () => true;
    context.state.ui.artistsDrawerOpen = true;
    context.document.querySelector = () => null;
    const closes = [];
    context.closeArtistsDrawer = options => {
      closes.push(options.restoreFocus);
      context.state.ui.artistsDrawerOpen = false;
    };
    context.handleGalleryBootstrapSearchSubmit({ preventDefault() {} });
    assert.deepEqual(closes, [false]);
    assert.equal(context.state.ui.artistsDrawerOpen, false);
  });
}

test('clearing a search keeps the selected artist and shows all artists in the tree again', () => {
  // Owner 2026-11-16: after clearing "alien: complete" the gallery kept Jerry Goldsmith (correct) but the tree
  // stayed at one artist: "you should KEEP the selected artist. But the tree itself should show ALL ARTISTS".
  const { context } = createContext();
  const full = [{ artist: '10cc', count: 5 }, { artist: 'Jerry Goldsmith', count: 17 }, { artist: 'Rhapsody', count: 1 }];
  context.state.view.query = 'alien: complete';
  context.state.view.selected_artist = 'Jerry Goldsmith';
  context.state.view.artists_sidebar = [{ artist: 'Jerry Goldsmith', count: 1 }];
  context.state.ui.preSearchView = { artists_sidebar: full, selected_artist: '' };
  context.buildClearedSearchView = () => ({ ...context.state.view, query: '', selected_artist: 'Jerry Goldsmith', surface: { active: 'albums' } });
  context.withActiveGallerySources = (view) => view;
  context.readReusableRootBrowseViewForClearedSearch = () => null;
  context.isMountedSelectedGalleryComplete = () => false;
  context.tryRestoreClearedSearchView = () => false;
  const fetched = [];
  context.fetchAndRender = (url) => fetched.push(String(url));
  let sidebarRenders = 0;
  context.renderSidebar = () => { sidebarRenders += 1; };

  context.commitGallerySearchQuery('');

  assert.equal(fetched.length, 1);
  assert.equal(context.state.view.artists_sidebar.length, 3, 'the full tree is back');
  assert.ok(sidebarRenders >= 1);
});

// A tree frozen so that any write throws: the saved Artist Tree is shared, never copied, so nothing may change it.
function frozenArtistTree(entries) {
  const refuse = () => { throw new TypeError('the saved Artist Tree is read-only'); };
  const guard = (value) => new Proxy(Object.freeze(value), { set: refuse, defineProperty: refuse, deleteProperty: refuse });
  return guard(entries.map((entry) => guard({ ...entry })));
}

test('a search keeps the Artist Tree it saved by reference and restores it without changing it', () => {
  // SEARCH-SCAN-001P: each search copied the whole tree (6,344 artists) twice, and the garbage collection
  // that followed ran inside the artist search's long task.
  const { context } = createContext();
  const entries = [{ artist: '10cc', count: 5 }, { artist: 'Jerry Goldsmith', count: 17 }, { artist: 'Rhapsody', count: 1 }];
  const tree = frozenArtistTree(entries);
  context.state.view.query = '';
  context.state.view.selected_artist = '';
  context.state.view.artists_sidebar = tree;

  context.commitGallerySearchQuery('alien');

  assert.equal(context.state.ui.preSearchView.artists_sidebar, tree, 'the search saves the tree itself');

  context.state.view.query = 'alien';
  context.state.view.selected_artist = 'Ennio Morricone';
  const searchMatch = { artist: 'Ennio Morricone', count: 1 };
  context.state.view.artists_sidebar = [searchMatch];
  context.buildClearedSearchView = () => ({ ...context.state.view, query: '', selected_artist: 'Ennio Morricone', surface: { active: 'albums' } });
  context.withActiveGallerySources = (view) => view;
  context.readReusableRootBrowseViewForClearedSearch = () => null;
  context.isMountedSelectedGalleryComplete = () => false;
  context.tryRestoreClearedSearchView = () => false;
  context.fetchAndRender = () => {};
  context.renderSidebar = () => {};

  context.commitGallerySearchQuery('');

  const restored = context.state.view.artists_sidebar;
  assert.equal(restored[0], searchMatch, 'an artist outside the saved tree stays selected at its top');
  assert.ok(restored.slice(1).every((entry, index) => entry === tree[index]), 'the restored rows are the saved rows');
  assert.equal(context.buildRestoredSearchSidebar(tree, ''), tree);
  assert.equal(context.buildRestoredSearchSidebar(tree, 'Rhapsody'), tree);
  assert.deepEqual(JSON.parse(JSON.stringify(tree)), entries, 'the saved tree is unchanged');
});

test('a new search leaves an open Loose Tracks page for the artist tree (owner: never sits on old matches)', () => {
  const { context } = createContext({ fetchAndRenderResult: Promise.resolve(true) });
  const page = { hidden: false };
  const originalGet = context.document.getElementById;
  context.document.getElementById = (id) => (id === 'non-album-modal' ? page : originalGet(id));
  let closed = 0;
  context.closeNonAlbumModal = () => { closed += 1; page.hidden = true; };
  context.state.view.query = 'Anything Goes';
  context.commitGallerySearchQuery('Devin');
  assert.equal(closed, 1, 'a different query closes Loose Tracks');
  page.hidden = false;
  context.state.view.query = 'Devin';
  context.commitGallerySearchQuery('Devin');
  assert.equal(closed, 1, 'resubmitting the same query keeps the page the user opened');
});

// Request-capture contracts (tests/ci/bounded-interactions.json): gallery links, similar-artist
// chips and history steps run through the real fetchAndRender and view URL helpers; each action
// requests its own endpoint once, and Home always requests /home-data.
const { assertRequestOwnership, countedCollection, createInteractionCounter } = require('../helpers/bounded-interaction-counter');
const { createGalleryRefreshContext, useRealViewUrls } = require('../helpers/gallery-refresh-context');
const {
  createRequestCapture, jsonResponse, measureInteractionContract,
} = require('../helpers/request-capture');

function capturedGalleryHandlers(respond = () => ({ artist_groups: [], payload_tier: 'full' })) {
  const { context } = createGalleryRefreshContext();
  useRealViewUrls(context);
  context.state.gallery = {};
  vm.runInContext(helperSource, context, { filename: helperPath });
  Object.assign(context, {
    hideVersionContextMenu() {},
    overlayClickStartedOnOverlay: () => false,
    applyLocalRelatedArtistFilter: () => false,
  });
  const capture = createRequestCapture(url => jsonResponse(respond(url)));
  context.fetch = capture.fetch;
  return { context, capture };
}

const settleGallery = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise(setImmediate); };
const galleryRequestShape = (url) => {
  const parsed = new URL(url, 'http://localhost');
  return [parsed.pathname, ...['artist', 'q', 'related_artist', 'gallery_anchor_artist'].map(name => parsed.searchParams.get(name))];
};
const clickEvent = matches => ({
  target: { closest: selector => matches[selector] || null },
  preventDefault() {},
});

const NAVIGATION_UI_STUBS = ['closeArtistsDrawer'];

// A freshly loaded page already showing `view` at `href`: navigating to that same view must send nothing.
function freshlyLoadedGallery(href, view, respond) {
  const handlers = capturedGalleryHandlers(respond);
  for (const name of NAVIGATION_UI_STUBS) handlers.context[name] ??= () => {};
  handlers.context.deepCloneJson ??= value => JSON.parse(JSON.stringify(value));
  handlers.context.withActiveGallerySources ??= view => view;
  handlers.context.window.location.href = href;
  handlers.context.state.view = {
    ...handlers.context.state.view,
    surface: { active: 'albums' },
    query: '',
    selected_artist: '',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    gallery_page: { has_previous: false },
    ...view,
  };
  return handlers;
}

// The registered cardinalities are artist counts; each click and commit repeats as often as before.
const REPEATED_GALLERY_CLICKS = 50;
const REPEATED_SEARCH_COMMITS = 20;
const ROOT_PAGE_GROUPS = 20;

// The library's artist tree of `artistCount` artists, Broadcast first, and one loaded page of its root gallery,
// every list counted by `counter`. The browse cache hands out a fresh copy of the loaded groups each time. Trees
// and loaded groups are replaced, never edited in place, so the held ones are frozen: holding them by reference
// is safe only while nothing writes into them.
const deepFreeze = value => {
  if (value && typeof value === 'object') Object.values(value).forEach(deepFreeze);
  return Object.freeze(value);
};
function countedRootLibrary(artistCount, counter, { broadcastAlbums = 1 } = {}) {
  const tree = deepFreeze(Array.from({ length: artistCount }, (_, index) => (
    index ? { artist: `Artist ${index}`, count: 1 } : { artist: 'Broadcast', count: broadcastAlbums })));
  const pageArtists = tree.slice(0, ROOT_PAGE_GROUPS).map(({ artist }) => artist);
  const plainPage = () => pageArtists.map(artist => ({ artist, albums: [{ key: `${artist}-album`, name: `${artist} album` }] }));
  const countedTree = countedCollection(tree, counter);
  const countedPage = () => countedCollection(Object.freeze(deepFreeze(plainPage()).map(group => Object.freeze({
    ...group, albums: countedCollection(group.albums, counter),
  }))), counter);
  const rootView = () => ({ ...ROOT_GALLERY, artists_sidebar: countedTree, artist_groups: countedPage() });
  return { tree, countedTree, pageArtists, plainPage, rootView, artistNames: () => tree.map(({ artist }) => artist) };
}

// Owner, 11-18 (PR #107): Back to the gallery from a freshly loaded root gallery reloaded it, because the
// loaded view reports all_artists_active: false although it is exactly the library Home gallery.
async function galleryLinkToViewAlreadyShown() {
  const requests = [];
  const perform = async ({ context, capture }, navigate) => {
    for (let click = 0; click < REPEATED_GALLERY_CLICKS; click += 1) navigate(context);
    await settleGallery();
    requests.push(...capture.urls());
  };
  await perform(freshlyLoadedGallery('http://localhost/albums', {}), context => (
    context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event)));
  const shownArtist = {
    selected_artist: 'Broadcast',
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    primary_artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'broadcast-tender-buttons', name: 'Tender Buttons' }] }],
    payload_tier: 'full',
  };
  await perform(freshlyLoadedGallery('http://localhost/?artist=Broadcast', shownArtist), context => (
    context.handleSidebarArtistSelectionClick(clickEvent({
      '[data-sidebar-artist]': { getAttribute: () => 'Broadcast' },
    }))));
  return { requests };
}

test('a series row leaves the Status page as an artist row does; another link leaves it open', () => {
  const seriesLink = { href: 'http://localhost/albums?series=series-1', matches: selector => selector === '[data-sidebar-series]' };
  const otherLink = { href: 'http://localhost/albums', matches: () => false };
  for (const [name, link, shown, expected] of [
    ['a series row on the Status page', seriesLink, true, 1],
    ['a series row over a gallery', seriesLink, false, 0],
    ['another link on the Status page', otherLink, true, 0],
  ]) {
    const { context } = capturedGalleryHandlers();
    let left = 0;
    context.abandonScanPageForNavigation = () => { left += 1; return true; };
    context.state.ui.scanPageReturnContext = shown ? { view: {} } : null;
    context.state.ui.forceScanPageVisible = false;

    context.handleGalleryBootstrapClick(clickEvent({ 'a[data-nav="1"]': link }));

    assert.equal(left, expected, name);
  }
});

test('request capture: gallery links and similar-artist chips request their own view once per click', async () => {
  const id = 'js:runtime/bootstrap-gallery-event-handlers.js#handleGalleryBootstrapClick';
  await measureInteractionContract(id, {
    alreadyShown: galleryLinkToViewAlreadyShown,
    setup(artistCount) {
      const handlers = capturedGalleryHandlers();
      handlers.context.state.view.artists_sidebar = countedRootLibrary(artistCount, createInteractionCounter()).tree;
      return { ...handlers, repeatedClicks: REPEATED_GALLERY_CLICKS };
    },
    async act({ context, capture, repeatedClicks }) {
      const before = capture.requests.length;
      const clickRepeatedly = async (event) => {
        for (let click = 0; click < repeatedClicks; click += 1) context.handleGalleryBootstrapClick(event);
        await settleGallery();
      };
      await clickRepeatedly(clickEvent({ 'a[data-nav="1"]': { href: 'http://localhost/' } }));
      await clickRepeatedly(clickEvent({ 'a[data-nav="1"]': { href: 'http://localhost/?artist=Broadcast' } }));
      context.state.view = { ...context.state.view, selected_artist: 'Broadcast', related_filter_artists: [] };
      await clickRepeatedly(clickEvent({ '[data-related-artist]': { getAttribute: () => 'Stereolab' } }));
      const urls = capture.urls().slice(before);
      assert.deepEqual(urls.map(galleryRequestShape), [
        ['/home-data', null, null, null, null],
        ['/view-data', 'Broadcast', null, null, null],
        ['/view-data', 'Broadcast', null, 'Stereolab', null],
      ]);
      assertRequestOwnership(urls.slice(0, 1), { allowed: ['/home-data'], forbidden: ['/view-data'] }, 'Home');
      return { requests: urls };
    },
  });
});

// The root gallery as the server sends it, kept by the browse cache.
const ROOT_GALLERY = Object.freeze({
  surface: { active: 'albums' },
  query: '',
  selected_artist: '',
  all_artists_active: true,
  artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
  artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'broadcast-tender-buttons', name: 'Tender Buttons' }] }],
  payload_tier: 'full',
});

// The server answers a search with its results and an unsearched request with the root gallery.
const searchResponse = (url) => {
  const query = new URL(url, 'http://localhost').searchParams.get('q') || '';
  return { ...JSON.parse(JSON.stringify(ROOT_GALLERY)), query };
};

// The root gallery of `artistCount` artists, its tree and loaded groups counted. The server answers a search with
// its results and an unsearched request with the root page, which carries the tree unless asked to omit it.
function searchableRootGallery(artistCount = 1, counter = createInteractionCounter()) {
  const library = countedRootLibrary(artistCount, counter);
  const respond = (url) => {
    const params = new URL(url, 'http://localhost').searchParams;
    if (params.get('q')) return searchResponse(url);
    const { artists_sidebar: _tree, ...rootPage } = JSON.parse(JSON.stringify(ROOT_GALLERY));
    return {
      ...rootPage,
      artist_groups: library.plainPage(),
      ...(params.get('omit_sidebar') === '1' ? {} : { artists_sidebar: library.tree.map(item => ({ ...item })) }),
    };
  };
  const handlers = freshlyLoadedGallery('http://localhost/', library.rootView(), respond);
  handlers.context.getReusableRootBrowseView = library.rootView;
  return { ...handlers, counter, library };
}

// Search input and Enter commit through the scheduler, which owns the already-committed check.
const commitRepeatedly = async ({ context }, query, repeatedCommits = REPEATED_SEARCH_COMMITS) => {
  for (let commit = 0; commit < repeatedCommits; commit += 1) context.scheduleGallerySearchCommit(query, { immediate: true });
  await settleGallery();
};

// The unsearched gallery committing an empty search, and search results committing their own query.
async function searchAlreadyShown(artistCount) {
  const requests = [];
  const unsearched = searchableRootGallery(artistCount);
  await commitRepeatedly(unsearched, '');
  requests.push(...unsearched.capture.urls());
  const searched = freshlyLoadedGallery('http://localhost/?q=broadcast', { ...ROOT_GALLERY, query: 'broadcast' }, searchResponse);
  await commitRepeatedly(searched, 'broadcast');
  requests.push(...searched.capture.urls());
  return { requests };
}

const shownArtistNames = view => Array.from(view.artists_sidebar || [], item => item.artist);
const shownGroupNames = view => Array.from(view.artist_groups || [], group => group.artist);

test('request capture: a committed search requests its results once, and clearing it refreshes the restored gallery once', async () => {
  const id = 'js:runtime/bootstrap-gallery-event-handlers.js#commitGallerySearchQuery';
  await measureInteractionContract(id, {
    alreadyShown: searchAlreadyShown,
    setup: artistCount => searchableRootGallery(artistCount),
    async act(handlers) {
      const { context, counter, library } = handlers;
      const before = handlers.capture.requests.length;
      // The search and its clear hold the library tree and the loaded groups; neither reads every artist.
      const { itemsVisited } = await counter.measure(async () => {
        await commitRepeatedly(handlers, 'broadcast');
        await commitRepeatedly(handlers, '');
      });
      const urls = handlers.capture.urls().slice(before);
      assert.deepEqual(urls.map(galleryRequestShape), [
        ['/view-data', null, 'broadcast', null, null],
        ['/view-data', null, null, null, null],
      ]);
      assert.equal(context.state.view.query, '');
      assert.equal(context.state.view.artists_sidebar, library.countedTree, 'the cleared search shows the held tree itself');
      assert.deepEqual(shownArtistNames(context.state.view), library.artistNames(), 'the library tree, unchanged');
      assert.deepEqual(shownGroupNames(context.state.view), library.pageArtists, 'and the root gallery it left');
      return { requests: urls, metrics: { itemsVisited } };
    },
  });
});

test('request capture: clearing a search on its artist page shows the held library tree without requesting it', async () => {
  const id = 'js:runtime/bootstrap-gallery-event-handlers.js#commitGallerySearchQuery';
  const broadcastGroup = () => ({ artist: 'Broadcast', albums: [{ key: 'broadcast-tender-buttons', name: 'Tender Buttons' }] });
  await measureInteractionContract(id, {
    alreadyShown: searchAlreadyShown,
    setup(artistCount) {
      const counter = createInteractionCounter();
      // The library lists two Broadcast albums; the search shows one, so its gallery on screen is not complete.
      const library = countedRootLibrary(artistCount, counter, { broadcastAlbums: 2 });
      const respond = (url) => {
        const params = new URL(url, 'http://localhost').searchParams;
        if (!params.get('q')) {
          return { ...JSON.parse(JSON.stringify(ROOT_GALLERY)), artists_sidebar: library.tree.map(item => ({ ...item })), artist_groups: library.plainPage() };
        }
        return {
          surface: { active: 'albums' }, query: params.get('q'), selected_artist: 'Broadcast', all_artists_active: false,
          artists_sidebar: [{ artist: 'Broadcast', count: 2 }], primary_artist_groups: [broadcastGroup()],
          family_artist_groups: [], artist_groups: [broadcastGroup()], related_artists: [], payload_tier: 'full',
          search_context: { committed_query: params.get('q'), selected_artist_source: 'auto_top_match' },
        };
      };
      const handlers = freshlyLoadedGallery('http://localhost/', library.rootView(), respond);
      handlers.context.getReusableRootBrowseView = library.rootView;
      return { ...handlers, counter, library };
    },
    async act(handlers) {
      const { context, counter, library } = handlers;
      const before = handlers.capture.requests.length;
      const { itemsVisited } = await counter.measure(async () => {
        await commitRepeatedly(handlers, 'broadcast');
        // Desktop: emptying the field and clicking outside it keeps the artist on screen.
        for (let clear = 0; clear < REPEATED_SEARCH_COMMITS; clear += 1) context.commitGallerySearchQuery('', { preserveSelectedGallery: true });
        await settleGallery();
      });
      const urls = handlers.capture.urls().slice(before);
      assert.deepEqual(urls.map(galleryRequestShape), [['/view-data', null, 'broadcast', null, null]],
        'the library tree from before the search is held, so the clear asks for no tree');
      assert.equal(context.state.view.query, '');
      assert.equal(context.state.view.selected_artist, 'Broadcast');
      assert.deepEqual(shownArtistNames(context.state.view), library.artistNames(), 'the cleared search shows the library tree');
      assert.deepEqual(shownGroupNames(context.state.view), ['Broadcast'], 'and keeps the artist gallery on screen');
      return { requests: urls, metrics: { itemsVisited } };
    },
  });
});

test('request capture: a phone Home tap holding the library tree asks Home only for what it lacks', async () => {
  const id = 'js:runtime/bootstrap-gallery-event-handlers.js#handleGalleryBootstrapClick';
  await measureInteractionContract(id, {
    alreadyShown: galleryLinkToViewAlreadyShown,
    setup(artistCount) {
      const library = countedRootLibrary(artistCount, createInteractionCounter());
      // Home's answer carries the tree unless asked to omit it.
      const respond = url => ({
        surface: { active: 'home' }, query: '', selected_artist: '', all_artists_active: false,
        artist_groups: [], primary_artist_groups: [], family_artist_groups: [], artist_count: artistCount, payload_tier: 'full',
        ...(new URL(url, 'http://localhost').searchParams.get('omit_sidebar') === '1'
          ? {} : { artists_sidebar: library.tree.map(item => ({ ...item })) }),
      });
      const handlers = freshlyLoadedGallery('http://localhost/', library.rootView(), respond);
      handlers.context.getReusableRootBrowseView = library.rootView;
      handlers.context.usesMobilePageLayout = () => true;
      return { ...handlers, library };
    },
    async act({ context, capture, library }) {
      const before = capture.requests.length;
      for (let tap = 0; tap < REPEATED_GALLERY_CLICKS; tap += 1) {
        context.handleGalleryBootstrapClick(createAllArtistsEvent({ libraryHome: true }).event);
      }
      await settleGallery();
      const urls = capture.urls().slice(before);
      assert.deepEqual(urls, ['/home-data?omit_sidebar=1'], 'Home reuses the tree it already shows');
      assert.equal(context.state.view.surface.active, 'home');
      assert.deepEqual(shownArtistNames(context.state.view), library.artistNames(), 'Home shows the library tree');
      return { requests: urls };
    },
  });
});

test('request capture: history steps request the restored view once, Home through /home-data on a phone and the root gallery wider', async () => {
  const id = 'js:runtime/bootstrap-gallery-event-handlers.js#handleGalleryBootstrapPopState';
  await measureInteractionContract(id, {
    // A history step that lands on the address the freshly loaded page already shows.
    async alreadyShown(repeatedSteps) {
      const requests = [];
      const stepInPlace = async (href, view) => {
        const { context, capture } = freshlyLoadedGallery(href, { gallery_scope: 'all', ...view });
        // The duplicate entry holds the address the app recorded for the shown view.
        context.window.location.href = new URL(context.buildUrl(context.state.view), 'http://localhost').href;
        for (let repeat = 0; repeat < repeatedSteps; repeat += 1) context.handleGalleryBootstrapPopState();
        await settleGallery();
        requests.push(...capture.urls());
      };
      await stepInPlace('http://localhost/?artist=Broadcast', {
        selected_artist: 'Broadcast',
        artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
        primary_artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'broadcast-tender-buttons', name: 'Tender Buttons' }] }],
        payload_tier: 'full',
      });
      await stepInPlace('http://localhost/?q=broadcast', { ...ROOT_GALLERY, query: 'broadcast' });
      return { requests };
    },
    // Steps start from an artist page, so each lands on a view other than the one shown.
    setup: repeatedSteps => ({ ...freshlyLoadedGallery('http://localhost/?artist=Stereolab', { selected_artist: 'Stereolab' }), repeatedSteps }),
    async act({ context, capture, repeatedSteps }) {
      const before = capture.requests.length;
      const step = async (href, options) => {
        context.window.location.href = href;
        for (let repeat = 0; repeat < repeatedSteps; repeat += 1) context.handleGalleryBootstrapPopState(options);
        await settleGallery();
      };
      context.usesMobilePageLayout = () => true;
      await step('http://localhost/');
      context.usesMobilePageLayout = () => false;
      await step('http://localhost/?q=broadcast');
      await step('http://localhost/', { parentViewUrl: 'http://localhost/?surface=albums', galleryAnchorArtist: 'Broadcast' });
      const urls = capture.urls().slice(before);
      assert.deepEqual(urls.map(galleryRequestShape), [
        ['/home-data', null, null, null, null],
        ['/view-data', null, 'broadcast', null, null],
        ['/view-data', null, null, null, 'Broadcast'],
      ]);
      assertRequestOwnership(urls.slice(0, 1), { allowed: ['/home-data'], forbidden: ['/view-data'] }, 'Home');
      return { requests: urls };
    },
  });
});

// The gallery with every source loaded: its own source totals answer /home-data?source_totals=1.
const SOURCE_TOTAL_SCOPES = [
  '', 'hoard', 'hoard|main_library', 'hoard|main_library|new_arrivals',
  'hoard|new_arrivals', 'main_library', 'main_library|new_arrivals', 'new_arrivals',
];
function sourcesGallery(albums) {
  const categories = ['main_library', 'new_arrivals', 'hoard'];
  const groups = [{
    artist: 'Broadcast',
    albums: Array.from({ length: albums }, (_, index) => ({ key: `broadcast-${index}`, library_root_category: categories[index % 3] })),
  }];
  const respond = url => (new URL(url, 'http://localhost').searchParams.get('source_totals') === '1'
    ? { inventory_mutation_revision: 0,
      source_totals_by_scope: Object.fromEntries(SOURCE_TOTAL_SCOPES.map(key => [key, { artist_count: 1, album_count: albums }])) }
    : { ...JSON.parse(JSON.stringify(ROOT_GALLERY)), artist_groups: groups });
  const handlers = freshlyLoadedGallery('http://localhost/', {
    ...ROOT_GALLERY, artist_groups: groups, visible_library_categories: categories, loaded_library_categories: categories,
    inventory_mutation_revision: 0,
  }, respond);
  const { context } = handlers;
  vm.runInContext(fs.readFileSync(galleryAlbumTypesPath, 'utf8'), context, { filename: galleryAlbumTypesPath });
  vm.runInContext(galleryMainStateHelperSource, context, { filename: galleryMainStateHelperPath });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'gallery-main-interactions.js'), 'utf8'), context);
  context.state.gallery.mainState = context.createGalleryMainState({});
  Object.assign(context, { persistCurrentGalleryDisplayPreferences() {}, renderArtistGroups() {} });
  const pushed = [];
  context.window.history = {
    state: null,
    pushState(_state, _title, href) { pushed.push(href); context.window.location.href = href; },
  };
  return { ...handlers, pushed };
}

test('request capture: a Sources toggle writes the address and reloads its sources once; controls set to the shown view send nothing', async () => {
  const id = 'js:runtime/gallery-main-interactions.js#transitionGalleryMain';
  await measureInteractionContract(id, {
    // A Sources toggle always changes the selection, so the gallery controls that can name the view
    // already shown are the view picker and Split albums: picked again from a fresh page they load nothing.
    async alreadyShown(albums) {
      const { context, capture, pushed } = sourcesGallery(albums);
      const { view, splitAlbums } = context.state.gallery.mainState;
      for (let repeat = 0; repeat < 2; repeat += 1) {
        context.transitionGalleryMain({ type: 'set-view', view });
        context.transitionGalleryMain({ type: 'set-split-albums', mode: splitAlbums });
      }
      await settleGallery();
      assert.deepEqual(pushed, [], 'the shown view keeps its address');
      return { requests: capture.urls() };
    },
    setup: albums => sourcesGallery(albums),
    async act({ context, capture, pushed }) {
      const before = capture.requests.length;
      const pushedBefore = pushed.length;
      await context.transitionGalleryMain({ type: 'toggle-source', source: 'hoard' });
      await settleGallery();
      await context.transitionGalleryMain({ type: 'toggle-source', source: 'hoard' });
      await settleGallery();
      assert.deepEqual(pushed.slice(pushedBefore).map(href => new URL(href).searchParams.getAll('category')), [
        ['main_library', 'new_arrivals'],
        ['main_library', 'new_arrivals', 'hoard'],
      ]);
      const urls = capture.urls().slice(before);
      const sourceLoads = urls.map(url => new URL(url, 'http://localhost')).filter(url => url.pathname === '/view-data');
      assert.deepEqual(sourceLoads.map(url => url.searchParams.getAll('category')), [
        ['main_library', 'new_arrivals'],
        ['main_library', 'new_arrivals', 'hoard'],
      ]);
      return { requests: urls };
    },
  });
});

// Owner HISTORY-01 (2026-12-05): on a wider screen the root address is the library gallery, as when it is loaded.
// Its Home answer carries no albums, so Back to it showed an empty gallery.
test('Back to the root address on a wide screen loads the library gallery, not Home', async () => {
  const { context, capture } = freshlyLoadedGallery('http://localhost/?artist=Stereolab', { selected_artist: 'Stereolab' });
  context.usesMobilePageLayout = () => false;
  const before = capture.requests.length;

  context.window.location.href = 'http://localhost/';
  context.handleGalleryBootstrapPopState();
  await settleGallery();

  const urls = capture.urls().slice(before).map(url => new URL(url, 'http://localhost'));
  assert.deepEqual(urls.map(url => [url.pathname, url.searchParams.get('surface'), url.searchParams.get('artist')]),
    [['/view-data', 'albums', null]]);
});

test('Back from a search shows the address it reaches without the search at once, before its view loads', async () => {
  const { context } = freshlyLoadedGallery('http://localhost/?q=neal+morse', { ...ROOT_GALLERY, query: 'neal morse' });
  const input = context.document.getElementById('search-input');
  input.value = 'neal morse';

  context.window.location.href = 'http://localhost/';
  context.handleGalleryBootstrapPopState();

  assert.equal(input.value, '', 'cleared with the step, not when Home has loaded');
  assert.equal(context.state.ui.searchDraftQuery, '');
  context.window.location.href = 'http://localhost/?q=broadcast';
  context.handleGalleryBootstrapPopState();
  assert.equal(input.value, 'broadcast');
  await settleGallery();
});

// Gallery handlers with `artistCount` counted loaded artist groups. Timers run
// only when fired; requests and cover resumes are counted.
function countedGalleryHandlers(artistCount, options = {}) {
  const { countedCollection, createInteractionCounter } = require('../helpers/bounded-interaction-counter');
  const counter = createInteractionCounter();
  const fixture = createContext(options);
  const { context, calls } = fixture;
  const groups = Array.from({ length: artistCount }, (_, index) => ({ artist: `Artist ${index}`, albums: [{ key: `album-${index}` }] }));
  context.state.view = {
    ...context.state.view,
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: countedCollection(groups, counter),
  };
  const timers = [];
  context.scheduleBrowserTimeout = (callback) => { counter.count('timers'); timers.push(callback); return timers.length; };
  const fetchAndRender = context.fetchAndRender;
  context.fetchAndRender = (...args) => { counter.count('requests'); return fetchAndRender(...args); };
  const fireNext = async () => {
    timers.shift()();
    await settleGallery();
  };
  return { ...fixture, calls, counter, fireNext, timers };
}

async function measureConstantGalleryTick(id, tick) {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const { small, large } = await measureScalePair({
    id,
    small: 20,
    large: 14000,
    run: tick,
    budgets: { requests: 0, itemsVisited: 0, timers: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
}

test('BI cached selected-artist reconcile waits for the track modal with constant work', async () => {
  const galleries = [];
  const { small, large } = await measureInteractionContract('js:runtime/bootstrap-gallery-event-handlers.js#reconcile', {
    async setup(artistCount) {
      const gallery = countedGalleryHandlers(artistCount, { trackModalHidden: false });
      gallery.context.scheduleCachedSelectedArtistReconcile({ ...gallery.context.state.view });
      await gallery.fireNext();
      assert.equal(gallery.timers.length, 1, 'an open track modal defers the reconcile');
      galleries.push(gallery);
      return gallery;
    },
    // One deferred tick while the track modal stays open.
    async act({ calls, counter, fireNext, timers }) {
      const before = calls.fetchAndRender.length;
      const metrics = await counter.measure(fireNext);
      assert.equal(timers.length, 1);
      return { requests: calls.fetchAndRender.slice(before).map(([url]) => url), metrics };
    },
  });
  assert.deepEqual(large, small);
  for (const { calls, context, fireNext } of galleries) {
    context.document.getElementById('track-modal').hidden = true;
    await fireNext();
    assert.equal(calls.fetchAndRender.length, 1, 'the closed modal lets the reconcile request once');
  }
});

test('BI sidebar artist cover resume waits for the pending view request with constant work', async () => {
  await measureConstantGalleryTick('js:runtime/bootstrap-gallery-event-handlers.js#resume', async (artistCount) => {
    const { calls, context, counter, fireNext, timers } = countedGalleryHandlers(artistCount);
    const resume = context.beginSidebarArtistCoverLoadSuspension();
    context.state.ui.pendingViewRequest = { url: '/view-data?artist=Broadcast' };
    resume(false);
    const counts = await counter.measure(fireNext);
    assert.equal(timers.length, 1, 'a pending view request keeps the covers suspended');
    assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, []);
    context.state.ui.pendingViewRequest = null;
    await fireNext();
    assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
    return counts;
  });
});

test('BI all-artists cover resume waits for the pending view request with constant work', async () => {
  await measureConstantGalleryTick('js:runtime/bootstrap-gallery-event-handlers.js#resumeCoverLoads', async (artistCount) => {
    const { calls, context, counter, fireNext, timers } = countedGalleryHandlers(artistCount, { fetchAndRenderResult: false });
    context.handleGalleryBootstrapClick(createAllArtistsEvent().event);
    context.state.ui.pendingViewRequest = { url: '/view-data?gallery_scope=all' };
    await settleGallery();
    assert.equal(timers.length, 1, 'a superseded request defers the cover resume');
    const counts = await counter.measure(fireNext);
    assert.equal(timers.length, 1);
    assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, []);
    context.state.ui.pendingViewRequest = null;
    await fireNext();
    assert.deepEqual(calls.resumeSelectedArtistCoverLoadsAfterUserAction, [9]);
    return counts;
  });
});

test('reselecting the artist shown keeps its gallery only when that gallery is what is mounted (FTC-ALBUM-DETAILS-023)', () => {
  // After Album Details closed, the view state named the artist while an all-artists copy stayed on screen with
  // its transition pending; reselecting the artist reused the mounted (wrong) gallery and read nothing.
  const { context, calls } = createContext();
  const albums = ['Real Album', 'Real Album Deluxe', 'Mixed', 'Orphan', 'Unrelated Album']
    .map((name, index) => ({ key: `owner::${index}`, name, album_artist: 'Owner' }));
  context.state.view = {
    ...context.state.view, selected_artist: 'Owner', related_filter_artists: [], primary_filter_active: false,
    primary_artist_groups: [{ artist: 'Owner', albums }], family_artist_groups: [], related_artists: [],
    artist_groups: [{ artist: 'Owner', albums }], artists_sidebar: [{ artist: 'Owner', count: 5 }], payload_tier: 'full',
  };
  context.state.gallery.sidebarArtistsOverride = [{ artist: 'Owner', count: 5 }];
  let mounted = ['!!!', 'Agents Of Mercy'];
  const gallery = { querySelectorAll: (selector) => (selector === '.artist-section .artist-name'
    ? mounted.map((textContent) => ({ textContent })) : []) };
  const getElementById = context.document.getElementById;
  context.document.getElementById = (id) => (id === 'artist-groups' ? gallery : getElementById(id));

  assert.equal(context.buildOptimisticSidebarArtistSelectionGroups('Owner').skipFetch, false,
    'another artist is mounted: the gallery is read again');
  context.handleSidebarArtistSelectionClick(createSidebarArtistEvent('Owner').event);
  assert.equal(calls.fetchAndRender.length, 1, 'reselecting reloads the artist gallery');
  assert.equal(calls.fetchAndRender[0].runtimeOptions.pushViewNow.selected_artist, 'Owner');

  mounted = ['Owner'];
  context.state.ui.pendingViewTransition = true;
  assert.equal(context.buildOptimisticSidebarArtistSelectionGroups('Owner').skipFetch, false,
    'a pending transition means the mounted gallery is not the view yet');
  context.state.ui.pendingViewTransition = false;
  assert.equal(context.buildOptimisticSidebarArtistSelectionGroups('Owner').skipFetch, true,
    "the artist's own gallery on screen is kept (owner, 11-18: no reload of the view on screen)");
});

test('the library Artists tree request is a root sidebar request the server accepts, even from All Artists', () => {
  const { context, calls } = createContext({ useProductionBuildApiUrl: true });

  context.fetchLibraryArtistTree({
    ...context.state.view,
    surface_request: 'albums',
    selected_artist: 'Owner',
    all_artists_active: true,
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'hoard', 'new_arrivals'],
  }, false);

  const url = new URL(calls.fetchAndRender.at(-1).url, 'http://localhost');
  assert.equal(url.pathname, '/view-data');
  assert.equal(url.searchParams.get('payload_tier'), 'sidebar');
  // The server's root sidebar contract (_is_postgres_root_sidebar_request) answers 400 for any other parameter.
  const allowed = new Set(['surface', 'payload_tier', 'gallery_offset', 'gallery_scope', 'gallery_display',
    'gallery_display_mode', 'gallery_scale_percent', 'category']);
  assert.deepEqual([...url.searchParams.keys()].filter(key => !allowed.has(key)), []);
  assert.deepEqual(url.searchParams.getAll('category'), ['main_library', 'hoard', 'new_arrivals']);
});

// FTC-SEARCH-NAV-003A: the root tree is held a window at a time, so an exact artist search outside the held
// rows reads the window around that name (loadSidebarArtistWindow, stubbed here) and checks its rows itself.
function createWindowedExactSearch(searchInputValue, heldRows, { override = null } = {}) {
  const { context, calls } = createContext({ searchInputValue, fetchAndRenderResult: new Promise(() => {}) });
  const selection = createImmediateSidebarArtistEvent(override || heldRows, 'unused');
  const getElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = id => (id === 'sidebar-list' ? selection.sidebarList : getElementById(id));
  context.document.querySelectorAll = () => [];
  context.state.view = {
    ...context.state.view, query: '', selected_artist: '', artists_sidebar: heldRows, artists_sidebar_start: 0,
    artist_count: 6344,
  };
  const windowReads = [];
  context.loadSidebarArtistWindow = async (from, to, options) => { windowReads.push({ from, to, ...options }); };
  // What loadSidebarArtistWindow does with an answer: the rows become the sidebar's, then ``shown`` runs.
  const showWindow = (rows) => {
    context.state.view.artists_sidebar = rows;
    selection.sidebarList.albumHavenSidebarArtistsSource = rows;
    windowReads.at(-1).shown();
  };
  return { context, calls, windowReads, showWindow };
}

function windowedSidebarRows(start, names = {}) {
  return Array.from({ length: 200 }, (_, offset) => ({
    artist: names[start + offset] || `Artist ${String(start + offset).padStart(4, '0')}`, count: 1,
  }));
}

test('exact artist search outside the held tree window selects the artist from the window read around its name', () => {
  const { context, calls, windowReads, showWindow } = createWindowedExactSearch('Ария', windowedSidebarRows(0));

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(windowReads.length, 1, 'one read of the window around the typed name');
  assert.deepEqual([windowReads[0].from, windowReads[0].to, windowReads[0].artist], [0, 0, 'Ария']);
  assert.equal(context.state.ui.pendingSidebarSelectedArtist || '', '', 'nothing is selected before the rows arrive');
  assert.equal(calls.fetchAndRender.length, 1, 'the search itself is sent as before');

  showWindow(windowedSidebarRows(4900, { 5000: 'Ария' }));
  assert.equal(context.state.ui.pendingSidebarSelectedArtist, 'Ария');
  assert.equal(context.state.ui.pendingSidebarAllArtistsActive, false);
  assert.equal(context.state.ui.pendingSidebarRevealArtist, 'Ария');
  assert.equal(calls.renderSidebar, 1);
  assert.equal(windowReads.length, 1, 'checking the returned rows asks nothing more');
});

test('exact artist search reads no tree window when the held rows already list the name, once or twice', () => {
  const loaded = createWindowedExactSearch('Ария', windowedSidebarRows(0, { 150: 'Ария' }));
  loaded.context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  assert.equal(loaded.windowReads.length, 0);
  assert.equal(loaded.context.state.ui.pendingSidebarSelectedArtist, 'Ария');

  const twice = createWindowedExactSearch('Ария', windowedSidebarRows(0, { 150: 'Ария', 151: 'АРИЯ' }));
  twice.context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  assert.equal(twice.windowReads.length, 0);
  assert.equal(twice.context.state.ui.pendingSidebarSelectedArtist || '', '');
});

test('exact artist search selects nothing early when the returned window lists the name in two letter cases', () => {
  const { context, calls, windowReads, showWindow } = createWindowedExactSearch('Ария', windowedSidebarRows(0));

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  // The two spellings need not be neighbours: every returned row is checked.
  showWindow(windowedSidebarRows(4900, { 4903: 'АРИЯ', 5000: 'Ария' }));

  assert.equal(context.state.ui.pendingSidebarSelectedArtist || '', '');
  assert.equal(context.state.ui.pendingSidebarRevealArtist || '', '');
  assert.equal(calls.renderSidebar || 0, 0);
  assert.equal(windowReads.length, 1);
});

test('exact artist search in another letter case asks for the name as typed and its window is wanted only while the field names it', () => {
  const { context, windowReads } = createWindowedExactSearch(' ария ', windowedSidebarRows(0));

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  // The route matches the exact spelling: it finds no 'ария', so nothing is selected until the search answers.
  assert.equal(windowReads.length, 1);
  assert.equal(windowReads[0].artist, 'ария');
  assert.equal(context.state.ui.pendingSidebarSelectedArtist || '', '');
  assert.equal(windowReads[0].wanted(), true);
  context.document.getElementById('search-input').value = 'ария 2';
  assert.equal(windowReads[0].wanted(), false, 'a changed search field no longer wants the window');
});

test('exact artist search reads no tree window for a sidebar that is not showing the view\'s own rows', () => {
  const pinned = windowedSidebarRows(200);
  const { context, windowReads } = createWindowedExactSearch('Ария', windowedSidebarRows(0), { override: pinned });
  context.state.gallery.sidebarArtistsOverride = pinned;

  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());

  assert.equal(windowReads.length, 0);
});

test('only a submitted search reads the tree window around its name: typing and an emptied field read none', () => {
  const { context, windowReads } = createWindowedExactSearch('Ария', windowedSidebarRows(0));

  // Each keystroke, and the debounced commit it schedules, selects nothing early and asks for no window.
  for (const draft of ['А', 'Ар', 'Ари', 'Ария']) context.handleGalleryBootstrapSearchInput(draft);
  assert.equal(windowReads.length, 0, 'typing asks for no window');

  // A field emptied and left ends the search through the submit handler: an empty name asks for nothing.
  context.state.view.query = 'Ария';
  context.state.ui.pendingSearchClearOnBlur = true;
  context.document.getElementById('search-input').value = '';
  context.handleGalleryBootstrapSearchBlur({});
  assert.equal(windowReads.length, 0, 'an emptied field asks for no window');

  context.state.view.query = '';
  context.document.getElementById('search-input').value = 'Ария';
  context.handleGalleryBootstrapSearchSubmit(createSubmitEvent());
  assert.equal(windowReads.length, 1, 'the submit asks once');
});
