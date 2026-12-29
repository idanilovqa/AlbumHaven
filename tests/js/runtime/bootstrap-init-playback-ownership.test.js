const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const helperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'bootstrap-init.js');
const accountMenuPath = path.join(path.dirname(helperPath), 'account-menu.js');
const helperSource = `${fs.readFileSync(accountMenuPath, 'utf8')}\n${fs.readFileSync(helperPath, 'utf8')}`;
const loaderHelperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'loader-status-helpers.js');
const loaderHelperSource = fs.readFileSync(loaderHelperPath, 'utf8');
const viewValueHelperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'view-value-helpers.js');
const viewValueHelperSource = fs.readFileSync(viewValueHelperPath, 'utf8');

for (const unloadBeforeIdle of [false, true]) test(`bootstrap idle playback preparation honors unload=${unloadBeforeIdle}`, async () => {
  const unloadOrder = [];
  const calls = {
    initPlaybackOwnershipCoordinator: 0,
    startup: [],
    prepareIdleStreamingPlayback: 0,
    visibilitychange: null,
    loopExpiryReconciles: 0,
    persistPlayerStateForUnload: [],
    resetPlayerUnloadPersistence: 0,
    restorePlaybackOwnershipFromPageCache: 0,
    restorePlaybackOwnershipSnapshots: [],
    resumePlayerPlaybackFromPageCache: [],
    reconcileBrowserPlaybackOnForeground: 0,
    setLoopActive: [],
    stopStreamingPlayback: [],
  };
  const windowListeners = {};
  const documentListeners = {};
  const preparationFailure = new Error('worklet preparation rejected');
  const observedErrors = [];
  let resolveOwnershipRestore;
  let ownershipRestore = new Promise((resolve) => { resolveOwnershipRestore = resolve; });
  let idleWarmup;
  let initialLoaderState = null;
  let initialStatus = null;
  const context = {
    window: {
      location: { href: 'http://localhost:5000/' },
      requestIdleCallback(callback) { idleWarmup = callback; },
      addEventListener(name, handler) {
        windowListeners[name] = handler;
      },
    },
    document: {
      visibilityState: 'visible',
      addEventListener(name, handler) {
        documentListeners[name] = handler;
        if (name === 'visibilitychange') {
          calls.visibilitychange = handler;
        }
      },
      querySelectorAll() {
        return [];
      },
      getElementById() {
        return null;
      },
    },
    URL,
    state: {
      player: {
        loopActive: true,
      },
      ui: {},
      view: {
        selected_artist: '',
        query: '',
      },
    },
    appBootstrap: {
      getBootstrap() {
        return {
          scanInProgress: true,
          scanPhase: 'discovering',
          ...(unloadBeforeIdle ? {} : { inventoryMutationRevision: 7 }),
        };
      },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return {
        view: payload.initial_view,
        bootstrap: payload.bootstrap,
      };
    },
    resolveGalleryDisplayPreferenceViewState(view) {
      return view;
    },
    applyViewPayload() {},
    shouldRunImmediateStartupHydration() {
      return false;
    },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {},
      markInitialRender() {},
    },
    renderView() { calls.startup.push('render'); },
    // Owner 2026-12-05: the Custom Collections catalog loads in the background once the gallery has painted.
    prefetchCustomCollectionCatalogWhenIdle() { calls.startup.push('collections-catalog'); },
    updateStatusIndicator(data) { initialStatus = data; },
    renderLibraryLoader(data) {
      initialLoaderState = data;
    },
    scheduleBrowserTimeout() {
      return 0;
    },
    pollStatus() {},
    fetchAndRender() {},
    isEffectivelyEmptyView() {
      return false;
    },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() {
      return null;
    },
    persistPlayerState() {},
    persistPlayerStateForUnload(reason) {
      unloadOrder.push(`persist:${reason}`);
      calls.persistPlayerStateForUnload.push(reason);
    },
    resetPlayerUnloadPersistence() {
      calls.resetPlayerUnloadPersistence += 1;
      return { currentTime: 37.25, paused: false };
    },
    restorePlaybackOwnershipFromPageCache(snapshot) {
      calls.restorePlaybackOwnershipFromPageCache += 1;
      calls.restorePlaybackOwnershipSnapshots.push(snapshot);
      return ownershipRestore;
    },
    resumePlayerPlaybackFromPageCache(snapshot) {
      calls.resumePlayerPlaybackFromPageCache.push(snapshot);
      return Promise.resolve(true);
    },
    loopEditSessionExpiryController: {
      reconcile() {
        calls.loopExpiryReconciles += 1;
      },
    },
    setLoopActive(active) {
      calls.setLoopActive.push(active);
      context.state.player.loopActive = active;
    },
    flushListenSessionOnUnload() {},
    stopStreamingPlayback(reason) {
      unloadOrder.push(`stop:${reason}`);
      calls.stopStreamingPlayback.push(reason);
      return Promise.resolve();
    },
    initPlaybackOwnershipCoordinator() {
      calls.initPlaybackOwnershipCoordinator += 1;
    },
    prepareIdleStreamingPlayback() {
      calls.prepareIdleStreamingPlayback += 1;
      return Promise.reject(preparationFailure);
    },
    reconcileBrowserPlaybackOnForeground() {
      calls.reconcileBrowserPlaybackOnForeground += 1;
      return Promise.resolve('continued');
    },
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console: {
      ...console,
      error(...args) {
        observedErrors.push(args);
      },
    },
  };

  vm.createContext(context);
  vm.runInContext(loaderHelperSource, context, { filename: loaderHelperPath });
  vm.runInContext(helperSource, context, { filename: helperPath });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(calls.initPlaybackOwnershipCoordinator, 1);
  assert.deepEqual(calls.startup, ['render', 'collections-catalog']);

  assert.equal(calls.prepareIdleStreamingPlayback, 0, 'audio engine must not block initial rendering');
  assert.equal(typeof idleWarmup, 'function');
  if (!unloadBeforeIdle) idleWarmup();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.prepareIdleStreamingPlayback, unloadBeforeIdle ? 0 : 1);
  assert.equal(observedErrors.length, unloadBeforeIdle ? 0 : 1);
  if (!unloadBeforeIdle) assert.equal(observedErrors[0].includes(preparationFailure), true);

  assert.equal(typeof calls.visibilitychange, 'function');
  calls.visibilitychange();
  assert.equal(calls.reconcileBrowserPlaybackOnForeground, 1);
  assert.ok(windowListeners.focus);
  windowListeners.focus();
  documentListeners.pointerdown();
  documentListeners.keydown({});
  assert.equal(
    calls.loopExpiryReconciles,
    4,
    'visible, focus, pointer, and keyboard re-entry all reconcile wall-clock expiry',
  );
  assert.ok(documentListeners.contextmenu);
  assert.equal(initialLoaderState.scan_phase, 'discovering');
  // Without the rendered revision the first status poll cannot tell that the page is behind.
  assert.equal(
    Object.hasOwn(initialStatus, 'inventory_mutation_revision'),
    !unloadBeforeIdle,
  );
  if (!unloadBeforeIdle) assert.equal(initialStatus.inventory_mutation_revision, 7);
  assert.equal(context.buildLoaderStatusLines(initialLoaderState)[0].title, 'Discovering music files');

  assert.ok(windowListeners.pageshow);
  windowListeners.pageshow();
  assert.deepEqual(calls.setLoopActive, [false]);
  assert.equal(context.state.player.loopActive, false);
  windowListeners.pageshow();
  assert.deepEqual(calls.setLoopActive, [false], 'pageshow is a no-op after loop edit mode is cleared');

  windowListeners.pagehide();
  idleWarmup();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.prepareIdleStreamingPlayback, unloadBeforeIdle ? 0 : 1, 'queued warmup must not reopen playback after unload');
  windowListeners.pageshow({ persisted: true });
  assert.deepEqual(calls.resumePlayerPlaybackFromPageCache, [], 'resume waits for handoff consumption');
  resolveOwnershipRestore(true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls.resumePlayerPlaybackFromPageCache, [{ currentTime: 37.25, paused: false }]);

  ownershipRestore = new Promise((resolve) => { resolveOwnershipRestore = resolve; });
  windowListeners.pagehide();
  windowListeners.pageshow({ persisted: true });
  resolveOwnershipRestore(false);
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(windowListeners.beforeunload, undefined, 'cancelable navigation has no teardown listener');
  assert.deepEqual(calls.persistPlayerStateForUnload, ['pagehide', 'pagehide']);
  assert.equal(calls.resetPlayerUnloadPersistence, 2);
  assert.equal(calls.restorePlaybackOwnershipFromPageCache, 2);
  assert.deepEqual(calls.restorePlaybackOwnershipSnapshots, [
    { currentTime: 37.25, paused: false },
    { currentTime: 37.25, paused: false },
  ]);
  assert.deepEqual(calls.resumePlayerPlaybackFromPageCache, [{ currentTime: 37.25, paused: false }],
    'a copied-envelope loser remains silent');
  assert.deepEqual(
    calls.stopStreamingPlayback,
    ['unload', 'unload'],
    'each BFCache restore re-arms streaming cleanup for the next pagehide',
  );
  assert.deepEqual(
    unloadOrder,
    ['persist:pagehide', 'stop:unload', 'persist:pagehide', 'stop:unload'],
    'pagehide captures state before each streaming cleanup',
  );
});

