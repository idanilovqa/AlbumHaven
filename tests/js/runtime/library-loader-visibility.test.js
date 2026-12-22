const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const helperPaths = [
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'view-value-helpers.js'),
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'core-state-and-helpers.js'),
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'loader-status-helpers.js'),
];
const indexTemplatePath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'templates',
  'index.html',
);

function loadHelpers() {
  const context = {
    appBootstrap: {
      getInitialView() {
        return {};
      },
    },
    window: {
      location: {
        href: 'http://localhost/',
        origin: 'http://localhost',
      },
    },
  };
  vm.createContext(context);
  for (const helperPath of helperPaths) {
    vm.runInContext(fs.readFileSync(helperPath, 'utf8'), context, { filename: helperPath });
  }
  return context;
}

function createLoaderRenderFixture() {
  const context = loadHelpers();
  const spinner = { hidden: false };
  const loader = {
    hidden: true,
    classList: {
      values: new Set(),
      toggle(name, enabled) {
        if (enabled) this.values.add(name);
        else this.values.delete(name);
      },
      contains(name) {
        return this.values.has(name);
      },
    },
    querySelector(selector) {
      return selector === '.library-loader-spinner' ? spinner : null;
    },
  };
  const title = { textContent: '' };
  const status = { textContent: '' };
  const progress = { innerHTML: '' };
  const browseButton = { hidden: true, disabled: false, textContent: '' };
  const cancelButton = { hidden: true, disabled: false, textContent: '' };
  const actions = { hidden: true };
  const backButton = { hidden: false };
  const phaseGuide = { hidden: false };
  const scroll = { hidden: false };
  const elements = {
    'library-loader': loader,
    'library-loader-title': title,
    'library-loader-status': status,
    'library-loader-progress': progress,
    'library-loader-actions': actions,
    'library-loader-browse-button': browseButton,
    'library-loader-cancel-button': cancelButton,
    'library-loader-back-button': backButton,
    'library-loader-phase-guide': phaseGuide,
    'albums-scroll': scroll,
  };
  const galleryBar = {
    attributes: new Set(),
    toggleAttribute(name, force) {
      if (force) this.attributes.add(name);
      else this.attributes.delete(name);
    },
  };
  context.document = {
    getElementById(id) {
      return elements[id] || null;
    },
    querySelector(selector) {
      return selector === '[data-gallery-bar-instance="gallery"]' ? galleryBar : null;
    },
  };
  return {
    galleryBar,
    context,
    elements,
    loader,
    spinner,
    title,
    status,
    progress,
    actions,
    browseButton,
    cancelButton,
    backButton,
    phaseGuide,
    scroll,
  };
}

function trackPropertyWrites(target, property) {
  let value = target[property];
  let writes = 0;
  Object.defineProperty(target, property, {
    configurable: true,
    get() {
      return value;
    },
    set(nextValue) {
      writes += 1;
      value = nextValue;
    },
  });
  return {
    reset() {
      writes = 0;
    },
    read() {
      return writes;
    },
  };
}

test('shouldShowLibraryLoader stays hidden for an idle empty root view', () => {
  const { shouldShowLibraryLoader } = loadHelpers();

  assert.equal(shouldShowLibraryLoader({
    album_count: 0,
    artists_sidebar: [],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    query: '',
    selected_artist: '',
  }, {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  }, {
    forceScanPageVisible: false,
    awaitingInitialDataRefresh: false,
  }), false);
});

test('shouldShowLibraryLoader says Nothing found only when the search matched no loose track either', () => {
  const { shouldShowLibraryLoader } = loadHelpers();
  const emptySearch = {
    album_count: 0, artists_sidebar: [], primary_artist_groups: [], family_artist_groups: [], artist_groups: [],
    query: 'Two Track Rarity Fixture', selected_artist: '',
  };
  const idle = { scan_in_progress: false, relations_in_progress: false, covers_in_progress: false };
  assert.equal(shouldShowLibraryLoader(emptySearch, idle, {}), true);
  assert.equal(shouldShowLibraryLoader(emptySearch, idle, { looseSearchMatches: true }), false);
});

test('shouldShowLibraryLoader stays visible while the library is empty and startup work is active', () => {
  const { shouldShowLibraryLoader } = loadHelpers();

  assert.equal(shouldShowLibraryLoader({
    album_count: 0,
    artists_sidebar: [],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    query: '',
    selected_artist: '',
  }, {
    scan_in_progress: true,
    relations_in_progress: false,
    covers_in_progress: false,
  }, {
    forceScanPageVisible: false,
    awaitingInitialDataRefresh: false,
  }), true);
});

