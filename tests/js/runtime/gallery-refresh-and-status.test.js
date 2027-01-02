const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const helperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'gallery-refresh-and-status.js');
const helperSource = fs.readFileSync(helperPath, 'utf8');
const { createGalleryRefreshContext: createContext } = require('../helpers/gallery-refresh-context');

test('a stale gallery projection does not count applying inventory revision', async () => {
  const { context, pendingRequests } = createContext();
  context.state.ui.appliedViewInventoryMutationRevision = 12;

  const refresh = context.fetchAndRender('/view-data?surface=albums', false, {
    preserveScroll: true,
  });
  pendingRequests[0].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    inventory_mutation_revision: 13,
    gallery_page: { projection_stale: true },
  });
  await refresh;

  assert.equal(context.state.ui.appliedViewInventoryMutationRevision, 12);
  assert.equal(context.state.view.artist_groups[0].albums[0].identity_revision, undefined);
});

test('FTC-SEARCH-NAV-031: a stale gallery is fetched again by an idle poll though the revision stays', async () => {
  const { context, calls, pendingRequests } = createContext();
  let now = 1_000_000;
  vm.runInContext('Date', context).now = () => now;
  context.buildApiUrl = () => '/view-data?surface=albums';
  const idle = { scan_in_progress: false, relations_in_progress: false, covers_in_progress: false };
  // The page loads after the watcher's revision: status will never report a newer one.
  context.state.status = { ...idle, inventory_mutation_revision: 2 };

  const load = context.fetchAndRender('/view-data?surface=albums&omit_sidebar=1', false, { preserveScroll: true });
  pendingRequests[0].resolveWith({
    artist_groups: [{ artist: 'Watcher Artist One', albums: [{ key: 'one' }] }],
    inventory_mutation_revision: 2,
    gallery_page: { projection_stale: true },
  });
  await load;
  assert.equal(context.state.ui.staleProjectionViewRefreshDueAt, now + 3000);

  // A poll before the first back-off step asks nothing more.
  const early = context.pollStatus();
  pendingRequests[1].resolveWith({ ...idle, inventory_mutation_revision: 2 });
  await early;
  for (let attempt = 0; attempt < 5; attempt += 1) await flushMicrotasks();
  assert.equal(pendingRequests.length, 2);

  now += 3000;
  const due = context.pollStatus();
  pendingRequests[2].resolveWith({ ...idle, inventory_mutation_revision: 2 });
  for (let attempt = 0; attempt < 10 && pendingRequests.length < 4; attempt += 1) await flushMicrotasks();
  assert.equal(pendingRequests.length, 4, 'the due idle poll asks for the view again');
  pendingRequests[3].resolveWith({
    artist_groups: [
      { artist: 'Watcher Artist One', albums: [{ key: 'one' }] },
      { artist: 'Watcher Artist Two', albums: [{ key: 'two' }] },
    ],
    inventory_mutation_revision: 2,
    gallery_page: { projection_stale: false },
  });
  await due;

  assert.deepEqual(calls.fetchRequests.map(request => request.url).slice(1, 3), ['/status', '/status']);
  assert.deepEqual(context.state.view.artist_groups.map(group => group.artist), ['Watcher Artist One', 'Watcher Artist Two']);
  assert.equal(context.state.ui.pendingInventoryMutationViewRefresh, false);
  assert.equal(context.state.ui.staleProjectionViewRefreshCount, 0);
  assert.equal(context.state.ui.staleProjectionViewRefreshDueAt, null);
});

test('RESCAN-DUPLICATE-MARKER: cards whose duplicate state is settling are fetched again by an idle poll', async () => {
  const { context, pendingRequests } = createContext();
  let now = 1_000_000;
  vm.runInContext('Date', context).now = () => now;
  context.buildApiUrl = () => '/view-data?surface=albums';
  const idle = { scan_in_progress: false, relations_in_progress: false, covers_in_progress: false };
  // The rescan's completion refresh: its revision is current, but the background pass has not evaluated the
  // new pair yet, so nothing else would ask again.
  context.state.status = { ...idle, inventory_mutation_revision: 5 };

  const load = context.fetchAndRender('/view-data?surface=albums', false, { preserveScroll: true });
  pendingRequests[0].resolveWith({
    artist_groups: [{ artist: 'Pair', albums: [
      { key: 'one', has_duplicate_files: false, duplicate_state_pending: true },
      { key: 'two', has_duplicate_files: false, duplicate_state_pending: true },
    ] }],
    inventory_mutation_revision: 5,
    gallery_page: { projection_stale: false },
  });
  await load;
  assert.equal(context.state.ui.staleProjectionViewRefreshDueAt, now + 3000);

  now += 3000;
  const due = context.pollStatus();
  pendingRequests[1].resolveWith({ ...idle, inventory_mutation_revision: 5 });
  for (let attempt = 0; attempt < 10 && pendingRequests.length < 3; attempt += 1) await flushMicrotasks();
  assert.equal(pendingRequests.length, 3, 'the due idle poll asks for the cards again');
  pendingRequests[2].resolveWith({
    artist_groups: [{ artist: 'Pair', albums: [
      { key: 'one', has_duplicate_files: true },
      { key: 'two', has_duplicate_files: true },
    ] }],
    inventory_mutation_revision: 5,
    gallery_page: { projection_stale: false },
  });
  await due;

  assert.deepEqual(context.state.view.artist_groups[0].albums.map(album => album.has_duplicate_files), [true, true]);
  assert.equal(context.state.ui.staleProjectionViewRefreshDueAt, null);
});

test('a gallery that stays stale is refetched six times, each wait twice as long', async () => {
  const { context, pendingRequests } = createContext();
  const now = 1_000_000;
  vm.runInContext('Date', context).now = () => now;
  const staleResponse = {
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    inventory_mutation_revision: 2,
    gallery_page: { projection_stale: true },
  };
  const delays = [];
  for (let index = 0; index < 7; index += 1) {
    context.state.ui.staleProjectionViewRefreshDueAt = null;
    const applied = context.fetchAndRender('/view-data?surface=albums', false, { preserveScroll: true });
    pendingRequests[index].resolveWith(staleResponse);
    await applied;
    delays.push(context.state.ui.staleProjectionViewRefreshDueAt === null
      ? null : context.state.ui.staleProjectionViewRefreshDueAt - now);
  }

  assert.deepEqual(delays, [3000, 6000, 12000, 24000, 48000, 96000, null]);
  assert.equal(Boolean(context.state.ui.pendingInventoryMutationViewRefresh), false);
});

const galleryEventHandlersPath = path.join(path.dirname(helperPath), 'bootstrap-gallery-event-handlers.js');
const galleryEventHandlersSource = fs.readFileSync(galleryEventHandlersPath, 'utf8');
const tagMutationSource = fs.readFileSync(path.join(path.dirname(helperPath), 'utility-list-builders.js'), 'utf8');

function createSearchOwnerContext() {
  const fixture = createContext();
  const { context } = fixture;
  context.window = { location: { pathname: '/', search: '' } };
  context.state.gallery = {};
  vm.runInContext(galleryEventHandlersSource, context, { filename: galleryEventHandlersPath });
  context.clearPendingSelectedArtistReconcile = () => {};
  context.clearPendingGallerySearchCommit = () => {};
  context.updateGallerySearchDraftQuery = query => (context.state.ui.searchDraftQuery = query);
  context.withActiveGallerySources = view => ({ ...view });
  context.deepCloneJson = value => JSON.parse(JSON.stringify(value));
  context.buildApiUrl = (view, options = {}) => '/view-data?q=' + encodeURIComponent(view.query || '')
    + (options.payloadTier ? '&payload_tier=' + options.payloadTier : '');
  context.state.view = { ...context.state.view, query: '', selected_artist: '' };
  return fixture;
}

for (const equivalentTopology of [false, true]) {
test(`new search resets the viewport only when full results apply (equivalent topology: ${equivalentTopology})`, async () => {
  const { context, calls, pendingRequests, runtimeRenderView } = createSearchOwnerContext();
  const previousGroups = [{ artist: 'Neal Morse', albums: [{ key: 'neal::old', name: 'Old' }] }];
  const nextGroups = equivalentTopology
    ? previousGroups
    : [{ artist: 'Transatlantic', albums: [{ key: 'transatlantic::new', name: 'New' }] }];
  context.state.view = {
    ...context.state.view, query: 'Neal Morse', selected_artist: 'Neal Morse',
    artist_groups: previousGroups, primary_artist_groups: previousGroups, family_artist_groups: [],
  };
  const previousView = context.state.view;
  const renders = [];
  context.renderView = runtimeRenderView;
  context.renderArtistGroups = options => renders.push(options);
  context.commitGallerySearchQuery('transatlantic');
  assert.equal(pendingRequests.length, 1);
  assert.equal(context.state.view, previousView);
  assert.equal(context.state.ui.pendingViewTransition, true);
  assert.equal(context.state.ui.pendingGallerySearch, true);
  assert.equal(renders.length, 0, 'pending search must keep the existing viewport');
  pendingRequests[0].resolveWith({
    query: 'transatlantic', selected_artist: nextGroups[0].artist, payload_tier: 'full',
    artist_groups: nextGroups, primary_artist_groups: nextGroups, family_artist_groups: [],
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(renders.length, 1, 'the completed new query must reach the viewport renderer');
  assert.equal(renders[0].preserveScroll, false, 'new results must start at the primary artist');
  assert.equal(context.state.view.payload_tier, 'full');
  assert.equal(context.state.ui.pendingGallerySearch, false);
});
}

test('same-query preserve-scroll response retains mounted children for scroll deferral', async () => {
  const { context, calls, pendingRequests } = createSearchOwnerContext();
  const previousGroups = [{
    artist: 'Neal Morse',
    albums: [
      { key: 'neal::testimony', name: 'Testimony' },
      { key: 'neal::one', name: 'One' },
    ],
  }];
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    artist_groups: previousGroups,
  };

  const refresh = context.fetchAndRender('/view-data?q=Neal%20Morse', false, {
    preserveScroll: true,
    restartIfSameUrl: true,
  });
  pendingRequests[0].resolveWith({
    query: 'Neal Morse',
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal::testimony', name: 'Testimony' }],
    }],
    payload_tier: 'full',
    inventory_mutation_revision: 13,
  });
  await refresh;

  assert.equal(calls.renderView.length, 1);
  assert.equal(calls.renderView[0].preserveMountedGallery, undefined);
  assert.equal(calls.renderView[0].preserveMountedGalleryChildren, true);
  assert.equal(context.state.ui.appliedViewInventoryMutationRevision, 13);
  assert.equal(
    context.state.view.artist_groups[0].albums[0].identity_revision,
    13,
    'rendered cards retain the inventory revision that produced their identity',
  );
});

test('foreground view consumes a deferred inventory refresh at the revision it applies', async () => {
  const { context, calls, pendingRequests } = createSearchOwnerContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 12,
  };
  context.state.ui.pendingInventoryMutationViewRefresh = true;

  const foreground = context.fetchAndRender('/view-data?artist=Neal%20Morse&omit_sidebar=1', false);
  pendingRequests[0].resolveWith({
    artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'neal::testimony' }] }],
    payload_tier: 'full',
    inventory_mutation_revision: 13,
  });
  await foreground;

  const status = context.pollStatus();
  pendingRequests[1].resolveWith({
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 13,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }
  if (pendingRequests[2]) {
    pendingRequests[2].resolveWith({
      artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'neal::testimony' }] }],
      payload_tier: 'full',
      inventory_mutation_revision: 13,
    });
  }
  await status;

  assert.deepEqual(calls.fetchRequests.map(request => request.url), [
    '/view-data?artist=Neal%20Morse&omit_sidebar=1',
    '/status',
  ]);
  assert.equal(context.state.ui.pendingInventoryMutationViewRefresh, false);
});

test('background refresh replays an automatic search without narrowing it to the top artist', async () => {
  const { context } = createContext();
  const requestedViews = [];
  context.state.view = {
    ...context.state.view,
    query: 'ремиксы',
    selected_artist: 'ДДТ',
    search_context: { selected_artist_source: 'auto_top_match' },
  };
  context.buildApiUrl = (view) => {
    requestedViews.push(JSON.parse(JSON.stringify(view)));
    return '/view-data';
  };
  context.fetchAndRender = async () => true;

  assert.equal(await context.refreshCurrentViewAfterBackgroundCompletion(), true);
  assert.equal(requestedViews[0].query, 'ремиксы');
  assert.equal(requestedViews[0].selected_artist, '');

  context.state.view.search_context.selected_artist_source = 'requested_artist';
  assert.equal(await context.refreshCurrentViewAfterBackgroundCompletion(), true);
  assert.equal(requestedViews[1].selected_artist, 'ДДТ');
});

// FTC-MBID-001 (MBD1-04): only the artist lookup poll redrew the open panel, so fresh data any other refresh
// brought stayed unseen in it.
test('every applied background refresh redraws the open artist panel after its layout settles', async () => {
  const { context } = createContext();
  const openArtistInfo = { key: 'artist:Selected Voice' };
  const lifecycle = [];
  let frame = null;
  let applied = true;
  context.captureOpenGalleryArtistInfo = () => { lifecycle.push('capture'); return openArtistInfo; };
  context.fetchAndRender = async () => { lifecycle.push('reload'); return applied; };
  context.scheduleBrowserAnimationFrame = (callback) => { lifecycle.push('schedule'); frame = callback; return 1; };
  context.restoreOpenGalleryArtistInfo = (captured) => { assert.equal(captured, openArtistInfo); lifecycle.push('restore'); };

  await context.refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true });
  assert.deepEqual(lifecycle, ['capture', 'reload', 'schedule']);
  frame();
  assert.deepEqual(lifecycle, ['capture', 'reload', 'schedule', 'restore']);

  // Opened while the refresh ran, it still shows the view before it.
  context.captureOpenGalleryArtistInfo = () => null;
  context.refreshOpenGalleryArtistInfo = () => { lifecycle.push('redraw'); };
  lifecycle.length = 0;
  await context.refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true });
  frame();
  assert.deepEqual(lifecycle, ['reload', 'schedule', 'redraw']);

  lifecycle.length = 0;
  applied = false;
  await context.refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true });
  assert.deepEqual(lifecycle, ['reload'], 'a refresh that was not applied leaves the panel alone');
});

// FTC-TAGS-043: a refresh that does not preserve scroll swaps the gallery for the library loader until its
// payload arrives; a pending tag edit settling in the background refreshes in place, so the gallery stays shown.
test('an in-place background refresh keeps the gallery shown while it loads; a plain one shows the loader', async () => {
  for (const [options, expectedTransition] of [[{ preserveScroll: true }, false], [undefined, true]]) {
    const { context, calls, pendingRequests } = createContext();
    context.state.view = { ...context.state.view, selected_artist: 'E2E Rarity Artist' };
    const refresh = context.refreshCurrentViewAfterBackgroundCompletion(options);
    for (let attempt = 0; attempt < 5 && !pendingRequests.length; attempt += 1) await flushMicrotasks();
    assert.equal(pendingRequests.length, 1);
    assert.equal(Boolean(context.state.ui.pendingViewTransition), expectedTransition, JSON.stringify(options));
    assert.equal(calls.renderLibraryLoader.some((payload) => payload?.transition_in_progress === true), expectedTransition);
    pendingRequests[0].resolveWith({ artist_groups: [{ artist: 'E2E Rarity Artist', albums: [{ key: 'album' }] }] });
    await refresh;
  }
});

// FTC-IAR-W17 (hosted runs 49866077365, 49881613284): back online, a page from the app's copy read all three saved
// Sources but kept the empty New Arrivals answer. Reconnecting had already started a background refresh for New
// Arrivals alone, and the refresh for the saved Sources stood down behind it.
test('a background refresh stands down while a view request is in flight, unless it replaces one the page sent itself', async () => {
  const { context } = createContext();
  const loads = [];
  context.buildApiUrl = () => '/view-data?category=main_library&category=new_arrivals&category=hoard';
  context.fetchAndRender = async (url, push, options) => { loads.push({ url, push, options }); return true; };
  context.state.busy = true;
  context.state.ui.activeViewRequestUrl = '/view-data?artist=Chosen';
  context.state.ui.activeViewRequestStartupRefresh = false;
  assert.equal(await context.refreshCurrentViewAfterBackgroundCompletion({ replaceInFlight: true }), false,
    'a request the user started is never replaced');
  context.state.ui.activeViewRequestUrl = '/view-data?category=new_arrivals&payload_tier=full';
  context.state.ui.activeViewRequestBackgroundRefresh = true;

  assert.equal(await context.refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true }), false);
  assert.equal(loads.length, 0);

  assert.equal(await context.refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true, replaceInFlight: true }), true);
  assert.equal(loads.length, 1);
  assert.equal(loads[0].url, '/view-data?category=main_library&category=new_arrivals&category=hoard');
  assert.equal(loads[0].push, false);
  assert.equal(loads[0].options.preserveScroll, true);
  assert.equal('replaceInFlight' in loads[0].options, false, 'the option is not passed on to the render');
  assert.equal(loads[0].options.backgroundRefresh, true, 'its own request is marked as the page\'s');

  loads.length = 0;
  context.state.ui.activeViewRequestBackgroundRefresh = false;
  context.state.ui.activeViewRequestStartupRefresh = true;
  assert.equal(await context.refreshCurrentViewAfterBackgroundCompletion({ replaceInFlight: true }), true,
    'the page\'s start-up request is replaced too');
  context.state.ui.pendingViewRequest = { url: '/view-data?artist=Clicked' };
  assert.equal(await context.refreshCurrentViewAfterBackgroundCompletion({ replaceInFlight: true }), false,
    'a click waiting behind the page\'s request is never replaced');
  assert.equal(loads.length, 1);
});

test('post-scan search refresh rejects a transient active-scan snapshot', async () => {
  const { context, calls, pendingRequests } = createSearchOwnerContext();
  const scheduledRetries = [];
  const previousGroups = [{
    artist: 'Neal Morse',
    albums: [
      { key: 'neal::testimony', name: 'Testimony' },
      { key: 'neal::one', name: 'One' },
    ],
  }];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledRetries.push({ callback, delayMs });
    return scheduledRetries.length;
  };
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    artist_groups: previousGroups,
    album_count: 2,
  };
  context.state.ui.pendingScanCompletionViewRefresh = true;

  const refresh = context.dispatchPendingScanCompletionViewRefresh();
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    query: 'Neal Morse',
    artist_groups: [],
    album_count: 0,
    view_data_source: 'transient_scan_state',
  });
  await refresh;

  assert.equal(calls.applyViewPayload.length, 0);
  assert.equal(context.state.view.artist_groups, previousGroups);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, true);
  assert.deepEqual(scheduledRetries.map(({ delayMs }) => delayMs), [1000]);
});

for (const initialContext of ['root', 'requested_artist', 'mobile_utility']) {
test(`repeated Enter while search is pending preserves the active result owner (${initialContext})`, async () => {
  const { context, calls, pendingRequests } = createSearchOwnerContext();
  let mobilePageActive = false;
  let mobileNavigations = 0;
  context.hasActiveMobilePage = () => mobilePageActive;
  context.prepareMobileGallerySearch = () => {
    if (mobilePageActive) mobileNavigations += 1;
    mobilePageActive = false;
    return true;
  };
  if (initialContext === 'requested_artist') {
    context.state.view.selected_artist = 'The Neal Morse Band';
    context.state.view.search_context = { selected_artist_source: 'requested_artist' };
  }
  context.scheduleGallerySearchCommit('Devin', { immediate: true });
  assert.equal(pendingRequests.length, 1);
  mobilePageActive = initialContext === 'mobile_utility';
  context.scheduleGallerySearchCommit('Devin', { immediate: true });
  assert.equal(pendingRequests.length, initialContext === 'root' ? 1 : 2);
  assert.equal(pendingRequests[0].options.signal.aborted, initialContext !== 'root');
  pendingRequests.at(-1).resolveWith({ query: 'Devin', artist_groups: [], payload_tier: 'full' });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.state.view.query, 'Devin');
  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(mobilePageActive, false);
  assert.equal(mobileNavigations, initialContext === 'mobile_utility' ? 1 : 0);
});
}

test('empty Enter during a pending search cancels the request and retains the root view', async () => {
  const { context, calls, pendingRequests } = createSearchOwnerContext();
  const rootView = context.state.view;
  context.scheduleGallerySearchCommit('Devin', { immediate: true });
  assert.equal(pendingRequests.length, 1);
  context.scheduleGallerySearchCommit('', { immediate: true });
  assert.equal(pendingRequests[0].options.signal.aborted, true);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.state.view, rootView);
  assert.equal(calls.applyViewPayload.length, 0);
});

test('search uses one request and applies its complete payload', async () => {
  const { context, calls, pendingRequests } = createSearchOwnerContext();
  context.commitGallerySearchQuery('Devin');
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/view-data?q=Devin');
  assert.equal(context.state.ui.activeViewRequestId, 1);
  assert.equal(calls.applyViewPayload.length, 0);
  pendingRequests[0].resolveWith({ query: 'Devin', artist_groups: [], payload_tier: 'full' });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(context.state.view.payload_tier, 'full');
});

test('a source refresh keeps the selected artist when the scoped tree no longer lists it', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Hoard only artist',
    all_artists_active: false,
  };

  const refresh = context.fetchAndRender(
    '/view-data?artist=Hoard%20only%20artist&category=new_arrivals&root_sidebar=1',
    false,
    { revealSidebarSelection: true },
  );
  pendingRequests[0].resolveWith({
    selected_artist: 'Hoard only artist',
    album_count: 0,
    artist_groups: [],
    artists_sidebar: [{ artist: 'New arrivals artist', count: 1 }],
  });

  assert.equal(await refresh, true);
  assert.equal(pendingRequests.length, 1);
  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(context.state.view.selected_artist, 'Hoard only artist');
  assert.deepEqual(context.state.view.artists_sidebar.map(item => item.artist), ['New arrivals artist']);
});

test('superseding a search aborts its request', async () => {
  const { context, calls, pendingRequests } = createContext();
  const obsolete = context.fetchAndRender('/view-data?q=Devin', true);
  assert.equal(pendingRequests.length, 1);
  const current = context.fetchAndRender('/view-data?q=Neal', true);
  assert.equal(pendingRequests[0].options.signal.aborted, true);
  assert.equal(await obsolete, false);
  pendingRequests[1].resolveWith({ query: 'Neal', artist_groups: [] });
  assert.equal(await current, true);
  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(context.state.view.query, 'Neal');
});

test('failed search preserves the view', async () => {
  const { context, calls, pendingRequests } = createContext();
  const previousView = context.state.view;
  const request = context.fetchAndRender('/view-data?q=Devin', true);
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].rejectWith(new Error('search failed'));
  await assert.rejects(request, /search failed/);
  assert.equal(context.state.view, previousView);
  assert.equal(calls.applyViewPayload.length, 0);
});

test('a deferred gallery refresh cannot overwrite a newer optimistic tag mutation', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(tagMutationSource, context);
  const album = { key: 'artist::release', name: 'Release', album_artist: 'Artist', tracks: [] };
  const staleRefresh = context.fetchAndRender('/view-data', false);
  const navigationRevision = context.state.ui.viewStateRevision;
  assert.equal(context.state.ui.pendingViewTransition, true);
  context.claimTagEditViewMutation(album, ['owned-track.mp3'], {
    'owned-track.mp3': { album: 'Release' },
  });
  const optimisticView = { artist_groups: [{ artist: 'Artist', albums: [{ ...album, track_count_preview: 16 }] }] };
  context.state.view = optimisticView;
  pendingRequests[0].resolveWith({ artist_groups: [{ artist: 'Artist', albums: [{ ...album, track_count_preview: 13 }] }] });
  assert.equal(await staleRefresh, false);
  assert.equal(context.state.view, optimisticView);
  assert.equal(calls.applyViewPayload.length, 0);
  assert.equal(context.state.busy, false);
  assert.equal(context.state.ui.pendingViewTransition, false);
  assert.equal(context.state.ui.activeViewRequestController, null);
  assert.equal(context.state.ui.activeViewRequestUrl, '');
  assert.equal(context.state.ui.viewStateRevision, navigationRevision);
  const canonicalRefresh = context.fetchAndRender('/view-data', false, { preserveScroll: true });
  pendingRequests[1].resolveWith(optimisticView);
  assert.equal(await canonicalRefresh, true);
  assert.equal(calls.applyViewPayload.length, 1);
});

test('opening a tag editor does not invalidate an in-flight gallery refresh', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(tagMutationSource, context);
  const refresh = context.fetchAndRender('/view-data', false, { preserveScroll: true });
  context.claimTagEditViewMutation({ key: 'artist::release', tracks: [] });
  pendingRequests[0].resolveWith({ artist_groups: [] });
  assert.equal(await refresh, true);
  assert.equal(calls.applyViewPayload.length, 1);
});

test('a canonical same-URL refresh replaces a request from before an optimistic edit', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(tagMutationSource, context);
  const staleRefresh = context.fetchAndRender('/view-data', false);
  context.claimTagEditViewMutation({ key: 'artist::release', tracks: [] }, ['owned.mp3'], {
    'owned.mp3': { album: 'Release' },
  });
  const canonicalRefresh = context.fetchAndRender('/view-data', false);
  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[0].options.signal.aborted, true);
  await staleRefresh;
  assert.equal(context.state.busy, true);
  assert.equal(context.state.ui.pendingViewTransition, true);
  pendingRequests[1].resolveWith({ artist_groups: [], album_count: 16 });
  assert.equal(await canonicalRefresh, true);
  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(context.state.busy, false);
});

test('a noninterrupting canonical same-URL refresh queues behind an obsolete mutation epoch', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(tagMutationSource, context);
  const staleRefresh = context.fetchAndRender('/view-data', false);
  context.claimTagEditViewMutation({ key: 'artist::release', tracks: [] }, ['owned.mp3'], {
    'owned.mp3': { album: 'Release' },
  });
  assert.equal(await context.fetchAndRender('/view-data', false, { interruptCurrent: false }), false);
  assert.equal(pendingRequests[0].options.signal.aborted, false);
  assert.equal(context.state.ui.pendingViewRequest.url, '/view-data');
  pendingRequests[0].resolveWith({ artist_groups: [], album_count: 13 });
  await staleRefresh;
  assert.equal(pendingRequests.length, 2);
  assert.equal(calls.applyViewPayload.length, 0);
  pendingRequests[1].resolveWith({ artist_groups: [], album_count: 16 });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.applyViewPayload.length, 1);
  assert.equal(context.state.busy, false);
});
const responseStateHelperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'response-state-helpers.js');
const responseStateHelperSource = fs.readFileSync(responseStateHelperPath, 'utf8');
const viewValueHelperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'view-value-helpers.js');
const viewValueHelperSource = fs.readFileSync(viewValueHelperPath, 'utf8');

test('fetchAndRender rejects JSON HTTP errors without applying their payload', async () => {
  const { context, calls, pendingRequests } = createContext();
  const request = context.fetchAndRender('/view-data?q=failed', false);

  pendingRequests[0].resolveWith({
    responseOk: false,
    ok: true,
    status: 503,
    error: 'Search unavailable',
    artist_groups: [{ artist: 'Stale', albums: [{ key: 'stale' }] }],
  });

  await assert.rejects(request, /Search unavailable/);
  assert.equal(calls.applyViewPayload.length, 0);
});

for (const pendingCode of ['search_projection_pending', 'gallery_projection_pending']) {
test(`pending search retries and applies only the recovered payload (${pendingCode})`, async () => {
  const { context, pendingRequests, calls } = createContext();
  const timers = [];
  context.setTimeout = (callback) => { timers.push(callback); return timers.length; };
  const request = context.fetchAndRender('/view-data?q=recover', false);
  pendingRequests[0].resolveWith({ status: 503, ok: false, code: pendingCode });
  await new Promise(setImmediate);
  assert.equal(calls.applyViewPayload.length, 0);
  assert.equal(timers.length, 1);
  timers.shift()();
  await new Promise(setImmediate);
  assert.equal(pendingRequests.length, 2);
  const payload = { query: 'recover', artist_groups: [] };
  pendingRequests[1].resolveWith(payload);
  await request;
  assert.deepEqual(calls.applyViewPayload, [payload]);
});

test(`pending search cancellation clears its retry timer without another request (${pendingCode})`, async () => {
  const { context, pendingRequests } = createContext();
  const controller = new AbortController();
  const cleared = [];
  context.setTimeout = () => 17;
  context.clearTimeout = (timer) => cleared.push(timer);
  const request = context.fetchRetryingPendingProjection('/view-data?q=old', { signal: controller.signal });
  pendingRequests[0].resolveWith({ status: 503, ok: false, code: pendingCode });
  await new Promise(setImmediate);
  controller.abort();
  await assert.rejects(request, { name: 'AbortError' });
  assert.deepEqual(cleared, [17]);
  assert.equal(pendingRequests.length, 1);
});

test(`a superseding query cancels pending recovery and never applies the old search (${pendingCode})`, async () => {
  const { context, pendingRequests, calls } = createContext();
  const timers = [];
  const cleared = [];
  context.setTimeout = (callback) => { timers.push(callback); return timers.length; };
  context.clearTimeout = (timer) => cleared.push(timer);
  const oldRequest = context.fetchAndRender('/view-data?q=old', false);
  pendingRequests[0].resolveWith({ status: 503, ok: false, code: pendingCode });
  await new Promise(setImmediate);
  const newRequest = context.fetchAndRender('/view-data?q=new', false);
  await new Promise(setImmediate);
  assert.equal(pendingRequests.length, 2);
  const payload = { query: 'new', artist_groups: [] };
  pendingRequests[1].resolveWith(payload);
  await Promise.all([oldRequest, newRequest]);
  assert.deepEqual(calls.applyViewPayload, [payload]);
  assert.deepEqual(cleared, [1]);
});

test(`pending search recovery stops retrying at its deadline (${pendingCode})`, async () => {
  const { context, pendingRequests } = createContext();
  let now = 0;
  context.Date = { now: () => now };
  context.setTimeout = (callback) => {
    now += 60000;
    queueMicrotask(callback);
    return 1;
  };
  const request = context.fetchRetryingPendingProjection('/view-data?q=missing', {});
  pendingRequests[0].resolveWith({ status: 503, ok: false, code: pendingCode });
  await new Promise(setImmediate);
  assert.equal(pendingRequests.length, 2);
  pendingRequests[1].resolveWith({ status: 503, ok: false, code: pendingCode });
  const result = await request;
  assert.equal(result.status, 503);
  assert.equal(pendingRequests.length, 2);
});

}

test('unrelated service errors never schedule search recovery', async () => {
  const { context, pendingRequests } = createContext();
  context.setTimeout = () => { throw new Error('unexpected retry'); };
  const request = context.fetchRetryingPendingProjection('/view-data', {});
  pendingRequests[0].resolveWith({ status: 503, ok: false, error: 'unavailable' });
  assert.equal((await request).status, 503);
  assert.equal(pendingRequests.length, 1);
});

test('fetchAndRender skips the loaded-album snapshot when no album modal is open', async () => {
  const { context, pendingRequests } = createContext();
  context.state.modalReleases = [];
  context.state.modalReleaseIndex = 0;
  context.flattenVisibleAlbums = () => {
    throw new Error('the loaded gallery must not be flattened');
  };

  const refresh = context.fetchAndRender('/view-data', false);
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({ artist_groups: [] });
  assert.equal(await refresh, true);
});

test('fetchAndRender uses the open-modal snapshot without flattening the loaded gallery', async () => {
  const { context, pendingRequests } = createContext();
  context.state.modalReleases = [{ key: 'artist::album', cover_ref: 'cover.jpg' }];
  context.state.modalReleaseIndex = 0;
  context.flattenVisibleAlbums = () => {
    throw new Error('the loaded gallery must not be flattened');
  };

  const refresh = context.fetchAndRender('/view-data', false);
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({ artist_groups: [] });
  assert.equal(await refresh, true);
});

test('fetchAndRender rejects JSON application errors without applying their payload', async () => {
  const { context, calls, pendingRequests } = createContext();
  const request = context.fetchAndRender('/view-data?q=failed', false);

  pendingRequests[0].resolveWith({
    responseOk: true,
    ok: false,
    status: 200,
    error: 'Search failed',
    artist_groups: [{ artist: 'Stale', albums: [{ key: 'stale' }] }],
  });

  await assert.rejects(request, /Search failed/);
  assert.equal(calls.applyViewPayload.length, 0);
});

function createArtistFamilyOwnershipContext() {
  const fixture = createContext();
  fixture.context.state.gallery = {
    relatedFilterBaseArtist: '',
    relatedFilterBaseQuery: '',
    relatedFilterBasePrimaryGroups: [],
    relatedFilterBaseFamilyGroups: [],
    mainGalleryVisibleCategories: ['main_library', 'hoard', 'new_arrivals'],
    reusableRootBrowseView: null,
    reusableRootBrowseViewSignature: '',
    reusableSelectedArtistBrowseViews: {},
    reusableSelectedArtistBrowseViewOrder: [],
  };
  fixture.context.appBootstrap = {
    getInitialView() {
      return {};
    },
    getBootstrap() {
      return {};
    },
  };
  vm.runInContext(responseStateHelperSource, fixture.context, {
    filename: responseStateHelperPath,
  });
  return fixture;
}

function seedMorseArtistFamily(context) {
  const primaryGroup = {
    artist: 'Morse Portnoy George',
    albums: [{ key: 'cover-to-cover', name: 'Cover to Cover' }],
  };
  const nealGroup = {
    artist: 'Neal Morse',
    albums: [{ key: 'sola-scriptura', name: 'Sola Scriptura' }],
  };
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Morse Portnoy George',
    query: '',
    related_artists: ['Neal Morse'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [primaryGroup],
    family_artist_groups: [nealGroup],
    artist_groups: [primaryGroup, nealGroup],
    artist_count: 2,
    album_count: 2,
  };
  context.state.gallery.relatedFilterBaseArtist = 'Morse Portnoy George';
  context.state.gallery.relatedFilterBaseQuery = '';
  context.state.gallery.relatedFilterBasePrimaryGroups = [primaryGroup];
  context.state.gallery.relatedFilterBaseFamilyGroups = [nealGroup];
}

async function flushMicrotasks() {
  await new Promise(setImmediate);
}

test('selected-family view fetch opens prefetch reconciliation before the replacement payload arrives', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.state.view.selected_artist = 'Neal Morse';

  const request = context.fetchAndRender('/view-data?artist=Neal%20Morse&q=', false);

  assert.equal(calls.speculativeDetailPrewarmCancels, 1);
  assert.deepEqual(calls.waveformPeakLoadSuspensions, [{ id: 1 }]);
  assert.deepEqual(calls.waveformPeakLoadResumptions, []);
  assert.deepEqual(calls.familyPrefetchBegins, [1]);
  assert.deepEqual(calls.familyPrefetchCancels, []);
  assert.equal(pendingRequests.length, 1);

  pendingRequests[0].resolveWith({ selected_artist: 'Neal Morse', query: '' });
  await request;

  await flushMicrotasks();
  assert.deepEqual(calls.waveformPeakLoadResumptions, [{ id: 1 }]);

  assert.deepEqual(
    calls.familyPrefetchCancels,
    [],
    'a rendered payload hands lifecycle completion to the production virtual-grid reconciliation',
  );
});

test('fetchAndRender releases only the search-intent prewarm suspension generation it captured', async () => {
  const { context, pendingRequests } = createContext();
  context.state.ui.albumDetailPrewarmSearchGeneration = 1;
  context.state.ui.albumDetailPrewarmSearchSuspended = true;

  const firstRequest = context.fetchAndRender('/view-data?surface=albums&q=Joseph', false);
  context.state.ui.albumDetailPrewarmSearchGeneration = 2;
  context.state.ui.albumDetailPrewarmSearchSuspended = true;
  pendingRequests[0].resolveWith({ query: 'Joseph', artist_groups: [] });
  await firstRequest;

  assert.equal(
    context.state.ui.albumDetailPrewarmSearchSuspended,
    true,
    'an older request must not release a newer search-intent suspension',
  );

  const secondRequest = context.fetchAndRender('/view-data?surface=albums&q=Joseph+Part+One', false);
  pendingRequests[1].resolveWith({ query: 'Joseph Part One', artist_groups: [] });
  await secondRequest;

  assert.equal(context.state.ui.albumDetailPrewarmSearchSuspended, false);
});

test('fetchAndRender claims the pending search-intent waveform suspension without nesting another', async () => {
  const { context, calls, pendingRequests } = createContext();
  const pendingSuspension = { id: 41 };
  context.state.ui.pendingSearchWaveformPeakLoadSuspension = pendingSuspension;

  const request = context.fetchAndRender('/view-data?surface=albums&q=Joseph', false);

  assert.deepEqual(calls.waveformPeakLoadSuspensions, []);
  assert.equal(context.state.ui.pendingSearchWaveformPeakLoadSuspension, null);
  pendingRequests[0].resolveWith({ query: 'Joseph', artist_groups: [] });
  await request;
  await flushMicrotasks();

  assert.deepEqual(calls.waveformPeakLoadResumptions, [pendingSuspension]);
});

test('failed selected-family view fetch releases only its pending prefetch reconciliation', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.state.view.selected_artist = 'Neal Morse';

  const request = context.fetchAndRender('/view-data?artist=Neal%20Morse&q=failed', false);
  pendingRequests[0].rejectWith(new Error('network failed'));

  await assert.rejects(request, /network failed/);
  assert.deepEqual(calls.familyPrefetchBegins, [1]);
  assert.deepEqual(calls.familyPrefetchCancels, [1]);
});

test('successful retained-sidebar clear releases prefetch reconciliation before foreground idle', async () => {
  const { context, calls, pendingRequests } = createContext();
  const primaryGroups = [{
    artist: 'Signal',
    albums: [{ key: 'signal::primary', name: 'Signal Primary' }],
  }];
  const familyGroups = [{
    artist: 'Signal Family',
    albums: [{ key: 'signal::family', name: 'Signal Family Album' }],
  }];
  const relatedArtists = ['Signal Family'];
  context.state.view = {
    ...context.state.view,
    query: 'Signal',
    selected_artist: 'Signal',
    primary_artist_groups: primaryGroups,
    family_artist_groups: familyGroups,
    artist_groups: [...primaryGroups, ...familyGroups],
    related_artists: relatedArtists,
  };
  const retainedSelectedView = {
    ...context.state.view,
    query: '',
  };

  const request = context.fetchAndRender(
    '/view-data?surface=albums&payload_tier=sidebar',
    false,
    {
      preserveScroll: true,
      retainMountedGalleryIfEquivalent: true,
      retainMountedSelectedViewState: retainedSelectedView,
      skipPendingViewTransition: true,
    },
  );
  assert.deepEqual(calls.familyPrefetchBegins, [1]);
  assert.equal(calls.familyPrefetchPending, true);

  pendingRequests[0].resolveWith({
    payload_tier: 'sidebar',
    artists_sidebar: [
      { artist: 'Signal', count: 1 },
      { artist: 'Signal Family', count: 1 },
    ],
    artist_count: 2,
  });
  assert.equal(await request, true);

  assert.deepEqual(
    calls.familyPrefetchCancels,
    [1],
    'A retained-sidebar render has no replacement grid to finish its prefetch reconciliation.',
  );
  assert.equal(calls.familyPrefetchPending, false);
  assert.deepEqual(
    await context.galleryCoverLoadScheduler.whenForegroundIdle(),
    { familyPrefetchPending: false },
  );
  assert.deepEqual(calls.familyForegroundIdleChecks, [false]);
  assert.equal(calls.renderRelated, 0);
  assert.equal(context.state.view.primary_artist_groups, primaryGroups);
  assert.equal(context.state.view.family_artist_groups, familyGroups);
  assert.equal(context.state.view.related_artists, relatedArtists);
});

// A pending view always ends: whichever way its request ends (answered, waiting for a publication, or failed), the
// gallery's transition and request ownership are released, so a page never waits on nothing (FTC-TAGS-026P).
for (const [ending, answer] of [
  ['answered', () => ({ selected_artist: 'Signal', query: '', artist_groups: [], payload_tier: 'full' })],
  ['waiting for a publication', () => ({ status: 503, ok: false, code: 'gallery_projection_pending', publication_revision: '4' })],
  ['failed', () => ({ status: 500, ok: false, error: 'boom' })],
]) {
  for (const retained of [false, true]) {
    test(`a ${retained ? 'retained' : 'navigated'} artist view ${ending} leaves no pending transition`, async () => {
      const { context, pendingRequests } = createContext();
      context.scheduleBrowserTimeout = () => {};
      context.state.view = { ...context.state.view, query: '', selected_artist: 'Signal' };
      const settle = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise(resolve => setImmediate(resolve)); };
      const request = context.fetchAndRender('/view-data?surface=albums&artist=Signal', !retained, retained
        ? { preserveScroll: true, retainMountedSelectedViewState: { ...context.state.view } }
        : {});
      request.catch(() => {});
      await settle();
      if (!retained) assert.equal(context.state.ui.pendingViewTransition, true);
      pendingRequests[0].resolveWith(answer());
      await settle();
      // A navigated view answered pending repeats its read for up to 60 s (fetchRetryingPendingProjection): its
      // transition stays with its request in flight, never with nothing.
      if (!retained && ending === 'waiting for a publication') {
        assert.equal(context.state.ui.pendingViewTransition, true);
        assert.equal(context.state.ui.activeViewRequestUrl, '/view-data?surface=albums&artist=Signal');
        return;
      }
      assert.equal(Boolean(context.state.ui.pendingViewTransition), false, 'the transition ended');
      assert.equal(context.state.ui.activeViewRequestUrl, '', 'the request released the view');
    });
  }
}

test('a view revision taken while a request is in flight still ends that request own transition', async () => {
  // A selection applied locally (a reused or optimistic artist view) takes the view state without a request of its
  // own; the request it overtook no longer owns the view, but the transition it started must still end with it.
  const { context, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  const settle = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise(resolve => setImmediate(resolve)); };
  const request = context.fetchAndRender('/view-data?surface=albums&artist=Ovderhead', true);
  request.catch(() => {});
  await settle();
  assert.equal(context.state.ui.pendingViewTransition, true);
  context.state.ui.viewStateRevision = Number(context.state.ui.viewStateRevision || 0) + 1;
  pendingRequests[0].resolveWith({ selected_artist: 'Ovderhead', query: '', artist_groups: [], payload_tier: 'full' });
  await settle();
  assert.equal(context.state.ui.activeViewRequestUrl, '');
  assert.equal(Boolean(context.state.ui.pendingViewTransition), false, 'no transition waits on nothing');
});

test('a newer request transition is never ended by the request it replaced', async () => {
  const { context, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  const settle = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise(resolve => setImmediate(resolve)); };
  const first = context.fetchAndRender('/view-data?surface=albums&artist=First', true);
  first.catch(() => {});
  await settle();
  const second = context.fetchAndRender('/view-data?surface=albums&artist=Second', true);
  second.catch(() => {});
  await settle();
  const newer = context.state.ui.pendingViewTransitionRequestId;
  pendingRequests[0].resolveWith({ selected_artist: 'First', query: '', artist_groups: [], payload_tier: 'full' });
  await settle();
  assert.equal(context.state.ui.pendingViewTransition, true);
  assert.equal(context.state.ui.pendingViewTransitionRequestId, newer);
});

test('failed retained-sidebar clear cleans request ownership without rerendering mounted family state', async () => {
  const { context, calls, pendingRequests } = createContext();
  const primaryGroups = [{ artist: 'Signal', albums: [{ key: 'signal::primary' }] }];
  const familyGroups = [{ artist: 'Signal Family', albums: [{ key: 'signal::family' }] }];
  const relatedArtists = ['Signal Family'];
  context.state.view = {
    ...context.state.view,
    query: 'Signal',
    selected_artist: 'Signal',
    primary_artist_groups: primaryGroups,
    family_artist_groups: familyGroups,
    artist_groups: [...primaryGroups, ...familyGroups],
    related_artists: relatedArtists,
  };

  const request = context.fetchAndRender(
    '/view-data?surface=albums&payload_tier=sidebar',
    false,
    {
      preserveScroll: true,
      retainMountedSelectedViewState: { ...context.state.view, query: '' },
      skipPendingViewTransition: true,
    },
  );
  pendingRequests[0].rejectWith(new Error('sidebar failed'));

  await assert.rejects(request, /sidebar failed/);
  assert.deepEqual(calls.familyPrefetchBegins, [1]);
  assert.deepEqual(calls.familyPrefetchCancels, [1]);
  assert.equal(calls.familyPrefetchPending, false);
  assert.equal(
    calls.renderRelated,
    0,
    'A retained clear failure must leave the mounted family nodes untouched.',
  );
  assert.equal(context.state.view.primary_artist_groups, primaryGroups);
  assert.equal(context.state.view.family_artist_groups, familyGroups);
  assert.equal(context.state.view.related_artists, relatedArtists);
  assert.equal(context.state.busy, false);
  assert.equal(context.state.ui.activeViewRequestController, null);
  assert.equal(context.state.ui.activeViewRequestUrl, '');
});

test('aborted retained-sidebar clear cleans request ownership without rerendering mounted family state', async () => {
  const { context, calls } = createContext();
  const primaryGroups = [{ artist: 'Signal', albums: [{ key: 'signal::primary' }] }];
  const familyGroups = [{ artist: 'Signal Family', albums: [{ key: 'signal::family' }] }];
  const relatedArtists = ['Signal Family'];
  context.state.view = {
    ...context.state.view,
    query: 'Signal',
    selected_artist: 'Signal',
    primary_artist_groups: primaryGroups,
    family_artist_groups: familyGroups,
    artist_groups: [...primaryGroups, ...familyGroups],
    related_artists: relatedArtists,
  };

  const request = context.fetchAndRender(
    '/view-data?surface=albums&payload_tier=sidebar',
    false,
    {
      preserveScroll: true,
      retainMountedSelectedViewState: { ...context.state.view, query: '' },
      skipPendingViewTransition: true,
    },
  );
  context.state.ui.activeViewRequestController.abort();

  assert.equal(await request, false);
  assert.deepEqual(calls.familyPrefetchBegins, [1]);
  assert.deepEqual(calls.familyPrefetchCancels, [1]);
  assert.equal(calls.familyPrefetchPending, false);
  assert.equal(
    calls.renderRelated,
    0,
    'An aborted retained clear must leave the mounted family nodes untouched.',
  );
  assert.equal(context.state.view.primary_artist_groups, primaryGroups);
  assert.equal(context.state.view.family_artist_groups, familyGroups);
  assert.equal(context.state.view.related_artists, relatedArtists);
  assert.equal(context.state.busy, false);
  assert.equal(context.state.ui.activeViewRequestController, null);
  assert.equal(context.state.ui.activeViewRequestUrl, '');
});

test('normal selected-artist requests retain existing family reconciliation and renderRelated behavior', async () => {
  const {
    context,
    runtimeRenderView,
    calls,
    pendingRequests,
  } = createContext();
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Neal Morse',
    related_artists: ['The Neal Morse Band'],
  };
  context.renderView = runtimeRenderView;

  const request = context.fetchAndRender(
    '/view-data?surface=albums&artist=Neal%20Morse',
    true,
  );
  assert.deepEqual(calls.familyPrefetchBegins, [1]);
  assert.deepEqual(calls.familyPrefetchCancels, []);
  assert.equal(calls.renderRelated, 1);

  pendingRequests[0].resolveWith({
    query: '',
    selected_artist: 'Neal Morse',
    related_artists: ['The Neal Morse Band'],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
  });
  assert.equal(await request, true);

  assert.deepEqual(calls.familyPrefetchCancels, []);
  assert.equal(calls.renderRelated, 2);
});

test('initial startup readiness waits for its successful full render', async () => {
  const { context, pendingRequests } = createContext();
  const startup = context.fetchAndRender('/view-data', false, { startupRefresh: true });
  assert.equal(context.startupMetrics.completed, 0);
  pendingRequests[0].resolveWith({ artist_groups: [], initial_view_partial: false });
  assert.equal(await startup, true);
  assert.equal(context.startupMetrics.completed, 1);
  assert.deepEqual(context.startupMetrics.progress, [75, 85, 90, 95]);
});

for (const revision of ['albumCoverMutationRevision', 'tagEditOptimisticMutationRevision']) {
  test(`a startup response discarded for ${revision} is requested again and completes readiness`, async () => {
    const { context, pendingRequests } = createContext();
    const url = '/view-data?surface=albums&artist=Current';
    const startup = context.fetchAndRender(url, false, { startupRefresh: true, startupHydrationTier: 'full' });
    context.state.ui[revision] = Number(context.state.ui[revision] || 0) + 1;
    pendingRequests[0].resolveWith({ selected_artist: 'Current', artist_groups: [], initial_view_partial: false });

    assert.equal(await startup, false, 'the stale response is still not applied');
    assert.equal(pendingRequests.length, 2, 'startup asks again for the current state');
    assert.equal(context.startupMetrics.completed, 0);

    pendingRequests[1].resolveWith({ selected_artist: 'Current', artist_groups: [], initial_view_partial: false });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(context.startupMetrics.completed, 1);
    assert.equal(pendingRequests.length, 2);
  });
}

test('a discarded startup response is not requested again over a pending tag edit', async () => {
  const { context, pendingRequests } = createContext();
  context.hasPendingTagEditViewMutations = () => true;
  const startup = context.fetchAndRender('/view-data?surface=albums', false, { startupRefresh: true });
  context.state.ui.tagEditOptimisticMutationRevision = 1;
  pendingRequests[0].resolveWith({ artist_groups: [] });

  assert.equal(await startup, false);
  assert.equal(pendingRequests.length, 1);
});

test('a discarded response outside startup is not requested again', async () => {
  const { context, pendingRequests } = createContext();
  const request = context.fetchAndRender('/view-data?artist=Current', false, {});
  context.state.ui.albumCoverMutationRevision = 1;
  pendingRequests[0].resolveWith({ selected_artist: 'Current', artist_groups: [] });

  assert.equal(await request, false);
  assert.equal(pendingRequests.length, 1);
});

test('a discarded startup response leaves an already queued navigation in charge', async () => {
  const { context, pendingRequests } = createContext();
  const startup = context.fetchAndRender('/view-data?surface=albums', false, { startupRefresh: true });
  context.state.ui.albumCoverMutationRevision = 1;
  context.state.ui.pendingViewRequest = {
    url: '/view-data?artist=Chosen', push: true, options: {}, originatingViewStateRevision: 0,
  };
  pendingRequests[0].resolveWith({ artist_groups: [] });

  assert.equal(await startup, false);
  assert.equal(pendingRequests.length, 2);
  assert.match(pendingRequests[1].url, /artist=Chosen/);
});

// FTC-LOOSE-OWNER-002 (hosted run 47732543304): a tree click on a reloaded page started its request, and the page's
// own deferred startup hydration, dispatched 24 ms later for the view still on screen, aborted it. The click was lost.
for (const followupOptions of [
  { startupRefresh: true, startupHydrationTier: 'full' },
  { startupRefresh: true, startupHydrationTier: 'sidebar' },
]) {
  test(`a deferred ${followupOptions.startupHydrationTier} startup hydration never aborts the user's navigation`, async () => {
    const { context, pendingRequests } = createContext();
    context.state.view = { ...context.state.view, selected_artist: 'Underlying' };
    const navigation = context.fetchAndRender('/view-data?surface=albums&artist=Chosen', true);
    const followup = context.fetchAndRender(
      '/view-data?surface=albums&artist=Underlying&payload_tier=gallery_summary', false, followupOptions,
    );

    assert.equal(await followup, false, 'the follow-up drops itself');
    assert.equal(pendingRequests.length, 1, 'the follow-up sends no request');
    assert.equal(pendingRequests[0].options.signal.aborted, false, "the user's request is not aborted");
    pendingRequests[0].resolveWith({ selected_artist: 'Chosen', artist_groups: [], initial_view_partial: false });
    assert.equal(await navigation, true, "the user's request renders");
    assert.equal(context.state.view.selected_artist, 'Chosen');
    assert.equal(pendingRequests.length, 1, 'the dropped follow-up is not sent afterwards either');
  });
}

test('current canonical navigation completes startup readiness and a late superseded response cannot repeat it', async () => {
  const { context, calls, pendingRequests } = createContext();
  const startup = context.fetchAndRender('/view-data?payload_tier=full', false, { startupRefresh: true });
  // Model a transport that has already received the response when cancellation arrives.
  context.state.ui.activeViewRequestController.abort = () => {};
  const navigation = context.fetchAndRender('/view-data?artist=Current', true);
  assert.equal(context.startupMetrics.completed, 0);
  pendingRequests[1].resolveWith({ selected_artist: 'Current', artist_groups: [], initial_view_partial: false });
  assert.equal(await navigation, true);
  assert.equal(context.startupMetrics.completed, 1);
  assert.equal(calls.renderView.length, 1);
  pendingRequests[0].resolveWith({ selected_artist: 'Stale', artist_groups: [], initial_view_partial: false });
  assert.equal(await startup, false);
  assert.equal(context.startupMetrics.completed, 1);
  assert.equal(context.state.view.selected_artist, 'Current');
});

test('a failed navigation after cancelling startup does not declare startup ready', async () => {
  const { context, pendingRequests } = createContext();
  const startup = context.fetchAndRender('/view-data?payload_tier=full', false, { startupRefresh: true });
  const navigation = context.fetchAndRender('/view-data?artist=Failure', true);
  assert.equal(await startup, false);
  pendingRequests[1].rejectWith(new Error('navigation failed'));
  await assert.rejects(navigation, /navigation failed/);
  assert.equal(context.startupMetrics.completed, 0);
});

for (const preserveScroll of [false, true]) {
test(`fetchAndRender transfers a superseded transition to the new request (preserveScroll: ${preserveScroll})`, async () => {
  const { context, calls, pendingRequests } = createContext();

  const firstPromise = context.fetchAndRender('/view-data?artist=First', false, { startupRefresh: true });
  assert.equal(pendingRequests.length, 1);

  const secondPromise = context.fetchAndRender('/view-data?artist=Second', true, { startupRefresh: false, preserveScroll });
  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[0].options.signal.aborted, true);

  await flushMicrotasks();
  assert.equal(context.state.ui.pendingViewTransition, true, 'the aborted request must not clear the newer transition');
  assert.equal(context.state.ui.pendingViewTransitionRequestId, 2);

  pendingRequests[1].resolveWith({ selected_artist: 'Second' });
  await secondPromise;
  await flushMicrotasks();

  assert.deepEqual(calls.applyViewPayload, [{ selected_artist: 'Second' }]);
  assert.equal(context.state.view.selected_artist, 'Second');
  assert.equal(context.state.busy, false);
  assert.equal(context.state.ui.pendingViewTransition, false);
  assert.equal(context.state.ui.pendingViewTransitionRequestId, 0);
  assert.equal(context.state.ui.activeViewRequestController, null);
  assert.deepEqual(calls.pushBrowserViewState, [context.state.view]);

  await firstPromise;
});
}

test('fetchAndRender cannot overwrite a newer locally filtered artist-family view', async () => {
  const { context, calls, pendingRequests } = createContext();

  const olderRequest = context.fetchAndRender('/view-data?artist=Morse%20Portnoy%20George', false, {
    preserveScroll: true,
  });
  assert.equal(pendingRequests.length, 1);

  context.state.view = {
    ...context.state.view,
    selected_artist: 'Morse Portnoy George',
    related_filter_artists: ['Neal Morse'],
    primary_filter_active: false,
    artist_groups: [{ artist: 'Neal Morse' }],
  };
  context.state.ui.viewStateRevision += 1;
  const familyRendersBeforeStaleResponse = calls.renderRelated;

  pendingRequests[0].resolveWith({
    selected_artist: 'Morse Portnoy George',
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: [{ artist: 'Morse Portnoy George' }],
  });

  assert.equal(await olderRequest, false);
  assert.deepEqual(calls.applyViewPayload, []);
  assert.deepEqual(context.state.view.related_filter_artists, ['Neal Morse']);
  assert.deepEqual(context.state.view.artist_groups, [{ artist: 'Neal Morse' }]);
  assert.equal(
    calls.renderRelated,
    familyRendersBeforeStaleResponse,
    'a response from an obsolete revision must not rebuild current family controls during cleanup',
  );
  assert.equal(context.state.busy, false);
});

test('fetchAndRender does not apply a deferred response after shouldApplyResponse becomes false', async () => {
  const { context, calls, pendingRequests } = createContext();
  const originalView = {
    ...context.state.view,
    selected_artist: 'Current Artist',
    artist_groups: [{
      artist: 'Current Artist',
      albums: [{ key: 'current-album', name: 'Current Album' }],
    }],
  };
  context.state.view = originalView;
  let responseStillApplies = true;

  const request = context.fetchAndRender(
    '/view-data?surface=albums&artist=Stale%20Artist',
    false,
    {
      preserveScroll: true,
      shouldApplyResponse: () => responseStillApplies,
    },
  );
  assert.equal(pendingRequests.length, 1);
  responseStillApplies = false;
  pendingRequests[0].resolveWith({
    selected_artist: 'Stale Artist',
    artist_groups: [{
      artist: 'Stale Artist',
      albums: [{ key: 'stale-album', name: 'Stale Album' }],
    }],
  });

  assert.equal(await request, false);
  assert.deepEqual(calls.applyViewPayload, []);
  assert.deepEqual(calls.renderView, []);
  assert.deepEqual(context.state.view, originalView);
});

test('fetchAndRender applies a deferred response while shouldApplyResponse remains true', async () => {
  const { context, calls, pendingRequests } = createContext();
  const canonicalPayload = {
    selected_artist: 'Canonical Artist',
    artist_groups: [{
      artist: 'Canonical Artist',
      albums: [{ key: 'canonical-album', name: 'Canonical Album' }],
    }],
  };

  const request = context.fetchAndRender(
    '/view-data?surface=albums&artist=Canonical%20Artist',
    false,
    {
      preserveScroll: true,
      shouldApplyResponse: () => true,
    },
  );
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith(canonicalPayload);

  assert.equal(await request, true);
  assert.deepEqual(calls.applyViewPayload, [canonicalPayload]);
  assert.equal(calls.renderView.length, 1);
  assert.equal(context.state.view.selected_artist, 'Canonical Artist');
  assert.deepEqual(context.state.view.artist_groups, canonicalPayload.artist_groups);
});

test('fetchAndRender fails closed when shouldApplyResponse throws', async () => {
  const { context, calls, pendingRequests } = createContext();
  const originalView = {
    ...context.state.view,
    selected_artist: 'Current Artist',
    artist_groups: [{
      artist: 'Current Artist',
      albums: [{ key: 'current-album', name: 'Current Album' }],
    }],
  };
  context.state.view = originalView;

  const request = context.fetchAndRender(
    '/view-data?surface=albums&artist=Rejected%20Artist',
    false,
    {
      preserveScroll: true,
      shouldApplyResponse() {
        throw new Error('mutation ownership check failed');
      },
    },
  );
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    selected_artist: 'Rejected Artist',
    artist_groups: [{
      artist: 'Rejected Artist',
      albums: [{ key: 'rejected-album', name: 'Rejected Album' }],
    }],
  });

  assert.equal(await request, false);
  assert.deepEqual(calls.applyViewPayload, []);
  assert.deepEqual(calls.renderView, []);
  assert.deepEqual(context.state.view, originalView);
  assert.equal(context.state.busy, false);
  assert.equal(context.state.ui.activeViewRequestController, null);
  assert.equal(context.state.ui.activeViewRequestUrl, '');
});

test('a guard-rejected response releases the active slot and dispatches a queued eligible request', async () => {
  const { context, calls, pendingRequests } = createContext();
  let firstResponseStillApplies = true;
  const firstRequest = context.fetchAndRender(
    '/view-data?surface=albums&artist=First%20Artist',
    false,
    {
      preserveScroll: true,
      shouldApplyResponse: () => firstResponseStillApplies,
    },
  );
  const queuedRequest = context.fetchAndRender(
    '/view-data?surface=albums&artist=Second%20Artist',
    false,
    {
      preserveScroll: true,
      interruptCurrent: false,
    },
  );
  assert.equal(await queuedRequest, false);
  assert.equal(pendingRequests.length, 1);

  firstResponseStillApplies = false;
  pendingRequests[0].resolveWith({
    selected_artist: 'First Artist',
    artist_groups: [{
      artist: 'First Artist',
      albums: [{ key: 'first-album', name: 'First Album' }],
    }],
  });
  assert.equal(await firstRequest, false);
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 2);
  assert.equal(
    pendingRequests[1].url,
    '/view-data?surface=albums&artist=Second%20Artist',
  );
  assert.deepEqual(calls.applyViewPayload, []);
  const secondPayload = {
    selected_artist: 'Second Artist',
    artist_groups: [{
      artist: 'Second Artist',
      albums: [{ key: 'second-album', name: 'Second Album' }],
    }],
  };
  pendingRequests[1].resolveWith(secondPayload);
  await flushMicrotasks();
  await flushMicrotasks();

  assert.deepEqual(calls.applyViewPayload, [secondPayload]);
  assert.equal(calls.renderView.length, 1);
  assert.equal(context.state.view.selected_artist, 'Second Artist');
  assert.deepEqual(context.state.view.artist_groups, secondPayload.artist_groups);
  assert.equal(context.state.busy, false);
});

test('a real local artist-family filter drops active and queued responses from its previous revision', async () => {
  const { context, pendingRequests } = createArtistFamilyOwnershipContext();
  seedMorseArtistFamily(context);

  const activeRequest = context.fetchAndRender('/view-data?artist=Morse%20Portnoy%20George', false, {
    preserveScroll: true,
  });
  const queuedRequest = context.fetchAndRender(
    '/view-data?artist=Morse%20Portnoy%20George&family_display=chronological',
    false,
    { preserveScroll: true, interruptCurrent: false },
  );
  assert.equal(pendingRequests.length, 1);
  assert.equal(context.state.ui.pendingViewRequest.originatingViewStateRevision, 0);

  const filteredView = context.applyLocalRelatedFilterState(['Neal Morse']);
  assert.ok(filteredView);
  assert.equal(context.state.ui.viewStateRevision, 1);
  assert.deepEqual(
    Array.from(context.state.view.artist_groups, (group) => group.artist),
    ['Neal Morse'],
  );

  pendingRequests[0].resolveWith({
    selected_artist: 'Morse Portnoy George',
    related_filter_artists: [],
    primary_filter_active: false,
    artist_groups: [{ artist: 'Morse Portnoy George', albums: [] }],
  });

  assert.equal(await activeRequest, false);
  assert.equal(await queuedRequest, false);
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 1, 'the pre-filter queued URL must not relaunch');
  assert.equal(context.state.ui.pendingViewRequest, null);
  assert.deepEqual(Array.from(context.state.view.related_filter_artists), ['Neal Morse']);
  assert.deepEqual(
    Array.from(context.state.view.artist_groups, (group) => group.artist),
    ['Neal Morse'],
  );
});

test('dropping a stale queued family request still dispatches pending scan reconciliation for the current filter', async () => {
  const { context, pendingRequests } = createArtistFamilyOwnershipContext();
  seedMorseArtistFamily(context);
  context.buildApiUrl = (view) => {
    const relatedArtist = Array.isArray(view?.related_filter_artists)
      ? String(view.related_filter_artists[0] || '')
      : '';
    return `/view-data?artist=Morse%20Portnoy%20George${relatedArtist ? `&related_artist=${encodeURIComponent(relatedArtist)}` : ''}`;
  };
  context.state.ui.pendingScanCompletionViewRefresh = true;
  const activeRequest = context.fetchAndRender('/view-data?artist=Morse%20Portnoy%20George', false, {
    preserveScroll: true,
  });
  context.fetchAndRender(
    '/view-data?artist=Morse%20Portnoy%20George&family_display=chronological',
    false,
    { preserveScroll: true, interruptCurrent: false },
  );
  context.applyLocalRelatedFilterState(['Neal Morse']);
  pendingRequests[0].resolveWith({
    selected_artist: 'Morse Portnoy George',
    related_filter_artists: [],
    artist_groups: [{ artist: 'Morse Portnoy George', albums: [] }],
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(pendingRequests.length, 2);
  assert.equal(
    pendingRequests[1].url,
    '/view-data?artist=Morse%20Portnoy%20George&related_artist=Neal%20Morse',
  );
  pendingRequests[1].resolveWith({
    selected_artist: 'Morse Portnoy George',
    related_artists: ['Neal Morse'],
    related_filter_artists: ['Neal Morse'],
    primary_filter_active: false,
    primary_artist_groups: [],
    family_artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] }],
    artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] }],
    artist_count: 1,
    album_count: 1,
  });

  assert.equal(await activeRequest, false);
  assert.equal(context.state.ui.pendingViewRequest, null);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.deepEqual(Array.from(context.state.view.related_filter_artists), ['Neal Morse']);
});

test('an obsolete failed view request cannot clear or report against a newer local family filter', async () => {
  const { context, calls, pendingRequests } = createArtistFamilyOwnershipContext();
  seedMorseArtistFamily(context);
  let clearedPendingSidebarSelections = 0;
  context.clearPendingSidebarSelection = () => {
    clearedPendingSidebarSelections += 1;
  };

  const activeRequest = context.fetchAndRender('/view-data?artist=Morse%20Portnoy%20George', false, {
    preserveScroll: true,
  });
  context.applyLocalRelatedFilterState(['Neal Morse']);
  const clearCountAfterLocalFilter = clearedPendingSidebarSelections;
  pendingRequests[0].rejectWith(new Error('obsolete request failed'));

  assert.equal(await activeRequest, false);
  assert.equal(clearedPendingSidebarSelections, clearCountAfterLocalFilter);
  assert.equal(calls.renderSidebar, 0);
  assert.equal(calls.consoleErrors.length, 0);
  assert.deepEqual(Array.from(context.state.view.related_filter_artists), ['Neal Morse']);
  assert.deepEqual(
    Array.from(context.state.view.artist_groups, (group) => group.artist),
    ['Neal Morse'],
  );
});

test('fetchAndRender restores the preserved gallery loader state after a terminal request failure', async () => {
  const { context, calls, pendingRequests } = createContext();
  const requestPromise = context.fetchAndRender('/view-data?artist=Failure', true, {});
  assert.equal(context.state.ui.pendingViewTransition, true);
  assert.equal(context.state.ui.pendingViewTransitionRequestId, 1);

  pendingRequests[0].rejectWith(new Error('network failed'));
  await assert.rejects(requestPromise, /network failed/);

  assert.equal(context.state.ui.pendingViewTransition, false);
  assert.equal(context.state.ui.pendingViewTransitionRequestId, 0);
  assert.equal(calls.renderLibraryLoader.at(-1).transition_in_progress, false);
});

test('renderView renders gallery work before scheduling the sidebar rebuild', () => {
  const { runtimeRenderView, calls } = createContext();

  runtimeRenderView({});

  assert.equal(
    calls.renderRelated,
    1,
    'A direct render paints the canonical family controls once.',
  );
  assert.equal(calls.renderArtistGroups, 1);
  assert.equal(calls.renderLibraryLoader.length, 1);
  assert.equal(calls.renderSidebar, 0);
  assert.equal(calls.animationFrames.length, 1);

  calls.animationFrames[0]();

  assert.equal(calls.renderSidebar, 1);
});

test('gallery render equivalence requires the same ordered artist groups and rendered album data', () => {
  const { context } = createContext();
  assert.equal(
    typeof context.hasEquivalentGalleryRenderTopology,
    'function',
    'The response path needs one pure topology predicate before it can preserve mounted gallery nodes safely.',
  );
  const retained = [{
    artist: 'Neal Morse',
    artist_display: 'Neal Morse',
    albums: [
      { key: 'neal-morse::sola-scriptura', name: 'Sola Scriptura', rating: 7 },
      { key: 'neal-morse::question-mark', name: '?', rating: 9 },
    ],
  }, {
    artist: 'The Neal Morse Band',
    albums: [
      { key: 'nmb::innocence-and-danger', name: 'Innocence & Danger' },
    ],
  }];
  const equivalentCanonical = [{
    artist: 'Neal Morse',
    artist_display: 'Neal Morse',
    albums: [
      { key: 'neal-morse::sola-scriptura', name: 'Sola Scriptura', rating: 7 },
      { key: 'neal-morse::question-mark', name: '?', rating: 9 },
    ],
  }, {
    artist: 'The Neal Morse Band',
    albums: [
      { key: 'nmb::innocence-and-danger', name: 'Innocence & Danger' },
    ],
  }];

  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, equivalentCanonical), true);
  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, [{
    ...equivalentCanonical[0],
    membership_source: 'postgres',
    albums: [
      {
        ...equivalentCanonical[0].albums[0],
        release_date: '2007-05-15',
        internal_revision: 2,
      },
      equivalentCanonical[0].albums[1],
    ],
  }, equivalentCanonical[1]]), true, 'Non-rendered canonical metadata must not rebuild mounted gallery nodes.');
  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, [{
    ...equivalentCanonical[0],
    albums: [
      { ...equivalentCanonical[0].albums[0], name: 'Sola Scriptura (Remastered)' },
      equivalentCanonical[0].albums[1],
    ],
  }, equivalentCanonical[1]]), false, 'Changed album titles must rerender the mounted card.');
  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, [{
    ...equivalentCanonical[0],
    albums: [
      { ...equivalentCanonical[0].albums[0], cover_url: '/cover/updated' },
      equivalentCanonical[0].albums[1],
    ],
  }, equivalentCanonical[1]]), false, 'Changed cover state must rerender the mounted card.');
  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, [{
    ...equivalentCanonical[0],
    albums: [
      { ...equivalentCanonical[0].albums[0], album_preference: { rating: 8 } },
      equivalentCanonical[0].albums[1],
    ],
  }, equivalentCanonical[1]]), false, 'Changed rating data must rerender the mounted card.');
  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, [
    equivalentCanonical[1],
    equivalentCanonical[0],
  ]), false, 'Artist-group order is render topology.');
  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, [{
    ...equivalentCanonical[0],
    artist: 'Morse Portnoy George',
  }, equivalentCanonical[1]]), false, 'Artist identity is render topology.');
  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, [{
    ...equivalentCanonical[0],
    albums: [...equivalentCanonical[0].albums].reverse(),
  }, equivalentCanonical[1]]), false, 'Album order is render topology.');
  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, [{
    ...equivalentCanonical[0],
    albums: [
      { ...equivalentCanonical[0].albums[0], key: 'neal-morse::lifeline' },
      equivalentCanonical[0].albums[1],
    ],
  }, equivalentCanonical[1]]), false, 'Album identity is render topology.');
  assert.equal(context.hasEquivalentGalleryRenderTopology(retained, [{
    ...equivalentCanonical[0],
    albums: [
      ...equivalentCanonical[0].albums,
      equivalentCanonical[1].albums[0],
    ],
  }]), false, 'Moving an album between groups changes render topology.');
});

test('fetchAndRender preserves mounted gallery nodes when canonical save data changes only non-rendered metadata', async () => {
  const {
    context,
    runtimeRenderView,
    calls,
    pendingRequests,
  } = createContext();
  const retainedGroups = [{
    artist: 'Neal Morse',
    artist_display: 'Neal Morse',
    membership_source: 'optimistic',
    albums: [{
      key: 'neal-morse::sola-scriptura',
      name: 'Sola Scriptura',
      album_artist: 'Neal Morse',
      year: 2007,
      release_date: '2007',
      internal_revision: 1,
      track_count_preview: 12,
    }],
  }];
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Neal Morse',
    primary_artist_groups: retainedGroups,
    family_artist_groups: [],
    artist_groups: retainedGroups,
    album_count: 1,
  };
  context.renderView = runtimeRenderView;

  const requestPromise = context.fetchAndRender(
    '/view-data?surface=albums&artist=Neal%20Morse',
    false,
    {
      preserveScroll: true,
      retainMountedGalleryIfEquivalent: true,
    },
  );
  pendingRequests[0].resolveWith({
    selected_artist: 'Neal Morse',
    primary_artist_groups: [{
      artist: 'Neal Morse',
      artist_display: 'Neal Morse',
      membership_source: 'postgres',
      albums: [{
        ...retainedGroups[0].albums[0],
        release_date: '2007-05-15',
        internal_revision: 2,
      }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      artist_display: 'Neal Morse',
      membership_source: 'postgres',
      albums: [{
        ...retainedGroups[0].albums[0],
        release_date: '2007-05-15',
        internal_revision: 2,
      }],
    }],
    album_count: 1,
  });
  await requestPromise;

  assert.equal(context.state.view.artist_groups[0].albums[0].internal_revision, 2);
  assert.equal(calls.renderArtistGroups, 0);
});

test('fetchAndRender keeps an open gallery options menu through a background reconciliation', async () => {
  const { context, pendingRequests } = createContext();
  let hideCount = 0;
  let menuRenderCount = 0;
  context.state.gallery = { menuOpen: true };
  context.hideGalleryOptionsMenu = () => {
    hideCount += 1;
    context.state.gallery.menuOpen = false;
  };
  context.renderGalleryOptionsMenu = () => {
    menuRenderCount += 1;
  };

  const requestPromise = context.fetchAndRender(
    '/view-data?surface=albums&artist=Neal%20Morse',
    false,
    { preserveGalleryOptionsMenu: true },
  );
  pendingRequests[0].resolveWith({
    selected_artist: 'Neal Morse',
    artist_groups: [],
    album_count: 0,
  });

  await requestPromise;

  assert.equal(hideCount, 0);
  assert.equal(context.state.gallery.menuOpen, true);
  assert.equal(menuRenderCount, 1);
});

test('fetchAndRender rerenders mounted gallery nodes when canonical save data changes a card render key', async () => {
  const {
    context,
    runtimeRenderView,
    calls,
    pendingRequests,
  } = createContext();
  const retainedGroups = [{
    artist: 'Neal Morse',
    albums: [{
      key: 'neal-morse::sola-scriptura',
      name: 'Sola Scriptura',
      album_artist: 'Neal Morse',
      year: 2007,
      track_count_preview: 12,
    }],
  }];
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Neal Morse',
    primary_artist_groups: retainedGroups,
    family_artist_groups: [],
    artist_groups: retainedGroups,
    album_count: 1,
  };
  context.renderView = runtimeRenderView;

  const requestPromise = context.fetchAndRender(
    '/view-data?surface=albums&artist=Neal%20Morse',
    false,
    {
      preserveScroll: true,
      retainMountedGalleryIfEquivalent: true,
    },
  );
  const renamedGroups = [{
    artist: 'Neal Morse',
    albums: [{
      ...retainedGroups[0].albums[0],
      name: 'Sola Scriptura (Remastered)',
    }],
  }];
  pendingRequests[0].resolveWith({
    selected_artist: 'Neal Morse',
    primary_artist_groups: renamedGroups,
    family_artist_groups: [],
    artist_groups: renamedGroups,
    album_count: 1,
  });
  await requestPromise;

  assert.equal(calls.renderArtistGroups, 1);
});

test('fetchAndRender applies equivalent committed-search state without rebuilding mounted selected-gallery nodes', async () => {
  const {
    context,
    runtimeRenderView,
    calls,
    pendingRequests,
  } = createContext();
  const retainedGroups = [{
    artist: 'Neal Morse',
    albums: [
      { key: 'neal-morse::sola-scriptura', name: 'Sola Scriptura', rating: 7 },
      { key: 'neal-morse::question-mark', name: '?', rating: 9 },
    ],
  }];
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    related_artists: ['The Neal Morse Band'],
    primary_artist_groups: retainedGroups,
    family_artist_groups: [],
    artist_groups: retainedGroups,
    artists_sidebar: [{ artist: 'Neal Morse', count: 2 }],
    album_count: 2,
    artist_count: 1,
  };
  context.renderView = runtimeRenderView;

  const requestPromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Neal%20Morse',
    true,
    { preserveScroll: true },
  );
  pendingRequests[0].resolveWith({
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    related_artists: ['The Neal Morse Band', 'Transatlantic'],
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [
        { key: 'neal-morse::sola-scriptura', name: 'Sola Scriptura', rating: 7 },
        { key: 'neal-morse::question-mark', name: '?', rating: 9 },
      ],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [
        { key: 'neal-morse::sola-scriptura', name: 'Sola Scriptura', rating: 7 },
        { key: 'neal-morse::question-mark', name: '?', rating: 9 },
      ],
    }],
    artists_sidebar: [
      { artist: 'Neal Morse', count: 2 },
      { artist: 'The Neal Morse Band', count: 1 },
    ],
    album_count: 2,
    artist_count: 2,
  });
  await requestPromise;
  await flushMicrotasks();

  assert.equal(context.state.view.artist_count, 2);
  assert.equal(context.state.view.artist_groups[0].albums[0].rating, 7);
  assert.deepEqual(
    Array.from(context.state.view.related_artists),
    ['The Neal Morse Band', 'Transatlantic'],
  );
  assert.equal(
    calls.renderRelated,
    2,
    'A changed response still hides the prior family controls before rendering the new view.',
  );
  assert.equal(
    calls.renderArtistGroups,
    0,
    'Equivalent canonical state must preserve the already-decoded mounted gallery nodes.',
  );
  assert.equal(calls.renderLibraryLoader.length, 1);
  assert.equal(calls.animationFrames.length, 1);
  calls.animationFrames[0]();
  assert.equal(calls.renderSidebar, 1);
});

test('fetchAndRender remounts equivalent canonical search state when the optimistic gallery has no attached content', async () => {
  const {
    context,
    runtimeRenderView,
    calls,
    pendingRequests,
  } = createContext();
  const retainedGroups = [{
    artist: 'Cosmic Cathedral',
    albums: [{ key: 'cosmic-cathedral::deep-water', name: 'Deep Water' }],
  }];
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Cosmic Cathedral',
    primary_artist_groups: retainedGroups,
    family_artist_groups: [],
    artist_groups: retainedGroups,
    album_count: 1,
  };
  context.document.getElementById('artist-groups').innerHTML = '';
  context.renderView = runtimeRenderView;

  const requestPromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Neal%20Morse&artist=Cosmic%20Cathedral',
    false,
    { preserveScroll: true, skipPendingViewTransition: true },
  );
  pendingRequests[0].resolveWith({
    query: 'Neal Morse',
    selected_artist: 'Cosmic Cathedral',
    primary_artist_groups: retainedGroups,
    family_artist_groups: [],
    artist_groups: retainedGroups,
    album_count: 1,
  });
  await requestPromise;

  assert.equal(
    calls.renderArtistGroups,
    1,
    'Equivalent data must still render when the optimistic virtual gallery never attached.',
  );
});

test('q-empty retained-artist reconciliation preserves mounted nodes only for equivalent canonical groups', async () => {
  const retainedGroups = [{
    artist: 'Neal Morse',
    albums: [{ key: 'neal-morse::sola-scriptura', name: 'Sola Scriptura', rating: 7 }],
  }];
  const equivalent = createContext();
  equivalent.context.state.view = {
    ...equivalent.context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    search_context: {
      selected_artist: 'Neal Morse',
      selected_artist_source: 'auto_top_match',
    },
    related_filter_artists: ['The Neal Morse Band'],
    primary_filter_active: true,
    search_filters: {
      genre: ['Progressive Rock'],
      mood: [],
      style: [],
      duration: {
        min_seconds: 300,
        max_seconds: null,
      },
    },
    primary_artist_groups: retainedGroups,
    family_artist_groups: [],
    artist_groups: retainedGroups,
  };
  equivalent.context.renderView = equivalent.runtimeRenderView;
  const equivalentRequest = equivalent.context.fetchAndRender(
    '/view-data?surface=albums&payload_tier=sidebar',
    true,
    {
      preserveScroll: true,
      retainMountedGalleryIfEquivalent: true,
      retainMountedSelectedViewState: {
        ...equivalent.context.state.view,
        query: '',
        related_filter_artists: [],
        primary_filter_active: false,
        search_context: null,
        search_filters: {
          genre: [],
          mood: [],
          style: [],
          duration: {
            min_seconds: null,
            max_seconds: null,
          },
        },
      },
      skipPendingViewTransition: true,
    },
  );
  equivalent.pendingRequests[0].resolveWith({
    payload_tier: 'sidebar',
    query: '',
    selected_artist: '',
    artists_sidebar: [
      { artist: 'Neal Morse', count: 1 },
      { artist: 'The Neal Morse Band', count: 1 },
    ],
    primary_artist_groups: [{
      artist: 'Root Preview',
      albums: [{ key: 'root-preview::different', name: 'Different root preview' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Root Preview',
      albums: [{ key: 'root-preview::different', name: 'Different root preview' }],
    }],
  });
  await equivalentRequest;
  assert.equal(equivalent.context.state.view.query, '');
  assert.equal(equivalent.context.state.view.selected_artist, 'Neal Morse');
  assert.equal(equivalent.context.state.view.search_context, null);
  assert.deepEqual(
    Array.from(equivalent.context.state.view.related_filter_artists),
    [],
  );
  assert.equal(equivalent.context.state.view.primary_filter_active, false);
  assert.deepEqual(
    JSON.parse(JSON.stringify(equivalent.context.state.view.search_filters)),
    {
      genre: [],
      mood: [],
      style: [],
      duration: {
        min_seconds: null,
        max_seconds: null,
      },
    },
  );
  assert.equal(equivalent.context.state.view.artist_groups, retainedGroups);
  assert.equal(equivalent.context.state.view.artists_sidebar.length, 2);
  assert.equal(
    equivalent.calls.renderArtistGroups,
    0,
    'A root-sidebar reconciliation must keep the selected artist gallery nodes mounted.',
  );

  const changed = createContext();
  changed.context.state.view = {
    ...changed.context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    primary_artist_groups: retainedGroups,
    family_artist_groups: [],
    artist_groups: retainedGroups,
  };
  changed.context.renderView = changed.runtimeRenderView;
  const changedRequest = changed.context.fetchAndRender(
    '/view-data?surface=albums&artist=Neal%20Morse',
    true,
    {
      preserveScroll: true,
      retainMountedGalleryIfEquivalent: true,
      skipPendingViewTransition: true,
    },
  );
  changed.pendingRequests[0].resolveWith({
    query: '',
    selected_artist: 'Neal Morse',
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::sola-scriptura', name: 'Sola Scriptura (Remastered)', rating: 7 }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::sola-scriptura', name: 'Sola Scriptura (Remastered)', rating: 7 }],
    }],
  });
  await changedRequest;
  assert.equal(
    changed.calls.renderArtistGroups,
    1,
    'A changed q-empty response must reconcile the mounted gallery normally.',
  );
});

test('active view requests hide family controls immediately and restore them after success or failure', async () => {
  const successful = createContext();
  successful.context.state.view = {
    ...successful.context.state.view,
    selected_artist: 'Neal Morse',
    related_artists: ['The Neal Morse Band'],
  };
  successful.context.renderView = successful.runtimeRenderView;
  const successfulRequest = successful.context.fetchAndRender(
    '/view-data?surface=albums&artist=Neal%20Morse',
    true,
  );
  assert.equal(
    successful.calls.renderRelated,
    1,
    'The mounted family controls must be hidden at the active-request boundary.',
  );
  successful.pendingRequests[0].resolveWith({
    query: '',
    selected_artist: 'Neal Morse',
    related_artists: ['The Neal Morse Band'],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
  });
  await successfulRequest;
  assert.equal(successful.calls.renderRelated, 2);

  const failed = createContext();
  failed.context.state.view = {
    ...failed.context.state.view,
    selected_artist: 'Neal Morse',
    related_artists: ['The Neal Morse Band'],
  };
  const failedRequest = failed.context.fetchAndRender(
    '/view-data?surface=albums&artist=Neal%20Morse',
    true,
  );
  assert.equal(
    failed.calls.renderRelated,
    1,
    'The mounted family controls must be hidden before a failing request settles.',
  );
  failed.pendingRequests[0].rejectWith(new Error('network failed'));
  await assert.rejects(failedRequest, /network failed/);
  assert.equal(
    failed.calls.renderRelated,
    2,
    'A terminal failure must restore the current family controls.',
  );
});

test('fetchAndRender rerenders same-key cards when canonical title and cover data change', async () => {
  const {
    context,
    runtimeRenderView,
    calls,
    pendingRequests,
  } = createContext();
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{
        key: 'neal-morse::sola-scriptura',
        name: 'Sola Scriptura',
        cover_url: '/cover/old',
      }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{
        key: 'neal-morse::sola-scriptura',
        name: 'Sola Scriptura',
        cover_url: '/cover/old',
      }],
    }],
    album_count: 1,
  };
  context.renderView = runtimeRenderView;

  const requestPromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Neal%20Morse',
    true,
    { preserveScroll: true },
  );
  pendingRequests[0].resolveWith({
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{
        key: 'neal-morse::sola-scriptura',
        name: 'Sola Scriptura (Remastered)',
        cover_url: '/cover/new',
      }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{
        key: 'neal-morse::sola-scriptura',
        name: 'Sola Scriptura (Remastered)',
        cover_url: '/cover/new',
      }],
    }],
    album_count: 1,
  });
  await requestPromise;
  await flushMicrotasks();

  assert.equal(context.state.view.artist_groups[0].albums[0].name, 'Sola Scriptura (Remastered)');
  assert.equal(context.state.view.artist_groups[0].albums[0].cover_url, '/cover/new');
  assert.equal(calls.renderArtistGroups, 1);
});

test('fetchAndRender fully renders a non-equivalent selected-gallery response', async () => {
  const {
    context,
    runtimeRenderView,
    calls,
    pendingRequests,
  } = createContext();
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::sola-scriptura' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::sola-scriptura' }],
    }],
    album_count: 1,
  };
  context.renderView = runtimeRenderView;

  const requestPromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Neal%20Morse',
    true,
    { preserveScroll: true },
  );
  pendingRequests[0].resolveWith({
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::question-mark' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::question-mark' }],
    }],
    album_count: 1,
  });
  await requestPromise;
  await flushMicrotasks();

  assert.equal(
    calls.renderRelated,
    2,
    'The request hides the mounted family controls before rendering the canonical family.',
  );
  assert.equal(calls.renderArtistGroups, 1);
  assert.equal(calls.renderLibraryLoader.length, 1);
  assert.equal(calls.animationFrames.length, 1);
});

test('fetchAndRender preserves decoded gallery nodes while showing a pending transition loader for artist navigation', async () => {
  const {
    context,
    calls,
    pendingRequests,
    artistGroups,
    transitionImage,
    topSpacer,
    bottomSpacer,
  } = createContext();

  const requestPromise = context.fetchAndRender('/view-data?artist=%D0%91%D0%98-2', true, {});

  assert.equal(context.state.ui.pendingViewTransition, true);
  assert.equal(artistGroups.innerHTML, '<section class="artist-section"></section>');
  assert.equal(transitionImage.attributes.get('src'), '/cover/old');
  assert.equal(topSpacer.style.height, '120px');
  assert.equal(bottomSpacer.style.height, '120px');
  assert.equal(calls.renderLibraryLoader.length, 1);
  assert.equal(calls.renderLibraryLoader[0].transition_in_progress, true);

  pendingRequests[0].resolveWith({ selected_artist: 'БИ-2' });
  await requestPromise;
  await flushMicrotasks();

  assert.equal(context.state.ui.pendingViewTransition, false);
  assert.equal(context.state.view.selected_artist, 'БИ-2');
});

test('fetchAndRender keeps the current gallery visible when a request skips the pending transition blanking step', async () => {
  const {
    context,
    calls,
    pendingRequests,
    artistGroups,
    transitionImage,
    topSpacer,
    bottomSpacer,
  } = createContext();

  const requestPromise = context.fetchAndRender('/view-data?artist=%D0%91%D0%98-2', false, {
    preserveScroll: true,
    skipPendingViewTransition: true,
  });

  assert.equal(context.state.ui.pendingViewTransition, undefined);
  assert.equal(artistGroups.innerHTML, '<section class="artist-section"></section>');
  assert.equal(transitionImage.attributes.get('src'), '/cover/old');
  assert.equal(topSpacer.style.height, '120px');
  assert.equal(bottomSpacer.style.height, '120px');
  assert.equal(calls.renderLibraryLoader.length, 0);

  pendingRequests[0].resolveWith({ selected_artist: 'Р‘Р-2' });
  await requestPromise;
  await flushMicrotasks();

  assert.equal(context.state.view.selected_artist, 'Р‘Р-2');
});

test('fetchAndRender ignores an identical in-flight request instead of issuing a duplicate fetch', async () => {
  const { context, calls, pendingRequests } = createContext();

  const firstPromise = context.fetchAndRender('/view-data?surface=albums&q=3+Mice', false, {});
  assert.equal(pendingRequests.length, 1);
  assert.equal(context.state.ui.activeViewRequestUrl, '/view-data?surface=albums&q=3+Mice');

  const duplicatePromise = context.fetchAndRender('/view-data?surface=albums&q=3+Mice', true, {});
  assert.equal(pendingRequests.length, 1);
  assert.equal(context.state.ui.activeViewRequestPush, true);

  pendingRequests[0].resolveWith({ query: '3 Mice', artist_groups: [{ artist: '3 Mice' }] });
  await firstPromise;
  await duplicatePromise;
  await flushMicrotasks();

  assert.equal(calls.fetchRequests.length, 1);
  assert.deepEqual(calls.applyViewPayload, [{ query: '3 Mice', artist_groups: [{ artist: '3 Mice' }] }]);
  assert.equal(calls.pushBrowserViewState.length, 1);
  assert.equal(context.state.ui.activeViewRequestUrl, '');
  assert.equal(context.state.ui.activeViewRequestPush, false);
});

test('fetchAndRender schedules a full startup followup after sidebar-only hydration', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.isEffectivelyEmptyView = () => true;

  const sidebarPromise = context.fetchAndRender('/view-data?payload_tier=sidebar', false, {
    startupRefresh: true,
    startupHydrationTier: 'sidebar',
    startupHydrationFollowupEndpoint: '/view-data',
  });
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 3 }],
    payload_tier: 'sidebar',
  });
  await sidebarPromise;
  await flushMicrotasks();

  assert.equal(context.startupMetrics.completed, 0);
  assert.equal(pendingRequests.length, 1);
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(scheduledTimeouts[0].delayMs, 350);
  scheduledTimeouts[0].callback();
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, '/view-data');
  pendingRequests[1].resolveWith({ artist_groups: [{ artist: 'Broadcast' }], album_count: 1 });
  await flushMicrotasks();
  await flushMicrotasks();
  assert.equal(context.startupMetrics.completed, 1);
  const markNames = calls.startupMarks.map((mark) => mark.name);
  assert.ok(markNames.includes('startup_followup_sidebar_payload_received'));
  assert.ok(markNames.includes('startup_followup_full_payload_received'));
  assert.ok(markNames.includes('startup_followup_sidebar_render_complete'));
  assert.ok(markNames.includes('startup_followup_full_render_complete'));
  assert.deepEqual(calls.applyViewPayload, [
    {
      artists_sidebar: [{ artist: 'Broadcast', count: 3 }],
      payload_tier: 'sidebar',
    },
    {
      artist_groups: [{ artist: 'Broadcast' }],
      album_count: 1,
    },
  ]);
});

test('fetchAndRender schedules sidebar hydration after gallery-first startup without replacing the gallery', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  const applyOptions = [];
  const applyViewPayload = context.applyViewPayload;
  context.applyViewPayload = (payload, options) => {
    applyOptions.push(options);
    applyViewPayload(payload, options);
  };
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.isEffectivelyEmptyView = () => false;

  const galleryPromise = context.fetchAndRender('/view-data?omit_sidebar=1', false, {
    startupRefresh: true,
    startupHydrationTier: 'full',
    startupHydrationFollowupEndpoint: '/view-data?payload_tier=sidebar',
  });
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    artist_count: 1,
    album_count: 1,
    gallery_page: { has_more: false },
    payload_tier: 'gallery_page',
  });
  await galleryPromise;
  await flushMicrotasks();

  assert.equal(context.startupMetrics.completed, 0);
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(scheduledTimeouts[0].delayMs, 350);
  scheduledTimeouts[0].callback();
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, '/view-data?payload_tier=sidebar');
  pendingRequests[1].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 3 }],
    artist_count: 6274,
    payload_tier: 'sidebar',
  });
  await flushMicrotasks();
  await flushMicrotasks();

  assert.equal(context.startupMetrics.completed, 1);
  assert.deepEqual(context.state.view.artist_groups, [
    { artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] },
  ]);
  assert.deepEqual(context.state.view.artists_sidebar, [{ artist: 'Broadcast', count: 3 }]);
  assert.equal(calls.applyViewPayload.length, 2);
  assert.strictEqual(calls.applyViewPayload[1].artist_groups, calls.applyViewPayload[0].artist_groups);
  assert.equal(applyOptions[1].preserveMountedGalleryChildren, true);
});

test('a selected startup page shows its gallery while the root sidebar rebuilds, then requests the sidebar the server named', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.isEffectivelyEmptyView = () => false;
  context.state.view.selected_artist = 'Broadcast';
  const sidebarEndpoint = '/view-data?surface=albums&payload_tier=sidebar&category=main_library';

  const selectedPromise = context.fetchAndRender('/view-data?surface=albums&artist=Broadcast&root_sidebar=1', false, {
    startupRefresh: true,
    startupHydrationTier: 'full',
    startupHydrationFollowupEndpoint: '',
  });
  pendingRequests[0].resolveWith({
    selected_artist: 'Broadcast',
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    album_count: 1,
    root_sidebar_followup_endpoint: sidebarEndpoint,
  });
  await selectedPromise;
  await flushMicrotasks();

  // The gallery is on screen before any sidebar request, and startup is not complete without the sidebar.
  assert.deepEqual(context.state.view.artist_groups, [
    { artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] },
  ]);
  assert.equal(pendingRequests.length, 1);
  assert.equal(context.startupMetrics.completed, 0);
  assert.equal(scheduledTimeouts.length, 1);
  scheduledTimeouts[0].callback();
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, sidebarEndpoint);
  pendingRequests[1].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }, { artist: 'Mono', count: 2 }],
    artist_count: 2,
    payload_tier: 'sidebar',
  });
  await flushMicrotasks();
  await flushMicrotasks();

  assert.equal(context.state.view.selected_artist, 'Broadcast');
  assert.deepEqual(context.state.view.artists_sidebar, [
    { artist: 'Broadcast', count: 1 }, { artist: 'Mono', count: 2 },
  ]);
  assert.strictEqual(calls.applyViewPayload[1].artist_groups, calls.applyViewPayload[0].artist_groups);
});

test('a Sources change on an artist page answered before its root tree is built requests the tree the server named and keeps the page', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.state.view.selected_artist = 'Broadcast';
  const sidebarEndpoint = '/view-data?surface=albums&payload_tier=sidebar&category=new_arrivals';
  let hideCount = 0;
  context.state.gallery = { menuOpen: true };
  context.hideGalleryOptionsMenu = () => {
    hideCount += 1;
    context.state.gallery.menuOpen = false;
  };

  const selectedPromise = context.fetchAndRender('/view-data?surface=albums&artist=Broadcast&category=new_arrivals&root_sidebar=1', false, {
    preserveScroll: true,
    preserveGalleryOptionsMenu: true,
    preserveSidebarState: false,
  });
  pendingRequests[0].resolveWith({
    selected_artist: 'Broadcast',
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    album_count: 1,
    root_sidebar_followup_endpoint: sidebarEndpoint,
  });
  await selectedPromise;
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, sidebarEndpoint);
  pendingRequests[1].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    artist_count: 1,
    payload_tier: 'sidebar',
  });
  await flushMicrotasks();
  await flushMicrotasks();

  assert.equal(context.state.view.selected_artist, 'Broadcast');
  assert.deepEqual(context.state.view.artists_sidebar, [{ artist: 'Broadcast', count: 1 }]);
  assert.strictEqual(calls.applyViewPayload[1].artist_groups, calls.applyViewPayload[0].artist_groups);
  // The tree completes the Sources switch, so the Sources menu stays open under the user.
  assert.equal(hideCount, 0);
  assert.equal(context.state.gallery.menuOpen, true);
});

test('a startup answer without a named sidebar request queues no followup', async () => {
  const { context, pendingRequests } = createContext();
  context.state.view.selected_artist = 'Broadcast';
  const selectedPromise = context.fetchAndRender('/view-data?surface=albums&artist=Broadcast&root_sidebar=1', false, {
    startupRefresh: true,
    startupHydrationTier: 'full',
    startupHydrationFollowupEndpoint: '',
  });
  pendingRequests[0].resolveWith({
    selected_artist: 'Broadcast',
    artist_groups: [{ artist: 'Broadcast', albums: [] }],
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
  });
  await selectedPromise;
  await flushMicrotasks();
  assert.ok(!context.state.ui.pendingStartupHydrationFollowup);
  assert.equal(pendingRequests.length, 1);
});

test('fetchAndRender still schedules the full startup followup when sidebar hydration leaves a non-empty root view', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    artist_count: 1,
    album_count: 1,
  };
  context.state.awaitingInitialDataRefresh = true;

  const sidebarPromise = context.fetchAndRender('/view-data?payload_tier=sidebar', false, {
    startupRefresh: true,
    startupHydrationTier: 'sidebar',
    startupHydrationFollowupEndpoint: '/view-data',
  });
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 3 }],
    payload_tier: 'sidebar',
  });
  await sidebarPromise;
  await flushMicrotasks();

  assert.equal(context.startupMetrics.completed, 0);
  assert.equal(context.state.awaitingInitialDataRefresh, true);
  assert.equal(pendingRequests.length, 1);
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(scheduledTimeouts[0].delayMs, 350);
  scheduledTimeouts[0].callback();
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, '/view-data');

  pendingRequests[1].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    artist_count: 1,
    album_count: 1,
  });
  await flushMicrotasks();
  await flushMicrotasks();

  assert.equal(context.startupMetrics.completed, 1);
  assert.equal(context.state.awaitingInitialDataRefresh, false);
  assert.deepEqual(calls.applyViewPayload, [
    {
      artists_sidebar: [{ artist: 'Broadcast', count: 3 }],
      payload_tier: 'sidebar',
    },
    {
      artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
      artist_count: 1,
      album_count: 1,
    },
  ]);
});

test('fetchAndRender marks visible startup readiness after sidebar hydration without completing the full refresh', async () => {
  const { context, pendingRequests } = createContext();
  context.isEffectivelyEmptyView = () => true;
  context.scheduleBrowserTimeout = () => {};

  const sidebarPromise = context.fetchAndRender('/view-data?payload_tier=sidebar', false, {
    startupRefresh: true,
    startupHydrationTier: 'sidebar',
    startupHydrationFollowupEndpoint: '/view-data',
  });
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    artist_count: 123,
    payload_tier: 'sidebar',
  });
  await sidebarPromise;
  await flushMicrotasks();

  assert.equal(context.startupMetrics.visibleCompleted, 1);
  assert.equal(context.startupMetrics.completed, 0);
  assert.equal(context.startupMetrics.visibleCompletions[0].view.artist_count, 123);
  assert.deepEqual(JSON.parse(JSON.stringify(context.startupMetrics.visibleCompletions[0].detail)), {
    hydrationTier: 'sidebar',
  });
});

test('fetchAndRender completes selected artist startup through its sidebar followup', async () => {
  const { context, pendingRequests } = createContext();
  const fetchAndRender = context.fetchAndRender;
  let followupRequest;
  context.fetchAndRender = (...args) => {
    const result = fetchAndRender(...args);
    if (args[0] === '/view-data?payload_tier=sidebar') followupRequest = result;
    return result;
  };
  const scheduled = [];
  context.scheduleBrowserTimeout = (callback) => { scheduled.push(callback); return scheduled.length; };
  context.state.view.selected_artist = 'Broadcast';
  const request = context.fetchAndRender('/view-data?artist=Broadcast', false, {
    startupRefresh: true,
    startupHydrationTier: 'full',
    startupHydrationFollowupEndpoint: '/view-data?payload_tier=sidebar',
  });
  pendingRequests[0].resolveWith({
    selected_artist: 'Broadcast', query: '', artist_groups: [], payload_tier: 'full',
  });
  await request;
  for (const callback of scheduled.splice(0)) callback();
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, '/view-data?payload_tier=sidebar');
  pendingRequests[1].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }], payload_tier: 'sidebar',
  });
  await followupRequest;
  assert.equal(context.startupMetrics.completed, 1);
  assert.equal(context.state.view.selected_artist, 'Broadcast');
});

// A selected startup whose root scope is not yet published: its sidebar follow-up answers pending.
async function selectedStartupWithPendingRootTree() {
  const { context, pendingRequests } = createContext();
  const fetchAndRender = context.fetchAndRender;
  const followups = [];
  context.fetchAndRender = (...args) => {
    const result = fetchAndRender(...args);
    if (args[0] === '/view-data?payload_tier=sidebar') followups.push(result);
    return result;
  };
  const scheduled = [];
  context.scheduleBrowserTimeout = (callback) => { scheduled.push(callback); return scheduled.length; };
  const timers = [];
  context.setTimeout = (callback) => { timers.push(callback); return timers.length; };
  const buildApiUrl = context.buildApiUrl;
  context.buildApiUrl = (view, options = {}) => (options.payloadTier
    ? `/view-data?artist=${view.selected_artist || ''}&payload_tier=${options.payloadTier}` : buildApiUrl(view, options));
  context.state.view.selected_artist = 'Broadcast';
  const request = context.fetchAndRender('/view-data?artist=Broadcast', false, {
    startupRefresh: true,
    startupHydrationTier: 'full',
    startupHydrationFollowupEndpoint: '/view-data?payload_tier=sidebar',
  });
  pendingRequests[0].resolveWith({
    selected_artist: 'Broadcast', query: '', artist_groups: [], payload_tier: 'full',
  });
  await request;
  for (const callback of scheduled.splice(0)) callback();
  await flushMicrotasks();
  assert.equal(pendingRequests[1].url, '/view-data?payload_tier=sidebar');
  pendingRequests[1].resolveWith({
    status: 503, ok: false, code: 'gallery_projection_pending', publication_revision: '4',
  });
  await followups[0];
  await flushMicrotasks();
  return { context, pendingRequests, followups, timers };
}

test('the sidebar followup of a selected startup waits for its scope\'s publication, then applies the tree', async () => {
  // FTC-GALLERY-STARTUP-005Q, owner 2026-12-16: the root sidebar answers pending until its scope is published; the
  // follow-up neither retries on a timer nor gives up, and asks once more when /status reports a later publication.
  const { context, pendingRequests, followups, timers } = await selectedStartupWithPendingRootTree();
  assert.equal(context.startupMetrics.completed, 0);
  assert.equal(timers.length, 0, 'no retry or give-up timer');
  assert.equal(context.state.view.selected_artist, 'Broadcast');

  context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: '4' });
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 2, 'the publication it missed asks nothing');

  context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: '5' });
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 3);
  assert.equal(pendingRequests[2].url, '/view-data?artist=&payload_tier=artist_tree', 'the library\'s own tree read');
  const tree = [{ artist: 'Alpha', count: 2 }, { artist: 'Broadcast', count: 1 }];
  pendingRequests[2].resolveWith({ artists_sidebar: tree, payload_tier: 'artist_tree' });
  for (let attempt = 0; attempt < 10; attempt += 1) await flushMicrotasks();
  assert.equal(followups.length, 1, 'the start-up read itself is not repeated');
  assert.equal(context.startupMetrics.completed, 1);
  assert.deepEqual(context.state.view.artists_sidebar.map((item) => item.artist), ['Alpha', 'Broadcast']);
  assert.equal(context.state.view.selected_artist, 'Broadcast');

  context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: '6' });
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 3, 'a tree that arrived waits for nothing');
});

test('the tree a start-up waited for never brings back an artist the user has since left', async () => {
  // FTC-GALLERY-STARTUP-005Q: the start-up read of a view no longer shown is not repeated, as it would bring that
  // view's selection back; the library's tree arrives under the view now shown.
  const { context, pendingRequests, followups } = await selectedStartupWithPendingRootTree();
  context.state.ui.viewStateRevision = Number(context.state.ui.viewStateRevision || 0) + 1;
  context.state.view = { ...context.state.view, selected_artist: 'Alpha' };

  context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: '5' });
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 3);
  assert.equal(pendingRequests[2].url, '/view-data?artist=&payload_tier=artist_tree');
  pendingRequests[2].resolveWith({ artists_sidebar: [{ artist: 'Alpha' }, { artist: 'Broadcast' }] });
  for (let attempt = 0; attempt < 10; attempt += 1) await flushMicrotasks();
  assert.equal(followups.length, 1);
  assert.equal(context.state.view.selected_artist, 'Alpha');
  assert.deepEqual(context.state.view.artists_sidebar.map((item) => item.artist), ['Alpha', 'Broadcast']);
});

test('fetchAndRender completes startup refresh after sidebar hydration when no followup endpoint is present', async () => {
  const { context, pendingRequests } = createContext();

  const sidebarPromise = context.fetchAndRender('/view-data?payload_tier=sidebar', false, {
    startupRefresh: true,
    startupHydrationTier: 'sidebar',
    startupHydrationFollowupEndpoint: '',
  });
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    payload_tier: 'sidebar',
  });
  await sidebarPromise;
  await flushMicrotasks();

  assert.equal(context.startupMetrics.visibleCompleted, 1);
  assert.equal(context.startupMetrics.completed, 1);
});

test('fetchAndRender drops a queued startup followup when a user request is already pending', async () => {
  const { context, pendingRequests } = createContext();

  const sidebarPromise = context.fetchAndRender('/view-data?payload_tier=sidebar', false, {
    startupRefresh: true,
    startupHydrationTier: 'sidebar',
    startupHydrationFollowupEndpoint: '/view-data',
  });
  assert.equal(pendingRequests.length, 1);
  context.state.ui.pendingViewRequest = {
    url: '/view-data?artist=Broadcast',
    push: true,
    options: { preserveScroll: true },
  };
  pendingRequests[0].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 3 }],
    payload_tier: 'sidebar',
  });
  await sidebarPromise;
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, '/view-data?artist=Broadcast');
});

test('fetchAndRender clears queued startup followup state before a user request begins', async () => {
  const { context, pendingRequests } = createContext();
  context.state.awaitingInitialDataRefresh = true;
  context.state.ui.pendingStartupHydrationFollowup = {
    endpoint: '/view-data?surface=albums',
    options: {
      startupRefresh: true,
      startupHydrationTier: 'full',
    },
  };

  const requestPromise = context.fetchAndRender('/view-data?artist=Broadcast', true, {});

  assert.equal(context.state.awaitingInitialDataRefresh, false);
  assert.equal(context.state.ui.pendingStartupHydrationFollowup, null);
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/view-data?artist=Broadcast');

  pendingRequests[0].resolveWith({
    selected_artist: 'Broadcast',
    artist_groups: [{ artist: 'Broadcast' }],
  });
  await requestPromise;
});

test('dispatchStartupHydrationFollowup dispatches sidebar hydration for the retained selected artist', async () => {
  const { context, pendingRequests } = createContext();
  context.state.view.selected_artist = 'Selected artist';
  context.queueStartupHydrationFollowup('/view-data?payload_tier=sidebar', {
    startupHydrationTier: 'sidebar',
    retainMountedSelectedViewState: { ...context.state.view },
  });
  context.dispatchStartupHydrationFollowup(context.state.ui.pendingStartupHydrationFollowup);
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/view-data?payload_tier=sidebar');
});

test('dispatchStartupHydrationFollowup cancels retained sidebar hydration after navigation changes', async () => {
  for (const change of [
    (context) => { context.state.view.selected_artist = 'Another artist'; },
    // FTC-GALLERY-STARTUP-005Q: Home clears the selection; the stale follow-up must not bring it back.
    (context) => { context.state.view.selected_artist = ''; },
    (context) => { context.state.view.query = 'Another query'; },
    (context) => { context.state.ui.viewStateRevision += 1; },
  ]) {
    const { context, pendingRequests } = createContext();
    context.state.view.selected_artist = 'Selected artist';
    context.queueStartupHydrationFollowup('/view-data?payload_tier=sidebar', {
      startupHydrationTier: 'sidebar',
      retainMountedSelectedViewState: { ...context.state.view },
    });
    change(context);
    context.dispatchStartupHydrationFollowup(context.state.ui.pendingStartupHydrationFollowup);
    await flushMicrotasks();
    assert.equal(pendingRequests.length, 0);
    assert.equal(context.state.ui.pendingStartupHydrationFollowup, null);
  }
});

test('dispatchStartupHydrationFollowup retries a queued startup followup when the first dispatch sees the app still busy', async () => {
  const { context, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.state.busy = true;

  context.dispatchStartupHydrationFollowup({
    endpoint: '/view-data',
    options: {
      startupRefresh: true,
      startupHydrationTier: 'full',
    },
  });
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 0);
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(scheduledTimeouts[0].delayMs, 100);
  assert.equal(context.state.ui.pendingStartupHydrationFollowup.endpoint, '/view-data');

  context.state.busy = false;
  scheduledTimeouts[0].callback();
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/view-data');
});

test('dispatchStartupHydrationFollowup keeps the queued startup followup visible until the full fetch begins', async () => {
  const { context, pendingRequests } = createContext();
  context.state.ui.pendingStartupHydrationFollowup = {
    endpoint: '/view-data',
    options: {
      startupRefresh: true,
      startupHydrationTier: 'full',
    },
  };

  context.dispatchStartupHydrationFollowup(context.state.ui.pendingStartupHydrationFollowup);

  assert.equal(context.state.ui.pendingStartupHydrationFollowup.endpoint, '/view-data');
  assert.equal(pendingRequests.length, 0);

  await flushMicrotasks();

  assert.equal(context.state.ui.pendingStartupHydrationFollowup, null);
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/view-data');
});

test('dispatchStartupHydrationFollowup does not age out a required current-generation full hydration', async () => {
  const { context, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  let nowMs = 100;
  context.Date = { now: () => nowMs };
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.state.awaitingInitialDataRefresh = true;
  context.state.ui.viewStateRevision = 7;
  context.state.ui.pendingStartupHydrationFollowup = {
    endpoint: '/view-data',
    queuedAtMs: nowMs,
    originatingViewStateRevision: 7,
    options: {
      startupRefresh: true,
      startupHydrationTier: 'full',
    },
  };

  context.dispatchStartupHydrationFollowup(
    context.state.ui.pendingStartupHydrationFollowup,
    350,
  );
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(scheduledTimeouts[0].delayMs, 350);

  nowMs = 1201;
  scheduledTimeouts[0].callback();
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/view-data');
  assert.equal(context.state.awaitingInitialDataRefresh, true);

  pendingRequests[0].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    artist_count: 1,
    album_count: 1,
  });
  await flushMicrotasks();
  await flushMicrotasks();

  assert.equal(context.state.awaitingInitialDataRefresh, false);
  assert.equal(context.startupMetrics.completed, 1);
});

function dispatchAgedStartupFollowup(context, overrides = {}) {
  const scheduledTimeouts = [];
  context.Date = { now: () => 1201 };
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.state.awaitingInitialDataRefresh = true;
  context.state.ui.viewStateRevision = overrides.currentRevision ?? 7;
  context.state.ui.pendingStartupHydrationFollowup = {
    endpoint: '/view-data',
    queuedAtMs: 100,
    originatingViewStateRevision: overrides.originatingRevision ?? 7,
    options: {
      startupRefresh: true,
      startupHydrationTier: 'full',
    },
  };
  context.dispatchStartupHydrationFollowup(
    context.state.ui.pendingStartupHydrationFollowup,
    350,
  );
  return scheduledTimeouts;
}

test('aged startup hydration expires after stale revision or query and artist navigation', async () => {
  const scenarios = [
    { name: 'stale revision', configure: (context) => { context.state.ui.viewStateRevision = 8; } },
    { name: 'query navigation', configure: (context) => { context.state.view.query = 'Broadcast'; } },
    { name: 'artist navigation', configure: (context) => { context.state.view.selected_artist = 'Broadcast'; } },
  ];

  for (const scenario of scenarios) {
    const { context, pendingRequests } = createContext();
    const scheduledTimeouts = dispatchAgedStartupFollowup(context);
    scenario.configure(context);
    scheduledTimeouts[0].callback();
    await flushMicrotasks();

    assert.equal(pendingRequests.length, 0, scenario.name);
    assert.equal(scheduledTimeouts.length, 1, scenario.name);
    assert.equal(context.state.ui.pendingStartupHydrationFollowup, null, scenario.name);
    assert.equal(context.state.awaitingInitialDataRefresh, false, scenario.name);
  }
});

test('aged startup hydration yields to a busy queued user request without retrying', async () => {
  const { context, pendingRequests } = createContext();
  context.state.busy = true;
  context.state.ui.activeViewRequestUrl = '/view-data?artist=Broadcast';
  context.state.ui.activeViewRequestStartupRefresh = false;
  context.state.ui.pendingViewRequest = {
    url: '/view-data?artist=Broadcast',
    push: true,
    options: {},
    originatingViewStateRevision: 7,
  };

  const scheduledTimeouts = dispatchAgedStartupFollowup(context);
  scheduledTimeouts[0].callback();
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 0);
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(context.state.ui.pendingStartupHydrationFollowup, null);
  assert.equal(context.state.awaitingInitialDataRefresh, false);
  assert.equal(context.state.ui.pendingViewRequest.url, '/view-data?artist=Broadcast');
});

test('aged startup hydration preserves same-generation utility deferral through successful resume', async () => {
  const { context, pendingRequests } = createContext();
  let utilityModalOpen = true;
  const originalGetElementById = context.document.getElementById;
  context.document.getElementById = (id) => (
    id === 'utility-modal' ? { hidden: !utilityModalOpen } : originalGetElementById(id)
  );

  const scheduledTimeouts = dispatchAgedStartupFollowup(context);
  scheduledTimeouts[0].callback();
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 0);
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(context.state.awaitingInitialDataRefresh, true);
  const deferred = context.state.ui.deferredUtilityViewRequest;
  assert.equal(deferred.originatingViewStateRevision, 7);

  utilityModalOpen = false;
  context.state.ui.deferredUtilityViewRequest = null;
  const resumePromise = context.fetchAndRender(deferred.url, deferred.push, deferred.options);
  pendingRequests[0].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    artist_count: 1,
    album_count: 1,
  });
  await resumePromise;

  assert.equal(context.state.awaitingInitialDataRefresh, false);
  assert.equal(context.startupMetrics.completed, 1);
});

test('terminal full startup hydration rejection and cancellation clear the awaiting state', async () => {
  const rejected = createContext();
  rejected.context.state.awaitingInitialDataRefresh = true;
  const rejectedPromise = rejected.context.fetchAndRender('/view-data', false, {
    startupRefresh: true,
    startupHydrationTier: 'full',
  });
  rejected.pendingRequests[0].rejectWith(new Error('aged hydration failed'));
  await assert.rejects(rejectedPromise, /aged hydration failed/);
  assert.equal(rejected.calls.startupFailures, 1);
  assert.equal(rejected.context.state.awaitingInitialDataRefresh, false);
  assert.equal(rejected.context.state.ui.pendingStartupHydrationFollowup, null);

  const cancelled = createContext();
  cancelled.context.state.awaitingInitialDataRefresh = true;
  const cancelledPromise = cancelled.context.fetchAndRender('/view-data', false, {
    startupRefresh: true,
    startupHydrationTier: 'full',
  });
  cancelled.context.state.ui.activeViewRequestController.abort();
  assert.equal(await cancelledPromise, false);
  assert.equal(cancelled.calls.startupFailures, 0);
  assert.equal(cancelled.context.state.awaitingInitialDataRefresh, false);
  assert.equal(cancelled.context.state.ui.pendingStartupHydrationFollowup, null);
});

test('dispatchStartupHydrationFollowup defers full gallery work while the utility modal is open', async () => {
  const { context, pendingRequests } = createContext();
  const originalGetElementById = context.document.getElementById;
  context.document.getElementById = (id) => (
    id === 'utility-modal' ? { hidden: false } : originalGetElementById(id)
  );
  context.state.ui.pendingStartupHydrationFollowup = {
    endpoint: '/view-data?surface=albums&omit_sidebar=1',
    options: {
      startupRefresh: true,
      startupHydrationTier: 'full',
      preserveScroll: true,
    },
  };

  context.dispatchStartupHydrationFollowup(context.state.ui.pendingStartupHydrationFollowup);
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 0);
  assert.equal(context.state.ui.pendingStartupHydrationFollowup, null);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.ui.deferredUtilityViewRequest)), {
    url: '/view-data?surface=albums&omit_sidebar=1',
    push: false,
    originatingViewStateRevision: 0,
    options: {
      startupRefresh: true,
      startupHydrationTier: 'full',
      preserveScroll: true,
    },
  });
});

test('fetchAndRender clears awaitingInitialDataRefresh after a successful full startup hydration payload', async () => {
  const { context, pendingRequests } = createContext();
  context.state.awaitingInitialDataRefresh = true;

  const startupPromise = context.fetchAndRender('/view-data?surface=albums', false, {
    startupRefresh: true,
    startupHydrationTier: 'full',
  });
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'broadcast-tender-buttons' }] }],
    artist_count: 1,
    album_count: 1,
  });
  await startupPromise;
  await flushMicrotasks();

  assert.equal(context.state.awaitingInitialDataRefresh, false);
});

test('browseScannedLibrarySnapshot requests the albums surface when the root shell is on Home', async () => {
  const { context, pendingRequests } = createContext();
  context.state.view = {
    ...context.state.view,
    surface: {
      active: 'home',
      default: 'home',
    },
  };
  context.buildApiUrl = (value) => {
    if (value?.surface?.active === 'albums' || value?.surface_request === 'albums') {
      return '/view-data?surface=albums';
    }
    return '/home-data';
  };
  context.isEffectivelyEmptyView = () => false;

  const browsePromise = context.browseScannedLibrarySnapshot();
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/view-data?surface=albums');

  pendingRequests[0].resolveWith({
    surface: {
      active: 'albums',
      default: 'home',
    },
    artist_groups: [{ artist: 'Broadcast', albums: [] }],
  });
  await browsePromise;
});

test('browseScannedLibrarySnapshot restarts an in-flight identical browse request when the user explicitly asks to browse scanned results', async () => {
  const { context, pendingRequests } = createContext();
  context.buildApiUrl = () => '/view-data?surface=albums';

  const startupPromise = context.fetchAndRender('/view-data?surface=albums', false, {
    startupRefresh: true,
  });
  assert.equal(pendingRequests.length, 1);

  const browsePromise = context.browseScannedLibrarySnapshot();

  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[0].options.signal.aborted, true);
  assert.equal(pendingRequests[1].url, '/view-data?surface=albums');

  pendingRequests[1].resolveWith({
    surface: {
      active: 'albums',
      default: 'albums',
    },
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    album_count: 1,
  });
  await browsePromise;
  await flushMicrotasks();
  await startupPromise;
});

test('browseScannedLibrarySnapshot interrupts a background view request in flight (FTC-OPS-014)', async () => {
  const { context, pendingRequests } = createContext();
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.isEffectivelyEmptyView = () => false;

  // A next page of the gallery, still loading when the user presses Browse on the scan page.
  const backgroundPromise = context.fetchAndRender('/view-data?surface=albums&gallery_cursor=page-2', false, {
    preserveScroll: true,
  });
  assert.equal(pendingRequests.length, 1);

  const browsePromise = context.browseScannedLibrarySnapshot();

  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[0].options.signal.aborted, true, 'Browse restarts the background request');
  assert.equal(pendingRequests[1].url, '/view-data?surface=albums');
  pendingRequests[1].resolveWith({
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    album_count: 1,
  });
  await browsePromise;
  await flushMicrotasks();
  await backgroundPromise;
});

test('browseScannedLibrarySnapshot leaves the loader as soon as a snapshot is returned', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.ui.browseScannedResultsLoading = false;

  const browsePromise = context.browseScannedLibrarySnapshot();
  assert.equal(context.state.ui.browseScannedResultsLoading, true);
  assert.equal(pendingRequests.length, 1);

  pendingRequests[0].resolveWith({
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    album_count: 1,
  });
  await browsePromise;

  assert.equal(context.state.ui.browseScannedResultsLoading, false);
  assert.equal(pendingRequests.length, 1);
  assert.equal(calls.renderLibraryLoader.length, 2);
});

test('browseScannedLibrarySnapshot consumes Scan Page return context only after a nonempty browse payload', async () => {
  const errorFixture = createContext();
  const errorReturnContext = {
    view: { query: 'missing album', selected_artist: '' },
    searchDraftQuery: 'missing album',
    url: '',
  };
  errorFixture.context.state.ui.forceScanPageVisible = true;
  errorFixture.context.state.ui.scanPageReturnContext = errorReturnContext;
  errorFixture.context.buildApiUrl = () => '/view-data?surface=albums';

  const errorBrowsePromise = errorFixture.context.browseScannedLibrarySnapshot();
  errorFixture.pendingRequests[0].rejectWith(new Error('browse failed'));
  await errorBrowsePromise;

  assert.equal(errorFixture.context.state.ui.scanPageReturnContext, errorReturnContext);
  assert.equal(errorFixture.context.state.ui.forceScanPageVisible, true);

  const emptyFixture = createContext();
  const emptyReturnContext = {
    view: { query: 'missing album', selected_artist: '' },
    searchDraftQuery: 'missing album',
    url: '',
  };
  let emptyChecks = 0;
  emptyFixture.context.state.ui.forceScanPageVisible = true;
  emptyFixture.context.state.ui.scanPageReturnContext = emptyReturnContext;
  emptyFixture.context.buildApiUrl = () => '/view-data?surface=albums';
  emptyFixture.context.isEffectivelyEmptyView = () => {
    emptyChecks += 1;
    return emptyChecks > 1;
  };

  const emptyBrowsePromise = emptyFixture.context.browseScannedLibrarySnapshot();
  emptyFixture.pendingRequests[0].resolveWith({
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [],
    album_count: 0,
  });
  await emptyBrowsePromise;

  assert.equal(emptyFixture.context.state.ui.scanPageReturnContext, emptyReturnContext);
  assert.equal(emptyFixture.context.state.ui.forceScanPageVisible, true);

  const { context, calls, pendingRequests, searchInput } = createContext();
  const savedReturnContext = {
    view: { query: 'missing album', selected_artist: '' },
    searchDraftQuery: 'missing album',
    url: '',
  };
  context.state.ui.forceScanPageVisible = true;
  context.state.ui.scanPageReturnContext = savedReturnContext;
  context.state.ui.searchDraftQuery = 'missing album';
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.isEffectivelyEmptyView = (view) => Number(view?.album_count || 0) === 0;

  const browsePromise = context.browseScannedLibrarySnapshot();
  pendingRequests[0].resolveWith({
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    album_count: 1,
  });
  await browsePromise;

  assert.deepEqual({
    scanPageReturnContext: context.state.ui.scanPageReturnContext,
    forceScanPageVisible: context.state.ui.forceScanPageVisible,
    searchDraftQuery: context.state.ui.searchDraftQuery,
    searchInputValue: searchInput.value,
    pushedViewCount: calls.pushBrowserViewState.length,
    normalGalleryRenderCount: calls.renderView.length,
  }, {
    scanPageReturnContext: null,
    forceScanPageVisible: false,
    searchDraftQuery: '',
    searchInputValue: '',
    pushedViewCount: 1,
    normalGalleryRenderCount: 2,
  });
});
test('browseScannedLibrarySnapshot renders a reusable root snapshot before its refresh returns', async () => {
  const {
    context,
    calls,
    pendingRequests,
    searchInput,
  } = createContext();
  context.state.ui.forceScanPageVisible = true;
  context.state.ui.scanPageReturnContext = {
    view: { query: 'old query', selected_artist: 'Old Artist' },
    searchDraftQuery: 'old query',
    url: '',
  };
  context.state.ui.searchDraftQuery = 'old query';
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.isEffectivelyEmptyView = (view) => Number(view?.album_count || 0) === 0;
  context.getReusableRootBrowseView = () => ({
    query: '',
    selected_artist: '',
    all_artists_active: true,
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    album_count: 1,
  });

  const browsePromise = context.browseScannedLibrarySnapshot();

  assert.equal(context.state.ui.scanPageReturnContext, null);
  assert.equal(context.state.ui.forceScanPageVisible, false);
  assert.equal(context.state.ui.searchDraftQuery, '');
  assert.equal(searchInput.value, '');
  assert.equal(context.state.view.album_count, 1);
  assert.equal(calls.renderView.length, 1);
  assert.equal(pendingRequests.length, 1);

  pendingRequests[0].resolveWith({
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons-refreshed' }],
    }],
    album_count: 1,
  });
  await browsePromise;
});

test('browseScannedLibrarySnapshot preserves mounted album-card children while resetting the root gallery', async () => {
  const {
    context,
    calls,
    pendingRequests,
  } = createContext();
  context.state.ui.forceScanPageVisible = true;
  context.state.ui.scanPageReturnContext = {
    view: { query: '', selected_artist: '' },
    searchDraftQuery: '',
    url: '',
  };
  context.state.view = {
    query: '',
    selected_artist: '',
    all_artists_active: true,
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    album_count: 1,
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.getReusableRootBrowseView = () => ({
    query: '',
    selected_artist: '',
    all_artists_active: true,
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    album_count: 1,
  });
  context.document.getElementById('artist-groups').querySelectorAll = (selector) => (
    selector === '.album-card' ? [{ dataset: { albumKey: 'broadcast::tender-buttons' } }] : []
  );

  const browsePromise = context.browseScannedLibrarySnapshot();

  assert.equal(calls.renderView[0]?.preserveMountedGalleryChildren, true);
  assert.equal(calls.renderView[0]?.preserveMountedGallery, undefined);
  pendingRequests[0].resolveWith({
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    album_count: 1,
  });
  await browsePromise;
});

test('browseScannedLibrarySnapshot replaces a mounted gallery whose identity differs from the reusable root snapshot', async () => {
  const {
    context,
    calls,
    pendingRequests,
  } = createContext();
  context.state.view = {
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::sola-scriptura' }],
    }],
    album_count: 1,
  };
  context.state.ui.forceScanPageVisible = true;
  context.state.ui.scanPageReturnContext = {
    view: structuredClone(context.state.view),
    searchDraftQuery: 'Neal Morse',
    url: '',
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.getReusableRootBrowseView = () => ({
    query: '',
    selected_artist: '',
    all_artists_active: true,
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    album_count: 1,
  });
  context.document.getElementById('artist-groups').querySelectorAll = (selector) => (
    selector === '.album-card' ? [{ dataset: { albumKey: 'neal-morse::sola-scriptura' } }] : []
  );

  const browsePromise = context.browseScannedLibrarySnapshot();

  assert.equal(
    calls.renderView[0]?.preserveMountedGallery,
    undefined,
    'a selected-artist gallery must be replaced when Browse switches state to the reusable root snapshot',
  );
  pendingRequests[0].resolveWith({
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    album_count: 1,
  });
  await browsePromise;
});

test('browseScannedLibrarySnapshot defers its root refresh while an incremental scan is active', async () => {
  const { context, pendingRequests } = createContext();
  context.state.status = { scan_in_progress: true };
  context.state.ui.forceScanPageVisible = true;
  context.state.ui.scanPageReturnContext = {
    view: { query: '', selected_artist: '' },
    searchDraftQuery: '',
    url: '',
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.isEffectivelyEmptyView = (view) => Number(view?.album_count || 0) === 0;
  context.getReusableRootBrowseView = () => ({
    query: '',
    selected_artist: '',
    all_artists_active: true,
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    album_count: 1,
  });

  const browsePromise = context.browseScannedLibrarySnapshot();
  const refreshRequestCount = pendingRequests.length;
  pendingRequests[0]?.resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [] }],
    album_count: 1,
  });
  await browsePromise;

  assert.equal(refreshRequestCount, 0);
  assert.equal(context.state.view.album_count, 1);
  assert.equal(context.state.ui.forceScanPageVisible, false);
});

test('browseScannedLibrarySnapshot immediately restores the retained root gallery when current and cached views are empty', async () => {
  const {
    context,
    calls,
    pendingRequests,
  } = createArtistFamilyOwnershipContext();
  const retainedRootView = {
    surface: { active: 'albums', default: 'albums' },
    query: '',
    selected_artist: '',
    all_artists_active: true,
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{
        key: 'broadcast::tender-buttons',
        name: 'Tender Buttons',
        album_artist: 'Broadcast',
      }],
    }],
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    album_count: 1,
    artist_count: 1,
    gallery_scope: 'all',
  };
  context.state.status = { scan_in_progress: true };
  context.state.view = {
    surface: { active: 'albums', default: 'albums' },
    query: '',
    selected_artist: '',
    artist_groups: [],
    artists_sidebar: [],
    album_count: 0,
    artist_count: 0,
    gallery_scope: 'all',
  };
  context.state.gallery.reusableRootBrowseView = null;
  context.state.gallery.reusableRootBrowseViewSignature = '';
  context.state.ui.forceScanPageVisible = true;
  context.state.ui.scanPageReturnContext = {
    view: retainedRootView,
    searchDraftQuery: '',
    url: '',
  };

  const browsePromise = context.browseScannedLibrarySnapshot();
  const immediateState = {
    scanPageReturnContextCleared: context.state.ui.scanPageReturnContext === null,
    forceScanPageVisible: context.state.ui.forceScanPageVisible,
    pendingRequestCount: pendingRequests.length,
    renderViewCount: calls.renderView.length,
    renderViewOptions: calls.renderView[0],
  };
  if (pendingRequests[0]) {
    pendingRequests[0].resolveWith(retainedRootView);
  }
  await browsePromise;

  assert.deepEqual(immediateState, {
    scanPageReturnContextCleared: true,
    forceScanPageVisible: false,
    pendingRequestCount: 0,
    renderViewCount: 1,
    renderViewOptions: undefined,
  });
});

test('browseScannedLibrarySnapshot paints a reusable active-scan gallery before any loading state', async () => {
  const {
    context,
    pendingRequests,
  } = createArtistFamilyOwnershipContext();
  const rootView = {
    surface: { active: 'albums', default: 'albums' },
    query: '',
    selected_artist: '',
    all_artists_active: true,
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{
        key: 'broadcast::tender-buttons',
        name: 'Tender Buttons',
        album_artist: 'Broadcast',
      }],
    }],
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    album_count: 1,
    artist_count: 1,
    gallery_scope: 'all',
  };
  context.state.status = {
    scan_in_progress: true,
    scan_phase: 'indexing',
  };
  context.state.view = JSON.parse(JSON.stringify(rootView));
  context.state.ui.forceScanPageVisible = true;
  context.state.ui.scanPageReturnContext = {
    view: JSON.parse(JSON.stringify(rootView)),
    searchDraftQuery: '',
    url: '',
  };
  const paintTimeline = [];
  context.renderView = () => {
    paintTimeline.push({
      kind: 'gallery',
      browseLoading: Boolean(context.state.ui.browseScannedResultsLoading),
    });
  };
  context.renderLibraryLoader = () => {
    paintTimeline.push({
      kind: 'loader',
      browseLoading: Boolean(context.state.ui.browseScannedResultsLoading),
    });
  };

  await context.browseScannedLibrarySnapshot();

  assert.equal(pendingRequests.length, 0);
  assert.equal(paintTimeline[0]?.kind, 'gallery');
  assert.equal(
    paintTimeline.some((paint) => paint.kind === 'loader' && paint.browseLoading),
    false,
    'A reusable root gallery must replace Scan Page without painting a browse-loading frame.',
  );
});

test('Scan Page Back aborts an in-flight Browse refresh and rejects its late payload', async () => {
  const { context, calls, pendingRequests } = createContext();
  const savedView = {
    query: 'Neal',
    selected_artist: 'Neal Morse',
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal::sola-scriptura' }],
    }],
    album_count: 1,
  };
  context.state.view = JSON.parse(JSON.stringify(savedView));
  context.state.ui.forceScanPageVisible = true;
  context.state.ui.scanPageReturnContext = {
    view: JSON.parse(JSON.stringify(savedView)),
    searchDraftQuery: 'Neal',
    url: '',
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.isEffectivelyEmptyView = () => false;

  const browsePromise = context.browseScannedLibrarySnapshot();
  assert.equal(pendingRequests.length, 1);

  context.closeScanPage();
  const browseRequestWasAborted = pendingRequests[0].options.signal.aborted;
  if (!browseRequestWasAborted) {
    pendingRequests[0].resolveWith({
      query: '',
      selected_artist: '',
      artist_groups: [{
        artist: 'Late Artist',
        albums: [{ key: 'late::payload' }],
      }],
      album_count: 1,
    });
  }
  await browsePromise;

  assert.equal(browseRequestWasAborted, true);
  assert.equal(context.state.ui.scanPageReturnContext, null);
  assert.equal(context.state.view.selected_artist, savedView.selected_artist);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'neal::sola-scriptura');
  assert.equal(calls.applyViewPayload.length, 0);
});


test('browseScannedLibrarySnapshot clears stale search and artist filters before requesting the root albums snapshot', async () => {
  const { context, pendingRequests } = createContext();
  let requestedView = null;
  context.state.view = {
    ...context.state.view,
    query: 'missing album',
    selected_artist: 'Missing Artist',
    all_artists_active: false,
    related_filter_artists: ['Related Artist'],
    primary_filter_active: true,
    surface: { active: 'albums', default: 'albums' },
  };
  context.buildApiUrl = (value) => {
    requestedView = value;
    return '/view-data?surface=albums';
  };
  context.isEffectivelyEmptyView = () => false;

  const browsePromise = context.browseScannedLibrarySnapshot();
  pendingRequests[0].resolveWith({
    surface: { active: 'albums', default: 'albums' },
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
    album_count: 1,
  });
  await browsePromise;

  assert.equal(requestedView.query, '');
  assert.equal(requestedView.selected_artist, '');
  assert.equal(requestedView.all_artists_active, true);
  assert.equal(Array.isArray(requestedView.related_filter_artists), true);
  assert.equal(requestedView.related_filter_artists.length, 0);
  assert.equal(requestedView.primary_filter_active, false);
});

test('idle pollStatus waits for real foreground cover idle and retries immediately afterward', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduled = [];
  let releaseForegroundIdle;
  const foregroundIdle = new Promise((resolve) => { releaseForegroundIdle = resolve; });
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  };
  context.galleryCoverLoadScheduler = {
    isForegroundIdle() { return false; },
    whenForegroundIdle() { return foregroundIdle; },
  };
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduled.push({ callback, delayMs });
    return scheduled.length;
  };

  const deferredPoll = context.pollStatus();
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 0, 'non-urgent status traffic must not compete with foreground covers');

  releaseForegroundIdle();
  await deferredPoll;
  assert.equal(scheduled.length, 2);
  assert.equal(scheduled[0].delayMs, 1200);
  assert.deepEqual(calls.clearedTimeouts, [1]);
  assert.equal(scheduled[1].delayMs, 25);
  assert.equal(calls.updateStatusIndicator.length, 0);

  context.galleryCoverLoadScheduler.isForegroundIdle = () => true;
  scheduled[1].callback();
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/status');
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    covers_outcome: 'completed',
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await flushMicrotasks();
});

test('idle pollStatus cannot wait forever for stalled foreground cover work', async () => {
  const { context, pendingRequests } = createContext();
  const scheduled = [];
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  };
  context.galleryCoverLoadScheduler = {
    isForegroundIdle() { return false; },
    whenForegroundIdle() { return new Promise(() => {}); },
  };
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduled.push({ callback, delayMs });
    return scheduled.length;
  };

  const statusPromise = context.pollStatus();
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 0);
  assert.equal(scheduled.length, 1);
  assert.equal(scheduled[0].delayMs, 1200);

  scheduled[0].callback();
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/status');
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await statusPromise;
});

// Owner 2026-12-06 (LIVE-UPDATES-01): a merge or split showed in another open tab "later than 2 s". A structural save
// publishes its gallery membership in a second commit, so the change that shows it arrives just after the first
// refresh drew new cards, while their covers load. That live change reads status at once instead of waiting for
// the covers (up to 1.2 s); routine polls still wait.
test('a live library change reads status at once while foreground covers load, and only that poll skips the wait', async () => {
  const { context, pendingRequests } = createContext();
  const scheduled = [];
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  };
  context.galleryCoverLoadScheduler = {
    isForegroundIdle() { return false; },
    whenForegroundIdle() { return new Promise(() => {}); },
  };
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduled.push({ callback, delayMs });
    return scheduled.length;
  };

  context.requestLibraryChangeViewRefresh(7);
  assert.deepEqual(scheduled.map(({ delayMs }) => delayMs), [0]);
  void scheduled[0].callback();
  await flushMicrotasks();
  assert.deepEqual(pendingRequests.map(({ url }) => url), ['/status'], 'the live change waits for no cover');
  assert.deepEqual(scheduled.map(({ delayMs }) => delayMs), [0]);

  void context.pollStatus();
  await flushMicrotasks();
  assert.equal(pendingRequests.length, 1, 'a routine poll still waits for foreground covers');
  assert.equal(scheduled.at(-1).delayMs, 1200);
});

test('busy pollStatus is never delayed by foreground cover activity', async () => {
  const { context, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.status = {
    scan_in_progress: true,
    relations_in_progress: false,
    covers_in_progress: false,
  };
  context.galleryCoverLoadScheduler = {
    isForegroundIdle() { return false; },
    whenForegroundIdle() { throw new Error('busy status polling must not wait for foreground idle'); },
  };

  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/status');
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    scan_in_progress: true,
    relations_in_progress: false,
  });
  await statusPromise;
});

// An open menu keeps its rows until it closes, so a faster read would have no reader.
test('busy pollStatus keeps the busy pace while the status context menu is visible', async () => {
  const { context, pendingRequests } = createContext();
  const scheduled = [];
  const originalGetElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = (id) => (
    id === 'status-context-menu' ? { hidden: false } : originalGetElementById(id)
  );
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduled.push({ callback, delayMs });
    return scheduled.length;
  };
  context.state.status = {
    scan_in_progress: true,
    relations_in_progress: false,
    covers_in_progress: false,
  };

  const statusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    covers_in_progress: true,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await statusPromise;

  assert.equal(scheduled.at(-1).delayMs, 1000);
});

test('pollStatus does not refresh the populated root browse when cover work finishes', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.view = {
    ...context.state.view,
    query: '',
    selected_artist: '',
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.wasCoverPollingBusy = true;
  context.state.wasPollingBusy = false;

  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    covers_outcome: 'completed',
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await statusPromise;
  await flushMicrotasks();

  assert.equal(pendingRequests.length, 1);
  assert.deepEqual(calls.fetchRequests.map((request) => request.url), ['/status']);
  assert.deepEqual(calls.showToast, []);
});

for (const coversChanged of [false, true]) {
  test(`pollStatus ${coversChanged ? 'refreshes' : 'leaves'} the open artist view when a cover run that ${coversChanged ? 'changed' : 'changed no'} cover finishes`, async () => {
    const { context, calls, pendingRequests } = createContext();
    context.scheduleBrowserTimeout = () => {};
    context.state.view = {
      ...context.state.view,
      query: 'flower kings',
      selected_artist: 'The Flower Kings',
      artist_groups: [{ artist: 'The Flower Kings', albums: [{ key: 'islands' }] }],
    };
    context.buildApiUrl = () => '/view-data?surface=albums&q=flower+kings&artist=The+Flower+Kings';
    context.state.wasCoverPollingBusy = true;
    context.state.wasPollingBusy = false;
    context.state.coverChangeRevisionAtIdle = 4;

    const statusPromise = context.pollStatus();
    pendingRequests[0].resolveWith({
      covers_in_progress: false,
      covers_outcome: 'completed',
      covers_change_revision: coversChanged ? 5 : 4,
      scan_in_progress: false,
      relations_in_progress: false,
    });
    for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
      await flushMicrotasks();
    }
    if (coversChanged) {
      pendingRequests[1].resolveWith({
        selected_artist: 'The Flower Kings',
        artist_groups: [{ artist: 'The Flower Kings', albums: [{ key: 'islands' }] }],
        album_count: 1,
      });
    }
    await statusPromise;
    await flushMicrotasks();

    assert.deepEqual(
      calls.fetchRequests.map((request) => request.url),
      coversChanged
        ? ['/status', '/view-data?surface=albums&q=flower+kings&artist=The+Flower+Kings']
        : ['/status'],
    );
    assert.equal(context.state.coverChangeRevisionAtIdle, coversChanged ? 5 : 4);
    assert.deepEqual(calls.showToast, []);
  });
}

test('pollStatus reports an interrupted cover run without claiming covers were updated', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.view = {
    ...context.state.view,
    query: '',
    selected_artist: '',
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.wasCoverPollingBusy = true;
  context.state.wasPollingBusy = false;

  const statusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    covers_outcome: '',
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await statusPromise;
  await flushMicrotasks();

  assert.deepEqual(calls.showToast, [{
    message: 'Cover search was interrupted.',
    level: 'warning',
    durationMs: 4800,
  }]);
});

test('pollStatus defers cover reconciliation until an in-flight selected-artist request settles', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.view = {
    ...context.state.view,
    query: '',
    selected_artist: '',
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
  };
  context.state.wasCoverPollingBusy = true;
  context.state.wasPollingBusy = false;

  const selectedArtistPromise = context.fetchAndRender('/view-data?artist=A.C.T&omit_sidebar=1', true);
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/view-data?artist=A.C.T&omit_sidebar=1');

  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, '/status');
  pendingRequests[1].resolveWith({
    covers_in_progress: false,
    covers_outcome: 'completed',
    scan_in_progress: false,
    relations_in_progress: false,
  });
  for (let attempt = 0; attempt < 5; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[0].options.signal.aborted, false);

  pendingRequests[0].resolveWith({
    selected_artist: 'A.C.T',
    artist_groups: [{ artist: 'A.C.T', albums: [{ key: 'silence' }] }],
    album_count: 1,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests.length, 3);
  assert.equal(pendingRequests[2].url, '/view-data?artist=A.C.T');
  pendingRequests[2].resolveWith({
    selected_artist: 'A.C.T',
    artist_groups: [{ artist: 'A.C.T', albums: [{ key: 'silence-with-cover' }] }],
    album_count: 1,
  });
  await selectedArtistPromise;
  await statusPromise;
  await flushMicrotasks();

  assert.deepEqual(calls.fetchRequests.map((request) => request.url), [
    '/view-data?artist=A.C.T&omit_sidebar=1',
    '/status',
    '/view-data?artist=A.C.T',
  ]);
  assert.deepEqual(calls.showToast, []);
});

test('pollStatus refreshes the current loaded gallery when a background scan completes', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
  };
  context.state.awaitingInitialDataRefresh = false;
  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;

  const inFlightViewPromise = context.fetchAndRender('/view-data?surface=albums', false);
  assert.equal(pendingRequests.length, 1);

  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, '/status');
  pendingRequests[1].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await statusPromise;
  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[0].options.signal.aborted, false);
  pendingRequests[0].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'stale-pre-commit' }] }],
    album_count: 1,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(pendingRequests.length, 3);
  assert.equal(pendingRequests[2].url, '/view-data?surface=albums');
  pendingRequests[2].resolveWith({
    artist_groups: [
      { artist: 'Broadcast', albums: [{ key: 'tender-buttons' }, { key: 'spell-blanket' }] },
    ],
    album_count: 2,
  });

  await inFlightViewPromise;
  await flushMicrotasks();

  assert.equal(context.state.awaitingInitialDataRefresh, false);
  assert.equal(context.state.view.album_count, 2);
  assert.deepEqual(calls.fetchRequests.map((request) => request.url), [
    '/view-data?surface=albums',
    '/status',
    '/view-data?surface=albums',
  ]);
  assert.deepEqual(calls.showToast, [{
    message: 'Library scan complete.',
    level: 'success',
    durationMs: 3200,
  }]);
});

test('pollStatus refreshes the loaded gallery when targeted inventory revision advances', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
  };
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 12,
  };

  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 13,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, '/view-data?surface=albums');
  pendingRequests[1].resolveWith({
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'tender-buttons', missing_from_library: true }],
    }],
    album_count: 1,
  });
  await statusPromise;
  await flushMicrotasks();

  assert.equal(context.state.view.artist_groups[0].albums[0].missing_from_library, true);
  assert.deepEqual(calls.fetchRequests.map((request) => request.url), [
    '/status',
    '/view-data?surface=albums',
  ]);
  assert.equal(
    calls.hydratedAlbumDetailInvalidations,
    2,
    'inventory refresh invalidates before dispatch and again after applying the canonical payload',
  );
  assert.deepEqual(calls.showToast, []);
});

for (const [label, scanPhase, lastRefreshAgoMs, refreshes] of [
  ['shows albums a reading scan has published', 'indexing', 60_000, true],
  ['waits a few seconds between live scan refreshes', 'indexing', 1_000, false],
  ['leaves a finalizing scan to its completion refresh', 'finalizing', 60_000, false],
]) {
  test(`pollStatus ${label}`, async () => {
    const { context, pendingRequests } = createContext();
    context.scheduleBrowserTimeout = () => {};
    context.buildApiUrl = () => '/view-data?surface=albums';
    context.state.ui.lastLiveScanRefreshAt = Date.now() - lastRefreshAgoMs;
    // Already finalizing: entering that phase has its own completion refresh.
    context.state.wasScanFinalizing = scanPhase === 'finalizing';
    const scanning = {
      scan_in_progress: true,
      scan_phase: scanPhase,
      relations_in_progress: false,
      covers_in_progress: false,
    };
    context.state.status = { ...scanning, inventory_mutation_revision: 12 };

    const statusPromise = context.pollStatus();
    pendingRequests[0].resolveWith({ ...scanning, inventory_mutation_revision: 13 });
    for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
      await flushMicrotasks();
    }

    assert.equal(pendingRequests.length, refreshes ? 2 : 1, pendingRequests.map((request) => request.url).join(' '));
    if (refreshes) {
      assert.equal(pendingRequests[1].url, '/view-data?surface=albums');
      pendingRequests[1].resolveWith({ artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'new' }] }], album_count: 1 });
    }
    await statusPromise;
    await flushMicrotasks();
    assert.equal(context.state.ui.pendingInventoryMutationViewRefresh, !refreshes);
  });
}

test('pollStatus does not reload a foreground view already read at the advanced inventory revision', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.ui.appliedViewInventoryMutationRevision = 13;
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 12,
  };

  const statusRequest = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 13,
  });
  await flushMicrotasks();
  if (pendingRequests[1]) {
    pendingRequests[1].resolveWith({ artist_groups: [] });
  }
  await statusRequest;

  assert.equal(context.state.ui.appliedViewInventoryMutationRevision, 13);
  assert.deepEqual(calls.fetchRequests.map(request => request.url), [
    '/status',
  ]);
  assert.equal(Boolean(context.state.ui.pendingInventoryMutationViewRefresh), false);
});

function galleryPublicationFixture(knownRevision) {
  const fixture = createContext();
  fixture.context.scheduleBrowserTimeout = () => {};
  fixture.context.buildApiUrl = () => '/view-data?surface=albums';
  fixture.context.state.view = {
    ...fixture.context.state.view,
    artists_sidebar: [{ artist: 'Avelok', artist_display: 'Avelok', count: 7 }],
    artist_groups: [{ artist: 'Avelok', albums: [{ key: 'avelok::neo' }] }],
  };
  fixture.context.state.status = {
    scan_in_progress: false, relations_in_progress: false, covers_in_progress: false,
    inventory_mutation_revision: 12,
    ...(knownRevision === undefined ? {} : { gallery_process_revision: knownRevision }),
  };
  fixture.poll = async (galleryRevision, view = null) => {
    const first = fixture.pendingRequests.length;
    const statusRequest = fixture.context.pollStatus();
    fixture.pendingRequests[first].resolveWith({
      scan_in_progress: false, relations_in_progress: false, covers_in_progress: false,
      inventory_mutation_revision: 12, gallery_process_revision: galleryRevision,
    });
    for (let attempt = 0; attempt < 5 && fixture.pendingRequests.length === first + 1; attempt += 1) {
      await flushMicrotasks();
    }
    if (fixture.pendingRequests.length > first + 1) {
      fixture.pendingRequests[first + 1].resolveWith(view);
    }
    await statusRequest;
    await flushMicrotasks();
  };
  return fixture;
}

test('a republished gallery reloads an open tree once, with no inventory change', async () => {
  const { context, calls, poll } = galleryPublicationFixture(4);
  await poll(5, {
    artists_sidebar: [
      { artist: 'Avelok', artist_display: 'Avelok (Poland)', count: 4 },
      { artist: 'Avelok', artist_display: 'Avelok (Spain)', count: 3 },
    ],
    artist_groups: [{ artist: 'Avelok', albums: [{ key: 'avelok::neo' }] }],
    album_count: 7,
    payload_tier: 'full',
    inventory_mutation_revision: 12,
  });
  assert.deepEqual(
    Array.from(context.state.view.artists_sidebar, entry => [entry.artist_display, entry.count]),
    [['Avelok (Poland)', 4], ['Avelok (Spain)', 3]],
  );
  await poll(5);
  assert.deepEqual(calls.fetchRequests.map(request => request.url), [
    '/status', '/view-data?surface=albums', '/status',
  ]);
  assert.equal(calls.fetchRequests[1].options.headers['X-Album-Haven-View-Purpose'], 'artist-tree');
  assert.equal(Boolean(context.state.ui.pendingInventoryMutationViewRefresh), false);
});

test('a republished gallery asks for the tree alone, so the covers a run names can still be read', async () => {
  const { context, calls, pendingRequests } = galleryPublicationFixture(4);
  context.hasPendingTagEditViewMutations = () => false;
  assert.equal(context.galleryAcceptsNamedCovers(), true, 'the page is at rest');
  const statusRequest = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: false, relations_in_progress: false, covers_in_progress: false,
    inventory_mutation_revision: 12, gallery_process_revision: 5,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length === 1; attempt += 1) await flushMicrotasks();

  assert.equal(pendingRequests.length, 2, 'the republication reads once');
  assert.equal(calls.fetchRequests[1].options.headers['X-Album-Haven-View-Purpose'], 'artist-tree');
  assert.equal(Boolean(context.state.ui.pendingInventoryMutationViewRefresh), false, 'no view reload is asked for');
  assert.equal(context.galleryAcceptsNamedCovers(), true);

  pendingRequests[1].resolveWith({ artists_sidebar: [{ artist: 'Avelok', artist_display: 'Avelok (Poland)', count: 4 }] });
  await statusRequest;
  assert.deepEqual(Array.from(context.state.view.artist_groups, group => group.artist), ['Avelok'], 'the gallery is left alone');
  assert.equal(context.state.view.artists_sidebar[0].artist_display, 'Avelok (Poland)');
});

test('a republication never cancels the gallery page in flight', async () => {
  const { context, calls, poll } = galleryPublicationFixture(4);
  vm.runInContext('rootGalleryPageRequest = { controller: { abort() { globalThis.continuationAborted = true; } } };', context);
  await poll(5, { artists_sidebar: [{ artist: 'Avelok', artist_display: 'Avelok (Poland)', count: 4 }] });
  assert.equal(context.continuationAborted, undefined);
  assert.deepEqual(calls.fetchRequests.map(request => request.url), ['/status', '/view-data?surface=albums']);
  assert.equal(calls.fetchRequests[1].options.headers['X-Album-Haven-View-Purpose'], 'artist-tree');
  assert.equal(Boolean(context.state.ui.pendingInventoryMutationViewRefresh), false);
});

test('an unchanged gallery publication count, or a first one, never refetches the view', async () => {
  for (const known of [4, undefined]) {
    const { context, calls, poll } = galleryPublicationFixture(known);
    await poll(4);
    await poll(4);
    assert.deepEqual(calls.fetchRequests.map(request => request.url), ['/status', '/status'], String(known));
    assert.equal(Boolean(context.state.ui.pendingInventoryMutationViewRefresh), false);
    assert.equal(context.state.view.artists_sidebar[0].count, 7);
  }
});

function artistTreeStatus(revision) {
  return {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: revision,
  };
}

test('a library change refreshes only the artist tree on an artist page', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = (view, options = {}) => (
    `/view-data?artist=${view.selected_artist || ''}&payload_tier=${options.payloadTier || ''}`
  );
  const artistGroups = [{ artist: 'Ben', albums: [{ key: 'ben::album' }] }];
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Ben',
    artist_groups: artistGroups,
    artists_sidebar: [{ artist: 'Ben' }],
  };
  context.state.ui.appliedViewInventoryMutationRevision = 13;
  context.state.ui.appliedArtistTreeInventoryMutationRevision = 12;
  context.state.status = artistTreeStatus(12);

  const statusRequest = context.pollStatus();
  pendingRequests[0].resolveWith(artistTreeStatus(13));
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  pendingRequests[1].resolveWith({
    artists_sidebar: [{ artist: 'Ben' }, { artist: 'Beny' }],
    inventory_mutation_revision: 13,
  });
  await statusRequest;

  assert.deepEqual(calls.fetchRequests.map((request) => request.url), [
    '/status',
    '/view-data?artist=&payload_tier=sidebar',
  ]);
  assert.deepEqual(context.state.view.artists_sidebar.map((item) => item.artist), ['Ben', 'Beny']);
  assert.equal(context.state.view.selected_artist, 'Ben');
  assert.equal(context.state.view.artist_groups, artistGroups);
  assert.equal(context.state.ui.appliedArtistTreeInventoryMutationRevision, 13);
  assert.equal(calls.renderSidebar, 1);
  assert.equal(calls.renderView.length, 0);
});

test('a library change leaves a search tree to the next search response', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.view = {
    ...context.state.view,
    query: 'Ben',
    artists_sidebar: [{ artist: 'Ben' }],
  };
  context.state.ui.appliedViewInventoryMutationRevision = 13;
  context.state.ui.appliedArtistTreeInventoryMutationRevision = 12;
  context.state.status = artistTreeStatus(12);

  const statusRequest = context.pollStatus();
  pendingRequests[0].resolveWith(artistTreeStatus(13));
  await statusRequest;

  assert.deepEqual(calls.fetchRequests.map((request) => request.url), ['/status']);
  assert.equal(Boolean(context.state.ui.pendingArtistTreeRefresh), false);
});

test('pollStatus refreshes an open Album Details after applying an inventory mutation', async () => {
  const { context, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.modalReleases = [{ key: 'watcher-album' }];
  context.state.modalReleaseIndex = 0;
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 12,
  };
  let modalRefreshes = 0;
  context.refreshOpenTrackModalAfterInventoryMutation = async () => {
    modalRefreshes += 1;
  };

  const statusRequest = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 13,
  });
  for (let attempt = 0; attempt < 10 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests.length, 2);
  pendingRequests[1].resolveWith({
    artist_groups: [],
    inventory_mutation_revision: 13,
  });
  await statusRequest;

  assert.equal(modalRefreshes, 1);
});

test('fetchAndRender hands the open album reload to a caller that reports the gallery first', async () => {
  const { context, pendingRequests } = createContext();
  context.state.modalReleases = [{ key: 'saved-album' }];
  context.state.modalReleaseIndex = 0;
  context.state.ui.appliedViewInventoryMutationRevision = 12;
  let finishModalRefresh;
  context.refreshOpenTrackModalAfterInventoryMutation = () => new Promise((resolve) => {
    finishModalRefresh = resolve;
  });
  const deferredRefreshes = [];

  const render = context.fetchAndRender('/view-data?surface=albums', false, {
    deferOpenTrackModalRefresh: (refresh) => deferredRefreshes.push(refresh),
  });
  for (let attempt = 0; attempt < 10 && !pendingRequests.length; attempt += 1) {
    await flushMicrotasks();
  }
  pendingRequests[0].resolveWith({ artist_groups: [], inventory_mutation_revision: 13 });

  assert.equal(await render, true);
  assert.equal(deferredRefreshes.length, 1);
  let modalRefreshSettled = false;
  deferredRefreshes[0].then(() => { modalRefreshSettled = true; });
  await flushMicrotasks();
  assert.equal(modalRefreshSettled, false);
  finishModalRefresh();
  await deferredRefreshes[0];
  assert.equal(modalRefreshSettled, true);
});

test('pollStatus defers an inventory refresh while a tag edit owns gallery resources', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.hasPendingTagEditViewMutations = () => true;
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'optimistic-merge' }] }],
  };
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 12,
  };

  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 13,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  const requestCountBeforeSettlement = pendingRequests.length;
  if (pendingRequests[1]) {
    pendingRequests[1].resolveWith({
      artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'stale-canonical' }] }],
      album_count: 1,
    });
  }
  await statusPromise;
  await flushMicrotasks();
  assert.equal(
    requestCountBeforeSettlement,
    1,
    'the inventory revision must not start a stale gallery request during the edit',
  );

  assert.deepEqual(calls.fetchRequests.map((request) => request.url), ['/status']);
  assert.equal(context.state.ui.pendingInventoryMutationViewRefresh, true);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'optimistic-merge');
});

test('pollStatus preserves mutation-owned hydrated membership and reconciles it after settlement', async () => {
  const { context, calls, pendingRequests } = createContext();
  const albumKey = 'pending-split';
  const preview = { key: albumKey, name: 'Split', album_artist: 'Artist', preview_only: true, track_count_preview: 18, tracks: [] };
  const optimistic = { ...preview, preview_only: false, track_count_preview: 17, tracks: Array.from({ length: 17 }, (_, index) => ({ path: `track-${index + 2}` })) };
  const claim = {};
  let pending = true;
  context.Map = Map;
  context.getAlbumRequestKey = album => album?.key || '';
  context.getAlbumIdentity = context.getAlbumRequestKey;
  context.attachGalleryPlaybackContextToAlbum = album => album;
  context.getTrackModalElements = () => ({});
  context.state.gallery = { albumIndex: new Map([[albumKey, preview]]) };
  context.getIndexedAlbum = key => context.state.gallery.albumIndex.get(key);
  context.tagEditViewMutationStillOwnsResources = candidate => pending && candidate === claim;
  context.hasPendingTagEditViewMutations = () => pending;
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.view.artist_groups = [{ artist: 'Artist', albums: [optimistic] }];
  const status = { scan_in_progress: false, relations_in_progress: false, covers_in_progress: false, inventory_mutation_revision: 12 };
  context.state.status = { ...status };
  const cachePath = path.join(path.dirname(helperPath), 'track-modal-lightbox-helpers.js');
  vm.runInContext(fs.readFileSync(cachePath, 'utf8'), context, { filename: cachePath });
  context.cacheHydratedTrackModalAlbum(albumKey, optimistic, { aliases: [albumKey], tagEditMutationClaim: claim });
  context.cacheHydratedTrackModalAlbum('unclaimed', { key: 'unclaimed', tracks: [] });

  const first = context.pollStatus();
  pendingRequests[0].resolveWith({ ...status, inventory_mutation_revision: 13 });
  await first;
  assert.equal(context.getCachedHydratedTrackModalAlbum(albumKey), optimistic);
  // The pending edit's membership (17) disagrees with the card's own count (18), so the gallery
  // card keeps the server's version until the save settles (multiroot acceptance, 2026-11-14).
  assert.equal(context.getIndexedAlbum(albumKey), preview);
  assert.equal(context.getCachedHydratedTrackModalAlbum('unclaimed'), null);
  assert.equal(context.state.ui.pendingInventoryMutationViewRefresh, true);
  assert.equal(calls.fetchRequests.length, 1);

  pending = false;
  const second = context.pollStatus();
  pendingRequests[1].resolveWith({ ...status, inventory_mutation_revision: 13 });
  for (let attempt = 0; attempt < 10 && pendingRequests.length < 3; attempt += 1) await flushMicrotasks();
  assert.equal(pendingRequests.length, 3);
  const canonical = { ...optimistic, name: 'Canonical split' };
  pendingRequests[2].resolveWith({ ...context.state.view, artist_groups: [{ artist: 'Artist', albums: [canonical] }] });
  await second;
  assert.deepEqual(calls.consoleErrors.map(args => args.map(value => String(value))), []);
  assert.equal(context.state.ui.pendingInventoryMutationViewRefresh, false);
  assert.equal(context.state.view.artist_groups[0].albums[0].name, 'Canonical split');
  assert.equal(context.getCachedHydratedTrackModalAlbum(albumKey), null);
});

function watcherRefreshFixture() {
  const fixture = createContext();
  fixture.context.scheduleBrowserTimeout = () => {};
  fixture.context.hasPendingTagEditViewMutations = () => true;
  fixture.context.state.utility.loaded = true;
  fixture.context.state.status = {
    inventory_mutation_revision: 12,
    watcher_health: { state: 'healthy', problems: [] },
  };
  fixture.refreshes = [];
  fixture.context.loadProblematicFiles = async (force, options) => {
    assert.equal(options?.preserveSelectedDetail, true);
    fixture.refreshes.push(force);
    return [];
  };
  fixture.observe = async (health, inventoryRevision = 12) => {
    const requestIndex = fixture.pendingRequests.length;
    const pending = fixture.context.pollStatus();
    fixture.pendingRequests[requestIndex].resolveWith({
      inventory_mutation_revision: inventoryRevision,
      watcher_health: health,
    });
    await pending;
  };
  return fixture;
}

function watcherWarning(root = 'root-1', actions = { 'library.refresh': true }) {
  return { state: 'warning', problems: [{ root_key: root, state: 'overflow',
    detected_at: '2026-09-10T00:00:00Z', message: 'Run a full scan.', allowed_actions: actions }] };
}

test('watcher warnings arrive and clear without inventory changes or redundant utility refreshes', async () => {
  const fixture = watcherRefreshFixture();
  const warning = watcherWarning();
  await fixture.observe(warning);
  assert.deepEqual(fixture.refreshes, [true]);
  await fixture.observe(JSON.parse(JSON.stringify(warning)));
  assert.deepEqual(fixture.refreshes, [true]);
  await fixture.observe(watcherWarning('root-1', {}));
  assert.deepEqual(fixture.refreshes, [true, true], 'refresh capability changes reach the loaded list');
  await fixture.observe({ state: 'healthy', problems: [] });
  await fixture.observe({ state: 'healthy', problems: [] });
  assert.deepEqual(fixture.refreshes, [true, true, true]);
  assert.equal(fixture.calls.hydratedAlbumDetailInvalidations, 0);
  assert.equal(Boolean(fixture.context.state.ui.pendingInventoryMutationViewRefresh), false);
});

test('watcher health ordering is stable and simultaneous inventory changes refresh the utility once', async () => {
  const fixture = watcherRefreshFixture();
  const problems = [...watcherWarning('b').problems, ...watcherWarning('a').problems];
  await fixture.observe({ state: 'warning', problems }, 13);
  await fixture.observe({ state: 'warning', problems: [...problems].reverse() }, 13);
  assert.deepEqual(fixture.refreshes, [true]);
  assert.equal(fixture.calls.hydratedAlbumDetailInvalidations, 1);
});

test('an open Problematic Files list reads again only when the index revision moves', async () => {
  // FTC-UTIL-PROBLEMS-014 (run 49069242330): the refresh for a watcher addition read the index while the pass
  // that evaluates the album held it, and that pass started and ended between two polls, so a poll waiting to see
  // it run never reloaded the list. The evaluation moves the index revision; that alone reads the list again.
  const fixture = watcherRefreshFixture();
  const { utility } = fixture.context.state;
  let listedAt = 'r1';
  fixture.context.loadProblematicFiles = async () => {
    fixture.refreshes.push(true);
    utility.problematicIndexRevision = listedAt;
    return [];
  };
  const healthy = { state: 'healthy', problems: [] };
  const observe = async (indexRevision, indexBusy = false) => {
    const requestIndex = fixture.pendingRequests.length;
    const pending = fixture.context.pollStatus();
    fixture.pendingRequests[requestIndex].resolveWith({
      inventory_mutation_revision: 13,
      watcher_health: healthy,
      problematic_index_in_progress: indexBusy,
      problematic_index_revision: indexRevision,
    });
    await pending;
  };
  await observe('r1', true);
  assert.deepEqual(fixture.refreshes, [true], 'the inventory change reads the list at once');
  await observe('r1', true);
  await observe('r1', false);
  assert.deepEqual(fixture.refreshes, [true], 'a pass that evaluated nothing new does not read the list again');
  listedAt = 'r2';
  await observe('r2');
  assert.deepEqual(fixture.refreshes, [true, true], 'the evaluation that wrote the album reads the list once');
  await observe('r2');
  assert.deepEqual(fixture.refreshes, [true, true]);
});

test('watcher health changes do not load an unused utility', async () => {
  const fixture = watcherRefreshFixture();
  fixture.context.state.utility.loaded = false;
  await fixture.observe(watcherWarning());
  assert.deepEqual(fixture.refreshes, []);
});

test('an older in-flight utility response cannot swallow a watcher health change', async () => {
  const fixture = watcherRefreshFixture();
  const utility = fixture.context.state.utility;
  utility.loading = true;
  utility.loadPromise = Promise.resolve(['older summary']);
  await fixture.observe(watcherWarning());
  assert.deepEqual(fixture.refreshes, [], 'do not coalesce the new health into the older request');
  await utility.loadPromise;
  utility.loading = false;
  utility.loadPromise = null;
  await fixture.observe(watcherWarning());
  await fixture.observe(watcherWarning());
  assert.deepEqual(fixture.refreshes, [true], 'one fresh request follows the old response');
});

test('a failed health refresh remains pending even when the utility loader clears loaded state', async () => {
  const fixture = watcherRefreshFixture();
  let attempts = 0;
  fixture.context.loadProblematicFiles = async () => {
    attempts += 1;
    fixture.context.state.utility.loaded = attempts !== 1;
    return attempts === 1 ? null : [];
  };
  await fixture.observe(watcherWarning());
  assert.equal(attempts, 1);
  await fixture.observe(watcherWarning());
  assert.equal(attempts, 2);
  await fixture.observe(watcherWarning());
  assert.equal(attempts, 2);
});

test('the first watcher health observation is a baseline, not a change that reloads Problematic Files', async () => {
  // FTC-UTIL-PROBLEMS-009: Settings opened right after page load; the first status poll landed during
  // the utility's own load and forced a second complete summary 140 ms after it.
  const fixture = watcherRefreshFixture();
  fixture.context.state.status = {};
  const utility = fixture.context.state.utility;
  utility.loaded = false;
  utility.loading = true;
  utility.loadPromise = Promise.resolve(['summary from the page load']);
  await fixture.observe({ state: 'healthy', problems: [] });
  utility.loading = false;
  utility.loaded = true;
  utility.loadPromise = null;
  await fixture.observe({ state: 'healthy', problems: [] });
  assert.deepEqual(fixture.refreshes, [], 'the page load already reflects the first observed health');
  await fixture.observe(watcherWarning());
  assert.deepEqual(fixture.refreshes, [true], 'a later real health change still refreshes the loaded list');
});

test('pollStatus treats the first inventory revision observation as a baseline', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }],
  };

  const statusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    inventory_mutation_revision: 13,
  });
  await statusPromise;
  await flushMicrotasks();

  assert.deepEqual(calls.fetchRequests.map((request) => request.url), ['/status']);
});

test('pollStatus does not launch the awaited root refresh while a sidebar selection is pending', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.awaitingInitialDataRefresh = true;
  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;
  context.state.ui.pendingSidebarSelectedArtist = 'A.C.T';

  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/status');
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await statusPromise;
  await flushMicrotasks();

  assert.equal(context.state.awaitingInitialDataRefresh, true);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, true);
  assert.deepEqual(calls.fetchRequests.map((request) => request.url), ['/status']);
});

test('pollStatus refreshes a selected artist after pending sidebar navigation settles', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.awaitingInitialDataRefresh = true;
  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;
  context.state.ui.pendingSidebarSelectedArtist = 'A.C.T';
  context.buildApiUrl = (view) => `/view-data?artist=${encodeURIComponent(String(view?.selected_artist || ''))}`;
  context.applyViewPayload = (payload) => {
    calls.applyViewPayload.push(payload);
    context.state.view = {
      ...context.state.view,
      ...payload,
    };
    context.state.ui.pendingSidebarSelectedArtist = '';
    context.state.ui.pendingSidebarAllArtistsActive = false;
  };

  const sidebarPromise = context.fetchAndRender('/view-data?artist=A.C.T', true);
  assert.equal(pendingRequests.length, 1);

  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 2);
  pendingRequests[1].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await statusPromise;
  await flushMicrotasks();

  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, true);
  assert.equal(pendingRequests.length, 2);

  pendingRequests[0].resolveWith({
    selected_artist: 'A.C.T',
    artist_groups: [{ artist: 'A.C.T', albums: [{ key: 'stale-pre-commit' }] }],
    album_count: 1,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(pendingRequests.length, 3);
  assert.equal(pendingRequests[2].url, '/view-data?artist=A.C.T');
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  pendingRequests[2].resolveWith({
    selected_artist: 'A.C.T',
    artist_groups: [{
      artist: 'A.C.T',
      albums: [{ key: 'stale-pre-commit' }, { key: 'durable-post-scan' }],
    }],
    album_count: 2,
  });
  await sidebarPromise;
  for (let attempt = 0; attempt < 5 && context.state.view.album_count !== 2; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(context.state.view.album_count, 2);
  assert.deepEqual(calls.fetchRequests.map((request) => request.url), [
    '/view-data?artist=A.C.T',
    '/status',
    '/view-data?artist=A.C.T',
  ]);
});

test('scan completion reissues against the current family filter when the first refresh loses revision ownership', async () => {
  const { context, pendingRequests } = createArtistFamilyOwnershipContext();
  const backgroundRefreshOptions = [];
  const fetchAndRender = context.fetchAndRender;
  context.fetchAndRender = (url, pushHistory, options) => {
    backgroundRefreshOptions.push(options);
    return fetchAndRender(url, pushHistory, options);
  };
  seedMorseArtistFamily(context);
  context.buildApiUrl = (view) => {
    const relatedArtist = Array.isArray(view?.related_filter_artists)
      ? String(view.related_filter_artists[0] || '')
      : '';
    return `/view-data?artist=Morse%20Portnoy%20George${relatedArtist ? `&related_artist=${encodeURIComponent(relatedArtist)}` : ''}`;
  };
  context.state.ui.pendingScanCompletionViewRefresh = true;

  const refreshPromise = context.dispatchPendingScanCompletionViewRefresh();
  assert.equal(pendingRequests[0].url, '/view-data?artist=Morse%20Portnoy%20George');

  context.applyLocalRelatedFilterState(['Neal Morse']);
  pendingRequests[0].resolveWith({
    selected_artist: 'Morse Portnoy George',
    related_filter_artists: [],
    artist_groups: [{ artist: 'Morse Portnoy George', albums: [] }],
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(
    pendingRequests[1].url,
    '/view-data?artist=Morse%20Portnoy%20George&related_artist=Neal%20Morse',
  );
  pendingRequests[1].resolveWith({
    selected_artist: 'Morse Portnoy George',
    related_artists: ['Neal Morse'],
    related_filter_artists: ['Neal Morse'],
    primary_filter_active: false,
    primary_artist_groups: [],
    family_artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] }],
    artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] }],
    artist_count: 1,
    album_count: 1,
  });

  assert.equal(await refreshPromise, true);
  assert.equal(backgroundRefreshOptions.at(-1).preserveMountedGalleryChildren, true);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryCount, 0);
  assert.deepEqual(Array.from(context.state.view.related_filter_artists), ['Neal Morse']);
  assert.deepEqual(
    Array.from(context.state.view.artist_groups, (group) => group.artist),
    ['Neal Morse'],
  );
});

test('cover completion reissues against the current family filter when a local click supersedes its first refresh', async () => {
  const { context, pendingRequests } = createArtistFamilyOwnershipContext();
  seedMorseArtistFamily(context);
  context.scheduleBrowserTimeout = () => 0;
  context.buildApiUrl = (view) => {
    const relatedArtist = Array.isArray(view?.related_filter_artists)
      ? String(view.related_filter_artists[0] || '')
      : '';
    return `/view-data?artist=Morse%20Portnoy%20George${relatedArtist ? `&related_artist=${encodeURIComponent(relatedArtist)}` : ''}`;
  };
  context.state.wasPollingBusy = false;
  context.state.wasCoverPollingBusy = true;

  const pollPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests[1].url, '/view-data?artist=Morse%20Portnoy%20George');

  context.applyLocalRelatedFilterState(['Neal Morse']);
  pendingRequests[1].resolveWith({
    selected_artist: 'Morse Portnoy George',
    related_filter_artists: [],
    artist_groups: [{ artist: 'Morse Portnoy George', albums: [] }],
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(
    pendingRequests[2].url,
    '/view-data?artist=Morse%20Portnoy%20George&related_artist=Neal%20Morse',
  );
  pendingRequests[2].resolveWith({
    selected_artist: 'Morse Portnoy George',
    related_artists: ['Neal Morse'],
    related_filter_artists: ['Neal Morse'],
    primary_filter_active: false,
    primary_artist_groups: [],
    family_artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] }],
    artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] }],
    artist_count: 1,
    album_count: 1,
  });

  await pollPromise;
  assert.deepEqual(Array.from(context.state.view.related_filter_artists), ['Neal Morse']);
  assert.deepEqual(
    Array.from(context.state.view.artist_groups, (group) => group.artist),
    ['Neal Morse'],
  );
});

test('cover reconciliation remains pending after ownership retries exhaust and recovers on its bounded timer', async () => {
  const { context, pendingRequests } = createArtistFamilyOwnershipContext();
  const scheduledTimeouts = [];
  seedMorseArtistFamily(context);
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.buildApiUrl = (view) => {
    const relatedArtist = Array.isArray(view?.related_filter_artists)
      ? String(view.related_filter_artists[0] || '')
      : '';
    return `/view-data?artist=Morse%20Portnoy%20George${relatedArtist ? `&related_artist=${encodeURIComponent(relatedArtist)}` : ''}`;
  };
  context.state.ui.pendingCoverCompletionViewRefresh = true;

  const dispatchPromise = context.dispatchPendingCoverCompletionViewRefresh();
  const successiveFilters = [['Neal Morse'], [], ['Neal Morse']];
  for (let index = 0; index < successiveFilters.length; index += 1) {
    context.applyLocalRelatedFilterState(successiveFilters[index]);
    pendingRequests[index].resolveWith({
      selected_artist: 'Morse Portnoy George',
      related_filter_artists: [],
      artist_groups: [{ artist: 'Morse Portnoy George', albums: [] }],
    });
    if (index < successiveFilters.length - 1) {
      for (let attempt = 0; attempt < 5 && pendingRequests.length < index + 2; attempt += 1) {
        await flushMicrotasks();
      }
    }
  }

  assert.equal(await dispatchPromise, true);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefresh, true);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryScheduled, true);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryCount, 1);
  assert.deepEqual(scheduledTimeouts.map((entry) => entry.delayMs), [1000]);

  const retryPromise = scheduledTimeouts[0].callback();
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 4; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(
    pendingRequests[3].url,
    '/view-data?artist=Morse%20Portnoy%20George&related_artist=Neal%20Morse',
  );
  pendingRequests[3].resolveWith({
    selected_artist: 'Morse Portnoy George',
    related_artists: ['Neal Morse'],
    related_filter_artists: ['Neal Morse'],
    primary_filter_active: false,
    primary_artist_groups: [],
    family_artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] }],
    artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] }],
    artist_count: 1,
    album_count: 1,
  });
  await retryPromise;

  assert.equal(context.state.ui.pendingCoverCompletionViewRefresh, false);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryScheduled, false);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryCount, 0);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryExhausted, false);
});

test('cover reconciliation reports one terminal error after its bounded retry schedule exhausts', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.buildApiUrl = () => '/view-data?artist=A.C.T';
  context.state.view.selected_artist = 'A.C.T';
  context.state.ui.pendingCoverCompletionViewRefresh = true;

  const firstAttempt = context.dispatchPendingCoverCompletionViewRefresh();
  pendingRequests[0].rejectWith(new Error('cover reconcile failure 1'));
  await firstAttempt;

  const firstRetry = scheduledTimeouts[0].callback();
  pendingRequests[1].rejectWith(new Error('cover reconcile failure 2'));
  await firstRetry;

  const secondRetry = scheduledTimeouts[1].callback();
  pendingRequests[2].rejectWith(new Error('cover reconcile failure 3'));
  await secondRetry;

  assert.deepEqual(scheduledTimeouts.map((entry) => entry.delayMs), [1000, 3000]);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefresh, true);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryCount, 2);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryExhausted, true);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryScheduled, false);
  assert.equal(calls.consoleErrors.length, 1);
  assert.match(String(calls.consoleErrors[0][0]), /Failed to reconcile the gallery after cover completion/);
  assert.deepEqual(calls.showToast, [{
    message: 'Unable to refresh the gallery after album covers updated.',
    level: 'error',
    durationMs: 3200,
  }]);
});

test('an older scan dispatcher failure cannot schedule a retry after a newer completion reconciles', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.ui.pendingScanCompletionViewRefresh = true;
  context.state.ui.pendingScanCompletionViewRefreshRetryToken = 10;

  const olderDispatch = context.dispatchPendingScanCompletionViewRefresh();
  assert.equal(pendingRequests[0].url, '/view-data?surface=albums');

  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;
  const newerCompletionPoll = context.pollStatus();
  pendingRequests[1].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await newerCompletionPoll;
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryToken, 11);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, true);

  pendingRequests[0].rejectWith(new Error('older scan dispatcher failed'));
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests[2].url, '/view-data?surface=albums');
  pendingRequests[2].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'newer-scan-result' }] }],
    album_count: 1,
  });
  await olderDispatch;

  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryCount, 0);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryExhausted, false);
  assert.equal(scheduledTimeouts.some((entry) => entry.delayMs === 1000), false);
  assert.equal(calls.consoleErrors.length, 0);
  assert.equal(calls.showToast.filter((entry) => entry.level === 'error').length, 0);
});

test('an older cover dispatcher failure cannot schedule a retry after a newer completion reconciles', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.buildApiUrl = () => '/view-data?artist=A.C.T';
  context.state.view.selected_artist = 'A.C.T';
  context.state.ui.pendingCoverCompletionViewRefresh = true;
  context.state.ui.pendingCoverCompletionViewRefreshRetryToken = 20;

  const olderDispatch = context.dispatchPendingCoverCompletionViewRefresh();
  assert.equal(pendingRequests[0].url, '/view-data?artist=A.C.T');

  context.state.wasPollingBusy = false;
  context.state.wasCoverPollingBusy = true;
  const newerCompletionPoll = context.pollStatus();
  pendingRequests[1].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await newerCompletionPoll;
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryToken, 21);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefresh, true);

  pendingRequests[0].rejectWith(new Error('older cover dispatcher failed'));
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests[2].url, '/view-data?artist=A.C.T');
  pendingRequests[2].resolveWith({
    selected_artist: 'A.C.T',
    artist_groups: [{ artist: 'A.C.T', albums: [{ key: 'newer-cover-result' }] }],
    album_count: 1,
  });
  await olderDispatch;

  assert.equal(context.state.ui.pendingCoverCompletionViewRefresh, false);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryCount, 0);
  assert.equal(context.state.ui.pendingCoverCompletionViewRefreshRetryExhausted, false);
  assert.equal(scheduledTimeouts.some((entry) => entry.delayMs === 1000), false);
  assert.equal(calls.consoleErrors.length, 0);
  assert.equal(calls.showToast.filter((entry) => entry.level === 'error').length, 0);
});

test('deferred scan completion refresh handles rejection and retries without losing the signal', async () => {
  const { context, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.state.awaitingInitialDataRefresh = true;
  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;
  context.state.ui.pendingSidebarSelectedArtist = 'A.C.T';
  context.buildApiUrl = (view) => `/view-data?artist=${encodeURIComponent(String(view?.selected_artist || ''))}`;
  context.applyViewPayload = (payload) => {
    context.state.view = {
      ...context.state.view,
      ...payload,
    };
    context.state.ui.pendingSidebarSelectedArtist = '';
    context.state.ui.pendingSidebarAllArtistsActive = false;
  };

  const sidebarPromise = context.fetchAndRender('/view-data?artist=A.C.T', true);
  const statusPromise = context.pollStatus();
  pendingRequests[1].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await statusPromise;

  pendingRequests[0].resolveWith({
    selected_artist: 'A.C.T',
    artist_groups: [{ artist: 'A.C.T', albums: [{ key: 'stale-pre-commit' }] }],
    album_count: 1,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests[2].url, '/view-data?artist=A.C.T');
  pendingRequests[2].rejectWith(new Error('temporary refresh failure'));

  await assert.doesNotReject(sidebarPromise);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, true);
  const retry = scheduledTimeouts.find((entry) => entry.delayMs === 1000);
  assert.ok(retry);

  const unrelatedPromise = context.fetchAndRender('/view-data?artist=A.C.T&unrelated=1', false);
  assert.equal(pendingRequests.length, 4);
  pendingRequests[3].resolveWith({
    selected_artist: 'A.C.T',
    artist_groups: [{ artist: 'A.C.T', albums: [{ key: 'unrelated-stale-view' }] }],
    album_count: 1,
  });
  await unrelatedPromise;
  assert.equal(pendingRequests.length, 4);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryScheduled, true);

  const retryPromise = retry.callback();
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 5; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests[4].url, '/view-data?artist=A.C.T');
  pendingRequests[4].resolveWith({
    selected_artist: 'A.C.T',
    artist_groups: [{ artist: 'A.C.T', albums: [{ key: 'durable-post-scan' }] }],
    album_count: 1,
  });
  await retryPromise;

  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryCount, 0);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryExhausted, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryScheduled, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryTimerId, 0);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'durable-post-scan');
});

test('deferred scan completion refresh stops after its retry cap and reports one error', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.state.ui.pendingScanCompletionViewRefresh = true;
  context.buildApiUrl = () => '/view-data?surface=albums';

  const firstAttempt = context.dispatchPendingScanCompletionViewRefresh();
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].rejectWith(new Error('refresh failure 1'));
  await assert.doesNotReject(firstAttempt);

  const firstRetry = scheduledTimeouts[0].callback();
  assert.equal(pendingRequests.length, 2);
  pendingRequests[1].rejectWith(new Error('refresh failure 2'));
  await assert.doesNotReject(firstRetry);

  const secondRetry = scheduledTimeouts[1].callback();
  assert.equal(pendingRequests.length, 3);
  pendingRequests[2].rejectWith(new Error('refresh failure 3'));
  await assert.doesNotReject(secondRetry);
  await flushMicrotasks();

  assert.deepEqual(scheduledTimeouts.map((entry) => entry.delayMs), [1000, 3000]);
  assert.equal(pendingRequests.length, 3);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, true);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryCount, 2);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryExhausted, true);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryScheduled, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryTimerId, 0);
  assert.equal(calls.consoleErrors.length, 1);
  assert.match(String(calls.consoleErrors[0][0]), /Failed to refresh the gallery/);
  assert.deepEqual(calls.showToast, [{
    message: 'Unable to refresh the gallery after the library scan.',
    level: 'error',
    durationMs: 3200,
  }]);

  const exhaustedAttempt = await context.dispatchPendingScanCompletionViewRefresh();
  assert.equal(exhaustedAttempt, false);
  assert.equal(pendingRequests.length, 3);
  assert.equal(scheduledTimeouts.length, 2);
  assert.equal(calls.consoleErrors.length, 1);
  assert.equal(calls.showToast.length, 1);
});

test('a future scan cancels a live retry and its stale callback cannot dispatch', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.ui.pendingScanCompletionViewRefresh = true;

  const failedRefresh = context.dispatchPendingScanCompletionViewRefresh();
  pendingRequests[0].rejectWith(new Error('first scan refresh failed'));
  await failedRefresh;
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryScheduled, true);
  const staleRetry = scheduledTimeouts[0];

  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;
  const futureScanStatus = context.pollStatus();
  pendingRequests[1].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }

  assert.deepEqual(calls.clearedTimeouts, [1]);
  const staleResult = await staleRetry.callback();
  assert.equal(staleResult, false);
  assert.equal(pendingRequests.length, 3);
  pendingRequests[2].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'future-scan-result' }] }],
    album_count: 1,
  });
  await futureScanStatus;

  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'future-scan-result');
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryScheduled, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryCount, 0);
});

test('retry timer waits for an unrelated active request to settle without aborting it', async () => {
  const { context, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.ui.pendingScanCompletionViewRefresh = true;

  const failedRefresh = context.dispatchPendingScanCompletionViewRefresh();
  pendingRequests[0].rejectWith(new Error('initial refresh failure'));
  await failedRefresh;
  const retry = scheduledTimeouts[0];

  const unrelatedRequest = context.fetchAndRender('/view-data?artist=Unrelated', true);
  assert.equal(pendingRequests.length, 2);
  const retryResult = await retry.callback();
  assert.equal(retryResult, false);
  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].options.signal.aborted, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, true);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryScheduled, false);

  pendingRequests[1].resolveWith({
    selected_artist: 'Unrelated',
    artist_groups: [{ artist: 'Unrelated', albums: [{ key: 'unrelated-result' }] }],
    album_count: 1,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests.length, 3);
  assert.equal(pendingRequests[2].url, '/view-data?surface=albums');
  pendingRequests[2].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'post-scan-result' }] }],
    album_count: 1,
  });
  await unrelatedRequest;

  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'post-scan-result');
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryCount, 0);
});

test('failed recovery refresh stays bounded and later idle polls do not restart it', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;

  const transitionPoll = context.pollStatus();
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  pendingRequests[1].rejectWith(new Error('recovery refresh failure 1'));
  await transitionPoll;
  assert.equal(context.state.wasPollingBusy, false);
  assert.equal(scheduledTimeouts[0].delayMs, 1000);

  const repeatedIdlePoll = context.pollStatus();
  pendingRequests[2].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await repeatedIdlePoll;
  assert.equal(pendingRequests.length, 3);

  const firstRetry = scheduledTimeouts[0].callback();
  assert.equal(pendingRequests.length, 4);
  pendingRequests[3].rejectWith(new Error('recovery refresh failure 2'));
  await firstRetry;
  const secondRetry = scheduledTimeouts[scheduledTimeouts.length - 1];
  assert.equal(secondRetry.delayMs, 3000);
  const secondRetryPromise = secondRetry.callback();
  assert.equal(pendingRequests.length, 5);
  pendingRequests[4].rejectWith(new Error('recovery refresh failure 3'));
  await secondRetryPromise;

  const idleAfterExhaustion = context.pollStatus();
  pendingRequests[5].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  await idleAfterExhaustion;

  assert.equal(pendingRequests.length, 6);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryExhausted, true);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, true);
  assert.equal(calls.consoleErrors.length, 1);
  assert.equal(calls.showToast.filter((entry) => entry.level === 'error').length, 1);
});

test('a later scan completion recovers an exhausted deferred gallery refresh', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;
  context.state.ui.pendingScanCompletionViewRefresh = true;
  context.state.ui.pendingScanCompletionViewRefreshRetryCount = 2;
  context.state.ui.pendingScanCompletionViewRefreshRetryExhausted = true;
  context.state.ui.pendingScanCompletionViewRefreshRetryScheduled = false;
  context.state.ui.pendingScanCompletionViewRefreshRetryToken = 7;

  const statusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests[1].url, '/view-data?surface=albums');
  pendingRequests[1].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'durable-after-later-scan' }] }],
    album_count: 1,
  });
  await statusPromise;

  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryCount, 0);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryExhausted, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryScheduled, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryToken, 8);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'durable-after-later-scan');
  assert.equal(calls.consoleErrors.length, 0);
  assert.equal(scheduledTimeouts.filter((entry) => entry.delayMs === 1000).length, 0);
});

test('pollStatus replaces queued startup hydration with the current view after scan completion', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.awaitingInitialDataRefresh = true;
  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;
  context.state.ui.pendingStartupHydrationFollowup = {
    endpoint: '/view-data?surface=albums&omit_sidebar=1',
    options: {
      startupRefresh: true,
      startupHydrationTier: 'full',
    },
  };

  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/status');
  pendingRequests[0].resolveWith({
    covers_in_progress: false,
    scan_in_progress: false,
    relations_in_progress: false,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(pendingRequests.length, 2);
  assert.equal(pendingRequests[1].url, '/view-data?surface=albums');
  pendingRequests[1].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'spell-blanket' }] }],
    album_count: 1,
  });
  await statusPromise;
  await flushMicrotasks();

  assert.equal(context.state.awaitingInitialDataRefresh, false);
  assert.equal(context.state.ui.pendingStartupHydrationFollowup, null);
  assert.equal(context.state.view.album_count, 1);
  assert.deepEqual(calls.fetchRequests.map((request) => request.url), [
    '/status',
    '/view-data?surface=albums',
  ]);
});

test('renderView preserves the local draft query instead of overwriting it from the committed view', () => {
  const { context, runtimeRenderView, searchInput } = createContext();
  context.state.view.query = 'Broadcast';
  context.state.ui.searchDraftQuery = 'Broad';

  runtimeRenderView();

  assert.equal(searchInput.value, 'Broad');
});

test('renderView preserves gallery display and scale through search form hidden inputs', () => {
  const { context, runtimeRenderView, hiddenInputs } = createContext();
  context.state.view = {
    ...context.state.view,
    selected_artist: 'Broadcast',
    gallery_scope: 'all',
    visible_library_categories: ['main_library', 'new_arrivals'],
    gallery_display_mode: 'covers',
    gallery_scale_percent: 135,
  };

  runtimeRenderView();

  assert.deepEqual(
    hiddenInputs.map((input) => [input.name, input.value]),
    [
      ['artist', 'Broadcast'],
      ['gallery_scope', 'all'],
      ['gallery_display', 'covers'],
      ['gallery_scale_percent', '135'],
      ['category', 'main_library'],
      ['category', 'new_arrivals'],
    ],
  );
});

test('triggerLibraryRefresh still posts a full rescan when the indicator class is stale busy but state is idle', async () => {
  const { context, calls, pendingRequests, scanIndicator } = createContext();
  scanIndicator.classList.add('is-busy');
  scanIndicator.classList.remove('is-done');
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  };
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return delayMs;
  };

  const refreshPromise = context.triggerLibraryRefresh(true);
  assert.equal(pendingRequests.length, 1);
  assert.equal(calls.fetchRequests[0].url, '/refresh-api');
  assert.equal(calls.fetchRequests[0].options.method, 'POST');

  pendingRequests[0].resolveWith({ ok: true, full_rescan: true });
  await refreshPromise;
  await flushMicrotasks();

  assert.equal(context.state.ui.forceScanPageVisible, false);
  assert.deepEqual(calls.renderLibraryLoader, []);
  assert.deepEqual(calls.showToast, [
    { message: 'Library scan started.', level: 'success', durationMs: 2200 },
  ]);
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(scheduledTimeouts[0].delayMs, 250);
});

test('triggerLibraryRefresh still posts a full rescan while view data is busy', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.state.busy = true;
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  };
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return delayMs;
  };

  const refreshPromise = context.triggerLibraryRefresh(true);

  assert.equal(pendingRequests.length, 1);
  assert.equal(calls.fetchRequests[0].url, '/refresh-api');
  assert.equal(calls.fetchRequests[0].options.method, 'POST');

  pendingRequests[0].resolveWith({ ok: true, full_rescan: true });
  await refreshPromise;
  await flushMicrotasks();

  assert.deepEqual(calls.renderLibraryLoader, []);
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(scheduledTimeouts[0].delayMs, 250);
});

test('triggerLibraryRefresh posts an incremental refresh while view data is busy', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.state.busy = true;
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  };
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return delayMs;
  };

  const refreshPromise = context.triggerLibraryRefresh(false);

  assert.equal(pendingRequests.length, 1);
  assert.equal(calls.fetchRequests[0].url, '/refresh-api');
  assert.equal(calls.fetchRequests[0].options.method, 'POST');
  assert.deepEqual(JSON.parse(calls.fetchRequests[0].options.body), { full_rescan: false });
  assert.equal(context.state.ui.forceScanPageVisible, false);

  pendingRequests[0].resolveWith({ ok: true, full_rescan: false });
  await refreshPromise;
  await flushMicrotasks();

  assert.deepEqual(calls.renderLibraryLoader, []);
  assert.deepEqual(calls.showToast, [
    { message: 'Library scan started.', level: 'success', durationMs: 2200 },
  ]);
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(scheduledTimeouts[0].delayMs, 250);
});

for (const fullRescan of [false, true]) {
  test(`triggerLibraryRefresh does not auto-open Scan Page for ${fullRescan ? 'full' : 'incremental'} scan`, async () => {
    const { context, pendingRequests } = createContext();
    context.state.status = {
      scan_in_progress: false,
      relations_in_progress: false,
      covers_in_progress: false,
    };

    const refreshPromise = context.triggerLibraryRefresh(fullRescan);
    assert.equal(pendingRequests.length, 1);
    pendingRequests[0].resolveWith({ ok: true, full_rescan: fullRescan });
    await refreshPromise;
    await flushMicrotasks();

    assert.equal(context.state.ui.forceScanPageVisible, false);
  });
}

test('triggerLibraryRefresh reports an already-running scan without posting another request', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.state.status = {
    scan_in_progress: true,
    relations_in_progress: false,
    covers_in_progress: false,
  };

  await context.triggerLibraryRefresh(false);

  assert.equal(pendingRequests.length, 0);
  assert.deepEqual(calls.fetchRequests, []);
  assert.deepEqual(calls.showToast, [{
    message: 'Library scan is already running.',
    level: 'info',
    durationMs: 2200,
  }]);
});

for (const [busyField, label] of [
  ['scan_in_progress', 'scan'],
  ['relations_in_progress', 'relation'],
  ['covers_in_progress', 'cover'],
]) {
  test(`triggerLibraryRefresh keeps a busy ${label} indicator left-click inert`, async () => {
    const { context, calls, pendingRequests } = createContext();
    context.state.status = {
      scan_in_progress: false,
      relations_in_progress: false,
      covers_in_progress: false,
      [busyField]: true,
    };

    const refreshPromise = context.triggerLibraryRefresh(false);
    const requestCount = pendingRequests.length;
    if (pendingRequests[0]) {
      pendingRequests[0].resolveWith({ ok: true, full_rescan: false });
    }
    const result = await refreshPromise;

    assert.equal(result, false);
    assert.equal(requestCount, 0);
    assert.deepEqual(calls.fetchRequests, []);
  });
}

test('openScanPage visually clears search, selection, and family context while retaining it for Back', () => {
  const { context, calls, searchInput } = createContext();
  const originalView = {
    ...context.state.view,
    query: 'Neal',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::sola-scriptura' }],
    }],
    family_artist_groups: [{
      artist: 'The Neal Morse Band',
      albums: [{ key: 'the-neal-morse-band::innocence-and-danger' }],
    }],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::sola-scriptura' }],
    }],
    related_filter_artists: ['The Neal Morse Band'],
    primary_filter_active: true,
  };
  context.state.view = JSON.parse(JSON.stringify(originalView));
  context.state.status = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  };
  context.state.ui.searchDraftQuery = 'Neal';
  searchInput.value = 'Neal';

  context.openScanPage();

  assert.equal(context.state.ui.forceScanPageVisible, true);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view)), originalView);
  assert.ok(context.state.ui.scanPageReturnContext);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.ui.scanPageReturnContext.view)),
    originalView,
  );
  assert.equal(context.state.ui.scanPageReturnContext.searchDraftQuery, 'Neal');
  assert.equal(searchInput.value, '');
  assert.equal(calls.renderLibraryLoader.length, 1);
  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.renderLibraryLoaderOptions)),
    [{ scanPageVisible: true }],
  );

  assert.equal(typeof context.closeScanPage, 'function');
  context.closeScanPage();

  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view)), originalView);
  assert.equal(context.state.ui.searchDraftQuery, 'Neal');
  assert.equal(searchInput.value, 'Neal');
  assert.equal(context.state.ui.forceScanPageVisible, false);
  assert.equal(context.state.ui.scanPageReturnContext ?? null, null);
});

test('Scan Page suspends hidden gallery cover work until the user leaves it', () => {
  const { context } = createContext();
  const coverLoadCalls = [];
  context.virtualGrid = {
    suspendSelectedArtistCoverLoadsForUserAction() {
      coverLoadCalls.push(['suspend']);
      return 41;
    },
    resumeSelectedArtistCoverLoadsAfterUserAction(token) {
      coverLoadCalls.push(['resume', token]);
      return true;
    },
  };

  context.openScanPage();

  assert.equal(context.state.ui.scanPageCoverLoadSuspensionToken, 41);
  assert.deepEqual(coverLoadCalls, [['suspend']]);

  context.closeScanPage();

  assert.equal(context.state.ui.scanPageCoverLoadSuspensionToken, 0);
  assert.deepEqual(coverLoadCalls, [['suspend'], ['resume', 41]]);
});

test('Scan Page navigation keeps hidden cover work suspended until the replacement view settles', async () => {
  const { context, pendingRequests } = createContext();
  const coverLoadCalls = [];
  context.virtualGrid = {
    suspendSelectedArtistCoverLoadsForUserAction() {
      coverLoadCalls.push(['suspend']);
      return 41;
    },
    resumeSelectedArtistCoverLoadsAfterUserAction(token) {
      coverLoadCalls.push(['resume', token]);
      return true;
    },
  };

  context.openScanPage();
  context.abandonScanPageForNavigation({ clearSelection: true });

  assert.deepEqual(coverLoadCalls, [['suspend']]);
  const replacement = context.fetchAndRender('/view-data?q=Replacement', false);
  assert.deepEqual(coverLoadCalls, [['suspend']]);
  pendingRequests[0].resolveWith({
    query: 'Replacement',
    artist_groups: [],
    album_count: 0,
  });

  assert.equal(await replacement, true);
  assert.equal(context.state.ui.scanPageCoverLoadSuspensionToken, 0);
  assert.deepEqual(coverLoadCalls, [['suspend'], ['resume', 41]]);
});

test('Scan Page cached sidebar navigation resumes hidden cover work after its optimistic replacement renders', () => {
  const { context, calls } = createContext();
  const coverLoadCalls = [];
  context.state.gallery = {
    menuOpen: false,
    mainState: {},
    sidebarArtistsOverride: null,
    sidebarShowAllArtistsOverride: true,
  };
  context.state.view = {
    ...context.state.view,
    query: '',
    selected_artist: 'Neal Morse',
    all_artists_active: false,
    artists_sidebar: [
      { artist: 'Neal Morse', count: 1 },
      { artist: 'The Neal Morse Band', count: 1 },
    ],
    related_artists: ['The Neal Morse Band'],
    related_filter_artists: [],
    primary_filter_active: false,
    primary_artist_groups: [{ artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] }],
    family_artist_groups: [{ artist: 'The Neal Morse Band', albums: [{ key: 'innocence-and-danger' }] }],
    artist_groups: [
      { artist: 'Neal Morse', albums: [{ key: 'sola-scriptura' }] },
      { artist: 'The Neal Morse Band', albums: [{ key: 'innocence-and-danger' }] },
    ],
  };
  context.virtualGrid = {
    suspendSelectedArtistCoverLoadsForUserAction() {
      coverLoadCalls.push('suspend');
      return 41;
    },
    resumeSelectedArtistCoverLoadsAfterUserAction(token) {
      coverLoadCalls.push(`resume:${token}`);
      return true;
    },
  };
  context.hideVersionContextMenu = () => {};
  context.closeArtistsDrawer = () => {};
  context.clearPendingSelectedArtistReconcile = () => {};
  context.clearPendingGallerySearchCommit = () => {};
  context.updateGallerySearchDraftQuery = (query) => {
    context.state.ui.searchDraftQuery = query;
  };
  context.closeRecentSearchPopover = () => {};
  context.releaseAlbumDetailPrewarmSearchSuspension = () => {};
  context.releasePendingSearchWaveformPeakLoadSuspension = () => {};
  context.resetGalleryMainStateForPrimaryArtist = (mainState) => mainState;
  context.deepCloneJson = (value) => JSON.parse(JSON.stringify(value));
  context.resolveSidebarArtists = (view, override) => override || view.artists_sidebar || [];
  context.renderView = (options) => {
    calls.renderView.push(options);
    coverLoadCalls.push('render');
  };
  vm.runInContext(galleryEventHandlersSource, context, { filename: galleryEventHandlersPath });

  context.openScanPage();
  coverLoadCalls.length = 0;
  const sidebarArtistLink = {
    getAttribute(name) {
      return name === 'data-sidebar-artist' ? 'The Neal Morse Band' : '';
    },
    closest() {
      return null;
    },
    classList: { add() {} },
    setAttribute() {},
  };
  const handled = context.handleSidebarArtistSelectionClick({
    preventDefault() {},
    target: {
      closest(selector) {
        return selector === '[data-sidebar-artist]' ? sidebarArtistLink : null;
      },
    },
  });

  assert.equal(handled, true);
  assert.equal(calls.fetchRequests.length, 0);
  assert.equal(context.state.ui.scanPageCoverLoadSuspensionToken, 0);
  assert.deepEqual(coverLoadCalls, ['render', 'resume:41']);
});

test('abandonScanPageForNavigation discards Back restoration and neutralizes selection state before navigation', () => {
  const { context, calls, searchInput } = createContext();
  const aborts = [];
  const historyReplacements = [];
  context.window = {
    location: {
      href: 'http://localhost/?surface=home&q=Navigation',
    },
    history: {
      state: { source: 'navigation' },
      replaceState(...args) {
        historyReplacements.push(args);
      },
    },
  };
  context.state.view = {
    ...context.state.view,
    query: 'Navigation',
    selected_artist: 'Stale Artist',
    all_artists_active: true,
    related_filter_artists: ['Stale Relative'],
    primary_filter_active: true,
    related_artists: ['Stale Relative'],
    primary_artist_groups: [{
      artist: 'Stale Artist',
      albums: [{ key: 'stale-primary' }],
    }],
    family_artist_groups: [{
      artist: 'Stale Relative',
      albums: [{ key: 'stale-family' }],
    }],
    navigation_marker: 'current-view',
  };
  context.state.ui.scanPageReturnContext = {
    view: {
      query: 'Saved query',
      selected_artist: 'Saved Artist',
      navigation_marker: 'saved-view',
    },
    searchDraftQuery: 'Saved draft',
    url: 'http://localhost/?surface=albums&q=Saved+query&artist=Saved+Artist',
  };
  context.state.ui.forceScanPageVisible = true;
  context.state.ui.searchDraftQuery = 'Navigation draft';
  context.state.ui.viewStateRevision = 7;
  context.state.ui.activeViewRequestController = {
    abort() {
      aborts.push('abort');
    },
  };
  searchInput.value = 'Navigation draft';

  context.abandonScanPageForNavigation({ clearSelection: true });

  assert.equal(context.state.ui.scanPageReturnContext, null);
  assert.equal(context.state.ui.forceScanPageVisible, false);
  assert.equal(context.state.ui.viewStateRevision, 8);
  assert.deepEqual(aborts, ['abort']);
  assert.equal(context.state.ui.searchDraftQuery, 'Navigation draft');
  assert.equal(searchInput.value, 'Navigation draft');
  assert.equal(context.window.location.href, 'http://localhost/?surface=home&q=Navigation');
  assert.deepEqual(historyReplacements, []);
  assert.equal(context.state.view.query, 'Navigation');
  assert.equal(context.state.view.navigation_marker, 'current-view');
  assert.equal(context.state.view.selected_artist, '');
  assert.equal(context.state.view.all_artists_active, false);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.related_filter_artists)), []);
  assert.equal(context.state.view.primary_filter_active, false);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.related_artists)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.primary_artist_groups)), []);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.view.family_artist_groups)), []);
  assert.deepEqual(calls.fetchRequests, []);
});
test('closeScanPage preserves a canonical view refreshed while Scan Page is open', () => {
  const { context, searchInput } = createContext();
  context.state.view = {
    ...context.state.view,
    query: 'Neal',
    selected_artist: 'Neal Morse',
    album_count: 1,
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::sola-scriptura', title: 'Sola Scriptura' }],
    }],
  };
  context.state.ui.searchDraftQuery = 'Neal';
  searchInput.value = 'Neal';

  context.openScanPage();

  context.state.view = JSON.parse(JSON.stringify({
    ...context.state.view,
    album_count: 2,
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'neal-morse::question-mark', title: '?' }],
    }],
  }));

  context.closeScanPage();

  assert.equal(context.state.view.album_count, 2);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'neal-morse::question-mark');
  assert.equal(context.state.ui.searchDraftQuery, 'Neal');
  assert.equal(searchInput.value, 'Neal');
  assert.equal(context.state.ui.forceScanPageVisible, false);
  assert.equal(context.state.ui.scanPageReturnContext ?? null, null);
});

test('closeScanPage retains mounted gallery nodes when Back restores the same active-scan topology', () => {
  const {
    context,
    calls,
    artistGroups,
  } = createContext();
  const retainedView = {
    ...context.state.view,
    query: '',
    selected_artist: '',
    album_count: 1,
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons', name: 'Tender Buttons' }],
    }],
  };
  context.state.view = JSON.parse(JSON.stringify(retainedView));
  artistGroups.querySelectorAll = (selector) => (
    selector === '.album-card' ? [{ dataset: { albumKey: 'broadcast::tender-buttons' } }] : []
  );

  context.openScanPage();
  context.closeScanPage();

  assert.deepEqual(
    JSON.parse(JSON.stringify(calls.renderView[0])),
    { preserveMountedGallery: true },
  );
});

test('closeScanPage restores the gallery scroll captured before opening Library Status', () => {
  const { context, artistGroups } = createContext();
  const galleryScroll = { scrollTop: 488, scrollLeft: 17 };
  const getElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = id => (
    id === 'albums-scroll' ? galleryScroll : getElementById(id)
  );
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Rarity Artist', albums: [{ key: 'rarity::album' }] }],
  };
  artistGroups.querySelectorAll = selector => (
    selector === '.album-card' ? [{ dataset: { albumKey: 'rarity::album' } }] : []
  );

  context.openScanPage();
  galleryScroll.scrollTop = 0;
  galleryScroll.scrollLeft = 0;
  context.closeScanPage();

  assert.equal(galleryScroll.scrollTop, 488);
  assert.equal(galleryScroll.scrollLeft, 17);
});

test('closeScanPage rejects a structurally blank in-flight gallery and restores the retained usable view', () => {
  const { context, searchInput } = createContext();
  vm.runInContext(viewValueHelperSource, context, { filename: viewValueHelperPath });
  const retainedView = {
    ...context.state.view,
    query: 'Neal',
    selected_artist: 'Neal Morse',
    album_count: 1,
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{
        key: 'neal-morse::sola-scriptura',
        name: 'Sola Scriptura',
      }],
    }],
  };
  context.state.view = JSON.parse(JSON.stringify(retainedView));
  context.state.ui.searchDraftQuery = 'Neal';
  searchInput.value = 'Neal';

  context.openScanPage();
  context.state.view = {
    ...context.state.view,
    album_count: 1,
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{}],
    }],
  };

  context.closeScanPage();

  assert.equal(context.state.view.album_count, 1);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'neal-morse::sola-scriptura');
  assert.equal(context.state.view.artist_groups[0].albums[0].name, 'Sola Scriptura');
  assert.equal(context.state.ui.searchDraftQuery, 'Neal');
  assert.equal(searchInput.value, 'Neal');
  assert.equal(context.state.ui.forceScanPageVisible, false);
  assert.equal(context.state.ui.scanPageReturnContext ?? null, null);
});

test('closeScanPage restores the retained cover-complete gallery when cancellation leaves a cover-incomplete current view', () => {
  const {
    context,
    calls,
    searchInput,
    artistGroups,
  } = createContext();
  vm.runInContext(viewValueHelperSource, context, { filename: viewValueHelperPath });
  artistGroups.querySelectorAll = (selector) => (
    selector === '.album-card' ? [{ dataset: { albumKey: 'neal-morse::sola-scriptura' } }] : []
  );
  const retainedView = {
    ...context.state.view,
    query: 'Neal',
    selected_artist: 'Neal Morse',
    album_count: 2,
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [
        {
          key: 'neal-morse::sola-scriptura',
          name: 'Sola Scriptura',
          cover_ref: 'C:\\Music\\Neal Morse\\Sola Scriptura\\cover.jpg',
        },
        {
          key: 'neal-morse::question-mark',
          name: '?',
          cover_ref: 'C:\\Music\\Neal Morse\\Question Mark\\cover.jpg',
        },
      ],
    }],
  };
  context.state.view = JSON.parse(JSON.stringify(retainedView));
  context.state.ui.searchDraftQuery = 'Neal';
  searchInput.value = 'Neal';

  context.openScanPage();
  context.state.ui.scanPageReturnContext.scanCancelled = true;
  context.state.view = {
    ...context.state.view,
    album_count: 2,
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [
        {
          key: 'neal-morse::sola-scriptura',
          name: 'Sola Scriptura',
          cover_ref: 'C:\\Music\\Neal Morse\\Sola Scriptura\\cover.jpg',
        },
        {
          key: 'neal-morse::question-mark',
          name: '?',
          cover_ref: '',
        },
      ],
    }],
  };

  context.closeScanPage();

  const normalizedCloseResult = JSON.parse(JSON.stringify({
    albums: context.state.view.artist_groups[0].albums,
    renderViewOptions: calls.renderView[0],
  }));
  assert.deepEqual(normalizedCloseResult, {
    albums: retainedView.artist_groups[0].albums,
    renderViewOptions: { preserveMountedGallery: true },
  }, 'Cancellation Back must restore all retained cover authority without remounting decoded gallery images.');
  assert.equal(context.state.ui.searchDraftQuery, 'Neal');
  assert.equal(searchInput.value, 'Neal');
});

test('closeScanPage remounts a retained cancelled gallery when no album cards remain mounted', () => {
  const {
    context,
    calls,
    searchInput,
    artistGroups,
  } = createContext();
  vm.runInContext(viewValueHelperSource, context, { filename: viewValueHelperPath });
  artistGroups.innerHTML = '<section class="artist-section"></section>';
  artistGroups.querySelectorAll = () => [];
  const retainedView = {
    ...context.state.view,
    query: 'ДДТ',
    selected_artist: 'Андрей Васильев и "Дубы-Колдуны"',
    album_count: 1,
    artist_groups: [{
      artist: 'Андрей Васильев и "Дубы-Колдуны"',
      albums: [{
        key: 'дубы-колдуны::там-за-окном',
        name: 'Там, за окном',
        cover_ref: 'C:\\Music\\ДДТ\\Там, за окном\\cover.jpg',
      }],
    }],
  };
  context.state.view = JSON.parse(JSON.stringify(retainedView));
  context.state.ui.searchDraftQuery = 'ДДТ';
  searchInput.value = 'ДДТ';

  context.openScanPage();
  context.state.ui.scanPageReturnContext.scanCancelled = true;
  context.closeScanPage();

  assert.equal(calls.renderView.length, 1);
  assert.equal(
    calls.renderView[0],
    undefined,
    'Cancellation Back must remount a usable retained view when the gallery DOM has no album cards.',
  );
  assert.equal(context.state.view.album_count, 1);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'дубы-колдуны::там-за-окном');
  assert.equal(context.state.ui.searchDraftQuery, 'ДДТ');
  assert.equal(searchInput.value, 'ДДТ');
});

test('cancelLibraryScan records regular scan cancellation so the next idle poll cannot report scan success', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.status = {
    ...context.state.status,
    scan_in_progress: true,
    scan_mode: 'background',
  };
  context.state.ui.scanPageReturnContext = {
    view: JSON.parse(JSON.stringify(context.state.view)),
  };

  const cancelPromise = context.cancelLibraryScan();
  pendingRequests[0].resolveWith({
    ok: true,
    cancelled: true,
  });
  await cancelPromise;

  assert.equal(context.state.ui.scanCancellationAcknowledged, true);
  assert.equal(context.state.ui.scanPageReturnContext.scanCancelled, true);
  assert.equal(context.state.status.scan_in_progress, false);
  assert.deepEqual(calls.showToast, [{
    message: 'Scan cancelled.',
    level: 'success',
    durationMs: 2600,
  }]);
});

test('cancelLibraryScan reports full-rescan failures with mode-aware language and allows retry', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.status = {
    ...context.state.status,
    scan_in_progress: true,
    scan_mode: 'manual_full_rescan',
  };

  const firstCancelPromise = context.cancelLibraryScan();
  const duplicateCancelPromise = context.cancelLibraryScan();
  assert.equal(pendingRequests.length, 1);
  assert.equal(await duplicateCancelPromise, false);
  pendingRequests[0].rejectWith(new Error('Cancel transport failed.'));
  assert.equal(await firstCancelPromise, false);
  assert.deepEqual(calls.showToast, [{
    message: 'Cancel transport failed.',
    level: 'error',
    durationMs: 3200,
  }]);

  const retryPromise = context.cancelLibraryScan();
  assert.equal(pendingRequests.length, 2);
  pendingRequests[1].resolveWith({
    ok: false,
    status: 503,
  });
  assert.equal(await retryPromise, false);
  assert.deepEqual(calls.showToast.at(-1), {
    message: 'Failed to cancel full rescan (503).',
    level: 'error',
    durationMs: 3200,
  });
});

test('cancelLibraryScan confirms full-rescan cancellation with full-rescan language', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.state.status = {
    ...context.state.status,
    scan_in_progress: true,
    scan_mode: 'manual_full_rescan',
  };

  const cancelPromise = context.cancelLibraryScan();
  pendingRequests[0].resolveWith({
    ok: true,
    cancelled: true,
  });
  await cancelPromise;

  assert.deepEqual(calls.showToast, [{
    message: 'Full rescan cancelled.',
    level: 'success',
    durationMs: 2600,
  }]);
});

test('scan completion releases the scan page while cover follow-up continues', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.ui.forceScanPageVisible = true;
  context.state.wasPollingBusy = true;
  context.state.wasCoverPollingBusy = false;
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'existing' }] }],
    album_count: 1,
  };

  const statusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    scan_processed: 10,
    scan_total: 10,
    relations_in_progress: false,
    covers_in_progress: true,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  pendingRequests[1].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'completed' }] }],
    album_count: 1,
  });
  await statusPromise;

  assert.equal(context.state.ui.forceScanPageVisible, false);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'completed');
  assert.deepEqual(calls.showToast, [{
    message: 'Library scan complete.',
    level: 'success',
    durationMs: 3200,
  }]);
});

test('scan finalization releases and previews the gallery without reporting backend completion', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.ui.forceScanPageVisible = true;
  context.state.wasPollingBusy = true;
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'existing' }] }],
    album_count: 1,
  };

  const statusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: true,
    scan_phase: 'finalizing',
    scan_processed: 3000,
    scan_total: 3000,
    relations_in_progress: false,
    covers_in_progress: false,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(
    context.state.ui.pendingScanCompletionViewRefreshEligibleRequestId || 0,
    0,
    'Without an active full foreground request, finalization must not wait for coalescing.',
  );
  assert.deepEqual(
    pendingRequests.map((request) => request.url),
    ['/status', '/view-data?surface=albums'],
    'An idle finalization edge must dispatch its gallery preview immediately.',
  );
  pendingRequests[1].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'finalized' }] }],
    album_count: 1,
  });
  await statusPromise;

  assert.equal(context.state.status.scan_in_progress, true);
  assert.equal(context.state.ui.forceScanPageVisible, false);
  assert.equal(context.state.wasPollingBusy, true);
  assert.equal(context.state.wasScanFinalizing, true);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'finalized');
  assert.deepEqual(calls.showToast, []);
});

async function createSettledCanonicalSearchDuringScan({
  scanGeneration = 41,
  viewStateRevision = 7,
} = {}) {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => 0;
  context.buildApiUrl = () => (
    '/view-data?surface=albums&q=Scan%20Artist%2000&artist=Scan%20Artist%20001'
  );
  context.state.ui.viewStateRevision = viewStateRevision;
  context.state.view = {
    ...context.state.view,
    query: '',
    selected_artist: '',
    artist_groups: [{
      artist: 'Scan Artist 001',
      albums: [{ key: 'before-canonical-search' }],
    }],
    album_count: 1,
  };

  const indexingPoll = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: true,
    scan_phase: 'indexing',
    scan_generation: scanGeneration,
    scan_processed: 3000,
    scan_total: 3000,
    relations_in_progress: false,
    covers_in_progress: false,
  });
  await indexingPoll;

  const searchPromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Scan%20Artist%2000',
    true,
    { preserveScroll: true },
  );
  pendingRequests[1].resolveWith({
    payload_tier: 'full',
    initial_view_partial: false,
    query: 'Scan Artist 00',
    selected_artist: 'Scan Artist 001',
    primary_artist_groups: [{
      artist: 'Scan Artist 001',
      albums: [{ key: 'canonical-search-result' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Scan Artist 001',
      albums: [{ key: 'canonical-search-result' }],
    }],
    album_count: 1,
    artist_count: 1,
  });
  assert.equal(await searchPromise, true);
  assert.equal(context.state.busy, false);
  assert.equal(context.state.ui.viewStateRevision, viewStateRevision);
  assert.equal(context.state.view.selected_artist, 'Scan Artist 001');
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'canonical-search-result');

  return {
    calls,
    context,
    pendingRequests,
    scanGeneration,
    viewStateRevision,
  };
}

async function observeFinalizingAfterSettledCanonicalSearch(
  scenario,
  {
    scanGeneration = scenario.scanGeneration,
    serialResultKey = 'serial-finalizing-refresh',
  } = {},
) {
  const {
    context,
    pendingRequests,
  } = scenario;
  const requestCountBeforePoll = pendingRequests.length;
  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests[requestCountBeforePoll].url, '/status');
  pendingRequests[requestCountBeforePoll].resolveWith({
    scan_in_progress: true,
    scan_phase: 'finalizing',
    scan_generation: scanGeneration,
    scan_processed: 3000,
    scan_total: 3000,
    relations_in_progress: false,
    covers_in_progress: false,
  });
  for (
    let attempt = 0;
    attempt < 5 && pendingRequests.length < requestCountBeforePoll + 2;
    attempt += 1
  ) {
    await flushMicrotasks();
  }
  const serialRefresh = pendingRequests[requestCountBeforePoll + 1] || null;
  if (serialRefresh) {
    serialRefresh.resolveWith({
      payload_tier: 'full',
      initial_view_partial: false,
      query: 'Scan Artist 00',
      selected_artist: 'Scan Artist 001',
      primary_artist_groups: [{
        artist: 'Scan Artist 001',
        albums: [{ key: serialResultKey }],
      }],
      family_artist_groups: [],
      artist_groups: [{
        artist: 'Scan Artist 001',
        albums: [{ key: serialResultKey }],
      }],
      album_count: 1,
      artist_count: 1,
    });
  }
  await statusPromise;
  return serialRefresh;
}

test('a canonical full search settled after the prior status observation satisfies same-generation finalization', async () => {
  const scenario = await createSettledCanonicalSearchDuringScan();
  scenario.context.state.ui.pendingScanCompletionViewRefreshRetryCount = 2;
  scenario.context.state.ui.pendingScanCompletionViewRefreshRetryExhausted = true;

  const serialRefresh = await observeFinalizingAfterSettledCanonicalSearch(scenario);

  assert.equal(
    serialRefresh,
    null,
    'The same-generation canonical apply is newer than the prior status observation and must suppress q-plus-artist refresh.',
  );
  assert.deepEqual(
    scenario.calls.fetchRequests.map((request) => request.url),
    [
      '/status',
      '/view-data?surface=albums&q=Scan%20Artist%2000',
      '/status',
    ],
  );
  assert.equal(scenario.context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(scenario.context.state.ui.pendingScanCompletionViewRefreshRetryCount, 0);
  assert.equal(scenario.context.state.ui.pendingScanCompletionViewRefreshRetryExhausted, false);
  assert.equal(scenario.context.state.ui.pendingScanCompletionViewRefreshRetryScheduled, false);
  assert.equal(scenario.context.state.ui.pendingScanCompletionViewRefreshRetryTimerId || 0, 0);
  assert.equal(scenario.context.state.view.artist_groups[0].albums[0].key, 'canonical-search-result');
});

test('an active startup sidebar request prevents a settled full search from suppressing finalization reconciliation', async () => {
  const scenario = await createSettledCanonicalSearchDuringScan();
  const partialPromise = scenario.context.fetchAndRender(
    '/view-data?surface=albums&q=Scan%20Artist%2000&payload_tier=sidebar',
    false,
    {
      preserveScroll: true,
      startupRefresh: true,
      startupHydrationTier: 'sidebar',
    },
  );
  const partialRequestId = scenario.context.state.ui.activeViewRequestId;
  assert.equal(scenario.pendingRequests[2].url.includes('payload_tier=sidebar'), true);

  const finalizingPoll = scenario.context.pollStatus();
  scenario.pendingRequests[3].resolveWith({
    scan_in_progress: true,
    scan_phase: 'finalizing',
    scan_generation: scenario.scanGeneration,
    scan_processed: 3000,
    scan_total: 3000,
    relations_in_progress: false,
    covers_in_progress: false,
  });
  await finalizingPoll;
  const pendingAfterFinalizing = scenario.context.state.ui.pendingScanCompletionViewRefresh;
  const eligibleRequestIdAfterFinalizing = Number(
    scenario.context.state.ui.pendingScanCompletionViewRefreshEligibleRequestId || 0,
  );

  scenario.pendingRequests[2].resolveWith({
    payload_tier: 'sidebar',
    initial_view_partial: true,
    query: 'Scan Artist 00',
    selected_artist: 'Scan Artist 001',
    artists_sidebar: [{ artist: 'Scan Artist 001', count: 1 }],
    artist_groups: [],
    album_count: 0,
    artist_count: 1,
  });
  for (let attempt = 0; attempt < 5 && scenario.pendingRequests.length < 5; attempt += 1) {
    await flushMicrotasks();
  }
  const serialRefresh = scenario.pendingRequests[4] || null;
  if (serialRefresh) {
    serialRefresh.resolveWith({
      payload_tier: 'full',
      initial_view_partial: false,
      query: 'Scan Artist 00',
      selected_artist: 'Scan Artist 001',
      primary_artist_groups: [{
        artist: 'Scan Artist 001',
        albums: [{ key: 'authoritative-after-partial' }],
      }],
      family_artist_groups: [],
      artist_groups: [{
        artist: 'Scan Artist 001',
        albums: [{ key: 'authoritative-after-partial' }],
      }],
      album_count: 1,
      artist_count: 1,
    });
  }
  await partialPromise;

  assert.equal(
    pendingAfterFinalizing,
    true,
    'An ineligible active partial request must leave finalization reconciliation pending.',
  );
  assert.equal(
    eligibleRequestIdAfterFinalizing,
    0,
    `Startup sidebar request ${partialRequestId} must not become the eligible preview owner.`,
  );
  assert.ok(serialRefresh, 'The partial request settlement must release a serial authoritative refresh.');
  assert.match(serialRefresh.url, /[?&]artist=Scan%20Artist%20001(?:&|$)/);
  assert.equal(scenario.context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(
    scenario.context.state.view.artist_groups[0].albums[0].key,
    'authoritative-after-partial',
  );
});

test('an intervening indexing observation makes a settled canonical search stale for finalization', async () => {
  const scenario = await createSettledCanonicalSearchDuringScan();
  const interveningPoll = scenario.context.pollStatus();
  scenario.pendingRequests[2].resolveWith({
    scan_in_progress: true,
    scan_phase: 'indexing',
    scan_generation: scenario.scanGeneration,
    scan_processed: 3000,
    scan_total: 3000,
    relations_in_progress: false,
    covers_in_progress: false,
  });
  await interveningPoll;

  const serialRefresh = await observeFinalizingAfterSettledCanonicalSearch(
    scenario,
    { serialResultKey: 'authoritative-after-intervening-status' },
  );

  assert.ok(serialRefresh);
  assert.match(serialRefresh.url, /[?&]artist=Scan%20Artist%20001(?:&|$)/);
  assert.equal(
    scenario.context.state.view.artist_groups[0].albums[0].key,
    'authoritative-after-intervening-status',
  );
});

test('a settled canonical search from another scan generation cannot satisfy finalization', async () => {
  const scenario = await createSettledCanonicalSearchDuringScan();

  const serialRefresh = await observeFinalizingAfterSettledCanonicalSearch(
    scenario,
    {
      scanGeneration: scenario.scanGeneration + 1,
      serialResultKey: 'authoritative-next-generation',
    },
  );

  assert.ok(serialRefresh);
  assert.match(serialRefresh.url, /[?&]artist=Scan%20Artist%20001(?:&|$)/);
  assert.equal(
    scenario.context.state.view.artist_groups[0].albums[0].key,
    'authoritative-next-generation',
  );
});

test('a view-state revision change invalidates a settled canonical search before finalization', async () => {
  const scenario = await createSettledCanonicalSearchDuringScan();
  scenario.context.state.ui.viewStateRevision += 1;

  const serialRefresh = await observeFinalizingAfterSettledCanonicalSearch(
    scenario,
    { serialResultKey: 'authoritative-after-view-revision' },
  );

  assert.ok(serialRefresh);
  assert.match(serialRefresh.url, /[?&]artist=Scan%20Artist%20001(?:&|$)/);
  assert.equal(
    scenario.context.state.view.artist_groups[0].albums[0].key,
    'authoritative-after-view-revision',
  );
});

test('the full foreground request active at first finalizing status consumes its own scan-completion refresh after canonical apply', async () => {
  const { context, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => 0;
  context.buildApiUrl = () => '/view-data?surface=albums&q=Neal%20Morse&artist=Neal%20Morse';
  context.state.view = {
    ...context.state.view,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'pre-finalizing' }],
    }],
    album_count: 1,
  };

  const foregroundPromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Neal%20Morse',
    false,
    { preserveScroll: true },
  );
  const eligibleRequestId = context.state.ui.activeViewRequestId;
  assert.equal(eligibleRequestId, 1);
  const statusPromise = context.pollStatus();
  assert.equal(pendingRequests.length, 2);
  pendingRequests[1].resolveWith({
    scan_in_progress: true,
    scan_phase: 'finalizing',
    scan_processed: 3000,
    scan_total: 3000,
    relations_in_progress: false,
    covers_in_progress: false,
  });
  await statusPromise;
  assert.equal(context.state.ui.activeViewRequestId, eligibleRequestId);
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, true);
  assert.equal(
    context.state.ui.pendingScanCompletionViewRefreshEligibleRequestId,
    eligibleRequestId,
    'The first finalizing poll must bind its preview to the exact active full request.',
  );
  context.state.ui.pendingScanCompletionViewRefreshRetryCount = 2;

  pendingRequests[0].resolveWith({
    payload_tier: 'full',
    initial_view_partial: false,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'canonical-finalizing' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'canonical-finalizing' }],
    }],
    album_count: 1,
    artist_count: 1,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }
  const requestCountAfterCanonicalApply = pendingRequests.length;
  if (pendingRequests[2]) {
    pendingRequests[2].resolveWith({
      payload_tier: 'full',
      initial_view_partial: false,
      query: 'Neal Morse',
      selected_artist: 'Neal Morse',
      artist_groups: [{
        artist: 'Neal Morse',
        albums: [{ key: 'redundant-serial-refresh' }],
      }],
      album_count: 1,
      artist_count: 1,
    });
  }
  await foregroundPromise;

  assert.equal(
    requestCountAfterCanonicalApply,
    2,
    'The eligible foreground response must prevent a serial q-plus-artist completion request.',
  );
  assert.deepEqual(
    pendingRequests.map((request) => request.url),
    [
      '/view-data?surface=albums&q=Neal%20Morse',
      '/status',
    ],
    'Canonical q-only apply must satisfy finalization without a follow-up q-plus-artist fetch.',
  );
  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshEligibleRequestId || 0, 0);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryCount, 0);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryExhausted, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryScheduled, false);
  assert.equal(context.state.ui.pendingScanCompletionViewRefreshRetryTimerId || 0, 0);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'canonical-finalizing');
});

test('a sidebar-tier foreground response cannot consume the finalizing scan-completion refresh', async () => {
  const { context, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => 0;
  context.buildApiUrl = () => '/view-data?surface=albums&q=Neal%20Morse&artist=Neal%20Morse';

  const foregroundPromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Neal%20Morse&artist=Neal%20Morse',
    false,
    {
      preserveScroll: true,
      startupRefresh: true,
      startupHydrationTier: 'sidebar',
    },
  );
  const statusPromise = context.pollStatus();
  pendingRequests[1].resolveWith({
    scan_in_progress: true,
    scan_phase: 'finalizing',
    relations_in_progress: false,
    covers_in_progress: false,
  });
  await statusPromise;
  assert.equal(
    context.state.ui.pendingScanCompletionViewRefreshEligibleRequestId || 0,
    0,
    'A sidebar/partial request is not eligible to satisfy the finalization preview.',
  );

  pendingRequests[0].resolveWith({
    payload_tier: 'sidebar',
    initial_view_partial: true,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    artists_sidebar: [{ artist: 'Neal Morse', count: 1 }],
    artist_groups: [],
    album_count: 0,
    artist_count: 1,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests.length, 3);
  pendingRequests[2].resolveWith({
    payload_tier: 'full',
    initial_view_partial: false,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'serial-after-sidebar' }],
    }],
    album_count: 1,
    artist_count: 1,
  });
  await foregroundPromise;

  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'serial-after-sidebar');
});

test('an aborted eligible request cannot let its superseding non-eligible request consume finalizing refresh', async () => {
  const { context, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => 0;
  context.buildApiUrl = () => '/view-data?surface=albums&q=Neal%20Morse&artist=Neal%20Morse';

  const eligiblePromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Neal%20Morse&artist=Neal%20Morse',
    false,
    { preserveScroll: true },
  );
  const eligibleRequestId = context.state.ui.activeViewRequestId;
  const statusPromise = context.pollStatus();
  pendingRequests[1].resolveWith({
    scan_in_progress: true,
    scan_phase: 'finalizing',
    relations_in_progress: false,
    covers_in_progress: false,
  });
  await statusPromise;
  assert.equal(
    context.state.ui.pendingScanCompletionViewRefreshEligibleRequestId,
    eligibleRequestId,
  );

  const supersedingPromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Broadcast',
    false,
    { preserveScroll: true },
  );
  assert.equal(pendingRequests[0].options.signal.aborted, true);
  assert.notEqual(context.state.ui.activeViewRequestId, eligibleRequestId);
  for (let attempt = 0; attempt < 5; attempt += 1) await flushMicrotasks();
  assert.equal(
    context.state.ui.pendingScanCompletionViewRefresh,
    true,
    'Aborting the eligible owner must leave finalization reconciliation pending.',
  );
  pendingRequests[2].resolveWith({
    payload_tier: 'full',
    initial_view_partial: false,
    query: 'Broadcast',
    selected_artist: 'Broadcast',
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'superseding-non-eligible' }],
    }],
    album_count: 1,
    artist_count: 1,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 4; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests.length, 4);
  pendingRequests[3].resolveWith({
    payload_tier: 'full',
    initial_view_partial: false,
    query: 'Broadcast',
    selected_artist: 'Broadcast',
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'serial-after-abort' }],
    }],
    album_count: 1,
    artist_count: 1,
  });
  assert.equal(await eligiblePromise, false);
  await supersedingPromise;

  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'serial-after-abort');
});

test('a failed eligible foreground request retains finalizing refresh for serial recovery', async () => {
  const { context, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => 0;
  context.buildApiUrl = () => '/view-data?surface=albums&q=Neal%20Morse&artist=Neal%20Morse';

  const foregroundPromise = context.fetchAndRender(
    '/view-data?surface=albums&q=Neal%20Morse&artist=Neal%20Morse',
    false,
    { preserveScroll: true },
  );
  const statusPromise = context.pollStatus();
  pendingRequests[1].resolveWith({
    scan_in_progress: true,
    scan_phase: 'finalizing',
    relations_in_progress: false,
    covers_in_progress: false,
  });
  await statusPromise;
  assert.equal(
    context.state.ui.pendingScanCompletionViewRefreshEligibleRequestId,
    context.state.ui.activeViewRequestId,
  );

  pendingRequests[0].rejectWith(new Error('foreground request failed'));
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 3; attempt += 1) {
    await flushMicrotasks();
  }
  assert.equal(pendingRequests.length, 3);
  pendingRequests[2].resolveWith({
    payload_tier: 'full',
    initial_view_partial: false,
    query: 'Neal Morse',
    selected_artist: 'Neal Morse',
    artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ key: 'serial-after-failure' }],
    }],
    album_count: 1,
    artist_count: 1,
  });
  await assert.rejects(foregroundPromise, /foreground request failed/);

  assert.equal(context.state.ui.pendingScanCompletionViewRefresh, false);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'serial-after-failure');
});

test('a finalization failure reconciles the authoritative gallery without showing scan success', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.wasPollingBusy = true;
  context.state.wasScanFinalizing = true;
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'preview' }] }],
    album_count: 1,
  };

  const statusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    scan_phase: 'idle',
    scan_processed: 3000,
    scan_total: 3000,
    relations_in_progress: false,
    covers_in_progress: false,
    last_error: 'Relation publication failed.',
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  pendingRequests[1].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'authoritative' }] }],
    album_count: 1,
  });
  await statusPromise;

  assert.equal(context.state.wasPollingBusy, false);
  assert.equal(context.state.wasScanFinalizing, false);
  assert.equal(context.state.status.last_error, 'Relation publication failed.');
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'authoritative');
  assert.deepEqual(calls.showToast, [{
    message: 'Last scan error: Relation publication failed.',
    level: 'error',
    durationMs: 4800,
  }]);
});

test('pollStatus toasts each observed scan error once and resets deduplication after it clears', async () => {
  const { context, calls, pendingRequests, lastError } = createContext();
  const errorText = 'Relation publication failed.';
  const toastCounts = [];

  async function pollWithLastError(lastErrorValue, scanGeneration) {
    const requestIndex = pendingRequests.length;
    const statusPromise = context.pollStatus();
    pendingRequests[requestIndex].resolveWith({
      scan_in_progress: false,
      scan_phase: 'idle',
      scan_generation: scanGeneration,
      scan_outcome: lastErrorValue ? 'failed' : 'completed',
      relations_in_progress: false,
      covers_in_progress: false,
      last_error: lastErrorValue,
    });
    await statusPromise;
    toastCounts.push(calls.showToast.length);
  }

  await pollWithLastError(errorText, 7);
  assert.equal(lastError.style.display, 'none');
  assert.equal(lastError.textContent, '');

  await pollWithLastError(errorText, 7);
  assert.equal(lastError.style.display, 'none');
  assert.equal(lastError.textContent, '');

  await pollWithLastError(null, 7);
  assert.equal(lastError.style.display, 'none');
  assert.equal(lastError.textContent, '');

  await pollWithLastError(errorText, 8);
  assert.equal(lastError.style.display, 'none');
  assert.equal(lastError.textContent, '');

  assert.deepEqual(toastCounts, [1, 1, 1, 2]);
  assert.deepEqual(calls.prependUtilityLogHistoryEntries, []);
  assert.deepEqual(calls.showToast, [
    {
      message: `Last scan error: ${errorText}`,
      level: 'error',
      durationMs: 4800,
    },
    {
      message: `Last scan error: ${errorText}`,
      level: 'error',
      durationMs: 4800,
    },
  ]);
});

test('pollStatus syncs opaque history revisions across counter-equal process restarts and skips unchanged polls', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.syncUtilityLogHistoryRevision = async (revision) => {
    calls.syncUtilityLogHistoryRevision.push(revision);
    context.state.utility.logHistoryRevision = revision;
    return { revision };
  };

  async function pollWithRevision(revision) {
    const requestIndex = pendingRequests.length;
    const statusPromise = context.pollStatus();
    pendingRequests[requestIndex].resolveWith({
      scan_in_progress: false,
      scan_phase: 'idle',
      scan_outcome: 'completed',
      relations_in_progress: false,
      covers_in_progress: false,
      last_error: null,
      log_history_revision: revision,
    });
    await statusPromise;
    await flushMicrotasks();
  }

  await pollWithRevision('process-a:4');
  await pollWithRevision('process-a:4');
  context.state.utility.logHistoryRevision = 'old-process:4';
  await pollWithRevision('new-process:4');
  context.state.utility.logHistoryRevision = 'process-b:9';
  await pollWithRevision('process-c:1');

  assert.deepEqual(calls.syncUtilityLogHistoryRevision, [
    'process-a:4',
    'new-process:4',
    'process-c:1',
  ]);
  assert.equal(context.state.utility.logHistoryRevision, 'process-c:1');
});


test('pollStatus does not duplicate a prior error when a new scan generation is running', async () => {
  const { context, calls, pendingRequests } = createContext();
  const errorText = 'Relation publication failed.';

  const failedStatusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    scan_phase: 'idle',
    scan_generation: 7,
    scan_outcome: 'failed',
    relations_in_progress: false,
    covers_in_progress: false,
    last_error: errorText,
  });
  await failedStatusPromise;

  const runningStatusPromise = context.pollStatus();
  pendingRequests[1].resolveWith({
    scan_in_progress: true,
    scan_phase: 'scanning',
    scan_generation: 8,
    scan_outcome: 'running',
    relations_in_progress: false,
    covers_in_progress: false,
    last_error: errorText,
  });
  await runningStatusPromise;

  assert.deepEqual(calls.prependUtilityLogHistoryEntries, []);
});

test('a superseded status 401 cannot redirect a newer successful session read', async () => {
  const { context, pendingRequests } = createContext();
  const navigations = [];
  context.window = { location: { assign: url => navigations.push(url) } };
  context.scheduleBrowserTimeout = () => {};
  const stale = context.pollStatus();
  const current = context.pollStatus();
  pendingRequests[1].resolveWith({ scan_in_progress: false });
  await current;
  pendingRequests[0].resolveWith({ status: 401, responseOk: false });
  await stale;
  assert.deepEqual(navigations, []);
});

test('a superseded gallery 401 cannot redirect a newer successful navigation', async () => {
  const { context, pendingRequests } = createContext();
  const navigations = [];
  context.window = { location: { assign: url => navigations.push(url) } };
  const stale = context.fetchAndRender('/view-data?artist=Old', false);
  context.state.ui.activeViewRequestController.abort = () => {};
  const current = context.fetchAndRender('/view-data?artist=Current', false);
  pendingRequests[1].resolveWith({ selected_artist: 'Current', artist_groups: [] });
  assert.equal(await current, true);
  pendingRequests[0].resolveWith({ status: 401, responseOk: false });
  assert.equal(await stale, false);
  assert.deepEqual(navigations, []);
});

for (const status of [401, 503]) {
test(`search failure ${status} retains the gallery and redirects only an expired session`, async () => {
  const { context, calls, pendingRequests } = createSearchOwnerContext();
  const navigations = [];
  context.window.location.assign = url => navigations.push(url);
  const previousView = context.state.view;
  context.commitGallerySearchQuery('Neal Morse');
  pendingRequests[0].resolveWith({ status, responseOk: false, detail: 'Request failed' });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.state.view, previousView);
  assert.equal(calls.applyViewPayload.length, 0);
  assert.equal(calls.renderView.length, 0);
  assert.deepEqual(navigations, status === 401 ? ['/login'] : []);
});
}

test('an expired session keeps the page when an open appearance editor shows why (appearanceRecovery)', async () => {
  for (const [editorOpen, expected] of [[true, []], [false, ['/login']]]) {
    const { context, pendingRequests } = createSearchOwnerContext();
    const navigations = [];
    const expiries = [];
    context.window.location.assign = url => navigations.push(url);
    context.window.AlbumHavenAppearance = { instance: { sessionExpired: () => { expiries.push(1); return editorOpen; } } };
    context.commitGallerySearchQuery('Neal Morse');
    pendingRequests[0].resolveWith({ status: 401, responseOk: false, detail: 'Authentication required' });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(expiries.length, 1);
    assert.deepEqual(navigations, expected);
  }
});

test('pollStatus preserves valid status when the server returns malformed JSON', async () => {
  const { context, calls } = createContext();
  context.state.status = { total_albums: 42, allowed_actions: { 'library.loops.create': true } };
  context.scheduleBrowserTimeout = () => {};
  context.fetch = async () => ({
    ok: true,
    status: 200,
    json: async () => { throw new SyntaxError('Unexpected token <'); },
  });
  const previousStatus = context.state.status;
  const previousView = context.state.view;
  await context.pollStatus();
  assert.equal(context.state.status.total_albums, previousStatus.total_albums);
  assert.equal(context.state.status.allowed_actions, previousStatus.allowed_actions);
  assert.equal(context.state.status.status_connection_lost, true);
  assert.equal(context.state.view, previousView);
  assert.equal(calls.updateStatusIndicator.length, 0);
  assert.equal(calls.renderLibraryLoader.length, 1);
});

for (const failure of [
  { status: 401, responseOk: false, detail: 'Authentication required' },
  { status: 503, responseOk: false, error: 'Unavailable' },
  { status: 200, ok: false, error: 'Unavailable' },
]) {
test(`pollStatus preserves valid status and gallery on error ${failure.status}/${failure.ok}`, async () => {
 const { context, calls, pendingRequests, artistGroups } = createContext();
  context.state.status = { total_albums: 42, allowed_actions: { 'library.loops.create': true } };
 context.state.view = {
 ...context.state.view,
 selected_artist: 'Broadcast',
 artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'broadcast::tender-buttons', name: 'Tender Buttons' }] }],
 };
 artistGroups.innerHTML = '<article class="album-card" data-album-key="broadcast::tender-buttons">Tender Buttons</article>';
  const navigations = [];
  context.window = { location: { assign: url => navigations.push(url) } };
  context.scheduleBrowserTimeout = () => {};
  const previousStatus = context.state.status;
  const previousView = context.state.view;
 const previousCards = artistGroups.innerHTML;
  const pending = context.pollStatus();
  pendingRequests[0].resolveWith(failure);
  await pending;
    assert.equal(context.state.status.total_albums, previousStatus.total_albums);
    assert.equal(context.state.status.allowed_actions, previousStatus.allowed_actions);
    assert.equal(context.state.status.status_connection_lost, true);
  assert.equal(context.state.view, previousView);
 assert.equal(context.state.view.selected_artist, 'Broadcast');
 assert.equal(context.state.view.artist_groups[0].albums[0].name, 'Tender Buttons');
 assert.equal(artistGroups.innerHTML, previousCards);
  assert.equal(calls.updateStatusIndicator.length, 0);
    assert.equal(calls.renderLibraryLoader.length, 1);
 assert.equal(calls.renderArtistGroups, 0);
  assert.deepEqual(navigations, failure.status === 401 ? ['/login'] : []);
});
}

test('pollStatus reconnect preserves the selected artist and mounted album cards', async () => {
 const { context, calls, pendingRequests, artistGroups } = createContext();
 context.scheduleBrowserTimeout = () => {};
 context.state.status = { total_albums: 42 };
 context.state.view = {
 ...context.state.view,
 selected_artist: 'Broadcast',
 artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'broadcast::tender-buttons', name: 'Tender Buttons' }] }],
 };
 artistGroups.innerHTML = '<article class="album-card" data-album-key="broadcast::tender-buttons">Tender Buttons</article>';
 const previousView = context.state.view;
 const previousCards = artistGroups.innerHTML;

 const failedPoll = context.pollStatus();
 pendingRequests[0].resolveWith({ status: 503, responseOk: false, error: 'Unavailable' });
 await failedPoll;
 const recoveredPoll = context.pollStatus();
 pendingRequests[1].resolveWith({ total_albums: 43 });
 await recoveredPoll;

 assert.equal(context.state.status.total_albums, 43);
 assert.equal(context.state.view, previousView);
 assert.equal(context.state.view.selected_artist, 'Broadcast');
 assert.equal(context.state.view.artist_groups[0].albums[0].name, 'Tender Buttons');
 assert.equal(artistGroups.innerHTML, previousCards);
 assert.equal(calls.renderArtistGroups, 0);
});

test('startup hydration redirects an expired session without applying an error as gallery data', async () => {
  const { context, calls, pendingRequests, artistGroups } = createContext();
  const navigations = [];
  context.window = { location: { assign: url => navigations.push(url) } };
  artistGroups.innerHTML = '';
  context.state.view = { ...context.state.view, artist_groups: [], album_count: 0 };
  context.state.awaitingInitialDataRefresh = true;
  const pending = context.fetchAndRender('/view-data', false, {
    startupRefresh: true,
    startupHydrationTier: 'full',
  });
  const rejected = assert.rejects(pending, /Sign in/);
  pendingRequests[0].resolveWith({ status: 401, responseOk: false, detail: 'Authentication required' });
  await rejected;
  assert.deepEqual(navigations, ['/login']);
  assert.equal(calls.applyViewPayload.length, 0);
  assert.equal(artistGroups.innerHTML, '');
});

test('pollStatus schedules its next poll without creating browser history', async () => {
  const { context, pendingRequests } = createContext();
  const scheduledTimeouts = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => {
    scheduledTimeouts.push({ callback, delayMs });
    return scheduledTimeouts.length;
  };
  let releasePersistence;
  context.prependUtilityLogHistoryEntry = () => new Promise((resolve) => {
    releasePersistence = resolve;
  });

  const statusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    scan_phase: 'idle',
    scan_generation: 12,
    scan_outcome: 'failed',
    relations_in_progress: false,
    covers_in_progress: false,
    last_error: 'A file could not be read.',
  });

  await statusPromise;
  assert.equal(typeof releasePersistence, 'undefined');
  assert.equal(scheduledTimeouts.length, 1);
  assert.equal(scheduledTimeouts[0].delayMs, 3000);
});

test('a finalization cancellation reconciles the authoritative gallery without showing scan success', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.wasPollingBusy = true;
  context.state.wasScanFinalizing = true;
  context.state.view = {
    ...context.state.view,
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'preview' }] }],
    album_count: 1,
  };

  const statusPromise = context.pollStatus();
  pendingRequests[0].resolveWith({
    scan_in_progress: false,
    scan_phase: 'idle',
    scan_outcome: 'cancelled',
    scan_processed: 3000,
    scan_total: 3000,
    relations_in_progress: false,
    covers_in_progress: false,
    last_error: null,
  });
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  pendingRequests[1].resolveWith({
    artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'authoritative' }] }],
    album_count: 1,
  });
  await statusPromise;

  assert.equal(context.state.status.scan_outcome, 'cancelled');
  assert.equal(context.state.wasPollingBusy, false);
  assert.equal(context.state.wasScanFinalizing, false);
  assert.equal(context.state.view.artist_groups[0].albums[0].key, 'authoritative');
  assert.deepEqual(calls.showToast, []);
});


test('startup hydration preserves an open Sources menu while foreground navigation closes it', async () => {
  const { context, pendingRequests } = createContext();
  let closes = 0;
  context.hideGalleryOptionsMenu = () => { closes++; };
  const startup = context.fetchAndRender('/view-data', false, { startupRefresh: true, preserveScroll: true });
  assert.equal(closes, 0);
  pendingRequests[0].resolveWith({ artist_groups: [] });
  await startup;
  const navigation = context.fetchAndRender('/view-data?artist=Northlight');
  assert.equal(closes, 1);
  pendingRequests[1].resolveWith({ selected_artist: 'Northlight', artist_groups: [] });
  await navigation;
});


test('explicit search retires a resumed utility startup refresh instead of replaying Home', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'utility-loaders-and-cover-lookup.js'), 'utf8'), context);
  const deferred = {
    url: '/view-data?surface=albums&omit_sidebar=1', push: false,
    originatingViewStateRevision: context.state.ui.viewStateRevision,
    options: { startupRefresh: true, startupHydrationTier: 'full', preserveScroll: true },
  };
  context.state.ui.deferredUtilityViewRequest = deferred;
  assert.equal(context.resumeDeferredUtilityViewRequest(), true);
  assert.equal(pendingRequests.length, 1);
  const search = context.fetchAndRender('/view-data?q=Sixteen+Horizons', true);
  assert.equal(pendingRequests[0].options.signal.aborted, true);
  assert.equal(context.state.ui.deferredUtilityViewRequest, null);
  pendingRequests[1].resolveWith({ query: 'Sixteen Horizons', selected_artist: 'Northlight', artist_groups: [] });
  assert.equal(await search, true);
  await flushMicrotasks();
  assert.equal(calls.fetchRequests.length, 2);
  assert.equal(context.state.view.query, 'Sixteen Horizons');
  assert.equal(context.state.view.selected_artist, 'Northlight');
  assert.equal(context.state.ui.pendingViewRequest, null);
});

test('resumed Settings hydration preserves a compilation search owner over a track contributor', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(
    fs.readFileSync(path.join(path.dirname(helperPath), 'utility-loaders-and-cover-lookup.js'), 'utf8'),
    context,
  );
  context.state.view = {
    ...context.state.view,
    query: 'Various Artists',
    selected_artist: 'Various Artists',
    search_context: {
      selected_artist: 'Various Artists',
      selected_artist_source: 'auto_top_match',
    },
    artist_groups: [{
      artist: 'Various Artists',
      albums: [{
        key: 'featured-signal-collection',
        name: 'Featured Signal Collection',
        album_artist: 'Various Artists',
        display_artist: 'Various Artists',
      }],
    }],
  };
  const initialHydration = context.fetchAndRender(
    '/view-data?surface=albums&q=Various+Artists&payload_tier=full',
    true,
    {
      startupRefresh: true,
      startupHydrationTier: 'full',
      preserveScroll: true,
    },
  );

  context.deferActiveStartupViewForUtilityModal();
  assert.equal(pendingRequests[0].options.signal.aborted, true);
  assert.equal(await initialHydration, false);
  assert.equal(context.resumeDeferredUtilityViewRequest(), true);
  assert.match(pendingRequests[1].url, /(?:^|[?&])artist=Various\+Artists(?:&|$)/);

  pendingRequests[1].resolveWith({
    payload_tier: 'full',
    query: 'Various Artists',
    selected_artist: 'Various Artists',
    search_context: {
      selected_artist: 'Various Artists',
      selected_artist_source: 'requested_artist',
    },
    artist_groups: [{
      artist: 'Various Artists',
      albums: [{
        key: 'featured-signal-collection',
        name: 'Featured Signal Collection',
        album_artist: 'Various Artists',
        display_artist: 'Various Artists',
        tracks: [{ title: 'Man and Machine', artist: 'U.D.O.' }],
      }],
    }],
  });
  for (let attempt = 0; attempt < 5 && calls.applyViewPayload.length === 0; attempt += 1) {
    await flushMicrotasks();
  }

  assert.equal(context.state.view.query, 'Various Artists');
  assert.equal(context.state.view.selected_artist, 'Various Artists');
  assert.equal(context.state.view.search_context.selected_artist, 'Various Artists');
  assert.equal(context.state.view.artist_groups[0].artist, 'Various Artists');
  assert.equal(context.state.view.artist_groups[0].albums[0].album_artist, 'Various Artists');
  assert.equal(calls.pushBrowserViewState.at(-1).selected_artist, 'Various Artists');
});


test('preserving mounted cards refreshes gallery chrome for the committed view', () => {
  for (const options of [
    { preserveMountedGallery: true },
    { preserveMountedGalleryChildren: true, retainMountedSelectedViewState: { selected_artist: 'Scan Artist 001' } },
  ]) {
    const { context, calls, runtimeRenderView } = createContext();
    const committedContexts = [];
    context.state.view.query = 'Scan Artist 00';
    context.state.view.selected_artist = 'Scan Artist 001';
    context.updateGalleryMainChrome = () => {
      committedContexts.push({ query: context.state.view.query, artist: context.state.view.selected_artist });
    };
    runtimeRenderView(options);
    assert.equal(calls.renderArtistGroups, 0, 'the preserved cards must not be rebuilt');
    assert.deepEqual(committedContexts, [{ query: 'Scan Artist 00', artist: 'Scan Artist 001' }]);
  }
});

test('a normal gallery render keeps chrome ownership with the gallery renderer', () => {
  const { context, calls, runtimeRenderView } = createContext();
  let chromeUpdates = 0;
  context.updateGalleryMainChrome = () => { chromeUpdates += 1; };
  context.renderArtistGroups = () => {
    calls.renderArtistGroups += 1;
    context.updateGalleryMainChrome();
  };
  runtimeRenderView();
  assert.equal(calls.renderArtistGroups, 1);
  assert.equal(chromeUpdates, 1, 'normal rendering must not refresh chrome twice');
});

test('search from Scan Page refreshes committed chrome while retaining an equivalent gallery projection', async () => {
  const { context, calls, pendingRequests, runtimeRenderView, artistGroups } = createContext();
  const groups = [{ artist: 'Scan Artist 001', albums: [{ key: 'scan::001', name: 'Album 001' }] }];
  const retainedCard = { albumKey: 'scan::001' };
  artistGroups.querySelector = () => retainedCard;
  const galleryMarkup = artistGroups.innerHTML;
  context.state.view = { ...context.state.view, selected_artist: 'Scan Artist 001', artist_groups: groups };
  context.openScanPage();
  context.abandonScanPageForNavigation({ clearSelection: true });
  context.state.ui.searchDraftQuery = 'Scan Artist 00';
  const chrome = { hidden: true, artist: '' };
  context.updateGalleryMainChrome = () => {
    chrome.hidden = context.state.ui.searchDraftQuery !== context.state.view.query;
    chrome.artist = context.state.view.selected_artist;
  };
  context.renderView = runtimeRenderView;
  const result = context.fetchAndRender('/view-data?q=Scan+Artist+00');
  pendingRequests[0].resolveWith({
    query: 'Scan Artist 00', selected_artist: 'Scan Artist 001', artist_groups: groups,
  });
  assert.equal(await result, true);
  assert.deepEqual(chrome, { hidden: false, artist: 'Scan Artist 001' });
  assert.equal(calls.renderArtistGroups, 0);
  assert.equal(artistGroups.innerHTML, galleryMarkup);
  assert.equal(artistGroups.querySelector('.album-card'), retainedCard);
});

test('restoring a cached root view schedules bounded viewport filling without a foreground request', () => {
  const { context, calls, runtimeRenderView, pendingRequests } = createContext();
  context.state.view = { ...context.state.view, surface_request: 'albums', query: '', selected_artist: '', gallery_page: { has_more: true, next_cursor: 'next', revision: 'r1' } };
  let pageChecks = 0;
  context.loadNextRootGalleryPage = () => { pageChecks += 1; };
  runtimeRenderView({ preserveScroll: true });
  calls.animationFrames.splice(0).forEach(frame => frame());
  assert.equal(pageChecks, 0, "viewport geometry must wait for the write frame");
  calls.animationFrames.splice(0).forEach(frame => frame());
  assert.equal(pageChecks, 1);
  assert.equal(pendingRequests.length, 0);
});

test('late gallery refresh does not restore an obsolete mobile return position after user scroll', () => {
  const { context, runtimeRenderView } = createContext();
  const galleryScroll = { scrollTop: 1480, scrollLeft: 0 };
  const originalGetElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = (id) => (
    id === 'albums-scroll' ? galleryScroll : originalGetElementById(id)
  );
  const renders = [];
  context.renderArtistGroups = (options) => renders.push(options);

  runtimeRenderView({
    preserveScroll: true,
    preserveAbsoluteScroll: true,
    absoluteScrollPositionApplied: true,
    absoluteScrollPosition: { scrollTop: 800, scrollLeft: 0 },
  });

  assert.equal(renders.length, 1);
  assert.equal(renders[0].preserveScroll, true);
  assert.equal(renders[0].preserveAbsoluteScroll, false);
  assert.equal(renders[0].absoluteScrollPosition, undefined);
  assert.equal(renders[0].absoluteScrollPositionApplied, undefined);
});

test('late mobile return refresh preserves the visible album after initial coordinates were applied', () => {
  const { context, runtimeRenderView } = createContext();
  const galleryScroll = { scrollTop: 800, scrollLeft: 0 };
  const originalGetElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = id => id === 'albums-scroll' ? galleryScroll : originalGetElementById(id);
  const renders = [];
  context.renderArtistGroups = options => renders.push(options);
  runtimeRenderView({
    preserveScroll: true, preserveAbsoluteScroll: true,
    absoluteScrollPositionApplied: true,
    absoluteScrollPosition: { scrollTop: 800, scrollLeft: 0 },
  });
  assert.equal(renders.length, 1);
  assert.equal(renders[0].preserveScroll, true);
  assert.equal(renders[0].preserveAbsoluteScroll, false,
    'after immediate restoration, refreshed leading content must preserve the visible album instead of old pixels');
  assert.equal(renders[0].absoluteScrollPosition, undefined);
});

test('unmounted gallery may apply its requested mobile return position after data arrives', () => {
  const { context, runtimeRenderView } = createContext();
  const galleryScroll = { scrollTop: 0, scrollLeft: 0 };
  const originalGetElementById = context.document.getElementById.bind(context.document);
  context.document.getElementById = (id) => (
    id === 'albums-scroll' ? galleryScroll : originalGetElementById(id)
  );
  const renders = [];
  context.renderArtistGroups = (options) => renders.push(options);

  runtimeRenderView({
    preserveScroll: true,
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: { scrollTop: 800, scrollLeft: 0 },
  });

  assert.equal(renders.length, 1);
  assert.equal(renders[0].preserveAbsoluteScroll, true);
  assert.deepEqual(renders[0].absoluteScrollPosition, { scrollTop: 800, scrollLeft: 0 });
});


function boundedRootRefreshFixture() {
  const fixture = createContext();
  fixture.context.URL = URL;
  fixture.context.URLSearchParams = URLSearchParams;
  fixture.context.window = { location: { href: 'http://localhost/' } };
  fixture.context.state.view = {
    ...fixture.context.state.view,
    surface_request: 'albums',
    artist_groups: [{ artist: 'A', albums: Array.from({ length: 108 }, (_, i) => ({ key: `old-${i}` })) }],
    album_count: 400,
    gallery_page: { revision: 'old', next_cursor: 'old-108', has_more: true, page_size: 50 },
  };
  fixture.previousView = fixture.context.state.view;
  fixture.start = (options = {}) => fixture.context.fetchAndRender(
    '/view-data?surface=albums&gallery_page_size=50', false,
    { preserveScroll: true, preserveAbsoluteScroll: true, ...options },
  );
  return fixture;
}

function boundedRootRefreshPage(start, length = 50, revision = 'fresh', hasMore = true) {
  return {
    query: '', selected_artist: '', surface_request: 'albums',
    artist_groups: [{ artist: 'A', albums: Array.from({ length }, (_, i) => ({ key: `${revision}-${start + i}` })) }],
    album_count: 300,
    artist_count: 2,
    artists_sidebar: [{ artist: 'A', count: 150 }, { artist: 'B', count: 150 }],
    gallery_page: { revision, next_cursor: hasMore ? `${revision}-${start + length}` : null, has_more: hasMore, page_size: 50 },
  };
}

async function resolveBoundedRootRefreshPage(fixture, index, payload) {
  assert.ok(fixture.pendingRequests[index], `expected bounded page request ${index}`);
  fixture.pendingRequests[index].resolveWith(payload);
  await new Promise(resolve => setImmediate(resolve));
}

function anchoredRefreshGroups(artists) {
  return artists.map(artist => ({
    artist,
    albums: [{ key: `album-${artist}`, name: `Album ${artist}` }],
  }));
}

async function resolveAuthoritativeAnchorRefresh(fixture, artists) {
  // Model the real endpoint's anchor contract: missing artists are errors;
  // an anchored window cannot contain artists preceding its requested start.
  for (let index = 0; index < 5 && fixture.pendingRequests[index]; index += 1) {
    const url = new URL(fixture.pendingRequests[index].url, 'http://localhost');
    const anchor = url.searchParams.get('gallery_anchor_artist');
    if (anchor && !artists.includes(anchor)) {
      await resolveBoundedRootRefreshPage(fixture, index, {
        status: 400, ok: false, error: 'Gallery artist anchor is unavailable.',
      });
    } else {
      const groups = anchoredRefreshGroups(anchor ? artists.slice(artists.indexOf(anchor)) : artists);
      await resolveBoundedRootRefreshPage(fixture, index, {
        ...boundedRootRefreshPage(0, groups.length, 'fresh', false),
        artist_groups: groups,
        artist_count: artists.length,
        album_count: artists.length,
      });
    }
  }
}

test('bounded root refresh retains earlier groups prepended after an artist jump', async () => {
  const f = boundedRootRefreshFixture();
  f.context.state.view.artist_groups = anchoredRefreshGroups(['A', 'B', 'C', 'D']);
  f.context.state.view.gallery_page = {
    ...f.context.state.view.gallery_page,
    anchor_artist: 'C', anchor_group_artist: 'C', has_previous: false,
  };
  // B is the visible album after scrolling upward from the original C jump.
  const visibleAlbumKey = f.context.state.view.artist_groups[1].albums[0].key;
  const request = f.start();
  await resolveAuthoritativeAnchorRefresh(f, ['A', 'B', 'C', 'D']);

  assert.equal(await request, true);
  assert.deepEqual(Array.from(f.context.state.view.artist_groups, group => group.artist), ['A', 'B', 'C', 'D']);
  assert.ok(f.context.state.view.artist_groups.some(group => group.albums.some(album => album.key === visibleAlbumKey)),
    'refresh must retain the currently visible album, not replace it with the old jump window');
  assert.equal(f.calls.showToast.length, 0);
});

test('normal bounded root refresh falls back when the first retained artist is deleted', async () => {
  const f = boundedRootRefreshFixture();
  configureDeletedFirstRootRefresh(f);

  const request = f.start();
  assert.equal(new URL(f.pendingRequests[0].url, 'http://localhost')
    .searchParams.get('gallery_anchor_artist'), 'Deleted');
  await resolveBoundedRootRefreshPage(f, 0, {
    status: 400, ok: false, error: 'Gallery artist anchor is unavailable.',
  });

  assert.equal(new URL(f.pendingRequests[1].url, 'http://localhost')
    .searchParams.get('gallery_anchor_artist'), 'Survivor');
  await resolveBoundedRootRefreshPage(f, 1, survivingRootRefreshPayload());

  assert.equal(await request, true);
  assert.deepEqual(Array.from(f.context.state.view.artist_groups, group => group.artist), ['Survivor']);
  assert.equal(f.calls.applyViewPayload.length, 1);
  assert.equal(f.calls.showToast.length, 0);
});

function configureDeletedFirstRootRefresh(fixture) {
  fixture.context.state.view.artist_groups = anchoredRefreshGroups(['Deleted', 'Survivor']);
  fixture.context.state.view.gallery_page = {
    ...fixture.context.state.view.gallery_page,
    anchor_artist: 'Deleted', anchor_group_artist: 'Deleted',
  };
}

function survivingRootRefreshPayload() {
  const payload = boundedRootRefreshPage(0, 1, 'fresh', false);
  payload.artist_groups = anchoredRefreshGroups(['Survivor']);
  Object.assign(payload.gallery_page, {
    anchor_artist: 'Survivor', anchor_group_artist: 'Survivor', anchor_offset: 0,
  });
  return payload;
}

test('normal bounded root refresh permits one revision restart after deleted-anchor fallback', async () => {
  const f = boundedRootRefreshFixture();
  configureDeletedFirstRootRefresh(f);
  const request = f.start();

  await resolveBoundedRootRefreshPage(f, 0, {
    status: 400, ok: false, error: 'Gallery artist anchor is unavailable.',
  });
  await resolveBoundedRootRefreshPage(f, 1, { status: 409, ok: false });
  assert.equal(new URL(f.pendingRequests[2].url, 'http://localhost')
    .searchParams.get('gallery_anchor_artist'), 'Survivor');
  await resolveBoundedRootRefreshPage(f, 2, survivingRootRefreshPayload());

  assert.equal(await request, true);
  assert.deepEqual(Array.from(f.context.state.view.artist_groups, group => group.artist), ['Survivor']);
  assert.equal(f.calls.applyViewPayload.length, 1);
});

test('normal bounded root refresh falls back after its one revision restart loses the anchor', async () => {
  const f = boundedRootRefreshFixture();
  configureDeletedFirstRootRefresh(f);
  const request = f.start();

  await resolveBoundedRootRefreshPage(f, 0, { status: 409, ok: false });
  assert.equal(new URL(f.pendingRequests[1].url, 'http://localhost')
    .searchParams.get('gallery_anchor_artist'), 'Deleted');
  await resolveBoundedRootRefreshPage(f, 1, {
    status: 400, ok: false, error: 'Gallery artist anchor is unavailable.',
  });
  assert.equal(new URL(f.pendingRequests[2].url, 'http://localhost')
    .searchParams.get('gallery_anchor_artist'), 'Survivor');
  await resolveBoundedRootRefreshPage(f, 2, survivingRootRefreshPayload());

  assert.equal(await request, true);
  assert.deepEqual(Array.from(f.context.state.view.artist_groups, group => group.artist), ['Survivor']);
  assert.equal(f.calls.applyViewPayload.length, 1);
});

test('normal bounded root refresh drops revision recovery after ownership changes', async () => {
  const f = boundedRootRefreshFixture();
  configureDeletedFirstRootRefresh(f);
  const request = f.start();

  await resolveBoundedRootRefreshPage(f, 0, { status: 409, ok: false });
  f.context.state.ui.viewStateRevision += 1;
  await resolveBoundedRootRefreshPage(f, 1, survivingRootRefreshPayload());

  assert.equal(await request, false);
  assert.equal(f.calls.applyViewPayload.length, 0);
});

test('normal bounded root refresh aborts deleted-anchor fallback with its request owner', async () => {
  const f = boundedRootRefreshFixture();
  configureDeletedFirstRootRefresh(f);
  const request = f.start();

  await resolveBoundedRootRefreshPage(f, 0, {
    status: 400, ok: false, error: 'Gallery artist anchor is unavailable.',
  });
  f.context.claimLocalViewStateNavigation();
  assert.equal(f.pendingRequests[1].options.signal.aborted, true);
  await resolveBoundedRootRefreshPage(f, 1, survivingRootRefreshPayload());

  assert.equal(await request, false);
  assert.equal(f.calls.applyViewPayload.length, 0);
});

test('bounded root refresh survives rename of the original jump artist', async () => {
  const f = boundedRootRefreshFixture();
  // Optimistic reconciliation has replaced D with F; E remains visible.
  // The historical jump metadata is deliberately still D.
  f.context.state.view.artist_groups = anchoredRefreshGroups(['E', 'F']);
  f.context.state.view.gallery_page = {
    ...f.context.state.view.gallery_page, anchor_artist: 'D', anchor_group_artist: 'D',
  };
  const request = f.start();
  await resolveAuthoritativeAnchorRefresh(f, ['E', 'F']);

  assert.equal(await request, true, 'a deleted historical anchor must not fail the refreshed gallery');
  assert.equal(f.calls.applyViewPayload.length, 1, 'the authoritative replacement must actually apply');
  assert.deepEqual(Array.from(f.context.state.view.artist_groups, group => group.artist), ['E', 'F']);
  assert.equal(f.context.state.view.artist_groups[0].albums[0].key, 'album-E');
  assert.equal(f.calls.showToast.length, 0);
});

test('bounded root refresh accepts authoritative terminal shrink without fetching the whole catalog', async () => {
  const f = boundedRootRefreshFixture();
  const request = f.start();
  await resolveBoundedRootRefreshPage(f, 0, boundedRootRefreshPage(0, 12, 'fresh', false));
  assert.equal(await request, true);
  assert.equal(f.pendingRequests.length, 1);
  assert.equal(f.context.state.view.artist_groups[0].albums.length, 12);
});

for (const mode of ['normal navigation', 'search', 'selected artist']) {
  test(`bounded root refresh leaves ${mode} single-page behavior unchanged`, async () => {
    const f = boundedRootRefreshFixture();
    let request;
    if (mode === 'normal navigation') request = f.start({ preserveScroll: false, preserveAbsoluteScroll: false });
    else {
      const key = mode === 'search' ? 'query' : 'selected_artist';
      f.context.state.view[key] = 'Devin';
      request = f.context.fetchAndRender(`/view-data?${key === 'query' ? 'q' : 'artist'}=Devin`, false, { preserveScroll: true });
    }
    await resolveBoundedRootRefreshPage(f, 0, boundedRootRefreshPage(0));
    assert.equal(await request, true);
    assert.equal(f.pendingRequests.length, 1);
  });
}

for (const change of ['category', 'scope', 'startup']) {
  test(`bounded root refresh keeps changed ${change} single-page loading`, async () => {
    const f = boundedRootRefreshFixture();
    f.context.state.view.gallery_scope = 'all';
    f.context.state.view.visible_library_categories = ['main_library'];
    f.context.state.view.gallery_page_scope = { gallery_scope: 'all', visible_library_categories: ['main_library'] };
    const scope = change === 'scope' ? 'main' : 'all';
    const category = change === 'category' ? 'hoard' : 'main_library';
    const request = f.context.fetchAndRender(
      `/view-data?surface=albums&gallery_scope=${scope}&category=${category}&gallery_page_size=50`,
      false, { preserveScroll: true, preserveAbsoluteScroll: true, ...(change === 'startup' ? { startupRefresh: true } : {}) },
    );
    await resolveBoundedRootRefreshPage(f, 0, boundedRootRefreshPage(0));
    assert.equal(await request, true);
    assert.equal(f.pendingRequests.length, 1);
    assert.equal(f.context.state.view.artist_groups[0].albums.length, 50);
  });
}

test('search progress belongs to the latest request and clears on failure', async () => {
  const { context, pendingRequests } = createContext();
  const first = context.fetchAndRender('/view-data?q=Devin', false, { showSearchProgress: true, preserveScroll: true });
  assert.equal(context.state.ui.pendingGallerySearch, true);
  const second = context.fetchAndRender('/view-data?q=Neal', false, { showSearchProgress: true, preserveScroll: true });
  pendingRequests[0].resolveWith({ query: 'Devin' });
  await first;
  assert.equal(context.state.ui.pendingGallerySearch, true, 'superseded completion must not dismiss the current search');
  pendingRequests[1].rejectWith(new Error('search failed'));
  await assert.rejects(second, /search failed/);
  assert.equal(context.state.ui.pendingGallerySearch, false);
  assert.equal(context.state.ui.pendingViewTransition, false);
});

test('status changes that only add or remove actions never refetch Problematic Files during a warm open', async () => {
  // The /status payload now offers catalogue.enrichment.request only while enrichment
  // runs (5fc852c6); such a change must not add a summary request to a warm Settings open.
  const fixture = watcherRefreshFixture();
  const utility = fixture.context.state.utility;
  const healthy = { state: 'healthy', problems: [] };
  const observeStatus = async (extra) => {
    const requestIndex = fixture.pendingRequests.length;
    const pending = fixture.context.pollStatus();
    fixture.pendingRequests[requestIndex].resolveWith({ inventory_mutation_revision: 12, watcher_health: healthy, ...extra });
    await pending;
  };
  await observeStatus({});
  assert.deepEqual(fixture.refreshes, [], 'the first observation is a baseline');

  // A warm open is in flight: its own first-page and complete requests own the list.
  utility.loading = true;
  utility.loadPromise = Promise.resolve(['open summary']);
  await observeStatus({ allowed_actions: { 'library.loops.create': true, 'catalogue.enrichment.request': true } });
  await observeStatus({ allowed_actions: { 'library.loops.create': true } });
  utility.loading = false;
  utility.loadPromise = null;
  await observeStatus({ allowed_actions: { 'library.loops.create': true, 'catalogue.enrichment.request': true } });
  await observeStatus({ musicbrainz_enrichment: { state: 'running', queued: 3 } });

  assert.deepEqual(fixture.refreshes, [], 'only inventory or watcher-health changes refresh the list');
});

test('a live library change refreshes the view and the open album now, even without a newer inventory revision', async () => {
  const { context, calls, pendingRequests } = createContext();
  const scheduled = [];
  const modalRefreshes = [];
  context.scheduleBrowserTimeout = (callback, delayMs) => { scheduled.push({ callback, delayMs }); return scheduled.length; };
  context.refreshOpenTrackModalAfterInventoryMutation = async () => { modalRefreshes.push(true); return true; };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.state.view.artist_groups = [{ artist: 'Artist', albums: [{ key: 'album', name: 'Old cover' }] }];
  const status = { scan_in_progress: false, relations_in_progress: false, covers_in_progress: false, inventory_mutation_revision: 12 };
  context.state.status = { ...status };
  context.state.ui.appliedViewInventoryMutationRevision = 12;
  context.state.utility.loaded = false;

  context.requestLibraryChangeViewRefresh();

  assert.equal(context.state.ui.pendingInventoryMutationViewRefresh, true);
  assert.deepEqual(scheduled.map(({ delayMs }) => delayMs), [0], 'the next status read is due now');
  const poll = scheduled[0].callback();
  pendingRequests[0].resolveWith({ ...status });
  for (let attempt = 0; attempt < 10 && pendingRequests.length < 2; attempt += 1) await flushMicrotasks();
  assert.equal(pendingRequests.length, 2, 'the unchanged revision still refreshes the current view');
  pendingRequests[1].resolveWith({
    ...context.state.view,
    inventory_mutation_revision: 12,
    artist_groups: [{ artist: 'Artist', albums: [{ key: 'album', name: 'New cover' }] }],
  });
  await poll;
  await flushMicrotasks();

  assert.deepEqual(calls.consoleErrors, []);
  assert.equal(context.state.view.artist_groups[0].albums[0].name, 'New cover');
  assert.equal(modalRefreshes.length, 1);
  assert.equal(context.state.ui.pendingInventoryMutationViewRefresh, false);
  assert.equal(context.state.ui.pendingLiveChangeModalRefresh, false);
});

test('a live inventory change drops only album details older than the revision it names', () => {
  // FTC-TAGS-009/020: this tab's own save announces its revision; details fetched after it stay.
  const { context } = createContext();
  const invalidated = [];
  context.scheduleBrowserTimeout = () => 1;
  context.invalidateAllHydratedTrackModalAlbumDetails = (throughRevision, albumKeys) => {
    invalidated.push([throughRevision, [...albumKeys]]);
  };
  context.state.utility.loaded = false;

  context.requestLibraryChangeViewRefresh(13, ['old-key', 'new-key']);
  context.requestLibraryChangeViewRefresh();

  assert.deepEqual(invalidated, [[13, ['old-key', 'new-key']], [Infinity, []]],
    'rated albums are named; without a named revision every cached album still goes');
});

// Request-capture contracts (tests/ci/bounded-interactions.json): the real refresh runtime, with the
// real view URL helpers, records every request; each must hit its owned endpoint, once per action.
const { assertRequestOwnership } = require('../helpers/bounded-interaction-counter');
const { useRealViewUrls } = require('../helpers/gallery-refresh-context');
const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');

const settleRequests = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise(setImmediate); };
const requestShape = (url) => {
  const parsed = new URL(url, 'http://localhost');
  return [parsed.pathname, ...['artist', 'q', 'gallery_cursor', 'gallery_page_direction'].map(name => parsed.searchParams.get(name))];
};

function capturedGallery(respond) {
  const fixture = createContext();
  const { context } = fixture;
  useRealViewUrls(context);
  const scroll = { scrollTop: 0, clientHeight: 500, scrollHeight: 1000 };
  const getElementById = context.document.getElementById;
  context.document.getElementById = id => (id === 'albums-scroll' ? scroll : getElementById(id));
  const timers = [];
  context.setTimeout = (callback) => { timers.push(callback); return timers.length; };
  context.clearTimeout = () => {};
  const capture = createRequestCapture(respond);
  context.fetch = capture.fetch;
  return { ...fixture, timers, capture };
}

// One contract pass: the requests `action` sent and the work it measured.
async function capturedPass(gallery, action) {
  const before = gallery.capture.requests.length;
  const metrics = await gallery.capture.counter.measure(action);
  return { requests: gallery.capture.urls().slice(before), metrics };
}

function retainedRootView(albums) {
  return {
    surface_request: 'albums', query: '', selected_artist: '',
    artist_groups: Array.from({ length: albums }, (_, index) => ({ artist: `Artist ${String(index).padStart(5, '0')}`, albums: [{ key: `album-${index}` }] })),
    gallery_page: { next_cursor: 'next-1', previous_cursor: 'previous-1', has_more: true, has_previous: true, revision: 'r1' },
  };
}

const rootPage = { artist_groups: [{ artist: 'Zed', albums: [{ key: 'zed' }] }], gallery_page: { revision: 'r1', has_more: false, has_previous: false } };

test('request capture: gallery navigation fetches its own endpoint once and dispatches one queued view', async () => {
  const id = 'js:runtime/gallery-refresh-and-status.js#fetchAndRender';
  await measureInteractionContract(id, {
    setup(repeats) {
      const session = { repeats, pendingAnswers: 0 };
      session.gallery = capturedGallery(url => (new URL(url, 'http://localhost').searchParams.get('q') === 'pending' && session.pendingAnswers++ === 0
        ? jsonResponse({ code: 'search_projection_pending' }, { status: 503 })
        : jsonResponse({ artist_groups: [], payload_tier: 'full' })));
      return session;
    },
    async act(session) {
      const { gallery, repeats } = session;
      const { context, timers } = gallery;
      session.pendingAnswers = 0;
      const pass = await capturedPass(gallery, async () => {
        await context.fetchAndRender('/');
        const artist = context.fetchAndRender('/?artist=Neal+Morse');
        const duplicates = Array.from({ length: repeats }, () => context.fetchAndRender('/?artist=Neal+Morse'));
        const queued = context.fetchAndRender('/?q=queued', true, { interruptCurrent: false });
        await Promise.all([artist, ...duplicates, queued]);
        await settleRequests();
        const pending = context.fetchAndRender('/?q=pending');
        await settleRequests();
        timers.shift()();
        await pending;
      });
      assert.deepEqual(pass.requests.map(requestShape), [
        ['/home-data', null, null, null, null], ['/view-data', 'Neal Morse', null, null, null],
        ['/view-data', null, 'queued', null, null], ['/view-data', null, 'pending', null, null], ['/view-data', null, 'pending', null, null],
      ]);
      assertRequestOwnership(pass.requests.slice(0, 1), { allowed: ['/home-data'], forbidden: ['/view-data'] }, 'Home');
      return pass;
    },
  });
});

test('request capture: browsing scanned results requests the root gallery once, however often it is pressed', async () => {
  const id = 'js:runtime/gallery-refresh-and-status.js#browseScannedLibrarySnapshot';
  const scannedRoot = { surface: { active: 'albums' }, artist_groups: [{ artist: 'Broadcast', albums: [{ key: 'tender-buttons' }] }], album_count: 1 };
  const pressRepeatedly = async ({ context }, presses) => {
    await Promise.all(Array.from({ length: presses }, () => context.browseScannedLibrarySnapshot()));
    await settleRequests();
  };
  await measureInteractionContract(id, {
    // The scanned gallery is already shown from the browse cache while scan work continues: nothing to load.
    async alreadyShown(presses) {
      const gallery = capturedGallery(() => jsonResponse(scannedRoot));
      gallery.context.getReusableRootBrowseView = () => JSON.parse(JSON.stringify(scannedRoot));
      gallery.context.state.status = { ...gallery.context.state.status, scan_in_progress: true };
      await pressRepeatedly(gallery, presses);
      return { requests: gallery.capture.urls() };
    },
    setup: presses => ({ gallery: capturedGallery(() => jsonResponse(scannedRoot)), presses }),
    async act({ gallery, presses }) {
      const pass = await capturedPass(gallery, () => pressRepeatedly(gallery, presses));
      assert.deepEqual(pass.requests.map(url => new URL(url, 'http://localhost').pathname), ['/view-data']);
      return pass;
    },
  });
});

test('request capture: startup hydration follow-ups dispatch one request after busy retries', async () => {
  const id = 'js:runtime/gallery-refresh-and-status.js#runDispatch';
  await measureInteractionContract(id, {
    setup(busyRetries) {
      const gallery = capturedGallery(() => jsonResponse({ artist_groups: [], payload_tier: 'full' }));
      const retries = [];
      gallery.context.scheduleBrowserTimeout = (callback) => { retries.push(callback); return retries.length; };
      return { busyRetries, gallery, retries };
    },
    async act({ busyRetries, gallery, retries }) {
      const { context } = gallery;
      const pass = await capturedPass(gallery, async () => {
        for (const [endpoint, view] of [['/home-data', {}], ['/view-data?payload_tier=sidebar&artist=Broadcast', { selected_artist: 'Broadcast' }]]) {
          context.state.view = { ...context.state.view, query: '', selected_artist: '', ...view };
          context.queueStartupHydrationFollowup(endpoint, {
            startupHydrationTier: view.selected_artist ? 'sidebar' : 'full',
            ...(view.selected_artist ? { retainMountedSelectedViewState: { ...context.state.view } } : {}),
          });
          context.state.busy = true;
          context.dispatchStartupHydrationFollowup(context.state.ui.pendingStartupHydrationFollowup);
          await settleRequests();
          for (let retry = 1; retry < busyRetries; retry += 1) {
            retries.shift()();
            await settleRequests();
          }
          context.state.busy = false;
          retries.shift()();
          await settleRequests();
        }
      });
      assert.deepEqual(pass.requests, ['/home-data', '/view-data?payload_tier=sidebar&artist=Broadcast']);
      return pass;
    },
  });
});

test('request capture: root gallery scrolling requests one /view-data cursor page per direction', async () => {
  for (const [id, load, cursor, direction] of [
    ['js:runtime/gallery-refresh-and-status.js#loadNextRootGalleryPage', 'loadNextRootGalleryPage', 'next-1', null],
    ['js:runtime/gallery-refresh-and-status.js#loadPreviousRootGalleryPage', 'loadPreviousRootGalleryPage', 'previous-1', 'previous'],
  ]) {
    await measureInteractionContract(id, {
      setup: albums => ({ albums, gallery: capturedGallery(() => jsonResponse(rootPage)) }),
      async act({ albums, gallery }) {
        gallery.context.state.view = retainedRootView(albums);
        const pass = await capturedPass(gallery, () => Promise.all(Array.from({ length: 5 }, () => gallery.context[load]())));
        assert.deepEqual(pass.requests.map(requestShape), [['/view-data', null, null, cursor, direction]], load);
        const params = new URL(pass.requests[0], 'http://localhost').searchParams;
        assert.equal(params.get('gallery_page_size'), '50');
        assert.equal(params.get('omit_sidebar'), '1');
        return pass;
      },
    });
  }
});

test('request capture: a pending gallery projection retries the same page once per second until cancelled', async () => {
  for (const id of [
    'js:runtime/gallery-refresh-and-status.js#fetchGalleryViewResponse',
    'js:runtime/pending-projection-fetch.js#fetchRetryingPendingProjection',
  ]) {
    await measureInteractionContract(id, {
      setup(albums) {
        const session = { albums, answers: 0 };
        session.gallery = capturedGallery(() => (session.answers++ < 2
          ? jsonResponse({ code: 'gallery_projection_pending' }, { status: 503 })
          : jsonResponse(rootPage)));
        return session;
      },
      act: session => capturedPass(session.gallery, async () => {
        const { albums, gallery } = session;
        gallery.timers.length = 0;
        session.answers = 0;
        gallery.context.state.view = retainedRootView(albums);
        const before = gallery.capture.requests.length;
        const load = gallery.context.loadNextRootGalleryPage();
        await settleRequests();
        gallery.timers.shift()();
        await settleRequests();
        gallery.timers.shift()();
        assert.equal(await load, true);
        const [first, ...retries] = gallery.capture.urls().slice(before);
        assert.deepEqual(retries, [first, first], 'retries repeat the same page request');
        // A cancelled continuation stops retrying without another request.
        gallery.context.state.view = retainedRootView(albums);
        session.answers = 0;
        const cancelled = gallery.context.loadNextRootGalleryPage();
        await settleRequests();
        gallery.context.cancelRootGalleryPageRequest();
        assert.equal(await cancelled, false);
        assert.equal(gallery.timers.length, 1, 'the cancelled retry timer never fires');
      }),
    });
  }
});

// Root refreshes after a catalog change reload one anchored window around the visible album; pages
// outside it reload through their cursors when scrolled to.
const rootRefreshUrl = '/view-data?surface=albums&gallery_scope=all&gallery_page_size=50';
const viewportArtist = index => `Artist ${String(index).padStart(5, '0')}`;

function rootWindowPayload(anchorIndex, counter) {
  const first = Math.max(0, anchorIndex - 16);
  const groups = Array.from({ length: 50 }, (_, offset) => ({
    artist: viewportArtist(first + offset), albums: [{ key: `album-${first + offset}` }],
  }));
  counter?.count('responseRows', groups.length);
  return {
    artist_groups: groups, payload_tier: 'full',
    gallery_page: {
      revision: 'r2', has_more: true, next_cursor: 'after-window',
      has_previous: first > 0, previous_cursor: first > 0 ? 'before-window' : null,
      anchor_artist: viewportArtist(anchorIndex), anchor_offset: anchorIndex, anchor_group_artist: viewportArtist(anchorIndex),
    },
  };
}

const ROOT_SECTION_HEIGHT = 300;

function deepRootRefresh(albums, visibleIndex, respond, scrollTop = visibleIndex * ROOT_SECTION_HEIGHT) {
  const gallery = capturedGallery(respond);
  gallery.context.state.view = { ...retainedRootView(albums), gallery_scope: 'all' };
  gallery.context.virtualGrid = { captureScrollAnchor: () => ({ albumKey: `album-${visibleIndex}`, offsetTop: 24 }) };
  gallery.context.document.getElementById('albums-scroll').scrollTop = scrollTop;
  return gallery;
}

const anchorOf = url => new URL(url, 'http://localhost').searchParams.get('gallery_anchor_artist');

test('preserveScroll root refresh deep inside the first artist anchors at that artist', async () => {
  const gallery = deepRootRefresh(2000, 0, () => jsonResponse(rootWindowPayload(0)), 900);
  assert.equal(await gallery.context.fetchAndRender(rootRefreshUrl, false, { preserveScroll: true }), true);
  assert.deepEqual(gallery.capture.urls().map(anchorOf), [viewportArtist(0)]);
});

test('preserveScroll root refresh without a captured album anchors at the artist on screen', async () => {
  const gallery = deepRootRefresh(2000, 1200, () => jsonResponse(rootWindowPayload(1200)));
  const galleryMainPath = path.join(path.dirname(helperPath), 'gallery-main-interactions.js');
  vm.runInContext(fs.readFileSync(galleryMainPath, 'utf8'), gallery.context, { filename: galleryMainPath });
  gallery.context.virtualGrid = {
    captureScrollAnchor: () => null,
    sectionHeaderHeight: 40,
    sections: gallery.context.state.view.artist_groups.map((group, index) => ({ kind: 'artist', group, top: index * ROOT_SECTION_HEIGHT })),
  };
  gallery.context.document.getElementById('albums-scroll').scrollTop = 1200 * ROOT_SECTION_HEIGHT + 100;
  assert.equal(await gallery.context.fetchAndRender(rootRefreshUrl, false, { preserveScroll: true }), true);
  assert.deepEqual(gallery.capture.urls().map(anchorOf), [viewportArtist(1200)]);
});

test('preserveScroll root refresh reloads only the window on screen', async () => {
  const gallery = deepRootRefresh(20000, 12000, url => jsonResponse(rootWindowPayload(12000)));
  assert.equal(await gallery.context.fetchAndRender(rootRefreshUrl, false, { preserveScroll: true }), true);
  assert.deepEqual(gallery.capture.urls().map(anchorOf), [viewportArtist(12000)]);
  const groups = gallery.context.state.view.artist_groups;
  assert.equal(groups.length, 50, 'pages outside the window are not retained');
  assert.ok(groups.some(group => group.albums[0].key === 'album-12000'), 'the visible album stays loaded');
  assert.equal(gallery.context.state.view.gallery_page.previous_cursor, 'before-window');
  assert.equal(gallery.calls.renderView.length, 1);
  assert.equal(gallery.calls.renderView[0].preserveScroll, true);
});

test('preserveScroll root window refresh asks the gallery to hold its scroll offset', async () => {
  const gallery = deepRootRefresh(20000, 12000, () => jsonResponse(rootWindowPayload(12000)));
  assert.equal(await gallery.context.fetchAndRender(rootRefreshUrl, false, { preserveScroll: true }), true);
  assert.equal(gallery.calls.renderView.length, 1);
  assert.equal(gallery.calls.renderView[0].holdGalleryScrollTop, true);
});

test('preserveScroll refresh outside the root window does not hold space above the gallery', async () => {
  const gallery = deepRootRefresh(2000, 0, () => jsonResponse(rootWindowPayload(0)));
  assert.equal(await gallery.context.fetchAndRender(`${rootRefreshUrl}&q=Artist`, false, { preserveScroll: true }), true);
  assert.equal(gallery.calls.renderView[0].holdGalleryScrollTop, undefined);
});

test('preserveScroll root refresh at the top of the gallery stays an unanchored first page', async () => {
  const gallery = deepRootRefresh(2000, 0, () => jsonResponse(rootWindowPayload(0)));
  assert.equal(await gallery.context.fetchAndRender(rootRefreshUrl, false, { preserveScroll: true }), true);
  assert.deepEqual(gallery.capture.urls().map(anchorOf), [null]);
});

test('preserveScroll root refresh anchors at the nearest surviving neighbour of a deleted visible artist', async () => {
  const gallery = deepRootRefresh(2000, 1200, url => (anchorOf(url) === viewportArtist(1200)
    ? jsonResponse({ ok: false, error: 'Gallery artist anchor is unavailable.' }, { status: 400 })
    : jsonResponse(rootWindowPayload(1201))));
  assert.equal(await gallery.context.fetchAndRender(rootRefreshUrl, false, { preserveScroll: true }), true);
  assert.deepEqual(gallery.capture.urls().map(anchorOf), [viewportArtist(1200), viewportArtist(1201)]);
});

test('a superseded root window refresh neither applies nor repaints', async () => {
  let answer;
  const gallery = deepRootRefresh(2000, 1200, () => new Promise((resolve) => { answer = resolve; }));
  const mounted = gallery.context.state.view;
  const refresh = gallery.context.fetchAndRender(rootRefreshUrl, false, { preserveScroll: true });
  await settleRequests();
  gallery.context.state.ui.viewStateRevision += 1;
  answer(jsonResponse(rootWindowPayload(1200)));
  assert.equal(await refresh, false);
  assert.equal(gallery.context.state.view, mounted);
  assert.equal(gallery.calls.applyViewPayload.length, 0);
  assert.equal(gallery.calls.renderView.length, 0);
});

test('request capture: catalog-change recovery requests one window at any scroll depth', async () => {
  const id = 'js:runtime/gallery-refresh-and-status.js#fetchArtist';
  const recovery = {
    setup(albums) {
      const session = { albums, visible: Math.floor(albums * 0.6) };
      session.gallery = deepRootRefresh(albums, session.visible, (url) => {
        if (session.cursorConflict && new URL(url, 'http://localhost').searchParams.has('gallery_cursor')) {
          session.cursorConflict = false;
          return jsonResponse({ restart_required: true }, { status: 409 });
        }
        return jsonResponse(rootWindowPayload(session.visible, session.gallery.capture.counter));
      });
      session.gallery.context.virtualGrid.getUserScrollIntentGeneration = () => 0;
      return session;
    },
    async act(session) {
      const { albums, gallery, visible } = session;
      const { context } = gallery;
      session.cursorConflict = true;
      const pass = await capturedPass(gallery, async () => {
        context.state.view = { ...retainedRootView(albums), gallery_scope: 'all' };
        assert.equal(await context.loadNextRootGalleryPage(), true, 'continuation conflict recovers');
        context.state.view = { ...retainedRootView(albums), gallery_scope: 'all' };
        assert.equal(await context.fetchAndRender(rootRefreshUrl, false, { preserveScroll: true }), true);
      });
      assert.deepEqual(pass.requests.map(anchorOf), [null, viewportArtist(visible), viewportArtist(visible)]);
      return pass;
    },
  };
  const midsize = await recovery.act(recovery.setup(2000));
  assert.deepEqual([midsize.requests.length, midsize.metrics.responseRows], [3, 100]);
  await measureInteractionContract(id, recovery);
});

// A completed tag save whose canonical albums must come from the server refreshes the root window
// on screen once, whatever the scroll depth, and asks the gallery to hold the scroll offset.
test('request capture: a post-save root refresh requests one window and holds the scroll at any scroll depth', async () => {
  const id = 'js:runtime/utility-list-builders.js#watchSaveTask';
  await measureInteractionContract(id, {
    setup(albums) {
      const visible = Math.floor(albums * 0.6);
      const gallery = deepRootRefresh(albums, visible, () => jsonResponse({
        ...rootWindowPayload(visible, gallery.capture.counter), inventory_mutation_revision: 7,
      }));
      const { context } = gallery;
      const renderView = context.renderView;
      vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'tag-editor-and-optimistic-updates.js'), 'utf8'), context);
      vm.runInContext(tagMutationSource, context);
      context.renderView = renderView;
      context.rememberCurrentRuntimeAlbumCoverAuthority = () => {};
      return { gallery, visible };
    },
    async act({ gallery, visible }, pass) {
      const { context } = gallery;
      const renders = gallery.calls.renderView.length;
      const originalAlbum = { key: `album-${visible}`, name: 'Album', album_artist: viewportArtist(visible), tracks: [] };
      const saved = await capturedPass(gallery, () => context.watchSaveTask(`saved-tags-${pass}`, {
        originalAlbum,
        terminalPayload: {
          ok: true, task_id: `saved-tags-${pass}`, status: 'completed',
          requires_view_refresh: true, updated_albums: [], inventory_mutation_revision: 7,
        },
      }));
      assert.deepEqual(saved.requests.map(anchorOf), [viewportArtist(visible)]);
      assert.equal(gallery.calls.renderView.length, renders + 1);
      assert.equal(gallery.calls.renderView.at(-1).holdGalleryScrollTop, true);
      assert.equal(context.state.view.artist_groups.length, 50, 'only the refreshed window is applied');
      return saved;
    },
  });
});

const { countedCollection, measureScalePair } = require('../helpers/bounded-interaction-counter');

// A loaded root gallery of `artistCount` counted artist groups whose timers run
// only when the test fires them.
function timedGallery(artistCount, respond) {
  const gallery = capturedGallery(respond);
  const { context } = gallery;
  const { counter } = gallery.capture;
  const groups = Array.from({ length: artistCount }, (_, index) => ({ artist: viewportArtist(index), albums: [{ key: `album-${index}` }] }));
  context.state.view = { ...context.state.view, query: '', selected_artist: '', artist_groups: countedCollection(groups, counter) };
  const scheduled = [];
  context.scheduleBrowserTimeout = (callback) => { counter.count('timers'); scheduled.push(callback); return scheduled.length; };
  context.renderView = () => counter.count('renderCommits');
  context.renderLibraryLoader = () => counter.count('renderCommits');
  const fireNext = async () => {
    const result = scheduled.shift()();
    await settleRequests();
    return result;
  };
  return { ...gallery, counter, fireNext, scheduled };
}

const idleStatus = {
  scan_in_progress: false,
  relations_in_progress: false,
  covers_in_progress: false,
  inventory_mutation_revision: 7,
  scan_generation: 3,
  allowed_actions: { 'catalogue.enrichment.request': true },
  watcher_health: { state: 'ok', problems: [] },
};

const MUSICBRAINZ_STATUS_URL = '/api/musicbrainz/artists/status';

// The artist status route's revision contract: the body names every artist
// needing attention, and a request holding the current revision gets a bodiless 304.
function musicBrainzStatusServer(artistCount, counter) {
  const artists = Array.from({ length: artistCount }, (_, index) => ({
    local_artist_id: index, local_artist_name: viewportArtist(index), gallery_artist: viewportArtist(index),
    match_state: null, problem_occurrence_id: index, unresolved_reason: 'MBID: Multiple matches',
  }));
  const body = JSON.stringify({ artists });
  const revision = `"${artistCount}-${body.length}"`;
  return (options = {}) => {
    const unchanged = options.headers?.['If-None-Match'] === revision;
    counter.count('responseBytes', unchanged ? 0 : body.length);
    counter.count('responseRows', unchanged ? 0 : artists.length);
    return Promise.resolve({
      ok: !unchanged,
      status: unchanged ? 304 : 200,
      headers: { get: name => (name.toLowerCase() === 'etag' ? revision : null) },
      json: async () => JSON.parse(body),
    });
  };
}

// The status poller with the real status indicator and owner-only MusicBrainz
// repair state for every library artist.
const PROBLEMATIC_LIST_URL = '/utilities/problematic-files?limit=50';

function statusPollGallery(artistCount, problematicIndex = { revision: 'r1', inProgress: true }) {
  let artistStatus = null;
  // The open Problematic Files list answers at the index's current revision.
  const gallery = timedGallery(artistCount, (url, options) => {
    if (url === MUSICBRAINZ_STATUS_URL) return artistStatus(options);
    if (url === PROBLEMATIC_LIST_URL) return jsonResponse({ items: [], index_revision: problematicIndex.revision });
    return jsonResponse({
      ...idleStatus,
      problematic_index_in_progress: problematicIndex.inProgress,
      problematic_index_revision: problematicIndex.revision,
    });
  });
  const { context, counter } = gallery;
  artistStatus = musicBrainzStatusServer(artistCount, counter);
  for (const name of ['gallery-main-components.js', 'status-ui-helpers.js']) {
    const sourcePath = path.join(path.dirname(helperPath), name);
    vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  }
  context.applyStatusPayload = payload => (context.state.status = { ...payload });
  // The indicator's menu and hover snapshot need a real document; count their presentation instead.
  context.syncStatusContextMenu = () => counter.count('domMutations');
  context.ensureStatusIndicatorHoverSnapshotBehavior = () => {};
  context.virtualGrid = { render: () => counter.count('renderCommits') };
  // An open Problematic Files list, read at the index revision before the first poll; a reload is its request.
  context.state.utility.loaded = true;
  context.state.utility.problematicIndexRevision = problematicIndex.revision;
  context.loadProblematicFiles = async () => {
    const data = await (await context.fetch(PROBLEMATIC_LIST_URL)).json();
    context.state.utility.problematicIndexRevision = data.index_revision;
    return [];
  };
  const musicBrainz = vm.runInContext('galleryArtistMusicBrainzStatus', context);
  // Any walk over the held per-artist state is counted.
  const countArtistStates = () => {
    musicBrainz.byArtist = new Map(Array.from(musicBrainz.byArtist, ([key, value]) => [key, {
      problem: value.problem,
      get state() { counter.count('itemsVisited'); return value.state; },
    }]));
  };
  return { ...gallery, countArtistStates, musicBrainz, problematicIndex };
}

test('BI an unchanged status poll does no presentation or library work at production scale', async () => {
  const unchangedPoll = async (artistCount) => {
    const {
      capture, context, countArtistStates, counter, fireNext, musicBrainz, problematicIndex, scheduled,
    } = statusPollGallery(artistCount);
    context.scheduleStatusPoll(0);
    await fireNext();
    assert.equal(context.state.status.inventory_mutation_revision, 7, 'the first poll applies the status');
    assert.equal(musicBrainz.byArtist.size, artistCount, 'the first artist status read loads every artist');
    countArtistStates();
    musicBrainz.loadedAt = 0; // The artist status refresh interval has elapsed.
    const counts = await counter.measure(fireNext);
    assert.deepEqual(capture.urls(), ['/status', MUSICBRAINZ_STATUS_URL, '/status', MUSICBRAINZ_STATUS_URL]);
    const [, first, , repeated] = capture.requests;
    assert.equal(first.options.headers['If-None-Match'], undefined);
    assert.equal(repeated.options.headers['If-None-Match'], musicBrainz.revision, 'the poll sends its held revision');
    assert.equal(musicBrainz.byArtist.size, artistCount, 'an unchanged answer keeps the held status');
    assert.equal(scheduled.length, 1, 'the poll schedules its next read');
    // FTC-UTIL-PROBLEMS-014: while changes stay pending (a scan holds them) the open list is not read again;
    // each evaluation that moves the index revision reads it once, the last one included.
    const listReads = () => capture.urls().filter((url) => url === PROBLEMATIC_LIST_URL).length;
    const pollTimes = async (times) => { for (let poll = 0; poll < times; poll += 1) await fireNext(); };
    await pollTimes(3);
    assert.equal(listReads(), 0, 'an unchanged index revision never reads the open list');
    problematicIndex.revision = 'r2';
    await pollTimes(3);
    assert.equal(listReads(), 1, 'an evaluation reads the open list once');
    problematicIndex.revision = 'r3';
    problematicIndex.inProgress = false;
    await pollTimes(3);
    assert.equal(listReads(), 2, 'the last evaluation, with nothing left waiting, reads it once more');
    return { ...counts, problematicListReads: listReads() };
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/gallery-refresh-and-status.js#scheduleStatusPoll',
    small: 20,
    large: 14000,
    run: unchangedPoll,
    budgets: { requests: 2, responseBytes: 0, responseRows: 0, itemsVisited: 0, renderCommits: 0, domMutations: 0, timers: 1 },
    growth: { metric: 'responseBytes', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

test('BI an applied refresh redraws the open artist panel with one frame and one pass over the loaded artists', async () => {
  const redraw = async (artistCount) => {
    const { context, counter } = timedGallery(artistCount, () => { counter.count('requests'); return jsonResponse({}); });
    const button = path.join(path.dirname(helperPath), '..', 'button-component.js');
    context.ButtonComponent = require(button);
    for (const name of ['markup-format-helpers.js', 'gallery-main-state.js', 'artist-biography.js', 'gallery-main-interactions.js', 'gallery-main-components.js']) {
      const sourcePath = path.join(path.dirname(helperPath), name);
      vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
    }
    const artist = viewportArtist(artistCount - 1);
    let markup = '';
    const overlay = {
      setAttribute() {}, contains: () => false, querySelector: () => null, querySelectorAll: () => [],
      set innerHTML(html) { counter.count('domMutations'); markup = html; },
    };
    context.document.querySelector = (selector) => (selector === '[data-artist-info-overlay]' ? overlay : null);
    context.testPanel = { key: `artist:${artist}`, anchor: { dataset: { artist }, isConnected: true }, surface: overlay };
    vm.runInContext(`galleryMainSurfaceController = createAnchoredSurfaceController();
      galleryMainSurfaceController.activate(testPanel);`, context);
    let frame = null;
    context.scheduleBrowserAnimationFrame = (callback) => { counter.count('animationFrames'); frame = callback; return 1; };
    context.state.view.artist_groups[artistCount - 1].artist_musicbrainz = { country: 'FI', genres: ['art rock'] };

    const counts = await counter.measure(() => {
      context.redrawArtistInfoAfterRefresh(context.captureOpenGalleryArtistInfo());
      frame();
    });
    assert.match(markup, /Finland/);
    assert.match(markup, /art rock/);
    const repeated = await counter.measure(() => {
      context.redrawArtistInfoAfterRefresh(context.captureOpenGalleryArtistInfo());
      frame();
    });
    assert.ok(repeated.itemsVisited <= 1, 'the same view is not walked again');
    return counts;
  };
  await measureScalePair({
    id: 'js:runtime/gallery-refresh-and-status.js#redrawArtistInfoAfterRefresh',
    small: 50,
    large: 500,
    run: redraw,
    budgets: { itemsVisited: 502, animationFrames: 1, domMutations: 1, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 450 },
  });
});

// Startup hydration waits for a busy foreground view by retrying its follow-up.
async function busyStartupFollowupTick(artistCount, { delayed }) {
  const { capture, context, counter, fireNext, scheduled } = timedGallery(artistCount, () => jsonResponse({ artist_groups: [], payload_tier: 'full' }));
  context.state.awaitingInitialDataRefresh = true;
  context.queueStartupHydrationFollowup('/view-data?surface=albums');
  context.state.busy = true;
  context.dispatchStartupHydrationFollowup(context.state.ui.pendingStartupHydrationFollowup, delayed ? 350 : 0);
  await settleRequests();
  if (!delayed) await fireNext();
  assert.equal(scheduled.length, 1);
  const counts = await counter.measure(fireNext);
  assert.equal(scheduled.length, 1, 'a busy foreground view defers the follow-up again');
  context.state.busy = false;
  await fireNext();
  assert.deepEqual(capture.urls(), ['/view-data?surface=albums'], 'the settled follow-up requests once');
  return counts;
}

async function measureBusyStartupFollowup(id, delayed) {
  const { small, large } = await measureScalePair({
    id,
    small: 20,
    large: 14000,
    run: artistCount => busyStartupFollowupTick(artistCount, { delayed }),
    budgets: { requests: 0, itemsVisited: 0, renderCommits: 0, timers: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
}

test('BI busy startup hydration retry is constant at production scale (delayed dispatch)', () => (
  measureBusyStartupFollowup('js:runtime/gallery-refresh-and-status.js#dispatchStartupHydrationFollowup', true)
));

test('BI busy startup hydration retry is constant at production scale (busy retry)', () => (
  measureBusyStartupFollowup('js:runtime/gallery-refresh-and-status.js#runDispatch#2', false)
));

// A failed post-scan or post-cover refresh retries one view request at a time.
async function completionRefreshRetryTick(artistCount, kind) {
  let fail = true;
  const { capture, context, counter, fireNext, scheduled } = timedGallery(artistCount, () => (fail
    ? Promise.reject(new Error('offline'))
    : jsonResponse({ artist_groups: [], payload_tier: 'full', view_data_source: 'projection' })));
  context.buildApiUrl = () => '/view-data?surface=albums&artist=Broadcast';
  context.state.view = { ...context.state.view, selected_artist: 'Broadcast' };
  context.state.ui[`pending${kind}CompletionViewRefresh`] = true;
  await context[`performPending${kind}CompletionViewRefresh`]();
  assert.equal(scheduled.length, 1, 'the failed refresh schedules one retry');
  const counts = await counter.measure(fireNext);
  assert.equal(scheduled.length, 1, 'the second failure schedules the last retry');
  fail = false;
  await fireNext();
  assert.equal(capture.urls().length, 3);
  assert.equal(context.state.ui[`pending${kind}CompletionViewRefresh`], false, 'the retry that applies settles the refresh');
  return counts;
}

async function measureCompletionRefreshRetry(kind) {
  const { small, large } = await measureScalePair({
    id: `js:runtime/gallery-refresh-and-status.js#performPending${kind}CompletionViewRefresh`,
    small: 20,
    large: 14000,
    run: artistCount => completionRefreshRetryTick(artistCount, kind),
    budgets: { requests: 1, itemsVisited: 0, renderCommits: 0, timers: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
}

test('BI scan completion refresh retry requests the current view once at production scale', () => (
  measureCompletionRefreshRetry('Scan')
));

test('BI cover completion refresh retry requests the current view once at production scale', () => (
  measureCompletionRefreshRetry('Cover')
));

// ---- Server unreachable (server down while the device is online, or the device offline) ----

function unreachableGallery() {
  const fixture = createContext();
  useRealViewUrls(fixture.context);
  fixture.context.state.view = {
    ...fixture.context.state.view, selected_artist: '3 Crows', query: '',
    artist_groups: [{ artist: '3 Crows', albums: [{ key: 'crows::one' }] }],
  };
  return fixture;
}

// Answers each health check the page sends with [answer], until [count] were answered.
async function answerHealthChecks(pendingRequests, answer, count) {
  for (let answered = 0, turn = 0; answered < count && turn < 400; turn += 1) {
    const check = pendingRequests.find(request => request.url === '/health' && !request.answered);
    if (check) {
      check.answered = true;
      answer(check);
      answered += 1;
    }
    await new Promise(resolve => setTimeout(resolve, 5));
  }
}

for (const [cause, fail] of [
  ['no answer at all', request => request.rejectWith(new TypeError('Failed to fetch'))],
  // A gateway's answer is Offline only once health checks in a row fail to connect too.
  ['a gateway answering for it (530) and health checks that fail to connect', (request, pendingRequests) => {
    request.resolveWith({ status: 530, ok: false });
    return answerHealthChecks(pendingRequests, check => check.rejectWith(new TypeError('Failed to fetch')), 2);
  }],
]) {
  test(`IAR-W10: an artist opened while the server cannot be reached is named and says why it is empty (${cause})`, async () => {
    const { context, pendingRequests, calls } = unreachableGallery();

    const navigation = context.fetchAndRender('/view-data?artist=Chris+Buck', true);
    await fail(pendingRequests[0], pendingRequests);

    assert.equal(await navigation, false);
    assert.equal(context.state.view.selected_artist, 'Chris Buck', 'the bar names the artist asked for');
    assert.equal(context.state.view.artist_groups.length, 0, 'the previous artist is never left on screen');
    assert.equal(context.state.ui.galleryUnreachable, "Can't reach the server to load Chris Buck, try again later");
    assert.equal(calls.pushBrowserViewState.at(-1).selected_artist, 'Chris Buck');
    assert.deepEqual(calls.showToast, []);
  });
}

test('IAR-W10: a background refresh that cannot reach the server leaves the view as it is', async () => {
  const { context, pendingRequests } = unreachableGallery();
  const before = context.state.view;

  const refresh = context.fetchAndRender('/view-data?artist=3+Crows', false, { preserveScroll: true });
  pendingRequests[0].rejectWith(new TypeError('Failed to fetch'));

  await assert.rejects(refresh, { serverUnreachable: true });
  assert.equal(context.state.view, before);
  assert.equal(context.state.ui.galleryUnreachable ?? null, null);
});

// The flag belongs to the view on screen: an artist selected from loaded albums, or a server
// answer, replaces the unreachable view rather than staying covered by its alert.
test('IAR-W10: any view applied replaces one the server could not be reached for', async () => {
  const { context, pendingRequests } = createArtistFamilyOwnershipContext();
  useRealViewUrls(context);
  const failed = context.fetchAndRender('/view-data?artist=Chris+Buck', true);
  pendingRequests[0].rejectWith(new TypeError('Failed to fetch'));
  await failed;
  assert.equal(context.state.ui.galleryUnreachable, "Can't reach the server to load Chris Buck, try again later");

  context.applyViewPayload({ ...context.state.view, selected_artist: 'Mono', artist_groups: [{ artist: 'Mono', albums: [{ key: 'mono::one' }] }] });

  assert.equal(context.state.ui.galleryUnreachable, null);
});

// FTC-COVERS-019P: a `body:has(...)` rule hid the kept-library line above the unreachable view and
// made Chrome re-check style on every change anywhere in the page (Cover Lookup's save went over
// its 200 ms task budget). <body> is marked instead, written only when the view starts or ends.
test('the unreachable view marks <body> while it shows, and the stylesheet never uses body:has()', async () => {
  const { context, pendingRequests } = createArtistFamilyOwnershipContext();
  useRealViewUrls(context);
  const marks = [];
  context.document.body = {
    toggleAttribute(name, on) {
      marks.push([name, on]);
    },
  };
  const navigation = context.fetchAndRender('/view-data?artist=Chris+Buck', true);
  pendingRequests[0].rejectWith(new TypeError('Failed to fetch'));
  await navigation;
  context.applyViewPayload({ ...context.state.view, selected_artist: 'Mono', artist_groups: [{ artist: 'Mono', albums: [{ key: 'mono::one' }] }] });
  context.applyViewPayload({ ...context.state.view });

  assert.deepEqual(marks, [['data-gallery-view-unreachable', true], ['data-gallery-view-unreachable', false]]);
  const css = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'gallery-main.css'), 'utf8');
  assert.doesNotMatch(css.replace(/\/\*[\s\S]*?\*\//g, ''), /body:has\(/);
  assert.match(css, /body\[data-gallery-view-unreachable\] #app-copy-offline-notice \{ display: none; \}/);
});

test('IAR-W10: the app\'s own "not ready yet" (503) is never taken for an unreachable server', async () => {
  const { context, pendingRequests } = createContext();
  const request = context.fetchRetryingPendingProjection('/view-data', {});
  pendingRequests[0].resolveWith({ status: 503, ok: false, error: 'unavailable' });
  const response = await request;
  assert.equal(response.status, 503);
});

// A dead network behind a VPN, or a tunnel holding the connection for its stopped server, fails no
// request: it hangs. Owner (2026-12-06): one threshold of 10 s with no answer, confirmed by a health
// check sent 2 s before it ends; any answer to that check keeps the request waiting.
function hangingRequestContext({ health }) {
  const { context } = createContext();
  const due = [];
  context.AbortController = AbortController;
  context.AbortSignal = { timeout: (delay) => { const controller = new AbortController(); due.push({ delay, controller }); return controller.signal; } };
  // The health check's own 2 s limit, run by hand; other timers (the later probes) do not keep the
  // process running.
  const checkLimits = [];
  context.setTimeout = (callback, delay) => {
    if (delay === 2000) {
      checkLimits.push(callback);
      return 0;
    }
    const timer = setTimeout(callback, delay);
    timer.unref();
    return timer;
  };
  const urls = [];
  let answer;
  context.fetch = (url, init = {}) => {
    urls.push(String(url));
    if (url === '/health') {
      if (health === 'answers') return Promise.resolve({ status: 200 });
      if (health === 'refused') return Promise.reject(new TypeError('Failed to fetch'));
    }
    return new Promise((resolve, reject) => {
      if (url !== '/health') answer = resolve;
      init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    });
  };
  const turn = () => new Promise(resolve => setImmediate(resolve));
  return { context, due, urls, checkLimits, turn, answer: response => answer(response) };
}

test('a request unanswered 8 s whose health check fails to connect fails as unreachable, after one check', async () => {
  const { context, due, urls } = hangingRequestContext({ health: 'refused' });
  const request = context.fetchRetryingPendingProjection('/view-data', {});
  assert.deepEqual(due.map(({ delay }) => delay), [8000], 'the check is sent 2 s before the 10 s threshold');
  due[0].controller.abort();
  await assert.rejects(request, error => error.serverUnreachable === true);
  assert.deepEqual(urls, ['/view-data', '/health']);
  assert.equal(context.isServerUnreachable(), true);
});

test('a request whose health check gets no answer either fails as unreachable when the 10 s threshold ends', async () => {
  const { context, due, urls, checkLimits, turn } = hangingRequestContext({ health: 'silent' });
  let settled = false;
  const request = context.fetchRetryingPendingProjection('/view-data', {}).finally(() => { settled = true; });
  due[0].controller.abort();
  await turn();
  assert.deepEqual(urls, ['/view-data', '/health']);
  assert.equal(settled, false, 'not before the check has had its 2 s');
  assert.equal(context.isServerUnreachable(), false);
  checkLimits.at(-1)();
  await assert.rejects(request, error => error.serverUnreachable === true);
  assert.equal(context.isServerUnreachable(), true);
});

// Owner (2026-12-05), of a server answering slowly at 100% CPU: "it is not offline". Owner
// (2026-12-06): "Slow but answering stays online".
test('a slow request is waited on, checked again every threshold, while the server answers its health check', async () => {
  const { context, due, urls, turn, answer } = hangingRequestContext({ health: 'answers' });
  let settled = false;
  const request = context.fetchRetryingPendingProjection('/view-data', {}).finally(() => { settled = true; });
  for (let round = 0; round < 3; round += 1) {
    due.at(-1).controller.abort();
    await turn();
    await turn();
  }
  assert.deepEqual(urls, ['/view-data', '/health', '/health', '/health'], 'one check per threshold');
  assert.deepEqual(due.map(({ delay }) => delay), [8000, 8000, 8000, 8000], 'each next check another 10 s on');
  assert.equal(settled, false, 'the request is waited on');
  assert.equal(context.isServerUnreachable(), false);
  answer({ status: 200, ok: true, headers: { get: () => null } });
  assert.equal((await request).status, 200);
  assert.equal(context.isServerUnreachable(), false);
});

test('a page the device copy\'s worker controls waits 1 s past the threshold for the worker\'s own answer', async () => {
  const { context, due } = hangingRequestContext({ health: 'refused' });
  context.navigator = { onLine: true, serviceWorker: { controller: {} } };
  let settled = false;
  const request = context.fetchRetryingPendingProjection('/view-data', {}).finally(() => { settled = true; });
  due[0].controller.abort();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.isServerUnreachable(), true, 'the page switches at the threshold');
  assert.equal(settled, false, 'the request is left to the worker for 1 s');
  assert.equal(due.at(-1).delay, 1000);
  due.at(-1).controller.abort();
  await assert.rejects(request, error => error.serverUnreachable === true);
});

test('the worker giving up on the server is the page\'s verdict too, with no health check of its own', async () => {
  const { context } = createContext();
  const urls = [];
  context.fetch = async (url) => {
    urls.push(String(url));
    return { status: 504, ok: false, headers: { get: name => (name === 'X-Album-Haven-App-Copy' ? 'unanswered' : null) } };
  };
  await assert.rejects(context.fetchRetryingPendingProjection('/album-details?album_key=never', {}), error => error.serverUnreachable === true);
  assert.deepEqual(urls, ['/album-details?album_key=never']);
  assert.equal(context.isServerUnreachable(), true);
});

// Owner (2026-12-06): "distinguish between server is unavailable and offline".
test('what cannot load says Offline for the device offline and Server unavailable for an online device', () => {
  const { context } = createContext();
  context.navigator = { onLine: false };
  assert.equal(context.serverUnreachableTitle(), 'Offline');
  assert.equal(context.serverUnreachableMessage('more albums'), "Offline. Can't load more albums, check your network or try again later");
  context.navigator = { onLine: true };
  assert.equal(context.serverUnreachableTitle(), 'Server unavailable');
  assert.equal(context.serverUnreachableMessage('more albums'), "Server unavailable. Can't reach the server to load more albums, try again later");
});

for (const [name, healthAnswer] of [
  ['answers its health check', check => check.resolveWith({ status: 200 })],
  ['answers its health check with its own 500', check => check.resolveWith({ status: 500, ok: false })],
]) {
  test(`a gateway timeout (504) from a server that ${name} is that request's readable error, not Offline`, async () => {
    const { context, pendingRequests } = createContext();
    const request = context.fetchRetryingPendingProjection('/view-data', {});
    pendingRequests[0].resolveWith({ status: 504, ok: false });
    const answering = answerHealthChecks(pendingRequests, healthAnswer, 1);
    await assert.rejects(request, error => error.serverUnreachable === false && error.status === 504
      && /could not finish this request/.test(error.message));
    await answering;
    assert.equal(context.isServerUnreachable(), false);
  });
}

test('one failed health check between answers is not Offline: the checks must fail in a row', async () => {
  const { context, pendingRequests } = createContext();
  const request = context.fetchRetryingPendingProjection('/view-data', {});
  pendingRequests[0].resolveWith({ status: 502, ok: false });
  let checks = 0;
  const answering = answerHealthChecks(pendingRequests, (check) => {
    checks += 1;
    if (checks === 1) check.rejectWith(new TypeError('Failed to fetch'));
    else check.resolveWith({ status: 200 });
  }, 2);
  await assert.rejects(request, error => error.serverUnreachable === false);
  await answering;
  assert.equal(context.isServerUnreachable(), false);
});

test('once the server is known unreachable, data requests tell the device copy so', async () => {
  const { context } = createContext();
  context.Headers = Headers;
  const sent = [];
  context.fetch = async (url, init = {}) => {
    sent.push(new Headers(init.headers).get('X-Album-Haven-Unreachable'));
    return { status: 200, ok: true, headers: { get: () => null }, json: async () => ({}) };
  };
  await context.fetchRetryingPendingProjection('/view-data', { headers: { Accept: 'application/json' } });
  context.noteServerUnreachable();
  await context.fetchRetryingPendingProjection('/view-data', { headers: { Accept: 'application/json' } });
  assert.deepEqual(sent, [null, '1']);
});

// v003: the end of the kept gallery says why nothing more loads, and stays
// until more albums do; the short-lived error toast is gone for this case.
test('IAR-W10: more albums that cannot load end the gallery with the offline line until some do', async () => {
  let online = false;
  const gallery = capturedGallery(async () => {
    if (!online) throw new TypeError('Failed to fetch');
    return jsonResponse(rootPage);
  });
  const text = { textContent: '' };
  const endNotice = { hidden: true, querySelector: selector => (selector === '.offline-notice__text' ? text : null) };
  const getElementById = gallery.context.document.getElementById;
  gallery.context.document.getElementById = id => (id === 'gallery-end-offline' ? endNotice : getElementById(id));
  gallery.context.state.view = retainedRootView(3);

  assert.equal(await gallery.context.loadNextRootGalleryPage(), false);

  assert.equal(endNotice.hidden, false);
  assert.equal(text.textContent, "Server unavailable. Can't reach the server to load more albums, try again later");
  assert.deepEqual(gallery.calls.showToast, []);

  online = true;
  await gallery.context.loadNextRootGalleryPage();
  assert.equal(endNotice.hidden, true, 'albums that load take the line away');
});

// Owner (2026-12-05): back at All artists on a machine at 100% CPU the gallery stayed empty. A
// continuation a busy server fails is not Offline and is asked again by itself, after a growing
// wait, instead of waiting for a scroll the short gallery cannot make.
test('more albums a busy server fails are asked again by themselves, never Offline', async () => {
  let failing = true;
  const gallery = capturedGallery(async () => (failing
    ? jsonResponse({ ok: false, error: 'busy' }, { status: 500 })
    : jsonResponse(rootPage)));
  const retries = [];
  gallery.context.scheduleBrowserTimeout = (callback, delayMs) => { retries.push({ callback, delayMs }); return retries.length; };
  gallery.context.scheduleBrowserAnimationFrame = () => 0;
  const endNotice = { hidden: true, querySelector: () => ({ textContent: '' }) };
  const getElementById = gallery.context.document.getElementById;
  gallery.context.document.getElementById = id => (id === 'gallery-end-offline' ? endNotice : getElementById(id));
  gallery.context.state.view = retainedRootView(1);

  assert.equal(await gallery.context.loadNextRootGalleryPage(), false);
  assert.equal(endNotice.hidden, true, 'no Offline line for a busy server');
  assert.equal(gallery.context.isServerUnreachable(), false);
  assert.deepEqual(retries.map(retry => retry.delayMs), [2000]);
  assert.doesNotMatch(gallery.calls.showToast.at(-1)?.[0] || '', /Scroll/);

  retries[0].callback();
  await settleRequests();
  assert.deepEqual(retries.map(retry => retry.delayMs), [2000, 4000], 'the wait grows');

  failing = false;
  retries[1].callback();
  await settleRequests();
  const pages = gallery.capture.urls().filter(url => new URL(url, 'http://localhost').searchParams.get('gallery_cursor'));
  assert.equal(pages.length, 3);
  assert.ok(gallery.context.state.view.artist_groups.some(group => group.artist === 'Zed'), 'the albums arrive without a scroll');
  assert.equal(retries.length, 2);
});

// While the page already says Offline (here: started from its device copy, no answer yet), a server
// error for more albums ends the gallery with the offline line instead of a red error alert.
test('more albums failing while the page says Offline show the offline line, not an error alert', async () => {
  const gallery = capturedGallery(async () => jsonResponse({ error: 'unavailable' }, { status: 500 }));
  const text = { textContent: '' };
  const endNotice = { hidden: true, querySelector: selector => (selector === '.offline-notice__text' ? text : null) };
  const pageNotice = { hidden: false };
  const getElementById = gallery.context.document.getElementById;
  gallery.context.document.getElementById = id => (
    id === 'gallery-end-offline' ? endNotice : id === 'app-copy-offline-notice' ? pageNotice : getElementById(id));
  gallery.context.state.view = retainedRootView(3);

  assert.equal(await gallery.context.loadNextRootGalleryPage(), false);

  assert.deepEqual(gallery.calls.showToast, []);
  assert.equal(endNotice.hidden, false);
  assert.equal(text.textContent, "Server unavailable. Can't reach the server to load more albums, try again later");
});

// ---- Recovery (after the network returns, Offline does not stay for minutes) ----

// [fixture] with timers that run only when the test says, and a window that records listeners.
function recoveringGallery() {
  const fixture = unreachableGallery();
  const { context } = fixture;
  const timers = [];
  const windowListeners = new Map();
  context.setTimeout = (callback, delay) => { timers.push({ callback, delay }); return timers.length; };
  context.clearTimeout = () => {};
  context.window.addEventListener = (name, listener) => windowListeners.set(name, listener);
  context.window.location.pathname = '/';
  context.window.location.search = '?artist=Chris+Buck';
  const settle = async () => { for (let turn = 0; turn < 10; turn += 1) await flushMicrotasks(); };
  const probeAt = delay => timers.filter(timer => timer.delay === delay).at(-1);
  return { ...fixture, timers, windowListeners, settle, probeAt };
}

test('IAR-W15: an artist that could not load loads by itself once the server answers again', async () => {
  const { context, pendingRequests, calls, settle, probeAt } = recoveringGallery();
  const failed = context.fetchAndRender('/view-data?artist=Chris+Buck', true);
  pendingRequests[0].rejectWith(new TypeError('Failed to fetch'));
  await failed;

  probeAt(2500).callback();
  await settle();
  assert.equal(pendingRequests[1].url, '/health');
  assert.equal(pendingRequests[1].options.cache, 'no-store');
  pendingRequests[1].resolveWith({ status: 502, ok: false });
  await settle();
  assert.equal(pendingRequests.length, 2, 'a gateway answer is not the server: no reload yet');

  probeAt(2500).callback();
  await settle();
  pendingRequests[2].resolveWith({ healthy: true });
  await settle();

  const reload = pendingRequests[3];
  assert.match(reload.url, /^\/view-data\?.*artist=Chris\+Buck/);
  reload.resolveWith({ selected_artist: 'Chris Buck', artist_groups: [{ artist: 'Chris Buck', albums: [{ key: 'buck::one' }] }] });
  await settle();
  assert.equal(calls.applyViewPayload.at(-1).artist_groups.length, 1);
});

test('IAR-W15: the browser coming back online probes at once instead of waiting', async () => {
  const { context, pendingRequests, windowListeners, settle } = recoveringGallery();
  const failed = context.fetchAndRender('/view-data?artist=Chris+Buck', true);
  pendingRequests[0].rejectWith(new TypeError('Failed to fetch'));
  await failed;

  windowListeners.get('online')();
  await settle();

  assert.equal(pendingRequests[1].url, '/health');
});

test('IAR-W15: a probe that gets no answer is given up after the 10 s threshold, so a held request never stalls recovery', async () => {
  const { context, pendingRequests, settle, timers } = recoveringGallery();
  const failed = context.fetchAndRender('/view-data?artist=Chris+Buck', true);
  pendingRequests[0].rejectWith(new TypeError('Failed to fetch'));
  await failed;

  timers.filter(timer => timer.delay === 2500).at(-1).callback();
  await settle();
  const giveUp = timers.filter(timer => timer.delay === 10000).at(-1);
  assert.ok(giveUp, 'the probe has a 10 s limit');
  giveUp.callback();
  await settle();

  assert.ok(timers.filter(timer => timer.delay === 2500).length >= 2, 'the next probe is scheduled');
});

test('IAR-W15: the end of a gallery that could not load more continues by itself once the server answers', async () => {
  let online = false;
  const gallery = capturedGallery(async (url) => {
    if (new URL(url, 'http://localhost').pathname === '/health') return online ? jsonResponse({ status: 'ok' }) : Promise.reject(new TypeError('Failed to fetch'));
    if (!online) throw new TypeError('Failed to fetch');
    return jsonResponse(rootPage);
  });
  const text = { textContent: '' };
  const endNotice = { hidden: true, querySelector: selector => (selector === '.offline-notice__text' ? text : null) };
  const getElementById = gallery.context.document.getElementById;
  gallery.context.document.getElementById = id => (id === 'gallery-end-offline' ? endNotice : getElementById(id));
  gallery.context.state.view = retainedRootView(3);
  assert.equal(await gallery.context.loadNextRootGalleryPage(), false);
  assert.equal(endNotice.hidden, false);

  online = true;
  const probe = gallery.timers.at(-1);
  probe();
  await settleRequests();

  assert.equal(endNotice.hidden, true, 'the line goes');
  const pages = gallery.capture.urls().filter(url => new URL(url, 'http://localhost').searchParams.get('gallery_cursor'));
  assert.equal(pages.length, 2, 'the next page is asked for again without a scroll');
});

// Request-capture contracts for recovery (tests/ci/bounded-interactions.json).
function unreachableCapturedGallery() {
  let up = false;
  const gallery = capturedGallery(async (url) => {
    if (!up) throw new TypeError('Failed to fetch');
    return new URL(url, 'http://localhost').pathname === '/health' ? jsonResponse({ status: 'ok' }) : jsonResponse({ artist_groups: [], payload_tier: 'full' });
  });
  gallery.context.window.location.search = '?artist=Chris+Buck';
  return { ...gallery, bringUp: () => { up = true; }, cutOff: () => { up = false; } };
}

test('request capture: once the server answers again, a view that could not load reloads once, however many failed', async () => {
  const id = 'js:runtime/gallery-refresh-and-status.js#resumeGalleryAfterServerReachable';
  const failNavigation = gallery => gallery.context.fetchAndRender('/view-data?artist=Chris+Buck', true);
  await measureInteractionContract(id, {
    async setup(failedNavigations) {
      const gallery = unreachableCapturedGallery();
      for (let index = 0; index < failedNavigations; index += 1) await failNavigation(gallery);
      return gallery;
    },
    // Each pass is one recovery; a later pass is cut off again first.
    async act(gallery, pass) {
      if (pass > 1) {
        gallery.cutOff();
        await failNavigation(gallery);
      }
      assert.ok(gallery.context.state.ui.galleryUnreachable);
      gallery.bringUp();
      const before = gallery.capture.urls().length;
      const metrics = await gallery.capture.counter.measure(async () => {
        gallery.timers.at(-1)();
        await settleRequests();
      });
      const urls = gallery.capture.urls().slice(before);
      assert.deepEqual(urls.map(url => new URL(url, 'http://localhost').pathname), ['/health', '/view-data']);
      return { requests: urls.slice(1), metrics: { ...metrics, requests: metrics.requests - 1 /* the /health probe */ } };
    },
  });
});

test('request capture: while the server is unreachable, one /health probe per tick, however many requests failed', async () => {
  const id = 'js:runtime/pending-projection-fetch.js#serverReachability';
  const failRequest = gallery => gallery.context.fetchRetryingPendingProjection('/view-data', {}).catch(() => {});
  await measureInteractionContract(id, {
    async setup(failedRequests) {
      const gallery = unreachableCapturedGallery();
      const session = { gallery, surfacesTold: 0 };
      gallery.context.onServerReachableAgain(() => { session.surfacesTold += 1; });
      for (let index = 0; index < failedRequests; index += 1) await failRequest(gallery);
      return session;
    },
    // Each pass is one failed probe and one answered probe; a later pass is cut off again first.
    async act(session, pass) {
      const { gallery } = session;
      if (pass > 1) {
        gallery.cutOff();
        await failRequest(gallery);
      }
      const told = session.surfacesTold;
      const timersBefore = gallery.timers.length;
      const before = gallery.capture.urls().length;
      const metrics = await gallery.capture.counter.measure(async () => {
        gallery.timers.at(-1)();
        await settleRequests();
        gallery.bringUp();
        gallery.timers.at(-1)();
        await settleRequests();
        gallery.capture.counter.count('timers', gallery.timers.length - timersBefore);
        gallery.capture.counter.count('outputEmissions', session.surfacesTold - told);
      });
      const urls = gallery.capture.urls().slice(before);
      assert.deepEqual(urls, ['/health', '/health']);
      assert.equal(session.surfacesTold - told, 1, 'each surface is told once');
      return { requests: urls, metrics };
    },
  });
});

// The offline-data follow-up's worker answers some requests from the device copy, marked
// `X-Album-Haven-App-Copy: cache`, here with its verdict that the server is unavailable
// (`X-Album-Haven-Server: unavailable`): those views refresh on recovery.
const deviceCopyAnswer = body => ({
  ok: true, status: 200,
  headers: { get: name => ({ 'X-Album-Haven-App-Copy': 'cache', 'X-Album-Haven-Server': 'unavailable' })[name] ?? null },
  json: async () => body, clone() { return deviceCopyAnswer(body); },
});

test('IAR-W15: an answer from the device copy is shown but starts probing, and never counts as the server answering', async () => {
  const { context } = createContext();
  context.fetch = async () => deviceCopyAnswer({ artist_groups: [] });
  const response = await context.fetchRetryingPendingProjection('/view-data?artist=Kept', {});

  assert.equal(response.status, 200, 'the kept data is returned as usual');
  assert.equal(context.isServerUnreachable(), true);
});

test('IAR-W15: a view shown from the device copy is brought up to date in place once the server answers', async () => {
  const { context } = createContext();
  let refreshed = 0;
  context.refreshCurrentViewAfterBackgroundCompletion = async () => { refreshed += 1; return true; };
  context.fetch = async () => deviceCopyAnswer({ artist_groups: [] });
  await context.fetchRetryingPendingProjection('/view-data?artist=Kept', {});

  context.noteServerReachable();
  await flushMicrotasks();

  assert.equal(refreshed, 1);
});

test('IAR-W17: a copy whose refresh lost the connection again is refreshed at the next answer, once', async () => {
  const { context } = createContext();
  const asked = [];
  let failure = Object.assign(new TypeError('Failed to fetch'), { serverUnreachable: true });
  context.refreshCurrentViewAfterBackgroundCompletion = async (options) => {
    asked.push(options);
    if (failure) throw failure;
    return true;
  };
  const answerAgain = async () => {
    context.noteServerReachable();
    await flushMicrotasks();
  };

  await context.refreshViewFromCopy({ replaceInFlight: true });
  assert.equal(asked[0].replaceInFlight, true);
  assert.equal(context.isServerUnreachable(), true, 'the server is asked until it answers');
  await answerAgain();
  assert.equal(asked.length, 2, 'the repeat failed too');
  failure = null;
  await answerAgain();
  assert.equal(asked.length, 3);
  assert.equal(asked[2].preserveScroll, true);

  // Refreshed, it is not asked for at a later reconnect.
  context.noteServerUnreachable();
  await answerAgain();
  assert.equal(asked.length, 3);

  // The server's own error is not a lost connection.
  failure = Object.assign(new Error('Broken'), { status: 500 });
  await context.refreshViewFromCopy();
  assert.equal(context.isServerUnreachable(), false);
});

test('a refreshed root window anchors on the section of the card on screen, not the first group holding its album', () => {
  // FTC-TAGS-011/012: the card at the top of the screen was a jointly credited album, also listed
  // under an artist far above; anchoring there ended the window before the artist on screen.
  const { context } = createContext();
  const joint = { key: 'joint-album' };
  const groups = [
    { artist: 'Compilation Signal Guest', albums: [{ key: 'guest-1' }, joint] },
    { artist: 'Control Signal Lead', albums: [{ key: 'lead-1' }] },
    { artist: 'Control Signal Partner', albums: [joint, { key: 'partner-2' }] },
    { artist: 'E2E Rarity Artist', albums: [{ key: 'rarity-1' }] },
  ];
  // The captured key is the grid's own rendered section key; derive it from the real grid.
  const gridContext = vm.createContext({});
  const gridSource = fs.readFileSync(path.join(path.dirname(helperPath), 'virtual-artist-grid.js'), 'utf8');
  // The class only; the file's last statement mounts the live grid on the page.
  vm.runInContext(gridSource.slice(0, gridSource.indexOf('const virtualGrid = new VirtualArtistGrid();')), gridContext);
  const renderedKey = vm.runInContext(
    "VirtualArtistGrid.prototype.getRenderedSectionKey({ kind: 'artist', sectionKey: 'all:Control Signal Partner:0' })",
    gridContext,
  );
  context.virtualGrid = { sectionByRenderedKey: new Map([[renderedKey, { group: groups[2] }]]) };
  const anchor = { albumKey: 'joint-album', sectionOccurrenceKey: renderedKey };
  assert.equal(context.rootGalleryViewportArtists(groups, anchor, 900).artists[0], 'Control Signal Partner');
  // Without a known section the first group holding the album still anchors the window.
  assert.equal(context.rootGalleryViewportArtists(groups, { albumKey: 'joint-album' }, 900).artists[0], 'Compilation Signal Guest');
});

test('request capture: a series link requests its gallery once, also after a phone album page closes, and never the series already shown', async () => {
  const id = 'js:runtime/gallery-main-interactions.js#openLinkedGallery';
  const galleryMainPath = path.join(path.dirname(helperPath), 'gallery-main-interactions.js');
  const galleryMainSource = fs.readFileSync(galleryMainPath, 'utf8');
  const seriesView = {
    surface_request: 'albums', surface: { active: 'albums' }, query: '', selected_artist: '', selected_series: 'series-a',
    payload_tier: 'full', artist_groups: [],
  };
  const seriesPage = (view) => {
    const gallery = capturedGallery(() => jsonResponse(seriesView));
    const { context } = gallery;
    vm.runInContext(galleryEventHandlersSource, context, { filename: galleryEventHandlersPath });
    vm.runInContext(galleryMainSource, context, { filename: galleryMainPath });
    context.state.view = { ...context.state.view, ...view };
    const albumPage = { hidden: true };
    const getElementById = context.document.getElementById;
    context.document.getElementById = name => (name === 'track-modal' ? albumPage : getElementById(name));
    context.closeTrackModal = () => { albumPage.hidden = true; };
    context.setLibraryNavigationMode = (mode) => { context.state.ui.libraryNavigationMode = mode; };
    context.hasActiveMobilePage = () => true;
    const historySteps = [];
    context.window.addEventListener = (type, listener) => { if (type === 'popstate') historySteps.push(listener); };
    // A phone's album page closes through history; the link can also be pressed again with no page open.
    const openRepeatedly = async (presses) => {
      albumPage.hidden = false;
      context.openSeriesGallery('series-a');
      historySteps.splice(0).forEach(listener => listener());
      gallery.timers.splice(0).forEach(callback => callback());
      for (let press = 1; press < presses; press += 1) context.openSeriesGallery('series-a');
      await settleRequests();
    };
    return { gallery, openRepeatedly };
  };
  await measureInteractionContract(id, {
    async alreadyShown(presses) {
      const { gallery, openRepeatedly } = seriesPage(seriesView);
      await openRepeatedly(presses);
      assert.equal(gallery.context.state.ui.libraryNavigationMode, 'series', 'the Series tree is shown without a request');
      return { requests: gallery.capture.urls() };
    },
    setup: presses => ({ ...seriesPage({ surface_request: 'albums', selected_series: '', selected_artist: 'Broadcast' }), presses }),
    async act({ gallery, openRepeatedly, presses }, pass) {
      const captured = await capturedPass(gallery, () => openRepeatedly(presses));
      if (pass === 1) {
        assert.deepEqual(captured.requests.map(url => new URL(url, 'http://localhost').searchParams.get('series')), ['series-a']);
      }
      return captured;
    },
  });
});

test('a kept-artist search refresh that no longer picks the artist leaves the address without it', async () => {
  const { context, pendingRequests } = createContext();
  const replaced = [];
  let href = 'http://localhost/albums?q=Two+Track+Rarity+Fixture&artist=E2E+Rarity+Artist';
  context.getBrowserLocationHref = () => href;
  context.replaceBrowserViewState = (view) => {
    replaced.push(view.selected_artist);
    href = 'http://localhost/albums?q=Two+Track+Rarity+Fixture';
  };
  context.state.view = { ...context.state.view, query: 'Two Track Rarity Fixture', selected_artist: 'E2E Rarity Artist' };

  const refresh = context.fetchAndRender(
    '/view-data?surface=albums&q=Two+Track+Rarity+Fixture&keep_artist=E2E+Rarity+Artist', false, { preserveScroll: true },
  );
  pendingRequests[0].resolveWith({ query: 'Two Track Rarity Fixture', selected_artist: '', artist_groups: [] });
  await refresh;

  assert.equal(context.state.view.selected_artist, '');
  assert.deepEqual(replaced, [''], 'the address follows the view that dropped the artist');

  // A refresh that keeps the artist leaves the address as it is.
  href = 'http://localhost/albums?q=Two+Track+Rarity+Fixture&artist=E2E+Rarity+Artist';
  context.state.view = { ...context.state.view, selected_artist: 'E2E Rarity Artist' };
  const kept = context.fetchAndRender(
    '/view-data?surface=albums&q=Two+Track+Rarity+Fixture&keep_artist=E2E+Rarity+Artist', false, { preserveScroll: true },
  );
  pendingRequests[1].resolveWith({ query: 'Two Track Rarity Fixture', selected_artist: 'E2E Rarity Artist', artist_groups: [] });
  await kept;
  assert.deepEqual(replaced, ['']);
});

test('a request told to push its chosen view does so when it starts and pushes no second entry', async () => {
  const { context, calls, pendingRequests } = createContext();
  const chosen = { ...context.state.view, selected_artist: 'Broadcast' };

  const request = context.fetchAndRender('/view-data?surface=albums&artist=Broadcast', true, { pushViewNow: chosen });
  assert.deepEqual(calls.pushBrowserViewState.map((view) => view.selected_artist), ['Broadcast']);
  pendingRequests[0].resolveWith({ selected_artist: 'Broadcast', artist_groups: [] });
  await request;
  assert.equal(calls.pushBrowserViewState.length, 1);
});

const navigationTreeSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'navigation-tree.js'), 'utf8');

function treeRows(start, count) {
  return Array.from({ length: count }, (_, offset) => ({ artist: `Artist ${start + offset}`, count: 1 }));
}

test('a gallery answer and a tree window add the labels of the artists they name before they are drawn', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(navigationTreeSource, context);
  context.applyPendingArtistTreeEditsToView = view => view;
  const applied = [];
  context.applyArtistLabels = labels => applied.push([labels, calls.renderSidebar]);

  const view = context.fetchAndRender('/view-data?surface=albums&artist=X', false);
  const viewLabels = { names: { '夜明け': 'Yoake' } };
  pendingRequests[0].resolveWith({ selected_artist: '夜明け', artist_groups: [], artist_labels: viewLabels });
  await view;
  assert.deepEqual(applied.map(([labels]) => labels), [viewLabels]);

  Object.assign(context.state.view, {
    query: '', artists_sidebar: treeRows(0, 200), artists_sidebar_start: 0, artist_count: 20000,
    gallery_scope: 'all', visible_library_categories: ['main_library'],
  });
  const drawn = calls.renderSidebar;
  const read = context.loadSidebarArtistWindow(5000, 5160);
  const treeLabels = { split_artists: { 'Avelok (Poland)': 'Poland' } };
  pendingRequests.at(-1).resolveWith({ artists: treeRows(4980, 200), start: 4980, artist_count: 20000, artist_labels: treeLabels });
  await read;
  assert.deepEqual(applied.slice(1), [[treeLabels, drawn]]);
  assert.equal(calls.renderSidebar, drawn + 1);
});

test('the root tree reads a window it does not hold once, by rank, and drops one a newer request replaced', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(navigationTreeSource, context);
  context.applyPendingArtistTreeEditsToView = view => view;
  Object.assign(context.state.view, {
    query: '',
    artists_sidebar: treeRows(0, 200),
    artists_sidebar_start: 0,
    artist_count: 20000,
    gallery_scope: 'all',
    visible_library_categories: ['main_library'],
  });

  const first = context.loadSidebarArtistWindow(5000, 5160);
  assert.equal(pendingRequests.length, 1);
  assert.equal(pendingRequests[0].url, '/library/artist-tree?start=4980&size=200&gallery_scope=all&category=main_library');
  context.loadSidebarArtistWindow(5000, 5160);
  assert.equal(pendingRequests.length, 1, 'a window being read is not asked for again');

  const second = context.loadSidebarArtistWindow(9000, 9160);
  assert.equal(pendingRequests.length, 2);
  pendingRequests[0].resolveWith({ artists: treeRows(4980, 200), start: 4980, artist_count: 20000 });
  await first;
  assert.equal(context.state.view.artists_sidebar_start, 0, 'a window a newer request replaced is dropped');

  pendingRequests[1].resolveWith({ artists: treeRows(8980, 200), start: 8980, artist_count: 20000 });
  await second;
  assert.equal(context.state.view.artists_sidebar_start, 8980);
  assert.equal(context.state.view.artists_sidebar.length, 200);
  assert.equal(context.state.view.artists_sidebar[0].artist, 'Artist 8980');
  assert.equal(calls.renderSidebar, 1);

  await context.loadSidebarArtistWindow(9000, 9160);
  assert.equal(pendingRequests.length, 2, 'an answered window is not asked for again');

  const around = context.loadSidebarArtistWindow(0, 0, { artist: 'Artist 15000' });
  assert.equal(pendingRequests[2].url,
    '/library/artist-tree?artist=Artist+15000&before=100&size=200&gallery_scope=all&category=main_library');
  pendingRequests[2].resolveWith({ artists: treeRows(14900, 200), start: 14900, artist_count: 20000, artist_rank: 15000 });
  await around;
  assert.equal(context.state.view.artists_sidebar_start, 14900);
});

test('an artist the published tree does not list keeps the held rows and is asked for again only at another tree revision', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(navigationTreeSource, context);
  context.applyPendingArtistTreeEditsToView = view => view;
  Object.assign(context.state.view, {
    query: '', selected_artist: 'Artist Not Yet Published',
    artists_sidebar: treeRows(5000, 200), artists_sidebar_start: 5000, artist_count: 6344,
    gallery_scope: 'all', visible_library_categories: ['main_library'],
  });
  context.state.status = { artist_tree_revision: '41-behind' };
  const heldRows = context.state.view.artists_sidebar;

  const asked = context.loadSidebarArtistWindow(0, 0, { artist: 'Artist Not Yet Published' });
  assert.equal(pendingRequests.length, 1);
  pendingRequests[0].resolveWith({ artists: [], start: null, artist_count: 6344, artist_rank: null,
    artist_found: false, tree_behind: true, artist_tree_revision: '41-behind' });
  await asked;
  assert.equal(context.state.view.artists_sidebar, heldRows, 'the held rows stay: no first window replaces them');
  assert.equal(context.state.view.artists_sidebar_start, 5000);
  assert.equal(calls.renderSidebar || 0, 0);

  await context.loadSidebarArtistWindow(0, 0, { artist: 'Artist Not Yet Published' });
  assert.equal(pendingRequests.length, 1, 'the same tree revision is not asked again: no timer, no retry');

  context.state.status = { artist_tree_revision: '41' };
  const again = context.loadSidebarArtistWindow(0, 0, { artist: 'Artist Not Yet Published' });
  assert.equal(pendingRequests.length, 2, 'another tree revision asks once more');
  pendingRequests[1].resolveWith({ artists: treeRows(6100, 200), start: 6100, artist_count: 6345, artist_rank: 6200,
    artist_found: true });
  await again;
  assert.equal(context.state.view.artists_sidebar_start, 6100);
  assert.equal(context.state.view.artist_count, 6345);
});

test('a gallery page that replaces the view while its tree window is read shows that window (FTC-GALLERY-NAV-032)', async () => {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(navigationTreeSource, context);
  context.applyPendingArtistTreeEditsToView = view => view;
  const rootView = (extra = {}) => ({
    query: '', artists_sidebar: treeRows(4508, 200), artists_sidebar_start: 4508, artist_count: 6344,
    gallery_scope: 'all', visible_library_categories: ['main_library'], ...extra,
  });
  Object.assign(context.state.view, rootView());

  const scrolled = context.loadSidebarArtistWindow(1483, 1643);
  // A gallery page lands while the scrolled sidebar's window is on its way, and renders no sidebar.
  context.state.view = rootView();
  await context.loadSidebarArtistWindow(1483, 1643);
  assert.equal(pendingRequests.length, 1, 'the window on its way is not asked for again');
  pendingRequests[0].resolveWith({ artists: treeRows(1463, 200), start: 1463, artist_count: 6344 });
  await scrolled;
  assert.equal(context.state.view.artists_sidebar_start, 1463, 'the page that replaced the view shows the window');
  assert.equal(context.state.view.artists_sidebar[71].artist, 'Artist 1534');
  assert.equal(calls.renderSidebar, 1);

  // A search, or another scope, owns the tree once it replaces the view: the window is dropped.
  for (const replacement of [{ query: 'broad' }, { gallery_scope: 'main_library' }]) {
    const read = context.loadSidebarArtistWindow(5000, 5160);
    context.state.view = rootView(replacement);
    pendingRequests.at(-1).resolveWith({ artists: treeRows(4980, 200), start: 4980, artist_count: 6344 });
    await read;
    assert.equal(context.state.view.artists_sidebar_start, 4508, JSON.stringify(replacement));
  }
  assert.equal(calls.renderSidebar, 1);
});

test('a search tree and a whole tree read no window', async () => {
  const { context, pendingRequests } = createContext();
  vm.runInContext(navigationTreeSource, context);
  Object.assign(context.state.view, { query: 'broad', artists_sidebar: treeRows(0, 3), artists_sidebar_start: 0, artist_count: 900 });
  await context.loadSidebarArtistWindow(500, 660);
  Object.assign(context.state.view, { query: '', artists_sidebar_start: null, artist_count: 3 });
  await context.loadSidebarArtistWindow(0, 3);
  assert.equal(pendingRequests.length, 0);
});

test('a library change re-reads the window of the root tree it holds, by rank, never the whole tree', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  Object.assign(context.state.view, {
    query: '',
    selected_artist: 'Artist 5100',
    artists_sidebar: treeRows(5000, 200),
    artists_sidebar_start: 5000,
    artist_count: 20000,
    gallery_scope: 'all',
    visible_library_categories: ['main_library'],
  });
  context.state.ui.appliedViewInventoryMutationRevision = 13;
  context.state.ui.appliedArtistTreeInventoryMutationRevision = 12;
  context.state.status = artistTreeStatus(12);

  const statusRequest = context.pollStatus();
  pendingRequests[0].resolveWith(artistTreeStatus(13));
  for (let attempt = 0; attempt < 5 && pendingRequests.length < 2; attempt += 1) {
    await flushMicrotasks();
  }
  pendingRequests[1].resolveWith({ artists: treeRows(5000, 200), start: 5000, artist_count: 20001 });
  await statusRequest;

  assert.deepEqual(calls.fetchRequests.map((request) => request.url), [
    '/status',
    '/library/artist-tree?start=5000&size=200&gallery_scope=all&category=main_library',
  ]);
  assert.equal(context.state.view.artists_sidebar_start, 5000);
  assert.equal(context.state.view.artist_count, 20001);
  assert.equal(context.state.ui.appliedArtistTreeInventoryMutationRevision, 13);
  assert.equal(calls.renderSidebar, 1);
});

test('request capture: a sidebar window the tree does not hold is read once, however often the sidebar asks for it', async () => {
  const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/gallery-refresh-and-status.js#loadSidebarArtistWindow', {
    setup(asks) {
      const { context } = createContext();
      vm.runInContext(navigationTreeSource, context);
      const capture = createRequestCapture((url) => {
        const start = Number(new URL(url, 'http://localhost').searchParams.get('start'));
        return jsonResponse({ artists: treeRows(start, 200), start, artist_count: 20000 });
      });
      context.fetch = capture.fetch;
      Object.assign(context.state.view, {
        query: '', artists_sidebar: treeRows(0, 200), artists_sidebar_start: 0, artist_count: 20000,
      });
      return { capture, context, asks };
    },
    async act({ capture, context, asks }) {
      const before = capture.requests.length;
      // Every render of the scrolled sidebar asks for the rows it shows while their window is on its way.
      const reads = Array.from({ length: asks }, () => context.loadSidebarArtistWindow(5000, 5160));
      await Promise.all(reads);
      return { requests: capture.urls().slice(before) };
    },
  });
});

test('request capture: a first render past the page\'s first window reads the sidebar\'s window once, then never again', async () => {
  // A page carries the tree's first 100 artists (ARTIST_TREE_FIRST_WINDOW); the sidebar mounts more rows than that,
  // so a tree with more artists reads one 200-artist window from rank 0 after its first render. Every later render
  // of the view already shown holds those rows and reads nothing.
  const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');
  const renderMarkupSource = fs.readFileSync(path.join(path.dirname(helperPath), 'render-markup-helpers.js'), 'utf8');
  await measureInteractionContract('js:runtime/gallery-refresh-and-status.js#loadSidebarArtistWindow', {
    setup(renders) {
      const { context } = createContext();
      vm.runInContext(navigationTreeSource, context);
      vm.runInContext(renderMarkupSource, context);
      const capture = createRequestCapture((url) => {
        const start = Number(new URL(url, 'http://localhost').searchParams.get('start'));
        return jsonResponse({ artists: treeRows(start, 200), start, artist_count: 20000 });
      });
      context.fetch = capture.fetch;
      Object.assign(context.state.view, {
        query: '', artists_sidebar: treeRows(0, 100), artists_sidebar_start: 0, artist_count: 20000,
      });
      return { capture, context, renders };
    },
    async act({ capture, context, renders }, pass) {
      const before = capture.requests.length;
      // Each render asks, as renderSidebar does, for the mounted rows its held window does not cover.
      for (let render = 0; render < renders; render += 1) {
        const view = context.state.view;
        const list = context.resolveSidebarArtistList(view, view.artists_sidebar);
        const mounted = context.resolveSidebarVirtualWindow(list, { scrollTop: 0, viewportHeight: 900 });
        if (mounted.virtualized && !list.holds(mounted.start, mounted.end)) {
          await context.loadSidebarArtistWindow(mounted.start, mounted.end);
        }
      }
      const requests = capture.urls().slice(before);
      assert.deepEqual(requests, pass === 1 ? ['/library/artist-tree?start=0&size=200'] : [],
        pass === 1 ? 'the first render reads the sidebar\'s window once' : 'the view already shown reads nothing');
      assert.equal(context.state.view.artists_sidebar.length, 200);
      return { requests };
    },
  });
});

test('request capture: a library change re-reads the held tree window once', async () => {
  const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/gallery-refresh-and-status.js#refreshArtistTreeAfterInventoryMutation', {
    setup(artists) {
      const { context } = createContext();
      const start = Math.max(0, Math.floor(artists / 2) - 100);
      const capture = createRequestCapture(() => jsonResponse({
        artists: treeRows(start, Math.min(200, artists)), start, artist_count: artists,
      }));
      context.fetch = capture.fetch;
      Object.assign(context.state.view, {
        query: '', artists_sidebar: treeRows(start, Math.min(200, artists)), artists_sidebar_start: start,
        artist_count: artists,
      });
      context.state.ui.appliedArtistTreeInventoryMutationRevision = 12;
      return { capture, context };
    },
    async act({ capture, context }) {
      const before = capture.requests.length;
      await context.refreshArtistTreeAfterInventoryMutation(13);
      return { requests: capture.urls().slice(before) };
    },
    // Album-only work moves the inventory revision while the tree's own revision stays: the held window is not
    // read again.
    async unrelatedChange({ capture, context }, moves) {
      const before = capture.requests.length;
      context.state.ui.appliedArtistTreeRevision = '7';
      for (let move = 1; move <= moves; move += 1) {
        context.state.status = { ...artistTreeStatus(100 + move), artist_tree_revision: '7' };
        context.state.ui.pendingArtistTreeRefresh = true;
        await context.refreshArtistTreeAfterInventoryMutation(100 + move);
      }
      assert.equal(Boolean(context.state.ui.pendingArtistTreeRefresh), false);
      return { requests: capture.urls().slice(before) };
    },
  });
});

// Coordinator review (2026-12-06): kept data the worker shows sooner, while the server is only
// silent, is instant return, not the server unavailable; only its verdict switches the page.
for (const [name, verdict, unreachable] of [
  ['without the worker\'s verdict', null, false],
  ['with the worker\'s verdict', 'unavailable', true],
]) {
  test(`kept data from the device ${name} ${unreachable ? 'switches' : 'leaves'} the page ${unreachable ? 'to' : 'out of'} the server unavailable`, async () => {
    const { context } = createContext();
    const headers = { 'X-Album-Haven-App-Copy': 'cache', 'X-Album-Haven-Server': verdict };
    context.fetch = async () => ({ status: 200, ok: true, headers: { get: name => headers[name] ?? null }, json: async () => ({ ok: true }) });
    const response = await context.fetchRetryingPendingProjection('/album-details?album_key=seen', {});
    assert.equal(response.status, 200);
    assert.equal(context.isServerUnreachable(), unreachable);
  });
}

// Owner 2026-12-08 (Sandbox1): every inventory advance read the whole artist tree again (531 KB, every ~8 s from a
// second client) though nothing in the tree changed. The tree reads again only when its own revision (the status's
// artist_tree_revision, the gallery's source generation) moves; an inventory advance alone sends nothing.
test('request capture: the artist tree reads again only when its own revision moves', async () => {
  const id = 'js:runtime/gallery-refresh-and-status.js#refreshArtistTreeAfterInventoryMutation';
  const treeView = (artists) => ({
    surface_request: 'albums', query: '', selected_artist: '',
    artists_sidebar: Array.from({ length: artists }, (_, index) => ({ artist: `Artist ${index}` })),
  });
  await measureInteractionContract(id, {
    setup(artists) {
      const gallery = capturedGallery(() => jsonResponse({ artists_sidebar: treeView(artists).artists_sidebar }));
      gallery.context.state.view = treeView(artists);
      gallery.context.state.status = { ...artistTreeStatus(100), artist_tree_revision: '7' };
      gallery.context.state.ui.appliedArtistTreeRevision = '7';
      return { gallery, inventory: 100, tree: 7 };
    },
    async act(session) {
      const { gallery } = session;
      const { context } = gallery;
      session.tree += 1;
      session.inventory += 1;
      context.state.status = { ...artistTreeStatus(session.inventory), artist_tree_revision: String(session.tree) };
      context.state.ui.pendingArtistTreeRefresh = true;
      const pass = await capturedPass(gallery, async () => {
        await context.refreshArtistTreeAfterInventoryMutation(session.inventory);
        await settleRequests();
      });
      assert.deepEqual(pass.requests.map(url => new URL(url, 'http://localhost').pathname), ['/view-data']);
      assert.equal(context.state.ui.appliedArtistTreeRevision, String(session.tree));
      return pass;
    },
    // Album-only work (a cover lookup, a gallery catch-up batch) moves the inventory revision as often as several
    // times a second; the tree's own revision stays, so the tree on screen is never read again.
    async unrelatedChange({ gallery, inventory, tree }, moves) {
      const { context } = gallery;
      const before = gallery.capture.requests.length;
      for (let move = 1; move <= moves; move += 1) {
        context.state.status = { ...artistTreeStatus(inventory + 1000 + move), artist_tree_revision: String(tree) };
        context.state.ui.pendingArtistTreeRefresh = true;
        await context.refreshArtistTreeAfterInventoryMutation(inventory + 1000 + move);
      }
      await settleRequests();
      assert.equal(Boolean(context.state.ui.pendingArtistTreeRefresh), false);
      return { requests: gallery.capture.urls().slice(before) };
    },
  });
});

// Owner 2026-12-16 ("All recs"): a root tree whose scope is not yet published waits for its publication, carried
// by the status poll it already runs: one tree request per publication, none per poll, no retry and no timer.
test('request capture: a pending root tree asks again once per publication, never per poll', async () => {
  // The two ways a page comes to wait for the tree: the library's own page, and an artist's page, whose start-up read
  // once waited beside the library's (two reads before the publication and two at it).
  for (const artistPage of [false, true]) {
    const id = 'js:runtime/gallery-refresh-and-status.js#loadDeferredRootArtistTree';
    const pending = (revision) => jsonResponse(
      { ok: false, code: 'gallery_projection_pending', publication_revision: String(revision) }, { status: 503 });
    const waitForPublication = async (session) => {
      const { context } = session.gallery;
      session.answer = () => pending(session.publication);
      if (artistPage) {
        context.state.view = { ...context.state.view, selected_artist: 'Artist 0' };
        await context.fetchAndRender('/view-data?surface=albums&payload_tier=sidebar', false, {
          startupRefresh: true, preserveScroll: true, startupHydrationTier: 'sidebar',
          retainMountedSelectedViewState: { ...context.state.view }, skipPendingViewTransition: true,
        });
      } else {
        context.state.ui.rootArtistTreeDeferred = true;
        await context.loadDeferredRootArtistTree();
      }
      await settleRequests();
      assert.equal(context.artistTreeAwaitsPublication('deferred-root'), true);
    };
    const poll = async (session) => {
      const { context } = session.gallery;
      context.state.status = { ...context.state.status, artist_tree_revision: String(session.publication) };
      context.state.ui.pendingArtistTreeRefresh = true;
      context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: String(session.publication) });
      await context.loadDeferredRootArtistTree();
      await context.refreshArtistTreeAfterInventoryMutation(session.publication);
      await settleRequests();
    };
    await measureInteractionContract(id, {
      setup(artists) {
        const tree = Array.from({ length: artists }, (_, index) => ({ artist: `Artist ${index}` }));
        const session = { publication: 3, tree };
        session.gallery = capturedGallery((url) => session.answer(url));
        session.gallery.context.state.view = { surface_request: 'albums', query: '', selected_artist: '', artists_sidebar: [] };
        return session;
      },
      async act(session) {
        const { gallery } = session;
        const { context } = gallery;
        const pass = await capturedPass(gallery, async () => {
          await waitForPublication(session);
          await poll(session);
          session.answer = () => jsonResponse({ artists_sidebar: session.tree, artist_count: session.tree.length });
          session.publication += 1;
          await poll(session);
        });
        assert.deepEqual(pass.requests.map(url => new URL(url, 'http://localhost').searchParams.get('payload_tier')),
          [artistPage ? 'sidebar' : 'artist_tree', 'artist_tree'],
          'the miss, then one read for the publication; nothing for the poll before it');
        assert.equal(context.state.view.artists_sidebar.length, session.tree.length);
        assert.equal(gallery.timers.length, 0, 'no retry or give-up timer');
        return pass;
      },
      // Polls report the same publication while the scope is still unpublished: the waiting tree asks nothing.
      async unrelatedChange(session, polls) {
        const { gallery } = session;
        await waitForPublication(session);
        const before = gallery.capture.requests.length;
        for (let move = 1; move <= polls; move += 1) await poll(session);
        assert.equal(gallery.context.artistTreeAwaitsPublication('deferred-root'), true);
        return { requests: gallery.capture.urls().slice(before) };
      },
    });
  }
});

// Owner 2026-12-19 (question 13): the start-up tree read of a scope not yet published is the library view's own
// wait. The gallery follows without it, the sidebar shows placeholder rows, a navigation meanwhile keeps the wait,
// and the status poll that reports the publication reads the tree once: no retry loop and no timer.
test('a pending start-up tree waits for its publication across a navigation, then fills the tree in place', async () => {
  const { context, calls, pendingRequests } = createContext();
  const timers = [];
  context.scheduleBrowserTimeout = (callback) => { timers.push(callback); return timers.length; };
  context.buildApiUrl = (view, options = {}) => `/view-data?artist=${view.selected_artist || ''}&payload_tier=${options.payloadTier || ''}`;
  context.state.view = { ...context.state.view, query: '', selected_artist: '', artists_sidebar: [{ artist: 'Preview' }] };
  const load = context.fetchAndRender('/view-data?surface=albums&payload_tier=sidebar', false, {
    startupRefresh: true,
    preserveScroll: true,
    startupHydrationTier: 'sidebar',
    startupHydrationFollowupEndpoint: '/view-data?surface=albums&omit_sidebar=1',
  });
  pendingRequests[0].resolveWith({ status: 503, ok: false, code: 'gallery_projection_pending', publication_revision: '0' });
  assert.equal(await load, false);
  assert.equal(context.state.ui.rootArtistTreeBuilding, true);
  assert.equal(context.state.ui.rootArtistTreeDeferred, true);
  assert.equal(context.artistTreeAwaitsPublication('deferred-root'), true);
  assert.ok(calls.renderSidebar > 0, 'the placeholder rows are drawn');
  assert.equal(timers.length, 1, 'one timer: the gallery follow-up after the visible-ready delay, no retry');
  // The gallery follows without the tree.
  timers[0]();
  for (let attempt = 0; attempt < 10 && pendingRequests.length < 2; attempt += 1) await flushMicrotasks();
  assert.match(calls.fetchRequests[1]?.url || '', /omit_sidebar=1/);
  pendingRequests[1].resolveWith({ artist_groups: [{ artist: 'Preview', albums: [{ key: 'one' }] }] });
  for (let attempt = 0; attempt < 10; attempt += 1) await flushMicrotasks();
  assert.equal(context.state.ui.rootArtistTreeBuilding, true, 'the gallery leaves the tree waiting');

  // The user opens a preview row's artist before the publication: the click keeps the sidebar's rows as they were
  // (sidebarArtistsOverride), the library's tree keeps waiting, and asks nothing yet.
  context.state.gallery = { ...context.state.gallery, sidebarArtistsOverride: context.state.view.artists_sidebar };
  context.state.view = { ...context.state.view, selected_artist: 'Northlight' };
  await context.loadDeferredRootArtistTree();
  context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: '0' });
  await context.loadDeferredRootArtistTree();
  assert.equal(pendingRequests.length, 2);

  context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: '1' });
  const read = context.loadDeferredRootArtistTree();
  assert.equal(pendingRequests.length, 3);
  assert.match(calls.fetchRequests[2].url, /artist=&payload_tier=artist_tree/);
  pendingRequests[2].resolveWith({ artists_sidebar: [{ artist: 'Northlight' }, { artist: 'Other' }], artist_count: 2 });
  await read;
  assert.equal(context.state.ui.rootArtistTreeBuilding, false);
  assert.equal(context.state.ui.rootArtistTreeDeferred, false);
  assert.deepEqual(context.state.view.artists_sidebar.map(item => item.artist), ['Northlight', 'Other']);
  // The published tree replaces the preview rows the click kept, which the sidebar lists before the view's own.
  assert.deepEqual(context.state.gallery.sidebarArtistsOverride.map(item => item.artist), ['Northlight', 'Other']);
  assert.equal(context.state.view.selected_artist, 'Northlight');
});

// A page opened on an artist reads the library's tree after its gallery, keeping what it shows. While that tree is not
// yet published it is the library's own wait too: one owner, so one read before the publication and one at it, and that
// owner does all the start-up read did (FTC-GALLERY-PUBLICATION-001: a wait of its own beside it asked for the tree twice).
const pendingTree = revision => ({ status: 503, ok: false, code: 'gallery_projection_pending', publication_revision: revision });
const publishedTree = {
  artists_sidebar: [{ artist: 'Northlight' }, { artist: 'Other' }], artists_sidebar_start: 0, artist_count: 2,
  show_all_artists_sidebar_link: true, inventory_mutation_revision: 12,
};
async function artistPageWaitingForTheTree() {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => 1;
  context.buildApiUrl = (view, options = {}) => `/view-data?artist=${view.selected_artist || ''}&payload_tier=${options.payloadTier || ''}`;
  context.state.view = {
    ...context.state.view, query: '', selected_artist: 'Northlight', artists_sidebar: [{ artist: 'Northlight' }],
    show_all_artists_sidebar_link: false,
  };
  context.state.status = { ...context.state.status, artist_tree_revision: '6', inventory_mutation_revision: 11 };
  context.state.ui.appliedArtistTreeRevision = '6';
  const load = context.fetchAndRender('/view-data?surface=albums&payload_tier=sidebar', false, {
    startupRefresh: true,
    preserveScroll: true,
    startupHydrationTier: 'sidebar',
    retainMountedSelectedViewState: { ...context.state.view },
    skipPendingViewTransition: true,
  });
  pendingRequests[0].resolveWith(pendingTree('0'));
  assert.equal(await load, false);
  const settle = async () => { for (let attempt = 0; attempt < 10; attempt += 1) await flushMicrotasks(); };
  return {
    context, calls, pendingRequests, settle,
    urls: () => calls.fetchRequests.map(request => request.url),
    // What a status poll asks of the tree, in its order; `between` is the gallery's own refresh.
    async poll(revision, between = () => {}) {
      if (revision !== '0') context.state.status = { ...context.state.status, artist_tree_revision: '7' };
      context.state.ui.pendingArtistTreeRefresh = context.state.ui.appliedArtistTreeRevision !== context.state.status.artist_tree_revision;
      context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: revision });
      await between();
      void context.loadDeferredRootArtistTree().catch(() => {});
      if (context.state.ui.pendingArtistTreeRefresh) void context.refreshArtistTreeAfterInventoryMutation(12);
      await settle();
    },
  };
}

test('an artist page whose tree is not yet published reads it once before the publication and once at it', async () => {
  const page = await artistPageWaitingForTheTree();
  const { context, pendingRequests } = page;
  for (let poll = 0; poll < 3; poll += 1) await page.poll('0');
  assert.deepEqual(page.urls(), ['/view-data?surface=albums&payload_tier=sidebar'], 'polls before the publication ask nothing');
  assert.equal(context.startupMetrics.completed, 0);

  // The poll that reports the publication asks before its own gallery refresh, so the start-up does not end after it.
  await page.poll('1', () => assert.equal(pendingRequests.length, 2, 'asked at once'));
  assert.deepEqual(page.urls().slice(1), ['/view-data?artist=&payload_tier=artist_tree']);
  pendingRequests[1].resolveWith(publishedTree);
  await page.settle();
  await page.poll('1');
  assert.equal(pendingRequests.length, 2, 'the tree just read is not read again for the library change that came with it');

  assert.deepEqual(context.state.view.artists_sidebar.map(item => item.artist), ['Northlight', 'Other']);
  assert.equal(context.state.view.selected_artist, 'Northlight');
  assert.equal(context.state.view.show_all_artists_sidebar_link, true);
  assert.equal(context.state.ui.appliedArtistTreeRevision, '7');
  assert.equal(context.state.ui.appliedArtistTreeInventoryMutationRevision, 12);
  assert.equal(context.startupMetrics.completed, 1, 'the tree ends the start-up');
});

test('a publication that fails, and one that comes later still, leave an artist page one read each', async () => {
  const page = await artistPageWaitingForTheTree();
  const { context, pendingRequests } = page;
  await page.poll('1');
  pendingRequests[1].resolveWith({ status: 500, responseOk: false, ok: false, error: 'broken' });
  await page.settle();
  assert.equal(context.startupMetrics.completed, 0);
  await page.poll('1');
  assert.equal(pendingRequests.length, 3, 'the next poll asks again after an error');
  pendingRequests[2].resolveWith(pendingTree('1'));
  await page.settle();
  await page.poll('1');
  assert.equal(pendingRequests.length, 3, 'still being prepared: no read until a later publication');
  await page.poll('2', () => assert.equal(pendingRequests.length, 4, 'asked at once again'));
  pendingRequests[3].resolveWith(publishedTree);
  await page.settle();
  assert.equal(pendingRequests.length, 4);
  assert.equal(context.startupMetrics.completed, 1);
});

for (const [name, view] of [
  ['another artist', { selected_artist: 'Other' }],
  ['Home', { selected_artist: '' }],
  ['a search', { selected_artist: '', query: 'north' }],
]) {
  test(`${name} opened while an artist page waits for its tree keeps the wait: one read, and the start-up ends`, async () => {
    const page = await artistPageWaitingForTheTree();
    const { context, pendingRequests } = page;
    if (view.query) context.state.ui.preSearchView = { ...context.state.view };
    context.state.ui.viewStateRevision = Number(context.state.ui.viewStateRevision || 0) + 1;
    context.state.view = { ...context.state.view, ...view };
    await page.poll('1');
    assert.deepEqual(page.urls().slice(1), ['/view-data?artist=&payload_tier=artist_tree']);
    pendingRequests[1].resolveWith(publishedTree);
    await page.settle();
    const listed = view.query ? context.state.ui.preSearchView : context.state.view;
    assert.deepEqual(listed.artists_sidebar.map(item => item.artist), ['Northlight', 'Other']);
    assert.equal(context.state.view.selected_artist, view.selected_artist);
    assert.equal(context.startupMetrics.completed, 1);
    assert.equal(pendingRequests.length, 2);
  });
}

test('new Sources chosen while an artist page waits for its tree add no second read at the publication', async () => {
  const page = await artistPageWaitingForTheTree();
  const { context, pendingRequests } = page;
  const change = context.fetchAndRender('/view-data?surface=albums&payload_tier=sidebar&category=hoard', false, {
    preserveScroll: true, retainMountedSelectedViewState: { ...context.state.view }, skipPendingViewTransition: true,
  });
  pendingRequests[1].resolveWith(pendingTree('0'));
  await change;
  await page.poll('1');
  assert.deepEqual(page.urls().slice(2), ['/view-data?artist=&payload_tier=artist_tree'], 'the library wait reads it for the Sources now chosen');
});

// The published root tree arrives as its first window (0374): rows an artist opened meanwhile kept are dropped, not
// replaced by a pinned copy of the window, so the sidebar (and the phone drawer) lists the view's own window.
test('a published tree window replaces the preview rows an opened artist kept, as the view own window', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = (view, options = {}) => `/view-data?artist=${view.selected_artist || ''}&payload_tier=${options.payloadTier || ''}`;
  context.state.view = {
    ...context.state.view, query: '', selected_artist: 'Northlight', artists_sidebar: [{ artist: 'Northlight' }],
  };
  context.state.gallery = { ...context.state.gallery, sidebarArtistsOverride: [{ artist: 'Northlight' }] };
  context.state.ui.rootArtistTreeDeferred = true;
  const read = context.loadDeferredRootArtistTree();
  for (let attempt = 0; attempt < 10 && !pendingRequests.length; attempt += 1) await flushMicrotasks();
  assert.match(calls.fetchRequests[0]?.url || '', /artist=&payload_tier=artist_tree/);
  pendingRequests[0].resolveWith({
    artists_sidebar: [{ artist: 'Northlight' }, { artist: 'Northlight & The Lumen Trio' }],
    artists_sidebar_start: 0,
    artist_count: 2,
  });
  await read;
  assert.equal(context.state.gallery.sidebarArtistsOverride, null);
  assert.equal(context.state.view.artists_sidebar_start, 0);
  assert.deepEqual(context.state.view.artists_sidebar.map(item => item.artist), ['Northlight', 'Northlight & The Lumen Trio']);
  assert.equal(context.state.view.selected_artist, 'Northlight');
});

// A publication of the root tree arrives while an artist deep in it is selected (FTC-GALLERY-NAV-052): the
// window around that artist stays shown and is read again at the new publication, so a change inside it, an
// artist added above it, or the selected artist removed all show; the first window never replaces it.
async function deferredTreeWithDeepSelection(answerWindow) {
  const { context, calls, pendingRequests } = createContext();
  vm.runInContext(navigationTreeSource, context);
  context.applyPendingArtistTreeEditsToView = view => view;
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = (view, options = {}) => `/view-data?artist=${view.selected_artist || ''}&payload_tier=${options.payloadTier || ''}`;
  const shown = treeRows(4993, 200);
  Object.assign(context.state.view, {
    query: '', selected_artist: 'Artist 5093', artists_sidebar: shown, artists_sidebar_start: 4993,
    artist_count: 6344, artists_sidebar_deferred: true, gallery_scope: 'all', visible_library_categories: ['main_library'],
  });
  context.state.gallery = { ...context.state.gallery, sidebarArtistsOverride: [{ artist: 'Artist 5093' }] };
  context.state.ui.rootArtistTreeDeferred = true;
  const read = context.loadDeferredRootArtistTree();
  for (let attempt = 0; attempt < 10 && !pendingRequests.length; attempt += 1) await flushMicrotasks();
  pendingRequests[0].resolveWith({ artists_sidebar: treeRows(0, 200), artists_sidebar_start: 0, artist_count: 6345 });
  for (let attempt = 0; attempt < 10 && pendingRequests.length < 2; attempt += 1) await flushMicrotasks();
  assert.equal(pendingRequests[1]?.url,
    '/library/artist-tree?artist=Artist+5093&before=100&size=200&gallery_scope=all&category=main_library',
    'the window around the selected artist is read again');
  assert.equal(context.state.view.artists_sidebar, shown, 'the shown window stays while it is read');
  assert.equal(context.state.gallery.sidebarArtistsOverride, null);
  assert.equal(context.state.view.artists_sidebar_deferred, false);
  pendingRequests[1].resolveWith(answerWindow);
  await read;
  assert.equal(pendingRequests.length, 2);
  assert.equal(context.state.view.selected_artist, 'Artist 5093');
  return { context, calls };
}

test('a publication changing a row inside the selected deep artist window shows it in place', async () => {
  const changed = treeRows(4993, 200).map(row => (row.artist === 'Artist 5000' ? { ...row, count: 7 } : row));
  const { context } = await deferredTreeWithDeepSelection(
    { artists: changed, start: 4993, artist_count: 6344, artist_rank: 5093 });
  assert.equal(context.state.view.artists_sidebar_start, 4993);
  assert.equal(context.state.view.artists_sidebar.find(row => row.artist === 'Artist 5000').count, 7);
});

test('a publication adding an artist above the selected deep artist moves its window by that rank', async () => {
  const window = [...treeRows(4994, 99), { artist: 'Added Above', count: 1 }, ...treeRows(5093, 100)];
  const { context } = await deferredTreeWithDeepSelection(
    { artists: window, start: 4994, artist_count: 6345, artist_rank: 5094 });
  assert.equal(context.state.view.artists_sidebar_start, 4994);
  assert.equal(context.state.view.artist_count, 6345);
  assert.ok(context.state.view.artists_sidebar.some(row => row.artist === 'Added Above'));
  assert.ok(context.state.view.artists_sidebar.some(row => row.artist === 'Artist 5093'));
});

test('a publication removing the selected deep artist shows the first window, as for any unknown artist', async () => {
  const { context } = await deferredTreeWithDeepSelection(
    { artists: treeRows(0, 200), start: 0, artist_count: 6343, artist_rank: null });
  assert.equal(context.state.view.artists_sidebar_start, 0);
  assert.equal(context.state.view.artist_count, 6343);
  assert.equal(context.state.view.artists_sidebar[0].artist, 'Artist 0');
});

test('pollStatus reads a pending artist tree again only in the poll that reports a later publication', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = (view, options = {}) => `/view-data?artist=${view.selected_artist || ''}&payload_tier=${options.payloadTier || ''}`;
  context.state.view = { ...context.state.view, selected_artist: 'Ben', artists_sidebar: [{ artist: 'Ben' }] };
  context.state.ui.appliedViewInventoryMutationRevision = 1000;
  context.state.status = { ...artistTreeStatus(12), artist_tree_revision: '4', gallery_publication_revision: '8' };
  const treeReads = () => calls.fetchRequests.map((request) => request.url).filter((url) => url !== '/status');
  const pollWith = async (status, answerTree) => {
    const poll = context.pollStatus();
    pendingRequests[pendingRequests.length - 1].resolveWith({ ...artistTreeStatus(12), ...status });
    const polls = pendingRequests.length;
    for (let attempt = 0; attempt < 10 && pendingRequests.length === polls; attempt += 1) await flushMicrotasks();
    if (pendingRequests.length > polls) pendingRequests[pendingRequests.length - 1].resolveWith(answerTree);
    await poll;
    for (let attempt = 0; attempt < 5; attempt += 1) await flushMicrotasks();
  };

  await pollWith({ artist_tree_revision: '4', gallery_publication_revision: '8' }, null);
  assert.equal(treeReads().length, 0);
  await pollWith({ artist_tree_revision: '5', gallery_publication_revision: '8' },
    { status: 503, ok: false, code: 'gallery_projection_pending', publication_revision: '8' });
  assert.equal(treeReads().length, 1);
  for (let poll = 0; poll < 6; poll += 1) {
    await pollWith({ artist_tree_revision: '5', gallery_publication_revision: '8' }, null);
  }
  assert.equal(treeReads().length, 1, 'polls reporting the publication it missed read nothing');

  await pollWith({ artist_tree_revision: '5', gallery_publication_revision: '9' },
    { artists_sidebar: [{ artist: 'Ben' }, { artist: 'Beny' }] });
  assert.equal(treeReads().length, 2, 'the poll reporting a later publication reads the tree once');
  assert.deepEqual(context.state.view.artists_sidebar.map((item) => item.artist), ['Ben', 'Beny']);
  assert.equal(context.state.ui.appliedArtistTreeRevision, '5');
});

test('pollStatus asks for the artist tree only when the tree revision moved, not for an inventory advance alone', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = (view, options = {}) => `/view-data?artist=${view.selected_artist || ''}&payload_tier=${options.payloadTier || ''}`;
  context.state.view = { ...context.state.view, selected_artist: 'Ben', artists_sidebar: [{ artist: 'Ben' }] };
  context.state.ui.appliedViewInventoryMutationRevision = 1000;
  context.state.status = { ...artistTreeStatus(12), artist_tree_revision: '4' };

  for (let revision = 13; revision <= 20; revision += 1) {
    const poll = context.pollStatus();
    pendingRequests[pendingRequests.length - 1].resolveWith({ ...artistTreeStatus(revision), artist_tree_revision: '4' });
    await poll;
    for (let attempt = 0; attempt < 5; attempt += 1) await flushMicrotasks();
  }
  assert.deepEqual(calls.fetchRequests.map((request) => request.url).filter((url) => url !== '/status'), [],
    'an inventory advance alone read the artist tree again');

  const moved = context.pollStatus();
  pendingRequests[pendingRequests.length - 1].resolveWith({ ...artistTreeStatus(21), artist_tree_revision: '5' });
  const polls = pendingRequests.length;
  for (let attempt = 0; attempt < 10 && pendingRequests.length === polls; attempt += 1) await flushMicrotasks();
  assert.equal(pendingRequests.length, polls + 1, `requests: ${calls.fetchRequests.map((request) => request.url)}`);
  pendingRequests[pendingRequests.length - 1].resolveWith({ artists_sidebar: [{ artist: 'Ben' }, { artist: 'Beny' }] });
  await moved;
  assert.deepEqual(calls.fetchRequests.map((request) => request.url).filter((url) => url !== '/status'),
    ['/view-data?artist=&payload_tier=sidebar'], 'a moved tree revision reads the tree once');
  assert.equal(context.state.ui.appliedArtistTreeRevision, '5');
});

// Owner 2026-12-17 ("all recs"): after an edit the tree shows its last published list at once and updates in place
// when the rebuild finishes. The catch-up's end moves the tree revision (it was behind) without a later inventory
// revision; the tree reads again once, then stays.
test('pollStatus reads the artist tree once when the published headers catch up, with no inventory advance', async () => {
  const { context, calls, pendingRequests } = createContext();
  context.scheduleBrowserTimeout = () => {};
  context.buildApiUrl = (view, options = {}) => `/view-data?artist=${view.selected_artist || ''}&payload_tier=${options.payloadTier || ''}`;
  context.state.view = { ...context.state.view, selected_artist: 'Ben', artists_sidebar: [{ artist: 'Ben' }] };
  context.state.ui.appliedViewInventoryMutationRevision = 1000;
  context.state.ui.appliedArtistTreeInventoryMutationRevision = 21;
  context.state.ui.appliedArtistTreeRevision = '5-behind';
  context.state.status = { ...artistTreeStatus(21), artist_tree_revision: '5-behind' };

  const caughtUp = context.pollStatus();
  pendingRequests[pendingRequests.length - 1].resolveWith({ ...artistTreeStatus(21), artist_tree_revision: '5' });
  const polls = pendingRequests.length;
  for (let attempt = 0; attempt < 10 && pendingRequests.length === polls; attempt += 1) await flushMicrotasks();
  assert.equal(pendingRequests.length, polls + 1, `requests: ${calls.fetchRequests.map((request) => request.url)}`);
  pendingRequests[pendingRequests.length - 1].resolveWith({ artists_sidebar: [{ artist: 'Ben' }, { artist: 'Beny' }] });
  await caughtUp;
  assert.deepEqual(context.state.view.artists_sidebar.map((item) => item.artist), ['Ben', 'Beny']);
  assert.equal(context.state.ui.appliedArtistTreeRevision, '5');

  const settled = context.pollStatus();
  pendingRequests[pendingRequests.length - 1].resolveWith({ ...artistTreeStatus(21), artist_tree_revision: '5' });
  await settled;
  for (let attempt = 0; attempt < 5; attempt += 1) await flushMicrotasks();
  assert.deepEqual(calls.fetchRequests.map((request) => request.url).filter((url) => url !== '/status'),
    ['/view-data?artist=&payload_tier=sidebar'], 'the caught-up tree reads once');
});

// An exact search for an artist outside the held window reads the window around that name once and selects
// from its rows (bootstrap-gallery-event-handlers.js, loadExactSearchArtistWindow; FTC-SEARCH-NAV-003A).
function exactSearchWindowContext() {
  const created = createContext();
  vm.runInContext(navigationTreeSource, created.context);
  created.context.applyPendingArtistTreeEditsToView = view => view;
  Object.assign(created.context.state.view, {
    query: '', artists_sidebar: treeRows(0, 200), artists_sidebar_start: 0, artist_count: 6344,
    gallery_scope: 'all', visible_library_categories: ['main_library'],
  });
  const search = { field: 'Artist 5000', shown: 0 };
  const ask = () => created.context.loadSidebarArtistWindow(0, 0, {
    artist: 'Artist 5000', wanted: () => search.field === 'Artist 5000', shown: () => { search.shown += 1; },
  });
  return { ...created, search, ask };
}

const EXACT_SEARCH_WINDOW_URL =
  '/library/artist-tree?artist=Artist+5000&before=100&size=200&gallery_scope=all&category=main_library';

test('an exact search reads the window around its artist once, also while it is on its way, then shows it', async () => {
  const { context, calls, pendingRequests, search, ask } = exactSearchWindowContext();

  const first = ask();
  await ask();
  assert.deepEqual(pendingRequests.map(request => request.url), [EXACT_SEARCH_WINDOW_URL],
    'one request; a second submit while it is on its way asks nothing');
  assert.equal(search.shown, 0);

  pendingRequests[0].resolveWith({ artists: treeRows(4900, 200), start: 4900, artist_count: 6344, artist_rank: 5000,
    artist_found: true });
  await first;
  assert.equal(context.state.view.artists_sidebar_start, 4900);
  assert.equal(calls.renderSidebar, 1);
  assert.equal(search.shown, 1, 'the caller checks the returned rows once they are the sidebar\'s');
  await ask();
  assert.equal(pendingRequests.length, 1, 'the window now held is not asked for again');
});

test('an exact search window that arrives after the search field changed is dropped', async () => {
  const { context, calls, pendingRequests, search, ask } = exactSearchWindowContext();
  const heldRows = context.state.view.artists_sidebar;

  const asked = ask();
  search.field = 'Artist 50';
  pendingRequests[0].resolveWith({ artists: treeRows(4900, 200), start: 4900, artist_count: 6344, artist_rank: 5000,
    artist_found: true });
  await asked;
  assert.equal(context.state.view.artists_sidebar, heldRows, 'the tree stays where it was');
  assert.equal(calls.renderSidebar || 0, 0);
  assert.equal(search.shown, 0);
  await ask();
  assert.equal(pendingRequests.length, 1, 'a search field that no longer names the artist asks nothing');
});

test('an exact search whose name the tree does not list in that letter case shows nothing', async () => {
  const { context, calls, pendingRequests, search, ask } = exactSearchWindowContext();
  const heldRows = context.state.view.artists_sidebar;

  const asked = ask();
  pendingRequests[0].resolveWith({ artists: [], start: null, artist_count: 6344, artist_rank: null,
    artist_found: false, tree_behind: false, artist_tree_revision: '41' });
  await asked;
  assert.equal(context.state.view.artists_sidebar, heldRows);
  assert.equal(calls.renderSidebar || 0, 0);
  assert.equal(search.shown, 0, 'nothing is selected early: the search answer selects');

  // The same text submitted again (an album or track search names no artist either) asks nothing more while
  // the tree is at the revision that answered.
  await ask();
  await ask();
  assert.equal(pendingRequests.length, 1, 'a name the tree does not list is asked for once');
});

test('an exact search window that waited for a publication is asked again only while the field still names it', async () => {
  const pending = { status: 503, ok: false, code: 'gallery_projection_pending', publication_revision: '4' };
  const changed = exactSearchWindowContext();
  let asked = changed.ask();
  changed.pendingRequests[0].resolveWith(pending);
  await asked;
  changed.search.field = '';
  changed.context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: '5' });
  await flushMicrotasks();
  assert.equal(changed.pendingRequests.length, 1, 'the changed field asks nothing at the publication');

  const kept = exactSearchWindowContext();
  asked = kept.ask();
  kept.pendingRequests[0].resolveWith(pending);
  await asked;
  kept.context.resumeArtistTreeReadsAfterPublication({ gallery_publication_revision: '5' });
  await flushMicrotasks();
  assert.deepEqual(kept.pendingRequests.map(request => request.url), [EXACT_SEARCH_WINDOW_URL, EXACT_SEARCH_WINDOW_URL]);
  kept.pendingRequests[1].resolveWith({ artists: treeRows(4900, 200), start: 4900, artist_count: 6344,
    artist_rank: 5000, artist_found: true });
  for (let attempt = 0; attempt < 5 && !kept.search.shown; attempt += 1) await flushMicrotasks();
  assert.equal(kept.context.state.view.artists_sidebar_start, 4900);
  assert.equal(kept.search.shown, 1);
});

test('request capture: an exact search outside the held window reads the window around its artist once, however often it is submitted', async () => {
  const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/gallery-refresh-and-status.js#loadSidebarArtistWindow', {
    setup(submits) {
      const { context } = createContext();
      vm.runInContext(navigationTreeSource, context);
      const capture = createRequestCapture(() => jsonResponse({
        artists: treeRows(4900, 200), start: 4900, artist_count: 20000, artist_rank: 5000, artist_found: true,
      }));
      context.fetch = capture.fetch;
      Object.assign(context.state.view, {
        query: '', artists_sidebar: treeRows(0, 200), artists_sidebar_start: 0, artist_count: 20000,
      });
      return { capture, context, submits, shown: 0 };
    },
    async act(run, pass) {
      const { capture, context, submits } = run;
      const before = capture.requests.length;
      // Each submit asks, as the search form does, only when the rows held do not list the typed name.
      const reads = Array.from({ length: submits }, () => (
        context.state.view.artists_sidebar.some(item => item.artist === 'Artist 5000')
          ? null
          : context.loadSidebarArtistWindow(0, 0, {
            artist: 'Artist 5000', wanted: () => true, shown: () => { run.shown += 1; },
          })));
      await Promise.all(reads);
      const requests = capture.urls().slice(before);
      assert.deepEqual(requests, pass === 1 ? ['/library/artist-tree?artist=Artist+5000&before=100&size=200'] : []);
      assert.equal(run.shown, 1);
      return { requests };
    },
  });
});

// A saved cover's named event: the gallery holds `size` albums, one of them saved.
function coverSaveGallery(size, { open = false } = {}) {
  const { context } = createContext();
  const albums = Array.from({ length: size }, (_unused, index) => ({ key: `album-${index}`, album_id: index + 1 }));
  const calls = { reads: [], batches: [], viewReloads: 0, shown: [], polls: 0, dropped: [] };
  context.state.view.artist_groups = [{ artist: 'Artist', albums }];
  context.state.utility.loaded = false;
  context.state.ui.pendingInventoryMutationViewRefresh = false;
  context.state.modalReleases = open ? [albums[0]] : [];
  context.state.modalReleaseIndex = 0;
  Object.assign(context, {
    scheduleBrowserTimeout: () => { calls.polls += 1; return calls.polls; },
    getAlbumRequestKey: (album) => String(album?.key || ''),
    getTrackModalElements: () => ({ overlay: { hidden: !open } }),
    listHeldAlbums: () => new Set(context.state.view.artist_groups.flatMap((group) => group.albums)),
    albumRequiresHydration: () => false,
    hasPendingTagEditViewMutations: () => false,
    albumDetailsAnswerIsComplete: (album) => album?.tracks?.length > 0,
    invalidateAllHydratedTrackModalAlbumDetails: (revision, keys = []) => { calls.dropped.push([revision, [...keys]]); },
    loadTrackModalAlbumDetails: async (key, options) => {
      calls.reads.push([key, options.albumId, options.canonicalRefresh]);
      return { key, cover_ref: 'new', tracks: [{}] };
    },
    showSavedAlbumCovers: (covers) => calls.shown.push(...[...covers].map(([key, album]) => [key, album.cover_ref])),
    fetch: async (url) => {
      calls.batches.push(url);
      const ids = url.split('?ids=')[1].split(',').map(Number);
      return { ok: true, json: async () => ({ ok: true, covers: ids.map((id) => ({ album_id: id, cover_ref: `new-${id}` })) }) };
    },
  });
  const reloads = () => context.state.ui.pendingInventoryMutationViewRefresh === true;
  return { context, calls, reloads };
}

test('a saved cover costs one album read whatever the gallery holds, open or not', async () => {
  for (const size of [3, 30000]) {
    for (const open of [false, true]) {
      const { context, calls, reloads } = coverSaveGallery(size, { open });
      await context.refreshAlbumsAfterCoverSave(['album-0']);
      assert.deepEqual(calls.reads, [['album-0', 1, true]], `${size} albums, open=${open}`);
      assert.deepEqual(calls.shown, [['album-0', 'new']]);
      assert.deepEqual(calls.dropped, [[0, ['album-0', 'album-0']]], 'other albums keep their loaded details');
      assert.equal(calls.polls, 1, 'Problematic Files still follows with the status');
      assert.equal(reloads(), false);
    }
  }
});

test('a saved cover of an album the page does not hold reads nothing, and its kept details go', async () => {
  const { context, calls, reloads } = coverSaveGallery(3);
  await context.refreshAlbumsAfterCoverSave(['elsewhere']);
  assert.deepEqual([calls.reads, calls.dropped, reloads()], [[], [[0, ['elsewhere']]], false]);
});

for (const [name, arrange, keys = ['album-0']] of [
  ['a scan', (context) => { context.state.status = { scan_in_progress: true }; }],
  ['a scan during a cover run', (context) => { context.state.status = { scan_in_progress: true, covers_in_progress: true }; }],
  ['a view still loading', (context) => { context.state.busy = true; }],
  ['a tag edit still saving', (context) => { context.hasPendingTagEditViewMutations = () => true; }],
  ['a custom collection', (context) => { context.state.ui.nonAlbumCollectionName = 'Night'; }],
  ['an artist about to open', (context) => { context.state.ui.pendingSidebarSelectedArtist = 'Other'; }],
]) {
  test(`${name}: a saved cover loads the whole view as before`, async () => {
    const { context, calls, reloads } = coverSaveGallery(3);
    arrange(context);
    await context.refreshAlbumsAfterCoverSave(keys);
    assert.deepEqual([calls.reads, calls.shown, reloads()], [[], [], true]);
  });
}

for (const size of [3, 30000]) {
  test(`covers of several of ${size} albums cost one request, and no view`, async () => {
    const { context, calls, reloads } = coverSaveGallery(size);
    await context.refreshAlbumsAfterCoverSave(['album-0', 'elsewhere', 'album-2']);
    assert.deepEqual(calls.batches, ['/album-covers?ids=1,3']);
    assert.deepEqual([calls.reads, calls.shown, reloads()], [[], [['album-0', 'new-1'], ['album-2', 'new-3']], false]);
  });
}

test('the open album among several changed ones is read with its details, the others in one request', async () => {
  const { context, calls, reloads } = coverSaveGallery(5, { open: true });
  await context.refreshAlbumsAfterCoverSave(['album-0', 'album-1', 'album-2']);
  assert.deepEqual([calls.batches, calls.reads], [['/album-covers?ids=2,3'], [['album-0', 1, true]]]);
  assert.deepEqual([calls.shown, reloads()], [[['album-1', 'new-2'], ['album-2', 'new-3'], ['album-0', 'new']], false]);
});

test('one request names a hundred albums; one more loads the whole view', async () => {
  for (const [changed, requests, whole] of [[100, 1, false], [101, 0, true]]) {
    const { context, calls, reloads } = coverSaveGallery(200);
    await context.refreshAlbumsAfterCoverSave(Array.from({ length: changed }, (_unused, index) => `album-${index}`));
    assert.deepEqual([calls.batches.length, reloads()], [requests, whole], `${changed} changed albums`);
  }
});

for (const [name, answer] of [
  ['fails', { ok: false, json: async () => ({ ok: false }) }],
  ['is an older server\'s', { ok: false, json: async () => { throw new Error('not JSON'); } }],
  ['leaves an album out', { ok: true, json: async () => ({ ok: true, covers: [{ album_id: 1, cover_ref: 'new-1' }] }) }],
]) {
  test(`several changed covers whose answer ${name} load the whole view and draw nothing`, async () => {
    const { context, calls, reloads } = coverSaveGallery(3);
    context.fetch = async () => answer;
    await context.refreshAlbumsAfterCoverSave(['album-0', 'album-1']);
    assert.deepEqual([calls.shown, reloads()], [[], true]);
  });
}

test('several changed covers of which the page holds one without an id load the whole view', async () => {
  const { context, calls, reloads } = coverSaveGallery(3);
  delete context.state.view.artist_groups[0].albums[1].album_id;
  await context.refreshAlbumsAfterCoverSave(['album-0', 'album-1']);
  assert.deepEqual([calls.batches, reloads()], [[], true]);
});

// Status answers of one page around a cover run; the live stream counts `live.changes`.
function coverRunPage(size, { liveStream = true } = {}) {
  const page = coverSaveGallery(size);
  const { context, calls } = page;
  const live = { changes: 0 };
  const answerCovers = context.fetch;
  context.state.view.selected_artist = 'Artist';
  context.state.status = {};
  context.renderLibraryLoader = () => {};
  Object.assign(context, {
    liveCoverChangesSeen: () => (liveStream ? live.changes : null),
    refreshCurrentViewAfterBackgroundCompletion: async () => { calls.viewReloads += 1; return true; },
  });
  let revision = 1;
  async function status(running, { changed = false, published } = {}) {
    if (changed) revision += 1;
    const answer = { covers_in_progress: running, covers_outcome: running ? 'running' : 'completed',
      covers_change_revision: revision, scan_in_progress: false, relations_in_progress: false, live_events_head: 1,
      ...(published === undefined ? {} : { gallery_process_revision: published }) };
    context.fetch = async (url, options) => {
      if (String(url).startsWith('/album-covers')) return answerCovers(url);
      if (options?.headers?.['X-Album-Haven-View-Purpose'] !== 'artist-tree') return { ok: true, json: async () => answer };
      calls.treeReads = (calls.treeReads || 0) + 1;
      return { ok: true, json: async () => ({ artists_sidebar: [{ artist: 'Artist', artist_display: 'Artist (Poland)' }] }) };
    };
    await context.pollStatus();
    await flushMicrotasks();
  }
  async function named(keys) {
    live.changes += 1;
    await context.refreshAlbumsAfterCoverSave(keys);
  }
  return { ...page, status, named };
}

for (const size of [3, 30000]) {
  test(`a cover run over ${size} albums reads the changed ones once, at its end, and never the view`, async () => {
    const { calls, reloads, status, named } = coverRunPage(size);
    await status(false);
    await status(true);
    await named(['album-0']);
    await named(['album-2', 'elsewhere']);
    await status(true);
    assert.deepEqual([calls.batches, calls.shown], [[], []], 'nothing is read while the run is on');
    await status(false, { changed: true });
    await status(false);
    assert.deepEqual(calls.batches, ['/album-covers?ids=1,3']);
    assert.deepEqual(calls.shown, [['album-0', 'new-1'], ['album-2', 'new-3']]);
    assert.deepEqual([calls.viewReloads, reloads()], [0, false]);
  });
}

// FTC-COVERS-076: a scan's second commit reaches the page after the reload that followed the scan, while its cover
// search runs. The reload it asks for must not wait for the search's end: until then it refused every named cover.
test('an inventory change during a cover run is shown at once, and the covers named later cost one request', async () => {
  const { context, calls, reloads, status, named } = coverRunPage(3);
  context.refreshOpenTrackModalAfterInventoryMutation = async () => true;
  await status(false);
  await status(true);
  context.requestLibraryChangeViewRefresh(6);
  await status(true);
  assert.deepEqual([calls.viewReloads, reloads()], [1, false], 'the change waits for the cover run');
  await named(['album-0']);
  await named(['album-1']);
  await status(true);
  await status(false, { changed: true });
  await status(false);
  assert.deepEqual(calls.batches, ['/album-covers?ids=1,2']);
  assert.deepEqual([calls.reads, calls.viewReloads, reloads()], [[], 1, false]);
});

// A scan's end does both while its cover search runs: it republishes the gallery, which asks for the artist tree
// alone, and it changes the inventory, which loads the view. Neither may cost the covers the search names.
for (const [name, steps] of [
  ['before', ['republication', 'change']], ['after', ['change', 'republication']], ['together with', ['both']],
]) {
  test(`a republication ${name} an inventory change during a cover run: one tree read, one view load, one covers read`, async () => {
    const { context, calls, reloads, status, named } = coverRunPage(3);
    context.refreshOpenTrackModalAfterInventoryMutation = async () => true;
    context.buildApiUrl = () => '/view-data?surface=albums';
    context.state.view.artists_sidebar = [{ artist: 'Artist', artist_display: 'Artist' }];
    let published = 4;
    await status(false, { published });
    await status(true, { published });
    await named(['album-0']);
    for (const step of steps) {
      if (step !== 'republication') context.requestLibraryChangeViewRefresh(6);
      if (step !== 'change') published += 1;
      await status(true, { published });
      assert.equal(reloads(), false, `${step}: a reload left waiting would refuse the covers`);
    }
    assert.deepEqual([calls.treeReads, calls.viewReloads, calls.batches], [1, 1, []], 'both are shown during the search');
    assert.equal(context.state.view.artists_sidebar[0].artist_display, 'Artist (Poland)');
    await named(['album-1']);
    await status(true, { published });
    await status(false, { changed: true, published });
    await status(false, { published });
    assert.deepEqual([calls.treeReads, calls.viewReloads, calls.batches], [1, 1, ['/album-covers?ids=1,2']]);
    assert.deepEqual([calls.shown, reloads()], [[['album-0', 'new-1'], ['album-1', 'new-2']], false]);
  });
}

// Every other reload of the page after a change goes through this one call, so what it keeps, a reload during a cover
// run keeps too: the scroll offset ('preserveScroll root window refresh asks the gallery to hold its scroll offset',
// 'same-query preserve-scroll response retains mounted children for scroll deferral'), an open menu ('fetchAndRender
// keeps an open gallery options menu through a background reconciliation'), typed text ('renderView preserves the
// local draft query instead of overwriting it from the committed view') and the open album (asserted here).
test('a reload during a cover run is the very reload an idle page makes', async () => {
  const seen = [];
  for (const running of [false, true]) {
    const { context, status } = coverRunPage(3);
    const reload = { options: [], openAlbumReads: 0 };
    context.refreshCurrentViewAfterBackgroundCompletion = async (options) => { reload.options.push({ ...options }); return true; };
    context.refreshOpenTrackModalAfterInventoryMutation = async () => { reload.openAlbumReads += 1; return true; };
    await status(false);
    await status(running);
    context.requestLibraryChangeViewRefresh(6);
    await status(running);
    seen.push(reload);
  }
  assert.deepEqual(seen[0], { options: [{ preserveScroll: true, restartIfSameUrl: true }], openAlbumReads: 1 });
  assert.deepEqual(seen[1], seen[0]);
});

// What the page shows or does must not turn the covers a search finds into view loads, one after another.
for (const [name, during, atEnd, end] of [
  ['at rest', () => {}, () => {}, { batches: 1, views: 0 }],
  ['still loading a view', (context) => { context.state.busy = true; }, (context) => { context.state.busy = false; },
    { batches: 1, views: 0 }],
  ['saving a tag edit', (context) => { context.hasPendingTagEditViewMutations = () => true; },
    (context) => { context.hasPendingTagEditViewMutations = () => false; }, { batches: 1, views: 0 }],
  ['showing a custom collection', (context) => { context.state.ui.nonAlbumCollectionName = 'Night'; }, () => {},
    { batches: 0, views: 1 }],
]) {
  for (const size of [100, 30000]) {
    test(`100 covers found one by one among ${size} albums on a page ${name}: no view load during the search`, async () => {
      const { context, calls, status, named } = coverRunPage(size);
      context.refreshOpenTrackModalAfterInventoryMutation = async () => true;
      await status(false);
      await status(true);
      during(context);
      for (let found = 0; found < 100; found += 1) {
        await named([`album-${found}`]);
        await status(true);
      }
      assert.deepEqual([calls.batches.length, calls.reads.length, calls.viewReloads], [0, 0, 0], 'during the search');
      atEnd(context);
      await status(false, { changed: true });
      await status(false);
      await status(false);
      assert.deepEqual({ batches: calls.batches.length, views: calls.viewReloads }, end);
      assert.equal(calls.reads.length, 0);
    });
  }
}

test('other changes during a cover run load the view once each, and the covers found meanwhile none', async () => {
  const { context, calls, status, named } = coverRunPage(30000);
  context.refreshOpenTrackModalAfterInventoryMutation = async () => true;
  await status(false);
  await status(true);
  for (let found = 0; found < 60; found += 1) {
    if (found % 20 === 10) context.requestLibraryChangeViewRefresh(found);
    await named([`album-${found}`]);
    await status(true);
  }
  assert.deepEqual([calls.batches.length, calls.viewReloads], [0, 3]);
  await status(false, { changed: true });
  await status(false);
  assert.deepEqual([calls.batches.length, calls.reads.length, calls.viewReloads], [1, 0, 3]);
});

test('a cover run that changed only albums this page does not hold reads nothing', async () => {
  const { calls, reloads, status, named } = coverRunPage(3);
  await status(true);
  await named(['elsewhere']);
  await status(false, { changed: true });
  await status(false);
  assert.deepEqual([calls.batches, calls.reads, calls.viewReloads, reloads()], [[], [], 0, false]);
});

test('a cover run whose change arrives after its end is not answered with the whole view', async () => {
  const { calls, status, named } = coverRunPage(3);
  await status(true);
  await status(false, { changed: true });
  await named(['album-0', 'album-1']);
  await status(false);
  assert.deepEqual([calls.batches, calls.viewReloads], [['/album-covers?ids=1,2'], 0]);
});

test('a run\'s last album, named while the others are read, is read beside them without the view', async () => {
  const { context, calls, reloads } = coverSaveGallery(4);
  const answerCovers = context.fetch;
  let answer;
  context.fetch = (url) => new Promise((resolve) => { answer = () => resolve(answerCovers(url)); });
  const run = context.refreshAlbumsAfterCoverSave(['album-0', 'album-1']);
  await context.refreshAlbumsAfterCoverSave(['album-3']);
  answer();
  await run;
  assert.deepEqual([calls.shown, reloads()], [[['album-3', 'new'], ['album-0', 'new-1'], ['album-1', 'new-2']], false]);
});

test('a cover run that changed covers and named none loads the whole view once, one status answer later', async () => {
  const { calls, status } = coverRunPage(3);
  await status(false);
  await status(true);
  await status(false, { changed: true });
  assert.equal(calls.viewReloads, 0);
  await status(false);
  await status(false);
  assert.equal(calls.viewReloads, 1);
});

test('without a live stream a cover run that changed covers loads the whole view at its end', async () => {
  const { calls, status } = coverRunPage(3, { liveStream: false });
  await status(false);
  await status(true);
  await status(false, { changed: true });
  await status(false);
  assert.equal(calls.viewReloads, 1);
});

for (const [name, answer] of [
  ['fails', async () => { throw new Error('unreachable'); }],
  ['comes from the device copy', async (key) => ({ key, tracks: [{}], fromDeviceCopy: true })],
  ['holds no tracks yet', async (key) => ({ key, tracks: [] })],
]) {
  test(`a saved cover whose album read ${name} loads the whole view as before`, async () => {
    const { context, calls, reloads } = coverSaveGallery(3);
    context.loadTrackModalAlbumDetails = answer;
    await context.refreshAlbumsAfterCoverSave(['album-0']);
    assert.deepEqual([calls.shown, reloads()], [[], true]);
  });
}

test('an album whose page key carries its year is found by its stored key, and its siblings load the view', async () => {
  const one = coverSaveGallery(3);
  one.context.state.view.artist_groups[0].albums[0].key = 'album-0::year::1999';
  await one.context.refreshAlbumsAfterCoverSave(['album-0']);
  assert.deepEqual([one.calls.shown, one.reloads()], [[['album-0::year::1999', 'new']], false]);

  const two = coverSaveGallery(3);
  two.context.state.view.artist_groups[0].albums[0].key = 'album-0::year::1999';
  two.context.state.view.artist_groups[0].albums[1].key = 'album-0::year::2004';
  await two.context.refreshAlbumsAfterCoverSave(['album-0']);
  assert.deepEqual([two.calls.reads, two.reloads()], [[], true]);
});

// Holds each album read until the test answers it.
function heldAlbumReads(context) {
  const answers = [];
  context.loadTrackModalAlbumDetails = (key) => new Promise((resolve) => {
    answers.push((cover) => resolve({ key, cover_ref: cover, tracks: [{}] }));
  });
  return answers;
}

test('an album read that a later one overtook never shows its older cover: the view is loaded', async () => {
  const { context, calls, reloads } = coverSaveGallery(3);
  const answers = heldAlbumReads(context);
  const first = context.refreshAlbumsAfterCoverSave(['album-0']);
  const second = context.refreshAlbumsAfterCoverSave(['album-0']);
  answers[1]('newer');
  await second;
  answers[0]('older');
  await first;
  assert.deepEqual(calls.shown, [['album-0', 'newer']]);
  assert.equal(reloads(), true);
});

test('a cover drawn on this page during the read is asked for once more, without loading the view', async () => {
  const { context, calls, reloads } = coverSaveGallery(3);
  const answers = heldAlbumReads(context);
  const refresh = context.refreshAlbumsAfterCoverSave(['album-0']);
  context.state.ui.albumCoverMutationRevision = 1;
  answers[0]('older');
  await flushMicrotasks();
  assert.deepEqual(calls.shown, []);
  answers[1]('newer');
  await refresh;
  assert.deepEqual([calls.shown, answers.length, reloads()], [[['album-0', 'newer']], 2, false]);
});

test('a save of an album this page does not hold leaves another album\'s read alone', async () => {
  const { context, calls, reloads } = coverSaveGallery(3);
  const answers = heldAlbumReads(context);
  const refresh = context.refreshAlbumsAfterCoverSave(['album-0']);
  await context.refreshAlbumsAfterCoverSave(['elsewhere']);
  answers[0]('new');
  await refresh;
  assert.deepEqual([calls.shown, reloads()], [[['album-0', 'new']], false]);
});

test('a release held under exactly the named key is read alone, beside its sibling of another year', async () => {
  const { context, calls, reloads } = coverSaveGallery(3);
  const { albums } = context.state.view.artist_groups[0];
  albums[0].key = 'split::year::1999';
  albums[1].key = 'split::year::2004';
  await context.refreshAlbumsAfterCoverSave(['split::year::2004']);
  assert.deepEqual([calls.shown, reloads()], [[['split::year::2004', 'new']], false]);
});

test('an album named without a year and held with and without one loads the view', async () => {
  const { context, calls, reloads } = coverSaveGallery(3);
  const { albums } = context.state.view.artist_groups[0];
  albums[0].key = 'split';
  albums[1].key = 'split::year::2004';
  await context.refreshAlbumsAfterCoverSave(['split']);
  assert.deepEqual([calls.shown, reloads()], [[], true]);
});