test('bootstrap init rebuilds startup hydration endpoint from resolved gallery preferences', () => {
  let fetchedEndpoint = null;
  const context = {
    window: {
      location: { href: 'http://localhost:5000/?artist=Broadcast' },
      addEventListener() {},
    },
    document: {
      visibilityState: 'visible',
      addEventListener() {},
      querySelectorAll() {
        return [];
      },
      getElementById() {
        return null;
      },
    },
    URL,
    state: {
      ui: {},
      view: {
        selected_artist: 'Broadcast',
        query: '',
      },
    },
    appBootstrap: {
      getBootstrap() {
        return {
          startupHydration: {
            required: true,
            endpoint: '/view-data?artist=Broadcast',
            followupEndpoint: '',
            tier: 'full',
          },
        };
      },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return {
        view: payload.initial_view,
        bootstrap: payload.bootstrap,
      };
    },
    resolveGalleryDisplayPreferenceViewState(view) {
      return {
        ...view,
        gallery_display_mode: 'covers',
        gallery_scale_percent: 135,
      };
    },
    applyViewPayload(view) {
      context.state.view = {
        ...context.state.view,
        ...view,
      };
    },
    buildApiUrl(view) {
      return `/view-data?artist=${encodeURIComponent(view.selected_artist)}&gallery_display=${view.gallery_display_mode}&gallery_scale_percent=${view.gallery_scale_percent}`;
    },
    shouldRunImmediateStartupHydration() {
      return true;
    },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {},
      markInitialRender() {},
    },
    renderView() {},
    updateStatusIndicator() {},
    renderLibraryLoader() {},
    scheduleBrowserTimeout() {
      return 0;
    },
    pollStatus() {},
    fetchAndRender(endpoint) {
      fetchedEndpoint = endpoint;
    },
    isEffectivelyEmptyView() {
      return false;
    },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() {
      return null;
    },
    persistPlayerState() {},
    flushListenSessionOnUnload() {},
    initPlaybackOwnershipCoordinator() {},
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console,
  };

  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });

  assert.equal(
    fetchedEndpoint,
    '/view-data?artist=Broadcast&gallery_display=covers&gallery_scale_percent=135',
  );
});