test('shouldShowLibraryLoader keeps a populated gallery browseable during an incremental scan', () => {
  const { shouldShowLibraryLoader } = loadHelpers();

  assert.equal(shouldShowLibraryLoader({
    album_count: 1,
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    primary_artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    query: 'Broadcast',
    selected_artist: 'Broadcast',
  }, {
    scan_in_progress: true,
    relations_in_progress: false,
    covers_in_progress: false,
  }, {
    forceScanPageVisible: false,
    awaitingInitialDataRefresh: false,
  }), false);
});

test('shouldShowLibraryLoader keeps a populated search gallery browseable through every background job', () => {
  const { shouldShowLibraryLoader } = loadHelpers();
  const view = {
    album_count: 1,
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    primary_artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    family_artist_groups: [{
      artist: 'Broadcast Family',
      albums: [{ key: 'broadcast-family::signal' }],
    }],
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    query: 'tender',
    selected_artist: 'Broadcast',
  };

  for (const status of [
    { scan_in_progress: true },
    { relations_in_progress: true },
    { covers_in_progress: true },
  ]) {
    assert.equal(shouldShowLibraryLoader(view, status, {
      forceScanPageVisible: false,
      awaitingInitialDataRefresh: false,
    }), false);
  }
});

test('shouldShowLibraryLoader keeps an explicitly opened idle Scan Page visible', () => {
  const { shouldShowLibraryLoader } = loadHelpers();

  assert.equal(shouldShowLibraryLoader({
    album_count: 1,
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    primary_artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    family_artist_groups: [],
    artist_groups: [{
      artist: 'Broadcast',
      albums: [{ key: 'broadcast::tender-buttons' }],
    }],
    query: '',
    selected_artist: '',
  }, {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  }, {
    forceScanPageVisible: true,
    awaitingInitialDataRefresh: false,
  }), true);
});

test('buildLoaderStatusLines keeps discovery and indexing as distinct scan phases', () => {
  const { buildLoaderStatusLines } = loadHelpers();

  const discovery = buildLoaderStatusLines({
    scan_in_progress: true,
    scan_phase: 'discovering',
    scan_total: 12,
  });
  const indexing = buildLoaderStatusLines({
    scan_in_progress: true,
    scan_phase: 'indexing',
    scan_processed: 3,
    scan_total: 12,
  });

  assert.equal(discovery[0].title, 'Discovering music files');
  assert.equal(indexing[0].title, 'Scanning music files');
});

test('resolveLibraryScanPhaseStates keeps reached work bright and terminal states truthful', () => {
  const { resolveLibraryScanPhaseStates } = loadHelpers();
  const states = value => Object.fromEntries(Object.entries(resolveLibraryScanPhaseStates(value)));

  assert.deepEqual(states({ scan_in_progress: true, scan_phase: 'discovering' }), {
    discover: 'current', metadata: 'future', covers: 'future', relations: 'future',
  });
  assert.deepEqual(states({ scan_in_progress: true, scan_phase: 'indexing' }), {
    discover: 'complete', metadata: 'current', covers: 'future', relations: 'future',
  });
  assert.deepEqual(states({ covers_in_progress: true }), {
    discover: 'complete', metadata: 'complete', covers: 'current', relations: 'future',
  });
  assert.deepEqual(states({ relations_in_progress: true }), {
    discover: 'complete', metadata: 'complete', covers: 'complete', relations: 'current',
  });
  assert.deepEqual(states({ scan_in_progress: true, scan_phase: 'finalizing' }), {
    discover: 'complete', metadata: 'complete', covers: 'complete', relations: 'current',
  });
  assert.deepEqual(states({ scan_outcome: 'completed' }), {
    discover: 'complete', metadata: 'complete', covers: 'complete', relations: 'complete',
  });
  assert.deepEqual(states({ scan_outcome: 'cancelled', scan_processed: 3, scan_total: 8 }), {
    discover: 'complete', metadata: 'future', covers: 'future', relations: 'future',
  });
});

test('terminal cover stage uses completed jobs with absent-field legacy fallback', () => {
  const { resolveLibraryScanPhaseStates } = loadHelpers();
  for (const outcome of ['failed', 'cancelled']) {
    const status = { scan_outcome: outcome, covers_processed: 10, covers_total: 10 };
    assert.equal(resolveLibraryScanPhaseStates({ ...status, covers_completed: 0 }).covers, 'future');
    assert.equal(resolveLibraryScanPhaseStates({ ...status, covers_completed: 3 }).covers, 'future');
    assert.equal(resolveLibraryScanPhaseStates({ ...status, covers_completed: 10 }).covers, 'complete');
    assert.equal(resolveLibraryScanPhaseStates(status).covers, 'complete');
  }
});

test('renderLibraryLoader keeps the scan title through finalizing, cover, and relation work', () => {
  for (const status of [
    { scan_in_progress: true, scan_phase: 'finalizing' },
    { covers_in_progress: true },
    { relations_in_progress: true },
  ]) {
    const { context, title } = createLoaderRenderFixture();
    context.scanStatus = status;
    vm.runInContext(`
      state.view = { album_count: 1, query: '', selected_artist: '' };
      state.ui.scanPageReturnContext = { view: state.view };
      renderLibraryLoader(scanStatus, { scanPageVisible: true });
    `, context);
    assert.equal(title.textContent, status.covers_in_progress ? 'Fetching covers' : 'Scanning the library');
  }
});

test('buildLoaderStatusLines labels scan admission as discovery', () => {
  const { buildLoaderStatusLines } = loadHelpers();

  const admission = buildLoaderStatusLines({
    scan_in_progress: true,
    scan_phase: 'idle',
    scan_processed: 0,
    scan_total: 0,
  }, {
    scanPageVisible: true,
  });

  assert.equal(admission[0].title, 'Discovering music files');
});

test('buildLoaderStatusLines labels scan finalizing as artist relation work', () => {
  const { buildLoaderStatusLines } = loadHelpers();

  const finalizing = buildLoaderStatusLines({
    scan_in_progress: true,
    scan_phase: 'finalizing',
    scan_processed: 3003,
    scan_total: 3003,
    relations_in_progress: false,
    relations_processed: 101,
    relations_total: 101,
  }, {
    scanPageVisible: true,
  });

  assert.equal(finalizing[0].title, 'Refreshing artist relations');
});

test('buildLoaderStatusLines keeps poll-time scan status behind a pending view transition', () => {
  const { buildLoaderStatusLines } = loadHelpers();

  const lines = buildLoaderStatusLines({
    scan_in_progress: true,
    scan_phase: 'discovering',
    scan_total: 12,
  }, {
    pendingViewTransition: true,
  });

  assert.deepEqual(Array.from(lines, (line) => ({ ...line })), [{
    title: 'Loading selection',
    detail: 'Updating the current artist view...',
  }]);
});

test('buildLoaderStatusLines exposes cover and relation work on the explicit Scan Page', () => {
  const { buildLoaderStatusLines } = loadHelpers();

  const coverLines = buildLoaderStatusLines({
    covers_in_progress: true,
    covers_processed: 2,
    covers_total: 7,
  });
  const relationLines = buildLoaderStatusLines({
    relations_in_progress: true,
    relations_processed: 4,
    relations_total: 9,
  });

  assert.equal(coverLines[0].title, 'Fetching covers');
  assert.equal(relationLines[0].title, 'Building artist families');
});

test('buildLoaderStatusLines names the explicitly opened idle Scan Page', () => {
  const { buildLoaderStatusLines } = loadHelpers();

  const lines = buildLoaderStatusLines({
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  }, {
    scanPageVisible: true,
  });

  assert.equal(lines[0].title, 'No Active Scan Running');
});

test('shouldShowLibraryLoader does not let cover-only follow-up replace an empty search with the central loader', () => {
  const { shouldShowLibraryLoader } = loadHelpers();

  assert.equal(shouldShowLibraryLoader({
    album_count: 0,
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    query: 'missing album',
    selected_artist: '',
  }, {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: true,
  }, {
    forceScanPageVisible: true,
    awaitingInitialDataRefresh: false,
  }), false);
});

test('shouldShowLibraryLoader treats scan finalization as non-blocking while admission remains active', () => {
  const { shouldShowLibraryLoader } = loadHelpers();

  assert.equal(shouldShowLibraryLoader({
    album_count: 0,
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    query: '',
    selected_artist: '',
  }, {
    scan_in_progress: true,
    scan_phase: 'finalizing',
    relations_in_progress: false,
    covers_in_progress: false,
  }, {
    forceScanPageVisible: true,
    awaitingInitialDataRefresh: false,
  }), false);
});

test('shouldShowLibraryLoader still shows the empty-search state without active scan work', () => {
  const { shouldShowLibraryLoader } = loadHelpers();

  assert.equal(shouldShowLibraryLoader({
    album_count: 0,
    artists_sidebar: [],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    query: 'mono',
    selected_artist: '',
  }, {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  }, {
    forceScanPageVisible: false,
    awaitingInitialDataRefresh: false,
  }), true);
});

test('shouldShowLibraryLoader stays visible during a pending view transition', () => {
  const { shouldShowLibraryLoader } = loadHelpers();

  assert.equal(shouldShowLibraryLoader({
    album_count: 12,
    artists_sidebar: [{ artist: 'Ария' }],
    primary_artist_groups: [{ artist: 'Ария', albums: [{ key: 'album-1' }] }],
    family_artist_groups: [],
    artist_groups: [{ artist: 'Ария', albums: [{ key: 'album-1' }] }],
    query: 'Ария',
    selected_artist: 'Ария',
  }, {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  }, {
    forceScanPageVisible: false,
    awaitingInitialDataRefresh: false,
    pendingViewTransition: true,
  }), true);
});