test('bootstrap init does not hydrate discovery center page from empty gallery fallback', () => {
  let fetchedEndpoint = null;
  const context = {
    window: {
      location: { href: 'http://localhost:5000/news?tab=history' },
      addEventListener() {},
    },
    document: {
      visibilityState: 'visible',
      addEventListener() {},
      querySelectorAll() {
        return [];
      },
      getElementById() {
        return null;
      },
    },
    URL,
    state: {
      ui: {},
      view: {
        query: '',
        selected_artist: '',
        shell_layout: {
          slots: {
            main_content: {
              content_kind: 'discovery_center_page',
            },
          },
        },
      },
    },
    appBootstrap: {
      getBootstrap() {
        return {
          partialView: false,
          startupHydration: {
            required: false,
            endpoint: '',
            followupEndpoint: '',
            tier: 'full',
          },
        };
      },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return {
        view: payload.initial_view,
        bootstrap: payload.bootstrap,
      };
    },
    resolveGalleryDisplayPreferenceViewState(view) {
      return view;
    },
    applyViewPayload(view) {
      context.state.view = {
        ...context.state.view,
        ...view,
      };
    },
    buildApiUrl() {
      return '/home-data';
    },
    shouldRunImmediateStartupHydration() {
      return true;
    },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {},
      markInitialRender() {},
    },
    renderView() {},
    updateStatusIndicator() {},
    renderLibraryLoader() {},
    scheduleBrowserTimeout() {
      return 0;
    },
    pollStatus() {},
    fetchAndRender(endpoint) {
      fetchedEndpoint = endpoint;
    },
    isEffectivelyEmptyView() {
      return true;
    },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() {
      return null;
    },
    persistPlayerState() {},
    flushListenSessionOnUnload() {},
    initPlaybackOwnershipCoordinator() {},
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console,
  };

  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });

  assert.equal(fetchedEndpoint, null);
});

test('bootstrap init preserves startup hydration tier while applying resolved gallery preferences', () => {
  let fetchedEndpoint = null;
  let fetchedOptions = null;
  const context = {
    window: {
      location: { href: 'http://localhost:5000/' },
      requestIdleCallback() {},
      addEventListener() {},
    },
    document: {
      visibilityState: 'visible',
      addEventListener() {},
      querySelectorAll() {
        return [];
      },
      getElementById() {
        return null;
      },
    },
    URL,
    state: {
      ui: {},
      view: {
        selected_artist: '',
        query: '',
      },
    },
    appBootstrap: {
      getBootstrap() {
        return {
          startupHydration: {
            required: true,
            endpoint: '/view-data?payload_tier=sidebar',
            followupEndpoint: '/view-data',
            tier: 'sidebar',
          },
        };
      },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return {
        view: payload.initial_view,
        bootstrap: payload.bootstrap,
      };
    },
    resolveGalleryDisplayPreferenceViewState(view) {
      return {
        ...view,
        gallery_display_mode: 'covers',
        gallery_scale_percent: 135,
      };
    },
    applyViewPayload(view) {
      context.state.view = {
        ...context.state.view,
        ...view,
      };
    },
    buildApiUrl(view) {
      const params = new URLSearchParams();
      if (view.gallery_display_mode !== 'cards') {
        params.set('gallery_display', view.gallery_display_mode);
      }
      if (view.gallery_scale_percent !== 100) {
        params.set('gallery_scale_percent', String(view.gallery_scale_percent));
      }
      const qs = params.toString();
      return `/view-data${qs ? `?${qs}` : ''}`;
    },
    shouldRunImmediateStartupHydration() {
      return true;
    },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {},
      markInitialRender() {},
    },
    renderView() {},
    updateStatusIndicator() {},
    renderLibraryLoader() {},
    scheduleBrowserTimeout() {
      return 0;
    },
    pollStatus() {},
    fetchAndRender(endpoint, push, options) {
      fetchedEndpoint = endpoint;
      fetchedOptions = options;
    },
    isEffectivelyEmptyView() {
      return false;
    },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() {
      return null;
    },
    persistPlayerState() {},
    flushListenSessionOnUnload() {},
    initPlaybackOwnershipCoordinator() {},
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console,
  };

  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });

  assert.equal(
    fetchedEndpoint,
    '/view-data?payload_tier=sidebar&gallery_display=covers&gallery_scale_percent=135',
  );
  assert.equal(fetchedOptions.startupHydrationTier, 'sidebar');
  assert.equal(
    fetchedOptions.startupHydrationFollowupEndpoint,
    '/view-data?gallery_display=covers&gallery_scale_percent=135',
  );
});

test('bootstrap init restores a root albums follow-up hydration endpoint when the server leaves it blank', () => {
  let fetchedEndpoint = null;
  let fetchedOptions = null;
  const context = {
    window: {
      location: { href: 'http://localhost:5000/?gallery_display=covers&gallery_scale_percent=135' },
      addEventListener() {},
    },
    document: {
      visibilityState: 'visible',
      addEventListener() {},
      querySelectorAll() {
        return [];
      },
      getElementById() {
        return null;
      },
    },
    URL,
    state: {
      ui: {},
      view: {
        selected_artist: '',
        query: '',
      },
    },
    appBootstrap: {
      getBootstrap() {
        return {
          startupHydration: {
            required: true,
            endpoint: '/view-data?payload_tier=sidebar',
            followupEndpoint: '',
            tier: 'sidebar',
          },
        };
      },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return {
        view: payload.initial_view,
        bootstrap: payload.bootstrap,
      };
    },
    resolveGalleryDisplayPreferenceViewState(view) {
      return {
        ...view,
        gallery_display_mode: 'covers',
        gallery_scale_percent: 135,
      };
    },
    applyViewPayload(view) {
      context.state.view = {
        ...context.state.view,
        ...view,
      };
    },
    buildApiUrl(view) {
      const params = new URLSearchParams();
      if (view.gallery_display_mode !== 'cards') {
        params.set('gallery_display', view.gallery_display_mode);
      }
      if (view.gallery_scale_percent !== 100) {
        params.set('gallery_scale_percent', String(view.gallery_scale_percent));
      }
      const qs = params.toString();
      return `/view-data${qs ? `?${qs}` : ''}`;
    },
    shouldRunImmediateStartupHydration() {
      return true;
    },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {},
      markInitialRender() {},
    },
    renderView() {},
    updateStatusIndicator() {},
    renderLibraryLoader() {},
    scheduleBrowserTimeout() {
      return 0;
    },
    pollStatus() {},
    fetchAndRender(endpoint, push, options) {
      fetchedEndpoint = endpoint;
      fetchedOptions = options;
    },
    isEffectivelyEmptyView() {
      return false;
    },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() {
      return null;
    },
    persistPlayerState() {},
    flushListenSessionOnUnload() {},
    initPlaybackOwnershipCoordinator() {},
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console,
  };

  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });

  assert.equal(
    fetchedEndpoint,
    '/view-data?payload_tier=sidebar&gallery_display=covers&gallery_scale_percent=135',
  );
  assert.equal(fetchedOptions.startupHydrationTier, 'sidebar');
  assert.equal(
    fetchedOptions.startupHydrationFollowupEndpoint,
    '/view-data?gallery_display=covers&gallery_scale_percent=135',
  );
});