test('renderLibraryLoader keeps Browse hidden while an active scan is showing Loading selection', () => {
  const { context, title, browseButton } = createLoaderRenderFixture();
  vm.runInContext(`
    state.view = {
      album_count: 0,
      artists_sidebar: [],
      primary_artist_groups: [],
      family_artist_groups: [],
      artist_groups: [],
      query: '',
      selected_artist: '',
    };
    state.status = {
      scan_in_progress: true,
      scan_phase: 'indexing',
      album_total: 101,
    };
    state.awaitingInitialDataRefresh = false;
    state.ui.pendingViewTransition = true;
    renderLibraryLoader(state.status);
  `, context);

  assert.equal(title.textContent, 'Loading selection');
  assert.equal(browseButton.hidden, true);
});

test('Library warning follows dedicated page mode across selection and health changes', () => {
  const { context, title, spinner } = createLoaderRenderFixture();
  const modes = [];
  context.syncScanLibraryWatcherHealth = (data, scanPageVisible) => {
    modes.push({ scanPageVisible, health: data.watcher_health.state });
  };
  vm.runInContext(`
    state.view = { query: 'Neal Morse', album_count: 1 };
    state.status = { watcher_health: { state: 'warning' } };
    state.awaitingInitialDataRefresh = false;
    state.ui.pendingViewTransition = true;
    renderLibraryLoader(state.status);
  `, context);
  assert.equal(title.textContent, 'Loading selection');
  assert.equal(spinner.hidden, false);
  assert.deepEqual(modes.at(-1), { scanPageVisible: false, health: 'warning' });
  vm.runInContext(`
    state.ui.pendingViewTransition = false;
    renderLibraryLoader(state.status, { scanPageVisible: true });
  `, context);
  assert.deepEqual(modes.at(-1), { scanPageVisible: true, health: 'warning' });
  vm.runInContext('renderLibraryLoader(state.status);', context);
  assert.deepEqual(modes.at(-1), { scanPageVisible: false, health: 'warning' });
  vm.runInContext(`
    state.status.watcher_health.state = 'healthy';
    renderLibraryLoader(state.status, { scanPageVisible: true });
  `, context);
  assert.deepEqual(modes.at(-1), { scanPageVisible: true, health: 'healthy' });
});

test('renderLibraryLoader does not rewrite an already-hidden idle loader', () => {
  const {
    context,
    loader,
    actions,
    browseButton,
    cancelButton,
    backButton,
    phaseGuide,
    scroll,
  } = createLoaderRenderFixture();
  const trackedWrites = [
    trackPropertyWrites(loader, 'hidden'),
    trackPropertyWrites(scroll, 'hidden'),
    trackPropertyWrites(backButton, 'hidden'),
    trackPropertyWrites(phaseGuide, 'hidden'),
    trackPropertyWrites(actions, 'hidden'),
    trackPropertyWrites(browseButton, 'hidden'),
    trackPropertyWrites(browseButton, 'disabled'),
    trackPropertyWrites(browseButton, 'textContent'),
    trackPropertyWrites(cancelButton, 'hidden'),
    trackPropertyWrites(cancelButton, 'disabled'),
    trackPropertyWrites(cancelButton, 'textContent'),
  ];
  vm.runInContext(`
    state.view = {
      album_count: 1,
      artists_sidebar: [{ artist: 'Signal', count: 1 }],
      primary_artist_groups: [{
        artist: 'Signal',
        albums: [{ key: 'signal::signal' }],
      }],
      family_artist_groups: [],
      artist_groups: [],
      query: '',
      selected_artist: 'Signal',
    };
    state.status = {
      scan_in_progress: false,
      relations_in_progress: false,
      covers_in_progress: false,
    };
    state.awaitingInitialDataRefresh = false;
    state.ui.pendingViewTransition = false;
    renderLibraryLoader(state.status);
  `, context);
  trackedWrites.forEach((tracker) => tracker.reset());

  vm.runInContext('renderLibraryLoader(state.status);', context);

  assert.equal(
    trackedWrites.reduce((total, tracker) => total + tracker.read(), 0),
    0,
  );
});

test('renderLibraryLoader does not rewrite stable active-scan Browse actions', () => {
  const {
    context,
    actions,
    browseButton,
    cancelButton,
  } = createLoaderRenderFixture();
  vm.runInContext(`
    state.view = {
      album_count: 1000,
      artists_sidebar: [{ artist: 'Signal', count: 1000 }],
      primary_artist_groups: [{
        artist: 'Signal',
        albums: [{ key: 'signal::signal' }],
      }],
      family_artist_groups: [],
      artist_groups: [],
      query: '',
      selected_artist: '',
    };
    state.status = {
      scan_in_progress: true,
      scan_phase: 'indexing',
      scan_mode: 'background',
      album_total: 1000,
    };
    state.awaitingInitialDataRefresh = false;
    state.ui.pendingViewTransition = false;
    state.ui.scanPageReturnContext = { view: state.view };
    renderLibraryLoader(state.status, { scanPageVisible: true });
  `, context);
  const trackedWrites = [
    trackPropertyWrites(actions, 'hidden'),
    trackPropertyWrites(browseButton, 'hidden'),
    trackPropertyWrites(browseButton, 'disabled'),
    trackPropertyWrites(browseButton, 'textContent'),
    trackPropertyWrites(cancelButton, 'hidden'),
    trackPropertyWrites(cancelButton, 'disabled'),
    trackPropertyWrites(cancelButton, 'textContent'),
  ];
  trackedWrites.forEach((tracker) => tracker.reset());

  vm.runInContext(
    'renderLibraryLoader(state.status, { scanPageVisible: true });',
    context,
  );

  assert.equal(
    trackedWrites.reduce((total, tracker) => total + tracker.read(), 0),
    0,
  );
});

test('renderLibraryLoader shows regular scan cancellation only on the dedicated Scan Page', () => {
  const {
    context,
    loader,
    actions,
    browseButton,
    cancelButton,
  } = createLoaderRenderFixture();
  vm.runInContext(`
    state.view = {
      album_count: 0,
      artists_sidebar: [],
      primary_artist_groups: [],
      family_artist_groups: [],
      artist_groups: [],
      query: '',
      selected_artist: '',
    };
    state.status = {
      scan_in_progress: true,
      scan_phase: 'indexing',
      scan_mode: 'background',
      album_total: 120,
    };
    state.awaitingInitialDataRefresh = false;
    state.ui.scanPageReturnContext = { view: {} };
    renderLibraryLoader(state.status, { scanPageVisible: true });
  `, context);

  assert.equal(loader.classList.contains('is-scan-page'), true);
  assert.equal(actions.hidden, false);
  assert.equal(cancelButton.hidden, false);
  assert.equal(cancelButton.disabled, false);
  assert.equal(cancelButton.textContent, 'Cancel Scan');
  assert.equal(browseButton.hidden, false);
  assert.equal(browseButton.textContent, 'Browse Library');
});

test('renderLibraryLoader keeps Cancel Scan and Browse Library available while artist relations finalize', () => {
  const {
    context,
    actions,
    browseButton,
    cancelButton,
  } = createLoaderRenderFixture();
  vm.runInContext(`
    state.view = {
      album_count: 120,
      artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
      primary_artist_groups: [{
        artist: 'Broadcast',
        albums: [{ key: 'broadcast::tender-buttons' }],
      }],
      family_artist_groups: [],
      artist_groups: [{
        artist: 'Broadcast',
        albums: [{ key: 'broadcast::tender-buttons' }],
      }],
      query: '',
      selected_artist: '',
    };
    state.status = {
      scan_in_progress: true,
      scan_phase: 'finalizing',
      scan_mode: 'background',
      relations_in_progress: true,
      relations_phase: 'Refreshing artist relationships',
      album_total: 120,
    };
    state.awaitingInitialDataRefresh = false;
    state.ui.scanPageReturnContext = { view: state.view };
    renderLibraryLoader(state.status, { scanPageVisible: true });
  `, context);

  assert.equal(actions.hidden, false);
  assert.equal(cancelButton.hidden, false);
  assert.equal(cancelButton.disabled, false);
  assert.equal(cancelButton.textContent, 'Cancel Scan');
  assert.equal(browseButton.hidden, false);
  assert.equal(browseButton.disabled, false);
  assert.equal(browseButton.textContent, 'Browse Library');
});

test('renderLibraryLoader keeps the Browse Library label while a browse request is pending', () => {
  const {
    context,
    browseButton,
  } = createLoaderRenderFixture();
  vm.runInContext(`
    state.view = {
      album_count: 0,
      artists_sidebar: [],
      primary_artist_groups: [],
      family_artist_groups: [],
      artist_groups: [],
      query: '',
      selected_artist: '',
    };
    state.status = {
      scan_in_progress: true,
      scan_phase: 'indexing',
      scan_mode: 'background',
      album_total: 120,
    };
    state.awaitingInitialDataRefresh = false;
    state.ui.scanPageReturnContext = { view: {} };
    state.ui.browseScannedResultsLoading = true;
    renderLibraryLoader(state.status, { scanPageVisible: true });
  `, context);

  assert.equal(browseButton.hidden, false);
  assert.equal(browseButton.disabled, true);
  assert.equal(browseButton.textContent, 'Browse Library');
});