test('bootstrap init preserves the sidebar hydration request when an embedded startup sidebar patch is present', () => {
  const scheduledTimeouts = [];
  const appliedViews = [];
  const indexedGroups = [];
  const renderOptions = [];
  let fetchedEndpoint = null;
  let fetchedOptions = null;
  const runtimeBootstrap = {
    startupPayloadTiers: {
      hydration: {
        embeddedViewPatch: {
          artists_sidebar: [{ artist: 'Stereolab', count: 2 }],
        },
      },
    },
    startupHydration: {
      required: true,
      endpoint: '/view-data?payload_tier=sidebar',
      followupEndpoint: '/view-data',
      tier: 'sidebar',
      embeddedViewPatch: {
        artists_sidebar: [
          { artist: 'Broadcast', count: 1 },
          { artist: 'Stereolab', count: 2 },
        ],
        artist_count: 2,
        payload_tier: 'sidebar',
      },
    },
  };
  const context = {
    window: {
      location: { href: 'http://localhost:5000/' },
      requestIdleCallback() {},
      addEventListener() {},
    },
    document: {
      visibilityState: 'visible',
      addEventListener() {},
      querySelectorAll() {
        return [];
      },
      getElementById() {
        return null;
      },
    },
    URL,
    state: {
      busy: false,
      ui: {},
      view: {
        selected_artist: '',
        query: '',
        artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'album-1' }] }],
        primary_artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'album-1' }] }],
        family_artist_groups: [],
      },
    },
    appBootstrap: {
      getBootstrap() {
        return runtimeBootstrap;
      },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return {
        view: payload.initial_view,
        bootstrap: payload.bootstrap,
      };
    },
    resolveGalleryDisplayPreferenceViewState(view) {
      return view;
    },
    applyViewPayload(view) {
      appliedViews.push(view);
      context.state.view = {
        ...context.state.view,
        ...view,
      };
    },
    shouldRunImmediateStartupHydration() {
      return true;
    },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {},
      markInitialRender() {},
    },
    rebuildAlbumIndex(groups) {
      indexedGroups.push(groups);
    },
    renderView(options) {
      renderOptions.push(options);
    },
    updateStatusIndicator() {},
    renderLibraryLoader() {},
    scheduleBrowserTimeout(callback, delayMs) {
      scheduledTimeouts.push({ callback, delayMs });
      return delayMs;
    },
    pollStatus() {},
    fetchAndRender(endpoint, push, options) {
      fetchedEndpoint = endpoint;
      fetchedOptions = options;
    },
    isEffectivelyEmptyView() {
      return false;
    },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() {
      return null;
    },
    persistPlayerState() {},
    flushListenSessionOnUnload() {},
    initPlaybackOwnershipCoordinator() {},
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console,
  };

  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });

  assert.deepEqual(JSON.parse(JSON.stringify(appliedViews)), [
    {
      selected_artist: '',
      query: '',
      artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'album-1' }] }],
      primary_artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'album-1' }] }],
      family_artist_groups: [],
    },
    {
      selected_artist: '',
      query: '',
      artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'album-1' }] }],
      primary_artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'album-1' }] }],
      family_artist_groups: [],
      artists_sidebar: [
        { artist: 'Broadcast', count: 1 },
        { artist: 'Stereolab', count: 2 },
      ],
      artist_count: 2,
      payload_tier: 'sidebar',
    },
  ]);
  assert.deepEqual(JSON.parse(JSON.stringify(indexedGroups)), [[
    { artist: 'Broadcast', albums: [{ key: 'album-1' }] },
  ]]);
  assert.deepEqual(JSON.parse(JSON.stringify(renderOptions)), [
    { preserveMountedGallery: true },
  ]);
  assert.deepEqual(
    scheduledTimeouts.map(({ delayMs }) => delayMs),
    [500, 0],
  );
  assert.equal(runtimeBootstrap.startupHydration.embeddedViewPatch, null);
  assert.equal(runtimeBootstrap.startupPayloadTiers.hydration.embeddedViewPatch, null);
  assert.equal(fetchedEndpoint, null);
  scheduledTimeouts[1].callback();
  assert.equal(fetchedEndpoint, '/view-data?payload_tier=sidebar');
  assert.deepEqual(JSON.parse(JSON.stringify(fetchedOptions)), {
    startupRefresh: true,
    preserveScroll: true,
    startupHydrationTier: 'sidebar',
    startupHydrationFollowupEndpoint: '/view-data',
  });
});

function createDelayedStartupHydrationHarness({
  selectedArtist = '',
  startupHydrationEndpoint = '/view-data?payload_tier=sidebar',
  startupHydrationFollowupEndpoint = '/view-data',
  startupHydrationTier = 'sidebar',
  renderedGalleryMarkup = false,
  prepare = () => {},
} = {}) {
  const scheduledTimeouts = [];
  const fetchedEndpoints = [];
  const fetchedOptions = [];
  let visibleRefreshCount = 0;
  const visibleRefreshDetails = [];
  const runtimeBootstrap = {
    startupPreview: {
      renderedGalleryMarkup,
    },
    startupPayloadTiers: {
      hydration: {
        embeddedViewPatch: {
          artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
        },
      },
    },
    startupHydration: {
      required: true,
      endpoint: startupHydrationEndpoint,
      followupEndpoint: startupHydrationFollowupEndpoint,
      tier: startupHydrationTier,
      embeddedViewPatch: {
        artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
        artist_count: 1,
        payload_tier: 'sidebar',
      },
    },
  };
  const context = {
    window: {
      location: { href: 'http://localhost:5000/' },
      requestIdleCallback() {},
      addEventListener() {},
    },
    document: {
      visibilityState: 'visible',
      addEventListener() {},
      querySelectorAll() { return []; },
      getElementById() { return null; },
    },
    URL,
    state: {
      busy: false,
      awaitingInitialDataRefresh: false,
      ui: { viewStateRevision: 0 },
      view: {
        selected_artist: selectedArtist,
        query: '',
        artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'album-1' }] }],
        primary_artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'album-1' }] }],
        family_artist_groups: [],
      },
    },
    appBootstrap: {
      getBootstrap() { return runtimeBootstrap; },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return { view: payload.initial_view, bootstrap: payload.bootstrap };
    },
    resolveGalleryDisplayPreferenceViewState(view) { return view; },
    applyViewPayload(view) {
      context.state.view = { ...context.state.view, ...view };
    },
    buildApiUrl() {
      return '/view-data?payload_tier=gallery_summary';
    },
    readViewStateRevision() { return context.state.ui.viewStateRevision; },
    shouldRunImmediateStartupHydration() { return true; },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {},
      markInitialRender() {},
      completeVisibleInitialRefresh(_view, detail) {
        visibleRefreshCount += 1;
        visibleRefreshDetails.push(detail);
      },
    },
    rebuildAlbumIndex() {},
    renderView() {},
    updateStatusIndicator() {},
    renderLibraryLoader() {},
    scheduleBrowserTimeout(callback, delayMs) {
      scheduledTimeouts.push({ callback, delayMs });
      return scheduledTimeouts.length;
    },
    pollStatus() {},
    fetchAndRender(endpoint, _silent, options) {
      fetchedEndpoints.push(endpoint);
      fetchedOptions.push(options);
    },
    isEffectivelyEmptyView() { return false; },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() { return null; },
    persistPlayerState() {},
    flushListenSessionOnUnload() {},
    initPlaybackOwnershipCoordinator() {},
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console,
  };

  vm.createContext(context);
  prepare(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return {
    context,
    fetchedEndpoints,
    fetchedOptions,
    scheduledTimeouts,
    visibleRefreshCount,
    visibleRefreshDetails,
  };
}

test('server-rendered selected gallery dismisses startup blocking before full hydration', () => {
  const {
    context,
    visibleRefreshCount,
    visibleRefreshDetails,
  } = createDelayedStartupHydrationHarness({
    selectedArtist: 'Broadcast',
    startupHydrationTier: 'full',
    renderedGalleryMarkup: true,
  });

  assert.equal(visibleRefreshCount, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(visibleRefreshDetails)), [{
    hydrationTier: 'full',
    source: 'startup_preview',
  }]);
  assert.equal(context.state.awaitingInitialDataRefresh, true);
});

test('full selected startup does not invent a gallery-summary follow-up after root-sidebar hydration', () => {
  const {
    fetchedEndpoints,
    fetchedOptions,
  } = createDelayedStartupHydrationHarness({
    selectedArtist: 'Broadcast',
    startupHydrationEndpoint: '/view-data?root_sidebar=1&artist=Broadcast',
    startupHydrationFollowupEndpoint: '',
    startupHydrationTier: 'full',
    renderedGalleryMarkup: true,
  });

  assert.deepEqual(fetchedEndpoints, ['/view-data?root_sidebar=1&artist=Broadcast']);
  assert.equal(fetchedOptions[0].startupHydrationFollowupEndpoint, '');
});

test('delayed startup hydration yields to cover-display/source work without aborting it', () => {
  const { context, fetchedEndpoints, scheduledTimeouts } = createDelayedStartupHydrationHarness();
  assert.equal(context.state.awaitingInitialDataRefresh, true);

  context.state.view.gallery_display_mode = 'covers';
  context.state.awaitingInitialDataRefresh = false;
  scheduledTimeouts.find(({ delayMs }) => delayMs === 0).callback();

  assert.deepEqual(fetchedEndpoints, []);
  assert.equal(context.state.awaitingInitialDataRefresh, false);
});

test('delayed startup hydration clears readiness when cached artist navigation supersedes it', () => {
  const { context, fetchedEndpoints, scheduledTimeouts } = createDelayedStartupHydrationHarness();
  assert.equal(context.state.awaitingInitialDataRefresh, true);

  context.state.ui.viewStateRevision += 1;
  context.state.view.selected_artist = 'Broadcast';
  scheduledTimeouts.find(({ delayMs }) => delayMs === 0).callback();

  assert.deepEqual(fetchedEndpoints, []);
  assert.equal(context.state.awaitingInitialDataRefresh, false);
});

// A start-up tree hydration that never applies leaves the first-start preview's few artists in the sidebar; the
// root tree's first window is then read at once (mobile drawer opened right after an artist click).
function createTreeHydrationOutcomeHarness(hydrationResult) {
  const treeLoads = [];
  const harness = createDelayedStartupHydrationHarness({
    prepare(context) {
      context.loadDeferredRootArtistTree = () => {
        treeLoads.push(context.state.ui.rootArtistTreeDeferred);
        return Promise.resolve();
      };
      if (hydrationResult !== undefined) {
        const recordFetch = context.fetchAndRender;
        context.fetchAndRender = (...args) => {
          recordFetch(...args);
          return Promise.resolve(hydrationResult);
        };
      }
    },
  });
  return { ...harness, treeLoads };
}

test('a start-up tree hydration superseded before it starts reads the root tree at once', () => {
  const { context, fetchedEndpoints, scheduledTimeouts, treeLoads } = createTreeHydrationOutcomeHarness();

  context.state.ui.viewStateRevision += 1;
  context.state.view.selected_artist = 'Broadcast';
  scheduledTimeouts.find(({ delayMs }) => delayMs === 0).callback();

  assert.deepEqual(fetchedEndpoints, []);
  assert.deepEqual(treeLoads, [true]);
});

test('a start-up tree hydration that does not apply reads the root tree once; one that applies reads none', async () => {
  for (const [applied, expectedLoads] of [[false, [true]], [true, []]]) {
    const { context, fetchedEndpoints, scheduledTimeouts, treeLoads } = createTreeHydrationOutcomeHarness(applied);
    context.state.awaitingInitialDataRefresh = true;
    scheduledTimeouts.find(({ delayMs }) => delayMs === 0).callback();
    await new Promise(resolve => setImmediate(resolve));

    assert.equal(fetchedEndpoints.length, 1, `applied=${applied}`);
    assert.deepEqual(treeLoads, expectedLoads, `applied=${applied}`);
    assert.equal(context.state.ui.rootArtistTreeDeferred === true, !applied, `applied=${applied}`);
  }
});