test('Library Status Page GalleryBar keeps neutral browsing before separate destructive cancellation', () => {
  const runtime = fs.readFileSync(helperPaths[1], 'utf8');
  const actionsMatch = runtime.match(
    /actionsHtml:\s*`[\s\S]*?id="library-loader-browse-button"[\s\S]*?id="library-loader-cancel-button"[\s\S]*?`/,
  );

  assert.ok(actionsMatch, 'Expected one Scan Page action group');
  const actionsMarkup = actionsMatch[0];
  const cancelIndex = actionsMarkup.indexOf('id="library-loader-cancel-button"');
  const browseIndex = actionsMarkup.indexOf('id="library-loader-browse-button"');
  assert.ok(cancelIndex >= 0, 'Expected the dedicated Scan Page cancel button');
  assert.ok(browseIndex >= 0, 'Expected the Scan Page browse button');
  assert.ok(browseIndex < cancelIndex, 'Browse Library must remain the first continuation action');
  assert.match(
    actionsMarkup,
    /class="button [^"]*library-loader-cancel-button"/,
  );
});

test('renderLibraryLoader labels a cancellable full rescan without changing action order', () => {
  const {
    context,
    actions,
    browseButton,
    cancelButton,
  } = createLoaderRenderFixture();
  vm.runInContext(`
    state.view = {
      album_count: 0,
      artists_sidebar: [],
      primary_artist_groups: [],
      family_artist_groups: [],
      artist_groups: [],
      query: '',
      selected_artist: '',
    };
    state.status = {
      scan_in_progress: true,
      scan_phase: 'indexing',
      scan_mode: 'manual_full_rescan',
      album_total: 120,
    };
    state.awaitingInitialDataRefresh = false;
    state.ui.scanPageReturnContext = { view: {} };
    renderLibraryLoader(state.status, { scanPageVisible: true });
  `, context);

  assert.equal(actions.hidden, false);
  assert.equal(cancelButton.hidden, false);
  assert.equal(cancelButton.textContent, 'Cancel Full Rescan');
  assert.equal(browseButton.textContent, 'Browse Library');
});

test('renderLibraryLoader keeps scan cancellation absent outside the dedicated Scan Page', () => {
  const {
    context,
    actions,
    cancelButton,
  } = createLoaderRenderFixture();
  vm.runInContext(`
    state.view = {
      album_count: 0,
      artists_sidebar: [],
      primary_artist_groups: [],
      family_artist_groups: [],
      artist_groups: [],
      query: '',
      selected_artist: '',
    };
    state.status = {
      scan_in_progress: true,
      scan_phase: 'indexing',
      scan_mode: 'background',
      album_total: 0,
    };
    state.awaitingInitialDataRefresh = false;
    state.ui.scanPageReturnContext = null;
    renderLibraryLoader(state.status);
  `, context);

  assert.equal(cancelButton.hidden, true);
  assert.equal(actions.hidden, true);
});

test('renderLibraryLoader removes Scan Page actions when no cancellable scan remains', () => {
  const {
    context,
    actions,
    browseButton,
    cancelButton,
  } = createLoaderRenderFixture();
  vm.runInContext(`
    state.view = {
      album_count: 12,
      artists_sidebar: [{ artist: 'Broadcast', count: 12 }],
      primary_artist_groups: [{
        artist: 'Broadcast',
        albums: [{ key: 'broadcast::tender-buttons' }],
      }],
      family_artist_groups: [],
      artist_groups: [{
        artist: 'Broadcast',
        albums: [{ key: 'broadcast::tender-buttons' }],
      }],
      query: '',
      selected_artist: '',
    };
    state.status = {
      scan_in_progress: false,
      relations_in_progress: false,
      covers_in_progress: false,
      scan_mode: 'idle',
      album_total: 12,
    };
    state.awaitingInitialDataRefresh = false;
    state.ui.scanPageReturnContext = { view: {} };
    renderLibraryLoader(state.status, { scanPageVisible: true });
  `, context);

  assert.equal(cancelButton.hidden, true);
  assert.equal(browseButton.hidden, true);
  assert.equal(browseButton.textContent, 'Browse Library');
  assert.equal(actions.hidden, true);
});

test('shouldShowLibraryLoader stays visible for a sidebar-only root preview while startup hydration is pending', () => {
  const { shouldShowLibraryLoader } = loadHelpers();

  assert.equal(shouldShowLibraryLoader({
    album_count: 0,
    artists_sidebar: [{ artist: 'Broadcast', count: 1 }],
    primary_artist_groups: [],
    family_artist_groups: [],
    artist_groups: [],
    query: '',
    selected_artist: '',
  }, {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
  }, {
    forceScanPageVisible: false,
    awaitingInitialDataRefresh: true,
  }), true);
});