test('bootstrap init still queues the embedded sidebar-first hydration request while busy', () => {
  const scheduledTimeouts = [];
  let fetchedEndpoint = null;
  let fetchedOptions = null;
  const context = {
    window: {
      location: { href: 'http://localhost:5000/' },
      requestIdleCallback() {},
      addEventListener() {},
    },
    document: {
      visibilityState: 'visible',
      addEventListener() {},
      querySelectorAll() {
        return [];
      },
      getElementById() {
        return null;
      },
    },
    URL,
    state: {
      busy: true,
      ui: {},
      view: {
        selected_artist: '',
        query: '',
      },
    },
    appBootstrap: {
      getBootstrap() {
        return {
          startupHydration: {
            required: true,
            endpoint: '/view-data?payload_tier=sidebar',
            followupEndpoint: '/view-data',
            tier: 'sidebar',
            embeddedViewPatch: {
              artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
              artist_count: 1,
              payload_tier: 'sidebar',
            },
          },
        };
      },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return {
        view: payload.initial_view,
        bootstrap: payload.bootstrap,
      };
    },
    resolveGalleryDisplayPreferenceViewState(view) {
      return view;
    },
    applyViewPayload(view) {
      context.state.view = {
        ...context.state.view,
        ...view,
      };
    },
    shouldRunImmediateStartupHydration() {
      return true;
    },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {},
      markInitialRender() {},
    },
    rebuildAlbumIndex() {},
    renderView() {},
    updateStatusIndicator() {},
    renderLibraryLoader() {},
    scheduleBrowserTimeout(callback, delayMs) {
      scheduledTimeouts.push({ callback, delayMs });
      return delayMs;
    },
    pollStatus() {},
    fetchAndRender(endpoint, push, options) {
      fetchedEndpoint = endpoint;
      fetchedOptions = options;
    },
    isEffectivelyEmptyView() {
      return false;
    },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() {
      return null;
    },
    persistPlayerState() {},
    flushListenSessionOnUnload() {},
    initPlaybackOwnershipCoordinator() {},
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console,
  };

  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });

  assert.deepEqual(
    scheduledTimeouts.map(({ delayMs }) => delayMs),
    [500, 0],
  );
  scheduledTimeouts[1].callback();
  assert.equal(fetchedEndpoint, '/view-data?payload_tier=sidebar');
  assert.deepEqual(JSON.parse(JSON.stringify(fetchedOptions)), {
    startupRefresh: true,
    preserveScroll: true,
    startupHydrationTier: 'sidebar',
    startupHydrationFollowupEndpoint: '/view-data',
  });
});

test('bootstrap init completes a fully rendered startup exactly once after paint without hydration', () => {
  const scheduledAnimationFrames = [];
  const completedViews = [];
  const renderOptions = [];
  let fetchedEndpoint = null;
  const context = {
    window: {
      location: { href: 'http://localhost:5000/?artist=Broadcast' },
      addEventListener() {},
    },
    document: {
      visibilityState: 'visible',
      addEventListener() {},
      querySelectorAll() {
        return [];
      },
      getElementById() {
        return null;
      },
    },
    URL,
    state: {
      ui: {},
      view: {
        selected_artist: 'Broadcast',
        query: '',
        artist_count: 3,
        album_count: 1,
        artists_sidebar: [
          { artist: 'Broadcast', count: 1 },
          { artist: 'Mono', count: 1 },
          { artist: 'Stereolab', count: 1 },
        ],
        artist_groups: [{
          artist: 'Broadcast',
          albums: [{ key: 'broadcast-tender-buttons' }],
        }],
      },
    },
    appBootstrap: {
      getBootstrap() {
        return {
          partialView: false,
          startupPreview: {
            renderedGalleryMarkup: true,
          },
          startupHydration: {
            required: false,
            endpoint: '/view-data?artist=Broadcast',
            followupEndpoint: '',
            tier: 'full',
          },
        };
      },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return {
        view: payload.initial_view,
        bootstrap: payload.bootstrap,
      };
    },
    resolveGalleryDisplayPreferenceViewState(view) {
      return view;
    },
    applyViewPayload(view) {
      context.state.view = {
        ...context.state.view,
        ...view,
      };
    },
    shouldRunImmediateStartupHydration() {
      return false;
    },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {
        assert.fail('a fully rendered startup must not begin hydration');
      },
      markInitialRender() {},
      completeInitialRefresh(view) {
        completedViews.push(view);
      },
    },
    rebuildAlbumIndex() {},
    renderView(options) {
      renderOptions.push(options);
    },
    updateStatusIndicator() {},
    renderLibraryLoader() {},
    scheduleBrowserTimeout() {
      return 0;
    },
    scheduleBrowserAnimationFrame(callback) {
      scheduledAnimationFrames.push(callback);
      return scheduledAnimationFrames.length;
    },
    pollStatus() {},
    fetchAndRender(endpoint) {
      fetchedEndpoint = endpoint;
    },
    isEffectivelyEmptyView(view) {
      return !Number(view?.album_count || 0);
    },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() {
      return null;
    },
    persistPlayerState() {},
    flushListenSessionOnUnload() {},
    initPlaybackOwnershipCoordinator() {},
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console,
  };

  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });

  assert.equal(fetchedEndpoint, null);
  assert.deepEqual(JSON.parse(JSON.stringify(renderOptions)), [
    { preserveMountedGalleryChildren: true },
  ]);
  assert.equal(completedViews.length, 0);
  assert.equal(scheduledAnimationFrames.length, 1);

  scheduledAnimationFrames.shift()();
  assert.equal(completedViews.length, 0);
  assert.equal(scheduledAnimationFrames.length, 1);

  scheduledAnimationFrames.shift()();
  assert.equal(completedViews.length, 1);
  assert.equal(completedViews[0], context.state.view);
  assert.equal(scheduledAnimationFrames.length, 0);
});

for (const pagedRoot of [false, true]) {
test(`bootstrap init hydrates partial startup but keeps complete root pages bounded (paged: ${pagedRoot})`, () => {
  const scheduledAnimationFrames = [];
  const completedViews = [];
  let initialRefreshBegins = 0;
  let fetchedEndpoint = null;
  let pageChecks = 0;
  let continuationHolds = 0;
  const context = {
    window: {
      location: { href: 'http://localhost:5000/?artist=Broadcast' },
      addEventListener() {},
    },
    document: {
      visibilityState: 'visible',
      addEventListener() {},
      querySelectorAll() {
        return [];
      },
      getElementById() {
        return null;
      },
    },
    URL,
    isPagedRootGallery: () => pagedRoot,
    loadNextRootGalleryPage: () => { pageChecks += 1; },
    holdRootGalleryContinuationUntilIdle: () => { continuationHolds += 1; },
    state: {
      ui: {},
      view: {
        selected_artist: pagedRoot ? '' : 'Broadcast',
        ...(pagedRoot ? { gallery_page: { revision: 'r1', next_cursor: 'next', has_more: true } } : {}),
        query: '',
        artist_count: 3,
        album_count: 1,
        initial_view_partial: true,
        artists_sidebar: [
          { artist: 'Broadcast', count: 1 },
          { artist: 'Mono', count: 1 },
          { artist: 'Stereolab', count: 1 },
        ],
        artist_groups: [{
          artist: 'Broadcast',
          albums: [{ key: 'broadcast-tender-buttons' }],
        }],
      },
    },
    appBootstrap: {
      getBootstrap() {
        return {
          partialView: true,
          scanInProgress: true,
          startupHydration: {
            required: true,
            endpoint: '/view-data?artist=Broadcast',
            followupEndpoint: '',
            tier: 'full',
          },
        };
      },
      releasePayloadViewState() {},
    },
    normalizeBootstrapRuntimeStatePayload(payload) {
      return {
        view: payload.initial_view,
        bootstrap: payload.bootstrap,
      };
    },
    resolveGalleryDisplayPreferenceViewState(view) {
      return view;
    },
    applyViewPayload(view) {
      context.state.view = {
        ...context.state.view,
        ...view,
      };
    },
    restorePlayerAppearance() {},
    startupMetrics: {
      beginInitialRefresh() {
        initialRefreshBegins += 1;
      },
      markInitialRender() {},
      completeInitialRefresh(view) {
        completedViews.push(view);
      },
    },
    renderView() {},
    updateStatusIndicator() {},
    renderLibraryLoader() {},
    scheduleBrowserTimeout() {
      return 0;
    },
    scheduleBrowserAnimationFrame(callback) {
      scheduledAnimationFrames.push(callback);
      return scheduledAnimationFrames.length;
    },
    pollStatus() {},
    fetchAndRender(endpoint) {
      fetchedEndpoint = endpoint;
    },
    hideVersionContextMenu() {},
    hideStatusContextMenu() {},
    hideLooseTracksContextMenu() {},
    showVersionContextMenu() {},
    showStatusContextMenu() {},
    hideAlbumCardContextMenu() {},
    hideAlbumCardContextMenuOnScroll() {},
    showAlbumCardContextMenu() {},
    getIndexedAlbum() {
      return null;
    },
    persistPlayerState() {},
    flushListenSessionOnUnload() {},
    initPlaybackOwnershipCoordinator() {},
    attachModalEvents() {},
    initRatingsAndLove() {},
    attachCoverLookupModalEvents() {},
    attachCoverLookupDeleteConfirmEvents() {},
    attachUtilityModalEvents() {},
    attachRepairConfirmEvents() {},
    attachPlayerEvents() {},
    showToast() {},
    updatePlayerUi() {},
    console,
  };

  vm.createContext(context);
  vm.runInContext(viewValueHelperSource, context, { filename: viewValueHelperPath });
  vm.runInContext(helperSource, context, { filename: helperPath });

  if (pagedRoot) {
    assert.equal(initialRefreshBegins, 0);
    assert.equal(fetchedEndpoint, null, 'complete root page must not trigger full hydration');
    assert.equal(context.state.awaitingInitialDataRefresh, false);
    while (scheduledAnimationFrames.length) scheduledAnimationFrames.shift()();
    assert.equal(pageChecks, 0, 'the bounded viewport fill waits until the browser is idle after the first render');
    assert.equal(continuationHolds, 1, 'only the bounded viewport fill is held for the initial render');
    assert.equal(completedViews.length, 1);
  } else {
    assert.equal(initialRefreshBegins, 1);
    assert.equal(fetchedEndpoint, '/view-data?artist=Broadcast');
    assert.equal(completedViews.length, 0);
    assert.equal(scheduledAnimationFrames.length, 0);
    assert.equal(continuationHolds, 0);
  }
});
}

for (const settings of ['', '?settings=appearance']) {
  test(`standalone Settings entry opens Appearance only when requested: ${settings}`, () => {
    const calls = [];
    const entry = helperSource.slice(helperSource.indexOf('// Standalone admin pages link'));
    vm.runInNewContext(entry, {
      URL, window: { location: { href: 'https://albumhaven.example/' + settings } },
      setUtilityActiveTab: tab => calls.push(tab),
      openUtilityModal: () => calls.push('open'),
    });
    assert.deepEqual(calls, settings ? ['appearance', 'open'] : []);
  });
}

// Request-capture contract (tests/ci/bounded-interactions.json): startup hydration resolves its
// endpoint with the real view URL helpers and requests it once; a blank Home endpoint resolves to
// /home-data, never /view-data. fetchAndRender passes these API URLs to fetch unchanged.
const { assertRequestOwnership } = require('../helpers/bounded-interaction-counter');
const { createRequestCapture, measureInteractionContract } = require('../helpers/request-capture');