test('revealing the gallery recalculates columns after a hidden search render', () => {
  const {context, scroll} = createLoaderRenderFixture();
  let resized = 0;
  context.virtualGrid = {onResize(){resized++;}};
  scroll.hidden = true;
  scroll.clientWidth = 1600;
  context.renderLibraryLoader({});
  assert.equal(scroll.hidden, false);
  assert.equal(resized, 1);
  context.renderLibraryLoader({});
  assert.equal(resized, 1);
});

// FTC-SEARCH-NAV-031/033: picking an artist in the tree shows the loader, which hides the gallery; the
// gallery bar skips its context while the gallery has no layout box (1ebfe8824). Revealing the gallery
// leaves scrollTop unchanged, so no scroll event resolves the bar: the reveal must resolve it.
test('revealing the gallery resolves the gallery bar context it skipped while hidden', () => {
  const {context, scroll} = createLoaderRenderFixture();
  const resolved = [];
  context.virtualGrid = {onResize(){}};
  context.updateGalleryMainScrollContext = () => resolved.push(scroll.hidden);
  scroll.hidden = true;
  scroll.clientWidth = 1600;
  context.renderLibraryLoader({});
  assert.equal(scroll.hidden, false);
  assert.deepEqual(resolved, [false], 'the bar context resolves once, after the gallery shows');
  context.renderLibraryLoader({});
  assert.deepEqual(resolved, [false], 'an already visible gallery does not resolve again');
});

// FTC-ALBUM-DETAILS-021 (owner): the grid applies a pending reset to the top when it resizes, so the
// bar resolves its context from the new gallery's place, never the previous artist's.
test('revealing the gallery resizes the grid before it resolves the gallery bar context', () => {
  const {context, scroll} = createLoaderRenderFixture();
  const calls = [];
  context.virtualGrid = {onResize(){ calls.push('resize'); }};
  context.updateGalleryMainScrollContext = () => calls.push('context');
  scroll.hidden = true;
  scroll.clientWidth = 1600;
  context.renderLibraryLoader({});
  assert.deepEqual(calls, ['resize', 'context']);
});

// FTC-OPS-014 (owner): a background view request in flight never greys out the scan page's Browse;
// only Browse's own load does.
test('scan page Browse stays enabled while a background view request is in flight', () => {
  const { context, browseButton } = createLoaderRenderFixture();
  vm.runInContext(`
    state.view = {
      album_count: 10, artists_sidebar: [{ artist: 'Scan Artist 001', count: 10 }],
      artist_groups: [{ artist: 'Scan Artist 001', albums: [{ key: 'scan::one' }] }],
      primary_artist_groups: [], family_artist_groups: [], query: '', selected_artist: '',
    };
    state.status = { scan_in_progress: true, scan_phase: 'indexing', scan_mode: 'background', album_total: 1000 };
    state.awaitingInitialDataRefresh = false;
    state.ui.pendingViewTransition = false;
    state.ui.scanPageReturnContext = { view: state.view };
    state.busy = true;
    state.ui.browseScannedResultsLoading = false;
    renderLibraryLoader(state.status, { scanPageVisible: true });
  `, context);
  assert.equal(browseButton.hidden, false);
  assert.equal(browseButton.disabled, false);
});

for (const query of ['', 'Scan Artist 00']) {
  for (const phase of ['indexing', 'finalizing']) {
    test(`dedicated Scan Page exposes retained browsing during ${phase} with ${query ? 'a saved query' : 'the root gallery'}`, () => {
      const { context, browseButton, cancelButton } = createLoaderRenderFixture();
      context.savedQuery = query;
      context.scanPhase = phase;
      vm.runInContext(`
        state.view = {
          query: savedQuery, selected_artist: savedQuery ? 'Scan Artist 001' : '',
          album_count: 10, artists_sidebar: [{ artist: 'Scan Artist 001', count: 10 }],
          artist_groups: [{ artist: 'Scan Artist 001', albums: [{ key: 'scan::one' }] }],
          primary_artist_groups: [], family_artist_groups: [],
        };
        state.status = { scan_in_progress: true, scan_phase: scanPhase, scan_mode: 'background', album_total: 1000 };
        state.awaitingInitialDataRefresh = false;
        state.ui.pendingViewTransition = false;
        state.ui.scanPageReturnContext = { view: state.view, searchDraftQuery: savedQuery };
        renderLibraryLoader(state.status, { scanPageVisible: true });
      `, context);
      assert.equal(browseButton.hidden, false, 'Browse must not wait for scan finalization or clear the retained search');
      assert.equal(browseButton.disabled, false);
      assert.equal(cancelButton.hidden, false);
      assert.equal(vm.runInContext('state.view.query', context), query);
      vm.runInContext('state.ui.browseScannedResultsLoading = true; renderLibraryLoader(state.status);', context);
      assert.equal(browseButton.hidden, false);
      assert.equal(browseButton.disabled, true, 'duplicate submissions remain blocked');
    });
  }
}