test('request capture: startup hydration requests its own view endpoint once', async () => {
  const id = 'js:runtime/bootstrap-init.js#runHydration';
  const viewStateHelpersPath = path.join(path.dirname(helperPath), 'view-state-helpers.js');
  const startups = [
    { startupHydrationEndpoint: '', startupHydrationFollowupEndpoint: '', startupHydrationTier: 'full' },
    { startupHydrationEndpoint: '/view-data?payload_tier=sidebar', view: { surface_request: 'albums' } },
    { selectedArtist: 'Broadcast', startupHydrationEndpoint: '/view-data?root_sidebar=1&artist=Broadcast', startupHydrationFollowupEndpoint: '', startupHydrationTier: 'full', renderedGalleryMarkup: true },
  ];
  await measureInteractionContract(id, {
    setup: albums => ({ albums, capture: createRequestCapture(() => true), harnesses: [] }),
    // Each startup is built just before its first hydration; the repeat re-fires its hydration timers.
    act({ albums, capture, harnesses }, pass) {
      const before = capture.requests.length;
      for (const [index, startup] of startups.entries()) {
        harnesses[index] ??= createDelayedStartupHydrationHarness({
          ...startup,
          prepare(context) {
            context.URLSearchParams = URLSearchParams;
            vm.runInContext(fs.readFileSync(viewStateHelpersPath, 'utf8'), context, { filename: viewStateHelpersPath });
            Object.assign(context.state.view, startup.view);
            context.state.view.artist_groups = Array.from({ length: albums }, (_, item) => ({ artist: `Artist ${item}`, albums: [{ key: `album-${item}` }] }));
            context.fetchAndRender = endpoint => capture.fetch(endpoint);
          },
        });
        for (const { callback, delayMs } of harnesses[index].scheduledTimeouts) if (delayMs === 0) callback();
      }
      const urls = capture.urls().slice(before);
      if (pass === 1) {
        assert.deepEqual(urls, ['/home-data', '/view-data?payload_tier=sidebar', '/view-data?root_sidebar=1&artist=Broadcast']);
        assertRequestOwnership(urls.slice(0, 1), { allowed: ['/home-data'], forbidden: ['/view-data'] }, 'Home');
      }
      return { requests: urls };
    },
  });
});

// The page learns that its address was never kept from the copy marker the worker wrote into the document
// (app-copy-worker.js, standInCopy). app-copy.js reads the same marker, but it is a request of its own and
// can fail alone: the unreachable view must not depend on it.
function startAtAddress({ marker, appCopy }) {
  const href = 'http://localhost:5000/?artist=Broadcast';
  const applied = [];
  const asked = [];
  createDelayedStartupHydrationHarness({
    prepare(context) {
      const { pathname, search, origin } = new URL(href);
      Object.assign(context.window.location, { href, pathname, search, origin });
      if (appCopy) context.window.AlbumHavenAppCopy = appCopy;
      context.document.querySelector = selector => (
        marker && selector === 'meta[name="album-haven-app-copy"]'
          ? { getAttribute: name => (name in marker ? marker[name] : null) } : null);
      context.applyUnreachableView = url => applied.push(url);
      context.fetchAndRender = (address) => { asked.push(address); return Promise.resolve(); };
    },
  });
  return { href, applied, asked: asked.filter(address => address === '/?artist=Broadcast') };
}

test('a page marked as standing in for an address never kept shows the unreachable view without app-copy.js', () => {
  const { href, applied, asked } = startAtAddress({ marker: { content: 'cache', 'data-view-missing': '1' } });

  assert.deepEqual(applied, [href]);
  assert.equal(asked.length, 1);
});

test('app-copy.js saying the address was never kept still shows the unreachable view', () => {
  const { href, applied, asked } = startAtAddress({ appCopy: { viewMissing: true, onServerAnswer() {} } });

  assert.deepEqual(applied, [href]);
  assert.equal(asked.length, 1);
});

for (const [name, marker] of [
  ['no copy marker', null],
  ['a kept copy of this address', { content: 'cache' }],
  ['the server\'s own page', { content: 'network', 'data-view-missing': '1' }],
]) {
  test(`a page with ${name} applies no unreachable view`, () => {
    for (const appCopy of [null, { viewMissing: false, onServerAnswer() {} }]) {
      const { applied, asked } = startAtAddress({ marker, appCopy });

      assert.deepEqual(applied, []);
      assert.equal(asked.length, 0);
    }
  });
}

test('request capture: a page started offline for an address never kept asks for its own view once', async () => {
  const id = 'js:runtime/bootstrap-init.js#<top-level>#viewMissing';
  const runtimeDir = path.dirname(helperPath);
  const helpers = ['view-state-helpers.js', 'browser-navigation-helpers.js'].map(name => path.join(runtimeDir, name));
  const addresses = [
    { viewMissing: true, href: 'http://localhost:5000/?artist=Broadcast' },
    { viewMissing: true, href: 'http://localhost:5000/' },
    { viewMissing: false, href: 'http://localhost:5000/?artist=Broadcast' },
  ];
  await measureInteractionContract(id, {
    setup: albums => ({ albums, capture: createRequestCapture(() => Promise.resolve()) }),
    // Each pass starts the three pages again.
    act({ albums, capture }, pass) {
      const before = capture.requests.length;
      for (const { viewMissing, href } of addresses) {
        createDelayedStartupHydrationHarness({
          prepare(context) {
            context.URLSearchParams = URLSearchParams;
            for (const file of helpers) vm.runInContext(fs.readFileSync(file, 'utf8'), context, { filename: file });
            const { pathname, search, origin } = new URL(href);
            Object.assign(context.window.location, { href, pathname, search, origin });
            context.window.AlbumHavenAppCopy = { viewMissing, onServerAnswer() {} };
            context.applyUnreachableView = () => {};
            context.state.view.artist_groups = Array.from({ length: albums }, (_, index) => ({ artist: `Artist ${index}`, albums: [{ key: `album-${index}` }] }));
            // fetchAndRender resolves a page address to its API URL this way, then fetches it once.
            context.fetchAndRender = address => capture.fetch(context.buildApiUrl(context.parseBrowserUrlState(address)));
          },
        });
      }
      const urls = capture.urls().slice(before);
      if (pass === 1) {
        assert.equal(urls.length, 2);
        assert.ok(urls.every(url => url.startsWith('/view-data') || url.startsWith('/home-data')), urls.join(' '));
        assert.match(urls[0], /artist=Broadcast/);
      }
      return { requests: urls };
    },
  });
});