test('searching loader hides previous gallery until the search settles', () => {
  const { context, elements, loader, spinner, title, scroll } = createLoaderRenderFixture();
  const treeClasses = new Set();
  elements['artist-tree-expanded'] = { classList: { toggle: (name, on) => (on ? treeClasses.add(name) : treeClasses.delete(name)) } };
  const railAttributes = new Map();
  elements['shell-navigation-rail'] = {
    hasAttribute(name) { return railAttributes.has(name); },
    removeAttribute(name) { railAttributes.delete(name); },
    setAttribute(name, value) { railAttributes.set(name, value); },
  };
  const timers = [];
  context.setTimeout = (callback) => { timers.push(callback); return timers.length; };
  context.clearTimeout = () => {};
  vm.runInContext(`
    state.ui.pendingViewTransition = true;
    state.ui.pendingGallerySearch = true;
    renderLibraryLoader({ transition_in_progress: true });
  `, context);
  assert.equal(loader.hidden, false);
  assert.equal(spinner.hidden, false);
  assert.equal(title.textContent, 'Searching');
  assert.equal(scroll.hidden, true, 'previous results must not remain visible during submitted search');
  assert.equal(loader.classList.contains('is-searching'), true);
  // Owner 2026-11-22: the side tree shows "Searching" while the search runs.
  assert.equal(treeClasses.has('is-search-loading'), true);
  // NEW-005 (owner): the side panel's previous tree is hidden while the search runs.
  assert.equal(railAttributes.has('data-search-pending'), true);
  assert.equal(railAttributes.get('aria-busy'), 'true');
  vm.runInContext(`
    state.ui.pendingViewTransition = false;
    state.ui.pendingGallerySearch = false;
    renderLibraryLoader({ transition_in_progress: false });
  `, context);
  assert.equal(loader.hidden, true);
  assert.equal(scroll.hidden, false);
  assert.equal(loader.classList.contains('is-searching'), false);
  assert.equal(treeClasses.has('is-search-loading'), false);
  // The loader ends a frame before the tree re-renders; the tree stays hidden until it renders the new results.
  assert.equal(railAttributes.has('data-search-pending'), true, 'the old tree is not revealed with the loader');
  vm.runInContext('releaseSearchPendingRail();', context);
  assert.equal(railAttributes.has('data-search-pending'), false, 'the new tree shows with the results');
  assert.equal(railAttributes.get('aria-busy'), 'false');
  assert.equal(timers.length, 1, 'a search whose tree needs no re-render still releases it');
});

// SMALL-12: a source switch that has to load its albums keeps the Gallery header and its new count.
for (const keepGalleryBar of [true, false]) {
  test(`a loading view transition ${keepGalleryBar ? 'keeps' : 'hides'} the Gallery header when the request ${keepGalleryBar ? 'asks to keep it' : 'does not'}`, () => {
    const { context, galleryBar, loader } = createLoaderRenderFixture();
    vm.runInContext(`
      state.ui.pendingViewTransition = true;
      state.ui.pendingViewTransitionKeepsGalleryBar = ${keepGalleryBar};
      renderLibraryLoader({ transition_in_progress: true });
    `, context);
    assert.equal(loader.hidden, false);
    assert.equal(galleryBar.attributes.has('data-kept-over-library-loader'), keepGalleryBar);
    vm.runInContext(`
      state.ui.pendingViewTransition = false;
      renderLibraryLoader({ transition_in_progress: false });
    `, context);
    assert.equal(galleryBar.attributes.has('data-kept-over-library-loader'), false);
  });
}

test('renderLibraryLoader says Searching, never Nothing found, while a search still looks up its loose tracks', () => {
  for (const pending of [true, false]) {
    const { context, title, spinner } = createLoaderRenderFixture();
    context.looseTracksPending = pending;
    vm.runInContext(`
      isLibraryLooseTracksSearchPending = () => looseTracksPending;
      state.view = { album_count: 0, artists_sidebar: [], primary_artist_groups: [], family_artist_groups: [],
        artist_groups: [], query: 'Apply Rarity Here', selected_artist: '' };
      renderLibraryLoader({ scan_in_progress: true, scan_phase: 'indexing' });
    `, context);
    // Owner (SEARCH-DURING-SCAN, 11-29): a loose-only match opens Loose Tracks; "Nothing found" waits for the answer.
    assert.equal(title.textContent, pending ? 'Searching' : 'Nothing found');
    assert.equal(spinner.hidden, !pending);
  }
});
